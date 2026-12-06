"""Unattended runner: command guard and job execution with a scripted backend."""
import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from unittest import mock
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


class JobKinds(unittest.TestCase):
    """Task P1: job["kind"] = agent (default) | build_exe | session."""

    def setUp(self):
        from copilot_cli import paths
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

    def tearDown(self):
        for p in self.patches:
            p.stop()
        runner.RUNS = self.old_runs
        self.tmp.cleanup()

    def job(self, **fields):
        job = {"id": "k1", "workspace": str(self.src)}
        job.update(fields)
        jf = self.t / f"{job['id']}.json"
        jf.write_text(json.dumps(job), encoding="utf-8")
        return jf

    def result(self, jid="k1"):
        return json.loads((runner.RUNS / jid / "result.json").read_text(encoding="utf-8"))

    def script(self, replies):
        f = self.t / "fake.json"
        f.write_text(json.dumps({"replies": replies}), encoding="utf-8")
        return f

    def run_session_job(self, replies, **fields):
        env = {"COPILOT_CLI_FAKE_BACKEND": str(self.script(replies))}
        with mock.patch.dict(os.environ, env):
            rc = runner.run_job(str(self.job(kind="session", **fields)))
        return rc, self.result()

    # ------------------------------------------------------------ kind dispatch
    def test_kind_defaults_to_agent(self):
        import copilot_cli.main as main_mod
        with mock.patch.object(main_mod, "make_backend", lambda cfg, args: FakeBackend()):
            rc = runner.run_job(str(self.job(requests=["tạo hello.txt"])))
        self.assertEqual(rc, 0)
        res = self.result()
        self.assertEqual(res["requests"][0]["answer"], "Xong.")
        self.assertNotIn("kind", res)
        self.assertTrue((runner.RUNS / "k1" / "ws" / "hello.txt").exists())

    def test_agent_job_uses_shared_config_path(self):
        import copilot_cli.main as main_mod
        seen = []
        with mock.patch.object(main_mod, "make_backend", lambda cfg, args: seen.append(cfg) or FakeBackend()):
            runner.run_job(str(self.job(requests=["x"])))
        self.assertEqual(seen[0]["model"], "Auto")            # read from paths.config_path()

    # ------------------------------------------------------------ build_exe
    def test_build_exe_kind_runs_only_script(self):
        calls = []

        def fake_process(cmd, jid, timeout, log, cwd=None, env=None, poll=5.0, **kw):
            calls.append({"cmd": list(cmd), "timeout": timeout, "cwd": cwd})
            log.write("Building...\nDONE dist\\copilot\\copilot.exe\n")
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
        self.assertEqual(res["exe_path"], str(runner.APP_DIR / "dist" / "copilot" / "copilot.exe"))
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
        self.assertTrue((out / "ws" / "copilot_memory").is_dir())          # kept for the post-mortem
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
        from copilot_cli import paths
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
        """The guard is opt-in through COPILOT_CLI_UNATTENDED (the runner always sets it for session jobs)."""
        import copilot_cli.main as main_mod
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
        sdir = self.src / "copilot_memory" / "sessions" / "20260101-000000"
        sdir.mkdir(parents=True)
        (sdir / "session.json").write_text(json.dumps({"id": "20260101-000000", "chat_url": "old"}), encoding="utf-8")
        runs = [{"args": [], "inputs": ["một"], "timeout_min": 2, "kill_after_sec": 4},
                {"args": ["--new"], "inputs": ["hai"], "timeout_min": 2,
                 "before_run": [{"glob": "copilot_memory/sessions/*/session.json",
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
        info = json.loads((out / "ws" / "copilot_memory" / "sessions" / "20260101-000000" / "session.json")
                          .read_text(encoding="utf-8"))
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
