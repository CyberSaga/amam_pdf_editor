"""B7 drafts 6a, I-19: Undo/Redo keys queued during a history step are dropped, not replayed.

A verified vector Undo/Redo pumps with ``ExcludeUserInputEvents``, which DEFERS user input; a Ctrl+Z pressed (or
auto-repeated) during a multi-second verification would otherwise start another step the moment the first ends.  This
application event filter drops an Undo/Redo key event (KeyPress and ShortcutOverride, so a QAction shortcut never
fires) whose window-system timestamp precedes the end of the last history step.  Auto-repeat stays on (owner 12-08,
「我想要連續復原」): a repeat stamped after a step ended starts the next step, so a held key undoes one step per
completed verification and stops when released.

The filter is installed on the application only from a step's start until ``_DISARM_MS`` after its end (``arm`` /
``note_step_end``): an application filter is a Python call for EVERY event, so it is not left installed between
steps.  The step's end is read in the window system's event clock: on Windows ``GetTickCount`` (the clock of a
message's time, which Qt hands out as the key event's timestamp); elsewhere no clock is known and only the
controller's running / same-turn guard applies.  Clock equivalence and the 2^32 ms wrap are unverified on a real
keyboard; the real-key acceptance row is the gate (plans/vector-delete-ui-acceptance.md).  A timestamp of 0
(synthesised events, QTest) is unknown and passes.
"""

from __future__ import annotations

import logging
import sys
from collections.abc import Callable

from PySide6.QtCore import QEvent, QObject, Qt, QTimer
from PySide6.QtGui import QKeySequence, QWindow
from PySide6.QtWidgets import QApplication, QWidget

logger = logging.getLogger(__name__)

_DISARM_MS = 1000  # deferred input is delivered in the turns right after the step
_KINDS = (QEvent.Type.KeyPress, QEvent.Type.ShortcutOverride)
_MODS = Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier | Qt.KeyboardModifier.AltModifier
_HISTORY_KEYS = {
    (Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier),
    (Qt.Key.Key_Y, Qt.KeyboardModifier.ControlModifier),
    (Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier),
}


def _window_system_clock() -> Callable[[], int] | None:
    if sys.platform != "win32":
        return None
    try:
        import ctypes

        tick = ctypes.windll.kernel32.GetTickCount  # type: ignore[attr-defined]
        tick.restype = ctypes.c_uint32
        return lambda: int(tick())
    except Exception:  # noqa: BLE001 - no clock: only the controller's guard applies
        return None


def _at_or_before(stamp: int, end: int) -> bool:
    """``stamp <= end`` on the 32-bit millisecond event clock, across its wrap.

    Inclusive: a key deferred during the step can carry the very tick the step ended in (measured 12-08 review probe:
    two of three deferred keys were stamped == end), and the 0 ms settle timer fires before deferred input, so this
    compare is the only guard on that path."""
    return (end - stamp) % 2**32 < 2**31


class HistoryKeyFilter(QObject):
    """Owned by ``PDFController`` (made in ``activate()``), parented to the window, scoped to it."""

    def __init__(self, window: QWidget, clock_ms: Callable[[], int] | None = None) -> None:
        super().__init__(window)  # the window is read back through parent(): no Python reference pins it
        self.clock_ms = clock_ms if clock_ms is not None else _window_system_clock()  # a seam for tests
        self.step_end_stamp: int | None = None  # the last history step's end, in the event clock
        self._installed = False
        self._arm_seq = 0

    def arm(self) -> None:
        """A history step starts: filter the application's events until shortly after it ends."""
        self._arm_seq += 1
        if self._installed:
            return
        app = QApplication.instance()
        if app is not None:
            app.installEventFilter(self)
            self._installed = True

    def note_step_end(self) -> None:
        """A history step ended (success, refusal or failure alike)."""
        clock = self.clock_ms
        try:
            self.step_end_stamp = int(clock()) if clock is not None else None
        except Exception:  # noqa: BLE001
            self.step_end_stamp = None
        seq = self._arm_seq
        QTimer.singleShot(_DISARM_MS, self, lambda: self._disarm(seq))  # dropped if the filter is deleted first

    def _disarm(self, seq: int) -> None:
        if seq != self._arm_seq or not self._installed:
            return  # a newer step re-armed it
        app = QApplication.instance()
        if app is not None:
            app.removeEventFilter(self)
        self._installed = False

    def _targets_window(self, obj: QObject) -> bool:
        window = self.parent()
        if not isinstance(window, QWidget):
            return False
        if isinstance(obj, QWidget):
            return obj.window() is window
        if isinstance(obj, QWindow):
            return obj is window.windowHandle()
        return False

    @staticmethod
    def _is_history_key(event: QEvent) -> bool:
        key = int(event.key())  # type: ignore[attr-defined]
        mods = event.modifiers() & _MODS  # type: ignore[attr-defined]
        if any(int(k) == key and mods == m for k, m in _HISTORY_KEYS):
            return True
        return bool(event.matches(QKeySequence.StandardKey.Undo) or event.matches(QKeySequence.StandardKey.Redo))  # type: ignore[attr-defined]

    def eventFilter(self, obj: QObject, event: QEvent) -> bool:  # noqa: N802 - Qt override
        if event.type() not in _KINDS:
            return False
        try:
            end = self.step_end_stamp
            if end is None or not self._targets_window(obj):
                return False
            stamp = int(event.timestamp())  # type: ignore[attr-defined]
            if stamp and _at_or_before(stamp, end) and self._is_history_key(event):
                event.accept()  # a ShortcutOverride accepted here keeps the QAction shortcut from firing
                logger.debug("history key stamped %s before the last step's end %s: dropped (I-19)", stamp, end)
                return True
        except Exception:  # noqa: BLE001 - a filter never breaks input
            logger.debug("history key filter failed", exc_info=True)
        return False
