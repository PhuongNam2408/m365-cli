"""Fixes found by the first real E2E run: error surfacing, fence handling."""
try:  # M365_HOME -> temp dir, before any m365_cli import (dotted and discover runs)
    from tests import _isolate  # noqa: F401
except ImportError:
    import _isolate  # noqa: F401
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from m365_cli.protocol import FORMAT_REMINDER, SYSTEM_PROMPT, _strip_fence_lines, parse_reply
from m365_cli.tools import Workspace

SHELL = "cmd" if os.name == "nt" else "bash"      # a shell every machine has (Windows: `bash` may be WSL's launcher)

FENCE = "`" * 3
FENCE4 = "`" * 4


class ErrorSurfacing(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def run_script(self, src, max_output):
        (self.root / "gen.py").write_text(src, encoding="utf-8")
        ws = Workspace(str(self.root), shell=SHELL, max_output=max_output)
        return ws.run_command(f'"{sys.executable}" gen.py')

    def test_run_command_surfaces_errors_when_truncated(self):
        src = (
            "import sys\n"
            "for i in range(200): print(f\"warning: unused parameter 'x' [line {i}]\")\n"
            "print(\"foo.c:12:5: error: 'bar' undeclared\")\n"
            "print('next line ctx')\n"
            "for i in range(200): print(f\"warning: unused parameter 'x' [line {i}]\")\n"
            "print('ninja: build stopped: subcommand failed.')\n"
            "sys.exit(1)\n"
        )
        out = self.run_script(src, 2000)
        self.assertLessEqual(len(out), 2000)
        self.assertTrue(out.startswith("[exit code 1]"))
        self.assertIn("[Các dòng lỗi quan trọng: 1 dòng khớp]", out)
        self.assertIn("error: 'bar' undeclared", out)
        self.assertIn("next line ctx", out)
        self.assertIn("đã cắt", out)

    def test_run_command_no_error_lines_unchanged(self):
        src = "for i in range(400): print(f'plain output line {i}')\n"
        out = self.run_script(src, 2000)
        self.assertNotIn("Các dòng lỗi quan trọng", out)
        ws = Workspace(str(self.root), shell=SHELL, max_output=2000)
        body = "[exit code 0]\n" + "".join(f"plain output line {i}\n" for i in range(400))
        self.assertEqual(out, ws.truncate(body))

    def test_error_section_capped(self):
        src = "for i in range(500): print(f'file{i}.c: error: problem number {i}')\n"
        out = self.run_script(src, 3000)
        self.assertLessEqual(len(out), 3000)
        self.assertIn("... (còn dòng lỗi khác)", out)
        start = out.index("[Các dòng lỗi quan trọng")
        end = out.index("... (còn dòng lỗi khác)") + len("... (còn dòng lỗi khác)")
        self.assertLessEqual(end - start, 1000)


class FenceHandling(unittest.TestCase):
    def test_trailing_fence_of_legit_code_block_kept(self):
        lines = ["# T", FENCE + "c", "x", FENCE]
        self.assertEqual(_strip_fence_lines(lines), lines)

    def test_wrapped_section_stripped(self):
        self.assertEqual(_strip_fence_lines([FENCE + "python", "code", FENCE]), ["code"])

    def test_only_opening_wrapper_dropped(self):
        self.assertEqual(_strip_fence_lines([FENCE + "python", "code"]), ["code"])

    def test_four_backtick_wrapper_with_inner_fences(self):
        reply = (
            FENCE4 + "\n[[TOOL write_file]]\npath: docs/a.md\n[[CONTENT]]\n# T\n"
            + FENCE + "c\nx\n" + FENCE + "\n[[END]]\n" + FENCE4 + "\n"
        )
        r = parse_reply(reply)
        self.assertEqual(r.errors, [])
        self.assertEqual(len(r.calls), 1)
        content = r.calls[0].args["content"]
        self.assertEqual(content, "# T\n" + FENCE + "c\nx\n" + FENCE)



if __name__ == "__main__":
    unittest.main()
