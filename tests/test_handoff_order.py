"""Final-review follow-up: a handoff is trimmed according to its own order (an exit chain loses its oldest runs,
an oldest-first list loses its oldest items, a Copilot summary keeps its head and its last section), the handoff goes
before old MEMORY lines in the first message, and a quota switch keeps what the session carried in."""
try:  # M365_HOME -> temp dir, before any m365_cli import (dotted and discover runs)
    from tests import _isolate  # noqa: F401
except ImportError:
    import _isolate  # noqa: F401
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from m365_cli import main as cli_main
from m365_cli.agent import MAX_HANDOFF_CHARS, Agent
from m365_cli.backends.base import Backend, ModelLimitError
from m365_cli.protocol import HANDOFF_PROMPT
from m365_cli.session import SessionStore
from m365_cli.skills import SkillLibrary, default_dirs
from m365_cli.tasks import TaskList
from m365_cli.tools import Workspace
from tests.test_session_repl import FakeBackend, ReplBase

OLD_NOTE = "[… đã lược bớt phần cũ của bản bàn giao]"
MID_NOTE = "[… đã lược bớt phần giữa của bản bàn giao]"
MEMORY_HEAD = "BỘ NHỚ DỰ ÁN (MEMORY.md):\n"
CUT_MARK = "[Tin nhắn đã bị cắt"

SUMMARY = "\n".join(
    ["**(1) Mục tiêu hiện tại:** sửa module đọc công tơ, mã MUC-TIEU-77."]
    + ["**(2) Các file đã sửa hoặc tạo:**"]
    + [f"- src/meter_{i:02d}.c: đổi cách đọc thanh ghi FILE-{i:02d} " + "chi tiết " * 12 for i in range(1, 13)]
    + ["**(3) Các quyết định quan trọng và lý do:**"]
    + [f"- quyết định QD-{i:02d}: dùng DMA cho UART " + "lý do " * 12 for i in range(1, 9)]
    + ["**(4) Việc còn dở / bước tiếp theo:**",
       "- chạy lại toàn bộ test BUOC-TIEP-1",
       "- cập nhật tài liệu giao thức BUOC-TIEP-2"])


class Recorder(Backend):
    """Replies in order (then 'xong'); a leading part gets an acknowledgement."""

    def __init__(self, limit, replies=()):
        self.max_message_chars = limit
        self.replies = list(replies)
        self.sent = []

    def new_chat(self):
        pass

    def send(self, text, progress=None):
        self.sent.append(text)
        if "chỉ ghi nhận" in text.split("\n", 1)[0]:
            return "Đã nhận"
        return self.replies.pop(0) if self.replies else "xong"


class FirstMessageOrderTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name).resolve()
        self.proj = root / "proj"
        self.proj.mkdir()
        self.store_dir = root / "store"
        self.store = SessionStore(self.store_dir, self.proj)
        self.store.ensure()
        (self.store_dir / "MEMORY.md").write_text(
            "".join(f"- [2026-12-07] note {i:02d} " + "m" * 100 + "\n" for i in range(1, 61)), encoding="utf-8")

    def agent(self, limit, facts, replies=()):
        be = Recorder(limit, replies)
        env = [f"fact {i}: " + "đường dẫn công cụ build rất dài " * 4 for i in range(facts)]
        ag = Agent(be, Workspace(str(self.proj), shell="bash", store=self.store_dir), retry_wait=0, env_facts=env,
                   memory_text=lambda: self.store.read_memory(10 ** 9),
                   skills=SkillLibrary(default_dirs(self.store_dir / "skills")),
                   tasks=TaskList(self.store_dir / "tasks.json"))
        return be, ag

    def transcript_handoff(self):
        """What a fallback resume of a crashed session without handoff.md carries: its last exchanges, oldest first."""
        info = self.store.new_session("x")
        (info.dir / "transcript.md").write_text("".join(
            f"## Bạn (10:{i:02d})\nYÊU-CẦU-{i:02d} " + "q" * 120
            + f"\n\n## Copilot (10:{i:02d}, 1 lượt, 1.0 s)\n\nTRẢ-LỜI-{i:02d} " + "a" * 150 + "\n\n"
            for i in range(1, 13)), encoding="utf-8")
        summary = cli_main.transcript_summary(info)
        return Agent._clean_summary(cli_main.HANDOFF_HEADER + "\n" + cli_main.strip_handoff_header(summary))

    def memory_of(self, msg):
        return msg.split(MEMORY_HEAD, 1)[1].split("\n\n", 1)[0]

    def test_review_reproduction_keeps_the_newest_exchanges(self):
        be, ag = self.agent(15000, facts=10)
        ag.handoff = self.transcript_handoff()
        ag.ask("tiếp tục")
        self.assertEqual(len(be.sent), 1)
        first = be.sent[0]
        self.assertLessEqual(len(first), 15000)
        for i in range(8, 13):
            self.assertIn(f"YÊU-CẦU-{i:02d}", first)
        self.assertRegex(self.memory_of(first), r"^\(… đã bỏ \d+ dòng cũ hơn\)\n")   # MEMORY gave way first
        self.assertIn("note 60 ", first)

    def test_tight_budget_drops_the_oldest_exchanges_first(self):
        be, ag = self.agent(15000, facts=30)
        ag.handoff = self.transcript_handoff()
        ag.ask("tiếp tục")
        self.assertEqual(len(be.sent), 1)
        first = be.sent[0]
        self.assertLessEqual(len(first), 15000)
        self.assertNotIn(CUT_MARK, first)
        kept = [i for i in range(1, 13) if f"YÊU-CẦU-{i:02d}" in first]
        self.assertTrue(kept, "no exchange of the handoff reached the first message")
        self.assertEqual(kept, list(range(kept[0], 13)))               # a contiguous run ending at the newest
        self.assertGreater(kept[0], 3)                                 # the oldest went first
        self.assertLess(first.index("Các trao đổi gần nhất:"), first.index(OLD_NOTE))
        self.assertLess(first.index(OLD_NOTE), first.index(f"YÊU-CẦU-{kept[0]:02d}"))   # the note sits at the cut
        self.assertRegex(self.memory_of(first), r"^\(… đã bỏ \d+ dòng cũ hơn\)\n")
        self.assertIn("note 60 ", first)

    def test_compact_summary_keeps_its_last_section(self):
        be, ag = self.agent(15000, facts=30, replies=["xong một", SUMMARY])
        ag.ask("việc một")
        ag.compact()
        self.assertEqual(be.sent[-1], HANDOFF_PROMPT)
        ag.ask("tiếp tục")
        first = be.sent[-1]
        self.assertLessEqual(len(first), 15000)
        for kept in ("MUC-TIEU-77", "(4) Việc còn dở / bước tiếp theo", "BUOC-TIEP-1", "BUOC-TIEP-2"):
            self.assertIn(kept, first)
        self.assertIn(MID_NOTE, first)
        self.assertLess(first.index("MUC-TIEU-77"), first.index(MID_NOTE))
        self.assertLess(first.index(MID_NOTE), first.index("BUOC-TIEP-1"))
        self.assertNotIn("QD-08", first)                               # the middle gave way

    def test_capped_summary_keeps_its_last_section(self):
        long_summary = SUMMARY.replace("chi tiết " * 12, "chi tiết " * 40)
        self.assertGreater(len(long_summary), MAX_HANDOFF_CHARS + 1000)
        capped = Agent._clean_summary(long_summary)
        self.assertLessEqual(len(capped), MAX_HANDOFF_CHARS)
        self.assertTrue(capped.startswith("**(1) Mục tiêu hiện tại:**"))
        self.assertTrue(capped.endswith("- cập nhật tài liệu giao thức BUOC-TIEP-2"))
        self.assertIn(MID_NOTE, capped)

    def test_capped_transcript_summary_keeps_its_newest_exchange(self):
        capped = self.transcript_handoff()                              # over 3000 before the cap
        self.assertLessEqual(len(capped), MAX_HANDOFF_CHARS)
        self.assertIn("YÊU-CẦU-12", capped)
        self.assertNotIn("YÊU-CẦU-03", capped)
        self.assertTrue(capped.startswith(cli_main.HANDOFF_HEADER + "\nCác trao đổi gần nhất:\n" + OLD_NOTE + "\n"))

    def test_capped_exit_chain_loses_its_oldest_run(self):
        run = lambda tag, n: ("(Bản tóm tắt tự động do m365-cli lập.)\nCác yêu cầu gần nhất của tôi:\n"
                              + "\n".join(f"- yêu cầu {tag}-{i} " + "x" * 150 for i in range(n)))
        chain = run("MOI", 3) + "\n\nTrước đó:\n" + run("GIUA", 5) + "\n\nTrước đó:\n" + run("CU", 9)
        self.assertGreater(len(chain), MAX_HANDOFF_CHARS)
        capped = Agent._clean_summary(chain)
        self.assertLessEqual(len(capped), MAX_HANDOFF_CHARS)
        self.assertTrue(capped.startswith(run("MOI", 3)))                # this run whole
        self.assertIn("GIUA-4", capped)
        self.assertNotIn("CU-0", capped)
        self.assertTrue(capped.endswith("\n\nTrước đó:\n" + OLD_NOTE))    # the note where the oldest run was


class QuotaSwitchTest(ReplBase):
    def test_quota_switch_after_a_fallback_resume_keeps_the_carried_handoff(self):
        self.run_cli(["yêu cầu MỘT mã CARRIED-1111"], FakeBackend(["r1"]))

        class Quota(FakeBackend):
            def use_next_model(self):
                return "GPT-6"
        be = Quota(["r2", ModelLimitError("Hết lượt dùng model này"), "r3"], open_ok=False)
        rc, _ = self.run_cli(["yêu cầu HAI", "yêu cầu BA"], be, ["--resume"])
        self.assertEqual(rc, 0)
        self.assertIn("CARRIED-1111", be.sent[0])                        # the fallback resume carried it
        self.assertEqual(be.chats, 2)                                    # the quota switch opened a new chat
        new_first = be.sent[-1]
        self.assertTrue(new_first.endswith("yêu cầu BA"))
        self.assertIn("CARRIED-1111", new_first)                         # ... and still carries it
        self.assertIn("yêu cầu HAI", new_first)
        self.assertLess(new_first.index("yêu cầu HAI"), new_first.index("Trước đó:"))
        self.assertLess(new_first.index("Trước đó:"), new_first.index("CARRIED-1111"))
        (info,) = self.sessions()
        handoff = (info.dir / "handoff.md").read_text(encoding="utf-8")
        self.assertIn("CARRIED-1111", handoff)                           # the exit handoff keeps the earlier run
        self.assertEqual(handoff.count("yêu cầu HAI"), 1)                # this run once, not repeated under Trước đó
        self.assertLess(handoff.index("yêu cầu BA"), handoff.index("CARRIED-1111"))


if __name__ == "__main__":
    unittest.main()
