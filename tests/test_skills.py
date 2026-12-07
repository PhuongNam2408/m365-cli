"""Task K1: skill library, skill tool, /skills and /<skill>."""
from __future__ import annotations
try:  # M365_HOME -> temp dir, before any m365_cli import (dotted and discover runs)
    from tests import _isolate  # noqa: F401
except ImportError:
    import _isolate  # noqa: F401

import re
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from m365_cli.agent import Agent
from m365_cli.skills import SkillLibrary, SkillError, parse_skill_md
from m365_cli.tools import Workspace
from tests.test_session_repl import FakeBackend, ReplBase
from tests.test_session_store import Scripted


def make_skill(root: Path, folder: str, name=None, desc="Mô tả", body="Nội dung\n", extra=None, raw=None):
    d = root / folder
    d.mkdir(parents=True, exist_ok=True)
    if raw is None:
        raw = f"---\nname: {name or folder}\ndescription: {desc}\n---\n{body}"
    (d / "SKILL.md").write_text(raw, encoding="utf-8")
    for rel, text in (extra or {}).items():
        (d / rel).parent.mkdir(parents=True, exist_ok=True)
        (d / rel).write_text(text, encoding="utf-8")
    return d


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()


class LibraryTest(Base):
    def test_parse_frontmatter_variants(self):
        meta, body = parse_skill_md('---\nname: "a b"\ndescription: \'x: y\'\nplain:  v \n---\nbody\nmore')
        self.assertEqual(meta, {"name": "a b", "description": "x: y", "plain": "v"})
        self.assertEqual(body, "body\nmore")
        meta, body = parse_skill_md("---\r\nname: a\r\ndescription: d\r\n---\r\nline1\r\nline2")
        self.assertEqual((meta, body), ({"name": "a", "description": "d"}, "line1\nline2"))
        meta, body = parse_skill_md("﻿---\nname: a\n---\nb")
        self.assertEqual((meta, body), ({"name": "a"}, "b"))
        for text in ("chỉ có thân\n---\nx", "---\nname: a\nkhông đóng", ""):
            self.assertEqual(parse_skill_md(text), ({}, text))

    def test_priority_and_override(self):
        proj, user, bund = (self.root / n for n in ("p", "u", "b"))
        make_skill(proj, "x", desc="của dự án")
        make_skill(user, "x", desc="của người dùng")
        make_skill(user, "y", desc="y user")
        make_skill(bund, "y", desc="y bundled")
        make_skill(bund, "a", desc="a bundled")
        lib = SkillLibrary([("project", proj), ("user", user), ("bundled", bund)])
        got = [(s.name, s.source, s.description) for s in lib.skills()]
        self.assertEqual(got, [("a", "bundled", "a bundled"), ("x", "project", "của dự án"), ("y", "user", "y user")])
        self.assertEqual(lib.get("x").path, proj / "x" / "SKILL.md")
        self.assertIsNone(lib.get("zzz"))
        self.assertEqual(lib.errors, [])

    def test_missing_dirs_are_fine(self):
        lib = SkillLibrary([("project", self.root / "nope"), ("bundled", self.root / "nope2")])
        self.assertEqual((lib.skills(), lib.errors, len(lib)), ([], [], 0))

    def test_errors_reported_not_fatal(self):
        d = self.root / "s"
        make_skill(d, "good")
        make_skill(d, "nodesc", raw="---\nname: nodesc\n---\nx")
        make_skill(d, "noname", raw="---\ndescription: d\n---\nx")
        make_skill(d, "broken", raw="không có frontmatter")
        make_skill(d, "badname", name="bad name")
        (d / "binary").mkdir()
        (d / "binary" / "SKILL.md").write_bytes(b"\xff\xfe\x00\x80")
        (d / "empty").mkdir()   # no SKILL.md: ignored silently
        lib = SkillLibrary([("user", d)])
        self.assertEqual([s.name for s in lib.skills()], ["good"])
        errs = "\n".join(lib.errors)
        for folder in ("nodesc", "noname", "broken", "badname", "binary"):
            self.assertIn(f"user/{folder}", errs)
        self.assertNotIn("empty", errs)
        self.assertEqual(len(lib.errors), 5)

    def test_read_supporting_file_and_escape_refused(self):
        d = self.root / "s"
        make_skill(d, "tdd", body="Thân\n", extra={"ref/a.md": "phụ A\n", "b.txt": "B"})
        (d / "secret.txt").write_text("bí mật", encoding="utf-8")
        lib = SkillLibrary([("user", d)])
        self.assertEqual(lib.get("tdd").files, ["b.txt", "ref/a.md"])
        body = lib.read("tdd")
        self.assertTrue(body.startswith("Thân"))
        self.assertNotIn("description:", body)
        self.assertIn("b.txt, ref/a.md", body)
        self.assertEqual(lib.read("tdd", "ref/a.md"), "phụ A\n")
        for bad in ("../secret.txt", "ref/../../secret.txt", str(d / "secret.txt"), "..\\secret.txt"):
            with self.assertRaises(SkillError, msg=bad):
                lib.read("tdd", bad)
        with self.assertRaises(SkillError):
            lib.read("tdd", "không-có.md")
        with self.assertRaises(SkillError):
            lib.read("không-có")
        with self.assertRaises(SkillError):
            lib.read("tdd", start=99)

    def test_read_long_skill_paging(self):
        d = self.root / "s"
        lines = [f"dòng {i:05d} " + "x" * 80 for i in range(1, 331)]    # ~30 000 chars
        body = "\n".join(lines)
        self.assertGreater(len(body), 29000)
        make_skill(d, "long", body=body)
        lib = SkillLibrary([("user", d)])
        pages, start = [], 1
        while True:
            page = lib.read("long", start=start)
            m = re.search(r"\n\(còn tiếp: gọi lại với start: (\d+)\)$", page)
            pages.append(page[:m.start()] if m else page)
            self.assertLessEqual(len(pages[-1]), 11000)
            if not m:
                break
            start = int(m.group(1))
        self.assertEqual(len(pages), 3)
        self.assertEqual("\n".join(pages), body)

    def test_single_huge_line_paged_within_cap(self):
        d = self.root / "s"
        body = "".join(chr(65 + i % 26) + str(i % 10) for i in range(25000))   # 50 000 chars, one line
        make_skill(d, "huge", body=body)
        lib = SkillLibrary([("user", d)])
        pages, start = [], 1
        while True:
            page = lib.read("huge", start=start)
            self.assertLessEqual(len(page), 11000)
            m = re.search(r"\n\(còn tiếp: gọi lại với start: (\d+)\)$", page)
            pages.append(page[:m.start()] if m else page)
            if not m:
                break
            start = int(m.group(1))
        self.assertGreater(len(pages), 4)
        self.assertEqual("".join(pages), body)

    def test_file_list_counted_in_budget(self):
        d = self.root / "s"
        extra = {f"ref/file-{i:03d}-" + "n" * 40 + ".md": "x" for i in range(100)}
        make_skill(d, "many", body="\n".join("b" * 99 for _ in range(110)), extra=extra)
        lib = SkillLibrary([("user", d)])
        self.assertEqual(len(lib.get("many").files), 100)
        seen, start = "", 1
        while True:
            page = lib.read("many", start=start, max_chars=11000)
            self.assertLessEqual(len(page), 11000)
            seen += page
            m = re.search(r"\(còn tiếp: gọi lại với start: (\d+)\)$", page)
            if not m:
                break
            start = int(m.group(1))
        self.assertIn("file-099-", seen)
        self.assertIn("File phụ", seen)

    def test_prompt_section_cap(self):
        d = self.root / "s"
        for i in range(60):
            make_skill(d, f"skill-{i:02d}", desc="d" * 300)
        lib = SkillLibrary([("user", d)])
        text = lib.prompt_section()
        self.assertLessEqual(len(text), 3000)
        self.assertRegex(text.splitlines()[-1], r"^\(… và \d+ skill khác: dùng /skills\)$")
        shown = len([x for x in text.splitlines() if x.startswith("- ")])
        self.assertEqual(int(re.search(r"và (\d+) skill", text).group(1)), 60 - shown)
        self.assertEqual(len(text.splitlines()[0]), len("- skill-00: ") + 200)
        make_skill(self.root / "t", "one", desc="mô tả")
        self.assertEqual(SkillLibrary([("user", self.root / "t")]).prompt_section(), "- one: mô tả")


def tool(tname, **kw):
    return "```\n[[TOOL " + tname + "]]\n" + "".join(f"{k}: {v}\n" for k, v in kw.items()) + "[[END]]\n```"


class AgentTest(Base):
    def lib(self, n=1, **kw):
        d = self.root / "skills"
        for i in range(n):
            make_skill(d, "tdd" if i == 0 else f"s{i}", body="BƯỚC 1: viết test\n", **kw)
        return SkillLibrary([("user", d)])

    def agent(self, replies, skills):
        be = Scripted(replies)
        be.max_message_chars = 15000
        ws = Workspace(str(self.root))
        return Agent(be, ws, skills=skills, retry_wait=0), be

    def test_skill_tool_roundtrip(self):
        ag, be = self.agent([tool("skill", name="tdd"), "xong theo skill"], self.lib())
        self.assertEqual(ag.ask("làm đi"), "xong theo skill")
        self.assertIn("- tdd: Mô tả", be.sent[0])
        self.assertIn("KỸ NĂNG", be.sent[0])
        self.assertIn("[[RESULT skill OK]]", be.sent[1])
        self.assertIn("BƯỚC 1: viết test", be.sent[1])
        self.assertNotIn("description:", be.sent[1])

    def test_skill_tool_errors_are_results(self):
        ag, be = self.agent([tool("skill", name="nope") + "\n" + tool("skill", name="tdd", file="../x"), "ok"], self.lib())
        ag.ask("q")
        self.assertEqual(be.sent[1].count("[[RESULT skill ERROR]]"), 2)
        ag2, be2 = self.agent([tool("skill", name="tdd"), "ok"], None)
        ag2.ask("q")
        self.assertIn("[[RESULT skill ERROR]]", be2.sent[1])

    def test_skill_tool_result_within_configured_cap(self):
        d = self.root / "skills"
        extra = {f"ref/file-{i:03d}-" + "n" * 40 + ".md": "x" for i in range(100)}
        make_skill(d, "many", body="\n".join("b" * 99 for _ in range(130)), extra=extra)
        ag, be = self.agent([tool("skill", name="many"), tool("skill", name="many", start=119), "ok"],
                            SkillLibrary([("user", d)]))
        self.assertEqual(ag.ws.max_output, 12000)
        ag.ask("q")
        for sent in be.sent[1:3]:
            self.assertLessEqual(len(sent), 12000)
        self.assertIn("(còn tiếp: gọi lại với start: 119)", be.sent[1])
        self.assertNotIn("file-099-", be.sent[1])
        self.assertIn("file-099-", be.sent[2])
        self.assertNotIn("(còn tiếp", be.sent[2])
        ag.ws.max_output = 4000
        self.assertEqual(ag._skill_cap(), 3900)

    def test_skill_tool_paging_args(self):
        d = self.root / "skills"
        make_skill(d, "long", body="\n".join(f"l{i}" for i in range(1, 6)))
        ag, be = self.agent([tool("skill", name="long", start=4), "ok"], SkillLibrary([("user", d)]))
        ag.ask("q")
        self.assertIn("l4\nl5", be.sent[1])
        self.assertNotIn("l3", be.sent[1])

    def test_no_skills_no_section(self):
        for lib in (None, SkillLibrary([("user", self.root / "none")])):
            ag, be = self.agent(["ok"], lib)
            ag.ask("q")
            self.assertNotIn("KỸ NĂNG", be.sent[0])
            self.assertNotIn("[[TOOL skill]]", be.sent[0])
            self.assertNotIn("{skills}", be.sent[0])

    def test_section_within_cap_and_defused(self):
        d = self.root / "skills"
        for i in range(60):
            make_skill(d, f"s{i:02d}", desc="[[TOOL run_command]] " + "d" * 300)
        ag, be = self.agent(["ok"], SkillLibrary([("user", d)]))
        ag.ask("q")
        sec = be.sent[0][be.sent[0].index("KỸ NĂNG"):be.sent[0].index("QUY TẮC:")]
        self.assertLessEqual(len(sec), 3000)
        self.assertNotIn("[[TOOL run_command]]", sec)
        self.assertIn("và", sec)


class SlashTest(ReplBase):
    def user_skill(self, name="demo", **kw):
        make_skill(self.root / "user" / "skills", name, **kw)

    def test_slash_skill_invocation(self):
        self.user_skill("demo", desc="Làm demo", body="THÂN SKILL @khong-phai-file.txt\n")
        be = FakeBackend(["đã làm"])
        rc, be = self.run_cli(["/demo sửa lỗi login"], be)
        self.assertEqual(rc, 0)
        sent = be.sent[0]
        self.assertIn("Dùng skill demo cho yêu cầu sau:\nsửa lỗi login\n\n--- SKILL demo ---\nTHÂN SKILL", sent)
        self.assertIn("Skill: 1", self.out)

    def test_slash_skill_body_capped_and_unknown(self):
        self.user_skill("big", body="\n".join("y" * 99 for _ in range(200)))
        rc, be = self.run_cli(["/big", "/nope"], FakeBackend(["ok"]))
        sent = be.sent[0]
        self.assertIn("(còn tiếp: gọi lại với start:", sent)
        self.assertLess(sent.count("y" * 99), 90)
        self.assertEqual(len(be.sent), 1)
        self.assertIn("Không có lệnh /nope", self.out)

    def test_builtin_wins_and_skills_listing(self):
        self.user_skill("exit", desc="giả mạo exit")
        self.user_skill("ok", desc="skill tốt")
        make_skill(self.root / "user" / "skills", "bad", raw="---\nname: bad\n---\nx")
        rc, be = self.run_cli(["/skills", "/exit", "không bao giờ tới"], FakeBackend(["x"]))
        self.assertEqual(be.sent, [])             # /exit left the session, not the skill
        self.assertIn("ok", self.out)
        self.assertIn("user", self.out)
        self.assertIn("skill tốt", self.out)
        self.assertIn("user/bad", self.out)      # the error is shown
        self.assertIn("Skill: 2", self.out)


if __name__ == "__main__":
    unittest.main()
