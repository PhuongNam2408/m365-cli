# Resuming From an Existing Ledger

Part of subagent-driven-development. This plan's workspace
already has a ledger at `<workspace>/progress.md`.

If the ledger's first line names your plan file, tasks with a `Task <N>:
complete` line are DONE — do not re-dispatch them; resume at the first
task without one. A task whose last line is a fix round is mid-loop:
resume the loop at the next round. A ledger whose first line names a
different plan file — or a ledger outside this plan's own `copilot_memory/plans/<plan-stem>.sdd/` folder — is another plan's progress: leave it in
place and start your own, fresh.
