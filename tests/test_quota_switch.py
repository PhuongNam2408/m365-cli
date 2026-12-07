"""R10: a quota notice switches the model inside the same chat when it can, keeping the conversation."""
from __future__ import annotations
try:  # M365_HOME -> temp dir, before any m365_cli import (dotted and discover runs)
    from tests import _isolate  # noqa: F401
except ImportError:
    import _isolate  # noqa: F401

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from m365_cli.agent import Agent, NullUI
from m365_cli.backends.base import Backend, ModelLimitError
from m365_cli.backends.fake import FakeBackend
from m365_cli.tools import Workspace

SHELL = "bash"


class Stub(Backend):
    """Raises the scripted exception instance when it is next in `script`; otherwise answers 'ok'."""
    current_model = "GPT-6"

    def __init__(self, script, switch=None):
        self.script = list(script)       # one item per send(): an exception instance or a reply string
        self.switch = switch             # what switch_model_in_chat() returns
        self.sent = []
        self.chats = 0
        self.switch_calls = 0
        self.next_calls = 0

    def new_chat(self):
        self.chats += 1

    def send(self, text, progress=None):
        self.sent.append(text)
        r = self.script.pop(0) if self.script else "ok"
        if isinstance(r, BaseException):
            raise r
        return r

    def switch_model_in_chat(self):
        self.switch_calls += 1
        return self.switch

    def use_next_model(self):
        self.next_calls += 1
        return "Sonnet 5.5"


class Rec(NullUI):
    def __init__(self):
        self.lines = []

    def status(self, text):
        self.lines.append(text)


class QuotaSwitchTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def agent(self, be, **kw):
        self.ui = Rec()
        kw.setdefault("retry_wait", 0)
        return Agent(be, Workspace(self.tmp.name, shell=SHELL), ui=self.ui, **kw)

    def test_switch_in_same_chat_resends_without_preamble(self):
        be = Stub([ModelLimitError("Model đã hết lượt: x"), "xong"], switch="Sonnet 5.5")
        a = self.agent(be)
        self.assertEqual(a.ask("làm việc A"), "xong")
        self.assertEqual(len(be.sent), 2)
        self.assertEqual(be.sent[0], be.sent[1])             # the same message, once more
        self.assertEqual(be.chats, 0)                         # no new chat
        self.assertEqual(be.next_calls, 0)
        self.assertEqual(be.sent[0].count("làm việc A"), 1)   # one preamble only
        self.assertTrue(any("ngay trong cuộc chat này" in s and "Sonnet 5.5" in s for s in self.ui.lines), self.ui.lines)

    def test_auto_switched_notice_continues_in_same_chat(self):
        err = ModelLimitError("Model đã hết lượt: x")
        err.auto_switched = True
        be = Stub([err, "xong"], switch=None)
        a = self.agent(be)
        self.assertEqual(a.ask("làm việc A"), "xong")
        self.assertEqual(len(be.sent), 2)
        self.assertEqual(be.sent[0], be.sent[1])
        self.assertEqual(be.chats, 0)
        self.assertEqual(be.next_calls, 0)
        self.assertEqual(be.current_model, "Auto")
        self.assertTrue(any("Copilot đã tự chuyển" in s for s in self.ui.lines), self.ui.lines)

    def test_blocking_notice_falls_back_to_new_chat(self):
        be = Stub([ModelLimitError("Model đã hết lượt: x"), "xong"], switch=None)
        a = self.agent(be)
        self.assertEqual(a.ask("làm việc A"), "xong")
        self.assertEqual(be.next_calls, 1)
        self.assertEqual(be.chats, 1)
        self.assertEqual(len(be.sent), 2)
        self.assertIn("tự động", be.sent[1])                   # automatic handoff summary + preamble again
        self.assertTrue(any("mở chat mới" in s for s in self.ui.lines), self.ui.lines)

    def test_error_defaults(self):
        self.assertFalse(ModelLimitError("x").auto_switched)
        self.assertIsNone(Backend().switch_model_in_chat())
        self.assertIs(FakeBackend.switch_model_in_chat, Backend.switch_model_in_chat)   # keeps today's behaviour

    def test_switch_cap(self):
        be = Stub([ModelLimitError("x")] * 10, switch="Sonnet 5.5")
        a = self.agent(be)
        with self.assertRaises(ModelLimitError):
            a.ask("hi")
        self.assertEqual(be.switch_calls, 3)
        self.assertEqual(len(be.sent), 4)

    def test_leading_parts_not_resent(self):
        be = Stub(["a1", ModelLimitError("x"), "a2", "xong"], switch="Sonnet 5.5")
        a = self.agent(be)
        a._plan = lambda request, build, recap="": (["P1", "P2"], "P3")
        self.assertEqual(a.ask("dài"), "xong")
        self.assertEqual(be.sent, ["P1", "P2", "P2", "P3"])
        self.assertEqual(be.chats, 0)


if __name__ == "__main__":
    unittest.main()
