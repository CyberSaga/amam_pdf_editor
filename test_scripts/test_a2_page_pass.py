"""Tier 2R page pass: every glyph bound to its bytes, in five stream shapes."""
from __future__ import annotations

import sys
from pathlib import Path

import fitz
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import a2_paragraph_fixtures as fx  # noqa: E402

from model.text_commit.fonts import DocumentFontRegistry  # noqa: E402
from model.text_commit.page_pass import build_page_pass  # noqa: E402


def analyse(doc: fitz.Document):
    return build_page_pass(doc, doc[0], DocumentFontRegistry(doc))


@pytest.mark.parametrize("shape", sorted(fx.SHAPES))
def test_every_glyph_joins_its_trace_glyph(shape: str) -> None:
    spec = fx.list_page()
    with fx.build(spec, shape) as doc:
        found = analyse(doc)
    assert found.refusal is None and not found.unbound and not found.foreign_trace
    expected = []
    for run in spec.runs:
        x, kerns = run.x, dict(run.kerns)
        for at, char in enumerate(run.text):
            expected.append((char, fx.GID[char], x, run.y))
            x += (fx.advance(char) - kerns.get(at, 0.0)) / 1000.0 * run.size
    assert len(found.glyphs) == len(expected)
    for glyph, (char, gid, x, y) in zip(found.glyphs, expected):
        assert (glyph.text, glyph.gid) == (char, gid)
        assert glyph.origin == pytest.approx((x, y), abs=0.02)
        assert len(glyph.trace) == 1


def test_word_keeps_the_state_set_inside_the_text_object() -> None:
    run = fx.Run("請標", 100, 700, font="F2b", color="1 0 0 rg", tc=0.25)
    with fx.build(fx.PageSpec([run]), "word") as doc:
        found = analyse(doc)
    (show,) = found.shows
    assert (show.state.tr, show.state.width.strip()) == (2, b"0.40114 w")
    assert show.state.fill.strip() == b"1 0 0 rg"
    assert show.state.tc == 0.25
    # Filled and stroked: MuPDF traces the glyph twice.
    assert [len(g.trace) for g in found.glyphs] == [2, 2]


def test_a_mark_ends_a_chunk() -> None:
    under = (
        "BT /F1 12 Tf 100 700 Td /P <</MCID 0>> BDC (ab) Tj EMC "
        "/P <</MCID 1>> BDC (cd) Tj EMC ET "
    )
    with fx.build(fx.PageSpec([], under=under), "acrobat", cjk_chars="一") as doc:
        found = analyse(doc)
    assert len({show.body for show in found.shows}) == 1
    assert len({show.chunk for show in found.shows}) == 2


def test_the_cursor_is_followed_through_shows_without_a_positioning_operator() -> None:
    with fx.build(
        fx.PageSpec([], under="BT /F1 10 Tf 100 700 Td (ab) Tj [(c)-500(d)] TJ ET "), "acrobat"
    ) as doc:
        found = analyse(doc)
    assert [g.origin[0] for g in found.glyphs] == pytest.approx([100, 105, 110, 120])
    assert found.shows[0].next_needs_cursor
    assert not found.shows[1].next_needs_cursor


def test_text_in_a_form_is_foreign_not_ours() -> None:
    with fx.build(fx.PageSpec([fx.Run("ab", 100, 700)]), "acrobat") as doc:
        page = doc[0]
        source = fx.build(fx.PageSpec([fx.Run("cd", 100, 600)]), "acrobat")
        page.show_pdf_page(page.rect, source, 0)
        found = analyse(doc)
    assert [g.text for g in found.glyphs] == ["a", "b"]
    assert [found.trace[at].text for at in found.foreign_trace] == ["c", "d"]


def test_an_operand_may_stand_in_the_stream_before_its_operator() -> None:
    with fx.build(fx.PageSpec([], under=" "), "acrobat") as doc:
        page = doc[0]
        parts = [b"BT /F1 10 Tf 100 700 Td [(a)-500(b)", b"]", b"TJ (cd) Tj ET"]
        xrefs = [fx._stream(doc, "<<>>", part) for part in parts]
        doc.xref_set_key(page.xref, "Contents", "[" + " ".join(f"{x} 0 R" for x in xrefs) + "]")
        found = analyse(doc)
    assert found.refusal is None and not found.unbound
    assert [g.origin[0] for g in found.glyphs] == pytest.approx([100, 110, 115, 120])
    split, whole = found.shows
    assert split.op_start == -1  # no byte range to splice
    assert parts[2][whole.op_start : whole.op_end] == b"(cd) Tj"
    assert split.chunk != whole.chunk


def test_overprinted_twins_are_not_bound() -> None:
    twin = fx.Run("ab", 100, 700)
    with fx.build(fx.PageSpec([twin, twin]), "acrobat") as doc:
        found = analyse(doc)
    assert found.unbound
    assert not any(g.trace for g in found.glyphs)


def test_a_rotated_page_is_refused() -> None:
    with fx.build(fx.list_page(), "acrobat") as doc:
        doc[0].set_rotation(90)
        assert analyse(doc).refusal == "page_rotated"
