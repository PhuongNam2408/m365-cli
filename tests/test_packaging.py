"""Task P1: copilot.exe packaging files and the frozen entry point."""
import os
import re
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class Packaging(unittest.TestCase):
    def test_spec_lists_datas(self):
        spec = (ROOT / "packaging" / "copilot.spec").read_text(encoding="utf-8")
        for name in ("skills", "selectors.json", "config.example.json"):
            self.assertRegex(spec, r"['\"]" + re.escape(name) + r"['\"]", name)
        self.assertIn("collect_all('playwright')", spec)
        self.assertIn("copilot_cli", spec)
        self.assertIn("__main__.py", spec)
        self.assertRegex(spec, r"name\s*=\s*['\"]copilot['\"]")
        self.assertRegex(spec, r"console\s*=\s*True")
        self.assertNotIn("onefile", spec.lower())        # onedir build
        for rel in ("skills", "selectors.json", "config.example.json", "copilot_cli/__main__.py"):
            self.assertTrue((ROOT / rel).exists(), rel)

    def test_build_bat_command_lines(self):
        bat = (ROOT / "packaging" / "build_exe.bat").read_text(encoding="utf-8")
        self.assertIn("py -m pip install --upgrade pyinstaller", bat)
        self.assertIn("py -m PyInstaller --noconfirm packaging\\copilot.spec", bat)
        self.assertIn("dist\\copilot\\copilot.exe", bat)
        self.assertIn("exit /b", bat)

    def test_example_config_is_valid_json(self):
        import json
        cfg = json.loads((ROOT / "config.example.json").read_text(encoding="utf-8"))
        self.assertIn("copilot_url", cfg)

    def test_frozen_entry_imports(self):
        """PyInstaller runs __main__.py as a plain script: it must not use a relative import."""
        text = (ROOT / "copilot_cli" / "__main__.py").read_text(encoding="utf-8")
        self.assertNotRegex(text, r"^\s*from\s+\.", "relative import in the frozen entry")
        env = dict(os.environ, PYTHONPATH=str(ROOT), PYTHONUTF8="1")
        r = subprocess.run([sys.executable, str(ROOT / "copilot_cli" / "__main__.py"), "--help"],
                           cwd=str(ROOT.parent), env=env, capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("usage", r.stdout.lower())


if __name__ == "__main__":
    unittest.main()
