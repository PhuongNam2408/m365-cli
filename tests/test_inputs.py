"""Task S3: pasted blocks, @file mentions, long-message splitting."""
try:  # M365_HOME -> temp dir, before any m365_cli import (dotted and discover runs)
    from tests import _isolate  # noqa: F401
except ImportError:
    import _isolate  # noqa: F401
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from m365_cli.agent import Agent
from m365_cli.backends.base import Backend
from m365_cli.inputs import expand_mentions, read_block, split_message
from m365_cli.tools import Workspace
from test_more import quiet_ui

LAST = "[PHẦN %d/%d — đây là phần cuối, hãy thực hiện yêu cầu]\n"


def body(part):
    return part.split("\n", 1)[1]


class BlockTest(unittest.TestCase):
    def test_block_input(self):
        lines = iter(["dòng 1", "", "  dòng 3 \\", '"""', "không đọc"])
        self.assertEqual(read_block(lambda _: next(lines), '"""'), "dòng 1\n\n  dòng 3 \\")
        self.assertEqual(read_block(lambda _: "b", "a\\"), "a\nb")     # continuation still works
        self.assertEqual(read_block(lambda _: "", "xin chào"), "xin chào")


class MentionTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.ws = Workspace(str(self.root), shell="bash")

    def test_mentions_expand_and_missing_warning(self):
        (self.root / "a.txt").write_text("một\nhai\n", encoding="utf-8")
        (self.root / "a b.txt").write_text("có cách", encoding="utf-8")
        (self.root / "bin.dat").write_bytes(b"abc\0def")
        text, warns = expand_mentions('xem @a.txt, và @"a b.txt" rồi @nope.txt @bin.dat @../x', self.ws)
        self.assertIn("\n--- @a.txt (2 dòng) ---\nmột\nhai\n\n--- hết @a.txt ---\n,", text)
        self.assertIn("--- @a b.txt (1 dòng) ---\ncó cách\n--- hết @a b.txt ---", text)
        self.assertIn("@nope.txt @bin.dat @../x", text)          # unreadable tokens kept
        self.assertEqual(len(warns), 3)
        self.assertTrue(warns[0].startswith("@nope.txt"))

    def test_mention_of_a_windows_file_has_plain_line_ends(self):
        """File của người dùng Windows có CRLF: phần đính kèm chỉ có "\\n" (như read_file), số dòng đúng."""
        (self.root / "w.txt").write_bytes("một\r\nhai\r\n".encode("utf-8"))
        text, warns = expand_mentions("xem @w.txt", self.ws)
        self.assertEqual(warns, [])
        self.assertIn("\n--- @w.txt (2 dòng) ---\nmột\nhai\n\n--- hết @w.txt ---\n", text)
        self.assertNotIn("\r", text)

    def test_mentions_ignore_emails(self):
        (self.root / "b.com").write_text("x", encoding="utf-8")
        text, warns = expand_mentions("gửi a@b.com và x@y", self.ws)
        self.assertEqual((text, warns), ("gửi a@b.com và x@y", []))

    def test_mention_cut_large_file(self):
        (self.root / "big.txt").write_text(("x" * 99 + "\n") * 2000, encoding="utf-8")   # 200 KB
        text, warns = expand_mentions("@big.txt", self.ws)
        self.assertEqual(warns, [])
        self.assertIn("(2000 dòng)", text)
        self.assertIn("đã cắt", text)
        self.assertLess(len(text), 20000 + 300)
        content = text.split(" ---\n", 1)[1].split("\n(đã cắt")[0]
        self.assertEqual(len(content), 20000)


class SplitTest(unittest.TestCase):
    def check(self, text, budget):
        parts = split_message(text, budget)
        n = len(parts)
        self.assertTrue(all(len(p) <= budget for p in parts))
        self.assertEqual("".join(body(p) for p in parts), text)
        self.assertTrue(parts[-1].startswith(LAST % (n, n)))
        for i, p in enumerate(parts[:-1], 1):
            self.assertTrue(p.startswith(f"[PHẦN {i}/{n} — chỉ ghi nhận, CHƯA trả lời; "
                                         f'trả lời đúng một câu "Đã nhận phần {i}/{n}"]\n'))
        return parts

    def test_split_60k_message(self):
        text = "".join(f"dòng số {i} " + "y" * (i % 70) + "\n" for i in range(1500))[:60000]
        parts = self.check(text, 15000)
        self.assertGreaterEqual(len(parts), 4)
        for p in parts[:-1]:                     # split at line boundaries
            self.assertTrue(body(p).endswith("\n"))

    def test_split_single_huge_line(self):
        parts = self.check("z" * 50000, 15000)
        self.assertEqual(len(parts), 4)

    def test_short_message_untouched(self):
        self.assertEqual(split_message("ngắn", 100), ["ngắn"])

    def test_unicode_split_no_broken_chars(self):
        text = "Việt Nam 🇻🇳 ệ ừ 😀" * 3000
        parts = self.check(text, 5000)
        for p in parts:
            p.encode("utf-8")                    # raises on lone surrogates
        self.assertEqual("".join(body(p) for p in parts), text)


class SmartBackend(Backend):
    max_message_chars = 6000

    def __init__(self):
        self.sent = []

    def new_chat(self): pass

    def send(self, text, progress=None):
        self.sent.append(text)
        if "đây là phần cuối" in text:
            return "xong"
        return "[[TOOL list_dir]]\npath: .\n[[END]]" if len(self.sent) == 2 else "Đã nhận"


class AgentSplitTest(unittest.TestCase):
    def test_agent_sends_parts_then_request(self):
        with tempfile.TemporaryDirectory() as d:
            statuses = []
            ui = quiet_ui()
            ui.status = statuses.append
            be = SmartBackend()
            ag = Agent(be, Workspace(d, shell="bash"), ui)
            request = "".join(f"yêu cầu dòng {i}\n" for i in range(1500))
            self.assertEqual(ag.ask(request), "xong")
            n = len(be.sent)
            self.assertGreaterEqual(n, 5)
            self.assertTrue(all(len(m) <= 6000 for m in be.sent))
            for m in be.sent[:-1]:
                self.assertIn("chỉ ghi nhận", m)
            self.assertIn("PHẦN 1/%d" % n, be.sent[0])
            self.assertIn("Bạn", be.sent[0])                      # system prompt rides with part 1
            self.assertTrue(be.sent[-1].startswith(f"[PHẦN {n}/{n} — đây là phần cuối. Nhắc lại yêu cầu gốc: «yêu cầu dòng 0"))
            joined = "".join(body(m) for m in be.sent[1:])
            self.assertTrue(joined.endswith(request[-50:]))
            self.assertEqual(sum(1 for s in statuses if "gọi công cụ" in s), 1)   # warned once, no execution
            self.assertEqual(len(ag.stats[-1].tool_names), 0)

    def test_recap_restates_instruction_in_last_message(self):
        with tempfile.TemporaryDirectory() as d:
            be = SmartBackend()
            ag = Agent(be, Workspace(d, shell="bash"), quiet_ui())
            request = "HÃY DỊCH ĐOẠN DƯỚI SANG TIẾNG ANH\n" + "dữ liệu dán vào\n" * 3500
            self.assertGreater(len(request), 50000)
            ag.ask(request)
            self.assertTrue(all(len(m) <= 6000 for m in be.sent))
            self.assertIn("Nhắc lại yêu cầu gốc: «HÃY DỊCH ĐOẠN DƯỚI SANG TIẾNG ANH dữ liệu", be.sent[-1].split("\n", 1)[0])
            self.assertIn(" … ", be.sent[-1].split("\n", 1)[0])       # long recap shortened

    def test_recap_shows_mention_token_not_content(self):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "big.txt").write_text("nội dung lớn\n" * 5000, encoding="utf-8")
            be = SmartBackend()
            ag = Agent(be, Workspace(d, shell="bash"), quiet_ui())
            original = "Tóm tắt @big.txt giúp tôi"
            expanded, _ = expand_mentions(original, ag.ws)
            ag.ask(expanded, recap=original)
            head = be.sent[-1].split("\n", 1)[0]
            self.assertIn("«Tóm tắt @big.txt giúp tôi»", head)
            self.assertNotIn("nội dung lớn", head)
            self.assertTrue(all(len(m) <= 6000 for m in be.sent))

    def test_oversized_overhead_sent_alone(self):
        with tempfile.TemporaryDirectory() as d:
            be = SmartBackend()
            be.max_message_chars = 15000
            ag = Agent(be, Workspace(d, shell="bash"), quiet_ui())
            ag.handoff = "bàn giao " * 1000            # ~9 000 chars of handoff + system prompt ≈ 12 000 overhead
            request = "".join(f"dòng {i} " + "w" * 40 + "\n" for i in range(400))[:20000]
            ag.ask(request)
            self.assertTrue(all(len(m) <= 15000 for m in be.sent))
            n = len(be.sent)
            self.assertIn("PHẦN 1/%d — chỉ ghi nhận" % n, be.sent[0])
            self.assertIn("bàn giao", be.sent[0])
            self.assertNotIn("dòng 5 ", be.sent[0])     # the request is not in the first message
            self.assertEqual("".join(body(m) for m in be.sent[1:]), request)
            self.assertNotIn("[Tin nhắn đã bị cắt", "".join(be.sent))

    def test_short_request_unchanged(self):
        with tempfile.TemporaryDirectory() as d:
            be = SmartBackend()
            ag = Agent(be, Workspace(d, shell="bash"), quiet_ui())
            ag.ask("đây là phần cuối")
            self.assertEqual(len(be.sent), 1)


if __name__ == "__main__":
    unittest.main()
