"""Census runner: ``run`` measures the corpus into a JSONL file, ``report`` turns that file into tables.

usage (from the repo root; the corpus is read-only)::

    python -m scripts.layout_census run --corpus test_files --out <records.jsonl> [--pages 8] [--workers 6]
        [--timeout 120] [--only <substring>] [--sample <n per tree>]
    python -m scripts.layout_census report --records <records.jsonl> --out <tables.md>

Every file is measured in its own child process: a crash or a hang of the PDF library becomes a named row
(``crash`` / ``timeout``) and stays in the denominator.  A second ``run`` with the same ``--out`` skips files already
measured with the same page cap, so an interrupted run resumes.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import random
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while chunk := stream.read(1 << 20):
            digest.update(chunk)
    return digest.hexdigest()


def corpus_files(corpus: Path) -> list[dict]:
    """One row per PDF file name, byte-identical copies named after the first of them."""
    first: dict[str, str] = {}
    rows = []
    for path in sorted(p for p in corpus.rglob("*") if p.suffix.lower() == ".pdf" and p.is_file()):
        relative = path.relative_to(corpus).as_posix()
        sha = _sha256(path)
        row = {"path": relative, "sha": sha[:16], "tree": relative.split("/")[0] if "/" in relative else "local", "size": path.stat().st_size}
        if sha in first:
            row["duplicate_of"] = first[sha]
        else:
            first[sha] = relative
        rows.append(row)
    return rows


def _measure_in_child(corpus: Path, row: dict, pages: int, timeout: float) -> dict:
    command = [sys.executable, "-m", "scripts.layout_census", "one", str(corpus / row["path"]), "--pages", str(pages)]
    try:
        done = subprocess.run(command, cwd=ROOT, capture_output=True, timeout=timeout)
    except subprocess.TimeoutExpired as expired:
        return {**row, "status": "timeout", **_last_progress(expired.stdout)}
    if done.returncode == 0:
        return {**row, **json.loads(done.stdout.splitlines()[-1])}
    return {**row, "status": "crash", "detail": f"exit {done.returncode}", **_last_progress(done.stdout)}


def _last_progress(stdout: bytes | None) -> dict:
    """The producer strings and finished pages a killed child had already printed."""
    for line in reversed((stdout or b"").splitlines()):
        try:
            record = json.loads(line)
        except ValueError:
            continue
        record.pop("status", None)
        return record
    return {"pages": [], "paras": []}


def _run(args: argparse.Namespace) -> int:
    corpus = args.corpus.resolve()
    rows = [r for r in corpus_files(corpus) if not args.only or args.only in r["path"]]
    if args.sample:
        chosen = []
        for tree in sorted({r["tree"] for r in rows}):
            members = [r for r in rows if r["tree"] == tree and "duplicate_of" not in r]
            chosen += random.Random(5).sample(members, min(args.sample, len(members)))
        rows = chosen
    done = set()
    if args.out.exists():
        with args.out.open(encoding="utf-8") as stream:
            done = {(r["path"], r["sha"], r["page_cap"]) for r in map(json.loads, stream)}
    todo = [r for r in rows if (r["path"], r["sha"], args.pages) not in done]
    print(f"{len(rows)} files, {len(todo)} to measure", flush=True)
    with args.out.open("a", encoding="utf-8", newline="\n") as out, ThreadPoolExecutor(args.workers) as pool:
        futures = []
        for row in todo:
            if "duplicate_of" in row:
                out.write(json.dumps({**row, "page_cap": args.pages, "status": "duplicate"}, ensure_ascii=False) + "\n")
            else:
                futures.append(pool.submit(_measure_in_child, corpus, row, args.pages, args.timeout))
        for number, future in enumerate(as_completed(futures), 1):
            out.write(json.dumps({**future.result(), "page_cap": args.pages}, ensure_ascii=False) + "\n")
            out.flush()
            if number % 200 == 0:
                print(f"{number}/{len(futures)}", flush=True)
    return 0


def _one(args: argparse.Namespace) -> int:
    from scripts.layout_census.measure import measure_file

    stream = sys.stdout.buffer

    def emit(record: dict) -> None:
        stream.write(json.dumps(record, ensure_ascii=False).encode("utf-8", "replace") + b"\n")
        stream.flush()

    emit(measure_file(args.path, args.pages, progress=emit))
    return 0


def _report(args: argparse.Namespace) -> int:
    from scripts.layout_census.report import render

    with args.records.open(encoding="utf-8") as stream:
        text = render([json.loads(line) for line in stream])
    args.out.write_text(text, encoding="utf-8", newline="\n")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="scripts.layout_census", description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(required=True)
    run = commands.add_parser("run")
    run.add_argument("--corpus", type=Path, required=True)
    run.add_argument("--out", type=Path, required=True)
    run.add_argument("--pages", type=int, default=8)
    run.add_argument("--workers", type=int, default=6)
    run.add_argument("--timeout", type=float, default=120.0)
    run.add_argument("--only", default="")
    run.add_argument("--sample", type=int, default=0)
    run.set_defaults(call=_run)
    one = commands.add_parser("one")
    one.add_argument("path", type=Path)
    one.add_argument("--pages", type=int, default=8)
    one.set_defaults(call=_one)
    report = commands.add_parser("report")
    report.add_argument("--records", type=Path, required=True)
    report.add_argument("--out", type=Path, required=True)
    report.set_defaults(call=_report)
    args = parser.parse_args(argv)
    return args.call(args)


if __name__ == "__main__":
    raise SystemExit(main())
