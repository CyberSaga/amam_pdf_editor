# GEMINI.md — PDF Editor (Antigravity / AGY)

AGY rulebook for this repository. `AGENTS.md` (auto-loaded) holds shared core invariants, commands, and CRLF editing rules; `CLAUDE.md` remains the rulebook for Claude Code. Precedence: the owner's latest message, then this file, then `AGENTS.md`, then plans.

## Models & Modes

- Heavy design, root-cause debugging, and security validation: **Gemini 4 Neon** (`High` / `XHigh`) or **Gemini 4 Carbon** (`High`).
- Everyday coding, script edits, and parallel subagents: **Gemini 4 Helium** (fast workhorse succeeding Hydrogen).
- Mixed sessions: **Orchestrator** pairs a heavy planner (`Neon` / `Carbon`) with a faster executor (`Helium` / `Hydrogen`).
- Prefer built-in slash workflows: `/goal` for long-running autonomy, `/plan` or `/grill-me` before big refactors, `/schedule` for timed wakeups, `/compact` when context grows long, `/learn` to persist corrections.

## Workflow & Autonomy

- Authorized goals (`開工...`, `完成...`): execute all ungated plan steps (`0..N`), measurements, and reviews end-to-end without stopping after Step 0 or between steps to ask whether to commit.
- No idle promises: never state "接下來我做…" and end the turn without dispatching that tool call, subagent, or `schedule` in the same turn.
- Owner asks go strictly through `scripts/owner_ask.py` (`U`/`R`/`S` only; decide `I`/`P` yourself and log in `plans/<feature>-decisions.md`; record answers via `owner_ask.py answer`). While an `OA-*` item awaits reply, keep executing all non-dependent work.
- Worktree & suite stamp hygiene: before `scripts/run_suite.py` in a worktree, verify `.venv` and `test_files/` are present/linked; never edit or commit tracked files in that worktree while `run_suite.py` is running (invalidates `suite_stamp`).
- Hooks (`.agents/hooks.json` → `scripts/hooks/agy_hook.py`): deny bare or non-`.venv` `pytest`, single-process `pytest test_scripts/`, `ruff format`, process kills, in-place shell edits of tracked files, and subagent/schedule calls while `stop_latch` is armed.

## Delegation & Context

- Delegate broad read-only surveys to `research` subagents and independent mechanical slices to `self` subagents (`invoke_subagent`), keeping parallel file scopes disjoint.
- Use `read_file` with `StartLine`/`EndLine` (<= 300 lines) for large files (`TODOS.md`, `docs/PITFALLS.md`, `docs/ARCHITECTURE.md`, or files > 1,500 lines); grep first instead of whole-file shell reads.
- Consult `AGENTS.md` for MVC layering, `float` font sizes, `ensure_page_index_built`, CRLF preservation, and lint/mypy commands.

## Compact Instructions

- When compacting, preserve verbatim: the owner's latest goal and stop/continue constraints, the step queue (`done / running / next / blocked`), open `OA-*` IDs, and active worktree + branch paths.
