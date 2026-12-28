"""U2-10: a watermark is drawn with its own font on a page whose Forms have a font of the same name.

``Page.insert_font`` looks a name up in ``Page.get_fonts()``, which lists the fonts of the page's Forms too.  The Form of
the recognised-text layer has a ``helv``, so the watermark's ``helv`` was taken for installed, and the page had none.
"""
from __future__ import annotations

import json
from pathlib import Path

import fitz
import pytest

from model.pdf_model import PDFModel
from model.tools import watermark_rendering
from model.tools.watermark_rendering import apply_watermarks_to_page
from model.watermark_raster import rasterize_overlay
from utils.ocr_types import OcrSpan

COURIER = "<</Type/Font/Subtype/Type1/BaseFont/Courier/Encoding/WinAnsiEncoding>>"
SPAN = OcrSpan((50, 300, 130, 310), "OCRQ0001Z", 0.99)


def _entry(text: str = "WMX", font: str = "helv") -> dict:
    return {
        "id": "w1", "pages": [1], "text": text, "angle": 45, "opacity": 0.4, "font_size": 48,
        "color": (0.7, 0.7, 0.7), "font": font,
    }


def _plain(path: Path, own_font: str | None = None) -> str:
    doc = fitz.open()
    page = doc.new_page()
    page.draw_rect((50, 50, 90, 90))
    if own_font:
        page.insert_text((60, 120), "body", fontname=own_font)
    doc.save(path)
    doc.close()
    return str(path)


def _page_with_form(font_name: str) -> fitz.Document:
    """A page that has no font, and a Form that writes FORM in Courier with a font named ``font_name``."""
    doc = fitz.open()
    page = doc.new_page()
    page.draw_rect((50, 50, 90, 90))
    font, form = doc.get_new_xref(), doc.get_new_xref()
    doc.update_object(font, COURIER)
    doc.update_object(
        form, f"<</Type/XObject/Subtype/Form/BBox[0 0 595 842]/Resources<</Font<</{font_name} {font} 0 R>>>>>>"
    )
    doc.update_stream(form, f"BT /{font_name} 20 Tf 60 700 Td (FORM) Tj ET".encode(), new=True)
    doc.xref_set_key(page.xref, "Resources", f"<</XObject<</Fm0 {form} 0 R>>>>")
    contents = page.get_contents()[-1]
    doc.update_stream(contents, (doc.xref_stream(contents) or b"") + b"\nq /Fm0 Do Q\n")
    return doc


def _drawn(page: fitz.Page) -> list[tuple[str, str]]:
    return [("".join(chr(c[0]) for c in t["chars"]), t["font"]) for t in page.get_texttrace()]


def _own_fonts(page: fitz.Page) -> list[tuple]:
    return [f[1:6] for f in page.get_fonts(full=True) if f[6] == 0]


def _form_fonts(page: fitz.Page) -> list[tuple]:
    return [f for f in page.get_fonts(full=True) if f[6] != 0]


def _open(path: str) -> PDFModel:
    model = PDFModel()
    model.open_pdf(path)
    model.ensure_page_index_built(1)
    return model


def _add(model: PDFModel, text: str = "WMX", font: str = "helv") -> None:
    model.tools.watermark.add_watermark([1], text, 45, 0.4, 48, (0.7, 0.7, 0.7), font)


@pytest.mark.parametrize("order", ["ocr first", "watermark first"])
@pytest.mark.parametrize(("text", "font", "name"), [("WMX", "helv", "Helvetica"), ("WMX", "cour", "Courier"), ("機密", "helv", "")])
def test_a_page_with_recognised_text_shows_and_saves_the_watermark_as_one_without(tmp_path, order, text, font, name):
    source = _plain(tmp_path / "a.pdf")
    seen = {}
    for recognised in (False, True):
        model = _open(source)
        try:
            if recognised and order == "ocr first":
                model.apply_ocr_spans(1, [SPAN])
            _add(model, text, font)
            if recognised and order == "watermark first":
                model.apply_ocr_spans(1, [SPAN])
            recipe = json.dumps(model.get_print_watermarks()).encode()
            shown = rasterize_overlay(model.doc, 0, 1.0, "srgb", recipe)
            out = tmp_path / f"{recognised}.pdf"
            model.save_as(str(out))
        finally:
            model.close()
        with fitz.open(out) as saved:
            fonts = dict(_drawn(saved[0]))
            assert ("OCRQ0001Z" in fonts) is recognised
            seen[recognised] = (shown, saved[0].get_pixmap().samples, fonts[text], _own_fonts(saved[0]))
    assert seen[True] == seen[False]
    assert seen[True][2] and name in seen[True][2]


def test_saving_again_keeps_one_watermark_with_its_font_and_both_can_still_leave(tmp_path):
    first, second, third = (str(tmp_path / f"{n}.pdf") for n in range(3))
    model = _open(_plain(tmp_path / "a.pdf"))
    try:
        model.apply_ocr_spans(1, [SPAN])
        _add(model)
        model.save_as(first)
    finally:
        model.close()
    model = _open(first)
    try:
        model.apply_ocr_spans(1, [OcrSpan((50, 400, 130, 410), "OCRQ0002Z", 0.99)])
        model.save_as(second)
        for watermark in list(model.tools.watermark.get_watermarks()):
            model.tools.watermark.remove_watermark(watermark["id"])
        model.save_as(third)
    finally:
        model.close()
    with fitz.open(second) as saved:
        drawn = _drawn(saved[0])
        assert [entry for entry in drawn if entry[0] == "WMX"] == [("WMX", "Helvetica")]
        assert "OCRQ0002Z" in dict(drawn)
    with fitz.open(third) as saved:
        assert "WMX" not in dict(_drawn(saved[0])) and "OCRQ0002Z" in dict(_drawn(saved[0]))


def test_a_file_saved_with_the_defect_is_repaired_by_the_next_save(tmp_path, monkeypatch):
    broken, repaired = str(tmp_path / "broken.pdf"), str(tmp_path / "repaired.pdf")
    model = _open(_plain(tmp_path / "a.pdf"))
    try:
        model.apply_ocr_spans(1, [SPAN])
        _add(model)
        with monkeypatch.context() as patch:
            patch.setattr(watermark_rendering, "_install_shadowed_font", lambda *_: None)
            model.save_as(broken)
    finally:
        model.close()
    with fitz.open(broken) as saved:
        assert ("WMX", "") in _drawn(saved[0])
    model = _open(broken)
    try:
        model.save_as(repaired)
    finally:
        model.close()
    with fitz.open(repaired) as saved:
        assert [entry for entry in _drawn(saved[0]) if entry[0] == "WMX"] == [("WMX", "Helvetica")]


def test_the_font_of_another_form_is_neither_used_nor_changed():
    with _page_with_form("helv") as doc:
        page = doc[0]
        before = _form_fonts(page)
        apply_watermarks_to_page(page, [_entry("WMX\nLINE2")])
        page = doc.reload_page(page)
        assert _drawn(page) == [("FORM", "Courier"), ("WMX", "Helvetica"), ("LINE2", "Helvetica")]
        assert _form_fonts(page) == before
        assert [(f[3], f[2]) for f in _own_fonts(page)] == [("helv", "Helvetica")]
        # Later writers on this page object see every font again.
        assert sorted(f[3] for f in page.get_fonts()) == ["Courier", "Helvetica"]


def test_a_font_the_page_has_is_used_as_before(tmp_path):
    with fitz.open(_plain(tmp_path / "a.pdf", own_font="helv")) as doc:
        page = doc[0]
        before = page.get_fonts(full=True)
        apply_watermarks_to_page(page, [_entry()])
        page = doc.reload_page(page)
        assert page.get_fonts(full=True) == before
        assert ("WMX", "Helvetica") in _drawn(page)


def test_a_name_no_font_can_be_made_for_does_not_stop_the_save():
    """Such an entry can come with a file.  Beside a Form's font of that name it went through before, too."""
    with _page_with_form("F1") as doc:
        apply_watermarks_to_page(doc[0], [_entry(font="F1")])
        assert _own_fonts(doc[0]) == []
