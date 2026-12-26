"""U2: the shortest sequences the fuzzer found, replayed against the real app, one process each.

``PINNED`` holds defects that are still in the product: the test is green while the defect is there and names it.  When
one is fixed its test turns red: move the row to ``MUST_HOLD`` or ``RECOGNISED`` and take the entry out of
``scripts/seqfuzz/known.py``.  An entry there without a row here is red too, so nothing stays masked after its fix.
Root causes and owners: ``plans/u2-sequence-fuzz-report.md``."""
from __future__ import annotations

import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from functools import cache

import pytest

from scripts.seqfuzz.corpus import CASES
from scripts.seqfuzz.known import KNOWN
from scripts.seqfuzz.ops import KINDS, Op, op
from scripts.seqfuzz.runner import ROOT, run_sequence, shrink_failure, signature

SAVE, REOPEN = op("save_reopen", variant="save"), op("save_reopen")
MARK, UPDATE = op("watermark", 0, 0.5), op("watermark", 0, 0.5, "update")

PINNED = [
    # U2-3: nothing to save, yet the moved tab says so
    ("synthetic", [op("text_edit"), op("undo"), op("tab_detach")], "DIRTY_SPURIOUS_AFTER_WRITE/tab_detach"),
    # U2-4: the window is closed and released, its view, model and controller are never freed
    ("synthetic", [op("tab_detach")], "LEAK_WINDOWS/close"),
]

# Two recognised lines inside the selection box of the long diagonal; two at the first line of the page's text.
OVER_THE_DIAGONAL = [op("ocr_apply", 0, 0.84), op("vector_delete", 0, 0.6)]
OVER_THE_TEXT = op("ocr_apply", 0, 0.046)
# In ``shared`` the edit of that line ends as a real rebuild, a redaction: the first recognised line touches it, the second does not.
REBUILD = op("text_edit", variant="rebuild")
# Two recognised lines inside the table; one inside it and one above it.
IN_THE_TABLE, ACROSS_ITS_EDGE = op("ocr_apply", 0, 0.4), op("ocr_apply", 0, 0.33)
UNDO, REDO, TABLE = op("undo"), op("redo"), op("table_delete")

# Recognised text is no part of the history, and a redaction takes what it covers for good (A4): the sequence and the number
# of recognised lines after each step.  Run with nothing masked: the first rows are the defects U2-1, 2, 3, 6 and 7 that A4 fixed.
RECOGNISED = {
    "alone": ("synthetic", [op("ocr_apply", 0, 0.5)], (2,)),
    "alone, encrypted": ("encrypted", [op("ocr_apply", 0, 0.5)], (2,)),
    "after an edit": ("synthetic", [op("text_edit", 0, 0.3), op("ocr_apply", 0, 0.5), UNDO, REDO], (0, 2, 2, 2)),
    "saved and moved": ("synthetic", [op("ocr_apply"), op("text_edit"), SAVE, op("tab_detach")], (2, 2, 2, 2)),
    "at 90 degrees": ("synthetic", [op("ocr_apply", 1, 0.5)], (2,)),
    "at 180 degrees": ("synthetic", [op("rotate", variant="180"), op("ocr_apply")], (0, 2)),
    "at 270 degrees": ("synthetic", [op("rotate", variant="270"), op("ocr_apply")], (0, 2)),
    "beside a table at 90 degrees": ("synthetic", [op("ocr_apply", 1, 0.912), op("table_delete", 1, 0.904)], (2, 2)),
    "beside a rebuild at 90 degrees": ("shared", [op("rotate"), OVER_THE_TEXT, REBUILD], (0, 2, 2)),
    "after a rotation": ("synthetic", [op("rotate"), op("ocr_apply"), UNDO, REDO], (0, 2, 2, 2)),
    "after a vector delete": ("synthetic", [op("vector_delete", 0, 0.4), op("ocr_apply", 0, 0.5), UNDO, REDO], (0, 2, 2, 2)),
    "moved unsaved": ("synthetic", [op("ocr_apply"), op("tab_detach"), SAVE, op("tab_detach")], (2, 2, 2, 2)),
    "read again": ("synthetic", [op("ocr_apply", 0, 0.5), op("ocr_apply", 0, 0.8)], (2, 2)),
    # redactions: gone for good, and nothing else is
    "under a rebuild": ("shared", [OVER_THE_TEXT, REBUILD, UNDO, REDO, UNDO], (2, 1, 1, 1, 1)),
    "read again before a rebuild is redone": ("shared", [REBUILD, UNDO, OVER_THE_TEXT, REDO, UNDO], (0, 0, 2, 1, 1)),
    "in a table": ("synthetic", [IN_THE_TABLE, TABLE, UNDO, REDO, UNDO], (2, 0, 0, 0, 0)),
    "in a table of the file": ("synthetic", [IN_THE_TABLE, REOPEN, TABLE, UNDO, REDO, UNDO], (2, 2, 0, 0, 0, 0)),
    "read again before a table delete is redone": ("synthetic", [IN_THE_TABLE, TABLE, UNDO, IN_THE_TABLE, REDO], (2, 0, 0, 2, 0)),
    "across the edge of a table": ("synthetic", [ACROSS_ITS_EDGE, TABLE, UNDO], (2, 1, 1)),
}

EVERY_OPERATION = [
    op("text_edit", 0, 0.3), op("vector_delete", 0, 0.4), op("table_delete"), op("rotate", 1),
    *[op("undo")] * 4, *[op("redo")] * 4, op("watermark", 0, 0.5), SAVE, REOPEN]


@cache
def _every_operation(case: str) -> dict:
    """``EVERY_OPERATION`` in the app, run once per case for the tests that read the result."""
    return run_sequence(case, EVERY_OPERATION, timeout=240)


def _skip_without(*cases: str) -> pytest.MarkDecorator:
    """Goes with ``needs_fixtures``: skipped where the source file of one of ``cases`` is missing."""
    return pytest.mark.skipif(not all(CASES[case].available for case in cases), reason="test_files/ is not in the repository")


MUST_HOLD = [
    # a fill under a pen the app does not know (its index says NaN): deleted and checked, not a harness error
    pytest.param("layout", [op("vector_delete", 0, 0.901), op("undo"), op("redo")],
                 marks=[pytest.mark.needs_fixtures, _skip_without("layout")]),
    # an edit in place whose new text has fewer letters than the old one and is wider
    pytest.param("streams", [op("rotate"), op("text_edit", 0, 0.411, "rebuild")],
                 marks=[pytest.mark.needs_fixtures, _skip_without("streams")]),
    # the save cleans the page that got the OCR text, and a fill that an empty clip hides goes: nothing the user can see
    pytest.param("layout", [op("ocr_apply", 0, 0.559), op("save_reopen", variant="save_as"), op("rotate")],
                 marks=[pytest.mark.needs_fixtures, _skip_without("layout")]),
    # every operation, undone and redone, then saved and read back
    ("synthetic", EVERY_OPERATION),
    # an encrypted file keeps its encryption dictionary through edits, a moved tab and two saves
    ("encrypted", [op("text_edit", 1, 0.3), op("table_delete"), op("tab_detach"), SAVE, op("rotate"), REOPEN]),
    ("encrypted_user", [op("text_edit", 0, 0.3), op("watermark", 1, 0.5), REOPEN, op("tab_detach"), REOPEN]),
    # a watermark keeps its look through saves, moves and turns, on an upright and on a turned page, and an update gives it a new one
    ("synthetic", [MARK, op("watermark", 1, 0.2), UPDATE, op("rotate"), op("save_reopen", variant="save_as"), op("tab_detach"), op("rotate", 1), REOPEN, UPDATE, SAVE]),
    # a watermark is a step of the history between edits: added, changed and removed, undone and redone, saved in between
    ("synthetic", [op("text_edit", 0, 0.3), MARK, op("rotate"), UPDATE, op("watermark", 0, 0.5, "remove"),
                   *[op("undo")] * 5, *[op("redo")] * 4, SAVE, op("undo"), op("redo"), op("redo"), REOPEN]),
    ("encrypted", [MARK, op("undo"), op("redo"), SAVE, op("undo"), REOPEN]),
    # an edit in place under a watermark, undone and redone: the copy that the page is drawn from follows
    ("synthetic", [MARK, op("text_edit", 0, 0.3), op("undo"), op("redo")]),
    ("synthetic", [MARK, op("undo"), op("tab_detach")]),
    # an edit of one page of two that share a content stream leaves the other one alone
    ("shared", [op("vector_delete", 0, 0.4), op("undo"), op("redo"), SAVE, op("undo"), REOPEN]),
    # recognised text stays where a path or the text under it is changed: a vector delete, an edit in place, one asked for
    # as a rebuild that the app carries out in place
    ("synthetic", OVER_THE_DIAGONAL),
    ("synthetic", [OVER_THE_TEXT, op("text_edit")]),
    ("synthetic", [OVER_THE_TEXT, op("text_edit", variant="rebuild")]),
    # the same request in a short cell: in place, longer than the old text, and held to the fidelity rules
    ("synthetic", [op("text_edit", 0, 0.5, "rebuild")]),
    # a recognition answer that lands after the page was turned is dropped, not misplaced
    ("synthetic", [Op("ocr_apply", 0, 0.5, "late"), op("rotate"), op("undo")]),
]


def _signature_of_the_unfiltered_run(case: str, ops: list[Op], **options) -> str | None:
    result = run_sequence(case, ops, no_known=True, timeout=240, **options)
    assert result["status"] != "harness", result.get("trace") or result.get("error")
    return signature(result)


@pytest.mark.parametrize("case, ops, expected", PINNED, ids=lambda v: v if isinstance(v, str) else "-".join(o.kind for o in v))
def test_a_defect_on_record_is_still_the_one_on_record(case, ops, expected):
    assert _signature_of_the_unfiltered_run(case, ops) == expected


def test_nothing_is_masked_that_no_pinned_sequence_shows():
    """The rows of ``PINNED`` turn red with the fix; then its entry in ``known.py`` has to go as well."""
    masked = {f"{code}/{kind}" for entry in KNOWN for code in entry.codes for kind in entry.kinds or ("any step",)}
    assert masked == {expected for _case, _ops, expected in PINNED}


def test_the_defects_on_record_are_counted_by_their_code():
    result = run_sequence("synthetic", PINNED[0][1], timeout=240)
    assert result["status"] == "ok", result
    assert {name.partition(" ")[0]: codes for name, codes in result["known"].items()} == {
        "U2-3": {"DIRTY_SPURIOUS_AFTER_WRITE/tab_detach": 1}, "U2-4": {"LEAK_WINDOWS/close": 1}}


@pytest.mark.parametrize("name", RECOGNISED)
def test_recognised_text_goes_only_with_what_is_redacted_and_then_for_good(name):
    case, ops, lines = RECOGNISED[name]
    result = run_sequence(case, ops, timeout=240, no_known=True, ignore={"LEAK_WINDOWS"} if op("tab_detach") in ops else ())
    assert result["status"] == "ok", result.get("trace") or result["violations"]
    assert [(row["state"], row["ocr"]) for row in result["steps"]] == [("applied", n) for n in lines]
    assert all(row["rebuilt"] for row, step in zip(result["steps"], ops) if step == REBUILD)  # not carried out in place


# Every route by which recognised text could be lost, kept or seen by the history: a defect on it is named.
OCR_FAULTS = [
    ("ocr_text_is_no_unsaved_change", "alone", "DIRTY_MISSING_OCR/ocr_apply"),
    ("ocr_text_is_no_unsaved_change", "alone, encrypted", "DIRTY_MISSING_OCR/ocr_apply"),
    ("history_sees_the_ocr_text", "after an edit", "HISTORY_REFUSED_AFTER_OCR/undo"),
    ("ocr_text_ignores_the_rotation", "at 90 degrees", "OCR_MISPLACED/ocr_apply"),
    ("ocr_text_ignores_the_rotation", "at 180 degrees", "OCR_MISPLACED/ocr_apply"),
    ("ocr_text_ignores_the_rotation", "at 270 degrees", "OCR_MISPLACED/ocr_apply"),
    ("rebuild_erases_the_drawings_around_it", "beside a rebuild at 90 degrees", "OUTSIDE_PIXELS/text_edit"),
    # a real loss: nothing redacted these lines
    ("a_redaction_takes_every_ocr_line", "under a rebuild", "OCR_LOST/text_edit"),
    ("a_redaction_takes_every_ocr_line", "across the edge of a table", "OCR_LOST/table_delete"),
    ("undo_drops_the_ocr_text", "after an edit", "OCR_LOST/undo"),
    ("a_restored_document_forgets_the_ocr_text", "after a rotation", "OCR_LOST/undo"),
    ("a_restored_document_forgets_the_ocr_text", "after a vector delete", "OCR_LOST/undo"),
    # a redaction that is none: a search still finds what it took, or finds it again
    ("a_redaction_leaves_the_ocr_text", "under a rebuild", "OCR_KEPT/text_edit"),
    ("a_redaction_leaves_the_ocr_text", "in a table", "OCR_KEPT/table_delete"),
    ("undo_brings_redacted_ocr_text_back", "under a rebuild", "OCR_BACK/undo"),
    ("undo_brings_redacted_ocr_text_back", "in a table of the file", "OCR_BACK/undo"),
    ("redo_leaves_newer_ocr_text", "read again before a rebuild is redone", "OCR_KEPT/redo"),
    ("redo_leaves_newer_ocr_text", "read again before a table delete is redone", "OCR_KEPT/redo"),
    ("rebuild_shows_the_ocr_text", "under a rebuild", "OCR_SHOWN/text_edit"),
]


@pytest.mark.parametrize("fault, name, expected", OCR_FAULTS)
def test_a_made_up_defect_of_recognised_text_is_named(fault, name, expected):
    """The same sequences hold without the defect: see the test above."""
    case, ops, _lines = RECOGNISED[name]
    assert _signature_of_the_unfiltered_run(case, ops, faults=(fault,)) == expected


# The undo of each kind of step while recognised text came since; that of a text edit on its own page is in ``RECOGNISED``.
ACROSS_OCR = [
    [op("vector_delete", 0, 0.4), op("ocr_apply", 0, 0.5), op("undo"), op("redo")],
    [op("table_delete"), op("ocr_apply", 0, 0.5), op("undo")],
    [op("text_edit", 0, 0.3), op("ocr_apply", 1, 0.5), op("undo")],
]


@pytest.mark.parametrize("ops", ACROSS_OCR, ids=lambda v: "-".join(o.kind for o in v))
def test_ocr_text_does_not_stop_the_other_undos(ops):
    result = run_sequence("synthetic", ops, timeout=240)
    assert result["status"] == "ok" and result["steps"][2]["state"] == "applied", result


@pytest.mark.parametrize("case, ops", MUST_HOLD, ids=lambda v: v if isinstance(v, str) else f"{len(v)}-steps")
def test_a_sequence_that_must_hold(case, ops):
    result = _every_operation(case) if ops is EVERY_OPERATION else run_sequence(case, ops, timeout=240)
    assert result["status"] == "ok", result.get("trace") or result["violations"]
    assert ops[0] not in (OVER_THE_DIAGONAL[0], OVER_THE_TEXT) or [r["state"] for r in result["steps"]] == ["applied"] * 2


@pytest.mark.parametrize("neighbour", ["recognised", "invisible", "visible"])
def test_a_rebuild_keeps_the_drawings_beside_the_edited_text(tmp_path, neighbour):
    """U2-7, by the model alone: a line that runs over the edited text and on, with a drawing under its far end.  The line
    is recognised text of the app, invisible text of another program, or text everybody sees."""
    import fitz

    from model.edit_commands import EditTextResult
    from model.pdf_model import PDFModel
    from model.text_commit.dto import is_real_fallback_commit
    from utils.ocr_types import OcrSpan

    doc = fitz.open()
    page = doc.new_page(width=420, height=300)
    page.insert_text((50, 100), "Edited", fontsize=12)
    if neighbour != "recognised":
        page.insert_text((45, 110), "neighbour-that-runs-on", fontsize=12, render_mode=3 if neighbour == "invisible" else 0)
    own, under, beside = fitz.Rect(60, 94, 70, 98), fitz.Rect(105, 103, 120, 108), fitz.Rect(300, 103, 315, 108)
    for rect in (own, under, beside):
        page.draw_rect(rect, width=0.5)
    doc.new_page(width=420, height=300)
    for key in ("Contents", "Resources"):  # a stream that two pages share: the app cannot edit it in place
        doc.xref_set_key(doc.page_xref(1), key, doc.xref_get_key(doc.page_xref(0), key)[1])
    doc.save(tmp_path / "drawings.pdf")
    doc.close()
    model = PDFModel()
    model.open_pdf(str(tmp_path / "drawings.pdf"))
    try:
        if neighbour == "recognised":
            model.apply_ocr_spans(1, [OcrSpan((90, 101, 236, 113), "neighbour-that-runs-on", 0.99)])
        model.ensure_page_index_built(1)
        (run,) = [r for r in model.block_manager.get_runs(0) if r.text.strip() == "Edited"]
        assert run.bbox.x1 < under.x0
        done = model.edit_text(
            1, fitz.Rect(run.bbox), "New", font="helv", size=12.0, color=(0.0, 0.0, 0.0), original_text=run.text,
            target_span_id=run.span_id, target_mode="run", allow_rebuild=True, confirm_fallback=lambda _chain: True)
        assert done is EditTextResult.SUCCESS and is_real_fallback_commit(model.last_commit_outcome)
        left = [fitz.Rect(d["rect"]) for d in model.doc[0].get_drawings()]
        assert "neighbour-that-runs-on" in model.doc[0].get_text()
        assert [any(abs(d.x0 - r.x0) < 1 for d in left) for r in (own, under, beside)] == [False, True, True]
    finally:
        model.close()


def test_every_operation_reaches_the_document():
    """A clean run proves nothing about an operation the app never carried out."""
    result = _every_operation("synthetic")
    detach = run_sequence("synthetic", [op("ocr_apply"), op("tab_detach")], timeout=240)
    done = {row["op"].partition("@")[0].partition(":")[0] for row in (*result["steps"], *detach["steps"]) if row["state"] == "applied"}
    assert done == set(KINDS)


FAULTS = {
    "undo_forgets_a_page": ([op("text_edit", 0, 0.3), op("undo")], "UNDO_PIXELS/undo"),
    "ocr_loses_a_line": ([op("ocr_apply", 0, 0.5)], "OCR_MISSING/ocr_apply"),
    "ocr_lands_on_two_pages": ([op("ocr_apply", 0, 0.5)], "OCR_STRAY/ocr_apply"),  # invisible, and a search finds it there
    "save_clears_the_watermarks": ([op("watermark", 0, 0.5), SAVE], "MARKS/save_reopen"),
    "never_dirty": ([op("rotate")], "DIRTY_MISSING/rotate"),
    "rotate_turns_the_neighbour": ([op("rotate")], "OTHER_PAGE_ROTATION/rotate"),
    "leaked_thread": ([], "LEAK_THREADS/close"),
    # text that is there, in its place, and no longer looks as it did
    "edit_shrinks_the_text": ([op("text_edit", 0, 0.3)], "EDIT_SIZE/text_edit"),
    "edit_lifts_the_baseline": ([op("text_edit", 0, 0.3)], "EDIT_BASELINE/text_edit"),
    "edit_swaps_the_font": ([op("text_edit", 0, 0.3)], "EDIT_FONT/text_edit"),
    # invisible, so nobody would notice; it also proves that the lines above lie inside the box
    "vector_delete_takes_the_ocr_text": (OVER_THE_DIAGONAL, "OCR_LOST/vector_delete"),
    "state_cannot_be_read": ([op("rotate")], "STATE_UNREADABLE/rotate"),
    "table_list_raises": ([op("table_delete")], "STEP_RAISED/table_delete"),
    # reported as done, recorded in the history, and not done
    "vector_delete_keeps_the_path": ([op("vector_delete", 0, 0.4)], "VECTOR_PATHS/vector_delete"),
    "table_delete_keeps_the_rules": ([op("table_delete")], "TABLE_RULES_KEPT/table_delete"),
    "watermark_is_not_drawn": ([op("watermark", 0, 0.5)], "MARK_NOT_DRAWN/watermark"),
    # the text and the page of the watermark are right, its look is not: in the list, on the page, in the file
    "add_ignores_the_watermark_style": ([MARK], "MARKS/watermark"),
    "update_ignores_the_watermark_style": ([MARK, UPDATE], "MARKS/watermark"),
    "rotate_restyles_the_watermarks": ([MARK, op("rotate", 1)], "MARKS/rotate"),
    "watermarks_are_drawn_aside": ([MARK], "MARK_MISDRAWN/watermark"),
    "watermarks_are_drawn_too_faint": ([MARK], "MARK_MISDRAWN/watermark"),
    "watermarks_are_drawn_askew": ([MARK], "MARK_MISDRAWN/watermark"),
    "the_file_stores_another_watermark_style": ([MARK, SAVE], "SAVED_MARKS/save_reopen"),
    "the_second_watermark_is_not_drawn": ([op("watermark", 0, 0.5), op("watermark", 0, 0.2)], "MARK_NOT_DRAWN/watermark"),
    # turned as asked, and part of the page is gone or beside its place: the history's own state is as wrong, so its undo is right
    "rotate_drops_the_drawings": ([op("rotate"), op("undo")], "ROTATE_PIXELS/rotate"),
    "rotate_shifts_the_page": ([op("rotate", 1)], "ROTATE_PIXELS/rotate"),
    # the document is right, a file it does not belong to any more, or that nobody saved, is not
    "save_as_destroys_the_old_file": ([op("rotate"), op("save_reopen", variant="save_as")], "FILE_TOUCHED/save_reopen"),
    "closing_empties_the_file": ([op("rotate")], "FILE_TOUCHED/close"),
    # invisible, so the copy looks right, and a search of it finds nothing
    "the_workers_miss_the_ocr_text": ([op("ocr_apply", 0, 0.5)], "STALE_WORKER/ocr_apply"),
    # a short cell: 125 of the page's 235,200 pixels
    "the_screen_keeps_the_old_page": ([op("text_edit", 0, 0.5, "rebuild")], "STALE_SCREEN/text_edit"),
}


def test_made_up_defects_are_caught_end_to_end():
    with ThreadPoolExecutor(3) as pool:
        seen = dict(zip(FAULTS, pool.map(
            lambda name: _signature_of_the_unfiltered_run("synthetic", FAULTS[name][0], faults=(name,)), FAULTS)))
    assert seen == {name: expected for name, (_ops, expected) in FAULTS.items()}


@pytest.mark.parametrize("case", ["synthetic", "encrypted"])
def test_a_watermark_list_that_comes_back_with_another_look_is_caught(case):
    """A save, a reopen and a moved tab take the list along; the page is drawn from it, so page and file agree with a wrong one."""
    for fault, step in (("save_restyles_the_watermarks", SAVE), ("reopen_restyles_the_watermarks", REOPEN), ("detach_restyles_the_watermarks", op("tab_detach"))):
        assert _signature_of_the_unfiltered_run(case, [MARK, step], faults=(fault,)) == f"MARKS/{step.kind}"


@pytest.mark.parametrize("variant", ["save", "save_as"])
def test_a_faint_change_in_the_file_is_caught_on_the_page_with_the_watermark_too(variant):
    result = run_sequence("synthetic", [MARK, op("save_reopen", variant=variant)], faults=("a_save_with_watermarks_darkens_the_fills",), timeout=240)
    assert [(v["code"], v["detail"].partition(":")[0]) for v in result["violations"]] == [("SAVED_PIXELS", "page 1"), ("SAVED_PIXELS", "page 2")], result


@pytest.mark.parametrize("ops", [
    [op("watermark", 0, 0.5), op("text_edit", 0, 0.3)], [op("watermark", 0, 0.5), op("rotate")],
    [op("watermark", 0, 0.5), op("table_delete")],
], ids=lambda v: "-".join(o.kind for o in v))
def test_an_old_image_of_a_page_with_a_watermark_is_caught(ops):
    """The app draws such a page from a copy that it keeps.  Out of date, it is wrong on the screen and in ``get_page_pixmap`` alike."""
    result = run_sequence("synthetic", ops, faults=("the_watermark_copy_is_never_renewed",), timeout=240)
    assert {v["signature"] for v in result["violations"]} == {f"STALE_IMAGE/{ops[-1].kind}", f"STALE_SCREEN/{ops[-1].kind}"}, result
    assert run_sequence("synthetic", ops, timeout=240)["status"] == "ok"


@pytest.mark.needs_fixtures
@_skip_without("office")
def test_recognised_text_on_a_page_outside_the_arena_is_caught():
    """The next page of ``office`` is one that no operation aims at."""
    found = _signature_of_the_unfiltered_run("office", [op("ocr_apply", 0, 0.5)], faults=("ocr_lands_on_two_pages",))
    assert found == "OCR_STRAY/ocr_apply"


@pytest.mark.needs_fixtures
@_skip_without("cad_rotated")
def test_a_rotation_that_leaves_a_blank_page_is_caught_where_there_is_no_text():
    ops = [op("rotate", variant="180"), SAVE]
    result = run_sequence("cad_rotated", ops, faults=("rotate_clears_the_page",), timeout=240)
    assert [v["signature"] for v in result["violations"]] == ["ROTATE_PIXELS/rotate", "ROTATE_PATHS/rotate"], result
    assert run_sequence("cad_rotated", ops, timeout=240)["status"] == "ok"


# One word or one path of a large page; the second edit of ``office`` finds its page drawn for certain.
SMALL_CHANGES = {
    "cad": [op("text_edit", 0, 0.3)], "cad_rotated": [op("vector_delete", 0, 0.8)], "streams": [op("text_edit", 0, 0.5)],
    "office": [op("text_edit", 0, 0.4, "rebuild"), op("text_edit", 0, 0.95, "rebuild")], "layout": [op("text_edit", 0, 0.3, "rebuild")]}


@pytest.mark.needs_fixtures
@_skip_without(*SMALL_CHANGES)
def test_a_screen_that_still_shows_the_old_page_is_caught_however_small_the_change():
    def found(case: str, *faults: str) -> str | None:
        return _signature_of_the_unfiltered_run(case, SMALL_CHANGES[case], faults=faults)

    with ThreadPoolExecutor(3) as pool:
        stale = dict(zip(SMALL_CHANGES, pool.map(lambda case: found(case, "the_screen_keeps_the_old_page"), SMALL_CHANGES)))
        right = dict(zip(SMALL_CHANGES, pool.map(found, SMALL_CHANGES)))
    assert stale == {case: f"STALE_SCREEN/{ops[0].kind}" for case, ops in SMALL_CHANGES.items()}
    assert right == dict.fromkeys(SMALL_CHANGES)


@pytest.mark.parametrize("fault, encrypted, encrypted_user", [
    ("save_drops_the_user_password", {"SAVED_ENCRYPTION", "SAVED_LOCK"}, {"SAVED_LOCK"}),
    ("save_changes_the_user_password", {"SAVED_LOCK"}, {"SAVED_LOCK", "SAVED_LOCKED"}),
    ("save_changes_the_owner_password", {"SAVED_LOCK", "SAVED_LOCKED"}, {"SAVED_LOCK"}),
])
def test_a_save_that_touches_a_password_is_caught(fault, encrypted, encrypted_user):
    """``encrypted`` is opened with the owner's password, ``encrypted_user`` with the user's: the other one still opens the file."""
    for case, codes in (("encrypted", encrypted), ("encrypted_user", encrypted_user)):
        result = run_sequence(case, [op("save_reopen", variant="save_as")], faults=(fault,), timeout=240)
        assert {v["code"] for v in result["violations"]} == codes, result


def test_a_made_up_defect_is_shrunk_to_its_cause():
    noise = [op("rotate", 1), op("watermark", 1, 0.2), op("text_edit", 0, 0.3), op("undo")]
    small = shrink_failure("synthetic", noise, "UNDO_PIXELS/undo", max_runs=25, faults=("undo_forgets_a_page",), timeout=240)
    assert [o.kind for o in small.ops] == ["text_edit", "undo"] and not small.exhausted


def test_a_failure_of_the_harness_is_not_a_failure_of_the_app():
    result = run_sequence("synthetic", [], faults=("no such fault",), timeout=240)
    assert result["status"] == "harness" and signature(result) is None


def test_an_edit_in_place_goes_through_the_verified_preview_as_in_the_app():
    """No verified preview, no request: the app keeps Apply disabled.  The refusal carries the app's own reason."""
    result = run_sequence("shared", [op("text_edit", 0, 0.3)], timeout=240)
    assert [(row["state"], row["note"]) for row in result["steps"]] == [
        ("refused", "preview refused: shared_content_stream")], result


PUMP = """
from PySide6.QtCore import QObject, QThread
from PySide6.QtWidgets import QApplication
from scripts.seqfuzz.driver import Driver
app = QApplication([])
gone, told = [], []
o = QObject()
o.destroyed.connect(lambda: gone.append(1))
o.deleteLater()
t = QThread()
t.finished.connect(lambda: told.append(1))
t.start(); t.quit(); t.wait()
t.deleteLater()
Driver._pump(None)
assert gone, "deleteLater() was not carried out"
assert told, "the thread was deleted before its owner heard that it ended"
"""


def test_the_pump_runs_deferred_deletes_and_keeps_the_order_of_events():
    """Without the first every object the app lets go of looks leaked; without the second an OCR run never ends."""
    done = subprocess.run([sys.executable, "-c", PUMP], cwd=ROOT, env={**os.environ, "QT_QPA_PLATFORM": "offscreen"},
                          capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr[-500:]


def test_encrypted_cases_are_encrypted_from_the_first_byte(tmp_path):
    for name in ("encrypted", "encrypted_user"):
        data = CASES[name].make(tmp_path / f"{name}.pdf").read_bytes()
        assert b"/Encrypt" in data and b"plain words" not in data
