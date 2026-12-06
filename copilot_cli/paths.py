"""Where the program, its bundled files and the user's shared settings live (source tree or PyInstaller onedir)."""
from __future__ import annotations

import os
import sys
from pathlib import Path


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


def user_dir() -> Path:
    """Per-user settings shared by every project; created on demand."""
    base = os.environ.get("LOCALAPPDATA")
    d = Path(base) / "CopilotCLI" if base else Path.home() / ".copilot-cli"
    d.mkdir(parents=True, exist_ok=True)
    return d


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
