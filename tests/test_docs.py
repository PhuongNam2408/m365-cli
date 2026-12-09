"""Tests for m365_cli.docs: extraction, chunking, BM25 index, cache, library."""
try:  # M365_HOME -> temp dir, before any m365_cli import (dotted and discover runs)
    from tests import _isolate  # noqa: F401
except ImportError:
    import _isolate  # noqa: F401
import os
import sys
import tempfile
import time
import unittest
import zipfile
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from m365_cli import docs
from m365_cli.docs import DocError, DocIndex, DocLibrary, extract_sections

REAL = Path("/home/claude/data/tis_doc_2025_04")


def page(body):
    return ('<html><head><title>T</title><script>var junk=1;</script></head><body>'
            '<div class="col-md-3 complementary" role="complementary"><ul><li>SIDEBAR-LINK</li></ul></div>'
            '<nav class="contents"><a>NAV-TOC</a></nav>'
            '<div class="col-md-9 content" role="main">%s</div>'
            '<footer>FOOTER-TEXT</footer></body></html>' % body)


class Base(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.addCleanup(self._td.cleanup)
        self.tmp = Path(self._td.name)

    def write(self, rel, text):
        p = self.tmp / "docs" / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
        return p

    @property
    def root(self):
        return str(self.tmp / "docs")


class TestExtract(Base):
    def test_html_main_only_and_sections(self):
        p = self.write("a.html", page(
            '<h1>Title<a class="headerlink" href="#t">¶</a></h1><p>Intro text.</p>'
            '<h2>Sub</h2><p>Sub body.</p><pre>line1\n  line2\nline3</pre>'))
        secs = extract_sections(p)
        text = "\n".join(s.text for s in secs)
        for junk in ("SIDEBAR-LINK", "NAV-TOC", "FOOTER-TEXT", "junk", "¶"):
            self.assertNotIn(junk, text)
        self.assertEqual([s.heading for s in secs], ["Title", "Title > Sub"])
        self.assertIn("Intro text.", secs[0].text)
        self.assertIn("line1\n  line2\nline3", secs[1].text)

    def test_crlf_document_has_plain_line_ends(self):
        """Tài liệu lưu trên Windows (CRLF): đoạn trích chỉ có "\\n", không lọt "\\r"."""
        p = self.tmp / "docs" / "w.html"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(page('<h1>T</h1><pre>a1\n  a2\na3</pre>').replace("\n", "\r\n").encode("utf-8"))
        secs = extract_sections(p)
        text = "\n".join(s.text for s in secs)
        self.assertIn("a1\n  a2\na3", text)
        self.assertNotIn("\r", text)
        md = self.tmp / "docs" / "w.md"
        md.write_bytes("# Một\r\ndòng 1\r\ndòng 2\r\n".encode("utf-8"))
        self.assertEqual([s.text for s in extract_sections(md) if "\r" in s.text], [])

    def test_html_table_cells_separate(self):
        p = self.write("t.html", page(
            "<h1>T</h1><table><tr><th>Name</th><th>Value</th></tr>"
            "<tr><td>alphakey</td><td>betaval</td></tr></table>"))
        text = extract_sections(p)[0].text
        self.assertNotIn("NameValue", text)
        self.assertNotIn("alphakeybetaval", text)
        self.assertEqual(docs.tokenize(text).count("alphakey"), 1)
        self.assertEqual(docs.tokenize(text).count("betaval"), 1)

    def test_html_skips_header_navbar_sidebar(self):
        body = ('<header>HEADER-TEXT</header><div class="navbar-top">NAVBAR-TEXT</div>'
                '<div class="bs-sidebar">BSSIDE-TEXT</div><div class="related">REL-TEXT</div>'
                '<h1>Real</h1><p>real content</p>')
        p = self.write("s.html", "<html><body>%s</body></html>" % body)
        secs = extract_sections(p)
        text = "\n".join(s.text for s in secs)
        self.assertIn("real content", text)
        for junk in ("HEADER-TEXT", "NAVBAR-TEXT", "BSSIDE-TEXT", "REL-TEXT"):
            self.assertNotIn(junk, text)

    def test_markdown_and_txt(self):
        md = self.write("a.md", "# Top\nhello\n\n## Part\n```\n# not heading\n```\nbody\n")
        secs = extract_sections(md)
        self.assertEqual([s.heading for s in secs], ["Top", "Top > Part"])
        self.assertIn("# not heading", secs[1].text)
        txt = self.write("b.txt", "para one\n\npara two")
        self.assertEqual(len(extract_sections(txt)), 1)
        self.assertIn("para two", extract_sections(txt)[0].text)
        rst = self.write("c.rst", "Title\n=====\n\ntext\n\nSub\n---\n\nmore\n")
        self.assertEqual([s.heading for s in extract_sections(rst)], ["Title", "Title > Sub"])
        self.assertEqual(extract_sections(self.write("d.bin", "x")), [])

    def test_docx_headings(self):
        W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"

        def para(text, style=None):
            ppr = '<w:pPr><w:pStyle w:val="%s"/></w:pPr>' % style if style else ""
            return "<w:p>%s<w:r><w:t>%s</w:t></w:r></w:p>" % (ppr, text)

        xml = ('<?xml version="1.0"?><w:document xmlns:w="%s"><w:body>%s%s%s%s</w:body></w:document>'
               % (W, para("Main", "Heading1"), para("body one"), para("Child", "Heading2"), para("body two")))
        p = self.tmp / "x.docx"
        with zipfile.ZipFile(str(p), "w") as z:
            z.writestr("word/document.xml", xml)
        secs = extract_sections(p)
        self.assertEqual([(s.heading, s.text) for s in secs],
                         [("Main", "body one"), ("Main > Child", "body two")])
        bad = self.tmp / "bad.docx"
        bad.write_bytes(b"not a zip")
        with self.assertRaises(DocError):
            extract_sections(bad)

    def test_pdf_skipped_without_pypdf(self):
        self.write("ok.md", "# Ok\nsome text here")
        pdf = self.tmp / "docs" / "m.pdf"
        pdf.write_bytes(b"%PDF-1.4 fake")
        with mock.patch.dict(sys.modules, {"pypdf": None}):
            with self.assertRaises(DocError) as cm:
                extract_sections(pdf)
            self.assertIn("pypdf", str(cm.exception))
            st = DocIndex(self.root).build()
        self.assertEqual(len(st.skipped), 1)
        self.assertTrue(st.skipped[0].startswith("m.pdf ("), st.skipped)
        self.assertIn("pypdf", st.skipped[0])
        self.assertEqual(st.files, 1)
        self.assertGreater(st.chunks, 0)


class TestIndex(Base):
    def test_chunking_limits(self):
        paras = ["para%d " % i * 40 for i in range(20)]  # unique ~250-char paragraphs
        paras = [p.strip() for p in paras]
        self.write("big.md", "# Big\n" + "\n\n".join(paras))
        idx = DocIndex(self.root)
        idx.build()
        self.assertGreater(len(idx.chunks), 2)
        seen = []
        for c in idx.chunks:
            self.assertLessEqual(len(c.text), 1800)
            for part in c.text.split("\n\n"):
                self.assertIn(part, paras)  # cut only at paragraph boundaries
                seen.append(part)
        self.assertEqual(seen, paras)

    def test_chunking_splits_giant_paragraph(self):
        self.write("g.txt", "x" * 100 + (" abc" * 1000))
        idx = DocIndex(self.root)
        idx.build()
        self.assertTrue(all(len(c.text) <= 1800 for c in idx.chunks))

    def test_dedupe_aggregate_page(self):
        a = "<h1>Alpha</h1><p>%s</p>" % ("alpha content unique. " * 5)
        b = "<h1>Beta</h1><p>%s</p>" % ("beta content unique. " * 5)
        self.write("a.html", page(a))
        self.write("b.html", page(b))
        self.write("all.html", page(a + b))
        idx = DocIndex(self.root)
        idx.build()
        sources = [c.source for c in idx.chunks]
        self.assertEqual(sorted(set(sources)), ["docs/a.html", "docs/b.html"])
        self.assertTrue(all("all.html" not in h.source for h in idx.search("alpha content")))

    def test_skip_huge_file(self):
        self.write("small.md", "# S\nhello world")
        # raw 2x max: passes the raw-size pre-guard, caught by the extracted-text check
        self.write("text_huge.md", "# H\n" + "lorem ipsum dolor\n" * 60)
        # raw > 4x max: caught by the pre-guard before extraction
        self.write("raw_huge.md", "# R\n" + "lorem ipsum dolor\n" * 200)
        real = docs.extract_sections
        with mock.patch.object(docs, "extract_sections", side_effect=real) as m:
            st = DocIndex(self.root, max_file_chars=500).build()
        extracted = [c.args[0].name for c in m.call_args_list]
        self.assertIn("text_huge.md", extracted)
        self.assertNotIn("raw_huge.md", extracted)
        self.assertEqual(len(st.skipped), 2)
        by = {s.split(" ")[0]: s for s in st.skipped}
        self.assertIn("ký tự văn bản", by["text_huge.md"])
        self.assertIn("byte", by["raw_huge.md"])
        self.assertEqual(st.files, 1)

    def test_broken_symlink_does_not_abort(self):
        self.write("ok.md", "# Ok\nfine text")
        os.symlink(str(self.tmp / "nowhere.md"), str(self.tmp / "docs" / "dead.md"))
        st = DocIndex(self.root).build()
        self.assertEqual(st.chunks, 1)
        self.assertEqual(len(st.skipped), 1)
        self.assertTrue(st.skipped[0].startswith("dead.md ("))

    def test_bm25_ranks_identifier(self):
        self.write("opts.md", "# Options\n\n## -remove-volatile\nThe -remove-volatile option removes the volatile qualifier.\n")
        self.write("vol.md", "# Volatile\nA volatile variable is used here. Volatile volatile volatile. Remove things.\n")
        self.write("other.md", "# Other\nUnrelated text about alarms and remove.\n")
        idx = DocIndex(self.root)
        idx.build()
        hits = idx.search("remove-volatile")
        self.assertEqual(hits[0].source, "docs/opts.md")
        self.assertIn("-remove-volatile", hits[0].snippet)
        # heading weight: a term in a heading outranks the same term once in a body
        self.write("h1.md", "# Interpreter\nsome unrelated filler text goes here and there.\n")
        self.write("h2.md", "# Misc\nsome filler text that mentions interpreter once, goes here.\n")
        idx2 = DocIndex(self.root)
        idx2.build()
        self.assertEqual(idx2.search("interpreter")[0].source, "docs/h1.md")
        self.assertEqual(idx2.search("interpreter", path="h2")[0].source, "docs/h2.md")
        self.assertEqual(len(idx2.search("interpreter", k=1)), 1)

    def test_no_results_and_stopwords(self):
        self.write("a.md", "# A\nthe of and are in the text")
        idx = DocIndex(self.root)
        idx.build()
        self.assertEqual(idx.search("the of and"), [])
        self.assertEqual(idx.search("zzzznotfound"), [])
        self.assertEqual(idx.search(""), [])

    def test_read_neighbors(self):
        self.write("a.md", "# A\n" + "\n\n".join(("para%d " % i) * 150 for i in range(12)))
        self.write("b.md", "# B\nlast")
        idx = DocIndex(self.root)
        idx.build()
        n = len([c for c in idx.chunks if c.source.endswith("a.md")])
        self.assertGreater(n, 3)
        one = idx.read("1")
        three = idx.read("1", neighbors=1)
        self.assertTrue(len(three) > len(one))
        self.assertIn(idx.chunks[0].text[:30], three)
        self.assertIn(idx.chunks[2].text[:30], three)
        self.assertNotIn(idx.chunks[3].text[:30], three)
        # neighbors do not cross into another source
        self.assertNotIn("last", idx.read("%d" % (n - 1), neighbors=5))
        with self.assertRaises(DocError):
            idx.read("9999")
        with self.assertRaises(DocError):
            idx.read("abc")
        with self.assertRaises(DocError):
            idx.read("0:1")
        with self.assertRaises(DocError):
            idx.read("-1")

    def test_cache_reused_and_invalidated(self):
        a = self.write("a.md", "# A\nalpha text")
        self.write("b.md", "# B\nbeta text")
        cache = str(self.tmp / "cache")
        real = docs.extract_sections
        with mock.patch.object(docs, "extract_sections", side_effect=real) as m:
            DocIndex(self.root, cache).build()
            self.assertEqual(m.call_count, 2)
            m.reset_mock()
            idx = DocIndex(self.root, cache)
            st = idx.build()
            self.assertEqual(m.call_count, 0)
            self.assertEqual(st.chunks, 2)
            self.assertEqual(idx.search("beta")[0].source, "docs/b.md")
            st = os.stat(str(a))
            os.utime(str(a), ns=(st.st_atime_ns, st.st_mtime_ns + 5_000_000_000))
            DocIndex(self.root, cache).build()
            self.assertGreater(m.call_count, 0)

    def test_library_merges_collections(self):
        d1 = self.tmp / "one"
        d2 = self.tmp / "two"
        d1.mkdir()
        d2.mkdir()
        (d1 / "x.md").write_text("# X\nzebra zebra stripes", encoding="utf-8")
        (d2 / "y.md").write_text("# Y\nzebra and a horse", encoding="utf-8")
        lib = DocLibrary()
        self.assertFalse(lib)
        lib.add(str(d1))
        lib.add(str(d2))
        self.assertTrue(lib)
        self.assertEqual([c.name for c in lib.collections], ["one", "two"])
        hits = lib.search("zebra")
        self.assertEqual([h.source for h in hits], ["one/x.md", "two/y.md"])
        self.assertEqual([h.id for h in hits], ["0:0", "1:0"])
        self.assertIn("horse", lib.read("1:0"))
        with self.assertRaises(DocError):
            lib.read("5:0")
        with self.assertRaises(DocError):
            lib.read("nonsense")


@unittest.skipUnless(REAL.is_dir(), "dữ liệu TIS không có")
class TestReal(unittest.TestCase):
    def test_real_tis_docs(self):
        with tempfile.TemporaryDirectory() as cache:
            t0 = time.time()
            idx = DocIndex(str(REAL), cache)
            st = idx.build()
            self.assertLess(time.time() - t0, 60)
            t1 = time.time()
            hits = idx.search("volatile variables", k=10)
            self.assertLess(time.time() - t1, 0.5)
            self.assertTrue(any("howtos/volatile.html" in h.source for h in hits))
            self.assertFalse(any("single-page.html" in h.source for h in hits))


if __name__ == "__main__":
    unittest.main()
