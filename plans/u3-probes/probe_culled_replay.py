"""U3 probe: full-size canvas + display list culled to the viewport, against the app's full raster.

The canvas keeps the full page's clip box, so every object that is drawn is rasterised with exactly
the arithmetic of the full raster; only objects whose recorded box misses the viewport (plus MARGIN
device px) are skipped.  Compared bit for bit with page.get_pixmap inside the viewport.
Run: ... probe_culled_replay.py FILE PAGE[,PAGE...] [ZOOM,...]
"""
from __future__ import annotations

import sys
import time

import fitz

mu = fitz.mupdf
DPR, VIEW, MARGIN = 1.5, (1800, 1350), 4


def culled(listing, page_rect, scale: float, box: fitz.IRect) -> fitz.Pixmap:
    # The canvas is made as PyMuPDF's JM_pixmap_from_display_list makes it.  One made with
    # fitz.Pixmap(csRGB, irect) converts colours differently (pure red became 237,30,36).
    whole = (page_rect * fitz.Matrix(scale, scale)).round()
    canvas = mu.fz_new_pixmap_with_bbox(fitz.csRGB.this, mu.FzIrect(*whole), mu.FzSeparations(), 0)
    mu.fz_clear_pixmap_with_value(canvas, 255)
    device = mu.fz_new_draw_device(mu.FzMatrix(scale, 0, 0, scale, 0, 0), canvas)
    scissor = mu.FzRect((box.x0 - MARGIN) / scale, (box.y0 - MARGIN) / scale,
                        (box.x1 + MARGIN) / scale, (box.y1 + MARGIN) / scale)
    try:
        mu.fz_run_display_list(listing.this, device, mu.FzMatrix(), scissor, mu.FzCookie())
    finally:
        mu.fz_close_device(device)
    out = fitz.Pixmap(fitz.csRGB, box, False)
    out.copy(fitz.Pixmap("raw", canvas), box)
    return out


def best(func, n=2):
    samples, out = [], None
    for _ in range(n):
        t0 = time.perf_counter()
        out = func()
        samples.append((time.perf_counter() - t0) * 1000)
    return min(samples), out


def main() -> None:
    doc = fitz.open(sys.argv[1])
    zooms = [float(z) for z in sys.argv[3].split(",")] if len(sys.argv) > 3 else [1.5, 2.0, 2.25]
    for number in sys.argv[2].split(","):
        page = doc[int(number) - 1]
        record, listing = best(lambda p=page: p.get_displaylist(annots=True))
        for zoom in zooms:
            scale = zoom * DPR
            full_ms, full = best(lambda p=page, s=scale: p.get_pixmap(matrix=fitz.Matrix(s, s), alpha=False), 1)
            w, h = full.width, full.height
            cells, wrong = [], 0
            for fx, fy in ((0.5, 0.5), (0.0, 0.0), (1.0, 1.0), (0.3, 0.8)):
                x0, y0 = int(max(0, w - VIEW[0]) * fx), int(max(0, h - VIEW[1]) * fy)
                box = fitz.IRect(x0, y0, min(w, x0 + VIEW[0]), min(h, y0 + VIEW[1]))
                ms, part = best(lambda s=scale, b=box: culled(listing, page.rect, s, b))
                crop = fitz.Pixmap(fitz.csRGB, box, False)
                crop.copy(full, box)
                wrong += crop.samples != part.samples
                cells.append(f"{ms:.0f}")
            print(f"p{number} zoom {zoom:4} full={full_ms:5.0f} record={record:4.0f} "
                  f"culled ms (centre, tl, br, other)={'/'.join(cells):20} views that differ={wrong}/4", flush=True)


main()
