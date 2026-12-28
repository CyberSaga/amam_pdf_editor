"""U3 region first: a region is byte-identical to the same box of the full page raster, or it is refused."""
from __future__ import annotations

import io
import os

import fitz
import pytest

import model.page_region_raster as region_module
from model.page_raster import HotPageRaster, rasterize_page
from src.render_worker.protocol import FrameDecoder, ProtocolError, validate_header
from src.render_worker.worker_main import Worker

SCALE = 2.25


@pytest.fixture(autouse=True)
def cold_store():
    fitz.TOOLS.store_shrink(100)


def cut(raster, box) -> bytes:
    return b"".join(raster.samples[y * raster.stride + box[0] * raster.n:y * raster.stride + box[2] * raster.n]
                    for y in range(box[1], box[3]))


def slanted_page(doc: fitz.Document, rotation: int = 0) -> fitz.Page:
    """Slanted and curved edges that cross every box, text, a transparent fill and an annotation; a moved crop box."""
    page = doc.new_page(width=420, height=360)
    for k in range(24):
        page.draw_line((5 + 3 * k, 3), (400 - 7 * k, 355), color=(k / 24, 0, 1 - k / 24), width=0.3 + k / 9)
    page.draw_polyline([(10, 340), (133.3, 17.7), (301.1, 333.3), (415, 41)], color=(1, 0, 0), fill=(0.8, 1, 0.8),
                       fill_opacity=0.4, width=2.2)
    page.draw_circle((210, 180), 111.7, color=(0, 0.5, 0), width=1.7)
    page.insert_text((60, 200), "Region first, exact pixels", fontsize=23, rotate=0)
    page.add_rect_annot(fitz.Rect(150, 120, 260, 230)).update()
    page.set_cropbox(fitz.Rect(10, 5, 410, 350))
    page.set_rotation(rotation)
    return page


def boxes(width: int, height: int):
    yield 0, 0, width // 3, height // 3
    yield width // 3 + 1, height // 4, 2 * width // 3, 3 * height // 4
    yield width - width // 3, height - height // 3, width, height


@pytest.mark.parametrize("profile", ["srgb", "gray", "cmyk"])
@pytest.mark.parametrize("rotation", [0, 90, 180, 270])
def test_region_equals_the_full_page_before_and_after_it(profile, rotation):
    with fitz.open() as doc:
        slanted_page(doc, rotation)
        full = rasterize_page(doc, 0, SCALE, profile)
        for box in boxes(full.width, full.height):
            hot = HotPageRaster(doc)
            raster, covered = hot.region(0, SCALE, profile, box)
            assert covered == box and (raster.width, raster.height) == (box[2] - box[0], box[3] - box[1])
            assert raster.samples == cut(full, box)
            assert hot.render(0, SCALE, profile) == full
            assert hot.last_path == "hit" and not hot.retained_pages


def test_a_canvas_of_the_views_own_size_is_not_equal():
    """Why the canvas keeps the page's size: this is the shortcut that must not come back."""
    with fitz.open() as doc:
        page = slanted_page(doc)
        full = rasterize_page(doc, 0, SCALE, "srgb")
        box = list(boxes(full.width, full.height))[1]
        direct = page.get_pixmap(matrix=fitz.Matrix(SCALE, SCALE), clip=fitz.Rect(box) / SCALE)
        assert tuple(direct.irect) == box
        assert direct.samples != cut(full, box)


def test_box_is_cut_to_the_page_and_a_box_outside_is_refused():
    with fitz.open() as doc:
        slanted_page(doc)
        full = rasterize_page(doc, 0, SCALE, "srgb")
        hot = HotPageRaster(doc)
        raster, covered = hot.region(0, SCALE, "srgb", (full.width - 50, full.height - 40, full.width + 99, full.height + 99))
        assert covered == (full.width - 50, full.height - 40, full.width, full.height)
        assert raster.samples == cut(full, covered)
        assert hot.region(0, SCALE, "srgb", (full.width, 0, full.width + 9, 9)) is None


def test_clamped_scale_is_refused(monkeypatch):
    import utils.render_limits as limits

    with fitz.open() as doc:
        slanted_page(doc)
        monkeypatch.setattr(limits, "_MAX_PIXMAP_PX", 1000)
        assert HotPageRaster(doc).region(0, SCALE, "srgb", (0, 0, 9, 9)) is None


def _noise(side: int) -> fitz.Pixmap:
    seed = b"".join(bytes([(x * 37 + y * 91 + (x * y) % 251) % 256] * 3) for y in range(64) for x in range(64))
    small = fitz.Pixmap(fitz.csRGB, 64, 64, seed, False)
    return fitz.Pixmap(small, side, side)


def _image_twice(first_large: bool) -> fitz.Document:
    """One image drawn large at the top of the page and small at the bottom, in the given order."""
    doc = fitz.open()
    page = doc.new_page(width=600, height=800)
    places = [fitz.Rect(20, 20, 580, 580), fitz.Rect(20, 700, 60, 740)]
    xref = 0
    for place in places if first_large else places[::-1]:
        xref = page.insert_image(place, pixmap=None if xref else _noise(1024), xref=xref)
    return doc


def test_same_image_large_outside_and_small_inside_is_refused():
    with _image_twice(first_large=True) as doc:
        full = rasterize_page(doc, 0, 1.0, "srgb")
        box = (0, 690, 100, 800)
        assert HotPageRaster(doc).region(0, 1.0, "srgb", box) is None
        # The refusal is needed: skipping the large use changes the pixels of the small one.
        fitz.TOOLS.store_shrink(100)
        listing = doc[0].get_displaylist()
        whole = fitz.mupdf.FzIrect(0, 0, full.width, full.height)
        assert region_module._replay(listing, 1.0, whole, fitz.IRect(box), fitz.csRGB).samples != cut(full, box)


def test_the_first_use_of_an_image_is_admitted_and_leaves_the_full_page_unchanged():
    with _image_twice(first_large=False) as doc:
        full = rasterize_page(doc, 0, 1.0, "srgb")
        box = (0, 690, 100, 800)
        # A larger earlier raster must not leak into the region either.
        rasterize_page(doc, 0, 2.0, "srgb")
        hot = HotPageRaster(doc)
        raster, _box = hot.region(0, 1.0, "srgb", box)
        assert raster.samples == cut(full, box)
        assert hot.render(0, 1.0, "srgb") == full


def _font(doc: fitz.Document, type3: bool) -> int:
    font = doc.get_new_xref()
    if not type3:
        doc.update_object(font, "<</Type/Font/Subtype/Type1/BaseFont/Helvetica>>")
        return font
    glyph = doc.get_new_xref()
    doc.update_object(glyph, "<<>>")
    doc.update_stream(glyph, b"1000 0 0 0 1000 1000 d1 0 0 700 700 re f")
    doc.update_object(font, "<</Type/Font/Subtype/Type3/FontBBox[0 0 1000 1000]/FontMatrix[.001 0 0 .001 0 0]"
                      f"/CharProcs<</a {glyph} 0 R>>/Encoding<</Type/Encoding/Differences[97/a]>>"
                      "/FirstChar 97/LastChar 97/Widths[1000]/Resources<<>>>>")
    return font


def _page_drawing_a_glyph(where: str, type3: bool) -> fitz.Document:
    doc = fitz.open()
    page = doc.new_page(width=300, height=300)
    page.draw_line((3, 3), (290, 280))
    font = _font(doc, type3)
    text = b"BT /T 30 Tf 5 5 Td (a) Tj ET"
    resources = f"/Resources<</Font<</T {font} 0 R>>>>"
    if where == "page":
        doc.xref_set_key(page.xref, "Resources", f"<</Font<</T {font} 0 R>>>>")
        content = text
    elif where == "pattern":
        cell = doc.get_new_xref()
        doc.update_object(cell, "<</Type/Pattern/PatternType 1/PaintType 1/TilingType 1/BBox[0 0 50 50]/XStep 50/YStep 50"
                          f"{resources}>>")
        doc.update_stream(cell, text)
        doc.xref_set_key(page.xref, "Resources", f"<</Pattern<</P {cell} 0 R>>>>")
        content = b"/Pattern cs /P scn 20 20 200 200 re f"
    else:
        annot = page.add_rect_annot(fitz.Rect(20, 20, 200, 200))
        form = doc.get_new_xref()
        doc.update_object(form, f"<</Type/XObject/Subtype/Form/BBox[0 0 180 180]{resources}>>")
        doc.update_stream(form, text)
        doc.xref_set_key(annot.xref, "AP/N", f"{form} 0 R")
        content = b""
    stream = page.get_contents()[0]
    doc.update_stream(stream, doc.xref_stream(stream) + b"\n" + content)
    copy = fitz.open(stream=doc.tobytes(), filetype="pdf")
    doc.close()
    return copy


@pytest.mark.parametrize("where", ["page", "pattern", "annotation"])
def test_type3_glyphs_are_refused_wherever_they_are_drawn(where):
    with _page_drawing_a_glyph(where, type3=False) as doc:  # the same page with a plain font is admitted
        assert HotPageRaster(doc).region(0, 1.5, "srgb", (0, 0, 150, 150)) is not None
        plain = rasterize_page(doc, 0, 1.5, "srgb")
    with _page_drawing_a_glyph(where, type3=True) as doc:
        assert rasterize_page(doc, 0, 1.5, "srgb") != plain  # the glyph really is drawn
        assert HotPageRaster(doc).region(0, 1.5, "srgb", (0, 0, 150, 150)) is None


def test_two_pages_keep_their_recordings_and_a_thumbnail_drops_them(monkeypatch):
    recorded = []
    original = fitz.Page.get_displaylist

    def record(page, *args, **kwargs):
        recorded.append(page.number)
        return original(page, *args, **kwargs)

    with fitz.open() as doc:
        for _ in range(3):
            slanted_page(doc)
        hot = HotPageRaster(doc)
        monkeypatch.setattr(fitz.Page, "get_displaylist", record)
        for number in (0, 1):
            hot.region(number, 1.0, "srgb", (0, 0, 99, 99))
        for number in (0, 1):
            hot.render(number, 1.0, "srgb")
            assert hot.last_path == "hit"
        assert recorded == [0, 1]
        for number in (0, 1, 2):
            hot.region(number, 1.0, "srgb", (0, 0, 99, 99))
        assert tuple(hot._handoff) == (1, 2)  # never more than two
        hot.render(0, 1.0, "srgb", thumbnail=True)
        assert not hot._handoff


# -- worker and protocol ------------------------------------------------------------------------------------------


def render_header(**changes):
    return {"type": "render", "job": "j", "doc_key": "d", "page": 0, "scale": SCALE, "profile": "srgb", "kind": "page",
            **changes}


@pytest.mark.parametrize("view", [None, [], [0, 0, 1], [0, 0, 0, 5], [5, 0, 1, 5], [-1, 0, 5, 5], [0.0, 0, 5, 5],
                                  [True, 0, 5, 5], "0055", {"x": 1}])
def test_bad_view_is_a_protocol_error(view):
    validate_header(render_header(view=[0, 0, 5, 5]), 0)
    with pytest.raises(ProtocolError):
        validate_header(render_header(view=view), 0)


def test_thumbnails_have_no_view_and_region_must_match_the_image():
    with pytest.raises(ProtocolError):
        validate_header(render_header(kind="thumb", view=[0, 0, 5, 5]), 0)
    image = {"type": "image", "job": "j", "w": 4, "h": 2, "stride": 12, "n": 3, "alpha": False}
    validate_header({**image, "region": [10, 20, 14, 22]}, 24)
    for region in ([10, 20, 15, 22], [10, 20, 14, 23], [0, 0, 0, 0], None):
        with pytest.raises(ProtocolError):
            validate_header({**image, "region": region}, 24)


def _worker(doc: fitz.Document) -> tuple[Worker, io.BytesIO]:
    output = io.BytesIO()
    worker = Worker(output)
    worker.doc, worker.key = doc, "d"
    return worker, output


def test_worker_answers_the_view_then_the_full_page_from_one_recording():
    doc = fitz.open()
    slanted_page(doc)
    full = rasterize_page(doc, 0, SCALE, "srgb")
    worker, output = _worker(doc)
    worker.render(render_header(view=[100, 90, 500, 400]))
    worker.render(render_header())
    worker.drop()
    part, whole = FrameDecoder().feed(output.getvalue())
    assert part.header["region"] == [100, 90, 500, 400]
    assert bytes(part.body) == cut(full, part.header["region"])
    assert "region" not in whole.header and whole.header["raster_path"] == "hit"
    assert bytes(whole.body) == full.samples


@pytest.mark.parametrize("why", ["refused", "failed", "overlay"])
def test_worker_sends_the_full_page_when_the_view_is_not_possible(monkeypatch, why):
    doc = _page_drawing_a_glyph("page", type3=True) if why == "refused" else fitz.open()
    if why != "refused":
        slanted_page(doc)
    full = rasterize_page(doc, 0, SCALE, "srgb")
    worker, output = _worker(doc)
    if why == "failed":
        monkeypatch.setattr(region_module, "_replay", lambda *_args: 1 / 0)
    if why == "overlay":
        worker._watermark_pages = {1}
    worker.render(render_header(view=[10, 10, 90, 90]))
    worker.drop()
    (reply,) = FrameDecoder().feed(output.getvalue())
    assert reply.header["type"] == "image" and "region" not in reply.header
    assert bytes(reply.body) == full.samples


@pytest.mark.needs_fixtures
@pytest.mark.parametrize("name", ["bug857031.pdf", "issue18032.pdf", "bug1749563.pdf"])
def test_pages_whose_images_depend_on_drawing_order(name):
    """The three corpus pages where a culled replay without the rule, or a second full raster, was seen to differ."""
    path = os.path.join("test_files", "mozilla-pdf", name)
    if not os.path.exists(path):
        pytest.skip(f"{path} is not here")
    with fitz.open(path) as doc:
        fitz.TOOLS.store_shrink(100)
        full = rasterize_page(doc, 0, SCALE, "srgb")
        for box in boxes(full.width, full.height):
            fitz.TOOLS.store_shrink(100)
            hot = HotPageRaster(doc)
            found = hot.region(0, SCALE, "srgb", box)
            if found is not None:
                assert found[0].samples == cut(full, box)
                assert hot.render(0, SCALE, "srgb").samples == full.samples
