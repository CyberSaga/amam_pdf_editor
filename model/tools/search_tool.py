from __future__ import annotations

from typing import TYPE_CHECKING

import fitz

from model.page_content_text import visible_clip_texts, visible_search

from .base import ToolExtension

if TYPE_CHECKING:
    from model.pdf_model import PDFModel


class SearchTool(ToolExtension):
    def __init__(self, model: PDFModel) -> None:
        self._model = model

    @staticmethod
    def search_page_in_doc(doc: fitz.Document, page_num: int, query: str) -> list[tuple[int, str, object]]:
        """Search a single 1-based page; returns (page_num, context, rect) hits.

        Bounds-checked: out-of-range pages (or no open document) return an
        empty list instead of raising, so a background worker can iterate
        pages without re-validating against a document that may have changed.
        """
        results: list[tuple[int, str, object]] = []
        if not doc or page_num < 1 or page_num > len(doc):
            return results
        page = doc[page_num - 1]
        # GATE16-1: hit rects of upside-down (180-degree) text stay on their ink.
        hits = visible_search(page, query)
        contexts = visible_clip_texts(page, [inst + (-10, -5, 10, 5) for inst in hits])
        for inst, context in zip(hits, contexts, strict=True):
            results.append((page_num, context.strip().replace("\n", " "), inst))
        return results

    def search_page(self, page_num: int, query: str) -> list[tuple[int, str, object]]:
        return self.search_page_in_doc(self._model.doc, page_num, query)

    def search_text(self, query: str) -> list[tuple[int, str, object]]:
        results: list[tuple[int, str, object]] = []
        if not self._model.doc:
            return results
        for i in range(len(self._model.doc)):
            results.extend(self.search_page(i + 1, query))
        return results
