"""Scripted backend for tests only: replays replies from a JSON file. Selected solely by the environment
variable COPILOT_CLI_FAKE_BACKEND=<file>; the file is {"replies": ["text", {"sleep": 2, "text": "late"}, ...]}.
When the replies run out the last one is repeated."""
from __future__ import annotations

import json
import time

from .base import Backend, BackendError


class FakeBackend(Backend):
    current_model = "Fake"

    def __init__(self, script_path: str):
        try:
            with open(script_path, encoding="utf-8") as f:
                data = json.load(f)
            self.replies = list(data["replies"])
        except (OSError, ValueError, KeyError, TypeError) as ex:
            raise BackendError(f"Kịch bản backend giả không đọc được ({script_path}): {ex}")
        if not self.replies:
            raise BackendError(f"Kịch bản backend giả rỗng: {script_path}")
        self.sent = []
        self.pos = 0

    def new_chat(self) -> None:
        pass

    def send(self, text: str, progress=None) -> str:
        self.sent.append(text)
        item = self.replies[min(self.pos, len(self.replies) - 1)]
        self.pos += 1
        if isinstance(item, dict):
            time.sleep(float(item.get("sleep", 0)))
            item = item.get("text", "")
        return str(item)
