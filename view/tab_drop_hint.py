"""The marker over a window's document tab bar while a tab dragged from another window would merge there."""
from __future__ import annotations

from PySide6.QtCore import QPoint, QRect, Qt
from PySide6.QtGui import QRegion
from PySide6.QtWidgets import QLabel, QWidget


class TabDropHint(QLabel):
    """A top-level strip, because the target's own tab bar may be covered by the window the drag
    started in.  It takes neither focus nor mouse input.  Colours: theme QSS (QLabel#tabDropHint)."""

    def __init__(self, parent: QWidget) -> None:
        super().__init__(
            parent,
            Qt.WindowType.ToolTip
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.WindowTransparentForInput
            | Qt.WindowType.WindowDoesNotAcceptFocus,
        )
        self.setObjectName("tabDropHint")
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setWindowOpacity(0.9)

    def show_at(self, zone: QRect, text: str) -> None:
        self.setText(text)
        if self.geometry() != zone or not self.isVisible():
            self.clearMask()
            self.setGeometry(zone)
        if not self.isVisible():
            self.show()
            self.raise_()

    def open_hole_at(self, global_pos: QPoint) -> None:
        """Let a window query at ``global_pos`` see what is under the strip.  The hole is as small as
        the pointer's tip, which covers it; hiding or moving the strip for each query flickers."""
        tip = QRect(0, 0, 3, 3)
        tip.moveCenter(self.mapFromGlobal(global_pos))
        self.setMask(QRegion(self.rect()) - QRegion(tip))
