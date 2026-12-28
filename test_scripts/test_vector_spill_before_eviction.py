"""B7 drafts 6b step (vi) (plans/b7-drafts-6b-design.md rev 3, 2.7; tests 6, 7, 14, 16): spill before eviction.

When a vector delete's record (``CommandManager.prepare_record``) or a redo's stack move (``prepare_step``) would push
the history's RAM over the undo budget, the new command's RAM boundaries are written to FILE revisions first, inside
the private preparation, and older commands are evicted only if the total still exceeds the budget.  Order: dedup (RAM
form), then the budget decision on the deduped total, then the spill (its before-image un-aliased), dedup again (a
FILE boundary with a FILE neighbour, by hash and metadata; a mixed pair never), then trim.  A redo never changes the
live command: a CLONE with FILE revisions goes on the draft's undo stack.  The spill is written only when the FILE rung
is allowed for the session; every file is reserved before it is written and released by the attempt; a spill that
cannot be written leaves the command in RAM and today's rule applies; an allocation failure is the attempt's (restart
on FILE, or MEMORY there).  New names are reached inside each test, so a tree without them fails per test.  Model
layer, no Qt.
"""

from __future__ import annotations

import errno
import sys
from pathlib import Path

import fitz
import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from model import doc_bytes  # noqa: E402
from model import edit_commands  # noqa: E402
from model.edit_commands import (  # noqa: E402
    CommandManager,
    HistoryStepRefused,
    HistoryStepStale,
    SnapshotCommand,
    revision_hash,
    revision_size,
)
from model.object_op_refusal import ObjectOpRefusal  # noqa: E402
from model.object_requests import VectorSelectionQuery  # noqa: E402
from model.pdf_model import PDFModel  # noqa: E402
from model.vector_paths.edit import plan_delete  # noqa: E402
from test_scripts.test_vector_history_candidate import (  # noqa: E402
    LINE,
    SQUARE,
    _delete,
    _fitz_pdf,
    _index,
    _open,
    _page_stream,
    _state,
)

LINE_POINT = (70.0, 30.0)  # the black line of BODY
OOM_TEXT = "realloc (43046721 bytes) failed"
STALE = ObjectOpRefusal.VECTOR_SELECTION_STALE
HISTORY_MEMORY = ObjectOpRefusal.VECTOR_HISTORY_MEMORY


def _oom() -> BaseException:
    return fitz.mupdf.FzErrorSystem(OOM_TEXT)  # probe P-1: MuPDF's native allocation failure


def _is_file(revision) -> bool:
    from model.edit_commands import FileRevision

    return isinstance(revision, FileRevision)


def _is_ram(revision) -> bool:
    return bool(getattr(revision, "is_ram", False))


def _hist_files(model: PDFModel) -> list[str]:
    root = Path(model.temp_dir.name)
    return sorted(p.name for p in root.iterdir() if p.name.startswith("hist_")) if root.exists() else []


def _files_of(*commands) -> list[str]:
    return sorted({Path(b.file_path).name for c in commands for b in c.stored_boundaries() if _is_file(b)})


def _key(revision) -> tuple[int, bytes]:
    return revision_size(revision), revision_hash(revision)


def _try_delete(model: PDFModel, point: tuple[float, float]):
    """A delete that may be refused: the command, or None."""
    if model.vector_index(1) is None:
        _index(model)
    info = model.vector_select(VectorSelectionQuery(1, (*point, *point), 1.0, "click", "replace"))
    assert info is not None and info.count == 1
    plan = plan_delete(*model.vector_plan_inputs(info.token))
    return model.record_vector_delete(plan, info.token)


def _refusal(model: PDFModel):
    return None if model.last_object_op_refusal is None else model.last_object_op_refusal.reason


def _tight_budget(cm: CommandManager, first) -> int:
    """A budget the first delete fits and the second only fits with its boundaries off RAM: the second delete adds one
    new digest table (its before-table and sidecar dedup with the first's) and its two document boundaries."""
    budget = cm._unique_byte_total() + 2 * revision_size(first.vector_digest_after)
    cm.MAX_UNDO_STACK_BYTES = budget
    return budget


def _refuse_admission_once(monkeypatch, cm: CommandManager) -> list[int]:
    """``check_prepared`` on the live manager raises "the history moved" once (admission refuses STALE)."""
    calls: list[int] = []
    real = cm.check_prepared

    def once(prepared):
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("the history moved while the record was prepared")
        return real(prepared)

    monkeypatch.setattr(cm, "check_prepared", once)
    return calls


# ---- design test 7: two consecutive oversized deletes keep the older command -------------------------------------------
def test_two_consecutive_oversized_deletes_keep_the_older_command(tmp_path):
    model, _ = _open(tmp_path, _fitz_pdf())
    try:
        cm = model.command_manager
        first = _delete(model)
        ram_first = (first._before_bytes, first._after_bytes)
        budget = _tight_budget(cm, first)
        reference_before = _key(first._after_bytes)
        second = _delete(model, LINE_POINT)
        assert cm._undo_stack == [first, second]  # the older command was NOT evicted
        assert (first._before_bytes, first._after_bytes) == ram_first and all(map(_is_ram, ram_first))
        assert _is_file(second._before_bytes) and _is_file(second._after_bytes)
        assert cm._unique_byte_total() <= budget  # the RAM total is under the budget
        # the spilled before-image holds the content the RAM neighbour holds, but is no alias of it (2.7 B-6)
        assert second._before_bytes is not first._after_bytes and _key(second._before_bytes) == reference_before
        assert _hist_files(model) == _files_of(second)
        assert cm.undo() and LINE in _page_stream(model) and SQUARE not in _page_stream(model)
        assert cm.undo() and SQUARE in _page_stream(model)
        assert cm.redo() and cm.redo() and LINE not in _page_stream(model)
    finally:
        model.close()


# ---- 5vi review F2: the budget decision sees what survives the count trim ------------------------------------------------
def test_a_command_that_fits_once_the_count_trim_drops_its_neighbours_does_not_spill(tmp_path):
    model, _ = _open(tmp_path, _fitz_pdf())
    try:
        cm = model.command_manager
        _delete(model)
        alone = cm._unique_byte_total()
        cm.MAX_UNDO_STACK_SIZE = 1
        cm.MAX_UNDO_STACK_BYTES = alone + 64  # the second delete alone fits; both together do not
        second = _delete(model, LINE_POINT)
        assert cm._undo_stack == [second]
        assert _is_ram(second._before_bytes) and _is_ram(second._after_bytes) and _hist_files(model) == []
    finally:
        model.close()


# ---- design test 16: dedup first, then the budget decision on the deduped total -----------------------------------------
def test_the_budget_decision_counts_the_deduped_total(tmp_path):
    def run(name: str, budget: int | None):
        sub = tmp_path / name
        sub.mkdir()
        model, _ = _open(sub, _fitz_pdf())
        cm = model.command_manager
        first = _delete(model)
        if budget is not None:
            cm.MAX_UNDO_STACK_BYTES = budget
        second = _delete(model, LINE_POINT)
        return model, cm, first, second

    model, cm, first, second = run("measure", None)
    try:
        assert second._before_bytes is first._after_bytes  # the RAM pair deduplicated
        deduped = cm._unique_byte_total()
    finally:
        model.close()
    model, cm, first, second = run("fits", deduped)
    try:  # the deduped total fits: nothing spills, nothing is evicted
        assert cm._undo_stack == [first, second] and second._before_bytes is first._after_bytes
        assert all(_is_ram(b) for b in (*first.stored_boundaries(), *second.stored_boundaries()))
        assert _hist_files(model) == []
    finally:
        model.close()
    model, cm, first, second = run("over", deduped - 1)
    try:  # one byte over: the new command spills, the older one stays
        assert cm._undo_stack == [first, second]
        assert _is_file(second._before_bytes) and _is_file(second._after_bytes)
        assert _is_ram(first._after_bytes) and second._before_bytes is not first._after_bytes
    finally:
        model.close()


# ---- design test 7: FILE boundaries dedup by hash; differing metadata does not ------------------------------------------
def test_consecutive_spills_share_one_file_boundary_by_hash(tmp_path):
    model, _ = _open(tmp_path, _fitz_pdf())
    try:
        cm = model.command_manager
        cm.MAX_UNDO_STACK_BYTES = 1000  # each delete alone exceeds it (two ~800-byte boundaries plus its tables)
        first = _delete(model)
        assert _is_file(first._before_bytes) and _is_file(first._after_bytes)  # spilled although alone
        second = _delete(model, LINE_POINT)
        assert cm._undo_stack == [first, second]
        assert _is_file(second._after_bytes)
        assert second._before_bytes is first._after_bytes  # FILE with FILE, by (size, hash) and metadata
        model._sweep_history_files(collect=True)
        assert _hist_files(model) == _files_of(first, second) and len(_hist_files(model)) == 3  # no orphan left
        assert cm.undo() and cm.undo() and SQUARE in _page_stream(model) and LINE in _page_stream(model)
    finally:
        model.close()


def test_differing_metadata_does_not_dedup_file_boundaries(tmp_path, monkeypatch):
    model, _ = _open(tmp_path, _fitz_pdf())
    try:
        cm = model.command_manager
        cm.MAX_UNDO_STACK_BYTES = 1000
        first = _delete(model)
        real = PDFModel.capture_page_state

        def other_state(self):
            state = real(self)
            return {**state, "OtherTool": (1,)} if isinstance(state, dict) else state

        monkeypatch.setattr(PDFModel, "capture_page_state", other_state)
        second = _delete(model, LINE_POINT)
        assert _is_file(second._before_bytes) and _is_file(first._after_bytes)
        assert _key(second._before_bytes) == _key(first._after_bytes)  # the same content...
        assert second._before_bytes is not first._after_bytes  # ...but other bookkeeping: two boundaries
        assert second._before_bytes.file_path != first._after_bytes.file_path
    finally:
        model.close()


# ---- design test 14: a redo never changes the live command; refused at admission, nothing of it remains -----------------
def test_a_spilled_redo_refused_at_admission_leaves_the_live_command_and_then_works(tmp_path, monkeypatch):
    model, _ = _open(tmp_path, _fitz_pdf())
    try:
        cm = model.command_manager
        first = _delete(model)
        second = _delete(model, LINE_POINT)
        assert cm.undo()
        ram_second = (second._before_bytes, second._after_bytes)
        _tight_budget(cm, first)
        calls = _refuse_admission_once(monkeypatch, cm)
        before = _state(model)
        with pytest.raises(HistoryStepStale):
            cm.redo()
        assert calls == [1]
        assert _state(model) == before
        assert cm._redo_stack[-1] is second and (second._before_bytes, second._after_bytes) == ram_second
        assert second._before_bytes is ram_second[0] and second._after_bytes is ram_second[1]
        assert all(map(_is_ram, ram_second)) and _hist_files(model) == []  # the refused spill's files are swept
        assert cm.redo()
        top = cm._undo_stack[-1]
        assert cm._undo_stack[0] is first and top is not second and type(top) is type(second)  # a CLONE
        assert _is_file(top._before_bytes) and _is_file(top._after_bytes)
        assert top.vector_digest_after is second.vector_digest_after and top.exact_after is second.exact_after
        assert second._before_bytes is ram_second[0] and second._after_bytes is ram_second[1]  # the live one: unchanged
        assert LINE not in _page_stream(model) and _hist_files(model) == _files_of(top)
        assert cm.undo() and LINE in _page_stream(model) and cm._redo_stack[-1] is top
    finally:
        model.close()


def test_a_spilled_redo_back_to_the_saved_state_reads_clean(tmp_path):
    model, _ = _open(tmp_path, _fitz_pdf())
    try:
        cm = model.command_manager
        first = _delete(model)
        _delete(model, LINE_POINT)
        cm.mark_saved()
        assert cm.undo() and cm.has_pending_changes()
        _tight_budget(cm, first)
        assert cm.redo()
        assert _is_file(cm._undo_stack[-1]._after_bytes)  # the redo spilled (a clone is on the stack)
        assert not cm.has_pending_changes()  # the saved marker follows the clone
        assert cm.undo() and cm.has_pending_changes()
    finally:
        model.close()


# ---- design test 6: a refused publication after a private spill and a scratch eviction of a FILE-backed command ---------
def test_a_refused_delete_after_a_spill_and_a_scratch_eviction_keeps_every_live_file(tmp_path, monkeypatch):
    model, _ = _open(tmp_path, _fitz_pdf())
    try:
        cm = model.command_manager
        cm.MAX_UNDO_STACK_BYTES = 1000
        first = _delete(model)
        live_files = _files_of(first)
        assert len(live_files) == 2  # FILE-backed by its own spill
        cm.MAX_UNDO_STACK_SIZE = 1  # the scratch record evicts ``first``
        _refuse_admission_once(monkeypatch, cm)
        assert _try_delete(model, LINE_POINT) is None and _refusal(model) == STALE
        assert cm._undo_stack == [first] and _files_of(first) == live_files
        assert _hist_files(model) == live_files  # the refused spill's files are gone, the live ones all exist
        assert cm.undo() and SQUARE in _page_stream(model)
        assert cm.redo() and SQUARE not in _page_stream(model)
    finally:
        model.close()


# ---- 2.7 / 2.4: no spill where the FILE rung is refused; today's rule applies -------------------------------------------
@pytest.mark.parametrize("refusal", ["tainted", "fallback_temp_dir"])
def test_a_session_where_file_is_refused_does_not_spill(tmp_path, refusal):
    model, _ = _open(tmp_path, _fitz_pdf())
    try:
        cm = model.command_manager
        first = _delete(model)
        _tight_budget(cm, first)
        second = _delete(model, LINE_POINT)
        assert cm._undo_stack == [first, second] and _is_file(second._after_bytes)  # this tab may spill
        _open(tmp_path, _fitz_pdf(), name="b.pdf", model=model)
        if refusal == "tainted":
            model.note_encrypted_content()
        else:
            model._temp_dir_is_fallback = True
        assert not model.file_rung_allowed(model.get_active_session_id())
        cm_b = model.command_manager
        assert cm_b is not cm
        spilled = _hist_files(model)
        first_b = _delete(model)
        _tight_budget(cm_b, first_b)
        second_b = _delete(model, LINE_POINT)
        assert cm_b._undo_stack == [second_b]  # today's rule: the older command is evicted
        assert all(map(_is_ram, second_b.stored_boundaries())) and _hist_files(model) == spilled  # nothing written
    finally:
        model.close()


# ---- 2.7: a spill that cannot be written leaves the command in RAM, today's rule; no refusal, no latch change ------------
@pytest.mark.parametrize("fault", ["disk_full", "rehash"])
def test_a_spill_that_cannot_be_written_stays_in_ram(tmp_path, monkeypatch, fault):
    model, _ = _open(tmp_path, _fitz_pdf())
    try:
        sid = model.get_active_session_id()
        cm = model.command_manager
        first = _delete(model)
        _tight_budget(cm, first)
        calls: list[int] = []
        if fault == "disk_full":
            def failing(*_args, **_kwargs):
                calls.append(1)
                raise OSError(errno.ENOSPC, "No space left on device")

            monkeypatch.setattr(doc_bytes, "write_private_bytes", failing)
        else:
            def failing_hash(*_args, **_kwargs):
                calls.append(1)
                raise OSError(errno.EIO, "read error")

            monkeypatch.setattr(doc_bytes, "hash_private_file", failing_hash)
        second = _delete(model, LINE_POINT)
        assert calls == [1]  # the spill was tried, failed at its first boundary, and nothing else was written
        assert _refusal(model) is None and LINE not in _page_stream(model)  # the delete published
        assert cm._undo_stack == [second] and all(map(_is_ram, second.stored_boundaries()))  # today's rule
        assert not model.file_rung_latched(sid)
        model._sweep_history_files(collect=True)
        assert _hist_files(model) == []  # no hist_ or .part left
    finally:
        model.close()


def test_a_spill_that_fails_half_way_discards_the_written_boundary(tmp_path, monkeypatch):
    model, _ = _open(tmp_path, _fitz_pdf())
    try:
        cm = model.command_manager
        first = _delete(model)
        _tight_budget(cm, first)
        calls: list[int] = []
        real = doc_bytes.write_private_bytes

        def second_fails(data, path):
            calls.append(1)
            if len(calls) == 2:  # the before-image was written; the after-image hits a full disk
                raise OSError(errno.ENOSPC, "No space left on device")
            return real(data, path)

        monkeypatch.setattr(doc_bytes, "write_private_bytes", second_fails)
        second = _delete(model, LINE_POINT)
        assert calls == [1, 1] and _refusal(model) is None and LINE not in _page_stream(model)
        assert cm._undo_stack == [second] and all(map(_is_ram, second.stored_boundaries()))  # today's rule
        assert _hist_files(model) == []  # the written before-image was retired and swept by the entry
    finally:
        model.close()


# ---- 2.3 / 2.7: an allocation failure while spilling is the attempt's -------------------------------------------------------
def _oom_in_spill(monkeypatch) -> list[int]:
    calls: list[int] = []

    def failing(*_args, **_kwargs):
        calls.append(1)
        raise _oom()

    monkeypatch.setattr(edit_commands, "write_file_revision", failing)
    return calls


def test_an_allocation_failure_while_spilling_a_delete_restarts_it_on_file(tmp_path, monkeypatch):
    model, _ = _open(tmp_path, _fitz_pdf())
    try:
        sid = model.get_active_session_id()
        cm = model.command_manager
        first = _delete(model)
        _tight_budget(cm, first)
        calls = _oom_in_spill(monkeypatch)
        second = _delete(model, LINE_POINT)
        assert calls == [1]  # the RAM attempt's spill ran out of memory; the FILE rung has no RAM boundary to spill
        assert _is_file(second._before_bytes) and _is_file(second._after_bytes)
        assert model.file_rung_latched(sid) and cm._undo_stack == [first, second]
        assert LINE not in _page_stream(model)
    finally:
        model.close()


def test_an_allocation_failure_while_spilling_a_redo_on_the_file_rung_is_memory(tmp_path, monkeypatch):
    model, _ = _open(tmp_path, _fitz_pdf())
    try:
        cm = model.command_manager
        first = _delete(model)
        second = _delete(model, LINE_POINT)
        assert cm.undo()
        ram_second = (second._before_bytes, second._after_bytes)
        _tight_budget(cm, first)
        calls = _oom_in_spill(monkeypatch)
        before = _state(model)
        with pytest.raises(HistoryStepRefused) as info:
            cm.redo()
        assert type(info.value) is HistoryStepRefused and info.value.reason == HISTORY_MEMORY
        assert calls == [1, 1]  # RAM rung, then once on FILE: no third attempt
        assert _state(model) == before and cm._redo_stack[-1] is second
        assert (second._before_bytes, second._after_bytes) == ram_second
        model._sweep_history_files(collect=True)
        assert _hist_files(model) == []
    finally:
        model.close()


# ---- D48 U2: every spill file is reserved before it is written --------------------------------------------------------------
def test_a_sweep_during_the_spill_keeps_the_reserved_files(tmp_path, monkeypatch):
    model, _ = _open(tmp_path, _fitz_pdf())
    try:
        cm = model.command_manager
        first = _delete(model)
        _tight_budget(cm, first)
        survived: list[bool] = []
        real = doc_bytes.rename_private_file

        def rename_then_sweep(part, final):
            real(part, final)
            model._sweep_history_files(collect=True)  # what a pumped publication elsewhere would run
            survived.append(Path(final).exists())

        monkeypatch.setattr(doc_bytes, "rename_private_file", rename_then_sweep)
        second = _delete(model, LINE_POINT)
        assert survived == [True, True]
        assert _is_file(second._before_bytes) and _is_file(second._after_bytes)
        for revision in second.stored_boundaries():
            assert doc_bytes.hash_private_file(revision.file_path) == (revision.size, revision.content_hash())
    finally:
        model.close()


# ---- 2.7: only a vector delete spills; a text edit / plain snapshot command keeps today's behaviour ------------------------
class _FakeModel:
    xref_epoch = None


def test_a_plain_snapshot_command_over_budget_never_spills():
    cm = CommandManager()
    cm.MAX_UNDO_STACK_BYTES = 100
    model = _FakeModel()
    older = SnapshotCommand(model, "rotate_pages", [0], b"a" * 60, b"b" * 60, "older")
    cm.record(older)
    writes: list = []
    newer = SnapshotCommand(model, "rotate_pages", [0], b"b" * 60, b"c" * 60, "newer")
    prepared = cm.prepare_record(newer, spill=lambda revision: writes.append(revision))
    assert writes == []  # never asked
    assert prepared.undo == [newer]  # today's rule: the older command is evicted
    assert newer._before_bytes == b"b" * 60 and newer._after_bytes == b"c" * 60
