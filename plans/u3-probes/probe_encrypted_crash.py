"""U3 probe: which step of an AES-256 save / open / authenticate kills the process (0xC0000409)?  No Qt, no pytest.

The parent starts children that repeat one arm; a child prints the step it is about to run, so the last line of a
dead child names the step.  Arms: save (write only), auth (open and authenticate one good file), aes128 (control).
Run: ... probe_encrypted_crash.py ARM SECONDS
"""
from __future__ import annotations

import collections
import subprocess
import sys
import time

ROUNDS = 200


def child(arm: str) -> None:
    import fitz

    kind = fitz.PDF_ENCRYPT_AES_128 if arm == "aes128" else fitz.PDF_ENCRYPT_AES_256

    def make() -> bytes:
        doc = fitz.open()
        doc.new_page()
        data = doc.tobytes(encryption=kind, owner_pw="owner-secret", user_pw="user-secret")
        doc.close()
        return data

    if arm == "auth":
        print("make", flush=True)
        data = make()
    for i in range(ROUNDS):
        if arm != "auth":
            print("save", i, flush=True)
            data = make()
        if arm != "save":
            print("open", i, flush=True)
            doc = fitz.open("pdf", data)
            print("authenticate", i, flush=True)
            assert doc.authenticate("user-secret")
            print("render", i, flush=True)
            doc[0].get_pixmap()
            doc.close()
    print("END", flush=True)


def main() -> int:
    if sys.argv[1] == "child":
        child(sys.argv[2])
        return 0
    arm, start = sys.argv[1], time.perf_counter()
    seen: collections.Counter = collections.Counter()
    while time.perf_counter() - start < float(sys.argv[2]):
        run = subprocess.run([sys.executable, __file__, "child", arm], capture_output=True, text=True, timeout=120)
        last = (run.stdout.splitlines() or ["(nothing)"])[-1].split()[0]
        seen[(f"0x{run.returncode & 0xFFFFFFFF:08X}", last)] += 1
    print(arm, "children by (exit code, last step):", dict(seen), f"rounds per child <= {ROUNDS}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
