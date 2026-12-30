"""Checks that are known not to hold, so a run can tell a regression from a gap already on record.

A check listed here is reported ``known`` when it fails and ``fixed`` when it holds.  ``fixed`` means
the entry is out of date: delete it in the change that fixed the gap.  Add an entry only for a gap the
owner has seen; a new failure is a finding, not a known gap.

``seen`` is text the failing check's detail must contain.  A recorded check that fails another way is
a ``fail``: the record does not cover it.
"""
from __future__ import annotations

from typing import NamedTuple


class Gap(NamedTuple):
    seen: str
    note: str


_NO_SOURCE = Gap("找不到這段文字在 PDF 中的原始內容", "inline edit refused (TODOS.md Defect 12, no_source_match)")
_PARAGRAPH = Gap("一次修改多段文字（段落）需要重建文字", "paragraph editing is off by default; the paragraph area runs it with TEXT_COMMIT_PARAGRAPH=1")

KNOWN_GAPS: dict[str, Gap] = {
    "text_matrix.word.test-horizontal-texts": _NO_SOURCE,
    "text_matrix.word.test-hierarchy-bookmarks": _NO_SOURCE,
    "text_matrix.word.test-colored-background": _NO_SOURCE,
    "text_matrix.paragraph.1": _PARAGRAPH,
    "text_matrix.paragraph.test-horizontal-texts": _PARAGRAPH,
    "text_matrix.paragraph.test-hierarchy-bookmarks": _PARAGRAPH,
    "text_matrix.paragraph.office-report-23p": _PARAGRAPH,
    "text_matrix.paragraph.issue18208": _PARAGRAPH,
    "text_matrix.paragraph.test-colored-background": _NO_SOURCE,
    "text_matrix.paragraph.test-complexed-layout": _NO_SOURCE,
}
