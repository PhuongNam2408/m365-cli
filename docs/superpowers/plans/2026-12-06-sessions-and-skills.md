# Sessions (copilot_memory), Skills/Plans/Subagents and copilot.exe — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make copilot-cli a session-oriented tool (copilot.exe → chat session with persistent `copilot_memory/`) that can use skills, keep a task list, write and execute plans, and run subagents, with ≥ 45 automated tests and two real-Copilot E2E suites.

**Architecture:** New modules `session.py` (SessionStore + project memory), `skills.py` (SkillLibrary), `tasks.py` (TaskList); `agent.py` gains tools `skill`, `todo`, `remember`, `agent` and a turn-logging hook; `main.py` becomes a session REPL by default; `backends/edge.py` gains chat URL reopen and child tabs; `packaging/` builds the exe; `runner.py` gains `build_exe` and `session` job kinds.

**Tech Stack:** Python 3.9+ stdlib, Playwright (existing), PyInstaller (packaging only), unittest.

**Spec:** docs/superpowers/specs/2026-12-06-sessions-and-skills-design.md

## Global Constraints

- Only the standard library inside `copilot_cli/` (existing exceptions: playwright, optional pypdf). No PyYAML.
- Python 3.9 compatible: `from __future__ import annotations`, no `match`.
- All user-facing and Copilot-facing strings in Vietnamese (bundled skill bodies may stay English, with a Vietnamese header).
- Prompt templates use `str.replace` placeholders, never `str.format` (C code contains braces).
- No Copilot message may exceed `backend.max_message_chars` (default 15000) characters.
- Existing behaviour and all existing tests keep passing; existing subcommands (`daemon`, `job`, `eval`, `login`, `-p`) keep working.
- Every new tool uses the existing `[[TOOL name]] … [[END]]` protocol and returns `[[RESULT …]]` like the others.
- `copilot_memory/` layout exactly as spec §4.2; session files are appended and flushed per turn.
- Paths must work both from source and from a PyInstaller onedir build (`sys.frozen`, `sys._MEIPASS`).
- Run tests: `cd /home/claude/copilot-cli && COPILOT_CLI_TEST_CHANNEL=chrome python3 -m unittest discover tests`.
- Commit after each task; message body ends with a `Co-Authored-By:` trailer.

## Review Focus

- The process dies mid-session (exception, window closed): `transcript.md`/`turns.jsonl` already contain every finished turn and the next start marks the session `crashed` and can resume it.
- `/resume` when the stored Copilot chat URL no longer exists or opens a different chat: falls back to a new chat with handoff, never silently continues in the wrong conversation.
- A user message with `@file` mentions plus a 60 000-character paste: split into parts that each fit `max_message_chars`, no part lost or duplicated, the real request is in the last part.
- Skills with missing/malformed frontmatter, duplicate names across sources, or huge bodies: listing still works, the bad skill is reported, `skill` tool output stays within the tool-output budget with a continuation hint.
- A subagent that errors, hits max steps, or is interrupted with Ctrl+C: its tab is closed, the parent chat continues, the parent gets an ERROR result explaining what happened.

---

### Task S1: SessionStore and project memory

**Files:**
- Create: `copilot_cli/session.py`
- Modify: `copilot_cli/agent.py` (turn hook, `remember` tool, MEMORY section in first message)
- Modify: `copilot_cli/protocol.py` (tool docs for `remember`; `{memory}` placeholder)
- Test: `tests/test_session_store.py`

**Interfaces:**
- Produces: `class SessionStore(root: Path)` with `memory_dir: Path` (= root / "copilot_memory"), `ensure() -> None` (creates the layout of spec §4.2 incl. README.md and `.gitignore` containing `sessions/`), `new_session(title: str = "") -> SessionInfo`, `list_sessions(limit: int = 10) -> list[SessionInfo]` (newest first), `load(session_id: str) -> SessionInfo`, `mark_crashed_sessions() -> list[str]` (sessions still `active` → `crashed`), `append_turn(info, sent: str, reply: str, secs: float) -> None` (turns.jsonl), `append_exchange(info, user: str, answer: str, turns: int, secs: float, tools: list[str]) -> None` (transcript.md), `save(info) -> None` (session.json), `write_handoff(info, text: str) -> None`, `read_memory(limit_chars: int = 4000) -> str`, `remember(text: str, source: str = "user") -> str` (appends `- [YYYY-MM-DD] text` and returns the line), `forget(pattern: str) -> int` (removes matching lines, returns count), `load_project_config() -> dict` (copilot_memory/config.json or {}).
- `@dataclass SessionInfo`: `id`, `dir: Path`, `title`, `created`, `updated`, `status` ("active"|"closed"|"crashed"), `model`, `chat_url`, `requests: int`, `turns: int`, `copilot_secs: float`, `last_handoff: str`.
- Agent: new kwargs `on_turn: Callable[[str, str, float], None] | None` (called after every Copilot round trip with sent, reply, secs) and `memory_text: Callable[[], str] | None` (provides MEMORY.md for the first message); new tool `remember` (`text:` required) calling a `remember_fn: Callable[[str], str] | None` kwarg; when `remember_fn` is None the tool returns ERROR "Phiên này không có bộ nhớ dự án.".
- First message gains a section "BỘ NHỚ DỰ ÁN (copilot_memory/MEMORY.md):\n<text>" only when the text is non-empty.

- [ ] **Step 1: Write failing tests** in `tests/test_session_store.py`:
  `test_ensure_creates_layout` (README.md, .gitignore == "sessions/\n", plans/, specs/, skills/, sessions/ exist; idempotent on 2nd call, does not overwrite an edited README),
  `test_new_session_and_list_order` (3 sessions created with distinct ids ordered newest first; id format `YYYYMMDD-HHMMSS` with `-2`, `-3` suffix on same-second collisions),
  `test_append_turn_and_exchange_flushed` (after each call the files on disk contain the data — read them back without closing anything),
  `test_large_exchange` (a 40 000-char answer and 60 000-char user text are stored verbatim in transcript.md and turns.jsonl),
  `test_crash_detection` (session saved with status active → new store → `mark_crashed_sessions()` returns its id and status becomes crashed),
  `test_memory_remember_forget_and_cap` (remember 300 lines of 50 chars → `read_memory(4000)` ≤ 4000 chars, keeps the NEWEST lines and starts with "(… đã bỏ N dòng cũ hơn)"; `forget("abc")` removes only matching lines and returns the count; Vietnamese text round-trips),
  `test_project_config` (missing → {}, invalid JSON → {} plus a warning string exposed as `store.config_warning`),
  `test_agent_turn_hook_and_memory_section` (fake backend: on_turn called once per round trip with exact sent/reply; first message contains "BỘ NHỚ DỰ ÁN" and the memory text; no section when memory is empty),
  `test_remember_tool` (Copilot reply `[[TOOL remember]]\ntext: Dùng UART2 cho modem\n[[END]]` → remember_fn called with that text; result OK echoes the stored line).
- [ ] **Step 2:** run `python3 -m unittest tests.test_session_store -v` → FAIL (module missing).
- [ ] **Step 3:** implement `session.py` and the agent/protocol changes (tool doc line for `remember` in SYSTEM_PROMPT, Vietnamese).
- [ ] **Step 4:** focused tests PASS, then full suite PASS.
- [ ] **Step 5:** commit `feat(session): copilot_memory store, project memory and remember tool`.

### Task S2: Session REPL (default command), resume, handoff on exit

**Files:**
- Modify: `copilot_cli/main.py`, `copilot_cli/backends/edge.py`, `copilot_cli/backends/base.py`, `copilot_cli/ui.py`
- Create: `copilot_cli/paths.py`
- Test: `tests/test_session_repl.py` (fake backend, scripted input), `tests/test_edge_mock.py` (chat URL reopen)

**Interfaces:**
- Consumes: Task S1 `SessionStore`, `SessionInfo`, Agent `on_turn`/`memory_text`/`remember_fn`.
- Produces: `paths.app_dir() -> Path` (source: repo root; frozen: directory of `sys.executable`), `paths.resource_dir() -> Path` (frozen: `sys._MEIPASS`, else app_dir), `paths.user_dir() -> Path` (`%LOCALAPPDATA%\CopilotCLI` or `~/.copilot-cli`, created on demand), `paths.config_path() -> Path` (app_dir/config.json if it exists else user_dir/config.json), `paths.profile_dir(cfg) -> Path` (cfg["profile_dir"] if set; else app_dir/.edge-profile if it exists; else user_dir/edge-profile).
- Backend: `Backend.chat_url -> str` (property; "" when unknown), `Backend.open_chat(url: str) -> bool` (EdgeBackend: navigate, wait for the message list, return True only if at least one previous user message is present and the URL path still contains the conversation id; False otherwise). Base class: returns False.
- `main.main(argv)`: no subcommand or `chat` → `run_session(args, cfg)`; options `--workspace/-C`, `--resume [ID]`, `--new` (ignore crashed/active previous session prompt), existing `-p`, `-m`, `--docs`, `--yes`, `--show/--headless`, `--shell`, `--config`.
- Slash commands added: `/resume [số|id]`, `/sessions`, `/remember <text>`, `/memory`, `/forget <text>`, `/cd <thư mục>` (switch workspace: closes the current session, opens/creates the store of the new folder), `/exit` writes handoff + status closed. Existing commands keep working.
- Session lifecycle: on start `store.ensure()`, `mark_crashed_sessions()`, banner (workspace, model, skills count placeholder 0 until Task K1, MEMORY line count, latest session title/time + hint "/resume"); every `agent.ask` exchange → `append_exchange`; every round trip → `append_turn`; `session.json` updated (chat_url from backend after each exchange); `/new` and `/compact` keep the same session but record the new chat_url; exit (including Ctrl+C twice within 2 s at the prompt, EOF) → handoff (agent fallback summary, no Copilot call) + `status: closed`.
- Resume: `open_chat(info.chat_url)`; if False → `agent.new_chat()` and the first message gets the handoff text (handoff.md, else an automatic summary built from transcript.md: last 10 exchanges' first 300 chars each) under "TÓM TẮT PHIÊN TRƯỚC".
- Double-click detection: if the workspace equals `paths.app_dir()` and contains `copilot.exe`, prompt "Thư mục dự án (Enter = thư mục hiện tại): ".

- [ ] **Step 1: Write failing tests** (`tests/test_session_repl.py`, drive `run_session` with a fake backend and a list of input lines; capture stdout):
  `test_default_command_starts_session_and_creates_memory`, `test_transcript_written_per_exchange` (3 exchanges, kill after the 2nd by raising inside the 3rd → transcript has 2 complete exchanges, status crashed on next start),
  `test_resume_reopens_chat_url` (fake backend open_chat True → no new chat, next message is NOT a first message),
  `test_resume_falls_back_to_handoff` (open_chat False → new chat; first message contains "TÓM TẮT PHIÊN TRƯỚC" and the handoff text),
  `test_resume_list_and_pick_by_number`, `test_remember_memory_forget_commands`, `test_cd_switches_workspace`,
  `test_exit_writes_handoff_and_closes`, `test_ctrl_c_twice_exits`, `test_project_config_docs_attached_without_flags` (copilot_memory/config.json `docs` path attached automatically),
  `test_frozen_paths` (monkeypatch `sys.frozen`, `sys._MEIPASS`, `sys.executable` → resource/app dirs as specified),
  `test_profile_dir_compat` (existing app_dir/.edge-profile is preferred over user_dir).
  In tests/test_edge_mock.py: `test_open_chat_url` (mock page supports `?conv=<id>` URLs with a stored history → True; unknown id → False).
- [ ] **Step 2:** run them → FAIL.
- [ ] **Step 3:** implement.
- [ ] **Step 4:** focused + full suite PASS.
- [ ] **Step 5:** commit `feat(session): session REPL by default, resume, handoff on exit`.

### Task S3: Input: pasted blocks, @file mentions, long-message splitting

**Files:**
- Create: `copilot_cli/inputs.py`
- Modify: `copilot_cli/main.py` (read_input), `copilot_cli/agent.py` (split long user requests)
- Test: `tests/test_inputs.py`

**Interfaces:**
- `inputs.read_block(read_line: Callable[[str], str], first: str) -> str`: when `first.strip() == '"""'` keep reading until a line `"""`; `\` continuation keeps working.
- `inputs.expand_mentions(text: str, ws: Workspace, per_file: int = 20000) -> tuple[str, list[str]]`: replaces each `@path` token (path relative to workspace, may be quoted `@"a b.txt"`) by a block `\n--- @path (n dòng) ---\n<content>\n--- hết @path ---\n`, content cut at `per_file` chars with "(đã cắt …)"; returns (text, warnings) — missing files produce a warning and keep the token; email-like tokens (`a@b.com`) are not mentions.
- `inputs.split_message(text: str, budget: int) -> list[str]`: parts ≤ budget, split at line boundaries when a line fits, otherwise hard-split; each part except the last is prefixed `[PHẦN i/n — chỉ ghi nhận, CHƯA trả lời; trả lời đúng một câu "Đã nhận phần i/n"]\n` and the last part `[PHẦN n/n — đây là phần cuối, hãy thực hiện yêu cầu]\n`; prefixes count toward the budget.
- Agent.ask: when the request (plus first-message overhead for a new chat) exceeds the budget, send the leading parts first (each a round trip, replies ignored unless they contain tool calls — then warn the user), then continue the normal loop with the last part.

- [ ] **Step 1: Failing tests:** `test_block_input`, `test_mentions_expand_and_missing_warning`, `test_mentions_ignore_emails`, `test_mention_cut_large_file` (200 KB file → cut at 20 000 with note), `test_split_60k_message` (60 000 chars, budget 15 000 → every part ≤ 15 000, concatenation of bodies == original, last part prefix correct), `test_split_single_huge_line`, `test_agent_sends_parts_then_request` (fake backend records 5 messages; the first 4 are parts; final answer returned), `test_unicode_split_no_broken_chars`.
- [ ] **Step 2:** FAIL. **Step 3:** implement. **Step 4:** PASS. **Step 5:** commit `feat(session): pasted blocks, @file mentions, long message splitting`.

### Task K1: Skill library, `skill` tool, /skills and /<skill>

**Files:**
- Create: `copilot_cli/skills.py`
- Modify: `copilot_cli/agent.py`, `copilot_cli/protocol.py` (KỸ NĂNG section `{skills}`), `copilot_cli/main.py`
- Test: `tests/test_skills.py`

**Interfaces:**
- `parse_skill_md(text: str) -> tuple[dict, str]` (frontmatter dict, body); frontmatter = lines between the first two `---` lines, `key: value`, values may be quoted; missing/invalid → ({}, whole text).
- `@dataclass Skill`: `name`, `description`, `path: Path` (SKILL.md), `source` ("project"|"user"|"bundled"), `files: list[str]` (other files, relative, sorted).
- `class SkillLibrary(dirs: list[tuple[str, Path]])` (ordered highest priority first): `skills() -> list[Skill]` (sorted by name; same name → higher priority wins), `errors -> list[str]` (bad skills: missing SKILL.md name/description, unreadable), `get(name) -> Skill | None`, `read(name, file: str = "", start: int = 1, max_chars: int = 11000) -> str` (body or supporting file; refuses paths escaping the skill dir; when cut, ends with "(còn tiếp: gọi lại với start: N)"), `prompt_section(max_chars: int = 3000) -> str` (lines `- name: description[:200]`, with "(… và N skill khác: dùng /skills)" when cut).
- Default dirs: `[("project", <ws>/copilot_memory/skills), ("user", paths.user_dir()/"skills"), ("bundled", paths.resource_dir()/"skills")]`.
- Agent: kwarg `skills: SkillLibrary | None`; tool `skill` (`name`, optional `file`, `start`); SYSTEM_PROMPT gets the KỸ NĂNG section + rule text (spec §5.3) only when skills exist.
- REPL: `/skills` lists (name, source, description); `/<name> [args]` for an existing skill sends `"Dùng skill <name> cho yêu cầu sau:\n<args>\n\n--- SKILL <name> ---\n<body (≤ 8000 chars, else read rest with the skill tool)>"`; unknown `/x` still prints the existing error.

- [ ] **Step 1: Failing tests:** `test_parse_frontmatter_variants` (quoted values, CRLF, BOM, no frontmatter), `test_priority_and_override`, `test_errors_reported_not_fatal` (malformed + missing description), `test_read_supporting_file_and_escape_refused`, `test_read_long_skill_paging` (30 000-char body → 3 pages, no lost lines), `test_prompt_section_cap` (60 skills → ≤ 3000 chars with the "và N skill khác" line), `test_skill_tool_roundtrip` (fake backend: Copilot calls skill, gets body, then answers), `test_slash_skill_invocation` (message contains args + body), `test_no_skills_no_section`.
- [ ] **Step 2:** FAIL. **Step 3:** implement. **Step 4:** PASS. **Step 5:** commit `feat(skills): skill library, skill tool and slash invocation`.

### Task K2: Task list (`todo`), plans/specs folders

**Files:**
- Create: `copilot_cli/tasks.py`
- Modify: `copilot_cli/agent.py`, `copilot_cli/protocol.py`, `copilot_cli/ui.py`, `copilot_cli/main.py` (`/tasks`, `/plan`)
- Test: `tests/test_tasks.py`

**Interfaces:**
- `class TaskList(path: Path)`: `add(title: str, note: str = "") -> Task` (ids "1","2",…), `set_status(id, status)` with status in pending|in_progress|completed|blocked, `update(id, title=None, note=None)`, `clear(done_only: bool = False)`, `items() -> list[Task]`, `render() -> str` (one line per task: `☐ 1 title`, `▶`, `☑`, `✖`; plus "x/y xong"), persisted as JSON after every change, tolerant to a missing/corrupt file (starts empty, keeps a `.bak`).
- Tool `todo`: `action: add|start|done|block|update|list|clear`, `id`, `title`, `note`; `add` accepts several titles, one per line, in a `[[CONTENT]]` section. Result = `render()`. UI prints `render()` after each change (UI method `tasks(text: str)`).
- `/tasks` prints the list; `/plan` prints the newest file in `copilot_memory/plans/` (name + first 40 lines).
- SYSTEM_PROMPT: tool doc for `todo` and the rule "plan/spec lưu trong copilot_memory/plans và copilot_memory/specs".

- [ ] **Step 1: Failing tests:** `test_add_start_done_render`, `test_bulk_add_from_content`, `test_persist_and_reload`, `test_corrupt_file_recovered`, `test_todo_tool_via_agent`, `test_plan_command_shows_latest`, `test_status_validation_error`.
- [ ] **Step 2:** FAIL. **Step 3:** implement. **Step 4:** PASS. **Step 5:** commit `feat(skills): todo task list and plan folders`.

### Task K3: Subagents (`agent` tool, child tabs)

**Files:**
- Modify: `copilot_cli/backends/base.py`, `copilot_cli/backends/edge.py`, `copilot_cli/agent.py`, `copilot_cli/ui.py`, `copilot_cli/protocol.py`
- Test: `tests/test_subagent.py`, `tests/test_edge_mock.py`

**Interfaces:**
- `Backend.spawn_child() -> Backend` (base: raises BackendError "Backend này không hỗ trợ subagent."); EdgeBackend: new page in the same browser context, same selectors/model chain/timeouts, `close()` closes only that page.
- Tool `agent`: `description` (required) + `[[CONTENT]]` prompt (required). Agent runs a child `Agent(child_backend, same workspace, PrefixedUI(ui, f"[agent: {description}] "), max_steps=30, skills=same, remember_fn=None, allow_agent=False)`; returns OK with "Kết quả subagent (<n> lượt, <s>s, file đã sửa: …):\n<answer ≤ 6000 chars>"; on BackendError / max steps / KeyboardInterrupt returns ERROR with the reason; the child backend is closed in `finally`. Nested `agent` inside a child → ERROR "Subagent không được gọi agent lồng nhau.".
- File changes made by the child are added to the parent's undo stack (so `/undo` can revert them).

- [ ] **Step 1: Failing tests:** `test_agent_tool_runs_child_and_returns_answer`, `test_child_closed_on_error_and_interrupt`, `test_no_nested_agents`, `test_child_changes_undoable_in_parent`, `test_backend_without_children` (base backend → ERROR result, parent continues), and in test_edge_mock `test_spawn_child_tab` (second page gets its own reply; first page untouched).
- [ ] **Step 2:** FAIL. **Step 3:** implement. **Step 4:** PASS. **Step 5:** commit `feat(skills): agent tool runs subagents in child tabs`.

### Task K4: Bundled skills (adapted from superpowers)

**Files:**
- Create: `skills/<name>/SKILL.md` (+ supporting files) for: using-skills, brainstorming, writing-plans, executing-plans, subagent-driven-development, test-driven-development, systematic-debugging, verification-before-completion, requesting-code-review, receiving-code-review, writing-skills; `skills/NOTICE.md`
- Test: `tests/test_bundled_skills.py`

**Interfaces:**
- Source texts: `/root/.claude/plugins/synced/b88ae478-1866-416e-a55a-f251c5e4ae26_9481d5c1-19e5-4a53-a0f1-437f296386ab/6ba53849-2ee0-4cf0-957e-31c122ea1dd1/skills/<name>/` (MIT, © 2025 Jesse Vincent). `using-skills` adapts `using-superpowers`.
- Each SKILL.md: frontmatter `name`, `description` (English original description, adapted), then a Vietnamese block "## Dùng trong copilot-cli" mapping: Skill tool → `skill`; TodoWrite/TaskCreate/TaskUpdate → `todo`; Task tool/subagent dispatch → `agent`; `docs/superpowers/specs|plans` → `copilot_memory/specs|plans`; git worktrees → optional, only if the repo uses git and the user agrees; scripts under the skill dir are NOT executable (describe what they do instead). Supporting prompt files (implementer/reviewer prompts) kept as supporting files and referenced via `skill` with `file:`.

- [ ] **Step 1: Failing tests:** every bundled skill parses with name == folder name and non-empty description; body ≤ 30 000 chars; no occurrences of `TodoWrite`, `TaskCreate`, `Task tool`, `Skill tool`, `superpowers:` outside quoted attribution lines (case-sensitive scan); every `file:` reference in bodies exists; NOTICE.md contains "MIT" and "Jesse Vincent"; SkillLibrary lists exactly the 11 names.
- [ ] **Step 2:** FAIL. **Step 3:** write the skills. **Step 4:** PASS. **Step 5:** commit `feat(skills): bundled skills adapted from superpowers (MIT)`.

### Task P1: copilot.exe packaging and runner job kinds

**Files:**
- Create: `packaging/build_exe.bat`, `packaging/copilot.spec`, `config.example.json`
- Modify: `copilot_cli/runner.py` (job kinds), `copilot_cli/__main__.py` (frozen entry), `README.md`
- Test: `tests/test_runner.py` (kinds), `tests/test_packaging.py`

**Interfaces:**
- `build_exe.bat`: `py -m pip install --upgrade pyinstaller` then `py -m PyInstaller --noconfirm packaging\copilot.spec`; output `dist\copilot\copilot.exe`; prints the exe path; exit code = PyInstaller's.
- `copilot.spec`: onedir, console app, name `copilot`, datas: `skills`, `selectors.json`, `config.example.json`; `collect_all('playwright')`; entry `copilot_cli/__main__.py`.
- Runner job kinds (`job["kind"]`, default "agent" = today's behaviour):
  - `"build_exe"`: runs `packaging\build_exe.bat` from the app dir (no other command possible), timeout 30 min, writes result.json {rc, secs, exe_path, log tail}.
  - `"session"`: fields `exe` ("" → `python -m copilot_cli`), `workspace`, `exclude`, `inputs: list[str]` (lines fed to stdin, with `/exit` appended if missing), `env_yes: true` (adds `--yes` but unattended allowlist still applies via `COPILOT_CLI_UNATTENDED=1`, which makes the session UI use the runner's `check_command`), `timeout_min`. Copies the workspace like agent jobs, runs the process with cwd = copy, captures stdout/stderr to `session_stdout.txt`, keeps `ws/copilot_memory`, writes result.json {rc, secs, inputs, stdout_tail}.
- `COPILOT_CLI_UNATTENDED=1` in a session: confirmations are auto-approved only for commands accepted by `runner.check_command` and edits inside the workspace; everything else is refused with the guard message.

- [ ] **Step 1: Failing tests:** `test_kind_defaults_to_agent`, `test_build_exe_kind_runs_only_script` (monkeypatched subprocess; job cannot override the command), `test_session_kind_feeds_inputs` (runs `python -m copilot_cli` with a fake backend selected by env `COPILOT_CLI_FAKE_BACKEND=<json script path>` — add this test hook in `make_backend`), `test_unattended_session_refuses_blocked_command`, `test_spec_lists_datas` (parse spec text), `test_frozen_entry_imports`.
- [ ] **Step 2:** FAIL. **Step 3:** implement. **Step 4:** PASS. **Step 5:** commit `feat(packaging): copilot.exe build and runner build/session job kinds`.

### Task E1: E2E suites, job generation and verification (replaces Task 5 of the previous plan)

**Files:**
- Create: `copilot_cli/scenarios.py`, `devtools/make_jobs.py`, `devtools/verify_xjob.sh`, `devtools/verify_zephyr.sh`, `devtools/verify_session.py`, `testplans/skills_e2e.json`, `testplans/session_e2e.json`
- Consume (exist): `testplans/tis_qa.json`, `testplans/routeros_gd32.json`, `testplans/zephyr_gd32.json`
- Test: `tests/test_scenarios.py`

**Interfaces:**
- `scenarios.load_suite(name) -> dict` for tis_qa | routeros_gd32 | zephyr_gd32 | skills_e2e | session_e2e; `make_job(suite, case) -> dict` (agent jobs for the first three as described in the old Task 5 brief `.superpowers/sdd/2026-12-06-docs-and-coding-scale/task-5r-brief.md`; `session` kind jobs for the last two); `check_qa(answer, must) -> (bool, str)`; `check_design_doc(path, required, min_headings=6) -> list[str]`; `check_expectations(ws: Path, stdout: str, expect: dict) -> list[str]` (expect keys: `files_exist`, `files_absent`, `file_contains` {path: [regex…]}, `memory_contains` [regex], `tasks_min`, `sessions_min`, `stdout_contains` [regex], `stdout_absent` [regex], `commands_ok` [shell command run in ws on the verifier's machine]).
- `skills_e2e.json`: 20 cases, each `{id, workspace_fixture, inputs: [...], expect: {...}}` covering: brainstorming → spec in copilot_memory/specs; writing-plans → plan with ≥ 3 tasks; executing-plans → tasks.json all completed + tests pass; TDD (failing test first visible in transcript order); systematic-debugging on a seeded bug; verification-before-completion (no "xong" claim without a run_command); requesting-code-review via `agent`; subagent-driven-development on a 3-task plan; receiving-code-review; writing-skills creates copilot_memory/skills/<x>/SKILL.md that parses; `/skills` listing; `/brainstorming <topic>` slash invocation; skill with supporting file read; project skill overriding bundled; todo bulk add + status changes; plan resume after restart (`--resume`); skill paging for a long skill; large input (40 000-char spec pasted) → plan; large output (plan ≥ 300 lines); Vietnamese-only request using skills.
- `session_e2e.json`: ≥ 22 cases covering: first start creates copilot_memory; two-turn conversation keeps context; `/remember` then new session sees memory; `--resume` reopens chat; resume fallback after chat_url corrupted; `/compact` then continue; `@file` mention; 60 000-char pasted block (split); 150 KB file analysed via read_file paging; long answer (≥ 10 000 chars) saved intact in transcript; `/undo` after an edit; `/cd` to another folder; project `config.json` docs auto-attached (TIS docs question); crash recovery (process killed by timeout) then resume; `/sessions` lists; `/forget`; Ctrl+C equivalent `/exit` handoff present; Unicode file names; read-only reference root read; blocked command message shown; model fallback message; `/tasks` and `/plan` after a planning turn.
- `devtools/verify_session.py <testruns dir>`: runs `check_expectations` for a finished session job and prints PASS/FAIL with reasons.

- [ ] **Step 1: Failing tests** in tests/test_scenarios.py: suites load with the right counts (tis 10, routeros 20, zephyr 20, skills 20, session ≥ 22), ids unique, every session/skills case has inputs and expect, `make_job` shapes per kind, `check_expectations` on a temp workspace covering every expect key (pass and fail), verify scripts exist and are executable, `verify_xjob.sh` passes on /home/claude/data/gd32f303_xjob (skip if missing).
- [ ] **Step 2:** FAIL. **Step 3:** implement. **Step 4:** PASS. **Step 5:** commit `test(e2e): scenario suites, job generation and verification scripts`.
