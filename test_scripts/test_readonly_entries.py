"""Every public entry that claims to only read leaves the open document alone (U1; doc-mutation-gate proposal 5, 9.1).

The reader table lives in ``scripts/readonly_entry_sweep.py`` and is the one the corpus sweep drives; this file

1. fails when a public ``PDFModel`` or tool entry is neither gated, driven there, nor exempt with a reason,
2. proves the probe can see each kind of change it looks for (a probe that cannot fail proves nothing),
3. drives every reader over the page and file shapes the corpus sweep found to matter: a page turned by its own, an
   inherited and an odd ``/Rotate``, object streams, encryption, and a trailer whose ``/ID`` is an indirect object.

``test_live_handle_isolation.py`` keeps the deeper checks of the serializing readers (a KEEP save still decrypts, one
serialization per overlay render); its inventory covers ``NOT_A_WRITE_ENTRY`` and ``capture_*`` only.
"""
from __future__ import annotations

import inspect
import re
from pathlib import Path

import fitz
import pytest

from model import doc_bytes, write_gate
from model.pdf_model import PDFModel
from model.tools.manager import ToolManager
from scripts import pytest_write_guard
from scripts import readonly_entry_sweep as sweep
from utils.pdf_object_source import xref_set_key_exact

PASSWORD = "u-pass"
KINDS = ("plain", "objstm", "aes", "indirect_id", "turned")

# ------------------------------------------------------------------------------------------------ 1. inventory

_STATE = "reads or writes session bookkeeping only, never the document"
_SCAN = "image scan cache bookkeeping; the page read is image_scan_input (driven)"
_WRITER = "a writer under its own lease or a gated entry (write_gate)"
_FILES = "works on another file or an app-owned temp file, not the open document"
EXEMPT: dict[str, str] = {
    **dict.fromkeys(
        (
            "clear_session_damaged", "damaged_protected_paths", "file_rung_allowed", "file_rung_latched",
            "find_session_by_path", "get_active_session_id", "get_active_session_index", "get_dirty_session_ids",
            "get_session_id_by_index", "get_session_meta", "has_any_unsaved_changes", "is_session_damaged",
            "is_session_lost", "live_handle_generations", "lost_session_error", "mark_page_content_dirty",
            "mark_session_damaged", "note_encrypted_content", "note_saved_content_replaced", "optimize_capabilities",
            "password_for_handle", "preset_optimize_options", "published_revision", "session_has_unsaved_changes",
            "set_file_rung_latch", "set_text_target_mode", "cache_verified_candidate", "clear_verified_candidates",
            "build_preview_insert_css",
        ),
        _STATE,
    ),
    **dict.fromkeys(
        (
            "image_scan_failed", "image_scan_failure_reason", "mark_image_scan_failed", "admit_image_scan_set",
            "store_verified_scan", "take_verification_requests",
        ),
        _SCAN,
    ),
    **dict.fromkeys(
        ("commit_vector_plan", "record_vector_delete", "write_transaction", "submit_ocr_page", "drain_pending_ocr"),
        _WRITER,
    ),
    **dict.fromkeys(
        (
            "open_insert_source", "open_merge_source", "private_temp_file", "reserve_attempt_file",
            "release_attempt_file", "copy_lost_session_recovery", "save_external_document",
        ),
        _FILES,
    ),
    **dict.fromkeys(
        (
            "install_vector_index", "vector_index", "vector_index_current", "prepare_vector_ink",
            "vector_selection_mask", "vector_selection_segments", "vector_selection_presentation",
            "live_vector_selection_token", "vector_selection_page", "vector_plan_inputs", "clear_vector_selection",
            "plan_vector_move", "reselect_moved_vectors", "vector_line_overlaps", "select_coincident_vector_lines",
            "widen_vector_line_selection",
        ),
        "called inside the vector_select reader",
    ),
    "activate_session_by_index": "delegates to the gated activate_session",
    "vector_capture_bytes": "sums the capture cache",
    "verify_vector_digest": "compares a digest table made inside a vector commit; the caller holds the lease",
    "compose_merged_document_with_origins": "compose_merged_document (driven) delegates to it",
    "tools.watermark.apply_page_overlay": "ToolExtension hook: draws on a page of a derived copy",
    "tools.watermark.apply_watermarks_to_document": "draws on the document the caller hands it (a save clone)",
    "tools.watermark.prepare_derived_document": "bakes into a new derived document",
    "tools.watermark.prepare_doc_for_save": "a save-side hook of the gated save entries",
    "tools.watermark.adopt_session_watermarks": _STATE,
    "tools.watermark.persistable_watermarks": _STATE,
    "tools.watermark.capture_list_state": _STATE,
    "tools.watermark.restore_list_state": _STATE,
    "tools.watermark.change_for_history": _STATE,
    "tools.search.search_page_in_doc": "search_page (driven) delegates to it",
    "tools.ocr.availability": "asks for the OCR packages, reads no document",
    "tools.ocr.ocr_pages": "renders pages of the snapshot the worker is handed, not the open document",
}
# ToolExtension hooks every tool inherits: session bookkeeping, no document access of their own.
_HOOKS = {
    "on_session_open", "on_session_close", "on_session_saved", "has_unsaved_changes", "needs_page_overlay",
    "on_pages_restructured", "capture_page_state", "restore_page_state", "apply_page_overlay",
    "prepare_doc_for_save", "prepare_derived_document",
}


def _public_methods(owner: type, *, own_only: bool = False) -> set[str]:
    names = vars(owner) if own_only else dir(owner)
    return {
        name for name in names
        if not name.startswith("_")
        and not isinstance(inspect.getattr_static(owner, name), property)
        and callable(getattr(owner, name, None))
    }


def _inventory() -> set[str]:
    """Every public method of the model and of its four tools that no write gate covers."""
    found = _public_methods(PDFModel) - set(write_gate.GATED_MODEL_METHODS)
    model = PDFModel()
    try:
        for attribute in ("annotation", "watermark", "search", "ocr"):
            tool = type(getattr(model.tools, attribute))
            gated = set(write_gate.GATED_TOOL_METHODS.get(tool.__name__, ()))
            own = _public_methods(tool, own_only=True) - gated
            shared = {name for name in own & _HOOKS if f"tools.{attribute}.{name}" not in EXEMPT}
            found |= {f"tools.{attribute}.{name}" for name in own - shared}
    finally:
        model.close()
    return found


def _driven() -> set[str]:
    return {name.split(":", 1)[0] for name in sweep.READERS if not name.startswith("+")}


def test_every_public_entry_is_gated_driven_or_exempt() -> None:
    """A new public method fails here until it is gated, added to ``READERS``, or exempt with a reason."""
    inventory = _inventory()
    missing = inventory - _driven() - set(EXEMPT)
    assert not missing, f"public entries nobody checks for writes: {sorted(missing)}"
    stale = (_driven() | set(EXEMPT)) - inventory
    assert not stale, f"entries that no longer exist or are gated now: {sorted(stale)}"
    assert not _driven() & set(EXEMPT), "an entry is both driven and exempt"


def test_the_tool_manager_adds_no_entry_of_its_own() -> None:
    """Its public methods are the hooks above plus two the model wraps one to one."""
    assert _public_methods(ToolManager) - _HOOKS == {"build_print_snapshot", "render_page_pixmap"}


# ------------------------------------------------------------------------------------------------ fixtures


def _raw(objects: list[bytes], trailer: bytes = b"") -> bytes:
    out = bytearray(b"%PDF-1.7\n")
    offsets = []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += b"%d 0 obj\n%s\nendobj\n" % (number, body)
    start = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    out += b"".join(b"%010d 00000 n \n" % offset for offset in offsets)
    out += b"trailer\n<< /Size %d /Root 1 0 R %s >>\nstartxref\n%d\n%%%%EOF\n" % (len(objects) + 1, trailer, start)
    return bytes(out)


def _text(word: bytes) -> bytes:
    body = b"/G gs 40 100 m 200 100 l S q 60 0 0 60 200 200 cm /Im0 Do Q BT /F1 14 Tf 40 200 Td (%s) Tj ET" % word
    return b"<< /Length %d >>\nstream\n" % len(body) + body + b"\nendstream"


def _source(kind: str) -> bytes:
    """Three pages written byte by byte, so ``/LC 1.0`` and an odd ``/Rotate`` reach the file as written."""
    turns = [b"/Rotate 90", b"", b"/Rotate 450"] if kind == "turned" else [b"", b"", b""]
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R 10 0 R 5 0 R] /Count 3 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 300 300] /Resources 9 0 R /Contents 6 0 R %s "
        b"/Annots [12 0 R] >>" % turns[0],
        b"<< /Type /Page /Parent 10 0 R /MediaBox [0 0 300 300] /Resources 9 0 R /Contents 7 0 R %s >>" % turns[1],
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 300 300] /Resources 9 0 R /Contents 8 0 R %s >>" % turns[2],
        _text(b"alpha one"), _text(b"beta two"), _text(b"gamma three"),
        b"<< /Font << /F1 11 0 R >> /ExtGState << /G << /LC 1.0 /LW 2.0 >> >> /XObject << /Im0 13 0 R >> >>",
        # the second page sits under its own /Pages node: its turn is inherited
        b"<< /Type /Pages /Parent 2 0 R /Kids [4 0 R] /Count 1 %s >>" % (b"/Rotate 180" if kind == "turned" else b""),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< /Type /Annot /Subtype /Link /Rect [40 40 90 60] /Border [0 0 0] /A << /S /URI /URI (http://example.com) >> >>",
        b"<< /Type /XObject /Subtype /Image /Width 1 /Height 1 /ColorSpace /DeviceGray /BitsPerComponent 8 /Length 1 >>\n"
        b"stream\n\x40\nendstream",
    ]
    if kind == "indirect_id":
        objects.append(b"[<00112233445566778899AABBCCDDEEFF> <00112233445566778899AABBCCDDEEFF>]")
        return _raw(objects, b"/ID 14 0 R")
    data = _raw(objects, b"/ID [<00112233445566778899AABBCCDDEEFF> <00112233445566778899AABBCCDDEEFF>]")
    if kind == "objstm":
        with fitz.open("pdf", data) as doc:
            data = doc.tobytes(garbage=0, use_objstms=1, no_new_id=1)
        assert b"/ObjStm" in data, "fixture: object streams expected"
    elif kind == "aes":
        with fitz.open("pdf", data) as doc:
            data = doc.tobytes(garbage=0, encryption=fitz.PDF_ENCRYPT_AES_256, user_pw=PASSWORD, owner_pw="o-pass")
    return data


_TARGETS: dict[str, tuple[list[sweep.PageTarget], str]] = {}  # per kind: the fixture bytes give the same runs every time


class Session:
    """A model on one fixture, with the pages and the point/run targets the readers need."""

    def __init__(self, kind: str, tmp_path: Path) -> None:
        self.path = tmp_path / f"{kind}.pdf"
        self.path.write_bytes(_source(kind))
        self.password = PASSWORD if kind == "aes" else None
        self.out = tmp_path
        if kind not in _TARGETS:
            runs = sweep.FileRun(self.path, tmp_path, sweep.WriteRecorder(sweep.HERE))
            runs.password = self.password
            runs.sample = [0, 1, 2]
            runs.fresh()  # the scout: finds points and runs on a handle of its own
            runs.scout()
            runs.drop()
            _TARGETS[kind] = (runs.targets, runs.word)
        self.targets, self.word = _TARGETS[kind]
        assert all(target.run is not None for target in self.targets), "fixture: every page needs text"
        self.model = PDFModel()
        self.model.open_pdf(str(self.path), password=self.password)

    def drive(self, name: str) -> None:
        scope, call = sweep.READERS[name]
        for target in self.targets if scope == "page" else self.targets[:1]:
            call(sweep.Context(self.model, target, self.targets, self.out, self.word))

    def state(self) -> tuple[sweep.Light, sweep.Content]:
        return sweep.light_state(self.model.doc), sweep.content_state(self.model.doc)


@pytest.fixture
def session(request: pytest.FixtureRequest, tmp_path: Path):
    opened = Session(request.param, tmp_path)
    try:
        yield opened
    finally:
        opened.model.close()


# ------------------------------------------------------------------------------------------------ 2. the probe itself


@pytest.mark.parametrize("session", ["objstm", "plain"], indirect=True)
def test_the_probe_changes_nothing_by_itself(session: Session) -> None:
    first = session.state()
    assert session.state() == first


@pytest.mark.parametrize("session", ["plain"], indirect=True)
def test_the_probe_sees_a_number_change_its_type(session: Session) -> None:
    """``/LC 1.0`` and ``/LC 1`` print alike and draw differently: only the typed digest can tell them apart."""
    doc = session.model.doc
    resources = next(x for x in range(1, doc.xref_length()) if "/ExtGState" in doc.xref_object(x))
    before = sweep.content_state(doc)
    text = doc.xref_object(resources, compressed=True)
    xref_set_key_exact(doc, resources, "ExtGState", "<</G<</LC 1/LW 2.0>>>>")
    assert doc.xref_object(resources, compressed=True) == text, "the printed object must not show the change"
    assert before.diff(sweep.content_state(doc)) == {"type": [resources]}


@pytest.mark.parametrize("session", ["objstm"], indirect=True)
def test_the_probe_sees_the_layout_the_trailer_and_the_dirty_flag(session: Session) -> None:
    doc = session.model.doc
    start = sweep.light_state(doc)
    doc.tobytes(garbage=0, no_new_id=1)
    moved = sweep.light_state(doc)
    assert start.changes(moved) == ["layout"]
    doc.tobytes(garbage=0)
    renamed = sweep.light_state(doc)
    assert "trailer" in moved.changes(renamed)
    page = doc[0]
    page.set_rotation(90)
    page.set_rotation(0)
    assert "dirty" in renamed.changes(sweep.light_state(doc))


@pytest.mark.parametrize("session", ["plain"], indirect=True)
def test_a_mupdf_write_turns_whole_reals_into_integers(session: Session) -> None:
    """The retype of D41 (7) is in what a write PRODUCES, never in the handle it reads."""
    doc = session.model.doc
    before = sweep.content_state(doc)
    with fitz.open("pdf", doc_bytes.serialize_in_memory(doc, encryption=fitz.PDF_ENCRYPT_KEEP)) as copy:
        written = sweep.content_state(copy)
    keys = {key for whole in before.integral.values() for _leaf, key, _value in whole}
    assert {"LC", "LW"} <= keys
    assert not {key for whole in written.integral.values() for _leaf, key, _value in whole}
    assert before.diff(sweep.content_state(doc)) == {}


# ------------------------------------------------------------------------------------------------ 3. the matrix

# Serializing readers: on a file with object streams MuPDF rewrites WHERE an object lives, never what it holds (D40).
MOVES_LAYOUT = frozenset(
    {
        "+build_working_doc_for_optimized_copy", "+current_document_size_bytes", "+open_preview_session",
        "build_pdf_audit_report", "build_print_snapshot", "cached_isolated_copy", "capture_optimize_source",
        "capture_print_snapshot_bytes", "capture_published_snapshot", "capture_session_transfer_bytes",
        "capture_worker_snapshot_bytes", "compose_merged_document", "export_pages", "export_pages:image",
        "get_tiered_commit_engine", "ocr_source_keys_from_snapshot", "save_optimized_copy",
        "save_optimized_copy_from_snapshot", "serialize_document_bytes", "write_pruned_live_copy",
    }
)
# The one open defect class (TODOS 2026-12-19, plan 9.1; the fix belongs to another lane): text reads turn the live page
# to 0 and back.  May only shrink: a reader leaves when its text extraction no longer turns the page, and a reader that
# is not listed fails.  An entry that no longer writes does not fail here, so the fix can land in any order.
TURNS_THE_PAGE = frozenset(
    {
        "+derive_tier0_preview_target", "ensure_page_index_built", "get_char_context_at_point", "get_chars_in_run",
        "get_object_info_at_point", "get_text_in_rect", "get_text_info_at_point", "get_text_selection_bounds", "get_text_selection_lines",
        "get_text_selection_snapshot", "get_text_selection_snapshot_from_run", "refresh_structural_indexes",
        "tools.annotation.get_text_bounds", "tools.search.search_page", "tools.search.search_text",
    }
)


# The two production sites of that class, as the write guard names them.
_TURNING_SITES = {
    "model/page_content_text.py:content_textpage",
    "model/pdf_content_ops.py:_LazyPlacements.placements",
}


def test_the_open_defect_list_only_shrinks() -> None:
    assert len(TURNS_THE_PAGE) <= 15
    assert set(sweep.READERS) >= TURNS_THE_PAGE | MOVES_LAYOUT


@pytest.mark.parametrize("reader", sorted(sweep.READERS))
@pytest.mark.parametrize("session", KINDS, indirect=True)
def test_a_reader_leaves_the_open_document_alone(session: Session, reader: str, request) -> None:
    kind = request.node.callspec.params["session"]
    light, content = session.state()
    epoch = session.model.write_gate.write_epoch
    handle = session.model.doc
    session.drive(reader)
    if kind == "turned" and reader in TURNS_THE_PAGE:
        # The write guard sees the same known write at the same site; its allowlist names the entries other tests
        # happen to drive, this matrix drives all of them.  Any other site still fails the test.
        guard = pytest_write_guard._findings
        guard[:] = [finding for finding in guard if finding[1] not in _TURNING_SITES]
    assert session.model.doc is handle
    now, after = session.state()
    changed = set(light.changes(now))
    if kind == "objstm" and reader in MOVES_LAYOUT:
        changed.discard("layout")
    if kind == "turned" and reader in TURNS_THE_PAGE:
        changed.discard("dirty")
    assert not changed, f"{reader} changed the open document: {sorted(changed)}"
    if not (kind == "turned" and reader in TURNS_THE_PAGE):
        assert content.diff(after) == {}, f"{reader} changed objects of the open document"
    assert session.model.write_gate.write_epoch == epoch, f"{reader} counted as a write"


# ------------------------------------------------------------------------------------------------ 4. the /ID class


def test_no_snapshot_writer_gives_its_source_a_new_id_unless_asked() -> None:
    """A write without ``no_new_id`` puts a new ``/ID`` into the document it READS (P5).  The default used to be that
    write, so an injected serializer (the text-commit engine and preview call ``serialize(doc)``) did it on every
    preview, out of the static guard's sight.  Asking for a new id is now the explicit case."""
    for writer in (
        doc_bytes.serialize_doc, doc_bytes.serialize_in_memory, doc_bytes.serialize_via_file, doc_bytes.save_private,
        PDFModel.serialize_document_bytes,
    ):
        assert inspect.signature(writer).parameters["no_new_id"].default == 1, writer.__qualname__


@pytest.mark.parametrize("session", ["plain", "indirect_id", "aes"], indirect=True)
def test_an_undo_snapshot_and_the_engine_serializer_keep_the_id(session: Session) -> None:
    doc = session.model.doc
    before = session.state()
    session.model._capture_doc_snapshot()
    doc_bytes.keep_snapshot_in_memory(doc)
    session.model.get_tiered_commit_engine()._build_scratch_copy().close()
    assert before[0].changes(sweep.light_state(doc)) == []
    assert before[1].diff(sweep.content_state(doc)) == {}


#: One PDF string as MuPDF prints it: ``<hex>``, or ``(text)`` with ``\\``, ``(`` and ``)`` escaped.  It picks the
#: second form when enough of the (random) id bytes are printable, so an id can hold a space, ``<`` or ``]``.
_PDF_STRING = re.compile(r"<[0-9A-Fa-f]*>|\((?:\\.|[^\\()])*\)", re.DOTALL)


def _id_pair(array: str) -> list[str]:
    pair = _PDF_STRING.findall(array)
    assert len(pair) == 2 and array == f"[{pair[0]}{pair[1]}]", f"unexpected /ID {array!r}"
    return pair


def test_an_id_pair_is_read_in_either_string_form() -> None:
    first = "<37557BC2AE29C397C3AAC29BC2A3C3A9>"
    for second in ("<C8EB6FA5E99DF90AEE7094D7FA16CF22>", r"(B#\225\r A\323]<\3318\3210p\320')", r"(a\)b \(c><\\)"):
        assert _id_pair(f"[{first}{second}]") == [first, second]


@pytest.mark.parametrize("session", ["plain", "aes"], indirect=True)
def test_every_user_save_still_writes_a_new_id(session: Session, tmp_path: Path) -> None:
    """The other half: a snapshot keeps the ``/ID``, a file the user saves gets a new second element (the first,
    which names the document, stays)."""

    def ids(path: Path) -> list[str]:
        with fitz.open(path) as doc:
            if session.password:
                doc.authenticate(session.password)
            return _id_pair(doc.xref_get_key(-1, "ID")[1])

    first, second = ids(session.path)
    saved = tmp_path / "as.pdf"
    session.model.save_as(str(saved))
    session.model.rotate_pages([1], 90)
    session.model.save_as(str(tmp_path / "again.pdf"))
    copy = tmp_path / "small.pdf"
    session.model.save_optimized_copy(str(copy), session.model.preset_optimize_options("快速"))
    seen = [ids(path) for path in (saved, tmp_path / "again.pdf", copy)]
    assert all(row[0] == first for row in seen[:2])
    assert second not in {row[1] for row in seen}
    assert len({row[1] for row in seen}) == 3
