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

from m365_cli.agent import Agent
from m365_cli.backends.base import Backend
from m365_cli.protocol import parse_reply
from m365_cli.tools import ToolError, Workspace

SHELL = "cmd" if os.name == "nt" else "bash"      # a shell every machine has (Windows: `bash` may be WSL's launcher)


class ScriptedBackend(Backend):
    """Returns canned replies and records what it was sent."""

    def __init__(self, replies):
        self.replies = list(replies)
        self.sent = []

    def new_chat(self):
        pass

    def send(self, text, progress=None):
        self.sent.append(text)
        return self.replies.pop(0)


class ParserTests(unittest.TestCase):
    def test_simple_and_prose(self):
        r = parse_reply("Mình sẽ đọc file.\n```\n[[TOOL read_file]]\npath: src/a.c\nstart: 5\n[[END]]\n```\n")
        self.assertEqual(len(r.calls), 1)
        self.assertEqual(r.calls[0].name, "read_file")
        self.assertEqual(r.calls[0].args, {"path": "src/a.c", "start": "5"})
        self.assertEqual(r.text, "Mình sẽ đọc file.")
        self.assertEqual(r.errors, [])

    def test_sections_keep_indentation(self):
        reply = ("[[TOOL edit_file]]\npath: a.c\n[[OLD]]\n    int x = 1;\n[[NEW]]\n"
                 "    int x = 2;\n    int y = 3;\n[[END]]")
        call = parse_reply(reply).calls[0]
        self.assertEqual(call.args["old"], "    int x = 1;")
        self.assertEqual(call.args["new"], "    int x = 2;\n    int y = 3;")

    def test_fence_inside_section_is_stripped(self):
        reply = "[[TOOL write_file]]\npath: b.py\n[[CONTENT]]\n```python\nprint(1)\n```\n[[END]]"
        self.assertEqual(parse_reply(reply).calls[0].args["content"], "print(1)")

    def test_multiple_calls(self):
        reply = "[[TOOL list_dir]]\npath: .\n[[END]]\ntext\n[[TOOL search]]\npattern: foo\n[[END]]"
        r = parse_reply(reply)
        self.assertEqual([x.name for x in r.calls], ["list_dir", "search"])

    def test_missing_end(self):
        r = parse_reply("[[TOOL read_file]]\npath: a.c\n")
        self.assertEqual(r.calls, [])
        self.assertTrue(r.errors)

    def test_quoted_values_and_nbsp(self):
        r = parse_reply("[[TOOL run_command]]\ncommand: \"git status\"\n[[END]]")
        self.assertEqual(r.calls[0].args["command"], "git status")

    def test_no_tools(self):
        r = parse_reply("Chỉ là câu trả lời.")
        self.assertEqual(r.calls, [])
        self.assertEqual(r.text, "Chỉ là câu trả lời.")


class WorkspaceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / "src").mkdir()
        (self.root / "src" / "a.c").write_bytes(b"int a = 1;\r\nint b = 2;\r\nint a2 = 1;\r\n")
        (self.root / "src" / "jp.c").write_bytes("// 日本語コメント\nint z;\n".encode("cp932"))
        self.ws = Workspace(str(self.root), shell=SHELL)

    def tearDown(self):
        self.tmp.cleanup()

    def test_path_escape_blocked(self):
        with self.assertRaises(ToolError):
            self.ws.read_file("../etc/passwd")
        with self.assertRaises(ToolError):
            self.ws.resolve("/etc/passwd")

    def test_read_numbered(self):
        out = self.ws.read_file("src/a.c")
        self.assertIn("1| int a = 1;", out)
        self.assertIn("tổng 3 dòng", out)

    def test_read_shows_indent(self):
        (self.root / "i.c").write_text("{\n    x;\n\ty;\n}\n")
        out = self.ws.read_file("i.c")
        self.assertIn("2| ····x;", out)
        self.assertIn("3| →y;", out)

    def test_edit_with_visible_indent(self):
        (self.root / "i.c").write_text("{\n    if (a) {\n        b();\n    }\n}\n")
        call = parse_reply("[[TOOL edit_file]]\npath: i.c\n[[OLD]]\n········b();\n[[NEW]]\n········b();\n········c();\n[[END]]").calls[0]
        p, tf, _ = self.ws.prepare_edit("i.c", call.args["old"], call.args["new"])
        self.assertEqual(tf.text, "{\n    if (a) {\n        b();\n        c();\n    }\n}\n")

    def test_edit_lost_indent_is_rebuilt(self):
        (self.root / "i.c").write_text("{\n    if (a) {\n        b();\n    }\n}\n")
        p, tf, _ = self.ws.prepare_edit("i.c", "if (a) {\nb();\n}", "if (a) {\nb();\nc();\n}")
        self.assertEqual(tf.text, "{\n    if (a) {\n        b();\n        c();\n    }\n}\n")

    def test_edit_keeps_crlf(self):
        p, tf, diff = self.ws.prepare_edit("src/a.c", "int b = 2;", "int b = 20;")
        self.ws.apply_write(p, tf)
        self.assertEqual((self.root / "src/a.c").read_bytes(),
                         b"int a = 1;\r\nint b = 20;\r\nint a2 = 1;\r\n")
        self.assertIn("+int b = 20;", diff)

    def test_edit_ambiguous(self):
        with self.assertRaises(ToolError):
            self.ws.prepare_edit("src/a.c", "= 1;", "= 9;")

    def test_edit_with_line_numbers_copied(self):
        p, tf, _ = self.ws.prepare_edit("src/a.c", "2| int b = 2;", "2| int b = 7;")
        self.assertIn("int b = 7;", tf.text)

    def test_edit_trailing_ws_fallback(self):
        p, tf, _ = self.ws.prepare_edit("src/a.c", "int b = 2;   \nint a2 = 1;", "X")
        self.assertEqual(tf.text, "int a = 1;\nX\n")

    def test_cp932_roundtrip(self):
        p, tf, _ = self.ws.prepare_edit("src/jp.c", "int z;", "int zz;")
        self.ws.apply_write(p, tf)
        self.assertEqual((self.root / "src/jp.c").read_bytes(),
                         "// 日本語コメント\nint zz;\n".encode("cp932"))

    def test_search_and_list(self):
        self.assertIn("src/a.c:2:", self.ws.search(r"int b", "*.c"))
        self.assertIn("src/a.c", self.ws.list_dir("."))

    def test_run_command(self):
        out = self.ws.run_command("echo hello")
        self.assertIn("[exit code 0]", out)
        self.assertIn("hello", out)


class AgentLoopTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / "main.c").write_text("int main(void) {\n    return 0;\n}\n")
        self.ws = Workspace(str(self.root), shell=SHELL)

    def tearDown(self):
        self.tmp.cleanup()

    def make(self, replies, answers):
        import io
        from m365_cli.ui import TerminalUI
        answers = list(answers)
        backend = ScriptedBackend(replies)
        ui = TerminalUI(input_fn=lambda _: answers.pop(0), out=io.StringIO())
        agent = Agent(backend, self.ws, ui)
        return agent, backend

    def test_read_edit_run_then_answer(self):
        replies = [
            "[[TOOL read_file]]\npath: main.c\n[[END]]",
            "Sửa giá trị trả về:\n[[TOOL edit_file]]\npath: main.c\n[[OLD]]\n    return 0;\n[[NEW]]\n    return 1;\n[[END]]\n"
            f"[[TOOL run_command]]\ncommand: {'type' if SHELL == 'cmd' else 'cat'} main.c\n[[END]]",
            "Xong, main giờ trả về 1.",
        ]
        agent, backend = self.make(replies, ["y", "y"])
        answer = agent.ask("Đổi main trả về 1")
        self.assertEqual(answer, "Xong, main giờ trả về 1.")
        self.assertIn("YÊU CẦU ĐẦU TIÊN", backend.sent[0])
        self.assertIn("Đổi main trả về 1", backend.sent[0])
        self.assertIn("[[RESULT read_file OK]]", backend.sent[1])
        self.assertIn("[[RESULT edit_file OK]]", backend.sent[2])
        self.assertIn("return 1;", backend.sent[2])          # command output came back
        self.assertIn("return 1;", (self.root / "main.c").read_text())

    def test_reject_stops_remaining(self):
        replies = [
            "[[TOOL write_file]]\npath: x.txt\n[[CONTENT]]\nhi\n[[END]]\n[[TOOL run_command]]\ncommand: rm -rf .\n[[END]]",
            "Được, mình không tạo file.",
        ]
        agent, backend = self.make(replies, ["n", "đừng tạo file"])
        agent.ask("tạo file")
        self.assertFalse((self.root / "x.txt").exists())
        self.assertIn("TỪ CHỐI", backend.sent[1])
        self.assertIn("đừng tạo file", backend.sent[1])
        self.assertIn("KHÔNG được chạy", backend.sent[1])
        self.assertTrue((self.root / "main.c").exists())

    def test_format_error_retry(self):
        replies = ["[[TOOL read_file]]\npath: main.c\n", "[[TOOL read_file]]\npath: main.c\n[[END]]", "ok"]
        agent, backend = self.make(replies, [])
        self.assertEqual(agent.ask("đọc main"), "ok")
        self.assertIn("lỗi định dạng", backend.sent[1])

    def test_second_request_has_no_preamble(self):
        agent, backend = self.make(["a", "b"], [])
        agent.ask("một")
        agent.ask("hai")
        self.assertEqual(backend.sent[1], "hai")


if __name__ == "__main__":
    unittest.main()
