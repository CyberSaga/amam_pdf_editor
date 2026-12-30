"""Real mouse and keyboard input for the app under test, plus reads of its state.

Input goes through Win32 ``SendInput``, so the app receives it exactly as it receives a user's.  Two
guards keep it inside the app: nothing is sent unless the foreground window belongs to the app's
process, and a click or drag is refused unless every point of it is over one of the app's windows.
State is read through the host's command channel (``App.ev``), never through input.
"""
from __future__ import annotations

import ctypes
import json
import socket
import time
from ctypes import wintypes
from pathlib import Path
from typing import Any

_user32: Any = None  # loaded by the first ``App``, so the module imports on any platform


def _load_user32() -> None:
    """Load user32 and declare every function this module calls (PITFALLS: an undeclared ctypes
    call truncates handles without an error)."""
    global _user32
    if _user32 is not None:
        return
    _user32 = ctypes.WinDLL("user32", use_last_error=True)
    _user32.SetProcessDpiAwarenessContext.argtypes = [ctypes.c_void_p]
    _user32.SetProcessDpiAwarenessContext.restype = wintypes.BOOL
    _user32.WindowFromPoint.argtypes = [wintypes.POINT]
    _user32.WindowFromPoint.restype = wintypes.HWND
    _user32.GetForegroundWindow.argtypes = []
    _user32.GetForegroundWindow.restype = wintypes.HWND
    _user32.SetForegroundWindow.argtypes = [wintypes.HWND]
    _user32.SetForegroundWindow.restype = wintypes.BOOL
    _user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    _user32.GetWindowThreadProcessId.restype = wintypes.DWORD
    _user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    _user32.GetWindowTextW.restype = ctypes.c_int
    _user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    _user32.GetClassNameW.restype = ctypes.c_int
    _user32.SetCursorPos.argtypes = [ctypes.c_int, ctypes.c_int]
    _user32.SetCursorPos.restype = wintypes.BOOL
    _user32.SendInput.argtypes = [wintypes.UINT, ctypes.c_void_p, ctypes.c_int]
    _user32.SendInput.restype = wintypes.UINT


NATIVE_DIALOG_CLASS = "#32770"
_MOUSE_MOVE, _LEFT_DOWN, _LEFT_UP, _RIGHT_DOWN, _RIGHT_UP, _WHEEL = 0x1, 0x2, 0x4, 0x8, 0x10, 0x800
_KEY_EXTENDED, _KEY_UP, _KEY_UNICODE = 0x1, 0x2, 0x4
_BUTTONS = {"l": (_LEFT_DOWN, _LEFT_UP), "r": (_RIGHT_DOWN, _RIGHT_UP)}
_VK = {
    "ctrl": 0x11, "shift": 0x10, "alt": 0x12, "enter": 0x0D, "esc": 0x1B, "tab": 0x09, "delete": 0x2E, "back": 0x08,
    "home": 0x24, "end": 0x23, "left": 0x25, "right": 0x27, "up": 0x26, "down": 0x28, "pgdn": 0x22, "pgup": 0x21,
    "f2": 0x71, "f3": 0x72, "f4": 0x73, "f5": 0x74,
}
_EXTENDED_KEYS = frozenset({0x2E, 0x24, 0x23, 0x25, 0x27, 0x26, 0x28, 0x22, 0x21})


class MouseInput(ctypes.Structure):
    _fields_ = [
        ("dx", wintypes.LONG), ("dy", wintypes.LONG), ("mouseData", wintypes.DWORD), ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.c_size_t),
    ]


class KeybdInput(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD), ("wScan", wintypes.WORD), ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


class InputUnion(ctypes.Union):
    _fields_ = [("mi", MouseInput), ("ki", KeybdInput)]


class Input(ctypes.Structure):
    _fields_ = [("type", wintypes.DWORD), ("u", InputUnion)]


class InputRefused(RuntimeError):
    """The app was not in front, or the point was not over it: nothing was sent."""


class AppError(RuntimeError):
    """The expression raised inside the app, or the app did not answer."""


def _mouse(flags: int, data: int = 0) -> Input:
    item = Input(0)
    item.u.mi = MouseInput(0, 0, data & 0xFFFFFFFF, flags, 0, 0)
    return item


def _key(vk: int = 0, scan: int = 0, flags: int = 0) -> Input:
    item = Input(1)
    item.u.ki = KeybdInput(vk, scan, flags, 0, 0)
    return item


def _send(*items: Input) -> None:
    array = (Input * len(items))(*items)
    sent = _user32.SendInput(len(items), ctypes.cast(array, ctypes.c_void_p), ctypes.sizeof(Input))
    if sent != len(items):
        raise InputRefused(f"SendInput sent {sent} of {len(items)} events (another program is blocking input)")


def _window_pid(hwnd: int | None) -> int:
    pid = wintypes.DWORD()
    _user32.GetWindowThreadProcessId(wintypes.HWND(hwnd), ctypes.byref(pid))
    return pid.value


class App:
    """One running app under test."""

    def __init__(self, port: int, token: str, shots_dir: Path) -> None:
        self._port = port
        self._token = token
        self._shots_dir = shots_dir
        self._shot_count = 0
        _load_user32()
        _user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))  # per-monitor v2: positions are real pixels
        self.pid: int = self.ev("os.getpid()")
        self.dpr: float = self.ev("app.primaryScreen().devicePixelRatio()")

    # ---- state ---------------------------------------------------------------------------------------

    def ev(self, code: str) -> Any:
        """Evaluate ``code`` on the app's GUI thread.  Names: ``view``, ``ctl``, ``model``, ``app``,
        ``W``/``C``/``G`` (QtWidgets/QtCore/QtGui), ``keep`` (a dict that outlives the call)."""
        with socket.create_connection(("127.0.0.1", self._port), 5) as conn:
            conn.settimeout(70)
            conn.sendall((json.dumps({"token": self._token, "code": code}) + "\n").encode("utf-8"))
            line = conn.makefile(encoding="utf-8").readline()
        if not line:
            raise AppError("the app closed the connection")
        reply = json.loads(line)
        if "e" in reply:
            raise AppError(reply["e"])
        return reply.get("r")

    def wait(self, code: str, timeout: float = 5.0, every: float = 0.1) -> Any:
        """Poll ``code`` until it is truthy; its last value either way."""
        end = time.monotonic() + timeout
        while True:
            value = self.ev(code)
            if value or time.monotonic() >= end:
                return value
            time.sleep(every)

    def stalls(self) -> list[list[float]]:
        """Event-loop gaps recorded since the last call: ``[unix time, milliseconds]``."""
        return self.ev("(lambda g: (g, stalls.clear())[0])(list(stalls))")

    def dialog(self) -> list[Any] | None:
        """The active modal Qt dialog: ``[class, title, [(widget class, text), ...]]``."""
        return self.ev(
            "(lambda m: m and [type(m).__name__, m.windowTitle(), [(type(q).__name__, (q.text() if hasattr(q, 'text')"
            " else '')[:160]) for q in m.findChildren(W.QWidget) if q.isVisible() and isinstance(q, (W.QLabel,"
            " W.QAbstractButton, W.QLineEdit, W.QComboBox, W.QSpinBox))]])(app.activeModalWidget())"
        )

    def foreground(self) -> tuple[bool, str, str]:
        """``(belongs to the app, window class, window title)`` of the foreground window."""
        hwnd = _user32.GetForegroundWindow()
        title = ctypes.create_unicode_buffer(200)
        cls = ctypes.create_unicode_buffer(200)
        _user32.GetWindowTextW(hwnd, title, 200)
        _user32.GetClassNameW(hwnd, cls, 200)
        return _window_pid(hwnd) == self.pid, cls.value, title.value

    def native_dialog_open(self) -> bool:
        owned, cls, _title = self.foreground()
        return owned and cls == NATIVE_DIALOG_CLASS

    def shot(self, name: str) -> str:
        from PIL import ImageGrab

        self._shot_count += 1
        path = self._shots_dir / f"{self._shot_count:03d}_{name}.png"
        ImageGrab.grab().save(path)
        return str(path)

    def toasts(self) -> list[str]:
        """The short messages shown over the page area now.  They fade: read them right after the action."""
        return self.ev(TOASTS)

    def screen(self, page: int, x0: float, y0: float, x1: float, y1: float) -> Any:
        """What the screen shows of a rectangle of the 0-based ``page`` (PDF points), as a PIL image.
        Take one before and one after a step and compare them with ``changed_share``."""
        from PIL import ImageGrab

        corners = (*self.page_point(page, x0, y0), *self.page_point(page, x1, y1))
        return ImageGrab.grab(tuple(int(v * self.dpr) for v in corners)).convert("RGB")

    # ---- positions -----------------------------------------------------------------------------------

    def center(self, widget_expr: str) -> list[int]:
        return self.ev(f"(lambda q: (lambda p: [p.x(), p.y()])(q.mapToGlobal(q.rect().center())))({widget_expr})")

    def page_point(self, page: int, x: float, y: float) -> list[int]:
        """Screen position of the PDF point ``(x, y)`` on the 0-based ``page``."""
        return self.ev(
            "(lambda g, s, c: (lambda q: [q.x(), q.y()])(g.viewport().mapToGlobal(g.mapFromScene(C.QPointF("
            f"(view.page_x_positions[{page}] if c else 0) + {x} * s, (view.page_y_positions[{page}] if c else 0)"
            f" + {y} * s)))))(view.graphics_view, view._render_scale, view.continuous_pages)"
        )

    def viewport(self) -> list[int]:
        """``[left, top, width, height]`` of the page area on screen."""
        return self.ev(
            "(lambda v: (lambda p: [p.x(), p.y(), v.width(), v.height()])(v.mapToGlobal(v.rect().topLeft())))"
            "(view.graphics_view.viewport())"
        )

    def viewport_center(self) -> list[int]:
        left, top, width, height = self.viewport()
        return [left + width // 2, top + height // 2]

    # ---- input ---------------------------------------------------------------------------------------

    def front(self) -> None:
        if _window_pid(_user32.GetForegroundWindow()) == self.pid:
            return
        hwnd = self.ev("int((app.activeModalWidget() or view).winId())")
        _send(_key(_VK["alt"]), _key(_VK["alt"], 0, _KEY_UP))  # lets this process take the foreground
        _user32.SetForegroundWindow(wintypes.HWND(hwnd))
        time.sleep(0.3)
        if _window_pid(_user32.GetForegroundWindow()) != self.pid:
            raise InputRefused("the app is not the foreground window; no input sent")

    def _over_app(self, x: float, y: float) -> None:
        hwnd = _user32.WindowFromPoint(wintypes.POINT(int(x * self.dpr), int(y * self.dpr)))
        if _window_pid(hwnd) != self.pid:
            raise InputRefused(f"point {x:.0f},{y:.0f} is not over the app; no input sent")

    def _move(self, x: float, y: float) -> None:
        _user32.SetCursorPos(int(x * self.dpr), int(y * self.dpr))
        _send(_mouse(_MOUSE_MOVE))
        time.sleep(0.03)

    def click(self, x: float, y: float, button: str = "l", count: int = 1, wait: float = 0.4) -> None:
        self.front()
        self._over_app(x, y)
        self._move(x, y)
        down, up = _BUTTONS[button]
        for _ in range(count):
            _send(_mouse(down))
            time.sleep(0.03)
            _send(_mouse(up))
            time.sleep(0.05)
        time.sleep(wait)

    def drag(self, x: float, y: float, x2: float, y2: float, wait: float = 0.5, steps: int = 15) -> None:
        self.front()
        self._over_app(x, y)
        self._over_app(x2, y2)
        self._move(x, y)
        _send(_mouse(_LEFT_DOWN))
        time.sleep(0.08)
        try:
            for i in range(1, steps + 1):
                self._move(x + (x2 - x) * i / steps, y + (y2 - y) * i / steps)
            time.sleep(0.08)
        finally:
            _send(_mouse(_LEFT_UP))
        time.sleep(wait)

    def wheel(self, x: float, y: float, notches: int, ctrl: bool = False, wait: float = 0.4) -> None:
        self.front()
        self._over_app(x, y)
        self._move(x, y)
        if ctrl:
            _send(_key(_VK["ctrl"]))
        try:
            for _ in range(abs(notches)):
                _send(_mouse(_WHEEL, 120 if notches > 0 else -120))
                time.sleep(0.05)
        finally:
            if ctrl:
                _send(_key(_VK["ctrl"], 0, _KEY_UP))
        time.sleep(wait)

    def key(self, combo: str, wait: float = 0.35) -> None:
        """``"ctrl+shift+s"``, ``"f2"``, ``"enter"``: named keys or single characters, joined by ``+``."""
        self.front()
        codes = [_VK.get(part) or ord(part.upper()) for part in combo.split("+")]

        def extended(code: int) -> int:
            return _KEY_EXTENDED if code in _EXTENDED_KEYS else 0

        _send(*[_key(code, 0, extended(code)) for code in codes])
        time.sleep(0.03)
        _send(*[_key(code, 0, _KEY_UP | extended(code)) for code in reversed(codes)])
        time.sleep(wait)

    def type(self, text: str, wait: float = 0.3) -> None:
        self.front()
        for char in text:
            _send(_key(0, ord(char), _KEY_UNICODE), _key(0, ord(char), _KEY_UNICODE | _KEY_UP))
            time.sleep(0.012)
        time.sleep(wait)

    # ---- the app's own controls ----------------------------------------------------------------------

    def ribbon_tab(self, name: str) -> None:
        self.click(
            *self.ev(
                "(lambda t: (lambda i: (lambda p: [p.x(), p.y()])(t.mapToGlobal(t.tabRect(i).center())))"
                f"([t.tabText(k) for k in range(t.count())].index({name!r})))(view.toolbar_tabs.tabBar())"
            )
        )

    def ribbon(self, tab: str, button: str, wait: float = 0.6) -> None:
        """Click the ribbon button with this exact text on this tab."""
        self.ribbon_tab(tab)
        self.click(
            *self.center(
                "[b for b in view.toolbar_tabs.currentWidget().findChildren(W.QToolButton)"
                f" if b.isVisible() and b.text() == {button!r}][0]"
            ),
            wait=wait,
        )

    def tab_of(self, tab_bar_expr: str, index: int, wait: float = 0.8) -> None:
        self.click(
            *self.ev(f"(lambda t: (lambda p: [p.x(), p.y()])(t.mapToGlobal(t.tabRect({index}).center())))({tab_bar_expr})"),
            wait=wait,
        )

    def dialog_button(self, text: str, wait: float = 0.5) -> None:
        """Click the button whose text contains ``text`` in the active modal Qt dialog."""
        self.ev("keep.__setitem__('modal', app.activeModalWidget())")
        self.ev("keep.__setitem__('buttons', keep['modal'].findChildren(W.QAbstractButton))")
        try:
            points = self.ev(
                "[[q.x(), q.y()] for q in [b.mapToGlobal(b.rect().center()) for b in keep['buttons']"
                f" if b.isVisible() and {text!r} in b.text()]]"
            )
        finally:
            self.ev("keep.update(modal=None, buttons=None)")
        if not points:
            raise AppError(f"no button {text!r} in the dialog {self.dialog()}")
        self.click(*points[0], wait=wait)

    def menu_at(self, page: int, x: float, y: float, wait: float = 0.8) -> list[str]:
        """Right-click the page point; the entries of the menu that opened, which stays open."""
        self.click(*self.page_point(page, x, y), button="r", wait=wait)
        return self.ev("[a.text() for m in [app.activePopupWidget()] if m for a in m.actions() if a.text()]")

    def menu_click(self, text: str, wait: float = 0.8) -> None:
        """Click the entry with this exact text in the open menu."""
        point = self.ev(
            "(lambda m: ([(lambda q: [q.x(), q.y()])(m.mapToGlobal(m.actionGeometry(a).center()))"
            f" for a in m.actions() if a.text() == {text!r}] or [None])[0] if m else None)(app.activePopupWidget())"
        )
        if not point:
            raise AppError(f"no entry {text!r} in an open menu")
        self.click(*point, wait=wait)

    def native_dialog(self, path: Path | str, wait: float = 1.5, timeout: float = 6.0) -> None:
        """Type ``path`` into the open Windows file dialog and accept it."""
        end = time.monotonic() + timeout
        while not self.native_dialog_open():
            if time.monotonic() >= end:
                raise AppError(f"no Windows file dialog: foreground {self.foreground()}, Qt dialog {self.dialog()}")
            time.sleep(0.1)
        time.sleep(0.5)
        self.key("alt+n")  # the file name field
        self.key("ctrl+a")
        self.type(str(path))
        self.key("enter", wait)

    def open_file(self, path: Path | str, timeout: float = 20.0) -> None:
        self.key("ctrl+o", 1.0)
        self.native_dialog(path)
        name = Path(path).name
        self.wait(_OPENED.format(name=name), timeout)

    def go_to_page(self, number: int) -> None:
        """Type a 1-based page number into the page box.  Focus stays where the app leaves it."""
        self.click(*self.center("view.page_number_input"), count=2)
        self.key("ctrl+a")
        self.type(str(number))
        self.key("enter", 0.8)

    def set_zoom(self, percent: int) -> None:
        self.click(*self.center("view.zoom_combo.lineEdit()"), count=2)
        self.key("ctrl+a")
        self.type(f"{percent}%")
        self.key("enter", 0.8)

    def focus_page_area(self) -> None:
        """Give keyboard focus back to the page area without input the app could act on."""
        self.ev("view.graphics_view.setFocus()")

    def dismiss(self, tries: int = 4) -> None:
        """Close whatever is open on top (inline editor, Qt dialog, menu) with Esc."""
        for _ in range(tries):
            if not self.ev("bool(app.activeModalWidget() or app.activePopupWidget() or view.text_editor)"):
                return
            self.key("esc", 0.4)

    def page_text(self, page: int) -> str:
        return self.ev(f"model.doc[{page}].get_text()")

    def words(self, page: int) -> list[list[Any]]:
        return self.ev(f"[list(w[:5]) for w in model.doc[{page}].get_text('words')]")


def changed_share(before: Any, after: Any, by: int = 24) -> float:
    """The share (0 to 1) of pixels that differ between two images of the same size by more than
    ``by`` in some channel.  Says whether something was drawn without assuming its colour."""
    from PIL import ImageChops

    if before.size != after.size:
        raise ValueError(f"images of different size: {before.size}, {after.size}")
    red, green, blue = ImageChops.difference(before.convert("RGB"), after.convert("RGB")).split()
    most = ImageChops.lighter(ImageChops.lighter(red, green), blue)
    return sum(most.histogram()[by + 1:]) / (before.width * before.height)


TOASTS = (
    "[l.text() for l in view.graphics_view.viewport().findChildren(W.QLabel)"
    " if l.parent() is view.graphics_view.viewport() and l.isVisible()]"
)
_OPENED = (
    "bool(model.doc) and any({name!r} in view.document_tab_bar.tabText(i) for i in range(view.document_tab_bar.count()))"
)
