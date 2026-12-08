"""Task list of a project (tasks.json in the project store), shared by every session of the project. Knows nothing
about the agent or the UI."""
from __future__ import annotations

import contextlib
import json
import os
import time
from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional

from . import log
from .paths import StoreBusy, backup_path, file_lock, write_text_atomic

STATUSES = ("pending", "in_progress", "completed", "blocked")
SYMBOLS = {"pending": "☐", "in_progress": "▶", "completed": "☑", "blocked": "✖"}
MAX_TITLE = 300
MAX_NOTE = 1000
READ_RETRIES, READ_WAIT = 10, 0.1       # a file another program has open (antivirus, sync) is "busy", not broken
_SHARING = (32, 33)                      # Windows: ERROR_SHARING_VIOLATION, ERROR_LOCK_VIOLATION
_STUCK: set = set()     # broken tasks.json files that could not be set aside, already warned about in this run
_log = log.get("store")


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
        self._backup_failed = False      # tasks.json is broken and could not be set aside: nothing is saved over it

    # ------------------------------------------------------------ persistence
    def _read_text(self):
        """tasks.json's text, None when there is no file. A file that is open elsewhere (PermissionError, a Windows
        sharing violation) is retried for a moment, then StoreBusy: it is not a broken file. Any other OSError
        is StoreBusy at once (the file may be fine; it is never set aside for that)."""
        for attempt in range(READ_RETRIES + 1):
            try:
                return self.path.read_text(encoding="utf-8")
            except FileNotFoundError:
                return None
            except OSError as ex:
                busy = isinstance(ex, PermissionError) or getattr(ex, "winerror", None) in _SHARING
                if not busy or attempt == READ_RETRIES:
                    raise StoreBusy(f"Không đọc được {self.path.name} lúc này ({ex}); thử lại sau. "
                                    "Danh sách việc không bị đổi.")
                time.sleep(READ_WAIT)

    def _read(self) -> None:
        """self._tasks = tasks.json as it is now (the caller holds the lock). A file whose text is not a task list
        is set aside as tasks.json.bak (.bak2, ... when that exists) with a warning; the list is then empty."""
        self._loaded = True
        self._tasks = []
        self._backup_failed = False
        try:
            raw = self._read_text()
        except UnicodeDecodeError as ex:
            self._recover(f"không đọc được: {ex}")
            return
        if raw is None:
            _STUCK.discard(self._key())
            return
        try:
            data = json.loads(raw)
            tasks = [Task(str(d["id"]), str(d["title"]), d.get("status", "pending"), str(d.get("note", "")))
                     for d in data["tasks"]]
            if any(t.status not in STATUSES for t in tasks):
                raise ValueError("trạng thái không hợp lệ")
            self._tasks = tasks
            _STUCK.discard(self._key())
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
            self._check_savable()
            yield
            self._save()

    def _key(self) -> str:
        return os.path.normcase(os.path.abspath(self.path))

    def _recover(self, why: str) -> None:
        """Set a broken tasks.json aside (warned each time: a new backup each time). One that cannot be set aside is
        found again by every read: warned once per run (logged at DEBUG after that), until it reads fine again."""
        bak = backup_path(self.path)
        try:
            os.replace(self.path, bak)
            kept = f"bản cũ giữ ở {bak.name}"
        except OSError as ex:
            self._backup_failed = True
            kept = "không giữ được bản cũ, nên sẽ không ghi đè lên file"
            if self._key() in _STUCK:
                _log.debug(f"{self.path} vẫn hỏng và chưa giữ được bản cũ ({ex})")
                return
            _STUCK.add(self._key())
        self._warning = f"Danh sách việc ({self.path.name}) {why}; bắt đầu danh sách trống ({kept})."
        _log.warning(f"{self.path}: {self._warning}")

    def take_warning(self) -> str:
        """The recovery warning, once (then empty). Never reads the file: a busy store raised its error already."""
        w, self._warning = self._warning, ""
        return w

    def _check_savable(self) -> None:
        if self._backup_failed:
            raise StoreBusy(f"Không lưu được danh sách việc: {self.path} hỏng và chưa giữ được bản sao; "
                            "sửa hoặc xóa file đó rồi thử lại.")

    def _save(self) -> None:
        self._check_savable()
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
