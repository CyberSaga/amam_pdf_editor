"""Raster one view of a recorded page so that it is byte-identical to the same box of the full-page raster.

The canvas keeps the full page's size: every object is drawn with the arithmetic of the full raster, and only
objects whose recorded box misses the view are skipped.  A canvas of the view's own size (``get_pixmap(clip=)``) is
NOT equal: MuPDF cuts slanted edges at the canvas border with truncating integer steps, which moves the rest of the edge.

Skipping an object can change another one in one way only.  MuPDF (source/fitz/image.c, fz_get_pixmap_from_image /
fz_find_image_tile) keeps the decoded copy of an image under (image pointer, subsampling, part of the image), and a
later use of the SAME image takes a kept finer or whole copy instead of making its own.  So a view is admitted when,
for every image it draws, either
* the view draws the image's first use on the page and no other, or
* every use of the image on the page asks for the same copy: one subsampling, and the whole image.
A view that draws an image of the first kind starts from, and leaves, an empty store: the full raster that follows then
starts where the region started.
``get_bboxlog`` cannot tell: it neither names the image nor reports the image masks used as clips.
Images inside a tiling pattern count as used all over the pattern's area and never as whole.  Images inside Type 3
glyphs are not seen here at all: a page that draws one is refused.  Transparency groups are not followed (one dense page
has 64,157 of them): in a PDF the box of a group around an image is the image's own box, or a form's box that is applied
again as a clip inside the group (source/pdf/pdf-op-run.c), so no group narrows an image unseen.  PDF pages only.
Evidence and limits: plans/u3-region-first-design.md.
"""
from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import fitz

from model.color_profile import safe_to_fitz_colorspace

mu: Any = fitz.mupdf
Box = tuple[float, float, float, float]
_INF: Box = (-math.inf, -math.inf, math.inf, math.inf)
_MARGIN = 4  # device px around the view that are drawn too


@dataclass(frozen=True)
class ImageUse:
    image: int
    size: tuple[int, int]
    ctm: tuple[float, float, float, float, float, float]
    clip: Box  # page units; the boxes of the active clips
    box: fitz.Rect
    in_tile: bool = False


@dataclass(frozen=True)
class RegionPixels:
    """``pixmap`` holds the page's device pixels ``box`` = (x0, y0, x1, y1), in the profile's own colour space."""

    pixmap: fitz.Pixmap
    box: tuple[int, int, int, int]


def _meet(a: Box, b: Any) -> Box:
    return (max(a[0], b.x0), max(a[1], b.y0), min(a[2], b.x1), min(a[3], b.y1))


class _Uses(mu.FzDevice2):  # type: ignore[misc]
    def __init__(self, text: bool = False) -> None:
        super().__init__()
        self.uses: list[ImageUse] = []
        self.clips: list[Box] = [_INF]
        self.tiles: list[fitz.Rect] = []
        self.type3 = False
        self.text = text
        for name in ("fill_image", "fill_image_mask", "clip_image_mask", "clip_path", "clip_stroke_path", "clip_text",
                     "clip_stroke_text", "pop_clip", "begin_mask", "begin_tile", "end_tile"):
            getattr(self, "use_virtual_" + name)()
        self._watch_text(text)

    def _add(self, image: Any, ctm: Any) -> Any:
        box = mu.ll_fz_transform_rect(mu.fz_unit_rect, ctm)
        where = self.tiles[0] if self.tiles else fitz.Rect(box.x0, box.y0, box.x1, box.y1)
        self.uses.append(ImageUse(int(image.this), (image.w, image.h), (ctm.a, ctm.b, ctm.c, ctm.d, ctm.e, ctm.f),
                                  self.clips[-1], where, bool(self.tiles)))
        return box

    def _push(self, *boxes: Any) -> None:
        clip = self.clips[-1]
        for box in boxes:
            clip = _meet(clip, box)
        self.clips.append(clip)

    def fill_image(self, _ctx: Any, image: Any, ctm: Any, *_rest: Any) -> None:
        self._add(image, ctm)

    def fill_image_mask(self, _ctx: Any, image: Any, ctm: Any, *_rest: Any) -> None:
        self._add(image, ctm)

    def clip_image_mask(self, _ctx: Any, image: Any, ctm: Any, scissor: Any) -> None:
        self._push(self._add(image, ctm), scissor)

    def clip_path(self, _ctx: Any, path: Any, _even_odd: Any, ctm: Any, scissor: Any) -> None:
        self._push(mu.ll_fz_bound_path(path, None, ctm), scissor)

    def clip_stroke_path(self, _ctx: Any, path: Any, stroke: Any, ctm: Any, scissor: Any) -> None:
        self._push(mu.ll_fz_bound_path(path, stroke, ctm), scissor)

    def clip_text(self, _ctx: Any, text: Any, ctm: Any, scissor: Any) -> None:
        self._note_fonts(text)
        self._push(mu.ll_fz_bound_text(text, None, ctm), scissor)

    def clip_stroke_text(self, _ctx: Any, text: Any, stroke: Any, ctm: Any, scissor: Any) -> None:
        self._note_fonts(text)
        self._push(mu.ll_fz_bound_text(text, stroke, ctm), scissor)

    def begin_mask(self, _ctx: Any, area: Any, *_rest: Any) -> None:
        self._push(area)  # stays after ``end_mask``: a soft mask is popped like a clip

    def begin_tile(self, _ctx: Any, area: Any, _view: Any, _xstep: Any, _ystep: Any, ctm: Any, *_rest: Any) -> int:
        box = mu.ll_fz_transform_rect(area, ctm)
        self._watch_text(True)
        self.tiles.append(fitz.Rect(box.x0, box.y0, box.x1, box.y1))
        return 0  # not cached: play the content

    def end_tile(self, _ctx: Any) -> None:
        self.tiles.pop()
        self._watch_text(self.text or bool(self.tiles))

    def fill_text(self, _ctx: Any, text: Any, *_rest: Any) -> None:
        self._note_fonts(text)

    def stroke_text(self, _ctx: Any, text: Any, *_rest: Any) -> None:
        self._note_fonts(text)

    def _watch_text(self, on: bool) -> None:
        self.use_virtual_fill_text(on)
        self.use_virtual_stroke_text(on)

    def _note_fonts(self, text: Any) -> None:
        span = text.head
        while span and not self.type3:
            self.type3 = bool(mu.ll_fz_font_t3_procs(span.font))
            span = span.next

    def pop_clip(self, _ctx: Any) -> None:
        if len(self.clips) > 1:
            self.clips.pop()


def image_uses(page: fitz.Page, listing: fitz.DisplayList) -> tuple[list[ImageUse], bool]:
    """The uses in drawing order (page units), and whether the page draws a Type 3 glyph.

    Looking at every text object costs 50-100 ms on a dense page, so the page's font table answers for the page;
    it does not cover pattern cells (their text is looked at) or annotations (played once more on their own)."""
    def run(text: bool, play: Callable[[_Uses], None]) -> _Uses:
        device = _Uses(text)
        play(device)
        mu.fz_close_device(device)
        return device

    def recording(device: _Uses) -> None:
        mu.fz_run_display_list(listing.this, device, mu.FzMatrix(), mu.FzRect(mu.FzRect.Fixed_INFINITE), mu.FzCookie())

    def annotations(device: _Uses) -> None:
        fz_page = page.this.super() if isinstance(page.this, mu.PdfPage) else page.this
        mu.fz_run_page_annots(fz_page, device, mu.FzMatrix(), mu.FzCookie())
        mu.fz_run_page_widgets(fz_page, device, mu.FzMatrix(), mu.FzCookie())

    found = run(False, recording)
    type3 = (found.type3 or any(font[2] == "Type3" for font in page.get_fonts(full=True))
             or run(True, annotations).type3)
    return found.uses, type3


def _subsampling(use: ImageUse, scale: float) -> set[int]:
    """The factor(s) MuPDF may pick: the drawn size is taken a pixel either way (rounding, grid fitting)."""
    a, b, c, d = use.ctm[:4]
    found = set()
    for slack in (-1, 1):
        w = min(int(max(0.0, math.hypot(a, b) * scale + slack)), use.size[0])
        h = min(int(max(0.0, math.hypot(c, d) * scale + slack)), use.size[1])
        factor = 0
        while (w > 0 and h > 0 and factor < 6
               and use.size[0] >> (factor + 1) >= w + 2 and use.size[1] >> (factor + 1) >= h + 2):
            factor += 1
        found.add(factor)
    return found


def _takes_whole_image(use: ImageUse, canvas: fitz.Rect) -> bool:
    """``fz_default_image_decode`` reads the whole image when 90 % of it is needed; 95 % is asked here."""
    if use.in_tile:
        return False
    x0, y0, x1, y1 = _meet(use.clip, canvas)
    if x0 >= x1 or y0 >= y1:
        return False
    back = fitz.Matrix(*use.ctm)
    if back.invert():
        return True
    part = fitz.Rect(x0, y0, x1, y1) * back & fitz.Rect(0, 0, 1, 1)
    return bool(not part.is_empty and part.width * part.height >= 0.95)


def order_free_images(uses: list[ImageUse], scale: float, canvas: fitz.Rect) -> set[int]:
    """Images of which every use on the page asks for one and the same copy."""
    groups: dict[int, list[ImageUse]] = {}
    for use in uses:
        groups.setdefault(use.image, []).append(use)
    return {image for image, group in groups.items()
            if len(set().union(*(_subsampling(u, scale) for u in group))) == 1
            and all(_takes_whole_image(u, canvas) for u in group)}


def view_is_safe(uses: list[ImageUse], free: set[int], view: fitz.Rect) -> bool:
    """``view`` in page units.  A box within a point of the view counts as drawn.

    An image that is not order-free may be drawn at its first use on the page only.  Drawn after a skipped use, it could
    miss the copy that use leaves; drawn twice, it could leave the later copy to the first use of the full raster."""
    near = view + (-1, -1, 1, 1)
    used: set[int] = set()
    for use in uses:
        if use.image in free:
            continue
        if use.image in used and use.box.intersects(near):
            return False
        used.add(use.image)
    return True


def _replay(listing: fitz.DisplayList, scale: float, whole: Any, box: fitz.IRect, colorspace: fitz.Colorspace) -> fitz.Pixmap:
    # The canvas is made as PyMuPDF makes it for a page (JM_pixmap_from_display_list).  One made with
    # fitz.Pixmap(colorspace, irect) converts colours differently (pure red became 237,30,36).
    canvas = mu.fz_new_pixmap_with_bbox(colorspace.this, whole, mu.FzSeparations(), 0)
    mu.fz_clear_pixmap_with_value(canvas, 255)
    device = mu.fz_new_draw_device(mu.FzMatrix(scale, 0, 0, scale, 0, 0), canvas)
    # The replay runs with the identity: the recorded boxes, and this one, are page units.
    scissor = mu.FzRect((box.x0 - _MARGIN) / scale, (box.y0 - _MARGIN) / scale,
                        (box.x1 + _MARGIN) / scale, (box.y1 + _MARGIN) / scale)
    try:
        mu.fz_run_display_list(listing.this, device, mu.FzMatrix(), scissor, mu.FzCookie())
    finally:
        mu.fz_close_device(device)
    out = fitz.Pixmap(colorspace, box, False)
    out.copy(fitz.Pixmap("raw", canvas), box)
    return out


def rasterize_region(page: fitz.Page, listing: fitz.DisplayList, scale: float, view_px: tuple[int, int, int, int],
                     color_profile: str) -> RegionPixels | None:
    """The page's device pixels inside ``view_px`` at ``scale``; ``None`` = not provably equal, render the full page.

    ``listing`` is the recording of ``page`` with annotations.  The box is cut to the page's own raster."""
    if not page.parent.is_pdf:
        return None
    matrix = mu.FzMatrix(scale, 0, 0, scale, 0, 0)
    whole = mu.fz_round_rect(mu.fz_transform_rect(mu.fz_bound_display_list(listing.this), matrix))
    box = fitz.IRect(max(view_px[0], whole.x0), max(view_px[1], whole.y0),
                     min(view_px[2], whole.x1), min(view_px[3], whole.y1))
    if box.x0 >= box.x1 or box.y0 >= box.y1:
        return None
    uses, type3 = image_uses(page, listing)
    free, view = order_free_images(uses, scale, page.rect), fitz.Rect(box) / scale
    if type3 or not view_is_safe(uses, free, view):
        return None
    # MuPDF may draw such an image differently once a copy of it is kept, even the one its own first use left (a full
    # page drawn twice can differ).  So this raster, and the full one after it, both start without copies.
    ordered = any(use.image not in free and use.box.intersects(view + (-1, -1, 1, 1)) for use in uses)
    if ordered:
        fitz.TOOLS.store_shrink(100)
    pixmap = _replay(listing, scale, whole, box, safe_to_fitz_colorspace(color_profile))
    if ordered:
        fitz.TOOLS.store_shrink(100)
    return RegionPixels(pixmap, (box.x0, box.y0, box.x1, box.y1))
