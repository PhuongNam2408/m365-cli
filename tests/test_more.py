"""More offline tests: real Copilot replies, edge cases of tools, undo, UI, stats."""
try:  # M365_HOME -> temp dir, before any m365_cli import (dotted and discover runs)
    from tests import _isolate  # noqa: F401
except ImportError:
    import _isolate  # noqa: F401
import io
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from m365_cli.agent import Agent, AskStat, TurnStat
from m365_cli.backends.base import Backend
from m365_cli.main import format_stats
from m365_cli.protocol import decode_indent, parse_reply
from m365_cli.tools import ToolError, Workspace, show_indent
from m365_cli.ui import TerminalUI

SHELL = "cmd" if os.name == "nt" else "bash"

# Replies captured from the real Microsoft 365 Copilot (Opus/Auto) on 2026-12-06, via the Copy button.
REAL_REPLIES = {
    "two_reads": "[[TOOL read_file]]\npath: util.c\nstart: 1\nend: 200\n[[END]]\n\n"
                 "[[TOOL read_file]]\npath: main.c\nstart: 1\nend: 200\n[[END]]",
    "prose_then_edit": "Đã tìm thấy lỗi: vòng lặp bắt đầu từ i = 1 và dùng i <= n, khiến bỏ qua a[0] và truy cập "
                       "vượt giới hạn mảng tại a[n].\n\nSửa thành i = 0; i < n.\n\n[[TOOL edit_file]]\npath: util.c\n"
                       "[[OLD]]\n····for (int i = 1; i <= n; i++) {\n········s += a[i];\n····}\n[[NEW]]\n"
                       "····for (int i = 0; i < n; i++) {\n········s += a[i];\n····}\n[[END]]",
    "edit_and_run": "[[TOOL edit_file]]\npath: main.c\n[[OLD]]\n····return 0;\n}\n[[NEW]]\n····return 1;\n}\n[[END]]\n\n"
                    "[[TOOL run_command]]\ncommand: gcc main.c -o demo.exe\ntimeout: 120\n[[END]]",
    "final": "✅ Đã sửa lỗi và kiểm tra thành công!\n\nFile: util.c\nKết quả kiểm tra:\n\n"
             "$ gcc main.c util.c -o demo && ./demo\nsum = 15\n",
}


class ScriptedBackend(Backend):
    def __init__(self, replies):
        self.replies = list(replies)
        self.sent = []

    def new_chat(self):
        pass

    def send(self, text, progress=None):
        self.sent.append(text)
        return self.replies.pop(0)


def quiet_ui(answers=()):
    answers = list(answers)
    return TerminalUI(input_fn=lambda _: answers.pop(0), out=io.StringIO())


class RealReplyParsing(unittest.TestCase):
    def test_two_reads(self):
        r = parse_reply(REAL_REPLIES["two_reads"])
        self.assertEqual([c.args["path"] for c in r.calls], ["util.c", "main.c"])
        self.assertEqual(r.errors, [])

    def test_prose_then_edit(self):
        r = parse_reply(REAL_REPLIES["prose_then_edit"])
        self.assertTrue(r.text.startswith("Đã tìm thấy lỗi"))
        self.assertEqual(r.calls[0].args["old"], "    for (int i = 1; i <= n; i++) {\n        s += a[i];\n    }")

    def test_edit_and_run(self):
        r = parse_reply(REAL_REPLIES["edit_and_run"])
        self.assertEqual([c.name for c in r.calls], ["edit_file", "run_command"])
        self.assertEqual(r.calls[0].args["new"], "    return 1;\n}")
        self.assertEqual(r.calls[1].args["timeout"], "120")

    def test_final_has_no_tools(self):
        r = parse_reply(REAL_REPLIES["final"])
        self.assertEqual(r.calls, [])
        self.assertIn("sum = 15", r.text)


class ParserRobustness(unittest.TestCase):
    def test_case_and_spacing_variants(self):
        r = parse_reply("[[ tool Read_File ]]\npath: a.c\n[[ end ]]")
        self.assertEqual(r.calls[0].name, "read_file")

    def test_crlf_reply(self):
        r = parse_reply("[[TOOL search]]\r\npattern: foo\r\n[[END]]\r\n")
        self.assertEqual(r.calls[0].args["pattern"], "foo")

    def test_markers_inside_prose_line_are_not_tools(self):
        r = parse_reply("Bạn có thể dùng [[TOOL read_file]] để đọc.")
        self.assertEqual(r.calls, [])

    def test_bold_wrapped_markers(self):
        r = parse_reply("**[[TOOL list_dir]]**\npath: src\n**[[END]]**")
        self.assertEqual(r.calls[0].args["path"], "src")

    def test_colon_inside_value(self):
        r = parse_reply("[[TOOL run_command]]\ncommand: python -c \"print('a:b')\"\n[[END]]")
        self.assertEqual(r.calls[0].args["command"], "python -c \"print('a:b')\"")

    def test_unknown_line_is_reported(self):
        r = parse_reply("[[TOOL read_file]]\npath: a.c\nthis is not a key value\n[[END]]")
        self.assertTrue(r.errors)
        self.assertEqual(len(r.calls), 1)

    def test_empty_new_section_means_delete(self):
        r = parse_reply("[[TOOL edit_file]]\npath: a.c\n[[OLD]]\nx();\n[[NEW]]\n[[END]]")
        self.assertEqual(r.calls[0].args["new"], "")

    def test_decode_indent_only_at_line_start(self):
        self.assertEqual(decode_indent("··a·b\n→→c"), "  a·b\n\t\tc")

    def test_show_indent_roundtrip(self):
        for line in ["    x", "\t\ty", "  \t z", "no indent", ""]:
            self.assertEqual(decode_indent(show_indent(line)), line)


class ToolEdgeCases(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.ws = Workspace(str(self.root), shell=SHELL, max_output=500)

    def tearDown(self):
        self.tmp.cleanup()

    def test_read_pagination(self):
        (self.root / "big.txt").write_text("\n".join(f"l{i}" for i in range(1, 1001)) + "\n")
        out = Workspace(str(self.root)).read_file("big.txt")
        self.assertIn("dòng 1-400 / tổng 1000", out.split("\n")[0])
        self.assertIn("start: 401", out)
        out2 = Workspace(str(self.root)).read_file("big.txt", 990, 2000)
        self.assertIn("990| l990", out2)
        self.assertIn("1000| l1000", out2)

    def test_binary_file_refused(self):
        (self.root / "fw.bin").write_bytes(b"\x00\x01\x02" * 10)
        with self.assertRaises(ToolError):
            self.ws.read_file("fw.bin")

    def test_missing_file(self):
        with self.assertRaises(ToolError):
            self.ws.read_file("nope.c")

    def test_search_context_and_indent(self):
        (self.root / "m.c").write_text("void a(void)\n{\n    x();\n}\n\nvoid b(void)\n{\n\tx();\n}\n")
        out = self.ws.search(r"x\(\)", context=1)
        self.assertIn("m.c:3: ····x();", out)
        self.assertIn("m.c:8: →x();", out)
        self.assertIn("m.c-2- {", out)
        self.assertIn("--", out)
        self.assertNotIn("m.c-10-", out)
        self.assertEqual(self.ws.search("x", path="m.c").count("m.c:"), 2)   # path may be a file

    def test_bad_regex(self):
        with self.assertRaises(ToolError):
            self.ws.search("(unclosed")

    def test_list_dir_skips_git_and_limits_depth(self):
        (self.root / ".git").mkdir()
        (self.root / ".git" / "HEAD").write_text("x")
        (self.root / "a" / "b" / "c").mkdir(parents=True)
        (self.root / "a" / "b" / "c" / "deep.c").write_text("x")
        (self.root / "a" / "top.c").write_text("x")
        out = self.ws.list_dir(".", 2)
        self.assertNotIn(".git", out)
        self.assertIn("a/top.c", out)
        self.assertNotIn("deep.c", out)
        self.assertIn("a/b/ (chưa liệt kê)", out)

    def test_write_new_file_and_symlink_escape(self):
        p, tf, diff = self.ws.prepare_write("sub/new.py", "print(1)")
        self.ws.apply_write(p, tf)
        self.assertEqual((self.root / "sub/new.py").read_text(), "print(1)\n")
        with self.assertRaises(ToolError):
            self.ws.prepare_write("../outside.txt", "x")

    def test_output_truncated(self):
        out = self.ws.truncate("x" * 5000)
        self.assertLess(len(out), 700)
        self.assertIn("đã cắt", out)

    def test_command_timeout_and_exit_code(self):
        out = self.ws.run_command("sleep 5" if SHELL == "bash" else "ping -n 6 127.0.0.1", 1)
        self.assertIn("Hết thời gian", out)
        out = self.ws.run_command("exit 3")
        self.assertIn("[exit code 3]", out)

    def test_bom_preserved(self):
        (self.root / "b.c").write_bytes(b"\xef\xbb\xbfint a;\n")
        p, tf, _ = self.ws.prepare_edit("b.c", "int a;", "int b;")
        self.ws.apply_write(p, tf)
        self.assertEqual((self.root / "b.c").read_bytes(), b"\xef\xbb\xbfint b;\n")

    def test_edit_delete_lines(self):
        (self.root / "d.c").write_text("a();\nb();\nc();\n")
        p, tf, _ = self.ws.prepare_edit("d.c", "b();\n", "")
        self.assertEqual(tf.text, "a();\nc();\n")


class AgentFeatures(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / "a.c").write_text("int x = 1;\n")
        self.ws = Workspace(str(self.root), shell=SHELL)

    def tearDown(self):
        self.tmp.cleanup()

    def test_undo_edit_and_new_file(self):
        replies = ["[[TOOL edit_file]]\npath: a.c\n[[OLD]]\nint x = 1;\n[[NEW]]\nint x = 2;\n[[END]]\n"
                   "[[TOOL write_file]]\npath: b.c\n[[CONTENT]]\nint y;\n[[END]]", "xong"]
        agent = Agent(ScriptedBackend(replies), self.ws, quiet_ui(["y", "y"]))
        agent.ask("đổi")
        self.assertTrue((self.root / "b.c").exists())
        self.assertIn("xóa", agent.undo())
        self.assertFalse((self.root / "b.c").exists())
        self.assertIn("khôi phục", agent.undo())
        self.assertEqual((self.root / "a.c").read_text(), "int x = 1;\n")
        self.assertIn("Không có", agent.undo())

    def test_unknown_tool_reported_back(self):
        replies = ["[[TOOL delete_everything]]\npath: .\n[[END]]", "ok"]
        b = ScriptedBackend(replies)
        Agent(b, self.ws, quiet_ui()).ask("x")
        self.assertIn("Không có công cụ 'delete_everything'", b.sent[1])

    def test_escape_attempt_never_prompts(self):
        replies = ["[[TOOL write_file]]\npath: ../../evil.txt\n[[CONTENT]]\nx\n[[END]]", "ok"]
        b = ScriptedBackend(replies)
        Agent(b, self.ws, quiet_ui([])).ask("x")   # no answers queued: a prompt would raise
        self.assertIn("ngoài thư mục làm việc", b.sent[1])

    def test_max_steps(self):
        replies = ["[[TOOL list_dir]]\npath: .\n[[END]]"] * 3
        agent = Agent(ScriptedBackend(replies), self.ws, quiet_ui(), max_steps=3)
        self.assertIn("Dừng sau 3", agent.ask("loop"))
        self.assertFalse(agent.stats[0].finished)

    def test_long_message_is_truncated_to_backend_limit(self):
        (self.root / "huge.txt").write_text("y" * 50000)
        b = ScriptedBackend(["[[TOOL read_file]]\npath: huge.txt\n[[END]]", "ok"])
        b.max_message_chars = 4000
        Agent(b, Workspace(str(self.root), max_output=100000), quiet_ui(), allow_agent=False).ask("đọc")
        self.assertLessEqual(len(b.sent[1]), 4000)
        self.assertIn("đã cắt", b.sent[1])

    def test_always_answer_skips_later_prompts(self):
        replies = ["[[TOOL run_command]]\ncommand: echo 1\n[[END]]",
                   "[[TOOL run_command]]\ncommand: echo 2\n[[END]]", "xong"]
        agent = Agent(ScriptedBackend(replies), self.ws, quiet_ui(["a"]))
        self.assertEqual(agent.ask("chạy"), "xong")

    def test_stats_recorded(self):
        agent = Agent(ScriptedBackend(["[[TOOL list_dir]]\npath: .\n[[END]]", "ok"]), self.ws, quiet_ui())
        agent.ask("x")
        s = agent.stats[0]
        self.assertEqual(len(s.turns), 2)
        self.assertTrue(s.finished)
        self.assertEqual(s.turns[0].tools, 1)
        self.assertIn("Trung bình", format_stats(agent.stats))


class UITests(unittest.TestCase):
    def test_confirm_no_with_instruction(self):
        out = io.StringIO()
        answers = ["n", "dùng tên khác"]
        ui = TerminalUI(input_fn=lambda _: answers.pop(0), out=out)
        self.assertEqual(ui.confirm("command", "Chạy lệnh", "rm -rf build"), (False, "dùng tên khác"))
        self.assertIn("rm -rf build", out.getvalue())

    def test_long_diff_is_shortened_on_screen(self):
        out = io.StringIO()
        ui = TerminalUI(input_fn=lambda _: "y", out=out, max_diff_lines=10)
        ui.confirm("edit", "Sửa x", "\n".join(f"+line {i}" for i in range(100)))
        self.assertIn("+90 dòng diff", out.getvalue())

    def test_command_output_is_shortened(self):
        out = io.StringIO()
        ui = TerminalUI(out=out, max_cmd_lines=3)
        ui.tool_result("run_command", True, "[exit code 0] (0.1s)\n" + "\n".join(str(i) for i in range(20)))
        self.assertIn("+17 dòng", out.getvalue())


if __name__ == "__main__":
    unittest.main()
