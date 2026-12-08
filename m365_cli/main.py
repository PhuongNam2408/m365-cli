"""m365-cli: a Claude-Code-like terminal agent backed by Microsoft 365 Copilot."""
from __future__ import annotations

import argparse
import json
import os
import re
import signal
import sys
import time
from pathlib import Path

from . import bugreport, log, paths
from .agent import EARLIER_HEAD, HANDOFF_HEADER, TRANSCRIPT_HEAD, Agent, strip_handoff_header
from .backends.base import BackendError
from .confirm import c
from .docs import DocError
from .inputs import expand_mentions, read_block
from .session import (ACTIVE, BROKEN, CLOSED, MemoryChanged, SessionBusy, SessionInfo, SessionStore, claim,
                      owned_elsewhere)
from .skills import SkillLibrary, default_dirs
from .tasks import TaskList
from .tools import Workspace
from .ui import TerminalUI

APP_DIR = paths.app_dir()
SKILL_BODY_CHARS = 8000    # skill body inlined by /<skill>; the rest is read with the skill tool
RESUME_EXCHANGES = 10      # exchanges summarised from transcript.md when a session has no handoff.md
RESUME_CHARS = 300
SOURCE_ONLY = ("daemon", "job", "eval")   # they start `python -m m365_cli ...`: impossible from m365-cli.exe
FORGET_ASK_OVER = 3        # /forget asks first when more lines than this match
STATUS_VI = {"active": "đang mở", "closed": "đã đóng", "crashed": "bị ngắt", "broken": "(hỏng)"}
START_CANCELLED = "Đã hủy khi đang khởi động."
EXIT_REFUSED, EXIT_CANCELLED = 2, 130      # refused before starting (profile busy, bad folder, bad M365_HOME); Ctrl+C

HELP = """\
Lệnh trong phiên:
  /model [tên]   xem / đổi model (vd: /model Opus 5.5, /model Auto, /model GPT-6)
  /new           bắt đầu cuộc chat Copilot mới
  /compact       tóm tắt cuộc chat rồi chuyển sang chat mới (khi chat quá dài)
  /undo          hoàn tác thay đổi file gần nhất (gọi nhiều lần để lùi tiếp)
  /docs          xem các bộ tài liệu đã đính kèm; /docs add <thư mục> để thêm bộ mới
  /stats         thời gian và số lượt của các yêu cầu trong phiên
  /sessions      liệt kê các phiên gần đây của thư mục này
  /resume [số|id]  tiếp tục một phiên cũ (không có tham số: hiện danh sách để chọn)
  /skills        liệt kê các skill (kỹ năng) có sẵn;  /<tên skill> [yêu cầu]  chạy yêu cầu theo skill đó
  /tasks         xem danh sách việc của phiên;  /plan  xem plan mới nhất (m365:plans)
  /remember <nội dung>  ghi một ý vào bộ nhớ dự án (MEMORY.md trong kho dự án)
  /memory        xem bộ nhớ dự án;  /forget <chuỗi>  xóa các dòng chứa chuỗi đó
  /project       in đường dẫn kho dự án (~/.m365/projects/...) của dự án hiện tại
  /cd <thư mục>  chuyển sang dự án khác (đóng phiên này, mở phiên của thư mục mới)
  /yes           tự đồng ý mọi thay đổi file và lệnh từ giờ (cẩn thận!)
  /bug [--chat]  gom log và thông tin máy vào một file zip để báo lỗi (--chat: kèm cả nội dung trò chuyện)
  /help          trợ giúp
  /exit          thoát (ghi bản bàn giao, đóng phiên)
Nhập liệu:
  dòng kết thúc bằng \\         nhập tiếp ở dòng sau
  \"\"\" (một dòng riêng)         mở khối dán: dán nội dung nhiều dòng, rồi một dòng \"\"\" nữa để gửi cả khối
  @src/main.c   @"tên có dấu cách.txt"   đính kèm nội dung file (trong thư mục làm việc) vào tin nhắn
Ctrl+C khi Copilot đang trả lời: dừng câu trả lời, quay về dấu nhắc. Ctrl+C hai lần trong 2 giây ở dấu nhắc: thoát.
Đóng cửa sổ thay vì /exit thì phiên bị coi là bị ngắt: lần chạy sau tool hỏi có tiếp tục không (hoặc gõ /resume).
"""


def load_config(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def unattended() -> bool:
    """Run by the job runner (M365_CLI_UNATTENDED=1): nobody can answer, and the session stays in its copy."""
    return os.environ.get("M365_CLI_UNATTENDED") == "1"


def within(p: Path, folder: Path) -> bool:
    """p (resolved) is folder itself or inside it."""
    return p == folder or folder in p.parents


def read_input(prompt: str) -> str:
    """One message: a trailing \\ continues on the next line; a line of three double quotes opens a pasted block."""
    return read_block(lambda p: input(c(p, "2")), input(prompt))


def ask_yes(prompt: str) -> bool:
    """A (c/K) question: only c/có/y/yes is yes; Enter or end of input is No."""
    try:
        ans = read_input(prompt)
    except EOFError:
        return False
    return ans.strip().lower() in ("c", "có", "co", "y", "yes")


def agent_options(cfg: dict) -> dict:
    """Agent kwargs from config.json (chat limits) and selectors.json (error_patterns)."""
    opts = {}
    if "max_chat_chars" in cfg:
        opts["max_chat_chars"] = cfg["max_chat_chars"]
    if "max_chat_turns" in cfg:
        opts["max_chat_turns"] = cfg["max_chat_turns"]
    try:
        sel = json.loads((paths.resource_dir() / "selectors.json").read_text(encoding="utf-8"))
        if sel.get("error_patterns"):
            opts["error_patterns"] = sel["error_patterns"]
    except (OSError, ValueError):
        pass
    return opts


def make_backend(cfg: dict, args):
    fake = os.environ.get("M365_CLI_FAKE_BACKEND")     # test-only hook: scripted replies, no browser
    if fake:
        from .backends.fake import FakeBackend
        return FakeBackend(fake)
    from .backends.edge import EdgeBackend
    return EdgeBackend(
        url=cfg.get("copilot_url", "https://m365.cloud.microsoft/chat"),
        profile_dir=str(paths.profile_dir(cfg)),
        headless=args.headless if args.headless is not None else cfg.get("headless", False),
        selectors_path=str(paths.resource_dir() / "selectors.json"),
        reply_timeout=cfg.get("reply_timeout_sec", 300),
        reply_hard_cap=cfg.get("reply_hard_cap_sec", 2400),
        max_message_chars=cfg.get("max_message_chars", 15000),
        model=args.model if args.model is not None else cfg.get("model", ""),
        channel=cfg.get("browser_channel", "msedge"),
        window=cfg.get("window", "normal"),
        account=cfg.get("account", ""),
        fallback_models=cfg.get("model_fallbacks", []),
    )


class UnattendedTerminalUI(TerminalUI):
    """M365_CLI_UNATTENDED=1 (job runner): confirmations are decided by the runner's guard, nobody is asked."""

    def __init__(self, workspace, **kw):
        super().__init__(**kw)
        self.workspace = workspace          # a folder, or a function giving the current one (/cd)

    def confirm(self, kind, title, detail):
        from . import runner
        self.clear_status()
        root = self.workspace() if callable(self.workspace) else self.workspace
        ok, why = runner.unattended_decision(kind, Path(root), detail)
        print(c(f"{'✓' if ok else '✗'} {title}: {(detail.splitlines() or [''])[0][:200]}", "2" if ok else "31"),
              file=self.out)
        if not ok:
            log.get("tool").warning(f"chế độ tự động từ chối ({kind}): {why}")
            print(c(why, "31"), file=self.out)
        return ok, why


def make_ui(model_name, auto_yes: bool, unattended: bool, workspace):
    if unattended:
        return UnattendedTerminalUI(workspace, model_name=model_name, auto_yes=auto_yes)
    return TerminalUI(model_name=model_name, auto_yes=auto_yes)


def format_collections(cols) -> str:
    if not cols:
        return "Chưa có tài liệu nào. Dùng /docs add <thư mục> hoặc --docs <thư mục>."
    rows = ["  #  tên                          file   chunk   bỏ qua   thời gian"]
    for i, s in enumerate(cols):
        rows.append(f"{i:>3}  {s.name[:28]:<28} {s.files:>5} {s.chunks:>7} {len(s.skipped):>8}   {s.secs:>6.1f}s")
    return "\n".join(rows)


def attach_docs(agent, root: str) -> bool:
    """Index a document folder and attach it; prints progress and stats. Returns success."""
    last = [0.0]

    def progress(done, total, name):
        if time.time() - last[0] > 0.3 or done == total:
            last[0] = time.time()
            print(c(f"\r  đang lập chỉ mục {done}/{total} {name[:40]}".ljust(78), "2"), end="", flush=True)

    try:
        print(c(f"Đang lập chỉ mục tài liệu: {root}", "2"))
        st = agent.attach_docs(root, cache_dir=str(paths.user_dir() / ".m365-cli-cache"), progress=progress)
    except (DocError, OSError) as ex:
        print(c("\n" + log.error_line("agent", f"Lỗi tài liệu: {ex}", ex), "31"))
        return False
    print(f"\r{' ' * 78}\r" + f"Đã đính kèm '{st.name}': {st.files} file, {st.chunks} chunk, "
          f"{len(st.skipped)} file bỏ qua, {st.secs:.1f}s")
    for s in st.skipped[:5]:
        print(c(f"  bỏ qua: {s}", "2"))
    return True


def format_stats(stats) -> str:
    if not stats:
        return "Chưa có yêu cầu nào."
    rows = ["  #  tổng    Copilot  công cụ  lượt  lỗi định dạng  yêu cầu"]
    for i, s in enumerate(stats, 1):
        req = s.request.replace("\n", " ")[:40]
        rows.append(f"{i:>3}  {s.total_secs:5.1f}s  {s.copilot_secs:6.1f}s  {s.tool_secs:6.1f}s  "
                    f"{len(s.turns):>4}  {s.format_errors:>13}  {req}")
    turns = [t.copilot_secs for s in stats for t in s.turns]
    rows.append(f"Trung bình mỗi lượt Copilot: {sum(turns) / len(turns):.1f}s ({len(turns)} lượt)")
    return "\n".join(rows)


class BreakAsCtrlC:
    """Windows: while the program starts, Ctrl+Break (SIGBREAK, which otherwise ends the process on the spot) cancels
    like Ctrl+C. Does nothing elsewhere, or outside the main thread."""

    def __enter__(self):
        self.sig, self.old = getattr(signal, "SIGBREAK", None), None
        if self.sig is not None:
            try:
                self.old = signal.signal(self.sig, self._interrupt)
            except (ValueError, OSError):
                self.sig = None
        return self

    def __exit__(self, *exc):
        if self.sig is not None:
            try:
                signal.signal(self.sig, self.old if self.old is not None else signal.SIG_DFL)
            except (ValueError, OSError, TypeError):
                pass
        return False

    @staticmethod
    def _interrupt(signum, frame):
        raise KeyboardInterrupt


class ResumeRefused(Exception):
    """The session asked for with --resume is open in another window, and is not taken over (message inside)."""


def user_dir_problem(folder: Path) -> str:
    """Why `folder` cannot be the project: it is the user dir of m365-cli or lies inside it ("" when it can)."""
    if not paths.inside_user_dir(folder):
        return ""
    return (f"Không làm việc trong thư mục người dùng của m365-cli ({paths.user_dir()}): đó là nơi tool giữ cấu hình, "
            f"hồ sơ Edge và kho dự án; {folder} không phải một dự án.")


def backend_profile(cfg: dict, root: Path) -> Path:
    """The Edge profile the backend will open for this folder: the project store's config.json may name another one.
    Read only: nothing is written before the instance lock is held."""
    store = SessionStore(paths.project_store(root), root)
    return paths.profile_dir(merge_project_config(cfg, store.load_project_config(), root))


def take_profile(profile: Path, cwd):
    """Hold the Edge profile for this process: (the InstanceLock, or None when its file cannot be made — then a
    warning and no check), else (None, holder) when another m365-cli has it."""
    try:
        lock = paths.InstanceLock(profile)
        holder = lock.acquire(cwd=cwd)
    except OSError as ex:
        log.get("session").warning(f"không tạo được file khóa {profile}.m365.lock: {ex}")
        print(c(f"Cảnh báo: không tạo được file khóa {profile}.m365.lock ({ex}); không kiểm tra được m365-cli khác có "
                "đang dùng cùng Edge profile hay không.", "33"))
        return None, None
    if holder is not None:
        log.get("session").warning(f"từ chối: Edge profile {profile} đang được m365-cli khác dùng "
                                   f"(pid {holder.get('pid')}, thư mục {holder.get('cwd')}, từ {holder.get('since')})")
        return None, holder
    log.get("session").info(f"giữ Edge profile {profile}")
    return lock, None


class StopOnCtrlC:
    """While Copilot is busy, Ctrl+C asks the backend to stop (a 2nd Ctrl+C within 2s aborts)."""

    def __init__(self, backend):
        self.backend = backend
        self.busy = False
        self.last = 0.0
        signal.signal(signal.SIGINT, self._handler)

    def _handler(self, signum, frame):
        now = time.time()
        if not self.busy or now - self.last < 2:
            raise KeyboardInterrupt
        self.last = now
        self.backend.stop()


def merge_project_config(cfg: dict, project: dict, root: Path) -> dict:
    """The project store's config.json over the shared config. docs and read_roots are added to (relative paths
    are relative to the project folder); every other key is replaced."""
    out = dict(cfg)
    for key, value in project.items():
        if key in ("docs", "read_roots") and isinstance(value, list):
            mine = [str(v) if Path(str(v)).is_absolute() else str(root / str(v)) for v in value]
            out[key] = list(dict.fromkeys(list(cfg.get(key) or []) + mine))
        else:
            out[key] = value
    return out


def pick_workspace(args) -> str:
    """The folder to work in. Started by a double-click on the .exe the current folder is the install folder:
    ask which project to open."""
    cwd = Path(args.cwd).resolve()
    app = paths.app_dir().resolve()
    if cwd == app and (app / "m365-cli.exe").exists():
        try:
            answer = read_input("Thư mục dự án (Enter = thư mục hiện tại): ").strip().strip('"')
        except EOFError:
            answer = ""
        if answer:
            p = Path(answer).expanduser()
            p = p if p.is_absolute() else cwd / p
            if p.is_dir():
                return str(p.resolve())
            print(c(f"Không có thư mục '{answer}'; dùng thư mục hiện tại.", "33"))
    return str(cwd)


def transcript_summary(info: SessionInfo) -> str:
    """Summary built from transcript.md: the last exchanges (oldest first), RESUME_CHARS characters of each."""
    try:
        text = (info.dir / "transcript.md").read_text(encoding="utf-8")
    except OSError:
        return ""
    blocks = [b for b in re.split(r"^## Bạn \([^)]*\)\n", text, flags=re.M) if b.strip()]
    lines = []
    for b in blocks[-RESUME_EXCHANGES:]:
        user, _, rest = b.partition("\n## Copilot")
        answer = rest.partition(")\n")[2] if rest else ""
        line = " ".join((user.strip() + " → " + answer.strip()).split())
        lines.append("- " + line[:RESUME_CHARS])
    return TRANSCRIPT_HEAD + "\n" + "\n".join(lines) if lines else ""


def broken_message(info: SessionInfo) -> str:
    return (f"Phiên {info.id} bị hỏng: không đọc được {info.dir / 'session.json'} ({info.title}). Sửa hoặc xóa "
            "thư mục phiên đó, hoặc mở phiên mới (--new).")


def session_line(n: int, info: SessionInfo, current: bool) -> str:
    title = info.title or "(chưa có yêu cầu)"
    return (f"{'*' if current else ' '}{n:>2}  {info.id:<18} {STATUS_VI.get(info.status, info.status):<8} "
            f"{info.requests:>7}  {info.updated[:16]:<16}  {title[:50]}")


class SessionRepl:
    """One interactive session at a time in the current folder; keeps all its state in the per-user store (~/.m365/projects/<key>), never in the folder."""

    def __init__(self, args, cfg: dict, root: str):
        self.args, self.base_cfg, self.cfg = args, cfg, cfg
        self.root = root
        self.start_dir = Path.cwd().resolve()        # unattended: /cd never leaves this folder
        self.store = self.info = self.agent = self.ws = None
        self.backend = self.ui = self.guard = None
        self.running = False                         # past the start: the prompt (or -p request) has its turn
        self.last_ctrl_c = 0.0
        self.seen_handoff = ""
        self.skills = SkillLibrary([])
        from . import runner
        self.env, _dirs, self.found = runner.tool_env()
        self.env_facts_for = runner.env_facts_for

    # ------------------------------------------------------------ project / agent
    def open_project(self, root: str) -> list:
        """Create/open the store of a folder; returns the ids of sessions that were left active (crashed)."""
        root_path = Path(root).resolve()
        self.store = SessionStore(paths.project_store(root_path), root_path)
        self.store.ensure()
        if (root_path / "copilot_memory").is_dir():
            print(c("Thư mục dự án có copilot_memory/ của bản cũ: m365-cli không còn dùng, không đọc và không xóa nó; "
                    f"dữ liệu phiên nằm ở {self.store.memory_dir}.", "33"))
        crashed = self.store.mark_crashed_sessions()
        self.store.read_memory(1)          # a MEMORY.md in an odd encoding is noticed (and said) now
        self.show_store_messages()
        self.cfg = merge_project_config(self.base_cfg, self.store.load_project_config(), root_path)
        if self.store.config_warning:
            log.get("store").warning(self.store.config_warning)
            print(c(self.store.config_warning, "33"))
        self.ws = Workspace(str(root_path), shell=self.args.shell or self.cfg.get("shell", "auto"),
                            max_output=self.cfg.get("max_tool_output_chars", 12000),
                            read_roots=self.cfg.get("read_roots") or [], env=self.env,   # same env the facts describe
                            store=self.store.memory_dir)
        return crashed

    def make_agent(self) -> Agent:
        self.skills = SkillLibrary(default_dirs(self.store.memory_dir / "skills"))
        return Agent(self.backend, self.ws, self.ui, max_steps=self.cfg.get("max_steps", 25),
                     env_facts=self.env_facts_for(self.ws, self.env, self.found),
                     on_turn=self.on_turn, memory_text=lambda: self.store.read_memory(10 ** 9),   # the agent sizes it
                     remember_fn=lambda text: self.store.remember(text), skills=self.skills,
                     tasks=TaskList(self.store.memory_dir / "tasks.json"), **agent_options(self.cfg))

    def attach_project_docs(self, extra=()) -> None:
        for d in list(self.cfg.get("docs") or []) + list(extra):
            attach_docs(self.agent, d)

    # ------------------------------------------------------------ session bookkeeping
    def on_turn(self, sent: str, reply: str, secs: float) -> None:
        self.store.append_turn(self.info, sent, reply, secs)
        self.info.turns += 1
        self.info.copilot_secs += secs
        self.store.touch(self.info)

    def show_store_messages(self) -> None:
        """What the store has to say, each once: a MEMORY.md that was not UTF-8, files set aside, a store that
        could not be written or was deleted while running."""
        for text in [self.store.take_memory_warning()] + self.store.take_notices() + [self.store.store_warning()]:
            if text:
                print(c("Cảnh báo: " + text, "33"))

    def sync_info(self) -> None:
        self.info.chat_url = self.backend.chat_url
        self.info.model = self.backend.current_model or self.info.model
        self.store.touch(self.info)

    def live_elsewhere(self, info: SessionInfo) -> bool:
        return owned_elsewhere(info)

    def may_take_over(self, info: SessionInfo) -> bool:
        """The session looks open in another window (its process still runs): continue it here anyway?
        Default No; under M365_CLI_UNATTENDED=1 nobody can answer, so never."""
        if unattended():
            return False
        yes = ask_yes(f"Phiên này có vẻ đang mở ở cửa sổ khác (pid {info.pid}). Vẫn tiếp tục? (c/K) ")
        log.get("session").info(f"tiếp quản phiên {info.id} đang mở ở pid {info.pid}: {'có' if yes else 'không'}")
        return yes

    def start_new_session(self) -> None:
        self.info = self.store.new_session()
        claim(self.info)
        self.info.model = self.backend.current_model or ""
        self.store.save(self.info)
        log.set_session(self.info.id)
        log.get("session").info(f"phiên mới {self.info.id} trong kho {self.store.memory_dir}")
        self.seen_handoff = self.agent.handoff
        self.agent.earlier = ""

    def handoff_for(self, info: SessionInfo) -> str:
        try:
            text = (info.dir / "handoff.md").read_text(encoding="utf-8").strip()
        except OSError:
            text = ""
        return text or transcript_summary(info)

    def resume(self, info: SessionInfo) -> None:
        """Make `info` the open session (the one open until now is closed first): reopen its Copilot chat, else a
        new chat that starts with the handoff. The claim comes first, checked under the session's lock: when another
        window claimed the session after the caller looked at it, SessionBusy (StoreBusy: its lock stayed busy) and
        nothing has changed. Only the owner recorded in `info` may be displaced: the caller checked it is gone, or
        the user agreed to take the session over."""
        self.store.claim(info, take_over=True)
        if self.info is not None:
            self.close_session()
        self.info = info
        reopened = False
        if info.chat_url:
            try:
                reopened = bool(self.backend.open_chat(info.chat_url))
            except BackendError:
                reopened = False
        self.agent.stats = []
        self.agent.earlier = self.handoff_for(info)      # what came before this run (exit and automatic handoffs)
        log.set_session(info.id)
        log.get("session").info(f"tiếp tục phiên {info.id}: " + ("mở lại chat cũ" if reopened else
                                f"chat mới, tin đầu mang bản tóm tắt {len(self.agent.earlier)} ký tự"))
        if reopened:
            self.agent.resume_chat()       # Copilot has the context; the handoff is not sent again
            self.ui.status("Đã mở lại cuộc chat Copilot của phiên này; ngữ cảnh còn nguyên.")
        else:
            self.agent.new_chat()
            if self.agent.earlier:
                self.agent.handoff = Agent._clean_summary(HANDOFF_HEADER + "\n"
                                                          + strip_handoff_header(self.agent.earlier))
            self.ui.status("Không mở lại được cuộc chat cũ: mở chat mới, tin đầu mang theo bản tóm tắt phiên trước.")
        self.seen_handoff = self.agent.handoff
        self.sync_info()

    def exit_handoff(self) -> str:
        """This run's work first, then what came before it (agent.earlier: the handoff the session came in with, or
        the summary Copilot wrote since); the cap drops the oldest runs first."""
        parts = []
        if self.agent.stats:
            parts.append(self.agent._fallback_summary(asked=False))     # Copilot is not asked on exit
        if self.agent.earlier:
            parts.append((EARLIER_HEAD + "\n" if parts else "") + strip_handoff_header(self.agent.earlier))
        return Agent._clean_summary("\n\n".join(parts)) if parts else ""

    def close_session(self) -> None:
        """Handoff (no Copilot call) and status closed."""
        text = self.exit_handoff()
        if text:
            self.store.write_handoff(self.info, text)
        self.info.status, self.info.pid, self.info.pid_start = CLOSED, 0, 0
        log.get("session").info(f"đóng phiên {self.info.id}: {self.info.requests} yêu cầu, bàn giao {len(text)} ký tự")
        self.sync_info()
        self.show_store_messages()

    def abandon(self) -> None:
        """Ctrl+C before the first prompt (or while closing): no session this run opened may stay active. It is
        closed as it is (no handoff, nothing asked of the backend): the open one, and any other this process holds
        (claimed a moment before the Ctrl+C came)."""
        if self.store is None:
            return
        mine = [self.info] if self.info is not None else []
        mine += [i for i in self.store.list_sessions(10 ** 9)
                 if i.status == ACTIVE and i.pid == os.getpid() and all(i.id != m.id for m in mine)]
        log.get("session").info("hủy khi đang khởi động (Ctrl+C): đóng các phiên lần chạy này đã mở")
        for info in mine:
            if info.status == ACTIVE and info.pid in (0, os.getpid()):
                info.status, info.pid, info.pid_start = CLOSED, 0, 0
                self.store.save(info)

    # ------------------------------------------------------------ running requests
    def run(self, text: str, wrap=None) -> bool:
        """`wrap` (optional) turns the @-expanded text into the message actually sent (skill invocation).
        True when Copilot finished the request (no error, not interrupted, not stopped at max_steps)."""
        self.guard.busy = True
        try:
            asked, warnings = expand_mentions(text if wrap is None else wrap[0], self.ws)
            for w in warnings:
                self.ui.status("Không đính kèm được " + w)
            if wrap is not None:
                asked = wrap[1](asked)
            answer = self.agent.ask(asked, recap=text)
            self.ui.clear_status()
            print("\n" + answer)
            s = self.agent.stats[-1]
            print(c(f"\n({s.total_secs:.1f}s · {len(s.turns)} lượt Copilot)", "2"))
            self.log_exchange(text, answer, s)
            return s.finished
        except KeyboardInterrupt:
            self.ui.clear_status()
            log.get("agent").info("yêu cầu bị dừng (Ctrl+C)")
            print(c("\n(Đã dừng. Copilot có thể còn dở dang — gõ tiếp để nói nó làm gì.)", "33"))
            return False
        except BackendError as ex:
            self.ui.clear_status()
            print(c(log.error_line("backend", f"Lỗi Copilot: {ex}", ex), "31"))
            return False
        except Exception as ex:         # noqa: BLE001 - a bug: this request ends, the session goes on (log has it)
            self.ui.clear_status()
            print(c(log.unexpected(ex), "31"))
            return False
        finally:
            self.guard.busy = False
            self.show_store_messages()

    def log_exchange(self, text: str, answer: str, stat) -> None:
        info = self.info
        self.store.append_exchange(info, text, answer, len(stat.turns), stat.total_secs, stat.tool_names)
        info.requests += 1
        if not info.title:
            info.title = " ".join(text.split())[:60]
        if self.agent.handoff != self.seen_handoff:      # the chat was compacted on the way (long chat, model switch)
            self.seen_handoff = self.agent.handoff
            self.store.write_handoff(info, self.agent.handoff)
        self.sync_info()

    # ------------------------------------------------------------ banner
    def banner(self, previous) -> None:
        memory_lines = len(self.store.read_memory(10 ** 9).splitlines())
        print(c(f"Skill: {len(self.skills)} · Bộ nhớ dự án: {memory_lines} dòng · model: {self.backend.current_model or 'mặc định'}", "2"))
        if previous is not None:
            print(c(f"Phiên gần nhất: {previous.title or '(chưa có yêu cầu)'} · {previous.updated[:16]} · "
                    f"{STATUS_VI.get(previous.status, previous.status)} — gõ /resume để tiếp tục.", "2"))

    # ------------------------------------------------------------ slash commands
    def cmd_skills(self) -> None:
        skills = self.skills.skills()
        if not skills:
            print("Chưa có skill nào (đặt trong m365:skills/<tên>/SKILL.md của dự án, hoặc ~/.m365/skills/<tên>/SKILL.md cho mọi dự án).")
        for s in skills:
            print(f"  {s.name:<28} {s.source:<8} {' '.join(s.description.split())[:100]}")
        for e in self.skills.errors:
            print(c("Bỏ qua skill lỗi: " + e, "33"))

    def cmd_tasks(self) -> None:
        tl = self.agent.tasks
        try:
            text = tl.render()
            warn = tl.take_warning()
        except paths.StoreBusy as ex:
            print(c(str(ex), "33"))
            return
        if warn:
            print(c(warn, "33"))
        print(text)

    def cmd_plan(self) -> None:
        plans = self.store.memory_dir / "plans"
        try:
            files = [p for p in plans.iterdir() if p.is_file()]
            newest = max(files, key=lambda p: p.stat().st_mtime)
            lines = newest.read_text(encoding="utf-8", errors="replace").splitlines()
        except (OSError, ValueError):
            print("Hiện chưa có plan nào (Copilot lưu plan trong m365:plans/).")
            return
        print(c(f"Plan: {newest.name}", "1"))
        print("\n".join(lines[:40]))
        if len(lines) > 40:
            print(c(f"… (+{len(lines) - 40} dòng nữa trong {newest})", "2"))

    def cmd_skill(self, skill, args: str, text: str) -> None:
        """/<skill> [yêu cầu]: the request plus the skill body (first SKILL_BODY_CHARS; the rest via the skill tool)."""
        try:
            body = self.skills.read(skill.name, max_chars=SKILL_BODY_CHARS)
        except (ValueError, OSError) as ex:
            print(c(log.error_line("tool", f"Không đọc được skill {skill.name}: {ex}", ex), "31"))
            return
        self.run(text, (args, lambda asked: f"Dùng skill {skill.name} cho yêu cầu sau:\n{asked}\n\n"
                                            f"--- SKILL {skill.name} ---\n{body}"))

    def cmd_sessions(self) -> list:
        infos = self.store.list_sessions(10, include_broken=True)
        if not infos:
            print("Chưa có phiên nào.")
            return infos
        print("   #  id                 trạng thái  yêu cầu  cập nhật          tiêu đề")
        for n, i in enumerate(infos, 1):
            print(session_line(n, i, i.id == self.info.id))
        return infos

    def cmd_resume(self, arg: str) -> None:
        infos = self.store.list_sessions(10, include_broken=True)
        arg = arg.strip()
        if not arg:
            if not [i for i in infos if i.id != self.info.id]:       # nothing to choose: never ask (and swallow a line)
                print(f"Chưa có phiên nào khác để tiếp tục (đang ở phiên {self.info.id}).")
                return
            infos = self.cmd_sessions()
            if not infos:
                return
            try:
                arg = read_input("Chọn số hoặc id (Enter = hủy): ").strip()
            except EOFError:
                arg = ""
            if not arg:
                return
        target = None
        if arg.isdigit() and 1 <= int(arg) <= len(infos):
            target = infos[int(arg) - 1]
        else:
            try:
                target = self.store.load(arg)
            except (OSError, ValueError, TypeError, AttributeError):
                target = next((i for i in self.store.list_sessions(10 ** 9, include_broken=True)
                               if i.id == arg and i.status == BROKEN), None)
        if target is not None and target.status == BROKEN:
            print(c(broken_message(target), "33"))
        elif target is None:
            print(c(f"Không tìm thấy phiên '{arg}'. Gõ /sessions để xem danh sách.", "33"))
        elif target.id == self.info.id:
            print("Đang ở đúng phiên này rồi.")
        elif self.live_elsewhere(target) and not self.may_take_over(target):
            print(c(f"Phiên {target.id} đang mở ở một cửa sổ m365-cli khác (pid {target.pid}); "
                    "đóng cửa sổ đó trước rồi hãy tiếp tục.", "33"))
        else:
            try:
                self.resume(target)
            except (SessionBusy, paths.StoreBusy) as ex:
                print(c(f"{ex} Vẫn ở phiên hiện tại ({self.info.id}).", "33"))
                return
            except BackendError as ex:
                print(c(log.error_line("backend", f"Lỗi: {ex}", ex), "31"))
                return
            print(f"Đã tiếp tục phiên {target.id}: {target.title or '(chưa có yêu cầu)'}")

    def cmd_cd(self, arg: str) -> None:
        arg = arg.strip().strip('"')
        if not arg:
            print(c("Cú pháp: /cd <thư mục>", "33"))
            return
        target = Path(arg).expanduser()
        target = target if target.is_absolute() else self.ws.root / target
        if unattended() and not within(target.resolve(), self.start_dir):
            print(c(f"Chế độ tự động (M365_CLI_UNATTENDED=1): /cd chỉ được vào thư mục bên trong {self.start_dir}; "
                    f"bỏ qua '{arg}'.", "33"))
            return
        if target.exists() and not target.is_dir():
            print(c(f"'{arg}' là một file, không phải thư mục; vẫn ở {self.ws.root}.", "33"))
            return
        if not target.is_dir():
            print(c(f"Không có thư mục '{arg}'.", "33"))
            return
        problem = user_dir_problem(target)
        if problem:
            print(c(f"{problem} Vẫn ở {self.ws.root}.", "33"))
            return
        self.close_session()
        log.get("session").info(f"/cd: chuyển sang {target}")
        self.open_project(str(target))
        self.agent = self.make_agent()
        print(c(f"Chuyển sang {self.ws.root} · shell {self.ws.shell}", "1;35"))
        self.attach_project_docs()
        try:
            self.agent.new_chat()
        except BackendError as ex:
            print(c(log.error_line("backend", f"Lỗi: {ex}", ex), "31"))
        previous = next(iter(self.store.list_sessions(1)), None)
        self.start_new_session()
        self.banner(previous)

    def cmd_memory(self, cmd: str, arg: str) -> None:
        arg = arg.strip()
        if cmd == "/memory":
            print(self.store.read_memory(10 ** 9) or "(MEMORY.md đang trống)")
        elif cmd == "/remember":
            try:
                line = self.store.remember(arg, raise_errors=False)
                print("Đã nhớ: " + line if line else c("Chưa ghi được vào MEMORY.md.", "33"))
                self.show_store_messages()
            except ValueError:
                print(c("Cú pháp: /remember <nội dung>", "33"))
            except paths.StoreBusy as ex:
                print(c(f"{ex} Chưa ghi gì vào MEMORY.md.", "33"))
        elif not arg:
            print(c("Cú pháp: /forget <chuỗi có trong dòng cần xóa>", "33"))
        else:
            self.cmd_forget(arg)

    def cmd_forget(self, arg: str) -> None:
        """Remove the MEMORY.md lines containing arg (MEMORY.md.bak keeps the old file). More than FORGET_ASK_OVER
        lines: show them and ask first; under M365_CLI_UNATTENDED=1 nobody can answer, so refuse."""
        matches = self.store.memory_matches(arg)
        if not matches:
            print(f"Không có dòng nào chứa '{arg}'.")
            return
        if len(matches) > FORGET_ASK_OVER:
            if unattended():
                print(c(f"/forget '{arg}' khớp {len(matches)} dòng (hơn {FORGET_ASK_OVER}): chế độ tự động không xóa; "
                        "hãy dùng chuỗi cụ thể hơn.", "33"))
                return
            for line in matches[:10]:
                print("  " + line)
            if len(matches) > 10:
                print(c(f"  … và {len(matches) - 10} dòng nữa", "2"))
            if not ask_yes(f"Xóa {len(matches)} dòng này khỏi MEMORY.md? (c/K) "):
                print("Đã hủy, không xóa dòng nào.")
                return
        try:
            n = self.store.forget(arg, expected=matches)      # only the lines the user saw
        except paths.StoreBusy as ex:
            print(c(f"{ex} Chưa xóa dòng nào.", "33"))
            return
        except MemoryChanged as ex:
            print(c(f"{ex} Chưa xóa dòng nào; gõ lại /forget để xem các dòng hiện có.", "33"))
            return
        except OSError as ex:
            print(c(log.error_line("store", f"Không xóa được ({ex}). MEMORY.md không bị đổi.", ex), "31"))
            return
        print(f"Đã xóa {n} dòng chứa '{arg}'. Bản cũ lưu ở {self.store.last_backup or self.store.memory_dir / 'MEMORY.md.bak'}.")
        self.show_store_messages()

    def cmd_compact(self) -> None:
        if not self.agent.started:
            print(c("Chưa có gì để tóm tắt (chat còn trống).", "33"))
            return
        try:
            self.ui.status("Đang nhờ Copilot tóm tắt…")
            summary = self.agent.compact()
            self.ui.clear_status()
            print(f"Đã chuyển sang chat mới. Bản tóm tắt ({len(summary)} ký tự):\n{summary}")
            log.get("session").info(f"/compact: bản tóm tắt {len(summary)} ký tự, chat mới")
            self.seen_handoff = self.agent.handoff
            self.store.write_handoff(self.info, summary)
            self.sync_info()
        except BackendError as ex:
            self.ui.clear_status()
            print(c(log.error_line("backend", f"Lỗi Copilot: {ex}", ex), "31"))

    def handle(self, text: str) -> bool:
        """One line of input. Returns False to leave the session."""
        cmd, _, arg = text.partition(" ")
        if cmd in ("/exit", "/quit"):
            return False
        elif cmd == "/help":
            print(HELP)
        elif cmd == "/new":
            self.agent.new_chat()
            self.seen_handoff = ""
            self.sync_info()
            self.ui.status(f"Đã mở cuộc chat mới · model: {self.backend.current_model or 'mặc định'}")
        elif cmd == "/compact":
            self.cmd_compact()
        elif cmd == "/model":
            if not arg.strip():
                print(f"Model hiện tại: {self.backend.current_model or 'mặc định'}")
            else:
                try:
                    print(f"Đã chọn: {self.backend.set_model(arg.strip())}")
                except BackendError as ex:
                    print(c(log.error_line("backend", f"Lỗi: {ex}", ex), "31"))
        elif cmd == "/docs":
            sub, _, rest = arg.strip().partition(" ")
            if not sub:
                print(format_collections(self.agent.docs.collections))
            elif sub == "add" and rest.strip():
                attach_docs(self.agent, rest.strip().strip('"'))
            else:
                print(c("Cú pháp: /docs  hoặc  /docs add <thư mục>", "33"))
        elif cmd == "/undo":
            print(self.agent.undo())
        elif cmd == "/stats":
            print(format_stats(self.agent.stats))
        elif cmd == "/yes":
            self.ui.always = {"edit": True, "command": True}
            print(c("Đã bật tự đồng ý cho phiên này.", "33"))
        elif cmd == "/sessions":
            self.cmd_sessions()
        elif cmd == "/resume":
            self.cmd_resume(arg)
        elif cmd == "/cd":
            self.cmd_cd(arg)
        elif cmd in ("/remember", "/memory", "/forget"):
            self.cmd_memory(cmd, arg)
        elif cmd == "/skills":
            self.cmd_skills()
        elif cmd == "/tasks":
            self.cmd_tasks()
        elif cmd == "/plan":
            self.cmd_plan()
        elif cmd == "/bug":
            print(bugreport.repl_command(arg, paths.user_dir(), self.store.memory_dir, self.cfg, self.info.id))
        elif cmd == "/project":
            print(f"Dự án: {self.ws.root}\nKho dự án: {self.store.memory_dir}")
        elif cmd.startswith("/") and self.skills.get(cmd[1:]) is not None:
            self.cmd_skill(self.skills.get(cmd[1:]), arg.strip(), text)
        elif cmd.startswith("/"):
            print(c(f"Không có lệnh {cmd}. Gõ /help.", "33"))
        else:
            self.run(text)
        return True

    # ------------------------------------------------------------ start / loop
    def choose_start(self, crashed: list):
        """Session to continue at start (--resume, or the one that crashed), or None for a new session.
        Raises ValueError (Vietnamese message) when --resume names a session that cannot be continued."""
        infos = self.store.list_sessions(10 ** 9)
        if self.args.resume:
            if self.args.resume != "last":
                broken = next((i for i in self.store.list_sessions(10 ** 9, include_broken=True)
                               if i.id == self.args.resume and i.status == BROKEN), None)
                if broken is not None:
                    raise ValueError(broken_message(broken))
            if not infos:
                print(c("Chưa có phiên nào để tiếp tục; mở phiên mới.", "33"))
                return None
            if self.args.resume == "last":
                target = infos[0]
            else:
                target = next((i for i in infos if i.id == self.args.resume), None)
                if target is None:
                    raise ValueError(f"Không có phiên '{self.args.resume}' (gõ /sessions trong chương trình để xem).")
            if self.live_elsewhere(target) and not self.may_take_over(target):
                raise ValueError(f"Phiên {target.id} đang mở ở cửa sổ khác (pid {target.pid}).")
            return target
        if self.args.new or self.args.prompt:
            return None
        left = next((i for i in infos if i.id in crashed), None)
        if left is None:
            return None
        if unattended():     # nobody can answer: never swallow an input
            print(c(f"Phiên trước \"{left.title or '(chưa có yêu cầu)'}\" chưa kết thúc bình thường; mở phiên mới "
                    "(dùng --resume để tiếp tục phiên đó).", "33"))
            return None
        try:
            ans = read_input(f"Phiên trước \"{left.title or '(chưa có yêu cầu)'}\" chưa kết thúc bình thường. "
                             "Tiếp tục phiên đó? [Y/n] ").strip().lower()
        except EOFError:
            ans = "n"
        no = ans in ("n", "no", "k", "không")
        log.get("session").info(f"phiên bị ngắt {left.id}: hỏi tiếp tục → {'không' if no else 'có'}")
        return None if no else left

    def run_loop(self) -> None:
        print(c("Gõ /help để xem lệnh.", "2"))
        while True:
            try:
                text = read_input(c("\n› ", "1;32")).strip()
            except EOFError:
                break
            except KeyboardInterrupt:
                now = time.time()
                if now - self.last_ctrl_c < 2:
                    break
                self.last_ctrl_c = now
                print(c("\n(Nhấn Ctrl+C lần nữa trong 2 giây để thoát, hoặc gõ /exit.)", "33"))
                continue
            try:
                if text and not self.handle(text):
                    break
            except Exception as ex:     # noqa: BLE001 - a bug in one command: the session goes on (log has it)
                print(c(log.unexpected(ex), "31"))

    def resume_at_start(self, info: SessionInfo) -> bool:
        """Continue `info` now that the browser is open; False: open a new session instead. Another window may have
        claimed it since choose_start looked (a lost race): the same rule as that check. A session asked for with
        --resume is taken over only with the user's yes, never under M365_CLI_UNATTENDED=1 (ResumeRefused: the
        start ends with exit 1, nothing made); a crashed session that was only offered is left to that window."""
        for attempt in (1, 2):
            try:
                self.resume(info)
                return True
            except (SessionBusy, paths.StoreBusy) as ex:
                if not self.args.resume:
                    print(c(f"{ex} Mở phiên mới.", "33"))
                    return False
                if attempt == 2 or isinstance(ex, paths.StoreBusy):
                    raise ResumeRefused(str(ex))
                try:
                    now = self.store.load(info.id)
                except (OSError, ValueError, TypeError):
                    raise ResumeRefused(str(ex))
                if self.live_elsewhere(now) and not self.may_take_over(now):
                    raise ResumeRefused(f"Phiên {now.id} đang mở ở cửa sổ khác (pid {now.pid}).")
                info = now
        return False

    def start_up(self):
        """Everything before the first prompt: the project, the backend, the session. None when ready, else the exit
        code. Ctrl+C here raises KeyboardInterrupt (run_session ends the start cleanly)."""
        crashed = self.open_project(self.root)
        backend = self.backend = make_backend(self.cfg, self.args)      # after the project config: it may set the model
        self.ui = make_ui(lambda: backend.current_model, self.args.yes, unattended(), lambda: self.ws.root)
        try:
            resume_info = self.choose_start(crashed)
        except ValueError as ex:
            log.get("session").warning(f"từ chối: {ex}")
            print(c(str(ex), "31"))
            return 1
        self.agent = self.make_agent()
        print(c("m365-cli", "1;35"), c(f"· {self.ws.root} · shell {self.ws.shell}", "2"))
        self.attach_project_docs(self.args.docs)
        previous = None if resume_info else next(iter(self.store.list_sessions(1)), None)
        t = time.time()
        try:
            self.ui.status("Đang mở Copilot…")
            backend.start()
            if resume_info is not None and not self.resume_at_start(resume_info):
                resume_info = None
            if resume_info is None:
                self.agent.new_chat()
                self.start_new_session()
        except BackendError as ex:
            print(c(log.error_line("backend", f"Lỗi: {ex}", ex), "31"))
            return 1
        except ResumeRefused as ex:       # the session asked for is open in another window (see resume_at_start)
            log.get("session").warning(f"từ chối: {ex}")
            print(c(str(ex), "31"))
            return 1
        self.ui.status(f"Sẵn sàng sau {time.time() - t:.1f}s · model: {backend.current_model or 'mặc định'}")
        if getattr(backend, "model_warning", None):
            log.get("backend").warning(f"model: {backend.model_warning}")
            print(c(f"Cảnh báo: {backend.model_warning}.", "33"))
        self.banner(previous)
        return None

    def start(self) -> int:
        with BreakAsCtrlC():
            rc = self.start_up()
        if rc is not None:
            return rc
        self.running = True
        self.guard = StopOnCtrlC(self.backend)
        ok = True
        try:
            if self.args.prompt:
                ok = self.run(self.args.prompt)
            else:
                self.run_loop()
        except KeyboardInterrupt:
            print()
            ok = not self.args.prompt
        self.close_session()
        return 0 if ok else 1          # -p: scripts see a failed or unfinished request


def list_projects_command() -> int:
    """`m365-cli projects`: the projects that have a store under the user dir."""
    rows = SessionStore.list_projects(paths.user_dir())
    if not rows:
        print("Chưa có dự án nào (chạy m365-cli trong một thư mục dự án để tạo kho).")
        return 0
    print(f"{'Lần dùng cuối':<19} {'Số phiên':>8}  {'Khóa':<52} Đường dẫn")
    for r in rows:
        print(f"{r['last_used'][:16]:<19} {r['sessions']:>8}  {r['key']:<52} {r['path'] or '(không rõ)'}")
    return 0


def run_session(args, cfg: dict) -> int:
    """The default command: an interactive (or -p one-shot) session in a folder with its store in ~/.m365/projects/.
    The Edge profile is held (paths.InstanceLock) before the project store is opened and until the end: another
    m365-cli on it means a refusal (exit 2) with nothing written. Ctrl+C before the first prompt: one line, no
    session left active, the profile let go, exit 130."""
    repl = lock = None
    try:
        root = pick_workspace(args)
        if Path(root) != Path(args.cwd).resolve():
            log.get("session").info(f"thư mục dự án đã chọn: {root}")
        if not Path(root).is_dir():
            tail = ": đó là một file, không phải thư mục" if Path(root).exists() else ""
            log.get("session").warning(f"từ chối: không có thư mục dự án {root}{tail}")
            print(c(f"Không có thư mục dự án '{args.cwd}'{tail}.", "31"))
            return 1
        problem = user_dir_problem(Path(root))
        if problem:
            log.get("session").warning(f"từ chối: {problem}")
            print(c(f"{problem} Hãy chạy m365-cli trong thư mục dự án của bạn (hoặc dùng -C <thư mục dự án>).", "31"))
            return EXIT_REFUSED
        start = Path.cwd().resolve()
        if unattended() and not within(Path(root).resolve(), start):
            log.get("session").warning(f"từ chối: chế độ tự động không mở {root} (ngoài {start})")
            print(c(f"Chế độ tự động (M365_CLI_UNATTENDED=1) chỉ làm việc bên trong thư mục khởi động {start}; "
                    f"không mở '{root}' (-C {args.cwd}).", "31"))
            return 1
        lock, holder = take_profile(backend_profile(cfg, Path(root)), root)
        if holder is not None:
            print(c(paths.instance_busy_message(holder), "31"))
            return EXIT_REFUSED
        repl = SessionRepl(args, cfg, root)
        return repl.start()
    except KeyboardInterrupt:          # the prompt handles its own Ctrl+C; this one came while starting (or closing)
        if repl is None or not repl.running:
            print(c("\n" + START_CANCELLED, "33"))
        if repl is not None:
            repl.abandon()
        return EXIT_CANCELLED
    finally:
        if repl is not None and repl.backend is not None:
            close_backend(repl.backend)
        if lock is not None:
            lock.release()


def close_backend(backend) -> None:
    """Close the browser at the end; ending anyway: a browser that will not close is a log line, no traceback."""
    try:
        backend.close()
    except (Exception, KeyboardInterrupt) as ex:  # noqa: BLE001
        log.get("backend").warning(f"đóng trình duyệt lỗi: {type(ex).__name__}: {ex}",
                                   exc_info=(type(ex), ex, ex.__traceback__))


def build_parser(parser_class=argparse.ArgumentParser) -> argparse.ArgumentParser:
    """The command line of the chat/login/projects commands (also used by the job runner to check session args)."""
    ap = parser_class(prog="m365-cli", description=__doc__)
    ap.add_argument("command", nargs="?", default="chat", choices=["chat", "login", "eval", "projects", "bugreport"],
                    help="chat (mặc định), login (đăng nhập lần đầu), eval (chạy bộ đánh giá), "
                         "projects (liệt kê các dự án đã dùng) hoặc bugreport (gom log + thông tin máy vào file zip)")
    ap.add_argument("-C", "--workspace", "--cwd", dest="cwd", default=".",
                    help="thư mục dự án (repo). Mặc định: thư mục hiện tại")
    ap.add_argument("-p", "--prompt", help="chạy một yêu cầu rồi thoát")
    ap.add_argument("-m", "--model", help="model trên Copilot, vd 'Opus 5.5', 'Auto', 'GPT-6'")
    ap.add_argument("--resume", nargs="?", const="last", metavar="ID",
                    help="tiếp tục phiên gần nhất (hoặc phiên có id này)")
    ap.add_argument("--new", action="store_true", help="luôn mở phiên mới (không hỏi tiếp tục phiên bị ngắt)")
    ap.add_argument("--headless", dest="headless", action="store_true", default=None, help="ẩn trình duyệt")
    ap.add_argument("--show", dest="headless", action="store_false", help="hiện trình duyệt")
    ap.add_argument("--docs", action="append", default=[], metavar="THƯ_MỤC",
                    help="thư mục tài liệu để Copilot tra cứu (lặp lại được; thêm vào khóa docs trong config)")
    ap.add_argument("--yes", action="store_true", help="tự đồng ý mọi thay đổi (không khuyến khích)")
    ap.add_argument("--shell", help="powershell | cmd | bash")
    ap.add_argument("--chat", action="store_true", help="bugreport: kèm cả nội dung trò chuyện của phiên gần nhất")
    ap.add_argument("--out", metavar="FILE", help="bugreport: ghi file zip vào đây")
    ap.add_argument("--config", default=None, help="file cấu hình (mặc định: config.json cạnh chương trình, "
                                                   "nếu không thì trong thư mục người dùng)")
    return ap


def main(argv=None) -> int:
    from .consoleio import ensure_utf8
    ensure_utf8()
    argv = sys.argv[1:] if argv is None else argv
    if argv and argv[0] in SOURCE_ONLY and paths._frozen():      # the PyInstaller build
        print(c(f"Lệnh '{argv[0]}' chỉ chạy từ bản cài mã nguồn Python (m365-cli.bat {argv[0]} hoặc "
                f"python -m m365_cli {argv[0]} trong thư mục repo), không chạy từ m365-cli.exe.", "31"))
        return 2
    if argv and argv[0] == "daemon":
        from .runner import daemon
        return daemon()
    if argv and argv[0] == "job":
        from .runner import run_job
        return run_job(argv[1])
    if argv and argv[0] == "eval":
        from .evals import main as eval_main
        return eval_main(argv[1:])
    args = build_parser().parse_args(argv)
    try:
        user = paths.user_dir()          # M365_HOME naming a file, no permission: say so before anything else
    except paths.UserDirError as ex:
        print(c(str(ex), "31"))
        return EXIT_REFUSED
    config = Path(args.config) if args.config else paths.config_path()
    if args.command == "projects":
        return list_projects_command()
    if args.command == "bugreport":      # never the browser, the profile's lock, or a log file of its own
        return bugreport.command(args, config)
    return log.run(user, lambda: start_command(args, load_config(config)))


def start_command(args, cfg: dict) -> int:
    """chat / login under the log (log.run): the start line first."""
    log.started(cfg, args, None if args.command == "login" else Path(args.cwd).resolve())
    if args.command == "login":
        return login_command(args, cfg)
    return run_session(args, cfg)


def login_command(args, cfg: dict) -> int:
    """`m365-cli login`: the browser with the Edge profile, held like a session holds it (one m365-cli per profile)."""
    args.headless = False
    lock, holder = take_profile(paths.profile_dir(cfg), Path.cwd())
    if holder is not None:
        print(c(paths.instance_busy_message(holder), "31"))
        return EXIT_REFUSED
    try:
        backend = make_backend(cfg, args)
        try:
            backend.login()
        except BackendError as ex:
            print(c(log.error_line("backend", f"Lỗi: {ex}", ex), "31"))
            return 1
        finally:
            close_backend(backend)
        return 0
    except KeyboardInterrupt:
        print(c("\nĐã hủy đăng nhập.", "33"))
        return EXIT_CANCELLED
    finally:
        if lock is not None:
            lock.release()


if __name__ == "__main__":
    sys.exit(main())
