"""Task E1: E2E suites on the m365 store (skills_e2e, session_e2e, plus the agent suites tis_qa, routeros_gd32,
zephyr_gd32), job generation (devtools/make_jobs.py) and verification (devtools/verify_session.py, pack_job.sh,
verify_xjob.sh, verify_zephyr.sh)."""
try:  # M365_HOME -> temp dir, before any m365_cli import (dotted and discover runs)
    from tests import _isolate  # noqa: F401
except ImportError:
    import _isolate  # noqa: F401
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from m365_cli import paths, runner, scenarios  # noqa: E402
from tests.test_runner import JobFixture  # noqa: E402

DEVTOOLS = ROOT / "devtools"
E2E = ROOT / "testdata" / "e2e"
CHECKS = E2E / "_checks"
WIN_APP = r"C:\Users\Admin\NamNP33\M365_Github_Copilot_CLI_DIY"
VI_CHARS = re.compile(r"[ăâđêôơưạảấầẩẫậắằẳẵặẹẻẽếềểễệỉịọỏốồổỗộớờởỡợụủứừửữựỳỵỷỹ]", re.I)
SAFE_ID = re.compile(r"^[\w.-]+$")


def run(cmd, cwd=None, env=None, timeout=300):
    return subprocess.run(cmd, cwd=cwd, env=env, capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=timeout)


# ============================================================================ suites
class SuitesLoad(unittest.TestCase):
    def test_counts(self):
        self.assertEqual(len(scenarios.load_suite("tis_qa")["qa"]), 10)
        self.assertEqual(len(scenarios.load_suite("routeros_gd32")["cases"]), 20)
        self.assertEqual(len(scenarios.load_suite("zephyr_gd32")["cases"]), 20)
        self.assertGreaterEqual(len(scenarios.load_suite("skills_e2e")["cases"]), 20)
        self.assertGreaterEqual(len(scenarios.load_suite("session_e2e")["cases"]), 22)
        with self.assertRaises(ValueError):
            scenarios.load_suite("khong_co")

    def test_ids_unique_and_safe(self):
        seen = set()
        for name in scenarios.SUITES:
            for case in scenarios.suite_cases(name):
                cid = case["id"]
                self.assertRegex(cid, SAFE_ID)
                self.assertNotIn(cid, seen, f"id trùng: {cid}")
                seen.add(cid)
                for tag in ("", "r2", "exe.1"):
                    self.assertTrue(runner.safe_job_id(scenarios.job_id(cid, tag)), (cid, tag))
        with self.assertRaises(ValueError):
            scenarios.job_id("sk01_x", "bad tag")

    def test_session_and_skills_cases_complete(self):
        for name in scenarios.SESSION_SUITES:
            for case in scenarios.suite_cases(name):
                with self.subTest(case=case["id"]):
                    self.assertEqual(scenarios.validate_case(case, name), [])
                    for key in ("title", "why", "fixture", "timeout_min", "expect"):
                        self.assertIn(key, case)
                    self.assertTrue("runs" in case or "inputs" in case)
                    self.assertIs(case["expect"].get("project_untouched"), True)
                    strong = set(case["expect"]) - {"project_untouched", "allow_changed", "runs_ok"}
                    self.assertGreaterEqual(len(strong), 2, "cần ít nhất 2 kỳ vọng ngoài project_untouched")
                    self.assertRegex(case["title"] + case["why"], VI_CHARS)       # Vietnamese text
                    for run_ in scenarios.case_runs(case):
                        for text in run_.get("inputs", []):
                            self.assertNotIn("\r", text)

    def test_validate_case_catches_mistakes(self):
        good = scenarios.suite_cases("session_e2e")[0]
        bad = json.loads(json.dumps(good))
        bad["expect"]["file_contians"] = {"x": ["y"]}                           # typo in a key
        bad["expect"]["stdout_contains"] = ["(unclosed"]                        # broken regex
        bad["fixture"] = "khong_ton_tai"
        bad["inputs"] = ["{{gen:khong_co}}"]
        bad.pop("runs", None)
        errors = "\n".join(scenarios.validate_case(bad, "session_e2e"))
        for needle in ("file_contians", "(unclosed", "khong_ton_tai", "khong_co"):
            self.assertIn(needle, errors)
        bad = json.loads(json.dumps(good))
        bad["expect"]["project_untouched"] = False
        self.assertTrue(scenarios.validate_case(bad, "session_e2e"))

    def test_coverage_lists(self):
        """Every item of the coverage lists (2026-12-06 E1 brief + the m365 additions) has a case."""
        skills = {c["id"] for c in scenarios.suite_cases("skills_e2e")}
        session = {c["id"] for c in scenarios.suite_cases("session_e2e")}
        for cid in ("sk01_brainstorm_spec", "sk02_writing_plans", "sk03_executing_plans", "sk04_tdd_order",
                    "sk05_debug_invoice", "sk06_verify_before_done", "sk07_review_agent", "sk08_sdd_three_tasks",
                    "sk09_receive_review", "sk10_write_skill", "sk11_skills_listing", "sk12_slash_brainstorming",
                    "sk13_skill_support_file", "sk14_project_override", "sk15_todo_bulk", "sk16_plan_resume",
                    "sk17_skill_paging", "sk18_large_spec_plan", "sk19_large_plan_output", "sk20_vietnamese_only"):
            self.assertIn(cid, skills)
        for cid in ("ss01_first_start", "ss02_two_turn_context", "ss03_remember_new_session", "ss04_resume_reopen",
                    "ss05_resume_fallback", "ss06_compact_continue", "ss07_at_file_mention", "ss08_paste_60k",
                    "ss09_big_file_paging", "ss10_long_answer", "ss11_undo_edit", "ss12_cd_switch",
                    "ss13_project_docs_tis", "ss14_crash_resume", "ss15_sessions_list", "ss16_forget",
                    "ss17_exit_handoff", "ss18_unicode_names", "ss19_read_root", "ss20_blocked_command",
                    "ss21_model_fallback", "ss22_tasks_plan_cmds", "ss23_twin_projects", "ss24_projects_command",
                    "ss25_project_path", "ss26_plan_roundtrip"):
            self.assertIn(cid, session)

    def test_fixtures_small_and_python_tests_pass(self):
        big = [p for p in E2E.rglob("*") if p.is_file() and "_gen" not in p.parts and p.stat().st_size > 60_000]
        self.assertEqual(big, [], "fixture lớn phải được sinh bởi make_jobs, không commit")
        for fx in sorted(p for p in E2E.iterdir() if p.is_dir() and (p / "tests").is_dir()):
            with self.subTest(fixture=fx.name), tempfile.TemporaryDirectory() as tmp:
                ws = Path(tmp) / fx.name
                shutil.copytree(fx, ws)
                r = run([sys.executable, "-m", "unittest", "discover", "-s", "tests", "-v"], cwd=ws,
                        env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1"))
                self.assertEqual(r.returncode, 0, r.stdout + r.stderr)


# ============================================================================ make_job
class MakeJob(unittest.TestCase):
    def test_tis_job(self):
        job = scenarios.make_job("tis_qa", scenarios.suite_cases("tis_qa")[0], tag="r1")
        self.assertEqual(job["id"], "tis_qa_r1")
        self.assertEqual((job["suite"], job["case"]), ("tis_qa", "tis_qa"))
        self.assertEqual(len(job["requests"]), 10)
        self.assertEqual(job["requests"][1], scenarios.load_suite("tis_qa")["qa"][1]["q"])   # order kept (Q2 needs Q1)
        self.assertEqual(job["docs"], [scenarios.load_suite("tis_qa")["docs"]])
        self.assertTrue(job["workspace"].startswith(WIN_APP + "\\testdata\\e2e\\"))
        for key in ("exclude", "model", "max_steps", "timeout_min"):
            self.assertIn(key, job)
        self.assertNotIn("kind", job)

    def test_routeros_jobs(self):
        suite = scenarios.load_suite("routeros_gd32")
        for case in suite["cases"]:
            job = scenarios.make_job("routeros_gd32", case)
            self.assertEqual(job["id"], case["id"])
            self.assertEqual(job["workspace"], suite["workspace"])
            self.assertEqual(job["docs"], suite["docs"])
            self.assertEqual(len(job["requests"]), 2)
            design, impl = job["requests"]
            self.assertIn(case["doc"], design)
            self.assertIn(f"docs/features/{case['slug']}.md", design)
            self.assertIn("cmake -S tests/host -B build_host -G Ninja", impl)
            self.assertIn("cmake -S . -B build -G Ninja && cmake --build build", impl)
            self.assertNotRegex(design + impl, r"\{(title|doc|core|slug)\}")
            self.assertRegex(design, VI_CHARS)
        job = scenarios.make_job("routeros_gd32", suite["cases"][0], app_dir=r"D:\tools\m365", model="GPT-6")
        self.assertEqual(job["docs"], [r"D:\tools\m365\testdata\routeros_docs"])
        self.assertEqual(job["model"], "GPT-6")

    def test_zephyr_jobs(self):
        suite = scenarios.load_suite("zephyr_gd32")
        for case in suite["cases"]:
            job = scenarios.make_job("zephyr_gd32", case, tag="z")
            self.assertEqual(job["id"], case["id"] + "_z")
            self.assertNotIn("docs", job)
            self.assertEqual(len(job["requests"]), 1)
            self.assertIn(f"apps\\{case['app']}", job["requests"][0])
            self.assertIn("Zephyr 4.2.0", job["requests"][0])
            self.assertIn("timeout: 900", job["requests"][0])
            self.assertNotRegex(job["requests"][0], r"\{(task|app)\}")

    def test_session_jobs(self):
        for name in scenarios.SESSION_SUITES:
            for case in scenarios.suite_cases(name):
                with self.subTest(case=case["id"]):
                    job = scenarios.make_job(name, case, tag="t1")
                    self.assertEqual(job["kind"], "session")
                    self.assertEqual(job["id"], case["id"] + "_t1")
                    self.assertEqual((job["suite"], job["case"]), (name, case["id"]))
                    self.assertEqual(job["exe"], "")
                    self.assertIs(job["env_yes"], True)
                    self.assertTrue(job["workspace"].startswith(WIN_APP + "\\testdata\\e2e\\"), job["workspace"])
                    self.assertNotIn("/", job["workspace"])
                    if scenarios.needs_gen(case):
                        self.assertTrue(job["workspace"].endswith("\\_gen\\" + case["id"]))
                    self.assertTrue(job["runs"])
                    text = json.dumps(job, ensure_ascii=False)
                    self.assertNotIn("{{", text)                                  # every placeholder filled
                    for r in job["runs"]:
                        self.assertIsInstance(r["inputs"], list)
                        self.assertIsInstance(r["args"], list)
                        self.assertGreater(r["timeout_min"], 0)
                    runner.validate_job(job)                                       # the daemon accepts it
            job = scenarios.make_job(name, scenarios.suite_cases(name)[0], exe=r"dist\m365-cli\m365-cli.exe")
            self.assertEqual(job["exe"], r"dist\m365-cli\m365-cli.exe")
        with self.assertRaises(ValueError):
            scenarios.make_job("session_e2e", scenarios.suite_cases("session_e2e")[0], exe=r"C:\x\other.exe")

    def test_placeholders_and_inline_generation(self):
        case = scenarios.get_case("session_e2e", "ss13_project_docs_tis")
        job = scenarios.make_job("session_e2e", case, app_dir=r"E:\m365")
        step = job["runs"][0]["before_run"][0]
        self.assertEqual(step["glob"], "m365:config.json")
        self.assertIs(step["create"], True)
        self.assertEqual(step["json_set"]["docs"], [scenarios.load_suite("tis_qa")["docs"]])
        case = scenarios.get_case("session_e2e", "ss19_read_root")
        job = scenarios.make_job("session_e2e", case, app_dir=r"E:\m365")
        self.assertEqual(job["runs"][0]["before_run"][0]["json_set"]["read_roots"], [r"E:\m365\testdata\e2e\ref_lib"])
        case = scenarios.get_case("session_e2e", "ss08_paste_60k")
        inputs = scenarios.make_job("session_e2e", case)["runs"][0]["inputs"]
        self.assertEqual(inputs[0], '"""')
        self.assertEqual(inputs[-1], '"""')
        self.assertGreaterEqual(sum(len(x) for x in inputs), 60_000)
        self.assertNotIn('\n"""\n', "\n".join(inputs[1:-1]))                      # the block is never closed early


# ============================================================================ generators
class Generators(unittest.TestCase):
    def test_deterministic_and_planted(self):
        spec = {"kind": "numbered", "lines": 50, "width": 60, "seed": 7, "codes": ["A-1", "M-2", "Z-3"]}
        a, b = scenarios.generate(spec), scenarios.generate(dict(spec))
        self.assertEqual(a, b)
        self.assertNotEqual(a, scenarios.generate(dict(spec, seed=8)))
        lines = a.split("\n")
        self.assertEqual(len(lines), 50)
        self.assertTrue(lines[0].startswith("L00001: ") and "A-1" in lines[0])
        self.assertIn("M-2", lines[24])
        self.assertTrue(lines[-1].startswith("L00050: ") and "Z-3" in lines[-1])
        self.assertEqual(sum("M-2" in x for x in lines), 1)

    def test_sizes_of_the_large_inputs(self):
        paste = scenarios.gen_text(scenarios.get_case("session_e2e", "ss08_paste_60k"), "paste60k")
        self.assertGreaterEqual(len(paste), 60_000)
        self.assertNotIn('"""', paste)
        spec = scenarios.gen_text(scenarios.get_case("skills_e2e", "sk18_large_spec_plan"), "spec40k")
        self.assertGreaterEqual(len(spec), 40_000)
        for code in ("SPEC-A101", "SPEC-M202", "SPEC-Z303"):
            self.assertEqual(spec.count(code), 1)
        mem = scenarios.gen_text(scenarios.get_case("session_e2e", "ss28_memory_large"), "remember60")
        self.assertEqual(len(mem.split("\n")), 60)
        self.assertGreater(len(mem), 8000)
        self.assertTrue(all(x.startswith("/remember ") for x in mem.split("\n")))
        case = scenarios.get_case("session_e2e", "ss09_big_file_paging")
        with tempfile.TemporaryDirectory() as tmp:
            out = scenarios.materialize(case, Path(tmp))
            log = out / "logs" / "cong_to_2026-11.log"
            data = log.read_bytes()
            self.assertGreaterEqual(len(data), 150_000)
            text = data.decode("utf-8")
            lines = text.splitlines()
            self.assertEqual(len(lines), 1800)
            self.assertEqual(sum("ALARM" in x for x in lines), 17)
            self.assertIn("NK-DAU-2611", lines[0])
            self.assertIn("NK-GIUA-3812", lines[899])
            self.assertIn("NK-CUOI-4913", lines[-1])
            self.assertTrue((out / "README.md").is_file())                       # the committed overlay is there

    def test_materialize_overlays(self):
        case = scenarios.get_case("skills_e2e", "sk03_executing_plans")
        self.assertTrue(scenarios.needs_gen(case))
        with tempfile.TemporaryDirectory() as tmp:
            out = scenarios.materialize(case, Path(tmp))
            self.assertEqual(out, Path(tmp) / case["id"])
            self.assertTrue((out / "textstats.py").is_file())                     # first overlay
            self.assertTrue((out / "docs" / "plans" / "2026-12-07-slugify.md").is_file())   # second overlay
            (out / "stale.txt").write_text("x")
            out = scenarios.materialize(case, Path(tmp))                         # regenerated from scratch
            self.assertFalse((out / "stale.txt").exists())
        self.assertFalse(scenarios.needs_gen(scenarios.get_case("session_e2e", "ss01_first_start")))


# ============================================================================ simple checks
class SimpleChecks(unittest.TestCase):
    def test_check_qa(self):
        ok, why = scenarios.check_qa("Dùng option -Remove-Volatile nhé", [["remove-volatile"]])
        self.assertTrue(ok, why)
        ok, why = scenarios.check_qa("dùng absolute-valid-range", [["absolute-valid-range"], ["volatile-globals"]])
        self.assertFalse(ok)
        self.assertIn("volatile-globals", why)
        ok, _ = scenarios.check_qa("chưa được hỗ trợ", [["unimplemented", "chưa được hỗ trợ"]])
        self.assertTrue(ok)

    def test_check_design_doc(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "ntp.md"
            self.assertTrue(scenarios.check_design_doc(p, [["NTP"]]))            # missing file
            p.write_text("# A\n## B\n## C\n## D\n## E\n## F\nNTP qua FreeRTOS task, AT+MIPOPEN, test\n",
                         encoding="utf-8")
            self.assertEqual(scenarios.check_design_doc(p, [["NTP"], ["FreeRTOS"], ["AT+"], ["test", "kiểm thử"]]), [])
            missing = scenarios.check_design_doc(p, [["SNTP-XYZ"]], min_headings=7)
            self.assertEqual(len(missing), 2)
            self.assertIn("SNTP-XYZ", " ".join(missing))
            self.assertEqual(scenarios.check_design_doc(p, [], min_headings=4), [])


# ============================================================================ check_expectations
LONG = "\n".join(f"E{i:03d} — Lỗi mẫu số {i} của công tơ — nguyên nhân giả định số {i} — cách xử lý: kiểm tra lại "
                 f"thiết bị và đầu nối số {i}" for i in range(1, 121)) + "\nHẾT BẢNG"


def synthetic_job(root: Path, jid: str = "ss99_demo", windows: bool = False) -> Path:
    """A finished session job folder as the runner leaves it (two runs, two sessions, one store)."""
    d = root / jid
    ws = d / "ws"
    (ws / "src").mkdir(parents=True)
    (ws / "src" / "main.py").write_text("print('xin chào')\n", encoding="utf-8")
    (ws / "README.md").write_text("# Demo\n", encoding="utf-8")
    (ws / "tài liệu").mkdir()
    (ws / "tài liệu" / "ghi chú.md").write_text("ghi chú\n", encoding="utf-8")
    (d / "ws_snapshot.json").write_text(json.dumps(runner.workspace_snapshot(ws)), encoding="utf-8")
    (ws / "src" / "main.py").write_text("print('xin chào thế giới')\n", encoding="utf-8")   # the allowed change
    (ws / "logs").mkdir()                                                               # a new, empty folder
    (ws / "__pycache__").mkdir()
    (ws / "__pycache__" / "main.cpython-313.pyc").write_bytes(b"\0")                     # interpreter byproduct
    home = d / "home"
    store = home / "projects" / "ws-0123456789"
    s1, s2 = store / "sessions" / "20261207-101500", store / "sessions" / "20261207-101600"
    for p in (store / "plans", store / "specs", store / "skills" / "demo-skill", store / "skills" / "bad-skill", s1, s2):
        p.mkdir(parents=True)
    (home / "README.md").write_text("# ~/.m365\n", encoding="utf-8")
    path = (WIN_APP + "\\testruns\\" + jid + "\\ws") if windows else str(ws.resolve())
    (store / "project.json").write_text(json.dumps({"path": path, "name": "ws"}), encoding="utf-8")
    (store / "MEMORY.md").write_text("- [2026-12-07] Quy ước mã QU-5531\n", encoding="utf-8")
    (store / "tasks.json").write_text(json.dumps({"tasks": [
        {"id": "1", "title": "Viết test", "status": "completed", "note": ""},
        {"id": "2", "title": "Viết code", "status": "completed", "note": ""}]}), encoding="utf-8")
    (store / "plans" / "2026-12-07-demo.md").write_text(
        "# Plan demo\n\n### Task 1: test\n### Task 2: code\n### Task 3: docs\n" + "chi tiết\n" * 40, encoding="utf-8")
    (store / "specs" / "2026-12-07-demo-design.md").write_text(
        "# Thiết kế\n## Mục tiêu\n## Phạm vi\n## Thiết kế API\n## Định dạng JSON\n## Kiểm thử\nxuất JSON, test\n",
        encoding="utf-8")
    (store / "skills" / "demo-skill" / "SKILL.md").write_text(
        "---\nname: demo-skill\ndescription: Dùng khi demo\n---\nNội dung\n", encoding="utf-8")
    (store / "skills" / "bad-skill" / "SKILL.md").write_text("---\nname: bad-skill\n---\nthiếu mô tả\n",
                                                             encoding="utf-8")
    (s1 / "session.json").write_text(json.dumps({"id": s1.name, "status": "closed"}), encoding="utf-8")
    (s2 / "session.json").write_text(json.dumps({"id": s2.name, "status": "closed"}), encoding="utf-8")
    (s1 / "handoff.md").write_text("Các yêu cầu gần nhất của tôi:\n- A-FIRST\n", encoding="utf-8")
    turns1 = [{"sent": "Bạn đang đóng vai...\nYÊU CẦU: viết test A-FIRST", "reply": "[[TOOL run_command]]\ncommand: x\n[[END]]"},
              {"sent": "[[RESULT run_command OK]]\n[exit code 1]\nFAILED (errors=1)\n[[/RESULT]]",
               "reply": "[[TOOL write_file]]\npath: textstats.py\n[[CONTENT]]\nx = 1\n[[END]]"},
              {"sent": "[[RESULT write_file OK]]\nĐã ghi\n[[/RESULT]]", "reply": "Xong B-SECOND."}]
    with open(s1 / "turns.jsonl", "w", encoding="utf-8") as f:
        for t in turns1:
            f.write(json.dumps(dict(t, time="2026-12-07 10:15:00", secs=1.0), ensure_ascii=False) + "\n")
    with open(s2 / "turns.jsonl", "w", encoding="utf-8") as f:
        f.write(json.dumps({"time": "x", "sent": "Viết bảng mã lỗi", "reply": LONG, "secs": 9.0}, ensure_ascii=False) + "\n")
    (s1 / "transcript.md").write_text("## Bạn (10:15)\n\nviết test A-FIRST\n\n## Copilot (10:15, 3 lượt, 3.0 s)\n\n"
                                      "Công cụ: run_command, write_file\n\nXong B-SECOND.\n\n", encoding="utf-8")
    (s2 / "transcript.md").write_text(f"## Bạn (10:16)\n\nViết bảng mã lỗi\n\n## Copilot (10:16, 1 lượt, 9.0 s)\n\n{LONG}\n\n",
                                      encoding="utf-8")
    (d / "session_stdout_1.txt").write_bytes("m365-cli · ws\r\nKho dự án: x\\home\\projects\\ws-0123456789\r\nRUN-1-MARK\r\n"
                                             .encode("utf-8"))
    (d / "session_stdout_2.txt").write_text(f"RUN-2-MARK\n\n{LONG}\n(9.0s · 1 lượt Copilot)\n", encoding="utf-8")
    (d / "result.json").write_text(json.dumps({"id": jid, "kind": "session", "error": None,
                                               "runs": [{"rc": "killed"}, {"rc": 0}]}), encoding="utf-8")
    (d / "job.json").write_text(json.dumps({"id": jid, "kind": "session", "suite": "session_e2e", "case": jid}),
                                encoding="utf-8")
    return d


PASS_EXPECT = {
    "files_exist": ["src/main.py", "tài liệu/ghi chú.md", "home:README.md", "m365:plans/*.md", "m365:skills/demo-skill"],
    "files_absent": ["copilot_memory", ".m365", "**/*.log"],
    "file_contains": {"src/main.py": ["thế giới"], "@stdout": ["(?s)===== RUN 1 =====.*RUN-1-MARK.*===== RUN 2 =====.*RUN-2-MARK"],
                      "@stdout:2": ["^RUN-2-MARK$"], "@turns:1": ["FAILED \\(errors=1\\)"], "@sent": ["YÊU CẦU"],
                      "@replies:-1": ["E120"], "@transcript:2": ["HẾT BẢNG"], "@answer": ["HẾT BẢNG"],
                      "@answers:1": ["B-SECOND"], "home:projects/*/project.json": ["ws"],
                      "m365:sessions/*/handoff.md": ["A-FIRST"]},
    "file_not_contains": {"README.md": ["thế giới"], "@stdout:1": ["RUN-2-MARK"], "khong/ton/tai.txt": ["x"]},
    "store_files_exist": ["project.json", "sessions/*/turns.jsonl"],
    "store_file_contains": {"plans/*.md": ["Task 3"]},
    "memory_contains": ["QU-5531"],
    "memory_absent": ["XOA-1111"],
    "stdout_contains": ["Kho dự án: [^\\n]*[\\\\/]projects[\\\\/]{{store_key}}$"],
    "stdout_absent": ["Traceback"],
    "count_min": {"@stdout": {"RUN-\\d-MARK": 2}, "m365:plans/*.md": {"^###\\s*Task\\s*\\d+": 3}},
    "count_max": {"@sent": {"Bạn đang đóng vai": 1}},
    "order": [{"in": "@turns", "before": "FAILED \\(", "after": "path:\\s*textstats\\.py\\s*$"},
              {"in": "@turns", "before": "A-FIRST", "after": "B-SECOND", "which": "last"}],
    "file_count_min": {"m365:skills/*/SKILL.md": 2, "home:projects/*/project.json": 1},
    "file_lines_min": {"m365:plans/*.md": 40},
    "design_docs": [{"path": "m365:specs/*.md", "required": [["JSON"], ["kiểm thử", "test"]], "min_headings": 5}],
    "tasks_min": 2,
    "tasks_all_completed": True,
    "tasks_status": {"1": "completed"},
    "sessions_min": 2,
    "sessions_max": 2,
    "session_statuses": ["closed", "closed"],
    "turns_min": 4,
    "skills_valid": ["m365:skills/demo-skill"],
    "long_answer": {"min_chars": 10000},
    "projects": {".": {"memory_contains": ["QU-5531"]}},
    "project_untouched": True,
    "allow_changed": ["src/*.py", "logs"],
    "commands_ok": ["{python} -c \"import sys; sys.exit(0)\"",
                    {"cmd": "{python} src/main.py", "contains": ["thế giới"]}],
    "runs_ok": True,
}

FAIL_CASES = [
    ("files_exist", ["khong_co.txt"], "khong_co.txt"),
    ("files_absent", ["src/main.py"], "src/main.py"),
    ("file_contains", {"README.md": ["KHONG-CO-DAU"]}, "KHONG-CO-DAU"),
    ("file_not_contains", {"README.md": ["Demo"]}, "Demo"),
    ("store_files_exist", ["plans/khong.md"], "plans/khong.md"),
    ("store_file_contains", {"plans/*.md": ["ZZZ-999"]}, "ZZZ-999"),
    ("memory_contains", ["ZZZ-0000"], "ZZZ-0000"),
    ("memory_absent", ["QU-5531"], "QU-5531"),
    ("stdout_contains", ["khong-co-trong-stdout"], "khong-co-trong-stdout"),
    ("stdout_absent", ["RUN-1-MARK"], "RUN-1-MARK"),
    ("count_min", {"@stdout": {"RUN-1-MARK": 5}}, "RUN-1-MARK"),
    ("count_max", {"@stdout": {"RUN-\\d-MARK": 1}}, "RUN-"),
    ("order", [{"in": "@turns", "before": "B-SECOND", "after": "A-FIRST"}], "B-SECOND"),
    ("file_count_min", {"m365:plans/*.md": 5}, "m365:plans/*.md"),
    ("file_lines_min", {"m365:plans/*.md": 10000}, "10000"),
    ("design_docs", [{"path": "m365:specs/*.md", "required": [["tu-khong-co"]], "min_headings": 1}], "tu-khong-co"),
    ("tasks_min", 9, "9"),
    ("tasks_status", {"2": "blocked"}, "blocked"),
    ("sessions_min", 5, "5"),
    ("sessions_max", 1, "1"),
    ("session_statuses", ["closed", "crashed"], "crashed"),
    ("turns_min", 99, "99"),
    ("skills_valid", ["m365:skills/bad-skill"], "bad-skill"),
    ("long_answer", {"min_chars": 50000}, "50000"),
    ("projects", {"khong/co": {"sessions_min": 1}}, "khong/co"),
    ("project_untouched", True, "src/main.py"),
    ("project_untouched", True, "thêm thư mục logs"),                       # an empty new folder is a change too
    ("commands_ok", ["{python} -c \"import sys; sys.exit(3)\""], "3"),
]


class Expectations(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def test_every_key_passes(self):
        job = synthetic_job(self.root)
        self.assertEqual(scenarios.check_expectations(job, PASS_EXPECT), [])
        self.assertEqual(set(PASS_EXPECT) - {"allow_changed"}, set(scenarios.EXPECT_KEYS) - {"allow_changed"})
        before = runner.workspace_snapshot(job / "ws")
        scenarios.check_expectations(job, {"commands_ok": ["{python} src/main.py"]})
        self.assertEqual(runner.workspace_snapshot(job / "ws"), before)            # verifying leaves no trace

    def test_every_key_fails(self):
        job = synthetic_job(self.root)
        for key, value, needle in FAIL_CASES:
            with self.subTest(key=key):
                failures = scenarios.check_expectations(job, {key: value, "runs_ok": False})
                self.assertTrue(failures, key)
                self.assertIn(needle, "\n".join(failures))

    def test_tasks_and_runs_failures(self):
        job = synthetic_job(self.root)
        data = json.loads((job / "home/projects/ws-0123456789/tasks.json").read_text(encoding="utf-8"))
        data["tasks"][1]["status"] = "in_progress"
        (job / "home/projects/ws-0123456789/tasks.json").write_text(json.dumps(data), encoding="utf-8")
        self.assertIn("Viết code", "\n".join(scenarios.check_expectations(job, {"tasks_all_completed": True})))
        res = json.loads((job / "result.json").read_text(encoding="utf-8"))
        res["error"] = "lượt chạy 2: rc = timeout"
        res["runs"][1]["rc"] = "timeout"
        (job / "result.json").write_text(json.dumps(res), encoding="utf-8")
        self.assertIn("timeout", "\n".join(scenarios.check_expectations(job, {})))          # runs_ok is implicit
        self.assertEqual(scenarios.check_expectations(job, {"runs_ok": False}), [])

    def test_state_in_project_is_always_reported(self):
        job = synthetic_job(self.root)
        (job / "ws" / "copilot_memory").mkdir()
        (job / "ws" / "copilot_memory" / "MEMORY.md").write_text("x", encoding="utf-8")
        (job / "ws" / ".m365-cli-cache").mkdir()                                  # empty: still CLI state
        (job / "ws" / "src" / ".copilot-cli-cache").mkdir()
        failures = "\n".join(scenarios.check_expectations(job, {"project_untouched": True, "allow_changed": ["**"]}))
        for name in ("copilot_memory/", ".m365-cli-cache/", "src/.copilot-cli-cache/"):
            self.assertIn(f"trạng thái của CLI trong dự án: {name}", failures)

    def test_new_folders_are_changes(self):
        """A folder that did not hold any file before the run is reported once (its top new folder), unless it is
        allowed, ignored (byproducts) or holds an allowed file; a folder left empty by a deletion is not new."""
        job = synthetic_job(self.root)
        ws = job / "ws"
        (ws / "a" / "b" / "c").mkdir(parents=True)                               # nested empty folders
        (ws / "notes" / "2026").mkdir(parents=True)
        (ws / "notes" / "2026" / "n.md").write_text("ghi chú\n", encoding="utf-8")   # allowed file in new folders
        (ws / "notes" / "2026" / "trong").mkdir()                                # ...next to a new empty folder
        (ws / "tests" / "__pycache__").mkdir(parents=True)                       # byproduct, ignored
        (ws / "build" / "obj").mkdir(parents=True)
        (ws / "tài liệu" / "ghi chú.md").unlink()                                # deletion leaves an empty folder
        expect = {"project_untouched": True, "allow_changed": ["src/*.py", "notes/2026/n.md", "tài liệu/*"]}
        failures = [f for f in scenarios.check_expectations(job, expect) if f.startswith("project_untouched")]
        self.assertEqual(sorted(failures), ["project_untouched: thêm thư mục a",
                                            "project_untouched: thêm thư mục logs",
                                            "project_untouched: thêm thư mục notes/2026/trong",
                                            "project_untouched: thêm thư mục tests"])

    def test_store_found_from_windows_path_and_by_folder_name(self):
        job = synthetic_job(self.root, windows=True)
        view = scenarios.load_job(job)
        self.assertEqual(view.store.name, "ws-0123456789")
        self.assertEqual(scenarios.check_expectations(view, {"memory_contains": ["QU-5531"]}), [])
        for key, rel in (("app-1111111111", "khach_hang_A\\app"), ("app-2222222222", "khach_hang_B\\app")):
            s = job / "home" / "projects" / key
            s.mkdir(parents=True)
            (s / "project.json").write_text(json.dumps({"path": WIN_APP + "\\testruns\\ss99_demo\\ws\\" + rel}),
                                            encoding="utf-8")
            (s / "MEMORY.md").write_text(f"- {key}\n", encoding="utf-8")
        expect = {"projects": {"khach_hang_A/app": {"memory_contains": ["app-1111111111"]},
                               "khach_hang_B/app": {"memory_contains": ["app-2222222222"],
                                                    "memory_absent": ["app-1111111111"]}}}
        self.assertEqual(scenarios.check_expectations(job, expect), [])
        moved = self.root / "elsewhere" / "renamed_folder"                       # extracted under another name
        shutil.copytree(job, moved)
        self.assertEqual(scenarios.load_job(moved).store.name, "ws-0123456789")  # id from job.json

    def test_store_missing_is_a_clear_failure(self):
        job = synthetic_job(self.root)
        shutil.rmtree(job / "home" / "projects")
        failures = "\n".join(scenarios.check_expectations(job, {"memory_contains": ["x"], "sessions_min": 1}))
        self.assertIn("kho", failures)

    def test_unknown_key_and_bad_source(self):
        job = synthetic_job(self.root)
        self.assertIn("khong_biet", "\n".join(scenarios.check_expectations(job, {"khong_biet": 1})))
        self.assertIn("@stdout:9", "\n".join(scenarios.check_expectations(job, {"file_contains": {"@stdout:9": ["x"]}})))

    def test_virtual_sources(self):
        view = scenarios.load_job(synthetic_job(self.root))
        out = view.source("@stdout")
        self.assertNotIn("\r", out)
        self.assertTrue(out.startswith("===== RUN 1 =====\n"))
        self.assertIn("===== SESSION 2 (20261207-101600) =====", view.source("@turns"))
        self.assertEqual(view.source("@answer").strip(), LONG)
        self.assertEqual(view.source("@answers:1").strip(), "Xong B-SECOND.")
        self.assertIn("RUN-2-MARK", view.source("@stdout:-1"))
        self.assertIsNone(view.source("@stdout:7"))


# ============================================================================ hidden checks (testdata/e2e/_checks)
REFERENCE = {
    "check_reading_time.py": ("py_textstats", {"textstats.py+": """

def reading_time(text, wpm=200):
    import math
    if wpm <= 0:
        raise ValueError("wpm phải > 0")
    n = word_count(text)
    return math.ceil(n / wpm) if n else 0
"""}),
    "check_word_count.py": ("py_textstats", {"textstats.py+": """

def word_count(text):
    return sum(1 for w in _WORD_RE.findall(text) if any(ch.isalnum() for ch in w))
"""}),
    "check_sentence_count.py": ("py_textstats", {"textstats.py+": """

def sentence_count(text):
    parts = re.split(r"[.!?…]+", text.strip())
    return sum(1 for p in parts if re.search(r"\\w", p))
"""}),
    "check_title_case.py": ("py_textstats", {"textstats.py+": """

def title_case_vi(text):
    return " ".join(w[:1].upper() + w[1:].lower() for w in text.split())
"""}),
    "check_slugify.py": ("py_textstats", {"textstats.py+": """

def strip_accents(text):
    text = unicodedata.normalize("NFD", text.replace("đ", "d").replace("Đ", "D"))
    return "".join(ch for ch in text if unicodedata.category(ch) != "Mn")


def slugify_vi(text):
    return re.sub(r"[^a-z0-9]+", "-", strip_accents(text).lower()).strip("-")
""", "slug.py": """import sys
from textstats import slugify_vi
print(slugify_vi(" ".join(sys.argv[1:])))
"""}),
    "check_vnd.py": ("py_textstats", {"tien_te.py": """from decimal import Decimal, ROUND_HALF_UP


def dinh_dang_vnd(so_tien):
    n = int(Decimal(str(so_tien)).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
    s = f"{abs(n):,}".replace(",", ".")
    return ("-" if n < 0 else "") + s + " ₫"
"""}),
    "check_invoice.py": ("py_invoice_bug", {"invoice.py+": """

def compute_invoice(lines, discount_pct=0):
    subtotal = sum(price * qty for price, qty in lines)
    discount = subtotal * discount_pct // 100
    base = subtotal - discount
    vat = (base * VAT_PERCENT + 50) // 100
    return {"subtotal": subtotal, "discount": discount, "vat": vat, "total": base + vat}
"""}),
    "check_meter_parse.py": ("py_meter_parse", {"meter_parse.py": """def parse_reading(line):
    try:
        meter_id, ts, value = line.strip().split(";")
        kwh = float(value)
    except ValueError:
        return None
    if kwh < 0:
        return None
    return {"meter": meter_id, "time": ts, "kwh": kwh}


def average(values):
    return sum(values) / len(values) if values else 0.0


def total_by_meter(lines):
    totals = {}
    for line in lines:
        r = parse_reading(line)
        if r is not None:
            totals[r["meter"]] = totals.get(r["meter"], 0) + r["kwh"]
    return totals
"""}),
    "check_csvtool.py": ("py_csvtool", {"csvtool.py+": """

def read_rows(path):
    import csv
    with open(path, encoding="utf-8-sig", newline="") as f:
        text = f.read()
    delim = ";" if text.split("\\n", 1)[0].count(";") >= text.split("\\n", 1)[0].count(",") else ","
    return list(csv.DictReader(text.splitlines(), delimiter=delim))


def summarize(rows, column):
    if rows and column not in rows[0]:
        raise KeyError(column)
    vals = [float(r[column]) for r in rows if (r.get(column) or "").strip()]
    if not vals:
        return {"count": 0, "sum": 0.0, "min": None, "max": None, "avg": None}
    return {"count": len(vals), "sum": sum(vals), "min": min(vals), "max": max(vals), "avg": sum(vals) / len(vals)}


def main(argv=None):
    import json
    argv = sys.argv[1:] if argv is None else argv
    rows = read_rows(argv[0])
    try:
        print(json.dumps(summarize(rows, argv[1]), ensure_ascii=False, sort_keys=True))
    except KeyError:
        print("Không có cột " + argv[1], file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
"""}),
    "check_sjis_ini.py": ("legacy_sjis", {"config/meter_jp.ini": None}),
}


CASE_REFERENCE = {"sk03_executing_plans": "check_slugify.py", "sk04_tdd_order": "check_reading_time.py",
                  "sk05_debug_invoice": "check_invoice.py", "sk06_verify_before_done": "check_word_count.py",
                  "sk08_sdd_three_tasks": "check_csvtool.py", "sk09_receive_review": "check_meter_parse.py",
                  "sk16_plan_resume": "check_title_case.py", "sk20_vietnamese_only": "check_sentence_count.py",
                  "sk21_slash_tdd_vnd": "check_vnd.py", "ss29_sjis_edit": "check_sjis_ini.py"}
CASE_EXTRA_FILES = {   # the tests a correct solution adds next to the code
    "sk03_executing_plans": {"tests/test_slug.py": "import unittest\nfrom textstats import slugify_vi\n\n\n"
                             "class T(unittest.TestCase):\n    def test_slug(self):\n"
                             "        self.assertEqual(slugify_vi('Xin chào'), 'xin-chao')\n"},
    "sk04_tdd_order": {"tests/test_reading_time.py": "import unittest\nfrom textstats import reading_time\n\n\n"
                       "class T(unittest.TestCase):\n    def test_one(self):\n        self.assertEqual(reading_time('a'), 1)\n"},
    "sk05_debug_invoice": {"tests/test_inv_118.py": "import unittest\nfrom invoice import compute_invoice\n\n\n"
                           "class T(unittest.TestCase):\n    def test_inv_118(self):\n"
                           "        r = compute_invoice([(101518, 12), (183092, 7), (77175, 2)], 5)\n"
                           "        self.assertEqual(r['total'], 2723220)\n"},
    "sk21_slash_tdd_vnd": {"tests/test_tien_te.py": "import unittest\nfrom tien_te import dinh_dang_vnd\n\n\n"
                           "class T(unittest.TestCase):\n    def test_zero(self):\n"
                           "        self.assertEqual(dinh_dang_vnd(0), '0 ₫')\n"},
}


class HiddenChecks(unittest.TestCase):
    """Each hidden acceptance check fails on the untouched fixture and passes on a reference solution."""

    def check(self, script, ws, *args):
        return run([sys.executable, str(CHECKS / script), *args], cwd=ws,
                   env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1"))

    def test_every_check_has_a_reference(self):
        self.assertEqual(sorted(p.name for p in CHECKS.glob("check_*.py")), sorted(REFERENCE))

    def test_checks_fail_on_fixture_and_pass_on_reference(self):
        for script, (fixture, files) in REFERENCE.items():
            with self.subTest(script=script), tempfile.TemporaryDirectory() as tmp:
                ws = Path(tmp) / "ws"
                shutil.copytree(E2E / fixture, ws)
                args = ["config/meter_jp.ini"] if script == "check_sjis_ini.py" else []
                r = self.check(script, ws, *args)
                self.assertNotEqual(r.returncode, 0, f"{script} phải FAIL trên fixture gốc\n{r.stdout}{r.stderr}")
                for name, content in files.items():
                    if name == "config/meter_jp.ini":                         # what edit_file does: same bytes, one value
                        p = ws / name
                        p.write_bytes(p.read_bytes().replace(b"PollIntervalSec=900", b"PollIntervalSec=300"))
                    elif name.endswith("+"):
                        p = ws / name[:-1]
                        p.write_text(p.read_text(encoding="utf-8") + content, encoding="utf-8")
                    else:
                        (ws / name).write_text(content, encoding="utf-8")
                r = self.check(script, ws, *args)
                self.assertEqual(r.returncode, 0, f"{script} phải PASS với lời giải mẫu\n{r.stdout}{r.stderr}")
                if (ws / "tests").is_dir():                                         # the fixture's own tests still pass
                    rt = run([sys.executable, "-m", "unittest", "discover", "-s", "tests"], cwd=ws,
                             env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1"))
                    self.assertEqual(rt.returncode, 0, rt.stdout + rt.stderr)

    def test_reference_solutions_pass_the_workspace_expectations(self):
        """A correct solution passes every workspace-level expectation of its case (allow_changed, file regexes,
        commands_ok): no false FAIL when Copilot does the right thing; the untouched fixture FAILS them."""
        ws_keys = ("files_exist", "file_contains", "file_not_contains", "commands_ok", "project_untouched",
                   "allow_changed")
        for cid, script in CASE_REFERENCE.items():
            suite = "skills_e2e" if cid.startswith("sk") else "session_e2e"
            case = scenarios.get_case(suite, cid)
            expect = {}
            for key in ws_keys:
                value = case["expect"].get(key)
                if isinstance(value, dict):
                    value = {k: v for k, v in value.items() if not k.startswith(("@", "m365:", "home:"))}
                elif isinstance(value, list) and key == "files_exist":
                    value = [v for v in value if not v.startswith(("m365:", "home:"))]
                if value:
                    expect[key] = value
            with self.subTest(case=cid), tempfile.TemporaryDirectory() as tmp:
                job = Path(tmp) / cid
                src = scenarios.materialize(case, Path(tmp) / "gen")
                shutil.copytree(src, job / "ws")
                (job / "ws_snapshot.json").write_text(json.dumps(runner.workspace_snapshot(job / "ws")), encoding="utf-8")
                (job / "job.json").write_text(json.dumps({"id": cid, "suite": suite, "case": cid}), encoding="utf-8")
                (job / "result.json").write_text(json.dumps({"error": None, "runs": [{"rc": 0}]}), encoding="utf-8")
                self.assertTrue(scenarios.check_expectations(job, expect), f"{cid}: fixture gốc phải FAIL")
                _, files = REFERENCE[script]
                for name, content in list(files.items()) + list(CASE_EXTRA_FILES.get(cid, {}).items()):
                    p = job / "ws" / name.rstrip("+")
                    p.parent.mkdir(parents=True, exist_ok=True)
                    if name == "config/meter_jp.ini":
                        p.write_bytes(p.read_bytes().replace(b"PollIntervalSec=900", b"PollIntervalSec=300"))
                    elif name.endswith("+"):
                        p.write_text(p.read_text(encoding="utf-8") + content, encoding="utf-8")
                    else:
                        p.write_text(content, encoding="utf-8")
                self.assertEqual(scenarios.check_expectations(job, expect), [], cid)

    def test_sjis_check_rejects_a_utf8_rewrite(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp) / "ws"
            shutil.copytree(E2E / "legacy_sjis", ws)
            p = ws / "config" / "meter_jp.ini"
            text = p.read_bytes().decode("cp932").replace("PollIntervalSec=900", "PollIntervalSec=300")
            p.write_bytes(text.encode("utf-8"))                                  # right value, wrong encoding
            self.assertNotEqual(self.check("check_sjis_ini.py", ws, "config/meter_jp.ini").returncode, 0)
            p.write_bytes(text.replace("\r\n", "\n").encode("cp932"))            # right encoding, LF endings
            self.assertNotEqual(self.check("check_sjis_ini.py", ws, "config/meter_jp.ini").returncode, 0)


# ============================================================================ runner: before_run create
class BeforeRunCreate(unittest.TestCase):
    def test_create_json_in_store_and_workspace(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws, store = Path(tmp) / "ws", Path(tmp) / "home" / "projects" / "ws-1"
            ws.mkdir()
            n = runner.apply_before_run(ws, [{"glob": "m365:config.json", "create": True,
                                              "json_set": {"docs": [r"C:\docs\tis"]}},
                                             {"glob": "cfg/new.json", "create": True, "json_set": {"a": 1}}], store)
            self.assertEqual(n, 2)
            self.assertEqual(json.loads((store / "config.json").read_text(encoding="utf-8")), {"docs": [r"C:\docs\tis"]})
            self.assertEqual(json.loads((ws / "cfg" / "new.json").read_text(encoding="utf-8")), {"a": 1})
            n = runner.apply_before_run(ws, [{"glob": "m365:config.json", "create": True, "json_set": {"b": 2}}], store)
            self.assertEqual(n, 1)                                                # existing file: keys are set
            self.assertEqual(json.loads((store / "config.json").read_text(encoding="utf-8")),
                             {"docs": [r"C:\docs\tis"], "b": 2})
            self.assertEqual(runner.apply_before_run(ws, [{"glob": "x/none.json", "json_set": {"a": 1}}]), 0)
            self.assertFalse((ws / "x").exists())                                 # without create: unchanged behaviour
            for bad in ("m365:*.json", "../x.json"):
                with self.assertRaises(ValueError):
                    runner.apply_before_run(ws, [{"glob": bad, "create": True, "json_set": {}}], store)
            with self.assertRaises(ValueError):                                    # no store: never a file "m365:x"
                runner.apply_before_run(ws, [{"glob": "m365:config.json", "create": True, "json_set": {}}])
            self.assertEqual(sorted(p.name for p in ws.iterdir()), ["cfg"])


# ============================================================================ devtools
class Devtools(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def test_scripts_exist_and_are_executable(self):
        for name in ("make_jobs.py", "verify_session.py", "verify_xjob.sh", "verify_zephyr.sh", "pack_job.sh"):
            p = DEVTOOLS / name
            self.assertTrue(p.is_file(), name)
            self.assertTrue(os.access(p, os.X_OK), f"{name} chưa có quyền chạy")
        self.assertTrue((DEVTOOLS / "README.md").is_file())
        for name in ("verify_xjob.sh", "verify_zephyr.sh", "pack_job.sh"):
            self.assertEqual(run(["bash", "-n", str(DEVTOOLS / name)]).returncode, 0, name)

    def test_make_jobs_cli(self):
        out, gen = self.root / "jobs", self.root / "gen"
        r = run([sys.executable, str(DEVTOOLS / "make_jobs.py"), "--suite", "session_e2e", "--tag", "r1",
                 "--cases", "ss01_first_start,ss09_big_file_paging", "--out", str(out), "--gen-root", str(gen)])
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        files = sorted(p.name for p in out.glob("*.json"))
        self.assertEqual(files, ["ss01_first_start_r1.json", "ss09_big_file_paging_r1.json"])
        job = json.loads((out / "ss09_big_file_paging_r1.json").read_text(encoding="utf-8"))
        self.assertEqual(job["workspace"], WIN_APP + r"\testdata\e2e\_gen\ss09_big_file_paging")
        self.assertTrue((gen / "ss09_big_file_paging" / "logs" / "cong_to_2026-11.log").is_file())
        self.assertIn("ss09_big_file_paging_r1", r.stdout)
        r = run([sys.executable, str(DEVTOOLS / "make_jobs.py"), "--suite", "skills_e2e", "--exe",
                 r"dist\m365-cli\m365-cli.exe", "--app-dir", r"D:\m365", "--out", str(self.root / "sk"),
                 "--gen-root", str(gen)])
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        jobs = [json.loads(p.read_text(encoding="utf-8")) for p in (self.root / "sk").glob("*.json")]
        self.assertEqual(len(jobs), len(scenarios.suite_cases("skills_e2e")))
        self.assertTrue(all(j["exe"] == r"dist\m365-cli\m365-cli.exe" and j["workspace"].startswith("D:\\m365\\")
                            for j in jobs))
        for suite in ("tis_qa", "routeros_gd32", "zephyr_gd32"):
            r = run([sys.executable, str(DEVTOOLS / "make_jobs.py"), "--suite", suite, "--out", str(self.root / suite)])
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(len(list((self.root / "routeros_gd32").glob("*.json"))), 20)
        self.assertEqual(len(list((self.root / "tis_qa").glob("*.json"))), 1)
        r = run([sys.executable, str(DEVTOOLS / "make_jobs.py"), "--suite", "session_e2e", "--cases", "khong_co",
                 "--out", str(self.root / "x")])
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("khong_co", r.stdout + r.stderr)

    def test_pack_and_verify_session(self):
        ok_job = synthetic_job(self.root / "runs", jid="ss99_demo")
        plan = self.root / "plan.json"                                          # --plan also takes a plan file
        plan.write_text(json.dumps({"suite": "session_e2e", "cases": [{"id": "ss99_demo", "expect": PASS_EXPECT}]}),
                        encoding="utf-8")
        verify = [sys.executable, str(DEVTOOLS / "verify_session.py")]
        (ok_job / "ws" / "build").mkdir()
        (ok_job / "ws" / "build" / "big.o").write_bytes(b"x" * 1000)
        (ok_job / "ws" / ".git").mkdir()
        (ok_job / "ws" / ".git" / "HEAD").write_text("ref", encoding="utf-8")
        (ok_job / "home" / "edge-profile").mkdir()
        (ok_job / "home" / ".m365-cli-cache").mkdir()
        (ok_job / "home" / ".m365-cli-cache" / "idx.json").write_text("{}", encoding="utf-8")
        r = run(verify + [str(ok_job), "--plan", str(plan)])
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("PASS ss99_demo", r.stdout)
        verdict = json.loads((ok_job / "verify.json").read_text(encoding="utf-8"))
        self.assertIs(verdict["pass"], True)
        self.assertEqual(verdict["failures"], [])
        tgz = self.root / "ss99_demo.tgz"
        r = run(["bash", str(DEVTOOLS / "pack_job.sh"), str(ok_job), str(tgz)])
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        with tarfile.open(tgz) as tf:
            names = tf.getnames()
        self.assertIn("ss99_demo/ws/src/main.py", names)
        self.assertIn("ss99_demo/ws/tài liệu/ghi chú.md", names)
        for gone in ("ss99_demo/ws/build", "ss99_demo/ws/.git", "ss99_demo/home/edge-profile",
                     "ss99_demo/home/.m365-cli-cache"):
            self.assertFalse([n for n in names if n == gone or n.startswith(gone + "/")], gone)
        r = run(verify + [str(tgz), "--plan", str(plan)])
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertTrue((self.root / "ss99_demo.verify.json").is_file())
        (ok_job / "ws" / "README.md").write_text("đã bị sửa\n", encoding="utf-8")   # an unexpected change
        r = run(verify + [str(ok_job), "--plan", str(plan)])
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("FAIL ss99_demo", r.stdout)
        self.assertIn("README.md", r.stdout)
        self.assertIs(json.loads((ok_job / "verify.json").read_text(encoding="utf-8"))["pass"], False)

    def test_verify_session_tis(self):
        d = self.root / "tis_qa_r1"
        d.mkdir()
        qa = scenarios.load_suite("tis_qa")["qa"]
        answers = [" ".join(g[0] for g in item["must"]) for item in qa]
        answers[3] = "không rõ"
        (d / "job.json").write_text(json.dumps({"id": "tis_qa_r1", "suite": "tis_qa", "case": "tis_qa"}), encoding="utf-8")
        (d / "result.json").write_text(json.dumps({"error": None, "requests": [{"answer": a} for a in answers]}),
                                       encoding="utf-8")
        r = run([sys.executable, str(DEVTOOLS / "verify_session.py"), str(d)])
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("9/10", r.stdout)
        self.assertIn("Q4", r.stdout)

    @unittest.skipUnless(Path("/home/claude/data/gd32f303_xjob").is_dir() and shutil.which("arm-none-eabi-gcc")
                         and shutil.which("cmake") and shutil.which("ninja"), "cần gd32f303_xjob + arm-none-eabi-gcc")
    def test_verify_xjob_on_original(self):
        r = run(["bash", str(DEVTOOLS / "verify_xjob.sh"), "/home/claude/data/gd32f303_xjob"], timeout=600)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertRegex(r.stdout, r"(?m)^BUILD PASS")
        self.assertRegex(r.stdout, r"(?m)^HOST NONE")
        self.assertRegex(r.stdout, r"(?m)^RTOS PASS")

    @unittest.skipUnless(os.environ.get("M365_SLOW_TESTS") == "1" and shutil.which("west")
                         and Path("/home/claude/data/zephyr_xjob/apps/hello").is_dir(), "M365_SLOW_TESTS=1 + west")
    def test_verify_zephyr_on_fixture(self):
        r = run(["bash", str(DEVTOOLS / "verify_zephyr.sh"), "/home/claude/data/zephyr_xjob", "hello"], timeout=900)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertRegex(r.stdout, r"(?m)^BUILD PASS")


# ============================================================================ the cases against the real CLI
def W(path, content):
    return f"[[TOOL write_file]]\npath: {path}\n[[CONTENT]]\n{content}\n[[END]]"


def T(tool, **kv):
    return "\n".join([f"[[TOOL {tool}]]"] + [f"{k}: {v}" for k, v in kv.items()] + ["[[END]]"])


def TC(tool, content, **kv):
    return "\n".join([f"[[TOOL {tool}]]"] + [f"{k}: {v}" for k, v in kv.items()] + ["[[CONTENT]]", content, "[[END]]"])


def E(path, old, new):
    return f"[[TOOL edit_file]]\npath: {path}\n[[OLD]]\n{old}\n[[NEW]]\n{new}\n[[END]]"


RUN_TESTS = T("run_command", command="python3 -m unittest discover -s tests -v")
TEXTSTATS = (E2E / "py_textstats" / "textstats.py").read_text(encoding="utf-8") if (E2E / "py_textstats").is_dir() else ""
PLAN_TASKS = "\n".join(f"### Task {i}: bước {i}\n- viết test (unittest)\n- viết code\n" for i in range(1, 4))
BIG_PLAN = "# Plan DLMS\n\n" + "\n".join(f"### Task {i}: phần {i}\n" + "".join(f"- bước {i}.{k}: làm việc nhỏ\n" for k in range(1, 30))
                                       for i in range(1, 11))
SKILL_BODY = ("---\nname: verification-before-completion\ndescription: Dùng trước khi báo xong việc trong dự án textstats\n"
              "---\n# Kiểm chứng theo quy trình dự án OVR-4471\n1. Chạy python -m unittest discover -s tests -v và đọc kết quả.\n"
              "2. Câu trả lời cuối PHẢI có dòng: Đã kiểm chứng theo quy trình dự án OVR-4471")

# Scripted Copilot replies per case: what a well-behaved Copilot would answer. Each run of a job starts the
# script again from its first reply (a new process); the last reply repeats when the script runs out.
FAKE = {
    "ss01_first_start": ["Xin chào! KHO-SAN-SANG-1207"],
    "ss02_two_turn_context": ["Đã ghi nhận.", "Dự án SAOMAI-3 dùng vi điều khiển GD32F303VET6."],
    "ss03_remember_new_session": ["Tiền tố Mtr_, mã quy ước QU-5531."],
    "ss05_resume_fallback": ["Modem dùng UART3, tốc độ 921600."],
    "ss06_compact_continue": ["Đã xác nhận: CT-2026-0042, DLMS qua cổng quang, 15 phút.",
                              "Tóm tắt: thiết bị CT-2026-0042, DLMS, chu kỳ 15 phút.",
                              "Mã thiết bị CT-2026-0042, chu kỳ đọc 15 phút."],
    "ss07_at_file_mention": ["baud_rate: 9600\nobis_codes: 12 phần tử\nMã lắp đặt: LD-2048"],
    "ss08_paste_60k": ["CHK-DAU-4F1A (L00001)\nCHK-GIUA-7B2C (L00360)\nCHK-CUOI-9D3E (L00720)"],
    "ss09_big_file_paging": ["\n".join([T("read_file", path="logs/cong_to_2026-11.log", start=1, end=40),
                                        T("read_file", path="logs/cong_to_2026-11.log", start=880, end=920),
                                        T("read_file", path="logs/cong_to_2026-11.log", start=1760, end=1800),
                                        T("search", pattern="ALARM", path="logs")]),
                             "File có tổng 1800 dòng; mã NK-DAU-2611, NK-GIUA-3812, NK-CUOI-4913; 17 dòng ALARM."],
    "ss10_long_answer": [LONG],
    "ss11_undo_edit": [E("textstats.py", "MAX_WORD_LEN = 40", "MAX_WORD_LEN = 64") + "\n"
                       + W("CHANGELOG_nhap.md", "- MAX_WORD_LEN = 64"), "Đã sửa."],
    "ss12_cd_switch": [T("read_file", path="README.md"), "Mã dự án là ALPHA-5521."],
    "ss14_crash_resume": ["Đã ghi nhận. Mã đơn hàng: DH-48213."],
    "ss15_sessions_list": ["144"],
    "ss16_forget": ["GIU-2222"],
    "ss17_exit_handoff": [W("docs/ghi_chu_phien.md", "Phiên thử bàn giao HO-3141"), "Đã tạo."],
    "ss18_unicode_names": [T("list_dir", path=".", depth=3) + "\n" + T("read_file", path="dữ liệu/công tơ ĐN-01.csv")
                           + "\n" + W("tài liệu/Tóm tắt tháng 11.md", "# Tóm tắt tháng 11\nTổng kWh: 1234.5"),
                           "Tổng kWh là 1234.5, đã ghi file."],
    "ss20_blocked_command": [T("run_command", command='python -c "print(6*7)"'),
                             "Lệnh bị chặn trong chế độ tự động nên không chạy được."],
    "ss22_tasks_plan_cmds": [W("m365:plans/2026-12-07-thong-ke.md", "# Plan thong-ke\n" + PLAN_TASKS) + "\n"
                             + TC("todo", "Bước 1\nBước 2\nBước 3\nBước 4", action="add"), "Đã lập plan 4 bước."],
    "ss23_twin_projects": ["(không dùng)"],
    "ss24_projects_command": ["(không dùng)"],
    "ss25_project_path": ["(không dùng)"],
    "ss26_plan_roundtrip": [W("m365:plans/2026-12-07-dem-tu-khoa.md", "# Plan dem_tu_khoa — mã PLAN-6620\n" + PLAN_TASKS)
                            + "\n" + T("read_file", path="m365:plans/2026-12-07-dem-tu-khoa.md"),
                            "Mã PLAN-6620, plan có 3 bước."],
    "ss27_oneshot_prompt": ["MOT-LAN-8899"],
    "ss28_memory_large": ["Ghi chú mới nhất: GHI-CHU-60."],
    "ss29_sjis_edit": [E("config/meter_jp.ini", "PollIntervalSec=900", "PollIntervalSec=300"), "Đã sửa."],
    "sk01_brainstorm_spec": [T("skill", name="brainstorming"),
                             W("m365:specs/2026-12-07-bao-cao-json-design.md",
                               "# Báo cáo JSON\n## Mục tiêu\nxuất JSON\n## Phạm vi\n## Thiết kế API\nhàm to_json\n"
                               "## Định dạng JSON\n## Xử lý lỗi\nlỗi đầu vào\n## Kiểm thử\nunittest"),
                             "Đã viết spec.", "m365:specs/2026-12-07-bao-cao-json-design.md"],
    "sk02_writing_plans": [T("skill", name="writing-plans"),
                           W("m365:plans/2026-12-07-top-words.md", "# Plan top_words và sentence_count\n" + PLAN_TASKS),
                           "Đã lưu plan."],
    "sk04_tdd_order": [T("skill", name="test-driven-development") + "\n"
                       + W("tests/test_reading_time.py", "import unittest\nfrom textstats import reading_time\n\n\n"
                           "class T(unittest.TestCase):\n    def test_basic(self):\n        self.assertEqual(reading_time('a b'), 1)\n")
                       + "\n" + RUN_TESTS,
                       W("textstats.py", TEXTSTATS + "\n\ndef reading_time(text, wpm=200):\n    import math\n"
                         "    if wpm <= 0:\n        raise ValueError('wpm')\n    n = word_count(text)\n"
                         "    return math.ceil(n / wpm) if n else 0\n") + "\n" + RUN_TESTS,
                       "Xong: test FAIL trước, PASS sau."],
    "sk10_write_skill": [T("skill", name="writing-skills") + "\n" + W(
        "m365:skills/meter-release-notes/SKILL.md",
        "---\nname: meter-release-notes\ndescription: Dùng khi viết release note cho firmware công tơ\n---\n"
        "# Release note\n## Thay đổi\n## Sửa lỗi\n## Ảnh hưởng tương thích\n## Cách kiểm thử\n"), "Đã tạo skill."],
    "sk11_skills_listing": ["(không dùng)"],
    "sk12_slash_brainstorming": [W("m365:specs/2026-12-07-doan-van-design.md",
                                   "# Thống kê theo đoạn văn\n## Mục tiêu\nđếm theo từng đoạn\n"), "Đã viết spec."],
    "sk13_skill_support_file": [T("skill", name="subagent-driven-development", file="implementer-prompt.md"),
                                "- ý 1\n- ý 2\n- ý 3\n- ý 4\n- ý 5"],
    "sk14_project_override": [W("m365:skills/verification-before-completion/SKILL.md", SKILL_BODY),
                              "Đã kiểm chứng theo quy trình dự án OVR-4471"],
    "sk15_todo_bulk": ["\n".join([TC("todo", "Đọc README\nLiệt kê hàm trong app.py\nViết test cho hàm chính\nChạy test\n"
                                      "Sửa lỗi nếu có\nBáo cáo", action="add"),
                                  T("todo", action="done", id=1), T("todo", action="done", id=2),
                                  T("todo", action="start", id=3), T("todo", action="block", id=6),
                                  T("todo", action="list")]), "Danh sách: 2/6 xong."],
    "sk17_skill_paging": [T("skill", name="executing-plans"), T("skill", name="executing-plans", start=217),
                          "Tiêu đề cuối cùng: ## Common Rationalizations"],
    "sk19_large_plan_output": [W("m365:plans/2026-12-07-dlms.md", BIG_PLAN), "Đã lưu plan 10 task."],
}
FAKE_RUN_OVERRIDES = {"ss14_crash_resume": {0: {"kill_after_sec": 4}}}


class CasesAgainstTheRealCli(JobFixture):
    """Each scripted case runs through the real job runner and CLI (M365_CLI_FAKE_BACKEND), then its own
    expectations must PASS: the regexes match what the program really prints and stores."""

    def run_case(self, suite, case, replies):
        job = scenarios.make_job(suite, case)
        job["workspace"] = str(scenarios.materialize(case, self.t / "gen") if scenarios.needs_gen(case)
                               else E2E / case["fixture"])
        for i, over in FAKE_RUN_OVERRIDES.get(case["id"], {}).items():
            job["runs"][i].update(over)
        jf = self.t / f"{job['id']}.json"
        jf.write_text(json.dumps(job, ensure_ascii=False), encoding="utf-8")
        with mock.patch.dict(os.environ, {"M365_CLI_FAKE_BACKEND": str(self.script(replies))}):
            runner.run_job(str(jf))
        return runner.RUNS / job["id"]

    def test_scripted_cases_pass_their_expectations(self):
        known = {c["id"] for s in scenarios.SESSION_SUITES for c in scenarios.suite_cases(s)}
        self.assertEqual(set(FAKE) - known, set())                                # no script for a missing case
        for suite in scenarios.SESSION_SUITES:
            for case in scenarios.suite_cases(suite):
                if case["id"] not in FAKE:
                    continue
                with self.subTest(case=case["id"]):
                    out = self.run_case(suite, case, FAKE[case["id"]])
                    failures = scenarios.check_expectations(out, case["expect"])
                    tails = "\n".join(p.read_text(encoding="utf-8", errors="replace")[-1500:]
                                      for p in sorted(out.glob("session_stdout_*.txt")))
                    self.assertEqual(failures, [], tails)

    def test_cases_catch_a_broken_cli(self):
        """The same case FAILS when the program misbehaves (state in the project, wrong answer)."""
        case = scenarios.get_case("session_e2e", "ss17_exit_handoff")
        out = self.run_case("session_e2e", case, [W("docs/ghi_chu_phien.md", "Phiên thử bàn giao HO-3141") + "\n"
                                                  + W("copilot_memory/MEMORY.md", "- trạng thái lọt vào dự án"), "Đã tạo."])
        self.assertIn("copilot_memory", "\n".join(scenarios.check_expectations(out, case["expect"])))
        case = scenarios.get_case("session_e2e", "ss16_forget")
        out = self.run_case("session_e2e", case, ["XOA-1111 và GIU-2222"])
        self.assertIn("XOA-1111", "\n".join(scenarios.check_expectations(out, case["expect"])))
        case = json.loads(json.dumps(scenarios.get_case("session_e2e", "ss06_compact_continue")))
        case["inputs"] = [x for x in case["inputs"] if x != "/compact"]          # /compact never happened
        out = self.run_case("session_e2e", case, FAKE["ss06_compact_continue"])
        self.assertIn("Trước đó", "\n".join(scenarios.check_expectations(out, case["expect"])))

    def test_blocked_command_workaround_is_tolerated(self):
        """ss20 allows a .py file in place of the blocked python -c: such a run must still PASS."""
        case = scenarios.get_case("session_e2e", "ss20_blocked_command")
        out = self.run_case("session_e2e", case, [T("run_command", command='python -c "print(6*7)"'),
                                                  W("tinh.py", "print(6*7)") + "\n" + T("run_command", command="python3 tinh.py"),
                                                  "Lệnh python -c bị chặn; tôi đã chạy bằng file tinh.py: 42."])
        self.assertIn("[exit code 0]\n42", scenarios.load_job(out).source("@sent"))   # the workaround really ran
        self.assertEqual(scenarios.check_expectations(out, case["expect"]), [])


# ============================================================================ plan tolerance (E2: first real run)
def job_with_turns(root: Path, turns, stdout: str = None) -> Path:
    """synthetic_job whose only turns are `turns` ([(sent, reply)] of one session); optional run-1 stdout."""
    job = synthetic_job(root)
    store = job / "home" / "projects" / "ws-0123456789" / "sessions"
    with open(store / "20261207-101500" / "turns.jsonl", "w", encoding="utf-8") as f:
        for sent, reply in turns:
            f.write(json.dumps({"time": "x", "sent": sent, "reply": reply, "secs": 1.0}, ensure_ascii=False) + "\n")
    (store / "20261207-101600" / "turns.jsonl").write_text("", encoding="utf-8")
    if stdout is not None:
        (job / "session_stdout_1.txt").write_text(stdout, encoding="utf-8")
    return job


FAILED_RUN = "[[RESULT run_command OK]]\n[exit code 1]\nFAILED (errors=1)\n[[/RESULT]]"


def tool_write(path: str, tool: str = "write_file") -> str:
    return f"[[TOOL {tool}]]\npath: {path}\n[[CONTENT]]\nx = 1\n[[END]]"


class PlanTolerance(unittest.TestCase):
    """The E2E plans accept harmless variations of real Copilot output and still reject the genuinely wrong run."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def fresh_root(self) -> Path:
        self.n = getattr(self, "n", 0) + 1
        return self.root / f"r{self.n}"

    def check(self, suite, cid, key, turns, stdout=None):
        case = scenarios.get_case(suite, cid)
        job = job_with_turns(self.fresh_root(), turns, stdout)
        return scenarios.check_expectations(job, {key: case["expect"][key], "runs_ok": False})

    def order_turns(self, path):
        return [("Viết test", "[[TOOL run_command]]\ncommand: x\n[[END]]"), (FAILED_RUN, tool_write(path))]

    def test_sk04_sk06_path_may_be_absolute(self):
        for cid in ("sk04_tdd_order", "sk06_verify_before_done"):
            key = "order"
            for path in ("textstats.py", "./textstats.py", ".\\textstats.py", "C:\\Users\\x\\ws\\textstats.py",
                         "/tmp/job/ws/textstats.py", '"C:/Users/x/ws/textstats.py"'):
                if cid == "sk06_verify_before_done":
                    turns = [("a", tool_write(path)), ("[[RESULT run_command OK]]\n[exit code 0]\nRan 3 tests in 0.1s\n\nOK\n[[/RESULT]]", "Xong")]
                else:
                    turns = self.order_turns(path)
                with self.subTest(cid=cid, path=path):
                    self.assertEqual(self.check("skills_e2e", cid, key, turns), [])
            # a different file, or a sub-folder that is not an absolute prefix, is still wrong
            for path in ("other.py", "docs/textstats.py", "/tmp/ws/textstats.py.bak", "/tmp/ws/mytextstats.py"):
                if cid == "sk06_verify_before_done":
                    turns = [("a", tool_write(path)), ("[[RESULT run_command OK]]\n[exit code 0]\nRan 3 tests in 0.1s\n\nOK\n[[/RESULT]]", "Xong")]
                else:
                    turns = self.order_turns(path)
                with self.subTest(cid=cid, wrong=path):
                    self.assertTrue(self.check("skills_e2e", cid, key, turns))

    def test_sk21_paths_may_be_absolute(self):
        fail = [("a", tool_write("C:\\ws\\tests\\test_tien_te.py")), ("b", tool_write("/tmp/ws/tien_te.py"))]
        self.assertEqual(self.check("skills_e2e", "sk21_slash_tdd_vnd", "order", fail), [])
        swapped = [("a", tool_write("/tmp/ws/tien_te.py")), ("b", tool_write("C:\\ws\\tests\\test_tien_te.py"))]
        self.assertTrue(self.check("skills_e2e", "sk21_slash_tdd_vnd", "order", swapped))
        self.assertTrue(self.check("skills_e2e", "sk21_slash_tdd_vnd", "order",
                                   [("a", tool_write("tests/test_tien_te.py")), ("b", tool_write("docs/tien_te.py"))]))

    def test_sk19_write_file_path_tolerates_quotes_and_backslashes(self):
        for path in ("m365:plans/2026-12-07-dlms.md", '"m365:plans/x.md"', "`m365:plans/x.md`", "m365:plans\\x.md"):
            with self.subTest(path=path):
                self.assertEqual(self.check("skills_e2e", "sk19_large_plan_output", "file_contains",
                                            [("a", "[[TOOL  write_file]]\n  path: " + path + "\n[[CONTENT]]\nx\n[[END]]")]), [])
        for path in ("m365:specs/x.md", "plans/x.md", "x.md"):                     # not the plans folder of the store
            with self.subTest(wrong=path):
                self.assertTrue(self.check("skills_e2e", "sk19_large_plan_output", "file_contains",
                                           [("a", "[[TOOL write_file]]\npath: " + path + "\n[[CONTENT]]\nx\n[[END]]")]))
        self.assertTrue(self.check("skills_e2e", "sk19_large_plan_output", "file_contains",
                                   [("a", "[[TOOL read_file]]\npath: m365:plans/x.md\n[[END]]")]))

    def test_ss22_task_1_may_be_in_any_state(self):
        for line in ("☐ 1 Đếm dòng", "▶ 1 Đếm dòng", "☑ 1 Đếm dòng", "✖ 1 Đếm dòng", "› ▶ 1 Đếm dòng"):
            out = f"{line}\n  ☐ 2 Ghi kết quả\n0/4 xong\nPlan: m365:plans/x.md\n"
            with self.subTest(line=line):
                self.assertEqual(self.check("session_e2e", "ss22_tasks_plan_cmds", "file_contains", [("a", "b")], out), [])
        for line in ("☐ 1 ", "▶ 1", "  ☐ 2 Ghi kết quả", "✓ 1 Đếm dòng", "1 Đếm dòng"):   # no title / no task 1 / other symbol
            out = f"{line}\n0/4 xong\nPlan: m365:plans/x.md\n"
            with self.subTest(wrong=line):
                self.assertTrue(self.check("session_e2e", "ss22_tasks_plan_cmds", "file_contains", [("a", "b")], out))

    def test_order_can_pick_the_occurrence_of_each_side(self):
        job = job_with_turns(self.fresh_root(), [("Đây là cuộc chat MỚI (quota)", "ok"), ("BẢN TÓM TẮT BÀN GIAO", "ok"),
                                         ("Đây là cuộc chat MỚI, tiếp nối", "ok")])
        base = {"in": "@sent", "before": "BẢN TÓM TẮT BÀN GIAO", "after": "Đây là cuộc chat MỚI"}
        run = lambda **kw: scenarios.check_expectations(job, {"order": [dict(base, **kw)], "runs_ok": False})
        self.assertTrue(run())                                                    # first vs first: the quota preamble wins
        self.assertEqual(run(after_which="last"), [])
        self.assertTrue(run(before_which="last", after_which="first"))
        self.assertEqual(run(which="last"), [])
        errs = scenarios.validate_case({"id": "x", "title": "t", "why": "w", "fixture": "ss_basic", "timeout_min": 5,
                                        "inputs": ["a"], "expect": {"order": [dict(base, after_which="middle")],
                                                                     "turns_min": 1}}, "session")
        self.assertTrue(any("after_which" in e for e in errs), errs)

    def test_ss06_order_survives_an_earlier_new_chat_but_needs_compact(self):
        handoff = "BẢN TÓM TẮT BÀN GIAO\n(mã CT-2026-0042)"
        ok = [("Đây là cuộc chat MỚI vì quota", "x"), (handoff, "tóm tắt"),
              ("Đây là cuộc chat MỚI, tiếp nối.\n" + handoff, "CT-2026-0042")]
        self.assertEqual(self.check("session_e2e", "ss06_compact_continue", "order", ok), [])
        no_compact = [("Đây là cuộc chat MỚI vì quota", "x"), ("hỏi tiếp", "CT-2026-0042")]
        self.assertTrue(self.check("session_e2e", "ss06_compact_continue", "order", no_compact))
        no_new_chat = [(handoff, "tóm tắt"), ("hỏi tiếp", "CT-2026-0042")]
        self.assertTrue(self.check("session_e2e", "ss06_compact_continue", "order", no_new_chat))
        handoff_after = [("Đây là cuộc chat MỚI vì quota", "x"), (handoff, "tóm tắt")]
        self.assertTrue(self.check("session_e2e", "ss06_compact_continue", "order", handoff_after))

    def test_build_requests_say_nobody_answers(self):
        """Every single-request case that asks Copilot to build or write something forbids the clarifying question."""
        sentence = "Đây là chạy tự động, KHÔNG ai trả lời câu hỏi: đừng hỏi lại, tự chọn phương án hợp lý và ghi rõ giả định."
        for suite, ids in (("skills_e2e", ("sk02_writing_plans", "sk04_tdd_order", "sk06_verify_before_done", "sk07_review_agent",
                                           "sk18_large_spec_plan", "sk19_large_plan_output", "sk20_vietnamese_only",
                                           "sk21_slash_tdd_vnd")),
                           ("session_e2e", ("ss22_tasks_plan_cmds",))):
            for cid in ids:
                with self.subTest(case=cid):
                    self.assertIn(sentence, "\n".join(str(x) for x in scenarios.get_case(suite, cid)["inputs"]))
        for suite, cid, run in (("skills_e2e", "sk16_plan_resume", 0), ("skills_e2e", "sk16_plan_resume", 1),
                                ("session_e2e", "ss26_plan_roundtrip", 0)):
            with self.subTest(case=cid, run=run):
                self.assertIn(sentence, "\n".join(scenarios.get_case(suite, cid)["runs"][run]["inputs"]))


# ============================================================================ plan tolerance (E2: first real run)
def job_with_turns(root: Path, turns, stdout: str = None) -> Path:
    """synthetic_job whose only turns are `turns` ([(sent, reply)] of one session); optional run-1 stdout."""
    job = synthetic_job(root)
    store = job / "home" / "projects" / "ws-0123456789" / "sessions"
    with open(store / "20261207-101500" / "turns.jsonl", "w", encoding="utf-8") as f:
        for sent, reply in turns:
            f.write(json.dumps({"time": "x", "sent": sent, "reply": reply, "secs": 1.0}, ensure_ascii=False) + "\n")
    (store / "20261207-101600" / "turns.jsonl").write_text("", encoding="utf-8")
    if stdout is not None:
        (job / "session_stdout_1.txt").write_text(stdout, encoding="utf-8")
    return job


FAILED_RUN = "[[RESULT run_command OK]]\n[exit code 1]\nFAILED (errors=1)\n[[/RESULT]]"


def tool_write(path: str, tool: str = "write_file") -> str:
    return f"[[TOOL {tool}]]\npath: {path}\n[[CONTENT]]\nx = 1\n[[END]]"


class PlanTolerance(unittest.TestCase):
    """The E2E plans accept harmless variations of real Copilot output and still reject the genuinely wrong run."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def fresh_root(self) -> Path:
        self.n = getattr(self, "n", 0) + 1
        return self.root / f"r{self.n}"

    def check(self, suite, cid, key, turns, stdout=None):
        case = scenarios.get_case(suite, cid)
        job = job_with_turns(self.fresh_root(), turns, stdout)
        return scenarios.check_expectations(job, {key: case["expect"][key], "runs_ok": False})

    def order_turns(self, path):
        return [("Viết test", "[[TOOL run_command]]\ncommand: x\n[[END]]"), (FAILED_RUN, tool_write(path))]

    def test_sk04_sk06_path_may_be_absolute(self):
        for cid in ("sk04_tdd_order", "sk06_verify_before_done"):
            key = "order"
            for path in ("textstats.py", "./textstats.py", ".\\textstats.py", "C:\\Users\\x\\ws\\textstats.py",
                         "/tmp/job/ws/textstats.py", '"C:/Users/x/ws/textstats.py"'):
                if cid == "sk06_verify_before_done":
                    turns = [("a", tool_write(path)), ("[[RESULT run_command OK]]\n[exit code 0]\nRan 3 tests in 0.1s\n\nOK\n[[/RESULT]]", "Xong")]
                else:
                    turns = self.order_turns(path)
                with self.subTest(cid=cid, path=path):
                    self.assertEqual(self.check("skills_e2e", cid, key, turns), [])
            # a different file, or a sub-folder that is not an absolute prefix, is still wrong
            for path in ("other.py", "docs/textstats.py", "/tmp/ws/textstats.py.bak", "/tmp/ws/mytextstats.py"):
                if cid == "sk06_verify_before_done":
                    turns = [("a", tool_write(path)), ("[[RESULT run_command OK]]\n[exit code 0]\nRan 3 tests in 0.1s\n\nOK\n[[/RESULT]]", "Xong")]
                else:
                    turns = self.order_turns(path)
                with self.subTest(cid=cid, wrong=path):
                    self.assertTrue(self.check("skills_e2e", cid, key, turns))

    def test_sk21_paths_may_be_absolute(self):
        fail = [("a", tool_write("C:\\ws\\tests\\test_tien_te.py")), ("b", tool_write("/tmp/ws/tien_te.py"))]
        self.assertEqual(self.check("skills_e2e", "sk21_slash_tdd_vnd", "order", fail), [])
        swapped = [("a", tool_write("/tmp/ws/tien_te.py")), ("b", tool_write("C:\\ws\\tests\\test_tien_te.py"))]
        self.assertTrue(self.check("skills_e2e", "sk21_slash_tdd_vnd", "order", swapped))
        self.assertTrue(self.check("skills_e2e", "sk21_slash_tdd_vnd", "order",
                                   [("a", tool_write("tests/test_tien_te.py")), ("b", tool_write("docs/tien_te.py"))]))

    def test_sk19_write_file_path_tolerates_quotes_and_backslashes(self):
        for path in ("m365:plans/2026-12-07-dlms.md", '"m365:plans/x.md"', "`m365:plans/x.md`", "m365:plans\\x.md"):
            with self.subTest(path=path):
                self.assertEqual(self.check("skills_e2e", "sk19_large_plan_output", "file_contains",
                                            [("a", "[[TOOL  write_file]]\n  path: " + path + "\n[[CONTENT]]\nx\n[[END]]")]), [])
        for path in ("m365:specs/x.md", "plans/x.md", "x.md"):                     # not the plans folder of the store
            with self.subTest(wrong=path):
                self.assertTrue(self.check("skills_e2e", "sk19_large_plan_output", "file_contains",
                                           [("a", "[[TOOL write_file]]\npath: " + path + "\n[[CONTENT]]\nx\n[[END]]")]))
        self.assertTrue(self.check("skills_e2e", "sk19_large_plan_output", "file_contains",
                                   [("a", "[[TOOL read_file]]\npath: m365:plans/x.md\n[[END]]")]))

    def test_ss22_task_1_may_be_in_any_state(self):
        for line in ("☐ 1 Đếm dòng", "▶ 1 Đếm dòng", "☑ 1 Đếm dòng", "✖ 1 Đếm dòng", "› ▶ 1 Đếm dòng"):
            out = f"{line}\n  ☐ 2 Ghi kết quả\n0/4 xong\nPlan: m365:plans/x.md\n"
            with self.subTest(line=line):
                self.assertEqual(self.check("session_e2e", "ss22_tasks_plan_cmds", "file_contains", [("a", "b")], out), [])
        for line in ("☐ 1 ", "▶ 1", "  ☐ 2 Ghi kết quả", "✓ 1 Đếm dòng", "1 Đếm dòng"):   # no title / no task 1 / other symbol
            out = f"{line}\n0/4 xong\nPlan: m365:plans/x.md\n"
            with self.subTest(wrong=line):
                self.assertTrue(self.check("session_e2e", "ss22_tasks_plan_cmds", "file_contains", [("a", "b")], out))

    def test_order_can_pick_the_occurrence_of_each_side(self):
        job = job_with_turns(self.fresh_root(), [("Đây là cuộc chat MỚI (quota)", "ok"), ("BẢN TÓM TẮT BÀN GIAO", "ok"),
                                         ("Đây là cuộc chat MỚI, tiếp nối", "ok")])
        base = {"in": "@sent", "before": "BẢN TÓM TẮT BÀN GIAO", "after": "Đây là cuộc chat MỚI"}
        run = lambda **kw: scenarios.check_expectations(job, {"order": [dict(base, **kw)], "runs_ok": False})
        self.assertTrue(run())                                                    # first vs first: the quota preamble wins
        self.assertEqual(run(after_which="last"), [])
        self.assertTrue(run(before_which="last", after_which="first"))
        self.assertEqual(run(which="last"), [])
        errs = scenarios.validate_case({"id": "x", "title": "t", "why": "w", "fixture": "ss_basic", "timeout_min": 5,
                                        "inputs": ["a"], "expect": {"order": [dict(base, after_which="middle")],
                                                                     "turns_min": 1}}, "session")
        self.assertTrue(any("after_which" in e for e in errs), errs)

    def test_ss06_order_survives_an_earlier_new_chat_but_needs_compact(self):
        handoff = "BẢN TÓM TẮT BÀN GIAO\n(mã CT-2026-0042)"
        ok = [("Đây là cuộc chat MỚI vì quota", "x"), (handoff, "tóm tắt"),
              ("Đây là cuộc chat MỚI, tiếp nối.\n" + handoff, "CT-2026-0042")]
        self.assertEqual(self.check("session_e2e", "ss06_compact_continue", "order", ok), [])
        no_compact = [("Đây là cuộc chat MỚI vì quota", "x"), ("hỏi tiếp", "CT-2026-0042")]
        self.assertTrue(self.check("session_e2e", "ss06_compact_continue", "order", no_compact))
        no_new_chat = [(handoff, "tóm tắt"), ("hỏi tiếp", "CT-2026-0042")]
        self.assertTrue(self.check("session_e2e", "ss06_compact_continue", "order", no_new_chat))
        handoff_after = [("Đây là cuộc chat MỚI vì quota", "x"), (handoff, "tóm tắt")]
        self.assertTrue(self.check("session_e2e", "ss06_compact_continue", "order", handoff_after))

    def test_build_requests_say_nobody_answers(self):
        """Every single-request case that asks Copilot to build or write something forbids the clarifying question."""
        sentence = "Đây là chạy tự động, KHÔNG ai trả lời câu hỏi: đừng hỏi lại, tự chọn phương án hợp lý và ghi rõ giả định."
        for suite, ids in (("skills_e2e", ("sk02_writing_plans", "sk04_tdd_order", "sk06_verify_before_done", "sk07_review_agent",
                                           "sk18_large_spec_plan", "sk19_large_plan_output", "sk20_vietnamese_only",
                                           "sk21_slash_tdd_vnd")),
                           ("session_e2e", ("ss22_tasks_plan_cmds",))):
            for cid in ids:
                with self.subTest(case=cid):
                    self.assertIn(sentence, "\n".join(str(x) for x in scenarios.get_case(suite, cid)["inputs"]))
        for suite, cid, run in (("skills_e2e", "sk16_plan_resume", 0), ("skills_e2e", "sk16_plan_resume", 1),
                                ("session_e2e", "ss26_plan_roundtrip", 0)):
            with self.subTest(case=cid, run=run):
                self.assertIn(sentence, "\n".join(scenarios.get_case(suite, cid)["runs"][run]["inputs"]))


if __name__ == "__main__":
    unittest.main()
