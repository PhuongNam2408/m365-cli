"""The agent loop: user request -> Copilot -> tool calls -> results -> Copilot ... -> answer."""
from __future__ import annotations

import os
import platform
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional

from . import log
from .backends.base import Backend, BackendError, ChatLeftError, ModelLimitError
from .docs import DocError, DocLibrary, IndexStats
from .inputs import make_recap, part_prefix, split_message
from .paths import StoreBusy
from .protocol import (AGENT_PROMPT, STORE_PROMPT, DOCS_PROMPT, FORMAT_REMINDER, HANDOFF_INTRO, HANDOFF_PROMPT, MANGLED_REMINDER, SKILLS_PROMPT, SKILLS_SECTION_CHARS, TASKS_PROMPT,
                       SYSTEM_PROMPT,
                       format_result, looks_mangled, parse_reply)
from .session import keep_newest_lines
from .subagent import run_subagent
from .skills import SkillError, SkillLibrary
from .tasks import TaskList
from .tools import ToolError, Workspace

READ_TOOLS = ("list_dir", "read_file", "search", "doc_search", "doc_read")
MAX_DOC_HITS = 10
MAX_DOC_NEIGHBORS = 3
KNOWN_TOOLS = READ_TOOLS + ("write_file", "edit_file", "run_command", "remember", "skill", "todo", "agent")
MAX_MEMORY_CHARS = 4000
MAX_ERROR_LEN = 300
MAX_HANDOFF_CHARS = 3000
MEMORY_HEAD = "BỘ NHỚ DỰ ÁN (MEMORY.md):\n"
HANDOFF_OUTRO = "\n-----\nYÊU CẦU TIẾP THEO CỦA TÔI:\n"
REQUEST_RESERVE = 1000      # first message of a chat: room kept for the request when MEMORY and the handoff are sized
MIN_SECTIONS_ROOM = 1000    # less room than this for MEMORY + handoff: both stay whole, the message goes out in parts
MEMORY_FLOOR = 400          # MEMORY gives way to the handoff down to this (its dropped-lines note and newest notes)
MIN_BLOCK_PIECE = 400       # an older run of a handoff is trimmed into the room left only if at least this is left

# How a handoff is laid out, so that trimming follows its order (see trim_handoff)
HANDOFF_HEADER = "TÓM TẮT PHIÊN TRƯỚC:"           # a fallback resume puts this line first
EARLIER_HEAD = "Trước đó:"                         # exit/automatic handoffs: this run, then what came before
EARLIER_SEP = "\n\n" + EARLIER_HEAD + "\n"
TRANSCRIPT_HEAD = "Các trao đổi gần nhất:"          # summary of transcript.md: the last exchanges, oldest first
SUMMARY_FAILED = "(Copilot không tóm tắt được; đây là bản tóm tắt tự động.)"
SUMMARY_AUTO = "(Bản tóm tắt tự động do m365-cli lập.)"
OLDEST_FIRST = (SUMMARY_FAILED, SUMMARY_AUTO, TRANSCRIPT_HEAD)   # first lines of lists that grow at their end
HANDOFF_TRIM_NOTE = "[… đã lược bớt phần cũ của bản bàn giao]"
HANDOFF_MID_NOTE = "[… đã lược bớt phần giữa của bản bàn giao]"
HANDOFF_END_NOTE = "[… đã lược bớt phần cuối của bản bàn giao]"
LAST_SECTION_RES = (re.compile(r"việc còn dở", re.I), re.compile(r"\(\s*4\s*\)"), re.compile(r"bước tiếp theo", re.I))
DEFAULT_ERROR_PATTERNS = ["Something went wrong", "I'm sorry, I can't respond", "wasn't able to respond",
                          "too many requests", "reached the limit", "Đã xảy ra lỗi",
                          "Rất tiếc, đã xảy ra lỗi", "Rất tiếc, tôi không thể phản hồi",
                          "try again later", "volume of requests", "temporarily unable to respond",
                          "quá nhiều yêu cầu"]
THROTTLE_WAITS = (30, 60, 120)        # seconds before each re-send of a throttled reply (patchable in tests)
THROTTLE_MARKERS = ("volume of requests", "too many requests", "temporarily unable to respond",
                    "quá nhiều yêu cầu")   # not "try again later": generic errors say it too
PAUSE_SLICE = 0.5                     # waits are slept in slices so one Ctrl+C (backend.stop) ends them


CUT_NOTE = "[... đã cắt {n} ký tự để vừa tin nhắn; hãy gọi lại với phạm vi nhỏ hơn]"
DROP_NOTE = "[... đã bỏ {n} kết quả công cụ vì tin nhắn quá dài: {names}; hãy gọi lại ít công cụ hơn mỗi lượt]"
RESULT_END = "[[/RESULT]]"
RESULT_HEAD_RE = re.compile(r"^\[\[RESULT\s+(\S+)")
REFUSAL_MARKS = ("bị chặn", "thư mục dữ liệu của m365-cli", "Không được ghi")   # path refusals of the workspace
_alog, _tlog = log.get("agent"), log.get("tool")


def notice_head(ex) -> str:
    """A notice to put a sentence after: without its own closing punctuation (no "tomorrow.. Chuyển sang")."""
    return str(ex).rstrip().rstrip(".!?…;:,。 ")


def _min_len(r: str) -> int:
    """Smallest size a result can be cut to: header line + cut note + [[/RESULT]]."""
    tail = len(RESULT_END) + 1 if r.endswith(RESULT_END) else 0
    head = len(r.split("\n", 1)[0])
    return min(len(r), head + 1 + len(CUT_NOTE.format(n="9" * len(str(len(r))))) + tail)


def _cut_result(r: str, budget: int) -> str:
    """Cut one result at a line boundary to fit budget; never inside the header line, always keeps
    [[/RESULT]]. budget must be >= _min_len(r) (otherwise the minimal form is returned)."""
    if len(r) <= budget:
        return r
    tail = "\n" + RESULT_END if r.endswith(RESULT_END) else ""
    body = r[: len(r) - len(tail)]
    head, _, rest = body.partition("\n")
    note_len = len(CUT_NOTE.format(n="9" * len(str(len(r)))))
    keep = budget - (len(head) + 1 + note_len + len(tail)) - 1
    kept = ""
    if keep > 0:
        kept = rest[:keep]
        if rest[keep:keep + 1] != "\n":
            kept = kept[: max(kept.rfind("\n"), 0)]
    cut = len(body) - len(head) - 1 - len(kept) if rest or kept else 0
    note = CUT_NOTE.format(n=max(cut, 0))
    return head + "\n" + (kept + "\n" if kept else "") + note + tail


def _share(results: list, avail: int) -> list:
    """Water-filling with floors: short results stay whole, the rest is split evenly,
    nobody goes below its minimum (the caller guarantees the minimums fit)."""
    mins = [_min_len(r) for r in results]
    order = sorted(range(len(results)), key=lambda i: len(results[i]))
    later_min = sum(mins)
    shares, left = {}, avail
    for pos, i in enumerate(order):
        later_min -= mins[i]
        fair = left // (len(order) - pos)
        shares[i] = min(len(results[i]), max(mins[i], min(fair, left - later_min)))
        left -= shares[i]
    return [_cut_result(r, shares[i]) for i, r in enumerate(results)]


def _drop_line(dropped: list) -> str:
    names = []
    for r in dropped:
        m = RESULT_HEAD_RE.match(r)
        n = m.group(1) if m else "khác"
        if n not in names:
            names.append(n)
    return DROP_NOTE.format(n=len(dropped), names=", ".join(names))


def fit_results(results: list, limit: int) -> str:
    """Join tool results with a blank line. Over limit: short results stay whole and the leftover is
    shared among the long ones, each cut on a line boundary (header and [[/RESULT]] always kept).
    If even the minimal forms do not fit, the trailing results are replaced by one 'đã bỏ' line.
    The returned text is never longer than limit."""
    joined = "\n\n".join(results)
    if len(joined) <= limit or not results:
        return joined
    mins = [_min_len(r) for r in results]
    if sum(mins) + 2 * (len(results) - 1) <= limit:
        return "\n\n".join(_share(results, limit - 2 * (len(results) - 1)))
    for k in range(len(results) - 1, 0, -1):
        drop = _drop_line(results[k:])
        if sum(mins[:k]) + 2 * k + len(drop) <= limit:
            kept = _share(results[:k], limit - 2 * k - len(drop))
            return "\n\n".join(kept + [drop])
    return _drop_line(results)[:limit]


def strip_handoff_header(text: str) -> str:
    """Remove the header(s) a previous fallback resume put in front of a handoff, so it is never nested."""
    text = text.lstrip()
    while text.startswith(HANDOFF_HEADER):
        text = text[len(HANDOFF_HEADER):].lstrip()
    return text


def _head(text: str, limit: int) -> str:
    """text in at most limit chars, cut at a line boundary when one is in the second half."""
    if len(text) <= limit:
        return text
    if limit <= 0:
        return ""
    cut = text[:limit]
    if "\n" in cut[limit // 2:]:
        cut = cut[:cut.rfind("\n")]
    return cut.rstrip()


def _last_section_start(text: str):
    """Where the last section of a summary Copilot wrote begins ("(4) việc còn dở / bước tiếp theo"), else its
    last paragraph; None when neither is found."""
    lines = text.split("\n")
    for rx in LAST_SECTION_RES:
        for i, line in enumerate(lines[1:], 1):
            if rx.search(line):
                return len("\n".join(lines[:i])) + 1
    i = text.rfind("\n\n")
    return i + 2 if i > 0 else None


def _trim_summary(text: str, limit: int) -> str:
    """A summary Copilot wrote keeps its head and its last section (what is left to do); the middle goes."""
    start = _last_section_start(text)
    tail = text[start:].strip("\n") if start else ""
    if not tail.strip():                             # no last section found: keep the head
        return _head(text, limit - len(HANDOFF_END_NOTE) - 1) + "\n" + HANDOFF_END_NOTE
    if len(tail) > limit // 2:                       # a very long last section keeps its beginning
        tail = _head(tail, limit // 2 - len(HANDOFF_END_NOTE) - 1) + "\n" + HANDOFF_END_NOTE
    head = _head(text[:start].rstrip("\n"), limit - len(tail) - len(HANDOFF_MID_NOTE) - 2)
    return (head + "\n" if head else "") + HANDOFF_MID_NOTE + "\n" + tail


def _trim_oldest_first(text: str, limit: int) -> str:
    """A list that grows at its end (automatic or transcript summary): its oldest items ("- ...") go first and the
    note takes their place; with no item left to drop, the end (the newest) is kept."""
    lines = text.split("\n")
    items = [i for i, l in enumerate(lines) if l.startswith("- ")]
    for k in range(1, len(items) + 1):
        drop = set(items[:k])
        out = []
        for i, l in enumerate(lines):
            if i == items[0]:
                out.append(HANDOFF_TRIM_NOTE)
            if i not in drop:
                out.append(l)
        if len("\n".join(out)) <= limit:
            return "\n".join(out)
    keep = max(limit - len(HANDOFF_TRIM_NOTE) - 1, 0)
    end = text[len(text) - keep:] if keep else ""
    if "\n" in end[:keep // 2]:
        end = end[end.find("\n") + 1:]
    return HANDOFF_TRIM_NOTE + ("\n" + end if end else "")


def _trim_block(block: str, limit: int) -> str:
    """One run of a handoff in at most `limit` chars, cut by its own layout."""
    if len(block) <= limit:
        return block
    oldest_first = block.split("\n", 1)[0].strip() in OLDEST_FIRST
    return (_trim_oldest_first if oldest_first else _trim_summary)(block, limit)


def trim_handoff(text: str, limit: int) -> str:
    """The handoff in at most `limit` characters, cut according to its own order, with a note where it was cut:
    - this run + "Trước đó:" + older runs (exit and automatic handoffs): the newest runs stay whole; the first run
      that does not fit is trimmed into the room left by its own layout; only the runs older than it go (with a
      note). A run is dropped whole only when less than MIN_BLOCK_PIECE is left for it;
    - a list that grows at its end (automatic summary, transcript summary): its oldest items go first;
    - a summary Copilot wrote: its head and its last section stay, the middle goes.
    A leading "TÓM TẮT PHIÊN TRƯỚC:" line (fallback resume) always stays."""
    if len(text) <= limit:
        return text
    prefix = HANDOFF_HEADER + "\n" if text.startswith(HANDOFF_HEADER + "\n") else ""
    blocks = text[len(prefix):].split(EARLIER_SEP)          # the newest run first
    budget = limit - len(prefix)
    kept = ""                                               # the newer runs that stay whole
    for k, block in enumerate(blocks):
        sep = EARLIER_SEP if k else ""
        older = k < len(blocks) - 1
        mark = EARLIER_SEP + HANDOFF_TRIM_NOTE if older else ""    # says that older runs were left out
        if older and len(kept) + len(sep) + len(block) + len(mark) <= budget:
            kept += sep + block
            continue
        room = budget - len(kept) - len(sep) - len(mark)
        if k and room < MIN_BLOCK_PIECE:                    # too little left for a useful piece of this run
            return prefix + kept + EARLIER_SEP + HANDOFF_TRIM_NOTE
        return prefix + kept + sep + _trim_block(block, room) + mark
    return prefix + kept                                    # not reached: the whole text was over the limit


@dataclass
class TurnStat:
    copilot_secs: float      # time Copilot took to answer this message
    sent_chars: int
    reply_chars: int
    tools: int


@dataclass
class AskStat:
    request: str
    turns: list = field(default_factory=list)
    tool_secs: float = 0.0
    total_secs: float = 0.0
    format_errors: int = 0
    finished: bool = False
    tool_names: list = field(default_factory=list)   # tools Copilot called, in order

    @property
    def copilot_secs(self) -> float:
        return sum(t.copilot_secs for t in self.turns)


def _int(a: dict, key: str, default: int) -> int:
    try:
        return int(a.get(key) or default)
    except (TypeError, ValueError):
        raise ToolError(f"{key} phải là số nguyên (nhận được '{a.get(key)}').")


class NullUI:
    """Silent UI used by tests and evals. The real one lives in ui.py."""

    def progress(self, p): pass
    def prose(self, text): pass
    def tool(self, name, label): pass
    def tool_result(self, name, ok, summary): pass
    def tasks(self, text): pass
    def confirm(self, kind, title, detail): return True, ""
    def status(self, text): pass


LOG_COMMAND_CHARS = 200


def log_command(command) -> str:
    """A command as the log shows it: on one line, its first LOG_COMMAND_CHARS characters, plus its length when cut
    (commands often carry file contents or request text: heredocs, Set-Content -Value, git commit -m)."""
    one = " ".join(str(command).split())
    if len(one) <= LOG_COMMAND_CHARS:
        return one
    return f"{one[:LOG_COMMAND_CHARS]}… ({len(str(command))} ký tự)"


class Agent:
    def __init__(self, backend: Backend, workspace: Workspace, ui=None, max_steps: int = 25,
                 docs: DocLibrary | None = None, error_patterns: list | None = None,
                 max_chat_chars: int = 250_000, max_chat_turns: int = 60, retry_wait: float = 5.0,
                 env_facts: list | None = None,
                 on_turn: Optional[Callable[[str, str, float], None]] = None,
                 memory_text: Optional[Callable[[], str]] = None,
                 remember_fn: Optional[Callable[[str], str]] = None,
                 skills: Optional[SkillLibrary] = None,
                 tasks: Optional[TaskList] = None, allow_agent: bool = True):
        self.allow_agent = allow_agent
        self.skills = skills
        self.tasks = tasks
        self.on_turn = on_turn
        self.memory_text = memory_text
        self.remember_fn = remember_fn
        self.env_facts = list(env_facts or [])
        self.docs = docs if docs is not None else DocLibrary()
        self._docs_pending = False   # docs attached after the chat started: announce on the next message
        self.backend = backend
        self.ws = workspace
        self.ui = ui or NullUI()
        self.max_steps = max_steps
        self.started = False
        self.undo_stack = []      # (Path, previous bytes or None if the file did not exist)
        self.stats = []           # AskStat per request
        self.error_patterns = list(DEFAULT_ERROR_PATTERNS if error_patterns is None else error_patterns)
        self.max_chat_chars = max_chat_chars
        self.max_chat_turns = max_chat_turns
        self.retry_wait = retry_wait
        self.chat_chars = 0       # characters sent + received in the current Copilot chat
        self.chat_turns = 0       # messages sent in the current Copilot chat
        self.handoff = ""         # summary to carry into the next (new) chat
        self.earlier = ""         # what came before this run's requests: the handoff the session came in with, or the
                                  # summary Copilot wrote since; automatic summaries and the exit handoff chain onto it
        self._turn_hook_failed = False
        self._tool_note = ""      # what the running tool wrote (path, bytes), for its log line
        self._tool_error = ""     # a failed tool's error text when the program wrote it (ToolError...): log-safe

    # ------------------------------------------------------------------
    def new_chat(self) -> None:
        self.backend.new_chat()
        self._reset_chat()
        self.handoff = ""

    def _conversation_key(self) -> str:
        key = getattr(self.backend, "conversation_key", None)     # duck-typed backends may lack it
        try:
            return key() if key else ""
        except Exception:  # noqa: BLE001
            return ""

    def resume_chat(self) -> None:
        """The backend has reopened an earlier conversation: it already holds the context, so the next
        message is a normal one (no system prompt, no handoff)."""
        self._reset_chat()
        self.handoff = ""
        self.started = True
        self._reopened = True          # the chat holds earlier turns this run did not send
        self._docs_pending = bool(self.docs)      # the reopened chat may not know the docs attached now

    def _reset_chat(self) -> None:
        self.started = False
        self._reopened = False
        self._docs_pending = False
        self.chat_chars = 0
        self.chat_turns = 0

    def is_error_reply(self, text: str) -> bool:
        """Copilot's own error message (not a real answer). Replies with tool calls never count."""
        if "[[TOOL" in text:
            return False
        text = text.strip()
        if not text:
            return True
        if len(text) > MAX_ERROR_LEN:   # real error banners are short; a long reply is an answer
            return False
        low = text.lower()
        return any(p.lower() in low for p in self.error_patterns if p)

    def _error_what(self, reply: str) -> str:
        """What a log line may say about a reply that looked like an error: the pattern it matched and its length,
        never its words (a short real answer can contain "Something went wrong")."""
        low = reply.strip().lower()
        pat = next((p for p in self.error_patterns if p and p.lower() in low), "")
        return (f"mẫu \"{pat}\", " if pat else "trống, ") + f"{len(reply)} ký tự"

    def compact(self, ask_summary: bool = True) -> str:
        """Ask Copilot for a handoff summary (or build one automatically when ask_summary is False, e.g. the
        chat is exhausted), open a new chat; the next ask() starts it with the summary."""
        if not self.started:
            return "Chưa có gì để tóm tắt (chat còn trống)."
        summary = ""
        if ask_summary:
            try:
                summary = self._send(HANDOFF_PROMPT, AskStat("(compact)")).strip()
                if self.is_error_reply(summary):
                    summary = ""
            except BackendError as ex:
                _alog.warning(f"Copilot không tóm tắt được ({log.exc_text(ex)}): dùng bản tóm tắt tự động")
                summary = ""
        written = bool(summary)
        if summary:
            summary = self._clean_summary(summary)
            self.earlier = summary          # it sums up everything so far, the earlier handoff included
        else:                               # automatic: this run first, then what came before (as an exit handoff)
            summary = self._fallback_summary(asked=ask_summary)
            if self.earlier:
                summary += EARLIER_SEP + strip_handoff_header(self.earlier)
            summary = self._clean_summary(summary)
        _alog.info(f"tóm tắt chat ({'Copilot viết' if written else 'tự động'}, {len(summary)} ký tự; "
                   f"chat cũ {self.chat_chars} ký tự, {self.chat_turns} lượt): mở chat mới")
        self.backend.new_chat()
        self._reset_chat()
        self.handoff = summary
        return summary

    @staticmethod
    def _clean_summary(summary: str) -> str:
        """Defuse [[TOOL]]/[[END]] markers and bound the summary to MAX_HANDOFF_CHARS, cut by its own order."""
        summary = re.sub(r"\[(?=\[)", "[ ", summary)   # no "[[" survives any run of brackets
        return trim_handoff(summary, MAX_HANDOFF_CHARS)

    def _fallback_summary(self, asked: bool = True) -> str:
        """The automatic summary (recent requests, files changed). `asked`: Copilot was asked for one and failed."""
        reqs = [s.request.replace("\n", " ")[:200] for s in self.stats if s.request != "(compact)"][-5:]
        files = []
        for p, _ in self.undo_stack:
            r = self.ws.rel(p)
            if r not in files:
                files.append(r)
        lines = [SUMMARY_FAILED if asked else SUMMARY_AUTO,
                 "Các yêu cầu gần nhất của tôi:"] + [f"- {r}" for r in reqs]
        if files:
            lines += ["File đã sửa/tạo: " + ", ".join(files[-30:])]
        return "\n".join(lines)

    def attach_docs(self, root: str, cache_dir=None, progress=None) -> IndexStats:
        stats = self.docs.add(root, cache_dir, progress)
        if self.started:
            self._docs_pending = True
        return stats

    def _docs_prompt(self) -> str:
        if not self.docs:
            return ""
        listing = "\n".join(f"- {c.name}: {c.files} file, {c.chunks} chunk" for c in self.docs.collections)
        return DOCS_PROMPT.replace("{collections}", listing)

    def _memory_lines(self) -> list:
        """MEMORY.md as its non-empty lines ([[TOOL]] markers defused); [] without project memory."""
        if not self.memory_text:
            return []
        text = re.sub(r"\[(?=\[)", "[ ", self.memory_text() or "")   # defuse [[TOOL]] markers stored in memory
        return [l for l in text.splitlines() if l.strip()]

    @staticmethod
    def _memory_section(lines: list, limit: int) -> str:
        """The BỘ NHỚ DỰ ÁN section with at most `limit` characters of notes: read_memory's own trimming (the
        newest lines, after a line saying how many older ones were left out)."""
        return MEMORY_HEAD + keep_newest_lines(lines, limit) + "\n\n" if lines else ""

    def _skill_cap(self) -> int:
        """Largest skill page: within the tool output limit and the message limit, minus the result wrapper."""
        return max(500, min(self.ws.max_output, self.backend.max_message_chars) - 100)

    def _skills_prompt(self) -> str:
        """The KỸ NĂNG section (tool help + rule), whole section within SKILLS_SECTION_CHARS; empty without skills."""
        if self.skills is None or not len(self.skills):
            return ""
        room = SKILLS_SECTION_CHARS - len(SKILLS_PROMPT.replace("{list}", ""))
        listing = re.sub(r"\[(?=\[)", "[ ", self.skills.prompt_section(max(room, 0)))   # defuse tool markers
        return SKILLS_PROMPT.replace("{list}", listing)

    def _tasks_prompt(self) -> str:
        return TASKS_PROMPT if self.tasks is not None else ""

    def _store_prompt(self) -> str:
        return STORE_PROMPT if getattr(self.ws, "store", None) is not None else ""

    def _todo(self, a: dict) -> str:
        """Run one todo action; returns the rendered list. ValueError (Vietnamese) on bad input."""
        if self.tasks is None:
            raise ValueError("Phiên này không có danh sách việc.")
        tl, action = self.tasks, str(a.get("action", "")).strip().lower()
        try:
            if action == "add":
                titles = [t.strip() for t in str(a.get("content", "")).split("\n") if t.strip()]
                if not titles and str(a.get("title", "")).strip():
                    titles = [str(a["title"])]
                if not titles:
                    raise ValueError("Thiếu việc cần thêm (title hoặc [[CONTENT]], mỗi dòng một việc).")
                for t in titles:
                    tl.add(t, str(a.get("note", "")))
            elif action in ("start", "done", "block"):
                tl.set_status(a.get("id", ""), {"start": "in_progress", "done": "completed", "block": "blocked"}[action])
            elif action == "update":
                if "title" not in a and "note" not in a:
                    raise ValueError("update cần title hoặc note.")
                tl.update(a.get("id", ""), a.get("title"), a.get("note"))
            elif action == "clear":
                tl.clear(done_only=str(a.get("id", "")).strip().lower() == "done")
            elif action != "list":
                raise ValueError(f"action '{action}' không hợp lệ (add, start, done, block, update, list, clear).")
        finally:
            warn = tl.take_warning()
            if warn:
                self.ui.status(warn)
        text = tl.render()
        if action != "list":
            self.ui.tasks(text)
        return text

    def _first_builder(self):
        """build(request) for the first message of a new chat, sized once (every call has the same overhead).
        MEMORY and the handoff share what the other sections leave, minus REQUEST_RESERVE. The handoff (the work in
        progress) comes first: MEMORY gives way down to MEMORY_FLOOR (oldest lines dropped, with its note), and only
        then is the handoff trimmed (by its own order, with a note). With less room than MIN_SECTIONS_ROOM both stay
        whole and _plan sends the message in parts; nothing is cut silently."""
        env = "MÔI TRƯỜNG:\n" + "".join(f"- {f}\n" for f in self.env_facts) + "\n" if self.env_facts else ""
        values = {"cwd": str(self.ws.root), "os_name": platform.system() or os.name,
                  "shell": self.ws.shell, "env": env, "docs": self._docs_prompt(),
                  "skills": self._skills_prompt(), "tasks": self._tasks_prompt(), "store": self._store_prompt(),
                  "agent": AGENT_PROMPT if self.allow_agent else ""}

        def compose(request: str, memory: str, handoff: str) -> str:
            if handoff:
                request = HANDOFF_INTRO + handoff + HANDOFF_OUTRO + request
            v = dict(values, memory=memory, request=request)
            # one pass (not str.format: the prompt contains C braces; not sequential: values may contain placeholders)
            return re.sub(r"\{(cwd|os_name|shell|env|docs|memory|skills|tasks|store|agent|request)\}",
                          lambda m: v[m.group(1)], SYSTEM_PROMPT)

        lines, handoff = self._memory_lines(), self.handoff
        memory = self._memory_section(lines, MAX_MEMORY_CHARS)
        fixed = len(compose("", "", "")) + (len(HANDOFF_INTRO) + len(HANDOFF_OUTRO) if handoff else 0)
        room = self.backend.max_message_chars - fixed - REQUEST_RESERVE
        if len(memory) + len(handoff) > room >= MIN_SECTIONS_ROOM:
            handoff = trim_handoff(handoff, room - min(len(memory), MEMORY_FLOOR))
            memory = self._memory_section(lines, min(MAX_MEMORY_CHARS, room - len(handoff) - len(MEMORY_HEAD) - 2))
        return lambda request: compose(request, memory, handoff)

    def _first_message(self, request: str) -> str:
        return self._first_builder()(request)

    @staticmethod
    def _is_throttle(reply: str) -> bool:
        low = reply.lower()
        return any(m in low for m in THROTTLE_MARKERS)

    def _pause(self, secs: float) -> None:
        """Wait before a re-send. One Ctrl+C while busy only asks the backend to stop (there is no reply to stop
        now), so the wait watches for that request and then aborts the request (KeyboardInterrupt)."""
        left = secs
        while True:
            if getattr(self.backend, "stop_requested", False):
                raise KeyboardInterrupt
            if left <= 0:
                return
            step = min(PAUSE_SLICE, left)
            time.sleep(step)
            left -= step

    def _send(self, msg: str, stat: AskStat) -> str:
        msg = self._fit(msg)
        t = time.time()
        _alog.debug(f"gửi (300 ký tự đầu): {log.clip(msg)}")
        reply = self.backend.send(msg, progress=self.ui.progress)
        if self.is_error_reply(reply):
            what = self._error_what(reply)
            if self._is_throttle(reply):
                for i, wait in enumerate(THROTTLE_WAITS, 1):
                    _alog.warning(f"Copilot giới hạn tần suất ({what}): chờ {wait}s rồi gửi lại ({i}/{len(THROTTLE_WAITS)})")
                    self.ui.status(f"Copilot đang giới hạn tần suất; chờ {wait} giây rồi thử lại ({i}/{len(THROTTLE_WAITS)})…")
                    self._pause(wait)
                    reply = self.backend.send(msg, progress=self.ui.progress)
                    if not self.is_error_reply(reply):
                        break
            else:
                _alog.warning(f"Copilot báo lỗi ({what}): gửi lại sau {self.retry_wait:g}s")
                self.ui.status("Copilot báo lỗi, thử lại…")
                self._pause(self.retry_wait)
                reply = self.backend.send(msg, progress=self.ui.progress)
            if self.is_error_reply(reply):
                raise BackendError("Copilot báo lỗi: " + reply.strip().replace("\n", " ")[:80],
                                   log_text=f"Copilot báo lỗi ({self._error_what(reply)})")
        secs = time.time() - t
        _alog.debug(f"nhận (300 ký tự đầu): {log.clip(reply)}")
        if self.on_turn:
            try:
                self.on_turn(msg, reply, secs)
            except Exception as ex:   # noqa: BLE001 - a bug in the session's bookkeeping must not lose the reply
                text = log.unexpected(ex, "store")          # (store write failures are the store's own warnings)
                if not self._turn_hook_failed:
                    self._turn_hook_failed = True
                    self.ui.status(text)
        stat.turns.append(TurnStat(secs, len(msg), len(reply), 0))
        self.chat_chars += len(msg) + len(reply)
        self.chat_turns += 1
        return reply

    def _plan(self, request: str, build, recap: str = "") -> tuple:
        """(leading messages, last message): a request that does not fit one Copilot message (counting the
        overhead `build` adds) is split into parts; the first carries the overhead, the last restates the request.
        When the overhead leaves too little room, it is sent alone as part 1; when it does not fit one message by
        itself, the whole message is split at line boundaries. Nothing is truncated."""
        limit = self.backend.max_message_chars
        msg = build(request)
        if len(msg) <= limit:
            return [], msg
        recap = make_recap(recap or request)
        avail = limit - len(build(""))
        if avail >= limit // 4:
            parts = split_message(request, avail, recap)
            if len(parts) < 2:
                return [], msg
            return [build(parts[0])] + parts[1:-1], parts[-1]
        parts = split_message(request, limit, recap, lead=1)
        head = build(part_prefix(1, len(parts) + 1))
        if len(head) <= limit:
            return [head] + parts[:-1], parts[-1]
        parts = split_message(msg, limit, recap)
        return parts[:-1], parts[-1]

    def _send_leading(self, leading: list, stat: AskStat) -> None:
        """Send the leading parts of a long request; their replies are ignored (tool calls are not run)."""
        warned = False
        total = len(leading) + 1
        i = 0
        while leading:
            i += 1
            part = leading[0]
            self.ui.status(f"Yêu cầu dài, đang gửi phần {i}/{total}…")
            reply = self._send(part, stat)
            _alog.info(f"phần {i}/{total}: gửi {stat.turns[-1].sent_chars} ký tự, nhận {len(reply)} ký tự")
            leading.pop(0)              # delivered: never sent again, even if a later part gets a notice
            if parse_reply(reply).calls and not warned:
                warned = True
                self.ui.status("Copilot gọi công cụ khi tôi còn đang gửi các phần đầu của yêu cầu; "
                               "bỏ qua các lệnh đó, tiếp tục gửi phần sau.")

    def ask(self, request: str, recap: str = "") -> str:
        """Handle one user request end-to-end. Returns Copilot's final answer."""
        if self.started and (self.chat_chars >= self.max_chat_chars or self.chat_turns >= self.max_chat_turns):
            _alog.info(f"chat đã dài ({self.chat_chars} ký tự, {self.chat_turns} lượt): tóm tắt và mở chat mới")
            self.ui.status("Cuộc chat đã dài, đang tóm tắt để chuyển sang chat mới…")
            self.compact()
        stat = AskStat(request)
        self.stats.append(stat)
        t_start = time.time()
        if not self.started:
            build = self._first_builder()
        elif self._docs_pending:
            build = lambda r: self._docs_prompt() + "YÊU CẦU CỦA TÔI:\n" + r
        else:
            build = lambda r: r
        leading, msg = self._plan(request, build, recap)
        _alog.info(f"yêu cầu: {len(request)} ký tự" + (f", gửi thành {len(leading) + 1} phần" if leading else ""))
        _alog.debug(f"yêu cầu (300 ký tự đầu): {log.clip(request)}")
        self._docs_pending = False
        self.started = True
        format_retries = mangled_run = 0
        steps = switches = 0
        switched_from = ""
        auto_resent = False
        outcome = "lỗi"
        try:
            while steps < self.max_steps:
                try:
                    self._send_leading(leading, stat)
                    reply = self._send(msg, stat)
                except ModelLimitError as ex:
                    _alog.warning(f"hết lượt model {getattr(self.backend, 'current_model', '') or ''}: {log.exc_text(ex)}")
                    if switches >= 3:
                        raise
                    switch = getattr(self.backend, "switch_model_in_chat", None)   # duck-typed backends may lack it
                    if self.chat_turns > 0 or getattr(self, "_reopened", False):
                        # Seen on the real Copilot (ss14, 09/12): after a quota notice, changing the model in a
                        # chat that already has turns lands in a new conversation without them. Only a chat with
                        # nothing before this message may keep going in place.
                        switch = None
                    left = False
                    chat_before = self._conversation_key()
                    try:
                        same = switch() if switch else None
                    except ChatLeftError:       # the page left the conversation (state restored): new-chat path
                        same, left = None, True
                    if same:
                        switches += 1
                        switched_from = chat_before
                        _alog.info(f"đổi sang model {same} ngay trong cuộc chat, gửi lại")
                        self.ui.status(f"{notice_head(ex)}. Chuyển sang {same} ngay trong cuộc chat này "
                                       "(giữ nguyên ngữ cảnh)…")
                        continue        # re-send what got the notice, same chat; no step used
                    if (getattr(ex, "auto_switched", False) and not left and switch is not None
                            and not auto_resent):
                        auto_resent = True          # once: the same notice again means the picker did not move
                        switches += 1
                        self.backend.current_model = "Auto"
                        _alog.info("Copilot đã tự chuyển cuộc chat sang Auto; gửi lại trong cuộc chat này")
                        self.ui.status(f"{notice_head(ex)}. Copilot đã tự chuyển cuộc chat này sang Auto; "
                                       "tiếp tục trong cuộc chat này (giữ nguyên ngữ cảnh)…")
                        continue
                    new = self.backend.use_next_model()
                    if new is None:
                        raise
                    switches += 1
                    _alog.info(f"đổi sang model {new or 'mặc định'}, mở chat mới")
                    self.ui.status(f"{notice_head(ex)}. Chuyển sang {new or 'mặc định'}, mở chat mới…")
                    self.compact(ask_summary=False)   # never ask the exhausted chat: automatic summary
                    leading, msg = self._plan(request, self._first_builder(), recap)
                    self.started = True
                    continue            # a model switch does not use up a step
                if switched_from:
                    chat_now = self._conversation_key()
                    lost = bool(chat_now) and chat_now != switched_from
                    switched_from = ""
                    if lost:
                        # Copilot opened a new conversation when the model changed: the reply came without our
                        # context. Drop it and start over in a fresh chat that carries the automatic summary.
                        _alog.warning("đổi model trong chat: Copilot đã mở cuộc chat mới (mất ngữ cảnh); gửi lại "
                                      "kèm bản tóm tắt")
                        self.ui.status("Sau khi đổi model, Copilot đã mở cuộc chat mới nên mất ngữ cảnh; "
                                       "gửi lại kèm bản tóm tắt…")
                        self.compact(ask_summary=False)
                        leading, msg = self._plan(request, self._first_builder(), recap)
                        self.started = True
                        continue
                steps += 1
                parsed = parse_reply(reply)
                turn = stat.turns[-1]
                turn.tools = len(parsed.calls)
                _alog.info(f"lượt {steps}: gửi {turn.sent_chars} ký tự, nhận {turn.reply_chars} ký tự sau "
                           f"{turn.copilot_secs:.1f}s; công cụ: {', '.join(c.name for c in parsed.calls) or 'không'}"
                           + (f"; lỗi định dạng: {len(parsed.errors)}" if parsed.errors else "")
                           + ("; có vẻ bị giao diện làm hỏng" if not parsed.calls and not parsed.errors
                              and looks_mangled(reply) else ""))
                if not parsed.calls:
                    if parsed.errors and format_retries < 2:
                        format_retries += 1
                        stat.format_errors += 1
                        msg = FORMAT_REMINDER.format(errors="\n".join(parsed.errors))
                        continue
                    if not parsed.errors and looks_mangled(reply) and mangled_run < 2:
                        mangled_run += 1
                        stat.format_errors += 1
                        msg = MANGLED_REMINDER
                        continue
                    stat.finished = True
                    outcome = "xong"
                    return parsed.text or reply
                mangled_run = 0
                stat.tool_names.extend(call.name for call in parsed.calls)
                if parsed.text:
                    self.ui.prose(parsed.text)
                if parsed.errors:
                    stat.format_errors += 1
                t_tools = time.time()
                results = []
                for i, call in enumerate(parsed.calls):
                    ok, body, stop = self._run(call)
                    results.append(format_result(call.name, body, ok))
                    if stop:
                        skipped = [x.name for x in parsed.calls[i + 1:]]
                        if skipped:
                            results.append("Các công cụ sau KHÔNG được chạy vì người dùng đã từ chối bước trước: "
                                           + ", ".join(skipped))
                        break
                stat.tool_secs += time.time() - t_tools
                if parsed.errors:
                    results.append(FORMAT_REMINDER.format(errors="\n".join(parsed.errors)))
                msg = fit_results(results, self.backend.max_message_chars)
            outcome = f"dừng sau {self.max_steps} vòng công cụ (chưa xong)"
            _alog.warning(outcome)
            return f"(Dừng sau {self.max_steps} vòng công cụ. Gõ 'tiếp tục' để Copilot làm tiếp.)"
        except KeyboardInterrupt:
            outcome = "dừng (Ctrl+C)"
            raise
        finally:
            stat.total_secs = time.time() - t_start
            _alog.info(f"kết thúc yêu cầu: {outcome} sau {stat.total_secs:.1f}s, {len(stat.turns)} lượt Copilot "
                       f"({stat.copilot_secs:.1f}s), công cụ {stat.tool_secs:.1f}s")

    # ------------------------------------------------------------------
    def undo(self) -> str:
        if not self.undo_stack:
            return "Không có thay đổi nào để hoàn tác."
        p, data = self.undo_stack.pop()
        if data is None:
            try:
                p.unlink()
            except OSError as ex:
                return f"Không xóa được {self.ws.rel(p)}: {ex}"
            return f"Đã xóa file mới tạo {self.ws.rel(p)}."
        p.write_bytes(data)
        return f"Đã khôi phục {self.ws.rel(p)}."

    def _fit(self, msg: str) -> str:
        limit = self.backend.max_message_chars
        if len(msg) <= limit:
            return msg
        note = f"\n\n[Tin nhắn đã bị cắt vì vượt {limit} ký tự; hãy yêu cầu phần nhỏ hơn.]"
        return self.ws.truncate(msg, limit - len(note) - 200) + note

    def _apply(self, p: Path, tf) -> str:
        self.undo_stack.append((p, p.read_bytes() if p.exists() else None))
        return self.ws.apply_write(p, tf)

    def _need_docs(self) -> None:
        if not self.docs:
            raise ToolError("Chưa đính kèm tài liệu nào (dùng --docs <thư mục> hoặc /docs add <thư mục>).")

    def _doc_search(self, a: dict) -> str:
        self._need_docs()
        query = str(a.get("query", "")).strip()
        if not query:
            raise ToolError("Thiếu tham số query.")
        k = max(1, min(_int(a, "k", 6), MAX_DOC_HITS))
        per_source, out = {}, []
        for h in self.docs.search(query, k * 3, a.get("path", "")):
            if per_source.get(h.source, 0) >= 2:
                continue
            per_source[h.source] = per_source.get(h.source, 0) + 1
            out.append(f"[{h.id}] {h.source} # {h.heading}\n{h.snippet}")
            if len(out) >= k:
                break
        return self.ws.truncate("\n\n".join(out)) if out else "(không có kết quả)"

    def _doc_read(self, a: dict) -> str:
        self._need_docs()
        neighbors = max(0, min(_int(a, "neighbors", 0), MAX_DOC_NEIGHBORS))
        try:
            return self.ws.truncate(self.docs.read(str(a.get("id", "")).strip(), neighbors))
        except DocError as ex:
            raise ToolError(str(ex))

    def _run(self, call):
        """Run one tool call, logged (area tool): returns (ok, body, stop_remaining)."""
        t = time.time()
        self._tool_note = self._tool_error = ""
        try:
            ok, body, stop = self._run_tool(call)
        except BaseException as ex:
            _tlog.warning(f"{call.name}: dừng giữa chừng sau {time.time() - t:.2f}s ({type(ex).__name__})")
            raise
        self._log_tool(call, ok, body, stop, time.time() - t)
        return ok, body, stop

    def _log_tool(self, call, ok: bool, body: str, stop: bool, secs: float) -> None:
        """name, ok/error, secs, result chars; paths and commands, never contents (spec §1)."""
        a = call.args
        parts = [f"{call.name}: {'ok' if ok else ('bị từ chối' if stop else 'lỗi')} sau {secs:.2f}s, "
                 f"kết quả {len(body)} ký tự"]
        if call.name == "run_command":
            head = body.split("\n", 1)[0]
            m = re.match(r"\[exit code (-?\d+)\]", head)
            parts.append(f'lệnh "{log_command(a.get("command", ""))}" → ' + (f"exit {m.group(1)}" if m else
                                                                 ("hết thời gian" if "Hết thời gian" in head else "-")))
        elif a.get("path"):
            parts.append(f"path {a.get('path')}")
        if call.name == "search":
            parts.append(f"pattern {len(str(a.get('pattern', '')))} ký tự" + (f", glob {a['glob']}" if a.get("glob") else ""))
        elif call.name == "todo":
            parts.append(f"action {a.get('action', '')}" + (f" id {a['id']}" if a.get("id") else ""))
        elif call.name == "skill":
            parts.append(f"skill {a.get('name', '')}")
        if self._tool_note:
            parts.append(self._tool_note)
        if not ok and not stop and self._tool_error:     # only the program's own error text: a failed tool's body
            parts.append("lỗi: " + " ".join(self._tool_error.split())[:200])   # may carry Copilot's words (agent)
        refused = not ok and any(mark in body for mark in REFUSAL_MARKS)
        (_tlog.warning if refused else _tlog.info)("; ".join(parts))

    def _run_tool(self, call):
        """Returns (ok, body, stop_remaining)."""
        name, a = call.name, call.args
        label = " ".join(str(v) for k, v in a.items() if k not in ("content", "old", "new"))
        try:
            if name not in KNOWN_TOOLS:
                raise ToolError(f"Không có công cụ '{name}'. Các công cụ: {', '.join(KNOWN_TOOLS)}.")
            if name == "skill":
                self.ui.tool(name, label)
                if self.skills is None or not len(self.skills):
                    raise ToolError("Chưa có skill nào.")
                skill_name = str(a.get("name", "")).strip()
                if not skill_name:
                    raise ToolError("Thiếu tham số name.")
                try:
                    out = self.skills.read(skill_name, str(a.get("file", "")), _int(a, "start", 1),
                                          self._skill_cap())
                except SkillError as ex:
                    raise ToolError(str(ex))
                self.ui.tool_result(name, True, f"{out.count(chr(10)) + 1} dòng")
                return True, out, False
            if name == "agent":
                self.ui.tool(name, str(a.get("description", "")))
                if not self.allow_agent:
                    raise ToolError("Subagent không được gọi agent lồng nhau.")
                description = " ".join(str(a.get("description", "")).split())
                prompt = str(a.get("content", "")).strip()
                if not description:
                    raise ToolError("Thiếu tham số description.")
                if not prompt:
                    raise ToolError("Thiếu yêu cầu cho subagent trong [[CONTENT]].")
                ok, out = run_subagent(self, description, prompt)
                self.ui.tool_result(name, ok, out.split("\n", 1)[0] if ok else out)
                return ok, out, False
            if name == "todo":
                self.ui.tool(name, label)
                out = self.ws.truncate(self._todo(a))
                self.ui.tool_result(name, True, out.rsplit("\n", 1)[-1])
                return True, out, False
            if name == "remember":
                self.ui.tool(name, label)
                if self.remember_fn is None:
                    raise ToolError("Phiên này không có bộ nhớ dự án.")
                text = str(a.get("text", "")).strip()
                if not text:
                    raise ToolError("Thiếu tham số text.")
                try:
                    line = self.remember_fn(text)
                except ValueError as ex:
                    raise ToolError(str(ex))
                self.ui.tool_result(name, True, "đã lưu")
                return True, "Đã lưu vào MEMORY.md: " + line, False
            if name in READ_TOOLS:
                self.ui.tool(name, label)
                if name == "list_dir":
                    out = self.ws.list_dir(a.get("path", "."), a.get("depth", 2))
                elif name in ("doc_search", "doc_read"):
                    out = self._doc_search(a) if name == "doc_search" else self._doc_read(a)
                elif name == "read_file":
                    out = self.ws.read_file(a.get("path", ""), a.get("start", 1), a.get("end"))
                else:
                    out = self.ws.search(a.get("pattern", ""), a.get("glob", ""), a.get("path", "."),
                                         a.get("context", 0))
                if name == "doc_search":
                    summary = "không có kết quả" if out.startswith("(") else f"{out.count(chr(10) + chr(10)) + 1} kết quả"
                elif name == "read_file":
                    summary = out.split("\n", 1)[0]
                else:
                    summary = f"{out.count(chr(10)) + 1} dòng"
                self.ui.tool_result(name, True, summary)
                return True, out, False

            if name in ("write_file", "edit_file"):
                if name == "write_file":
                    p, tf, diff = self.ws.prepare_write(a.get("path", ""), a.get("content", ""))
                elif len(a.get("edits") or ()) > 1:
                    p, tf, diff = self.ws.prepare_multi_edit(a.get("path", ""), a["edits"])
                else:
                    p, tf, diff = self.ws.prepare_edit(a.get("path", ""), a.get("old"), a.get("new"))
                title = f"{'Ghi' if name == 'write_file' else 'Sửa'} {self.ws.rel(p)}"
                if name == "edit_file" and len(a.get("edits") or ()) > 1:
                    title += f" ({len(a['edits'])} chỗ)"
                ok, note = self.ui.confirm("edit", title, diff)
                if not ok:
                    return False, "Người dùng TỪ CHỐI thay đổi này." + (f" Chỉ dẫn: {note}" if note else ""), True
                out = self._apply(p, tf)
                try:
                    self._tool_note = f"ghi {self.ws.rel(p)} {p.stat().st_size} byte"
                except OSError:
                    pass
                plus = sum(1 for l in diff.splitlines() if l.startswith("+") and not l.startswith("+++"))
                minus = sum(1 for l in diff.splitlines() if l.startswith("-") and not l.startswith("---"))
                self.ui.tool_result(name, True, f"{self.ws.rel(p)} (+{plus} -{minus})")
                return True, out, False

            # run_command
            cmd = a.get("command", "")
            ok, note = self.ui.confirm("command", "Chạy lệnh", cmd)
            if not ok:
                return False, "Người dùng TỪ CHỐI chạy lệnh này." + (f" Chỉ dẫn: {note}" if note else ""), True
            self.ui.tool(name, cmd)
            t = time.time()
            out = self.ws.run_command(cmd, a.get("timeout", 120))
            first = out.split("\n", 1)[0]
            self.ui.tool_result(name, "[exit code 0]" in first, f"{first} ({time.time() - t:.1f}s)\n" + out.split("\n", 1)[-1])
            return True, out, False
        except ToolError as ex:
            self.ui.tool_result(name, False, str(ex))
            self._tool_error = str(ex)
            return False, str(ex), False
        except (ValueError, OSError, StoreBusy) as ex:      # StoreBusy: another window holds the store's lock
            self.ui.tool_result(name, False, str(ex))
            self._tool_error = f"Lỗi: {ex}"
            return False, f"Lỗi: {ex}", False
