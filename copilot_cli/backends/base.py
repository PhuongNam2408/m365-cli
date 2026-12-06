"""Backend interface: anything that can hold a Copilot conversation."""
from __future__ import annotations

from dataclasses import dataclass


class BackendError(Exception):
    pass


@dataclass
class Progress:
    stage: str        # "waiting" (no reply yet) | "writing" (reply growing) | "copying"
    elapsed: float    # seconds since the message was sent
    chars: int        # characters of the reply so far


class Backend:
    #: rough limit of characters per message; the agent truncates above it
    max_message_chars: int = 15000
    #: name of the active model, if the backend knows it
    current_model = None

    def start(self) -> None:
        """Open connections / browser. Called once."""

    def new_chat(self) -> None:
        """Start a fresh conversation."""
        raise NotImplementedError

    def send(self, text: str, progress=None) -> str:
        """Send one user message, block until Copilot finishes, return its reply text.
        `progress`, if given, is called repeatedly with a Progress while waiting."""
        raise NotImplementedError

    def set_model(self, name: str) -> str:
        raise BackendError("Backend này không hỗ trợ đổi model.")

    def stop(self) -> None:
        """Interrupt the reply being generated, if any."""

    def close(self) -> None:
        pass
