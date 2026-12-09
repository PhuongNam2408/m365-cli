"""Lệnh treo và job quá hạn: run_command phải hạ cả cây tiến trình, daemon phải để lại result.json."""
try:  # M365_HOME -> temp dir, before any m365_cli import (dotted and discover runs)
    from tests import _isolate  # noqa: F401
except ImportError:
    import _isolate  # noqa: F401
import _thread
import contextlib
import io
import json
import os
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from m365_cli import runner
from m365_cli.tools import Workspace

SHELL = "cmd" if os.name == "nt" else "bash"

CHILD = """\
import subprocess, sys, time
subprocess.Popen([sys.executable, sys.argv[1], sys.argv[2], sys.argv[3]])   # inherits stdout/stderr
time.sleep(120)
"""
GRANDCHILD = """\
import os, sys, time
open(sys.argv[1], "w").write(str(os.getpid()))
print(sys.argv[2], flush=True)
time.sleep(120)
"""


def pid_alive(pid: int) -> bool:
    if os.name == "nt":
        import subprocess
        out = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH"], capture_output=True, text=True).stdout
        return str(pid) in out
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    try:   # a zombie (killed, not yet reaped) is gone for our purposes
        with open(f"/proc/{pid}/stat") as f:
            return f.read().rsplit(")", 1)[1].split()[0] != "Z"
    except OSError:
        return True


class HungCommands(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name).resolve()
        self.ws = Workspace(str(self.root), shell=SHELL)
        (self.root / "child.py").write_text(CHILD)
        (self.root / "grand.py").write_text(GRANDCHILD)
        self.pidfile = self.root / "grand.pid"

    def tearDown(self):
        try:
            os.kill(int(self.pidfile.read_text()), 9)
        except (OSError, ValueError):
            pass
        self.tmp.cleanup()

    def tree_command(self, marker="start"):
        py = sys.executable
        return f'"{py}" "{self.root / "child.py"}" "{self.root / "grand.py"}" "{self.pidfile}" {marker}'

    def grandchild_pid(self):
        for _ in range(100):
            try:
                return int(self.pidfile.read_text())
            except (OSError, ValueError):
                time.sleep(0.1)
        self.fail("cháu không ghi pid")

    def assert_gone(self, pid):
        for _ in range(50):
            if not pid_alive(pid):
                return
            time.sleep(0.1)
        self.fail(f"tiến trình cháu {pid} vẫn sống")

    def test_H01_timeout_kills_grandchild_holding_the_pipe(self):
        """Lệnh shell -> python con -> python cháu giữ pipe stdout: hết 2s phải trả về nhanh, kèm header mới và dừng cả cháu."""
        t = time.time()
        out = self.ws.run_command(self.tree_command(), 2)
        self.assertLess(time.time() - t, 15)
        self.assertIn("[Hết thời gian 2s: đã dừng lệnh và mọi tiến trình con]", out)
        self.assertIn("start", out)
        self.assert_gone(self.grandchild_pid())

    def test_H02_output_before_timeout_kept_and_errors_first(self):
        """Lệnh in dòng 'error:' rồi treo: dòng lỗi vẫn nằm trong kết quả (kể cả khi kết quả dài bị cắt)."""
        ws = Workspace(str(self.root), shell=SHELL, max_output=500)
        (self.root / "hang.py").write_text(
            "import time\nprint('x' * 100 + '\\n') \nfor i in range(60): print('noise line', i)\n"
            "print('error: undefined reference to foo', flush=True)\n"
            "for i in range(60): print('more noise', i)\nimport sys; sys.stdout.flush()\ntime.sleep(120)\n")
        out = ws.run_command(f'"{sys.executable}" "{self.root / "hang.py"}"', 2)
        self.assertIn("Hết thời gian 2s", out)
        self.assertIn("error: undefined reference to foo", out)

    def ctrl_c_after_start(self):
        """A Ctrl+C for the main thread as soon as the grandchild runs (POSIX: a real SIGINT; Windows:
        interrupt_main, which runs the SIGINT handler the way the console's Ctrl+C does). Returns the timer."""
        main = threading.get_ident()

        def interrupt():
            self.grandchild_pid()
            self.t_ctrl_c = time.monotonic()
            if hasattr(signal, "pthread_kill"):
                signal.pthread_kill(main, signal.SIGINT)
            else:
                _thread.interrupt_main()
        timer = threading.Thread(target=interrupt, daemon=True)
        timer.start()
        return timer

    def test_H03_ctrl_c_kills_tree(self):
        """Ctrl+C (KeyboardInterrupt) lúc đang chờ: cả cây bị dừng rồi KeyboardInterrupt được ném lại, trong vài giây
        (Windows: Popen.wait không bị Ctrl+C đánh thức, nên run_command chờ từng quãng ngắn)."""
        self.ctrl_c_after_start()
        with self.assertRaises(KeyboardInterrupt):
            self.ws.run_command(self.tree_command(), 60)
        self.assertLess(time.monotonic() - self.t_ctrl_c, 5)
        self.assert_gone(self.grandchild_pid())

    def test_H10_first_ctrl_c_in_a_session_stops_the_running_command(self):
        """Trong phiên (StopOnCtrlC, Copilot đang bận): Ctrl+C đầu tiên lúc một lệnh đang chạy dừng ngay lệnh đó và
        cả cây (không chỉ bấm Stop của Copilot rồi chờ lệnh chạy hết thời gian)."""
        from m365_cli import main as cli_main

        class Backend:
            stops = 0

            def stop(self):
                self.stops += 1
        old = signal.getsignal(signal.SIGINT)
        self.addCleanup(signal.signal, signal.SIGINT, old)
        be = Backend()
        guard = cli_main.StopOnCtrlC(be)
        guard.busy = True
        self.ctrl_c_after_start()
        with self.assertRaises(KeyboardInterrupt):
            self.ws.run_command(self.tree_command(), 60)
        self.assertLess(time.monotonic() - self.t_ctrl_c, 5)
        self.assertEqual(be.stops, 0)
        self.assert_gone(self.grandchild_pid())
        from m365_cli import tools
        self.assertFalse(tools.command_running())

    def test_H04_normal_command_unchanged(self):
        """Lệnh bình thường: header [exit code N], stdout, và [stderr] như cũ."""
        out = self.ws.run_command("exit 3")
        self.assertTrue(out.startswith("[exit code 3]"), out)
        out = self.ws.run_command(f'"{sys.executable}" -c "import sys; print(\'hello\'); sys.stderr.write(\'oops\')"')
        self.assertTrue(out.startswith("[exit code 0]"), out)
        self.assertIn("hello", out)
        self.assertIn("[stderr]", out)
        self.assertIn("oops", out)

    def test_H07_give_up_when_a_descendant_escapes_the_tree_kill(self):
        """Cháu thoát khỏi nhóm tiến trình (setsid) nên kill_tree không với tới, vẫn giữ pipe: run_command phải bỏ chờ
        trong giới hạn và vẫn trả phần output đã đọc."""
        if os.name == "nt":
            self.skipTest("setsid chỉ có trên POSIX; đường bỏ chờ trên Windows do test H08 (giả lập) kiểm")
        (self.root / "child.py").write_text(CHILD.replace("subprocess.Popen([", "subprocess.Popen(start_new_session=True, args=["))
        t = time.time()
        out = self.ws.run_command(self.tree_command(), 2)
        self.assertLess(time.time() - t, 15)
        self.assertIn("Hết thời gian 2s", out)
        self.assertIn("start", out)

    def test_H08_give_up_with_fake_pipes_never_closes_or_blocks(self):
        """Giả lập (mọi hệ điều hành): pipe không bao giờ EOF và close() sẽ treo; run_command phải trả về trong
        giới hạn, có output đã đọc, và không gọi close() trên pipe."""
        from m365_cli import tools
        rfd, wfd = os.pipe()
        efd, ewfd = os.pipe()
        os.write(wfd, b"partial output\n")
        os.write(ewfd, b"partial err\n")
        closed = []

        class Pipe:
            def __init__(self, fd): self.fd = fd
            def fileno(self): return self.fd
            def close(self): closed.append(self.fd); threading.Event().wait(60)

        class Proc:
            pid = 1
            returncode = None
            stdout, stderr = Pipe(rfd), Pipe(efd)
            def wait(self, timeout=None): raise subprocess.TimeoutExpired("x", timeout)
            def kill(self): pass
        killed = []
        try:
            with mock.patch.object(tools, "popen_group", lambda *a, **kw: Proc()), \
                    mock.patch.object(tools, "kill_tree", killed.append):
                t = time.time()
                out = self.ws.run_command("whatever", 1)
            self.assertLess(time.time() - t, 15)
            self.assertEqual(len(killed), 1)
            self.assertIn("Hết thời gian 1s", out)
            self.assertIn("partial output", out)
            self.assertIn("partial err", out)
            self.assertEqual(closed, [])
        finally:
            for fd in (wfd, ewfd, rfd, efd):
                try:
                    os.close(fd)
                except OSError:
                    pass

    def test_H09_abandoned_pipe_fd_stays_open_after_gc(self):
        """Sau khi bỏ chờ, Popen/pipe ra khỏi phạm vi và gc.collect(): fd của reader vẫn mở (không bị đóng ngầm) cho đến khi reader kết thúc."""
        import gc
        from m365_cli import tools
        rfd, wfd = os.pipe()
        efd, ewfd = os.pipe()

        def run():
            class Proc:
                pid = 1
                returncode = None
                stdout = os.fdopen(rfd, "rb", buffering=0)
                stderr = os.fdopen(efd, "rb", buffering=0)
                def wait(self, timeout=None): raise subprocess.TimeoutExpired("x", timeout)
            with mock.patch.object(tools, "popen_group", lambda *a, **kw: Proc()), \
                    mock.patch.object(tools, "kill_tree", lambda p: None):
                return self.ws.run_command("whatever", 1)
        try:
            out = run()
            self.assertIn("Hết thời gian 1s", out)
            gc.collect()
            os.fstat(rfd)
            os.fstat(efd)        # would raise OSError if the finaliser had closed them
            os.close(wfd)
            os.close(ewfd)       # EOF: the readers end by themselves
            time.sleep(1)
            gc.collect()
        finally:
            for fd in (wfd, ewfd):
                try:
                    os.close(fd)
                except OSError:
                    pass


class HungJobs(unittest.TestCase):
    """Daemon: job bị dừng vì quá hạn hoặc bị hủy luôn để lại result.json."""

    def setUp(self):
        from m365_cli import paths
        self.tmp = tempfile.TemporaryDirectory()
        self.t = Path(self.tmp.name).resolve()
        self.cfg = self.t / "config.json"
        self.cfg.write_text(json.dumps({"model": "Auto"}), encoding="utf-8")
        self.old_runs = runner.RUNS
        runner.RUNS = self.t / "runs"
        for d in ("queue", "running", "done", "cancel"):
            (runner.RUNS / d).mkdir(parents=True)
        self.p = mock.patch.object(paths, "config_path", lambda: self.cfg)
        self.p.start()

    def tearDown(self):
        self.p.stop()
        runner.RUNS = self.old_runs
        self.tmp.cleanup()

    def run_daemon(self, jid, timeout, pre=None):
        job_dir = runner.RUNS / jid
        job_dir.mkdir()
        (job_dir / "events.log").write_text("\n".join(f"event {i}" for i in range(30)) + "\n", encoding="utf-8")
        (runner.RUNS / "queue" / f"{jid}.json").write_text(json.dumps({"id": jid, "timeout_min": 1}), encoding="utf-8")
        real_run = runner.run_job_process

        def fake(cmd, jid_, _timeout, log, **kw):
            if pre:
                pre()
            return real_run([sys.executable, "-c", "import time; time.sleep(120)"], jid_, timeout, log, **kw)
        real_complete = runner._complete_result

        def complete_then_stop(*a, **kw):
            real_complete(*a, **kw)
            (runner.RUNS / "STOP").write_text("")
        with mock.patch.object(runner, "tool_env", lambda: ({}, [], {"cmake": "x", "ninja": "x"})), \
                mock.patch.object(runner, "should_reload", lambda *a: False), \
                mock.patch.object(runner, "run_job_process", fake), \
                mock.patch.object(runner, "_complete_result", complete_then_stop), \
                contextlib.redirect_stdout(io.StringIO()):
            t = time.time()
            rc = runner.daemon(poll_secs=0.2)
        self.assertEqual(rc, 0)
        self.assertLess(time.time() - t, 30)
        return json.loads((job_dir / "result.json").read_text(encoding="utf-8"))

    def test_H05_daemon_timeout_writes_result(self):
        """Job con ngủ quá hạn 2s: daemon dừng nó và ghi result.json có error 'timeout', finished, events_tail."""
        res = self.run_daemon("h5", 2)
        self.assertTrue(res["error"].startswith("timeout"), res)
        self.assertTrue(res["finished"])
        self.assertEqual(len(res["events_tail"]), 20)
        self.assertEqual(res["events_tail"][-1], "event 29")

    def test_H06_daemon_cancel_writes_result(self):
        """Có file cancel: daemon dừng job và ghi result.json với error 'cancelled'."""
        res = self.run_daemon("h6", 600, pre=lambda: (runner.RUNS / "cancel" / "h6").write_text(""))
        self.assertEqual(res["error"], "cancelled")
        self.assertTrue(res["finished"])
        self.assertIn("events_tail", res)

    def test_complete_result_keeps_result_the_job_wrote(self):
        """Job đã tự ghi result.json (có error riêng): daemon chỉ bổ sung, không đè error có sẵn."""
        out = runner.RUNS / "h7"
        out.mkdir()
        (out / "result.json").write_text(json.dumps({"id": "h7", "error": "tự báo lỗi", "rc": 1}), encoding="utf-8")
        runner._complete_result("h7", "timeout", 3)
        res = json.loads((out / "result.json").read_text(encoding="utf-8"))
        self.assertEqual(res["error"], "tự báo lỗi")
        self.assertEqual(res["rc"], 1)
        self.assertIn("finished", res)


if __name__ == "__main__":
    unittest.main()
