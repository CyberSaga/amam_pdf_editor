"""U5 v2 runner.  From the repo root; the corpus is only read, every case works on a copy in a temporary folder.

    python -m scripts.para_funnel groups --census <layout_census.jsonl> --corpus test_files --out <groups.jsonl>
    python -m scripts.para_funnel freeze --census <layout_census.jsonl> --corpus test_files --out <cases.jsonl> [--files 6]
    python -m scripts.para_funnel run    --cases <cases.jsonl> --corpus test_files --out <results.jsonl>
    python -m scripts.para_funnel pin    --results <results.jsonl> --out scripts/para_funnel/pinned.json
    python -m scripts.para_funnel report --cases ... --results ... --groups ... --out <tables.md>

``run`` first sends synthetic pages of five producer shapes through the same code: unless all of them come out ``done`` it
stops, because then a page of refusals would prove nothing.  Every case has its own child process with a time limit; a hang or
a crash stays in the denominator.  The first line of an output names the revision, the uncommitted difference and the inputs;
a second run appends only to an output of the same header.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PRODUCT = ("model", "controller", "view", "utils", "src")


def read_rows(path: Path) -> list[dict]:
    with path.open(encoding="utf-8") as stream:
        return [json.loads(line) for line in stream]


def sha256(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _git(*args: str) -> bytes:
    return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, check=True).stdout


def header(**inputs: object) -> dict:
    """What produced an output: commit, product diff, tool sources, library version."""
    import fitz

    tools = hashlib.sha256()
    for source in sorted(Path(__file__).parent.glob("*.py")):
        if source.name == "report.py":  # tables only; it measures nothing
            continue
        tools.update(source.read_bytes().replace(b"\r\n", b"\n"))
    return {
        "head": _git("rev-parse", "HEAD").decode().strip()[:12],
        "product_diff": hashlib.sha256(_git("diff", "HEAD", "--", *PRODUCT)).hexdigest()[:12],
        "tool": tools.hexdigest()[:12], "pymupdf": fitz.version[0], **inputs,
    }


def child(args: list[str], timeout: float) -> dict:
    command = [sys.executable, "-m", "scripts.para_funnel", *args]
    try:
        done = subprocess.run(command, cwd=ROOT, capture_output=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return {"end": "timeout", "status": "timeout"}
    if done.returncode == 0:
        try:
            return json.loads(done.stdout.splitlines()[-1])
        except (IndexError, ValueError):
            pass
    return {"end": "crash", "status": "crash", "exit": done.returncode}


def fan_out(out: Path, head: dict, jobs: Iterable[tuple[str, Callable[[], dict]]], workers: int) -> int:
    """Run the jobs whose key the output does not hold yet; append one line per job."""
    present: set[str] = set()
    if out.exists():
        rows = read_rows(out)
        if rows[0] != head:
            raise SystemExit(f"{out.name} was made from other inputs: {rows[0]} against {head}")
        present = {row["key"] for row in rows[1:]}
    else:
        out.write_text(json.dumps(head, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")
    todo = [(key, job) for key, job in jobs if key not in present]
    print(f"{len(present)} present, {len(todo)} to do", flush=True)
    with out.open("a", encoding="utf-8", newline="\n") as stream, ThreadPoolExecutor(workers) as pool:
        futures = {pool.submit(job): key for key, job in todo}
        for number, future in enumerate(as_completed(futures), 1):
            stream.write(json.dumps({"key": futures[future], **future.result()}, ensure_ascii=False) + "\n")
            stream.flush()
            if number % 100 == 0:
                print(f"{number}/{len(futures)}", flush=True)
    return 0


def _groups(args: argparse.Namespace) -> int:
    from scripts.para_funnel.split import natural_rows

    jobs = []
    for row in natural_rows(read_rows(args.census)):
        pages = [p["p"] for p in row["pages"] if p["status"] == "ok"]
        about = {k: row[k] for k in ("path", "sha", "family", "role")}
        if row["status"] != "ok" or not pages:
            jobs.append((row["path"], lambda about=about, s=row["status"]: {**about, "status": f"census:{s}", "pages": []}))
            continue
        call = ["one-groups", str(args.corpus / row["path"]), ",".join(map(str, pages))]
        jobs.append((row["path"], lambda about=about, call=call: {**about, **child(call, args.timeout)}))
    return fan_out(args.out, header(census=sha256(args.census)[:12]), jobs, args.workers)


def _freeze(args: argparse.Namespace) -> int:
    from scripts.para_funnel.edits import KINDS
    from scripts.para_funnel.split import natural_rows, seeded, stratified

    rows = natural_rows(read_rows(args.census))
    chosen = stratified(rows, args.files)
    cases = []

    def points(row: dict) -> dict:
        pages = [p["p"] for p in row["pages"] if p["status"] == "ok"]
        seeded("page", row["sha"]).shuffle(pages)
        return child(["one-points", str(args.corpus / row["path"]), row["sha"], ",".join(map(str, pages))], args.timeout)

    with ThreadPoolExecutor(args.workers) as pool:
        for row, found in zip(chosen, pool.map(points, chosen)):
            about = {k: row[k] for k in ("path", "sha", "family", "role")}
            for point in found.get("points", ()):
                base = {**about, "page": found["page"], **point}
                name = f"{row['sha']}:{found['page']}:{point['shape']}"
                cases += [{"key": f"{name}:{kind}:on", **base, "kind": kind, "lane": "on"} for kind in KINDS]
                cases += [{"key": f"{name}:repeat:{lane}", **base, "kind": "repeat", "lane": lane} for lane in ("ocr", "off")]
            if not found.get("points"):
                why = found.get("status", "no_paragraph")
                cases.append({"key": f"{row['sha']}:none", **about, "end": f"not_tried:{why}", "lane": "on", "kind": "-", "shape": "-"})
    for row in rows:
        if row["status"] == "password":
            about = {k: row[k] for k in ("path", "sha", "family", "role")}
            cases.append({"key": f"{row['sha']}:locked", **about, "lane": "locked", "kind": "-", "shape": "-", "page": 0})
    head = header(census=sha256(args.census)[:12], files_per_stratum=args.files, files=len(chosen))
    args.out.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in (head, *cases)), encoding="utf-8", newline="\n")
    print(f"{len(chosen)} files, {len(cases)} cases")
    return 0


def _one_case(case: dict, corpus: Path, timeout: float) -> dict:
    """A copy, the case in a child, and the proof that the corpus file is what it was."""
    if "end" in case:
        return dict(case)
    source = corpus / case["path"]
    with tempfile.TemporaryDirectory(prefix="para_funnel_", ignore_cleanup_errors=True) as folder:
        copy, order = Path(folder) / "case.pdf", Path(folder) / "case.json"
        shutil.copyfile(source, copy)
        order.write_text(json.dumps(case), encoding="utf-8")
        result = child(["one-case", str(copy), str(order), folder], timeout)
    return {**case, **result, "source_kept": sha256(source)[:16] == case["sha"]}


def controls(timeout: float, workers: int = 5) -> dict[str, dict]:
    """Synthetic pages A2 must edit, through the very same code (its fixtures live with its tests)."""
    from scripts.para_funnel.control import control_cases

    with tempfile.TemporaryDirectory(prefix="para_control_", ignore_cleanup_errors=True) as folder, ThreadPoolExecutor(workers) as pool:
        cases = control_cases(Path(folder))
        return dict(zip((c["key"] for c in cases), pool.map(lambda c: _one_case(c, Path(folder), timeout), cases)))


def _run(args: argparse.Namespace) -> int:
    checked = controls(args.timeout, args.workers)
    bad = {key: r["end"] for key, r in checked.items() if r["end"] != r["expect"]}
    print(f"controls: {len(checked) - len(bad)}/{len(checked)} as expected", flush=True)
    if bad:
        raise SystemExit(f"INVALID: the synthetic controls did not come out as they must: {bad}")
    _head, *cases = read_rows(args.cases)
    head = header(cases=sha256(args.cases)[:12], controls=len(checked), poppler=bool(os.environ.get("PDF_EDITOR_PDFTOPPM")))
    if args.only:
        cases = [c for c in cases if args.only in c["key"] or args.only in c["path"]]
    jobs = [(case["key"], lambda case=case: _one_case(case, args.corpus, args.timeout)) for case in cases]
    return fan_out(args.out, head, jobs, args.workers)


def _emit(record: dict) -> int:
    sys.stdout.buffer.write(b"\n" + json.dumps(record, ensure_ascii=False).encode("utf-8", "replace") + b"\n")
    sys.stdout.buffer.flush()
    return 0


def _child_groups(args: argparse.Namespace) -> int:
    from scripts.para_funnel.differential import compare_file

    return _emit(compare_file(args.path, [int(p) for p in args.pages.split(",")]))


def _child_points(args: argparse.Namespace) -> int:
    import fitz

    from scripts.para_funnel.edits import click_points

    with fitz.open(args.path) as doc:
        for number in (int(p) for p in args.pages.split(",") if p):
            found = click_points(doc[number], number, args.sha)
            if found:
                return _emit({"page": number, "points": found})
    return _emit({"points": []})


def _child_case(args: argparse.Namespace) -> int:
    from scripts.para_funnel.funnel import run_case, run_locked

    case = json.loads(args.order.read_text(encoding="utf-8"))
    return _emit((run_locked if case["lane"] == "locked" else run_case)(args.path, case, args.work))


def _report(args: argparse.Namespace) -> int:
    from scripts.para_funnel.report import render

    args.out.write_text(render(read_rows(args.cases), read_rows(args.results), read_rows(args.groups)), encoding="utf-8", newline="\n")
    return 0


def _pin(args: argparse.Namespace) -> int:
    from scripts.para_funnel.split import pinned

    chosen = pinned(read_rows(args.results)[1:])
    args.out.write_text("[\n" + ",\n".join(json.dumps(row, ensure_ascii=False) for row in chosen) + "\n]\n", encoding="utf-8", newline="\n")
    print(f"{len(chosen)} cases")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="scripts.para_funnel", description=(__doc__ or "").splitlines()[0])
    commands = parser.add_subparsers(required=True)

    def command(name: str, call: Callable[[argparse.Namespace], int], *paths: str, timeout: float = 0) -> argparse.ArgumentParser:
        sub = commands.add_parser(name)
        for path in paths:
            sub.add_argument(f"--{path}", type=Path, required=True)
        if timeout:
            sub.add_argument("--timeout", type=float, default=timeout)
            sub.add_argument("--workers", type=int, default=6)
        sub.set_defaults(call=call)
        return sub

    command("groups", _groups, "census", "corpus", "out", timeout=120)
    command("freeze", _freeze, "census", "corpus", "out", timeout=60).add_argument("--files", type=int, default=6)
    command("run", _run, "cases", "corpus", "out", timeout=150).add_argument("--only", default="")
    command("report", _report, "cases", "results", "groups", "out")
    command("pin", _pin, "results", "out")
    one = command("one-groups", _child_groups)
    one.add_argument("path", type=Path)
    one.add_argument("pages")
    one = command("one-points", _child_points)
    one.add_argument("path", type=Path)
    one.add_argument("sha")
    one.add_argument("pages")
    one = command("one-case", _child_case)
    for name in ("path", "order", "work"):
        one.add_argument(name, type=Path)
    args = parser.parse_args(argv)
    return args.call(args)


if __name__ == "__main__":
    raise SystemExit(main())
