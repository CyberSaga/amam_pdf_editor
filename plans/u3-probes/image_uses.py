"""U3 probes: the admission rule, from the product (model/page_region_raster.py), so that the corpus tests what ships."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from model.page_region_raster import image_uses, order_free_images, view_is_safe  # noqa: E402

__all__ = ["image_uses", "order_free_images", "view_is_safe"]
