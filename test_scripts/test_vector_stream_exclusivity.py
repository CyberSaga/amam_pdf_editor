"""B7 drafts commit 2 (D16, plans/b7-drafts.md): in-place stream writes are admitted on the parsed object graph only.

A vector delete writes a content stream in place only when MuPDF's parsed object graph (every live xref, compressed
objects included, plus the trailer; indirect references unresolved) shows the edited page -- or its own indirect
/Contents array, itself referenced by the page alone -- as the one referrer of that stream, and no object failed to
load.  Otherwise the stream is copied to a new xref.  After the write every other page's reach (content streams,
resources, annotations; /Parent not followed) must be unchanged.  The digest table works on sparse xref tables
(missing slots are null slots, not load errors).  The byte-regex reference counter is gone.

Fixtures are built in-test with fitz (no Qt here).
"""

from __future__ import annotations

import ast
import re
import sys
from pathlib import Path

import fitz
import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from model.object_op_refusal import ObjectOpRefusal  # noqa: E402
from model.object_requests import VectorSelectionQuery  # noqa: E402
from model.pdf_model import PDFModel  # noqa: E402
from model.vector_paths import commit_state as cs  # noqa: E402
from model.vector_paths.edit import plan_delete  # noqa: E402
from model.vector_paths.scan import scan_page  # noqa: E402

BODY = b"0 0 0 RG 1 w 20 370 m 120 370 l S 1 0 0 rg 150 160 40 40 re f"
RECT = b"150 160 40 40 re f"


# --------------------------------------------------------------------------- fixtures


def _base(pages: int = 1) -> fitz.Document:
    doc = fitz.open()
    for _ in range(pages):
        page = doc.new_page(width=300, height=400)
        page.insert_text((5, 5), " ")
        doc.update_stream(page.get_contents()[0], BODY)
    return doc


def _shared_direct() -> fitz.Document:
    doc = _base(2)
    doc.xref_set_key(doc[1].xref, "Contents", f"{doc[0].get_contents()[0]} 0 R")
    return doc


def _shared_through_indirect_array() -> fitz.Document:
    """Page 1's /Contents is an indirect array object that holds page 0's stream."""
    doc = _base(2)
    arr = doc.get_new_xref()
    doc.update_object(arr, f"[{doc[0].get_contents()[0]} 0 R]")
    doc.xref_set_key(doc[1].xref, "Contents", f"{arr} 0 R")
    return doc


def _shared_by_both_through_one_array() -> fitz.Document:
    """Both pages' /Contents are the SAME indirect array object."""
    doc = _base(2)
    arr = doc.get_new_xref()
    doc.update_object(arr, f"[{doc[0].get_contents()[0]} 0 R]")
    doc.xref_set_key(doc[0].xref, "Contents", f"{arr} 0 R")
    doc.xref_set_key(doc[1].xref, "Contents", f"{arr} 0 R")
    return doc


def _shared_as_form_of_other_page() -> fitz.Document:
    """Page 1 paints page 0's content stream as a Form XObject (a resource, not /Contents)."""
    doc = _base(2)
    s = doc[0].get_contents()[0]
    doc.xref_set_key(s, "Type", "/XObject")
    doc.xref_set_key(s, "Subtype", "/Form")
    doc.xref_set_key(s, "BBox", "[0 0 300 400]")
    doc.xref_set_key(doc[1].xref, "Resources", f"<< /XObject << /Fm0 {s} 0 R >> >>")
    doc.update_stream(doc[1].get_contents()[0], b"q /Fm0 Do Q")
    return doc


def _entry_kind(doc: fitz.Document, xref: int) -> str:
    pdf = fitz._as_pdf_document(doc)
    entry = fitz.mupdf.ll_pdf_get_xref_entry_no_change(pdf.m_internal, xref)
    return "" if entry is None else str(entry.type)


def _objstm_bytes(doc: fitz.Document) -> bytes:
    return doc.tobytes(use_objstms=1, garbage=0)


def _alias_objstm(data: bytes) -> bytes:
    """Rename every object stream's /Type to the hex-escaped alias /Obj#53tm (MuPDF parses it as /ObjStm)."""
    out = re.sub(rb"/Type\s*/ObjStm", b"/Type/Obj#53tm", data)
    assert out != data and b"/ObjStm" not in out
    return out


def _sparse_bytes(extra_objects: dict[int, bytes] | None = None, size: int = 9) -> bytes:
    """A classic xref with subsections ``0 1`` and ``3 n``: slots 1 and 2 are absent from the table."""
    objs = {
        3: b"<< /Type /Catalog /Pages 4 0 R >>",
        4: b"<< /Type /Pages /Kids [5 0 R] /Count 1 >>",
        5: b"<< /Type /Page /Parent 4 0 R /MediaBox [0 0 300 400] /Contents 6 0 R >>",
    }
    objs.update(extra_objects or {})
    out = bytearray(b"%PDF-1.7\n")
    offs: dict[int, int] = {}
    for n in sorted(objs):
        offs[n] = len(out)
        out += b"%d 0 obj\n" % n + objs[n] + b"\nendobj\n"
    offs[6] = len(out)
    out += b"6 0 obj\n<< /Length %d >>\nstream\n" % len(BODY) + BODY + b"\nendstream\nendobj\n"
    xref = len(out)
    nums = sorted(offs)
    assert nums == list(range(3, 3 + len(nums)))
    out += b"xref\n0 1\n0000000000 65535 f \n3 %d\n" % len(nums)
    for n in nums:
        out += b"%010d 00000 n \n" % offs[n]
    out += b"trailer\n<< /Size %d /Root 3 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (size, xref)
    return bytes(out)


def _with_broken_object(data: bytes) -> tuple[bytes, int]:
    """``data`` plus an incremental update that adds one object with a syntax error (an unclosed array).

    MuPDF 1.27.1 fails to load it without repairing the file (measured: "array not closed before end of file")."""
    doc = fitz.open("pdf", data)
    num, root = doc.xref_length(), doc.pdf_catalog()
    doc.close()
    prev = int(re.findall(rb"startxref\s+(\d+)", data)[-1])
    out = bytearray(data)
    off = len(out)
    out += b"%d 0 obj\n<< /A [1 2 >> /B (x\nendobj\n" % num
    xref = len(out)
    out += b"xref\n%d 1\n%010d 00000 n \n" % (num, off)
    out += b"trailer\n<< /Size %d /Root %d 0 R /Prev %d >>\nstartxref\n%d\n%%%%EOF\n" % (num + 1, root, prev, xref)
    return bytes(out), num


# --------------------------------------------------------------------------- model helpers


def _model(tmp_path: Path, data: bytes) -> PDFModel:
    path = tmp_path / "v.pdf"
    path.write_bytes(data)
    model = PDFModel()
    model.open_pdf(str(path))
    assert not model.doc.is_repaired
    streams, frame = model.vector_page_source(1)
    model.install_vector_index(1, scan_page(list(streams), frame))
    return model


def _delete_rect(model: PDFModel):
    from model.geometry import unrotated_to_visual_point

    index = model.vector_index(1)
    p = index.paths[1]
    seg = index.segments[int(p["seg_start"])]
    pt = unrotated_to_visual_point(model.doc[0], fitz.Point((seg["x0"] + seg["x1"]) / 2, (seg["y0"] + seg["y1"]) / 2))
    info = model.vector_select(VectorSelectionQuery(1, (pt.x, pt.y, pt.x, pt.y), 3.0, "click", "replace"))
    assert info is not None and info.count == 1
    inputs = model.vector_plan_inputs(info.token)
    assert inputs is not None
    plan = plan_delete(*inputs)
    return model.commit_vector_plan(plan, info.token)


def _decoded(doc: fitz.Document, page: int) -> bytes:
    return b"".join(doc.xref_stream(x) or b"" for x in doc[page].get_contents())


def _render(doc: fitz.Document, page: int) -> bytes:
    return doc[page].get_pixmap(dpi=36).samples


def _assert_copied_and_other_page_unchanged(model: PDFModel) -> None:
    doc = model.doc
    before = doc[0].get_contents()
    other_bytes, other_pixels = _decoded(doc, 1), _render(doc, 1)
    result = _delete_rect(model)
    assert result is not None, model.last_object_op_refusal
    after = doc[0].get_contents()
    assert after != before and not set(after) & set(before)  # the edited stream went to a new xref
    assert RECT not in _decoded(doc, 0)
    assert _decoded(doc, 1) == other_bytes and _render(doc, 1) == other_pixels


# --------------------------------------------------------------------------- (a) shared streams copy


@pytest.mark.parametrize(
    "build",
    [_shared_direct, _shared_through_indirect_array, _shared_by_both_through_one_array, _shared_as_form_of_other_page],
    ids=["direct", "indirect-array", "same-array-both-pages", "form-xobject-of-other-page"],
)
@pytest.mark.parametrize("storage", ["plain", "objstm", "objstm-alias"])
def test_a_shared_stream_is_copied_and_the_other_page_renders_unchanged(tmp_path, build, storage):
    doc = build()
    data = doc.tobytes(garbage=0) if storage == "plain" else _objstm_bytes(doc)
    if storage == "objstm-alias":
        data = _alias_objstm(data)
    model = _model(tmp_path, data)
    if storage != "plain":  # the referrer that makes the stream shared really is a compressed object
        assert _entry_kind(model.doc, model.doc[1].xref) == "o"
    _assert_copied_and_other_page_unchanged(model)


@pytest.mark.parametrize("storage", ["objstm", "objstm-alias"])
def test_sole_referrer_on_the_parsed_graph_sees_compressed_referrers(storage):
    """Unit level: the graph walk reads referrers stored inside (aliased) object streams."""
    data = _objstm_bytes(_shared_through_indirect_array())
    if storage == "objstm-alias":
        data = _alias_objstm(data)
    doc = fitz.open("pdf", data)
    stream = doc[0].get_contents()[0]
    table = cs.digest_table(doc, graph=True)
    assert not table.load_errors
    arr = int(doc.xref_get_key(doc[1].xref, "Contents")[1].split()[0])
    assert _entry_kind(doc, arr) == "o"
    assert sorted(cs.referrers(table)[stream]) == sorted([doc[0].xref, arr])
    assert cs.sole_page_streams(table, doc[0].xref, [stream], None) == frozenset()


def test_sole_referrer_admits_an_exclusive_stream_and_its_own_indirect_array():
    doc = _base(2)
    s0 = doc[0].get_contents()[0]
    arr = doc.get_new_xref()
    doc.update_object(arr, f"[{s0} 0 R]")
    doc.xref_set_key(doc[0].xref, "Contents", f"{arr} 0 R")
    doc = fitz.open("pdf", _objstm_bytes(doc))
    table = cs.digest_table(doc, graph=True)
    assert cs.sole_page_streams(table, doc[0].xref, [s0], arr) == frozenset({s0})
    assert cs.sole_page_streams(table, doc[0].xref, [s0], None) == frozenset()  # the page itself is not the referrer


def test_exclusivity_counts_edges_not_distinct_referrers():
    """D22: a page that names its content stream twice (in /Contents and as its own Form XObject) does not own it
    alone; replaces the deleted ``reference_counts`` case ``5 0 R 5 0 R`` -> 2 at the graph level."""
    doc = _base(1)
    s = doc[0].get_contents()[0]
    doc.xref_set_key(s, "Type", "/XObject")
    doc.xref_set_key(s, "Subtype", "/Form")
    doc.xref_set_key(s, "BBox", "[0 0 300 400]")
    doc.xref_set_key(doc[0].xref, "Resources", f"<< /XObject << /Fm0 {s} 0 R >> >>")
    doc = fitz.open("pdf", doc.tobytes(garbage=0))
    table = cs.digest_table(doc, graph=True)
    assert cs.referrers(table)[s] == [doc[0].xref, doc[0].xref]
    assert cs.sole_page_streams(table, doc[0].xref, [s], None) == frozenset()


def test_an_exclusive_stream_in_an_objstm_file_is_written_in_place(tmp_path):
    model = _model(tmp_path, _objstm_bytes(_base(2)))
    before = model.doc[0].get_contents()
    other = _decoded(model.doc, 1)
    assert _delete_rect(model) is not None, model.last_object_op_refusal
    assert model.doc[0].get_contents() == before and RECT not in _decoded(model.doc, 0)
    assert _decoded(model.doc, 1) == other


# --------------------------------------------------------------------------- (b) regex false positives write in place


def _orphan_string_mentions_stream() -> bytes:
    doc = _base(1)
    s = doc[0].get_contents()[0]
    note = doc.get_new_xref()
    doc.update_object(note, f"<< /Note ({s} 0 R) /Hex <{(f'{s} 0 R').encode().hex()}> >>")
    return doc.tobytes(garbage=0)


def _other_stream_data_mentions_stream() -> bytes:
    doc = _base(1)
    s = doc[0].get_contents()[0]
    other = doc.get_new_xref()
    doc.update_object(other, "<< >>")
    doc.update_stream(other, f"% {s} 0 R\n{s} 0 R\n".encode(), compress=False)
    return doc.tobytes(garbage=0)


@pytest.mark.parametrize(
    "build", [_orphan_string_mentions_stream, _other_stream_data_mentions_stream], ids=["string", "stream-data"]
)
def test_a_reference_lookalike_outside_the_object_graph_does_not_force_a_copy(tmp_path, build):
    model = _model(tmp_path, build())
    before = model.doc[0].get_contents()
    size_before = model.doc.xref_length()
    assert _delete_rect(model) is not None, model.last_object_op_refusal
    assert model.doc[0].get_contents() == before  # written in place: the page is the sole parsed referrer
    assert model.doc.xref_length() == size_before
    assert RECT not in _decoded(model.doc, 0)


# --------------------------------------------------------------------------- (c) a load error forces a copy


def test_an_object_that_fails_to_load_is_never_written_in_place(tmp_path):
    """Measured 12-02: MuPDF's serializer raises on the unloadable object, so the undo before-image cannot be taken
    and the commit refuses before any write.  The copy decision itself is pinned on the digest table below."""
    data, _broken = _with_broken_object(_base(1).tobytes(garbage=0))
    model = _model(tmp_path, data)
    before, size = model.doc[0].get_contents(), model.doc.xref_length()
    assert _delete_rect(model) is None
    assert model.last_object_op_refusal.reason is ObjectOpRefusal.OPERATION_FAILED
    assert model.doc[0].get_contents() == before and model.doc.xref_length() == size
    assert _decoded(model.doc, 0) == BODY


def test_the_digest_table_records_a_load_error_instead_of_raising():
    data, broken = _with_broken_object(_base(1).tobytes(garbage=0))
    doc = fitz.open("pdf", data)
    table = cs.digest_table(doc, graph=True)
    assert table.load_errors == frozenset({broken})
    assert not table.repaired
    assert cs.sole_page_streams(table, doc[0].xref, doc[0].get_contents(), None) == frozenset()
    assert cs.digest_table(doc).entries == table.entries  # same digests with or without the graph


def test_a_repair_during_the_pass_is_reported():
    """An xref entry pointing at garbage makes MuPDF rebuild the table during the read (measured 12-02)."""
    data = _base(1).tobytes(garbage=0)
    doc = fitz.open("pdf", data)
    num, root = doc.xref_length(), doc.pdf_catalog()
    doc.close()
    prev = int(re.findall(rb"startxref\s+(\d+)", data)[-1])
    out = bytearray(data)
    off = len(out)
    out += b"garbage garbage\n"
    xref = len(out)
    out += b"xref\n%d 1\n%010d 00000 n \n" % (num, off)
    out += b"trailer\n<< /Size %d /Root %d 0 R /Prev %d >>\nstartxref\n%d\n%%%%EOF\n" % (num + 1, root, prev, xref)
    doc = fitz.open("pdf", bytes(out))
    assert not doc.is_repaired
    table = cs.digest_table(doc, graph=True)
    assert table.repaired
    assert cs.sole_page_streams(table, doc[0].xref, doc[0].get_contents(), None) == frozenset()


# --------------------------------------------------------------------------- (d) sparse xref tables


def test_the_digest_table_reads_a_sparse_xref_table_without_raising():
    doc = fitz.open("pdf", _sparse_bytes())
    assert _entry_kind(doc, 1) == "\x00" and _entry_kind(doc, 2) == "\x00"
    table = cs.digest_table(doc, graph=True)
    null = cs.digest_table(fitz.open("pdf", _sparse_bytes())).entries[1]
    assert table.entries[1] == table.entries[2] == null
    assert not table.load_errors and not table.dangling
    assert cs.sole_page_streams(table, 5, [6], None) == frozenset({6})


def test_a_reference_to_an_absent_slot_is_dangling():
    doc = fitz.open("pdf", _sparse_bytes({7: b"<< /Ref 1 0 R >>"}))
    table = cs.digest_table(doc)
    assert (7, 1) in table.dangling


def test_a_sparse_xref_file_is_written_in_place(tmp_path):
    model = _model(tmp_path, _sparse_bytes())
    assert model.doc[0].get_contents() == [6]
    assert _delete_rect(model) is not None, model.last_object_op_refusal
    assert model.doc[0].get_contents() == [6] and RECT not in _decoded(model.doc, 0)


# --------------------------------------------------------------------------- non-target prestate is verified


def test_a_wrong_exclusivity_answer_is_caught_by_the_other_pages_prestate(tmp_path, monkeypatch):
    """The outcome check: should the graph answer ever be wrong, the other page's reach changes and the commit
    is rejected and rolled back."""
    model = _model(tmp_path, _shared_direct().tobytes(garbage=0))
    shared = model.doc[0].get_contents()[0]
    other_bytes, other_pixels = _decoded(model.doc, 1), _render(model.doc, 1)
    monkeypatch.setattr(cs, "sole_page_streams", lambda table, page_xref, streams, array: frozenset(streams))
    assert _delete_rect(model) is None
    assert model.last_object_op_refusal.reason is ObjectOpRefusal.VECTOR_COMMIT_REJECTED
    assert model.doc[0].get_contents() == [shared] and _decoded(model.doc, 0) == BODY
    assert _decoded(model.doc, 1) == other_bytes and _render(model.doc, 1) == other_pixels
    assert model.vector_editing_blocked is None  # the rollback verified


# --------------------------------------------------------------------------- (e) the byte-regex counter is gone


def test_the_byte_regex_reference_counter_is_gone():
    model_dir = REPO_ROOT / "model"
    hits: list[str] = []
    for path in model_dir.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8-sig"))
        for node in ast.walk(tree):
            if isinstance(node, ast.FunctionDef) and node.name == "reference_counts":
                hits.append(f"{path.name}: def reference_counts")
            if isinstance(node, ast.Attribute) and node.attr in ("reference_counts", "_COUNT_REF"):
                hits.append(f"{path.name}: .{node.attr}")
            if isinstance(node, ast.Name) and node.id == "_COUNT_REF":
                hits.append(f"{path.name}: _COUNT_REF")
    assert not hits, hits
    commit_src = (model_dir / "vector_paths" / "commit.py").read_text(encoding="utf-8")
    assert '"/ObjStm" in' not in commit_src  # no byte search of a snapshot gates the write either
    assert "serialize_document_bytes" not in commit_src  # the post-copy check reads the graph, not a re-serialisation
