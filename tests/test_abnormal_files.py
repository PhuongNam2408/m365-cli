"""Abnormal cases A10-A17 (odd files and a failing store): a MEMORY.md saved by Notepad as UTF-16 or ANSI, with NULs or
binary garbage; a truncated session.json or garbage project.json; a store deleted while running or not writable; a
huge MEMORY.md. Each ends in a warning, never a crash. Also the file-level rules behind them: remember keeps the
user's last line apart, tasks.json that is merely busy is never set aside, claim does not treat an unreadable
session.json as unowned, and /forget deletes only what the user confirmed."""
try:  # M365_HOME -> temp dir, before any m365_cli import (dotted and discover runs)
    from tests import _isolate  # noqa: F401
except ImportError:
    import _isolate  # noqa: F401
import json
import os
import random
import shutil
import sys
import time
import unicodedata
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from m365_cli import main as cli_main
from m365_cli import paths, session
from m365_cli import tasks as tasks_mod
from m365_cli.agent import Agent
from m365_cli.session import MemoryChanged, SessionStore, decode_any, keep_newest_lines, read_text_any
from m365_cli.tasks import TaskList
from m365_cli.tools import Workspace
from tests import abnormal_helpers as H
from tests.test_session_repl import ReplBase
from tests.test_session_store import Scripted
from tests.test_skills import tool
from tests.test_tasks import RecUI

LINES = ["- [2026-12-01] dự án dùng Python 3.9", "- [2026-12-02] thư mục build là out/", "- [2026-12-03] Hà Nội, Đà Nẵng"]
CONFIG = {"max_message_chars": 15000}


TONES = "\u0300\u0301\u0303\u0309\u0323"


def to_cp1258(text: str) -> bytes:
    """Vietnamese in the Windows ANSI page: letters cp1258 lacks as one character are the base letter plus a
    combining tone mark, as Windows itself writes them."""
    out = bytearray()
    for ch in unicodedata.normalize("NFC", text):
        try:
            out += ch.encode("cp1258")
            continue
        except UnicodeEncodeError:
            pass
        d = unicodedata.normalize("NFD", ch)
        mark = "".join(m for m in d if m in TONES)
        base = unicodedata.normalize("NFC", "".join(m for m in d if m not in TONES))
        out += base.encode("cp1258") + mark.encode("cp1258")
    return bytes(out)


class FilesCase(H.AbnormalCase):
    def store_dir(self) -> Path:
        return paths.project_store(self.work, home=self.home)

    def store(self) -> SessionStore:
        return SessionStore(self.store_dir(), self.work)

    def run_p(self, text="xin chào", replies=("xong",), **kw):
        """`-p text` on the fake backend; (exit code, output)."""
        child = self.cli("-p", text, fake=H.fake_backend(self.tmp / "fake.json", list(replies)), config=CONFIG, **kw)
        return child.wait(), child.output()

    def sent(self) -> list:
        """The messages sent to Copilot in the newest session of the project."""
        out = []
        for turns in sorted(self.store_dir().glob("sessions/*/turns.jsonl")):
            out += [json.loads(l)["sent"] for l in turns.read_text(encoding="utf-8").splitlines()]
        return out

    def write_memory(self, raw: bytes) -> Path:
        mem = self.store_dir() / "MEMORY.md"
        mem.parent.mkdir(parents=True, exist_ok=True)
        mem.write_bytes(raw)
        return mem

    def check_converted_on_write(self, mem: Path, original: bytes, expect_lines=LINES):
        """The first run read the odd MEMORY.md (lines in the first message, a warning naming the encoding); a
        remember then leaves UTF-8 with the old lines and the new one, and the original bytes in MEMORY.md.bak."""
        self.assertEqual(mem.read_bytes(), original, "reading must not change the file")
        store = self.store()
        line = store.remember("dòng mới sau chuyển đổi")
        text = mem.read_bytes().decode("utf-8")                    # strict: it is UTF-8 now
        self.assertEqual(text.splitlines(), list(expect_lines) + [line])
        self.assertEqual((mem.parent / "MEMORY.md.bak").read_bytes(), original)
        self.assertTrue(any("MEMORY.md.bak" in n for n in store.take_notices()))
        store.remember("lại một dòng")                              # clean now: no second backup
        self.assertFalse((mem.parent / "MEMORY.md.bak2").exists())


class OddMemoryEncodingTest(FilesCase):
    def test_A10_memory_utf16_bom_is_read_and_converted_on_write(self):
        original = "\r\n".join(LINES).encode("utf-16") + "\r\n".encode("utf-16-le")        # BOM + CRLF, like Notepad
        mem = self.write_memory(original)
        rc, out = self.run_p()
        self.assertEqual(rc, 0, out)
        self.assertIn("utf-16", out)
        self.assertIn("Cảnh báo", out)
        self.assertEqual(out.count("MEMORY.md không phải UTF-8"), 1, out)
        self.assertNotIn("Traceback", out)
        first = self.sent()[0]
        for line in LINES:
            self.assertIn(line, first)
        self.check_converted_on_write(mem, original)

    def test_A11_memory_cp1258_vietnamese_ansi(self):
        original = to_cp1258("\r\n".join(LINES) + "\r\n")
        self.assertNotEqual(original.decode("cp1258"), LINES[0] + "\r\n" + "\r\n".join(LINES[1:]) + "\r\n")  # raw: decomposed
        mem = self.write_memory(original)
        rc, out = self.run_p()
        self.assertEqual(rc, 0, out)
        self.assertIn("cp1258", out)
        self.assertEqual(out.count("MEMORY.md không phải UTF-8"), 1, out)
        first = self.sent()[0]
        for line in LINES:
            self.assertIn(line, first)
        self.check_converted_on_write(mem, original)

    def test_A12_memory_with_nul_and_binary_garbage(self):
        rnd = random.Random(12)
        garbage = bytes(rnd.randrange(256) for _ in range(400))
        original = b"- [2026-12-01] ghi chu \x00\x00 co NUL\n" + garbage + b"\n- [2026-12-02] dong cuoi\x00\n"
        mem = self.write_memory(original)
        rc, out = self.run_p()
        self.assertEqual(rc, 0, out)
        self.assertIn("Cảnh báo", out)
        self.assertNotIn("Traceback", out)
        first = self.sent()[0]
        self.assertNotIn("\x00", first)
        self.assertIn("ghi chu  co NUL", first)
        self.assertIn("dong cuoi", first)
        store = self.store()
        self.assertNotIn("\x00", store.read_memory(10 ** 9))
        self.assertEqual(store.memory_matches("co NUL"), ["- [2026-12-01] ghi chu  co NUL"])
        store.remember("sau rác")
        mem.read_bytes().decode("utf-8")
        self.assertNotIn(b"\x00", mem.read_bytes())
        self.assertEqual((mem.parent / "MEMORY.md.bak").read_bytes(), original)

    def test_decode_any_order_and_cleaning(self):
        self.assertEqual(decode_any("Tiếng Việt\n".encode("utf-8-sig")), ("Tiếng Việt\n", "utf-8", False))
        self.assertEqual(decode_any("Việt".encode("utf-16"))[:2], ("Việt", "utf-16"))
        self.assertEqual(decode_any("Việt".encode("utf-16-be").join([b"\xfe\xff", b""]))[:2], ("Việt", "utf-16"))
        self.assertEqual(decode_any(to_cp1258("Việt"))[:2], ("Việt", "cp1258"))
        self.assertEqual(decode_any(b"\x81\x8a\x8d x")[1:], ("latin-1", False))      # bytes cp1258 does not define
        self.assertEqual(decode_any(b"a\x00b\x07c\td\n"), ("abc\td\n", "utf-8", True))

    def test_read_text_any_reads_a_file(self):
        p = self.tmp / "x.md"
        p.write_bytes("Đà Nẵng\x00".encode("utf-8"))
        self.assertEqual(read_text_any(p), ("Đà Nẵng", "utf-8"))

    def test_memory_warning_is_set_once_and_cleared_when_taken(self):
        self.write_memory(to_cp1258("Việt\n"))
        store = self.store()
        store.read_memory()
        self.assertIn("cp1258", store.memory_warning)
        self.assertIn("cp1258", store.take_memory_warning())
        store.read_memory()
        store.memory_matches("Việt")
        self.assertEqual(store.take_memory_warning(), "")

    def test_forget_on_an_odd_encoding_keeps_the_original_bytes(self):
        original = to_cp1258("\r\n".join(LINES) + "\r\n")
        mem = self.write_memory(original)
        (mem.parent / "MEMORY.md.bak").write_bytes(b"an older backup")
        store = self.store()
        self.assertEqual(store.forget("Hà Nội"), 1)
        self.assertEqual((mem.parent / "MEMORY.md.bak").read_bytes(), b"an older backup")
        self.assertEqual((mem.parent / "MEMORY.md.bak2").read_bytes(), original)
        self.assertEqual(store.last_backup, mem.parent / "MEMORY.md.bak2")
        self.assertEqual(mem.read_bytes().decode("utf-8").splitlines(), LINES[:2])


class BrokenFilesTest(FilesCase):
    def two_sessions(self):
        for text in ("một", "hai"):
            self.assertEqual(self.run_p(text)[0], 0)
        infos = self.store().list_sessions(10)
        self.assertEqual(len(infos), 2)
        return infos

    def test_A13_broken_session_json_listed_and_resume_explains(self):
        newest, oldest = self.two_sessions()
        sj = oldest.dir / "session.json"
        raw = sj.read_bytes()
        sj.write_bytes(raw[: len(raw) // 2])                                      # cut in the middle of the JSON
        fake = H.fake_backend(self.tmp / "fake.json", ["x"])
        listing = self.cli(fake=fake, stdin="/sessions\n/exit\n")
        self.assertEqual(listing.wait(), 0, listing.output())
        row = next(l for l in listing.output().splitlines() if oldest.id in l.split())
        self.assertIn("(hỏng)", row)
        self.assertNotIn("Traceback", listing.output())
        ids = [i.id for i in self.store().list_sessions(10)]
        self.assertIn(newest.id, ids)
        self.assertNotIn(oldest.id, ids)
        broken = [i for i in self.store().list_sessions(10, include_broken=True) if i.status == "broken"]
        self.assertEqual([(i.id, bool(i.title)) for i in broken], [(oldest.id, True)])

        child = self.cli("--resume", oldest.id, "-p", "tiếp", fake=fake, config=CONFIG)
        self.assertEqual(child.wait(), 1, child.output())
        self.assertIn("hỏng", child.output())
        self.assertIn(str(sj), child.output())
        self.assertNotIn("Traceback", child.output())
        self.assertEqual(sj.read_bytes(), raw[: len(raw) // 2], "the broken file is left as it is")

        rc, out = self.run_p("bình thường")                                          # a normal start still works
        self.assertEqual(rc, 0, out)
        self.assertNotIn("Traceback", out)

    def test_resume_by_number_or_id_of_a_broken_session_in_the_repl(self):
        (self.store_dir() / "sessions" / "20260101-000000").mkdir(parents=True)
        (self.store_dir() / "sessions" / "20260101-000000" / "session.json").write_text("{", encoding="utf-8")
        child = self.cli(fake=H.fake_backend(self.tmp / "f.json", ["x"]), stdin="/resume 20260101-000000\n/exit\n")
        self.assertEqual(child.wait(), 0, child.output())
        self.assertIn("bị hỏng", child.output())
        self.assertNotIn("Traceback", child.output())

    def test_A14_broken_project_json_repaired_with_backup(self):
        self.assertEqual(self.run_p()[0], 0)
        pj = self.store_dir() / "project.json"
        pj.write_bytes(b"\x00\xff{ not json at all")
        rc, out = self.run_p("lần hai")
        self.assertEqual(rc, 0, out)
        data = json.loads(pj.read_text(encoding="utf-8"))
        self.assertEqual(data["path"], str(self.work))
        self.assertEqual((self.store_dir() / "project.json.bak").read_bytes(), b"\x00\xff{ not json at all")
        self.assertIn("project.json", out)                                           # said once
        self.assertNotIn("Traceback", out)


class StoreFailureTest(FilesCase):
    def test_A15_store_deleted_while_running(self):
        trace, go = self.tmp / "trace", self.tmp / "go"
        fake = H.fake_backend(self.tmp / "slow.json", [{"wait_for": go, "text": "xong sau 3 giây"}], trace_dir=trace)
        child = self.cli(fake=fake, config=CONFIG, stdin="làm việc đi\n/exit\n")
        sj = lambda: list(self.store_dir().glob("sessions/*/session.json"))
        self.assertTrue(H.wait_for(lambda: bool(sj()) and child.proc.poll() is None))
        self.assertTrue(H.wait_for(lambda: (trace / "send-1").exists()))             # the reply is being awaited
        shutil.rmtree(self.store_dir())
        go.touch()
        self.assertEqual(child.wait(), 0, child.output())
        out = child.output()
        self.assertIn("xong sau 3 giây", out)
        self.assertEqual(out.count("đã bị xóa"), 1, out)
        self.assertIn("); phiên này tiếp tục nhưng không lưu được lịch sử/bộ nhớ.", out)
        self.assertNotIn("Traceback", out)
        self.assertTrue((self.store_dir() / "project.json").is_file())
        folders = list(self.store_dir().glob("sessions/*"))
        self.assertEqual(len(folders), 1)
        self.assertTrue((folders[0] / "session.json").is_file())
        self.assertTrue((folders[0] / "transcript.md").is_file())

    @unittest.skipIf(os.name == "nt", "Windows has no per-folder read-only that stops file creation here")
    @unittest.skipIf(os.name != "nt" and hasattr(os, "geteuid") and os.geteuid() == 0,
                     "root ignores chmod: run as a normal user to exercise a read-only store (the unit test "
                     "test_failing_writes_warn_once covers the same code path everywhere)")
    def test_A16_store_not_writable_session_continues(self):
        self.assertEqual(self.run_p()[0], 0)
        for base, dirs, files in os.walk(self.store_dir()):
            for name in files:
                os.chmod(os.path.join(base, name), 0o444)
        for base, dirs, files in os.walk(self.store_dir(), topdown=False):
            os.chmod(base, 0o555)

        def restore():
            for base, dirs, files in os.walk(self.store_dir()):
                os.chmod(base, 0o755)
        self.addCleanup(restore)
        rc, out = self.run_p("câu hỏi", replies=("đây là trả lời",))
        self.assertEqual(rc, 0, out)
        self.assertIn("đây là trả lời", out)
        self.assertEqual(out.count("Không ghi được vào kho dự án"), 1, out)
        self.assertNotIn("Traceback", out)

    def test_failing_writes_warn_once(self):
        """The A16 path without chmod: every low-level write fails with PermissionError."""
        store = SessionStore(self.tmp / "store", self.work)
        info = store.new_session("x")
        err = PermissionError(13, "Permission denied")
        with mock.patch.object(session, "write_bytes_atomic", side_effect=err), \
                mock.patch.object(session, "write_text_atomic", side_effect=err), \
                mock.patch.object(session, "write_text_lf", side_effect=err), \
                mock.patch.object(session, "_append", side_effect=err):
            store.save(info)
            warning = store.store_warning()
            self.assertTrue(warning.startswith("Không ghi được vào kho dự án (save: [Errno 13] Permission denied"), warning)
            self.assertTrue(warning.endswith(f"{store.memory_dir}); phiên này tiếp tục nhưng không lưu được lịch sử/bộ nhớ."),
                            warning)
            self.assertEqual(store.store_warning(), "")                      # once
            store.touch(info)
            store.append_turn(info, "a", "b", 0.1)
            store.append_exchange(info, "a", "b", 1, 0.1, [])
            store.write_handoff(info, "tóm tắt")
            self.assertEqual(store.store_warning(), "")                      # later failures are not shown again
            self.assertEqual(store.remember("x", raise_errors=False), "")
            with self.assertRaises(OSError):                                 # the remember tool tells Copilot
                store.remember("y")

    def test_unwritable_store_still_gives_a_session(self):
        store = SessionStore(self.tmp / "store", self.work)
        with mock.patch.object(Path, "mkdir", side_effect=PermissionError(13, "Permission denied")), \
                mock.patch.object(session, "write_bytes_atomic", side_effect=PermissionError(13, "denied")):
            info = store.new_session("t")
            store.claim(info)
            store.append_turn(info, "a", "b", 0.1)
        self.assertEqual((info.title, info.status, info.pid), ("t", "active", os.getpid()))
        self.assertIn("Không ghi được", store.store_warning())

    def test_remember_tool_reports_a_failed_write_to_copilot(self):
        root = self.tmp / "proj"
        root.mkdir()
        be = Scripted([tool("remember", text="ghi nhớ"), "xong"])
        be.max_message_chars = 15000
        store = SessionStore(self.tmp / "store", root)
        ag = Agent(be, Workspace(str(root), store=store.memory_dir), RecUI(), remember_fn=store.remember,
                   retry_wait=0)
        with mock.patch.object(session, "_append", side_effect=PermissionError(13, "Permission denied")):
            self.assertEqual(ag.ask("nhớ đi"), "xong")
        self.assertIn("[[RESULT remember ERROR]]", be.sent[1])
        self.assertIn("Permission denied", be.sent[1])

    def test_A17_huge_memory_starts_fast_and_first_message_bounded(self):
        lines = [f"- [2026-01-01] ghi chú số {i}: " + "x" * 30 for i in range(100_000)]
        self.write_memory(("\n".join(lines) + "\n").encode("utf-8"))
        store = self.store()
        t = time.monotonic()
        text = store.read_memory(10 ** 9)
        self.assertIn("ghi chú số 99999", keep_newest_lines(text.splitlines(), 4000))
        self.assertLess(time.monotonic() - t, 5, "the read path itself")
        t = time.monotonic()
        rc, out = self.run_p()
        elapsed = time.monotonic() - t
        self.assertEqual(rc, 0, out)
        self.assertLess(elapsed, 15, "whole start to answer on the fake backend (5 s on a normal machine)")
        first = self.sent()[0]
        self.assertLessEqual(len(first), CONFIG["max_message_chars"])
        self.assertIn("đã bỏ", first)
        self.assertIn("ghi chú số 99999", first)


class RememberNewlineTest(FilesCase):
    def test_remember_after_a_last_line_without_newline(self):
        mem = self.write_memory("- [2026-12-01] một\n- [2026-12-02] hai".encode("utf-8"))
        line = self.store().remember("ba")
        self.assertEqual(mem.read_text(encoding="utf-8").splitlines(),
                         ["- [2026-12-01] một", "- [2026-12-02] hai", line])

    def test_remember_keeps_a_normal_file_and_an_empty_one_as_is(self):
        mem = self.write_memory(b"- a\r\n")
        self.store().remember("b")
        self.assertTrue(mem.read_bytes().startswith(b"- a\r\n- ["))
        mem.write_bytes(b"")
        self.store().remember("c")
        self.assertTrue(mem.read_bytes().startswith(b"- ["))


class TasksFileTest(FilesCase):
    def setUp(self):
        super().setUp()
        self.path = self.tmp / "store" / "tasks.json"
        self.path.parent.mkdir()
        wait = mock.patch.object(tasks_mod, "READ_WAIT", 0)
        wait.start()
        self.addCleanup(wait.stop)

    def reading_fails(self, errors):
        """Path.read_text of tasks.json raises the next of `errors` (an exception, or None for the real read)."""
        real, queue = Path.read_text, list(errors)

        def read_text(p, *a, **kw):
            if p.name == "tasks.json" and queue:
                err = queue.pop(0)
                if err is not None:
                    raise err
            return real(p, *a, **kw)
        return mock.patch.object(Path, "read_text", read_text)

    def test_a_busy_file_is_retried_then_store_busy_and_never_set_aside(self):
        good = json.dumps({"tasks": [{"id": "1", "title": "việc", "status": "pending", "note": ""}]})
        self.path.write_text(good, encoding="utf-8")
        with self.reading_fails([PermissionError(13, "sharing violation")] * (tasks_mod.READ_RETRIES + 1)):
            with self.assertRaises(paths.StoreBusy):
                TaskList(self.path).items()
        self.assertEqual(self.path.read_text(encoding="utf-8"), good)
        self.assertEqual([p.name for p in self.path.parent.iterdir() if p.name.endswith("bak")], [])
        with self.reading_fails([PermissionError(13, "x"), PermissionError(13, "x"), None]):    # transient
            tl = TaskList(self.path)
            self.assertEqual([t.title for t in tl.items()], ["việc"])
            self.assertEqual(tl.take_warning(), "")
        with self.reading_fails([OSError(5, "I/O error")]):
            with self.assertRaises(paths.StoreBusy):
                TaskList(self.path).add("không được mất việc cũ")
        self.assertEqual(self.path.read_text(encoding="utf-8"), good)

    def test_an_existing_backup_is_never_overwritten(self):
        bak = self.path.with_name("tasks.json.bak")
        bak.write_text("bản cũ nhất", encoding="utf-8")
        for n, bad in enumerate(("{không phải json", "[1, 2]"), 2):
            self.path.write_text(bad, encoding="utf-8")
            tl = TaskList(self.path)
            self.assertEqual(tl.items(), [])
            self.assertIn(f"tasks.json.bak{n}", tl.take_warning())
            self.assertEqual(self.path.with_name(f"tasks.json.bak{n}").read_text(encoding="utf-8"), bad)
        self.assertEqual(bak.read_text(encoding="utf-8"), "bản cũ nhất")

    def test_no_save_over_a_broken_file_that_could_not_be_backed_up(self):
        self.path.write_text("{hỏng", encoding="utf-8")
        with mock.patch.object(tasks_mod.os, "replace", side_effect=PermissionError(13, "in use")):
            tl = TaskList(self.path)
            self.assertEqual(tl.items(), [])
            self.assertIn("không giữ được bản cũ", tl.take_warning())
            with self.assertRaises(paths.StoreBusy):
                tl.add("việc")
            with self.assertRaises(paths.StoreBusy):
                tl.clear()
        self.assertEqual(self.path.read_text(encoding="utf-8"), "{hỏng")
        self.path.unlink()
        self.assertEqual(tl.add("việc").id, "1")                                    # fine again once the file is gone

    def test_busy_store_makes_the_first_todo_wait_once(self):
        calls = []

        def busy(path, timeout=10.0):
            calls.append(path)
            raise paths.StoreBusy("Kho dự án đang bận")
        root = self.tmp / "proj"
        root.mkdir()
        be = Scripted([tool("todo", action="add", title="việc"), "xong"])
        be.max_message_chars = 15000
        ag = Agent(be, Workspace(str(root)), RecUI(), tasks=TaskList(self.path), retry_wait=0)
        with mock.patch.object(tasks_mod, "file_lock", busy):
            self.assertEqual(ag.ask("làm đi"), "xong")
        self.assertEqual(len(calls), 1, calls)
        self.assertIn("[[RESULT todo ERROR]]", be.sent[1])

    def test_take_warning_does_not_load(self):
        with mock.patch.object(tasks_mod, "file_lock", side_effect=AssertionError("loaded")):
            self.assertEqual(TaskList(self.path).take_warning(), "")


class ClaimFileTest(FilesCase):
    def setUp(self):
        super().setUp()
        self.store_ = SessionStore(self.tmp / "store", self.work)
        self.info = self.store_.new_session("phiên")
        self.sj = self.info.dir / "session.json"

    def test_unreadable_session_json_is_busy_not_unowned(self):
        before = self.sj.read_bytes()
        real = Path.read_text

        def read_text(p, *a, **kw):
            if p.name == "session.json":
                raise PermissionError(13, "sharing violation")
            return real(p, *a, **kw)
        with mock.patch.object(Path, "read_text", read_text):
            with self.assertRaises(paths.StoreBusy):
                self.store_.claim(self.info)
        self.assertEqual(self.sj.read_bytes(), before)

    def test_corrupt_session_json_is_kept_and_written_again(self):
        self.sj.write_text('{"id": "x", "tit', encoding="utf-8")
        self.store_.claim(self.info)
        self.assertEqual(self.sj.with_name("session.json.bak").read_text(encoding="utf-8"), '{"id": "x", "tit')
        self.assertEqual(self.store_.load(self.info.id).pid, os.getpid())
        notes = self.store_.take_notices()
        self.assertTrue(any("session.json.bak" in n for n in notes), notes)
        self.sj.write_text("[]", encoding="utf-8")                                   # valid JSON, wrong shape
        self.store_.claim(self.info)
        self.assertEqual(self.sj.with_name("session.json.bak2").read_text(encoding="utf-8"), "[]")

    def test_missing_session_json_is_written_again_without_a_backup(self):
        self.sj.unlink()
        self.store_.claim(self.info)
        self.assertEqual(self.store_.load(self.info.id).pid, os.getpid())
        self.assertFalse(self.sj.with_name("session.json.bak").exists())


class ForgetConfirmedTest(FilesCase):
    def test_forget_refuses_lines_that_differ_from_the_confirmed_ones(self):
        mem = self.write_memory("\n".join(f"- ghi chú {i}" for i in range(5)).encode("utf-8") + b"\n")
        store = self.store()
        shown = store.memory_matches("ghi chú")
        with mem.open("a", encoding="utf-8") as f:
            f.write("- ghi chú thêm từ cửa sổ khác\n")
        before = mem.read_bytes()
        with self.assertRaises(MemoryChanged):
            store.forget("ghi chú", expected=shown)
        self.assertEqual(mem.read_bytes(), before)
        self.assertFalse((mem.parent / "MEMORY.md.bak").exists())
        self.assertEqual(store.forget("ghi chú", expected=store.memory_matches("ghi chú")), 6)


class ForgetReplTest(ReplBase):
    def test_forget_in_the_repl_deletes_only_what_was_confirmed(self):
        mem = self.store_dir() / "MEMORY.md"
        mem.parent.mkdir(parents=True)
        mem.write_text("".join(f"- ghi chú {i}\n" for i in range(6)), encoding="utf-8")

        def yes_after_another_window_wrote(prompt):
            with mem.open("a", encoding="utf-8") as f:
                f.write("- ghi chú viết trong lúc chờ\n")
            return True
        with mock.patch.object(cli_main, "ask_yes", yes_after_another_window_wrote):
            rc, _ = self.run_cli(["/forget ghi chú"])
        self.assertEqual(rc, 0, self.out)
        self.assertEqual(len(mem.read_text(encoding="utf-8").splitlines()), 7, self.out)
        self.assertIn("MEMORY.md đã đổi", self.out)
        self.assertIn("Chưa xóa dòng nào", self.out)
        self.assertFalse((mem.parent / "MEMORY.md.bak").exists())


if __name__ == "__main__":
    unittest.main()
