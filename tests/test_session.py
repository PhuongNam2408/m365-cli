"""Task 4: retry on Copilot error replies, automatic/manual session handoff (/compact)."""
try:  # M365_HOME -> temp dir, before any m365_cli import (dotted and discover runs)
    from tests import _isolate  # noqa: F401
except ImportError:
    import _isolate  # noqa: F401
import io
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from m365_cli import main as cli_main
from m365_cli.agent import Agent
from m365_cli.backends.base import Backend, BackendError, ModelLimitError
from m365_cli.protocol import HANDOFF_INTRO, HANDOFF_PROMPT, SYSTEM_PROMPT
from m365_cli.tools import Workspace
from m365_cli.ui import TerminalUI

SHELL = "bash"
ERR = "Something went wrong. Please try again."
READ = "[[TOOL list_dir]]\npath: .\n[[END]]"


class Scripted(Backend):
    def __init__(self, replies):
        self.replies = list(replies)
        self.sent = []
        self.chats = 0
        self.log = []   # ("send"|"new", text)

    def new_chat(self):
        self.chats += 1
        self.log.append(("new", ""))

    def send(self, text, progress=None):
        self.sent.append(text)
        self.log.append(("send", text))
        r = self.replies.pop(0)
        if isinstance(r, Exception):
            raise r
        return r


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def agent(self, replies, **kw):
        self.be = Scripted(replies)
        kw.setdefault("retry_wait", 0)
        return Agent(self.be, Workspace(str(self.root), shell=SHELL), **kw)


class RetryTest(Base):
    def test_retry_once_then_success(self):
        a = self.agent([ERR, "xong"])
        self.assertEqual(a.ask("hi"), "xong")
        self.assertEqual(len(self.be.sent), 2)
        self.assertEqual(self.be.sent[0], self.be.sent[1])

    def test_retry_twice_raises(self):
        a = self.agent([ERR, ERR])
        with self.assertRaises(BackendError) as cm:
            a.ask("hi")
        self.assertIn("Copilot báo lỗi", str(cm.exception))
        self.assertIn("Something went wrong", str(cm.exception))

    def test_reply_mentioning_error_with_tools_is_not_error(self):
        a = self.agent(["Lỗi 'Something went wrong' xuất hiện.\n" + READ, "xong"])
        self.assertEqual(a.ask("hi"), "xong")
        self.assertEqual(len(self.be.sent), 2)
        self.assertFalse(a.is_error_reply("tôi thấy Something went wrong\n[[TOOL x]]"))
        self.assertTrue(a.is_error_reply("TOO MANY REQUESTS"))
        self.assertFalse(a.is_error_reply("bình thường"))

    def test_custom_patterns(self):
        a = self.agent(["boom", "ok"], error_patterns=["BOOM"])
        self.assertEqual(a.ask("x"), "ok")
        self.assertEqual(len(self.be.sent), 2)


class ErrorHeuristicTest(Base):
    def test_long_answer_with_patterns_is_not_error(self):
        a = self.agent(["x"])
        long = "Rất tiếc, tài liệu không có thông tin này. " + "Giải thích về too many requests. " * 20
        self.assertGreater(len(long), 300)
        self.assertFalse(a.is_error_reply(long))
        self.assertTrue(a.is_error_reply("Rất tiếc, đã xảy ra lỗi. Vui lòng thử lại sau."))
        self.assertTrue(a.is_error_reply("  \n"))
        self.assertFalse(a.is_error_reply("Rất tiếc, tài liệu không có thông tin này."))
        self.assertTrue(a.is_error_reply("Rất tiếc, tôi không thể phản hồi lúc này."))
        a2 = self.agent([long])
        self.assertEqual(a2.ask("hi"), long.strip())
        self.assertEqual(len(self.be.sent), 1)


class CompactTest(Base):
    def test_compact_before_start_sends_nothing(self):
        a = self.agent([])
        self.assertIn("Chưa có gì", a.compact())
        self.assertEqual((self.be.sent, self.be.chats), ([], 0))

    def test_defusal_handles_bracket_runs(self):
        from m365_cli.agent import MAX_HANDOFF_CHARS
        clean = Agent._clean_summary
        self.assertNotIn("[[", clean("a [[[TOOL x]]\n[[END]] [[[[[b"))
        dense = clean("[" * 20000)
        self.assertNotIn("[[", dense)
        self.assertLessEqual(len(dense), MAX_HANDOFF_CHARS + 80)
        dense = clean("\n".join(["[[[[TOOL x]]]]"] * 2000))
        self.assertNotIn("[[", dense)
        self.assertLessEqual(len(dense), MAX_HANDOFF_CHARS + 80)

    def test_huge_summary_is_bounded_and_defused(self):
        big = "\n".join("[[TOOL read_file]] dòng %d" % i + " x" * 20 for i in range(1000))
        self.assertGreater(len(big), 20000)
        a = self.agent(["xong", big, "ok"])
        a.ask("một")
        a.compact()
        self.assertNotIn("[[TOOL", a.handoff)
        self.assertIn("[… đã lược bớt", a.handoff)          # the cap says where it cut
        a.ask("YÊU CẦU CUỐI")
        first = self.be.sent[-1]
        self.assertLessEqual(len(first), self.be.max_message_chars)
        self.assertTrue(first.startswith(SYSTEM_PROMPT.split("{")[0][:200]))
        self.assertTrue(first.endswith("YÊU CẦU CUỐI"))
        self.assertNotIn("[[TOOL", first.split(HANDOFF_INTRO)[1])

    def test_auto_compact_on_turn_limit(self):
        a = self.agent([READ, READ, "xong 1", "TÓM TẮT: đang làm X", "xong 2"], max_chat_turns=3)
        a.ask("việc một")
        a.ask("việc hai")
        self.assertEqual(self.be.sent[3], HANDOFF_PROMPT)
        self.assertEqual(self.be.chats, 1)
        first = self.be.sent[4]
        self.assertIn("TÓM TẮT: đang làm X", first)
        self.assertIn(SYSTEM_PROMPT.split("{")[0][:60], first)
        self.assertIn(HANDOFF_INTRO, first)
        self.assertTrue(first.endswith("việc hai"))
        self.assertEqual((a.chat_turns, a.handoff), (1, "TÓM TẮT: đang làm X"))

    def test_auto_compact_on_chars(self):
        a = self.agent(["a" * 500, "TT", "ok"], max_chat_chars=400)
        a.ask("một")
        a.ask("hai")
        self.assertEqual(self.be.sent[1], HANDOFF_PROMPT)

    def test_compact_error_uses_fallback(self):
        (self.root / "f.txt").write_text("x")
        a = self.agent(["[[TOOL write_file]]\npath: f.txt\n[[CONTENT]]\ny\n[[END]]", "xong", ERR, ERR, "ok"])
        a.ws.root  # noqa
        a.ui.confirm = lambda *x: (True, "")
        a.ask("sửa f")
        s = a.compact()
        self.assertIn("sửa f", s)
        self.assertIn("f.txt", s)
        self.assertEqual(self.be.chats, 1)
        a.ask("tiếp")
        self.assertIn("sửa f", self.be.sent[-1])
        self.assertTrue(self.be.sent[-1].endswith("tiếp"))

    def test_docs_prompt_kept_after_handoff(self):
        a = self.agent(["xong", "TT", "ok"], max_chat_turns=1)
        a._docs_prompt = lambda: "DOCS_MARK\n"
        a.ask("một")
        a.ask("hai")
        self.assertIn("DOCS_MARK", self.be.sent[2])
        self.assertLess(self.be.sent[2].index("DOCS_MARK"), self.be.sent[2].index("TT"))

    def test_new_chat_resets_counters_and_handoff(self):
        a = self.agent(["xong", "TT"])
        a.ask("một")
        a.compact()
        a.new_chat()
        self.assertEqual((a.chat_turns, a.chat_chars, a.handoff), (0, 0, ""))


class CompactCommandTest(Base):
    def test_manual_compact_command(self):
        be = Scripted(["ok", "TÓM TẮT CHAT", "ok2"])
        be.start = lambda: None
        be.close = lambda: None
        be.current_model = "x"
        buf = io.StringIO()
        with mock.patch.object(cli_main, "make_backend", lambda cfg, args: be), \
                mock.patch.object(cli_main, "APP_DIR", self.root / "app"), \
                mock.patch("builtins.input", side_effect=["/compact", "hỏi", "/compact", "tiếp", EOFError()]), \
                mock.patch.object(cli_main, "TerminalUI", lambda **kw: TerminalUI(out=buf, **kw)), \
                mock.patch.object(cli_main.signal, "signal"), redirect_stdout(buf):
            rc = cli_main.main(["-C", str(self.root), "--config", str(self.root / "none.json")])
        self.assertEqual(rc, 0)
        out = buf.getvalue()
        self.assertIn("Chưa có gì để tóm tắt", out)
        self.assertIn("TÓM TẮT CHAT", out)
        self.assertEqual(be.sent[1], HANDOFF_PROMPT)
        self.assertIn("TÓM TẮT CHAT", be.sent[2])
        self.assertEqual(be.chats, 2)   # initial + handoff


class FallbackBackend(Scripted):
    def __init__(self, replies, models):
        super().__init__(replies)
        self.models = list(models)
        self.next_calls = 0
        self.strict = False
        self.exhausted = False

    def new_chat(self):
        super().new_chat()
        self.exhausted = False

    def send(self, text, progress=None):
        if self.strict and self.exhausted:
            raise AssertionError("request sent to the exhausted chat")
        try:
            return super().send(text, progress)
        except ModelLimitError:
            self.exhausted = True
            raise

    def use_next_model(self):
        self.next_calls += 1
        return self.models.pop(0) if self.models else None


class ModelLimitTest(Base):
    def agent_fb(self, replies, models, **kw):
        self.be = FallbackBackend(replies, models)
        kw.setdefault("retry_wait", 0)
        return Agent(self.be, Workspace(str(self.root), shell=SHELL), **kw)

    def test_switches_model_and_continues(self):
        a = self.agent_fb([ModelLimitError("Model đã hết lượt: x"), "xong"], ["Sonnet 5.5"], max_steps=1)
        self.assertEqual(a.ask("làm việc A"), "xong")     # max_steps=1: the switch consumed no step
        self.assertEqual(len(a.stats[-1].turns), 1)
        self.assertEqual(self.be.next_calls, 1)
        self.assertEqual(self.be.chats, 1)                       # new chat opened by compact()
        self.assertEqual(len(self.be.sent), 2)                  # no summary request to the exhausted chat
        last = self.be.sent[-1]
        self.assertTrue(last.startswith(SYSTEM_PROMPT.split("{")[0][:60]))
        self.assertIn("làm việc A", last)
        self.assertIn(HANDOFF_INTRO.strip()[:30], last)
        self.assertIn("tự động", last)                           # automatic handoff summary

    def test_exhausted_chat_gets_no_request(self):
        a = self.agent_fb([ModelLimitError("x"), "xong"], ["Sonnet 5.5"])
        self.be.strict = True        # a send() to the exhausted chat (before new_chat) raises AssertionError
        self.assertEqual(a.ask("hi"), "xong")

    def test_no_fallback_left_propagates(self):
        a = self.agent_fb([ModelLimitError("hết")], [])
        with self.assertRaises(ModelLimitError):
            a.ask("hi")
        self.assertEqual(len(self.be.sent), 1)                  # not retried

    def test_at_most_three_switches(self):
        errs = [ModelLimitError("x")] * 8
        a = self.agent_fb(errs, ["m1", "m2", "m3", "m4"])
        with self.assertRaises(ModelLimitError):
            a.ask("hi")
        self.assertEqual(self.be.next_calls, 3)                 # the limit is checked before asking for a model

    def test_generic_error_still_retried_but_limit_is_not(self):
        a = self.agent([ERR, "ok"])
        self.assertEqual(a.ask("hi"), "ok")
        self.assertEqual(len(self.be.sent), 2)
        b = self.agent([ModelLimitError("x"), "never"])
        with self.assertRaises(ModelLimitError):
            b.ask("hi")
        self.assertEqual(len(self.be.sent), 1)


class SelectorsTest(unittest.TestCase):
    def test_error_patterns_present(self):
        import json
        sel = json.loads((Path(__file__).resolve().parents[1] / "selectors.json").read_text(encoding="utf-8"))
        self.assertIn("Something went wrong", sel["error_patterns"])
        self.assertEqual(len(sel["error_patterns"]), 12)
        self.assertNotIn("Rất tiếc", sel["error_patterns"])

    def test_notice_and_limit_keys_present(self):
        import json
        sel = json.loads((Path(__file__).resolve().parents[1] / "selectors.json").read_text(encoding="utf-8"))
        self.assertEqual(sel["notice"], ["[data-testid=lastChatMessage] [role=article]",
                                         "[role=article].fai-CopilotMessage"])
        self.assertEqual(sel["notice_content"], [".fai-CopilotMessage__content"])
        self.assertEqual(len(sel["limit_patterns"]), 12)
        self.assertIn("available again tomorrow", sel["limit_patterns"])


if __name__ == "__main__":
    unittest.main()
