"""Which processes run, and since when (the lowest layer: paths, log and session all use it, it uses none of them).
A (pid, start time) pair names one process for good: a pid alone can be reused, most quickly on Windows."""
from __future__ import annotations

import os


def _kernel32():
    import ctypes
    from ctypes import wintypes
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.OpenProcess.restype = wintypes.HANDLE
    k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    k32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    k32.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(wintypes.FILETIME)] * 4
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    return k32


def _probe_nt(pid: int) -> tuple:
    """Windows: (running, creation time) through one OpenProcess handle. Access denied: the process exists but
    its creation time cannot be read. (os.kill(pid, 0) is NOT usable on Windows: signal 0 is CTRL_C_EVENT.)"""
    import ctypes
    from ctypes import wintypes
    PROCESS_QUERY_LIMITED_INFORMATION, STILL_ACTIVE, ERROR_ACCESS_DENIED = 0x1000, 259, 5
    k32 = _kernel32()
    h = k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not h:
        return ctypes.get_last_error() == ERROR_ACCESS_DENIED, None
    try:
        code = wintypes.DWORD()
        if not k32.GetExitCodeProcess(h, ctypes.byref(code)) or code.value != STILL_ACTIVE:
            return False, None
        created, exited, kernel, user = (wintypes.FILETIME() for _ in range(4))
        if not k32.GetProcessTimes(h, ctypes.byref(created), ctypes.byref(exited), ctypes.byref(kernel),
                                   ctypes.byref(user)):
            return True, None
        return True, (created.dwHighDateTime << 32) | created.dwLowDateTime
    finally:
        k32.CloseHandle(h)


def _stat_start(stat: str):
    """Field 22 (start time, clock ticks since boot) of a /proc/<pid>/stat line; None if it is not there. The name
    in field 2 is in parentheses and may itself hold spaces and ')'."""
    try:
        return int(stat.rsplit(")", 1)[1].split()[19])
    except (IndexError, ValueError):
        return None


def _probe_posix(pid: int) -> tuple:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False, None
    except PermissionError:
        pass                      # exists, but not ours to signal
    except OSError:
        return False, None
    try:
        with open(f"/proc/{pid}/stat", encoding="utf-8", errors="replace") as f:   # Linux; elsewhere: unknown
            return True, _stat_start(f.read())
    except OSError:
        return True, None


def _probe(pid: int) -> tuple:
    """(is a process with this pid running, its start time as an opaque number or None when unreadable)."""
    return _probe_nt(pid) if os.name == "nt" else _probe_posix(pid)


def process_start(pid: int) -> int:
    """Start time of a running process, to be stored next to its pid (0 when unknown)."""
    alive, start = _probe(pid)
    return start if alive and start else 0


def pid_alive(pid: int, start: int = 0) -> bool:
    """Is the process that recorded (pid, start) still running? A pid now held by a process that started at
    another time was reused (Windows recycles pids quickly): not alive. start 0 (session.json from before this
    field) or a start time that cannot be read: the pid alone decides."""
    if pid <= 0:
        return False
    alive, now = _probe(pid)
    return alive and not (start and now is not None and now != start)
