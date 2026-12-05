# CLAUDE.md — PDF Editor

Desktop PDF editor (MVC + ToolManager, entry `main.py`). Authoritative Python/dependency pins live in `pyproject.toml` and `requirements.txt` (keep `PyMuPDF` single-minor pinned for byte-identical content streams).

## Layer rules & Conventions

Enforced by `import-linter`, ruff (`pyproject.toml`), CI greps (`.github/workflows/ci.yml`), and `test_scripts/test_repo_conventions.py` — never design across MVC boundaries (`View →(signals)→ Controller → Model → ToolManager`). Runtime invariants not caught by linters:

- Font sizes stay `float` (PyMuPDF returns floats; `int` truncates).
- Call `model.ensure_page_index_built(page_num)` before any text edit/search; structural ops mark pages `"stale"`.
- Continuous mode: `change_scale` rebuilds the whole scene, not one page.

## Commands (this machine)

- Tests, one file: `.venv\Scripts\python.exe -m pytest <file> -q --tb=short` (output to file, read tail; one pytest at a time).
- Tests, whole suite: `.venv\Scripts\python.exe scripts/run_suite.py` (never `pytest test_scripts/` in one process).
- Types & Lint: `.venv\Scripts\python.exe -m mypy model/ utils/` and `.venv\Scripts\python.exe -m ruff check .` (never `ruff format`).
- Code graph: `python .codegraph/query.py search|context|callers|callees|explore <symbol>`; re-index with `python .codegraph/indexer.py` after structural changes.
- Python over ~15 lines: write to a scratchpad `.py` and run that instead of long inline `-c` strings.

## Context loading

Grep first; read matched entries in `docs/PITFALLS.md` (via `docs/PITFALLS_INDEX.md`), `docs/ARCHITECTURE.md`, `TODOS.md`, and files over ~1,500 lines by offset/limit (≤300 lines; use `.codegraph/query.py` instead of `CODEINDEX.md`). Use Read/Grep tools rather than plain shell reads, and cap shell output. The PostToolUse hook already ruff-checks each edited `.py`; run `ruff check .` once at the end.

## Workflow

- PDF text appearance/fidelity work: read `.agents/skills/pdf-text-fidelity/SKILL.md` (visual consistency before/after real edit + save/reopen).
- Red-light first: write the failing test, show the failure, then implement. Assert state changes/side effects (empty input, page boundaries, bad types); mock I/O, never the PyMuPDF doc.
- Cross-session / structural plans: `plans/<name>.md` (`<=40`-line status block at top, running log below); on completion `git mv` to `plans/archive/` — never delete a plan.
- Review records `plans/<name>-review-rN.md` (`N >= 3`): include `Recurrence`. Two consecutive rounds on the same mechanism: stop patching instances, name the class, propose/run an outcome check; ask the owner only for U/R/S changes.
- Owner asks go through `scripts/owner_ask.py` (U/R/S; I/P → `plans/<feature>-decisions.md`; record answers via `owner_ask.py answer`). A slice is done when `plans/<feature>-acceptance.md` has evidence and writing slices have verification review. Rules: `plans/owner-load-reduction.md`.
- Done means, in the same commit: ruff clean, no test regressions, new tests, `docs/ARCHITECTURE.md` updated on structure/API moves, `docs/PITFALLS.md` + `build_pitfalls_index.py` on new gotchas, `TODOS.md` current.
- Commit/push/merge/PR only when asked. Never add machine-specific data to tracked files.

## Delegation

- `implementer` (Sonnet; decided-design implementation, red-light first), `log-reader` (Haiku; test output and logs), `deep-reasoner` (read-only analysis), `fast-worker` (mechanical steps with no authoring), `plan-code-reviewer` (diff-vs-plan verdict); the project `Explore`/`Plan` definitions pin the built-ins to Haiku/Opus. Their rules live in `.claude/agents/`.
- Once a design is decided, implementation goes to `implementer`; the main model keeps design, judgment and acceptance. Exceptions the main model does directly: text-commit fidelity work and edits of one or two files.
- Standing authorization, no per-session request needed: wide reading (code across more than ~5 files, or test output/logs over ~200 lines) → `Explore`/`log-reader` (Haiku); a diff touching more than 3 files → `plan-code-reviewer` (Opus) before reporting done; root cause or design trade-offs → `deep-reasoner` (Opus). Small lookups stay in the main thread. Multi-agent Workflows still need the owner's words.
- When a subagent's result fails: first have it verify its own work with a test or script, then raise effort one level, and only then move up one model at a lower effort.
- High-stakes decisions: task deep-reasoner and an independent peer (Codex `/codex:rescue --background` where the Codex plugin is installed) separately, then synthesize.
- Spawn prompts name the file:line ranges to read and the acceptance criteria. No RULES preamble: CLAUDE.md reaches every subagent and the hooks enforce the test-command, kill and shell-edit rules there; restate only what is specific to the task.
- Effort: a level the owner states wins. Otherwise leave `effort` off Agent spawns where the user-level Jev hook is installed: it picks one per task (medium start, raised on a phase change or two failures in a row). Workflow `agent()` calls still name one.
- Workflows: size to the task (`workflowSizeGuideline` small = under 5 agents; ultracode only for audits and reviews); every `agent()` names `model` and `effort`; Fable never inside `agent()` (outside workflows `model_route_guard` allows one Fable subagent at a time), readers Haiku/Sonnet, judges Opus; on the first `null` result (rate limit, kill) stop dispatching and return the partial result with a done-map, never relaunch finished agents.
- Every hook registered in `.claude/settings.json` (scripts in `scripts/hooks/`, described in `docs/ARCHITECTURE.md` 7.4) is a rule: a deny is the rule, not an obstacle to route around.

## Compact instructions

When compacting, keep the user's most recent instructions verbatim, the current state and next step, open decisions, and the paths of plan and record files. Drop tool output; it can be re-read from those files.
