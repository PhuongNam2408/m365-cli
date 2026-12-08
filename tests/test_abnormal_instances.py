"""Abnormal cases A18-A29 (instances and session lifecycle) and the store items parked for them.

One m365-cli per Edge profile: a second or third window (same folder or another) is refused at once with the
holder's pid and folder (exit 2), writes nothing to the store, and the window that runs is not disturbed; a session
open in a live window is never taken by --resume under M365_CLI_UNATTENDED=1 (exit 1). A window killed mid-request
is offered again, one killed right after it started is closed quietly; Ctrl+C while starting ends with exit 130 and
no active session; m365-cli refuses to work inside its own user dir (start, -C, /cd), /cd into a file, and an
M365_HOME that names a file; odd /resume inputs and one folder spelled several ways end in clear messages and one
store. Parked items: crash marking skips a busy session after about a second, a read-only store never lets a claim
displace a live window, a broken project.json is set aside once per process and under its lock; the daemon holds
the instance lock only around an agent job."""
try:  # M365_HOME -> temp dir, before any m365_cli import (dotted and discover runs)
    from tests import _isolate  # noqa: F401
except ImportError:
    import _isolate  # noqa: F401
import json
import os
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from m365_cli import main as cli_main
from m365_cli import paths, procinfo, runner, session
from m365_cli.session import SessionStore
from tests import abnormal_helpers as H
from tests.test_abnormal_store import CLI_AT_ONCE, HOLD_LOCK
from tests.test_session_liveness import OTHER, probe_with
from tests.test_session_repl import URL, FakeBackend, ReplBase

MEMORY = "- [2026-12-01] dự án dùng Python 3.9\n- [2026-12-02] thư mục build là out/\n".encode("utf-8")
BUSY_TAIL = ("Mỗi Edge profile chỉ dùng được cho một m365-cli mỗi lúc: hãy dùng cửa sổ đó, hoặc /exit ở đó rồi "
             "chạy lại.")

HOLD_INSTANCE = """
    import sys, time
    from pathlib import Path
    from m365_cli.paths import InstanceLock
    if InstanceLock(Path(sys.argv[1])).acquire(cwd=sys.argv[3]) is not None:
        raise SystemExit("Edge profile đang bị giữ")
    Path(sys.argv[2]).touch()
    time.sleep(120)
"""

ENSURE_AT_ONCE = """
    import sys
    from pathlib import Path
    from m365_cli.session import SessionStore
    from tests.abnormal_helpers import barrier_wait
    store = SessionStore(Path(sys.argv[1]), Path(sys.argv[2]))
    barrier_wait(sys.argv[3], sys.argv[4])
    store.ensure()
"""


def lock_info(profile: Path) -> dict:
    """What the holder of a profile's instance lock wrote about itself."""
    return json.loads(Path(str(profile) + ".m365.lock.json").read_text(encoding="utf-8"))


def lock_free(path: Path) -> bool:
    try:
        with paths.file_lock(path, timeout=0):
            return True
    except paths.StoreBusy:
        return False


class InstanceCase(H.AbnormalCase):
    def profile(self, name: str = "p1") -> Path:
        return self.tmp / "profiles" / name

    def config(self, name: str = "p1") -> dict:
        """A child's config: an Edge profile folder of its own under tmp (two children given one name share it)."""
        return {"profile_dir": str(self.profile(name))}

    def store_dir(self, work=None) -> Path:
        return paths.project_store(work or self.work, home=self.home)

    def store(self, work=None) -> SessionStore:
        return SessionStore(self.store_dir(work), work or self.work)

    def sessions(self, work=None) -> list:
        return self.store(work).list_sessions(10 ** 9, include_broken=True)

    def wait_file(self, path, child) -> None:
        """Until the child made `path` (a trace mark of the fake backend); a child that ends first fails the test."""
        path = Path(path)
        H.wait_for(lambda: path.exists() or child.proc.poll() is not None)
        self.assertTrue(path.exists(), f"tiến trình con không tới {path.name}:\n{child.output()}")

    def wait_ready(self, child, ready) -> None:
        self.wait_file(ready, child)

    def wait_session(self, child, work=None):
        """Until the child opened its session (session.json names its process): that session."""
        def opened():
            return [i for i in self.sessions(work) if i.status == "active" and i.pid]
        H.wait_for(lambda: opened() or child.proc.poll() is not None)
        found = opened()
        self.assertTrue(found, f"tiến trình con không mở được phiên:\n{child.output()}")
        return found[0]

    def wait_profile_free(self, name: str = "p1") -> None:
        """Until nobody holds the instance lock of a profile (the OS drops the lock of a killed window)."""
        lock = paths.InstanceLock(self.profile(name))

        def free():
            if lock.acquire(wait=0) is None:
                lock.release()
                return True
            return False
        self.assertTrue(H.wait_for(free, interval=0.05), "Edge profile vẫn bị giữ")

    def busy_window(self, name: str = "p1", work=None):
        """A window that has sent its request ("câu hỏi một") and waits for Copilot until self.go exists."""
        self.go = self.tmp / "go"
        trace = self.tmp / f"trace-{name}"
        fake = H.fake_backend(self.tmp / f"busy-{name}.json",
                              [{"wait_for": self.go, "text": "trả lời của cửa sổ một"}], trace_dir=trace)
        child = self.cli(fake=fake, config=self.config(name), cwd=work or self.work, unattended=False,
                         stdin="câu hỏi một\n/exit\n")
        self.wait_file(trace / "send-1", child)
        return child

    def finish_busy(self, child) -> None:
        self.go.touch()
        self.assertEqual(child.wait(), 0, child.output())
        self.assertIn("trả lời của cửa sổ một", child.output())

    def refused(self, child, pid: int, folder: Path) -> str:
        """The child was refused because another m365-cli (pid, folder) holds the profile."""
        rc, out = child.wait(), child.output()
        self.assertEqual(rc, 2, out)
        self.assertIn(f"m365-cli đang chạy ở cửa sổ khác (pid {pid}, thư mục {folder}, từ ", out)
        self.assertIn(BUSY_TAIL, out)
        self.assertNotIn("Traceback", out)
        return out


# ---------------------------------------------------------------------------------------------------- the lock
class InstanceLockTest(InstanceCase):
    def test_lock_beside_the_profile_names_its_holder(self):
        """Khóa nằm cạnh thư mục Edge profile (không bao giờ bên trong: thư mục đó thuộc về Edge) và ghi pid, thời điểm
        khởi động, thư mục, giờ bắt đầu của tiến trình giữ; khóa thứ hai trên cùng profile bị từ chối với đúng thông tin
        đó cho tới khi khóa được nhả."""
        profile = self.profile()
        lock = paths.InstanceLock(profile)
        self.assertIsNone(lock.acquire(cwd=self.work))
        self.assertIsNone(lock.acquire(cwd=self.work))                    # already held here: still None
        self.assertEqual(lock.path, self.tmp / "profiles" / "p1.m365.lock")
        self.assertFalse(profile.exists())                                # nothing made inside (or as) the profile
        info = lock_info(profile)
        self.assertEqual(sorted(info), ["cwd", "pid", "since", "start"])
        self.assertEqual((info["pid"], info["cwd"]), (os.getpid(), str(self.work)))
        self.assertEqual(info["start"], session.process_start(os.getpid()))
        self.assertRegex(info["since"], r"^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d$")
        other = paths.InstanceLock(profile)
        self.assertEqual(other.acquire(wait=0), info)
        lock.release()
        self.assertFalse(Path(str(profile) + ".m365.lock.json").exists())
        self.assertIsNone(other.acquire(wait=0))
        other.release()
        lock.release()                                                    # twice: nothing happens

    def test_stale_holder_file_never_blocks(self):
        """Thông tin do một tiến trình đã chết để lại (bị kill trước đó) không chặn ai: khóa của hệ điều hành quyết định."""
        info_file = Path(str(self.profile()) + ".m365.lock.json")
        info_file.parent.mkdir(parents=True)
        info_file.write_text(json.dumps({"pid": H.dead_pid(), "start": 1, "cwd": "X", "since": "2026-01-01 00:00:00"}),
                             encoding="utf-8")
        lock = paths.InstanceLock(self.profile())
        self.assertIsNone(lock.acquire(wait=0))
        self.assertEqual(lock_info(self.profile())["pid"], os.getpid())
        lock.release()

    def test_killed_holder_never_blocks(self):
        """Tiến trình đang giữ Edge profile bị kill: hệ điều hành nhả khóa, lần chạy sau lấy được ngay (không có khóa
        mồ côi)."""
        ready = self.tmp / "held"
        holder = self.python(HOLD_INSTANCE, self.profile(), ready, self.work)
        self.wait_ready(holder, ready)
        busy = paths.InstanceLock(self.profile()).acquire(wait=0)
        self.assertEqual(busy["cwd"], str(self.work))
        holder.kill()
        self.wait_profile_free()

    def test_busy_message(self):
        """Thông báo từ chối theo đúng câu của spec; giờ bắt đầu của hôm khác có kèm ngày; thiếu thông tin thì nói rõ."""
        today = time.strftime("%Y-%m-%d")
        msg = paths.instance_busy_message({"pid": 12, "start": 5, "cwd": "D:\\cmcell", "since": f"{today} 09:05:33"})
        self.assertEqual(msg, "m365-cli đang chạy ở cửa sổ khác (pid 12, thư mục D:\\cmcell, từ 09:05). " + BUSY_TAIL)
        older = paths.instance_busy_message({"pid": 12, "start": 5, "cwd": "D:\\x", "since": "2026-01-02 09:05:00"})
        self.assertIn("(pid 12, thư mục D:\\x, từ 09:05 ngày 02/01/2026)", older)
        unknown = paths.instance_busy_message({"pid": None, "start": None, "cwd": None, "since": None})
        self.assertEqual(unknown, "m365-cli đang chạy ở cửa sổ khác (không đọc được pid và thư mục của nó). "
                         + BUSY_TAIL)


# ---------------------------------------------------------------------------------------------- A18-A21
class SecondWindowTest(InstanceCase):
    def test_A18_second_instance_same_folder_refused(self):
        """Mở m365-cli lần thứ hai trong cùng thư mục, cùng Edge profile, khi cửa sổ thứ nhất đang chờ Copilot trả lời:
        cửa sổ thứ hai bị từ chối ngay (mã 2, không chờ cửa sổ kia), nêu pid và thư mục của cửa sổ đang chạy, không ghi
        gì vào kho; cửa sổ thứ nhất vẫn trả lời xong bình thường; kho có đúng một phiên."""
        first = self.busy_window()
        holder = lock_info(self.profile())
        (info,) = self.sessions()
        self.assertEqual(info.pid, holder["pid"])                          # the window that holds the profile
        second = self.cli(fake=H.fake_backend(self.tmp / "f2.json", ["không được gửi"]), config=self.config(),
                          unattended=False, stdin="câu hỏi hai\n/exit\n")
        self.refused(second, holder["pid"], self.work)
        self.assertIsNone(first.proc.poll(), first.output())             # refused while the first still waits
        self.finish_busy(first)
        self.assertEqual([(i.id, i.status, i.requests) for i in self.sessions()], [(info.id, "closed", 1)])
        self.assertNotIn("câu hỏi hai", (info.dir / "transcript.md").read_text(encoding="utf-8"))

    def test_A19_three_instances_at_once_only_one_runs(self):
        """Ba cửa sổ m365-cli khởi động cùng một lúc trong một thư mục, cùng Edge profile: đúng một cửa sổ chạy và trả
        lời (mã 0), hai cửa sổ kia bị từ chối (mã 2) trong lúc cửa sổ đó còn chạy; kho nhất quán: một phiên, MEMORY.md
        không đổi."""
        store = self.store()
        store.ensure()
        store.memory_file.write_bytes(MEMORY)
        go = self.tmp / "go"
        fake = H.fake_backend(self.tmp / "f.json", [{"wait_for": go, "text": "đã trả lời"}])
        cfg = self.tmp / "config.json"
        cfg.write_text(json.dumps(self.config()), encoding="utf-8")
        env = {"M365_CLI_FAKE_BACKEND": fake, "M365_CLI_UNATTENDED": "1"}
        barrier = self.barrier(3)
        kids = [self.python(CLI_AT_ONCE, barrier.folder, f"w{i}", "--config", cfg, "-p", "làm việc", cwd=self.work,
                            env=env) for i in range(3)]
        barrier.release(kids)
        H.wait_for(lambda: sum(k.proc.poll() is not None for k in kids) >= 2)
        done = [k for k in kids if k.proc.poll() is not None]
        self.assertEqual(len(done), 2, [k.output() for k in kids])
        for k in done:
            self.assertEqual(k.wait(), 2, k.output())
            self.assertIn("m365-cli đang chạy ở cửa sổ khác (pid ", k.output())
            self.assertNotIn("Traceback", k.output())
        (running,) = [k for k in kids if k not in done]
        go.touch()
        self.assertEqual(running.wait(), 0, running.output())
        self.assertIn("đã trả lời", running.output())
        self.assertEqual([(i.status, i.requests) for i in self.sessions()], [("closed", 1)])
        self.assertEqual(store.memory_file.read_bytes(), MEMORY)

    def test_A20_second_instance_other_folder_same_profile_refused(self):
        """Cửa sổ thứ hai chạy ở thư mục dự án khác nhưng cùng Edge profile: bị từ chối như A18 (mã 2, nêu pid và thư
        mục của cửa sổ đang chạy); kho của thư mục thứ hai không được tạo."""
        other = self.tmp / "other"
        other.mkdir()
        first = self.busy_window()
        holder = lock_info(self.profile())
        second = self.cli(fake=H.fake_backend(self.tmp / "f2.json", ["x"]), config=self.config(), cwd=other,
                          unattended=False, stdin="câu hỏi\n/exit\n")
        self.refused(second, holder["pid"], self.work)
        self.assertFalse(self.store_dir(other).exists())
        self.assertIsNone(first.proc.poll(), first.output())
        self.finish_busy(first)

    def test_A21_resume_of_live_session_with_other_profile(self):
        """Cửa sổ thứ hai dùng Edge profile khác (nên được chạy) nhưng --resume đúng phiên đang mở ở cửa sổ thứ nhất,
        chế độ tự động: báo phiên đang mở ở cửa sổ khác (kèm pid), thoát mã 1, không tạo phiên mới; phiên của cửa sổ
        thứ nhất giữ nguyên và vẫn chạy tiếp bình thường."""
        first = self.busy_window("p1")
        (info,) = self.sessions()
        second = self.cli("--resume", info.id, "-p", "câu hỏi hai", fake=H.fake_backend(self.tmp / "f2.json", ["x"]),
                          config=self.config("p2"))
        rc, out = second.wait(), second.output()
        self.assertEqual(rc, 1, out)
        self.assertIn(f"Phiên {info.id} đang mở ở cửa sổ khác (pid {info.pid})", out)
        self.assertNotIn("Traceback", out)
        now = self.store().load(info.id)
        self.assertEqual((now.status, now.pid, now.pid_start), ("active", info.pid, info.pid_start))
        self.assertEqual([i.id for i in self.sessions()], [info.id])                 # no new session
        self.assertIsNone(first.proc.poll(), first.output())
        self.finish_busy(first)
        self.assertNotIn("câu hỏi hai", (info.dir / "transcript.md").read_text(encoding="utf-8"))

    def test_login_refused_while_the_profile_is_in_use(self):
        """`m365-cli login` trên Edge profile mà một m365-cli khác đang dùng: bị từ chối như A18 (mã 2, nêu pid và thư
        mục của tiến trình đang giữ), không mở trình duyệt."""
        ready = self.tmp / "held"
        holder = self.python(HOLD_INSTANCE, self.profile(), ready, self.work)
        self.wait_ready(holder, ready)
        child = self.cli("login", fake=H.fake_backend(self.tmp / "f.json", ["x"]), config=self.config())
        self.refused(child, lock_info(self.profile())["pid"], self.work)


# ---------------------------------------------------------------------------------------------- A22-A24
class KilledAndCancelledTest(InstanceCase):
    def test_A22_kill_mid_request_then_resume(self):
        """Cửa sổ bị tắt ngang (kill) khi Copilot đang trả lời yêu cầu thứ hai: lần chạy sau (chế độ tự động) báo phiên
        trước chưa kết thúc bình thường và mở phiên mới; --resume <id> tiếp tục đúng phiên đó: transcript giữ trao đổi
        trước, MEMORY.md không đổi."""
        store = self.store()
        store.ensure()
        store.memory_file.write_bytes(MEMORY)
        trace = self.tmp / "trace"
        fake = H.fake_backend(self.tmp / "f.json", ["trả lời một", {"wait_for": self.tmp / "never", "text": "không tới"}],
                              trace_dir=trace)
        first = self.cli(fake=fake, config=self.config(), stdin="câu một\ncâu hai\n/exit\n")
        self.wait_file(trace / "send-2", first)
        first.kill()
        (old,) = self.sessions()
        self.assertEqual((old.status, old.requests, old.title), ("active", 1, "câu một"))
        self.wait_profile_free()
        fast = H.fake_backend(self.tmp / "fast.json", ["trả lời ba"])
        second = self.cli(fake=fast, config=self.config(), stdin="/exit\n")
        self.assertEqual(second.wait(), 0, second.output())
        self.assertIn('Phiên trước "câu một" chưa kết thúc bình thường; mở phiên mới (dùng --resume để tiếp tục '
                      'phiên đó).', second.output())
        self.assertEqual(self.store().load(old.id).status, "crashed")
        third = self.cli("--resume", old.id, "-p", "câu ba", fake=fast, config=self.config())
        self.assertEqual(third.wait(), 0, third.output())
        self.assertIn("trả lời ba", third.output())
        got = self.store().load(old.id)
        self.assertEqual((got.status, got.requests), ("closed", 2))
        transcript = (old.dir / "transcript.md").read_text(encoding="utf-8")
        for text in ("câu một", "trả lời một", "câu ba", "trả lời ba"):
            self.assertIn(text, transcript)
        self.assertEqual(store.memory_file.read_bytes(), MEMORY)

    def test_A23_empty_crashed_session_not_offered(self):
        """Cửa sổ bị tắt ngay sau khi khởi động, chưa có yêu cầu nào: lần chạy sau không hỏi 'Tiếp tục phiên đó?' (yêu
        cầu đầu tiên được trả lời ngay); phiên rỗng đó được đóng lặng lẽ (status closed, closed_reason empty)."""
        fake = H.fake_backend(self.tmp / "f.json", ["đây là trả lời"])
        first = self.cli(fake=fake, config=self.config(), unattended=False, stdin=H.PIPE)
        empty = self.wait_session(first)
        first.kill()
        self.wait_profile_free()
        second = self.cli(fake=fake, config=self.config(), unattended=False, stdin="câu hỏi\n/exit\n")
        self.assertEqual(second.wait(), 0, second.output())
        out = second.output()
        self.assertNotIn("Tiếp tục phiên đó?", out)
        self.assertNotIn("chưa kết thúc bình thường", out)
        self.assertIn("đây là trả lời", out)
        data = json.loads((empty.dir / "session.json").read_text(encoding="utf-8"))
        self.assertEqual((data["status"], data["closed_reason"], data["pid"]), ("closed", "empty", 0))
        self.assertEqual([(i.status, i.requests) for i in self.sessions() if i.id != empty.id], [("closed", 1)])

    def test_A24_ctrl_c_during_startup(self):
        """Ctrl+C trong lúc trình duyệt đang mở (backend đang khởi động): thoát gọn với mã 130, một dòng 'Đã hủy khi
        đang khởi động.', không traceback, không phiên nào còn 'đang mở'; Edge profile được nhả: lần chạy sau dùng được
        ngay. (Windows: CTRL_BREAK_EVENT tới nhóm tiến trình riêng của nó, vì không gửi Ctrl+C riêng cho một tiến trình
        được.)"""
        trace = self.tmp / "trace"
        fake = H.fake_backend(self.tmp / "slow.json", ["trả lời"], start_sleep=120, trace_dir=trace)
        child = self.cli(fake=fake, config=self.config(), unattended=False, new_group=True)
        self.wait_file(trace / "start", child)
        try:
            child.interrupt()
        except OSError as ex:      # Windows: this process shares no console with the child
            self.skipTest(f"không gửi được CTRL_BREAK_EVENT tới tiến trình con (không chung console): {ex}")
        rc, out = child.wait(), child.output()
        self.assertEqual(rc, 130, out)
        self.assertEqual(out.count("Đã hủy khi đang khởi động."), 1, out)
        self.assertNotIn("Traceback", out)
        self.assertNotIn("KeyboardInterrupt", out)
        self.assertFalse([i for i in self.sessions() if i.status == "active"])
        self.wait_profile_free()
        again = self.cli("-p", "câu", fake=H.fake_backend(self.tmp / "fast.json", ["xong"]), config=self.config())
        self.assertEqual(again.wait(), 0, again.output())


class InterruptedOpen(FakeBackend):
    """Ctrl+C while the browser reopens the chat of the session being resumed (the session is already claimed)."""

    def open_chat(self, url):
        self.opened.append(url)
        raise KeyboardInterrupt


class StartupCancelTest(ReplBase):
    def run_start(self, inputs, be, argv=()):
        try:
            return self.run_cli(inputs, be, argv)
        except KeyboardInterrupt:
            self.fail("Ctrl+C lọt ra khỏi chương trình (người dùng thấy traceback)")

    def profile_free(self) -> bool:
        lock = paths.InstanceLock(self.root / "user" / "edge-profile")
        got = lock.acquire(wait=0)
        lock.release()
        return got is None

    def test_A24b_ctrl_c_while_reopening_the_resumed_chat(self):
        """Ctrl+C khi đang mở lại cuộc chat của phiên --resume (phiên đã được nhận ở cửa sổ này): mã 130, một dòng 'Đã
        hủy khi đang khởi động.', phiên đó không còn 'đang mở' (trở lại 'crashed' như trước khi lần chạy này nhận nó, vẫn tiếp tục được sau), không tạo phiên mới;
        trình duyệt được đóng, Edge profile được nhả."""
        store = self.store()
        old = store.new_session("phiên cũ")
        old.status, old.chat_url, old.requests = "crashed", URL, 1
        store.save(old)
        be = InterruptedOpen(["ok"], open_ok=True)
        rc, _ = self.run_start(["câu hỏi"], be, ["--resume", old.id])
        self.assertEqual(rc, 130, self.out)
        self.assertEqual(self.out.count("Đã hủy khi đang khởi động."), 1, self.out)
        self.assertEqual((be.opened, be.sent), ([URL], []))
        got = self.store().load(old.id)
        self.assertEqual((got.status, got.pid), ("crashed", old.pid))
        self.assertEqual([i.id for i in self.sessions()], [old.id])
        self.assertTrue(be.closed)
        self.assertTrue(self.profile_free())

    def test_A24c_ctrl_c_right_after_the_new_session_was_opened(self):
        """Ctrl+C ngay sau khi phiên mới được tạo, trước dấu nhắc đầu tiên: mã 130, phiên đó không còn 'đang mở'."""
        be = FakeBackend(["ok"])
        with mock.patch.object(cli_main.SessionRepl, "banner", side_effect=KeyboardInterrupt):
            rc, _ = self.run_start(["câu hỏi"], be)
        self.assertEqual(rc, 130, self.out)
        self.assertIn("Đã hủy khi đang khởi động.", self.out)
        (info,) = self.sessions()
        self.assertEqual((info.status, info.pid), ("closed", 0))
        self.assertEqual(be.sent, [])
        self.assertTrue(self.profile_free())

    def test_A24d_ctrl_c_at_the_crashed_session_question(self):
        """Ctrl+C ở câu hỏi 'Tiếp tục phiên đó?' lúc khởi động: mã 130, không phiên mới, phiên bị ngắt vẫn được đề nghị
        lần sau."""
        store = self.store()
        old = store.new_session("phiên bị ngắt")
        old.pid, old.pid_start, old.chat_url, old.requests = H.dead_pid(), 1, URL, 1
        store.save(old)
        be = FakeBackend(["ok"])
        rc, _ = self.run_start([KeyboardInterrupt()], be)
        self.assertEqual(rc, 130, self.out)
        self.assertIn("Tiếp tục phiên đó?", self.prompts[0])
        self.assertIn("Đã hủy khi đang khởi động.", self.out)
        self.assertEqual([i.id for i in self.sessions()], [old.id])
        self.assertEqual(self.store().load(old.id).status, "crashed")
        self.assertTrue(self.profile_free())


# ---------------------------------------------------------------------------------------------- A25-A29
class OddStartsTest(InstanceCase):
    def test_A25_running_inside_user_dir_refused(self):
        """Chạy m365-cli ngay trong thư mục người dùng (M365_HOME), trong kho của một dự án (M365_HOME/projects/<khóa>)
        hoặc với -C trỏ vào đó: bị từ chối với mã 2, thông báo nêu thư mục người dùng; không tạo kho hay phiên nào."""
        fake = H.fake_backend(self.tmp / "f.json", ["xong"])
        first = self.cli("-p", "câu", fake=fake, config=self.config())
        self.assertEqual(first.wait(), 0, first.output())

        def snapshot():
            return sorted(str(p.relative_to(self.home)) for p in self.home.rglob("*")     # the diagnostic log of
                          if p.relative_to(self.home).parts[0] != "logs")                  # each refusal aside
        before = snapshot()
        for args, cwd, unatt in (((), self.home, True), ((), self.store_dir(), True),
                                 (("-C", self.home), self.work, False),
                                 (("-C", self.store_dir() / "sessions"), self.work, False)):
            child = self.cli(*args, "-p", "câu", fake=fake, config=self.config(), cwd=cwd, unattended=unatt)
            rc, out = child.wait(), child.output()
            self.assertEqual(rc, 2, out)
            self.assertIn(f"Không làm việc trong thư mục người dùng của m365-cli ({self.home})", out)
            self.assertNotIn("Traceback", out)
        self.assertEqual(snapshot(), before)

    def test_A26_cd_into_user_dir_or_file_refused(self):
        """/cd vào thư mục người dùng (M365_HOME) hay vào một file: báo rõ, vẫn ở thư mục cũ (/project cho thấy), phiên
        vẫn trả lời yêu cầu sau đó; không có kho nào cho thư mục người dùng."""
        afile = self.work / "ghi-chu.txt"
        afile.write_text("không phải thư mục\n", encoding="utf-8")
        fake = H.fake_backend(self.tmp / "f.json", ["đây là trả lời"])
        child = self.cli(fake=fake, config=self.config(), unattended=False,
                         stdin=f"/cd {self.home}\n/project\n/cd {afile}\n/project\ncâu hỏi\n/exit\n")
        rc, out = child.wait(), child.output()
        self.assertEqual(rc, 0, out)
        self.assertIn(f"Không làm việc trong thư mục người dùng của m365-cli ({self.home})", out)
        self.assertIn(f"Vẫn ở {self.work}.", out)
        self.assertIn(f"'{afile}' là một file, không phải thư mục; vẫn ở {self.work}.", out)
        self.assertEqual(out.count(f"Dự án: {self.work}\n"), 2, out)
        self.assertNotIn(f"Dự án: {self.home}", out)
        self.assertIn("đây là trả lời", out)
        self.assertFalse(paths.project_store(self.home, home=self.home).exists())
        self.assertEqual([(i.status, i.requests) for i in self.sessions()], [("closed", 1)])

    def test_dash_c_to_a_file_says_so(self):
        """-C trỏ vào một file: báo rõ đó là file chứ không phải thư mục (mã 2, EXIT_REFUSED), không tạo gì."""
        afile = self.work / "ghi-chu.txt"
        afile.write_text("không phải thư mục\n", encoding="utf-8")
        child = self.cli("-C", afile, "-p", "câu", fake=H.fake_backend(self.tmp / "f.json", ["x"]),
                         config=self.config(), unattended=False)
        rc, out = child.wait(), child.output()
        self.assertEqual(rc, 2, out)
        self.assertIn(f"Không có thư mục dự án '{afile}': đó là một file, không phải thư mục.", out)
        self.assertFalse((self.home / "projects").exists())

    def test_A27_m365_home_is_a_file(self):
        """M365_HOME trỏ tới một file (hoặc vào bên trong một file): báo rõ bằng tiếng Việt, mã 2, không traceback, file
        đó không bị đổi; cả với lệnh projects."""
        afile = self.tmp / "m365-home.txt"
        afile.write_text("không phải thư mục\n", encoding="utf-8")
        fake = H.fake_backend(self.tmp / "f.json", ["xong"])
        for args, cfg in ((("-p", "câu"), self.config()), (("-p", "câu"), None), (("projects",), None)):
            child = self.cli(*args, fake=fake, config=cfg, home=afile)
            rc, out = child.wait(), child.output()
            self.assertEqual(rc, 2, out)
            self.assertIn(f"M365_HOME trỏ tới một file, không phải thư mục: {afile}", out)
            self.assertNotIn("Traceback", out)
        inner = afile / "m365"
        child = self.cli("-p", "câu", fake=fake, config=self.config(), home=inner)
        rc, out = child.wait(), child.output()
        self.assertEqual(rc, 2, out)
        self.assertIn(f"Không tạo được thư mục người dùng của m365-cli ({inner})", out)
        self.assertNotIn("Traceback", out)
        self.assertEqual(afile.read_text(encoding="utf-8"), "không phải thư mục\n")

    def test_A28_resume_odd_inputs(self):
        """/resume với id không có, /resume khi chưa có phiên nào khác, /resume đúng phiên đang mở (theo id và theo số):
        mỗi lần một thông báo rõ, không hỏi chọn phiên, phiên vẫn chạy và trả lời yêu cầu tiếp theo trong chính phiên
        đó."""
        child = self.cli(fake=H.fake_backend(self.tmp / "f.json", ["đây là trả lời"]), config=self.config(),
                         unattended=False, stdin=H.PIPE)
        info = self.wait_session(child)
        child.send(f"/resume khongcophiennay\n/resume\n/resume {info.id}\n/resume 1\ncâu hỏi\n/exit\n")
        rc, out = child.wait(), child.output()
        self.assertEqual(rc, 0, out)
        self.assertIn("Không tìm thấy phiên 'khongcophiennay'. Gõ /sessions để xem danh sách.", out)
        self.assertIn(f"Chưa có phiên nào khác để tiếp tục (đang ở phiên {info.id}).", out)
        self.assertEqual(out.count("Đang ở đúng phiên này rồi."), 2, out)
        self.assertNotIn("Chọn số hoặc id", out)
        self.assertIn("đây là trả lời", out)
        self.assertNotIn("Traceback", out)
        self.assertEqual([(i.id, i.status, i.requests) for i in self.sessions()], [(info.id, "closed", 1)])

    def test_A29_same_folder_different_spellings_one_store(self):
        """Một thư mục gọi theo nhiều cách (dấu phân cách ở cuối, đường dẫn tương đối kiểu -C ..\\work, symlink trên
        POSIX, khác hoa thường trên Windows) vẫn là một dự án: một khóa, một kho, các phiên nối tiếp nhau."""
        sibling = self.tmp / "other"
        sibling.mkdir()
        spellings = [(self.work, ()), (self.tmp, ("-C", str(self.work) + os.sep)),
                     (sibling, ("-C", os.path.join("..", "work")))]
        if os.name == "nt":
            spellings.append((self.tmp, ("-C", str(self.work).swapcase())))
        else:
            link = self.tmp / "link"
            link.symlink_to(self.work, target_is_directory=True)
            spellings.append((self.tmp, ("-C", str(link))))
        fake = H.fake_backend(self.tmp / "f.json", ["xong"])
        for n, (cwd, args) in enumerate(spellings, 1):
            child = self.cli(*args, "-p", f"câu {n}", fake=fake, config=self.config(), cwd=cwd, unattended=False)
            self.assertEqual(child.wait(), 0, child.output())
        key = paths.project_key(self.work)
        self.assertEqual([p.name for p in (self.home / "projects").iterdir()], [key])
        self.assertEqual(sorted(i.title for i in self.sessions()), [f"câu {n}" for n in range(1, len(spellings) + 1)])
        for cwd, args in spellings:
            if args:
                self.assertEqual(paths.project_key(cwd / args[1]), key, args[1])


# ---------------------------------------------------------------------------------------------- parked items
class ParkedStoreTest(InstanceCase):
    def test_crash_marking_skips_a_busy_session_quickly(self):
        """Lúc khởi động, một phiên bị ngắt đang bị cửa sổ khác giữ khóa: việc đánh dấu phiên bị ngắt bỏ qua phiên đó
        sau khoảng 1 giây (không chờ 10 giây cho mỗi phiên); phiên đó để nguyên, phiên khác vẫn được đánh dấu."""
        store = self.store()
        busy = store.new_session("đang bị giữ khóa")
        other = store.new_session("bị ngắt")
        for info in (busy, other):
            info.pid, info.pid_start, info.requests = H.dead_pid(), 1, 1
            store.save(info)
        ready = self.tmp / "locked"
        holder = self.python(HOLD_LOCK, busy.dir / "session.json", ready)
        self.wait_ready(holder, ready)
        t = time.monotonic()
        crashed = store.mark_crashed_sessions()
        self.assertLess(time.monotonic() - t, 5.0)
        self.assertEqual(crashed, [other.id])
        self.assertEqual(store.load(busy.id).status, "active")
        self.assertEqual(store.load(other.id).status, "crashed")

    def test_claim_on_a_read_only_store_never_displaces_a_live_window(self):
        """Kho chỉ đọc (không tạo được file khóa): nhận một phiên mà cửa sổ khác còn sống đang mở vẫn báo SessionBusy như
        khi có khóa, không nhận phiên trong bộ nhớ; chỉ khi người dùng đã đồng ý chiếm đúng cửa sổ đó mới được."""
        store = self.store()
        info = store.new_session("phiên của cửa sổ khác")
        info.pid, info.pid_start, info.requests = OTHER, 111, 1
        store.save(info)
        before = (info.dir / "session.json").read_bytes()
        mine = store.load(info.id)
        mine.pid = mine.pid_start = 0                                   # this window has not seen that owner
        with mock.patch.object(procinfo, "_probe", probe_with(111)), \
                mock.patch.object(session, "file_lock", side_effect=PermissionError(13, "Permission denied")):
            with self.assertRaises(session.SessionBusy) as cm:
                store.claim(mine)
            self.assertEqual(str(cm.exception), f"Phiên {info.id} đang mở ở cửa sổ khác (pid {OTHER}).")
            self.assertNotEqual(mine.pid, os.getpid())
            seen = store.load(info.id)                                  # the user agreed to take this window's over
            store.claim(seen, take_over=True)
            self.assertEqual((seen.status, seen.pid), ("active", os.getpid()))
        self.assertEqual((info.dir / "session.json").read_bytes(), before)          # nothing could be written

    def test_broken_project_json_set_aside_once_while_rewrite_fails(self):
        """project.json hỏng mà không ghi lại được (bị khóa, chỉ đọc): ensure() chạy nhiều lần (phiên mới, ghi nhớ, kho
        được tạo lại…) chỉ giữ một bản .bak trong mỗi tiến trình, không sinh project.json.bak2, .bak3…"""
        store = self.store()
        store.ensure()
        pj = store.memory_dir / "project.json"
        pj.write_bytes(b"{hong")
        real = session.write_text_lf

        def failing(path, text):
            if Path(path).name == "project.json":
                raise PermissionError(13, "Permission denied")
            return real(path, text)
        with mock.patch.object(session, "write_text_lf", failing):
            for s in (store, store, SessionStore(store.memory_dir, self.work)):
                s.ensure()
        self.assertEqual(sorted(p.name for p in store.memory_dir.glob("project.json.bak*")), ["project.json.bak"])
        self.assertEqual((store.memory_dir / "project.json.bak").read_bytes(), b"{hong")
        self.assertEqual(pj.read_bytes(), b"{hong")
        store.ensure()                                                  # writable again: repaired, no 2nd backup
        self.assertEqual(json.loads(pj.read_text(encoding="utf-8"))["path"], str(self.work))
        self.assertEqual(sorted(p.name for p in store.memory_dir.glob("project.json.bak*")), ["project.json.bak"])

    def test_broken_project_json_is_repaired_under_its_lock(self):
        """Cửa sổ khác đang giữ khóa project.json: ensure() không đụng vào file hỏng khi chưa có khóa (không .bak, không
        ghi đè, không treo lâu); khi khóa được nhả thì giữ một bản .bak và ghi lại."""
        store = self.store()
        store.ensure()
        pj = store.memory_dir / "project.json"
        pj.write_bytes(b"{hong")
        ready = self.tmp / "locked"
        holder = self.python(HOLD_LOCK, pj, ready)
        self.wait_ready(holder, ready)
        t = time.monotonic()
        store.ensure()
        self.assertLess(time.monotonic() - t, 8.0)
        self.assertEqual(list(store.memory_dir.glob("project.json.bak*")), [])
        self.assertEqual(pj.read_bytes(), b"{hong")
        holder.kill()
        self.assertTrue(H.wait_for(lambda: lock_free(pj), interval=0.05))
        store.ensure()
        self.assertEqual((store.memory_dir / "project.json.bak").read_bytes(), b"{hong")
        self.assertEqual(json.loads(pj.read_text(encoding="utf-8"))["path"], str(self.work))

    def test_three_windows_set_a_broken_project_json_aside_once(self):
        """Ba cửa sổ cùng lúc mở một dự án có project.json hỏng: chỉ một bản .bak, project.json được ghi lại đúng."""
        store = self.store()
        store.ensure()
        pj = store.memory_dir / "project.json"
        pj.write_bytes(b"{hong")
        barrier = self.barrier(3)
        kids = [self.python(ENSURE_AT_ONCE, store.memory_dir, self.work, barrier.folder, f"w{i}") for i in range(3)]
        barrier.release(kids)
        for k in kids:
            self.assertEqual(k.wait(), 0, k.output())
        self.assertEqual(sorted(p.name for p in store.memory_dir.glob("project.json.bak*")), ["project.json.bak"])
        self.assertEqual(json.loads(pj.read_text(encoding="utf-8"))["path"], str(self.work))


# ---------------------------------------------------------------------------------------------- daemon jobs
class RunnerLockTest(InstanceCase):
    """The daemon's job process holds the instance lock around an agent job only; a session job's program takes it
    itself."""

    def setUp(self):
        super().setUp()
        old_runs = runner.RUNS
        runner.RUNS = self.tmp / "runs"
        self.addCleanup(setattr, runner, "RUNS", old_runs)
        self.cfg_file = self.tmp / "daemon-config.json"
        self.cfg_file.write_text(json.dumps(self.config()), encoding="utf-8")
        patch = mock.patch.object(paths, "config_path", lambda: self.cfg_file)
        patch.start()
        self.addCleanup(patch.stop)
        self.src = self.tmp / "src"
        self.src.mkdir()

    def job(self, **fields) -> str:
        job = {"id": "j1", "workspace": str(self.src)}
        job.update(fields)
        jf = self.tmp / f"{job['id']}.json"
        jf.write_text(json.dumps(job), encoding="utf-8")
        return str(jf)

    def result(self, jid: str = "j1") -> dict:
        return json.loads((runner.RUNS / jid / "result.json").read_text(encoding="utf-8"))

    def test_agent_job_refused_while_the_profile_is_in_use(self):
        """Job agent của daemon khi Edge profile đang được một m365-cli khác dùng: không mở trình duyệt, kết quả nêu
        tiến trình đang giữ (pid, thư mục), mã 2."""
        ready = self.tmp / "held"
        holder = self.python(HOLD_INSTANCE, self.profile(), ready, self.work)
        self.wait_ready(holder, ready)
        pid = lock_info(self.profile())["pid"]
        made = []
        with mock.patch.object(cli_main, "make_backend", lambda cfg, args: made.append(cfg) or FakeBackend(["x"])):
            rc = runner.run_job(self.job(requests=["x"]))
        self.assertEqual(rc, 2)
        self.assertEqual(made, [])
        err = self.result()["error"]
        self.assertTrue(err.startswith(f"m365-cli đang chạy ở cửa sổ khác (pid {pid}, thư mục {self.work}, từ "), err)
        self.assertTrue(err.endswith(BUSY_TAIL), err)

    def test_agent_job_holds_the_profile_only_while_it_runs(self):
        """Job agent giữ khóa Edge profile trong lúc chạy (một m365-cli mở lúc đó sẽ bị từ chối) và nhả khi xong."""
        seen = []
        profile = self.profile()

        class Probe(FakeBackend):
            def start(self):
                lock = paths.InstanceLock(profile)
                seen.append(lock.acquire(wait=0))
                lock.release()
        with mock.patch.object(cli_main, "make_backend", lambda cfg, args: Probe(["Xong."])):
            rc = runner.run_job(self.job(requests=["x"]))
        self.assertEqual(rc, 0, self.result())
        self.assertEqual(seen[0]["pid"], os.getpid())                  # held by the job (this process) meanwhile
        lock = paths.InstanceLock(profile)
        self.assertIsNone(lock.acquire(wait=0))                         # free again afterwards
        lock.release()

    def test_session_job_child_takes_the_profile_itself(self):
        """Job session: daemon không giữ khóa trong lúc chương trình con chạy; chương trình con tự giữ khóa của profile
        và chạy bình thường."""
        fake = H.fake_backend(self.tmp / "f.json", ["Trả lời."])
        with mock.patch.dict(os.environ, {"M365_CLI_FAKE_BACKEND": str(fake)}):
            rc = runner.run_job(self.job(kind="session", inputs=["xin chào"]))
        res = self.result()
        self.assertEqual(rc, 0, res)
        self.assertIn("Trả lời.", res["stdout_tail"])


if __name__ == "__main__":
    unittest.main()
