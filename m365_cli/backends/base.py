"""Backend interface: anything that can hold a Copilot conversation."""
from __future__ import annotations

from dataclasses import dataclass


class BackendError(Exception):
    """A backend failure. str(ex) is what the user sees (and result.json keeps); log_text, when given, is what the
    log and the bug report say instead (no words of Copilot's reply)."""

    def __init__(self, *args, log_text: str | None = None):
        super().__init__(*args)
        self.log_text = log_text


class ModelLimitError(BackendError):
    """The selected model has run out of its quota (Copilot answers with a notice card)."""

    #: the notice says Copilot already moved this same chat to Auto (the chat is still usable)
    auto_switched: bool = False


class ChatLeftError(BackendError):
    """switch_model_in_chat() found that the page left the conversation; the backend state is as before the call."""


@dataclass
class Progress:
    stage: str        # "waiting" (no reply yet) | "reasoning" (still working, a note at most once a minute) | "writing" (reply growing) | "copying"
    elapsed: float    # seconds since the message was sent
    chars: int        # characters of the reply so far


class Backend:
    #: rough limit of characters per message; the agent truncates above it
    max_message_chars: int = 15000
    #: name of the active model, if the backend knows it
    current_model = ""

    def start(self) -> None:
        """Open connections / browser. Called once."""

    def new_chat(self) -> None:
        """Start a fresh conversation."""
        raise NotImplementedError

    @property
    def chat_url(self) -> str:
        """URL of the current conversation; "" when unknown (or the chat has no message yet)."""
        return ""

    def conversation_key(self) -> str:
        """Id of the conversation the page is on now; "" when unknown. Used to notice that Copilot moved to a new
        conversation (lost context) after a model change."""
        return ""

    def open_chat(self, url: str) -> bool:
        """Reopen an earlier conversation. True only if it is shown again with its previous messages."""
        return False

    def send(self, text: str, progress=None) -> str:
        """Send one user message, block until Copilot finishes, return its reply text.
        `progress`, if given, is called repeatedly with a Progress while waiting."""
        raise NotImplementedError

    def set_model(self, name: str) -> str:
        raise BackendError("Backend này không hỗ trợ đổi model.")

    def use_next_model(self):
        """Switch to the next fallback model for the next new_chat(); None when there is none."""
        return None

    def switch_model_in_chat(self):
        """Pick the next fallback model on the CURRENT page, keeping the conversation (never opens a new chat).
        Returns the model now active, or None when no model could be selected. Raises ChatLeftError when the
        page left the conversation (the backend state is then restored)."""
        return None

    def spawn_child(self) -> "Backend":
        """A second, independent conversation (a child tab) for a subagent, already on a new chat.
        Closing the child must not affect this backend."""
        raise BackendError("Backend này không hỗ trợ subagent.")

    def stop(self) -> None:
        """Interrupt the reply being generated, if any."""

    @property
    def stop_requested(self) -> bool:
        """stop() was called since the last send() began (e.g. one Ctrl+C while the agent waits to re-send)."""
        return False

    def close(self) -> None:
        pass
