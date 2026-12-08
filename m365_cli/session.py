"""The per-project store (~/.m365/projects/<key>/): sessions (transcripts, handoffs), project memory (MEMORY.md),
plans/specs/skills. Nothing here is ever written into the user's project folder."""
from __future__ import annotations

import codecs
import datetime as _dt
import functools
import hashlib
import json
import os
import re
import unicodedata
from dataclasses import asdict, dataclass
from pathlib import Path

from . import log
from .paths import StoreBusy, backup_path, file_lock, write_bytes_atomic, write_text_atomic, write_text_lf

SUBDIRS = ("plans", "specs", "skills", "sessions")
ACTIVE, CLOSED, CRASHED, BROKEN = "active", "closed", "crashed", "broken"
CRASH_MARK_WAIT = 1.0      # start-up: a session whose lock stays busy this long is in use elsewhere: skipped
PROJECT_LOCK_WAIT = 2.0    # project.json is rewritten by another window right now: leave it to that window
_KEPT: set = set()         # (file, SHA-1 of its bytes) this process already kept a backup of (see _set_aside)
_NOTED: set = set()        # files this process already told the user about (one note per broken file per run)
_BROKEN_SEEN: set = set()  # unreadable session.json files already logged by list_sessions
_log = log.get("store")


STORE_FAILED = "Không ghi được vào kho dự án"
STORE_FAILED_TAIL = "; phiên này tiếp tục nhưng không lưu được lịch sử/bộ nhớ."


class SessionBusy(Exception):
    """The session is open in another m365-cli process that is still running."""


class MemoryChanged(Exception):
    """MEMORY.md changed between what the user confirmed and the moment of the change: nothing was changed."""


_CONTROL = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")      # all but tab, LF, CR


def decode_any(raw: bytes) -> tuple:
    """(text, encoding, cleaned) of a hand-edited text file: UTF-8 (a BOM is dropped), else UTF-16 when it starts
    with a UTF-16 BOM (Notepad's "Unicode"), else cp1258 (Vietnamese ANSI), else latin-1 (never fails). NUL and
    control characters other than tab/newline are removed; cleaned says whether any were."""
    text = enc = None
    try:
        text, enc = raw.decode("utf-8-sig"), "utf-8"
    except UnicodeDecodeError:
        if raw.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
            try:
                text, enc = raw.decode("utf-16"), "utf-16"
            except UnicodeDecodeError:
                pass
    if text is None:
        for name in ("cp1258", "latin-1"):
            try:
                text, enc = raw.decode(name), name
                if name == "cp1258":     # Vietnamese ANSI keeps tone marks as separate combining characters
                    text = unicodedata.normalize("NFC", text)
                break
            except UnicodeDecodeError:
                continue
    clean = _CONTROL.sub("", text)
    return clean, enc, clean != text


def read_text_any(path: Path) -> tuple:
    """(text, encoding used) of a text file in any of the encodings decode_any knows; control characters removed."""
    text, enc, _ = decode_any(Path(path).read_bytes())
    return text, enc


def _guarded(fn):
    """A store write that fails with an OSError never ends the chat: the failure is noted (warned about once)."""
    @functools.wraps(fn)
    def inner(self, *args, **kw):
        try:
            return fn(self, *args, **kw)
        except OSError as ex:
            self._failed(fn.__name__, ex)
            return None
    return inner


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
    closed_reason: str = ""       # "empty": its window ended before any exchange, closed at the next start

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
    info.closed_reason = ""


def owned_elsewhere(info: SessionInfo) -> bool:
    """Active in another process that is still running (the same process, not a reused pid)."""
    return (info.status == ACTIVE and bool(info.pid) and info.pid != os.getpid()
            and pid_alive(info.pid, info.pid_start))


def is_empty(info: SessionInfo) -> bool:
    """Nothing to continue: no exchange, no Copilot turn, no title, chat URL or handoff, and no transcript, turns or
    handoff file (its window was closed or killed right after it started). Unsure: not empty."""
    if info.requests or info.turns or info.title or info.chat_url or info.last_handoff:
        return False
    try:
        return not any((info.dir / name).exists() for name in ("transcript.md", "turns.jsonl", "handoff.md"))
    except OSError:
        return False


def keep_newest_lines(lines: list, limit_chars: int) -> str:
    """The newest (last) lines that fit in limit_chars, one per line. When older lines are left out, a first line
    says how many: "(… đã bỏ N dòng cũ hơn)"; with no room even for that, the note cut to the limit."""
    n = len(lines)
    tail = [0] * (n + 1)                  # tail[i]: characters of lines[i:], one newline each
    for i in range(n - 1, -1, -1):
        tail[i] = tail[i + 1] + len(lines[i]) + 1
    if tail[0] - 1 <= limit_chars:
        return "\n".join(lines)
    for dropped in range(1, n + 1):
        head = f"(… đã bỏ {dropped} dòng cũ hơn)"
        if len(head) + tail[dropped] <= limit_chars:
            return "\n".join([head] + lines[dropped:])
    return f"(… đã bỏ {n} dòng cũ hơn)"[:limit_chars]


def _append(path: Path, text: str) -> None:
    # newline="" keeps "\n" as is on every OS; closing the file flushes it to disk right away
    Path(path).parent.mkdir(parents=True, exist_ok=True)       # the store may have been deleted meanwhile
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
        self.memory_warning = ""          # MEMORY.md was not clean UTF-8; the caller shows it and clears it
        self.notices: list = []           # one-off notes (a broken file set aside, ...); the caller shows and clears
        self.last_backup = None           # where forget put the old MEMORY.md
        self._memory_warned = False
        self._store_warning = ""
        self._store_warned = False
        self._used_marked = False
        self._made = False                # ensure() made (or found) the store once: it vanishing later is news

    # ---------------------------------------------------------- warnings
    def _warn_store(self, text: str) -> None:
        """The one warning about a failing or vanished store; later ones are not shown again (every one is logged)."""
        _log.warning(text)
        if not self._store_warned:
            self._store_warned = True
            self._store_warning = text

    def _failed(self, what: str, ex: Exception) -> None:
        self._warn_store(f"{STORE_FAILED} ({what}: {ex}; {self.memory_dir}){STORE_FAILED_TAIL}")

    def store_warning(self) -> str:
        """The warning that a store write failed (or the store was deleted), once (then empty)."""
        w, self._store_warning = self._store_warning, ""
        return w

    def take_memory_warning(self) -> str:
        w, self.memory_warning = self.memory_warning, ""
        return w

    def take_notices(self) -> list:
        n, self.notices = self.notices, []
        return n

    def _set_aside(self, path: Path, why: str) -> None:
        """Keep a copy of a broken file next to it (.bak, .bak2, ...; an earlier backup stays) and leave a note. Once
        per process for the same bytes of the same file: a rewrite that keeps failing, a second store object or a
        revived store never piles up .bak2, .bak3, ... copies of one broken file."""
        where = os.path.normcase(os.path.abspath(path))
        try:
            raw = Path(path).read_bytes()
            key = (where, hashlib.sha1(raw).hexdigest())
            if key in _KEPT:
                return
            bak = backup_path(path)
            write_bytes_atomic(bak, raw)
            _KEPT.add(key)
            note = f"{path.name} {why}; bản cũ giữ ở {bak}."
        except OSError as ex:
            note = f"{path.name} {why}; không giữ được bản cũ ({ex})."
        _log.warning(f"{path}: {note}")
        if where not in _NOTED:            # one note per file per run; the log has every one
            _NOTED.add(where)
            self.notices.append(note)

    def _revive(self, folder: Path) -> None:
        """A store write finds its folder gone (the user deleted the store while we run): make it again, once warned."""
        if folder.is_dir():
            return
        if self.memory_dir.is_dir():
            self._warn_store(f"{STORE_FAILED} (thư mục đã bị xóa khi đang chạy, đã tạo lại; nội dung cũ không còn: "
                             f"{folder}){STORE_FAILED_TAIL}")
        else:
            self._made = True             # the session folder was in it: the whole store went (ensure warns)
            self.ensure()
        folder.mkdir(parents=True, exist_ok=True)

    # ---------------------------------------------------------------- layout
    @property
    def sessions_dir(self) -> Path:
        return self.memory_dir / "sessions"

    @property
    def memory_file(self) -> Path:
        return self.memory_dir / "MEMORY.md"

    def ensure(self) -> None:
        if self._made and not self.memory_dir.is_dir():     # deleted while we run (remember, new_session, ...)
            self._warn_store(f"{STORE_FAILED} (thư mục đã bị xóa khi đang chạy, đã tạo lại; nội dung cũ không còn: "
                             f"{self.memory_dir}){STORE_FAILED_TAIL}")
            self._used_marked = False
        try:
            self.memory_dir.mkdir(parents=True, exist_ok=True)
            self._made = True
            for d in SUBDIRS:
                (self.memory_dir / d).mkdir(exist_ok=True)
            self._write_project_json()
        except OSError as ex:
            self._failed("ensure", ex)

    def _write_project_json(self) -> None:
        """project.json: created once, last_used refreshed the first time this store object is ensured. Read,
        repaired and written under its lock, so two windows never set a broken file aside at once; when another
        window keeps the lock for PROJECT_LOCK_WAIT seconds the file is left to it."""
        if self.project_path is None:
            return
        p = self.memory_dir / "project.json"
        try:
            with file_lock(p, timeout=PROJECT_LOCK_WAIT):
                self._update_project_json(p)
        except StoreBusy:
            pass                      # another window is writing it right now; it records the same folder

    def _update_project_json(self, p: Path) -> None:
        data = {}
        try:
            loaded = json.loads(p.read_text(encoding="utf-8"))
            if not isinstance(loaded, dict):
                raise ValueError("không phải đối tượng JSON")
            data = loaded
        except FileNotFoundError:
            pass
        except OSError:
            return                    # cannot be read now (busy?): leave it alone, never replace what we have not seen
        except ValueError as ex:      # garbage: kept as project.json.bak, then written again
            self._set_aside(p, f"hỏng ({ex}); đã tạo lại")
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
                (self.sessions_dir / sid).mkdir(parents=True)
                break
            except FileExistsError:
                n += 1
                sid = f"{base}-{n}"
            except OSError as ex:     # the store cannot be written: the session still runs, just unrecorded
                self._failed("new_session", ex)
                break
        info = SessionInfo(id=sid, dir=self.sessions_dir / sid, title=title,
                           created=_stamp(now), updated=_stamp(now))
        self.save(info)
        return info

    @_guarded
    def save(self, info: SessionInfo) -> None:
        self._revive(info.dir)
        write_text_lf(info.dir / "session.json",
                      json.dumps(info.to_json(), ensure_ascii=False, indent=2) + "\n")

    def claim(self, info: SessionInfo, take_over: bool = False) -> None:
        """Open `info` in this process, checked under the session's lock against session.json as it is now: when
        another process that still runs has it open, SessionBusy (nothing is written). take_over=True: the caller
        has seen the owner recorded in `info` and may displace it (it is gone, or the user agreed to take the
        session over); a different live owner, a window that claimed the session since, still raises SessionBusy.
        `info` takes the file's other fields first, so nothing written meanwhile is lost; a session.json that is
        missing or unreadable now is written again from `info`. A store that cannot be written at all (the lock
        file cannot be made): the same check on the file as it reads now, then the session opens in memory only."""
        try:
            with file_lock(info.dir / "session.json"):
                try:
                    now = self.load(info.id)
                except FileNotFoundError:
                    now = None
                except (ValueError, TypeError) as ex:          # a corrupt file: keep it, then write it again
                    self._set_aside(info.dir / "session.json", f"hỏng ({ex}); đã ghi lại")
                    now = None
                except OSError as ex:                          # unreadable now (open elsewhere?): not "unowned"
                    raise StoreBusy(f"Không đọc được session.json của phiên {info.id} lúc này ({ex}); "
                                    "thử lại sau. Phiên không bị đổi.")
                self._take(info, now, take_over)
                self.save(info)
        except OSError as ex:       # the store cannot be written at all (read-only): open it in memory only
            try:
                now = self.load(info.id)
            except (OSError, ValueError, TypeError):
                now = None
            self._take(info, now, take_over)       # a live window keeps its session even without the lock
            self._failed("claim", ex)

    @staticmethod
    def _take(info: SessionInfo, now, take_over: bool) -> None:
        """Claim `info` over `now` (session.json as read, or None): SessionBusy while another live process has it
        open, unless take_over and that is the owner the caller saw in `info`; else `info` takes the file's other
        fields and this process owns it."""
        if now is not None:
            seen = (info.pid, info.pid_start)
            if owned_elsewhere(now) and not (take_over and (now.pid, now.pid_start) == seen):
                log.get("session").warning(f"không nhận phiên {info.id}: đang mở ở pid {now.pid}")
                raise SessionBusy(f"Phiên {info.id} đang mở ở cửa sổ khác (pid {now.pid}).")
            for key, value in now.to_json().items():
                setattr(info, key, value)
        claim(info)

    def load(self, session_id: str) -> SessionInfo:
        d = self.sessions_dir / session_id
        data = json.loads((d / "session.json").read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError("không phải đối tượng JSON")
        known = SessionInfo.__dataclass_fields__
        data = {k: v for k, v in data.items() if k in known and k != "dir"}
        data["id"] = session_id
        return SessionInfo(dir=d, **data)

    def list_sessions(self, limit: int = 10, include_broken: bool = False) -> list:
        """The sessions, newest first. A session.json that cannot be read or parsed is left out, or with
        include_broken=True listed as SessionInfo(id, status="broken", title=<the reason>)."""
        try:
            dirs = [d for d in self.sessions_dir.iterdir() if d.is_dir() and (d / "session.json").is_file()]
        except OSError:
            return []
        infos = []
        for d in dirs:
            try:
                infos.append(self.load(d.name))
            except (OSError, ValueError, TypeError, AttributeError) as ex:
                if str(d) not in _BROKEN_SEEN:
                    _BROKEN_SEEN.add(str(d))
                    _log.warning(f"không đọc được {d / 'session.json'} ({type(ex).__name__}: {ex}); phiên bị bỏ qua")
                if include_broken:
                    reason = " ".join(str(ex).split())[:80] or type(ex).__name__
                    infos.append(SessionInfo(id=d.name, dir=d, status=BROKEN, title=reason))

        def key(i: SessionInfo):
            m = re.match(r"^(\d{8}-\d{6})(?:-(\d+))?$", i.id)
            return (m.group(1), int(m.group(2) or 1)) if m else (i.id, 0)
        infos.sort(key=key, reverse=True)
        return infos[:limit]

    def mark_crashed_sessions(self) -> list:
        """Active sessions whose process is gone become crashed (returned, so the start can offer them). One with
        nothing in it (is_empty: its window ended right after it started) is closed quietly instead, with
        closed_reason "empty", and never offered. Each is checked again under its lock, as the file is now: a window
        may have claimed it since the listing; a lock still busy after CRASH_MARK_WAIT seconds means another window
        works with that session right now, and it is skipped (the start never waits long)."""
        crashed = []
        for info in self.list_sessions(limit=10 ** 9):
            if info.status != ACTIVE or owned_elsewhere(info):
                continue              # closed, crashed, or still open in another m365-cli process
            try:
                with file_lock(info.dir / "session.json", timeout=CRASH_MARK_WAIT):
                    info = self.load(info.id)
                    if info.status != ACTIVE or owned_elsewhere(info):
                        continue
                    if is_empty(info):
                        info.status, info.closed_reason, info.pid, info.pid_start = CLOSED, "empty", 0, 0
                        self.save(info)
                        log.get("session").info(f"phiên {info.id} trống (cửa sổ của nó tắt ngay sau khi mở): "
                                                "đóng lặng lẽ (closed_reason empty)")
                        continue
                    pid = info.pid
                    info.status = CRASHED
                    self.save(info)
                    log.get("session").info(f"phiên {info.id} bị ngắt (tiến trình pid {pid} không còn chạy)")
            except (OSError, ValueError, TypeError, StoreBusy) as ex:
                log.get("session").debug(f"bỏ qua phiên {info.id} khi đánh dấu bị ngắt: {type(ex).__name__}: {ex}")
                continue              # unreadable now, or busy: another process is working with it
            crashed.append(info.id)
        return crashed

    def touch(self, info: SessionInfo) -> None:
        info.updated = _stamp(_now())
        self.save(info)

    @_guarded
    def append_turn(self, info: SessionInfo, sent: str, reply: str, secs: float) -> None:
        self._revive(info.dir)
        rec = {"time": _stamp(_now()), "sent": sent, "reply": reply, "secs": round(secs, 3)}
        _append(info.dir / "turns.jsonl", json.dumps(rec, ensure_ascii=False) + "\n")

    @_guarded
    def append_exchange(self, info: SessionInfo, user: str, answer: str, turns: int, secs: float,
                        tools: list) -> None:
        self._revive(info.dir)
        hhmm = _now().strftime("%H:%M")
        tool_line = ("Công cụ: " + ", ".join(tools) + "\n\n") if tools else ""
        _append(info.dir / "transcript.md",
                f"## Bạn ({hhmm})\n\n{user}\n\n"
                f"## Copilot ({hhmm}, {turns} lượt, {secs:.1f} s)\n\n{tool_line}{answer}\n\n")

    @_guarded
    def write_handoff(self, info: SessionInfo, text: str) -> None:
        self._revive(info.dir)
        write_text_lf(info.dir / "handoff.md", text)
        info.last_handoff = _stamp(_now())
        self.save(info)

    # --------------------------------------------------------------- memory
    def _memory_text(self) -> str:
        """MEMORY.md as text, in whatever encoding the user's editor saved it (decode_any); the first time it is
        not clean UTF-8 a warning is set (memory_warning). "" when there is none or it cannot be read."""
        try:
            raw = self.memory_file.read_bytes()
        except OSError:
            return ""
        text, enc, cleaned = decode_any(raw)
        if (enc != "utf-8" or cleaned) and not self._memory_warned:
            self._memory_warned = True
            what = f"được đọc như {enc}" if enc != "utf-8" else "có NUL/ký tự điều khiển (đã bỏ khi đọc)"
            self.memory_warning = (f"MEMORY.md không phải UTF-8 sạch ({what}"
                                   + (", đã bỏ NUL/ký tự điều khiển" if cleaned and enc != "utf-8" else "")
                                   + "); sẽ chuyển sang UTF-8 ở lần ghi tới, bản gốc giữ ở MEMORY.md.bak.")
            _log.warning(f"{self.memory_file}: {self.memory_warning}")
        return text

    def read_memory(self, limit_chars: int = 4000) -> str:
        return keep_newest_lines([l for l in self._memory_text().splitlines() if l.strip()], limit_chars)

    def remember(self, text: str, raise_errors: bool = True) -> str:
        """Append one dated line to MEMORY.md under its lock (a last line without a newline gets one first, so the
        new line never merges into the user's). A MEMORY.md that is not clean UTF-8 is converted now: the original
        bytes stay in MEMORY.md.bak (.bak2, ... when that exists). A failing write: OSError, or with
        raise_errors=False only the warning (store_warning) and "" returned."""
        text = " ".join(str(text).split())
        if not text:
            raise ValueError("Nội dung cần nhớ đang trống.")
        self.ensure()
        line = f"- [{_now().strftime('%Y-%m-%d')}] {text}"
        try:
            with file_lock(self.memory_file):        # one writer at a time: never inside forget's rewrite
                try:
                    raw = self.memory_file.read_bytes()
                except FileNotFoundError:
                    raw = b""
                body, enc, cleaned = decode_any(raw)
                if enc == "utf-8" and not cleaned:
                    _append(self.memory_file, ("" if not raw or raw.endswith((b"\n", b"\r")) else "\n") + line + "\n")
                else:
                    bak = backup_path(self.memory_file)
                    write_bytes_atomic(bak, raw)
                    write_text_atomic(self.memory_file, "".join(l + "\n" for l in body.splitlines()) + line + "\n")
                    self.notices.append(f"MEMORY.md đã chuyển sang UTF-8; bản gốc ({enc}) giữ ở {bak}.")
                    _log.warning(f"{self.memory_file} đã chuyển sang UTF-8; bản gốc ({enc}) giữ ở {bak}")
        except OSError as ex:
            self._failed("remember", ex)
            if raise_errors:
                raise
            return ""
        return line

    def memory_matches(self, pattern: str) -> list:
        """The MEMORY.md lines that contain pattern."""
        if not pattern or not self.memory_file.is_file():
            return []
        return [l for l in self._memory_text().splitlines() if pattern in l]

    def forget(self, pattern: str, expected: list = None) -> int:
        """Remove the MEMORY.md lines that contain pattern; the file as it was is kept as MEMORY.md.bak first
        (last_backup says where; for a file that is not clean UTF-8 the first free .bak name, so the original bytes
        survive). Under MEMORY.md's lock (a remember in another window waits) and with atomic writes: a kill leaves
        the old file or the new one, and a whole backup. expected: the lines the user confirmed; when the lines that
        match now differ, MemoryChanged and nothing is changed."""
        self.last_backup = None
        if not pattern or not self.memory_file.is_file():
            return 0
        with file_lock(self.memory_file):
            try:
                data = self.memory_file.read_bytes()
            except FileNotFoundError:
                return 0
            body, enc, cleaned = decode_any(data)
            lines = body.splitlines()
            keep = [l for l in lines if pattern not in l]
            removed = len(lines) - len(keep)
            if expected is not None and [l for l in lines if pattern in l] != list(expected):
                raise MemoryChanged("MEMORY.md đã đổi từ lúc bạn xác nhận (có cửa sổ khác ghi vào).")
            if removed:
                bak = self.memory_dir / "MEMORY.md.bak"
                if enc != "utf-8" or cleaned:
                    bak = backup_path(self.memory_file)
                write_bytes_atomic(bak, data)
                write_text_atomic(self.memory_file, "".join(l + "\n" for l in keep))
                self.last_backup = bak
                _log.info(f"forget: xóa {removed} dòng khỏi MEMORY.md, bản cũ ở {bak}")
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
