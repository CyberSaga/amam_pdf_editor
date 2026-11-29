"""B7 P1 (plan b7-gs-lw-lc D6): ask MuPDF whether one index row puts ink under a click.

The row alone is drawn on a private one-page in-memory document, black on white, opaque, with no ExtGState: ``cm``
for the row's paint-time CTM composed with the page frame, the row's pen operators from the pen table, then the row's
own path bytes (``path_start`` .. ``paint_end``, the paint operator included).  The page is rendered into a few
pixels around the click; any non-white pixel within the tolerance is ink.  One document per process (a scan child
gets its own), never saved, never the live handle: a probe can neither dirty nor reflow the user's document.

Pixels are ``1 / ZOOM`` pt in unrotated page space.  The probe shifts the click by a whole number of pixels, so its
pixel grid is the grid of the real page rendered at ``ZOOM``.  Tolerance 0 means the one pixel holding the click
(``floor``); a positive tolerance adds every pixel whose square comes within it.

Model layer: no Qt.  PyMuPDF is not thread-safe, so the document is used under one lock.
"""

from __future__ import annotations

import logging
import math
import threading
from typing import Any

import numpy as np

from model.pdf_content_ops import affine_concat
from model.vector_paths.scan import PAINT_NAMES, VectorIndex

logger = logging.getLogger(__name__)

ZOOM = 4  # 288 dpi: 0.04 ms per probe measured on 11-29 (plan D6)
MAX_TOLERANCE = 256.0  # pt; a larger click radius keeps the old geometric test
_SIZE = 2048.0  # the probe page (pt); the click lands near its centre, the widened clip must stay on it
_CENTRE = _SIZE / 2.0
_NUMBER_LIMIT = 2147483648.0  # MuPDF mis-reads a real at or beyond 2**31 (scan._MUPDF_REAL_LIMIT)
_FILL_ONLY = frozenset({"f", "F", "f*"})

_lock = threading.Lock()
_probe: tuple[Any, Any, int] | None = None  # (document, page, contents xref)


def _minimal_pdf() -> bytes:
    """One page with its own (empty) /Contents stream: the probe never sets a key (the exact-write guard)."""
    size = b"%d" % int(_SIZE)
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 " + size + b" " + size + b"] /Resources << >> /Contents 4 0 R >>",
        b"<< /Length 0 >>\nstream\n\nendstream",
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


def _document() -> tuple[Any, Any, int]:
    global _probe
    if _probe is None:
        import fitz

        doc = fitz.open(stream=_minimal_pdf(), filetype="pdf")
        page = doc[0]
        _probe = (doc, page, page.get_contents()[0])
    return _probe


def _num(value: float) -> bytes | None:
    """A PDF real MuPDF reads back to the same float32 (fixed point, never an exponent)."""
    v = np.float32(value)
    if not np.isfinite(v) or abs(float(v)) >= _NUMBER_LIMIT:
        return None
    return np.format_float_positional(v, unique=True, trim="0").encode("ascii")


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


def _content(index: VectorIndex, i: int, source: tuple[bytes, ...], shift: tuple[float, float]) -> bytes | None:
    row = index.paths[i]
    start, end = int(row["path_start"]), int(row["paint_end"])
    gstart = index.streams["global_start"]
    sid = int(np.searchsorted(gstart, start, side="right")) - 1
    base = int(gstart[sid])
    buf = source[sid]
    if not (0 <= start - base <= end - base <= len(buf)):
        return None
    pen = _pen_operators(index, i)
    if pen is None:
        return None
    probe_frame = (1.0, 0.0, 0.0, -1.0, 0.0, _SIZE)  # the probe page's own user -> page map (an involution)
    a, b, c, d, e, f = (float(v) for v in row["ctm"])
    total = affine_concat(affine_concat((a, b, c, d, e, f), index.frame), (1.0, 0.0, 0.0, 1.0, *shift))
    cm = [_num(v) for v in affine_concat(total, probe_frame)]
    if any(v is None for v in cm):
        return None
    return b"q %s cm 0 G 0 g %s\n%s\nQ" % (b" ".join(cm), pen, buf[start - base : end - base])  # type: ignore[arg-type]


def probeable(index: VectorIndex, rows: np.ndarray, stroke_known: np.ndarray) -> np.ndarray:
    """Bool per row in ``rows``: the probe can draw it (D6).  Fill-only rows need no pen; a stroking row needs a known
    one.  A clipped, impure or stream-spanning row keeps the old test (its own bytes are not the ink the page draws)."""
    from model.vector_paths.scan import PathFlag

    flags = index.paths["flags"][rows].astype(np.int64)
    blocked = int(PathFlag.CLIPPED | PathFlag.IMPURE | PathFlag.SPANS_STREAMS | PathFlag.CTM_SINGULAR)
    paint = index.paths["paint"][rows].astype(np.int64)
    fill_only = np.array([name in _FILL_ONLY for name in PAINT_NAMES], dtype=bool)[paint]
    return ((flags & blocked) == 0) & (fill_only | stroke_known[rows])


def ink(
    index: VectorIndex, i: int, source: tuple[bytes, ...], px: float, py: float, tol: float, reach: float,
) -> bool | None:
    """True when row ``i`` alone puts ink within ``tol`` of (px, py) (unrotated page space); None when it cannot say.

    ``reach`` (page space) bounds how far from its own geometry the row can ink (cap corners, miter spikes).  The
    render clip is widened by it: MuPDF drops a segment, and the join at its end, when the segment lies farther than
    about half the line width outside the clip (measured 11-29: a miter spike 8 pt from its vertex renders white into a
    2 pt clip and black into a 12 pt one).  Only the pixels near the click are read."""
    if not (math.isfinite(px) and math.isfinite(py) and math.isfinite(reach) and reach + tol < _CENTRE - 2):
        return None  # the widened clip would leave the probe page
    kx, ky = round(ZOOM * (_CENTRE - px)), round(ZOOM * (_CENTRE - py))
    ix0, ix1 = math.floor(ZOOM * (px - tol)), math.floor(ZOOM * (px + tol))
    iy0, iy1 = math.floor(ZOOM * (py - tol)), math.floor(ZOOM * (py + tol))
    pad = math.ceil(ZOOM * reach) + 1
    if not (0 < (ix0 + kx - pad) and (ix1 + kx + pad + 1) < ZOOM * _SIZE and 0 < (iy0 + ky - pad) and (iy1 + ky + pad + 1) < ZOOM * _SIZE):
        return None
    content = _content(index, i, source, (kx / ZOOM, ky / ZOOM))
    if content is None:
        return None
    import fitz

    with _lock:
        doc, page, xref = _document()
        try:
            doc.update_stream(xref, content)
            clip = fitz.Rect(
                (ix0 + kx - pad) / ZOOM, (iy0 + ky - pad) / ZOOM, (ix1 + kx + pad + 1) / ZOOM, (iy1 + ky + pad + 1) / ZOOM,
            )
            pix = page.get_pixmap(matrix=fitz.Matrix(ZOOM, ZOOM), clip=clip, colorspace=fitz.csGRAY, alpha=False)
        except Exception as exc:  # noqa: BLE001 - MuPDF errors vary by build; the caller keeps the old test
            logger.debug("ink probe failed on row %d: %s", i, exc)
            return None
        samples = np.frombuffer(pix.samples, dtype=np.uint8)
        width, height, stride = pix.width, pix.height, pix.stride
    if (width, height) != (ix1 - ix0 + 1 + 2 * pad, iy1 - iy0 + 1 + 2 * pad):
        return None
    dark = samples.reshape(height, stride)[pad : height - pad, pad : pad + ix1 - ix0 + 1] != 255
    if tol == 0:
        return bool(dark.any())
    xs = np.arange(ix0, ix1 + 1, dtype=np.float64)
    ys = np.arange(iy0, iy1 + 1, dtype=np.float64)
    dx = np.maximum(np.maximum(xs / ZOOM - px, px - (xs + 1) / ZOOM), 0.0)
    dy = np.maximum(np.maximum(ys / ZOOM - py, py - (ys + 1) / ZOOM), 0.0)
    near = dx[None, :] ** 2 + dy[:, None] ** 2 <= tol * tol
    return bool((dark & near).any())
