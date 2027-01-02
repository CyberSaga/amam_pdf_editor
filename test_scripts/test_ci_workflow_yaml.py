"""Every GitHub workflow parses, and the functional job checks pikepdf before it runs the suite.

pyyaml is a test dependency (optional-requirements.txt): this test imports it directly and never skips, so a
missing parser fails loudly instead of silently dropping the check (the pikepdf lesson, 44e6b26c).
"""

from __future__ import annotations

import re
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = sorted((REPO_ROOT / ".github" / "workflows").glob("*.y*ml"))


def _load(path: Path) -> dict:
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert isinstance(data, dict), f"{path.name}: top level is not a mapping"
    return data


def test_every_workflow_parses_with_jobs_and_triggers() -> None:
    assert WORKFLOWS, "no workflow files found"
    for path in WORKFLOWS:
        data = _load(path)
        # YAML 1.1 reads a bare `on:` key as the boolean True.
        assert "on" in data or True in data, f"{path.name}: no trigger"
        jobs = data.get("jobs")
        assert isinstance(jobs, dict) and jobs, f"{path.name}: no jobs"
        for name, job in jobs.items():
            steps = job.get("steps", [])
            assert isinstance(steps, list), f"{path.name}:{name}: steps is not a list"
            for step in steps:
                assert isinstance(step, dict) and ("run" in step or "uses" in step), f"{path.name}:{name}: {step!r}"


def test_the_suite_job_verifies_pikepdf_after_installing_it_and_before_running_tests() -> None:
    jobs = _load(REPO_ROOT / ".github" / "workflows" / "ci.yml")["jobs"]
    checked = 0
    for name, job in jobs.items():
        steps = job.get("steps", [])
        runs = [str(step.get("run", "")) for step in steps]
        suite = [i for i, run in enumerate(runs) if "scripts/run_suite.py" in run]
        if not suite:
            continue
        install = [i for i, run in enumerate(runs) if "optional-requirements.txt" in run]
        verify = [i for i, run in enumerate(runs) if "import pikepdf" in run]
        assert install and verify, f"{name}: the suite job lacks the pikepdf install or its import check"
        assert install[0] < verify[0] < suite[0], f"{name}: steps out of order (install, verify, suite)"
        gate = steps[verify[0]]
        assert not gate.get("continue-on-error") and "if" not in gate, f"{name}: the pikepdf check is softened"
        checked += 1
    assert checked, "no job runs scripts/run_suite.py"


def test_the_one_ignored_advisory_still_has_its_reasons() -> None:
    """OA-20261227-02: only the ImageMath crash of Pillow 13.0.0 is ignored, while no fix exists and no code uses it."""
    ci = (REPO_ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    assert re.findall(r"--ignore-vuln[ =](\S+)", ci) == ["CVE-2026-137940"]
    pins = (REPO_ROOT / "constraints-ci.txt").read_text(encoding="utf-8").splitlines()
    assert "Pillow==13.0.0" in pins, "Pillow moved: drop --ignore-vuln CVE-2026-137940 from ci.yml and this test"
    sources = [REPO_ROOT / "main.py"]
    for top in ("model", "view", "controller", "utils", "src"):
        sources += (REPO_ROOT / top).rglob("*.py")
    users = [str(p) for p in sources if "ImageMath" in p.read_text(encoding="utf-8", errors="replace")]
    assert not users, f"ImageMath is used, so the ignored advisory applies: {users}"


def _suite_job() -> dict:
    return _load(REPO_ROOT / ".github" / "workflows" / "ci.yml")["jobs"]["test-functional"]


def test_the_windows_machines_together_run_the_whole_suite() -> None:
    """The Windows leg is split over machines; a part that is missing or doubled would go unnoticed."""
    job = _suite_job()
    (suite,) = [step["run"] for step in job["steps"] if "scripts/run_suite.py" in step.get("run", "")]
    assert "${{ matrix.lane_args }}" in suite and "${{ matrix.cov_args }}" in suite
    legs = job["strategy"]["matrix"]["include"]
    windows = [leg for leg in legs if leg["os"] == "windows-latest"]
    args = sorted(leg["lane_args"] for leg in windows)
    count = len(windows) - 1
    assert count >= 1
    assert args == sorted(["--lane qt", *(f"--lane pure --pure-shard {k}/{count}" for k in range(1, count + 1))])
    assert all(leg["cov_args"] == "--cov --cov-data-only" for leg in windows)
    assert len({(leg["os"], leg["part"]) for leg in legs}) == len(legs), "two legs upload under one artifact name"


def test_the_coverage_floor_is_checked_over_every_windows_part() -> None:
    jobs = _load(REPO_ROOT / ".github" / "workflows" / "ci.yml")["jobs"]
    job = jobs["coverage"]
    assert job["needs"] == "test-functional" and "if" not in job
    assert not job.get("continue-on-error") and not any(step.get("continue-on-error") for step in job["steps"])
    runs = "\n".join(step.get("run", "") for step in job["steps"])
    assert "coverage combine" in runs and "coverage report" in runs and "--fail-under" not in runs


def test_the_python_313_job_runs_the_same_windows_suite_without_touching_the_blocking_result() -> None:
    """3.13 is a trial before it replaces 3.11: same machines and steps, no vote, no mixing of artifacts or coverage."""
    jobs = _load(REPO_ROOT / ".github" / "workflows" / "ci.yml")["jobs"]
    blocking, trial = jobs["test-functional"], jobs["test-functional-py313"]
    assert (blocking["env"]["PYTHON_VERSION"], trial["env"]["PYTHON_VERSION"]) == ("3.11", "3.13")
    assert trial["continue-on-error"] is True and "continue-on-error" not in blocking
    assert trial["steps"] == blocking["steps"]
    windows = [leg for leg in blocking["strategy"]["matrix"]["include"] if leg["os"] == "windows-latest"]
    assert trial["strategy"]["matrix"]["include"] == windows
    steps = trial["steps"]
    (setup,) = [step for step in steps if "actions/setup-python" in step.get("uses", "")]
    assert setup["with"]["python-version"] == "${{ env.PYTHON_VERSION }}"
    uploads = [step["with"]["name"] for step in steps if "actions/upload-artifact" in step.get("uses", "")]
    assert uploads and all("${{ env.PYTHON_VERSION }}" in name for name in uploads), "two jobs upload under one name"
    (restore,) = [step for step in steps if "actions/cache/restore" in step.get("uses", "")]
    assert "${{ env.PYTHON_VERSION }}" in restore["with"]["key"]
    (download,) = [s for s in jobs["coverage"]["steps"] if "actions/download-artifact" in s.get("uses", "")]
    assert download["with"]["pattern"] == f"coverage-data-py{blocking['env']['PYTHON_VERSION']}-*"


def test_the_suite_job_installs_the_ruff_its_hook_tests_call() -> None:
    runs = [step.get("run", "") for step in _suite_job()["steps"]]
    install = [i for i, run in enumerate(runs) if any("pip install" in ln and " ruff " in ln for ln in run.splitlines())]
    suite = [i for i, run in enumerate(runs) if "scripts/run_suite.py" in run]
    assert install and install[0] < suite[0]
