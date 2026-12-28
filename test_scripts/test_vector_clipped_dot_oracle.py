"""Clipped round-cap dots against the full-page render (plan vector-delete-ui step 2).

The oracle is the real page drawn whole, with and without each row's paint (paint replaced by `n`): a row is visible
at the click when removing it changes a pixel within the click tolerance.  A click may pick the topmost visible row
or nothing, never a row the page does not show there.  MuPDF draws a clipped `m h` dot only when the clip holds it
and the rest of its path (measured 11-30); the index does not keep the clip, so such a dot is unresolved.
"""
from __future__ import annotations

import itertools

import fitz
import numpy as np
import pytest

from model.pdf_content_ops import page_user_space_matrix
from model.vector_paths import probe
from model.vector_paths.index import select, select_counting_skipped, select_with_reason
from model.vector_paths.scan import scan_page

ZOOM = 4
CLIPS = {"none": "", "holds-dot": "40 40 20 20 re W n ", "misses-dot": "0 0 10 10 re W n "}
OTHER = {"lone": "", "seg-in-clip": "45 45 m 47 45 l ", "seg-outside": "20 80 m 30 80 l "}
UNDER = {"paper": False, "grey-fill": True}


def _rows(clip: str, other: str, under: bool) -> list[tuple[str, str]]:
    """(path bytes, paint) per row, bottom first; the clip setter is its own row (`W n`)."""
    rows = [("0.8 g 0 0 100 100 re ", "f")] if under else []
    if clip:
        rows.append(("q " + clip[: -len("W n ")], "W n"))
    rows.append(((" " if clip else "q ") + f"0 G 8 w 1 J {other}50 50 m h ", "S"))
    return rows


def _body(rows: list[tuple[str, str]], drop: int | None) -> bytes:
    parts = [path + ("n" if i == drop and paint != "W n" else paint) for i, (path, paint) in enumerate(rows)]
    return (" ".join(parts) + " Q").encode()


def _page(body: bytes):
    doc = fitz.open()
    page = doc.new_page(width=100, height=100)
    xref = doc.get_new_xref()
    doc.update_object(xref, "<< >>")
    doc.update_stream(xref, body)
    doc.xref_set_key(page.xref, "Contents", f"{xref} 0 R")
    return doc, doc[0], (doc.xref_stream(xref),)


def _pixels(body: bytes) -> np.ndarray:
    _doc, page, _ = _page(body)
    pix = page.get_pixmap(matrix=fitz.Matrix(ZOOM, ZOOM), alpha=False)
    return np.frombuffer(pix.samples, np.uint8).reshape(pix.height, pix.width, pix.n).copy()


def _visible_rows(rows, x: float, y: float, tol: float) -> list[int]:
    """Rows (by position in `rows`) whose paint changes a full-page pixel within tol of the unrotated point."""
    full = _pixels(_body(rows, None))
    ys, xs = np.mgrid[0 : full.shape[0], 0 : full.shape[1]]
    cx, cy = (xs + 0.5) / ZOOM, (ys + 0.5) / ZOOM  # page space (y down); the page is 100 x 100 with no rotation
    near = (cx - x) ** 2 + (cy - (100 - y)) ** 2 <= tol * tol
    out = []
    for i, (_path, paint) in enumerate(rows):
        if paint == "W n":
            continue
        changed = (np.abs(full.astype(int) - _pixels(_body(rows, i)).astype(int)) >= probe.VISIBLE).any(axis=2)
        if (changed & near).any():
            out.append(i)
    return out


@pytest.mark.parametrize("via", ["select", "counting"])
@pytest.mark.parametrize("fast", [False, True], ids=["G", "F"])
@pytest.mark.parametrize(("clip", "other", "under"), list(itertools.product(CLIPS, OTHER, UNDER)))
def test_a_click_on_a_clipped_dot_never_picks_what_the_page_does_not_show(clip, other, under, fast, via):
    rows = _rows(CLIPS[clip], OTHER[other], UNDER[under])
    body = _body(rows, None)
    _doc, page, streams = _page(body)
    index = scan_page(streams, page_user_space_matrix(page), accelerated=fast)
    assert len(index.paths) == len(rows)
    ink = probe.PageInk(page, streams)
    visible = _visible_rows(rows, 50.0, 50.0, 3.0)
    if via == "select":
        picked = np.flatnonzero(select(index, (50, 50, 50, 50), 3.0, "click", ink=ink)).tolist()
    else:  # the production path (PDFModel.vector_select): both passes stop, nothing is counted as skipped
        mask, skipped = select_counting_skipped(index, (50, 50, 50, 50), 3.0, "click", ink=ink)
        picked = np.flatnonzero(mask).tolist()
        assert skipped == 0
    assert picked in ([[], [max(visible)]] if visible else [[]]), f"picked {picked}, page shows rows {visible} near the click"
    # pinned outcomes: unclipped dots follow the page; a stored clipped dot reached by the click is unresolved (D11);
    # a lone `m h` is never stored as a dot (MuPDF draws it nowhere), so the row beneath wins
    unresolved = clip != "none" and other != "lone"
    assert picked == ([] if unresolved or not visible else [max(visible)])


@pytest.mark.parametrize("fast", [False, True], ids=["G", "F"])
def test_a_non_editable_clipped_dot_stops_the_production_click_but_not_select(fast):
    """Slice review r1 should-fix 2 (pinned, D11): the production walk reaches countable rows, select() does not.

    A hidden-layer (IN_OC) clipped dot above an editable fill makes the production click unresolved (nothing picked,
    the selection kept), while select(), which walks editable rows only, picks the fill.  Neither picks ink the page
    does not show; the difference is documented on select_counting_skipped."""
    body = b"0.8 g 0 0 100 100 re f q 0 0 10 10 re W n /OC /x BDC 0 G 8 w 1 J 20 80 m 30 80 l 50 50 m h S EMC Q"
    _doc, page, streams = _page(body)
    index = scan_page(streams, page_user_space_matrix(page), accelerated=fast)
    ink = probe.PageInk(page, streams)
    mask, skipped, reason = select_with_reason(index, (50, 50, 50, 50), 3.0, "click", ink=ink)
    assert (np.flatnonzero(mask).tolist(), skipped, reason) == ([], 0, "unresolved")
    assert np.flatnonzero(select(index, (50, 50, 50, 50), 3.0, "click", ink=ink)).tolist() == [0]


REVIEW_R1_MF1 = {  # slice review r1 MF1 inputs (refuted): the clip holds the dot and a far segment
    "covered-unclipped-dot": [("1 0 0 RG 8 w 1 J 10 10 m 20 10 l 50 50 m h ", "S"), ("q 0 0 90 90 re ", "W n"),
                              (" 0 G 12 w 1 J 10 20 m 20 20 l 50 50 m h ", "S")],
    "clipped-dot-on-paper": [("q 0 0 90 90 re ", "W n"), (" 0 G 8 w 1 J 10 20 m 20 20 l 50 50 m h ", "S")],
}


@pytest.mark.parametrize("fast", [False, True], ids=["G", "F"])
@pytest.mark.parametrize("case", sorted(REVIEW_R1_MF1))
def test_a_clipped_dot_whose_segment_is_far_from_the_click_follows_the_page(case, fast):
    """The PITFALLS rule (clip holds dot and rest of path) is necessary, not sufficient: here MuPDF draws neither
    clipped dot, so the unclipped red dot is the visible row in the first case and nothing is in the second."""
    rows = REVIEW_R1_MF1[case]
    _doc, page, streams = _page(_body(rows, None))
    index = scan_page(streams, page_user_space_matrix(page), accelerated=fast)
    ink = probe.PageInk(page, streams)
    visible = _visible_rows(rows, 50.0, 50.0, 3.0)
    mask, _skipped, reason = select_with_reason(index, (50, 50, 50, 50), 3.0, "click", ink=ink)
    expected = [0] if case == "covered-unclipped-dot" else []
    assert (visible, np.flatnonzero(mask).tolist(), reason) == (expected, expected, None)


@pytest.mark.parametrize("fast", [False, True], ids=["G", "F"])
def test_the_second_pass_under_a_countable_row_keeps_the_unresolved_stop(fast):
    """Verification review r1 (injected defect D1 survived): when the topmost row at the click is countable (IN_OC),
    the second pass walks editable rows under the same deadline and stop; a clipped dot it reaches is unresolved, not
    a blank click (which would clear the selection and count the countable row as skipped)."""
    body = (b"0.8 g 0 0 100 100 re f q 40 40 20 20 re W n 0 G 8 w 1 J 20 80 m 30 80 l 50 50 m h S Q "
            b"/OC /x BDC 0 G 1 w 40 50 m 60 50 l S EMC")
    _doc, page, streams = _page(body)
    index = scan_page(streams, page_user_space_matrix(page), accelerated=fast)
    ink = probe.PageInk(page, streams)
    mask, skipped, reason = select_with_reason(index, (50, 50, 50, 50), 3.0, "click", ink=ink)
    assert (np.flatnonzero(mask).tolist(), skipped, reason) == ([], 0, "unresolved")
