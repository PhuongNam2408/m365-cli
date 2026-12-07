"""Final review I4 (+M11): /help and README.md document what the program really accepts: every command-line option,
every tool Copilot gets, pasted blocks and @file mentions; no test count that goes stale; closing the window is a
crash, /exit closes cleanly."""
try:  # M365_HOME -> temp dir, before any m365_cli import (dotted and discover runs)
    from tests import _isolate  # noqa: F401
except ImportError:
    import _isolate  # noqa: F401
import re
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from m365_cli import main as cli_main
from m365_cli.agent import KNOWN_TOOLS
from m365_cli.inputs import BLOCK_MARK
from tests.test_session_repl import FakeBackend, ReplBase

ROOT = Path(__file__).resolve().parents[1]


def readme() -> str:
    return (ROOT / "README.md").read_text(encoding="utf-8")


def section(text: str, heading: str) -> str:
    """The body of a '## heading' section of the README (up to the next '## ')."""
    start = text.index("\n## " + heading)
    end = text.find("\n## ", start + 4)
    return text[start:end if end != -1 else len(text)]


class HelpTest(ReplBase):
    def test_help_documents_the_input_syntax(self):
        self.run_cli(["/help"], FakeBackend())
        self.assertIn(BLOCK_MARK, self.out)                             # pasted blocks
        self.assertRegex(self.out, r'@\S+\.\w+')                        # @file mention
        self.assertIn('@"', self.out)                                   # @"name with spaces.txt"
        self.assertRegex(self.out, r"[Đđ]óng cửa sổ[^\n]*/resume")      # window close = crash, /resume


class ReadmeTest(unittest.TestCase):
    def test_option_table_lists_every_command_line_option(self):
        table = section(readme(), "Sử dụng")
        missing = []
        for action in cli_main.build_parser()._actions:
            opts = [o for o in action.option_strings if o not in ("-h", "--help")]
            if opts and not any(f"`{o}" in table for o in opts):
                missing.append("/".join(opts))
        self.assertEqual(missing, [])
        self.assertIn("--resume [ID]", table)

    def test_how_it_works_lists_every_tool(self):
        how = section(readme(), "Cách hoạt động")
        self.assertEqual([t for t in KNOWN_TOOLS if f"`{t}`" not in how], [])

    def test_input_features_are_documented(self):
        text = section(readme(), "Sử dụng")
        self.assertIn(BLOCK_MARK, text)
        self.assertIn('@"', text)
        self.assertRegex(text, r"`@[^`\s]+`")

    def test_no_test_count_that_goes_stale(self):
        self.assertIsNone(re.search(r"\b\d+\s+test\b", readme()))

    def test_window_close_is_documented_as_a_crash(self):
        self.assertRegex(readme(), r"[Đđ]óng cửa sổ[^\n]*crash|[Đđ]óng cửa sổ[^\n]*bị ngắt")
        line = next(l for l in readme().splitlines() if re.search(r"[Đđ]óng cửa sổ", l) and "/exit" in l)
        self.assertIn("/resume", line)


if __name__ == "__main__":
    unittest.main()
