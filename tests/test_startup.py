"""Task 7 (minor sweep): start-up glue (m365_cli/startup.py, m365_cli/procinfo.py) and the review minors of Tasks 1-6
that belong to it: `-C` that is no folder exits 2, Ctrl+C gaps while starting, abandon() gives back what it took, the
legacy-profile notice under M365_HOME, one wording of "session open in another window", `m365-cli eval` holds the
instance lock, a lock file that cannot be made is a warning, a read-only claim never treats an unreadable
session.json as unowned, and the lower layers do not import the upper ones."""
try:  # M365_HOME -> temp dir, before any m365_cli import (dotted and discover runs)
    from tests import _isolate  # noqa: F401
except ImportError:
    import _isolate  # noqa: F401
import io
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from m365_cli import evals, paths, procinfo, runner, session, startup
from m365_cli import main as cli_main
from m365_cli.backends.base import BackendError
from m365_cli.session import SessionStore
from tests import abnormal_helpers as H
from tests.test_session_liveness import OTHER, probe_with
from tests.test_session_repl import URL, FakeBackend, ReplBase

REPO = Path(__file__).resolve().parents[1]


class ModuleLayersTest(unittest.TestCase):
    def test_paths_and_log_do_not_import_session(self):
        """Import paths và log (tầng thấp) không kéo theo session: process_start / pid_alive nằm ở procinfo."""
        code = ("import sys; import m365_cli.paths, m365_cli.log; "
                "print('m365_cli.session' in sys.modules, 'm365_cli.main' in sys.modules)")
        out = subprocess.run([sys.executable, "-c", code], cwd=REPO, capture_output=True, text=True, timeout=60)
        self.assertEqual(out.stdout.strip(), "False False", out.stderr)

    def test_old_names_still_importable(self):
        """Tên cũ vẫn import được từ chỗ cũ (re-export): session.pid_alive/process_start, main.take_profile, ..."""
        self.assertIs(session.pid_alive, procinfo.pid_alive)
        self.assertIs(session.process_start, procinfo.process_start)
        for name in ("BreakAsCtrlC", "user_dir_problem", "backend_profile", "take_profile", "login_command",
                     "make_backend", "close_backend", "merge_project_config", "EXIT_REFUSED", "EXIT_CANCELLED"):
            self.assertIs(getattr(cli_main, name), getattr(startup, name), name)
        self.assertEqual((startup.EXIT_REFUSED, startup.EXIT_CANCELLED), (2, 130))

    def test_gitignore_ignores_instance_lock_files(self):
        """.gitignore chứa *.m365.lock*: file khóa Edge profile (<profile>.m365.lock và .lock.json) không hiện ra như
        file chưa theo dõi."""
        lines = (REPO / ".gitignore").read_text(encoding="utf-8").splitlines()
        self.assertIn("*.m365.lock*", [x.strip() for x in lines])


class DashCTest(ReplBase):
    def test_dash_c_naming_a_file_exits_2(self):
        """-C trỏ vào một file: mã 2 (EXIT_REFUSED, như thư mục người dùng), nói rõ đó là file, không tạo kho nào."""
        afile = self.root / "ghi-chu.txt"
        afile.write_text("x\n", encoding="utf-8")
        be = FakeBackend(["ok"])
        rc, _ = self.run_cli(["xin chào"], be, work=afile)
        self.assertEqual(rc, 2, self.out)
        self.assertIn(f"Không có thư mục dự án '{afile}': đó là một file, không phải thư mục.", self.out)
        self.assertFalse((self.root / "user" / "projects").exists())
        self.assertEqual(be.sent, [])

    def test_dash_c_to_a_missing_folder_exits_2(self):
        """-C trỏ vào thư mục không có: mã 2, không tạo thư mục đó, không tạo kho."""
        missing = self.root / "khong-co-thu-muc"
        be = FakeBackend(["ok"])
        rc, _ = self.run_cli(["xin chào"], be, work=missing)
        self.assertEqual(rc, 2, self.out)
        self.assertIn(f"Không có thư mục dự án '{missing}'", self.out)
        self.assertFalse(missing.exists())
        self.assertFalse((self.root / "user" / "projects").exists())


class _Interrupted(FakeBackend):
    def open_chat(self, url):
        self.opened.append(url)
        raise KeyboardInterrupt


class AbandonTest(ReplBase):
    def run_start(self, inputs, be, argv=()):
        try:
            return self.run_cli(inputs, be, argv)
        except KeyboardInterrupt:
            self.fail("Ctrl+C lọt ra khỏi chương trình (người dùng thấy traceback)")

    def old_session(self, status="crashed", pid=None):
        store = self.store()
        old = store.new_session("phiên cũ")
        old.status, old.chat_url, old.requests = status, URL, 1
        old.pid, old.pid_start = (pid if pid is not None else H.dead_pid()), 1
        store.save(old)
        return old

    def test_resumed_crashed_session_returns_to_crashed(self):
        """Ctrl+C khi đang mở lại chat của phiên --resume (phiên 'crashed'): phiên trở lại 'crashed' (không phải
        'closed'), vẫn tiếp tục được bằng /resume."""
        old = self.old_session("crashed")
        rc, _ = self.run_start(["x"], _Interrupted(["ok"], open_ok=True), ["--resume", old.id])
        self.assertEqual(rc, 130, self.out)
        got = self.store().load(old.id)
        self.assertEqual((got.status, got.pid), ("crashed", old.pid))
        self.assertEqual([i.id for i in self.sessions()], [old.id])

    def test_offered_and_accepted_session_is_offered_again_next_start(self):
        """Phiên bị ngắt được đề nghị và người dùng đồng ý tiếp tục, rồi Ctrl+C lúc khởi động: lần chạy sau vẫn hỏi
        'Tiếp tục phiên đó?' (phiên trở lại đúng trạng thái trước khi lần chạy này nhận nó)."""
        old = self.old_session("active")                          # its window died: pid gone
        rc, _ = self.run_start([""], _Interrupted(["ok"], open_ok=True))
        self.assertEqual(rc, 130, self.out)
        self.assertIn("Tiếp tục phiên đó?", self.prompts[0])
        self.assertNotEqual(self.store().load(old.id).status, "closed")
        rc, be = self.run_start(["n", "câu"], FakeBackend(["ok"]))
        self.assertTrue([p for p in self.prompts if "Tiếp tục phiên đó?" in p], self.prompts)

    def test_new_empty_session_is_closed_as_empty(self):
        """Ctrl+C ngay sau khi phiên mới được tạo: phiên 'closed' với closed_reason 'empty' (không để lại một dòng rỗng
        trong /sessions cho mỗi lần hủy)."""
        with mock.patch.object(cli_main.SessionRepl, "banner", side_effect=KeyboardInterrupt):
            rc, _ = self.run_start(["x"], FakeBackend(["ok"]))
        self.assertEqual(rc, 130, self.out)
        (info,) = self.sessions()
        self.assertEqual((info.status, info.pid, info.closed_reason), ("closed", 0, "empty"))

    def test_matches_pid_and_start_time(self):
        """abandon() chỉ đóng phiên của chính tiến trình này: khớp cả pid lẫn pid_start; phiên mang pid này nhưng thời
        điểm khởi động khác (pid bị dùng lại) không bị đụng tới."""
        args = cli_main.build_parser().parse_args([])
        repl = cli_main.SessionRepl(args, {}, str(self.work))
        repl.store = SessionStore(self.store_dir(), self.work)
        repl.store.ensure()
        mine, stale = repl.store.new_session("của tôi"), repl.store.new_session("pid dùng lại")
        mine.status = stale.status = "active"
        mine.pid = stale.pid = os.getpid()
        mine.pid_start = procinfo.process_start(os.getpid())
        stale.pid_start = mine.pid_start + 12345
        repl.store.save(mine)
        repl.store.save(stale)
        repl.abandon()
        self.assertEqual(repl.store.load(mine.id).status, "closed")
        self.assertEqual(repl.store.load(stale.id).status, "active")


class CtrlCGapsTest(ReplBase):
    def test_second_ctrl_c_in_the_abandon_path(self):
        """Ctrl+C lần hai ngay trong abandon() (nhánh Ctrl+C lúc khởi động): vẫn thoát mã 130, không traceback."""
        with mock.patch.object(cli_main.SessionRepl, "banner", side_effect=KeyboardInterrupt), \
                mock.patch.object(cli_main.SessionRepl, "abandon", side_effect=KeyboardInterrupt):
            try:
                rc, _ = self.run_cli(["x"], FakeBackend(["ok"]))
            except KeyboardInterrupt:
                self.fail("Ctrl+C thứ hai lọt ra khỏi chương trình")
        self.assertEqual(rc, 130, self.out)

    def _login(self, backend, take=None):
        args = cli_main.build_parser().parse_args(["login"])
        buf = io.StringIO()
        ctx = [mock.patch.object(startup, "make_backend", lambda cfg, a: backend),
               mock.patch.object(paths, "user_dir", lambda: self.root / "user")]
        if take is not None:
            ctx.append(mock.patch.object(startup, "take_profile", take))
        with redirect_stdout(buf):
            for m in ctx:
                m.start()
            try:
                rc = startup.login_command(args, {"profile_dir": str(self.root / "prof")})
            finally:
                for m in reversed(ctx):
                    m.stop()
        return rc, buf.getvalue()

    def test_login_ctrl_c_while_waiting_for_a_busy_profile(self):
        """Ctrl+C trong lúc login chờ Edge profile đang bận (take_profile): mã 130, 'Đã hủy đăng nhập.', không traceback."""
        def waiting(profile, cwd):
            raise KeyboardInterrupt
        rc, out = self._login(FakeBackend(), take=waiting)
        self.assertEqual(rc, 130, out)
        self.assertIn("Đã hủy đăng nhập.", out)

    def test_login_ctrl_c_then_close_raises(self):
        """Ctrl+C trong login rồi close() ném lỗi kiểu Playwright: vẫn mã 130, lỗi đóng chỉ vào log, profile được nhả."""
        class Be(FakeBackend):
            def login(self):
                raise KeyboardInterrupt

            def close(self):
                raise RuntimeError("Target page, context or browser has been closed")
        rc, out = self._login(Be())
        self.assertEqual(rc, 130, out)
        self.assertNotIn("Traceback", out)
        lock = paths.InstanceLock(self.root / "prof")
        self.assertIsNone(lock.acquire(wait=0))
        lock.release()


class LegacyProfileNoticeTest(ReplBase):
    def setUp(self):
        super().setUp()
        self.app = self.root / "app"
        (self.app / ".edge-profile").mkdir(parents=True)

    def notice(self, cfg=None, env=True):
        envs = {"M365_HOME": str(self.root / "user")} if env else {}
        with mock.patch.object(paths, "app_dir", lambda: self.app), \
                mock.patch.dict(os.environ, envs), mock.patch.dict(os.environ, {} if env else {"M365_HOME": ""}):
            if not env:
                os.environ.pop("M365_HOME", None)
            return startup.legacy_profile_notice(cfg or {})

    def test_notice_when_m365_home_hides_the_legacy_profile(self):
        """M365_HOME đặt, config không có profile_dir và <chương trình>/.edge-profile còn đó: một thông báo nói profile
        cũ không được dùng và cách giữ nó ("profile_dir" trong config.json)."""
        text = self.notice()
        self.assertIn(str(self.app / ".edge-profile"), text)
        self.assertIn('"profile_dir"', text)

    def test_no_notice_when_it_does_not_apply(self):
        """Không thông báo khi config đã có profile_dir, khi không có .edge-profile cũ, hoặc khi M365_HOME không đặt."""
        self.assertEqual(self.notice({"profile_dir": "D:/p"}), "")
        self.assertEqual(self.notice(env=False), "")
        (self.app / ".edge-profile").rmdir()
        self.assertEqual(self.notice(), "")

    def test_other_tests_never_see_the_real_legacy_profile(self):
        """run_cli (nền của các test REPL) trỏ profile cũ vào thư mục tạm: máy có .edge-profile thật cạnh repo cũng không
        làm thông báo xuất hiện trong output của test khác."""
        (self.app / ".edge-profile").rmdir()
        with mock.patch.object(paths, "app_dir", lambda: REPO):
            real = REPO / ".edge-profile"
            created = not real.exists()
            real.mkdir(exist_ok=True)
            try:
                rc, _ = self.run_cli(["xin chào"], FakeBackend(["ok"]))
            finally:
                if created:
                    real.rmdir()
        self.assertEqual(rc, 0, self.out)
        self.assertNotIn("Edge profile cũ", self.out)

    def test_printed_once_at_start(self):
        """m365-cli chat in đúng một lần thông báo đó lúc khởi động."""
        rc, _ = self.run_cli(["xin chào"], FakeBackend(["ok"]))     # run_cli points the legacy profile at root/app
        self.assertEqual(rc, 0, self.out)
        self.assertEqual(self.out.count("Edge profile cũ"), 1, self.out)


class OneBusyWordingTest(ReplBase):
    def other_window(self, start=111):
        store = self.store()
        info = store.new_session("phiên của cửa sổ khác")
        info.status, info.pid, info.pid_start, info.chat_url, info.requests = "active", OTHER, start, URL, 1
        store.save(info)
        return info

    def test_same_sentence_at_start_resume_and_repl(self):
        """Câu 'Phiên <id> đang mở ở cửa sổ khác (pid N).' giống hệt ở SessionBusy (kho), --resume và /resume."""
        info = self.other_window()
        sentence = f"Phiên {info.id} đang mở ở cửa sổ khác (pid {OTHER})."
        with mock.patch.object(procinfo, "_probe", probe_with(111)):
            rc, _ = self.run_cli(["k"], FakeBackend(["ok"], open_ok=True), ["--resume", info.id])
            self.assertEqual(rc, 1)
            self.assertIn(sentence, self.out)
            self.run_cli([f"/resume {info.id}", "k"], FakeBackend(["ok"], open_ok=True), ["--new"])
            self.assertIn(sentence, self.out)
            self.assertNotIn("ở một cửa sổ m365-cli khác", self.out)
            mine = self.store().load(info.id)
            mine.pid = mine.pid_start = 0
            with self.assertRaises(session.SessionBusy) as cm:
                self.store().claim(mine)
            self.assertEqual(str(cm.exception), sentence)


class EvalLockTest(unittest.TestCase):
    def test_eval_refused_while_the_profile_is_in_use(self):
        """`m365-cli eval` lấy khóa Edge profile như chat/login: profile đang bận thì từ chối với mã 2, không mở
        trình duyệt."""
        with tempfile.TemporaryDirectory() as tmp:
            profile = Path(tmp) / "p"
            cfg = Path(tmp) / "config.json"
            cfg.write_text('{"profile_dir": %s}' % __import__("json").dumps(str(profile)), encoding="utf-8")
            holder = paths.InstanceLock(profile)
            self.assertIsNone(holder.acquire())
            made = []
            buf = io.StringIO()
            real = paths.InstanceLock.acquire
            try:              # released before the folder goes (Windows: an open lock file cannot be removed)
                with mock.patch.object(paths, "INSTANCE_WAIT", 0), \
                        mock.patch.object(paths.InstanceLock, "acquire",
                                          lambda self_, cwd=None, wait=0: real(self_, cwd=cwd, wait=0)), \
                        mock.patch("m365_cli.main.make_backend", lambda c, a: made.append(1)), \
                        redirect_stdout(buf):
                    rc = evals.main(["--config", str(cfg), "fix_sum"])
            finally:
                holder.release()
            self.assertEqual(rc, 2, buf.getvalue())
            self.assertEqual(made, [])
            self.assertIn("m365-cli đang chạy ở cửa sổ khác", buf.getvalue())


class LockFileCannotBeMadeTest(ReplBase):
    def boom(self, *a, **kw):
        raise PermissionError(13, "Permission denied")

    def test_chat_warns_once_and_runs_without_the_check(self):
        """Không tạo được file khóa (thư mục cha của profile chỉ đọc): một cảnh báo, rồi vẫn chạy như bình thường."""
        with mock.patch.object(paths.InstanceLock, "acquire", self.boom):
            rc, be = self.run_cli(["xin chào"], FakeBackend(["ok"]))
        self.assertEqual(rc, 0, self.out)
        self.assertEqual(self.out.count("không tạo được file khóa"), 1, self.out)
        self.assertTrue(be.sent and be.sent[-1].endswith("xin chào"), be.sent)

    def test_agent_job_uses_the_same_rules(self):
        """Job agent của runner dùng chính take_profile (một cảnh báo, chạy tiếp không kiểm tra, không từ chối); hàm đó
        trả (None, None) khi không tạo được file khóa."""
        import inspect
        with mock.patch.object(paths.InstanceLock, "acquire", self.boom):
            self.assertEqual(startup.take_profile(self.root / "p", self.root), (None, None))
        self.assertIn("take_profile(", inspect.getsource(runner._run_agent_job))


class ReadOnlyClaimTest(ReplBase):
    def test_unreadable_session_json_is_busy_not_unowned(self):
        """Kho chỉ đọc (không khóa được) và session.json không đọc được (lỗi OSError khác FileNotFoundError): claim báo
        StoreBusy như nhánh có khóa, không coi phiên là không có chủ."""
        store = self.store()
        info = store.new_session("p")
        store.save(info)
        mine = store.load(info.id)
        with mock.patch.object(session, "file_lock", side_effect=PermissionError(13, "denied")), \
                mock.patch.object(SessionStore, "load", side_effect=PermissionError(13, "denied")):
            with self.assertRaises(paths.StoreBusy):
                store.claim(mine)


class AtomicWriteLinkTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="m365_lnk_")).resolve()
        self.addCleanup(__import__("shutil").rmtree, self.tmp, True)

    def test_write_through_a_symlink_keeps_the_link_and_the_mode(self):
        """MEMORY.md là symlink tới file khác: ghi nguyên tử đi qua link vào file đích (link vẫn là link), đích giữ
        quyền (mode) cũ, không sót file tạm."""
        target = self.tmp / "real" / "memory.md"
        target.parent.mkdir()
        target.write_text("cũ\n", encoding="utf-8")
        os.chmod(target, 0o600)
        link = self.tmp / "MEMORY.md"
        try:
            os.symlink(target, link)
        except (OSError, NotImplementedError) as ex:
            self.skipTest(f"không tạo được symlink: {ex}")
        paths.write_text_atomic(link, "mới\n")
        self.assertTrue(link.is_symlink())
        self.assertEqual(target.read_text(encoding="utf-8"), "mới\n")
        if os.name != "nt":
            self.assertEqual(target.stat().st_mode & 0o777, 0o600)
        self.assertEqual(sorted(p.name for p in self.tmp.iterdir()), ["MEMORY.md", "real"])
        self.assertEqual(sorted(p.name for p in target.parent.iterdir()), ["memory.md"])

    @unittest.skipIf(os.name == "nt", "chmod trên Windows chỉ đặt cờ chỉ-đọc")
    def test_plain_file_keeps_its_mode(self):
        """Ghi nguyên tử đè lên file thường không đặt lại quyền của nó về mặc định."""
        f = self.tmp / "a.txt"
        f.write_text("x", encoding="utf-8")
        os.chmod(f, 0o640)
        paths.write_text_atomic(f, "y")
        self.assertEqual(f.stat().st_mode & 0o777, 0o640)


if __name__ == "__main__":
    unittest.main()
