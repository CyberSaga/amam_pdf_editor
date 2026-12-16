"""A click that picks nothing for a reason (vector delete UI step 6a): timed out (D9) or unresolved (D11).

Unlike a blank click, which clears the selection under `replace`, these keep the live selection and its token and
tell the caller why (`VectorSelectionInfo.no_pick_reason`).  Red first.
"""

from __future__ import annotations

import itertools
import sys
from pathlib import Path

import fitz
import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from model.object_requests import VectorSelectionQuery  # noqa: E402
from model.pdf_model import PDFModel  # noqa: E402
from model.vector_paths import index as vector_queries  # noqa: E402
from model.vector_paths.scan import scan_page  # noqa: E402

# a grey fill, a clipped round dot over it whose clip misses it (MuPDF draws nothing there), and a line elsewhere
BODY = (b"0.8 g 100 100 100 100 re f q 0 0 10 10 re W n 0 G 8 w 1 J 120 120 m 130 120 l 150 150 m h S Q "
        b"0 0 0 RG 1 w 20 370 m 120 370 l S")
LINE = (70.0, 30.0)  # visual (page 300 x 400, no rotation: y flips)
FILL = (180.0, 220.0)  # inside the fill, away from the dot
DOT = (150.0, 250.0)
BLANK = (250.0, 380.0)


def _open(tmp_path: Path) -> PDFModel:
    doc = fitz.open()
    page = doc.new_page(width=300, height=400)
    page.insert_text((5, 5), " ")
    doc.update_stream(page.get_contents()[0], BODY)
    path = tmp_path / "a.pdf"
    doc.save(path)
    doc.close()
    model = PDFModel()
    model.open_pdf(str(path))
    streams, frame, _capture = model.vector_page_source(1)
    model.install_vector_index(1, scan_page(list(streams), frame))
    return model


def _click(model: PDFModel, at: tuple[float, float], combine: str = "replace"):
    x, y = at
    return model.vector_select(VectorSelectionQuery(1, (x, y, x, y), 3.0, "click", combine))


def _selected_line(model: PDFModel):
    info = _click(model, LINE)
    assert info.count == 1 and info.no_pick_reason is None
    assert model.vector_selection_mask().tolist() == [False, False, False, True]
    return info


@pytest.mark.parametrize("combine", ["replace", "toggle"])
def test_a_timed_out_click_keeps_the_selection_and_says_so(tmp_path, monkeypatch, combine):
    model = _open(tmp_path)
    try:
        first = _selected_line(model)
        ticks = itertools.count(0.0, 1.0)  # each reading one second later: past the deadline at the first row
        monkeypatch.setattr(vector_queries, "_clock", lambda: next(ticks))
        info = _click(model, FILL, combine)
        assert info.no_pick_reason == "timed_out"
        assert model.vector_selection_mask().tolist() == [False, False, False, True]
        assert model.vector_selection_page(first.token) == 1  # the displayed token is still the live selection
    finally:
        model.close()


def test_an_unresolved_click_keeps_the_selection_and_says_so(tmp_path):
    model = _open(tmp_path)
    try:
        first = _selected_line(model)
        info = _click(model, DOT)
        assert info.no_pick_reason == "unresolved"
        assert model.vector_selection_mask().tolist() == [False, False, False, True]
        assert model.vector_selection_page(first.token) == 1
    finally:
        model.close()


def test_a_no_pick_click_reports_the_live_token_or_zero_when_the_selection_died(tmp_path):
    model = _open(tmp_path)
    try:
        first = _selected_line(model)
        assert _click(model, DOT).token == first.token  # alive: the caller keeps showing it
        streams, frame, _capture = model.vector_page_source(1)
        model.install_vector_index(1, scan_page(list(streams), frame))  # a new index (as after a cache eviction)
        assert model.vector_selection_page(first.token) is None
        info = _click(model, DOT)
        assert info.no_pick_reason == "unresolved" and info.token == 0  # dead: the caller clears what it shows
    finally:
        model.close()


def test_a_blank_click_still_clears_and_a_hit_still_replaces(tmp_path):
    model = _open(tmp_path)
    try:
        _selected_line(model)
        blank = _click(model, BLANK)
        assert blank.no_pick_reason is None and blank.count == 0
        assert model.vector_selection_mask().tolist() == [False] * 4
        hit = _click(model, FILL)
        assert hit.no_pick_reason is None and model.vector_selection_mask().tolist() == [True, False, False, False]
    finally:
        model.close()
