"""Round 4 E2E fixes: mangled replies, guard usability, environment facts, read-only reference roots."""
try:  # M365_HOME -> temp dir, before any m365_cli import (dotted and discover runs)
    from tests import _isolate  # noqa: F401
except ImportError:
    import _isolate  # noqa: F401
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from m365_cli import runner
from m365_cli.agent import Agent
from m365_cli.protocol import (FORMAT_REMINDER, MANGLED_REMINDER, SYSTEM_PROMPT, looks_mangled, parse_reply)
from m365_cli.runner import GUARD_HINT, UnattendedUI, check_command
from m365_cli.tools import ToolError, Workspace

F3 = "`" * 3

MANGLED = [
    "M" + "`" * 4 + "text\n\n\\[TOOL write\\_file]] path: src/BSWs/Core/sms\\_logic.h \\[\\[CONTENT]] \\#ifndef SMS\\_LOGIC\\_H "
    "\\#define SMS\\_LOGIC\\_H \\#include \\<stdint.h> \\[\\[END]]",
    "T" + F3 + "text \\[TOOL write\\_file]] path: a.c \\[\\[CONTENT]] int x; \\[\\[END]] " + F3,
    "Th" + F3 + "text [[TOOL write_file]] path: a.c [[CONTENT]] int x; [[END]] " + F3,
    "Unit " + F3 + "text\n[[TOOL write_file]] path: a.c [[CONTENT]] \\#include \\<a.h> [[END]]\n" + F3,
    "Xong. [[TOOL edit_file]]\npath: a.c\n\\[\\[OLD]]\na\n\\[\\[NEW]]\nb\n[[END]]",
]
GOOD_WRITE = "[[TOOL write_file]]\npath: a.txt\n[[CONTENT]]\nxin chào\n[[END]]"


class LooksMangled(unittest.TestCase):
    def test_real_samples(self):
        for s in MANGLED:
            self.assertTrue(looks_mangled(s), s[:60])

    def test_normal_replies(self):
        multi = (F3 + "\n[[TOOL read_file]]\npath: a.c\n[[END]]\n" + F3 + "\n\n" + F3 +
                 "\n[[TOOL write_file]]\npath: b.c\n[[CONTENT]]\nint x;\n[[END]]\n" + F3)
        self.assertFalse(looks_mangled(multi))
        self.assertFalse(looks_mangled("Xong, đã sửa file."))
        self.assertFalse(looks_mangled("  [[TOOL read_file]]\npath: a\n  [[END]]"))

    def test_inline_code_mention_ok(self):
        self.assertFalse(looks_mangled("Hãy dùng `[[TOOL read_file]]` để đọc, kết thúc bằng `[[END]]`."))

    def test_prose_mention_without_end(self):
        self.assertFalse(looks_mangled("Tôi dùng [[TOOL read_file]] để đọc file."))

    def test_mid_line_marker(self):
        self.assertTrue(looks_mangled("Sure [[TOOL read_file]]\npath: a\n[[END]]"))
        self.assertTrue(looks_mangled("path: a\nxong [[END]]"))


class Scripted:
    max_message_chars = 15000
    current_model = "Fake"

    def __init__(self, replies):
        self.replies = list(replies)
        self.sent = []

    def new_chat(self): pass
    def start(self): pass
    def close(self): pass

    def send(self, text, progress=None):
        self.sent.append(text)
        return self.replies.pop(0)


class AgentMangled(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def agent(self, replies, **kw):
        be = Scripted(replies)
        return be, Agent(be, Workspace(str(self.root), shell="bash"), **kw)

    def test_mangled_then_good(self):
        be, ag = self.agent([MANGLED[0], GOOD_WRITE, "Xong."])
        self.assertEqual(ag.ask("viết file"), "Xong.")
        self.assertEqual(be.sent[1], MANGLED_REMINDER)
        self.assertEqual((self.root / "a.txt").read_text(encoding="utf-8").strip(), "xin chào")
        self.assertEqual(ag.stats[-1].format_errors, 1)

    def test_three_mangled_stops(self):
        be, ag = self.agent([MANGLED[0], MANGLED[1], MANGLED[2], "never"])
        ag.ask("viết file")
        self.assertEqual(len(be.sent), 3)
        self.assertEqual(be.replies, ["never"])
        self.assertEqual(ag.stats[-1].format_errors, 2)
        self.assertTrue(ag.stats[-1].finished)


class Prompts(unittest.TestCase):
    def test_fences(self):
        self.assertIn("~~~", SYSTEM_PROMPT)
        self.assertIn("~~~", FORMAT_REMINDER)
        self.assertIn("ĐẦU DÒNG", SYSTEM_PROMPT)
        self.assertNotIn("4 dấu backtick", SYSTEM_PROMPT)
        self.assertNotIn("4 dấu backtick", FORMAT_REMINDER)
        self.assertNotIn("````", FORMAT_REMINDER)
        self.assertNotIn("````", SYSTEM_PROMPT.replace("Không dùng ````.", ""))
        self.assertIn("~~~", MANGLED_REMINDER)

    def test_content_ending_in_tilde_block_kept(self):
        reply = F3 + "\n[[TOOL write_file]]\npath: a.md\n[[CONTENT]]\n# T\n~~~c\nx\n~~~\n[[END]]\n" + F3
        r = parse_reply(reply)
        self.assertEqual(r.calls[0].args["content"], "# T\n~~~c\nx\n~~~")


class Guard(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)      # last: after a test's own cleanups close the files it opened there
        self.ws = Path(self.tmp.name).resolve()

    def test_allowed(self):
        for cmd in ['Select-String -Path src -Pattern "FWDGT|fwdgt|IWDG" -Recurse',
                    'rg -n "MODEM_CELLULAR|NET_L2_PPP" apps',
                    "cmake --build build | Out-Null", "Get-Command cmake,ninja",
                    "Get-Item docs/x.md | Select-Object Name, Length",
                    "Get-ChildItem src | Sort-Object Name | Format-Table Name"]:
            self.assertIsNone(check_command(cmd, self.ws), cmd)

    def test_still_blocked(self):
        for cmd in ['Select-String -Pattern "a|b" | Remove-Item x', "cmake && rm x", "echo a | curl x",
                    "echo 'a;b' ; evil"]:
            self.assertIsNotNone(check_command(cmd, self.ws), cmd)

    def test_smart_quotes_blocked(self):
        for cmd in ["echo \u2018\"\u2018 ; stop-process -name x ; echo \u2018\"\u2018",
                    "echo \u201c\"\u201d ; stop-process -name x", "echo \u201ea"]:
            self.assertIsNotNone(check_command(cmd, self.ws), cmd)

    def test_rg_options(self):
        for cmd in ["rg --pre cmd x .", "rg --pre=cmd x", "rg --hostname-bin h x", "rg --pre-glob '*.c' x",
                    "echo a | rg --pre=x y", "rg x '--pre' cmd", 'rg x "--pre=cmd"', "rg x '--hostname-bin=h'",
                    "rg x --pre'=cmd'", "rg x --p're' cmd"]:
            self.assertIsNotNone(check_command(cmd, self.ws), cmd)
        self.assertIsNone(check_command('rg -n "A|B" src', self.ws))

    def test_unbalanced_quotes(self):
        for cmd in ['echo "a ; stop-process x', "echo 'a"]:
            self.assertIsNotNone(check_command(cmd, self.ws), cmd)
        self.assertIsNone(check_command('echo "it""s"', self.ws))

    def test_hint(self):
        ui = UnattendedUI(self.ws, self.ws / "ev.log")
        self.addCleanup(ui.log.close)
        ok, msg = ui.confirm("command", "Chạy lệnh", "evil x")
        self.assertFalse(ok)
        self.assertTrue(msg.endswith(GUARD_HINT))
        self.assertIn("PowerShell 5.1", GUARD_HINT)


class ReadRoots(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name).resolve()
        self.root = base / "ws"
        self.ref = base / "zephyr"
        self.other = base / "other"
        for d in (self.root, self.ref / "include", self.other):
            d.mkdir(parents=True)
        (self.ref / "include" / "h.h").write_text("#define ZED 1\n")
        (self.other / "x.txt").write_text("secret\n")
        self.ws = Workspace(str(self.root), shell="bash", read_roots=[str(self.ref)])

    def tearDown(self):
        self.tmp.cleanup()

    def test_read_list_search(self):
        h = str(self.ref / "include" / "h.h")
        self.assertIn("#define ZED 1", self.ws.read_file(h))
        self.assertIn("h.h", self.ws.list_dir(str(self.ref)))
        self.assertIn("ZED", self.ws.search("ZED", path=str(self.ref)))

    def test_outside_and_escape(self):
        with self.assertRaises(ToolError):
            self.ws.read_file(str(self.other / "x.txt"))
        with self.assertRaises(ToolError):
            self.ws.read_file(str(self.ref / ".." / "other" / "x.txt"))
        with self.assertRaises(ToolError):
            self.ws.list_dir(str(self.other))
        with self.assertRaises(ToolError):
            self.ws.search("secret", path=str(self.other))

    def test_symlink_escape(self):
        try:
            os.symlink(str(self.other), str(self.ref / "link"))
        except (OSError, NotImplementedError):
            self.skipTest("no symlinks")
        with self.assertRaises(ToolError):
            self.ws.read_file(str(self.ref / "link" / "x.txt"))

    def test_write_denied(self):
        with self.assertRaises(ToolError):
            self.ws.prepare_write(str(self.ref / "new.h"), "x")
        with self.assertRaises(ToolError):
            self.ws.prepare_edit(str(self.ref / "include" / "h.h"), "ZED", "Q")

    def test_default_no_roots(self):
        ws = Workspace(str(self.root), shell="bash")
        with self.assertRaises(ToolError):
            ws.read_file(str(self.ref / "include" / "h.h"))


class RunJobEnv(unittest.TestCase):
    def test_env_section_and_read_root(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp).resolve()
            src = tmp / "src_ws"
            src.mkdir()
            zb = tmp / "zephyr"
            zb.mkdir()
            (zb / "f.h").write_text("#define ZZ 7\n")
            jf = tmp / "j.json"
            jf.write_text(json.dumps({"id": "j", "workspace": str(src), "requests": ["đọc"]}), encoding="utf-8")
            be = Scripted(["[[TOOL read_file]]\npath: " + str(zb / "f.h") + "\n[[END]]", "Xong."])
            old_runs, runner.RUNS = runner.RUNS, tmp / "runs"
            import m365_cli.main as main_mod
            old_mb, main_mod.make_backend = main_mod.make_backend, (lambda cfg, args: be)
            old_env = os.environ.get("ZEPHYR_BASE")
            os.environ["ZEPHYR_BASE"] = str(zb)
            try:
                rc = runner.run_job(str(jf))
            finally:
                runner.RUNS = old_runs
                main_mod.make_backend = old_mb
                if old_env is None:
                    os.environ.pop("ZEPHYR_BASE", None)
                else:
                    os.environ["ZEPHYR_BASE"] = old_env
            self.assertEqual(rc, 0)
            self.assertIn("MÔI TRƯỜNG:", be.sent[0])
            self.assertIn("ZEPHYR_BASE = " + str(zb), be.sent[0])
            self.assertIn("Thư mục tham chiếu chỉ đọc: " + str(zb), be.sent[0])
            self.assertIn("#define ZZ 7", be.sent[1])


class EnvFacts(unittest.TestCase):
    def test_section_omitted_when_empty(self):
        with tempfile.TemporaryDirectory() as tmp:
            ag = Agent(Scripted([]), Workspace(tmp, shell="bash"))
            self.assertNotIn("MÔI TRƯỜNG", ag._first_message("hi"))
            ag = Agent(Scripted([]), Workspace(tmp, shell="bash"), env_facts=["A = {docs}"])
            m = ag._first_message("hi {env}")
            self.assertIn("MÔI TRƯỜNG:\n- A = {docs}", m)
            self.assertTrue(m.endswith("hi {env}"))


if __name__ == "__main__":
    unittest.main()
