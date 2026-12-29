"""The two explicit paragraph actions in the real window (flag on):
「推開下方段落」 and 「行距」."""
from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import fitz
import pytest

from test_scripts.a2_paragraph_fixtures import index_of  # noqa: E402
from model.pdf_model import PDFModel
from model.text_commit import tier2r
from model.text_commit.dto import TextCommitSettings
from test_scripts import a2_paragraph_fixtures as fx
from test_scripts.a2_retypeset_harness import _streams, _wait


@contextmanager
def _window(tmp_path: Path, monkeypatch, *, grouping: bool = True) -> Iterator[tuple]:
    from controller.pdf_controller import PDFController
    from test_scripts.qt_teardown import dispose_pdf_view
    from view.pdf_view import PDFView

    said: list[str] = []
    monkeypatch.setattr("controller.pdf_controller.show_error", lambda _v, text, *a, **k: said.append(text))
    path = tmp_path / "gui.pdf"
    with fx.build(fx.list_page(), "acrobat") as doc:
        doc.save(str(path))
    model = PDFModel(text_commit_settings=TextCommitSettings(preview="plan", paragraph_grouping=grouping))
    view = PDFView()
    monkeypatch.setattr(view, "_show_toast", lambda text, *a, **k: said.append(text))
    controller = PDFController(model, view)
    view.controller = controller
    controller.activate()
    try:
        view.resize(1200, 900)
        view.show()
        controller.open_pdf(str(path))
        assert _wait(lambda: model.doc is not None)
        view.set_mode("edit_text")
        combo = view.text_target_mode_combo
        combo.setCurrentIndex(combo.findData("paragraph"))
        model.ensure_page_index_built(1)
        _wait(lambda: False, 0.4)
        yield model, view, said
    finally:
        dispose_pdf_view(view, controller, model)


def _paragraph(model: PDFModel, starts: str):
    (found,) = [p for p in index_of(model).get_paragraphs(0) if p.text.startswith(starts)]
    return found


def _click(model: PDFModel, view, starts: str):
    from PySide6.QtCore import QPointF, Qt
    from PySide6.QtTest import QTest

    box, scale = fitz.Rect(_paragraph(model, starts).bbox), view._render_scale or 1.0
    at = QPointF(
        view._page_scene_x(0) + (box.x0 + box.x1) / 2 * scale,
        view._page_scene_y(0) + (box.y0 + 5) * scale,
    )
    view.graphics_view.centerOn(at)
    _wait(lambda: False, 0.1)
    QTest.mouseClick(
        view.graphics_view.viewport(), Qt.LeftButton, Qt.NoModifier, view.graphics_view.mapFromScene(at)
    )
    assert _wait(lambda: view.text_editor is not None)
    return view.text_editor.widget()


def _tops(model: PDFModel) -> dict[str, float]:
    return {p.text[:2]: round(p.bbox.y0, 1) for p in index_of(model).get_paragraphs(0)}


def test_making_room_is_offered_and_done_only_when_asked(qapp, tmp_path, monkeypatch) -> None:
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest

    from view.pdf_view import TextEditFinalizeReason

    with _window(tmp_path, monkeypatch) as (model, view, said):
        editor = _click(model, view, "1.")
        text, before, tops = editor.toPlainText(), _streams(model), _tops(model)
        wanted = text.replace("設計送審", fx.GROW)
        assert view.text_shift_btn.isHidden()
        editor.setPlainText(wanted)
        assert _wait(lambda: not view.text_shift_btn.isHidden()), editor.plan_rejection_reason()
        assert editor.plan_rejection_reason() == "reflow_does_not_fit"
        assert "放不下" in view.text_plan_status_label.text()
        assert view.text_rebuild_btn.isHidden() and not view.text_apply_btn.isEnabled()
        # neither the offer nor clicking away moves anything
        view._finalize_text_edit(TextEditFinalizeReason.CLICK_AWAY)
        assert _streams(model) == before and view.text_editor is not None
        # an older offer does not outlive the text it was made for
        editor.setPlainText(text.replace("設計送審", "設計檢查送審"))
        _wait(lambda: tier2r.is_token(editor.current_plan_token()))
        assert view.text_shift_btn.isHidden() and view._ensure_text_edit_manager().request_shift() is None
        editor.setPlainText(wanted)
        assert _wait(lambda: not view.text_shift_btn.isHidden())
        QTest.mouseClick(view.text_shift_btn, Qt.LeftButton)
        assert _wait(lambda: view.text_editor is None), said
        after = _tops(model)
        assert wanted in [p.text for p in index_of(model).get_paragraphs(0)]
        assert after["1."] == tops["1."] and after["六、"] == tops["六、"]
        assert after["2."] - tops["2."] == pytest.approx(after["七、"] - tops["七、"], abs=0.11)
        assert after["2."] > tops["2."] + 15
        assert model.command_manager.undo() is True and _streams(model) == before


def test_line_spacing_from_the_text_card(qapp, tmp_path, monkeypatch) -> None:
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest

    with _window(tmp_path, monkeypatch) as (model, view, said):
        row = view.line_spacing_row
        assert row.isHidden()
        editor = _click(model, view, "1.")
        assert not row.isHidden() and row.combo.currentText() == "1.22 倍"
        assert not row.connected_cb.isHidden() and not row.apply_btn.isEnabled()
        # typed text comes first
        original = editor.toPlainText()
        row.combo.setEditText("1")
        assert row.apply_btn.isEnabled()
        editor.setPlainText(original + "一")
        _wait(lambda: not row.apply_btn.isEnabled(), 5)
        assert not row.apply_btn.isEnabled()
        editor.setPlainText(original)
        assert _wait(lambda: row.apply_btn.isEnabled())
        row.combo.setEditText("九")
        assert not row.apply_btn.isEnabled()
        # tighter, the next item follows
        before, tops = _streams(model), _tops(model)
        row.combo.setEditText("1 倍")
        row.connected_cb.setChecked(True)
        QTest.mouseClick(row.apply_btn, Qt.LeftButton)
        assert _wait(lambda: _streams(model) != before), said
        after = _tops(model)
        assert view.text_editor is None and row.isHidden()
        assert after["1."] == tops["1."] and after["2."] < tops["2."] - 8
        assert after["七、"] == tops["七、"]
        assert model.command_manager.undo() is True and _streams(model) == before
        # no room: said in words, nothing changed
        _click(model, view, "1.")
        row.combo.setEditText("2")
        QTest.mouseClick(row.apply_btn, Qt.LeftButton)
        assert _wait(lambda: any("行距放不下" in text for text in said)), said
        assert _streams(model) == before


def test_neither_action_shows_with_the_flag_off(qapp, tmp_path, monkeypatch) -> None:
    with _window(tmp_path, monkeypatch, grouping=False) as (model, view, _said):
        starts = index_of(model).get_paragraphs(0)[0].text[:2]
        editor = _click(model, view, starts)
        editor.setPlainText(editor.toPlainText() + fx.GROW)
        _wait(lambda: editor.plan_rejection_reason() is not None, 5)
        assert view.line_spacing_row.isHidden() and view.text_shift_btn.isHidden()
