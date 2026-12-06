---
name: using-skills
description: Use when starting any conversation - establishes how to find and use skills, requiring skill invocation before ANY response including clarifying questions
---

## Dùng trong copilot-cli

- Skill này là "luật chung": trước khi trả lời hoặc hành động, kiểm tra danh sách KỸ NĂNG trong system prompt và đọc skill phù hợp bằng tool `skill` (name, tùy chọn file/start).
- Danh sách việc cần làm của skill → tool `todo`; giao việc cho subagent → tool `agent` (description + [[CONTENT]]).
- Quy ước của dự án (thay cho CLAUDE.md/AGENTS.md) nằm trong `copilot_memory/MEMORY.md`; spec ở `copilot_memory/specs/`, plan ở `copilot_memory/plans/`.
- Không chạy được file nằm trong thư mục skill; chỉ đọc chúng bằng `skill` với `file:`.
- Nếu bạn là subagent được giao một việc cụ thể thì bỏ qua skill này.
- Yêu cầu trực tiếp của người dùng luôn được ưu tiên hơn skill.

<SUBAGENT-STOP>
If you were dispatched as a subagent to execute a specific task, ignore this skill.
</SUBAGENT-STOP>

<EXTREMELY-IMPORTANT>
If you think there is even a 1% chance a skill might apply to what you are doing, you ABSOLUTELY MUST invoke the skill.

IF A SKILL APPLIES TO YOUR TASK, YOU DO NOT HAVE A CHOICE. YOU MUST USE IT.

This is not negotiable. You cannot rationalize your way out of this.
</EXTREMELY-IMPORTANT>

## The Rule

**Invoke relevant or requested skills BEFORE any response or action** — including clarifying questions, exploring the codebase, or checking files. If it turns out wrong for the situation, you don't have to use it.

**Before writing a plan or any code:** if you haven't already brainstormed, invoke the brainstorming skill first.

Then announce "Using [skill] to [purpose]" and follow the skill exactly. If it has a checklist, create a `todo` item per checklist item.

## Skill Priority

When multiple skills apply, process skills come first — they set the approach, then implementation skills (frontend-design, etc.) carry it out. Brainstorming and systematic-debugging are the most common process skills, but the rule holds for any of them.

- "Let's build X" → brainstorming first, then implementation skills.
- "Fix this bug" → systematic-debugging first, then domain skills.

## Red Flags

These thoughts mean STOP—you're rationalizing:

| Thought | Reality |
|---------|---------|
| "This is just a simple question" | Questions are tasks. Check for skills. |
| "I need more context first" | Skill check comes BEFORE clarifying questions. |
| "Let me explore the codebase first" | Skills tell you HOW to explore. Check first. |
| "I can check git/files quickly" | Files lack conversation context. Check for skills. |
| "Let me gather information first" | Skills tell you HOW to gather information. |
| "This doesn't need a formal skill" | If a skill exists, use it. |
| "I remember this skill" | Skills evolve. Read current version. |
| "This doesn't count as a task" | Action = task. Check for skills. |
| "The skill is overkill" | Simple things become complex. Use it. |
| "I'll just do this one thing first" | Check BEFORE doing anything. |
| "This feels productive" | Undisciplined action wastes time. Skills prevent this. |
| "I know what that means" | Knowing the concept ≠ using the skill. Invoke it. |

## Platform Adaptation

Skills were written for other agent harnesses. In copilot-cli, read their tool names like this:

| Skill text says | In copilot-cli use |
|---|---|
| "invoke a skill" | the `skill` tool (`name`, optional `file`, `start`) |
| a task list / checklist items | the `todo` tool (`add`, `start`, `done`, `block`, `update`, `list`, `clear`) |
| "dispatch a subagent" | the `agent` tool (`description` + a `[[CONTENT]]` prompt); one level only, no nesting; it returns the subagent's final answer |
| Read / Write / Edit | `read_file`, `write_file`, `edit_file` |
| Bash / shell | `run_command` (Windows PowerShell 5.1: no `&&` or `||`) |
| CLAUDE.md / AGENTS.md / GEMINI.md | `copilot_memory/MEMORY.md` (write with `remember`) |
| specs and plans | `copilot_memory/specs/` and `copilot_memory/plans/` |

You cannot execute files that live inside a skill folder. If a skill mentions a helper script, do what the script did with `run_command` and `read_file`.

## User Instructions

User instructions (copilot_memory/MEMORY.md, direct requests) take precedence over skills, which in turn override default behavior. Only skip skill workflows or instructions when your human partner has explicitly told you to.
