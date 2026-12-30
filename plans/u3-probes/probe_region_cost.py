"""U3 probe: full raster against the admitted region raster, step by step (standalone, no transport or paint).

``first`` is what a page's first region costs (record + image scan + rule + raster), ``next`` what a later one costs.
Run: ... probe_region_cost.py FILE PAGE[,PAGE...] [ROUNDS]
"""
from __future__ import annotations

import statistics
import sys
import time
from pathlib import Path

import fitz

sys.path.insert(0, str(Path(__file__).resolve().parent))
from culled_raster import culled  # noqa: E402
from image_uses import image_uses, order_free_images, view_is_safe  # noqa: E402

DPR, VIEW = 1.5, (1800, 1350)


def main() -> None:
    doc, rounds = fitz.open(sys.argv[1]), int(sys.argv[3]) if len(sys.argv) > 3 else 5
    for number in sys.argv[2].split(","):
        page = doc[int(number) - 1]
        for zoom in (1.5, 2.0, 2.25, 3.0):
            scale = zoom * DPR
            full, first, later, refused = [], [], [], 0
            w, h = round(page.rect.width * scale), round(page.rect.height * scale)
            for k in range(rounds):
                x, y = int(max(0, w - VIEW[0]) * k / max(1, rounds - 1)), int(max(0, h - VIEW[1]) * k / max(1, rounds - 1))
                box = fitz.IRect(x, y, min(w, x + VIEW[0]), min(h, y + VIEW[1]))
                t0 = time.perf_counter()
                page.get_pixmap(matrix=fitz.Matrix(scale, scale), alpha=False).samples  # noqa: B018 - bytes as the app takes them
                t1 = time.perf_counter()
                listing = page.get_displaylist(annots=True)
                uses, type3 = image_uses(page, listing)
                free = order_free_images(uses, scale, page.rect)
                refused += type3 or not view_is_safe(uses, free, fitz.Rect(box) / scale)
                t2 = time.perf_counter()
                culled(listing, scale, box).samples  # noqa: B018
                t3 = time.perf_counter()
                full.append((t1 - t0) * 1000)
                first.append((t3 - t1) * 1000)
                later.append((t3 - t2) * 1000)
            cells = "  ".join(f"{name} median {statistics.median(v):4.0f} max {max(v):4.0f}"
                              for name, v in (("full", full), ("first", first), ("next", later)))
            print(f"p{number} zoom {zoom}: {cells}  refused {refused}/{rounds}", flush=True)


main()
