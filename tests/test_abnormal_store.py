"""Abnormal cases A01-A09 (store write safety): a process killed in the middle of a write and several m365-cli
processes working on one project at once never leave a truncated file, never lose an update and never let two
windows own one session. Atomic writes (paths.write_text_atomic), OS locks (paths.file_lock) and the checked claim
(SessionStore.claim) carry it; the REPL turns a lost claim race or a busy store into a message, never a traceback."""
try:  # M365_HOME -> temp dir, before any m365_cli import (dotted and discover runs)
    from tests import _isolate  # noqa: F401
except ImportError:
    import _isolate  # noqa: F401
import errno
import itertools
import json
import os
import random
import re
import shutil
import sys
import tempfile
import time
import types
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from m365_cli import main as cli_main
from m365_cli import paths, procinfo, session
from m365_cli import tasks as tasks_mod
from m365_cli.agent import Agent
from m365_cli.session import SessionStore
from m365_cli.tasks import TaskList
from m365_cli.tools import Workspace
from tests import abnormal_helpers as H
from tests.test_session_liveness import OTHER, captured_unattended_ui, inside, probe_with
from tests.test_session_repl import URL, FakeBackend, ReplBase
from tests.test_session_store import Scripted
from tests.test_skills import tool
from tests.test_tasks import RecUI

OTHER2 = 4343                      # a third window
GONE_START = 1                     # a start time no running process has: its pid, even reused, is not the owner

WRITER = """
    import sys
    from pathlib import Path
    from m365_cli.paths import write_text_atomic
    from tests.abnormal_helpers import big_text, signal_ready
    target, ready = Path(sys.argv[1]), Path(sys.argv[2])
    i = 1
    while True:
        write_text_atomic(target, big_text(i % 4))
        if i == 1:
            signal_ready(ready)
        i += 1
"""

FORGETTER = """
    import sys
    from pathlib import Path
    from m365_cli.session import SessionStore
    store, ready = SessionStore(Path(sys.argv[1])), Path(sys.argv[2])
    from tests.abnormal_helpers import signal_ready
    signal_ready(ready)
    for k in range(int(sys.argv[3])):
        store.forget(f"<t{k:02d}>")
"""

SAVER = """
    import sys
    from pathlib import Path
    from m365_cli.session import SessionStore
    from tests.abnormal_helpers import big_text, signal_ready
    store, ready = SessionStore(Path(sys.argv[1])), Path(sys.argv[3])
    info = store.load(sys.argv[2])
    i = 1
    while True:
        info.title, info.requests = big_text(i % 4, 30000), i
        store.save(info)
        if i == 1:
            signal_ready(ready)
        i += 1
"""

REMEMBER = """
    import sys
    from pathlib import Path
    from m365_cli.session import SessionStore
    from tests.abnormal_helpers import barrier_wait
    store, name = SessionStore(Path(sys.argv[1])), sys.argv[3]
    barrier_wait(sys.argv[2], name)
    for i in range(int(sys.argv[4])):
        store.remember(f"{name}-{i}")
    if len(sys.argv) > 5:
        Path(sys.argv[5]).touch()
"""

FORGET_LOOP = """
    import sys, time
    from pathlib import Path
    from m365_cli.session import SessionStore
    from tests.abnormal_helpers import barrier_wait, report
    store, stop = SessionStore(Path(sys.argv[1])), Path(sys.argv[3])
    barrier_wait(sys.argv[2], "forget")
    rounds = 0
    while not stop.exists():
        store.remember(f"rác {rounds}")
        store.forget("rác")
        rounds += 1
        time.sleep(0.005)
    report(sys.argv[4], {"rounds": rounds})
"""

TODO_ADD = """
    import sys
    from pathlib import Path
    from m365_cli.tasks import TaskList
    from tests.abnormal_helpers import barrier_wait
    tasks, name = TaskList(Path(sys.argv[1])), sys.argv[3]
    barrier_wait(sys.argv[2], name)
    for i in range(int(sys.argv[4])):
        tasks.add(f"{name}-{i}")
"""

CLAIM = """
    import sys
    from pathlib import Path
    from m365_cli.session import SessionStore
    from tests.abnormal_helpers import barrier_wait, report, wait_for
    store = SessionStore(Path(sys.argv[1]))
    info = store.load(sys.argv[2])
    barrier_wait(sys.argv[3], sys.argv[4])
    try:
        store.claim(info)
        result = {"ok": True}
    except Exception as ex:
        result = {"ok": False, "type": type(ex).__name__, "error": str(ex)}
    report(sys.argv[5], result)
    wait_for(Path(sys.argv[6]).exists, 60)     # stay alive: the other window must see the winner running
"""

HOLD_LOCK = """
    import sys, time
    from pathlib import Path
    from m365_cli.paths import file_lock
    from tests.abnormal_helpers import signal_ready
    with file_lock(Path(sys.argv[1])):
        signal_ready(sys.argv[2])
        time.sleep(120)
"""

NEW_SESSIONS = """
    import sys
    from pathlib import Path
    from m365_cli.session import SessionStore
    from tests.abnormal_helpers import barrier_wait, report
    store, name = SessionStore(Path(sys.argv[1]), Path(sys.argv[2])), sys.argv[4]
    barrier_wait(sys.argv[3], name)
    report(sys.argv[5], [store.new_session(f"{name}-{i}").id for i in range(10)])
"""

CLI_AT_ONCE = """
    import sys
    from m365_cli.main import main
    from tests.abnormal_helpers import barrier_wait
    barrier_wait(sys.argv[1], sys.argv[2])
    sys.exit(main(sys.argv[3:]))
"""


def paths_clock(sleep=lambda secs: None, monotonic=time.monotonic):
    """paths' own view of time (sleep, monotonic), so that nothing else in the test run is affected."""
    return mock.patch.object(paths, "time", types.SimpleNamespace(sleep=sleep, monotonic=monotonic))


def memory_lines(n: int = 5000, tags: int = 50) -> list:
    return [f"- [2026-12-08] dòng {i:04d} <t{i % tags:02d}> ghi nhớ về dự án đồng hồ điện" for i in range(n)]


def as_file(lines) -> bytes:
    return "".join(l + "\n" for l in lines).encode("utf-8")


class KillCase(H.AbnormalCase):
    def setUp(self):
        super().setUp()
        self.seed = random.SystemRandom().randrange(10 ** 9)
        self.rng = random.Random(self.seed)

    def wait_ready(self, child, ready):
        H.wait_for(lambda: ready.exists() or child.proc.poll() is not None)
        self.assertTrue(ready.exists(), f"tiến trình con không chạy được:\n{child.output()}")
        return int(ready.read_text(encoding="ascii"))        # the interpreter's own pid (see H.signal_ready)

    def assert_strays(self, folder, names, killed):
        """Temp files left in folder belong to killed writers only (at most one each): a write that finished never
        leaves one behind, and no file but the expected ones (and their locks) is there."""
        pids = []
        for p in Path(folder).iterdir():
            if p.name in names or p.name in [n + ".lock" for n in names] or p.is_dir():
                continue
            m = re.fullmatch(r"\.(.+)\.(\d+)\.[0-9a-f]{6}\.tmp", p.name)
            self.assertTrue(m and m.group(1) in names, f"file lạ trong kho: {p.name} (seed {self.seed})")
            pids.append(int(m.group(2)))
        self.assertLessEqual(set(pids), set(killed), f"file tạm của tiến trình chưa bị giết (seed {self.seed})")
        self.assertEqual(len(pids), len(set(pids)), f"hai file tạm của cùng một tiến trình (seed {self.seed})")


class KillTest(KillCase):
    def test_A01_atomic_write_never_leaves_partial_file(self):
        """Đang ghi đè một file 200 KB thì tiến trình bị giết đột ngột (20 thời điểm ngẫu nhiên): file luôn là một
        bản đầy đủ, không bao giờ bị cắt cụt; file tạm sót lại chỉ là của tiến trình đã bị giết, không mang tên file."""
        folder = self.tmp / "store"
        folder.mkdir()
        target = folder / "big.txt"
        target.write_bytes(H.big_text(0).encode("utf-8"))
        versions = {H.big_text(k).encode("utf-8") for k in range(4)}
        killed = []
        for n in range(20):
            ready = self.tmp / f"ready{n}"
            child = self.python(WRITER, target, ready)
            own_pid = self.wait_ready(child, ready)
            time.sleep(self.rng.uniform(0, 0.03))
            child.kill()
            killed.append(own_pid)
            data = target.read_bytes()
            self.assertTrue(data in versions, f"lần {n + 1} (seed {self.seed}): {target.name} còn {len(data)} byte, "
                                              "không phải một bản đầy đủ")
            self.assert_strays(folder, ["big.txt"], killed)
        paths.write_text_atomic(target, H.big_text(2))          # the next successful write
        self.assertEqual(target.read_bytes(), H.big_text(2).encode("utf-8"))
        self.assert_strays(folder, ["big.txt"], killed)

    def test_A02_forget_killed_mid_rewrite_keeps_memory_whole(self):
        """/forget trên MEMORY.md 5 000 dòng bị giết giữa chừng khi đang viết lại: MEMORY.md là bản cũ hoặc bản mới
        (không bao giờ cụt); MEMORY.md.bak, nếu có, là một bản đầy đủ."""
        store = SessionStore(self.tmp / "store")
        store.ensure()
        lines, tags = memory_lines(), 50
        states = [as_file([l for i, l in enumerate(lines) if i % tags >= k]) for k in range(tags + 1)]
        bak = store.memory_dir / "MEMORY.md.bak"

        def run(n):
            store.memory_file.write_bytes(states[0])
            if bak.exists():
                bak.unlink()
            ready = self.tmp / f"ready{n}"
            child = self.python(FORGETTER, store.memory_dir, ready, tags)
            own_pid = self.wait_ready(child, ready)
            return child, time.monotonic(), own_pid

        child, t, _ = run("full")                       # how long a whole run takes here: kills land inside it
        self.assertEqual(child.wait(), 0, child.output())
        whole = time.monotonic() - t
        self.assertEqual(store.memory_file.read_bytes(), states[-1])
        killed = []
        for n in range(20):
            child, _, own_pid = run(n)
            time.sleep(self.rng.uniform(0, whole * 0.8))
            child.kill()
            killed.append(own_pid)
            data = store.memory_file.read_bytes()
            self.assertTrue(data in states, f"lần {n + 1} (seed {self.seed}): MEMORY.md còn {len(data)} byte, "
                                            "không phải bản cũ hay bản mới")
            if bak.exists():
                self.assertTrue(bak.read_bytes() in states[:-1], f"lần {n + 1} (seed {self.seed}): MEMORY.md.bak "
                                                                  "không đầy đủ")
            self.assert_strays(store.memory_dir, ["MEMORY.md", "MEMORY.md.bak"], killed)

    def test_A03_session_json_survives_kill_during_save(self):
        """Tiến trình bị giết đúng lúc đang lưu session.json (20 thời điểm ngẫu nhiên): session.json luôn đọc được
        và là một trong các bản đã lưu."""
        store = SessionStore(self.tmp / "store")
        info = store.new_session("phiên A03")
        titles = {H.big_text(k, 30000) for k in range(4)} | {"phiên A03"}
        killed = []
        for n in range(20):
            ready = self.tmp / f"ready{n}"
            child = self.python(SAVER, store.memory_dir, info.id, ready)
            own_pid = self.wait_ready(child, ready)
            time.sleep(self.rng.uniform(0, 0.03))
            child.kill()
            killed.append(own_pid)
            try:
                got = store.load(info.id)
            except ValueError as ex:
                self.fail(f"lần {n + 1} (seed {self.seed}): session.json hỏng sau khi bị giết: {ex}")
            self.assertTrue(got.title in titles, f"lần {n + 1} (seed {self.seed}): tiêu đề lạ")
            self.assert_strays(info.dir, ["session.json"], killed)


class ConcurrentTest(KillCase):
    def finish(self, children):
        for child in children:
            self.assertEqual(child.wait(), 0, child.output())

    def test_A04_three_processes_remember_concurrently(self):
        """Ba cửa sổ cùng lúc /remember, mỗi cửa sổ 100 lần: MEMORY.md có đủ 300 dòng, mỗi dòng nguyên vẹn, không
        dòng nào bị trùng, mất hay dính vào dòng khác."""
        store_dir = self.tmp / "store"
        barrier = self.barrier(3)
        kids = [self.python(REMEMBER, store_dir, barrier.folder, f"p{n}", 100) for n in range(3)]
        barrier.release(kids)
        self.finish(kids)
        lines = (store_dir / "MEMORY.md").read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(lines), 300)
        bad = [l for l in lines if not re.fullmatch(r"- \[\d{4}-\d{2}-\d{2}\] p[0-2]-\d+", l)]
        self.assertEqual(bad, [])
        self.assertEqual(sorted(l.split("] ", 1)[1] for l in lines),
                         sorted(f"p{n}-{i}" for n in range(3) for i in range(100)))

    def test_A05_three_processes_todo_add_concurrently(self):
        """Ba phiên của cùng dự án cùng thêm việc (3 × 30 lần todo add) vào một tasks.json: đủ 90 việc, số thứ tự
        không trùng, file luôn là JSON hợp lệ."""
        path = self.tmp / "store" / "tasks.json"
        barrier = self.barrier(3)
        kids = [self.python(TODO_ADD, path, barrier.folder, f"p{n}", 30) for n in range(3)]
        barrier.release(kids)
        self.finish(kids)
        data = json.loads(path.read_text(encoding="utf-8"))
        ids = [t["id"] for t in data["tasks"]]
        self.assertEqual(sorted(ids, key=int), [str(i) for i in range(1, 91)])
        self.assertEqual(sorted(t["title"] for t in data["tasks"]),
                         sorted(f"p{n}-{i}" for n in range(3) for i in range(30)))
        self.assertEqual(TaskList(path).render().splitlines()[-1], "0/90 xong")

    def test_A06_forget_while_another_process_remembers(self):
        """Một cửa sổ liên tục /forget trong khi cửa sổ khác /remember 100 dòng mới: cuối cùng đủ cả 100 dòng mới,
        các dòng cũ còn nguyên, chỉ các dòng cần xóa là mất."""
        store = SessionStore(self.tmp / "store")
        store.ensure()
        keep = [f"- [2026-12-01] giữ {i:04d} ghi chú cũ của dự án" for i in range(3000)]
        store.memory_file.write_bytes(as_file(keep))
        barrier, stop, out = self.barrier(2), self.tmp / "stop", self.tmp / "forget.json"
        forgetter = self.python(FORGET_LOOP, store.memory_dir, barrier.folder, stop, out)
        writer = self.python(REMEMBER, store.memory_dir, barrier.folder, "mới", 100, stop)
        barrier.release([forgetter, writer])
        self.finish([writer, forgetter])
        self.assertGreater(H.read_report(out)["rounds"], 0)
        lines = store.memory_file.read_text(encoding="utf-8").splitlines()
        self.assertEqual(sorted(l.split("] ", 1)[1] for l in lines if "] mới-" in l),
                         sorted(f"mới-{i}" for i in range(100)))
        self.assertEqual([l for l in lines if "giữ" in l], keep)
        self.assertEqual([l for l in lines if "rác" in l], [])
        self.assertEqual(len(lines), 3100)

    def test_A07_two_processes_claim_same_session(self):
        """Hai cửa sổ cùng lúc tiếp tục một phiên bị ngắt: đúng một cửa sổ nhận được phiên, cửa sổ kia bị từ chối
        (SessionBusy) và được biết pid của cửa sổ đã nhận (5 vòng)."""
        store = SessionStore(self.tmp / "store")
        dead = H.dead_pid()
        for r in range(5):
            info = store.new_session(f"vòng {r}")
            info.status, info.pid = session.CRASHED, dead
            store.save(info)
            barrier, leave = self.barrier(2), self.tmp / f"leave{r}"
            outs = [self.tmp / f"claim{r}-{i}.json" for i in range(2)]
            kids = [self.python(CLAIM, store.memory_dir, info.id, barrier.folder, f"p{i}", outs[i], leave)
                    for i in range(2)]
            barrier.release(kids)
            results = [H.read_report(o, k) for o, k in zip(outs, kids)]
            winners = [i for i, res in enumerate(results) if res["ok"]]
            self.assertEqual(len(winners), 1, results)
            winner_pid = barrier.pid_of(f"p{winners[0]}")        # the interpreter's own pid, not Popen's (a Windows launcher)
            loser = next(res for res in results if not res["ok"])
            self.assertEqual(loser["type"], "SessionBusy", loser)
            self.assertEqual(loser["error"], f"Phiên {info.id} đang mở ở cửa sổ khác (pid {winner_pid}).")
            got = store.load(info.id)
            self.assertEqual((got.status, got.pid), ("active", winner_pid))
            self.assertEqual(got.pid_start, session.process_start(winner_pid))
            leave.touch()
            self.finish(kids)

    def test_A07b_two_cli_windows_resume_the_same_crashed_session(self):
        """Hai cửa sổ m365-cli (mỗi cửa sổ một Edge profile) cùng lúc chạy --resume cho một phiên bị ngắt, chế độ tự
        động: chỉ một cửa sổ tiếp tục phiên đó, cửa sổ kia báo phiên đang mở ở cửa sổ khác (kèm pid), thoát mã 1, không
        ghi vào phiên và không tạo phiên mới; không có traceback; sau đó phiên vẫn tiếp tục được bình thường."""
        store = SessionStore(paths.project_store(self.work, home=self.home), self.work)
        old = store.new_session("phiên bị ngắt")
        old.status, old.pid = session.CRASHED, H.dead_pid()
        store.save(old)
        go_on = self.tmp / "go_on"      # the winner answers only once the loser has been refused: no fixed sleep to outrun
        fake = H.fake_backend(self.tmp / "fake.json", [{"wait_for": go_on, "text": "đã làm tiếp"}])
        cfgs = []
        for i in range(2):              # one Edge profile each: two windows on one profile are refused before this
            cfgs.append(self.tmp / f"config{i}.json")
            cfgs[-1].write_text(json.dumps({"profile_dir": str(self.tmp / f"profile{i}")}), encoding="utf-8")
        env = {"M365_CLI_FAKE_BACKEND": fake, "M365_CLI_UNATTENDED": "1"}
        barrier = self.barrier(2)
        kids = [self.python(CLI_AT_ONCE, barrier.folder, f"w{i}", "--config", cfgs[i], "--resume", old.id, "-p",
                            "làm tiếp phần còn lại", cwd=self.work, env=env) for i in range(2)]
        barrier.release(kids)
        self.assertTrue(H.wait_for(lambda: any(k.proc.poll() is not None for k in kids)), "no window was refused")
        go_on.touch()
        codes = [k.wait() for k in kids]
        outs = [k.output() for k in kids]
        for out in outs:
            self.assertNotIn("Traceback", out)
        losers = [i for i, out in enumerate(outs) if "(pid " in out]
        self.assertEqual(len(losers), 1, outs)
        loser = losers[0]
        winner_pid = barrier.pid_of(f"w{1 - loser}")             # the interpreter's own pid, not Popen's (a Windows launcher)
        self.assertEqual(codes[1 - loser], 0, outs[1 - loser])
        self.assertEqual(codes[loser], 1, outs[loser])
        self.assertIn(f"Phiên {old.id} đang mở ở cửa sổ khác", outs[loser])
        self.assertIn(f"(pid {winner_pid})", outs[loser])
        transcript = (old.dir / "transcript.md").read_text(encoding="utf-8")
        self.assertEqual(transcript.count("làm tiếp phần còn lại"), 1)
        self.assertEqual(store.load(old.id).status, "closed")
        self.assertEqual([i.id for i in store.list_sessions(10)], [old.id])              # the loser made none
        again = self.cli("--resume", old.id, "-p", "câu cuối", fake=H.fake_backend(self.tmp / "fast.json", ["xong"]),
                         config={})
        self.assertEqual(again.wait(), 0, again.output())
        self.assertEqual((old.dir / "transcript.md").read_text(encoding="utf-8").count("## Bạn ("), 2)

    def test_A08_lock_of_killed_holder_is_released(self):
        """Tiến trình đang giữ khóa kho thì bị giết: hệ điều hành nhả khóa, tiến trình sau lấy được trong vòng 2 giây
        (không có khóa mồ côi). Trong lúc khóa bị giữ, chờ quá hạn báo StoreBusy bằng tiếng Việt, nêu file khóa."""
        target = self.tmp / "store" / "MEMORY.md"
        ready = self.tmp / "locked"
        child = self.python(HOLD_LOCK, target, ready)
        self.wait_ready(child, ready)
        t = time.monotonic()
        with self.assertRaises(paths.StoreBusy) as cm:
            with paths.file_lock(target, timeout=0.3):
                pass
        self.assertGreaterEqual(time.monotonic() - t, 0.3)
        self.assertIsInstance(cm.exception, RuntimeError)
        msg = str(cm.exception)
        self.assertTrue(msg.startswith("Kho dự án đang bận ("), msg)
        self.assertIn(str(target) + ".lock", msg)
        self.assertTrue(msg.endswith("); thử lại sau."), msg)
        child.kill()
        t = time.monotonic()
        with paths.file_lock(target, timeout=2.0):
            took = time.monotonic() - t
        self.assertLess(took, 2.0)

    def test_A09_new_session_ids_unique_across_processes(self):
        """Bốn cửa sổ cùng mở 10 phiên mới trong cùng một giây: 40 id khác nhau, 40 thư mục, không phiên nào ghi đè
        phiên nào; project.json vẫn hợp lệ."""
        store_dir = self.tmp / "store"
        barrier = self.barrier(4)
        outs = [self.tmp / f"ids{n}.json" for n in range(4)]
        kids = [self.python(NEW_SESSIONS, store_dir, self.work, barrier.folder, f"p{n}", outs[n]) for n in range(4)]
        barrier.release(kids)
        ids = {f"p{n}": H.read_report(outs[n], kids[n]) for n in range(4)}
        self.finish(kids)
        every = [sid for sids in ids.values() for sid in sids]
        self.assertEqual(len(set(every)), 40)
        store = SessionStore(store_dir)
        self.assertEqual(sorted(d.name for d in store.sessions_dir.iterdir()), sorted(every))
        for name, sids in ids.items():
            self.assertEqual([store.load(s).title for s in sids], [f"{name}-{i}" for i in range(10)])
        self.assertEqual(json.loads((store_dir / "project.json").read_text(encoding="utf-8"))["path"], str(self.work))


# ------------------------------------------------------------------------------------ the pieces, one process
class TempDirCase(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="m365_store_")).resolve()
        self.addCleanup(shutil.rmtree, self.dir, True)


class AtomicWriteTest(TempDirCase):
    def test_text_written_as_given_parents_created_no_temp_left(self):
        p = self.dir / "a" / "b" / "x.txt"
        paths.write_text_atomic(p, "dòng 1\r\ndòng 2\n\rcuối")
        self.assertEqual(p.read_bytes(), "dòng 1\r\ndòng 2\n\rcuối".encode("utf-8"))
        paths.write_text_atomic(p, "mới", encoding="utf-16")
        self.assertEqual(p.read_bytes(), "mới".encode("utf-16"))
        self.assertEqual(os.listdir(p.parent), ["x.txt"])

    def test_temp_file_is_unique_and_beside_the_target(self):
        seen, real = [], os.replace

        def spy(src, dst):
            seen.append((Path(src), Path(dst)))
            return real(src, dst)
        with mock.patch("os.replace", spy):
            paths.write_text_atomic(self.dir / "session.json", "{}")
            paths.write_text_atomic(self.dir / "session.json", "{}\n")
        (t1, d1), (t2, d2) = seen
        self.assertEqual((t1.parent, d1), (self.dir, self.dir / "session.json"))
        self.assertRegex(t1.name, rf"^\.session\.json\.{os.getpid()}\.[0-9a-f]{{6}}\.tmp$")
        self.assertNotEqual(t1.name, t2.name)

    def test_replace_retried_while_another_process_has_the_file_open(self):
        """Windows: os.replace onto a file another process has open fails (PermissionError) until it is closed."""
        p = self.dir / "session.json"
        p.write_text("cũ", encoding="utf-8")
        real, calls, waits = os.replace, [], []

        def busy_three_times(src, dst):
            calls.append(src)
            if len(calls) <= 3:
                raise PermissionError(errno.EACCES, "file đang mở ở tiến trình khác")
            return real(src, dst)
        with mock.patch("os.replace", busy_three_times), paths_clock(sleep=waits.append):
            paths.write_text_atomic(p, "mới")
        self.assertEqual(p.read_text(encoding="utf-8"), "mới")
        self.assertEqual((len(calls), waits), (4, [0.05] * 3))
        self.assertEqual(os.listdir(self.dir), ["session.json"])

    def test_gives_up_after_20_retries_removes_the_temp_and_keeps_the_old_file(self):
        p = self.dir / "session.json"
        p.write_text("cũ", encoding="utf-8")
        calls, waits = [], []

        def denied(src, dst):
            calls.append(src)
            raise PermissionError(errno.EACCES, "bị từ chối")
        with mock.patch("os.replace", denied), paths_clock(sleep=waits.append):
            with self.assertRaises(PermissionError):
                paths.write_text_atomic(p, "mới")
        self.assertEqual((len(calls), waits), (21, [0.05] * 20))
        self.assertEqual(p.read_text(encoding="utf-8"), "cũ")
        self.assertEqual(os.listdir(self.dir), ["session.json"])

    def test_failed_write_removes_the_temp_and_keeps_the_old_file(self):
        p = self.dir / "MEMORY.md"
        p.write_text("cũ\n", encoding="utf-8")
        with mock.patch("os.fsync", side_effect=OSError(errno.ENOSPC, "No space left on device")):
            with self.assertRaises(OSError):
                paths.write_text_atomic(p, "mới\n")
        self.assertEqual(p.read_text(encoding="utf-8"), "cũ\n")
        self.assertEqual(os.listdir(self.dir), ["MEMORY.md"])

    def test_write_text_lf_is_atomic_and_keeps_lf(self):
        p = self.dir / "handoff.md"
        p.write_text("bản cũ", encoding="utf-8")
        with mock.patch("os.replace", side_effect=PermissionError(errno.EACCES, "x")), paths_clock():
            with self.assertRaises(PermissionError):
                paths.write_text_lf(p, "bản mới\n")
        self.assertEqual(p.read_text(encoding="utf-8"), "bản cũ")          # a plain write would have emptied it
        paths.write_text_lf(p, "a\nb\n")
        self.assertEqual(p.read_bytes(), b"a\nb\n")


class FakeMsvcrt:
    """msvcrt as file_lock uses it on Windows: locking(fd, mode, nbytes) locks from the current file position;
    LK_NBLCK fails with EACCES while another process holds the byte."""
    LK_UNLCK, LK_LOCK, LK_NBLCK, LK_RLCK, LK_NBRLCK = 0, 1, 2, 3, 4

    def __init__(self, busy: int = 0):
        self.busy, self.calls = busy, []

    def locking(self, fd, mode, nbytes):
        self.calls.append((mode, nbytes, os.lseek(fd, 0, os.SEEK_CUR)))
        if mode == self.LK_NBLCK and self.busy > 0:
            self.busy -= 1
            raise PermissionError(errno.EACCES, "Permission denied")


class FileLockTest(TempDirCase):
    def test_lock_file_beside_the_target_kept_and_reusable(self):
        p = self.dir / "new" / "tasks.json"
        with paths.file_lock(p):
            self.assertTrue((self.dir / "new" / "tasks.json.lock").is_file())
        with paths.file_lock(p, timeout=0.5):           # released at the end of the block
            pass
        self.assertTrue((self.dir / "new" / "tasks.json.lock").is_file())
        self.assertFalse((self.dir / "new" / "tasks.json").exists())

    def test_windows_locks_one_byte_at_offset_0_polls_and_unlocks(self):
        fake, waits = FakeMsvcrt(busy=2), []
        with mock.patch.object(paths, "_WINDOWS", True), mock.patch.dict(sys.modules, {"msvcrt": fake}), \
                paths_clock(sleep=waits.append):
            with paths.file_lock(self.dir / "MEMORY.md"):
                inside_calls = list(fake.calls)
        self.assertEqual(inside_calls, [(fake.LK_NBLCK, 1, 0)] * 3)
        self.assertEqual(fake.calls[3:], [(fake.LK_UNLCK, 1, 0)])
        self.assertEqual(waits, [0.05, 0.05])

    def test_windows_busy_past_the_timeout_raises_store_busy(self):
        fake, clock = FakeMsvcrt(busy=10 ** 6), itertools.count(0, 0.5)
        with mock.patch.object(paths, "_WINDOWS", True), mock.patch.dict(sys.modules, {"msvcrt": fake}), \
                paths_clock(monotonic=lambda: next(clock)):
            with self.assertRaises(paths.StoreBusy) as cm:
                with paths.file_lock(self.dir / "MEMORY.md", timeout=3):
                    self.fail("không được vào khi khóa đang bị giữ")
        self.assertIn(str(self.dir / "MEMORY.md.lock"), str(cm.exception))
        self.assertNotIn(fake.LK_UNLCK, [mode for mode, _, _ in fake.calls])
        self.assertLessEqual(len(fake.calls), 8)


class ClaimTest(TempDirCase):
    def setUp(self):
        super().setUp()
        self.store = SessionStore(self.dir / "store")

    def owned_by(self, pid, start, status="active"):
        info = self.store.new_session("phiên")
        info.status, info.pid, info.pid_start = status, pid, start
        self.store.save(info)
        return self.store.load(info.id)

    def test_crashed_session_is_claimed_and_saved(self):
        info = self.owned_by(OTHER, 111, "crashed")
        with mock.patch.object(procinfo, "_probe", probe_with(111)):      # crashed: free even if that pid runs
            self.store.claim(info)
        got = self.store.load(info.id)
        self.assertEqual((got.status, got.pid, got.pid_start),
                         ("active", os.getpid(), session.process_start(os.getpid())))
        self.assertEqual((info.status, info.pid), ("active", os.getpid()))

    def test_live_owner_elsewhere_is_refused_and_the_file_untouched(self):
        info = self.owned_by(OTHER, 111)
        before = (info.dir / "session.json").read_bytes()
        with mock.patch.object(procinfo, "_probe", probe_with(111)):
            with self.assertRaises(session.SessionBusy) as cm:
                self.store.claim(info)
        self.assertEqual(str(cm.exception), f"Phiên {info.id} đang mở ở cửa sổ khác (pid {OTHER}).")
        self.assertEqual((info.dir / "session.json").read_bytes(), before)

    def test_dead_or_reused_owner_and_own_session_are_claimed(self):
        reused = self.owned_by(OTHER, 111)
        with mock.patch.object(procinfo, "_probe", probe_with(999)):      # pid OTHER now runs another program
            self.store.claim(reused)
        dead = self.owned_by(H.dead_pid(), GONE_START)
        self.store.claim(dead)
        mine = self.owned_by(os.getpid(), session.process_start(os.getpid()))
        self.store.claim(mine)
        for info in (reused, dead, mine):
            self.assertEqual(self.store.load(info.id).pid, os.getpid())

    def test_take_over_displaces_only_the_owner_the_user_agreed_to(self):
        seen = self.owned_by(OTHER, 111)              # the window the user said yes to taking the session from
        with mock.patch.object(procinfo, "_probe", probe_with(111)):
            self.store.claim(seen, take_over=True)
        self.assertEqual(self.store.load(seen.id).pid, os.getpid())
        seen = self.owned_by(OTHER, 111)
        third = self.store.load(seen.id)              # ... but a third window claimed it after the question
        third.pid, third.pid_start = OTHER2, 222
        self.store.save(third)
        alive = {OTHER: 111, OTHER2: 222}
        real = procinfo._probe
        with mock.patch.object(procinfo, "_probe", lambda pid: (True, alive[pid]) if pid in alive else real(pid)):
            with self.assertRaises(session.SessionBusy) as cm:
                self.store.claim(seen, take_over=True)
        self.assertIn(f"(pid {OTHER2})", str(cm.exception))
        self.assertEqual(self.store.load(seen.id).pid, OTHER2)

    def test_claim_keeps_what_the_file_holds_now(self):
        seen = self.owned_by(OTHER, 111, "crashed")
        newer = self.store.load(seen.id)
        newer.chat_url, newer.requests = URL, 7
        self.store.save(newer)
        self.store.claim(seen)
        self.assertEqual((seen.chat_url, seen.requests), (URL, 7))
        self.assertEqual(self.store.load(seen.id).requests, 7)

    def test_module_claim_unchanged_for_callers_that_checked(self):
        info = self.store.new_session("mới")
        session.claim(info)
        self.assertEqual((info.status, info.pid), ("active", os.getpid()))

    def test_crash_marking_rechecks_under_the_lock(self):
        """A session that another window claimed between the listing and the marking stays active."""
        stale = self.owned_by(OTHER, 111)                 # its owner has died ...
        claimed = self.store.load(stale.id)               # ... and a new window has just claimed it
        claimed.pid, claimed.pid_start = OTHER2, 222
        self.store.save(claimed)
        real = procinfo._probe
        with mock.patch.object(SessionStore, "list_sessions", lambda store, limit=10: [stale]), \
                mock.patch.object(procinfo, "_probe", lambda pid: (True, 222) if pid == OTHER2
                                  else (False, None) if pid == OTHER else real(pid)):
            self.assertEqual(self.store.mark_crashed_sessions(), [])
        got = self.store.load(stale.id)
        self.assertEqual((got.status, got.pid), ("active", OTHER2))


class SharedTaskListTest(TempDirCase):
    def test_two_sessions_share_one_task_list(self):
        """Hai phiên của cùng dự án dùng chung tasks.json: việc phiên này thêm/sửa không xóa mất việc của phiên kia."""
        p = self.dir / "store" / "tasks.json"
        a, b = TaskList(p), TaskList(p)
        self.assertEqual(a.render(), "(chưa có việc nào)")
        a.add("một")
        b.add("hai")
        a.set_status("2", "in_progress")
        b.update("1", note="ghi chú")
        a.add("ba")
        b.set_status("3", "completed")
        self.assertEqual([(t.id, t.title, t.status, t.note) for t in a.items()],
                         [("1", "một", "pending", "ghi chú"), ("2", "hai", "in_progress", ""),
                          ("3", "ba", "completed", "")])
        self.assertEqual(a.render(), b.render())
        self.assertEqual(a.clear(done_only=True), 1)
        self.assertEqual([t.id for t in b.items()], ["1", "2"])
        self.assertEqual(sorted(os.listdir(p.parent)), ["tasks.json", "tasks.json.lock"])


# ------------------------------------------------------------------------------------ the REPL and the agent
def busy_lock(path, timeout=10.0):
    raise paths.StoreBusy(f"Kho dự án đang bận (một tiến trình m365-cli khác đang giữ khóa {path}.lock); thử lại sau.")


class RaceBackend(FakeBackend):
    """While the browser starts, another window (pid OTHER, alive) claims the session about to be resumed."""

    def __init__(self, session_json, *a, **kw):
        super().__init__(*a, **kw)
        self.session_json = session_json

    def start(self):
        data = json.loads(self.session_json.read_text(encoding="utf-8"))
        data.update(status="active", pid=OTHER, pid_start=111)
        self.session_json.write_text(json.dumps(data), encoding="utf-8")


class ReplRaceTest(ReplBase):
    def crashed(self, title="phiên bị ngắt"):
        """A session left active by a window that was killed: marked crashed at the next start."""
        store = self.store()
        info = store.new_session(title)
        info.pid, info.pid_start, info.chat_url = H.dead_pid(), GONE_START, URL
        store.save(info)
        return info

    def check_new_session_used(self, rc, be, old):
        self.assertEqual(rc, 0, self.out)
        self.assertIn(f"Phiên {old.id} đang mở ở cửa sổ khác (pid {OTHER}).", self.out)
        self.assertEqual(be.opened, [])
        self.assertIn("câu hỏi", be.sent[-1])
        got = self.store().load(old.id)
        self.assertEqual((got.status, got.pid), ("active", OTHER))         # the other window's session: untouched
        self.assertFalse((old.dir / "transcript.md").exists())
        new = [i for i in self.sessions() if i.id != old.id]
        self.assertEqual([(i.status, i.requests) for i in new], [("closed", 1)])

    def check_refused(self, rc, be, old):
        """The start ended (exit 1) as the check before the browser would have: the message, nothing sent or made."""
        self.assertEqual(rc, 1, self.out)
        self.assertIn(f"Phiên {old.id} đang mở ở cửa sổ khác (pid {OTHER}).", self.out)
        self.assertEqual((be.opened, be.sent), ([], []))
        got = self.store().load(old.id)
        self.assertEqual((got.status, got.pid), ("active", OTHER))         # the other window's session: untouched
        self.assertFalse((old.dir / "transcript.md").exists())
        self.assertEqual([i.id for i in self.sessions()], [old.id])        # no new session
        self.assertTrue(be.closed)

    def test_resume_flag_losing_the_race_asks_like_the_check(self):
        """--resume: trong lúc trình duyệt đang mở, cửa sổ khác đã nhận phiên đó: hỏi như khi kiểm tra trước (Vẫn tiếp
        tục? mặc định Không) — Không: báo rõ, thoát mã 1, không tạo phiên mới."""
        old = self.crashed()
        be = RaceBackend(old.dir / "session.json", ["trả lời"], open_ok=True)
        with mock.patch.object(procinfo, "_probe", probe_with(111)):
            rc, _ = self.run_cli(["", "câu hỏi"], be, ["--resume", old.id])
        self.assertEqual(self.prompts[0], f"Phiên này có vẻ đang mở ở cửa sổ khác (pid {OTHER}). Vẫn tiếp tục? (c/K) ")
        self.check_refused(rc, be, old)

    def test_resume_flag_losing_the_race_taken_over_on_yes(self):
        """--resume, thua cuộc tranh phiên, người dùng trả lời 'c': chiếm phiên đó (đúng cửa sổ vừa nhận) và tiếp tục."""
        old = self.crashed()
        be = RaceBackend(old.dir / "session.json", ["trả lời"], open_ok=True)
        with mock.patch.object(procinfo, "_probe", probe_with(111)):
            rc, _ = self.run_cli(["c", "câu hỏi"], be, ["--resume", old.id])
        self.assertEqual(rc, 0, self.out)
        self.assertIn("Vẫn tiếp tục? (c/K)", self.prompts[0])
        self.assertEqual(be.opened, [URL])
        self.assertIn("câu hỏi", be.sent[-1])
        got = self.store().load(old.id)
        self.assertEqual((got.status, got.requests), ("closed", 1))
        self.assertEqual([i.id for i in self.sessions()], [old.id])

    def test_resume_flag_losing_the_race_unattended(self):
        """Chế độ tự động: thua cuộc tranh phiên (--resume) thì làm như khi kiểm tra trước: báo phiên đang mở ở cửa sổ
        khác (kèm pid), thoát mã 1, không tạo phiên mới, không gửi gì, không traceback."""
        old = self.crashed()
        be = RaceBackend(old.dir / "session.json", ["trả lời"], open_ok=True)
        with mock.patch.object(procinfo, "_probe", probe_with(111)), inside(self.work), captured_unattended_ui(), \
                mock.patch.dict(os.environ, {"M365_CLI_UNATTENDED": "1"}):
            rc, _ = self.run_cli([], be, ["--resume", old.id, "-p", "câu hỏi"])
        self.check_refused(rc, be, old)
        self.assertFalse([p for p in self.prompts if "Vẫn tiếp tục" in p])

    def test_crashed_session_taken_meanwhile_at_start(self):
        """Hỏi 'Tiếp tục phiên đó?' → có; nhưng cửa sổ khác đã nhận phiên trong lúc đó: báo rõ, mở phiên mới."""
        old = self.crashed()
        be = RaceBackend(old.dir / "session.json", ["trả lời"], open_ok=True)
        with mock.patch.object(procinfo, "_probe", probe_with(111)):
            rc, _ = self.run_cli(["", "câu hỏi"], be)
        self.assertIn("chưa kết thúc bình thường", self.prompts[0])
        self.check_new_session_used(rc, be, old)

    def test_slash_resume_losing_the_race_stays_in_the_current_session(self):
        """/resume: cửa sổ khác nhận phiên ngay sau khi kiểm tra: báo rõ, vẫn ở phiên hiện tại (không đóng nó)."""
        old = self.crashed()
        real = cli_main.SessionRepl.live_elsewhere

        def claimed_right_after_the_check(repl, info):
            answer = real(repl, info)
            data = json.loads((old.dir / "session.json").read_text(encoding="utf-8"))
            data.update(status="active", pid=OTHER, pid_start=111)
            (old.dir / "session.json").write_text(json.dumps(data), encoding="utf-8")
            return answer
        be = FakeBackend(["trả lời"], open_ok=True)
        with mock.patch.object(procinfo, "_probe", probe_with(111)), \
                mock.patch.object(cli_main.SessionRepl, "live_elsewhere", claimed_right_after_the_check):
            rc, _ = self.run_cli([f"/resume {old.id}", "/sessions", "câu hỏi"], be, ["--new"])
        self.check_new_session_used(rc, be, old)
        self.assertNotIn("Đã tiếp tục phiên", self.out)
        current = [l for l in self.out.splitlines() if l.startswith("*")]
        self.assertEqual(len(current), 1, self.out)
        self.assertIn("đang mở", current[0])                 # still open here: no other window may take it


class StoreBusyReplTest(ReplBase):
    def test_busy_store_gives_messages_and_the_session_goes_on(self):
        """Kho dự án bị khóa quá lâu (cửa sổ khác treo): /remember, /forget, /tasks báo 'Kho dự án đang bận',
        phiên vẫn chạy và trả lời yêu cầu tiếp theo."""
        mem = self.store_dir() / "MEMORY.md"
        mem.parent.mkdir(parents=True)
        mem.write_text("- [2026-12-08] dòng cần xóa\n", encoding="utf-8")
        be = FakeBackend(["trả lời"])
        with mock.patch.object(session, "file_lock", busy_lock), mock.patch.object(tasks_mod, "file_lock", busy_lock):
            rc, _ = self.run_cli(["/remember nhớ điều này", "/forget cần xóa", "/tasks", "câu hỏi"], be)
        self.assertEqual(rc, 0, self.out)
        self.assertEqual(self.out.count("Kho dự án đang bận"), 3, self.out)
        self.assertIn("câu hỏi", be.sent[-1])
        self.assertIn("trả lời", self.out)
        self.assertEqual(mem.read_text(encoding="utf-8"), "- [2026-12-08] dòng cần xóa\n")
        self.assertNotIn("Traceback", self.out)

    def test_agent_tools_report_a_busy_store_to_copilot(self):
        """Copilot gọi remember/todo khi kho đang bận: nhận kết quả lỗi nêu lý do, yêu cầu không bị ngắt."""
        root = self.root / "proj"
        root.mkdir()
        be = Scripted([tool("remember", text="ghi nhớ") + "\n" + tool("todo", action="add", title="việc"), "xong"])
        be.max_message_chars = 15000
        store = SessionStore(self.root / "store", root)
        ag = Agent(be, Workspace(str(root), store=store.memory_dir), RecUI(), remember_fn=store.remember,
                   tasks=TaskList(store.memory_dir / "tasks.json"), retry_wait=0)
        with mock.patch.object(session, "file_lock", busy_lock), mock.patch.object(tasks_mod, "file_lock", busy_lock):
            self.assertEqual(ag.ask("làm đi"), "xong")
        self.assertIn("[[RESULT remember ERROR]]", be.sent[1])
        self.assertIn("[[RESULT todo ERROR]]", be.sent[1])
        self.assertEqual(be.sent[1].count("Kho dự án đang bận"), 2)


if __name__ == "__main__":
    unittest.main()
