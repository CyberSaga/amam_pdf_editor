"""B7 drafts step 3 (plans/b7-drafts.md Order 3): a vector commit writes a private RAM draft that one swap publishes.

Red first.  The published handle stays byte-identical (every object, every raw stream, the exact trailer) until the
swap; a failure before it leaves the published document and the history as they were; the swap installs a new
handle and closes the old one; history entries carry their session and a foreign undo is refused; the edited
stream's /Length is exact and untouched indirect /Length references survive; the trailer (/ID, custom keys) is kept;
the vector index cache belongs to a session.  Fixtures are built in the test with fitz or as raw bytes.
"""

from __future__ import annotations

import sys
from pathlib import Path

import fitz
import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from model.edit_commands import SnapshotCommand  # noqa: E402
from model.object_op_refusal import ObjectOpRefusal  # noqa: E402
from model.object_requests import VectorSelectionQuery  # noqa: E402
from model.pdf_model import PDFModel  # noqa: E402
from model.vector_paths.edit import plan_delete  # noqa: E402
from model.vector_paths.scan import scan_page  # noqa: E402
from utils.pdf_object_source import xref_object_exact  # noqa: E402

BODY = b"0 0 0 RG 1 w 20 370 m 120 370 l S 1 0 0 rg 150 160 40 40 re f"
SECOND = b"0 0 1 rg 30 30 60 60 re f"
SQUARE = b"150 160 40 40 re f"
LINE = b"20 370 m 120 370 l S"


def _raw_pdf(reordered: bool = False) -> bytes:
    """Two pages; both content streams carry an INDIRECT /Length; the trailer has a custom key and an /ID.
    ``reordered``: dictionaries in an order MuPDF's writer does not keep (/Type last, a nested /Group), as in
    real files (hvac-dwg: 1,438 of 10,679 objects re-printed by a full write, measured 12-03)."""
    if reordered:
        page1 = b"<< /Parent 2 0 R /MediaBox [0 0 300 400] /Contents 4 0 R /Type /Page >>"
        page2 = (
            b"<< /Group << /S /Transparency /CS /DeviceRGB /Type /Group >> /Parent 2 0 R"
            b" /MediaBox [0 0 300 400] /Contents 7 0 R /Type /Page >>"
        )
    else:
        page1 = b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 300 400] /Contents 4 0 R >>"
        page2 = b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 300 400] /Contents 7 0 R >>"
    objs = [
        b"<< /Pages 2 0 R /Type /Catalog >>" if reordered else b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R 6 0 R] /Count 2 >>",
        page1,
        b"<< /Length 5 0 R >>\nstream\n" + BODY + b"\nendstream",
        str(len(BODY)).encode(),
        page2,
        b"<< /Length 8 0 R >>\nstream\n" + SECOND + b"\nendstream",
        str(len(SECOND)).encode(),
    ]
    out = bytearray(b"%PDF-1.7\n")
    offsets = []
    for number, body in enumerate(objs, 1):
        offsets.append(len(out))
        out += f"{number} 0 obj\n".encode() + body + b"\nendobj\n"
    xref_at = len(out)
    out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode()
    for offset in offsets:
        out += f"{offset:010d} 00000 n \n".encode()
    out += (
        f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R /CustomKey (keep me) "
        f"/ID [<00112233445566778899AABBCCDDEEFF> <FFEEDDCCBBAA99887766554433221100>] >>\n"
        f"startxref\n{xref_at}\n%%EOF\n"
    ).encode()
    return bytes(out)


def _fitz_pdf() -> bytes:
    doc = fitz.open()
    for _ in range(2):
        page = doc.new_page(width=300, height=400)
        page.insert_text((5, 5), " ")
        doc.update_stream(page.get_contents()[0], BODY)
    data = doc.tobytes()
    doc.close()
    return data


BUILDERS = {"raw": _raw_pdf, "fitz": _fitz_pdf, "reordered": lambda: _raw_pdf(reordered=True)}


def _open(tmp_path: Path, kind: str = "raw", name: str = "a.pdf", model: PDFModel | None = None) -> PDFModel:
    path = tmp_path / name
    path.write_bytes(BUILDERS[kind]())
    model = model or PDFModel()
    model.open_pdf(str(path), append=model.get_active_session_id() is not None)
    streams, frame, _capture = model.vector_page_source(1)
    model.install_vector_index(1, scan_page(list(streams), frame))
    return model


def _plan(model: PDFModel, point: tuple[float, float] = (170.0, 220.0)):
    info = model.vector_select(VectorSelectionQuery(1, (*point, *point), 1.0, "click", "replace"))
    assert info is not None and info.count == 1
    return info.token, plan_delete(*model.vector_plan_inputs(info.token))


def _objects(doc: fitz.Document) -> tuple:
    """Every xref's exact object text and raw stream, and the exact trailer text."""
    rows = []
    for xref in range(1, doc.xref_length()):
        text = xref_object_exact(doc, xref)
        raw = doc.xref_stream_raw(xref) if doc.xref_is_stream(xref) else b""
        rows.append((xref, text, raw))
    return tuple(rows), xref_object_exact(doc, -1)


def _page_stream(model: PDFModel, page: int = 0) -> bytes:
    return b"".join(model.doc.xref_stream(x) for x in model.doc[page].get_contents())


def _history(model: PDFModel) -> tuple:
    cm = model.command_manager
    return (list(cm._undo_stack), list(cm._redo_stack), cm._saved_marker, cm.revision)


def _trailer_entries(doc: fitz.Document) -> dict[str, str]:
    from model.vector_paths.commit_state import exact_dict_items

    items = exact_dict_items(xref_object_exact(doc, -1))
    assert items is not None
    return {k: v for k, v in items if k not in ("/Size", "/Prev", "/XRefStm")}


# ---- the published handle is untouched until the one swap -----------------------------------------------------
@pytest.mark.parametrize("kind", sorted(BUILDERS))
def test_the_published_handle_is_byte_identical_until_the_swap(tmp_path, kind):
    model = _open(tmp_path, kind)
    token, plan = _plan(model)
    source = model.doc
    before = _objects(source)
    seen: list[tuple[bool, bool]] = []

    def on_yield(done: int, total: int) -> None:
        if done == total:  # T0 and T1 (the slow path pumps at both)
            seen.append((model.doc is source, _objects(source) == before))

    model.vector_last_pass_ms = 1000.0
    result = model.commit_vector_plan(plan, token, on_yield=on_yield)
    assert result is not None, model.last_object_op_refusal
    assert len(seen) >= 2 and all(same and untouched for same, untouched in seen), seen
    assert SQUARE not in _page_stream(model) and LINE in _page_stream(model)


def test_the_swap_installs_a_new_handle_and_closes_the_replaced_one(tmp_path):
    model = _open(tmp_path)
    token, plan = _plan(model)
    source, generation, epoch = model.doc, model.handle_generation, model.xref_epoch
    assert model.commit_vector_plan(plan, token) is not None
    assert model.doc is not source and source.is_closed
    assert model.handle_generation != generation
    assert model.xref_epoch == epoch  # numbering verified identical: page snapshots of the old handle stay valid
    assert model.edit_count == 1 and model.secure_save_required
    assert model.vector_index(1) is plan.derived  # bound to the published handle and revision


# ---- a failure before the swap: nothing published, nothing to put back ----------------------------------------
def test_a_failure_at_the_t1_yield_leaves_the_same_handle_untouched(tmp_path):
    model = _open(tmp_path)
    token, plan = _plan(model)
    source, generation, before, history = model.doc, model.handle_generation, _objects(model.doc), _history(model)
    finals = [0]

    def on_yield(done: int, total: int) -> None:
        if done == total:
            finals[0] += 1
            if finals[0] == 2:
                raise RuntimeError("injected at T1")

    model.vector_last_pass_ms = 1000.0
    assert model.commit_vector_plan(plan, token, on_yield=on_yield) is None
    assert finals[0] == 2
    assert model.doc is source and model.handle_generation == generation and _objects(source) == before
    assert _history(model) == history and model.edit_count == 0 and not model.secure_save_required
    assert model.vector_editing_blocked is None and not model.write_gate.active


@pytest.mark.parametrize("where", ["history", "index", "after_bytes"])
def test_a_failure_while_preparing_leaves_document_and_history_unchanged(tmp_path, monkeypatch, where):
    from model import edit_commands
    from model.vector_paths import index as vector_queries

    model = _open(tmp_path)
    token, plan = _plan(model)
    source, before, history = model.doc, _objects(model.doc), _history(model)

    def boom(*_a, **_k):
        raise RuntimeError(f"{where} failed")

    if where == "history":
        monkeypatch.setattr(edit_commands.CommandManager, "_trim_undo_stack_if_needed", boom)
    elif where == "index":
        monkeypatch.setattr(vector_queries, "warm", boom)
    else:
        from model import doc_bytes

        real = doc_bytes.serialize_in_memory

        def second_fails(doc, **kw):  # the first serialization is the draft's base, the second its after-image
            calls.append(doc)
            if len(calls) == 2:
                raise RuntimeError("after_bytes failed")
            return real(doc, **kw)

        calls: list = []
        monkeypatch.setattr(doc_bytes, "serialize_in_memory", second_fails)
    published: list = []
    assert model.record_vector_delete(plan, token, on_published=published.append) is None
    monkeypatch.undo()
    assert model.doc is source and _objects(source) == before and _history(model) == history
    assert model.edit_count == 0 and not published and not model.write_gate.active
    assert model.vector_editing_blocked is None
    assert model.last_object_op_refusal is not None


def test_a_selection_replaced_before_the_swap_is_refused(tmp_path):
    model = _open(tmp_path)
    token, plan = _plan(model)
    source, before = model.doc, _objects(model.doc)
    finals = [0]

    def on_yield(done: int, total: int) -> None:
        if done == total:
            finals[0] += 1
            if finals[0] == 2:  # the user clicked elsewhere while T1 ran: the plan is for a selection that is gone
                model.vector_select(VectorSelectionQuery(1, (70.0, 30.0, 70.0, 30.0), 1.0, "click", "replace"))

    model.vector_last_pass_ms = 1000.0
    assert model.commit_vector_plan(plan, token, on_yield=on_yield) is None
    assert model.last_object_op_refusal.reason == ObjectOpRefusal.VECTOR_SELECTION_STALE
    assert model.doc is source and _objects(source) == before


# ---- history: the record is part of the swap, and entries carry their owner ------------------------------------
def test_record_vector_delete_publishes_document_history_and_index_together(tmp_path):
    model = _open(tmp_path)
    token, plan = _plan(model)
    sid = model.get_active_session_id()
    published: list = []
    command = model.record_vector_delete(plan, token, on_published=published.append)
    assert command is not None and published == [command]
    assert model.command_manager.undo_count == 1 and model.command_manager._undo_stack[-1] is command
    assert command.history_owner == sid
    assert model.vector_index(1) is plan.derived and SQUARE not in _page_stream(model)
    assert model.command_manager.undo()
    assert SQUARE in _page_stream(model) and model.verify_vector_digest(command.vector_digest_before)
    assert model.command_manager.redo()
    assert SQUARE not in _page_stream(model) and model.verify_vector_digest(command.vector_digest_after)


def test_undo_through_the_history_of_an_inactive_session_is_refused(tmp_path):
    from model.edit_commands import HistoryOwnerMismatch

    model = _open(tmp_path, name="a.pdf")
    first = model.get_active_session_id()
    token, plan = _plan(model)
    assert model.record_vector_delete(plan, token) is not None
    history_a = model.command_manager  # a reference kept across a tab switch
    _open(tmp_path, name="b.pdf", model=model)
    second = model.get_active_session_id()
    assert second != first
    before_b, before_a = _objects(model.doc), _objects(model._sessions_by_id[first].doc)
    with pytest.raises(HistoryOwnerMismatch):
        history_a.undo()
    assert _objects(model.doc) == before_b and _objects(model._sessions_by_id[first].doc) == before_a
    assert history_a.undo_count == 1


def test_a_command_of_another_session_is_refused_by_undo_and_redo(tmp_path):
    from model.edit_commands import HistoryOwnerMismatch

    model = _open(tmp_path, name="a.pdf")
    token, plan = _plan(model)
    foreign = model.record_vector_delete(plan, token)
    assert foreign is not None
    _open(tmp_path, name="b.pdf", model=model)
    before = _objects(model.doc)
    cm = model.command_manager
    cm._undo_stack.append(foreign)  # a command that belongs to the other tab's history
    with pytest.raises(HistoryOwnerMismatch):
        cm.undo()
    cm._undo_stack.remove(foreign)
    cm._redo_stack.append(foreign)
    with pytest.raises(HistoryOwnerMismatch):
        cm.redo()
    assert _objects(model.doc) == before


# ---- exact /Length and the trailer ------------------------------------------------------------------------------
def test_the_written_length_is_exact_and_untouched_indirect_lengths_survive(tmp_path):
    model = _open(tmp_path, "raw")
    token, plan = _plan(model)
    rows_before, _ = _objects(model.doc)
    page_xref = model.doc[0].xref
    assert model.record_vector_delete(plan, token) is not None
    doc = model.doc
    for xref in doc[0].get_contents():  # the edited stream (a copy: its /Length was a reference)
        kind, value = doc.xref_get_key(xref, "Length")
        assert kind == "int" and int(value) == len(doc.xref_stream_raw(xref))
    rows_after = {xref: (text, raw) for xref, text, raw in _objects(doc)[0]}
    for xref, text, raw in rows_before:
        if xref == page_xref:
            continue  # its /Contents names the copy
        assert rows_after[xref] == (text, raw), xref  # page 2's `/Length 8 0 R` and the length objects included
    assert "/Length 8 0 R" in xref_object_exact(doc, 7)


@pytest.mark.parametrize("kind", sorted(BUILDERS))
def test_the_trailer_is_preserved_exactly(tmp_path, kind):
    model = _open(tmp_path, kind)
    token, plan = _plan(model)
    before = _trailer_entries(model.doc)
    assert model.record_vector_delete(plan, token) is not None
    assert _trailer_entries(model.doc) == before
    if kind == "raw":
        assert before["/CustomKey"] == "(keep me)"
    assert model.command_manager.undo() and _trailer_entries(model.doc) == before  # the snapshots carry it too
    assert model.command_manager.redo() and _trailer_entries(model.doc) == before


# ---- the vector index cache belongs to a session ----------------------------------------------------------------
def test_two_sessions_keep_their_own_vector_indexes(tmp_path):
    model = _open(tmp_path, name="a.pdf")
    first = model.get_active_session_id()
    index_a = model.vector_index(1)
    assert index_a is not None
    _open(tmp_path, "fitz", name="b.pdf", model=model)
    index_b = model.vector_index(1)
    assert index_b is not None and index_b is not index_a
    model.activate_session(first)
    assert model.vector_index(1) is index_a  # B's install for the same page number did not clobber A's


def test_the_cache_budget_spans_every_session_and_evicts_inactive_ones_first(tmp_path, monkeypatch):
    model = _open(tmp_path, name="a.pdf")
    first = model.get_active_session_id()
    index_a = model.vector_index(1)
    _open(tmp_path, "fitz", name="b.pdf", model=model)
    monkeypatch.setattr(PDFModel, "_VECTOR_CACHE_BYTES", 1)  # room for one index in the whole model
    streams, frame, _capture = model.vector_page_source(2)
    model.install_vector_index(2, scan_page(list(streams), frame))
    assert model.vector_index(2) is not None  # the newest install is kept
    model.activate_session(first)
    assert model.vector_index(1) is None and index_a is not None  # the inactive session's index went first


# ---- adjacent equal snapshots keep each command's own bookkeeping -----------------------------------------------
def test_two_deletes_then_two_undos_restore_each_commands_own_bookkeeping(tmp_path):
    model = _open(tmp_path)
    token, plan = _plan(model)
    first = model.record_vector_delete(plan, token)
    assert first is not None
    model.fidelity_protected_pages.add(1)  # bookkeeping changed between the two deletes, the document did not
    token, plan = _plan(model, (70.0, 30.0))
    second = model.record_vector_delete(plan, token)
    assert second is not None and model.command_manager.undo_count == 2
    assert model.command_manager.undo()
    assert 1 in model.fidelity_protected_pages  # the state before the SECOND delete
    assert SQUARE not in _page_stream(model) and LINE in _page_stream(model)
    assert model.command_manager.undo()
    assert 1 not in model.fidelity_protected_pages and SQUARE in _page_stream(model)


def test_a_snapshot_command_records_its_owner(tmp_path):
    model = _open(tmp_path)
    snap = model._capture_doc_snapshot()
    cmd = SnapshotCommand(model, "x", [0], snap, snap, "x")
    model.command_manager.record(cmd)
    assert cmd.history_owner == model.get_active_session_id()
