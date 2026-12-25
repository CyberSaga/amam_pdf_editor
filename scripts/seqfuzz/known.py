"""Defects that are already on record.  A run counts them and goes on; it stops at anything else.

An entry matches one violation signature, and the signature names the cause (see ``refmodel``).  Add an entry only with
the regression test that pins the defect; remove it with the fix, or the fix's own regressions go unseen
(``test_u2_seqfuzz_regressions.py`` is red for an entry that no pinned sequence reproduces)."""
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
    Known("U2-3 a moved tab without unsaved changes arrives as unsaved", frozenset({"DIRTY_SPURIOUS_AFTER_WRITE"}),
          frozenset({"tab_detach"}), "plans/u2-sequence-fuzz-report.md"),
    Known("U2-4 a closed window opened by a moved tab stays in memory", frozenset({"LEAK_WINDOWS"}), frozenset({"close"}),
          "plans/u2-sequence-fuzz-report.md"),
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
