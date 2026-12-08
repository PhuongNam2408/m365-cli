"""Task list of a project (tasks.json in the project store), shared by every session of the project. Knows nothing
about the agent or the UI."""
from __future__ import annotations

import contextlib
import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional

from .paths import file_lock, write_text_atomic

STATUSES = ("pending", "in_progress", "completed", "blocked")
SYMBOLS = {"pending": "☐", "in_progress": "▶", "completed": "☑", "blocked": "✖"}
MAX_TITLE = 300
MAX_NOTE = 1000


@dataclass
class Task:
    id: str
    title: str
    status: str = "pending"
    note: str = ""


class TaskList:
    """Several m365-cli windows of one project may use the list at once: every operation reads tasks.json again
    under its lock (paths.file_lock), and a change is saved (atomically) before the lock is released, so no window
    loses another's update and every window shows the merged list."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self._tasks: List[Task] = []
        self._loaded = False
        self._warning = ""

    # ------------------------------------------------------------ persistence
    def _read(self) -> None:
        """self._tasks = tasks.json as it is now (the caller holds the lock). A file that cannot be read or parsed
        is set aside as tasks.json.bak with a warning; the list is then empty."""
        self._loaded = True
        self._tasks = []
        try:
            raw = self.path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return
        except (OSError, UnicodeDecodeError) as ex:
            self._recover(f"không đọc được: {ex}")
            return
        try:
            data = json.loads(raw)
            tasks = [Task(str(d["id"]), str(d["title"]), d.get("status", "pending"), str(d.get("note", "")))
                     for d in data["tasks"]]
            if any(t.status not in STATUSES for t in tasks):
                raise ValueError("trạng thái không hợp lệ")
            self._tasks = tasks
        except (ValueError, KeyError, TypeError, AttributeError) as ex:
            self._recover(f"file hỏng: {ex}")

    def _load(self) -> None:
        with file_lock(self.path):
            self._read()

    @contextlib.contextmanager
    def _changing(self):
        """The list as tasks.json holds it now, under the lock; saved when the block ends without an error."""
        with file_lock(self.path):
            self._read()
            yield
            self._save()

    def _recover(self, why: str) -> None:
        bak = self.path.with_name(self.path.name + ".bak")
        try:
            os.replace(self.path, bak)
            kept = f"bản cũ giữ ở {bak.name}"
        except OSError:
            kept = "không giữ được bản cũ"
        self._warning = f"Danh sách việc ({self.path.name}) {why}; bắt đầu danh sách trống ({kept})."

    def take_warning(self) -> str:
        """The recovery warning, once (then empty)."""
        if not self._loaded:
            self._load()
        w, self._warning = self._warning, ""
        return w

    def _save(self) -> None:
        data = {"tasks": [t.__dict__ for t in self._tasks]}
        write_text_atomic(self.path, json.dumps(data, ensure_ascii=False, indent=2))

    # ------------------------------------------------------------ operations
    def items(self) -> List[Task]:
        self._load()
        return list(self._tasks)

    def _find(self, id) -> Task:
        sid = str(id).strip()
        for t in self._tasks:
            if t.id == sid:
                return t
        raise ValueError(f"Không có việc số '{sid}'.")

    def add(self, title: str, note: str = "") -> Task:
        title = " ".join(str(title).split())
        if not title:
            raise ValueError("Thiếu tiêu đề việc (title).")
        with self._changing():
            nxt = max((int(t.id) for t in self._tasks if t.id.isdigit()), default=0) + 1
            task = Task(str(nxt), title[:MAX_TITLE], "pending", str(note).strip()[:MAX_NOTE])
            self._tasks.append(task)
        return task

    def set_status(self, id, status: str) -> Task:
        if status not in STATUSES:
            raise ValueError(f"Trạng thái '{status}' không hợp lệ (chọn: {', '.join(STATUSES)}).")
        with self._changing():
            task = self._find(id)
            task.status = status
        return task

    def update(self, id, title: Optional[str] = None, note: Optional[str] = None) -> Task:
        with self._changing():
            task = self._find(id)
            if title is not None:
                title = " ".join(str(title).split())
                if not title:
                    raise ValueError("Tiêu đề không được để trống.")
                task.title = title[:MAX_TITLE]
            if note is not None:
                task.note = str(note).strip()[:MAX_NOTE]
        return task

    def clear(self, done_only: bool = False) -> int:
        with self._changing():
            before = len(self._tasks)
            self._tasks = [t for t in self._tasks if t.status != "completed"] if done_only else []
        return before - len(self._tasks)

    def render(self) -> str:
        self._load()
        if not self._tasks:
            return "(chưa có việc nào)"
        lines = []
        for t in self._tasks:
            lines.append(f"{SYMBOLS[t.status]} {t.id} {t.title}" + (f" — {t.note}" if t.note else ""))
        done = sum(1 for t in self._tasks if t.status == "completed")
        lines.append(f"{done}/{len(self._tasks)} xong")
        return "\n".join(lines)
