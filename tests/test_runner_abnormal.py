"""Task 5: the daemon's unit_tests job, background session runs, before_run store-shaping steps, the abnormal_e2e plan."""
try:  # M365_HOME -> temp dir, before any m365_cli import (dotted and discover runs)
    from tests import _isolate  # noqa: F401
except ImportError:
    import _isolate  # noqa: F401
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unicodedata
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from m365_cli import paths, runner, scenarios
from tests import abnormal_helpers as H
from tests.test_runner import JobFixture

TINY_PASS = '''
import os, unittest

class T(unittest.TestCase):
    def test_a(self):
        self.assertNotIn("M365_CLI_TEST_CHANNEL", os.environ)
    def test_b(self):
        self.assertNotEqual(os.environ.get("M365_HOME"), os.environ.get("OUTER_HOME"))
        self.assertTrue(os.environ.get("M365_HOME"))
    @unittest.skip("x")
    def test_c(self):
        pass
'''
TINY_FAIL = '''
import unittest

class T(unittest.TestCase):
    def test_ok(self):
        pass
    def test_bad(self):
        self.fail("boom")
    def test_err(self):
        raise RuntimeError("kaput")
'''


class UnitTestsKind(JobFixture):
    def tiny_app(self, source):
        app = self.t / "app"
        (app / "tests").mkdir(parents=True)
        (app / "tests" / "test_tiny.py").write_text(source, encoding="utf-8")
        p = mock.patch.object(runner, "APP_DIR", app)
        p.start()
        self.addCleanup(p.stop)
        return app

    def run_it(self, **fields):
        env = {"M365_CLI_TEST_CHANNEL": "chrome", "OUTER_HOME": os.environ.get("M365_HOME", "")}
        with mock.patch.dict(os.environ, env):
            rc = runner.run_job(str(self.job(kind="unit_tests", **fields)))
        return rc, self.result()

    def test_R01_unit_tests_kind_runs_fixed_command(self):
        self.tiny_app(TINY_PASS)
        rc, res = self.run_it()
        self.assertEqual(rc, 0, res)
        self.assertEqual((res["rc"], res["ran"], res["failures"], res["errors"], res["skipped"]), (0, 3, 0, 0, 1))
        self.assertIsNone(res["error"])
        self.assertIn("Ran 3 tests", res["log_tail"])
        self.assertIn("Ran 3 tests", (runner.RUNS / "k1" / "unit_tests.log").read_text(encoding="utf-8"))

    def test_R01_failures_are_parsed_and_make_the_job_fail(self):
        self.tiny_app(TINY_FAIL)
        rc, res = self.run_it()
        self.assertEqual(rc, 1)
        self.assertEqual((res["ran"], res["failures"], res["errors"], res["skipped"]), (3, 1, 1, 0))
        self.assertTrue(res["error"])

    def test_R01_parse_summary(self):
        self.assertEqual(runner.parse_unittest_summary("x\nRan 707 tests in 90.1s\n\nOK (skipped=3)\n"),
                         {"ran": 707, "failures": 0, "errors": 0, "skipped": 3})
        self.assertEqual(runner.parse_unittest_summary("Ran 1 test in 0.1s\n\nFAILED (failures=2, errors=1, skipped=4)\n"),
                         {"ran": 1, "failures": 2, "errors": 1, "skipped": 4})
        self.assertEqual(runner.parse_unittest_summary("Traceback...\n"),
                         {"ran": None, "failures": None, "errors": None, "skipped": None})

    def test_R01_no_job_field_changes_the_command(self):
        for key in ("command", "args", "argv", "cmd"):
            with self.assertRaises(ValueError, msg=key):
                runner.validate_job({"id": "u1", "kind": "unit_tests", key: ["echo", "pwned"]})
        self.assertEqual(runner.validate_job({"id": "u1", "kind": "unit_tests"}), (60 + runner.TIMEOUT_SLACK_MIN) * 60.0)

    def test_R01_command_is_the_fixed_one(self):
        app = self.tiny_app(TINY_PASS)
        seen = {}

        def fake(cmd, jid, timeout, log, cwd=None, env=None, **kw):
            seen.update(cmd=list(cmd), cwd=cwd, timeout=timeout, env=env)
            log.write("Ran 0 tests in 0.0s\n\nOK\n")
            return 0
        with mock.patch.object(runner, "run_job_process", fake), mock.patch.dict(os.environ, {"M365_CLI_TEST_CHANNEL": "x"}):
            runner.run_job(str(self.job(kind="unit_tests")))
        self.assertEqual(seen["cmd"], [sys.executable, "-m", "unittest", "discover", "-s", "tests", "-q"])
        self.assertEqual(seen["cwd"], str(app))
        self.assertEqual(seen["timeout"], 3600.0)
        self.assertNotIn("M365_CLI_TEST_CHANNEL", seen["env"])


class BackgroundRuns(JobFixture):
    def test_R02_background_run_and_start_after(self):
        runs = [{"inputs": ["một"], "timeout_min": 2, "background": True},
                {"inputs": ["hai"], "timeout_min": 2, "start_after_sec": 1, "allow_rc": [0, 2]}]
        rc, res = self.run_session_job([{"sleep": 4, "text": "chậm"}, "nhanh"], runs=runs)
        out = runner.RUNS / "k1"
        self.assertEqual(len(res["runs"]), 2, res)
        a, b = res["runs"]
        self.assertTrue((out / "session_stdout_1.txt").exists())
        self.assertTrue((out / "session_stdout_2.txt").exists())
        self.assertEqual(a["rc"], 0, res)
        self.assertGreaterEqual(b["t_start"], a["t_start"] + 1.0)
        self.assertLess(b["t_start"], a["t_start"] + a["secs"])       # the second started while the first still ran
        self.assertEqual(b["rc"], 2)                                  # the profile is held by the first
        self.assertEqual(rc, 0, res)                                  # an allowed rc is not a failure
        self.assertIn("pid", (out / "session_stdout_2.txt").read_text(encoding="utf-8"))

    def test_R02_wait_profile_sec_starts_when_the_first_holds_the_profile(self):
        runs = [{"inputs": ["một"], "timeout_min": 2, "background": True},
                {"inputs": ["hai"], "timeout_min": 2, "wait_profile_sec": 60, "allow_rc": [2]}]
        rc, res = self.run_session_job([{"sleep": 6, "text": "chậm"}, "nhanh"], runs=runs)
        a, b = res["runs"]
        self.assertEqual((a["rc"], b["rc"]), (0, 2), res)
        self.assertLess(b["t_start"], a["t_start"] + a["secs"])       # started while the first was still busy
        self.assertEqual(rc, 0, res)

    def test_R02_profile_held_and_wait_cap(self):
        home = self.t / "h"
        (home / "logs").mkdir(parents=True)
        self.assertFalse(runner.profile_held(home))
        t = time.time()
        self.assertFalse(runner._wait_profile_held(home, 1.0, "k1"))      # cap: goes on anyway
        self.assertGreaterEqual(time.time() - t, 1.0)
        (home / "logs" / "m365-cli-20261208-100000-42.log").write_text(f"x {paths.PROFILE_HELD} P\n", encoding="utf-8")
        self.assertTrue(runner.profile_held(home))
        self.assertTrue(runner._wait_profile_held(home, 5.0, "k1"))

    def test_R02_unallowed_rc_fails_the_job(self):
        runs = [{"inputs": ["một"], "timeout_min": 2, "background": True},
                {"inputs": ["hai"], "timeout_min": 2, "start_after_sec": 1}]
        rc, res = self.run_session_job([{"sleep": 4, "text": "chậm"}, "nhanh"], runs=runs)
        self.assertEqual(rc, 1)
        self.assertIn("rc = 2", res["error"])

    def test_R02_validation(self):
        base = {"id": "a", "kind": "session", "workspace": "w"}
        good = [{"background": True}, {"start_after_sec": 0}, {"start_after_sec": 2.5}, {"allow_rc": [1, 2]}, {"wait_profile_sec": 30}]
        for run in good:
            runner.validate_job(dict(base, runs=[run]))
        for run in ({"background": "yes"}, {"start_after_sec": -1}, {"start_after_sec": "x"}, {"start_after_sec": True},
                    {"allow_rc": 2}, {"allow_rc": ["2"]}, {"allow_rc": [True]}, {"wait_profile_sec": 0}, {"wait_profile_sec": "x"}):
            with self.assertRaises(ValueError, msg=str(run)):
                runner.validate_job(dict(base, runs=[run]))

    def test_R02_job_timeout_covers_delays(self):
        job = {"id": "a", "kind": "session", "runs": [{"timeout_min": 1, "background": True},
                                                      {"timeout_min": 1, "start_after_sec": 120}]}
        self.assertEqual(runner.job_timeout(job), (2 + 2 + runner.TIMEOUT_SLACK_MIN) * 60.0)

    def test_R02_last_session_placeholder(self):
        runs = [{"inputs": ["một"], "timeout_min": 2},
                {"args": ["--resume", "@last_session"], "inputs": ["hai"], "timeout_min": 2}]
        rc, res = self.run_session_job(["a", "b"], runs=runs)
        sid = sorted((paths.project_store(runner.RUNS / "k1" / "ws", home=runner.RUNS / "k1" / "home") / "sessions").iterdir())[0].name
        self.assertEqual(res["runs"][1]["args"][-2:], ["--resume", sid])
        self.assertEqual(rc, 0, res)


def live_processes(marker: str) -> list:
    """Pids of running processes whose command line mentions marker (Linux /proc; elsewhere: unknown = [])."""
    out = []
    if not os.path.isdir("/proc"):
        return out
    for d in os.listdir("/proc"):
        if d.isdigit() and int(d) != os.getpid():
            try:
                with open(f"/proc/{d}/cmdline", "rb") as f:
                    cmd = f.read().decode("utf-8", "replace")
                with open(f"/proc/{d}/stat") as f:
                    zombie = f.read().rsplit(")", 1)[1].split()[0] == "Z"
            except OSError:
                continue
            if marker in cmd and not zombie:
                out.append(int(d))
    return out


class ConcurrentRunsStop(JobFixture):
    """Cancel and failure with several runs alive: every run stops, no process is left behind."""

    def test_C01_one_cancel_file_stops_every_run(self):
        flag = runner.StopFlag()
        cancel = runner.RUNS / "cancel"
        cancel.mkdir()
        sleeper = [sys.executable, "-c", "import time; time.sleep(120)"]
        results, logs = [], [open(self.t / f"l{i}", "w") for i in range(3)]
        self.addCleanup(lambda: [f.close() for f in logs])
        threads = [threading.Thread(target=lambda lg=lg: results.append(
            runner.run_job_process(sleeper, "kc", 600, lg, poll=0.2, stop=flag))) for lg in logs]
        for th in threads:
            th.start()
        time.sleep(0.5)
        (cancel / "kc").write_text("")
        t = time.time()
        for th in threads:
            th.join(30)
        self.assertEqual(results, ["cancelled"] * 3)
        self.assertLess(time.time() - t, 15)
        self.assertFalse((cancel / "kc").exists())                  # dropped once

    def test_C01_cancel_stops_a_job_with_a_background_run(self):
        replies = [{"sleep": 120, "text": "không bao giờ"}]
        runs = [{"inputs": ["một"], "timeout_min": 5, "background": True},
                {"inputs": ["hai"], "timeout_min": 5, "start_after_sec": 60, "allow_rc": [2]}]
        (runner.RUNS / "cancel").mkdir()
        t = time.time()

        def cancel_later():
            time.sleep(4)
            (runner.RUNS / "cancel" / "k1").write_text("")
        threading.Thread(target=cancel_later, daemon=True).start()
        rc, res = self.run_session_job(replies, runs=runs)
        self.assertEqual(rc, 3, res)
        self.assertLess(time.time() - t, 40)                          # not the 60 s start_after nor the 120 s reply
        self.assertEqual(res["error"], "cancelled")
        self.assertEqual(res["runs"][0]["rc"], "cancelled")
        self.assertEqual(len(res["runs"]), 1)                         # run 2 never started
        cfg = str(runner.RUNS / "k1" / "session_config.json")
        self.assertEqual(live_processes(cfg), [])

    def test_C02_job_failure_kills_the_live_background_run(self):
        replies = [{"sleep": 120, "text": "không bao giờ"}]
        runs = [{"inputs": ["một"], "timeout_min": 5, "background": True},
                {"inputs": ["hai"], "timeout_min": 5, "start_after_sec": 4,
                 "before_run": [{"write_text": "a.c/x.txt", "text": "x"}]}]       # a.c is a file: OSError in the job itself
        t = time.time()
        rc, res = self.run_session_job(replies, runs=runs)
        self.assertEqual(rc, 1, res)
        self.assertLess(time.time() - t, 40)
        self.assertTrue(res["error"], res)
        self.assertEqual([r["rc"] for r in res["runs"]], ["aborted"])
        cfg = str(runner.RUNS / "k1" / "session_config.json")
        self.assertEqual(live_processes(cfg), [])


class BeforeRunSteps(JobFixture):
    def setUp(self):
        super().setUp()
        self.ws = self.t / "w"
        self.store = self.t / "store"
        self.ws.mkdir()
        (self.store / "sessions" / "s1").mkdir(parents=True)

    def test_R03_before_run_write_text_encodings(self):
        text = "- Mã quy ước: QU-5531\r\n"
        steps = [{"write_text": "m365:MEMORY.md", "text": text, "encoding": "utf-16"},
                 {"write_text": "notes/a.txt", "text": text, "encoding": "cp1258"},
                 {"write_text": "b.txt", "text": text}]
        self.assertEqual(runner.apply_before_run(self.ws, steps, self.store), 3)
        self.assertEqual((self.store / "MEMORY.md").read_bytes(), text.encode("utf-16"))
        self.assertTrue((self.store / "MEMORY.md").read_bytes().startswith((b"\xff\xfe", b"\xfe\xff")))
        raw = (self.ws / "notes" / "a.txt").read_bytes()
        self.assertEqual(unicodedata.normalize("NFC", raw.decode("cp1258")), text)    # decomposed tone marks, as Windows writes them
        self.assertEqual((self.ws / "b.txt").read_bytes(), text.encode("utf-8"))

    def test_R04_before_run_corrupt_and_remove(self):
        sj = self.store / "sessions" / "s1" / "session.json"
        sj.write_text(json.dumps({"id": "s1", "title": "x" * 50}), encoding="utf-8")
        orig = sj.read_bytes()
        runner.apply_before_run(self.ws, [{"corrupt": "m365:sessions/*/session.json", "mode": "truncate_half"}], self.store)
        self.assertEqual(sj.read_bytes(), orig[:len(orig) // 2])
        with self.assertRaises(ValueError):
            json.loads(sj.read_text(encoding="utf-8"))
        sj.write_bytes(orig)
        runner.apply_before_run(self.ws, [{"corrupt": "m365:sessions/s1/session.json", "mode": "garbage"}], self.store)
        with self.assertRaises(ValueError):
            json.loads(sj.read_text(encoding="utf-8", errors="replace"))
        runner.apply_before_run(self.ws, [{"remove": "m365:sessions/s1"}], self.store)
        self.assertFalse((self.store / "sessions" / "s1").exists())
        runner.apply_before_run(self.ws, [{"remove": "m365:"}], self.store)       # the whole store
        self.assertFalse(self.store.exists())
        (self.ws / "x.txt").write_text("1")
        runner.apply_before_run(self.ws, [{"remove": "x.txt"}, {"remove": "missing.txt"}], self.store)
        self.assertFalse((self.ws / "x.txt").exists())

    def test_R04_paths_leaving_the_folders_are_rejected(self):
        outside = self.t / "outside.txt"
        outside.write_text("keep")
        for step in ({"remove": "../outside.txt"}, {"remove": "m365:../../outside.txt"}, {"remove": "/etc/passwd"},
                     {"remove": "C:\\Windows"}, {"remove": ""}, {"corrupt": "..\\outside.txt", "mode": "garbage"},
                     {"corrupt": "m365:../x", "mode": "garbage"}, {"write_text": "../o.txt", "text": "x"},
                     {"write_text": "m365:/abs.txt", "text": "x"}):
            with self.assertRaises(ValueError, msg=str(step)):
                runner.apply_before_run(self.ws, [step], self.store)
            with self.assertRaises(ValueError, msg="validate " + str(step)):
                runner.validate_job({"id": "a", "kind": "session", "workspace": "w", "runs": [{"before_run": [step]}]})
        self.assertEqual(outside.read_text(), "keep")

    def test_R04_links_leaving_the_folders_are_rejected(self):
        """Đường dẫn trông như nằm trong workspace nhưng đi qua link ra ngoài: kiểm bằng đường dẫn thật (resolve) trước
        khi ghi, làm hỏng hay xóa; không có gì bên ngoài bị đụng tới."""
        outside = self.t / "ngoai"
        outside.mkdir()
        (outside / "keep.txt").write_text("keep")
        try:
            (self.ws / "link").symlink_to(outside, target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest("không tạo được symlink ở đây (Windows cần quyền Developer Mode)")
        for step in ({"remove": "link/keep.txt"}, {"corrupt": "link/keep.txt", "mode": "garbage"},
                     {"write_text": "link/new.txt", "text": "x"}, {"glob": "link/*.txt", "json_set": {"a": 1}}):
            with self.assertRaises(ValueError, msg=str(step)):
                runner.apply_before_run(self.ws, [step], self.store)
        self.assertEqual(sorted(p.name for p in outside.iterdir()), ["keep.txt"])
        self.assertEqual((outside / "keep.txt").read_text(), "keep")
        self.assertEqual(runner.apply_before_run(self.ws, [{"remove": "link"}], self.store), 1)   # the link itself: ok
        self.assertFalse((self.ws / "link").exists())
        self.assertTrue((outside / "keep.txt").exists())

    def test_R04_step_shape_is_validated(self):
        def v(step):
            runner.validate_job({"id": "a", "kind": "session", "workspace": "w", "runs": [{"before_run": [step]}]})
        v({"write_text": "a.txt", "text": "x", "encoding": "utf-16"})
        v({"corrupt": "m365:sessions/*/session.json", "mode": "garbage"})
        v({"remove": "m365:"})
        v({"glob": "m365:x.json", "json_set": {"a": 1}})
        for bad in ({"write_text": "a.txt"}, {"write_text": "a.txt", "text": "x", "encoding": "ebcdic"},
                    {"write_text": 5, "text": "x"}, {"corrupt": "a", "mode": "melt"}, {"corrupt": "a"},
                    {"remove": 3}, {}, {"remove": "a", "write_text": "b", "text": "x"}):
            with self.assertRaises(ValueError, msg=str(bad)):
                v(bad)


class AbnormalPlan(unittest.TestCase):
    def test_R05_abnormal_plan_validates(self):
        self.assertIn("abnormal_e2e", scenarios.SUITES)
        cases = scenarios.suite_cases("abnormal_e2e")
        self.assertGreaterEqual(len(cases), 6)
        for case in cases:
            self.assertEqual(scenarios.validate_case(case, "abnormal_e2e"), [], case["id"])
            for exe in ("", r"dist\m365-cli\m365-cli.exe"):
                job = scenarios.make_job("abnormal_e2e", case, exe=exe, tag="r1")
                with mock.patch.object(runner, "resolve_session_exe", lambda e: e):   # a Windows path is not resolvable on Linux
                    self.assertGreater(runner.validate_job(job), 0, case["id"])
                self.assertEqual(job["kind"], "session")

    def test_R05_make_jobs_writes_the_suite(self):
        with tempfile.TemporaryDirectory() as d:
            r = subprocess.run([sys.executable, str(Path(runner.__file__).resolve().parents[1] / "devtools" / "make_jobs.py"),
                                "--suite", "abnormal_e2e", "--tag", "r1", "--out", d], capture_output=True, text=True,
                               encoding="utf-8")
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            files = sorted(Path(d).glob("*.json"))
            self.assertGreaterEqual(len(files), 6)
            for f in files:
                job = json.loads(f.read_text(encoding="utf-8"))
                runner.validate_job(job)
                self.assertTrue(job["id"].endswith("_r1"))

    def test_R05_every_case_covers_something_real(self):
        for case in scenarios.suite_cases("abnormal_e2e"):
            self.assertTrue(case["expect"].get("file_contains") or case["expect"].get("stdout_contains"), case["id"])


class ExpectationExtras(unittest.TestCase):
    """New check kinds: run_rc (exact exit code of run n), runs_ok honouring allow_rc, {{holder_pid}}."""

    def make(self, runs, stdout=None, logs=None):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        d = Path(self.tmp.name) / "j1"
        (d / "home" / "logs").mkdir(parents=True)
        (d / "ws").mkdir()
        (d / "job.json").write_text(json.dumps({"id": "j1", "kind": "session"}), encoding="utf-8")
        (d / "result.json").write_text(json.dumps({"id": "j1", "error": None, "runs": runs}), encoding="utf-8")
        for i, t in enumerate(stdout or [], 1):
            (d / f"session_stdout_{i}.txt").write_text(t, encoding="utf-8")
        for name, t in (logs or {}).items():
            (d / "home" / "logs" / name).write_text(t, encoding="utf-8")
        return d

    def test_run_rc(self):
        d = self.make([{"rc": 0, "allow_rc": []}, {"rc": 2, "allow_rc": [2]}])
        self.assertEqual(scenarios.check_expectations(d, {"run_rc": {"1": 0, "2": 2}}), [])
        fails = scenarios.check_expectations(d, {"run_rc": {"2": 1}})
        self.assertTrue(any("run_rc" in f for f in fails))
        self.assertTrue(any("run_rc" in f for f in scenarios.check_expectations(d, {"run_rc": {"3": 0}})))

    def test_runs_ok_honours_allow_rc(self):
        d = self.make([{"rc": 0}, {"rc": 2, "allow_rc": [2]}, {"rc": 1}])
        fails = scenarios.check_expectations(d, {})
        self.assertEqual(len(fails), 1)
        self.assertIn("lượt chạy 3", fails[0])

    def test_holder_pid_placeholder(self):
        logs = {"m365-cli-20261208-100000-4321.log": f"x {paths.PROFILE_HELD} P\n",
                "m365-cli-20261208-100010-777.log": "từ chối: Edge profile P đang được m365-cli khác dùng (pid 4321, ...)\n"}
        d = self.make([{"rc": 0}, {"rc": 2, "allow_rc": [2]}], ["", "m365-cli đang chạy ở cửa sổ khác (pid 4321, thư mục x)"], logs)
        exp = {"file_contains": {"@stdout:2": [r"\(pid {{holder_pid}},"]}}
        self.assertEqual(scenarios.check_expectations(d, exp), [])
        d2 = self.make([{"rc": 0}, {"rc": 2, "allow_rc": [2]}], ["", "cửa sổ khác (pid 999, thư mục x)"], logs)
        self.assertTrue(scenarios.check_expectations(d2, exp))

    def test_validate_expect_knows_run_rc(self):
        errs = scenarios._validate_expect({"run_rc": {"2": 2}, "project_untouched": True}, "w", top=True)
        self.assertEqual(errs, [])
        errs = scenarios._validate_expect({"run_rc": {"x": [2]}, "project_untouched": True}, "w", top=True)
        self.assertTrue(errs)


CHILD_PID = """
    import os, sys
    from tests.abnormal_helpers import barrier_wait, report
    barrier_wait(sys.argv[1], "me")
    report(sys.argv[2], {"pid": os.getpid()})
"""


class HelperPids(H.AbnormalCase):
    def test_barrier_reports_the_childs_own_pid(self):
        """On a Windows venv Popen's pid is the launcher's: tests compare with what the child saw (os.getpid())."""
        barrier, out = self.barrier(1), self.tmp / "pid.json"
        child = self.python(CHILD_PID, barrier.folder, out)
        barrier.release([child])
        self.assertEqual(H.read_report(out, child)["pid"], barrier.pid_of("me"))
        self.assertEqual(child.wait(), 0, child.output())


class LiveRegistryTest(JobFixture):
    def test_run_job_process_appends_its_popen_to_the_registry(self):
        """run_job_process(registry=live) thêm Popen của tiến trình con vào registry (để job lỗi giết được cây tiến trình
        của mọi lượt chạy đang sống)."""
        live = []
        with open(self.t / "out.txt", "w", encoding="utf-8") as lg:
            rc = runner.run_job_process([sys.executable, "-c", "pass"], "reg1", 60, lg, poll=0.2, registry=live)
        self.assertEqual(rc, 0)
        self.assertEqual(len(live), 1)
        self.assertIsInstance(live[0], subprocess.Popen)

    def test_job_failure_kills_every_registered_tree(self):
        """Job session lỗi giữa chừng (ngoại lệ ở lượt chạy sau): cây tiến trình đã đăng ký của lượt chạy nền đang sống
        bị giết (kill_tree), job báo lỗi."""
        proc = mock.Mock()
        proc.poll.return_value = None
        started = threading.Event()

        def fake(cmd, jid, timeout, log, cwd=None, env=None, stop=None, registry=None, **kw):
            registry.append(proc)
            started.set()
            stop.wait(30)
            return stop.reason
        calls = []

        def before(ws, steps, store):
            calls.append(1)
            if len(calls) == 2:
                started.wait(10)
                raise RuntimeError("before_run hỏng")
        runs = [{"inputs": ["một"], "timeout_min": 2, "background": True}, {"inputs": ["hai"], "timeout_min": 2}]
        with mock.patch.object(runner, "run_job_process", fake), mock.patch.object(runner, "apply_before_run", before), \
                mock.patch.object(runner, "kill_tree") as kt:
            rc, res = self.run_session_job(["x"], runs=runs)
        self.assertEqual(rc, 1, res)
        self.assertIn("before_run hỏng", res["error"])
        kt.assert_any_call(proc)


if __name__ == "__main__":
    unittest.main()
