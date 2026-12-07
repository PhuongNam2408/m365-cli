---
name: subagent-driven-development
description: Use when executing implementation plans with independent tasks in the current session
---

## Dùng trong m365-cli

- Mỗi task của plan do một subagent mới thực hiện qua tool `agent` (description + prompt trong `[[CONTENT]]`, chạy ở tab Copilot mới, cùng workspace, không lồng được); sau mỗi task có một subagent reviewer khác. `agent` là một lần gọi, không "resume" được: vòng sửa lỗi gọi lại một implementer mới kèm brief và danh sách lỗi.
- Mỗi task của plan là một mục `todo`; sổ ledger và các file brief/report/review nằm trong `m365:plans/<plan-stem>.sdd/` (plan-stem = tên file plan bỏ đuôi .md). Thư mục tự được tạo khi `write_file` ghi file đầu tiên vào đó (`run_command` không thấy đường dẫn `m365:`).
- Các "script" của bản gốc (sdd-workspace, task-brief, review-package, sdd-repo) KHÔNG có: làm bằng tay bằng `read_file`, `write_file`, `run_command` như skill mô tả (ví dụ review package = chạy `git diff BASE..HEAD` rồi lưu kết quả bằng `write_file` vào `m365:plans/<plan-stem>.sdd/`). `run_command` là PowerShell 5.1: không dùng `&&`/`||`.
- Các mẫu prompt (implementer-prompt.md, task-reviewer-prompt.md, re-review-prompt.md) và thư mục references/ đọc bằng `skill` với `name: subagent-driven-development` và `file:`.
- Git, worktree và commit chỉ áp dụng nếu dự án dùng git và người dùng đồng ý. Subagent dùng cùng chuỗi model với phiên chính.

# Subagent-Driven Development

Execute plan by dispatching (with the `agent` tool) a fresh implementer subagent per task, a task review (spec compliance + code quality) after each, and a broad whole-change review at the end.

**Why subagents:** You delegate tasks to specialized agents with isolated context. By precisely crafting their instructions and context, you ensure they stay focused and succeed at their task. They should never inherit your session's context or history — you construct exactly what they need. This also preserves your own context for coordination work.

**Core principle:** Fresh subagent per task + task review (spec + quality) + broad final review = high quality, fast iteration

**Narration:** between tool calls, narrate at most one short line — the
ledger and the tool results carry the record.

**Continuous execution:** Do not pause to check in with your human partner between tasks. Execute all tasks from the plan without stopping. The only reasons to stop are the four named below, or all tasks complete. "Should I continue?" prompts and progress summaries waste their time — they asked you to execute the plan, so execute it.

**Rulings, not stalls.** A running plan does not wait on a human. Conflicts,
ambiguities, plan defects, a cap you would have asked to exceed — decide
them. The spec is the binding authority, the plan is its argument, and your
judgment settles what neither answers. Record every decision in the ledger as
`Ruling: <what you decided> — <why> — <what it costs if wrong>`, and keep
going. A wrong ruling costs rework your human partner can see and undo; a
session parked on a question costs their whole day and buys nothing.

Four things stop you, and only these: an irreversible or destructive
operation; a security-sensitive action; a side effect outside this workspace
that norms say you ask about first (a merge, a push to a shared branch, a
publish); and a plan so broken that every path forward is a guess. For those,
stop and ask.

## When to Use

Decide in this order:

1. No implementation plan: brainstorm first (brainstorming skill, then writing-plans), or work manually.
2. Tasks tightly coupled: manual execution or brainstorm first.
3. Your human partner chose inline execution, or the `agent` tool is unavailable: use the executing-plans skill.
4. Otherwise: use this skill.

**vs. Executing Plans (inline):**
- Fresh subagent per task (no context pollution) instead of one context doing every task
- Review after each task (spec compliance + code quality) instead of only at the end
- Costs a fresh context per task and per review; inline costs one context plus one final reviewer
- Both run in this session, share the same plan workspace and ledger, and never pause between tasks

## The Process

1. **Setup:** (optional worktree), ledger check, read the plan, pre-flight review.
2. **Per task:**
   1. Dispatch an implementer subagent (`agent` tool, prompt from `skill` name: subagent-driven-development, file: implementer-prompt.md).
   2. The implementer cannot be questioned mid-run. It either implements, tests, commits, self-reviews and writes its report file (DONE), or ends with NEEDS_CONTEXT / BLOCKED and its questions: answer them and dispatch a fresh implementer with the answers added to the prompt.
   3. Read its short final message and the report file.
   4. Generate the review package and dispatch the task reviewer (`agent`, prompt from `skill` name: subagent-driven-development, file: task-reviewer-prompt.md).
   5. Spec compliant and quality approved? If not, run the fix loop (read it with `skill` name: subagent-driven-development, file: references/fix-loop.md, before every round).
   6. Append the completion line to the ledger, mark the `todo` item done.
3. More tasks remain? Back to 2.
4. **Final review and finish:** read it with `skill` name: subagent-driven-development, file: references/final-review.md.
5. Final review clean: leave this plan's workspace as it is (it stays in the project store, outside the repo), report to your human partner.

## Setup

An isolated git worktree is optional: only if the project uses git and your human partner agrees. If it does use git, never start implementation on a main/master branch without your human partner's explicit consent.

Conversation memory does not survive compaction. In real sessions,
controllers that lost their place have re-dispatched entire completed task
sequences — the single most expensive failure observed. Track progress in
a ledger file, not only in the `todo` list.

- Each plan owns a workspace: at skill start, create the directory
  `m365:plans/<plan-stem>.sdd/` (`<plan-stem>` = the plan file
  name without `.md`); the first `write_file` into it (e.g. the ledger)
  creates it. `run_command` cannot see `m365:` paths: use `write_file`,
  `read_file`, `edit_file` and `list_dir` for everything in the workspace.
  It is home to every artifact for THIS plan: ledger, briefs, reports,
  review packages. Another plan's directory is never yours to read or write.
- Check for this plan's ledger at `<workspace>/progress.md`. If one exists,
  read `references/resuming.md` (`skill`, name: subagent-driven-development, file: references/resuming.md) before anything
  else: it says whose ledger it is and where to resume.
- Create the ledger with its identity as the first line:
  `# SDD ledger — plan: <plan file path>`.
- The ledger is your recovery map: the commits it names exist in git (if the project uses it)
  even when your context no longer remembers creating them. After compaction,
  trust the ledger and `git log` over your own recollection.

Read the plan once, note its context and Global Constraints, and create a
`todo` item per task. If the plan names a Spec, read that too: the spec is the
authority the plan argues from, and conflicts inside the plan resolve
against it. A plan with no reachable spec gets a ledger note saying so —
rulings made without one are provisional.

Before dispatching Task 1, read `references/preflight.md` (`skill`, name: subagent-driven-development, file: references/preflight.md)
and run the conflict scan it describes. Its table and rulings go in the
ledger.

## Model Selection

Subagents use the same model chain as the main session (there is no per-subagent model choice). Spend your effort on prompt quality instead: give each subagent exactly one task, a brief with the exact values, and the interfaces it touches. Keep tasks small and well specified; a task that needs broad design judgment belongs in the plan, not in a subagent's guesswork.

**Turn count matters.** Each subagent turn re-reads its context, so prefer fewer, well-specified tasks and reviews scoped to the diff.

## The Task Loop

**Small same-shape work:** when the plan lists several small edits of the
same kind across files, read `references/batching.md` (`skill`, name: subagent-driven-development, file: references/batching.md)
before dispatching them.

Everything you paste into a dispatch prompt — and everything a subagent
prints back — stays resident in your context for the rest of the session
and is re-read on every later turn. Hand artifacts over as files.

**Waiting on subagents:** an `agent` call returns the subagent's final
answer when it finishes. Dispatch one subagent at a time and, while it
runs, you have nothing to do but wait for the result. If a call fails or
returns nothing, check the report file it was told to write before
dispatching again.

### 1. Dispatch the implementer

If the project uses git, record BASE (`run_command` `git rev-parse HEAD`) before dispatching — the review package
and fix-round diffs need it.

- **Task brief:** before dispatching an implementer, make the brief: read
  the plan with `read_file`, and write the task's full text (its section
  verbatim, plus the plan header's Goal and Global Constraints and the
  Interfaces of the tasks it consumes) to
  `<workspace>/task-<N>-brief.md` with `write_file`. Compose the dispatch so the
  brief stays the single source of
  requirements. Your dispatch should contain: (1) one line on where this
  task fits in the project; (2) the brief path, introduced as "read this
  first — it is your requirements, with the exact values to use verbatim";
  (3) interfaces and decisions from earlier tasks that the brief cannot
  know; (4) your resolution of any ambiguity you noticed in the brief;
  (5) the report-file path and report contract. Exact values (numbers,
  magic strings, signatures, test cases) appear only in the brief. Never
  make a subagent read the whole plan file.
- **Report file:** name the implementer's report file after the brief
  (brief `…/task-N-brief.md` → report `…/task-N-report.md`) and put it in
  the dispatch prompt. The implementer writes the full report there and
  returns only status, commits, a one-line test summary, and concerns.
- A dispatch prompt describes one task, not the session's history. Do not
  paste accumulated prior-task summaries ("state after Tasks 1-3") into
  later dispatches — a real session's dispatch hit 42k chars of which 99%
  was pasted history. A fresh subagent needs its task, the interfaces it
  touches, and the global constraints. Nothing else.
- The dispatch carries the no-subagents contract (it is in the
  implementer template): the implementer never dispatches subagents —
  not helpers, and never a reviewer. Review arrives from you, after the
  report. In real sessions, every reviewer a worker spawned duplicated
  the task review the controller dispatched anyway — a full extra
  review seat per task.
- If an earlier task parked a finding in the area this task touches, carry
  a pointer to that ledger entry in the dispatch.
- An `agent` call is one-shot: there is no resuming a subagent. Fix-loop
  rounds dispatch a fresh implementer with the brief, its earlier report
  and the findings to fix.
- Never dispatch multiple implementation subagents in parallel (conflicts).

Template: `skill` with name: subagent-driven-development, file: implementer-prompt.md. Fill its placeholders and pass it as the `[[CONTENT]]` of the `agent` call.

### 2. Handle the report

Implementer subagents report one of four statuses. Handle each appropriately:

**DONE:** Generate the review package (see "Review package" below; BASE is the commit you recorded before dispatching the implementer — never `HEAD~1`, which silently drops all but the last commit of a multi-commit task), then dispatch the task reviewer with the printed path.

**Any other status** (DONE_WITH_CONCERNS, NEEDS_CONTEXT, BLOCKED): read
`references/handling-reports.md` (`skill`, name: subagent-driven-development, file: references/handling-reports.md) and follow
it, every time you get one.

The `agent` call is one-shot: the implementer cannot ask a question and
wait for your answer. If it ends with NEEDS_CONTEXT (questions before or
during the work), answer them clearly and completely in a fresh dispatch of
the same task: the original prompt plus the answers, and point it at its
earlier report file for what was already done.

### 3. Review the task

Per-task reviews are task-scoped gates. The broad review happens once, at the
final whole-change review. Never skip the task review, and never accept a
report missing either verdict — spec compliance AND task quality are both
required. Implementer self-review never replaces the task review; both are
needed.

- **Review package:** hand the reviewer its diff as a file. With
  `run_command` (PowerShell 5.1) run `git log --oneline BASE..HEAD`,
  `git diff --stat BASE..HEAD` and `git diff -U10 BASE..HEAD` (their output
  comes back in the result; `run_command` cannot see `m365:` paths, so no
  `>` redirect into the workspace), then `write_file` that output as one
  uniquely named file `m365:plans/<plan-stem>.sdd/task-<N>-review.diff`
  holding the commit list, the stat summary and the full diff with context.
  Pass the reviewer the file path; it sees all three in one `read_file` call.
  Without git, write a list of the changed files and what changed with
  `write_file` instead. Unattended runs may refuse git: then describe the
  changed files and paste the relevant hunks into the review prompt instead.
  Use the BASE you recorded before dispatching the implementer —
  never `HEAD~1`, which silently truncates multi-commit tasks. Never
  dispatch a task reviewer without a diff file (or, if git was refused, the
  described changes).
- **Reviewer inputs:** the task reviewer gets three paths — the same brief
  file, the report file, and the review package — plus the global
  constraints that bind the task.
- The global-constraints block you hand the reviewer is its attention
  lens. Copy the binding requirements verbatim from the plan's Global
  Constraints section or the spec: exact values, exact formats, and the
  stated relationships between components ("same layout as X", "matches
  Y"). The reviewer's template already carries the process rules (YAGNI,
  test hygiene, review method) — the constraints block is for what THIS
  project's spec demands.
- Do not add open-ended directives like "check all uses" or "run race tests
  if useful" without a concrete, task-specific reason
- Do not ask a reviewer to re-run tests the implementer already ran on the
  same code — the implementer's report carries the test evidence
- Do not pre-judge findings for the reviewer — never instruct a reviewer to
  ignore or not flag a specific issue. If you believe a finding would be a
  false positive, let the reviewer raise it and adjudicate it in the review
  loop. If the prompt you are writing contains "do not flag," "don't treat X
  as a defect," "at most Minor," or "the plan chose" — stop: you are
  pre-judging, usually to spare yourself a review loop.
If the reviewer reports "⚠️ Cannot verify from diff" items, read
`references/cannot-verify.md` (`skill`, name: subagent-driven-development, file: references/cannot-verify.md) before you mark
the task complete.

Template: `skill` with name: subagent-driven-development, file: task-reviewer-prompt.md (pass the filled prompt as the `[[CONTENT]]` of an `agent` call).

### 4. The fix loop

The loop triggers when the review reports spec ❌, any Critical or Important
finding, or a ⚠️ item you confirmed as a real gap.

When it triggers, read `references/fix-loop.md` (`skill`, name: subagent-driven-development, file: references/fix-loop.md) and
follow it. Read it again before every round, even if you read it earlier in
this session: it holds the round cap, the breaker, and the ledger line each
round writes, and your memory of it does not survive compaction.

### 5. Complete the task

When the review comes back clean — or every open finding is parked with a
ruling at the cap — append the completion line to the ledger in the same
message as your other bookkeeping:

- `Task <N>: complete (commits <base7>..<head7>, review clean)`
- `Task <N>: complete (commits <base7>..<head7>, <K> parked)` after a
  tripped breaker

Then mark the `todo` item done and move on. Never move to the next task while
the review has open Critical/Important issues that are neither fixed nor
parked-with-ruling at the cap.

## Final Review

When every task is complete, read
`references/final-review.md` (`skill`, name: subagent-driven-development, file: references/final-review.md) and follow it. It
covers the whole-change review, its single fix wave, and how you finish.

## Common Rationalizations

| Excuse | Reality |
|--------|---------|
| "Close enough on spec compliance" | Reviewer found spec gaps = not done. Fix or hit the cap and adjudicate — those are the only exits. |
| "I'll fix it myself, dispatching is overhead" | Controller fixes pollute your context and skip review. Re-dispatch an implementer with the findings. |
| "One more round will converge" | Past the cap, rounds don't converge — the failure is structural. Adjudicate and route. |
| "The reviewer will just find something new anyway" | Scoped re-reviews verify fixes; they cannot wander. New findings on untouched code go to the ledger, not the loop. |
| "This finding is obviously wrong, I'll drop it" | You adjudicate only at the cap, and every ruling is a ledger entry. Silent discards are forbidden. |
| "The fix was small, skip the re-review" | Unreviewed fixes are how regressions land. Every round ends with a scoped re-review. |
| "Reviews slow the loop down" | The loop without reviews is just unverified churn. Reviews are the loop's brakes and steering. |
| "Ledger bookkeeping is overhead" | The ledger is what survives compaction. Controllers without one have re-dispatched entire completed task sequences. |
| "The implementer spawned its own reviewer — free extra assurance" | It's a duplicate seat reviewing the same diff; the task review is the gate. A worker-spawned reviewer is a defect to flag, not rigor. |
