"""PERF-1: the origin-mask ring measure stays inside the 50 ms frame budget.

Moved from test_text_commit_editor_mouse_gestures.py (suite-runtime step 6), body unchanged; it takes ``qapp`` so a
QApplication exists, as it did among its old neighbours.  It asserts a wall-clock bound with ~3.6x headroom, so it
runs with no other Qt child alive, while that 340 s file runs beside them (plans/suite-runtime-step6-qt-parallel.md
2.2).
"""
from __future__ import annotations

import os
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest  # noqa: E402
from PySide6.QtCore import QRect  # noqa: E402
from PySide6.QtGui import QColor, QImage  # noqa: E402

from view.text_editing import _MASK_RING_THICKNESS_PX, _qimage_ring_nonuniform_ratio  # noqa: E402

pytestmark = pytest.mark.qt_serial  # asserts one ring measure < 50 ms (measured ~14 ms): contention breaks it


@pytest.mark.parametrize("w, h", [(1500, 72), (4000, 192), (3600, 2000)])
def test_ring_nonuniform_ratio_cost_follows_the_ring_not_the_span_area(qapp, w: int, h: int) -> None:
    """PERF-1: it runs on the UI thread on the first grip-drag frame and on every re-render of
    the origin page.  A paragraph at zoom 4 / DPR 2 is millions of pixels but only a ~3 px ring
    matters: it must stay far under the 50 ms frame budget (the pixelColor loop took 0.5-0.9 s)."""
    img = QImage(w, h, QImage.Format_RGBA8888)
    img.fill(QColor(255, 255, 255))
    inner = QRect(3, 3, w - 6, h - 6)
    _qimage_ring_nonuniform_ratio(img, inner, _MASK_RING_THICKNESS_PX, (255.0, 255.0, 255.0))  # warm-up
    t0 = time.perf_counter()
    ratio = _qimage_ring_nonuniform_ratio(img, inner, _MASK_RING_THICKNESS_PX, (255.0, 255.0, 255.0))
    dt = time.perf_counter() - t0
    assert ratio == 0.0
    assert dt < 0.05, f"{w}x{h} ring measure took {dt * 1000:.1f} ms"
