"""A page with many search hits is interpreted once for all its context snippets (U3).

Each hit re-interpreted the whole page to read the few words around it: on a 402-page file 6486
hits took 6 s, on a dense CAD page a third of a second each.  The snippets must stay exactly the
text the per-hit extraction gave.
"""
from __future__ import annotations

from collections.abc import Callable

import fitz
import pytest

from model import fitz_setup  # noqa: F401 - the app's glyph-height flags
from model.page_content_text import visible_search
from model.tools.search_tool import SearchTool

NEEDLE = "the"


def _reference(page: fitz.Page, page_num: int) -> list[tuple[int, str, fitz.Rect]]:
    """The per-hit extraction the snippets are defined by."""
    out = []
    for hit in visible_search(page, NEEDLE):
        text = page.get_text("text", clip=hit + (-10, -5, 10, 5), sort=True)
        out.append((page_num, text.strip().replace("\n", " "), hit))
    return out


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
def test_snippets_equal_the_per_hit_extraction(build) -> None:
    doc = fitz.open()
    try:
        build(doc)
        doc = fitz.open("pdf", doc.tobytes())
        hits = 0
        for index in range(len(doc)):
            expected = _reference(doc[index], index + 1)
            assert SearchTool.search_page_in_doc(doc, index + 1, NEEDLE) == expected
            assert doc[index].rotation == fitz.open("pdf", doc.tobytes())[index].rotation
            hits += len(expected)
        assert hits >= 2
    finally:
        doc.close()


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
        assert len(runs) <= 2  # the search itself, and one recording for every snippet
    finally:
        doc.close()


def test_a_page_that_cannot_be_recorded_still_gives_its_snippets(monkeypatch) -> None:
    doc = fitz.open()
    try:
        _lines(doc.new_page())
        expected = _reference(doc[0], 1)

        def refuse(*_args, **_kwargs):
            raise RuntimeError("no display list")

        monkeypatch.setattr(fitz.mupdf, "fz_new_list_device", refuse)
        assert SearchTool.search_page_in_doc(doc, 1, NEEDLE) == expected
    finally:
        doc.close()
