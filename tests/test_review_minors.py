"""Final review minors: M1 handoff chain, M3 read roots and the user dir, M4 -C to a missing
folder, M5 docs after a reopened resume, M6 throttle markers and Ctrl+C, M7 source-only commands in the exe,
M8 user-dir README, M9 'm365-cli login', M10 -p exit code, M12 /forget backup and confirmation, M14 housekeeping."""
try:  # M365_HOME -> temp dir, before any m365_cli import (dotted and discover runs)
    from tests import _isolate  # noqa: F401
except ImportError:
    import _isolate  # noqa: F401
import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from m365_cli import agent as agent_mod
from m365_cli import evals, paths, runner
from m365_cli import main as cli_main
from m365_cli.agent import DEFAULT_ERROR_PATTERNS, Agent, AskStat
from m365_cli.backends import edge as edge_mod
from m365_cli.backends.base import BackendError
from m365_cli.backends.edge import EdgeBackend
from m365_cli.inputs import expand_mentions
from m365_cli.tools import ToolError, Workspace
from tests.test_session_repl import URL, FakeBackend, ReplBase
from tests.test_throttle import FakeClock, Rec, Stub

ROOT = Path(__file__).resolve().parents[1]
BANNER = "We're temporarily unable to respond to this volume of requests. Please try again later."


def captured_unattended_ui():
    """make_ui for M365_CLI_UNATTENDED=1 that writes into the test's captured stdout."""
    real = cli_main.UnattendedTerminalUI
    return mock.patch.object(cli_main, "make_ui", lambda model_name, auto_yes, unattended, workspace:
                             real(workspace, model_name=model_name, auto_yes=auto_yes, out=sys.stdout))


@contextlib.contextmanager
def inside(folder):
    old = os.getcwd()
    os.chdir(folder)
    try:
        yield
    finally:
        os.chdir(old)


# ---------------------------------------------------------------------------------------------------- M1
class HandoffChainTest(ReplBase):
    def test_reopened_run_keeps_what_the_session_carried(self):
        self.run_cli(["yêu cầu MỘT"], FakeBackend(["r1"]), ["--new"])
        self.run_cli(["yêu cầu HAI"], FakeBackend(["r2"], open_ok=True), ["--resume"])      # chat reopened
        be3 = FakeBackend(["r3"], open_ok=False)                                             # fallback: handoff
        self.run_cli(["yêu cầu BA"], be3, ["--resume"])
        first = be3.sent[0]
        self.assertIn("yêu cầu HAI", first)
        self.assertIn("yêu cầu MỘT", first)
        self.assertEqual(first.count("TÓM TẮT PHIÊN TRƯỚC"), 1)
        (info,) = self.sessions()
        handoff = (info.dir / "handoff.md").read_text(encoding="utf-8")
        self.assertLess(handoff.index("yêu cầu BA"), handoff.index("yêu cầu HAI"))
        self.assertLess(handoff.index("yêu cầu HAI"), handoff.index("yêu cầu MỘT"))

    def test_exit_handoff_does_not_claim_copilot_was_asked(self):
        self.run_cli(["làm việc A", "/exit"], FakeBackend(["xong A"]))
        (info,) = self.sessions()
        text = (info.dir / "handoff.md").read_text(encoding="utf-8")
        self.assertIn("làm việc A", text)
        self.assertNotIn("Copilot không tóm tắt được", text)

    def test_only_a_failed_summary_says_copilot_could_not_summarise(self):
        with tempfile.TemporaryDirectory() as d:
            a = Agent(Stub(["xong", "Something went wrong", "Something went wrong"]), Workspace(d, shell="bash"),
                      retry_wait=0)
            a.ask("việc X")
            self.assertIn("Copilot không tóm tắt được", a.compact())          # asked, and it failed
            b = Agent(Stub(["xong"]), Workspace(d, shell="bash"), retry_wait=0)
            b.ask("việc Y")
            summary = b.compact(ask_summary=False)                             # never asked (exhausted chat)
            self.assertIn("việc Y", summary)
            self.assertNotIn("Copilot không tóm tắt được", summary)


# ---------------------------------------------------------------------------------------------------- M3
class ReadRootUserDirTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        t = Path(self.tmp.name).resolve()
        self.home = t / "home"
        self.ud = self.home / ".m365"
        self.transcript = self.ud / "projects" / "khac-0123456789" / "sessions" / "s1" / "transcript.md"
        self.transcript.parent.mkdir(parents=True)
        self.transcript.write_text("BÍ-MẬT-DỰ-ÁN-KHÁC\n", encoding="utf-8")
        (self.ud / "edge-profile").mkdir()
        (self.ud / "edge-profile" / "Preferences").write_text("BÍ-MẬT-HỒ-SƠ\n", encoding="utf-8")
        (self.home / "ref").mkdir()
        (self.home / "ref" / "a.txt").write_text("THAM-CHIẾU\n", encoding="utf-8")
        self.work = t / "work"
        self.work.mkdir()
        p = mock.patch.dict(os.environ, {"M365_HOME": str(self.ud)})
        p.start()
        self.addCleanup(p.stop)
        self.ws = Workspace(str(self.work), shell="bash", read_roots=[str(self.home)])

    def test_paths_inside_the_user_dir_are_refused_through_a_read_root(self):
        self.assertIn("THAM-CHIẾU", self.ws.read_file(str(self.home / "ref" / "a.txt")))
        for p in (self.transcript, self.ud / "edge-profile" / "Preferences"):
            with self.assertRaises(ToolError) as cm:
                self.ws.read_file(str(p))
            self.assertIn("m365:", str(cm.exception))
        with self.assertRaises(ToolError):
            self.ws.list_dir(str(self.ud))
        text, warnings = expand_mentions(f"xem @{self.transcript}", self.ws)
        self.assertNotIn("BÍ-MẬT", text)
        self.assertEqual(len(warnings), 1)

    def test_walks_from_a_folder_holding_the_user_dir_skip_it(self):
        self.assertEqual(self.ws.search("BÍ-MẬT", path=str(self.home)), "(không có kết quả)")
        self.assertIn("a.txt", self.ws.search("THAM-CHIẾU", path=str(self.home)))
        listing = self.ws.list_dir(str(self.home), depth=6)
        self.assertIn("a.txt", listing)
        self.assertNotIn(".m365", listing)
        home_ws = Workspace(str(self.home), shell="bash")                     # the user dir inside the workspace
        self.assertEqual(home_ws.search("BÍ-MẬT"), "(không có kết quả)")
        self.assertNotIn(".m365", home_ws.list_dir(".", depth=6))


# ---------------------------------------------------------------------------------------------------- M4, M5, M10
class StartTest(ReplBase):
    def test_dash_c_to_a_missing_folder_is_an_error(self):
        missing = self.root / "khong-co-thu-muc"
        be = FakeBackend(["ok"])
        rc, _ = self.run_cli(["xin chào"], be, work=missing)
        self.assertEqual(rc, 2)
        self.assertIn(f"Không có thư mục dự án '{missing}'", self.out)
        self.assertFalse(missing.exists())
        self.assertFalse((self.root / "user" / "projects").exists())        # no orphan store
        self.assertEqual(be.sent, [])

    def test_docs_are_announced_after_a_reopened_resume(self):
        docs = self.root / "docs"
        docs.mkdir()
        (docs / "uart.md").write_text("# UART\nBaud mặc định 115200.\n", encoding="utf-8")
        self.run_cli(["một"], FakeBackend(["r1"]))
        be = FakeBackend(["ok"], open_ok=True)
        self.run_cli(["hai"], be, ["--resume", "--docs", str(docs)])
        self.assertEqual(be.opened, [URL])
        self.assertIn("doc_search", be.sent[0])
        self.assertIn("- docs: 1 file", be.sent[0])
        self.assertTrue(be.sent[0].endswith("hai"))

    def test_one_shot_failure_exits_1(self):
        rc, _ = self.run_cli([], FakeBackend([BackendError("hỏng kết nối")]), ["-p", "làm đi"])
        self.assertEqual(rc, 1)
        self.assertIn("hỏng kết nối", self.out)

    def test_one_shot_that_stops_unfinished_exits_1(self):
        st = self.store_dir()
        st.mkdir(parents=True)
        (st / "config.json").write_text(json.dumps({"max_steps": 1}), encoding="utf-8")
        tool = "[[TOOL list_dir]]\npath: .\n[[END]]"
        rc, _ = self.run_cli([], FakeBackend([tool, tool]), ["-p", "làm đi"])
        self.assertEqual(rc, 1)
        rc, _ = self.run_cli([], FakeBackend(["xong"]), ["-p", "làm đi"])
        self.assertEqual(rc, 0)


# ---------------------------------------------------------------------------------------------------- M6
class StopStub(Stub):
    """A backend whose stop() is what one Ctrl+C does while busy; a new send clears it (as EdgeBackend does)."""

    def __init__(self, replies):
        super().__init__(replies)
        self.stopped = False

    def stop(self):
        self.stopped = True

    @property
    def stop_requested(self):
        return self.stopped

    def send(self, text, progress=None):
        self.stopped = False
        return super().send(text, progress)


class ThrottleMarkersTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.waits = []
        self.on_sleep = None
        p = mock.patch.object(agent_mod.time, "sleep", self.sleep)
        p.start()
        self.addCleanup(p.stop)

    def sleep(self, s):
        self.waits.append(s)
        if self.on_sleep:
            self.on_sleep()

    def agent(self, be, **kw):
        self.be, self.ui = be, Rec()
        return Agent(be, Workspace(self.tmp.name, shell="bash"), ui=self.ui, **kw)

    def throttled(self):
        return [s for s in self.ui.lines if "giới hạn tần suất" in s]

    def test_generic_try_again_later_is_an_ordinary_error(self):
        a = self.agent(Stub(["Something went wrong. Please try again later.", "xong"]), retry_wait=5)
        self.assertEqual(a._send("hi", AskStat("x")), "xong")
        self.assertAlmostEqual(sum(self.waits), 5)                     # one ordinary retry, not 30 s
        self.assertEqual(self.throttled(), [])

    def test_vietnamese_throttle_banner_is_recognised(self):
        sel = json.loads((ROOT / "selectors.json").read_text(encoding="utf-8"))["error_patterns"]
        for patterns in (sel, DEFAULT_ERROR_PATTERNS):
            self.waits.clear()
            a = self.agent(Stub(["Quá nhiều yêu cầu. Vui lòng thử lại sau.", "xong"]), error_patterns=patterns)
            self.assertEqual(a._send("hi", AskStat("x")), "xong")
            self.assertAlmostEqual(sum(self.waits), 30)
            self.assertEqual(len(self.throttled()), 1)

    def test_one_ctrl_c_during_a_throttle_wait_aborts_the_request(self):
        a = self.agent(StopStub([BANNER, "không được gửi lại"]))
        self.on_sleep = self.be.stop                                   # Ctrl+C arrives while waiting
        with self.assertRaises(KeyboardInterrupt):
            a._send("hi", AskStat("x"))
        self.assertEqual(self.be.sent, ["hi"])                         # not sent again
        self.assertLessEqual(sum(self.waits), 1.0)                     # the wait ended at once

    def test_edge_backend_reports_a_pending_stop(self):
        be = object.__new__(EdgeBackend)
        be._stop_requested, be._children = False, []
        self.assertFalse(be.stop_requested)
        be.stop()
        self.assertTrue(be.stop_requested)


class ThrottleCtrlCReplTest(ReplBase):
    def test_session_goes_on_after_a_ctrl_c_during_the_wait(self):
        class Be(FakeBackend):
            stopped = False

            def stop(self):
                self.stopped = True

            @property
            def stop_requested(self):
                return self.stopped

            def send(self, text, progress=None):
                self.stopped = False
                return super().send(text, progress)
        be = Be([BANNER, "trả lời hai"])
        with mock.patch.object(agent_mod.time, "sleep", lambda s: be.stop()):
            rc, _ = self.run_cli(["câu một", "câu hai"], be)
        self.assertEqual(rc, 0)
        self.assertIn("Đã dừng", self.out)
        self.assertEqual(len(be.sent), 2)
        self.assertEqual(be.sent[1], "câu hai")
        self.assertIn("trả lời hai", self.out)


# ---------------------------------------------------------------------------------------------------- M7
class FrozenCommandsTest(unittest.TestCase):
    def run_main(self, argv, frozen):
        calls = []
        buf = io.StringIO()
        with mock.patch.object(sys, "frozen", frozen, create=True), \
                mock.patch.object(runner, "daemon", lambda *a, **k: calls.append("daemon") or 0), \
                mock.patch.object(runner, "run_job", lambda *a, **k: calls.append("job") or 0), \
                mock.patch.object(evals, "main", lambda *a, **k: calls.append("eval") or 0), redirect_stdout(buf):
            rc = cli_main.main(argv)
        return rc, calls, buf.getvalue()

    def test_exe_refuses_source_only_commands(self):
        for argv in (["daemon"], ["job", "x.json"], ["eval"]):
            with self.subTest(argv=argv):
                rc, calls, out = self.run_main(argv, True)
                self.assertEqual((rc, calls), (2, []))
                self.assertIn("mã nguồn Python", out)
                self.assertIn(argv[0], out)

    def test_source_install_still_runs_them(self):
        for argv in (["daemon"], ["job", "x.json"], ["eval"]):
            rc, calls, _ = self.run_main(argv, False)
            self.assertEqual((rc, calls), (0, [argv[0]]))


# ---------------------------------------------------------------------------------------------------- M8
class UserReadmeTest(unittest.TestCase):
    def test_readme_names_every_folder_the_program_creates(self):
        with tempfile.TemporaryDirectory() as h, tempfile.TemporaryDirectory() as w, \
                mock.patch.dict(os.environ, {"M365_HOME": h}):
            docs = Path(w) / "docs"
            docs.mkdir()
            (docs / "a.md").write_text("# A\nnội dung\n", encoding="utf-8")
            with redirect_stdout(io.StringIO()):
                self.assertTrue(cli_main.attach_docs(Agent(Stub([]), Workspace(w, shell="bash")), str(docs)))
            ud = paths.user_dir()
            readme = (ud / "README.md").read_text(encoding="utf-8")
            entries = [e.name for e in ud.iterdir() if e.name != "README.md"]
            self.assertIn(".m365-cli-cache", entries)
            self.assertEqual([e for e in entries if f"`{e}/`" not in readme], [])
            self.assertNotIn("docs-cache/", readme.replace(".m365-cli-cache", ""))


# ---------------------------------------------------------------------------------------------------- M9
class PasswordPage:
    url = "https://login.microsoftonline.com/x"

    class Loc:
        def __init__(self, n):
            self.n = n

        def count(self):
            return self.n

    def locator(self, sel):
        return self.Loc(1 if "password" in sel else 0)


class LoginMessageTest(unittest.TestCase):
    def make(self):
        be = object.__new__(EdgeBackend)
        be.url, be.account, be.sel, be.login_log = "https://m365.cloud.microsoft/chat", "", {}, []
        be.start = lambda: None
        be._goto = lambda url: None
        be.debug_dump = lambda *a, **k: None
        be._find = lambda *a, **k: None
        be._on_login_page = lambda: True
        return be

    def test_messages_say_m365_cli_login(self):
        msgs = []
        be = self.make()
        with self.assertRaises(BackendError) as cm:
            be.send("xin chào")                                          # session expired
        msgs.append(str(cm.exception))
        be = self.make()
        be.page = PasswordPage()
        with mock.patch.object(edge_mod, "time", FakeClock()), self.assertRaises(BackendError) as cm:
            be._pass_account_picker(timeout=5)                           # a password is asked for
        msgs.append(str(cm.exception))
        be = self.make()
        be._pass_account_picker = lambda *a, **k: None
        with self.assertRaises(BackendError) as cm:
            be.new_chat()                                                # still on the sign-in page
        msgs.append(str(cm.exception))
        for m in msgs:
            self.assertIn("m365-cli login", m)
            self.assertNotIn(".bat", m)
        be = self.make()
        be._find = lambda *a, **k: "#input"
        buf = io.StringIO()
        with mock.patch.object(edge_mod.time, "sleep", lambda s: None), redirect_stdout(buf):
            be.login()
        self.assertIn("Đăng nhập thành công", buf.getvalue())
        self.assertNotIn(".bat", buf.getvalue())


# ---------------------------------------------------------------------------------------------------- M12
class ForgetTest(ReplBase):
    def seed(self, n):
        st = self.store()
        for i in range(1, n + 1):
            st.remember(f"ghi chú {i} cần XOA")
        st.remember("ghi chú giữ lại GIU")
        self.before = (self.store_dir() / "MEMORY.md").read_text(encoding="utf-8")

    def memory(self):
        return (self.store_dir() / "MEMORY.md").read_text(encoding="utf-8")

    def backup(self):
        bak = self.store_dir() / "MEMORY.md.bak"
        self.assertTrue(bak.is_file(), "MEMORY.md.bak was not written")
        return bak.read_text(encoding="utf-8")

    def test_few_matches_are_removed_with_a_backup(self):
        self.seed(2)
        self.run_cli(["/forget XOA"], FakeBackend())
        self.assertNotIn("XOA", self.memory())
        self.assertIn("GIU", self.memory())
        self.assertEqual(self.backup(), self.before)
        self.assertIn("Đã xóa 2 dòng chứa 'XOA'.", self.out)
        self.assertIn("MEMORY.md.bak", self.out)
        self.assertFalse([p for p in self.prompts if "(c/K)" in p])

    def test_more_than_three_matches_ask_first(self):
        self.seed(5)
        self.run_cli(["/forget XOA", "k", "/forget XOA", "c"], FakeBackend())
        asks = [p for p in self.prompts if "(c/K)" in p]
        self.assertEqual(len(asks), 2)
        self.assertIn("5 dòng", asks[0])
        self.assertIn("ghi chú 1 cần XOA", self.out)                     # the lines are shown before asking
        self.assertEqual(self.memory().count("XOA"), 0)
        self.assertIn("GIU", self.memory())
        self.assertEqual(self.backup(), self.before)
        self.assertIn("Đã xóa 5 dòng chứa 'XOA'.", self.out)

    def test_declined_forget_changes_nothing(self):
        self.seed(4)
        self.run_cli(["/forget XOA", ""], FakeBackend())                  # Enter = No
        self.assertEqual(self.memory(), self.before)
        self.assertFalse((self.store_dir() / "MEMORY.md.bak").exists())

    def test_unattended_refuses_more_than_three(self):
        self.seed(4)
        with inside(self.work), captured_unattended_ui(), mock.patch.dict(os.environ, {"M365_CLI_UNATTENDED": "1"}):
            self.run_cli(["/forget XOA", "c"], FakeBackend(["ok"]))
        self.assertEqual(self.memory(), self.before)
        self.assertFalse([p for p in self.prompts if "(c/K)" in p])
        self.assertIn("4 dòng", self.out)


# ---------------------------------------------------------------------------------------------------- M14
class HousekeepingTest(unittest.TestCase):
    def test_pyinstaller_output_is_ignored_by_git(self):
        if not shutil.which("git") or not (ROOT / ".git").exists():
            self.skipTest("no git checkout")
        for rel in ("dist/m365-cli/m365-cli.exe", "build/m365-cli/warn-m365-cli.txt"):
            r = subprocess.run(["git", "check-ignore", "-q", rel], cwd=str(ROOT))
            self.assertEqual(r.returncode, 0, rel)

    def test_no_bundled_skill_tells_copilot_to_delete_the_plan_workspace(self):
        bad = [f"{p.relative_to(ROOT)}:{n}" for p in (ROOT / "skills").rglob("*.md")
               for n, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1)
               if "delete this plan's workspace" in line.lower()]
        self.assertEqual(bad, [])


if __name__ == "__main__":
    unittest.main()
