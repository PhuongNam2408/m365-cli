"""Final review I3: a session job stays inside its workspace copy. validate_job refuses -C/--workspace/--cwd values
that are absolute or contain '..' and a job-supplied --config; the REPL under M365_CLI_UNATTENDED=1 refuses a -C and
a /cd outside the folder the process started in (a subfolder is fine)."""
try:  # M365_HOME -> temp dir, before any m365_cli import (dotted and discover runs)
    from tests import _isolate  # noqa: F401
except ImportError:
    import _isolate  # noqa: F401
import contextlib
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from m365_cli import main as cli_main
from m365_cli import runner
from tests.test_session_repl import FakeBackend, ReplBase


def session_job(args=None, runs=None):
    job = {"id": "s1", "kind": "session", "workspace": "testdata/x"}
    if args is not None:
        job["args"] = args
    if runs is not None:
        job["runs"] = runs
    return job


class ValidateJobArgsTest(unittest.TestCase):
    BAD = [["-C", "/tmp/real_project"], ["-C", "../real_project"], ["-C", "app/../../real_project"],
           ["-C", "C:\\Users\\nam\\repo"], ["-CC:/repo"], ["-C/tmp/x"], ["-C", "\\\\server\\share"],
           ["--workspace", "/tmp/real_project"], ["--workspace=/tmp/real_project"], ["--cwd", ".."],
           ["--cwd=../x"], ["--work", "/tmp/x"], ["--cw=/tmp/x"],
           ["--config", "other.json"], ["--config=other.json"], ["--conf", "other.json"],
           ["--new", "-C", "/tmp/x"], ["--khong-co-tham-so-nay"]]
    GOOD = [[], ["-C", "khach_hang_A/app"], ["-C", "khach_hang_B\\app"], ["--workspace=sub"], ["--resume"],
            ["--new"], ["projects"], ["-p", "Trả lời đúng một dòng: MOT-LAN-8899"], ["-m", "Mo Hinh Khong Ton Tai 9000"],
            ["--help"]]

    def test_bad_args_are_refused_top_level_and_in_runs(self):
        for args in self.BAD:
            with self.subTest(args=args):
                with self.assertRaises(ValueError) as cm:
                    runner.validate_job(session_job(args=args))
                self.assertIn("args", str(cm.exception))
                with self.assertRaises(ValueError):
                    runner.validate_job(session_job(runs=[{"inputs": ["x"]}, {"args": args, "inputs": ["y"]}]))

    def test_good_args_are_accepted(self):
        for args in self.GOOD:
            with self.subTest(args=args):
                runner.validate_job(session_job(args=args))
                runner.validate_job(session_job(runs=[{"args": args, "inputs": ["x"]}]))

    def test_other_kinds_are_not_affected(self):
        runner.validate_job({"id": "a", "requests": ["x"], "args": ["-C", "/tmp/x"]})   # agent jobs have no CLI args


@contextlib.contextmanager
def inside(folder):
    old = os.getcwd()
    os.chdir(folder)
    try:
        yield
    finally:
        os.chdir(old)


def write_call(path, content):
    return f"[[TOOL write_file]]\npath: {path}\n[[CONTENT]]\n{content}\n[[END]]"


class UnattendedReplBoundsTest(ReplBase):
    def setUp(self):
        super().setUp()
        self.real = self.root / "real_project"            # a real folder next to the job's copy
        self.real.mkdir()
        (self.work / "khach_hang_A" / "app").mkdir(parents=True)
        (self.work / "khach_hang_A" / "app" / "README.md").write_text("Mã dự án: ALPHA-5521\n", encoding="utf-8")

    def run_unattended(self, inputs, be, argv=()):
        """The CLI as a session job runs it: started in the workspace copy, M365_CLI_UNATTENDED=1."""
        real_ui = cli_main.UnattendedTerminalUI

        def make_ui(model_name, auto_yes, unattended, workspace):    # its output into the captured stdout
            return real_ui(workspace, model_name=model_name, auto_yes=auto_yes, out=sys.stdout)
        with inside(self.work), mock.patch.dict(os.environ, {"M365_CLI_UNATTENDED": "1"}), \
                mock.patch.object(cli_main, "make_ui", make_ui):
            return self.run_cli(inputs, be, argv)

    def test_cd_to_an_absolute_real_folder_is_refused(self):
        """The review's reproduction: /cd /abs/real_project, then a write."""
        be = FakeBackend([write_call("PWNED.txt", "x"), "Xong."])
        rc, _ = self.run_unattended([f"/cd {self.real}", "tạo file PWNED.txt"], be)
        self.assertEqual(rc, 0)
        self.assertFalse((self.real / "PWNED.txt").exists())
        self.assertEqual(sorted(p.name for p in self.real.iterdir()), [])
        self.assertIn("M365_CLI_UNATTENDED=1", self.out)                # says why it refused
        self.assertTrue((self.work / "PWNED.txt").exists())             # the session stayed in its copy
        self.assertEqual(self.sessions(self.real), [])                  # no store for the real folder

    def test_cd_out_with_dotdot_is_refused(self):
        be = FakeBackend(["ok"])
        self.run_unattended(["/cd ..", "/project"], be)
        self.assertIn(f"Dự án: {self.work}\n", self.out)
        self.assertEqual(self.sessions(self.root), [])

    def test_cd_into_a_subfolder_still_works(self):
        be = FakeBackend(["[[TOOL read_file]]\npath: README.md\n[[END]]", "Mã dự án là ALPHA-5521."])
        rc, _ = self.run_unattended(["/cd khach_hang_A/app", "/project", "đọc README.md"], be)
        self.assertEqual(rc, 0)
        sub = self.work / "khach_hang_A" / "app"
        self.assertIn(f"Dự án: {sub}\n", self.out)
        self.assertIn("ALPHA-5521", be.sent[-1])
        self.assertEqual(len(self.sessions(sub)), 1)

    def test_dash_c_outside_the_start_folder_is_refused(self):
        be = FakeBackend(["ok"])
        rc, _ = self.run_unattended(["xin chào"], be, ["-C", str(self.real)])
        self.assertEqual(rc, 1)
        self.assertIn(str(self.real), self.out)
        self.assertEqual(be.sent, [])
        self.assertFalse((self.root / "user" / "projects").exists())    # no store was created
        rc, _ = self.run_unattended(["xin chào"], FakeBackend(["ok"]), ["-C", ".."])
        self.assertEqual(rc, 1)

    def test_dash_c_relative_inside_works(self):
        be = FakeBackend(["ok"])
        rc, _ = self.run_unattended(["/project"], be, ["-C", "khach_hang_A/app"])
        self.assertEqual(rc, 0)
        self.assertIn(f"Dự án: {self.work / 'khach_hang_A' / 'app'}\n", self.out)

    def test_interactive_cd_is_not_restricted(self):
        be = FakeBackend(["ok"])
        self.run_cli([f"/cd {self.real}", "/project"], be)
        self.assertIn(f"Dự án: {self.real}\n", self.out)


if __name__ == "__main__":
    unittest.main()
