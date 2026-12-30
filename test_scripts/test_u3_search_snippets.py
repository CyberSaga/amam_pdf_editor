"""Search snippets: whole words of the hit's own text line, from the one interpretation the search makes.

A snippet used to be the text inside a box around the hit: it cut the words beside the hit into
letters with runs of blanks and mixed in slices of the lines above and below.  Before U3 each hit
also interpreted the whole page again (402-page file, 6486 hits: 6 s).
"""
from __future__ import annotations

from collections.abc import Callable

import fitz
import pytest

from model import fitz_setup  # noqa: F401 - the app's glyph-height flags
from model.page_content_text import visible_search
from model.tools.search_tool import SearchTool

NEEDLE = "the"


def _line_texts(page: fitz.Page) -> list[str]:
    """Every text line of the page, words parted by one space."""
    lines: dict[tuple[int, int], list[str]] = {}
    for word in page.get_text("words"):
        lines.setdefault((word[5], word[6]), []).append(word[4])
    return [" ".join(words) for words in lines.values()]


def _lines(page: fitz.Page, count: int = 20) -> None:
    for i in range(count):
        page.insert_text((40, 60 + 13 * i), f"row {i}  of the table, then the  end; gather there {i * 7}", fontsize=11)


def _plain(doc: fitz.Document) -> None:
    _lines(doc.new_page())


def _rotated(doc: fitz.Document) -> None:
    for angle in (90, 180, 270):
        page = doc.new_page()
        _lines(page)
        page.set_rotation(angle)


@pytest.mark.parametrize("count", [1, 3])
def test_rotated_snippets_leave_the_live_document_clean(count):
    with fitz.open() as source:
        page = source.new_page()
        page.insert_text((80, 90), " ".join(["needle"] * count))
        page.set_rotation(270)
        with fitz.open("pdf", source.tobytes()) as doc:
            hits = SearchTool.search_page_in_doc(doc, 1, "needle")
            assert len(hits) == count
            assert all("needle" in context for _, context, _ in hits)
            assert doc[0].rotation == 270
            assert not doc.is_dirty


def _cropped(doc: fitz.Document) -> None:
    page = doc.new_page()
    _lines(page)
    page.set_cropbox(fitz.Rect(30, 80, 260, 300))


def _scattered(doc: fitz.Document) -> None:
    """Columns drawn out of reading order, overlapping text, turned text, stroked and invisible text."""
    page = doc.new_page()
    for i in (3, 0, 2, 1):
        page.insert_text((40, 60 + 9 * i), f"the left {i}", fontsize=10)
        page.insert_text((110, 62 + 9 * i), f"the right {i}", fontsize=10)
    page.insert_text((40, 200), "the the the", fontsize=12)
    page.insert_text((40.4, 200), "the the the", fontsize=12)
    page.insert_text((200, 300), "the turned", fontsize=12, rotate=90)
    page.insert_text((220, 300), "upside the down", fontsize=12, rotate=180)
    for mode in (1, 2, 3):
        page.insert_text((40, 320 + 14 * mode), f"mode {mode} the end", fontsize=12, render_mode=mode)


def _annotated(doc: fitz.Document) -> None:
    page = doc.new_page()
    _lines(page, 6)
    page.add_freetext_annot(fitz.Rect(40, 200, 260, 240), "the note over the page", fontsize=12)


def _spaces_drawn_alone(doc: fitz.Document) -> None:
    page = doc.new_page()
    x = 40.0
    for word in ("see", " ", "the", " ", " ", "other", " ", "the", " ", "end"):
        page.insert_text((x, 100), word, fontsize=12)
        x += fitz.get_text_length(word, fontsize=12)


def _tight_words_with_clipped_spaces(doc: fitz.Document) -> None:
    """The words touch and only a drawn space parts them, each text in a clip of its own (as Word writes).

    A plain display list shrinks such a clip to the nothing the space inks and skips it, joining the words."""
    page = doc.new_page()
    page.insert_font("helv")
    parts = []
    for row in range(4):
        x = 40.0
        for word in ("see", "the", "other", "the", "end"):
            for text in (word, " "):
                parts.append(f"q 0 0 595 842 re W* n BT /helv 12 Tf 1 0 0 1 {x:.3f} {740 - 20 * row} Tm ({text}) Tj ET Q")
                x += fitz.get_text_length(word, fontsize=12) if text == word else 0
    xref = doc.get_new_xref()
    doc.update_object(xref, "<<>>")
    doc.update_stream(xref, "\n".join(parts).encode())
    page.set_contents(xref)


CASES: list[Callable[[fitz.Document], None]] = [
    _plain, _rotated, _cropped, _scattered, _annotated, _spaces_drawn_alone,
    _tight_words_with_clipped_spaces,
]


@pytest.mark.parametrize("build", CASES, ids=lambda f: f.__name__.strip("_"))
def test_snippets_are_whole_words_of_the_hits_own_line(build) -> None:
    doc = fitz.open()
    try:
        build(doc)
        doc = fitz.open("pdf", doc.tobytes())
        hits = 0
        for index in range(len(doc)):
            found = SearchTool.search_page_in_doc(doc, index + 1, NEEDLE)
            assert [(page, rect) for page, _, rect in found] == [(index + 1, r) for r in visible_search(doc[index], NEEDLE)]
            lines = [f" {line} " for line in _line_texts(doc[index])]
            for _, context, _ in found:
                assert NEEDLE in context.lower()
                assert any(f" {context.strip('…')} " in line for line in lines), context
            assert doc[index].rotation == fitz.open("pdf", doc.tobytes())[index].rotation
            hits += len(found)
        assert hits >= 2
    finally:
        doc.close()


def _snippets(texts: list[str], needle: str, fontname: str = "helv") -> list[str]:
    """The snippets of ``needle`` on a page with one line per text."""
    with fitz.open() as doc:
        page = doc.new_page(width=1800)
        for row, text in enumerate(texts):
            page.insert_text((40, 60 + 12 * row), text, fontsize=11, fontname=fontname)
        return [context for _, context, _ in SearchTool.search_page_in_doc(doc, 1, needle)]


def test_close_lines_do_not_leak_into_a_snippet() -> None:
    assert _snippets(["above it all", "see the end", "below it all"], "the") == ["see the end"]


def test_a_long_line_is_cut_between_words_around_the_match() -> None:
    before, after = "alpha beta gamma delta " * 4, " one two three four five" * 6
    (context,) = _snippets([before + "needle" + after], "needle")
    assert context.startswith("…") and context.endswith("…")
    assert len(context) <= 82
    assert context.index("needle") <= 21  # a narrow results list still shows it
    assert set(context.strip("…").split()) <= set((before + "needle" + after).split())


@pytest.mark.parametrize("rotation", [0, 90, 180, 270])
def test_a_line_without_spaces_is_centred_on_each_match(rotation) -> None:
    line = "壹貳參肆伍陸柒捌玖拾" * 4 + "搜尋" + "甲乙丙丁戊己庚辛壬癸" * 7 + "搜尋" + "子丑寅卯辰巳午未申酉" * 2
    with fitz.open() as doc:
        page = doc.new_page(width=1800, height=1800)
        origin = {0: (40, 60), 90: (60, 1760), 180: (1760, 60), 270: (60, 40)}[rotation]
        page.insert_text(origin, line, fontsize=11, fontname="china-t", rotate=rotation)
        first, second = [context for _, context, _ in SearchTool.search_page_in_doc(doc, 1, "搜尋")]
    assert "拾搜尋甲" in first and "癸搜尋子" in second
    assert "癸搜尋子" not in first


def test_a_match_over_several_words_keeps_them_all() -> None:
    assert _snippets(["please find  these words here"], "find these") in ([], ["please find these words here"])
    assert _snippets(["please find these words here"], "find these") == ["please find these words here"]


def test_a_page_is_interpreted_once_for_all_its_snippets(monkeypatch) -> None:
    doc = fitz.open()
    try:
        _lines(doc.new_page())
        runs: list[str] = []
        for name in ("get_textpage", "get_displaylist"):
            original = getattr(fitz.Page, name)

            def counted(self, *args, _original=original, _name=name, **kwargs):
                runs.append(_name)
                return _original(self, *args, **kwargs)

            monkeypatch.setattr(fitz.Page, name, counted)
        run_page = fitz.mupdf.fz_run_page

        def counted_run(*args, **kwargs):
            runs.append("fz_run_page")
            return run_page(*args, **kwargs)

        monkeypatch.setattr(fitz.mupdf, "fz_run_page", counted_run)

        hits = SearchTool.search_page_in_doc(doc, 1, NEEDLE)

        assert len(hits) >= 40
        assert runs == ["get_textpage"]  # the search itself; the snippets read its text page
    finally:
        doc.close()
