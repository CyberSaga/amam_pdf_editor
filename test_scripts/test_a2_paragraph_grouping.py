"""Paragraph grouping (design part A): positive shapes and negative controls."""
from __future__ import annotations

import sys
from dataclasses import replace
from pathlib import Path

import fitz
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import a2_paragraph_fixtures as fx  # noqa: E402

from model.page_content_text import content_text  # noqa: E402
from model.paragraph_evidence import page_evidence  # noqa: E402
from model.paragraph_grouping import (  # noqa: E402
    join_separator,
    list_marker,
    regroup,
    visual_lines,
)
from model.text_block import extract_page_entry  # noqa: E402
from model.text_block_parsing import EditableSpan  # noqa: E402

H = fx.HEIGHT


def paragraphs(doc: fitz.Document):
    page = doc[0]
    entry = extract_page_entry(0, page)
    raw = content_text(page, "rawdict", flags=0)["blocks"]
    return entry, regroup(list(entry.paragraphs), entry.spans, page_evidence(page, raw))


def texts(runs: list[fx.Run], shape: str = "acrobat", **spec) -> list[str]:
    with fx.build(fx.PageSpec(runs, **spec), shape) as doc:
        return [p.text for p in paragraphs(doc)[1]]


@pytest.mark.parametrize("tagged", [True, False])
@pytest.mark.parametrize("shape", sorted(fx.SHAPES))
def test_a_list_item_split_over_two_blocks_is_one_paragraph(shape: str, tagged: bool) -> None:
    with fx.build(fx.list_page(tagged=tagged), shape) as doc:
        entry, found = paragraphs(doc)
    # The fixture must show the defect, or this test proves nothing.
    assert [p.line_end - p.line_start + 1 for p in entry.paragraphs] == [1, 2, 4, 1]
    assert [p.text for p in found] == [
        "六、決議事項",
        "1. " + "".join(fx.ITEM_1),
        "2. " + "".join(fx.ITEM_2),
        "七、說明",
    ]


def test_every_run_stays_in_exactly_one_paragraph_and_ids_are_unique() -> None:
    with fx.build(fx.list_page()) as doc:
        entry, found = paragraphs(doc)
    assert sorted(r for p in found for r in p.run_ids) == sorted(
        r for p in entry.paragraphs for r in p.run_ids
    )
    ids = [p.paragraph_id for p in found]
    assert len(set(ids)) == len(ids)


def _column(lines: list[str], x: float = 100.0, top: float = 200.0, step: float = 21.0):
    return [
        run
        for at, text in enumerate(lines)
        for run in fx.line_runs(text, x, H - (top + at * step))
    ]


def test_a_short_line_before_a_marker_ends_the_item() -> None:
    found = texts(_column(["1.請標廠商依照文件範本點表設計", "2.核對", "3.現場設備位置"]))
    assert found == ["1.請標廠商依照文件範本點表設計", "2.核對", "3.現場設備位置"]


def test_a_number_that_is_only_a_line_start_does_not_split() -> None:
    # "3.5" wraps to a line start inside prose: no gap after it, line above full.
    full = "請標廠商依照文件範本點表設計送審資料核對"
    found = texts(_column([full, "3.5" + full[:18], full]))
    assert len(found) == 1


def test_a_sentence_end_keeps_two_blocks_apart() -> None:
    full = "請標廠商依照文件範本點表設計送審資料核。"
    found = texts(_column([full, full], step=22.0) + _column([full, full], top=244.0, step=22.0))
    assert "".join(found) == full * 4
    assert len(found) == 4


def test_a_rule_between_two_lines_keeps_them_apart() -> None:
    full = "請標廠商依照文件範本點表設計送審資料核對"
    # Three lines at 21 pt share a block; 21.3 pt opens the next one.
    runs = _column([full] * 3) + _column([full] * 2, top=263.3)
    y = H - 253.0
    rule = f"0.5 w 100 {y:.2f} m 400 {y:.2f} l S "
    assert texts(runs) == [full * 5]
    assert texts(runs, under=rule) == [full * 3, full * 2]


def _owned(owner_of_second: int) -> list[str]:
    full = "請標廠商依照文件範本點表設計送審資料核對"
    runs = [
        replace(run, mcid=at)
        for at in range(2)
        for run in _column([full], top=200.0 + 22.0 * at)
    ]
    with fx.build(fx.PageSpec(runs), owners={1: owner_of_second}) as doc:
        entry, found = paragraphs(doc)
        assert len(entry.paragraphs) == 2
        return [p.text for p in found]


def test_one_structure_element_joins_two_blocks() -> None:
    assert len(_owned(0)) == 1


def test_two_structure_elements_never_join() -> None:
    assert len(_owned(1)) == 2


def test_two_structure_elements_split_one_block() -> None:
    full = "請標廠商依照文件範本點表設計送審資料核對"
    runs = [replace(r, mcid=at) for at in range(2) for r in _column([full], top=200 + 21 * at)]
    with fx.build(fx.PageSpec(runs)) as doc:
        entry, found = paragraphs(doc)
    assert len(entry.paragraphs) == 1
    assert [p.text for p in found] == [full, full]


def test_table_cells_side_by_side_never_join() -> None:
    left = _column(["設計", "核對", "現場"], x=100, step=22.0)
    right = _column(["送審", "資料", "設備"], x=260, step=22.0)
    found = texts([run for pair in zip(left, right) for run in pair])
    assert all(len(text) <= 2 for text in found)
    assert len(found) == 6


def test_contents_entries_with_leaders_stay_apart() -> None:
    entries = [f"Part {name} of the text" + " ." * 40 + f" {n}" for n, name in enumerate("ABC", 1)]
    for step in (19.0, 26.0):  # one block, then one block per line
        found = texts(_column(entries, step=step))
        assert [t.split(" .")[0] for t in found] == [e.split(" .")[0] for e in entries]


def test_short_equal_lines_do_not_prove_a_column() -> None:
    assert texts(_column(["08", "11", "14"], step=25.0)) == ["08", "11", "14"]


def test_prose_in_one_line_blocks_joins_only_up_to_the_step_limit() -> None:
    full = "請標廠商依照文件範本點表設計送審資料核對"
    assert texts(_column([full] * 3, step=1.8 * 14.04)) == [full * 3]
    assert texts(_column([full] * 3, step=2.0 * 14.04)) == [full] * 3


def test_a_short_line_inside_one_owner_is_a_hard_break() -> None:
    full = "請標廠商依照文件範本點表設計送審資料核對"
    lines = [full, full, "請標", full]
    runs = [replace(run, mcid=0) for run in _column(lines)]
    assert texts(runs) == [full * 2 + "請標\n" + full]


def _span(text: str, x: float, at: int) -> EditableSpan:
    return EditableSpan(
        span_id=f"s{at}", page_idx=0, block_idx=0, line_idx=0, span_idx=at,
        bbox=fitz.Rect(x, 90, x + 10.0 * len(text), 102), origin=fitz.Point(x, 100), text=text,
        font="F", size=10.0, color=(0.0, 0.0, 0.0), dir_vec=(1.0, 0.0), rotation=0,
    )


@pytest.mark.parametrize(
    "label", ["\u2022", "\uf0b7", "\uf0a7", "\u25a1", "\u00b7", "①", "(1)", "一、", "A."]
)
def test_labels_the_corpus_shows_are_markers(label: str) -> None:
    (line,) = visual_lines([_span(label, 100, 0), _span("text", 140, 1)])
    assert list_marker(line) is not None
    (plain,) = visual_lines([_span("text", 100, 0), _span(label, 160, 1)])
    assert list_marker(plain) is None


# ------------------------------------------------ shapes of the U5 census (Q1-Q7)

LATIN_LINES = [
    "The first line of this text runs to the edge",
    "and the next one runs to the same edge again",
    "so that the column has a proven right side ab",
]


def _latin(lines: list[str], x: float = 100.0, top: float = 200.0, step: float = 15.0):
    return [fx.Run(t, x, H - (top + at * step), 11.0) for at, t in enumerate(lines)]


def _justified(lines: list[str], x: float = 100.0, top: float = 200.0, right: float = 340.0):
    """Every line ends at ``right``: the slack goes into the word spaces."""
    runs = []
    for at, text in enumerate(lines):
        start = x + (12.0 if text.startswith(">") else 0.0)
        text = text.lstrip(">")
        natural = sum(fx.advance(c) for c in text) / 1000.0 * 11.0
        spaces = [i for i, c in enumerate(text) if c == " "]
        kern = -(right - start - natural) / len(spaces) / 11.0 * 1000.0
        runs.append(
            fx.Run(text, start, H - (top + at * 15.0), 11.0,
                   kerns=tuple((i, kern) for i in spaces))
        )
    return runs


def test_q1_a_superscript_does_not_cut_its_paragraph() -> None:
    lines = _justified(LATIN_LINES)
    raised = fx.Run("12", 340.2, lines[1].y + 4.5, 6.5)
    (text,) = texts([lines[0], lines[1], raised, lines[2]])
    assert text == f"{LATIN_LINES[0]} {LATIN_LINES[1]}12 {LATIN_LINES[2]}"


def test_q1_a_small_line_of_its_own_is_not_a_superscript() -> None:
    lines = _latin(LATIN_LINES)
    small = fx.Run("note below the text", 100, lines[2].y - 9.0, 6.5)
    assert len(texts([*lines, small])) == 2


def test_q3_an_indented_paragraph_after_a_full_line_is_split() -> None:
    body = ["It says that this line is as full as it can.", "and this line is full up to the same edge a."]
    found = texts(_justified([*body, ">A new one starts here and is full too", *body]))
    assert [t[:5] for t in found] == ["It sa", "A new"]


def test_q4_a_heading_in_another_font_is_split_from_the_text_below() -> None:
    body = _latin(LATIN_LINES, top=215.0)
    heading = fx.Run("一二三", 100, H - 200, 11.0)  # the other font of the page
    assert texts([heading, *body])[0] == "一二三"
    larger = fx.Run("Heading", 100, H - 200, 12.0)
    assert texts([larger, *body])[0] == "Heading"


def test_q4_a_font_change_after_a_full_line_does_not_split() -> None:
    cjk = "請標廠商依照文件範本點表設計送審資料核對"
    latin = "a" * 40
    found = texts(_column([cjk, cjk, latin, cjk]))
    assert len(found) == 1


@pytest.mark.parametrize("upper,lower", [("使用", "PDF"), ("PDF", "使用"), ("使用", "說明")])
def test_q5_no_space_is_invented_at_a_line_end_beside_cjk(upper: str, lower: str) -> None:
    assert join_separator(upper, lower) == ""


def test_q5_latin_words_and_hangul_keep_a_space() -> None:
    assert join_separator("word", "next") == " "
    assert join_separator("한국", "사람") == " "


@pytest.mark.parametrize("text", ["①請標廠商", "一、標題", "1.請標", "（一）標題"])
def test_q7_labels_written_against_their_text_are_markers(text: str) -> None:
    (line,) = visual_lines([_span(text, 100, 0)])
    assert list_marker(line) is not None


def test_q7_a_decimal_number_is_no_label() -> None:
    (line,) = visual_lines([_span("3.5cm", 100, 0)])
    assert list_marker(line) is None


def test_a_rotated_paragraph_is_returned_untouched() -> None:
    under = "BT /F1 12 Tf 0 1 -1 0 100 400 Tm (abc) Tj ET "
    with fx.build(fx.PageSpec([], under=under), cjk_chars="一") as doc:
        entry, found = paragraphs(doc)
    assert [vars(p) for p in found] == [vars(p) for p in entry.paragraphs]
