"""Checks that are known not to hold, so a run can tell a regression from a gap already on record.

A check listed here is reported ``known`` when it fails and ``fixed`` when it holds.  ``fixed`` means
the entry is out of date: delete it in the change that fixed the gap.  Add an entry only for a gap the
owner has seen; a new failure is a finding, not a known gap.
"""
from __future__ import annotations

_NO_SOURCE = "inline edit refused: 找不到這段文字在 PDF 中的原始內容 (TODOS.md Defect 12, no_source_match)"
_NO_GLYPH = "inline edit refused: 原字型沒有這個字"
_PARAGRAPH = "paragraph-scope edit refused (一次修改多段文字（段落）需要重建文字): paragraph editing is off by default; the paragraph area runs it with TEXT_COMMIT_PARAGRAPH=1"

KNOWN_GAPS: dict[str, str] = {
    "open_view.page_jump_returns_focus": "focus stays in the page box after Enter, so the next Ctrl+Z goes to the box",
    "search.snippets_readable": "result snippets show letters with runs of blanks (clip box in model/tools/search_tool.py)",
    "search.large_document_stays_responsive": "the window freezes twice, 2 to 3 s each, while the 6 486 results of the 402-page file are listed",
    "file_ops.watermark_undo_removes_it": "adding a watermark is not on the undo stack: Ctrl+Z undoes the step before it",
    "select_copy.first_drag_after_open_copies": "the first drag-select right after opening the first document copies nothing",
    "ui.right_toolbar_shows_every_button": "the right-hand 重做 button falls into the overflow at 1920 px",
    "ui.ribbon_buttons_have_icons": "編輯向量物件, 標記線 and 文件資訊 have no icon",
    "ui.ctrl_k_hint_does_something": "the status bar offers 'Ctrl+K 快速指令' but nothing handles Ctrl+K",
    "text_matrix.word.test-horizontal-texts": _NO_SOURCE,
    "text_matrix.word.test-hierarchy-bookmarks": _NO_SOURCE,
    "text_matrix.word.issue18208": _NO_GLYPH,
    "text_matrix.word.test-colored-background": _NO_SOURCE,
    "text_matrix.paragraph.1": _PARAGRAPH,
    "text_matrix.paragraph.test-horizontal-texts": _PARAGRAPH,
    "text_matrix.paragraph.test-hierarchy-bookmarks": _PARAGRAPH,
    "text_matrix.paragraph.office-report-23p": _PARAGRAPH,
    "text_matrix.paragraph.issue18208": _PARAGRAPH,
    "text_matrix.paragraph.test-colored-background": _NO_SOURCE,
    "text_matrix.paragraph.test-complexed-layout": _NO_SOURCE,
}
