"""What a page can say about its paragraphs (Qt-free, read-only).

The lazy providers behind :class:`model.paragraph_grouping.PageEvidence`: text
with the white space the page paints, structure-tree owners and drawings.  Each
one is computed at most once per index build and only when a rule asks.
"""
from __future__ import annotations

import logging
from bisect import bisect_left, bisect_right
from collections.abc import Sequence

import fitz

from model.paragraph_grouping import PageEvidence, Rect, VisualLine
from model.text_commit.fonts import DocumentFontRegistry
from model.text_commit.page_pass import build_page_pass
from model.text_commit.struct_owners import (
    StructureUnreadable,
    owner_chains,
    paragraph_owner,
)

logger = logging.getLogger(__name__)


class _LineTexts:
    """Rawdict characters of a visual line, with the document's own white space."""

    def __init__(self, raw_blocks: Sequence[dict]) -> None:
        self._raw = raw_blocks

    def __call__(self, line: VisualLine) -> str | None:
        keys = {(run.block_idx, run.line_idx) for run in line.runs}
        chars: list[tuple[float, int, str, tuple[int, int], float]] = []
        for block_idx, line_idx in sorted(keys):
            if not 0 <= block_idx < len(self._raw):
                return None
            raw_lines = self._raw[block_idx].get("lines") or []
            if not 0 <= line_idx < len(raw_lines):
                return None
            reached = float("-inf")
            for span in raw_lines[line_idx].get("spans") or []:
                for char in span.get("chars") or []:
                    # MuPDF's order inside one of its lines is the reading
                    # order: a spelled-out ligature or a TeX accent steps back.
                    x = reached = max(reached, float(char["origin"][0]))
                    # A cell of the line: the trailing white space belongs to
                    # it, a neighbouring cell does not.
                    if line.x0 - 0.5 <= x <= line.x1 + line.size:
                        chars.append(
                            (
                                x,
                                len(chars),
                                char.get("c", ""),
                                (block_idx, line_idx),
                                float(char["bbox"][2]),
                            )
                        )
        if not chars:
            return None
        chars.sort(key=lambda item: (item[0], item[1]))
        text = ""
        came_from: tuple[int, int] | None = None
        right = 0.0
        for x, _order, value, key, x1 in chars:
            if (
                came_from not in (None, key)
                and x - right > 0.1 * line.size
                and not text[-1:].isspace()
                and not value.isspace()
            ):
                # MuPDF ended a line at this gap and so wrote no space for it.
                text += " "
            text += value
            came_from, right = key, x1
        return text


class _Owners:
    """Paragraph owners of a line's glyphs, by object number."""

    def __init__(self, page: fitz.Page) -> None:
        self._page = page
        self._by_place: list[tuple[float, float, int]] | None = None

    def _load(self) -> list[tuple[float, float, int]]:
        if self._by_place is not None:
            return self._by_place
        self._by_place = []
        doc = self._page.parent
        try:
            chains = owner_chains(doc, self._page)
        except StructureUnreadable as unreadable:
            # Grouping then goes by geometry alone.  Nothing is written from
            # here; an edit of such a paragraph asks the tree again and is
            # refused (``paragraph_source._owners``).
            logger.info("structure tree unreadable on page %s: %s", self._page.number, unreadable)
            return self._by_place
        if not chains:
            return self._by_place
        analysis = build_page_pass(
            doc, self._page, DocumentFontRegistry(doc), fingerprint="unused"
        )
        owner_of: dict[int, int | None] = {}
        for show in analysis.shows:
            owner_of[show.index] = None
            for at in reversed(show.mc_stack):
                mark = analysis.marked[at]
                if mark.tag == "Artifact":
                    break
                mcid = mark.mcid
                if mcid is not None:
                    owner_of[show.index] = paragraph_owner(chains.get(mcid, ()))
                    break
        for glyph in analysis.glyphs:
            owner = owner_of[glyph.show]
            if owner is not None:
                self._by_place.append((*glyph.page_origin, owner))
        self._by_place.sort(key=lambda item: item[1])
        return self._by_place

    def __call__(self, line: VisualLine) -> frozenset[str]:
        by_place = self._load()
        # Sorted by y.  The window is wider than the test below, so rounding at
        # its edges cannot drop a glyph the test accepts.
        first = bisect_left(by_place, line.baseline - 1.0, key=lambda item: item[1])
        last = bisect_right(by_place, line.baseline + 1.0, key=lambda item: item[1])
        found = {
            str(owner)
            for x, y, owner in by_place[first:last]
            if abs(y - line.baseline) <= 0.5 and line.x0 - 0.5 <= x <= line.x1
        }
        return frozenset(found)


def page_evidence(page: fitz.Page, raw_blocks: Sequence[dict]) -> PageEvidence:
    """Evidence providers for one page; nothing is read until a rule asks."""

    def drawings() -> list[Rect]:
        return [
            (float(r[0]), float(r[1]), float(r[2]), float(r[3]))
            for r in (item["rect"] for item in page.get_drawings())
        ]

    return PageEvidence(
        line_text=_LineTexts(raw_blocks), owners=_Owners(page), drawings=drawings
    )
