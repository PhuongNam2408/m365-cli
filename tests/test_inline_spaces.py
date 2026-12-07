"""R7: runs of spaces inside a line survive the chat ('·' both ways)."""
import tempfile
import unittest
from pathlib import Path

from m365_cli.protocol import SYSTEM_PROMPT, decode_indent, parse_reply
from m365_cli.tools import ToolError, Workspace, show_indent


class InlineRuns(unittest.TestCase):
    def test_decode_inline_runs(self):
        self.assertEqual(decode_indent("····uint8_t auth;·········/* Lte_Auth_t */"),
                         "    uint8_t auth;         /* Lte_Auth_t */")
        self.assertEqual(decode_indent("#define LTE_RETRY_MAX··········3"),
                         "#define LTE_RETRY_MAX          3")

    def test_decode_keeps_typographic_dots_and_arrows(self):
        for s in ["Sonnet 5.5 · 1944 s", "a·b", "A → B → C"]:
            self.assertEqual(decode_indent(s), s)
        self.assertEqual(decode_indent("··a·b\n→→c"), "  a·b\n\t\tc")

    def test_show_inline_runs(self):
        self.assertEqual(show_indent("    uint8_t auth;         /* c */"), "····uint8_t auth;·········/* c */")
        self.assertEqual(show_indent("  a b c"), "··a b c")
        self.assertEqual(show_indent("a\tb  c"), "a\tb··c")
        self.assertEqual(show_indent("a\t\tb"), "a\t\tb")

    def test_show_decode_roundtrip_inline(self):
        for line in ["    uint8_t auth;         /* c */", "#define A          1", "#define B\t\t2  /* x */",
                     "x = 1;   ", "", "      ", "\t  a   b"]:
            self.assertEqual(decode_indent(show_indent(line)), line)

    def test_parse_reply_write_file_inline_dots(self):
        r = parse_reply("[[TOOL write_file]]\npath: a.h\n[[CONTENT]]\nstruct s {\n····uint8_t auth;·········/* a */\n"
                        "····int8_t act;··········/* b */\n};\n[[END]]")
        c = r.calls[0].args["content"]
        self.assertNotIn("·", c)
        self.assertIn("    uint8_t auth;         /* a */", c)

    def test_prompt_mentions_inline_runs(self):
        self.assertIn("hai dấu cách trở lên trong một dòng", SYSTEM_PROMPT)


class InlineEdits(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.ws = Workspace(str(self.root), shell="bash")

    def tearDown(self):
        self.tmp.cleanup()

    def _edit(self, name, text, old, new):
        (self.root / name).write_text(text)
        r = parse_reply(f"[[TOOL edit_file]]\npath: {name}\n[[OLD]]\n{old}\n[[NEW]]\n{new}\n[[END]]")
        a = r.calls[0].args
        return self.ws.prepare_edit(name, a["old"], a["new"])

    def test_edit_file_old_with_inline_dots(self):
        _, tf, _ = self._edit("a.h", "struct {\n    int8_t act;          /* c */\n};\n",
                              "····int8_t act;··········/* c */", "····int8_t act;··········/* d */")
        self.assertEqual(tf.text, "struct {\n    int8_t act;          /* d */\n};\n")

    def test_edit_file_old_with_collapsed_alignment(self):
        _, tf, _ = self._edit("a.h", "struct {\n    int8_t act;          /* c */\n};\n",
                              "int8_t act; /* c */", "int8_t act; /* d */")
        self.assertEqual(tf.text, "struct {\n    int8_t act; /* d */\n};\n")

    def test_collapsed_alignment_ambiguous(self):
        text = "    int8_t act;   /* c */\n  int8_t  act;  /* c */\n"
        with self.assertRaises(ToolError) as cm:
            self._edit("b.h", text, "int8_t act; /* c */", "x")
        self.assertIn("khớp 2 chỗ", str(cm.exception))
        self.assertEqual((self.root / "b.h").read_text(), text)

    def test_not_found_hint(self):
        with self.assertRaises(ToolError) as cm:
            self._edit("c.h", "a\n", "zzz", "y")
        self.assertIn("dấu cách", str(cm.exception))


if __name__ == "__main__":
    unittest.main()


class CollapsedMultiLine(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.ws = Workspace(str(self.root), shell="bash")
        (self.root / "n.h").write_text(
            "struct {\n    if (a) {\n        int8_t act;     /* c */\n    }\n};\n")

    def tearDown(self):
        self.tmp.cleanup()

    def _edit(self, old, new):
        _, tf, _ = self.ws.prepare_edit("n.h", old, new)
        return tf.text

    def test_nested_aligned_line_unchanged(self):
        out = self._edit("if (a) {\nint8_t act; /* c */\n}", "if (a) {\nint8_t act; /* c */\nint8_t b;\n}")
        self.assertEqual(out, "struct {\n    if (a) {\n        int8_t act;     /* c */\n"
                              "        int8_t b;\n    }\n};\n")

    def test_nested_aligned_line_changed(self):
        out = self._edit("if (a) {\nint8_t act; /* c */\n}", "if (a) {\nint8_t act; /* d */\n}")
        self.assertEqual(out, "struct {\n    if (a) {\n        int8_t act; /* d */\n    }\n};\n")
