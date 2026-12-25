"""The one fact about inline images the content bytes cannot show: a page may redefine a device colour space by name.

``/CS /G`` reads as one component, but MuPDF looks the name up in the page's ``/Resources /ColorSpace`` first (probed
on 1.27: a ``/G`` holding a CalRGB space made it consume three bytes a sample).  ``model.inline_image_boundary`` then
computes a wrong end, so a page that does this is refused by the callers that hold the document.  A name a form's own
resources do not define is looked up in those of the form or page that invokes it.
"""
from __future__ import annotations

import logging
from collections.abc import Iterable
from typing import Any

from model.inline_image_boundary import _COMPONENTS as _ASSUMED

logger = logging.getLogger(__name__)

# the names the boundary proof counts components for, without their slash: exactly these must not be redefined
_COMPONENTS = {name[1:].decode("ascii"): count for name, count in _ASSUMED.items()}
_FAMILIES = {"CalGray": 1, "CalRGB": 3, "Lab": 3}
_BEFORE_WORD = b"\x00\t\n\x0c\r ()<>[]{}/%"
_AFTER_BI = b"\x00\t\n\x0c\r /"


def device_space_redefined(doc: Any, page: Any, streams: Iterable[bytes]) -> bool:
    """True when ``streams`` may hold an inline image and the page gives a device colour space name another number of
    components (or the resources cannot be read).

    The resources are asked first: they answer in microseconds, while a CAD page's content is 70 MB to search."""
    import fitz

    mu = fitz.mupdf
    try:
        obj = mu.pdf_load_object(mu.pdf_document_from_fz_document(doc), page.xref)
        spaces = mu.pdf_dict_gets(mu.pdf_dict_gets_inheritable(obj, "Resources"), "ColorSpace")
        redefined = any(_redefinitions(mu, spaces).values())
    except Exception:  # noqa: BLE001 - unreadable resources prove nothing
        logger.warning("the colour spaces of page xref %s could not be read", getattr(page, "xref", "?"), exc_info=True)
        redefined = True
    return redefined and any(map(_may_hold_image, streams))


def device_space_redefinitions(doc: Any, xref: int, prefix: str) -> dict[str, bool]:
    """The device colour space names the resource dictionary at ``prefix`` ("" or "Resources/") of object ``xref``
    defines: ``True`` for one with another number of components (every name when the resources cannot be read)."""
    import fitz

    mu = fitz.mupdf
    try:
        obj = mu.pdf_load_object(mu.pdf_document_from_fz_document(doc), xref)
        return _redefinitions(mu, mu.pdf_dict_getp(obj, prefix + "ColorSpace"))
    except Exception:  # noqa: BLE001 - unreadable resources prove nothing
        logger.warning("the colour spaces of the resources of xref %s could not be read", xref, exc_info=True)
        return dict.fromkeys(_COMPONENTS, True)


def _may_hold_image(data: bytes) -> bool:
    """A ``BI`` that could be the operator (``bytes.find``: a pattern search took forty times as long)."""
    at = data.find(b"BI")
    while at >= 0:
        if (at == 0 or data[at - 1] in _BEFORE_WORD) and data[at + 2 : at + 3] and data[at + 2] in _AFTER_BI:
            return True
        at = data.find(b"BI", at + 2)
    return False


def _redefinitions(mu: Any, spaces: Any) -> dict[str, bool]:
    found = {}
    for name, expected in _COMPONENTS.items():
        value = mu.pdf_dict_gets(spaces, name)
        if value.m_internal and not mu.pdf_is_null(value):
            found[name] = _components(mu, value) != expected
    return found


def _components(mu: Any, value: Any, alternate: bool = False) -> int | None:
    if mu.pdf_is_name(value):
        return _COMPONENTS.get(mu.pdf_to_name(value))
    if not mu.pdf_is_array(value):
        return None
    family = mu.pdf_to_name(mu.pdf_array_get(value, 0))
    if family == "ICCBased":
        if alternate:
            return None
        profile = mu.pdf_array_get(value, 1)
        count = int(mu.pdf_dict_get_int(profile, mu.pdf_new_name("N")))
        # MuPDF takes the alternate space when it cannot use the profile, whatever /N says
        other = mu.pdf_dict_gets(profile, "Alternate")
        return count if not other.m_internal or _components(mu, other, alternate=True) == count else None
    return _FAMILIES.get(family)
