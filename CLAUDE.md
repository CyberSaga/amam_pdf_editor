# CLAUDE.md — PDF Editor

Desktop PDF editor: Python 3.11+, PySide6 ≥ 6.4, PyMuPDF `>=1.27,<1.28` (`fitz`; single-minor pin — the text-commit engine needs byte-identical content streams across dev/CI). MVC + ToolManager; entry `main.py`.

## Layer rules (the four import-linter contracts + the threading and utils-QtWidgets greps are CI-blocking; the rest is convention)

View →(signals)→ Controller → Model → ToolManager

- View never calls Model; Controller is the only View↔Model coordinator; Model never imports Qt.
- ToolManager: annotation/watermark/search/OCR extensions only. `main.py` is the only place all layers meet.
- Background work: QThread + Signals only. A `threading.Thread` grep over `view/` and `controller/` blocks CI.
- Never design across these boundaries. `view-no-model` has a small DTO `ignore_imports` allowlist in pyproject.toml.
- `utils/` may import QtCore/QtNetwork but not QtWidgets (CI grep).

## Conventions the linters cannot catch (ruff selects only E4/E7/E9/F)

- `snake_case` functions, `PascalCase` classes; every module starts with `from __future__ import annotations` and uses `list`/`dict`/`X | None`, not `typing.List`/`Optional`. Every package dir has `__init__.py`.
- Font sizes stay `float` (PyMuPDF returns floats; `int` truncates).
- `logging.getLogger(__name__)` per module; `logging.basicConfig` only in `main.py`.
- Call `model.ensure_page_index_built(page_num)` before any text edit/search; structural ops mark pages `"stale"`.
- `PDFController.__init__()` stays cheap; all signal wiring goes in `activate()`.
- Continuous mode: `change_scale` rebuilds the whole scene, not one page.

## Commands (this machine)

- Tests, one file: `.venv\Scripts\python.exe -m pytest <file>` — never bare `pytest` (system Python has a different PyMuPDF and masks runtime-only bugs). One pytest at a time; a concurrent pytest aborts Qt tests. Sole exception: `run_suite.py` itself, which runs the pure job beside the serial Qt lane by default (never two Qt processes; `--no-parallel-lanes` opts out).
- Tests, whole suite: `.venv\Scripts\python.exe scripts/run_suite.py` is the only sanctioned whole-suite command (CI runs it with `-m "not local_only and not needs_fixtures"`; only the Windows leg blocks). It runs each Qt test file in its own interpreter under an external supervisor that kills a stalled job (no test started or finished for 10 min, or 60 min per job: one Qt file each, the whole pure lane as one job), names the hung test in the junit, reruns the file with it deselected, and exits 1 on any failed/hung/crashed test. Never run `pytest test_scripts/` in one process: a hang there cannot be ended from inside the process (PITFALLS "In-process watchdog exit deadlocks").
- Types: `.venv\Scripts\python.exe -m mypy model/ utils/` — same command as CI; the venv is for version parity with `constraints-ci.txt`.
- Lint: `ruff check .` must be fully clean — the whole tree (tests and scripts included) is at zero and CI's lint job blocks on it. The repo is not `ruff format`-clean; do not run it.
- Code graph: `python .codegraph/query.py search|context|callers|callees|explore <symbol>`; re-index with `python .codegraph/indexer.py` after structural changes (no `--help`; any invocation rewrites `graph.db`).
- Python over ~15 lines: Write it to a scratchpad `.py` and run that, not a heredoc or `python -c` (long quoted bodies break the shell parser).

## Context loading

Grep first. `docs/PITFALLS.md`, `docs/ARCHITECTURE.md`, `TODOS.md` and `.codegraph/CODEINDEX.md` (use `query.py` instead) are large: use `docs/PITFALLS_INDEX.md` (regen `python scripts/build_pitfalls_index.py`) or `rg "^## "`, then read matched entries by offset.

- Source files over ~1,500 lines are never read whole (the largest: `view/pdf_view.py`, `model/pdf_model.py`, `controller/pdf_controller.py`, `model/pdf_text_edit.py`, `scripts/evidence_bundle.py`, `view/text_editing.py`, `scripts/evidence_rederive.py`, `model/text_commit/plan.py`, `model/pdf_object_ops.py`, `model/text_commit/verify.py`, `model/text_commit/inspect.py`; the list is not exhaustive): locate with `query.py context <symbol>` or Grep, then Read with offset/limit (≤300 lines). Don't re-read a range already in context.
- Search and read with the Grep/Read tools, not `grep`/`sed`/`cat` through the shell: a hook denies plain shell reads of tracked files, and a shell read does not count as a Read for Edit. Shell output lands in context unfiltered, so cap it by lines and characters (`| cut -c1-300 | head -60`; TODOS/PITFALLS lines run to ~1.5k chars).
- Agents: pytest with `-q --tb=short`, output to a file, read its tail. The PostToolUse hook already ruff-checks each edited `.py`; run `ruff check .` once at the end, not after every edit.

## Workflow

- For this project's PDF text appearance bugs, fidelity edits, related tests/plans or completion reviews, read [pdf-text-fidelity](.agents/skills/pdf-text-fidelity/SKILL.md). Codex and Claude use this same project skill; load its references only for the selected workflow. Its acceptance standard is visual consistency before/after a real edit, including save/reopen.

- Red-light first: write the test, run it, show the failure, then implement. A test that passes before the implementation exists is invalid.
- Tests assert state changes and side effects, including empty input, page boundaries, bad types. Mock I/O, not the PyMuPDF document.
- Work that spans sessions, is handed to another agent or Codex, or moves structure/public API gets `plans/<name>.md` (goal, modules, steps, decisions, dead ends), updated as you go; keep a current-state and next-step block of at most 40 lines at the top and the running log below it. On completion `git mv` it to `plans/archive/` — never delete a plan.
- Review records `plans/<name>-review-rN.md` carry a `Recurrence` section (the `Write` hook enforces it from round 3; `test_review_recurrence_guard.py` re-checks every record on disk from round 17, whichever tool wrote it). Two consecutive rounds on the same mechanism: do not write the next revision; name the class, propose a check on the outcome instead of a longer list of causes, measure unknowns that are facts about a library rather than design questions, and run that check as the next step; ask the owner only when it changes U, R or S. Reviewer prompts ask "is this finding another instance of a class from an earlier round, and what single check would close the class?".
- Owner asks go through `scripts/owner_ask.py` only (U user-visible, R file/data risk, S scope/time/cost; I/P go to `plans/<feature>-decisions.md`; the Stop hook `owner_ask_guard.py` checks; when the owner answers, record it with `owner_ask.py answer <ID> --text ...` before acting). A slice is done when `plans/<feature>-acceptance.md` (template `plans/templates/`) has its evidence and, for writing slices, the verification review has run. Rules: `plans/owner-load-reduction.md` §3.
- Done means, in the same commit: ruff clean, no test regressions, new tests for the change, `docs/ARCHITECTURE.md` updated when structure or public API moved, a `docs/PITFALLS.md` entry (Area/Symptom/Cause/Fix/File) + index regen for new gotchas, `TODOS.md` current.
- Never add machine-specific data (`C:\Users\<name>\…`, home paths, hostnames, MAC addresses) to any tracked file — the blocking CI `device-guard` job and the local pre-commit hook (`scripts/hooks/pre_commit_device_guard.py`, installed by `scripts/hooks/install_git_hooks.py` together with the pre-push gates) reject added lines that match.
- Commit only when asked. Never push, merge, or open a PR unprompted.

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

Legacy section refs in code/docs: §2 = Layer rules, §3.1 = Commands, §4 = Context loading, §5.x/§6/§7/§8 = Workflow, §10 = Commands (code graph), §11 = Delegation.
