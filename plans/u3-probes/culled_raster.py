"""U3 probes: the culled full-canvas replay, from the product (model/page_region_raster.py), without its admission rule."""
from __future__ import annotations

import sys
from pathlib import Path

import fitz

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from model.page_region_raster import _replay  # noqa: E402

mu = fitz.mupdf


def culled(listing: fitz.DisplayList, scale: float, box: fitz.IRect) -> fitz.Pixmap:
    matrix = mu.FzMatrix(scale, 0, 0, scale, 0, 0)
    whole = mu.fz_round_rect(mu.fz_transform_rect(mu.fz_bound_display_list(listing.this), matrix))
    return _replay(listing, scale, whole, box, fitz.csRGB)
