"""The per-project store (~/.m365/projects/<key>/): sessions (transcripts, handoffs), project memory (MEMORY.md),
plans/specs/skills. Nothing here is ever written into the user's project folder."""
from __future__ import annotations

import datetime as _dt
import json
import os
import re
from dataclasses import asdict, dataclass
from pathlib import Path

from .paths import StoreBusy, file_lock, write_bytes_atomic, write_text_atomic, write_text_lf

SUBDIRS = ("plans", "specs", "skills", "sessions")
ACTIVE, CLOSED, CRASHED = "active", "closed", "crashed"


class SessionBusy(Exception):
    """The session is open in another m365-cli process that is still running."""


def _now() -> _dt.datetime:
    return _dt.datetime.now()


def _stamp(t: _dt.datetime) -> str:
    return t.strftime("%Y-%m-%d %H:%M:%S")


@dataclass
class SessionInfo:
    id: str
    dir: Path
    title: str = ""
    created: str = ""
    updated: str = ""
    status: str = ACTIVE          # active | closed | crashed
    model: str = ""
    chat_url: str = ""
    requests: int = 0
    turns: int = 0
    copilot_secs: float = 0.0
    last_handoff: str = ""
    pid: int = 0                  # process that has the session open (0 = unknown / old file)
    pid_start: int = 0            # when that process started (0 = unknown / old file): a reused pid is not the owner

    def to_json(self) -> dict:
        d = asdict(self)
        d.pop("dir")
        return d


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


def claim(info: SessionInfo) -> None:
    """The session is open in this process from now on (in memory only). For a session nobody else can own (one
    just created); SessionStore.claim checks the file under its lock first."""
    info.status, info.pid, info.pid_start = ACTIVE, os.getpid(), process_start(os.getpid())


def owned_elsewhere(info: SessionInfo) -> bool:
    """Active in another process that is still running (the same process, not a reused pid)."""
    return (info.status == ACTIVE and bool(info.pid) and info.pid != os.getpid()
            and pid_alive(info.pid, info.pid_start))


def keep_newest_lines(lines: list, limit_chars: int) -> str:
    """The newest (last) lines that fit in limit_chars, one per line. When older lines are left out, a first line
    says how many: "(… đã bỏ N dòng cũ hơn)"; with no room even for that, the note cut to the limit."""
    if sum(len(l) + 1 for l in lines) - 1 <= limit_chars:
        return "\n".join(lines)
    for dropped in range(1, len(lines) + 1):
        kept = lines[dropped:]
        head = f"(… đã bỏ {dropped} dòng cũ hơn)"
        if len(head) + sum(len(l) + 1 for l in kept) <= limit_chars:
            return "\n".join([head] + kept)
    return f"(… đã bỏ {len(lines)} dòng cũ hơn)"[:limit_chars]


def _append(path: Path, text: str) -> None:
    # newline="" keeps "\n" as is on every OS; closing the file flushes it to disk right away
    with open(path, "a", encoding="utf-8", newline="") as f:
        f.write(text)
        f.flush()


class SessionStore:
    """`root` is the project store (paths.project_store(project_path)); `project_path` is the user's folder,
    only recorded in project.json, never written to. `memory_dir` is the store root (name kept for callers)."""

    def __init__(self, root: Path, project_path: Path | None = None):
        self.memory_dir = Path(root)
        self.project_path = Path(project_path).resolve() if project_path is not None else None
        self.config_warning = ""
        self._used_marked = False

    # ---------------------------------------------------------------- layout
    @property
    def sessions_dir(self) -> Path:
        return self.memory_dir / "sessions"

    @property
    def memory_file(self) -> Path:
        return self.memory_dir / "MEMORY.md"

    def ensure(self) -> None:
        self.memory_dir.mkdir(parents=True, exist_ok=True)
        for d in SUBDIRS:
            (self.memory_dir / d).mkdir(exist_ok=True)
        self._write_project_json()

    def _write_project_json(self) -> None:
        """project.json: created once, last_used refreshed the first time this store object is ensured."""
        if self.project_path is None:
            return
        p = self.memory_dir / "project.json"
        data = {}
        try:
            loaded = json.loads(p.read_text(encoding="utf-8"))
            data = loaded if isinstance(loaded, dict) else {}
        except (OSError, ValueError):
            pass
        now = _stamp(_dt.datetime.now())
        want_path = str(self.project_path)
        if self._used_marked and data.get("path") == want_path:
            return
        data.setdefault("created", now)
        data.update(path=want_path, name=self.project_path.name or want_path, last_used=now)
        write_text_lf(p, json.dumps(data, ensure_ascii=False, indent=2) + "\n")
        self._used_marked = True

    @staticmethod
    def list_projects(user_dir: Path) -> list:
        """The projects known under a user dir: dicts (path, key, last_used, sessions), newest use first."""
        out = []
        root = Path(user_dir) / "projects"
        try:
            dirs = [d for d in root.iterdir() if d.is_dir()]
        except OSError:
            return []
        for d in dirs:
            try:
                data = json.loads((d / "project.json").read_text(encoding="utf-8"))
                if not isinstance(data, dict):
                    data = {}
            except (OSError, ValueError):
                data = {}
            try:
                n = sum(1 for x in (d / "sessions").iterdir() if (x / "session.json").is_file())
            except OSError:
                n = 0
            out.append({"path": str(data.get("path", "")), "key": d.name,
                        "last_used": str(data.get("last_used", "")), "sessions": n})
        out.sort(key=lambda r: (r["last_used"], r["key"]), reverse=True)
        return out

    # -------------------------------------------------------------- sessions
    def new_session(self, title: str = "") -> SessionInfo:
        self.ensure()
        now = _now()
        base = now.strftime("%Y%m%d-%H%M%S")
        sid, n = base, 1
        while True:
            try:
                (self.sessions_dir / sid).mkdir()
                break
            except FileExistsError:
                n += 1
                sid = f"{base}-{n}"
        info = SessionInfo(id=sid, dir=self.sessions_dir / sid, title=title,
                           created=_stamp(now), updated=_stamp(now))
        self.save(info)
        return info

    def save(self, info: SessionInfo) -> None:
        write_text_lf(info.dir / "session.json",
                      json.dumps(info.to_json(), ensure_ascii=False, indent=2) + "\n")

    def claim(self, info: SessionInfo, take_over: bool = False) -> None:
        """Open `info` in this process, checked under the session's lock against session.json as it is now: when
        another process that still runs has it open, SessionBusy (nothing is written). take_over=True: the caller
        has seen the owner recorded in `info` and may displace it (it is gone, or the user agreed to take the
        session over); a different live owner, a window that claimed the session since, still raises SessionBusy.
        `info` takes the file's other fields first, so nothing written meanwhile is lost; a session.json that is
        missing or unreadable now is written again from `info`."""
        with file_lock(info.dir / "session.json"):
            try:
                now = self.load(info.id)
            except (OSError, ValueError, TypeError):
                now = None
            if now is not None:
                seen = (info.pid, info.pid_start)
                if owned_elsewhere(now) and not (take_over and (now.pid, now.pid_start) == seen):
                    raise SessionBusy(f"Phiên {info.id} đang mở ở cửa sổ khác (pid {now.pid}).")
                for key, value in now.to_json().items():
                    setattr(info, key, value)
            claim(info)
            self.save(info)

    def load(self, session_id: str) -> SessionInfo:
        d = self.sessions_dir / session_id
        data = json.loads((d / "session.json").read_text(encoding="utf-8"))
        known = SessionInfo.__dataclass_fields__
        data = {k: v for k, v in data.items() if k in known and k != "dir"}
        data["id"] = session_id
        return SessionInfo(dir=d, **data)

    def list_sessions(self, limit: int = 10) -> list:
        if not self.sessions_dir.is_dir():
            return []
        infos = []
        for d in self.sessions_dir.iterdir():
            if d.is_dir() and (d / "session.json").is_file():
                try:
                    infos.append(self.load(d.name))
                except (OSError, ValueError, TypeError):
                    continue

        def key(i: SessionInfo):
            m = re.match(r"^(\d{8}-\d{6})(?:-(\d+))?$", i.id)
            return (m.group(1), int(m.group(2) or 1)) if m else (i.id, 0)
        infos.sort(key=key, reverse=True)
        return infos[:limit]

    def mark_crashed_sessions(self) -> list:
        """Active sessions whose process is gone become crashed. Each is checked again under its lock, as the file
        is now: a window may have claimed it since the listing."""
        crashed = []
        for info in self.list_sessions(limit=10 ** 9):
            if info.status != ACTIVE or owned_elsewhere(info):
                continue              # closed, crashed, or still open in another m365-cli process
            try:
                with file_lock(info.dir / "session.json"):
                    info = self.load(info.id)
                    if info.status != ACTIVE or owned_elsewhere(info):
                        continue
                    info.status = CRASHED
                    self.save(info)
            except (OSError, ValueError, TypeError, StoreBusy):
                continue              # unreadable now, or busy: another process is working with it
            crashed.append(info.id)
        return crashed

    def touch(self, info: SessionInfo) -> None:
        info.updated = _stamp(_now())
        self.save(info)

    def append_turn(self, info: SessionInfo, sent: str, reply: str, secs: float) -> None:
        rec = {"time": _stamp(_now()), "sent": sent, "reply": reply, "secs": round(secs, 3)}
        _append(info.dir / "turns.jsonl", json.dumps(rec, ensure_ascii=False) + "\n")

    def append_exchange(self, info: SessionInfo, user: str, answer: str, turns: int, secs: float,
                        tools: list) -> None:
        hhmm = _now().strftime("%H:%M")
        tool_line = ("Công cụ: " + ", ".join(tools) + "\n\n") if tools else ""
        _append(info.dir / "transcript.md",
                f"## Bạn ({hhmm})\n\n{user}\n\n"
                f"## Copilot ({hhmm}, {turns} lượt, {secs:.1f} s)\n\n{tool_line}{answer}\n\n")

    def write_handoff(self, info: SessionInfo, text: str) -> None:
        write_text_lf(info.dir / "handoff.md", text)
        info.last_handoff = _stamp(_now())
        self.save(info)

    # --------------------------------------------------------------- memory
    def read_memory(self, limit_chars: int = 4000) -> str:
        try:
            text = self.memory_file.read_text(encoding="utf-8")
        except OSError:
            return ""
        return keep_newest_lines([l for l in text.splitlines() if l.strip()], limit_chars)

    def remember(self, text: str) -> str:
        text = " ".join(str(text).split())
        if not text:
            raise ValueError("Nội dung cần nhớ đang trống.")
        self.ensure()
        line = f"- [{_now().strftime('%Y-%m-%d')}] {text}"
        with file_lock(self.memory_file):        # one writer at a time: never inside forget's rewrite
            _append(self.memory_file, line + "\n")
        return line

    def memory_matches(self, pattern: str) -> list:
        """The MEMORY.md lines that contain pattern."""
        if not pattern or not self.memory_file.is_file():
            return []
        return [l for l in self.memory_file.read_text(encoding="utf-8").splitlines() if pattern in l]

    def forget(self, pattern: str) -> int:
        """Remove the MEMORY.md lines that contain pattern; the file as it was is kept as MEMORY.md.bak first.
        Under MEMORY.md's lock (a remember in another window waits) and with atomic writes: a kill leaves the old
        file or the new one, and a whole backup."""
        if not pattern or not self.memory_file.is_file():
            return 0
        with file_lock(self.memory_file):
            try:
                data = self.memory_file.read_bytes()
            except FileNotFoundError:
                return 0
            lines = data.decode("utf-8").splitlines()
            keep = [l for l in lines if pattern not in l]
            removed = len(lines) - len(keep)
            if removed:
                write_bytes_atomic(self.memory_dir / "MEMORY.md.bak", data)
                write_text_atomic(self.memory_file, "".join(l + "\n" for l in keep))
        return removed

    # ---------------------------------------------------------------- config
    def load_project_config(self) -> dict:
        self.config_warning = ""
        p = self.memory_dir / "config.json"
        if not p.is_file():
            return {}
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                raise ValueError("không phải đối tượng JSON")
            return data
        except (OSError, ValueError) as ex:
            self.config_warning = f"Bỏ qua config.json của dự án (không đọc được: {ex})"
            return {}
