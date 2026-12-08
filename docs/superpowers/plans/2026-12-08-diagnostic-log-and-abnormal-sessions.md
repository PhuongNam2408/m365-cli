# Diagnostic log and abnormal-session robustness Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** m365-cli keeps its user store consistent under kills, concurrent processes and odd files, refuses impossible situations with clear Vietnamese messages, and writes a per-process diagnostic log with a bug-report command.

**Architecture:** Two new helpers in `paths.py` (atomic write, OS file lock) carry the store safety; `session.py` and `tasks.py` use them. A new `log.py` gives every module a logger writing one file per process under `<user dir>/logs`; `bugreport.py` zips logs + facts. The runner gains a `unit_tests` job kind and background runs so the same abnormal tests run on Windows.

**Tech Stack:** Python ≥ 3.9 stdlib (`logging`, `msvcrt`/`fcntl`, `zipfile`, `subprocess`), unittest.

**Spec:** docs/superpowers/specs/2026-12-08-diagnostic-log-and-abnormal-sessions-design.md

## Global Constraints

- Python 3.9 compatible (no `match`, no `X | Y` evaluated at runtime, `from __future__ import annotations` where types use `|`).
- User-facing strings in Vietnamese; code, comments, log messages may be English or Vietnamese (log messages: Vietnamese or English, consistent per area).
- m365-cli never writes into the user's project folder; logs, locks and temp files live under the user dir (`paths.user_dir()`) or next to the profile dir.
- Never silently drop user data: every recovery keeps a `.bak` and leaves a visible note (console once + log).
- Tests are hermetic: temporary `M365_HOME`, fake backend (`M365_CLI_FAKE_BACKEND`), never the real `~/.m365` or a browser.
- Exit codes: 2 = refused before starting (instance busy, bad folder, bad M365_HOME); 130 = Ctrl+C during startup; existing codes unchanged otherwise.
- Never git add -A; never add `.superpowers/`.
- Run the whole suite on both interpreters before reporting: `M365_CLI_TEST_CHANNEL=chrome python3 -m unittest discover -s tests -q` and `/root/.local/bin/python3.9 -m unittest discover -s tests -q`.

## Review Focus

- Windows semantics the container cannot show: `os.replace` onto a file another process has open (PermissionError → retry), `msvcrt.locking` byte-range lock on a 0-length file (lock 1 byte at offset 0 after writing a byte or seek), pid reuse. Code paths must be written for them and tested where possible; the `unit_tests` daemon job runs the suite on Windows.
- A killed process holding a lock must never block the next one (OS locks only, no lock-by-existence files).
- Two processes appending to MEMORY.md at once must never interleave inside a line.
- A log failure (disk full, read-only, bad path) must never stop the program.
- The instance lock must not block the daemon's own session-job subprocesses (the daemon holds it only around an agent job).

---

### Task 1: Store write safety (atomic writes, OS locks, claim)

**Files:**
- Modify: `m365_cli/paths.py`, `m365_cli/session.py`, `m365_cli/tasks.py`, `m365_cli/main.py` (claim call sites)
- Test: `tests/test_abnormal_store.py` (new), `tests/abnormal_helpers.py` (new: helpers to spawn `python -m m365_cli` / helper scripts with a temp `M365_HOME` and fake backend)

**Interfaces:**
- Produces: `paths.write_text_atomic(path: Path, text: str, encoding: str = "utf-8") -> None` (newline="" so text is written as given; creates parents; unique temp `.<name>.<pid>.<6 hex>.tmp`; flush+fsync; `os.replace` with up to 20 retries 50 ms apart on PermissionError; temp removed on failure, exception re-raised).
- Produces: `class paths.StoreBusy(RuntimeError)`; `paths.file_lock(path: Path, timeout: float = 10.0)` context manager locking `<path>.lock` (Windows: `msvcrt.locking(fd, LK_NBLCK, 1)` polled every 50 ms; else `fcntl.flock(fd, LOCK_EX | LOCK_NB)` polled); raises `StoreBusy("Kho dự án đang bận (… giữ khóa …); thử lại sau.")` after timeout. Re-entrant use in one process is not required.
- Produces: `class session.SessionBusy(Exception)` and `SessionStore.claim(info: SessionInfo) -> None`: under `file_lock(info.dir / "session.json")`, re-read session.json; if it is ACTIVE with a live pid other than ours → raise `SessionBusy(f"Phiên {id} đang mở ở cửa sổ khác (pid {pid}).")`; else set ACTIVE/pid/pid_start and save. Module-level `claim(info)` stays for callers that already checked (keep backwards compatible).
- `write_text_lf` keeps its name and becomes atomic (calls `write_text_atomic`).

- [ ] **Step 1: Write failing tests** in `tests/test_abnormal_store.py` (each docstring names the scenario in Vietnamese):
  - `test_A01_atomic_write_never_leaves_partial_file`: a child process rewrites a 200 KB file in a loop with `write_text_atomic`; the parent kills it (SIGKILL / TerminateProcess) at 20 random moments; after each kill the file is exactly one of the full versions; no `.tmp` older than the kill survives in the folder after the next successful write (stray temps from killed writers may remain but never under the target name).
  - `test_A02_forget_killed_mid_rewrite_keeps_memory_whole`: same kill harness around `SessionStore.forget` on a 5 000-line MEMORY.md → MEMORY.md is the old or the new content, never truncated; `MEMORY.md.bak` is whole when present.
  - `test_A03_session_json_survives_kill_during_save`: kill during repeated `save` → `load` always succeeds.
  - `test_A04_three_processes_remember_concurrently`: 3 processes × 100 `remember` → 300 lines, each matching `^- \[\d{4}-\d{2}-\d{2}\] p[0-2]-\d+$`, none duplicated or merged.
  - `test_A05_three_processes_todo_add_concurrently`: 3 processes × 30 `TaskList.add` on one tasks.json → 90 tasks, ids unique, file valid JSON.
  - `test_A06_forget_while_another_process_remembers`: one process forgets a pattern repeatedly while another remembers 100 new lines → all 100 new lines present at the end.
  - `test_A07_two_processes_claim_same_session`: two processes call `SessionStore.claim` on one CRASHED session at the same moment (barrier via a file) → exactly one succeeds, the other raises `SessionBusy` naming the winner's pid.
  - `test_A08_lock_of_killed_holder_is_released`: a child takes `file_lock` and is killed while holding it → the parent gets the lock within 2 s.
  - `test_A09_new_session_ids_unique_across_processes`: 4 processes create 10 sessions each in the same second window → 40 distinct ids, 40 folders.
- [ ] **Step 2: Run them** — expect failures (missing functions, lost updates, partial files).
- [ ] **Step 3: Implement** the interfaces above; use them in `SessionStore.save`, `write_handoff`, `_write_project_json`, `remember` (append under the MEMORY lock), `forget` (lock + backup + atomic rewrite), `TaskList` (every mutating op: lock tasks.json, reload from disk, apply, atomic save; `items()`/`render()` reload when the file changed), and in `main.py` wherever a session is claimed on resume (catch `SessionBusy` → print it, start a new session instead in unattended mode; in interactive mode print it and return to the prompt / start fresh as the existing take-over logic decides).
- [ ] **Step 4: Run the new tests and the whole suite on both interpreters** — all pass.
- [ ] **Step 5: Commit** `fix(store): atomic writes, OS locks and checked claims keep the store whole under kills and concurrent sessions`.

### Task 2: Odd files and a failing store

**Files:**
- Modify: `m365_cli/session.py`, `m365_cli/main.py` (`/sessions`, `/resume`, startup messages), `m365_cli/tasks.py` (only if needed)
- Test: `tests/test_abnormal_files.py` (new)

**Interfaces:**
- Consumes: Task 1's `write_text_atomic`, `file_lock`.
- Produces: `session.read_text_any(path: Path) -> tuple[str, str]` (text, encoding used: "utf-8", "utf-16", "cp1258", "latin-1"; NUL and control chars other than tab/newline removed); `SessionStore.memory_warning: str` (set when MEMORY.md was not UTF-8, cleared after it is shown once); `SessionStore.list_sessions(limit, include_broken=False)` — with `include_broken=True` broken entries come back as `SessionInfo(id=..., status="broken", title=<reason>)`; `SessionStore.store_warning() -> str` (one-time warning after a store write failed; later failures only logged).
- A store write failure (OSError) inside the REPL never raises out of `remember`/`append_exchange`/`append_turn`/`save`/`write_handoff`: it records the warning and returns. `remember` called by the `remember` tool still reports failure to Copilot (tool result ERROR with the reason).

- [ ] **Step 1: Write failing tests** in `tests/test_abnormal_files.py`:
  - `test_A10_memory_utf16_bom_is_read_and_converted_on_write`: MEMORY.md written as UTF-16 LE with BOM → first message (fake backend, `-p`) contains its lines; the run prints a warning naming the encoding; a following `remember` leaves MEMORY.md UTF-8 with all old lines + the new one, original bytes in `MEMORY.md.bak`.
  - `test_A11_memory_cp1258_vietnamese_ansi`: Vietnamese text saved in cp1258 → same as A10.
  - `test_A12_memory_with_nul_and_binary_garbage`: random bytes + NULs inside lines → no exception, lines without NUL, warning.
  - `test_A13_broken_session_json_listed_and_resume_explains`: one session.json truncated mid-JSON → `/sessions` shows `(hỏng)` with its id; `--resume <that id>` prints a message containing "hỏng" and the path, exit code 1, no traceback; a normal start still works.
  - `test_A14_broken_project_json_repaired_with_backup`: garbage project.json → start succeeds, project.json valid again, `project.json.bak` holds the garbage.
  - `test_A15_store_deleted_while_running`: interactive run (stdin script) whose fake reply sleeps 3 s; the test deletes the project store during the sleep → the run finishes, prints one warning, the store exists again with the session folder.
  - `test_A16_store_not_writable_session_continues`: project store made read-only (POSIX chmod; Windows: read-only attribute on files + deny via attributes where possible; skip with reason if not enforceable) → `-p` request still answered, exit 0, one warning line.
  - `test_A17_huge_memory_starts_fast_and_first_message_bounded`: 100 000-line MEMORY.md → startup to first send < 5 s on the fake backend; first message ≤ `max_message_chars`.
- [ ] **Step 2: Run** — expect failures.
- [ ] **Step 3: Implement**: decoding fallback + conversion on next write (under the lock, `.bak` kept); broken session.json handling in list/load/resume/crash-marking; project.json repair; parents recreated by every store write; guarded store writes with the one-time warning.
- [ ] **Step 4: Run new tests + whole suite on both interpreters.**
- [ ] **Step 5: Commit** `fix(session): odd MEMORY encodings, broken session/project files and a vanished or read-only store end in a warning, not a crash`.

### Task 3: Instances and session lifecycle

**Files:**
- Modify: `m365_cli/paths.py` (instance lock), `m365_cli/main.py`, `m365_cli/runner.py` (agent jobs take the lock), `m365_cli/session.py` (empty crashed sessions)
- Test: `tests/test_abnormal_instances.py` (new)

**Interfaces:**
- Produces: `paths.InstanceLock(profile_dir: Path)` with `acquire() -> dict | None` (None = acquired; else the holder's info dict `{"pid", "start", "cwd", "since"}`) and `release()`; lock file `<profile_dir>.m365.lock` (sibling of the profile folder), OS lock held while the process uses the browser; the JSON holder info is rewritten by the holder after locking.
- `main.run_session` acquires it before opening the project store; refused → message from the spec §4, exit 2, nothing written to the store. Released at exit. The fake backend path takes the same lock (tests configure `profile_dir` per instance).
- `runner` agent jobs acquire it for the job's duration; session jobs do not (their subprocess does).

- [ ] **Step 1: Write failing tests** in `tests/test_abnormal_instances.py`:
  - `test_A18_second_instance_same_folder_refused`: instance 1 (fake reply sleeps 6 s, interactive) running; instance 2 in the same folder with the same `profile_dir` → exit 2 within 3 s, stdout names instance 1's pid and folder, instance 1 finishes normally, the store has exactly one session.
  - `test_A19_three_instances_at_once_only_one_runs`: 3 instances started within 0.2 s → exactly one exit 0 with its answer, two exit 2; store consistent (one session, MEMORY untouched).
  - `test_A20_second_instance_other_folder_same_profile_refused`: different folder, same profile → refused the same way.
  - `test_A21_resume_of_live_session_with_other_profile`: instance 1 running with profile P1; instance 2 with profile P2 and `--resume <instance 1's session id>` in unattended mode → message "đang mở ở cửa sổ khác", a NEW session is used, instance 1's session untouched.
  - `test_A22_kill_mid_request_then_resume`: kill the process while the fake reply sleeps → next start (unattended) prints the crashed-session notice; `--resume` resumes it; transcript keeps earlier exchanges; MEMORY unchanged.
  - `test_A23_empty_crashed_session_not_offered`: kill right after startup, before any request → next interactive start does NOT ask "Tiếp tục phiên đó?"; that session is closed (status closed/empty) and logged.
  - `test_A24_ctrl_c_during_startup`: SIGINT (Windows: CTRL_BREAK via new process group, or skip with reason) while the fake backend's start sleeps → exit 130, no traceback in output, no ACTIVE session left.
  - `test_A25_running_inside_user_dir_refused`: cwd = M365_HOME and cwd = its `projects/<key>` → exit 2, message names the user dir; nothing created.
  - `test_A26_cd_into_user_dir_or_file_refused`: `/cd <M365_HOME>` and `/cd <a file>` → message, REPL stays in the old folder (next `/project` shows it).
  - `test_A27_m365_home_is_a_file`: `M365_HOME` points to a file → exit 2 with a clear message, no traceback.
  - `test_A28_resume_odd_inputs`: `/resume doesnotexist`, `/resume` with no sessions, `/resume <current id>` → each prints a clear message and the REPL continues (a following request is answered).
  - `test_A29_same_folder_different_spellings_one_store`: trailing separator, relative path via `-C ..\x`-style, symlinked path (POSIX; skip on Windows without privilege), and on Windows a different letter case → one project key.
- [ ] **Step 2: Run** — expect failures.
- [ ] **Step 3: Implement** the instance lock, refusals, empty-session handling, Ctrl+C at startup, `/resume` messages; runner agent jobs take the lock.
- [ ] **Step 4: Run new tests + whole suite on both interpreters.**
- [ ] **Step 5: Commit** `feat(main): one m365-cli per Edge profile with a clear refusal; odd starts and resumes end in clear messages`.

### Task 4: Diagnostic log and bug report

**Files:**
- Create: `m365_cli/log.py`, `m365_cli/bugreport.py`
- Modify: `m365_cli/main.py` (setup, error codes, `bugreport` command, `/bug`, top-level exception handling), `m365_cli/agent.py`, `m365_cli/backends/edge.py`, `m365_cli/tools.py` (tool logging via the agent is enough where simpler), `m365_cli/session.py`, `m365_cli/runner.py` (agent job log file), `README.md`, `config.example.json` (`log_level`)
- Test: `tests/test_diag_log.py` (new)

**Interfaces:**
- Produces: `log.setup(user_dir: Path, level: str = "INFO", path: Path | None = None) -> Path | None` (None when the file cannot be created; one console warning then); `log.get(area: str) -> logging.Logger` (logger `m365.<area>`); `log.set_session(session_id: str) -> None`; `log.error_code() -> str` (`E%H%M%S-xxxx`); `log.report(area: str, message: str, exc: BaseException | None = None) -> str` (logs ERROR with the code and traceback when exc given; returns the code); `log.current_path() -> Path | None`.
- Produces: `bugreport.make(user_dir: Path, store: Path | None, include_chat: bool = False, out: Path | None = None) -> tuple[Path, str]` (zip path, console summary).
- File name, retention, line format, levels, content policy and redaction exactly as spec §1.

- [ ] **Step 1: Write failing tests** in `tests/test_diag_log.py`:
  - `test_L01_one_file_per_process_in_user_dir`: two processes (`-p` with fake backend) → two files `logs/m365-cli-YYYYMMDD-HHMMSS-<pid>.log`, each with a start line holding version, Python, OS, cwd, project key.
  - `test_L02_retention_keeps_newest_30_and_50mb`: 40 old files (some large) → after setup 30 newest remain and total ≤ 50 MB; files not matching the pattern untouched.
  - `test_L03_info_has_no_conversation_text`: a request "BÍ MẬT-123" and reply "TRẢ LỜI-456" → neither string in the INFO log; sizes are; with `M365_CLI_LOG=DEBUG` both appear (first 300 chars).
  - `test_L04_config_secrets_redacted`: config with `api_token`, `password` → `***` in the start line.
  - `test_L05_error_code_printed_and_logged`: backend raising BackendError → console line contains `(mã E` + code; the same code on an ERROR line in the log.
  - `test_L06_unexpected_exception_in_request_keeps_repl_alive`: fake backend reply that makes a tool raise an unexpected exception (inject via a test hook) → console "Lỗi không mong muốn (mã E…)" with the log path; traceback in the log; the next request in the same run is answered.
  - `test_L07_log_unwritable_program_still_runs`: user dir logs folder not writable → one warning, request answered, exit 0.
  - `test_L08_bugreport_zip_contents_and_summary`: after a run with one error → `m365-cli bugreport` exit 0; zip has the log file(s), about.txt (redacted config), errors.txt (contains the code), session.json, project.json, and NO transcript.md/turns.jsonl; summary ≤ 20 lines with the code; `--chat` adds transcript.md and turns.jsonl.
  - `test_L09_repl_bug_command`: `/bug` in the REPL prints the same summary and zip path.
  - `test_L10_backend_events_logged` (edge mock page, chrome channel): model pick, send chars, reply secs/chars/read path and a quota notice appear as INFO lines in the log.
- [ ] **Step 2: Run** — expect failures.
- [ ] **Step 3: Implement** log.py, bugreport.py and the instrumentation listed in spec §1 (start, session, store, backend, agent, tool); top-level handlers in main (per-request exception → code + continue; startup exception → code + exit 1); `m365-cli bugreport` subcommand (allowed from the exe); `/bug`; runner agent jobs log to `<job>/m365-cli.log`; README "Log và báo lỗi"; `log_level` in config.example.json.
- [ ] **Step 4: Run new tests + whole suite on both interpreters.**
- [ ] **Step 5: Commit** `feat(log): per-process diagnostic log with error codes, and m365-cli bugreport / /bug`.

### Task 5: Abnormal cases on Windows (daemon unit_tests job, background runs, abnormal_e2e plan)

**Files:**
- Modify: `m365_cli/runner.py`, `m365_cli/scenarios.py` (checks for the new plan), `devtools/make_jobs.py` (new suite), `testplans/abnormal_e2e.json` (new)
- Test: `tests/test_runner_abnormal.py` (new)

**Interfaces:**
- Produces: job kind `"unit_tests"`: runs `[sys.executable, "-m", "unittest", "discover", "-s", "tests", "-q"]` in `APP_DIR` with `M365_CLI_TEST_CHANNEL` unset (msedge default) and a temp `M365_HOME`, timeout 60 min; result.json: `rc`, `secs`, `ran`, `failures`, `errors`, `skipped` (parsed from unittest's last lines), `log_tail`; full output in `<job>/unit_tests.log`. No job field changes the command.
- Produces: session-job run keys `"background": true` (start this run and go on; the job waits for every background run before finishing; each run its own `session_stdout_<n>.txt`) and `"start_after_sec": <number>` (delay after the previous run started); validation in `validate_job`.
- Produces: `before_run` steps `{"write_text": "<rel or m365:rel>", "text": "...", "encoding": "utf-8|utf-16|cp1258"}`, `{"corrupt": "<rel or m365:glob>", "mode": "truncate_half|garbage"}`, `{"remove": "<rel or m365:rel>"}` — all confined to the job's workspace copy or its project store (`_leaves_folder` rules), validated in `validate_job`.
- `testplans/abnormal_e2e.json`: at least 6 cases with the real browser (spec §5 list), each with `expect` checks the existing `check_expectations` understands (add check kinds only if needed, with unit tests).

- [ ] **Step 1: Write failing tests** in `tests/test_runner_abnormal.py`:
  - `test_R01_unit_tests_kind_runs_fixed_command`: a fake APP_DIR with a tiny passing suite → result rc 0, ran/failures parsed; a job with extra fields (`command`, `args`) cannot change what runs (validate_job rejects unknown command fields or ignores them — pick reject).
  - `test_R02_background_run_and_start_after`: two runs, first `background: true` sleeping 3 s, second `start_after_sec: 1` → both recorded, total time < 5 s, both stdout files.
  - `test_R03_before_run_write_text_encodings`: utf-16 and cp1258 files written byte-exact.
  - `test_R04_before_run_corrupt_and_remove_confined`: corrupt a session.json in the store; remove a store folder; paths leaving the workspace/store rejected by `validate_job`.
  - `test_R05_abnormal_plan_validates`: every job generated by `make_jobs` for `abnormal_e2e` passes `validate_job`.
- [ ] **Step 2: Run** — expect failures.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run new tests + whole suite on both interpreters.**
- [ ] **Step 5: Commit** `feat(runner): unit_tests job kind, background runs and store-shaping steps; abnormal_e2e plan`.

### Task 6: Hung commands and timed-out jobs

**Files:**
- Modify: `m365_cli/tools.py` (`run_command`), `m365_cli/runner.py` (daemon end of job; reuse `kill_tree`/`taskkill_command` — move them to a shared helper if tools.py needs them, e.g. `m365_cli/proctree.py`)
- Test: `tests/test_hung_commands.py` (new)

**Interfaces:**
- Produces: `proctree.kill_tree(proc) -> None` (moved from runner; runner imports it), `proctree.popen_group(argv, **kw) -> subprocess.Popen` (own process group per platform).
- `Workspace.run_command(command, timeout=120)` keeps its signature and result format; the timeout header becomes `[Hết thời gian {timeout}s: đã dừng lệnh và mọi tiến trình con]`; KeyboardInterrupt during the wait kills the tree and re-raises.
- Daemon: after `run_job_process` returns "timeout"/"cancelled", `_complete_result(jid, reason, minutes)` writes/merges result.json (`error`, `finished`, `events_tail`).

- [ ] **Step 1: Write failing tests** in `tests/test_hung_commands.py`:
  - `test_H01_timeout_kills_grandchild_holding_the_pipe`: command = shell → python child → python grandchild that inherits stdout, prints "start", sleeps 120 s; timeout 2 → returns in < 15 s, result has the new header and "start", the grandchild pid is gone within 5 s.
  - `test_H02_output_before_timeout_kept_and_errors_first`: a command printing an "error:" line then hanging → the error line is in the result.
  - `test_H03_ctrl_c_kills_tree`: KeyboardInterrupt raised into the wait (simulate via a thread calling `_thread.interrupt_main()` after 1 s) → tree killed, KeyboardInterrupt propagates.
  - `test_H04_normal_command_unchanged`: exit code and output format as before (existing run_command tests stay green).
  - `test_H05_daemon_timeout_writes_result`: a fake job subprocess that sleeps past a 2 s timeout → result.json exists with `error` starting "timeout", `finished`, `events_tail`.
  - `test_H06_daemon_cancel_writes_result`: cancel file → result.json `error: "cancelled"`.
- [ ] **Step 2: Run** — expect failures.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run new tests + whole suite on both interpreters.**
- [ ] **Step 5: Commit** `fix(tools,runner): a timed-out command takes its whole process tree down; a stopped job always leaves a result`.

### Task 7: Minor sweep (routed review minors of Tasks 1–6)

**Files:**
- Modify: `m365_cli/main.py` (start-up glue may move to a new `m365_cli/startup.py`), `m365_cli/session.py`, `m365_cli/paths.py`, `m365_cli/evals.py`, `m365_cli/runner.py`, `.gitignore`
- Test: the existing abnormal test files (extend), plus `tests/test_startup.py` if a module is split out

**Interfaces:**
- Produces: `-C` naming a file, a missing folder, or a place inside the user dir → exit 2 (`EXIT_REFUSED`) at start-up.
- Produces: one Vietnamese wording for "session open in another window" everywhere (start-up, `--resume`, `/resume`).

- [ ] **Step 1: Write failing tests** for each item:
  - `-C <file>` / `-C <missing>` → exit 2 (update the tests that pinned 1).
  - Ctrl+C gaps: a second Ctrl+C during the start-up abandon path; Ctrl+C while `login` waits for a busy profile; a Playwright-style error from `close()` during login's Ctrl+C → each exits 130 with no traceback.
  - `abandon()` (Ctrl+C at start-up): a session this run had resumed returns to CRASHED (still offered next start); a never-used new session is closed with `closed_reason "empty"`; matching uses (pid, pid_start).
  - `M365_HOME` set, no `profile_dir`, and `<app>/.edge-profile` exists → one notice that the legacy profile is not used and how to keep it (`"profile_dir"` in config).
  - `.gitignore` ignores `*.m365.lock*`.
  - The busy-session refusal uses one wording in all three places.
  - `m365-cli eval` takes the instance lock (refused with exit 2 when busy).
  - "Lock file cannot be made" (read-only profile parent) → one warning, the run continues without the instance check — in main and in the runner.
  - Read-only store claim: an unreadable (non-FileNotFoundError OSError) session.json → `StoreBusy`, consistent with the locked path.
  - `write_text_atomic` onto a symlinked MEMORY.md writes through to the link target and keeps the target's mode.
- [ ] **Step 2: Run** — expect failures.
- [ ] **Step 3: Implement**; move start-up glue (`BreakAsCtrlC`, `user_dir_problem`, `backend_profile`, `take_profile`, `login_command`) out of main.py into `startup.py`; move `process_start`/`pid_alive` below `paths` (e.g. `procinfo.py`) so `paths.InstanceLock` no longer imports `session`; the runner reuses `take_profile`; `_memory_text` uses `read_text_any` (or `read_text_any` leaves the interface).
- [ ] **Step 4: Run new tests + whole suite on both interpreters.**
- [ ] **Step 5: Commit** `fix: review minors — exit codes, Ctrl+C gaps, abandon(), legacy-profile notice, one refusal wording, eval lock`.
