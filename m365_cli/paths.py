"""Where the program, its bundled files and the user's shared settings live (source tree or PyInstaller onedir)."""
from __future__ import annotations

import hashlib
import os
import re
import sys
from pathlib import Path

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


def write_text_lf(path: Path, text: str) -> None:
    """UTF-8 write that keeps LF as is on every OS (Path.write_text(newline=) only exists from Python 3.10)."""
    with open(path, "w", encoding="utf-8", newline="") as f:
        f.write(text)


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
