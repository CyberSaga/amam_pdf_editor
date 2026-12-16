# AGENTS.md — PDF Editor (Codex)

Codex rulebook; CLAUDE.md remains the rulebook for Claude. Precedence: the owner's latest message, then this file, then plans. Desktop PDF editor (Python, PySide6, PyMuPDF `fitz`), MVC + ToolManager (`main.py`).

## Commands & Hooks (`.codex/hooks.json` → `scripts/hooks/codex_hook.py`)

- Tests, one file: `.venv\Scripts\python.exe -m pytest <file> -q --tb=short *> $env:TEMP\<name>.txt`, read tail (one pytest at a time).
- Tests, whole suite: `.venv\Scripts\python.exe scripts/run_suite.py` (never single-process `pytest test_scripts/`).
- Lint & Types: `.venv\Scripts\python.exe -m ruff check .` (never `ruff format`) and `.venv\Scripts\python.exe -m mypy model/ utils/`.

## Core Invariants

- Layering: `View -> (signals) -> Controller -> Model -> ToolManager` (View never imports Model/Controller; Model never imports Qt).
- Font sizes stay `float`; call `model.ensure_page_index_built(page_num)` before text edit/search; continuous `change_scale` rebuilds the whole scene.
- PDF text fidelity / jump work: read `.agents/skills/pdf-text-fidelity/SKILL.md`.
- Commit/push/merge/PR only when explicitly asked; never add machine-specific data to tracked files; no process kills (`taskkill`/`Stop-Process`/`pkill`/`kill`).

## Codex roles (`.codex/agents/*.toml`)

| role | model / effort | use for |
|---|---|---|
| `reader` | gpt-6.1-terra / medium | read-only exploration, findings as `file:line` |
| `fast-worker` | gpt-6-luna / low | fully specified mechanical edits only |
| `deep-reasoner` | gpt-6.1-sol / xhigh | read-only root cause, design trade-offs |
| `plan-code-reviewer` | gpt-6.1-sol / high | diff-vs-plan verdict before done |

## Editing existing files

- Change an existing file with targeted edits (replace the lines you mean to change); never rewrite a whole existing file.
- Keep the file's line endings: tracked text files in this repo use CRLF. A new line you add uses the same ending as its neighbours.
- Before the final report, check every file you changed for mixed line endings and fix any you introduced.

## Reviewing code

- For every claim the code or design makes about sharing, ownership, budgets or lifetimes (a buffer counted once, a handle released, a flag reset), list every object or call site that holds the thing and check each one; do not mark the claim correct from the one place that states it.
- Read each new test for what it actually exercises: name the function it patches or calls and say whether the behaviour under test is reached, or whether the test is vacuous.
- Check the opposite direction as well as the one the code is written for: undo and redo, open and close, arm and disarm.
- Before the final report, re-read the Claims Verified Correct list and, for each entry, name the caller or holder you traced.
