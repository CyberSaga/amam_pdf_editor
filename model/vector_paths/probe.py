"""B7 D8 (plan b7-gs-lw-lc): the real page decides whether a click lands on ink; a same-box probe says whose ink it is.

``PageInk`` is built from the live page on the thread that owns the document: a MuPDF display list of the page
(annotations excluded: they are not vector rows) and a private one-page probe document whose MediaBox, CropBox and
Rotate are the real page's, so MuPDF maps both to the same device grid (checked: transformation matrix and page rect
equal, else the probe is off).  Both are rendered with the same matrix and the same clip, so their pixels line up
one to one; the clip MuPDF applies (it also culls geometry far outside the clip) acts on both alike.

A click:
1. renders the real page into the click square (tolerance plus a pad for stroke reach) on a transparent background.
   Ink = a pixel anything painted (alpha above 0): a white fill is ink, bare paper is not.  No ink near the click:
   nothing is selected, whatever any other test says (the gate covers every row).
2. probes broad-phase candidates topmost first: the row alone, black, its own pen and path bytes, under ``cm`` = its
   paint-time CTM, at the fill and stroke alpha of its paint row (6c, design 2.4: one private ExtGState resource per
   distinct alpha pair; an unknown alpha draws opaque, C-5; an opaque row draws no ``gs``, today's bytes).  The first
   row whose own ink meets the real ink near the click wins.  A row the probe cannot draw keeps the bytes-only test
   (still behind the gate).

The probe document is never saved and is not the live handle: a probe can neither dirty nor reflow the user's file.
Model layer: no Qt.  PyMuPDF is not thread-safe: one lock around every render here.
"""

from __future__ import annotations

import hashlib
import logging
import math
import threading
from collections.abc import Sequence
from typing import Any

import numpy as np

from model.text_commit.transforms import page_visual_frame_or_none
from model.vector_paths.scan import PAINT_NAMES, VectorIndex
from utils.pdf_object_source import xref_set_key_exact

logger = logging.getLogger(__name__)

ZOOM = 4  # device pixels per pt (288 dpi), the grid of both renders up to ZOOM_TOLERANCE
ZOOM_TOLERANCE = 6.0  # pt; a wider click (a zoomed-out view) renders at ZOOM * ZOOM_TOLERANCE / tolerance, so the
# click square stays 48 px wide: still finer than the screen, whose own tolerance is 3 px
MAX_TOLERANCE = 30.0  # pt: the widest click the view asks (3 px at the 0.1 render-scale floor); wider is gated at it.
# Measured 11-30 on the CAD page (plan vector-delete-ui step 4): a 30 pt click 58 ms median, 107 ms max (the click
# deadline, limits.CLICK_DEADLINE_S, bounds the walk after the render).
MAX_PAD = 16.0  # pt; stroke reach beyond this is culled alike in both renders (a far miter spike can be missed)
VISIBLE = 8  # of 255: a smaller change is not ink.  Faint edge coverage of the same path differs between a clipped
# and a full-page render by a level or two (a hairline measured 11-30: alpha 1 on the page, 0 in a clip), and the
# viewer's own tiles are clipped renders, so sub-visible pixels are not stable evidence either way.
_NUMBER_LIMIT = 2147483648.0  # MuPDF mis-reads a real at or beyond 2**31 (scan._MUPDF_REAL_LIMIT)
_FILL_ONLY = frozenset({"f", "F", "f*"})

_lock = threading.Lock()


def _num(value: float) -> bytes | None:
    """A PDF real MuPDF reads back to the same float32 (fixed point, never an exponent)."""
    v = np.float32(value)
    if not np.isfinite(v) or abs(float(v)) >= _NUMBER_LIMIT:
        return None
    return np.format_float_positional(v, unique=True, trim="0").encode("ascii")


def _box(values: Sequence[float]) -> bytes | None:
    parts = [_num(float(v)) for v in values]
    if any(p is None for p in parts):
        return None
    return b"[" + b" ".join(parts) + b"]"  # type: ignore[arg-type]


_PROBE_EXTGSTATE = 5  # the probe page's one indirect /ExtGState dictionary (C-3): alpha resources go in there


def _probe_pdf(media: bytes, crop: bytes, rotate: int) -> bytes:
    """One page with the real page's boxes, its own (empty) /Contents stream and an empty indirect /ExtGState
    dictionary (object ``_PROBE_EXTGSTATE``) the alpha resources are added to, never the page object (C-3)."""
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox " + media + b" /CropBox " + crop
        + b" /Rotate %d /Resources << /ExtGState %d 0 R >> /Contents 4 0 R >>" % (rotate, _PROBE_EXTGSTATE),
        b"<< /Length 0 >>\nstream\n\nendstream",
        b"<< >>",
    ]
    out = bytearray(b"%PDF-1.7\n")
    offsets = []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += b"%d 0 obj\n%s\nendobj\n" % (number, body)
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    out += b"".join(b"%010d 00000 n \n" % offset for offset in offsets)
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objects) + 1, xref)
    return bytes(out)


class PageInk:
    """The real page's ink and a probe on the same grid, for one page at one content revision (see module doc)."""

    def __init__(self, page: Any, streams: Sequence[bytes]) -> None:
        import fitz

        self.streams: tuple[bytes, ...] = tuple(streams)
        self.digests = tuple(hashlib.sha256(s).digest() for s in self.streams)
        self.last_probe_count = 0  # distinct renders the last click made (identical rows share one)
        # this click's verdicts by (paint id, probe content): identical rows render once
        self.seen: dict[tuple[int, bytes], bool] = {}
        # (fill alpha, stroke alpha) -> the probe page's ExtGState name drawing it; written lazily under the lock,
        # kept for the life of this ink (design 2.4)
        self.alpha_names: dict[tuple[float, float], bytes] = {}
        self._pending: dict[bytes, bytes] = {}  # name -> state, written into the probe page by the next render
        with _lock:
            self._list = page.get_displaylist(annots=False)
        self._rect = fitz.Rect(page.rect)
        # not ``page.rotation_matrix``: on a rotated page it leaves /UserUnit out and takes the unclipped CropBox
        frame = page_visual_frame_or_none(page)
        self._rotation = fitz.Matrix(page.rotation_matrix if frame is None else frame.quarter_turn)
        self._probe: tuple[Any, Any, int] | None = None
        mb = page.mediabox
        cb = page.cropbox  # PyMuPDF flips it against the MediaBox; the PDF value is restored here
        media = _box((mb.x0, mb.y0, mb.x1, mb.y1))
        crop = _box((cb.x0, mb.y1 - cb.y1, cb.x1, mb.y1 - cb.y0))
        # MuPDF draws nothing for a page whose only path lies outside the page box, while the same path beside any other
        # content is drawn into the edge pixel (measured 11-30: 90.15 40 4 20 re f, CropBox x1 90.13): an empty white
        # fill at the CropBox centre gives every probe the real page's "other content", and paints no pixel itself.
        centre = _box(((cb.x0 + cb.x1) / 2, mb.y1 - (cb.y0 + cb.y1) / 2))
        self._anchor = b"q 1 g %s 0 0 re f Q\n" % centre[1:-1] if centre is not None else b""
        if media is not None and crop is not None:
            doc = fitz.open(stream=_probe_pdf(media, crop, int(page.rotation)), filetype="pdf")
            probe_page = doc[0]
            if (tuple(probe_page.transformation_matrix) == tuple(page.transformation_matrix)
                    and tuple(probe_page.rect) == tuple(page.rect)
                    and tuple(probe_page.rotation_matrix) == tuple(page.rotation_matrix)):
                self._probe = (doc, probe_page, probe_page.get_contents()[0])
            else:
                logger.debug("probe page grid differs from page %s: the probe is off", page.number)
                doc.close()
        # what this object keeps beyond the index: the streams, and the display list (measured below)
        self.nbytes = sum(len(s) for s in self.streams) * 3

    def alpha_operator(self, index: VectorIndex, i: int) -> bytes | None:
        """``/Ak gs `` drawing row ``i`` at its paint row's alphas; ``b""`` when both are 1 (or unknown: C-5 keeps the
        opaque probe); None when an alpha cannot be written.  A new pair gets its name here and its resource is
        written into the probe page by the next render (under the probe lock)."""
        fill, stroke = _row_alphas(index, i)
        if fill == 1.0 and stroke == 1.0:
            return b""
        name = self.alpha_names.get((fill, stroke))
        if name is None:
            ca, cas = _num(fill), _num(stroke)
            if ca is None or cas is None:
                return None
            name = b"/A%d" % len(self.alpha_names)
            self.alpha_names[(fill, stroke)] = name
            self._pending[name] = b"<</ca %s /CA %s>>" % (ca, cas)
        return name + b" gs "

    def begin_click(self) -> None:
        """A new click: one render cache and count for all of its passes (the click deadline bounds them, D9)."""
        self.last_probe_count = 0
        self.seen = {}

    @property
    def can_probe(self) -> bool:
        return self._probe is not None

    def region(self, px: float, py: float, tol: float, pad: float) -> Region | None:
        """The real ink near the unrotated page point (px, py); None when the click square leaves the page."""
        import fitz

        q = fitz.Point(px, py) * self._rotation  # the displayed page, the space of both renders
        if not (math.isfinite(q.x) and math.isfinite(q.y)):
            return None
        z = float(ZOOM) if tol <= ZOOM_TOLERANCE else ZOOM * ZOOM_TOLERANCE / tol
        ix0, ix1 = math.floor(z * (q.x - tol)), math.floor(z * (q.x + tol))
        iy0, iy1 = math.floor(z * (q.y - tol)), math.floor(z * (q.y + tol))
        k = math.ceil(z * max(0.0, min(pad, MAX_PAD))) + 1
        page_w, page_h = math.ceil(z * self._rect.width - 1e-3), math.ceil(z * self._rect.height - 1e-3)
        cx0, cy0 = max(ix0 - k, 0), max(iy0 - k, 0)
        cx1, cy1 = min(ix1 + k + 1, page_w), min(iy1 + k + 1, page_h)
        if cx0 >= cx1 or cy0 >= cy1:
            return None
        clip = fitz.Rect(cx0 / z, cy0 / z, cx1 / z, cy1 / z)
        with _lock:
            pix = self._list.get_pixmap(matrix=fitz.Matrix(z, z), clip=clip, alpha=True)
        if tuple(pix.irect) != (cx0, cy0, cx1, cy1) or pix.n != 4:
            return None
        rgba = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.stride)[:, : 4 * pix.width]
        alpha = rgba.reshape(pix.height, pix.width, 4)[:, :, 3]
        real = alpha >= VISIBLE  # painted: a white fill counts, paper and sub-visible coverage do not
        xs = np.arange(cx0, cx1, dtype=np.float64)
        ys = np.arange(cy0, cy1, dtype=np.float64)
        if tol == 0:
            near = (np.floor(z * q.y) == ys)[:, None] & (np.floor(z * q.x) == xs)[None, :]
        else:
            dx = np.maximum(np.maximum(xs / z - q.x, q.x - (xs + 1) / z), 0.0)
            dy = np.maximum(np.maximum(ys / z - q.y, q.y - (ys + 1) / z), 0.0)
            near = dx[None, :] ** 2 + dy[:, None] ** 2 < tol * tol  # a pixel that only touches the circle is out
        return Region(self, clip, (cx0, cy0, cx1, cy1), real, near, z, alpha == 255)

    def _render_row(
        self, content: bytes, clip: Any, irect: tuple[int, int, int, int], zoom: float,
    ) -> tuple[np.ndarray, np.ndarray] | None:
        """(ink over paint, ink over paper) of the row alone: black on white, and its coverage on transparent paper.
        MuPDF rounds faint edge coverage differently in the two (measured 11-30), and each matches the real page
        where the page beneath is painted or bare respectively."""
        import fitz

        assert self._probe is not None
        doc, page, xref = self._probe
        with _lock:
            try:
                while self._pending:  # new alpha resources go into the probe's own ExtGState dictionary (C-3)
                    name, state = next(iter(self._pending.items()))
                    xref_set_key_exact(doc, _PROBE_EXTGSTATE, name[1:].decode("ascii"), state.decode("ascii"))
                    del self._pending[name]
                doc.update_stream(xref, content)
                grey = page.get_pixmap(matrix=fitz.Matrix(zoom, zoom), clip=clip, colorspace=fitz.csGRAY, alpha=False)
                cover = page.get_pixmap(matrix=fitz.Matrix(zoom, zoom), clip=clip, colorspace=fitz.csGRAY, alpha=True)
            except Exception as exc:  # noqa: BLE001 - MuPDF errors vary by build; the caller keeps the old test
                logger.debug("ink probe failed: %s", exc)
                return None
        if tuple(grey.irect) != irect or grey.n != 1 or tuple(cover.irect) != irect or cover.n != 2:
            return None
        over_paint = np.frombuffer(grey.samples, dtype=np.uint8).reshape(grey.height, grey.stride)[:, : grey.width] <= 255 - VISIBLE
        over_paper = np.frombuffer(cover.samples, dtype=np.uint8).reshape(cover.height, cover.stride)[:, 1 : 2 * cover.width : 2] >= VISIBLE
        return over_paint, over_paper


class Region:
    """The real ink near one click (``ink``: bool per device pixel of ``irect``)."""

    def __init__(
        self, owner: PageInk, clip: Any, irect: tuple[int, int, int, int], painted: np.ndarray, near: np.ndarray,
        zoom: float, opaque: np.ndarray,
    ) -> None:
        self.owner, self.clip, self.irect, self.painted, self.near, self.zoom = owner, clip, irect, painted, near, zoom
        self.opaque = opaque  # fully covered pixels: a row's ink there shows as a blend, elsewhere as coverage
        self.ink = painted & near

    def any(self) -> bool:
        return bool(self.ink.any())

    def row_meets_ink(self, index: VectorIndex, i: int) -> bool | None:
        """True when row ``i`` alone inks a pixel that is real ink near the click; None when it cannot be drawn.

        A row with a round-cap dot (``x y m h``) is the exception: MuPDF bounds such a path without its dots and culls
        it from any clipped render whose clip misses the rest of the path (measured 11-30; a full-page render draws
        the dot when the path has another segment).  The real clip render cannot show that dot, so the probe draws
        each stored dot as a zero-length ``m l`` (drawn under any clip, same pen and CTM) and its own ink near the
        click decides; rows above it were probed first."""
        if not self.owner.can_probe:
            return None
        alpha = self.owner.alpha_operator(index, i)
        if alpha is None:
            return None
        content = _content(index, i, self.owner.streams, alpha)
        if content is None:
            return None
        dots = _dot_content(index, i, alpha)
        if dots is None:
            return None
        key = (_paint_id(index, i), content + dots)
        known = self.owner.seen.get(key)
        if known is not None:
            return known
        self.owner.last_probe_count += 1
        found = self._meets(content, dots)
        if found is not None:
            self.owner.seen[key] = found
        return found

    def _meets(self, content: bytes, dots: bytes) -> bool | None:
        rendered = self.owner._render_row(
            self.owner._anchor + content + dots, self.clip, self.irect, self.zoom,
        )
        if rendered is None:
            return None
        over_paint, over_paper = rendered
        # where the page beneath is fully painted the row shows as a blend (read on white), elsewhere as coverage
        own = np.where(self.opaque, over_paint, over_paper)
        if dots:  # the real render cannot show the dot: its own ink near the click decides
            return bool((own & self.near).any())
        return bool((own & self.ink).any())


def _pen_operators(index: VectorIndex, i: int) -> bytes | None:
    pen_id = int(index.pen_id[i])
    if pen_id < 0:
        return b""
    pen = index.pens[pen_id]
    count = int(pen["dash_count"])
    numbers = [_num(float(pen["width"])), _num(float(pen["miter"])), _num(float(pen["dash_phase"]))]
    dash = [_num(float(v)) for v in pen["dash"][:count]]
    if any(n is None for n in (*numbers, *dash)):
        return None
    width, miter, phase = numbers
    return b"%s w %d J %d j %s M [%s] %s d " % (
        width, int(pen["cap"]), int(pen["join"]), miter, b" ".join(dash), phase,  # type: ignore[arg-type]
    )


def _paint_id(index: VectorIndex, i: int) -> int:
    """Row ``i``'s paint id; -1 for an index without a paint table per row (built by hand, or before schema 4)."""
    if len(index.paint_id) != len(index.paths) or not len(index.paints):
        return -1
    return int(index.paint_id[i])


def _row_alphas(index: VectorIndex, i: int) -> tuple[float, float]:
    """(fill alpha, stroke alpha) the probe draws row ``i`` at: its paint row's values (float32), an unknown (NaN) or
    missing one drawn as 1 (C-5: unknown alpha keeps today's opaque probe)."""
    k = _paint_id(index, i)
    if not 0 <= k < len(index.paints):
        return 1.0, 1.0
    paint = index.paints[k]
    fill, stroke = float(paint["fill_alpha"]), float(paint["stroke_alpha"])
    return (fill if math.isfinite(fill) else 1.0), (stroke if math.isfinite(stroke) else 1.0)


def _content(index: VectorIndex, i: int, source: tuple[bytes, ...], alpha: bytes = b"") -> bytes | None:
    """``q <ctm> cm 0 G 0 g <alpha gs> <pen> <the row's own path bytes and paint> Q``: the probe page has the real
    boxes, so the row's paint-time CTM (PDF user space) is all the transform it needs.  ``alpha``: the row's
    ``/Ak gs `` (``PageInk.alpha_operator``), ``b""`` for an opaque row (today's bytes)."""
    row = index.paths[i]
    start, end = int(row["path_start"]), int(row["paint_end"])
    gstart = index.streams["global_start"]
    sid = int(np.searchsorted(gstart, start, side="right")) - 1
    if not 0 <= sid < len(source):
        return None
    base = int(gstart[sid])
    buf = source[sid]
    if not (0 <= start - base <= end - base <= len(buf)):
        return None
    pen = _pen_operators(index, i)
    if pen is None:
        return None
    cm = [_num(float(v)) for v in row["ctm"]]
    if any(v is None for v in cm):
        return None
    return b"q %s cm 0 G 0 g %s%s\n%s\nQ" % (b" ".join(cm), alpha, pen, buf[start - base : end - base])  # type: ignore[arg-type]


def _dot_content(index: VectorIndex, i: int, alpha: bytes = b"") -> bytes | None:
    """The stored round-cap dots of row ``i`` as zero-length strokes in its user space (b"" without dots), drawn
    under ``alpha`` (the row's ``/Ak gs ``, as in :func:`_content`)."""
    dots = index.dots
    if not len(dots):
        return b""
    cache = index.__dict__.setdefault("_query_cache", {})
    order = cache.get("dot_order")
    if order is None:
        order = cache["dot_order"] = np.argsort(dots["path"], kind="stable")
        cache["dot_keys"] = dots["path"][order]
    keys = cache["dot_keys"]
    lo, hi = int(np.searchsorted(keys, i, "left")), int(np.searchsorted(keys, i, "right"))
    if lo == hi:
        return b""
    from model.pdf_content_ops import affine_concat

    m0, m1, m2, m3, m4, m5 = (float(v) for v in index.paths[i]["ctm"])
    a, b, c, d, e, f = affine_concat((m0, m1, m2, m3, m4, m5), index.frame)  # user -> page
    det = a * d - b * c
    if not math.isfinite(det) or det == 0:
        return None
    pen = _pen_operators(index, i)
    cm = [_num(float(v)) for v in index.paths[i]["ctm"]]
    if pen is None or any(v is None for v in cm):
        return None
    parts = []
    for k in order[lo:hi]:
        px, py = float(dots["x"][k]) - e, float(dots["y"][k]) - f
        ux, uy = _num((d * px - c * py) / det), _num((a * py - b * px) / det)
        if ux is None or uy is None:
            return None
        parts.append(b"%s %s m %s %s l" % (ux, uy, ux, uy))
    return b"\nq %s cm 0 G %s%s%s S\nQ" % (b" ".join(cm), alpha, pen, b" ".join(parts))  # type: ignore[arg-type]


def probeable(index: VectorIndex, rows: np.ndarray, stroke_known: np.ndarray) -> np.ndarray:
    """Bool per row in ``rows``: the probe can draw it.  Fill-only rows need no pen; a stroking row needs a known one.
    A clipped, impure or stream-spanning row keeps the bytes-only test (its own bytes are not the ink the page draws)."""
    from model.vector_paths.scan import PathFlag

    flags = index.paths["flags"][rows].astype(np.int64)
    blocked = int(PathFlag.CLIPPED | PathFlag.IMPURE | PathFlag.SPANS_STREAMS | PathFlag.CTM_SINGULAR)
    paint = index.paths["paint"][rows].astype(np.int64)
    fill_only = np.array([name in _FILL_ONLY for name in PAINT_NAMES], dtype=bool)[paint]
    return ((flags & blocked) == 0) & (fill_only | stroke_known[rows])


def matches(index: VectorIndex, ink: PageInk, extgstate_digest: bytes | None = None) -> bool:
    """The ink object was built from the very streams this index was scanned from and, when ``extgstate_digest`` (the
    live page's ExtGState table digest) is given, the index was scanned with that table (R9).  False = no ink: the
    click keeps the bytes-only test."""
    if not (len(ink.digests) == len(index.stream_digests) and ink.digests == tuple(index.stream_digests)):
        return False
    if extgstate_digest is not None and bytes(extgstate_digest) != bytes(index.extgstate_digest):
        logger.info("page ink: the index's ExtGState table digest differs from the page's; clicks keep the bytes-only test")
        return False
    return True
