"""A4: OCR files another program wrote to after us.  A page that was cropped keeps its managed layer, in its place on the
paper; a layer that was rewritten is ordinary content, never taken off, never lost.  Real PDFs, the real model."""

from __future__ import annotations

import dataclasses
import sys
from pathlib import Path

import fitz
import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from model import ocr_history, ocr_layer  # noqa: E402
from model.edit_commands import EditTextCommand  # noqa: E402
from model.geometry import unrotated_to_visual_rect  # noqa: E402
from model.object_requests import DeleteObjectRequest  # noqa: E402
from model.pdf_model import PDFModel  # noqa: E402
from model.pdf_optimizer import PdfOptimizeOptions, apply_optimize_options  # noqa: E402
from model.text_block_parsing import is_ocr_block  # noqa: E402
from model.text_commit.transforms import page_visual_frame  # noqa: E402
from test_scripts.test_ocr_history import TIERS, add_textbox, assert_ocr, hits, ocr, span, two_pages  # noqa: E402
from test_scripts.test_ocr_history_edges import (  # noqa: E402, F401
    OVER_NATIVE,
    dirty,
    layer_writes_are_gated,
    new_model,
    rebuild,
    recorded,
)
from test_scripts.test_ocr_history_faults import HOME, content, picture, streams  # noqa: E402
from test_scripts.test_table_objects import _make_pdf  # noqa: E402
from test_scripts.test_vector_history_candidate import _delete, _open  # noqa: E402
from utils.pdf_object_source import xref_object_exact  # noqa: E402

LINE = "ScannedLine"
RED = b"q 1 0 0 rg 400 200 50 50 re f Q\n"


def user_rect(page: fitz.Page, text: str) -> fitz.Rect:
    """The one hit of ``text`` in PDF user space: its place on the paper, whatever the page's boxes are."""
    found = page.search_for(text)
    assert len(found) == 1, (text, found)
    return fitz.Rect(found[0]) * ~page_visual_frame(page).base


def near(a, b) -> bool:
    return max(abs(x - y) for x, y in zip(a, b, strict=True)) < 0.02


def red_pixels(page: fitz.Page) -> int:
    data = page.get_pixmap(alpha=False).samples
    return sum(1 for i in range(0, len(data), 3) if data[i] > 200 and data[i + 1] < 60 and data[i + 2] < 60)


def call_and_form(doc: fitz.Document) -> tuple[int, int]:
    call = next(x for x in doc[0].get_contents() if "/AMAMOCR" in doc.xref_object(x))
    form = next(int(x[0]) for x in doc[0].get_xobjects() if "AMAMOCR" in str(x[1]))
    return call, form


# ---- what the other program did


def same_box(doc):
    doc.xref_set_key(doc.page_xref(0), "CropBox", "[0 0 595 842]")


def cropped(doc):
    doc[0].set_cropbox(fitz.Rect(40, 60, 555, 800))


def turned(doc):
    cropped(doc)
    doc[0].set_rotation(90)


def scaled(doc):
    cropped(doc)
    doc.xref_set_key(doc.page_xref(0), "UserUnit", "2")


def smaller_paper(doc):
    doc.xref_set_key(doc.page_xref(0), "MediaBox", "[30 50 560 800]")


BOXES = [same_box, cropped, turned, scaled, smaller_paper]


def blank_in_form(doc):
    _call, form = call_and_form(doc)
    doc.update_stream(form, doc.xref_stream(form) + b" ")


def ink_in_form(doc):
    _call, form = call_and_form(doc)
    doc.update_stream(form, doc.xref_stream(form) + RED)


def ink_in_call(doc):
    call, _form = call_and_form(doc)
    doc.update_stream(call, doc.xref_stream(call) + RED)


def form_matrix(doc):
    _call, form = call_and_form(doc)
    doc.xref_set_key(form, "Matrix", "[1 0 0 1 0 30]")


def moved_by_a_prefix(doc):
    """The page's content is scaled as a whole: the layer sits inside that, no longer at the start."""
    before, after = doc.get_new_xref(), doc.get_new_xref()
    for xref, data in ((before, b"q 0.9 0 0 0.9 20 20 cm\n"), (after, b"\nQ\n")):
        doc.update_object(xref, "<<>>")
        doc.update_stream(xref, data)
    refs = " ".join(f"{x} 0 R" for x in (before, *doc[0].get_contents(), after))
    doc.xref_set_key(doc.page_xref(0), "Contents", f"[{refs}]")


REWRITES = [blank_in_form, ink_in_form, ink_in_call, form_matrix, moved_by_a_prefix]


@pytest.fixture
def opened(tmp_path):
    """``opened(change)``: a page with an app image and one OCR line, saved by us, changed elsewhere, opened again."""
    models: list[PDFModel] = []

    def make(change, *lines: tuple[str, float]) -> PDFModel:
        first = new_model()
        first.open_pdf(two_pages(tmp_path))
        first.add_image_object(1, HOME, picture())
        if lines:
            first.submit_ocr_page(1, [span(text, y) for text, y in lines])
        else:
            ocr(first, 1, LINE, 300.0)
        ours, theirs = str(tmp_path / "ours.pdf"), str(tmp_path / "theirs.pdf")
        first.save_as(ours)
        first.close()
        with fitz.open(ours) as doc:
            change(doc)
            doc.save(theirs)
        m = new_model()
        models.append(m)
        m.open_pdf(theirs)
        return m

    yield make
    for m in models:
        m.close()


def delete_image(m: PDFModel) -> None:
    page = m.doc[0]
    visual = fitz.Rect(HOME) * fitz.Matrix(1, 0, 0, -1, 0, 842) * page_visual_frame(page).visual
    centre = fitz.Point((visual.x0 + visual.x1) / 2, (visual.y0 + visual.y1) / 2)
    info = m.get_object_info_at_point(1, centre)
    assert info is not None and info.object_kind in ("image", "native_image")
    recorded(m, "delete", [1], lambda: m.delete_object(DeleteObjectRequest(info.object_id, info.object_kind, 1)))


def patch_text(m: PDFModel, tier: str) -> None:
    """``test_ocr_history.edit`` with the box where the reader sees it, for a turned page."""
    m.ensure_page_index_built(1)
    block = next(b for b in m.block_manager.get_blocks(0) if "iii" in (b.text or ""))
    cmd = EditTextCommand(
        model=m, page_num=1, rect=unrotated_to_visual_rect(m.doc[0], fitz.Rect(block.layout_rect)),
        new_text=TIERS[tier][0], font="helv", size=12.0, color=(0.0, 0.0, 0.0), original_text=block.text,
        vertical_shift_left=True, page_snapshot_bytes=m._capture_page_snapshot(0), old_block_id=None,
        old_block_text=block.text,
    )  # fmt: skip
    m.command_manager.execute(cmd)
    assert cmd.outcome is not None and cmd.outcome.tier is TIERS[tier][1], cmd.result


EDITS = {
    "textbox": lambda m: add_textbox(m, "AddedBox"),
    "tier0": lambda m: patch_text(m, "tier0"),
    "tier1": lambda m: patch_text(m, "tier1"),
    "delete-image": delete_image,
}


# ------------------------------------------------------------------ a page with other boxes


@pytest.mark.parametrize("name", list(EDITS))
@pytest.mark.parametrize("change", BOXES, ids=lambda f: f.__name__)
def test_a_page_cropped_elsewhere_is_edited_like_any_other(opened, tmp_path, change, name):
    m = opened(change)
    assert not dirty(m)
    place = user_rect(m.doc[0], LINE)
    EDITS[name](m)
    history = m.command_manager
    assert near(user_rect(m.doc[0], LINE), place)
    for step in (history.undo, history.redo, history.undo, history.redo):
        assert step() is True, m.last_commit_outcome
        assert near(user_rect(m.doc[0], LINE), place)
    assert ocr_layer.read(m.doc, m.doc.page_xref(0)) is not None
    assert not m.session_damaged
    m.save_as(str(tmp_path / "theirs.pdf"))
    with fitz.open(str(tmp_path / "theirs.pdf")) as saved:
        assert near(user_rect(saved[0], LINE), place)
        assert ocr_layer.read(saved, saved.page_xref(0)) is not None


@pytest.mark.parametrize("change", [*BOXES, *REWRITES], ids=lambda f: f.__name__)
def test_the_optimizers_clean_up_keeps_text_and_picture(opened, change):
    m = opened(change)
    copy = fitz.open("pdf", m.doc.tobytes())
    place, look = user_rect(copy[0], LINE), copy[0].get_pixmap().samples
    apply_optimize_options(m, copy, PdfOptimizeOptions(content_cleanup=True, optimize_images=False))
    assert near(user_rect(copy[0], LINE), place) and copy[0].get_pixmap().samples == look
    copy.close()


@pytest.mark.parametrize("change", BOXES, ids=lambda f: f.__name__)
def test_a_redaction_on_a_cropped_page_takes_the_right_line(opened, tmp_path, change):
    """``Neighbour`` lies where the redacted line's numbers would point without the new page origin."""
    m = opened(change, ("SecretScan", OVER_NATIVE), ("NeighbourUp", OVER_NATIVE - 60.0), ("NeighbourDown", OVER_NATIVE + 42.0))
    place = {text: user_rect(m.doc[0], text) for text in ("NeighbourUp", "NeighbourDown")}
    cmd = recorded(m, "rebuild", [1], lambda: rebuild(m, "中文").name == "SUCCESS")
    history = m.command_manager

    def check():
        assert hits(m, 1, "SecretScan") == 0
        for text, rect in place.items():
            assert near(user_rect(m.doc[0], text), rect)

    check()
    assert cmd.ocr_revocations
    assert history.undo() is True
    check()
    assert history.redo() is True
    check()
    out = tmp_path / "out.pdf"
    m.save_as(str(out))
    assert not [s for s in streams(out) if b"SecretScan" in s]


def test_a_redo_redacts_what_was_recognised_after_the_undo_on_a_cropped_page(opened):
    m = opened(cropped, ("OldScan", 500.0))
    recorded(m, "rebuild", [1], lambda: rebuild(m, "中文").name == "SUCCESS")
    assert m.command_manager.undo() is True
    # the crop moved the page's top left corner by (40, 60)
    m.submit_ocr_page(1, [dataclasses.replace(span("FreshScan", OVER_NATIVE - 60.0), bbox=(32.0, 70.0, 220.0, 86.0))])
    assert hits(m, 1, "FreshScan") == 1
    assert m.command_manager.redo() is True
    assert hits(m, 1, "FreshScan") == 0


def test_a_redaction_on_a_page_whose_space_cannot_be_proven_takes_all_ocr_text(opened, monkeypatch):
    m = opened(cropped)
    m.doc.xref_set_key(m.doc.page_xref(0), "UserUnit", "0")
    with ocr_history.base_page(m, 0):
        ocr_history.revoke(m, 0, [fitz.Rect(1, 1, 2, 2)])
    assert ocr_history.page_layer(m, 0) is None


# ------------------------------------------------------------------ a layer somebody rewrote


@pytest.mark.parametrize("name", list(EDITS))
@pytest.mark.parametrize("change", REWRITES, ids=lambda f: f.__name__)
def test_a_rewritten_layer_is_never_taken_off(opened, tmp_path, change, name):
    m = opened(change)
    place, red = user_rect(m.doc[0], LINE), red_pixels(m.doc[0])
    assert (red > 2000) is change.__name__.startswith("ink")
    EDITS[name](m)
    history = m.command_manager

    def check(page):
        assert near(user_rect(page, LINE), place) and red_pixels(page) == red

    check(m.doc[0])
    for step in (history.undo, history.redo):
        assert step() is True, m.last_commit_outcome
        check(m.doc[0])
    out = str(tmp_path / "out.pdf")
    m.save_as(out)
    check(m.doc[0])
    with fitz.open(out) as saved:
        check(saved[0])


@pytest.mark.parametrize("change", REWRITES, ids=lambda f: f.__name__)
def test_every_reader_gives_the_same_answer_about_a_rewritten_layer(opened, change):
    m = opened(change)
    doc, xref = m.doc, m.doc.page_xref(0)
    with fitz.open("pdf", doc.tobytes()) as copy:
        before = copy.tobytes(no_new_id=True)
        assert ocr_layer.detach(copy, copy.page_xref(0)) is None and copy.tobytes(no_new_id=True) == before
    assert ocr_layer.find(doc, xref) is None and ocr_layer.read(doc, xref) is None
    assert ocr_layer.base_page_text(doc, xref) == xref_object_exact(doc, xref)
    m.ensure_page_index_built(1)
    runs = [r for r in m.block_manager.get_runs(0) if LINE in r.text]
    assert runs and not any(is_ocr_block(r.block_idx) for r in runs)
    with ocr_history.preview_source(m, 0) as (source, _serialize):
        assert source is doc
    assert m.clear_ocr_layer(1) is False and hits(m, 1, LINE) == 1


@pytest.mark.parametrize("change", REWRITES, ids=lambda f: f.__name__)
def test_a_new_recognition_leaves_a_rewritten_layer_alone_and_clear_removes_only_ours(opened, tmp_path, change):
    m = opened(change)
    red = red_pixels(m.doc[0])
    ocr(m, 1, "NewScan", 500.0)
    ocr(m, 1, "NewerScan", 500.0)
    assert_ocr(m, {1: "NewerScan"}, gone=("NewScan",))
    add_textbox(m, "AddedBox")
    assert m.command_manager.undo() is True and m.command_manager.redo() is True
    assert_ocr(m, {1: "NewerScan"})
    assert hits(m, 1, LINE) == 1 and red_pixels(m.doc[0]) == red
    assert m.clear_ocr_layer(1) is True
    assert hits(m, 1, "NewerScan") == 0 and hits(m, 1, LINE) == 1 and red_pixels(m.doc[0]) == red
    out = tmp_path / "out.pdf"
    m.save_as(str(out))
    with fitz.open(str(out)) as saved:
        assert len([x for x in saved[0].get_xobjects() if str(x[1]).startswith("AMAMOCR")]) == 1


@pytest.mark.parametrize("change", REWRITES, ids=lambda f: f.__name__)
def test_text_redacted_out_of_a_rewritten_layer_is_not_in_the_saved_file(opened, tmp_path, change):
    """Our Form also holds the recognised strings as data; that copy must go with the drawn one."""
    m = opened(change, ("SecretScan", 600.0), (LINE, 300.0))
    red = red_pixels(m.doc[0])
    with ocr_history.base_page(m, 0):  # what deleting a table does
        page = m.doc[0]
        area = page.search_for("SecretScan")[0]
        page.add_redact_annot(area)
        page.apply_redactions(images=fitz.PDF_REDACT_IMAGE_NONE, graphics=fitz.PDF_REDACT_LINE_ART_NONE)
        ocr_history.revoke(m, 0, [area])
    assert hits(m, 1, "SecretScan") == 0 and hits(m, 1, LINE) == 1 and red_pixels(m.doc[0]) == red
    out = tmp_path / "out.pdf"
    m.save_as(str(out))
    assert not [s for s in streams(out) if b"SecretScan" in s]


@pytest.mark.parametrize("change", [blank_in_form, ink_in_call, moved_by_a_prefix], ids=lambda f: f.__name__)
def test_a_deleted_tables_ocr_is_in_no_revision_of_the_file_saved_in_place(tmp_path, change):
    """A save to the same path may append: then the strings would stay readable in the revision before."""
    path = _make_pdf(tmp_path / "table.pdf")
    first = new_model()
    first.open_pdf(str(path))
    first.submit_ocr_page(1, [span("SecretScan", 240.0), span(LINE, 700.0)])
    first.save_as(str(tmp_path / "ours.pdf"))
    first.close()
    with fitz.open(str(tmp_path / "ours.pdf")) as doc:
        change(doc)
        doc.save(str(path))
    m = new_model()
    try:
        m.open_pdf(str(path))
        assert ocr_layer.find(m.doc, m.doc.page_xref(0)) is None
        spot = m.doc[0].search_for("SecretScan")[0]
        info = m.get_object_info_at_point(1, (spot.tl + spot.br) / 2)
        assert info is not None and info.object_kind == "table"
        recorded(m, "delete", [1], lambda: m.delete_object(DeleteObjectRequest(info.object_id, "table", 1)))
        assert hits(m, 1, "SecretScan") == 0 and hits(m, 1, LINE) == 1
        m.save_as(str(path))
        assert not [s for s in streams(path) if b"SecretScan" in s]
        assert path.read_bytes().count(b"%%EOF") == 1
    finally:
        m.close()


@pytest.mark.parametrize("ours_too", [False, True], ids=["alone", "with-ours"])
@pytest.mark.parametrize("change", [blank_in_form, ink_in_call], ids=lambda f: f.__name__)
def test_deleted_vectors_do_not_stay_behind_a_rewritten_layer(tmp_path, change, ours_too):
    first, path = _open(tmp_path)
    ocr(first, 1, LINE, 40.0)
    first.save_as(str(path))
    first.close()
    with fitz.open(str(path)) as doc:
        change(doc)
        data = doc.tobytes()
    m, path = _open(tmp_path, data, "b.pdf")
    try:
        if ours_too:
            ocr(m, 1, "NewScan", 60.0)
        look = content(m.doc)
        _delete(m)
        assert m.command_manager.undo() is True, m.last_object_op_refusal
        assert content(m.doc) == look
        assert m.command_manager.redo() is True, m.last_object_op_refusal
        now = content(m.doc)
        deleted = [s for s in look if s not in now]
        assert deleted
        form = ocr_layer.read(m.doc, m.doc.page_xref(0))
        assert (form is not None) is ours_too
        if ours_too:
            assert m.clear_ocr_layer(1) is True
        m.save_as(str(path))
        left = streams(path)
        assert not [s for s in deleted if s in left]
        assert form is None or form.stream() not in left  # nor the OCR text that was cleared
        assert hits(m, 1, LINE) == 1
    finally:
        m.close()


def test_a_neutral_q_before_the_layer_changes_nothing(opened):
    """Many programs wrap a page's content in q ... Q before they add to it."""

    def wrapped(doc):
        doc[0].wrap_contents()
        refs = doc[0].get_contents()
        if "/AMAMOCR" in doc.xref_object(refs[0]):
            first, last = doc.get_new_xref(), doc.get_new_xref()
            for xref, data in ((first, b"q\n"), (last, b"\nQ\n")):
                doc.update_object(xref, "<<>>")
                doc.update_stream(xref, data)
            doc.xref_set_key(doc.page_xref(0), "Contents", "[" + " ".join(f"{x} 0 R" for x in (first, *refs, last)) + "]")

    m = opened(wrapped)
    assert ocr_layer.read(m.doc, m.doc.page_xref(0)) is not None
    place = user_rect(m.doc[0], LINE)
    add_textbox(m, "AddedBox")
    assert near(user_rect(m.doc[0], LINE), place)
    ocr(m, 1, "NewScan", 500.0)
    assert m.command_manager.undo() is True
    assert_ocr(m, {1: "NewScan"}, gone=(LINE,))
