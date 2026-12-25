"""U4 prototype: small documents on which a form edit used to go wrong without a refusal (review of 2026-12-24).

Each one either refuses now, or changes the edited occurrence and nothing else.  The documents are written by hand; what is
expected is stated as ink (MuPDF always, Poppler when it is installed)."""

from __future__ import annotations

import random
import sys
from pathlib import Path

import fitz
import numpy as np
import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
for entry in (str(REPO_ROOT), str(REPO_ROOT / "scripts"), str(REPO_ROOT / "test_scripts")):
    if entry not in sys.path:
        sys.path.insert(0, entry)

import form_oracles as oracle  # noqa: E402
import probe_form_edits as probe  # noqa: E402

from model.form_proto import edits, fork, glyph_text, ink, style, topology  # noqa: E402
from model.form_proto.ink import Pen  # noqa: E402
from model.vector_paths import commit_state as cs  # noqa: E402
from model.vector_paths.extgstate import resolve_extgstate  # noqa: E402
from model.vector_paths.scan import scan_page  # noqa: E402

FIRST = 5  # the object number of the first extra object
HELVETICA = b"<</Type/Font/Subtype/Type1/BaseFont/Helvetica/Encoding/WinAnsiEncoding>>"
COURIER = b"<</Type/Font/Subtype/Type1/BaseFont/Courier/Encoding/WinAnsiEncoding>>"
FRAME = (1.0, 0.0, 0.0, -1.0, 0.0, 300.0)


def _stream(entries: bytes, data: bytes) -> bytes:
    return b"<<%b/Length %d>>stream\n" % (entries, len(data)) + data + b"\nendstream"


def _form(data: bytes, entries: bytes = b"/Resources<<>>", box: bytes = b"0 0 200 200") -> bytes:
    return _stream(b"/Type/XObject/Subtype/Form/BBox[%b]" % box + entries, data)


def _doc(content: bytes, resources: bytes, *more: bytes, contents: bytes = b"4 0 R", generation: int = 0) -> bytes:
    """One 300 x 300 page; ``more`` are objects 5, 6, ...  ``generation`` is that of the page's content stream."""
    bodies = [
        b"<</Type/Catalog/Pages 2 0 R>>", b"<</Type/Pages/Count 1/Kids[3 0 R]>>",
        b"<</Type/Page/Parent 2 0 R/MediaBox[0 0 300 300]/Contents %b/Resources<<%b>>>>" % (contents, resources),
        _stream(b"", content), *more,
    ]
    out, table = bytearray(b"%PDF-1.7\n"), bytearray(b"0000000000 65535 f \n")
    for number, body in enumerate(bodies, 1):
        gen = generation if number == 4 else 0
        table += b"%010d %05d n \n" % (len(out), gen)
        out += b"%d %d obj\n" % (number, gen) + body + b"\nendobj\n"
    start = len(out)
    out += b"xref\n0 %d\n" % (len(bodies) + 1) + table
    return bytes(out + b"trailer\n<</Size %d/Root 1 0 R>>\nstartxref\n%d\n%%%%EOF\n" % (len(bodies) + 1, start))


def _open(data: bytes, index: int = 0) -> tuple[fitz.Document, topology.Occurrence]:
    doc = fitz.open("pdf", data)
    return doc, topology.walk_page(doc, 0).occurrences[index]


def _row(source: edits.FormIndex, row: int = 0) -> np.ndarray:
    mask = np.zeros(len(source.index.paths), dtype=bool)
    mask[row] = True
    return mask


def _refused(code: str, make) -> None:
    with pytest.raises(fork.FormEditRefused) as caught:
        make()
    assert caught.value.code == code, caught.value


def _move(data: bytes, dx: float, dy: float = 0.0, index: int = 0) -> bytes:
    doc, occurrence = _open(data, index)
    source = edits.index_form(doc, occurrence)
    return edits.move_paths(source, _row(source), dx, dy)


def _same_ink(first: bytes, second: bytes, folder: Path) -> None:
    for name, a, b in _renders(first, second, folder):
        assert oracle.worst(a, b) == 0, name


def _renders(first: bytes, second: bytes, folder: Path):
    yield "mupdf", oracle.render_mupdf(first)[0], oracle.render_mupdf(second)[0]
    if oracle.pdftoppm() is not None:
        yield "poppler", oracle.render_poppler(first, folder)[0], oracle.render_poppler(second, folder)[0]


# ------------------------------------------------------------------------------------------------- the fork


def test_a_content_stream_of_another_generation_keeps_its_reference(tmp_path):
    data = _doc(b"q /A Do Q", b"/XObject<</A 5 0 R>>", _form(b"10 10 40 40 re f"), _stream(b"", b"0 0 1 rg 200 200 50 50 re f "),
                contents=b"[4 3 R 6 0 R]", generation=3)
    doc, occurrence = _open(data)
    streams = [x for x, _ in topology.page_streams(doc, doc[0])]
    assert streams == [4, 6]
    data2 = data.replace(b"[4 3 R 6 0 R]", b"[6 0 R 4 3 R]")
    for before in (data, data2):
        doc, occurrence = _open(before)
        fork.fork_occurrence(doc, occurrence, doc.xref_stream(occurrence.leaf.xref))
        _same_ink(before, doc.tobytes(no_new_id=True), tmp_path)
    swapped = _doc(b"0 0 1 rg 200 200 50 50 re f ", b"/XObject<</A 5 0 R>>", _form(b"10 10 40 40 re f"),
                   _stream(b"", b"q /A Do Q"), contents=b"[4 3 R 6 0 R]", generation=3)
    doc, occurrence = _open(swapped)
    fork.fork_occurrence(doc, occurrence, doc.xref_stream(occurrence.leaf.xref))
    assert "4 3 R" in doc.xref_object(occurrence.page_xref)
    _same_ink(swapped, doc.tobytes(no_new_id=True), tmp_path)


def test_a_sibling_without_resources_still_finds_the_source_form(tmp_path):
    data = _doc(b"q /A Do Q q 1 0 0 1 100 100 cm /B Do Q", b"/XObject<</A 5 0 R/B 6 0 R>>",
                _form(b"10 10 40 40 re f"), _form(b"/A Do", b""))
    doc, occurrence = _open(data)
    fork.fork_occurrence(doc, occurrence, doc.xref_stream(occurrence.leaf.xref))
    _same_ink(data, doc.tobytes(no_new_id=True), tmp_path)


def test_a_name_looked_up_past_the_nearest_resources_is_kept(tmp_path):
    """Poppler goes on to the invoker's /Resources when a form's own lack the name; MuPDF paints nothing there."""
    for holder in (_form(b"/A Do", b"/Resources<<>>"), _form(b"/C Do", b"/Resources<</XObject<</C 7 0 R>>>>")):
        data = _doc(b"q /A Do Q q 1 0 0 1 100 100 cm /B Do Q", b"/XObject<</A 5 0 R/B 6 0 R>>",
                    _form(b"10 10 40 40 re f"), holder, _form(b"/#41 Do", b""))
        doc, occurrence = _open(data)
        fork.fork_occurrence(doc, occurrence, doc.xref_stream(occurrence.leaf.xref))
        _same_ink(data, doc.tobytes(no_new_id=True), tmp_path)


@pytest.mark.parametrize("entries", [
    b"/Type/Form", b"/Type/Xobject", b"/Type/Font", b"/Type/XObject/N 3", b"/Type/XObject/Length1 5", b"/FunctionType 4",
    b"/ShadingType 1", b"/CMapName/X", b"/CIDSystemInfo<<>>", b"/Type 9 0 R", b"/Width 9/Height 9",
])
def test_a_sibling_with_a_wrong_type_or_a_stray_key_still_paints(entries, tmp_path):
    for call in (b"/A Do", b"/#41%x\nDo"):
        sibling = _stream(b"/Subtype/Form/BBox[0 0 200 200]" + entries, call)
        data = _doc(b"q /A Do Q q 1 0 0 1 100 100 cm /B Do Q", b"/XObject<</A 5 0 R/B 6 0 R>>", _form(b"10 10 40 40 re f"), sibling)
        doc, occurrence = _open(data)
        fork.fork_occurrence(doc, occurrence, doc.xref_stream(occurrence.leaf.xref))
        after = doc.tobytes(no_new_id=True)
        assert (oracle.render_mupdf(after)[0][200:] < 128).any()  # both squares were there to lose
        _same_ink(data, after, tmp_path)


def test_a_name_unreadable_content_may_invoke_is_kept_and_an_image_is_not_content():
    image = b"/Type/XObject/Subtype/Image/Width 5/Height 1/BitsPerComponent 8/ColorSpace/DeviceGray"
    for other, kept in ((_form(b"/A Do ) >>", b""), True), (_stream(image, b"/A Do"), False), (_form(b"/A gs /AB Do", b""), False)):
        doc, occurrence = _open(_doc(b"/A Do", b"/XObject<</A 5 0 R/B 6 0 R>>", _form(b"10 10 40 40 re f"), other))
        result = fork.fork_occurrence(doc, occurrence, b"0 0 9 9 re f")
        assert (5 not in fork.orphaned(doc, result)) is kept


def test_a_name_an_annotation_or_a_pattern_needs_is_kept():
    page = b"/XObject<</A 5 0 R>>"
    tile = _stream(b"/PatternType 1/PaintType 1/TilingType 1/BBox[0 0 9 9]/XStep 9/YStep 9", b"/A Do")
    glyph = b"<</Type/Font/Subtype/Type3/FontBBox[0 0 9 9]/FontMatrix[1 0 0 1 0 0]/CharProcs<</a 7 0 R>>>>"
    for resources, more in (
        (b"/Pattern<</P 6 0 R>>", (tile,)), (b"/Font<</T 6 0 R>>", (glyph, _stream(b"", b"9 0 d0 /A Do"))),
        (b"/Pattern<</P 6 0 R>>", (tile.replace(b"/A Do", b"/Z Do"),)),
    ):
        doc, occurrence = _open(_doc(b"/A Do", page + resources, _form(b"10 10 40 40 re f"), *more))
        result = fork.fork_occurrence(doc, occurrence, b"0 0 9 9 re f")
        assert (5 in fork.orphaned(doc, result)) is (b"/Z Do" in more[0])
    for annots in (b"[6 0 R]", b"[<</Type/Annot/Subtype/Stamp/Rect[0 0 9 9]/AP<</N 7 0 R>>>>]"):
        data = _doc(b"/A Do", page, _form(b"10 10 40 40 re f"),
                    b"<</Type/Annot/Subtype/Stamp/Rect[0 0 9 9]/AP<</N 7 0 R>>>>", _form(b"/A Do", b""))
        doc, occurrence = _open(data.replace(b"/Type/Page/", b"/Annots%b/Type/Page/" % annots))
        result = fork.fork_occurrence(doc, occurrence, b"0 0 9 9 re f")
        assert 5 not in fork.orphaned(doc, result), annots


def test_the_pages_not_edited_stay_the_same(tmp_path):
    """Two more pages share the edited page's content stream (generation 3), its /Resources and the form."""
    data = _doc(b"q /A Do Q 0 0 1 rg 200 200 50 50 re f", b"", _form(b"10 10 40 40 re f"), _form(b"/A Do", b""),
                b"<</XObject<</A 5 0 R/B 6 0 R>>>>", b"[4 3 R]",
                b"<</Type/Page/Parent 2 0 R/MediaBox[0 0 300 300]/Contents 8 0 R/Resources 7 0 R>>",
                b"<</Type/Page/Parent 2 0 R/MediaBox[0 0 300 300]/Contents 11 0 R/Resources 7 0 R>>",
                _stream(b"", b"/B Do"), contents=b"8 0 R", generation=3)
    data = data.replace(b"/Resources<<>>>>", b"/Resources 7 0 R>>", 1).replace(b"/Count 1/Kids[3 0 R]", b"/Count 3/Kids[3 0 R 9 0 R 10 0 R]")
    doc, occurrence = _open(data)  # MuPDF rebuilds the table after the two replacements: both sides start from its bytes
    before = doc.tobytes(no_new_id=True)
    doc, occurrence = _open(before)
    assert len(doc) == 3 and b"4 3 obj" in before
    table, items = cs.digest_table(doc), topology.object_items(doc, occurrence.page_xref)
    result = fork.fork_occurrence(doc, occurrence, b"20 100 40 40 re f")
    assert fork.foreign_changes(table, items, doc, result) == []
    old, new = oracle.render_both(before, tmp_path), oracle.render_both(doc.tobytes(no_new_id=True), tmp_path)
    for engine in old:
        assert [oracle.worst(a, b) > 0 for a, b in zip(old[engine], new[engine], strict=True)] == [True, False, False], engine
        assert all((page < 200).any() for page in old[engine]), engine


def test_a_form_that_invokes_itself_is_refused():
    data = _doc(b"/A Do", b"/XObject<</A 5 0 R>>",
                _form(b"10 10 40 40 re f 1 0 0 1 100 100 cm /A Do", b"/Resources<</XObject<</A 5 0 R>>>>"))
    doc, occurrence = _open(data)
    assert fork.refusal(doc, occurrence).code == "cycle"


def test_an_equal_length_change_after_the_walk_is_stale():
    data = _doc(b"/A Do", b"/XObject<</A 5 0 R>>", _form(b"10 10 40 40 re f"))
    doc, occurrence = _open(data)
    items = doc.xref_object(5)
    doc.update_stream(5, b"20 20 40 40 re f", compress=False)
    assert set(topology.object_items(doc, 5)) == {"/Type", "/Subtype", "/BBox", "/Resources", "/Length"}, items
    assert fork.refusal(doc, occurrence).code == "stale"


def test_a_page_over_the_budget_is_a_refusal(monkeypatch):
    doc, occurrence = _open(_doc(b"/A Do", b"/XObject<</A 5 0 R>>", _form(b"10 10 40 40 re f")))
    monkeypatch.setattr(topology, "MAX_DECODED_BYTES", 4)
    assert fork.refusal(doc, occurrence).code == "budget"


def test_a_cycle_through_a_sibling_refuses_only_the_chains_it_touches():
    names = b"/Resources<</XObject<</L 6 0 R/S 7 0 R>>>>"
    outer = _form(b"/L Do /S Do", names)
    data = _doc(b"/O Do", b"/XObject<</O 5 0 R>>", outer, _form(b"0 0 9 9 re f"),
                _form(b"/O Do", b"/Resources<</XObject<</O 5 0 R>>>>"))
    doc, occurrence = _open(data, 1)
    assert occurrence.leaf.xref == 6
    assert fork.refusal(doc, occurrence).code == "cycle"
    data = _doc(b"/O Do", b"/XObject<</O 5 0 R>>", outer, _form(b"0 0 9 9 re f"),
                _form(b"/S Do", b"/Resources<</XObject<</S 7 0 R>>>>"))
    doc, occurrence = _open(data, 1)
    assert fork.refusal(doc, occurrence) is None


# ------------------------------------------------------------------------------------------------- moves


SQUARE = _form(b"0 0 1 RG 10 60 30 30 re f")


def test_a_move_under_inherited_named_state_refuses_unless_the_state_moves_nothing():
    mask = _form(b"1 g 0 0 60 200 re f", b"/Group<</S/Transparency/CS/DeviceGray>>/Resources<<>>")
    page = b"/G gs /A Do"
    entries = b"/XObject<</A 5 0 R>>/ExtGState<</G<<%b>>>>"
    for state in (b"/SMask<</S/Luminosity/G 6 0 R>>", b"/LW 40", b"/ML 3", b"/Unknown 1"):
        _refused("inherited_state", lambda state=state: _move(_doc(page, entries % state, SQUARE, mask), 100.0))
    for state in (b"/ca 0.5", b"/SMask/None/BM/Normal", b"/Type/ExtGState/SA true"):
        assert b"cm" in _move(_doc(page, entries % state, SQUARE, mask), 100.0)
    pattern = _stream(b"/PatternType 1/PaintType 1/TilingType 1/BBox[0 0 9 9]/XStep 9/YStep 9/Resources<<>>", b"1 0 0 rg 0 0 5 5 re f")
    data = _doc(b"/Pattern cs /P0 scn /A Do", b"/XObject<</A 5 0 R>>/Pattern<</P0 6 0 R>>", SQUARE, pattern)
    _refused("inherited_state", lambda: _move(data, 10.0))


def test_a_text_clip_before_the_do_counts_as_a_clip():
    for mode, clipped in ((7, True), (0, False)):
        content = b"BT /F1 200 Tf %d Tr 20 50 Td (H) Tj ET /A Do" % mode
        doc, occurrence = _open(_doc(content, b"/XObject<</A 5 0 R>>/Font<</F1 6 0 R>>", _form(b"52 60 3 20 re f"), HELVETICA))
        assert occurrence.links[0].call.clipped is clipped
        assert occurrence.clipped is clipped


def test_a_text_clip_whose_mode_comes_from_the_page_counts_in_a_nested_form():
    middle = _form(b"BT /F1 200 Tf 20 50 Td (H) Tj ET /L Do", b"/Resources<</XObject<</L 6 0 R>>/Font<</F1 7 0 R>>>>")
    for mode, clipped in ((b"7 Tr ", True), (b"", False), (b"0 Tr ", False)):
        data = _doc(mode + b"/O Do", b"/XObject<</O 5 0 R>>", middle, _form(b"52 60 3 20 re f"), HELVETICA)
        doc, occurrence = _open(data, 1)
        assert occurrence.clipped is clipped
        if clipped:
            _refused("clipped", lambda data=data: _move(data, 1.0, index=1))
        else:
            assert _move(data, 1.0, index=1)


def test_a_miter_tip_and_a_dot_count_as_ink_at_the_form_box():
    def data(content):
        return _doc(b"/A Do", b"/XObject<</A 5 0 R>>", _form(content))

    tip = b"10 w 20 90 m 80 96.6 l 20 103.2 l S"
    _refused("leaves_bbox", lambda: _move(data(tip), 110.0))
    assert _move(data(b"1 j " + tip), 110.0)  # a round join has no tip
    _refused("leaves_bbox", lambda: _move(data(b"1 J 10 w 180 20 m h 20 20 m 40 20 l S"), 30.0))
    _refused("leaves_bbox", lambda: _move(data(b"10 10 m 150 100 l 300 190 l S"), 10.0))
    # a rectangle's own corners reach half a width, not the miter limit: it may go right up to the box
    assert _move(data(b"4 w 20 20 30 30 re S"), 148.0)
    _refused("leaves_bbox", lambda: _move(data(b"4 w 20 20 30 30 re S"), 148.5))


CIRCLE = (b"112 100 m 112 106.627 106.627 112 100 112 c 93.373 112 88 106.627 88 100 c "
          b"88 93.373 93.373 88 100 88 c 106.627 88 112 93.373 112 100 c h S")


def test_a_join_or_a_dash_on_a_curve_counts_where_an_engine_puts_it():
    def data(content):
        return _doc(b"/A Do", b"/XObject<</A 5 0 R>>", _form(content))

    # engines join the pieces of the flattened curve, whose directions are not those of its end tangents
    sharp = b"4 w 86 130 m 72 87 121 110 48 85 c 141 79 l 99 108 l 102 103 101 120 159 142 c h S"
    _refused("leaves_bbox", lambda: _move(data(sharp), 38.5))
    assert _move(data(b"1 j " + sharp), 38.5)
    ring = b"8 w 2 J [1 9] 0 d " + CIRCLE
    _refused("leaves_bbox", lambda: _move(data(ring), -83.95))
    assert _move(data(ring), -82.3)
    # a smooth circle keeps its miter joins and still goes to within half its half width of the box
    assert _move(data(b"8 w " + CIRCLE), -82.3)
    assert _move(data(b"8 w 1 j " + CIRCLE), -83.95)


def test_a_leg_too_short_to_draw_does_not_hide_the_corner_it_sits_in():
    """MuPDF drops the last tiny line, so the two long ones meet in one sharp corner."""
    corner = b"10 w 20 90 m 80 96.6 l 80.0001 96.6002 l 20 103.2 l S"
    _refused("leaves_bbox", lambda: _move(_doc(b"/A Do", b"/XObject<</A 5 0 R>>", _form(corner)), 110.0))


def _random_path(rng: random.Random) -> tuple[bytes, Pen]:
    def spot() -> tuple[float, float]:
        return rng.uniform(100, 200), rng.uniform(100, 200)

    at = spot()
    parts = ["%.4f %.4f m" % at]
    for _ in range(rng.randint(1, 5)):
        kind = rng.random()
        if kind < 0.2:  # shorter than an engine draws, or nearly
            at = (at[0] + rng.uniform(-1, 1) * 10 ** rng.uniform(-4, -2.5), at[1] + rng.uniform(-1, 1) * 10 ** rng.uniform(-4, -2.5))
            parts.append("%.5f %.5f l" % at)
        elif kind < 0.6:
            first, second, at = spot(), spot(), spot()
            parts.append("%.4f %.4f %.4f %.4f %.4f %.4f c" % (*first, *second, *at))
        else:
            at = spot()
            parts.append("%.4f %.4f l" % at)
    if rng.random() < 0.4:
        parts.append("h")
    pen = Pen(rng.choice([1, 4, 8, 14]), rng.choice([0, 1, 2]), rng.choice([0, 0, 0, 1, 2]), rng.choice([10, 10, 3, 1.5]), rng.random() < 0.25)
    return " ".join([*parts, "S"]).encode(), pen


def test_no_engine_paints_outside_the_extent_of_a_random_path(tmp_path):
    rng = random.Random(20261225)
    cases = [_random_path(rng) for _ in range(300)]
    doc = fitz.open()
    for path, pen in cases:
        page = doc.new_page(width=300, height=300)
        xref = doc.get_new_xref()
        doc.update_object(xref, "<<>>")
        dash = b"[1 9] 0 d " if pen.dashed else b""
        doc.update_stream(xref, b"%g w %d J %d j %g M %b%b" % (pen.width, pen.cap, pen.join, pen.miter, dash, path))
        page.set_contents(xref)
    data = doc.tobytes()
    renders = {"mupdf": oracle.render_mupdf(data, dpi=72)}
    if oracle.pdftoppm() is not None:
        renders["poppler"] = oracle.render_poppler(data, tmp_path, dpi=72)
    for engine, pages in renders.items():
        seen = 0
        for (path, pen), image in zip(cases, pages, strict=True):
            points, reach = ink.extent(path, "S", pen)
            low, high = (points - reach[:, None]).min(axis=0), (points + reach[:, None]).max(axis=0)
            rows, columns = np.nonzero((image < 128).any(axis=2))
            if not rows.size:
                continue
            seen += 1
            # one pixel is one point; a pixel more than half dark holds ink
            assert columns.min() + 1 >= low[0] and columns.max() <= high[0], (engine, path, pen)
            assert 300 - rows.max() >= low[1] and 299 - rows.min() <= high[1], (engine, path, pen)
        assert seen > 200, engine


@pytest.mark.parametrize("path, paint, pen, box", [
    (b"0 0 10 10 re S", "S", Pen(2, 0, 0, 10, False), (-1, -1, 11, 11)),
    (b"0 0 10 10 re f", "f", None, (0, 0, 10, 10)),
    (b"0 0 m 10 0 l 10 0 l S", "S", Pen(2, 2, 0, 10, False), (-1, -1, 11, 1)),
    (b"0 0 m 10 10 l S", "S", Pen(2 ** 1.5, 2, 0, 10, False), (-2, -2, 12, 12)),  # a square cap at 45 degrees
    (b"0 0 m 0 0 l S", "S", Pen(4, 2, 0, 10, False), (-2, -2, 2, 2)),
    (b"5 5 m 0 0 m 10 0 l S", "S", Pen(2, 0, 0, 10, False), (-1, -1, 11, 1)),  # a lone moveto paints nothing
    (b"0 0 m 10 0 l 0 6 l s", "s", Pen(2, 0, 0, 1.0, False), (-1, -1, 11, 7)),  # every join is beveled
    (b"0 0 m 0 5 5 10 10 10 c S", "S", Pen(2, 0, 1, 10, False), (-1, -1, 11, 11)),
    # with miter joins the pieces of a curve that turns by 90 degrees may meet in a tip: 1 / cos(45)
    (b"0 0 m 0 5 5 10 10 10 c S", "S", Pen(2, 0, 0, 10, False), (-(2 ** 0.5), -(2 ** 0.5), 10 + 2 ** 0.5, 10 + 2 ** 0.5)),
])
def test_the_ink_reaches_as_far_as_joins_and_caps_do(path, paint, pen, box):
    points, reach = ink.extent(path, paint, pen)
    found = (*(points - reach[:, None]).min(axis=0), *(points + reach[:, None]).max(axis=0))
    assert found == pytest.approx(box, abs=1e-9)


def test_bytes_that_are_not_one_path_have_no_extent():
    for data in (b"0 0 m 1 1 l", b"0 0 m 1 1 l S 2 w", b"0 0 m 2 w 1 1 l S", b"1 1 l S", b"0 m S"):
        with pytest.raises(ValueError):
            ink.extent(data, "S", Pen(1, 0, 0, 10, False))


# ------------------------------------------------------------------------------------------------- text


PRIVATE = (  # 32 = A, 33 = B, 34 = E, all 667 wide
    b"<</Type/Font/Subtype/Type1/BaseFont/Helvetica/FirstChar 32/LastChar 34/Widths[667 667 667]"
    b"/Encoding<</Type/Encoding/Differences[32/A/B/E]>>>>"
)


def test_word_spacing_follows_the_code_not_the_letter():
    form = _form(b'BT /F1 20 Tf 5 Tw 10 100 Td (! ) Tj 0 -50 Td (!") Tj (!!) Tj ET', b"/Resources<</Font<</F1 6 0 R>>>>")
    doc, occurrence = _open(_doc(b"/A Do", b"/XObject<</A 5 0 R>>", form, PRIVATE))
    text = glyph_text.read_form_text(doc, occurrence)
    _refused("advance_changed", lambda: glyph_text.plan_exchange(text, "BE", "BA", (10.0, 250.0)))


def test_a_nested_leaf_without_resources_has_no_text_edit():
    outer = _form(b"/L Do", b"/Resources<</XObject<</L 6 0 R>>/Font<</F1 7 0 R>>>>")
    leaf = _form(b"BT /F1 40 Tf 20 100 Td (AB) Tj (XY) Tj ET", b"")
    data = _doc(b"/O Do", b"/XObject<</O 5 0 R>>/Font<</F1 8 0 R>>", outer, leaf, HELVETICA, COURIER)
    doc, occurrence = _open(data, 1)
    assert occurrence.depth == 2
    _refused("leaf_without_resources", lambda: edits.plan_text(doc, occurrence, "AB", "ii", (20.0, 200.0)))
    _refused("leaf_without_resources", lambda: glyph_text.read_form_text(doc, occurrence))


def test_the_double_quote_operator_sets_the_spacing_a_form_inherits():
    content = b'BT /F1 10 Tf 0 280 Td 0 6 (A) " ET /A Do'
    form = _form(b"BT /F1 40 Tf 20 100 Td (tt) Tj (XY) Tj ET", b"/Resources<</Font<</F1 6 0 R>>>>")
    doc, occurrence = _open(_doc(content, b"/XObject<</A 5 0 R>>/Font<</F1 6 0 R>>", form, HELVETICA))
    assert {op.key: op.raw for op in occurrence.links[0].call.state}["Tc"] == b"6 Tc"
    _refused("text", lambda: edits.plan_text(doc, occurrence, "tt", "a", (20.0, 200.0)))


@pytest.mark.parametrize("opening, properties, code", [
    (b"/Span <</ActualText(ABCD)>> BDC", b"", "marked_content"),
    (b"/P <</MCID 0>> BDC", b"", "marked_content"),
    (b"/Span /P0 BDC", b"/Properties<</P0<</ActualText(ABCD)>>>>", "marked_content"),
    (b"/Span /P0 BDC", b"", "marked_content"),
    (b"/Artifact BMC", b"", None),
    (b"/PlacedPDF /P0 BDC", b"/Properties<</P0<</Metadata 6 0 R>>>>", None),
])
def test_marked_content_around_the_do_is_seen(opening, properties, code):
    form = _form(b"BT /F1 40 Tf 20 100 Td (ABCD) Tj ET", b"/Resources<</Font<</F1 6 0 R>>>>")
    data = _doc(opening + b" /A Do EMC", b"/XObject<</A 5 0 R>>" + properties, form, HELVETICA)
    doc, occurrence = _open(data)

    def plan():
        return edits.plan_text(doc, occurrence, "ABCD", "BACD", (20.0, 200.0))

    if code is None:
        assert b"(BACD)" in plan().new_form
    else:
        _refused(code, plan)
        _refused(code, lambda: glyph_text.read_form_text(doc, occurrence))


def test_a_shadow_painted_by_another_occurrence_refuses_the_shipped_engine_too():
    form = _form(b"BT /F1 40 Tf 20 100 Td (ABCD) Tj ET", b"/Resources<</Font<</F1 6 0 R>>>>")
    data = _doc(b"/A Do 1 0 0 1 0.5 0 cm /A Do", b"/XObject<</A 5 0 R>>", form, HELVETICA)
    doc, occurrence = _open(data)
    _refused("painted_twice", lambda: edits.plan_text(doc, occurrence, "ABCD", "BACD", (20.0, 200.0)))


def test_the_probe_does_not_call_a_wrong_text_edit_proved():
    old = b"BT /F1 20 Tf 20 100 Td (ABCD) Tj ET"
    form = _form(old, b"/Resources<</Font<</F1 6 0 R>>>>")
    page = b"/A Do BT /F1 20 Tf 20 200 Td (XY) Tj ET"

    def characters(leaf: bytes, content: bytes = page) -> list:
        data = _doc(content, b"/XObject<</A 5 0 R>>/Font<</F1 6 0 R>>", form.replace(old, leaf), HELVETICA)
        return edits.page_characters(fitz.open("pdf", data)[0])

    def verdict(after: list) -> str:
        return probe.text_changed_only_here(characters(old), after, "BACD", (20.0, 200.0), [(20.0, 184.0, 80.0, 206.0)])

    right = old.replace(b"ABCD", b"BACD")
    assert probe.only_strings_differ(old, right) and verdict(characters(right)) == ""
    for wrong in (right.replace(b"BT", b"1 0 0 rg BT"), right.replace(b"20 100", b"21.5 100"), right.replace(b"BT", b"1 Tr BT")):
        assert not probe.only_strings_differ(old, wrong)
    assert verdict(characters(old)) == "extraction"
    assert verdict(characters(right.replace(b"20 100", b"21.5 100"))) == "extraction"
    assert verdict(characters(right, page.replace(b"XY", b"YX"))) == "other_text"


def test_the_probe_compares_the_moved_ink_with_the_ink_that_went_away():
    def render(x: int, width: int = 30) -> np.ndarray:
        out = np.full((60, 200, 3), 255, dtype=np.int16)
        out[20:40, x : x + width] = 0
        return out

    blank = render(0, 0)
    assert not probe.moved_ink_differs(render(20), blank, render(60), (40.0, 0.0))
    assert probe.moved_ink_differs(render(20), blank, render(60, 12), (40.0, 0.0))  # a part was cut
    assert probe.moved_ink_differs(render(20), blank, blank, (40.0, 0.0))


# ------------------------------------------------------------------------------------------------- style


def _keys(content: bytes, table=None) -> list[int]:
    index = scan_page([content], FRAME, extgstate=table or {})
    return style.style_keys(index, [content]).tolist()


def test_a_pen_squeezed_by_the_matrix_equals_only_the_same_pen():
    def two(first: bytes, second: bytes) -> bool:
        a, b = _keys(b"q %b 0 0 m 10 9 l S Q q %b 0 0 m 10 9 l S Q" % (first, second))
        return a == b

    flat = b"4 0 0 1 0 0 cm"
    assert not two(flat, b"4 0 0 4 0 0 cm")
    assert not two(flat, b"1 0 0 4 0 0 cm")
    assert two(flat, b"2 0 0 1 0 0 cm 2 0 0 1 9 9 cm")
    assert two(b"0 2 -2 0 0 0 cm", b"2 0 0 2 0 0 cm")  # a turned page shows the same pen
    assert two(b"1 0 0 -1 0 0 cm", b"")


def test_the_leading_a_td_operator_leaves_is_inherited():
    facts = topology.read_content([(1, b"BT 3 -14 TD ET /A Do BT 3 14.5 TD ET /A Do")])
    assert [[op.raw for op in call.state] for call in facts.calls] == [[b"14 TL"], [b"-14.5 TL"]]


def test_a_copy_drawn_exactly_over_the_target_is_a_second_painting():
    form = _form(b"BT /F1 40 Tf 20 100 Td (ABCD) Tj ET", b"/Resources<</Font<</F1 6 0 R>>>>")
    for page in (b"/A Do /A Do", b"/A Do BT /F1 40 Tf 21 101 Td (ABCD) Tj ET"):
        doc, occurrence = _open(_doc(page, b"/XObject<</A 5 0 R>>/Font<</F1 6 0 R>>", form, HELVETICA))
        _refused("painted_twice", lambda: edits.plan_text(doc, occurrence, "ABCD", "BACD", (20.0, 200.0)))  # noqa: B023


def test_narrow_twin_letters_are_not_taken_for_a_shadow():
    form = _form(b"BT /F1 40 Tf 20 100 Td (illAB) Tj ET", b"/Resources<</Font<</F1 6 0 R>>>>")
    doc, occurrence = _open(_doc(b"/A Do", b"/XObject<</A 5 0 R>>", form, HELVETICA))
    assert b"(illBA)" in edits.plan_text(doc, occurrence, "illAB", "illBA", (20.0, 200.0)).new_form


def test_an_unread_gs_is_not_covered_by_a_read_one():
    data = _doc(b"", b"/ExtGState<</G<</BM/Multiply>>/H<</ca 1/CA 1>>>>")
    doc = fitz.open("pdf", data)
    table = resolve_extgstate(doc, doc[0].xref)
    assert b"/H" in table
    a, b = _keys(b"q /G gs /H gs 0 0 9 9 re f Q q /H gs 0 0 9 9 re f Q", table)
    assert a != b


def test_state_a_form_inherits_by_name_is_not_taken_for_the_default():
    form = _form(b"10 10 m 90 10 l S 1 w 0 G 10 20 m 90 20 l S 10 30 m 90 30 l S")
    data = _doc(b"/CS0 CS 1 0 0 SCN /G gs /A Do", b"/XObject<</A 5 0 R>>/ExtGState<</G<</LW 8>>>>/ColorSpace<</CS0/DeviceRGB>>", form)
    doc, occurrence = _open(data)
    source = edits.index_form(doc, occurrence)
    a, b, c = style.form_style_keys(source).tolist()
    assert a != b == c
    assert np.isnan(style.form_line_widths(source)[0]) and style.form_line_widths(source)[1] == pytest.approx(1.0)
