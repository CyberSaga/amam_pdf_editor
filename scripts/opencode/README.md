# OpenCode harness

Files that make OpenCode follow this repository's rules, and the check that runs after a change.

| File | Role |
|---|---|
| `opencode.json` | Loads `OPENCODE.md` and denies the shell commands the rulebook forbids. No model is pinned. |
| `OPENCODE.md` | The OpenCode rulebook. OpenCode also loads `AGENTS.md`; this file says which text wins when the two differ. |
| `scripts/opencode/accept.py` | Three gates on the working tree, plus the full diff. |

`.claude/settings.json` and `.codex/hooks.json` are not loaded by OpenCode. The denies in `opencode.json` are the enforcement. Everything else in `OPENCODE.md` is prose.

## Models

Which models were usable, and what the parity runs showed, is in `docs/experiments/opencode-parity/BRIEFING.md`. This directory does not rank models.

## Running

Start OpenCode from the repository root so it finds `opencode.json`. The permission rules apply under `--auto` as well: a deny is not turned into an approval.

Give one task per session. Name the test files the change may touch. Say that the model may run those files, and that it must not run the suite.

After the session, from the repository root, with the project venv:

```text
<venv> scripts/opencode/accept.py
```

`<venv>` is `.venv/bin/python` on Linux and `.venv\Scripts\python.exe` on Windows. The script compares the working tree with `HEAD`. It does not commit, stage, or stash.

| Exit | Meaning |
|---|---|
| 0 | At least one change, and `tests_kept`, `own_tests`, `discriminates` all passed. |
| 1 | A gate failed. The printed detail names the file. |
| 3 | The working tree still equals `HEAD`. The run produced no work; run it again. |

`--diff FILE` chooses where the full diff is written (default: a file under the system temp directory). The diff is written before the gates, because `discriminates` puts source files back and then restores them. `--json` prints the result object. `--repo DIR` checks another working tree.

The gates are not the whole acceptance. `ruff check .`, `mypy model/ utils/`, `lint-imports`, the neighbouring test files, and a reading of the diff are still required when the task asks for them. The script prints that reminder.

## What each gate does

- `tests_kept`: every `test_*.py` that `HEAD` has is still present. A changed one must collect at least as many tests as the `HEAD` version, counted by `pytest --collect-only`. A renamed test, or several tests folded into one parametrized test, keeps the count. If either version cannot be collected, both sides are counted by `def test_` lines.
- `own_tests`: test files that are new or changed, and still exist, pass on the interpreter that runs the script.
- `discriminates`: those same tests fail once every changed non-test `.py` file is put back to `HEAD` and every new non-test `.py` file is moved aside. A new test that stays green without the source change fails this gate. The gate is skipped when `own_tests` is already red, and it passes when the change added no test.

## What is enforced, and what is not

`opencode.json` denies, on the shell command text: bare `pytest` and `py.test`; `python -m pytest` unless the command names a `test_*.py` file and is not a whole-suite form (`test_scripts`, `.`); `run_suite.py`; `ruff format` except `--check` and `--diff`; `git commit`, `git push`, `git reset --hard`; `taskkill`, `pkill`, `killall`, `kill`, `Stop-Process`.

The last matching rule wins. A command that names one test file is allowed even when other flags come first. The shell scanner splits a compound command, and each part is checked on its own.

Not enforced, only written in `OPENCODE.md`: one pytest at a time, red-light first, the size and content of a new test, fixtures that do not read git-ignored files, line endings, the `TODOS.md` tick, and the final report.

## Known limits

These were found while reviewing the gates. They are left as they are.

- A new test that only imports a new helper module can look discriminating: putting the helper aside makes the import fail, so the gate sees red even when the assertions do not depend on the fix.
- The parity grader copies held-out tests into `test_scripts/` before it scores. If that directory was deleted, grading stops with an error instead of a failed gate. `accept.py` itself does not copy files in.
- File names are read from `git status` as text in the process locale. A non-ASCII name can be dropped: the file is then missing from the diff, and a new test with such a name is not run by `own_tests`.
- `own_tests` runs on the machine that grades. A test that only works because a git-ignored file is present on that machine still passes.
- The permission rules match command text. A wrapper, `bash -c`, or a spelling the patterns do not cover is not denied. The deny is a guard, not a sandbox.
- `tests_kept` compares counts, not what the tests assert. A weaker test that keeps the count passes.

## Parity experiment

The experiment runner lives outside this checkout. Its `H3` arm strips the snapshot rulebook and copies this harness from the working tree, so a cell runs the same files this directory describes. Recorded `result.json` files are not recomputed when a gate changes.
