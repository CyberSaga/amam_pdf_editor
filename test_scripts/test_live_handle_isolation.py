"""B7 drafts commit 1a (D15): a session's live handle is never the SOURCE of a full graft.

``Document.insert_pdf`` with annotations, links or widgets on mutates its SOURCE
(it strips widget ``/P`` and marks the source dirty, plans/b7-drafts.md P3), and a
serialization without ``no_new_id`` rewrites the source's trailer ``/ID`` (P5).
Every full graft from a live handle therefore reads ``doc_bytes.isolated_copy``.

1. Runtime purity matrix: the live handle's trailer, every xref object and
   ``is_dirty`` are unchanged by export, the overlay render and the print
   snapshot; the stock print copy (a save, no graft) keeps the widget's ``/P``,
   a grafted copy carries the widget (``insert_pdf`` never writes ``/P`` on a
   graft's destination, see :func:`_assert_grafted_widget`).
2. Static guard: every full ``insert_pdf`` (and ``NavigationGraft.copy_pages``,
   which forwards its source to one) reads a ``with isolated_copy(...) as SRC``
   handle or is listed in :data:`EXEMPT_GRAFTS`; no serializer in
   ``model/tools/``, ``controller/``, ``model/pdf_model.py`` or ``model/vector_paths/`` omits ``no_new_id``
   and no decrypting one reads a live handle (reviewed exemptions aside).

Pure model tests (no Qt).  ``isolated_copy`` is deliberately not imported at
module level: on a tree without it these tests fail on the outcome, not on import.
"""

from __future__ import annotations

import ast
import re
import sys
from collections.abc import Iterator
from pathlib import Path

import fitz
import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from model.edit_commands import EditCommand  # noqa: E402
from model.pdf_model import PDFModel  # noqa: E402
from model.tools.base import ToolExtension  # noqa: E402

USER_PW = "u-pass"
OWNER_PW = "o-pass"
TRAILER_KEY = "B7Custom"
TRAILER_VALUE = "kept"


# --------------------------------------------------------------------------- fixtures


def _source_bytes(kind: str) -> bytes:
    """Two pages; page 1 has a text widget whose ``/P`` names page 1; a custom trailer key.

    ``aes_repaired``: AES-256 with junk before the header AND a broken
    ``startxref``.  On PyMuPDF 1.27.1 junk before the header alone does not make
    MuPDF repair the file (it accounts for the header offset); the broken
    ``startxref`` does.  The fixture asserts the handle really is repaired.
    """
    doc = fitz.open()
    page = doc.new_page()
    page.insert_text((72, 200), "page one")
    widget = fitz.Widget()
    widget.field_type = fitz.PDF_WIDGET_TYPE_TEXT
    widget.field_name = "b7_field"
    widget.rect = fitz.Rect(72, 72, 260, 100)
    widget.field_value = "value"
    page.add_widget(widget)
    widget_xref = next(iter(page.widgets())).xref
    doc.xref_set_key(widget_xref, "P", f"{page.xref} 0 R")
    doc.new_page().insert_text((72, 200), "page two")
    if kind == "plain":
        data = doc.tobytes(garbage=0)
    elif kind == "objstm":
        # Objects live inside /ObjStm containers (xref entry type 'o'), the layout a serialization of the live
        # handle may rewrite (D40); the classic fixtures never exercise it.
        data = doc.tobytes(garbage=0, use_objstms=1)
        assert b"/ObjStm" in data, "fixture: object streams expected"
        doc.close()
        return data
    else:
        data = doc.tobytes(
            garbage=0,
            encryption=fitz.PDF_ENCRYPT_AES_256,
            user_pw=USER_PW,
            owner_pw=OWNER_PW,
        )
    doc.close()
    marker = b"trailer\n<<"
    assert marker in data, "fixture: classic trailer expected"
    data = data.replace(marker, marker + f"/{TRAILER_KEY} ({TRAILER_VALUE})".encode(), 1)
    if kind == "aes_repaired":
        data = re.sub(rb"startxref\s+\d+", b"startxref\n12", data)
        data = b"JUNK BEFORE THE HEADER\n" + data
    return data


def _widget_parent(doc: fitz.Document, page_index: int = 0) -> tuple[str, str]:
    widgets = list(doc[page_index].widgets())
    assert widgets, "page has no widget"
    return doc.xref_get_key(widgets[0].xref, "P")


def _assert_grafted_widget(doc: fitz.Document) -> None:
    """The widget arrived on page 1 of a GRAFTED copy (export, print overlay).

    ``insert_pdf`` never writes ``/P`` on the widgets it grafts, from any source,
    an untouched one included (measured 1.27.1, 12-01): ``isolated_copy`` keeps
    the SOURCE intact, it cannot give the destination a ``/P``.  Pinned absent;
    this line flips if the owner decides grafted copies get ``/P`` back (TODOS).
    """
    widgets = list(doc[0].widgets())
    assert [(w.field_name, w.field_value) for w in widgets] == [("b7_field", "value")]
    assert _widget_parent(doc) == ("null", "null")


def _live_state(doc: fitz.Document) -> tuple[str, tuple[str, ...], tuple[bytes, ...], bool]:
    """What a reader may NEVER change: trailer, every object's text, every stream's raw bytes, ``is_dirty``."""
    count = doc.xref_length()
    objects = tuple(doc.xref_object(x, compressed=False) for x in range(1, count))
    streams = tuple(doc.xref_stream_raw(x) if doc.xref_is_stream(x) else b"" for x in range(1, count))
    return doc.pdf_trailer(), objects, streams, bool(doc.is_dirty)


def _live_layout(doc: fitz.Document) -> tuple[tuple[object, ...], ...]:
    """Where each object lives: xref entry type, generation, offset, stream offset, loaded stream buffer.

    A serialization of the live handle may move these (it can pack objects into object streams or rewrite the
    table) without changing any object's content.  Compared apart from ``_live_state`` for that reason.
    """
    from fitz import mupdf  # noqa: PLC0415

    pdf = mupdf.pdf_document_from_fz_document(doc.this)
    rows = []
    for xref in range(1, doc.xref_length()):
        entry = mupdf.ll_pdf_get_xref_entry_no_change(pdf.m_internal, xref)
        rows.append((xref, entry.type, entry.gen, entry.ofs, entry.stm_ofs, entry.stm_buf is not None and bool(entry.stm_buf)))
    return tuple(rows)


def _open_copy(path: Path) -> fitz.Document:
    doc = fitz.open(str(path))
    if doc.needs_pass:
        assert doc.authenticate(USER_PW), "copy does not authenticate"
    return doc


def _open_model(kind: str, tmp_path: Path) -> PDFModel:
    path = tmp_path / f"{kind}.pdf"
    path.write_bytes(_source_bytes(kind))
    pdf_model = PDFModel()
    pdf_model.open_pdf(str(path), password=USER_PW if kind == "aes_repaired" else None)
    live = pdf_model.doc
    assert live is not None
    # The fixture must be able to fail: the live handle carries what the test checks.
    if kind == "aes_repaired":
        assert live.is_repaired, "fixture: the AES handle must be repaired"
        assert live.is_encrypted is False and (live.metadata or {}).get("encryption")
        # MuPDF's repair rebuilds the trailer without unknown keys (measured
        # 1.27.1), so the custom key goes on the live trailer itself.
        live.xref_set_key(-1, TRAILER_KEY, f"({TRAILER_VALUE})")
    assert _widget_parent(live)[0] == "xref", "fixture: widget /P missing on the live handle"
    if kind == "objstm":
        # The fixture must be able to fail here too: the handle really holds objects inside object streams.
        assert any(entry[1] == "o" for entry in _live_layout(live)), "fixture: no object-stream member on the handle"
    else:
        assert live.xref_get_key(-1, TRAILER_KEY) == ("string", TRAILER_VALUE)
    pdf_model.tools.watermark.add_watermark(pages=[1], text="B7 DRAFT")
    return pdf_model


@pytest.fixture(params=["plain", "aes_repaired", "objstm"])
def model(request: pytest.FixtureRequest, tmp_path: Path) -> Iterator[PDFModel]:
    pdf_model = _open_model(request.param, tmp_path)
    try:
        yield pdf_model
    finally:
        pdf_model.close()


def _assert_keep_save_still_reads(doc: fitz.Document, tmp_path: Path) -> None:
    """The live handle's crypt state survived: a KEEP save of it still decrypts.

    ``encryption=NONE`` on an authenticated encrypted live handle (even with
    ``no_new_id=1``) changes its trailer and breaks its crypt state: the next KEEP
    save writes streams that no longer decrypt (blank pages; measured 1.27.1 on the
    aes_repaired fixture, 1b probe).
    """
    out = tmp_path / "keep_after_reader.pdf"
    doc.save(str(out), garbage=0, no_new_id=1, encryption=fitz.PDF_ENCRYPT_KEEP)
    with _open_copy(out) as saved:
        assert "page one" in saved[0].get_text(), "a KEEP save after the reader lost the page text"


class _PrintOverlay(ToolExtension):
    """A tool that stamps the print copy; no stock tool does today (WatermarkTool
    answers False for ``"print"``), so the overlay branch of
    ``build_print_snapshot`` is driven through this one."""

    def needs_page_overlay(self, session_id: str, page_num: int, purpose: str) -> bool:
        return purpose == "print" and page_num == 1

    def apply_page_overlay(self, session_id: str, page_num: int, page: fitz.Page, purpose: str) -> None:
        page.insert_text((72, 400), "printed overlay")


# --------------------------------------------------------------------------- 1. runtime


def test_export_pages_leaves_the_live_handle_unchanged(model: PDFModel, tmp_path: Path) -> None:
    live = model.doc
    before = _live_state(live)
    out = tmp_path / "export.pdf"
    model.export_pages([1, 2], str(out))
    assert _live_state(live) == before
    with _open_copy(out) as exported:
        assert exported.page_count == 2
        _assert_grafted_widget(exported)


def test_overlay_render_leaves_the_live_handle_unchanged(model: PDFModel) -> None:
    live = model.doc
    session_id = model.get_active_session_id()
    assert model.tools.watermark.needs_page_overlay(session_id, 1, "view")
    before = _live_state(live)
    pix = model.tools.render_page_pixmap(1, scale=0.5, purpose="view")
    assert pix.width > 0
    assert _live_state(live) == before


def test_print_snapshot_leaves_the_live_handle_unchanged(model: PDFModel, tmp_path: Path) -> None:
    """The stock route (a watermark does not overlay print: ``write_pruned_live_copy``)."""
    live = model.doc
    before = _live_state(live)
    dest = tmp_path / "print.pdf"
    model.tools.build_print_snapshot(dest)
    assert _live_state(live) == before
    with _open_copy(dest) as printed:
        assert _widget_parent(printed)[0] == "xref", "print copy lost the widget /P"


def test_print_overlay_snapshot_leaves_the_live_handle_unchanged(
    model: PDFModel, tmp_path: Path
) -> None:
    live = model.doc
    model.tools._extensions.append(_PrintOverlay())
    before = _live_state(live)
    dest = tmp_path / "print_overlay.pdf"
    model.tools.build_print_snapshot(dest)
    assert _live_state(live) == before
    with _open_copy(dest) as printed:
        assert "printed overlay" in printed[0].get_text()
        _assert_grafted_widget(printed)


def test_inactive_tab_password_comes_from_its_own_session(tmp_path: Path) -> None:
    """``isolated_copy`` of a handle authenticates with the OWNING session's password."""
    first = tmp_path / "first.pdf"
    second = tmp_path / "second.pdf"
    first.write_bytes(_source_bytes("aes_repaired"))
    plain = fitz.open()
    plain.new_page()
    plain.save(str(second))
    plain.close()
    pdf_model = PDFModel()
    try:
        pdf_model.open_pdf(str(first), password=USER_PW)
        first_doc = pdf_model.doc
        pdf_model.open_pdf(str(second), append=True)
        assert pdf_model.doc is not first_doc
        assert pdf_model.password is None  # the active tab has none
        assert pdf_model.password_for_handle(first_doc) == USER_PW
        assert pdf_model.password_for_handle(pdf_model.doc) is None
    finally:
        pdf_model.close()


# --------------------------------------------------------------------------- 1b. readers


def _merge_current(model: PDFModel, tmp_path: Path) -> None:
    model.compose_merged_document([{"source_kind": "current"}]).close()


def _audit(model: PDFModel, tmp_path: Path) -> None:
    # The bytes branch: no cached report, no clean file to read the size from.
    model._audit_report_cache_key = None
    model._audit_report_cache_value = None
    assert model._resolve_file_backed_optimize_source(model.get_active_session_id()) is None
    assert model.build_pdf_audit_report().total_bytes > 0


def _capture_optimize_source(model: PDFModel, tmp_path: Path) -> None:
    snapshot = model.capture_optimize_source(model.get_active_session_id())
    assert snapshot.source_bytes is not None, "the snapshot must come from the live bytes"


def _save_optimized_copy(model: PDFModel, tmp_path: Path) -> None:
    model.save_optimized_copy(str(tmp_path / "optimized.pdf"), session_id=model.get_active_session_id())
    assert (tmp_path / "optimized.pdf").stat().st_size > 0


def _optimize_size(model: PDFModel, tmp_path: Path) -> None:
    from model import pdf_optimizer  # noqa: PLC0415

    sid = model.get_active_session_id()
    assert model._resolve_file_backed_optimize_source(sid) is None
    assert pdf_optimizer.current_document_size_bytes(model, sid) > 0


def _optimize_working_doc(model: PDFModel, tmp_path: Path) -> None:
    from model import pdf_optimizer  # noqa: PLC0415

    working = pdf_optimizer.build_working_doc_for_optimized_copy(model, model.get_active_session_id())
    try:
        assert "page one" in working[0].get_text()
    finally:
        working.close()


def _worker_snapshot(model: PDFModel, tmp_path: Path) -> None:
    assert model.capture_worker_snapshot_bytes()


def _published_snapshot(model: PDFModel, tmp_path: Path) -> None:
    read = model.capture_published_snapshot()
    assert read.data and read.revision == model.published_revision()


def _session_transfer(model: PDFModel, tmp_path: Path) -> None:
    assert model.capture_session_transfer_bytes()


def _print_snapshot_bytes(model: PDFModel, tmp_path: Path) -> None:
    assert model.capture_print_snapshot_bytes()


def _page_state(model: PDFModel, tmp_path: Path) -> None:
    model.capture_page_state()


def _hit_test(model: PDFModel, tmp_path: Path) -> None:
    model.get_object_info_at_point(1, fitz.Point(100, 100))


def _ocr_reads(model: PDFModel, tmp_path: Path) -> None:
    model.has_ocr_layer(1)
    model.ocr_text_at(1, fitz.Point(100, 100))


def _refresh_indexes(model: PDFModel, tmp_path: Path) -> None:
    model.refresh_structural_indexes([1])


def _pruned_copy(model: PDFModel, tmp_path: Path) -> None:
    # garbage >= 2 (the secure-session print prune) runs on a clone; garbage 0 is the 1a print test.
    dest = tmp_path / "pruned.pdf"
    model.write_pruned_live_copy(dest, garbage=3)
    assert dest.stat().st_size > 0


def _line_spacing(model: PDFModel, tmp_path: Path) -> None:
    from dataclasses import replace  # noqa: PLC0415

    model.text_commit_settings = replace(model.text_commit_settings, paragraph_grouping=True)
    model.block_manager.rebuild_page(0, model.doc)
    runs = model.block_manager.get_runs(0)
    assert runs
    for run in runs:
        model.paragraph_line_spacing(1, run.span_id)


# Reader entry points, keyed by their PDFModel name: the inventory (write_gate.NOT_A_WRITE_ENTRY
# and every PDFModel.capture_* method) is READERS | EXEMPT_READERS exactly
# (test_reader_matrix_covers_the_reader_inventory).
READERS = {
    "compose_merged_document": _merge_current,
    "build_pdf_audit_report": _audit,
    "capture_optimize_source": _capture_optimize_source,
    "save_optimized_copy": _save_optimized_copy,
    "capture_worker_snapshot_bytes": _worker_snapshot,
    "capture_published_snapshot": _published_snapshot,
    "capture_session_transfer_bytes": _session_transfer,
    "capture_print_snapshot_bytes": _print_snapshot_bytes,
    "capture_page_state": _page_state,
    "get_object_info_at_point": _hit_test,
    "has_ocr_layer": _ocr_reads,
    "ocr_text_at": _ocr_reads,
    "paragraph_line_spacing": _line_spacing,
    "refresh_structural_indexes": _refresh_indexes,
    "write_pruned_live_copy": _pruned_copy,
}
# Live-handle reads below the entry points, driven too (keyed by their pdf_optimizer name).
HELPER_READERS = {
    "current_document_size_bytes": _optimize_size,
    "build_working_doc_for_optimized_copy": _optimize_working_doc,
}

# Readers that serialize the live handle: MuPDF may rewrite the handle's xref LAYOUT (entry types, offsets, where
# an object stream member lives) while no object's content changes (measured 1.27.1, objstm fixture: all of these
# move it; the classic fixtures never do).  Every other reader must leave the layout alone too.  A reader joins
# this set only on measurement; the content (``_live_state``) is strict for all of them either way (D15, D40).
LAYOUT_MOVERS = frozenset(
    {
        "build_pdf_audit_report",
        "build_working_doc_for_optimized_copy",
        "capture_optimize_source",
        "capture_print_snapshot_bytes",
        "capture_published_snapshot",
        "capture_session_transfer_bytes",
        "capture_worker_snapshot_bytes",
        "compose_merged_document",
        "current_document_size_bytes",
        "save_optimized_copy",
        "write_pruned_live_copy",
    }
)


# Inventory entries the purity matrix does not drive here, with the reason.
EXEMPT_READERS: dict[str, str] = {
    "export_pages": "1a: test_export_pages_leaves_the_live_handle_unchanged",
    "compose_merged_document_with_origins": "compose_merged_document delegates to it (READERS)",
    "save_external_document": "saves a document the caller owns, not the live handle",
    "build_preview_insert_css": "pure string builder, reads no document",
    "save_optimized_copy_from_snapshot": "reads a snapshot; save_optimized_copy (READERS) covers its capture",
    "commit_vector_plan": "a writer under its own lease (write_transaction)",
    "record_vector_delete": "a writer: commit_vector_plan + history record in one swap (test_vector_owner_draft)",
    "write_transaction": "a writer: takes its own lease",
    "submit_ocr_page": "queues an OCR result; the write is drain_pending_ocr's",
    "drain_pending_ocr": "a writer: takes its own lease for each OCR write",
    "doc": "the live-handle accessor property, not a reader entry point",
    "prepare_derived_document": "WatermarkTool: bakes into a new derived document, not the live handle",
    "prepare_doc_for_save": "WatermarkTool: a save-side hook of the gated save entries (write-effect guard)",
}


def _reader_inventory() -> set[str]:
    """``write_gate.NOT_A_WRITE_ENTRY`` and every ``PDFModel.capture_*`` method (D15 readers)."""
    from model import write_gate  # noqa: PLC0415

    captures = {name for name in dir(PDFModel) if name.startswith("capture_")}
    return set(write_gate.NOT_A_WRITE_ENTRY) | captures


def test_reader_matrix_covers_the_reader_inventory() -> None:
    """D15 class check: every reader entry point is in READERS or EXEMPT_READERS, and
    neither lists a name the inventory no longer has (stale entries fail)."""
    inventory = _reader_inventory()
    listed = set(READERS) | set(EXEMPT_READERS)
    assert not set(READERS) & set(EXEMPT_READERS), "a reader is both driven and exempt"
    assert not inventory - listed, f"reader entry points with no purity test or exemption: {sorted(inventory - listed)}"
    assert not listed - inventory, f"READERS/EXEMPT_READERS entries not in the inventory: {sorted(listed - inventory)}"
    from model import pdf_optimizer  # noqa: PLC0415

    stale = sorted(name for name in HELPER_READERS if not callable(getattr(pdf_optimizer, name, None)))
    assert not stale, f"HELPER_READERS entries that are no pdf_optimizer function: {stale}"


@pytest.mark.parametrize("reader", sorted(READERS | HELPER_READERS))
def test_reader_leaves_the_live_handle_unchanged(model: PDFModel, tmp_path: Path, reader: str) -> None:
    live = model.doc
    before = _live_state(live)
    layout = _live_layout(live)
    (READERS | HELPER_READERS)[reader](model, tmp_path)
    assert model.doc is live
    assert _live_state(live) == before
    if reader not in LAYOUT_MOVERS:
        assert _live_layout(live) == layout, f"{reader} moved the xref layout of the live handle"
    _assert_keep_save_still_reads(live, tmp_path)


@pytest.mark.parametrize("reader", sorted(LAYOUT_MOVERS))
def test_layout_movers_really_move_the_object_stream_layout(tmp_path: Path, reader: str) -> None:
    """The layout half of the matrix can fail: on the objstm fixture each listed reader changes the layout, and
    only the layout (a stale entry here means the reader no longer needs listing)."""
    assert reader in READERS | HELPER_READERS
    pdf_model = _open_model("objstm", tmp_path)
    try:
        live = pdf_model.doc
        before, layout = _live_state(live), _live_layout(live)
        (READERS | HELPER_READERS)[reader](pdf_model, tmp_path)
        assert _live_state(live) == before
        assert _live_layout(live) != layout
    finally:
        pdf_model.close()


@pytest.mark.parametrize(
    ("capture", "secure"),
    [
        ("capture_worker_snapshot_bytes", False),
        ("capture_print_snapshot_bytes", False),
        ("capture_print_snapshot_bytes", True),
    ],
)
def test_decrypted_snapshot_serializes_the_live_handle_only_as_a_copy(
    model: PDFModel, monkeypatch: pytest.MonkeyPatch, capture: str, secure: bool
) -> None:
    """Review r1 S3: the worker / print bytes decrypt an isolated copy, on every branch
    (the plain ``garbage < 2`` branch serialized the live handle with ``encryption=NONE``)."""
    from model import doc_bytes  # noqa: PLC0415

    live = model.doc
    seen: list[dict[str, object]] = []
    for name in ("serialize_doc", "serialize_in_memory"):
        original = getattr(doc_bytes, name)

        def recording(doc: fitz.Document, *args: object, _original=original, **kwargs: object) -> bytes:
            if doc is live:
                seen.append(dict(kwargs))
            return _original(doc, *args, **kwargs)

        monkeypatch.setattr(doc_bytes, name, recording)
    model.secure_save_required = secure
    data = getattr(model, capture)()
    assert seen, "the capture must read the live handle once (through its copy)"
    for kwargs in seen:
        assert kwargs.get("encryption") == fitz.PDF_ENCRYPT_KEEP, kwargs
        assert kwargs.get("no_new_id") and kwargs.get("garbage") == 0, kwargs
    with fitz.open("pdf", data) as plain:
        assert not plain.needs_pass and "page one" in plain[0].get_text()


def test_a_plain_worker_snapshot_is_one_serialization_with_the_copys_bytes(
    model: PDFModel, serialize_calls: list[int]
) -> None:
    """B7 step 7 (D62): nothing to decrypt or prune, so the live handle is written once, and the bytes hold the objects
    the isolated copy used to give (dictionary key order aside); an encrypted source still goes through the copy."""
    from model import doc_bytes  # noqa: PLC0415
    from model.vector_paths import commit  # noqa: PLC0415

    password = model.password_for_handle(model.doc)
    with doc_bytes.isolated_copy(model.doc, password) as copy:
        through_the_copy = doc_bytes.serialize_in_memory(
            copy, garbage=0, no_new_id=1, encryption=fitz.PDF_ENCRYPT_NONE
        )
    serialize_calls.clear()
    data = model.capture_worker_snapshot_bytes()
    assert len(serialize_calls) == (2 if doc_bytes.source_is_encrypted(model.doc) else 1)
    with fitz.open("pdf", data) as got, fitz.open("pdf", through_the_copy) as want:
        assert got.xref_length() == want.xref_length() and commit.trailer_entries(got) == commit.trailer_entries(want)
        assert [commit._read(got, x) for x in range(1, got.xref_length())] == [
            commit._read(want, x) for x in range(1, want.xref_length())
        ]


# --------------------------------------------------------------------------- 1b. render copy cache


@pytest.fixture
def serialize_calls(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """Counts whole-document in-memory serializations (every isolated copy is one)."""
    from model import doc_bytes  # noqa: PLC0415

    calls: list[int] = []
    original = doc_bytes.serialize_in_memory

    def counting(*args: object, **kwargs: object) -> bytes:
        calls.append(1)
        return original(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(doc_bytes, "serialize_in_memory", counting)
    return calls


def _red_pixels(pix: fitz.Pixmap) -> int:
    samples, n = pix.samples, pix.n
    return sum(
        1
        for i in range(0, len(samples), n)
        if samples[i] > 200 and samples[i + 1] < 60 and samples[i + 2] < 60
    )


def test_overlay_renders_of_an_unchanged_document_serialize_once(
    model: PDFModel, serialize_calls: list[int]
) -> None:
    model.tools.watermark.add_watermark(pages=[2], text="B7 DRAFT 2")
    sid = model.get_active_session_id()
    assert model.tools.watermark.needs_page_overlay(sid, 2, "view")
    model.get_page_pixmap(1, scale=0.5)
    model.get_page_pixmap(2, scale=0.5)
    model.get_page_pixmap(1, scale=0.5)
    assert len(serialize_calls) == 1


def test_overlay_print_reuses_the_render_copy(
    model: PDFModel, tmp_path: Path, serialize_calls: list[int]
) -> None:
    model.get_page_pixmap(1, scale=0.5)
    model.tools._extensions.append(_PrintOverlay())
    dest = tmp_path / "print_overlay.pdf"
    model.tools.build_print_snapshot(dest)
    assert len(serialize_calls) == 1
    with _open_copy(dest) as printed:
        assert "printed overlay" in printed[0].get_text()


def test_cached_copy_renders_like_a_fresh_copy(model: PDFModel) -> None:
    """A graft from the cached copy changes the copy (widget /P, P3); the next render must not."""
    first = model.get_page_pixmap(1, scale=0.5)
    second = model.get_page_pixmap(1, scale=0.5)
    assert first.samples == second.samples


def test_a_tool_write_between_renders_reaches_the_next_render(
    model: PDFModel, serialize_calls: list[int]
) -> None:
    """``add_rect`` bumps neither ``edit_count`` nor the command revision (the controller
    records afterwards); the gated write alone must retire the cached copy."""
    revision = model.content_revision
    before = model.get_page_pixmap(1, scale=0.5)
    model.tools.annotation.add_rect(
        1, fitz.Rect(300, 300, 500, 500), stroke_color=(1, 0, 0, 1), fill_color=(1, 0, 0, 1), border_width=1.0
    )
    assert model.content_revision == revision, "the test needs a write that skips content_revision"
    after = model.get_page_pixmap(1, scale=0.5)
    assert _red_pixels(before) == 0
    assert _red_pixels(after) > 1000
    assert len(serialize_calls) == 2


def test_a_tool_write_after_another_pages_render_reaches_that_page(
    model: PDFModel, serialize_calls: list[int]
) -> None:
    """The copy cached by a page-2 render is retired by a gated write to page 1 (admissions leg)."""
    model.tools.watermark.add_watermark(pages=[2], text="B7 DRAFT 2")
    model.get_page_pixmap(2, scale=0.5)  # caches a copy of the unedited document
    revision = model.content_revision
    model.tools.annotation.add_rect(
        1, fitz.Rect(300, 300, 500, 500), stroke_color=(1, 0, 0, 1), fill_color=(1, 0, 0, 1), border_width=1.0
    )
    assert model.content_revision == revision, "the test needs a write that skips content_revision"
    assert _red_pixels(model.get_page_pixmap(1, scale=0.5)) > 1000
    assert len(serialize_calls) == 2


class _DirectDraw(EditCommand):
    """Draws on page 1 of the live handle directly, outside the write gate, like a
    command's own execute / undo restore does; only ``content_revision`` moves."""

    def __init__(self, model: PDFModel) -> None:
        self.model = model
        page = model.doc[0]
        self.page_xref = page.xref
        self.contents = model.doc.xref_get_key(page.xref, "Contents")[1]

    @property
    def description(self) -> str:
        return "direct draw (test)"

    def draw(self) -> None:
        self.model.doc[0].draw_rect(fitz.Rect(300, 300, 500, 500), color=(1, 0, 0), fill=(1, 0, 0))

    def execute(self) -> None:
        self.draw()

    def undo(self) -> None:
        self.model.doc.xref_set_key(self.page_xref, "Contents", self.contents)


def _overlay_red(model: PDFModel) -> int:
    return _red_pixels(model.get_page_pixmap(1, scale=0.5))


@pytest.mark.parametrize("step", ["execute", "undo", "redo"])
def test_command_step_reaches_the_next_overlay_render(model: PDFModel, step: str) -> None:
    """The ``content_revision`` leg of the cache key: CommandManager moves only it.

    Each step is checked on its own: the steps before it run with the cache
    dropped, then one render caches the pre-step document."""
    manager = model.command_manager
    if step in ("undo", "redo"):
        manager.execute(_DirectDraw(model))
    if step == "redo":
        assert manager.undo()
    model._retire_reader_copy()
    expect_red = step != "undo"
    assert (_overlay_red(model) > 1000) is not expect_red  # caches the pre-step copy
    admissions = model.write_gate.admissions
    if step == "execute":
        manager.execute(_DirectDraw(model))
    else:
        assert getattr(manager, step)()
    assert model.write_gate.admissions == admissions, "the test needs a write the gate does not see"
    assert (_overlay_red(model) > 1000) is expect_red, f"{step}: the render read a stale cached copy"


def test_command_record_reaches_the_next_overlay_render(model: PDFModel) -> None:
    assert _overlay_red(model) == 0
    admissions = model.write_gate.admissions
    command = _DirectDraw(model)
    command.draw()  # already applied, as the controller's SnapshotCommand flow does
    model.command_manager.record(command)
    assert model.write_gate.admissions == admissions, "the test needs a write the gate does not see"
    assert _overlay_red(model) > 1000, "record: the render read a stale cached copy"


def test_a_write_under_a_bare_lease_reaches_the_next_overlay_render(model: PDFModel) -> None:
    """A lease holder's direct write moves neither the admission count nor a history revision (the old key missed
    it); ``write_epoch`` moves on lease begin and release."""
    assert _overlay_red(model) == 0  # caches the copy
    admissions, revision = model.write_gate.admissions, model.content_revision
    with model.write_gate.begin("test", model.get_active_session_id()):
        _DirectDraw(model).draw()
    assert (model.write_gate.admissions, model.content_revision) == (admissions, revision), "the test needs a write the old key missed"
    assert _overlay_red(model) > 1000, "the render read a stale cached copy"


def test_cached_copy_is_closed_with_its_session(model: PDFModel) -> None:
    model.get_page_pixmap(1, scale=0.5)
    copy = model._reader_copy_cache.copy
    assert copy is not None and not copy.is_closed
    model.close_session(model.get_active_session_id())
    assert copy.is_closed
    assert model._reader_copy_cache.copy is None


def test_cached_copy_is_closed_when_the_handle_is_replaced(tmp_path: Path) -> None:
    pdf_model = _open_model("plain", tmp_path)
    try:
        pdf_model.get_page_pixmap(1, scale=0.5)
        copy = pdf_model._reader_copy_cache.copy
        assert copy is not None and not copy.is_closed
        old = pdf_model.doc
        pdf_model.doc = fitz.open("pdf", old.tobytes(no_new_id=1))
        old.close()
        assert copy.is_closed
        assert pdf_model._reader_copy_cache.copy is None
    finally:
        pdf_model.close()


def test_save_private_leaves_the_live_handle_unchanged(model: PDFModel, tmp_path: Path) -> None:
    """B7 drafts 6b (design 2.5 step 1): the FILE rung's writer reads the published handle; its content (trailer,
    every object, every stream, ``is_dirty``) never changes, and an encrypted source is refused before anything is
    written (design 2.4).  Layout, measured 12-19 (1.27.1): unchanged on the classic fixtures; on the objstm
    fixture it moves (7 of 13 rows), as the RAM rung's ``serialize_in_memory`` of the same handle does, so it is
    pinned as moving there (a reader of the LAYOUT_MOVERS kind, D40)."""
    from model import doc_bytes  # noqa: PLC0415

    live = model.doc
    before, layout = _live_state(live), _live_layout(live)
    target = tmp_path / "hist_purity.part"
    encrypted = doc_bytes.source_is_encrypted(live)
    if encrypted:
        with pytest.raises(ValueError):
            doc_bytes.save_private(live, target)
        assert not target.exists()
    else:
        doc_bytes.save_private(live, target)
        with fitz.open(str(target), filetype="pdf") as written:
            assert "page one" in written[0].get_text()
    assert model.doc is live
    assert _live_state(live) == before
    objstm = any(entry[1] == "o" for entry in layout)
    assert (_live_layout(live) != layout) is (objstm and not encrypted)
    _assert_keep_save_still_reads(live, tmp_path)


def test_cached_copy_is_closed_with_the_model(model: PDFModel) -> None:
    model.get_page_pixmap(1, scale=0.5)
    copy = model._reader_copy_cache.copy
    assert copy is not None
    model.close()
    assert copy.is_closed


# --------------------------------------------------------------------------- 2. static guard

SCAN_ROOTS = ("model", "controller", "view", "utils")
SCAN_FILES = ("main.py",)
# model/pdf_model.py since review r1 S3 of 1b: its snapshot readers serialize the live handle too.
# model/vector_paths since B7 drafts 6b (design 2.5 step 1, B-10): the vector commit serializes the published handle.
SERIALIZER_ROOTS = ("model/tools", "controller", "model/pdf_model.py", "model/vector_paths")

# Graft sinks: method name -> (positional index, keyword) of the SOURCE document.
SINKS = {"insert_pdf": (0, "docsrc"), "insert_file": (0, "infile"), "copy_pages": (0, "src")}
SERIALIZERS = {
    "tobytes",
    "save",
    "serialize_in_memory",
    "serialize_doc",
    "serialize_document_bytes",
    "_document_bytes",
    "save_private",  # doc_bytes, the FILE rung's whole-document write (B7 drafts 6b)
}
# Readers whose serializers may decrypt (encryption NONE): an authenticated encrypted
# live handle serialized with NONE keeps its trailer and objects but loses its crypt
# state, so its next KEEP save writes undecryptable streams (1b probe, 1.27.1).
DECRYPT_ROOTS = ("model/pdf_optimizer.py", "model/tools", "controller", "model/pdf_model.py", "model/vector_paths")
# Serializer name -> positional index of the document argument (None: the receiver).
DECRYPT_DOC_ARG: dict[str, int | None] = {
    "tobytes": None,
    "save": None,
    "save_private": 0,
    "serialize_in_memory": 0,
    "serialize_doc": 0,
    "serialize_document_bytes": 0,
    "_document_bytes": 1,  # always NONE (pdf_optimizer)
}
ALWAYS_DECRYPTING = {"_document_bytes"}

# (file, function qualname, source expression) -> why a non-isolated source is safe.
EXEMPT_GRAFTS: dict[tuple[str, str, str], str] = {
    ("model/navigation_graft.py", "NavigationGraft.copy_pages", "src"): (
        "forwarding sink: every copy_pages call site is checked by this guard instead"
    ),
    ("model/watermark_raster.py", "rasterize_overlay", "isolated"): (
        "worker raster: source is a private fitz.open(stream=...) of the worker's bytes"
    ),
    ("model/headless_merge.py", "headless_merge", "src"): (
        "CLI merge: a foreign file opened here by _guard_foreign_doc, no session handle"
    ),
    ("model/pdf_model.py", "PDFModel.insert_pages_from_file", "source_doc"): (
        "foreign file opened here by _guard_foreign_doc and closed after the graft"
    ),
    ("model/pdf_model.py", "PDFModel.compose_merged_document_with_origins", "file_doc"): (
        "foreign file opened here by _guard_foreign_doc and closed after the graft"
    ),
}

# (file, function qualname, call text) -> why a serializer without no_new_id is safe.
EXEMPT_SERIALIZERS: dict[tuple[str, str, str], str] = {
    (
        "model/tools/manager.py",
        "ToolManager.build_print_snapshot",
        "tmp_doc.save(str(dest), garbage=4 if self._model.secure_save_required else 0)",
    ): "tmp_doc is the private print copy built here (fitz.open() + graft), not a live handle",
    (
        "controller/pdf_controller.py",
        "PDFController.merge_ordered_sources_into_current",
        "self.model.serialize_document_bytes(merged_doc, in_memory=True)",
    ): "merged_doc is a new document composed by compose_merged_document_with_origins, closed after",
    # model/pdf_model.py (review r1 S3).  Not images, not copies:
    ("model/pdf_model.py", "PDFModel.export_pages._write_image", "pix.save(stage, output=output)"): (
        "a fitz.Pixmap image write, not a document serialization"
    ),
    ("model/pdf_model.py", "PDFModel.straighten_page", "straightened.save(buf, format='PNG')"): (
        "a PIL image write, not a document serialization"
    ),
    # Private documents built here:
    (
        "model/pdf_model.py",
        "PDFModel._prune_encrypted_container",
        "self.serialize_document_bytes(container, garbage=4, encryption=fitz.PDF_ENCRYPT_KEEP)",
    ): "container is the merge's private emptied copy (doc_bytes.open_isolated_copy), closed here",
    (
        "model/pdf_model.py",
        "PDFModel._save_doc_packed",
        "packed.save(str(target), garbage=0, encryption=fitz.PDF_ENCRYPT_KEEP, use_objstms=1)",
    ): "packed is the reopened private copy of _save_doc's first write, closed here",
    ("model/pdf_model.py", "PDFModel._repair_doc_xref_in_memory", "doc.tobytes(garbage=1, pretty=1)"): (
        "open-time repair of an unencrypted handle that is not yet a session's live handle; the repaired copy replaces it"
    ),
    # Forwarding and writers (a new /ID is part of the write):
    (
        "model/pdf_model.py",
        "PDFModel.serialize_document_bytes",
        "doc_bytes.serialize_doc(doc, garbage=garbage, no_new_id=no_new_id, deflate=deflate, "
        "encryption=encryption, scratch_dir=None if temp_dir is None else temp_dir.name, "
        "in_memory=in_memory or bool(self.secure_save_required) or "
        "(self.holds_encrypted_content and (not doc_bytes.source_is_encrypted(doc))))",
    ): "forwarding sink: no_new_id is the caller's; every serialize_document_bytes call site is checked",
    (
        "model/pdf_model.py",
        "PDFModel._save_doc",
        "doc.save(target, garbage=garbage, incremental=incremental, encryption=fitz.PDF_ENCRYPT_KEEP)",
    ): "the save chokepoint: a write, its new /ID is the saved file's",
    (
        "model/pdf_model.py",
        "PDFModel._roundtrip_live_doc",
        "self.serialize_document_bytes(doc, garbage=garbage, deflate=int(deflate), encryption=fitz.PDF_ENCRYPT_KEEP)",
    ): "a writer: the serialized bytes replace the live handle (in-memory GC / repair)",
    ("model/pdf_model.py", "PDFModel._capture_doc_snapshot", "self.serialize_document_bytes(self.doc)"): (
        "the SnapshotCommand before/after capture around a write (no reader calls it since 1b); "
        "no_new_id defaults to 1 there, so the live /ID stays (test_readonly_entries.py)"
    ),
    # model/vector_paths (B7 drafts 6b): numpy array bytes, not document serializations.
    ("model/vector_paths/edit.py", "selection_digest", "np.ascontiguousarray(mask, dtype=bool).tobytes()"): (
        "numpy array bytes (the selection mask digest), not a document serialization"
    ),
    ("model/vector_paths/transport.py", "save_index", "np.save(handle, np.concatenate(parts), allow_pickle=False)"): (
        "numpy array file write (the vector index transport), not a document serialization"
    ),
    ("model/vector_paths/transport.py", "_validate_paints", "paints.tobytes()"): (
        "numpy array bytes (paint table check), not a document serialization"
    ),
    ("model/vector_paths/transport.py", "_validate_pens", "pens.tobytes()"): (
        "numpy array bytes (pen table check), not a document serialization"
    ),
}


def _py_files() -> list[Path]:
    files = [REPO_ROOT / name for name in SCAN_FILES]
    for root in SCAN_ROOTS:
        files.extend(sorted((REPO_ROOT / root).rglob("*.py")))
    return [f for f in files if f.is_file()]


def _rel(path: Path) -> str:
    return path.relative_to(REPO_ROOT).as_posix()


class _Scan(ast.NodeVisitor):
    def __init__(self) -> None:
        self.stack: list[str] = []
        self.parents: dict[ast.AST, ast.AST] = {}
        self.calls: list[tuple[str, ast.Call]] = []

    def _enter(self, node: ast.AST, name: str) -> None:
        self.stack.append(name)
        self.generic_visit(node)
        self.stack.pop()

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        self._enter(node, node.name)

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        self._enter(node, node.name)

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
        self._enter(node, node.name)

    def visit_Call(self, node: ast.Call) -> None:
        self.calls.append((".".join(self.stack) or "<module>", node))
        self.generic_visit(node)


def _scan(path: Path) -> _Scan:
    tree = ast.parse(path.read_text(encoding="utf-8-sig"), filename=str(path))
    scan = _Scan()
    for parent in ast.walk(tree):
        for child in ast.iter_child_nodes(parent):
            scan.parents[child] = parent
    scan.visit(tree)
    return scan


def _call_name(call: ast.Call) -> str | None:
    if isinstance(call.func, ast.Attribute):
        return call.func.attr
    if isinstance(call.func, ast.Name):
        return call.func.id
    return None


def _kw(call: ast.Call, name: str) -> ast.expr | None:
    return next((k.value for k in call.keywords if k.arg == name), None)


def _is_false(node: ast.expr | None) -> bool:
    return isinstance(node, ast.Constant) and node.value is False


def _source_arg(call: ast.Call, index: int, keyword: str) -> ast.expr | None:
    if len(call.args) > index:
        return call.args[index]
    return _kw(call, keyword)


# The isolated-copy chokepoints: ``doc_bytes.isolated_copy`` (a fresh copy) and
# ``PDFModel.cached_isolated_copy`` (the active handle's copy for its current revision).
ISOLATED_COPY_CALLS = {"isolated_copy", "cached_isolated_copy"}


def _bound_by_isolated_copy(scan: _Scan, call: ast.Call, name: str) -> bool:
    """``call`` sits in the body of a ``with isolated_copy(...) as name`` of its own function."""
    node: ast.AST = call
    while node in scan.parents:
        parent = scan.parents[node]
        if isinstance(parent, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            return False
        if isinstance(parent, (ast.With, ast.AsyncWith)) and node in parent.body:
            for item in parent.items:
                expr = item.context_expr
                if (
                    isinstance(expr, ast.Call)
                    and _call_name(expr) in ISOLATED_COPY_CALLS
                    and isinstance(item.optional_vars, ast.Name)
                    and item.optional_vars.id == name
                ):
                    return True
        node = parent
    return False


def _graft_sites() -> list[tuple[str, str, str, int, bool]]:
    """``(file, qualname, source text, line, isolated)`` of every full graft."""
    sites = []
    for path in _py_files():
        scan = _scan(path)
        for qualname, call in scan.calls:
            sink = SINKS.get(_call_name(call) or "")
            if sink is None or not isinstance(call.func, ast.Attribute):
                continue
            if all(_is_false(_kw(call, flag)) for flag in ("annots", "links", "widgets")):
                continue  # content-only graft: measured pure (P3)
            src = _source_arg(call, *sink)
            if src is None:
                continue
            text = ast.unparse(src)
            isolated = isinstance(src, ast.Name) and _bound_by_isolated_copy(scan, call, src.id)
            sites.append((_rel(path), qualname, text, call.lineno, isolated))
    return sites


def test_guard_sees_the_known_graft_sites() -> None:
    """Not vacuous: the scan finds the sinks this commit is about."""
    found = {(f, q) for f, q, _t, _l, _i in _graft_sites()}
    assert ("model/tools/manager.py", "ToolManager.render_page_pixmap") in found
    assert ("model/tools/manager.py", "ToolManager.build_print_snapshot") in found
    assert ("model/pdf_model.py", "PDFModel.export_pages") in found


def test_every_full_graft_reads_an_isolated_copy() -> None:
    offenders = []
    seen_exempt = set()
    for file, qualname, text, line, isolated in _graft_sites():
        if isolated:
            continue
        key = (file, qualname, text)
        if key in EXEMPT_GRAFTS:
            seen_exempt.add(key)
            continue
        offenders.append(f"{file}:{line} {qualname}: source {text!r} is not a with isolated_copy(...) handle")
    stale = sorted(set(EXEMPT_GRAFTS) - seen_exempt)
    assert not offenders, "full insert_pdf grafts from a non-isolated source:\n" + "\n".join(offenders)
    assert not stale, f"EXEMPT_GRAFTS entries that match no site: {stale}"


def _root_files(root: str) -> list[Path]:
    path = REPO_ROOT / root
    return [path] if path.is_file() else sorted(path.rglob("*.py"))


def _serializer_calls() -> list[tuple[str, str, ast.Call]]:
    """``(file, qualname, call)`` of every serializer call under :data:`SERIALIZER_ROOTS`, before any filter."""
    calls = []
    for root in SERIALIZER_ROOTS:
        for path in _root_files(root):
            scan = _scan(path)
            for qualname, call in scan.calls:
                name = _call_name(call)
                if name in {"tobytes", "save"} and not isinstance(call.func, ast.Attribute):
                    continue
                if name not in SERIALIZERS:
                    continue
                calls.append((_rel(path), qualname, call))
    return calls


def _serializer_sites() -> list[tuple[str, str, str, int]]:
    sites = []
    for file, qualname, call in _serializer_calls():
        value = _kw(call, "no_new_id")
        if isinstance(value, ast.Constant) and value.value:
            continue
        sites.append((file, qualname, ast.unparse(call), call.lineno))
    return sites


def test_guard_visits_the_vector_commits_serializer_calls() -> None:
    """B7 drafts 6b test 20 (B-10): not vacuous for ``model/vector_paths``: the commit's own whole-document
    serialization (the history ``after`` image) is a call the guard visits, so a FILE-rung ``save_private`` added
    there is checked too.  NOT covered here (reviewer finding 1, 12-19, reproduced): a raw ``source.save(path,
    no_new_id=1)`` passes both guards; the "no document save outside doc_bytes under model/vector_paths" check is
    test_vector_paths_raw_save_guard.py (6b step iii, D46 (a))."""
    visited = {(f, q, _call_name(c)) for f, q, c in _serializer_calls()}
    vector = sorted(v for v in visited if v[0].startswith("model/vector_paths"))
    # 6b step (v): the attempt body moved from ``_run`` to ``_attempt`` (RAM rung); the FILE rung's two whole-document
    # writes are ``save_private`` calls the guard visits (their ``no_new_id=1`` and ``encryption`` are checked)
    assert ("model/vector_paths/commit.py", "_attempt", "serialize_in_memory") in visited, vector
    assert ("model/vector_paths/commit.py", "_write_before_image", "save_private") in visited, vector
    assert ("model/vector_paths/commit.py", "_write_after_image", "save_private") in visited, vector
    assert "save_private" in SERIALIZERS and DECRYPT_DOC_ARG.get("save_private") == 0
    assert "model/vector_paths" in DECRYPT_ROOTS


def test_no_serializer_in_tools_or_controller_rewrites_the_trailer_id() -> None:
    sites = _serializer_sites()
    offenders = [
        f"{file}:{line} {qualname}: {text}"
        for file, qualname, text, line in sites
        if (file, qualname, text) not in EXEMPT_SERIALIZERS
    ]
    stale = sorted(set(EXEMPT_SERIALIZERS) - {(f, q, t) for f, q, t, _l in sites})
    assert not offenders, "serializers without a truthy no_new_id:\n" + "\n".join(offenders)
    assert not stale, f"EXEMPT_SERIALIZERS entries that match no site: {stale}"


# (file, function qualname, document expression) -> why a decrypting serialization is safe.
EXEMPT_DECRYPTING: dict[tuple[str, str, str], str] = {
    ("model/pdf_optimizer.py", "_document_bytes", "doc"): (
        "forwarding sink: every _document_bytes call site is checked by this guard instead"
    ),
    ("model/pdf_optimizer.py", "apply_optimize_options", "working_doc"): (
        "working_doc is the optimizer's private working document (_open_optimize_snapshot), never a live handle"
    ),
    ("model/pdf_optimizer.py", "capture_optimize_source", "captured_doc"): (
        "captured_doc is the prepared private clone (or the clone itself) built from the isolated bytes"
    ),
}


def _decrypting_sites() -> list[tuple[str, str, str, int, bool]]:
    """``(file, qualname, document text, line, isolated)`` of every decrypting serialization."""
    sites = []
    for root in DECRYPT_ROOTS:
        for path in _root_files(root):
            scan = _scan(path)
            for qualname, call in scan.calls:
                name = _call_name(call) or ""
                if name not in DECRYPT_DOC_ARG:
                    continue
                encryption = _kw(call, "encryption")
                decrypts = name in ALWAYS_DECRYPTING or (
                    isinstance(encryption, ast.Attribute) and encryption.attr == "PDF_ENCRYPT_NONE"
                )
                if not decrypts:
                    continue
                index = DECRYPT_DOC_ARG[name]
                if index is None:
                    if not isinstance(call.func, ast.Attribute):
                        continue
                    target: ast.expr | None = call.func.value
                else:
                    target = call.args[index] if len(call.args) > index else None
                if target is None:
                    continue
                text = ast.unparse(target)
                isolated = isinstance(target, ast.Name) and _bound_by_isolated_copy(scan, call, target.id)
                sites.append((_rel(path), qualname, text, call.lineno, isolated))
    return sites


def test_guard_sees_the_decrypting_readers() -> None:
    """Not vacuous: the optimizer's decrypting serializations are found (isolated or not)."""
    found = {q for f, q, _t, _l, _i in _decrypting_sites() if f == "model/pdf_optimizer.py"}
    assert {"_document_bytes", "capture_optimize_source"} <= found, found


def test_no_decrypting_serializer_reads_a_live_handle() -> None:
    offenders = []
    seen_exempt = set()
    for file, qualname, text, line, isolated in _decrypting_sites():
        if isolated:
            continue
        key = (file, qualname, text)
        if key in EXEMPT_DECRYPTING:
            seen_exempt.add(key)
            continue
        offenders.append(f"{file}:{line} {qualname}: decrypts {text!r}, not a with isolated_copy(...) handle")
    stale = sorted(set(EXEMPT_DECRYPTING) - seen_exempt)
    assert not offenders, "decrypting serializations of a non-isolated document:\n" + "\n".join(offenders)
    assert not stale, f"EXEMPT_DECRYPTING entries that match no site: {stale}"
