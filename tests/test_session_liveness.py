"""Final review I2: a session is "open elsewhere" only while the very process that opened it runs: session.json keeps
the owner's start time next to its pid, so a pid that Windows gave to another process no longer blocks /resume.
When the owner really looks alive, /resume and --resume ask before taking the session over."""
try:  # M365_HOME -> temp dir, before any m365_cli import (dotted and discover runs)
    from tests import _isolate  # noqa: F401
except ImportError:
    import _isolate  # noqa: F401
import contextlib
import ctypes
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from m365_cli import main as cli_main
from m365_cli import procinfo, session
from m365_cli.session import SessionStore
from tests.test_session_repl import URL, FakeBackend, ProcessKilled, ReplBase

OTHER = 4242                      # the pid recorded by "another window"


def probe_with(start):
    """_probe where OTHER is a running process that started at `start`; every other pid is probed for real."""
    real = procinfo._probe
    return lambda pid: (True, start) if pid == OTHER else real(pid)


def captured_unattended_ui():
    """make_ui for M365_CLI_UNATTENDED=1 that writes into the test's captured stdout."""
    real = cli_main.UnattendedTerminalUI
    return mock.patch.object(cli_main, "make_ui", lambda model_name, auto_yes, unattended, workspace:
                             real(workspace, model_name=model_name, auto_yes=auto_yes, out=sys.stdout))


@contextlib.contextmanager
def inside(folder):
    old = os.getcwd()
    os.chdir(folder)
    try:
        yield
    finally:
        os.chdir(old)


class PidAliveTest(unittest.TestCase):
    def test_reused_pid_with_another_start_time_is_dead(self):
        with mock.patch.object(procinfo, "_probe", lambda pid: (True, 200)):
            self.assertFalse(session.pid_alive(OTHER, 100))
            self.assertTrue(session.pid_alive(OTHER, 200))
            self.assertTrue(session.pid_alive(OTHER))                 # old session.json: the pid alone decides
            self.assertTrue(session.pid_alive(OTHER, 0))
        with mock.patch.object(procinfo, "_probe", lambda pid: (True, None)):
            self.assertTrue(session.pid_alive(OTHER, 100))            # start time unreadable: pid-only, as before
        with mock.patch.object(procinfo, "_probe", lambda pid: (False, None)):
            self.assertFalse(session.pid_alive(OTHER, 100))
            self.assertFalse(session.pid_alive(OTHER))

    def test_real_processes(self):
        own = session.process_start(os.getpid())
        self.assertTrue(session.pid_alive(os.getpid(), own))
        if sys.platform.startswith("linux"):
            self.assertGreater(own, 0)                                # /proc/<pid>/stat field 22
            self.assertFalse(session.pid_alive(os.getpid(), own + 1))
        proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        try:
            start = session.process_start(proc.pid)
            self.assertTrue(session.pid_alive(proc.pid, start))
        finally:
            proc.kill()
            proc.wait()
        self.assertFalse(session.pid_alive(proc.pid, start))
        self.assertEqual(session.process_start(proc.pid), 0)

    def test_stat_line_with_parentheses_in_the_name(self):
        rest = " ".join(str(n) for n in range(3, 23))               # fields 3..22: field 22 is "22"
        self.assertEqual(procinfo._stat_start(f"123 (a) b) c) {rest} 99 100"), 22)
        self.assertEqual(procinfo._stat_start(f"7 (cat) {rest}"), 22)
        self.assertIsNone(procinfo._stat_start("7 (cat) R 1 2"))
        self.assertIsNone(procinfo._stat_start(""))


class FakeKernel32:
    """kernel32 as the Windows probe uses it: OpenProcess, GetExitCodeProcess, GetProcessTimes, CloseHandle."""

    def __init__(self, handle=77, exit_code=259, created=(0x01DB4A2B, 0x89ABCDEF), times_ok=True):
        self.closed = []
        self.opened = []

        def open_process(access, inherit, pid):
            self.opened.append((access, pid))
            return handle

        def exit_code_of(h, ref):
            ref._obj.value = exit_code
            return 1

        def process_times(h, created_ref, exited_ref, kernel_ref, user_ref):
            created_ref._obj.dwHighDateTime, created_ref._obj.dwLowDateTime = created
            return 1 if times_ok else 0

        self.OpenProcess = open_process
        self.GetExitCodeProcess = exit_code_of
        self.GetProcessTimes = process_times
        self.CloseHandle = lambda h: self.closed.append(h)


class WindowsProbeTest(unittest.TestCase):
    """The ctypes path cannot run here; a fake kernel32 checks the calls and the FILETIME arithmetic."""

    def probe(self, k32, last_error=0):
        with mock.patch.object(procinfo, "_kernel32", lambda: k32), \
                mock.patch.object(ctypes, "get_last_error", lambda: last_error, create=True):
            return procinfo._probe_nt(OTHER)

    def test_running_process_gives_its_creation_time(self):
        k32 = FakeKernel32()
        self.assertEqual(self.probe(k32), (True, (0x01DB4A2B << 32) | 0x89ABCDEF))
        self.assertEqual(k32.opened, [(0x1000, OTHER)])               # PROCESS_QUERY_LIMITED_INFORMATION
        self.assertEqual(k32.closed, [77])

    def test_exited_process_is_dead(self):
        k32 = FakeKernel32(exit_code=0)
        self.assertEqual(self.probe(k32)[0], False)
        self.assertEqual(k32.closed, [77])

    def test_access_denied_exists_without_start_time(self):
        self.assertEqual(self.probe(FakeKernel32(handle=0), last_error=5), (True, None))
        self.assertEqual(self.probe(FakeKernel32(handle=0), last_error=87), (False, None))

    def test_times_unreadable(self):
        self.assertEqual(self.probe(FakeKernel32(times_ok=False)), (True, None))


class MarkCrashedTest(unittest.TestCase):
    def test_reused_pid_is_marked_crashed_and_same_process_is_not(self):
        with tempfile.TemporaryDirectory() as d:
            store = SessionStore(Path(d) / "store")
            reused = store.new_session("pid tái sử dụng")
            same = store.new_session("vẫn đang mở")
            old = store.new_session("file cũ, không có thời điểm khởi động")
            for info, start in ((reused, 111), (same, 222), (old, 0)):
                info.pid, info.pid_start = OTHER, start
                store.save(info)
            data = json.loads((old.dir / "session.json").read_text(encoding="utf-8"))
            del data["pid_start"]                                     # written before this field existed
            (old.dir / "session.json").write_text(json.dumps(data), encoding="utf-8")
            with mock.patch.object(procinfo, "_probe", probe_with(222)):
                crashed = store.mark_crashed_sessions()
            self.assertEqual(crashed, [reused.id])
            self.assertEqual(store.load(reused.id).status, "crashed")
            self.assertEqual(store.load(same.id).status, "active")
            self.assertEqual(store.load(old.id).status, "active")        # old behaviour: the live pid decides


class ReplLivenessTest(ReplBase):
    def other_window(self, start):
        """A session left 'active' by pid OTHER (started at `start`) with a chat URL to reopen."""
        store = self.store()
        info = store.new_session("phiên của cửa sổ khác")
        info.pid, info.pid_start, info.chat_url = OTHER, start, URL
        store.save(info)
        return info

    def test_session_json_records_the_owner_start_time(self):
        be = FakeBackend(["a1", ProcessKilled("chết giữa chừng")])
        with self.assertRaises(ProcessKilled):
            self.run_cli(["q1", "q2"], be)
        (info,) = self.sessions()
        self.assertEqual((info.status, info.pid), ("active", os.getpid()))
        self.assertEqual(info.pid_start, session.process_start(os.getpid()))
        self.run_cli([f"/resume {info.id}", "/exit"], FakeBackend(), ["--new"])   # resume claims, exit releases
        info = self.store().load(info.id)
        self.assertEqual((info.status, info.pid, info.pid_start), ("closed", 0, 0))

    def test_reused_pid_at_start_is_offered_as_crashed(self):
        info = self.other_window(start=111)
        be = FakeBackend(["ok"], open_ok=True)
        with mock.patch.object(procinfo, "_probe", probe_with(999)):      # pid OTHER now belongs to another process
            rc, _ = self.run_cli(["", "câu tiếp"], be)
        self.assertEqual(rc, 0)
        self.assertIn("chưa kết thúc bình thường", self.prompts[0])
        self.assertEqual(be.opened, [URL])
        self.assertEqual(be.sent, ["câu tiếp"])
        self.assertNotIn("đang mở ở", self.out)
        self.assertEqual(self.store().load(info.id).status, "closed")

    def test_reused_pid_does_not_block_resume_flag(self):
        info = self.other_window(start=111)
        be = FakeBackend(["ok"], open_ok=True)
        with mock.patch.object(procinfo, "_probe", probe_with(999)):
            rc, _ = self.run_cli(["câu tiếp"], be, ["--resume", info.id])
        self.assertEqual(rc, 0)
        self.assertEqual(be.opened, [URL])
        self.assertNotIn("cửa sổ khác", "".join(self.prompts))

    def test_live_owner_resume_flag_asks_and_defaults_to_no(self):
        info = self.other_window(start=111)
        be = FakeBackend(["ok"], open_ok=True)
        with mock.patch.object(procinfo, "_probe", probe_with(111)):      # the same process is still running
            rc, _ = self.run_cli([""], be, ["--resume", info.id])
        self.assertEqual(rc, 1)
        self.assertEqual(self.prompts[0], f"Phiên này có vẻ đang mở ở cửa sổ khác (pid {OTHER}). Vẫn tiếp tục? (c/K) ")
        self.assertEqual(be.opened, [])
        self.assertEqual(self.store().load(info.id).pid, OTHER)          # untouched

    def test_live_owner_resume_flag_continues_on_yes(self):
        info = self.other_window(start=111)
        be = FakeBackend(["ok"], open_ok=True)
        with mock.patch.object(procinfo, "_probe", probe_with(111)):
            rc, _ = self.run_cli(["c", "câu tiếp"], be, ["--resume", info.id])
        self.assertEqual(rc, 0)
        self.assertEqual(be.opened, [URL])
        self.assertEqual(be.sent, ["câu tiếp"])
        self.assertEqual(self.store().load(info.id).status, "closed")

    def test_live_owner_slash_resume_asks(self):
        info = self.other_window(start=111)
        be = FakeBackend(["ok"], open_ok=True)
        with mock.patch.object(procinfo, "_probe", probe_with(111)):
            self.run_cli([f"/resume {info.id}", "k", f"/resume {info.id}", "c", "câu tiếp"], be, ["--new"])
        asks = [p for p in self.prompts if "Vẫn tiếp tục? (c/K)" in p]
        self.assertEqual(len(asks), 2)
        self.assertEqual(be.opened, [URL])                                # only after "c"
        self.assertEqual(be.sent, ["câu tiếp"])

    def test_real_live_owner_is_asked_about(self):
        proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        self.addCleanup(proc.wait)
        self.addCleanup(proc.kill)
        store = self.store()
        other = store.new_session("phiên khác")
        other.pid, other.chat_url = proc.pid, URL                        # no start time: an older session.json
        store.save(other)
        be = FakeBackend(["ok"], open_ok=True)
        self.run_cli([f"/resume {other.id}", "c", "câu"], be, ["--new"])
        self.assertTrue([p for p in self.prompts if f"(pid {proc.pid}). Vẫn tiếp tục? (c/K)" in p], self.prompts)
        self.assertEqual(be.opened, [URL])
        self.assertEqual(be.sent, ["câu"])

    def test_unattended_never_asks_and_refuses(self):
        info = self.other_window(start=111)
        be = FakeBackend(["ok"], open_ok=True)
        with mock.patch.object(procinfo, "_probe", probe_with(111)), inside(self.work), captured_unattended_ui(), \
                mock.patch.dict(os.environ, {"M365_CLI_UNATTENDED": "1"}):
            rc, _ = self.run_cli(["c"], be, ["--resume", info.id])
        self.assertEqual(rc, 1)
        self.assertFalse([p for p in self.prompts if "Vẫn tiếp tục" in p])
        self.assertIn(f"pid {OTHER}", self.out)
        self.assertEqual(be.opened, [])


if __name__ == "__main__":
    unittest.main()
