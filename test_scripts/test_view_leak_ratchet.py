"""The view-leak ceilings: a new leaker and a higher count fail, and a ceiling can never be raised by the tool."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from scripts import view_leak_ratchet as ratchet


def _line(module: str, test: str, guard: str = "view") -> str:
    return json.dumps({"guard": guard, "nodeid": f"test_scripts/{module}::{test}", "module": module, "detail": "", "pid": 1})


def test_counts_tests_once_and_only_the_view_guard() -> None:
    report = [_line("test_a.py", "t1"), _line("test_a.py", "t1"), _line("test_a.py", "t2"), _line("test_b.py", "t", "thread"), ""]
    assert ratchet.leaking_tests(report) == {"test_a.py": 2}


def test_a_new_module_and_a_higher_count_are_excess_and_an_equal_one_is_not() -> None:
    ceilings = {"test_a.py": 2, "test_b.py": 1}
    assert ratchet.excess({"test_a.py": 2, "test_b.py": 1}, ceilings) == []
    problems = ratchet.excess({"test_a.py": 3, "test_new.py": 1}, ceilings)
    assert [p.split(":")[0] for p in problems] == ["test_a.py", "test_new.py"]


def test_lowering_never_raises_and_drops_clean_modules() -> None:
    assert ratchet.lowered({"test_a.py": 9, "test_b.py": 1}, {"test_a.py": 2, "test_b.py": 4, "test_c.py": 1}) == {
        "test_a.py": 2,
        "test_b.py": 1,
    }


def test_the_command_line(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    report, ceilings = tmp_path / "r.jsonl", tmp_path / "c.json"
    report.write_text("\n".join([_line("test_a.py", "t1"), _line("test_a.py", "t2")]), encoding="utf-8")
    base = [str(report), "--ceilings", str(ceilings)]
    assert ratchet.main(["seed", *base]) == 0
    with pytest.raises(SystemExit):
        ratchet.main(["seed", *base])
    assert ratchet.main(["check", *base]) == 0
    report.write_text(report.read_text(encoding="utf-8") + "\n" + _line("test_a.py", "t3"), encoding="utf-8")
    assert ratchet.main(["check", *base]) == 1
    assert ratchet.main(["lower", *base]) == 1, "lower must not hide an excess"
    assert json.loads(ceilings.read_text(encoding="utf-8")) == {"test_a.py": 2}
    report.write_text(_line("test_a.py", "t1"), encoding="utf-8")
    assert ratchet.main(["lower", *base]) == 0
    assert json.loads(ceilings.read_text(encoding="utf-8")) == {"test_a.py": 1}
    assert "test_a.py" in capsys.readouterr().err


def test_the_committed_ceilings_name_existing_modules() -> None:
    ceilings = json.loads(ratchet.CEILINGS.read_text(encoding="utf-8"))
    missing = [name for name in ceilings if not (Path(__file__).parent / name).is_file()]
    assert missing == []
    assert ceilings and all(count > 0 for count in ceilings.values())


def test_an_empty_report_never_clears_or_seeds_the_ceilings(tmp_path) -> None:
    ceilings, report = tmp_path / "ceilings.json", tmp_path / "report.jsonl"
    ceilings.write_text('{"test_a.py": 2}', encoding="utf-8")
    report.write_text("", encoding="utf-8")
    for action, target in (("lower", ceilings), ("seed", tmp_path / "new.json")):
        with pytest.raises(SystemExit):
            ratchet.main([action, str(report), "--ceilings", str(target)])
    assert ceilings.read_text(encoding="utf-8") == '{"test_a.py": 2}'
    assert not (tmp_path / "new.json").exists()
