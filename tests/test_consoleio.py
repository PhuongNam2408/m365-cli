"""Task R5: UTF-8 stdin/stdout/stderr in every entry point (the frozen exe crashed on --help through a pipe)."""
try:
    from tests import _isolate  # noqa: F401
except ImportError:
    import _isolate  # noqa: F401
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from m365_cli import consoleio

ROOT = Path(__file__).resolve().parents[1]


def _env(**extra):
    env = dict(os.environ)
    env.pop("PYTHONUTF8", None)
    env["PYTHONIOENCODING"] = "cp1252"
    env.update(extra)
    return env


class ConsoleIO(unittest.TestCase):
    def test_help_with_cp1252_pipes(self):
        p = subprocess.run([sys.executable, "-m", "m365_cli", "--help"], cwd=ROOT, env=_env(),
                           stdin=subprocess.DEVNULL, capture_output=True, timeout=60)
        self.assertEqual(p.returncode, 0, p.stderr.decode("utf-8", "replace"))
        out = p.stdout.decode("utf-8")
        self.assertIn("phiên", out)

    def test_piped_vietnamese_input_reaches_the_repl(self):
        text = "Xin chào, đây là thử nghiệm tiếng Việt"
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            script = d / "fake.json"
            script.write_text(json.dumps({"replies": ["Đã nhận."]}), encoding="utf-8")
            home = d / "home"
            ws = d / "ws"
            ws.mkdir()
            cfg = d / "config.json"               # never the config.json next to the program (the user's live one)
            cfg.write_text("{}", encoding="utf-8")
            p = subprocess.run([sys.executable, "-m", "m365_cli", "-C", str(ws), "--new", "--config", str(cfg)], cwd=ROOT,
                               env=_env(M365_CLI_FAKE_BACKEND=str(script), M365_HOME=str(home)),
                               input=(text + "\n/exit\n").encode("utf-8"), capture_output=True, timeout=60)
            self.assertEqual(p.returncode, 0, p.stderr.decode("utf-8", "replace"))
            self.assertIn("Đã nhận.", p.stdout.decode("utf-8"))
            found = [f for f in home.rglob("*") if f.is_file()
                     and text in f.read_text(encoding="utf-8", errors="replace")]
            self.assertTrue(found, "the exact Vietnamese request is not in the session store")

    def test_reconfigure_never_raises(self):
        class NoReconf:
            encoding = "cp1252"

        class Bad:
            encoding = "cp1252"

            def reconfigure(self, **kw):
                raise ValueError("nope")

        import io
        saved = sys.stdin, sys.stdout, sys.stderr
        try:
            sys.stdin, sys.stdout, sys.stderr = None, NoReconf(), Bad()
            consoleio.ensure_utf8()
            sys.stdin, sys.stdout, sys.stderr = (io.TextIOWrapper(io.BytesIO(), encoding="cp1252"),) * 3
            consoleio.ensure_utf8()
            self.assertEqual(sys.stdout.encoding.lower().replace("-", ""), "utf8")
        finally:
            sys.stdin, sys.stdout, sys.stderr = saved


if __name__ == "__main__":
    unittest.main()
