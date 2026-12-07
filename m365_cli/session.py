"""The per-project store (~/.m365/projects/<key>/): sessions (transcripts, handoffs), project memory (MEMORY.md),
plans/specs/skills. Nothing here is ever written into the user's project folder."""
from __future__ import annotations

import datetime as _dt
import json
import os
import re
from dataclasses import asdict, dataclass
from pathlib import Path

from .paths import write_text_lf

SUBDIRS = ("plans", "specs", "skills", "sessions")
ACTIVE, CLOSED, CRASHED = "active", "closed", "crashed"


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

    def to_json(self) -> dict:
        d = asdict(self)
        d.pop("dir")
        return d


def pid_alive(pid: int) -> bool:
    """Is a process with this pid running? (os.kill(pid, 0) is NOT usable on Windows: signal 0 is CTRL_C_EVENT.)"""
    if pid <= 0:
        return False
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes
        PROCESS_QUERY_LIMITED_INFORMATION, STILL_ACTIVE, ERROR_ACCESS_DENIED = 0x1000, 259, 5
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.OpenProcess.restype = wintypes.HANDLE
        k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        k32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        k32.CloseHandle.argtypes = [wintypes.HANDLE]
        h = k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not h:
            return ctypes.get_last_error() == ERROR_ACCESS_DENIED   # exists, but not ours to query
        try:
            code = wintypes.DWORD()
            return bool(k32.GetExitCodeProcess(h, ctypes.byref(code))) and code.value == STILL_ACTIVE
        finally:
            k32.CloseHandle(h)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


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
        info.dir.mkdir(parents=True, exist_ok=True)
        write_text_lf(info.dir / "session.json",
                      json.dumps(info.to_json(), ensure_ascii=False, indent=2) + "\n")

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
        crashed = []
        for info in self.list_sessions(limit=10 ** 9):
            if info.status == ACTIVE:
                if info.pid and info.pid != os.getpid() and pid_alive(info.pid):
                    continue          # still open in another m365-cli process
                info.status = CRASHED
                self.save(info)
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

    def remember(self, text: str, source: str = "user") -> str:
        text = " ".join(str(text).split())
        if not text:
            raise ValueError("Nội dung cần nhớ đang trống.")
        self.ensure()
        line = f"- [{_now().strftime('%Y-%m-%d')}] {text}"
        _append(self.memory_file, line + "\n")
        return line

    def forget(self, pattern: str) -> int:
        if not pattern or not self.memory_file.is_file():
            return 0
        lines = self.memory_file.read_text(encoding="utf-8").splitlines()
        keep = [l for l in lines if pattern not in l]
        removed = len(lines) - len(keep)
        if removed:
            write_text_lf(self.memory_file, "".join(l + "\n" for l in keep))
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
