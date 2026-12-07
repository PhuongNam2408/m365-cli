"""Line-boundary budgets (read_file, fit_results) and atomic multi-edit."""
try:  # M365_HOME -> temp dir, before any m365_cli import (dotted and discover runs)
    from tests import _isolate  # noqa: F401
except ImportError:
    import _isolate  # noqa: F401
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from m365_cli.agent import Agent, fit_results
from m365_cli.protocol import format_result, parse_reply
from m365_cli.tools import ToolError, Workspace
from test_more import ScriptedBackend, quiet_ui


class BudgetTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def test_read_file_cuts_at_line_boundary(self):
        (self.root / "big.txt").write_text("".join(f"line number {i:04d}\n" for i in range(1, 301)))
        ws = Workspace(str(self.root), max_output=1000)
        out = ws.read_file("big.txt")
        self.assertLessEqual(len(out), 1000)
        self.assertNotIn("đã cắt", out)
        body = out.split("\n")[1:]
        last = body[-1]
        self.assertRegex(last, r"^\d+\| line number \d{4}$")   # no half line
        n = int(last.split("|")[0])
        self.assertIn(f"dòng 1-{n} ", out.split("\n")[0])
        self.assertIn(f"còn tiếp, đọc tiếp bằng start: {n + 1}", out.split("\n")[0])
        out2 = ws.read_file("big.txt", start=n + 1)
        self.assertIn(f"{n + 1}| line number {n + 1:04d}", out2)

    def test_fit_results_fair_share(self):
        short = format_result("read_file", "s" * 200)
        longs = [format_result("read_file", "\n".join(f"row {j} {'z' * 30}" for j in range(700))) for _ in range(2)]
        for r in longs:
            self.assertGreater(len(r), 20000)
        out = fit_results([short, longs[0], longs[1]], 6000)
        self.assertLessEqual(len(out), 6000)
        self.assertIn(short, out)
        parts = out.split("\n\n[[RESULT")
        self.assertEqual(len(parts), 3)
        self.assertEqual(out.count("[[/RESULT]]"), 3)
        self.assertEqual(out.count("[... đã cắt "), 2)
        self.assertIn("hãy gọi lại với phạm vi nhỏ hơn]\n[[/RESULT]]", out)
        # cut on line boundaries: every kept row is whole
        for line in out.split("\n"):
            if line.startswith("row "):
                self.assertTrue(line.endswith("z" * 30), line)

    def test_fit_results_noop_when_small(self):
        rs = [format_result("a", "x"), format_result("b", "y", False)]
        self.assertEqual(fit_results(rs, 15000), "\n\n".join(rs))

    def test_agent_uses_fit_results(self):
        (self.root / "f.txt").write_text("".join(f"l{i}\n" for i in range(3000)))
        b = ScriptedBackend(["[[TOOL read_file]]\npath: f.txt\nend: 3000\n[[END]]", "ok"])
        b.max_message_chars = 4000
        Agent(b, Workspace(str(self.root), max_output=100000), quiet_ui(), allow_agent=False).ask("đọc")
        self.assertLessEqual(len(b.sent[1]), 4000)
        self.assertTrue(b.sent[1].rstrip().endswith("[[/RESULT]]"))


class MultiEditTest(unittest.TestCase):
    SRC = "int f(void)\n{\n    int a = 1;\n    int b = 2;\n    return a + b;\n}\n"

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        (self.root / "m.c").write_text(self.SRC)
        self.ws = Workspace(str(self.root))

    def test_parse_multi_edit(self):
        r = parse_reply("[[TOOL edit_file]]\npath: m.c\n[[OLD]]\naa\n[[NEW]]\nbb\n"
                        "[[OLD]]\ncc\n[[NEW]]\ndd\n[[END]]")
        self.assertEqual(r.errors, [])
        a = r.calls[0].args
        self.assertEqual(a["edits"], [("aa", "bb"), ("cc", "dd")])
        self.assertEqual((a["old"], a["new"]), ("aa", "bb"))

    def test_multi_edit_atomic_failure(self):
        with self.assertRaises(ToolError) as cm:
            self.ws.prepare_multi_edit("m.c", [("int a = 1;", "int a = 5;"), ("nope nope", "x")])
        self.assertIn("cặp thứ 2", str(cm.exception))
        self.assertEqual((self.root / "m.c").read_text(), self.SRC)

    def test_multi_edit_applies_all_with_indent_markers(self):
        p, tf, diff = self.ws.prepare_multi_edit("m.c", [
            ("····int a = 1;", "····int a = 10;"),
            ("····return a + b;", "····return a * b;"),
        ])
        self.assertIn("    int a = 10;", tf.text)
        self.assertIn("    return a * b;", tf.text)
        self.assertIn("-    int a = 1;", diff)
        self.assertEqual((self.root / "m.c").read_text(), self.SRC)

    def test_sequential_pairs_see_earlier_result(self):
        _, tf, _ = self.ws.prepare_multi_edit("m.c", [("int a = 1;", "int a = 7;"), ("int a = 7;", "int a = 8;")])
        self.assertIn("int a = 8;", tf.text)

    def test_agent_single_confirmation_and_single_undo(self):
        calls = []
        ui = quiet_ui()
        ui.confirm = lambda kind, title, detail: (calls.append((title, detail)) or (True, ""))
        b = ScriptedBackend(["[[TOOL edit_file]]\npath: m.c\n[[OLD]]\n····int a = 1;\n[[NEW]]\n····int a = 3;\n"
                             "[[OLD]]\n····int b = 2;\n[[NEW]]\n····int b = 4;\n[[END]]", "xong"])
        agent = Agent(b, self.ws, ui)
        agent.ask("sửa")
        self.assertEqual(len(calls), 1)
        self.assertIn("int a = 3;", calls[0][1])
        self.assertIn("int b = 4;", calls[0][1])
        self.assertEqual(len(agent.undo_stack), 1)
        agent.undo()
        self.assertEqual((self.root / "m.c").read_text(), self.SRC)


if __name__ == "__main__":
    unittest.main()


import random
from m365_cli.protocol import parse_reply as _parse


def _check(tc, results, limit):
    out = fit_results(results, limit)
    tc.assertLessEqual(len(out), limit)
    return out


class FitResultsInvariants(unittest.TestCase):
    def _assert_parts(self, out):
        for part in out.split("\n\n"):
            if part.startswith("[... đã bỏ"):
                continue
            self.assertTrue(part.startswith("[[RESULT "), part[:60])
            self.assertTrue(part.endswith("[[/RESULT]]"), part[-60:])

    def test_many_tiny_plus_huge(self):
        rs = [format_result("t%d" % i, "x") for i in range(40)] + [format_result("big", "\n".join("r%d" % i for i in range(5000)))]
        out = _check(self, rs, 3500)
        self._assert_parts(out)

    def test_many_medium(self):
        rs = [format_result("m%d" % i, "\n".join("line %d" % j for j in range(60))[:400]) for i in range(30)]
        out = _check(self, rs, 1500)
        self._assert_parts(out)
        self.assertIn("đã bỏ", out)

    def test_property(self):
        rnd = random.Random(1234)
        for _ in range(200):
            n = rnd.randint(1, 45)
            rs = []
            for i in range(n):
                size = rnd.choice([0, 1, 20, 200, 400, 3000, 20000])
                body = "\n".join("row %d %s" % (j, "z" * rnd.randint(0, 40)) for j in range(size // 12))
                body = body or "x"
                rs.append(format_result(rnd.choice(["read_file", "search", "run_command"]), body, rnd.random() < .8))
            limit = rnd.choice([300, 1000, 1500, 3500, 6000, 15000])
            out = _check(self, rs, limit)
            self._assert_parts(out)


class MinorsTest(unittest.TestCase):
    def test_long_line_note(self):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "a.txt").write_text("x" * 5000 + "\nshort\n")
            out = Workspace(d, max_output=1000).read_file("a.txt")
            self.assertIn("dòng 1 bị cắt vì quá dài", out.split("\n")[0])
            self.assertLessEqual(len(out), 1000)

    def test_multi_old_without_new_is_error(self):
        r = _parse("[[TOOL edit_file]]\npath: m.c\n[[OLD]]\naa\n[[NEW]]\nbb\n[[OLD]]\ncc\n[[END]]")
        self.assertEqual(r.calls, [])
        self.assertTrue(r.errors)
        r = _parse("[[TOOL edit_file]]\npath: m.c\n[[OLD]]\naa\n[[END]]")   # single pair unchanged
        self.assertEqual(r.calls[0].args["new"] if "new" in r.calls[0].args else "", "")
        self.assertEqual(r.errors, [])
