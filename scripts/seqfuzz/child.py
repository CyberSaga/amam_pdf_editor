"""One sequence in its own process: ``python -m scripts.seqfuzz.child <spec.json>``.  The spec names the case, the steps
and the work directory; the result goes to ``result.json`` there.  A harness error is reported as one."""
from __future__ import annotations

import json
import os
import sys
import traceback
from pathlib import Path


def _isolate(workdir: Path) -> None:
    """Before any app import: no screen, no render child, no write to the user's real preferences or print log."""
    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    os.environ["PDF_EDITOR_RENDER_WORKER"] = "thread"
    os.environ["PDF_EDITOR_RENDER_WORKERS"] = "1"
    os.environ["PDF_EDITOR_PRINT_LOG"] = os.devnull
    from utils import preferences

    def ini(name: str):
        def make():
            from PySide6.QtCore import QSettings

            return QSettings(str(workdir / f"{name}.ini"), QSettings.Format.IniFormat)
        return make

    for factory in ("_make_default_store", "_make_legacy_store"):
        if not callable(getattr(preferences, factory, None)):
            raise RuntimeError(f"utils.preferences.{factory} is gone: the run would write the user's preferences")
        setattr(preferences, factory, ini(factory.strip("_")))


def main(argv: list[str]) -> int:
    spec = json.loads(Path(argv[0]).read_text(encoding="utf-8"))
    workdir = Path(spec["workdir"])
    result: dict = {"status": "harness", "violations": [], "known": {}, "steps": []}
    driver = None
    try:
        _isolate(workdir)
        from scripts.seqfuzz import faults, ops
        from scripts.seqfuzz.corpus import CASES
        from scripts.seqfuzz.driver import Driver
        from scripts.seqfuzz.known import count, known

        driver = Driver(CASES[spec["case"]], workdir, lean=bool(spec.get("lean")))
        for name in spec.get("faults", ()):
            faults.FAULTS[name](driver)
        skip = set(spec.get("ignore", ()))
        judge = (lambda v: "ignored" if v.code in skip else None) if spec.get("no_known") else known
        result = driver.run(ops.loads(spec["ops"]), judge)
        for violation in driver.close():
            name = judge(violation)
            if name:
                count(result["known"], name, violation)
                continue
            result["status"] = "violation"
            result["violations"].append({"signature": violation.signature, "code": violation.code, "kind": violation.kind,
                                         "at": len(spec["ops"]), "detail": violation.detail})
    except BaseException as exc:  # noqa: BLE001 - every way out must leave a result
        result = {**result, "status": "harness", "step": driver.step.label() if driver else "", "error": f"{type(exc).__name__}: {exc}", "trace": traceback.format_exc()[-3000:]}
    (workdir / "result.json").write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
    sys.stdout.flush()
    os._exit(0)  # Qt's own teardown order is not the subject


if __name__ == "__main__":
    main(sys.argv[1:])
