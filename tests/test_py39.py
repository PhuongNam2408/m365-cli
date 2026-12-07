"""Task R8: the package must keep running on Python 3.9 (no Path.write_text(newline=...), no 3.10+ syntax)."""
try:  # M365_HOME -> temp dir, before any m365_cli import (dotted and discover runs)
    from tests import _isolate  # noqa: F401
except ImportError:
    import _isolate  # noqa: F401
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from m365_cli import paths

PY39 = "/root/.local/bin/python3.9" if os.path.exists("/root/.local/bin/python3.9") else shutil.which("python3.9")

IMPORT_ALL = r"""
import importlib, pkgutil, sys
import m365_cli, copilot_cli
try:
    import playwright  # noqa: F401
    have_pw = True
except ImportError:
    have_pw = False
needs_pw = {"m365_cli.backends.edge"}
for m in pkgutil.walk_packages(m365_cli.__path__, "m365_cli."):
    if m.name in needs_pw and not have_pw:
        continue
    importlib.import_module(m.name)
importlib.import_module("copilot_cli")
print("ok")
"""

ROUNDTRIP = r"""
import tempfile
from pathlib import Path
from m365_cli import paths
from m365_cli.session import SessionStore
ws = Path(tempfile.mkdtemp())
store = SessionStore(paths.project_store(ws), ws)
info = store.new_session("t")
store.append_turn(info, "gửi", "trả lời", 0.1)
store.write_handoff(info, "bàn giao\n")
store.remember("ghi nhớ")
assert store.forget("ghi nhớ") == 1
assert (paths.user_dir() / "README.md").is_file()
print("ok")
"""


class WriteLf(unittest.TestCase):
    def test_store_files_written_lf_on_any_python(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "x.md"
            paths.write_text_lf(p, "a\nb\n")
            self.assertEqual(p.read_bytes(), b"a\nb\n")
            paths.write_text_lf(p, "Tiếng Việt: đường dẫn\n")
            self.assertEqual(p.read_bytes(), "Tiếng Việt: đường dẫn\n".encode("utf-8"))


@unittest.skipUnless(PY39, "python3.9 not installed")
class Py39(unittest.TestCase):
    def _run(self, code, env_extra=None):
        env = dict(os.environ, PYTHONPATH=str(ROOT), **(env_extra or {}))
        return subprocess.run([PY39, "-c", code], cwd=str(ROOT), env=env,
                              capture_output=True, text=True, timeout=120)

    def test_package_compiles_and_imports_on_py39(self):
        r = subprocess.run([PY39, "-m", "compileall", "-q", "m365_cli", "copilot_cli"],
                           cwd=str(ROOT), capture_output=True, text=True, timeout=120,
                           env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1"))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        r = self._run(IMPORT_ALL)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_store_roundtrip_on_py39(self):
        with tempfile.TemporaryDirectory() as d:
            r = self._run(ROUNDTRIP, {"M365_HOME": d})
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)


if __name__ == "__main__":
    unittest.main()
