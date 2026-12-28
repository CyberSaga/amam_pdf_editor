"""B7 drafts 6a (design 4.2-7): the verified Undo AND Redo of a vector delete as the TRANSACTION of the reentrancy class
check (harness: vector_reentrancy_harness.py; there undo/redo are only delivered receivers).  The step pumps at every
slot of its verification pass (``HISTORY_YIELD_MS = 0``); every harness entry is delivered at an intermediate and at
the final yield, the invariants are checked right there (the receivers read the complete preceding revision), and the
end state equals the serial run (two documents, one window).

6a Carbon slice review 2: the history is seeded so the OTHER direction has a step to take while this one runs (an
undo entry during a Redo, a redo entry during an Undo), and the toolbar actions are refreshed and asserted enabled
before the step: a disabled QAction ignores ``trigger()``, which made the undo/redo entries no-ops."""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import main  # noqa: E402
from controller.session_transfer import SessionTransferPayload  # noqa: E402
from model.edit_commands import SnapshotCommand  # noqa: E402
from model.object_requests import VectorSelectionQuery  # noqa: E402
from model.vector_paths.edit import plan_delete  # noqa: E402
from model.vector_paths.scan import scan_page  # noqa: E402
from vector_reentrancy_harness import (  # noqa: E402
    DEFERRED_ENTRIES,
    ENTRIES,
    _ROTATED,
    _fire,
    _make_pdf,
    _outcome,
    _pump,
    _rotate_page_2,
    _tiny_pdf_bytes,
)

SQUARE_OP = b"150 160 40 40 re f"


def _square_present(model) -> bool:
    return SQUARE_OP in b"".join(model.doc.xref_stream(x) for x in model.doc[0].get_contents())


def _run(qapp, monkeypatch, tmp_path: Path, entry: str | None, phase: str, direction: str, *, fire_after: bool = False):
    from model.vector_paths import history

    monkeypatch.setenv("PDF_EDITOR_RENDER_WORKER", "thread")
    monkeypatch.setattr(history, "HISTORY_YIELD_MS", 0)
    path_a = _make_pdf(tmp_path / "a.pdf", 3)
    if entry in _ROTATED:  # B7 step 7 (D57): the index build of a rotated page writes its /Rotate
        _rotate_page_2(path_a, _ROTATED[entry])
    path_b = _make_pdf(tmp_path / "b.pdf", 2)
    path_c = tmp_path / "c.pdf"
    path_c.write_bytes(_tiny_pdf_bytes())
    startup = main.run(argv=[path_a, path_b], start_event_loop=False)
    controller, view, model = startup["controller"], startup["view"], startup["model"]
    monkeypatch.setattr("controller.pdf_controller.show_error", lambda *a, **k: None)
    try:
        _pump(qapp)
        sid_a, sid_b = model.find_session_by_path(path_a), model.find_session_by_path(path_b)
        controller._switch_to_session_id(sid_a)
        _pump(qapp)
        cm = model.command_manager
        base = model._capture_doc_snapshot()
        cm.record(SnapshotCommand(model, "prior_kept", [0], base, base, "prior_kept"))  # an Undo during a Redo takes it
        streams, frame, _capture = model.vector_page_source(1)
        model.install_vector_index(1, scan_page(list(streams), frame))
        info = model.vector_select(VectorSelectionQuery(1, (170.0, 220.0, 170.0, 220.0), 1.0, "click", "replace"))
        assert model.record_vector_delete(plan_delete(*model.vector_plan_inputs(info.token)), info.token) is not None
        if direction == "undo":  # a Redo during the Undo has a step to take: one plain command, undone
            after = model._capture_doc_snapshot()
            cm.record(SnapshotCommand(model, "prior_undone", [0], after, after, "prior_undone"))
            cm.undo()
        else:  # the Redo's step: the delete, undone serially first
            controller.undo()
            _pump(qapp)
            assert _square_present(model)
        controller._update_undo_redo_tooltips()
        assert view._action_undo.isEnabled() and view._action_redo.isEnabled()  # trigger() reaches the controller
        ctx = SimpleNamespace(
            controller=controller, view=view, model=model, qapp=qapp, sid_a=sid_a, index_b=1, path_b=path_b,
            payload=SessionTransferPayload(
                snapshot_bytes=path_c.read_bytes(), source_path=str(path_c), saved_path=None, display_name="c.pdf",
                dirty=False, current_page=0, scale=1.0, color_profile="sRGB",
            ),
        )
        if entry == "stale_index_drain_rotated":  # only a page that was built once can go stale
            assert model.ensure_page_index_built(2) and model.block_manager.page_state(1) == "clean"
        doc_a = model.doc
        square_before = _square_present(model)
        counts = (cm.undo_count, cm.redo_count)
        failures: list[str] = []
        yields = [0, 0]  # all yields, final ones
        real_pump = controller._vector_pump

        def invariants() -> None:
            if model.get_active_session_id() != sid_a:
                failures.append("the active session changed inside the step")
            if model.doc is not doc_a or _square_present(model) != square_before:
                failures.append("a receiver did not read the complete preceding revision")
            if sid_b not in model.session_ids or len(model.session_ids) != 2:
                failures.append("a session was closed or added inside the step")
            if not model.write_gate.active:
                failures.append("the lease was dropped inside the step")
            if (cm.undo_count, cm.redo_count) != counts:
                failures.append("history moved inside the step")

        def pump(done: int, total: int) -> None:
            yields[0] += 1
            final = done == total
            yields[1] += final
            due = (phase == "mid" and yields[0] == 2 and not final) or (phase == "final" and final and yields[1] == 1)
            if entry and not fire_after and due:
                try:
                    _fire(entry, ctx)
                    invariants()
                except Exception as exc:  # noqa: BLE001 - keep the evidence
                    failures.append(f"{type(exc).__name__}: {exc}")
            real_pump(done, total)

        monkeypatch.setattr(controller, "_vector_pump", pump)
        getattr(controller, direction)()
        assert yields[0] >= 3, yields  # the verification pass really pumped
        stepped = _square_present(model) != square_before  # before any later entry runs
        if fire_after and entry:
            _fire(entry, ctx)
        out = _outcome(ctx, settle=True)
        out["stepped"] = stepped
        return out, failures
    finally:
        for sid in list(model.session_ids):
            model.activate_session(sid)
            model.command_manager.mark_saved()
            model.tools.ocr.on_session_saved(sid)  # OCR text alone makes a session dirty (A4)
            model.edit_count = 0
            model.secure_save_required = False
        if view.isVisible():
            view.close()
        _pump(qapp)
        qapp.setStyleSheet("")


_SERIAL: dict[tuple, dict] = {}  # one serial baseline serves every non-deferred entry of a direction


def _serial(qapp, monkeypatch, tmp_path, entry, phase, direction):
    deferred = entry in DEFERRED_ENTRIES
    key = (entry if deferred else None, phase if deferred else None, direction)
    if key not in _SERIAL:
        (tmp_path / "se").mkdir()
        _SERIAL[key], _ = _run(
            qapp, monkeypatch, tmp_path / "se", entry if deferred else None, phase, direction, fire_after=deferred,
        )
    return _SERIAL[key]


@pytest.mark.parametrize("direction", ["undo", "redo"])
@pytest.mark.parametrize("phase", ["mid", "final"])
@pytest.mark.parametrize("entry", ENTRIES)
def test_the_verified_step_matches_the_serial_outcome_under_reentrant_delivery(
    qapp, monkeypatch, tmp_path, entry, phase, direction,
):
    (tmp_path / "re").mkdir()
    reentrant, failures = _run(qapp, monkeypatch, tmp_path / "re", entry, phase, direction)
    assert failures == []
    assert reentrant["stepped"] and reentrant == _serial(qapp, monkeypatch, tmp_path, entry, phase, direction)
