"""``DocumentWriteGate.write_epoch``: "the document content may have changed" (doc-mutation-gate proposal 4.1).

It must move on every write path (a gated entry, a lease, a history step, an ``edit_count`` write, a handle swap)
and stay put on reads, so a cache keyed on it is retired by writes only.
"""

from __future__ import annotations

from pathlib import Path

import fitz
import pytest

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
    m.close_all_sessions()


def _epoch(model: PDFModel) -> int:
    return model.write_gate.write_epoch


def _add_textbox(model: PDFModel, text: str) -> None:
    snapshot = model._capture_page_snapshot(0)
    model.command_manager.execute(
        AddTextboxCommand(model, 1, fitz.Rect(72, 72, 400, 112), text, "helv", 14, (0, 0, 0), snapshot)
    )


def test_a_gated_entry_moves_it(model: PDFModel) -> None:
    before = _epoch(model)
    model.insert_blank_page(1)
    assert _epoch(model) > before


def test_a_lease_moves_it_when_taken_and_when_released(model: PDFModel) -> None:
    before = _epoch(model)
    lease = model.write_gate.begin("test", model.get_active_session_id())
    taken = _epoch(model)
    assert taken > before
    lease.release()
    assert _epoch(model) > taken


@pytest.mark.parametrize("step", ["execute", "undo", "redo"])
def test_every_history_step_moves_it(model: PDFModel, step: str) -> None:
    _add_textbox(model, "one")
    _add_textbox(model, "two")
    if step in {"redo"}:
        model.command_manager.undo()
    before = _epoch(model)
    if step == "execute":
        _add_textbox(model, "three")
    else:
        getattr(model.command_manager, step)()
    assert _epoch(model) > before


def test_an_edit_count_write_moves_it_even_without_a_command(model: PDFModel) -> None:
    before = _epoch(model)
    model.edit_count = model.edit_count + 1
    assert _epoch(model) > before


def test_a_handle_swap_moves_it(model: PDFModel) -> None:
    before = _epoch(model)
    model.doc = fitz.open("pdf", model.doc.tobytes())
    assert _epoch(model) > before


def test_reads_leave_it_alone(model: PDFModel) -> None:
    _add_textbox(model, "one")
    before = _epoch(model)
    with model.cached_isolated_copy() as copy:
        copy[0].get_text()
    model.doc[0].get_text()
    assert model.doc.tobytes()
    assert model.content_revision == model.content_revision
    assert _epoch(model) == before


def test_it_never_repeats_a_value(model: PDFModel) -> None:
    seen = {_epoch(model)}
    for _ in range(3):
        _add_textbox(model, "x")
        model.command_manager.undo()
        value = _epoch(model)
        assert value not in seen
        seen.add(value)
