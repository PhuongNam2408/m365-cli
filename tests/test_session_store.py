"""Task S1: SessionStore, project memory, on_turn hook and remember tool."""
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
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from m365_cli.agent import Agent
from m365_cli.backends.base import Backend
from m365_cli.session import SessionStore
from m365_cli.tools import Workspace


class Scripted(Backend):
    def __init__(self, replies):
        self.replies = list(replies)
        self.sent = []

    def new_chat(self):
        pass

    def send(self, text, progress=None):
        self.sent.append(text)
        return self.replies.pop(0)


class StoreBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.project = self.root / "proj"
        self.project.mkdir()
        self.store = SessionStore(self.root / "store", self.project)


class StoreTest(StoreBase):
    def test_ensure_creates_layout(self):
        self.store.ensure()
        m = self.root / "store"
        self.assertEqual(self.store.memory_dir, m)
        self.assertTrue((m / "project.json").is_file())
        self.assertFalse((m / "README.md").exists())
        self.assertFalse((m / ".gitignore").exists())
        for d in ("plans", "specs", "skills", "sessions"):
            self.assertTrue((m / d).is_dir(), d)
        (m / "project.json").write_text(json.dumps({"path": str(self.project), "created": "x"}), encoding="utf-8")
        self.store.ensure()      # idempotent; the project folder is never touched
        self.assertEqual(list(self.project.iterdir()), [])

    def test_new_session_and_list_order(self):
        self.store.ensure()
        import datetime as dt
        base = dt.datetime(2026, 12, 6, 10, 0, 0)
        stamps = [base, base, base, base + dt.timedelta(seconds=5)]
        with mock.patch("m365_cli.session._now", side_effect=stamps * 3):
            infos = [self.store.new_session(f"t{i}") for i in range(4)]
        ids = [i.id for i in infos]
        self.assertEqual(ids, ["20261206-100000", "20261206-100000-2", "20261206-100000-3", "20261206-100005"])
        self.assertEqual(len(set(ids)), 4)
        listed = [s.id for s in self.store.list_sessions()]
        self.assertEqual(listed[0], "20261206-100005")
        self.assertEqual(listed, sorted(ids, key=lambda x: (x.split("-")[0], x.split("-")[1], int(x.split("-")[2]) if len(x.split("-")) > 2 else 1), reverse=True))
        self.assertEqual(len(self.store.list_sessions(limit=2)), 2)
        self.assertEqual(self.store.load(ids[1]).title, "t1")
        self.assertEqual(self.store.load(ids[1]).status, "active")

    def test_append_turn_and_exchange_flushed(self):
        info = self.store.new_session("x")
        self.store.append_turn(info, "gửi 1", "nhận 1", 1.5)
        lines = (info.dir / "turns.jsonl").read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(lines), 1)
        rec = json.loads(lines[0])
        self.assertEqual((rec["sent"], rec["reply"], rec["secs"]), ("gửi 1", "nhận 1", 1.5))
        self.store.append_turn(info, "gửi 2", "nhận 2", 2.0)
        self.assertEqual(len((info.dir / "turns.jsonl").read_text(encoding="utf-8").splitlines()), 2)
        self.store.append_exchange(info, "câu hỏi", "trả lời", 3, 4.2, ["read_file"])
        t = (info.dir / "transcript.md").read_text(encoding="utf-8")
        self.assertIn("## Bạn (", t)
        self.assertIn("câu hỏi", t)
        self.assertIn("## Copilot (", t)
        self.assertIn("3 lượt", t)
        self.assertIn("trả lời", t)
        self.assertIn("read_file", t)
        self.store.append_exchange(info, "hai", "ba", 1, 1.0, [])
        self.assertEqual((info.dir / "transcript.md").read_text(encoding="utf-8").count("## Bạn ("), 2)
        self.store.save(info)
        self.assertEqual(json.loads((info.dir / "session.json").read_text(encoding="utf-8"))["id"], info.id)

    def test_large_exchange(self):
        info = self.store.new_session()
        user, ans = "ư" * 60000, "ế" * 40000
        self.store.append_turn(info, user, ans, 0.1)
        self.store.append_exchange(info, user, ans, 1, 0.1, [])
        rec = json.loads((info.dir / "turns.jsonl").read_text(encoding="utf-8").splitlines()[0])
        self.assertEqual(rec["sent"], user)
        self.assertEqual(rec["reply"], ans)
        t = (info.dir / "transcript.md").read_text(encoding="utf-8")
        self.assertIn(user, t)
        self.assertIn(ans, t)

    def test_crash_detection(self):
        info = self.store.new_session("a")
        self.store.save(info)
        done = self.store.new_session("b")
        done.status = "closed"
        self.store.save(done)
        store2 = SessionStore(self.root / "store", self.project)
        crashed = store2.mark_crashed_sessions()
        self.assertEqual(crashed, [info.id])
        self.assertEqual(store2.load(info.id).status, "crashed")
        self.assertEqual(store2.load(done.id).status, "closed")
        self.assertEqual(store2.mark_crashed_sessions(), [])

    def test_pid_roundtrip_and_old_files_without_pid(self):
        info = self.store.new_session()
        self.assertEqual(info.pid, 0)
        info.pid = 4321
        self.store.save(info)
        self.assertEqual(self.store.load(info.id).pid, 4321)
        data = json.loads((info.dir / "session.json").read_text(encoding="utf-8"))
        del data["pid"]
        (info.dir / "session.json").write_text(json.dumps(data), encoding="utf-8")
        self.assertEqual(self.store.load(info.id).pid, 0)

    def test_crash_detection_skips_sessions_live_in_another_process(self):
        import subprocess
        live = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        self.addCleanup(live.wait)
        self.addCleanup(live.kill)
        dead = subprocess.Popen([sys.executable, "-c", "pass"])
        dead.wait()
        a = self.store.new_session("sống ở tiến trình khác")
        a.pid = live.pid
        self.store.save(a)
        b = self.store.new_session("tiến trình đã chết")
        b.pid = dead.pid
        self.store.save(b)
        c = self.store.new_session("của chính tiến trình này")
        c.pid = os.getpid()
        self.store.save(c)
        d = self.store.new_session("không có pid")
        self.store.save(d)
        crashed = SessionStore(self.root / "store", self.project).mark_crashed_sessions()
        self.assertEqual(sorted(crashed), sorted([b.id, c.id, d.id]))
        self.assertEqual(self.store.load(a.id).status, "active")

    def test_pid_alive(self):
        from m365_cli.session import pid_alive
        self.assertTrue(pid_alive(os.getpid()))
        self.assertFalse(pid_alive(0))
        self.assertFalse(pid_alive(-5))

    def test_handoff(self):
        info = self.store.new_session()
        self.store.write_handoff(info, "tóm tắt tiếng Việt")
        self.assertEqual((info.dir / "handoff.md").read_text(encoding="utf-8"), "tóm tắt tiếng Việt")
        self.assertTrue(info.last_handoff)

    def test_memory_remember_forget_and_cap(self):
        self.store.ensure()
        self.assertEqual(self.store.read_memory(), "")
        for i in range(300):
            self.store.remember(f"{i:03d} " + "x" * 46)
        text = self.store.read_memory(4000)
        self.assertLessEqual(len(text), 4000)
        self.assertTrue(text.startswith("(… đã bỏ "))
        self.assertIn("dòng cũ hơn)", text.split("\n", 1)[0])
        self.assertIn("299 ", text)
        self.assertNotIn("000 x", text)
        line = self.store.remember("Dùng UART2 cho modem – tiếng Việt")
        import re
        self.assertRegex(line, r"^- \[\d{4}-\d{2}-\d{2}\] Dùng UART2 cho modem – tiếng Việt$")
        self.store.remember("có abc ở đây")
        self.store.remember("không khớp")
        n = self.store.forget("abc")
        self.assertEqual(n, 1)
        mem = (self.store.memory_dir / "MEMORY.md").read_text(encoding="utf-8")
        self.assertNotIn("abc", mem)
        self.assertIn("không khớp", mem)
        self.assertIn("Dùng UART2 cho modem – tiếng Việt", mem)
        self.assertEqual(self.store.forget("zzzzqq"), 0)

    def test_project_config(self):
        self.store.ensure()
        self.assertEqual(self.store.load_project_config(), {})
        self.assertEqual(self.store.config_warning, "")
        cfg = self.store.memory_dir / "config.json"
        cfg.write_text('{"docs": ["a"], "model": "x"}', encoding="utf-8")
        self.assertEqual(self.store.load_project_config(), {"docs": ["a"], "model": "x"})
        cfg.write_text("{không phải json", encoding="utf-8")
        self.assertEqual(self.store.load_project_config(), {})
        self.assertIn("config.json", self.store.config_warning)


class AgentHookTest(StoreBase):
    def agent(self, replies, **kw):
        self.be = Scripted(replies)
        kw.setdefault("retry_wait", 0)
        return Agent(self.be, Workspace(str(self.root), shell="bash"), **kw)

    def test_agent_turn_hook_and_memory_section(self):
        calls = []
        a = self.agent(["[[TOOL list_dir]]\npath: .\n[[END]]", "xong"],
                       on_turn=lambda s, r, t: calls.append((s, r, t)),
                       memory_text=lambda: "- [2026-12-06] Dùng UART2")
        self.assertEqual(a.ask("hi"), "xong")
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0][0], self.be.sent[0])
        self.assertEqual(calls[0][1], "[[TOOL list_dir]]\npath: .\n[[END]]")
        self.assertEqual(calls[1][0], self.be.sent[1])
        self.assertEqual(calls[1][1], "xong")
        self.assertIsInstance(calls[0][2], float)
        self.assertIn("BỘ NHỚ DỰ ÁN (MEMORY.md):\n- [2026-12-06] Dùng UART2", self.be.sent[0])
        self.assertNotIn("BỘ NHỚ DỰ ÁN", self.be.sent[1])
        b = self.agent(["ok"], memory_text=lambda: "")
        b.ask("hi")
        self.assertNotIn("BỘ NHỚ DỰ ÁN", self.be.sent[0])
        c = self.agent(["ok"])
        c.ask("hi")
        self.assertNotIn("BỘ NHỚ DỰ ÁN", self.be.sent[0])

    def test_memory_section_capped(self):
        a = self.agent(["ok"], memory_text=lambda: "m" * 4000)
        a.ask("hi")
        self.assertLess(len(self.be.sent[0]), self.be.max_message_chars)

    def test_remember_tool(self):
        got = []

        def rem(text):
            got.append(text)
            return "- [2026-12-06] " + text
        a = self.agent(["[[TOOL remember]]\ntext: Dùng UART2 cho modem\n[[END]]", "đã nhớ"], remember_fn=rem)
        self.assertEqual(a.ask("nhớ giúp"), "đã nhớ")
        self.assertEqual(got, ["Dùng UART2 cho modem"])
        self.assertIn("[[RESULT remember OK]]", self.be.sent[1])
        self.assertIn("- [2026-12-06] Dùng UART2 cho modem", self.be.sent[1])

    def test_remember_tool_without_store(self):
        a = self.agent(["[[TOOL remember]]\ntext: x\n[[END]]", "ok"])
        a.ask("nhớ")
        self.assertIn("ERROR", self.be.sent[1])
        self.assertIn("Phiên này không có bộ nhớ dự án.", self.be.sent[1])

    def test_remember_tool_missing_text(self):
        a = self.agent(["[[TOOL remember]]\n[[END]]", "ok"], remember_fn=lambda t: t)
        a.ask("nhớ")
        self.assertIn("ERROR", self.be.sent[1])


if __name__ == "__main__":
    unittest.main()
