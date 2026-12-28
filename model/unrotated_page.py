"""Read a rotated page in unrotated space WITHOUT writing the document.

PyMuPDF's own recipe (``Page.get_textpage``, ``get_text``, ``search_for``) sets
``/Rotate`` to 0, reads the page and sets it back.  On a live document that read
is a write: it flips ``doc.is_dirty`` and replaces an inherited or non-normal
``/Rotate`` (TODOS 2026-12-19).

Here the loaded page looks, for the time of the read, at a detached copy of its
page dictionary that says ``/Rotate 0``.  The copy belongs to no xref, so the
document is not touched, and MuPDF computes the page transform exactly as it
would for a page stored that way: glyph geometry is bit-identical to the old
recipe.  (Running the page through a counter-rotating matrix instead is off by
one float32 step under 180/270 degrees when the page box has an offset origin.)
"""
from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

import fitz


@contextmanager
def unrotated(page: fitz.Page) -> Iterator[None]:
    """``page`` reads as ``/Rotate 0`` inside the block; nothing is written.

    For READS only: a write inside the block would go to the detached copy.
    """
    if page.rotation == 0:
        yield
        return
    mupdf = fitz.mupdf
    raw = page.this
    pdf_page = raw if isinstance(raw, mupdf.PdfPage) else mupdf.pdf_page_from_fz_page(raw)
    # ``detached`` owns the copy and must outlive the block; the page keeps its
    # own reference to ``stored``, so handing the pointer back is all it takes.
    detached = mupdf.pdf_copy_dict(pdf_page.obj())
    mupdf.pdf_dict_put_int(detached, mupdf.pdf_new_name("Rotate"), 0)
    loaded = pdf_page.m_internal
    stored = loaded.obj
    loaded.obj = detached.m_internal
    try:
        yield
    finally:
        loaded.obj = stored
