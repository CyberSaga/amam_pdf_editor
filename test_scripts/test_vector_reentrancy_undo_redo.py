"""Card B7 class check, group undo_redo: Undo and Redo through the toolbar actions (harness: vector_reentrancy_harness.py)."""

from __future__ import annotations

import pytest

from vector_reentrancy_harness import FAULTS, GROUPS, PHASES, check_fault, check_serial

ENTRIES = GROUPS["undo_redo"]


@pytest.mark.parametrize("phase", PHASES)
@pytest.mark.parametrize("entry", ENTRIES)
def test_vector_transaction_matches_serial_outcome_under_reentrant_delivery(qapp, monkeypatch, tmp_path, entry, phase):
    check_serial(qapp, monkeypatch, tmp_path, entry, phase)


@pytest.mark.parametrize("fault", [f for f in FAULTS if f != "none"])
@pytest.mark.parametrize("entry", ENTRIES)
def test_a_failure_at_every_publish_step_ends_as_the_serial_rollback_does(qapp, monkeypatch, tmp_path, entry, fault):
    check_fault(qapp, monkeypatch, tmp_path, entry, fault)
