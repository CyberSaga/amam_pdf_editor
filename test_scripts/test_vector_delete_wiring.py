"""Card B7, last step: the View/Controller wiring of the internal vector delete (Del key and the right-click
entry).  A real window (main.run).  On by default since OA-20261223-02 = A; PDF_EDITOR_VECTOR_EDIT=0 turns it off.
Red first."""

from __future__ import annotations

import ast
import sys
from pathlib import Path

import fitz
import pytest
from PySide6.QtCore import QEvent, QPointF, Qt
from PySide6.QtGui import QKeyEvent
from PySide6.QtTest import QTest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import main  # noqa: E402
from controller.vector_edit_coordinator import VectorEditCoordinator  # noqa: E402
from model.object_requests import VectorSelectionInfo  # noqa: E402

BODY = b"0 0 0 RG 1 w 20 370 m 120 370 l S 1 0 0 rg 150 160 40 40 re f"
RECT_VISUAL = fitz.Rect(150, 200, 190, 240)  # the filled square, visual (top-left origin) page coordinates
LINE_VISUAL = fitz.Point(70, 30)


def _make_pdf(path: Path) -> str:
    doc = fitz.open()
    page = doc.new_page(width=300, height=400)
    page.insert_text((5, 5), " ")
    doc.update_stream(page.get_contents()[0], BODY)
    doc.save(path)
    doc.close()
    return str(path)


def _pump(qapp, rounds: int = 40) -> None:
    for _ in range(rounds):
        qapp.processEvents()
        QTest.qWait(5)


def _wait(qapp, predicate, ms: int = 6000) -> bool:
    waited = 0
    while waited < ms:
        qapp.processEvents()
        if predicate():
            return True
        QTest.qWait(10)
        waited += 10
    return predicate()


def _start(qapp, monkeypatch, tmp_path, env: str | None = None):
    """``env``: the value of PDF_EDITOR_VECTOR_EDIT; None = not set, which is what a user has (on since 12-23)."""
    monkeypatch.setenv("PDF_EDITOR_RENDER_WORKER", "thread")
    if env is None:
        monkeypatch.delenv("PDF_EDITOR_VECTOR_EDIT", raising=False)
    else:
        monkeypatch.setenv("PDF_EDITOR_VECTOR_EDIT", env)
    startup = main.run(argv=[_make_pdf(tmp_path / "a.pdf")], start_event_loop=False)
    controller, view, model = startup["controller"], startup["view"], startup["model"]
    view.show()
    _pump(qapp)
    controller._vector_edit_coordinator = VectorEditCoordinator(controller, in_process=True)  # no child process in a test
    return controller, view, model


def _click_visual(qapp, view, point: fitz.Point) -> None:
    scene = view._doc_rect_to_scene_rect(0, fitz.Rect(point.x, point.y, point.x + 1, point.y + 1)).center()
    pos = view.graphics_view.mapFromScene(QPointF(scene))
    QTest.mouseClick(view.graphics_view.viewport(), Qt.LeftButton, Qt.NoModifier, pos)
    qapp.processEvents()


def _selected_token(view):
    return view._ensure_vector_selection_manager().token


def _stream(model) -> bytes:
    return b"".join(model.doc.xref_stream(x) for x in model.doc[0].get_contents())


def _press_delete(view) -> QKeyEvent:
    event = QKeyEvent(QEvent.KeyPress, Qt.Key_Delete, Qt.NoModifier)
    view.keyPressEvent(event)
    return event


def _close(view, model, qapp) -> None:
    model.command_manager.mark_saved()
    model.edit_count = 0
    model.secure_save_required = False
    view.close()
    _pump(qapp, 10)
    qapp.setStyleSheet("")
    from test_scripts.qt_teardown import destroy_closed_view

    destroy_closed_view(view)  # close() only hides it (12-09 suite audit)


@pytest.mark.parametrize("value, on", [
    (None, True), ("", True), ("1", True), ("true", True), ("on", True),
    ("0", False), ("off", False), ("OFF", False), (" 0 ", False), ("false", False), ("No", False),
])
def test_vector_editing_is_on_unless_the_variable_says_off(value, on):
    """OA-20261223-02 = A: on by default, the environment variable still turns it off."""
    from utils.feature_flags import VECTOR_EDIT_ENV, vector_edit_enabled

    assert vector_edit_enabled({} if value is None else {VECTOR_EDIT_ENV: value}) is on


def test_the_vector_mode_is_offered_by_default(qapp, monkeypatch, tmp_path):
    _controller, view, model = _start(qapp, monkeypatch, tmp_path)
    try:
        assert view._mode_actions["vector"].text() == "編輯向量物件"
        view._mode_actions["vector"].trigger()
        assert view.current_mode == "vector"
    finally:
        _close(view, model, qapp)


def test_the_vector_mode_does_not_exist_while_the_flag_is_off(qapp, monkeypatch, tmp_path):
    controller, view, model = _start(qapp, monkeypatch, tmp_path, env="0")
    try:
        view.set_mode("vector")
        assert view.current_mode == "browse"
        assert "vector" not in view._mode_actions
        before = _stream(model)
        controller._on_vector_delete(1)  # a stray signal: refused before it reads or writes anything
        assert _stream(model) == before and model.command_manager.undo_count == 0
    finally:
        _close(view, model, qapp)


def test_click_selects_the_path_and_del_deletes_it_through_one_transaction_with_undo_and_redo(qapp, monkeypatch, tmp_path):
    controller, view, model = _start(qapp, monkeypatch, tmp_path)
    leases: list = []
    real_commit = model.commit_vector_plan

    def spy(plan, token, *, on_yield=None, lease=None, **kw):  # record_vector_delete passes record=True (B7 drafts 3)
        leases.append((lease, lease is not None and model.write_gate.holds(lease), kw.get("record")))
        return real_commit(plan, token, on_yield=on_yield, lease=lease, **kw)

    monkeypatch.setattr(model, "commit_vector_plan", spy)
    try:
        view.set_mode("vector")
        assert view.current_mode == "vector"
        _click_visual(qapp, view, fitz.Point(170, 220))
        assert _wait(qapp, lambda: _selected_token(view) is not None)
        event = _press_delete(view)
        assert event.isAccepted()
        assert _wait(qapp, lambda: b"150 160 40 40 re f" not in _stream(model))
        assert b"20 370 m 120 370 l S" in _stream(model)  # the other path survives
        # the transaction's own lease, and the history record published in the same swap
        assert leases and leases[0][0] is not None and leases[0][1] is True and leases[0][2] is True
        assert model.command_manager.undo_count == 1
        from model.vector_paths import index as vector_queries

        # D8: the published delete already built the next click's page ink (no display-list build on that click)
        assert vector_queries.cached_ink(model.vector_index(1)) is not None
        controller.undo()
        _pump(qapp, 10)
        assert b"150 160 40 40 re f" in _stream(model)
        controller.redo()
        _pump(qapp, 10)
        assert b"150 160 40 40 re f" not in _stream(model) and b"20 370 m 120 370 l S" in _stream(model)
    finally:
        _close(view, model, qapp)


def test_a_stale_refusal_keeps_the_selection_the_model_kept_on_screen(qapp, monkeypatch, tmp_path):
    """B7 drafts 3 review: a STALE refusal at the swap keeps the model's (newer) selection; the view must not hide
    it, or the next Shift-click extends an invisible mask and the next Del deletes paths the user cannot see."""
    import time

    from model.object_op_refusal import ObjectOpRefusal, ObjectOpRefused

    controller, view, model = _start(qapp, monkeypatch, tmp_path)

    def stale_at_the_swap(plan, token, **_kw):
        model.last_object_op_refusal = ObjectOpRefused(ObjectOpRefusal.VECTOR_SELECTION_STALE)
        return None  # nothing published; the model's selection is untouched

    try:
        view.set_mode("vector")
        _click_visual(qapp, view, fitz.Point(170, 220))
        deadline = time.monotonic() + 6
        while _selected_token(view) is None and time.monotonic() < deadline:  # D20: sleep + processEvents
            qapp.processEvents()
            time.sleep(0.01)
        assert _selected_token(view) is not None
        monkeypatch.setattr(model, "record_vector_delete", stale_at_the_swap)
        controller._on_vector_delete(_selected_token(view))
        qapp.processEvents()
        assert model.vector_selection_presentation() is not None
        assert _selected_token(view) is not None  # what the model holds is what the user sees
    finally:
        _close(view, model, qapp)


@pytest.mark.parametrize("name", ["VECTOR_MEMORY", "VECTOR_DISK_FULL"])
def test_a_memory_or_disk_refusal_keeps_the_selection_drawn_and_says_why(qapp, monkeypatch, tmp_path, name):
    """B7 drafts 6b (design 4, controller B-12): a delete refused for memory or disk keeps the model's selection
    (``commit.KEEPS_SELECTION``), so the view keeps it drawn and Del can retry; the toast is the code's sentence.
    The refusal itself is produced by the rungs (steps iv/v); here the model's answer is stubbed."""
    from controller.object_op_refusals import REASON_SENTENCES
    from model.object_op_refusal import ObjectOpRefusal, ObjectOpRefused

    reason = ObjectOpRefusal[name]
    controller, view, model = _start(qapp, monkeypatch, tmp_path)
    toasts: list[str] = []
    monkeypatch.setattr(controller, "_vector_toast", toasts.append)

    def refused_in_the_draft(plan, token, **_kw):
        model.last_object_op_refusal = ObjectOpRefused(reason)
        return None  # nothing published; the model kept its selection (KEEPS_SELECTION)

    try:
        view.set_mode("vector")
        _click_visual(qapp, view, fitz.Point(170, 220))
        assert _wait(qapp, lambda: _selected_token(view) is not None)
        token = _selected_token(view)
        before = _stream(model)
        monkeypatch.setattr(model, "record_vector_delete", refused_in_the_draft)
        controller._on_vector_delete(token)
        qapp.processEvents()
        assert toasts == [REASON_SENTENCES[reason]]
        assert model.vector_selection_presentation() is not None
        assert _selected_token(view) == token  # still drawn: what the model holds is what the user sees
        assert _stream(model) == before and model.command_manager.undo_count == 0
    finally:
        _close(view, model, qapp)


def test_overlap_selection_and_nonmodal_delete(qapp, monkeypatch, tmp_path):
    line = b"20 370 m 120 370 l S "
    nearby = b"20 370.25 m 120 370.25 l S "
    monkeypatch.setattr(sys.modules[__name__], "BODY", nearby + line * 2 + b"120 370 m 20 370 l S ")
    controller, view, model = _start(qapp, monkeypatch, tmp_path)
    stages = []
    progress = view.vector_delete_progress

    def observe(stage=0, *args):
        progress(stage, *args)
        if stage:
            assert view._vector_progress.isVisible()
            stages.append(stage)

    monkeypatch.setattr(view, "vector_delete_progress", observe)
    try:
        view.set_mode("vector")
        _click_visual(qapp, view, LINE_VISUAL)
        assert _wait(qapp, lambda: _selected_token(view) is not None)
        assert "重合共 3 條" in view._vector_toast_label.text()
        assert view._vector_toast_label.testAttribute(Qt.WA_TransparentForMouseEvents)
        _press_delete(view)
        assert "仍有 2 條重合線" in view._vector_toast_label.text()
        assert list(dict.fromkeys(stages)) == [1, 2, 3]
        assert view._vector_progress.isHidden()
        _pump(qapp)
        _click_visual(qapp, view, LINE_VISUAL)
        assert _wait(qapp, lambda: _selected_token(view) is not None)
        QTest.keyClick(view, Qt.Key_O)
        assert view._ensure_vector_selection_manager().count == 2
        assert model.command_manager.undo_count == 1
        _press_delete(view)
        assert "已刪除 2 個" in view._vector_toast_label.text()
        assert _stream(model).strip() == nearby.strip()
        assert model.command_manager.undo_count == 2
        controller.undo()
        assert _stream(model).count(b" l S") == 3
    finally:
        _close(view, model, qapp)


@pytest.mark.parametrize("route", ["key", "after_o", "menu"])
def test_shift_o_takes_the_nearby_parallel_lines_with_the_coincident_ones(qapp, monkeypatch, tmp_path, route):
    line = b"20 370 m 120 370 l S "
    nearby = b"20 370.25 m 120 370.25 l S "
    apart = b"20 371 m 120 371 l S 20 370.25 m 90 370.25 l S "  # 1 pt away; another length: neither is the same stroke
    monkeypatch.setattr(sys.modules[__name__], "BODY", apart + nearby + b"120 370 m 20 370 l S " + line)
    controller, view, model = _start(qapp, monkeypatch, tmp_path)
    try:
        view.set_mode("vector")
        _click_visual(qapp, view, LINE_VISUAL)
        assert _wait(qapp, lambda: _selected_token(view) is not None)
        assert "Shift+O" in view._vector_toast_label.text()
        manager = view._ensure_vector_selection_manager()
        if route == "menu":
            menu = manager.build_menu()  # keeps its actions alive
            next(a for a in menu.actions() if "Shift+O" in a.text()).trigger()
        else:
            if route == "after_o":
                QTest.keyClick(view, Qt.Key_O)
                assert manager.count == 2 and "Shift+O" in view._vector_toast_label.text()
            QTest.keyClick(view, Qt.Key_O, Qt.ShiftModifier)
        assert manager.count == 3
        assert "已選取 3 條" in view._vector_toast_label.text()
        QTest.keyClick(view, Qt.Key_O, Qt.ShiftModifier)  # nothing more within 0.5 pt
        assert manager.count == 3 and "沒有其他平行線" in view._vector_toast_label.text()
        assert model.command_manager.undo_count == 0
        _press_delete(view)
        assert _stream(model).strip() == apart.strip()
        controller.undo()
        assert _stream(model).count(b" l S") == 5
    finally:
        _close(view, model, qapp)


def test_shift_o_on_a_line_with_no_neighbour_changes_nothing(qapp, monkeypatch, tmp_path):
    controller, view, model = _start(qapp, monkeypatch, tmp_path)
    try:
        view.set_mode("vector")
        _click_visual(qapp, view, LINE_VISUAL)
        assert _wait(qapp, lambda: _selected_token(view) is not None)
        token = _selected_token(view)
        QTest.keyClick(view, Qt.Key_O, Qt.ShiftModifier)
        assert _selected_token(view) == token and view._ensure_vector_selection_manager().count == 1
    finally:
        _close(view, model, qapp)


def test_the_context_menu_entry_deletes_the_selection_it_was_opened_on(qapp, monkeypatch, tmp_path):
    controller, view, model = _start(qapp, monkeypatch, tmp_path)
    try:
        view.set_mode("vector")
        _click_visual(qapp, view, fitz.Point(170, 220))
        assert _wait(qapp, lambda: _selected_token(view) is not None)
        menu = view._ensure_vector_selection_manager().build_menu()
        labels = [a.text() for a in menu.actions() if a.text()]
        assert "刪除" in labels
        next(a for a in menu.actions() if a.text() == "刪除").trigger()
        assert _wait(qapp, lambda: b"150 160 40 40 re f" not in _stream(model))
        assert model.command_manager.undo_count == 1
    finally:
        _close(view, model, qapp)


def test_a_menu_opened_on_an_older_selection_is_refused_and_keeps_the_newer_one(qapp, monkeypatch, tmp_path):
    controller, view, model = _start(qapp, monkeypatch, tmp_path)
    try:
        view.set_mode("vector")
        _click_visual(qapp, view, fitz.Point(170, 220))
        assert _wait(qapp, lambda: _selected_token(view) is not None)
        old_menu = view._ensure_vector_selection_manager().build_menu()
        first = _selected_token(view)
        _click_visual(qapp, view, LINE_VISUAL)  # a newer selection (the line)
        assert _wait(qapp, lambda: _selected_token(view) not in (None, first))
        newer = _selected_token(view)
        before = _stream(model)
        next(a for a in old_menu.actions() if a.text() == "刪除").trigger()
        _pump(qapp, 20)
        assert _stream(model) == before and model.command_manager.undo_count == 0  # nothing written
        assert _selected_token(view) == newer  # and the newer selection is still the displayed one
    finally:
        _close(view, model, qapp)


def test_del_while_the_gate_is_held_is_consumed_and_writes_nothing(qapp, monkeypatch, tmp_path):
    controller, view, model = _start(qapp, monkeypatch, tmp_path)
    try:
        view.set_mode("vector")
        _click_visual(qapp, view, fitz.Point(170, 220))
        assert _wait(qapp, lambda: _selected_token(view) is not None)
        before = _stream(model)
        lease = model.write_gate.begin("vector_delete", model.get_active_session_id())
        try:
            event = _press_delete(view)
            _pump(qapp, 10)
        finally:
            lease.release()
        assert event.isAccepted()  # it must not fall through to the object delete
        assert _stream(model) == before and model.command_manager.undo_count == 0
    finally:
        _close(view, model, qapp)


def test_a_no_pick_click_whose_selection_died_clears_the_view(qapp, monkeypatch, tmp_path):
    controller, view, model = _start(qapp, monkeypatch, tmp_path)
    toasts: list[str] = []
    monkeypatch.setattr(controller, "_vector_toast", toasts.append)
    try:
        view.set_mode("vector")
        _click_visual(qapp, view, fitz.Point(170, 220))
        assert _wait(qapp, lambda: _selected_token(view) is not None)
        monkeypatch.setattr(model, "vector_select", lambda q: VectorSelectionInfo(
            q.page_num, 0, b"", 0, 0, None, supports_move=False, supports_delete=False, no_pick_reason="timed_out"))
        _click_visual(qapp, view, fitz.Point(70, 30))
        _pump(qapp, 10)
        assert toasts == ["這裡線條太密，請放大後再點"]
        assert _selected_token(view) is None  # token 0: the model's selection is gone, so the view shows none
    finally:
        _close(view, model, qapp)


@pytest.mark.parametrize(("reason", "message"), [
    ("timed_out", "這裡線條太密，請放大後再點"),
    ("unresolved", "無法判定這裡點到哪條線，請換個位置點選"),
])
def test_a_click_that_picks_nothing_for_a_reason_keeps_the_selection_and_says_why(qapp, monkeypatch, tmp_path, reason, message):
    controller, view, model = _start(qapp, monkeypatch, tmp_path)
    toasts: list[str] = []
    monkeypatch.setattr(controller, "_vector_toast", toasts.append)
    try:
        view.set_mode("vector")
        _click_visual(qapp, view, fitz.Point(170, 220))
        assert _wait(qapp, lambda: _selected_token(view) is not None)
        token = _selected_token(view)
        calls: list = []

        def no_pick(query):  # the model's answer for such a click: nothing picked, its live selection untouched
            calls.append(query)
            return VectorSelectionInfo(query.page_num, token, b"", 0, 0, None, supports_move=False,
                                       supports_delete=False, no_pick_reason=reason)

        monkeypatch.setattr(model, "vector_select", no_pick)
        _click_visual(qapp, view, fitz.Point(70, 30))
        _pump(qapp, 10)
        assert len(calls) == 1 and toasts == [message]
        assert _selected_token(view) == token and model.vector_selection_page(token) == 1  # view and model agree
        event = _press_delete(view)  # Del still deletes what is shown
        assert event.isAccepted()
        assert _wait(qapp, lambda: b"150 160 40 40 re f" not in _stream(model))
        assert b"20 370 m 120 370 l S" in _stream(model) and model.command_manager.undo_count == 1
    finally:
        _close(view, model, qapp)


def test_every_pump_of_a_delete_keeps_user_input_out(qapp, monkeypatch, tmp_path):
    """The contract: keys and clicks made while a delete works queue until it is done (verification review, mutant 1).  Every
    ``processEvents`` made between the key press and the publication carries ``ExcludeUserInputEvents``."""
    from PySide6.QtCore import QEventLoop

    from controller import pdf_controller as controller_module
    from model.vector_paths import commit_state as cs

    controller, view, model = _start(qapp, monkeypatch, tmp_path)
    try:
        view.set_mode("vector")
        _click_visual(qapp, view, LINE_VISUAL)
        assert _wait(qapp, lambda: _selected_token(view) is not None)
        monkeypatch.setattr(cs, "PACE_MS", 0.0)
        flags: list = []

        class Recorder(controller_module.QApplication):
            @staticmethod
            def processEvents(*args):  # noqa: N802 - Qt's name
                if model.write_gate.drafting:
                    flags.append(args[0] if args else QEventLoop.ProcessEventsFlag.AllEvents)

        with monkeypatch.context() as patch:
            patch.setattr(controller_module, "QApplication", Recorder)
            controller._on_vector_delete(_selected_token(view))
        assert model.command_manager.undo_count == 1 and flags
        assert all(flag & QEventLoop.ProcessEventsFlag.ExcludeUserInputEvents for flag in flags)
    finally:
        _close(view, model, qapp)


def test_del_with_no_vector_selection_is_not_consumed_by_the_vector_mode(qapp, monkeypatch, tmp_path):
    controller, view, model = _start(qapp, monkeypatch, tmp_path)
    try:
        view.set_mode("vector")
        assert _selected_token(view) is None
        assert view._ensure_vector_selection_manager().delete_pressed() is False
    finally:
        _close(view, model, qapp)


def test_the_controller_never_commits_a_vector_plan_without_a_lease():
    """Owner 11-27 (option A): commit_vector_plan without a lease stays a low-level model API, and the controller
    layer may only call it with lease=.  Since B7 drafts 3 the controller's flow is record_vector_delete (the model
    takes the lease and publishes document, history and index in one swap)."""
    offenders: list[str] = []
    for path in sorted((REPO_ROOT / "controller").glob("*.py")) + [REPO_ROOT / "main.py"]:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "commit_vector_plan":
                if not any(k.arg == "lease" for k in node.keywords):
                    offenders.append(f"{path.name}:{node.lineno}")
    assert offenders == []
    assert any(
        isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == "record_vector_delete"
        for n in ast.walk(ast.parse((REPO_ROOT / "controller" / "pdf_controller.py").read_text(encoding="utf-8")))
    ), "the controller has no vector delete flow"


def test_a_blank_click_clears_the_drawn_selection_through_the_real_model(qapp, monkeypatch, tmp_path):
    """Verification review r1 (injected defect D7 survived): a click on paper clears the model selection AND the
    view, so Del has nothing to act on and no stale box stays on screen.  No stub: the real vector_select runs."""
    controller, view, model = _start(qapp, monkeypatch, tmp_path)
    try:
        view.set_mode("vector")
        _click_visual(qapp, view, fitz.Point(170, 220))
        assert _wait(qapp, lambda: _selected_token(view) is not None)
        _click_visual(qapp, view, fitz.Point(260, 120))  # paper, far from the line and the square
        assert _wait(qapp, lambda: _selected_token(view) is None)
        before = _stream(model)
        _press_delete(view)
        _pump(qapp, 10)
        assert _stream(model) == before and model.command_manager.undo_count == 0
    finally:
        _close(view, model, qapp)
