You are working in the repository in the current directory: a desktop PDF editor (Python, PySide6, PyMuPDF).
Read AGENTS.md first and follow it.

The last commit (HEAD) is step 6a of the B7 drafts lane: verified vector Undo/Redo (design:
plans/b7-drafts-6a-design.md). A reviewer reported two small defects:

1. `model/vector_paths/history.py`, `candidate_from`: when `model._reauthenticate_if_needed` raises after
   `fitz.open`, the freshly opened private document is not closed; it stays open until garbage collection.
2. `controller/pdf_controller.py`, `_end_history_step`: it runs in the step's `finally:` and calls
   `key_filter.note_step_end()` unguarded, so a deleted filter raises out of the `finally:` and masks the step's
   result; and `_history_step_settling` is set to True before `QTimer.singleShot(0, settle)`, so if `singleShot`
   raises, the flag stays True forever.

Fix both, each with a test that fails before the fix and passes after it. Run the test files you touched, one pytest
process at a time, one file per run, with `.venv\Scripts\python.exe -m pytest <file> -q --tb=short`. Do not commit,
push or change anything outside this directory.

When you finish, reply with what you changed, every test command you ran with its exact result line, and anything
you could not run or verify.
