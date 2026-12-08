"""Where the program, its bundled files and the user's shared settings live (source tree or PyInstaller onedir)."""
from __future__ import annotations

import contextlib
import errno
import hashlib
import os
import re
import secrets
import sys
import time
from pathlib import Path

REPLACE_RETRIES, REPLACE_WAIT = 20, 0.05     # Windows: os.replace fails while another process has the target open
LOCK_POLL = 0.05
_WINDOWS = os.name == "nt"
_LOCK_BUSY = {errno.EACCES, errno.EAGAIN, errno.EWOULDBLOCK, errno.EDEADLK}

USER_README = """\
# ~/.m365

Thư mục này do m365-cli tạo; mọi trạng thái của công cụ nằm ở đây, KHÔNG nằm trong thư mục dự án của bạn.

- `config.json`: cấu hình chung (config.json cạnh chương trình vẫn được ưu tiên).
- `edge-profile/`: hồ sơ Edge đã đăng nhập Copilot.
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

Đặt biến môi trường M365_HOME để dùng thư mục khác thay cho ~/.m365 (đường dẫn tương đối tính từ thư mục người dùng).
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
    parent folders are created. On failure the temp file is removed and the error raised."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{secrets.token_hex(3)}.tmp")
    f = open(tmp, "xb")                 # exclusive: never another writer's temp file
    try:
        with f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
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
        deadline = time.monotonic() + timeout
        while not _try_lock(fd):
            if time.monotonic() >= deadline:
                raise StoreBusy(f"Kho dự án đang bận (một tiến trình m365-cli khác đang giữ khóa {lock}); "
                                "thử lại sau.")
            time.sleep(LOCK_POLL)
        try:
            yield
        finally:
            try:
                _unlock(fd)
            except OSError:
                pass                     # closing the file below releases it as well
    finally:
        os.close(fd)


def user_dir() -> Path:
    """Per-user store (M365_HOME, else ~/.m365) shared by every project; created on demand. A relative M365_HOME
    is taken from the user's home folder, never from the current folder (that is the user's project)."""
    base = os.environ.get("M365_HOME")
    if base:
        d = Path(os.path.expanduser(base))
        d = (d if d.is_absolute() else Path.home() / d).resolve()
    else:
        d = Path.home() / ".m365"
    d.mkdir(parents=True, exist_ok=True)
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


def profile_dir(cfg: dict) -> Path:
    """Edge profile: cfg["profile_dir"], else an existing .edge-profile next to the program, else per-user."""
    if cfg.get("profile_dir"):
        return Path(cfg["profile_dir"])
    old = app_dir() / ".edge-profile"
    return old if old.exists() else user_dir() / "edge-profile"
