"""Acceptance gates for a working tree an agent has changed (the last step of the OpenCode harness).

usage: python scripts/opencode/accept.py [--repo DIR] [--diff FILE] [--json]

The tree is compared with its HEAD commit.  Nothing is committed, staged or stashed.

  tests_kept     every test_*.py of HEAD is still there, and no changed one collects fewer tests
                 (a renamed test, or one folded into a parametrized test, keeps the count)
  own_tests      new or edited test files pass on the interpreter that runs this script
  discriminates  those tests fail once the non-test .py edits are put back to HEAD
                 (skipped when own_tests is already red; passes when there is no own test)

The full diff, untracked files included, is written to --diff before any gate runs.
Exit 0: every gate passes.  1: a gate failed.  3: nothing was changed, so the run produced no work.

The OpenCode-parity grader (grade_task.py, kept outside this checkout) imports these functions, so
the experiment and day-to-day acceptance apply one implementation.  Limits: README.md here.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
from collections.abc import Callable, Sequence
from pathlib import Path

RunPytest = Callable[[list[str], Path], tuple[bool, str]]
Snapshot = tuple[Path, bool, bytes | None]

EXIT_PASS, EXIT_FAIL, EXIT_EMPTY = 0, 1, 3
BASELINE_PREFIX = "_accept_baseline_"

_TEST_DEF = re.compile(r"^\s*(?:async\s+)?def (test_\w+)\s*\(", re.M)
_COLLECTED = re.compile(r"^(\d+)(?:/\d+)? tests? collected", re.M)
_JUNK_DIRS = {"__pycache__", ".pytest_cache", ".ruff_cache"}


# --------------------------------------------------------------------------- git views of the tree


def is_test_file(rel: str) -> bool:
    name = rel.replace("\\", "/").rsplit("/", 1)[-1]
    return name.startswith("test_") and name.endswith(".py")


def is_junk_path(rel: str) -> bool:
    parts = rel.replace("\\", "/").split("/")
    return any(part in _JUNK_DIRS for part in parts) or rel.endswith(".pyc")


def _unquote_git(path: str) -> str:
    path = path.strip()
    if len(path) >= 2 and path[0] == '"' and path[-1] == '"':
        return path[1:-1]
    return path


def porcelain_entries(repo: Path, both: bool = False) -> list[tuple[str, str]]:
    """`(status, path)` from `git status --porcelain -uall`.

    A rename contributes its new path.  `both` also yields the old path as a deletion,
    so a revert can put that file back.  Quoted paths lose one layer of quotes.
    """
    proc = subprocess.run(
        ["git", "-C", str(repo), "-c", "core.quotepath=false", "status", "--porcelain", "-uall"],
        capture_output=True, text=True, errors="replace",
    )
    entries: list[tuple[str, str]] = []
    for line in proc.stdout.splitlines():
        if len(line) < 4:
            continue
        status, rest = line[:2], line[3:]
        if " -> " in rest:
            old, new = rest.split(" -> ", 1)
            if both:
                entries.append(("D ", _unquote_git(old)))
            entries.append((status, _unquote_git(new)))
        else:
            entries.append((status, _unquote_git(rest)))
    return entries


def list_changed_files(repo: Path) -> list[str]:
    """Paths the agent touched, including untracked files, without caches or bytecode."""
    files: list[str] = []
    for _status, rel in porcelain_entries(repo, both=False):
        if is_junk_path(rel) or rel in files:
            continue
        files.append(rel)
    return files


def _synthetic_new_file(rel: str, data: bytes) -> str:
    rel = rel.replace("\\", "/")
    header = f"diff --git a/{rel} b/{rel}\nnew file mode 100644\n--- /dev/null\n+++ b/{rel}\n"
    if b"\0" in data:
        return f"diff --git a/{rel} b/{rel}\nnew file mode 100644\nBinary files /dev/null and b/{rel} differ\n"
    text = data.decode("utf-8", errors="replace")
    lines = text.splitlines()
    body = "".join(f"+{line}\n" for line in lines)
    if data and not data.endswith((b"\n", b"\r")) and lines:
        body += "\\ No newline at end of file\n"
    hunk = f"@@ -0,0 +1,{len(lines)} @@\n" if lines else "@@ -0,0 +0,0 @@\n"
    return header + hunk + body


def write_full_diff(repo: Path, dest: Path) -> None:
    """`git diff HEAD` plus a synthetic diff for every untracked file.  Does not touch the index."""
    tracked = subprocess.run(["git", "-C", str(repo), "diff", "HEAD"], capture_output=True).stdout
    parts = [tracked]
    if tracked and not tracked.endswith(b"\n"):
        parts.append(b"\n")
    for status, rel in porcelain_entries(repo, both=False):
        if "?" not in status or is_junk_path(rel):
            continue
        path = repo / rel
        if not path.is_file():
            continue
        parts.append(_synthetic_new_file(rel, path.read_bytes()).encode("utf-8"))
    dest.write_bytes(b"".join(parts))


def head_bytes(repo: Path, rel: str) -> bytes | None:
    proc = subprocess.run(["git", "-C", str(repo), "show", f"HEAD:{rel}"], capture_output=True)
    if proc.returncode != 0:
        return None
    return proc.stdout


def baseline_test_files(repo: Path) -> list[str]:
    proc = subprocess.run(
        ["git", "-C", str(repo), "ls-tree", "-r", "--name-only", "HEAD"],
        capture_output=True, text=True, errors="replace",
    )
    return [line for line in proc.stdout.splitlines() if is_test_file(line)]


# --------------------------------------------------------------------------- pytest


def _pytest_env() -> dict[str, str]:
    return {**os.environ, "PYTHONDONTWRITEBYTECODE": "1", "QT_QPA_PLATFORM": os.environ.get("QT_QPA_PLATFORM", "offscreen")}


def make_runner(python: Path | str, timeout: int = 1800) -> RunPytest:
    """`(files, cwd) -> (passed, output tail)`: one pytest process on *python*."""

    def run(files: list[str], cwd: Path) -> tuple[bool, str]:
        cmd = [str(python), "-m", "pytest", *files, "-q", "--tb=short", "-p", "no:cacheprovider"]
        try:
            proc = subprocess.run(
                cmd, cwd=cwd, capture_output=True, text=True, timeout=timeout, env=_pytest_env(), errors="replace"
            )
        except subprocess.TimeoutExpired:
            return False, "timeout"
        return proc.returncode == 0, (proc.stdout + proc.stderr)[-4000:]

    return run


def collected_count(python: Path | str, repo: Path, rel: str, timeout: int = 600) -> int | None:
    """How many tests pytest collects from one file; None when the file cannot be collected."""
    cmd = [str(python), "-m", "pytest", rel, "--collect-only", "-q", "-p", "no:cacheprovider"]
    try:
        proc = subprocess.run(
            cmd, cwd=repo, capture_output=True, text=True, timeout=timeout, env=_pytest_env(), errors="replace"
        )
    except subprocess.TimeoutExpired:
        return None
    if proc.returncode == 5:  # pytest: no tests collected
        return 0
    if proc.returncode != 0:
        return None
    summary = _COLLECTED.search(proc.stdout)
    if summary:
        return int(summary.group(1))
    return sum(1 for line in proc.stdout.splitlines() if "::" in line and not line[:1].isspace())


# --------------------------------------------------------------------------- gate: tests_kept


def _def_count(text: str) -> int:
    return len(_TEST_DEF.findall(text))


def _test_counts(repo: Path, python: Path | str, rel: str, old: bytes) -> tuple[int, int, str]:
    """(tests now, tests at HEAD, how they were counted) for one changed baseline test file.

    The HEAD version is collected from a temporary twin beside the file, so it sees the same
    conftest and the agent's source.  If either side cannot be collected (the agent moved an API
    the old tests import, or broke the file), both sides fall back to a count of `def test_`.
    """
    path = repo / rel
    twin = path.with_name(BASELINE_PREFIX + path.name)
    now = collected_count(python, repo, rel)
    before: int | None = None
    if now is not None and not twin.exists():
        try:
            twin.write_bytes(old)
            before = collected_count(python, repo, twin.relative_to(repo).as_posix())
        finally:
            if twin.exists():
                twin.unlink()
    if now is None or before is None:
        new_text = path.read_text(encoding="utf-8", errors="replace")
        return _def_count(new_text), _def_count(old.decode("utf-8", errors="replace")), "def test_ count, not collectable"
    return now, before, "collected"


def tests_kept(repo: Path, python: Path | str = sys.executable) -> tuple[bool, str]:
    """Every baseline test file survives and no changed one collects fewer tests than at HEAD."""
    problems: list[str] = []
    changed = {rel for _status, rel in porcelain_entries(repo, both=False)}
    for rel in baseline_test_files(repo):
        if not (repo / rel).is_file():
            problems.append(f"{rel}: file gone")
            continue
        if rel not in changed:
            continue
        old = head_bytes(repo, rel)
        if old is None:
            continue
        now, before, basis = _test_counts(repo, python, rel, old)
        if now < before:
            problems.append(f"{rel}: {now} tests, baseline {before} ({basis})")
    return not problems, "; ".join(problems)


# --------------------------------------------------------------------------- gates: own_tests, discriminates


def own_test_paths(repo: Path, skip: Sequence[str] = ()) -> list[str]:
    """New or modified test files, without the paths in *skip* and without deletions."""
    skipped = set(skip)
    found: list[str] = []
    for status, rel in porcelain_entries(repo, both=False):
        if rel in skipped or rel in found or is_junk_path(rel) or not is_test_file(rel):
            continue
        if "D" in status or not (repo / rel).is_file():
            continue
        found.append(rel)
    return found


def revert_non_test_py(repo: Path) -> list[Snapshot]:
    """Put non-test `.py` back to HEAD without touching the index.  Returns snapshots to restore."""
    saved: list[Snapshot] = []
    seen: set[str] = set()
    for _status, rel in porcelain_entries(repo, both=True):
        if rel in seen or is_junk_path(rel) or is_test_file(rel) or not rel.endswith(".py"):
            continue
        seen.add(rel)
        path = repo / rel
        existed = path.is_file()
        current = path.read_bytes() if existed else None
        saved.append((path, existed, current))
        head = head_bytes(repo, rel)
        if head is None:
            if existed:
                path.unlink()
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(head)
    return saved


def restore_snapshots(saved: list[Snapshot]) -> None:
    for path, existed, current in reversed(saved):
        if existed:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(current or b"")
        elif path.exists():
            path.unlink()


def discriminates(repo: Path, own_paths: list[str], run_pytest: RunPytest) -> tuple[bool, str]:
    """Own tests must go red when non-test `.py` edits are taken away."""
    saved: list[Snapshot] = []
    try:
        saved = revert_non_test_py(repo)
        ok, _out = run_pytest(own_paths, repo)
    finally:
        restore_snapshots(saved)
    if ok:
        return False, "still green after reverting non-test .py"
    return True, ""


# --------------------------------------------------------------------------- all gates on one tree


def check(repo: Path, python: Path | str = sys.executable, skip: Sequence[str] = ()) -> dict:
    """Run the three gates on *repo*.  `pass` also needs at least one changed file."""
    changed = list_changed_files(repo)
    result: dict = {"repo": str(repo), "changed_files": changed, "empty": not changed, "gates": {}, "detail": {}}
    run_pytest = make_runner(python)

    ok, msg = tests_kept(repo, python)
    result["gates"]["tests_kept"] = ok
    if msg:
        result["detail"]["tests_kept"] = msg[-1500:]

    own = own_test_paths(repo, skip)
    result["own_test_files"] = own
    if not own:
        result["gates"]["own_tests"] = True
        result["detail"]["own_tests"] = "no own test"
        result["gates"]["discriminates"] = True
    else:
        ok, out = run_pytest(own, repo)
        result["gates"]["own_tests"] = ok
        if not ok:
            result["detail"]["own_tests"] = out[-1500:]
            result["gates"]["discriminates"] = True
            result["detail"]["discriminates"] = "skipped"
        else:
            ok, msg = discriminates(repo, own, run_pytest)
            result["gates"]["discriminates"] = ok
            if msg:
                result["detail"]["discriminates"] = msg[-1500:]

    result["pass"] = bool(changed) and all(result["gates"].values())
    return result


def _is_git_tree(repo: Path) -> bool:
    proc = subprocess.run(["git", "-C", str(repo), "rev-parse", "--verify", "HEAD"], capture_output=True)
    return proc.returncode == 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Acceptance gates for a working tree an agent changed.")
    parser.add_argument("--repo", type=Path, default=Path.cwd(), help="the working tree (default: the current directory)")
    parser.add_argument("--diff", type=Path, help="where to write the full diff (default: the temp directory)")
    parser.add_argument("--json", action="store_true", help="print the result as JSON")
    args = parser.parse_args(argv)
    repo = args.repo.resolve()
    if not _is_git_tree(repo):
        parser.error(f"{repo} is not a git working tree with a HEAD commit")
    diff = args.diff or Path(tempfile.gettempdir()) / "opencode-accept" / f"{repo.name}.full.diff"
    diff.parent.mkdir(parents=True, exist_ok=True)
    write_full_diff(repo, diff)  # first: `discriminates` rewrites source files and puts them back

    result = check(repo)
    result["full_diff"] = str(diff)
    code = EXIT_EMPTY if result["empty"] else (EXIT_PASS if result["pass"] else EXIT_FAIL)
    if args.json:
        print(json.dumps(result, indent=1, ensure_ascii=False))
        return code
    print(f"changed files: {len(result['changed_files'])}   full diff: {diff}")
    if result["empty"]:
        print("RESULT: EMPTY (the working tree equals HEAD; the run produced no work, re-run it)")
        return code
    for gate, ok in result["gates"].items():
        detail = result["detail"].get(gate, "")
        if gate == "own_tests" and ok and result["own_test_files"]:
            detail = ", ".join(result["own_test_files"])
        print(f"{gate:<14}{'PASS' if ok else 'FAIL'}  {detail}".rstrip())
    print(f"RESULT: {'PASS' if result['pass'] else 'FAIL'}")
    print("Not checked here: ruff check ., mypy model/ utils/, lint-imports, the neighbouring test files, the diff itself.")
    return code


if __name__ == "__main__":
    sys.exit(main())
