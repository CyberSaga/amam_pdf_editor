"""A4 after the slice review: a vector delete leaves nothing of the deleted drawing behind the OCR layer, and an object
operation whose OCR layer cannot go back on is taken back whole.  Real PDFs, the real model and ``CommandManager``."""

from __future__ import annotations

import sys
from pathlib import Path

import fitz
import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from model import ocr_history, ocr_layer  # noqa: E402
from model.object_op_refusal import ObjectOpRefusal  # noqa: E402
from model.object_requests import (  # noqa: E402
    DeleteObjectRequest,
    MoveObjectRequest,
    ResizeObjectRequest,
    RotateObjectRequest,
)
from model.pdf_model import PDFModel  # noqa: E402
from test_scripts.test_ocr_history import assert_ocr, hits, ocr, two_pages  # noqa: E402
from test_scripts.test_ocr_history_edges import (  # noqa: E402, F401
    OVER_NATIVE,
    dirty,
    layer_writes_are_gated,
    new_model,
    rebuild,
    recorded,
)
from test_scripts.test_vector_history_candidate import _delete, _open  # noqa: E402

# ------------------------------------------------------------------ what a vector delete removed is gone


def content(doc: fitz.Document, page: int = 0) -> list[bytes]:
    """The page's own decoded content streams, without the OCR layer's call."""
    return [doc.xref_stream(x) for x in doc[page].get_contents() if "/AMAMOCR" not in doc.xref_object(x)]


def streams(path: str | Path) -> list[bytes]:
    """Every stream of the file, referenced by a page or not."""
    with fitz.open(str(path)) as doc:
        return [doc.xref_stream(x) or b"" for x in range(1, doc.xref_length()) if doc.xref_is_stream(x)]


def layer_base(doc: fitz.Document, page: int = 0) -> tuple[list[int], list[int]]:
    """``(what the layer's call keeps as the base /Contents, what the page has now)``, as object numbers."""
    pdf, xref = fitz._as_pdf_document(doc), doc.page_xref(page)
    ref = ocr_layer.find(doc, xref)
    assert ref is not None
    mu = fitz.mupdf
    kept = mu.pdf_dict_gets(mu.pdf_dict_gets(mu.pdf_load_object(pdf, ref.call_xref), "AMAMOCR"), "Contents")
    return (
        [mu.pdf_to_num(item) for item in ocr_layer._content_items(kept)],
        [x for x in doc[page].get_contents() if x != ref.call_xref],
    )


def save(model: PDFModel, path: Path, where: str, tmp_path: Path) -> Path:
    target = path if where == "same-path" else tmp_path / "other.pdf"
    model.save_as(str(target))
    return target


@pytest.mark.parametrize("where", ["same-path", "save-as"])
@pytest.mark.parametrize("steps", ["delete", "undo-redo", "twice"])
@pytest.mark.parametrize("rung", ["ram", "file"])
def test_deleted_vectors_do_not_stay_in_the_file_behind_the_ocr_layer(tmp_path, rung, steps, where):
    m, path = _open(tmp_path)
    try:
        ocr(m, 1, "FirstScan", 40.0)
        ocr(m, 2, "OtherScan", 40.0)
        if rung == "file":
            m.set_file_rung_latch(m.get_active_session_id(), True)
        deleted = content(m.doc)
        _delete(m)
        if steps == "twice":
            deleted += content(m.doc)
            _delete(m, (70.0, 30.0))
        elif steps == "undo-redo":
            assert m.command_manager.undo() is True, m.last_object_op_refusal
            assert content(m.doc) == deleted
            assert m.command_manager.redo() is True, m.last_object_op_refusal
        kept, now = layer_base(m.doc)
        assert kept == now
        assert_ocr(m, {1: "FirstScan", 2: "OtherScan"})
        assert m.secure_save_required is True
        target = save(m, path, where, tmp_path)
        left = streams(target)
        assert content(m.doc)[0] in left, "the page itself was not saved"
        assert not [s for s in deleted if s in left]
        with fitz.open(str(target)) as saved:
            assert "FirstScan" in saved[0].get_text() and "OtherScan" in saved[1].get_text()
    finally:
        m.close()


@pytest.mark.parametrize("steps", ["delete", "undo-redo"])
def test_a_layer_that_came_with_the_file_keeps_nothing_either(tmp_path, steps):
    """The session never asked for the layer of this page, so its store does not know it."""
    first, path = _open(tmp_path)
    ocr(first, 1, "FirstScan", 40.0)
    first.save_as(str(path))
    first.close()
    m, path = _open(tmp_path, path.read_bytes(), "b.pdf")
    try:
        assert m.tools.ocr.store().layers == {}
        deleted = content(m.doc)
        _delete(m)
        if steps == "undo-redo":
            assert m.command_manager.undo() is True and m.command_manager.redo() is True
        m.save_as(str(path))
        assert not [s for s in deleted if s in streams(path)]
        assert_ocr(m, {1: "FirstScan"})
    finally:
        m.close()


def test_the_layer_comes_off_the_page_as_the_delete_left_it(tmp_path):
    m, _path = _open(tmp_path)
    try:
        ocr(m, 1, "FirstScan", 40.0)
        before = content(m.doc)
        _delete(m)
        after = content(m.doc)
        assert after != before
        with ocr_history.base_page(m, 0):
            assert content(m.doc) == after and ocr_layer.find(m.doc, m.doc.page_xref(0)) is None
        assert m.command_manager.undo() is True and content(m.doc) == before
        assert m.command_manager.redo() is True and content(m.doc) == after
        assert m.clear_ocr_layer(1) is True
        assert content(m.doc) == after and hits(m, 1, "FirstScan") == 0
    finally:
        m.close()


@pytest.mark.parametrize("direction", ["delete", "redo"])
def test_a_delete_whose_layer_cannot_follow_publishes_nothing(tmp_path, monkeypatch, direction):
    m, _path = _open(tmp_path)
    try:
        ocr(m, 1, "FirstScan", 40.0)
        if direction == "redo":
            _delete(m)
            assert m.command_manager.undo() is True
        history = m.command_manager
        handle, before, counts = m.doc, m.doc.tobytes(no_new_id=True), (history.undo_count, history.redo_count)
        with monkeypatch.context() as patch:
            patch.setattr(ocr_layer, "settle", lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError("no room")))
            if direction == "delete":
                with pytest.raises(AssertionError):
                    _delete(m)
            else:
                with pytest.raises(Exception):  # noqa: B017 - the refusal type is the history step's own
                    history.redo()
        assert m.doc is handle and handle.tobytes(no_new_id=True) == before
        assert (history.undo_count, history.redo_count) == counts and not m.session_damaged
        if direction == "delete":
            _delete(m)
        else:
            assert history.redo() is True
        assert_ocr(m, {1: "FirstScan"})
    finally:
        m.close()


# ------------------------------------------------------------------ object operations: whole, or not at all


def picture() -> bytes:
    pix = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 8, 8))
    pix.clear_with(0)
    return pix.tobytes("png")


HOME = fitz.Rect(300, 400, 360, 460)
AWAY = fitz.Rect(400, 500, 460, 560)


@pytest.fixture
def pictured(tmp_path):
    """Two pages, each with an app image and an accepted OCR line, a text box on the first; all saved."""
    m = new_model()
    m.open_pdf(two_pages(tmp_path))
    for page in (1, 2):
        m.add_image_object(page, HOME, picture())
        ocr(m, page, f"Scan{page}")
    m.add_textbox(1, fitz.Rect(72, 600, 300, 640), "MovedBox")
    m.save_as(str(tmp_path / "base.pdf"))
    yield m
    m.close()


def object_id(model: PDFModel, page: int = 1, at: tuple = (330, 430), kind: str = "image") -> str:
    info = model.get_object_info_at_point(page, fitz.Point(at))
    assert info is not None and info.object_kind == kind
    return info.object_id


OPERATIONS = {
    "add": lambda m: m.add_image_object(1, AWAY, picture()),
    "textbox": lambda m: m.add_textbox(1, fitz.Rect(72, 500, 300, 540), "AddedBox"),
    "delete": lambda m: m.delete_object(DeleteObjectRequest(object_id(m), "image", 1)),
    "delete-both": lambda m: m.delete_objects_atomic(
        [DeleteObjectRequest(object_id(m, page), "image", page) for page in (1, 2)]
    ),
    "move": lambda m: m.move_object(MoveObjectRequest(object_id(m), "image", 1, 1, AWAY)),
    "move-textbox": lambda m: m.move_object(
        MoveObjectRequest(object_id(m, 1, (80, 610), "textbox"), "textbox", 1, 1, fitz.Rect(72, 640, 300, 680))
    ),
    "rotate": lambda m: m.rotate_object(RotateObjectRequest(object_id(m), "image", 1, 90)),
    "resize": lambda m: m.resize_object(ResizeObjectRequest(object_id(m), "image", 1, fitz.Rect(300, 400, 420, 520))),
}
RAISES = {"add", "textbox"}  # they have no refusal to return


def state(model: PDFModel) -> tuple:
    pages = []
    for page in model.doc:
        marks = sorted((a.type[0], tuple(a.rect), a.info.get("content", "")) for a in page.annots())
        pages.append((content(model.doc, page.number), page.get_text(), marks, page.get_pixmap(dpi=60).samples))
    history = model.command_manager
    return (
        pages, model.edit_count, list(model.pending_edits), set(model.fidelity_protected_pages),
        history.undo_count, history.redo_count, dirty(model),
    )  # fmt: skip


def failing_attach(monkeypatch, fails) -> list[int]:
    """``ocr_layer.attach`` raises on the calls ``fails(n)`` names (n from 1)."""
    real, calls = ocr_layer.attach, []

    def attach(doc, page_xref, layer, *, reuse=None):
        calls.append(page_xref)
        if fails(len(calls)):
            raise RuntimeError("no room")
        return real(doc, page_xref, layer, reuse=reuse)

    monkeypatch.setattr(ocr_layer, "attach", attach)
    return calls


@pytest.mark.parametrize("name, which", [*((n, 1) for n in OPERATIONS), ("delete-both", 2)])
def test_an_object_operation_whose_ocr_cannot_go_back_changes_nothing(pictured, monkeypatch, name, which):
    m = pictured
    before = state(m)
    with monkeypatch.context() as patch:
        calls = failing_attach(patch, lambda n: n == which)
        if name in RAISES:
            with pytest.raises(RuntimeError, match="no room"):
                OPERATIONS[name](m)
        else:
            assert OPERATIONS[name](m) is False
            assert m.last_object_op_refusal.reason is ObjectOpRefusal.OPERATION_FAILED
        assert len(calls) > which
    assert state(m) == before
    assert not m.session_damaged
    assert_ocr(m, {1: "Scan1", 2: "Scan2"})
    assert OPERATIONS[name](m) is not False  # and the operation still works afterwards
    assert state(m) != before
    assert_ocr(m, {1: "Scan1", 2: "Scan2"})


@pytest.mark.parametrize("name", list(OPERATIONS))
def test_an_operation_that_cannot_be_taken_back_marks_the_document_damaged(pictured, monkeypatch, name):
    """And it raises: the sentence for a refusal says the document was not changed."""
    m = pictured
    with monkeypatch.context() as patch:
        failing_attach(patch, lambda _n: True)
        with pytest.raises(RuntimeError, match="no room"):
            OPERATIONS[name](m)
    assert m.session_damaged


def test_a_failed_operation_gives_back_only_the_ocr_it_redacted_itself(pictured, monkeypatch):
    """Two rewrites before one record (a batch): the second fails, the first and what it redacted stand."""
    m = pictured
    ocr(m, 1, "SecretScan", OVER_NATIVE)
    rebuild(m, "中文")
    assert hits(m, 1, "SecretScan") == 0
    pending = len(ocr_history._store(m).pending)
    assert pending
    with monkeypatch.context() as patch:
        failing_attach(patch, lambda n: n == 1)
        assert OPERATIONS["delete-both"](m) is False
    assert hits(m, 1, "SecretScan") == 0 and hits(m, 1, "中文") == 1
    assert len(ocr_history._store(m).pending) == pending


def test_the_save_time_clean_up_keeps_the_page_whole(pictured, monkeypatch, tmp_path):
    m = pictured
    assert OPERATIONS["resize"](m)
    assert m.pending_edits
    before = state(m)
    with monkeypatch.context() as patch:
        failing_attach(patch, lambda n: n == 1)
        with pytest.raises(RuntimeError, match="no room"):
            m.apply_pending_redactions()
    assert state(m) == before and not m.session_damaged
    m.save_as(str(tmp_path / "out.pdf"))
    assert_ocr(m, {1: "Scan1", 2: "Scan2"})


# ------------------------------------------------------------------ a rollback and a newer recognition


def test_a_rollback_keeps_the_ocr_accepted_after_the_redaction(tmp_path):
    m = new_model()
    try:
        m.open_pdf(two_pages(tmp_path))
        ocr(m, 1, "OldScan", OVER_NATIVE)
        before = m._capture_doc_snapshot()
        rebuild(m, "中文")  # not recorded yet
        ocr(m, 1, "NewScan", 500.0)
        m.replace_active_document_from_snapshot(before, [1, 2])
        assert hits(m, 1, "iii") == 1
        assert_ocr(m, {1: "NewScan"}, gone=("OldScan",))
    finally:
        m.close()


def test_a_redaction_after_the_new_ocr_is_given_back_to_that_ocr(tmp_path):
    m = new_model()
    try:
        m.open_pdf(two_pages(tmp_path))
        ocr(m, 1, "OldScan", OVER_NATIVE)
        before = m._capture_doc_snapshot()
        rebuild(m, "中文")
        ocr(m, 1, "NewScan", OVER_NATIVE)
        rebuild(m, "中文字", probe="中文")
        assert hits(m, 1, "NewScan") == 0
        m.replace_active_document_from_snapshot(before, [1, 2])
        assert_ocr(m, {1: "NewScan"}, gone=("OldScan",))
    finally:
        m.close()


def test_a_cleared_layer_stays_cleared_through_a_rollback(tmp_path):
    m = new_model()
    try:
        m.open_pdf(two_pages(tmp_path))
        ocr(m, 1, "OldScan", OVER_NATIVE)
        before = m._capture_doc_snapshot()
        rebuild(m, "中文")
        ocr(m, 1, "NewScan", 500.0)
        assert m.clear_ocr_layer(1) is True
        m.replace_active_document_from_snapshot(before, [1, 2])
        assert hits(m, 1, "iii") == 1 and hits(m, 1, "OldScan") == 0 and hits(m, 1, "NewScan") == 0
    finally:
        m.close()
