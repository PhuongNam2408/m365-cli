"""Task P1: m365-cli.exe packaging files and the frozen entry point."""
try:  # M365_HOME -> temp dir, before any m365_cli import (dotted and discover runs)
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


class Packaging(unittest.TestCase):
    def test_spec_lists_datas(self):
        spec = (ROOT / "packaging" / "m365-cli.spec").read_text(encoding="utf-8")
        for name in ("skills", "selectors.json", "config.example.json"):
            self.assertRegex(spec, r"['\"]" + re.escape(name) + r"['\"]", name)
        self.assertIn("collect_all('playwright')", spec)
        self.assertIn("m365_cli", spec)
        self.assertIn("__main__.py", spec)
        self.assertRegex(spec, r"name\s*=\s*['\"]m365-cli['\"]")
        self.assertRegex(spec, r"console\s*=\s*True")
        self.assertNotIn("onefile", spec.lower())        # onedir build
        for rel in ("skills", "selectors.json", "config.example.json", "m365_cli/__main__.py"):
            self.assertTrue((ROOT / rel).exists(), rel)

    def test_build_bat_command_lines(self):
        bat = (ROOT / "packaging" / "build_exe.bat").read_text(encoding="utf-8")
        self.assertIn('-m pip install --upgrade pyinstaller', bat)
        self.assertIn('-m PyInstaller --noconfirm packaging\\m365-cli.spec', bat)
        self.assertIn("dist\\m365-cli\\m365-cli.exe", bat)
        self.assertIn("exit /b", bat)

    def test_bat_never_uses_py_launcher(self):
        bat = (ROOT / "packaging" / "build_exe.bat").read_text(encoding="utf-8")
        self.assertNotRegex(bat, r"(?im)^\s*py\s")
        self.assertNotIn("py -m", bat)
        i_env = bat.index("M365_PYTHON")
        i_venv = bat.index(".venv\\Scripts\\python.exe")
        i_plain = bat.index("python\"", i_venv)
        self.assertTrue(i_env < i_venv < i_plain)
        self.assertIn("import playwright.sync_api", bat)
        self.assertIn("exit /b 3", bat)
        self.assertIn("pip install playwright", bat)
        self.assertLess(bat.index("import playwright.sync_api"), bat.index("pip install --upgrade pyinstaller"))

    def test_example_config_is_valid_json(self):
        import json
        cfg = json.loads((ROOT / "config.example.json").read_text(encoding="utf-8"))
        self.assertIn("copilot_url", cfg)

    def test_frozen_entry_imports(self):
        """PyInstaller runs __main__.py as a plain script: it must not use a relative import."""
        text = (ROOT / "m365_cli" / "__main__.py").read_text(encoding="utf-8")
        self.assertNotRegex(text, r"^\s*from\s+\.", "relative import in the frozen entry")
        env = dict(os.environ, PYTHONPATH=str(ROOT), PYTHONUTF8="1")
        r = subprocess.run([sys.executable, str(ROOT / "m365_cli" / "__main__.py"), "--help"],
                           cwd=str(ROOT.parent), env=env, capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("usage", r.stdout.lower())


if __name__ == "__main__":
    unittest.main()
