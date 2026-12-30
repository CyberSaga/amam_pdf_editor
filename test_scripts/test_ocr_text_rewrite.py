"""OA-20261224-01 / -02: a recognised line can be rewritten where it is, never dragged; a page's OCR text can be cleared."""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

import fitz
import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from model import ocr_history, ocr_layer  # noqa: E402
from model.pdf_model import PDFModel  # noqa: E402
from test_scripts.test_ocr_history import failing_attach, hits, ocr, two_pages  # noqa: E402
from test_scripts.test_ocr_history_controller import app  # noqa: E402, F401

LINES = (("Helo wor(ld", 200.0), ("錯字 abc", 260.0))


def _open(tmp_path: Path, *, rotate: int = 0, crop: bool = False, unit: float = 1.0) -> PDFModel:
    path = tmp_path / "scan.pdf"
    with fitz.open() as doc:
        page = doc.new_page(width=500, height=600)
        page.insert_text((60, 500), "native line")
        if unit != 1.0:
            doc.xref_set_key(page.xref, "UserUnit", str(unit))
        if crop:
            page.set_cropbox(fitz.Rect(20, 30, 480, 580))
        page.set_rotation(rotate)
        doc.save(path)
    model = PDFModel()
    model.open_pdf(str(path))
    spans = [SimpleNamespace(bbox=(80, y, 300, y + 20), text=text, confidence=1.0) for text, y in LINES]
    assert model.apply_ocr_spans(1, spans) == 2
    return model


def _at(model: PDFModel, y: float = 210.0):
    return model.ocr_text_at(1, fitz.Point(120, y))


def _layer(model: PDFModel) -> ocr_layer.OcrLayer:
    layer = ocr_history.page_layer(model, 0)
    assert layer is not None
    return layer


PAGES = [{}, {"rotate": 90}, {"rotate": 180}, {"rotate": 270}, {"crop": True, "rotate": 90}, {"unit": 2.0}, {"unit": 2.0, "rotate": 270}]


@pytest.mark.parametrize("page", PAGES, ids=str)
def test_a_rewritten_line_stays_where_it_is(tmp_path, page):
    """Writing the old text again gives the old operators: place, size and direction are kept exactly."""
    model = _open(tmp_path, **page)
    try:
        first = _layer(model)
        assert [_at(model, y + 10).text for _t, y in LINES] == [t for t, _y in LINES]
        assert _at(model, 400) is None
        look = model.doc[0].get_pixmap().samples
        place = model.doc[0].search_for("Helo")[0] * model.doc[0].rotation_matrix
        assert model.rewrite_ocr_text(_at(model), "Hello world") is True
        assert _at(model).text == "Hello world" and _at(model, 270).text == "錯字 abc"
        assert hits(model, 1, "Hello world") == 1 and hits(model, 1, "Helo") == 0
        found = model.doc[0].search_for("Hello world")[0] * model.doc[0].rotation_matrix
        assert max(abs(a - b) for a, b in zip((found.x0, found.y0, found.y1), (place.x0, place.y0, place.y1))) < 0.01
        assert model.doc[0].get_pixmap().samples == look
        assert model.rewrite_ocr_text(_at(model), LINES[0][0]) is True
        assert [s.ops for s in _layer(model).spans] == [s.ops for s in first.spans]
    finally:
        model.close()


@pytest.mark.parametrize("text", ["正確的字 Ω я é (x) \\ 100%", "日本のかな", "한국어"])
def test_every_script_is_found_again_after_a_save(tmp_path, text):
    model = _open(tmp_path)
    try:
        assert model.rewrite_ocr_text(_at(model), text) is True
        out = tmp_path / "out.pdf"
        model.save_as(str(out))
        with fitz.open(str(out)) as saved:
            assert text.replace(" ", "") in saved[0].get_text().replace(" ", "").replace("\n", "")
            assert "Helo" not in saved[0].get_text()
            streams = [saved.xref_stream(x) or b"" for x in range(1, saved.xref_length()) if saved.xref_is_stream(x)]
            assert not any(b"Helo".hex().encode() in s or b"Helo" in s for s in streams)  # not readable in the file either
        assert _at(model).text == text
    finally:
        model.close()
    again = PDFModel()  # the text of an earlier session can be rewritten too
    try:
        again.open_pdf(str(tmp_path / "out.pdf"))
        assert again.ocr_text_at(1, fitz.Point(120, 210)).text == text
        assert again.rewrite_ocr_text(again.ocr_text_at(1, fitz.Point(120, 210)), "third") is True
        assert hits(again, 1, "third") == 1
    finally:
        again.close()


@pytest.mark.parametrize("text", ["王𠀋明", "ok 😀", "שלום 𐤀"])
def test_a_character_no_font_has_is_named_and_nothing_changes(tmp_path, text):
    model = _open(tmp_path)
    try:
        before = _layer(model)
        with pytest.raises(ocr_layer.OcrTextNotWritable) as refused:
            model.rewrite_ocr_text(_at(model), text)
        assert text[-1] in refused.value.args[0] or "𠀋" in refused.value.args[0]
        assert _layer(model) == before
    finally:
        model.close()


def test_only_the_characters_no_font_has_are_named_and_a_soft_hyphen_is_dropped(tmp_path):
    model = _open(tmp_path)
    try:
        with pytest.raises(ocr_layer.OcrTextNotWritable) as refused:
            model.rewrite_ocr_text(_at(model), "Ω 😀")
        assert refused.value.args[0] == "😀"
        assert model.rewrite_ocr_text(_at(model), "co\u00adoperate") is True
        assert _at(model).text == "cooperate"
    finally:
        model.close()


def test_the_line_area_does_not_keep_the_size_of_an_earlier_long_text(tmp_path):
    model = _open(tmp_path)
    try:
        first = fitz.Rect(_layer(model).spans[0].rect)
        assert model.rewrite_ocr_text(_at(model), "long " * 30) is True
        assert fitz.Rect(_layer(model).spans[0].rect).x1 > first.x1 + 100
        assert model.rewrite_ocr_text(_at(model), "short") is True
        assert fitz.Rect(_layer(model).spans[0].rect).x1 <= first.x1 + 0.01
        out = tmp_path / "out.pdf"
        model.save_as(str(out))  # and the recognised area is read back from the file
        with fitz.open(str(out)) as saved:
            read = ocr_layer.read(saved, saved.page_xref(0))
            assert read is not None
            assert read.spans[0].area == _layer(model).spans[0].area is not None
    finally:
        model.close()


def test_an_empty_text_removes_the_line_and_the_last_one_the_layer(tmp_path):
    model = _open(tmp_path)
    try:
        assert model.rewrite_ocr_text(_at(model), "  ") is True
        assert _at(model) is None and model.has_ocr_layer(1)
        assert model.rewrite_ocr_text(_at(model, 270), "") is True
        assert not model.has_ocr_layer(1) and "native line" in model.doc[0].get_text()
    finally:
        model.close()


def test_a_stale_hit_and_an_unchanged_text_change_nothing(tmp_path):
    model = _open(tmp_path)
    try:
        hit, edits = _at(model), model.edit_count
        assert model.rewrite_ocr_text(hit, hit.text) is False
        assert model.edit_count == edits
        assert model.rewrite_ocr_text(hit, "one") is True
        assert model.rewrite_ocr_text(hit, "two") is False  # the page's text is another one by now
        assert _at(model).text == "one"
    finally:
        model.close()


def test_a_failed_rewrite_leaves_page_text_and_index(tmp_path, monkeypatch):
    model = _open(tmp_path)
    try:
        before = _layer(model)
        with monkeypatch.context() as patch:
            failing_attach(patch, lambda n: n == 1)
            with pytest.raises(Exception):  # noqa: B017
                model.rewrite_ocr_text(_at(model), "new")
        assert _layer(model) == before and hits(model, 1, "Helo") == 1 and not model.session_damaged
    finally:
        model.close()


def test_a_redaction_over_a_rewritten_line_still_removes_it(tmp_path):
    model = _open(tmp_path)
    try:
        assert model.rewrite_ocr_text(_at(model), "x") is True
        left = _layer(model).without([ocr_layer.to_user(fitz.Rect(250, 205, 260, 210), ocr_layer.user_space(model.doc[0]))])
        assert left is not None and [s.text for s in left.spans] == ["錯字 abc"]
    finally:
        model.close()


# ------------------------------------------------------------------ the window


def _window(app, monkeypatch, *, typed: str | None):  # noqa: F811
    import view.pdf_view as view_module

    asked: list[str] = []

    def get_text(_parent, _title, _label, _echo, old):
        asked.append(old)
        return (typed or "", typed is not None)

    monkeypatch.setattr(view_module.QInputDialog, "getText", get_text)
    toasts: list[str] = []
    monkeypatch.setattr(app.view, "_show_toast", lambda text, **_k: toasts.append(text))
    return asked, toasts


def test_a_press_on_ocr_text_in_edit_mode_opens_the_dialog_and_no_editor(app, monkeypatch, qapp):  # noqa: F811
    from PySide6.QtCore import QPoint, Qt
    from PySide6.QtTest import QTest

    asked, toasts = _window(app, monkeypatch, typed="Corrected")
    ocr(app.model, 1, "FirstScan")
    app.model.ensure_page_index_built(1)
    app.view.resize(900, 1000)
    app.view.show()
    app.view.set_mode("edit_text")
    layer = _layer(app.model)
    area = fitz.Rect(layer.spans[0].rect) * ~ocr_layer.user_space(app.model.doc[0])
    scale = app.view._render_scale if getattr(app.view, "_render_scale", 0) else app.view.scale
    top = app.view.page_y_positions[0] if app.view.page_y_positions else 0.0
    left = app.view.page_items[0].pos().x() if app.view.page_items else 0.0
    from PySide6.QtCore import QPointF

    scene = QPointF(left + (area.x0 + 5) * scale, top + (area.y0 + area.y1) / 2 * scale)
    app.view.graphics_view.centerOn(scene)
    spot: QPoint = app.view.graphics_view.mapFromScene(scene)
    QTest.mousePress(app.view.graphics_view.viewport(), Qt.LeftButton, Qt.NoModifier, spot)
    assert app.view.text_editor is None and not app.view._drag_pending
    QTest.mouseRelease(app.view.graphics_view.viewport(), Qt.LeftButton, Qt.NoModifier, spot)
    for _turn in range(1000):
        if toasts:
            break
        QTest.qWait(10)
    assert asked == ["FirstScan"] and toasts == ["已改寫 OCR 文字"]
    assert hits(app.model, 1, "Corrected") == 1 and hits(app.model, 1, "FirstScan") == 0
    assert app.model.command_manager.undo_count == 0 and app.model.session_has_unsaved_changes(app.model.get_active_session_id())


@pytest.mark.parametrize("width", [1200, 420])
def test_a_vector_message_is_one_line_when_it_fits_and_stays_inside_when_not(app, width):  # noqa: F811
    app.view.resize(1500, 900)
    app.view.show()
    app.view.current_mode = "vector"
    viewport = app.view.graphics_view.viewport()
    viewport.resize(width, 600)
    app.view._show_toast("已選取 3 條重合或鄰近的平行線，按 Delete 刪除｜再按 Shift+O 可往外擴大" * (1 if width > 1000 else 2))
    toast = app.view._vector_toast_label
    assert toast.wordWrap() is (width < 1000)
    assert 0 <= toast.x() and toast.x() + toast.width() <= width and toast.width() > min(300, width - 20)
    app.view.current_mode = "browse"


def test_an_ocr_message_waits_for_the_transaction_that_holds_the_document(app, monkeypatch):  # noqa: F811
    from PySide6.QtTest import QTest

    said: list[int] = []
    lease = app.model.write_gate.begin("vector_delete")
    app.controller._ocr_coordinator._later(lambda: said.append(1))
    QTest.qWait(50)  # not-yet check: the document is held, so nothing may be said
    assert said == []
    lease.release()
    for _turn in range(1000):
        if said:
            break
        QTest.qWait(10)
    assert said == [1]


def test_text_of_the_page_wins_over_ocr_text_on_the_same_spot(app, monkeypatch):  # noqa: F811
    asked, _toasts = _window(app, monkeypatch, typed="never")
    app.model.ensure_page_index_built(1)
    native = app.model.get_text_info_at_point(1, fitz.Point(76, 139))
    assert native is not None
    spot = fitz.Rect(native.target_bbox)
    app.model.apply_ocr_spans(1, [SimpleNamespace(bbox=tuple(spot), text="over it", confidence=1.0)])
    assert app.model.ocr_text_at(1, fitz.Point(76, 139)) is not None
    assert app.controller.lookup_text_at_point(1, fitz.Point(76, 139), allow_fallback=True)
    assert asked == []


def test_cancelling_the_dialog_changes_nothing(app, monkeypatch):  # noqa: F811
    asked, toasts = _window(app, monkeypatch, typed=None)
    ocr(app.model, 1, "FirstScan")
    app.view._ask_ocr_rewrite(app.model.ocr_text_at(1, fitz.Rect(_shown(app)).tl + (3, 3)))
    assert asked == ["FirstScan"] and toasts == [] and hits(app.model, 1, "FirstScan") == 1


def _shown(app):  # noqa: F811
    return fitz.Rect(_layer(app.model).spans[0].rect) * ~ocr_layer.user_space(app.model.doc[0])


def _menu(app, monkeypatch, point=None) -> dict[str, object]:  # noqa: F811
    import view.pdf_view as view_module

    seen: dict[str, object] = {}

    class Menu(view_module.QMenu):
        def exec_(self, *_a):
            seen.update({a.text(): a for a in self.actions()})
            seen["menu"] = self

    monkeypatch.setattr(view_module, "QMenu", Menu)
    if point is not None:
        monkeypatch.setattr(app.view, "_scene_pos_to_page_and_doc_point", lambda _pos: (0, point))
    from PySide6.QtCore import QPoint

    app.view._show_context_menu(QPoint(10, 10))
    return seen


@pytest.mark.parametrize("confirmed", [True, False])
def test_the_page_menu_clears_the_ocr_text_after_a_question(app, monkeypatch, confirmed):  # noqa: F811
    import view.pdf_view as view_module

    _asked, toasts = _window(app, monkeypatch, typed=None)
    assert "清除此頁 OCR 文字" not in _menu(app, monkeypatch)  # nothing to clear: not offered
    ocr(app.model, 1, "FirstScan")
    questions: list[str] = []

    def question(_parent, _title, text, *_a):
        questions.append(text)
        return view_module.QMessageBox.Yes if confirmed else view_module.QMessageBox.No

    monkeypatch.setattr(view_module.QMessageBox, "question", question)
    menu = _menu(app, monkeypatch, _shown(app).tl + (3, 3))
    assert "改寫 OCR 文字…" in menu
    menu["清除此頁 OCR 文字"].trigger()
    assert len(questions) == 1 and "無法用 Ctrl+Z 復原" in questions[0]
    assert app.model.has_ocr_layer(1) is not confirmed
    assert toasts == (["已清除第 1 頁的 OCR 文字"] if confirmed else [])
    if confirmed:
        app.model.save_as(app.path)
        with fitz.open(app.path) as saved:
            assert "FirstScan" not in saved[0].get_text()


def test_two_pages_only_the_named_one_is_cleared(tmp_path):
    model = PDFModel()
    try:
        model.open_pdf(two_pages(tmp_path))
        ocr(model, 1, "FirstScan")
        ocr(model, 2, "SecondScan")
        assert model.clear_ocr_layer(2) is True
        assert model.has_ocr_layer(1) and not model.has_ocr_layer(2) and not model.has_ocr_layer(3)
    finally:
        model.close()
