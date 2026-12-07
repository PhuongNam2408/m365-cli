"""Doc tools in the agent, read_file on documents, and the --docs flag / /docs command."""
try:  # M365_HOME -> temp dir, before any m365_cli import (dotted and discover runs)
    from tests import _isolate  # noqa: F401
except ImportError:
    import _isolate  # noqa: F401
import io
import re
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

sys.path.insert(0, str(Path(__file__).resolve().parent))

from m365_cli import main as cli_main
from m365_cli.agent import Agent
from m365_cli.docs import DocLibrary
from m365_cli.tools import Workspace
from m365_cli.ui import TerminalUI
from test_more import ScriptedBackend, quiet_ui

SEARCH = "[[TOOL doc_search]]\nquery: remove-volatile option\nk: 5\n[[END]]"


def make_docs(tmp: Path) -> Path:
    d = tmp / "manual"
    d.mkdir()
    (d / "volatile.html").write_text(
        "<html><body><h1>Volatile</h1><p>Use the remove-volatile option to drop volatile data.</p>"
        "<h2>Details</h2><p>Second paragraph about cleanup.</p></body></html>", encoding="utf-8")
    (d / "other.md").write_text("# Other\n\nNothing relevant here, only apples.\n", encoding="utf-8")
    return d


class DocToolsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.docs_dir = make_docs(self.root)
        (self.root / "work").mkdir()
        self.ws = Workspace(str(self.root / "work"), shell="bash")

    def agent(self, replies, with_docs=True):
        lib = DocLibrary()
        if with_docs:
            lib.add(str(self.docs_dir))
        be = ScriptedBackend(replies)
        return Agent(be, self.ws, quiet_ui(), docs=lib), be

    def test_doc_tools_roundtrip(self):
        lib = DocLibrary()
        lib.add(str(self.docs_dir))
        top = lib.search("remove-volatile")[0].id
        ag, be = self.agent([SEARCH, "[[TOOL doc_read]]\nid: %s\nneighbors: 1\n[[END]]" % top, "xong"])
        self.assertEqual(ag.ask("remove-volatile là gì?"), "xong")
        res = be.sent[1]
        self.assertIn("[[RESULT doc_search OK]]", res)
        self.assertIn("volatile.html # ", res)
        self.assertRegex(res, r"\[0:\d+\] manual/volatile\.html")
        self.assertIn("[[RESULT doc_read OK]]", be.sent[2])
        self.assertIn("remove-volatile option to drop volatile data", be.sent[2])

    def test_search_empty_and_caps(self):
        ag, be = self.agent(["[[TOOL doc_search]]\nquery: zzzqqq\n[[END]]", "ok"])
        ag.ask("x")
        self.assertIn("(không có kết quả)", be.sent[1])
        out = ag._doc_search({"query": "volatile", "k": "99"})
        self.assertLessEqual(out.count("\n\n") + 1, 10)

    def test_search_limits_two_hits_per_source(self):
        d = self.root / "many"
        d.mkdir()
        (d / "a.md").write_text("\n\n".join("# H%d\n\nvolatile thing %d" % (i, i) for i in range(6)))
        (d / "b.md").write_text("# B\n\nvolatile other")
        lib = DocLibrary()
        lib.add(str(d))
        ag = Agent(ScriptedBackend([]), self.ws, quiet_ui(), docs=lib)
        out = ag._doc_search({"query": "volatile"})
        self.assertEqual(len(re.findall(r"\] many/a\.md # ", out)), 2)
        self.assertEqual(len(re.findall(r"\] many/b\.md # ", out)), 1)

    def test_non_numeric_k_and_neighbors_are_vietnamese_errors(self):
        ag, be = self.agent(["[[TOOL doc_search]]\nquery: volatile\nk: abc\n[[END]]\n\n"
                             "[[TOOL doc_read]]\nid: 0:0\nneighbors: x\n[[END]]", "ok"])
        ag.ask("x")
        self.assertIn("k phải là số nguyên", be.sent[1])
        self.assertIn("neighbors phải là số nguyên", be.sent[1])

    def test_first_message_keeps_placeholders_and_braces_verbatim(self):
        req = "giải thích {docs} và {request} trong int f() { return 0; }"
        ag, be = self.agent(["a"])
        ag.ask(req)
        self.assertTrue(be.sent[0].endswith(req))
        self.assertEqual(be.sent[0].count("{request}"), 1)

    def test_doc_tools_without_docs_error(self):
        ag, be = self.agent([SEARCH, "[[TOOL doc_read]]\nid: 0:0\n[[END]]", "ok"], with_docs=False)
        ag.ask("x")
        self.assertIn("[[RESULT doc_search ERROR]]", be.sent[1])
        self.assertIn("Chưa đính kèm tài liệu nào", be.sent[1])
        self.assertIn("[[RESULT doc_read ERROR]]", be.sent[2])

    def test_doc_read_bad_id_is_error_result(self):
        ag, be = self.agent(["[[TOOL doc_read]]\nid: 9:9\n[[END]]", "ok"])
        ag.ask("x")
        self.assertIn("[[RESULT doc_read ERROR]]", be.sent[1])

    def test_first_message_contains_docs_prompt_only_when_docs(self):
        ag, be = self.agent(["a"])
        ag.ask("hỏi")
        self.assertIn("doc_search", be.sent[0])
        self.assertIn("manual", be.sent[0])      # collection name from the filled list
        self.assertIn("2 file", be.sent[0])
        self.assertNotIn("{docs}", be.sent[0])
        ag2, be2 = self.agent(["a"], with_docs=False)
        ag2.ask("hỏi")
        self.assertNotIn("doc_search", be2.sent[0])
        self.assertNotIn("{docs}", be2.sent[0])

    def test_attach_docs_mid_session_injects_prompt_once(self):
        be = ScriptedBackend(["a", "b", "c"])
        ag = Agent(be, self.ws, quiet_ui())
        ag.ask("một")
        stats = ag.attach_docs(str(self.docs_dir))
        self.assertEqual(stats.files, 2)
        ag.ask("hai")
        ag.ask("ba")
        self.assertIn("doc_search", be.sent[1])
        self.assertTrue(be.sent[1].endswith("YÊU CẦU CỦA TÔI:\nhai"))
        self.assertNotIn("doc_search", be.sent[2])
        self.assertEqual(be.sent[2], "ba")

    def test_attach_docs_before_start_not_duplicated(self):
        be = ScriptedBackend(["a", "b"])
        ag = Agent(be, self.ws, quiet_ui())
        ag.attach_docs(str(self.docs_dir))
        ag.ask("một")
        ag.ask("hai")
        self.assertIn("doc_search", be.sent[0])
        self.assertEqual(be.sent[1], "hai")

    def test_read_file_html_and_docx_extracts_text(self):
        import zipfile
        work = self.root / "work"
        (work / "p.html").write_text("<html><body><h1>Tiêu đề</h1><p>Nội dung A</p></body></html>", encoding="utf-8")
        out = self.ws.read_file("p.html")
        self.assertIn("Tiêu đề", out)
        self.assertIn("Nội dung A", out)
        self.assertIn("trích", out.split("\n", 1)[0])
        self.assertNotIn("<h1>", out)
        out2 = self.ws.read_file("p.html", 2, 2)
        self.assertEqual(len(out2.split("\n")), 2)
        with zipfile.ZipFile(work / "d.docx", "w") as z:
            z.writestr("word/document.xml",
                       '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
                       "<w:body><w:p><w:r><w:t>Hello docx</w:t></w:r></w:p></w:body></w:document>")
        self.assertIn("Hello docx", self.ws.read_file("d.docx"))


class CliDocsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.docs_dir = make_docs(self.root)
        (self.root / "work").mkdir()

    def run_main(self, argv, inputs=()):
        be = ScriptedBackend(["ok", "ok"])
        be.start = lambda: None
        be.close = lambda: None
        be.current_model = "x"
        buf = io.StringIO()
        with mock.patch.object(cli_main, "make_backend", lambda cfg, args: be), \
                mock.patch.object(cli_main, "APP_DIR", self.root / "app"), \
                mock.patch.object(cli_main.paths, "user_dir", lambda: self.root / "app"), \
                mock.patch("builtins.input", side_effect=list(inputs) + [EOFError()]), \
                mock.patch.object(cli_main, "TerminalUI", lambda **kw: TerminalUI(out=buf, **kw)), \
                mock.patch.object(cli_main.signal, "signal"), redirect_stdout(buf):
            rc = cli_main.main(["-C", str(self.root / "work"), "--config", str(self.root / "none.json")] + argv)
        return rc, be, buf.getvalue()

    def test_cli_docs_flag(self):
        rc, be, out = self.run_main(["--docs", str(self.docs_dir), "-p", "x"])
        self.assertEqual(rc, 0)
        self.assertIn("doc_search", be.sent[0])
        self.assertIn("2 file", out)
        self.assertTrue((self.root / "app" / ".m365-cli-cache").exists())

    def test_cli_docs_slash_command(self):
        rc, be, out = self.run_main([], ["/docs", "/docs add " + str(self.docs_dir), "/docs", "/docs add /không/có", "hỏi"])
        self.assertEqual(rc, 0)
        self.assertIn("Chưa có tài liệu", out)
        self.assertIn("manual", out)
        self.assertIn("chunk", out)
        self.assertIn("doc_search", be.sent[0])   # injected into the next message
        self.assertIn("hỏi", be.sent[0])

    def test_cli_docs_from_config(self):
        cfg = self.root / "c.json"
        cfg.write_text('{"docs": ["%s"]}' % self.docs_dir.as_posix())
        rc, be, out = self.run_main(["--config", str(cfg), "-p", "x"])
        self.assertIn("doc_search", be.sent[0])


if __name__ == "__main__":
    unittest.main()
