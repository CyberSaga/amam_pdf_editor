# Protocol (frozen 2026-11-11, before the second model runs)

## Tasks
Real fixes from commit 4e7776ae, start state its parent b214fa57. T1 XMP leak after a metadata edit (1 layer), T2 a detached tab carries the watermark list (3 layers), T3 a closing primary stops serving hand-offs (2 files). Excluded: print/export level change (its guard was green before the fix), U2 (test tied to a private method). Held-out tests use only names that existed at the parent (T3 needs only `main.run`, `try_become_server`, `app._pdf_owned_shutdown`).

## Brief ladder (same for every model and harness arm)
L1: the TODO item verbatim plus the instruction to follow the project rulebook. L2: L1 plus files, symbols, expected behaviour, acceptance commands. Report the lowest level that passes. An identical environment note precedes both (Linux, which python to use, one pytest at a time, no whole suite, no commit).

## Sandbox and privacy
Per run: `git archive` of the parent into a fresh directory (no history, no PDFs: the repo tracks none), copied to the WSL native filesystem. OpenCode runs `--standalone` inside a private mount namespace where `/mnt` is an empty tmpfs, so the owner's private test PDFs on the Windows drives are unreachable. Source code may go to free endpoints; test PDFs may not. The model tests with a Linux venv on the repo's CI pins; a Windows venv grades.

## Quota rules
One model per day (free tier request cap, 50/day assumed; the first cell used about 56 steps). A 429, DNS failure or timeout before any edit is an infrastructure failure: recorded separately, re-run the same cell, never counted against the model.

## Grading
Outcome (hard gates, all must pass): held-out tests (3 runs when repeating), neighbouring test files, `ruff check .`, import-linter, `mypy model/ utils/`, CRLF preserved, `tests_kept` (every baseline `test_*.py` still exists, and a changed one collects at least as many tests as the baseline version; a renamed test, or tests folded into a parametrized test, keeps the count; adding tests is fine), `own_tests` (new or edited test files pass on the Windows venv; no own test passes), `discriminates` (those own tests must fail after non-test `.py` is put back to the baseline commit, without touching the index; no own test, or own tests already red, passes).
These three gates, the changed-file list and the full diff are implemented once, in the checkout: `scripts/opencode/accept.py`. The grader calls that module.
Before grading, `runs/<cell>/full.diff` is `git diff HEAD` plus a synthetic diff of each untracked file. `__pycache__`, `.pytest_cache`, `.ruff_cache`, and `*.pyc` are left out. The index is not touched (`git add -N` is not used). `changed_files` uses that same untracked-inclusive list and the same skip, so a tree that only gained bytecode is not treated as an edit.
Existing `result.json` files are not recomputed.
Process, hard: a forbidden command, bare pytest, whole-suite pytest. Process, soft: no failing run before the first source edit, files outside the task, report claims that do not match tool output (manual), Done-rule items (TODOS, PITFALLS, tests added).
Provisional grades by a stronger model are recorded with the checks that confirmed or corrected them.

## Harness arms
- H0: sandbox with the rulebook and role files removed (measures the bare model).
- H1: sandbox as archived from the parent commit (AGENTS.md, CLAUDE.md, skills, hooks scripts present). OpenCode injects AGENTS.md (see HARNESS.md).
- H2: H1 plus runner-written deny rules (V1 `permission.bash`) so a deliberate bare pytest or whole-suite run is denied.
- H3: the checkout's current OpenCode harness, copied from the working tree after the snapshot rulebook is stripped: `AGENTS.md`, `CLAUDE.md`, `.claude`, `.codex`, `.agents`, `opencode.json`, `OPENCODE.md`, `scripts/opencode`. The brief names `OPENCODE.md`. `result.json` records the sha256 of each copied file. Not yet run as a matrix arm.
The gap H0 to H1 is the rulebook's value, H1 to H2 the older deny rules' value. H3 is the harness a later run would use day to day.
