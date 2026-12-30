"""B7 drafts 6a (plans/b7-drafts-6a-design.md sections 4.2 and 4.3): the controller side of a verified Undo/Redo and
the view after it.  A real window (main.run).  Qt waits are sleep + processEvents (D20), never QTest.qWait.  Red first:
new names are reached inside each test."""

from __future__ import annotations

import sys
import time
from pathlib import Path

import fitz
import pytest
import shiboken6
from PySide6.QtCore import QEvent, QPointF, Qt
from PySide6.QtGui import QKeyEvent
from PySide6.QtTest import QTest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import main  # noqa: E402
from controller import pdf_controller as controller_module  # noqa: E402
from controller.vector_edit_coordinator import VectorEditCoordinator  # noqa: E402
from model.edit_commands import SnapshotCommand  # noqa: E402
from model.pdf_model import PDFModel  # noqa: E402
from test_scripts.test_vector_history_candidate import stored_content, with_content  # noqa: E402

BODY = b"0 0 0 RG 1 w 20 370 m 120 370 l S 1 0 0 rg 150 160 40 40 re f"
SQUARE = fitz.Point(170, 220)
LINE = fitz.Point(70, 30)
SQUARE_OP = b"150 160 40 40 re f"


def _make_pdf(path: Path, pages: int = 2) -> str:
    doc = fitz.open()
    for _ in range(pages):
        page = doc.new_page(width=300, height=400)
        page.insert_text((5, 5), " ")
        doc.update_stream(page.get_contents()[0], BODY)
    doc.save(path)
    doc.close()
    return str(path)


def _pump(qapp, seconds: float = 0.2) -> None:
    for _ in range(max(1, round(seconds / 0.005))):  # counted ticks: a pump length, not a wall-clock bound
        qapp.processEvents()
        time.sleep(0.005)


def _wait(qapp, predicate, seconds: float = 6.0) -> bool:
    for _ in range(max(1, round(seconds / 0.01))):  # counted ticks: stretches under CPU load, never shortens
        qapp.processEvents()
        if predicate():
            return True
        time.sleep(0.01)
    return predicate()


def _start(qapp, monkeypatch, tmp_path, pages: int = 2):
    monkeypatch.setenv("PDF_EDITOR_RENDER_WORKER", "thread")
    monkeypatch.setenv("PDF_EDITOR_VECTOR_EDIT", "1")
    startup = main.run(argv=[_make_pdf(tmp_path / "a.pdf", pages)], start_event_loop=False)
    controller, view, model = startup["controller"], startup["view"], startup["model"]
    view.show()
    _pump(qapp)
    controller._vector_edit_coordinator = VectorEditCoordinator(controller, in_process=True)
    errors: list = []
    monkeypatch.setattr(controller_module, "show_error", lambda *a, **k: errors.append(a))
    toasts: list = []
    monkeypatch.setattr(view, "_show_toast", lambda message, *a, **k: toasts.append(str(message)))
    return controller, view, model, errors, toasts


def _close(view, model, qapp) -> None:
    model.command_manager.mark_saved()
    model.edit_count = 0
    model.secure_save_required = False
    view.close()
    _pump(qapp, 0.05)
    qapp.setStyleSheet("")


def _mgr(view):
    return view._ensure_vector_selection_manager()


def _click_visual(qapp, view, point: fitz.Point, page_idx: int = 0) -> None:
    scene = view._doc_rect_to_scene_rect(page_idx, fitz.Rect(point.x, point.y, point.x + 1, point.y + 1)).center()
    pos = view.graphics_view.mapFromScene(QPointF(scene))
    QTest.mouseClick(view.graphics_view.viewport(), Qt.LeftButton, Qt.NoModifier, pos)
    qapp.processEvents()


def _stream(model, page_idx: int = 0) -> bytes:
    return b"".join(model.doc.xref_stream(x) for x in model.doc[page_idx].get_contents())


def _select(qapp, view, point: fitz.Point, page_idx: int = 0) -> int:
    view.set_mode("vector")
    _mgr(view).clear()
    _click_visual(qapp, view, point, page_idx)
    assert _wait(qapp, lambda: _mgr(view)._displayed_token() is not None)
    return _mgr(view).token


def _delete_square(qapp, view, model):
    _select(qapp, view, SQUARE)
    view.keyPressEvent(QKeyEvent(QEvent.KeyPress, Qt.Key_Delete, Qt.NoModifier))
    assert _wait(qapp, lambda: SQUARE_OP not in _stream(model))
    return model.command_manager._undo_stack[-1]


def _spy_executor(monkeypatch) -> list:
    calls: list = []
    real = PDFModel._step_verified_history

    def spy(self, manager, cmd, direction, on_yield=None, on_published=None):
        calls.append(direction)
        return real(self, manager, cmd, direction, on_yield, on_published)

    monkeypatch.setattr(PDFModel, "_step_verified_history", spy)
    return calls


def _count(monkeypatch, obj, name: str) -> list:
    calls: list = []
    real = getattr(obj, name)

    def spy(*a, **k):
        calls.append(a)
        return real(*a, **k)

    monkeypatch.setattr(obj, name, spy)
    return calls


def _legacy_command(model) -> SnapshotCommand:
    snap = model._capture_doc_snapshot()
    cmd = SnapshotCommand(model, "legacy_test", [1], snap, snap, "legacy")
    model.command_manager.record(cmd)
    return cmd


# ---- 4.2-1 busy ----------------------------------------------------------------------------------------------------
def test_undo_while_the_gate_is_held_says_busy_and_keeps_the_search(qapp, monkeypatch, tmp_path):
    controller, view, model, errors, _ = _start(qapp, monkeypatch, tmp_path)
    try:
        _delete_square(qapp, view, model)
        cancels = _count(monkeypatch, controller, "_cancel_search")
        messages = _count(monkeypatch, view, "set_status_bar_override_message")
        lease = model.write_gate.begin("test_holder")
        try:
            controller.undo()
        finally:
            lease.release()
        assert errors == [] and cancels == []
        assert any(a and a[0] == controller_module.BUSY_SENTENCE for a in messages)
        assert model.command_manager.undo_count == 1 and SQUARE_OP not in _stream(model)
    finally:
        _close(view, model, qapp)


def test_redo_while_the_gate_is_held_says_busy_and_keeps_the_search(qapp, monkeypatch, tmp_path):
    """6a Carbon slice review 5a: the redo half of 4.2-1 with a step on the redo stack (it returned early before)."""
    controller, view, model, errors, _ = _start(qapp, monkeypatch, tmp_path)
    try:
        _delete_square(qapp, view, model)
        controller.undo()
        _pump(qapp, 0.2)
        assert model.command_manager.redo_count == 1 and SQUARE_OP in _stream(model)
        cancels = _count(monkeypatch, controller, "_cancel_search")
        messages = _count(monkeypatch, view, "set_status_bar_override_message")
        lease = model.write_gate.begin("test_holder")
        try:
            controller.redo()
        finally:
            lease.release()
        assert errors == [] and cancels == []
        assert any(a and a[0] == controller_module.BUSY_SENTENCE for a in messages)
        assert model.command_manager.redo_count == 1 and SQUARE_OP in _stream(model)
    finally:
        _close(view, model, qapp)


# ---- 4.2-2 the verified path, one refresh, box cleared, intent advanced ------------------------------------------------
def test_ctrl_z_after_a_vector_delete_runs_the_verified_path_and_refreshes_once(qapp, monkeypatch, tmp_path):
    controller, view, model, errors, _ = _start(qapp, monkeypatch, tmp_path)
    try:
        cmd = _delete_square(qapp, view, model)
        token = _select(qapp, view, LINE)
        assert model.live_vector_selection_token() == token
        calls = _spy_executor(monkeypatch)
        refreshes = _count(monkeypatch, controller, "_refresh_after_command")
        cancels: list = []
        monkeypatch.setattr(controller._vector_edit_coordinator, "cancel", lambda: cancels.append(1))
        seq = controller._vector_intent_seq
        controller._vector_pending = (seq, model.published_revision(), 2, 1.0, 1.0, 1.0, "replace", 0)
        view.set_status_bar_override_message("正在分析此頁向量物件…")
        messages = _count(monkeypatch, view, "set_status_bar_override_message")
        view._action_undo.trigger()
        _pump(qapp, 0.3)
        assert calls == ["undo"] and errors == []
        assert len(refreshes) == 1 and refreshes[0][0] is cmd
        assert SQUARE_OP in _stream(model)
        assert _mgr(view)._displayed_token() is None and model.live_vector_selection_token() is None
        assert controller._vector_intent_seq > seq and controller._vector_pending is None and cancels
        assert (None,) in messages
        legacy = _legacy_command(model)
        refreshes.clear()
        controller.undo()  # the toolbar action is disabled while the undo stack was empty
        _pump(qapp, 0.2)
        assert len(refreshes) == 1 and refreshes[0][0] is legacy
    finally:
        _close(view, model, qapp)


# ---- 4.2-3 a refused undo -----------------------------------------------------------------------------------------------
def test_a_refused_undo_toasts_its_sentence_every_time_and_changes_nothing(qapp, monkeypatch, tmp_path):
    from controller.object_op_refusals import REASON_SENTENCES
    from model.object_op_refusal import ObjectOpRefusal

    controller, view, model, errors, toasts = _start(qapp, monkeypatch, tmp_path)
    try:
        cmd = _delete_square(qapp, view, model)
        snap = cmd._before_bytes
        box = b"300 400]"
        data = stored_content(snap)  # through the StoredRevision API (6b step iv): RAM or FILE alike
        assert box in data
        cmd._before_bytes = with_content(  # same length: a page box, not the edited stream
            snap, data.replace(box, box.replace(b"400", b"401"), 1), model,
        )
        refreshes = _count(monkeypatch, controller, "_refresh_after_command")
        cancels = _count(monkeypatch, controller, "_cancel_search")
        tooltips = _count(monkeypatch, controller, "_update_undo_redo_tooltips")
        sentence = REASON_SENTENCES[ObjectOpRefusal.VECTOR_HISTORY_MISMATCH]
        for attempt in (1, 2):
            controller.undo()
            _pump(qapp, 0.1)
            assert toasts.count(sentence) == attempt
            assert model.command_manager.undo_count == 1 and model.command_manager._undo_stack[-1] is cmd
        assert refreshes == [] and cancels == [] and errors == [] and len(tooltips) >= 2
        assert SQUARE_OP not in _stream(model)
    finally:
        _close(view, model, qapp)


def test_a_refused_redo_toasts_the_redo_wording_and_changes_nothing(qapp, monkeypatch, tmp_path):
    """6a Carbon slice review 5b: the redo wording swap (design 7.1) through a real refused Redo."""
    from controller.object_op_refusals import history_refusal_sentence
    from model.object_op_refusal import ObjectOpRefusal

    controller, view, model, errors, toasts = _start(qapp, monkeypatch, tmp_path)
    try:
        cmd = _delete_square(qapp, view, model)
        controller.undo()
        _pump(qapp, 0.2)
        assert SQUARE_OP in _stream(model)
        snap = cmd._after_bytes
        box = b"300 400]"
        data = stored_content(snap)
        assert box in data
        cmd._after_bytes = with_content(  # same length: a page box, not the edited stream
            snap, data.replace(box, box.replace(b"400", b"401"), 1), model,
        )
        sentence = history_refusal_sentence(ObjectOpRefusal.VECTOR_HISTORY_MISMATCH, "redo")
        assert "重做" in sentence and "復原" not in sentence
        controller.redo()
        _pump(qapp, 0.1)
        assert toasts.count(sentence) == 1 and errors == []
        assert model.command_manager.redo_count == 1 and model.command_manager._redo_stack[-1] is cmd
        assert SQUARE_OP in _stream(model)
    finally:
        _close(view, model, qapp)


# ---- 4.2-4 a raise in the refresh ---------------------------------------------------------------------------------------
def test_a_raise_in_the_refresh_is_logged_not_shown(qapp, monkeypatch, tmp_path):
    controller, view, model, errors, _ = _start(qapp, monkeypatch, tmp_path)
    try:
        _delete_square(qapp, view, model)

        def boom(_cmd):
            raise RuntimeError("refresh failed")

        monkeypatch.setattr(controller, "_refresh_after_command", boom)
        controller.undo()
        _pump(qapp, 0.1)
        cm = model.command_manager
        assert errors == [] and (cm.undo_count, cm.redo_count) == (0, 1) and SQUARE_OP in _stream(model)
    finally:
        _close(view, model, qapp)


# ---- 4.2-5 I-19 ---------------------------------------------------------------------------------------------------------
def test_an_undo_requested_while_the_step_pumps_is_dropped(qapp, monkeypatch, tmp_path):
    controller, view, model, errors, _ = _start(qapp, monkeypatch, tmp_path)
    try:
        _delete_square(qapp, view, model)
        _select(qapp, view, LINE)
        view.keyPressEvent(QKeyEvent(QEvent.KeyPress, Qt.Key_Delete, Qt.NoModifier))
        assert _wait(qapp, lambda: model.command_manager.undo_count == 2)
        calls = _spy_executor(monkeypatch)
        real_pump = controller._vector_pump
        fired: list = []

        def pump(done, total):
            if not fired:
                fired.append(1)
                view._action_undo.trigger()  # a queued Ctrl+Z delivered inside the pump
            real_pump(done, total)

        monkeypatch.setattr(controller, "_vector_pump", pump)
        controller.undo()
        _pump(qapp, 0.2)
        assert fired and calls == ["undo"] and model.command_manager.undo_count == 1 and errors == []
    finally:
        _close(view, model, qapp)


def test_key_events_stamped_before_the_step_end_are_dropped_and_later_repeats_undo(qapp, monkeypatch, tmp_path):
    controller, view, model, errors, _ = _start(qapp, monkeypatch, tmp_path)
    try:
        _delete_square(qapp, view, model)
        _select(qapp, view, LINE)
        view.keyPressEvent(QKeyEvent(QEvent.KeyPress, Qt.Key_Delete, Qt.NoModifier))
        assert _wait(qapp, lambda: model.command_manager.undo_count == 2)
        key_filter = controller._history_key_filter
        clock = [1_000_000]
        key_filter.clock_ms = lambda: clock[0]  # the window-system clock seam (GetTickCount on Windows)
        installed: list = []
        real_install = qapp.installEventFilter
        monkeypatch.setattr(qapp, "installEventFilter", lambda f: (installed.append(f), real_install(f))[1])
        controller.undo()
        assert installed == [key_filter]  # on the application only around a step
        end = key_filter.step_end_stamp
        assert end == 1_000_000
        for kind in (QEvent.ShortcutOverride, QEvent.KeyPress):
            stale = QKeyEvent(kind, Qt.Key_Z, Qt.ControlModifier, "", True)
            stale.setTimestamp(end - 1)
            assert key_filter.eventFilter(view, stale) is True
            same_tick = QKeyEvent(kind, Qt.Key_Z, Qt.ControlModifier, "", True)
            same_tick.setTimestamp(end)  # deferred keys can carry the step's last tick (6a review must-fix 1)
            assert key_filter.eventFilter(view, same_tick) is True
        other = QKeyEvent(QEvent.KeyPress, Qt.Key_A, Qt.NoModifier)
        other.setTimestamp(end - 1)
        assert key_filter.eventFilter(view, other) is False  # only Undo/Redo keys
        _pump(qapp, 0.05)
        fresh = QKeyEvent(QEvent.KeyPress, Qt.Key_Z, Qt.ControlModifier, "", True)
        fresh.setTimestamp(end + 5000)
        assert key_filter.eventFilter(view, fresh) is False
        controller.undo()  # held Ctrl+Z keeps undoing: the repeat after the step's end starts the next step
        assert model.command_manager.undo_count == 0 and errors == []
        _pump(qapp, 1.3)
        assert not key_filter._installed  # removed again after the step (no per-event cost between steps)
    finally:
        _close(view, model, qapp)


def test_the_step_end_compare_is_inclusive_and_survives_the_clock_wrap():
    from controller.history_key_filter import _at_or_before

    assert _at_or_before(999, 1000) and _at_or_before(1000, 1000) and not _at_or_before(1001, 1000)
    wrap = 2**32
    assert _at_or_before(wrap - 5, 3)  # pressed just before the 49.7-day rollover, the step ended just after
    assert not _at_or_before(3, wrap - 5)  # pressed after the rollover, the step ended before it


def test_a_filter_that_cannot_arm_never_disables_undo(qapp, monkeypatch, tmp_path):
    controller, view, model, errors, _ = _start(qapp, monkeypatch, tmp_path)
    try:
        for _ in range(2):
            _legacy_command(model)

        def broken_arm():
            raise RuntimeError("Internal C++ object already deleted")

        monkeypatch.setattr(controller._history_key_filter, "arm", broken_arm)
        controller.undo()
        controller.undo()
        assert model.command_manager.undo_count == 0 and errors == []
        assert controller._history_step_running is False
    finally:
        _close(view, model, qapp)


def test_a_filter_that_cannot_note_the_step_end_never_breaks_undo(qapp, monkeypatch, tmp_path):
    """6a Carbon slice review 3: the step's ``finally`` calls ``note_step_end`` too; a dead filter there must not
    escape ``undo()`` (masking its result or refusal feedback), and the settle flag never sticks."""
    controller, view, model, errors, _ = _start(qapp, monkeypatch, tmp_path)
    try:
        for _ in range(2):
            _legacy_command(model)

        def broken_end():
            raise RuntimeError("Internal C++ object already deleted")

        monkeypatch.setattr(controller._history_key_filter, "note_step_end", broken_end)
        controller.undo()
        controller.undo()
        assert model.command_manager.undo_count == 0 and errors == []
        assert controller._history_step_running is False
        _pump(qapp, 0.05)
        assert not getattr(controller, "_history_step_settling", False)
    finally:
        _close(view, model, qapp)


def test_instant_steps_on_an_ordinary_history_repeat_as_today(qapp, monkeypatch, tmp_path):
    controller, view, model, errors, _ = _start(qapp, monkeypatch, tmp_path)
    try:
        for _ in range(3):
            _legacy_command(model)
        controller.undo()
        controller.undo()
        controller.undo()
        assert model.command_manager.undo_count == 0 and errors == []
        controller.redo()
        controller.redo()
        assert model.command_manager.undo_count == 2
    finally:
        _close(view, model, qapp)


# ---- 4.2-6 a non-vector undo clears the vector selection ----------------------------------------------------------------
def test_undo_of_a_non_vector_command_clears_the_vector_selection(qapp, monkeypatch, tmp_path):
    controller, view, model, errors, _ = _start(qapp, monkeypatch, tmp_path)
    try:
        _legacy_command(model)
        token = _select(qapp, view, SQUARE)
        assert model.live_vector_selection_token() == token
        controller.undo()
        _pump(qapp, 0.2)
        assert model.live_vector_selection_token() is None and _mgr(view)._displayed_token() is None and errors == []
    finally:
        _close(view, model, qapp)


# ---- 4.3 the view after undo / redo ---------------------------------------------------------------------------------------
@pytest.mark.parametrize("continuous", [True, False])
def test_after_undo_and_redo_nothing_is_drawn_and_del_and_the_menu_emit_nothing(qapp, monkeypatch, tmp_path, continuous):
    controller, view, model, errors, _ = _start(qapp, monkeypatch, tmp_path)
    try:
        if not continuous:
            view.continuous_pages = False
            view.sig_scale_changed.emit(0, view.scale)
            _pump(qapp, 0.3)
        _delete_square(qapp, view, model)
        emitted: list = []
        view.sig_vector_delete.connect(emitted.append)
        for step in (controller.undo, controller.redo):
            _select(qapp, view, LINE)
            step()
            _pump(qapp, 0.3)
            mgr = _mgr(view)
            assert mgr._displayed_token() is None
            item = mgr._rect_item
            assert item is None or not shiboken6.isValid(item) or item.scene() is not view.scene
            assert mgr.delete_pressed() is False
            menu = mgr.build_menu()
            for action in menu.actions():
                action.trigger()
            menu.deleteLater()
        assert emitted == [] and errors == []
    finally:
        _close(view, model, qapp)
