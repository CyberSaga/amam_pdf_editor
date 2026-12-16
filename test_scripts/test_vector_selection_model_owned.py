"""B7 drafts step 5 (D18, D32): the vector selection is model-owned per session, every user intent advances one
sequence, the planner freezes the mask before any callback, and Del / the menu act only on a selection drawn in the
current scene.  Qt waits are sleep + processEvents (D20), never QTest.qWait.  Red first."""

from __future__ import annotations

import dataclasses
import sys
import time
from pathlib import Path

import fitz
import numpy as np
import pytest
from PySide6.QtCore import QEvent, QObject, QPoint, QPointF, Qt, Signal
from PySide6.QtGui import QKeyEvent, QWheelEvent
from PySide6.QtTest import QTest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import main  # noqa: E402
from controller.vector_edit_coordinator import VectorEditCoordinator  # noqa: E402
from model.object_requests import VectorSelectionQuery  # noqa: E402
from model.pdf_model import PDFModel  # noqa: E402
from model.vector_paths.edit import plan_delete, selection_digest  # noqa: E402
from model.vector_paths.scan import scan_page  # noqa: E402

BODY = b"0 0 0 RG 1 w 20 370 m 120 370 l S 1 0 0 rg 150 160 40 40 re f"
SQUARE = fitz.Point(170, 220)  # the filled square, visual (top-left origin) page coordinates
LINE = fitz.Point(70, 30)  # on the line
TOL = 3.0


def _make_pdf(path: Path, pages: int = 1) -> str:
    doc = fitz.open()
    for _ in range(pages):
        page = doc.new_page(width=300, height=400)
        page.insert_text((5, 5), " ")
        doc.update_stream(page.get_contents()[0], BODY)
    doc.save(path)
    doc.close()
    return str(path)


def _index(model: PDFModel, page_num: int = 1):
    streams, frame, _capture = model.vector_page_source(page_num)
    return scan_page(list(streams), frame)


def _click(model: PDFModel, point: fitz.Point, combine: str = "replace", page_num: int = 1):
    return model.vector_select(VectorSelectionQuery(page_num, (point.x, point.y, point.x, point.y), TOL, "click", combine))


# ---------------------------------------------------------------------------------------------- model level


def test_plan_delete_freezes_the_mask_before_the_first_cancel_callback(tmp_path):
    model = PDFModel()
    model.open_pdf(_make_pdf(tmp_path / "a.pdf"))
    streams, frame, _capture = model.vector_page_source(1)
    index = scan_page(list(streams), frame)
    assert len(index.paths) == 2
    honest = np.array([False, True])  # the square
    expected = plan_delete(index, honest.copy(), streams)

    mask = honest.copy()
    calls: list[int] = []

    def mutating_cancel() -> bool:  # a caller that changes its own mask under the planner, on every call
        calls.append(1)
        mask[:] = [True, False]
        return False

    plan = plan_delete(index, mask, streams, cancel=mutating_cancel)
    assert calls, "the callback must run (the test would prove nothing otherwise)"
    assert plan.selection_digest == expected.selection_digest == selection_digest(honest)
    assert len(plan.ranges) == len(expected.ranges)
    for got, want in zip(plan.ranges, expected.ranges, strict=True):
        assert np.array_equal(got, want)
    assert plan.new_streams == expected.new_streams


@pytest.mark.parametrize(
    "bad",
    [
        pytest.param(lambda n: [False, True][:n], id="list"),
        pytest.param(lambda n: np.array([0, 1][:n], dtype=np.int64), id="int"),
        pytest.param(lambda n: np.zeros(n + 1, dtype=bool), id="shape"),
    ],
)
def test_plan_delete_validates_the_mask_before_any_callback(tmp_path, bad):
    model = PDFModel()
    model.open_pdf(_make_pdf(tmp_path / "a.pdf"))
    streams, frame, _capture = model.vector_page_source(1)
    index = scan_page(list(streams), frame)
    calls: list[int] = []
    with pytest.raises((TypeError, ValueError)):
        plan_delete(index, bad(len(index.paths)), streams, cancel=lambda: calls.append(1) or False)
    assert calls == []


def test_the_selection_is_a_frozen_versioned_state_of_the_session(tmp_path):
    model = PDFModel()
    model.open_pdf(_make_pdf(tmp_path / "a.pdf"))
    model.install_vector_index(1, _index(model))
    info = _click(model, SQUARE)
    assert info is not None and info.count == 1
    state = model._live_vector_selection()
    assert dataclasses.is_dataclass(state)
    with pytest.raises(dataclasses.FrozenInstanceError):
        state.token = 99  # type: ignore[misc]
    assert state.token == info.token and state.page_num == 1
    assert (state.session_id, state.handle_generation, state.content_revision) == model.published_revision()
    assert state.index is model.vector_index(1)
    assert not state.mask.flags.writeable
    assert model._active_session().vector_selection is state  # owned by the session (D26 shape)
    assert "_vector_selection" not in model.__dict__


def test_each_session_owns_its_selection_and_a_token_of_one_tab_is_dead_in_the_other(tmp_path):
    model = PDFModel()
    model.open_pdf(_make_pdf(tmp_path / "a.pdf"))
    sid_a = model.get_active_session_id()
    model.install_vector_index(1, _index(model))
    token_a = _click(model, SQUARE).token
    sid_b = model.open_pdf(_make_pdf(tmp_path / "b.pdf"), append=True)
    assert model.get_active_session_id() == sid_b != sid_a
    assert model.vector_selection_page(token_a) is None
    assert model.vector_plan_inputs(token_a) is None
    model.install_vector_index(1, _index(model))
    token_b = _click(model, LINE).token
    assert token_b != token_a
    model.activate_session(sid_a)
    assert model.vector_selection_page(token_b) is None  # B's token is dead in A
    assert model.vector_selection_page(token_a) == 1  # and B's click did not replace A's selection
    assert model.vector_selection_mask().tolist() == [False, True]


def test_install_vector_index_refuses_an_index_scanned_for_another_revision(tmp_path):
    model = PDFModel()
    model.open_pdf(_make_pdf(tmp_path / "a.pdf"))
    revision = model.published_revision()
    index = _index(model)
    model.edit_count = model.edit_count + 1  # an edit lands while the scan runs
    assert model.install_vector_index(1, index, expected_revision=revision) is False
    assert model.vector_index(1) is None
    assert model.install_vector_index(1, index, expected_revision=model.published_revision()) is True
    assert model.vector_index(1) is index


def test_clear_takes_an_optional_token_and_a_later_toggle_starts_from_nothing(tmp_path):
    model = PDFModel()
    model.open_pdf(_make_pdf(tmp_path / "a.pdf"))
    model.install_vector_index(1, _index(model))
    token = _click(model, SQUARE).token
    assert model.clear_vector_selection(token + 1000) is False  # a stale Clear keeps the live selection
    assert model.vector_selection_page(token) == 1
    assert model.clear_vector_selection(token) is True
    assert model.vector_selection_page(token) is None
    info = _click(model, LINE, combine="toggle")
    assert info.count == 1 and model.vector_selection_mask().tolist() == [True, False]  # only the new pick
    assert model.clear_vector_selection() is True  # unconditional
    assert model._live_vector_selection() is None


def test_a_combining_click_extends_only_the_selection_the_view_still_shows(tmp_path):
    """Review must-fix 1 (class fix): a Shift-click names the token the view has DRAWN; a live model selection with
    another token (its highlight was lost) is not extended, the click starts from an empty mask."""
    model = PDFModel()
    model.open_pdf(_make_pdf(tmp_path / "a.pdf"))
    model.install_vector_index(1, _index(model))
    token = _click(model, SQUARE).token

    def toggle(base_token: int):
        q = VectorSelectionQuery(1, (LINE.x, LINE.y, LINE.x, LINE.y), TOL, "click", "toggle", base_token=base_token)
        return model.vector_select(q)

    info = toggle(0)  # nothing drawn
    assert info.count == 1 and model.vector_selection_mask().tolist() == [True, False]
    toggle(info.token + 1000)  # a token that is not the live one: the line is toggled ON from empty, not off
    assert model.vector_selection_mask().tolist() == [True, False]
    token = _click(model, SQUARE).token
    toggle(token)  # the drawn selection is the live one: it is extended
    assert model.vector_selection_mask().tolist() == [True, True]


# ---------------------------------------------------------------------------------------------- the real window


class _FakeIndexer(QObject):
    """The coordinator's controller-facing surface; the test decides when (and whether) a scan answers."""

    index_progress = Signal(int, int)
    index_done = Signal(int, object)
    index_refused = Signal(int, str)

    def __init__(self) -> None:
        super().__init__()
        self.requests: list[int] = []
        self.cancels = 0
        self.busy = False

    def ensure_index(self, page_num: int) -> bool:
        self.requests.append(int(page_num))
        return True

    def cancel(self) -> None:
        self.cancels += 1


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


def _start(qapp, monkeypatch, tmp_path, *, pages: int = 1, fake: bool = False):
    monkeypatch.setenv("PDF_EDITOR_RENDER_WORKER", "thread")
    monkeypatch.setenv("PDF_EDITOR_VECTOR_EDIT", "1")
    startup = main.run(argv=[_make_pdf(tmp_path / "a.pdf", pages)], start_event_loop=False)
    controller, view, model = startup["controller"], startup["view"], startup["model"]
    view.show()
    _pump(qapp)
    indexer = _FakeIndexer() if fake else VectorEditCoordinator(controller, in_process=True)
    controller._vector_edit_coordinator = indexer
    return controller, view, model, indexer


def _mgr(view):
    return view._ensure_vector_selection_manager()


def _click_visual(qapp, view, point: fitz.Point, modifiers=Qt.NoModifier, page_idx: int = 0) -> None:
    scene = view._doc_rect_to_scene_rect(page_idx, fitz.Rect(point.x, point.y, point.x + 1, point.y + 1)).center()
    pos = view.graphics_view.mapFromScene(QPointF(scene))
    QTest.mouseClick(view.graphics_view.viewport(), Qt.LeftButton, modifiers, pos)
    qapp.processEvents()


def _stream(model, page_idx: int = 0) -> bytes:
    return b"".join(model.doc.xref_stream(x) for x in model.doc[page_idx].get_contents())


def _press_delete(view) -> QKeyEvent:
    event = QKeyEvent(QEvent.KeyPress, Qt.Key_Delete, Qt.NoModifier)
    view.keyPressEvent(event)
    return event


def _close(view, model, qapp) -> None:
    model.command_manager.mark_saved()
    model.edit_count = 0
    model.secure_save_required = False
    view.close()
    _pump(qapp, 0.05)
    qapp.setStyleSheet("")


def _select_square(qapp, view):
    view.set_mode("vector")
    _click_visual(qapp, view, SQUARE)
    assert _wait(qapp, lambda: _mgr(view).token is not None)
    return _mgr(view).token


def _drawn_rect(view):
    item = _mgr(view)._rect_item
    assert item is not None
    return item.rect()


def _expected_rect(view):
    return view._doc_rect_to_scene_rect(_mgr(view).page_num - 1, fitz.Rect(*_mgr(view)._bbox))


def _same_rect(a, b) -> bool:
    return all(abs(x - y) < 0.5 for x, y in zip(
        (a.x(), a.y(), a.width(), a.height()), (b.x(), b.y(), b.width(), b.height()), strict=True))


@pytest.mark.parametrize("route", ["continuous", "single_page", "wheel_rerender"])
def test_zoom_keeps_and_redraws_the_selection_and_del_deletes_what_is_drawn(qapp, monkeypatch, tmp_path, route):
    """OA-20261201-01 = A (owner 12-08): a zoom keeps the selection and redraws its box at the new scale; Delete
    deletes exactly the drawn selection."""
    controller, view, model, _ = _start(qapp, monkeypatch, tmp_path)
    try:
        if route == "single_page":
            view.continuous_pages = False
            view.sig_scale_changed.emit(0, view.scale)
            _pump(qapp, 0.5)
        token = _select_square(qapp, view)
        old_rect = _drawn_rect(view)
        if route == "wheel_rerender":
            scale = view.scale
            _ctrl_wheel(qapp, view)
            assert view.scale != scale  # the wheel zoom really ran
        else:
            view.sig_scale_changed.emit(0, view.scale * 1.5)  # the UI zoom entry (wired to change_scale)
            _pump(qapp, 0.5)
        assert model.vector_selection_page(token) == 1  # the model kept it ...
        assert _mgr(view)._displayed_token() == token  # ... and the view drew it again in the current scene
        new_rect = _drawn_rect(view)
        assert _same_rect(new_rect, _expected_rect(view))  # at the new scale
        assert new_rect.width() > old_rect.width() * 1.05
        _press_delete(view)
        assert _wait(qapp, lambda: b"150 160 40 40 re f" not in _stream(model))
        assert b"20 370 m 120 370 l S" in _stream(model) and model.command_manager.undo_count == 1
    finally:
        _close(view, model, qapp)


def test_a_scene_rebuild_leaves_no_displayed_token_and_del_is_not_fired(qapp, monkeypatch, tmp_path):
    controller, view, model, _ = _start(qapp, monkeypatch, tmp_path)
    try:
        token = _select_square(qapp, view)
        assert _mgr(view)._displayed_token() == token
        emitted: list[int] = []
        view.sig_vector_delete.connect(emitted.append)
        controller._rebuild_continuous_scene(0, reload_toc=False)  # deletes every scene item, the highlight too
        _pump(qapp, 0.3)
        assert _mgr(view)._displayed_token() is None
        assert _mgr(view).delete_pressed() is False and emitted == []
        menu = _mgr(view).build_menu()
        assert not any(a.isEnabled() for a in menu.actions() if a.text())
    finally:
        _close(view, model, qapp)


def test_clear_then_shift_click_selects_only_the_new_pick(qapp, monkeypatch, tmp_path):
    controller, view, model, _ = _start(qapp, monkeypatch, tmp_path)
    try:
        _select_square(qapp, view)
        menu = _mgr(view).build_menu()
        next(a for a in menu.actions() if a.text() == "取消選取").trigger()
        _pump(qapp, 0.1)
        assert _mgr(view).token is None and model._live_vector_selection() is None
        _click_visual(qapp, view, LINE, Qt.ShiftModifier)
        assert _wait(qapp, lambda: _mgr(view).token is not None)
        assert model.vector_selection_mask().tolist() == [True, False]  # the line alone, not line + square
    finally:
        _close(view, model, qapp)


def test_a_stale_menus_clear_keeps_the_newer_selection(qapp, monkeypatch, tmp_path):
    controller, view, model, _ = _start(qapp, monkeypatch, tmp_path)
    try:
        first = _select_square(qapp, view)
        old_menu = _mgr(view).build_menu()
        _click_visual(qapp, view, LINE)
        assert _wait(qapp, lambda: _mgr(view).token not in (None, first))
        newer = _mgr(view).token
        next(a for a in old_menu.actions() if a.text() == "取消選取").trigger()
        _pump(qapp, 0.1)
        assert _mgr(view).token == newer and _mgr(view)._displayed_token() == newer
        assert model.vector_selection_page(newer) == 1
    finally:
        _close(view, model, qapp)


def test_a_slow_scan_of_page_a_never_overrides_a_later_click_on_page_b(qapp, monkeypatch, tmp_path):
    controller, view, model, indexer = _start(qapp, monkeypatch, tmp_path, pages=2, fake=True)
    messages: list = []
    toasts: list[str] = []
    real_status = view.set_status_bar_override_message

    def status(message) -> None:
        messages.append(message)
        real_status(message)

    monkeypatch.setattr(view, "set_status_bar_override_message", status)
    monkeypatch.setattr(controller, "_vector_toast", toasts.append)
    try:
        view.set_mode("vector")
        model.install_vector_index(1, _index(model, 1))  # page 1 is cached, page 2 is not
        index_2 = _index(model, 2)
        controller._on_vector_select(2, SQUARE.x, SQUARE.y, TOL, "replace")  # A: a slow scan starts
        assert indexer.requests == [2]
        cancels = indexer.cancels
        controller._on_vector_select(1, LINE.x, LINE.y, TOL, "replace")  # B: a cache hit, answered at once
        token_b = _mgr(view).token
        assert token_b is not None and model.vector_selection_page(token_b) == 1
        assert indexer.cancels > cancels  # B superseded A's scan
        assert messages[-1] is None  # and A's "analysing" message went with it
        n_messages = len(messages)
        indexer.index_done.emit(2, index_2)  # A arrives late
        _pump(qapp, 0.1)
        assert model.vector_index(2) is None  # never installed
        assert _mgr(view).token == token_b and model.vector_selection_page(token_b) == 1
        assert len(messages) == n_messages  # the late answer touches no status message
        indexer.index_refused.emit(2, "TOO_LARGE")  # nor does a late refusal toast
        _pump(qapp, 0.1)
        assert toasts == [] and len(messages) == n_messages
    finally:
        _close(view, model, qapp)


def test_an_edit_during_the_scan_keeps_the_old_index_out(qapp, monkeypatch, tmp_path):
    controller, view, model, indexer = _start(qapp, monkeypatch, tmp_path, pages=2, fake=True)
    try:
        view.set_mode("vector")
        index_2 = _index(model, 2)
        controller._on_vector_select(2, SQUARE.x, SQUARE.y, TOL, "replace")
        assert indexer.requests == [2]
        model.edit_count = model.edit_count + 1  # an in-place edit: same session, same handle, new revision
        indexer.index_done.emit(2, index_2)
        _pump(qapp, 0.1)
        assert model.vector_index(2) is None
        assert _mgr(view).token is None and model._live_vector_selection() is None
    finally:
        _close(view, model, qapp)


def test_leaving_the_vector_mode_cancels_the_pending_scan(qapp, monkeypatch, tmp_path):
    controller, view, model, indexer = _start(qapp, monkeypatch, tmp_path, pages=2, fake=True)
    try:
        view.set_mode("vector")
        index_2 = _index(model, 2)
        controller._on_vector_select(2, SQUARE.x, SQUARE.y, TOL, "replace")
        cancels = indexer.cancels
        view.set_mode("browse")
        _pump(qapp, 0.1)
        assert indexer.cancels > cancels
        indexer.index_done.emit(2, index_2)
        _pump(qapp, 0.1)
        assert model.vector_index(2) is None and model._live_vector_selection() is None
    finally:
        _close(view, model, qapp)


def test_a_selection_does_not_survive_a_tab_round_trip(qapp, monkeypatch, tmp_path):
    controller, view, model, _ = _start(qapp, monkeypatch, tmp_path)
    try:
        token_a = _select_square(qapp, view)
        sid_a = model.get_active_session_id()
        before = _stream(model)
        controller.open_pdf(_make_pdf(tmp_path / "b.pdf"))
        _pump(qapp, 0.5)
        sid_b = model.get_active_session_id()
        assert sid_b != sid_a
        assert model.vector_selection_page(token_a) is None  # A's token is dead in B
        controller._switch_to_session_id(sid_a)
        _pump(qapp, 0.5)
        assert model.get_active_session_id() == sid_a
        assert model.vector_selection_page(token_a) is None  # the switch invalidated it
        assert _mgr(view)._displayed_token() is None
        view.set_mode("vector")
        _press_delete(view)
        controller._on_vector_delete(token_a)
        _pump(qapp, 0.3)
        assert _stream(model) == before and model.command_manager.undo_count == 0
    finally:
        _close(view, model, qapp)


# ------------------------------------------------------------------ review must-fixes (hidden selection, tab trips)


def _ctrl_wheel(qapp, view) -> None:
    vp = view.graphics_view.viewport()
    c = QPointF(vp.width() / 2, vp.height() / 2)
    event = QWheelEvent(c, vp.mapToGlobal(c.toPoint()).toPointF(), QPoint(0, 0), QPoint(0, 120),
                        Qt.NoButton, Qt.ControlModifier, Qt.NoScrollPhase, False)
    view._wheel_event(event)
    _pump(qapp, 0.8)  # the 300 ms debounce, then sig_request_rerender -> _on_request_rerender


@pytest.mark.parametrize("route", ["change_scale", "wheel_rerender"])
def test_zoom_then_shift_click_combines_with_the_kept_selection(qapp, monkeypatch, tmp_path, route):
    controller, view, model, _ = _start(qapp, monkeypatch, tmp_path)
    try:
        token = _select_square(qapp, view)
        if route == "wheel_rerender":
            _ctrl_wheel(qapp, view)
        else:
            view.sig_scale_changed.emit(0, view.scale * 1.5)
            _pump(qapp, 0.5)
        assert _mgr(view)._displayed_token() == token
        _click_visual(qapp, view, LINE, Qt.ShiftModifier)
        assert _wait(qapp, lambda: _mgr(view).token not in (None, token))
        assert model.vector_selection_mask().tolist() == [True, True]  # the redrawn square and the line
        assert _mgr(view)._displayed_token() == _mgr(view).token
    finally:
        _close(view, model, qapp)


def test_delete_on_an_encrypted_pdf_is_refused_with_the_owner_sentence_and_no_plain_copy(qapp, monkeypatch, tmp_path):
    """Acceptance row 加密檔 (owner 11-28): Delete on an encrypted PDF is refused with the reason sentence and no
    unencrypted copy appears on disk."""
    import tempfile

    src = tmp_path / "plain_src.pdf"
    _make_pdf(src)
    enc = tmp_path / "enc.pdf"
    doc = fitz.open(str(src))
    doc.save(str(enc), encryption=fitz.PDF_ENCRYPT_AES_256, user_pw="u", owner_pw="o")
    doc.close()
    src.unlink()
    scratch = tmp_path / "tmpdir"
    scratch.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(scratch))
    controller, view, model, _ = _start(qapp, monkeypatch, tmp_path)
    toasts: list[str] = []
    monkeypatch.setattr(controller, "_vector_toast", toasts.append)
    monkeypatch.setattr(controller, "_ask_password_after", lambda exc, path: "u")
    try:
        controller.open_pdf(str(enc))
        _pump(qapp, 0.5)
        assert model.doc is not None and model.doc.is_pdf
        token = _select_square(qapp, view)
        before = _stream(model)
        _press_delete(view)
        _pump(qapp, 0.5)
        assert toasts == ["這一頁或這份文件目前無法用這種方式編輯向量線條。"]
        assert _stream(model) == before and model.command_manager.undo_count == 0
        assert token is not None
        plain = []
        for path in [*scratch.rglob("*"), *tmp_path.glob("*")]:
            if path.is_file() and path.read_bytes()[:5] == b"%PDF-":
                probe = fitz.open(str(path))
                try:
                    if not probe.needs_pass:
                        plain.append(path.name)
                finally:
                    probe.close()
        assert plain == ["a.pdf"]  # only the plain file the test window opened first
    finally:
        _close(view, model, qapp)


def test_single_page_round_trip_then_shift_click_starts_from_the_new_pick(qapp, monkeypatch, tmp_path):
    controller, view, model, _ = _start(qapp, monkeypatch, tmp_path, pages=2)
    try:
        view.continuous_pages = False
        view.sig_scale_changed.emit(0, view.scale)
        _pump(qapp, 0.5)
        _select_square(qapp, view)
        controller.change_page(1)  # display_page clears the scene: the highlight is gone, the model selection not
        _pump(qapp, 0.5)
        controller.change_page(0)
        _pump(qapp, 0.5)
        assert _mgr(view)._displayed_token() is None
        _click_visual(qapp, view, LINE, Qt.ShiftModifier)
        assert _wait(qapp, lambda: _mgr(view)._displayed_token() is not None)
        assert model.vector_selection_mask().tolist() == [True, False]
    finally:
        _close(view, model, qapp)


@pytest.mark.parametrize("route", ["change_scale", "wheel_rerender"])
def test_a_zoom_keeps_the_click_awaiting_its_page_scan_and_answers_it_afterwards(qapp, monkeypatch, tmp_path, route):
    controller, view, model, indexer = _start(qapp, monkeypatch, tmp_path, pages=2, fake=True)
    try:
        view.set_mode("vector")
        index_2 = _index(model, 2)
        controller._on_vector_select(2, SQUARE.x, SQUARE.y, TOL, "replace")  # page 2 is not scanned yet
        assert indexer.requests == [2]
        cancels = indexer.cancels
        if route == "change_scale":
            view.sig_scale_changed.emit(0, view.scale * 1.5)
        else:
            controller._on_request_rerender()
        _pump(qapp, 0.5)
        assert indexer.cancels == cancels and controller._vector_pending is not None  # the zoom kept the scan
        indexer.index_done.emit(2, index_2)
        assert _wait(qapp, lambda: _mgr(view)._displayed_token() is not None)  # answered, drawn in the zoomed scene
    finally:
        _close(view, model, qapp)


def test_opening_a_tab_during_a_scan_cancels_it_and_a_late_refusal_is_silent(qapp, monkeypatch, tmp_path):
    controller, view, model, indexer = _start(qapp, monkeypatch, tmp_path, pages=2, fake=True)
    toasts: list[str] = []
    monkeypatch.setattr(controller, "_vector_toast", toasts.append)
    try:
        view.set_mode("vector")
        controller._on_vector_select(2, SQUARE.x, SQUARE.y, TOL, "replace")
        cancels = indexer.cancels
        controller.open_pdf(_make_pdf(tmp_path / "b.pdf", 2))
        _pump(qapp, 0.5)
        assert indexer.cancels > cancels and controller._vector_pending is None
        indexer.index_refused.emit(2, "TOO_LARGE")
        _pump(qapp, 0.1)
        assert toasts == []  # no toast about tab A's page in tab B
    finally:
        _close(view, model, qapp)


def test_open_then_close_a_tab_during_a_scan_never_applies_the_old_click(qapp, monkeypatch, tmp_path):
    controller, view, model, indexer = _start(qapp, monkeypatch, tmp_path, pages=2, fake=True)
    try:
        view.set_mode("vector")
        sid_a = model.get_active_session_id()
        rev_a = model.published_revision()
        index_2 = _index(model, 2)
        controller._on_vector_select(2, SQUARE.x, SQUARE.y, TOL, "replace")
        controller.open_pdf(_make_pdf(tmp_path / "b.pdf", 2))
        _pump(qapp, 0.5)
        sid_b = model.get_active_session_id()
        assert sid_b != sid_a
        monkeypatch.setattr(controller, "_confirm_close_session", lambda sid: True)
        controller.on_tab_close_requested([model.get_session_id_by_index(i) for i in range(2)].index(sid_b))
        _pump(qapp, 0.5)
        assert model.get_active_session_id() == sid_a and model.published_revision() == rev_a
        indexer.index_done.emit(2, index_2)  # the click made in A before the round trip answers now
        _pump(qapp, 0.2)
        assert model.vector_index(2) is None and model.live_vector_selection_token() is None
        assert _mgr(view).token is None
    finally:
        _close(view, model, qapp)


# ------------------------------------------------------------------ round 2: single page and the process render route


def _attach_process_backend(controller, view):
    """The process render route with a scripted backend (test_page_render_process's), so a single-page render is
    asynchronous: the pixels of a zoom arrive after change_scale returned."""
    from controller.page_render_coordinator import PageRenderCoordinator
    from test_scripts.test_page_render_process import Backend

    backend = Backend()
    controller._render_client = backend
    controller._render_owner = "test-owner"
    backend.release_owner = lambda owner: None
    backend.release_document = lambda *args: None
    controller._page_render_coordinator = PageRenderCoordinator(
        result_consumer=controller._consume_page_render_image,
        failure_consumer=controller._on_page_render_failed,
        identity_matches=controller._page_render_identity_matches,
        backend=backend, owner="test-owner", parent=view)
    controller._drop_render_cache_for_session(controller.model.get_active_session_id())
    return backend


def _deliver(backend, w: int = 100, h: int = 150) -> None:
    from PySide6.QtGui import QImage

    from src.render_worker.process_client import JobOutcome

    image = QImage(w, h, QImage.Format.Format_RGB888)
    image.fill(0xFFFFFF)
    backend.job_done.emit(backend.jobs[-1].job_id, JobOutcome("image", image))


def _single_page(qapp, controller, view, route: str):
    view.continuous_pages = False
    backend = _attach_process_backend(controller, view) if route == "process" else None
    controller.show_page(0)
    if backend is not None:
        _deliver(backend)
    _pump(qapp, 0.3)
    return backend


@pytest.mark.parametrize("route", ["thread", "process"])
def test_a_single_page_scan_answer_for_a_page_no_longer_shown_draws_and_selects_nothing(qapp, monkeypatch, tmp_path, route):
    """Round-2 must-fix 1: a click on page 1 whose scan answers after the user turned to page 2 installs the index
    but drops the click (no selection, no toast); Del then deletes nothing on either page."""
    controller, view, model, indexer = _start(qapp, monkeypatch, tmp_path, pages=2, fake=True)
    toasts: list[str] = []
    monkeypatch.setattr(controller, "_vector_toast", toasts.append)
    try:
        backend = _single_page(qapp, controller, view, route)
        view.set_mode("vector")
        index_1 = _index(model, 1)
        controller._on_vector_select(1, SQUARE.x, SQUARE.y, TOL, "replace", 0)  # page 1 is not scanned yet
        assert indexer.requests == [1]
        controller.change_page(1)  # the user turns to page 2 while the scan runs (navigation keeps scans)
        if backend is not None:
            _deliver(backend)
        _pump(qapp, 0.3)
        assert view.current_page == 1 and controller._vector_pending is not None
        indexer.index_done.emit(1, index_1)
        _pump(qapp, 0.2)
        assert model.vector_index(1) is index_1  # the index is kept for the next click on page 1
        assert model.live_vector_selection_token() is None and _mgr(view)._displayed_token() is None
        emitted: list[int] = []
        view.sig_vector_delete.connect(emitted.append)
        pages_before = (_stream(model, 0), _stream(model, 1))
        _press_delete(view)
        _pump(qapp, 0.3)
        assert emitted == [] and (_stream(model, 0), _stream(model, 1)) == pages_before
        assert toasts == []
    finally:
        _close(view, model, qapp)


def test_a_single_page_scan_refusal_for_a_page_no_longer_shown_is_silent(qapp, monkeypatch, tmp_path):
    controller, view, model, indexer = _start(qapp, monkeypatch, tmp_path, pages=2, fake=True)
    toasts: list[str] = []
    monkeypatch.setattr(controller, "_vector_toast", toasts.append)
    try:
        _single_page(qapp, controller, view, "thread")
        view.set_mode("vector")
        controller._on_vector_select(1, SQUARE.x, SQUARE.y, TOL, "replace", 0)
        controller.change_page(1)
        _pump(qapp, 0.3)
        indexer.index_refused.emit(1, "TOO_LARGE")
        _pump(qapp, 0.1)
        assert toasts == [] and controller._vector_pending is None
    finally:
        _close(view, model, qapp)


def test_the_view_never_draws_a_selection_of_a_page_it_does_not_show_in_single_page(qapp, monkeypatch, tmp_path):
    controller, view, model, _ = _start(qapp, monkeypatch, tmp_path, pages=2)
    try:
        _single_page(qapp, controller, view, "thread")
        view.set_mode("vector")
        view.show_vector_selection(2, 99, (150.0, 200.0, 190.0, 240.0), 1, True)  # page 2 while page 1 is shown
        assert _mgr(view)._displayed_token() is None
        assert _mgr(view).delete_pressed() is False
    finally:
        _close(view, model, qapp)


def test_a_process_route_single_page_zoom_keeps_the_box_after_the_async_pixels(qapp, monkeypatch, tmp_path):
    controller, view, model, _ = _start(qapp, monkeypatch, tmp_path)
    try:
        backend = _single_page(qapp, controller, view, "process")
        view.set_mode("vector")
        model.install_vector_index(1, _index(model, 1))
        controller._on_vector_select(1, SQUARE.x, SQUARE.y, TOL, "replace", 0)
        token = _mgr(view).token
        assert token is not None and _mgr(view)._displayed_token() == token
        old = _drawn_rect(view)
        n_jobs = len(backend.jobs)
        controller.change_scale(0, view.scale * 1.5)
        assert len(backend.jobs) > n_jobs  # the zoom took the asynchronous route
        _deliver(backend, 150, 225)  # the pixels of the new scale arrive afterwards
        _pump(qapp, 0.2)
        assert _mgr(view)._displayed_token() == token
        assert _same_rect(_drawn_rect(view), _expected_rect(view))
        assert _drawn_rect(view).width() > old.width() * 1.05
        _press_delete(view)
        assert _wait(qapp, lambda: b"150 160 40 40 re f" not in _stream(model))
        assert b"20 370 m 120 370 l S" in _stream(model)
    finally:
        _close(view, model, qapp)


def test_a_selection_follows_its_page_and_a_zoom_on_that_page_draws_it_again(qapp, monkeypatch, tmp_path):
    """Round-2 decision (finding 3): a selection follows its page; when its page is the one shown, a zoom redraws it,
    so what Delete acts on is always drawn."""
    controller, view, model, _ = _start(qapp, monkeypatch, tmp_path, pages=2)
    try:
        _single_page(qapp, controller, view, "thread")
        view.set_mode("vector")
        model.install_vector_index(1, _index(model, 1))
        controller._on_vector_select(1, SQUARE.x, SQUARE.y, TOL, "replace", 0)
        token = _mgr(view).token
        controller.change_page(1)
        _pump(qapp, 0.2)
        controller.change_scale(1, view.scale * 1.5)  # a zoom on page 2: page 1's selection is not drawn
        _pump(qapp, 0.2)
        assert _mgr(view)._displayed_token() is None
        controller.change_page(0)
        _pump(qapp, 0.2)
        assert _mgr(view)._displayed_token() is None  # a page turn does not redraw
        controller.change_scale(0, view.scale * 1.2)  # a zoom on its page draws it again
        _pump(qapp, 0.2)
        assert _mgr(view)._displayed_token() == token
        assert _same_rect(_drawn_rect(view), _expected_rect(view))
        _press_delete(view)
        assert _wait(qapp, lambda: b"150 160 40 40 re f" not in _stream(model, 0))
        assert b"150 160 40 40 re f" in _stream(model, 1)
    finally:
        _close(view, model, qapp)
