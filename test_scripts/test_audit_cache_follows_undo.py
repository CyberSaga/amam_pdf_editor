"""The optimizer's audit-report cache must not outlive an undo or a redo.

The cache key used to end in ``edit_count``, which undo and redo never change
(see ``PDFModel.content_revision``), so after an undo the Optimize dialog showed
the audit of the document as it was BEFORE the undo.  Found by reproduction
while writing plans/doc-mutation-gate-proposal.md (mechanism #7).
"""

from __future__ import annotations

from pathlib import Path

import fitz
import pytest

from model import pdf_optimizer
from model.edit_commands import AddTextboxCommand
from model.pdf_model import PDFModel


@pytest.fixture
def model(tmp_path: Path):
    path = tmp_path / "blank.pdf"
    doc = fitz.open()
    doc.new_page(width=595, height=842)
    doc.save(str(path), garbage=0)
    doc.close()
    m = PDFModel()
    m.open_pdf(str(path))
    yield m
    m.close_all_sessions() if hasattr(m, "close_all_sessions") else None


def _add_textbox(model: PDFModel, text: str, y: float) -> None:
    snapshot = model._capture_page_snapshot(0)
    command = AddTextboxCommand(model, 1, fitz.Rect(72, y, 400, y + 40), text, "helv", 14, (0, 0, 0), snapshot)
    model.command_manager.execute(command)


def _audit_items(report) -> list[tuple[str, int]]:
    return [(item.label, item.bytes_used) for item in report.items]


def _fresh_items(model: PDFModel) -> list[tuple[str, int]]:
    # Passing a doc bypasses the cache and builds the report from the live handle.
    return _audit_items(pdf_optimizer.build_pdf_audit_report(model, doc=model.doc))


def test_the_audit_report_follows_an_undo_that_leaves_edit_count_alone(model: PDFModel) -> None:
    _add_textbox(model, "first box", 72)
    _add_textbox(model, "second box " * 12, 140)
    before_undo = pdf_optimizer.build_pdf_audit_report(model)
    assert _audit_items(before_undo) == _fresh_items(model)

    model.command_manager.undo()
    edit_count_after_undo = model.edit_count

    after_undo = pdf_optimizer.build_pdf_audit_report(model)
    assert edit_count_after_undo == 2, "the premise: undo leaves edit_count where the second add put it"
    assert _audit_items(after_undo) == _fresh_items(model), "the audit served is the pre-undo cache"


def test_the_audit_report_follows_a_redo(model: PDFModel) -> None:
    _add_textbox(model, "first box", 72)
    _add_textbox(model, "second box " * 12, 140)
    model.command_manager.undo()
    pdf_optimizer.build_pdf_audit_report(model)  # cache the post-undo state

    model.command_manager.redo()

    assert _audit_items(pdf_optimizer.build_pdf_audit_report(model)) == _fresh_items(model)
