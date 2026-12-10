"""Task S2: the session REPL (default command), resume, handoff on exit, paths, environment facts."""
try:  # M365_HOME -> temp dir, before any m365_cli import (dotted and discover runs)
    from tests import _isolate  # noqa: F401
except ImportError:
    import _isolate  # noqa: F401
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from m365_cli import main as cli_main
from m365_cli import paths, runner
from m365_cli.agent import Agent
from m365_cli.backends.base import Backend
from m365_cli import session as session_mod
from m365_cli.session import SessionStore
from m365_cli.tools import Workspace
from m365_cli.ui import TerminalUI

URL = "https://copilot.cloud.microsoft/chat/conversation/e5862229-b0ab-4374-a1a3-8b8563c51e9b?es=SSR"


class ProcessKilled(BaseException):
    """Stands for the process dying here (a kill, a closed console): not an Exception, so no handler of the program
    catches it (an ordinary exception inside a request now ends only that request)."""


class FakeBackend(Backend):
    """Scripted Copilot: replies in order (an exception instance is raised); chat_url set by send()."""

    def __init__(self, replies=(), open_ok=False, url=URL):
        self.replies = list(replies)
        self.open_ok = open_ok
        self.url = ""
        self.send_url = url
        self.sent, self.chats, self.opened = [], 0, []
        self.current_model = "Auto"
        self.closed = False

    @property
    def chat_url(self):
        return self.url

    def start(self): pass

    def close(self): self.closed = True

    def new_chat(self):
        self.chats += 1
        self.url = ""

    def open_chat(self, url):
        self.opened.append(url)
        if self.open_ok:
            self.url = url
        return self.open_ok

    def send(self, text, progress=None):
        self.sent.append(text)
        r = self.replies.pop(0) if self.replies else "ok"
        if isinstance(r, BaseException):
            raise r
        self.url = self.send_url
        return r


class ReplBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.work = self.root / "work"
        self.work.mkdir()

    def run_cli(self, inputs, be=None, argv=(), work=None):
        be = be or FakeBackend()
        buf = io.StringIO()
        work = work or self.work
        lines = iter(list(inputs) + [EOFError()])
        self.prompts = []

        def fake_input(prompt=""):
            self.prompts.append(prompt)
            v = next(lines)
            if isinstance(v, BaseException):
                raise v
            return v
        def make(cfg, args):
            self.seen_cfg = cfg
            return be
        real_default_dirs = cli_main.default_dirs   # isolate from the skills bundled in the repo
        with mock.patch.object(cli_main, "make_backend", make), \
                mock.patch.object(cli_main, "APP_DIR", self.root / "app"), \
                mock.patch.object(paths, "legacy_profile", lambda: self.root / "app" / ".edge-profile"), \
                mock.patch.object(paths, "user_dir", lambda: self.root / "user"), \
                mock.patch.object(cli_main, "default_dirs",
                                  lambda proj: [d for d in real_default_dirs(proj) if d[0] != "bundled"]), \
                mock.patch("builtins.input", fake_input), \
                mock.patch.object(cli_main, "TerminalUI", lambda **kw: TerminalUI(out=buf, **kw)), \
                mock.patch.object(cli_main.signal, "signal"), redirect_stdout(buf):
            rc = cli_main.main(["-C", str(work), "--config", str(self.root / "none.json"),
                                "--shell", "bash"] + list(argv))
        self.out = buf.getvalue()
        return rc, be

    def store_dir(self, work=None):
        return paths.project_store(work or self.work, home=self.root / "user")

    def store(self, work=None):
        return SessionStore(self.store_dir(work), work or self.work)

    def sessions(self, work=None):
        return self.store(work).list_sessions()   # newest first


class ModelWarningTest(ReplBase):
    def test_fallback_warning_has_no_default_model_suffix(self):
        be = FakeBackend(["ok"])
        be.model_warning = "Model Opus 5.5 không dùng được (disabled); dùng GPT-6.2 Sol"
        rc, _ = self.run_cli(["xin chào"], be)
        self.assertEqual(rc, 0)
        self.assertIn("Cảnh báo: Model Opus 5.5 không dùng được (disabled); dùng GPT-6.2 Sol.\n", self.out)
        self.assertNotIn("đang dùng model mặc định", self.out)


class SessionLifecycleTest(ReplBase):
    def test_default_command_starts_session_and_creates_memory(self):
        rc, be = self.run_cli(["xin chào"], FakeBackend(["chào anh"]))
        self.assertEqual(rc, 0)
        mem = self.store_dir()
        self.assertTrue((mem / "project.json").is_file())
        self.assertTrue((mem / "sessions").is_dir())
        self.assertFalse((self.work / "copilot_memory").exists())      # nothing in the project folder
        (info,) = self.sessions()
        self.assertEqual(info.status, "closed")
        self.assertEqual((info.requests, info.turns), (1, 1))
        self.assertEqual(info.chat_url, URL)
        self.assertEqual(info.pid, 0)                   # released on a clean exit
        self.assertEqual(info.model, "Auto")
        self.assertEqual(info.title, "xin chào")
        self.assertIn("chào anh", (info.dir / "transcript.md").read_text(encoding="utf-8"))
        self.assertIn("Skill: 0", self.out)
        self.assertTrue(be.closed)

    def test_transcript_written_per_exchange(self):
        tool = "[[TOOL list_dir]]\npath: .\n[[END]]"
        be = FakeBackend([tool, "a1", "a2", ProcessKilled("chết giữa chừng")])
        with self.assertRaises(ProcessKilled):
            self.run_cli(["q1", "q2", "q3"], be)
        (info,) = self.sessions()
        text = (info.dir / "transcript.md").read_text(encoding="utf-8")
        self.assertEqual(text.count("## Bạn"), 2)
        self.assertIn("q1", text)
        self.assertIn("q2", text)
        self.assertNotIn("q3", text)
        self.assertIn("Công cụ: list_dir", text)
        self.assertEqual(len((info.dir / "turns.jsonl").read_text(encoding="utf-8").splitlines()), 3)
        self.assertEqual(info.status, "active")          # no clean exit
        self.assertEqual(info.pid, os.getpid())
        rc, _ = self.run_cli([], FakeBackend(), ["--new"])
        self.assertEqual(rc, 0)
        old = [i for i in self.sessions() if i.id == info.id][0]
        self.assertEqual(old.status, "crashed")

    def test_exit_writes_handoff_and_closes(self):
        self.run_cli(["làm việc A", "/exit", "không chạy"], FakeBackend(["xong A"]))
        (info,) = self.sessions()
        self.assertEqual(info.status, "closed")
        self.assertTrue(info.last_handoff)
        handoff = (info.dir / "handoff.md").read_text(encoding="utf-8")
        self.assertIn("làm việc A", handoff)
        self.assertEqual(info.requests, 1)

    def test_ctrl_c_twice_exits(self):
        rc, be = self.run_cli(["q", KeyboardInterrupt(), KeyboardInterrupt(), "không chạy"], FakeBackend(["ok"]))
        self.assertEqual(rc, 0)
        self.assertEqual(len(be.sent), 1)
        (info,) = self.sessions()
        self.assertEqual(info.status, "closed")

    def test_single_ctrl_c_only_warns(self):
        rc, be = self.run_cli([KeyboardInterrupt(), "q"], FakeBackend(["ok"]))
        self.assertEqual(len(be.sent), 1)
        self.assertIn("Ctrl+C", self.out)

    def test_one_shot_prompt_is_logged_and_closed(self):
        rc, be = self.run_cli([], FakeBackend(["đã xong"]), ["-p", "làm đi"])
        self.assertEqual(rc, 0)
        (info,) = self.sessions()
        self.assertEqual((info.status, info.requests), ("closed", 1))

    def test_new_and_compact_keep_session_and_record_chat_url(self):
        be = FakeBackend(["a", "TÓM TẮT", "b"])
        self.run_cli(["q1", "/compact", "q2", "/new"], be)
        (info,) = self.sessions()                      # one session throughout
        self.assertEqual(info.requests, 2)
        self.assertEqual(info.chat_url, "")            # /new left the chat empty
        self.assertEqual(be.chats, 3)
        self.assertEqual(info.status, "closed")

    def test_crashed_previous_session_offers_resume(self):
        be1 = FakeBackend(["a1", ProcessKilled("x")])
        with self.assertRaises(ProcessKilled):
            self.run_cli(["q1", "q2"], be1)
        be2 = FakeBackend(["b"], open_ok=True)
        self.run_cli(["", "tiếp"], be2)                # Enter = continue the crashed session
        self.assertEqual(be2.opened, [URL])
        self.assertEqual(len(self.sessions()), 1)
        self.assertEqual(be2.sent, ["tiếp"])
        self.assertIn("chưa kết thúc bình thường", self.prompts[0])
        self.assertTrue(self.prompts[0].endswith("[Y/n] "))

    def test_crashed_previous_session_can_be_declined(self):
        be1 = FakeBackend([ProcessKilled("x")])
        with self.assertRaises(ProcessKilled):
            self.run_cli(["q1"], be1)
        be2 = FakeBackend(["b"])
        self.run_cli(["n", "việc mới"], be2)
        self.assertEqual(len(self.sessions()), 2)
        self.assertEqual(be2.opened, [])
        self.assertEqual(be2.chats, 1)
        self.assertNotIn("TÓM TẮT PHIÊN TRƯỚC", be2.sent[0])


class GuardedWritesTest(ReplBase):
    def test_store_write_failures_do_not_end_the_chat(self):
        """Every session write fails (disk full): the chat goes on, the store warns once (Task 4: the one mechanism)."""
        be = FakeBackend(["a1", "a2"])
        boom = OSError(28, "đĩa đầy")
        with mock.patch.object(session_mod, "_append", side_effect=boom), \
                mock.patch.object(session_mod, "write_text_lf", side_effect=boom):
            rc, _ = self.run_cli(["q1", "q2", "/exit"], be)
        self.assertEqual(rc, 0)
        self.assertIn("a1", self.out)
        self.assertIn("a2", self.out)
        self.assertEqual(len(be.sent), 2)
        self.assertEqual(self.out.count("Không ghi được vào kho dự án"), 1)


class ResumeTest(ReplBase):
    def test_two_fallback_resumes_keep_newest_request_and_one_header(self):
        self.run_cli(["yêu cầu MỘT"], FakeBackend(["r1"]), ["--new"])
        self.run_cli(["yêu cầu HAI"], FakeBackend(["r2"]), ["--resume"])
        be3 = FakeBackend(["r3"])
        self.run_cli(["yêu cầu BA"], be3, ["--resume"])
        first = be3.sent[0]
        self.assertEqual(first.count("TÓM TẮT PHIÊN TRƯỚC"), 1)
        self.assertIn("yêu cầu HAI", first)
        self.assertIn("yêu cầu MỘT", first)
        be4 = FakeBackend(["r4"])
        self.run_cli(["yêu cầu BỐN"], be4, ["--resume"])
        self.assertEqual(be4.sent[0].count("TÓM TẮT PHIÊN TRƯỚC"), 1)
        self.assertIn("yêu cầu BA", be4.sent[0])
        (info,) = self.sessions()
        handoff = (info.dir / "handoff.md").read_text(encoding="utf-8")
        self.assertLess(handoff.index("yêu cầu BỐN"), handoff.index("yêu cầu BA"))


    def first_session(self, request="việc cũ", replies=("xong việc cũ",)):
        self.run_cli([request], FakeBackend(list(replies)))
        return self.sessions()[-1]

    def test_resume_reopens_chat_url(self):
        info = self.first_session()
        be = FakeBackend(["tiếp rồi"], open_ok=True)
        self.run_cli(["câu tiếp"], be, ["--resume"])
        self.assertEqual(be.opened, [URL])
        self.assertEqual(be.chats, 0)
        self.assertEqual(be.sent, ["câu tiếp"])         # not a first message: no system prompt
        self.assertEqual(len(self.sessions()), 1)
        again = self.store().load(info.id)
        self.assertEqual((again.requests, again.status), (2, "closed"))
        self.assertIn("câu tiếp", (info.dir / "transcript.md").read_text(encoding="utf-8"))

    def test_resume_falls_back_to_handoff(self):
        info = self.first_session()
        self.store().write_handoff(info, "BÀN GIAO RIÊNG: đang sửa main.c")
        be = FakeBackend(["ok"], open_ok=False)
        self.run_cli(["làm tiếp"], be, ["--resume", info.id])
        self.assertEqual(be.chats, 1)
        self.assertIn("TÓM TẮT PHIÊN TRƯỚC", be.sent[0])
        self.assertIn("BÀN GIAO RIÊNG: đang sửa main.c", be.sent[0])
        self.assertIn("làm tiếp", be.sent[0])

    def test_resume_without_handoff_summarises_transcript(self):
        info = self.first_session("sửa lỗi uart", ("đã sửa uart",))
        (info.dir / "handoff.md").unlink()
        be = FakeBackend(["ok"], open_ok=False)
        self.run_cli(["tiếp"], be, ["--resume"])
        self.assertIn("TÓM TẮT PHIÊN TRƯỚC", be.sent[0])
        self.assertIn("sửa lỗi uart", be.sent[0])
        self.assertIn("đã sửa uart", be.sent[0])

    def test_resume_unknown_id_is_an_error(self):
        self.first_session()
        rc, be = self.run_cli([], FakeBackend(), ["--resume", "không-có"])
        self.assertEqual(rc, 1)
        self.assertIn("không-có", self.out)

    def test_resume_list_and_pick_by_number(self):
        self.run_cli(["việc một"], FakeBackend(["r1"]), ["--new"])
        self.run_cli(["việc hai"], FakeBackend(["r2"]), ["--new"])
        be = FakeBackend(["r3"], open_ok=False)
        self.run_cli(["/sessions", "/resume", "3", "câu mới"], be, ["--new"])
        self.assertIn("việc hai", self.out)
        self.assertIn("việc một", self.out)
        self.assertIn("việc một", be.sent[0])           # session #3 = the oldest = "việc một"
        self.assertNotIn("việc hai", be.sent[0])
        infos = self.sessions()
        self.assertEqual(len(infos), 3)
        oldest = infos[-1]
        self.assertEqual(oldest.requests, 2)
        self.assertEqual(infos[0].status, "closed")      # the session left behind is closed

    def test_resume_with_number_argument(self):
        self.run_cli(["việc một"], FakeBackend(["r1"]), ["--new"])
        be = FakeBackend(["r2"], open_ok=True)
        self.run_cli(["/resume 2", "tiếp"], be, ["--new"])
        self.assertEqual(be.opened, [URL])

    def test_resume_refused_when_live_in_another_process(self):
        proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        self.addCleanup(proc.wait)
        self.addCleanup(proc.kill)
        store = self.store()
        other = store.new_session("phiên khác")
        other.pid = proc.pid
        store.save(other)
        be = FakeBackend(["ok"], open_ok=True)
        self.run_cli([f"/resume {other.id}", "câu"], be, ["--new"])
        self.assertIn(str(proc.pid), self.out)
        self.assertEqual(be.opened, [])
        self.assertEqual(self.store().load(other.id).status, "active")   # untouched, not marked crashed


class CommandsTest(ReplBase):
    def test_remember_memory_forget_commands(self):
        self.run_cli(["/remember dùng tab 4 ký tự", "/memory", "/forget tab", "/memory", "/remember"],
                     FakeBackend())
        self.assertIn("dùng tab 4 ký tự", self.out)
        self.assertEqual((self.store_dir() / "MEMORY.md").read_text(encoding="utf-8"), "")
        self.assertIn("Đã xóa 1 dòng", self.out)
        self.assertIn("trống", self.out)

    def test_memory_goes_into_the_first_message(self):
        self.store().remember("luôn dùng C99")
        be = FakeBackend(["ok"])
        self.run_cli(["hỏi"], be)
        self.assertIn("luôn dùng C99", be.sent[0])

    def test_cd_switches_workspace(self):
        proj2 = self.root / "proj2"
        proj2.mkdir()
        be = FakeBackend(["a1", "a2"])
        self.run_cli(["q1", f'/cd "{proj2}"', "q2", "/cd không-có-thư-mục-này"], be)
        (first,) = self.sessions()
        self.assertEqual((first.status, first.requests), ("closed", 1))
        (second,) = self.sessions(proj2)
        self.assertEqual((second.status, second.requests), ("closed", 1))
        self.assertTrue((self.store_dir(proj2) / "project.json").is_file())
        self.assertIn("q2", (second.dir / "transcript.md").read_text(encoding="utf-8"))
        self.assertEqual(be.chats, 2)
        self.assertIn(str(proj2), self.out)
        self.assertIn("không-có-thư-mục-này", self.out)

    def test_project_config_docs_attached_without_flags(self):
        docs = self.root / "docs"
        docs.mkdir()
        (docs / "uart.md").write_text("# UART\nBaud rate mặc định là 115200.\n", encoding="utf-8")
        mem = self.store_dir()
        mem.mkdir(parents=True)
        (mem / "config.json").write_text(json.dumps({"docs": [str(docs)]}), encoding="utf-8")
        be = FakeBackend(["ok"])
        self.run_cli(["hỏi"], be)
        self.assertIn("doc_search", be.sent[0])
        self.assertIn("uart", be.sent[0].lower())

    def test_project_config_reaches_the_backend(self):
        mem = self.store_dir()
        mem.mkdir(parents=True)
        (mem / "config.json").write_text(json.dumps({"model": "Opus 5.5", "read_roots": ["ref"]}), encoding="utf-8")
        self.run_cli([], FakeBackend())
        self.assertEqual(self.seen_cfg["model"], "Opus 5.5")
        self.assertEqual(self.seen_cfg["read_roots"], [str(self.work / "ref")])

    def test_bad_project_config_warns(self):
        mem = self.store_dir()
        mem.mkdir(parents=True)
        (mem / "config.json").write_text("{không phải json", encoding="utf-8")
        self.run_cli([], FakeBackend())
        self.assertIn("Bỏ qua config.json của dự án", self.out)

    def test_environment_facts_reach_the_first_message(self):
        zb = self.root / "zephyr"
        zb.mkdir()
        with mock.patch.object(runner, "tool_env", lambda: ({"ZEPHYR_BASE": str(zb)}, [], {"west": "/x/west"})):
            be = FakeBackend(["ok"])
            self.run_cli(["hỏi"], be)
        self.assertIn("MÔI TRƯỜNG:", be.sent[0])
        self.assertIn(f"ZEPHYR_BASE = {zb}", be.sent[0])
        self.assertIn("Công cụ: west", be.sent[0])

    def test_session_commands_run_in_the_environment_the_facts_describe(self):
        tools = self.root / "dettools"
        tools.mkdir()
        if os.name == "nt":       # a tool the session's shell finds on PATH (Windows: `bash` may be WSL's launcher)
            exe, shell = tools / "zz-tool.cmd", "cmd"
            exe.write_text("@echo ZZ-TOOL-OK\n")
        else:
            exe, shell = tools / "zz-tool", "bash"
            exe.write_text("#!/bin/sh\necho ZZ-TOOL-OK\n")
            exe.chmod(0o755)
        env = dict(os.environ, PATH=str(tools) + os.pathsep + os.environ.get("PATH", ""))
        call = "[[TOOL run_command]]\ncommand: zz-tool\n[[END]]"
        with mock.patch.object(runner, "tool_env", lambda: (env, [str(tools)], {"zz-tool": str(exe)})):
            be = FakeBackend([call, "xong"])
            self.run_cli(["chạy công cụ"], be, ["--yes", "--shell", shell])
        self.assertIn("Công cụ: zz-tool", be.sent[0])
        self.assertIn("ZZ-TOOL-OK", be.sent[1])

    def test_shipped_files_come_from_resource_dir_and_cache_from_user_dir(self):
        res = self.root / "res"
        res.mkdir()
        (res / "selectors.json").write_text(json.dumps({"error_patterns": ["LỖI-RIÊNG"]}), encoding="utf-8")
        with mock.patch.object(paths, "resource_dir", lambda: res):
            self.assertEqual(cli_main.agent_options({})["error_patterns"], ["LỖI-RIÊNG"])
        docs = self.root / "docs"
        docs.mkdir()
        (docs / "a.md").write_text("# A\nnội dung\n", encoding="utf-8")
        self.run_cli([], FakeBackend(), ["--docs", str(docs)])
        self.assertTrue((self.root / "user" / ".m365-cli-cache").exists())

    def test_double_click_asks_for_project_folder(self):
        app = self.root / "install"
        app.mkdir()
        (app / "m365-cli.exe").write_text("x")
        proj = self.root / "du-an"
        proj.mkdir()
        with mock.patch.object(paths, "app_dir", lambda: app):
            self.run_cli([str(proj), "q"], FakeBackend(["ok"]), work=app)
        self.assertEqual(self.prompts[0], "Thư mục dự án (Enter = thư mục hiện tại): ")
        self.assertEqual(len(self.sessions(proj)), 1)
        self.assertFalse((app / "copilot_memory").exists())

    def test_double_click_enter_keeps_current_folder(self):
        app = self.root / "install"
        app.mkdir()
        (app / "m365-cli.exe").write_text("x")
        with mock.patch.object(paths, "app_dir", lambda: app):
            self.run_cli(["", "q"], FakeBackend(["ok"]), work=app)
        self.assertEqual(len(self.sessions(app)), 1)


class PathsTest(unittest.TestCase):
    def test_frozen_paths(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d).resolve()
            exe = d / "bin" / "m365-cli.exe"
            with mock.patch.object(sys, "frozen", True, create=True), \
                    mock.patch.object(sys, "_MEIPASS", str(d / "_internal"), create=True), \
                    mock.patch.object(sys, "executable", str(exe)):
                self.assertEqual(paths.app_dir(), d / "bin")
                self.assertEqual(paths.resource_dir(), d / "_internal")
        self.assertEqual(paths.app_dir(), Path(__file__).resolve().parents[1])
        self.assertEqual(paths.resource_dir(), paths.app_dir())

    def test_user_dir_uses_m365_home_and_is_created(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.dict(os.environ, {"M365_HOME": str(Path(d) / "h")}):
            u = paths.user_dir()
            self.assertEqual(u, (Path(d) / "h").resolve())     # %TEMP% may be an 8.3 short name on Windows
            self.assertTrue(u.is_dir())

    def test_profile_dir_compat(self):
        with tempfile.TemporaryDirectory() as a, tempfile.TemporaryDirectory() as u, \
                mock.patch.object(paths, "app_dir", lambda: Path(a)), mock.patch.object(paths, "user_dir", lambda: Path(u)):
            with mock.patch.dict(os.environ):
                os.environ.pop("M365_HOME", None)                                   # the default user dir (~/.m365)
                self.assertEqual(paths.profile_dir({}), Path(u) / "edge-profile")  # nothing next to the program
                (Path(a) / ".edge-profile").mkdir()
                self.assertEqual(paths.profile_dir({}), Path(a) / ".edge-profile")  # existing one wins
            with mock.patch.dict(os.environ, {"M365_HOME": u}):                     # a relocated store (a test, a job)
                self.assertEqual(paths.profile_dir({}), Path(u) / "edge-profile")  # keeps its own profile
            self.assertEqual(paths.profile_dir({"profile_dir": "X:/p"}), Path("X:/p"))   # explicit config wins

    def test_config_path_prefers_the_one_next_to_the_program(self):
        with tempfile.TemporaryDirectory() as a, tempfile.TemporaryDirectory() as u, \
                mock.patch.object(paths, "app_dir", lambda: Path(a)), mock.patch.object(paths, "user_dir", lambda: Path(u)):
            self.assertEqual(paths.config_path(), Path(u) / "config.json")
            (Path(a) / "config.json").write_text("{}")
            self.assertEqual(paths.config_path(), Path(a) / "config.json")


class HooksTest(unittest.TestCase):
    def test_on_turn_failure_is_reported_once_and_chat_goes_on(self):
        class UI:
            def __init__(self): self.msgs = []
            def progress(self, p): pass
            def prose(self, t): pass
            def tool(self, n, l): pass
            def tool_result(self, n, o, s): pass
            def confirm(self, k, t, d): return True, ""
            def status(self, t): self.msgs.append(t)
        def boom(*a):
            raise OSError("đĩa đầy")
        with tempfile.TemporaryDirectory() as d:
            ui = UI()
            be = FakeBackend(["một", "hai"])
            ag = Agent(be, Workspace(d, shell="bash"), ui, on_turn=boom)
            self.assertEqual(ag.ask("a"), "một")
            self.assertEqual(ag.ask("b"), "hai")
            warned = [m for m in ui.msgs if "đĩa đầy" in m]
            self.assertEqual(len(warned), 1)

    def test_env_facts_for(self):
        with tempfile.TemporaryDirectory() as d:
            d = str(Path(d).resolve())                         # %TEMP% may be an 8.3 short name on Windows
            zb = Path(d) / "zep"
            zb.mkdir()
            ws = Workspace(d, shell="bash", read_roots=[str(zb)])
            facts = runner.env_facts_for(ws, {"ZEPHYR_BASE": str(zb)}, {"git": "/usr/bin/git", "west": None})
            self.assertIn(f"ZEPHYR_BASE = {zb}", facts)
            self.assertIn("Thư mục tham chiếu chỉ đọc: " + str(zb), facts)
            self.assertIn("Công cụ: git", facts)
            self.assertEqual(runner.env_facts_for(Workspace(d, shell="bash"), {}, {}), [])


if __name__ == "__main__":
    unittest.main()
