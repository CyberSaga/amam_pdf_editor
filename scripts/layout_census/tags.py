"""MCID -> owner structure element (plan A.4), read from the page's ParentTree entry."""
from __future__ import annotations

import fitz

from model.text_commit.cid_fonts import PdfParseError, PdfRef, parse_pdf_value
from utils.pdf_object_source import xref_object_exact

OWNER_TYPES = frozenset({"P", "LI", "H", "H1", "H2", "H3", "H4", "H5", "H6", "TD", "TH", "Caption", "TOCI"})
STANDARD_TYPES = OWNER_TYPES | {
    "Document", "Part", "Art", "Sect", "Div", "BlockQuote", "TOC", "Index", "NonStruct", "Private", "L", "Lbl", "LBody",
    "Table", "TR", "THead", "TBody", "TFoot", "Span", "Quote", "Note", "Reference", "BibEntry", "Code", "Link", "Annot",
    "Ruby", "Warichu", "Figure", "Formula", "Form", "Artifact", "Title", "FENote", "Em", "Strong", "Sub", "Aside",
}
LAYOUT_BARRIERS = frozenset({"Link", "Note", "Reference", "Annot"})  # B.1 refuses these owner chains
_ERRORS = (RuntimeError, ValueError, PdfParseError, fitz.mupdf.FzErrorBase)
_MAX_HOPS = 40


class StructureTree:
    """Read-only lookups with one parse per object; anything unreadable is "no owner", never an exception."""

    def __init__(self, doc: fitz.Document) -> None:
        self.doc = doc
        self._objects: dict[int, object] = {}
        catalog = self._load(PdfRef(doc.pdf_catalog()))
        root = self._load(catalog.get("StructTreeRoot")) if isinstance(catalog, dict) else None
        self.root = root if isinstance(root, dict) else None
        role_map = self._load(self.root.get("RoleMap")) if self.root else None
        self.role_map = role_map if isinstance(role_map, dict) else {}

    def _load(self, value: object) -> object:
        for _ in range(4):
            if not isinstance(value, PdfRef):
                return value
            if value.xref not in self._objects:
                try:
                    self._objects[value.xref] = parse_pdf_value(xref_object_exact(self.doc, value.xref))
                except _ERRORS:
                    self._objects[value.xref] = None
            value = self._objects[value.xref]
        return value

    def role(self, element: dict) -> str:
        name = str(self._load(element.get("S")) or "").lstrip("/")
        for _ in range(8):
            if name in STANDARD_TYPES:
                return name
            mapped = self._load(self.role_map.get(name))
            if not isinstance(mapped, str) or mapped.lstrip("/") == name:
                break
            name = mapped.lstrip("/")
        return name if name in STANDARD_TYPES else "custom"

    def page_parents(self, page: fitz.Page) -> list[object]:
        """The page's ParentTree array (index = MCID), or an empty list."""
        page_object = self._load(PdfRef(page.xref))
        key = self._load(page_object.get("StructParents")) if isinstance(page_object, dict) else None
        if self.root is None or not isinstance(key, (int, float)):
            return []
        stack, hops = [self.root.get("ParentTree")], 0
        while stack and hops < 5000:
            hops += 1
            node = self._load(stack.pop())
            if not isinstance(node, dict):
                continue
            limits = self._load(node.get("Limits"))
            if isinstance(limits, list) and len(limits) == 2:
                low, high = (self._load(v) for v in limits)
                if isinstance(low, (int, float)) and isinstance(high, (int, float)) and not low <= key <= high:
                    continue
            nums = self._load(node.get("Nums"))
            if isinstance(nums, list):
                for number, value in zip(nums[::2], nums[1::2]):
                    if self._load(number) == key:
                        found = self._load(value)
                        return found if isinstance(found, list) else []
            kids = self._load(node.get("Kids"))
            if isinstance(kids, list):
                stack.extend(kids)
        return []

    def owner(self, parents: list[object], mcid: int) -> tuple[int | None, str, frozenset[str]]:
        """``(owner xref, owner type or "none:<leaf role>", roles met on the way up to the root)``."""
        if not 0 <= mcid < len(parents) or not isinstance(parents[mcid], PdfRef):
            return None, "none:no_parent_entry", frozenset()
        reference: object = parents[mcid]
        leaf = ""
        roles: set[str] = set()
        found: tuple[int, str] | None = None
        for _ in range(_MAX_HOPS):
            element = self._load(reference)
            if not isinstance(element, dict) or "S" not in element:
                break
            role = self.role(element)
            roles.add(role)
            leaf = leaf or role
            if found is None and role in OWNER_TYPES and isinstance(reference, PdfRef):
                found = (reference.xref, role)
            reference = element.get("P")
        if found is None:
            return None, f"none:{leaf or 'unreadable'}", frozenset(roles)
        return found[0], found[1], frozenset(roles)
