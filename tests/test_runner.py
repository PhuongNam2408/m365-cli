"""Unattended runner: command guard and job execution with a scripted backend."""
try:  # M365_HOME -> temp dir, before any m365_cli import (dotted and discover runs)
    from tests import _isolate  # noqa: F401
except ImportError:
    import _isolate  # noqa: F401
import contextlib
import io
import json
import os
import sys
import tempfile
import time
import unittest
from unittest import mock
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from m365_cli import paths, runner
from m365_cli.runner import check_command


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
        from m365_cli.backends.base import BackendError  # noqa: F401
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            src = tmp / "src_ws"
            src.mkdir()
            jf = tmp / "j.json"
            jf.write_text(json.dumps({"id": "j", "workspace": str(src),
                                      "requests": [f"yc{i}" for i in range(n_requests)]}), encoding="utf-8")
            old_runs = runner.RUNS
            runner.RUNS = tmp / "runs"
            import m365_cli.main as main_mod
            old_mb = main_mod.make_backend
            main_mod.make_backend = lambda cfg, args: backend
            try:
                rc = runner.run_job(str(jf))
            finally:
                runner.RUNS = old_runs
                main_mod.make_backend = old_mb
            return rc, json.loads((tmp / "runs" / "j" / "result.json").read_text(encoding="utf-8"))

    def test_backend_error_does_not_abandon_job(self):
        from m365_cli.backends.base import BackendError
        be = ScriptedBackend([BackendError("boom"), "một", "hai"])
        rc, res = self.run_job(be, 3)
        self.assertEqual(rc, 0)
        self.assertIsNone(res["error"])
        self.assertEqual([r["answer"] for r in res["requests"]], ["", "một", "hai"])
        self.assertIn("boom", res["requests"][0]["error"])
        self.assertEqual(be.chats, 2)        # initial + after the failed request
        self.assertEqual(res["requests"][1]["model"], "Fake")

    def test_two_consecutive_backend_errors_stop_job(self):
        from m365_cli.backends.base import BackendError
        be = ScriptedBackend([BackendError("a"), BackendError("b"), "ba"])
        rc, res = self.run_job(be, 3)
        self.assertEqual(rc, 1)
        self.assertEqual(res["error"], "dừng: 2 yêu cầu liên tiếp lỗi backend")
        self.assertEqual(len(res["requests"]), 2)

    def test_error_streak_resets_after_success(self):
        from m365_cli.backends.base import BackendError
        be = ScriptedBackend([BackendError("a"), "ok", BackendError("b"), "ok2"])
        rc, res = self.run_job(be, 4)
        self.assertEqual(rc, 0)
        self.assertEqual(len(res["requests"]), 4)

    def test_model_limit_stops_job_immediately(self):
        from m365_cli.backends.base import ModelLimitError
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
            import m365_cli.main as main_mod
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
                from m365_cli.backends.base import BackendError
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
        import m365_cli.main as main_mod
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
        import m365_cli.main as main_mod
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
                from m365_cli.backends.base import BackendError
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
                from m365_cli.backends.base import BackendError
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


class JobFixture(unittest.TestCase):
    """Shared setup for job-kind tests (not collected as tests itself: it has none)."""

    def setUp(self):
        from m365_cli import paths
        self.tmp = tempfile.TemporaryDirectory()
        self.t = Path(self.tmp.name).resolve()
        self.src = self.t / "src_ws"
        (self.src / "Debug").mkdir(parents=True)
        (self.src / "a.c").write_text("int a;\n")
        (self.src / "Debug" / "big.o").write_text("x")
        self.cfg_file = self.t / "config.json"
        self.profile = self.t / "profile"
        self.cfg_file.write_text(json.dumps({"model": "Auto", "profile_dir": str(self.profile)}), encoding="utf-8")
        self.old_runs = runner.RUNS
        runner.RUNS = self.t / "runs"
        runner.RUNS.mkdir()
        self.patches = [mock.patch.object(paths, "config_path", lambda: self.cfg_file)]
        for p in self.patches:
            p.start()
        self.addCleanup(self.tmp.cleanup)       # after every cleanup a test adds (files it opened: Windows WinError 32)

    def tearDown(self):
        for p in self.patches:
            p.stop()
        runner.RUNS = self.old_runs

    def job(self, **fields):
        job = {"id": "k1", "workspace": str(self.src)}
        job.update(fields)
        jf = self.t / f"{job['id']}.json"
        jf.write_text(json.dumps(job), encoding="utf-8")
        return jf

    def result(self, jid="k1"):
        return json.loads((runner.RUNS / jid / "result.json").read_text(encoding="utf-8"))

    def script(self, replies, **options):
        f = self.t / "fake.json"
        f.write_text(json.dumps(dict(options, replies=replies)), encoding="utf-8")
        return f

    def run_session_job(self, replies, **fields):
        env = {"M365_CLI_FAKE_BACKEND": str(self.script(replies))}
        with mock.patch.dict(os.environ, env):
            rc = runner.run_job(str(self.job(kind="session", **fields)))
        return rc, self.result(fields.get("id", "k1"))



class JobKinds(JobFixture):
    """Task P1: job["kind"] = agent (default) | build_exe | session."""

    # ------------------------------------------------------------ kind dispatch
    def test_kind_defaults_to_agent(self):
        import m365_cli.main as main_mod
        with mock.patch.object(main_mod, "make_backend", lambda cfg, args: FakeBackend()):
            rc = runner.run_job(str(self.job(requests=["tạo hello.txt"])))
        self.assertEqual(rc, 0)
        res = self.result()
        self.assertEqual(res["requests"][0]["answer"], "Xong.")
        self.assertNotIn("kind", res)
        self.assertTrue((runner.RUNS / "k1" / "ws" / "hello.txt").exists())

    def test_agent_job_uses_shared_config_path(self):
        import m365_cli.main as main_mod
        seen = []
        with mock.patch.object(main_mod, "make_backend", lambda cfg, args: seen.append(cfg) or FakeBackend()):
            runner.run_job(str(self.job(requests=["x"])))
        self.assertEqual(seen[0]["model"], "Auto")            # read from paths.config_path()

    # ------------------------------------------------------------ build_exe
    def fake_dist(self, playwright=True, internal=True):
        """Point runner.APP_DIR at a temp tree that looks like a finished build; returns the app dir."""
        app = self.t / "app"
        dist = app / "dist" / "m365-cli"
        base = dist / "_internal" if internal else dist
        (base / "playwright").mkdir(parents=True) if playwright else base.mkdir(parents=True)
        (dist / "m365-cli.exe").write_text("MZ")
        p = mock.patch.object(runner, "APP_DIR", app)
        p.start()
        self.addCleanup(p.stop)
        return app

    def fake_help(self, rc=0, out="usage: m365-cli\n"):
        def run(cmd, **kw):
            self.help_calls.append({"cmd": list(cmd), **kw})
            return mock.Mock(returncode=rc, stdout=out, stderr="")
        self.help_calls = []
        p = mock.patch.object(runner.subprocess, "run", run)
        p.start()
        self.addCleanup(p.stop)

    def test_build_job_passes_runner_python(self):
        self.fake_dist()
        self.fake_help()
        envs = []

        def fake_process(cmd, jid, timeout, log, cwd=None, env=None, **kw):
            envs.append(env)
            return 0
        with mock.patch.object(runner, "run_job_process", fake_process):
            rc = runner.run_job(str(self.job(kind="build_exe")))
        self.assertEqual(rc, 0, self.result())
        self.assertEqual(envs[0]["M365_PYTHON"], sys.executable)

    def test_job_fields_cannot_override_build_python(self):
        self.fake_dist()
        self.fake_help()
        envs = []

        def fake_process(cmd, jid, timeout, log, cwd=None, env=None, **kw):
            envs.append((list(cmd), env))
            return 0
        evil = {"env": {"M365_PYTHON": "evil.exe"}, "python": "evil.exe", "M365_PYTHON": "evil.exe"}
        with mock.patch.object(runner, "run_job_process", fake_process):
            runner.run_job(str(self.job(kind="build_exe", **evil)))
        cmd, env = envs[0]
        self.assertEqual(env["M365_PYTHON"], sys.executable)
        self.assertNotIn("evil.exe", " ".join(cmd))

    def test_build_job_fails_without_playwright_in_bundle(self):
        self.fake_dist(playwright=False)
        self.fake_help()
        with mock.patch.object(runner, "run_job_process", lambda cmd, jid, timeout, log, **kw: 0):
            rc = runner.run_job(str(self.job(kind="build_exe")))
        self.assertEqual(rc, 1)
        self.assertIn("Bản build thiếu Playwright", self.result()["error"])
        self.assertEqual(self.help_calls, [])

    def test_build_job_runs_exe_help(self):
        app = self.fake_dist()
        self.fake_help(rc=0, out="usage: m365-cli [-h]\n")
        with mock.patch.object(runner, "run_job_process", lambda cmd, jid, timeout, log, **kw: 0):
            rc = runner.run_job(str(self.job(kind="build_exe")))
        self.assertEqual(rc, 0, self.result())
        res = self.result()
        self.assertEqual(res["exe_help_rc"], 0)
        self.assertIn("usage", res["exe_help_tail"])
        self.assertEqual(self.help_calls[0]["cmd"], [str(app / "dist" / "m365-cli" / "m365-cli.exe"), "--help"])
        self.assertEqual(self.help_calls[0]["timeout"], 60)
        self.fake_help(rc=1, out="boom\n")
        with mock.patch.object(runner, "run_job_process", lambda cmd, jid, timeout, log, **kw: 0):
            rc = runner.run_job(str(self.job(kind="build_exe", id="k2")))
        self.assertEqual(rc, 1)
        res = self.result("k2")
        self.assertEqual(res["exe_help_rc"], 1)
        self.assertEqual(res["error"], "m365-cli.exe không chạy được (--help rc 1)")

    def test_build_exe_kind_runs_only_script(self):
        self.fake_dist()
        self.fake_help()
        calls = []

        def fake_process(cmd, jid, timeout, log, cwd=None, env=None, poll=5.0, **kw):
            calls.append({"cmd": list(cmd), "timeout": timeout, "cwd": cwd})
            log.write("Building...\nDONE dist\\m365-cli\\m365-cli.exe\n")
            return 0
        evil = {"command": "calc.exe", "cmd": ["calc.exe"], "script": "evil.bat", "exe": "evil.exe"}
        with mock.patch.object(runner, "run_job_process", fake_process):
            rc = runner.run_job(str(self.job(kind="build_exe", timeout_min=1, **evil)))
        self.assertEqual(rc, 0)
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]["cmd"], ["cmd", "/c", str(runner.APP_DIR / "packaging" / "build_exe.bat")])
        self.assertEqual(calls[0]["timeout"], 30 * 60)         # fixed, not the job's timeout_min
        self.assertEqual(Path(calls[0]["cwd"]), runner.APP_DIR)
        res = self.result()
        self.assertEqual(res["rc"], 0)
        self.assertEqual(res["exe_path"], str(runner.APP_DIR / "dist" / "m365-cli" / "m365-cli.exe"))
        self.assertIn("DONE", res["log_tail"])
        self.assertIsNone(res["error"])

    def test_build_exe_failure_is_reported(self):
        with mock.patch.object(runner, "run_job_process", lambda cmd, jid, timeout, log, **kw: 2):
            rc = runner.run_job(str(self.job(kind="build_exe")))
        self.assertEqual(rc, 1)
        self.assertEqual(self.result()["rc"], 2)
        self.assertTrue(self.result()["error"])

    def test_unknown_kind_is_an_error(self):
        rc = runner.run_job(str(self.job(kind="rm_rf")))
        self.assertEqual(rc, 1)
        self.assertIn("rm_rf", self.result()["error"])

    def test_daemon_timeout_per_kind(self):
        self.assertEqual(runner.job_timeout({"timeout_min": 7}), 7 * 60)
        self.assertEqual(runner.job_timeout({}), 45 * 60)
        self.assertEqual(runner.job_timeout({"kind": "build_exe", "timeout_min": 1}), (30 + 2) * 60)
        runs = {"kind": "session", "runs": [{"timeout_min": 5}, {}], "timeout_min": 10}
        self.assertEqual(runner.job_timeout(runs), (5 + 10 + 2) * 60)

    # ------------------------------------------------------------ session
    def test_session_kind_feeds_inputs(self):
        rc, res = self.run_session_job(["Chào từ bản giả lập."], inputs=["xin chào"], timeout_min=2,
                                       exclude=["Debug"], env_yes=True)
        self.assertEqual(rc, 0, res)
        out = runner.RUNS / "k1"
        text = (out / "session_stdout.txt").read_text(encoding="utf-8")
        self.assertIn("Chào từ bản giả lập.", text)
        self.assertEqual(text, (out / "session_stdout_1.txt").read_text(encoding="utf-8"))
        self.assertTrue((paths.project_store(out / "ws", home=out / "home") / "sessions").is_dir())   # kept for the post-mortem
        self.assertFalse((out / "ws" / "copilot_memory").exists())         # nothing written into the project copy
        self.assertFalse((out / "ws" / "Debug").exists())                  # excluded from the copy
        self.assertFalse((self.src / "copilot_memory").exists())           # original untouched
        self.assertEqual(res["rc"], 0)
        self.assertEqual(res["inputs"], ["xin chào", "/exit"])
        self.assertEqual(len(res["runs"]), 1)
        self.assertEqual(res["runs"][0]["rc"], 0)
        self.assertEqual(res["runs"][0]["inputs"], ["xin chào", "/exit"])
        self.assertIn("Chào từ bản giả lập.", res["stdout_tail"])
        self.assertIsNone(res["error"])

    def test_session_config_carries_resolved_profile_dir(self):
        rc, res = self.run_session_job(["ok"], inputs=["hi"])
        self.assertEqual(rc, 0, res)
        cfg = json.loads((runner.RUNS / "k1" / "session_config.json").read_text(encoding="utf-8"))
        self.assertEqual(cfg["profile_dir"], str(self.profile))
        self.assertTrue(os.path.isabs(cfg["profile_dir"]))
        self.assertEqual(cfg["model"], "Auto")                              # the rest of the daemon's config
        self.assertEqual(res["runs"][0]["args"][:2], ["--config", str(runner.RUNS / "k1" / "session_config.json")])

    def test_session_profile_falls_back_to_resolved_default(self):
        from m365_cli import paths
        self.cfg_file.write_text(json.dumps({"profile_dir": ""}), encoding="utf-8")
        with mock.patch.object(paths, "user_dir", lambda: self.t / "user"):
            self.profile = paths.profile_dir({}).resolve()
            rc, res = self.run_session_job(["ok"], inputs=["hi"])
        cfg = json.loads((runner.RUNS / "k1" / "session_config.json").read_text(encoding="utf-8"))
        self.assertEqual(cfg["profile_dir"], str(self.profile))

    def test_session_args_and_yes_flag(self):
        rc, res = self.run_session_job(["ok"], inputs=["hi"], env_yes=True, args=["--shell", "bash"])
        args = res["runs"][0]["args"]
        self.assertIn("--yes", args)
        self.assertEqual(args[-2:], ["--shell", "bash"])
        rc, res = self.run_session_job(["ok"], id="k2", inputs=["hi"])
        self.assertNotIn("--yes", self.result("k2")["runs"][0]["args"])

    def test_unattended_session_refuses_blocked_command(self):
        replies = ["[[TOOL run_command]]\ncommand: python -c \"open('pwned.txt','w')\"\n[[END]]",
                   "[[TOOL run_command]]\ncommand: echo ok > allowed.txt\n[[END]]",
                   "[[TOOL write_file]]\npath: new.txt\n[[CONTENT]]\nhello\n[[END]]",
                   "Xong."]
        rc, res = self.run_session_job(replies, inputs=["làm đi"], env_yes=True)
        self.assertEqual(rc, 0, res)
        ws = runner.RUNS / "k1" / "ws"
        text = (runner.RUNS / "k1" / "session_stdout.txt").read_text(encoding="utf-8")
        self.assertIn("Lệnh bị chặn", text)
        self.assertIn(runner.GUARD_HINT[:30], text)
        self.assertFalse((ws / "pwned.txt").exists())                       # refused, never executed
        self.assertTrue((ws / "allowed.txt").exists())                      # allowlisted command auto-approved
        self.assertEqual((ws / "new.txt").read_text(encoding="utf-8").strip(), "hello")   # edit auto-approved

    def test_session_without_unattended_env_is_not_guarded(self):
        """The guard is opt-in through M365_CLI_UNATTENDED (the runner always sets it for session jobs)."""
        import m365_cli.main as main_mod
        ui = main_mod.make_ui(lambda: "", auto_yes=False, unattended=False, workspace=self.t)
        self.assertEqual(type(ui).__name__, "TerminalUI")
        ui = main_mod.make_ui(lambda: "", auto_yes=False, unattended=True, workspace=self.t)
        ui.out = io.StringIO()
        ok, why = ui.confirm("command", "Chạy lệnh", "Remove-Item x")
        self.assertFalse(ok)
        self.assertIn("Lệnh bị chặn", why)
        ok, _ = ui.confirm("command", "Chạy lệnh", "dir")
        self.assertTrue(ok)
        ok, _ = ui.confirm("edit", "Sửa a.c", "+x")
        self.assertTrue(ok)
        self.assertIn("Lệnh bị chặn", ui.out.getvalue())

    def test_session_multi_run_kill_and_before_run(self):
        runs = [{"args": [], "inputs": ["một"], "timeout_min": 2, "kill_after_sec": 4},
                {"args": ["--new"], "inputs": ["hai"], "timeout_min": 2,
                 "before_run": [{"glob": "m365:sessions/*/session.json",
                                 "json_set": {"chat_url": "https://copilot/x"}}]}]
        rc, res = self.run_session_job(["Trả lời."], runs=runs)
        out = runner.RUNS / "k1"
        self.assertEqual([r["rc"] for r in res["runs"]], ["killed", 0])
        self.assertEqual(res["runs"][0]["inputs"], ["một"])                   # no /exit when killed
        self.assertEqual(res["runs"][1]["inputs"], ["hai", "/exit"])
        self.assertTrue((out / "session_stdout_1.txt").exists())
        self.assertTrue((out / "session_stdout_2.txt").exists())
        self.assertFalse((out / "session_stdout.txt").exists())               # only for a single run
        self.assertEqual(rc, 0)                                               # a requested kill is not a failure
        store = paths.project_store(out / "ws", home=out / "home")
        first = sorted((store / "sessions").glob("*/session.json"))[0]        # run 1's session (ids sort by time)
        info = json.loads(first.read_text(encoding="utf-8"))
        self.assertEqual(info["chat_url"], "https://copilot/x")               # applied before run 2

    def test_before_run_json_set_helper(self):
        ws = self.t / "w"
        (ws / "d1").mkdir(parents=True)
        (ws / "d2").mkdir()
        (ws / "d1" / "s.json").write_text('{"a": 1}', encoding="utf-8")
        (ws / "d2" / "s.json").write_text('{"b": 2}', encoding="utf-8")
        (ws / "bad.json").write_text("not json", encoding="utf-8")
        n = runner.apply_before_run(ws, [{"glob": "d*/s.json", "json_set": {"a": 9}}])
        self.assertEqual(n, 2)
        self.assertEqual(json.loads((ws / "d1" / "s.json").read_text(encoding="utf-8")), {"a": 9})
        self.assertEqual(json.loads((ws / "d2" / "s.json").read_text(encoding="utf-8")), {"b": 2, "a": 9})
        for bad in ("../x/*.json", "/etc/*.json", "C:\\x\\*.json"):
            with self.assertRaises(ValueError):
                runner.apply_before_run(ws, [{"glob": bad, "json_set": {"a": 1}}])

    def test_session_timeout_is_recorded(self):
        fields = {"inputs": ["x"], "timeout_min": 0.05}
        replies = [{"sleep": 30, "text": "late"}]
        rc, res = self.run_session_job(replies, **fields)
        self.assertEqual(res["runs"][0]["rc"], "timeout")
        self.assertEqual(rc, 1)
        self.assertTrue(res["error"])


def _pid_alive(pid: int) -> bool:
    try:
        with open(f"/proc/{pid}/stat") as f:
            return f.read().rsplit(")", 1)[1].split()[0] != "Z"      # a zombie is dead
    except OSError:
        return False


class ProcessTrees(unittest.TestCase):
    """Kills take the whole process tree; stdin cannot block the timeout."""

    def tree(self, tmp):
        pidfile = Path(tmp) / "grandchild.pid"
        grand = ("import os,time;open(r'%s','w').write(str(os.getpid()));time.sleep(120)" % pidfile)
        code = ("import subprocess,sys,time;subprocess.Popen([sys.executable,'-c',%r]);time.sleep(120)" % grand)
        return [sys.executable, "-c", code], pidfile

    def grandchild_pid(self, pidfile):
        for _ in range(100):
            if pidfile.exists() and pidfile.read_text():
                return int(pidfile.read_text())
            time.sleep(0.1)
        self.fail("grandchild did not start")

    def check_tree_dies(self, **kw):
        with tempfile.TemporaryDirectory() as tmp:
            cmd, pidfile = self.tree(tmp)
            with open(Path(tmp) / "log", "w") as log:
                import threading
                res = []
                th = threading.Thread(target=lambda: res.append(runner.run_job_process(cmd, "tree", 600, log, poll=0.2, **kw)))
                th.start()
                gpid = self.grandchild_pid(pidfile)
                th.join(30)
            self.assertFalse(th.is_alive())
            for _ in range(50):
                if not _pid_alive(gpid):
                    break
                time.sleep(0.1)
            self.assertFalse(_pid_alive(gpid), "grandchild survived")
            return res[0]

    @unittest.skipIf(os.name == "nt", "POSIX process groups")
    def test_kill_after_kills_grandchild(self):
        self.assertEqual(self.check_tree_dies(kill_after=2), "killed")

    @unittest.skipIf(os.name == "nt", "POSIX process groups")
    def test_timeout_kills_grandchild(self):
        with tempfile.TemporaryDirectory() as tmp:
            cmd, pidfile = self.tree(tmp)
            with open(Path(tmp) / "log", "w") as log:
                rc = runner.run_job_process(cmd, "tree2", 2, log, poll=0.2)
            self.assertEqual(rc, "timeout")
            gpid = self.grandchild_pid(pidfile)
            for _ in range(50):
                if not _pid_alive(gpid):
                    break
                time.sleep(0.1)
            self.assertFalse(_pid_alive(gpid), "grandchild survived the timeout")

    def test_windows_uses_taskkill_tree(self):
        """Windows: taskkill /T, started in its own process group without a console, so the user's Ctrl+C cannot
        kill taskkill itself; a Ctrl+C meanwhile does not cut the kill short (raised once it is done)."""
        self.assertEqual(runner.taskkill_command(123), ["taskkill", "/F", "/T", "/PID", "123"])
        calls, events = [], []

        class Killer:
            def __init__(self, cmd, **kw):
                calls.append((cmd, kw))
                self.waits = 0

            def wait(self, timeout=None):
                self.waits += 1
                if self.waits == 1:
                    raise KeyboardInterrupt        # the user presses Ctrl+C while taskkill runs
                events.append("taskkill done")
                return 0

            def kill(self):
                events.append("taskkill killed")

        class P:
            pid = 123
            def kill(self): events.append("shell killed")
            def wait(self, timeout=None): return 0
        with mock.patch.object(runner.os, "name", "nt"), mock.patch.object(runner.subprocess, "Popen", Killer):
            with self.assertRaises(KeyboardInterrupt):
                runner.kill_tree(P())
        self.assertEqual(calls[0][0], ["taskkill", "/F", "/T", "/PID", "123"])
        self.assertEqual(calls[0][1]["creationflags"] & 0x200, 0x200)             # CREATE_NEW_PROCESS_GROUP
        self.assertEqual(calls[0][1]["creationflags"] & 0x08000000, 0x08000000)   # CREATE_NO_WINDOW
        self.assertEqual(events, ["taskkill done", "shell killed"])

    def test_large_stdin_to_stalled_child_cannot_block_timeout(self):
        t = time.time()
        with tempfile.TemporaryDirectory() as tmp, open(Path(tmp) / "log", "w") as log:
            rc = runner.run_job_process([sys.executable, "-c", "import time; time.sleep(120)"], "big", 1.5, log,
                                        poll=0.2, stdin_text="x" * 200_000)
        self.assertEqual(rc, "timeout")
        self.assertLess(time.time() - t, 20)


class JobValidation(JobFixture):
    """Malformed jobs, the exe restriction and the unattended crash prompt (reuses the JobKinds fixture)."""

    def test_validate_job_rejects_malformed(self):
        bad = [[], {"id": 5}, {"id": "a", "timeout_min": "abc"}, {"id": "a", "kind": "x"},
               {"id": "a", "kind": "session", "runs": ["x"]}, {"id": "a", "kind": "session", "runs": []},
               {"id": "a", "kind": "session", "runs": [{"timeout_min": "abc"}]},
               {"id": "a", "kind": "session", "runs": [{"inputs": "x"}]},
               {"id": "a", "kind": "session", "exe": "/bin/sh"}]
        for job in bad:
            with self.assertRaises(ValueError, msg=str(job)):
                runner.validate_job(job)
        self.assertEqual(runner.validate_job({"id": "a", "timeout_min": 3}), 180)

    def test_daemon_survives_malformed_job(self):
        for d in ("queue", "running", "done"):
            (runner.RUNS / d).mkdir(exist_ok=True)
        (runner.RUNS / "queue" / "bad.json").write_text(
            json.dumps({"id": "bad1", "kind": "session", "timeout_min": "abc", "inputs": ["x"]}), encoding="utf-8")
        real = runner._reject_job

        def reject_then_stop(*a):
            real(*a)
            (runner.RUNS / "STOP").write_text("")
        with mock.patch.object(runner, "tool_env", lambda: ({}, [], {"cmake": "x", "ninja": "x"})), \
                mock.patch.object(runner, "should_reload", lambda *a: False), \
                mock.patch.object(runner, "_reject_job", reject_then_stop), \
                contextlib.redirect_stdout(io.StringIO()):
            rc = runner.daemon(poll_secs=0.1)
        self.assertEqual(rc, 0)
        self.assertTrue((runner.RUNS / "done" / "bad.json.invalid").exists())
        self.assertFalse(list((runner.RUNS / "running").glob("*")))
        res = self.result("bad1")
        self.assertIn("timeout_min", res["error"])

    def test_unsafe_job_ids_are_rejected_and_daemon_keeps_running(self):
        ids = ["a/b", "..", ".", "_console", "queue", "a\\b", ""]
        for i in ids:
            with self.assertRaises(ValueError, msg=repr(i)):
                runner.validate_job({"id": i})
        runner.validate_job({"id": "ok-1.2_x"})
        for d in ("queue", "running", "done"):
            (runner.RUNS / d).mkdir(exist_ok=True)
        for n, i in enumerate(ids):
            (runner.RUNS / "queue" / f"j{n}.json").write_text(json.dumps({"id": i}), encoding="utf-8")
        real = runner._reject_job
        seen = []

        def reject(*a):
            real(*a)
            seen.append(a[0].name)
            if len(seen) == len(ids):
                (runner.RUNS / "STOP").write_text("")
        before = {p for p in self.t.rglob("*")}
        with mock.patch.object(runner, "tool_env", lambda: ({}, [], {"cmake": "x", "ninja": "x"})), \
                mock.patch.object(runner, "should_reload", lambda *a: False), \
                mock.patch.object(runner, "_reject_job", reject), \
                contextlib.redirect_stdout(io.StringIO()):
            rc = runner.daemon(poll_secs=0.1)
        self.assertEqual(rc, 0)
        self.assertEqual(len(seen), len(ids))
        self.assertFalse(list((runner.RUNS / "running").glob("*")))
        self.assertEqual(len(list((runner.RUNS / "done").glob("*.invalid"))), len(ids))
        self.assertEqual(len(list((runner.RUNS / "done").glob("*.invalid.error.json"))), len(ids))
        new = {p for p in self.t.rglob("*")} - before
        for p in new:
            self.assertTrue(runner.RUNS in p.parents, f"written outside testruns/: {p}")
        self.assertFalse((self.t / "result.json").exists())
        self.assertFalse((runner.RUNS / "result.json").exists())

    def test_session_exe_must_be_copilot_exe_inside_app_dir(self):
        app = runner.APP_DIR
        ok = app / "dist" / "m365-cli" / "M365-CLI.EXE"
        self.assertEqual(runner.resolve_session_exe(""), "")
        self.assertEqual(runner.resolve_session_exe(str(ok)), str(ok.resolve()))
        self.assertEqual(runner.resolve_session_exe("dist/m365-cli/m365-cli.exe"),
                         str((app / "dist" / "m365-cli" / "m365-cli.exe").resolve()))
        for bad in ("/bin/sh", str(app / "evil.exe"), str(app.parent / "m365-cli.exe"),
                    str(app / ".." / "m365-cli.exe"), "C:\\Windows\\System32\\m365-cli.exe", "m365-cli.exe.bat"):
            with self.assertRaises(ValueError, msg=bad):
                runner.resolve_session_exe(bad)

    def test_session_job_with_foreign_exe_fails_before_running(self):
        def boom(*a, **kw):
            raise AssertionError("must not run")
        with mock.patch.object(runner, "run_job_process", boom):
            rc = runner.run_job(str(self.job(kind="session", exe="/bin/sh", inputs=["x"])))
        self.assertEqual(rc, 1)
        res = self.result()
        self.assertIn("m365-cli.exe", res["error"])
        self.assertEqual(res["runs"], [])

    def test_unattended_crash_does_not_ask_and_resume_reopens(self):
        first = {"args": [], "inputs": ["một"], "timeout_min": 2, "kill_after_sec": 4}
        rc, res = self.run_session_job(["Trả lời."], runs=[first, {"inputs": ["hai"], "timeout_min": 2}])
        self.assertEqual(rc, 0, res)
        r2 = res["runs"][1]["stdout_tail"]
        self.assertNotIn("[Y/n]", r2)
        self.assertIn("--resume", r2)                                         # the Vietnamese status line
        self.assertIn("Trả lời.", r2)                                         # "hai" was a real request
        sessions = list((paths.project_store(runner.RUNS / "k1" / "ws", home=runner.RUNS / "k1" / "home") / "sessions").iterdir())
        self.assertEqual(len(sessions), 2)                                    # crashed one + a new one

    def test_unattended_resume_reopens_crashed_session(self):
        first = {"inputs": ["một"], "timeout_min": 2, "kill_after_sec": 4}
        rc, res = self.run_session_job(["Trả lời."], id="k3", runs=[first, {"args": ["--resume"], "inputs": ["hai"],
                                                                         "timeout_min": 2}])
        self.assertEqual(rc, 0, res)
        self.assertIn("Không mở lại được cuộc chat cũ", self.result("k3")["runs"][1]["stdout_tail"])
        sessions = list((paths.project_store(runner.RUNS / "k3" / "ws", home=runner.RUNS / "k3" / "home") / "sessions").iterdir())
        self.assertEqual(len(sessions), 1)                                    # the crashed session was continued
