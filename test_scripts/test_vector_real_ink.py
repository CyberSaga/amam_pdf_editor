"""B7 D8 (plan b7-gs-lw-lc): a click picks what the real page shows under it, checked against an independent oracle.

Oracle (shares no code with the probe, the display list or its clip math): the whole page rendered with
``page.get_pixmap`` on transparent paper (so a white row shows as alpha) as is, and once per row with that row's paint operator replaced by ``n``.  The expected pick
at a displayed point is the topmost row whose removal changes a pixel near the point (the pixel holding it at
tolerance 0, every pixel whose square comes within the tolerance otherwise); no such row: no pick.  Points include
exact pixel edges, page edges and points past the page.  Every page has an editable grey underlay (row 0), so a
blank pick that should have fallen through to it fails.  Documents are built in memory; no fixture files.
"""

from __future__ import annotations

import math
import sys
from dataclasses import dataclass
from pathlib import Path

import fitz
import numpy as np
import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from model.object_requests import VectorSelectionQuery  # noqa: E402
from model.pdf_content_ops import page_user_space_matrix  # noqa: E402
from model.pdf_model import PDFModel  # noqa: E402
from model.vector_paths import probe  # noqa: E402
from model.vector_paths import index as vector_queries  # noqa: E402
from model.vector_paths.edit import plan_delete  # noqa: E402
from model.vector_paths.index import select  # noqa: E402
from model.vector_paths.scan import scan_page  # noqa: E402

ZOOM = 4


@dataclass(frozen=True)
class Case:
    rows: tuple[str, ...]  # after the grey underlay; "{P}" is each row's paint operator
    paints: tuple[str, ...]
    area: tuple[float, float, float, float]  # displayed-space rectangle to sample
    box: tuple[float, float, float, float] = (0, 0, 120, 100)  # MediaBox
    crop: tuple[float, float, float, float] | None = None
    rotate: int = 0
    underlay: bool = True  # False: row 0 is an empty path (bare paper everywhere else)
    step: float = 1.25  # sampling step (pt); 0.25 = every pixel corner, plus a point inside every pixel
    one_q: bool = False  # all rows inside one q/Q (a clip row then clips the rows after it)


CASES = {
    "butt-rot90": Case(("0 G 10 w 0 J 40 60 m 100 60 l {P}",), ("S",), (25, 15, 75, 50), rotate=90),
    "square-rot180": Case(("0 G 6 w 2 J 30 30 m 80 47 l {P}",), ("S",), (30, 45, 100, 80), rotate=180),
    "round-rot270": Case(("0 G 7 w 1 J 20 20 m 60 80 l {P}",), ("S",), (10, 10, 90, 70), rotate=270),
    "fractional-crop-edge": Case(("0 g 90.15 40 4 20 re {P}", "0 G 3 w 0 J 80 10 m 95 30 l {P}"), ("f", "S"),
                                 (70, 30, 82, 82), box=(0, 0, 100, 100), crop=(10, 10, 90.13, 90.13)),
    "mediabox-origin-miter": Case(("0 G 8 w 0 J 0 j 100 60 m 130 90 l 160 60 l {P}",), ("S",), (40, 0, 120, 70),
                                  box=(50, 30, 250, 150)),
    "sloped-hairline": Case(("0 G 0 w 3 5 m 97 91 l {P}",), ("S",), (0, 84, 16, 98), box=(0, 0, 100, 100)),
    # every pixel of both hairline ends, over paper and over the underlay (Astra D8 #4: (94.125, 11.375) on paper)
    "sloped-hairline-paper-dense": Case(("0 G 0 w 3 5 m 97 91 l {P}",), ("S",), (86, 2, 100, 16), box=(0, 0, 100, 100),
                                        underlay=False, step=0.25),
    "sloped-hairline-grey-dense": Case(("0 G 0 w 3 5 m 97 91 l {P}",), ("S",), (0, 84, 12, 98), box=(0, 0, 100, 100),
                                       step=0.25),
    # a dot whose own clip hides it: blank paper, never picked (Astra D8 #1)
    "clipped-dot-on-paper": Case(("0 0 10 10 re W {P}", "0 G 8 w 1 J 20 20 m 30 20 l 50 50 m h {P}"), ("n", "S"),
                                 (44, 44, 56, 56), underlay=False, one_q=True),
    "anisotropic-dash": Case(("q 2 0 0 .5 0 0 cm 0 G 8 w 0 J [3 2] 0 d 10 100 m 50 100 l {P} Q",), ("S",),
                             (15, 40, 105, 56)),
    "occluded-under-butt": Case(("0.3 G 20 w 2 J 40 60 m 100 60 l {P}", "0 G 10 w 0 J 40 64 m 100 64 l {P}"),
                                ("S", "S"), (30, 26, 115, 54)),
    "miter-200-straight": Case(("0 G 12 w 0 J 200 M 40 60 m 100 60 l {P}",), ("S",), (30, 30, 110, 50)),
    # MuPDF draws a round-cap "m h" dot only beside another segment of its path, and never into a clipped render
    "round-dot": Case(("0 G 8 w 1 J 20 20 m 30 20 l 50 50 m h {P}",), ("S",), (42, 42, 58, 58)),
    "round-dot-on-paper": Case(("0 G 8 w 1 J 20 20 m 30 20 l 50 50 m h {P}",), ("S",), (42, 42, 58, 58),
                               underlay=False),
    "white-fill-on-paper": Case(("1 g 30 30 20 20 re {P}",), ("f",), (25, 45, 55, 75), underlay=False),
}


class Page:
    def __init__(self, case: Case) -> None:
        self.case = case
        self.doc = self._doc(None)
        self.page = self.doc[0]
        self.frame = page_user_space_matrix(self.page)
        assert self.frame is not None
        self.streams = (self.doc.xref_stream(self.page.get_contents()[0]),)
        n_rows = 1 + len(case.rows)
        self.full = self._render(self.doc)
        self.unstable = np.zeros(self.full.shape[:2], dtype=bool)  # filled for cases that ask (hairlines)
        self.without = []  # per row: the pixels its removal changes
        for r in range(n_rows):
            with self._doc(r) as other:
                change = np.abs(self.full.astype(np.int16) - self._render(other).astype(np.int16))
                self.without.append((change >= probe.VISIBLE).any(axis=2))  # a smaller change is not visible ink
                if case.step < 1:
                    for offset in (0.0, 1.5, 3.0, 4.5):  # pixels whose visible change depends on how the page is tiled
                        tiled = (np.abs(self._tiled(self.doc, offset) - self._tiled(other, offset)) >= probe.VISIBLE).any(axis=2)
                        self.unstable |= tiled != self.without[-1]

    def body(self, drop: int | None) -> str:
        x0, y0, x1, y1 = self.case.box
        under = f"0.8 g {x0} {y0} {x1 - x0} {y1 - y0} re " if self.case.underlay else f"0.8 g {x0} {y0} 1 1 re "
        parts = [under + ("n" if drop == 0 else "f")]
        rows = [row.replace("{P}", "n" if drop == k else paint)
                for k, (row, paint) in enumerate(zip(self.case.rows, self.case.paints, strict=True), start=1)]
        parts += ["q " + " ".join(rows) + " Q"] if self.case.one_q else ["q " + row + " Q" for row in rows]
        return " ".join(parts)

    def _doc(self, drop: int | None):
        x0, y0, x1, y1 = self.case.box
        doc = fitz.open()
        page = doc.new_page(width=x1 - x0, height=y1 - y0)
        doc.xref_set_key(page.xref, "MediaBox", f"[{x0} {y0} {x1} {y1}]")
        if self.case.crop:
            doc.xref_set_key(page.xref, "CropBox", "[%s]" % " ".join(map(str, self.case.crop)))
        xref = doc.get_new_xref()
        doc.update_object(xref, "<< >>")
        doc.update_stream(xref, self.body(drop).encode("ascii"))
        doc.xref_set_key(page.xref, "Contents", f"{xref} 0 R")
        if self.case.rotate:
            doc.xref_set_key(page.xref, "Rotate", str(self.case.rotate))
        return doc

    @staticmethod
    def _tiled(doc, offset: float) -> np.ndarray:
        """The page composed from 6 pt clipped renders (a viewer's tiles), on transparent paper."""
        page = doc[0]
        full = page.get_pixmap(matrix=fitz.Matrix(ZOOM, ZOOM), alpha=True)
        out = np.zeros((full.height, full.width, 4), dtype=np.int16)
        w, h = page.rect.width, page.rect.height
        for x in np.arange(-offset, w, 6.0):
            for y in np.arange(-offset, h, 6.0):
                clip = fitz.Rect(max(x, 0), max(y, 0), min(x + 6, w), min(y + 6, h))
                if clip.is_empty:
                    continue
                pix = page.get_pixmap(matrix=fitz.Matrix(ZOOM, ZOOM), clip=clip, alpha=True)
                x0, y0 = pix.irect[0], pix.irect[1]
                tile = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.stride)[:, : 4 * pix.width]
                out[y0 : y0 + pix.height, x0 : x0 + pix.width] = tile.reshape(pix.height, pix.width, 4)
        return out

    @staticmethod
    def _render(doc) -> np.ndarray:
        # transparent paper: a white row is visible to the oracle as alpha, bare paper is not
        pix = doc[0].get_pixmap(matrix=fitz.Matrix(ZOOM, ZOOM), alpha=True)
        return np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.stride)[:, : 4 * pix.width].reshape(
            pix.height, pix.width, 4)

    def expected(self, visual: tuple[float, float], tol: float) -> int | None:
        h, w = self.full.shape[:2]
        vx, vy = visual
        x0, x1 = max(math.floor(ZOOM * (vx - tol)) - 1, 0), min(math.floor(ZOOM * (vx + tol)) + 2, w)
        y0, y1 = max(math.floor(ZOOM * (vy - tol)) - 1, 0), min(math.floor(ZOOM * (vy + tol)) + 2, h)
        if x0 >= x1 or y0 >= y1:
            return None
        xs, ys = np.arange(x0, x1, dtype=np.float64), np.arange(y0, y1, dtype=np.float64)
        if tol == 0:
            near = (np.floor(ZOOM * vy) == ys)[:, None] & (np.floor(ZOOM * vx) == xs)[None, :]
        else:
            dx = np.maximum(np.maximum(xs / ZOOM - vx, vx - (xs + 1) / ZOOM), 0.0)
            dy = np.maximum(np.maximum(ys / ZOOM - vy, vy - (ys + 1) / ZOOM), 0.0)
            near = dx[None, :] ** 2 + dy[:, None] ** 2 < tol * tol  # touching the circle only: out
        for r in range(len(self.without) - 1, -1, -1):
            if (self.without[r][y0:y1, x0:x1] & near).any():
                return r
        return None

    def touches_unstable(self, visual: tuple[float, float], tol: float) -> bool:
        if not self.unstable.any():
            return False
        vx, vy = visual
        h, w = self.unstable.shape
        x0, x1 = max(math.floor(ZOOM * (vx - tol)) - 1, 0), min(math.floor(ZOOM * (vx + tol)) + 2, w)
        y0, y1 = max(math.floor(ZOOM * (vy - tol)) - 1, 0), min(math.floor(ZOOM * (vy + tol)) + 2, h)
        return bool(self.unstable[y0:y1, x0:x1].any())

    def unrotated(self, visual: tuple[float, float]) -> tuple[float, float]:
        p = fitz.Point(*visual) * self.page.derotation_matrix
        return (p.x, p.y)

    def points(self) -> list[tuple[float, float]]:
        x0, y0, x1, y1 = self.case.area
        pts = []
        step = self.case.step  # a multiple of 0.25 pt: lands on exact pixel edges
        for x in np.arange(x0, x1 + 1e-9, step):
            for y in np.arange(y0, y1 + 1e-9, step):
                pts.append((float(x), float(y)))
                pts.append((float(x) + 0.125, float(y) + 0.375))  # and inside pixels
        return pts


_PAGES: dict[str, Page] = {}


def _page(name: str) -> Page:
    if name not in _PAGES:
        _PAGES[name] = Page(CASES[name])
    return _PAGES[name]


def _pick(index, page: Page, ink, visual, tol) -> int | None:
    x, y = page.unrotated(visual)
    hits = np.flatnonzero(select(index, (x, y, x, y), tol, "click", ink=ink)).tolist()
    assert len(hits) <= 1
    return hits[0] if hits else None


@pytest.mark.parametrize("name", list(CASES))
def test_the_oracle_sees_every_row_somewhere_and_blank_somewhere(name):
    page = _page(name)
    seen = {page.expected(v, 0.0) for v in page.points()}
    if not name.startswith("clipped-"):  # a clipped-away row is meant to be invisible
        assert set(range(len(page.without))) <= seen | {0}, seen  # the fixture really exercises its rows
    assert any(page.expected(v, 0.0) != len(page.without) - 1 for v in page.points())


@pytest.mark.parametrize("fast", [False, True], ids=["G", "F"])
@pytest.mark.parametrize("tol", [0.0, 0.5, 2.0])
@pytest.mark.parametrize("name", list(CASES))
def test_click_picks_what_the_real_page_shows(name, tol, fast):
    page = _page(name)
    index = scan_page(page.streams, page.frame, accelerated=fast)
    assert len(index.paths) == len(page.without)
    ink = probe.PageInk(page.page, page.streams)
    assert ink.can_probe
    wrong, unstable = [], 0
    for v in page.points():
        if page.touches_unstable(v, tol):
            unstable += 1  # the page itself shows these pixels differently per render clip: no stable truth
            continue
        want, got = page.expected(v, tol), _pick(index, page, ink, v, tol)
        if want != got:
            wrong.append((v, want, got))
    assert unstable <= len(page.points()) // 2, unstable  # hairlines: MuPDF draws them differently per clip (PITFALLS)
    assert not wrong, f"{len(wrong)} wrong of {len(page.points())}: (visual point, oracle row, picked row) {wrong[:8]}"


@pytest.mark.parametrize("tol", [20.0, 30.0])
@pytest.mark.parametrize("fast", [False, True], ids=["G", "F"])
def test_a_zoomed_out_click_is_gated_at_its_own_tolerance(fast, tol):
    # the view asks 3 px / render scale, floor 0.1: up to 30 pt; the gate answers at that tolerance (plan step 4)
    page = _page("butt-rot90")
    index = scan_page(page.streams, page.frame, accelerated=fast)
    ink = probe.PageInk(page.page, page.streams)
    wrong = [(v, page.expected(v, tol), _pick(index, page, ink, v, tol)) for v in page.points()[::7]]
    wrong = [w for w in wrong if w[1] != w[2]]
    assert not wrong, wrong[:8]


@pytest.mark.parametrize("fast", [False, True], ids=["G", "F"])
def test_a_click_wider_than_the_gate_is_gated_at_its_limit(fast):
    page = _page("butt-rot90")
    index = scan_page(page.streams, page.frame, accelerated=fast)
    ink = probe.PageInk(page.page, page.streams)
    wrong = [(v, page.expected(v, probe.MAX_TOLERANCE), _pick(index, page, ink, v, 60.0)) for v in page.points()[::7]]
    wrong = [w for w in wrong if w[1] != w[2]]
    assert not wrong, wrong[:8]


@pytest.mark.parametrize("count", [63, 64, 65, 70])
def test_coincident_rejected_rows_never_fall_back_to_the_radius(count):
    # many coincident butt strokes ending at x=80 over a grey fill; 4 pt past the end only the fill shows
    rows = " ".join("q 0 G 10 w 0 J 20 50 m 80 50 l S Q" for _ in range(count))
    doc = fitz.open()
    page = doc.new_page(width=120, height=100)
    xref = doc.get_new_xref()
    doc.update_object(xref, "<< >>")
    doc.update_stream(xref, ("0.8 g 0 0 120 100 re f " + rows).encode())
    doc.xref_set_key(page.xref, "Contents", f"{xref} 0 R")
    page = doc[0]
    streams = (doc.xref_stream(xref),)
    index = scan_page(streams, page_user_space_matrix(page))
    ink = probe.PageInk(page, streams)
    hits = np.flatnonzero(select(index, (84, 50, 84, 50), 3.0, "click", ink=ink)).tolist()
    assert hits == [0]
    assert ink.last_probe_count <= 2  # identical strokes share one render
    on = np.flatnonzero(select(index, (60, 50, 60, 50), 0.0, "click", ink=ink)).tolist()
    assert on == [count]  # on the strokes: the topmost one


@pytest.mark.parametrize("count", [64, 70, 200])
def test_many_distinct_rejected_rows_never_hide_the_visible_underlay(count):
    # distinct butt strokes ending at x=80 (each its own render) over a grey fill; 4 pt past the end only the fill shows.
    # The click time limit (D9) bounds the walk; a probe count cap would reject the fill unprobed (plan step 3).
    rows = " ".join(f"q 0 G 10 w 0 J 20 {50 + k / 1000:.3f} m 80 {50 + k / 1000:.3f} l S Q" for k in range(count))
    doc = fitz.open()
    page = doc.new_page(width=120, height=100)
    xref = doc.get_new_xref()
    doc.update_object(xref, "<< >>")
    doc.update_stream(xref, ("0.8 g 0 0 120 100 re f " + rows).encode())
    doc.xref_set_key(page.xref, "Contents", f"{xref} 0 R")
    page = doc[0]
    streams = (doc.xref_stream(xref),)
    index = scan_page(streams, page_user_space_matrix(page))
    ink = probe.PageInk(page, streams)
    hits = np.flatnonzero(select(index, (84, 50, 84, 50), 3.0, "click", ink=ink)).tolist()
    assert hits == [0]
    assert ink.last_probe_count == count + 1  # every stroke rendered once and rejected, then the fill


def test_points_past_the_page_pick_nothing():
    page = _page("fractional-crop-edge")
    index = scan_page(page.streams, page.frame)
    ink = probe.PageInk(page.page, page.streams)
    w = page.page.rect.width
    for v in ((w + 0.3, 40.0), (w + 3, 40.0), (-2.0, 40.0)):  # past the page's last (partial) pixel
        assert page.expected(v, 0.0) is None
        assert _pick(index, page, ink, v, 0.0) is None


def test_ink_from_other_streams_is_refused():
    page = _page("butt-rot90")
    index = scan_page(page.streams, page.frame)
    ink = probe.PageInk(page.page, (page.streams[0] + b" ",))
    with pytest.raises(ValueError, match="streams"):
        select(index, (1, 1, 1, 1), 0.0, "click", ink=ink)


def test_the_probe_page_is_its_own_document_and_never_the_live_one():
    page = _page("butt-rot90")
    ink = probe.PageInk(page.page, page.streams)
    doc = ink._probe[0]
    assert doc is not page.doc and doc.page_count == 1
    def state():
        return (page.doc.xref_length(), [page.doc.xref_object(x) for x in range(1, page.doc.xref_length())],
                page.doc.xref_stream(page.page.get_contents()[0]))

    before = state()
    index = scan_page(page.streams, page.frame)
    for v in page.points()[:50]:
        _pick(index, page, ink, v, 0.0)
    assert state() == before


# ----------------------------------------------------------------------------- production path (PDFModel)


BODY = b"0.8 g 0 0 300 400 re f 0 G 10 w 0 J 40 200 m 140 200 l S"


def _model(tmp_path: Path) -> PDFModel:
    doc = fitz.open()
    page = doc.new_page(width=300, height=400)
    page.insert_text((5, 5), " ")
    doc.update_stream(page.get_contents()[0], BODY)
    doc.xref_set_key(page.xref, "Rotate", "90")
    path = tmp_path / "v.pdf"
    doc.save(path)
    doc.close()
    model = PDFModel()
    model.open_pdf(str(path))
    streams, frame, _capture = model.vector_page_source(1)
    model.install_vector_index(1, scan_page(list(streams), frame))
    return model


def _click(model: PDFModel, user: tuple[float, float], tol: float):
    from model.geometry import unrotated_to_visual_point

    page = model.doc[0]
    p = fitz.Point(*user) * fitz.Matrix(*page_user_space_matrix(page))
    v = unrotated_to_visual_point(page, p)
    info = model.vector_select(VectorSelectionQuery(1, (v.x, v.y, v.x, v.y), tol, "click", "replace"))
    mask = model.vector_selection_mask()
    return info, (np.flatnonzero(mask).tolist() if mask is not None else [])


def test_production_click_past_a_butt_end_picks_the_underlay(tmp_path):
    model = _model(tmp_path)
    try:
        _info, rows = _click(model, (143.0, 200.0), 0.0)  # 3 pt past the butt end: grey underlay on screen
        assert rows == [0]
        _info, rows = _click(model, (138.0, 203.0), 0.0)  # on the stroke
        assert rows == [1]
        assert model.vector_last_click_probe_count >= 1
    finally:
        model.close()


def test_resident_bytes_counts_the_page_ink_after_a_click(tmp_path):
    model = _model(tmp_path)
    try:
        index = model.vector_index(1)
        before = vector_queries.resident_bytes(index)
        _click(model, (90.0, 200.0), 0.0)
        ink = vector_queries.cached_ink(index)
        assert ink is not None
        after = vector_queries.resident_bytes(index)  # raised AttributeError at d5115c12 (Opus P1 #5)
        assert after >= before + ink.nbytes  # the page ink is counted (plus small per-click query arrays)
        assert after - ink.nbytes < before + 1024
    finally:
        model.close()


def test_after_a_delete_the_old_stroke_is_not_picked(tmp_path):
    model = _model(tmp_path)
    try:
        info, rows = _click(model, (90.0, 200.0), 0.0)
        assert rows == [1]
        inputs = model.vector_plan_inputs(info.token)
        assert inputs is not None
        plan = plan_delete(*inputs)
        assert model.commit_vector_plan(plan, info.token) is not None
        _info, rows = _click(model, (90.0, 200.0), 0.0)
        assert rows == [0]  # the underlay, drawn where the deleted stroke was
    finally:
        model.close()


def test_a_failing_real_render_keeps_the_bytes_only_test(monkeypatch):
    page = _page("butt-rot90")
    index = scan_page(page.streams, page.frame)
    ink = probe.PageInk(page.page, page.streams)

    def boom(*_a, **_k):
        raise RuntimeError("MuPDF render error")

    monkeypatch.setattr(probe.PageInk, "region", boom)
    on_stroke = page.unrotated((page.page.rect.width - 60.0, 70.0))  # rot 90: user (70, 60) is displayed (h-60, 70)
    assert select(index, (*on_stroke, *on_stroke), 0.0, "click", ink=ink).tolist() == select(
        index, (*on_stroke, *on_stroke), 0.0, "click").tolist()


def test_a_failing_page_ink_build_keeps_the_click_working(tmp_path, monkeypatch):
    model = _model(tmp_path)
    try:
        def boom(self, *_a, **_k):
            raise RuntimeError("no display list")

        monkeypatch.setattr(probe.PageInk, "__init__", boom)
        info, rows = _click(model, (90.0, 200.0), 0.0)
        assert info is not None and rows == [1]
    finally:
        model.close()


def test_a_malformed_indirect_state_keeps_its_valid_sibling():
    from model.vector_paths.extgstate import resolve_extgstate

    doc = fitz.open()
    page = doc.new_page(width=100, height=100)
    bad = doc.get_new_xref()
    doc.update_object(bad, "42")
    doc.xref_set_key(page.xref, "Resources", f"<< /ExtGState << /Bad {bad} 0 R /Name /X /Good << /LW 8 >> >> >>")
    data = doc.tobytes()
    with fitz.open(stream=data, filetype="pdf") as reopened:
        table = resolve_extgstate(reopened, reopened[0].xref)
    assert b"/Good" in table and b"/Bad" not in table and b"/Name" not in table
