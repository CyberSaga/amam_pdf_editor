"""Per-module ceilings for tests that leave a ``PDFView`` behind: the count may only go down.

The view guard of ``scripts/pytest_leak_guards.py`` is report-only because hundreds of existing tests leak.  This tool
turns one record-mode run into ceilings and judges the next run against them::

    PDF_EDITOR_LEAK_GUARD_REPORT=<abs path>.jsonl  python scripts/run_suite.py --full
    python -m scripts.view_leak_ratchet check <report.jsonl>     # exit 1 on a new leaking module or a higher count
    python -m scripts.view_leak_ratchet lower <report.jsonl>     # write the lower counts back; never raises one

Use ``lower`` only with the report of a run that finished: a run stopped halfway looks like fewer leaks, and the report
does not say whether the run ended.

A module that leaks less than its ceiling is reported so the ceiling gets lowered; it does not fail (a partial run
sees fewer tests).  The ceilings hold test module names and counts only.
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import defaultdict
from collections.abc import Iterable, Mapping
from pathlib import Path

CEILINGS = Path(__file__).resolve().parent / "view_leak_ceilings.json"


def leaking_tests(report: Iterable[str]) -> dict[str, int]:
    """Leaking test ids per module from a record-mode report (a rerun of a test counts once)."""
    tests: dict[str, set[str]] = defaultdict(set)
    for line in report:
        if line.strip():
            entry = json.loads(line)
            if entry["guard"] == "view":
                tests[entry["module"]].add(entry["nodeid"])
    return {module: len(ids) for module, ids in sorted(tests.items())}


def excess(found: Mapping[str, int], ceilings: Mapping[str, int]) -> list[str]:
    return [
        f"{module}: {count} tests leave a PDFView behind, ceiling {ceilings.get(module, 0)}"
        for module, count in sorted(found.items())
        if count > ceilings.get(module, 0)
    ]


def lowered(found: Mapping[str, int], ceilings: Mapping[str, int]) -> dict[str, int]:
    """The new ceilings after a whole run: never above the old ones, and a clean module leaves the list."""
    new = {module: min(ceiling, found.get(module, 0)) for module, ceiling in ceilings.items()}
    return {module: count for module, count in sorted(new.items()) if count}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m scripts.view_leak_ratchet")
    parser.add_argument("action", choices=("check", "lower", "seed"), help="seed: first ceilings, refused when a file exists")
    parser.add_argument("report", type=Path)
    parser.add_argument("--ceilings", type=Path, default=CEILINGS)
    args = parser.parse_args(argv)
    found = leaking_tests(args.report.read_text(encoding="utf-8").splitlines())
    if args.action != "check" and not found:
        parser.error("the report names no leaking test: an empty or aborted run is no evidence, edit the ceilings by hand")
    if args.action == "seed":
        if args.ceilings.exists():
            parser.error(f"{args.ceilings.name} exists; use lower")
        _write(args.ceilings, found)
        return 0
    ceilings = json.loads(args.ceilings.read_text(encoding="utf-8"))
    problems = excess(found, ceilings)
    for problem in problems:
        print(problem, file=sys.stderr)
    if problems:
        return 1
    below = {m: (found.get(m, 0), c) for m, c in ceilings.items() if found.get(m, 0) < c}
    print(f"{sum(found.values())} leaking tests in {len(found)} modules, all within their ceilings")
    if args.action == "lower":
        _write(args.ceilings, lowered(found, ceilings))
    elif below:
        print("ceilings that can go down after a whole run: " + ", ".join(f"{m} {c} -> {n}" for m, (n, c) in below.items()))
    return 0


def _write(path: Path, ceilings: Mapping[str, int]) -> None:
    path.write_text(json.dumps(ceilings, indent=1, sort_keys=True) + "\n", encoding="utf-8", newline="\r\n")


if __name__ == "__main__":
    raise SystemExit(main())
