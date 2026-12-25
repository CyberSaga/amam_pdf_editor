"""Process-level facts without psutil: handles, GUI objects, private memory, child processes, plaintext files."""
from __future__ import annotations

import ctypes
import sys
from pathlib import Path


def usage() -> dict[str, int]:
    """Handle, GDI, USER counts and private bytes (KiB) of this process; empty where the calls do not exist."""
    if sys.platform != "win32":
        return {}
    from ctypes import wintypes

    class Counters(ctypes.Structure):
        _fields_ = [("cb", wintypes.DWORD), ("faults", wintypes.DWORD), *(
            (name, ctypes.c_size_t) for name in (
                "peak_set", "set", "peak_paged", "paged", "peak_nonpaged", "nonpaged", "pagefile", "peak_pagefile", "private"))]

    kernel, user = ctypes.WinDLL("kernel32"), ctypes.WinDLL("user32")
    kernel.GetCurrentProcess.restype = wintypes.HANDLE
    me = wintypes.HANDLE(kernel.GetCurrentProcess())
    count = wintypes.DWORD()
    kernel.GetProcessHandleCount(me, ctypes.byref(count))
    memory = Counters(cb=ctypes.sizeof(Counters))
    kernel.K32GetProcessMemoryInfo(me, ctypes.byref(memory), memory.cb)
    return {"handles": count.value, "gdi": user.GetGuiResources(me, 0), "user": user.GetGuiResources(me, 1),
            "private_kib": memory.private // 1024}


def _processes() -> dict[int, tuple[int, int, str]]:
    """Process id -> (parent id, start in 100 ns ticks, name) of every live process, as one list of the kernel.

    The parent id is the one recorded at the start of the process.  The start is not read with ``GetProcessTimes``: that
    must open the process, which Windows refuses for services and elevated programs (127 of 285 on one machine)."""
    from ctypes import wintypes

    class Text(ctypes.Structure):
        _fields_ = [("length", wintypes.USHORT), ("room", wintypes.USHORT), ("at", ctypes.c_void_p)]

    class Row(ctypes.Structure):  # SYSTEM_PROCESS_INFORMATION, as far as it is read here
        _fields_ = [("next", wintypes.ULONG), ("threads", wintypes.ULONG), ("reserved", ctypes.c_byte * 24),
                    ("born", ctypes.c_longlong), ("user", ctypes.c_longlong), ("kernel", ctypes.c_longlong),
                    ("name", Text), ("priority", wintypes.LONG), ("pid", ctypes.c_void_p), ("ppid", ctypes.c_void_p)]

    query, needed = ctypes.WinDLL("ntdll").NtQuerySystemInformation, wintypes.ULONG(1 << 20)
    while True:
        buffer = ctypes.create_string_buffer(needed.value + (1 << 16))
        status = query(5, buffer, len(buffer), ctypes.byref(needed)) & 0xFFFFFFFF
        if status != 0xC0000004:  # STATUS_INFO_LENGTH_MISMATCH: the list has grown, ``needed`` says to what
            break
    if status:
        raise OSError(f"the process list could not be read: {status:#x}")
    out, at = {}, 0
    while True:
        row = Row.from_buffer(buffer, at)
        name = ctypes.wstring_at(row.name.at, row.name.length // 2) if row.name.at else ""
        out[row.pid or 0] = (row.ppid or 0, row.born, name)
        if not row.next:
            return out
        at += row.next


def children(parent: int) -> list[str]:
    """``name (id)`` of the live child processes of ``parent``, a live process.

    Windows keeps the parent id of a process after that parent ended, and gives the id to a new process.  A process that
    is older than ``parent`` therefore belongs to an earlier owner of the id."""
    if sys.platform != "win32":
        return []
    running = _processes()
    since = running[parent][1]
    return [f"{name} ({pid})" for pid, (owner, born, name) in running.items() if owner == parent and born >= since]


def plaintext_pdfs(directory: Path) -> list[str]:
    """Files under ``directory`` that hold an unencrypted PDF (names only)."""
    out = []
    for path in directory.rglob("*"):
        try:
            if not path.is_file():
                continue
            data = path.read_bytes()
        except OSError:
            continue
        if b"%PDF-" in data[:4096] and b"/Encrypt" not in data:
            out.append(path.name)
    return out
