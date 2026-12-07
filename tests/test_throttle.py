"""R12: survive Copilot throttling in long unattended batches (backoff, paced sign-in clicks, gap between jobs)."""
from __future__ import annotations
try:  # M365_HOME -> temp dir, before any m365_cli import (dotted and discover runs)
    from tests import _isolate  # noqa: F401
except ImportError:
    import _isolate  # noqa: F401

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from m365_cli import agent as agent_mod, runner
from m365_cli.agent import Agent, DEFAULT_ERROR_PATTERNS, NullUI
from m365_cli.backends import edge as edge_mod
from m365_cli.backends.base import Backend, BackendError
from m365_cli.backends.edge import EdgeBackend
from m365_cli.tools import Workspace

BANNER = "We're temporarily unable to respond to this volume of requests. Please try again (later.)"


class Stub(Backend):
    def __init__(self, replies):
        self.replies = list(replies)
        self.sent = []

    def send(self, text, progress=None):
        self.sent.append(text)
        return self.replies.pop(0) if self.replies else self.replies_default

    replies_default = "xong"

    def new_chat(self):
        pass


class Rec(NullUI):
    def __init__(self):
        self.lines = []

    def status(self, text):
        self.lines.append(text)


class ThrottleTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.waits = []
        p = mock.patch.object(agent_mod.time, "sleep", lambda s: self.waits.append(s))
        p.start()
        self.addCleanup(p.stop)

    def agent(self, replies, **kw):
        self.be = Stub(replies)
        self.ui = Rec()
        return Agent(self.be, Workspace(self.tmp.name, shell="bash"), ui=self.ui, **kw)

    def test_throttle_backoff_then_success(self):
        a = self.agent([BANNER, BANNER, "xong"])
        with mock.patch.object(agent_mod, "THROTTLE_WAITS", (30, 60, 120)):
            self.assertEqual(a._send("hi", agent_mod.AskStat('x')), "xong")
        self.assertEqual(sum(self.waits), 30 + 60)                     # slept in short slices (Ctrl+C ends a wait)
        self.assertLessEqual(max(self.waits), agent_mod.PAUSE_SLICE)
        self.assertEqual(len(self.be.sent), 3)
        throttle = [s for s in self.ui.lines if "giới hạn tần suất" in s]
        self.assertEqual(len(throttle), 2, self.ui.lines)
        self.assertIn("chờ 30 giây", throttle[0])
        self.assertIn("(1/3)", throttle[0])
        self.assertIn("(2/3)", throttle[1])

    def test_throttle_gives_up_after_three_retries(self):
        a = self.agent([BANNER] * 10)
        with self.assertRaises(BackendError) as cm:
            a._send("hi", agent_mod.AskStat('x'))
        self.assertIn("Copilot báo lỗi", str(cm.exception))
        self.assertEqual(len(self.be.sent), 4)
        self.assertEqual(sum(self.waits), 30 + 60 + 120)

    def test_other_error_keeps_single_retry(self):
        a = self.agent(["Something went wrong", "Something went wrong"] + ["xong"], retry_wait=0)
        with self.assertRaises(BackendError):
            a._send("hi", agent_mod.AskStat('x'))
        self.assertEqual(len(self.be.sent), 2)
        self.assertFalse([s for s in self.ui.lines if "giới hạn tần suất" in s])

    def test_error_patterns_include_volume_banner(self):
        text = "We're temporarily unable to respond to this volume of requests. Please try again later."
        self.assertTrue(Agent(Stub([]), Workspace(self.tmp.name, shell="bash"), ui=Rec()).is_error_reply(text))
        sel = json.loads((Path(__file__).resolve().parents[1] / "selectors.json").read_text(encoding="utf-8"))
        a = Agent(Stub([]), Workspace(self.tmp.name, shell="bash"), ui=Rec(), error_patterns=sel["error_patterns"])
        self.assertTrue(a.is_error_reply(text))
        for p in ("volume of requests", "temporarily unable to respond"):
            self.assertIn(p, DEFAULT_ERROR_PATTERNS)
            self.assertIn(p, sel["error_patterns"])


class FakeLoc:
    def __init__(self, n=0, page=None):
        self.n, self.page = n, page

    def count(self):
        return self.n

    @property
    def first(self):
        return self

    def click(self, timeout=None):
        self.page.clicks += 1


class FakePage:
    url = "https://login.microsoftonline.com/x"

    def __init__(self):
        self.clicks = 0

    def locator(self, sel):
        return FakeLoc(1 if "data-test-id" in sel else 0, self)

    def get_by_text(self, *a, **k):
        return FakeLoc(0, self)


class FakeClock:
    def __init__(self):
        self.now = 1000.0
        self.sleeps = []

    def time(self):
        return self.now

    def sleep(self, s):
        self.sleeps.append(s)
        self.now += s


class PickerPacingTest(unittest.TestCase):
    def make(self):
        be = object.__new__(EdgeBackend)
        be.page = FakePage()
        be.account = "a@b.com"
        be.sel = {}
        be.login_log = []
        be._find = lambda *a, **k: None
        be._on_login_page = lambda: True
        be.debug_dump = lambda *a, **k: None
        return be

    def test_sleeps_after_picks_double_up_to_30(self):
        be, clock = self.make(), FakeClock()
        with mock.patch.object(edge_mod, "time", clock):
            be._pass_account_picker(timeout=60)           # returns, as before, when the deadline passes
        picks = [s for s in clock.sleeps if s != 1]
        self.assertEqual(picks[:5], [3, 6, 12, 24, 30][:len(picks[:5])])
        self.assertEqual(be.page.clicks, len(be.login_log))
        self.assertEqual(be.login_log, ["picked a@b.com"] * len(be.login_log))
        self.assertGreaterEqual(len(be.login_log), 3)

    def test_long_timeout_reaches_cap(self):
        be, clock = self.make(), FakeClock()
        with mock.patch.object(edge_mod, "time", clock):
            be._pass_account_picker(timeout=200)
        self.assertEqual(clock.sleeps[:6], [3, 6, 12, 24, 30, 30])

    def test_checks_once_more_after_last_click(self):
        be, clock = self.make(), FakeClock()
        checks = []

        def find(*a, **k):
            checks.append(clock.now)
            return None
        be._find = find
        with mock.patch.object(edge_mod, "time", clock):
            be._pass_account_picker(timeout=2)            # the first sleep (3 s) already passes the deadline
        self.assertEqual(be.page.clicks, 1)
        self.assertEqual(len(checks), 2)                  # before the click and once after it
        self.assertEqual(checks[1], 1003.0)


class GapTest(unittest.TestCase):
    def test_gap_defaults_and_rules(self):
        g = runner._gap_before_next
        self.assertEqual(g({"kind": "session"}, True, {}), 20)
        self.assertEqual(g({}, True, {}), 20)                           # kind defaults to agent
        self.assertEqual(g({"kind": "agent"}, True, {}), 20)
        self.assertEqual(g({"kind": "build_exe"}, True, {}), 0)
        self.assertEqual(g({"kind": "session"}, False, {}), 0)
        self.assertEqual(g({"kind": "session"}, True, {"job_gap_sec": 7}), 7)
        self.assertEqual(g({"kind": "session"}, True, {"job_gap_sec": 0}), 0)
        self.assertEqual(g({"kind": "session"}, True, {"job_gap_sec": "x"}), 20)

    def test_sleep_gap_returns_early_on_stop(self):
        calls = []
        stop = {"on": False}

        def sleep(s):
            calls.append(s)
            if len(calls) == 3:
                stop["on"] = True
        with mock.patch.object(runner.time, "sleep", sleep):
            runner._sleep_gap(20, lambda: stop["on"])
        self.assertEqual(len(calls), 3)
        self.assertLessEqual(max(calls), 1.0)

    def test_sleep_gap_full_length(self):
        calls = []
        with mock.patch.object(runner.time, "sleep", calls.append):
            runner._sleep_gap(2.5, lambda: False)
        self.assertAlmostEqual(sum(calls), 2.5)


if __name__ == "__main__":
    unittest.main()
