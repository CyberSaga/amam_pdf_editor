"""U3 probe: how fast can a viewport-only raster of a dense page be, and does it equal the full page?

Device scale = zoom x DPR 1.5.  Viewport 1800x1350 device px (1200x900 logical), centred.
``record`` = display list build, ``clip`` = raster of the viewport from that list.
Run: ... probe_clip_ceiling.py FILE PAGE [PAGE ...]
"""
from __future__ import annotations

import statistics
import sys
import time

import fitz

DPR, VIEW = 1.5, (1800, 1350)


def timed(func, n=3):
    samples, out = [], None
    for _ in range(n):
        t0 = time.perf_counter()
        out = func()
        samples.append((time.perf_counter() - t0) * 1000)
    return statistics.median(samples), out


def main() -> None:
    doc = fitz.open(sys.argv[1])
    for number in sys.argv[2:]:
        page = doc[int(number) - 1]
        timed(lambda p=page: p.get_pixmap(), 1)
        record, listing = timed(lambda p=page: p.get_displaylist(annots=True))
        for zoom in (1.0, 1.5, 2.0, 2.25):
            scale = zoom * DPR
            matrix = fitz.Matrix(scale, scale)
            full_ms, full = timed(lambda p=page, m=matrix: p.get_pixmap(matrix=m, alpha=False), 2)
            list_ms, _ = timed(lambda m=matrix: listing.get_pixmap(matrix=m, alpha=False), 2)
            cx, cy = full.width / 2, full.height / 2
            box = fitz.IRect(max(0, int(cx - VIEW[0] / 2)), max(0, int(cy - VIEW[1] / 2)),
                             min(full.width, int(cx + VIEW[0] / 2)), min(full.height, int(cy + VIEW[1] / 2)))
            clip = fitz.Rect(box) / scale
            clip_ms, part = timed(lambda m=matrix, c=clip: listing.get_pixmap(matrix=m, clip=c, alpha=False))
            crop = fitz.Pixmap(fitz.csRGB, part.irect)
            crop.copy(full, part.irect)
            a, b = crop.samples, part.samples
            diff = sum(1 for x, y in zip(a, b) if x != y) if a != b else 0
            top = max((abs(x - y) for x, y in zip(a, b)), default=0) if diff else 0
            share = part.width * part.height / (full.width * full.height)
            print(f"p{number} zoom {zoom:4} full={full_ms:6.0f} list-full={list_ms:6.0f} record={record:5.0f} "
                  f"clip={clip_ms:6.0f} ms record+clip={record + clip_ms:6.0f} area={share:4.0%} "
                  f"{full.width}x{full.height} diff={diff} max={top}", flush=True)


main()
