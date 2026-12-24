"""Reading a rotated page must not write it (TODOS 2026-12-19).

PyMuPDF (and our copies of its recipe) read a rotated page by setting its
``/Rotate`` to 0 and back, which flips ``doc.is_dirty`` and rewrites an
inherited or non-normal ``/Rotate``.  ``model.unrotated_page`` reads through a
detached page dictionary instead; its output must be EXACTLY what the old
recipe gives, because the text index is built on it.
"""

from __future__ import annotations

from pathlib import Path

import fitz
import pytest

from model.page_content_text import content_text, content_textpage, visible_search, visible_text
from model.pdf_model import PDFModel
from model.text_commit.interpretation import interpret_page
from model.unrotated_page import unrotated

ROOT = Path(__file__).resolve().parents[1]
GEOMETRIES = {
    "plain": {},
    "crop": {"MediaBox": "[-13.37 21.9 581.93 863.11]", "CropBox": "[10.123 40.77 500.51 700.9]"},
    "user_unit": {"UserUnit": "1.7", "CropBox": "[11.1 22.2 555.5 777.7]"},
}


def _pdf(rotate: str, geometry: str = "plain", *, inherited: bool = False, annots: bool = False) -> bytes:
    doc = fitz.open()
    page = doc.new_page(width=595.276, height=841.89)
    page.insert_text((50.3, 160.7), "Hello rotated world", fontsize=11.3)
    page.insert_text((77.7, 280.3), "second line of text", fontsize=7.7)
    page.insert_text((300.1, 400.9), "sideways", fontsize=9.1, rotate=90)
    page.insert_text((300.1, 500.9), "upside down", fontsize=9.1, rotate=180)
    if annots:
        page.add_freetext_annot(fitz.Rect(60, 300, 200, 330), "note body", fontsize=11).update()
    for key, value in GEOMETRIES[geometry].items():
        doc.xref_set_key(page.xref, key, value)
    owner = int(doc.xref_get_key(page.xref, "Parent")[1].split()[0]) if inherited else page.xref
    doc.xref_set_key(owner, "Rotate", rotate)
    data = doc.tobytes()
    doc.close()
    return data


def _old_recipe(data: bytes, flags: int, *, clip: fitz.Rect | None = None) -> tuple[fitz.Document, fitz.TextPage]:
    """What the code did before: write ``/Rotate 0``, then run the page."""
    doc = fitz.open("pdf", data)
    page = doc[0]
    page.set_rotation(0)
    run = page.this
    mupdf = fitz.mupdf
    rect = mupdf.fz_bound_page(run) if clip is None else fitz.JM_rect_from_py(clip)
    raw = mupdf.FzStextPage(rect)
    device = mupdf.fz_new_stext_device(raw, mupdf.FzStextOptions(flags))
    mupdf.fz_run_page_contents(run, device, fitz.JM_matrix_from_py(fitz.Identity), mupdf.FzCookie())
    mupdf.fz_close_device(device)
    return doc, fitz.TextPage(raw)


def _chars(raw: dict) -> list[tuple]:
    return [
        (span["font"], span["size"], char["c"], *char["origin"], *char["bbox"])
        for block in raw["blocks"]
        for line in block.get("lines", ())
        for span in line["spans"]
        for char in span["chars"]
    ]


@pytest.mark.parametrize("inherited", [False, True])
@pytest.mark.parametrize("geometry", sorted(GEOMETRIES))
@pytest.mark.parametrize("rotate", ["90", "180", "270", "-90", "450"])
def test_the_text_page_is_the_old_one_and_nothing_is_written(rotate: str, geometry: str, inherited: bool) -> None:
    data = _pdf(rotate, geometry, inherited=inherited)
    doc = fitz.open("pdf", data)
    page = doc[0]
    before = doc.xref_object(page.xref)
    new = content_textpage(page, fitz.TEXTFLAGS_RAWDICT).extractRAWDICT()
    _keep, old_page = _old_recipe(data, fitz.TEXTFLAGS_RAWDICT)
    old = old_page.extractRAWDICT()
    assert (new["width"], new["height"]) == (old["width"], old["height"])
    got, want = _chars(new), _chars(old)
    assert len(got) == len(want) > 50
    assert got == want  # bit for bit, also with an offset box under 180/270
    clip = fitz.Rect(0, 0, 400, 170)
    _keep2, old_clip = _old_recipe(data, fitz.TEXTFLAGS_TEXT, clip=clip)
    assert content_text(page, "text", clip=clip) == old_clip.extractText()
    assert doc.is_dirty is False
    assert doc.xref_object(page.xref) == before


@pytest.mark.parametrize("rotate", ["90", "180", "270"])
def test_visible_reads_include_annotations_and_write_nothing(rotate: str) -> None:
    data = _pdf(rotate, annots=True)
    doc = fitz.open("pdf", data)
    page = doc[0]
    assert "note body" in visible_text(page, "text")
    assert "note body" not in content_text(page, "text")
    hits = visible_search(page, "rotated")
    interpretation = interpret_page(page)
    raw = interpretation.rawdict()
    interpretation.release()
    assert doc.is_dirty is False

    other = fitz.open("pdf", data)
    assert visible_text(page, "text") == other[0].get_text("text")
    assert hits == other[0].search_for("rotated") and len(hits) == 1
    assert _chars(raw) == _chars(visible_text(other[0], "rawdict"))


def test_the_page_keeps_its_rotation_after_an_error_inside_the_read() -> None:
    doc = fitz.open("pdf", _pdf("270"))
    page = doc[0]
    seen = tuple(page.rect), page.get_pixmap().samples
    with pytest.raises(KeyError), unrotated(page):
        assert page.rotation == 0
        with unrotated(page):  # nesting is harmless
            assert page.rotation == 0
        assert page.rotation == 0
        raise KeyError
    assert page.rotation == 270
    assert (tuple(page.rect), page.get_pixmap().samples) == seen
    assert doc.is_dirty is False


def test_every_user_read_of_a_rotated_live_page_leaves_it_clean(tmp_path: Path) -> None:
    path = tmp_path / "rotated.pdf"
    path.write_bytes(_pdf("90", annots=True))
    model = PDFModel()
    model.open_pdf(str(path))
    try:
        assert model.doc.is_dirty is False
        model.ensure_page_index_built(1)
        assert model.doc.is_dirty is False, "index"
        assert "Hello" in model.get_text_in_rect(1, model.doc[0].rect)
        assert model.doc.is_dirty is False, "selection"
        assert model.tools.search.search_text("rotated")
        assert model.doc.is_dirty is False, "search"
    finally:
        model.close_all_sessions()


def _offset_crop_page() -> list[Path]:
    return sorted((ROOT / "test_files").rglob("issue16278.pdf"))[:1]


@pytest.mark.parametrize("path", _offset_crop_page(), ids=lambda path: path.name)
def test_a_real_page_with_an_offset_crop_box_keeps_its_page_size(path: Path) -> None:
    new_doc, old_doc = fitz.open(path), fitz.open(path)
    new = content_textpage(new_doc[0], 0).extractDICT()
    old_page = old_doc[0]
    old_page.set_rotation(0)
    old = old_page.get_textpage(flags=0).extractDICT()
    assert (new["width"], new["height"]) == (old["width"], old["height"])
    assert new_doc.is_dirty is False
