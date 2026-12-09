"""Task 4: the diagnostic log and the bug report (spec §1), and the warnings that were left unlogged or repeated.

L01-L11: one log file per process (<user dir>/logs/m365-cli-YYYYMMDD-HHMMSS-<pid>.log; an agent job's own file in its
folder), retention (newest 30, at most 50 MB, never a file another live process holds), no conversation text at
INFO (DEBUG: the first 300 characters), secrets in the config written as ***, an error code on every error line the
user sees and on its ERROR log line, an unexpected exception that ends one request but not the session, a log that
cannot be written, `m365-cli bugreport` / `/bug`, and the Edge backend's events.
P1-P6 (parked by earlier reviews): the quiet close of an empty crashed session, instance-lock refusals and a browser
that will not close are logged; every store warning reaches the console once per run and the log every time; a
tasks.json that cannot be set aside warns once per run; remember after the store was deleted warns like the other
writes; one note per broken file per run; the quota-switch line has no double period."""
try:  # M365_HOME -> temp dir, before any m365_cli import (dotted and discover runs)
    from tests import _isolate  # noqa: F401
except ImportError:
    import _isolate  # noqa: F401
import contextlib
import io
import json
import logging
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
import zipfile
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from m365_cli import bugreport, log, paths, runner, session
from m365_cli import agent as cli_agent
from m365_cli import main as cli_main
from m365_cli import tasks as tasks_mod
from m365_cli.agent import Agent
from m365_cli.backends.base import BackendError, ModelLimitError
from m365_cli.session import SessionStore
from m365_cli.tasks import TaskList
from m365_cli.tools import Workspace
from tests import abnormal_helpers as H
from tests.test_quota_switch import Rec, Stub
from tests.test_runner import ScriptedBackend
from tests.test_session_repl import FakeBackend, ReplBase

LOG_RE = re.compile(r"^m365-cli-\d{8}-\d{6}-(\d+)\.log$")
CODE_RE = re.compile(r"\(mã (E\d{6}-[0-9a-f]{4})\)")
LINE_RE = re.compile(r"^\d\d:\d\d:\d\d\.\d{3} (DEBUG|INFO|WARNING|ERROR)\s+(\w+)\s+\[([^\]]*)\] ")
UNEXPECTED_RE = re.compile(r'Lỗi không mong muốn \(mã (E\d{6}-[0-9a-f]{4})\): (.+?)\. Chi tiết trong log: (.+?)\. '
                           r'Chạy "m365-cli bugreport" để gom thông tin\.')
CONFIG = {"max_message_chars": 15000}
MB = 1024 * 1024


def log_files(home) -> list:
    folder = Path(home) / "logs"
    return sorted(p for p in folder.iterdir() if LOG_RE.match(p.name)) if folder.is_dir() else []


def read_logs(home) -> str:
    return "".join(p.read_text(encoding="utf-8") for p in log_files(home))


def lines(text: str, level=None, area=None) -> list:
    """The record lines of a log text (HH:MM:SS.mmm LEVEL area [session] message), filtered by level and area."""
    out = []
    for line in text.splitlines():
        m = LINE_RE.match(line)
        if m and level in (None, m.group(1)) and area in (None, m.group(2)):
            out.append(line)
    return out


@contextlib.contextmanager
def logging_to(user_dir, level="INFO"):
    """The log of this (test) process goes to <user_dir>/logs while the block runs."""
    buf = io.StringIO()
    with redirect_stdout(buf):
        path = log.setup(Path(user_dir), level)
    try:
        yield path
    finally:
        log.close()


def summary_block(out: str) -> list:
    """The lines of the bug report summary printed in `out` (its first line to the line about conversation text)."""
    rows = out.splitlines()
    first = next(i for i, r in enumerate(rows) if r.startswith("Báo lỗi m365-cli"))
    last = next(i for i in range(first, len(rows)) if "nội dung trò chuyện" in rows[i])
    return rows[first:last + 1]


class LogCase(H.AbnormalCase):
    """Children on the fake backend in a temporary user dir (self.home)."""

    def run_p(self, text="xin chào", replies=("xong",), config=None, **kw):
        self._n += 1
        fake = H.fake_backend(self.tmp / f"fake{self._n}.json", list(replies))
        child = self.cli("-p", text, fake=fake, config=CONFIG if config is None else config, **kw)
        return child.wait(), child.output()


# ------------------------------------------------------------------------------------------------ L01-L05, L07, L08
class DiagLogTest(LogCase):
    def test_L01_one_file_per_process_in_user_dir(self):
        """Hai tiến trình m365-cli -p chạy cùng lúc trên một thư mục người dùng (mỗi tiến trình một Edge profile): mỗi
        tiến trình một file log riêng logs/m365-cli-YYYYMMDD-HHMMSS-<pid>.log, không dùng chung; dòng start của mỗi
        file có phiên bản, Python, hệ điều hành, thư mục hiện tại và khóa dự án."""
        fake = H.fake_backend(self.tmp / "f.json", [{"sleep": 1, "text": "xong"}])
        kids = [self.cli("-p", f"câu {i}", fake=fake, config=dict(CONFIG, profile_dir=str(self.tmp / f"profile{i}")))
                for i in (1, 2)]
        for kid in kids:
            self.assertEqual(kid.wait(), 0, kid.output())
        files = log_files(self.home)
        self.assertEqual(len(files), 2, [p.name for p in (self.home / "logs").iterdir()])
        pids = [LOG_RE.match(f.name).group(1) for f in files]
        self.assertEqual(len(set(pids)), 2)
        key = paths.project_key(self.work)
        for f, pid in zip(files, pids):
            text = f.read_text(encoding="utf-8")
            starts = lines(text, "INFO", "start")
            self.assertEqual(len(starts), 1, text)
            for part in (f"m365-cli {log.VERSION}", f"Python {platform.python_version()}", platform.system(),
                         f"cwd {self.work}", f"khóa {key}", f"pid {pid}"):
                self.assertIn(part, starts[0])
            self.assertEqual(len(lines(text)), len([l for l in text.splitlines() if LINE_RE.match(l)]))

    def test_L02_retention_keeps_newest_30_and_50mb(self):
        """Lúc khởi động, thư mục logs chỉ giữ 30 file mới nhất (kể cả file của lần chạy này) và tổng tối đa 50 MB; chỉ
        xóa file đúng mẫu tên trong <thư mục người dùng>/logs; file của một tiến trình còn chạy không bao giờ bị xóa."""
        dead = H.dead_pid()
        base = time.time() - 10 * 86400

        def old_logs(folder, sizes):
            """Files named like logs of a finished process, oldest first, one minute apart."""
            folder.mkdir(parents=True)
            out = []
            for i, size in enumerate(sizes):
                p = folder / f"m365-cli-20261101-{i:06d}-{dead}.log"
                with open(p, "wb") as f:
                    f.write(b"x\n")
                    f.truncate(size)
                os.utime(p, (base + 60 * i, base + 60 * i))
                out.append(p)
            return out

        with self.subTest("30 file"):
            home = self.tmp / "u1"
            old = old_logs(home / "logs", [100] * 40)
            others = [home / "logs" / "ghi-chu.txt", home / "logs" / "m365-cli-cu.log",
                      home / "logs" / f"m365-cli-20261101-000000-{dead}.txt", home / f"m365-cli-20261101-000001-{dead}.log"]
            for p in others:
                p.write_text("không phải log của tool", encoding="utf-8")
                os.utime(p, (base, base))
            with logging_to(home) as own:
                self.assertIsNotNone(own)
                left = log_files(home)
            self.assertIn(own, left)
            self.assertEqual(len(left), 30)
            self.assertEqual(sorted(left), sorted([own] + old[-29:]))
            self.assertTrue(all(p.exists() for p in others))

        with self.subTest("50 MB"):
            home = self.tmp / "u2"
            sizes = [1000, 20 * MB, 1000, 20 * MB, 20 * MB, 1000, 1000]          # oldest first
            old = old_logs(home / "logs", sizes)
            with logging_to(home) as own:
                left = log_files(home)
            self.assertLessEqual(sum(p.stat().st_size for p in left), 50 * MB)
            # newest first: 1000, 1000, 20 MB, 20 MB, 1000 fit (≈ 40 MB); the next 20 MB would make 60 MB: it and
            # everything older go
            self.assertEqual(sorted(left), sorted([own] + old[-5:]))

        with self.subTest("tiến trình còn chạy"):
            home = self.tmp / "u3"
            old = old_logs(home / "logs", [100] * 35)
            sleeper = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
            self.addCleanup(H.kill_hard, sleeper)
            held = home / "logs" / f"m365-cli-20261001-000000-{sleeper.pid}.log"
            held.write_text("cửa sổ khác đang ghi\n", encoding="utf-8")
            os.utime(held, (base - 3600, base - 3600))
            with logging_to(home):
                left = log_files(home)
            self.assertIn(held, left)
            self.assertEqual(len([p for p in left if p != held]), 30)

    def test_L03_info_has_no_conversation_text(self):
        """Mức INFO (mặc định): log không có chữ nào của yêu cầu "BÍ MẬT-123" hay câu trả lời "TRẢ LỜI-456", chỉ có kích
        thước; với M365_CLI_LOG=DEBUG thì có 300 ký tự đầu của yêu cầu và câu trả lời."""
        req = "BÍ MẬT-123: đổi tên hàm gprs_init thành cell_init"
        reply = "TRẢ LỜI-456 " + "y" * 1000
        rc, out = self.run_p(req, [reply])
        self.assertEqual(rc, 0, out)
        text = read_logs(self.home)
        self.assertNotIn("BÍ MẬT-123", text)
        self.assertNotIn("TRẢ LỜI-456", text)
        self.assertNotIn("y" * 50, text)
        self.assertIn(f"yêu cầu: {len(req)} ký tự", text)
        self.assertIn(f"nhận {len(reply)} ký tự", text)
        self.assertEqual(lines(text, "DEBUG"), [])
        shutil.rmtree(self.home / "logs")
        rc, out = self.run_p(req, [reply], env={"M365_CLI_LOG": "DEBUG"})
        self.assertEqual(rc, 0, out)
        text = read_logs(self.home)
        self.assertIn("BÍ MẬT-123", text)
        self.assertIn("TRẢ LỜI-456", text)
        self.assertIn("y" * 200, text)
        self.assertNotIn("y" * 289, text)                    # 300 characters of the reply at most
        self.assertTrue(lines(text, "DEBUG"))

    def test_L04_config_secrets_redacted(self):
        """config.json có api_token, password và một cookie lồng trong: dòng start ghi chúng là "***", giá trị thật không
        có ở đâu trong log; các khóa khác ghi nguyên."""
        cfg = dict(CONFIG, api_token="TOKEN-123-bí-mật", password="PW-456", model="Opus 5.5",
                   proxy={"Cookie": "CK-789", "host": "proxy.local"})
        rc, out = self.run_p(config=cfg)
        self.assertEqual(rc, 0, out)
        text = read_logs(self.home)
        (start,) = lines(text, "INFO", "start")
        for part in ('"api_token": "***"', '"password": "***"', '"Cookie": "***"', '"host": "proxy.local"',
                     '"model": "Opus 5.5"'):
            self.assertIn(part, start)
        for secret in ("TOKEN-123", "PW-456", "CK-789"):
            self.assertNotIn(secret, text)

    def test_L05_error_code_printed_and_logged(self):
        """Backend báo lỗi (BackendError): dòng "Lỗi Copilot: …" trên màn hình kết thúc bằng (mã E<HHMMSS>-<4 hex>), và
        đúng mã đó nằm trên một dòng ERROR của log cùng nội dung lỗi."""
        rc, out = self.run_p(replies=[{"error": "Copilot sập giữa chừng"}])
        self.assertEqual(rc, 1, out)
        m = re.search(r"Lỗi Copilot: Copilot sập giữa chừng \(mã (E\d{6}-[0-9a-f]{4})\)", out)
        self.assertIsNotNone(m, out)
        errors = [l for l in lines(read_logs(self.home), "ERROR") if m.group(1) in l]
        self.assertEqual(len(errors), 1, read_logs(self.home))
        self.assertIn("Copilot sập giữa chừng", errors[0])
        self.assertNotIn("Traceback", out)

    def test_L07_log_unwritable_program_still_runs(self):
        """Không tạo được thư mục log (một file tên "logs" chắn chỗ): đúng một cảnh báo, yêu cầu vẫn được trả lời, mã 0."""
        (self.home / "logs").write_text("đây là một file, không phải thư mục", encoding="utf-8")
        rc, out = self.run_p(replies=["trả lời vẫn đến"])
        self.assertEqual(rc, 0, out)
        self.assertIn("trả lời vẫn đến", out)
        self.assertEqual(out.count(log.LOG_OFF), 1, out)
        self.assertNotIn("Traceback", out)

    @unittest.skipIf(os.name == "nt" or (hasattr(os, "geteuid") and os.geteuid() == 0),
                     "quyền thư mục không chặn được root / Windows")
    def test_L07_read_only_logs_folder(self):
        """Thư mục logs chỉ đọc: một cảnh báo, chương trình chạy tiếp, mã 0."""
        folder = self.home / "logs"
        folder.mkdir()
        os.chmod(folder, 0o555)
        self.addCleanup(os.chmod, folder, 0o755)
        rc, out = self.run_p(replies=["vẫn trả lời"])
        self.assertEqual(rc, 0, out)
        self.assertEqual(out.count(log.LOG_OFF), 1, out)

    def test_L08_bugreport_zip_contents_and_summary(self):
        """Sau một lần chạy có một lỗi: m365-cli bugreport (không cần trình duyệt) thoát mã 0; file zip có log, about.txt
        (cấu hình đã che bí mật), errors.txt (có mã lỗi), session.json, project.json, và KHÔNG có transcript.md,
        turns.jsonl hay chữ nào của cuộc trò chuyện; tóm tắt ≤ 20 dòng có mã lỗi; --chat thêm transcript.md, turns.jsonl."""
        cfg = dict(CONFIG, api_token="TOKEN-SECRET-9")
        fake = H.fake_backend(self.tmp / "f.json", ["TRẢ LỜI MỘT", {"error": "Copilot sập"}])
        run = self.cli(fake=fake, config=cfg, stdin="CÂU MỘT\nCÂU HAI\n/exit\n")
        self.assertEqual(run.wait(), 0, run.output())
        code = CODE_RE.search(run.output()).group(1)

        rep = self.cli("bugreport", config=cfg)
        self.assertEqual(rep.wait(), 0, rep.output())
        out = rep.output()
        block = summary_block(out)
        self.assertLessEqual(len(block), 20, out)
        self.assertIn(code, "\n".join(block))
        self.assertIn("không chứa nội dung trò chuyện", block[-1])
        zp = Path(re.search(r"Gói báo lỗi: (.+?\.zip)", out).group(1))
        self.assertEqual(zp.parent, self.home / "bugreports")
        with zipfile.ZipFile(zp) as z:
            names = z.namelist()
            texts = {n: z.read(n).decode("utf-8", "replace") for n in names}
        self.assertTrue(any(n.startswith("logs/m365-cli-") for n in names), names)
        for name in ("about.txt", "errors.txt", "session.json", "project.json"):
            self.assertIn(name, names)
        for name in ("transcript.md", "turns.jsonl"):
            self.assertNotIn(name, names)
        self.assertIn(code, texts["errors.txt"])
        self.assertIn('"api_token": "***"', texts["about.txt"])
        for n, t in texts.items():
            for secret in ("TOKEN-SECRET-9", "CÂU MỘT", "CÂU HAI", "TRẢ LỜI MỘT"):
                self.assertNotIn(secret, t, n)

        out_zip = self.tmp / "báo lỗi" / "b.zip"
        rep = self.cli("bugreport", "--chat", "--out", out_zip, config=cfg)
        self.assertEqual(rep.wait(), 0, rep.output())
        self.assertIn(str(out_zip), rep.output())
        self.assertIn("CÓ nội dung trò chuyện", summary_block(rep.output())[-1])
        with zipfile.ZipFile(out_zip) as z:
            names = z.namelist()
            self.assertIn("CÂU MỘT", z.read("transcript.md").decode("utf-8"))
        self.assertIn("turns.jsonl", names)


# ------------------------------------------------------------------------------------------------ L06, L09 (in-process)
class InProcessLogTest(ReplBase):
    def user(self) -> Path:
        return self.root / "user"

    def logs_text(self) -> str:
        return read_logs(self.user())

    def test_L06_unexpected_exception_in_request_keeps_repl_alive(self):
        """Một công cụ ném lỗi bất ngờ (RuntimeError, cài qua test hook): màn hình báo "Lỗi không mong muốn (mã E…)"
        kèm đường dẫn log; log có traceback dưới cùng mã; yêu cầu sau trong cùng lần chạy vẫn được trả lời."""
        tool = "[[TOOL list_dir]]\npath: .\n[[END]]"
        be = FakeBackend([tool, "trả lời hai"])
        with mock.patch.object(Workspace, "list_dir", side_effect=RuntimeError("hỏng bất ngờ")):
            rc, _ = self.run_cli(["câu một", "câu hai"], be)
        self.assertEqual(rc, 0, self.out)
        m = UNEXPECTED_RE.search(self.out)
        self.assertIsNotNone(m, self.out)
        code, one, path = m.group(1), m.group(2), Path(m.group(3))
        self.assertEqual(one, "RuntimeError: hỏng bất ngờ")
        self.assertEqual(path.parent, self.user() / "logs")
        text = path.read_text(encoding="utf-8")
        tail = text[text.index(code):]
        self.assertIn("Traceback (most recent call last)", tail)
        self.assertIn("RuntimeError: hỏng bất ngờ", tail)
        self.assertIn("trả lời hai", self.out)
        self.assertEqual(len(be.sent), 2)
        self.assertNotIn("Traceback", self.out)

    def test_L06_unexpected_exception_at_start_exits_1(self):
        """Lỗi bất ngờ lúc khởi động (trước dấu nhắc): cùng thông báo có mã và đường dẫn log, thoát mã 1, không traceback."""
        be = FakeBackend()
        be.start = mock.Mock(side_effect=RuntimeError("khởi động hỏng"))
        rc, _ = self.run_cli(["không bao giờ tới"], be)
        self.assertEqual(rc, 1, self.out)
        m = UNEXPECTED_RE.search(self.out)
        self.assertIsNotNone(m, self.out)
        self.assertIn("Traceback (most recent call last)", Path(m.group(3)).read_text(encoding="utf-8"))
        self.assertEqual(be.sent, [])

    def test_L09_repl_bug_command(self):
        """/bug trong phiên in cùng bản tóm tắt (có mã lỗi vừa gặp) và đường dẫn file zip; /bug --chat thêm transcript."""
        be = FakeBackend(["trả lời một", BackendError("Copilot sập")])
        rc, _ = self.run_cli(["câu một", "câu hai", "/bug", "/bug --chat", "/exit"], be)
        self.assertEqual(rc, 0, self.out)
        code = CODE_RE.search(self.out).group(1)
        after = self.out[self.out.index(f"(mã {code})") + 1:]
        block = summary_block(after)
        self.assertLessEqual(len(block), 20)
        self.assertIn(code, "\n".join(block))
        zips = re.findall(r"Gói báo lỗi: (.+?\.zip)", after)
        self.assertEqual(len(zips), 2)
        self.assertNotEqual(zips[0], zips[1])
        with zipfile.ZipFile(zips[0]) as z:
            self.assertNotIn("transcript.md", z.namelist())
            self.assertIn("session.json", z.namelist())
        with zipfile.ZipFile(zips[1]) as z:
            self.assertIn("câu một", z.read("transcript.md").decode("utf-8"))
        self.assertTrue(any("/bug" in l or "báo lỗi" in l for l in lines(self.logs_text(), "INFO", "bug")))


class LogFailureTest(unittest.TestCase):
    def test_L07_disk_full_midway_warns_once(self):
        """Ổ đầy giữa chừng: lần ghi log hỏng đầu tiên in một cảnh báo, sau đó không ghi log nữa và không lỗi nào lọt ra."""
        with tempfile.TemporaryDirectory() as tmp:
            buf = io.StringIO()
            with redirect_stdout(buf):
                self.assertIsNotNone(log.setup(Path(tmp)))
                try:
                    with mock.patch.object(log._FileHandler, "flush", side_effect=OSError(28, "No space left")):
                        for i in range(3):
                            log.get("agent").info(f"dòng {i}")
                    log.get("agent").info("sau khi ổ đầy")
                    self.assertIsNone(log.current_path())
                finally:
                    log.close()
            self.assertEqual(buf.getvalue().count(log.LOG_OFF), 1, buf.getvalue())


# ------------------------------------------------------------------------------------------------ L10 (Edge, mock page)
try:
    import playwright  # noqa: F401
    HAVE_PW = True
except ImportError:
    HAVE_PW = False


@unittest.skipUnless(HAVE_PW, "playwright not installed")
class EdgeLogTest(unittest.TestCase):
    OPUS_LIMIT = ("You've used your available priority access to the Opus model for today. You can choose another "
                  "available model or wait until tomorrow to use the Opus model again.")

    def test_L10_backend_events_logged(self):
        """Backend Edge trên trang Copilot giả: chọn model, gửi (số ký tự), trả lời (giây, số ký tự, đọc từ đâu) và một
        thông báo hết lượt đều thành dòng INFO của log (area backend), không có chữ của tin nhắn."""
        from m365_cli.backends.edge import EdgeBackend
        from tests.test_edge_mock import CHANNEL, ROOT, serve
        httpd = serve()
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)
        url = f"http://127.0.0.1:{httpd.server_address[1]}/index.html"
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        with logging_to(tmp.name):
            b = EdgeBackend(url=url, profile_dir=str(Path(tmp.name) / "profile"), headless=True,
                            selectors_path=str(ROOT / "selectors.json"), reply_timeout=60, model="Opus 5.5",
                            channel=CHANNEL)
            try:
                b.start()
                b.new_chat()
                self.assertEqual(b.send("xin chào"), "ECHO:\nxin chào")
                b.page.evaluate(f"() => {{ window.mockNextNotice = {json.dumps(self.OPUS_LIMIT)}; }}")
                with self.assertRaises(ModelLimitError):
                    b.send("tiếp")
            finally:
                b.close()
            text = read_logs(tmp.name)
        info = lines(text, "INFO", "backend")
        joined = "\n".join(info)
        self.assertRegex(joined, r"mở trình duyệt .* sau \d+\.\ds")
        self.assertIn("chọn model 'Opus 5.5' → 'Opus 5.5'", joined)
        self.assertIn(f"gửi {len('xin chào')} ký tự", joined)
        self.assertRegex(joined, r"trả lời sau \d+\.\ds: " + str(len("ECHO:\nxin chào"))
                         + r" ký tự, đọc từ (clipboard|DOM|chữ hiển thị)")
        self.assertTrue(any("thông báo của Copilot" in l and "priority access to the Opus model" in l for l in info),
                        joined)
        self.assertNotIn("xin chào", text)


# ------------------------------------------------------------------------------------------------ L11 (agent job)
class AgentJobLogTest(unittest.TestCase):
    def test_L11_agent_job_writes_its_log_into_the_job_folder(self):
        """Job agent của daemon (m365-cli job <file>): log của nó nằm ở <job>/m365-cli.log (đi cùng kết quả job), có
        dòng start và lỗi backend có mã; không thêm file nào vào logs/ của thư mục người dùng."""
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            src = tmp / "ws"
            src.mkdir()
            jf = tmp / "j.json"
            jf.write_text(json.dumps({"id": "j", "workspace": str(src), "requests": ["yc1", "yc2"]}), encoding="utf-8")
            before = set(log_files(paths.user_dir()))
            be = ScriptedBackend([BackendError("boom của job"), "xong"])
            with mock.patch.object(runner, "RUNS", tmp / "runs"), \
                    mock.patch("m365_cli.main.make_backend", lambda cfg, args: be):
                self.assertEqual(runner.run_job(str(jf)), 0)
            path = tmp / "runs" / "j" / "m365-cli.log"
            self.assertTrue(path.is_file())
            text = path.read_text(encoding="utf-8")
            self.assertEqual(len(lines(text, "INFO", "start")), 1, text)
            self.assertTrue(any("boom của job" in l and re.search(r"E\d{6}-[0-9a-f]{4}", l)
                                for l in lines(text, "ERROR")), text)
            self.assertEqual(set(log_files(paths.user_dir())), before)
            self.assertIsNone(log.current_path())


# ------------------------------------------------------------------------------------------------ P1-P6 (parked items)
class ParkedReplTest(ReplBase):
    def logs_text(self) -> str:
        return read_logs(self.root / "user")

    def test_P1_empty_crashed_session_close_is_logged(self):
        """Phiên bị ngắt mà trống (cửa sổ tắt ngay sau khi mở): lần chạy sau đóng nó lặng lẽ (closed_reason "empty")
        nhưng log ghi lại id của nó (INFO session)."""
        store = self.store()
        info = store.new_session()
        info.pid = H.dead_pid()
        store.save(info)
        rc, _ = self.run_cli(["/exit"], FakeBackend())
        self.assertEqual(rc, 0, self.out)
        self.assertEqual(self.store().load(info.id).closed_reason, "empty")
        self.assertTrue(any(info.id in l and "trống" in l for l in lines(self.logs_text(), "INFO", "session")),
                        self.logs_text())

    def test_P1_backend_close_error_is_logged(self):
        """Trình duyệt không chịu đóng khi thoát: không traceback, mã 0, nhưng log có một dòng WARNING backend nêu lỗi."""
        be = FakeBackend(["ok"])
        be.close = mock.Mock(side_effect=RuntimeError("trình duyệt không chịu đóng"))
        rc, _ = self.run_cli(["câu", "/exit"], be)
        self.assertEqual(rc, 0, self.out)
        self.assertNotIn("Traceback", self.out)
        self.assertTrue(any("trình duyệt không chịu đóng" in l for l in lines(self.logs_text(), "WARNING", "backend")),
                        self.logs_text())

    def test_P2_store_warnings_once_on_console_and_every_time_in_the_log(self):
        """Kho dự án không ghi được (mọi lần ghi đều lỗi): màn hình chỉ cảnh báo một lần bằng câu của spec, log ghi mỗi
        lần (WARNING store); câu "Không ghi được log phiên" của cơ chế cũ không còn."""
        err = PermissionError(13, "Permission denied")
        be = FakeBackend(["trả lời một", "trả lời hai"])
        with mock.patch.object(session, "write_text_lf", side_effect=err), \
                mock.patch.object(session, "write_bytes_atomic", side_effect=err), \
                mock.patch.object(session, "write_text_atomic", side_effect=err), \
                mock.patch.object(session, "_append", side_effect=err):
            rc, _ = self.run_cli(["câu một", "câu hai", "/exit"], be)
        self.assertEqual(rc, 0, self.out)
        self.assertIn("trả lời hai", self.out)
        self.assertEqual(self.out.count("Không ghi được vào kho dự án"), 1, self.out)
        self.assertIn("phiên này tiếp tục nhưng không lưu được lịch sử/bộ nhớ.", self.out)
        self.assertNotIn("Không ghi được log phiên", self.out)
        warned = [l for l in lines(self.logs_text(), "WARNING", "store") if "Không ghi được vào kho dự án" in l]
        self.assertGreaterEqual(len(warned), 3, self.logs_text())

    def test_P2_memory_and_broken_file_notices_reach_the_log(self):
        """MEMORY.md lưu kiểu ANSI và project.json hỏng: mỗi cảnh báo hiện một lần trên màn hình và có trong log
        (WARNING store)."""
        store_dir = self.store_dir()
        store_dir.mkdir(parents=True)
        (store_dir / "MEMORY.md").write_bytes("- [2026-12-01] ghi chú café\n".encode("cp1258"))
        (store_dir / "project.json").write_text("{hỏng", encoding="utf-8")
        rc, _ = self.run_cli(["/memory", "/memory", "/exit"], FakeBackend())
        self.assertEqual(rc, 0, self.out)
        self.assertEqual(self.out.count("MEMORY.md không phải UTF-8 sạch"), 1, self.out)
        self.assertEqual(self.out.count("project.json hỏng"), 1, self.out)
        warned = "\n".join(lines(self.logs_text(), "WARNING", "store"))
        self.assertIn("MEMORY.md không phải UTF-8 sạch", warned)
        self.assertIn("project.json hỏng", warned)

    def test_P3_tasks_command_warns_once_when_tasks_json_cannot_be_set_aside(self):
        """tasks.json hỏng mà không chuyển sang .bak được (đang bị chương trình khác mở): /tasks gọi nhiều lần chỉ cảnh
        báo một lần trong lần chạy."""
        path = self.store_dir() / "tasks.json"
        path.parent.mkdir(parents=True)
        path.write_text("{hỏng", encoding="utf-8")
        real = os.replace

        def replace(src, dst, *a, **kw):
            if Path(src).name == "tasks.json":
                raise PermissionError(13, "file đang mở ở chương trình khác")
            return real(src, dst, *a, **kw)
        with mock.patch.object(tasks_mod.os, "replace", replace):
            rc, _ = self.run_cli(["/tasks", "/tasks", "/tasks", "/exit"], FakeBackend())
        self.assertEqual(rc, 0, self.out)
        self.assertEqual(self.out.count("không giữ được bản cũ"), 1, self.out)


class ParkedStoreTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="m365_p_")).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.work = self.tmp / "work"
        self.work.mkdir()

    def test_P3_tasks_list_warns_once_per_run_and_again_after_it_was_fixed(self):
        """tasks.json hỏng không chuyển sang .bak được: render/items lặp lại (kể cả qua một TaskList khác của cùng file)
        chỉ cảnh báo lần đầu; khi file đã ổn rồi lại hỏng thì cảnh báo lại."""
        path = self.tmp / "store" / "tasks.json"
        path.parent.mkdir()
        path.write_text("{hỏng", encoding="utf-8")
        with mock.patch.object(tasks_mod, "READ_WAIT", 0), \
                mock.patch.object(tasks_mod.os, "replace", side_effect=PermissionError(13, "in use")):
            tl = TaskList(path)
            tl.render()
            self.assertIn("không giữ được bản cũ", tl.take_warning())
            tl.render()
            tl.items()
            self.assertEqual(tl.take_warning(), "")
            other = TaskList(path)
            other.render()
            self.assertEqual(other.take_warning(), "")
            path.unlink()
            self.assertEqual(tl.items(), [])
            path.write_text("{hỏng lần nữa", encoding="utf-8")
            tl.render()
            self.assertIn("không giữ được bản cũ", tl.take_warning())

    def test_P4_remember_after_the_store_was_deleted_warns_once(self):
        """Người dùng xóa kho dự án khi đang chạy rồi remember: kho được tạo lại, dòng được ghi, cảnh báo "đã bị xóa"
        hiện một lần (như các lần ghi phiên) và vào log; kho chưa từng có thì remember không cảnh báo gì."""
        store = SessionStore(self.tmp / "store", self.work)
        with logging_to(self.tmp / "u"):
            store.remember("lần đầu")
            self.assertEqual(store.store_warning(), "")
            shutil.rmtree(store.memory_dir)
            line = store.remember("sau khi xóa")
            warning = store.store_warning()
            self.assertIn("thư mục đã bị xóa khi đang chạy, đã tạo lại", warning)
            self.assertIn(line, store.memory_file.read_text(encoding="utf-8"))
            self.assertTrue((store.memory_dir / "sessions").is_dir())
            shutil.rmtree(store.memory_dir)
            store.remember("lần nữa")
            self.assertEqual(store.store_warning(), "")                    # once per run
            text = read_logs(self.tmp / "u")
        self.assertEqual(len([l for l in lines(text, "WARNING", "store") if "đã bị xóa" in l]), 2, text)

    def test_P5_one_notice_per_broken_file_per_run(self):
        """project.json hỏng mà không giữ được bản cũ (ổ đầy): ensure() gặp lại nó nhiều lần (cả qua một SessionStore
        khác) nhưng chỉ có một thông báo cho file đó; hỏng lại với nội dung khác thì bản cũ vẫn được giữ (.bak2) và
        log ghi lại, không thêm thông báo; một file hỏng khác có thông báo riêng."""
        store = SessionStore(self.tmp / "store", self.work)
        store.ensure()
        pj = store.memory_dir / "project.json"
        pj.write_text("{hỏng một", encoding="utf-8")
        err = OSError(28, "No space left on device")
        with logging_to(self.tmp / "u"):
            with mock.patch.object(session, "write_bytes_atomic", side_effect=err), \
                    mock.patch.object(session, "write_text_lf", side_effect=err):
                for _ in range(3):
                    store.ensure()
                SessionStore(store.memory_dir, self.work).ensure()
            notes = store.take_notices()
            self.assertEqual(len([n for n in notes if n.startswith("project.json")]), 1, notes)
            with mock.patch.object(session, "write_text_lf", side_effect=err):
                store.ensure()                                              # now backed up: project.json.bak
                pj.write_text("{hỏng hai, khác", encoding="utf-8")
                store.ensure()                                              # different bytes: project.json.bak2
            self.assertEqual(pj.with_name("project.json.bak").read_text(encoding="utf-8"), "{hỏng một")
            self.assertEqual(pj.with_name("project.json.bak2").read_text(encoding="utf-8"), "{hỏng hai, khác")
            self.assertEqual(store.take_notices(), [])
            info = store.new_session()
            (info.dir / "session.json").write_text("{cụt", encoding="utf-8")
            store.claim(info)
            self.assertEqual(len([n for n in store.take_notices() if n.startswith("session.json")]), 1)
            text = read_logs(self.tmp / "u")
        warned = "\n".join(lines(text, "WARNING", "store"))
        self.assertIn("project.json.bak2", warned)
        self.assertIn("session.json hỏng", warned)

    def test_P6_quota_switch_line_has_no_double_period(self):
        """Hết lượt model rồi chuyển sang model khác: dòng trạng thái "Model đã hết lượt: … tomorrow. Chuyển sang …"
        không có hai dấu chấm liền nhau (dấu câu cuối của thông báo được bỏ trước khi nối)."""
        notice = "Model đã hết lượt: GPT-5 will be available again on Monday."
        for switch, auto in ((None, False), ("Sonnet 5.5", False), (None, True)):
            with self.subTest(switch=switch, auto=auto):
                err = ModelLimitError(notice)
                err.auto_switched = auto
                ui = Rec()
                ag = Agent(Stub([err, "xong"], switch=switch), Workspace(str(self.work), shell="bash"), ui=ui,
                           retry_wait=0)
                self.assertEqual(ag.ask("làm đi"), "xong")
                (line,) = [l for l in ui.lines if l.startswith("Model đã hết lượt")]
                self.assertNotIn("..", line)
                self.assertTrue(line.startswith("Model đã hết lượt: GPT-5 will be available again on Monday. "), line)


class ParkedRefusalTest(LogCase):
    def test_P1_instance_lock_refusal_is_logged_with_holder(self):
        """m365-cli thứ hai trên cùng Edge profile bị từ chối (mã 2): log của nó có dòng WARNING session nêu ai đang
        giữ profile (pid, thư mục)."""
        profile = self.tmp / "profile"
        lock = paths.InstanceLock(profile)
        self.assertIsNone(lock.acquire(cwd=self.tmp / "cửa sổ kia"))
        self.addCleanup(lock.release)
        rc, out = self.run_p(config=dict(CONFIG, profile_dir=str(profile)))
        self.assertEqual(rc, 2, out)
        warned = lines(read_logs(self.home), "WARNING", "session")
        self.assertTrue(any(f"pid {os.getpid()}" in l and "cửa sổ kia" in l for l in warned), read_logs(self.home))


class EdgeCloseLogTest(unittest.TestCase):
    def test_P1_edge_close_errors_are_logged(self):
        """EdgeBackend.close nuốt lỗi khi đóng trình duyệt (để thoát gọn) nhưng ghi chúng vào log (WARNING backend)."""
        from m365_cli.backends.edge import EdgeBackend
        with tempfile.TemporaryDirectory() as tmp:
            b = EdgeBackend("http://127.0.0.1:9/", str(Path(tmp) / "p"), True, "", _sel={})
            b.ctx, b._pw = mock.Mock(), mock.Mock()
            b.ctx.close.side_effect = RuntimeError("context không đóng được")
            b._pw.stop.side_effect = RuntimeError("playwright không dừng được")
            with logging_to(tmp):
                b.close()
                text = read_logs(tmp)
        warned = "\n".join(lines(text, "WARNING", "backend"))
        self.assertIn("context không đóng được", warned)
        self.assertIn("playwright không dừng được", warned)


# ------------------------------------------------------------------------------------------------ fix round 1 (review I1, I2)
class PrivacyFixTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="m365_priv_")).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, True)

    @staticmethod
    def zipped_logs(zp, include=False) -> str:
        with zipfile.ZipFile(zp) as z:
            return "".join(z.read(n).decode("utf-8") for n in z.namelist() if n.startswith("logs/"))

    def test_I1_odd_line_breaks_in_debug_text_never_reach_the_default_zip(self):
        """Mức DEBUG, yêu cầu chứa \\r, U+2028, \\x0b, \\x85: bản ghi vẫn là một dòng trong file log; gói báo lỗi mặc định
        không có mẩu nào của nó, còn dòng INFO sau đó và traceback của dòng ERROR vẫn nguyên; --chat thì giữ cả."""
        user = self.tmp / "u"
        secret = "BÍ MẬT-A\rBÍ MẬT-B\u2028BÍ MẬT-C\x0bBÍ MẬT-D\x85BÍ MẬT-E\u2029BÍ MẬT-F\x1cBÍ MẬT-G"
        with logging_to(user, "DEBUG") as path:
            log.get("agent").debug(f"yêu cầu (300 ký tự đầu): {secret}")
            log.get("agent").info("dòng sau đó")
            try:
                raise RuntimeError("hỏng thử\rdòng hai")
            except RuntimeError as ex:
                code = log.report("backend", "lỗi thử", ex)
            raw = path.read_text(encoding="utf-8")
            heads = [l for l in raw.splitlines() if LINE_RE.match(l)]
            self.assertEqual(len([l for l in heads if " DEBUG " in l]), 1)
            self.assertTrue(all(not ("BÍ MẬT" in l and not LINE_RE.match(l)) for l in raw.splitlines()), raw)
            zp, summary = bugreport.make(user, None)
            text = self.zipped_logs(zp)
            self.assertNotIn("BÍ MẬT", text)
            self.assertIn("dòng sau đó", text)
            self.assertIn("Traceback (most recent call last)", text)
            self.assertIn("RuntimeError: hỏng thử", text)
            self.assertIn(code, summary)
            zp2, _ = bugreport.make(user, None, include_chat=True, out=self.tmp / "chat.zip")
            self.assertIn("BÍ MẬT-G", self.zipped_logs(zp2))

    def test_I1_old_raw_breaks_and_a_cut_file_are_dropped_with_their_record(self):
        """Log cũ có ký tự xuống dòng lạ ngay trong dòng DEBUG, và log quá lớn bị cắt giữa một bản ghi DEBUG: phần nối
        tiếp không bắt đầu một bản ghi đi cùng bản ghi DEBUG của nó, không lọt vào gói; traceback của ERROR vẫn giữ."""
        folder = self.tmp / "u" / "logs"
        folder.mkdir(parents=True)
        p = folder / "m365-cli-20261208-101500-1.log"
        p.write_text("10:15:00.000 INFO    start   [-] bắt đầu\n"
                     "10:15:01.000 DEBUG   agent   [s] yêu cầu: đầu\rBÍ MẬT-1\x0cBÍ MẬT-2\n"
                     "BÍ MẬT-3 (mẩu bị cắt rời)\n"
                     "10:15:02.000 ERROR   backend [s] E101502-abcd lỗi\n"
                     "Traceback (most recent call last):\n"
                     "RuntimeError: x\n"
                     "10:15:03.000 INFO    agent   [s] sau\n", encoding="utf-8")
        text, dropped = bugreport._read_log(p, False)
        self.assertNotIn("BÍ MẬT", text)
        self.assertIn("RuntimeError: x", text)
        self.assertIn("sau", text)
        self.assertEqual(dropped, 2)
        q = folder / "m365-cli-20261208-101600-1.log"
        q.write_text("10:16:00.000 DEBUG   agent   [s] nhận: " + "BÍ MẬT-4 " * 50 + "\n"
                     "10:16:01.000 INFO    agent   [s] lượt 1\n", encoding="utf-8")
        with mock.patch.object(bugreport, "LOG_BYTES", 120):               # the cut lands inside the DEBUG record
            text, _ = bugreport._read_log(q, False)
        self.assertNotIn("BÍ MẬT", text)
        self.assertIn("lượt 1", text)

    def test_I2_only_quota_or_throttle_notices_are_logged_as_text(self):
        """Thẻ thông báo của Copilot: chỉ thông báo hết lượt / giới hạn tần suất (chữ giao diện của Copilot) được ghi
        nguyên văn ở INFO; thẻ có [[TOOL, dài hơn 600 ký tự hay không khớp mẫu nào có thể là câu trả lời: chỉ ghi độ dài."""
        from m365_cli.backends.edge import EdgeBackend
        b = EdgeBackend("http://127.0.0.1:9/", str(self.tmp / "p"), True, "",
                        _sel={"limit_patterns": ["used your available priority access"]})
        replies = ["[[TOOL read_file]]\npath: BÍ MẬT-1.c\n[[END]]", "BÍ MẬT-2 " * 80, "Câu trả lời ngắn BÍ MẬT-3"]
        with logging_to(self.tmp / "u"):
            for r in replies:
                self.assertEqual(b._notice_reply(r), r)
            self.assertEqual(b._notice_reply("Too many requests right now, please try again later."),
                             "Too many requests right now, please try again later.")
            with self.assertRaises(ModelLimitError):
                b._notice_reply("You've used your available priority access to the Opus model for today.")
            text = read_logs(self.tmp / "u")
        self.assertNotIn("BÍ MẬT", text)
        for r in replies:
            self.assertIn(f"{len(r)} ký tự", text)
        self.assertIn("Too many requests right now", text)
        self.assertIn("priority access to the Opus model", text)


# ------------------------------------------------------------------------------------------------ Task 7 minors
class LogMinorsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="m365_t7_")).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def test_M1_unencodable_text_in_one_record_does_not_turn_the_log_off(self):
        """Một bản ghi có ký tự không mã hóa được (surrogate lẻ trong đường dẫn Windows): ghi dưới dạng \\udcff, các dòng
        sau vẫn được ghi, không cảnh báo 'không ghi được'."""
        buf = io.StringIO()
        with redirect_stdout(buf):
            path = log.setup(self.tmp / "u")
        try:
            log.get("agent").info("đường dẫn xấu: C:\\\udcff\udc80.txt")
            log.get("agent").info("dòng sau đó")
            self.assertIsNotNone(log.current_path())
        finally:
            log.close()
        text = path.read_text(encoding="utf-8")
        self.assertIn("\\udcff", text)
        self.assertIn("dòng sau đó", text)
        self.assertNotIn(log.LOG_OFF, buf.getvalue())

    def test_M1_only_the_failing_record_is_dropped(self):
        """Một lỗi mã hóa còn sót (UnicodeError khi ghi) chỉ bỏ bản ghi đó, không tắt file log."""
        buf = io.StringIO()
        with redirect_stdout(buf):
            path = log.setup(self.tmp / "u")
        try:
            try:
                raise UnicodeEncodeError("utf-8", "x", 0, 1, "lỗi thử")
            except UnicodeEncodeError:
                log._handler.handleError(logging_record())
            self.assertIsNotNone(log.current_path())
            log.get("agent").info("vẫn ghi")
        finally:
            log.close()
        self.assertIn("vẫn ghi", path.read_text(encoding="utf-8"))
        self.assertNotIn(log.LOG_OFF, buf.getvalue())

    def test_M5_user_pass_in_urls_is_masked(self):
        """Giá trị cấu hình có ://user:pass@ (proxy, URL trong danh sách): dòng start và about.txt ghi ://user:***@; mật
        khẩu thật không ở đâu trong log hay gói báo lỗi."""
        cfg = {"proxy": "http://bob:s3cret-9@proxy.local:8080", "mirrors": ["https://al:pw-77@h/x", "https://h/y"],
               "copilot_url": "https://m365.cloud.microsoft/chat"}
        with logging_to(self.tmp / "u"):
            log.started(cfg)
            text = read_logs(self.tmp / "u")
        self.assertIn("http://bob:***@proxy.local:8080", text)
        self.assertIn("https://al:***@h/x", text)
        self.assertIn("https://m365.cloud.microsoft/chat", text)
        zp, _ = bugreport.make(self.tmp / "u", None, cfg=cfg)
        with zipfile.ZipFile(zp) as z:
            blob = "".join(z.read(n).decode("utf-8") for n in z.namelist())
        for secret in ("s3cret-9", "pw-77"):
            self.assertNotIn(secret, text + blob)
        self.assertIn("http://bob:***@proxy.local:8080", blob)

    def test_M4_error_reply_text_is_not_logged_only_pattern_and_length(self):
        """Câu trả lời ngắn khớp mẫu lỗi (có thể là câu trả lời thật): INFO/WARNING và thông báo lỗi chỉ ghi mẫu khớp và
        độ dài, không ghi chữ của câu trả lời."""
        be = ScriptedBackend(["Something went wrong BÍ MẬT-1", "Something went wrong BÍ MẬT-2"])
        agent = Agent(be, Workspace(str(self.tmp), shell="bash"), Rec(), retry_wait=0)
        with logging_to(self.tmp / "u"):
            with self.assertRaises(BackendError) as cm:
                agent.ask("xin chào")
            text = read_logs(self.tmp / "u")
        self.assertIn("Copilot báo lỗi: Something went wrong BÍ MẬT-2", str(cm.exception))   # the screen keeps the words
        self.assertNotIn("BÍ MẬT", text)
        self.assertIn("something went wrong", text.lower())
        self.assertIn("29 ký tự", text)
        with logging_to(self.tmp / "u2"):                   # the console line, the ERROR line and its traceback
            shown = log.error_line("backend", f"Lỗi Copilot: {cm.exception}", cm.exception)
            logged = read_logs(self.tmp / "u2")
        self.assertIn("BÍ MẬT-2", shown)
        self.assertNotIn("BÍ MẬT", logged)
        self.assertIn("BackendError", logged)
        self.assertIn("29 ký tự", logged)

    def zip_text(self, user):
        zp, _ = bugreport.make(user, None)
        with zipfile.ZipFile(zp) as z:
            return "".join(z.read(n).decode("utf-8") for n in z.namelist())

    def test_M4_compact_failure_does_not_log_the_reply_words(self):
        """compact() gặp câu trả lời trông như lỗi khi nhờ tóm tắt (BackendError mang chữ của Copilot): dòng WARNING
        'không tóm tắt được' chỉ có mẫu khớp và độ dài; chữ đó không ở log lẫn gói báo lỗi mặc định."""
        be = ScriptedBackend(["Something went wrong BÍ MẬT-C", "Something went wrong BÍ MẬT-C"])
        agent = Agent(be, Workspace(str(self.tmp), shell="bash"), Rec(), retry_wait=0)
        agent.started = True
        with logging_to(self.tmp / "u"):
            agent.compact()
            text = read_logs(self.tmp / "u")
        self.assertIn("không tóm tắt được", text)
        self.assertNotIn("BÍ MẬT", text)
        self.assertNotIn("BÍ MẬT", self.zip_text(self.tmp / "u"))

    def test_M4_unexpected_uses_log_text(self):
        """log.unexpected với BackendError mang chữ của Copilot: dòng ERROR, traceback và gói mặc định không có chữ đó;
        exc_text là chỗ duy nhất quyết định."""
        ex = BackendError("Copilot báo lỗi: BÍ MẬT-U", log_text="Copilot báo lỗi (mẫu \"x\", 9 ký tự)")
        self.assertEqual(log.exc_text(ex), "Copilot báo lỗi (mẫu \"x\", 9 ký tự)")
        self.assertEqual(log.exc_text(ValueError("trơn")), "trơn")
        with logging_to(self.tmp / "u"):
            try:
                raise ex
            except BackendError as caught:
                shown = log.unexpected(caught)
            text = read_logs(self.tmp / "u")
        self.assertNotIn("BÍ MẬT", shown)
        self.assertNotIn("BÍ MẬT", text)
        self.assertIn("9 ký tự", text)
        self.assertNotIn("BÍ MẬT", self.zip_text(self.tmp / "u"))

    def test_M4_page_text_is_not_logged_above_debug(self):
        """edge._page_problem: chữ hiển thị trên trang (h1/h2, cảnh báo) chỉ ghi độ dài ở WARNING; chữ chỉ có ở DEBUG."""
        from m365_cli.backends.edge import EdgeBackend
        b = EdgeBackend("http://127.0.0.1:9/", str(self.tmp / "p"), True, "", _sel={})
        b.page = mock.Mock(url="https://m365.cloud.microsoft/chat")
        b.page.evaluate.return_value = "Tiêu đề | BÍ MẬT-TRANG"
        with logging_to(self.tmp / "u", "INFO"):
            b._page_problem("không thấy ô nhập")
            info_text = read_logs(self.tmp / "u")
        self.assertNotIn("BÍ MẬT", info_text)
        self.assertIn("22 ký tự", info_text)
        shutil.rmtree(self.tmp / "u")
        with logging_to(self.tmp / "u", "DEBUG"):
            b._page_problem("không thấy ô nhập")
            self.assertIn("BÍ MẬT-TRANG", read_logs(self.tmp / "u"))

    def test_M8_default_zip_drops_debug_and_chat_zip_keeps_it(self):
        """Gói mặc định không có dòng DEBUG nào (nói đã bỏ bao nhiêu dòng); --chat giữ nguyên văn DEBUG."""
        user = self.tmp / "u"
        with logging_to(user, "DEBUG"):
            log.get("agent").debug("yêu cầu (300 ký tự đầu): BÍ MẬT-DEBUG")
            log.get("agent").info("dòng INFO")
        zp, _ = bugreport.make(user, None)
        with zipfile.ZipFile(zp) as z:
            blob = "".join(z.read(n).decode("utf-8") for n in z.namelist())
        self.assertNotIn("BÍ MẬT-DEBUG", blob)
        self.assertIn("dòng INFO", blob)
        self.assertIn("đã bỏ 1 dòng DEBUG", blob)
        zp2, _ = bugreport.make(user, None, include_chat=True, out=self.tmp / "chat.zip")
        with zipfile.ZipFile(zp2) as z:
            self.assertIn("BÍ MẬT-DEBUG", "".join(z.read(n).decode("utf-8") for n in z.namelist() if n.startswith("logs/")))

    def test_M8_second_setup_in_one_process_does_not_duplicate_lines(self):
        """log.setup hai lần trong một tiến trình: mỗi dòng chỉ vào file hiện tại, đúng một lần; file cũ không nhận thêm."""
        buf = io.StringIO()
        with redirect_stdout(buf):
            first = log.setup(self.tmp / "u1")
            second = log.setup(self.tmp / "u2")
        try:
            log.get("agent").info("một dòng duy nhất")
        finally:
            log.close()
        self.assertEqual(second.read_text(encoding="utf-8").count("một dòng duy nhất"), 1)
        self.assertNotIn("một dòng duy nhất", first.read_text(encoding="utf-8"))

    def test_M8_keyboard_interrupt_through_the_command_wrapper_is_a_clean_cancel(self):
        """Ctrl+C mà lệnh không tự xử lý (những giây đầu khởi động): log.run không biến nó thành 'Lỗi không mong
        muốn' hay traceback: một dòng 'Đã hủy khi đang khởi động', mã 130; file log vẫn được đóng."""
        def body():
            raise KeyboardInterrupt
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = log.run(self.tmp / "u", body)
        self.assertEqual(rc, 130)
        self.assertIn(log.START_CANCELLED, buf.getvalue())
        self.assertNotIn("Lỗi không mong muốn", buf.getvalue())
        self.assertNotIn("Traceback", buf.getvalue())
        self.assertIsNone(log.current_path())

    def test_L_last_record_debug_keeps_the_final_newline_and_the_count(self):
        """Log mà bản ghi cuối là DEBUG: bản giữ lại vẫn kết thúc bằng xuống dòng và số dòng DEBUG bỏ đi đúng (không
        thừa một dòng rỗng cuối)."""
        p = self.tmp / "m365-cli-20261208-101500-1.log"
        p.write_bytes("10:15:00.000 INFO    start   [-] bắt đầu\n10:15:01.000 DEBUG   agent   [s] BÍ MẬT\n".encode())
        text, dropped = bugreport._read_log(p, False)
        self.assertEqual((text, dropped), ("10:15:00.000 INFO    start   [-] bắt đầu\n", 1))
        q = self.tmp / "m365-cli-20261208-101600-1.log"
        q.write_bytes("10:16:00.000 INFO    start   [-] a\n10:16:01.000 INFO    agent   [s] b".encode())
        self.assertEqual(bugreport._read_log(q, False), ("10:16:00.000 INFO    start   [-] a\n10:16:01.000 INFO    agent   [s] b", 0))
        w = self.tmp / "m365-cli-20261208-101700-1.log"      # written on Windows (text mode): CRLF kept as it is
        w.write_bytes("10:17:00.000 INFO    start   [-] a\r\n10:17:01.000 DEBUG   agent   [s] BÍ MẬT\r\n".encode())
        self.assertEqual(bugreport._read_log(w, False), ("10:17:00.000 INFO    start   [-] a\r\n", 1))


def logging_record():
    return logging.LogRecord("m365.agent", logging.INFO, __file__, 1, "x", None, None)


class MinorsReplTest(ReplBase):
    def test_M2_bugreport_failure_line_has_a_code(self):
        """m365-cli bugreport không ghi được file zip: dòng lỗi có (mã E…) để người dùng còn đọc cho người khác."""
        blocker = self.root / "la-mot-file"
        blocker.write_text("x", encoding="utf-8")
        buf = io.StringIO()
        with mock.patch.object(paths, "user_dir", lambda: self.root / "user"), redirect_stdout(buf):
            rc = cli_main.main(["bugreport", "--out", str(blocker / "x.zip"), "--config", str(self.root / "none.json")])
        self.assertEqual(rc, 1, buf.getvalue())
        self.assertRegex(buf.getvalue(), r"không tạo được gói báo lỗi .*\(mã E\d{6}-[0-9a-f]{4}\)")

    def test_M3_broken_config_json_names_the_file(self):
        """config.json hỏng (JSON sai): một dòng có mã nêu đường dẫn file ('config.json hỏng: <path>'), mã thoát 1, không
        phải 'Lỗi không mong muốn … JSONDecodeError', không traceback."""
        bad = self.root / "config.json"
        bad.write_text("{ không phải json", encoding="utf-8")
        buf = io.StringIO()
        with mock.patch.object(paths, "user_dir", lambda: self.root / "user"), redirect_stdout(buf):
            rc = cli_main.main(["-C", str(self.work), "--config", str(bad), "-p", "x"])
        out = buf.getvalue()
        self.assertEqual(rc, 1, out)
        self.assertIn(f"config.json hỏng: {bad}", out)
        self.assertRegex(out, r"\(mã E\d{6}-[0-9a-f]{4}\)")
        self.assertNotIn("Lỗi không mong muốn", out)
        self.assertNotIn("Traceback", out)

    def test_M7_cd_failing_after_close_reopens_the_old_project(self):
        """/cd mà open_project / make_agent ném lỗi sau khi phiên cũ đã đóng: báo lỗi có mã, quay lại dự án cũ với phiên
        mới (không dùng tiếp một phiên đã CLOSED); yêu cầu sau đó vẫn chạy trong dự án cũ."""
        other = self.root / "other"
        other.mkdir()
        be = FakeBackend(["trả lời"])
        real = cli_main.SessionRepl.make_agent
        calls = []

        def flaky(self_):
            calls.append(1)
            if len(calls) == 2:
                raise RuntimeError("make_agent hỏng")
            return real(self_)
        with mock.patch.object(cli_main.SessionRepl, "make_agent", flaky):
            rc, _ = self.run_cli([f"/cd {other}", "câu hỏi", "/project"], be)
        self.assertEqual(rc, 0, self.out)
        self.assertRegex(self.out, r"make_agent hỏng.*\(mã E\d{6}-[0-9a-f]{4}\)")
        self.assertIn(f"Quay lại {self.work} với một phiên mới", self.out)
        self.assertIn(f"Dự án: {self.work}", self.out)
        self.assertNotIn("Lỗi không mong muốn", self.out)
        self.assertEqual(len(be.sent), 1)
        infos = sorted(self.sessions(), key=lambda i: i.id)
        self.assertEqual(sorted((i.status, i.requests) for i in infos), [("closed", 0), ("closed", 1)])
        self.assertFalse(self.store_dir(other).exists() and self.sessions(other))

    def test_M7_cd_failing_and_reopen_failing_exits_cleanly(self):
        """/cd lỗi rồi mở lại dự án cũ cũng lỗi: một dòng có mã, thoát gọn (mã 1), không tiếp tục dùng phiên đã đóng."""
        other = self.root / "other"
        other.mkdir()
        be = FakeBackend(["trả lời"])
        real = cli_main.SessionRepl.make_agent
        calls = []

        def flaky(self_):
            calls.append(1)
            if len(calls) == 2:
                raise RuntimeError("make_agent hỏng")
            return real(self_)
        real_new, news = cli_main.SessionRepl.start_new_session, []

        def new_session(self_):
            news.append(1)
            if len(news) == 2:
                raise RuntimeError("mở lại hỏng")
            return real_new(self_)
        with mock.patch.object(cli_main.SessionRepl, "make_agent", flaky), \
                mock.patch.object(cli_main.SessionRepl, "start_new_session", new_session):
            rc, _ = self.run_cli([f"/cd {other}", "câu hỏi"], be)
        self.assertEqual(rc, 1, self.out)
        self.assertRegex(self.out, r"mở lại hỏng.*\(mã E\d{6}-[0-9a-f]{4}\)")
        self.assertEqual(be.sent, [])
        self.assertNotIn("Traceback", self.out)

    def test_M8_keyboard_interrupt_in_a_command_ends_the_session_cleanly(self):
        """Ctrl+C ném ra từ một lệnh (handle): đi xuyên qua vòng bảo vệ lỗi bất ngờ, không thành 'Lỗi không mong muốn';
        phiên được đóng bình thường."""
        with mock.patch.object(cli_main.SessionRepl, "handle", side_effect=KeyboardInterrupt):
            rc, _ = self.run_cli(["/gì đó"], FakeBackend(["x"]))
        self.assertEqual(rc, 0, self.out)
        self.assertNotIn("Lỗi không mong muốn", self.out)
        self.assertEqual([i.status for i in self.sessions()], ["closed"])


# ------------------------------------------------------------------------------------------------ final review
class FinalReviewLogTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="m365_fr_")).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def zip_text(self, user):
        zp, _ = bugreport.make(user, None)
        with zipfile.ZipFile(zp) as z:
            return "".join(z.read(n).decode("utf-8") for n in z.namelist())

    def test_I2_subagent_error_words_never_reach_the_log(self):
        """Subagent gặp câu trả lời trông như lỗi (BackendError mang chữ của Copilot): Copilot (tab cha) vẫn thấy chữ
        đó, nhưng dòng log của công cụ agent và gói báo lỗi mặc định thì không (chỉ mẫu khớp và độ dài)."""
        from tests.test_subagent import Child, Parent, call
        child = Child(["Something went wrong BÍ MẬT-S", "Something went wrong BÍ MẬT-S"])
        parent = Parent([call(), "xong"], [child])
        agent = Agent(parent, Workspace(str(self.tmp)), Rec(), retry_wait=0)
        with logging_to(self.tmp / "u"):
            agent.ask("làm đi")
            text = read_logs(self.tmp / "u")
        self.assertIn("BÍ MẬT-S", parent.sent[1])                       # Copilot is told what went wrong
        tool_lines = lines(text, area="tool")
        self.assertTrue(any("agent: lỗi" in ln and "subagent lỗi" in ln for ln in tool_lines), text)
        self.assertIn("ký tự", "\n".join(tool_lines))
        self.assertNotIn("BÍ MẬT", text)
        self.assertNotIn("BÍ MẬT", self.zip_text(self.tmp / "u"))

    def test_I2_failed_tool_logs_only_the_programs_own_error_text(self):
        """Công cụ thất bại vì ToolError: dòng log có lời báo lỗi của chương trình (như trước)."""
        be = ScriptedBackend(["[[TOOL read_file]]\npath: khong-co.txt\n[[END]]", "xong"])
        agent = Agent(be, Workspace(str(self.tmp)), Rec(), retry_wait=0)
        with logging_to(self.tmp / "u"):
            agent.ask("đọc")
            text = read_logs(self.tmp / "u")
        self.assertTrue(any("read_file: lỗi" in ln and "lỗi: " in ln and "khong-co.txt" in ln
                            for ln in lines(text, area="tool")), text)

    def test_M3_long_command_is_logged_cut_with_its_length(self):
        """Lệnh dài (heredoc, Set-Content -Value "...", git commit -m "..."): INFO chỉ ghi 200 ký tự đầu và độ dài."""
        command = "echo " + "NOI-DUNG " * 60 + "DUOI-LENH-BI-MAT"
        be = ScriptedBackend([f"[[TOOL run_command]]\ncommand: {command}\n[[END]]", "xong"])
        agent = Agent(be, Workspace(str(self.tmp), shell="cmd" if os.name == "nt" else "bash"), Rec(), retry_wait=0)
        with logging_to(self.tmp / "u"):
            agent.ask("chạy")
            text = read_logs(self.tmp / "u")
        line = next(ln for ln in lines(text, area="tool") if "run_command" in ln)
        self.assertIn(f"({len(command)} ký tự)", line)
        self.assertIn("echo NOI-DUNG", line)
        self.assertNotIn("DUOI-LENH-BI-MAT", text)
        self.assertEqual(cli_agent.log_command("git status"), "git status")

    def test_M10_empty_exception_text_gives_a_reason_and_an_intact_log_line(self):
        """Ngoại lệ có log_text mà str() rỗng: dòng log không bị chèn log_text vào giữa mọi ký tự; lời báo lỗi trên
        màn hình có lý do (tên lớp ngoại lệ), không bỏ trống."""
        ex = BackendError("", log_text="AN-TOAN")
        self.assertEqual(log.why(ex), "BackendError")
        self.assertEqual(log.why(ValueError("trơn")), "trơn")
        self.assertEqual(log.exc_text(ValueError()), "ValueError")
        with logging_to(self.tmp / "u"):
            shown = log.error_line("backend", f"Lỗi Copilot: {log.why(ex)}", ex)
            text = read_logs(self.tmp / "u")
        self.assertTrue(shown.startswith("Lỗi Copilot: BackendError (mã E"), shown)
        error = lines(text, level="ERROR")
        self.assertEqual(len(error), 1, text)
        self.assertIn("Lỗi Copilot: BackendError", error[0])
        self.assertNotIn("AN-TOANL", text)

    def test_M1_ctrl_c_while_the_start_line_is_written_exits_130(self):
        """Ctrl+C trong những giây đầu (log.started tính build id, thông báo profile cũ...): 'Đã hủy khi đang khởi
        động', mã 130, không traceback."""
        work = self.tmp / "w"
        work.mkdir()
        cfg = self.tmp / "config.json"
        cfg.write_text("{}", encoding="utf-8")
        buf = io.StringIO()
        with mock.patch.object(cli_main.log, "started", side_effect=KeyboardInterrupt), redirect_stdout(buf):
            rc = cli_main.main(["-C", str(work), "--config", str(cfg)])
        self.assertEqual(rc, 130)
        self.assertIn(log.START_CANCELLED, buf.getvalue())
        self.assertNotIn("Traceback", buf.getvalue())


class FinalReviewReplTest(ReplBase):
    def test_M2_tasks_on_a_store_that_cannot_be_written_is_the_store_warning(self):
        """/tasks khi file khóa của tasks.json không tạo được (kho chỉ đọc): cảnh báo kho, không phải 'Lỗi không mong
        muốn ... bugreport'; phiên vẫn chạy."""
        def boom(*a, **kw):
            raise PermissionError(13, "Permission denied")
        with mock.patch.object(TaskList, "render", boom):
            rc, _ = self.run_cli(["/tasks", "/exit"], FakeBackend())
        self.assertEqual(rc, 0, self.out)
        self.assertIn(session.STORE_FAILED, self.out)
        self.assertIn("danh sách việc", self.out)
        self.assertNotIn("Lỗi không mong muốn", self.out)
        self.assertNotIn("bugreport", self.out)


if __name__ == "__main__":
    unittest.main()
