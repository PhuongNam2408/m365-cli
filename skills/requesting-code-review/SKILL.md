---
name: requesting-code-review
description: Use when completing tasks, implementing major features, or before merging to verify work meets requirements
---

## Dùng trong copilot-cli

- Để nhờ review: gọi tool `agent` (description ngắn + prompt trong `[[CONTENT]]`); subagent chạy ở tab Copilot mới, cùng workspace, không lồng được, và trả về câu trả lời cuối cùng.
- Đọc mẫu prompt bằng `skill` (name: requesting-code-review, file: code-reviewer.md) rồi điền các placeholder.
- Nếu dự án dùng git: lấy BASE/HEAD bằng `run_command` (PowerShell 5.1, không dùng `&&`/`||`). Không dùng git thì mô tả danh sách file đã đổi.
- Việc cần sửa sau review ghi vào `todo`; spec/plan nằm ở `copilot_memory/specs|plans`.
- Subagent dùng cùng chuỗi model với phiên chính.

# Requesting Code Review

Dispatch a code reviewer subagent (the `agent` tool) to catch issues before they cascade. The reviewer gets precisely crafted context for evaluation — never your session's history.

**Core principle:** Review early, review often.

## When to Request Review

**Mandatory:**
- After each task in subagent-driven-development
- After completing major feature
- Before merge to main

**Optional but valuable:**
- When stuck (fresh perspective)
- Before refactoring (baseline check)
- After fixing complex bug

## How to Request

**1. Get git SHAs** (only if the project uses git; otherwise describe the changed files instead and let the reviewer read them):
```powershell
$BASE_SHA = git rev-parse HEAD~1   # or: git merge-base origin/main HEAD
$HEAD_SHA = git rev-parse HEAD
```

**2. Dispatch code reviewer subagent:**

Call the `agent` tool (a short `description` plus the filled template as the `[[CONTENT]]` prompt). Read the template with `skill` (name: requesting-code-review, file: code-reviewer.md) and fill its placeholders. The subagent uses the same model chain as the main session.

**Placeholders:**
- `{DESCRIPTION}` - Brief summary of what you built
- `{PLAN_OR_REQUIREMENTS}` - What it should do
- `{BASE_SHA}` - Starting commit
- `{HEAD_SHA}` - Ending commit

**3. Act on feedback:**
- Fix Critical issues immediately
- Fix Important issues before proceeding
- Note Minor issues for later
- Push back if reviewer is wrong (with reasoning)

## Example

```
[Just completed Task 2: Add verification function]

You: Let me request code review before proceeding.

$BASE_SHA = (git log --oneline | Select-String "Task 1" | Select-Object -First 1).ToString().Split(' ')[0]
$HEAD_SHA = git rev-parse HEAD

[Call the agent tool with the filled template from `skill` name: requesting-code-review, file: code-reviewer.md]
  DESCRIPTION: Added verifyIndex() and repairIndex() with 4 issue types
  PLAN_OR_REQUIREMENTS: Task 2 from copilot_memory/plans/deployment-plan.md
  BASE_SHA: a7981ec
  HEAD_SHA: 3df7661

[Subagent returns]:
  Strengths: Clean architecture, real tests
  Issues:
    Important: Missing progress indicators
    Minor: Magic number (100) for reporting interval
  Assessment: Ready to proceed

You: [Fix progress indicators]
[Continue to Task 3]
```

## Common Rationalizations

| Excuse | Reality |
|--------|---------|
| "I'll just review the diff myself instead of dispatching a reviewer" | You're the coordinator — reviewing the diff inline burns the context window you need to keep driving the work. Dispatch a reviewer subagent: the diff and the evaluation live in its context, and only the findings come back to you. |
| "The reviewer needs my whole session history to understand the change" | Hand it precisely crafted context, never your session's history. That keeps the reviewer on the work product, not your thought process. |

## Red Flags

**Never:**
- Skip review because "it's simple"
- Ignore Critical issues
- Proceed with unfixed Important issues
- Argue with valid technical feedback

**If reviewer wrong:**
- Push back with technical reasoning
- Show code/tests that prove it works
- Request clarification

See template: `skill` with name: requesting-code-review, file: code-reviewer.md
