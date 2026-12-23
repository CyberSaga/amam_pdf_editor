"""B7 drafts 6b step (v) (plans/b7-drafts-6b-design.md rev 3, 2.3, 2.4, 2.5, 2.8; tests 1, 3, 4, 9, 12, 15, 17, 19): the
storage ladder's FILE rung for the vector DELETE draft (``model.vector_paths.commit``).

A delete tries the RAM rung first; an allocation failure anywhere in that attempt discards it whole and restarts it once
on the FILE rung (before-image and ``after`` written through ``doc_bytes.save_private`` into reserved ``hist_`` files,
the trailer put back by a tail patch checked by reopening by path, the draft opened from its own ``live_`` copy).  New
names are reached inside each test, so a tree without them fails per test, not at collection.  Model layer, no Qt.
"""

from __future__ import annotations

import errno
import hashlib
import sys
from pathlib import Path

import fitz
import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from model import doc_bytes  # noqa: E402
from model.edit_commands import CommandManager, MaintenanceBook, next_revision  # noqa: E402
from model.object_op_refusal import ObjectOpRefusal  # noqa: E402
from model.object_requests import VectorSelectionQuery  # noqa: E402
from model.pdf_model import PDFModel  # noqa: E402
from model.vector_paths import commit as commit_module  # noqa: E402
from model.vector_paths import commit_state as cs  # noqa: E402
from model.vector_paths.edit import plan_delete  # noqa: E402
from test_scripts import test_vector_stream_exclusivity as vse  # noqa: E402
from test_scripts.test_vector_history_candidate import (  # noqa: E402
    BODY,
    SQUARE,
    _fitz_pdf,
    _index,
    _open,
    _page_stream,
    _raw_pdf,
    _state,
)

OOM_TEXT = "realloc (43046721 bytes) failed"
MEMORY = ObjectOpRefusal.VECTOR_MEMORY
DISK = ObjectOpRefusal.VECTOR_DISK_FULL
STALE = ObjectOpRefusal.VECTOR_SELECTION_STALE
FAILED = ObjectOpRefusal.OPERATION_FAILED
POINT = (170.0, 220.0)  # the red square of BODY


def _oom() -> BaseException:
    return fitz.mupdf.FzErrorSystem(OOM_TEXT)  # probe P-1: MuPDF's native allocation failure


def _full() -> OSError:
    return OSError(errno.ENOSPC, "No space left on device")


def _blake(data: bytes) -> bytes:
    return hashlib.blake2b(data, digest_size=32).digest()


def _temp_files(model: PDFModel) -> list[str]:
    root = Path(model.temp_dir.name)
    return sorted(p.name for p in root.iterdir()) if root.exists() else []


def _ladder_files(model: PDFModel) -> list[str]:
    return [n for n in _temp_files(model) if n.startswith(("hist_", "live_"))]


def _published_copy(model: PDFModel) -> Path | None:
    return model._model_temp_file_of(model.doc)


def _select(model: PDFModel, point: tuple[float, float] = POINT):
    if model.vector_index(1) is None:
        _index(model)
    info = model.vector_select(VectorSelectionQuery(1, (*point, *point), 1.0, "click", "replace"))
    assert info is not None and info.count == 1
    plan = plan_delete(*model.vector_plan_inputs(info.token))
    return info.token, plan


def _delete(model: PDFModel, on_yield=None):
    token, plan = _select(model)
    return model.record_vector_delete(plan, token, on_yield=on_yield)


def _refusal(model: PDFModel):
    return None if model.last_object_op_refusal is None else model.last_object_op_refusal.reason


def _boundaries(cmd) -> tuple:
    return cmd._before_bytes, cmd._after_bytes


def _boundary_key(revision) -> tuple[int, bytes]:
    from model.edit_commands import revision_hash, revision_size

    return revision_size(revision), revision_hash(revision)


def _latch(model: PDFModel) -> None:
    model.set_file_rung_latch(model.get_active_session_id(), True)


def _fail_nth(monkeypatch, owner, name: str, nth: int | None, exc_factory, *, partial: bool = False) -> list[int]:
    """``owner.name`` raises ``exc_factory()`` on call ``nth`` (``None``: every call); the other calls run the real
    one.  ``partial``: the failing call first leaves a partial file at its path argument (a MuPDF / OS write may)."""
    calls: list[int] = []
    real = getattr(owner, name)

    def flaky(*args, **kwargs):
        calls.append(1)
        if nth is None or len(calls) == nth:
            if partial:
                fresh = [
                    a for a in args
                    if isinstance(a, (str, Path)) and str(a).endswith((".part", ".pdf")) and not Path(a).exists()
                ]
                if fresh:
                    Path(fresh[0]).write_bytes(b"%PDF-1.7 partial")
            raise exc_factory()
        return real(*args, **kwargs)

    monkeypatch.setattr(owner, name, flaky)
    return calls


def _spy_saves(monkeypatch) -> list[str]:
    """Every whole-document file write (``save_private``'s one native write): the path's name."""
    calls: list[str] = []
    real = doc_bytes._save_to_path

    def spy(doc, path, **options):
        calls.append(Path(path).name)
        return real(doc, path, **options)

    monkeypatch.setattr(doc_bytes, "_save_to_path", spy)
    return calls


def _selection_kept(model: PDFModel, token: int) -> bool:
    return model.live_vector_selection_token() == token


# ---- design test 1: a RAM failure anywhere restarts the attempt on FILE, with the RAM rung's boundaries ---------------
RAM_SITES = {
    # site: (owner, name, which call fails)
    "isolated_copy": (doc_bytes, "open_isolated_copy_with_bytes", 1),
    "before_image": (doc_bytes, "serialize_in_memory", 1),
    "book": (MaintenanceBook, "capture", 1),
    "page_state": (PDFModel, "capture_page_state", 1),
    "match_source": (commit_module, "_match_source", 1),
    "trailer_check": ("commit", "_trailer_reads_back", 1),
    "t0": (cs, "digest_table", 1),
    "t1": (cs, "digest_table", 2),
    "after": (doc_bytes, "serialize_in_memory", 2),
    "prepare_record": (CommandManager, "prepare_record", 1),
}


def _reference_boundaries(tmp_path: Path, data: bytes) -> tuple:
    """The RAM rung's boundaries of the same delete on a fresh model of the same file."""
    sub = tmp_path / "reference"
    sub.mkdir()
    model, _ = _open(sub, data)
    try:
        cmd = _delete(model)
        assert cmd is not None and all(b.is_ram for b in _boundaries(cmd))
        return tuple(_boundary_key(b) for b in _boundaries(cmd))
    finally:
        model.close()


@pytest.mark.parametrize("site", list(RAM_SITES))
def test_an_allocation_failure_at_each_ram_site_restarts_the_delete_on_file(tmp_path, monkeypatch, site):
    from model.edit_commands import FileRevision

    reference = _reference_boundaries(tmp_path, _raw_pdf())
    model, _ = _open(tmp_path, _raw_pdf())
    try:
        sid = model.get_active_session_id()
        owner, name, nth = RAM_SITES[site]
        owner = commit_module if owner == "commit" else owner
        calls = _fail_nth(monkeypatch, owner, name, nth, _oom)
        saves = _spy_saves(monkeypatch)
        cmd = _delete(model)
        assert cmd is not None, _refusal(model)
        assert len(calls) >= nth  # the site was reached on the RAM rung
        assert saves and all(n.startswith("hist_") and n.endswith(".part") for n in saves)  # the FILE rung wrote
        before, after = _boundaries(cmd)
        assert isinstance(before, FileRevision) and isinstance(after, FileRevision)
        assert Path(before.file_path).exists() and Path(after.file_path).exists()
        copy = _published_copy(model)
        assert copy is not None and copy.name.startswith("live_")  # the draft opened by path from its own copy
        assert SQUARE not in _page_stream(model) and model.verify_vector_digest(cmd.vector_digest_after)
        assert model.file_rung_latched(sid)  # sticky until the session closes
        assert (_boundary_key(before), _boundary_key(after)) == reference  # byte-identical boundaries (2.5.2)
        assert _ladder_files(model) == sorted([Path(before.file_path).name, Path(after.file_path).name, copy.name])
    finally:
        model.close()


def _record_rect(model: PDFModel):
    from model.geometry import unrotated_to_visual_point

    index = model.vector_index(1)
    p = index.paths[1]
    seg = index.segments[int(p["seg_start"])]
    pt = unrotated_to_visual_point(model.doc[0], fitz.Point((seg["x0"] + seg["x1"]) / 2, (seg["y0"] + seg["y1"]) / 2))
    info = model.vector_select(VectorSelectionQuery(1, (pt.x, pt.y, pt.x, pt.y), 3.0, "click", "replace"))
    assert info is not None and info.count == 1
    return model.record_vector_delete(plan_delete(*model.vector_plan_inputs(info.token)), info.token)


def _fixture_bytes(build, storage: str) -> bytes:
    if build == "raw_custom_trailer":
        return _raw_pdf()
    doc = build()
    try:
        return doc.tobytes(garbage=0) if storage == "plain" else vse._objstm_bytes(doc)
    finally:
        doc.close()


# the raw custom-trailer fixture is a classic table only, so it has no object-stream cell
_BUILD_STORAGE_CELLS = [
    pytest.param(b, st, id=f"{i}-{st}")
    for b, i in zip([*vse.SHARING_BUILDERS, "raw_custom_trailer"], [*vse.SHARING_IDS, "raw-custom-trailer"])
    for st in ("plain", "objstm")
    if not (b == "raw_custom_trailer" and st == "objstm")
]


@pytest.mark.parametrize(("build", "storage"), _BUILD_STORAGE_CELLS)
def test_both_rungs_hold_byte_identical_boundaries(tmp_path, build, storage):
    from model.edit_commands import FileRevision

    data = _fixture_bytes(build, storage)
    outcomes = []
    for rung in ("ram", "file"):
        sub = tmp_path / rung
        sub.mkdir()
        path = sub / "v.pdf"
        path.write_bytes(data)
        model = PDFModel()
        try:
            model.open_pdf(str(path))
            _index(model)
            if rung == "file":
                _latch(model)
            cmd = _record_rect(model)
            if cmd is None:
                outcomes.append((rung, _refusal(model)))
                continue
            before, after = _boundaries(cmd)
            assert isinstance(before, FileRevision) is (rung == "file") and isinstance(after, FileRevision) is (rung == "file")
            assert model.verify_vector_digest(cmd.vector_digest_after)
            outcomes.append((rung, (_boundary_key(before), _boundary_key(after))))
        finally:
            model.close()
    assert outcomes[0][1] == outcomes[1][1], outcomes
    assert isinstance(outcomes[0][1], tuple), outcomes  # U1: the delete must publish; equal refusals are not a pass


@pytest.mark.parametrize(("build", "storage"), _BUILD_STORAGE_CELLS)
def test_a_restart_after_the_ram_attempt_serialized_the_handle_keeps_the_ram_rungs_boundaries(
    tmp_path, monkeypatch, build, storage,
):
    """Design test 1 on a REAL restart: the RAM attempt already serialized the published handle once (on object
    streams a save moves the layout of the handle it reads), then the FILE attempt writes it again.  The boundaries
    must still equal a plain RAM run's on the same bytes."""
    data = _fixture_bytes(build, storage)
    outcomes = []
    for rung in ("ram", "restart"):
        sub = tmp_path / rung
        sub.mkdir()
        path = sub / "v.pdf"
        path.write_bytes(data)
        model = PDFModel()
        try:
            model.open_pdf(str(path))
            _index(model)
            with pytest.MonkeyPatch.context() as mp:
                calls = _fail_nth(mp, cs, "digest_table", 1, _oom) if rung == "restart" else []
                cmd = _record_rect(model)
            if cmd is None:
                outcomes.append((rung, _refusal(model)))
                continue
            assert all(b.is_ram is (rung == "ram") for b in _boundaries(cmd))
            assert rung == "ram" or len(calls) >= 2  # the RAM attempt failed at t0, FILE ran its passes
            outcomes.append((rung, tuple(_boundary_key(b) for b in _boundaries(cmd))))
        finally:
            model.close()
    assert outcomes[0][1] == outcomes[1][1], outcomes


# ---- design test 3 (split, B-4): FILE refused, encrypted source ------------------------------------------------------
@pytest.mark.parametrize("refusal", ["tainted", "fallback_temp_dir"])
def test_a_session_where_file_is_refused_gets_memory_keeps_the_selection_and_writes_nothing(
    tmp_path, monkeypatch, refusal,
):
    model, _ = _open(tmp_path, _raw_pdf())
    try:
        sid = model.get_active_session_id()
        if refusal == "tainted":
            model.note_encrypted_content()
        else:
            model._temp_dir_is_fallback = True
        assert not model.file_rung_allowed(sid)
        token, plan = _select(model)
        listing = _temp_files(model)
        saves = _spy_saves(monkeypatch)
        writes = _fail_nth(monkeypatch, doc_bytes, "copy_private_file", None, AssertionError)
        _fail_nth(monkeypatch, cs, "digest_table", None, _oom)
        before = _state(model)
        assert model.record_vector_delete(plan, token) is None
        assert _refusal(model) == MEMORY
        assert _selection_kept(model, token)  # out of memory says nothing about the selection: Del retries it
        assert saves == [] and writes == [] and _temp_files(model) == listing  # nothing spilled
        for name in _temp_files(model):  # plaintext canary: the page's content never reached the temp dir
            assert BODY not in (Path(model.temp_dir.name) / name).read_bytes()
        assert _state(model) == before and not model.file_rung_latched(sid)  # no latch (B-7)
    finally:
        model.close()


@pytest.mark.parametrize("site", ["isolated_copy", "book", "page_state"])
def test_an_allocation_failure_before_the_draft_is_memory_not_operation_failed(tmp_path, monkeypatch, site):
    """D46 (b): the draft open and the bookkeeping captures sat outside the attempt, so a real allocation failure there
    ended OPERATION_FAILED with the selection cleared."""
    model, _ = _open(tmp_path, _raw_pdf())
    try:
        model._temp_dir_is_fallback = True  # FILE refused: the outcome is the RAM rung's alone
        token, plan = _select(model)
        owner, name, _nth = RAM_SITES[site]
        _fail_nth(monkeypatch, owner, name, None, _oom)
        assert model.record_vector_delete(plan, token) is None
        assert _refusal(model) == MEMORY and _selection_kept(model, token)
    finally:
        model.close()


def _encrypted_vector_pdf(path: Path) -> None:
    doc = fitz.open()
    page = doc.new_page(width=300, height=400)
    page.insert_text((5, 5), " ")
    doc.update_stream(page.get_contents()[0], BODY)
    doc.save(str(path), encryption=fitz.PDF_ENCRYPT_AES_256, user_pw="u", owner_pw="o")
    doc.close()


@pytest.mark.parametrize("latched", [False, True])
def test_an_encrypted_source_is_refused_before_any_rung_and_nothing_is_written(tmp_path, monkeypatch, latched):
    """PIN (passes before step v too): an encrypted SOURCE never reaches a rung (commit.py's
    ``source_is_encrypted`` gate, VECTOR_PAGE_UNSUPPORTED), latched or not; nothing is serialized or written."""
    enc = tmp_path / "enc.pdf"
    _encrypted_vector_pdf(enc)
    model = PDFModel()
    try:
        model.open_pdf(str(enc), password="u")
        _index(model)
        if latched:
            _latch(model)
        token, plan = _select(model)
        listing = _temp_files(model)
        saves = _spy_saves(monkeypatch)
        serial = _fail_nth(monkeypatch, doc_bytes, "serialize_in_memory", None, AssertionError)
        assert model.record_vector_delete(plan, token) is None
        assert _refusal(model) == ObjectOpRefusal.VECTOR_PAGE_UNSUPPORTED
        assert saves == [] and serial == [] and _temp_files(model) == listing
    finally:
        model.close()


# ---- design test 4: disk full at each write ---------------------------------------------------------------------------------
DISK_SEAMS = {
    # seam: (owner, name, which call fails)
    "save_before": (doc_bytes, "_save_to_path", 1),
    "save_after": (doc_bytes, "_save_to_path", 2),
    "copy": (doc_bytes, "copy_private_file", 1),
    "tail_patch_before": (doc_bytes, "write_private_tail", 1),
    "tail_patch_after": (doc_bytes, "write_private_tail", 2),
    "rename": (doc_bytes, "rename_private_file", 1),
}


@pytest.mark.parametrize("entry", ["latched", "restart"])
@pytest.mark.parametrize("seam", list(DISK_SEAMS))
def test_disk_full_at_each_write_is_disk_full_keeps_the_selection_and_leaves_nothing(tmp_path, monkeypatch, seam, entry):
    model, _ = _open(tmp_path, _raw_pdf())
    try:
        sid = model.get_active_session_id()
        if entry == "latched":
            _latch(model)
        else:
            _fail_nth(monkeypatch, cs, "digest_table", 1, _oom)  # RAM fails once; the FILE attempt meets the full disk
        token, plan = _select(model)
        owner, name, nth = DISK_SEAMS[seam]
        calls = _fail_nth(monkeypatch, owner, name, nth, _full, partial=True)
        before = _state(model)
        assert model.record_vector_delete(plan, token) is None
        assert len(calls) >= nth
        assert _refusal(model) == DISK
        assert _selection_kept(model, token)  # retry = press Del again
        assert _state(model) == before  # nothing published, the history did not move
        assert _ladder_files(model) == []  # no partial file, no copy: the entry swept the attempt's files
        assert model._retired_live_copies == []
        assert not model.file_rung_latched(sid)  # a storage failure clears the latch: RAM first again
        monkeypatch.undo()
        cmd = model.record_vector_delete(plan, token)  # the same selection, Del again
        assert cmd is not None and SQUARE not in _page_stream(model)
    finally:
        model.close()


# ---- design test 12: the FILE rung's nth-call fault matrix over the new seams ---------------------------------------------
SEAMS = (
    (doc_bytes, "_save_to_path"),
    (doc_bytes, "copy_private_file"),
    (doc_bytes, "read_private_tail"),
    (doc_bytes, "write_private_tail"),
    (doc_bytes, "hash_private_file"),
    (doc_bytes, "rename_private_file"),
    ("commit", "_open_by_path"),
)
# A write of our own private file that fails for storage is DISK; a READ of our own file (the tail, the hash, the open)
# never asks the storage classifier (D46 c), so it is the generic failure; an allocation failure is MEMORY.
WRITE_SEAMS = frozenset({"_save_to_path", "copy_private_file", "write_private_tail", "rename_private_file"})


def _expected(seam: str, kind: str):
    if kind == "oom":
        return MEMORY
    if kind == "disk" and seam in WRITE_SEAMS:
        return DISK
    return FAILED


class _Matrix:
    def __init__(self, fail_at: int | None, kind: str) -> None:
        self.n, self.fail_at, self.kind, self.names, self.fired = 0, fail_at, kind, [], None

    def install(self, mp: pytest.MonkeyPatch) -> None:
        for owner, name in SEAMS:
            owner = commit_module if owner == "commit" else owner
            mp.setattr(owner, name, self._wrap(name, getattr(owner, name)))

    def _wrap(self, name: str, fn):
        def call(*args, **kwargs):
            self.n += 1
            self.names.append(name)
            if self.n == self.fail_at and self.fired is None:
                self.fired = name
                if self.kind == "disk":
                    raise _full()
                if self.kind == "oom":
                    raise _oom()
                raise RuntimeError("injected fault")
            return fn(*args, **kwargs)

        return call


@pytest.mark.parametrize("kind", ["disk", "oom", "other"])
def test_every_nth_seam_failure_on_the_file_rung_refuses_with_nothing_changed(tmp_path, kind):
    trace_dir = tmp_path / "trace"
    trace_dir.mkdir()
    trace, _ = _open(trace_dir, _raw_pdf())
    try:
        _latch(trace)
        counter = _Matrix(None, kind)
        with pytest.MonkeyPatch.context() as mp:
            counter.install(mp)
            assert _delete(trace) is not None, _refusal(trace)
        total = counter.n
    finally:
        trace.close()
    assert set(counter.names) >= {name for _o, name in SEAMS}, counter.names
    failures = []
    for n in range(1, total + 1):
        sub = tmp_path / f"n{n}"
        sub.mkdir()
        model, _ = _open(sub, _raw_pdf())
        try:
            sid = model.get_active_session_id()
            _latch(model)
            token, plan = _select(model)
            before = _state(model)
            c = _Matrix(n, kind)
            with pytest.MonkeyPatch.context() as mp:
                c.install(mp)
                result = model.record_vector_delete(plan, token)
            label = c.fired or "?"
            if result is not None:
                failures.append((n, label, "published despite the fault"))
                continue
            expected = _expected(label, kind)
            if _refusal(model) != expected:
                failures.append((n, label, f"refusal {_refusal(model)} != {expected}"))
            if _state(model) != before:
                failures.append((n, label, "state changed"))
            if _ladder_files(model) or model._retired_live_copies:
                failures.append((n, label, f"left {_ladder_files(model)} / {model._retired_live_copies}"))
            kept = _selection_kept(model, token)
            if kept != (expected in commit_module.KEEPS_SELECTION):
                failures.append((n, label, f"selection kept={kept}"))
            if model.file_rung_latched(sid) != (expected != DISK):
                failures.append((n, label, "only a storage failure clears the latch"))
            if _delete(model) is None or SQUARE in _page_stream(model):
                failures.append((n, label, "the delete does not work afterwards"))
        finally:
            model.close()
    assert not failures, failures


# ---- design test 15 (B-5): the baseline, the restart and no third attempt -------------------------------------------------
def test_a_state_change_during_the_ram_attempts_pump_then_oom_is_stale_with_no_file_attempt(tmp_path, monkeypatch):
    model, _ = _open(tmp_path, _raw_pdf())
    try:
        cm = model.command_manager
        token, plan = _select(model)
        monkeypatch.setattr(cs, "PACE_MS", 0.0)  # every yield point pumps, not one per 50 ms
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
        saves = _spy_saves(monkeypatch)
        assert model.record_vector_delete(plan, token, on_yield=on_yield) is None
        assert _refusal(model) == STALE
        assert calls == [1] and saves == []  # no FILE attempt
        assert model.doc is source and SQUARE in _page_stream(model) and cm.undo_count == 0
        assert _ladder_files(model) == [] and not model.write_gate.active
    finally:
        model.close()


@pytest.mark.parametrize("where", ["digest_table", "save_private", "prepare_record"])
def test_an_allocation_failure_on_the_file_rung_is_memory_and_there_is_no_third_attempt(tmp_path, monkeypatch, where):
    model, _ = _open(tmp_path, _raw_pdf())
    try:
        sid = model.get_active_session_id()
        token, plan = _select(model)
        attempts = _fail_nth(monkeypatch, cs, "digest_table", 1, _oom)  # the RAM attempt fails once
        if where == "digest_table":
            attempts = _fail_nth(monkeypatch, cs, "digest_table", None, _oom)
        elif where == "save_private":
            _fail_nth(monkeypatch, doc_bytes, "_save_to_path", None, _oom)
        else:
            _fail_nth(monkeypatch, CommandManager, "prepare_record", 1, _oom)  # FILE's prepare_record (RAM never got there)
        before = _state(model)
        assert model.record_vector_delete(plan, token) is None
        assert _refusal(model) == MEMORY and _selection_kept(model, token)
        if where == "digest_table":
            assert len(attempts) == 2  # RAM, then FILE once
        assert _state(model) == before and _ladder_files(model) == []
        assert model.file_rung_latched(sid)  # the RAM failure latched; FILE stays allowed
    finally:
        model.close()


def test_an_allocation_failure_on_the_file_rung_is_logged(tmp_path, monkeypatch, caplog):
    """5v review 1: the MEMORY refusal on FILE once left no log line (HEAD logged it with its traceback)."""
    model, _ = _open(tmp_path, _raw_pdf())
    try:
        token, plan = _select(model)
        _latch(model)
        _fail_nth(monkeypatch, doc_bytes, "_save_to_path", None, _oom)
        with caplog.at_level("DEBUG"):
            assert model.record_vector_delete(plan, token) is None
        assert _refusal(model) == MEMORY
        assert any("out of memory on the FILE rung" in r.getMessage() for r in caplog.records)
    finally:
        model.close()


@pytest.mark.parametrize("rung", ["RAM", "FILE"])
def test_a_bare_memory_error_is_named_in_the_log(tmp_path, monkeypatch, caplog, rung):
    """D59: ``str(MemoryError())`` is empty, so the refusal's log line said nothing about its cause."""
    model, _ = _open(tmp_path, _raw_pdf())
    try:
        token, plan = _select(model)
        if rung == "FILE":
            _latch(model)
        _fail_nth(monkeypatch, cs, "digest_table", 1, MemoryError)
        with caplog.at_level("INFO"):
            model.record_vector_delete(plan, token)
        lines = [r.getMessage() for r in caplog.records if "out of memory" in r.getMessage() or "ran out" in r.getMessage()]
        assert any(f"{rung} rung" in line and "MemoryError" in line for line in lines), lines
    finally:
        model.close()


def test_an_enomem_oserror_on_the_file_rung_is_memory_and_keeps_the_selection(tmp_path, monkeypatch):
    """5v review 2: the C library's ENOMEM is an allocation failure, not an unclassified error."""
    import errno

    model, _ = _open(tmp_path, _raw_pdf())
    try:
        token, plan = _select(model)
        _latch(model)
        _fail_nth(monkeypatch, doc_bytes, "_save_to_path", None, lambda: OSError(errno.ENOMEM, "no memory"))
        assert model.record_vector_delete(plan, token) is None
        assert _refusal(model) == MEMORY and _selection_kept(model, token)
        assert doc_bytes.is_out_of_memory(OSError(errno.ENOMEM, "x"))
        assert not doc_bytes.is_storage_failure(OSError(errno.ENOMEM, "x"))
    finally:
        model.close()


# ---- design test 17 (B-7): a tainted session keeps trying RAM ---------------------------------------------------------------
def test_a_tainted_session_after_a_ram_failure_still_tries_ram_next_time(tmp_path, monkeypatch):
    model, _ = _open(tmp_path, _raw_pdf())
    try:
        sid = model.get_active_session_id()
        model.note_encrypted_content()
        token, plan = _select(model)
        _fail_nth(monkeypatch, cs, "digest_table", 1, _oom)
        saves = _spy_saves(monkeypatch)
        assert model.record_vector_delete(plan, token) is None and _refusal(model) == MEMORY
        assert not model.file_rung_latched(sid)
        cmd = model.record_vector_delete(plan, token)  # the fault was transient: RAM again, and it works
        assert cmd is not None and all(b.is_ram for b in _boundaries(cmd))
        assert saves == [] and _published_copy(model) is None and SQUARE not in _page_stream(model)
    finally:
        model.close()


def test_after_a_ram_failure_the_next_delete_goes_straight_to_file(tmp_path, monkeypatch):
    model, _ = _open(tmp_path, _raw_pdf())
    try:
        sid = model.get_active_session_id()
        calls = _fail_nth(monkeypatch, cs, "digest_table", 1, _oom)
        assert _delete(model) is not None and model.file_rung_latched(sid)
        assert model.command_manager.undo()  # history shares the latch (FILE first)
        seen = len(calls)  # the counter keeps counting; only its first call failed
        saves = _spy_saves(monkeypatch)
        serial = _fail_nth(monkeypatch, doc_bytes, "serialize_in_memory", None, AssertionError)
        cmd = _delete(model)
        assert cmd is not None, (_refusal(model), serial)
        assert not any(b.is_ram for b in _boundaries(cmd))
        assert len(calls) - seen == 2 and serial == [] and len(saves) == 2  # no RAM attempt: t0 + t1 once, two writes
    finally:
        model.close()


# ---- design test 19 (B-9): the file tail patch ---------------------------------------------------------------------------
def _long_trailer_pdf(*, extra_free: int = 0) -> bytes:
    """The raw fixture with a long extra trailer key the wanted trailer does not carry: the patch is SHORTER."""
    data = _raw_pdf(extra_free=extra_free)
    long_key = b"/LongWriterKey (" + b"x" * 400 + b") "
    return data.replace(b"/CustomKey (keep me) ", b"/CustomKey (keep me) " + long_key)


def test_a_file_tail_patch_with_a_shorter_trailer_leaves_nothing_after_eof(tmp_path):
    data = _long_trailer_pdf()  # the key sits in the trailer, after the xref table: startxref still points at it
    with fitz.open("pdf", data) as doc:
        assert not doc.is_repaired
        wanted = {k: v for k, v in commit_module.trailer_entries(doc).items() if k != "/LongWriterKey"}
    ram = commit_module._with_trailer(data, wanted)
    assert len(ram) < len(data) and ram.endswith(b"%%EOF\n")
    part = tmp_path / "hist_short.part"
    part.write_bytes(data)
    commit_module._with_trailer_file(part, wanted)
    written = part.read_bytes()
    assert written == ram and _blake(written) == _blake(ram)
    assert written.endswith(b"%%EOF\n") and not written.endswith(b"%%EOF\n%%EOF\n")
    with fitz.open(str(part), filetype="pdf") as check:
        assert not check.is_repaired and commit_module.trailer_entries(check) == wanted


def test_the_file_tail_patch_reads_the_trailer_after_a_long_xref_table(tmp_path):
    """B-9: the trailer is found from ``startxref``'s offset, not in a fixed window before EOF."""
    data = _raw_pdf(extra_free=8000)  # a classic table of about 160 KB
    with fitz.open("pdf", data) as doc:
        wanted = dict(commit_module.trailer_entries(doc))
    wanted["/CustomKey"] = "(changed)"
    ram = commit_module._with_trailer(data, wanted)
    assert ram != data
    part = tmp_path / "hist_long.part"
    part.write_bytes(data)
    commit_module._with_trailer_file(part, wanted)
    assert part.read_bytes() == ram


def test_a_tail_patch_whose_check_does_not_read_back_keeps_the_writers_bytes(tmp_path, monkeypatch):
    data = _long_trailer_pdf()
    with fitz.open("pdf", data) as doc:
        wanted = {k: v for k, v in commit_module.trailer_entries(doc).items() if k != "/LongWriterKey"}
    monkeypatch.setattr(commit_module, "_trailer_reads_back", lambda check, wanted_: False)
    assert commit_module._with_trailer(data, wanted) == data  # RAM returns the writer's bytes ...
    part = tmp_path / "hist_keep.part"
    part.write_bytes(data)
    commit_module._with_trailer_file(part, wanted)
    assert part.read_bytes() == data  # ... and the file is restored to them, truncated back


def test_a_tail_patch_of_an_unknown_layout_leaves_the_file_alone(tmp_path):
    data = _raw_pdf().replace(b"\ntrailer\n", b"\ntrailor\n")
    part = tmp_path / "hist_odd.part"
    part.write_bytes(data)
    commit_module._with_trailer_file(part, {"/Root": "1 0 R"})
    assert part.read_bytes() == data


# ---- the sweep invariant mid-delete, the history-free commit, and the end-to-end --------------------------------------------
def test_a_sweep_pumped_mid_delete_keeps_the_attempts_reserved_files(tmp_path, monkeypatch):
    model, _ = _open(tmp_path, _raw_pdf())
    try:
        _latch(model)
        model.vector_last_pass_ms = 1e6  # slow: the passes pump
        swept: list[list[str]] = []

        def on_yield(_done: int, _total: int) -> None:
            model._sweep_history_files(collect=True)  # what a pumped publication elsewhere would run
            swept.append(_ladder_files(model))

        cmd = _delete(model, on_yield=on_yield)
        assert cmd is not None, _refusal(model)
        assert swept and all(any(n.startswith("hist_") for n in names) for names in swept)
        for revision in _boundaries(cmd):
            assert doc_bytes.hash_private_file(revision.file_path) == (revision.size, revision.content_hash())
        assert _published_copy(model) is not None and _published_copy(model).exists()
    finally:
        model.close()


def test_a_history_free_delete_on_the_file_rung_publishes(tmp_path):
    model, _ = _open(tmp_path, _raw_pdf())
    try:
        _latch(model)
        token, plan = _select(model)
        result = model.commit_vector_plan(plan, token)
        assert result is not None and result.command is None
        stored = result.before_bytes
        assert not stored.is_ram
        assert SQUARE not in _page_stream(model) and model.verify_vector_digest(result.digest_after)
        # no stack holds a history-free result's before-image: released to reachability, it lives until the next sweep
        assert Path(stored.file_path).exists()
        model._sweep_history_files(collect=True)
        assert not Path(stored.file_path).exists()
        assert _ladder_files(model) == [_published_copy(model).name]  # the published handle's own copy stays
    finally:
        model.close()


def _delete_undo_redo_save_reopen(tmp_path: Path, data: bytes, rung: str) -> list:
    """Delete, Undo, Redo (each verified), then two save + reopen cycles: the reopened digests and page contents."""
    sub = tmp_path / rung
    sub.mkdir()
    model, _ = _open(sub, data)
    try:
        if rung == "file":
            _latch(model)
        cmd = _delete(model)
        assert cmd is not None, _refusal(model)
        assert all(b.is_ram is (rung == "ram") for b in _boundaries(cmd))
        cm = model.command_manager
        assert cm.undo()
        assert SQUARE in _page_stream(model) and model.verify_vector_digest(cmd.vector_digest_before)
        assert cm.redo()
        assert SQUARE not in _page_stream(model) and model.verify_vector_digest(cmd.vector_digest_after)
        source = sub / "saved1.pdf"
        model.save_as(str(source))
    finally:
        model.close()
    cycles = []
    for cycle in (1, 2):
        reopened = PDFModel()
        try:
            reopened.open_pdf(str(source))
            assert not reopened.doc.is_repaired and SQUARE not in _page_stream(reopened)
            cycles.append((cs.pack_table(cs.digest_table(reopened.doc)), _page_stream(reopened)))
            source = sub / f"saved{cycle + 1}.pdf"
            reopened.save_as(str(source))
        finally:
            reopened.close()
    return cycles


@pytest.mark.parametrize("fixture", ["raw", "fitz"])
def test_a_file_rung_delete_then_undo_redo_and_two_save_reopen_cycles(tmp_path, fixture):
    """End to end on the FILE rung: delete, Undo and Redo publish and verify, then two save + reopen cycles whose
    digests equal the RAM rung's run of the same steps, cycle by cycle.  (Measured 12-20: every ``save_as`` adds two
    objects to the table whatever the rung, even with no edit, so cycle 2 differs from cycle 1 in table length on both
    rungs; that is the save path's, pre-existing, and not compared here.)"""
    data = _raw_pdf() if fixture == "raw" else _fitz_pdf()
    file_cycles = _delete_undo_redo_save_reopen(tmp_path, data, "file")
    ram_cycles = _delete_undo_redo_save_reopen(tmp_path, data, "ram")
    for (file_digest, file_stream), (ram_digest, ram_stream) in zip(file_cycles, ram_cycles, strict=True):
        assert cs.equivalent(file_digest, ram_digest) and file_stream == ram_stream
    assert file_cycles[0][1] == file_cycles[1][1]  # the page's content survives both cycles


# ---- design test 9 on the delete rung: a page cycle holds a refused draft's live_ copy (Windows) -----------------------------
@pytest.mark.skipif(
    sys.platform != "win32",
    reason="Windows only: elsewhere an open file can be unlinked, so the held-handle precondition cannot be set up",
)
def test_a_page_cycle_holding_a_refused_file_drafts_copy_is_collected_and_the_copy_deleted(tmp_path, monkeypatch):
    """Design test 9 (2.2) for the delete: a refused FILE-rung draft whose page is kept alive by a reference cycle.
    ``fitz.Document.close`` erases every ``fitz.Page`` it tracks (``_reset_page_refs``), so a cycle holding the
    ``fitz.Page`` itself releases the file at the close (probed 12-20, PyMuPDF 1.27.1); the MuPDF page under it
    (``page.this``) keeps the document, and its file, open until the collector frees the cycle.  The entry's
    ``collect=True`` sweep (``commit_delete``'s ``finally``) must delete the copy anyway; nothing is left at close."""
    import gc
    import os

    model, _ = _open(tmp_path, _raw_pdf())
    temp_root = Path(model.temp_dir.name)
    try:
        _latch(model)  # FILE: the draft opens from its own live_ copy (RAM opens from bytes and has no file)
        token, plan = _select(model)
        before = _state(model)
        real_prestate = cs.vector_page_prestate

        def prestate_then_refuse(doc, page):
            result = real_prestate(doc, page)
            if doc is model.doc:  # the published handle, read before the draft exists (D62)
                return result
            holder: dict = {"page": page.this}
            holder["self"] = holder  # only the collector frees it, and the MuPDF page keeps the draft's file open
            del holder
            raise commit_module._Refused(ObjectOpRefusal.VECTOR_COMMIT_REJECTED)

        monkeypatch.setattr(cs, "vector_page_prestate", prestate_then_refuse)
        held: list[str] = []
        real_sweep = model._sweep_retired_live_copies

        def spy(*, collect=False):
            if collect:
                for path in [p for p in model._retired_live_copies if p.name.startswith("live_") and p.exists()]:
                    try:
                        os.unlink(path)
                    except PermissionError:
                        held.append(path.name)  # the precondition: Windows refuses while the cycle holds the handle
            real_sweep(collect=collect)

        monkeypatch.setattr(model, "_sweep_retired_live_copies", spy)
        gc.disable()
        try:
            assert model.record_vector_delete(plan, token) is None
        finally:
            gc.enable()
        assert _refusal(model) == ObjectOpRefusal.VECTOR_COMMIT_REJECTED
        assert _ladder_files(model) == [] and model._retired_live_copies == []
        assert len(held) == 1, held  # the draft's copy was still held when the entry's sweep ran
        assert _state(model) == before and _published_copy(model) is None
    finally:
        model.close()
    assert not temp_root.exists() or not [p for p in temp_root.iterdir() if p.name.startswith(("hist_", "live_"))]
