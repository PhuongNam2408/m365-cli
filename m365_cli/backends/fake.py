"""Scripted backend for tests only: replays replies from a JSON file. Selected solely by the environment
variable M365_CLI_FAKE_BACKEND=<file>; the file is {"replies": ["text", {"sleep": 2, "text": "late"}, ...]}.
When the replies run out the last one is repeated. Optional test-only keys:
- "start_sleep": seconds that start() takes (a browser that opens slowly);
- "trace_dir": a folder where start() and each send() leave a mark as they begin ("start", "send-1", "send-2", ...),
  so a test acts at a known moment (a kill, a Ctrl+C, a second window) instead of guessing with sleeps;
- "max_message_chars": the message size limit (default that of every backend), for a script whose first message
  lies close to the limit on one OS only (longer paths and environment facts on Windows);
- in a reply, "wait_for": a file; the reply comes once that file exists (at most WAIT_MAX seconds later);
- in a reply, "error": a text; send() raises BackendError(text) instead of answering.
Waits are cut into short sleeps, so a signal handler (Windows Ctrl+Break) runs at once."""
from __future__ import annotations

import json
import time
from pathlib import Path

from .base import Backend, BackendError

WAIT_MAX = 300.0
STEP = 0.02


def _sleep(secs: float) -> None:
    end = time.monotonic() + secs
    while True:
        left = end - time.monotonic()
        if left <= 0:
            return
        time.sleep(min(STEP, left))


class FakeBackend(Backend):
    current_model = "Fake"

    def __init__(self, script_path: str):
        try:
            with open(script_path, encoding="utf-8") as f:
                data = json.load(f)
            self.replies = list(data["replies"])
            self.start_sleep = float(data.get("start_sleep", 0))
            self.trace_dir = str(data.get("trace_dir") or "")
            if data.get("max_message_chars"):
                self.max_message_chars = int(data["max_message_chars"])
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as ex:
            raise BackendError(f"Kịch bản backend giả không đọc được ({script_path}): {ex}")
        if not self.replies:
            raise BackendError(f"Kịch bản backend giả rỗng: {script_path}")
        self.sent = []
        self.pos = 0

    def _mark(self, name: str) -> None:
        if self.trace_dir:
            folder = Path(self.trace_dir)
            folder.mkdir(parents=True, exist_ok=True)
            (folder / name).touch()

    def start(self) -> None:
        self._mark("start")
        _sleep(self.start_sleep)

    def new_chat(self) -> None:
        pass

    def send(self, text: str, progress=None) -> str:
        self.sent.append(text)
        self._mark(f"send-{len(self.sent)}")
        item = self.replies[min(self.pos, len(self.replies) - 1)]
        self.pos += 1
        if isinstance(item, dict):
            _sleep(float(item.get("sleep", 0)))
            if item.get("wait_for"):
                gate, end = Path(item["wait_for"]), time.monotonic() + WAIT_MAX
                while not gate.exists() and time.monotonic() < end:
                    time.sleep(STEP)
            if item.get("error"):
                raise BackendError(str(item["error"]))
            item = item.get("text", "")
        return str(item)
