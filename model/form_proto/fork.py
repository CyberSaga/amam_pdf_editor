"""U4 prototype: copy-on-write of ONE form occurrence.

The document given is a DRAFT the caller owns (a private copy); on any refusal or error the caller drops it, so there is
nothing to roll back.  The whole chain is always forked: the leaf form with its new bytes, a copy of every enclosing form
whose one ``Do`` now names that copy, and a copy of the page's own content stream.  No existing object is written except
the page object's ``/Contents`` and ``/Resources``, so another page, another ``Do``, an annotation appearance, a pattern
or a soft mask that paints the same form cannot see the edit, and no proof of exclusivity is needed.

The price: the source form stays in the file.  When nothing else uses it, it is an orphan that still holds the content
the user deleted; :func:`orphaned` names it and a save that collects garbage (``garbage`` >= 1) drops it.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass

import fitz

from model.form_proto.topology import (
    DoCall,
    Link,
    Occurrence,
    TopologyLimit,
    decode_name,
    dict_items,
    object_items,
    page_resources,
    page_streams,
    read_content,
    reference,
    resolve,
    walk_page,
)
from model.text_commit.inspect import document_has_a_signed_signature
from model.vector_paths import commit_state as cs
from utils.pdf_object_source import xref_object_exact, xref_set_key_exact

# storage keys of a stream that the new stream object gets anew (vector_paths.commit drops the same set)
_STORAGE = frozenset({"/Filter", "/DecodeParms", "/DL", "/Length"})
_EXTERNAL = frozenset({"/F", "/FFilter", "/FDecodeParms"})
_STRUCTURE = frozenset({"/StructParent", "/StructParents"})
_REFERENCE = re.compile(r"(?<![\d.])(\d+)\s+\d+\s+R(?![^\s/<>\[\](){}%])")
MAX_NAME_SEARCH = 2_000  # objects read to prove that nothing else needs a resource name


class FormEditRefused(Exception):
    """The edit is not proved safe; ``code`` is stable, nothing the caller keeps was changed."""

    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class ForkResult:
    page_index: int
    page_xref: int
    forked: tuple[tuple[int, int], ...]  # (source form xref, its copy), leaf first
    page_stream: tuple[int, int]  # (source stream xref, its copy)
    new_xrefs: frozenset[int]


def refusal(doc: fitz.Document, occurrence: Occurrence) -> FormEditRefused | None:
    """Why ``occurrence`` cannot be forked on this document state, or ``None``."""
    trailer = dict_items(doc, _trailer(doc)) or {}
    if "/Encrypt" in trailer:
        return FormEditRefused("encrypted")
    if document_has_a_signed_signature(doc):
        return FormEditRefused("signed")
    if [doc.page_xref(i) for i in range(len(doc))].count(occurrence.page_xref) != 1:
        return FormEditRefused("page_listed_twice")
    contents = [int(x) for x in doc[occurrence.page_index].get_contents()]
    if len(set(contents)) != len(contents):
        return FormEditRefused("contents_list_a_stream_twice")
    if [reference(r) for r in _content_references(doc, occurrence.page_xref)] != contents:
        return FormEditRefused("contents_unreadable")
    try:
        walk = walk_page(doc, occurrence.page_index)
    except TopologyLimit as exc:
        return FormEditRefused("budget", str(exc))
    if occurrence not in walk.occurrences:
        return FormEditRefused("stale", "the page no longer paints this occurrence")
    if walk.direct.malformed:
        return FormEditRefused("malformed_content", "page content")
    if any(link.form.xref in walk.cyclic_forms for link in occurrence.links):
        # an engine cuts the recursion at the source form; the copy is another object, so it would paint one round more
        return FormEditRefused("cycle", "a form of the chain paints itself")
    return chain_refusal(occurrence)


def chain_refusal(occurrence: Occurrence) -> FormEditRefused | None:
    """The part of :func:`refusal` that the occurrence alone answers (the census asks it for every occurrence)."""
    if occurrence.singular:
        return FormEditRefused("singular_matrix")
    for level, link in enumerate(occurrence.links):
        form = link.form
        if not form.geometry_ok:
            return FormEditRefused("form_geometry", f"form at depth {level + 1}")
        if form.content.malformed:
            return FormEditRefused("malformed_content", f"form at depth {level + 1}")
        if form.keys & _STRUCTURE:
            return FormEditRefused("structure_parent", "the structure tree points into this form")
        if form.keys & (_EXTERNAL | {"/Subtype2", "/PS", "/Ref", "/OPI"}):
            return FormEditRefused("form_kind", f"form at depth {level + 1}")
        if link.call.in_text:
            return FormEditRefused("do_in_text_object")
        if level and not occurrence.links[level - 1].form.own_resources:
            return FormEditRefused("container_without_resources", f"form at depth {level}")
    return None


def fork_occurrence(doc: fitz.Document, occurrence: Occurrence, new_leaf: bytes) -> ForkResult:
    """Paint ``new_leaf`` at this one occurrence of the draft ``doc``; every other occurrence keeps its form."""
    why = refusal(doc, occurrence)
    if why is not None:
        raise why
    created: list[int] = []
    forked: list[tuple[int, int]] = []
    content = new_leaf
    links = occurrence.links
    for level in range(len(links) - 1, -1, -1):
        source = links[level].form.xref
        items = object_items(doc, source)
        if level < len(links) - 1:  # an enclosing form: its one Do names the copy made in the last step
            below = links[level + 1].call
            name = _fresh_name(doc, items.get("/Resources"), created[-1])
            original = doc.xref_stream(source) or b""
            content = _renamed(original, below.name, below.name_span, name)
            kept = _with_xobject(doc, items.get("/Resources"), name, created[-1], drop=below.name)
            if not _unused_now(links[level].form.content.calls, links[level + 1]) or _needed_below(doc, [kept], below.name):
                kept = _with_xobject(doc, items.get("/Resources"), name, created[-1], drop=None)
            items["/Resources"] = kept
        copy = _new_stream(doc, items, content)
        created.append(copy)
        forked.append((source, copy))

    call = links[0].call
    page_calls = walk_page(doc, occurrence.page_index).direct.calls
    _, resources = page_resources(doc, occurrence.page_xref)
    name = _fresh_name(doc, resources, created[-1])
    streams = page_streams(doc, doc[occurrence.page_index])
    old_stream, data = streams[call.stream_index]
    if old_stream != call.stream_xref:
        raise FormEditRefused("stale", "the page's streams moved")
    new_stream = _new_stream(doc, object_items(doc, old_stream), _renamed(data, call.name, call.name_span, name))
    created.append(new_stream)
    listed = _content_references(doc, occurrence.page_xref)  # as written: a reference carries its generation
    listed[call.stream_index] = f"{new_stream} 0 R"
    # the page gets its own direct /Resources: an inherited or shared dictionary is read, never written
    own = _with_xobject(doc, resources, name, forked[-1][1], drop=call.name)
    if not _unused_now(page_calls, links[0]) or _needed_below(doc, [own, *_appearances(doc, occurrence.page_xref)], call.name):
        own = _with_xobject(doc, resources, name, forked[-1][1], drop=None)
    xref_set_key_exact(doc, occurrence.page_xref, "Resources", own)
    refs = " ".join(listed)
    xref_set_key_exact(doc, occurrence.page_xref, "Contents", refs if len(listed) == 1 else f"[{refs}]")
    return ForkResult(
        page_index=occurrence.page_index, page_xref=occurrence.page_xref, forked=tuple(forked),
        page_stream=(old_stream, new_stream), new_xrefs=frozenset(created),
    )


# ------------------------------------------------------------------------------------------------- proofs


def foreign_changes(before: cs.DigestTable, page_before: dict[str, str], doc: fitz.Document, result: ForkResult) -> list[str]:
    """What the fork changed beyond its licence, over EVERY object of the document; empty is the proof.

    Licence: new objects, and ``/Contents`` and ``/Resources`` of the edited page.  ``before`` is ``digest_table`` of the
    draft before the fork and ``page_before`` its page object's entries (``topology.object_items``)."""
    after = cs.digest_table(doc)
    bad = [f"object {x}" for x, digest in before.entries.items() if after.entries.get(x) != digest]
    bad += [f"object {x} appeared" for x in after.entries.keys() - before.entries.keys() - result.new_xrefs]
    bad += [f"new object {x} missing" for x in result.new_xrefs if x not in after.entries]
    bad += [f"page {x}" for x, d in before.pages.items() if x != result.page_xref and after.pages.get(x) != d]
    if before.pages.keys() != after.pages.keys():
        bad.append("page tree")
    if before.trailer != after.trailer:
        bad.append("trailer")
    page_after = object_items(doc, result.page_xref)
    for key in (page_before.keys() | page_after.keys()) - {"/Contents", "/Resources"}:
        if page_before.get(key) != page_after.get(key):
            bad.append(f"page key {key}")
    return sorted(bad)


def orphaned(doc: fitz.Document, result: ForkResult) -> tuple[int, ...]:
    """The source objects of the fork that nothing reachable from the trailer refers to any more."""
    table = cs.digest_table(doc, graph=True)
    seen: set[int] = set()
    stack = list(table.edges.get(cs.TRAILER_KEY, ()))
    while stack:
        xref = stack.pop()
        if xref not in seen:
            seen.add(xref)
            stack.extend(table.edges.get(xref, ()))
    sources: Iterable[int] = {*(source for source, _ in result.forked), result.page_stream[0]}
    return tuple(sorted(x for x in sources if x not in seen))


# ------------------------------------------------------------------------------------------------- writing


def _trailer(doc: fitz.Document) -> str:
    return xref_object_exact(doc, -1)


def _content_references(doc: fitz.Document, page_xref: int) -> list[str]:
    """The page's content streams as the file writes them (``76 1 R``), in order."""
    text = object_items(doc, page_xref).get("/Contents")
    for _ in range(9):
        number = reference(text)
        if text is None or number is None:
            break
        target = xref_object_exact(doc, number)
        if not target.lstrip().startswith("[") and reference(target) is None:
            return [text.strip()]
        text = target
    return [m.group() for m in _REFERENCE.finditer(text or "")]


def _print(items: dict[str, str]) -> str:
    return "<<" + " ".join(f"{key} {value}" for key, value in items.items()) + ">>"


def _new_stream(doc: fitz.Document, items: dict[str, str], content: bytes) -> int:
    xref = int(doc.get_new_xref())
    doc.update_object(xref, _print({k: v for k, v in items.items() if k not in _STORAGE}))
    doc.update_stream(xref, content, compress=True)
    return xref


def _fresh_name(doc: fitz.Document, resources: str | None, seed: int) -> str:
    """A name no ``/XObject`` entry of ``resources`` uses (a copied stream may invoke any of them)."""
    taken = {decode_name(k) for k in dict_items(doc, (dict_items(doc, resources) or {}).get("/XObject")) or {}}
    name = f"FxCow{seed}"
    while name in taken:
        name += "x"
    return name


def _unused_now(calls: tuple[DoCall, ...], link: Link) -> bool:
    """The container itself invoked the name only at the forked ``Do``."""
    return sum(call.name == link.call.name for call in calls) == 1


def _appearances(doc: fitz.Document, page_xref: int) -> list[str]:
    """The /AP values of the page's annotations: an appearance without /Resources may resolve names on the page."""
    listed = resolve(doc, object_items(doc, page_xref).get("/Annots")) or ""
    found = [ap for m in _REFERENCE.finditer(listed) if (ap := object_items(doc, int(m.group(1))).get("/AP")) is not None]
    return [*found, listed] if "<<" in listed else found  # an annotation written in the array itself


def _needed_below(doc: fitz.Document, roots: list[str], name: str) -> bool:
    """Whether some content reachable from ``roots`` (forms, tiling patterns, glyph procedures, soft masks) invokes ``name``.

    Content without its own /Resources resolves the name in its container, and Poppler looks there also when the content's
    own /Resources lack it.  Dropping the entry keeps a page that no longer paints the source form from keeping it alive,
    so it is dropped only on this proof; past the budget the entry stays.  Every stream but an image is searched: what a
    stream is depends on who paints it (a form with a wrong /Type or a stray /N still paints), not on its dictionary."""
    spelled = _spelling(name)
    stack = [int(m.group(1)) for text in roots for m in _REFERENCE.finditer(text)]
    seen: set[int] = set()
    while stack:
        xref = stack.pop()
        if xref in seen or not 0 < xref < doc.xref_length():
            continue
        seen.add(xref)
        if len(seen) > MAX_NAME_SEARCH:
            return True
        try:
            text = xref_object_exact(doc, xref)
            stack += [int(m.group(1)) for m in _REFERENCE.finditer(text)]
            if not doc.xref_is_stream(xref) or _is_image(doc, xref):
                continue
            data = doc.xref_stream(xref)
            if data is None:
                return True
            if b"Do" not in data or spelled.search(data) is None:
                continue  # nearly every font, profile and form ends here
            facts = read_content([(xref, data)])
        except (RuntimeError, ValueError, fitz.mupdf.FzErrorBase):
            return True
        if facts.malformed or any(call.name == name for call in facts.calls):
            return True
    return False


def _spelling(name: str) -> re.Pattern[bytes]:
    """The operand ``/name`` in content bytes, each character as itself or as ``#xx``."""
    codes = name.encode("latin-1", "replace")
    return re.compile(b"/" + b"".join(b"(?:%b|#(?i:%02x))" % (re.escape(bytes([c])), c) for c in codes))


def _is_image(doc: fitz.Document, xref: int) -> bool:
    """An image XObject, by its /Subtype and both sizes: engines read its samples, never operators."""
    items = object_items(doc, xref)
    return (resolve(doc, items.get("/Subtype")) or "").strip() == "/Image" and {"/Width", "/Height"} <= items.keys()


def _with_xobject(doc: fitz.Document, resources: str | None, name: str, xref: int, *, drop: str | None) -> str:
    """``resources`` as a direct dictionary whose ``/XObject`` is direct, holds ``name`` and no longer holds ``drop``."""
    items = dict_items(doc, resources) or {}
    xobjects = {k: v for k, v in (dict_items(doc, items.get("/XObject")) or {}).items() if decode_name(k) != drop}
    xobjects[f"/{name}"] = f"{xref} 0 R"
    items["/XObject"] = _print(xobjects)
    return _print(items)


def _renamed(data: bytes, old: str, span: tuple[int, int], new: str) -> bytes:
    """``data`` with the one name operand at ``span`` replaced; every other byte is kept."""
    start, end = span
    if decode_name(data[start:end].decode("latin-1")) != old:
        raise FormEditRefused("stale", "the Do operand moved")
    return data[:start] + b"/" + new.encode("ascii") + data[end:]


__all__ = [
    "ForkResult", "FormEditRefused", "chain_refusal", "foreign_changes", "fork_occurrence", "orphaned", "refusal",
]
