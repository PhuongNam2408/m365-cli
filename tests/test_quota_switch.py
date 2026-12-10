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
from m365_cli.backends.base import Backend, ChatLeftError, ModelLimitError
from m365_cli.backends.edge import EdgeBackend
from m365_cli.backends.fake import FakeBackend
from m365_cli.tools import Workspace

SHELL = "bash"


def _auto_err():
    e = ModelLimitError("Model đã hết lượt: You've used this week's GPT 6.2 Sol access. You are now using Auto.")
    e.auto_switched = True
    return e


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
        if self.switch == "LEFT":
            raise ChatLeftError("page left the conversation")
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

    def test_switch_that_lands_in_a_new_conversation_resends_with_summary(self):
        """Copilot may open a new conversation when the model changes (ss14 on the exe, 09/12): the reply then came
        without our context, so it is dropped and the request goes again in a fresh chat with the summary."""
        be = Stub([ModelLimitError("Model đã hết lượt: x"), "ALPHA-5521", "DH-48213"], switch="GPT-6")  # first message of the chat
        keys = iter(["c1", "c2", "c3", "c3"])
        be.conversation_key = lambda: next(keys, "c3")
        a = self.agent(be)
        self.assertEqual(a.ask("Mã đơn hàng là gì?"), "DH-48213")
        self.assertEqual(len(be.sent), 3)
        self.assertEqual(be.chats, 1)                          # a fresh chat for the summary
        self.assertIn("tự động", be.sent[2])                   # automatic handoff summary + preamble again
        self.assertTrue(any("mất ngữ cảnh" in s for s in self.ui.lines), self.ui.lines)

    def test_chat_with_earlier_turns_goes_to_a_new_chat_with_summary(self):
        """A quota notice in a chat that already has turns: no in-place switch (the real Copilot drops the
        conversation), a fresh chat with the automatic summary instead."""
        be = Stub(["Đã ghi nhận.", ModelLimitError("Model đã hết lượt: x"), "DH-48213"], switch="GPT-6")
        a = self.agent(be)
        a.ask("Ghi nhớ: mã đơn hàng là DH-48213")
        self.assertEqual(a.ask("Mã đơn hàng là gì?"), "DH-48213")
        self.assertEqual((be.switch_calls, be.next_calls, be.chats), (0, 1, 1))
        self.assertIn("DH-48213", be.sent[2])                  # the summary carries the earlier turn

    def test_reopened_chat_goes_to_a_new_chat_with_summary(self):
        be = Stub([ModelLimitError("Model đã hết lượt: x"), "xong"], switch="GPT-6")
        a = self.agent(be)
        a.resume_chat()
        self.assertEqual(a.ask("tiếp tục"), "xong")
        self.assertEqual((be.switch_calls, be.next_calls, be.chats), (0, 1, 1))

    def test_auto_notice_repeated_does_not_loop_in_the_same_chat(self):
        """Work account, 10/12: the picker stayed on the used-up model, so every resend got the same notice. One
        resend in place, then the next model (Auto ends the chain) in a new chat."""
        auto = lambda: _auto_err()
        be = Stub([auto(), auto(), "xin chào"], switch=None)
        a = self.agent(be)
        self.assertEqual(a.ask("hi"), "xin chào")
        self.assertEqual((be.switch_calls, be.next_calls, be.chats, len(be.sent)), (2, 1, 1, 3))

    def test_switch_in_same_conversation_keeps_the_reply(self):
        be = Stub([ModelLimitError("Model đã hết lượt: x"), "xong"], switch="GPT-6")
        be.conversation_key = lambda: "c1"
        a = self.agent(be)
        self.assertEqual(a.ask("làm việc A"), "xong")
        self.assertEqual((len(be.sent), be.chats), (2, 0))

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

    def test_left_conversation_goes_to_new_chat_path(self):
        for auto in (False, True):
            err = ModelLimitError("Model đã hết lượt: x")
            err.auto_switched = auto
            be = Stub([err, "xong"], switch="LEFT")
            a = self.agent(be)
            self.assertEqual(a.ask("làm việc A"), "xong", auto)
            self.assertEqual(be.next_calls, 1, auto)
            self.assertEqual(be.chats, 1, auto)
            self.assertIn("tự động", be.sent[1], auto)
            self.assertNotEqual(be.current_model, "Auto", auto)
            self.assertFalse(any("giữ nguyên ngữ cảnh" in s for s in self.ui.lines), self.ui.lines)

    def test_switch_cap(self):
        be = Stub([ModelLimitError("x")] * 10, switch="Sonnet 5.5")
        a = self.agent(be)
        with self.assertRaises(ModelLimitError):
            a.ask("hi")
        self.assertEqual(be.switch_calls, 3)
        self.assertEqual(len(be.sent), 4)

    def test_limit_after_a_leading_part_restarts_all_parts_in_a_new_chat(self):
        """Part 1 is already in the chat: an in-place model switch would lose it, so all parts go again in a
        fresh chat."""
        be = Stub(["a1", ModelLimitError("x"), "a2", "a3", "xong"], switch="Sonnet 5.5")
        a = self.agent(be)
        a._plan = lambda request, build, recap="": (["P1", "P2"], "P3")
        self.assertEqual(a.ask("dài"), "xong")
        self.assertEqual(be.sent, ["P1", "P2", "P1", "P2", "P3"])
        self.assertEqual((be.switch_calls, be.chats), (0, 1))


URL0 = "https://m365.cloud.microsoft/chat"
URL1 = "https://m365.cloud.microsoft/chat/conversation/aaaa1111-2222-3333-4444-555566667777"
URL2 = "https://m365.cloud.microsoft/chat/conversation/bbbb1111-2222-3333-4444-555566667777"


class FakePage:
    """url changes to `after` on the first evaluate() (the model pick)."""
    def __init__(self, url, after):
        self.url = url
        self.after = after
        self.picked = []

    def evaluate(self, js, name=None):
        self.picked.append(name)
        self.url = self.after
        return {"ok": True, "model": name}


class EdgeSwitchTest(unittest.TestCase):
    def edge(self, url, after, chain=("Opus 5.5", "Sonnet 5.5")):
        b = EdgeBackend(url="x", profile_dir="x", headless=True, selectors_path="x", _sel={},
                        model=chain[0], fallback_models=list(chain[1:]))
        b.page = FakePage(url, after)
        b.current_model = chain[0]
        return b

    def test_left_conversation_restores_state(self):
        b = self.edge(URL1, URL2)
        with self.assertRaises(ChatLeftError):
            b.switch_model_in_chat()
        self.assertEqual((b.model, b._chain_pos, b.current_model), ("Opus 5.5", 0, "Opus 5.5"))
        self.assertEqual(b.use_next_model(), "Sonnet 5.5")      # the new-chat path can still walk the chain

    def test_id_disappearing_is_left(self):
        b = self.edge(URL1, URL0)
        with self.assertRaises(ChatLeftError):
            b.switch_model_in_chat()

    def test_no_id_to_id_is_same_chat(self):
        b = self.edge(URL0, URL1)
        self.assertEqual(b.switch_model_in_chat(), "Sonnet 5.5")
        self.assertEqual(b._chain_pos, 1)

    def test_last_in_chain_left_does_not_exhaust(self):
        b = self.edge(URL1, URL2, chain=("Opus 5.5", "Sonnet 5.5"))
        with self.assertRaises(ChatLeftError):
            b.switch_model_in_chat()
        self.assertEqual(b.use_next_model(), "Sonnet 5.5")      # still usable by the new-chat path


if __name__ == "__main__":
    unittest.main()
