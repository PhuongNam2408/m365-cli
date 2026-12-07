# Final Review and Finish

Part of subagent-driven-development. Every task in the plan is
complete.

The final whole-change review gets a package too: write one for
MERGE_BASE..HEAD (MERGE_BASE = the commit the work started from, e.g.
`git merge-base main HEAD`; the recipe is in SKILL.md's "Review package")
and include its path in the final review dispatch, so the final reviewer reads
one file instead of re-deriving the diff with git commands. Dispatch it
with the `agent` tool, using the requesting-code-review skill's
code-reviewer.md (`skill`, name: requesting-code-review, file: code-reviewer.md). Point it at
the ledger's deferred-minor and parked lines so it can triage which must be
fixed before merge.

If the final whole-change review returns findings, dispatch ONE fix subagent
with the complete findings list — not one fixer per finding.
Per-finding fixers each rebuild context and re-run suites; a real
session's final-review fix wave cost more than all its tasks combined.
Then run exactly one scoped re-review of the fix wave
(a review package over the fix range FIX_BASE..HEAD, and
`re-review-prompt.md`: `skill`, name: subagent-driven-development, file: re-review-prompt.md).
Adjudicate any residual findings as in the fix loop's breaker
(`skill`, name: subagent-driven-development, file: references/fix-loop.md): park with rulings, or rule on the load-bearing
ones and ledger what you decided. Only the four things that stop a running
plan (top of SKILL.md) stop you here. There is no second fix wave —
residual load-bearing findings surface to your human partner in your final message.

### Finish

Before you delete anything, collect every ledger line containing `Ruling:` —
preflight rulings, parked findings, breaker adjudications, all of them — into
your final message under "Rulings I made", in the order you made them, each
with what it costs if wrong. The list is exhaustive: if the ledger holds a
ruling, the list holds it. That list is the only place the decisions you
took on your human partner's behalf reach them — they read it and rework
whatever you got wrong. A ruling that dies with the workspace was a decision
made in secret.

When the final whole-change review is clean and its fixes are merged,
leave this plan's workspace as it is: it stays in the project store (outside the repo), cannot be deleted
through `m365:`, and can be ignored — the git history, if any, is the record. Sibling directories belong
to other plans; leave them alone.

Then report to your human partner.
