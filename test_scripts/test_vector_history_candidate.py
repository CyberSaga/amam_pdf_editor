"""B7 drafts 6a (plans/b7-drafts-6a-design.md section 4.1): Undo/Redo of a vector delete is verified on a private
candidate before publication.

Red first.  The new names are imported inside each test, so a missing API is one red test, not a collection error.
Fixtures are built in the test as raw bytes (indirect /Length, a custom trailer key, an /ID) or with fitz.
"""

from __future__ import annotations

import dataclasses
import gc
import re
import sys
from pathlib import Path
from types import SimpleNamespace

import fitz
import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from model.edit_commands import CommandManager, DocSnapshot, SnapshotCommand, next_revision  # noqa: E402
from model.object_requests import VectorSelectionQuery  # noqa: E402
from model.pdf_model import PDFModel  # noqa: E402
from model.vector_paths import commit as commit_module  # noqa: E402
from model.vector_paths.edit import plan_delete  # noqa: E402
from model.vector_paths.scan import scan_page  # noqa: E402
from utils.pdf_object_source import xref_object_exact  # noqa: E402

BODY = b"0 0 0 RG 1 w 20 370 m 120 370 l S 1 0 0 rg 150 160 40 40 re f"
SECOND = b"0 0 1 rg 30 30 60 60 re f"
SECOND_TAMPERED = b"0 1 0 rg 30 30 60 60 re f"  # same length: the xref offsets stay valid
SQUARE = b"150 160 40 40 re f"
LINE = b"20 370 m 120 370 l S"
ORPHAN = b"0 0 0 rg 1 1 1 1 re f"


def _raw_pdf(*, extra_free: int = 0, orphans: int = 0) -> bytes:
    """Two pages, both content streams with an INDIRECT /Length, a custom trailer key and an /ID.  ``orphans``: that
    many unreferenced streams, each with an indirect /Length (sidecar entries); ``extra_free``: that many free
    entries at the end of the xref table (trailing free numbers)."""
    objs = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R 6 0 R] /Count 2 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 300 400] /Contents 4 0 R >>",
        b"<< /Length 5 0 R >>\nstream\n" + BODY + b"\nendstream",
        str(len(BODY)).encode(),
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 300 400] /Contents 7 0 R >>",
        b"<< /Length 8 0 R >>\nstream\n" + SECOND + b"\nendstream",
        str(len(SECOND)).encode(),
    ]
    for _ in range(orphans):
        length_xref = len(objs) + 2
        objs.append(f"<< /Length {length_xref} 0 R >>\nstream\n".encode() + ORPHAN + b"\nendstream")
        objs.append(str(len(ORPHAN)).encode())
    out = bytearray(b"%PDF-1.7\n")
    offsets = []
    for number, body in enumerate(objs, 1):
        offsets.append(len(out))
        out += f"{number} 0 obj\n".encode() + body + b"\nendobj\n"
    xref_at = len(out)
    size = len(objs) + 1 + extra_free
    out += f"xref\n0 {size}\n0000000000 65535 f \n".encode()
    for offset in offsets:
        out += f"{offset:010d} 00000 n \n".encode()
    for _ in range(extra_free):
        out += b"0000000000 00001 f \n"
    out += (
        f"trailer\n<< /Size {size} /Root 1 0 R /CustomKey (keep me) "
        f"/ID [<00112233445566778899AABBCCDDEEFF> <FFEEDDCCBBAA99887766554433221100>] >>\n"
        f"startxref\n{xref_at}\n%%EOF\n"
    ).encode()
    return bytes(out)


def _fitz_pdf() -> bytes:
    doc = fitz.open()
    page = doc.new_page(width=300, height=400)
    page.insert_text((5, 5), " ")
    doc.update_stream(page.get_contents()[0], BODY)
    data = doc.tobytes()
    doc.close()
    return data


def _text_pdf() -> bytes:
    """Page 1: the vector body; page 2: real text (a text edit records a page snapshot)."""
    doc = fitz.open()
    page = doc.new_page(width=300, height=400)
    page.insert_text((5, 5), " ")
    doc.update_stream(page.get_contents()[0], BODY)
    doc.new_page(width=300, height=400).insert_text((40, 80), "Hello world", fontsize=14)
    data = doc.tobytes()
    doc.close()
    return data


def _open(tmp_path: Path, data: bytes | None = None, name: str = "a.pdf", model: PDFModel | None = None):
    path = tmp_path / name
    path.write_bytes(data if data is not None else _raw_pdf())
    model = model or PDFModel()
    model.open_pdf(str(path), append=model.get_active_session_id() is not None)
    _index(model)
    return model, path


def _index(model: PDFModel) -> None:
    streams, frame, _capture = model.vector_page_source(1)
    model.install_vector_index(1, scan_page(list(streams), frame))


def _delete(model: PDFModel, point: tuple[float, float] = (170.0, 220.0)):
    if model.vector_index(1) is None:
        _index(model)
    info = model.vector_select(VectorSelectionQuery(1, (*point, *point), 1.0, "click", "replace"))
    assert info is not None and info.count == 1
    plan = plan_delete(*model.vector_plan_inputs(info.token))
    cmd = model.record_vector_delete(plan, info.token)
    assert cmd is not None, model.last_object_op_refusal
    return cmd


def _objects(doc: fitz.Document) -> tuple:
    rows = []
    for xref in range(1, doc.xref_length()):
        raw = doc.xref_stream_raw(xref) if doc.xref_is_stream(xref) else b""
        rows.append((xref, xref_object_exact(doc, xref), raw))
    return tuple(rows), xref_object_exact(doc, -1)


def _page_stream(model: PDFModel, page: int = 0) -> bytes:
    return b"".join(model.doc.xref_stream(x) for x in model.doc[page].get_contents())


def _trailer(doc: fitz.Document) -> dict[str, str]:
    return commit_module.trailer_entries(doc)


def _state(model: PDFModel) -> tuple:
    cm = model.command_manager
    return (
        model.doc, _objects(model.doc), model.handle_generation, model.content_revision, cm.revision,
        list(cm._undo_stack), list(cm._redo_stack), cm._saved_marker, model.xref_epoch,
    )


def _spy_executor(monkeypatch) -> list:
    calls: list = []
    real = PDFModel._step_verified_history

    def spy(self, manager, cmd, direction, on_yield=None, on_published=None):
        calls.append(direction)
        return real(self, manager, cmd, direction, on_yield, on_published)

    monkeypatch.setattr(PDFModel, "_step_verified_history", spy)
    return calls


def stored_content(revision) -> bytes:
    """The stored bytes of a boundary, through the StoredRevision API (6b step iv): a RAM revision's ``ram_bytes_of``,
    a FILE revision's file (read whole HERE, a test helper; production never reads a FILE revision as bytes)."""
    from model.edit_commands import ram_bytes_of

    if revision.is_ram:
        return bytes(ram_bytes_of(revision))
    return Path(revision.file_path).read_bytes()


def with_content(revision, data: bytes, model: PDFModel):
    """A revision of the SAME form as ``revision`` (RAM or FILE) holding ``data``, with its metadata."""
    from model.edit_commands import write_file_revision

    meta = {"book": revision.book, "xref_epoch": revision.xref_epoch, "page_state": revision.page_state}
    if revision.is_ram:
        return DocSnapshot.of(data, **meta)
    return write_file_revision(model.private_temp_file("hist_test"), data, **meta)


def as_file(revision, model: PDFModel):
    """The FILE form of a boundary (same content and metadata), through the step-iv writer."""
    from model.edit_commands import write_file_revision

    return write_file_revision(
        model.private_temp_file("hist_test"), stored_content(revision),
        book=revision.book, xref_epoch=revision.xref_epoch, page_state=revision.page_state,
    )


def _tamper(cmd, attr: str) -> None:
    """Replace one boundary with a consistent revision of the same form whose unrelated object differs (a FILE
    revision is rewritten through the writer, so its hash matches: the digest pass, not the file check, refuses it)."""
    snap = getattr(cmd, attr)
    data = stored_content(snap)
    assert SECOND in data
    setattr(cmd, attr, with_content(snap, data.replace(SECOND, SECOND_TAMPERED), cmd._model))


# ---- 1. a tampered unrelated object is refused before publication ----------------------------------------------
@pytest.mark.parametrize("storage", ["ram", "file"])
@pytest.mark.parametrize("direction", ["undo", "redo"])
def test_a_tampered_unrelated_object_is_refused_before_publication(tmp_path, direction, storage):
    from model.edit_commands import HistoryStepRefused
    from model.object_op_refusal import ObjectOpRefusal

    model, _ = _open(tmp_path)
    cmd = _delete(model)
    cm = model.command_manager
    if direction == "redo":
        assert cm.undo()
    attr = "_before_bytes" if direction == "undo" else "_after_bytes"
    if storage == "file":
        setattr(cmd, attr, as_file(getattr(cmd, attr), model))
    _tamper(cmd, attr)
    before = _state(model)
    with pytest.raises(HistoryStepRefused) as info:
        getattr(cm, direction)()
    assert info.value.reason == ObjectOpRefusal.VECTOR_HISTORY_MISMATCH
    assert _state(model) == before
    assert model.vector_editing_blocked is None and not model.write_gate.active
    with pytest.raises(HistoryStepRefused):  # never transient: the same refusal again, nothing moved
        getattr(cm, direction)()
    assert _state(model) == before


@pytest.mark.parametrize(
    "case",
    [
        "unreadable_bytes", "memory_in_pass", "raise_in_fixup", "raise_in_prepare", "memory_in_book",
        "native_oom_in_open", "native_oom_in_pass", "native_oom_in_slot", "memory_in_slot",
    ],
)
@pytest.mark.parametrize("direction", ["undo", "redo"])
def test_each_pre_swap_failure_is_a_typed_refusal_with_nothing_changed(tmp_path, monkeypatch, case, direction):
    """6a review should-fix 2/4: UNREADABLE and MEMORY are reached, and a raise while fixing up, checking or preparing
    the PRIVATE candidate is a refusal (toast), never the generic "document may be damaged" path.  Both directions
    (6a Carbon slice review 5c: Redo's prepare_step differs)."""
    from model.edit_commands import HistoryStepRefused, MaintenanceBook
    from model.object_op_refusal import ObjectOpRefusal
    from model.vector_paths import commit_state as cs

    model, _ = _open(tmp_path)
    cmd = _delete(model)
    cm = model.command_manager
    if direction == "redo":
        assert cm.undo() and SQUARE in _page_stream(model)
    attr = "_before_bytes" if direction == "undo" else "_after_bytes"
    expected = ObjectOpRefusal.VECTOR_HISTORY_UNREADABLE

    def raise_memory(*_a, **_k):
        raise MemoryError

    if case == "unreadable_bytes":
        setattr(cmd, attr, with_content(getattr(cmd, attr), b"not a pdf at all", model))
    elif case == "memory_in_pass":
        monkeypatch.setattr(cs, "digest_table", raise_memory)
        expected = ObjectOpRefusal.VECTOR_HISTORY_MEMORY
    elif case == "raise_in_fixup":
        def broken_fixup(*_a, **_k):
            raise ValueError("broken sidecar")

        monkeypatch.setattr(commit_module, "_apply_exactness", broken_fixup)
    elif case == "raise_in_prepare":
        def broken_prepare(self, direction, **_kwargs):
            raise KeyError(direction)

        monkeypatch.setattr(CommandManager, "prepare_step", broken_prepare)
    elif case.endswith("_in_slot"):
        # 6a Carbon slice review 1: an allocation failure while ONE slot is digested is not a load error of that
        # slot (which reads as MISMATCH): the per-slot catch must let it through
        def slot_oom(*_a, **_k):
            if case == "memory_in_slot":
                raise MemoryError
            raise fitz.mupdf.FzErrorSystem("malloc (1048576 bytes) failed")

        monkeypatch.setattr(cs, "_digest_slot", slot_oom)
        expected = ObjectOpRefusal.VECTOR_HISTORY_MEMORY
    elif case.startswith("native_oom"):
        # probe P-1 (12-09, PyMuPDF 1.27.1, Windows job-object memory cap): a native allocation failure is
        # FzErrorSystem "code=2: realloc (N bytes) failed", never MemoryError; it is MEMORY, not UNREADABLE
        def native_oom(*_a, **_k):
            raise fitz.mupdf.FzErrorSystem("realloc (43046721 bytes) failed")

        from model.vector_paths import history

        if case == "native_oom_in_open":
            monkeypatch.setattr(history, "candidate_from", native_oom)
        else:
            monkeypatch.setattr(cs, "digest_table", native_oom)
        expected = ObjectOpRefusal.VECTOR_HISTORY_MEMORY
    else:
        assert isinstance(getattr(getattr(cmd, attr), "book", None), MaintenanceBook)
        monkeypatch.setattr(MaintenanceBook, "compute", raise_memory)
        expected = ObjectOpRefusal.VECTOR_HISTORY_MEMORY
    before = _state(model)
    with pytest.raises(HistoryStepRefused) as info:
        getattr(cm, direction)()
    assert type(info.value) is HistoryStepRefused and info.value.reason == expected
    assert _state(model) == before
    assert model.vector_editing_blocked is None and not model.write_gate.active
    # 6b step iv: a MEMORY case restarted on the FILE rung and was refused there too; its live_ copy is gone (the
    # attempt cleared the failure's MuPDF locals before closing, the step entry swept) while the refusal is still held
    assert not list(Path(model.temp_dir.name).glob("live_*"))


def test_adjacent_vector_deletes_share_their_equal_boundary_digest(tmp_path):
    """6a Carbon slice review 4: the budget counts equal chunks once (content-keyed), so two equal packed tables of
    one boundary must also be ONE object in RAM, as the snapshot bytes already are."""
    from model.edit_commands import VectorDeleteCommand
    from model.vector_paths import commit_state as cs

    model, _ = _open(tmp_path)
    try:
        cm = model.command_manager
        snap = model._capture_doc_snapshot()
        exact = cs.BoundaryExactness(model.doc.xref_length(), {}, {}, (model.doc.page_xref(0),))

        def table(fill: bytes) -> cs.PackedTable:
            return cs.PackedTable(bytearray(fill * 4096))  # a fresh object each call

        first = VectorDeleteCommand(
            model, "vector_delete", [0], snap, snap, "v1",
            digest_before=table(b"a"), digest_after=table(b"b"), exact_before=exact, exact_after=exact,
        )
        second = VectorDeleteCommand(
            model, "vector_delete", [0], snap, snap, "v2",
            digest_before=table(b"b"), digest_after=table(b"c"), exact_before=exact, exact_after=exact,
        )
        assert first.vector_digest_after == second.vector_digest_before
        assert first.vector_digest_after is not second.vector_digest_before
        cm.record(first)
        cm.record(second)
        assert second.vector_digest_before is first.vector_digest_after
    finally:
        model.command_manager.mark_saved()
        model.close()


@pytest.mark.parametrize("site", ["digest_slot", "sidecar_check"])
def test_an_allocation_failure_is_never_swallowed_as_an_unreadable_slot(monkeypatch, site):
    """6a Carbon slice review 1: the per-slot catches (a load error, a /Length mismatch) let an out-of-memory error
    through, so the caller can say MEMORY (and 6b can restart on its file rung) instead of "data mismatch"."""
    from model.vector_paths import commit_state as cs

    doc = fitz.open()
    doc.new_page()
    stream = doc.get_new_xref()
    doc.update_object(stream, "<<>>")
    doc.update_stream(stream, b"q Q")

    def oom(*_a, **_k):
        raise fitz.mupdf.FzErrorSystem("realloc (1048576 bytes) failed")

    try:
        if site == "digest_slot":
            monkeypatch.setattr(cs, "_digest_slot", oom)
            with pytest.raises(fitz.mupdf.FzErrorSystem):
                cs.digest_table(doc, graph=False)
        else:
            exact = cs.BoundaryExactness(
                doc.xref_length(), {stream: f"{stream} 0 R"}, {}, tuple(doc.page_xref(i) for i in range(len(doc))),
            )
            monkeypatch.setattr(fitz.Document, "xref_get_key", oom)
            with pytest.raises(fitz.mupdf.FzErrorSystem):
                commit_module.exactness_mismatches(doc, exact)
    finally:
        monkeypatch.undo()
        doc.close()


def _fail_printing(monkeypatch, pos, xref: int, message: str) -> None:
    """MuPDF's printer fails for ``xref`` only, with ``message`` (what ``_print_object`` returns for a MuPDF error)."""
    real = pos._print_object

    def printer(doc, number, *rest):
        return (None, message) if number == xref else real(doc, number, *rest)

    monkeypatch.setattr(pos, "_print_object", printer)


@pytest.mark.parametrize("site", ["xref_object_exact", "digest_table", "commit_read"])
def test_an_allocation_failure_inside_the_exact_printer_is_still_out_of_memory(monkeypatch, site):
    """6b Carbon design review B-1: ``xref_object_exact`` re-raises MuPDF's error as a message-only exception (LS-3);
    the failure is injected where MuPDF raises it (inside the printer), not above ``xref_object_exact``, so the
    per-slot catches must still read it as exhaustion, never as a load error or "no object"."""
    from model.doc_bytes import is_out_of_memory
    from model.vector_paths import commit_state as cs
    from utils import pdf_object_source as pos

    doc = fitz.open()
    doc.new_page()
    stream = doc.get_new_xref()
    doc.update_object(stream, "<<>>")
    doc.update_stream(stream, b"q Q")
    _fail_printing(monkeypatch, pos, stream, "code=2: realloc (43046721 bytes) failed")
    try:
        with pytest.raises(RuntimeError) as info:
            if site == "xref_object_exact":
                pos.xref_object_exact(doc, stream)
            elif site == "digest_table":
                cs.digest_table(doc, graph=False)
            else:
                commit_module._read(doc, stream)
        assert is_out_of_memory(info.value)
    finally:
        monkeypatch.undo()
        doc.close()


def test_a_load_error_from_the_exact_printer_is_still_a_load_error(monkeypatch):
    """B-1's other side: a MuPDF error that is not exhaustion keeps its meaning (a load error, D22)."""
    from model.doc_bytes import is_out_of_memory
    from model.vector_paths import commit_state as cs
    from utils import pdf_object_source as pos

    doc = fitz.open()
    doc.new_page()
    stream = doc.get_new_xref()
    doc.update_object(stream, "<<>>")
    doc.update_stream(stream, b"q Q")
    _fail_printing(monkeypatch, pos, stream, "code=2: cannot find object in xref (5 0 R)")
    try:
        with pytest.raises(RuntimeError) as info:
            pos.xref_object_exact(doc, stream)
        assert not is_out_of_memory(info.value)
        assert commit_module._read(doc, stream) is None
        assert cs.digest_table(doc, graph=False).load_errors
    finally:
        monkeypatch.undo()
        doc.close()


@pytest.mark.parametrize("branch", ["no_private_printer", "non_ascii_print"])
def test_an_allocation_failure_in_the_xref_object_fallback_is_still_out_of_memory(monkeypatch, branch):
    """Carbon 12-14 (B-1 review, item 2): both fallbacks to ``doc.xref_object`` re-raise MuPDF's error as
    ``MuPdfObjectError`` too, so exhaustion there is not a load error either; a non-exhaustion error stays one."""
    from model.doc_bytes import is_out_of_memory
    from utils import pdf_object_source as pos

    doc = fitz.open()
    doc.new_page()
    stream = doc.get_new_xref()
    doc.update_object(stream, "<<>>")
    doc.update_stream(stream, b"q Q")
    if branch == "no_private_printer":
        monkeypatch.setattr(pos, "_private", lambda names: None)
    else:
        monkeypatch.setattr(pos, "_print_object", lambda *a: (b"<</A (\xff)>>", ""))
    message = {"text": "code=2: realloc (43046721 bytes) failed"}

    def failing(self, xref, compressed=False):
        raise RuntimeError(message["text"])

    monkeypatch.setattr(fitz.Document, "xref_object", failing)
    try:
        with pytest.raises(pos.MuPdfObjectError) as info:
            pos.xref_object_exact(doc, stream)
        assert is_out_of_memory(info.value)
        assert info.value.__context__ is None and info.value.__cause__ is None  # LS-3: message only
        message["text"] = "code=2: cannot find object in xref (5 0 R)"
        with pytest.raises(pos.MuPdfObjectError) as info:
            pos.xref_object_exact(doc, stream)
        assert not is_out_of_memory(info.value)
    finally:
        monkeypatch.undo()
        doc.close()


def test_an_allocation_failure_while_verifying_the_published_digest_does_not_latch(monkeypatch):
    """Carbon 12-14 (B-1 review, item 1): ``verify_vector_digest`` caught every exception and latched vector editing
    off as a restore mismatch, so exhaustion during the pass (now raised by B-1) blocked the session for good.
    Exhaustion propagates and latches nothing; any other failure still latches."""
    from model.doc_bytes import is_out_of_memory
    from model.pdf_model import PDFModel
    from model.vector_paths import commit_state as cs

    doc = fitz.open()
    doc.new_page()

    class Host:
        vector_editing_blocked = None
        vector_last_pass_ms = 0.0

    host = Host()
    host.doc = doc
    table = cs.digest_table(doc)

    def exhausted(*a, **k):
        raise fitz.mupdf.FzErrorSystem("realloc (43046721 bytes) failed")

    monkeypatch.setattr(cs, "digest_table", exhausted)
    try:
        with pytest.raises(Exception) as info:
            PDFModel.verify_vector_digest(host, table)
        assert is_out_of_memory(info.value)
        assert host.vector_editing_blocked is None
        monkeypatch.setattr(cs, "digest_table", lambda *a, **k: (_ for _ in ()).throw(ValueError("broken")))
        assert PDFModel.verify_vector_digest(host, table) is False
        assert host.vector_editing_blocked is not None
    finally:
        monkeypatch.undo()
        doc.close()


# ---- 2. no false refusal ---------------------------------------------------------------------------------------
@pytest.mark.parametrize("fixture", ["floor_raised", "trailing_free"])
def test_undo_and_redo_verify_with_padding_differences(tmp_path, monkeypatch, fixture):
    calls = _spy_executor(monkeypatch)
    model, _ = _open(tmp_path, _raw_pdf(extra_free=4 if fixture == "trailing_free" else 0))
    cmd = _delete(model)
    if fixture == "floor_raised":
        model._raise_reserved_xref_length(model.doc.xref_length() + 7)  # the path an append save takes
    cm = model.command_manager
    assert cm.undo() and SQUARE in _page_stream(model)
    assert cm.redo() and SQUARE not in _page_stream(model)
    assert cm.undo() and SQUARE in _page_stream(model)
    assert calls == ["undo", "redo", "undo"]
    assert model.doc.xref_length() >= model.reserved_xref_length
    bad = commit_module.exactness_mismatches(model.doc, cmd.exact_before)
    if fixture == "floor_raised":  # the published handle is padded past the sidecar's length: only that may differ
        bad = [b for b in bad if not b.startswith("xref length ")]  # (6a Carbon slice review 5d)
    assert bad == []


def test_undo_and_redo_put_the_trailer_back_when_the_snapshot_kept_the_writers_trailer(tmp_path, monkeypatch):
    calls = _spy_executor(monkeypatch)
    monkeypatch.setattr(commit_module, "_with_trailer", lambda data, wanted: data)  # the fallback: layout unknown
    model, _ = _open(tmp_path)
    wanted = _trailer(model.doc)
    assert wanted["/CustomKey"] == "(keep me)"
    _delete(model)
    cm = model.command_manager
    assert cm.undo() and _trailer(model.doc) == wanted
    assert cm.redo() and _trailer(model.doc) == wanted
    assert calls == ["undo", "redo"]


# ---- 3. exactness (B-lite): indirect /Length and trailer back --------------------------------------------------
def test_undo_restores_the_files_indirect_lengths_and_trailer(tmp_path):
    model, path = _open(tmp_path)
    _delete(model)
    assert model.command_manager.undo()
    disk = fitz.open(str(path))
    try:
        bad = commit_module._source_mismatches(disk, model.doc, -2, frozenset(), frozenset())
    finally:
        disk.close()
    assert bad == []
    assert "/Length 5 0 R" in xref_object_exact(model.doc, 4)
    assert "/Length 8 0 R" in xref_object_exact(model.doc, 7)


def test_redo_restores_the_exact_objects_of_the_published_delete(tmp_path):
    model, _ = _open(tmp_path)
    _delete(model)
    after, trailer = _objects(model.doc)[0], _trailer(model.doc)
    cm = model.command_manager
    assert cm.undo() and cm.redo()
    assert _objects(model.doc)[0] == after and _trailer(model.doc) == trailer  # /Size is the writer's (storage)


# ---- 4. a tampered sidecar is refused, never silently fixed ----------------------------------------------------
def test_a_sidecar_entry_naming_another_length_is_refused(tmp_path):
    from model.edit_commands import HistoryStepRefused
    from model.object_op_refusal import ObjectOpRefusal

    model, _ = _open(tmp_path)
    cmd = _delete(model)
    exact = cmd.exact_before
    assert exact.length_refs.get(7) == "8 0 R"
    cmd.exact_before = dataclasses.replace(exact, length_refs={**exact.length_refs, 7: "5 0 R"})  # 5 holds BODY's length
    before = _state(model)
    with pytest.raises(HistoryStepRefused) as info:
        model.command_manager.undo()
    assert info.value.reason == ObjectOpRefusal.VECTOR_HISTORY_MISMATCH
    assert _state(model) == before


# ---- 5. the fault matrix of an undo -----------------------------------------------------------------------------
READ_ONLY = frozenset(
    {
        "page_xref", "xref_length", "xref_get_key", "xref_object", "xref_stream", "xref_stream_raw", "xref_is_stream",
        "load_page", "get_contents", "__getitem__", "__len__", "page_count", "is_closed", "is_encrypted", "needs_pass",
        "xref_get_keys", "__repr__", "__str__", "__bool__", "__del__", "__enter__", "__exit__", "__init__", "_getPageInfo",
        "metadata", "name", "get_page_xobjects", "_get_page_objects", "xref_is_font", "xref_is_image", "xref_is_xobject",
        "is_form_pdf", "_pdf_page", "is_pdf", "is_dirty", "permissions", "isPDF", "get_xml_metadata", "_page_xref", "pdf_catalog",
    }
)
MANAGER_CALLS = ("prepare_step", "check_prepared", "_dedup_top_snapshot_pair", "_trim_undo_stack_if_needed", "_note_verified_step")


class _Counter:
    def __init__(self, fail_at: int | None) -> None:
        self.n = 0
        self.fail_at = fail_at
        self.fired = False
        self.swap_at: int | None = None
        self.names: list[str] = []

    def install(self, mp: pytest.MonkeyPatch) -> None:
        for cls in (fitz.Document, fitz.Page):
            for name in dir(cls):
                if name in READ_ONLY or (name.startswith("__") and name.endswith("__")):
                    continue
                attr = getattr(cls, name, None)
                if not callable(attr) or isinstance(attr, type):
                    continue
                mp.setattr(cls, name, self._wrap(cls.__name__ + "." + name, attr))
        mp.setattr(commit_module, "xref_set_key_exact", self._wrap("xref_set_key_exact", commit_module.xref_set_key_exact))
        for name in MANAGER_CALLS:
            mp.setattr(CommandManager, name, self._wrap("CommandManager." + name, getattr(CommandManager, name)))

    def _wrap(self, label: str, fn):
        def call(*a, **k):
            self.n += 1
            self.names.append(label)
            if self.fail_at is not None and self.n == self.fail_at and not self.fired:
                self.fired = True
                raise RuntimeError(f"injected fault at call {self.n} ({label})")
            return fn(*a, **k)

        call.__name__ = getattr(fn, "__name__", "call")
        return call


def _undo_counted(model: PDFModel, counter: _Counter):
    gc.collect()
    gc.disable()
    try:
        with pytest.MonkeyPatch.context() as mp:
            real_install = CommandManager.install_prepared

            def install(self, prepared):  # the first assignment of the swap: admission is behind it
                counter.swap_at = counter.n
                return real_install(self, prepared)

            mp.setattr(CommandManager, "install_prepared", install)
            counter.install(mp)
            try:
                return model.command_manager.undo(), None
            except Exception as exc:  # noqa: BLE001 - the matrix records what reached the caller
                return None, exc
    finally:
        gc.enable()


def test_every_nth_call_failure_of_an_undo_leaves_the_document_or_a_verified_successor(tmp_path):
    (tmp_path / "trace").mkdir()
    model, _ = _open(tmp_path / "trace")
    _delete(model)
    counter = _Counter(None)
    result, exc = _undo_counted(model, counter)
    assert result is True and exc is None
    total = counter.n
    assert counter.swap_at is not None and counter.swap_at < total, counter.names
    failures = []
    for n in range(1, total + 1):
        sub = tmp_path / f"n{n}"
        sub.mkdir()
        victim, _ = _open(sub)
        cmd = _delete(victim)
        before = _state(victim)
        c = _Counter(n)
        result, exc = _undo_counted(victim, c)
        label = c.names[n - 1] if len(c.names) >= n else "?"
        cm = victim.command_manager
        if c.swap_at is not None and n > c.swap_at:
            if exc is not None or result is not True:
                failures.append((n, label, f"a fault after the swap reached the caller: {exc!r}"))
            elif not victim.verify_vector_digest(cmd.vector_digest_before):
                failures.append((n, label, "the successor does not verify"))
            elif commit_module.exactness_mismatches(victim.doc, cmd.exact_before):
                failures.append((n, label, "the successor fails the sidecar check"))
            elif (cm.undo_count, cm.redo_count) != (0, 1):
                failures.append((n, label, f"the stack moved {(cm.undo_count, cm.redo_count)}"))
            continue
        if result is True:
            if c.fired:
                failures.append((n, label, "the undo succeeded despite the fault before the swap"))
            continue
        if _state(victim) != before:
            failures.append((n, label, "state changed by a fault before the swap"))
        if victim.vector_editing_blocked is not None or victim.write_gate.active:
            failures.append((n, label, "latched or gate held"))
    assert not failures, failures


# ---- 6. a raise after the swap never reaches the caller ---------------------------------------------------------
@pytest.mark.parametrize("where", ["post_swap", "manager_tail", "on_published"])
def test_a_raise_after_the_swap_is_logged_and_the_step_stays_published(tmp_path, monkeypatch, where):
    model, _ = _open(tmp_path)
    cmd = _delete(model)
    leases: list = []
    gate = model.write_gate
    real_begin = gate.begin

    def begin(kind, session_id=None, **options):
        lease = real_begin(kind, session_id, **options)
        leases.append(lease)
        return lease

    monkeypatch.setattr(gate, "begin", begin)

    def boom(*_a, **_k):
        raise RuntimeError(f"injected {where}")

    refreshed: list = []

    def on_published(command) -> None:
        refreshed.append(command)
        if where == "on_published":
            raise RuntimeError("the refresh failed")

    if where == "post_swap":
        monkeypatch.setattr(model, "_retire_dead_handle_results", boom)
    elif where == "manager_tail":
        monkeypatch.setattr(CommandManager, "_note_verified_step", boom)
    cm = model.command_manager
    assert cm.undo(on_published=on_published) is True
    steps = [lease for lease in leases if lease.kind == "vector_undo"]
    assert len(steps) == 1 and steps[0].published
    assert refreshed == [cmd]
    assert (cm.undo_count, cm.redo_count) == (0, 1)
    assert model.verify_vector_digest(cmd.vector_digest_before) and SQUARE in _page_stream(model)
    assert not gate.active


# ---- 7. stale at admission ---------------------------------------------------------------------------------------
@pytest.mark.parametrize("hook", ["handle", "history"])
def test_a_change_during_the_verification_is_refused_stale_and_a_retry_works(tmp_path, hook):
    from model.edit_commands import HistoryStepRefused
    from model.object_op_refusal import ObjectOpRefusal

    model, _ = _open(tmp_path)
    cmd = _delete(model)
    cm = model.command_manager
    fired: list = []

    def on_yield(_done: int, _total: int) -> None:
        if fired:
            return
        session = model._active_session()
        if hook == "handle":
            fired.append(session.doc)
            session.doc = fitz.open("pdf", session.doc.tobytes(garbage=0, no_new_id=1))
        else:
            fired.append(None)
            cm.revision = next_revision()

    stacks = (list(cm._undo_stack), list(cm._redo_stack))
    with pytest.raises(HistoryStepRefused) as info:
        cm.undo(on_yield=on_yield)
    assert info.value.reason == ObjectOpRefusal.VECTOR_HISTORY_STALE
    assert fired and (list(cm._undo_stack), list(cm._redo_stack)) == stacks and cm._undo_stack[-1] is cmd
    assert SQUARE not in _page_stream(model) and not model.write_gate.active
    assert cm.undo() and SQUARE in _page_stream(model)
    if fired[0] is not None:
        fired[0].close()


# ---- 8. D24 -----------------------------------------------------------------------------------------------------
def test_the_history_of_an_inactive_session_refuses_before_any_open(tmp_path, monkeypatch):
    from model.edit_commands import HistoryOwnerMismatch

    model, _ = _open(tmp_path, name="a.pdf")
    _delete(model)
    history_a = model.command_manager
    _open(tmp_path, _raw_pdf(), name="b.pdf", model=model)
    opens: list = []
    real_open = fitz.open

    def spy_open(*a, **k):
        opens.append(a[:1])
        return real_open(*a, **k)

    monkeypatch.setattr(fitz, "open", spy_open)
    with pytest.raises(HistoryOwnerMismatch):
        history_a.undo()
    assert opens == [] and history_a.undo_count == 1


# ---- 9. no unverified route ---------------------------------------------------------------------------------------
def test_a_vector_delete_command_cannot_be_restored_unverified(tmp_path):
    from model.edit_commands import UnverifiedHistoryStep, VectorDeleteCommand

    model, _ = _open(tmp_path)
    cmd = _delete(model)
    assert isinstance(cmd, VectorDeleteCommand)
    before = _state(model)
    with pytest.raises(UnverifiedHistoryStep):
        cmd.undo()
    with pytest.raises(UnverifiedHistoryStep):
        cmd.execute()
    standalone = CommandManager()  # no executor bound: refused, not restored
    standalone._undo_stack.append(cmd)
    with pytest.raises(UnverifiedHistoryStep):
        standalone.undo()
    assert _state(model) == before


def test_only_the_commit_builds_the_command_and_only_the_manager_calls_the_executor():
    built: set[str] = set()
    calls: set[str] = set()
    for folder in ("model", "controller", "view", "utils"):
        for path in (REPO_ROOT / folder).rglob("*.py"):
            text = path.read_text(encoding="utf-8-sig")
            rel = path.relative_to(REPO_ROOT).as_posix()
            if re.search(r"(?<!class )\bVectorDeleteCommand\(", text):
                built.add(rel)
            if re.search(r"\bhistory_executor\(", text):
                calls.add(rel)
    assert built == {"model/vector_paths/commit.py"}
    assert calls == {"model/edit_commands.py"}


# ---- 10. bookkeeping ------------------------------------------------------------------------------------------------
def test_save_then_delete_then_undo_reads_as_saved(tmp_path, monkeypatch):
    calls = _spy_executor(monkeypatch)
    model, _ = _open(tmp_path)
    model.save_as(str(tmp_path / "saved.pdf"))
    _index(model)
    _delete(model)
    cm = model.command_manager
    assert cm.has_pending_changes()
    assert cm.undo()
    assert not cm.has_pending_changes() and cm.rewound_since_saved
    assert calls == ["undo"]


def test_delete_save_undo_redo_keeps_the_bookkeeping(tmp_path, monkeypatch):
    model, _ = _open(tmp_path)
    cmd = _delete(model)
    model.save_as(str(tmp_path / "saved.pdf"))
    # A secure save (latched by the delete) reopens in memory, so no undo of a vector delete ever replaces a private
    # live_*.pdf handle (measured 12-08): the post-swap retire call is pinned by a spy instead (D34).
    retired: list = []
    real_retire = model._retire_replaced_handle
    monkeypatch.setattr(model, "_retire_replaced_handle", lambda old, new: (retired.append((old, new)), real_retire(old, new))[1])
    cm = model.command_manager
    edit_count = model.edit_count
    page_states: list = []
    real_restore = model.tools.restore_page_state
    monkeypatch.setattr(
        model.tools, "restore_page_state", lambda sid, states: (page_states.append(states), real_restore(sid, states))[1],
    )
    invalidated: list = []
    model._source_run_resolver = SimpleNamespace(invalidate=invalidated.append)
    model.pending_edits = [{"page_idx": 0, "rect": fitz.Rect(1, 1, 2, 2)}]  # not in the snapshot's book
    model.fidelity_protected_pages.add(1)
    assert not cm.has_pending_changes()
    source = model.doc
    assert cm.undo()
    assert retired == [(source, model.doc)]
    assert model.xref_epoch == cmd._before_bytes.xref_epoch
    assert cm.has_pending_changes() and cm.rewound_since_saved
    assert model.edit_count == edit_count and model.secure_save_required
    assert model.live_vector_selection_token() is None and model._vector_index_cache() == {}
    assert model.pending_edits == [] and model.fidelity_protected_pages == set()  # the book of the snapshot
    assert 0 in invalidated  # the affected page (0-based)
    assert page_states == [cmd._before_bytes.page_state]
    assert cm.redo()
    assert model.xref_epoch == cmd._after_bytes.xref_epoch
    assert not cm.has_pending_changes() and model.edit_count == edit_count and model.secure_save_required
    assert len(page_states) == 2


# ---- 11. the budget counts the stored tables ---------------------------------------------------------------------
def test_the_stored_tables_are_packed_and_counted(tmp_path):
    from model.vector_paths import commit_state as cs

    model, _ = _open(tmp_path)
    cmd = _delete(model)
    for table in (cmd.vector_digest_before, cmd.vector_digest_after):
        assert isinstance(table, cs.PackedTable) and not hasattr(table, "edges") and not hasattr(table, "edge_keys")
    assert cmd.vector_digest_before.xref_length == cmd.exact_before.xref_length
    assert cmd.vector_digest_after.xref_length == cmd.exact_after.xref_length
    from model.edit_commands import revision_hash, revision_size

    chunks = cmd._snapshot_chunks()
    assert chunks[0] is cmd._before_bytes and chunks[1] is cmd._after_bytes  # RAM boundaries are chunks
    assert chunks[2] is cmd.vector_digest_before and chunks[3] is cmd.vector_digest_after and len(chunks) == 5
    unique = {revision_hash(c): revision_size(c) for c in chunks}  # content-keyed, through the revision API
    assert model.command_manager._unique_byte_total() == sum(unique.values())
    cmd._before_bytes = as_file(cmd._before_bytes, model)  # a FILE boundary is no RAM chunk (design 2.1)
    assert cmd._snapshot_chunks()[0] is cmd._after_bytes and len(cmd._snapshot_chunks()) == 4


def test_eviction_counts_the_stored_tables(tmp_path):
    model, _ = _open(tmp_path)
    cm = model.command_manager
    first = _delete(model)
    _delete(model, (70.0, 30.0))
    assert cm.undo_count == 2
    from model.edit_commands import revision_hash, revision_size

    boundaries = [b for c in cm._undo_stack for b in c.stored_boundaries()]
    snapshots = {revision_hash(b): revision_size(b) for b in boundaries}
    cm.MAX_UNDO_STACK_BYTES = sum(snapshots.values()) + 16  # both deletes' snapshots fit, not their tables
    cm._trim_undo_stack_if_needed()
    assert cm.undo_count == 1 and cm._undo_stack[0] is not first


# ---- 12. two deletes sharing a deduplicated boundary ----------------------------------------------------------------
def test_two_deletes_with_a_shared_boundary_verify_with_their_own_sidecars(tmp_path, monkeypatch):
    calls = _spy_executor(monkeypatch)
    used: list = []
    real_apply = commit_module._apply_exactness
    monkeypatch.setattr(commit_module, "_apply_exactness", lambda doc, exact, *pace: (used.append(exact), real_apply(doc, exact, *pace))[1])
    model, _ = _open(tmp_path, _fitz_pdf())  # no custom trailer key: the two boundaries are byte-equal
    v1 = _delete(model)
    v2 = _delete(model, (70.0, 30.0))
    assert v2._before_bytes is v1._after_bytes  # deduplicated
    cm = model.command_manager
    used.clear()
    assert cm.undo() and cm.undo() and cm.redo() and cm.redo()
    assert calls == ["undo", "undo", "redo", "redo"]
    assert [id(e) for e in used] == [id(v2.exact_before), id(v1.exact_before), id(v1.exact_after), id(v2.exact_after)]
    assert SQUARE not in _page_stream(model) and LINE not in _page_stream(model)


# ---- 13. interleaving with a text edit --------------------------------------------------------------------------------
def test_vector_and_text_steps_interleave(tmp_path, monkeypatch):
    from model.edit_commands import EditTextCommand

    calls = _spy_executor(monkeypatch)
    model, _ = _open(tmp_path, _text_pdf())

    def state():
        return (_page_stream(model, 0), model.doc[1].get_text("text"))

    s0 = state()
    _delete(model)
    s1 = state()
    model.ensure_page_index_built(2)
    target = next(b for b in model.block_manager.get_blocks(1) if "Hello" in b.text)
    cmd_e = EditTextCommand(
        model=model, page_num=2, rect=target.layout_rect, new_text="Edited text", font="helv", size=14.0,
        color=(0, 0, 0), original_text=target.text, vertical_shift_left=True,
        page_snapshot_bytes=model._capture_page_snapshot(1), old_block_id=target.block_id, old_block_text=target.text,
    )
    cm = model.command_manager
    cm.execute(cmd_e)
    s2 = state()
    assert "Edited" in s2[1] and s2[0] == s1[0]
    assert cm.undo() and state() == s1
    assert cm.undo() and state() == s0
    assert cm.redo() and state() == s1
    assert cm.redo() and state() == s2  # E's page snapshot epoch is still valid after V's candidate swap
    assert calls == ["undo", "redo"]


# ---- 14. revisions ------------------------------------------------------------------------------------------------------
def test_a_verified_step_installs_one_revision_and_a_refusal_moves_none(tmp_path, monkeypatch):
    from model.edit_commands import HistoryStepRefused

    model, _ = _open(tmp_path)
    cmd = _delete(model)
    installed: list = []
    real_publish = model._publish_candidate

    def publish(*a, **k):
        out = real_publish(*a, **k)
        installed.append(model.content_revision)
        return out

    monkeypatch.setattr(model, "_publish_candidate", publish)
    cm = model.command_manager
    assert cm.undo()
    assert installed == [model.content_revision]
    _tamper(cmd, "_after_bytes")
    revision = model.content_revision
    with pytest.raises(HistoryStepRefused):
        cm.redo()
    assert model.content_revision == revision


def test_a_legacy_command_that_refuses_still_bumps_the_revision():
    class Refusing:
        description = "refusing"

        def undo(self):
            return False

        def _snapshot_chunks(self):
            return ()

        def stored_boundaries(self):  # what the reachability sweep reads (design 2.2): no boundary at all
            return ()

    cm = CommandManager()
    cm._undo_stack.append(Refusing())
    revision = cm.revision
    assert cm.undo() is False
    assert cm.revision != revision and cm.undo_count == 1


# ---- 15. no unpumped stretch: the sidecar check yields too ---------------------------------------------------------
def test_the_sidecar_check_yields_as_well_as_the_digest_pass(tmp_path, monkeypatch):
    import inspect

    from model.vector_paths import history

    monkeypatch.setattr(history, "HISTORY_YIELD_MS", 0)
    model, _ = _open(tmp_path, _raw_pdf(orphans=40))
    cmd = _delete(model)
    assert len(cmd.exact_before.length_refs) >= 40
    callers: list[str] = []

    def on_yield(_done: int, _total: int) -> None:
        callers.append(inspect.stack()[1].function)

    assert model.command_manager.undo(on_yield=on_yield)
    assert "digest_table" in callers
    assert callers.count("exactness_mismatches") >= 10


# ---- 16. OCR queued during the pumped verification ----------------------------------------------------------------------
def test_ocr_queued_during_the_verification_drains_after_the_release(tmp_path):
    from model.write_gate import Deferred

    model, _ = _open(tmp_path)
    _delete(model)
    span = SimpleNamespace(bbox=(20.0, 20.0, 120.0, 40.0), text="hello ocr", confidence=90.0)
    outcomes: list = []
    keys = {1: model.ocr_source_key(1), 2: model.ocr_source_key(2)}

    def on_yield(done: int, total: int) -> None:
        if done == total and not outcomes:
            outcomes.append(model.submit_ocr_page(2, [span], source=keys[2]))
            outcomes.append(model.submit_ocr_page(1, [span], source=keys[1]))  # page 1 changes with this undo

    assert model.command_manager.undo(on_yield=on_yield)
    assert len(outcomes) == 2 and all(isinstance(o, Deferred) for o in outcomes)
    assert model.pending_ocr_count == 0
    assert "hello ocr" in model.doc[1].get_text()
    assert "hello ocr" not in model.doc[0].get_text()  # Stale: the page changed


# ---- 17. prepare_step is a hand-written stack move -------------------------------------------------------------------------
class _Legacy(SnapshotCommand):
    calls: list = []

    def execute(self):
        _Legacy.calls.append("execute")

    def undo(self):
        _Legacy.calls.append("undo")


def _history(budget: int | None = None) -> CommandManager:
    cm = CommandManager()
    data = [DocSnapshot.of(bytes([i]) * 64, None) for i in range(4)]
    for i in range(3):
        cm._undo_stack.append(_Legacy(None, "x", [1], data[i], data[i + 1], f"c{i}"))
    if budget is not None:
        cm.MAX_UNDO_STACK_BYTES = budget
    return cm


def _copy(cm: CommandManager) -> CommandManager:
    twin = CommandManager()
    twin._undo_stack, twin._redo_stack = list(cm._undo_stack), list(cm._redo_stack)
    twin._saved_marker, twin._rewound_since_saved = cm._saved_marker, cm._rewound_since_saved
    twin.MAX_UNDO_STACK_BYTES = cm.MAX_UNDO_STACK_BYTES
    return twin


@pytest.mark.parametrize("case", ["undo", "redo", "redo_dedup_trim"])
def test_prepare_step_moves_private_stacks_only(monkeypatch, case):
    opens: list = []
    monkeypatch.setattr(fitz, "open", lambda *a, **k: opens.append(a))
    cm = _history()
    executor_calls: list = []
    cm.history_executor = lambda *a, **k: executor_calls.append(a)
    cm.mark_saved()
    if case != "undo":
        twin = _copy(cm)
        twin.undo()
        cm._undo_stack, cm._redo_stack = twin._undo_stack, twin._redo_stack
        if case == "redo_dedup_trim":
            top = cm._redo_stack[-1]
            top._before_bytes = DocSnapshot.of(stored_content(cm._undo_stack[-1]._after_bytes), None)  # equal, not same
            cm.MAX_UNDO_STACK_BYTES = 64 * 3
    _Legacy.calls.clear()
    live = (list(cm._undo_stack), list(cm._redo_stack), cm._saved_marker, cm._rewound_since_saved)
    twin = _copy(cm)
    direction = "undo" if case == "undo" else "redo"
    prepared = cm.prepare_step(direction)
    assert opens == [] and executor_calls == [] and _Legacy.calls == []
    assert (list(cm._undo_stack), list(cm._redo_stack), cm._saved_marker, cm._rewound_since_saved) == live
    assert getattr(twin, direction)() is True
    assert prepared.undo == twin._undo_stack and prepared.redo == twin._redo_stack
    assert prepared.saved_marker is twin._saved_marker and prepared.rewound_since_saved == twin._rewound_since_saved
    if case == "redo_dedup_trim":
        assert len(prepared.undo) < 3  # the trim ran on the copies
