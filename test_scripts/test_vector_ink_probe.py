"""B7 P1 (plan b7-gs-lw-lc D6/D7): click picks agree with an independent MuPDF ink oracle.

The expected ink of every probe point comes ONLY from the oracle: the real page rendered as is and with the
target row's paint operator replaced by ``n`` (the test edits its own source string; nothing is read from the
index).  A differing pixel is ink.  Each fixture also carries designed hit and miss labels; the oracle must
agree with them first, so a broken oracle cannot turn every expectation into "miss".

Every page puts an editable grey fill underneath the target row, so a blank probe that selects the wrong
parent fails.  Documents are built in memory with fitz; no fixture files, no temporary directory.
"""

from __future__ import annotations

import io
import math
from dataclasses import dataclass
from unittest.mock import patch

import fitz
import numpy as np
import pytest

from model.pdf_content_ops import page_user_space_matrix
from model.vector_paths import probe, transport
from model.vector_paths.edit import plan_delete
from model.vector_paths.extgstate import EMPTY_EXTGSTATE, resolve_extgstate
from model.vector_paths.index import select
from model.vector_paths.scan import scan_page

ZOOM = 4  # oracle pixels: 0.25 pt; every designed point keeps at least one pixel from an ink edge
IDENTITY = (1, 0, 0, 1, 0, 0)


@dataclass(frozen=True)
class Case:
    row: str  # the target row; "{P}" is its paint operator
    hits: tuple[tuple[float, float], ...]  # designed ink points, in the row's user space
    misses: tuple[tuple[float, float], ...]  # designed blank points (the grey fill is underneath)
    paint: str = "S"
    cm: tuple = IDENTITY
    box: tuple[float, float, float, float] = (0, 0, 200, 120)  # MediaBox
    rotate: int = 0
    states: str = ""


CASES = {
    "rotated-90-square": Case("12 w 2 J 40 50 m 100 50 l {P}", hits=((70, 54), (105, 55)),
                              misses=((107.5, 50), (70, 57.5)), rotate=90),
    "mediabox-origin-miter": Case("8 w 0 J 0 j 100 60 m 130 90 l 160 60 l {P}", hits=((130, 95), (115, 75)),
                                  misses=((130, 96.5), (98.6, 58.6)), box=(50, 30, 250, 150)),
    "anisotropic-2-0-0-.5": Case("8 w 0 J 20 100 m 60 100 l 80 60 m 80 140 l {P}", hits=((83.5, 100), (40, 103)),
                                 misses=((40, 105),), cm=(2, 0, 0, 0.5, 0, 0)),
    "dash-3-2": Case("6 w 0 J [3 2] 0 d 20 60 m 80 60 l {P}", hits=((21.5, 61), (26.5, 60)),
                     misses=((24, 60), (24, 62))),
    "dash-3-2-gs": Case("/GS gs [3 2] 0 d 20 60 m 80 60 l {P}", hits=((21.5, 60), (26.5, 62)),
                        misses=((24, 60),), states="/GS << /LW 6 >>"),
    "cap-butt": Case("10 w 0 J 40 60 m 100 60 l {P}", hits=((98, 64),), misses=((102, 60), (104, 64))),
    "cap-square": Case("10 w 2 J 40 60 m 100 60 l {P}", hits=((102, 60), (104, 64)), misses=((106.5, 60),)),
    "cap-round": Case("10 w 1 J 40 60 m 100 60 l {P}", hits=((102, 60), (103, 63)), misses=((104, 64),)),
    "joined-butt": Case("10 w 0 J 0 j 40 60 m 80 60 l 80 90 l {P}", hits=((84, 56), (60, 64)),
                        misses=((80, 92), (38, 60))),
    "two-butt-subpaths": Case("10 w 0 J 40 60 m 80 60 l 40 80 m 80 80 l {P}", hits=((60, 64), (78, 84)),
                              misses=((82, 60), (38, 80))),
    "gs-fat-width": Case("/GS gs 40 60 m 100 60 l {P}", hits=((70, 67),), misses=((70, 69.5), (102, 60)),
                         states="/GS << /LW 16 >>"),
    "gs-round-join": Case("/GS gs 0 J 40 60 m 80 60 l 80 90 l {P}", hits=((83, 57),), misses=((84, 56),),
                          states="/GS << /LW 10 /LJ 1 >>"),
    "closed-s-miter": Case("10 w 0 J 0 j 40 40 m 80 40 l 80 80 l {P}", hits=((32.6, 36.9),), misses=((40, 33),),
                           paint="s"),
    # a known pen the probe cannot draw (its reach leaves the probe page): the old test, round dots included
    "unprobeable-reach-dot": Case("8 w 1 J 1000000 M 20 20 m 30 20 l 50 50 m h {P}", hits=((50, 50), (52, 50)),
                                  misses=((60, 50),)),
    "fill": Case("0 g 40 40 m 80 40 l 60 80 l h {P}", hits=((60, 50),), misses=((45, 70),), paint="f"),
}
NO_STATES = [name for name, case in CASES.items() if not case.states]


class Page:
    """One fitz-built page of a case: the scan inputs and the two oracle renders."""

    def __init__(self, case: Case, paint: str | None = None) -> None:
        self.case = case
        x0, y0, x1, y1 = case.box
        cm = " ".join(map(str, case.cm))
        row = case.row.replace("{P}", case.paint if paint is None else paint)
        # rows: 0 the grey underlay, 1 the target, 2 a tiny distant fill (deleted by the parity test)
        self.body = (f"0.85 g {x0} {y0} {x1 - x0} {y1 - y0} re f q {cm} cm 0 G {row} Q "
                     f"{x1 - 3} {y1 - 3} 2 2 re f")
        self.doc = fitz.open()
        page = self.doc.new_page(width=x1 - x0, height=y1 - y0)
        self.doc.xref_set_key(page.xref, "MediaBox", f"[{x0} {y0} {x1} {y1}]")
        self.doc.xref_set_key(page.xref, "CropBox", f"[{x0} {y0} {x1} {y1}]")
        if case.states:
            self.doc.xref_set_key(page.xref, "Resources", f"<< /ExtGState << {case.states} >> >>")
        xref = self.doc.get_new_xref()
        self.doc.update_object(xref, "<< >>")
        self.doc.update_stream(xref, self.body.encode("ascii"))
        self.doc.xref_set_key(page.xref, "Contents", f"{xref} 0 R")
        if case.rotate:
            self.doc.xref_set_key(page.xref, "Rotate", str(case.rotate))
        self.page = self.doc[0]
        self.frame = page_user_space_matrix(self.page)
        assert self.frame is not None
        self.streams = (self.doc.xref_stream(xref),)
        self.extgstate = resolve_extgstate(self.doc, self.page.xref) if case.states else EMPTY_EXTGSTATE
        self.pix = self.page.get_pixmap(matrix=fitz.Matrix(ZOOM, ZOOM), colorspace=fitz.csGRAY, alpha=False)
        _INKS[self.streams] = probe.PageInk(self.page, self.streams)

    def ink_for(self, streams: tuple[bytes, ...]) -> probe.PageInk:
        """The page ink of this page with other content (a delete-derived index): a private copy of the page."""
        if streams not in _INKS:
            copy = fitz.open(stream=self.doc.tobytes(), filetype="pdf")
            copy.update_stream(copy[0].get_contents()[0], streams[0])
            _KEEP.append(copy)
            _INKS[streams] = probe.PageInk(copy[0], streams)
        return _INKS[streams]

    def to_page(self, user: tuple[float, float]) -> tuple[float, float]:
        """Row user space -> unrotated page space (the space of a click)."""
        p = fitz.Point(*user) * fitz.Matrix(*self.case.cm) * fitz.Matrix(*self.frame)
        return (p.x, p.y)

    def scan(self, fast: bool):
        index = scan_page(self.streams, self.frame, accelerated=fast, extgstate=self.extgstate)
        assert index.scanner == ("F" if fast else "G")
        assert len(index.paths) == 3
        return index


_PAGES: dict[tuple[str, str | None], Page] = {}
_INKS: dict[tuple[bytes, ...], probe.PageInk] = {}  # by the streams a page was built from
_KEEP: list = []  # documents whose page ink is in use


def _page(name: str, paint: str | None = None) -> Page:
    key = (name, paint)
    if key not in _PAGES:
        _PAGES[key] = Page(CASES[name], paint)
    return _PAGES[key]


def _oracle_ink(name: str, point: tuple[float, float]) -> bool:
    """Ink of the target row at the unrotated page point: its pixel differs from the render with paint ``n``."""
    on, off = _page(name), _page(name, "n")
    visual = fitz.Point(*point) * on.page.rotation_matrix  # the pixmap is the visual (rotated) page
    ix, iy = math.floor(ZOOM * visual.x), math.floor(ZOOM * visual.y)
    assert 0 <= ix < on.pix.width and 0 <= iy < on.pix.height, point
    return abs(on.pix.pixel(ix, iy)[0] - off.pix.pixel(ix, iy)[0]) >= probe.VISIBLE  # fainter is not ink


def _pick(index, point, streams, tol=0.0):
    x, y = point
    hits = np.flatnonzero(select(index, (x, y, x, y), tol, "click", ink=_INKS[tuple(streams)])).tolist()
    assert len(hits) <= 1
    return hits[0] if hits else None


def _serialized(index) -> bytes:
    sink = io.BytesIO()
    with sink, patch.object(transport, "open", create=True) as open_file:
        open_file.return_value.__enter__.return_value = sink
        transport.save_index(index, "index.npy")
        return sink.getvalue()


@pytest.mark.parametrize("name", list(CASES))
def test_the_oracle_agrees_with_the_designed_labels(name):
    page = _page(name)
    for user in page.case.hits:
        assert _oracle_ink(name, page.to_page(user)), ("designed hit is blank", user)
    for user in page.case.misses:
        assert not _oracle_ink(name, page.to_page(user)), ("designed miss has ink", user)


@pytest.mark.parametrize("fast", [False, True], ids=["G", "F"])
@pytest.mark.parametrize("name", list(CASES))
def test_click_picks_the_row_the_oracle_inks_else_the_fill_underneath(name, fast):
    page = _page(name)
    index = page.scan(fast)
    wrong = []
    for user in (*page.case.hits, *page.case.misses):
        point = page.to_page(user)
        expected = 1 if _oracle_ink(name, point) else 0
        got = _pick(index, point, page.streams)
        if got != expected:
            wrong.append((user, expected, got))
    assert not wrong, f"(user point, expected row, picked row): {wrong}"


@pytest.mark.parametrize("fast", [False, True], ids=["G", "F"])
@pytest.mark.parametrize("name", NO_STATES)
def test_direct_child_loaded_and_delete_derived_indexes_pick_the_same(name, fast):
    page = _page(name)
    direct = page.scan(fast)
    payload = _serialized(direct)
    loaded = transport._read(io.BytesIO(payload), len(payload))
    assert loaded.pens.tobytes() == direct.pens.tobytes()
    assert loaded.pen_id.tobytes() == direct.pen_id.tobytes()
    plan = plan_delete(direct, np.arange(3) == 2, page.streams)
    derived_streams = tuple(n if n is not None else s for n, s in zip(plan.new_streams, page.streams, strict=True))
    derived = plan.derived
    assert len(derived.paths) == 2
    assert derived.pens.tobytes() == direct.pens.tobytes()
    assert derived.pen_id.tobytes() == direct.pen_id[:2].tobytes()
    for user in (*page.case.hits, *page.case.misses):
        point = page.to_page(user)
        for tol in (0.0, 1.0):
            ink, derived_ink = _INKS[page.streams], page.ink_for(derived_streams)
            mask = select(direct, (*point, *point), tol, "click", ink=ink)
            assert np.array_equal(select(loaded, (*point, *point), tol, "click", ink=ink), mask)
            assert np.array_equal(select(derived, (*point, *point), tol, "click", ink=derived_ink), mask[:2])


@pytest.mark.parametrize("fast", [False, True], ids=["G", "F"])
def test_consecutive_probes_of_different_rows_see_their_own_content(fast):
    # row 1: a square-capped 20 pt stroke in grey 0.3; row 2 (topmost): a butt 10 pt black stroke over it.
    # The oracle is the rendered grey level: 0 -> row 2, 0.3 -> row 1, 0.85 -> the underlay (row 0).
    body = ("0.85 g 0 0 200 120 re f 0.3 G 20 w 2 J 40 60 m 100 60 l S 0 G 10 w 0 J 40 64 m 100 64 l S").encode()
    with fitz.open() as doc:
        page = doc.new_page(width=200, height=120)
        xref = doc.get_new_xref()
        doc.update_object(xref, "<< >>")
        doc.update_stream(xref, body)
        doc.xref_set_key(page.xref, "Contents", f"{xref} 0 R")
        page = doc[0]
        frame = page_user_space_matrix(page)
        streams = (doc.xref_stream(xref),)
        pix = page.get_pixmap(matrix=fitz.Matrix(ZOOM, ZOOM), colorspace=fitz.csGRAY, alpha=False)
        _INKS[streams] = probe.PageInk(page, streams)
    index = scan_page(streams, frame, accelerated=fast)
    levels = {0: 2, 76: 1, 77: 1, 216: 0, 217: 0}
    # the top row's interior, past its butt end over row 1's square cap, back, then outside both
    order = [(70, 64), (103, 64), (70, 66), (108, 64), (112, 64)]
    expected = []
    for x, y in order:
        p = fitz.Point(x, y) * fitz.Matrix(*frame)
        expected.append(levels[pix.pixel(math.floor(ZOOM * p.x), math.floor(ZOOM * p.y))[0]])
    assert expected == [2, 1, 2, 1, 0]  # the fixture's design, confirmed by the render
    got = []
    for x, y in order:
        p = fitz.Point(x, y) * fitz.Matrix(*frame)
        got.append(_pick(index, (p.x, p.y), streams))
    assert got == expected


def test_tolerance_reaches_ink_within_its_radius():
    page = _page("cap-butt")
    index = page.scan(False)
    point = page.to_page((101.5, 60))  # 1.5 pt past the butt end
    assert not _oracle_ink("cap-butt", point)
    assert _oracle_ink("cap-butt", page.to_page((99.75, 60)))  # ink inside the 2 pt radius
    assert _pick(index, point, page.streams, tol=0.0) == 0
    assert _pick(index, point, page.streams, tol=2.0) == 1


def test_the_probe_draws_on_its_own_one_page_document():
    page = _page("cap-butt")
    index = page.scan(False)
    assert _pick(index, page.to_page((70, 60)), page.streams) == 1
    assert _INKS[page.streams]._probe is not None
    doc, probe_page, xref = _INKS[page.streams]._probe
    assert doc is not page.doc and doc.page_count == 1 and not doc.is_repaired
    assert probe_page.get_contents() == [xref]
    assert page.doc.xref_stream(page.page.get_contents()[0]) == page.streams[0]  # the scanned page is untouched


def test_click_streams_must_be_the_scanned_streams():
    page = _page("cap-butt")
    index = page.scan(False)
    other = (page.streams[0] + b" ",)
    _INKS[other] = probe.PageInk(page.page, other)
    with pytest.raises(ValueError, match="streams"):
        _pick(index, page.to_page((70, 60)), other)


@pytest.mark.parametrize("fast", [False, True], ids=["G", "F"])
def test_pen_table_is_deduplicated_with_one_int32_id_per_row(fast):
    stream = (b"0.85 g 0 0 200 120 re f 0 G 10 w 40 60 m 100 60 l S 40 70 m 100 70 l S "
              b"q 2 J [3 2] 1 d 40 80 m 100 80 l S Q 40 90 m 100 90 l S")
    index = scan_page([stream], (1, 0, 0, -1, 0, 120), accelerated=fast)
    assert index.pen_id.dtype == np.int32
    assert index.pen_id.tolist() == [-1, 0, 0, 1, 0]
    assert len(index.pens) == 2
    pen = index.pens[1]
    assert (float(pen["width"]), int(pen["cap"]), int(pen["join"]), float(pen["miter"])) == (10.0, 2, 0, 10.0)
    assert int(pen["dash_count"]) == 2 and pen["dash"][:2].tolist() == [3.0, 2.0] and float(pen["dash_phase"]) == 1.0


@pytest.mark.parametrize("fast", [False, True], ids=["G", "F"])
@pytest.mark.parametrize(
    "setup",
    ["/G0 gs", "q 0 0 50 50 re W n", "/P0 CS", "-1 w", "1.5 J", "0.5 M", "[3 -1] 0 d"],
    ids=["unknown-gs", "clipped", "pattern-space", "negative-width", "fractional-cap", "miter-below-1", "negative-dash"],
)
def test_unknown_pen_rows_carry_pen_id_minus_one(setup, fast):
    stream = f"10 w {setup} 40 60 m 100 60 l S".encode()
    if setup.startswith("q"):
        stream += b" Q"
    index = scan_page([stream], (1, 0, 0, -1, 0, 120), accelerated=fast)
    assert index.pen_id.tolist() == [-1] * len(index.paths)


@pytest.mark.parametrize("object_streams", [False, True], ids=["regular", "compressed"])
@pytest.mark.parametrize("layout", ["embedded", "indirect"])
def test_duplicate_lw_inside_one_extgstate_makes_the_pen_unknown(layout, object_streams):
    with fitz.open() as doc:
        page = doc.new_page()
        state = "<< /LW 4 /LX 16 >>"
        if layout == "indirect":
            state_xref = doc.get_new_xref()
            doc.update_object(state_xref, state)
            state = f"{state_xref} 0 R"
        doc.xref_set_key(page.xref, "Resources", f"<< /ExtGState << /G1 {state} /Good << /LW 8 >> >> >>")
        xref = doc.get_new_xref()
        doc.update_object(xref, "<< >>")
        # q/Q: an unknown state stays unknown for the rest of its scope
        doc.update_stream(xref, b"q /G1 gs 40 50 m 80 50 l S Q q /Good gs 40 70 m 80 70 l S Q")
        doc.xref_set_key(page.xref, "Contents", f"{xref} 0 R")
        source = doc.tobytes(use_objstms=int(object_streams))
    assert source.count(b"/LX 16") == 1
    # equal-length bytes after serialization: MuPDF never parses the duplicate while writing the fixture
    with fitz.open(stream=source.replace(b"/LX 16", b"/LW 16"), filetype="pdf") as doc:
        assert not doc.is_repaired
        page = doc[0]
        snapshot = resolve_extgstate(doc, page.xref)
        index = scan_page([page.read_contents()], page_user_space_matrix(page), extgstate=snapshot)
    assert b"/G1" not in snapshot
    assert snapshot[b"/Good"] == (8, None, None, None, None, None)
    assert math.isnan(index.paths["line_width"][0])
    assert index.pen_id.tolist()[0] == -1
    assert index.pen_id.tolist()[1] >= 0


def test_extgstate_snapshot_carries_join_and_miter_limit():
    with fitz.open() as doc:
        page = doc.new_page()
        doc.xref_set_key(page.xref, "Resources", "<< /ExtGState << /J << /LJ 1 /ML 3 >> /W << /LW 2 /LC 2 >> >> >>")
        snapshot = resolve_extgstate(doc, page.xref)
    assert snapshot[b"/J"] == (None, None, 1, 3.0, None, None)
    assert snapshot[b"/W"] == (2.0, 2, None, None, None, None)


def test_loader_rejects_a_pen_id_outside_the_pen_table():
    index = scan_page([b"10 w 40 60 m 100 60 l S"], (1, 0, 0, -1, 0, 120))
    index.pen_id[0] = len(index.pens)
    payload = _serialized(index)
    with pytest.raises(ValueError, match="pen"):
        transport._read(io.BytesIO(payload), len(payload))
