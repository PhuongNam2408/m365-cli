"""Task K3: the agent tool runs a subagent in a child tab."""
from __future__ import annotations
try:  # M365_HOME -> temp dir, before any m365_cli import (dotted and discover runs)
    from tests import _isolate  # noqa: F401
except ImportError:
    import _isolate  # noqa: F401

import io
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from m365_cli.agent import Agent, NullUI
from m365_cli.backends.base import Backend, BackendError
from m365_cli.tools import Workspace
from m365_cli.ui import PrefixedUI, TerminalUI
from tests.test_session_store import Scripted
from tests.test_skills import tool


class Child(Scripted):
    """Scripted child tab; an exception instance in the replies is raised."""

    def __init__(self, replies):
        super().__init__(replies)
        self.closed = 0
        self.max_message_chars = 15000

    def send(self, text, progress=None):
        self.sent.append(text)
        r = self.replies.pop(0)
        if isinstance(r, BaseException):
            raise r
        return r

    def close(self):
        self.closed += 1


class Parent(Scripted):
    def __init__(self, replies, children):
        super().__init__(replies)
        self.children = list(children)
        self.spawned = 0
        self.max_message_chars = 15000

    def spawn_child(self):
        self.spawned += 1
        return self.children.pop(0)


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()

    def make(self, parent_replies, child_replies, ui=None):
        child = Child(child_replies)
        parent = Parent(parent_replies, [child])
        ag = Agent(parent, Workspace(str(self.root)), ui, retry_wait=0)
        return ag, parent, child


def call(desc="tìm lỗi", prompt="hãy xem file a.txt"):
    return "```\n[[TOOL agent]]\ndescription: " + desc + "\n[[CONTENT]]\n" + prompt + "\n[[END]]\n```"


class SubagentTest(Base):
    def test_agent_tool_runs_child_and_returns_answer(self):
        ag, parent, child = self.make([call(), "xong hết"], ["đây là kết quả của con"])
        self.assertEqual(ag.ask("làm đi"), "xong hết")
        self.assertIn("[[TOOL agent]]", parent.sent[0])
        self.assertIn("hãy xem file a.txt", child.sent[0])
        self.assertNotIn("[[TOOL agent]]", child.sent[0])          # the child cannot start agents
        self.assertIn("[[RESULT agent OK]]", parent.sent[1])
        self.assertRegex(parent.sent[1], r"Kết quả subagent \(1 lượt, \d+\.\ds, file đã sửa: không\):")
        self.assertIn("đây là kết quả của con", parent.sent[1])
        self.assertEqual(child.closed, 1)

    def test_answer_capped_and_file_list(self):
        child_replies = [tool("write_file", path="n.txt").replace("[[END]]", "[[CONTENT]]\nhi\n[[END]]"),
                         "z" * 9000]
        ag, parent, child = self.make([call(), "ok"], child_replies)
        ag.ask("q")
        res = parent.sent[1]
        self.assertIn("file đã sửa: n.txt", res)
        self.assertEqual(res.count("z"), 6000)
        self.assertLessEqual(len(res), parent.max_message_chars)

    def test_child_closed_on_error_and_interrupt(self):
        for exc, expect in ((BackendError("Copilot hỏng"), "Copilot hỏng"),
                            (KeyboardInterrupt(), "Subagent bị dừng (Ctrl+C)")):
            ag, parent, child = self.make([call(), "tiếp tục được"], [exc])
            self.assertEqual(ag.ask("q"), "tiếp tục được")          # the parent loop goes on
            self.assertIn("[[RESULT agent ERROR]]", parent.sent[1])
            self.assertIn(expect, parent.sent[1])
            self.assertEqual(child.closed, 1)

    def test_unexpected_child_error_is_contained(self):
        ag, parent, child = self.make([call(), "tiếp tục được"], [RuntimeError("playwright chết")])
        self.assertEqual(ag.ask("q"), "tiếp tục được")
        self.assertIn("[[RESULT agent ERROR]]", parent.sent[1])
        self.assertIn("RuntimeError", parent.sent[1])
        self.assertIn("playwright chết", parent.sent[1])
        self.assertEqual(child.closed, 1)

    def test_spawn_failures_are_contained(self):
        for exc, expect in ((KeyboardInterrupt(), "Subagent bị dừng (Ctrl+C)"), (RuntimeError("không mở được tab"), "không mở được tab")):
            parent = Parent([call(), "vẫn chạy"], [])
            parent.spawn_child = lambda e=exc: (_ for _ in ()).throw(e)
            ag = Agent(parent, Workspace(str(self.root)), retry_wait=0)
            self.assertEqual(ag.ask("q"), "vẫn chạy")
            self.assertIn("[[RESULT agent ERROR]]", parent.sent[1])
            self.assertIn(expect, parent.sent[1])

    def test_failing_close_does_not_raise(self):
        ag, parent, child = self.make([call(), "ok"], ["xong"])
        child.close = lambda: (_ for _ in ()).throw(RuntimeError("close hỏng"))
        self.assertEqual(ag.ask("q"), "ok")
        self.assertIn("[[RESULT agent OK]]", parent.sent[1])

    def test_child_stuck_at_max_steps_is_error(self):
        ag, parent, child = self.make([call(), "ok"], [tool("list_dir", path=".")] * 31)
        ag.ask("q")
        self.assertEqual(len(child.sent), 30)
        self.assertIn("[[RESULT agent ERROR]]", parent.sent[1])
        self.assertIn("30", parent.sent[1])
        self.assertEqual(child.closed, 1)

    def test_no_nested_agents(self):
        ag, parent, child = self.make([call(), "ok"], [call("con của con", "gì đó"), "con xong"])
        ag.ask("q")
        self.assertEqual(parent.spawned, 1)
        self.assertIn("[[RESULT agent ERROR]]", child.sent[1])
        self.assertIn("Subagent không được gọi agent lồng nhau.", child.sent[1])

    def test_allow_agent_false_hides_doc(self):
        be = Scripted(["ok"])
        be.max_message_chars = 15000
        Agent(be, Workspace(str(self.root)), allow_agent=False).ask("q")
        self.assertNotIn("[[TOOL agent]]", be.sent[0])
        self.assertNotIn("{agent}", be.sent[0])

    def test_missing_args_are_errors(self):
        ag, parent, child = self.make(["```\n[[TOOL agent]]\ndescription: x\n[[END]]\n```", "ok"], [])
        ag.ask("q")
        self.assertIn("[[RESULT agent ERROR]]", parent.sent[1])
        self.assertEqual(parent.spawned, 0)

    def test_child_changes_undoable_in_parent(self):
        (self.root / "old.txt").write_text("cũ", encoding="utf-8")
        w = tool("write_file", path="new.txt").replace("[[END]]", "[[CONTENT]]\nmới\n[[END]]")
        e = tool("edit_file", path="old.txt").replace("[[END]]", "[[OLD]]\ncũ\n[[NEW]]\nđã sửa\n[[END]]")
        ag, parent, child = self.make([call(), "ok"], [w + "\n" + e, "xong"])
        ag.ask("q")
        self.assertEqual((self.root / "old.txt").read_text(encoding="utf-8"), "đã sửa")
        self.assertTrue((self.root / "new.txt").exists())
        self.assertIn("new.txt", parent.sent[1])
        self.assertIn("old.txt", parent.sent[1])
        ag.undo()
        self.assertEqual((self.root / "old.txt").read_text(encoding="utf-8"), "cũ")   # newest first
        ag.undo()
        self.assertFalse((self.root / "new.txt").exists())

    def test_changes_kept_for_undo_even_when_child_fails(self):
        w = tool("write_file", path="n.txt").replace("[[END]]", "[[CONTENT]]\nx\n[[END]]")
        ag, parent, child = self.make([call(), "ok"], [w, BackendError("rớt mạng")])
        ag.ask("q")
        self.assertEqual(len(ag.undo_stack), 1)

    def test_backend_without_children(self):
        be = Scripted([call(), "vẫn chạy"])
        be.max_message_chars = 15000
        ag = Agent(be, Workspace(str(self.root)), retry_wait=0)
        self.assertEqual(ag.ask("q"), "vẫn chạy")
        self.assertIn("[[RESULT agent ERROR]]", be.sent[1])
        self.assertIn("Backend này không hỗ trợ subagent.", be.sent[1])
        with self.assertRaises(BackendError):
            Backend().spawn_child()

    def test_child_shares_workspace_skills_and_memory(self):
        parent_ws = Workspace(str(self.root))
        child = Child([tool("remember", text="x"), "ok"])
        parent = Parent([call(), "ok"], [child])
        ag = Agent(parent, parent_ws, memory_text=lambda: "ghi nhớ X", env_facts=["fact Y"], retry_wait=0,
                   remember_fn=lambda t: t)
        ag.ask("q")
        self.assertIn("ghi nhớ X", child.sent[0])
        self.assertIn("fact Y", child.sent[0])
        self.assertIn("Phiên này không có bộ nhớ dự án.", child.sent[1])   # no remember in a child


class Rec:
    def __init__(self):
        self.calls = []

    def status(self, t): self.calls.append(("status", t))
    def tool(self, n, l): self.calls.append(("tool", n, l))
    def tool_result(self, n, ok, s): self.calls.append(("tool_result", n, ok, s))
    def tasks(self, t): self.calls.append(("tasks", t))
    def confirm(self, kind, title, detail):
        self.calls.append(("confirm", kind, title, detail))
        return False, "không"
    def clear_status(self): self.calls.append(("clear_status",))
    def future_method(self, x): return ("future", x)


class PrefixedUITest(unittest.TestCase):
    def test_forwards_everything_with_prefix(self):
        rec = Rec()
        ui = PrefixedUI(rec, "[agent: d] ")
        ui.status("a")
        ui.tool("read_file", "x.c")
        ui.tool_result("read_file", True, "3 dòng")
        ui.tasks("☐ 1 việc")
        ui.clear_status()
        self.assertEqual(ui.confirm("edit", "Sửa x", "diff"), (False, "không"))
        self.assertEqual(ui.future_method(5), ("future", 5))
        self.assertEqual(rec.calls, [
            ("status", "[agent: d] a"), ("tool", "read_file", "[agent: d] x.c"),
            ("tool_result", "read_file", True, "[agent: d] 3 dòng"), ("tasks", "☐ 1 việc"),
            ("clear_status",), ("confirm", "edit", "[agent: d] Sửa x", "diff")])

    def test_wraps_terminal_and_null_ui(self):
        out = io.StringIO()
        ui = PrefixedUI(TerminalUI(out=out, auto_yes=True), "[agent: d] ")
        ui.status("hello")
        self.assertIn("[agent: d] hello", out.getvalue())
        self.assertEqual(PrefixedUI(NullUI(), "p ").confirm("edit", "t", "d"), (True, ""))


if __name__ == "__main__":
    unittest.main()
