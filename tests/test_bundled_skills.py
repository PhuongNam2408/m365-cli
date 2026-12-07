"""The bundled skills under <repo>/skills (adapted from superpowers, MIT)."""
try:  # M365_HOME -> temp dir, before any m365_cli import (dotted and discover runs)
    from tests import _isolate  # noqa: F401
except ImportError:
    import _isolate  # noqa: F401
import re
import unittest
from pathlib import Path

from m365_cli import paths
from m365_cli.skills import SkillLibrary, parse_skill_md

SKILLS = Path(__file__).resolve().parent.parent / "skills"
NAMES = ["brainstorming", "executing-plans", "receiving-code-review", "requesting-code-review",
         "subagent-driven-development", "systematic-debugging", "test-driven-development", "using-skills",
         "verification-before-completion", "writing-plans", "writing-skills"]
FORBIDDEN = ["TodoWrite", "TaskCreate", "Task tool", "Skill tool", "superpowers:"]
FILE_REF = re.compile(r"(?:name:\s*`?([A-Za-z0-9_.-]+)`?[,;\s]+(?:and\s+)?)?\bfile:\s*`?([A-Za-z0-9_./-]+\.[A-Za-z0-9]+)`?")


def md_files():
    return sorted(p for p in SKILLS.rglob("*") if p.is_file() and p.suffix in (".md", ".ts") and p.name != "NOTICE.md")


class BundledSkillsTest(unittest.TestCase):
    def test_exactly_the_eleven_skills(self):
        lib = SkillLibrary([("bundled", SKILLS)])
        self.assertEqual(lib.errors, [])
        self.assertEqual([s.name for s in lib.skills()], sorted(NAMES))

    def test_resource_dir_points_at_them(self):
        self.assertEqual((paths.resource_dir() / "skills").resolve(), SKILLS.resolve())

    def test_frontmatter_and_size(self):
        for name in NAMES:
            text = (SKILLS / name / "SKILL.md").read_text(encoding="utf-8")
            meta, body = parse_skill_md(text)
            self.assertEqual(meta.get("name"), name)
            self.assertTrue(meta.get("description", "").strip(), name)
            self.assertLessEqual(len(body), 30000, name)
            self.assertTrue(body.lstrip().startswith("## Dùng trong m365-cli"), name)

    def test_no_claude_code_leftovers(self):
        for p in md_files():
            for n, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1):
                for tok in FORBIDDEN:
                    self.assertNotIn(tok, line, f"{p.relative_to(SKILLS)}:{n}")

    def test_no_dropped_file_types(self):
        bad = [p for p in SKILLS.rglob("*") if p.is_file() and (p.suffix in (".sh", ".js", ".cjs", ".html", ".dot")
                                                              or "scripts" in p.relative_to(SKILLS).parts)]
        self.assertEqual(bad, [])

    def test_file_references_exist(self):
        for p in md_files():
            own = p.relative_to(SKILLS).parts[0]
            for line in p.read_text(encoding="utf-8").splitlines():
                for m in FILE_REF.finditer(line):
                    skill, f = m.group(1) or own, m.group(2)
                    if skill not in NAMES:
                        skill = own
                    self.assertTrue((SKILLS / skill / f).is_file(), f"{p.relative_to(SKILLS)}: {skill}/{f}")

    def test_supporting_files_are_always_read_with_skill_and_file(self):
        """A mention of a supporting file's name must carry a `file:` instruction on the same line."""
        names = sorted({f.name for f in SKILLS.rglob("*") if f.is_file() and f.name not in ("SKILL.md", "NOTICE.md")})
        for p in md_files():
            for n, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1):
                for name in names:
                    if re.search(r"(?<![A-Za-z0-9_.-])" + re.escape(name) + r"(?![A-Za-z0-9_-])", line):
                        self.assertIn("file:", line, f"{p.relative_to(SKILLS)}:{n} mentions {name} without `skill` + file:")

    def test_no_old_names_or_layout(self):
        for p in sorted(f for f in SKILLS.rglob("*") if f.is_file()):
            for n, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1):
                if p.name == "NOTICE.md" and "Jesse Vincent" in line:
                    continue
                for tok in ("copilot_memory", "copilot-cli", "copilot_cli"):
                    self.assertNotIn(tok, line, f"{p.relative_to(SKILLS)}:{n}")

    def test_store_paths_use_known_folders(self):
        seen = 0
        for p in md_files():
            for m in re.finditer(r"m365:([A-Za-z0-9_./<>-]+)", p.read_text(encoding="utf-8")):
                seen += 1
                self.assertRegex(m.group(1), r"^(plans|specs|skills)(/|$)", f"{p.relative_to(SKILLS)}: m365:{m.group(1)}")
        self.assertGreater(seen, 10)

    def test_notice(self):
        text = (SKILLS / "NOTICE.md").read_text(encoding="utf-8")
        for needle in ("MIT", "Jesse Vincent", "Copyright (c) 2025 Jesse Vincent", "7.0.2"):
            self.assertIn(needle, text)
        for n in NAMES:
            self.assertIn(n, text)


if __name__ == "__main__":
    unittest.main()
