#!/usr/bin/env python3
"""Git pre-merge-commit hook: a merge commit made on main needs a full run_suite pass of the merged tree.

Installed by ``scripts/hooks/install_git_hooks.py``.  The tree is the index git is about to commit
(``git write-tree``); merge main into the lane, run the suite there, then merge (scripts/suite_stamp.py).
Fast-forward merges, and a conflicted or --no-commit merge finished with ``git commit``, never run this hook:
the pre-push gate on main is the one that always applies.
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from scripts import suite_stamp  # noqa: E402


def main(root: Path | None = None) -> int:
    root = Path.cwd() if root is None else root
    branch = subprocess.run(
        ["git", "symbolic-ref", "--quiet", "--short", "HEAD"],
        cwd=str(root), capture_output=True, encoding="utf-8", errors="replace", check=False,
    ).stdout.strip()
    if branch not in suite_stamp.GATED_BRANCHES:
        return 0
    try:
        tree = suite_stamp._git(root, "write-tree")
    except RuntimeError as exc:
        print(f"pre-merge-commit: {exc}", flush=True)
        return 1
    ok, why = suite_stamp.check(root, tree)
    if ok:
        return 0
    print("pre-merge-commit: BLOCKED -- " + suite_stamp.blocked_message(why), flush=True)
    return 1


if __name__ == "__main__":
    sys.exit(main())
