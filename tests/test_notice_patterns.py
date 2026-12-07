"""R9: quota-notice matching (browser-free)."""
try:
    from tests import _isolate  # noqa: F401
except ImportError:
    import _isolate  # noqa: F401
import json
import unittest

from m365_cli import paths
from m365_cli.backends.edge import is_limit_notice

SONNET = "Sonnet access used for today. You're now using Auto. You can use Sonnet again tomorrow."
GPT = ("You've used today's GPT 6.2 Sol access. You are now using Auto. "
       "GPT 6.2 Sol will be available again tomorrow.")
OPUS = ("You've used your available priority access to the Opus model for today. You can choose "
        "another available model or wait until tomorrow to use the Opus model again.")


class IsLimitNoticeTests(unittest.TestCase):
    def setUp(self):
        with open(paths.resource_dir() / "selectors.json", encoding="utf-8") as f:
            self.pats = json.load(f)["limit_patterns"]

    def test_matches(self):
        for text in (SONNET, SONNET.replace("'", "’"), SONNET.replace("Auto. ", "Auto. "),
                     SONNET.replace("Auto. ", "Auto.\n  "),
                     GPT, GPT.replace("'", "’"), OPUS):
            self.assertTrue(is_limit_notice(text, self.pats), text)

    def test_no_match(self):
        for text in ("Something went wrong. Please try again.", "Đã có lỗi xảy ra, vui lòng thử lại."):
            self.assertFalse(is_limit_notice(text, self.pats), text)

    def test_pattern_is_normalized_too(self):
        self.assertTrue(is_limit_notice("You’ve used today’s quota", ["used today's"]))
        self.assertFalse(is_limit_notice("anything", ["", None]))


if __name__ == "__main__":
    unittest.main()
