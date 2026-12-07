# <slice> hand-off report (delegated implementer: agy, claude -p, Codex)

<!-- The implementer fills this in as its final report; the orchestrator rejects a report with a blank row.
     Keep it to facts with evidence; no question to the owner here (plans/owner-load-reduction.md §3.2). -->

## Review
- Reviewer: <slice review = Carbon, `agy -p --model gemini-4-carbon-high --mode plan`; name another only if the
  owner said so in this hand-off> -- model ID as reported by the tool: <...>
- Findings: must-fix <n> (all fixed: commit), nits <n>. A finding in the plan-code-reviewer "Severity floor" class
  (unbounded loop/retry, swallowed or unlogged failure, silent skip/downgrade) is must-fix even if the reviewer
  called it a nit.

## Suite on the FINAL tree
- `git rev-parse HEAD^{tree}`: <...>; `python scripts/suite_stamp.py check HEAD` output: <...>
- A commit after the suite run means the stamp is gone: rerun the lane(s) (`--lane qt` / `--lane pure` add up on the
  same tree), never report the earlier tree's numbers as the final ones.

## Content dropped in a merge or rewrite
| Dropped (file, section) | Where it lives now (file:section, or "discarded: <why>") |
|---|---|
| ... | ... |
A row with no destination blocks "done".

## Checks not run
| Check | Why not | Blocks merge? (yes / no, with reason) |
|---|---|---|
| ... | ... | ... |
