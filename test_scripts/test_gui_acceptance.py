"""The parts of scripts/gui_acceptance that decide what runs and how a result is judged.

The click-through itself needs a desktop and is not a pytest; these tests pin the logic around it:
which areas a changed path selects, how a check becomes pass / fail / known / fixed, and what the
report's verdict is.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from scripts.gui_acceptance import checks
from scripts.gui_acceptance.areas import AREAS
from scripts.gui_acceptance.known_gaps import KNOWN_GAPS
from scripts.gui_acceptance.run import EVERYTHING, RULES, areas_for


def test_a_core_window_file_selects_every_area() -> None:
    names, why = areas_for(["view/pdf_view.py"])
    assert names == list(AREAS)
    assert why["vector"] == ["view/pdf_view.py"]


def test_a_narrow_file_selects_its_own_areas_in_area_order() -> None:
    names, why = areas_for(["model/tools/watermark_tool.py", "model/tools/search_tool.py"])
    assert names == ["search", "file_ops"]
    assert why == {"search": ["model/tools/search_tool.py"], "file_ops": ["model/tools/watermark_tool.py"]}


@pytest.mark.parametrize(
    ("path", "areas"),
    [
        ("view/dialogs/password.py", ["encrypted"]),
        ("model/doc_bytes.py", ["file_ops", "encrypted"]),
        ("view/dialogs/ocr.py", ["ocr"]),
        ("controller/ocr_coordinator.py", ["ocr"]),
        ("model/tools/ocr_tool.py", ["ocr"]),
        ("view/text_editing.py", ["text_edit", "text_matrix", "paragraph", "ime"]),
    ],
)
def test_encrypted_ocr_and_ime_files_select_their_areas(path: str, areas: list[str]) -> None:
    assert areas_for([path])[0] == areas


@pytest.mark.parametrize(
    ("path", "areas"),
    [
        ("view/vector_selection.py", ["vector", "vector_move"]),
        ("controller/vector_edit_coordinator.py", ["vector", "vector_move"]),
        ("model/vector_paths/move.py", ["vector", "vector_move"]),
        ("model/page_region_raster.py", ["open_view", "region_first"]),
        ("model/page_raster.py", ["open_view", "region_first"]),
        ("controller/page_render_coordinator.py", ["open_view", "region_first"]),
        ("src/render_worker/protocol.py", ["open_view", "search", "region_first"]),
    ],
)
def test_vector_move_and_region_first_files_select_their_areas(path: str, areas: list[str]) -> None:
    assert areas_for([path])[0] == areas


def test_the_ocr_history_brackets_also_select_the_edits_they_wrap() -> None:
    """``model/ocr_history.py`` runs around every edit and undo step, also on a page without OCR."""
    names = areas_for(["model/ocr_history.py"])[0]
    assert {"ocr", "text_edit", "annotate", "objects", "pages", "vector"} <= set(names)
    assert names != list(AREAS)


def test_a_product_file_no_rule_names_selects_every_area() -> None:
    assert areas_for(["model/brand_new_module.py"])[0] == list(AREAS)


@pytest.mark.parametrize("path", ["docs/PITFALLS.md", "test_scripts/test_x.py", "scripts/run_suite.py", "TODOS.md", "view/notes.txt"])
def test_a_path_outside_the_app_selects_nothing(path: str) -> None:
    assert areas_for([path]) == ([], {})


def test_rules_and_known_gaps_name_real_areas() -> None:
    assert EVERYTHING == tuple(AREAS)
    assert {area for _pattern, areas in RULES for area in areas} <= set(AREAS)
    assert {gap.split(".", 1)[0] for gap in KNOWN_GAPS} <= set(AREAS)


def test_every_rule_pattern_matches_a_tracked_layout_path() -> None:
    """A pattern that matches no file is a typo or a file that moved: its area would silently stop being selected."""
    repo = Path(__file__).resolve().parents[1]
    import fnmatch

    files = [p.relative_to(repo).as_posix() for top in ("model", "view", "controller", "utils", "src", "scripts/gui_acceptance") for p in (repo / top).rglob("*") if p.is_file()]
    files.append("main.py")
    dead = [pattern for pattern, _areas in RULES if not any(fnmatch.fnmatchcase(path, pattern) for path in files)]
    assert dead == []


@pytest.fixture
def gaps(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(checks, "KNOWN_GAPS", {"demo.old_gap": "on record", "demo.never_reached": "on record", "other.gap": "x"})


def test_a_check_is_judged_against_the_recorded_gaps(gaps: None) -> None:
    recorder = checks.Recorder("demo")
    assert recorder.check("holds", True) is True
    assert recorder.check("breaks", False, "saw 3, wanted 4") is False
    recorder.check("old_gap", False)
    statuses = {check.id: check.status for check in recorder.result.checks}
    assert statuses == {"demo.holds": "pass", "demo.breaks": "fail", "demo.old_gap": "known"}
    assert "on record" in recorder.result.checks[2].detail
    assert recorder.result.blocking


def test_a_recorded_gap_that_holds_is_fixed_not_pass(gaps: None) -> None:
    recorder = checks.Recorder("demo")
    recorder.check("old_gap", True)
    assert [check.status for check in recorder.result.checks] == ["fixed"]
    assert not recorder.result.blocking


def test_an_area_that_never_started_gets_no_responsive_check(gaps: None) -> None:
    recorder = checks.Recorder("demo")
    recorder.record("ran", "skip", "test_files/1.pdf is missing")
    assert [check.id for check in recorder.finish().checks] == ["demo.ran"]


def test_report_fails_on_a_failure_and_passes_on_recorded_gaps_only(gaps: None, tmp_path: Path) -> None:
    held = checks.Recorder("demo")
    held.check("holds", True)
    held.check("old_gap", False)
    summary = checks.write_report(tmp_path / "ok", [held.finish()], {"head": "abc1234"})
    assert summary["verdict"] == "PASS"
    assert summary["counts"] == {"pass": 1, "fail": 0, "known": 1, "fixed": 0, "error": 0, "skip": 0}
    assert summary["known_gaps_not_reached"] == ["demo.never_reached"]  # ``other.gap`` belongs to an area that did not run

    broken = checks.Recorder("demo")
    broken.check("breaks", False)
    stopped = checks.Recorder("demo")
    stopped.record("completed", "error", "stopped at: step 3")
    for results in ([broken.finish()], [stopped.finish()]):
        assert checks.write_report(tmp_path / "bad", results, {})["verdict"] == "FAIL"

    written = json.loads((tmp_path / "ok" / "report.json").read_text(encoding="utf-8"))
    assert written["areas"][0]["checks"][0] == {"id": "demo.holds", "status": "pass", "detail": "", "shot": ""}
    text = (tmp_path / "ok" / "report.md").read_text(encoding="utf-8")
    assert "# GUI acceptance: PASS" in text and "demo.old_gap" in text and "demo.never_reached" in text


def test_compare_sorts_a_gap_by_what_the_base_shows() -> None:
    def summary(head: str, **statuses: str) -> dict[str, object]:
        return {"head": head, "areas": [{"checks": [{"id": f"a.{k}", "status": v, "detail": ""} for k, v in statuses.items()]}]}

    now = summary("new", old_gap="known", fresh_gap="known", added="pass", same="pass", lost="fail")
    base = summary("old", old_gap="known", fresh_gap="pass", added="fail", same="pass", completed="error")
    lines, broke = checks.compare(now, base)
    text = "\n".join(lines)
    assert broke == ["a.fresh_gap"]
    assert text.index("a.fresh_gap") < text.index("predates the range") < text.index("a.old_gap")
    assert text.index("no evidence either way") < text.index("a.lost") < text.index("added or repaired") < text.index("a.added")
    assert "a.same" not in text
