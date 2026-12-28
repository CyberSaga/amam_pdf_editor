"""Who owns a marked-content sequence: a page's structure-tree lookup.

Read-only.  ``owner_chains`` walks from every MCID of one page up to the root
of the structure tree.  Nothing is cached: the walk is also what the plan token
folds (``closure_digest``), so a stale answer would defeat its purpose.

"Nobody owns this text" is an answer only a tree that was read can give.  A
page tied to a tree of which a needed part cannot be read raises
:class:`StructureUnreadable`; an empty or a shortened answer never stands for it.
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

_READ_ERRORS = (RuntimeError, ValueError, PdfParseError, fitz.mupdf.FzErrorBase)


class StructureUnreadable(Exception):
    """The page is tied to a structure tree, and a part of it that the answer
    needs could not be read (an object that does not load or parse, a value of
    the wrong kind, more nodes than the walk follows).

    Who owns its marked content is then not known, which is not the same as
    "nobody": a caller that decides by owners has to refuse.
    """


class _Reader:
    def __init__(self, doc: fitz.Document) -> None:
        self._doc = doc
        self._objects: dict[int, object] = {}

    def load(self, xref: int) -> object:
        """The object, parsed; ``None`` is the PDF null it holds, never an error."""
        if xref not in self._objects:
            try:
                self._objects[xref] = parse_pdf_value(xref_object_exact(self._doc, xref))
            except _READ_ERRORS as exc:
                raise StructureUnreadable(f"object unreadable: {type(exc).__name__}") from exc
        return self._objects[xref]

    def deref(self, value: object) -> object:
        for _hop in range(8):
            if not isinstance(value, PdfRef):
                return value
            value = self.load(_ref_number(value))
        raise StructureUnreadable("reference chain too long")


def _ref_number(ref: PdfRef) -> int:
    return int(ref.xref)


def _name(value: object) -> str:
    return str(value).lstrip("/") if value is not None else ""


def _is_number(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _number_tree(reader: _Reader, node: object, key: int) -> object:
    """The entry ``key`` of a number tree; ``None`` when the tree has none.

    A node that is not what a number tree holds raises: an entry it might
    have held cannot be told from one it does not hold.
    """
    pending = [node]
    seen = 0
    while pending:
        seen += 1
        if seen > _MAX_NODES:
            raise StructureUnreadable("number tree too large")
        current = reader.deref(pending.pop())
        if not isinstance(current, dict):
            raise StructureUnreadable("number tree node is no dictionary")
        nums = reader.deref(current.get("Nums"))
        if nums is not None:
            if not isinstance(nums, list) or len(nums) % 2:
                raise StructureUnreadable("number tree /Nums is malformed")
            for at in range(0, len(nums), 2):
                if _is_number(nums[at]) and nums[at] == key:
                    return nums[at + 1]
        kids = reader.deref(current.get("Kids"))
        if kids is not None:
            if not isinstance(kids, list):
                raise StructureUnreadable("number tree /Kids is malformed")
            for kid in kids:
                limits_node = reader.deref(kid)
                if not isinstance(limits_node, dict):
                    raise StructureUnreadable("number tree kid is no dictionary")
                limits = reader.deref(limits_node.get("Limits"))
                if (
                    isinstance(limits, list)
                    and len(limits) == 2
                    and all(_is_number(v) for v in limits)
                    and not limits[0] <= key <= limits[1]
                ):
                    continue
                pending.append(kid)
    return None


def owner_chains(doc: fitz.Document, page: fitz.Page) -> dict[int, OwnerChain]:
    """MCID -> its structure elements, innermost first.

    Empty when nothing ties the page to a structure tree: the document has
    none, the page has no ``/StructParents``, or the tree files nothing under
    it.  Raises :class:`StructureUnreadable` when the page IS tied to a tree
    and the way up from one of its ids cannot be read.
    """
    try:
        root_kind, root_value = doc.xref_get_key(doc.pdf_catalog(), "StructTreeRoot")
        kind, value = doc.xref_get_key(page.xref, "StructParents")
    except _READ_ERRORS as exc:
        raise StructureUnreadable(f"catalog or page unreadable: {type(exc).__name__}") from exc
    if root_kind == "null" or kind == "null":
        return {}
    reader = _Reader(doc)
    try:
        # The root is compared by number with every element's /P, so it has to
        # be an object of its own; /StructParents may be one.
        if root_kind != "xref":
            raise StructureUnreadable("/StructTreeRoot is no reference")
        root_xref = int(root_value.split()[0])
        if kind == "xref":
            key = reader.load(int(value.split()[0]))
        elif kind == "int":
            key = int(value)
        else:
            raise StructureUnreadable("/StructParents is no integer")
    except (ValueError, IndexError) as exc:
        raise StructureUnreadable("/StructTreeRoot or /StructParents is malformed") from exc
    if not isinstance(key, int) or isinstance(key, bool):
        raise StructureUnreadable("/StructParents is no integer")
    root = reader.load(root_xref)
    if not isinstance(root, dict):
        raise StructureUnreadable("the structure tree root is no dictionary")
    roles = reader.deref(root.get("RoleMap"))
    if roles is not None and not isinstance(roles, dict):
        raise StructureUnreadable("/RoleMap is no dictionary")
    role_map = {_name(k): _name(v) for k, v in (roles or {}).items()}
    if root.get("ParentTree") is None:
        return {}
    entries = reader.deref(_number_tree(reader, root["ParentTree"], key))
    if entries is None:
        return {}
    if not isinstance(entries, list):
        raise StructureUnreadable("the page's parent tree entry is no array")
    chains: dict[int, OwnerChain] = {}
    for mcid, owner in enumerate(entries):
        if owner is None:
            continue  # an id the tree gives to nobody
        chain = _chain(reader, owner, root_xref, role_map)
        if chain:
            chains[mcid] = chain
    return chains


def _chain(
    reader: _Reader, owner: object, root_xref: int, roles: dict[str, str]
) -> OwnerChain:
    """The elements from ``owner`` upwards, the root not included.

    The walk ends where there is nothing more to read: at the root, at an
    element without a ``/P`` (real files hold such orphans, filed in the
    parent tree and under no parent) or back at an element it has seen.  It
    raises where something is there and was not read: an element that does
    not load or is no dictionary, a ``/P`` that is no reference, or more
    levels than it follows.
    """
    nodes: list[OwnerNode] = []
    visited: set[int] = set()
    while owner is not None:
        if not isinstance(owner, PdfRef):
            raise StructureUnreadable("an owner is no reference")
        xref = _ref_number(owner)
        if xref == root_xref or xref in visited:
            break
        if len(nodes) >= _MAX_DEPTH:
            raise StructureUnreadable("more owners than the walk follows")
        visited.add(xref)
        element = reader.load(xref)
        if element is None:
            break  # a reference to no object is null
        if not isinstance(element, dict):
            raise StructureUnreadable("an owner is no dictionary")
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
    """Where ``xref`` stands among its parent's kids; -1 = it cannot be told.

    Only the digest reads it.  A parent that cannot be read is the walk's to
    report (its next step loads the same object), not this function's.
    """
    try:
        holder = reader.deref(parent)
    except StructureUnreadable:
        return -1
    if not isinstance(holder, dict):
        return -1
    kids = holder.get("K")
    if isinstance(kids, PdfRef):
        if _ref_number(kids) == xref:
            return 0
        try:
            kids = reader.deref(kids)
        except StructureUnreadable:
            return -1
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
