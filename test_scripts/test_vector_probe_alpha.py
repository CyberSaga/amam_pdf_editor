"""B7 drafts 6c commit 2 (design plans/b7-drafts-6c-design.md 2.4, C-1, C-3, C-5, R1, R1c, R2, R3, R9): the click
probe draws each row's ExtGState alpha, and the bytes-only test never lets a known-invisible paint win.

Expected picks come ONLY from the oracle (design section 4): the real page rendered as is and with the candidate
row's paint operator replaced by ``n``; the topmost row whose removal changes the click pixel by at least
``probe.VISIBLE`` is the expected pick, else nothing.  Each fixture also carries a designed label, and the oracle must
agree with it first, so a broken oracle cannot make the expectations follow the code.

Tables come from ``capture_extgstate`` on the test document (saved and reopened, so the file proof runs); every test
asserts the captured names first, so an EMPTY table cannot make a test pass for the wrong reason.
"""

from __future__ import annotations

import dataclasses
import logging
import math

import fitz
import numpy as np
import pytest

from model.pdf_content_ops import page_user_space_matrix
from model.vector_paths import extgstate as extgstate_module
from model.vector_paths import probe
from model.vector_paths.extgstate import EMPTY_EXTGSTATE, ExtGStateAttestations, capture_extgstate, table_digest
from model.vector_paths.index import select, select_with_reason
from model.vector_paths.scan import PathFlag, scan_page

ZOOM = 4  # oracle pixels: the probe's grid at a zero-tolerance click
HEIGHT = 200
CLIP = ("q 0 0 200 200 re W n ", " Q")  # the CAD/office wrapper: every row inside is CLIPPED (bytes-only test)
_KEEP: list = []  # documents whose display lists are in use


Row = tuple[str, str]  # (row text with "{P}" for its paint operator, the paint operator)


class Fixture:
    """One saved-and-reopened page built from ``rows``; the scan inputs, the captured table and the page ink."""

    def __init__(self, rows: tuple[Row, ...], states: str, *, clip: bool = False, off: int | None = None) -> None:
        self.rows, self.states, self.clip = rows, states, clip
        self.offset = 1 if clip else 0  # the wrapper's own `re W n` path is index row 0
        body = " ".join(text.replace("{P}", "n" if k == off else paint) for k, (text, paint) in enumerate(rows))
        if clip:
            body = CLIP[0] + body + CLIP[1]
        with fitz.open() as doc:
            page = doc.new_page(width=200, height=HEIGHT)
            if states:
                doc.xref_set_key(page.xref, "Resources", f"<< /ExtGState << {states} >> >>")
            xref = doc.get_new_xref()
            doc.update_object(xref, "<< >>")
            doc.update_stream(xref, body.encode("ascii"))
            doc.xref_set_key(page.xref, "Contents", f"{xref} 0 R")
            source = doc.tobytes()
        self.doc = fitz.open(stream=source, filetype="pdf")
        _KEEP.append(self.doc)
        self.page = self.doc[0]
        self.frame = page_user_space_matrix(self.page)
        assert self.frame is not None
        self.streams = tuple(self.doc.xref_stream(x) for x in self.page.get_contents())
        self.capture = capture_extgstate(
            self.doc, self.page.xref, attestations=ExtGStateAttestations(), serialized=False,
        )
        self.pix = self.page.get_pixmap(matrix=fitz.Matrix(ZOOM, ZOOM), colorspace=fitz.csRGB, alpha=False)

    def scan(self, fast: bool, table=None):
        index = scan_page(
            self.streams, self.frame, accelerated=fast,
            extgstate=self.capture.table if table is None else table,
        )
        assert index.scanner == ("F" if fast else "G")
        assert len(index.paths) == len(self.rows) + self.offset
        return index

    def ink(self) -> probe.PageInk:
        return probe.PageInk(self.page, self.streams)


_FIXTURES: dict[tuple, Fixture] = {}


def _fixture(rows: tuple[Row, ...], states: str, *, clip: bool = False, off: int | None = None) -> Fixture:
    key = (rows, states, clip, off)
    if key not in _FIXTURES:
        _FIXTURES[key] = Fixture(rows, states, clip=clip, off=off)
    return _FIXTURES[key]


def _to_page(user: tuple[float, float]) -> tuple[float, float]:
    return (user[0], HEIGHT - user[1])


def _oracle(rows: tuple[Row, ...], states: str, user: tuple[float, float], *, clip: bool = False) -> int | None:
    """The topmost row whose paint, replaced by ``n``, changes the click pixel by at least VISIBLE; else None."""
    real = _fixture(rows, states, clip=clip)
    x, y = _to_page(user)
    ix, iy = math.floor(ZOOM * x), math.floor(ZOOM * y)
    here = real.pix.pixel(ix, iy)
    for k in reversed(range(len(rows))):
        without = _fixture(rows, states, clip=clip, off=k).pix.pixel(ix, iy)
        if max(abs(a - b) for a, b in zip(here, without, strict=True)) >= probe.VISIBLE:
            return k
    return None


def _pick(fx: Fixture, index, user, ink, tol=0.0) -> int | None:
    """The picked row as a content row of ``fx`` (the oracle's numbering)."""
    x, y = _to_page(user)
    hits = np.flatnonzero(select(index, (x, y, x, y), tol, "click", ink=ink)).tolist()
    assert len(hits) <= 1
    return hits[0] - fx.offset if hits else None


def _alphas(fx: Fixture, index, row: int) -> tuple[float, float]:
    paint = index.paints[index.paint_id[row + fx.offset]]
    return float(paint["fill_alpha"]), float(paint["stroke_alpha"])


# ----------------------------------------------------------------------------- R1 / R1c: S5a

S5A_STATES = "/T << /ca 0 >>"
S5A: tuple[Row, ...] = (
    ("0 G 2 w 10 50 m 190 50 l {P}", "S"),  # 0: a visible line
    ("q /T gs 1 g 40 30 120 40 re {P} Q", "f"),  # 1: a fully transparent fill over it
)
S5A_CLICK = (100.0, 50.0)  # on the line, under the fill


@pytest.mark.parametrize("clip", [False, True], ids=["R1-probed", "R1c-clipped"])
def test_s5a_oracle_agrees_with_the_designed_label(clip):
    fx = _fixture(S5A, S5A_STATES, clip=clip)
    assert set(fx.capture.table) == {b"/T"}
    assert _oracle(S5A, S5A_STATES, S5A_CLICK, clip=clip) == 0  # the line: the fill paints nothing


@pytest.mark.parametrize("fast", [False, True], ids=["G", "F"])
@pytest.mark.parametrize("clip", [False, True], ids=["R1-probed", "R1c-clipped"])
def test_s5a_click_on_a_line_under_a_ca_zero_fill_picks_the_line(clip, fast):
    fx = _fixture(S5A, S5A_STATES, clip=clip)
    assert set(fx.capture.table) == {b"/T"}
    index = fx.scan(fast)
    assert _alphas(fx, index, 1) == (0.0, 1.0)
    clipped = (index.paths["flags"][fx.offset :] & int(PathFlag.CLIPPED)) != 0
    assert clipped.tolist() == [clip, clip]  # R1c: both rows take the bytes-only test behind the gate
    expected = _oracle(S5A, S5A_STATES, S5A_CLICK, clip=clip)
    assert _pick(fx, index, S5A_CLICK, fx.ink()) == expected == 0
    # the bytes-only test alone (no page ink) judges the fill's known alpha too (C-1)
    assert _pick(fx, index, S5A_CLICK, None) == 0


# ----------------------------------------------------------------------------- R2 end to end: the alpha ladder

LADDER_STATES = "/F0 << /ca 0 >> /F2 << /ca 0.02 >> /F5 << /ca 0.5 >> /F10 << /ca 1 >> /S0 << /CA 0 >>"
LADDER: tuple[Row, ...] = (
    ("0 G 2 w 10 50 m 190 50 l {P}", "S"),  # 0: the line
    ("q /F0 gs 1 g 20 40 30 20 re {P} Q", "f"),  # 1: ca 0
    ("q /F2 gs 1 g 60 40 30 20 re {P} Q", "f"),  # 2: ca 0.02
    ("q /F5 gs 1 g 100 40 30 20 re {P} Q", "f"),  # 3: ca 0.5
    ("q /F10 gs 1 g 140 40 30 20 re {P} Q", "f"),  # 4: ca 1
    ("0.5 g 10 80 180 20 re {P}", "f"),  # 5: a grey fill
    ("q /S0 gs 0 G 4 w 10 90 m 190 90 l {P} Q", "S"),  # 6: a CA 0 stroke over it
)
# click order: every new alpha level after an earlier render on the same PageInk (C-3)
LADDER_CLICKS = (((155.0, 50.0), 4), ((115.0, 50.0), 3), ((75.0, 50.0), 0), ((35.0, 50.0), 0), ((100.0, 90.0), 5))


@pytest.mark.parametrize("clip", [False, True], ids=["probed", "clipped"])
def test_ladder_oracle_agrees_with_the_designed_labels(clip):
    fx = _fixture(LADDER, LADDER_STATES, clip=clip)
    assert set(fx.capture.table) == {b"/F0", b"/F2", b"/F5", b"/F10", b"/S0"}
    for user, designed in LADDER_CLICKS:
        assert _oracle(LADDER, LADDER_STATES, user, clip=clip) == designed, user


@pytest.mark.parametrize("fast", [False, True], ids=["G", "F"])
def test_r2_alpha_ladder_through_one_page_ink(fast):
    fx = _fixture(LADDER, LADDER_STATES)
    assert set(fx.capture.table) == {b"/F0", b"/F2", b"/F5", b"/F10", b"/S0"}
    index = fx.scan(fast)
    assert not ((index.paths["flags"] & int(PathFlag.CLIPPED)) != 0).any()  # every row is probed
    assert [_alphas(fx, index, r) for r in (1, 3, 4, 6)] == [(0.0, 1.0), (0.5, 1.0), (1.0, 1.0), (1.0, 0.0)]
    ink = fx.ink()
    assert ink._probe is not None
    probe_doc, probe_page, _ = ink._probe
    page_print = probe_doc.xref_object(probe_page.xref, compressed=True)
    kind, value = probe_doc.xref_get_key(probe_page.xref, "Resources/ExtGState")
    assert kind == "xref"  # one indirect ExtGState dictionary, made with the probe page (C-3)
    sizes = []
    got = []
    for user, _designed in LADDER_CLICKS:
        got.append(_pick(fx, index, user, ink))
        sizes.append(len(ink.alpha_names))
    expected = [_oracle(LADDER, LADDER_STATES, user) for user, _ in LADDER_CLICKS]
    assert got == expected == [4, 3, 0, 0, 5]
    # ca 1 adds nothing (today's bytes); each new level is one more resource, added after earlier renders
    assert sizes == [0, 1, 2, 3, 4]
    assert probe_doc.xref_object(probe_page.xref, compressed=True) == page_print  # the page object never replaced
    assert probe_doc.xref_get_key(probe_page.xref, "Resources/ExtGState") == (kind, value)
    holder = int(value.split()[0])
    names = {f"/{key}" for key in probe_doc.xref_get_keys(holder)}
    assert names == {name.decode() for name in ink.alpha_names.values()}
    # a second pass over the same ink (cached resources, fresh click caches) answers the same
    assert [_pick(fx, index, user, ink) for user, _ in LADDER_CLICKS] == expected


@pytest.mark.parametrize("fast", [False, True], ids=["G", "F"])
def test_r2_alpha_ladder_bytes_only_behind_the_gate(fast):
    fx = _fixture(LADDER, LADDER_STATES, clip=True)
    index = fx.scan(fast)
    assert ((index.paths["flags"][fx.offset :] & int(PathFlag.CLIPPED)) != 0).all()
    ink = fx.ink()
    got = [_pick(fx, index, user, ink) for user, _ in LADDER_CLICKS]
    # 0.02 is below VISIBLE / 255 (5.1 of 255), 0.5 and 1 are not
    assert got == [_oracle(LADDER, LADDER_STATES, user, clip=True) for user, _ in LADDER_CLICKS] == [4, 3, 0, 0, 5]


# ----------------------------------------------------------------------------- C-1: both parts judged apart, dots

PARTS_STATES = "/S0 << /CA 0 >>"
PARTS: tuple[Row, ...] = (
    ("0.85 g 0 0 200 200 re {P}", "f"),  # 0: a grey underlay
    ("q /S0 gs 0 G 1 g 8 w 40 40 m 160 40 l 160 100 l 40 100 l h {P} Q", "B"),  # 1: visible fill, invisible stroke
    ("q /S0 gs 0 G 1 J 8 w 20 160 m 30 160 l 60 150 m h {P} Q", "S"),  # 2: an invisible round dot
)
PARTS_CLICKS = (((100.0, 70.0), 1), ((100.0, 37.0), 0), ((60.0, 150.0), 0))  # interior, outer stroke edge, dot


def test_parts_oracle_agrees_with_the_designed_labels():
    fx = _fixture(PARTS, PARTS_STATES, clip=True)
    assert set(fx.capture.table) == {b"/S0"}
    for user, designed in PARTS_CLICKS:
        assert _oracle(PARTS, PARTS_STATES, user, clip=True) == designed, user


@pytest.mark.parametrize("fast", [False, True], ids=["G", "F"])
@pytest.mark.parametrize("gated", [True, False], ids=["gated", "ungated"])
def test_bytes_only_test_judges_fill_and_stroke_alpha_apart_and_drops_an_invisible_dot(fast, gated):
    fx = _fixture(PARTS, PARTS_STATES, clip=True)
    index = fx.scan(fast)
    assert _alphas(fx, index, 1) == (1.0, 0.0) and _alphas(fx, index, 2) == (1.0, 0.0)
    assert len(index.dots) == 1 and int(index.dots["path"][0]) == 2 + fx.offset
    assert ((index.paths["flags"][fx.offset :] & int(PathFlag.CLIPPED)) != 0).all()
    ink = fx.ink() if gated else None
    for user, _designed in PARTS_CLICKS:
        expected = _oracle(PARTS, PARTS_STATES, user, clip=True)
        x, y = _to_page(user)
        mask, _skipped, reason = select_with_reason(index, (x, y, x, y), 0.0, "click", ink=ink)
        assert reason is None, user  # an invisible clipped dot is not an unresolved one (D11)
        hits = (np.flatnonzero(mask) - fx.offset).tolist()
        assert hits == ([] if expected is None else [expected]), user


# ----------------------------------------------------------------------------- R3 pins (C-5): unknown alpha

SMASK_STATES = "/SM << /SMask << /S /Alpha >> /ca 0 >> /Ok << /LW 2 >>"
SMASK: tuple[Row, ...] = (
    ("0 G 2 w 10 50 m 190 50 l {P}", "S"),  # 0: a visible line
    ("q /SM gs 1 g 40 30 120 40 re {P} Q", "f"),  # 1: a fill under an unadmitted soft mask
)


@pytest.mark.parametrize("fast", [False, True], ids=["G", "F"])
@pytest.mark.parametrize("clip", [False, True], ids=["probed", "clipped"])
def test_r3_pin_a_soft_masked_fill_over_a_line_is_still_picked(clip, fast):
    # pinned as today's behaviour (O-4): unknown alpha keeps the opaque probe and the bytes-only hit
    fx = _fixture(SMASK, SMASK_STATES, clip=clip)
    assert set(fx.capture.table) == {b"/Ok"}  # the soft-mask state is unknown, the other one admitted
    index = fx.scan(fast)
    fill, stroke = _alphas(fx, index, 1)
    assert math.isnan(fill) and math.isnan(stroke)
    assert _pick(fx, index, S5A_CLICK, fx.ink()) == 1
    assert _pick(fx, index, S5A_CLICK, None) == 1


def _schema3_view(index):
    """The index with its paint table dropped: what a pick read before 6c."""
    return dataclasses.replace(
        index, paints=np.zeros(0, dtype=index.paints.dtype), paint_id=np.zeros(0, dtype=index.paint_id.dtype),
    )


@pytest.mark.parametrize("fast", [False, True], ids=["G", "F"])
@pytest.mark.parametrize("clip", [False, True], ids=["probed", "clipped"])
def test_r3_pin_an_over_budget_page_picks_what_it_picks_today(clip, fast, monkeypatch):
    states = S5A_STATES + " /Ok << /LW 2 >>"
    monkeypatch.setattr(extgstate_module, "MAX_STATE_ENTRIES", 1)  # two states: over the cap
    fx = Fixture(S5A, states, clip=clip)  # not cached: its capture ran under the lowered cap
    monkeypatch.undo()
    assert fx.capture.table is EMPTY_EXTGSTATE  # over budget: bytes-only, no refusal (D2)
    assert set(_fixture(S5A, states, clip=clip).capture.table) == {b"/T", b"/Ok"}  # within the cap: both
    index = fx.scan(fast)
    fill, stroke = _alphas(fx, index, 1)
    assert math.isnan(fill) and math.isnan(stroke)
    today = _schema3_view(index)
    for ink in (fx.ink(), None):
        assert _pick(fx, index, S5A_CLICK, ink) == 1  # today: the invisible fill (unknown alpha, C-5)
        for user in ((100.0, 50.0), (20.0, 50.0), (100.0, 40.0), (100.0, 120.0), (5.0, 5.0)):
            for tol in (0.0, 2.0):
                x, y = _to_page(user)
                assert np.array_equal(
                    select(index, (x, y, x, y), tol, "click", ink=ink),
                    select(today, (x, y, x, y), tol, "click", ink=ink),
                ), (user, tol)


@pytest.mark.parametrize("fast", [False, True], ids=["G", "F"])
def test_an_opaque_page_draws_today_probe_bytes(fast):
    rows: tuple[Row, ...] = (("0 G 2 w 10 50 m 190 50 l {P}", "S"), ("q /O gs 1 g 40 30 120 40 re {P} Q", "f"))
    fx = _fixture(rows, "/O << /ca 1 /CA 1 >>")
    assert set(fx.capture.table) == {b"/O"}
    index = fx.scan(fast)
    assert _alphas(fx, index, 1) == (1.0, 1.0)
    ink = fx.ink()
    assert _pick(fx, index, S5A_CLICK, ink) == 1
    assert ink.alpha_names == {}  # no resource: the opaque probe content carries no gs
    probe_doc, _, contents = ink._probe
    assert b"gs" not in probe_doc.xref_stream(contents)


# ----------------------------------------------------------------------------- R9: the table digest

def test_r9_an_ink_whose_table_digest_differs_from_the_index_is_no_ink(caplog):
    fx = _fixture(S5A, S5A_STATES)
    index = fx.scan(False)
    ink = fx.ink()
    assert index.extgstate_digest == fx.capture.digest == table_digest(fx.capture.table)
    assert probe.matches(index, ink)  # no digest handed in: the stream check alone, as today
    assert probe.matches(index, ink, extgstate_digest=fx.capture.digest)
    other = table_digest(EMPTY_EXTGSTATE)
    assert other != index.extgstate_digest
    with caplog.at_level(logging.INFO, logger=probe.__name__):
        assert not probe.matches(index, ink, extgstate_digest=other)
    assert any("digest" in record.getMessage() for record in caplog.records)
    # no ink: the click keeps the bytes-only test
    assert _pick(fx, index, S5A_CLICK, None) == _oracle(S5A, S5A_STATES, S5A_CLICK) == 0
