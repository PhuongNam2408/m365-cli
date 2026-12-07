"""Task list of a session (tasks.json in the project store). Knows nothing about the agent or the UI."""
from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional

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
    def __init__(self, path: Path):
        self.path = Path(path)
        self._tasks: List[Task] = []
        self._loaded = False
        self._warning = ""

    # ------------------------------------------------------------ persistence
    def _load(self) -> None:
        if self._loaded:
            return
        self._loaded = True
        try:
            raw = self.path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return
        except (OSError, UnicodeDecodeError) as ex:
            self._recover(f"không đọc được: {ex}")
            return
        try:
            data = json.loads(raw)
            self._tasks = [Task(str(d["id"]), str(d["title"]), d.get("status", "pending"), str(d.get("note", "")))
                           for d in data["tasks"]]
            if any(t.status not in STATUSES for t in self._tasks):
                raise ValueError("trạng thái không hợp lệ")
        except (ValueError, KeyError, TypeError, AttributeError) as ex:
            self._tasks = []
            self._recover(f"file hỏng: {ex}")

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
        self._load()
        w, self._warning = self._warning, ""
        return w

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(self.path.name + ".tmp")
        data = {"tasks": [t.__dict__ for t in self._tasks]}
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, self.path)

    # ------------------------------------------------------------ operations
    def items(self) -> List[Task]:
        self._load()
        return list(self._tasks)

    def _find(self, id) -> Task:
        self._load()
        sid = str(id).strip()
        for t in self._tasks:
            if t.id == sid:
                return t
        raise ValueError(f"Không có việc số '{sid}'.")

    def add(self, title: str, note: str = "") -> Task:
        self._load()
        title = " ".join(str(title).split())
        if not title:
            raise ValueError("Thiếu tiêu đề việc (title).")
        nxt = max((int(t.id) for t in self._tasks if t.id.isdigit()), default=0) + 1
        task = Task(str(nxt), title[:MAX_TITLE], "pending", str(note).strip()[:MAX_NOTE])
        self._tasks.append(task)
        self._save()
        return task

    def set_status(self, id, status: str) -> Task:
        if status not in STATUSES:
            raise ValueError(f"Trạng thái '{status}' không hợp lệ (chọn: {', '.join(STATUSES)}).")
        task = self._find(id)
        task.status = status
        self._save()
        return task

    def update(self, id, title: Optional[str] = None, note: Optional[str] = None) -> Task:
        task = self._find(id)
        if title is not None:
            title = " ".join(str(title).split())
            if not title:
                raise ValueError("Tiêu đề không được để trống.")
            task.title = title[:MAX_TITLE]
        if note is not None:
            task.note = str(note).strip()[:MAX_NOTE]
        self._save()
        return task

    def clear(self, done_only: bool = False) -> int:
        self._load()
        before = len(self._tasks)
        self._tasks = [t for t in self._tasks if t.status != "completed"] if done_only else []
        self._save()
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
