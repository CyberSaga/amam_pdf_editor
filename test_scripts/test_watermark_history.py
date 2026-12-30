"""Watermark changes in the undo history (``model.watermark_history``), on the model.

Every add, update and removal is one step, in one history with the document edits.  The controller side (panel, screen,
menu state) is in ``test_multi_tab_plan.py::test_04p`` and after; long random mixes are the sequence fuzzer's.
"""
from __future__ import annotations

import json
from pathlib import Path

import fitz
import pytest

from model.edit_commands import AddTextboxCommand, SnapshotCommand
from model.pdf_model import PDFModel
from model.tools.watermark_tool import WatermarkTool
from model.watermark_history import record_change
from model.write_gate import WriteGateBusy

_EMBED = WatermarkTool.WATERMARK_EMBED_NAME


def _pdf(path: Path, labels: list[str]) -> Path:
    with fitz.open() as doc:
        for label in labels:
            doc.new_page(width=300, height=300).insert_text((40, 60), label)
        doc.save(str(path))
    return path


def _open(path: Path) -> PDFModel:
    model = PDFModel()
    model.open_pdf(str(path))
    return model


@pytest.fixture
def path(tmp_path) -> Path:
    return _pdf(tmp_path / "abc.pdf", ["A", "B", "C"])


@pytest.fixture
def model(path):
    model = _open(path)
    yield model
    model.close_all_sessions()


def _add(model: PDFModel, pages: list[int], text: str, **style) -> str:
    return record_change(model, f"add {text}", lambda: model.tools.watermark.add_watermark(pages, text, **style))


def _update(model: PDFModel, wm_id: str, **change) -> bool:
    return record_change(model, "update", lambda: model.tools.watermark.update_watermark(wm_id, **change))


def _remove(model: PDFModel, wm_id: str) -> bool:
    return record_change(model, "remove", lambda: model.tools.watermark.remove_watermark(wm_id))


def _list(model: PDFModel) -> list[dict]:
    return json.loads(json.dumps(model.tools.watermark.get_watermarks()))


def _marks(model: PDFModel) -> list[tuple[str, list[int]]]:
    return [(wm["text"], wm["pages"]) for wm in _list(model)]


def _depth(model: PDFModel) -> tuple[int, int]:
    return model.command_manager.undo_count, model.command_manager.redo_count


def _snapshot_step(model: PDFModel, kind: str, operation) -> None:
    before = model._capture_doc_snapshot()
    pages = operation()
    model.command_manager.record(SnapshotCommand(model, kind, pages or [1], before, model._capture_doc_snapshot(), kind))


def _merge_with_first_page_twice(model: PDFModel) -> list[int]:
    with fitz.open() as merged:
        merged.insert_pdf(model.doc)
        merged.insert_pdf(model.doc, from_page=0, to_page=0)
        data = merged.tobytes()
    model.replace_active_document_from_snapshot(data, page_origins=[*range(1, len(model.doc) + 1), 1])
    return [1]


def _file(path: Path) -> tuple[list[str], list[str]]:
    """What a saved file holds: the listed watermark texts, and the text of every page as another reader sees it."""
    with fitz.open(str(path)) as doc:
        listed = json.loads(doc.embfile_get(_EMBED)) if _EMBED in doc.embfile_names() else []
        return [wm["text"] for wm in listed], [page.get_text() for page in doc]


# ---- the three changes ------------------------------------------------------------------------------
def test_add_update_and_remove_are_one_step_each_and_come_back_exactly(model):
    states = [_list(model)]
    first = _add(model, [1, 2], "ONE", angle=30.0, opacity=0.3)
    states.append(_list(model))
    _add(model, [2], "TWO")
    states.append(_list(model))
    assert _update(model, first, text="CHANGED", pages=[3], font_size=20, color=(1.0, 0.0, 0.0))
    states.append(_list(model))
    assert _remove(model, first)  # the first of two: undo must put it back in front, that is the drawing order
    states.append(_list(model))
    assert len({json.dumps(s) for s in states}) == 5 and _depth(model) == (4, 0)

    for _ in range(2):
        for state in reversed(states[:-1]):
            assert model.command_manager.undo() and _list(model) == state
        assert _depth(model) == (0, 4)
        for state in states[1:]:
            assert model.command_manager.redo() and _list(model) == state


def test_a_change_that_changes_nothing_is_no_step(model):
    wm_id = _add(model, [1], "ONE")
    model.command_manager.mark_saved()
    assert _update(model, wm_id, text="ONE", pages=[1])
    assert not _update(model, "no such id", text="X") and not _remove(model, "no such id")
    assert _depth(model) == (1, 0) and not model.has_unsaved_changes()


def test_the_step_holds_no_document_bytes(model):
    _add(model, [1], "ONE")
    (cmd,) = model.command_manager._undo_stack
    assert cmd._snapshot_chunks() == () and cmd.stored_boundaries() == ()


# ---- mixed with document edits ----------------------------------------------------------------------
def test_steps_come_back_in_order_when_mixed_with_document_edits(model):
    def seen() -> tuple:
        return _marks(model), [page.get_text().split() for page in model.doc], [page.rotation for page in model.doc]

    states = [seen()]

    def step(action) -> None:
        action()
        states.append(seen())

    def textbox() -> None:
        before = model._capture_page_snapshot_strict(0)
        model.command_manager.execute(AddTextboxCommand(
            model, 1, fitz.Rect(40, 100, 200, 130), "BOX", "helv", 12.0, (0, 0, 0), before))

    step(textbox)
    step(lambda: _add(model, [1, 3], "ONE"))
    step(lambda: _snapshot_step(model, "rotate_pages", lambda: model.rotate_pages([2], 90)))
    wm_id = _list(model)[0]["id"]
    step(lambda: _snapshot_step(model, "delete_pages", lambda: model.delete_pages([1])))
    assert _marks(model) == [("ONE", [2])]
    step(lambda: _update(model, wm_id, text="CHANGED", pages=[2]))
    step(lambda: _snapshot_step(model, "move_page", lambda: model.move_page(1, 0)))
    assert _marks(model) == [("CHANGED", [1])]
    step(lambda: _add(model, [2], "TWO"))
    step(lambda: _snapshot_step(model, "insert_blank_page", lambda: model.insert_blank_page(1)))
    step(lambda: _remove(model, wm_id))
    assert _marks(model) == [("TWO", [3])]

    for _ in range(2):
        for state in reversed(states[:-1]):
            assert model.command_manager.undo()
            assert seen() == state
        for state in states[1:]:
            assert model.command_manager.redo()
            assert seen() == state


def test_an_update_after_a_page_delete_gives_the_deleted_page_its_watermark_back(model):
    """The dialog knows the pages that are there; the page that comes back with the undo had the watermark too."""
    wm_id = _add(model, [1, 2], "ONE")
    _snapshot_step(model, "delete_pages", lambda: model.delete_pages([2]))
    assert _update(model, wm_id, text="CHANGED", pages=[1])
    for _ in range(2):
        model.command_manager.undo()
    assert _marks(model) == [("ONE", [1, 2])]
    for _ in range(2):
        model.command_manager.redo()
    assert _marks(model) == [("CHANGED", [1])]


def test_a_page_the_merge_copied_keeps_its_watermark_when_the_add_is_redone_too(model):
    """The merge gives the watermark the copy's page id.  Redo of the add must not bring back the list of before it."""
    _add(model, [1], "ONE")
    _snapshot_step(model, "merge_pdfs", lambda: _merge_with_first_page_twice(model))
    assert _marks(model) == [("ONE", [1, 4])]
    for _ in range(2):
        for _ in range(2):
            assert model.command_manager.undo()
        assert _marks(model) == [] and len(model.doc) == 3
        assert model.command_manager.redo() and _marks(model) == [("ONE", [1])]
        assert model.command_manager.redo() and _marks(model) == [("ONE", [1, 4])]


def test_a_new_change_after_an_undo_drops_the_redo(model):
    _add(model, [1], "ONE")
    model.command_manager.undo()
    _add(model, [2], "TWO")
    assert _depth(model) == (1, 0) and _marks(model) == [("TWO", [2])]


def test_two_documents_keep_their_own_steps(model, tmp_path):
    first = model.get_active_session_id()
    _add(model, [1], "ONE")
    model.open_pdf(str(_pdf(tmp_path / "other.pdf", ["X"])), append=True)
    second = model.get_active_session_id()
    assert second != first
    _add(model, [1], "TWO")
    model.command_manager.undo()
    assert _marks(model) == [] and _depth(model) == (0, 1)
    model.activate_session(first)
    assert _marks(model) == [("ONE", [1])] and _depth(model) == (1, 0)
    model.command_manager.undo()
    model.activate_session(second)
    model.command_manager.redo()
    assert _marks(model) == [("TWO", [1])]


# ---- unsaved or not, save and reopen ----------------------------------------------------------------
def test_the_history_says_whether_a_watermark_is_unsaved(model, tmp_path):
    def unsaved() -> bool:
        return model.has_unsaved_changes()

    _add(model, [1], "ONE")
    assert unsaved()
    model.command_manager.undo()
    assert not unsaved()  # nothing to save: closing must not ask
    model.command_manager.redo()
    assert unsaved()
    model.save_as(str(tmp_path / "saved.pdf"))
    assert not unsaved()
    model.command_manager.undo()
    assert unsaved()  # the file has it, the document does not
    model.command_manager.redo()
    assert not unsaved()


def test_a_change_the_history_does_not_know_still_counts_as_unsaved(model):
    model.tools.watermark.add_watermark([1], "DIRECT")
    _add(model, [1], "ONE")
    model.command_manager.undo()
    assert _marks(model) == [("DIRECT", [1])] and model.has_unsaved_changes()


@pytest.mark.parametrize("in_place", [True, False], ids=["save", "save_as"])
def test_an_undone_watermark_is_not_in_the_next_file(model, path, tmp_path, in_place):
    out = path if in_place else tmp_path / "out.pdf"
    _add(model, [1, 2], "STAMP")
    model.save_as(str(out))
    listed, pages = _file(out)
    assert listed == ["STAMP"] and [text.count("STAMP") for text in pages] == [1, 1, 0]
    model.command_manager.undo()
    model.save_as(str(out))
    listed, pages = _file(out)
    assert listed == [] and not any("STAMP" in text for text in pages) and "A" in pages[0]
    assert b"STAMP" not in out.read_bytes()
    model.command_manager.redo()
    model.save_as(str(out))
    listed, pages = _file(out)
    assert listed == ["STAMP"] and [text.count("STAMP") for text in pages] == [1, 1, 0]

    again = _open(out)
    try:
        assert _marks(again) == [("STAMP", [1, 2])] and _depth(again) == (0, 0) and not again.has_unsaved_changes()
    finally:
        again.close_all_sessions()


def test_a_reopened_watermark_that_was_removed_comes_back_once(model, tmp_path):
    out = tmp_path / "out.pdf"
    _add(model, [1], "STAMP")
    model.save_as(str(out))
    again = _open(out)
    try:
        saved = _list(again)
        assert _remove(again, saved[0]["id"])
        again.save_as(str(out))
        assert _file(out)[0] == [] and "STAMP" not in _file(out)[1][0]
        assert again.command_manager.undo() and _list(again) == saved
        again.save_as(str(out))
    finally:
        again.close_all_sessions()
    listed, pages = _file(out)
    assert listed == ["STAMP"] and pages[0].count("STAMP") == 1


# ---- failures ---------------------------------------------------------------------------------------
@pytest.mark.parametrize("change", ["add", "update", "remove"])
@pytest.mark.parametrize("where", ["_trim_undo_stack_if_needed", "_discard_redo_stack"])
def test_a_change_that_cannot_be_recorded_is_taken_back(model, monkeypatch, change, where):
    wm_id = _add(model, [1, 2], "ONE")
    _add(model, [3], "UNDONE")
    model.command_manager.undo()  # so there is a redo to discard
    model.command_manager.mark_saved()
    manager = model.command_manager
    before, history = _list(model), (list(manager._undo_stack), list(manager._redo_stack))
    changed: list = []

    def fail(*_a) -> None:
        changed.append(_list(model))
        raise RuntimeError("record failed")

    monkeypatch.setattr(manager, where, fail)
    run = {"add": lambda: _add(model, [1], "TWO"), "update": lambda: _update(model, wm_id, text="X", pages=[3]),
           "remove": lambda: _remove(model, wm_id)}[change]
    with pytest.raises(RuntimeError, match="record failed"):
        run()
    monkeypatch.undo()
    assert changed and changed[0] != before  # the change had happened
    assert _list(model) == before and (manager._undo_stack, manager._redo_stack) == history
    assert not model.has_unsaved_changes()
    assert manager.redo() and [text for text, _ in _marks(model)] == ["ONE", "UNDONE"]


def test_a_mutator_that_fails_half_way_leaves_the_list_alone(model, monkeypatch):
    wm_id = _add(model, [1, 2], "ONE")
    before = _list(model)
    monkeypatch.setattr(model.tools.watermark, "_cover", lambda *_a: (_ for _ in ()).throw(RuntimeError("cover failed")))
    for run in (lambda: _add(model, [1], "TWO"), lambda: _update(model, wm_id, text="X", pages=[3])):
        with pytest.raises(RuntimeError, match="cover failed"):
            run()
        assert _list(model) == before and _depth(model) == (1, 0)


@pytest.mark.parametrize("direction", ["undo", "redo"])
def test_a_history_step_that_fails_keeps_the_list_and_the_step(model, monkeypatch, direction):
    _add(model, [1], "ONE")
    if direction == "redo":
        model.command_manager.undo()
    before, depth = _list(model), _depth(model)
    monkeypatch.setattr(model.tools.watermark, "restore_list_state", lambda *_a: (_ for _ in ()).throw(RuntimeError("no")))
    with pytest.raises(RuntimeError, match="no"):
        getattr(model.command_manager, direction)()
    monkeypatch.undo()
    assert _list(model) == before and _depth(model) == depth
    assert getattr(model.command_manager, direction)() and _list(model) != before


def test_nothing_changes_while_another_edit_holds_the_document(model):
    wm_id = _add(model, [1], "ONE")
    before = _list(model)
    with model.write_gate.begin("vector_delete", model.get_active_session_id()):
        for run in (lambda: _add(model, [1], "TWO"), lambda: _update(model, wm_id, text="X"), lambda: _remove(model, wm_id),
                    model.command_manager.undo):
            with pytest.raises(WriteGateBusy):
                run()
    assert _list(model) == before and _depth(model) == (1, 0)
