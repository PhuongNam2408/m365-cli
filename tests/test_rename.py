"""Task R1: the project is m365-cli (package m365_cli); copilot_cli is only a forwarding shim."""
try:  # M365_HOME -> temp dir, before any m365_cli import (dotted and discover runs)
    from tests import _isolate  # noqa: F401
except ImportError:
    import _isolate  # noqa: F401
try:  # M365_HOME -> temp dir (dotted and discover runs)
    from tests import _isolate  # noqa: F401
except ImportError:
    import _isolate  # noqa: F401
import os
import re
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OLD = re.compile(r"copilot-cli|copilot_cli|COPILOT_CLI_|CopilotCLI")


def _run(module, *args):
    env = dict(os.environ, PYTHONPATH=str(ROOT), PYTHONUTF8="1")
    return subprocess.run([sys.executable, "-m", module, *args], cwd=str(ROOT.parent), env=env,
                          capture_output=True, text=True, timeout=60)


class Rename(unittest.TestCase):
    def test_shim_forwards_to_m365_cli(self):
        old, new = _run("copilot_cli", "--help"), _run("m365_cli", "--help")
        self.assertEqual(new.returncode, 0, new.stderr)
        self.assertEqual((old.returncode, old.stdout), (new.returncode, new.stdout))
        self.assertEqual(sorted(p.name for p in (ROOT / "copilot_cli").iterdir() if p.suffix or p.is_dir()
                                if p.name != "__pycache__"), ["__init__.py", "__main__.py"])
        main = (ROOT / "copilot_cli" / "__main__.py").read_text(encoding="utf-8")
        self.assertIn("from m365_cli.main import main", main)

    def test_no_copilot_cli_strings_left(self):
        files = list((ROOT / "m365_cli").rglob("*.py")) + [p for p in (ROOT / "skills").rglob("*") if p.is_file()]
        files += [ROOT / "README.md"] + [p for p in (ROOT / "packaging").iterdir() if p.is_file()]
        files += [ROOT / "m365-cli.bat", ROOT / "copilot.bat", ROOT / "config.example.json", ROOT / "selectors.json"]
        bad = []
        for f in files:
            for n, line in enumerate(f.read_text(encoding="utf-8").splitlines(), 1):
                if OLD.search(line) and not re.search(r"đổi tên|tên cũ|sẽ bỏ|chuyển tiếp|lớp chuyển", line):
                    bad.append(f"{f.relative_to(ROOT)}:{n}: {line.strip()}")
        self.assertEqual(bad, [])

    def test_spec_builds_m365_cli_exe(self):
        spec = (ROOT / "packaging" / "m365-cli.spec").read_text(encoding="utf-8")
        self.assertFalse((ROOT / "packaging" / "copilot.spec").exists())
        self.assertRegex(spec, r"name\s*=\s*['\"]m365-cli['\"]")
        self.assertIn("m365_cli", spec)
        bat = (ROOT / "packaging" / "build_exe.bat").read_text(encoding="utf-8")
        self.assertIn("packaging\\m365-cli.spec", bat)
        self.assertIn("dist\\m365-cli\\m365-cli.exe", bat)
        from m365_cli import runner
        self.assertEqual(runner.resolve_session_exe(""), "")

    def test_daemon_job_command_uses_m365_cli(self):
        src = (ROOT / "m365_cli" / "runner.py").read_text(encoding="utf-8")
        self.assertIn('"-m", "m365_cli", "daemon"', src)
        self.assertIn('"-m", "m365_cli", "job"', src)
        self.assertIn('"-m", "m365_cli"]', src)
        self.assertIn("m365-cli daemon", src)
        from m365_cli import runner
        exe = runner.APP_DIR / "dist" / "m365-cli" / "m365-cli.exe"     # what build_exe produces
        self.assertEqual(runner.resolve_session_exe("dist/m365-cli/m365-cli.exe"), str(exe.resolve()))
        with self.assertRaises(ValueError):
            runner.resolve_session_exe("dist/copilot/copilot.exe")

    def test_bat_files(self):
        new = (ROOT / "m365-cli.bat").read_text(encoding="utf-8")
        self.assertIn("-m m365_cli", new)
        self.assertNotIn("copilot_cli", new)
        old = (ROOT / "copilot.bat").read_text(encoding="utf-8")
        self.assertRegex(old, r"m365-cli\.bat\"? %\*")
        self.assertLessEqual(len([l for l in old.splitlines() if l.strip()]), 3)

    def test_dotted_run_of_a_test_module_works_and_isolates_home(self):
        with __import__("tempfile").TemporaryDirectory() as h:
            env = {k: v for k, v in os.environ.items() if k not in ("M365_HOME", "M365_HOME_TEST_TMP")}
            env.update(HOME=h, USERPROFILE=h, PYTHONPATH=str(ROOT), M365_CLI_TEST_CHANNEL="chrome")
            r = subprocess.run([sys.executable, "-m", "unittest", "tests.test_packaging"], cwd=str(ROOT), env=env,
                               capture_output=True, text=True, timeout=120)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertFalse((Path(h) / ".m365").exists())

    def test_env_vars_renamed(self):
        for f in (ROOT / "m365_cli").rglob("*.py"):
            self.assertNotIn("COPILOT_CLI_", f.read_text(encoding="utf-8"), f.name)

    def test_user_dir_is_m365_home(self):
        import tempfile
        from unittest import mock
        from m365_cli import paths
        with tempfile.TemporaryDirectory() as d:
            with mock.patch.dict(os.environ, {"M365_HOME": str(Path(d) / "h")}):
                self.assertEqual(paths.user_dir(), (Path(d) / "h").resolve())   # %TEMP% may be 8.3 on Windows
                self.assertTrue((Path(d) / "h").is_dir())
            env = {k: v for k, v in os.environ.items() if k != "M365_HOME"}
            with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(Path, "home", lambda: Path(d)):
                self.assertEqual(paths.user_dir(), Path(d) / ".m365")


if __name__ == "__main__":
    unittest.main()
