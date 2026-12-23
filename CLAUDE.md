# CLAUDE.md — PDF Editor

Desktop PDF editor (Python, PySide6, PyMuPDF `fitz`), MVC + ToolManager (`main.py`).

## Commands

- Tests, one file: `.venv\Scripts\python.exe -m pytest <file> -q --tb=short` (output to file, read tail; one pytest at a time).
- Tests, whole suite: `.venv\Scripts\python.exe scripts/run_suite.py` (never single-process `pytest test_scripts/`; its own children, the pure job plus up to `--qt-workers` Qt files, are the only parallel pytest); it deselects `needs_fixtures` unless a trigger path changed or a day passed, and such a run records no suite stamp: `--full` before a push to main.
- Lint & Types: `.venv\Scripts\python.exe -m ruff check .` (never `ruff format`) and `.venv\Scripts\python.exe -m mypy model/ utils/`.

## Core Invariants

- Layering: `View -> (signals) -> Controller -> Model -> ToolManager` (View never imports Model/Controller; Model never imports Qt).
- Font sizes stay `float`; call `model.ensure_page_index_built(page_num)` before text edit/search; continuous `change_scale` rebuilds the whole scene.
- PDF text fidelity / jump work: read `.agents/skills/pdf-text-fidelity/SKILL.md`.
- Commit/push/merge/PR only when explicitly asked; never add machine-specific data to tracked files.

## Workflow & Autonomy

- Authorized goals (`開工...`, `完成...`): execute all ungated plan steps (`0..N`), measurements, and reviews end-to-end without stopping after Step 0 or between steps to ask whether to commit.
- No idle promises: ending a turn with no live background command, subagent, or `ScheduleWakeup`/`CronCreate` freezes execution; never state "接下來我做…" and stop without dispatching that tool call in the same turn.
- Owner asks go strictly through `scripts/owner_ask.py` (U/R/S only; decide I/P yourself and log in `plans/<feature>-decisions.md`; record answers via `owner_ask.py answer`). While an `OA-*` item awaits reply, keep executing all non-dependent work.
- Worktree & suite stamp hygiene: before `scripts/run_suite.py` in a worktree, verify `.venv` and `test_files/` are present/linked; never edit or commit tracked files in that worktree while `run_suite.py` is running (invalidates `suite_stamp`).
- Rate-limit / quota recovery: compare `resets_at` (from the error or `~/.claude/statusline_state/`) against current local time; if already past reset, resume the stopped subagent via `SendMessage` immediately; if before reset, arm a one-shot `CronCreate` (`recurring: false`, date included) for `resets_at + 2 min` before idling, not `ScheduleWakeup` (it is for `/loop` and clamps to one hour).

## Delegation & Context

- Consult `advisor` (`opus`) before filing architectural or U/R/S recommendations.
- Delegate a piece when it is separable and big enough to repay a sub-agent's start-up reading: a decided-design slice spanning several files to `implementer` (`opus`, `high`), >5-file sweeps or >200-line logs to `Explore`/`log-reader` (`haiku`). Do a few reads, a handful of edits or a small fix round yourself. Diffs >3 files go to `plan-code-reviewer` (`opus`, `high`).
- Grep first; read files >1,500 lines and `TODOS.md`/`docs/PITFALLS.md`/`docs/ARCHITECTURE.md` via `Read` with `offset`/`limit` (<=300 lines), never plain shell reads or in-place shell edits on tracked files.

## Compact Instructions

- When compacting, preserve verbatim: the owner's latest goal and stop/continue constraints, the step queue (`done / running / next / blocked`), open `OA-*` IDs, and active worktree + branch paths.
