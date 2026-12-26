"""Runs sequences in child processes and shrinks a failing one."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import Any

from scripts.seqfuzz.ops import Op, dumps
from scripts.seqfuzz.shrink import ShrinkResult, shrink

ROOT = Path(__file__).resolve().parents[2]


def run_sequence(
    case: str, ops: Sequence[Op], *, timeout: float = 600.0, lean: bool = False, no_known: bool = False,
    faults: Iterable[str] = (), ignore: Iterable[str] = (),
) -> dict[str, Any]:
    """One sequence in a fresh process and a fresh directory (removed afterwards, temporary files included).

    ``no_known`` stops at the defects on record too, except the violation codes in ``ignore``.

    ``status``: ``ok`` | ``violation`` | ``crash`` (the process died) | ``timeout`` | ``harness`` (the fuzzer failed: says
    nothing about the app)."""
    workdir = Path(tempfile.mkdtemp(prefix="seqfuzz_"))
    try:
        temporary = workdir / "tmp"
        temporary.mkdir()
        spec = workdir / "spec.json"
        spec.write_text(json.dumps({"case": case, "ops": dumps(ops), "workdir": str(workdir), "lean": lean,
                                    "no_known": no_known, "faults": list(faults),
                                    "ignore": list(ignore)}), encoding="utf-8")
        environment = {**os.environ, "PYTHONPATH": str(ROOT), "PYTHONIOENCODING": "utf-8", "PYTHONFAULTHANDLER": "1",
                       **{name: str(temporary) for name in ("TEMP", "TMP", "TMPDIR")}}
        environment.pop("PDF_EDITOR_VECTOR_EDIT", None)
        with open(workdir / "output.log", "wb") as log:
            try:
                code = subprocess.run(
                    [sys.executable, "-m", "scripts.seqfuzz.child", str(spec)], cwd=ROOT, env=environment,
                    stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT, timeout=timeout,
                ).returncode
            except subprocess.TimeoutExpired:
                code = None
        answer = workdir / "result.json"
        unread = ""
        if answer.is_file():
            try:
                return json.loads(answer.read_text(encoding="utf-8"))
            except ValueError as exc:  # cut off: a kill or a crash while the child wrote it
                unread = f"result.json cannot be read: {exc}"
        kind = "timeout" if code is None else "harness" if unread and code == 0 else "crash"
        tail = (workdir / "output.log").read_bytes()[-1500:].decode("utf-8", "replace")
        violations = [] if kind == "harness" else [
            {"signature": f"{kind.upper()}/process", "code": kind.upper(), "kind": "process", "at": -1, "detail": f"exit code {code}"}]
        return {"status": kind, "known": {}, "steps": [], "tail": tail, "violations": violations, **({"error": unread} if unread else {})}
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


def signature(result: dict[str, Any]) -> str | None:
    """The first violation's signature; None when the run is fine or the harness failed."""
    if result["status"] in ("ok", "harness") or not result["violations"]:
        return None
    return result["violations"][0]["signature"]


def shrink_failure(case: str, ops: Sequence[Op], wanted: str, *, max_runs: int = 120, **options: Any) -> ShrinkResult:
    """Shrink ``ops`` keeping the failure ``wanted``."""
    def still_fails(candidate: list[Op]) -> bool:
        return signature(run_sequence(case, candidate, **options)) == wanted

    return shrink(ops, still_fails, max_runs=max_runs)
