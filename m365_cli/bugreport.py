"""`m365-cli bugreport [--chat] [--out FILE]` and `/bug [--chat]`: one zip with what is needed to describe a failure
from a machine that cannot reach anyone, and a short summary (≤ 20 lines) to read out or copy when files cannot leave
it. Never needs the browser, the Edge profile's lock or a working config.json.

The zip: the newest LOG_FILES logs of <user dir>/logs (≤ LOG_BYTES; DEBUG lines, which may hold conversation text,
only with --chat), about.txt (version, Python, OS, source/exe, redacted config, user dir, Edge profile, project
store), errors.txt (the last ERROR_LINES WARNING/ERROR lines of those logs), the latest (or current) session's
session.json (its title hidden) and project.json; with --chat also its transcript.md and turns.jsonl."""
from __future__ import annotations

import io
import json
import os
import re
import time
import zipfile
from pathlib import Path

from . import log, paths

LOG_FILES, LOG_BYTES = 10, 20 * 1024 * 1024
ERROR_LINES, SUMMARY_ERRORS = 50, 5
LINE_RE = re.compile(r"^(\d\d:\d\d:\d\d)\.\d{3} (DEBUG|INFO|WARNING|ERROR)\s+(\w+)\s+\[[^\]]*\] (.*)$")
CODE_RE = re.compile(r"^(E\d{6}-[0-9a-f]{4}) (.*)$")
NO_CHAT = "Gói này không chứa nội dung trò chuyện (thêm --chat để kèm transcript.md và turns.jsonl)."


def _day(name: str) -> str:
    """'2026-12-08' from m365-cli-20261208-101500-<pid>.log."""
    d = name[len("m365-cli-"):][:8]
    return f"{d[:4]}-{d[4:6]}-{d[6:8]}"


def newest_logs(user_dir: Path) -> list:
    """The newest LOG_FILES logs of <user dir>/logs within LOG_BYTES, newest first."""
    try:
        found = [p for p in (Path(user_dir) / "logs").iterdir() if log.LOG_NAME_RE.match(p.name) and p.is_file()]
        found.sort(key=lambda p: (p.stat().st_mtime, p.name), reverse=True)
    except OSError:
        return []
    out, total = [], 0
    for p in found[:LOG_FILES]:
        try:
            size = p.stat().st_size
        except OSError:
            continue
        if out and total + size > LOG_BYTES:
            break
        out.append(p)
        total += size
    return out


def _read_log(p: Path, include_chat: bool) -> tuple:
    """(text kept, DEBUG lines left out). A file bigger than LOG_BYTES keeps its end. Without --chat every DEBUG
    record goes whole: lines are split on "\\n" only, and a line that does not start a record belongs to the record
    before it (an ERROR's traceback stays with its ERROR, a DEBUG's broken-off piece goes with its DEBUG); after a
    cut into the middle of the file, lines before the first record start are left out (their record is unknown)."""
    with open(p, "rb") as f:
        size = os.fstat(f.fileno()).st_size
        cut = size > LOG_BYTES
        if cut:
            f.seek(size - LOG_BYTES)
        text = f.read().decode("utf-8", "replace")
    if include_chat:
        return text, 0
    kept, dropped, keep = [], 0, not cut
    *whole, tail = text.split("\n")          # tail: what follows the last newline ("" when the file ends with one)
    for line, end in [(l, "\n") for l in whole] + ([(tail, "")] if tail else []):
        m = LINE_RE.match(line.rstrip("\r"))
        if m:
            keep = m.group(2) != "DEBUG"
        if keep:
            kept.append(line + end)
        else:
            dropped += 1
    return "".join(kept), dropped


def _latest_session(store: Path | None, session_id: str | None):
    """(session folder, id) of `session_id`, else the newest session of the store; (None, "") without one."""
    if store is None:
        return None, ""
    sessions = Path(store) / "sessions"
    if session_id and (sessions / session_id / "session.json").is_file():
        return sessions / session_id, session_id
    try:
        ids = [d.name for d in sessions.iterdir() if (d / "session.json").is_file()]
    except OSError:
        return None, ""
    if not ids:
        return None, ""

    def key(i):
        m = re.match(r"^(\d{8}-\d{6})(?:-(\d+))?$", i)
        return (m.group(1), int(m.group(2) or 1)) if m else (i, 0)
    sid = max(ids, key=key)
    return sessions / sid, sid


def _session_json(raw: bytes, include_chat: bool) -> bytes:
    """session.json for the zip: the title (the first request's words) is hidden unless --chat."""
    if include_chat:
        return raw
    try:
        data = json.loads(raw.decode("utf-8"))
        if isinstance(data, dict) and data.get("title"):
            data["title"] = f"(ẩn: {len(str(data['title']))} ký tự; --chat để kèm)"
        return (json.dumps(data, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    except (ValueError, UnicodeDecodeError):
        return b"(session.json hong: noi dung khong kem theo; --chat de kem)\n"


def _about(user_dir: Path, cfg: dict, cfg_note: str, store: Path | None, sid: str, logs: list, dropped: int) -> str:
    rows = [log.about_head(),
            f"Thời điểm: {time.strftime('%Y-%m-%d %H:%M:%S')}",
            f"Chạy từ: {log.running_from()}",
            f"Thư mục người dùng: {user_dir}",
            f"Cấu hình: {cfg_note}",
            log.config_json(cfg)]
    try:
        profile = paths.profile_dir(cfg)
        holder = paths.InstanceLock(profile).holder()
        busy = f"; đang được m365-cli pid {holder['pid']} dùng (thư mục {holder['cwd']})" if holder.get("pid") else ""
        rows.append(f"Edge profile: {profile} ({'có' if profile.is_dir() else 'chưa có'}{busy})")
    except OSError as ex:
        rows.append(f"Edge profile: không xác định ({ex})")
    rows.append(f"Kho dự án: {store if store is not None else '(không có)'}"
                + (f" · phiên kèm theo: {sid}" if sid else ""))
    rows.append(f"Log: {len(logs)} file trong {Path(user_dir) / 'logs'}"
                + (f"; đã bỏ {dropped} dòng DEBUG (có thể chứa nội dung trò chuyện; --chat để giữ)" if dropped else ""))
    env = {k: v for k, v in os.environ.items() if k in ("M365_HOME", "M365_CLI_LOG", "M365_CLI_UNATTENDED")}
    rows.append("Biến môi trường: " + (", ".join(f"{k}={v}" for k, v in sorted(env.items())) or "(không có)"))
    return "\n".join(rows) + "\n"


def _zip_path(user_dir: Path, out: Path | None) -> Path:
    if out is not None:
        return Path(out)
    folder = Path(user_dir) / "bugreports"
    base = time.strftime("bugreport-%Y%m%d-%H%M%S")
    p, n = folder / f"{base}.zip", 1
    while p.exists():
        n += 1
        p = folder / f"{base}-{n}.zip"
    return p


def make(user_dir: Path, store: Path | None, include_chat: bool = False, out: Path | None = None,
         cfg: dict | None = None, cfg_note: str = "", session_id: str | None = None) -> tuple:
    """Write the zip; returns (its path, the console summary). OSError when it cannot be written."""
    user_dir = Path(user_dir)
    logs = newest_logs(user_dir)
    sdir, sid = _latest_session(store, session_id)
    files, errors, dropped = {}, [], 0
    for p in reversed(logs):                                  # oldest first: errors.txt in time order
        text, n = _read_log(p, include_chat)
        dropped += n
        files[f"logs/{p.name}"] = text.encode("utf-8")
        for line in text.split("\n"):
            m = LINE_RE.match(line.rstrip("\r"))
            if m and m.group(2) in ("WARNING", "ERROR"):
                errors.append((_day(p.name), m, line))
    files["about.txt"] = _about(user_dir, cfg or {}, cfg_note or "(mặc định)", store, sid, logs, dropped).encode("utf-8")
    files["errors.txt"] = "".join(f"{day} {line}\n" for day, _, line in errors[-ERROR_LINES:]).encode("utf-8")
    if store is not None:
        for name, src in (("project.json", Path(store) / "project.json"),) + (
                (("session.json", sdir / "session.json"),) if sdir else ()):
            try:
                raw = src.read_bytes()
            except OSError:
                continue
            files[name] = _session_json(raw, include_chat) if name == "session.json" else raw
        if include_chat and sdir:
            for name in ("transcript.md", "turns.jsonl"):
                try:
                    files[name] = (sdir / name).read_bytes()
                except OSError:
                    pass
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in files.items():
            z.writestr(name, data)
    target = _zip_path(user_dir, out)
    paths.write_bytes_atomic(target, buf.getvalue())
    return target, summary(errors, logs, target, include_chat, sid, len(buf.getvalue()))


def summary(errors: list, logs: list, target: Path, include_chat: bool, sid: str, size: int) -> str:
    rows = ["Báo lỗi " + log.about_head()]
    coded = []
    for day, m, _ in errors:
        c = CODE_RE.match(m.group(4))
        if m.group(2) == "ERROR" and c:
            coded.append(f"  {day} {m.group(1)} {c.group(1)} {m.group(3)}: {c.group(2)}"[:160])
    warnings = sum(1 for _, m, _ in errors if m.group(2) == "WARNING")
    if coded:
        rows.append(f"Lỗi gần nhất ({min(len(coded), SUMMARY_ERRORS)}/{len(coded)}):")
        rows += coded[-SUMMARY_ERRORS:]
    else:
        rows.append("Không có lỗi (ERROR) nào trong log.")
    rows.append(f"Log: {len(logs)} file" + (f" (mới nhất {logs[0].name})" if logs else "")
                + (f" · {warnings} cảnh báo (xem errors.txt)" if warnings else ""))
    rows.append(f"Gói báo lỗi: {target} ({max(1, size // 1024)} KB)")
    rows.append(f"Gói này CÓ nội dung trò chuyện của phiên {sid or '(không có)'} (transcript.md, turns.jsonl): chỉ "
                "gửi cho người bạn tin." if include_chat else NO_CHAT)
    return "\n".join(rows)


# ------------------------------------------------------------------------------------------------ the commands
def load_config(path: Path) -> tuple:
    """(config, note): a config.json that cannot be read is no reason to fail a bug report."""
    try:
        if not Path(path).exists():
            return {}, f"{path} (không có)"
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError("không phải đối tượng JSON")
        return data, str(path)
    except (OSError, ValueError) as ex:
        return {}, f"{path} KHÔNG đọc được ({' '.join(str(ex).split())[:200]})"


def store_for(user_dir: Path, folder) -> Path | None:
    """The store of `folder`, else the store of the project used last, else None."""
    try:
        own = paths.project_store(Path(folder).resolve(), home=user_dir)
        if own.is_dir():
            return own
        from .session import SessionStore
        rows = SessionStore.list_projects(user_dir)
        return Path(user_dir) / "projects" / rows[0]["key"] if rows else None
    except OSError:
        return None


def command(args, config_path: Path) -> int:
    """`m365-cli bugreport [--chat] [--out FILE] [-C folder]`: prints the summary; 0, or 1 when no zip was written."""
    from .confirm import c
    user_dir = paths.user_dir()
    cfg, note = load_config(config_path)
    try:
        _, text = make(user_dir, store_for(user_dir, args.cwd), include_chat=bool(args.chat),
                       out=Path(args.out) if args.out else None, cfg=cfg, cfg_note=note)
    except OSError as ex:
        print(c(log.error_line("bug", f"Lỗi: không tạo được gói báo lỗi ({log.why(ex)})", ex), "31"))
        return 1
    print(text)
    return 0


def repl_command(arg: str, user_dir: Path, store: Path, cfg: dict, session_id: str) -> str:
    """`/bug [--chat]` in a session: the text to print (the summary, or the error line with its code)."""
    chat = arg.strip() == "--chat"
    try:
        zp, text = make(user_dir, store, include_chat=chat, cfg=cfg, cfg_note="(cấu hình của phiên)",
                        session_id=session_id)
    except OSError as ex:
        return log.error_line("bug", f"Lỗi: không tạo được gói báo lỗi ({log.why(ex)})", ex)
    log.get("bug").info(f"/bug: gói báo lỗi {zp}" + (" (có nội dung trò chuyện)" if chat else ""))
    return text
