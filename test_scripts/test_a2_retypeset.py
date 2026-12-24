"""Tier 2R core commit: the edited paragraph is re-set in its own fonts."""
from __future__ import annotations

import re
import sys
from pathlib import Path

import fitz
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import a2_paragraph_fixtures as fx  # noqa: E402
from a2_retypeset_harness import bind, edit, line_texts  # noqa: E402

from model.text_commit.fonts import DocumentFontRegistry  # noqa: E402
from model.text_commit.paragraph_source import BindRefusal  # noqa: E402
from model.text_commit.retypeset import map_edit, plan_retypeset  # noqa: E402

SHAPES = sorted(fx.SHAPES)
LINES = ["1." + fx.ITEM_1[0], fx.ITEM_1[1], fx.ITEM_1[2]]


def _fonts(edited) -> set[tuple[str, float]]:
    return {(s.state.font, round(abs(s.state.size * s.tm[3] * s.ctm[3]), 3))
            for s in edited.after.shows}


@pytest.mark.parametrize("justify", [True, False])
@pytest.mark.parametrize("shape", SHAPES)
def test_an_insertion_pushes_text_down_the_paragraph(shape: str, justify: bool) -> None:
    with fx.build(fx.list_page(justify=justify), shape) as doc:
        done = edit(doc, "1.", "設計送審", "設計檢查送審")
    first, second, third = line_texts(done.plan)
    assert first == LINES[0].replace("設計送審", "設計檢查送審")[:-2]
    assert second.startswith("於會")
    assert first + second + third == "".join(LINES).replace("設計送審", "設計檢查送審")
    assert done.plan.lines_after == 3
    assert _fonts(done) == {("F1", 14.04), ("F2", 14.04)}  # no font jumped


@pytest.mark.parametrize("shape", SHAPES)
def test_a_deletion_pulls_text_up(shape: str) -> None:
    with fx.build(fx.list_page(), shape) as doc:
        done = edit(doc, "1.", "範本", "")
    lines = line_texts(done.plan)
    assert "".join(lines) == "".join(LINES).replace("範本", "")
    assert lines[0].endswith("會議後")


@pytest.mark.parametrize("shape", SHAPES)
def test_a_justified_line_ends_at_the_measure_again(shape: str) -> None:
    with fx.build(fx.list_page(), shape) as doc:
        done = edit(doc, "1.", "設計送審", "設計檢查送審")
    for number in (0, 1):
        last = [g for g in done.plan.glyphs if g.line == number][-1]
        assert last.x + last.advance == pytest.approx(fx.RIGHT, abs=0.3)


@pytest.mark.parametrize("shape", SHAPES)
def test_a_replacement_of_equal_length_moves_nothing(shape: str) -> None:
    with fx.build(fx.list_page(), shape) as doc:
        done = edit(doc, "1.", "業主", "廠商")
    kept = [g for g in done.plan.glyphs if g.source is not None]
    for glyph in kept:
        atom = done.source.atoms[glyph.source]
        assert (glyph.x, glyph.y) == pytest.approx(atom.glyph.origin, abs=1e-3)


@pytest.mark.parametrize("shape", SHAPES)
def test_a_one_line_paragraph_grows_a_second_line(shape: str) -> None:
    with fx.build(fx.list_page(), shape) as doc:
        done = edit(doc, "2.", "單元完成", "單元完成圖面檢查單元完成施工圖面檢查單元完成")
    assert done.plan.lines_after == 2
    second = [g for g in done.plan.glyphs if g.line == 1]
    assert second[0].x == pytest.approx(fx.BODY)  # under the text, not the label


@pytest.mark.parametrize("shape", SHAPES)
def test_growth_into_the_next_paragraph_is_refused_untouched(shape: str) -> None:
    with fx.build(fx.list_page(), shape) as doc:
        data = doc.tobytes(no_new_id=True)
        with pytest.raises(BindRefusal) as caught:
            edit(doc, "1.", "設計送審", "設計" + "檢查" * 20 + "送審")
        assert caught.value.reason == "reflow_does_not_fit"
        assert doc.tobytes(no_new_id=True) == data


def test_latin_text_keeps_the_latin_font_of_the_paragraph() -> None:
    with fx.build(fx.list_page()) as doc:
        done = edit(doc, "1.", "A標", "ABC標")
    typed = [g for g in done.plan.glyphs if g.source is None]
    assert [(g.text, g.font) for g in typed] == [("B", "F1"), ("C", "F1")]


def test_a_glyph_no_page_font_has_is_refused_by_name() -> None:
    with fx.build(fx.list_page()) as doc:
        analysis, source = bind(doc, "1.")
        with pytest.raises(BindRefusal) as caught:
            plan_retypeset(
                doc, doc[0], DocumentFontRegistry(doc), analysis, source,
                source.target.text.replace("範本", "樣本"),
            )
    assert caught.value.reason == "glyph_unavailable"


def test_the_caret_decides_between_equal_places() -> None:
    assert map_edit("aab", "aaab", caret=1) == [None, 0, 1, 2]
    assert map_edit("aab", "aaab", caret=2) == [0, None, 1, 2]
    assert map_edit("abcd", "abXd") == [0, 1, None, 3]


GROW = "設計" + "檢查" * 20 + "送審"


def _refusal(doc, starts: str, old: str, new: str) -> str:
    data = doc.tobytes(no_new_id=True)
    with pytest.raises(BindRefusal) as caught:
        edit(doc, starts, old, new)
    assert doc.tobytes(no_new_id=True) == data
    return caught.value.reason


def _lonely(after: bytes = b"", before: bytes = b""):
    """Item 1 alone on the page: nothing below it but what the test draws."""
    return fx.with_ops(fx.build(fx.plain_page([(fx.ITEM_1, 200.0)])), before, after)


def _y(page_y: float) -> float:
    return fx.HEIGHT - page_y


def test_free_space_below_lets_the_paragraph_grow() -> None:
    with _lonely() as doc:
        done = edit(doc, "請A標", "設計送審", GROW)
    assert done.plan.lines_after == 4


@pytest.mark.parametrize("paint", ["S", "f"])
def test_growth_out_of_a_cell_drawn_as_one_rectangle_is_refused(paint: str) -> None:
    # The cell holds the three lines and ends 8 points below the last one.
    cell = f"0.9 g {fx.BODY - 6} {_y(250)} {fx.RIGHT - fx.BODY + 30} 70 re {paint}".encode()
    with _lonely(before=cell) as doc:
        assert _refusal(doc, "請A標", "設計送審", GROW) == "reflow_does_not_fit"
    with _lonely(before=cell) as doc:  # an edit that stays inside is fine
        assert edit(doc, "請A標", "設計送審", "設計檢查送審").plan.lines_after == 3


@pytest.mark.parametrize("gap", [15.0, 16.5, 18.0])
def test_growth_over_a_tightly_set_next_paragraph_is_refused(gap: float) -> None:
    spec = fx.plain_page([(fx.ITEM_1, 200.0)])
    spec.runs.extend(fx.line_runs("七、說明", fx.BODY - 40, _y(242.0 + gap)))
    with fx.build(spec) as doc:
        assert _refusal(doc, "請A標", "設計送審", GROW) == "reflow_does_not_fit"


def test_a_rule_below_stops_growth() -> None:
    rule = f"{fx.BODY} {_y(255)} m {fx.RIGHT} {_y(255)} l S".encode()
    with _lonely(after=rule) as doc:
        assert _refusal(doc, "請A標", "設計送審", GROW) == "reflow_does_not_fit"


def _grid(rule_y: float, one_path: bool) -> bytes:
    """A table: outer frame, one rule across at ``rule_y``, one row below it."""
    left, right = fx.BODY - 30, fx.RIGHT + 20
    lines = [
        (left, 170, right, 170), (left, 400, right, 400), (left, 170, left, 400),
        (right, 170, right, 400), (left, rule_y, right, rule_y),
    ]
    paths = [f"{a} {_y(b)} m {c} {_y(d)} l" for a, b, c, d in lines]
    return (" ".join(paths) + " S" if one_path else " ".join(q + " S" for q in paths)).encode()


@pytest.mark.parametrize("one_path", [True, False])
@pytest.mark.parametrize("rule_y", [246.5, 248.0, 250.0, 255.0])
def test_a_table_rule_is_never_crossed_or_jumped(one_path: bool, rule_y: float) -> None:
    # 246.5 and 248 lie in the gap between two lines of text, touching neither.
    with _lonely(before=_grid(rule_y, one_path)) as doc:
        assert _refusal(doc, "請A標", "設計送審", GROW) == "reflow_does_not_fit"
    with _lonely(before=_grid(rule_y, one_path)) as doc:
        assert edit(doc, "請A標", "設計送審", "設計檢查送審").plan.lines_after == 3


@pytest.mark.parametrize("one_path", [True, False])
def test_looser_lines_do_not_leave_the_cell(one_path: bool) -> None:
    from a2_retypeset_harness import targets

    from model.text_commit.page_pass import build_page_pass
    from model.text_commit.paragraph_source import bind_paragraph
    from model.text_commit.retypeset import plan_line_pitch

    with _lonely(before=_grid(250.0, one_path)) as doc:
        analysis = build_page_pass(doc, doc[0], DocumentFontRegistry(doc))
        (target,) = [t for t in targets(doc) if t.text.startswith("請A標")]
        source = bind_paragraph(doc, doc[0], analysis, target)
        plan_line_pitch(doc, doc[0], analysis, [source], 22.5)
        for pitch in (26.0, 31.0, 40.0):
            with pytest.raises(BindRefusal) as caught:
                plan_line_pitch(doc, doc[0], analysis, [source], pitch)
            assert caught.value.reason == "reflow_does_not_fit"


def test_a_grid_drawn_as_one_path_with_a_column_beside_the_text() -> None:
    # The measure ends at the column's rule, not at the frame around it all.
    column = f"{fx.RIGHT + 6} {_y(170)} m {fx.RIGHT + 6} {_y(400)} l S".encode()
    with _lonely(before=_grid(300.0, True)[:-1] + column) as doc:
        done = edit(doc, "請A標", "設計送審", "設計檢查送審")
        right = max(g.x for g in done.plan.glyphs)
    assert right < fx.RIGHT + 6


def test_an_underline_inside_the_text_is_refused() -> None:
    rule = f"{fx.BODY + 60} {_y(202)} m {fx.BODY + 120} {_y(202)} l S".encode()
    with _lonely(after=rule) as doc:
        assert _refusal(doc, "請A標", "設計送審", "設計檢查送審") == "object_in_text"


def test_text_painted_twice_is_refused() -> None:
    spec = fx.plain_page([(fx.ITEM_1, 200.0)])
    spec.runs.extend(fx.line_runs(fx.ITEM_1[0][:8], fx.BODY + 0.6, _y(200.6)))
    with fx.build(spec) as doc:
        registry = DocumentFontRegistry(doc)
        from a2_retypeset_harness import targets

        from model.text_commit.page_pass import build_page_pass
        from model.text_commit.paragraph_source import bind_paragraph

        analysis = build_page_pass(doc, doc[0], registry)
        reasons = []
        for target in targets(doc):
            try:
                source = bind_paragraph(doc, doc[0], analysis, target)
                plan_retypeset(doc, doc[0], registry, analysis, source, target.text + "檢")
            except BindRefusal as exc:
                reasons.append(exc.reason)
            else:
                reasons.append(None)
        assert reasons and None not in reasons


# --- lines the author ended (a ragged line that had room for more)

LONG = "施工圖面檢查單元完成第三項決議事項並於會議後提交修正版本。"
ENDED = ("設計審查。", "業主確認進度。", LONG)


@pytest.mark.parametrize("shape", ["word", "latex"])
@pytest.mark.parametrize(
    ("old", "new", "expected"),
    [
        # The end of one line and the start of the next are one place in the
        # text; typed text goes with the glyph on its left.
        ("業主", "廠商業主", ["設計審查。廠商", "業主確認進度。", LONG]),
        ("業主", "", ["設計審查。", "確認進度。", LONG]),
        ("進度。", "進度檢查。", ["設計審查。", "業主確認進度檢查。", LONG]),
        ("進度。", "進", ["設計審查。", "業主確認進", LONG]),
        ("審查。", "審查核對。", ["設計審查核對。", "業主確認進度。", LONG]),
        ("設計", "檢查設計", ["檢查設計審查。", "業主確認進度。", LONG]),
        ("提交修正", "提交", ["設計審查。", "業主確認進度。", LONG.replace("提交修正", "提交")]),
    ],
)
def test_lines_the_author_ended_stay_apart(
    shape: str, old: str, new: str, expected: list[str]
) -> None:
    done = _edit_ended(shape, old, new)
    assert line_texts(done.plan) == expected
    ys = {round(b, 3) for b in done.plan.baselines}
    assert ys == {round(b, 3) for b in done.source.layout.baselines}


def _edit_ended(shape: str, old: str, new: str):
    spec = fx.plain_page([(ENDED, 200.0)])
    with fx.build(spec, shape, cjk_chars=fx.CJK + fx.CJK_MARKS) as doc:
        return edit(doc, "設計審查", old, new)


def test_growth_of_an_inner_part_moves_the_later_lines_down() -> None:
    done = _edit_ended("word", "業主", "業主" * 18)
    assert line_texts(done.plan)[0] == "設計審查。"
    assert line_texts(done.plan)[-1] == LONG
    assert done.plan.lines_after == 4
    before, after = done.source.layout.baselines, done.plan.baselines
    assert after[-1] == pytest.approx(before[-1] - done.source.layout.pitch)


def test_emptying_a_line_the_author_ended_is_refused() -> None:
    spec = fx.plain_page([(ENDED, 200.0)])
    with fx.build(spec, "word") as doc:
        assert _refusal(doc, "設計審查", "業主確認進度。", "") == "hard_break_edit"


# --------------------------------------- a code the page itself proves (dec. 34)


def _own_encoding(doc: fitz.Document, unicode_of_b: str | None = None) -> fitz.Document:
    """F1 with an encoding of its own, which says nothing about typed text."""
    font = next(f[0] for f in doc.get_page_fonts(0) if f[4] == "F1")
    doc.xref_set_key(
        font, "Encoding", "<</Type/Encoding/BaseEncoding/WinAnsiEncoding/Differences[126/A]>>"
    )
    if unicode_of_b is not None:
        cmap = doc.get_new_xref()
        doc.update_object(cmap, "<<>>")
        pairs = [(c, ord(unicode_of_b) if c == 66 else c) for c in range(32, 127)]
        body = "\n".join(f"<{a:02X}> <{b:04X}>" for a, b in pairs)
        doc.update_stream(cmap, (
            "/CIDInit /ProcSet findresource begin 12 dict begin begincmap\n"
            "/CMapType 2 def 1 begincodespacerange <00> <FF> endcodespacerange\n"
            f"{len(pairs)} beginbfchar\n{body}\nendbfchar endcmap end end"
        ).encode())
        doc.xref_set_key(font, "ToUnicode", f"{cmap} 0 R")
    return fitz.open("pdf", doc.tobytes(garbage=0))


def test_a_letter_the_page_shows_can_be_typed_again() -> None:
    with _own_encoding(fx.build(fx.list_page())) as doc:
        done = edit(doc, "1.", "請A標", "請AA標")
        (typed,) = [g for g in done.plan.glyphs if g.source is None]
        assert (typed.text, typed.font, typed.code) == ("A", "F1", b"A")
        assert typed.advance == pytest.approx(fx.advance("A") * 14.04 / fx.UPM)


def test_a_letter_it_does_not_show_cannot() -> None:
    with _own_encoding(fx.build(fx.list_page())) as doc:
        assert _refusal(doc, "1.", "請A標", "請AB標") == "glyph_unavailable"


def test_a_letter_shown_by_two_forms_cannot() -> None:
    spec = fx.list_page()
    spec.runs.extend(fx.line_runs("B", fx.BODY, _y(700)))
    with _own_encoding(fx.build(spec), unicode_of_b="A") as doc:
        assert _refusal(doc, "1.", "請A標", "請AA標") == "glyph_unavailable"


# ------------------------------- words an author gave for a list label (dec. 35)


def _said(doc: fitz.Document, show: bytes, words: bytes = b"0031002E") -> fitz.Document:
    (xref,) = doc[0].get_contents()
    body = doc.xref_stream(xref)
    assert body.count(show) == 1
    doc.update_stream(
        xref, body.replace(show, b"/Span<</ActualText<FEFF" + words + b">>>BDC " + show + b" EMC")
    )
    return fitz.open("pdf", doc.tobytes(garbage=0))


def _show_of(doc: fitz.Document, mcid: int) -> bytes:
    """The first show inside marked content ``mcid``."""
    (xref,) = doc[0].get_contents()
    found = re.search(rb"/MCID %d\D.*?Tm (\[.*?\]TJ)" % mcid, doc.xref_stream(xref), re.S)
    assert found is not None
    return found.group(1)


def test_words_given_for_the_label_only_do_not_stop_an_edit() -> None:
    doc = fx.build(fx.list_page())
    label = _show_of(doc, 2)
    assert b"1." in label
    with _said(doc, label) as doc:
        done = edit(doc, "1.", "設計送審", "設計檢查送審")
        (xref,) = doc[0].get_contents()
        assert b"/ActualText<FEFF0031002E>>>BDC " + label in doc.xref_stream(xref)
    assert done.plan.lines_after == 3


def test_words_that_hide_the_label_do() -> None:
    doc = fx.build(fx.list_page())
    with _said(doc, _show_of(doc, 2), b"0031") as doc:  # "1": not a list label any more
        assert _refusal(doc, "1", "A標", "AA標") == "replacement_text"


def test_words_given_for_the_text_do() -> None:
    doc = fx.build(fx.list_page())
    with _said(doc, _show_of(doc, 3)) as doc:
        with pytest.raises(BindRefusal) as caught:
            edit(doc, "1.", "設計送審", "設計檢查送審")
        assert caught.value.reason in {"replacement_text", "source_text_mismatch"}


@pytest.mark.parametrize("mcid, fine", [(2, True), (3, False)])
def test_the_same_words_on_the_structure_element(mcid: int, fine: bool) -> None:
    doc = fx.build(fx.list_page())
    element = next(
        x for x in range(1, doc.xref_length())
        if doc.xref_get_key(x, "S")[1] == "/P" and doc.xref_get_key(x, "K")[1] == f"[{mcid}]"
    )
    doc.xref_set_key(element, "Alt", "(one)")
    with doc:
        if fine:
            edit(doc, "1.", "設計送審", "設計檢查送審")
        else:
            assert _refusal(doc, "1.", "設計送審", "設計檢查送審") == "replacement_text"
