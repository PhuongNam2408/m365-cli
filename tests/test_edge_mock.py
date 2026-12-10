"""End-to-end tests of the Edge backend against a local mock of the Copilot page.

Run with a Chromium-based browser available to Playwright. By default the system Edge
(channel "msedge") is used; set M365_CLI_TEST_CHANNEL=chrome or =chromium to change it.
These tests are skipped when Playwright is not installed.
"""
try:  # M365_HOME -> temp dir, before any m365_cli import (dotted and discover runs)
    from tests import _isolate  # noqa: F401
except ImportError:
    import _isolate  # noqa: F401
import functools
import http.server
import json
import os
import socketserver
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

try:
    import playwright  # noqa: F401
    HAVE_PW = True
except ImportError:
    HAVE_PW = False

from m365_cli.agent import Agent
from m365_cli.backends.base import BackendError, ModelLimitError
from m365_cli.tools import Workspace

MOCK_DIR = Path(__file__).parent / "mock_copilot"
CHANNEL = os.environ.get("M365_CLI_TEST_CHANNEL", "msedge")


class _Quiet(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *a):
        pass


def serve():
    handler = functools.partial(_Quiet, directory=str(MOCK_DIR))
    httpd = socketserver.TCPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return httpd


@unittest.skipUnless(HAVE_PW, "playwright not installed")
class EdgeMockTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.httpd = serve()
        cls.url = f"http://127.0.0.1:{cls.httpd.server_address[1]}/index.html"

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()          # the listening socket

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.backends = []

    def tearDown(self):
        for b in self.backends:
            b.close()
        self.tmp.cleanup()

    def backend(self, mock: str = "{}", model: str = "", timeout: int = 30, fallback_models=None, pre: str = "", verify: float = 10.0,
                debug_dir=None, hard_cap=None):
        """mock: JS object literal merged into window.MOCK (may contain a brain function)."""
        from m365_cli.backends.edge import EdgeBackend
        b = EdgeBackend(url=self.url, profile_dir=str(Path(self.tmp.name) / f"profile{len(self.backends)}"),
                        headless=True, selectors_path=str(ROOT / "selectors.json"),
                        reply_timeout=timeout, reply_hard_cap=hard_cap or 3 * timeout, model=model, channel=CHANNEL, fallback_models=fallback_models, send_verify_secs=verify)
        b.debug_dir = debug_dir
        self.backends.append(b)
        b.start()
        b.ctx.add_init_script(f"window.MOCK_OVERRIDE = {mock};" + pre)
        b.new_chat()
        return b

    def mock(self, b, expr):
        return b.page.evaluate(f"() => {expr}")

    # ------------------------------------------------------------------ model
    def test_select_model_in_submenu(self):
        b = self.backend(model="Opus 5.5")
        self.assertEqual(b.current_model, "Opus 5.5")
        self.assertEqual(self.mock(b, "document.querySelectorAll('[role=menu]').length"), 0)

    def test_switch_model_and_unknown_model(self):
        b = self.backend(model="Opus 5.5")
        self.assertEqual(b.set_model("GPT-6"), "GPT-6")
        self.assertEqual(b.set_model("auto"), "Auto")
        with self.assertRaises(BackendError) as cm:
            b.set_model("Gemini 9")
        self.assertIn("Opus 5.5", str(cm.exception))   # lists what is available
        self.assertEqual(self.mock(b, "document.querySelectorAll('[role=menu]').length"), 0)

    def test_model_reselected_on_new_chat(self):
        b = self.backend(model="Sonnet 5.5")
        b.new_chat()   # page reload resets the picker to Auto, like the real site
        self.assertEqual(b.current_model, "Sonnet 5.5")

    def test_disabled_model_falls_back_in_new_chat(self):
        b = self.backend(model="Opus 5.5", fallback_models=["Sonnet 5.5"], pre='window.mockDisabled = ["Opus 5.5"];')
        self.assertEqual(b.current_model, "Sonnet 5.5")
        self.assertIn("disabled", b.model_warning)
        self.assertIn("Opus 5.5", b.model_warning)
        self.assertIn("Sonnet 5.5", b.model_warning)
        self.assertEqual(self.mock(b, "document.querySelectorAll('[role=menu]').length"), 0)

    def test_failed_first_model_walks_fallbacks(self):
        b = self.backend(model="Opus 5.5", fallback_models=["Sonnet 5.5"], pre='window.mockIgnoreClick = ["Opus 5.5"];')
        self.assertEqual(b.current_model, "Sonnet 5.5")
        self.assertIn("Opus 5.5", b.model_warning)
        self.assertIn("không chọn được", b.model_warning)
        self.assertNotIn("(disabled)", b.model_warning)

    def test_disabled_model_without_fallback_uses_default(self):
        b = self.backend(model="Opus 5.5", pre='window.mockDisabled = ["Opus 5.5"];')
        self.assertEqual(b.current_model, "Auto")                # Auto ends every chain
        self.assertIn("Opus 5.5", b.model_warning)

    def test_use_next_model_walks_chain(self):
        b = self.backend(model="Opus 5.5", fallback_models=["Sonnet 5.5", "GPT-6"])
        self.assertEqual(b.use_next_model(), "Sonnet 5.5")
        b.new_chat()
        self.assertEqual(b.current_model, "Sonnet 5.5")
        self.assertEqual(b.use_next_model(), "GPT-6")
        self.assertEqual(b.use_next_model(), "Auto")             # Auto ends every chain
        self.assertIsNone(b.use_next_model())

    # ------------------------------------------------------------------ busy / verified send
    BUSY_JS = ("(ms) => { const b = document.createElement('button'); b.setAttribute('aria-label', 'Stop generating');"
               " b.textContent = 'Stop'; document.getElementById('stopHost').appendChild(b);"
               " if (ms) setTimeout(() => b.remove(), ms); }")

    def test_send_waits_while_copilot_is_busy(self):
        b = self.backend(timeout=30)
        b.page.evaluate(self.BUSY_JS, 3000)
        t = time.time()
        self.assertEqual(b.send("mới"), "ECHO:\nmới")
        self.assertGreaterEqual(time.time() - t, 2.5)
        self.assertEqual(self.mock(b, "MOCK.received"), ["mới"])

    def test_busy_forever_raises(self):
        b = self.backend(timeout=1)
        b.page.evaluate(self.BUSY_JS, 0)
        t = time.time()
        with self.assertRaises(BackendError) as cm:
            b.send("x")
        self.assertIn("vẫn đang trả lời", str(cm.exception))
        self.assertLess(time.time() - t, 8)
        self.assertEqual(self.mock(b, "MOCK.received"), [])

    def test_send_ignored_once_is_retried(self):
        b = self.backend(mock="{sendIgnore: 1}", timeout=30, verify=1.5)
        self.assertEqual(b.send("một tin đủ dài để kiểm tra"), "ECHO:\nmột tin đủ dài để kiểm tra")
        self.assertEqual(self.mock(b, "MOCK.received"), ["một tin đủ dài để kiểm tra"])

    def test_send_always_ignored_raises_and_dumps(self):
        d = str(Path(self.tmp.name) / "dbg")
        b = self.backend(mock="{sendIgnore: true}", timeout=30, verify=2, debug_dir=d)
        t = time.time()
        with self.assertRaises(BackendError) as cm:
            b.send("một tin đủ dài để kiểm tra")
        self.assertIn("Không gửi được tin nhắn", str(cm.exception))
        self.assertLess(time.time() - t, 25)
        self.assertTrue(list(Path(d).glob("debug_not_sent_*.png")))

    def test_auto_ends_the_model_chain(self):
        """After the chosen models are used up, the in-chat switch selects Auto in the picker."""
        b = self.backend(model="Opus 5.5", fallback_models=["GPT-6.2 Sol"])
        self.assertEqual(b._chain[-1], "Auto")
        b._chain_pos = len(b._chain) - 2                 # GPT-6.2 Sol in use, used up
        self.assertEqual(b.switch_model_in_chat(), "Auto")
        self.assertIsNone(b.use_next_model())            # nothing after Auto

    # ------------------------------------------------------------------ notice cards
    def test_limit_notice_with_empty_markdown_placeholder(self):
        b = self.backend(timeout=60, pre='window.mockNoticeEmptyMd = true; window.mockNextNotice = "You\'ve used your '
                                         'available priority access to the Opus model for today. You can choose '
                                         'another available model or wait until tomorrow.";')
        t = time.time()
        with self.assertRaises(ModelLimitError):
            b.send("hi")
        self.assertLess(time.time() - t, 10)

    def test_repeated_identical_notice_is_recognised(self):
        n = "Something went wrong. Try again."
        b = self.backend(timeout=60, pre=f'window.mockNextNotice = "{n}";')
        self.assertEqual(b.send("hi"), n)
        b.page.evaluate(f'() => {{ window.mockNextNotice = "{n}"; }}')
        t = time.time()
        self.assertEqual(b.send("lại"), n)
        self.assertLess(time.time() - t, 8)

    def test_notice_card_is_returned_quickly(self):
        b = self.backend(timeout=60, pre='window.mockNextNotice = "Hôm nay hết hạn mức tin nhắn, thử lại sau.";')
        t = time.time()
        self.assertEqual(b.send("hi"), "Hôm nay hết hạn mức tin nhắn, thử lại sau.")
        self.assertLess(time.time() - t, 15)
        self.assertEqual(b.send("tiếp"), "ECHO:\ntiếp")   # chat continues after the notice

    def test_limit_notice_raises_model_limit_error(self):
        b = self.backend(timeout=60, pre='window.mockNextNotice = "You\'ve used your available priority access '
                                         'to the Opus model for today. You can choose another available model '
                                         'or wait until tomorrow to use the Opus model again.";')
        t = time.time()
        with self.assertRaises(ModelLimitError) as cm:
            b.send("hi")
        self.assertLess(time.time() - t, 15)
        self.assertIn("Model đã hết lượt", str(cm.exception))

    # ------------------------------------------------------------------ notice cards, new (inner) layout
    GPT_LIMIT = ("You've used today's GPT 6.2 Sol access. You are now using Auto. "
                 "GPT 6.2 Sol will be available again tomorrow.")
    OPUS_LIMIT = ("You've used your available priority access to the Opus model for today. You can choose "
                  "another available model or wait until tomorrow to use the Opus model again.")

    def _inner_notice(self, text):
        return f"window.mockInnerLayout = true; window.mockNextNotice = {json.dumps(text)};"

    def test_notice_inner_layout_gpt_limit(self):
        b = self.backend(timeout=300, pre=self._inner_notice(self.GPT_LIMIT))
        t = time.time()
        with self.assertRaises(ModelLimitError):
            b.send("hi")
        self.assertLess(time.time() - t, 15)

    SONNET_LIMIT = ("Sonnet access used for today. You're now using Auto. "
                    "You can use Sonnet again tomorrow.")

    def _assert_limit(self, text):
        b = self.backend(timeout=300, pre=self._inner_notice(text))
        t = time.time()
        with self.assertRaises(ModelLimitError):
            b.send("hi")
        self.assertLess(time.time() - t, 15)

    def test_notice_inner_layout_sonnet_limit(self):
        self._assert_limit(self.SONNET_LIMIT)

    def test_notice_inner_layout_sonnet_limit_typographic_apostrophe(self):
        self._assert_limit(self.SONNET_LIMIT.replace("'", "\u2019"))

    def test_notice_inner_layout_opus_limit(self):
        b = self.backend(timeout=300, pre=self._inner_notice(self.OPUS_LIMIT))
        t = time.time()
        with self.assertRaises(ModelLimitError):
            b.send("hi")
        self.assertLess(time.time() - t, 15)

    def test_notice_inner_layout_unknown_text_is_reply(self):
        n = "Something went wrong. Please try again."
        b = self.backend(timeout=300, pre=self._inner_notice(n))
        t = time.time()
        self.assertEqual(b.send("hi"), n)
        self.assertLess(time.time() - t, 15)

    def test_inner_layout_loading_then_markdown(self):
        b = self.backend(timeout=60, pre="window.mockInnerLayout = true; window.mockInnerLoading = true;")
        self.assertEqual(b.send("hi"), "ECHO:\nhi")

    def test_debug_dump_writes_dom_summary(self):
        d = str(Path(self.tmp.name) / "dbg")
        b = self.backend(timeout=60, debug_dir=d, pre=self._inner_notice(self.GPT_LIMIT))
        with self.assertRaises(ModelLimitError):
            b.send("hi")
        b.debug_dump("x")
        self.assertTrue(list(Path(d).glob("debug_x_*.png")))
        self.assertTrue(list(Path(d).glob("debug_x_*.txt")))
        files = list(Path(d).glob("debug_x_*.json"))
        self.assertEqual(len(files), 1)
        data = json.loads(files[0].read_text(encoding="utf-8"))
        self.assertIn("state", data)
        chain = data["dom"]["chains"][0]
        self.assertIn("GPT 6.2 Sol", chain["text"])
        self.assertTrue(any("data-testid=lastChatMessage" in c for c in chain["chain"]))
        self.assertTrue(data["dom"]["testids"])

    def test_reply_streaming_longer_than_timeout_is_not_cut(self):
        text = "x" * 60
        b = self.backend("{chunkChars: 4, chunkMs: 250, brain: () => 'x'.repeat(60)}", timeout=3)
        self.assertEqual(b.send("hi"), text)   # takes ~4 s > reply_timeout, but keeps growing

    def test_stop_visible_longer_than_timeout_keeps_waiting(self):
        b = self.backend("{thinkMs: 6000}", timeout=3)
        t = time.time()
        self.assertEqual(b.send("hi"), "ECHO:\nhi")
        self.assertGreater(time.time() - t, 5)

    def test_virtualized_list_never_returns_previous_reply(self):
        b = self.backend("{noIds: true, removeOldest: true, thinkMs: 1500}", timeout=20)
        for i in range(4):
            self.assertEqual(b.send(f"msg{i}"), f"ECHO:\nmsg{i}")

    def test_hard_cap_when_nothing_new_arrives(self):
        b = self.backend("{brain: (t) => null}", timeout=2)
        t = time.time()
        with self.assertRaises(BackendError):
            b.send("hi")
        self.assertLess(time.time() - t, 20)

    def test_long_reasoning_is_waited_for(self):
        b = self.backend("{}", timeout=3, hard_cap=30)
        self.assertEqual(b.send("a"), "ECHO:\na")
        self.mock(b, "MOCK.reasoningMs = 10000")
        notes = []
        t = time.time()
        b.reasoning_note_secs = 4
        self.assertEqual(b.send("b", progress=lambda p: p.stage == "reasoning" and notes.append(p.elapsed)), "ECHO:\nb")
        self.assertGreater(time.time() - t, 9)   # old code gave up at ~3 s of silence from the reply element
        self.assertTrue(1 <= len(notes) <= 3, notes)

    def test_no_progress_still_times_out(self):
        b = self.backend("{reasoningMs: 60000, reasoningFrozen: true}", timeout=3, hard_cap=30)
        t = time.time()
        with self.assertRaises(BackendError):
            b.send("hi")
        took = time.time() - t
        self.assertGreaterEqual(took, 2.5)
        self.assertLess(took, 12)

    def test_absolute_cap(self):
        d = tempfile.mkdtemp(dir=self.tmp.name)
        b = self.backend("{reasoningForever: true}", timeout=3, hard_cap=8, debug_dir=d)
        t = time.time()
        with self.assertRaises(BackendError):
            b.send("hi")
        took = time.time() - t
        self.assertGreaterEqual(took, 7.5)
        self.assertLess(took, 16)
        self.assertTrue(list(Path(d).glob("debug_hard_cap_*.json")))

    LIMIT = ("You've used your available priority access to the Opus model for today. You can choose another "
             "available model or wait until tomorrow to use the Opus model again.")

    def test_stale_reply_is_never_returned_and_hard_cap_is_reached(self):
        b = self.backend("{noIds: true, removeOldest: true, "
                         "brain: (t) => t.includes('msg2') ? null : 'ECHO:\\n' + t}", timeout=2)
        self.assertEqual(b.send("msg0"), "ECHO:\nmsg0")
        self.assertEqual(b.send("msg1"), "ECHO:\nmsg1")
        t = time.time()
        with self.assertRaises(BackendError):
            b.send("msg2")
        self.assertGreaterEqual(time.time() - t, 5)   # waited for the hard cap (3 x timeout), Stop stayed visible

    def test_copy_count_rise_does_not_make_old_reply_new(self):
        b = self.backend("{}", timeout=20)
        self.assertEqual(b.send("a"), "ECHO:\na")
        b.page.evaluate("""(t) => {
            window.mockNextNotice = t;
            document.getElementById('send').addEventListener('click', () => setTimeout(() => {
              const x = document.createElement('button'); x.setAttribute('data-testid', 'CopyButtonTestId');
              const list = document.getElementById('list'); list.insertBefore(x, list.firstChild);
            }, 50));
        }""", self.LIMIT)
        with self.assertRaises(ModelLimitError):
            b.send("b")

    def test_limit_text_in_a_normal_answer_is_not_an_error(self):
        b = self.backend("{brain: () => 'Giải thích: priority access to the queue là gì'}")
        self.assertIn("priority access to the", b.send("hi"))

    def test_late_copy_button_does_not_return_previous_reply(self):
        b = self.backend("{copyDelayMs: 1500}", timeout=20)
        self.assertEqual(b.send("aaa"), "ECHO:\naaa")
        self.assertEqual(b.send("bbb"), "ECHO:\nbbb")

    def test_stop_visible_while_text_is_paused_keeps_waiting(self):
        b = self.backend("{pauseMs: 5000, chunkChars: 10, brain: () => 'x'.repeat(40)}", timeout=3)
        self.assertEqual(b.send("hi"), "x" * 40)

    def test_late_copy_button_prefix_sharing_replies(self):
        # consecutive replies share a long prefix; Stop is visible while streaming; the Copy button renders late
        pre = "Kết quả kiểm tra phiên bản firmware của thiết bị đo: "
        b = self.backend("{chunkChars: 10, chunkMs: 100, copyDelayMs: 3000, "
                         "brain: (t) => '" + pre + "' + t}", timeout=30)
        self.assertEqual(b.send("bản 1"), pre + "bản 1")
        self.assertEqual(b.send("bản 2"), pre + "bản 2")

    def test_long_code_block_after_short_intro_comes_from_copy(self):
        code = "\n".join(f"line {i}" for i in range(500))
        raw = "Tạo file:\n```c\n" + code + "\n```"
        b = self.backend("{brain: () => " + json.dumps(raw) + "}", timeout=30)
        out = b.send("hi")
        self.assertEqual(out.count("line "), 500)

    def test_copy_writing_undefined_falls_back_to_the_real_reply(self):
        b = self.backend("{copyUndefined: true, brain: () => 'Câu trả lời thật của Copilot.'}", timeout=30)
        self.assertEqual(b.send("hi"), "Câu trả lời thật của Copilot.")

    def test_usable_copy_text(self):
        from m365_cli.backends.edge import usable_copy_text
        for bad in (None, "", "  ", "undefined", " null\n", "[object Object]"):
            self.assertFalse(usable_copy_text(bad), repr(bad))
        for good in ("Xin chào", "the value is undefined in JS", "null pointer"):
            self.assertTrue(usable_copy_text(good), repr(good))

    def _copy_text_case(self, raw):
        b = self.backend("{brain: () => " + json.dumps(raw) + "}", timeout=30)
        self.assertEqual(b.send("hi"), raw)   # the Copy text (markdown), not the rendered DOM text

    def test_copy_text_used_when_first_sentence_has_a_link(self):
        self._copy_text_case("Xem [tài liệu](http://example.com/a) để biết thêm chi tiết về cấu hình.")

    def test_copy_text_used_when_reply_starts_with_ordered_list(self):
        self._copy_text_case("1. mở file\n2. sửa dòng đầu\n3. lưu lại")

    def test_id_appearing_later_on_previous_reply_is_not_new(self):
        b = self.backend("{noIds: true, brain: (t) => t.includes('msg1') ? null : 'ECHO:\\n' + t}", timeout=2)
        self.assertEqual(b.send("msg0"), "ECHO:\nmsg0")
        b.page.evaluate("""() => document.getElementById('send').addEventListener('click', () => setTimeout(() => {
            const r = document.querySelectorAll('[data-testid=markdown-reply]'); r[r.length - 1].setAttribute('data-message-id', 'late');
        }, 500))""")
        with self.assertRaises(BackendError):
            b.send("msg1")

    def test_stale_state_is_dumped_as_stale(self):
        b = self.backend("{noIds: true, removeOldest: true, "
                         "brain: (t) => t.includes('msg2') ? null : 'ECHO:\\n' + t}", timeout=2)
        b.debug_dir = str(Path(self.tmp.name) / "dbg")
        b.send("msg0")
        b.send("msg1")
        with self.assertRaises(BackendError):
            b.send("msg2")
        names = [p.name for p in (Path(self.tmp.name) / "dbg").iterdir()]
        self.assertTrue(any("stale" in n for n in names), names)
        self.assertFalse(any("no_reply" in n for n in names), names)

    def test_notice_sets_auto_switched(self):
        b = self.backend(timeout=300, pre=self._inner_notice(self.GPT_LIMIT))
        with self.assertRaises(ModelLimitError) as cm:
            b.send("hi")
        self.assertTrue(cm.exception.auto_switched)

    def test_notice_without_auto_is_not_auto_switched(self):
        b = self.backend(timeout=300, pre=self._inner_notice(self.OPUS_LIMIT))
        with self.assertRaises(ModelLimitError) as cm:
            b.send("hi")
        self.assertFalse(cm.exception.auto_switched)

    def test_switch_model_in_chat_keeps_conversation(self):
        b = self.backend(model="Opus 5.5", fallback_models=["Sonnet 5.5", "GPT-6"],
                         pre='window.mockDisabled = ["Sonnet 5.5"];')
        b.send("một")
        b.send("hai")
        url = b.page.url
        before = self.mock(b, "MOCK.history.length")
        self.assertEqual(b.switch_model_in_chat(), "GPT-6")
        self.assertEqual(b.current_model, "GPT-6")
        self.assertEqual(b.page.url, url)
        self.assertEqual(self.mock(b, "MOCK.history.length"), before)
        self.assertEqual(b.send("ba"), "ECHO:\nba")

    def test_switch_model_in_chat_none_when_chain_exhausted(self):
        b = self.backend(model="Opus 5.5", fallback_models=["GPT-6"])
        b.send("một")
        b.set_model("GPT-6")
        b._chain_pos = len(b._chain) - 1                 # at the end of the chain (Auto)
        self.assertIsNone(b.switch_model_in_chat())
        self.assertEqual(b.current_model, "GPT-6")

    def test_model_chain_is_deduplicated(self):
        b = self.backend(model="Sonnet 5.5", fallback_models=["Sonnet 5.5", "GPT-6", "auto"])
        self.assertEqual(b.use_next_model(), "GPT-6")
        self.assertEqual(b.use_next_model(), "auto")              # no second Auto added
        self.assertIsNone(b.use_next_model())

    def test_fallback_that_fails_keeps_walking_chain(self):
        b = self.backend(model="Opus 5.5", fallback_models=["Gemini 9", "Sonnet 5.5"],
                         pre='window.mockDisabled = ["Opus 5.5"];')
        self.assertEqual(b.current_model, "Sonnet 5.5")
        self.assertIn("Model Opus 5.5 không dùng được", b.model_warning)
        self.assertIn("dùng Sonnet 5.5", b.model_warning)

    def test_spawn_child_tab(self):
        b = self.backend("{brain: (t) => 'PARENT:' + t}", model="Opus 5.5", fallback_models=["Sonnet 5.5"])
        self.assertEqual(b.send("một"), "PARENT:một")
        child = b.spawn_child()
        self.assertIsNot(child.page, b.page)
        self.assertIs(child.ctx, b.ctx)
        self.assertEqual(len(b.ctx.pages), 2)
        self.assertEqual(child.current_model, "Opus 5.5")
        self.assertEqual(child.send("hai"), "PARENT:hai")          # its own reply, its own chat
        self.assertEqual(child.page.evaluate("() => MOCK.received.length"), 1)
        self.assertEqual(b.page.evaluate("() => MOCK.received.length"), 1)
        self.assertEqual(b.page.evaluate("() => document.querySelectorAll('[data-testid=markdown-reply]').length"), 1)
        self.assertEqual(child.use_next_model(), "Sonnet 5.5")   # the child's switch...
        self.assertEqual(b._chain_pos, 0)                          # ...leaves the parent's position alone
        child.close()
        self.assertEqual(len(b.ctx.pages), 1)                      # only the child's tab is closed
        self.assertEqual(b.send("ba"), "PARENT:ba")                # parent still works

    # ------------------------------------------------------------------ send / receive
    def test_multiline_roundtrip(self):
        b = self.backend("{collapseWhitespace: false}")
        text = "dòng 1\n  dòng 2 có thụt lề\n[[TOOL x]]\n@mention /slash\n"
        reply = b.send(text)
        self.assertEqual(reply, "ECHO:\n" + text.strip())

    def test_paste_replaces_leftover_text(self):
        b = self.backend("{collapseWhitespace: false}")
        b.page.evaluate("() => { const e = document.querySelector('#editor'); e.innerHTML = '<p>rác cũ</p>'; }")
        self.assertEqual(b.send("mới"), "ECHO:\nmới")

    def test_long_code_block_is_complete_via_copy(self):
        brain = "(t) => '```c\\n' + Array.from({length: 500}, (_, i) => 'line ' + i).join('\\n') + '\\n```'"
        b = self.backend(f"{{brain: {brain}, chunkChars: 4000}}")
        reply = b.send("cho tôi 500 dòng")
        lines = [l for l in reply.splitlines() if l.startswith("line ")]
        self.assertEqual(len(lines), 500)        # the DOM only ever holds 30 of them
        self.assertEqual(self.mock(b, "document.querySelectorAll('[data-line-index]').length"), 30)

    def test_slow_streaming_reply_waits_until_done(self):
        b = self.backend("{chunkMs: 250, chunkChars: 20, thinkMs: 1500}")
        text = "x" * 200   # 10 chunks * 250ms + 1.5s thinking
        t = time.time()
        reply = b.send(text)
        self.assertEqual(reply, "ECHO:\n" + text)
        self.assertGreater(time.time() - t, 3.5)

    def test_progress_callback(self):
        b = self.backend("{chunkMs: 100, chunkChars: 10, thinkMs: 600}")
        seen = []
        b.send("y" * 100, progress=seen.append)
        stages = [p.stage for p in seen]
        self.assertIn("waiting", stages)
        self.assertIn("writing", stages)
        self.assertTrue(any(p.chars > 0 for p in seen))

    def test_stop_interrupts_reply(self):
        b = self.backend("{chunkMs: 200, chunkChars: 5}")
        threading.Timer(1.5, b.stop).start()
        t = time.time()
        with self.assertRaises(KeyboardInterrupt):
            b.send("z" * 400)          # would take ~16s to stream
        self.assertLess(time.time() - t, 6)
        self.assertEqual(self.mock(b, "MOCK.stopClicks"), 1)
        # the conversation still works afterwards
        self.assertEqual(b.send("tiếp"), "ECHO:\ntiếp")

    def test_timeout_when_copilot_never_answers(self):
        b = self.backend("{brain: (t) => null}", timeout=3)
        with self.assertRaises(BackendError):
            b.send("hello")

    def test_clipboard_not_touched(self):
        b = self.backend()
        b.send("abc")
        self.assertEqual(self.mock(b, "window.__ccliCap"), "ECHO:\nabc")

    # ------------------------------------------------------------------ speed
    def test_overhead_after_reply_finishes(self):
        b = self.backend("{thinkMs: 200, chunkMs: 30, chunkChars: 200}")
        overheads = []
        for i in range(5):
            b.send(f"đo tốc độ {i} " + "a" * 1000)
            overheads.append(self.mock(b, "performance.now() - MOCK.doneAt") / 1000)
        avg = sum(overheads) / len(overheads)
        print(f"\n[speed] overhead after Copilot finished: avg {avg:.2f}s, max {max(overheads):.2f}s")
        self.assertLess(avg, 1.6)

    def test_send_big_message_speed(self):
        b = self.backend("{brain: (t) => 'len=' + t.length, collapseWhitespace: false}")
        big = ("0123456789" * 10 + "\n") * 140    # ~14k chars, near max_message_chars
        t = time.time()
        reply = b.send(big)
        dt = time.time() - t
        print(f"\n[speed] 14k-char message round trip (mock thinks 0.3s): {dt:.2f}s")
        self.assertEqual(reply, f"len={len(big.strip())}")
        self.assertLess(dt, 4)

    # ------------------------------------------------------------------ chat URL reopen
    def test_open_chat_url(self):
        b = self.backend("{brain: (t) => 'đã nhận ' + t}")
        b.open_chat_wait = 3
        self.assertEqual(b.chat_url, "")                      # fresh chat: still on the start URL
        self.assertEqual(b.send("một"), "đã nhận một")
        url = b.chat_url
        self.assertIn("conv=", url)
        b.new_chat()
        self.assertEqual(b.chat_url, "")
        self.assertTrue(b.open_chat(url))                      # stored history is shown again
        self.assertEqual(b.chat_url, url)
        self.assertEqual(b.send("hai"), "đã nhận hai")         # and the conversation goes on
        self.assertFalse(b.open_chat(url.split("conv=")[0] + "conv=khong-co-id"))   # unknown conversation
        self.assertFalse(b.open_chat(self.url))                # no conversation id in the stored url
        self.assertFalse(b.open_chat(""))

    def test_model_is_reselected_when_a_chat_is_reopened(self):
        b = self.backend("{brain: (t) => 'ok'}", model="Opus 5.5")
        b.open_chat_wait = 3
        b.send("một")
        url = b.chat_url
        b.new_chat()
        b.current_model = ""
        self.assertTrue(b.open_chat(url))
        self.assertEqual(b.current_model, "Opus 5.5")
        self.assertIn("Opus 5.5", self.mock(b, "document.getElementById('modelBtn').textContent"))

    def test_conversation_id_forms(self):
        from m365_cli.backends.edge import conversation_id
        self.assertEqual(conversation_id("http://x/index.html?conv=abc123&y=1"), "abc123")
        self.assertEqual(
            conversation_id("https://copilot.cloud.microsoft/chat/conversation/e5862229-b0ab-4374-a1a3-8b8563c51e9b"
                            "?es=SSR&redirfrom=mcmToCcm"), "e5862229-b0ab-4374-a1a3-8b8563c51e9b")
        self.assertEqual(conversation_id("https://m365.cloud.microsoft/chat"), "")
        self.assertEqual(conversation_id(""), "")

    # ------------------------------------------------------------------ full agent loop
    def test_agent_fixes_file_through_mock_copilot(self):
        root = Path(self.tmp.name) / "repo"
        root.mkdir()
        (root / "util.c").write_bytes(b"int sum(const int *a, int n)\r\n{\r\n\tint s = 0;\r\n"
                                      b"\tfor (int i = 1; i <= n; i++) {\r\n\t\ts += a[i];\r\n\t}\r\n\treturn s;\r\n}\r\n")
        script = [
            "Mình đọc file trước.\n```\n[[TOOL read_file]]\npath: util.c\n[[END]]\n```",
            # Copilot only sees collapsed whitespace, so it writes indentation with the visible markers
            "```\n[[TOOL edit_file]]\npath: util.c\n[[OLD]]\n→for (int i = 1; i <= n; i++) {\n[[NEW]]\n"
            "→for (int i = 0; i < n; i++) {\n[[END]]\n```\n```\n[[TOOL run_command]]\ncommand: echo build-ok\n[[END]]\n```",
            "Đã sửa vòng lặp, build OK.",
        ]
        brain = "(t, h) => { MOCK.step = (MOCK.step || 0); return MOCK.script[MOCK.step++]; }"
        b = self.backend(f"{{brain: {brain}, script: {json.dumps(script)}}}")
        ws = Workspace(str(root), shell="bash" if os.name != "nt" else "cmd")
        agent = Agent(b, ws)
        answer = agent.ask("sửa hàm sum")
        self.assertEqual(answer, "Đã sửa vòng lặp, build OK.")
        self.assertEqual((root / "util.c").read_bytes(),
                         b"int sum(const int *a, int n)\r\n{\r\n\tint s = 0;\r\n"
                         b"\tfor (int i = 0; i < n; i++) {\r\n\t\ts += a[i];\r\n\t}\r\n\treturn s;\r\n}\r\n")
        received = self.mock(b, "MOCK.received")
        self.assertIn("→→s += a[i];", received[1])          # tabs reached Copilot as visible markers
        self.assertIn("build-ok", received[2])
        self.assertEqual(len(agent.stats[0].turns), 3)

    def test_unreachable_url_raises_backend_error_not_playwright_error(self):
        from m365_cli.backends import edge
        from m365_cli.backends.edge import EdgeBackend
        b = EdgeBackend(url="http://127.0.0.1:9/", profile_dir=str(Path(self.tmp.name) / "profile-dead"),
                        headless=True, selectors_path=str(ROOT / "selectors.json"), channel=CHANNEL)
        self.backends.append(b)
        with mock.patch.object(edge, "_GOTO_RETRY_DELAYS", (0, 0, 0)):
            with self.assertRaises(BackendError) as cm:
                b.new_chat()
        self.assertIn("lỗi mạng", str(cm.exception))


if __name__ == "__main__":
    unittest.main()
