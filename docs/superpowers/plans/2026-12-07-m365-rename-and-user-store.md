# m365 rename and per-user store Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Rename copilot-cli to m365-cli (package `m365_cli`) and move every piece of session/project state out of the user's project folder into `~/.m365/projects/<key>/`, then rebuild the E2E suites on the new layout.

**Architecture:** A mechanical rename first (package, launchers, env vars, strings, packaging), then `paths`/`SessionStore` point at a per-user store keyed by the project path, Copilot reaches the store through `m365:` virtual paths handled by `Workspace`, bundled skills and docs are re-worded, and E1 rebuilds the scenario suites with an isolated `M365_HOME` per job.

**Tech Stack:** Python 3.9+ standard library, Playwright (existing), PyInstaller (build time only).

**Spec:** `docs/superpowers/specs/2026-12-07-m365-rename-and-user-store-design.md` (amends `docs/superpowers/specs/2026-12-06-sessions-and-skills-design.md`)

## Global Constraints

- Only the standard library inside `m365_cli/` (existing exceptions: playwright, optional pypdf). No PyYAML.
- Python 3.9 compatible: `from __future__ import annotations`, no `match`.
- All user-facing and Copilot-facing strings in Vietnamese; the product is called "m365-cli" everywhere a user or Copilot reads it.
- Prompt templates use `str.replace` placeholders, never `str.format`.
- No Copilot message may exceed `backend.max_message_chars` (default 15000).
- Running a session in a project folder adds NO file or folder there (no `copilot_memory/`, no `.m365/`); only files the user or Copilot deliberately edits change.
- Existing behaviour and all existing tests keep passing after their mechanical renames; `daemon`, `job`, `eval`, `login`, `-p`, `projects` work.
- `python -m copilot_cli …` and `copilot.bat …` keep working through a thin forwarding shim (the user's daemon was started that way).
- Paths work from source and from a PyInstaller onedir build; `M365_HOME` overrides `~/.m365` everywhere.

## Review Focus

- Two project folders with the same name in different places → two different store keys; the same folder spelled with different case or a trailing separator on Windows → the same key.
- `m365:` paths with `..`, absolute segments or drive letters never escape the project store; writes outside plans/specs/skills are refused with a Vietnamese error.
- A session that crashes mid-way still leaves every finished turn in the store (not in the project), and `--resume` finds it from the same project path.
- The forwarding shim: `python -m copilot_cli daemon` started before the deploy re-execs into the new code after the rename (daemon self-reload) without import errors.
- Tests never touch the developer's real `~/.m365`: every test that creates a store sets `M365_HOME` to a temp dir.

---

### Task R1: Rename to m365 / m365-cli

**Files:**
- Move: `copilot_cli/` → `m365_cli/` (git mv), keep a new thin `copilot_cli/__init__.py` + `copilot_cli/__main__.py` forwarding to `m365_cli.main.main`
- Create: `m365-cli.bat` (what `copilot.bat` does today, with `m365_cli`); Modify: `copilot.bat` → two lines calling `m365-cli.bat %*`
- Modify: every import / `python -m` / patch-target string / env-var name / user-facing "copilot-cli" text in `m365_cli/`, `tests/`, `devtools/` (if any), `packaging/build_exe.bat`, `packaging/copilot.spec` → `packaging/m365-cli.spec`, `README.md`, `config.example.json`, `selectors.json` (only if it names the tool)
- Test: existing tests (renamed imports), `tests/test_rename.py`

**Interfaces:**
- Env vars: `M365_CLI_TEST_CHANNEL`, `M365_CLI_UNATTENDED`, `M365_CLI_FAKE_BACKEND` replace the `COPILOT_CLI_*` names (no fallback to the old names).
- Packaging: spec name `m365-cli`, output `dist\m365-cli\m365-cli.exe`; runner `build_exe` result `exe_path` points there; session-job `exe` must be named `m365-cli.exe` (case-insensitive) inside app_dir.
- Daemon/job subprocess commands use `-m m365_cli`; the daemon banner says `m365-cli daemon`.
- Shim: `python -m copilot_cli X` behaves exactly like `python -m m365_cli X` (same argv, same exit code) and imports nothing else from the old package.

- [ ] **Step 1: Failing tests** in `tests/test_rename.py`: `test_shim_forwards_to_m365_cli` (subprocess `python -m copilot_cli --help` and `python -m m365_cli --help` give the same output and rc), `test_no_copilot_cli_strings_left` (scan `m365_cli/**/*.py`, `skills/**`, `README.md`, `packaging/*`: no "copilot-cli", "copilot_cli", "COPILOT_CLI_", "CopilotCLI" outside the shim package and an explicit allow-list of lines that describe the rename), `test_spec_builds_m365_cli_exe`, `test_daemon_job_command_uses_m365_cli`, `test_bat_files` (m365-cli.bat runs `-m m365_cli`; copilot.bat calls m365-cli.bat).
- [ ] **Step 2:** FAIL. **Step 3:** rename (git mv first, then mechanical edits). **Step 4:** full suite PASS with `M365_CLI_TEST_CHANNEL=chrome`. **Step 5:** commit `refactor: rename copilot-cli to m365-cli (package m365_cli), keep a forwarding shim`.

### Task R2: Per-user store `~/.m365` and `m365:` paths

**Files:**
- Modify: `m365_cli/paths.py`, `m365_cli/session.py`, `m365_cli/main.py` (SessionRepl, `/project`, `projects` subcommand), `m365_cli/tools.py` (Workspace `m365:` paths), `m365_cli/agent.py`, `m365_cli/protocol.py` (store section), `m365_cli/skills.py` (default dirs), `m365_cli/tasks.py` (path only if needed), `m365_cli/runner.py` (session jobs: `M365_HOME`, `ws_snapshot.json`)
- Test: `tests/test_user_store.py` plus updates to `tests/test_session_store.py`, `tests/test_session_repl.py`, `tests/test_tasks.py`, `tests/test_skills.py`, `tests/test_runner.py`

**Interfaces:**
- `paths.user_dir() -> Path`: `$M365_HOME` if set, else `Path.home() / ".m365"`; created on demand; writes `README.md` (layout explanation, Vietnamese) once.
- `paths.project_key(ws: Path) -> str` and `paths.project_store(ws: Path) -> Path` (= `user_dir()/"projects"/project_key(ws)`), key rule exactly as spec §4.
- `SessionStore(root: Path, project_path: Path)`: same public API as today (S1), root = the project store; `ensure()` creates `plans/ specs/ skills/ sessions/` and writes/updates `project.json`; no README/.gitignore; never touches `project_path`. `load_project_config()` reads `<root>/config.json`.
- `SessionStore.list_projects(user_dir: Path) -> list[dict]` (path, key, last_used, sessions) for `m365-cli projects`.
- `Workspace(root, …, store: Path | None = None)`: `resolve_read("m365:x")` → `store/x` (any file in the store); `resolve("m365:x")` for writes only under `plans/`, `specs/`, `skills/`; `..`/absolute/drive escapes → ToolError (Vietnamese). Edits through `m365:` count as in-workspace for confirmations and undo.
- Skill dirs: `[("project", store/"skills"), ("user", user_dir()/"skills"), ("bundled", resource_dir()/"skills")]`.
- SYSTEM_PROMPT store section (only when a store is present): the `m365:` rules from spec §5, ≤ 600 chars.
- Session jobs (runner): env `M365_HOME=<testruns/<id>>/home`; `ws_snapshot.json` = {relative path: sha1} of the ws copy before run 1.
- Old `<ws>/copilot_memory/` present → one Vietnamese status line at session start; nothing else.

- [ ] **Step 1: Failing tests** in `tests/test_user_store.py`: `test_project_key_rules` (same folder different case/trailing slash → same key on Windows-normcase; two same-named folders → different keys; odd characters sanitized), `test_session_leaves_project_untouched` (scripted REPL: new session, 2 exchanges, /remember, todo add, write_file m365:plans/p.md, /exit → project dir listing identical to before except nothing; store has sessions/<id>/transcript.md, MEMORY.md, tasks.json, plans/p.md), `test_m365_paths_read_write_rules` (read m365:sessions/... ok; write m365:plans ok; write m365:MEMORY.md / m365:sessions/x / m365:../x / m365:C:/x refused), `test_m365_write_is_undoable`, `test_resume_finds_store_from_project_path`, `test_projects_command_lists_known_projects`, `test_old_copilot_memory_hint`, `test_m365_home_isolation` (every test helper sets M365_HOME; assert the real home is untouched), `test_session_job_sets_m365_home_and_snapshot` (fake backend).
- [ ] **Step 2:** FAIL. **Step 3:** implement. **Step 4:** full suite PASS. **Step 5:** commit `feat(store): keep all session state in ~/.m365/projects/<key>, m365: paths for plans/specs/skills`.

### Task R3: Skills and docs on the new layout

**Files:**
- Modify: `skills/**` (11 bundled skills + supporting files), `skills/NOTICE.md` (tool name only), `README.md`, `docs/superpowers/specs/2026-12-06-sessions-and-skills-design.md` (a header line pointing to the 2026-12-07 amendment)
- Test: `tests/test_bundled_skills.py`

**Interfaces:**
- Every `copilot_memory/…` reference in skills → the `m365:` form (`m365:plans/`, `m365:specs/`, `m365:skills/<name>/SKILL.md`, `m365:plans/<plan-stem>.sdd/`); MEMORY.md → "bộ nhớ dự án (công cụ remember)"; tasks.json → "`todo`".
- "## Dùng trong copilot-cli" → "## Dùng trong m365-cli"; product name "m365-cli" in bodies.
- README: install/run (`m365-cli.bat`, `m365-cli.exe`), the store layout, `m365-cli projects`, `/project`, the `m365:` paths, the shim note.

- [ ] **Step 1: Failing tests:** extend test_bundled_skills: no "copilot_memory", "copilot-cli", "copilot_cli" anywhere under skills/ (NOTICE attribution lines excepted), every SKILL.md has "## Dùng trong m365-cli", every `m365:` path used in skills starts with plans/, specs/ or skills/.
- [ ] **Step 2:** FAIL. **Step 3:** edit. **Step 4:** PASS. **Step 5:** commit `docs(skills): bundled skills and README on the m365 layout`.

### Task E1: E2E suites, job generation and verification (supersedes E1 of 2026-12-06-sessions-and-skills)

**Files:**
- Create: `m365_cli/scenarios.py`, `devtools/make_jobs.py`, `devtools/verify_xjob.sh`, `devtools/verify_zephyr.sh`, `devtools/verify_session.py`, `devtools/README.md`, `testplans/skills_e2e.json`, `testplans/session_e2e.json`, fixtures under `testdata/e2e/<fixture>/`
- Consume (exist): `testplans/tis_qa.json`, `testplans/routeros_gd32.json`, `testplans/zephyr_gd32.json`
- Test: `tests/test_scenarios.py`

**Interfaces:**
- As E1 of the 2026-12-06 plan (`scenarios.load_suite`, `make_job`, `check_qa`, `check_design_doc`, `check_expectations`, make_jobs/verify scripts, ≥ 20 skills cases, ≥ 22 session cases with the coverage lists given there), with these changes:
  - The store of a session job is `testruns/<id>/home/projects/<key>/`; expectation keys: `files_exist`, `files_absent`, `file_contains`, `file_not_contains` (relative to ws), `store_files_exist`, `store_file_contains` (relative to the project store), `memory_contains`, `tasks_min`, `tasks_all_completed`, `sessions_min`, `session_statuses`, `turns_min`, `stdout_contains`/`stdout_absent` (virtual sources `@stdout` with run markers, `@turns`, `@transcript`), `project_untouched` (true, with `allow_changed: [globs]`), `commands_ok`.
  - Every session/skills case sets `project_untouched` (with the globs it may legitimately change).
  - New session cases on top of the old list: first start creates the store under M365_HOME and nothing in the project; two projects with the same folder name get separate stores; `m365-cli projects` lists the project; `/project` shows the store path; writing a plan to `m365:plans/` and reading it back in a later session.
  - make_jobs `--exe` takes "" or `dist\m365-cli\m365-cli.exe`.
- Design notes from the stopped first E1 attempt: `.superpowers/sdd/2026-12-07-m365-rename-and-user-store/e1-design-notes.md`.

- [ ] **Step 1: Failing tests** in tests/test_scenarios.py: suites load with the right counts (tis 10, routeros 20, zephyr 20, skills ≥ 20, session ≥ 22), ids unique and `[\w.-]+`, every session/skills case has runs/inputs, expect and `project_untouched`, `make_job` shapes per kind, `check_expectations` on a temp job folder covering every key (pass and fail), verify scripts exist and are executable, `verify_xjob.sh` passes on /home/claude/data/gd32f303_xjob (skip if missing).
- [ ] **Step 2:** FAIL. **Step 3:** implement. **Step 4:** PASS. **Step 5:** commit `test(e2e): scenario suites on the m365 store, job generation and verification`.
