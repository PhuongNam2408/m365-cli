"""Task K2: task list, todo tool, /tasks and /plan."""
from __future__ import annotations
try:  # M365_HOME -> temp dir, before any m365_cli import (dotted and discover runs)
    from tests import _isolate  # noqa: F401
except ImportError:
    import _isolate  # noqa: F401

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from m365_cli.agent import Agent
from m365_cli.tasks import TaskList
from m365_cli.tools import Workspace
from tests.test_session_repl import FakeBackend, ReplBase
from tests.test_session_store import Scripted
from tests.test_skills import tool


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.path = self.root / "store" / "tasks.json"


class ListTest(Base):
    def test_add_start_done_render(self):
        tl = TaskList(self.path)
        self.assertEqual(tl.render(), "(chưa có việc nào)")
        a, b, c = tl.add("viết test"), tl.add("cài đặt", note="nhỏ thôi"), tl.add("chạy thử")
        self.assertEqual((a.id, b.id, c.id), ("1", "2", "3"))
        tl.set_status("1", "completed")
        tl.set_status("2", "in_progress")
        tl.set_status("3", "blocked")
        tl.add("còn lại")
        self.assertEqual(tl.render(), "☑ 1 viết test\n▶ 2 cài đặt — nhỏ thôi\n✖ 3 chạy thử\n☐ 4 còn lại\n1/4 xong")
        tl.update("4", title="mới", note="ghi chú")
        self.assertEqual(tl.items()[3].title, "mới")
        self.assertEqual(tl.clear(done_only=True), 1)
        self.assertEqual([t.id for t in tl.items()], ["2", "3", "4"])
        self.assertEqual(tl.clear(), 3)
        self.assertEqual(tl.items(), [])

    def test_persist_and_reload(self):
        tl = TaskList(self.path)
        tl.add("một", note="n")
        tl.add("hai")
        tl.set_status("2", "in_progress")
        again = TaskList(self.path)
        self.assertEqual(again.render(), tl.render())
        self.assertEqual(again.add("ba").id, "3")
        self.assertEqual(json.loads(self.path.read_text(encoding="utf-8"))["tasks"][1]["status"], "in_progress")
        self.assertFalse(list(self.path.parent.glob("*.tmp")))

    def test_corrupt_file_recovered(self):
        self.path.parent.mkdir(parents=True)
        for bad in ("{không phải json", '{"tasks": [{"id": "1"}]}', '{"tasks": [{"id":"1","title":"x","status":"lạ"}]}'):
            self.path.write_text(bad, encoding="utf-8")
            tl = TaskList(self.path)
            self.assertEqual(tl.items(), [])
            warn = tl.take_warning()
            self.assertIn("tasks.json.bak", warn)
            self.assertEqual(tl.take_warning(), "")          # only once
            self.assertEqual((self.path.parent / "tasks.json.bak").read_text(encoding="utf-8"), bad)
            self.assertFalse(self.path.exists())
            tl.add("việc mới")                               # usable afterwards
            self.assertEqual(TaskList(self.path).render(), "☐ 1 việc mới\n0/1 xong")
            self.path.unlink()
            (self.path.parent / "tasks.json.bak").unlink()    # an existing .bak is never overwritten (test_abnormal_files)

    def test_status_validation_error(self):
        tl = TaskList(self.path)
        tl.add("x")
        with self.assertRaises(ValueError):
            tl.set_status("1", "xong")
        with self.assertRaises(ValueError):
            tl.set_status("9", "completed")
        with self.assertRaises(ValueError):
            tl.add("   ")
        self.assertEqual(tl.items()[0].status, "pending")


class AgentTest(Base):
    def agent(self, replies, tasks):
        be = Scripted(replies)
        be.max_message_chars = 15000
        ui = RecUI()
        (self.root / "proj").mkdir(exist_ok=True)
        return Agent(be, Workspace(str(self.root / "proj"), store=self.root / "store"), ui, tasks=tasks,
                     retry_wait=0), be, ui

    def test_todo_tool_via_agent(self):
        tl = TaskList(self.path)
        ag, be, ui = self.agent([tool("todo", action="add", title="đọc code") + "\n" + tool("todo", action="start", id=1),
                                 tool("todo", action="done", id=1) + "\n" + tool("todo", action="list"), "xong"], tl)
        self.assertEqual(ag.ask("làm"), "xong")
        self.assertIn("[[TOOL todo]]", be.sent[0])
        self.assertIn("m365:plans/", be.sent[0])
        self.assertIn("▶ 1 đọc code", be.sent[1])
        self.assertIn("☑ 1 đọc code\n1/1 xong", be.sent[2])
        self.assertEqual(tl.items()[0].status, "completed")
        self.assertTrue(any("☑ 1 đọc code" in t for t in ui.tasks_shown))

    def test_bulk_add_from_content(self):
        tl = TaskList(self.path)
        reply = "```\n[[TOOL todo]]\naction: add\n[[CONTENT]]\nbước A\n\n  bước B  \nbước C\n[[END]]\n```"
        ag, be, _ = self.agent([reply, "ok"], tl)
        ag.ask("q")
        self.assertEqual([t.title for t in tl.items()], ["bước A", "bước B", "bước C"])
        self.assertIn("☐ 3 bước C", be.sent[1])

    def test_errors_are_results(self):
        tl = TaskList(self.path)
        ag, be, _ = self.agent([tool("todo", action="done", id=7) + "\n" + tool("todo", action="bay") + "\n"
                                + tool("todo", action="add"), "ok"], tl)
        ag.ask("q")
        self.assertEqual(be.sent[1].count("[[RESULT todo ERROR]]"), 3)

    def test_absent_tasklist_no_section_and_error(self):
        ag, be, _ = self.agent([tool("todo", action="list"), "ok"], None)
        ag.ask("q")
        self.assertNotIn("[[TOOL todo]]", be.sent[0])
        self.assertNotIn("{tasks}", be.sent[0])
        self.assertIn("[[RESULT todo ERROR]]", be.sent[1])

    def test_corrupt_warning_shown_once(self):
        self.path.parent.mkdir(parents=True)
        self.path.write_text("xx", encoding="utf-8")
        ag, be, ui = self.agent([tool("todo", action="list") + "\n" + tool("todo", action="add", title="a"), "ok"],
                                TaskList(self.path))
        ag.ask("q")
        self.assertEqual(len([s for s in ui.statuses if "tasks.json.bak" in s]), 1)


class RecUI:
    def __init__(self):
        self.tasks_shown, self.statuses = [], []

    def progress(self, p): pass
    def prose(self, text): pass
    def tool(self, name, label): pass
    def tool_result(self, name, ok, summary): pass
    def confirm(self, kind, title, detail): return True, ""
    def status(self, text): self.statuses.append(text)
    def tasks(self, text): self.tasks_shown.append(text)


class ReplTest(ReplBase):
    def test_plan_command_shows_latest(self):
        plans = self.store_dir() / "plans"
        plans.mkdir(parents=True)
        old, new = plans / "a-old.md", plans / "b-new.md"
        old.write_text("CŨ\n", encoding="utf-8")
        new.write_text("\n".join(f"dòng {i}" for i in range(1, 60)), encoding="utf-8")
        os.utime(old, (1000, 1000))
        os.utime(new, (2000, 2000))
        rc, _ = self.run_cli(["/plan"], FakeBackend(["x"]))
        self.assertEqual(rc, 0)
        self.assertIn("b-new.md", self.out)
        self.assertIn("dòng 40", self.out)
        self.assertNotIn("dòng 41", self.out)
        self.assertNotIn("CŨ", self.out)

    def test_plan_command_without_plans(self):
        rc, _ = self.run_cli(["/plan"], FakeBackend(["x"]))
        self.assertIn("chưa có plan", self.out)

    def test_tasks_command_and_todo_in_session(self):
        reply = tool("todo", action="add", title="việc một")
        rc, be = self.run_cli(["làm đi", "/tasks"], FakeBackend([reply, "xong"]))
        self.assertIn("[[TOOL todo]]", be.sent[0])
        self.assertIn("☐ 1 việc một", self.out.split("xong", 1)[-1])
        self.assertTrue((self.store_dir() / "tasks.json").exists())
        self.assertFalse((self.work / "copilot_memory").exists())


if __name__ == "__main__":
    unittest.main()
