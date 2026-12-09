"""Diagnostic log (spec §1): one file per process, <user dir>/logs/m365-cli-YYYYMMDD-HHMMSS-<pid>.log (UTF-8), so
concurrent windows never share or rotate a file another process holds. Lines: `HH:MM:SS.mmm LEVEL area [session]
message` (the date is in the file name). INFO never holds prompt/reply text or file contents (sizes, names, paths,
commands, timings, notices and errors only); DEBUG adds the first CONTENT_CHARS characters of each request, sent
message and reply. A log that cannot be written never stops the program: one console warning, then no file log.

Every error the user sees gets a code (error_code(): E<HHMMSS>-<4 hex>) on the console line and on its ERROR line."""
from __future__ import annotations

import hashlib
import json
import logging
import os
import platform
import re
import secrets
import sys
import time
from pathlib import Path

VERSION = "1.0.0"
LOG_NAME_RE = re.compile(r"^m365-cli-\d{8}-\d{6}-(\d+)\.log$")
KEEP_FILES, KEEP_BYTES = 30, 50 * 1024 * 1024       # retention of <user dir>/logs at start-up
CONTENT_CHARS = 300                                 # DEBUG: characters kept of a request / message / reply
LEVELS = {"DEBUG": logging.DEBUG, "INFO": logging.INFO, "WARNING": logging.WARNING}
SECRET_KEY_RE = re.compile(r"token|password|secret|cookie|key", re.I)
URL_PASSWORD_RE = re.compile(r"(://[^/\s:@]+:)[^/\s@]+@")
LOG_OFF = "chương trình vẫn chạy nhưng không ghi log"
_OFF = logging.CRITICAL + 10                        # no file log: nothing is even formatted

_root = logging.getLogger("m365")
_root.addHandler(logging.NullHandler())             # never Python's last-resort handler on stderr
_root.propagate = False
_root.setLevel(_OFF)
_handler = None
_session = ""


def _say(text: str) -> None:
    """One console warning (yellow), never an exception."""
    try:
        from .confirm import c
        print(c("Cảnh báo: " + text, "33"), flush=True)
    except Exception:  # noqa: BLE001 - a console that cannot print either
        pass


class _FileHandler(logging.FileHandler):
    """A file handler whose first write failure (disk full, file gone read-only) prints one warning and turns the
    file log off; a record that cannot be formatted (a bug in a log call) or encoded (a lone surrogate in a Windows
    path) is dropped alone, the log goes on."""

    def handleError(self, record) -> None:
        err = sys.exc_info()[1]
        if isinstance(err, UnicodeError) or not isinstance(err, (OSError, ValueError)) or self is not _handler:
            return
        _disable(f"không ghi được vào file log {self.baseFilename} ({err})")


def _disable(why: str) -> None:
    global _handler
    h, _handler = _handler, None
    if h is not None:
        _root.removeHandler(h)
        try:
            h.close()
        except Exception:  # noqa: BLE001
            pass
    _root.setLevel(_OFF)
    _say(f"{why}; {LOG_OFF}.")


class _Formatter(logging.Formatter):
    def format(self, record) -> str:
        t = time.localtime(record.created)
        area = record.name.split(".", 1)[1] if "." in record.name else record.name
        # one physical line per record: every character str.splitlines() breaks on (\r, \x0b, \x0c, \x1c-\x1e, \x85,
        # U+2028/2029, ...) becomes \\n, so no piece of a message can pass for a line of its own
        msg = "\\n".join(record.getMessage().splitlines())
        text = (f"{time.strftime('%H:%M:%S', t)}.{int(record.msecs):03d} {record.levelname:<7} {area:<7} "
                f"[{_session or '-'}] {msg}")
        if record.exc_info:
            text += "\n" + self.formatException(record.exc_info)
        return text


# ------------------------------------------------------------------------------------------------ set up / close
def setup(user_dir: Path, level: str = "INFO", path: Path | None = None) -> Path | None:
    """Log this process to `path`, or to a new file in <user_dir>/logs (then the folder is pruned: the newest
    KEEP_FILES files, at most KEEP_BYTES). Returns the file, or None when it cannot be created (one console warning)."""
    close()
    folder = None
    try:
        if path is None:
            folder = Path(user_dir) / "logs"
            folder.mkdir(parents=True, exist_ok=True)
            path = folder / time.strftime(f"m365-cli-%Y%m%d-%H%M%S-{os.getpid()}.log")
        else:
            path = Path(path)
            path.parent.mkdir(parents=True, exist_ok=True)
        handler = _FileHandler(str(path), mode="a", encoding="utf-8", errors="backslashreplace")
    except OSError as ex:
        _say(f"không tạo được file log trong {folder or Path(path).parent} ({ex}); {LOG_OFF}.")
        return None
    global _handler
    handler.setFormatter(_Formatter())
    _handler = handler
    _root.addHandler(handler)
    set_level(level)
    if folder is not None:
        prune(folder, own=path)
    return path


def set_level(level: str) -> None:
    if _handler is not None:
        _root.setLevel(LEVELS.get(str(level or "").strip().upper(), logging.INFO))


def close() -> None:
    """Stop logging to the file (it is closed: a temp folder holding it can be removed, also on Windows)."""
    global _handler, _session
    h, _handler = _handler, None
    _session = ""
    _root.setLevel(_OFF)
    if h is not None:
        _root.removeHandler(h)
        try:
            h.close()
        except Exception:  # noqa: BLE001
            pass


def current_path() -> Path | None:
    return Path(_handler.baseFilename) if _handler is not None else None


def get(area: str) -> logging.Logger:
    return logging.getLogger("m365." + area)


def set_session(session_id: str) -> None:
    global _session
    _session = session_id or ""


def level_for(cfg: dict) -> str:
    """M365_CLI_LOG, else "log_level" of config.json, else INFO (an unknown name: INFO)."""
    want = (os.environ.get("M365_CLI_LOG") or (cfg or {}).get("log_level") or "INFO")
    want = str(want).strip().upper()
    return want if want in LEVELS else "INFO"


def prune(folder: Path, own: Path | None = None) -> None:
    """Keep the newest KEEP_FILES logs (by modification time) within KEEP_BYTES; older ones are deleted. Only files
    named like m365-cli logs inside `folder`; never `own`, never the file of a process still running (its pid is in
    the name), and a file that cannot be deleted (open elsewhere on Windows) is left."""
    from .procinfo import pid_alive
    try:
        files = []
        for p in Path(folder).iterdir():
            m = LOG_NAME_RE.match(p.name)
            if m and p.is_file():
                st = p.stat()
                files.append((st.st_mtime, p.name, p, st.st_size, int(m.group(1))))
    except OSError:
        return
    files.sort(key=lambda f: (f[0], f[1]), reverse=True)
    total, cut = 0, False
    for i, (_, _, p, size, pid) in enumerate(files):
        if own is not None and p == Path(own):
            total += size
            continue
        if not cut and i < KEEP_FILES and total + size <= KEEP_BYTES:
            total += size
            continue
        cut = True
        if pid != os.getpid() and pid_alive(pid):
            continue                     # another window may still write it
        try:
            p.unlink()
        except OSError:
            pass


# ------------------------------------------------------------------------------------------------ errors
def error_code() -> str:
    return "E" + time.strftime("%H%M%S") + "-" + secrets.token_hex(2)


def _one_line(text) -> str:
    return " ".join(str(text).split())


def why(exc: BaseException) -> str:
    """The reason to show for an exception: str(exc), or its class name when that is empty (never an empty reason)."""
    text = str(exc)
    return text if text.strip() else type(exc).__name__


def exc_text(exc: BaseException) -> str:
    """What a log line may say of an exception: its log_text when it has one (a BackendError that carries words of
    Copilot's reply on the screen), else why(exc). Every log site that formats an exception uses this."""
    return getattr(exc, "log_text", None) or why(exc)


def report(area: str, message: str, exc: BaseException | None = None) -> str:
    """Log an ERROR line with a new code (and the traceback when exc is given); returns the code."""
    code = error_code()
    info = (type(exc), exc, exc.__traceback__) if exc is not None else None
    safe = getattr(exc, "log_text", None)
    if safe and exc is not None:                                  # the exception's own text is not for the log: say log_text instead
        if str(exc):                                              # ("".replace would put safe between every character)
            message = message.replace(str(exc), safe)
        try:
            info = (type(exc), type(exc)(safe), exc.__traceback__)
        except Exception:  # noqa: BLE001 - an exception class that wants other arguments
            info = (type(exc), BaseException(safe), exc.__traceback__)
    get(area).error(f"{code} {_one_line(message)}", exc_info=info)
    return code


def error_line(area: str, text: str, exc: BaseException | None = None) -> str:
    """The console line of an error the user sees: `text (mã E…)`, the same code on its ERROR log line."""
    return f"{text} (mã {report(area, text, exc)})"


def unexpected(exc: BaseException, area: str = "agent") -> str:
    """An exception nobody expected (a bug): logged with its traceback under a code; returns the console message."""
    first = ((getattr(exc, "log_text", None) or str(exc)).strip().splitlines() or [""])[0]
    one = _one_line(f"{type(exc).__name__}: {first}" if first else type(exc).__name__)[:200]
    code = report(area, f"Lỗi không mong muốn: {one}", exc)
    where = current_path()
    return (f"Lỗi không mong muốn (mã {code}): {one}. Chi tiết trong log: {where or '(không có file log)'}. "
            f'Chạy "m365-cli bugreport" để gom thông tin.')


def clip(text) -> str:
    """The first CONTENT_CHARS characters (for DEBUG lines only)."""
    return str(text)[:CONTENT_CHARS]


# ------------------------------------------------------------------------------------------------ about this run
def redact(value):
    """A copy of a config value with every value under a key holding token/password/secret/cookie/key as ***, and
    the password of every ://user:password@ inside a string value as ***."""
    if isinstance(value, dict):
        return {k: "***" if SECRET_KEY_RE.search(str(k)) else redact(v) for k, v in value.items()}
    if isinstance(value, list):
        return [redact(v) for v in value]
    if isinstance(value, str):
        return URL_PASSWORD_RE.sub(r"\1***@", value)
    return value


def build_id() -> str:
    """What code runs: source → 10 hex of the SHA-1 of the package's .py files; exe → its modification time."""
    from . import paths
    try:
        if paths._frozen():
            return time.strftime("exe %Y-%m-%d %H:%M", time.localtime(Path(sys.executable).stat().st_mtime))
        h = hashlib.sha1()
        pkg = Path(__file__).resolve().parent
        for p in sorted(pkg.rglob("*.py")):
            h.update(p.relative_to(pkg).as_posix().encode("utf-8") + b"\0" + p.read_bytes())
        return h.hexdigest()[:10]
    except OSError:
        return "?"


def running_from() -> str:
    from . import paths
    return f"m365-cli.exe {sys.executable}" if paths._frozen() else f"mã nguồn {paths.app_dir()}"


def about_head() -> str:
    """`m365-cli 2.0 (bản …) · Python … · <OS>`: who wrote a log or a bug report."""
    return f"m365-cli {VERSION} (bản {build_id()}) · Python {platform.python_version()} · {platform.platform()}"


def config_json(cfg: dict) -> str:
    return json.dumps(redact(cfg or {}), ensure_ascii=False, sort_keys=True, default=str)


def started(cfg: dict, args=None, root: Path | None = None, extra: str = "") -> None:
    """Set the level from the config / M365_CLI_LOG and write the start line (one line, area start)."""
    from . import paths
    set_level(level_for(cfg))
    parts = [about_head(), running_from(), f"pid {os.getpid()}"]
    try:
        parts.append(f"cwd {os.getcwd()}")
    except OSError:
        pass
    if root is not None:
        try:
            parts.append(f"dự án {root} (khóa {paths.project_key(root)}, kho {paths.project_store(root)})")
        except OSError:
            pass
    try:
        parts.append(f"thư mục người dùng {paths.user_dir()}")
    except OSError:
        pass
    if args is not None:
        flags = {k: getattr(args, k, None) for k in ("command", "model", "resume", "new", "yes", "shell", "headless")}
        prompt = getattr(args, "prompt", None)
        parts.append("lệnh " + " ".join(f"{k}={v}" for k, v in flags.items() if v not in (None, False))
                     + (f" -p ({len(prompt)} ký tự)" if prompt else "")
                     + (f" docs={len(args.docs)}" if getattr(args, "docs", None) else ""))
    headless = getattr(args, "headless", None)
    headless = cfg.get("headless", False) if headless is None else headless
    parts.append(f"trình duyệt {cfg.get('browser_channel', 'msedge')}"
                 + (" (backend giả của test)" if os.environ.get("M365_CLI_FAKE_BACKEND") else ""))
    try:
        parts.append(f"profile {paths.profile_dir(cfg)}")
    except OSError:
        pass
    parts.append(f"headless={headless} window={cfg.get('window', 'normal')}")
    parts.append(f"tự động={'có' if os.environ.get('M365_CLI_UNATTENDED') == '1' else 'không'}")
    parts.append(f"log {level_for(cfg)}")
    if extra:
        parts.append(extra)
    parts.append(f"cấu hình {config_json(cfg)}")
    get("start").info(" · ".join(parts))


START_CANCELLED = "Đã hủy khi đang khởi động."
EXIT_CANCELLED = 130


def run(user_dir: Path, body) -> int:
    """A command under the log: set it up, body() gives the exit code; an exception nobody expected ends in one
    message with a code (exit 1), never a traceback. A Ctrl+C that the command does not handle itself (the first
    moments of start-up: config, the start line, the legacy-profile notice) ends in START_CANCELLED, exit 130.
    The file is closed at the end."""
    from .confirm import c
    setup(user_dir, level_for({}))
    try:
        return body()
    except KeyboardInterrupt:
        try:
            get("start").info("hủy bằng Ctrl+C khi đang khởi động")
            print(c("\n" + START_CANCELLED, "33"))
        except KeyboardInterrupt:      # a second press while this runs: still one clean ending
            pass
        return EXIT_CANCELLED
    except Exception as ex:  # noqa: BLE001 - a bug anywhere in the command
        print(c(unexpected(ex, "start"), "31"))
        return 1
    finally:
        close()
