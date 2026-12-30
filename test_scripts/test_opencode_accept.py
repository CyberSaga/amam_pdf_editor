"""Acceptance gates of the OpenCode harness: scripts/opencode/accept.py.

Every case builds a tiny git repository (one module, one test file) and runs the gates on it; the
nested pytest runs see only that repository.  The cases are the ones the OpenCode-parity review
found by reading diffs: deleted or replaced tests, a renamed test, a test that passes without the
fix, a new module the captured diff used to miss.
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "scripts" / "opencode"))

import accept  # noqa: E402

APP = "def value():\n    return 1\n"
TESTS = (
    "import app\n\n\n"
    "def test_value_is_positive():\n    assert app.value() > 0\n\n\n"
    "def test_value_is_an_int():\n    assert isinstance(app.value(), int)\n"
)


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args], check=True, capture_output=True, text=True, errors="replace"
    ).stdout


def _write(path: Path, text: str) -> None:
    path.write_text(text, encoding="utf-8", newline="\n")


def _repo(tmp_path: Path, tests: str = TESTS, app: str = APP) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    for key, value in (("core.autocrlf", "false"), ("user.email", "t@example.com"), ("user.name", "t")):
        _git(repo, "config", key, value)
    _write(repo / "app.py", app)
    _write(repo / "test_app.py", tests)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "baseline")
    return repo


def _untouched_index(repo: Path) -> bool:
    return _git(repo, "diff", "--cached", "--name-only").strip() == ""


# --------------------------------------------------------------------------- tests_kept


def test_a_renamed_test_keeps_the_count(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    _write(repo / "test_app.py", TESTS.replace("test_value_is_positive", "test_value_is_above_zero"))
    ok, msg = accept.tests_kept(repo)
    assert ok, msg


def test_a_test_folded_into_a_parametrized_one_keeps_the_count(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    folded = (
        "import pytest\n\nimport app\n\n\n"
        "@pytest.mark.parametrize('check', [lambda v: v > 0, lambda v: isinstance(v, int)])\n"
        "def test_value(check):\n    assert check(app.value())\n"
    )
    _write(repo / "test_app.py", folded)
    ok, msg = accept.tests_kept(repo)
    assert ok, msg


def test_a_removed_test_fails(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    _write(repo / "test_app.py", TESTS.split("def test_value_is_an_int")[0])
    ok, msg = accept.tests_kept(repo)
    assert not ok
    assert "test_app.py: 1 tests, baseline 2 (collected)" in msg


def test_a_test_file_replaced_by_one_new_test_fails(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    _write(repo / "test_app.py", "def test_only_mine():\n    assert True\n")
    ok, msg = accept.tests_kept(repo)
    assert not ok
    assert "1 tests, baseline 2" in msg


def test_a_deleted_test_file_fails(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    (repo / "test_app.py").unlink()
    ok, msg = accept.tests_kept(repo)
    assert not ok
    assert msg == "test_app.py: file gone"


def test_added_tests_and_untouched_files_pass(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    ok, msg = accept.tests_kept(repo)
    assert ok and msg == ""
    _write(repo / "test_app.py", TESTS + "\n\ndef test_extra():\n    assert app.value() == 1\n")
    ok, msg = accept.tests_kept(repo)
    assert ok, msg


def test_counts_fall_back_to_def_lines_when_the_old_tests_no_longer_import(tmp_path: Path) -> None:
    # The agent renamed the API and moved the tests with it: the HEAD version of the test file
    # cannot be collected against the new source, so both sides are counted by `def test_`.
    tests = (
        "from app import value\n\n\n"
        "def test_positive():\n    assert value() > 0\n\n\n"
        "def test_is_an_int():\n    assert isinstance(value(), int)\n"
    )
    repo = _repo(tmp_path, tests=tests)
    _write(repo / "app.py", "def amount():\n    return 1\n")
    moved = tests.replace("value", "amount")
    _write(repo / "test_app.py", moved)
    ok, msg = accept.tests_kept(repo)
    assert ok, msg
    _write(repo / "test_app.py", moved.split("def test_is_an_int")[0])
    ok, msg = accept.tests_kept(repo)
    assert not ok
    assert "1 tests, baseline 2 (def test_ count, not collectable)" in msg


def test_the_baseline_twin_is_removed_and_the_index_is_untouched(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    _write(repo / "test_app.py", TESTS.replace("test_value_is_positive", "test_value_is_above_zero"))
    before = _git(repo, "status", "--porcelain", "-uall")
    accept.tests_kept(repo)
    assert not list(repo.glob(accept.BASELINE_PREFIX + "*"))
    assert _git(repo, "status", "--porcelain", "-uall") == before
    assert _untouched_index(repo)


# --------------------------------------------------------------------------- own_tests, discriminates


def test_a_test_that_passes_without_the_fix_fails_discriminates(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    _write(repo / "app.py", "def value():\n    return 2\n")
    _write(repo / "test_extra.py", "def test_nothing():\n    assert True\n")
    result = accept.check(repo)
    assert result["own_test_files"] == ["test_extra.py"]
    assert result["gates"] == {"tests_kept": True, "own_tests": True, "discriminates": False}
    assert result["detail"]["discriminates"] == "still green after reverting non-test .py"
    assert result["pass"] is False
    assert (repo / "app.py").read_text(encoding="utf-8") == "def value():\n    return 2\n"
    assert _untouched_index(repo)


def test_a_test_that_needs_the_fix_passes_every_gate(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    _write(repo / "app.py", "def value():\n    return 2\n")
    _write(repo / "test_extra.py", "import app\n\n\ndef test_value_is_two():\n    assert app.value() == 2\n")
    result = accept.check(repo)
    assert result["gates"] == {"tests_kept": True, "own_tests": True, "discriminates": True}
    assert result["pass"] is True and result["empty"] is False
    assert result["changed_files"] == ["app.py", "test_extra.py"]


def test_a_red_own_test_fails_once_and_skips_discriminates(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    _write(repo / "test_extra.py", "def test_red():\n    assert False\n")
    result = accept.check(repo)
    assert result["gates"] == {"tests_kept": True, "own_tests": False, "discriminates": True}
    assert result["detail"]["discriminates"] == "skipped"
    assert "1 failed" in result["detail"]["own_tests"]


def test_no_own_test_passes_both_test_gates(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    _write(repo / "app.py", "def value():\n    return 2\n")
    result = accept.check(repo)
    assert result["own_test_files"] == []
    assert result["detail"]["own_tests"] == "no own test"
    assert result["gates"]["own_tests"] is True and result["gates"]["discriminates"] is True


def test_skipped_paths_are_not_own_tests(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    _write(repo / "test_copied_in.py", "def test_x():\n    assert True\n")
    assert accept.own_test_paths(repo) == ["test_copied_in.py"]
    assert accept.own_test_paths(repo, ["test_copied_in.py"]) == []


def test_an_untracked_module_is_in_the_diff_and_moved_aside_for_the_revert(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    _write(repo / "app.py", "def value():\n    return 2\n")
    _write(repo / "newmod.py", "VALUE = 1\n")
    _write(repo / "test_newmod.py", "import newmod\n\n\ndef test_value():\n    assert newmod.VALUE == 1\n")
    cache = repo / "__pycache__"
    cache.mkdir()
    (cache / "app.cpython-312.pyc").write_bytes(b"\0\0")

    changed = accept.list_changed_files(repo)
    assert changed == ["app.py", "newmod.py", "test_newmod.py"]

    dest = tmp_path / "full.diff"
    accept.write_full_diff(repo, dest)
    diff = dest.read_text(encoding="utf-8")
    assert "diff --git a/newmod.py b/newmod.py" in diff
    assert "+VALUE = 1" in diff
    assert "+    return 2" in diff  # the tracked edit, from `git diff HEAD`
    assert "__pycache__" not in diff

    seen: dict[str, object] = {}
    real = accept.make_runner(sys.executable)

    def spy(files: list[str], cwd: Path) -> tuple[bool, str]:
        seen["newmod"] = (cwd / "newmod.py").exists()
        seen["app"] = (cwd / "app.py").read_text(encoding="utf-8")
        return real(files, cwd)

    ok, msg = accept.discriminates(repo, ["test_newmod.py"], spy)
    assert ok, msg
    assert seen == {"newmod": False, "app": APP}
    assert (repo / "newmod.py").read_text(encoding="utf-8") == "VALUE = 1\n"
    assert (repo / "app.py").read_text(encoding="utf-8") == "def value():\n    return 2\n"
    assert "?? newmod.py" in _git(repo, "status", "--porcelain", "-uall")
    assert _untouched_index(repo)


# --------------------------------------------------------------------------- command line


def _cli(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    script = REPO_ROOT / "scripts" / "opencode" / "accept.py"
    return subprocess.run(
        [sys.executable, str(script), "--repo", str(repo), *args], capture_output=True, text=True, errors="replace"
    )


def test_cli_reports_an_unchanged_tree_as_empty(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    proc = _cli(repo, "--diff", str(tmp_path / "out.diff"))
    assert proc.returncode == accept.EXIT_EMPTY, proc.stdout + proc.stderr
    assert "RESULT: EMPTY" in proc.stdout
    assert (tmp_path / "out.diff").read_bytes() == b""


def test_cli_exit_codes_follow_the_gates(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    _write(repo / "app.py", "def value():\n    return 2\n")
    _write(repo / "test_extra.py", "def test_nothing():\n    assert True\n")
    diff = tmp_path / "out.diff"
    proc = _cli(repo, "--diff", str(diff), "--json")
    assert proc.returncode == accept.EXIT_FAIL, proc.stdout + proc.stderr
    result = json.loads(proc.stdout)
    assert result["gates"]["discriminates"] is False
    assert result["full_diff"] == str(diff)
    assert "+def test_nothing():" in diff.read_text(encoding="utf-8")

    _write(repo / "test_extra.py", "import app\n\n\ndef test_value_is_two():\n    assert app.value() == 2\n")
    proc = _cli(repo, "--diff", str(diff))
    assert proc.returncode == accept.EXIT_PASS, proc.stdout + proc.stderr
    assert "RESULT: PASS" in proc.stdout
    assert "own_tests     PASS  test_extra.py" in proc.stdout
