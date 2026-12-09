"""The `agent` tool: run a task in a child Agent on its own Copilot tab and return its answer."""
from __future__ import annotations

import time

from . import log
from .backends.base import BackendError
from .ui import PrefixedUI

SUBAGENT_MAX_STEPS = 30
MAX_ANSWER_CHARS = 6000


def run_subagent(parent, description: str, prompt: str) -> tuple:
    """Run `prompt` in a child Agent (new tab, same workspace/skills/docs, no todo/remember/nested agents).
    Returns (ok, body). Never raises for backend errors or Ctrl+C: the parent loop goes on. The child tab is
    always closed, and the child's file edits are appended to parent.undo_stack (so /undo reverts them)."""
    from .agent import Agent    # agent.py imports this module
    started = time.time()
    backend = child = None
    try:
        backend = parent.backend.spawn_child()
        child = Agent(backend, parent.ws, PrefixedUI(parent.ui, f"[agent: {description}] "),
                      max_steps=SUBAGENT_MAX_STEPS, docs=parent.docs, error_patterns=parent.error_patterns,
                      max_chat_chars=parent.max_chat_chars, max_chat_turns=parent.max_chat_turns,
                      retry_wait=parent.retry_wait, env_facts=parent.env_facts, memory_text=parent.memory_text,
                      remember_fn=None, skills=parent.skills, tasks=None, allow_agent=False)
        answer = child.ask(prompt)
        stat = child.stats[-1]
        if not stat.finished:
            return False, f"Subagent dừng sau {SUBAGENT_MAX_STEPS} vòng công cụ mà chưa xong."
        files = []
        for p, _ in child.undo_stack:
            r = parent.ws.rel(p)
            if r not in files:
                files.append(r)
        answer = answer.strip()
        if len(answer) > MAX_ANSWER_CHARS:
            answer = answer[:MAX_ANSWER_CHARS] + f"\n[... đã cắt {len(answer) - MAX_ANSWER_CHARS} ký tự]"
        head = (f"Kết quả subagent ({len(stat.turns)} lượt, {time.time() - started:.1f}s, "
                f"file đã sửa: {', '.join(files) if files else 'không'}):")
        return True, head + "\n" + answer
    except BackendError as ex:       # str(ex) may quote Copilot's reply: Copilot sees it, the log gets log_text
        parent._tool_note = f"subagent lỗi: {log.exc_text(ex)}"
        return False, f"Subagent lỗi: {log.why(ex)}"
    except KeyboardInterrupt:
        parent._tool_note = "subagent bị dừng (Ctrl+C)"
        return False, ("Subagent bị dừng (Ctrl+C). Các file đã sửa trước đó vẫn còn "
                       "(người dùng có thể /undo).")
    except Exception as ex:  # noqa: BLE001 - e.g. Playwright errors: never abort the parent
        parent._tool_note = f"subagent lỗi ({type(ex).__name__}): {log.exc_text(ex)}"
        return False, f"Subagent lỗi ({type(ex).__name__}): {log.why(ex)}"
    finally:
        if child is not None:
            parent.undo_stack.extend(child.undo_stack)
        if backend is not None:
            try:
                backend.close()
            except BaseException:  # noqa: BLE001 - closing the tab must not hide the result
                pass
