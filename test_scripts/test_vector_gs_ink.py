"""Real MuPDF pixels and zero-tolerance vector selection for B7 ExtGState strokes."""

from __future__ import annotations

import math

import fitz
import numpy as np
import pytest

from model.vector_paths.extgstate import resolve_extgstate
from model.vector_paths.probe import PageInk
from model.vector_paths.index import select
from model.vector_paths.scan import PathFlag, scan_page


def _scan_and_render(stream, states, fast):
    with fitz.open() as doc:
        page = doc.new_page(width=300, height=120)
        doc.xref_set_key(page.xref, "Resources", f"<< /ExtGState << {states} >> >>")
        xref = doc.get_new_xref()
        doc.update_object(xref, "<< >>")
        doc.update_stream(xref, stream.encode("ascii"))
        doc.xref_set_key(page.xref, "Contents", f"{xref} 0 R")
        pix = page.get_pixmap(matrix=fitz.Matrix(4, 4), colorspace=fitz.csGRAY)
        streams = (doc.xref_stream(xref),)
        index = scan_page(
            streams, tuple(page.transformation_matrix), accelerated=fast,
            extgstate=resolve_extgstate(doc, page.xref),
        )
        ink = PageInk(doc[0], streams)
    assert index.scanner == ("F" if fast else "G")
    return index, pix, ink


def _assert_pick(index, pix, streams, x, pdf_y, expected_row, *, ink):
    y = 120 - pdf_y
    pixel = pix.pixel(4 * x, 4 * y)[0]
    assert pixel < 200 if ink else pixel == 255
    mask = select(index, (x, y, x, y), 0.0, "click", ink=streams)
    assert np.flatnonzero(mask).tolist() == [expected_row]


@pytest.mark.parametrize("fast", [False, True], ids=["G", "F"])
@pytest.mark.parametrize(
    "stream, states, x, y, ink, width",
    [
        ("/GS gs 40 50 m 100 50 l S", "/GS << /LW 12 >>", 70, 54, True, 12),
        ("/GS gs 8 w 20 20 m 30 20 l 50 50 m h S", "/GS << /LC 1 >>", 53, 50, True, 8),
        ("4 0 0 1 0 0 cm 1 J 8 w 20 20 m 30 20 l 50 50 m h S", "", 200, 55, False, 32),
        ("12 w 40 50 m 100 50 l S", "", 102, 50, False, 12),
        ("/GS gs 40 50 m 100 50 l S", "/GS << /LW 12 /LC 0 >>", 102, 50, False, 12),
        ("/GS gs 12 w [10 10] 0 d 40 50 m 100 50 l S", "/GS << /LW 12 >>", 55, 52, False, 12),
        ("/GS gs 12 w [10 10] 0 d 40 50 m 100 50 l S", "/GS << /LW 12 >>", 55, 50, False, 12),
        ("12 w 40 50 m 60 50 80 50 100 50 c S", "", 70, 54, True, 12),
        ("12 w /GS gs 40 50 m 100 50 l S", "/GS << /CA 0.5 /BM /Normal >>", 70, 54, True, 12),
    ],
    ids=[
        "gs-width", "gs-round-dot", "anisotropic-narrow-side", "butt", "gs-butt",
        "dash-gap", "dash-centreline-gap", "literal-cubic", "opacity-only",
    ],
)
def test_stroke_click_agrees_with_sampled_ink(fast, stream, states, x, y, ink, width):
    # An editable white fill puts a different parent under every blank probe.
    index, pix, streams = _scan_and_render("1 g 0 0 300 120 re f " + stream, states, fast)
    assert len(index.paths) == 2
    assert np.all(index.paths["flags"] & int(PathFlag.EDITABLE))
    _assert_pick(index, pix, streams, x, y, int(ink), ink=ink)
    assert index.paths["line_width"][1] == width


@pytest.mark.parametrize("fast", [False, True], ids=["G", "F"])
@pytest.mark.parametrize("key", ["/D [[10 10] 0]", "/SMask << /S /Alpha >>"], ids=["dash", "soft-mask"])
def test_non_allowlisted_state_wipes_width(fast, key):
    index, _, _ = _scan_and_render(
        "12 w /GS gs 40 50 m 100 50 l S", f"/GS << /LW 18 {key} >>", fast,
    )
    assert index.paths["flags"][0] & int(PathFlag.EDITABLE)
    assert math.isnan(index.paths["line_width"][0])


@pytest.mark.parametrize("fast", [False, True], ids=["G", "F"])
@pytest.mark.parametrize(
    "pen, expected_dots",
    [("1 J 8 w", 1), ("/GS gs", 0), ("1 J /Width gs", 0), ("/Width gs 1 J", 1)],
    ids=["literal", "resolved-cap", "cap-kept-by-gs", "literal-cap-after-gs"],
)
def test_clipped_round_dot_keeps_only_legacy_emission(fast, pen, expected_dots):
    index, _, _ = _scan_and_render(
        f"q 0 0 300 120 re W n {pen} 20 20 m 20 20 l 50 50 m h S Q",
        "/GS << /LW 8 /LC 1 >> /Width << /LW 8 >>",
        fast,
    )
    flags = index.paths["flags"][1]
    assert flags & int(PathFlag.CLIPPED) and flags & int(PathFlag.EDITABLE)
    assert len(index.dots) == expected_dots
    if expected_dots:
        assert (index.dots["x"][0], index.dots["y"][0]) == (50, 70)
    assert select(index, (49, 69, 51, 71), 0.0, "touch").tolist() == [False, bool(expected_dots)]
