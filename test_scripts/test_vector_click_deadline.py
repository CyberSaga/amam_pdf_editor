"""Per-click time limit on candidate traversal (plans/vector-delete-ui.md step 1, decisions D9).

A crafted page can put tens of thousands of distinct rows under one click; each costs a Python-level check, so an
unbounded walk freezes the window (measured 11-30: 30,000 rows about 1 s).  The walk stops at a wall-clock deadline
taken once per click (both passes of select_counting_skipped share it) and the click then picks NOTHING: falling
through to a lower row would pick ink that rows above it may cover.
"""
from __future__ import annotations

import time

import fitz
import numpy as np
import pytest

from model.pdf_content_ops import page_user_space_matrix
from model.vector_paths import index as vindex
from model.vector_paths import limits, probe
from model.vector_paths.scan import scan_page


def _page(rows: int):
    # bottom: a grey fill under the click point (50, 50); above it, open L-shaped strokes whose box covers the point
    # but whose segments stay 40 pt away, so every one is a candidate that the exact test rejects
    body = ["0.8 g 40 40 20 20 re f"]
    for k in range(rows):
        d = 0.001 * (k % 997)
        body.append(f"q 0 G 1 w {10 + d:.3f} 10 m 90 10 l 90 {90 - d:.3f} l S Q")
    doc = fitz.open()
    page = doc.new_page(width=100, height=100)
    x = doc.get_new_xref()
    doc.update_object(x, "<< >>")
    doc.update_stream(x, " ".join(body).encode())
    doc.xref_set_key(page.xref, "Contents", f"{x} 0 R")
    page = doc[0]
    streams = (doc.xref_stream(x),)
    return doc, page, streams, scan_page(streams, page_user_space_matrix(page))


class _Clock:
    """Returns 0 for the first `free` reads, then a time far past any deadline; counts reads."""

    def __init__(self, free: int) -> None:
        self.free, self.reads = free, 0

    def __call__(self) -> float:
        self.reads += 1
        return 0.0 if self.reads <= self.free else 1e6


def _count_row_hits(monkeypatch):
    calls = {"n": 0}
    real = vindex._row_hits

    def counted(*args, **kwargs):
        calls["n"] += 1
        return real(*args, **kwargs)

    monkeypatch.setattr(vindex, "_row_hits", counted)
    return calls


def test_the_limit_is_the_contracts():
    # the densest real CAD cell clicks in 33 ms in total (D8, 11-30): the limit must leave a slow machine room, and
    # plans/vector-delete-ui-acceptance.md promises 0.2 s (B7 step 7 verification review, mutant 7)
    assert limits.CLICK_DEADLINE_S == 0.2


@pytest.mark.parametrize("gated", [False, True])
def test_without_a_deadline_hit_the_fill_under_the_strokes_is_picked(gated):
    doc, page, streams, idx = _page(300)
    ink = probe.PageInk(page, streams) if gated else None
    mask = vindex.select(idx, (50, 50, 50, 50), 1.0, "click", ink=ink)
    assert np.flatnonzero(mask).tolist() == [0]
    doc.close()


@pytest.mark.parametrize("gated", [False, True])
def test_past_the_deadline_the_click_picks_nothing_and_stops_walking(monkeypatch, gated):
    doc, page, streams, idx = _page(300)
    ink = probe.PageInk(page, streams) if gated else None
    calls = _count_row_hits(monkeypatch)
    clock = _Clock(free=20)
    monkeypatch.setattr(vindex, "_clock", clock)
    mask, skipped = vindex.select_counting_skipped(idx, (50, 50, 50, 50), 1.0, "click", ink=ink)
    assert not mask.any() and skipped == 0  # never the fill underneath: rows above it were not all checked
    assert calls["n"] < 20  # the walk ended at the deadline, it did not finish the 300 rows
    assert clock.reads <= 21  # and no second pass started after it
    doc.close()


def test_plain_select_honours_the_deadline_too(monkeypatch):
    doc, page, streams, idx = _page(300)
    monkeypatch.setattr(vindex, "_clock", _Clock(free=5))
    assert not vindex.select(idx, (50, 50, 50, 50), 1.0, "click").any()
    doc.close()


def test_marquee_is_not_limited(monkeypatch):
    # touch/contain are vectorised (no per-row walk): a crafted dense spot stays selectable that way
    doc, page, streams, idx = _page(300)
    monkeypatch.setattr(vindex, "_clock", _Clock(free=0))
    assert vindex.select(idx, (35, 35, 65, 65), 0.0, "touch")[0]
    doc.close()


def test_thirty_thousand_overlapping_rows_click_within_the_limit():
    doc, page, streams, idx = _page(30_000)
    ink = probe.PageInk(page, streams)
    vindex.select_counting_skipped(idx, (50, 50, 50, 50), 1.0, "click", ink=ink)  # warm the per-index caches
    t = time.perf_counter()
    vindex.select_counting_skipped(idx, (50, 50, 50, 50), 1.0, "click", ink=ink)
    elapsed = time.perf_counter() - t
    assert elapsed < limits.CLICK_DEADLINE_S + 0.3, elapsed  # lenient: the render and set-up sit outside the walk
    doc.close()
