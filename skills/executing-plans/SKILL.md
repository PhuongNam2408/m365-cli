---
name: executing-plans
description: Use when executing an implementation plan in the current session as the implementer yourself — your human partner chose inline execution, or no subagent tool is available
---

## Dùng trong m365-cli

- Tự thực hiện plan trong phiên này, không giao từng task cho subagent. Mỗi task của plan là một mục `todo` (add/start/done); sổ theo dõi (ledger) nằm ở `m365:plans/<plan-stem>.sdd/progress.md` (plan-stem = tên file plan bỏ đuôi .md; ghi bằng `write_file`/`edit_file`, `run_command` không thấy `m365:`).
- Các "script" của bản gốc (tạo workspace, task-start, task-done, review-package) KHÔNG có: làm bằng tay với `run_command` / `read_file` / `write_file` như mô tả trong skill. `run_command` là PowerShell 5.1: không dùng `&&`/`||`.
- Review cuối cùng: tool `agent` + mẫu `code-reviewer.md` của skill requesting-code-review (đọc bằng `skill` với `file:`). Nếu không có `agent` thì tự review và ghi rõ vào ledger.
- Git worktree và commit chỉ áp dụng nếu dự án dùng git và người dùng đồng ý.
- Subagent dùng cùng chuỗi model với phiên chính.

# Executing Plans

Execute the plan yourself, task by task, in this session: no implementer
subagent per task, no reviewer per task. One fresh-context review of the
whole change at the end.

**Why inline:** Subagent-driven development pays for a fresh implementer
and a fresh reviewer on every task, each re-reading the codebase from zero.
Inline execution pays for one context (yours) plus one reviewer at the end.
What it gives up is a fresh context per task and a second pair of eyes per
task. This skill keeps what those two things bought, by other means: the
brief is the spec, the ledger is your memory, TDD is the per-task gate, and
the final reviewer is the second pair of eyes.

**Core principle:** The plan already did the thinking. Execute it exactly,
prove each step with a test you watched fail and then pass, and leave a
record that survives your own forgetting.

**Narration:** between tool calls, narrate at most one short line — the
ledger and the tool results carry the record.

**Continuous execution:** Do not pause to check in with your human partner
between tasks. They chose inline execution to spend less, not to answer
"should I continue?" after every task. Execute all tasks from the plan
without stopping.

**Rulings, not stalls.** Conflicts, ambiguities, plan defects — decide them.
The spec is the binding authority, the plan is its argument, and your
judgment settles what neither answers. Record every decision in the ledger
as `Ruling: <what you decided> — <why> — <what it costs if wrong>`, and keep
going. Deviating from the plan without a ledgered ruling is a decision made
in secret.

Four things stop you, and only these: an irreversible or destructive
operation; a security-sensitive action; a side effect outside this workspace
that norms say you ask about first (a merge, a push to a shared branch, a
publish); and a plan so broken that every path forward is a guess. For
those, stop and ask.

## When to Use

- You have a plan from the writing-plans skill and your human partner
  chose inline execution at the handoff.
- The `agent` tool is unavailable or failing. Never fabricate a dispatch;
  run the plan here.
- Tasks are mostly independent — the same precondition as
  subagent-driven-development.

A fully specified plan makes inline execution transcription plus testing.
Subagents use the same model chain as the main session.

Prefer subagent-driven-development when your human partner
wants a review gate on every task, or when the plan is long enough that
its later tasks would run on a compacted context. Inline execution over a
long plan still works — the ledger is what makes it recoverable — but the
last tasks get the least of you.

## The Process

1. **Setup:** (optional worktree), create the plan's workspace and ledger, read the plan and spec, pre-flight scan, load test-driven-development.
2. **Per task:**
   1. Take the task: write its brief, record BASE, mark the `todo` in progress.
   2. Work the steps in order: TDD, run every verification, read every output.
   3. Step output differs from the plan's `Expected:`? Plan wrong: rule and ledger. Code wrong: use systematic-debugging. Then continue the steps.
   4. Commit as the plan's commit steps say (only if the project uses git).
   5. Completion contract met? If not, finish the task. If yes, complete the task: run the tests, ledger the result, mark the `todo` done.
3. More tasks remain? Back to 2.
4. **Final whole-change review** (a fresh reviewer through the `agent` tool).
5. Re-grade the findings. Critical/Important: ONE fix pass, each fix RED then GREEN plus a green suite. Minor: ledger.
6. Final review clean: leave this plan's workspace `m365:plans/<plan-stem>.sdd/` as it is (it stays in the project store, outside the repo).
7. Report to your human partner (if the project uses git, ask how they want to integrate the branch: merge, PR, or leave it).

## Setup

An isolated git worktree is optional: only if the project uses git and your human partner agrees. If it does use git, never start implementation on a main/master branch without your human partner's explicit consent.

Conversation memory does not survive compaction. An inline executor that
loses its place re-implements tasks whose commits already exist — the same
failure as a controller re-dispatching them, paid for in your own context.
Track progress in a ledger file, not only in todos. The `todo` list is a
live view; the ledger is the record.

The workspace and ledger are shared with subagent-driven-development
— same directory, same format — so a plan can change executors mid-flight
and the new one resumes from the same ledger.

- Each plan owns a workspace: at skill start, create the directory
  `m365:plans/<plan-stem>.sdd/` (`<plan-stem>` is the plan file
  name without `.md`); the first `write_file` into it (e.g. the ledger)
  creates it. `run_command` cannot see `m365:` paths: use `write_file`,
  `read_file`, `edit_file` and `list_dir` for everything in the workspace.
  It is home to every artifact for THIS plan: ledger, briefs, review
  packages. Another plan's directory is never yours to read or write.
- Check for this plan's ledger at `<workspace>/progress.md`. If its first
  line names your plan file, tasks with a `Task <N>: complete` line are
  DONE — do not redo them; resume at the first task without one. Their
  commits exist in git (if the project uses it) even when your context no longer remembers making
  them: after compaction, trust the ledger (and `git log`, if any) over your own
  recollection. A ledger whose first line names a different plan file is
  another plan's progress: leave it and start your own, fresh.
- Create the ledger with its identity as the first line:
  `# SDD ledger — plan: <plan file path>`.
- If the workspace is ever deleted, recover from `git log` (if the project uses git) and the plan file.

Read the plan once, note its context and Global Constraints, and create a
`todo` item per task (`todo` action add). If the plan names a Spec, read that too: the spec is the
authority the plan argues from, and conflicts inside the plan resolve
against it. A plan with no reachable spec gets a ledger note saying so —
rulings made without one are provisional.

**REQUIRED SUB-SKILL:** load the test-driven-development skill now,
before Task 1. It governs every step of every task below; a plan whose
steps already say "write the failing test first" does not exempt you
from reading it.

Before Task 1, scan the plan for conflicts between tasks. The plan's
Interfaces blocks tell you where to look: for every task that consumes
what an earlier task produces, one ledger row — the two tasks, what one
produces against what the other consumes, and what you found. Tasks that
share nothing get no row; a plan whose tasks share nothing gets the single
line `Pre-flight: no shared interfaces`. Rule on each conflict a row
surfaces with the spec as the binding authority, record the ruling beside
its row, and start Task 1. Each task's own text is checked when you read
its brief, not here.

## The Task Loop

Everything you print, and every tool result, stays resident in your
context for the rest of the session. Redirect long test output to a file
in the workspace and read its tail; read a brief, not the whole plan.

### 1. Take the task

- Make the brief and note BASE. Copy the plan's header context, its Global
  Constraints, the task's own section and the Interfaces of the tasks it
  consumes into `<workspace>/task-<N>-brief.md` with `write_file`
  (read the plan with `read_file`). If the project uses git, BASE is the
  output of `run_command` `git rev-parse HEAD`; note it in the brief.
  Read the brief for every task, including ones you remember from setup:
  what you remember is a summary, the brief has the exact values,
  signatures, and test cases.
- Mark the task's `todo` item started (`todo` action start).

Every tool call is a turn that re-reads your whole context. Bookkeeping
rides along with work — a ledger append in the same call as the commit,
never in a call of its own.

### 2. Work the steps

The plan's steps are already in RED-GREEN order; follow them in that
order under test-driven-development, loaded at setup. A test
step's code is written first and run first. Watching it fail is a step,
not a formality — a test that passes before the implementation exists is
a finding about the test.

Every step that runs a command has an `Expected:` line. Run the command,
read its output, and compare. Three outcomes:

- **Matches.** Next step.
- **The code is wrong.** Use systematic-debugging. Find the
  cause; never patch the symptom to make the step's output match.
- **The plan is wrong** — a step contradicts the spec, an interface from an
  earlier task doesn't match what this task consumes, a command that
  cannot work. Rule on the smallest change that satisfies the spec, ledger
  it as `Task <N>: Ruling: <finding> — <what you decided and why>`, and
  continue. The ruling is carried, not remembered: later tasks that touch
  the same interface read it from the ledger.

Commit as the plan's commit steps say. A task that spans several commits
is fine; BASE is what the review range is cut from, never `HEAD~1`. Without git there are no commits: skip the commit steps.

### 3. The completion contract

Before a task's ledger line, all of the following are true, with evidence
in this session — not inferred from the diff looking right:

- Every test the brief names exists and ran in this task, and you read
  the output.
- The final test run for the task passed — the "complete the task" run below — and
  its command and result are in the ledger line.
- Every `Expected:` line in the brief was compared against real output.
- Every deviation from the brief has a `Ruling:` line in the ledger.

**REQUIRED SUB-SKILL:** the verification-before-completion skill governs
the claim. If any item is missing, the task is not complete: finish it.

### 4. Complete the task

Run the test command the brief names for the whole task with `run_command`,
printing only the tail of the output, for example
`<test command> *> $env:TEMP\task-<N>-test.log; Get-Content $env:TEMP\task-<N>-test.log -Tail 30`
(PowerShell 5.1; also check the exit code with `$LASTEXITCODE`). If the log is
worth keeping, save its tail with `write_file` to `m365:plans/<plan-stem>.sdd/task-<N>-test.log`. Only if the
tests pass, append the completion line to the ledger (`edit_file` or
`write_file` on `<workspace>/progress.md`):

`Task <N>: complete (commits <base7>..<head7>, tests: <command> → <result>)`

A failing run records nothing; the task is not complete. When it records,
mark the `todo` item done (`todo` action done) and take the next task.

## Final Review

Build a review package in the workspace: with git, `run_command`
`git diff MERGE_BASE..HEAD` and `git log --oneline MERGE_BASE..HEAD`
(MERGE_BASE = the commit the work started from, e.g. `git merge-base main HEAD`),
then save the output with `write_file` as `m365:plans/<plan-stem>.sdd/review.diff`
and `review-log.txt`; without git, write
a list of the changed files with `write_file`. Review from those files.

**With the `agent` tool:** dispatch the reviewer (`agent`: description +
`[[CONTENT]]` prompt) using the requesting-code-review skill's
code-reviewer.md (`skill` with name: requesting-code-review, file: code-reviewer.md), with the
package path, the plan and spec paths, the plan's Review Focus section
verbatim if it has one (the input classes and failure modes the plan's
tests do not exercise — the reviewer checks each deliberately), and a
pointer to the ledger's `Ruling:` lines so it can weigh the calls you
made. The subagent uses the same model chain as the main session. This is the one fresh context the whole run buys. Do not
skip it, and do not replace it with your own read of the diff.

**Without the `agent` tool:** read code-reviewer.md (`skill`, name: requesting-code-review, file: code-reviewer.md) and perform that review
yourself against the package, as a separate pass after the last task's
ledger line. Write `Final review: self-review (no agent tool)` to the
ledger, and say so in your final message: a self-review by the author is
weaker than a fresh reviewer, and your human partner decides whether that
is enough before merge.

Sort the findings before you act on any of them. The reviewer's severity
labels are advice; the gate is yours. Its "Declined to judge" list is
yours too: every line there is a ruling you make and ledger, exactly like
a plan conflict — `Final: Ruling: <behavior the reviewer set aside> —
<what a reasonable person using this software gets, and why that stands
or why it is now a finding> — <cost if wrong>`. Re-grade first, by effect: the
spec is a vision document, and a finding's grade is what a reasonable
person using this software gets if it ships, not whether the spec names
the input that triggers it — a reviewer who set a finding at Minor
because the spec was silent has graded the spec, not the effect. Then:

- **Critical and Important** enter the fix pass.
- **Minor** goes to the ledger as `Final: minor (deferred): <one-liner>`
  and to your final message under "Deferred minors". Minors never enter
  the fix pass, and never become rulings — a ruling is a decision about a
  conflict, not a note that you declined a polish suggestion.

Fix the Critical and Important findings yourself — you are the
implementer here — in ONE pass. Each fix is verified by TDD, not by a
second reviewer: write the test that reproduces the finding, watch it
fail, make it pass, then run the whole suite. Record each in the ledger as
`Final: fixed <finding> — <test name> RED→GREEN, suite <N>/<N>`. A fix
without a test that failed first is not verified; a suite that is not
green after the pass means the pass is not over. Do not dispatch a
re-review: it would re-read a diff whose covering tests already answer
"addressed" and whose suite run already answers "broke nothing".

A finding you decide not to fix is a ruling — `Final: Ruling: <finding> —
<why the code stands> — <cost if wrong>` — and reaches your human partner
in the rulings list. There is no second fix pass.

## Finish

Before you delete anything, collect every ledger line containing
`Ruling:` into your final message under "Rulings I made", in the order you
made them, each with what it costs if wrong, and every `minor (deferred)`
line under "Deferred minors". Both lists are exhaustive. Your final
message is the only place the decisions you took on your human partner's
behalf — and the findings you chose not to act on — reach them.

When the final review is clean and its fixes are committed, you may
leave this plan's workspace `m365:plans/<plan-stem>.sdd/` as it is: it lives in the project store, not in the repo, and
cannot be deleted from `m365:` anyway — the git history, if any, is the record. Sibling
directories belong to other plans; leave them alone.

If the project uses git, the work is done when your human partner has decided how to integrate it; otherwise just report.

## Common Rationalizations

| Excuse | Reality |
|--------|---------|
| "I remember what Task N says" | You remember a summary. The brief has the exact values. Read it. |
| "The plan's code is right, skip watching the test fail" | A test you never saw fail proves nothing. It is one step. Run it. |
| "I'll run the full suite at the end instead of per step" | Per-step runs are how you learn which step broke it. The end-of-task run is the contract, not a substitute. |
| "The plan is wrong here, I'll just do the right thing" | Do the right thing and ledger the ruling. Unledgered deviation is a decision made in secret. |
| "I'll write the ledger lines after a few tasks" | Compaction does not wait for a convenient moment. One line per task, in the same message as the commit. |
| "Let me check in before the next task" | They chose inline to spend less. Progress prompts spend their time instead. Only the four stops stop you. |
| "I read my own diff carefully; the final reviewer is redundant" | Same author, same blind spots. The reviewer is the only fresh context this run buys. |
| "Tests should pass, the change was trivial" | "Should" is not evidence. The contract requires the command and its output. |
| "Subagents are slow and expensive, I'll skip the final review too" | Inline already removed the per-task reviewers. One review of the whole branch is the floor, not the ceiling. |
| "The reviewer said Minor, so it's Minor" | The label graded the spec's silence. Grade what the person gets. Re-grade, then gate. |
| "The fix is obvious, no need for a failing test first" | The failing test is the only proof the finding was real and is now gone. Without it you have a diff and a hope. |
| "I'll fix the minors too while I'm in there" | Every minor you fix is a test, a fix, and a suite run your partner did not ask for. Ledger them; your partner decides. |
