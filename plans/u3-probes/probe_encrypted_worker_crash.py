"""U3 probe: the encrypted-file thumbnail test's own body, run without pytest, one process per run.

Arms: aes256 (as the test), aes128 (control).  The last printed step of a dead child names where it stopped.
Run: ... probe_encrypted_worker_crash.py ARM SECONDS
"""
from __future__ import annotations

import collections
import faulthandler
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def child(arm: str) -> None:
    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    sys.path[:0] = [str(ROOT), str(ROOT / "test_scripts")]
    faulthandler.enable()
    from PySide6.QtWidgets import QApplication

    app = QApplication([])
    import fitz
    import test_thumbnail_coordinator as t

    if arm == "aes128":
        fitz.PDF_ENCRYPT_AES_256 = fitz.PDF_ENCRYPT_AES_128

    def step(owner, name: str) -> None:
        real = getattr(owner, name)

        def wrapper(*a, **kw):
            print(f"in-{name}", flush=True)
            out = real(*a, **kw)
            print(f"after-{name}", flush=True)
            return out

        setattr(owner, name, wrapper)

    for name in ("save", "authenticate", "close"):
        step(fitz.Document, name)
    step(fitz.Page, "get_pixmap")
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        print("imported", flush=True)
        t.test_encrypted_file_worker_authenticates_with_captured_password(app, Path(tmp))
        print("END", flush=True)
    os._exit(0)


def main() -> int:
    if sys.argv[1] == "child":
        child(sys.argv[2])
        return 0
    start, seen, errors = time.perf_counter(), collections.Counter(), []
    while time.perf_counter() - start < float(sys.argv[2]):
        run = subprocess.run([sys.executable, __file__, "child", sys.argv[1]], capture_output=True, text=True,
                             errors="replace", timeout=120)
        seen[(f"0x{run.returncode & 0xFFFFFFFF:08X}", (run.stdout.splitlines() or ["(nothing)"])[-1])] += 1
        if run.returncode:
            errors.append(run.stderr[-1500:])
    print(sys.argv[1], dict(seen), *errors[:1])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
