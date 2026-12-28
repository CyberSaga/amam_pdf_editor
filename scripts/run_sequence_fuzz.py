"""Random operation sequences against the real app, with automatic shrinking (U2).

    python scripts/run_sequence_fuzz.py run --cases synthetic,cad --seeds 0-9 --length 14 --out tmp/u2/run1
    python scripts/run_sequence_fuzz.py replay tmp/u2/run1/synthetic-3.json
    python scripts/run_sequence_fuzz.py soak --cases synthetic --cycles 30 --out tmp/u2/soak
    python scripts/run_sequence_fuzz.py cases

Every sequence runs in its own process on its own copy of the document; nothing under ``test_files/`` is written.  A
failing sequence is saved, shrunk and confirmed in a fresh process; ``summary.json`` holds the per-operation counts (a
clean run says nothing about an operation that was never applied)."""
from __future__ import annotations

import argparse
import json
import sys
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.seqfuzz import ops as ops_mod  # noqa: E402
from scripts.seqfuzz.corpus import CASES  # noqa: E402
from scripts.seqfuzz.runner import run_sequence, shrink_failure, signature  # noqa: E402


def _seeds(text: str) -> list[int]:
    out: list[int] = []
    for part in text.split(","):
        first, _, last = part.partition("-")
        out.extend(range(int(first), int(last or first) + 1))
    return out


def _one(case: str, seed: int, args: argparse.Namespace, out: Path) -> dict[str, Any]:
    kinds = args.kinds.split(",") if args.kinds else ops_mod.KINDS
    steps = ops_mod.generate(seed, args.length, pages=len(CASES[case].pages), kinds=kinds)
    options = {"timeout": args.timeout, "no_known": args.no_known}
    began = time.monotonic()
    result = run_sequence(case, steps, **options)
    record = {"case": case, "seed": seed, "ops": ops_mod.dumps(steps), "result": result,
              "seconds": round(time.monotonic() - began, 1)}
    wanted = signature(result)
    if wanted and args.shrink_runs:
        at = result["violations"][0]["at"]
        kept = steps[: at + 1] if 0 <= at < len(steps) else steps
        record["shrunk"] = {"error": "the failure did not repeat"}
        for start in ([kept, steps] if kept != steps else [steps]):
            try:
                small = shrink_failure(case, start, wanted, max_runs=args.shrink_runs, **options)
            except ValueError:  # ``start`` does not fail
                continue
            again = run_sequence(case, small.ops, **options)
            lean = run_sequence(case, small.ops, lean=True, **options)
            record["shrunk"] = {
                "ops": ops_mod.dumps(small.ops), "runs": small.runs, "one_minimal": not small.exhausted,
                "confirmed": signature(again) == wanted, "confirmed_lean": signature(lean) == wanted,
                "violations": again["violations"]}
            break
    (out / f"{case}-{seed}.json").write_text(json.dumps(record, ensure_ascii=False, indent=1), encoding="utf-8")
    line = f"{case:17} seed {seed:4} {result['status']:9} {record['seconds']:6.1f}s {wanted or result.get('error', '')}"
    if "shrunk" in record:
        small_ops = record["shrunk"].get("ops")
        line += " -> " + (" ".join(ops_mod.Op(**o).label() for o in small_ops) if small_ops else record["shrunk"]["error"])
    print(line, flush=True)
    return record


def _summary(records: list[dict[str, Any]]) -> dict[str, Any]:
    matrix: dict[str, dict[str, dict[str, int]]] = {}
    known: dict[str, Counter[str]] = {}
    for record in records:
        for row in record["result"]["steps"]:
            kind = row["op"].partition("@")[0]
            cell = matrix.setdefault(record["case"], {}).setdefault(kind, {})
            cell[row["state"]] = cell.get(row["state"], 0) + 1
        for name, codes in record["result"]["known"].items():
            known.setdefault(name, Counter()).update(codes)
    return {
        "sequences": len(records), "status": dict(Counter(r["result"]["status"] for r in records)),
        "signatures": dict(Counter(s for r in records if (s := signature(r["result"])))), "known": {name: dict(codes) for name, codes in known.items()}, "steps": matrix}


# One cycle ends with a closed and reopened document, so a healthy process is back where the cycle began.
SOAK_CYCLE = (
    ops_mod.op("ocr_apply", 0, 0.5), ops_mod.op("text_edit", 0, 0.3), ops_mod.op("vector_delete", 0, 0.4),
    ops_mod.op("table_delete"), ops_mod.op("watermark", 0, 0.5), ops_mod.op("rotate"),
    ops_mod.op("undo"), ops_mod.op("undo"), ops_mod.op("redo"), ops_mod.op("redo"),
    ops_mod.op("save_reopen", variant="save"), ops_mod.op("tab_detach"),
    ops_mod.op("undo"), ops_mod.op("watermark", 0, 0.0, "remove"), ops_mod.op("save_reopen"),
)


def _growth(values: list[int]) -> dict[str, float]:
    """Growth per cycle over the second half of the run (the first half warms caches): a least-squares slope."""
    tail = values[len(values) // 2:]
    middle, mean = (len(tail) - 1) / 2, sum(tail) / len(tail)
    slope = sum((i - middle) * (v - mean) for i, v in enumerate(tail)) / sum((i - middle) ** 2 for i in range(len(tail)))
    return {"first": values[0], "half": tail[0], "last": values[-1], "per_cycle": round(slope, 2)}


def _soak(case: str, args: argparse.Namespace) -> dict[str, Any]:
    cycle = tuple(ops_mod.parse(label) for label in args.cycle.split()) or SOAK_CYCLE
    result = run_sequence(case, cycle * args.cycles, timeout=args.timeout, lean=args.lean)
    ends = result["steps"][len(cycle) - 1:: len(cycle)]
    report = {"case": case, "cycles": len(ends), "status": result["status"], "violations": result["violations"],
              "error": result.get("error"), "states": dict(Counter(f"{r['op'].partition('@')[0]}={r['state']}" for r in result["steps"]))}
    if len(ends) >= 4:
        report["growth"] = {name: _growth([r[name] for r in ends]) for name in ("handles", "gdi", "user", "private_kib") if name in ends[0]}
    (args.out / f"soak-{case}.json").write_text(json.dumps({**report, "steps": result["steps"]}, ensure_ascii=False), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False), flush=True)
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("cases")
    run = commands.add_parser("run")
    run.add_argument("--cases", default="synthetic")
    run.add_argument("--seeds", default="0-4")
    run.add_argument("--length", type=int, default=14)
    run.add_argument("--kinds", default="")
    run.add_argument("--jobs", type=int, default=3)
    run.add_argument("--shrink-runs", type=int, default=80)
    run.add_argument("--out", type=Path, required=True)
    soak = commands.add_parser("soak")
    soak.add_argument("--cases", default="synthetic")
    soak.add_argument("--cycles", type=int, default=30)
    soak.add_argument("--cycle", default="", help='other steps for the cycle, e.g. "rotate:90 undo save_reopen:reopen"')
    soak.add_argument("--lean", action="store_true", help="leave out the checks that copy the document")
    soak.add_argument("--jobs", type=int, default=3)
    soak.add_argument("--timeout", type=float, default=1800.0)
    soak.add_argument("--out", type=Path, required=True)
    replay = commands.add_parser("replay")
    replay.add_argument("record", type=Path)
    replay.add_argument("--full", action="store_true", help="the original sequence, not the shrunk one")
    replay.add_argument("--lean", action="store_true")
    for sub in (run, replay):
        sub.add_argument("--timeout", type=float, default=600.0)
        sub.add_argument("--no-known", action="store_true", help="stop at defects on record too")
    args = parser.parse_args(argv)
    if args.command == "cases":
        for case in CASES.values():
            print(f"{case.name:17} {'' if case.available else 'MISSING '}{case.traits}")
        return 0
    if args.command == "replay":
        record = json.loads(args.record.read_text(encoding="utf-8"))
        rows = record["ops"] if args.full else record.get("shrunk", {}).get("ops", record["ops"])
        result = run_sequence(record["case"], ops_mod.loads(rows), timeout=args.timeout, lean=args.lean, no_known=args.no_known)
        print(json.dumps(result, ensure_ascii=False, indent=1))
        return 0 if result["status"] == "ok" else 1
    if args.command == "soak":
        args.out.mkdir(parents=True, exist_ok=True)
        with ThreadPoolExecutor(max_workers=args.jobs) as pool:
            reports = list(pool.map(lambda name: _soak(name, args), args.cases.split(",")))
        return 0 if all(r["status"] == "ok" for r in reports) else 1
    names = list(CASES) if args.cases == "all" else args.cases.split(",")
    missing = [n for n in names if not CASES[n].available]
    if missing:
        print("no source file for: " + ", ".join(missing))
        names = [n for n in names if n not in missing]
    args.out.mkdir(parents=True, exist_ok=True)
    with ThreadPoolExecutor(max_workers=args.jobs) as pool:
        records = list(pool.map(lambda job: _one(*job, args, args.out), [(n, s) for s in _seeds(args.seeds) for n in names]))
    summary = _summary(records)
    summary["missing"] = missing
    (args.out / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False))
    return 0 if set(summary["status"]) <= {"ok"} else 1


if __name__ == "__main__":
    raise SystemExit(main())
