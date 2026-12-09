"""Process trees: start a child in its own process group and take the whole tree down (build tools like
west -> cmake -> ninja -> compilers inherit pipes, so killing only the shell leaves readers blocked)."""
from __future__ import annotations

import os
import subprocess


def taskkill_command(pid: int) -> list:
    """Windows: kill a process and every process it started."""
    return ["taskkill", "/F", "/T", "/PID", str(pid)]


CREATE_NO_WINDOW = 0x08000000
TASKKILL_WAIT = 30.0
REAP_WAIT = 10.0
SLICE = 0.25


def _wait_through_ctrl_c(proc, seconds: float) -> tuple:
    """Wait up to `seconds` for proc to end, in short slices, going on through Ctrl+C presses.
    (ended, interrupted): ended is False when the time ran out; interrupted when a Ctrl+C came meanwhile."""
    import time
    deadline = time.monotonic() + seconds
    interrupted = False
    while True:
        try:
            left = deadline - time.monotonic()
            if left <= 0:
                return False, interrupted
            proc.wait(timeout=min(SLICE, left))
            return True, interrupted
        except subprocess.TimeoutExpired:
            continue
        except KeyboardInterrupt:
            interrupted = True


def kill_tree(proc) -> None:
    """Kill `proc` and all its descendants (browser, build tools...), then reap it. Windows: taskkill /T;
    POSIX: the whole process group (children are started in their own session, see popen_group).
    A Ctrl+C pressed meanwhile does not cut this short (a killed taskkill would leave the build tools running):
    the kill is finished first, then the KeyboardInterrupt is raised."""
    interrupted = False
    try:
        if os.name == "nt":
            killer = None
            try:      # its own process group and no console: the user's Ctrl+C cannot reach taskkill itself
                killer = subprocess.Popen(taskkill_command(proc.pid), stdin=subprocess.DEVNULL,
                                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                          creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x200)
                                          | getattr(subprocess, "CREATE_NO_WINDOW", CREATE_NO_WINDOW))
            except (OSError, ValueError):
                pass
            except KeyboardInterrupt:
                interrupted = True
            if killer is not None:
                ended, again = _wait_through_ctrl_c(killer, TASKKILL_WAIT)
                interrupted = interrupted or again
                if not ended:
                    try:
                        killer.kill()
                    except OSError:
                        pass
        else:
            import signal
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except (OSError, ProcessLookupError):
                pass
        try:
            proc.kill()          # the direct child in any case
        except OSError:
            pass
    except KeyboardInterrupt:
        interrupted = True
        try:
            proc.kill()
        except OSError:
            pass
    _, again = _wait_through_ctrl_c(proc, REAP_WAIT)
    if interrupted or again:
        raise KeyboardInterrupt


def popen_group(argv, **kw) -> subprocess.Popen:
    """subprocess.Popen in its own process group (Windows CREATE_NEW_PROCESS_GROUP, POSIX new session),
    so kill_tree can reach the whole tree."""
    if os.name == "nt":
        kw["creationflags"] = kw.get("creationflags", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x200)
    else:
        kw["start_new_session"] = True
    return subprocess.Popen(argv, **kw)
