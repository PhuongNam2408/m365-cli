"""Final review I1: the first message of a chat never exceeds max_message_chars. MEMORY and the handoff share
what the fixed part leaves: the handoff first, MEMORY gives way first (oldest lines dropped, with a note), the
handoff is trimmed only when it still does not fit; an overhead that is over the limit by itself is split at line
boundaries, never cut by _fit."""
try:  # M365_HOME -> temp dir, before any m365_cli import (dotted and discover runs)
    from tests import _isolate  # noqa: F401
except ImportError:
    import _isolate  # noqa: F401
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from m365_cli import runner
from m365_cli.agent import Agent
from m365_cli.backends.base import Backend
from m365_cli.session import SessionStore
from m365_cli.skills import SkillLibrary, default_dirs
from m365_cli.tasks import TaskList
from m365_cli.tools import Workspace
from tests.test_session_repl import FakeBackend, ReplBase

CUT_MARK = "[Tin nhắn đã bị cắt"
HANDOFF_NOTE = "[… đã lược bớt phần cũ của bản bàn giao]"
TRIM_NOTE = "[… đã lược bớt "                        # any trim note of a handoff
MEMORY_HEAD = "BỘ NHỚ DỰ ÁN (MEMORY.md):\n"
REQUEST = "YÊU-CẦU-ĐÂY: dựa vào bộ nhớ dự án, cho biết ghi chú mới nhất."


class Recorder(Backend):
    """Answers leading parts with an acknowledgement and anything else with a final answer."""

    def __init__(self, limit):
        self.max_message_chars = limit
        self.sent = []

    def new_chat(self):
        pass

    def send(self, text, progress=None):
        self.sent.append(text)
        return "Đã nhận" if "chỉ ghi nhận" in text.split("\n", 1)[0] else "xong"


def body(part: str) -> str:
    """A part without its [PHẦN i/n …] prefix line."""
    return part.split("\n", 1)[1] if part.startswith("[PHẦN ") else part


class FirstMessageBudgetTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name).resolve()
        # a long project path (it appears in the system prompt)
        self.proj = root / ("du-an-doc-cong-to-dien-ba-pha-khu-cong-nghiep-" + "x" * 40) / ("firmware-" + "y" * 60)
        self.proj.mkdir(parents=True)
        self.store_dir = root / "store"
        store = SessionStore(self.store_dir, self.proj)
        store.ensure()
        # MEMORY.md well over its 4000-char cap: 60 notes of ~110 chars, the newest one is MOI-NHAT-60
        lines = [f"- [2026-12-07] Ghi chú số {i:02d}: quy ước của dự án về module đọc công tơ, mã GC-{i:02d} "
                 + "z" * 40 for i in range(1, 60)]
        lines.append("- [2026-12-07] Ghi chú mới nhất: MOI-NHAT-60")
        (self.store_dir / "MEMORY.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
        self.store = store
        docs = root / "docs"
        docs.mkdir()
        for n in range(3):
            (docs / f"uart{n}.md").write_text(f"# UART {n}\nBaud rate mặc định là 115200.\n", encoding="utf-8")
        self.docs = docs
        self.cache = root / "cache"

    def agent(self, limit, facts=8):
        be = Recorder(limit)
        ws = Workspace(str(self.proj), shell="bash", store=self.store_dir)
        env = [f"Biến môi trường số {i}: " + "đường dẫn công cụ build rất dài " * 4 for i in range(facts)]
        ag = Agent(be, ws, retry_wait=0, env_facts=env, memory_text=lambda: self.store.read_memory(10 ** 9),
                   skills=SkillLibrary(default_dirs(self.store_dir / "skills")),
                   tasks=TaskList(self.store_dir / "tasks.json"))
        ag.attach_docs(str(self.docs), cache_dir=str(self.cache))
        handoff = ["ĐẦU-BÀN-GIAO: mục tiêu hiện tại là sửa module đọc công tơ."]
        handoff += [f"- việc {i:02d}: đã sửa src/meter_{i:02d}.c, " + "chi tiết thay đổi " * 5 for i in range(1, 40)]
        handoff.append("CUỐI-BÀN-GIAO: phần cũ nhất của bản bàn giao.")
        ag.handoff = Agent._clean_summary("\n".join(handoff)[:2950] + "\nCUỐI-BÀN-GIAO")
        self.assertGreater(len(ag.handoff), 2900)
        return be, ag

    def test_every_section_at_its_cap_fits_one_message(self):
        """MEMORY at its cap + a 3k handoff + docs: the handoff stays whole, MEMORY gives way (with its note)."""
        be, ag = self.agent(15000)
        self.assertEqual(ag.ask(REQUEST), "xong")
        self.assertTrue(all(len(m) <= 15000 for m in be.sent), [len(m) for m in be.sent])
        self.assertFalse([m for m in be.sent if CUT_MARK in m])
        self.assertEqual(len(be.sent), 1)                               # no extra round trip
        first = be.sent[0]
        self.assertIn(REQUEST, first)
        self.assertIn("ĐẦU-BÀN-GIAO", first)                            # the handoff is whole
        self.assertIn("CUỐI-BÀN-GIAO", first)
        self.assertNotIn(TRIM_NOTE, first)
        memory = first.split(MEMORY_HEAD, 1)[1].split("\n\n", 1)[0]
        self.assertRegex(memory, r"^\(… đã bỏ \d+ dòng cũ hơn\)\n")    # MEMORY gave way, and says so
        self.assertLess(len(memory), 3500)                              # below its 4000 cap
        self.assertIn("MOI-NHAT-60", memory)                            # the newest memory line
        self.assertIn("uart", first.lower())                            # the docs section is still there
        self.assertIn("test-driven-development", first)                 # and the skills listing

    def test_memory_gets_less_than_its_cap_oldest_lines_first(self):
        be, ag = self.agent(15000, facts=22)                            # long env facts: little room left
        ag.ask(REQUEST)
        self.assertEqual(len(be.sent), 1)
        first = be.sent[0]
        self.assertLessEqual(len(first), 15000)
        self.assertNotIn(CUT_MARK, first)
        memory = first.split(MEMORY_HEAD, 1)[1].split("\n\n", 1)[0]
        self.assertRegex(memory, r"^\(… đã bỏ \d+ dòng cũ hơn\)\n")     # read_memory's own header note
        self.assertLess(len(memory), 3500)                              # below the 4000 cap
        self.assertIn("MOI-NHAT-60", memory)
        self.assertNotIn("GC-01 ", memory)                              # the oldest notes went first
        self.assertIn("ĐẦU-BÀN-GIAO", first)                            # the handoff did not fit even so:
        self.assertIn(TRIM_NOTE, first)                                 # trimmed, visibly
        self.assertIn(REQUEST, first)

    def test_overhead_over_the_limit_is_split_at_line_boundaries(self):
        be, ag = self.agent(6000)                                       # fixed part alone is over 6000
        self.assertEqual(ag.ask(REQUEST), "xong")
        self.assertGreaterEqual(len(be.sent), 3)
        self.assertTrue(all(len(m) <= 6000 for m in be.sent), [len(m) for m in be.sent])
        self.assertFalse([m for m in be.sent if CUT_MARK in m])
        n = len(be.sent)
        for i, m in enumerate(be.sent[:-1], 1):
            self.assertTrue(m.startswith(f"[PHẦN {i}/{n} — chỉ ghi nhận"), m[:80])
        self.assertTrue(be.sent[-1].startswith(f"[PHẦN {n}/{n} — đây là phần cuối"))
        whole = "".join(body(m) for m in be.sent)
        self.assertEqual(whole, ag._first_message(REQUEST))             # nothing cut, nothing lost
        self.assertIn("MOI-NHAT-60", whole)
        self.assertIn("ĐẦU-BÀN-GIAO", whole)
        self.assertIn("CUỐI-BÀN-GIAO", whole)                           # the handoff stays whole when split
        self.assertNotIn(HANDOFF_NOTE, whole)
        self.assertTrue(whole.endswith(REQUEST))
        for m in be.sent[:-1]:                                          # parts end on a line boundary
            self.assertTrue(body(m).endswith("\n"), repr(m[-40:]))


class ReplMemoryBudgetTest(ReplBase):
    def test_dropped_line_count_is_the_true_count_below_the_cap(self):
        st = self.store()
        for i in range(1, 61):
            st.remember(f"ghi chú {i:02d} " + "x" * 100)
        be = FakeBackend(["ok"])
        be.max_message_chars = 8000                                     # MEMORY gets well under its 4000 cap
        with mock.patch.object(runner, "tool_env", lambda: ({}, [], {})):
            self.run_cli(["hỏi"], be)
        memory = be.sent[0].split(MEMORY_HEAD, 1)[1].split("\n\n", 1)[0]
        self.assertLess(len(memory), 3000)
        head, *kept = memory.split("\n")
        dropped = int(re.fullmatch(r"\(… đã bỏ (\d+) dòng cũ hơn\)", head).group(1))
        self.assertEqual(dropped + len(kept), 60)                       # every note is either kept or counted
        self.assertIn("ghi chú 60 ", kept[-1])


if __name__ == "__main__":
    unittest.main()
