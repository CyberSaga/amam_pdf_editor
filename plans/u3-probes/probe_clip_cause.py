"""U3 probe: which geometry makes a clipped raster differ from the crop of the full raster?

One drawing per synthetic page, rastered at scale 2.37; the band clip crosses it (y 200..400 pt).
MuPDF 1.27.1 draw-edge.c: fz_insert_gel cuts an edge at the clip box with an (int) truncated lerp
and fz_insert_gel_raw restarts the Bresenham error term there, so the prediction is: only edges
that are neither horizontal nor vertical AND cross the clip box differ, along their whole length.
"""
from __future__ import annotations

import fitz

SCALE = 2.37
BAND = fitz.Rect(0, 200, 600, 400)


def compare(draw, clip=BAND, halo_px: int = 0) -> tuple[int, int, int]:
    doc = fitz.open()
    page = doc.new_page(width=600, height=600)
    draw(page)
    matrix = fitz.Matrix(SCALE, SCALE)
    full = page.get_pixmap(matrix=matrix, alpha=False)
    want = (clip * matrix).irect
    grown = fitz.IRect(want.x0 - halo_px, want.y0 - halo_px, want.x1 + halo_px, want.y1 + halo_px) & full.irect
    part = page.get_pixmap(matrix=matrix, clip=fitz.Rect(grown) / SCALE, alpha=False)
    want &= part.irect
    rows = set()
    count = top = 0
    for y in range(want.y0, want.y1):
        a = full.samples[(y - full.y) * full.stride + (want.x0 - full.x) * 3:][: want.width * 3]
        b = part.samples[(y - part.y) * part.stride + (want.x0 - part.x) * 3:][: want.width * 3]
        if a != b:
            rows.add(y - want.y0)
            deltas = [abs(i - j) for i, j in zip(a, b)]
            count += sum(1 for d in deltas if d)
            top = max(top, *deltas)
    doc.close()
    return count, top, max(rows, default=-1)


def line(p, q, width=1.0):
    return lambda page: page.draw_line(p, q, width=width)


def fill(*points):
    return lambda page: page.draw_polyline(list(points), color=None, fill=(0, 0, 0), closePath=True)


CASES = {
    "horizontal line inside": line((50, 300), (550, 300)),
    "vertical line across the band": line((300, 50), (300, 550)),
    "vertical line off the pixel grid": line((300.37, 50.21), (300.37, 550.77), 0.7),
    "filled rectangle across the band": fill((100.3, 50.2), (400.7, 50.2), (400.7, 550.9), (100.3, 550.9)),
    "oblique line inside the band": line((50, 210), (550, 390)),
    "oblique line across both edges": line((50, 50), (550, 550)),
    "steep line across both edges": line((280, 20), (330, 580)),
    "shallow line across the top edge": line((20, 190), (580, 230)),
    "filled triangle across the band": fill((50, 50), (550, 300), (120, 570)),
    "circle across the top edge": lambda page: page.draw_circle((300, 200), 90),
    "circle inside": lambda page: page.draw_circle((300, 300), 80),
    "text inside": lambda page: page.insert_text((60, 300), "Dimension 12.5 mm", fontsize=14),
    "text cut by the band edge": lambda page: page.insert_text((60, 203), "Dimension 12.5 mm", fontsize=14),
    "huge text cut by the band edge": lambda page: page.insert_text((20, 280), "DIM", fontsize=250),
}

print(f"{'case':36} {'clip: channels/max/last row':>30} {'halo 16 px':>20} {'halo 64 px':>20}")
for name, draw in CASES.items():
    cells = [compare(draw, halo_px=h) for h in (0, 16, 64)]
    print(f"{name:36} {str(cells[0]):>30} {str(cells[1]):>20} {str(cells[2]):>20}", flush=True)
