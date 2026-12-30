"""What the other readers of a page do when an inline image hides where its data ends (lane A5, review e1093d40).

The lexer marks everything after such an image MALFORMED.  The rebuild's paint capture must then refuse (it would call
invisible text plain), and a saved watermark behind the image must still be taken back out.
"""
from __future__ import annotations

from pathlib import Path

import fitz
import pytest

from model.inline_image_resources import device_space_redefined
from model.pdf_model import PDFModel
from model.text_paint_state import PageTextStates
from model.tools.watermark_rendering import apply_watermarks_to_page, strip_marked_watermarks


def _lzw(raw: bytes) -> bytes:
    bits = "".join(format(code, "09b") for code in [256, *raw, 257])
    bits += "0" * (-len(bits) % 8)
    return bytes(int(bits[i : i + 8], 2) for i in range(0, len(bits), 8))


CALIBRATED = "[/CalRGB<</WhitePoint[1 1 1]>>]"
UNPROVED = {
    "ccitt": b"BI /W 8 /H 1 /IM true /F /CCF /DP <</Columns 8 /Rows 1>> ID \x98\nEI",
    "lzw": b"BI /W 4 /H 1 /BPC 8 /CS /G /F /LZW ID " + _lzw(b"\x80\x81\x82\x83") + b"\nEI",
    "named space": b"BI /W 2 /H 1 /BPC 8 /CS /CS0 ID abcdef\nEI",
    "unfinished BI": b"BI /A /B BI /W 4 /H 1 /BPC 8 /CS /G ID abcd\nEI",
    "no ID": b"BI /W 4 /H 1 /BPC 8 /CS /G >> abcd\nEI",
}
PROVED = b"BI /W 4 /H 1 /BPC 8 /CS /G ID abcd\nEI"
SHOWS = {
    "invisible": b"3 Tr",
    "alpha": b"/GS0 gs",
    "cmyk": b"0 1 1 0 k",
}


def _document(content: bytes, spaces: str = f"/CS0 {CALIBRATED}") -> fitz.Document:
    doc = fitz.open()
    page = doc.new_page()
    page.insert_text((72, 72), "x", fontname="helv")
    font = page.get_fonts()[0][0]
    doc.xref_set_key(
        page.xref, "Resources",
        f"<</Font<</F1 {font} 0 R>>/ExtGState<</GS0<</ca .2>>>>/ColorSpace<<{spaces}>>>>",
    )
    doc.update_stream(page.get_contents()[0], content)
    return doc


def _placed(image: bytes) -> bytes:
    return b"q 100 0 0 50 300 100 cm " + image + b" Q\n"


def _show(state: bytes) -> bytes:
    return state + b" BT /F1 12 Tf 72 700 Td (HIDDENOCR) Tj ET"


def _rebuild(tmp_path: Path, doc: fitz.Document) -> tuple[bool, bool, str]:
    """(content unchanged, pixels unchanged, page text) after a consented rebuild of HIDDENOCR."""
    path = tmp_path / "in.pdf"
    doc.save(str(path))
    doc.close()
    model = PDFModel()
    try:
        model.open_pdf(str(path))
        page = model.doc[0]
        rect = fitz.Rect(page.get_text("words")[0][:4])
        before, pixels = page.read_contents(), page.get_pixmap().samples
        try:
            model.edit_text(
                1, rect, "CHANGEDOCR", font="helv", size=12, original_text="HIDDENOCR", allow_rebuild=True,
                confirm_fallback=lambda _chain: True,
            )
        except Exception as exc:  # noqa: BLE001 - how it refuses is the caller's; the page must be as it was
            print("refused:", exc)
        page = model.doc[0]
        return page.read_contents() == before, page.get_pixmap().samples == pixels, page.get_text()
    finally:
        model.close_all_sessions()


@pytest.mark.parametrize("state", SHOWS)
@pytest.mark.parametrize("image", UNPROVED)
def test_a_rebuild_behind_an_unproved_image_is_refused(tmp_path: Path, image: str, state: str) -> None:
    same_content, same_pixels, text = _rebuild(tmp_path, _document(_placed(UNPROVED[image]) + _show(SHOWS[state])))
    assert same_content and same_pixels and "HIDDENOCR" in text


def test_a_rebuild_behind_a_proved_image_keeps_the_text_invisible(tmp_path: Path) -> None:
    same_content, same_pixels, text = _rebuild(tmp_path, _document(_placed(PROVED) + _show(b"3 Tr")))
    assert not same_content and same_pixels and "CHANGEDOCR" in text


def test_a_rebuild_does_not_trust_an_end_computed_with_a_redefined_space(tmp_path: Path) -> None:
    """/G holds three components here, so MuPDF reads 24 bytes; one component would end the image at the payload's EI
    and read its ``0 Tr`` as the page's own."""
    payload = b"\x80" * 8 + b" EI 0 Tr \x80\x80\x80\x80\x80\x80\x80"
    assert len(payload) == 24
    image = b"BI /W 8 /H 1 /BPC 8 /CS /G ID " + payload + b"\nEI"
    doc = _document(b"3 Tr " + image + b"\n" + _show(b""), f"/G {CALIBRATED}")
    assert _rebuild(tmp_path, doc)[1:] == (True, "HIDDENOCR\n")


def test_an_unproved_image_inside_a_form_fails_the_capture() -> None:
    with _document(b"/Fm0 Do") as doc:
        page = doc[0]
        form = doc.get_new_xref()
        doc.update_object(form, "<</Type/XObject/Subtype/Form/BBox[0 0 600 800]>>")
        doc.xref_set_key(page.xref, "Resources/XObject", f"<</Fm0 {form} 0 R>>")
        for image, plain in ((PROVED, True), (UNPROVED["lzw"], False)):
            doc.update_stream(form, _placed(image) + b"0 0 0 rg " + _show(b""), new=True)
            assert PageTextStates(doc[0]).all_plain is plain


GHOST_IMAGE = b"BI /W 8 /H 1 /BPC 8 /CS /G ID " + b"\x80" * 8 + b" EI 0 Tr " + b"\x80" * 7 + b"\nEI\n"
FONT_ONLY = "/Font<</F1 FONT>>"
AXIAL = (
    "<</ShadingType 2/ColorSpace/DeviceRGB/Coords[0 0 1 0]"
    "/Function<</FunctionType 2/Domain[0 1]/C0[1 0 0]/C1[0 0 1]/N 1>>>>"
)


def _nested(content: bytes, page: str, *forms: str) -> fitz.Document:
    """``content`` in the innermost of ``forms`` (each one's resources); the page's resources hold ``page``."""
    doc = _document(b"/Fm0 Do")
    font = f"{doc[0].get_fonts()[0][0]} 0 R"
    inner = doc.get_new_xref()
    doc.update_object(inner, f"<</Type/XObject/Subtype/Form/BBox[0 0 600 800]/Resources<<{FONT_ONLY}>>>>".replace("FONT", font))
    doc.update_stream(inner, b"3 Tr " + _show(b""), new=True)
    called = 0
    for resources in reversed(forms):
        form = doc.get_new_xref()
        used = resources.replace("FONT", font).replace("CALLED", f"{called} 0 R")
        doc.update_object(form, f"<</Type/XObject/Subtype/Form/BBox[0 0 600 800]/Resources<<{used}>>>>")
        doc.update_stream(form, b"/Fm1 Do" if called else content, new=True)
        called = form
    doc.xref_set_key(
        doc[0].xref, "Resources",
        f"<<{FONT_ONLY}/XObject<</Fm0 {called} 0 R/Inner {inner} 0 R>>{page}>>".replace("FONT", font),
    )
    return doc


REDEFINED = f"/ColorSpace<</G {CALIBRATED}>>"


@pytest.mark.parametrize("forms, trusted", [
    ([FONT_ONLY], False),
    ([FONT_ONLY + "/ColorSpace<</RGB/DeviceRGB>>"], False),
    ([FONT_ONLY + "/ColorSpace<</G null>>"], False),
    ([FONT_ONLY + "/XObject<</Fm1 CALLED>>", FONT_ONLY], False),
    ([FONT_ONLY + "/ColorSpace<</G/DeviceGray>>"], True),  # the form's own name wins
], ids=["none", "other name", "null", "two levels", "own"])
def test_a_form_takes_the_colour_spaces_it_does_not_name_from_the_page(forms: list[str], trusted: bool) -> None:
    with _nested(b"3 Tr " + PROVED + _show(b""), REDEFINED, *forms) as doc:
        assert (PageTextStates(doc[0])._failure is None) is trusted
    with _nested(b"3 Tr " + PROVED + _show(b""), "", *forms) as doc:
        assert PageTextStates(doc[0])._failure is None


def test_a_rebuild_in_a_form_does_not_trust_the_pages_redefined_space(tmp_path: Path) -> None:
    doc = _nested(b"3 Tr " + GHOST_IMAGE + _show(b""), REDEFINED, FONT_ONLY)
    assert _rebuild(tmp_path, doc)[1:] == (True, "HIDDENOCR\n")


NEXT = b" BT /F1 12 Tf 72 660 Td (NEXT) Tj ET"
BORROWED = {
    "alpha": (b"/GS0 gs" + _show(b"") + NEXT, "/ExtGState<</GS0<</ca .2>>>>"),
    "colour": (b"/CS0 cs 1 0 0 scn" + _show(b"") + NEXT, f"/ColorSpace<</CS0 {CALIBRATED}>>"),
    "invisible text of a form": (b"/Inner Do" + NEXT, ""),
    "shading": (_show(b"") + b" q 9 0 0 9 300 100 cm /Sh0 sh Q", f"/Shading<</Sh0 {AXIAL}>>"),
    "pattern": (
        _show(b"") + b" /Pattern cs /P0 scn 300 100 9 9 re f",
        f"/Pattern<</P0<</PatternType 2/Matrix[9 0 0 9 300 100]/Shading {AXIAL}>>>>",
    ),
}


@pytest.mark.parametrize("own", [FONT_ONLY, None], ids=["own resources", "no resources"])
@pytest.mark.parametrize("name", BORROWED)
def test_a_rebuild_refuses_a_form_that_borrows_names_from_the_page(tmp_path: Path, name: str, own: str | None) -> None:
    """MuPDF's redaction rewrites the form with its own names only: the borrowed state, form or shading would be lost."""
    content, page = BORROWED[name]
    doc = _nested(content, page, own or "")
    if own is None:
        doc.xref_set_key(int(doc.xref_get_key(doc[0].xref, "Resources/XObject/Fm0")[1].split()[0]), "Resources", "null")
    assert _rebuild(tmp_path, doc)[:2] == (True, True)


@pytest.mark.parametrize("name", ["alpha", "colour"])
def test_a_rebuild_accepts_the_same_names_in_the_forms_own_resources(tmp_path: Path, name: str) -> None:
    content, own = BORROWED[name]
    same_content, _, text = _rebuild(tmp_path, _nested(content, "", FONT_ONLY + own))
    assert "CHANGEDOCR" in text and "NEXT" in text


# ------------------------------------------------------------------------------------------ the saved watermark

WATERMARK = {"id": "wm1", "pages": [1], "text": "DRAFT\nCOPY", "angle": 45}


@pytest.mark.parametrize("image", [*UNPROVED, "proved"])
def test_a_merged_watermark_behind_an_image_is_taken_back(image: str) -> None:
    with _document(_placed(UNPROVED.get(image, PROVED)) + _show(b"")) as doc:
        page = doc[0]
        clean = page.get_pixmap().samples
        apply_watermarks_to_page(page, [WATERMARK])
        page.clean_contents()
        assert len(page.get_contents()) == 1 and "DRAFT" in page.get_text()
        assert strip_marked_watermarks(doc, [WATERMARK]) == 2
        page = doc[0]
        assert page.get_text().split() == ["HIDDENOCR"] and page.get_pixmap().samples == clean
        assert b"/PdfEditorWatermark" not in page.read_contents()


def test_a_mark_inside_image_data_is_not_cut_out() -> None:
    """The renderer decides: these bytes are samples of the image, so taking them out would change the picture."""
    mark = b" /Artifact <</PdfEditorWatermark (wm1)>> BDC q BT ET Q EMC "
    payload = mark + bytes(range(1, 256)) + b"\x01" * (-(len(mark) + 255) % 3)
    image = b"BI /W %d /H 1 /BPC 8 /CS /CS0 ID " % (len(payload) // 3) + payload + b"\nEI"
    with _document(_placed(image) + _show(b"")) as doc:
        before, pixels = doc[0].read_contents(), doc[0].get_pixmap().samples
        assert strip_marked_watermarks(doc, [WATERMARK]) == 0
        assert (doc[0].read_contents(), doc[0].get_pixmap().samples) == (before, pixels)


LINES = b"\n".join(b"BT /F1 12 Tf 72 %d Td (Line %d) Tj ET" % (500 - 14 * i, i) for i in range(12))


_ORDERS = [(order, image) for order in ("mark first", "mark last") for image in (None, "proved", *UNPROVED)]


@pytest.mark.parametrize(("order", "image"), [*_ORDERS, ("mark only", None)])
def test_a_stream_the_page_lists_twice_loses_only_its_mark(order: str, image: str | None) -> None:
    """``/Contents`` may name one stream twice.  The ranges of the first cut were applied again to the shorter stream."""
    with _document(LINES) as doc:
        page = doc[0]
        xref = page.get_contents()[0]
        apply_watermarks_to_page(page, [WATERMARK])
        marked = [data for x in page.get_contents() if b"/PdfEditorWatermark" in (data := doc.xref_stream(x))]
        assert len(marked) == 2
        mark = b"\n".join(marked)
        head = b"" if image is None else _placed(UNPROVED.get(image, PROVED)) + b"\n"
        doc.update_stream(xref, head + {"mark first": mark + LINES, "mark last": LINES + mark, "mark only": mark}[order])
        other = doc.get_new_xref()
        doc.update_object(other, "<<>>")
        doc.update_stream(other, LINES, new=True)
        doc.xref_set_key(page.xref, "Contents", f"[{xref} 0 R {other} 0 R {xref} 0 R]")
        assert doc[0].get_text().count("DRAFT") == 2
        assert strip_marked_watermarks(doc, [WATERMARK]) == 2
        text = doc[0].get_text()
        assert "DRAFT" not in text and "COPY" not in text
        assert text.count("Line") == (12 if order == "mark only" else 36)
        assert doc[0].get_contents() == ([other] if order == "mark only" else [xref, other, xref])


@pytest.mark.parametrize("image", UNPROVED)
def test_reopening_a_cleaned_copy_never_adds_a_watermark(tmp_path: Path, image: str) -> None:
    path = tmp_path / "wm.pdf"
    with _document(_placed(UNPROVED[image]) + _show(b"")) as doc:
        doc.save(str(path))
    for cycle in range(3):
        model = PDFModel()
        try:
            model.open_pdf(str(path))
            if cycle == 0:
                model.tools.watermark.add_watermark([1], "DRAFT")
            model.save_as(str(path))
        finally:
            model.close_all_sessions()
        with fitz.open(str(path)) as doc:
            assert doc[0].get_text().count("DRAFT") == 1, f"cycle {cycle}"
            doc[0].clean_contents()
            data = doc.tobytes()
        path.write_bytes(data)


# ------------------------------------------------------------------------------------------ the cost of the check


def test_plain_resources_are_answered_without_reading_the_content() -> None:
    """A CAD page holds 70 MB of content; searching it for BI on every page read cost 0.6 s."""

    def unread():  # type: ignore[no-untyped-def]
        raise AssertionError("the content was read")
        yield b""

    with _document(b"") as doc:
        assert device_space_redefined(doc, doc[0], unread()) is False
