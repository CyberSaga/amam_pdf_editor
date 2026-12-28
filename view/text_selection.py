"""Text-selection subsystem (R3.7 god-module decomposition seam — second view seam).

The browse-mode text-selection / highlight / copy methods extracted out of the PDFView
god-class into ``TextSelectionManager``, mirroring ``TextEditManager`` (view/text_editing.py)
and ``ObjectSelectionManager`` (view/object_selection.py, R3.6): a plain helper holding
``self._view`` (a back-reference to the PDFView). It reads/writes view state via
``self._view.<attr>``. There are NO Qt signals (selection is local; copy uses QClipboard).
PDFView keeps 1-line delegating wrappers for the 12 verbs (mouse handlers, context menu,
keyPress/menu QActions, the controller, and tests call them) + an ``_ensure_text_selection_manager()``
lazy accessor.

Scope note (approach X): this seam moves the METHODS only. The ~17 selection-state attrs
(`_text_selection_*`, `_selected_text_*`) and the three mouse handlers stay on PDFView for now
(manager reaches them via ``self._view``); state migration lands with the R3.8 handler refactor.

R3.7 hardening (2026-06-18): the selection-rect / extra-line-rect cleanup now guards with
``shiboken6.isValid(item)`` (mirroring ObjectSelectionManager) instead of relying on a broad
``try/except`` around ``item.scene()`` to absorb the RuntimeError a scene.clear()-freed wrapper
raises. Behavior-identical (both were crash-safe); the explicit validity test replaces
exception-as-control-flow and unifies the two selection managers. Covered by
``test_text_selection_cleanup_guard.py``.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

import fitz
import shiboken6
from PySide6.QtCore import QEvent, QPoint, QPointF, QRectF
from PySide6.QtGui import QBrush, QColor, QMouseEvent, QPen
from PySide6.QtWidgets import QApplication, QGraphicsView

from model.object_requests import TEXT_LOOKUP_PENDING
from utils.qt_deferred import call_later

if TYPE_CHECKING:
    from view.pdf_view import PDFView, PendingTextClick


_NUMERIC_TOKEN_SEPARATORS = {".", ",", "/"}

#: A browse drag on a page still being analysed waits this long for the text index; then it pans, so a
#: page that takes seconds to analyse can still be moved.  An ordinary page is ready in about 150 ms.
PENDING_DRAG_MS = 700


@dataclass
class _PendingDrag:
    """A browse drag begun before the page's text index was ready: a selection if it began on text,
    else a pan.  ``end`` is the pointer in page coordinates, so a zoom meanwhile does not move it."""

    click: PendingTextClick
    press: QMouseEvent
    move: QMouseEvent | None = None
    release: QMouseEvent | None = None
    end: fitz.Point | None = None


def _copy_mouse_event(event: QMouseEvent) -> QMouseEvent:
    """``event`` as it is now: Qt reuses the object it delivered."""
    return QMouseEvent(
        event.type(), event.position(), event.globalPosition(), event.button(), event.buttons(), event.modifiers()
    )


def numeric_token_bounds(text: str, index: int) -> tuple[int, int] | None:
    """Return the half-open numeric token containing ``index``."""
    if not text or index < 0 or index >= len(text):
        return None
    if text[index] == "-" and index + 1 < len(text) and text[index + 1].isdigit():
        index += 1
    if not (text[index].isdigit() or text[index] in _NUMERIC_TOKEN_SEPARATORS):
        return None

    allowed = _NUMERIC_TOKEN_SEPARATORS
    start = index
    while start > 0 and (text[start - 1].isdigit() or text[start - 1] in allowed):
        start -= 1
    end = index + 1
    while end < len(text) and (text[end].isdigit() or text[end] in allowed):
        end += 1
    while start < end and not text[start].isdigit():
        start += 1
    while end > start and not text[end - 1].isdigit():
        end -= 1
    if start >= end:
        return None
    if start > 0 and text[start - 1] == "-":
        before_minus = text[start - 2] if start >= 2 else ""
        if not (before_minus.isdigit() or before_minus in allowed):
            start -= 1
    return start, end


class TextSelectionManager:
    def __init__(self, view: PDFView) -> None:
        self._view = view
        self._browse_text_cursor_active = False
        self._text_selection_active = False
        self._text_selection_page_idx = None
        self._text_selection_start_scene_pos = None
        self._text_selection_rect_item = None
        self._text_selection_live_doc_rect = None
        self._text_selection_live_text = ""
        self._text_selection_last_scene_pos = None
        self._text_selection_start_span_id = None
        self._text_selection_start_hit_info = None
        self._selected_text_rect_doc = None
        self._selected_text_page_idx = None
        self._selected_text_cached = ""
        self._selected_text_hit_info = None
        self._selected_text_from_drag = False
        self._text_selection_start_doc_point = None
        self._text_selection_extra_rect_items = []
        self._pending_drag: _PendingDrag | None = None

    def _selected_text_has_context(self) -> bool:
        return bool(
            getattr(self._view, "current_mode", "browse") == "browse"
            and (
                getattr(self, "_selected_text_cached", "")
                or getattr(self, "_selected_text_rect_doc", None) is not None
            )
        )


    def _select_numeric_token_at_scene_pos(self, scene_pos: QPointF) -> bool:
        if getattr(self._view, "current_mode", "browse") != "browse":
            return False
        controller = getattr(self._view, "controller", None)
        if controller is None:
            return False
        try:
            page_idx, doc_point = self._view._scene_pos_to_page_and_doc_point(scene_pos)
            context = controller.lookup_char_context_at_point(page_idx + 1, doc_point)
        except Exception:
            return False
        if context is TEXT_LOOKUP_PENDING or context is None:
            return False  # pending: the controller says so in the status bar; nothing is selected
        text, hit_index, char_rects = context
        bounds = numeric_token_bounds(text, hit_index)
        if bounds is None:
            return False
        start, end = bounds
        selected_rects = [fitz.Rect(rect) for rect in char_rects[start:end]]
        if not selected_rects:
            return False
        selected_bounds = fitz.Rect(selected_rects[0])
        for rect in selected_rects[1:]:
            selected_bounds.include_rect(rect)

        self._view._clear_text_selection()
        self._text_selection_page_idx = page_idx
        self._selected_text_page_idx = page_idx
        self._selected_text_rect_doc = selected_bounds
        self._selected_text_cached = text[start:end]
        self._selected_text_from_drag = False
        try:
            hit_info = controller.lookup_text_at_point(
                page_idx + 1,
                doc_point,
                allow_fallback=False,
            )
            self._selected_text_hit_info = None if hit_info is TEXT_LOOKUP_PENDING else hit_info
        except Exception:
            self._selected_text_hit_info = None
        pen = QPen(QColor(30, 120, 255, 220), 1)
        brush = QBrush(QColor(30, 120, 255, 35))
        self._text_selection_rect_item = self._view.scene.addRect(
            self._view._doc_rect_to_scene_rect(page_idx, selected_bounds),
            pen,
            brush,
        )
        self._text_selection_rect_item.setZValue(20)
        self._view._sync_text_property_panel_state()
        return True

    def _start_text_selection(self, scene_pos: QPointF, page_idx: int) -> None:
        self._view._clear_hover_highlight()
        self._view._reset_browse_hover_cursor()
        self._view._clear_text_selection()
        start_pos = self._view._clamp_scene_point_to_page(scene_pos, page_idx)
        try:
            hit_page_idx, doc_point = self._view._scene_pos_to_page_and_doc_point(start_pos)
            if hit_page_idx != page_idx:
                return
            start_hit = self._view.controller.lookup_text_at_point(
                page_idx + 1,
                doc_point,
                allow_fallback=False,
            )
        except Exception:
            start_hit = None
        if start_hit is TEXT_LOOKUP_PENDING:
            return  # a miss: no selection starts, nothing replays when the page is ready
        if start_hit is None or not getattr(start_hit, "target_span_id", None):
            return
        self._text_selection_active = True
        self._text_selection_page_idx = page_idx
        self._text_selection_start_scene_pos = start_pos
        self._text_selection_live_doc_rect = None
        self._text_selection_live_text = ""
        self._text_selection_last_scene_pos = None
        # The drag starts at the word under the press (``hit_span_id``); for a
        # grouped show ``target_span_id`` is its first word -- the edit target,
        # kept in ``_text_selection_start_hit_info`` (F16-COPY-1).
        self._text_selection_start_span_id = (
            getattr(start_hit, "hit_span_id", None) or start_hit.target_span_id
        )
        self._text_selection_start_hit_info = start_hit
        self._text_selection_start_doc_point = doc_point
        pen = QPen(QColor(30, 120, 255, 220), 1)
        brush = QBrush(QColor(30, 120, 255, 35))
        rect = QRectF(start_pos, start_pos).normalized()
        self._text_selection_rect_item = self._view.scene.addRect(rect, pen, brush)
        self._text_selection_rect_item.setZValue(20)
        # Live highlight should only appear after snapping to actual text bounds.
        self._text_selection_rect_item.setVisible(False)
        self._text_selection_extra_rect_items = []

    def hold_pending_drag(self, click: PendingTextClick, event: QMouseEvent) -> None:
        """Keep a browse press on a page still being analysed (``click`` is the view's record of it)."""
        self._pending_drag = _PendingDrag(click, _copy_mouse_event(event))
        call_later(self._view, PENDING_DRAG_MS, lambda: self.pan_pending_drag(click))

    def _current_pending_drag(self) -> _PendingDrag | None:
        """The held drag, unless something newer ended its press (the view forgot the click)."""
        drag = self._pending_drag
        if drag is not None and self._view._pending_text_click is not drag.click:
            drag = self._pending_drag = None
        return drag

    def follow_pending_drag(self, event: QMouseEvent, scene_pos: QPointF) -> bool:
        """Record a move or the release of the held drag; ``False`` when the event is not part of one."""
        drag = self._current_pending_drag()
        if drag is None or drag.release is not None:
            return False
        page_idx = drag.click.page_num - 1
        end_idx, end = self._view._scene_pos_to_page_and_doc_point(
            self._view._clamp_scene_point_to_page(scene_pos, page_idx)
        )
        if end_idx == page_idx:
            drag.end = fitz.Point(end)
        if event.type() == QEvent.Type.MouseButtonRelease:
            drag.release = _copy_mouse_event(event)
        else:
            drag.move = _copy_mouse_event(event)
        return True

    def resolve_pending_drag(self, click: PendingTextClick) -> None:
        """The page's index is ready: the held drag selects from its press to where the pointer is now."""
        drag, self._pending_drag = self._pending_drag, None
        if drag is None or drag.click is not click:
            return
        page_idx = click.page_num - 1

        def scene(point: fitz.Point) -> QPointF:
            return self._view._doc_rect_to_scene_rect(page_idx, fitz.Rect(point, point)).topLeft()

        start = scene(fitz.Point(click.x, click.y))
        self._view._start_text_selection(start, page_idx)
        if not self._text_selection_active:
            self._pan_with(drag)
            return
        end = start if drag.end is None else scene(drag.end)
        if drag.release is not None:
            self._view._finalize_text_selection(end)
        elif drag.end is not None:
            self._view._update_text_selection(end, force=True)

    def pan_pending_drag(self, click: PendingTextClick) -> None:
        """Hand a still-current drag to the canvas when indexing ends early or times out."""
        drag = self._current_pending_drag()
        if drag is None or drag.click is not click:
            return
        self._pending_drag = None
        self._view._pending_text_click = None
        self._pan_with(drag)

    def _pan_with(self, drag: _PendingDrag) -> None:
        """Give the held events to the canvas, whose hand drag pans the page."""
        canvas = self._view.graphics_view
        QGraphicsView.mousePressEvent(canvas, drag.press)
        if drag.move is not None:
            QGraphicsView.mouseMoveEvent(canvas, drag.move)
        if drag.release is not None:
            QGraphicsView.mouseReleaseEvent(canvas, drag.release)

    def _update_text_selection(self, scene_pos: QPointF, force: bool = False) -> None:
        if not self._text_selection_active or self._text_selection_page_idx is None:
            return
        if self._text_selection_start_scene_pos is None or self._text_selection_rect_item is None:
            return
        if not force and self._text_selection_last_scene_pos is not None:
            if (
                abs(scene_pos.x() - self._text_selection_last_scene_pos.x()) < 2.0 and
                abs(scene_pos.y() - self._text_selection_last_scene_pos.y()) < 2.0
            ):
                return
        self._text_selection_last_scene_pos = scene_pos

        end_pos = self._view._clamp_scene_point_to_page(scene_pos, self._text_selection_page_idx)
        try:
            end_page_idx, end_doc_point = self._view._scene_pos_to_page_and_doc_point(end_pos)
        except Exception:
            end_page_idx, end_doc_point = self._text_selection_page_idx, None
        if end_doc_point is None or end_page_idx != self._text_selection_page_idx:
            self._text_selection_live_doc_rect = None
            self._text_selection_live_text = ""
            self._text_selection_rect_item.setVisible(False)
            return

        try:
            lines = self._view.controller.lookup_text_selection_lines(
                self._text_selection_page_idx + 1,
                self._text_selection_start_span_id,
                end_doc_point,
                getattr(self, "_text_selection_start_doc_point", None),
            )
            if lines is TEXT_LOOKUP_PENDING:
                selected_text, line_rects = "", []  # nothing is drawn while the page is analysed
            else:
                selected_text, line_rects = lines
        except Exception:
            selected_text = ""
            line_rects = []
        if not selected_text.strip() or not line_rects:
            self._text_selection_live_doc_rect = None
            self._text_selection_live_text = ""
            self._text_selection_rect_item.setVisible(False)
            self._view._clear_text_selection_extra_rects()
            return

        bounds = fitz.Rect(line_rects[0])
        for line_rect in line_rects[1:]:
            bounds.include_rect(line_rect)
        if bounds.width <= 0 or bounds.height <= 0:
            self._text_selection_live_doc_rect = None
            self._text_selection_live_text = ""
            self._text_selection_rect_item.setVisible(False)
            self._view._clear_text_selection_extra_rects()
            return

        self._text_selection_live_doc_rect = bounds
        self._text_selection_live_text = selected_text
        self._view._render_text_selection_line_rects(line_rects)

    def _finalize_text_selection(self, scene_pos: QPointF) -> None:
        if not self._text_selection_active:
            return
        if self._text_selection_start_scene_pos is not None:
            dx = scene_pos.x() - self._text_selection_start_scene_pos.x()
            dy = scene_pos.y() - self._text_selection_start_scene_pos.y()
            if dx * dx + dy * dy < 4.0:
                self._view._clear_text_selection()
                return

        self._view._update_text_selection(scene_pos, force=True)
        self._text_selection_active = False
        self._text_selection_start_scene_pos = None
        self._text_selection_last_scene_pos = None
        page_idx = self._text_selection_page_idx
        if page_idx is None or self._text_selection_rect_item is None:
            self._view._clear_text_selection()
            return
        doc_rect = self._text_selection_live_doc_rect
        if doc_rect is None:
            self._view._clear_text_selection()
            return
        selected_text = (getattr(self, "_text_selection_live_text", "") or "").strip()
        if not selected_text.strip():
            self._view._clear_text_selection()
            return
        self._selected_text_page_idx = page_idx
        self._selected_text_rect_doc = fitz.Rect(doc_rect)
        self._selected_text_cached = selected_text
        self._selected_text_hit_info = getattr(self, "_text_selection_start_hit_info", None)
        self._selected_text_from_drag = True
        # Per-line highlight rects were already rendered by _update_text_selection
        # above; keep them rather than collapsing to a single bounding rectangle.
        self._view._sync_text_property_panel_state()

    def _selection_doc_rect_to_scene(self, doc_rect: fitz.Rect) -> QRectF:
        page_idx = self._text_selection_page_idx or 0
        return self._view._doc_rect_to_scene_rect(page_idx, doc_rect)

    def _clear_text_selection_extra_rects(self) -> None:
        # Mirror ObjectSelectionManager: skip wrappers whose C++ item was already
        # freed by scene.clear() rather than catching the resulting RuntimeError.
        for item in getattr(self, "_text_selection_extra_rect_items", None) or []:
            if shiboken6.isValid(item) and item.scene() is not None:
                self._view.scene.removeItem(item)
        self._text_selection_extra_rect_items = []

    def _render_text_selection_line_rects(self, line_rects: list) -> None:
        """Draw one highlight rect per visual line so a multi-line selection shows
        a partial first line, full middle lines and a partial last line (AC-1d)."""
        if self._text_selection_rect_item is None or not line_rects:
            return
        self._view._clear_text_selection_extra_rects()
        self._text_selection_rect_item.setRect(self._view._selection_doc_rect_to_scene(line_rects[0]))
        self._text_selection_rect_item.setVisible(True)
        pen = QPen(QColor(30, 120, 255, 220), 1)
        brush = QBrush(QColor(30, 120, 255, 35))
        extras = []
        for doc_rect in line_rects[1:]:
            item = self._view.scene.addRect(self._view._selection_doc_rect_to_scene(doc_rect), pen, brush)
            try:
                item.setZValue(20)
            except Exception:
                pass
            extras.append(item)
        self._text_selection_extra_rect_items = extras

    def _clear_text_selection(self) -> None:
        self._text_selection_active = False
        self._text_selection_page_idx = None
        self._text_selection_start_scene_pos = None
        self._text_selection_live_doc_rect = None
        self._text_selection_live_text = ""
        self._text_selection_last_scene_pos = None
        self._text_selection_start_span_id = None
        self._text_selection_start_hit_info = None
        self._selected_text_rect_doc = None
        self._selected_text_page_idx = None
        self._selected_text_cached = ""
        self._selected_text_hit_info = None
        self._selected_text_from_drag = False
        if self._text_selection_rect_item is not None:
            # scene.clear() deletes the underlying C++ item but leaves the Python
            # wrapper dangling; test validity (mirroring ObjectSelectionManager)
            # instead of relying on a caught RuntimeError from poking a freed
            # object, then remove only if it is still live and in a scene.
            if shiboken6.isValid(self._text_selection_rect_item) and self._text_selection_rect_item.scene() is not None:
                self._view.scene.removeItem(self._text_selection_rect_item)
            self._text_selection_rect_item = None
        self._view._clear_text_selection_extra_rects()
        self._text_selection_start_doc_point = None
        self._view._sync_text_property_panel_state()

    def _resolve_text_info_for_doc_rect(self, page_idx: int, doc_rect: fitz.Rect):
        controller = getattr(self._view, "controller", None)
        if controller is None or doc_rect is None:
            return None
        try:
            center = fitz.Point((doc_rect.x0 + doc_rect.x1) / 2.0, (doc_rect.y0 + doc_rect.y1) / 2.0)
            info = controller.lookup_text_at_point(page_idx + 1, center)
        except Exception:
            return None
        return None if info is TEXT_LOOKUP_PENDING else info

    def _resolve_text_info_for_context_menu_pos(self, pos: QPoint):
        if self._view.current_mode != "browse":
            return None
        controller = getattr(self._view, "controller", None)
        graphics_view = getattr(self._view, "graphics_view", None)
        if controller is None or graphics_view is None:
            return None
        try:
            scene_pos = graphics_view.mapToScene(pos)
            page_idx, doc_point = self._view._scene_pos_to_page_and_doc_point(scene_pos)
            info = controller.lookup_text_at_point(page_idx + 1, doc_point)
        except Exception:
            return None
        return self._menu_text_hit(page_idx, info)

    @staticmethod
    def _menu_text_hit(page_idx: int, info):
        """The menu's text hit: ``"pending"`` while the page is analysed, ``(page_idx, info)`` on a
        hit, else ``None``."""
        if info is TEXT_LOOKUP_PENDING:
            return "pending"
        if info is None:
            return None
        return page_idx, info

    def _select_all_text_on_current_page(self) -> bool:
        if self._view.total_pages <= 0:
            return False
        controller = getattr(self._view, "controller", None)
        model = getattr(controller, "model", None) if controller is not None else None
        if model is None or not getattr(model, "doc", None):
            return False

        page_idx = min(max(self._view.current_page, 0), self._view.total_pages - 1)
        try:
            page_rect = self._view.controller.get_page_rect(page_idx)
        except Exception:
            return False

        try:
            selected_text = controller.lookup_text_in_rect(page_idx + 1, page_rect)
        except Exception:
            selected_text = ""
        if selected_text is TEXT_LOOKUP_PENDING:
            return False  # status only: nothing selected or drawn while the page is analysed
        if not selected_text.strip():
            return False

        precise_doc_rect = fitz.Rect(page_rect)
        try:
            precise = controller.get_text_bounds(page_idx + 1, page_rect)
            if precise is not None and precise.width > 0 and precise.height > 0:
                precise_doc_rect = fitz.Rect(precise)
        except Exception:
            pass

        self._selected_text_page_idx = page_idx
        self._selected_text_rect_doc = precise_doc_rect
        self._selected_text_cached = selected_text
        self._selected_text_hit_info = self._view._resolve_text_info_for_doc_rect(page_idx, precise_doc_rect)
        self._selected_text_from_drag = False

        if self._text_selection_rect_item is None and getattr(self._view, "scene", None) is not None:
            pen = QPen(QColor(30, 120, 255, 200), 2)
            brush = QBrush(QColor(30, 120, 255, 35))
            self._text_selection_rect_item = self._view.scene.addRect(QRectF(), pen, brush)
            self._text_selection_rect_item.setZValue(11)

        if self._text_selection_rect_item is not None:
            scene_rect = self._view._doc_rect_to_scene_rect(
                page_idx,
                precise_doc_rect,
            )
            self._text_selection_rect_item.setRect(scene_rect)
            self._text_selection_rect_item.setVisible(True)

        self._view._sync_text_property_panel_state()
        return True


    def _copy_selected_text_to_clipboard(self) -> bool:
        text = (self._selected_text_cached or "").strip()
        if not text and self._selected_text_rect_doc is not None and self._selected_text_page_idx is not None:
            if getattr(self, "_selected_text_from_drag", False):
                return False
            try:
                found = self._view.controller.lookup_text_in_rect(
                    self._selected_text_page_idx + 1, self._selected_text_rect_doc
                )
                text = "" if found is TEXT_LOOKUP_PENDING else found.strip()
            except Exception:
                text = ""
        if not text:
            return False
        QApplication.clipboard().setText(text)
        self._selected_text_cached = text
        if getattr(self._view, "status_bar", None):
            self._view.status_bar.showMessage("Copied selected text", 1500)
        return True

    # R3.6: object-selection verbs delegate to ObjectSelectionManager
    # (view/object_selection.py). State attrs + mouse handlers stay here for now.
