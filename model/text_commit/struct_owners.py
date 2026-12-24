"""Who owns a marked-content sequence: a page's structure-tree lookup.

Read-only.  ``owner_chains`` walks from every MCID of one page up to the root
of the structure tree.  Nothing is cached: the walk is also what the plan token
folds (``closure_digest``), so a stale answer would defeat its purpose.
"""
from __future__ import annotations

import hashlib
import logging
from dataclasses import dataclass

import fitz

from model.text_commit.cid_fonts import PdfParseError, PdfRef, parse_pdf_value
from utils.pdf_object_source import xref_object_exact

logger = logging.getLogger(__name__)

_MAX_DEPTH = 64
_MAX_NODES = 4096

#: The structure types that make one paragraph of the page.
PARAGRAPH_TYPES = frozenset(
    {"P", "LI", "H", "H1", "H2", "H3", "H4", "H5", "H6", "TD", "TH", "Caption", "TOCI"}
)
#: An owner of one of these types ties its text to something outside the page
#: flow; re-setting the text would leave that tie pointing at the wrong glyphs.
LINKED_TYPES = frozenset({"Link", "Note", "Reference", "Annot"})


@dataclass(frozen=True)
class OwnerNode:
    """One structure element on the way from an MCID to the root."""

    xref: int
    kind: str  # after /RoleMap
    lang: str
    has_actual_text: bool
    has_alt: bool
    has_expansion: bool
    index_in_parent: int


OwnerChain = tuple[OwnerNode, ...]


class _Reader:
    def __init__(self, doc: fitz.Document) -> None:
        self._doc = doc
        self._objects: dict[int, object] = {}

    def load(self, xref: int) -> object:
        if xref not in self._objects:
            try:
                self._objects[xref] = parse_pdf_value(xref_object_exact(self._doc, xref))
            except (RuntimeError, ValueError, PdfParseError, fitz.mupdf.FzErrorBase):
                self._objects[xref] = None
        return self._objects[xref]

    def deref(self, value: object) -> object:
        for _hop in range(8):
            if not isinstance(value, PdfRef):
                return value
            value = self.load(_ref_number(value))
        return None


def _ref_number(ref: PdfRef) -> int:
    return int(ref.xref)


def _name(value: object) -> str:
    return str(value).lstrip("/") if value is not None else ""


def _number_tree(reader: _Reader, node: object, key: int) -> object:
    """The entry ``key`` of a number tree, or ``None``."""
    pending = [node]
    seen = 0
    while pending:
        seen += 1
        if seen > _MAX_NODES:
            return None
        current = reader.deref(pending.pop())
        if not isinstance(current, dict):
            continue
        nums = reader.deref(current.get("Nums"))
        if isinstance(nums, (list, tuple)):
            for at in range(0, len(nums) - 1, 2):
                if nums[at] == key:
                    return nums[at + 1]
        kids = reader.deref(current.get("Kids"))
        if isinstance(kids, (list, tuple)):
            for kid in kids:
                limits_node = reader.deref(kid)
                if isinstance(limits_node, dict):
                    limits = reader.deref(limits_node.get("Limits"))
                    if (
                        isinstance(limits, (list, tuple))
                        and len(limits) == 2
                        and all(isinstance(v, (int, float)) for v in limits)
                        and not limits[0] <= key <= limits[1]
                    ):
                        continue
                pending.append(kid)
    return None


def owner_chains(doc: fitz.Document, page: fitz.Page) -> dict[int, OwnerChain]:
    """MCID -> its structure elements, innermost first.  Empty when untagged."""
    try:
        root_kind, root_value = doc.xref_get_key(doc.pdf_catalog(), "StructTreeRoot")
        kind, value = doc.xref_get_key(page.xref, "StructParents")
        if root_kind != "xref" or kind != "int":
            return {}
        root_xref = int(root_value.split()[0])
        key = int(value)
    except (RuntimeError, ValueError, IndexError, fitz.mupdf.FzErrorBase):
        return {}
    reader = _Reader(doc)
    root = reader.load(root_xref)
    if not isinstance(root, dict):
        return {}
    roles = reader.deref(root.get("RoleMap"))
    role_map = (
        {_name(k): _name(v) for k, v in roles.items()} if isinstance(roles, dict) else {}
    )
    entries = reader.deref(_number_tree(reader, root.get("ParentTree"), key))
    if not isinstance(entries, (list, tuple)):
        return {}
    chains: dict[int, OwnerChain] = {}
    for mcid, owner in enumerate(entries):
        chain = _chain(reader, owner, root_xref, role_map)
        if chain:
            chains[mcid] = chain
    return chains


def _chain(
    reader: _Reader, owner: object, root_xref: int, roles: dict[str, str]
) -> OwnerChain:
    nodes: list[OwnerNode] = []
    visited: set[int] = set()
    while isinstance(owner, PdfRef) and len(nodes) < _MAX_DEPTH:
        xref = _ref_number(owner)
        if xref == root_xref or xref in visited:
            break
        visited.add(xref)
        element = reader.load(xref)
        if not isinstance(element, dict):
            break
        kind = _name(element.get("S"))
        for _hop in range(8):
            if kind not in roles or roles[kind] == kind:
                break
            kind = roles[kind]
        parent = element.get("P")
        nodes.append(
            OwnerNode(
                xref=xref,
                kind=kind,
                lang=str(element.get("Lang") or ""),
                has_actual_text=element.get("ActualText") is not None,
                has_alt=element.get("Alt") is not None,
                has_expansion=element.get("E") is not None,
                index_in_parent=_index_in_parent(reader, parent, xref),
            )
        )
        owner = parent
    return tuple(nodes)


def _index_in_parent(reader: _Reader, parent: object, xref: int) -> int:
    holder = reader.deref(parent)
    if not isinstance(holder, dict):
        return -1
    kids = holder.get("K")
    if isinstance(kids, PdfRef):
        if _ref_number(kids) == xref:
            return 0
        kids = reader.deref(kids)
    if isinstance(kids, (list, tuple)):
        for at, kid in enumerate(kids):
            if isinstance(kid, PdfRef) and _ref_number(kid) == xref:
                return at
    return -1


def paragraph_owner(chain: OwnerChain) -> int | None:
    """The nearest element that makes a paragraph (its object number)."""
    for node in chain:
        if node.kind in PARAGRAPH_TYPES:
            return node.xref
    return None


def closure_digest(chains: dict[int, OwnerChain]) -> str:
    """Digest of who owns what on the page.

    Holds no object number, so it survives a renumbering save, and holds the
    ``/K`` order, so a reordered tree changes it.
    """
    digest = hashlib.sha256()
    for mcid in sorted(chains):
        digest.update(f"{mcid}:".encode("ascii"))
        for node in chains[mcid]:
            digest.update(
                "|".join(
                    (
                        node.kind,
                        node.lang,
                        str(int(node.has_actual_text)),
                        str(int(node.has_alt)),
                        str(int(node.has_expansion)),
                        str(node.index_in_parent),
                    )
                ).encode("utf-8", "replace")
            )
            digest.update(b"\x1e")
        digest.update(b"\x1d")
    return digest.hexdigest()
