"""OA-20261225-01 = A: an encrypted file MuPDF's whole write would damage is not written whole, and the user is told."""

from __future__ import annotations

import re
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import fitz  # noqa: E402
import pytest  # noqa: E402
from model import doc_bytes  # noqa: E402
from model.doc_bytes import EncryptedRewriteError, encrypted_rewrite_loss  # noqa: E402
from model.pdf_model import PDFModel  # noqa: E402
from model.write_gate import Applied, Stale  # noqa: E402

XMP = b"<?xpacket begin=''?><x:xmpmeta xmlns:x='adobe:ns:meta/'/><?xpacket end='w'?>"
CORPUS = Path(__file__).resolve().parent.parent / "test_files" / "mozilla-pdf"


def _append(data: bytes, objects: dict[int, bytes], edit: tuple[bytes, bytes] = (b"", b"")) -> bytes:
    """``data`` plus one hand-written revision: nothing in it passes MuPDF's writer."""
    start = int(re.findall(rb"startxref\s+(\d+)", data)[-1])
    trailer = data[data.rindex(b"trailer") + 7: data.rindex(b"startxref")].strip()
    out, table = data + b"\n", b"xref\n"
    for number, body in objects.items():
        table += b"%d 1\n%010d 00000 n \n" % (number, len(out))
        out += b"%d 0 obj\n%s\nendobj\n" % (number, body)
    assert edit[0] in trailer
    trailer = trailer.replace(*edit)
    size = max([int(re.search(rb"/Size (\d+)", trailer)[1]), *(n + 1 for n in objects)])  # type: ignore[index]
    trailer = re.sub(rb"/Size \d+", b"/Size %d/Prev %d" % (size, start), trailer)
    return out + table + b"trailer\n" + trailer + b"\nstartxref\n%d\n%%%%EOF\n" % len(out)


def _encrypted(shape: str) -> bytes:
    doc = fitz.open()
    for text in ("first page", "second page"):
        doc.new_page(width=200, height=200).insert_text((20, 100), text, fontsize=20)
    data = doc.tobytes(encryption=fitz.PDF_ENCRYPT_AES_128, owner_pw="owner", user_pw="")
    doc.close()
    doc = fitz.open("pdf", data)
    catalog, new = doc.pdf_catalog(), doc.xref_length()
    if shape == "content":
        data = _append(data, {}, (b"/StrF/StdCF", b"/StrF/Identity"))
    elif shape == "metadata":
        root = doc.xref_object(catalog, compressed=True)
        assert root.endswith(">>")
        stream = b"<</Type/Metadata/Subtype/XML/Filter/Crypt/Length %d>>\nstream\n%s\nendstream" % (len(XMP), XMP)
        data = _append(data, {catalog: f"{root[:-2]}/Metadata {new} 0 R>>".encode(), new: stream})
    doc.close()
    return data


def _text(data: bytes) -> list[str]:
    with fitz.open("pdf", data) as doc:
        return [page.get_text().strip() for page in doc]


@pytest.fixture(params=["content", "metadata"])
def shape(request):
    return request.param


@pytest.fixture
def opened(shape, tmp_path):
    path = tmp_path / "locked.pdf"
    path.write_bytes(_encrypted(shape))
    model = PDFModel()
    model.open_pdf(str(path))
    yield model, path
    model.close()


def _damaged(data: bytes) -> bool:
    """MuPDF itself, without our guard: does a whole write lose a stream?"""
    stock = fitz.Document.save.__wrapped__
    import io

    doc, sink = fitz.open("pdf", data), io.BytesIO()
    stock(doc, sink, encryption=fitz.PDF_ENCRYPT_KEEP)
    copy = fitz.open("pdf", sink.getvalue())
    return any(
        doc.xref_stream_raw(x) and doc.xref_stream_raw(x) != copy.xref_stream_raw(x)
        for x in range(1, doc.xref_length()) if doc.xref_is_stream(x)
    )


def test_the_detector_agrees_with_what_the_writer_does():
    """When this fails because nothing is damaged any more, MuPDF was fixed and the refusal can go."""
    for shape in ("content", "metadata", "plain"):
        data = _encrypted(shape)
        assert _text(data) == ["first page", "second page"]
        with fitz.open("pdf", data) as doc:
            assert encrypted_rewrite_loss(doc) == (None if shape == "plain" else shape)
        assert _damaged(data) is (shape != "plain")
    with fitz.open() as plain:
        plain.new_page()
        assert encrypted_rewrite_loss(plain) is None


@pytest.mark.needs_fixtures
@pytest.mark.parametrize(("name", "password", "loss"), [
    ("bug1782186", "Hello", "content"), ("issue13748", "", "metadata"), ("xfa_bug1718521_3", "", "metadata"),
    ("xfa_bug1720888", "", "metadata"), ("xfa_bug1739502", "", "metadata"),
    ("ichiji", "", None), ("secHandler", "", None), ("issue2386", "", None),
])
def test_the_files_the_ruling_was_about(name, password, loss):
    path = CORPUS / f"{name}.pdf"
    if not path.exists():
        pytest.skip("corpus file missing")
    with fitz.open(str(path)) as doc:
        if password:
            assert doc.authenticate(password)
        assert encrypted_rewrite_loss(doc) == loss


def test_save_as_is_refused_and_writes_nothing(opened, tmp_path):
    model, path = opened
    before, target = path.read_bytes(), tmp_path / "copy.pdf"
    with pytest.raises(EncryptedRewriteError, match="加密"):
        model.save_as(str(target))
    assert not target.exists() and path.read_bytes() == before
    assert sorted(p.name for p in tmp_path.iterdir()) == ["locked.pdf"]
    assert model.doc[0].get_text().strip() == "first page"


def _streams(doc: fitz.Document) -> list[bytes]:
    return [doc.xref_stream(x) or b"" for x in range(1, doc.xref_length()) if doc.xref_is_stream(x)]


def _highlight(model: PDFModel) -> None:
    model.tools.annotation.add_highlight(1, fitz.Rect(20, 80, 120, 105), (1, 1, 0, 0.5))


def test_saving_back_onto_the_file_appends_and_stays_whole(opened, shape):
    """An append is right on a "metadata" file.  On a "content" file it blanks every stream it writes, so that file takes
    no edit at all."""
    model, path = opened
    before = path.read_bytes()
    if shape == "content":
        with pytest.raises(EncryptedRewriteError, match="只能檢視"):
            _highlight(model)
        with pytest.raises(EncryptedRewriteError, match="只能檢視"):
            model.save_as(str(path))
        assert path.read_bytes() == before
        return
    _highlight(model)
    shown = model.doc[0].get_pixmap().samples
    model.save_as(str(path))
    after = path.read_bytes()
    assert after.startswith(before) and len(after) > len(before)
    with fitz.open("pdf", after) as doc:
        assert len(list(doc[0].annots())) == 1 and doc.get_xml_metadata().encode() == XMP
        assert doc[0].get_pixmap().samples == shown and all(_streams(doc))


def test_the_append_of_a_content_file_is_what_the_refusal_is_for(tmp_path):
    """MuPDF without our guard.  When this fails, the append was fixed."""
    path = tmp_path / "locked.pdf"
    path.write_bytes(_encrypted("content"))
    with fitz.open(str(path)) as doc:
        doc[0].insert_text((20, 40), "added")
        doc[0].clean_contents()
        doc.save(str(path), incremental=True, encryption=fitz.PDF_ENCRYPT_KEEP)
    with fitz.open(str(path)) as doc:
        assert "added" not in doc[0].get_text()


@pytest.mark.parametrize("write", ["add_textbox", "edit_text", "delete_pages", "rotate_pages", "apply_ocr_spans"])
def test_a_view_only_file_refuses_every_write_before_it_starts(tmp_path, write):
    path = tmp_path / "locked.pdf"
    path.write_bytes(_encrypted("content"))
    model = PDFModel()
    try:
        model.open_pdf(str(path))
        streams, edits = _streams(model.doc), model.edit_count
        with pytest.raises(EncryptedRewriteError, match="只能檢視"):
            getattr(model, write)()  # the refusal comes before the arguments are even read
        assert _streams(model.doc) == streams and model.edit_count == edits
        assert not model.session_has_unsaved_changes(model.get_active_session_id())
    finally:
        model.close()


def test_a_view_only_tab_does_not_stop_another_file(tmp_path):
    locked, plain = tmp_path / "locked.pdf", tmp_path / "plain.pdf"
    locked.write_bytes(_encrypted("content"))
    plain.write_bytes(_encrypted("plain"))
    model = PDFModel()
    try:
        first = model.open_pdf(str(locked))
        second = model.open_pdf(str(plain), append=True)
        _highlight(model)
        model.save_as(str(plain))
        model.activate_session(first)
        with pytest.raises(EncryptedRewriteError):
            _highlight(model)
        model.close_session(first)
        assert model.get_active_session_id() == second
    finally:
        model.close()


def test_replacing_saved_ocr_text_is_refused_where_no_save_could_follow(tmp_path):
    """OCR text has no undo, so accepting the change would lock the whole session's work in."""
    path = tmp_path / "locked.pdf"
    path.write_bytes(_encrypted("metadata"))
    model = PDFModel()
    try:
        model.open_pdf(str(path))
        span = SimpleNamespace(bbox=(20, 20, 150, 40), text="scanned", confidence=1.0)
        assert model.apply_ocr_spans(1, [span]) == 1
        for change in (
            lambda: model.clear_ocr_layer(1), lambda: model.apply_ocr_spans(1, [span]),
            lambda: model.rewrite_ocr_text(model.ocr_text_at(1, fitz.Point(40, 30)), "other"),
        ):
            with pytest.raises(EncryptedRewriteError):
                change()
        assert not model.edits_need_a_refused_write()
        model.save_as(str(path))  # what was recognised can still be saved
    finally:
        model.close()
    with fitz.open(str(path)) as doc:
        assert "scanned" in doc[0].get_text() and doc.get_xml_metadata().encode() == XMP


def test_a_refused_ocr_page_does_not_hold_back_the_next_one(tmp_path):
    path = tmp_path / "locked.pdf"
    path.write_bytes(_encrypted("metadata"))
    model, refused = PDFModel(), []
    model.on_ocr_refused = refused.append
    try:
        model.open_pdf(str(path))
        spans = [SimpleNamespace(bbox=(20, 20, 150, 40), text="scanned", confidence=1.0)]
        assert isinstance(model.submit_ocr_page(1, spans), Applied)
        assert isinstance(model.submit_ocr_page(1, spans), Stale)
        assert isinstance(model.submit_ocr_page(2, spans), Applied)
        assert model.pending_ocr_count == 0 and refused == [1]
        assert "scanned" in model.doc[1].get_text()
    finally:
        model.close()


def test_the_window_names_every_refused_ocr_page_in_one_message(monkeypatch):
    import controller.ocr_coordinator as module

    shown: list[str] = []
    later: list = []
    monkeypatch.setattr(module, "show_error", lambda _parent, text, *_a: shown.append(text))
    coordinator = module.OcrCoordinator(SimpleNamespace(view=None, model=SimpleNamespace()))
    coordinator._later = later.append
    coordinator.attach_model_hook()
    for page in (3, 1):
        coordinator._c.model.on_ocr_refused(page)
    assert shown == [] and len(later) == 1
    later[0]()
    assert len(shown) == 1 and "第 1、3 頁" in shown[0]


def test_a_file_with_an_unreadable_signature_state_is_warned_about_at_the_first_edit(tmp_path, monkeypatch):
    """Such a file is always saved whole, so on this shape no edit at all can be saved (3 of the 4 corpus files)."""
    import model.pdf_model as module

    path = tmp_path / "locked.pdf"
    path.write_bytes(_encrypted("metadata"))
    model = PDFModel()
    try:
        model.open_pdf(str(path))

        def unknown(_doc, *, require_known=False):
            if require_known:
                raise module.SignatureStateUnknown("unreadable")
            return True

        monkeypatch.setattr(module, "document_has_a_signed_signature", unknown)
        assert not model.edits_need_a_refused_write()
        _highlight(model)
        dirty = model.session_has_unsaved_changes(model.get_active_session_id())
        assert model.edits_need_a_refused_write() is dirty
        model.command_manager.has_pending_changes = lambda: True
        assert model.edits_need_a_refused_write()
        with pytest.raises(EncryptedRewriteError):
            model.save_as(str(path))
    finally:
        model.close()


def test_a_refused_save_leaves_the_pending_cleaning_alone(tmp_path):
    path = tmp_path / "locked.pdf"
    path.write_bytes(_encrypted("metadata"))
    model = PDFModel()
    try:
        model.open_pdf(str(path))
        model.note_saved_content_replaced()
        monkey = []
        model.apply_pending_redactions = lambda: monkey.append(1)
        assert model.edits_need_a_refused_write()
        with pytest.raises(EncryptedRewriteError):
            model.save_as(str(path))
        assert monkey == []
    finally:
        model.close()


def test_the_window_warns_once_when_an_edit_can_no_longer_be_saved(monkeypatch):
    import controller.pdf_controller as module

    shown: list[str] = []
    monkeypatch.setattr(module, "show_error", lambda _parent, text, *_a: shown.append(text))
    model = SimpleNamespace(edits_need_a_refused_write=lambda: True, get_active_session_id=lambda: "s")
    host = SimpleNamespace(_is_lost=lambda: False, model=model, view=None, _unsavable_warned=set())
    for _ in range(3):
        module.PDFController._warn_of_an_unsavable_edit(host)
    assert shown == [doc_bytes.UNSAVABLE_EDIT_MESSAGE]


def test_an_edit_that_needs_a_whole_write_cannot_destroy_the_original(opened):
    model, path = opened
    before = path.read_bytes()
    model.secure_save_required = True  # what a page delete leaves behind
    with pytest.raises(EncryptedRewriteError):
        model.save_as(str(path))
    assert path.read_bytes() == before
    assert model.doc[0].get_text().strip() == "first page"


@pytest.mark.parametrize("route", ["print", "print_file", "optimize", "detach"])
def test_print_optimize_and_detach_are_refused(opened, tmp_path, route):
    model, _path = opened
    target = tmp_path / "out.pdf"
    calls = {
        "print": model.capture_print_snapshot_bytes,
        "print_file": lambda: model.tools.build_print_snapshot(target),
        "optimize": lambda: model.capture_optimize_source(model.get_active_session_id()),
        "detach": model.capture_session_transfer_bytes,
    }
    with pytest.raises(EncryptedRewriteError):
        calls[route]()
    assert not target.exists()


def test_a_snapshot_with_damaged_pages_is_refused_and_one_with_whole_pages_is_not(opened, shape):
    """The undo snapshot and the render / search copy: blank pages must not come back as the document."""
    model, _path = opened
    for capture in (model._capture_doc_snapshot, model.capture_worker_snapshot_bytes):
        if shape == "content":
            with pytest.raises(EncryptedRewriteError):
                capture()
        else:
            assert _text(capture()) == ["first page", "second page"]


def test_an_ordinary_encrypted_file_is_saved_as_before(tmp_path):
    path, target = tmp_path / "plain.pdf", tmp_path / "copy.pdf"
    path.write_bytes(_encrypted("plain"))
    model = PDFModel()
    try:
        model.open_pdf(str(path))
        assert model.capture_print_snapshot_bytes()
        model.save_as(str(target))
    finally:
        model.close()
    assert _text(target.read_bytes()) == ["first page", "second page"]
    with fitz.open(str(target)) as doc:
        assert doc_bytes.source_is_encrypted(doc)


def test_the_window_says_why_once_and_without_the_generic_prefix(monkeypatch):
    import controller.pdf_controller as module

    shown: list[str] = []
    monkeypatch.setattr(module, "show_error", lambda _parent, text, *_a: shown.append(text))
    refusal = EncryptedRewriteError(doc_bytes.ENCRYPTED_REWRITE_MESSAGE)

    def delete_pages(pages):
        raise refusal

    host = SimpleNamespace(
        _LOST_SESSION_SLOTS=(), _READ_ONLY_SLOTS=(), _is_lost=lambda: False, model=SimpleNamespace(), view=None,
    )
    assert module.PDFController._live_only(host, delete_pages)([1]) is None
    assert shown == [doc_bytes.ENCRYPTED_REWRITE_MESSAGE]
    assert module.PDFController._save_failure_text("另存失敗", refusal) == doc_bytes.ENCRYPTED_REWRITE_MESSAGE
