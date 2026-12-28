"""Work one text commit repeated on the GUI thread (2026-12-29: 1.1 s for one word on a page with 98 fonts)."""

from __future__ import annotations

import fitz
import pytest

from model import page_snapshot
from model.page_snapshot import capture_page_graph
from model.text_block import TextBlockManager
from model.text_commit.fonts import DocumentFontRegistry
from model.text_commit.inspect import SourceSpanBinding, bind_source_text
from test_scripts import a2_paragraph_fixtures as paragraphs


@pytest.mark.parametrize("count", [2, 12])
def test_binding_lists_the_page_fonts_once_however_many_there_are(monkeypatch, count: int) -> None:
    doc = fitz.open()
    page = doc.new_page()
    page.insert_text((72, 72), "x", fontname="helv")
    helv = page.get_fonts()[0][0]
    doc.xref_set_key(page.xref, "Resources", "<</Font<<" + "".join(f"/F{i} {helv} 0 R" for i in range(count)) + ">>>>")
    shows = "".join(f"BT /F{i} 11 Tf 72 {770 - 14 * i} Td (word{i}) Tj ET\n" for i in range(count))
    doc.update_stream(page.get_contents()[0], shows.encode())
    calls: list[int] = []
    listed = fitz.Page.get_fonts
    monkeypatch.setattr(fitz.Page, "get_fonts", lambda self, full=False: (calls.append(1), listed(self, full))[1])
    bound = bind_source_text(
        doc, page, target_text="word1", expected_origin=(72.0, 86.0), registry=DocumentFontRegistry(doc)
    )
    assert isinstance(bound, SourceSpanBinding)
    assert len(calls) <= 2  # the walk over all shows, and the proof of the one that matched
    doc.close()


def test_a_page_scoped_entry_wins_like_a_single_lookup() -> None:
    with fitz.open() as doc:
        page = doc.new_page()
        page.insert_text((72, 72), "x", fontname="helv")
        registry = DocumentFontRegistry(doc)
        entries = registry.page_font_entries(page)
        assert registry.capability_from(page, entries, "helv") is registry.capability(page, "helv")
        assert registry.capability_from(page, entries, "missing") is None


def test_a_second_snapshot_parses_nothing_again_but_sees_a_changed_object(monkeypatch) -> None:
    with fitz.open() as doc:
        page = doc.new_page()
        page.insert_text((72, 72), "snapshot", fontname="helv")
        first = capture_page_graph(doc, 0, xref_epoch=0)
        parsed: list[str] = []
        parse = page_snapshot.parse_pdf_value
        monkeypatch.setattr(page_snapshot, "parse_pdf_value", lambda text: (parsed.append(text), parse(text))[1])
        assert capture_page_graph(doc, 0, xref_epoch=0) == first and parsed == []
        extra = doc.get_new_xref()
        doc.update_object(extra, "<</Marker /Repeated>>")
        doc.xref_set_key(page.xref, "Extra", f"{extra} 0 R")
        again = capture_page_graph(doc, 0, xref_epoch=0)
        assert extra in {xref for xref, _obj, _raw in again.records()}


@pytest.mark.parametrize("grouping", [False, True])
def test_a_commit_leaves_the_paragraph_grouping_to_the_next_use(grouping: bool) -> None:
    with paragraphs.build(paragraphs.list_page(), "acrobat") as doc:
        manager, eager = TextBlockManager(), TextBlockManager()
        manager.paragraph_grouping = eager.paragraph_grouping = grouping
        eager.rebuild_page(0, doc)
        manager.rebuild_page_after_commit(0, doc)
        assert manager.page_state(0) == ("stale" if grouping else "clean")
        assert manager.get_runs(0) == eager.get_runs(0)  # the text itself is never late
        assert (manager.get_paragraphs(0) == eager.get_paragraphs(0)) is not grouping
        manager.rebuild_page(0, doc)  # what ensure_page_index_built does with a stale page
        assert manager.get_paragraphs(0) == eager.get_paragraphs(0) and manager.page_state(0) == "clean"
