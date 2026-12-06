"""Unattended runner: command guard and job execution with a scripted backend."""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from copilot_cli import runner
from copilot_cli.runner import check_command


class CommandGuard(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.ws = Path(self.tmp.name).resolve()
        (self.ws / "t.py").write_text("print(1)")

    def tearDown(self):
        self.tmp.cleanup()

    def allowed(self, cmd):
        self.assertIsNone(check_command(cmd, self.ws), cmd)

    def blocked(self, cmd):
        self.assertIsNotNone(check_command(cmd, self.ws), cmd)

    def test_build_and_read_commands_allowed(self):
        for cmd in ["cmake -S . -B build -G Ninja", "cmake --build build", "ninja -C build",
                    "west build -b gd32f403z_eval app", "arm-none-eabi-size build/bin/test.elf",
                    "gcc -o build/t tests/host/test_ntp.c && ./build/t", "python -m unittest discover",
                    "python t.py", "Get-ChildItem src -Recurse | Select-String ntp", "git status",
                    "findstr /s /i ntp *.c", "dir build\\bin", "echo ok > build/log.txt"]:
            self.allowed(cmd)

    def test_parenthesised_readonly_powershell_allowed(self):
        self.allowed("(Get-Content a.txt | Measure-Object -Line).Lines")
        self.allowed("@(Get-ChildItem src)")
        self.allowed("((Get-Content a.txt))")
        self.allowed("cmake --build build -- -j 1")
        for cmd in ["Get-Content a | ForEach-Object { $_ }", "(Get-ChildItem x).ForEach({ $_ })",
                    "(Get-Item a).Delete()", "Get-Content a | Select-Object @{n='x';e={1}}",
                    "[IO.File]::Delete('a')", "(Get-Content a).Where({$_})"]:
            self.blocked(cmd)

    def test_member_invocation_and_subexpressions_blocked(self):
        for cmd in ["(Get-ChildItem a).'Delete'()", '(Get-ChildItem a)."Delete"()',
                    "(Get-ChildItem a).('Delete')()", "(Get-ChildItem a)[0].Delete()",
                    "(Get-ChildItem a).Name.Trim().Length", "(Get-ChildItem a).Name.ToString()",
                    "(Get-ChildItem a).Delete#x\n()", "Get-Content (Set-Content x 'a')",
                    "Write-Output (Get-Item a)", "Get-Content a\nSet-Content b 'x'",
                    "Get-Content a\rSet-Content b 'x'", "New-Item C:\\Windows\\x.txt -ItemType File",
                    "mkdir ..\\outside"]:
            self.blocked(cmd)
        for cmd in ["(Get-Content a.txt | Measure-Object -Line).Lines", "@(Get-ChildItem src)",
                    "@(Get-ChildItem src).Count", "((Get-Content x))", "cmake --build build -- -j 1",
                    "west build -p always -b gd32f303v_xjob apps\\hello -d build\\hello -- -DBOARD_ROOT=.",
                    "ctest --test-dir build_host --output-on-failure",
                    "Select-String -Pattern 'foo(' -Path src\\*.c", "mkdir docs\\features",
                    "New-Item -ItemType Directory tests\\host"]:
            self.allowed(cmd)

    def test_call_operator_unicode_newlines_and_home_paths(self):
        for cmd in ["& (echo Set-Content) x 1", "& (echo 'Move-Item') a b", "& 'C:\\x\\tool.exe'",
                    "echo a & Set-Content x 1", "Get-Content a\u2028Set-Content b x",
                    "Get-Content a\x0bSet-Content b x", "Get-Content a\x85Set-Content b x",
                    "mkdir ~\\x", "mkdir $env:USERPROFILE\\x", "New-Item -Path $HOME\\x",
                    "New-Item -Path:~\\x", "echo hi > ~/x.txt", "echo hi >> $HOME\\x"]:
            self.blocked(cmd)
        for cmd in ["cmake -S . -B build -G Ninja && cmake --build build",
                    "west build -p always -b gd32f303v_xjob apps\\hello -d build\\hello -- -DBOARD_ROOT=.",
                    "ctest --test-dir build_host --output-on-failure", "echo done > build\\log.txt",
                    "cmake --build build 2>&1", "(Get-Content a.txt | Measure-Object -Line).Lines",
                    "@(Get-ChildItem src).Count", "((Get-Content x))", "cmake --build build -- -j 1",
                    "Select-String -Pattern 'foo(' -Path src\\*.c", "mkdir docs\\features",
                    "New-Item -ItemType Directory tests\\host"]:
            self.allowed(cmd)

    def test_dangerous_commands_blocked(self):
        for cmd in ["Remove-Item -Recurse C:\\Users", "rm -rf /", "del /s *.c", "python -c \"import os\"",
                    "curl http://x", "Invoke-WebRequest http://x", "echo $(Remove-Item x)", "git push",
                    "echo x > C:\\Windows\\a.txt", "echo x > ../outside.txt", "powershell -c whoami",
                    "cmake -E rm -rf src", "python C:\\tools\\evil.py", "C:\\Windows\\System32\\cmd.exe /c dir",
                    "Start-Process notepad", "iex 'dir'"]:
            self.blocked(cmd)


class FakeBackend:
    max_message_chars = 15000
    current_model = "Fake"

    def __init__(self):
        self.replies = ["[[TOOL write_file]]\npath: hello.txt\n[[CONTENT]]\nxin chào\n[[END]]\n"
                        "[[TOOL run_command]]\ncommand: rm -rf /\n[[END]]", "Xong."]

    def start(self): pass
    def new_chat(self): pass
    def close(self): pass

    def send(self, text, progress=None):
        return self.replies.pop(0)


class ScriptedBackend(FakeBackend):
    """replies may be exceptions (raised) or strings; counts new_chat calls."""
    def __init__(self, replies):
        self.replies = list(replies)
        self.chats = 0

    def new_chat(self):
        self.chats += 1

    def use_next_model(self):
        return None

    def send(self, text, progress=None):
        r = self.replies.pop(0)
        if isinstance(r, Exception):
            raise r
        return r


class RunJobResilience(unittest.TestCase):
    def run_job(self, backend, n_requests):
        from copilot_cli.backends.base import BackendError  # noqa: F401
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            src = tmp / "src_ws"
            src.mkdir()
            jf = tmp / "j.json"
            jf.write_text(json.dumps({"id": "j", "workspace": str(src),
                                      "requests": [f"yc{i}" for i in range(n_requests)]}), encoding="utf-8")
            old_runs = runner.RUNS
            runner.RUNS = tmp / "runs"
            import copilot_cli.main as main_mod
            old_mb = main_mod.make_backend
            main_mod.make_backend = lambda cfg, args: backend
            try:
                rc = runner.run_job(str(jf))
            finally:
                runner.RUNS = old_runs
                main_mod.make_backend = old_mb
            return rc, json.loads((tmp / "runs" / "j" / "result.json").read_text(encoding="utf-8"))

    def test_backend_error_does_not_abandon_job(self):
        from copilot_cli.backends.base import BackendError
        be = ScriptedBackend([BackendError("boom"), "một", "hai"])
        rc, res = self.run_job(be, 3)
        self.assertEqual(rc, 0)
        self.assertIsNone(res["error"])
        self.assertEqual([r["answer"] for r in res["requests"]], ["", "một", "hai"])
        self.assertIn("boom", res["requests"][0]["error"])
        self.assertEqual(be.chats, 2)        # initial + after the failed request
        self.assertEqual(res["requests"][1]["model"], "Fake")

    def test_two_consecutive_backend_errors_stop_job(self):
        from copilot_cli.backends.base import BackendError
        be = ScriptedBackend([BackendError("a"), BackendError("b"), "ba"])
        rc, res = self.run_job(be, 3)
        self.assertEqual(rc, 1)
        self.assertEqual(res["error"], "dừng: 2 yêu cầu liên tiếp lỗi backend")
        self.assertEqual(len(res["requests"]), 2)

    def test_error_streak_resets_after_success(self):
        from copilot_cli.backends.base import BackendError
        be = ScriptedBackend([BackendError("a"), "ok", BackendError("b"), "ok2"])
        rc, res = self.run_job(be, 4)
        self.assertEqual(rc, 0)
        self.assertEqual(len(res["requests"]), 4)

    def test_model_limit_stops_job_immediately(self):
        from copilot_cli.backends.base import ModelLimitError
        be = ScriptedBackend([ModelLimitError("Model đã hết lượt: hết"), "never"])
        rc, res = self.run_job(be, 3)
        self.assertEqual(rc, 1)
        self.assertIn("Model đã hết lượt", res["error"])
        self.assertEqual(len(res["requests"]), 1)


class RunJob(unittest.TestCase):
    def test_job_runs_on_copy_logs_and_blocks(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            src = tmp / "src_ws"
            (src / "Debug").mkdir(parents=True)
            (src / "a.c").write_text("int a;\n")
            (src / "Debug" / "big.o").write_text("x")
            job = {"id": "t1", "workspace": str(src), "requests": ["tạo hello.txt"]}
            jf = tmp / "t1.json"
            jf.write_text(json.dumps(job), encoding="utf-8")
            old_runs = runner.RUNS
            runner.RUNS = tmp / "runs"
            import copilot_cli.main as main_mod
            old_mb = main_mod.make_backend
            main_mod.make_backend = lambda cfg, args: FakeBackend()
            try:
                self.assertEqual(runner.run_job(str(jf)), 0)
            finally:
                runner.RUNS = old_runs
                main_mod.make_backend = old_mb
            out = tmp / "runs" / "t1"
            res = json.loads((out / "result.json").read_text(encoding="utf-8"))
            self.assertIsNone(res["error"])
            self.assertEqual(res["requests"][0]["answer"], "Xong.")
            self.assertTrue((out / "ws" / "hello.txt").exists())      # edit applied in the copy
            self.assertFalse((src / "hello.txt").exists())            # original untouched
            self.assertFalse((out / "ws" / "Debug").exists())         # excluded
            log = (out / "events.log").read_text(encoding="utf-8")
            self.assertIn("BLOCKED", log)
            lines = (out / "transcript.jsonl").read_text(encoding="utf-8").splitlines()
            self.assertEqual(len(lines), 4)                            # 2 turns x (sent, reply)
            self.assertIn("Lệnh bị chặn", json.loads(lines[2])["sent"])


class CancelAndReload(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old_runs = runner.RUNS
        runner.RUNS = Path(self.tmp.name) / "runs"
        (runner.RUNS / "cancel").mkdir(parents=True)

    def tearDown(self):
        runner.RUNS = self.old_runs
        self.tmp.cleanup()

    def test_daemon_cancels_child_via_cancel_file(self):
        import threading
        import time
        cf = runner.RUNS / "cancel" / "jx"
        threading.Timer(1.0, cf.write_text, args=("",)).start()
        t = time.time()
        with open(Path(self.tmp.name) / "log", "w") as log:
            rc = runner.run_job_process([sys.executable, "-c", "import time; time.sleep(60)"], "jx", 600, log, poll=0.3)
        self.assertEqual(rc, "cancelled")
        self.assertLess(time.time() - t, 12)
        self.assertFalse(cf.exists())

    def test_cancel_all_keeps_file_and_timeout_still_works(self):
        (runner.RUNS / "cancel" / "ALL").write_text("")
        with open(Path(self.tmp.name) / "log", "w") as log:
            rc = runner.run_job_process([sys.executable, "-c", "import time; time.sleep(60)"], "jy", 600, log, poll=0.2)
        self.assertEqual(rc, "cancelled")
        self.assertTrue((runner.RUNS / "cancel" / "ALL").exists())
        (runner.RUNS / "cancel" / "ALL").unlink()
        with open(Path(self.tmp.name) / "log", "w") as log:
            rc = runner.run_job_process([sys.executable, "-c", "import time; time.sleep(60)"], "jy", 0.5, log, poll=0.2)
        self.assertEqual(rc, "timeout")

    def test_job_cancels_itself(self):
        import threading
        ev = threading.Event()
        exits = []

        class Blocking(FakeBackend):
            def send(self, text, progress=None):
                ev.wait(20)
                from copilot_cli.backends.base import BackendError
                raise BackendError("unblocked")
        tmp = Path(self.tmp.name)
        src = tmp / "src"
        src.mkdir()
        jf = tmp / "j.json"
        jf.write_text(json.dumps({"id": "jc", "workspace": str(src), "requests": ["một", "hai"]}), encoding="utf-8")
        cf = runner.RUNS / "cancel" / "jc"
        old = (runner.CANCEL_POLL, runner._exit)
        runner.CANCEL_POLL = 0.2
        runner._exit = lambda code: (exits.append(code), ev.set())
        import copilot_cli.main as main_mod
        old_mb = main_mod.make_backend
        main_mod.make_backend = lambda cfg, args: Blocking()
        threading.Timer(1.0, cf.write_text, args=("",)).start()
        try:
            rc = runner.run_job(str(jf))
        finally:
            runner.CANCEL_POLL, runner._exit = old
            main_mod.make_backend = old_mb
        self.assertEqual(exits, [3])
        self.assertEqual(rc, 3)
        res = json.loads((runner.RUNS / "jc" / "result.json").read_text(encoding="utf-8"))
        self.assertEqual(res["error"], "cancelled")
        self.assertEqual(len(res["requests"]), 1)
        self.assertEqual(res["requests"][0]["error"], runner.CANCEL_ERROR)
        self.assertFalse(cf.exists())

    def _cancel_job(self, backend, patch_replace=False):
        import threading
        ev = threading.Event()
        exits = []
        tmp = Path(self.tmp.name)
        src = tmp / "src"
        src.mkdir(exist_ok=True)
        jf = tmp / "j.json"
        jf.write_text(json.dumps({"id": "jd", "workspace": str(src), "requests": ["một"]}), encoding="utf-8")
        cf = runner.RUNS / "cancel" / "jd"
        old = (runner.CANCEL_POLL, runner._exit, os.replace)
        runner.CANCEL_POLL = 0.2
        runner._exit = lambda code: (exits.append(code), ev.set())
        backend.ev = ev
        import copilot_cli.main as main_mod
        old_mb = main_mod.make_backend
        main_mod.make_backend = lambda cfg, args: backend
        if patch_replace:
            def bad(a, b):
                if cf.exists():
                    raise PermissionError("locked")
                return old[2](a, b)
            runner.os.replace = bad
        threading.Timer(1.0, cf.write_text, args=("",)).start()
        try:
            rc = runner.run_job(str(jf))
        finally:
            runner.CANCEL_POLL, runner._exit = old[0], old[1]
            runner.os.replace = old[2]
            main_mod.make_backend = old_mb
        return rc, exits, cf

    def test_cancel_never_closes_backend_from_another_thread(self):
        import threading

        class B(FakeBackend):
            closed_in = []

            def send(self, text, progress=None):
                self.ev.wait(20)
                from copilot_cli.backends.base import BackendError
                raise BackendError("unblocked")

            def close(self):
                B.closed_in.append(threading.current_thread() is threading.main_thread())
        rc, exits, cf = self._cancel_job(B())
        self.assertEqual(exits, [3])
        self.assertTrue(all(B.closed_in))

    def test_cancel_survives_result_write_failure(self):
        class B(FakeBackend):
            def send(self, text, progress=None):
                self.ev.wait(20)
                from copilot_cli.backends.base import BackendError
                raise BackendError("unblocked")
        rc, exits, cf = self._cancel_job(B(), patch_replace=True)
        self.assertEqual(exits, [3])
        self.assertFalse(cf.exists())
        res = json.loads((runner.RUNS / "jd" / "result.json").read_text(encoding="utf-8"))   # still valid JSON
        self.assertIn("requests", res)

    def test_cancel_all_warns(self):
        (runner.RUNS / "cancel" / "ALL").write_text("")
        import io, contextlib
        buf = io.StringIO()
        with open(Path(self.tmp.name) / "log", "w+") as log, contextlib.redirect_stdout(buf):
            runner.run_job_process([sys.executable, "-c", "import time; time.sleep(60)"], "jz", 600, log, poll=0.2)
            log.seek(0)
            self.assertIn("ALL", log.read())
        self.assertIn("ALL", buf.getvalue())

    def test_should_reload_decision(self):
        f = runner.should_reload
        self.assertFalse(f(100.0, [50.0, 99.0], None, 500.0))
        self.assertTrue(f(100.0, [50.0, 101.0], None, 500.0))
        self.assertFalse(f(100.0, [101.0], 480.0, 500.0))      # reloaded 20 s ago: no tight loop
        self.assertTrue(f(100.0, [101.0], 400.0, 500.0))
        self.assertFalse(f(100.0, [], None, 500.0))


if __name__ == "__main__":
    unittest.main()
