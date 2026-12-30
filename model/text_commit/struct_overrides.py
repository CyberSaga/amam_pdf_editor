"""Which marked-content ids of a page carry replacement text on their structure element.

``/ActualText`` on a StructElem reached through ``/StructParents`` ->
``/ParentTree`` REPLACES what MuPDF extracts for the wrapped shows while the
pixels stay the same (probe 2026-12-24): under it V0c compares two copies of the
replacement text and cannot see a wrong splice.  ``/Alt`` and ``/E`` leave
extraction alone, but after an edit they would tell a screen reader the old
words.  All three refuse, on the element or on any ancestor.

Admission (:func:`model.text_commit.marked_content.admit_show_wrappers`) and the
page fingerprint read the same function, so a tag added between prepare and
commit makes the plan stale.
"""
from __future__ import annotations

import fitz

from model.text_commit.cid_fonts import PdfParseError, PdfRef, parse_pdf_value
from utils.pdf_object_source import xref_object_exact

_OVERRIDE_KEYS = ("ActualText", "Alt", "E")
_MAX_DEPTH = 64
_READ_ERRORS = (RuntimeError, ValueError, PdfParseError, fitz.mupdf.FzErrorBase)


class _Unprovable(Exception):
    """The structure tree cannot be read well enough to clear any id."""


def _resolve(doc: fitz.Document, value: object) -> object:
    for _ in range(4):
        if not isinstance(value, PdfRef):
            return value
        value = parse_pdf_value(xref_object_exact(doc, value.xref))
    raise _Unprovable


def _number_tree_entry(doc: fitz.Document, root: object, key: int) -> object:
    """The value filed under ``key``, or ``None`` when the tree has none."""
    node = _resolve(doc, root)
    for _ in range(_MAX_DEPTH):
        if not isinstance(node, dict):
            raise _Unprovable
        nums = _resolve(doc, node.get("Nums"))
        if nums is not None:
            if not isinstance(nums, list) or len(nums) % 2:
                raise _Unprovable
            return next((v for k, v in zip(nums[::2], nums[1::2], strict=True) if k == key), None)
        kids = _resolve(doc, node.get("Kids"))
        if kids is None:
            return None
        if not isinstance(kids, list):
            raise _Unprovable
        for kid in kids:
            child = _resolve(doc, kid)
            limits = _resolve(doc, child.get("Limits")) if isinstance(child, dict) else None
            if not isinstance(limits, list) or len(limits) != 2:
                raise _Unprovable
            low, high = limits
            if not isinstance(low, int) or not isinstance(high, int):
                raise _Unprovable
            if low <= key <= high:
                node = child
                break
        else:
            return None
    raise _Unprovable


def struct_text_overrides(doc: fitz.Document, page: fitz.Page) -> frozenset[int] | None:
    """The page's MCIDs whose element or an ancestor carries replacement text.

    Empty when the page is not tied to a structure tree; ``None`` when it is
    but the tree cannot be read (nothing is provable then).
    """
    try:
        kind, value = doc.xref_get_key(page.xref, "StructParents")
        if kind == "null":
            return frozenset()
        catalog = _resolve(doc, PdfRef(doc.pdf_catalog()))
        root = _resolve(doc, catalog.get("StructTreeRoot")) if isinstance(catalog, dict) else None
        if root is None:
            return frozenset()
        if kind != "int" or not isinstance(root, dict):
            return None
        if root.get("ParentTree") is None:
            return frozenset()
        parents = _resolve(doc, _number_tree_entry(doc, root["ParentTree"], int(value)))
        if parents is None:
            return frozenset()
        if not isinstance(parents, list):
            return None
        known: dict[int, bool] = {}
        return frozenset(
            mcid
            for mcid, element in enumerate(parents)
            if element is not None and _overridden(doc, element, known)
        )
    except (*_READ_ERRORS, _Unprovable):
        return None


def _overridden(doc: fitz.Document, element: object, known: dict[int, bool]) -> bool:
    if not isinstance(element, PdfRef):
        raise _Unprovable  # a structure element is always an indirect object
    chain: list[int] = []
    xref = element.xref
    found = False
    while xref not in known:
        if xref in chain or len(chain) >= _MAX_DEPTH:
            raise _Unprovable
        chain.append(xref)
        if any(doc.xref_get_key(xref, key)[0] != "null" for key in _OVERRIDE_KEYS):
            found = True
            break
        kind, parent = doc.xref_get_key(xref, "P")
        if kind != "xref":
            break
        xref = int(parent.split()[0])
    else:
        found = known[xref]
    # Only ids BELOW the override inherit it; every id on the chain is below.
    known.update(dict.fromkeys(chain, found))
    return found
