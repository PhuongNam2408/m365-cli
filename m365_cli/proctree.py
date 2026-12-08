"""Process trees: start a child in its own process group and take the whole tree down (build tools like
west -> cmake -> ninja -> compilers inherit pipes, so killing only the shell leaves readers blocked)."""
from __future__ import annotations

import os
import subprocess


def taskkill_command(pid: int) -> list:
    """Windows: kill a process and every process it started."""
    return ["taskkill", "/F", "/T", "/PID", str(pid)]


def kill_tree(proc) -> None:
    """Kill `proc` and all its descendants (browser, build tools...), then reap it. Windows: taskkill /T;
    POSIX: the whole process group (children are started in their own session, see popen_group)."""
    try:
        if os.name == "nt":
            try:
                subprocess.run(taskkill_command(proc.pid), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                               timeout=30)
            except (OSError, subprocess.SubprocessError):
                pass
        else:
            import signal
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except (OSError, ProcessLookupError):
                pass
        proc.kill()          # the direct child in any case
    except OSError:
        pass
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        pass


def popen_group(argv, **kw) -> subprocess.Popen:
    """subprocess.Popen in its own process group (Windows CREATE_NEW_PROCESS_GROUP, POSIX new session),
    so kill_tree can reach the whole tree."""
    if os.name == "nt":
        kw["creationflags"] = kw.get("creationflags", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x200)
    else:
        kw["start_new_session"] = True
    return subprocess.Popen(argv, **kw)
