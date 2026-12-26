"""U4: the two-engine pixel oracle (MuPDF and Poppler) for form edits.  No product code."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import fitz
import numpy as np

DPI = 144
# Two spellings of one position (a cm, or shifted operands) reach the rasteriser as float32 values one ulp apart, which
# moves an anti-aliased edge by a few of 255 (measured over every twin: 0 in MuPDF, at most 4 in Poppler).
# test_form_cow pins that a 0.1 pt error is above it.
EDGE = 6


def pdftoppm() -> str | None:
    """``None`` only where Poppler is not installed.  A configured path is handed back as it is: one that names no file
    fails where it is run, instead of skipping the Poppler checks."""
    return os.environ.get("PDF_EDITOR_PDFTOPPM") or shutil.which("pdftoppm")


def render_mupdf(data: bytes, page: int | None = None, dpi: int = DPI) -> list[np.ndarray]:
    """Every page, or only page ``page`` (0-based)."""
    with fitz.open("pdf", data) as doc:
        out = []
        for number in range(len(doc)) if page is None else [page]:
            pix = doc[number].get_pixmap(dpi=dpi, alpha=False)
            out.append(np.frombuffer(pix.samples, np.uint8).reshape(pix.height, pix.width, 3).astype(np.int16))
        return out


def render_poppler(data: bytes, folder: Path, page: int | None = None, dpi: int = DPI) -> list[np.ndarray]:
    """Every page (or only page ``page``, 0-based) through ``pdftoppm``.  A failing renderer raises: a blank or missing page is never a pass."""
    exe = pdftoppm()
    assert exe is not None, "pdftoppm not found: set PDF_EDITOR_PDFTOPPM or put it on PATH"
    folder.mkdir(parents=True, exist_ok=True)
    source = folder / "in.pdf"
    source.write_bytes(data)
    only = [] if page is None else ["-f", str(page + 1), "-l", str(page + 1)]
    command = [exe, "-cropbox", "-r", str(dpi), *only, str(source), str(folder / "p")]
    subprocess.run(command, check=True, capture_output=True, timeout=120, stdin=subprocess.DEVNULL)
    out = []
    for path in sorted(folder.glob("p-*.ppm")):
        pix = fitz.Pixmap(str(path))
        out.append(np.frombuffer(pix.samples, np.uint8).reshape(pix.height, pix.width, 3).astype(np.int16))
        path.unlink()
    with fitz.open("pdf", data) as doc:
        assert len(out) == (len(doc) if page is None else 1)
    return out


def render_both(data: bytes, folder: Path) -> dict[str, list[np.ndarray]]:
    """Every page in MuPDF, and in Poppler where it is installed: without it the first engine still judges."""
    out = {"mupdf": render_mupdf(data)}
    if pdftoppm() is not None:
        out["poppler"] = render_poppler(data, folder)
    return out


def worst(a: np.ndarray, b: np.ndarray) -> int:
    assert a.shape == b.shape
    return int(np.abs(a - b).max()) if a.size else 0


def changed(a: np.ndarray, b: np.ndarray, limit: int = 0) -> np.ndarray:
    """Bool per pixel: some channel differs by more than ``limit``."""
    assert a.shape == b.shape
    return (np.abs(a - b) > limit).any(axis=2)


def outside(
    mask: np.ndarray, box_pt: tuple[float, float, float, float], pad_pt: float = 2.0, dpi: int = DPI
) -> np.ndarray:
    """``mask`` with the box (visual page points, y down) and a margin cleared."""
    k = dpi / 72.0
    x0, y0, x1, y1 = box_pt
    out = mask.copy()
    out[max(0, int((y0 - pad_pt) * k)) : max(0, int((y1 + pad_pt) * k) + 1),
        max(0, int((x0 - pad_pt) * k)) : max(0, int((x1 + pad_pt) * k) + 1)] = False
    return out
