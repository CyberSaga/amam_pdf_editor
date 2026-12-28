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

## Completeness (read before you report)

- When a fix adds or widens a match (a regex, a message or substring test, a list of exception types, an allow-list), do not stop at the example in front of you. List the sibling variants the same source can produce (the wording in the library or its docs, the other messages in the finding, the neighbouring tests) and add one test case per variant, red first.
- Your final report has a line "Variants not covered:" naming every sibling you did not handle or could not check, or "none" with the evidence for it.
- "Verified" means a named test file ran and passed in this session. A lint or type check passing is not verification of behaviour; say which checks ran.
