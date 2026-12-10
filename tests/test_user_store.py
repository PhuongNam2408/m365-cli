"""Task R2: all session state lives in ~/.m365/projects/<key> (never in the user's project); m365: virtual paths."""
try:  # M365_HOME -> temp dir, before any m365_cli import (dotted and discover runs)
    from tests import _isolate  # noqa: F401
except ImportError:
    import _isolate  # noqa: F401
import json
import ntpath
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from m365_cli import paths, runner
from m365_cli.agent import Agent
from m365_cli.protocol import STORE_PROMPT
from m365_cli.session import SessionStore
from m365_cli.tools import ToolError, Workspace
from tests.test_runner import JobFixture
from tests.test_session_repl import FakeBackend, ReplBase
from tests.test_session_store import Scripted
from tests.test_skills import tool


def listing(root: Path) -> list:
    return sorted(p.relative_to(root).as_posix() for p in root.rglob("*"))


def write_call(path, content):
    return f"```\n[[TOOL write_file]]\npath: {path}\n[[CONTENT]]\n{content}\n[[END]]\n```"


class KeyTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()

    def test_project_key_rules(self):
        a = self.root / "Proj"
        a.mkdir()
        lower = self.root / "proj"
        case_blind = lower.exists()            # Windows (and macOS) file systems: "proj" IS the folder "Proj"
        if not case_blind:
            lower.mkdir()
        # Windows: case-insensitive paths and a trailing separator give the same key
        with mock.patch.object(os.path, "normcase", ntpath.normcase):
            self.assertEqual(paths.project_key(a).rsplit("-", 1)[1], paths.project_key(lower).rsplit("-", 1)[1])
            self.assertEqual(paths.project_key(a), paths.project_key(Path(str(a) + os.sep)))
        if case_blind:                         # one folder, one store, however it is spelled
            self.assertEqual(paths.project_key(a), paths.project_key(lower))
        else:                                  # a case-sensitive file system: two folders, two keys
            self.assertNotEqual(paths.project_key(a), paths.project_key(lower))
        # same-named folders in different parents differ
        (self.root / "x").mkdir()
        (self.root / "y").mkdir()
        (self.root / "x" / "app").mkdir()
        (self.root / "y" / "app").mkdir()
        k1, k2 = paths.project_key(self.root / "x" / "app"), paths.project_key(self.root / "y" / "app")
        self.assertNotEqual(k1, k2)
        self.assertTrue(k1.startswith("app-") and k2.startswith("app-"))
        self.assertRegex(k1, r"^app-[0-9a-f]{10}$")
        # odd characters are dropped, long names cut at 40 characters, an empty name becomes "project"
        odd = self.root / "dự án (v2) #1"
        odd.mkdir()
        self.assertRegex(paths.project_key(odd), r"^[A-Za-z0-9._-]+-[0-9a-f]{10}$")
        self.assertTrue(paths.project_key(odd).startswith("dnv21-"))
        self.assertNotRegex(paths.project_key(odd), r"[^A-Za-z0-9._-]")
        longname = self.root / ("n" * 80)
        longname.mkdir()
        self.assertEqual(paths.project_key(longname).rsplit("-", 1)[0], "n" * 40)
        weird = self.root / "()()"
        weird.mkdir()
        self.assertTrue(paths.project_key(weird).startswith("project-"))

    def test_project_store_lives_under_user_dir(self):
        ws = self.root / "p"
        ws.mkdir()
        self.assertEqual(paths.project_store(ws), paths.user_dir() / "projects" / paths.project_key(ws))
        self.assertEqual(paths.project_store(ws, home=self.root / "h"), self.root / "h" / "projects" / paths.project_key(ws))
        self.assertTrue((paths.user_dir() / "README.md").is_file())

    def test_m365_home_isolation(self):
        real = Path.home() / ".m365"
        before = real.exists() and sorted(p.name for p in real.iterdir())
        self.assertEqual(os.environ["M365_HOME"], os.environ["M365_HOME_TEST_TMP"])
        self.assertNotEqual(paths.user_dir(), real)
        ws = self.root / "p"
        ws.mkdir()
        SessionStore(paths.project_store(ws), ws).new_session("x")
        # resolve(): on Windows %TEMP% may be an 8.3 short name (C:\Users\RUNNER~1\...)
        self.assertTrue(str(paths.project_store(ws)).startswith(str(Path(os.environ["M365_HOME"]).resolve())))
        after = real.exists() and sorted(p.name for p in real.iterdir())
        self.assertEqual(before, after)


class StoreFilesTest(unittest.TestCase):
    def test_ensure_layout_and_project_json(self):
        with tempfile.TemporaryDirectory() as t:
            t = Path(t).resolve()
            proj, home = t / "proj", t / "home"
            proj.mkdir()
            st = SessionStore(paths.project_store(proj, home=home), proj)
            st.ensure()
            for d in ("plans", "specs", "skills", "sessions"):
                self.assertTrue((st.memory_dir / d).is_dir(), d)
            self.assertFalse((st.memory_dir / "README.md").exists())
            self.assertFalse((st.memory_dir / ".gitignore").exists())
            info = json.loads((st.memory_dir / "project.json").read_text(encoding="utf-8"))
            self.assertEqual(info["path"], str(proj))
            self.assertEqual(info["name"], "proj")
            self.assertTrue(info["created"] and info["last_used"])
            self.assertEqual(listing(proj), [])
            info["created"] = "2020-01-01 00:00:00"
            (st.memory_dir / "project.json").write_text(json.dumps(info), encoding="utf-8")
            SessionStore(st.memory_dir, proj).ensure()
            again = json.loads((st.memory_dir / "project.json").read_text(encoding="utf-8"))
            self.assertEqual(again["created"], "2020-01-01 00:00:00")


class M365PathsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.proj, self.store = self.root / "proj", self.root / "store"
        self.proj.mkdir()
        (self.store / "sessions" / "s1").mkdir(parents=True)
        (self.store / "sessions" / "s1" / "transcript.md").write_text("## Bạn\nxin chào\n", encoding="utf-8")
        (self.store / "MEMORY.md").write_text("- nhớ\n", encoding="utf-8")
        self.ws = Workspace(str(self.proj), store=self.store)

    def test_m365_paths_read_write_rules(self):
        # read anything in the store, with either separator
        self.assertEqual(self.ws.resolve_read("m365:sessions/s1/transcript.md"), self.store / "sessions" / "s1" / "transcript.md")
        self.assertEqual(self.ws.resolve_read("m365:sessions\\s1\\transcript.md"), self.store / "sessions" / "s1" / "transcript.md")
        self.assertIn("xin chào", self.ws.read_file("m365:sessions/s1/transcript.md"))
        self.assertIn("m365:MEMORY.md", self.ws.read_file("m365:MEMORY.md").splitlines()[0])
        self.assertIn("m365:sessions/s1/transcript.md", self.ws.list_dir("m365:sessions"))
        self.assertIn("m365:sessions/s1/transcript.md:2:", self.ws.search("xin", path="m365:"))
        # write under plans/ specs/ skills/
        for ok in ("m365:plans/p.md", "m365:specs\\d.md", "m365:skills/x/SKILL.md"):
            p, tf, diff = self.ws.prepare_write(ok, "x\n")
            self.assertTrue(str(p).startswith(str(self.store)), ok)
        # ... and nowhere else
        for bad in ("m365:MEMORY.md", "m365:sessions/x", "m365:tasks.json", "m365:project.json", "m365:plans",
                    "m365:../x", "m365:plans/../MEMORY.md", "m365:plans\\..\\..\\x", "m365:C:/x", "m365:c:\\x",
                    "m365:/etc/x", "m365:\\x", "m365:"):
            with self.assertRaises(ToolError, msg=bad) as cm:
                self.ws.resolve(bad)
            self.assertRegex(str(cm.exception), r"[À-ỹ]", bad)    # Vietnamese message
        for bad in ("m365:../x", "m365:C:/x", "m365:/etc/passwd"):
            with self.assertRaises(ToolError, msg=bad):
                self.ws.resolve_read(bad)
        # no store -> m365: is refused (job runners)
        with self.assertRaises(ToolError):
            Workspace(str(self.proj)).resolve_read("m365:MEMORY.md")
        # a plain path in the project still works and is shown relative
        self.assertEqual(self.ws.rel(self.proj / "a.c"), "a.c")

    def test_m365_write_cannot_reach_outside_its_folder(self):
        for bad in ("m365:plans/C:/MEMORY.md", "m365:plans/C:MEMORY.md", "m365:plans/C:x", "m365:plans/../MEMORY.md",
                    "m365:plans/x/../../tasks.json", "m365:\\\\server\\share\\x", "m365:plans\\C:\\x",
                    "m365:specs/D:/project.json"):
            with self.assertRaises(ToolError, msg=bad):
                self.ws.resolve(bad)
            with self.assertRaises(ToolError, msg=bad):
                self.ws.prepare_write(bad, "x")
        # a hypothetical join that drops the leading segments (old pathlib on Windows) is caught by the final check
        real = Path.joinpath
        with mock.patch.object(Path, "joinpath", lambda self_, *a: real(self_, *a[1:]) if a and a[0] == "plans" else real(self_, *a)):
            with self.assertRaises(ToolError):
                self.ws._store_path("m365:plans/x.md", write=True)

    def test_plain_paths_cannot_reach_the_store(self):
        home = self.proj / "inner-home"          # M365_HOME inside the project folder
        with mock.patch.dict(os.environ, {"M365_HOME": str(home)}):
            ws = Workspace(str(self.proj), store=paths.project_store(self.proj))
            ws.store.mkdir(parents=True)
            (ws.store / "MEMORY.md").write_text("- m\n", encoding="utf-8")
            for bad in ("inner-home/projects", str(ws.store / "MEMORY.md"), "inner-home"):
                with self.assertRaises(ToolError, msg=bad) as cm:
                    ws.resolve(bad)
                self.assertIn("m365:", str(cm.exception))
                with self.assertRaises(ToolError, msg=bad):
                    ws.resolve_read(bad)
            self.assertEqual(ws.resolve_read("m365:MEMORY.md"), ws.store / "MEMORY.md")
            self.assertEqual(ws.resolve("m365:plans/a.md"), ws.store / "plans" / "a.md")
            (self.proj / "a.c").write_text("x", encoding="utf-8")
            self.assertEqual(ws.resolve("a.c"), self.proj / "a.c")

    def test_m365_home_is_absolute(self):
        cwd = os.getcwd()
        with tempfile.TemporaryDirectory() as t, tempfile.TemporaryDirectory() as h:
            try:
                os.chdir(t)
                # a relative value is under the user's home folder, never the current folder (the project)
                with mock.patch.dict(os.environ, {"M365_HOME": "rel-home", "HOME": h, "USERPROFILE": h}):
                    self.assertEqual(paths.user_dir(), Path(h).resolve() / "rel-home")
                self.assertEqual(os.listdir(t), [])
                with mock.patch.dict(os.environ, {"M365_HOME": "~/m365x", "HOME": t, "USERPROFILE": t}):
                    self.assertEqual(paths.user_dir(), Path(t).resolve() / "m365x")
            finally:
                os.chdir(cwd)

    def test_store_symlink_cannot_escape(self):
        if not hasattr(os, "symlink"):
            self.skipTest("no symlinks")
        outside = self.root / "outside"
        outside.mkdir()
        try:
            (self.store / "plans").mkdir(exist_ok=True)
            os.symlink(outside, self.store / "plans" / "link")
        except (OSError, NotImplementedError):
            self.skipTest("cannot create a symlink")
        with self.assertRaises(ToolError):
            self.ws.resolve("m365:plans/link/x.md")

    def test_m365_write_is_undoable(self):
        be = Scripted([write_call("m365:plans/p.md", "# v1"), write_call("m365:plans/p.md", "# v2"), "xong"])
        be.max_message_chars = 15000
        ag = Agent(be, self.ws, retry_wait=0)
        ag.ask("lập plan")
        target = self.store / "plans" / "p.md"
        self.assertEqual(target.read_text(encoding="utf-8"), "# v2\n")
        self.assertEqual(len(ag.undo_stack), 2)
        self.assertIn("m365:plans/p.md", ag.undo())
        self.assertEqual(target.read_text(encoding="utf-8"), "# v1\n")
        self.assertIn("m365:plans/p.md", ag.undo())
        self.assertFalse(target.exists())
        self.assertEqual(listing(self.proj), [])

    def test_store_section_only_with_a_store(self):
        be = Scripted(["ok"])
        be.max_message_chars = 15000
        Agent(be, self.ws, retry_wait=0).ask("q")
        self.assertIn("m365:plans/", be.sent[0])
        self.assertIn(STORE_PROMPT, be.sent[0])
        self.assertNotIn("{store}", be.sent[0])
        self.assertLessEqual(len(STORE_PROMPT), 600)
        be2 = Scripted(["ok"])
        be2.max_message_chars = 15000
        Agent(be2, Workspace(str(self.proj)), retry_wait=0).ask("q")
        self.assertNotIn("m365:", be2.sent[0])
        self.assertNotIn("KHO DỰ ÁN", be2.sent[0])
        self.assertNotIn("{store}", be2.sent[0])


class ReplStoreTest(ReplBase):
    def store_dir(self, work=None):
        return paths.project_store(work or self.work, home=self.root / "user")

    def test_session_leaves_project_untouched(self):
        (self.work / "main.c").write_text("int x;\n", encoding="utf-8")
        before = listing(self.work)
        replies = ["trả lời một", "trả lời hai",
                   tool("todo", action="add", title="đọc code") + "\n" + write_call("m365:plans/p.md", "# Plan"),
                   "xong plan"]
        rc, be = self.run_cli(["một", "hai", "/remember dùng UART2", "lập plan", "/exit"], FakeBackend(replies),
                              argv=["--yes"])
        self.assertEqual(rc, 0)
        self.assertEqual(listing(self.work), before)                       # nothing added to the project
        self.assertEqual((self.work / "main.c").read_text(encoding="utf-8"), "int x;\n")
        st = self.store_dir()
        sid = SessionStore(st).list_sessions()[0].id
        self.assertTrue((st / "sessions" / sid / "transcript.md").is_file())
        self.assertIn("UART2", (st / "MEMORY.md").read_text(encoding="utf-8"))
        self.assertEqual(json.loads((st / "tasks.json").read_text(encoding="utf-8"))["tasks"][0]["title"], "đọc code")
        self.assertEqual((st / "plans" / "p.md").read_text(encoding="utf-8"), "# Plan\n")
        self.assertEqual(json.loads((st / "project.json").read_text(encoding="utf-8"))["path"], str(self.work))
        self.assertIn("m365:plans/", be.sent[0])

    def test_resume_finds_store_from_project_path(self):
        self.run_cli(["một", "/exit"], FakeBackend(["a"]))
        first = SessionStore(self.store_dir()).list_sessions()[0]
        rc, be = self.run_cli(["hai", "/exit"], FakeBackend(["b"]), argv=["--resume"])
        self.assertEqual(rc, 0)
        self.assertIn("cuộc chat", self.out)
        infos = SessionStore(self.store_dir()).list_sessions()
        self.assertEqual(len(infos), 1)                                    # the old session was continued
        self.assertEqual(infos[0].id, first.id)
        self.assertEqual(listing(self.work), [])

    def test_projects_command_lists_known_projects(self):
        other = self.root / "other"
        other.mkdir()
        self.run_cli(["một", "/exit"], FakeBackend(["a"]))
        self.run_cli(["hai", "/exit"], FakeBackend(["b"]), work=other)
        rc, _ = self.run_cli([], argv=["projects"])
        self.assertEqual(rc, 0)
        for d in (self.work, other):
            self.assertIn(str(d), self.out)
            self.assertIn(paths.project_key(d), self.out)
        rows = SessionStore.list_projects(self.root / "user")
        self.assertEqual({r["path"] for r in rows}, {str(self.work), str(other)})
        self.assertTrue(all(r["sessions"] == 1 and r["last_used"] for r in rows))
        self.assertEqual(SessionStore.list_projects(self.root / "nowhere"), [])

    def test_project_slash_prints_store_path(self):
        self.run_cli(["/project", "/exit"])
        self.assertIn(str(self.store_dir()), self.out)

    def test_old_copilot_memory_hint(self):
        old = self.work / "copilot_memory"
        (old / "sessions").mkdir(parents=True)
        (old / "MEMORY.md").write_text("- cũ\n", encoding="utf-8")
        before = listing(self.work)
        self.run_cli(["/memory", "/exit"], FakeBackend())
        self.assertEqual(self.out.count("copilot_memory/ của bản cũ"), 1)
        self.assertEqual(listing(self.work), before)                       # not moved, not deleted, not written
        self.assertNotIn("- cũ", self.out)                                 # never read
        self.run_cli(["/exit"], FakeBackend(), work=self.root / "work")
        (self.work / "copilot_memory").rename(self.work / "gone")
        self.run_cli(["/exit"], FakeBackend())
        self.assertNotIn("copilot_memory", self.out)

    def test_project_config_comes_from_the_store(self):
        st = self.store_dir()
        st.mkdir(parents=True)
        (st / "config.json").write_text(json.dumps({"max_steps": 3}), encoding="utf-8")
        (self.work / "copilot_memory").mkdir()
        (self.work / "copilot_memory" / "config.json").write_text(json.dumps({"max_steps": 99}), encoding="utf-8")
        self.run_cli(["/exit"])
        self.assertEqual(self.seen_cfg.get("max_steps"), 3)                # from the store, not the old folder


class SessionJobTest(JobFixture):
    def test_session_job_sets_m365_home_and_snapshot(self):
        (self.src / "main.c").write_text("int main(void){return 0;}\n", encoding="utf-8")
        rc, res = self.run_session_job(["Chào."], inputs=["xin chào"], timeout_min=2)
        self.assertEqual(rc, 0, res)
        out = runner.RUNS / "k1"
        snap = json.loads((out / "ws_snapshot.json").read_text(encoding="utf-8"))
        self.assertIn("main.c", snap)
        self.assertEqual(len(snap["main.c"]), 40)
        self.assertEqual(sorted(snap), sorted(p.relative_to(out / "ws").as_posix() for p in (out / "ws").rglob("*") if p.is_file()))
        store = paths.project_store(out / "ws", home=out / "home")
        self.assertTrue((store / "project.json").is_file())
        self.assertEqual(len(list((store / "sessions").iterdir())), 1)
        self.assertFalse((out / "ws" / "copilot_memory").exists())          # nothing written into the project copy
        self.assertEqual(sorted(p.relative_to(out / "ws").as_posix() for p in (out / "ws").rglob("*") if p.is_file()),
                         sorted(snap))


if __name__ == "__main__":
    unittest.main()
