"""A4: the page's own ``/Contents`` and ``/Resources`` pass through the OCR layer as PDF objects, not as text.

A reference keeps its generation number (``4 1 R``: an incremental update that used a free number again) and a resource
keeps a name that text cannot carry (the empty name).  MuPDF finds an object by its number alone, so on the screen a
wrong generation looks right; other readers find nothing there.  So the saved files are read with pypdf and pikepdf."""

from __future__ import annotations

import re
import sys
from pathlib import Path

import fitz
import pikepdf
import pypdf
import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from model import ocr_history, ocr_layer  # noqa: E402
from model.pdf_model import PDFModel  # noqa: E402
from model.pdf_optimizer import PdfOptimizeOptions, apply_optimize_options  # noqa: E402
from test_scripts.test_ocr_history import (  # noqa: E402
    BODY,
    TIERS,
    add_textbox,
    assert_ocr,
    edit,
    hits,
    ocr,
    snapshot_edit,
)
from test_scripts.test_ocr_history_edges import layer_writes_are_gated, new_model, rebuild, recorded  # noqa: E402, F401
from test_scripts.test_vector_history_candidate import _delete, _open, _raw_pdf  # noqa: E402
from utils.pdf_object_source import xref_object_exact  # noqa: E402

NATIVE = "Downstream line stays"
SHAPES = {
    # page 1's keys; 4 = the text, 5 = an array [4], 6 = resources, 7 = the font, 8 = the picture, 9 = a font table
    "stream": "/Contents 4 1 R /Resources << /Font << /F1 7 2 R >> /XObject << /Im 8 1 R >> >>",
    "array": "/Contents [4 1 R] /Resources << /Font 9 1 R /XObject << /Im 8 1 R >> >>",
    "array-object": "/Contents 5 1 R /Resources 6 1 R",
    "inherited": "/Contents 4 1 R",
    "empty-name": "/Contents 4 1 R /Resources << /Font << /F1 7 2 R >> /XObject << / 8 1 R >> >>",
}


def raw_file(objects: list[tuple[int, bytes]]) -> bytes:
    """A PDF of ``(generation, body)`` per object number from 1 on, with a plain cross-reference table."""
    out, offsets = bytearray(b"%PDF-1.7\n"), []
    for number, (generation, body) in enumerate(objects, 1):
        offsets.append((len(out), generation))
        out += b"%d %d obj\n" % (number, generation) + body + b"\nendobj\n"
    start = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    out += b"".join(b"%010d %05d n \n" % entry for entry in offsets)
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objects) + 1, start)
    return bytes(out)


def stream(data: bytes, keys: bytes = b"") -> bytes:
    return b"<< /Length %d %s >>\nstream\n" % (len(data), keys) + data + b"\nendstream"


def pdf_bytes(shape: str) -> bytes:
    """One text page with a black picture; every object of the page has a generation that is not 0."""
    name = b"/" if shape == "empty-name" else b"/Im"
    body = BODY + b"\nq 60 0 0 60 300 382 cm " + name + b" Do Q\n"
    inherited = b" /Resources 6 1 R" if shape == "inherited" else b""
    image = b"/Type /XObject /Subtype /Image /Width 1 /Height 1 /ColorSpace /DeviceGray /BitsPerComponent 8"
    return raw_file(
        [
            (0, b"<< /Type /Catalog /Pages 2 0 R >>"),
            (0, b"<< /Type /Pages /Kids [3 0 R] /Count 1" + inherited + b" >>"),
            (0, b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] " + SHAPES[shape].encode() + b" >>"),
            (1, stream(body)),
            (1, b"[4 1 R]"),
            (1, b"<< /Font << /F1 7 2 R >> /XObject << /Im 8 1 R >> >>"),
            (2, b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>"),
            (1, stream(b"\0", image)),
            (1, b"<< /F1 7 2 R >>"),
        ]
    )


def picture_pixel(page: fitz.Page) -> tuple:
    return page.get_pixmap().pixel(330, 430)


@pytest.fixture(params=list(SHAPES))
def shape(request):
    return request.param


@pytest.fixture
def m(shape, tmp_path):
    path = tmp_path / "gen.pdf"
    path.write_bytes(pdf_bytes(shape))
    model = new_model()
    model.open_pdf(str(path))
    yield model
    model.close()


def others_read(path: Path) -> list[str]:
    """What pypdf extracts, and the decoded content qpdf reaches from the page, Forms included."""
    with pypdf.PdfReader(str(path)) as reader:
        texts = [reader.pages[0].extract_text()]
    with pikepdf.open(str(path)) as pdf:
        page = pdf.pages[0]
        contents = page.obj.Contents
        parts = list(contents) if isinstance(contents, pikepdf.Array) else [contents]
        assert all(isinstance(part, pikepdf.Stream) for part in parts), parts
        fonts = page.resources.Font
        assert all(font.Type == "/Font" for font in fonts.values())
        texts.append(b"\n".join(part.read_bytes() for part in parts).decode("latin-1"))
    return texts


def ocr_twice(m: PDFModel) -> None:
    ocr(m, 1, "OldScan")
    ocr(m, 1, "FirstScan")


def edit_after(tier: str):
    def run(m: PDFModel) -> None:
        ocr(m, 1, "FirstScan")
        assert edit(m, TIERS[tier][0]).outcome.tier is TIERS[tier][1]

    return run


def edit_before(tier: str):
    def run(m: PDFModel) -> None:
        assert edit(m, TIERS[tier][0]).outcome.tier is TIERS[tier][1]
        ocr(m, 1, "FirstScan")

    return run


def box_after(m: PDFModel) -> None:
    ocr(m, 1, "FirstScan")
    add_textbox(m, "AddedBox")


def highlight_after(m: PDFModel) -> None:
    ocr(m, 1, "FirstScan")
    snapshot_edit(m)


def rebuild_after(m: PDFModel) -> None:
    ocr(m, 1, "FirstScan")
    recorded(m, "rebuild", [1], lambda: rebuild(m, "\u4e2d\u6587").name == "SUCCESS")


STEPS = {
    "tier0-after": edit_after("tier0"),
    "tier1-after": edit_after("tier1"),
    "tier0-before": edit_before("tier0"),
    "tier1-before": edit_before("tier1"),
    "textbox": box_after,
    "highlight": highlight_after,
    "rebuild": rebuild_after,
}


def check_saved(m: PDFModel, path: Path, *, ocr_text: str | None = "FirstScan") -> None:
    """Save, then the native text is there for every reader, and the page still finds each object it names."""
    m.save_as(str(path))
    for text in others_read(path):
        assert NATIVE in text
    with fitz.open(str(path)) as saved:
        assert NATIVE in saved[0].get_text()
        if ocr_text is not None:
            assert ocr_text in saved[0].get_text()


def test_the_test_files_are_readable_by_the_other_readers(shape, tmp_path):
    path = tmp_path / "plain.pdf"
    path.write_bytes(pdf_bytes(shape))
    for text in others_read(path):
        assert NATIVE in text
    with fitz.open(str(path)) as doc:
        assert picture_pixel(doc[0]) == (0, 0, 0)


@pytest.mark.parametrize("name", ["once", "twice"])
def test_a_recognition_keeps_the_page_for_other_readers(m, tmp_path, name):
    ocr_twice(m) if name == "twice" else ocr(m, 1, "FirstScan")
    assert picture_pixel(m.doc[0]) == (0, 0, 0)
    check_saved(m, tmp_path / "out.pdf")


def test_clearing_gives_back_the_exact_page(m, tmp_path):
    before = xref_object_exact(m.doc, m.doc.page_xref(0))
    ocr_twice(m)
    assert ocr_layer.base_page_text(m.doc, m.doc.page_xref(0)) == before
    assert m.clear_ocr_layer(1) is True
    assert xref_object_exact(m.doc, m.doc.page_xref(0)) == before
    assert picture_pixel(m.doc[0]) == (0, 0, 0)
    check_saved(m, tmp_path / "out.pdf", ocr_text=None)


@pytest.mark.parametrize("ends", ["done", "undone", "redone"])
@pytest.mark.parametrize("step", list(STEPS))
def test_an_edit_its_undo_and_redo_keep_the_page_for_other_readers(m, shape, tmp_path, step, ends):
    STEPS[step](m)
    if ends != "done":
        assert m.command_manager.undo() is True, m.last_commit_outcome
    if ends == "redone":
        assert m.command_manager.redo() is True, m.last_commit_outcome
    assert_ocr(m, {1: "FirstScan"})
    if not (shape == "empty-name" and step in ("highlight", "rebuild") and ends != "done"):
        # that one goes through whole-document bytes, and MuPDF's compact writer loses the empty name, OCR or not
        assert picture_pixel(m.doc[0]) == (0, 0, 0)
    check_saved(m, tmp_path / "out.pdf")


def test_the_optimizers_copy_keeps_the_page(m, tmp_path):
    ocr(m, 1, "FirstScan")
    copy = fitz.open("pdf", m.doc.tobytes(pretty=True))
    apply_optimize_options(m, copy, PdfOptimizeOptions(content_cleanup=True, optimize_images=False))
    copy.save(str(tmp_path / "out.pdf"))
    copy.close()
    for text in others_read(tmp_path / "out.pdf"):
        assert "Downstream" in text


# ------------------------------------------------------------------ a vector delete


def generation_one(data: bytes, *, but: tuple[int, ...] = ()) -> bytes:
    """The same file, every object except ``but`` with generation 1 (as long as before, so the offsets stand)."""

    def named(match: re.Match) -> bytes:
        return match[0] if int(match[1]) in but else match[1] + b" 1 " + match[2]

    head, table = data[: data.rindex(b"\nxref\n")], data[data.rindex(b"\nxref\n") :]
    numbers = iter(range(1, 1_000_000))
    table = re.sub(rb"(\d{10}) 00000 n", lambda m: m[1] + (b" 00000 n" if next(numbers) in but else b" 00001 n"), table)
    return re.sub(rb"\b(\d+) 0 (obj|R)\b", named, head) + re.sub(rb"\b(\d+) 0 (R)\b", named, table)


@pytest.mark.parametrize("ends", ["done", "undone", "redone", "cleared"])
def test_a_vector_delete_settles_on_the_real_objects(tmp_path, ends):
    # 5 and 8 are the streams' indirect /Length: with a generation there the engine refuses the delete, OCR or not
    model, _path = _open(tmp_path, generation_one(_raw_pdf(), but=(5, 8)))
    try:
        ocr(model, 1, "FirstScan", 40.0)
        ocr(model, 2, "OtherScan", 40.0)
        _delete(model)
        if ends in ("undone", "redone"):
            assert model.command_manager.undo() is True, model.last_object_op_refusal
        if ends == "redone":
            assert model.command_manager.redo() is True, model.last_object_op_refusal
        if ends == "cleared":
            assert model.clear_ocr_layer(1) is True and model.clear_ocr_layer(2) is True
        shown = [
            b"\n".join(model.doc.xref_stream(x) for x in page.get_contents() if "/AMAMOCR" not in model.doc.xref_object(x))
            for page in model.doc
        ]
        out = tmp_path / "out.pdf"
        model.save_as(str(out))
        with pikepdf.open(str(out)) as pdf:
            for page, own in zip(pdf.pages, shown, strict=True):
                contents = page.obj.Contents
                parts = list(contents) if isinstance(contents, pikepdf.Array) else [contents]
                assert all(isinstance(part, pikepdf.Stream) for part in parts), parts
                assert own.strip() and own.split() == b"\n".join(
                    part.read_bytes() for part in parts if "/AMAMOCR" not in part.stream_dict
                ).split()
    finally:
        model.close()


# ------------------------------------------------------------------ the layer's own objects, and what is shared


def test_a_form_another_program_numbered_again_is_found_and_reused(tmp_path):
    """The layer's own Form gets a generation too when another program writes it over a freed number."""
    path = tmp_path / "gen.pdf"
    path.write_bytes(pdf_bytes("stream"))
    first = new_model()
    first.open_pdf(str(path))
    ocr(first, 1, "FirstScan")
    plain = tmp_path / "plain.pdf"
    first.save_as(str(tmp_path / "ours.pdf"))
    first.close()
    with pikepdf.open(str(tmp_path / "ours.pdf")) as pdf:  # no object streams, generation 0 everywhere
        pdf.save(str(plain), object_stream_mode=pikepdf.ObjectStreamMode.disable, stream_decode_level=pikepdf.StreamDecodeLevel.generalized, compress_streams=False)  # fmt: skip
    plain.write_bytes(generation_one(plain.read_bytes()))
    model = new_model()
    try:
        model.open_pdf(str(plain))
        assert ocr_history.page_layer(model, 0) is not None
        add_textbox(model, "AddedBox")
        out = tmp_path / "out.pdf"
        model.save_as(str(out))
        with pikepdf.open(str(out)) as pdf:
            forms = [x for x in pdf.pages[0].resources.XObject.values() if "/AMAMOCR" in x.stream_dict]
            assert len(forms) == 1
        assert all(NATIVE in text for text in others_read(out))
        with pypdf.PdfReader(str(out)) as reader:
            assert "FirstScan" in reader.pages[0].extract_text()
    finally:
        model.close()


def test_the_stored_base_and_the_page_do_not_share_an_object(tmp_path):
    """A write into the page's own array or tables after the layer came off must not change what CALL keeps."""
    mu = fitz.mupdf
    with fitz.open("pdf", pdf_bytes("array")) as doc:
        ocr_doc = new_model()
        path = tmp_path / "gen.pdf"
        path.write_bytes(pdf_bytes("array"))
        ocr_doc.open_pdf(str(path))
        ocr(ocr_doc, 1, "FirstScan")
        layer = ocr_layer.read(ocr_doc.doc, ocr_doc.doc.page_xref(0))
        ocr_doc.close()
        xref = doc.page_xref(0)
        call = ocr_layer.attach(doc, xref, layer).call_xref
        kept = xref_object_exact(doc, call)
        private = doc.xref_get_key(xref, "Resources")
        ocr_layer.detach(doc, xref)
        page = mu.pdf_load_object(fitz._as_pdf_document(doc), xref)
        mu.pdf_array_push(mu.pdf_dict_gets(page, "Contents"), mu.pdf_new_int(7))
        fonts = mu.pdf_dict_gets(mu.pdf_dict_gets(page, "Resources"), "XObject")
        mu.pdf_dict_puts(fonts, "Added", mu.pdf_new_int(7))
        assert "/Added" in xref_object_exact(doc, xref)
        assert xref_object_exact(doc, call) == kept
        assert "/Added" not in xref_object_exact(doc, int(private[1].split()[0]))


@pytest.mark.needs_fixtures
@pytest.mark.parametrize("name", ["bug1393476", "issue13610"])
def test_the_reviews_files(tmp_path, name):
    source = REPO_ROOT / "test_files" / "mozilla-pdf" / f"{name}.pdf"
    if not source.is_file():
        pytest.skip("corpus file not here")
    path = tmp_path / "copy.pdf"
    path.write_bytes(source.read_bytes())
    model = new_model()
    try:
        model.open_pdf(str(path))
        look = model.doc[0].get_pixmap().samples
        ocr_twice(model)
        assert hits(model, 1, "FirstScan") == 1
        assert model.doc[0].get_pixmap().samples == look
        assert model.clear_ocr_layer(1) is True
        assert model.doc[0].get_pixmap().samples == look
        ocr_twice(model)
        model.save_as(str(tmp_path / "out.pdf"))  # MuPDF's writer loses an empty name here, OCR or not: no pixels below
        with pikepdf.open(str(source)) as before, pikepdf.open(str(tmp_path / "out.pdf")) as after:

            def drawn(pdf) -> bytes:
                contents = pdf.pages[0].obj.Contents
                parts = list(contents) if isinstance(contents, pikepdf.Array) else [contents]
                return b"\n".join(p.read_bytes() for p in parts if "/AMAMOCR" not in p.stream_dict)

            assert drawn(before).split() == drawn(after).split() != []
    finally:
        model.close()
