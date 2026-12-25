"""A4: what Undo / Redo writes back keeps the generation number the references to it name.

A full save frees the objects an operation replaced.  Undo puts them back at their old numbers; the page names them as
``4 1 R``.  MuPDF finds an object by its number alone, so the window looks right with any generation; qpdf and pypdf
find nothing there and the text is gone for every other program.  So each saved file is checked as a whole (no
reference may name another generation than the file has there) and read with pikepdf and pypdf."""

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

from model import page_snapshot  # noqa: E402
from model.edit_commands import EditTextCommand, EditTextResult  # noqa: E402
from model.page_snapshot import capture_page_graph, restore_page_graph  # noqa: E402
from model.pdf_model import PDFModel  # noqa: E402
from test_scripts.test_ocr_history import BODY, add_textbox, assert_ocr, ocr  # noqa: E402
from test_scripts.test_ocr_history_edges import layer_writes_are_gated, new_model  # noqa: E402, F401
from test_scripts.test_ocr_object_values import (  # noqa: E402
    NATIVE,
    SHAPES,
    others_read,
    pdf_bytes,
    picture_pixel,
    raw_file,
    stream,
)
from utils.pdf_object_source import xref_object_exact  # noqa: E402

_REF = re.compile(r"(?<!\d)(\d+)\s+(\d+)\s+R(?![A-Za-z0-9])")


def generation(doc: fitz.Document, xref: int) -> int | None:
    """What the cross-reference table says; ``None`` for a free or missing entry."""
    if not 0 < xref < doc.xref_length():
        return None
    entry = fitz.mupdf.ll_pdf_get_xref_entry_no_change(fitz._as_pdf_document(doc).m_internal, xref)
    if entry is None or str(entry.type) not in ("n", "o"):
        return None
    return int(entry.gen) if str(entry.type) == "n" else 0  # in an object stream the field is an index


def wrong_references(doc: fitz.Document) -> set[tuple[int, int, int | None]]:
    """Every reference reachable from the trailer that names another generation than the object has."""
    wrong, seen, todo = set(), set(), [-1]
    while todo:
        for number, gen in _REF.findall(xref_object_exact(doc, todo.pop())):
            xref, have = int(number), generation(doc, int(number))
            if have != int(gen):
                wrong.add((xref, int(gen), have))
            if have is not None and xref not in seen:
                seen.add(xref)
                todo.append(xref)
    return wrong


def native_content(path: Path, password: str = "") -> list[bytes]:
    """The page's own decoded content streams as qpdf finds them; a missing one is a failure, not an empty one."""
    with pikepdf.open(str(path), password=password) as pdf:
        contents = pdf.pages[0].obj.Contents
        parts = list(contents) if isinstance(contents, pikepdf.Array) else [contents]
        assert all(isinstance(part, pikepdf.Stream) for part in parts), parts
        return [b" ".join(part.read_bytes().split()) for part in parts if "/AMAMOCR" not in part.stream_dict]


def rebuild_command(m: PDFModel) -> EditTextCommand:
    """The consented rebuild as the window records it: page graphs before and after."""
    m.ensure_page_index_built(1)
    block = next(b for b in m.block_manager.get_blocks(0) if "iii" in (b.text or ""))
    cmd = EditTextCommand(
        model=m,
        page_num=1,
        rect=fitz.Rect(block.layout_rect),
        new_text="\u4e2d\u6587",
        font="helv",
        size=12.0,
        color=(0.0, 0.0, 0.0),
        original_text=block.text,
        vertical_shift_left=True,
        page_snapshot_bytes=m._capture_page_snapshot(0),
        old_block_id=None,
        old_block_text=block.text,
        confirm_fallback=lambda _chain: True,
        allow_rebuild=True,
    )
    m.command_manager.execute(cmd)
    assert cmd.result is EditTextResult.SUCCESS
    return cmd


def reopened(m: PDFModel, path: Path) -> None:
    m.save_as(str(path))
    assert m.close_session(m.get_active_session_id())
    m.open_pdf(str(path))


def ocr_twice(m: PDFModel, _path: Path) -> int:
    ocr(m, 1, "OldScan")
    ocr(m, 1, "FirstScan")
    add_textbox(m, "AddedBox")
    return 1


def ocr_saved_and_again(m: PDFModel, path: Path) -> int:
    ocr(m, 1, "OldScan")
    reopened(m, path)
    ocr(m, 1, "FirstScan")
    add_textbox(m, "AddedBox")
    return 1


def rebuilt(m: PDFModel, _path: Path) -> int:
    rebuild_command(m)
    add_textbox(m, "AddedBox")
    return 2


def rebuilt_with_ocr(m: PDFModel, path: Path) -> int:
    ocr(m, 1, "FirstScan")
    return rebuilt(m, path)


def textbox(m: PDFModel, _path: Path) -> int:
    add_textbox(m, "AddedBox")
    return 1


FLOWS = {f.__name__: f for f in (ocr_twice, ocr_saved_and_again, rebuilt, rebuilt_with_ocr, textbox)}


def walk(m: PDFModel, steps: int, check) -> None:
    """Save after every step: undo all, redo all, undo all.  Each save frees what the state does not use."""
    check("done")
    for direction in ("undo", "redo", "undo"):
        for number in range(steps):
            assert getattr(m.command_manager, direction)() is True, (direction, number, m.last_commit_outcome)
            assert wrong_references(m.doc) == set(), (direction, number)
            check(f"{direction} {number + 1}/{steps}")


@pytest.mark.parametrize("target", ["same", "other"])
@pytest.mark.parametrize("flow", list(FLOWS))
@pytest.mark.parametrize("shape", list(SHAPES))
def test_undo_and_redo_after_a_save_keep_the_page_for_other_readers(tmp_path, shape, flow, target):
    path = tmp_path / "gen.pdf"
    path.write_bytes(pdf_bytes(shape))
    m = new_model()
    m.open_pdf(str(path))
    try:
        steps = FLOWS[flow](m, path)
        names = iter(range(100))

        def check(where: str) -> None:
            out = path if target == "same" else tmp_path / f"out{next(names)}.pdf"
            m.save_as(str(out))
            with fitz.open(str(out)) as saved:
                assert wrong_references(saved) == set(), where
            for text in others_read(out):
                assert NATIVE in text, where
            with pypdf.PdfReader(str(out)) as reader:
                assert ("AddedBox" in reader.pages[0].extract_text()) == (where == "done" or where == f"redo {steps}/{steps}")
            if shape != "empty-name":  # MuPDF's writer loses that name at a save, with or without OCR
                assert picture_pixel(m.doc[0]) == (0, 0, 0), where

        walk(m, steps, check)
        if "ocr" in flow:
            assert_ocr(m, {1: "FirstScan"}, gone=("OldScan",))
    finally:
        m.close()


@pytest.mark.needs_fixtures
@pytest.mark.parametrize("flow", ["ocr_twice", "ocr_saved_and_again", "textbox"])
@pytest.mark.parametrize("name", ["issue1466", "issue16464"])
def test_the_reviews_files(tmp_path, name, flow):
    """``issue1466``: plain; ``issue16464``: RC4, so a wrong generation would also give a wrong key."""
    source = REPO_ROOT / "test_files" / "mozilla-pdf" / f"{name}.pdf"
    if not source.is_file():
        pytest.skip("corpus file not here")
    path = tmp_path / "copy.pdf"
    path.write_bytes(source.read_bytes())
    with fitz.open(str(source)) as doc:
        known = wrong_references(doc)
        look = doc[0].get_pixmap().samples
    own = native_content(source)
    assert own and all(own)
    m = new_model()
    m.open_pdf(str(path))
    try:
        steps = FLOWS[flow](m, path)

        def check(where: str) -> None:
            m.save_as(str(path))
            with fitz.open(str(path)) as saved:
                assert wrong_references(saved) <= known, where
            content = native_content(path)  # also that qpdf finds every stream; a text box merges and rewrites them
            if where == "undo":
                assert content == own, where
                with fitz.open(str(path)) as saved:
                    assert saved[0].get_pixmap().samples == look, where
            with pypdf.PdfReader(str(path)) as reader:
                if reader.is_encrypted:
                    reader.decrypt("")
                got = reader.pages[0].extract_text()
            with pypdf.PdfReader(str(source)) as reader:
                if reader.is_encrypted:
                    reader.decrypt("")
                for line in reader.pages[0].extract_text().splitlines():
                    assert line in got, where

        check("done")
        for direction in ("undo", "redo", "undo"):
            for _ in range(steps):
                assert getattr(m.command_manager, direction)() is True, m.last_commit_outcome
                check(direction)
    finally:
        m.close()


# ------------------------------------------------------------------ the restore itself


@pytest.fixture
def doc():
    with fitz.open("pdf", pdf_bytes("array-object")) as opened:
        yield opened


OWN = {4: 1, 5: 1, 6: 1, 7: 2, 8: 1}  # number -> generation of what page 1 reaches


def test_an_object_in_use_keeps_its_generation_when_it_is_written_back(doc):
    """``update_object`` alone sets it to 0, also on an object that was never freed."""
    snap = capture_page_graph(doc, 0, xref_epoch=1)
    for xref in (6, 7):
        doc.xref_set_key(xref, "Changed", "1")
    data = doc.tobytes()  # reopened: the next write is the first one of this handle
    with fitz.open("pdf", data) as again:
        restore_page_graph(again, 0, snap, xref_epoch=1)
        assert {x: generation(again, x) for x in OWN} == OWN
        assert "Changed" not in xref_object_exact(again, 6) + xref_object_exact(again, 7)
        assert wrong_references(again) == set()


def test_equal_text_at_another_generation_is_put_right(doc):
    snap = capture_page_graph(doc, 0, xref_epoch=1)
    text = xref_object_exact(doc, 7)
    doc.update_object(7, text)
    assert generation(doc, 7) == 0
    restore_page_graph(doc, 0, snap, xref_epoch=1)
    assert {x: generation(doc, x) for x in OWN} == OWN


def test_a_failed_restore_puts_the_generations_back(doc, monkeypatch):
    snap = capture_page_graph(doc, 0, xref_epoch=1)
    for xref in (6, 7):
        doc.update_object(xref, xref_object_exact(doc, xref).replace("<<", "<< /Changed 1", 1))
    before = {x: (generation(doc, x), xref_object_exact(doc, x)) for x in OWN}
    real, seen = page_snapshot._write_record, []

    def failing(target, xref, *args, **kwargs):
        seen.append(xref)
        real(target, xref, *args, **kwargs)
        if len(seen) == 2:
            raise RuntimeError("boom")

    monkeypatch.setattr(page_snapshot, "_write_record", failing)
    with pytest.raises(RuntimeError, match="page put back"):
        restore_page_graph(doc, 0, snap, xref_epoch=1)
    assert len(seen) > 2
    assert {x: (generation(doc, x), xref_object_exact(doc, x)) for x in OWN} == before


def test_the_append_onto_a_signed_file_keeps_the_generation(tmp_path):
    """The appended revision holds the changed objects; the references in the signed part still name ``7 2 R``."""
    from model.signed_append_save import try_append_state_onto_source

    source, stage = tmp_path / "signed.pdf", tmp_path / "stage.pdf"
    signature = b"<< /Type /Sig /Filter /Adobe.PPKLite /SubFilter /adbe.pkcs7.detached /ByteRange [0 0 0 0] /Contents <00> >>"
    source.write_bytes(
        raw_file(
            [
                (0, b"<< /Type /Catalog /Pages 2 0 R /AcroForm << /Fields [8 0 R] /SigFlags 3 >> >>"),
                (0, b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>"),
                (0, b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Contents 4 1 R /Resources 6 1 R /Annots [8 0 R] >>"),
                (1, stream(BODY)),
                (0, signature),
                (1, b"<< /Font << /F1 7 2 R >> >>"),
                (2, b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>"),
                (0, b"<< /FT /Sig /T (S1) /V 5 0 R /Type /Annot /Subtype /Widget /Rect [0 0 0 0] /P 3 0 R /F 132 >>"),
            ]
        )
    )
    with fitz.open(str(source)) as state:
        assert wrong_references(state) == set()
        for xref in (6, 7):
            state.xref_set_key(xref, "Changed", "1")
        state.update_stream(4, BODY + b" ")
        assert try_append_state_onto_source(state, str(source), str(stage)) is None
    assert stage.read_bytes().startswith(source.read_bytes())
    with fitz.open(str(stage)) as saved:
        assert "Changed" in xref_object_exact(saved, 7)
        assert wrong_references(saved) == set()
    assert all(NATIVE in text for text in others_read(stage))
