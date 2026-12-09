"""Start-up glue shared by the chat, login and eval commands and the job runner: the folder checks, the Edge profile
(held through paths.InstanceLock, one m365-cli per profile), the backend, Ctrl+C while starting. main.py keeps
the old names importable."""
from __future__ import annotations

import os
import signal
from pathlib import Path

from . import log, paths
from .backends.base import BackendError
from .confirm import c
from .session import SessionStore

EXIT_REFUSED, EXIT_CANCELLED = 2, log.EXIT_CANCELLED   # refused before starting (profile busy, bad folder, bad M365_HOME); Ctrl+C


def make_backend(cfg: dict, args):
    fake = os.environ.get("M365_CLI_FAKE_BACKEND")     # test-only hook: scripted replies, no browser
    if fake:
        from .backends.fake import FakeBackend
        return FakeBackend(fake)
    from .backends.edge import EdgeBackend
    return EdgeBackend(
        url=cfg.get("copilot_url", "https://m365.cloud.microsoft/chat"),
        profile_dir=str(paths.profile_dir(cfg)),
        headless=args.headless if args.headless is not None else cfg.get("headless", False),
        selectors_path=str(paths.resource_dir() / "selectors.json"),
        reply_timeout=cfg.get("reply_timeout_sec", 300),
        reply_hard_cap=cfg.get("reply_hard_cap_sec", 2400),
        max_message_chars=cfg.get("max_message_chars", 15000),
        model=args.model if args.model is not None else cfg.get("model", ""),
        channel=cfg.get("browser_channel", "msedge"),
        window=cfg.get("window", "normal"),
        account=cfg.get("account", ""),
        fallback_models=cfg.get("model_fallbacks", []),
    )


class BreakAsCtrlC:
    """Windows: while the program starts, Ctrl+Break (SIGBREAK, which otherwise ends the process on the spot) cancels
    like Ctrl+C. Does nothing elsewhere, or outside the main thread."""

    def __enter__(self):
        self.sig, self.old = getattr(signal, "SIGBREAK", None), None
        if self.sig is not None:
            try:
                self.old = signal.signal(self.sig, self._interrupt)
            except (ValueError, OSError):
                self.sig = None
        return self

    def __exit__(self, *exc):
        if self.sig is not None:
            try:
                signal.signal(self.sig, self.old if self.old is not None else signal.SIG_DFL)
            except (ValueError, OSError, TypeError):
                pass
        return False

    @staticmethod
    def _interrupt(signum, frame):
        raise KeyboardInterrupt


def user_dir_problem(folder: Path) -> str:
    """Why `folder` cannot be the project: it is the user dir of m365-cli or lies inside it ("" when it can)."""
    if not paths.inside_user_dir(folder):
        return ""
    return (f"Không làm việc trong thư mục người dùng của m365-cli ({paths.user_dir()}): đó là nơi tool giữ cấu hình, "
            f"hồ sơ Edge và kho dự án; {folder} không phải một dự án.")


def backend_profile(cfg: dict, root: Path) -> Path:
    """The Edge profile the backend will open for this folder: the project store's config.json may name another one.
    Read only: nothing is written before the instance lock is held."""
    store = SessionStore(paths.project_store(root), root)
    return paths.profile_dir(merge_project_config(cfg, store.load_project_config(), root))


def take_profile(profile: Path, cwd):
    """Hold the Edge profile for this process: (the InstanceLock, or None when its file cannot be made — then a
    warning and no check), else (None, holder) when another m365-cli has it."""
    try:
        lock = paths.InstanceLock(profile)
        holder = lock.acquire(cwd=cwd)
    except OSError as ex:
        log.get("session").warning(f"không tạo được file khóa {profile}.m365.lock: {ex}")
        print(c(f"Cảnh báo: không tạo được file khóa {profile}.m365.lock ({ex}); không kiểm tra được m365-cli khác có "
                "đang dùng cùng Edge profile hay không.", "33"))
        return None, None
    if holder is not None:
        log.get("session").warning(f"từ chối: Edge profile {profile} đang được m365-cli khác dùng "
                                   f"(pid {holder.get('pid')}, thư mục {holder.get('cwd')}, từ {holder.get('since')})")
        return None, holder
    log.get("session").info(f"{paths.PROFILE_HELD} {profile}")
    return lock, None


def merge_project_config(cfg: dict, project: dict, root: Path) -> dict:
    """The project store's config.json over the shared config. docs and read_roots are added to (relative paths
    are relative to the project folder); every other key is replaced."""
    out = dict(cfg)
    for key, value in project.items():
        if key in ("docs", "read_roots") and isinstance(value, list):
            mine = [str(v) if Path(str(v)).is_absolute() else str(root / str(v)) for v in value]
            out[key] = list(dict.fromkeys(list(cfg.get(key) or []) + mine))
        else:
            out[key] = value
    return out


def close_backend(backend) -> None:
    """Close the browser at the end; ending anyway: a browser that will not close is a log line, no traceback."""
    try:
        backend.close()
    except (Exception, KeyboardInterrupt) as ex:  # noqa: BLE001
        log.get("backend").warning(f"đóng trình duyệt lỗi: {type(ex).__name__}: {log.exc_text(ex)}",
                                   exc_info=(type(ex), ex, ex.__traceback__))


def legacy_profile_notice(cfg: dict) -> str:
    """With M365_HOME set the Edge profile is <M365_HOME>/edge-profile, so an older .edge-profile next to the program
    is not used (a fresh, signed-out profile opens instead): one notice saying so and how to keep the old one; ""
    when it does not apply (the config names a profile, M365_HOME is not set, no old profile)."""
    old = paths.legacy_profile()
    if (cfg or {}).get("profile_dir") or not os.environ.get("M365_HOME") or not old.exists():
        return ""
    return (f"Lưu ý: M365_HOME đang được đặt nên m365-cli không dùng Edge profile cũ {old} mà dùng {paths.profile_dir(cfg)} "
            f"(chưa đăng nhập Copilot). Muốn giữ profile cũ, đặt \"profile_dir\": \"{old}\" trong config.json.")


def announce_legacy_profile(cfg: dict) -> None:
    """Print (and log) legacy_profile_notice once, when there is one."""
    text = legacy_profile_notice(cfg)
    if text:
        log.get("start").warning(text)
        print(c(text, "33"))


def login_command(args, cfg: dict) -> int:
    """`m365-cli login`: the browser with the Edge profile, held like a session holds it (one m365-cli per profile).
    Ctrl+C anywhere in it (also while a busy profile is retried, or while the browser closes): exit 130."""
    args.headless = False
    lock = None
    try:
        lock, holder = take_profile(paths.profile_dir(cfg), Path.cwd())
        if holder is not None:
            print(c(paths.instance_busy_message(holder), "31"))
            return EXIT_REFUSED
        backend = make_backend(cfg, args)
        try:
            backend.login()
        except BackendError as ex:
            print(c(log.error_line("backend", f"Lỗi: {log.why(ex)}", ex), "31"))
            return 1
        finally:
            close_backend(backend)
        return 0
    except KeyboardInterrupt:
        print(c("\nĐã hủy đăng nhập.", "33"))
        return EXIT_CANCELLED
    finally:
        if lock is not None:
            lock.release()
