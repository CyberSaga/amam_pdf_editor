"""System CPU load over a short window, without psutil (GetSystemTimes)."""
from __future__ import annotations

import ctypes
import time


def _times() -> tuple[int, int]:
    idle, kernel, user = ctypes.c_ulonglong(), ctypes.c_ulonglong(), ctypes.c_ulonglong()
    ctypes.windll.kernel32.GetSystemTimes(ctypes.byref(idle), ctypes.byref(kernel), ctypes.byref(user))
    return idle.value, kernel.value + user.value


def cpu_percent(seconds: float = 1.0) -> float:
    idle0, total0 = _times()
    time.sleep(seconds)
    idle1, total1 = _times()
    total = total1 - total0
    return round(100.0 * (1 - (idle1 - idle0) / total), 1) if total else 0.0


if __name__ == "__main__":
    print(cpu_percent())
