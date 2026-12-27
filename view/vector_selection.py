"""View side of the vector delete and move (cards B7 and C1): the click, the Del key, the right-click entry and the drag
of the selection in the "vector" mode, and the highlight of what the controller reports as selected.

The view never calls the model.  It emits primitive-typed signals; the controller answers with
show_vector_selection / clear_vector_selection.  Every delete or Clear intent carries the token of the selection
that was DISPLAYED (drawn in the current scene, ``_displayed_token``) when the key was pressed or the menu was opened,
so an intent built on an older selection is recognised as stale by the controller instead of acting on whatever is
selected now.  ``sig_vector_clear(0)`` is an unconditional Clear (leaving the vector mode).
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import fitz
import shiboken6
from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QBrush, QColor, QPainterPath, QPen
from PySide6.QtWidgets import QGraphicsPathItem, QMenu

if TYPE_CHECKING:
    from utils.vector_selection_dto import VectorGeometry
    from view.pdf_view import PDFView

_CLICK_SLOP = 4.0  # scene pixels: a press and release closer than this is a click, not a drag
_MAX_GHOST_SEGMENTS = 4000  # a drag repaints the outline with every mouse move; beyond this it is drawn as a box
_HIT_TOLERANCE_PX = 3.0  # the click tolerance on screen, converted to page units with the render scale


class VectorSelectionManager:
    def __init__(self, view: PDFView) -> None:
        self._view = view
        self.token: int | None = None
        self.page_num: int = 0
        self.count: int = 0
        self.supports_delete: bool = False
        self._bbox: tuple[float, float, float, float] | None = None
        self._rect_item = None
        self._press_scene: QPointF | None = None
        self._outline: VectorGeometry | None = None  # what a drag moves (visual page coordinates); None = no drag
        self._drag_token: int | None = None  # the selection the held press started on
        self._ghost: QGraphicsPathItem | None = None  # the outline that follows the pointer
        self._swallow_release = False

    # ------------------------------------------------------------------ what the controller reports

    def set_selection(
        self, page_num: int, token: int, bbox, count: int, supports_delete: bool, movable: VectorGeometry | None = None,
    ) -> None:
        self.cancel_drag()
        self._outline = movable
        self.page_num, self.token, self.count = int(page_num), int(token), int(count)
        self.supports_delete = bool(supports_delete)
        self._bbox = tuple(float(v) for v in bbox) if bbox is not None else None  # type: ignore[assignment]
        self.redraw()

    def clear(self) -> None:
        self.cancel_drag()
        self.token, self.count, self.supports_delete, self._bbox = None, 0, False, None
        self._outline = None
        self._remove_item()

    def redraw(self) -> None:
        """Draw the highlight again (a scene rebuild deletes the C++ item and leaves the wrapper dangling)."""
        self._remove_item()
        view = self._view
        if self._bbox is None or getattr(view, "scene", None) is None or self.page_num <= 0:
            return
        if not getattr(view, "continuous_pages", True) and self.page_num - 1 != getattr(view, "current_page", -1):
            # single page (D32): the scene holds only the shown page (its offsets are 0), so a box of another page
            # would land on the wrong page; nothing is drawn and _displayed_token stays None (Del/menu act on nothing)
            return
        scene_rect = view._doc_rect_to_scene_rect(self.page_num - 1, fitz.Rect(*self._bbox))
        pen = QPen(QColor(220, 38, 38, 230), 2)
        pen.setCosmetic(True)
        item = view.scene.addRect(scene_rect, pen, QBrush(QColor(220, 38, 38, 36)))
        item.setZValue(21)
        self._rect_item = item

    def _remove_item(self) -> None:
        item, self._rect_item = self._rect_item, None
        self._drop(item)

    def _drop(self, item) -> None:
        if item is not None and shiboken6.isValid(item):
            try:
                self._view.scene.removeItem(item)
            except Exception:
                pass

    # ------------------------------------------------------------------ gestures

    def handle_press(self, event, scene_pos: QPointF) -> bool:
        if event.button() != Qt.LeftButton:
            return False
        self.cancel_drag()
        self._press_scene = QPointF(scene_pos)
        self._drag_token = None
        if self._outline is not None and not event.modifiers() & Qt.ShiftModifier:
            token = self._displayed_token()
            slop = _CLICK_SLOP
            if token is not None and self._rect_item.rect().adjusted(-slop, -slop, slop, slop).contains(scene_pos):
                self._drag_token = token  # becomes a drag once the pointer passes the slop
        event.accept()
        return True

    def handle_move(self, event, scene_pos: QPointF) -> bool:
        """While a press on the displayed selection is held: the outline of its movable part follows the pointer.  No
        model call; the delta is sent once, on release."""
        if self._press_scene is None or self._drag_token is None:
            return False
        if not event.buttons() & Qt.LeftButton or self._displayed_token() != self._drag_token:
            self.cancel_drag()  # the release went elsewhere, or the selection it started on is gone
            self._press_scene = self._drag_token = None
            return False
        offset = scene_pos - self._press_scene
        if self._ghost is None:
            if offset.manhattanLength() < _CLICK_SLOP:
                return True
            self._ghost = self._make_ghost()
        self._ghost.setPos(offset)
        event.accept()
        return True

    def cancel_drag(self) -> bool:
        """Take the moving outline away without moving anything (Esc, a new selection, a mode switch).  True when a
        drag was under way; its button release then does nothing."""
        ghost, self._ghost = self._ghost, None
        if ghost is None:
            return False
        self._drop(ghost)
        self._drag_token = None
        self._press_scene = None
        self._swallow_release = True
        return True

    def _make_ghost(self) -> QGraphicsPathItem:
        path = QPainterPath()
        page = self.page_num - 1
        origin = self._view._doc_rect_to_scene_rect(page, fitz.Rect(0, 0, 1, 1))
        x0, y0, sx, sy = origin.x(), origin.y(), origin.width(), origin.height()
        segments, dots = self._outline.segments, self._outline.dots
        if len(segments) <= _MAX_GHOST_SEGMENTS:
            for ax, ay, bx, by in segments.tolist():
                path.moveTo(x0 + ax * sx, y0 + ay * sy)
                path.lineTo(x0 + bx * sx, y0 + by * sy)
        elif len(segments):  # too many lines to repaint with every mouse move: their box
            low, high = segments.min(axis=0), segments.max(axis=0)
            left, top = float(min(low[0], low[2])), float(min(low[1], low[3]))
            right, bottom = float(max(high[0], high[2])), float(max(high[1], high[3]))
            path.addRect(x0 + left * sx, y0 + top * sy, (right - left) * sx, (bottom - top) * sy)
        for x, y in dots[:_MAX_GHOST_SEGMENTS].tolist():
            path.addEllipse(QPointF(x0 + x * sx, y0 + y * sy), 1.5, 1.5)
        pen = QPen(QColor(37, 99, 235, 230), 1.5)
        pen.setCosmetic(True)
        item = self._view.scene.addPath(path, pen)
        item.setZValue(22)
        return item

    def handle_release(self, event) -> bool:
        if event.button() != Qt.LeftButton:
            return False
        if self._swallow_release:
            self._swallow_release = False
            if self._press_scene is None:
                event.accept()
                return True
        if self._press_scene is None:
            return False
        start, self._press_scene = self._press_scene, None
        token, self._drag_token = self._drag_token, None
        end = self._view._event_scene_pos(event)
        event.accept()
        if self._ghost is not None:
            ghost, self._ghost = self._ghost, None
            scale = self._view._render_scale if self._view._render_scale > 0 else 1.0
            offset = end - start
            try:
                if token is not None and self._displayed_token() == token:
                    self._view.sig_vector_move.emit(token, offset.x() / scale, offset.y() / scale)
            finally:
                self._drop(ghost)  # answered: the highlight moved with the paths, or it never left (refused)
            return True
        if (end - start).manhattanLength() >= _CLICK_SLOP:
            return True  # a marquee is not part of this card
        page_idx, point = self._view._scene_pos_to_page_and_doc_point(end)
        scale = self._view._render_scale if self._view._render_scale > 0 else 1.0
        combine = "toggle" if event.modifiers() & Qt.ShiftModifier else "replace"
        # the drawn token (0: nothing drawn) lets a Shift-click extend only the selection the user can see (D32)
        drawn = self._displayed_token() or 0
        self._view.sig_vector_select.emit(
            page_idx + 1, float(point.x), float(point.y), _HIT_TOLERANCE_PX / scale, combine, int(drawn),
        )
        return True

    def _displayed_token(self) -> int | None:
        """The token of the selection DRAWN in the current scene, else None (B7 drafts 5, D32): a token whose
        highlight a scene rebuild deleted, or that was never drawn, is not one the user can see and act on."""
        item = self._rect_item
        if self.token is None or item is None or not shiboken6.isValid(item):
            return None
        scene = getattr(self._view, "scene", None)
        if scene is None or item.scene() is not scene:
            return None
        return int(self.token)

    def select_overlaps(self, with_nearby: bool = False) -> bool:
        token = self._displayed_token()
        if token is None:
            return False
        self._view.sig_vector_overlap.emit(token, with_nearby)
        return True

    def delete_pressed(self) -> bool:
        """Del / Backspace in the vector mode.  True (the key is consumed) whenever a vector selection is displayed,
        even if the controller refuses the delete: it must never fall through to the object delete.  A selection
        that is not drawn in the current scene fires nothing."""
        token = self._displayed_token()
        if token is None:
            return False
        self._view.sig_vector_delete.emit(token)
        return True

    # ------------------------------------------------------------------ right-click menu

    def build_menu(self) -> QMenu:
        """The menu for the selection displayed NOW; its actions keep this token (Clear too: a stale menu's Clear
        must not clear a newer selection)."""
        token = self._displayed_token()
        menu = QMenu()
        delete = menu.addAction("刪除")
        delete.setEnabled(token is not None and self.supports_delete)
        delete.triggered.connect(lambda _checked=False, t=token: self._view.sig_vector_delete.emit(int(t)) if t is not None else None)
        if token is not None and self.count == 1:
            for text, nearby in (("選取端點重合的直線\tO", False), ("選取重合和鄰近平行的直線\tShift+O", True)):
                overlap = menu.addAction(text)
                overlap.triggered.connect(lambda _checked=False, t=token, n=nearby: self._view.sig_vector_overlap.emit(t, n))
        clear = menu.addAction("取消選取")
        clear.setEnabled(token is not None)
        clear.triggered.connect(lambda _checked=False, t=token: self._view.sig_vector_clear.emit(int(t)) if t is not None else None)
        return menu

    def show_menu(self, pos) -> None:
        menu = self.build_menu()
        graphics_view = getattr(self._view, "graphics_view", None)
        menu.exec_(graphics_view.mapToGlobal(pos) if graphics_view is not None else pos)
