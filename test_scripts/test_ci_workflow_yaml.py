"""Every GitHub workflow parses, and the functional job checks pikepdf before it runs the suite.

pyyaml is a test dependency (optional-requirements.txt): this test imports it directly and never skips, so a
missing parser fails loudly instead of silently dropping the check (the pikepdf lesson, 44e6b26c).
"""

from __future__ import annotations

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
