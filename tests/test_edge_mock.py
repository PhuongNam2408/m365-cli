"""End-to-end tests of the Edge backend against a local mock of the Copilot page.

Run with a Chromium-based browser available to Playwright. By default the system Edge
(channel "msedge") is used; set COPILOT_CLI_TEST_CHANNEL=chrome or =chromium to change it.
These tests are skipped when Playwright is not installed.
"""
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

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

try:
    import playwright  # noqa: F401
    HAVE_PW = True
except ImportError:
    HAVE_PW = False

from copilot_cli.agent import Agent
from copilot_cli.backends.base import BackendError
from copilot_cli.tools import Workspace

MOCK_DIR = Path(__file__).parent / "mock_copilot"
CHANNEL = os.environ.get("COPILOT_CLI_TEST_CHANNEL", "msedge")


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

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.backends = []

    def tearDown(self):
        for b in self.backends:
            b.close()
        self.tmp.cleanup()

    def backend(self, mock: str = "{}", model: str = "", timeout: int = 30):
        """mock: JS object literal merged into window.MOCK (may contain a brain function)."""
        from copilot_cli.backends.edge import EdgeBackend
        b = EdgeBackend(url=self.url, profile_dir=str(Path(self.tmp.name) / f"profile{len(self.backends)}"),
                        headless=True, selectors_path=str(ROOT / "selectors.json"),
                        reply_timeout=timeout, model=model, channel=CHANNEL)
        self.backends.append(b)
        b.start()
        b.ctx.add_init_script(f"window.MOCK_OVERRIDE = {mock};")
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


if __name__ == "__main__":
    unittest.main()
