# CLAUDE.md — PDF Editor

Desktop PDF editor (Python, PySide6, PyMuPDF `fitz`), MVC + ToolManager (`main.py`).

## Commands

- Tests, one file: `.venv\Scripts\python.exe -m pytest <file> -q --tb=short` (one pytest at a time).
- Tests, whole suite: `.venv\Scripts\python.exe scripts/run_suite.py` (never single-process `pytest test_scripts/`; its own children, the pure job plus up to `--qt-workers` Qt files, are the only parallel pytest); it deselects `needs_fixtures` unless a trigger path changed or a day passed, and such a run records no suite stamp: `--full` before a push to main.
- Lint & Types: `.venv\Scripts\python.exe -m ruff check .` (never `ruff format`) and `.venv\Scripts\python.exe -m mypy model/ utils/`.

## Core Invariants

- Layering: `View -> (signals) -> Controller -> Model -> ToolManager` (View never imports Model/Controller; Model never imports Qt).
- Font sizes stay `float`; call `model.ensure_page_index_built(page_num)` before text edit/search; continuous `change_scale` rebuilds the whole scene.
- PDF text fidelity / jump work: read `.agents/skills/pdf-text-fidelity/SKILL.md`.
- Commit/push/merge/PR only when explicitly asked; never add machine-specific data to tracked files.
