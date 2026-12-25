"""A4 through the real controller and window: closing, moving and quitting tabs with OCR text (the sequences U2's fuzzer
found, U2-1 / U2-2 / U2-3), the preview and commit of a text edit on an OCR page, the cross-page move, and a search."""

from __future__ import annotations

import dataclasses
import sys
from pathlib import Path
from types import SimpleNamespace

import fitz
import pytest
from PySide6.QtCore import QPoint
from PySide6.QtTest import QTest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import controller.pdf_controller as controller_module  # noqa: E402
from controller.pdf_controller import PDFController  # noqa: E402
from model import ocr_layer  # noqa: E402
from model.edit_commands import EditTextResult  # noqa: E402
from model.edit_requests import EditTextRequest  # noqa: E402
from model.object_requests import DeleteObjectRequest, InsertImageObjectRequest  # noqa: E402
from model.pdf_model import PDFModel  # noqa: E402
from model.text_commit.dto import CommitTier, TextCommitSettings  # noqa: E402
from test_scripts.test_ocr_history import assert_ocr, hits, native_bytes, ocr, two_pages  # noqa: E402
from view.pdf_view import PDFView  # noqa: E402


@pytest.fixture
def app(qapp, tmp_path, monkeypatch):
    model = PDFModel(text_commit_settings=TextCommitSettings(engine="tiered", max_tier=1))
    view = PDFView()
    controller = PDFController(model, view)
    view.controller = controller
    controller.activate()
    path = two_pages(tmp_path)
    # Exercise the real save path without opening a native dialog on the offscreen platform.
    monkeypatch.setattr(controller_module.QFileDialog, "getSaveFileName", lambda *_a, **_kw: (str(path), "PDF (*.pdf)"))
    controller.open_pdf(path)
    yield SimpleNamespace(model=model, view=view, controller=controller, path=path, tmp=tmp_path)
    # The close prompt is exercised by the test, never by cleanup of a dirty session.
    from test_scripts.qt_teardown import dispose_pdf_view

    dispose_pdf_view(view, controller, model)


def answer(monkeypatch, choice: str | None) -> list[str]:
    """The close prompt answers ``choice``; the texts it showed are returned."""
    shown: list[str] = []

    class Box:
        AcceptRole = DestructiveRole = RejectRole = Warning = 0

        def __init__(self, *_a) -> None:
            self.buttons: dict[str, object] = {}

        def addButton(self, text, _role):
            return self.buttons.setdefault(text, object())

        def setText(self, text) -> None:
            shown.append(text)

        def __getattr__(self, _name):
            return lambda *_a, **_k: None

        def clickedButton(self):
            return self.buttons[choice]

    monkeypatch.setattr(controller_module, "QMessageBox", Box)
    monkeypatch.setattr(PDFController, "_attach_yes_no_shortcuts", lambda *_a, **_k: None)
    return shown


def edit_through_controller(app, new_text: str) -> None:
    app.model.ensure_page_index_built(1)
    hit = app.model.get_text_info_at_point(1, fitz.Point(76, 139))
    app.controller.edit_text(
        EditTextRequest(
            page=1, rect=fitz.Rect(hit.target_bbox), new_text=new_text, font=hit.font, size=hit.size, color=hit.color,
            original_text=hit.target_text, target_span_id=hit.target_span_id, target_mode="run", source_ref=hit.source_ref,
        )
    )  # fmt: skip


# ------------------------------------------------------------------ U2-1: close


def test_closing_a_tab_whose_only_change_is_ocr_asks_and_saves_the_text(app, monkeypatch):
    shown = answer(monkeypatch, "儲存後關閉")
    ocr(app.model, 1, "FirstScan")
    app.controller.on_tab_close_requested(0)
    assert len(shown) == 1 and "未儲存" in shown[0]
    assert not app.model.session_ids
    with fitz.open(app.path) as saved:
        assert "FirstScan" in saved[0].get_text()


def test_cancelling_that_prompt_keeps_the_tab_and_the_text(app, monkeypatch):
    shown = answer(monkeypatch, "取消")
    ocr(app.model, 1, "FirstScan")
    app.controller.on_tab_close_requested(0)
    assert shown and len(app.model.session_ids) == 1
    assert_ocr(app.model, {1: "FirstScan"})


def test_saved_ocr_closes_without_a_question(app, monkeypatch):
    shown = answer(monkeypatch, "取消")
    ocr(app.model, 1, "FirstScan")
    app.model.save_as(app.path)
    app.controller.on_tab_close_requested(0)
    assert shown == [] and not app.model.session_ids


# ------------------------------------------------------------------ U2-2: edit, OCR, undo


@pytest.mark.parametrize("text, tier", [("lll", CommitTier.TIER0_LOSSLESS_STREAM_PATCH), ("MMM", CommitTier.TIER1_REBUILD_WITH_VALIDATED_FACE)])
def test_an_edit_before_the_ocr_of_its_page_can_be_undone_and_redone(app, text, tier):
    base = native_bytes(app.model, 1)
    edit_through_controller(app, text)
    assert app.model.last_commit_outcome.tier is tier
    after = native_bytes(app.model, 1)
    ocr(app.model, 1, "FirstScan")
    app.controller.undo()
    assert native_bytes(app.model, 1) == base and not app.model.command_manager.can_undo()
    assert_ocr(app.model, {1: "FirstScan"})
    app.controller.redo()
    assert native_bytes(app.model, 1) == after
    assert_ocr(app.model, {1: "FirstScan"})


# ------------------------------------------------------------------ U2-3: move the tab to another window


def test_a_delete_whose_ocr_cannot_go_back_tells_the_user_and_changes_nothing(app, monkeypatch):
    picture = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 8, 8))
    picture.clear_with(0)
    app.controller.add_image_object(InsertImageObjectRequest(1, fitz.Rect(300, 400, 360, 460), picture.tobytes("png")))
    ocr(app.model, 1, "FirstScan")
    app.model.save_as(app.path)
    info = app.model.get_object_info_at_point(1, fitz.Point(330, 430))
    request = DeleteObjectRequest(info.object_id, info.object_kind, 1)
    shown: list[str] = []
    monkeypatch.setattr(controller_module, "show_error", lambda _view, text: shown.append(text))
    history, look = app.model.command_manager, app.model.doc[0].get_pixmap(dpi=60).samples
    count = history.undo_count
    real, failed = ocr_layer.attach, []

    def attach(*args, **kwargs):
        if not failed:
            failed.append(1)
            raise RuntimeError("no room")
        return real(*args, **kwargs)

    monkeypatch.setattr(ocr_layer, "attach", attach)
    app.controller.delete_object(request)
    assert failed and len(shown) == 1 and "無法刪除" in shown[0] and "文件沒有被改動" in shown[0]
    assert app.model.doc[0].get_pixmap(dpi=60).samples == look and history.undo_count == count
    assert not app.model.session_has_unsaved_changes(app.model.get_active_session_id())
    app.controller.delete_object(request)
    assert len(shown) == 1 and history.undo_count == count + 1
    app.controller.undo()
    assert app.model.doc[0].get_pixmap(dpi=60).samples == look
    assert_ocr(app.model, {1: "FirstScan"})


def test_a_tab_moved_with_unsaved_ocr_asks_in_its_new_window(app, monkeypatch, qapp):
    ocr(app.model, 1, "FirstScan")
    sent = []
    app.controller.set_session_handoff_callback(lambda payload, _pos: sent.append(payload) or True)
    app.controller.detach_document_session(app.model.get_active_session_id(), QPoint(100, 100))
    assert not app.model.session_ids and sent[0].dirty
    assert app.controller.adopt_transferred_session(sent[0]) is True
    assert_ocr(app.model, {1: "FirstScan"})
    shown = answer(monkeypatch, "儲存後關閉")
    app.controller.on_tab_close_requested(0)
    assert len(shown) == 1
    with fitz.open(app.path) as saved:
        assert "FirstScan" in saved[0].get_text()


def test_a_tab_moved_after_the_save_is_clean_once_the_session_answers_for_itself(app, monkeypatch):
    """``SessionTransferPayload.from_model`` also counts ``edit_count`` / ``pending_edits`` (U2-3, fixed by U2).  A4's
    part: the session's own answer is right with OCR in the file, on both sides of the move."""
    ocr(app.model, 1, "FirstScan")
    edit_through_controller(app, "lll")
    app.model.save_as(app.path)
    sid = app.model.get_active_session_id()
    own_answer = app.model.session_has_unsaved_changes(sid)
    assert own_answer is False
    sent = []
    app.controller.set_session_handoff_callback(lambda payload, _pos: sent.append(payload) or True)
    app.controller.detach_document_session(sid, QPoint(100, 100))
    assert app.controller.adopt_transferred_session(dataclasses.replace(sent[0], dirty=own_answer)) is True
    shown = answer(monkeypatch, "取消")
    app.controller.on_tab_close_requested(0)
    assert shown == [] and not app.model.session_ids


# ------------------------------------------------------------------ preview and commit on an OCR page


def test_the_preview_token_of_an_ocr_page_commits(app):
    model, controller = app.model, app.controller
    ocr(model, 1, "FirstScan")
    model.ensure_page_index_built(1)
    hit = model.get_text_info_at_point(1, fitz.Point(76, 139))
    results: list[dict] = []
    app.view.apply_text_edit_plan_preview = lambda **kwargs: results.append(kwargs)
    controller.on_text_edit_plan_preview_request(
        {
            "session_key": "k",
            "page_idx": 0,
            "generation": 1,
            "document_session_id": model.get_active_session_id(),
            "replacement_text": "lll",
            "clip_rect": tuple(hit.target_bbox),
            "render_scale": 1.0,
            "rect": tuple(hit.target_bbox),
            "original_text": hit.target_text,
            "target_span_id": hit.target_span_id,
            "target_mode": "run",
            "source_ref": hit.source_ref,
        }
    )
    for _ in range(200):
        if results:
            break
        QTest.qWait(20)
    assert results and results[0].get("plan_token"), results
    ocr(model, 1, "NewScan")  # a recognition that lands while the editor is open does not spoil the preview
    result = model.edit_text(
        1, fitz.Rect(hit.target_bbox), "lll", font=hit.font, size=hit.size, color=hit.color,
        original_text=hit.target_text, target_span_id=hit.target_span_id, target_mode="run",
        plan_token=results[0]["plan_token"], source_ref=hit.source_ref, requires_preview_token=True,
    )  # fmt: skip
    assert result is EditTextResult.SUCCESS, (result, model.last_commit_outcome)
    assert b"(lll)" in native_bytes(model, 1)
    assert_ocr(model, {1: "NewScan"}, gone=("FirstScan",))


# ------------------------------------------------------------------ cross-page move, rendering, search


def test_a_cross_page_move_keeps_the_ocr_of_both_pages(app, monkeypatch):
    model, controller = app.model, app.controller
    monkeypatch.setattr(controller, "_confirm_legacy_fallback", lambda *_a, **_k: True)
    ocr(model, 1, "FirstScan")
    ocr(model, 2, "SecondScan")
    model.ensure_page_index_built(1)
    hit = model.get_text_info_at_point(1, fitz.Point(76, 139))
    controller.move_text_across_pages(
        1, fitz.Rect(hit.target_bbox), 2, fitz.Rect(72, 500, 300, 530), "iii", hit.font, hit.size, hit.color,
        original_text=hit.target_text, target_span_id=hit.target_span_id, target_mode="run", allow_rebuild=True,
    )  # fmt: skip
    assert hits(model, 1, "iii") == 0 and hits(model, 2, "iii") == 2
    assert_ocr(model, {1: "FirstScan", 2: "SecondScan"})
    ocr(model, 2, "SecondAgain")
    controller.undo()
    assert hits(model, 1, "iii") == 1 and hits(model, 2, "iii") == 1
    assert_ocr(model, {1: "FirstScan", 2: "SecondAgain"}, gone=("SecondScan",))


def test_the_ocr_layer_draws_nothing_and_is_found_by_the_search(app):
    model = app.model
    before = model.doc[0].get_pixmap(dpi=100).samples
    ocr(model, 1, "FirstScan")
    assert model.doc[0].get_pixmap(dpi=100).samples == before
    found = model.tools.search.search_text("FirstScan")
    assert [row[0] for row in found] == [1]
