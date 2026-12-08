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
from m365_cli.agent import EARLIER_SEP, HANDOFF_HEADER, MAX_HANDOFF_CHARS, Agent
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


def near_cap_summary(tag: str, size: int = 2950) -> str:
    """A summary Copilot wrote, about `size` chars: a "(1) Mục tiêu" head and a "(4) Việc còn dở" last section."""
    head = f"**(1) Mục tiêu hiện tại:** sửa module đọc công tơ MUC-TIEU-{tag}\n**(2) Các file đã sửa:**\n"
    tail = f"\n**(4) Việc còn dở / bước tiếp theo:**\n- chạy lại test BUOC-TIEP-{tag}"
    lines, i = [], 0
    while len(head) + len("\n".join(lines)) + len(tail) < size - 60:
        i += 1
        lines.append(f"- src/meter_{i:02d}.c: đổi cách đọc thanh ghi " + "chi tiết " * 5)
    return head + "\n".join(lines) + tail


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

    def test_capped_exit_chain_trims_its_oldest_run_by_its_order(self):
        run = lambda tag, n: ("(Bản tóm tắt tự động do m365-cli lập.)\nCác yêu cầu gần nhất của tôi:\n"
                              + "\n".join(f"- yêu cầu {tag}-{i} " + "x" * 150 for i in range(n)))
        chain = run("MOI", 3) + "\n\nTrước đó:\n" + run("GIUA", 5) + "\n\nTrước đó:\n" + run("CU", 9)
        self.assertGreater(len(chain), MAX_HANDOFF_CHARS)
        capped = Agent._clean_summary(chain)
        self.assertLessEqual(len(capped), MAX_HANDOFF_CHARS)
        self.assertTrue(capped.startswith(run("MOI", 3) + EARLIER_SEP + run("GIUA", 5) + EARLIER_SEP))  # newer whole
        oldest = capped.rsplit(EARLIER_SEP, 1)[1]                       # the oldest run, trimmed in the room left
        self.assertIn(OLD_NOTE, oldest)                                 # ... its oldest requests went, visibly
        self.assertNotIn("CU-0", oldest)
        self.assertIn("CU-8", oldest)                                   # ... its newest stayed

    def test_capped_chain_trims_a_near_cap_earlier_summary_instead_of_dropping_it(self):
        """The re-review's reproduction: one request + "Trước đó:" + a 2950-char summary Copilot wrote."""
        earlier = near_cap_summary("88")
        self.assertTrue(2900 < len(earlier) <= MAX_HANDOFF_CHARS)
        run = "(Bản tóm tắt tự động do m365-cli lập.)\nCác yêu cầu gần nhất của tôi:\n- yêu cầu MOT-77"
        capped = Agent._clean_summary(run + EARLIER_SEP + earlier)
        self.assertLessEqual(len(capped), MAX_HANDOFF_CHARS)
        self.assertTrue(capped.startswith(run + EARLIER_SEP))
        for kept in ("yêu cầu MOT-77", "MUC-TIEU-88", "(4) Việc còn dở", "BUOC-TIEP-88"):
            self.assertIn(kept, capped)
        self.assertIn(MID_NOTE, capped)
        self.assertGreater(len(capped), MAX_HANDOFF_CHARS - 200)        # it used the room, not a stub

    def test_capped_three_run_chain_trims_the_middle_run_and_drops_the_oldest(self):
        newest = ("(Bản tóm tắt tự động do m365-cli lập.)\nCác yêu cầu gần nhất của tôi:\n"
                  + "\n".join(f"- yêu cầu MOI-{i} " + "y" * 150 for i in (1, 2)))
        middle = near_cap_summary("GIUA", 2900)                         # cannot stay whole next to the newest run
        oldest = ("(Bản tóm tắt tự động do m365-cli lập.)\nCác yêu cầu gần nhất của tôi:\n"
                  + "\n".join(f"- yêu cầu CU-{i} " + "x" * 150 for i in range(8)))
        capped = Agent._clean_summary(newest + EARLIER_SEP + middle + EARLIER_SEP + oldest)
        self.assertLessEqual(len(capped), MAX_HANDOFF_CHARS)
        self.assertTrue(capped.startswith(newest + EARLIER_SEP))         # the newest run whole
        for kept in ("MUC-TIEU-GIUA", "(4) Việc còn dở", "BUOC-TIEP-GIUA"):
            self.assertIn(kept, capped)                                  # the middle run trimmed, not dropped
        self.assertIn(MID_NOTE, capped)
        self.assertNotIn("CU-", capped)                                  # the oldest run dropped ...
        self.assertTrue(capped.endswith(EARLIER_SEP + OLD_NOTE))         # ... with the note where it was

    def test_first_message_trims_a_large_earlier_run_instead_of_dropping_it(self):
        be, ag = self.agent(15000, facts=30)                            # the handoff has to be trimmed
        run = "(Bản tóm tắt tự động do m365-cli lập.)\nCác yêu cầu gần nhất của tôi:\n- yêu cầu MOT-77"
        ag.handoff = Agent._clean_summary(HANDOFF_HEADER + "\n" + run + EARLIER_SEP + near_cap_summary("88"))
        ag.ask("tiếp tục")
        first = be.sent[0]
        self.assertLessEqual(len(first), 15000)
        for kept in ("yêu cầu MOT-77", "Trước đó:", "MUC-TIEU-88", "BUOC-TIEP-88"):
            self.assertIn(kept, first)
        self.assertIn(MID_NOTE, first)


class QuotaBackend(Recorder):
    """The second message hits the model's quota; another model is available."""

    def __init__(self):
        super().__init__(15000)
        self.n = 0

    def use_next_model(self):
        return "GPT-6"

    def send(self, text, progress=None):
        self.n += 1
        if self.n == 2:
            self.sent.append(text)
            raise ModelLimitError("Hết lượt dùng model này")
        return super().send(text, progress)


class NearCapCarriedTest(unittest.TestCase):
    def test_quota_switch_keeps_a_near_cap_carried_summary(self):
        with tempfile.TemporaryDirectory() as d:
            be = QuotaBackend()
            ag = Agent(be, Workspace(d, shell="bash"), retry_wait=0)
            ag.earlier = near_cap_summary("88")                          # what SessionRepl.resume records
            ag.handoff = Agent._clean_summary(HANDOFF_HEADER + "\n" + ag.earlier)
            ag.ask("yêu cầu một")
            ag.ask("yêu cầu hai")                                        # quota -> automatic summary -> new chat
            new_first = be.sent[-1]
            self.assertTrue(new_first.endswith("yêu cầu hai"))
            for kept in ("yêu cầu một", "Trước đó:", "MUC-TIEU-88", "BUOC-TIEP-88"):
                self.assertIn(kept, new_first)
            self.assertLessEqual(len(ag.handoff), MAX_HANDOFF_CHARS)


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
