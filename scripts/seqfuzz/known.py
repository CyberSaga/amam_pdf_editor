"""Defects that are already on record.  A run counts them and goes on; it stops at anything else.

An entry matches one violation signature, and the signature names the cause (see ``refmodel``).  Add an entry only with
the regression test that pins the defect; remove it with the fix, or the fix's own regressions go unseen."""
from __future__ import annotations

from dataclasses import dataclass

from scripts.seqfuzz.refmodel import Violation


@dataclass(frozen=True)
class Known:
    name: str
    codes: frozenset[str]
    kinds: frozenset[str]  # empty = any step
    where: str


KNOWN: tuple[Known, ...] = (
    Known("U2-1 OCR text is not an unsaved change", frozenset({"DIRTY_MISSING_OCR"}), frozenset(),
          "plans/u2-sequence-fuzz-report.md"),
    Known("U2-2 OCR on a page blocks the undo of an earlier text edit there", frozenset({"HISTORY_REFUSED_AFTER_OCR"}),
          frozenset({"undo", "redo"}), "plans/ocr-layer-survives-undo-design-astra.md"),
    Known("U2-3 a moved tab without unsaved changes arrives as unsaved", frozenset({"DIRTY_SPURIOUS_AFTER_WRITE"}),
          frozenset({"tab_detach"}), "plans/u2-sequence-fuzz-report.md"),
    Known("U2-4 a closed window opened by a moved tab stays in memory", frozenset({"LEAK_WINDOWS"}), frozenset({"close"}),
          "plans/u2-sequence-fuzz-report.md"),
    # A table delete beside such a line takes letters of it.  No other step may take recognised text at all.
    Known("U2-6 OCR text on a turned page is written at the wrong size and place", frozenset({"OCR_MISPLACED_TURNED", "OCR_LOST_MISPLACED"}),
          frozenset({"ocr_apply", "table_delete"}), "plans/u2-sequence-fuzz-report.md"),
    Known("U2-7 a rebuild erases drawings under the recognised text that lies on the edited text", frozenset({"REBUILD_ERASED_UNDER_OCR"}),
          frozenset({"text_edit"}), "plans/u2-sequence-fuzz-report.md"),
)


def count(counts: dict[str, dict[str, int]], name: str, violation: Violation) -> None:
    """Counted by signature: a name alone would not show what was let through under it."""
    row = counts.setdefault(name, {})
    row[violation.signature] = row.get(violation.signature, 0) + 1


def known(violation: Violation) -> str | None:
    for entry in KNOWN:
        if violation.code in entry.codes and (not entry.kinds or violation.kind in entry.kinds):
            return entry.name
    return None
