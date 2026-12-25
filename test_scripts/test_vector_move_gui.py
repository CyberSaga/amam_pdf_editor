"""Lane A5, CAD M2 Move, the drag in a real window (main.run): outline while held, one edit on release."""

from __future__ import annotations

import sys
from pathlib import Path

import fitz
import pytest
from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtTest import QTest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from test_scripts.test_vector_delete_wiring import (  # noqa: E402
    _click_visual,
    _close,
    _pump,
    _selected_token,
    _start,
    _stream,
    _wait,
)

SQUARE = fitz.Point(170, 220)  # the middle of the filled square, visual page coordinates


@pytest.fixture
def window(qapp, monkeypatch, tmp_path):
    monkeypatch.setenv("PDF_EDITOR_VECTOR_MOVE", "1")
    controller, view, model = _start(qapp, monkeypatch, tmp_path)
    try:
        view.set_mode("vector")
        _click_visual(qapp, view, SQUARE)
        assert _wait(qapp, lambda: _selected_token(view) is not None)
        yield qapp, controller, view, model
    finally:
        _close(view, model, qapp)


def _at(view, point: fitz.Point) -> QPoint:
    scene = view._doc_rect_to_scene_rect(0, fitz.Rect(point.x, point.y, point.x + 1, point.y + 1)).topLeft()
    return view.graphics_view.mapFromScene(QPointF(scene))


def _hold(window, dx: float, dy: float, start: fitz.Point = SQUARE):
    """Press and move with the button held; returns the release position."""
    qapp, _controller, view, _model = window
    port = view.graphics_view.viewport()
    begin, end = _at(view, start), _at(view, fitz.Point(start.x + dx, start.y + dy))
    QTest.mousePress(port, Qt.LeftButton, Qt.NoModifier, begin)
    from PySide6.QtCore import QEvent
    from PySide6.QtGui import QMouseEvent

    for pos in ((begin + end) / 2, end):
        qapp.sendEvent(port, QMouseEvent(
            QEvent.MouseMove, QPointF(pos), QPointF(port.mapToGlobal(pos)), Qt.NoButton, Qt.LeftButton, Qt.NoModifier,
        ))
    return end


def _release(window, pos) -> None:
    qapp, _controller, view, _model = window
    QTest.mouseRelease(view.graphics_view.viewport(), Qt.LeftButton, Qt.NoModifier, pos)
    _pump(qapp, 10)


def _square(model) -> fitz.Rect:
    return fitz.Rect(model.doc[0].get_drawings()[1]["rect"])


def _manager(view):
    return view._ensure_vector_selection_manager()


def test_a_drag_moves_the_selection_once_keeps_it_selected_and_undoes(window) -> None:
    qapp, controller, view, model = window
    before, start = _stream(model), _square(model)
    pos = _hold(window, 30, 20)
    ghost = _manager(view)._ghost
    assert ghost is not None and ghost.pos().manhattanLength() > 0
    assert _stream(model) == before and model.command_manager.undo_count == 0  # nothing is written while held
    _release(window, pos)
    assert _manager(view)._ghost is None
    moved = _square(model)
    assert (moved.x0 - start.x0, moved.y0 - start.y0) == pytest.approx((30, 20), abs=1.0)  # one pointer pixel
    assert model.command_manager.undo_count == 1
    assert _selected_token(view) == model.live_vector_selection_token() is not None
    controller.undo()
    _pump(qapp, 10)
    assert _stream(model) == before


def test_escape_cancels_the_drag_and_its_release_does_nothing(window) -> None:
    _qapp, _controller, view, model = window
    before, token = _stream(model), _selected_token(view)
    pos = _hold(window, 30, 20)
    assert view._handle_escape() is True
    assert _manager(view)._ghost is None
    _release(window, pos)
    assert _stream(model) == before and _selected_token(view) == token
    _release(window, _hold(window, 30, 20))  # the next drag works
    assert _stream(model) != before


def test_a_drag_that_starts_outside_the_selection_moves_nothing(window) -> None:
    _qapp, _controller, view, model = window
    before = _stream(model)
    _release(window, _hold(window, 30, 20, start=fitz.Point(60, 120)))
    assert _stream(model) == before


def test_a_refused_drag_snaps_back_and_keeps_the_selection(window, monkeypatch) -> None:
    _qapp, controller, view, model = window
    said: list[str] = []
    monkeypatch.setattr(controller, "_vector_toast", said.append)
    before, token = _stream(model), _selected_token(view)

    def refuse(*_args):
        raise ValueError("nothing movable is selected")

    monkeypatch.setattr(model, "plan_vector_move", refuse)
    _release(window, _hold(window, 30, 20))
    assert said and _stream(model) == before
    assert _manager(view)._ghost is None and _selected_token(view) == token


def test_leaving_the_mode_during_a_drag_drops_it(window) -> None:
    _qapp, _controller, view, model = window
    before = _stream(model)
    pos = _hold(window, 30, 20)
    view.set_mode("browse")
    assert _manager(view)._ghost is None
    _release(window, pos)
    assert _stream(model) == before


def test_a_selection_that_cannot_move_starts_no_drag(window) -> None:
    _qapp, _controller, view, model = window
    before, manager = _stream(model), _manager(view)
    manager.set_selection(1, manager.token, (150, 200, 190, 240), 1, True)  # no movable part reported
    pos = _hold(window, 30, 20)
    assert manager._ghost is None
    _release(window, pos)
    assert _stream(model) == before


def test_moving_is_off_until_it_is_switched_on(window, monkeypatch) -> None:
    """The owner switched on the delete (OA-20261223-02), not the move: without its own switch a drag does nothing."""
    qapp, controller, view, model = window
    monkeypatch.delenv("PDF_EDITOR_VECTOR_MOVE")
    before = _stream(model)
    _release(window, _hold(window, 30, 20))  # a drag that was already possible: the controller refuses it as well
    assert _stream(model) == before and model.command_manager.undo_count == 0
    _click_visual(qapp, view, SQUARE)
    assert _wait(qapp, lambda: _selected_token(view) is not None)
    pos = _hold(window, 30, 20)
    assert _manager(view)._ghost is None  # nothing to drag is offered
    _release(window, pos)
    assert _stream(model) == before
    controller._on_vector_delete(_selected_token(view))  # the delete stays on
    assert _stream(model) != before


@pytest.mark.parametrize("edit, move, expected", [
    ({}, {}, False), ({}, {"PDF_EDITOR_VECTOR_MOVE": "1"}, True), ({}, {"PDF_EDITOR_VECTOR_MOVE": " On "}, True),
    ({}, {"PDF_EDITOR_VECTOR_MOVE": "0"}, False), ({}, {"PDF_EDITOR_VECTOR_MOVE": "maybe"}, False),
    ({"PDF_EDITOR_VECTOR_EDIT": "0"}, {"PDF_EDITOR_VECTOR_MOVE": "1"}, False),
])
def test_the_move_switch(edit, move, expected) -> None:
    from utils.feature_flags import vector_move_enabled

    assert vector_move_enabled({**edit, **move}) is expected
