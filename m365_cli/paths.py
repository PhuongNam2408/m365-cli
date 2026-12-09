"""Where the program, its bundled files and the user's shared settings live (source tree or PyInstaller onedir)."""
from __future__ import annotations

import contextlib
import errno
import hashlib
import json
import os
import re
import secrets
import stat
import sys
import time
from pathlib import Path

from . import log
from .procinfo import pid_alive, process_start

REPLACE_RETRIES, REPLACE_WAIT = 20, 0.05     # Windows: os.replace fails while another process has the target open
LOCK_POLL = 0.05
LOCK_LOG_WAIT = 2.0         # a store lock waited for longer than this is logged
INSTANCE_WAIT = 1.0         # a busy Edge profile is tried this long: a window that is just ending (or was killed and
                            # whose lock Windows has not dropped yet) lets go meanwhile
_WINDOWS = os.name == "nt"
_LOCK_BUSY = {errno.EACCES, errno.EAGAIN, errno.EWOULDBLOCK, errno.EDEADLK}

USER_README = """\
# ~/.m365

Thư mục này do m365-cli tạo; mọi trạng thái của công cụ nằm ở đây, KHÔNG nằm trong thư mục dự án của bạn.

- `config.json`: cấu hình chung (config.json cạnh chương trình vẫn được ưu tiên).
- `edge-profile/`: hồ sơ Edge đã đăng nhập Copilot.
- `logs/`: log chẩn đoán, mỗi lần chạy một file `m365-cli-<ngày>-<giờ>-<pid>.log` (giữ 30 file mới nhất, tối đa
  50 MB); không có nội dung trò chuyện trừ khi đặt mức DEBUG.
- `bugreports/`: các gói `m365-cli bugreport` / `/bug` (file zip để báo lỗi).
- `skills/<tên>/SKILL.md`: skill của bạn, dùng cho mọi dự án.
- `.m365-cli-cache/`: chỉ mục tài liệu (--docs).
- `projects/<tên-thư-mục>-<băm>/`: kho riêng của từng dự án:
  - `project.json`: đường dẫn thật của dự án, lần dùng cuối.
  - `config.json`: cấu hình riêng dự án (tùy chọn: docs, read_roots, model).
  - `MEMORY.md`: bộ nhớ dự án;  `tasks.json`: danh sách việc.
  - `plans/`, `specs/`, `skills/`: plan, thiết kế và skill của dự án (Copilot truy cập bằng `m365:plans/...`).
  - `sessions/<YYYYMMDD-HHMMSS>/`: log từng phiên (session.json, transcript.md, turns.jsonl, handoff.md).
  - `*.lock`: khóa ghi, để nhiều cửa sổ m365-cli dùng chung kho an toàn (cứ để nguyên). File `.*.tmp` sót lại khi
    tool bị tắt ngang lúc đang ghi thì xóa được.
- `edge-profile.m365.lock` (+ `.json`): mỗi hồ sơ Edge chỉ một m365-cli dùng mỗi lúc; file này cho biết cửa sổ nào
  đang dùng (cứ để nguyên, tiến trình bị tắt ngang cũng không làm kẹt khóa).

Đặt biến môi trường M365_HOME để dùng thư mục khác thay cho ~/.m365 (đường dẫn tương đối tính từ thư mục người dùng);
hồ sơ Edge khi đó cũng nằm trong thư mục ấy (trừ khi config.json đặt profile_dir). Đừng chạy m365-cli bên trong thư
mục này: nó không phải một dự án.
"""


def _frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


def app_dir() -> Path:
    """Source: the repo root. Frozen: the folder holding the executable."""
    if _frozen():
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


def resource_dir() -> Path:
    """Bundled read-only files (selectors.json, skills). Frozen: PyInstaller's _MEIPASS, else the app dir."""
    if _frozen() and getattr(sys, "_MEIPASS", None):
        return Path(sys._MEIPASS)
    return app_dir()


def write_bytes_atomic(path: Path, data: bytes) -> None:
    """Replace `path` with `data` in one step: a reader, or a process killed in the middle, finds the old file or the
    new one, never a part. The bytes go to a temp file of its own in the same folder (.<name>.<pid>.<6 hex>.tmp),
    flushed and fsynced, which then replaces the target. On Windows os.replace fails with PermissionError while
    another process has the target open: retried up to REPLACE_RETRIES times, REPLACE_WAIT seconds apart. Missing
    parent folders are created. A `path` that is a symlink is written through to its target (the link stays a link),
    and a file that is replaced keeps its permission bits (not the temp file's default). On failure the temp file
    is removed and the error raised."""
    path = Path(path)
    if path.is_symlink():
        path = Path(os.path.realpath(path))
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        mode = None if _WINDOWS else stat.S_IMODE(os.stat(path).st_mode)
    except OSError:
        mode = None                     # a new file: the default mode
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{secrets.token_hex(3)}.tmp")
    f = open(tmp, "xb")                 # exclusive: never another writer's temp file
    try:
        with f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        if mode is not None:
            os.chmod(tmp, mode)
        for attempt in range(REPLACE_RETRIES + 1):
            try:
                os.replace(tmp, path)
                break
            except PermissionError:
                if attempt == REPLACE_RETRIES:
                    raise
                time.sleep(REPLACE_WAIT)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def write_text_atomic(path: Path, text: str, encoding: str = "utf-8") -> None:
    """write_bytes_atomic of the text exactly as given (no newline translation, like newline="")."""
    write_bytes_atomic(path, text.encode(encoding))


def backup_path(path: Path) -> Path:
    """A backup name of `path` that does not exist yet: <name>.bak, then .bak2, .bak3, ... (an earlier backup is
    never overwritten)."""
    path, n = Path(path), 1
    while True:
        cand = path.with_name(path.name + (".bak" if n == 1 else f".bak{n}"))
        if not cand.exists():
            return cand
        n += 1


def write_text_lf(path: Path, text: str) -> None:
    """UTF-8 write that keeps LF as is on every OS (Path.write_text(newline=) only exists from Python 3.10); atomic."""
    write_text_atomic(path, text)


class StoreBusy(RuntimeError):
    """Another process kept a store file locked for longer than file_lock's timeout."""


def _try_lock(fd: int) -> bool:
    """Take the OS lock of an open lock file without waiting; False while another process holds it."""
    try:
        if _WINDOWS:
            import msvcrt
            os.lseek(fd, 0, os.SEEK_SET)        # msvcrt.locking locks from the current position: always byte 0
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except OSError as ex:
        if ex.errno in _LOCK_BUSY:
            return False
        raise


def _unlock(fd: int) -> None:
    if _WINDOWS:
        import msvcrt
        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
    else:
        import fcntl
        fcntl.flock(fd, fcntl.LOCK_UN)


@contextlib.contextmanager
def file_lock(path: Path, timeout: float = 10.0):
    """Hold an OS lock on <path>.lock (created when missing, left in place) while the block runs, so that the
    read-modify-writes of `path` by several m365-cli processes happen one at a time. The OS drops the lock of a
    process that dies, so a crash never leaves the store locked. Polled every LOCK_POLL seconds; still busy after
    `timeout` seconds: StoreBusy. Not re-entrant: a process must not take the same lock twice."""
    lock = Path(path).with_name(Path(path).name + ".lock")
    lock.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(str(lock), os.O_RDWR | os.O_CREAT, 0o666)
    try:
        began = time.monotonic()
        deadline = began + timeout
        while not _try_lock(fd):
            if time.monotonic() >= deadline:
                log.get("store").warning(f"khóa {lock} vẫn bận sau {timeout:g}s")
                raise StoreBusy(f"Kho dự án đang bận (một tiến trình m365-cli khác đang giữ khóa {lock}); "
                                "thử lại sau.")
            time.sleep(LOCK_POLL)
        waited = time.monotonic() - began
        if waited > LOCK_LOG_WAIT:
            log.get("store").info(f"chờ khóa {lock.name} {waited:.1f}s")
        try:
            yield
        finally:
            try:
                _unlock(fd)
            except OSError:
                pass                     # closing the file below releases it as well
    finally:
        os.close(fd)


class UserDirError(OSError):
    """The user dir (M365_HOME, else ~/.m365) cannot be used: it names a file, or it cannot be created."""


def user_dir() -> Path:
    """Per-user store (M365_HOME, else ~/.m365) shared by every project; created on demand. A relative M365_HOME
    is taken from the user's home folder, never from the current folder (that is the user's project). A folder that
    cannot be made (a file has that name, no permission): UserDirError with a Vietnamese message."""
    base = os.environ.get("M365_HOME")
    if base:
        d = Path(os.path.expanduser(base))
        d = (d if d.is_absolute() else Path.home() / d).resolve()
    else:
        d = Path.home() / ".m365"
    try:
        d.mkdir(parents=True, exist_ok=True)
    except OSError as ex:
        if d.exists() and not d.is_dir():
            if base:
                raise UserDirError(f"M365_HOME trỏ tới một file, không phải thư mục: {d}. Hãy đặt M365_HOME là một "
                                   "thư mục (hoặc bỏ biến này để dùng ~/.m365).") from ex
            raise UserDirError(f"{d} là một file, không phải thư mục: m365-cli cần thư mục này cho cấu hình và kho dự "
                               "án. Hãy đổi tên file đó, hoặc đặt M365_HOME là một thư mục khác.") from ex
        raise UserDirError(f"Không tạo được thư mục người dùng của m365-cli ({d}): {ex}. Kiểm tra quyền ghi, hoặc "
                           "đặt M365_HOME là một thư mục khác.") from ex
    readme = d / "README.md"
    if not readme.exists():
        try:
            write_text_lf(readme, USER_README)
        except OSError:
            pass
    return d


def project_key(ws: Path) -> str:
    """<folder name, [A-Za-z0-9._-] only, <= 40 chars, else "project"> + "-" + 10 hex chars of the SHA-1 of the
    normalised path (resolved, os.path.normcase, no trailing separator): the same folder spelled differently on
    Windows gives the same key, two different folders with one name give two keys."""
    p = Path(ws).resolve()
    norm = os.path.normcase(str(p)).rstrip("\\/") or os.path.normcase(str(p))
    name = re.sub(r"[^A-Za-z0-9._-]", "", p.name)[:40].strip(".") or "project"
    return name + "-" + hashlib.sha1(norm.encode("utf-8", "replace")).hexdigest()[:10]


def project_store(ws: Path, home: Path | None = None) -> Path:
    """The store of a project folder: <user dir>/projects/<key> (not created here)."""
    return (Path(home) if home is not None else user_dir()) / "projects" / project_key(ws)


def config_path() -> Path:
    """config.json next to the program (current install) if it exists, else the per-user one."""
    local = app_dir() / "config.json"
    return local if local.exists() else user_dir() / "config.json"


def inside_user_dir(folder: Path) -> bool:
    """`folder` is the user dir or lies inside it: the tool's own folder, never a project. Both paths resolved and
    compared with os.path.normcase (on Windows one folder spelled in another case is the same folder)."""
    ud = os.path.normcase(str(user_dir().resolve())).rstrip("\\/")
    p = os.path.normcase(str(Path(folder).resolve())).rstrip("\\/")
    return p == ud or p.startswith(ud + os.sep)


def legacy_profile() -> Path:
    """The Edge profile of older installs: .edge-profile next to the program."""
    return app_dir() / ".edge-profile"


def profile_dir(cfg: dict) -> Path:
    """Edge profile: cfg["profile_dir"]; else, with the default user dir, an existing .edge-profile next to the
    program (older installs); else <user dir>/edge-profile. With M365_HOME set the profile lives in that folder
    unless the config names one: a relocated store (a test run, a job's home) never shares the program's profile."""
    if cfg.get("profile_dir"):
        return Path(cfg["profile_dir"])
    old = legacy_profile()
    return old if not os.environ.get("M365_HOME") and old.exists() else user_dir() / "edge-profile"


def _when(since) -> str:
    """'HH:MM' of a 'YYYY-MM-DD HH:MM:SS' stamp, with the date when it is not today; '' when unreadable."""
    try:
        t = time.strptime(str(since), "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return ""
    day = time.strftime("%Y-%m-%d", t)
    return time.strftime("%H:%M", t) + ("" if day == time.strftime("%Y-%m-%d") else time.strftime(" ngày %d/%m/%Y", t))


def instance_busy_message(holder: dict) -> str:
    """The refusal of a start whose Edge profile another m365-cli holds (holder: InstanceLock.acquire's answer)."""
    parts = []
    if holder.get("pid"):
        parts.append(f"pid {holder['pid']}")
    if holder.get("cwd"):
        parts.append(f"thư mục {holder['cwd']}")
    since = _when(holder.get("since")) if holder.get("since") else ""
    if since:
        parts.append(f"từ {since}")
    who = ", ".join(parts) if parts else "không đọc được pid và thư mục của nó"
    return (f"m365-cli đang chạy ở cửa sổ khác ({who}). Mỗi Edge profile chỉ dùng được cho một m365-cli mỗi lúc: "
            "hãy dùng cửa sổ đó, hoặc /exit ở đó rồi chạy lại.")


PROFILE_HELD = "giữ Edge profile"     # the INFO log line of the process that took the profile lock (startup.take_profile);
                                     # the job runner and the test plan look for it in a job's diagnostic log


class InstanceLock:
    """One m365-cli per Edge profile (a profile can be open in one browser process only). An OS lock on
    <profile_dir>.m365.lock, a sibling of the profile folder (never inside it: that folder is Edge's), held while
    this process may use the browser; the OS drops it when the process ends in any way, so a killed holder never
    blocks anyone. Right after locking, the holder writes who it is to <profile_dir>.m365.lock.json ({"pid",
    "start", "cwd", "since"}; a side file because on Windows the locked byte cannot be read by others): only the
    refusal message uses it, a stale one decides nothing."""

    def __init__(self, profile: Path):
        p = Path(profile).resolve()            # a profile reached through a link or junction: one lock
        self.path = p.with_name(p.name + ".m365.lock")
        self.info_path = p.with_name(p.name + ".m365.lock.json")
        self._fd = None

    def acquire(self, cwd=None, wait: float = INSTANCE_WAIT):
        """None: this process holds the profile now (also when it already did). Else who holds it: a dict with
        "pid", "start", "cwd", "since" (None where it cannot be told). A busy lock is tried for `wait` seconds.
        OSError when the lock file cannot be made. cwd: the folder named to others (default: the current one)."""
        if self._fd is not None:
            return None
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(str(self.path), os.O_RDWR | os.O_CREAT, 0o666)
        locked = False
        try:
            deadline = time.monotonic() + wait
            while not locked:
                locked = _try_lock(fd)
                if not locked:
                    if time.monotonic() >= deadline:
                        break
                    time.sleep(LOCK_POLL)
        finally:
            if not locked:
                os.close(fd)
        if not locked:
            return self.holder()
        self._fd = fd
        self._note(cwd)
        return None

    def _note(self, cwd) -> None:
        try:
            where = str(cwd) if cwd is not None else os.getcwd()
        except OSError:
            where = ""
        data = {"pid": os.getpid(), "start": process_start(os.getpid()), "cwd": where,
                "since": time.strftime("%Y-%m-%d %H:%M:%S")}
        try:
            write_text_atomic(self.info_path, json.dumps(data, ensure_ascii=False) + "\n")
        except OSError:
            pass                    # only another start's refusal message would miss the details

    def holder(self) -> dict:
        """Who holds the lock, as the holder wrote it; the details of a process that no longer runs (a holder
        killed before it wrote them, a file left over) are not given."""
        out = {"pid": None, "start": None, "cwd": None, "since": None}
        try:
            data = json.loads(self.info_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return out
        if not isinstance(data, dict):
            return out
        pid, start = data.get("pid"), data.get("start")
        start = start if isinstance(start, int) and not isinstance(start, bool) else None
        if isinstance(pid, int) and not isinstance(pid, bool) and pid_alive(pid, start or 0):
            out.update(pid=pid, start=start)
            for key in ("cwd", "since"):
                if isinstance(data.get(key), str):
                    out[key] = data[key]
        return out

    def release(self) -> None:
        """Let go of the profile (nothing when not held). The details go first, while still locked, so they are
        never the next holder's."""
        fd, self._fd = self._fd, None
        if fd is None:
            return
        try:
            os.unlink(self.info_path)
        except OSError:
            pass                    # Windows: another process is reading it; stale details decide nothing
        try:
            _unlock(fd)
        except OSError:
            pass                    # closing the file below releases it as well
        os.close(fd)
