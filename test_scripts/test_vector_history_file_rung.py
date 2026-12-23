"""B7 drafts 6b step (iv) (plans/b7-drafts-6b-design.md rev 3, 2.1, 2.3, 2.6; tests 2, 5, 10, 12, 15, 17): the FILE
form of ``StoredRevision`` and Undo/Redo on the FILE rung.

A FILE revision is made here through the step's writer (``edit_commands.write_file_revision``) from a real vector
delete's RAM boundary: production creates them from step v on.  New names are reached inside each test, so a tree
without them fails per test, not at collection.  Model layer, no Qt.
"""

from __future__ import annotations

import errno
import hashlib
import os
import re
import sys
from pathlib import Path

import fitz
import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from model import doc_bytes  # noqa: E402
from model.edit_commands import HistoryStepRefused, HistoryStepStale, next_revision  # noqa: E402
from model.object_op_refusal import ObjectOpRefusal  # noqa: E402
from model.pdf_model import PDFModel  # noqa: E402
from model.vector_paths import commit_state as cs  # noqa: E402
from model.vector_paths import history  # noqa: E402
from test_scripts.test_vector_history_candidate import (  # noqa: E402
    SQUARE,
    _delete,
    _fitz_pdf,
    _open,
    _page_stream,
    _raw_pdf,
    _state,
)

OOM_TEXT = "realloc (43046721 bytes) failed"
MEMORY = ObjectOpRefusal.VECTOR_HISTORY_MEMORY
DISK = ObjectOpRefusal.VECTOR_HISTORY_DISK
UNREADABLE = ObjectOpRefusal.VECTOR_HISTORY_UNREADABLE


def _blake(data: bytes) -> bytes:
    return hashlib.blake2b(data, digest_size=32).digest()


def _oom() -> BaseException:
    return fitz.mupdf.FzErrorSystem(OOM_TEXT)  # probe P-1: MuPDF's native allocation failure


def _to_file(model: PDFModel, revision, stem: str):
    """The FILE form of a RAM boundary, through the step's writer (content and metadata unchanged)."""
    from model.edit_commands import ram_bytes_of, write_file_revision

    return write_file_revision(
        model.private_temp_file(f"hist_{stem}"), ram_bytes_of(revision),
        book=revision.book, xref_epoch=revision.xref_epoch, page_state=revision.page_state,
    )


def _file_backed(model: PDFModel, cmd) -> list[Path]:
    """Move both boundaries of ``cmd`` to FILE revisions; their files."""
    cmd._before_bytes = _to_file(model, cmd._before_bytes, "before")
    cmd._after_bytes = _to_file(model, cmd._after_bytes, "after")
    return [Path(cmd._before_bytes.file_path), Path(cmd._after_bytes.file_path)]


def _temp_names(model: PDFModel, prefix: str) -> list[str]:
    root = Path(model.temp_dir.name)
    return sorted(p.name for p in root.iterdir() if p.name.startswith(prefix)) if root.exists() else []


def _published_copy(model: PDFModel) -> Path | None:
    return model._model_temp_file_of(model.doc)


def _spy_candidates(monkeypatch) -> list:
    """Every ``candidate_from`` call: None for a RAM open, the ``live_`` path for a FILE-rung open."""
    calls: list = []
    real = history.candidate_from

    def spy(model, revision, **kwargs):
        calls.append(kwargs.get("live_path"))
        return real(model, revision, **kwargs)

    monkeypatch.setattr(history, "candidate_from", spy)
    return calls


def _oom_in_digest(monkeypatch, times: int | None = 1) -> list[int]:
    """``digest_table`` raises MuPDF's allocation failure the first ``times`` calls (None: every call)."""
    calls: list[int] = []
    real = cs.digest_table

    def flaky(*args, **kwargs):
        calls.append(1)
        if times is None or len(calls) <= times:
            raise _oom()
        return real(*args, **kwargs)

    monkeypatch.setattr(cs, "digest_table", flaky)
    return calls


# ---- 2.1 the FILE form ------------------------------------------------------------------------------------------------
def test_write_file_revision_writes_once_hashes_the_file_and_renames(tmp_path, monkeypatch):
    from model.edit_commands import (
        FileRevision,
        StoredRevision,
        ram_bytes_of,
        revision_hash,
        revision_size,
        write_file_revision,
    )

    model = PDFModel()
    try:
        data = _fitz_pdf()
        events: list[tuple[str, str]] = []
        real_write, real_hash = doc_bytes.write_private_bytes, doc_bytes.hash_private_file

        def write(payload, path):
            events.append(("write", Path(path).suffix))
            return real_write(payload, path)

        def hash_(path):
            events.append(("hash", Path(path).suffix))
            return real_hash(path)

        monkeypatch.setattr(doc_bytes, "write_private_bytes", write)
        monkeypatch.setattr(doc_bytes, "hash_private_file", hash_)
        target = model.private_temp_file("hist_t")
        rev = write_file_revision(target, data, book=None, xref_epoch=4, page_state={"w": [1]})
        assert events == [("write", ".part"), ("hash", ".part")]  # written to .part, closed, re-read to hash
        assert isinstance(rev, FileRevision) and isinstance(rev, StoredRevision) and not rev.is_ram
        assert re.fullmatch(r"hist_t_[0-9a-f]{32}\.pdf", Path(rev.file_path).name)
        assert Path(rev.file_path).read_bytes() == data
        assert not Path(rev.file_path).with_suffix(".part").exists()  # renamed
        assert rev.size == len(data) == revision_size(rev)
        assert rev.content_hash() == _blake(data) == revision_hash(rev)
        assert (rev.xref_epoch, rev.page_state, rev.book) == (4, {"w": [1]}, None)
        with pytest.raises(TypeError):
            rev.ram_snapshot()
        with pytest.raises(TypeError):
            ram_bytes_of(rev)
        twin = rev.with_metadata(None, 9, {"b": 2})
        assert twin is not rev and isinstance(twin, FileRevision)
        assert (twin.file_path, twin.size, twin.content_hash()) == (rev.file_path, rev.size, rev.content_hash())
        assert (twin.xref_epoch, twin.page_state) == (9, {"b": 2}) and (rev.xref_epoch, rev.page_state) == (4, {"w": [1]})
    finally:
        model.close()


def test_write_file_revision_takes_empty_bytes_and_refuses_other_types_before_writing(tmp_path):
    from model.edit_commands import write_file_revision

    model = PDFModel()
    try:
        empty = write_file_revision(model.private_temp_file("hist_e"), b"")
        assert empty.size == 0 and empty.content_hash() == _blake(b"")
        for bad in ("text", None, 12, [b"a"]):
            target = model.private_temp_file("hist_bad")
            with pytest.raises(TypeError):
                write_file_revision(target, bad)
            assert not target.exists() and not target.with_suffix(".part").exists()
    finally:
        model.close()


def test_a_failed_write_leaves_no_revision_and_raises_a_storage_failure(tmp_path, monkeypatch):
    from model.edit_commands import write_file_revision

    model = PDFModel()
    try:
        def full(payload, path):
            Path(path).write_bytes(b"%PDF-1.7 partial")  # MuPDF / the OS may leave a partial file
            raise OSError(errno.ENOSPC, "No space left on device")

        monkeypatch.setattr(doc_bytes, "write_private_bytes", full)
        target = model.private_temp_file("hist_full")
        with pytest.raises(OSError) as info:
            write_file_revision(target, b"%PDF-1.7 whole")
        assert doc_bytes.is_storage_failure(info.value)
        assert not target.exists()  # never renamed
        model._sweep_history_files(collect=True)
        assert _temp_names(model, "hist_") == []  # the .part is not left behind past a sweep
    finally:
        model.close()


# ---- design test 2: Undo / Redo of a FILE-backed command -----------------------------------------------------------------
@pytest.mark.parametrize("fixture", ["raw", "fitz"])
def test_undo_and_redo_of_a_file_backed_command_publish_and_verify(tmp_path, monkeypatch, fixture):
    model, _ = _open(tmp_path, _raw_pdf() if fixture == "raw" else _fitz_pdf())
    try:
        cmd = _delete(model)
        files = _file_backed(model, cmd)
        cm = model.command_manager
        opens = _spy_candidates(monkeypatch)
        assert cm.undo()
        assert SQUARE in _page_stream(model) and model.verify_vector_digest(cmd.vector_digest_before)
        first = _published_copy(model)
        assert first is not None and first.name.startswith("live_")  # opened by path from its own copy (2.5.3)
        assert opens == [first] or [Path(p).name for p in opens] == [first.name]
        assert all(f.exists() for f in files) and cm._redo_stack[-1] is cmd
        assert cm.redo()
        assert SQUARE not in _page_stream(model) and model.verify_vector_digest(cmd.vector_digest_after)
        second = _published_copy(model)
        assert second is not None and second.name.startswith("live_") and second != first
        assert not first.exists()  # the replaced handle's copy was retired
        assert all(f.exists() for f in files)  # history files are never the handle's
        assert _temp_names(model, "live_") == [second.name]
    finally:
        model.close()


def test_an_allocation_failure_in_candidate_from_restarts_the_step_on_file(tmp_path, monkeypatch):
    model, _ = _open(tmp_path)
    try:
        cmd = _delete(model)
        real = history.candidate_from
        calls: list = []

        def once(model_, revision, **kwargs):
            calls.append(kwargs.get("live_path"))
            if len(calls) == 1:
                raise _oom()
            return real(model_, revision, **kwargs)

        monkeypatch.setattr(history, "candidate_from", once)
        cm = model.command_manager
        assert cm.undo()
        assert calls[0] is None and calls[1] is not None and len(calls) == 2
        assert SQUARE in _page_stream(model) and model.verify_vector_digest(cmd.vector_digest_before)
        assert _published_copy(model) is not None and _published_copy(model).name == Path(calls[1]).name
        assert cm._redo_stack[-1] is cmd
    finally:
        model.close()


# ---- design test 5: a damaged FILE revision is UNREADABLE, never repaired ------------------------------------------------
@pytest.mark.parametrize("damage", ["one_byte", "removed", "truncated", "appended"])
@pytest.mark.parametrize("direction", ["undo", "redo"])
def test_a_damaged_file_revision_is_unreadable_and_the_step_stays(tmp_path, monkeypatch, damage, direction):
    model, _ = _open(tmp_path)
    try:
        cmd = _delete(model)
        cm = model.command_manager
        if direction == "redo":
            assert cm.undo()
        _file_backed(model, cmd)
        target = Path((cmd._before_bytes if direction == "undo" else cmd._after_bytes).file_path)
        data = target.read_bytes()
        if damage == "one_byte":
            middle = len(data) // 2
            damaged = data[:middle] + bytes([data[middle] ^ 0x01]) + data[middle + 1:]
            target.write_bytes(damaged)
        elif damage == "removed":
            target.unlink()
        elif damage == "truncated":
            target.write_bytes(data[:-1])
        else:
            target.write_bytes(data + b"\n")
        on_disk = target.read_bytes() if target.exists() else None
        asked: list = []
        real_classifier = doc_bytes.is_storage_failure
        monkeypatch.setattr(doc_bytes, "is_storage_failure", lambda exc: (asked.append(exc), real_classifier(exc))[1])
        before = _state(model)
        with pytest.raises(HistoryStepRefused) as info:
            getattr(cm, direction)()
        assert type(info.value) is HistoryStepRefused and info.value.reason == UNREADABLE
        assert asked == []  # existence, size and hash decide before any storage classification (D46 c)
        assert _state(model) == before
        assert (target.read_bytes() if target.exists() else None) == on_disk  # never repaired
        assert _temp_names(model, "live_") == []  # the attempt's copy is gone with the outer sweep
        assert not model.write_gate.active and model.vector_editing_blocked is None
    finally:
        model.close()


# ---- design test 10 / 17 and 2.3 B-7: the sticky latch ---------------------------------------------------------------------
def test_after_a_ram_failure_the_session_goes_straight_to_file_and_a_new_session_does_not(tmp_path, monkeypatch):
    model, _ = _open(tmp_path)
    try:
        tab_a = model.get_active_session_id()
        cmd = _delete(model)
        cm = model.command_manager
        assert not model.file_rung_latched(tab_a)
        digest_calls = _oom_in_digest(monkeypatch, times=1)
        opens = _spy_candidates(monkeypatch)
        assert cm.undo()
        assert len(digest_calls) == 2 and opens[0] is None and opens[1] is not None  # RAM failed, FILE published
        assert model.file_rung_latched(tab_a)
        opens.clear()
        assert cm.redo()
        assert len(opens) == 1 and opens[0] is not None  # straight to FILE: RAM is not tried
        assert SQUARE not in _page_stream(model) and cm._undo_stack[-1] is cmd
        _open(tmp_path, _raw_pdf(), name="b.pdf", model=model)
        tab_b = model.get_active_session_id()
        assert tab_b != tab_a and not model.file_rung_latched(tab_b)
        _delete(model)
        opens.clear()
        assert model.command_manager.undo()
        assert opens == [None]  # a new session starts on RAM
        assert model.file_rung_latched(tab_a) and not model.file_rung_latched(tab_b)
    finally:
        model.close()


@pytest.mark.parametrize("refusal", ["tainted", "fallback_temp_dir"])
def test_a_session_where_file_is_refused_gets_memory_and_keeps_trying_ram(tmp_path, monkeypatch, refusal):
    model, _ = _open(tmp_path)
    try:
        sid = model.get_active_session_id()
        _delete(model)
        cm = model.command_manager
        if refusal == "tainted":
            model.note_encrypted_content()
        else:
            model._temp_dir_is_fallback = True
        assert not model.file_rung_allowed(sid)
        writes: list = []
        monkeypatch.setattr(doc_bytes, "write_private_bytes", lambda *a: writes.append(a))
        _oom_in_digest(monkeypatch, times=1)
        opens = _spy_candidates(monkeypatch)
        before = _state(model)
        with pytest.raises(HistoryStepRefused) as info:
            cm.undo()
        assert type(info.value) is HistoryStepRefused and info.value.reason == MEMORY
        assert opens == [None] and writes == [] and _temp_names(model, "live_") == []  # no spill
        for path in Path(model.temp_dir.name).iterdir():  # plaintext canary (design test 3): the page content never spilled
            assert not path.is_file() or SQUARE not in path.read_bytes(), path.name
        assert _state(model) == before and not model.file_rung_latched(sid)
        opens.clear()
        assert cm.undo()  # the fault was transient: RAM is tried again, and succeeds
        assert opens == [None] and SQUARE in _page_stream(model)
    finally:
        model.close()


def test_a_storage_failure_on_a_latched_file_attempt_clears_the_latch(tmp_path, monkeypatch):
    model, _ = _open(tmp_path)
    try:
        sid = model.get_active_session_id()
        _delete(model)
        cm = model.command_manager
        model.set_file_rung_latch(sid, True)
        real_write = doc_bytes.write_private_bytes

        def full(payload, path):
            raise OSError(errno.ENOSPC, "No space left on device")

        monkeypatch.setattr(doc_bytes, "write_private_bytes", full)
        before = _state(model)
        with pytest.raises(HistoryStepRefused) as info:
            cm.undo()
        assert type(info.value) is HistoryStepRefused and info.value.reason == DISK
        assert _state(model) == before and not model.file_rung_latched(sid)
        monkeypatch.setattr(doc_bytes, "write_private_bytes", real_write)
        opens = _spy_candidates(monkeypatch)
        assert cm.undo()
        assert opens == [None]  # unlatched: RAM first
    finally:
        model.close()


def test_the_latch_is_per_session_and_the_legacy_model_has_its_own(tmp_path):
    model = PDFModel()
    try:
        assert not model.file_rung_latched(None)
        model.set_file_rung_latch(None, True)
        assert model.file_rung_latched(None)
        model.set_file_rung_latch(None, False)
        assert not model.file_rung_latched(None)
        assert not model.file_rung_latched("no-such-session")
        model.set_file_rung_latch("no-such-session", True)  # a gone session: nothing to latch, no raise
        assert not model.file_rung_latched("no-such-session")
    finally:
        model.close()


# ---- design test 15 (B-5): the baseline, the restart and no third attempt ----------------------------------------------------
def test_a_state_change_during_the_ram_attempt_then_an_allocation_failure_is_stale_with_no_file_attempt(
    tmp_path, monkeypatch,
):
    model, _ = _open(tmp_path)
    try:
        cmd = _delete(model)
        cm = model.command_manager
        source = model.doc
        real = cs.digest_table
        calls: list[int] = []

        def pumped_then_oom(*args, **kwargs):
            calls.append(1)
            if len(calls) == 1:
                kwargs["on_yield"](0, 1)  # the pump runs a change of the published state ...
                raise MemoryError  # ... and then the RAM attempt runs out of memory
            return real(*args, **kwargs)

        def on_yield(_done: int, _total: int) -> None:
            cm.revision = next_revision()  # what a pumped event that moves the history does

        monkeypatch.setattr(cs, "digest_table", pumped_then_oom)
        opens = _spy_candidates(monkeypatch)
        writes: list = []
        monkeypatch.setattr(doc_bytes, "write_private_bytes", lambda *a: writes.append(a))
        with pytest.raises(HistoryStepStale):
            cm.undo(on_yield=on_yield)
        assert opens == [None] and calls == [1] and writes == []  # no FILE attempt
        assert model.doc is source and cm._undo_stack[-1] is cmd and SQUARE not in _page_stream(model)
        assert _temp_names(model, "live_") == [] and not model.write_gate.active
    finally:
        model.close()


@pytest.mark.parametrize("direction", ["undo", "redo"])
def test_an_allocation_failure_in_digest_table_restarts_the_step_on_file(tmp_path, monkeypatch, direction):
    model, _ = _open(tmp_path)
    try:
        cmd = _delete(model)
        cm = model.command_manager
        if direction == "redo":
            assert cm.undo()
        calls = _oom_in_digest(monkeypatch, times=1)
        assert getattr(cm, direction)()
        assert len(calls) == 2
        copy = _published_copy(model)
        assert copy is not None and copy.name.startswith("live_")
        table = cmd.vector_digest_before if direction == "undo" else cmd.vector_digest_after
        assert model.verify_vector_digest(table)
        assert (SQUARE in _page_stream(model)) == (direction == "undo")
    finally:
        model.close()


@pytest.mark.parametrize("where", ["candidate_from", "digest_table", "book"])
def test_an_allocation_failure_on_the_file_rung_is_memory_and_there_is_no_third_attempt(tmp_path, monkeypatch, where):
    from model.edit_commands import MaintenanceBook

    model, _ = _open(tmp_path)
    try:
        sid = model.get_active_session_id()
        cmd = _delete(model)
        cm = model.command_manager
        calls: list = []

        def always(*_a, **kwargs):
            calls.append(kwargs.get("live_path"))
            raise _oom()

        if where == "candidate_from":
            monkeypatch.setattr(history, "candidate_from", always)
        elif where == "digest_table":
            monkeypatch.setattr(cs, "digest_table", always)
        else:
            monkeypatch.setattr(MaintenanceBook, "compute", always)
        before = _state(model)
        with pytest.raises(HistoryStepRefused) as info:
            cm.undo()
        assert type(info.value) is HistoryStepRefused and info.value.reason == MEMORY
        assert len(calls) == 2  # RAM, then FILE once
        assert _state(model) == before and cm._undo_stack[-1] is cmd
        assert _temp_names(model, "live_") == []
        assert model.file_rung_latched(sid)  # the RAM failure latched; FILE stays allowed
    finally:
        model.close()


@pytest.mark.parametrize("seam", ["copy", "digest"])
def test_a_memory_refusal_of_a_file_step_is_logged_with_its_cause(tmp_path, monkeypatch, caplog, seam):
    """TODOS 6b leftover 4: the FILE rung's MEMORY refusal left no line (``_write_refusal`` logs only disk errors), and
    ``str(MemoryError())`` is empty."""
    model, _ = _open(tmp_path)
    try:
        cmd = _delete(model)
        _file_backed(model, cmd)

        def fail(*_a, **_k):
            raise MemoryError

        monkeypatch.setattr(*((doc_bytes, "copy_private_file", fail) if seam == "copy" else (cs, "digest_table", fail)))
        with caplog.at_level("INFO"), pytest.raises(HistoryStepRefused) as info:
            model.command_manager.undo()
        assert info.value.reason == MEMORY
        lines = [r.getMessage() for r in caplog.records]
        assert any("out of memory on the FILE rung" in line and "MemoryError" in line for line in lines), lines
    finally:
        model.close()


# ---- design test 12: the FILE rung's nth-call fault matrix ---------------------------------------------------------------------
# The new seams of a history step on the FILE rung, by where they are looked up (history calls them through these modules).
SEAMS = (
    (doc_bytes, "write_private_bytes"),
    (doc_bytes, "copy_private_file"),
    (doc_bytes, "hash_private_file"),
    (history, "_open_by_path"),
)
# What a fault at a seam must end as: a write of our own private file is a storage failure (DISK); a read of a stored
# file or of our own copy is UNREADABLE; an allocation failure anywhere on the FILE rung is MEMORY (no third attempt).
EXPECTED = {
    ("write_private_bytes", "disk"): DISK,
    ("copy_private_file", "disk"): DISK,
    ("hash_private_file", "disk"): UNREADABLE,
    ("_open_by_path", "disk"): UNREADABLE,
}


def _fault(kind: str) -> BaseException:
    if kind == "disk":
        return OSError(errno.ENOSPC, "No space left on device")
    if kind == "oom":
        return _oom()
    return RuntimeError("injected fault")


def _expected(seam: str, kind: str):
    if kind == "oom":
        return MEMORY
    if kind == "other":
        return UNREADABLE
    return EXPECTED[(seam, kind)]


class _Matrix:
    def __init__(self, fail_at: int | None, kind: str) -> None:
        self.n, self.fail_at, self.kind, self.names, self.fired = 0, fail_at, kind, [], None

    def install(self, mp: pytest.MonkeyPatch) -> None:
        for module, name in SEAMS:
            mp.setattr(module, name, self._wrap(name, getattr(module, name)))

    def _wrap(self, name: str, fn):
        def call(*args, **kwargs):
            self.n += 1
            self.names.append(name)
            if self.n == self.fail_at and self.fired is None:
                self.fired = name
                raise _fault(self.kind)
            return fn(*args, **kwargs)

        return call


def _matrix_model(tmp_path: Path, scenario: str):
    model, _ = _open(tmp_path)
    cmd = _delete(model)
    files: list[Path] = []
    if scenario == "file_revision":
        files = _file_backed(model, cmd)
    else:  # a RAM revision on a latched session: the bytes go to a live_ copy first
        model.set_file_rung_latch(model.get_active_session_id(), True)
    return model, cmd, files


def _hashes(files: list[Path]) -> list[bytes | None]:
    return [_blake(f.read_bytes()) if f.exists() else None for f in files]


@pytest.mark.parametrize("kind", ["disk", "oom", "other"])
@pytest.mark.parametrize("scenario", ["file_revision", "ram_revision_latched"])
def test_every_nth_seam_failure_on_the_file_rung_refuses_with_nothing_changed(tmp_path, scenario, kind):
    trace_model, _cmd, _files = _matrix_model(tmp_path / "trace" if (tmp_path / "trace").mkdir() is None else tmp_path,
                                              scenario)
    try:
        counter = _Matrix(None, kind)
        with pytest.MonkeyPatch.context() as mp:
            counter.install(mp)
            assert trace_model.command_manager.undo()
        total = counter.n
        names = set(counter.names)
    finally:
        trace_model.close()
    if scenario == "file_revision":
        assert {"hash_private_file", "copy_private_file", "_open_by_path"} <= names, counter.names
    else:
        assert {"write_private_bytes", "_open_by_path"} <= names, counter.names
    failures = []
    for n in range(1, total + 1):
        sub = tmp_path / f"n{n}"
        sub.mkdir()
        model, cmd, files = _matrix_model(sub, scenario)
        try:
            sid = model.get_active_session_id()
            stored = _hashes(files)
            before = _state(model)
            c = _Matrix(n, kind)
            refusal = None
            with pytest.MonkeyPatch.context() as mp:
                c.install(mp)
                try:
                    model.command_manager.undo()
                except HistoryStepRefused as exc:
                    refusal = exc
            label = c.fired or "?"
            if refusal is None:
                failures.append((n, label, "the step published despite the fault"))
                continue
            if type(refusal) is not HistoryStepRefused or refusal.reason != _expected(label, kind):
                failures.append((n, label, f"refusal {type(refusal).__name__} {refusal.reason}"))
            if _state(model) != before:
                failures.append((n, label, "state changed"))
            if _temp_names(model, "live_"):
                failures.append((n, label, f"left {_temp_names(model, 'live_')}"))
            if _hashes(files) != stored:
                failures.append((n, label, "a stored file changed"))
            if scenario == "ram_revision_latched" and model.file_rung_latched(sid) != (_expected(label, kind) != DISK):
                failures.append((n, label, "only a storage failure clears the latch"))
            if not model.command_manager.undo() or cmd is not model.command_manager._redo_stack[-1]:
                failures.append((n, label, "the step does not work afterwards"))
        finally:
            model.close()
    assert not failures, failures


# ---- the outermost entry sweeps the refused attempt's copy --------------------------------------------------------------------
def test_a_refused_file_attempt_queues_its_copy_and_the_step_entry_sweeps_it(tmp_path, monkeypatch):
    model, _ = _open(tmp_path)
    try:
        _delete(model)
        model.set_file_rung_latch(model.get_active_session_id(), True)
        sweeps: list[bool] = []
        real_sweep = model._sweep_retired_live_copies

        def spy(*, collect=False):
            sweeps.append(collect)
            real_sweep(collect=collect)

        monkeypatch.setattr(model, "_sweep_retired_live_copies", spy)
        monkeypatch.setattr(cs, "digest_table", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("broken pass")))
        with pytest.raises(HistoryStepRefused):
            model.command_manager.undo()
        assert True in sweeps  # collect=True after the attempt's frame returned (Windows, design 2.2)
        assert _temp_names(model, "live_") == [] and model._retired_live_copies == []
    finally:
        model.close()


def test_copy_private_file_tells_a_failed_source_read_from_a_failed_target_write(tmp_path):
    source = tmp_path / "hist_src.pdf"
    source.write_bytes(b"%PDF-1.7 stored\n" * 1000)
    target = tmp_path / "live_copy.pdf"
    doc_bytes.copy_private_file(source, target)
    assert target.read_bytes() == source.read_bytes()
    with pytest.raises(OSError) as written:  # the target exists: exclusive create refuses (a write-side failure)
        doc_bytes.copy_private_file(source, target)
    assert not isinstance(written.value, doc_bytes.PrivateSourceReadError)
    missing = tmp_path / "live_never.pdf"
    with pytest.raises(doc_bytes.PrivateSourceReadError) as read:
        doc_bytes.copy_private_file(tmp_path / "hist_gone.pdf", missing)
    assert not isinstance(read.value, OSError) and not doc_bytes.is_storage_failure(read.value)
    assert isinstance(read.value.__cause__, OSError) and not missing.exists()  # the source is opened first


def test_a_stored_file_that_cannot_be_read_while_copying_is_unreadable_and_keeps_the_latch(tmp_path, monkeypatch):
    """Design 2.8 / D46 c: the storage classifier is asked only about a write of our own path; a failed READ of the
    stored step (a sharing violation, an I/O error) is UNREADABLE, never the disk sentence, and clears no latch."""
    model, _ = _open(tmp_path)
    try:
        sid = model.get_active_session_id()
        cmd = _delete(model)
        _file_backed(model, cmd)
        model.set_file_rung_latch(sid, True)

        def unreadable(source, target):
            raise doc_bytes.PrivateSourceReadError("cannot read") from PermissionError(13, "sharing violation")

        monkeypatch.setattr(doc_bytes, "copy_private_file", unreadable)
        before = _state(model)
        with pytest.raises(HistoryStepRefused) as info:
            model.command_manager.undo()
        assert type(info.value) is HistoryStepRefused and info.value.reason == UNREADABLE
        assert _state(model) == before and model.file_rung_latched(sid)
    finally:
        model.close()


def test_a_change_during_the_file_attempts_pump_is_stale_at_admission_and_leaves_no_copy(tmp_path, monkeypatch):
    monkeypatch.setattr(history, "HISTORY_YIELD_MS", 0)
    model, _ = _open(tmp_path)
    try:
        cmd = _delete(model)
        cm = model.command_manager
        model.set_file_rung_latch(model.get_active_session_id(), True)  # straight to FILE
        source = model.doc
        moved: list[int] = []

        def on_yield(_done: int, _total: int) -> None:
            if not moved:
                moved.append(1)
                cm.revision = next_revision()  # a pumped event moves the history while the FILE candidate is open

        with pytest.raises(HistoryStepStale) as info:
            cm.undo(on_yield=on_yield)
        assert moved and model.doc is source and cm._undo_stack[-1] is cmd
        assert _temp_names(model, "live_") == [] and model._retired_live_copies == []
        del info
        assert cm.undo() and SQUARE in _page_stream(model)  # the next try works
    finally:
        model.close()


def test_a_failing_pass_holding_a_page_does_not_keep_the_refused_copy_open(tmp_path, monkeypatch):
    """Design 2.2: the refused attempt clears the MuPDF locals its failure's frames hold BEFORE it closes the draft, so
    the outermost sweep deletes the ``live_`` copy while the caller still holds the refusal (Windows: an open file is
    not deleted)."""
    model, _ = _open(tmp_path)
    try:
        _delete(model)
        model.set_file_rung_latch(model.get_active_session_id(), True)

        def holds_a_page_then_oom(doc, *_a, **_k):
            page = doc[0]  # a MuPDF object of the candidate in a frame the traceback keeps
            pdf = fitz._as_pdf_document(doc) if hasattr(fitz, "_as_pdf_document") else None
            assert page is not None and (pdf is None or pdf is not None)
            raise _oom()

        monkeypatch.setattr(cs, "digest_table", holds_a_page_then_oom)
        with pytest.raises(HistoryStepRefused) as info:
            model.command_manager.undo()
        assert info.value.reason == MEMORY
        assert _temp_names(model, "live_") == [] and model._retired_live_copies == []
    finally:
        model.close()


def test_the_temp_dir_holds_no_live_copy_after_a_ram_step(tmp_path):
    model, _ = _open(tmp_path)
    try:
        _delete(model)
        assert model.command_manager.undo()
        assert _published_copy(model) is None and _temp_names(model, "live_") == []
        assert os.path.isdir(model.temp_dir.name)
    finally:
        model.close()


def _helper_that_raises():
    marker = "a local of a finished frame"  # noqa: F841 - read back through the frame below
    raise ValueError("the caller's own error")


@pytest.mark.parametrize("fault", ["oom_every_call", "mismatch"])
def test_a_refused_step_leaves_the_exception_its_caller_is_handling_alone(tmp_path, monkeypatch, fault):
    """Review 12-20 F1 (reproduced): the frame-clearing walk follows ``__context__``, which chains an exception raised
    in the attempt to whatever the caller was handling; that outer exception's traceback and frame locals are not the
    attempt's to clear."""
    model, _ = _open(tmp_path)
    try:
        cmd = _delete(model)
        if fault == "oom_every_call":
            _oom_in_digest(monkeypatch, times=None)
        else:
            from test_scripts.test_vector_history_candidate import _tamper

            _tamper(cmd, "_before_bytes")
        try:
            _helper_that_raises()
        except ValueError as outer:
            inner = outer.__traceback__.tb_next.tb_frame  # type: ignore[union-attr]
            assert "marker" in inner.f_locals
            with pytest.raises(HistoryStepRefused):
                model.command_manager.undo()
            assert outer.__traceback__ is not None, "the caller's exception lost its traceback"
            assert "marker" in inner.f_locals, "a finished frame of the caller's exception was cleared"
    finally:
        model.close()
