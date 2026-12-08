# Diagnostic log and abnormal-session robustness — design

Date: 2026-12-08. Requested by Phương Nam (09:32, 09:36):
- "chú ý là có để log ở trong tool" — he will take the tool to his enterprise laptop, where he cannot reach Claude; when something fails there, he must be able to describe it from a log.
- "test case abnormal liên quan đến user và phần memory của 1 session" — sudden kills, the program started 2–3 times in one folder with commands in all of them at once, silly user mistakes. At least 10 cases, more if more odd cases turn up. Every case that exposes a bug gets fixed.

He delegates design decisions ("tự tung tự tác"); the decisions below are the controller's and are marked **Decision**.

## Current state (2026-12-08, HEAD 297ccaa)

- No diagnostic log for interactive use. A session keeps transcript.md / turns.jsonl (conversation text) in its store; the daemon writes events.log per job. Backend steps, sign-in, model switches, quota/throttle notices, retries and exceptions with stack traces are not recorded anywhere.
- Store writes are plain `open(..., "w")` (session.json, handoff.md, project.json, MEMORY.md rewrite in `forget`) — a kill mid-write leaves a truncated file. `remember` appends without a lock. `TaskList` (tasks.json, per project, shared by every session of the project) loads once per process and saves its in-memory copy: two sessions lose each other's updates; its tmp name is fixed (`tasks.json.tmp`), so two writers collide.
- `read_memory` catches only OSError: a MEMORY.md saved as UTF-16 or ANSI by the user raises UnicodeDecodeError.
- Two m365-cli processes cannot share one Edge profile: the second fails at browser launch with a generic "Không mở được trình duyệt … Có thể cửa sổ của tool đang mở sẵn ở terminal khác". Nothing says which process holds it.
- `claim` is not atomic: two processes resuming one crashed session can both claim it.
- A crashed session with no exchange is still offered for resume ("(chưa có yêu cầu)").

## Goals

1. A diagnostic log that lets the user (or Claude, from what the user reads out) reconstruct what happened, on any machine, without sharing conversation content by default.
2. No state corruption or lost update in the user store under kills, concurrent processes and odd files; every odd situation ends in a clear Vietnamese message, never a traceback.
3. ≥ 20 abnormal cases pinned by automated tests that run in the container AND on Windows (daemon job), plus real-browser cases on the laptop.

Non-goals: running several m365-cli instances against one Edge profile at the same time (one profile = one browser = one instance; **Decision**: refuse cleanly; separate profiles per instance is a possible later feature). Atomic writes of the user's own project files (unchanged: a temp file in the user's folder would break "never write into the project folder" and file identity/ACLs).

## 1. Diagnostic log

- Module `m365_cli/log.py`. **Decision**: one log file per process — `<user dir>/logs/m365-cli-YYYYMMDD-HHMMSS-<pid>.log` (UTF-8) — so concurrent instances never share or rotate a file that another process holds open (Windows cannot rename an open file). Retention at startup: keep the newest 30 files and at most 50 MB in total; older files are deleted (only files matching the name pattern, only inside `<user dir>/logs`).
- Line format: `HH:MM:SS.mmm LEVEL area [session] message` (date is in the file name). Areas: `start`, `session`, `store`, `backend`, `agent`, `tool`, `bug`.
- Level INFO by default; `"log_level"` in config.json or env `M365_CLI_LOG` (`DEBUG`/`INFO`/`WARNING`) overrides.
- **Decision — content policy**: INFO never holds prompt/reply text or file contents; it holds sizes, names, paths, commands, timings, notices and errors. DEBUG adds the first 300 characters of each sent message and reply. Config values whose key contains `token`, `password`, `secret`, `cookie` or `key` are written as `***`.
- What is logged (INFO unless stated):
  - start: version, Python, OS, source or exe (frozen) and its path, cwd, project key + store path, user dir, config summary (redacted), browser channel, profile dir, headless/window, unattended flag.
  - session: new / resume (same chat, new chat, fallback summary), crashed sessions marked, claim and take-over answers, /compact, exit (handoff size), instance-lock refusals.
  - store: every recovered or converted file (MEMORY encoding, broken session.json/project.json/tasks.json), lock waits longer than 2 s, write failures.
  - backend: browser launch (secs), navigation (url, attempt, error), sign-in step seen and action taken (account tile, KMSI "No", stopped at password/code), model pick (requested, chosen, disabled items), send (chars, parts), reply (secs, chars, read path: clipboard / DOM / visible text), quota and throttle notices (their text), waits/back-off, timeouts, Stop clicks, page errors (URL + the visible error text).
  - agent: request (chars), each turn (tools, format errors), model switches, compaction, step limit, finish (secs, turns).
  - tool: name, ok/error, secs, result chars; run_command adds the command and exit code; writes add path and bytes; refusals (outside workspace, guard) at WARNING.
  - Every error the user sees (`Lỗi: …`) is logged at ERROR with an **error code** `E<HHMMSS>-<4 hex>`, and the console line ends with `(mã E…)`.
  - Unexpected exceptions anywhere in a command: logged with traceback under a code; console: `Lỗi không mong muốn (mã E…): <one line>. Chi tiết trong log: <path>. Chạy "m365-cli bugreport" để gom thông tin.` The REPL keeps running when the exception happened inside one request.
- When the log cannot be created (read-only home, bad M365_HOME): one console warning, then the program runs without a file log.
- `m365-cli bugreport [--chat] [--out FILE]` and `/bug [--chat]` in the REPL:
  - Zip at `<user dir>/bugreports/bugreport-YYYYMMDD-HHMMSS.zip` (or `--out`): the newest 10 log files (≤ 20 MB), `about.txt` (version, Python, OS, source/exe, redacted config, user dir, profile dir present?, project store path), `errors.txt` (the last 50 WARNING/ERROR lines across those logs), the latest session's session.json and project.json; with `--chat` also its transcript.md and turns.jsonl.
  - Console summary (≤ 20 lines): version, OS, the last 5 errors (time, code, one line each), the zip path, and one line saying the zip holds no conversation text unless `--chat` was given. The summary is meant to be read out or copied when files cannot leave the machine.
- Daemon jobs: session jobs already run with `M365_HOME=<job>/home`, so their logs land in `<job>/home/logs/` and travel in the job archive. Agent jobs (in-process) write their log into `<job>/m365-cli.log`.
- README gets a "Log và báo lỗi" section.

## 2. Store safety under kills and concurrency

- `paths.write_text_atomic(path, text)`: unique temp in the same folder (`.<name>.<pid>.<rand>.tmp`), write, flush, fsync, `os.replace`; on Windows `PermissionError` retry up to 20 × 50 ms; the temp is removed on failure. Parent folders are created when missing. Used for session.json, handoff.md, project.json, MEMORY.md rewrites, tasks.json.
- `paths.file_lock(path, timeout=10.0)`: context manager on `<path>.lock` with an OS lock (`msvcrt.locking` on Windows, `fcntl.flock` elsewhere), so a killed holder never leaves a stale lock. Timeout → `StoreBusy` with a Vietnamese message. Lock files stay on disk (harmless, inside the store).
- MEMORY.md: `remember` appends under the lock; `forget` reads, writes the backup and rewrites under the lock (atomic).
- tasks.json: every TaskList operation reloads the file under the lock, applies the change and saves atomically before releasing it; the rendered list is the merged state.
- Session claim: `claim` re-reads session.json under the session's lock and refuses (`SessionBusy`, message names pid) when another live process owns it.
- `new_session` stays mkdir-exclusive (ids unique across processes).

## 3. Odd files and failing store

- MEMORY.md decoding: utf-8 (BOM allowed) → UTF-16 when it starts with a UTF-16 BOM → cp1258 → latin-1 with replacement. A non-UTF-8 file is read with a one-time warning; the next `remember`/`forget` converts it to UTF-8 under the lock and keeps the original bytes as `MEMORY.md.bak`. NUL bytes and control characters (except tab/newline) are dropped when lines are read.
- Broken session.json: `/sessions` lists it as `(hỏng) <id>`; `--resume <id>`/`/resume <id>` says it is broken and where; startup and crash marking skip it. Broken project.json: rewritten from what the store knows, original kept as `project.json.bak`, warning logged.
- Store folder deleted while running: the next write recreates the folders, warns once (console + log) and goes on.
- Store not writable (permissions, disk full): every store write is guarded; the first failure prints one warning (`Không ghi được vào kho dự án (…); phiên này tiếp tục nhưng không lưu được lịch sử/bộ nhớ.`), later failures only go to the log; the session continues.

## 4. Instances and session lifecycle

- **Instance lock** on the Edge profile: `<profile dir>.m365.lock` (OS lock held for the life of the process that uses the browser; holds pid, process start, cwd, start time as JSON for the message). Acquired before any session is created or claimed. If another live m365-cli holds it: `m365-cli đang chạy ở cửa sổ khác (pid N, thư mục X, từ HH:MM). Mỗi Edge profile chỉ dùng được cho một m365-cli mỗi lúc: hãy dùng cửa sổ đó, hoặc /exit ở đó rồi chạy lại.` Exit code 2; nothing written to the store. The daemon takes the lock for an agent job's duration only, so its session-job subprocesses are not blocked.
- Running inside the user dir (cwd is the user dir or inside it), or `-C`/`/cd` into it or into a file: refused with a clear message (exit 2 at startup; the REPL stays where it is for `/cd`).
- `M365_HOME` naming an existing file: clear error, exit 2.
- Crashed session with no exchange: not offered for resume; closed quietly (logged).
- Ctrl+C during startup (browser opening, model pick): clean exit (code 130), no traceback, no session left ACTIVE.
- `/resume` with an unknown id, no sessions, or the current session: clear message; the REPL continues.

## 5. Tests

- `tests/test_abnormal_sessions.py` (and siblings as needed), hermetic (`M365_HOME` temp dir, fake backend via `M365_CLI_FAKE_BACKEND`, real subprocesses where a kill or concurrency is the point). At least 20 cases; the case list in the plan is the minimum. Each test names its scenario in Vietnamese in its docstring.
- They run in the container (py3.13 chrome channel + py3.9) and on Windows through a new daemon job kind `unit_tests` (fixed command: `<daemon python> -m unittest discover -s tests -q` in the app dir, rc + tail in result.json; no job field changes what runs).
- Real-browser abnormal cases on the laptop: a new testplan `abnormal_e2e` (runner: runs may start in the background and after a delay; `before_run` gains `write_text` (with encoding), `corrupt` and `remove` steps confined to the job's workspace copy and home). Cases: second instance while the first is busy; third instance with `--resume`; kill during a reply then `--resume`; UTF-16 MEMORY.md before a run; corrupted session.json before `--resume`; store removed between runs.

## Constraints (binding)

- Never enter passwords/MFA; never log out; never change browser settings.
- m365-cli never writes its own state into the user's project folder; logs, locks, temps live under the user dir / profile dir.
- Python 3.9 compatible; user-facing strings Vietnamese; Windows is the primary platform (locks, `os.replace`, pids).
- Never silently truncate or drop user data; every recovery leaves a backup and a visible note.
- Tests hermetic; no test touches the real `~/.m365` or a real browser profile.

## 6. Hung commands and timed-out jobs (found by the final E2E run, 2026-12-08)

- z01_board_clock_r9 hung for 80 minutes inside `run_command west build …` although run_command has a 120 s timeout. On Windows `subprocess.run(..., capture_output=True, timeout=…)` kills only the shell on timeout and then calls `communicate()` WITHOUT a timeout; west → cmake → ninja → compilers inherited the output pipes, so the read never ends while any of them lives. The daemon's 90-minute job timeout finally killed the tree, but wrote no result.json for the job.
- **Decision**: `run_command` starts the shell in its own process group (Windows `CREATE_NEW_PROCESS_GROUP`, POSIX `start_new_session=True`), waits with `communicate(timeout)`, and on timeout (or Ctrl+C) kills the WHOLE tree (Windows `taskkill /F /T /PID`, POSIX `killpg(SIGKILL)`), then collects output for at most 5 s more; whatever was read is returned with `[Hết thời gian Ns: đã dừng lệnh và mọi tiến trình con]`. It never waits on a pipe without a bound.
- **Decision**: when the daemon ends a job by timeout or cancel, it writes (or completes) `testruns/<id>/result.json` with `"error": "timeout sau N phút (daemon đã dừng job và các tiến trình con)"` or `"error": "cancelled"`, `"finished"`, and the last 20 events.log lines, so every queued job leaves a result.
