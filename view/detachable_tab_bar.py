from __future__ import annotations

from PySide6.QtCore import QEvent, QPoint, Qt, Signal
from PySide6.QtWidgets import QApplication, QTabBar


class DetachableTabBar(QTabBar):
    detach_requested = Signal(str, object)
    drag_moved = Signal(object)  # global position of a tab held outside the bar
    drag_ended = Signal()  # after drag_moved: released, back over the bar, or interrupted

    def __init__(self, parent=None) -> None:
        self._drag_active = False  # event() can run during the base constructor
        super().__init__(parent)
        self._pressed_session_id: str | None = None
        self._press_pos: QPoint | None = None
        self._detach_emitted = False

    def mousePressEvent(self, event) -> None:
        index = self.tabAt(event.position().toPoint())
        session_id = self.tabData(index) if index >= 0 else None
        self._pressed_session_id = session_id if isinstance(session_id, str) else None
        self._press_pos = event.position().toPoint()
        self._detach_emitted = False
        super().mousePressEvent(event)

    def _is_dragged_out(self, pos: QPoint) -> bool:
        """A pressed tab is held at ``pos`` (bar coordinates), outside the bar: a release detaches it."""
        return (
            self._pressed_session_id is not None
            and self._press_pos is not None
            and not self.rect().contains(pos)
            and (pos - self._press_pos).manhattanLength() >= QApplication.startDragDistance()
        )

    def _end_drag(self) -> None:
        if self._drag_active:
            self._drag_active = False
            self.drag_ended.emit()

    def mouseMoveEvent(self, event) -> None:
        super().mouseMoveEvent(event)
        if event.buttons() & Qt.LeftButton and self._is_dragged_out(event.position().toPoint()):
            self._drag_active = True
            self.drag_moved.emit(event.globalPosition().toPoint())
        else:
            self._end_drag()

    def event(self, event) -> bool:
        # The release may never arrive here (Alt+Tab, a dialog, the bar hidden meanwhile).
        if event.type() in (QEvent.Type.Hide, QEvent.Type.WindowDeactivate):
            self._end_drag()
        return super().event(event)

    def mouseReleaseEvent(self, event) -> None:
        session_id = self._pressed_session_id
        self._end_drag()  # before the drop is resolved: the hint must be gone by then
        if (
            session_id is not None
            and not self._detach_emitted
            and self._is_dragged_out(event.position().toPoint())
            and event.button() == Qt.LeftButton
        ):
            self._detach_emitted = True
            self.detach_requested.emit(session_id, event.globalPosition().toPoint())
            event.accept()
        else:
            super().mouseReleaseEvent(event)
        self._pressed_session_id = None
        self._press_pos = None
