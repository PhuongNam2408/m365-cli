"""Skill library: folders `<name>/SKILL.md` (frontmatter name/description + body) with optional supporting files.

Knows nothing about the agent: parsing, discovery with priority, paged reading and the system-prompt listing.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import List, Optional, Tuple

from . import paths

SKILL_FILE = "SKILL.md"
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")
DESCRIPTION_CHARS = 200
MAX_LISTED_FILES = 100
HINT_RESERVE = 80   # room kept inside max_chars for the continuation hint


class SkillError(ValueError):
    """Bad request to the library (unknown skill, escaping path, ...); the message is Vietnamese."""


def parse_skill_md(text: str) -> Tuple[dict, str]:
    """(frontmatter, body). Frontmatter = `key: value` lines between the first two `---` lines (values may be
    quoted). Missing or unterminated frontmatter -> ({}, whole text)."""
    norm = text.lstrip("﻿").replace("\r\n", "\n").replace("\r", "\n")
    lines = norm.split("\n")
    if not lines or lines[0].strip() != "---":
        return {}, text
    end = next((i for i in range(1, len(lines)) if lines[i].strip() == "---"), None)
    if end is None:
        return {}, text
    meta = {}
    for line in lines[1:end]:
        key, sep, value = line.partition(":")
        key, value = key.strip(), value.strip()
        if not sep or not key:
            continue
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        meta[key] = value
    return meta, "\n".join(lines[end + 1:])


@dataclass
class Skill:
    name: str
    description: str
    path: Path                       # the SKILL.md file
    source: str                      # "project" | "user" | "bundled"
    files: List[str] = field(default_factory=list)   # other files, relative to the skill folder, sorted

    @property
    def dir(self) -> Path:
        return self.path.parent


def default_dirs(project_skills: Path) -> List[Tuple[str, Path]]:
    """Highest priority first."""
    return [("project", Path(project_skills)),
            ("user", paths.user_dir() / "skills"),
            ("bundled", paths.resource_dir() / "skills")]


class SkillLibrary:
    def __init__(self, dirs: List[Tuple[str, Path]]):
        self.dirs = [(src, Path(d)) for src, d in dirs]
        self._errors: List[str] = []

    # ------------------------------------------------------------ discovery
    def _scan(self) -> List[Skill]:
        found, errors, seen = [], [], set()
        for source, root in self.dirs:
            try:
                folders = sorted(p for p in root.iterdir() if p.is_dir())
            except OSError:
                continue   # missing folder: no skills from this source
            for folder in folders:
                md = folder / SKILL_FILE
                if not md.is_file():
                    continue
                label = f"{source}/{folder.name}"
                try:
                    meta, _ = parse_skill_md(md.read_text(encoding="utf-8"))
                except (OSError, UnicodeError) as ex:
                    errors.append(f"{label}: không đọc được {SKILL_FILE} ({ex})")
                    continue
                name, desc = meta.get("name", "").strip(), meta.get("description", "").strip()
                if not name or not desc:
                    errors.append(f"{label}: {SKILL_FILE} thiếu {'name' if not name else 'description'} trong phần đầu (---)")
                    continue
                if not NAME_RE.match(name):
                    errors.append(f"{label}: tên skill '{name}' không hợp lệ (chỉ chữ, số, '-', '_', '.')")
                    continue
                if name in seen:
                    continue   # a higher-priority source already has this name
                seen.add(name)
                found.append(Skill(name, desc, md, source, self._files(folder)))
        self._errors = errors
        return sorted(found, key=lambda s: s.name)

    @staticmethod
    def _files(folder: Path) -> List[str]:
        rel = (p.relative_to(folder).as_posix() for p in folder.rglob("*") if p.is_file())
        return sorted(r for r in rel if r != SKILL_FILE)[:MAX_LISTED_FILES]

    def skills(self) -> List[Skill]:
        return self._scan()

    @property
    def errors(self) -> List[str]:
        self._scan()
        return list(self._errors)

    def get(self, name: str) -> Optional[Skill]:
        return next((s for s in self._scan() if s.name == name), None)

    def __len__(self) -> int:
        return len(self._scan())

    # ------------------------------------------------------------ reading
    def read(self, name: str, file: str = "", start: int = 1, max_chars: int = 11000) -> str:
        """The skill body (frontmatter removed) or one of its supporting files, whole lines from line `start`,
        at most about `max_chars`. A cut page ends with the line to continue from."""
        skill = self.get(name)
        if skill is None:
            known = ", ".join(s.name for s in self._scan()) or "(chưa có)"
            raise SkillError(f"Không có skill '{name}'. Các skill: {known}.")
        file = (file or "").strip()
        if not file or file.replace("\\", "/") == SKILL_FILE:
            try:
                text = parse_skill_md(skill.path.read_text(encoding="utf-8"))[1]
            except UnicodeError:
                raise SkillError(f"{SKILL_FILE} của skill '{name}' không phải văn bản UTF-8.")
            is_body = True
        else:
            base = skill.dir.resolve()
            target = (base / file).resolve()
            if target != base and base not in target.parents:
                raise SkillError(f"Đường dẫn '{file}' nằm ngoài thư mục skill '{name}'.")
            if not target.is_file():
                raise SkillError(f"Skill '{name}' không có file '{file}'. File phụ: {', '.join(skill.files) or '(không có)'}.")
            try:
                text = target.read_text(encoding="utf-8")
            except UnicodeError:
                raise SkillError(f"File '{file}' không phải văn bản UTF-8.")
            is_body = False
        text = text.replace("\r\n", "\n").replace("\r", "\n")
        if is_body and skill.files:
            text += "\n\nFile phụ (đọc bằng skill với tham số file): " + ", ".join(skill.files)
        budget = max(100, max_chars - HINT_RESERVE)   # the continuation hint fits inside max_chars
        # Rows: one per line; a line longer than the budget is split into several rows (flag: row ends its line).
        rows = []
        for line in text.split("\n"):
            chunks = [line[i:i + budget] for i in range(0, len(line), budget)] or [""]
            rows += [(ch, k == len(chunks) - 1) for k, ch in enumerate(chunks)]
        start = max(1, int(start))
        if start > len(rows):
            raise SkillError(f"start {start} vượt quá số dòng ({len(rows)}).")
        out, size, i = [], 0, start - 1
        while i < len(rows):
            cost = len(rows[i][0]) + 1
            if out and size + cost > budget:
                break
            out.append(rows[i])
            size += cost
            i += 1
        result = "".join(t + ("\n" if end and k < len(out) - 1 else "") for k, (t, end) in enumerate(out))
        if i < len(rows):
            result += f"\n(còn tiếp: gọi lại với start: {i + 1})"
        return result

    # ------------------------------------------------------------ system prompt
    def prompt_section(self, max_chars: int = 3000) -> str:
        """`- name: description` lines within max_chars; the rest is summarised in a last line."""
        skills = self._scan()
        lines = [f"- {s.name}: {' '.join(s.description.split())[:DESCRIPTION_CHARS]}" for s in skills]
        if sum(len(x) + 1 for x in lines) <= max_chars + 1:
            return "\n".join(lines)
        for keep in range(len(lines), -1, -1):
            tail = f"(… và {len(lines) - keep} skill khác: dùng /skills)"
            text = "\n".join(lines[:keep] + [tail])
            if len(text) <= max_chars:
                return text
        return tail[:max_chars]
