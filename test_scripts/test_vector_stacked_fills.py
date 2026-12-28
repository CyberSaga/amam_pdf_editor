"""Opaque fills stacked in near-equal colours (plan vector-delete-ui step 5, decision D13).

Coverage is the truth for opaque stacks: the topmost row that paints the clicked pixel wins, whatever its colour
difference from the row beneath, and each delete peels one layer (undo restores it).  The paint-removal threshold
(probe.VISIBLE) is for coverage noise, not colour: exact duplicates (difference 0) are common in real CAD files and
removing either copy changes no pixel, so a colour rule would make them unclickable.
"""
from __future__ import annotations

import fitz
import numpy as np
import pytest

from model.pdf_content_ops import page_user_space_matrix
from model.vector_paths import probe
from model.vector_paths.index import select, select_counting_skipped
from model.vector_paths.scan import scan_page


def _page(body: str):
    doc = fitz.open()
    page = doc.new_page(width=100, height=100)
    xref = doc.get_new_xref()
    doc.update_object(xref, "<< >>")
    doc.update_stream(xref, body.encode())
    doc.xref_set_key(page.xref, "Contents", f"{xref} 0 R")
    return doc, doc[0], (doc.xref_stream(xref),)


@pytest.mark.parametrize("via", ["select", "counting"])
@pytest.mark.parametrize("fast", [False, True], ids=["G", "F"])
@pytest.mark.parametrize("diff", [0, 5, 7, 8, 30])
def test_the_topmost_opaque_fill_wins_whatever_its_colour_difference(diff, fast, via):
    lower, upper = 128 / 255, (128 + diff) / 255
    body = f"{lower:.6f} g 20 20 60 60 re f {upper:.6f} g 40 40 20 20 re f"
    _doc, page, streams = _page(body)
    index = scan_page(streams, page_user_space_matrix(page), accelerated=fast)
    ink = probe.PageInk(page, streams)

    def pick(x: float, y: float) -> list[int]:
        if via == "select":
            return np.flatnonzero(select(index, (x, y, x, y), 3.0, "click", ink=ink)).tolist()
        mask, skipped = select_counting_skipped(index, (x, y, x, y), 3.0, "click", ink=ink)
        assert skipped == 0
        return np.flatnonzero(mask).tolist()

    assert pick(50, 50) == [1]  # on the overlap: the upper fill paints the pixel
    assert pick(25, 25) == [0]  # only the lower fill there
    assert pick(90, 90) == []  # bare paper
