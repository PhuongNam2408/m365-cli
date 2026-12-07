"""Task R11: EdgeBackend._goto retries transient network errors and reports them in Vietnamese (browser-free)."""
try:
    from tests import _isolate  # noqa: F401
except ImportError:
    import _isolate  # noqa: F401
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from m365_cli.backends import edge
from m365_cli.backends.base import BackendError
from m365_cli.backends.edge import EdgeBackend

NET = "net::ERR_NETWORK_CHANGED at https://x"


class TimeoutError(Exception):      # same class name as playwright's TimeoutError
    pass


class FakePage:
    def __init__(self, errors):
        self.errors = list(errors)
        self.calls = []

    def goto(self, url):
        self.calls.append(url)
        if self.errors:
            raise self.errors.pop(0)


def backend(errors):
    b = EdgeBackend.__new__(EdgeBackend)       # no browser: only _goto is exercised
    b.page = FakePage(errors)
    return b


class GotoTest(unittest.TestCase):
    def setUp(self):
        p = mock.patch.object(edge, "_GOTO_RETRY_DELAYS", (0, 0, 0))
        p.start()
        self.addCleanup(p.stop)

    def test_goto_retries_network_errors_then_succeeds(self):
        b = backend([Exception(NET), Exception(NET)])
        b._goto("https://x")
        self.assertEqual(len(b.page.calls), 3)

    def test_goto_gives_up_with_vietnamese_network_error(self):
        b = backend([Exception(NET)] * 10)
        with self.assertRaises(BackendError) as cm:
            b._goto("https://x")
        msg = str(cm.exception)
        for part in ("lỗi mạng", "ERR_NETWORK_CHANGED", "4 lần"):
            self.assertIn(part, msg)
        self.assertEqual(len(b.page.calls), 4)
        self.assertIsNotNone(cm.exception.__cause__)

    def test_goto_timeout_is_retried(self):
        b = backend([TimeoutError("Timeout 30000ms exceeded"), Exception("Timeout 30000ms exceeded")])
        b._goto("https://x")
        self.assertEqual(len(b.page.calls), 3)
        b = backend([TimeoutError("Timeout 30000ms exceeded")] * 10)
        with self.assertRaises(BackendError) as cm:
            b._goto("https://x")
        self.assertIn("hết thời gian chờ", str(cm.exception))

    def test_goto_other_error_is_not_retried(self):
        b = backend([Exception("Target page, context or browser has been closed")] * 5)
        with self.assertRaises(BackendError) as cm:
            b._goto("https://x")
        self.assertEqual(len(b.page.calls), 1)
        self.assertIn("Không mở được Copilot: Target page", str(cm.exception))

    def test_open_chat_gets_retries(self):
        b = backend([Exception(NET)])
        b.start = lambda: None
        b._on_login_page = lambda: False
        b._find = lambda *a, **k: None
        b.open_chat_wait = 0
        b.open_chat("https://x/chat/conversation/e5862229-b0ab-4374-a1a3-8b8563c51e9b")
        self.assertEqual(len(b.page.calls), 2)


if __name__ == "__main__":
    unittest.main()
