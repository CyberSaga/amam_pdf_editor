"""U3 probe: how often one F5 fits and rebuilds the continuous scene, and whether the calls nest.

Run: ... probe_fullscreen.py FILE [platform]
"""
from __future__ import annotations

import os
import sys
import time
from pathlib import Path

os.environ["QT_QPA_PLATFORM"] = sys.argv[2] if len(sys.argv) > 2 else "offscreen"
ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT), str(ROOT / "test_scripts")]

from PySide6.QtWidgets import QApplication  # noqa: E402

app = QApplication([])
from controller.pdf_controller import PDFController  # noqa: E402
from model.pdf_model import PDFModel  # noqa: E402
from view.pdf_view import PDFView  # noqa: E402

model, view = PDFModel(), PDFView()
controller = PDFController(model, view)
view.controller = controller
controller.activate()
depth, log = [0, 0], []


def watch(owner, name):
    original = getattr(owner, name)

    def wrapper(*a, **kw):
        depth[0] += 1
        depth[1] = max(depth[1], depth[0])
        t0 = time.perf_counter()
        try:
            return original(*a, **kw)
        finally:
            depth[0] -= 1
            log.append((name, round((time.perf_counter() - t0) * 1000, 1), round(view.scale, 4)))

    setattr(owner, name, wrapper)


watch(controller, "handle_fullscreen_view_resized")
watch(controller, "change_scale")
watch(view, "initialize_continuous_placeholders")


def spin(seconds):
    end = time.perf_counter() + seconds
    while time.perf_counter() < end:
        app.processEvents()
        time.sleep(0.002)


view.show()
controller.open_pdf(sys.argv[1])
spin(2)
for turn in range(3):
    for name in ("enter_fullscreen", "exit_fullscreen"):
        log.clear()
        depth[1] = 0
        t0 = time.perf_counter()
        getattr(controller, name)()
        returned = round((time.perf_counter() - t0) * 1000, 1)
        spin(1.0)
        rebuilds = [e for e in log if e[0] == "initialize_continuous_placeholders"]
        print(f"{name} #{turn}: returned={returned} ms rebuilds={len(rebuilds)} max_depth={depth[1]} {rebuilds}", flush=True)
os._exit(0)
