# Task 9 report

Implemented: A1 looks_mangled, A2 agent MANGLED_REMINDER handling (2 reminders, 3rd consecutive mangled reply ends like other format errors; counter resets on a reply with calls), A3 prompt fence wording (~~~), B1 quote-aware segment split (_split_segments), B2 ALLOWED additions, B3 GUARD_HINT appended to blocked-command message, C1 Workspace(read_roots) + resolve_read for list_dir/read_file/search (writes stay workspace-only), C2 run_job read_roots (job JSON + ZEPHYR_BASE from tool_env) and main.py/evals.py config "read_roots", C3 Agent(env_facts) rendering "MÔI TRƯỜNG:" via single-pass placeholder substitution ({env}).

TDD: tests/test_round4.py (18 tests). RED: first run failed with ImportError (MANGLED_REMINDER/looks_mangled missing). GREEN: 18/18 OK. Full suite: `COPILOT_CLI_TEST_CHANNEL=chrome python3 -m unittest discover tests` -> Ran 197 tests, OK.
Replaced old tests/test_e2e_fixes.py::test_prompts_mention_four_backticks (contradicts A3).

Concerns: the brief's exact A3 text says "Không dùng ````" (contains four backticks), so SYSTEM_PROMPT/MANGLED_REMINDER legitimately contain "````"; the test asserts no 4-backtick recommendation, FORMAT_REMINDER has none, SYSTEM_PROMPT has none besides that sentence. Chat (main.py) does not pass env_facts; only run_job does.
