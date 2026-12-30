from __future__ import annotations

import importlib
import logging
import math
import sys
from dataclasses import dataclass
from pathlib import Path

import fitz
import shiboken6
from PySide6.QtCore import QBuffer, QEvent, QPoint, QPointF, QRect, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import (
    QAction,
    QActionGroup,
    QBrush,
    QCloseEvent,
    QColor,
    QCursor,
    QDoubleValidator,
    QDrag,
    QGuiApplication,
    QIcon,
    QKeySequence,
    QPainter,
    QPen,
    QPixmap,
    QShortcut,
    QTextCursor,
    QTransform,
    QValidator,
)
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QButtonGroup,
    QCheckBox,
    QColorDialog,
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QFileDialog,
    QFrame,
    QGraphicsDropShadowEffect,
    QGraphicsPixmapItem,
    QGraphicsProxyWidget,
    QGraphicsScene,
    QGraphicsView,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QProgressBar,
    QLineEdit,
    QListView,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPushButton,
    QRadioButton,
    QSizePolicy,
    QSlider,
    QSplitter,
    QStackedWidget,
    QStatusBar,
    QTabBar,
    QTabWidget,
    QToolBar,
    QToolButton,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

# Compatibility shim for tests that treat `text_editor` as a widget and call
# `.graphicsProxyWidget()`. In current code `text_editor` already is a
# QGraphicsProxyWidget.
if not hasattr(QGraphicsProxyWidget, "graphicsProxyWidget"):
    def _graphics_proxy_widget(self):  # pragma: no cover - compatibility path
        return self
    QGraphicsProxyWidget.graphicsProxyWidget = _graphics_proxy_widget

from model.object_requests import (
    OBJECT_LOOKUP_PENDING,
    TEXT_LOOKUP_PENDING,
    BatchMoveObjectsRequest,
    InsertImageObjectRequest,
    MoveObjectRequest,
    ResizeObjectRequest,
)
from view.detachable_tab_bar import DetachableTabBar
from view.interaction_epoch import InteractionEpochFilter
from view.text_selection import TextSelectionManager  # noqa: E402
from utils.feature_flags import vector_edit_enabled
from view.vector_selection import VectorSelectionManager
from view.object_selection import (  # noqa: E402
    ObjectSelectionManager,
    absolute_rotation_from_drag,  # noqa: F401  (re-export for pdf_view.absolute_rotation_from_drag)
)
from utils.helpers import parse_pages
from utils.preferences import UserPreferences
from utils.qt_deferred import call_later
from view.glyph_icons import curved_arrow_icon, set_glyph_theme
from view.icons import load_icon
from view.message_boxes import plain_text, show_error
from view.line_spacing_row import LineSpacingRow
from view.text_edit_reasons import rejection_reason_text
from view.text_inline_action_bar import TextInlineActionBar, compute_inline_action_bar_pos
from view.text_live_strip import commit_ime_composition
from view.tab_drop_hint import TabDropHint
from view.theme import THEME_REGISTRY, ThemeSwitcherWidget, build_qss, shadow_color
from view.text_editing import (
    _DEFAULT_EDITOR_MASK_COLOR,
    _SEARCH_HIGHLIGHT_Z,
    _ORIGIN_MASK_MIN_DISPLACEMENT_PX,
    _editing_position_changed,
    _proxy_corner_offset,
    _proxy_visual_extent,
    ESCAPE_DISCARD_NOTICE,
    _EditorShortcutForwarder,  # noqa: F401 — re-exported for tests and legacy imports
    _format_font_size,
    _parse_font_size_str,
    _validated_font_size_input,
    EditTextRequest,  # noqa: F401 — re-exported for controller
    InlineTextEditor,  # noqa: F401 — re-exported for tests and legacy imports
    MoveTextRequest,  # noqa: F401 — re-exported for controller
    TextEditDragState,
    TextEditFinalizeReason,
    TextEditFinalizeResult,
    TextEditGeometryConstants,
    TextEditManager,
    TextEditOutcome,
    TextEditUIConstants,
    ViewportAnchor,
    _average_image_rect_color,
)

logger = logging.getLogger(__name__)

# Zoom limits shared by all three zoom entry points (wheel, pinch, combo).
_MAX_VIEW_ZOOM = 4.0   # 400%
_MIN_VIEW_ZOOM = 0.1   # 10%

# Thumbnail rows whose icons decide the list's icon aspect ratio (and so its
# layout); an icon arriving below them never re-lays the list.
_THUMBNAIL_ASPECT_PROBE_ROWS = 8
#: Horizontal room inside a thumbnail cell around the page image (selection frame).
_THUMBNAIL_CELL_PADDING_PX = 12

# Bookmark tree: column-0 data role holding the model's opaque outline-item key.
_TOC_KEY_ROLE = Qt.UserRole + 1


class _FontSizeInputValidator(QDoubleValidator):
    """Allow numeric-shaped drafts; strict range/precision checks happen on commit."""

    def validate(self, text: str, pos: int) -> tuple[QValidator.State, str, int]:
        candidate = str(text)
        if candidate in {"", "+", "-", ".", "+.", "-."}:
            return QValidator.State.Intermediate, candidate, pos
        unsigned = candidate[1:] if candidate[:1] in {"+", "-"} else candidate
        parts = unsigned.split(".")
        numeric_shape = len(parts) <= 2 and any(parts) and all(
            not part or (part.isascii() and part.isdigit()) for part in parts
        )
        if not numeric_shape:
            return QValidator.State.Invalid, candidate, pos
        if _validated_font_size_input(candidate) is not None:
            return QValidator.State.Acceptable, candidate, pos
        return QValidator.State.Intermediate, candidate, pos


def _ctrl_tab_direction(key: int, modifiers: Qt.KeyboardModifiers) -> int:
    if not (modifiers & Qt.ControlModifier):
        return 0
    if key == Qt.Key_Backtab:
        return -1
    if key != Qt.Key_Tab:
        return 0
    return -1 if (modifiers & Qt.ShiftModifier) else 1


def _parse_custom_page_scope(value: str, total_pages: int) -> list[int]:
    """Validate a 1-based custom scope before delegating normalization to ``parse_pages``."""
    raw = str(value).strip()
    if not raw or total_pages <= 0:
        raise ValueError("empty custom page scope")
    for part in raw.split(","):
        token = part.strip()
        if not token:
            raise ValueError("empty custom page token")
        bounds = token.split("-")
        if len(bounds) == 1:
            if not bounds[0].isascii() or not bounds[0].isdigit():
                raise ValueError("invalid custom page token")
            page = int(bounds[0])
            if page < 1 or page > total_pages:
                raise ValueError("custom page outside document")
            continue
        if len(bounds) != 2 or any(not bound.isascii() or not bound.isdigit() for bound in bounds):
            raise ValueError("invalid custom page range")
        start, end = (int(bound) for bound in bounds)
        if start < 1 or end > total_pages or start > end:
            raise ValueError("custom page range outside document")
    pages = parse_pages(raw, total_pages)
    if not pages:
        raise ValueError("empty custom page scope")
    return pages


def compute_object_resize_rect(
    start_rect: fitz.Rect,
    anchor: int,
    dx: float,
    dy: float,
    lock_ar: bool,
    min_size: float = 8.0,
) -> fitz.Rect:
    """Compute a resized rect for a corner or midpoint-handle drag.

    Anchors 0..3 are TL/TR/BL/BR corners. Anchors 4..7 are top/right/
    bottom/left midpoint handles; they move only their owned edge and ignore
    aspect-ratio locking. Corner Shift-drag preserves the start ratio about the
    fixed opposite corner.
    """
    x0, y0, x1, y1 = start_rect.x0, start_rect.y0, start_rect.x1, start_rect.y1
    if anchor == 0:    # TL: move x0, y0
        nx0 = min(x0 + dx, x1 - min_size)
        ny0 = min(y0 + dy, y1 - min_size)
        free = fitz.Rect(nx0, ny0, x1, y1)
    elif anchor == 1:  # TR: move x1, y0
        nx1 = max(x1 + dx, x0 + min_size)
        ny0 = min(y0 + dy, y1 - min_size)
        free = fitz.Rect(x0, ny0, nx1, y1)
    elif anchor == 2:  # BL: move x0, y1
        nx0 = min(x0 + dx, x1 - min_size)
        ny1 = max(y1 + dy, y0 + min_size)
        free = fitz.Rect(nx0, y0, x1, ny1)
    elif anchor == 4:  # top midpoint: move y0 only
        free = fitz.Rect(x0, min(y0 + dy, y1 - min_size), x1, y1)
    elif anchor == 5:  # right midpoint: move x1 only
        free = fitz.Rect(x0, y0, max(x1 + dx, x0 + min_size), y1)
    elif anchor == 6:  # bottom midpoint: move y1 only
        free = fitz.Rect(x0, y0, x1, max(y1 + dy, y0 + min_size))
    elif anchor == 7:  # left midpoint: move x0 only
        free = fitz.Rect(min(x0 + dx, x1 - min_size), y0, x1, y1)
    else:              # BR: move x1, y1
        nx1 = max(x1 + dx, x0 + min_size)
        ny1 = max(y1 + dy, y0 + min_size)
        free = fitz.Rect(x0, y0, nx1, ny1)

    if not lock_ar or anchor >= 4:
        return free

    start_w = max(min_size, start_rect.width)
    start_h = max(min_size, start_rect.height)
    ratio = start_w / start_h
    fw = max(min_size, free.width)
    fh = max(min_size, free.height)
    # Drive both dimensions from whichever axis the user pushed further, so the
    # locked box tracks the cursor on its dominant axis.
    if fw / ratio >= fh:
        new_w = fw
        new_h = fw / ratio
    else:
        new_h = fh
        new_w = fh * ratio

    # Reposition the moved corner relative to the fixed opposite corner.
    if anchor == 0:    # fixed BR (x1, y1)
        return fitz.Rect(x1 - new_w, y1 - new_h, x1, y1)
    if anchor == 1:    # fixed BL (x0, y1)
        return fitz.Rect(x0, y1 - new_h, x0 + new_w, y1)
    if anchor == 2:    # fixed TR (x1, y0)
        return fitz.Rect(x1 - new_w, y0, x1, y0 + new_h)
    return fitz.Rect(x0, y0, x0 + new_w, y0 + new_h)  # fixed TL (x0, y0)


def screen_angle_degrees(center_x: float, center_y: float, x: float, y: float) -> float:
    """Angle (degrees) of (x, y) about a centre, in scene coords (y-down).

    Increasing angle is clockwise on screen, so a clockwise drag of the rotate
    handle yields an increasing value (AC-4b direction match).
    """
    return math.degrees(math.atan2(y - center_y, x - center_x))



class _NoCtrlTabTabBar(QTabBar):
    """Disable built-in Ctrl+Tab tab cycling on non-document tab bars."""
    def event(self, event):
        if event.type() == QEvent.ShortcutOverride and _ctrl_tab_direction(event.key(), event.modifiers()):
            event.accept()
            return True
        return super().event(event)

    def keyPressEvent(self, event):
        direction = _ctrl_tab_direction(event.key(), event.modifiers())
        if direction:
            parent = self.parentWidget()
            while parent is not None and not hasattr(parent, "_cycle_document_tab"):
                parent = parent.parentWidget()
            if parent is not None:
                parent._cycle_document_tab(direction)
            event.accept()
            return
        super().keyPressEvent(event)


class _ReorderableThumbnailList(QListWidget):
    """Thumbnail list that performs internal row moves itself and emits the result.

    QListWidget routes internal drops through QListView icon repositioning
    whenever movement is not Static, which in IconMode moves the icon visually
    without ever changing model rows — the drop looks accepted but the order
    never changes. The row move is therefore done explicitly here and Qt's
    internal-move machinery is never invoked for drops that originate locally.
    """

    page_reordered = Signal(int, int)

    _DRAG_SCROLL_MARGIN = 48
    _DRAG_SCROLL_INTERVAL_MS = 30
    # Per tick, as a share of the viewport height: at the band's inner edge and
    # added at full depth (0.02 + 0.13 at the list edge, ~3,200 px/s on 640 px).
    _DRAG_SCROLL_MIN_SHARE = 0.02
    _DRAG_SCROLL_DEPTH_SHARE = 0.13

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setViewMode(QListWidget.IconMode)
        self.setFlow(QListView.TopToBottom)
        self.setWrapping(False)
        self.setMovement(QListView.Static)
        self.setDragDropMode(QAbstractItemView.InternalMove)
        self.setDefaultDropAction(Qt.MoveAction)
        self.setDragEnabled(True)
        self.setAcceptDrops(True)
        self.setDropIndicatorShown(True)
        self.setResizeMode(QListView.Adjust)
        self.setAutoScroll(True)
        self.setAutoScrollMargin(self._DRAG_SCROLL_MARGIN)
        # QListView.setMovement(Static) disables drop acceptance on the
        # viewport as a side effect, and setAcceptDrops(True) on the view
        # does not restore it. Qt delivers real drag events to the viewport,
        # so without this no OS-level drop ever reaches dropEvent.
        self.viewport().setAcceptDrops(True)
        # Insert slot g (0..count) the pending internal drop would land in, or
        # None inside the no-op band. Drives both the painted line and dropEvent.
        self._drop_indicator_slot: int | None = None
        # Row captured when the drag starts; dropEvent must not trust the
        # current row at release time (selection sync can move it mid-drag).
        self._drag_source_row: int | None = None
        # Edge auto-scroll keeps running while the cursor RESTS in the band
        # (Qt sends drag-move events only when the mouse moves).
        self._drag_scroll_pos: QPoint | None = None
        self._drag_scroll_timer = QTimer(self)
        self._drag_scroll_timer.setInterval(self._DRAG_SCROLL_INTERVAL_MS)
        self._drag_scroll_timer.timeout.connect(self._on_drag_scroll_tick)

    def dragEnterEvent(self, event) -> None:
        # Static movement makes QListView refuse internal moves away from the
        # source row, so internal drags are accepted here explicitly and never
        # delegated to Qt's item-view drag logic.
        if event.source() is self:
            event.setDropAction(Qt.MoveAction)
            event.accept()
            return
        super().dragEnterEvent(event)

    def dragMoveEvent(self, event) -> None:
        pos = event.position().toPoint()
        if event.source() is self:
            event.setDropAction(Qt.MoveAction)
            event.accept()
            # Scroll first: the slot must be computed on the post-scroll geometry.
            self._auto_scroll_during_drag(pos)
            self._set_drop_indicator_slot(self._pending_slot(pos))
            return
        super().dragMoveEvent(event)
        self._auto_scroll_during_drag(pos)

    def dragLeaveEvent(self, event) -> None:
        self._stop_drag_scroll()
        self._set_drop_indicator_slot(None)
        super().dragLeaveEvent(event)

    def _source_row_for_drop(self) -> int:
        return self._drag_source_row if self._drag_source_row is not None else self.currentRow()

    def _insert_slot_at(self, pos: QPoint) -> int:
        """Insert slot g in [0, count]: the first row whose centre lies below ``pos``.

        Row centres (not indexAt) keep spacing gaps and the area past the last
        row well-defined. A position exactly on a centre counts as the lower half.
        """
        for row in range(self.count()):
            if pos.y() < self.visualItemRect(self.item(row)).center().y():
                return row
        return self.count()

    @staticmethod
    def _final_row_for_slot(slot: int, source_row: int) -> int | None:
        """Final row of the moved item for insert slot ``slot``; None when nothing moves."""
        if source_row < 0 or slot in (source_row, source_row + 1):
            return None
        return slot - 1 if slot > source_row else slot

    def _pending_slot(self, pos: QPoint) -> int | None:
        slot = self._insert_slot_at(pos)
        if self._final_row_for_slot(slot, self._source_row_for_drop()) is None:
            return None
        return slot

    def _set_drop_indicator_slot(self, slot: int | None) -> None:
        if slot != self._drop_indicator_slot:
            self._drop_indicator_slot = slot
        self.viewport().update()

    def _drop_indicator_line_y(self) -> int | None:
        slot = self._drop_indicator_slot
        count = self.count()
        if slot is None or count == 0:
            return None
        if slot < count:
            y = self.visualItemRect(self.item(slot)).top()
        else:
            y = self.visualItemRect(self.item(count - 1)).bottom()
        return max(0, min(y, self.viewport().height() - 1))

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        y = self._drop_indicator_line_y()
        if y is None:
            return
        painter = QPainter(self.viewport())
        try:
            painter.fillRect(0, max(0, y - 1), self.viewport().width(), 2, self.palette().highlight())
        finally:
            painter.end()

    def _drag_scroll_step(self, pos: QPoint) -> int:
        """Signed px per tick for a drag at ``pos``: 0 outside the edge bands,
        growing with the depth into the band (rows are tall, so a fixed
        single step either crawls or jumps)."""
        height = self.viewport().height()
        margin = self._DRAG_SCROLL_MARGIN
        if pos.y() < margin:
            distance, sign = max(0, pos.y()), -1
        elif pos.y() > height - margin:
            distance, sign = max(0, height - 1 - pos.y()), 1
        else:
            return 0
        depth = min(1.0, max(0.0, (margin - distance) / margin))
        share = self._DRAG_SCROLL_MIN_SHARE + self._DRAG_SCROLL_DEPTH_SHARE * depth
        return sign * max(1, round(height * share))

    def _auto_scroll_during_drag(self, pos: QPoint) -> None:
        """Scroll once now and keep scrolling on a timer while the drag rests
        in the top/bottom edge band (Qt's own auto-scroll never runs: internal
        drags do not reach the base drag handlers)."""
        bar = self.verticalScrollBar()
        step = self._drag_scroll_step(pos)
        if bar is None or bar.maximum() <= 0 or step == 0:
            self._stop_drag_scroll()
            return
        bar.setValue(bar.value() + step)
        self._drag_scroll_pos = QPoint(pos)
        if not self._drag_scroll_timer.isActive():
            self._drag_scroll_timer.start()

    def _on_drag_scroll_tick(self) -> None:
        pos = self._drag_scroll_pos
        bar = self.verticalScrollBar()
        if pos is None or bar is None:
            self._stop_drag_scroll()
            return
        step = self._drag_scroll_step(pos)
        before = bar.value()
        bar.setValue(before + step)
        if step == 0 or bar.value() == before:
            self._stop_drag_scroll()
            return
        # Same source of truth as the drop: the slot under the resting cursor.
        self._set_drop_indicator_slot(self._pending_slot(pos))

    def _stop_drag_scroll(self) -> None:
        self._drag_scroll_timer.stop()
        self._drag_scroll_pos = None

    def startDrag(self, supported_actions) -> None:  # noqa: N802 - Qt override
        """Run the internal drag without QAbstractItemView's post-exec cleanup.

        When a drag finishes with MoveAction, the base startDrag deletes the
        still-selected source row via clearOrRemove(). dropEvent has already
        performed the row move by then, so that cleanup deletes the moved
        thumbnail. Downgrading the drop action to CopyAction (Qt's own
        internal-move trick) does not stick here because the synthetic mask
        is Move-only, so the QDrag is run directly instead.
        """
        item = self.currentItem()
        if item is None:
            return
        mime = self.mimeData([item])
        if mime is None:
            return
        self._drag_source_row = self.currentRow()
        drag = QDrag(self)
        drag.setMimeData(mime)
        rect = self.visualItemRect(item)
        if rect.isValid():
            drag.setPixmap(self.viewport().grab(rect))
            hotspot = self.viewport().mapFromGlobal(QCursor.pos()) - rect.topLeft()
            if 0 <= hotspot.x() <= rect.width() and 0 <= hotspot.y() <= rect.height():
                drag.setHotSpot(hotspot)
        try:
            drag.exec(Qt.MoveAction, Qt.MoveAction)
        finally:
            self._drag_source_row = None
            self._stop_drag_scroll()
            self._set_drop_indicator_slot(None)

    def dropEvent(self, event) -> None:
        if event.source() is not self:
            super().dropEvent(event)
            return
        source_row = self._source_row_for_drop()
        slot = self._insert_slot_at(event.position().toPoint())
        destination_row = self._final_row_for_slot(slot, source_row)
        event.accept()
        self.setState(QAbstractItemView.NoState)
        self._stop_drag_scroll()
        self._set_drop_indicator_slot(None)
        if destination_row is None or source_row >= self.count():
            return
        item = self.takeItem(source_row)
        self.insertItem(destination_row, item)
        self.setCurrentItem(item)
        self.page_reordered.emit(source_row, destination_row)


# Dialog classes are loaded lazily (PEP 562 module __getattr__) so PIL/pikepdf/lxml
# don't load at startup. Both attribute access and `from view.pdf_view import Name`
# trigger __getattr__ on first use; the result is cached in globals() afterwards.
_DIALOG_SUBMODULES = importlib.import_module("view.dialogs")._EXPORTS
_DIALOG_EXPORTS: dict[str, str] = {
    name: f"view.dialogs.{submodule}" for name, submodule in _DIALOG_SUBMODULES.items()
}


def __getattr__(name: str) -> object:
    if name == "EditTextResult":  # lazy re-export, see view.text_editing.__getattr__
        obj = importlib.import_module("view.text_editing").EditTextResult
        globals()[name] = obj
        return obj
    if name in _DIALOG_EXPORTS:
        try:
            mod = importlib.import_module(_DIALOG_EXPORTS[name])
        except ImportError as exc:
            raise ImportError(
                f"dialog {name!r} could not be loaded from {_DIALOG_EXPORTS[name]!r}: {exc}"
            ) from exc
        try:
            obj = getattr(mod, name)
        except AttributeError as exc:
            raise AttributeError(
                f"{name!r} not found in {_DIALOG_EXPORTS[name]!r}: {exc}"
            ) from exc
        globals()[name] = obj  # cache so __getattr__ is only called once per name
        return obj
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


@dataclass(frozen=True)
class PendingTextClick:
    """A text-edit or browse press whose page text index is still being built (A6, D-A6-9): data, not
    a replay of the event.  ``x``/``y`` are the press in visual page coordinates; ``generation`` is
    the view's ``_text_click_generation`` at the press.  The drag that follows a browse press is held
    by ``TextSelectionManager``."""

    page_num: int
    x: float
    y: float
    mode: str
    generation: int


class PDFView(QMainWindow):
    _text_click_generation = 0
    _pending_text_click: PendingTextClick | None = None
    _VALID_MODES = {"browse", "edit_text", "text_edit", "objects", "add_text", "rect", "highlight", "markup_line", "add_annotation"}
    _COMPACT_SHELL_WIDTH = 900
    _PAGE_SCOPE_CURRENT = "目前頁"
    _PAGE_SCOPE_ALL = "全部"
    _PAGE_SCOPE_ODD = "奇數頁"
    _PAGE_SCOPE_EVEN = "偶數頁"
    _PAGE_SCOPE_CUSTOM = "自訂範圍"
    _PAGE_SCOPE_LABELS = (
        _PAGE_SCOPE_CURRENT,
        _PAGE_SCOPE_ALL,
        _PAGE_SCOPE_ODD,
        _PAGE_SCOPE_EVEN,
        _PAGE_SCOPE_CUSTOM,
    )
    _PAGE_ROTATION_SCOPE_LABELS = (
        _PAGE_SCOPE_ALL,
        _PAGE_SCOPE_CURRENT,
        _PAGE_SCOPE_ODD,
        _PAGE_SCOPE_EVEN,
        _PAGE_SCOPE_CUSTOM,
    )
    _AUTOPAN_DEADZONE_PX: float = 12.0
    _AUTOPAN_DIVISOR: float = 8.0
    _AUTOPAN_MAX_STEP_PX: float = 40.0
    # Class-level default: ``_mouse_press`` reads it first (SEQ-2 chokepoint) and test fixtures
    # build views via ``__new__`` without ``__init__`` (ISO-1). ``__init__`` still sets it.
    _drag_active: bool = False
    # --- Existing Signals ---
    sig_open_pdf = Signal(str)
    sig_print_requested = Signal()
    sig_request_metadata_editor = Signal()
    sig_update_metadata = Signal(object)
    sig_save_as = Signal(str)
    sig_save = Signal()  # 存回原檔（Ctrl+S，使用增量更新若適用）
    sig_tab_changed = Signal(int)
    sig_tab_close_requested = Signal(int)
    sig_detach_document_requested = Signal(str, object)
    sig_document_tab_drag_moved = Signal(object)  # global position; answered by show_tab_drop_hint()
    sig_reveal_document_requested = Signal(str)
    sig_delete_pages = Signal(list)
    sig_rotate_pages = Signal(list, int)
    sig_reorder_page = Signal(int, int)
    sig_straighten_pages = Signal(list)
    sig_export_pages = Signal(list, str, bool, int, str)
    sig_add_highlight = Signal(int, object, object)
    sig_add_underline = Signal(int, object, object)
    sig_add_strikeout = Signal(int, object, object)
    sig_add_rect = Signal(int, object, object, object, float)
    sig_edit_text = Signal(object)  # EditTextRequest
    sig_set_line_spacing = Signal(int, str, float, bool, object)  # page, run id, multiple, connected, session
    sig_text_edit_plan_preview = Signal(object)  # plan-preview payload dict
    sig_move_text_across_pages = Signal(object)  # MoveTextRequest
    # page_num, visual_rect, text, font, size, color, document session id
    # (Task B: the Controller refuses an add for any other document session).
    sig_add_textbox = Signal(int, object, str, str, float, tuple, object)
    sig_add_image_object = Signal(object)  # InsertImageObjectRequest
    sig_move_object = Signal(object)  # MoveObjectRequest
    sig_delete_object = Signal(object)  # DeleteObjectRequest
    sig_rotate_object = Signal(object)  # RotateObjectRequest
    sig_resize_object = Signal(object)  # ResizeObjectRequest
    # vector delete (card B7): page_num, x, y (visual page coordinates), tolerance, combine ("replace" | "toggle"),
    # and the token DRAWN in the current scene when the click was made (0 = none; B7 drafts 5, D32)
    sig_vector_select = Signal(int, float, float, float, str, int)
    sig_vector_delete = Signal(int)  # the token of the selection that was displayed when the intent was made
    sig_vector_overlap = Signal(int, bool)  # the displayed token; True = the nearby parallel lines too (Shift+O)
    sig_vector_move = Signal(int, float, float)  # the dragged selection's token, the delta in page points (visual)
    sig_vector_clear = Signal(int)  # the displayed token the Clear was made on; 0 = unconditional (mode switch)
    sig_jump_to_result = Signal(int, object)
    sig_search = Signal(str)
    sig_start_ocr = Signal(object)  # OcrRequest
    sig_clear_page_ocr = Signal(int)  # 1-based page
    sig_rewrite_ocr_text = Signal(object, str)  # the OcrTextHit the user pointed at, the new text
    sig_undo = Signal()
    sig_redo = Signal()
    sig_mode_changed = Signal(str)
    sig_text_target_mode_changed = Signal(str)
    sig_page_changed = Signal(int)
    sig_scale_changed = Signal(int, float)
    sig_viewport_changed = Signal()
    sig_toggle_fullscreen = Signal()

    # --- New Annotation Signals ---
    sig_add_annotation = Signal(int, object, str)  # page_idx, doc_point (fitz.Point), text
    sig_update_annotation = Signal(int, int, str)
    sig_move_annotation = Signal(int, int, object)
    sig_delete_annotation = Signal(int, int)
    sig_load_annotations = Signal()
    sig_jump_to_annotation = Signal(int) # By xref
    sig_toggle_annotations_visibility = Signal(bool)
    sig_bookmark_activated = Signal(int)
    sig_toc_changed = Signal(object)

    # --- Snapshot Signal ---
    sig_snapshot_page = Signal(int)

    # --- Zoom Re-render Signal ---
    sig_request_rerender = Signal()
    sig_color_profile_changed = Signal(str)

    # --- Insert Pages Signals ---
    sig_insert_blank_page = Signal(int)  # position (1-based)
    sig_insert_pages_from_file = Signal(str, list, int, object)  # source_file, source_pages, position, password
    sig_merge_pdfs_requested = Signal()
    sig_optimize_pdf_copy_requested = Signal()
    sig_backend_bootstrap_requested = Signal()
    #: emitted from closeEvent only when the close ended ACCEPTED (not for an ignored one)
    closed = Signal()

    # --- 浮水印 Signals ---
    sig_add_watermark = Signal(list, str, float, float, int, tuple, str, float, float, float)  # pages, text, angle, opacity, font_size, color, font, offset_x, offset_y, line_spacing
    sig_update_watermark = Signal(str, list, str, float, float, int, tuple, str, float, float, float)  # wm_id, pages, text, angle, opacity, font_size, color, font, offset_x, offset_y, line_spacing
    sig_remove_watermark = Signal(str)
    sig_load_watermarks = Signal()
    shell_ready = Signal()

    def __init__(self, defer_heavy_panels: bool = False):
        super().__init__()
        # Resolve the saved theme now (cheap) but do NOT mutate global app state
        # from the constructor — the composition root (main.py) applies it once
        # via apply_initial_theme() after the view is built. This keeps merely
        # constructing a PDFView side-effect-free (important for the shared-qapp
        # test suite, where one view would otherwise re-theme every other test).
        self._prefs = UserPreferences()
        self._initial_theme = self._prefs.get_theme()
        self.setWindowTitle("視覺化 PDF 編輯器")
        self.setMinimumSize(480, 360)
        self.setGeometry(100, 100, 1280, 800)
        self.setAcceptDrops(True)
        self.total_pages = 0
        self.controller = None
        self._annotation_dtos: list[dict] = []
        self._toc_signal_block = False
        self._floating_note = None
        self._floating_note_sid: object | None = None
        self._note_marker_drag_state = None
        self._ocr_available = True
        self._ocr_unavailable_tooltip = ""
        self._defer_heavy_panels = defer_heavy_panels
        self._heavy_panels_initialized = False
        self._deferred_hydration_scheduled = False
        self._shell_ready_emitted = False
        self._pending_open_paths: list[str] = []
        self._drag_drop_active = False
        self._doc_tab_signal_block = False
        self._mode_actions: dict[str, QAction] = {}
        self._mode_action_group = QActionGroup(self)
        self._mode_action_group.setExclusive(True)
        self._fullscreen_active = False
        self._fullscreen_restore_geometry = QRect()
        self._fullscreen_restore_maximized = False
        self._fullscreen_restore_screen_name = ""
        self._fullscreen_restore_visibility: dict[str, bool] = {}

        # --- Central container: top toolbar area + main splitter ---
        central_container = QWidget(self)
        self.setCentralWidget(central_container)
        central_container.setObjectName("dropHost")
        central_container.setMouseTracking(True)
        central_container.installEventFilter(self)
        main_layout = QVBoxLayout(central_container)
        main_layout.setContentsMargins(0, 0, 0, 0)
        main_layout.setSpacing(0)
        self.setMouseTracking(True)
        self.installEventFilter(self)
        # ONE chokepoint for the interaction epoch (A6.5): any user input of this window ends the
        # moment a held text-edit press waited for.  The filter sees every event of the whole
        # application, so it is armed only while this window can take input: from showEvent until an
        # accepted close (a re-shown window arms it again; destroying the view drops it).  A window
        # that was never shown, or a closed one that stays alive (views are not WA_DeleteOnClose),
        # costs nothing per event.
        self._interaction_epoch_filter = InteractionEpochFilter(self)
        self._interaction_epoch_filter_armed = False

        # --- Top Toolbar (ToolbarTabs): 48px height ---
        self._build_toolbar_tabs()
        # macOS uses the global menu bar in addition to the ribbon toolbar.
        self._build_macos_menu_bar()
        main_layout.addWidget(self._toolbar_container)
        self._build_document_tabs_bar()
        main_layout.addWidget(self.document_tab_bar)
        self._install_document_tab_shortcuts()

        # --- Main content: QSplitter (Left 260px | Center | Right 280px) ---
        self.main_splitter = QSplitter(Qt.Horizontal)
        self.main_splitter.setAcceptDrops(True)
        self.main_splitter.setChildrenCollapsible(True)

        # Left sidebar: 260px, QTabWidget (縮圖 / 搜尋 / 註解列表 / 浮水印列表)
        self.left_sidebar = QTabWidget()
        self.left_sidebar.setObjectName("sidebarTabs")  # themed via QTabWidget#sidebarTabs
        self.left_sidebar.setTabBar(_NoCtrlTabTabBar(self.left_sidebar))
        self.left_sidebar.setMinimumWidth(200)
        self.left_sidebar.setMaximumWidth(400)
        if not self._defer_heavy_panels:
            self._setup_left_sidebar()
            self._heavy_panels_initialized = True
        self.left_sidebar_widget = QWidget()
        self.left_sidebar_widget.setObjectName("leftPanel")
        self.left_sidebar_widget.setAcceptDrops(True)
        left_sidebar_layout = QVBoxLayout(self.left_sidebar_widget)
        left_sidebar_layout.setContentsMargins(0, 0, 0, 0)
        left_sidebar_layout.addWidget(self.left_sidebar)
        self.main_splitter.addWidget(self.left_sidebar_widget)

        # Center: QGraphicsView (canvas)
        from view.canvas_view import CanvasView
        self.graphics_view = CanvasView(self)
        self.graphics_view.setAcceptDrops(True)
        self.scene = QGraphicsScene(self)
        self.graphics_view.setScene(self.scene)
        self._build_text_action_bar()
        self.main_splitter.addWidget(self.graphics_view)

        # Right sidebar: 280px, "屬性" dynamic inspector
        self.right_sidebar = QWidget()
        self.right_sidebar.setObjectName("rightPanel")
        self.right_sidebar.setAcceptDrops(True)
        right_sidebar_layout = QVBoxLayout(self.right_sidebar)
        right_sidebar_layout.setContentsMargins(0, 0, 0, 0)
        # Themed via QSS (QLabel#rightPanelTitle) rather than an inline stylesheet
        # so the section header re-themes with the rest of the chrome.
        self._right_panel_title = QLabel("屬性")
        self._right_panel_title.setObjectName("rightPanelTitle")
        right_sidebar_layout.addWidget(self._right_panel_title)

        self.color_profile_card = QWidget()
        self.color_profile_card.setObjectName("colorProfileCard")
        # Border colour comes from the global theme QSS (QWidget#colorProfileCard).
        color_profile_layout = QVBoxLayout(self.color_profile_card)
        color_profile_layout.setContentsMargins(8, 8, 8, 8)
        color_profile_layout.setSpacing(6)
        color_profile_layout.addWidget(QLabel("色彩設定檔"))
        self.color_profile_combo = QComboBox()
        self.color_profile_combo.addItem("sRGB", "srgb")
        self.color_profile_combo.addItem("灰階", "gray")
        self.color_profile_combo.addItem("CMYK 預覽", "cmyk")
        self.color_profile_combo.currentIndexChanged.connect(self._on_color_profile_combo_changed)
        color_profile_layout.addWidget(self.color_profile_combo)
        right_sidebar_layout.addWidget(self.color_profile_card)
        self.set_color_profile("srgb")

        self.right_stacked_widget = QStackedWidget()
        if self._defer_heavy_panels:
            self._setup_property_inspector_placeholder()
        else:
            self._setup_property_inspector()
        right_sidebar_layout.addWidget(self.right_stacked_widget)
        self.right_sidebar.setMinimumWidth(240)
        self.right_sidebar.setMaximumWidth(400)
        self.main_splitter.addWidget(self.right_sidebar)
        self.main_splitter.setCollapsible(0, True)
        self.main_splitter.setCollapsible(2, True)

        # Set splitter sizes: left 260, center flexible, right 280
        self.main_splitter.setSizes([260, 740, 280])  # 1280 total approx
        main_layout.addWidget(self.main_splitter)

        # --- Status Bar ---
        self.status_bar = QStatusBar(self)
        self.setStatusBar(self.status_bar)
        self._status_bar_override_message: str | None = None
        # S14-SAVEREC-DEAD-TAB: the dead-tab notice shown in place of a document
        # whose session was lost after a failed save (see ``show_lost_session``).
        self._lost_session_status: str | None = None
        self._lost_session_proxy: QGraphicsProxyWidget | None = None
        self._build_fullscreen_exit_button()

        # Persistent theme switcher: one square per mode, pinned bottom-right.
        # The view applies the theme itself (it never touches the document model),
        # so the switcher works on the empty shell before any controller exists.
        self._theme_switcher = ThemeSwitcherWidget(active_theme=self._initial_theme, parent=self)
        self._theme_switcher.theme_selected.connect(self.apply_theme)
        self.status_bar.addPermanentWidget(self._theme_switcher)

        # --- State Variables ---
        self.current_mode = 'browse'
        self._add_text_default_font_applied = False
        self._add_text_default_pdf_font = "cjk"
        self._add_text_default_color = (0.0, 0.0, 0.0)
        self._add_text_default_size = 12
        self._add_text_default_width_pt = 220.0
        self._add_text_default_height_pt = 56.0
        self.current_page = 0
        self.scale = 1.0
        self._left_sidebar_last_width = 260
        self._right_sidebar_last_width = 280
        self._compact_shell_active = False
        self._compact_restore_left_sidebar = True
        self._compact_restore_right_sidebar = True
        # 記錄目前場景內 pixmap 實際渲染時所使用的 scale。
        # self.scale 代表「期望的總縮放」，可能因 wheel zoom 超前於重渲；
        # _render_scale 追蹤已實際渲染進場景的 scale，供座標轉換使用。
        self._render_scale: float = 1.0
        # debounce timer：wheel 停止後 300ms 再觸發重渲，避免連續滾動時每幀都重渲
        self._zoom_debounce_timer = QTimer(self)
        self._zoom_debounce_timer.setSingleShot(True)
        self._zoom_debounce_timer.timeout.connect(self._on_zoom_debounce)
        self._autopan_active: bool = False
        self._autopan_origin_viewport: QPoint | None = None
        self._autopan_cursor_viewport: QPoint | None = None
        self._autopan_accum_x: float = 0.0
        self._autopan_accum_y: float = 0.0
        self._autopan_prev_cursor: QCursor | None = None
        self._autopan_suppress_next_context_menu: bool = False
        self._autopan_manual_menu: bool = False
        self._autopan_timer = QTimer(self)
        self._autopan_timer.setInterval(16)
        self._autopan_timer.timeout.connect(self._autopan_tick)
        self._outline_redraw_timer = QTimer(self)
        self._outline_redraw_timer.setSingleShot(True)
        self._outline_redraw_timer.timeout.connect(self._draw_all_block_outlines)
        self.drawing_start = None
        self._drawing_page_idx = None
        self._rect_preview_item = None
        self.text_editor: QGraphicsProxyWidget = None
        self.editing_intent = "edit_existing"
        self.editing_rect: fitz.Rect = None
        self._editing_original_rect: fitz.Rect = None  # 編輯開始時的原始 rect，拖曳期間不變
        # 拖曳移動文字框的狀態機
        self._drag_pending: bool = False        # 滑鼠已按下在文字塊，尚未判定點擊或拖曳
        self._drag_active: bool = False         # 正在拖曳中
        self._text_edit_drag_state = TextEditDragState.IDLE
        self._editor_hover_cursor_active = False  # P2: the view set the I-beam over the open box
        self._grip_drag_moved = False             # P2: the grip drag actually moved the box
        self._drag_start_scene_pos = None       # 按下時的場景座標（QPointF）
        self._drag_editor_start_pos = None      # 按下時 proxy widget 的位置（QPointF）
        self._pending_text_info = None          # 待定狀態下存放的文字塊資訊（drag_pending 且無編輯框時）
        self.current_search_results = []
        self.current_search_index = -1
        self._last_search_query: str | None = None
        # Inline-editor focus lifecycle guards.
        self._edit_focus_guard_connected = False
        self._edit_focus_check_pending = False
        self._finalizing_text_edit = False
        self._last_text_edit_finalize_result: TextEditFinalizeResult | None = None
        self.text_edit_manager = TextEditManager(self)
        self._obj_sel_mgr = ObjectSelectionManager(self)
        self._text_sel_mgr = TextSelectionManager(self)
        # Phase 5: edit_text 模式下的 hover 文字塊高亮
        self._hover_highlight_item = None       # QGraphicsRectItem | None
        self._last_hover_scene_pos = None       # QPointF | None（節流用）
        # Block outlines: persistent dim outlines visible while in edit_text mode
        self._block_outline_items: dict = {}    # (page_idx, block_idx) → QGraphicsRectItem
        self._hover_hidden_outline_key = None   # key of outline hidden during hover
        self._active_outline_key = None         # key of outline hidden during active edit

        self.graphics_view.setResizeAnchor(QGraphicsView.AnchorViewCenter)
        self.graphics_view.setTransformationAnchor(QGraphicsView.AnchorViewCenter)

        # 連續捲動模式：所有頁面由上到下連結，滑動 scrollbar 切換頁面
        self.continuous_pages = True
        self.page_items: list[QGraphicsPixmapItem] = []
        self.page_x_positions: list[float] = []
        self.page_y_positions: list[float] = []
        self.page_heights: list[float] = []
        self._page_base_sizes: list[tuple[float, float]] = []
        self._placeholder_pixmap = QPixmap(1, 1)
        self._placeholder_pixmap.fill(QColor("#FFFFFF"))
        self._thumbnail_layout_updating = False
        self._save_as_default_path = ""
        self._scroll_block = False
        self._scroll_handler_connected = False
        self.PAGE_GAP = 10

        self.graphics_view.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self.graphics_view.setHorizontalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self.graphics_view.setFocusPolicy(Qt.StrongFocus)
        self.right_sidebar.setFocusPolicy(Qt.StrongFocus)
        self.graphics_view.setMouseTracking(True)
        self.graphics_view.viewport().setMouseTracking(True)
        self.graphics_view.viewport().setAcceptDrops(True)
        self.graphics_view.viewport().setFocusPolicy(Qt.StrongFocus)
        self.graphics_view.viewport().installEventFilter(self)
        self.graphics_view.installEventFilter(self)
        self._configure_drop_targets(central_container)

        self.graphics_view.wheelEvent = self._wheel_event
        self.graphics_view.mousePressEvent = self._mouse_press
        self.graphics_view.mouseMoveEvent = self._mouse_move
        self.graphics_view.mouseReleaseEvent = self._mouse_release
        self.graphics_view.setContextMenuPolicy(Qt.CustomContextMenu)
        self.graphics_view.customContextMenuRequested.connect(self._show_context_menu)

        self.resizeEvent = self._resize_event
        self.set_mode("browse")
        self._apply_scale()
        self._update_status_bar()
        # The whole-window appearance (chrome, canvas well, drop affordance) is
        # supplied once by the themed QSS applied at QApplication level in
        # __init__ (view.theme.build_qss). Do NOT re-apply a hardcoded stylesheet
        # here: it would overwrite the user's saved theme on startup.

    def ensure_heavy_panels_initialized(self) -> None:
        if self._heavy_panels_initialized:
            return

        self._setup_left_sidebar()
        while self.right_stacked_widget.count():
            widget = self.right_stacked_widget.widget(0)
            self.right_stacked_widget.removeWidget(widget)
            widget.deleteLater()
        self._setup_property_inspector()
        self._heavy_panels_initialized = True
        self.set_mode(self.current_mode)
        self._update_status_bar()
        if getattr(self, "text_target_mode_combo", None) is not None:
            self._on_text_target_mode_changed()

    def _emit_shell_ready_once(self) -> None:
        if self._shell_ready_emitted:
            return
        self._shell_ready_emitted = True
        self.shell_ready.emit()

    def _configure_drop_targets(self, central_container: QWidget) -> None:
        self._drop_target_widgets = (
            self,
            central_container,
            self._toolbar_container,
            self.document_tab_bar,
            self.main_splitter,
            self.left_sidebar_widget,
            self.left_sidebar,
            self.graphics_view,
            self.graphics_view.viewport(),
            self.right_sidebar,
            self.right_stacked_widget,
        )
        # Avoid installing the same event filter multiple times on the same widget.
        # Some widgets are already filtered elsewhere (for fullscreen hover, etc.).
        self._drop_filter_installed_ids = {
            id(central_container),
            id(self.graphics_view.viewport()),
        }
        for widget in self._drop_target_widgets:
            widget.setAcceptDrops(True)
            if widget is not self and id(widget) not in self._drop_filter_installed_ids:
                widget.installEventFilter(self)
                self._drop_filter_installed_ids.add(id(widget))

    def _extract_dropped_pdf_paths(self, mime_data, require_existing: bool = False) -> list[str]:
        if mime_data is None or not mime_data.hasUrls():
            return []
        paths: list[str] = []
        for url in mime_data.urls():
            if not url.isLocalFile():
                continue
            local_path = url.toLocalFile()
            if not local_path:
                continue
            path = Path(local_path)
            if path.suffix.lower() != ".pdf":
                continue
            if require_existing and not path.is_file():
                continue
            paths.append(str(path))
        return paths

    def _set_drag_drop_affordance(self, active: bool) -> None:
        if self._drag_drop_active == active:
            return
        self._drag_drop_active = active
        host = self.centralWidget()
        if host is None:
            return
        host.setProperty("dragActive", active)
        host.style().unpolish(host)
        host.style().polish(host)
        host.update()

    def _queue_or_open_paths(self, paths: list[str]) -> None:
        if not paths:
            return
        if self.controller is None or not getattr(self.controller, "is_active", False):
            self._pending_open_paths.extend(paths)
            self.sig_backend_bootstrap_requested.emit()
            return
        for path in paths:
            self.sig_open_pdf.emit(path)

    def drain_pending_open_paths(self) -> list[str]:
        paths = list(self._pending_open_paths)
        self._pending_open_paths.clear()
        return paths

    def _handle_drag_drop_event(self, event) -> bool:
        event_type = event.type()
        if event_type == QEvent.DragLeave:
            self._set_drag_drop_affordance(False)
            event.accept()
            return True

        require_existing = event_type == QEvent.Drop
        paths = self._extract_dropped_pdf_paths(event.mimeData(), require_existing=require_existing)
        if not paths:
            self._set_drag_drop_affordance(False)
            event.ignore()
            return True

        if event_type == QEvent.Drop:
            self._set_drag_drop_affordance(False)
            self._queue_or_open_paths(paths)
        else:
            self._set_drag_drop_affordance(True)
        event.acceptProposedAction()
        return True

    def dragEnterEvent(self, event):
        if self._handle_drag_drop_event(event):
            return
        super().dragEnterEvent(event)

    def dragMoveEvent(self, event):
        if self._handle_drag_drop_event(event):
            return
        super().dragMoveEvent(event)

    def dragLeaveEvent(self, event):
        if self._handle_drag_drop_event(event):
            return
        super().dragLeaveEvent(event)

    def dropEvent(self, event):
        if self._handle_drag_drop_event(event):
            return
        super().dropEvent(event)

    def _build_fullscreen_exit_button(self) -> None:
        self._fullscreen_exit_button = QToolButton(self)
        self._fullscreen_exit_button.setText("X")
        self._fullscreen_exit_button.setCursor(Qt.PointingHandCursor)
        self._fullscreen_exit_button.setToolTip("離開全螢幕")
        self._fullscreen_exit_button.setFixedSize(40, 32)
        self._fullscreen_exit_button.setStyleSheet(
            "QToolButton { background: rgba(15, 23, 42, 220); color: white; border: none; border-radius: 16px; font-weight: bold; }"
            "QToolButton:hover { background: rgba(30, 41, 59, 235); }"
        )
        self._fullscreen_exit_button.clicked.connect(self.sig_toggle_fullscreen.emit)
        self._fullscreen_exit_button.hide()
        self._update_fullscreen_exit_button_geometry()

    def _update_fullscreen_exit_button_geometry(self) -> None:
        if not hasattr(self, "_fullscreen_exit_button"):
            return
        margin = 12
        width = self._fullscreen_exit_button.width()
        self._fullscreen_exit_button.move(max(margin, self.width() - width - margin), margin)
        self._fullscreen_exit_button.raise_()

    def _set_fullscreen_exit_button_visible(self, visible: bool) -> None:
        if not hasattr(self, "_fullscreen_exit_button"):
            return
        if not self._fullscreen_active:
            self._fullscreen_exit_button.hide()
            return
        self._fullscreen_exit_button.setVisible(bool(visible))
        if visible:
            self._fullscreen_exit_button.raise_()

    def _update_fullscreen_exit_hover(self, pos: QPoint) -> None:
        if not self._fullscreen_active:
            self._set_fullscreen_exit_button_visible(False)
            return
        # Keep the exit affordance visible throughout fullscreen; hover should
        # only refresh its geometry/stacking, not control discoverability.
        self._set_fullscreen_exit_button_visible(True)

    def is_fullscreen_active(self) -> bool:
        return self._fullscreen_active

    def set_fullscreen_action_enabled(self, enabled: bool) -> None:
        action = getattr(self, "_action_fullscreen", None)
        if action is not None:
            action.setEnabled(enabled)
        btn = getattr(self, "fullscreen_quick_btn", None)
        if btn is not None:
            btn.setEnabled(enabled)

    def current_screen_name(self) -> str:
        handle = self.windowHandle()
        if handle is not None and handle.screen() is not None:
            return handle.screen().name()
        screen = QGuiApplication.screenAt(self.frameGeometry().center())
        return screen.name() if screen is not None else ""

    def enter_fullscreen_ui(self) -> None:
        if self._fullscreen_active:
            return
        # Snapshot current window state so exit can restore user layout precisely.
        self._fullscreen_restore_geometry = QRect(self.geometry())
        self._fullscreen_restore_maximized = self.isMaximized()
        self._fullscreen_restore_screen_name = self.current_screen_name()
        self._fullscreen_restore_visibility = {
            "toolbar": self._toolbar_container.isVisible(),
            "document_tabs": self.document_tab_bar.isVisible(),
            "left_sidebar": self.left_sidebar_widget.isVisible(),
            "right_sidebar": self.right_sidebar.isVisible(),
            "status_bar": self.statusBar().isVisible(),
        }
        self._toolbar_container.hide()
        self.document_tab_bar.hide()
        self.left_sidebar_widget.hide()
        self.right_sidebar.hide()
        self.statusBar().hide()
        self._fullscreen_active = True
        self._set_fullscreen_exit_button_visible(True)
        self.showFullScreen()
        self.activateWindow()
        self.raise_()
        self.setFocus(Qt.ActiveWindowFocusReason)
        self.graphics_view.setFocus(Qt.ActiveWindowFocusReason)
        self.graphics_view.viewport().setFocus(Qt.ActiveWindowFocusReason)
        self._update_fullscreen_exit_button_geometry()

    def exit_fullscreen_ui(self) -> None:
        if not self._fullscreen_active:
            return
        # Restore window geometry and chrome visibility captured on entry.
        self._fullscreen_active = False
        self._set_fullscreen_exit_button_visible(False)
        self.showNormal()
        if self._fullscreen_restore_maximized:
            self.showMaximized()
        else:
            if self._fullscreen_restore_geometry.isValid():
                self.setGeometry(self._fullscreen_restore_geometry)
        if self._fullscreen_restore_visibility.get("toolbar", True):
            self._toolbar_container.show()
            self._toolbar_last_preset = None
            call_later(self, 0, self._update_toolbar_style)
        if self._fullscreen_restore_visibility.get("document_tabs", False):
            self.document_tab_bar.show()
        if self._fullscreen_restore_visibility.get("left_sidebar", True):
            self.left_sidebar_widget.show()
        if self._fullscreen_restore_visibility.get("right_sidebar", True):
            self.right_sidebar.show()
        if self._fullscreen_restore_visibility.get("status_bar", True):
            self.statusBar().show()
        self._update_fullscreen_exit_button_geometry()

    def capture_viewport_anchor(self) -> ViewportAnchor:
        # Persist exact scrollbars to restore the same visible region.
        return ViewportAnchor(
            page_idx=max(0, self.current_page),
            horizontal_value=self.graphics_view.horizontalScrollBar().value(),
            vertical_value=self.graphics_view.verticalScrollBar().value(),
        )

    def restore_viewport_anchor(self, anchor: ViewportAnchor | None) -> None:
        if anchor is None:
            return
        self.scroll_to_page(max(0, anchor.page_idx))
        self.graphics_view.horizontalScrollBar().setValue(max(0, int(anchor.horizontal_value)))
        self.graphics_view.verticalScrollBar().setValue(max(0, int(anchor.vertical_value)))

    def compute_contain_scale_for_page(self, page_idx: int) -> float:
        if not self.page_items:
            return max(0.1, float(self.scale))
        idx = min(max(0, page_idx), len(self.page_items) - 1)
        rect = self.page_items[idx].sceneBoundingRect()
        rs = self._render_scale if self._render_scale > 0 else max(0.1, float(self.scale))
        width_pt = max(1.0, rect.width() / rs)
        height_pt = max(1.0, rect.height() / rs)
        viewport = self.graphics_view.viewport().rect()
        viewport_width = max(1, viewport.width() - 12)
        viewport_height = max(1, viewport.height() - 12)
        return max(0.1, min(4.0, min(viewport_width / width_pt, viewport_height / height_pt)))

    def cancel_interaction_for_fullscreen(self) -> None:
        # Cancel any in-progress editor or partial gesture before switching to browse+fullscreen.
        if self.text_editor:
            self._finalize_text_edit(TextEditFinalizeReason.MODE_SWITCH)
        self.drawing_start = None
        self._drag_pending = False
        self._drag_active = False
        self._text_edit_drag_state = TextEditDragState.IDLE
        self._drag_start_scene_pos = None
        self._drag_editor_start_pos = None
        self._pending_text_info = None
        self._clear_hover_highlight()
        self._clear_text_selection()

    def _complete_deferred_shell_startup(self) -> None:
        self._emit_shell_ready_once()

    def showEvent(self, event):
        super().showEvent(event)
        self._arm_interaction_epoch_filter(True)
        self._update_compact_shell_state()
        if self._shell_ready_emitted:
            return
        if self._defer_heavy_panels:
            if not self._deferred_hydration_scheduled:
                self._deferred_hydration_scheduled = True
                # The shell is visible first; heavy panels hydrate on the next UI turn.
                call_later(self, 0, self._complete_deferred_shell_startup)
            return
        # Non-deferred views still announce readiness after the first show turn.
        call_later(self, 0, self._emit_shell_ready_once)

    def _update_compact_shell_state(self) -> None:
        """Collapse sidebars only while the outer shell is below 900 px wide."""
        if not hasattr(self, "main_splitter") or getattr(self, "_fullscreen_active", False):
            return
        compact = self.width() < self._COMPACT_SHELL_WIDTH
        if compact == getattr(self, "_compact_shell_active", False):
            return
        self._apply_compact_ribbon_right(compact)
        if compact:
            sizes = self.main_splitter.sizes()
            # A splitter handle dragged to 0 width never calls hide(), so isHidden()
            # alone can't detect that the sidebar was effectively closed by the user.
            self._compact_restore_left_sidebar = not self.left_sidebar_widget.isHidden() and sizes[0] >= 50
            self._compact_restore_right_sidebar = not self.right_sidebar.isHidden() and sizes[2] >= 50
            if sizes[0] >= 50:
                self._left_sidebar_last_width = sizes[0]
            if sizes[2] >= 50:
                self._right_sidebar_last_width = sizes[2]
            self._compact_shell_active = True
            self.left_sidebar_widget.hide()
            self.right_sidebar.hide()
            self._apply_sidebar_sizes(left_width=0, right_width=0)
            return

        self._compact_shell_active = False
        left_width = 0
        right_width = 0
        if self._compact_restore_left_sidebar:
            self.left_sidebar_widget.show()
            left_width = self._resolve_sidebar_width(self._left_sidebar_last_width, 260)
        if self._compact_restore_right_sidebar:
            self.right_sidebar.show()
            right_width = self._resolve_sidebar_width(self._right_sidebar_last_width, 280)
        self._apply_sidebar_sizes(left_width=left_width, right_width=right_width)

    def _apply_compact_ribbon_right(self, compact: bool) -> None:
        """Shrink the ribbon's right-hand group with the compact shell.

        Its text buttons and the duplicate undo/redo pair held the window at
        ~720 px; compact shows the two buttons icon-only (tooltip keeps the
        label) and hides the duplicates (常用 and Ctrl+Z/Y keep undo/redo).
        """
        for button, label in (
            (getattr(self, "fit_view_btn", None), "適應畫面"),
            (getattr(self, "fullscreen_quick_btn", None), "全螢幕"),
        ):
            if button is None:
                continue
            button.setText("" if compact else label)
            button.setToolTip(label)
        toolbar_right = getattr(self, "toolbar_right", None)
        if toolbar_right is not None:
            toolbar_right.setVisible(not compact)

    def _build_document_tabs_bar(self):
        """Document-level tab bar for multiple open PDFs."""
        self.document_tab_bar = DetachableTabBar(self)
        # Styled via the global theme QSS (QTabBar#documentTabBar).
        self.document_tab_bar.setObjectName("documentTabBar")
        self.document_tab_bar.setExpanding(False)
        self.document_tab_bar.setMovable(False)
        # Native close glyphs are style-dependent and can disappear or expose
        # a tiny hit target. set_document_tabs() installs explicit 20 px buttons.
        self.document_tab_bar.setTabsClosable(False)
        self.document_tab_bar.setDocumentMode(True)
        self.document_tab_bar.setElideMode(Qt.ElideMiddle)
        self.document_tab_bar.currentChanged.connect(self._on_document_tab_changed)
        self.document_tab_bar.detach_requested.connect(
            self.sig_detach_document_requested.emit
        )
        self._tab_drop_hint: TabDropHint | None = None
        self.document_tab_bar.drag_moved.connect(self.sig_document_tab_drag_moved.emit)
        self.document_tab_bar.drag_ended.connect(self.hide_tab_drop_hint)
        self.document_tab_bar.tabCloseRequested.connect(self._on_document_tab_close_requested)
        self.document_tab_bar.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.document_tab_bar.customContextMenuRequested.connect(
            self._show_document_tab_context_menu
        )
        self._document_tab_reveal_available: dict[object, bool] = {}
        self.document_tab_bar.setVisible(False)

    def document_tab_drop_zone(self) -> QRect:
        """Global rectangle of the document tab bar; where it would appear when it is hidden (no tabs)."""
        bar = self.document_tab_bar
        if bar.isVisible():
            return QRect(bar.mapToGlobal(QPoint(0, 0)), bar.size())
        host = self.centralWidget()
        top_left = host.mapToGlobal(QPoint(0, self.main_splitter.y()))
        return QRect(top_left.x(), top_left.y(), host.width(), max(28, bar.sizeHint().height()))

    def show_tab_drop_hint(self, target: PDFView | None) -> None:
        """While a tab of this window is dragged: mark ``target`` as the window it would merge into."""
        if target is None:
            self.hide_tab_drop_hint()
            return
        if self._tab_drop_hint is None:
            self._tab_drop_hint = TabDropHint(self)
        bar = target.document_tab_bar
        name = bar.tabText(bar.currentIndex()) if bar.count() else ""
        name = self._tab_drop_hint.fontMetrics().elidedText(name, Qt.TextElideMode.ElideMiddle, 240)
        text = f"放開以併入「{name}」所在的視窗" if name else "放開以併入此視窗"
        self._tab_drop_hint.show_at(target.document_tab_drop_zone(), text)

    def window_under_dragged_tab(self, global_pos: QPoint) -> QWidget | None:
        """The application window at ``global_pos``, looking past this window's own drop hint.

        ``topLevelAt`` can return the hint although it takes no input.  Looking past it gives the mark
        shown during the drag and the drop itself the same answer."""
        window = QApplication.topLevelAt(global_pos)
        hint = self._tab_drop_hint
        if hint is not None and window is hint:
            hint.open_hole_at(global_pos)
            window = QApplication.topLevelAt(global_pos)
        if hint is not None and window is hint:  # a platform whose query ignores the hole (offscreen)
            shown_at = hint.pos()
            hint.move(-32000, -32000)
            window = QApplication.topLevelAt(global_pos)
            hint.move(shown_at)
        return window

    def hide_tab_drop_hint(self) -> None:
        if self._tab_drop_hint is not None:
            self._tab_drop_hint.hide()

    def _install_document_tab_shortcuts(self) -> None:
        """Route document-tab shortcuts without stealing child-widget input."""
        self._shortcut_close_doc_tab = QShortcut(QKeySequence("Ctrl+W"), self)
        self._shortcut_close_doc_tab.setContext(
            Qt.ShortcutContext.WidgetWithChildrenShortcut
        )
        self._shortcut_close_doc_tab.activated.connect(self._close_current_document_tab)

        self._shortcut_next_doc_tab = QShortcut(QKeySequence("Ctrl+Tab"), self)
        self._shortcut_next_doc_tab.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        self._shortcut_next_doc_tab.activated.connect(lambda: self._cycle_document_tab(1))

        self._shortcut_prev_doc_tab = QShortcut(QKeySequence("Ctrl+Shift+Tab"), self)
        self._shortcut_prev_doc_tab.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        self._shortcut_prev_doc_tab.activated.connect(lambda: self._cycle_document_tab(-1))

        self._shortcut_prev_doc_tab_back = QShortcut(QKeySequence("Ctrl+Backtab"), self)
        self._shortcut_prev_doc_tab_back.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        self._shortcut_prev_doc_tab_back.activated.connect(lambda: self._cycle_document_tab(-1))

        self._shortcut_escape = QShortcut(QKeySequence(Qt.Key_Escape), self)
        self._shortcut_escape.setContext(Qt.ShortcutContext.WindowShortcut)
        self._shortcut_escape.activated.connect(self._on_escape_shortcut)

        self._shortcut_browse_mode = QShortcut(QKeySequence(Qt.Key_F1), self)
        self._shortcut_browse_mode.setContext(Qt.ShortcutContext.WindowShortcut)
        self._shortcut_browse_mode.activated.connect(lambda: self.set_mode("browse"))

        self._shortcut_toggle_left_sidebar = QShortcut(QKeySequence("Ctrl+Alt+L"), self)
        self._shortcut_toggle_left_sidebar.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        self._shortcut_toggle_left_sidebar.activated.connect(self.toggle_left_sidebar)

        self._shortcut_toggle_right_sidebar = QShortcut(QKeySequence("Ctrl+Alt+R"), self)
        self._shortcut_toggle_right_sidebar.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        self._shortcut_toggle_right_sidebar.activated.connect(self.toggle_right_sidebar)

    def _tab_shortcut_direction(self, key: int, modifiers: Qt.KeyboardModifiers) -> int:
        return _ctrl_tab_direction(key, modifiers)

    def _cycle_document_tab(self, direction: int) -> bool:
        tab_count = self.document_tab_bar.count()
        if tab_count <= 1:
            return False
        current = self.document_tab_bar.currentIndex()
        if current < 0:
            current = 0
        self.document_tab_bar.setCurrentIndex((current + direction) % tab_count)
        return True

    def set_document_tabs(self, tabs: list[dict], active_index: int) -> None:
        previous_count = self.document_tab_bar.count()
        self._doc_tab_signal_block = True
        self.document_tab_bar.blockSignals(True)
        try:
            while self.document_tab_bar.count():
                self.document_tab_bar.removeTab(self.document_tab_bar.count() - 1)
            self._document_tab_reveal_available.clear()
            for meta in tabs:
                title = meta.get("display_name") or "未命名"
                if meta.get("dirty"):
                    title = f"{title} *"
                lost = bool(meta.get("lost"))
                if lost:
                    title = f"{title}（已中斷）"
                idx = self.document_tab_bar.addTab(title)
                session_id = meta.get("id")
                self._document_tab_reveal_available[session_id] = bool(
                    meta.get("reveal_available", False)
                )
                self.document_tab_bar.setTabData(idx, session_id)
                tooltip = meta.get("path") or title
                if lost:
                    tooltip = f"{tooltip}\n此分頁已中斷，尚未儲存的編輯保留於暫存副本：{meta.get('recovery_path') or ''}"
                self.document_tab_bar.setTabToolTip(idx, plain_text(tooltip))
                self.document_tab_bar.setTabButton(
                    idx,
                    QTabBar.ButtonPosition.RightSide,
                    self._make_document_tab_close_button(session_id),
                )
            if tabs:
                idx = active_index if 0 <= active_index < len(tabs) else 0
                self.document_tab_bar.setCurrentIndex(idx)
            self.document_tab_bar.setVisible(bool(tabs))
            self.document_tab_bar.setTabsClosable(False)
            self._sync_document_tab_close_buttons()
        finally:
            self.document_tab_bar.blockSignals(False)
            self._doc_tab_signal_block = False
        if not tabs:
            self.hide_tab_drop_hint()  # the bar's signals were blocked: its drag_ended did not arrive
        if not tabs or previous_count == 0:
            label = "常用" if tabs else "檔案"
            for index in range(self.toolbar_tabs.count()):
                if self.toolbar_tabs.tabText(index) == label:
                    self.toolbar_tabs.setCurrentIndex(index)
                    break
        self._dismiss_floating_note_if_orphaned()
        # The tab's "*" and the status bar's modified mark are two readings of
        # one fact; refresh both together or a save leaves them disagreeing.
        self._update_status_bar()

    def _make_document_tab_close_button(self, session_id: object) -> QToolButton:
        button = QToolButton(self.document_tab_bar)
        button.setObjectName("documentTabCloseButton")
        button.setText("×")
        button.setFixedSize(20, 20)
        button.setAutoRaise(True)
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        button.setToolTip("關閉文件")
        button.setAccessibleName("關閉文件分頁")
        button.clicked.connect(
            lambda _checked=False, sid=session_id: self._close_document_tab_by_session_id(sid)
        )
        return button

    def _close_document_tab_by_session_id(self, session_id: object) -> None:
        for index in range(self.document_tab_bar.count()):
            if self.document_tab_bar.tabData(index) == session_id:
                self._on_document_tab_close_requested(index)
                return

    def _build_document_tab_context_menu(self, index: int) -> QMenu:
        menu = QMenu(self.document_tab_bar)
        session_id = (
            self.document_tab_bar.tabData(index)
            if 0 <= index < self.document_tab_bar.count()
            else None
        )
        reveal = menu.addAction("開啟檔案所在位置")
        reveal.setEnabled(
            session_id is not None
            and self._document_tab_reveal_available.get(session_id, False)
        )
        if session_id is not None:
            reveal.triggered.connect(
                lambda _checked=False, sid=session_id: self.sig_reveal_document_requested.emit(
                    str(sid)
                )
            )
        return menu

    def _show_document_tab_context_menu(self, pos: QPoint) -> None:
        index = self.document_tab_bar.tabAt(pos)
        if index < 0:
            return
        menu = self._build_document_tab_context_menu(index)
        menu.exec(self.document_tab_bar.mapToGlobal(pos))

    def _sync_document_tab_close_buttons(self) -> None:
        current = self.document_tab_bar.currentIndex()
        for index in range(self.document_tab_bar.count()):
            button = self.document_tab_bar.tabButton(
                index, QTabBar.ButtonPosition.RightSide
            )
            if button is None:
                continue
            button.setProperty("active", index == current)
            button.style().unpolish(button)
            button.style().polish(button)

    def set_recent_files(self, entries: list[dict[str, object]]) -> None:
        self._recent_files_menu.clear()
        if not entries:
            empty = self._recent_files_menu.addAction("沒有最近檔案")
            empty.setEnabled(False)
            return
        for entry in entries:
            path = str(entry.get("path") or "")
            label = str(entry.get("display_name") or path or "未命名")
            status = entry.get("available", False)
            available = status is True
            text = (f"{label}（未確認）" if status is None else
                    label if available else f"{label}（不存在）")
            action = self._recent_files_menu.addAction(text)
            action.setToolTip(plain_text(path))
            action.setEnabled(available)
            if available:
                action.triggered.connect(
                    lambda _checked=False, candidate=path: self.sig_open_pdf.emit(candidate)
                )

    def set_save_as_default_path(self, path: str | None) -> None:
        candidate = str(path or "").strip()
        if candidate and not Path(candidate).suffix:
            candidate = f"{candidate}.pdf"
        self._save_as_default_path = candidate

    def clear_document_tabs(self) -> None:
        self.set_document_tabs([], -1)

    def _on_document_tab_changed(self, index: int) -> None:
        self.bump_interaction_epoch()  # a pending text-edit press belongs to the old tab
        self.cancel_text_prewarm()  # queued prewarm slots belong to the old tab too
        self._sync_document_tab_close_buttons()
        if self._doc_tab_signal_block:
            return
        if index >= 0:
            self.sig_tab_changed.emit(index)

    def _on_document_tab_close_requested(self, index: int) -> None:
        if self._doc_tab_signal_block:
            return
        if index >= 0:
            self.sig_tab_close_requested.emit(index)

    def _close_current_document_tab(self) -> None:
        """Close the currently-active document tab (macOS Cmd+W / menu Close)."""
        bar = getattr(self, "document_tab_bar", None)
        if bar is None:
            return
        index = bar.currentIndex()
        if index >= 0:
            self._on_document_tab_close_requested(index)

    def apply_theme(self, theme_id: str, *, persist: bool = True) -> None:
        """Apply ``theme_id``'s QSS app-wide, sync the chip ring, and persist it.

        Applied at the QApplication level so top-level QMenus and modal QDialogs
        re-theme too, not just this window. Unknown ids are ignored; because the
        registry shares its id set with the preference validator, a registry id
        is always accepted by ``set_theme`` (no ValueError path here).
        """
        if theme_id not in THEME_REGISTRY:
            return
        if persist:
            self._prefs.set_theme(theme_id)
        set_glyph_theme(theme_id)
        app = QApplication.instance()
        if app is not None:
            app.setStyleSheet(build_qss(theme_id))
        toolbar_right = getattr(self, "toolbar_right", None)
        if toolbar_right is not None:
            toolbar_right.update()
        self._theme_switcher.set_active_theme(theme_id)
        self._apply_chrome_shadow(theme_id)
        self._recompute_ribbon_text_min_width()

    def _apply_chrome_shadow(self, theme_id: str) -> None:
        """Elevate the top toolbar chrome with a theme-aware drop shadow.

        QSS has no ``box-shadow``; a real drop shadow needs a
        ``QGraphicsDropShadowEffect``. The effect is created once and only its
        colour is refreshed on subsequent theme switches (the shadow hue differs
        light vs dark). Applied only to the toolbar container, which never holds
        the heavy ``QGraphicsView``, so there is no render-path interaction.
        """
        container = getattr(self, "_toolbar_container", None)
        if container is None:
            return
        effect = container.graphicsEffect()
        if not isinstance(effect, QGraphicsDropShadowEffect):
            effect = QGraphicsDropShadowEffect(container)
            effect.setBlurRadius(18.0)
            effect.setXOffset(0.0)
            effect.setYOffset(2.0)
            container.setGraphicsEffect(effect)
        effect.setColor(shadow_color(theme_id))

    def apply_initial_theme(self) -> None:
        """Apply the saved theme once at startup (no re-persist of the same value)."""
        self.apply_theme(self._initial_theme, persist=False)

    def _collect_toolbars(self) -> list[QToolBar]:
        """Return the five ribbon QToolBars (file/common/edit/page/convert)."""
        return list(getattr(self, "_ribbon_toolbars", []))

    def _apply_toolbar_icons(self, toolbar: QToolBar, size: int = 28) -> None:
        """Assign each action's PNG icon based on its label text."""
        for action in toolbar.actions():
            icon = load_icon(action.text(), size=size)
            if not icon.isNull():
                action.setIcon(icon)

    _toolbar_last_preset: tuple[int, int] | None = None
    _ribbon_text_min_width: int = 0

    def _recompute_ribbon_text_min_width(self) -> None:
        """Measure the minimum ribbon width needed for text-under-icon display.

        Temporarily sets text-under-icon + 32px on every ribbon toolbar, reads
        the widest ``sizeHint().width()``, then lets ``_update_toolbar_style``
        apply the correct preset.  Safe to call after theme changes since QSS
        affects ``QToolButton`` padding/min-width.
        """
        toolbars = getattr(self, "_ribbon_toolbars", [])
        if not toolbars:
            return
        for tb in toolbars:
            tb.setToolButtonStyle(Qt.ToolButtonTextUnderIcon)
            tb.setIconSize(QSize(32, 32))
            self._apply_toolbar_icons(tb, size=32)
        self._ribbon_text_min_width = max(
            tb.sizeHint().width() for tb in toolbars
        )
        self._toolbar_last_preset = None
        self._update_toolbar_style()

    def _update_toolbar_style(self) -> None:
        """Switch ribbon buttons based on available width.

        When the ribbon tab area is wide enough to fit the widest toolbar with
        text labels, shows icon-on-top + text-below (32px).  Otherwise falls
        back to icon-only (28px).
        """
        if not hasattr(self, "_toolbar_container"):
            return
        if not self._toolbar_container.isVisible():
            return
        available = self.toolbar_tabs.width() if hasattr(self, "toolbar_tabs") else 0
        use_text = available >= self._ribbon_text_min_width > 0
        if use_text:
            icon_sz, btn_style = 32, Qt.ToolButtonTextUnderIcon
            container_h = 100
        else:
            icon_sz, btn_style = 28, Qt.ToolButtonIconOnly
            container_h = 68

        preset = (icon_sz, btn_style)
        if preset == self._toolbar_last_preset:
            return
        self._toolbar_last_preset = preset

        self._toolbar_container.setFixedHeight(container_h)
        for tb in getattr(self, "_ribbon_toolbars", []):
            tb.setToolButtonStyle(btn_style)
            tb.setIconSize(QSize(icon_sz, icon_sz))
            self._apply_toolbar_icons(tb, size=icon_sz)


    def _build_toolbar_tabs(self):
        """Top toolbar (ribbon).

        Button style adapts to available width via :meth:`_update_toolbar_style`:
        wide enough shows icon-on-top + text-below; narrow shows icon-only.
        """
        self._toolbar_container = QFrame()
        self._toolbar_container.setObjectName("toolbar")
        bar_layout = QHBoxLayout(self._toolbar_container)
        bar_layout.setContentsMargins(6, 4, 6, 4)
        bar_layout.setSpacing(6)

        self.toolbar_tabs = QTabWidget()
        # Scoped object name so the ribbon's tab QSS does not leak onto the left
        # sidebar's QTabWidget (see QTabWidget#ribbonTabs in view/theme.py).
        self.toolbar_tabs.setObjectName("ribbonTabs")
        self.toolbar_tabs.setTabBar(_NoCtrlTabTabBar(self.toolbar_tabs))
        self.toolbar_tabs.setDocumentMode(True)
        # 標籤與工具列按鈕的外觀統一由全域 QSS 提供 (view/theme.py)。
        tab_bar = self.toolbar_tabs.tabBar()
        tab_bar.setElideMode(Qt.ElideNone)
        tab_bar.setMinimumHeight(26)
        # 檔案
        tab_file = QWidget()
        tb_file = QToolBar()
        self._action_open = tb_file.addAction("開啟", self._open_file)
        self._action_open.setShortcut(QKeySequence("Ctrl+O"))
        self._recent_files_menu = QMenu("最近檔案", self)
        self._action_open.setMenu(self._recent_files_menu)
        self._action_print = tb_file.addAction("列印", self._print_document)
        self._action_print.setShortcut(QKeySequence("Ctrl+P"))
        self._action_save = tb_file.addAction("儲存", self._save)
        self._action_save.setShortcut(QKeySequence("Ctrl+S"))
        self._action_save_as = tb_file.addAction("另存新檔", self._save_as)
        self._action_save_as.setShortcut(QKeySequence("Ctrl+Shift+S"))
        self._action_metadata = tb_file.addAction(
            "文件資訊", self.sig_request_metadata_editor.emit
        )
        self._action_optimize_copy = tb_file.addAction("另存為最佳化的副本", self._optimize_pdf_copy)
        layout_file = QVBoxLayout(tab_file)
        layout_file.setContentsMargins(4, 0, 0, 0)
        layout_file.addWidget(tb_file)
        self.toolbar_tabs.addTab(tab_file, "檔案")
        # 常用
        tab_common = QWidget()
        tb_common = QToolBar()
        self._action_browse = self._make_mode_action("瀏覽模式", "browse")
        tb_common.addAction(self._action_browse)
        self._action_objects = self._make_mode_action("操作物件", "objects")
        tb_common.addAction(self._action_objects)
        if vector_edit_enabled():  # on by default; PDF_EDITOR_VECTOR_EDIT=0 turns it off
            self._action_vector = self._make_mode_action("編輯向量物件", "vector")
            tb_common.addAction(self._action_vector)
        self._action_undo = tb_common.addAction("復原", self.sig_undo.emit)
        self._action_undo.setShortcut(QKeySequence("Ctrl+Z"))
        self._action_redo = tb_common.addAction("重做", self.sig_redo.emit)
        self._action_redo.setShortcut(QKeySequence("Ctrl+Y"))
        self._redo_mac_shortcut = QShortcut(QKeySequence("Ctrl+Shift+Z"), self)
        self._redo_mac_shortcut.activated.connect(self.sig_redo.emit)
        self._action_fullscreen = QAction("全螢幕", self)
        self._action_fullscreen.triggered.connect(self.sig_toggle_fullscreen.emit)
        tb_common.addAction("縮圖", self._show_thumbnails_tab)
        tb_common.addAction("搜尋", self._show_search_tab)
        tb_common.addAction("快照", self._snapshot_page)
        layout_common = QVBoxLayout(tab_common)
        layout_common.setContentsMargins(4, 0, 0, 0)
        layout_common.addWidget(tb_common)
        self.toolbar_tabs.addTab(tab_common, "常用")
        # 編輯
        tab_edit = QWidget()
        tb_edit = QToolBar()
        self._action_edit_text = self._make_mode_action("編輯文字", "edit_text")
        tb_edit.addAction(self._action_edit_text)
        self._action_edit_text.setShortcut(QKeySequence(Qt.Key_F2))
        tb_edit.addAction(self._action_objects)
        self._action_objects.setShortcut(QKeySequence(Qt.Key_F3))
        self._action_add_text = self._make_mode_action("新增文字框", "add_text")
        tb_edit.addAction(self._action_add_text)
        self._action_rect = self._make_mode_action("矩形", "rect")
        tb_edit.addAction(self._action_rect)
        self._action_highlight = self._make_mode_action("螢光筆", "highlight")
        tb_edit.addAction(self._action_highlight)
        self._action_markup_line = self._make_mode_action("標記線", "markup_line")
        tb_edit.addAction(self._action_markup_line)
        self._action_add_annotation = self._make_mode_action("新增註解", "add_annotation")
        tb_edit.addAction(self._action_add_annotation)
        tb_edit.addAction("插入圖片", self._insert_image_object_from_file_at_current_page)
        tb_edit.addAction("貼上圖片", self._insert_image_object_from_clipboard_at_current_page)
        tb_edit.addAction("註解列表", self._show_annotations_tab)
        tb_edit.addAction("添加浮水印", self._show_add_watermark_dialog)
        tb_edit.addAction("浮水印列表", self._show_watermarks_tab)
        toggle_annot = QAction("顯示/隱藏註解", self)
        toggle_annot.setCheckable(True)
        toggle_annot.setChecked(True)
        toggle_annot.triggered.connect(self.sig_toggle_annotations_visibility)
        tb_edit.addAction(toggle_annot)
        layout_edit = QVBoxLayout(tab_edit)
        layout_edit.setContentsMargins(4, 0, 0, 0)
        layout_edit.addWidget(tb_edit)
        self.toolbar_tabs.addTab(tab_edit, "編輯")
        # 頁面
        tab_page = QWidget()
        tb_page = QToolBar()
        tb_page.addAction("刪除頁", self._delete_pages)
        tb_page.addAction("旋轉頁", self._rotate_pages)
        self._action_straighten_page = tb_page.addAction("拉正頁面", self._straighten_current_page)
        self._action_straighten_page.setToolTip(
            "拉正頁面會將頁面重新渲染成整頁影像，可能明顯增加檔案大小。"
            "若檔案大小很重要，請在拉正後使用「另存為最佳化的副本」並選擇「極致壓縮」。"
        )
        tb_page.addAction("匯出頁", self._export_pages)
        tb_page.addAction("插入空白頁", self._insert_blank_page)
        tb_page.addAction("從檔案插入頁", self._insert_pages_from_file)
        tb_page.addAction("合併PDF", self.sig_merge_pdfs_requested.emit)
        layout_page = QVBoxLayout(tab_page)
        layout_page.setContentsMargins(4, 0, 0, 0)
        layout_page.addWidget(tb_page)
        self.toolbar_tabs.addTab(tab_page, "頁面")
        # 轉換
        tab_convert = QWidget()
        tb_convert = QToolBar()
        self.ocr_action = tb_convert.addAction("OCR（文字辨識）", self._ocr_pages)
        layout_convert = QVBoxLayout(tab_convert)
        layout_convert.setContentsMargins(4, 0, 0, 0)
        layout_convert.addWidget(tb_convert)
        self.toolbar_tabs.addTab(tab_convert, "轉換")

        self._ribbon_toolbars = [tb_file, tb_common, tb_edit, tb_page, tb_convert]
        self._recompute_ribbon_text_min_width()
        self.toolbar_tabs.installEventFilter(self)

        bar_layout.addWidget(self.toolbar_tabs, 1)  # 讓分頁區優先取得水平空間
        # Fixed right section: 頁 X / Y, Zoom, 適應畫面, 復原, 重做
        # No width cap: any fixed number is too small for some font or theme and pushes 重做 into the overflow (»).
        right_widget = QWidget()
        right_layout = QHBoxLayout(right_widget)
        right_layout.setContentsMargins(0, 0, 0, 0)
        self.page_counter_label = QLabel("頁 1 / 1")
        self.page_counter_label.setVisible(False)
        self.page_number_input = QLineEdit("1")
        self.page_number_input.setAlignment(Qt.AlignRight)
        self.page_number_input.setFixedWidth(52)
        self.page_number_input.returnPressed.connect(self._on_page_number_input_return_pressed)
        self.page_total_label = QLabel("/ 1")
        self.zoom_combo = QComboBox()
        self.zoom_combo.setEditable(True)
        self.zoom_combo.setMinimumWidth(88)  # 放寬以完整顯示「100%」「200%」等縮放數字
        for pct in [50, 75, 100, 125, 150, 200]:
            self.zoom_combo.addItem(f"{pct}%")
        self.zoom_combo.setCurrentText("100%")
        self.zoom_combo.currentTextChanged.connect(self._on_zoom_combo_changed)
        self.fit_view_btn = QPushButton("適應畫面")
        self.fit_view_btn.setIcon(load_icon("適應畫面", size=24))
        self.fit_view_btn.clicked.connect(self._fit_to_view)
        self.fullscreen_quick_btn = QPushButton("全螢幕")
        self.fullscreen_quick_btn.setIcon(load_icon("全螢幕", size=24))
        self.fullscreen_quick_btn.clicked.connect(self.sig_toggle_fullscreen.emit)
        # Drawn icons, not "↺"/"↻" text: the UI font lacks those glyphs and the first
        # layout would make Qt search every system font (~0.6 s freeze at startup).
        self._action_undo_right = QAction(curved_arrow_icon(clockwise=False), "復原", self)
        self._action_undo_right.triggered.connect(self.sig_undo.emit)
        self._action_redo_right = QAction(curved_arrow_icon(clockwise=True), "重做", self)
        self._action_redo_right.triggered.connect(self.sig_redo.emit)
        right_layout.addWidget(self.page_counter_label)
        right_layout.addWidget(self.page_number_input)
        right_layout.addWidget(self.page_total_label)
        right_layout.addWidget(QLabel(" "))
        right_layout.addWidget(self.zoom_combo)
        right_layout.addWidget(self.fit_view_btn)
        # right_layout already contributes 6px between adjacent items.
        # Use another 6px spacer so the visible gap between these two buttons is 12px total.
        right_layout.addSpacing(6)
        right_layout.addWidget(self.fullscreen_quick_btn)
        # 根因 2 排除：移除 stretch，避免佔滿剩餘空間、把 QToolBar 擠成只顯示溢出
        # right_layout.addWidget(QWidget(), 1) 已移除
        self.toolbar_right = QToolBar()
        self.toolbar_right.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.toolbar_right.setIconSize(QSize(12, 12))
        self.toolbar_right.addAction(self._action_undo_right)
        self.toolbar_right.addAction(self._action_redo_right)
        # Fixed = always the size hint, so both buttons fit whatever the font and theme; the ribbon gives way instead.
        self.toolbar_right.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Preferred)
        right_layout.addWidget(self.toolbar_right)
        bar_layout.addWidget(right_widget)
        bar_layout.addSpacing(12)

        self._action_undo.setToolTip("復原（無可撤銷操作）")
        self._action_redo.setToolTip("重做（無可重做操作）")
        self._global_undo_enabled = False
        self._global_redo_enabled = False
        self._set_undo_redo_action_state(False, False)

        # Ensure shortcuts remain active even when the source toolbar tab is hidden.
        for action in (
            self._action_open,
            self._action_print,
            self._action_save,
            self._action_save_as,
            self._action_undo,
            self._action_redo,
            self._action_edit_text,
            self._action_objects,
            self._action_fullscreen,
        ):
            action.setShortcutContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
            self.addAction(action)
        self._action_undo.setShortcutContext(Qt.ShortcutContext.WindowShortcut)
        self._action_redo.setShortcutContext(Qt.ShortcutContext.WindowShortcut)
        self._action_fullscreen.setShortcut(QKeySequence(Qt.Key_F5))

    def _macos_menu_spec(self) -> list[tuple[str, list]]:
        """Ordered (menu-title, items) spec for the macOS menu bar.

        Reuses the existing ribbon QActions and adds the app-menu entries
        (About/Preferences/Quit) plus Copy/Paste/Close with macOS standard
        shortcuts. ``None`` items render as separators. Qt relocates the
        role-tagged actions into the application menu on macOS, and maps the
        ribbon's Ctrl+ shortcuts to Cmd+ automatically.
        """
        about = QAction("About PDF Editor")
        about.setMenuRole(QAction.MenuRole.AboutRole)
        about.triggered.connect(
            lambda: QMessageBox.about(self, "PDF Editor", "PDF Editor")
        )
        preferences = QAction("Preferences…")
        preferences.setMenuRole(QAction.MenuRole.PreferencesRole)
        preferences.setShortcut(QKeySequence(QKeySequence.StandardKey.Preferences))
        quit_action = QAction("Quit PDF Editor")
        quit_action.setMenuRole(QAction.MenuRole.QuitRole)
        quit_action.setShortcut(QKeySequence(QKeySequence.StandardKey.Quit))
        quit_action.triggered.connect(self.close)

        close_tab = QAction("Close Tab")
        close_tab.setShortcut(QKeySequence(QKeySequence.StandardKey.Close))
        close_tab.triggered.connect(self._close_current_document_tab)

        copy_action = QAction("Copy")
        copy_action.setShortcut(QKeySequence(QKeySequence.StandardKey.Copy))
        copy_action.triggered.connect(self._copy_selected_text_to_clipboard)
        paste_action = QAction("Paste")
        paste_action.setShortcut(QKeySequence(QKeySequence.StandardKey.Paste))
        paste_action.triggered.connect(
            self._insert_image_object_from_clipboard_at_current_page
        )

        minimize = QAction("Minimize")
        minimize.setShortcut(QKeySequence("Ctrl+M"))
        minimize.triggered.connect(self.showMinimized)

        help_action = QAction("PDF Editor Help")
        help_action.triggered.connect(
            lambda: QMessageBox.about(self, "PDF Editor Help", "PDF Editor")
        )

        # Keep references so the actions aren't garbage-collected.
        self._macos_menu_actions = [
            about, preferences, quit_action, close_tab,
            copy_action, paste_action, minimize, help_action,
        ]

        return [
            ("App", [about, preferences, quit_action]),
            ("File", [
                self._action_open, self._action_save, self._action_save_as,
                self._action_print, None, close_tab,
            ]),
            ("Edit", [
                self._action_undo, self._action_redo, None,
                copy_action, paste_action,
            ]),
            ("View", [self._action_fullscreen]),
            ("Window", [minimize]),
            ("Help", [help_action]),
        ]

    def _build_macos_menu_bar(self) -> bool:
        """Assemble the native menu bar on macOS only. No-op elsewhere so
        Windows/Linux are unaffected. Returns True when a menu bar was built."""
        if sys.platform != "darwin":
            return False
        menubar = self.menuBar()
        menubar.clear()
        for title, items in self._macos_menu_spec():
            menu = menubar.addMenu(title)
            for item in items:
                if item is None:
                    menu.addSeparator()
                else:
                    menu.addAction(item)
        return True

    def _make_mode_action(self, text: str, mode: str) -> QAction:
        action = QAction(text, self)
        action.setCheckable(True)
        action.triggered.connect(lambda _checked=False, m=mode: self.set_mode(m))
        self._mode_action_group.addAction(action)
        self._mode_actions[mode] = action
        return action

    def _sync_mode_checked_state(self, mode: str) -> None:
        for mode_key, action in self._mode_actions.items():
            previous = action.blockSignals(True)
            action.setChecked(mode_key == mode)
            action.blockSignals(previous)

    def set_color_profile(self, profile: str) -> None:
        """Sync the sidebar combobox to the given profile (unknown values fall back to sRGB)."""
        combo = getattr(self, "color_profile_combo", None)
        if combo is None:
            return
        normalized = (profile or "srgb").strip().lower()
        index = combo.findData(normalized)
        if index < 0:
            index = 0
        prev = combo.blockSignals(True)
        combo.setCurrentIndex(index)
        combo.blockSignals(prev)

    def _on_color_profile_combo_changed(self, _index: int) -> None:
        self.sig_color_profile_changed.emit(str(self.color_profile_combo.currentData()))

    def _on_zoom_combo_changed(self, text: str):
        try:
            pct = float(str(text).replace("%", "").strip())
            scale_val = pct / 100.0
            if _MIN_VIEW_ZOOM <= scale_val <= _MAX_VIEW_ZOOM:
                self.sig_scale_changed.emit(self.current_page, scale_val)
        except ValueError:
            pass

    def _fit_to_view(self):
        target_rect = None
        target_page = self.current_page
        if self.continuous_pages and self.page_items:
            target_page = min(max(self.current_page, 0), len(self.page_items) - 1)
            target_rect = self.page_items[target_page].sceneBoundingRect()
        elif self.page_items:
            target_rect = self.page_items[0].sceneBoundingRect()
            target_page = 0
        elif self.scene.sceneRect().isValid():
            target_rect = self.scene.sceneRect()

        if not target_rect or not target_rect.isValid():
            return

        self.sig_scale_changed.emit(target_page, self.compute_contain_scale_for_page(target_page))

    def _resolve_sidebar_width(self, remembered: int, default_width: int) -> int:
        return default_width if remembered < 50 else remembered

    def _apply_sidebar_sizes(self, *, left_width: int | None = None, right_width: int | None = None) -> None:
        sizes = self.main_splitter.sizes()
        total = sum(sizes)
        if total <= 0:
            total = max(self.main_splitter.width(), 1280)
        left = left_width if left_width is not None else (sizes[0] if self.left_sidebar_widget.isVisible() else 0)
        right = right_width if right_width is not None else (sizes[2] if self.right_sidebar.isVisible() else 0)
        center = max(1, total - int(left) - int(right))
        self.main_splitter.setSizes([max(0, int(left)), center, max(0, int(right))])

    def _focus_left_sidebar_target(self) -> None:
        if self.left_sidebar.currentIndex() == 1 and getattr(self, "search_input", None) is not None:
            self.search_input.setFocus(Qt.ShortcutFocusReason)
            self.search_input.selectAll()
            return
        self.left_sidebar.tabBar().setFocus(Qt.ShortcutFocusReason)

    def _focus_right_sidebar_target(self) -> None:
        current = self.right_stacked_widget.currentWidget()
        if current is not None:
            for child in current.findChildren(QWidget):
                if child.focusPolicy() == Qt.NoFocus:
                    continue
                if not child.isEnabled() or not child.isVisibleTo(current):
                    continue
                child.setFocus(Qt.ShortcutFocusReason)
                if child.hasFocus():
                    return
        self.right_sidebar.setFocus(Qt.ShortcutFocusReason)

    def _ensure_left_sidebar_visible(self, *, focus_target: bool = False) -> None:
        if not self.left_sidebar_widget.isVisible():
            self.left_sidebar_widget.show()
            self._apply_sidebar_sizes(
                left_width=self._resolve_sidebar_width(self._left_sidebar_last_width, 260)
            )
        if focus_target:
            self._focus_left_sidebar_target()

    def _ensure_right_sidebar_visible(self) -> None:
        if self._compact_shell_active or self.right_sidebar.isVisible():
            return
        self.right_sidebar.show()
        self._apply_sidebar_sizes(
            right_width=self._resolve_sidebar_width(self._right_sidebar_last_width, 280)
        )

    def toggle_left_sidebar(self) -> None:
        if self._compact_shell_active:
            return
        if self.left_sidebar_widget.isVisible():
            left_width = self.main_splitter.sizes()[0]
            if left_width >= 50:
                self._left_sidebar_last_width = left_width
            self.left_sidebar_widget.hide()
            self._apply_sidebar_sizes(left_width=0)
            self._focus_page_canvas()
            return
        self.left_sidebar_widget.show()
        self._apply_sidebar_sizes(
            left_width=self._resolve_sidebar_width(self._left_sidebar_last_width, 260)
        )
        self._focus_left_sidebar_target()

    def toggle_right_sidebar(self) -> None:
        if self._compact_shell_active:
            return
        if self.right_sidebar.isVisible():
            right_width = self.main_splitter.sizes()[2]
            if right_width >= 50:
                self._right_sidebar_last_width = right_width
            self.right_sidebar.hide()
            self._apply_sidebar_sizes(right_width=0)
            self._focus_page_canvas()
            return
        self.right_sidebar.show()
        self._apply_sidebar_sizes(
            right_width=self._resolve_sidebar_width(self._right_sidebar_last_width, 280)
        )
        self._focus_right_sidebar_target()

    def _show_thumbnails_tab(self):
        self.ensure_heavy_panels_initialized()
        self._ensure_left_sidebar_visible()
        self.left_sidebar.setCurrentIndex(0)

    def _show_search_tab(self):
        self.ensure_heavy_panels_initialized()
        self._ensure_left_sidebar_visible()
        self.left_sidebar.setCurrentIndex(1)
        self.search_input.setFocus(Qt.ShortcutFocusReason)
        self.search_input.selectAll()

    def _show_annotations_tab(self):
        self.ensure_heavy_panels_initialized()
        self._ensure_left_sidebar_visible()
        self.left_sidebar.setCurrentIndex(2)

    def _show_watermarks_tab(self):
        self.ensure_heavy_panels_initialized()
        self._ensure_left_sidebar_visible()
        self.left_sidebar.setCurrentIndex(3)

    def _setup_left_sidebar(self):
        """Left sidebar: QTabWidget with 縮圖 / 搜尋 / 註解列表 / 浮水印列表. 260px."""
        # 縮圖 (default)
        self.thumbnail_list = _ReorderableThumbnailList(self)
        self.thumbnail_list.setContextMenuPolicy(Qt.CustomContextMenu)
        # Cells always fit the viewport width; a horizontal bar only ever
        # showed a few pixels of overflow.
        self.thumbnail_list.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.thumbnail_list.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOn)
        self.thumbnail_list.viewport().installEventFilter(self)
        self.thumbnail_list.itemClicked.connect(self._on_thumbnail_clicked)
        self.thumbnail_list.page_reordered.connect(self._on_thumbnail_reordered)
        self.thumbnail_list.customContextMenuRequested.connect(self._show_thumbnail_context_menu)
        self.left_sidebar.addTab(self.thumbnail_list, "縮圖")
        call_later(self, 0, self._update_thumbnail_layout_metrics)

        # 搜尋 (on-demand)
        self.search_panel = QWidget()
        search_layout = QVBoxLayout(self.search_panel)
        self.search_input = QLineEdit()
        self.search_input.setPlaceholderText("輸入文字搜尋...")
        self.search_input.textEdited.connect(self._on_search_query_edited)
        self.search_input.returnPressed.connect(self._trigger_search)
        self.search_status_label = QLabel("找到 0 個結果")
        self.search_results_list = QListWidget()
        # One measured row for all: otherwise each page of hits lays every earlier row out again, and a
        # search with thousands of hits stops the window for seconds.  A cut-off row has its tooltip.
        self.search_results_list.setUniformItemSizes(True)
        self.search_results_list.itemClicked.connect(self._on_search_result_clicked)
        nav_layout = QHBoxLayout()
        self.prev_btn = QPushButton("上一個")
        self.prev_btn.clicked.connect(self._navigate_search_previous)
        self.next_btn = QPushButton("下一個")
        self.next_btn.clicked.connect(self._navigate_search_next)
        nav_layout.addWidget(self.prev_btn)
        nav_layout.addWidget(self.next_btn)
        search_layout.addWidget(self.search_input)
        search_layout.addWidget(self.search_status_label)
        search_layout.addWidget(self.search_results_list)
        search_layout.addLayout(nav_layout)
        self.left_sidebar.addTab(self.search_panel, "搜尋")

        # 註解列表
        self.annotation_panel = QWidget()
        annot_layout = QVBoxLayout(self.annotation_panel)
        self.annotation_list = QListWidget()
        self.annotation_list.itemClicked.connect(self._on_annotation_selected)
        annot_layout.addWidget(self.annotation_list)
        self.left_sidebar.addTab(self.annotation_panel, "註解列表")

        # 浮水印列表
        self.watermark_panel = QWidget()
        wm_layout = QVBoxLayout(self.watermark_panel)
        self.watermark_list_widget = QListWidget()
        self.watermark_list_widget.itemClicked.connect(self._on_watermark_selected)
        wm_layout.addWidget(self.watermark_list_widget)
        btn_layout = QHBoxLayout()
        self.watermark_edit_btn = QPushButton("編輯")
        self.watermark_edit_btn.clicked.connect(self._edit_selected_watermark)
        self.watermark_remove_btn = QPushButton("移除")
        self.watermark_remove_btn.clicked.connect(self._remove_selected_watermark)
        btn_layout.addWidget(self.watermark_edit_btn)
        btn_layout.addWidget(self.watermark_remove_btn)
        wm_layout.addLayout(btn_layout)
        self.left_sidebar.addTab(self.watermark_panel, "浮水印列表")

        self.bookmark_panel = QWidget()
        bookmark_layout = QVBoxLayout(self.bookmark_panel)
        self.bookmark_tree = QTreeWidget()
        self.bookmark_tree.setHeaderLabels(["書籤", "頁"])
        self.bookmark_tree.setEditTriggers(QAbstractItemView.EditKeyPressed)
        self.bookmark_tree.itemActivated.connect(self._on_bookmark_activated)
        self.bookmark_tree.itemChanged.connect(self._on_toc_item_changed)
        self.bookmark_tree.setContextMenuPolicy(Qt.CustomContextMenu)
        self.bookmark_tree.customContextMenuRequested.connect(
            self._show_bookmark_context_menu
        )
        bookmark_layout.addWidget(self.bookmark_tree)
        bookmark_buttons = QHBoxLayout()
        for label, handler in (
            ("新增", self._add_bookmark),
            ("刪除", self._delete_selected_bookmark),
            ("上移", lambda: self._move_selected_bookmark(-1)),
            ("下移", lambda: self._move_selected_bookmark(1)),
        ):
            button = QPushButton(label)
            button.clicked.connect(handler)
            bookmark_buttons.addWidget(button)
        bookmark_layout.addLayout(bookmark_buttons)
        self.left_sidebar.addTab(self.bookmark_panel, "書籤")

    def _setup_property_inspector_placeholder(self):
        self.page_info_card = QWidget()
        page_layout = QVBoxLayout(self.page_info_card)
        self.page_info_label = QLabel("載入屬性面板中...")
        self.page_info_label.setWordWrap(True)
        page_layout.addWidget(self.page_info_label)
        page_layout.addStretch()
        self.right_stacked_widget.addWidget(self.page_info_card)

    def _setup_property_inspector(self):
        """Right sidebar: 屬性 — dynamic inspector by mode (page info / 矩形設定 / 螢光筆顏色 / 文字設定). Apply/Cancel."""
        # Page info (no selection)
        self.page_info_card = QWidget()
        page_layout = QVBoxLayout(self.page_info_card)
        self.page_info_label = QLabel("頁面資訊\n尺寸、旋轉等")
        self.page_info_label.setWordWrap(True)
        page_layout.addWidget(self.page_info_label)
        page_layout.addStretch()
        self.right_stacked_widget.addWidget(self.page_info_card)

        # 矩形設定 (rect mode): independent stroke/fill + numeric border.
        self.rect_card = QWidget()
        rect_layout = QVBoxLayout(self.rect_card)
        rect_layout.addWidget(QLabel("矩形設定"))
        self.rect_stroke_color = QColor(0, 120, 212, 255)
        self.rect_color = self.rect_stroke_color  # compatibility alias
        self.rect_stroke_color_btn = QPushButton("邊框顏色")
        self.rect_color_btn = self.rect_stroke_color_btn  # compatibility alias
        self.rect_stroke_color_btn.setStyleSheet(
            "background-color: #0078D4; color: white;"
        )
        self.rect_stroke_color_btn.clicked.connect(self._choose_rect_stroke_color)
        rect_layout.addWidget(self.rect_stroke_color_btn)
        self.rect_fill_enabled = QCheckBox("填滿")
        self.rect_fill_enabled.setChecked(False)
        rect_layout.addWidget(self.rect_fill_enabled)
        self.rect_fill_color = QColor(0, 120, 212, 255)
        self.rect_fill_color_btn = QPushButton("填滿顏色")
        self.rect_fill_color_btn.setStyleSheet(
            "background-color: #0078D4; color: white;"
        )
        self.rect_fill_color_btn.clicked.connect(self._choose_rect_fill_color)
        rect_layout.addWidget(self.rect_fill_color_btn)
        rect_layout.addWidget(QLabel("邊框寬度"))
        self.rect_border_width = QDoubleSpinBox()
        self.rect_border_width.setRange(0.1, 20.0)
        self.rect_border_width.setDecimals(1)
        self.rect_border_width.setSingleStep(0.5)
        self.rect_border_width.setValue(1.0)
        rect_layout.addWidget(self.rect_border_width)
        rect_layout.addWidget(QLabel("透明度"))
        self.rect_opacity = QSlider(Qt.Horizontal)
        self.rect_opacity.setRange(0, 100)
        self.rect_opacity.setValue(100)
        self.rect_opacity.valueChanged.connect(self._update_rect_opacity)
        rect_layout.addWidget(self.rect_opacity)
        self.rect_apply_btn = QPushButton("套用")
        self.rect_cancel_btn = QPushButton("取消")
        rect_layout.addWidget(self.rect_apply_btn)
        rect_layout.addWidget(self.rect_cancel_btn)
        rect_layout.addStretch()
        self.right_stacked_widget.addWidget(self.rect_card)

        # 螢光筆顏色與透明度 (highlight mode only)
        self.highlight_card = QWidget()
        hl_layout = QVBoxLayout(self.highlight_card)
        hl_layout.addWidget(QLabel("螢光筆顏色"))
        self.highlight_color = QColor(255, 255, 0, 128)
        self.highlight_color_btn = QPushButton("■ 螢光筆顏色")
        self.highlight_color_btn.setStyleSheet("background-color: #FFFF00;")
        self.highlight_color_btn.clicked.connect(self._choose_highlight_color)
        hl_layout.addWidget(self.highlight_color_btn)
        hl_layout.addWidget(QLabel("透明度"))
        self.highlight_opacity = QSlider(Qt.Horizontal)
        self.highlight_opacity.setRange(0, 100)
        self.highlight_opacity.setValue(round(self.highlight_color.alphaF() * 100))
        self.highlight_opacity.valueChanged.connect(self._update_highlight_opacity)
        hl_layout.addWidget(self.highlight_opacity)
        hl_layout.addStretch()
        self.right_stacked_widget.addWidget(self.highlight_card)

        # 標記線 (markup_line mode): combined underline/strikeout tool. Each
        # style remembers its own color/opacity independently (e.g. underline
        # yellow, strikeout red) so switching styles doesn't clobber the
        # other's setting. Line width is not adjustable: PyMuPDF's Underline/
        # StrikeOut annotation subtypes reject set_border() outright (there is
        # no PDF-level width concept for these types); a width control would
        # require switching to a generic Line annotation instead, which trades
        # away semantic underline/strikeout recognition in other PDF readers —
        # deferred, see TODOS.md.
        self.markup_line_style = "underline"
        self.underline_color = QColor(255, 255, 0, 128)
        self.strikeout_color = QColor(255, 0, 0, 128)
        self.markup_line_card = QWidget()
        ml_layout = QVBoxLayout(self.markup_line_card)
        ml_layout.addWidget(QLabel("標記線設定"))
        self.markup_line_underline_radio = QRadioButton("底線")
        self.markup_line_underline_radio.setChecked(True)
        self.markup_line_strikeout_radio = QRadioButton("刪除線")
        self.markup_line_style_group = QButtonGroup(self.markup_line_card)
        self.markup_line_style_group.addButton(self.markup_line_underline_radio)
        self.markup_line_style_group.addButton(self.markup_line_strikeout_radio)
        self.markup_line_underline_radio.toggled.connect(
            lambda checked: checked and self._on_markup_line_style_changed("underline")
        )
        self.markup_line_strikeout_radio.toggled.connect(
            lambda checked: checked and self._on_markup_line_style_changed("strikeout")
        )
        ml_layout.addWidget(self.markup_line_underline_radio)
        ml_layout.addWidget(self.markup_line_strikeout_radio)
        self.markup_line_color_btn = QPushButton("■ 顏色")
        self.markup_line_color_btn.setStyleSheet(f"background-color: {self.underline_color.name()};")
        self.markup_line_color_btn.clicked.connect(self._choose_markup_line_color)
        ml_layout.addWidget(self.markup_line_color_btn)
        ml_layout.addWidget(QLabel("透明度"))
        self.markup_line_opacity = QSlider(Qt.Horizontal)
        self.markup_line_opacity.setRange(0, 100)
        self.markup_line_opacity.setValue(round(self.underline_color.alphaF() * 100))
        self.markup_line_opacity.valueChanged.connect(self._update_markup_line_opacity)
        ml_layout.addWidget(self.markup_line_opacity)
        ml_layout.addStretch()
        self.right_stacked_widget.addWidget(self.markup_line_card)

        # 文字設定: Font Source Han Serif TC, size 12pt, checkbox 垂直文字擴展時左移
        self.text_card = QWidget()
        # UI step 5: a press on a disabled child (Apply while the preview is
        # pending) or on the card's blank area gives focus to the first
        # ClickFocus ancestor. Without this that was ``rightPanel`` -- outside
        # the edit context -- so the focus-out finalize committed the
        # unverified text and closed the editor. The card is edit context.
        self.text_card.setFocusPolicy(Qt.ClickFocus)
        text_layout = QVBoxLayout(self.text_card)
        text_layout.addWidget(QLabel("文字設定"))
        self.text_font = QComboBox()
        self.text_font.addItem("Sans (helv)", "helv")
        self.text_font.addItem("Serif (tiro)", "tiro")
        self.text_font.addItem("Mono (cour)", "cour")
        # Keep distinct CJK choices so CJK text can actually change family.
        self.text_font.addItem("CJK Sans (china-ss)", "china-ss")
        self.text_font.addItem("CJK Serif (china-ts)", "china-ts")
        self.text_font.addItem("CJK Auto (cjk)", "cjk")
        self.text_font.addItem("Microsoft JhengHei", "microsoft jhenghei")
        self.text_font.addItem("PMingLiU", "pmingliu")
        self.text_font.addItem("DFKai-SB", "dfkai-sb")
        self.text_font.setCurrentIndex(0)
        self.text_size = QComboBox()
        self.text_size.setEditable(True)
        self.text_size.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self.text_size.addItems([str(i) for i in range(8, 30, 2)])
        self.text_size.setCurrentText("12")
        self._last_valid_text_size_text = "12"
        self._text_size_input_dirty = False
        text_size_input = self.text_size.lineEdit()
        if text_size_input is not None:
            validator = _FontSizeInputValidator(1.0, 999.9, 1, text_size_input)
            validator.setNotation(QDoubleValidator.Notation.StandardNotation)
            text_size_input.setValidator(validator)
            text_size_input.installEventFilter(self)
            text_size_input.textEdited.connect(self._on_text_size_input_edited)
            text_size_input.editingFinished.connect(self._commit_text_size_input)
        self.text_size.currentIndexChanged.connect(self._on_text_size_preset_changed)
        text_layout.addWidget(QLabel("字型"))
        text_layout.addWidget(self.text_font)
        text_layout.addWidget(QLabel("字級大小 (pt)"))
        text_layout.addWidget(self.text_size)
        self.vertical_shift_left_cb = QCheckBox("垂直文字擴展時左移")
        self.vertical_shift_left_cb.setChecked(True)
        text_layout.addWidget(self.vertical_shift_left_cb)
        self.text_target_mode_combo = QComboBox()
        self.text_target_mode_combo.addItem("詞 / Run（精準）", "run")
        self.text_target_mode_combo.addItem("段落（整段）", "paragraph")
        # Critique step 12 (2026-10-02): word/run is the shipped default
        # (plan section 3); paragraph stays an explicit choice.  Not persisted.
        self.text_target_mode_combo.setCurrentIndex(self.text_target_mode_combo.findData("run"))
        self.text_target_mode_combo.currentIndexChanged.connect(self._on_text_target_mode_changed)
        text_layout.addWidget(QLabel("文字選取粒度"))
        text_layout.addWidget(self.text_target_mode_combo)
        self.line_spacing_row = LineSpacingRow(self.text_card)
        self.line_spacing_row.apply_requested.connect(self._on_line_spacing_requested)
        text_layout.addWidget(self.line_spacing_row)
        # R4-2: Apply / Cancel, the refusal reason and the rebuild consent live
        # in the inline bar beside the editor (_build_text_action_bar), not here.
        text_layout.addStretch()
        self.right_stacked_widget.addWidget(self.text_card)
        self._sync_text_property_panel_state()

    def _choose_rect_stroke_color(self) -> None:
        color = QColorDialog.getColor(
            self.rect_stroke_color, self, "選擇邊框顏色"
        )
        if color.isValid():
            color.setAlphaF(self.rect_opacity.value() / 100.0)
            self.rect_stroke_color = color
            self.rect_color = self.rect_stroke_color
            self.rect_stroke_color_btn.setStyleSheet(
                f"background-color: {color.name()}; color: white;"
            )

    def _choose_rect_color(self) -> None:
        self._choose_rect_stroke_color()

    def _choose_rect_fill_color(self) -> None:
        color = QColorDialog.getColor(
            self.rect_fill_color, self, "選擇填滿顏色"
        )
        if color.isValid():
            color.setAlphaF(self.rect_opacity.value() / 100.0)
            self.rect_fill_color = color
            self.rect_fill_color_btn.setStyleSheet(
                f"background-color: {color.name()}; color: white;"
            )

    def _update_rect_opacity(self) -> None:
        alpha = self.rect_opacity.value() / 100.0
        self.rect_stroke_color.setAlphaF(alpha)
        self.rect_fill_color.setAlphaF(alpha)
        self.rect_color = self.rect_stroke_color

    def _choose_highlight_color(self):
        color = QColorDialog.getColor(self.highlight_color, self, "選擇螢光筆顏色")
        if color.isValid():
            color.setAlphaF(self.highlight_opacity.value() / 100.0)
            self.highlight_color = color
            self.highlight_color_btn.setStyleSheet(f"background-color: {color.name()};")

    def _update_highlight_opacity(self) -> None:
        self.highlight_color.setAlphaF(self.highlight_opacity.value() / 100.0)

    def _markup_line_current_color(self) -> QColor:
        return self.underline_color if self.markup_line_style == "underline" else self.strikeout_color

    def _refresh_markup_line_controls(self) -> None:
        """Sync the color button/opacity slider to the currently selected style's
        independently-remembered color, so switching styles never clobbers the
        other style's setting."""
        color = self._markup_line_current_color()
        self.markup_line_color_btn.setStyleSheet(f"background-color: {color.name()};")
        blocked = self.markup_line_opacity.blockSignals(True)
        self.markup_line_opacity.setValue(round(color.alphaF() * 100))
        self.markup_line_opacity.blockSignals(blocked)

    def _on_markup_line_style_changed(self, style: str) -> None:
        self.markup_line_style = style
        self._refresh_markup_line_controls()

    def _choose_markup_line_color(self) -> None:
        current = self._markup_line_current_color()
        color = QColorDialog.getColor(current, self, "選擇標記線顏色")
        if color.isValid():
            color.setAlphaF(self.markup_line_opacity.value() / 100.0)
            if self.markup_line_style == "underline":
                self.underline_color = color
            else:
                self.strikeout_color = color
            self.markup_line_color_btn.setStyleSheet(f"background-color: {color.name()};")

    def _update_markup_line_opacity(self) -> None:
        self._markup_line_current_color().setAlphaF(self.markup_line_opacity.value() / 100.0)

    def _on_text_target_mode_changed(self):
        combo = getattr(self, "text_target_mode_combo", None)
        if combo is None:
            return
        mode = combo.currentData()
        if mode not in ("run", "paragraph"):
            mode = "run"
        self.sig_text_target_mode_changed.emit(mode)
        if getattr(self, "current_mode", "browse") == "edit_text":
            self._draw_all_block_outlines()
        # force hover target refresh under new granularity
        self._last_hover_scene_pos = None

    def _build_text_action_bar(self) -> None:
        """R4-2: create the inline Apply/Cancel/reason bar once, as a child of
        the graphics view's viewport (so a 0 px right sidebar cannot hide it)."""
        existing = getattr(self, "text_action_bar", None)
        if existing is not None and shiboken6.isValid(existing):
            return
        bar = TextInlineActionBar(self.graphics_view.viewport())
        self.text_action_bar = bar
        self.text_apply_btn = bar.apply_btn
        self.text_cancel_btn = bar.cancel_btn
        self.text_plan_status_label = bar.status_label
        self.text_rebuild_btn = bar.rebuild_btn
        self.text_shift_btn = bar.shift_btn
        bar.apply_btn.clicked.connect(self._on_text_apply_clicked)
        bar.cancel_btn.clicked.connect(self._on_text_cancel_clicked)
        bar.rebuild_btn.clicked.connect(self._on_text_rebuild_clicked)
        bar.shift_btn.clicked.connect(self._on_text_shift_clicked)
        bar.move_grip.drag_started.connect(self._on_move_grip_started)
        bar.move_grip.drag_moved.connect(self._on_move_grip_moved)
        bar.move_grip.drag_finished.connect(self._on_move_grip_finished)
        bar.live_text_strip.geometry_changed.connect(self._sync_text_action_bar)
        bar.live_text_strip.anchor_changed.connect(self._update_ime_anchor)
        self.graphics_view.horizontalScrollBar().valueChanged.connect(
            lambda *_: self._position_text_action_bar()
        )
        self.graphics_view.verticalScrollBar().valueChanged.connect(
            lambda *_: self._position_text_action_bar()
        )

    def _chain_text_action_bar_tab_order(self) -> None:
        """KBD-1: the bar's buttons are ``Qt.TabFocus`` (keyboard yes, mouse no) but the
        bar lives under the graphics view's viewport, so Qt's default chain puts them
        nowhere near the property card.  Chain them right after the card's last control,
        the order the buttons had at HEAD (Ctrl+Alt+R, Tab..., Space).

        Run from ``_sync_text_action_bar`` (every editor open passes through it), not at
        build time: ``QWidget.setTabOrder`` is ignored while the card and the bar are not
        yet in one window, and stacking or re-parenting a panel resets its chain.
        Idempotent: it re-links only when the chain is not already in order."""
        bar = getattr(self, "text_action_bar", None)
        last = getattr(self, "text_target_mode_combo", None)
        if bar is None or last is None:
            return
        buttons = (bar.rebuild_btn, bar.shift_btn, bar.apply_btn, bar.cancel_btn)
        chain = (last, *buttons)
        if all(a.nextInFocusChain() is b for a, b in zip(chain, chain[1:])):
            return
        for button in buttons:
            QWidget.setTabOrder(last, button)
            last = button

    def _live_text_editor_proxy(self):
        """The live editor's scene proxy, or None (no editor, torn down, or
        removed from the scene)."""
        proxy = getattr(self, "text_editor", None)
        if proxy is None:
            return None
        try:
            if proxy.widget() is None or proxy.scene() is not self.scene:
                return None
        except RuntimeError:
            return None
        return proxy

    def _sync_text_action_bar(self) -> None:
        """R4-2: size and place the bar for the current refusal state, or hide
        it when no editor is live."""
        bar = getattr(self, "text_action_bar", None)
        if bar is None:
            return
        if self._live_text_editor_proxy() is None:
            bar.hide()
            return
        self._chain_text_action_bar_tab_order()
        strip = getattr(bar, "live_text_strip", None)
        if strip is not None:
            # The strip may not outgrow the viewport (bar margins + frame: 24 px).
            strip.set_available_width(self.graphics_view.viewport().width() - 8 - 24)
        # Row 0 (the strip) changes height while the user types: force the layout to
        # take the new size BEFORE the placement reads bar.size(), or the first frame
        # after a height change is placed with the old one and may overlap the box.
        layout = bar.layout()
        if layout is not None:
            layout.invalidate()
            layout.activate()
        bar.adjustSize()
        self._position_text_action_bar()

    # ── live text strip (round 6, P1): bound/unbound at the editor-lifecycle chokepoints ──

    def _live_text_strip(self):
        """The action bar's live text strip, or None (no bar built yet)."""
        return getattr(getattr(self, "text_action_bar", None), "live_text_strip", None)

    def _bind_live_text_strip(self, editor) -> None:
        """Called by ``TextEditManager._install_editor_in_scene``."""
        strip = self._live_text_strip()
        if strip is None:
            return
        strip.bind(editor)
        set_provider = getattr(editor, "set_ime_anchor_provider", None)
        if callable(set_provider):
            set_provider(self._live_strip_ime_anchor)

    def _unbind_live_text_strip(self, proxy=None) -> None:
        """Called by ``TextEditManager._teardown_editor`` (deleted-proxy-proof)."""
        strip = self._live_text_strip()
        if strip is not None:
            strip.unbind()
        try:
            widget = proxy.widget() if proxy is not None else None
            if widget is not None and hasattr(widget, "set_ime_anchor_provider"):
                widget.set_ime_anchor_provider(None)
        except (AttributeError, RuntimeError):
            logger.debug("IME anchor provider reset skipped")

    def _live_strip_ime_anchor(self):
        """The strip caret as the editor's ``ImCursorRectangle`` (editor/proxy-local
        coordinates, rotation-proof), or None -> the editor's own box anchor.  None
        whenever the bar is not placed (``compute_inline_action_bar_pos`` returns None
        when the editor is off the viewport)."""
        bar = getattr(self, "text_action_bar", None)
        proxy = self._live_text_editor_proxy()
        if bar is None or proxy is None or not bar.isVisible():
            return None
        strip = bar.live_text_strip
        if not strip.isVisible():
            return None
        viewport = self.graphics_view.viewport()
        caret = strip.caret_rect()
        top_left = strip.mapTo(viewport, caret.topLeft())
        scene_polygon = self.graphics_view.mapToScene(QRect(top_left, caret.size()))
        local = proxy.mapFromScene(scene_polygon).boundingRect()
        if local.width() < 1.0:
            local.setWidth(1.0)
        return local

    def _update_ime_anchor(self) -> None:
        """Tell the input method the cursor rectangle moved (strip caret, text, bar)."""
        try:
            QGuiApplication.inputMethod().update(Qt.ImCursorRectangle)
        except (AttributeError, RuntimeError):
            logger.debug("input method anchor update skipped")

    def _position_text_action_bar(self) -> None:
        """Place the bar, then re-anchor the IME candidate window (the strip caret moved
        with it)."""
        self._place_text_action_bar()
        self._update_ime_anchor()

    def _place_text_action_bar(self) -> None:
        """Absolute placement (never a delta: QGraphicsView may already have
        scrolled its viewport children).  Raised only on the hidden -> shown
        transition so later toasts stay on top.  Also runs from a deferred
        timer after a viewport resize, so it must survive teardown."""
        bar = getattr(self, "text_action_bar", None)
        graphics_view = getattr(self, "graphics_view", None)
        if bar is None or graphics_view is None:
            return
        try:
            proxy = self._live_text_editor_proxy()
            if proxy is None:
                bar.hide()
                return
            viewport = graphics_view.viewport()
            editor_rect = graphics_view.mapFromScene(
                proxy.mapRectToScene(proxy.boundingRect())
            ).boundingRect()
            pos = compute_inline_action_bar_pos(editor_rect, bar.size(), viewport.rect())
            if pos is None or not proxy.isVisible():
                bar.hide()
                return
            bar.move(pos)
            if bar.isHidden():
                bar.show()
                bar.raise_()
        except RuntimeError:
            # A Qt object was already deleted (window teardown).
            return

    def _on_text_apply_clicked(self):
        # "Apply" commits current inline-editor content/style to the PDF.
        if self.text_editor and self.text_editor.widget():
            if not self._ensure_text_edit_manager().apply_permitted():
                # UI step 5: no verified preview for the current text yet --
                # keep the editor and the typed input (click-away decision).
                self._sync_text_apply_enabled()
                return
            self._finalize_text_edit(TextEditFinalizeReason.APPLY)

    def set_text_plan_preview_required(self, required: bool) -> None:
        """UI step 5: the Controller says whether plan preview is on (only
        then can a token arrive, so only then does Apply wait for one)."""
        self._text_plan_preview_required = bool(required)
        self._sync_text_apply_enabled()

    def _on_text_rebuild_clicked(self) -> None:
        """UI step 10: "改用重建文字…" -- the explicit, per-request rebuild
        consent.  The request is built in ``view/text_editing.py``
        (critique B4); a click while no rebuildable refusal is current
        (stale, queued) does nothing."""
        if self.text_editor and self.text_editor.widget():
            self._ensure_text_edit_manager().request_rebuild()
            self._sync_text_apply_enabled()
            if self.text_editor and self.text_editor.widget():
                # Declined or refused: the kept editor's re-armed preview
                # momentarily hides this button (Tab-focused for a keyboard user), which would push
                # focus out of the edit context and finalize FOCUS_OUTSIDE.
                # Hand focus back to the editor so typing simply continues.
                self.text_editor.widget().setFocus(Qt.OtherFocusReason)

    def _sync_line_spacing_row(self) -> None:
        """行距 belongs to the paragraph in the live editor; asked once per editor."""
        row = getattr(self, "line_spacing_row", None)
        if row is None:
            return
        proxy = getattr(self, "text_editor", None)
        editor = proxy.widget() if proxy else None
        if editor is not getattr(self, "_line_spacing_editor", None):
            self._line_spacing_editor = editor
            ask = getattr(getattr(self, "controller", None), "line_spacing_at", None)
            run_id = getattr(self, "editing_target_span_id", None)
            spacing = None
            if (
                editor is not None
                and callable(ask)
                and run_id
                and getattr(self, "editing_target_mode", None) == "paragraph"
                and getattr(self, "editing_intent", "edit_existing") == "edit_existing"
            ):
                spacing = ask(self._editing_page_idx + 1, run_id)
            row.show_spacing(spacing)
        if editor is not None and not row.isHidden():
            row.set_may_apply(not self._ensure_text_edit_manager().has_changes())

    def _on_line_spacing_requested(self, multiple: float, connected: bool) -> None:
        manager = self._ensure_text_edit_manager()
        if not (self.text_editor and self.text_editor.widget()) or manager.has_changes():
            return
        request = (
            self._editing_page_idx + 1, self.editing_target_span_id, multiple, connected,
            getattr(self, "editing_session_id", None),
        )
        manager.finalize_text_edit(TextEditFinalizeReason.APPLY)  # nothing typed: it only closes
        if not self.text_editor:
            self.sig_set_line_spacing.emit(*request)

    def _on_text_shift_clicked(self) -> None:
        """"推開下方段落": apply the edit and move the paragraphs below it."""
        if self.text_editor and self.text_editor.widget():
            self._ensure_text_edit_manager().request_shift()
            self._sync_text_apply_enabled()
            if self.text_editor and self.text_editor.widget():
                self.text_editor.widget().setFocus(Qt.OtherFocusReason)

    def _sync_text_apply_enabled(self) -> None:
        """Gate the inline Apply on a current-generation plan token, and show
        the current refusal (UI step 10)."""
        try:
            self._sync_text_refusal_state()
            self._sync_line_spacing_row()
            button = getattr(self, "text_apply_btn", None)
            if button is None or not hasattr(button, "setEnabled"):
                return
            text_editor = getattr(self, "text_editor", None)
            if not (text_editor and text_editor.widget()):
                button.setEnabled(False)
                return
            button.setEnabled(bool(self._ensure_text_edit_manager().apply_permitted()))
        finally:
            # R4-2: label/rebuild visibility changed the bar's size.
            self._sync_text_action_bar()

    def _sync_text_refusal_state(self) -> None:
        """UI step 10: the refusal reason (plain text) and the rebuild
        button follow the live editor's CURRENT generation only."""
        label = getattr(self, "text_plan_status_label", None)
        button = getattr(self, "text_rebuild_btn", None)
        if label is None or button is None:
            return
        text_editor = getattr(self, "text_editor", None)
        editor = text_editor.widget() if (text_editor and text_editor.widget()) else None
        manager = self._ensure_text_edit_manager() if editor is not None else None
        reason = manager.current_rejection_reason() if manager is not None else None
        text = rejection_reason_text(reason)
        label.setText(text)
        label.setHidden(not text)
        offered = manager is not None and manager.rebuild_offered()
        button.setHidden(not offered)
        button.setEnabled(bool(offered))
        shift = getattr(self, "text_shift_btn", None)
        if shift is not None:
            room = manager is not None and manager.shift_offered()
            shift.setHidden(not room)
            shift.setEnabled(bool(room))
        if editor is not None and hasattr(editor, "setToolTip"):
            editor.setToolTip(text)

    def _on_text_cancel_clicked(self):
        if not self.text_editor or not self.text_editor.widget():
            return
        keep_edit_mode = self.current_mode == "edit_text"
        self._finalize_text_edit(TextEditFinalizeReason.CANCEL_BUTTON)
        if keep_edit_mode and self.current_mode != "edit_text":
            self.set_mode("edit_text")

    def _set_text_property_actions_enabled(self, enabled: bool) -> None:
        for attr in ("text_apply_btn", "text_cancel_btn"):
            button = getattr(self, attr, None)
            if button is not None and hasattr(button, "setEnabled"):
                button.setEnabled(bool(enabled))

    def _set_text_property_font_and_size(
        self,
        font_name: str | None,
        font_size: float | int | None,
    ) -> None:
        if getattr(self, "text_font", None) is None or getattr(self, "text_size", None) is None:
            return

        if font_name:
            self._set_text_font_by_pdf(str(font_name))

        if font_size is None:
            return

        try:
            size_value = float(font_size)
        except (TypeError, ValueError):
            return

        size_str = _format_font_size(size_value)
        if self.text_size.findText(size_str) == -1:
            self.text_size.addItem(size_str)
        self.text_size.setCurrentText(size_str)

    def _sync_text_property_panel_state(self) -> None:
        text_card = getattr(self, "text_card", None)
        stacked = getattr(self, "right_stacked_widget", None)
        if text_card is None or stacked is None:
            return

        text_editor = getattr(self, "text_editor", None)
        editor_widget = text_editor.widget() if (text_editor and text_editor.widget()) else None
        has_live_editor = editor_widget is not None
        self._set_text_property_actions_enabled(has_live_editor)
        # Finalize policy completion (defect 5): ALWAYS re-sync -- without a
        # live editor this hides the refusal reason and the rebuild button
        # and disables Apply (shared panel state must not outlive it).
        self._sync_text_apply_enabled()

        if has_live_editor:
            pdf_font_name = getattr(self, "editing_font_name", None)
            pdf_font_size = getattr(self, "_editing_current_pdf_size", None)
            if pdf_font_size is None:
                pdf_font_size = getattr(self, "_editing_initial_size", None)
            if pdf_font_name is None:
                font = editor_widget.font() if hasattr(editor_widget, "font") else None
                if font is not None:
                    pdf_font_name = self._qt_font_to_pdf(font.family())
                    if pdf_font_size is None:
                        pdf_font_size = font.pointSizeF() or font.pointSize()
            self._set_text_property_font_and_size(pdf_font_name, pdf_font_size)
            stacked.setCurrentWidget(text_card)
            return

        current_mode = getattr(self, "current_mode", "browse")

        if current_mode in ("rect", "highlight", "markup_line"):
            # set_mode() already picked rect_card/highlight_card/markup_line_card
            # for these modes; this function only arbitrates the text-font panel
            # vs page_info_card and must not steal the panel back from a mode it
            # doesn't own.
            return

        if current_mode in ("add_text", "edit_text"):
            stacked.setCurrentWidget(text_card)
            return

        if self._selected_text_has_context():
            info = getattr(self, "_selected_text_hit_info", None)
            if info is not None:
                self._set_text_property_font_and_size(
                    getattr(info, "font", None),
                    getattr(info, "size", None),
                )
                target_mode = getattr(info, "target_mode", None)
                combo = getattr(self, "text_target_mode_combo", None)
                if combo is not None and target_mode in ("run", "paragraph"):
                    idx = combo.findData(target_mode)
                    if idx >= 0:
                        combo.blockSignals(True)
                        combo.setCurrentIndex(idx)
                        combo.blockSignals(False)
            stacked.setCurrentWidget(text_card)
            return

        page_info_card = getattr(self, "page_info_card", None)
        if page_info_card is not None:
            stacked.setCurrentWidget(page_info_card)

    def _update_status_bar(self):
        """更新狀態列：已修改、模式、頁/縮放；搜尋模式時顯示找到 X 個結果 • 按 Esc 關閉搜尋."""
        if getattr(self, "_status_bar_override_message", None):
            self.status_bar.showMessage(self._status_bar_override_message)
            return
        if getattr(self, "_lost_session_status", None):
            self.status_bar.showMessage(self._lost_session_status)
            return
        scale = getattr(self, "scale", 1.0)
        total = getattr(self, "total_pages", 0)
        cur = getattr(self, "current_page", 0)
        parts = []
        if self.controller is not None and self.controller.has_unsaved_changes():
            parts.append("已修改")
        if getattr(self, "left_sidebar", None) and self.left_sidebar.currentIndex() == 1 and getattr(self, "current_search_results", None) and self.current_search_results:
            parts.append(f"找到 {len(self.current_search_results)} 個結果 • 按 Esc 關閉搜尋")
        parts.append("連續捲動")
        if total > 0:
            parts.append(f"頁面 {cur + 1}/{total}")
        parts.append(f"縮放 {int(scale * 100)}%")
        if getattr(self, "status_bar", None):
            self.status_bar.showMessage(" • ".join(parts))

    def set_status_bar_override_message(self, message: str | None) -> None:
        self._status_bar_override_message = message or None
        self._update_status_bar()

    def vector_delete_progress(self, stage: int = 0, done: int = 0, total: int = 0) -> None:
        """Paint immediately, including before synchronous planning. No nested event loop."""
        bar = getattr(self, "_vector_progress", None)
        if not stage:
            if bar is not None:
                bar.hide()
            return
        viewport = self.graphics_view.viewport()
        if bar is None:
            bar = self._vector_progress = QProgressBar(viewport)
            bar.setAttribute(Qt.WA_TransparentForMouseEvents)
            bar.setAlignment(Qt.AlignCenter)
            bar.setStyleSheet(
                "QProgressBar { background: #eef2fa; color: #14254a; border: 1px solid #7794ca; border-radius: 5px; }"
                "QProgressBar::chunk { background: #a9caff; }"
            )
        width = min(360, viewport.width())
        bar.setGeometry((viewport.width() - width) // 2, viewport.height() - 98, width, 32)
        label = ("準備刪除向量物件", "寫入並驗證文件", "更新頁面")[stage - 1]
        bar.setFormat(f"{stage}/3  {label}…" + (f"  {done}/{total}" if total > 0 else ""))
        bar.setRange(0, 3)
        bar.setValue(stage)
        bar.show()
        bar.raise_()
        bar.repaint()

    def _show_toast(self, message: str, duration_ms: int = 1500, tone: str = "success") -> None:
        """Show a brief overlay toast message at the bottom-center of the viewport."""
        toast = QLabel(plain_text(message), self.graphics_view.viewport())
        toast.setAttribute(Qt.WA_TransparentForMouseEvents)
        if self.current_mode == "vector":
            previous = getattr(self, "_vector_toast_label", None)
            if previous is not None and shiboken6.isValid(previous):
                previous.hide()
            self._vector_toast_label = toast
        toast.setAlignment(Qt.AlignCenter)
        if tone == "error":
            background = "rgba(180,40,40,220)"
        elif tone == "warning":
            background = "rgba(170,110,20,230)"
        else:
            background = "rgba(40,40,40,200)"
        toast.setStyleSheet(
            f"background-color: {background}; color: white; "
            "border-radius: 6px; padding: 6px 14px; font-size: 13px;"
        )
        toast.adjustSize()
        vp = self.graphics_view.viewport()
        room = max(1, vp.width() - 16)
        if self.current_mode == "vector" and toast.width() > room:  # wrapped only then: a wrapping label sizes itself narrow
            toast.setWordWrap(True)
            toast.setFixedWidth(room)
            toast.adjustSize()
        x = (vp.width() - toast.width()) // 2
        y = vp.height() - toast.height() - 24
        toast.move(x, y)
        toast.show()
        call_later(toast, duration_ms, toast.deleteLater)

    def notify_degraded_commit(self, message: str) -> None:
        """Task 12 P0-C phase 1: present a degraded commit distinctly.

        One warning-tone toast per degraded edit; the Controller guarantees
        it calls this at most once per commit. The message carries reason
        codes only (privacy contract) — this method must never append
        document-derived content to it."""
        self._show_toast(message, duration_ms=5000, tone="warning")

    def set_mode(self, mode: str):
        self._ensure_object_selection_manager().bump_object_click_generation()  # H4
        self.bump_interaction_epoch()
        mode = mode if mode in self._VALID_MODES or (mode == "vector" and vector_edit_enabled()) else "browse"
        if mode == "text_edit":
            mode = "edit_text"
        if mode != "browse" and not self._heavy_panels_initialized:
            self.ensure_heavy_panels_initialized()
        if self.text_editor and mode == self.current_mode:
            # R4-4: re-entering the current mode (F2 / ribbon re-click) is not
            # a mode switch.  MODE_SWITCH is close-always, so finalizing here
            # would discard un-applied input; the body below would also reset
            # the drag state and redraw the outlines under the live editor.
            self._sync_mode_checked_state(mode)
            self._sync_text_property_panel_state()
            widget = self.text_editor.widget()
            if widget is not None:
                self.graphics_view.setFocus(Qt.OtherFocusReason)
                widget.setFocus(Qt.OtherFocusReason)
            self._ensure_text_edit_manager().notify_same_mode_reentry()
            return
        if self.text_editor:
            result = self._finalize_text_edit(TextEditFinalizeReason.MODE_SWITCH)
            if result is not None and result.outcome == TextEditOutcome.COMMITTED:
                # Task 12 P0-C phase 2 verification / UI step 9: the success
                # toast follows the Controller's REAL result, which finalize
                # now pulls itself (right after the emit) and carries on the
                # result; REJECTED_STRICT, TARGET_BLOCK_NOT_FOUND,
                # FALLBACK_DECLINED and an unknown state (None) never show it
                # -- "assume success" is never the safe default here.
                controller = getattr(self, "controller", None)
                edit_result = result.edit_result
                from view.text_editing import EditTextResult

                if edit_result is EditTextResult.SUCCESS:
                    # A degraded commit already showed its warning notice —
                    # the plain success toast would contradict it (P0-C
                    # phase 1).
                    degraded = bool(
                        controller is not None
                        and hasattr(controller, "consume_last_edit_degraded")
                        and controller.consume_last_edit_degraded()
                    )
                    if not degraded:
                        self._show_toast("文字已儲存")
        if self.current_mode == 'browse' and mode != 'browse':
            self._reset_browse_hover_cursor()
            self._clear_text_selection()
        if self.current_mode == "vector" and mode != "vector":
            self._ensure_vector_selection_manager().clear()
            self.sig_vector_clear.emit(0)
        if self.current_mode != mode:
            # Object selection (frame, rotate handle, resize handles) is
            # mode-specific; carrying it across a mode switch leaves orphan
            # overlay items on the page.
            self._clear_object_selection()
        self._clear_rect_preview()
        self._reset_editor_hover_cursor()
        # 切換模式時清除所有拖曳/待定狀態
        self._drag_pending = False
        self._drag_active = False
        self._text_edit_drag_state = TextEditDragState.IDLE
        self._drag_start_scene_pos = None
        self._drag_editor_start_pos = None
        self._pending_text_info = None
        _prev_mode = self.current_mode
        if mode != 'edit_text':
            self._clear_hover_highlight()
            self._clear_all_block_outlines()
            self.cancel_text_prewarm()
            self._outline_redraw_timer.stop()
            if _prev_mode == 'edit_text':
                try:
                    self.sig_viewport_changed.disconnect(self._schedule_outline_redraw)
                except Exception:
                    pass
                try:
                    self.sig_scale_changed.disconnect(self._schedule_outline_redraw)
                except Exception:
                    pass
        self.current_mode = mode
        self._sync_mode_checked_state(mode)
        self.sig_mode_changed.emit(mode)

        if mode in ['rect', 'highlight', 'markup_line', 'add_annotation']:
            self.graphics_view.setDragMode(QGraphicsView.NoDrag)
            self.graphics_view.viewport().setCursor(Qt.CrossCursor)
            if mode == 'rect':
                self.right_stacked_widget.setCurrentWidget(self.rect_card)
                self._ensure_right_sidebar_visible()
            elif mode == 'highlight':
                self.right_stacked_widget.setCurrentWidget(self.highlight_card)
                self._ensure_right_sidebar_visible()
            elif mode == 'markup_line':
                self.right_stacked_widget.setCurrentWidget(self.markup_line_card)
                self._ensure_right_sidebar_visible()
            else:
                self.right_stacked_widget.setCurrentWidget(self.page_info_card)
        elif mode == 'add_text':
            self.graphics_view.setDragMode(QGraphicsView.NoDrag)
            self.graphics_view.viewport().setCursor(Qt.IBeamCursor)
            self.right_stacked_widget.setCurrentWidget(self.text_card)
            self._ensure_right_sidebar_visible()
            if not self._add_text_default_font_applied:
                self._set_text_font_by_pdf(self._add_text_default_pdf_font)
                if self.text_size.findText(str(self._add_text_default_size)) == -1:
                    self.text_size.addItem(str(self._add_text_default_size))
                self.text_size.setCurrentText(str(self._add_text_default_size))
                self._add_text_default_font_applied = True
        elif mode == 'edit_text':
            self.right_stacked_widget.setCurrentWidget(self.text_card)
            self._ensure_right_sidebar_visible()
            self._draw_all_block_outlines()
            if _prev_mode != 'edit_text':   # only connect on mode transition, not re-entry
                try:
                    self.sig_viewport_changed.connect(self._schedule_outline_redraw)
                except Exception:
                    pass
                try:
                    self.sig_scale_changed.connect(self._schedule_outline_redraw)
                except Exception:
                    pass
        elif mode == 'objects':
            self.graphics_view.setDragMode(QGraphicsView.NoDrag)
            self.graphics_view.viewport().setCursor(Qt.ArrowCursor)
            self.right_stacked_widget.setCurrentWidget(self.page_info_card)
        else:
            self.graphics_view.setDragMode(QGraphicsView.ScrollHandDrag)
            self._reset_browse_hover_cursor()
            self.right_stacked_widget.setCurrentWidget(self.page_info_card)
        self._sync_text_property_panel_state()
        self._update_status_bar()

    def _on_escape_shortcut(self) -> None:
        self._handle_escape()

    def _set_document_undo_redo_enabled(self, enabled: bool) -> None:
        self._set_undo_redo_action_state(bool(enabled), bool(enabled))

    def _set_undo_redo_action_state(self, undo_enabled: bool, redo_enabled: bool) -> None:
        action_pairs = (
            (getattr(self, "_action_undo", None), undo_enabled),
            (getattr(self, "_action_undo_right", None), undo_enabled),
            (getattr(self, "_action_redo", None), redo_enabled),
            (getattr(self, "_action_redo_right", None), redo_enabled),
        )
        for action, enabled in action_pairs:
            if action is not None and hasattr(action, "setEnabled"):
                action.setEnabled(bool(enabled))

    def _refresh_undo_redo_action_state(self) -> None:
        undo_enabled = bool(getattr(self, "_global_undo_enabled", False))
        redo_enabled = bool(getattr(self, "_global_redo_enabled", False))
        editor_proxy = getattr(self, "text_editor", None)
        editor_widget = editor_proxy.widget() if (editor_proxy and editor_proxy.widget()) else None
        if editor_widget is not None and hasattr(editor_widget, "document"):
            document = editor_widget.document()
            if document is not None:
                undo_enabled = bool(document.isUndoAvailable())
                redo_enabled = bool(document.isRedoAvailable())
        self._set_undo_redo_action_state(undo_enabled, redo_enabled)

    def update_undo_redo_enabled(self, undo_enabled: bool, redo_enabled: bool) -> None:
        self._global_undo_enabled = bool(undo_enabled)
        self._global_redo_enabled = bool(redo_enabled)
        self._refresh_undo_redo_action_state()

    def _is_widget_owned_by_main(self, widget: QWidget) -> bool:
        current = widget
        while current is not None:
            if current is self:
                return True
            current = current.parentWidget()
        return False

    def _widget_has_ancestor(self, widget: QWidget, ancestor: QWidget) -> bool:
        # Walk parent chain because combo popups are child widgets under text panel controls.
        if widget is None or ancestor is None:
            return False
        current = widget
        while current is not None:
            if current is ancestor:
                return True
            current = current.parentWidget()
        return False

    def _is_widget_from_text_combo_popup(self, widget: QWidget) -> bool:
        # QComboBox popup is often a top-level window; match by popup view/window lineage.
        if widget is None:
            return False
        for attr in ("text_font", "text_size", "text_target_mode_combo"):
            combo = getattr(self, attr, None)
            if combo is None:
                continue
            try:
                popup_view = combo.view()
            except Exception:
                popup_view = None
            if popup_view is None:
                continue
            if self._widget_has_ancestor(widget, combo):
                return True
            if self._widget_has_ancestor(widget, popup_view):
                return True
            try:
                if widget.window() is popup_view.window():
                    return True
            except Exception:
                pass
        return False

    def _is_scene_focus_within_editor(self) -> bool:
        # QWidget focus can transiently land on viewport while proxy editor keeps scene focus.
        if not self.text_editor:
            return False
        focus_item = self.scene.focusItem() if self.scene is not None else None
        while focus_item is not None:
            if focus_item is self.text_editor:
                return True
            focus_item = focus_item.parentItem()
        return False

    def _is_focus_within_edit_context(self, widget: QWidget) -> bool:
        # Keep editing alive when focus stays inside editor or right-side text controls.
        if widget is None:
            return False
        if self._is_widget_from_text_combo_popup(widget):
            return True
        editor_widget = self.text_editor.widget() if (self.text_editor and self.text_editor.widget()) else None
        if editor_widget and self._widget_has_ancestor(widget, editor_widget):
            return True
        if self._widget_has_ancestor(widget, getattr(self, "text_action_bar", None)):
            return True
        return self._widget_has_ancestor(widget, self.text_card)

    def _set_edit_focus_guard(self, enabled: bool) -> None:
        # Track app-level focus changes while inline editor is open.
        app = QApplication.instance()
        if app is None:
            self._edit_focus_guard_connected = False
            return
        if enabled and not self._edit_focus_guard_connected:
            app.focusChanged.connect(self._on_app_focus_changed)
            self._edit_focus_guard_connected = True
            return
        if not enabled and self._edit_focus_guard_connected:
            try:
                app.focusChanged.disconnect(self._on_app_focus_changed)
            except (TypeError, RuntimeError):
                pass
            self._edit_focus_guard_connected = False

    def _schedule_finalize_on_focus_change(self) -> None:
        # Defer decision until Qt finishes focus handoff (popup/editor/control transitions).
        if self._edit_focus_check_pending:
            return
        self._edit_focus_check_pending = True
        call_later(self, 40, self._finalize_if_focus_outside_edit_context)

    def _finalize_if_focus_outside_edit_context(self) -> None:
        # Finalize only when focus truly leaves edit context.
        self._edit_focus_check_pending = False
        if self._finalizing_text_edit:
            return
        if not self.text_editor or not self.text_editor.widget():
            return
        app = QApplication.instance()
        focus_widget = app.focusWidget() if app is not None else None
        if self._is_focus_within_edit_context(focus_widget):
            return
        if app is not None:
            active_popup = app.activePopupWidget()
            if self._is_focus_within_edit_context(active_popup):
                return
        if self._is_scene_focus_within_editor():
            return
        self._finalize_text_edit(TextEditFinalizeReason.FOCUS_OUTSIDE)

    def _on_app_focus_changed(self, _old: QWidget, new: QWidget) -> None:
        # App-level safety net for focus moves that bypass QTextEdit focusOut details.
        if not self.text_editor or not self.text_editor.widget():
            return
        if self._is_focus_within_edit_context(new):
            return
        self._schedule_finalize_on_focus_change()

    def _on_editor_focus_out(self, event, base_handler) -> None:
        # Preserve original QTextEdit behavior, then run guarded finalize logic.
        base_handler(event)
        self._schedule_finalize_on_focus_change()

    def _focus_page_canvas(self) -> None:
        self.graphics_view.setFocus(Qt.ShortcutFocusReason)
        self.graphics_view.viewport().setFocus(Qt.ShortcutFocusReason)

    def _handle_escape(self) -> bool:
        vector_selection = getattr(self, "_vector_sel_mgr", None)
        if vector_selection is not None and vector_selection.cancel_drag():
            return True
        if self._fullscreen_active:
            self.sig_toggle_fullscreen.emit()
            return True
        if self.text_editor:
            widget_of = getattr(self.text_editor, "widget", None)
            editor = widget_of() if callable(widget_of) else None
            if editor is not None and getattr(editor, "is_composing", lambda: False)():
                # Part 5 / A1: Escape belongs to the input method (it cancels
                # the composition); it must not discard the whole edit.
                return True
            result = self._finalize_text_edit(TextEditFinalizeReason.ESCAPE)
            if (
                result is not None
                and result.outcome is TextEditOutcome.DISCARDED
                and result.delta.any_change
            ):
                # R4-3: changed text discarded by Escape is never silent.
                self._show_toast(ESCAPE_DISCARD_NOTICE, duration_ms=3000, tone="warning")
            self._focus_page_canvas()
            return True

        app = QApplication.instance()
        if app is not None:
            for candidate in (app.activeModalWidget(), app.activePopupWidget()):
                if candidate is not None and self._is_widget_owned_by_main(candidate):
                    if hasattr(candidate, "reject"):
                        candidate.reject()
                    else:
                        candidate.close()
                    self._focus_page_canvas()
                    return True

        if self.current_mode != 'browse':
            self.set_mode('browse')
            self._focus_page_canvas()
            return True

        if self.left_sidebar.currentIndex() == 1:
            self.left_sidebar.setCurrentIndex(0)
            self._update_status_bar()
            return True
        return False

    def update_undo_redo_tooltips(self, undo_tip: str, redo_tip: str) -> None:
        """更新復原/重做按鈕的 tooltip，顯示下一步操作描述。"""
        # The descriptions embed a preview of PDF text; never let it render as markup.
        undo_tip = plain_text(undo_tip)
        redo_tip = plain_text(redo_tip)
        for action in (getattr(self, '_action_undo', None), getattr(self, '_action_undo_right', None)):
            if action:
                action.setToolTip(undo_tip)
        for action in (getattr(self, '_action_redo', None), getattr(self, '_action_redo_right', None)):
            if action:
                action.setToolTip(redo_tip)

    def _update_page_counter(self):
        n = max(1, self.total_pages)
        cur = min(self.current_page + 1, n)
        if hasattr(self, "page_counter_label"):
            self.page_counter_label.setText(f"頁 {cur} / {n}")
        if hasattr(self, "page_number_input"):
            if self.page_number_input.text() != str(cur):
                self.page_number_input.blockSignals(True)
                self.page_number_input.setText(str(cur))
                self.page_number_input.blockSignals(False)
        if hasattr(self, "page_total_label"):
            self.page_total_label.setText(f"/ {n}")
        pct = int(round(self.scale * 100))
        text = f"{pct}%"
        if self.zoom_combo.currentText() != text:
            self.zoom_combo.blockSignals(True)
            self.zoom_combo.setCurrentText(text)
            self.zoom_combo.blockSignals(False)

    def _on_page_number_input_return_pressed(self) -> None:
        total = int(getattr(self, "total_pages", 0) or 0)
        try:
            page_num = int(self.page_number_input.text().strip())
        except (TypeError, ValueError):
            self._update_page_counter()
            return
        if total <= 0 or page_num < 1 or page_num > total:
            self._update_page_counter()
            return
        self.sig_page_changed.emit(page_num - 1)
        # A finished jump hands the keyboard back: a focused QLineEdit claims Ctrl+Z for its own text.
        self._focus_page_canvas()

    def _handle_canvas_navigation_key(self, event) -> bool:
        if self.current_mode != "browse" or self.text_editor or self._is_scene_focus_within_editor():
            return False
        if event.modifiers() & (
            Qt.KeyboardModifier.ControlModifier
            | Qt.KeyboardModifier.AltModifier
            | Qt.KeyboardModifier.MetaModifier
        ):
            return False
        total = max(0, int(getattr(self, "total_pages", 0)))
        if total <= 0:
            return False
        current = min(max(0, int(self.current_page)), total - 1)
        targets = {
            Qt.Key_PageUp: max(0, current - 1),
            Qt.Key_PageDown: min(total - 1, current + 1),
            Qt.Key_Home: 0,
            Qt.Key_End: total - 1,
        }
        if event.key() not in targets:
            return False
        target = targets[event.key()]
        # current_page is a viewport-center heuristic (see _on_scroll_changed) and
        # can drift from the true scroll position, so Home/End always re-emit
        # rather than trusting a cached match; PageUp/PageDown derive their target
        # from current directly and stay skip-on-match at their boundary.
        if event.key() in (Qt.Key_Home, Qt.Key_End) or target != current:
            self.sig_page_changed.emit(target)
        event.accept()
        return True

    def keyPressEvent(self, event):
        if (
            event.key() in (Qt.Key_Home, Qt.Key_End)
            and self.toolbar_tabs.tabBar().hasFocus()
            and self._handle_canvas_navigation_key(event)
        ):
            return
        direction = self._tab_shortcut_direction(event.key(), event.modifiers())
        if direction and self._cycle_document_tab(direction):
            event.accept()
            return
        if event.key() == Qt.Key_Escape:
            if self._handle_escape():
                event.accept()
                return
        if self.current_mode == 'browse' and event.matches(QKeySequence.Copy):
            if self._copy_selected_text_to_clipboard():
                event.accept()
                return
        if self.current_mode == "vector" and event.key() == Qt.Key_O and event.modifiers() in (Qt.NoModifier, Qt.ShiftModifier):
            if self._ensure_vector_selection_manager().select_overlaps(event.modifiers() == Qt.ShiftModifier):
                event.accept()
                return
        if self.current_mode == "vector" and event.key() in (Qt.Key_Delete, Qt.Key_Backspace):
            if self._ensure_vector_selection_manager().delete_pressed():  # consumed even when refused: never the object delete
                event.accept()
                return
        if self.current_mode in ('browse', 'objects', 'edit_text', 'text_edit') and event.key() in (Qt.Key_Delete, Qt.Key_Backspace):
            if self._delete_selected_object():
                event.accept()
                return
        if event.modifiers() & Qt.ControlModifier and event.key() == Qt.Key_F:
            self._show_search_tab()
            event.accept()
            return
        super().keyPressEvent(event)

    def eventFilter(self, obj, event):
        text_size = getattr(self, "text_size", None)
        text_size_input = text_size.lineEdit() if text_size is not None else None
        if obj is text_size_input:
            if event.type() == QEvent.KeyPress and event.key() in (
                Qt.Key_Return,
                Qt.Key_Enter,
            ):
                self._commit_text_size_input()
                event.accept()
                return True
            if event.type() == QEvent.FocusOut:
                self._commit_text_size_input()
        drop_targets = getattr(self, "_drop_target_widgets", ())
        if obj in drop_targets and obj is not self and event.type() in (
            QEvent.DragEnter,
            QEvent.DragMove,
            QEvent.DragLeave,
            QEvent.Drop,
        ):
            return self._handle_drag_drop_event(event)
        graphics_view = getattr(self, "graphics_view", None)
        if (
            graphics_view is not None
            and obj is graphics_view
            and event.type() == QEvent.KeyPress
            and event.key() in (Qt.Key_Home, Qt.Key_End)
            and self._handle_canvas_navigation_key(event)
        ):
            return True
        if graphics_view is not None and obj is graphics_view.viewport():
            if event.type() == QEvent.Resize:
                self._position_text_action_bar()
                # This filter runs before QGraphicsView re-centres the scene;
                # with scroll range 0 no valueChanged follows, so place the
                # bar again once the resize has been fully handled.
                call_later(self, 0, self._position_text_action_bar)
            if event.type() == QEvent.KeyPress:
                if self._handle_canvas_navigation_key(event):
                    return True
                if event.key() == Qt.Key_Escape and self._handle_escape():
                    event.accept()
                    return True
            if (
                event.type() == QEvent.MouseButtonDblClick
                and event.button() == Qt.LeftButton
                and self.current_mode == "browse"
                and self._select_numeric_token_at_scene_pos(
                    graphics_view.mapToScene(event.position().toPoint())
                )
            ):
                event.accept()
                return True
            if event.type() == QEvent.Leave:
                if self.current_mode == 'browse':
                    self._reset_browse_hover_cursor()
            elif event.type() == QEvent.MouseMove and self._fullscreen_active:
                pos = graphics_view.viewport().mapTo(self, event.position().toPoint())
                self._update_fullscreen_exit_hover(pos)
        if obj is self or obj is self.centralWidget():
            if event.type() == QEvent.KeyPress and event.key() == Qt.Key_Escape:
                if self._handle_escape():
                    event.accept()
                    return True
            if event.type() == QEvent.MouseMove and self._fullscreen_active:
                self._update_fullscreen_exit_hover(event.position().toPoint())
        if obj is getattr(self, "toolbar_tabs", None) and event.type() == QEvent.Resize:
            self._update_toolbar_style()
        thumb_list = getattr(self, "thumbnail_list", None)
        if thumb_list is not None and obj is thumb_list.viewport() and event.type() == QEvent.Resize:
            self._update_thumbnail_layout_metrics()
        return super().eventFilter(obj, event)

    def _update_thumbnail_layout_metrics(self) -> None:
        if self._thumbnail_layout_updating:
            return
        if not getattr(self, "thumbnail_list", None):
            return
        viewport = self.thumbnail_list.viewport()
        if viewport is None:
            return
        # The cell fills the VIEWPORT (the list width includes the frame and the
        # vertical scrollbar; sizing from it overflowed into a horizontal
        # scrollbar) and the icon follows the sidebar width with the page's own
        # aspect ratio -- no height cap and no width cap, so a portrait page is
        # never a narrow strip in a wide cell (to_Update line 10).
        # viewport().width() is stale on a hidden list (it updates on show).
        # The vertical bar is always on and always reserved: cell height
        # follows cell width, so a width that changed when the bar appeared
        # would toggle the bar back and forth at the boundary height.
        viewport_w = self.thumbnail_list.contentsRect().width()
        vbar = self.thumbnail_list.verticalScrollBar()
        if vbar is not None:
            viewport_w -= vbar.sizeHint().width()
        if viewport_w <= 1:
            return
        spacing = 1
        item_w = max(80, viewport_w - 2 * spacing)
        icon_w = max(64, item_w - _THUMBNAIL_CELL_PADDING_PX)
        aspect = self._thumbnail_icon_aspect_ratio()
        icon_h = max(48, int(icon_w * aspect))
        # Reserve only minimal label/padding area below the thumbnail.
        item_h = icon_h + 28
        self._thumbnail_layout_updating = True
        try:
            self.thumbnail_list.setViewportMargins(0, 0, 0, 0)
            self.thumbnail_list.setSpacing(spacing)
            self.thumbnail_list.setIconSize(QSize(icon_w, icon_h))
            grid_size = QSize(item_w, item_h)
            self.thumbnail_list.setGridSize(grid_size)
            for index in range(self.thumbnail_list.count()):
                item = self.thumbnail_list.item(index)
                if item is not None:
                    item.setSizeHint(grid_size)
                    item.setTextAlignment(Qt.AlignHCenter)
            # Hidden QListWidget instances may keep a stale scrollbar range
            # until a layout pass is forced. Refresh explicitly so tests and
            # offscreen open flows still get correct thumbnail scrolling
            # behavior.
            self.thumbnail_list.doItemsLayout()
            self.thumbnail_list.updateGeometries()
        finally:
            self._thumbnail_layout_updating = False

    def _thumbnail_icon_aspect_ratio(self) -> float:
        """Return representative thumbnail icon height/width ratio."""
        default_ratio = 0.75
        count = self.thumbnail_list.count() if getattr(self, "thumbnail_list", None) else 0
        for i in range(min(count, _THUMBNAIL_ASPECT_PROBE_ROWS)):
            item = self.thumbnail_list.item(i)
            if item is None:
                continue
            icon = item.icon()
            if icon.isNull():
                continue
            sizes = icon.availableSizes()
            if sizes:
                size = max(sizes, key=lambda s: s.width() * s.height())
                if size.width() > 0 and size.height() > 0:
                    ratio = size.height() / float(size.width())
                    # Clamp to a sane range so one unusual icon does not break layout.
                    return min(1.6, max(0.5, ratio))
            probe = icon.pixmap(QSize(512, 512))
            if not probe.isNull() and probe.width() > 0 and probe.height() > 0:
                ratio = probe.height() / float(probe.width())
                return min(1.6, max(0.5, ratio))
        return default_ratio

    def update_thumbnails(self, thumbnails: list[QPixmap]):
        """一次設定全部縮圖（相容舊流程）。"""
        self.thumbnail_list.clear()
        for i, pix in enumerate(thumbnails):
            self.thumbnail_list.addItem(QListWidgetItem(QIcon(pix), f"頁{i+1}"))
        self._update_thumbnail_layout_metrics()
        self.total_pages = len(thumbnails)
        self._update_page_counter()
        self._update_status_bar()

    def set_thumbnail_placeholders(self, total: int):
        """僅建立縮圖列表佔位（頁碼），供後續分批更新圖示。"""
        self.thumbnail_list.clear()
        for i in range(total):
            self.thumbnail_list.addItem(QListWidgetItem(f"頁{i+1}"))
        self._update_thumbnail_layout_metrics()
        self.total_pages = total
        self._update_page_counter()
        self._update_status_bar()

    def update_thumbnail_batch(self, start_index: int, pixmaps: list[QPixmap]):
        """從 start_index 起更新一批縮圖的圖示。"""
        probe_row_changed = False
        for i, pix in enumerate(pixmaps):
            row = start_index + i
            if row >= self.thumbnail_list.count():
                break
            item = self.thumbnail_list.item(row)
            if item and not pix.isNull():
                item.setIcon(QIcon(pix))
                probe_row_changed = probe_row_changed or row < _THUMBNAIL_ASPECT_PROBE_ROWS
        # Only the probe rows feed the layout (icon aspect ratio); re-laying every
        # row after each one-page batch made a thumbnail pass O(n^2) (PITFALLS
        # "Thumbnail list re-laid every row for each one-page batch").
        if probe_row_changed:
            self._update_thumbnail_layout_metrics()

    def renumber_thumbnail_labels(self, start_index: int, end_index: int) -> None:
        """Restore visible page-number labels after an internal row move."""
        if not getattr(self, "thumbnail_list", None):
            return
        first = max(0, int(start_index))
        last = min(self.thumbnail_list.count() - 1, int(end_index))
        for row in range(first, last + 1):
            item = self.thumbnail_list.item(row)
            if item is not None:
                item.setText(f"頁{row + 1}")

    def reset_document_view(self) -> None:
        """Reset canvas/sidebar/search state when no document sessions remain."""
        if self.text_editor:
            # UI step 9: scene.clear() below cannot keep an editor.
            self._finalize_text_edit(TextEditFinalizeReason.SCENE_REBUILD)
        self._clear_hover_highlight()
        self._reset_browse_hover_cursor()
        self._clear_text_selection()
        # F15-1: an object selection names its object by page number (and a
        # native image by its positional occurrence), so it cannot survive the
        # rebuild: after a page delete / insert / reorder / rotate, a tab switch
        # or a structural undo the same id points at another object.  Every
        # scene rebuild drops it, like the text selection above.
        self._clear_object_selection()
        self._cancel_active_drawing_interactions()
        self._disconnect_scroll_handler()
        self._detach_text_editor_before_scene_clear()
        self.scene.clear()
        self.page_items.clear()
        self.page_x_positions.clear()
        self.page_y_positions.clear()
        self.page_heights.clear()
        self._page_base_sizes.clear()
        thumbnail_list = getattr(self, "thumbnail_list", None)
        if thumbnail_list is not None:
            thumbnail_list.clear()
        self.total_pages = 0
        self.current_page = 0
        self._render_scale = self.scale if self.scale > 0 else 1.0
        self.clear_search_ui_state()
        self._update_page_counter()
        self._update_status_bar()

    def show_lost_session(self, message: str, status: str) -> None:
        """Show a dead tab (S14-SAVEREC-DEAD-TAB): an empty document view with ``message`` in it.

        The session's document is gone (a failed save closed it), so there is
        nothing to render.  ``reset_document_view`` leaves ``total_pages == 0``,
        which is what every editing command already checks first, so all
        editing is off; ``status`` replaces the status-bar text until
        ``clear_lost_session`` is called.
        """
        self.reset_document_view()
        label = QLabel(plain_text(message))
        label.setObjectName("lostSessionNotice")
        label.setWordWrap(True)
        label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        label.setFixedWidth(520)
        label.setMargin(16)
        # addItem (not addWidget) hands the item to the scene: dropping our Python
        # reference to an addWidget() proxy before ``scene.clear()`` aborts inside Qt.
        proxy = QGraphicsProxyWidget()
        proxy.setWidget(label)
        self.scene.addItem(proxy)
        self._lost_session_proxy = proxy
        self._lost_session_status = status or None
        self._update_status_bar()

    def clear_lost_session(self) -> None:
        """Take the dead-tab notice away (a live document or no document is shown next)."""
        proxy = getattr(self, "_lost_session_proxy", None)
        self._lost_session_proxy = None
        # ``scene.clear()`` deletes the proxy's C++ object; touching it then is an
        # access violation, not a Python error, so check validity first.  The
        # scene owns the item (removeItem + Python teardown aborts inside Qt):
        # hide it, the next scene rebuild deletes it.
        if proxy is not None and shiboken6.isValid(proxy):
            proxy.setVisible(False)
        if getattr(self, "_lost_session_status", None) is not None:
            self._lost_session_status = None
            self._update_status_bar()

    def _connect_scroll_handler(self):
        if self._scroll_handler_connected:
            return
        sb = self.graphics_view.verticalScrollBar()
        if sb:
            sb.valueChanged.connect(self._on_scroll_changed)
            self._scroll_handler_connected = True

    def _disconnect_scroll_handler(self):
        if not self._scroll_handler_connected:
            return
        sb = self.graphics_view.verticalScrollBar()
        if sb:
            try:
                sb.valueChanged.disconnect(self._on_scroll_changed)
            except Exception:
                pass
        self._scroll_handler_connected = False

    def _on_scroll_changed(self, value: int):
        if self._scroll_block or not self.page_y_positions:
            return
        vp = self.graphics_view.viewport()
        c = vp.rect().center()
        # viewport 是 view 的子元件，用 mapTo 將視埠座標轉為 view 座標（mapFrom 要求 parent，會報錯）
        p_view = vp.mapTo(self.graphics_view, c)
        center_scene = self.graphics_view.mapToScene(p_view).y()
        idx = self._scene_y_to_page_index(center_scene)
        if idx != self.current_page and 0 <= idx < len(self.page_items):
            self.current_page = idx
            self._on_current_page_switched()
            self._sync_thumbnail_selection()
        self._update_page_counter()
        self._update_status_bar()
        self.sig_viewport_changed.emit()

    def _scene_y_to_page_index(self, scene_y: float) -> int:
        """將場景 Y 座標轉為頁碼索引。"""
        if not self.page_y_positions or not self.page_heights:
            return 0
        for i in range(len(self.page_y_positions)):
            end = self.page_y_positions[i] + self.page_heights[i]
            if scene_y < end:
                return i
        return len(self.page_y_positions) - 1

    def _build_text_editor_stylesheet(self, text_rgb: tuple[int, int, int], mask_color: QColor) -> str:
        r, g, b = text_rgb
        return (
            f"QTextEdit {{ background: transparent; "
            f"border: 0px solid transparent; color: rgb({r},{g},{b}); "
            f"padding: 0px; margin: 0px; "
            f"selection-background-color: rgba(30,120,255,0.0); }}"
            f"QTextEdit QScrollBar {{ background: transparent; }}"
        )

    def _iter_outline_targets(self, page_idx: int) -> list[tuple[tuple[int, int], fitz.Rect]]:
        if not hasattr(self, "controller") or not getattr(self.controller.model, "doc", None):
            return []
        model = self.controller.model
        mode = (getattr(model, "text_target_mode", "run") or "run").lower()

        targets: list[tuple[tuple[int, int], fitz.Rect]] = []
        found = self.controller.lookup_text_targets(page_idx, mode)
        if found is TEXT_LOOKUP_PENDING:
            return []  # status only: no outlines while the page's text is analysed
        for target_idx, item in enumerate(found):
            rect = fitz.Rect(getattr(item, "bbox", fitz.Rect()))
            if not rect.is_empty:
                targets.append(((page_idx, target_idx), rect))

        if targets:
            return targets

        for target_idx, block in enumerate(self.controller.get_text_blocks(page_idx)):
            rect = fitz.Rect(getattr(block, "rect", fitz.Rect()))
            if not rect.is_empty:
                targets.append(((page_idx, target_idx), rect))
        return targets

    def _ensure_text_edit_manager(self) -> TextEditManager:
        manager = getattr(self, "text_edit_manager", None)
        if manager is None:
            manager = TextEditManager(self)
            self.text_edit_manager = manager
        return manager

    def _current_text_editor_scene_rect(self) -> QRectF | None:
        return self._ensure_text_edit_manager().current_text_editor_scene_rect()

    def _sample_page_mask_color(self, page_idx: int, scene_rect: QRectF) -> QColor:
        if (
            page_idx < 0
            or page_idx >= len(getattr(self, "page_items", []))
            or scene_rect.isEmpty()
        ):
            return QColor(_DEFAULT_EDITOR_MASK_COLOR)
        page_item = self.page_items[page_idx]
        if page_item is None or not hasattr(page_item, "pixmap"):
            return QColor(_DEFAULT_EDITOR_MASK_COLOR)
        pixmap = page_item.pixmap()
        if pixmap is None or pixmap.isNull():
            return QColor(_DEFAULT_EDITOR_MASK_COLOR)
        image = pixmap.toImage()
        item_rect = page_item.sceneBoundingRect()
        if item_rect.isEmpty():
            return QColor(_DEFAULT_EDITOR_MASK_COLOR)

        local_rect = scene_rect.intersected(item_rect)
        if local_rect.isEmpty():
            return QColor(_DEFAULT_EDITOR_MASK_COLOR)

        scale_x = image.width() / max(1.0, item_rect.width())
        scale_y = image.height() / max(1.0, item_rect.height())
        inset_x = min(local_rect.width() * TextEditUIConstants.MASK_SAMPLE_INSET_RATIO, TextEditUIConstants.MASK_SAMPLE_INSET_MAX_PX)
        inset_y = min(local_rect.height() * TextEditUIConstants.MASK_SAMPLE_INSET_RATIO, TextEditUIConstants.MASK_SAMPLE_INSET_MAX_PX)
        sample_rect = local_rect.adjusted(inset_x, inset_y, -inset_x, -inset_y)
        if sample_rect.isEmpty():
            sample_rect = local_rect

        image_rect = QRect(
            max(0, int((sample_rect.left() - item_rect.left()) * scale_x)),
            max(0, int((sample_rect.top() - item_rect.top()) * scale_y)),
            max(1, int(sample_rect.width() * scale_x)),
            max(1, int(sample_rect.height() * scale_y)),
        )
        return _average_image_rect_color(image, image_rect)

    def _refresh_text_editor_mask_color(self) -> None:
        self._ensure_text_edit_manager().refresh_text_editor_mask_color()

    def _maybe_refresh_editor_mask_for_page(self, page_idx: int) -> None:
        # The origin page too: after a cross-page move its re-render must resample the
        # origin patch (round 7 / F1).
        if self.text_editor and page_idx in (
            getattr(self, "_editing_page_idx", -1),
            getattr(self, "_editing_origin_page_idx", -1),
        ):
            self._refresh_text_editor_mask_color()

    def _should_start_editor_drag(self, dx: float, dy: float) -> bool:
        """``dx``/``dy`` are VIEWPORT pixels (see :meth:`_viewport_delta`).  The
        threshold is the platform drag distance when that is larger than our 3 px,
        so jitter on a first click never counts as a drag (round 6, P2)."""
        threshold = max(
            float(TextEditGeometryConstants.DRAG_START_DISTANCE_PX),
            float(QApplication.startDragDistance()),
        )
        return (dx * dx + dy * dy) > (threshold * threshold)

    def _viewport_delta(self, start_scene: QPointF, scene_pos: QPointF) -> tuple[float, float]:
        """Pointer travel in viewport pixels between two scene points (the drag
        threshold is a screen distance, so it must not scale with the view)."""
        try:
            start = self.graphics_view.mapFromScene(start_scene)
            now = self.graphics_view.mapFromScene(scene_pos)
        except AttributeError:
            # Duck-typed view of the unit tests: scene and viewport coincide.
            return scene_pos.x() - start_scene.x(), scene_pos.y() - start_scene.y()
        return float(now.x() - start.x()), float(now.y() - start.y())

    def _editor_cursor_at_scene(self, scene_pos: QPointF) -> int:
        """Text position under ``scene_pos`` in the open editor, clamped to
        ``[0, len]``.  Hit-tests the document layout with the hidden viewport's scroll
        offset added, so it stays right once the text overflows the fixed box."""
        proxy = self.text_editor
        editor = proxy.widget()
        local = proxy.mapFromScene(scene_pos)
        point = editor.viewport().mapFrom(editor, local.toPoint())
        # Like a native drag-select the point is NOT clamped into the box: a pointer
        # dragged past the box edge reaches the line start/end (the fuzzy hit-test
        # snaps to the nearest position); only the result is clamped.
        offset = QPointF(
            point.x() + editor.horizontalScrollBar().value(),
            point.y() + editor.verticalScrollBar().value(),
        )
        document = editor.document()
        last = max(0, document.characterCount() - 1)
        position = document.documentLayout().hitTest(offset, Qt.FuzzyHit)
        if position < 0:
            position = 0 if point.x() <= 0 else last
        return max(0, min(int(position), last))

    def _begin_editor_selection(self, event, scene_pos: QPointF) -> None:
        """LeftButton press inside the open editor (edit_text and add_text): place the
        caret (Shift extends the selection) and start a selection drag."""
        self._drag_pending = False
        self._drag_active = False
        self._pending_text_info = None
        self._drag_start_scene_pos = None
        self._drag_editor_start_pos = None
        editor = self.text_editor.widget()
        # Native text-field behaviour: a press that moves the caret first commits the live
        # IME composition (``setTextCursor`` under a live preedit would leave the IME
        # composing at a stale position).
        commit_ime_composition(editor)
        position = self._editor_cursor_at_scene(scene_pos)
        cursor = editor.textCursor()
        extend = bool(event.modifiers() & Qt.ShiftModifier)
        cursor.setPosition(position, QTextCursor.KeepAnchor if extend else QTextCursor.MoveAnchor)
        editor.setTextCursor(cursor)
        editor.setFocus(Qt.MouseFocusReason)
        reveal_caret = getattr(editor, "reveal_caret", None)
        if callable(reveal_caret):
            reveal_caret()
        self._text_edit_drag_state = TextEditDragState.SELECTING
        event.accept()

    def _extend_editor_selection(self, scene_pos: QPointF) -> None:
        editor = self.text_editor.widget()
        cursor = editor.textCursor()
        cursor.setPosition(self._editor_cursor_at_scene(scene_pos), QTextCursor.KeepAnchor)
        editor.setTextCursor(cursor)

    def _sync_editor_hover_cursor(self, scene_pos: QPointF) -> None:
        """I-beam over the open box; outside it the cursor of the view's drag mode."""
        try:
            proxy = self.text_editor
            inside = proxy.mapRectToScene(proxy.boundingRect()).contains(scene_pos)
        except (AttributeError, RuntimeError):
            return
        if inside:
            shape = Qt.IBeamCursor
        else:
            shape = self._editor_outside_cursor_shape()
        self._editor_hover_cursor_active = True
        self.graphics_view.viewport().setCursor(shape)

    def _editor_outside_cursor_shape(self):
        if getattr(self, "current_mode", None) == 'add_text':
            return Qt.IBeamCursor  # add_text's own mode cursor (see set_mode)
        drag_mode = getattr(self.graphics_view, "dragMode", None)
        if callable(drag_mode) and drag_mode() == QGraphicsView.ScrollHandDrag:
            return Qt.OpenHandCursor
        return Qt.ArrowCursor

    def _reset_editor_hover_cursor(self) -> None:
        """Undo the I-beam set by :meth:`_sync_editor_hover_cursor` (editor closed or
        the mode changed)."""
        if not getattr(self, "_editor_hover_cursor_active", False):
            return
        self._editor_hover_cursor_active = False
        try:
            self.graphics_view.viewport().setCursor(self._editor_outside_cursor_shape())
        except (AttributeError, RuntimeError):
            logger.debug("editor hover cursor reset skipped")

    # ── the move grip (action bar): the only way to move the open box ──

    def _grip_scene_pos(self, global_pos: QPoint) -> QPointF:
        viewport = self.graphics_view.viewport()
        return self.graphics_view.mapToScene(viewport.mapFromGlobal(global_pos))

    def _begin_editor_drag(self, scene_pos: QPointF) -> None:
        self._drag_pending = False
        self._drag_active = True
        self._text_edit_drag_state = TextEditDragState.ACTIVE
        self._drag_start_scene_pos = scene_pos
        self._drag_editor_start_pos = self.text_editor.pos()
        self.graphics_view.viewport().setCursor(Qt.ClosedHandCursor)

    def _update_editor_drag(self, scene_pos: QPointF) -> None:
        dx = scene_pos.x() - self._drag_start_scene_pos.x()
        dy = scene_pos.y() - self._drag_start_scene_pos.y()
        raw_x = self._drag_editor_start_pos.x() + dx
        raw_y = self._drag_editor_start_pos.y() + dy
        page_idx = self._resolve_editor_page_idx_for_drag(raw_y)
        self._editing_page_idx = page_idx
        new_x, new_y = self._clamp_editor_pos_to_page(raw_x, raw_y, page_idx)
        self.text_editor.setPos(new_x, new_y)
        self._position_text_action_bar()
        self._invalidate_editor_plan_preview(regenerate=False)
        self._refresh_text_editor_mask_color()

    def _finish_editor_drag(self) -> None:
        """拖曳結束 → 更新 editing_rect 為新的 PDF 座標（已被 clamp 在頁內）"""
        self._drag_active = False
        self._text_edit_drag_state = TextEditDragState.IDLE
        self._pending_text_info = None
        if self.current_mode == 'add_text':
            self.graphics_view.viewport().setCursor(Qt.IBeamCursor)
        else:
            self.graphics_view.viewport().setCursor(Qt.ArrowCursor)
        if self.text_editor:
            proxy_pos = self.text_editor.pos()
            page_idx = getattr(self, '_editing_page_idx', self.current_page)
            x0 = self._page_scene_x(page_idx)
            y0 = self._page_scene_y(page_idx)
            orig = self._editing_original_rect
            rs = self._render_scale if self._render_scale > 0 else 1.0
            orig_w = orig.width if orig else 100 / rs
            orig_h = orig.height if orig else 30 / rs
            # Exact inverse of the open path: on a /Rotate page the proxy pos sits at a
            # rotation-dependent corner of the box, not at its top-left (round 7 / ROT).
            rotation = int(getattr(self, "_editing_rotation", 0)) % 360
            corner_dx = corner_dy = 0.0
            if rotation:
                widget = self.text_editor.widget()
                corner_dx, corner_dy = _proxy_corner_offset(
                    rotation,
                    rect_w_px=orig_w * rs,
                    rect_h_px=orig_h * rs,
                    widget_w=float(widget.width()),
                    widget_h=float(widget.height()),
                )
            new_x0 = (proxy_pos.x() - x0 - corner_dx) / rs
            new_y0 = (proxy_pos.y() - y0 - corner_dy) / rs
            self.editing_rect = fitz.Rect(new_x0, new_y0, new_x0 + orig_w, new_y0 + orig_h)
            # B1: a box dropped back on its open spot is not a move.  The inverse above runs from
            # the rounded proxy pixel and lands ~0.05 pt off the original, which the 0.01 pt
            # ``_emit`` threshold would send as ``new_rect`` and the model refuses as
            # geometry_override_present.  Same test (and tolerance) the origin patch uses.
            # R7-INT-1: grip drags move in whole scene pixels (1 px = 1/rs pt), so at >= 200 %
            # one pixel is <= 0.5 pt: inside the point tolerance finalize / ``apply_permitted``
            # use (NOT a move) yet outside the 0.5 px snap.  ``_editing_position_changed`` is the
            # chokepoint: whatever it calls "not moved" is restored to the open rect AND the open
            # proxy position, so the box, the preview and the commit all agree.
            origin_rect = getattr(self, "_editing_origin_scene_rect", None)
            box_rect = self.text_editor.sceneBoundingRect() if origin_rect is not None else None
            if (
                orig is not None
                and origin_rect is not None
                and box_rect is not None
                and page_idx == getattr(self, "_editing_origin_page_idx", -1)
                and (
                    (
                        abs(box_rect.x() - origin_rect.x()) <= _ORIGIN_MASK_MIN_DISPLACEMENT_PX
                        and abs(box_rect.y() - origin_rect.y()) <= _ORIGIN_MASK_MIN_DISPLACEMENT_PX
                    )
                    or not _editing_position_changed(self)
                )
            ):
                self.editing_rect = fitz.Rect(orig)
                if box_rect.topLeft() != origin_rect.topLeft():
                    # Whole-scene translation, exact at every rotation (pos is a scene point).
                    self.text_editor.setPos(
                        proxy_pos.x() + origin_rect.x() - box_rect.x(),
                        proxy_pos.y() + origin_rect.y() - box_rect.y(),
                    )
                    self._position_text_action_bar()
                    self._refresh_text_editor_mask_color()
            logger.debug(f"文字框拖曳完成，新 rect={self.editing_rect}")
            self._invalidate_editor_plan_preview(regenerate=True)
            self._sync_text_apply_enabled()

    def _on_move_grip_started(self, global_pos: QPoint) -> None:
        if self._live_text_editor_proxy() is None:
            return
        # The grip set its latch for THIS press before emitting: finish a stale drag without
        # clearing it (a lost release left the previous one live, SEQ-2).
        self._end_editor_grip_drag()
        self._grip_drag_moved = False
        self._begin_editor_drag(self._grip_scene_pos(global_pos))

    def _on_move_grip_moved(self, global_pos: QPoint) -> None:
        if not self._drag_active or self._live_text_editor_proxy() is None:
            return
        scene_pos = self._grip_scene_pos(global_pos)
        if not self._grip_drag_moved:
            if scene_pos == self._drag_start_scene_pos:
                return  # still on the press point: nothing moved, nothing to invalidate
            self._grip_drag_moved = True
        self._update_editor_drag(scene_pos)

    def _reset_move_grip_latch(self) -> None:
        """The view ended the drag: the grip's own latch must follow (SEQ-1)."""
        bar = getattr(self, "text_action_bar", None)
        grip = getattr(bar, "move_grip", None)
        if grip is not None:
            try:
                grip.reset_drag()
            except RuntimeError:  # C++ object already deleted at teardown
                logger.debug("grip latch reset skipped")

    def _on_move_grip_finished(self, global_pos: QPoint) -> None:
        self._reset_move_grip_latch()
        self._end_editor_grip_drag()

    def _settle_lost_grip_drag(self) -> None:
        """SEQ-2 chokepoint: a drag is still marked live although its release can no longer come
        (a modal -- Ctrl+O's file dialog, the close prompt -- swallowed it).  Complete it where the
        box stands, exactly like a release, before anything else reads or clears the drag state;
        otherwise ``editing_rect`` never follows the displaced box and Apply commits at the old spot."""
        if self._drag_active:
            self._on_move_grip_finished(QPoint())

    def _end_editor_grip_drag(self) -> None:
        if not self._drag_active:
            return
        if self._grip_drag_moved and self._live_text_editor_proxy() is not None:
            self._finish_editor_drag()
            return
        # A press and release on the grip without moving is not a move: keep the
        # geometry, the plan preview and the refusal state exactly as they were.
        self._drag_active = False
        self._text_edit_drag_state = TextEditDragState.IDLE
        self._drag_start_scene_pos = None
        self._drag_editor_start_pos = None
        self._reset_editor_hover_cursor()
        try:  # _begin_editor_drag always set ClosedHandCursor, even when nothing moved
            self.graphics_view.viewport().setCursor(self._editor_outside_cursor_shape())
        except (AttributeError, RuntimeError):
            logger.debug("grip cursor restore skipped")

    def _resolve_editor_page_idx_for_drag(self, editor_pos_y: float) -> int:
        """Page under the visual centre of the box whose proxy pos.y is ``editor_pos_y``."""
        if not self.continuous_pages or not self.page_y_positions:
            return getattr(self, "_editing_page_idx", self.current_page)
        editor_widget = self.text_editor.widget() if (self.text_editor and self.text_editor.widget()) else None
        if editor_widget is None:
            return self._scene_y_to_page_index(editor_pos_y)
        rotation = int(getattr(self, "_editing_rotation", 0)) % 360
        _left, top, _right, bottom = _proxy_visual_extent(
            rotation, editor_widget.width(), editor_widget.height()
        )
        return self._scene_y_to_page_index(editor_pos_y + (top + bottom) / 2.0)

    def _page_scene_x(self, page_idx: int) -> float:
        positions = getattr(self, "page_x_positions", [])
        if self.continuous_pages and 0 <= page_idx < len(positions):
            return positions[page_idx]
        return 0.0

    def _page_scene_y(self, page_idx: int) -> float:
        positions = getattr(self, "page_y_positions", [])
        if self.continuous_pages and 0 <= page_idx < len(positions):
            return positions[page_idx]
        return 0.0

    def _doc_rect_to_scene_rect(self, page_idx: int, doc_rect: fitz.Rect) -> QRectF:
        rs = self._render_scale if self._render_scale > 0 else 1.0
        return QRectF(
            self._page_scene_x(page_idx) + doc_rect.x0 * rs,
            self._page_scene_y(page_idx) + doc_rect.y0 * rs,
            max(1.0, doc_rect.width * rs),
            max(1.0, doc_rect.height * rs),
        )

    def _scene_pos_to_page_and_doc_point(self, scene_pos: QPointF) -> tuple[int, fitz.Point]:
        """將場景座標轉為 (頁索引, 文件座標)。連續模式會扣掉頁面偏移。
        
        注意：scene 座標 = PDF_points × _render_scale（pixmap 實際渲染 scale），
        與 self.scale（UI 期望縮放）可能不同（wheel debounce 尚未重渲時）。
        """
        rs = self._render_scale if self._render_scale > 0 else 1.0
        if self.continuous_pages and self.page_y_positions and self.page_heights:
            idx = self._scene_y_to_page_index(scene_pos.y())
            x0 = self._page_scene_x(idx)
            y0 = self._page_scene_y(idx)
            doc_y = (scene_pos.y() - y0) / rs
            return idx, fitz.Point((scene_pos.x() - x0) / rs, doc_y)
        return self.current_page, fitz.Point(scene_pos.x() / rs, scene_pos.y() / rs)

    def _sync_thumbnail_selection(self):
        """依 current_page 同步縮圖列表選取。"""
        if not self.thumbnail_list.count() or self.current_page < 0:
            return
        row = min(self.current_page, self.thumbnail_list.count() - 1)
        self.thumbnail_list.blockSignals(True)
        self.thumbnail_list.setCurrentRow(row)
        item = self.thumbnail_list.item(row)
        if item is not None:
            self.thumbnail_list.scrollToItem(item, QAbstractItemView.PositionAtCenter)
        self.thumbnail_list.blockSignals(False)

    def scroll_to_page(self, page_idx: int, *, emit_viewport_changed: bool = True):
        """捲動至指定頁面，使該頁置中顯示。"""
        if not self.page_y_positions or not self.page_heights:
            return
        n_pos = len(self.page_y_positions)
        if page_idx < 0:
            page_idx = 0
        elif page_idx >= n_pos and n_pos > 0:
            page_idx = n_pos - 1
        self._scroll_block = True
        try:
            y = self.page_y_positions[page_idx]
            h = self.page_heights[page_idx]
            cx = self.scene.sceneRect().width() / 2 if self.scene.sceneRect().width() > 0 else 0
            cy = y + h / 2
            self.graphics_view.centerOn(QPointF(cx, cy))
            if page_idx != self.current_page:
                self.bump_interaction_epoch()  # a page change by navigation ends a held press
                self.current_page = page_idx
                self._on_current_page_switched()
            self._sync_thumbnail_selection()
            self._update_page_counter()
            self._update_status_bar()
        finally:
            self._scroll_block = False
        if emit_viewport_changed:
            self.sig_viewport_changed.emit()

    def update_page_in_scene(self, page_idx: int, pix: QPixmap):
        """更新連續場景中某一頁的 pixmap。"""
        if page_idx < 0 or page_idx >= len(self.page_items) or pix.isNull():
            return
        self._drop_page_region(page_idx)
        self.page_items[page_idx].setPixmap(pix)
        self.page_items[page_idx].setTransform(QTransform())
        self._maybe_refresh_editor_mask_for_page(page_idx)

    def update_page_in_scene_scaled(self, page_idx: int, pix: QPixmap, rendered_scale: float, target_scale: float):
        """更新連續場景中某一頁的 pixmap，必要時以 item transform 放大低解析度預覽。"""
        if page_idx < 0 or page_idx >= len(self.page_items) or pix.isNull():
            return
        self._drop_page_region(page_idx)
        self.page_items[page_idx].setPixmap(pix)
        scale_factor = max(0.1, float(target_scale)) / max(0.1, float(rendered_scale))
        self.page_items[page_idx].setTransform(QTransform.fromScale(scale_factor, scale_factor))
        self._maybe_refresh_editor_mask_for_page(page_idx)

    def visible_page_box(self, page_idx: int) -> tuple[float, float, float, float] | None:
        """The part of a page of the continuous scene that is on screen: x0, y0, x1, y1 from the page's corner."""
        if not self.continuous_pages or not 0 <= page_idx < len(self.page_items):
            return None
        shown = self.graphics_view.mapToScene(self.graphics_view.viewport().rect()).boundingRect()
        x, y = self._page_scene_x(page_idx), self._page_scene_y(page_idx)
        return (shown.left() - x, shown.top() - y, shown.right() - x, shown.bottom() - y)

    def show_page_region(self, page_idx: int, pix: QPixmap, left: float, top: float,
                         page_size: tuple[float, float]) -> None:
        """Lay sharp pixels over one part of a page until the full page arrives.

        ``left``/``top`` count from the page's corner, ``page_size`` is the size the full page will have, in scene
        units.  The item sits directly above its page item and below everything else of the scene; it goes with the
        page's next pixmap or with the scene."""
        if not self.continuous_pages or not 0 <= page_idx < len(self.page_items) or pix.isNull():
            return
        self._drop_page_region(page_idx)
        page_item = self.page_items[page_idx]
        # The preview's size is rounded before it is scaled up: beside the sharp part it could reach past the page.
        preview = page_item.pixmap().deviceIndependentSize()
        page_item.setTransform(QTransform.fromScale(page_size[0] / preview.width(), page_size[1] / preview.height()))
        item = self.scene.addPixmap(pix)
        item.setTransformationMode(Qt.SmoothTransformation)
        item.setPos(page_item.pos() + QPointF(left, top))
        item.stackBefore(self.page_items[0])  # below every item of the scene, pages too ...
        page_item.stackBefore(item)  # ... but above its own page (pages do not overlap)
        # Entries of a rebuilt scene name deleted items: forget them here.
        self._page_regions = {page: old for page, old in getattr(self, "_page_regions", {}).items()
                              if shiboken6.isValid(old)} | {page_idx: item}

    def _drop_page_region(self, page_idx: int) -> None:
        item = getattr(self, "_page_regions", {}).pop(page_idx, None)
        if item is not None and shiboken6.isValid(item) and item.scene() is self.scene:
            self.scene.removeItem(item)

    def initialize_continuous_placeholders(
        self,
        page_sizes: list[tuple[float, float]],
        scale: float,
        initial_page_idx: int = 0,
        keep_pending_object_click: bool = False,
    ) -> None:
        """Create full-document scene geometry immediately using lightweight placeholders.

        ``keep_pending_object_click`` is set by a zoom rebuild only: the selection overlay is
        still dropped, but a click awaiting its page analysis survives (H4, D3)."""
        if self.text_editor:
            # UI step 9: scene.clear() below cannot keep an editor.
            self._finalize_text_edit(TextEditFinalizeReason.SCENE_REBUILD)
        self._clear_hover_highlight()
        self._reset_browse_hover_cursor()
        self._clear_text_selection()
        # F15-1: a scene rebuild drops the object selection (see reset_document_view).
        self._clear_object_selection(keep_pending_click=keep_pending_object_click)
        self._cancel_active_drawing_interactions()
        self._disconnect_scroll_handler()
        self._detach_text_editor_before_scene_clear()
        self.scene.clear()
        self.page_items.clear()
        self.page_x_positions.clear()
        self.page_y_positions.clear()
        self.page_heights.clear()
        self._page_base_sizes = list(page_sizes)
        if not page_sizes:
            return

        y = 0.0
        target_scale = max(0.1, float(scale))
        scaled_sizes = [
            (
                max(1.0, float(width_pt) * target_scale),
                max(1.0, float(height_pt) * target_scale),
            )
            for width_pt, height_pt in page_sizes
        ]
        max_w = max(width for width, _height in scaled_sizes)
        for width_scene, height_scene in scaled_sizes:
            x = (max_w - width_scene) / 2.0
            self.page_x_positions.append(x)
            self.page_y_positions.append(y)
            self.page_heights.append(height_scene)
            item = self.scene.addPixmap(self._placeholder_pixmap)
            item.setPos(x, y)
            item.setTransform(QTransform.fromScale(width_scene, height_scene))
            item.setTransformationMode(Qt.SmoothTransformation)
            self.page_items.append(item)
            y += height_scene + self.PAGE_GAP

        self.scene.setSceneRect(0, 0, max(1, max_w), max(1, y))
        self.graphics_view.setSceneRect(self.scene.sceneRect())
        self.current_page = min(max(0, initial_page_idx), len(page_sizes) - 1)
        self._render_scale = target_scale
        self.graphics_view.setTransform(QTransform())
        self._connect_scroll_handler()
        self.scroll_to_page(self.current_page, emit_viewport_changed=False)
        self._sync_thumbnail_selection()

    def visible_page_range(self, prefetch: int = 0) -> tuple[int, int]:
        if not self.page_y_positions:
            return (0, -1)
        viewport_rect = self.graphics_view.viewport().rect()
        top_scene = self.graphics_view.mapToScene(viewport_rect.topLeft()).y()
        bottom_scene = self.graphics_view.mapToScene(viewport_rect.bottomLeft()).y()
        start = self._scene_y_to_page_index(top_scene) - max(0, int(prefetch))
        end = self._scene_y_to_page_index(bottom_scene) + max(0, int(prefetch))
        start = max(0, start)
        end = min(len(self.page_y_positions) - 1, end)
        return (start, end)

    def prepare_single_page_render(self, page_idx: int) -> None:
        """Retain a same-page preview and editor; finalize only for navigation."""
        item = self._current_single_page_item(page_idx)
        if item is not None:
            previous_scale = self._single_page_render_scale
            item.setTransform(QTransform.fromScale(self.scale / previous_scale,
                                                   self.scale / previous_scale))
            self.graphics_view.setSceneRect(item.sceneBoundingRect())
            self._render_scale = self.scale
            self._update_page_counter()
            self._update_status_bar()
            return
        if self.current_page == page_idx and not self.page_items:
            # Already prepared, even if the first image has not arrived yet.
            # Reissuing/save/DPR changes must not finalize newly typed input.
            self._render_scale = self.scale
            self._update_page_counter()
            self._update_status_bar()
            return
        self.display_page(page_idx, QPixmap())
        self.current_page = page_idx
        self._render_scale = self.scale
        self._update_page_counter()
        self._update_status_bar()

    def _current_single_page_item(self, page_idx: int):
        item = getattr(self, '_single_page_item', None)
        if (self.current_page == page_idx and item is not None
                and shiboken6.isValid(item) and item.scene() is self.scene):
            return item
        return None

    def present_single_page_render(self, page_idx: int, pix: QPixmap, highlight_rect=None) -> None:
        """Replace pixels without destroying a same-page editor or selection."""
        item = self._current_single_page_item(page_idx)
        if item is None:
            # Preparation already owns navigation/finalization. A user may have
            # started an editor while IPC was pending; delivery must not clear it.
            if self.current_page != page_idx:
                return
            item = self.scene.addPixmap(pix)
            item.setTransformationMode(Qt.SmoothTransformation)
            self._single_page_item = item
        item.setPixmap(pix)
        item.setTransform(QTransform())
        self._single_page_render_scale = self.scale
        self._render_scale = self.scale
        self.graphics_view.setSceneRect(item.sceneBoundingRect())
        if highlight_rect:
            self.show_search_highlight(page_idx, highlight_rect)

    def display_page(self, page_num: int, pix: QPixmap, highlight_rect: fitz.Rect = None):
        keeps_scene = bool(not pix.isNull() and self.continuous_pages and self.page_items)
        if self.text_editor and not keeps_scene:
            # UI step 9: the single-page branch clears the scene, which
            # cannot keep an editor.  (Re-entered from a success emit, the
            # finalize guard returns early and the teardown that follows
            # survives the deleted proxy.)  Finalize policy completion
            # (defect 1): the continuous branch only scrolls/updates one
            # pixmap -- the editor survives it, so it is NOT finalized there
            # (a search jump no longer discards or commits the input).
            self._finalize_text_edit(TextEditFinalizeReason.SCENE_REBUILD)
        if not keeps_scene:
            self.bump_interaction_epoch()  # the displayed page is replaced: a held press is stale
        self._clear_text_selection()
        if keeps_scene:
            # 連續模式：update_page_in_scene 不清場景，hover item 仍有效，不需重置
            self.update_page_in_scene(page_num, pix)
            self.scroll_to_page(page_num)
            if highlight_rect:
                self.show_search_highlight(page_num, highlight_rect)
            return
        # 單頁模式重建場景：同樣需要先清除 hover item 引用，避免懸空指標
        self._clear_hover_highlight()
        self._reset_browse_hover_cursor()
        self._detach_text_editor_before_scene_clear()
        self._single_page_item = None
        self.scene.clear()
        self.page_items.clear()
        self.page_x_positions.clear()
        self.page_y_positions.clear()
        self.page_heights.clear()
        if pix.isNull():
            return
        single_item = self.scene.addPixmap(pix)
        self._single_page_item = single_item
        self._single_page_render_scale = self.scale
        self._render_scale = self.scale
        single_item.setTransformationMode(Qt.SmoothTransformation)
        self.current_page = page_num
        self.graphics_view.setSceneRect(self.scene.itemsBoundingRect())
        if highlight_rect:
            if isinstance(highlight_rect, fitz.Quad):
                bounding_rect = highlight_rect.rect
            else:
                bounding_rect = fitz.Rect(highlight_rect)
            # highlight_rect is in PDF points; the single-page pixmap was
            # rendered at self.scale.
            bounding_rect = bounding_rect * fitz.Matrix(self.scale, self.scale)
            temp_rect_item = self.scene.addRect(bounding_rect.x0, bounding_rect.y0, bounding_rect.width, bounding_rect.height, QPen(QColor("red"), 2))
            temp_rect_item.setZValue(_SEARCH_HIGHLIGHT_Z)
            center_x = (bounding_rect.x0 + bounding_rect.x1) / 2
            center_y = (bounding_rect.y0 + bounding_rect.y1) / 2
            self.graphics_view.centerOn(QPointF(center_x, center_y))
            self._expire_search_highlight(temp_rect_item)

    def _expire_search_highlight(self, item) -> None:
        # The scene may have been cleared while this owner-scoped timer waits.
        call_later(self, 1500, lambda: self.scene.removeItem(item)
                   if shiboken6.isValid(item) and item.scene() is self.scene else None)

    def show_search_highlight(self, page_idx: int, highlight_rect) -> None:
        """Highlight a hit without replacing pixels or finalizing the editor."""
        if not highlight_rect:
            return
        if self.continuous_pages and not 0 <= page_idx < len(self.page_items):
            return
        if not self.continuous_pages and self._current_single_page_item(page_idx) is None:
            return
        self._clear_text_selection()
        bounding_rect = highlight_rect.rect if isinstance(highlight_rect, fitz.Quad) else fitz.Rect(highlight_rect)
        if self.continuous_pages:
            scene_rect = self._doc_rect_to_scene_rect(page_idx, bounding_rect)
        else:
            scene_rect = QRectF(bounding_rect.x0 * self.scale, bounding_rect.y0 * self.scale,
                                bounding_rect.width * self.scale, bounding_rect.height * self.scale)
        item = self.scene.addRect(scene_rect, QPen(QColor("red"), 2))
        item.setZValue(_SEARCH_HIGHLIGHT_Z)
        self.graphics_view.centerOn(scene_rect.center())
        self._expire_search_highlight(item)

    def _on_thumbnail_clicked(self, item):
        row = self.thumbnail_list.row(item)
        self.sig_page_changed.emit(row)

    def _on_thumbnail_reordered(self, source_index: int, destination_index: int) -> None:
        """Forward an internal thumbnail drop without reaching into the model."""
        if source_index == destination_index:
            return
        self.sig_reorder_page.emit(source_index, destination_index)

    def _show_thumbnail_context_menu(self, pos) -> None:
        thumbnail_list = getattr(self, "thumbnail_list", None)
        if thumbnail_list is None:
            return
        item = thumbnail_list.itemAt(pos)
        if item is None:
            return
        row = thumbnail_list.row(item)
        if row < 0:
            return
        page_num = row + 1
        thumbnail_list.setCurrentRow(row)

        menu = QMenu()
        menu.addAction("刪除此頁", lambda checked=False, p=page_num: self._delete_specific_pages([p]))
        menu.addSeparator()
        menu.addAction("向右旋轉 90°", lambda checked=False, p=page_num: self._rotate_specific_pages([p], 90))
        menu.addAction("向左旋轉 90°", lambda checked=False, p=page_num: self._rotate_specific_pages([p], 270))
        menu.addAction("拉正此頁", lambda checked=False, p=page_num: self._straighten_specific_page(p))
        menu.addSeparator()
        menu.addAction("匯出此頁...", lambda checked=False, p=page_num: self._export_specific_pages([p]))
        menu.addSeparator()
        menu.addAction("在此頁之前插入空白頁", lambda checked=False, p=page_num: self._insert_blank_page_at(p))
        menu.addAction("在此頁之後插入空白頁", lambda checked=False, p=page_num: self._insert_blank_page_at(p + 1))
        menu.addAction(
            "在此頁之前插入其他 PDF 頁面...",
            lambda checked=False, p=page_num: self._insert_pages_from_file_at(p),
        )
        menu.addAction(
            "在此頁之後插入其他 PDF 頁面...",
            lambda checked=False, p=page_num: self._insert_pages_from_file_at(p + 1),
        )
        menu.exec_(thumbnail_list.viewport().mapToGlobal(pos))

    def _on_search_result_clicked(self, item):
        data = item.data(Qt.UserRole)
        row = self.search_results_list.row(item)
        if data:
            self.current_search_index = row
            page_num, rect = data
            self.sig_jump_to_result.emit(page_num, rect)

    def _on_annotation_selected(self, item):
        xref = item.data(Qt.UserRole)
        if xref:
            self.sig_jump_to_annotation.emit(xref)

    def _navigate_search_previous(self):
        if not self.current_search_results:
            return
        self.current_search_index = (self.current_search_index - 1 + len(self.current_search_results)) % len(self.current_search_results)
        self._jump_to_search_index(self.current_search_index)

    def _navigate_search_next(self):
        if not self.current_search_results:
            return
        self.current_search_index = (self.current_search_index + 1) % len(self.current_search_results)
        self._jump_to_search_index(self.current_search_index)

    def _jump_to_search_index(self, index: int):
        if 0 <= index < len(self.current_search_results):
            item = self.search_results_list.item(index)
            self.search_results_list.setCurrentItem(item)
            page_num, context, rect = self.current_search_results[index]
            self.sig_jump_to_result.emit(page_num, rect)

    def _wheel_event(self, event):
        if event.modifiers() & Qt.ControlModifier:
            if not self.release_text_editor_for_rescale():
                # Un-applied input: the zoom's scene rebuild cannot keep the
                # editor, so the zoom is refused (the input is kept).
                event.accept()
                return
            old_scale = self.scale
            factor = 1.1 if event.angleDelta().y() > 0 else 0.9
            self.scale = max(_MIN_VIEW_ZOOM, min(_MAX_VIEW_ZOOM, self.scale * factor))
            eff = self.scale / old_scale if old_scale else 1.0
            if eff != 1.0:
                self.graphics_view.setTransform(self.graphics_view.transform().scale(eff, eff))
            self._zoom_debounce_timer.start(300)
            event.accept()
        else:
            QGraphicsView.wheelEvent(self.graphics_view, event)

    def release_text_editor_for_rescale(self) -> bool:
        """Finalize policy completion (defect 1): a zoom rebuilds the whole
        scene, which cannot keep the inline editor.  A verified edit commits
        (as a click-away would); un-applied input keeps the editor, a
        warning says why, any half-applied wheel zoom is reverted and this
        returns False -- the caller must not rescale.  True: no editor left."""
        if self._release_text_editor_keeping_unapplied_input(TextEditFinalizeReason.VIEW_RESCALE):
            return True
        self._restore_rendered_zoom()
        return False

    def release_text_editor_for_fullscreen(self) -> bool:
        """Part 5 / A2 (Q4): F5 mirrors a zoom.  A verified edit commits
        (FULLSCREEN, a keep reason), then fullscreen may be entered; un-applied
        input keeps the editor, a warning says why and this returns False --
        the caller must enter nothing and clear nothing.  True: no editor
        left."""
        return self._release_text_editor_keeping_unapplied_input(TextEditFinalizeReason.FULLSCREEN)

    def _release_text_editor_keeping_unapplied_input(
        self, reason: TextEditFinalizeReason
    ) -> bool:
        """The one keep-policy behind every action that cannot keep the inline
        editor alive (zoom rescale, fullscreen): finalize with ``reason`` (a
        keep reason: a verified edit commits, un-applied input keeps the
        editor and warns).  True when no editor is left."""
        if not self.text_editor:
            return True
        if self._finalizing_text_edit:
            # A finalize's own success refresh: that finalize owns the editor.
            return True
        self._finalize_text_edit(reason)
        proxy = self.text_editor
        return proxy is None or proxy.widget() is None

    def _restore_rendered_zoom(self) -> None:
        """Undo a wheel zoom that only reached the view transform."""
        self._zoom_debounce_timer.stop()
        rendered = self._render_scale if self._render_scale > 0 else self.scale
        if abs(self.scale - rendered) > 1e-9:
            self.scale = rendered
            self.graphics_view.setTransform(QTransform())
        self._update_page_counter()
        self._position_text_action_bar()

    def has_unapplied_text_edit(self) -> bool:
        """Finalize policy completion (defects 2, 3): the live inline editor
        holds input that is not in the PDF; a close prompt counts it as an
        unsaved change."""
        if not self.text_editor:
            return False
        return self._ensure_text_edit_manager().has_unapplied_input()

    def refused_text_edit_reason(self) -> str | None:
        """CLOSE-PROMPT-1: the refusal code of input the live inline editor
        holds but the preview/commit refused (it can never be applied as
        typed), else ``None``; see ``TextEditManager.refused_input_reason``."""
        if not self.text_editor:
            return None
        return self._ensure_text_edit_manager().refused_input_reason()

    def finalize_text_edit_for_close(self, *, save: bool) -> bool:
        """Finalize the inline editor AFTER the user answered a close prompt.

        ``save``: commit a verified edit (CLOSE_DOCUMENT); un-applied input
        keeps the editor with a warning.  Otherwise the explicit, prompted
        discard (CLOSE_DISCARD).  True when no editor remains (the close may
        proceed), False when the editor and its input were kept."""
        if not self.text_editor:
            return True
        reason = (
            TextEditFinalizeReason.CLOSE_DOCUMENT if save else TextEditFinalizeReason.CLOSE_DISCARD
        )
        self._finalize_text_edit(reason)
        proxy = self.text_editor
        return proxy is None or proxy.widget() is None

    def _on_zoom_debounce(self):
        """wheel 縮放停止後觸發：重新以當前 self.scale 渲染所有頁面，確保清晰顯示。"""
        self.sig_request_rerender.emit()

    def _event_viewport_pos(self, event) -> QPoint:
        raw_pos = event.position().toPoint() if hasattr(event, "position") else event.pos()
        graphics_view = getattr(self, "graphics_view", None)
        if graphics_view is not None and hasattr(graphics_view, "viewport"):
            try:
                viewport = graphics_view.viewport()
            except Exception:
                viewport = None
            if viewport is not None and hasattr(viewport, "mapFrom"):
                try:
                    raw_pos = viewport.mapFrom(graphics_view, raw_pos)
                except Exception:
                    pass
        return QPoint(raw_pos)

    def _event_scene_pos(self, event) -> QPointF:
        return self.graphics_view.mapToScene(self._event_viewport_pos(event))

    def _enter_autopan(self, origin_viewport: QPoint) -> None:
        if self._autopan_active:
            return
        if self.text_editor:
            self._finalize_text_edit()
        viewport = self.graphics_view.viewport()
        self._autopan_prev_cursor = viewport.cursor()
        viewport.setCursor(Qt.SizeAllCursor)
        self._autopan_active = True
        self._autopan_origin_viewport = QPoint(origin_viewport)
        self._autopan_cursor_viewport = QPoint(origin_viewport)
        self._autopan_accum_x = 0.0
        self._autopan_accum_y = 0.0
        self._autopan_timer.start()

    def _exit_autopan(self) -> None:
        if not self._autopan_active:
            return
        self._autopan_timer.stop()
        self._autopan_active = False
        self._autopan_origin_viewport = None
        self._autopan_cursor_viewport = None
        self._autopan_accum_x = 0.0
        self._autopan_accum_y = 0.0
        viewport = self.graphics_view.viewport()
        if self._autopan_prev_cursor is not None:
            viewport.setCursor(self._autopan_prev_cursor)
        else:
            viewport.unsetCursor()
        self._autopan_prev_cursor = None

    def _autopan_tick(self) -> None:
        if not self._autopan_active:
            return
        origin = self._autopan_origin_viewport
        cursor = self._autopan_cursor_viewport
        if origin is None or cursor is None:
            return

        def _step(delta: float) -> float:
            sign = 1.0 if delta > 0 else (-1.0 if delta < 0 else 0.0)
            magnitude = max(0.0, abs(delta) - self._AUTOPAN_DEADZONE_PX) / self._AUTOPAN_DIVISOR
            return sign * min(magnitude, self._AUTOPAN_MAX_STEP_PX)

        self._autopan_accum_x += _step(float(cursor.x() - origin.x()))
        self._autopan_accum_y += _step(float(cursor.y() - origin.y()))
        dx = int(math.copysign(math.floor(abs(self._autopan_accum_x)), self._autopan_accum_x))
        dy = int(math.copysign(math.floor(abs(self._autopan_accum_y)), self._autopan_accum_y))
        self._autopan_accum_x -= dx
        self._autopan_accum_y -= dy

        if dx:
            hbar = self.graphics_view.horizontalScrollBar()
            hbar.setValue(hbar.value() + dx)
        if dy:
            vbar = self.graphics_view.verticalScrollBar()
            vbar.setValue(vbar.value() + dy)

    def _mouse_press(self, event):
        self._settle_lost_grip_drag()  # SEQ-2: the grip owns its press, so a viewport press is a new gesture
        viewport_pos = self._event_viewport_pos(event)
        # H4 / H23: ANY newer press (left, right, middle, an autopan-ending one) makes a pending
        # object click stale; only scroll and zoom keep it (they are not presses).
        self._ensure_object_selection_manager().bump_object_click_generation()
        if getattr(self, "_autopan_active", False):
            button = event.button()
            self._exit_autopan()
            if button == Qt.RightButton:
                self._autopan_suppress_next_context_menu = True
                self._show_context_menu_manual(viewport_pos)
            event.accept()
            return
        if event.button() == Qt.MiddleButton:
            self._enter_autopan(viewport_pos)
            event.accept()
            return
        scene_pos = self._event_scene_pos(event)
        if self.current_mode == "vector" and self._ensure_vector_selection_manager().handle_press(event, scene_pos):
            return
        if event.button() == Qt.LeftButton:
            if self.current_mode == "browse":
                annotation = self._annotation_at_scene_pos(scene_pos)
                if annotation is not None:
                    page_idx, doc_point = self._scene_pos_to_page_and_doc_point(scene_pos)
                    self._note_marker_drag_state = (
                        annotation,
                        QPointF(scene_pos),
                        fitz.Point(doc_point),
                    )
                    self._show_floating_note(annotation)
                    event.accept()
                    return
            if self.current_mode == 'add_annotation':
                text, ok = QInputDialog.getMultiLineText(self, "新增註解", "請輸入註解內容:")
                if ok and text:
                    page_idx, doc_point = self._scene_pos_to_page_and_doc_point(scene_pos)
                    self.sig_add_annotation.emit(page_idx, doc_point, text)
                return

            # Objects/text editing modes own object manipulation. Browse owns text selection.
            # Keep this early-return path lightweight so tests can exercise mode gating without
            # constructing the full edit-text state machine.
            if self.current_mode in ("objects", "text_edit"):
                _resize_handle_idx = (
                    self._hit_object_resize_handle_index(scene_pos)
                    if self._selected_object_info is not None
                    and getattr(self._selected_object_info, "supports_move", False)
                    else -1
                )
                if _resize_handle_idx >= 0:
                    self._clear_text_selection()
                    self._object_resize_pending = True
                    self._object_resize_active = False
                    self._object_resize_start_scene_pos = scene_pos
                    self._object_resize_start_doc_rect = fitz.Rect(self._selected_object_info.bbox)
                    self._object_resize_preview_rect = fitz.Rect(self._selected_object_info.bbox)
                    # corners 0..3 (TL/TR/BL/BR), edge midpoints 4..7 (T/R/B/L)
                    self._object_resize_handle_anchor = _resize_handle_idx
                    event.accept()
                    return
                if (
                    self._selected_object_info is not None
                    and self._point_hits_object_rotate_handle(scene_pos)
                    and self._supports_free_rotate(self._selected_object_info)
                ):
                    self._clear_text_selection()
                    self._object_drag_pending = False
                    self._object_drag_active = False
                    self._object_rotate_pending = True
                    self._object_rotate_active = False
                    self._object_drag_start_scene_pos = scene_pos
                    self._object_drag_start_doc_rect = fitz.Rect(self._selected_object_info.bbox)
                    self._object_drag_preview_rect = fitz.Rect(self._selected_object_info.bbox)
                    self._object_drag_page_idx = max(0, int(self._selected_object_info.page_num) - 1)
                    center = self._object_center_scene(self._selected_object_info)
                    self._object_rotate_center_scene = center
                    self._object_rotate_start_angle = screen_angle_degrees(
                        center.x(), center.y(), scene_pos.x(), scene_pos.y()
                    )
                    self._object_rotate_start_rotation = float(
                        getattr(self._selected_object_info, "rotation", 0) or 0
                    )
                    self._object_rotate_preview_angle = 0.0
                    event.accept()
                    return
                page_idx, doc_point = self._scene_pos_to_page_and_doc_point(scene_pos)
                object_mgr = self._ensure_object_selection_manager()
                try:
                    object_info = object_mgr._lookup_object(page_idx + 1, doc_point)
                except Exception:
                    object_info = None
                additive = bool(event.modifiers() & Qt.ShiftModifier)
                if object_info is OBJECT_LOOKUP_PENDING and self.current_mode == "objects":
                    # H4: keep the click as data; the controller answers it when the page's
                    # table analysis ends.  Text-edit mode never selects a table, so there the
                    # press falls through to the normal text-edit flow.
                    object_mgr._store_pending_object_click(page_idx + 1, doc_point.x, doc_point.y, additive)
                    event.accept()
                    return
                if object_info is not None and object_info is not OBJECT_LOOKUP_PENDING:
                    if object_mgr._apply_object_hit(page_idx, object_info, additive):
                        can_free_rotate = self._supports_free_rotate(object_info)
                        hits_rotate_handle = can_free_rotate and self._point_hits_object_rotate_handle(scene_pos)
                        self._object_drag_pending = not hits_rotate_handle
                        self._object_drag_active = False
                        self._object_rotate_pending = hits_rotate_handle
                        self._object_drag_start_scene_pos = scene_pos
                        self._object_drag_start_doc_rect = fitz.Rect(object_info.bbox)
                        self._object_drag_preview_rect = fitz.Rect(object_info.bbox)
                        self._object_drag_page_idx = page_idx
                        event.accept()
                        return

            if self.current_mode == 'browse':
                page_idx, doc_point = self._scene_pos_to_page_and_doc_point(scene_pos)
                try:
                    info = self.controller.lookup_text_at_point(
                        page_idx + 1,
                        doc_point,
                        allow_fallback=False,
                    )
                except Exception:
                    info = None
                if info is TEXT_LOOKUP_PENDING:
                    # Text or empty page is not known yet: hold the drag until the index is ready.
                    self._clear_text_selection()
                    self._pending_text_click = PendingTextClick(
                        page_num=page_idx + 1,
                        x=float(doc_point.x),
                        y=float(doc_point.y),
                        mode="browse",
                        generation=self._text_click_generation,
                    )
                    self._ensure_text_selection_manager().hold_pending_drag(self._pending_text_click, event)
                    event.accept()
                    return
                if info:
                    self._start_text_selection(scene_pos, page_idx)
                    event.accept()
                    return
                if self._selected_text_rect_doc is not None or self._selected_text_cached:
                    self._clear_text_selection()

            if self.current_mode == 'add_text':
                if self.text_editor:
                    editor_scene_rect = self.text_editor.mapRectToScene(self.text_editor.boundingRect())
                    if editor_scene_rect.contains(scene_pos):
                        # Round 6 (P2): inside the box a press is a caret/selection
                        # gesture; the box moves only through the action bar's grip.
                        self._begin_editor_selection(event, scene_pos)
                        return
                    self._drag_pending = False
                    self._drag_active = False
                    self._text_edit_drag_state = TextEditDragState.IDLE
                    self._pending_text_info = None
                    self._finalize_text_edit()
                    return
                self._create_add_text_editor_at_scene(scene_pos)
                return

            if self.current_mode == 'edit_text':
                # ── 若已有開啟的編輯框 ──
                if self.text_editor:
                    editor_scene_rect = self.text_editor.mapRectToScene(self.text_editor.boundingRect())
                    if editor_scene_rect.contains(scene_pos):
                        # 點擊在編輯框內：游標定位／選取文字（round 6, P2）。移動編輯框
                        # 改用動作列上的「⠿ 移動」把手，手抖不再移動框、也不再使 unchanged 文字被拒。
                        self._begin_editor_selection(event, scene_pos)
                        return
                    else:
                        # 點擊在編輯框外：先結束編輯
                        self._drag_pending = False
                        self._drag_active = False
                        self._text_edit_drag_state = TextEditDragState.IDLE
                        self._pending_text_info = None
                        self._finalize_text_edit()
                        if self.text_editor:
                            # UI step 9 (owner decision 2026-09-30): the edit
                            # was not applied (no verified preview, or the
                            # Controller refused it) -- the editor and its
                            # input stay; the click opens nothing under it.
                            event.accept()
                            return
                        # Fall through：繼續判斷是否點到了新文字塊

                # ── 沒有編輯框（或剛結束），查詢點擊位置是否有文字塊 ──
                self._clear_hover_highlight()
                page_idx, doc_point = self._scene_pos_to_page_and_doc_point(scene_pos)
                try:
                    info = self.controller.lookup_text_at_point(
                        page_idx + 1,
                        doc_point,
                        allow_fallback=True,
                    )
                    if info is TEXT_LOOKUP_PENDING:
                        # D-A6-9 / Q5: kept as data; the controller answers it when the page's
                        # text index is ready, if nothing newer happened (generation).
                        self._pending_text_click = PendingTextClick(
                            page_num=page_idx + 1,
                            x=float(doc_point.x),
                            y=float(doc_point.y),
                            mode=str(self.current_mode),
                            generation=self._text_click_generation,
                        )
                        event.accept()
                        return
                    if info:
                        # Open the editor on press, not on release: deferring to
                        # mouse-release relies on pending drag state surviving the
                        # gesture, which a prior cancel/apply cycle can clear,
                        # silently missing the reopen.
                        self._open_editor_from_hit(page_idx, info)
                        event.accept()
                        return
                    if self._offer_ocr_rewrite(page_idx, doc_point):
                        event.accept()
                        return
                except Exception as e:
                    logger.error(f"開啟編輯框失敗: {e}")

        if event.button() == Qt.LeftButton and self.current_mode == 'rect':
            page_idx = self._scene_y_to_page_index(scene_pos.y()) if (self.continuous_pages and self.page_y_positions) else self.current_page
            page_idx = max(0, min(int(page_idx), max(0, int(getattr(self, "total_pages", 1) or 1) - 1)))
            self._drawing_page_idx = page_idx
            self.drawing_start = self._clamp_scene_point_to_page(scene_pos, page_idx)
            self._update_rect_preview(self.drawing_start)
            event.accept()
            return
        if event.button() == Qt.LeftButton and self.current_mode in (
            'highlight', 'markup_line'
        ):
            page_idx = self._scene_y_to_page_index(scene_pos.y()) if (self.continuous_pages and self.page_y_positions) else self.current_page
            page_idx = max(0, min(int(page_idx), max(0, int(getattr(self, "total_pages", 1) or 1) - 1)))
            self._drawing_page_idx = page_idx
            self.drawing_start = self._clamp_scene_point_to_page(scene_pos, page_idx)
            self._update_rect_preview(self.drawing_start)
            event.accept()
            return
        QGraphicsView.mousePressEvent(self.graphics_view, event)

    def _mouse_move(self, event):
        if getattr(self, "_autopan_active", False):
            self._autopan_cursor_viewport = self._event_viewport_pos(event)
            event.accept()
            return
        scene_pos = self._event_scene_pos(event)
        if self.current_mode == "vector" and self._ensure_vector_selection_manager().handle_move(event, scene_pos):
            return
        if (
            getattr(self, "_note_marker_drag_state", None) is not None
            and event.buttons() & Qt.LeftButton
        ):
            event.accept()
            return

        if self.current_mode in ("objects", "text_edit", "edit_text"):
            if getattr(self, "_object_resize_pending", False) and getattr(self, "_object_resize_start_scene_pos", None) is not None:
                dx = scene_pos.x() - self._object_resize_start_scene_pos.x()
                dy = scene_pos.y() - self._object_resize_start_scene_pos.y()
                if (
                    not getattr(self, "_object_resize_active", False)
                    and math.hypot(dx, dy) >= TextEditGeometryConstants.DRAG_START_DISTANCE_PX
                ):
                    self._object_resize_active = True
                if self._object_resize_active and getattr(self, "_object_resize_start_doc_rect", None) is not None:
                    rs = self._render_scale if self._render_scale > 0 else 1.0
                    dx_doc = dx / rs
                    dy_doc = dy / rs
                    start_rect = fitz.Rect(self._object_resize_start_doc_rect)
                    anchor = getattr(self, "_object_resize_handle_anchor", 3)
                    # event.modifiers() reflects the modifier state at the OS event's
                    # generation time, which can lag the live key state during a fast
                    # drag; querying the live keyboard state too makes Shift-lock
                    # robust to that staleness without weakening detection otherwise.
                    lock_ar = bool(event.modifiers() & Qt.ShiftModifier) or bool(
                        QGuiApplication.keyboardModifiers() & Qt.ShiftModifier
                    )
                    preview = compute_object_resize_rect(
                        start_rect, anchor, dx_doc, dy_doc, lock_ar
                    )
                    self._object_resize_preview_rect = preview
                    self._update_object_selection_visuals(preview)
                    event.accept()
                    return
            if getattr(self, "_object_rotate_pending", False) and getattr(self, "_object_drag_start_scene_pos", None) is not None:
                dx = scene_pos.x() - self._object_drag_start_scene_pos.x()
                dy = scene_pos.y() - self._object_drag_start_scene_pos.y()
                if (
                    not getattr(self, "_object_rotate_active", False)
                    and math.hypot(dx, dy) >= TextEditGeometryConstants.DRAG_START_DISTANCE_PX
                ):
                    self._object_rotate_active = True
                if getattr(self, "_object_rotate_active", False):
                    center = getattr(self, "_object_rotate_center_scene", None)
                    if center is not None:
                        now = screen_angle_degrees(center.x(), center.y(), scene_pos.x(), scene_pos.y())
                        self._object_rotate_preview_angle = now - self._object_rotate_start_angle
                        self._apply_object_selection_rotation(self._object_rotate_preview_angle)
                    event.accept()
                    return
            if getattr(self, "_object_drag_pending", False) and getattr(self, "_object_drag_start_scene_pos", None) is not None:
                dx = scene_pos.x() - self._object_drag_start_scene_pos.x()
                dy = scene_pos.y() - self._object_drag_start_scene_pos.y()
                if math.hypot(dx, dy) >= TextEditGeometryConstants.DRAG_START_DISTANCE_PX:
                    self._object_drag_pending = False
                    self._object_drag_active = True
            if getattr(self, "_object_drag_active", False) and getattr(self, "_object_drag_start_scene_pos", None) is not None:
                rs = self._render_scale if self._render_scale > 0 else 1.0
                dx_doc = (scene_pos.x() - self._object_drag_start_scene_pos.x()) / rs
                dy_doc = (scene_pos.y() - self._object_drag_start_scene_pos.y()) / rs

                start_rects = getattr(self, "_object_drag_start_doc_rects", None)
                if start_rects:
                    preview_rects: dict[str, fitz.Rect] = {}
                    for object_id, rect in start_rects.items():
                        start_rect = fitz.Rect(rect)
                        preview_rects[object_id] = fitz.Rect(
                            start_rect.x0 + dx_doc,
                            start_rect.y0 + dy_doc,
                            start_rect.x1 + dx_doc,
                            start_rect.y1 + dy_doc,
                        )
                    self._object_drag_preview_rects = preview_rects
                    if self._selected_object_info is not None:
                        sel_preview = preview_rects.get(str(self._selected_object_info.object_id))
                        if sel_preview is not None:
                            self._object_drag_preview_rect = sel_preview
                            self._update_object_selection_visuals(sel_preview)
                elif self._selected_object_info is not None and self._object_drag_start_doc_rect is not None:
                    start_rect = fitz.Rect(self._object_drag_start_doc_rect)
                    preview = fitz.Rect(
                        start_rect.x0 + dx_doc,
                        start_rect.y0 + dy_doc,
                        start_rect.x1 + dx_doc,
                        start_rect.y1 + dy_doc,
                    )
                    self._object_drag_preview_rect = preview
                    self._update_object_selection_visuals(preview)
                event.accept()
                return

        if self.current_mode == 'browse':
            if self._selected_object_info is not None and self._object_drag_pending and self._object_drag_start_scene_pos is not None:
                dx = scene_pos.x() - self._object_drag_start_scene_pos.x()
                dy = scene_pos.y() - self._object_drag_start_scene_pos.y()
                if math.hypot(dx, dy) >= TextEditGeometryConstants.DRAG_START_DISTANCE_PX:
                    self._object_drag_pending = False
                    self._object_drag_active = True
            if self._selected_object_info is not None and self._object_drag_active and self._object_drag_start_doc_rect is not None:
                rs = self._render_scale if self._render_scale > 0 else 1.0
                dx_doc = (scene_pos.x() - self._object_drag_start_scene_pos.x()) / rs
                dy_doc = (scene_pos.y() - self._object_drag_start_scene_pos.y()) / rs
                start_rect = fitz.Rect(self._object_drag_start_doc_rect)
                preview = fitz.Rect(
                    start_rect.x0 + dx_doc,
                    start_rect.y0 + dy_doc,
                    start_rect.x1 + dx_doc,
                    start_rect.y1 + dy_doc,
                )
                try:
                    page_rect = self.controller.get_page_rect(self._object_drag_page_idx)
                    if preview.x0 < page_rect.x0:
                        preview = fitz.Rect(page_rect.x0, preview.y0, page_rect.x0 + start_rect.width, preview.y1)
                    if preview.y0 < page_rect.y0:
                        preview = fitz.Rect(preview.x0, page_rect.y0, preview.x1, page_rect.y0 + start_rect.height)
                    if preview.x1 > page_rect.x1:
                        preview = fitz.Rect(page_rect.x1 - start_rect.width, preview.y0, page_rect.x1, preview.y1)
                    if preview.y1 > page_rect.y1:
                        preview = fitz.Rect(preview.x0, page_rect.y1 - start_rect.height, preview.x1, page_rect.y1)
                except Exception:
                    pass
                self._object_drag_preview_rect = preview
                self._update_object_selection_visuals(preview)
                event.accept()
                return
            if self._text_selection_active:
                self._update_text_selection(scene_pos)
                event.accept()
                return
            if self._pending_text_click is not None and self._ensure_text_selection_manager().follow_pending_drag(
                event, scene_pos
            ):
                event.accept()
                return
            if event.buttons() & Qt.LeftButton:
                self._reset_browse_hover_cursor()
            else:
                self._update_browse_hover_cursor(scene_pos)
        elif self.current_mode in ('edit_text', 'add_text'):
            # ── 選取中（框內按下）：只延伸選取，絕不移動編輯框、也不使預覽失效 ──
            if getattr(self, "_text_edit_drag_state", TextEditDragState.IDLE) == TextEditDragState.SELECTING:
                if self.text_editor and (event.buttons() & Qt.LeftButton):
                    self._extend_editor_selection(scene_pos)
                    event.accept()
                    return
                # No editor, or the release was lost (button no longer held): stop selecting.
                self._text_edit_drag_state = TextEditDragState.IDLE

            # ── 待定狀態：判斷是否超過拖曳閾值 ──
            if self._drag_pending and self.text_editor:
                # A pending drag never coexists with an open editor any more (an
                # in-box press selects text); drop a stale one instead of moving the box.
                self._drag_pending = False
                self._text_edit_drag_state = TextEditDragState.IDLE
            if self._drag_pending and self._drag_start_scene_pos is not None:
                dx, dy = self._viewport_delta(self._drag_start_scene_pos, scene_pos)
                if self._should_start_editor_drag(dx, dy):
                    self._drag_pending = False
                    self._drag_active = True
                    self._text_edit_drag_state = TextEditDragState.ACTIVE
                    self.graphics_view.viewport().setCursor(Qt.ClosedHandCursor)

                    # 若尚無編輯框（點的是新文字塊），此時才建立並進入拖曳
                    if not self.text_editor and self._pending_text_info:
                        self._create_text_editor(*self._pending_text_info)
                        self._pending_text_info = None
                        # 記錄剛建立的編輯框初始位置，並立即套用當前偏移量
                        dx = scene_pos.x() - self._drag_start_scene_pos.x()
                        dy = scene_pos.y() - self._drag_start_scene_pos.y()
                        self._drag_editor_start_pos = self.text_editor.pos()
                        raw_y = self._drag_editor_start_pos.y() + dy
                        page_idx = self._resolve_editor_page_idx_for_drag(raw_y)
                        self._editing_page_idx = page_idx
                        clamped_x, clamped_y = self._clamp_editor_pos_to_page(
                            self._drag_editor_start_pos.x() + dx,
                            raw_y,
                            page_idx
                        )
                        self.text_editor.setPos(clamped_x, clamped_y)
                        self._position_text_action_bar()
                        return

            # SEQ-2: no button held means the release was lost (like the SELECTING branch above):
            # complete the drag where it stands instead of gluing the box to the hovering pointer.
            if self._drag_active and not (event.buttons() & Qt.LeftButton):
                self._settle_lost_grip_drag()

            # ── 拖曳中：持續更新位置（含頁面邊界限制）──
            if self._drag_active and self.text_editor and self._drag_editor_start_pos is not None:
                self._update_editor_drag(scene_pos)
                return  # 拖曳中不觸發 ScrollHandDrag

            # ── 開啟的編輯框：框內 I-beam，框外還原（Qt 的 item cursor 在 Windows 視窗不可靠）──
            if self.text_editor and not self._drag_pending and not self._drag_active:
                QGraphicsView.mouseMoveEvent(self.graphics_view, event)
                self._sync_editor_hover_cursor(scene_pos)
                return

            # ── hover 高亮（僅 edit_text）──
            if self.current_mode == 'edit_text' and not self.text_editor and not self._drag_pending and not self._drag_active:
                if (self._last_hover_scene_pos is None or
                        abs(scene_pos.x() - self._last_hover_scene_pos.x()) > 6 or
                        abs(scene_pos.y() - self._last_hover_scene_pos.y()) > 6):
                    self._last_hover_scene_pos = scene_pos
                    self._update_hover_highlight(scene_pos)

        if self.current_mode in ('rect', 'highlight', 'markup_line') and self.drawing_start is not None:
            self._update_rect_preview(scene_pos)
            event.accept()
            return

        QGraphicsView.mouseMoveEvent(self.graphics_view, event)

    def _update_browse_hover_cursor(self, scene_pos: QPointF) -> None:
        """In browse mode, use text-selection cursor only on editable text."""
        if self.current_mode != 'browse':
            self._reset_browse_hover_cursor()
            return
        try:
            if not hasattr(self, 'controller') or self.controller is None:
                self._reset_browse_hover_cursor()
                return
            model = getattr(self.controller, "model", None)
            if model is None or not model.doc:
                self._reset_browse_hover_cursor()
                return
            page_idx, doc_point = self._scene_pos_to_page_and_doc_point(scene_pos)
            info = self.controller.lookup_text_at_point(
                page_idx + 1,
                doc_point,
                allow_fallback=False,
                replay=False,  # a hover never takes over a press's replay ownership
            )
            if info is not TEXT_LOOKUP_PENDING and info:
                if not self._browse_text_cursor_active:
                    self.graphics_view.viewport().setCursor(Qt.IBeamCursor)
                    self._browse_text_cursor_active = True
            else:
                self._reset_browse_hover_cursor()
        except Exception:
            self._reset_browse_hover_cursor()

    def _reset_browse_hover_cursor(self) -> None:
        if self.current_mode == 'browse':
            self.graphics_view.viewport().setCursor(Qt.ArrowCursor)
        self._browse_text_cursor_active = False

    def _get_page_scene_rect(self, page_idx: int) -> QRectF:
        rs = self._render_scale if self._render_scale > 0 else 1.0
        try:
            page_rect = self.controller.get_page_rect(page_idx)
            page_w_scene = page_rect.width * rs
            page_h_scene = page_rect.height * rs
        except Exception:
            page_w_scene = 595.0 * rs
            page_h_scene = 842.0 * rs
        return QRectF(
            self._page_scene_x(page_idx),
            self._page_scene_y(page_idx),
            max(1.0, page_w_scene),
            max(1.0, page_h_scene),
        )

    def _clamp_scene_point_to_page(self, scene_pos: QPointF, page_idx: int) -> QPointF:
        page_rect = self._get_page_scene_rect(page_idx)
        x = min(max(scene_pos.x(), page_rect.left()), page_rect.right())
        y = min(max(scene_pos.y(), page_rect.top()), page_rect.bottom())
        return QPointF(x, y)

    def _clear_rect_preview(self) -> None:
        item = getattr(self, "_rect_preview_item", None)
        if item is not None:
            try:
                self.scene.removeItem(item)
            except Exception:
                pass
        self.drawing_start = None
        self._rect_preview_item = None
        self._drawing_page_idx = None

    def _cancel_active_drawing_interactions(self) -> None:
        self._clear_rect_preview()

    def _rect_appearance(self) -> tuple[tuple[float, float, float, float], tuple[float, float, float, float] | None, float]:
        stroke_qcolor = getattr(self, "rect_stroke_color", None) or getattr(
            self, "rect_color", QColor(0, 120, 212, 255)
        )
        stroke = tuple(float(channel) for channel in stroke_qcolor.getRgbF())
        fill_control = getattr(self, "rect_fill_enabled", None)
        fill_enabled = bool(fill_control is not None and fill_control.isChecked())
        fill_qcolor = getattr(self, "rect_fill_color", stroke_qcolor)
        fill = (
            tuple(float(channel) for channel in fill_qcolor.getRgbF())
            if fill_enabled
            else None
        )
        width_control = getattr(self, "rect_border_width", None)
        width = float(width_control.value()) if width_control is not None else 1.0
        return stroke, fill, width

    @staticmethod
    def _qcolor_from_rgba(color: tuple[float, float, float, float]) -> QColor:
        result = QColor()
        result.setRgbF(*color)
        return result

    def _markup_preview_color_source(self) -> QColor | None:
        if self.current_mode == "highlight":
            return getattr(self, "highlight_color", None)
        if self.current_mode == "markup_line":
            style = getattr(self, "markup_line_style", "underline")
            attr = "underline_color" if style == "underline" else "strikeout_color"
            return getattr(self, attr, None)
        return None

    def _update_rect_preview(self, scene_pos: QPointF) -> None:
        markup_modes = ('highlight', 'markup_line')
        if self.current_mode not in ('rect', *markup_modes) or self.drawing_start is None:
            return
        page_idx = getattr(self, "_drawing_page_idx", None)
        if page_idx is None:
            return

        end_pos = self._clamp_scene_point_to_page(scene_pos, page_idx)
        rect = QRectF(self.drawing_start, end_pos).normalized()
        if self.current_mode in markup_modes:
            markup_color_source = self._markup_preview_color_source()
            markup_rgba = markup_color_source.getRgbF() if markup_color_source is not None else (1.0, 1.0, 0.0, 0.5)
            markup_qcolor = self._qcolor_from_rgba(tuple(markup_rgba))
            pen = QPen(markup_qcolor)
            pen.setWidthF(0.0)
            brush = QBrush(markup_qcolor)
        else:
            stroke, fill, border_width = self._rect_appearance()
            pen = QPen(self._qcolor_from_rgba(stroke))
            rs = self._render_scale if self._render_scale > 0 else 1.0
            pen.setWidthF(max(0.1, border_width * rs))
            brush = (
                QBrush(self._qcolor_from_rgba(fill))
                if fill is not None
                else QBrush(Qt.BrushStyle.NoBrush)
            )
        if self._rect_preview_item is None:
            self._rect_preview_item = self.scene.addRect(rect, pen, brush)
            self._rect_preview_item.setZValue(20)
        else:
            self._rect_preview_item.setRect(rect)
            self._rect_preview_item.setPen(pen)
            self._rect_preview_item.setBrush(brush)

    def _scene_rect_to_doc_rect(self, scene_rect: QRectF, page_idx: int) -> fitz.Rect | None:
        rs = self._render_scale if self._render_scale > 0 else 1.0
        page_x0 = self._page_scene_x(page_idx)
        page_y0 = self._page_scene_y(page_idx)
        x0 = (min(scene_rect.left(), scene_rect.right()) - page_x0) / rs
        x1 = (max(scene_rect.left(), scene_rect.right()) - page_x0) / rs
        y0_doc = (min(scene_rect.top(), scene_rect.bottom()) - page_y0) / rs
        y1_doc = (max(scene_rect.top(), scene_rect.bottom()) - page_y0) / rs
        rect = fitz.Rect(x0, y0_doc, x1, y1_doc)
        try:
            page_rect = self.controller.get_page_rect(page_idx)
            rect = fitz.Rect(
                max(rect.x0, page_rect.x0),
                max(rect.y0, page_rect.y0),
                min(rect.x1, page_rect.x1),
                min(rect.y1, page_rect.y1),
            )
        except Exception:
            pass
        if rect.width <= 0 or rect.height <= 0:
            return None
        return rect

    def _build_add_text_visual_rect(self, page_idx: int, doc_point: fitz.Point) -> fitz.Rect:
        model = getattr(self.controller, "model", None)
        if model is None or not model.doc:
            return fitz.Rect(doc_point.x, doc_point.y, doc_point.x + 1, doc_point.y + 1)
        page_rect = self.controller.get_page_rect(page_idx)
        w = float(self._add_text_default_width_pt)
        h = float(self._add_text_default_height_pt)
        rect = fitz.Rect(doc_point.x, doc_point.y, doc_point.x + w, doc_point.y + h)
        rect = fitz.Rect(
            max(page_rect.x0, rect.x0),
            max(page_rect.y0, rect.y0),
            min(page_rect.x1, rect.x1),
            min(page_rect.y1, rect.y1),
        )
        if rect.width < 8:
            rect.x1 = min(page_rect.x1, rect.x0 + 8)
        if rect.height < 8:
            rect.y1 = min(page_rect.y1, rect.y0 + 8)
        return rect

    def _create_add_text_editor_at_scene(self, scene_pos: QPointF) -> None:
        if not hasattr(self, "controller") or self.controller is None:
            return
        model = getattr(self.controller, "model", None)
        if model is None or not model.doc:
            return
        page_idx, doc_point = self._scene_pos_to_page_and_doc_point(scene_pos)
        visual_rect = self._build_add_text_visual_rect(page_idx, doc_point)
        font_size: float = float(self._add_text_default_size)
        parsed_size = _parse_font_size_str(self.text_size.currentText())
        if parsed_size is not None and parsed_size > 0:
            font_size = parsed_size
        selected_pdf_font = self._qt_font_to_pdf(
            str(self.text_font.currentData() or self.text_font.currentText())
        )
        page_rotation = self.controller.get_page_rotation(page_idx)
        self.editing_font_name = selected_pdf_font
        self.editing_color = self._add_text_default_color
        self.editing_original_text = ""
        self._editing_page_idx = page_idx
        self._create_text_editor(
            visual_rect,
            "",
            selected_pdf_font,
            font_size,
            self._add_text_default_color,
            page_rotation,
            None,
            "run",
            "add_new",
        )

    # R3.7: text-selection verbs delegate to TextSelectionManager (view/text_selection.py).
    # State attrs + mouse handlers stay here for now (approach X).
    def _selected_text_has_context(self, *args, **kwargs):
        return self._ensure_text_selection_manager()._selected_text_has_context(*args, **kwargs)

    def _select_numeric_token_at_scene_pos(self, *args, **kwargs):
        return self._ensure_text_selection_manager()._select_numeric_token_at_scene_pos(
            *args,
            **kwargs,
        )

    def _start_text_selection(self, *args, **kwargs):
        return self._ensure_text_selection_manager()._start_text_selection(*args, **kwargs)

    def _update_text_selection(self, *args, **kwargs):
        return self._ensure_text_selection_manager()._update_text_selection(*args, **kwargs)

    def _finalize_text_selection(self, *args, **kwargs):
        return self._ensure_text_selection_manager()._finalize_text_selection(*args, **kwargs)

    def _selection_doc_rect_to_scene(self, *args, **kwargs):
        return self._ensure_text_selection_manager()._selection_doc_rect_to_scene(*args, **kwargs)

    def _clear_text_selection_extra_rects(self, *args, **kwargs):
        return self._ensure_text_selection_manager()._clear_text_selection_extra_rects(*args, **kwargs)

    def _render_text_selection_line_rects(self, *args, **kwargs):
        return self._ensure_text_selection_manager()._render_text_selection_line_rects(*args, **kwargs)

    def _clear_text_selection(self, *args, **kwargs):
        return self._ensure_text_selection_manager()._clear_text_selection(*args, **kwargs)

    def _resolve_text_info_for_doc_rect(self, *args, **kwargs):
        return self._ensure_text_selection_manager()._resolve_text_info_for_doc_rect(*args, **kwargs)

    def _resolve_text_info_for_context_menu_pos(self, *args, **kwargs):
        return self._ensure_text_selection_manager()._resolve_text_info_for_context_menu_pos(*args, **kwargs)

    def _select_all_text_on_current_page(self, *args, **kwargs):
        return self._ensure_text_selection_manager()._select_all_text_on_current_page(*args, **kwargs)

    def _copy_selected_text_to_clipboard(self, *args, **kwargs):
        return self._ensure_text_selection_manager()._copy_selected_text_to_clipboard(*args, **kwargs)

    def _ensure_text_selection_manager(self) -> TextSelectionManager:
        mgr = getattr(self, "_text_sel_mgr", None)
        if mgr is None:
            mgr = TextSelectionManager(self)
            self._text_sel_mgr = mgr
        return mgr

    def _zoom_relative(self, factor: float) -> None:
        try:
            new_scale = float(self.scale) * float(factor)
        except (TypeError, ValueError):
            return
        new_scale = max(_MIN_VIEW_ZOOM, min(_MAX_VIEW_ZOOM, new_scale))
        self.sig_scale_changed.emit(self.current_page, new_scale)

    def _hit_matches_open_editor(self, page_idx: int, info) -> bool:
        """True when ``info`` names the run the open editor is already editing."""
        if page_idx != getattr(self, "_editing_page_idx", None):
            return False
        span_id = getattr(info, "target_span_id", None)
        open_span_id = getattr(self, "editing_target_span_id", None)
        if span_id is not None and open_span_id is not None:
            return bool(span_id == open_span_id)
        original = getattr(self, "_editing_original_rect", None)
        bbox = getattr(info, "target_bbox", None)
        if original is None or bbox is None:
            return False
        try:
            hit = fitz.Rect(bbox)
        except (TypeError, ValueError):
            return False
        tol = TextEditGeometryConstants.POSITION_CHANGE_TOLERANCE_PT
        return all(abs(a - b) <= tol for a, b in zip(hit, original))

    def _start_text_edit_from_hit(self, page_idx: int, info) -> bool:
        if info is None:
            return False
        if self.text_editor:
            # R4-4: an editor is already open.  Its own run: keep it (no
            # finalize, no mutation of the session's target).  Another run:
            # the click-away rule -- a verified token commits and the new run
            # opens; un-applied input keeps the editor and opens nothing.
            # Either way nothing may touch editing_* before that is decided.
            if self._hit_matches_open_editor(page_idx, info):
                widget = self.text_editor.widget()
                if widget is not None:
                    widget.setFocus(Qt.OtherFocusReason)
                self._ensure_text_edit_manager().notify_same_mode_reentry()
                return True
            self._finalize_text_edit()
            if self.text_editor:
                return False
        try:
            self.set_mode("edit_text")
            self.editing_font_name = info.font
            self.editing_color = info.color
            self.editing_original_text = info.target_text
            self._editing_page_idx = page_idx
            self._create_text_editor(
                info.target_bbox,
                info.target_text,
                info.font,
                info.size,
                info.color,
                info.rotation,
                info.target_span_id,
                getattr(info, "target_mode", "run"),
                cluster_span_ids=list(getattr(info, "cluster_span_ids", None) or []),
                source_ref=getattr(info, "source_ref", None),
            )
            return True
        except Exception as exc:
            logger.error("open edit text from context menu failed: %s", exc)
            return False

    def _resolve_object_info_for_context_menu_pos(self, *args, **kwargs):
        return self._ensure_object_selection_manager()._resolve_object_info_for_context_menu_pos(*args, **kwargs)

    def resolve_pending_object_click(self, page_num: int) -> None:
        self._ensure_object_selection_manager().resolve_pending_object_click(page_num)

    def drop_pending_object_click(self, page_num: int | None = None) -> None:
        self._ensure_object_selection_manager().drop_pending_object_click(page_num)

    def _clear_object_selection(self, *args, **kwargs):
        if not kwargs.get("keep_pending_click", args[0] if args else False):
            self.bump_interaction_epoch()  # document/tab/structural change; a zoom rebuild keeps it
            self.cancel_text_prewarm()
        return self._ensure_object_selection_manager()._clear_object_selection(*args, **kwargs)

    def _arm_interaction_epoch_filter(self, armed: bool) -> None:
        """Install or remove the application-level interaction-epoch filter (idempotent)."""
        if armed == self._interaction_epoch_filter_armed:
            return
        app = QApplication.instance()
        if app is None:
            return
        if armed:
            app.installEventFilter(self._interaction_epoch_filter)
        else:
            app.removeEventFilter(self._interaction_epoch_filter)
        self._interaction_epoch_filter_armed = armed

    def bump_interaction_epoch(self) -> None:
        """Any newer press, mode change, tab/document change or finalize makes a pending
        text-edit press stale (D-A6-9); scroll and zoom do not."""
        self._text_click_generation += 1
        self._pending_text_click = None

    def resolve_pending_text_click(self, page_num: int) -> None:
        """Controller -> View: the page's text index is ready; answer the stored press if it is
        still current (same generation, mode and page) by looking up again."""
        pending = self._pending_text_click
        if pending is None or pending.page_num != int(page_num):
            return
        if pending.generation != self._text_click_generation or pending.mode != self.current_mode:
            self._pending_text_click = None  # stale: never replayed
            return
        if pending.mode == "browse":
            self._pending_text_click = None
            self._ensure_text_selection_manager().resolve_pending_drag(pending)
            return
        if self.text_editor:
            self._pending_text_click = None  # an editor is active: leave its target and input alone
            return
        try:
            info = self.controller.lookup_text_at_point(
                pending.page_num, fitz.Point(pending.x, pending.y), allow_fallback=True
            )
        except Exception as exc:
            logger.error("pending text press lookup failed: %s", exc)
            info = None
        if info is TEXT_LOOKUP_PENDING:
            return  # still waiting
        self._pending_text_click = None
        if info:
            try:
                self._open_editor_from_hit(pending.page_num - 1, info)
            except Exception as exc:
                logger.error(f"開啟編輯框失敗: {exc}")
        else:
            self._offer_ocr_rewrite(pending.page_num - 1, fitz.Point(pending.x, pending.y))

    def _ocr_text_at(self, page_idx: int, doc_point: fitz.Point):
        lookup = getattr(getattr(self, "controller", None), "ocr_text_at", None)
        return lookup(page_idx + 1, doc_point) if callable(lookup) else None

    def _offer_ocr_rewrite(self, page_idx: int, doc_point: fitz.Point) -> bool:
        """An edit-mode press that hit no text of the page: OCR text there opens its dialog, after the press returned."""
        hit = self._ocr_text_at(page_idx, doc_point)
        if hit is None:
            return False
        call_later(self, 0, lambda: self._ask_ocr_rewrite(hit))
        return True

    def _ask_ocr_rewrite(self, hit) -> None:
        """OCR text is invisible and belongs to the scan under it, so it is rewritten in a dialog and never dragged."""
        text, ok = QInputDialog.getText(
            self, "改寫 OCR 文字", "修正辨識結果（畫面不會改變，只影響搜尋與複製）。\n留空會移除這一行。此修改無法用 Ctrl+Z 復原。",
            QLineEdit.Normal, hit.text,
        )
        if ok:
            self.sig_rewrite_ocr_text.emit(hit, text)

    def drop_pending_text_click(self, page_num: int | None = None) -> None:
        """End the index wait, preserving a current browse gesture as a hand drag."""
        pending = self._pending_text_click
        if pending is None or (page_num is not None and pending.page_num != int(page_num)):
            return
        if pending.mode == self.current_mode == "browse" and pending.generation == self._text_click_generation:
            self._ensure_text_selection_manager().pan_pending_drag(pending)
            return
        self._pending_text_click = None

    def _open_editor_from_hit(self, page_idx: int, info) -> None:
        """Open the text editor on a text-edit press's hit (press path and pending replay)."""
        self.editing_font_name = info.font
        self.editing_color = info.color
        self.editing_original_text = info.target_text
        self._editing_page_idx = page_idx
        self._pending_text_info = None
        self._drag_pending = False
        self._drag_active = False
        self._text_edit_drag_state = TextEditDragState.IDLE
        self._drag_start_scene_pos = None
        self._drag_editor_start_pos = None
        self._create_text_editor(
            info.target_bbox,
            info.target_text,
            info.font,
            info.size,
            info.color,
            info.rotation,
            info.target_span_id,
            getattr(info, "target_mode", "run"),
            source_ref=getattr(info, "source_ref", None),
        )

    def _select_object(self, *args, **kwargs):
        return self._ensure_object_selection_manager()._select_object(*args, **kwargs)

    def _rebase_object_selection_to_bboxes(self, *args, **kwargs):
        return self._ensure_object_selection_manager()._rebase_object_selection_to_bboxes(*args, **kwargs)

    def _emit_object_op(self, *args, **kwargs):
        return self._ensure_object_selection_manager()._emit_object_op(*args, **kwargs)

    def _emit_object_op_and_rebase(self, *args, **kwargs):
        return self._ensure_object_selection_manager()._emit_object_op_and_rebase(*args, **kwargs)

    def note_object_op_refused(self, object_ids) -> None:
        """Controller -> View: the move / resize / rotate of these objects was refused
        (D-OBJ-FRAME), so the selection frame must stay on them."""
        self._ensure_object_selection_manager().note_object_op_refused(object_ids)

    def _apply_object_selection_rotation(self, *args, **kwargs):
        return self._ensure_object_selection_manager()._apply_object_selection_rotation(*args, **kwargs)

    def _object_center_scene(self, *args, **kwargs):
        return self._ensure_object_selection_manager()._object_center_scene(*args, **kwargs)

    def _supports_free_rotate(self, *args, **kwargs):
        return self._ensure_object_selection_manager()._supports_free_rotate(*args, **kwargs)

    def _update_object_selection_visuals(self, *args, **kwargs):
        return self._ensure_object_selection_manager()._update_object_selection_visuals(*args, **kwargs)

    def _point_hits_object_resize_handle(self, *args, **kwargs):
        return self._ensure_object_selection_manager()._point_hits_object_resize_handle(*args, **kwargs)

    def _hit_object_resize_handle_index(self, *args, **kwargs):
        return self._ensure_object_selection_manager()._hit_object_resize_handle_index(*args, **kwargs)

    def _point_hits_object_rotate_handle(self, *args, **kwargs):
        return self._ensure_object_selection_manager()._point_hits_object_rotate_handle(*args, **kwargs)

    def _delete_selected_object(self, *args, **kwargs):
        return self._ensure_object_selection_manager()._delete_selected_object(*args, **kwargs)

    def _commit_free_rotation(self, *args, **kwargs):
        return self._ensure_object_selection_manager()._commit_free_rotation(*args, **kwargs)

    def _rotate_selected_object(self, *args, **kwargs):
        return self._ensure_object_selection_manager()._rotate_selected_object(*args, **kwargs)

    def _normalize_object_rotation_angle(self, *args, **kwargs):
        return self._ensure_object_selection_manager()._normalize_object_rotation_angle(*args, **kwargs)

    def _rotate_selected_object_absolute(self, *args, **kwargs):
        return self._ensure_object_selection_manager()._rotate_selected_object_absolute(*args, **kwargs)

    @staticmethod
    def _next_right_angle_rotation(*args, **kwargs):
        return ObjectSelectionManager._next_right_angle_rotation(*args, **kwargs)

    def _rotate_selected_object_to_next_right_angle(self, *args, **kwargs):
        return self._ensure_object_selection_manager()._rotate_selected_object_to_next_right_angle(*args, **kwargs)

    def _add_object_rotation_actions(self, *args, **kwargs):
        return self._ensure_object_selection_manager()._add_object_rotation_actions(*args, **kwargs)

    def _show_object_rotation_menu(self, *args, **kwargs):
        return self._ensure_object_selection_manager()._show_object_rotation_menu(*args, **kwargs)

    # R3.8a: interaction state migrated into the managers; PDFView forwards via the
    # lazy accessors so handlers / context menu / __new__ test doubles keep working.
    # R3.8b (deferred) will lift the handler branches into the managers and drop these.

    @property
    def _selected_object_info(self):
        return self._ensure_object_selection_manager()._selected_object_info
    @_selected_object_info.setter
    def _selected_object_info(self, value):
        self._ensure_object_selection_manager()._selected_object_info = value

    @property
    def _object_selection_rect_item(self):
        return self._ensure_object_selection_manager()._object_selection_rect_item
    @_object_selection_rect_item.setter
    def _object_selection_rect_item(self, value):
        self._ensure_object_selection_manager()._object_selection_rect_item = value

    @property
    def _object_rotate_handle_item(self):
        return self._ensure_object_selection_manager()._object_rotate_handle_item
    @_object_rotate_handle_item.setter
    def _object_rotate_handle_item(self, value):
        self._ensure_object_selection_manager()._object_rotate_handle_item = value

    @property
    def _object_drag_pending(self):
        return self._ensure_object_selection_manager()._object_drag_pending
    @_object_drag_pending.setter
    def _object_drag_pending(self, value):
        self._ensure_object_selection_manager()._object_drag_pending = value

    @property
    def _object_drag_active(self):
        return self._ensure_object_selection_manager()._object_drag_active
    @_object_drag_active.setter
    def _object_drag_active(self, value):
        self._ensure_object_selection_manager()._object_drag_active = value

    @property
    def _object_rotate_pending(self):
        return self._ensure_object_selection_manager()._object_rotate_pending
    @_object_rotate_pending.setter
    def _object_rotate_pending(self, value):
        self._ensure_object_selection_manager()._object_rotate_pending = value

    @property
    def _object_rotate_active(self):
        return self._ensure_object_selection_manager()._object_rotate_active
    @_object_rotate_active.setter
    def _object_rotate_active(self, value):
        self._ensure_object_selection_manager()._object_rotate_active = value

    @property
    def _object_rotate_center_scene(self):
        return self._ensure_object_selection_manager()._object_rotate_center_scene
    @_object_rotate_center_scene.setter
    def _object_rotate_center_scene(self, value):
        self._ensure_object_selection_manager()._object_rotate_center_scene = value

    @property
    def _object_rotate_start_angle(self):
        return self._ensure_object_selection_manager()._object_rotate_start_angle
    @_object_rotate_start_angle.setter
    def _object_rotate_start_angle(self, value):
        self._ensure_object_selection_manager()._object_rotate_start_angle = value

    @property
    def _object_rotate_start_rotation(self):
        return self._ensure_object_selection_manager()._object_rotate_start_rotation
    @_object_rotate_start_rotation.setter
    def _object_rotate_start_rotation(self, value):
        self._ensure_object_selection_manager()._object_rotate_start_rotation = value

    @property
    def _object_rotate_preview_angle(self):
        return self._ensure_object_selection_manager()._object_rotate_preview_angle
    @_object_rotate_preview_angle.setter
    def _object_rotate_preview_angle(self, value):
        self._ensure_object_selection_manager()._object_rotate_preview_angle = value

    @property
    def _object_drag_start_scene_pos(self):
        return self._ensure_object_selection_manager()._object_drag_start_scene_pos
    @_object_drag_start_scene_pos.setter
    def _object_drag_start_scene_pos(self, value):
        self._ensure_object_selection_manager()._object_drag_start_scene_pos = value

    @property
    def _object_drag_start_doc_rect(self):
        return self._ensure_object_selection_manager()._object_drag_start_doc_rect
    @_object_drag_start_doc_rect.setter
    def _object_drag_start_doc_rect(self, value):
        self._ensure_object_selection_manager()._object_drag_start_doc_rect = value

    @property
    def _object_drag_start_doc_rects(self):
        return self._ensure_object_selection_manager()._object_drag_start_doc_rects
    @_object_drag_start_doc_rects.setter
    def _object_drag_start_doc_rects(self, value):
        self._ensure_object_selection_manager()._object_drag_start_doc_rects = value

    @property
    def _object_drag_preview_rect(self):
        return self._ensure_object_selection_manager()._object_drag_preview_rect
    @_object_drag_preview_rect.setter
    def _object_drag_preview_rect(self, value):
        self._ensure_object_selection_manager()._object_drag_preview_rect = value

    @property
    def _object_drag_preview_rects(self):
        return self._ensure_object_selection_manager()._object_drag_preview_rects
    @_object_drag_preview_rects.setter
    def _object_drag_preview_rects(self, value):
        self._ensure_object_selection_manager()._object_drag_preview_rects = value

    @property
    def _object_drag_page_idx(self):
        return self._ensure_object_selection_manager()._object_drag_page_idx
    @_object_drag_page_idx.setter
    def _object_drag_page_idx(self, value):
        self._ensure_object_selection_manager()._object_drag_page_idx = value

    @property
    def _selected_object_infos(self):
        return self._ensure_object_selection_manager()._selected_object_infos
    @_selected_object_infos.setter
    def _selected_object_infos(self, value):
        self._ensure_object_selection_manager()._selected_object_infos = value

    @property
    def _selected_object_page_idx(self):
        return self._ensure_object_selection_manager()._selected_object_page_idx
    @_selected_object_page_idx.setter
    def _selected_object_page_idx(self, value):
        self._ensure_object_selection_manager()._selected_object_page_idx = value

    @property
    def _object_resize_handle_items(self):
        return self._ensure_object_selection_manager()._object_resize_handle_items
    @_object_resize_handle_items.setter
    def _object_resize_handle_items(self, value):
        self._ensure_object_selection_manager()._object_resize_handle_items = value

    @property
    def _object_resize_pending(self):
        return self._ensure_object_selection_manager()._object_resize_pending
    @_object_resize_pending.setter
    def _object_resize_pending(self, value):
        self._ensure_object_selection_manager()._object_resize_pending = value

    @property
    def _object_resize_active(self):
        return self._ensure_object_selection_manager()._object_resize_active
    @_object_resize_active.setter
    def _object_resize_active(self, value):
        self._ensure_object_selection_manager()._object_resize_active = value

    @property
    def _object_resize_start_scene_pos(self):
        return self._ensure_object_selection_manager()._object_resize_start_scene_pos
    @_object_resize_start_scene_pos.setter
    def _object_resize_start_scene_pos(self, value):
        self._ensure_object_selection_manager()._object_resize_start_scene_pos = value

    @property
    def _object_resize_start_doc_rect(self):
        return self._ensure_object_selection_manager()._object_resize_start_doc_rect
    @_object_resize_start_doc_rect.setter
    def _object_resize_start_doc_rect(self, value):
        self._ensure_object_selection_manager()._object_resize_start_doc_rect = value

    @property
    def _object_resize_preview_rect(self):
        return self._ensure_object_selection_manager()._object_resize_preview_rect
    @_object_resize_preview_rect.setter
    def _object_resize_preview_rect(self, value):
        self._ensure_object_selection_manager()._object_resize_preview_rect = value

    @property
    def _object_resize_handle_anchor(self):
        return self._ensure_object_selection_manager()._object_resize_handle_anchor
    @_object_resize_handle_anchor.setter
    def _object_resize_handle_anchor(self, value):
        self._ensure_object_selection_manager()._object_resize_handle_anchor = value

    @property
    def _browse_text_cursor_active(self):
        return self._ensure_text_selection_manager()._browse_text_cursor_active
    @_browse_text_cursor_active.setter
    def _browse_text_cursor_active(self, value):
        self._ensure_text_selection_manager()._browse_text_cursor_active = value

    @property
    def _text_selection_active(self):
        return self._ensure_text_selection_manager()._text_selection_active
    @_text_selection_active.setter
    def _text_selection_active(self, value):
        self._ensure_text_selection_manager()._text_selection_active = value

    @property
    def _text_selection_page_idx(self):
        return self._ensure_text_selection_manager()._text_selection_page_idx
    @_text_selection_page_idx.setter
    def _text_selection_page_idx(self, value):
        self._ensure_text_selection_manager()._text_selection_page_idx = value

    @property
    def _text_selection_start_scene_pos(self):
        return self._ensure_text_selection_manager()._text_selection_start_scene_pos
    @_text_selection_start_scene_pos.setter
    def _text_selection_start_scene_pos(self, value):
        self._ensure_text_selection_manager()._text_selection_start_scene_pos = value

    @property
    def _text_selection_rect_item(self):
        return self._ensure_text_selection_manager()._text_selection_rect_item
    @_text_selection_rect_item.setter
    def _text_selection_rect_item(self, value):
        self._ensure_text_selection_manager()._text_selection_rect_item = value

    @property
    def _text_selection_live_doc_rect(self):
        return self._ensure_text_selection_manager()._text_selection_live_doc_rect
    @_text_selection_live_doc_rect.setter
    def _text_selection_live_doc_rect(self, value):
        self._ensure_text_selection_manager()._text_selection_live_doc_rect = value

    @property
    def _text_selection_live_text(self):
        return self._ensure_text_selection_manager()._text_selection_live_text
    @_text_selection_live_text.setter
    def _text_selection_live_text(self, value):
        self._ensure_text_selection_manager()._text_selection_live_text = value

    @property
    def _text_selection_last_scene_pos(self):
        return self._ensure_text_selection_manager()._text_selection_last_scene_pos
    @_text_selection_last_scene_pos.setter
    def _text_selection_last_scene_pos(self, value):
        self._ensure_text_selection_manager()._text_selection_last_scene_pos = value

    @property
    def _text_selection_start_span_id(self):
        return self._ensure_text_selection_manager()._text_selection_start_span_id
    @_text_selection_start_span_id.setter
    def _text_selection_start_span_id(self, value):
        self._ensure_text_selection_manager()._text_selection_start_span_id = value

    @property
    def _text_selection_start_hit_info(self):
        return self._ensure_text_selection_manager()._text_selection_start_hit_info
    @_text_selection_start_hit_info.setter
    def _text_selection_start_hit_info(self, value):
        self._ensure_text_selection_manager()._text_selection_start_hit_info = value

    @property
    def _selected_text_rect_doc(self):
        return self._ensure_text_selection_manager()._selected_text_rect_doc
    @_selected_text_rect_doc.setter
    def _selected_text_rect_doc(self, value):
        self._ensure_text_selection_manager()._selected_text_rect_doc = value

    @property
    def _selected_text_page_idx(self):
        return self._ensure_text_selection_manager()._selected_text_page_idx
    @_selected_text_page_idx.setter
    def _selected_text_page_idx(self, value):
        self._ensure_text_selection_manager()._selected_text_page_idx = value

    @property
    def _selected_text_cached(self):
        return self._ensure_text_selection_manager()._selected_text_cached
    @_selected_text_cached.setter
    def _selected_text_cached(self, value):
        self._ensure_text_selection_manager()._selected_text_cached = value

    @property
    def _selected_text_hit_info(self):
        return self._ensure_text_selection_manager()._selected_text_hit_info
    @_selected_text_hit_info.setter
    def _selected_text_hit_info(self, value):
        self._ensure_text_selection_manager()._selected_text_hit_info = value

    @property
    def _selected_text_from_drag(self):
        return self._ensure_text_selection_manager()._selected_text_from_drag
    @_selected_text_from_drag.setter
    def _selected_text_from_drag(self, value):
        self._ensure_text_selection_manager()._selected_text_from_drag = value

    @property
    def _text_selection_start_doc_point(self):
        return self._ensure_text_selection_manager()._text_selection_start_doc_point
    @_text_selection_start_doc_point.setter
    def _text_selection_start_doc_point(self, value):
        self._ensure_text_selection_manager()._text_selection_start_doc_point = value

    @property
    def _text_selection_extra_rect_items(self):
        return self._ensure_text_selection_manager()._text_selection_extra_rect_items
    @_text_selection_extra_rect_items.setter
    def _text_selection_extra_rect_items(self, value):
        self._ensure_text_selection_manager()._text_selection_extra_rect_items = value

    def _ensure_vector_selection_manager(self) -> VectorSelectionManager:
        mgr = getattr(self, "_vector_sel_mgr", None)
        if mgr is None:
            mgr = VectorSelectionManager(self)
            self._vector_sel_mgr = mgr
        return mgr

    def show_vector_selection(
        self, page_num: int, token: int, bbox, count: int, supports_delete: bool, movable=None,
    ) -> None:
        """The controller's answer to a vector click: what is selected now (visual page coordinates).  ``movable``
        (a ``VectorGeometry``) is the part a drag moves; ``None`` = the selection cannot be dragged."""
        self._ensure_vector_selection_manager().set_selection(page_num, token, bbox, count, supports_delete, movable)

    def clear_vector_selection(self) -> None:
        self._ensure_vector_selection_manager().clear()

    def _ensure_object_selection_manager(self) -> ObjectSelectionManager:
        mgr = getattr(self, "_obj_sel_mgr", None)
        if mgr is None:
            mgr = ObjectSelectionManager(self)
            self._obj_sel_mgr = mgr
        return mgr

    def _clamp_editor_pos_to_page(self, x: float, y: float, page_idx: int):
        """將編輯框（依旋轉後的視覺外框）限制在指定頁面的邊界內；x, y 為 proxy pos，回傳夾限後的 (x, y)。"""
        rs = self._render_scale if self._render_scale > 0 else 1.0
        try:
            page_rect = self.controller.get_page_rect(page_idx)
            page_w_scene = page_rect.width * rs
            page_h_scene = page_rect.height * rs
        except Exception:
            page_w_scene = 595 * rs
            page_h_scene = 842 * rs

        page_x0 = self._page_scene_x(page_idx)
        page_y0 = self._page_scene_y(page_idx)
        page_x1 = page_x0 + page_w_scene
        page_y1 = page_y0 + page_h_scene

        # 取得編輯框的視覺尺寸（若尚未建立則用預設值）
        if self.text_editor:
            w = self.text_editor.widget().width()
            h = self.text_editor.widget().height()
            rotation = int(getattr(self, "_editing_rotation", 0)) % 360
        else:
            w, h, rotation = 100.0, 30.0, 0
        # ``pos`` is a CORNER of the rotated box, not its top-left (round 7 / ROT):
        # clamp the rotated visual box, expressed relative to pos.
        left, top, right, bottom = _proxy_visual_extent(rotation, w, h)
        # R7-INT-2: hold the SOURCE SPAN inside the page, not the minimum-width padding (0/180
        # pad the visual right side).  Clamping the padded box shoved a short run near the right
        # edge left on the first move and made its open spot unreachable (B1 never restored).
        if self.text_editor:
            right -= float(getattr(self, "_editing_min_width_pad_px", 0) or 0)
            # R3-INT-1: and the paragraph box's excess height, which hangs below the span at 0/180
            # (``bottom`` is the visual bottom at both: 180 puts ``pos`` there).
            bottom -= float(getattr(self, "_editing_height_pad_px", 0) or 0)
        min_x, max_x = page_x0 - left, page_x1 - right
        min_y, max_y = page_y0 - top, page_y1 - bottom
        # R7-DEG-1: the allowed region is the page UNION the open spot.  A span's own bbox comes
        # from font ascender/descender metrics and is never clipped to the page, so a line near an
        # edge opens with its box already past it; clamping to the page alone pulled it back on the
        # first move (even a horizontal one) and made the open spot unreachable (B1 never restored).
        open_pos = getattr(self, "_editing_open_proxy_pos", None)
        if (
            open_pos is not None
            and self.text_editor
            and page_idx == getattr(self, "_editing_origin_page_idx", -1)
        ):
            min_x, max_x = min(min_x, open_pos.x()), max(max_x, open_pos.x())
            min_y, max_y = min(min_y, open_pos.y()), max(max_y, open_pos.y())
        clamped_x = max(min_x, min(x, max_x))
        clamped_y = max(min_y, min(y, max_y))
        return clamped_x, clamped_y

    def _draw_all_block_outlines(self, *args) -> None:
        """Draw persistent dim outlines around text blocks on visible pages."""
        self._clear_all_block_outlines()
        model = getattr(getattr(self, "controller", None), "model", None)
        if model is None or not getattr(model, "doc", None):
            return
        self.cancel_text_prewarm()  # every pass (also a mode exit) ends the older chain
        if getattr(self, "current_mode", "browse") != "edit_text":
            return
        try:
            start_page, end_page = self.visible_page_range(prefetch=0)
        except Exception:
            return
        if start_page > end_page:
            return
        # This pass (edit-mode entry / debounced viewport change) is where the visible pages' text
        # index gets built -- in ITS OWN event, never the first hover's (critique step 12).
        # A6.6: one page per event-loop slot for run AND paragraph mode, never a blocking ensure or
        # a lookup of every visible page at once: a child-routed page only gets a background job
        # (request_page_index), an inline one builds in its own slot, and paragraph outlines are
        # drawn page by page as each page is ready.  A prewarm that ends without an index (the
        # child failed, no headroom) has no click owner and is NOT retried: the page stays
        # non-clean until a gesture requests it (failed keys make that gesture build inline).
        self._prewarm_stamp = self._prewarm_stamp_now()
        self._prewarm_step(
            self._prewarm_generation, list(range(int(start_page), int(end_page) + 1)), first=True
        )

    def cancel_text_prewarm(self) -> None:
        """End the queued prewarm chain and any queued ready-redraw (tab/document change, zoom or
        scene rebuild, mode exit, a newer pass)."""
        self._prewarm_generation = getattr(self, "_prewarm_generation", 0) + 1

    def _prewarm_stamp_now(self) -> tuple:
        model = getattr(getattr(self, "controller", None), "model", None)
        return (id(getattr(model, "doc", None)), getattr(model, "handle_generation", None))

    def _draw_page_outlines(self, page_idx: int, mode: str) -> None:
        """Paragraph-mode outlines of ONE ready page (run mode draws none)."""
        if mode != "paragraph":
            return
        outline_pen = QPen(QColor(147, 197, 253, 170), 1)
        outline_pen.setStyle(Qt.DashLine)
        outline_brush = QBrush(Qt.NoBrush)
        try:
            candidates = self.controller.lookup_text_targets(page_idx, mode, blocks_fallback=True)
        except Exception:
            return
        if candidates is TEXT_LOOKUP_PENDING:
            return  # status only: this page draws no outlines while its text is analysed
        for idx, item in enumerate(candidates):
            rect = getattr(item, "bbox", None) or getattr(item, "rect", None)
            if rect is None:
                continue
            scene_rect = self._doc_rect_to_scene_rect(page_idx, fitz.Rect(rect))
            outline_item = self.scene.addRect(scene_rect, outline_pen, outline_brush)
            outline_item.setZValue(6)
            self._block_outline_items[(int(page_idx), int(idx))] = outline_item

    def _prewarm_step(self, generation: int, pages: list[int], first: bool = False) -> None:
        """Ask for the next visible page's text index (paragraph mode: and draw it once ready),
        then chain the rest in the next slot.  A newer pass, a mode change, another tab/document
        handle or a page that left the viewport ends or skips the work."""
        if (
            generation != getattr(self, "_prewarm_generation", 0)
            or getattr(self, "current_mode", "") != "edit_text"
            or getattr(self, "_prewarm_stamp", None) != self._prewarm_stamp_now()
        ):
            return
        if not first and pages:
            page_idx = pages.pop(0)
            try:
                start_page, end_page = self.visible_page_range(prefetch=0)
                if int(start_page) <= page_idx <= int(end_page):
                    ready = self.controller.request_page_index(page_idx + 1)
                    mode = getattr(self.controller.model, "text_target_mode", "run")
                    if ready and mode == "paragraph" and not any(k[0] == page_idx for k in self._block_outline_items):
                        self._draw_page_outlines(page_idx, mode)
            except Exception:
                logger.debug("prewarm of page %s failed", page_idx + 1)
        if pages:
            call_later(self, 0, lambda g=generation, p=pages: self._prewarm_step(g, p))

    def on_text_index_ready(self, page_num: int) -> None:
        """Controller -> View: a page's text index was installed; a visible page's outlines are
        redrawn from it, ONE redraw per event-loop slot however many pages become ready in it.
        Only Edit Text draws edit outlines: a late ready in Browse changes nothing."""
        if getattr(self, "current_mode", "browse") != "edit_text":
            return
        try:
            start_page, end_page = self.visible_page_range(prefetch=0)
        except Exception:
            return
        if not int(start_page) <= int(page_num) - 1 <= int(end_page):
            return
        if getattr(self, "_ready_redraw_queued", False):
            return
        self._ready_redraw_queued = True
        call_later(self, 0, self._flush_ready_redraw)

    def _flush_ready_redraw(self) -> None:
        self._ready_redraw_queued = False
        if getattr(self, "current_mode", "browse") == "edit_text":
            self._draw_all_block_outlines()

    def _clear_all_block_outlines(self) -> None:
        """Remove all persistent block outline items from the scene."""
        for item in self._block_outline_items.values():
            try:
                self.scene.removeItem(item)
            except Exception:
                pass
        self._block_outline_items.clear()
        self._hover_hidden_outline_key = None

    def _schedule_outline_redraw(self, *args) -> None:
        """Debounce outline redraws driven by scroll/zoom signals (80 ms collapse window).  The
        queued prewarm slots of the old viewport end now, not at the redraw."""
        self.cancel_text_prewarm()
        self._outline_redraw_timer.start(80)

    def _update_hover_highlight(self, scene_pos: QPointF) -> None:
        """查詢滑鼠下方的文字塊，以半透明藍框標示可點擊範圍。"""
        try:
            if not hasattr(self, 'controller') or not self.controller.model.doc:
                self._clear_hover_highlight()
                return
            page_idx, doc_point = self._scene_pos_to_page_and_doc_point(scene_pos)
            info = self.controller.lookup_text_at_point(page_idx + 1, doc_point, replay=False)
            if info is not TEXT_LOOKUP_PENDING and info:
                doc_rect: fitz.Rect = info.target_bbox
                scene_rect = self._doc_rect_to_scene_rect(page_idx, doc_rect)
                pen = QPen(QColor(30, 120, 255, 200), 2)
                brush = QBrush(QColor(30, 120, 255, 35))
                if self._hover_highlight_item is None:
                    self._hover_highlight_item = self.scene.addRect(scene_rect, pen, brush)
                    self._hover_highlight_item.setZValue(10)   # 浮在頁面圖像上方
                else:
                    self._hover_highlight_item.setRect(scene_rect)
                    self._hover_highlight_item.setPen(pen)
                    self._hover_highlight_item.setBrush(brush)
                # IBeam cursor signals the block is editable (guard: don't override drag cursor)
                if self.current_mode == 'edit_text' and self._text_edit_drag_state == TextEditDragState.IDLE:
                    self.graphics_view.viewport().setCursor(Qt.IBeamCursor)
                # Keep block outline visibility stable while hovering in text-edit mode.
                # Hiding/restoring outlines introduces subtle first-frame pixel jumps.
            else:
                self._clear_hover_highlight()
                if self.current_mode == 'edit_text' and self._text_edit_drag_state == TextEditDragState.IDLE:
                    self.graphics_view.viewport().setCursor(Qt.ArrowCursor)
        except Exception as e:
            logger.debug(f"hover highlight update failed: {e}")
            self._clear_hover_highlight()

    def _clear_hover_highlight(self) -> None:
        """移除 hover 高亮框並重置節流快取。"""
        if self._hover_highlight_item is not None:
            try:
                if self._hover_highlight_item.scene():
                    self.scene.removeItem(self._hover_highlight_item)
            except Exception:
                pass
            self._hover_highlight_item = None
        self._last_hover_scene_pos = None
        # Restore any dim outline hidden by hover
        if self._hover_hidden_outline_key is not None:
            prev = self._block_outline_items.get(self._hover_hidden_outline_key)
            if prev is not None:
                try:
                    prev.setVisible(True)
                except Exception:
                    pass
            self._hover_hidden_outline_key = None

    def _detach_text_editor_before_scene_clear(self) -> None:
        """UI step 9: an editor that survives the finalize above is only ever
        one whose commit is being applied right now (the success path's
        synchronous show_page re-entered here while the finalize guard is
        set).  That finalize still owns the editor and tears it down after the
        result: take the proxy and its overlay items out of the scene so
        scene.clear() does not delete them under it."""
        if not self.text_editor:
            return
        for item in (
            self.text_editor,
            getattr(self, "_text_editor_mask_item", None),
            getattr(self, "_text_editor_origin_mask_item", None),
            getattr(self, "_text_editor_focus_border_item", None),
        ):
            try:
                if item is not None and item.scene() is self.scene:
                    self.scene.removeItem(item)
            except RuntimeError:
                logger.debug("inline editor item already deleted")

    def _on_current_page_switched(self) -> None:
        """UI step 9 (plan section 3): a page switch that keeps the inline
        editor open invalidates its token and re-requests the preview, so a
        token verified before the switch can never be applied after it.
        Skipped while a finalize runs (its own success ``show_page``)."""
        if self.text_editor and not self._finalizing_text_edit:
            self._invalidate_editor_plan_preview(regenerate=True)
        if getattr(self, "current_mode", "browse") == "edit_text":
            # A page jump (``show_page`` -> ``scroll_to_page`` without the
            # viewport signal) must still run the debounced outline pass,
            # which in run mode prewarms the new page's text index in its
            # own event (critique step 12) instead of on the first hover.
            self._schedule_outline_redraw()

    def invalidate_text_edit_plan_preview(self) -> None:
        """UI step 9: the Controller reports a document mutation (undo/redo,
        any other edit) while the inline editor is open.  The token belongs
        to the old document state: drop it and request a fresh preview.
        No-op while a finalize runs (its own commit is that mutation)."""
        if self.text_editor and not self._finalizing_text_edit:
            self._invalidate_editor_plan_preview(regenerate=True, keep_refusal=True)

    def finalize_text_edit_before_session_change(self):
        """UI step 9: finalize the inline editor against the CURRENT (still
        active) document session before the Controller changes it: a
        verified edit commits there, anything else is discarded with a
        visible warning.  Returns the finalize result (None: no editor)."""
        if not self.text_editor:
            return None
        return self._finalize_text_edit(TextEditFinalizeReason.SESSION_SWITCH)

    def _invalidate_editor_plan_preview(
        self, *, regenerate: bool, keep_refusal: bool = False
    ) -> None:
        """A drag changed what the plan preview is a preview of (step 6).
        ``keep_refusal``: the INPUT is unchanged (a document-change
        invalidate, e.g. a save), so a refusal it already has still stands."""
        widget_of = getattr(getattr(self, "text_editor", None), "widget", None)
        widget = widget_of() if callable(widget_of) else None
        invalidate = getattr(widget, "invalidate_plan_preview", None)
        if callable(invalidate):
            if keep_refusal:
                invalidate(regenerate=regenerate, keep_refusal=True)
            else:
                invalidate(regenerate=regenerate)

    def _mouse_release(self, event):
        if getattr(self, "_autopan_active", False):
            event.accept()
            return
        if self.current_mode == "vector" and self._ensure_vector_selection_manager().handle_release(event):
            return
        if event.button() == Qt.LeftButton and getattr(self, "_note_marker_drag_state", None) is not None:
            annotation, start_scene, start_doc = self._note_marker_drag_state
            self._note_marker_drag_state = None
            end_scene = self._event_scene_pos(event)
            if (end_scene - start_scene).manhattanLength() >= 4.0:
                page_idx, end_doc = self._scene_pos_to_page_and_doc_point(end_scene)
                if page_idx == int(annotation["page_num"]):
                    rect = fitz.Rect(annotation["rect"])
                    moved = fitz.Rect(
                        rect.x0 + end_doc.x - start_doc.x,
                        rect.y0 + end_doc.y - start_doc.y,
                        rect.x1 + end_doc.x - start_doc.x,
                        rect.y1 + end_doc.y - start_doc.y,
                    )
                    self.sig_move_annotation.emit(
                        page_idx,
                        int(annotation["xref"]),
                        moved,
                    )
            event.accept()
            return
        # ── 拖曳移動文字框的放開處理 ──
        if self.current_mode in ("objects", "text_edit") and event.button() == Qt.LeftButton:
            if getattr(self, "_object_resize_pending", False):
                preview = getattr(self, "_object_resize_preview_rect", None)
                start_rect = getattr(self, "_object_resize_start_doc_rect", None)
                self._object_resize_pending = False
                active = bool(getattr(self, "_object_resize_active", False))
                self._object_resize_active = False
                if active and preview is not None and start_rect is not None and self._selected_object_info is not None:
                    self._emit_object_op_and_rebase(
                        self.sig_resize_object,
                        ResizeObjectRequest(
                            object_id=self._selected_object_info.object_id,
                            object_kind=self._selected_object_info.object_kind,
                            page_num=self._selected_object_info.page_num,
                            destination_rect=fitz.Rect(preview),
                        ),
                        {str(self._selected_object_info.object_id): fitz.Rect(preview)},
                    )
                event.accept()
                return
            if getattr(self, "_object_rotate_pending", False):
                was_drag = bool(getattr(self, "_object_rotate_active", False))
                self._object_rotate_pending = False
                self._object_rotate_active = False
                self._object_drag_pending = False
                if self._selected_object_info is not None:
                    if was_drag:
                        self._commit_free_rotation()
                    else:
                        self._rotate_selected_object_to_next_right_angle()
                event.accept()
                return

            preview_rects = getattr(self, "_object_drag_preview_rects", None)
            if getattr(self, "_object_drag_active", False) and preview_rects:
                self._object_drag_active = False
                self._object_drag_pending = False
                infos = getattr(self, "_selected_object_infos", None) or {}
                moves: list[MoveObjectRequest] = []
                for object_id, preview in preview_rects.items():
                    info = infos.get(object_id)
                    if info is None or not getattr(info, "supports_move", False):
                        continue
                    moves.append(
                        MoveObjectRequest(
                            object_id=info.object_id,
                            object_kind=info.object_kind,
                            source_page=info.page_num,
                            destination_page=info.page_num,
                            destination_rect=fitz.Rect(preview),
                        )
                    )
                if moves:
                    self._emit_object_op_and_rebase(
                        self.sig_move_object, BatchMoveObjectsRequest(moves=moves), preview_rects
                    )
                self._object_drag_preview_rects = None
                event.accept()
                return

            if getattr(self, "_object_drag_active", False) and self._object_drag_preview_rect is not None and self._selected_object_info is not None:
                preview = fitz.Rect(self._object_drag_preview_rect)
                start_rect = fitz.Rect(self._object_drag_start_doc_rect)
                self._object_drag_active = False
                self._object_drag_pending = False
                if any(abs(a - b) > 0.5 for a, b in zip(preview, start_rect)):
                    request = MoveObjectRequest(
                        object_id=self._selected_object_info.object_id,
                        object_kind=self._selected_object_info.object_kind,
                        source_page=self._selected_object_info.page_num,
                        destination_page=self._selected_object_info.page_num,
                        destination_rect=preview,
                    )
                    self._emit_object_op_and_rebase(
                        self.sig_move_object,
                        request,
                        {str(self._selected_object_info.object_id): preview},
                    )
                event.accept()
                return

            if getattr(self, "_object_drag_pending", False):
                self._object_drag_pending = False
                event.accept()
                return

        if self.current_mode == 'browse' and event.button() == Qt.LeftButton and self._selected_object_info is not None:
            if self._object_rotate_pending:
                self._object_rotate_pending = False
                self._object_drag_pending = False
                self._rotate_selected_object_to_next_right_angle()
                event.accept()
                return
            if self._object_drag_active and self._object_drag_preview_rect is not None:
                preview = fitz.Rect(self._object_drag_preview_rect)
                start_rect = fitz.Rect(self._object_drag_start_doc_rect)
                self._object_drag_active = False
                self._object_drag_pending = False
                if any(abs(a - b) > 0.5 for a, b in zip(preview, start_rect)):
                    request = MoveObjectRequest(
                        object_id=self._selected_object_info.object_id,
                        object_kind=self._selected_object_info.object_kind,
                        source_page=self._selected_object_info.page_num,
                        destination_page=self._selected_object_info.page_num,
                        destination_rect=preview,
                    )
                    self._emit_object_op_and_rebase(
                        self.sig_move_object,
                        request,
                        {str(self._selected_object_info.object_id): preview},
                    )
                else:
                    self._update_object_selection_visuals()
                event.accept()
                return
            if self._object_drag_pending:
                self._object_drag_pending = False
                event.accept()
                return
        if self.current_mode == 'browse' and event.button() == Qt.LeftButton and self._text_selection_active:
            scene_pos = self._event_scene_pos(event)
            self._finalize_text_selection(scene_pos)
            event.accept()
            return
        if (
            self.current_mode == 'browse'
            and event.button() == Qt.LeftButton
            and self._pending_text_click is not None
            and self._ensure_text_selection_manager().follow_pending_drag(event, self._event_scene_pos(event))
        ):
            event.accept()
            return

        if self.current_mode in ('edit_text', 'add_text') and event.button() == Qt.LeftButton:
            scene_pos = self._event_scene_pos(event)

            if getattr(self, "_text_edit_drag_state", TextEditDragState.IDLE) == TextEditDragState.SELECTING:
                # End of a caret/selection gesture: the selection stays as the last move
                # left it.  editing_rect is untouched and the preview is not invalidated.
                self._text_edit_drag_state = TextEditDragState.IDLE
                event.accept()
                return

            if self._drag_pending:
                self._drag_pending = False
                self._text_edit_drag_state = TextEditDragState.IDLE
                if self.text_editor:
                    # 已開啟編輯框（點的是框內）→ 定位游標
                    editor = self.text_editor.widget()
                    local_pt = self.text_editor.mapFromScene(scene_pos).toPoint()
                    cursor = editor.cursorForPosition(local_pt)
                    editor.setTextCursor(cursor)
                    editor.setFocus()
                elif self._pending_text_info:
                    # 無編輯框（點的是新文字塊）→ 開啟編輯框
                    try:
                        self._create_text_editor(*self._pending_text_info)
                    except Exception as e:
                        logger.error(f"開啟編輯框失敗: {e}")
                    self._pending_text_info = None
                return

            if self._drag_active:
                self._finish_editor_drag()
                return

        markup_modes = ('highlight', 'markup_line')
        if (
            event.button() != Qt.LeftButton
            or not self.drawing_start
            or self.current_mode not in ('rect', *markup_modes)
        ):
            QGraphicsView.mouseReleaseEvent(self.graphics_view, event)
            return

        end_pos = self._event_scene_pos(event)

        if self.current_mode in markup_modes:
            page_idx = getattr(self, "_drawing_page_idx", None)
            if page_idx is None:
                cy = (self.drawing_start.y() + end_pos.y()) / 2
                page_idx = self._scene_y_to_page_index(cy) if (self.continuous_pages and self.page_y_positions) else self.current_page
            # Anchor to the page the drag *started* on (like 'rect' mode) rather
            # than recomputing from the drag rect's center every time — a drag
            # that drifted past the page boundary would otherwise commit (and
            # then show_page()-recenter) to a different page than the one being
            # drawn on, which manual testing saw as the page "jumping".
            end_pos = self._clamp_scene_point_to_page(end_pos, page_idx)
            rect = QRectF(self.drawing_start, end_pos).normalized()
            fitz_rect = self._scene_rect_to_doc_rect(rect, page_idx)
            if fitz_rect is None:
                self.drawing_start = None
                QGraphicsView.mouseReleaseEvent(self.graphics_view, event)
                return
            if self.current_mode == 'highlight':
                color = self.highlight_color.getRgbF()
                signal = self.sig_add_highlight
            else:
                style = self.markup_line_style
                color = self._markup_line_current_color().getRgbF()
                signal = self.sig_add_underline if style == 'underline' else self.sig_add_strikeout
            signal.emit(page_idx + 1, fitz_rect, color)
        elif self.current_mode == 'rect':
            page_idx = getattr(self, "_drawing_page_idx", None)
            if page_idx is None:
                cy = (self.drawing_start.y() + end_pos.y()) / 2
                page_idx = self._scene_y_to_page_index(cy) if (self.continuous_pages and self.page_y_positions) else self.current_page
            end_pos = self._clamp_scene_point_to_page(end_pos, page_idx)
            rect = QRectF(self.drawing_start, end_pos).normalized()
            fitz_rect = self._scene_rect_to_doc_rect(rect, page_idx)
            if fitz_rect is not None:
                stroke, fill, border_width = self._rect_appearance()
                self.sig_add_rect.emit(
                    page_idx + 1,
                    fitz_rect,
                    stroke,
                    fill,
                    border_width,
                )

        self.drawing_start = None
        self._clear_rect_preview()
        QGraphicsView.mouseReleaseEvent(self.graphics_view, event)

    def _create_text_editor(
        self,
        rect: fitz.Rect,
        text: str,
        font_name: str,
        font_size: float,
        color: tuple = (0, 0, 0),
        rotation: int = 0,
        target_span_id: str | None = None,
        target_mode: str = "run",
        editor_intent: str = "edit_existing",
        cluster_span_ids: list[str] | None = None,
        source_ref: object | None = None,
    ):
        """建立文字編輯框，設定寬度與換行以預覽渲染後的排版（與 PDF insert_htmlbox 一致）。"""
        self.bump_interaction_epoch()  # an editor opening ends any held press
        self._ensure_text_edit_manager().create_text_editor(
            rect=rect,
            text=text,
            font_name=font_name,
            font_size=font_size,
            color=color,
            rotation=rotation,
            target_span_id=target_span_id,
            target_mode=target_mode,
            editor_intent=editor_intent,
            cluster_span_ids=cluster_span_ids,
            source_ref=source_ref,
        )
        # Keep outline visibility stable on editor-open to prevent first-frame
        # visual jumps in click-to-edit transition.

    def _pdf_font_to_qt(self, font_name: str) -> str:
        """將 PDF 字型名稱映射為 Qt 可用字型，使預覽與渲染外觀相近。"""
        low = (font_name or "").strip().lower()
        if low in {"microsoft jhenghei", "microsoftjhengheiregular", "msjh"}:
            return "Microsoft JhengHei"
        if low in {"pmingliu", "mingliu"}:
            return "PMingLiU"
        if low in {"dfkai-sb", "dfkaishu-sb-estd-bf", "kaiu"}:
            return "DFKai-SB"
        if low in {"china-ts", "china-t"}:
            return "PMingLiU"
        if low in {"cjk", "china-ss", "china-s"}:
            return "Microsoft JhengHei"
        if low.startswith("cour"):
            return "Courier New"
        if low in {"times", "tiro", "tib", "tiit", "tibo"}:
            return "Times New Roman"
        if low in {"helv", "hebo", "heit"}:
            return "Arial"
        return font_name or "Arial"

    def _set_text_font_by_pdf(self, font_name: str) -> None:
        pdf_font = self._qt_font_to_pdf(font_name)
        idx = self.text_font.findData(pdf_font)
        if idx < 0:
            idx = 0
        self.text_font.blockSignals(True)
        self.text_font.setCurrentIndex(idx)
        self.text_font.blockSignals(False)

    def _qt_font_to_pdf(self, family: str) -> str:
        low = (family or "").strip().lower()
        if low in {"microsoft jhenghei", "microsoftjhenghei", "microsoftjhengheiregular", "msjh"}:
            return "microsoft jhenghei"
        if low in {"pmingliu", "mingliu"}:
            return "pmingliu"
        if low in {"dfkai-sb", "dfkai", "dfkaishu-sb-estd-bf", "kaiu"}:
            return "dfkai-sb"
        if low in {"helv", "hebo", "heit"}:
            return "helv"
        if low in {"cour", "cour-b", "cour-i", "cour-bi"}:
            return "cour"
        if low in {"tiro", "tib", "tiit", "tibo", "times"}:
            return "tiro"
        if low in {"china-ts", "china-t"}:
            return "china-ts"
        if low in {"china-ss", "china-s"}:
            return "china-ss"
        if low in {"cjk"}:
            return "cjk"
        if any(k in low for k in ("pmingliu", "mingliu", "songti", "simsun", "source han serif", "noto serif cjk")):
            return "china-ts"
        if any(k in low for k in ("jhenghei", "yahei", "pingfang", "heiti", "source han sans", "noto sans cjk")):
            return "china-ss"
        if "cjk" in low:
            return "cjk"
        if "courier" in low or "mono" in low:
            return "cour"
        if "serif" in low:
            if any(k in low for k in ("cjk", "han", "song", "ming", "pming", "simsun", "songti")):
                return "china-ts"
            return "tiro"
        if "sans" in low:
            if any(k in low for k in ("cjk", "han", "hei", "jhenghei", "yahei", "pingfang", "noto", "source han")):
                return "china-ss"
            return "helv"
        if "times" in low:
            return "tiro"
        return "helv"

    def _on_edit_font_family_changed(self, *_):
        self._ensure_text_edit_manager().on_edit_font_family_changed(*_)

    def _remember_text_size_value(self, size_str: str) -> None:
        size = _parse_font_size_str(size_str)
        if size is None or not math.isfinite(size) or not 1.0 <= size <= 999.9:
            return
        self._last_valid_text_size_text = str(size_str).strip()

    def _on_text_size_preset_changed(self, index: int) -> None:
        if index < 0 or self._text_size_input_dirty:
            return
        self._remember_text_size_value(self.text_size.itemText(index))

    def _on_text_size_input_edited(self, _text: str) -> None:
        self._text_size_input_dirty = True

    def _commit_text_size_input(self) -> bool:
        if not self._text_size_input_dirty:
            return True
        size_text = self.text_size.currentText().strip()
        if _validated_font_size_input(size_text) is None:
            self.text_size.setEditText(self._last_valid_text_size_text)
            self._text_size_input_dirty = False
            return False
        self.text_size.setEditText(size_text)
        self._text_size_input_dirty = False
        self._remember_text_size_value(size_text)
        self._on_edit_font_size_changed(size_text)
        return True

    def _on_edit_font_size_changed(self, size_str: str):
        """編輯中變更字級時，更新編輯框字型以即時預覽。"""
        if self._text_size_input_dirty:
            return
        self._remember_text_size_value(size_str)
        self._ensure_text_edit_manager().on_edit_font_size_changed(size_str)

    def apply_text_edit_plan_preview(
        self,
        *,
        session_key: str,
        generation: int,
        image,
        plan_token: str | None,
        reject_reason: str | None,
        fit_box: bool = False,
        shift_token: str | None = None,
    ) -> None:
        """Route a plan-backed preview raster to the live inline editor.

        Results for a session other than the live editor's are dropped;
        a rejected candidate leaves the CSS preview in charge (which never
        claims exactness) and clears the plan token.
        """
        editor = self.text_editor.widget() if self.text_editor else None
        if editor is None:
            return
        if getattr(editor, "plan_preview_session_key", None) != session_key:
            return
        if image is not None and hasattr(editor, "apply_plan_preview"):
            accepted = editor.apply_plan_preview(generation, image, plan_token)
            if accepted and fit_box:
                self._ensure_text_edit_manager().fit_editor_to_raster(image.height())
        elif reject_reason is not None:
            logger.debug("plan preview unavailable: %s", reject_reason)
            # UI step 10: the refusal is shown (and may offer the rebuild)
            # only while this generation is the editor's current one.
            set_state = getattr(editor, "set_plan_preview_state", None)
            if callable(set_state):
                set_state(generation, reject_reason)
                offer = getattr(editor, "offer_shift", None)
                if shift_token is not None and callable(offer):
                    offer(generation, shift_token)
        self._sync_text_apply_enabled()

    def _finalize_text_edit(
        self,
        reason: TextEditFinalizeReason = TextEditFinalizeReason.CLICK_AWAY,
    ) -> TextEditFinalizeResult | None:
        self.bump_interaction_epoch()
        return self._ensure_text_edit_manager().finalize_text_edit(reason)

    def _finalize_text_edit_impl(
        self,
        reason: TextEditFinalizeReason = TextEditFinalizeReason.CLICK_AWAY,
    ) -> TextEditFinalizeResult:
        return self._ensure_text_edit_manager().finalize_text_edit_impl(reason)

    def _show_context_menu_manual(self, pos: QPoint) -> None:
        self._autopan_manual_menu = True
        try:
            self._show_context_menu(pos)
        finally:
            self._autopan_manual_menu = False

    def _resolve_menu_hits(self, pos):
        """``(object_hit, text_hit)`` of a right-click, from the controller's one-input resolver
        (D-A6-7); a controller without it (a test double) answers through the two per-hit
        resolvers.  Shapes as :meth:`_resolve_object_info_for_context_menu_pos` and
        :meth:`_resolve_text_info_for_context_menu_pos` (``"pending"``, ``(page_idx, info)``, None)."""
        resolve = getattr(getattr(self, "controller", None), "resolve_menu_hits", None)
        graphics_view = getattr(self, "graphics_view", None)
        if not callable(resolve) or graphics_view is None:
            return (
                self._resolve_object_info_for_context_menu_pos(pos),
                self._resolve_text_info_for_context_menu_pos(pos),
            )
        if self.current_mode not in ("browse", "objects", "edit_text", "text_edit"):
            return None, None
        try:
            page_idx, doc_point = self._scene_pos_to_page_and_doc_point(graphics_view.mapToScene(pos))
            object_info, text_info = resolve(page_idx + 1, doc_point, self.current_mode)
        except Exception:
            return None, None
        return (
            self._ensure_object_selection_manager()._menu_object_hit(page_idx, object_info),
            self._ensure_text_selection_manager()._menu_text_hit(page_idx, text_info),
        )

    def _show_context_menu(self, pos):
        if getattr(self, "_autopan_suppress_next_context_menu", False) and not getattr(self, "_autopan_manual_menu", False):
            self._autopan_suppress_next_context_menu = False
            return
        if self.current_mode == "vector":
            self._ensure_vector_selection_manager().show_menu(pos)
            return
        menu = QMenu()
        object_hit, text_hit = self._resolve_menu_hits(pos)

        selected_text_cached = getattr(self, "_selected_text_cached", "")
        selected_text_rect_doc = getattr(self, "_selected_text_rect_doc", None)
        if self.current_mode == 'browse' and (selected_text_cached or selected_text_rect_doc is not None):
            menu.addAction("Copy Selected Text", self._copy_selected_text_to_clipboard)
        if self.current_mode in ("browse", "objects", "edit_text", "text_edit"):
            if object_hit == "pending":
                # H14: the page's table analysis is still running; no selection, no reopen.
                # D6: a pending spot offers no object actions at all, not even for an older
                # selection elsewhere (they would act on an object the user is not pointing
                # at); that selection itself is left untouched.
                menu.addAction("正在分析此頁物件…").setEnabled(False)
                menu.addSeparator()
                selected_object = None
            else:
                if object_hit is not None:
                    self._select_object(object_hit)
                selected_object = getattr(self, "_selected_object_info", None)
            if selected_object is not None:
                if getattr(selected_object, "supports_delete", False):
                    menu.addAction("Delete Object", self._delete_selected_object)
                if getattr(selected_object, "supports_rotate", False):
                    self._add_object_rotation_actions(menu)
                menu.addSeparator()
        if self.current_mode == 'browse':
            menu.addAction("Select All", self._select_all_text_on_current_page)
            if text_hit == "pending":
                # A6: the page's text index is still being built; no Edit Text, not reopened.
                menu.addAction("正在分析此頁文字…").setEnabled(False)
            elif text_hit is not None:
                page_idx, info = text_hit
                menu.addAction(
                    "Edit Text",
                    lambda checked=False, idx=page_idx, hit=info: self._start_text_edit_from_hit(idx, hit),
                )
            else:
                self._add_ocr_rewrite_action(menu, pos)
            menu.addSeparator()
            menu.addAction("Zoom In", lambda: self._zoom_relative(1.1))
            menu.addAction("Zoom Out", lambda: self._zoom_relative(1 / 1.1))
            menu.addAction("Fit to View", self._fit_to_view)
            menu.addSeparator()
            current_page_num = self.current_page + 1
            menu.addAction("匯出目前頁面...", lambda checked=False, p=current_page_num: self._export_specific_pages([p]))
            menu.addAction("向右旋轉目前頁面 90°", lambda checked=False, p=current_page_num: self._rotate_specific_pages([p], 90))
            menu.addAction("向左旋轉目前頁面 90°", lambda checked=False, p=current_page_num: self._rotate_specific_pages([p], 270))
            menu.addAction("拉正目前頁面", lambda checked=False, p=current_page_num: self._straighten_specific_page(p))
            menu.addAction("刪除目前頁面", lambda checked=False, p=current_page_num: self._delete_specific_pages([p]))
            menu.addAction("在目前頁面後插入空白頁", lambda checked=False, p=current_page_num: self._insert_blank_page_at(p + 1))
            menu.addAction(
                "在目前頁面後插入其他 PDF 頁面...",
                lambda checked=False, p=current_page_num: self._insert_pages_from_file_at(p + 1),
            )
            has_ocr = getattr(getattr(self, "controller", None), "page_has_ocr_text", None)
            if callable(has_ocr) and has_ocr(current_page_num):
                menu.addAction("清除此頁 OCR 文字", lambda checked=False, p=current_page_num: self._clear_page_ocr(p))
            menu.addSeparator()
        if self.current_mode == "objects":
            target = self._resolve_default_image_insert_target(pos)
            if target is not None:
                page_num, visual_rect = target
                menu.addAction(
                    "插入圖片...",
                    lambda checked=False, p=page_num, r=fitz.Rect(visual_rect): self._insert_image_object_from_file(page_num=p, visual_rect=r),
                )
                menu.addAction(
                    "從剪貼簿貼上圖片",
                    lambda checked=False, p=page_num, r=fitz.Rect(visual_rect): self._insert_image_object_from_clipboard(page_num=p, visual_rect=r),
                )
                menu.addSeparator()
        if self._fullscreen_active:
            menu.addAction("離開全螢幕", self.sig_toggle_fullscreen.emit)
            menu.addSeparator()
        menu.addAction("另存PDF", self._save_as)
        menu.addAction("列印...", self._print_document)
        menu.addAction("另存為最佳化的副本", self._optimize_pdf_copy)
        menu.addSeparator()
        menu.addAction("旋轉頁面", self._rotate_pages)
        global_pos = self.graphics_view.mapToGlobal(pos) if getattr(self, "graphics_view", None) is not None else pos
        menu.exec_(global_pos)

    def _add_ocr_rewrite_action(self, menu: QMenu, pos) -> None:
        graphics_view = getattr(self, "graphics_view", None)
        if graphics_view is None or getattr(self, "controller", None) is None:
            return
        hit = self._ocr_text_at(*self._scene_pos_to_page_and_doc_point(graphics_view.mapToScene(pos)))
        if hit is not None:
            menu.addAction("改寫 OCR 文字…", lambda checked=False: self._ask_ocr_rewrite(hit))

    def _clear_page_ocr(self, page_num: int) -> None:
        answer = QMessageBox.question(
            self, "清除此頁 OCR 文字",
            plain_text(
                f"要清除第 {page_num} 頁的 OCR 文字嗎？\n畫面不會改變，但這一頁將無法再搜尋或複製辨識出的文字。"
                "此動作無法用 Ctrl+Z 復原，需要時可重新辨識。"
            ),
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
        )
        if answer == QMessageBox.Yes:
            self.sig_clear_page_ocr.emit(page_num)

    def _open_file(self):
        path, _ = QFileDialog.getOpenFileName(self, "開啟PDF", "", "PDF (*.pdf)")
        if path:
            self._queue_or_open_paths([path])

    def _print_document(self):
        if self.total_pages == 0:
            show_error(self, "沒有可列印的 PDF 文件")
            return
        self.sig_print_requested.emit()

    def ask_pdf_password(self, path: str) -> str | None:
        """開啟加密 PDF 時彈出密碼輸入框，回傳使用者輸入的密碼；若取消則回傳 None。"""
        from view.dialogs.password import PDFPasswordDialog
        dlg = PDFPasswordDialog(self, file_path=path)
        if dlg.exec() == QDialog.Accepted:
            return dlg.get_password() or None
        return None

    def ask_merge_encryption_choice(self) -> str | None:
        """合併到已加密的目前文件時詢問輸出加密方式（S17-ENC-MERGE，每次詢問）。

        回傳 ``"keep"``（保留目前文件的加密與權限，如一般儲存）、``"plain"``
        （合併結果以未加密儲存）或 ``None``（取消，文件不變）。
        """
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Question)
        box.setWindowTitle("合併加密文件")
        box.setText("目前文件已加密，合併後的結果要如何儲存？")
        box.setInformativeText(
            "「保留加密」會沿用目前文件的密碼與權限；「未加密」的結果儲存後不再需要密碼，"
            "原有的權限限制也會移除。合併後可用復原回到加密的原文件。"
        )
        keep_button = box.addButton("保留加密與權限", QMessageBox.ButtonRole.AcceptRole)
        plain_button = box.addButton("儲存為未加密", QMessageBox.ButtonRole.DestructiveRole)
        cancel_button = box.addButton("取消", QMessageBox.ButtonRole.RejectRole)
        box.setDefaultButton(keep_button)
        box.setEscapeButton(cancel_button)
        box.exec()
        clicked = box.clickedButton()
        if clicked is keep_button:
            return "keep"
        if clicked is plain_button:
            return "plain"
        return None

    def show_metadata_editor(self, metadata: dict[str, object]) -> None:
        dialog_type = globals().get("MetadataDialog")
        if dialog_type is None:
            from view.dialogs.metadata import MetadataDialog as dialog_type
        dialog = dialog_type(metadata, parent=self)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.sig_update_metadata.emit(dialog.metadata_values())

    def _save(self):
        """存回原檔（Ctrl+S），若適用則使用增量更新。"""
        if self.text_editor and self.text_editor.widget():
            self._finalize_text_edit(TextEditFinalizeReason.SAVE_SHORTCUT)
        self.sig_save.emit()

    def _save_as(self):
        if self.text_editor and self.text_editor.widget():
            self._finalize_text_edit(TextEditFinalizeReason.SAVE_SHORTCUT)
        default_path = getattr(self, "_save_as_default_path", "")
        path, _ = QFileDialog.getSaveFileName(self, "另存PDF", default_path, "PDF (*.pdf)")
        if path:
            self.sig_save_as.emit(path)

    def _optimize_pdf_copy(self):
        if self.total_pages == 0:
            show_error(self, "沒有可最佳化的 PDF")
            return
        self.sig_optimize_pdf_copy_requested.emit()

    def _delete_pages(self):
        if self.total_pages == 0:
            show_error(self, "沒有開啟的PDF文件")
            return
        selection = self._prompt_delete_page_scope()
        if selection is None:
            return
        self._delete_pages_for_scope(*selection)

    def _add_page_scope_row(
        self, dialog: QDialog, layout: QVBoxLayout, ok_button: QPushButton, default_scope: str
    ) -> tuple[QComboBox, QLineEdit]:
        scope_row = QHBoxLayout()
        scope_row.addWidget(QLabel("範圍", dialog))
        scope_combo = QComboBox(dialog)
        for scope in self._PAGE_ROTATION_SCOPE_LABELS:
            scope_combo.addItem(scope, scope)
        scope_combo.setCurrentIndex(scope_combo.findData(default_scope))
        scope_row.addWidget(scope_combo)
        layout.addLayout(scope_row)

        custom_input = QLineEdit(dialog)
        custom_input.setPlaceholderText("輸入頁碼 (如 1,3-5)")
        custom_input.setAccessibleName("自訂頁碼範圍")
        layout.addWidget(custom_input)
        error_label = QLabel("頁碼格式錯誤或超出範圍", dialog)
        layout.addWidget(error_label)

        def validate_scope() -> None:
            custom = scope_combo.currentData() == self._PAGE_SCOPE_CUSTOM
            custom_input.setVisible(custom)
            valid = True
            if custom:
                try:
                    _parse_custom_page_scope(custom_input.text(), self.total_pages)
                except ValueError:
                    valid = False
            error_label.setVisible(custom and not valid)
            ok_button.setEnabled(valid)

        def scope_changed() -> None:
            validate_scope()
            if scope_combo.currentData() == self._PAGE_SCOPE_CUSTOM:
                custom_input.setFocus()

        scope_combo.currentIndexChanged.connect(scope_changed)
        custom_input.textChanged.connect(validate_scope)
        validate_scope()
        return scope_combo, custom_input

    def _prompt_delete_page_scope(self) -> tuple[str, str] | None:
        dialog = QDialog(self)
        dialog.setWindowTitle("刪除頁")
        layout = QVBoxLayout(dialog)

        ok_button = QPushButton("確定", dialog)
        scope_combo, custom_input = self._add_page_scope_row(
            dialog, layout, ok_button, self._PAGE_SCOPE_CURRENT
        )
        self._add_scope_dialog_buttons(dialog, layout, ok_button, custom_input)

        if dialog.exec() != QDialog.Accepted:
            return None
        return str(scope_combo.currentData()), custom_input.text()

    @staticmethod
    def _add_scope_dialog_buttons(
        dialog: QDialog, layout: QVBoxLayout, ok_button: QPushButton, custom_input: QLineEdit
    ) -> None:
        """Append 確定/取消 and keep the keyboard path sane.

        ``ok_button`` is created before the scope row (the row's validator
        toggles it), so by creation order Tab from the range field would land
        on 取消 and Enter would then discard the typed range. Put 確定 right
        after the field in the focus chain and make it the default button.
        """
        button_row = QHBoxLayout()
        cancel_button = QPushButton("取消", dialog)
        ok_button.clicked.connect(dialog.accept)
        cancel_button.clicked.connect(dialog.reject)
        button_row.addStretch(1)
        button_row.addWidget(ok_button)
        button_row.addWidget(cancel_button)
        layout.addLayout(button_row)
        QWidget.setTabOrder(custom_input, ok_button)
        QWidget.setTabOrder(ok_button, cancel_button)
        ok_button.setDefault(True)

    def _pages_for_scope(self, scope: str, custom_text: str = "") -> list[int] | None:
        total = int(getattr(self, "total_pages", 0) or 0)
        if total <= 0:
            show_error(self, "沒有開啟的PDF文件")
            return None
        if scope == self._PAGE_SCOPE_CURRENT:
            return [min(max(int(getattr(self, "current_page", 0)) + 1, 1), total)]
        if scope == self._PAGE_SCOPE_ALL:
            return list(range(1, total + 1))
        if scope == self._PAGE_SCOPE_ODD:
            return [page for page in range(1, total + 1) if page % 2 == 1]
        if scope == self._PAGE_SCOPE_EVEN:
            return [page for page in range(1, total + 1) if page % 2 == 0]
        if scope == self._PAGE_SCOPE_CUSTOM:
            try:
                return _parse_custom_page_scope(custom_text, total)
            except ValueError:
                show_error(self, "頁碼格式錯誤或超出範圍")
                return None
        return None

    def _delete_pages_for_scope(self, scope: str, custom_text: str = "") -> None:
        pages = self._pages_for_scope(scope, custom_text)
        if pages:
            self.sig_delete_pages.emit(sorted(set(int(page) for page in pages)))

    def _delete_specific_pages(self, pages: list[int]) -> None:
        if self.total_pages == 0:
            show_error(self, "沒有開啟的PDF文件")
            return
        if pages:
            self.sig_delete_pages.emit(sorted(set(int(page) for page in pages)))

    def _rotate_pages(self):
        if self.total_pages == 0:
            show_error(self, "沒有開啟的PDF文件")
            return
        selection = self._prompt_page_rotation_options()
        if selection is None:
            return
        degrees, scope, custom_text = selection
        self._rotate_pages_for_scope(scope, degrees, custom_text)

    def _prompt_page_rotation_options(self) -> tuple[int, str, str] | None:
        dialog = QDialog(self)
        dialog.setWindowTitle("旋轉頁")
        layout = QVBoxLayout(dialog)

        angle_row = QHBoxLayout()
        angle_row.addWidget(QLabel("角度"))
        angle_combo = QComboBox(dialog)
        for degrees in (90, 180, 270):
            angle_combo.addItem(f"{degrees}°", degrees)
        angle_row.addWidget(angle_combo)
        layout.addLayout(angle_row)

        ok_button = QPushButton("確定", dialog)
        scope_combo, custom_input = self._add_page_scope_row(
            dialog, layout, ok_button, self._PAGE_SCOPE_ALL
        )
        self._add_scope_dialog_buttons(dialog, layout, ok_button, custom_input)

        if dialog.exec() != QDialog.Accepted:
            return None
        return int(angle_combo.currentData()), str(scope_combo.currentData()), custom_input.text()

    def _rotate_pages_for_scope(self, scope: str, degrees: int, custom_text: str = "") -> None:
        pages = self._pages_for_scope(scope, custom_text)
        if pages:
            self.sig_rotate_pages.emit(sorted(set(int(page) for page in pages)), int(degrees))

    def _straighten_current_page(self) -> None:
        if self.total_pages == 0:
            show_error(self, "沒有開啟的PDF文件")
            return
        choice, ok = QInputDialog.getItem(
            self,
            "拉正頁面",
            "選擇要拉正的範圍：",
            ["全部", "當前頁", "自訂"],
            1,  # default to 當前頁 (preserves the previous one-click behaviour)
            False,
        )
        if not ok:
            return
        if choice == "全部":
            pages = list(range(1, self.total_pages + 1))
        elif choice == "自訂":
            text, ok = QInputDialog.getText(self, "拉正頁面", "輸入頁碼 (如 1,3-5):")
            if not ok or not text:
                return
            try:
                pages = parse_pages(text, self.total_pages)
            except ValueError:
                show_error(self, "頁碼格式錯誤")
                return
        else:  # 當前頁
            pages = [self.current_page + 1]
        if pages:
            self.sig_straighten_pages.emit(sorted({int(p) for p in pages}))

    def _straighten_specific_page(self, page_num: int) -> None:
        if self.total_pages == 0:
            show_error(self, "沒有開啟的PDF文件")
            return
        if page_num >= 1:
            self.sig_straighten_pages.emit([int(page_num)])

    def _rotate_specific_pages(self, pages: list[int], degrees: int) -> None:
        if self.total_pages == 0:
            show_error(self, "沒有開啟的PDF文件")
            return
        if pages:
            self.sig_rotate_pages.emit(sorted(set(int(page) for page in pages)), degrees)

    @staticmethod
    def _normalize_image_extension(ext: str) -> str:
        ext = ext.lower().lstrip(".")
        if ext in ("jpg", "jpeg"):
            return "jpg"
        if ext == "png":
            return "png"
        if ext in ("tif", "tiff"):
            return "tiff"
        return ""

    def _resolve_image_format(self, path: str, selected_filter: str) -> str:
        lowered = (selected_filter or "").lower()
        # Prefer the file dialog's selected filter; fall back to typed extension.
        if "jpeg" in lowered or "jpg" in lowered:
            return "jpg"
        if "png" in lowered:
            return "png"
        if "tiff" in lowered or "tif" in lowered:
            return "tiff"
        ext = self._normalize_image_extension(Path(path).suffix)
        return ext or "png"

    def _export_pages(self):
        if self.total_pages == 0:
            show_error(self, "沒有可匯出的 PDF")
            return

        from view.dialogs.export import ExportPagesDialog
        dlg = ExportPagesDialog(self, self.total_pages, self.current_page + 1)
        if dlg.exec() != QDialog.Accepted:
            return

        try:
            pages, dpi, as_image = dlg.get_values()
        except ValueError as exc:
            show_error(self, str(exc))
            return

        filters = "JPEG (*.jpg *.jpeg);;PNG (*.png);;TIFF (*.tif *.tiff)" if as_image else "PDF (*.pdf)"
        path, selected_filter = QFileDialog.getSaveFileName(self, "匯出頁面", "", filters)
        if not path:
            return

        image_format = "png"
        if as_image:
            image_format = self._resolve_image_format(path, selected_filter)
            # If users type a basename only, append the resolved image extension.
            if not Path(path).suffix:
                path = f"{path}.{image_format}"
        else:
            if not Path(path).suffix:
                path = f"{path}.pdf"

        self.sig_export_pages.emit(pages, path, as_image, dpi, image_format)

    def _export_specific_pages(self, pages: list[int]) -> None:
        if self.total_pages == 0:
            show_error(self, "沒有可匯出的 PDF")
            return
        if not pages:
            return

        filters = "PDF (*.pdf);;JPEG (*.jpg *.jpeg);;PNG (*.png);;TIFF (*.tif *.tiff)"
        path, selected_filter = QFileDialog.getSaveFileName(self, "匯出頁面", "", filters)
        if not path:
            return

        lowered = (selected_filter or "").lower()
        as_image = "pdf" not in lowered
        image_format = "png"
        if as_image:
            image_format = self._resolve_image_format(path, selected_filter)
            if not Path(path).suffix:
                path = f"{path}.{image_format}"
        else:
            if not Path(path).suffix:
                path = f"{path}.pdf"

        self.sig_export_pages.emit(sorted(set(int(page) for page in pages)), path, as_image, 300, image_format)

    def _show_search_panel(self):
        """Trigger search mode: switch left sidebar to Search tab, focus input (e.g. from Controller)."""
        self.left_sidebar.setCurrentIndex(1)
        self.search_input.setFocus()
        self.search_input.selectAll()

    def _show_thumbnails(self):
        self.left_sidebar.setCurrentIndex(0)

    def _show_annotation_panel(self):
        """Toggle annotations panel in left sidebar (e.g. from Controller after add)."""
        self.ensure_heavy_panels_initialized()
        self._ensure_left_sidebar_visible()
        self.left_sidebar.setCurrentIndex(2)

    def _show_watermark_panel(self):
        """Toggle watermarks panel in left sidebar."""
        self.ensure_heavy_panels_initialized()
        self._ensure_left_sidebar_visible()
        self.left_sidebar.setCurrentIndex(3)

    def _show_add_watermark_dialog(self):
        if self.total_pages == 0:
            show_error(self, "請先開啟 PDF 文件")
            return
        from view.dialogs.watermark import WatermarkDialog
        dlg = WatermarkDialog(self, self.total_pages)
        if dlg.exec() == QDialog.Accepted:
            pages, text, angle, opacity, font_size, color, font, offset_x, offset_y, line_spacing = dlg.get_values()
            if text:
                self.sig_add_watermark.emit(pages, text, angle, opacity, font_size, color, font, offset_x, offset_y, line_spacing)
            else:
                show_error(self, "請輸入浮水印文字")

    def _on_watermark_selected(self, item):
        self._selected_watermark_id = item.data(Qt.UserRole)

    def _edit_selected_watermark(self):
        wm_id = getattr(self, '_selected_watermark_id', None)
        if not wm_id:
            show_error(self, "請先選擇要編輯的浮水印")
            return
        if not self.controller:
            return
        watermarks = self.controller.get_watermarks()
        edit_wm = next((w for w in watermarks if w.get("id") == wm_id), None)
        if not edit_wm:
            return
        from view.dialogs.watermark import WatermarkDialog
        dlg = WatermarkDialog(self, self.total_pages, edit_data=edit_wm)
        if dlg.exec() == QDialog.Accepted:
            pages, text, angle, opacity, font_size, color, font, offset_x, offset_y, line_spacing = dlg.get_values()
            self.sig_update_watermark.emit(wm_id, pages, text, angle, opacity, font_size, color, font, offset_x, offset_y, line_spacing)

    def _remove_selected_watermark(self):
        wm_id = getattr(self, '_selected_watermark_id', None)
        if not wm_id:
            show_error(self, "請先選擇要移除的浮水印")
            return
        self.sig_remove_watermark.emit(wm_id)

    def populate_watermarks_list(self, watermarks: list):
        if getattr(self, "watermark_list_widget", None) is None:
            return
        rows: list[tuple[object, str]] = []
        for wm in watermarks:
            text_preview = (wm.get("text", "") or "").replace("\n", " ")[:40]
            pages_str = ",".join(str(p) for p in sorted(wm.get("pages", []))[:5])
            if len(wm.get("pages", [])) > 5:
                pages_str += "..."
            rows.append((wm.get("id"), f"頁 {pages_str}: {text_preview}..."))
        widget = self.watermark_list_widget
        shown = [(widget.item(i).data(Qt.UserRole), widget.item(i).text()) for i in range(widget.count())]
        if rows == shown:
            # The controller refreshes the panel after every page-list or page-size
            # change (F17-COH-3); a rotation changes no row, so keep the selection.
            return
        widget.clear()
        self._selected_watermark_id = None
        for wm_id, label in rows:
            item = QListWidgetItem(label)
            item.setData(Qt.UserRole, wm_id)
            widget.addItem(item)

    def _on_search_query_edited(self, _text: str) -> None:
        self._last_search_query = None

    def _trigger_search(self):
        query = self.search_input.text()
        if not query:
            return
        if query == self._last_search_query:
            if self.search_status_label.text() == "搜尋中...":
                return
            if self.current_search_results:
                self._navigate_search_next()
                return
        self._last_search_query = query
        self.search_status_label.setText("搜尋中...")
        self.sig_search.emit(query)

    def get_search_ui_state(self) -> dict:
        return {
            "query": self.search_input.text(),
            "results": list(self.current_search_results),
            "index": self.current_search_index,
        }

    def apply_search_ui_state(self, state: dict | None) -> None:
        state = state or {}
        query = state.get("query", "")
        results = list(state.get("results", []))
        idx = int(state.get("index", -1))
        if (
            getattr(self, "search_input", None) is None
            or getattr(self, "search_results_list", None) is None
        ):
            self.current_search_results = results
            self.current_search_index = -1
            self._last_search_query = query if results else None
            return
        self.search_input.setText(query)
        self.display_search_results(results)
        if 0 <= idx < self.search_results_list.count():
            self.current_search_index = idx
            item = self.search_results_list.item(idx)
            if item:
                self.search_results_list.setCurrentItem(item)

    def clear_search_ui_state(self) -> None:
        self.apply_search_ui_state({"query": "", "results": [], "index": -1})

    def display_search_results(self, results: list[tuple[int, str, fitz.Rect]]):
        self.current_search_results = results
        self.current_search_index = -1
        search_input = getattr(self, "search_input", None)
        self._last_search_query = search_input.text() if results and search_input is not None else None
        if (
            getattr(self, "search_results_list", None) is None
            or getattr(self, "search_status_label", None) is None
            or getattr(self, "prev_btn", None) is None
            or getattr(self, "next_btn", None) is None
        ):
            return
        self.search_results_list.clear()
        self.search_status_label.setText(f"找到 {len(results)} 個結果")
        self._update_status_bar()
        has_results = bool(results)
        self.prev_btn.setEnabled(has_results)
        self.next_btn.setEnabled(has_results)
        self._add_search_result_rows(results)

    def _add_search_result_rows(self, results: list[tuple[int, str, fitz.Rect]]) -> None:
        for page_num, context, rect in results:
            item = QListWidgetItem(f"頁 {page_num}: {context}")
            item.setToolTip(plain_text(context))
            item.setData(Qt.UserRole, (page_num, rect))
            self.search_results_list.addItem(item)

    def append_search_results(self, results: list[tuple[int, str, fitz.Rect]]) -> None:
        if getattr(self, "search_results_list", None) is None:
            self.current_search_results = list(self.current_search_results) + list(results)
            return
        self.current_search_results = list(self.current_search_results) + list(results)
        self._add_search_result_rows(results)

    def _annotation_at_scene_pos(self, scene_pos: QPointF) -> dict | None:
        try:
            page_idx, doc_point = self._scene_pos_to_page_and_doc_point(scene_pos)
        except Exception:
            return None
        for annotation in getattr(self, "_annotation_dtos", []):
            if (
                annotation.get("kind") == "note"
                and int(annotation.get("page_num", -1)) == page_idx
                and fitz.Rect(annotation.get("rect")).contains(doc_point)
            ):
                return annotation
        return None

    def _show_floating_note(self, annotation: dict) -> None:
        from view.floating_note import FloatingNote

        existing = self._floating_note
        if existing is not None:
            existing.close()
        note = FloatingNote(annotation, parent=self)
        note.save_requested.connect(self.sig_update_annotation.emit)
        note.marker_move_requested.connect(self.sig_move_annotation.emit)
        note.delete_requested.connect(self.sig_delete_annotation.emit)
        note.destroyed.connect(
            lambda _obj=None, widget=note: self._forget_floating_note(widget)
        )
        marker_rect = self._doc_rect_to_scene_rect(
            int(annotation["page_num"]),
            fitz.Rect(annotation["rect"]),
        )
        viewport_pos = self.graphics_view.mapFromScene(marker_rect.center())
        window_pos = self.graphics_view.viewport().mapTo(self, viewport_pos)
        note.move(window_pos + QPoint(12, 12))
        note.show()
        note.raise_()
        self._floating_note = note
        # A FloatingNote's save/delete/drag act on whatever session is CURRENTLY active in
        # the model, not the one it was opened for. Remember the owning session so the
        # popup can be dismissed the moment that session stops being current (see
        # _dismiss_floating_note_if_orphaned), closing the cross-document corruption path.
        self._floating_note_sid = self._active_document_session_id()

    def remap_floating_note_xref(self, mapping: dict[int, int]) -> None:
        """Re-point the open note popup after the document was renumbered (CF5).

        A popup keeps the xref it was opened with, and the model finds a note by
        xref alone: after a renumbering save the old number can name ANOTHER
        note.  ``mapping`` is old -> new xref; a popup whose note is not in it
        is closed rather than left aimed at an unknown object.
        """
        note = self._floating_note
        if note is None:
            return
        new_xref = mapping.get(note.xref)
        if new_xref is not None:
            note.rebind_xref(new_xref)
            return
        self._floating_note = None
        self._floating_note_sid = None
        note.close()

    def _active_document_session_id(self) -> object | None:
        bar = getattr(self, "document_tab_bar", None)
        if bar is None:
            return None
        index = bar.currentIndex()
        if index < 0:
            return None
        return bar.tabData(index)

    def _forget_floating_note(self, widget: object) -> None:
        if self._floating_note is widget:
            self._floating_note = None
            self._floating_note_sid = None

    def _dismiss_floating_note_if_orphaned(self) -> None:
        """Close the open note popup once its owning session is no longer active.

        Single lifecycle chokepoint for the view-owned FloatingNote: it is invoked from
        set_document_tabs, which the controller funnels every tab switch, tab close, and
        empty-UI reset through. Because the popup mutates the *active* session, letting it
        outlive its owning tab is a silent cross-document data-corruption path.
        """
        note = self._floating_note
        if note is None:
            return
        if self._floating_note_sid == self._active_document_session_id():
            return
        self._floating_note = None
        self._floating_note_sid = None
        note.close()

    def populate_toc(self, entries: list[list[object]]) -> None:
        tree = getattr(self, "bookmark_tree", None)
        if tree is None:
            return
        self._toc_signal_block = True
        tree.clear()
        built_items: list[QTreeWidgetItem] = []
        parents: dict[int, QTreeWidgetItem] = {}
        for level, title, page_num, *rest in entries:
            item = QTreeWidgetItem([str(title), str(page_num)])
            item.setFlags(item.flags() | Qt.ItemIsEditable)
            item.setData(0, Qt.UserRole, int(page_num) - 1)
            # Opaque outline-item key from the model; carried back unchanged so
            # the model edits that bookmark in place (F16-NAV-1).
            item.setData(0, _TOC_KEY_ROLE, rest[0] if rest else None)
            parent = parents.get(int(level) - 1)
            if parent is None:
                tree.addTopLevelItem(item)
            else:
                parent.addChild(item)
            parents[int(level)] = item
            for stale_level in [key for key in parents if key > int(level)]:
                parents.pop(stale_level, None)
            built_items.append(item)
        tree.expandAll()
        self._toc_signal_block = False
        self._restore_pending_toc_selection(tree, built_items)

    def _toc_entries_from_tree(self) -> list[list[object]]:
        entries: list[list[object]] = []

        def visit(item: QTreeWidgetItem, level: int) -> None:
            page_idx = item.data(0, Qt.UserRole)
            entry: list[object] = [level, item.text(0).strip(), int(page_idx) + 1]
            key = item.data(0, _TOC_KEY_ROLE)
            if key is not None:
                entry.append(key)
            entries.append(entry)
            for child_index in range(item.childCount()):
                visit(item.child(child_index), level + 1)

        for index in range(self.bookmark_tree.topLevelItemCount()):
            visit(self.bookmark_tree.topLevelItem(index), 1)
        return entries

    def _on_toc_item_changed(self, item: QTreeWidgetItem, column: int) -> None:
        if self._toc_signal_block:
            return
        if column == 1:
            try:
                page_idx = min(max(0, int(item.text(1)) - 1), max(0, self.total_pages - 1))
            except ValueError:
                page_idx = int(item.data(0, Qt.UserRole) or 0)
            self._toc_signal_block = True
            item.setData(0, Qt.UserRole, page_idx)
            item.setText(1, str(page_idx + 1))
            self._toc_signal_block = False
        if item.text(0).strip():
            self.sig_toc_changed.emit(self._toc_entries_from_tree())

    def _add_bookmark(self) -> None:
        title, ok = QInputDialog.getText(self, "新增書籤", "標題:")
        if not ok or not title.strip():
            return
        page_num, ok = QInputDialog.getInt(
            self,
            "新增書籤",
            "頁碼:",
            min(max(1, self.current_page + 1), max(1, self.total_pages)),
            1,
            max(1, self.total_pages),
        )
        if not ok:
            return
        entries = self._toc_entries_from_tree()
        entries.append([1, title.strip(), page_num])
        self.sig_toc_changed.emit(entries)

    def _delete_selected_bookmark(self) -> None:
        item = self.bookmark_tree.currentItem()
        if item is None:
            return
        parent = item.parent()
        if parent is None:
            self.bookmark_tree.takeTopLevelItem(self.bookmark_tree.indexOfTopLevelItem(item))
        else:
            parent.takeChild(parent.indexOfChild(item))
        self.sig_toc_changed.emit(self._toc_entries_from_tree())

    def _move_selected_bookmark(self, delta: int) -> None:
        item = self.bookmark_tree.currentItem()
        if item is None or delta not in {-1, 1}:
            return
        parent = item.parent()
        if parent is None:
            index = self.bookmark_tree.indexOfTopLevelItem(item)
            target = index + delta
            if target < 0 or target >= self.bookmark_tree.topLevelItemCount():
                return
            moved = self.bookmark_tree.takeTopLevelItem(index)
            self.bookmark_tree.insertTopLevelItem(target, moved)
        else:
            index = parent.indexOfChild(item)
            target = index + delta
            if target < 0 or target >= parent.childCount():
                return
            moved = parent.takeChild(index)
            parent.insertChild(target, moved)
        self.bookmark_tree.setCurrentItem(moved)
        self._pending_toc_selection = self._flat_index_of_bookmark_item(moved)
        self.sig_toc_changed.emit(self._toc_entries_from_tree())

    def _flat_index_of_bookmark_item(self, target: QTreeWidgetItem) -> int:
        counter = 0

        def visit(item: QTreeWidgetItem) -> int:
            nonlocal counter
            if item is target:
                return counter
            counter += 1
            for child_index in range(item.childCount()):
                found = visit(item.child(child_index))
                if found != -1:
                    return found
            return -1

        for index in range(self.bookmark_tree.topLevelItemCount()):
            found = visit(self.bookmark_tree.topLevelItem(index))
            if found != -1:
                return found
        return -1

    def _restore_pending_toc_selection(
        self, tree: QTreeWidget, built_items: list[QTreeWidgetItem]
    ) -> None:
        pending = getattr(self, "_pending_toc_selection", None)
        self._pending_toc_selection = None
        if pending is None or not (0 <= pending < len(built_items)):
            return
        target = built_items[pending]
        tree.setCurrentItem(target)
        tree.setFocus()

    def _on_bookmark_activated(self, item: QTreeWidgetItem, _column: int) -> None:
        page_idx = item.data(0, Qt.UserRole)
        # A bookmark without a page target (URI, Launch, ...) has index -2.
        if isinstance(page_idx, int) and page_idx >= 0:
            self.sig_bookmark_activated.emit(page_idx)

    def _build_bookmark_context_menu(self, item: QTreeWidgetItem) -> QMenu:
        menu = QMenu(self.bookmark_tree)
        menu.addAction(
            "重新命名", lambda checked=False, i=item: self.bookmark_tree.editItem(i, 0)
        )
        menu.addAction(
            "設定頁碼", lambda checked=False, i=item: self.bookmark_tree.editItem(i, 1)
        )
        return menu

    def _show_bookmark_context_menu(self, pos: QPoint) -> None:
        item = self.bookmark_tree.itemAt(pos)
        if item is None:
            return
        self.bookmark_tree.setCurrentItem(item)
        menu = self._build_bookmark_context_menu(item)
        menu.exec(self.bookmark_tree.viewport().mapToGlobal(pos))

    def populate_annotations_list(self, annotations: list[dict]):
        self._annotation_dtos = [dict(annotation) for annotation in annotations]
        if getattr(self, "annotation_list", None) is None:
            return
        self.annotation_list.clear()
        for annot in annotations:
            item = QListWidgetItem(f"頁 {annot['page_num']+1}: {annot['text'][:30]}...")
            item.setData(Qt.UserRole, annot['xref'])
            self.annotation_list.addItem(item)

    def add_annotation_to_list(self, annotation: dict):
        item = QListWidgetItem(f"頁 {annotation['page_num']+1}: {annotation['text'][:30]}...")
        item.setData(Qt.UserRole, annotation['xref'])
        self.annotation_list.addItem(item)

    def _ocr_pages(self):
        if self.total_pages == 0:
            show_error(self, "沒有開啟的 PDF 文件")
            return
        if not getattr(self, "_ocr_available", True):
            tooltip = str(getattr(self, "_ocr_unavailable_tooltip", "") or "").strip()
            show_error(self, tooltip or "Surya OCR 未安裝\npip install surya-ocr")
            return
        current = max(1, int(self.current_page) + 1)
        from view.dialogs.ocr import OcrDialog
        dialog = OcrDialog(
            parent=self,
            total_pages=max(1, int(self.total_pages)),
            current_page=current,
            device_available=self._ocr_device_available,
        )
        if dialog.exec():
            request = dialog.get_request()
            if request is not None:
                self.sig_start_ocr.emit(request)

    def _ocr_device_available(self, device: str) -> bool:
        """Route the OCR dialog's device probe through the controller (CLAUDE.md
        §2: view must not import model.tools.ocr_tool directly, PR-9)."""
        controller = getattr(self, "controller", None)
        prober = getattr(controller, "is_device_available", None)
        if callable(prober):
            return bool(prober(device))
        return True

    def update_ocr_availability(self, available: bool, tooltip: str = "") -> None:
        action = getattr(self, "ocr_action", None)
        if action is None:
            return
        self._ocr_available = bool(available)
        self._ocr_unavailable_tooltip = str(tooltip or "")
        action.setEnabled(True)
        action.setToolTip("" if available else self._ocr_unavailable_tooltip)

    def _snapshot_page(self):
        """觸發當前頁面的快照功能"""
        if self.total_pages == 0:
            show_error(self, "沒有開啟的PDF文件")
            return
        self.sig_snapshot_page.emit(self.current_page)

    def _insert_blank_page(self):
        """插入空白頁面"""
        if self.total_pages == 0:
            show_error(self, "沒有開啟的PDF文件")
            return

        # 詢問插入位置，預設為當前頁面之後
        default_position = self.current_page + 2  # 轉換為 1-based，並插入到當前頁之後
        position, ok = QInputDialog.getInt(
            self,
            "插入空白頁面",
            f"輸入插入位置 (1-{self.total_pages + 1}，1表示第一頁之前):",
            default_position,
            1,
            self.total_pages + 1,
            1
        )
        if ok:
            self.sig_insert_blank_page.emit(position)

    def _insert_blank_page_at(self, position: int) -> None:
        if self.total_pages == 0:
            show_error(self, "沒有開啟的PDF文件")
            return
        bounded = max(1, min(int(position), self.total_pages + 1))
        self.sig_insert_blank_page.emit(bounded)

    def _insert_pages_from_file(self):
        """從其他檔案插入頁面"""
        if self.total_pages == 0:
            show_error(self, "沒有開啟的PDF文件")
            return

        # 選擇來源PDF檔案
        source_file, _ = QFileDialog.getOpenFileName(
            self,
            "選擇來源PDF檔案",
            "",
            "PDF (*.pdf)"
        )
        if not source_file:
            return

        resolved = self._resolve_insert_source_file(source_file)
        if resolved is None:
            return
        source_total_pages = int(resolved["page_count"])
        password = resolved.get("password")

        # 詢問要插入的頁碼
        pages_text, ok = QInputDialog.getText(
            self,
            "選擇要插入的頁面",
            f"輸入來源檔案中的頁碼 (如 1,3-5，總頁數: {source_total_pages}):"
        )
        if not ok or not pages_text:
            return

        # 解析頁碼
        try:
            source_pages = parse_pages(pages_text, source_total_pages)
            if not source_pages:
                show_error(self, "沒有選擇有效的頁面")
                return
        except ValueError as e:
            show_error(self, f"頁碼格式錯誤: {e}")
            return

        # 詢問插入位置
        default_position = self.current_page + 2  # 轉換為 1-based，並插入到當前頁之後
        position, ok = QInputDialog.getInt(
            self,
            "插入位置",
            f"輸入插入位置 (1-{self.total_pages + 1}，1表示第一頁之前):",
            default_position,
            1,
            self.total_pages + 1,
            1
        )
        if ok:
            self.sig_insert_pages_from_file.emit(source_file, source_pages, position, password)

    def _resolve_insert_source_file(self, source_file: str) -> dict | None:
        controller = getattr(self, "controller", None)
        if controller is not None and hasattr(controller, "resolve_insert_source_file"):
            return controller.resolve_insert_source_file(source_file)
        # Layer boundary (CLAUDE.md §2): the view never opens a fitz document
        # itself — page counting and password handling for an insert source live
        # in the controller/model (resolve_insert_source_file). With no controller
        # wired we cannot proceed, so fail visibly instead of reaching through to
        # fitz.open.
        show_error(self, "無法讀取來源檔案：控制器尚未就緒")
        return None

    def _insert_pages_from_file_at(self, position: int) -> None:
        if self.total_pages == 0:
            show_error(self, "沒有開啟的PDF文件")
            return

        source_file, _ = QFileDialog.getOpenFileName(
            self,
            "選擇來源PDF檔案",
            "",
            "PDF (*.pdf)"
        )
        if not source_file:
            return

        resolved = self._resolve_insert_source_file(source_file)
        if resolved is None:
            return
        source_total_pages = int(resolved["page_count"])
        password = resolved.get("password")

        pages_text, ok = QInputDialog.getText(
            self,
            "選擇要插入的頁面",
            f"輸入來源檔案中的頁碼 (如 1,3-5，總頁數: {source_total_pages}):"
        )
        if not ok or not pages_text:
            return

        try:
            source_pages = parse_pages(pages_text, source_total_pages)
            if not source_pages:
                show_error(self, "沒有選擇有效的頁面")
                return
        except ValueError as e:
            show_error(self, f"頁碼格式錯誤: {e}")
            return

        bounded = max(1, min(int(position), self.total_pages + 1))
        self.sig_insert_pages_from_file.emit(source_file, source_pages, bounded, password)

    def _clipboard_png_bytes(self) -> bytes | None:
        clipboard = QApplication.clipboard()
        try:
            image = clipboard.image()
        except Exception:
            image = None
        if image is None or getattr(image, "isNull", lambda: True)():
            return None
        buf = QBuffer()
        buf.open(QBuffer.WriteOnly)
        ok = image.save(buf, "PNG")
        if not ok:
            return None
        return bytes(buf.data())

    def _default_image_insert_rect_for_page(self, page_idx: int, center: fitz.Point | None = None) -> fitz.Rect:
        page_rect = fitz.Rect(0.0, 0.0, 595.0, 842.0)
        try:
            if getattr(getattr(self, "controller", None), "model", None) is not None:
                page_rect = self.controller.get_page_rect(page_idx)
        except Exception:
            pass
        width = min(220.0, max(120.0, page_rect.width * 0.28))
        height = width * 0.75
        cx = float(center.x) if center is not None else float((page_rect.x0 + page_rect.x1) / 2.0)
        cy = float(center.y) if center is not None else float((page_rect.y0 + page_rect.y1) / 2.0)
        x0 = cx - (width / 2.0)
        y0 = cy - (height / 2.0)
        x0 = max(page_rect.x0, min(x0, page_rect.x1 - width))
        y0 = max(page_rect.y0, min(y0, page_rect.y1 - height))
        return fitz.Rect(x0, y0, x0 + width, y0 + height)

    def _resolve_default_image_insert_target(self, pos: QPoint) -> tuple[int, fitz.Rect] | None:
        graphics_view = getattr(self, "graphics_view", None)
        if graphics_view is None:
            return None
        try:
            scene_pos = graphics_view.mapToScene(pos)
            page_idx, doc_point = self._scene_pos_to_page_and_doc_point(scene_pos)
            page_idx = max(0, int(page_idx))
            return page_idx + 1, self._default_image_insert_rect_for_page(page_idx, doc_point)
        except Exception:
            page_idx = max(0, int(getattr(self, "current_page", 0)))
            return page_idx + 1, self._default_image_insert_rect_for_page(page_idx)

    def _insert_image_object_from_file_at_current_page(self) -> None:
        page_idx = max(0, int(getattr(self, "current_page", 0)))
        page_num = page_idx + 1
        self._insert_image_object_from_file(
            page_num=page_num,
            visual_rect=self._default_image_insert_rect_for_page(page_idx),
        )

    def _insert_image_object_from_clipboard_at_current_page(self) -> None:
        page_idx = max(0, int(getattr(self, "current_page", 0)))
        page_num = page_idx + 1
        self._insert_image_object_from_clipboard(
            page_num=page_num,
            visual_rect=self._default_image_insert_rect_for_page(page_idx),
        )

    def _insert_image_object_from_file(self, *, page_num: int, visual_rect: fitz.Rect) -> None:
        filename, _ = QFileDialog.getOpenFileName(self, "選擇圖片", "", "Images (*.png *.jpg *.jpeg *.webp)")
        if not filename:
            return
        try:
            image_bytes = Path(filename).read_bytes()
        except Exception as exc:
            show_error(self, f"無法讀取圖片: {exc}")
            return
        self.sig_add_image_object.emit(
            InsertImageObjectRequest(
                page_num=int(page_num),
                visual_rect=fitz.Rect(visual_rect),
                image_bytes=image_bytes,
                rotation=0,
            )
        )

    def _insert_image_object_from_clipboard(self, *, page_num: int, visual_rect: fitz.Rect) -> None:
        image_bytes = self._clipboard_png_bytes()
        if not image_bytes:
            show_error(self, "剪貼簿沒有可用的圖片")
            return
        self.sig_add_image_object.emit(
            InsertImageObjectRequest(
                page_num=int(page_num),
                visual_rect=fitz.Rect(visual_rect),
                image_bytes=image_bytes,
                rotation=0,
            )
        )

    def _apply_scale(self):
        transform = QTransform().scale(self.scale, self.scale)
        self.graphics_view.setTransform(transform)
        self._update_page_counter()
        self._update_status_bar()

    def _resize_event(self, event):
        super().resizeEvent(event)
        self._update_compact_shell_state()
        self._update_fullscreen_exit_button_geometry()
        self._update_thumbnail_layout_metrics()
        if not self.scene.sceneRect().isValid():
            if self._fullscreen_active and self.controller and hasattr(self.controller, "handle_fullscreen_view_resized"):
                self.controller.handle_fullscreen_view_resized()
            return
        if self._fullscreen_active and self.controller and hasattr(self.controller, "handle_fullscreen_view_resized"):
            self.controller.handle_fullscreen_view_resized()
            return
        if self.continuous_pages and self.page_items:
            # 連續模式：不 fit 整個場景，保留縮放與捲動位置
            self.sig_viewport_changed.emit()
            return
        self.graphics_view.fitInView(self.scene.sceneRect(), Qt.KeepAspectRatio)
        if self.scene.items():
            self.graphics_view.centerOn(self.scene.itemsBoundingRect().center())

    def mouseMoveEvent(self, event):
        if self._fullscreen_active:
            self._update_fullscreen_exit_hover(event.position().toPoint())
        super().mouseMoveEvent(event)

    def closeEvent(self, event: QCloseEvent):
        """重寫closeEvent以檢查未儲存的變更"""
        if self.controller and hasattr(self.controller, "handle_app_close"):
            self.controller.handle_app_close(event)
        else:
            event.accept()
        if event.isAccepted():
            self._arm_interaction_epoch_filter(False)
            self.closed.emit()
