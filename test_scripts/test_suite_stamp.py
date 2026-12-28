"""Suite stamps (scripts/suite_stamp.py): a push to main and a merge commit on main need a full run_suite pass
(both lanes) recorded for the exact tree being landed.  Real git in a temp repo; no Qt."""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
for extra in (REPO_ROOT, REPO_ROOT / "scripts" / "hooks"):
    if str(extra) not in sys.path:
        sys.path.insert(0, str(extra))

import pre_merge_suite_gate as merge_gate  # noqa: E402
import pre_push_checks as checks  # noqa: E402

from scripts import run_suite  # noqa: E402
from scripts import suite_stamp as stamp  # noqa: E402

ZERO = "0" * 40
_GIT_ENV = {
    "GIT_AUTHOR_NAME": "t",
    "GIT_AUTHOR_EMAIL": "t@example.invalid",
    "GIT_COMMITTER_NAME": "t",
    "GIT_COMMITTER_EMAIL": "t@example.invalid",
}


def _git(root: Path, *args: str) -> str:
    env = {**os.environ, **_GIT_ENV}
    out = subprocess.run(["git", *args], cwd=root, env=env, capture_output=True, text=True, check=True)
    return out.stdout.strip()


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    _git(tmp_path, "init", "-q", "-b", "main")
    (tmp_path / "a.py").write_text("x = 1\n", encoding="utf-8")
    _git(tmp_path, "add", "a.py")
    _git(tmp_path, "commit", "-q", "-m", "one")
    return tmp_path


def _ok(*_a, **_k) -> subprocess.CompletedProcess:
    return subprocess.CompletedProcess([], 0)


# ---- clean tree ---------------------------------------------------------------------------------------------------


def test_a_clean_checkout_stamps_its_head_tree(repo: Path) -> None:
    tree, reason = stamp.clean_tree(repo)
    assert tree == _git(repo, "rev-parse", "HEAD^{tree}"), reason


def test_an_uncommitted_edit_stamps_the_tree_its_commit_will_have(repo: Path) -> None:
    (repo / "notes.log").write_text("noise", encoding="utf-8")  # untracked non-Python: not part of the tree
    (repo / "a.py").write_text("x = 2\n", encoding="utf-8")
    (repo / "b.py").write_text("y = 1\n", encoding="utf-8")
    _git(repo, "add", "b.py")  # a staged new file counts
    tree, reason = stamp.clean_tree(repo)
    assert tree is not None, reason
    _git(repo, "commit", "-q", "-am", "two")
    assert tree == _git(repo, "rev-parse", "HEAD^{tree}")


def test_an_untracked_python_or_test_file_is_not_stampable(repo: Path) -> None:
    (repo / "test_new.py").write_text("def test(): pass\n", encoding="utf-8")
    tree, reason = stamp.clean_tree(repo)
    assert tree is None and "test_new.py" in reason
    (repo / "test_new.py").unlink()
    (repo / "test_scripts").mkdir()
    (repo / "test_scripts" / "fixture.pdf").write_bytes(b"%PDF")
    tree, reason = stamp.clean_tree(repo)
    assert tree is None and "fixture.pdf" in reason


def test_an_ignored_fixture_under_test_scripts_or_a_non_ascii_python_file_is_not_stampable(repo: Path) -> None:
    (repo / ".gitignore").write_text("*.pdf\n", encoding="utf-8")
    _git(repo, "add", ".gitignore")
    _git(repo, "commit", "-q", "-m", "ignore")
    (repo / "test_scripts").mkdir()
    (repo / "test_scripts" / "__pycache__").mkdir()
    (repo / "test_scripts" / "__pycache__" / "x.cpython-312.pyc").write_bytes(b"")  # bytecode is not a fixture
    assert stamp.clean_tree(repo)[0] is not None
    (repo / "test_scripts" / "fixture.pdf").write_bytes(b"%PDF")  # gitignored, still read by the suite
    tree, reason = stamp.clean_tree(repo)
    assert tree is None and "fixture.pdf" in reason
    (repo / "test_scripts" / "fixture.pdf").unlink()
    name = chr(0x5DE5) + chr(0x5177) + ".py"  # git C-quotes a non-ASCII path unless -z
    (repo / name).write_text("x = 1\n", encoding="utf-8")
    tree, reason = stamp.clean_tree(repo)
    assert tree is None and name in reason


# ---- record / check -----------------------------------------------------------------------------------------------


def test_check_needs_both_lanes_passed_on_the_same_tree(repo: Path) -> None:
    tree = stamp.clean_tree(repo)[0]
    assert tree is not None
    ok, message = stamp.check(repo, "HEAD")
    assert not ok and "no full run_suite" in message
    stamp.record(repo, tree, ["pure"], passed=True, summary="pure ok")
    ok, message = stamp.check(repo, "HEAD")
    assert not ok and "qt" in message
    stamp.record(repo, tree, ["qt"], passed=True, summary="qt ok")  # a separate lane run on the same tree adds up
    assert stamp.check(repo, "HEAD")[0]
    stamp.record(repo, tree, ["qt"], passed=False, summary="1 failed")  # the latest result of a lane wins
    ok, message = stamp.check(repo, "HEAD")
    assert not ok and "qt" in message


def test_a_new_commit_has_no_stamp_even_if_its_parent_had_one(repo: Path) -> None:
    tree = stamp.clean_tree(repo)[0]
    assert tree is not None
    stamp.record(repo, tree, ["pure", "qt"], passed=True, summary="all ok")
    assert stamp.check(repo, "HEAD")[0]
    (repo / "a.py").write_text("x = 3\n", encoding="utf-8")
    _git(repo, "commit", "-q", "-am", "two")
    assert not stamp.check(repo, "HEAD")[0]


def test_stamps_live_in_the_git_common_dir_not_the_worktree(repo: Path) -> None:
    tree = stamp.clean_tree(repo)[0]
    assert tree is not None
    path = stamp.record(repo, tree, ["pure", "qt"], passed=True, summary="ok")
    assert path.is_relative_to((repo / ".git").resolve())
    assert _git(repo, "status", "--porcelain") == ""


# ---- run_suite: only an unfiltered lane run may stamp -------------------------------------------------------------


def _args(**over) -> argparse.Namespace:
    base = {"files": None, "marker_expr": None, "passthrough": [], "lane": "all", "pure_shard": None}
    base.update(over)
    return argparse.Namespace(**base)


def test_run_suite_stamps_only_whole_lane_runs() -> None:
    assert run_suite.stamp_lanes(_args()) == ("pure", "qt")
    assert run_suite.stamp_lanes(_args(lane="qt")) == ("qt",)
    assert run_suite.stamp_lanes(_args(files=[Path("test_scripts/test_x.py")])) == ()
    assert run_suite.stamp_lanes(_args(marker_expr="not slow")) == ()
    assert run_suite.stamp_lanes(_args(lane="pure", pure_shard=(1, 3))) == ()
    assert run_suite.stamp_lanes(_args(passthrough=["-k", "foo"])) == ()


# ---- pre-push: a push to main needs the stamp ---------------------------------------------------------------------


def _push_line(repo: Path, remote_ref: str) -> str:
    sha = _git(repo, "rev-parse", "HEAD")
    return f"refs/heads/x {sha} {remote_ref} {ZERO}"


def test_a_push_to_main_without_a_stamp_is_blocked(repo: Path) -> None:
    line = _push_line(repo, "refs/heads/main")
    assert checks.main(argv=[], root=repo, runner=_ok, python="py", ref_lines=[line]) == 1


def test_a_push_to_main_with_a_stamp_passes(repo: Path) -> None:
    tree = stamp.clean_tree(repo)[0]
    assert tree is not None
    stamp.record(repo, tree, ["pure", "qt"], passed=True, summary="ok")
    line = _push_line(repo, "refs/heads/main")
    assert checks.main(argv=[], root=repo, runner=_ok, python="py", ref_lines=[line]) == 0


def test_a_push_whose_local_ref_holds_spaces_is_still_gated(repo: Path) -> None:
    sha = _git(repo, "rev-parse", "HEAD")
    line = f"HEAD@{{10 minutes ago}} {sha} refs/heads/main {ZERO}"
    assert checks.main(argv=[], root=repo, runner=_ok, python="py", ref_lines=[line]) == 1


def test_a_push_to_another_branch_or_a_delete_is_not_gated(repo: Path) -> None:
    lane = _push_line(repo, "refs/heads/lane/x")
    delete = f"(delete) {ZERO} refs/heads/main {ZERO}"
    assert checks.main(argv=[], root=repo, runner=_ok, python="py", ref_lines=[lane, delete]) == 0


# ---- pre-merge-commit: a merge commit on main needs the stamp of the merged tree ----------------------------------


def test_a_merge_commit_on_main_is_gated_by_the_merged_tree(repo: Path) -> None:
    assert merge_gate.main(root=repo) == 1  # on main, the index tree has no stamp
    tree = _git(repo, "write-tree")
    stamp.record(repo, tree, ["pure", "qt"], passed=True, summary="ok")
    assert merge_gate.main(root=repo) == 0
    _git(repo, "checkout", "-q", "-b", "lane/x")
    (repo / "a.py").write_text("x = 9\n", encoding="utf-8")
    _git(repo, "add", "a.py")
    assert merge_gate.main(root=repo) == 0  # not on main: not gated
