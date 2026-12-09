"""Suite stamps: the git trees on which a whole run_suite lane passed.

``scripts/run_suite.py`` records a stamp after an UNFILTERED lane run (no --files, no -m, no pytest args) for the
tree it actually tested: the index plus every tracked file's working-tree content, hashed through a temporary index
(the real index is untouched).  A run on uncommitted edits therefore counts for the commit that records exactly them.
An untracked .py file anywhere, or any untracked file under test_scripts/ (ignored ones too: *.pdf is gitignored),
refuses the stamp (it ran but no commit holds it: stage new files first), and so does a tree that differs at the end
of the run.  Limits: an edit made and reverted DURING a run is not seen; a failing run marks every lane it ran as
failed (rerun the whole lane set, or the failed lane on the same tree).  The stamp is keyed by
the tree hash, so a run in any worktree of the repo counts for the same content elsewhere, and is stored under the
git common dir (``<git-common-dir>/suite-stamps/<tree>.json``): machine-local, never tracked.

The git hooks refuse to land an untested tree on main: ``pre_push_checks.py`` for a push to main -- the real gate,
since fast-forward merges and conflicted merges finished with ``git commit`` never run pre-merge-commit -- and
``pre_merge_suite_gate.py`` as an early local check for a clean merge commit made on main.  Both need BOTH lanes passed on the exact tree; the latest result of a lane wins.

    python scripts/suite_stamp.py check [<rev>]     # exit 0 when <rev> (default HEAD) is stamped
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import sys
from collections.abc import Iterable
from datetime import datetime, timezone
from pathlib import Path

REQUIRED_LANES: tuple[str, ...] = ("pure", "qt")
GATED_BRANCHES: tuple[str, ...] = ("main",)


def _git(root: Path, *args: str, strip: bool = True, env: dict[str, str] | None = None) -> str:
    result = subprocess.run(
        ["git", *args],
        cwd=str(root),
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        check=False,
        env=None if env is None else {**os.environ, **env},
    )
    if result.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} failed: {result.stderr.strip()}")
    return result.stdout.strip() if strip else result.stdout  # porcelain status keeps its leading space


def stamp_dir(root: Path) -> Path:
    common = Path(_git(root, "rev-parse", "--git-common-dir"))
    if not common.is_absolute():
        common = root / common
    return common.resolve() / "suite-stamps"


def clean_tree(root: Path) -> tuple[str | None, str]:
    """(the tree the suite runs on, "") -- index + tracked working-tree content -- or (None, why it cannot be named)."""
    try:
        # -z: no C-quoting of non-ASCII paths; test_scripts/ is listed WITHOUT the ignore rules (a gitignored fixture
        # there is still read by the suite).
        untracked = _git(root, "ls-files", "-z", "--others", "--exclude-standard", strip=False).split("\0")
        under_tests = _git(root, "ls-files", "-z", "--others", "--", "test_scripts", strip=False).split("\0")
        index = Path(_git(root, "rev-parse", "--git-path", "index"))
    except RuntimeError as exc:
        return None, str(exc)
    suspects = [p for p in untracked if p.endswith(".py")]
    suspects += [p for p in under_tests if p and "__pycache__" not in p and not p.endswith((".pyc", ".pyo"))]
    if suspects:
        return None, f"untracked file the suite may read: {suspects[0]} (stage it or move it away)"
    index = index if index.is_absolute() else root / index
    with tempfile.TemporaryDirectory() as tmp:
        temp_index = Path(tmp) / "index"
        if index.is_file():
            shutil.copyfile(index, temp_index)
        env = {"GIT_INDEX_FILE": str(temp_index)}
        try:
            _git(root, "add", "-u", "--", ".", env=env)
            return _git(root, "write-tree", env=env), ""
        except RuntimeError as exc:
            return None, str(exc)


def _load(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def record(root: Path, tree: str, lanes: Iterable[str], *, passed: bool, summary: str) -> Path:
    path = stamp_dir(root) / f"{tree}.json"
    data = _load(path) or {"tree": tree, "lanes": {}}
    at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    for lane in lanes:
        data.setdefault("lanes", {})[lane] = {"passed": passed, "summary": summary, "at": at}
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return path


def check(root: Path, rev: str) -> tuple[bool, str]:
    """(True, why) when every required lane passed on ``rev``'s tree (a commit or a tree id)."""
    try:
        tree = _git(root, "rev-parse", f"{rev}^{{tree}}")
        path = stamp_dir(root) / f"{tree}.json"
    except RuntimeError as exc:
        return False, str(exc)
    lanes = _load(path).get("lanes", {})
    if not lanes:
        return False, f"no full run_suite pass recorded for tree {tree[:12]} ({rev})"
    missing = [lane for lane in REQUIRED_LANES if not (lanes.get(lane) or {}).get("passed")]
    if missing:
        detail = "; ".join(f"{lane}: {(lanes.get(lane) or {}).get('summary', 'never run')}" for lane in missing)
        return False, f"tree {tree[:12]} ({rev}) lacks a passing lane run -- {detail}"
    return True, f"tree {tree[:12]} ({rev}) passed {', '.join(REQUIRED_LANES)}"


def blocked_message(why: str) -> str:
    return (
        f"{why}\n  run `python scripts/run_suite.py --full` on a clean checkout of exactly this tree first "
        "(bypass deliberately: --no-verify)"
    )


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if not args or args[0] != "check":
        print(__doc__)
        return 2
    ok, why = check(Path.cwd(), args[1] if len(args) > 1 else "HEAD")
    print(why)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
