from __future__ import annotations

import sys
import time
from pathlib import Path

import fitz
import pytest
import shiboken6
from PySide6.QtCore import QCoreApplication, QEvent, QObject, QSize, Qt, QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLabel, QLineEdit, QTabBar, QToolButton

from controller.pdf_controller import PDFController
from model.pdf_model import PDFModel
from test_scripts.qt_teardown import dispose_pdf_view
from view.pdf_view import PDFView


def _pump_events(ms: int = 180) -> None:
    app = QApplication.instance()
    assert app is not None
    deadline = time.time() + ms / 1000.0
    while time.time() < deadline:
        app.processEvents()
        time.sleep(0.01)


def test_small_shell_collapses_sidebars_and_preserves_canvas(qapp) -> None:
    view = PDFView(defer_heavy_panels=True)
    try:
        view.show()
        view.resize(1280, 800)
        _pump_events()
        assert view.left_sidebar_widget.isVisible()
        assert view.right_sidebar.isVisible()

        view.resize(720, 520)
        _pump_events()

        assert view.minimumSize() == QSize(480, 360)
        assert view.size().width() == 720
        assert view.size().height() == 520
        assert not view.left_sidebar_widget.isVisible()
        assert not view.right_sidebar.isVisible()
        viewport = view.graphics_view.viewport().size()
        assert viewport.width() >= 360
        assert viewport.height() >= 300
    finally:
        view.close()
        qapp.processEvents()


def test_shell_shrinks_to_480_by_360_in_both_directions(qapp) -> None:
    """to_Update line 9: the window shrinks further, both axes at once (a
    corner drag), and the ribbon's right-hand group stays inside it."""
    view = PDFView(defer_heavy_panels=True)
    try:
        view.show()
        view.resize(1280, 800)
        _pump_events()

        view.resize(480, 360)
        _pump_events()

        assert view.size() == QSize(480, 360)
        assert view.minimumSizeHint().width() <= 480
        assert view.minimumSizeHint().height() <= 360
        viewport = view.graphics_view.viewport().size()
        assert viewport.width() >= 300
        assert viewport.height() >= 150
        for widget in (view.page_number_input, view.zoom_combo, view.fit_view_btn, view.fullscreen_quick_btn):
            right_edge = widget.mapTo(view, widget.rect().topRight()).x()
            assert widget.isVisible() and right_edge < view.width(), type(widget).__name__

        view.resize(1280, 800)
        _pump_events()
        assert view.fit_view_btn.text() == "適應畫面"
        assert view.toolbar_right.isVisible()
    finally:
        view.close()
        qapp.processEvents()


def test_restoring_shell_width_restores_previously_visible_sidebars(qapp) -> None:
    view = PDFView(defer_heavy_panels=True)
    try:
        view.show()
        view.resize(1280, 800)
        _pump_events()
        view.resize(720, 520)
        _pump_events()
        assert not view.left_sidebar_widget.isVisible()
        assert not view.right_sidebar.isVisible()

        view.resize(1280, 800)
        _pump_events()

        assert view.left_sidebar_widget.isVisible()
        assert view.right_sidebar.isVisible()
        sizes = view.main_splitter.sizes()
        assert sizes[0] >= 200
        assert sizes[2] >= 240
    finally:
        view.close()
        qapp.processEvents()


def test_restoring_shell_width_does_not_revive_a_sidebar_dragged_to_zero(qapp) -> None:
    """Dragging a splitter handle to squeeze a sidebar to 0 width never calls
    hide() on the widget, so isVisible()/isHidden() alone can't tell the
    compact-collapse capture that the sidebar was effectively closed."""
    view = PDFView(defer_heavy_panels=True)
    try:
        view.show()
        view.resize(1280, 800)
        _pump_events()

        sizes = view.main_splitter.sizes()
        total = sum(sizes)
        view.main_splitter.setSizes([sizes[0], total - sizes[0], 0])
        _pump_events()
        assert view.right_sidebar.isVisible()  # dragged to 0 width, not hidden

        view.resize(720, 520)
        _pump_events()
        view.resize(1280, 800)
        _pump_events()

        assert view.left_sidebar_widget.isVisible()
        assert view.main_splitter.sizes()[2] == 0
    finally:
        view.close()
        qapp.processEvents()


def test_splitter_allows_sidebar_children_to_collapse(qapp) -> None:
    view = PDFView(defer_heavy_panels=True)
    try:
        assert view.main_splitter.childrenCollapsible() is True
        assert view.main_splitter.isCollapsible(0) is True
        assert view.main_splitter.isCollapsible(2) is True
    finally:
        view.close()
        qapp.processEvents()


def _tabs() -> list[dict[str, object]]:
    return [
        {"id": "session-a", "display_name": "Alpha.pdf", "path": "C:/docs/Alpha.pdf", "dirty": False},
        {"id": "session-b", "display_name": "Beta.pdf", "path": "C:/docs/Beta.pdf", "dirty": True},
    ]


def _close_button(view: PDFView, index: int) -> QToolButton:
    widget = view.document_tab_bar.tabButton(index, QTabBar.ButtonPosition.RightSide)
    assert isinstance(widget, QToolButton)
    return widget


def test_document_tabs_use_explicit_always_visible_close_buttons(qapp) -> None:
    view = PDFView(defer_heavy_panels=True)
    try:
        view.set_document_tabs(_tabs(), 0)
        first = _close_button(view, 0)
        second = _close_button(view, 1)

        assert view.document_tab_bar.tabsClosable() is False
        for button in (first, second):
            assert button.text() == "×"
            assert button.size() == QSize(20, 20)
            assert button.isVisibleTo(view.document_tab_bar)
            assert button.cursor().shape() == Qt.CursorShape.PointingHandCursor
        assert first.property("active") is True
        assert second.property("active") is False

        view.document_tab_bar.setCurrentIndex(1)
        _pump_events(40)
        assert first.property("active") is False
        assert second.property("active") is True
    finally:
        view.close()
        qapp.processEvents()


def test_document_tab_close_button_delegates_to_existing_close_signal(qapp) -> None:
    view = PDFView(defer_heavy_panels=True)
    emitted: list[int] = []
    view.sig_tab_close_requested.connect(emitted.append)
    try:
        view.set_document_tabs(_tabs(), 0)

        _close_button(view, 1).click()

        assert emitted == [1]
        assert view.document_tab_bar.count() == 2
    finally:
        view.close()
        qapp.processEvents()


def test_saved_tab_context_menu_emits_reveal_request_by_session_id(qapp) -> None:
    view = PDFView(defer_heavy_panels=True)
    emitted: list[str] = []
    view.sig_reveal_document_requested.connect(emitted.append)
    tabs = _tabs()
    tabs[0]["reveal_available"] = True
    try:
        view.set_document_tabs(tabs, 0)
        menu = view._build_document_tab_context_menu(0)
        action = next(action for action in menu.actions() if action.text() == "開啟檔案所在位置")

        assert action.isEnabled()
        action.trigger()
        assert emitted == ["session-a"]
    finally:
        view.close()
        qapp.processEvents()


def test_unsaved_or_missing_tab_disables_reveal_action(qapp) -> None:
    view = PDFView(defer_heavy_panels=True)
    tabs = _tabs()
    tabs[0]["reveal_available"] = False
    tabs[1]["path"] = None
    tabs[1]["reveal_available"] = False
    try:
        view.set_document_tabs(tabs, 0)
        for index in range(2):
            menu = view._build_document_tab_context_menu(index)
            action = next(action for action in menu.actions() if action.text() == "開啟檔案所在位置")
            assert not action.isEnabled()
    finally:
        view.close()
        qapp.processEvents()


def test_canvas_navigation_keys_emit_bounded_page_targets(qapp) -> None:
    view = PDFView(defer_heavy_panels=True)
    emitted: list[int] = []
    view.sig_page_changed.connect(emitted.append)
    try:
        view.show()
        view.total_pages = 5
        view.current_page = 2
        view.graphics_view.viewport().setFocus()

        QTest.keyClick(view.graphics_view.viewport(), Qt.Key_PageDown)
        QTest.keyClick(view.graphics_view.viewport(), Qt.Key_PageUp)
        QTest.keyClick(view.graphics_view.viewport(), Qt.Key_Home)
        QTest.keyClick(view.graphics_view.viewport(), Qt.Key_End)

        assert emitted == [3, 1, 0, 4]

        emitted.clear()
        view.current_page = 0
        QTest.keyClick(view.graphics_view.viewport(), Qt.Key_PageUp)
        QTest.keyClick(view.graphics_view.viewport(), Qt.Key_Home)
        view.current_page = 4
        QTest.keyClick(view.graphics_view.viewport(), Qt.Key_PageDown)
        QTest.keyClick(view.graphics_view.viewport(), Qt.Key_End)
        # PageUp/PageDown correctly no-op at the boundary they're already on,
        # but Home/End always re-emit even when the cached current_page already
        # matches the target (see test_home_end_always_reemit_even_when_cached_page_matches_target).
        assert emitted == [0, 4]
    finally:
        view.close()
        qapp.processEvents()


def test_home_end_always_reemit_even_when_cached_page_matches_target(qapp) -> None:
    """current_page is a viewport-center heuristic updated by _on_scroll_changed
    and can drift from the true scroll position (e.g. a short page under a tall
    continuous-mode viewport). Home/End must always force a re-scroll rather than
    trusting that cache, or a stale match silently drops the navigation."""
    view = PDFView(defer_heavy_panels=True)
    emitted: list[int] = []
    view.sig_page_changed.connect(emitted.append)
    try:
        view.show()
        view.total_pages = 5
        view.graphics_view.viewport().setFocus()

        view.current_page = 0
        QTest.keyClick(view.graphics_view.viewport(), Qt.Key_Home)
        assert emitted == [0]

        emitted.clear()
        view.current_page = 4
        QTest.keyClick(view.graphics_view.viewport(), Qt.Key_End)
        assert emitted == [4]
    finally:
        view.close()
        qapp.processEvents()


def test_page_navigation_keys_remain_owned_by_text_inputs(qapp) -> None:
    view = PDFView(defer_heavy_panels=True)
    emitted: list[int] = []
    view.sig_page_changed.connect(emitted.append)
    edit = QLineEdit(view)
    try:
        view.show()
        view.total_pages = 5
        view.current_page = 2
        edit.show()
        edit.setFocus()

        QTest.keyClick(edit, Qt.Key_Home)
        QTest.keyClick(edit, Qt.Key_End)
        QTest.keyClick(edit, Qt.Key_PageUp)
        QTest.keyClick(edit, Qt.Key_PageDown)

        assert emitted == []
    finally:
        view.close()
        qapp.processEvents()


def _view_with_undo(qapp) -> tuple[PDFView, list[str], list[int]]:
    """An active window on page 3 of 5 with one document step to undo."""
    view = PDFView(defer_heavy_panels=True)
    undone: list[str] = []
    jumps: list[int] = []
    view.sig_undo.connect(lambda: undone.append("undo"))
    view.sig_page_changed.connect(jumps.append)
    view.show()
    view.activateWindow()
    view.total_pages = 5
    view.current_page = 2
    view._update_page_counter()
    view.update_undo_redo_enabled(True, False)
    view.page_number_input.setFocus()
    _pump_events(60)
    assert qapp.focusWidget() is view.page_number_input
    return view, undone, jumps


def test_page_jump_returns_the_keyboard_so_ctrl_z_undoes_the_document(qapp) -> None:
    view, undone, jumps = _view_with_undo(qapp)
    try:
        box = view.page_number_input
        box.selectAll()
        QTest.keyClicks(box, "4")
        QTest.keyClick(box, Qt.Key_Return)
        assert jumps == [3]
        assert qapp.focusWidget() in (view.graphics_view, view.graphics_view.viewport())

        QTest.keyClick(qapp.focusWidget(), Qt.Key_Z, Qt.ControlModifier)
        assert undone == ["undo"]
    finally:
        dispose_pdf_view(view)


def test_ctrl_z_while_typing_a_page_number_undoes_the_typing_only(qapp) -> None:
    view, undone, jumps = _view_with_undo(qapp)
    try:
        box = view.page_number_input
        box.end(False)
        QTest.keyClicks(box, "9")
        assert box.text() == "39"
        QTest.keyClick(box, Qt.Key_Z, Qt.ControlModifier)
        assert box.text() == "3"
        assert undone == [] and jumps == []
        assert qapp.focusWidget() is box
    finally:
        dispose_pdf_view(view)


def test_refused_page_number_keeps_the_focus_in_the_box(qapp) -> None:
    view, _undone, jumps = _view_with_undo(qapp)
    try:
        box = view.page_number_input
        box.selectAll()
        QTest.keyClicks(box, "99")
        QTest.keyClick(box, Qt.Key_Return)
        assert jumps == []
        assert box.text() == "3"
        assert qapp.focusWidget() is box
    finally:
        dispose_pdf_view(view)


def test_right_toolbar_shows_undo_and_redo_at_every_full_width(qapp) -> None:
    """重做 used to fall into the overflow: the group was capped below its own size hint."""
    view = PDFView(defer_heavy_panels=True)

    def check(width: int) -> None:
        view.resize(width, 800)
        _pump_events(60)
        assert view.width() == width
        shown = {
            button.text(): button.isVisible()
            for button in view.toolbar_right.findChildren(QToolButton)
            if button.objectName() != "qt_toolbar_ext_button"
        }
        assert shown == {"復原": True, "重做": True}, width
        overflow = view.toolbar_right.findChild(QToolButton, "qt_toolbar_ext_button")
        assert overflow is None or not overflow.isVisible(), width
        assert view.toolbar_right.mapTo(view, view.toolbar_right.rect().topRight()).x() < view.width()

    try:
        view.show()
        for theme_id in ("alpine-snow", "ink-porcelain"):
            view.apply_theme(theme_id, persist=False)
            for width in (1920, 1280, 900):
                check(width)
            view.resize(480, 360)
            _pump_events(60)
            assert view.width() == 480 and not view.toolbar_right.isVisible()
            check(1280)
    finally:
        view.apply_theme("alpine-snow", persist=False)
        dispose_pdf_view(view)
        qapp.setStyleSheet("")


def test_every_ribbon_action_has_an_icon(qapp) -> None:
    view = PDFView(defer_heavy_panels=True)
    try:
        actions = [action for toolbar in view._collect_toolbars() for action in toolbar.actions() if action.text()]
        assert {"編輯向量物件", "標記線", "文件資訊"} <= {action.text() for action in actions}
        assert [action.text() for action in actions if action.icon().isNull()] == []
    finally:
        dispose_pdf_view(view)


def test_status_bar_offers_no_ctrl_k_command(qapp) -> None:
    """The hint named a quick-command box that does not exist."""
    view = PDFView(defer_heavy_panels=True)
    try:
        view.total_pages = 5
        view._update_status_bar()
        message = view.status_bar.currentMessage()
        assert "頁面 1/5" in message and "縮放" in message
        assert "Ctrl+K" not in message
    finally:
        dispose_pdf_view(view)


def test_recent_files_menu_marks_missing_entries_and_opens_available_paths(qapp) -> None:
    view = PDFView(defer_heavy_panels=True)
    emitted: list[str] = []
    view.sig_open_pdf.connect(emitted.append)
    try:
        view.set_recent_files(
            [
                {"path": r"C:\docs\available.pdf", "display_name": "available.pdf", "available": True},
                {"path": r"C:\docs\missing.pdf", "display_name": "missing.pdf", "available": False},
            ]
        )
        actions = view._recent_files_menu.actions()

        assert actions[0].isEnabled()
        assert not actions[1].isEnabled()
        assert "不存在" in actions[1].text()
        actions[0].trigger()
        assert emitted == [r"C:\docs\available.pdf"]
    finally:
        view.close()
        qapp.processEvents()


class _RecordingPreferences:
    def __init__(self) -> None:
        self.added: list[str] = []

    def get_recent_files(self) -> list[str]:
        return list(reversed(self.added))

    def add_recent_file(self, path: str) -> bool:
        self.added.append(str(path))
        return True


def _make_pdf(path: Path) -> Path:
    doc = fitz.open()
    page = doc.new_page()
    page.insert_text((72, 72), "shell tab ux")
    doc.save(path)
    doc.close()
    return path


def test_controller_records_recent_file_only_after_successful_open(
    qapp,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import controller.pdf_controller as controller_module

    model = PDFModel()
    view = PDFView(defer_heavy_panels=True)
    controller = PDFController(model, view)
    prefs = _RecordingPreferences()
    controller._prefs = prefs
    view.controller = controller
    monkeypatch.setattr(controller_module, "show_error", lambda *_args, **_kwargs: None)
    try:
        controller.activate()
        valid = _make_pdf(tmp_path / "successful.pdf")
        controller.open_pdf(str(valid))
        controller.open_pdf(str(tmp_path / "missing.pdf"))

        assert prefs.added == [str(valid)]
    finally:
        model.close()
        view.close()
        qapp.processEvents()


def test_controller_resolves_reveal_request_from_session_metadata(
    qapp,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import controller.pdf_controller as controller_module

    model = PDFModel()
    view = PDFView(defer_heavy_panels=True)
    controller = PDFController(model, view)
    controller._prefs = _RecordingPreferences()
    view.controller = controller
    revealed: list[str] = []
    monkeypatch.setattr(
        controller_module,
        "reveal_in_file_manager",
        lambda path: revealed.append(path) or True,
    )
    try:
        controller.activate()
        path = _make_pdf(tmp_path / "reveal me.pdf")
        controller.open_pdf(str(path))
        session_id = model.get_active_session_id()
        assert session_id is not None

        view.sig_reveal_document_requested.emit(session_id)

        assert revealed == [str(path)]
    finally:
        model.close()
        view.close()
        qapp.processEvents()


# --- F16-VIEW-TIMER: view-owned deferred callbacks must not outlive the view -----------------------------------


def _delete_view_and_pump(view: PDFView, *, wait_ms: int = 0) -> None:
    """Destroy ``view`` the way Qt does (DeferredDelete) and then run the event loop."""
    view.deleteLater()
    QCoreApplication.sendPostedEvents(None, int(QEvent.Type.DeferredDelete))
    assert not shiboken6.isValid(view), "precondition: the view's C++ object must be gone"
    deadline = time.time() + wait_ms / 1000.0
    for _ in range(3):
        QCoreApplication.processEvents()
    while time.time() < deadline:
        QCoreApplication.processEvents()
        time.sleep(0.005)


def _capture_hook_errors(monkeypatch) -> list[tuple[str, str]]:
    errors: list[tuple[str, str]] = []
    monkeypatch.setattr(sys, "excepthook", lambda t, v, tb: errors.append((t.__name__, str(v))))
    return errors


def test_view_deleted_before_first_event_loop_turn_runs_no_startup_callback(qapp, monkeypatch, capsys) -> None:
    """``_setup_left_sidebar`` queues a zero-delay thumbnail-metrics callback; a view destroyed before the
    first loop turn must drop it instead of calling into the deleted ``thumbnail_list`` (RuntimeError)."""
    errors = _capture_hook_errors(monkeypatch)
    view = PDFView()
    thumb = view.thumbnail_list
    _delete_view_and_pump(view)
    out, err = capsys.readouterr()
    assert not shiboken6.isValid(thumb)
    assert errors == [], f"excepthook errors after deletion: {errors}"
    assert "RuntimeError" not in err and "Traceback" not in err, f"stderr: {err!r} stdout: {out!r}"


def test_view_deleted_with_pending_toast_and_focus_timers_is_silent(qapp, monkeypatch, capsys) -> None:
    """The toast auto-dismiss, the focus-handoff finalize check and the resize re-position timers are all
    view-owned deferred callbacks; none may fire into a deleted view or a deleted toast."""
    errors = _capture_hook_errors(monkeypatch)
    view = PDFView()
    QCoreApplication.processEvents()
    view._show_toast("hello", duration_ms=20)
    view._schedule_finalize_on_focus_change()
    assert view._edit_focus_check_pending is True
    _delete_view_and_pump(view, wait_ms=120)
    out, err = capsys.readouterr()
    assert errors == [], f"excepthook errors after deletion: {errors}"
    assert "RuntimeError" not in err and "Traceback" not in err, f"stderr: {err!r} stdout: {out!r}"


def _wait_until(predicate, timeout_ms: int = 2000) -> bool:
    """Poll the event loop until predicate() holds; a fixed wait races CPU contention from concurrent children."""
    for _ in range(timeout_ms // 10):
        if predicate():
            return True
        QTest.qWait(10)
    return predicate()


def test_toast_still_auto_dismisses_on_a_live_view(qapp) -> None:
    view = PDFView()
    try:
        view.show()
        QCoreApplication.processEvents()
        view._show_toast("hello", duration_ms=20)
        toasts = [w for w in view.graphics_view.viewport().findChildren(QLabel) if w.text() == "hello"]
        assert len(toasts) == 1
        deadline = time.time() + 2.0
        while time.time() < deadline and shiboken6.isValid(toasts[0]):
            QTest.qWait(20)
            QCoreApplication.sendPostedEvents(None, int(QEvent.Type.DeferredDelete))
        assert not shiboken6.isValid(toasts[0])
    finally:
        view.close()
        qapp.processEvents()


def test_call_later_runs_once_on_a_live_owner_and_never_on_a_deleted_one(qapp) -> None:
    from utils.qt_deferred import call_later

    calls: list[str] = []
    owner = QObject()
    call_later(owner, 0, lambda: calls.append("live"))
    assert _wait_until(lambda: calls == ["live"])

    doomed = QObject()
    call_later(doomed, 0, lambda: calls.append("doomed"))
    doomed.deleteLater()
    QCoreApplication.sendPostedEvents(None, int(QEvent.Type.DeferredDelete))
    QTest.qWait(30)  # not-yet check: the deleted owner's 0 ms timer must never fire
    assert calls == ["live"]
    # The one-shot timer cleans itself up: no accumulating children on a long-lived owner.
    QCoreApplication.sendPostedEvents(None, int(QEvent.Type.DeferredDelete))
    assert owner.findChildren(QTimer) == []


def test_view_modules_have_no_context_free_single_shot() -> None:
    """Structural guard for the F16-VIEW-TIMER bug class: ``QTimer.singleShot(ms, callable)`` has no receiver
    context in PySide, so it still runs after the widget it is bound to has been destroyed.  View code must go
    through ``utils.qt_deferred.call_later(owner, ms, callback)`` instead."""
    root = Path(__file__).resolve().parent.parent / "view"
    offenders = [
        f"{path.relative_to(root.parent).as_posix()}:{lineno}"
        for path in sorted(root.rglob("*.py"))
        for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
        if "QTimer.singleShot(" in line and not line.lstrip().startswith("#")
    ]
    assert offenders == []
