"""Rule B at run time: the object digest table and the permitted-write comparison (H8, D23).

The only module of the package that reads a document.  ``digest_table`` hashes every object of
the whole document (H22: "one pass"); ``undeclared`` compares two tables against the write set a
commit declared.  The same two functions are what the test oracle calls, so the runtime check and
the oracle cannot drift.
"""

from __future__ import annotations

import hashlib
import logging
import re
import struct
import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

import fitz

from model.doc_bytes import is_out_of_memory
from utils.pdf_object_source import xref_object_exact

logger = logging.getLogger(__name__)

TRAILER_KEY = -1  # ``xref_object(-1)`` is the trailer
_LENGTH_TOKEN_RE = re.compile(r"/Length(?![^\s/<>\[\](){}%])\s*\d+(?:\s+\d+\s+R)?")
_CONTAINER_TYPES = frozenset({"/ObjStm", "/XRef"})


@dataclass(frozen=True)
class DigestTable:
    """Digests of one document state.

    ``entries``: per xref (page objects and file containers excluded), 16-byte BLAKE2b of the
    object text (``/Length`` removed) plus the raw stream bytes.  ``pages``: per page object two
    hashes, ``/Contents`` and everything else.  ``containers``: the ``/ObjStm`` and ``/XRef``
    xrefs, kept as one class (a save changes them without changing the document).  ``trailer``:
    the trailer keys other than ``/ID`` and ``/Size``.  ``dangling``: ``(source xref, target xref)``
    for every indirect reference, in the digested objects, to an object that does not exist (D23).

    A slot the xref table marks free or does not list at all (a sparse table) is a ``null`` slot.  A listed
    object that fails to load gets a load-error digest and its number in ``load_errors``; ``repaired`` says
    MuPDF rebuilt the xref table during the pass (the walk stops there: slot numbers are no longer
    authoritative).  ``edges`` (only with ``graph=True``, B7 D16): per live xref, and ``TRAILER_KEY`` for the
    trailer, the object numbers of its indirect references read from MuPDF's parsed object (unresolved; one
    entry per edge; compressed objects included).  ``edge_keys``: per xref in ``edges`` (the trailer excluded),
    the hash of the printed object the edges were read for, so a later pass may reuse them (D33).
    """

    entries: dict[int, bytes]
    pages: dict[int, tuple[bytes, bytes]]
    trailer: bytes
    containers: frozenset[int]
    xref_length: int
    dangling: frozenset[tuple[int, int]] = frozenset()
    elapsed_ms: float = field(default=0.0, compare=False)
    edges: Mapping[int, tuple[int, ...]] = field(default_factory=dict, compare=False)
    load_errors: frozenset[int] = field(default=frozenset(), compare=False)
    repaired: bool = field(default=False, compare=False)
    edge_keys: Mapping[int, bytes] = field(default_factory=dict, compare=False)


@dataclass(frozen=True)
class WriteSet:
    """What a commit declares it will write: the edited page's ``/Contents`` entry only."""

    page_xref: int
    stream_xrefs: frozenset[int]
    new_xrefs: frozenset[int]


PACE_MS = 50.0  # how long a vector transaction may work between two pumps (measured from the end of the last one)


class Pacer:
    """The one clock of a vector delete's pumps (B7 step 7, D62; OA-20261220-03 = A).

    Every pass and every step between two native calls reports to the same pacer; ``on_yield`` (the controller's
    pump, no Qt here) runs only when ``every_ms`` of work passed since the last pump, whatever pass it fell in, so a
    small document never pumps and a large one does from its first delete on.  Callable as a pass's ``on_yield``:
    with ``finals`` the end of a pass (``done == total``) pumps in any case.  Every other pump reports
    ``done < total``.  A raising ``on_yield`` propagates: never call the pacer inside a per-object ``except``."""

    def __init__(
        self, on_yield: Callable[[int, int], None] | None, *, finals: bool = False, every_ms: float | None = None,
    ) -> None:
        self._on_yield = on_yield
        self._finals = finals
        self._every = (PACE_MS if every_ms is None else every_ms) / 1000.0
        self._last = time.perf_counter()

    def __call__(self, done: int, total: int) -> None:
        if self._on_yield is None:
            return
        if (self._finals and done >= total) or time.perf_counter() - self._last >= self._every:
            try:
                self._on_yield(done, total)
            finally:
                self._last = time.perf_counter()

    def step(self) -> None:
        """Between two steps that report no progress of their own (native calls, table walks)."""
        self(0, 1)


def _h(*parts: bytes) -> bytes:
    h = hashlib.blake2b(digest_size=16)
    for part in parts:
        h.update(len(part).to_bytes(8, "little"))
        h.update(part)
    return h.digest()


def _strip_top_level_length(text: str) -> str:
    """Remove ``/Length ...`` from the outermost dictionary only (not from strings or nested ones)."""
    out: list[str] = []
    stack: list[str] = []  # open containers: 'd' dictionary, 'a' array
    i, n = 0, len(text)
    while i < n:
        c = text[i]
        if c == "(":  # literal string, nested parentheses and escapes
            level, j = 0, i
            while j < n:
                if text[j] == "\\":
                    j += 2
                    continue
                if text[j] == "(":
                    level += 1
                elif text[j] == ")":
                    level -= 1
                    if level == 0:
                        break
                j += 1
            out.append(text[i : j + 1])
            i = j + 1
            continue
        if text.startswith("<<", i):
            stack.append("d")
            out.append("<<")
            i += 2
            continue
        if text.startswith(">>", i):
            if stack:
                stack.pop()
            out.append(">>")
            i += 2
            continue
        if c == "[":
            stack.append("a")
        elif c == "]":
            if stack:
                stack.pop()
        if c == "<":  # hex string
            j = text.find(">", i)
            j = n - 1 if j < 0 else j
            out.append(text[i : j + 1])
            i = j + 1
            continue
        if c == "%":
            j = text.find("\n", i)
            j = n - 1 if j < 0 else j
            out.append(text[i : j + 1])
            i = j + 1
            continue
        if stack == ["d"] and c == "/":
            m = _LENGTH_TOKEN_RE.match(text, i)
            if m:
                i = m.end()
                continue
        out.append(c)
        i += 1
    return "".join(out)


_WS = " \t\r\n\f\0"
# Trailer keys that describe how the file stores its cross-reference table, not the document (a classic trailer has
# none of the xref-stream ones; a save rewrites them).  /ID and /Size change on every save.
_TRAILER_SKIP = frozenset({"ID", "Size", "Length", "Prev", "W", "Index", "Filter", "DecodeParms", "Type", "XRef", "DL"})
_DELIMS = "()<>[]{}/%"
_REF_TAIL = re.compile(r"\s+\d+\s+R(?![^\s/<>\[\](){}%])")


def _skip_string(text: str, i: int) -> int:
    level = 0
    n = len(text)
    while i < n:
        if text[i] == "\\":
            i += 2
            continue
        if text[i] == "(":
            level += 1
        elif text[i] == ")":
            level -= 1
            if level == 0:
                return i + 1
        i += 1
    return n


def _skip_object(text: str, i: int) -> int:
    """End offset of the PDF object that starts at ``i`` (an indirect reference counts as one)."""
    n = len(text)
    c = text[i]
    if text.startswith("<<", i) or c == "[":
        depth = 0
        while i < n:
            if text[i] == "(":
                i = _skip_string(text, i)
                continue
            if text.startswith("<<", i):
                depth += 1
                i += 2
            elif text.startswith(">>", i):
                depth -= 1
                i += 2
            elif text[i] == "[":
                depth += 1
                i += 1
            elif text[i] == "]":
                depth -= 1
                i += 1
            elif text[i] == "<":
                i = text.find(">", i) + 1 or n
            else:
                i += 1
            if depth == 0:
                return i
        return n
    if c == "(":
        return _skip_string(text, i)
    if c == "<":
        return text.find(">", i) + 1 or n
    j = i + 1
    while j < n and text[j] not in _WS and text[j] not in _DELIMS:
        j += 1
    if c != "/" and text[i:j].isdigit():
        m = _REF_TAIL.match(text, j)
        if m:
            return m.end()
    return j


def exact_dict_items(text: str) -> list[tuple[str, str]] | None:
    """Top-level ``(key, value)`` pairs of a printed dictionary, byte-exact: names keep their ``#xx``
    escapes, strings and hex strings are verbatim.  ``None`` when ``text`` is not a dictionary."""
    t = text.strip()
    if not (t.startswith("<<") and t.endswith(">>")):
        return None
    i, end = 2, len(t) - 2
    out: list[tuple[str, str]] = []
    while True:
        while i < end and t[i] in _WS:
            i += 1
        if i >= end:
            return out
        if t[i] != "/":
            return None
        k_end = _skip_object(t, i)
        key = t[i:k_end]
        i = k_end
        while i < end and t[i] in _WS:
            i += 1
        if i >= end:
            return None
        v_end = _skip_object(t, i)
        out.append((key, t[i:v_end]))
        i = v_end


_REF_TOKEN = re.compile(r"(?<![\d.])(\d+)\s+\d+\s+R(?![^\s/<>\[\](){}%])")
_OPAQUE_START = re.compile(r"[(<%]")


def _without_opaque_tokens(text: str) -> str:
    """``text`` with literal strings (escapes, nested parentheses), hex strings and comments replaced
    by a space, so a reference scan sees only names, numbers, arrays and dictionaries.  Text without
    such a token is returned as is (one regex search, no copy)."""
    m = _OPAQUE_START.search(text)
    if m is None:
        return text
    n = len(text)
    out: list[str] = []
    last = 0
    while m is not None:
        i = m.start()
        c = text[i]
        if c == "<" and text.startswith("<<", i):
            m = _OPAQUE_START.search(text, i + 2)
            continue
        if c == "(":
            end = _skip_string(text, i)
        elif c == "<":
            end = text.find(">", i) + 1 or n
        else:  # a comment runs to the end of the line
            stop = [p for p in (text.find("\n", i), text.find("\r", i)) if p >= 0]
            end = min(stop) if stop else n
        out.append(text[last:i])
        out.append(" ")
        last = end
        m = _OPAQUE_START.search(text, end)
    out.append(text[last:])
    return "".join(out)


def _note_dangling(
    source: int, text: str, limit: int, refs: set[tuple[int, int]], out: set[tuple[int, int]]
) -> None:
    """Collect ``(source, target)`` for each reference in ``text`` (target 0 is a null by rule).  A target
    beyond the table is dangling at once; the others go to ``refs`` and are judged once every slot's
    null status is known (``_resolve_dangling``): no second read of an object."""
    if " R" not in text:
        return
    for m in _REF_TOKEN.finditer(_without_opaque_tokens(text)):
        target = int(m.group(1))
        if target == 0:
            continue
        (out if target >= limit else refs).add((source, target))


def _resolve_dangling(refs: set[tuple[int, int]], nulls: set[int], out: set[tuple[int, int]]) -> None:
    out.update(pair for pair in refs if pair[1] in nulls)


def _canon(value: str) -> str:
    """Printed PDF value with every dictionary's keys sorted and container whitespace collapsed (key order and
    spacing are not content; MuPDF re-prints dictionaries with /Type first after a save).  Strings, names,
    numbers and references stay byte-exact."""
    v = value.strip()
    if v.startswith("<<") and v.endswith(">>"):
        items = exact_dict_items(v)
        if items is None:
            return v
        return "<<" + " ".join(f"{k} {_canon(x)}" for k, x in sorted(items)) + ">>"
    if v.startswith("[") and v.endswith("]"):
        parts: list[str] = []
        i, end = 1, len(v) - 1
        while True:
            while i < end and v[i] in _WS:
                i += 1
            if i >= end:
                break
            j = _skip_object(v, i)
            if j <= i:
                return v
            parts.append(_canon(v[i:j]))
            i = j
        return "[" + " ".join(parts) + "]"
    return v


def _object_digest(doc: fitz.Document, xref: int, text: str | None = None) -> bytes:
    if text is None:
        text = xref_object_exact(doc, xref)
    if doc.xref_is_stream(xref):
        text = _strip_top_level_length(text)
        stream = doc.xref_stream_raw(xref) or b""
    else:
        stream = b""
    items = exact_dict_items(text)
    if items is not None:
        # top-level key ORDER is not content: MuPDF re-prints a dictionary with /Type first after a save, so an
        # order-sensitive digest would call every capture -> restore a change (found on real files, 2026-11-26)
        body = "\x1e".join(f"{k}\x1f{_canon(v)}" for k, v in sorted(items))
        return _h(b"D" + body.encode("utf-8", "replace"), stream)
    return _h(text.encode("utf-8", "replace"), stream)


def _key_digest(doc: fitz.Document, xref: int, skip: frozenset[str]) -> bytes:
    """Digest of a dictionary's keys with byte-exact printed values (escaped names and hex strings
    are not decoded), key order ignored."""
    text = xref_object_exact(doc, xref)
    items = exact_dict_items(text)
    if items is None:
        return _h(text.encode("utf-8", "replace"))
    skipped = {"/" + k for k in skip}
    return _h(*(f"{k}\x1f{_canon(v)}".encode("utf-8", "replace") for k, v in sorted(items) if k not in skipped))


_NULL_DIGEST = _h(b"null", b"")  # what ``_object_digest`` gives a slot printed as ``null``
_LIVE_SLOTS = frozenset({"n", "o"})  # xref entry types of a listed object (in the file or in an object stream)


class _Native:
    """MuPDF's parsed objects for one pass: the xref entry type of a slot and the indirect edges of an object.

    Keeps the ``PdfDocument`` wrapper alive for its raw pointer.  Without the low-level bindings every slot
    reads as listed (the pre-D16 behaviour) and ``edges`` raises, so a graph-dependent caller refuses."""

    def __init__(self, doc: fitz.Document) -> None:
        self.mu: Any = fitz.mupdf
        self.pdf: Any = None
        try:
            self.pdf = fitz._as_pdf_document(doc)
            self._entry = self.mu.ll_pdf_get_xref_entry_no_change
        except Exception:  # noqa: BLE001 - not a PDF or bindings missing: the slow, conservative answers
            self.pdf = None

    def slot_kind(self, xref: int) -> str:
        if self.pdf is None:
            return "n"
        entry = self._entry(self.pdf.m_internal, xref)
        return "\x00" if entry is None else str(entry.type)

    def refs(self, obj: Any) -> tuple[int, ...]:
        """Object numbers of the indirect references inside ``obj`` (not followed), one per occurrence."""
        mu = self.mu
        out: list[int] = []
        stack = [obj]
        while stack:
            o = stack.pop()
            if mu.pdf_is_indirect(o):
                out.append(int(mu.pdf_to_num(o)))
            elif mu.pdf_is_array(o):
                stack.extend(mu.pdf_array_get(o, i) for i in range(mu.pdf_array_len(o)))
            elif mu.pdf_is_dict(o):
                stack.extend(mu.pdf_dict_get_val(o, i) for i in range(mu.pdf_dict_len(o)))
        return tuple(out)

    def load(self, xref: int) -> Any:
        if self.pdf is None:
            raise RuntimeError("no parsed object graph for this document")
        return self.mu.pdf_trailer(self.pdf) if xref == TRAILER_KEY else self.mu.pdf_load_object(self.pdf, xref)

    def edges(self, xref: int) -> tuple[int, ...]:
        return self.refs(self.load(xref))


def _is_repaired(doc: fitz.Document) -> bool:
    return bool(getattr(doc, "is_repaired", False))


def _load_error_digest(exc: BaseException) -> bytes:
    return _h(b"\x00load-error", f"{type(exc).__name__}: {exc}".encode("utf-8", "replace"))


def digest_table(
    doc: fitz.Document,
    *,
    on_yield: Callable[[int, int], None] | None = None,
    yield_every_ms: int = 50,
    graph: bool = False,
    reuse: DigestTable | None = None,
) -> DigestTable:
    """One pass over every object of ``doc``.

    With ``on_yield`` the pass runs in slices: ``on_yield(done, total)`` is called every
    ``yield_every_ms`` of work (H22).  ``elapsed_ms`` is the work time, without the callbacks.
    With ``graph`` the same pass records the parsed object graph (``DigestTable.edges``, B7 D16).
    ``reuse``: an earlier graph pass over the SAME document handle; an object whose printed text is
    unchanged keeps that pass's edges instead of being walked again (D33).
    Free and unlisted slots are null slots; a listed object that fails to load is recorded, not raised.
    """
    native = _Native(doc)
    repaired_before = _is_repaired(doc)
    total = doc.xref_length()
    steps = total  # xrefs 1..total-1, then the trailer: everything is inside the timed, yielded loop
    entries: dict[int, bytes] = {}
    pages: dict[int, tuple[bytes, bytes]] = {}
    containers: set[int] = set()
    dangling: set[tuple[int, int]] = set()
    refs: set[tuple[int, int]] = set()
    nulls: set[int] = set()  # free, unlisted or ``null`` slots
    edges: dict[int, tuple[int, ...]] = {}
    edge_keys: dict[int, bytes] = {}
    load_errors: set[int] = set()
    repaired = False
    trailer = b""
    work = 0.0
    slice_start = time.perf_counter()
    page_xrefs: set[int] | None = None
    for step in range(1, steps + 1):
        if page_xrefs is None:
            page_xrefs = {doc.page_xref(i) for i in range(len(doc))}
        if step == steps:
            trailer = _key_digest(doc, TRAILER_KEY, _TRAILER_SKIP)
            _note_dangling(TRAILER_KEY, xref_object_exact(doc, TRAILER_KEY), total, refs, dangling)
            if graph:
                edges[TRAILER_KEY] = native.edges(TRAILER_KEY)
        else:
            xref = step
            if native.slot_kind(xref) not in _LIVE_SLOTS:  # free, or absent from a sparse table
                nulls.add(xref)
                entries[xref] = _NULL_DIGEST
            else:
                try:
                    text = _digest_slot(
                        doc, xref, xref in page_xrefs, total, entries, pages, containers, refs, dangling, nulls
                    )
                    if graph:
                        edges[xref], edge_keys[xref] = _graph_edges(native, doc, xref, text, reuse)
                except Exception as exc:  # noqa: BLE001 - recorded: a load error forbids in-place writes (D16)
                    if is_out_of_memory(exc):  # exhaustion is no fact about this slot (6a Carbon slice review 1)
                        raise
                    if not repaired_before and _is_repaired(doc):
                        repaired = True
                        break
                    logger.warning("digest table: object %d failed to load: %s", xref, exc)
                    load_errors.add(xref)
                    err = _load_error_digest(exc)
                    entries.pop(xref, None)
                    containers.discard(xref)
                    if xref in page_xrefs:
                        pages[xref] = (err, err)
                    else:
                        entries[xref] = err
        if on_yield is not None and step < steps and (time.perf_counter() - slice_start) * 1000.0 >= yield_every_ms:
            now = time.perf_counter()
            work += now - slice_start
            on_yield(step, steps)
            slice_start = time.perf_counter()
    _resolve_dangling(refs, nulls, dangling)
    work += time.perf_counter() - slice_start
    if on_yield is not None:
        on_yield(steps, steps)
    return DigestTable(
        entries,
        pages,
        trailer,
        frozenset(containers),
        total,
        frozenset(dangling),
        max(work * 1000.0, 1e-6),
        edges,
        frozenset(load_errors),
        repaired or (not repaired_before and _is_repaired(doc)),
        edge_keys,
    )


def _digest_slot(
    doc: fitz.Document,
    xref: int,
    is_page: bool,
    total: int,
    entries: dict[int, bytes],
    pages: dict[int, tuple[bytes, bytes]],
    containers: set[int],
    refs: set[tuple[int, int]],
    dangling: set[tuple[int, int]],
    nulls: set[int],
) -> str | None:
    """Digest one listed slot; returns the printed object it read (``None`` for a container, which is not read)."""
    if is_page:
        page_text = xref_object_exact(doc, xref)
        _note_dangling(xref, page_text, total, refs, dangling)
        contents = dict(exact_dict_items(page_text) or []).get("/Contents", "")
        pages[xref] = (
            _h(contents.encode("utf-8", "replace")),
            _key_digest(doc, xref, frozenset({"Contents"})),
        )
        return page_text
    type_kind, type_value = doc.xref_get_key(xref, "Type")
    # a container is a real stream whose /Type is a NAME; a string or a plain dictionary is not
    if type_kind == "name" and type_value in _CONTAINER_TYPES and doc.xref_is_stream(xref):
        containers.add(xref)
        return None
    text = xref_object_exact(doc, xref)
    _note_dangling(xref, text, total, refs, dangling)
    if text.strip() == "null":
        nulls.add(xref)
    entries[xref] = _object_digest(doc, xref, text)
    return text


# Every indirect reference MuPDF prints is ``<num> <gen> R``: a printed object without this shape holds none (D33).
_REF_SHAPE = re.compile(r"\d\s+R")


def _graph_edges(
    native: _Native, doc: fitz.Document, xref: int, text: str | None, reuse: DigestTable | None
) -> tuple[tuple[int, ...], bytes]:
    """The parsed-graph edges of ``xref`` and the key of the printed object they belong to (B7 D16, D33).

    MuPDF's parsed object stays the only source of edges.  Two shortcuts skip the walk, never replace it:
    a printed object identical to the one ``reuse`` walked has the same references, and a printed object
    with no ``<num> <gen> R`` shape has none."""
    if native.pdf is None:
        return native.edges(xref), b""  # raises: no parsed graph, the caller refuses
    if text is None:
        text = xref_object_exact(doc, xref)
    key = _h(text.encode("utf-8", "surrogatepass"))
    if reuse is not None and reuse.edge_keys.get(xref) == key and xref in reuse.edges:
        return reuse.edges[xref], key
    if _REF_SHAPE.search(text) is None:
        return (), key
    return native.edges(xref), key


def undeclared(before: DigestTable, after: DigestTable, write_set: WriteSet) -> list[int]:
    """Xrefs that differ between two tables and are not declared; ``-1`` is the trailer.

    Allowed to differ: the streams in ``write_set.stream_xrefs``, the xrefs in
    ``new_xrefs``, and the ``/Contents`` half of the page object ``write_set.page_xref``.
    """
    bad: set[int] = set()
    for xref in set(before.entries) | set(after.entries):
        a, b = before.entries.get(xref), after.entries.get(xref)
        if a == b:
            continue
        if xref in write_set.stream_xrefs and a is not None and b is not None:
            continue
        if xref in write_set.new_xrefs and a is None:
            continue
        bad.add(xref)
    for xref in set(before.pages) | set(after.pages):
        a2, b2 = before.pages.get(xref), after.pages.get(xref)
        if a2 == b2:
            continue
        if a2 is None or b2 is None:
            bad.add(xref)
        elif a2[1] != b2[1] or (xref != write_set.page_xref and a2[0] != b2[0]):
            bad.add(xref)
    for xref in before.containers ^ after.containers:
        if not (xref in write_set.new_xrefs and xref not in before.containers):
            bad.add(xref)
    low, high = sorted((before.xref_length, after.xref_length))
    for xref in range(low, high):
        if xref not in write_set.new_xrefs:
            bad.add(xref)
    bad.update(source for source, _target in before.dangling ^ after.dangling)  # D23
    if before.trailer != after.trailer:
        bad.add(TRAILER_KEY)
    return sorted(bad)


# --------------------------------------------------------------------------- B6 part 2 helpers (plans/b6-commit-design-astra.md)

_SCALAR = re.compile(r"^(?:-?\d+(?:\.\d*)?|\.\d+|true|false|null|/[^\s/<>\[\](){}%]*|\((?:[^()\\]|\\.)*\)|<[0-9A-Fa-f\s]*>)$")
_ONE_REF = re.compile(r"^(\d+)\s+\d+\s+R$")


@dataclass(frozen=True)
class StreamPrestate:
    xref: int
    decoded_sha256: bytes
    dictionary: tuple[tuple[str, str], ...]


@dataclass(frozen=True)
class PagePrestate:
    contents: str | None
    streams: tuple[StreamPrestate, ...]


def referrers(table: DigestTable) -> dict[int, list[int]]:
    """Target object number -> the xrefs (``TRAILER_KEY`` for the trailer) that reference it, one entry per edge,
    from a ``digest_table(..., graph=True)`` pass (B7 D16).  Orphans count: every live xref was walked."""
    out: dict[int, list[int]] = {}
    for source, targets in table.edges.items():
        for target in targets:
            out.setdefault(target, []).append(source)
    return out


def sole_page_streams(
    table: DigestTable, page_xref: int, stream_xrefs: Iterable[int], contents_array: int | None
) -> frozenset[int]:
    """The streams among ``stream_xrefs`` that ``page_xref`` owns alone on the parsed object graph (B7 D16).

    Owned: the stream's one referrer is the page (``contents_array`` None) or the page's indirect /Contents
    array, which itself has the page as its one referrer.  Any load error, a repair during the pass, or a
    table without a graph admits nothing (the caller copies)."""
    if table.load_errors or table.repaired or not table.edges:
        return frozenset()
    index = referrers(table)
    holder = page_xref
    if contents_array is not None:
        if index.get(contents_array) != [page_xref]:
            return frozenset()
        holder = contents_array
    return frozenset(x for x in stream_xrefs if index.get(x) == [holder])


def other_pages_reach(doc: fitz.Document, table: DigestTable, page_xref: int) -> frozenset[int]:
    """Every non-page object the pages other than ``page_xref`` reach on the graph of ``table``: content streams,
    resources (inherited ones included, with their holding /Pages node), annotations and what they reach.
    /Parent is not followed and page objects stop the walk (their own state is rule B's ``pages`` half)."""
    native = _Native(doc)
    page_set = set(table.pages)
    roots: list[int] = []
    for i in range(len(doc)):
        other = doc.page_xref(i)
        if other == page_xref:
            continue
        roots.extend(_page_roots(native, other))
    seen: set[int] = set()
    stack = [x for x in roots if x not in page_set]
    while stack:
        x = stack.pop()
        if x in seen:
            continue
        seen.add(x)
        stack.extend(t for t in table.edges.get(x, ()) if t not in seen and t not in page_set)
    return frozenset(seen)


_MAX_TREE_DEPTH = 64


def _page_roots(native: _Native, page_xref: int) -> list[int]:
    mu = native.mu
    page = native.load(page_xref)
    roots: list[int] = []
    has_resources = False
    for i in range(mu.pdf_dict_len(page)):
        key = mu.pdf_to_name(mu.pdf_dict_get_key(page, i))
        if key == "Parent":
            continue
        value = mu.pdf_dict_get_val(page, i)
        # MuPDF 1.27 reads a direct null as absent and inherits (r2 S1, measured).  A reference resolving to null
        # does not inherit there (measured), but pdf_is_null resolves it and the walk climbs anyway: a larger reach
        # only makes the outcome check stricter.
        has_resources = has_resources or (key == "Resources" and not mu.pdf_is_null(value))
        roots.extend(native.refs(value))
    node = mu.pdf_dict_gets(page, "Parent")
    for _ in range(_MAX_TREE_DEPTH):
        if has_resources or not mu.pdf_is_indirect(node):
            break
        holder = int(mu.pdf_to_num(node))
        loaded = native.load(holder)
        value = mu.pdf_dict_gets(loaded, "Resources")
        if not mu.pdf_is_null(value):
            roots.append(holder)
            roots.extend(native.refs(value))
            break
        node = mu.pdf_dict_gets(loaded, "Parent")
    return roots


def _resolve_scalar(doc: fitz.Document, value: str) -> str:
    m = _ONE_REF.match(value.strip())
    if not m:
        return value
    try:
        printed = xref_object_exact(doc, int(m.group(1))).strip()
    except Exception as exc:  # noqa: BLE001 - a missing or unreadable target stays an identifiable reference
        if is_out_of_memory(exc):
            raise
        return value
    return printed if _SCALAR.match(printed) else value


def vector_page_prestate(doc: fitz.Document, page: fitz.Page) -> PagePrestate:
    """Normal form of what a vector commit may touch on ``page``: the printed top-level /Contents value and, per
    content stream in order, the decoded SHA-256 and the sorted dictionary without /Length (an indirect scalar value
    is replaced by its printed scalar; any other reference stays identifiable).  A failed read raises."""
    items = exact_dict_items(xref_object_exact(doc, page.xref))
    contents = None
    if items is not None:
        contents = next((v.strip() for k, v in items if k == "/Contents"), None)
    streams: list[StreamPrestate] = []
    for xref in page.get_contents():
        decoded = doc.xref_stream(xref)
        text = xref_object_exact(doc, xref)
        parsed = exact_dict_items(text)
        if parsed is None:
            raise ValueError(f"object {xref} has no readable dictionary")
        dictionary = tuple(sorted((k, _resolve_scalar(doc, v)) for k, v in parsed if k != "/Length"))
        streams.append(StreamPrestate(int(xref), hashlib.sha256(decoded or b"").digest(), dictionary))
    return PagePrestate(contents, tuple(streams))


_PACK_MAGIC = b"VDT1"
_ENTRY = struct.Struct("<I16s")
_PAGE = struct.Struct("<I16s16s")
_U32 = struct.Struct("<I")
_EDGE = struct.Struct("<iI")


class PackedTable(bytes):
    """A :class:`DigestTable` in the form a history command stores it (B7 drafts 6a, design 2.7, I-15): one bytes
    blob, ``xref_length`` first, then the sorted ``(xref uint32, 16-byte digest)`` entries (about 20 B per xref), the
    pages, containers, trailer and dangling pairs.  No ``edges`` / ``edge_keys``: equivalence does not read them.
    Plain ``bytes`` to everything else, so the undo budget counts it (``_snapshot_chunks``)."""

    @property
    def xref_length(self) -> int:
        return int(_U32.unpack_from(self, len(_PACK_MAGIC))[0])


def pack_table(table: DigestTable) -> PackedTable:
    """The stored form of ``table`` (see :class:`PackedTable`); the same packer serves the stored and the fresh side."""
    out = bytearray(_PACK_MAGIC)
    out += _U32.pack(table.xref_length)
    out += _U32.pack(len(table.entries))
    for xref in sorted(table.entries):
        out += _ENTRY.pack(xref, table.entries[xref])
    out += _U32.pack(len(table.pages))
    for xref in sorted(table.pages):
        rest, contents = table.pages[xref][1], table.pages[xref][0]
        out += _PAGE.pack(xref, contents, rest)
    out += _U32.pack(len(table.containers))
    for xref in sorted(table.containers):
        out += _U32.pack(xref)
    out += _U32.pack(len(table.trailer)) + table.trailer
    out += _U32.pack(len(table.dangling))
    for source, target in sorted(table.dangling):
        out += _EDGE.pack(source, target)
    return PackedTable(bytes(out))


@dataclass(frozen=True)
class _Sections:
    xref_length: int
    entries: memoryview
    pages: memoryview
    containers: frozenset[int]
    trailer: bytes
    dangling: memoryview


def _sections(blob: bytes) -> _Sections:
    """Views into a packed table (no copy of the entries; the containers are a handful of numbers)."""
    view = memoryview(blob)
    if bytes(view[: len(_PACK_MAGIC)]) != _PACK_MAGIC:
        raise ValueError("not a packed digest table")
    at = len(_PACK_MAGIC)
    (length,) = _U32.unpack_from(view, at)
    at += 4

    def block(size: int) -> memoryview:
        nonlocal at
        (count,) = _U32.unpack_from(view, at)
        at += 4
        part = view[at : at + count * size]
        at += count * size
        return part

    entries = block(_ENTRY.size)
    pages = block(_PAGE.size)
    held = block(_U32.size)
    containers = frozenset(int(_U32.unpack_from(held, i)[0]) for i in range(0, len(held), _U32.size))
    (size,) = _U32.unpack_from(view, at)
    trailer = bytes(view[at + 4 : at + 4 + size])
    at += 4 + size
    dangling = block(_EDGE.size)
    return _Sections(int(length), entries, pages, containers, trailer, dangling)


def _as_packed(table: DigestTable | bytes) -> bytes:
    return pack_table(table) if isinstance(table, DigestTable) else table


def _without_moved_nulls(entries: memoryview, moved: frozenset[int]) -> bytes | memoryview:
    """``entries`` without the records of ``moved`` xrefs whose digest is the null slot's (the moved-container rule)."""
    if not moved:
        return entries
    count = len(entries) // _ENTRY.size
    cut: list[int] = []
    for xref in moved:
        lo, hi = 0, count
        while lo < hi:  # binary search: the records are sorted by xref
            mid = (lo + hi) // 2
            if _ENTRY.unpack_from(entries, mid * _ENTRY.size)[0] < xref:
                lo = mid + 1
            else:
                hi = mid
        if lo < count:
            found, digest = _ENTRY.unpack_from(entries, lo * _ENTRY.size)
            if found == xref and digest == _NULL_DIGEST:
                cut.append(lo)
    if not cut:
        return entries
    parts: list[bytes] = []
    last = 0
    for index in sorted(cut):
        parts.append(bytes(entries[last * _ENTRY.size : index * _ENTRY.size]))
        last = index + 1
    parts.append(bytes(entries[last * _ENTRY.size :]))
    return b"".join(parts)


def equivalent(a: DigestTable | bytes, b: DigestTable | bytes) -> bool:
    """Equality that survives a save.  A save may drop or add object-stream and xref-stream CONTAINER slots (after a
    garbage=0 save they are free ``null`` slots); a container slot that is a free slot in the other table is the same
    state.  Everything else must be equal.  Used to verify a restore and an undo/redo; rule B (``undeclared``)
    between T0 and T1 inside one live document stays strict about containers.

    One implementation over the PACKED form (B7 drafts 6a): either side may be a :class:`DigestTable` (packed here)
    or a stored :class:`PackedTable`; a stored blob is never unpacked into a dict (peak memory, design 2.7)."""
    sa, sb = _sections(_as_packed(a)), _sections(_as_packed(b))
    if (
        sa.xref_length != sb.xref_length
        or sa.pages != sb.pages
        or sa.trailer != sb.trailer
        or sa.dangling != sb.dangling
    ):
        return False
    moved = sa.containers ^ sb.containers
    return _without_moved_nulls(sa.entries, moved) == _without_moved_nulls(sb.entries, moved)


def differing_xrefs(table: DigestTable, stored: bytes, limit: int = 20) -> list[int]:
    """Up to ``limit`` xrefs whose entry differs between a fresh ``table`` and a stored packed one (for the log of a
    refused Undo/Redo; only called after a mismatch)."""
    entries = _sections(stored).entries
    out: list[int] = []
    seen: set[int] = set()
    for at in range(0, len(entries), _ENTRY.size):
        xref, digest = _ENTRY.unpack_from(entries, at)
        seen.add(xref)
        if table.entries.get(xref) != digest:
            out.append(int(xref))
    out.extend(x for x in table.entries if x not in seen)
    return sorted(out)[:limit]


@dataclass(frozen=True)
class BoundaryExactness:
    """What a vector delete's draft was made exact with (``commit._match_source``), stored with its history command
    so an Undo/Redo candidate gets the same put-back (B7 drafts 6a, design 2.2): the table length the digest table
    was taken at, the indirect ``/Length`` references that were put back (``{stream xref: "N G R"}``), the trailer's
    document entries (exact text) and the page object list."""

    xref_length: int
    length_refs: Mapping[int, str]
    trailer: Mapping[str, str]
    page_xrefs: tuple[int, ...]

    def to_bytes(self) -> bytes:
        """A deterministic serialisation, counted by the undo budget (``VectorDeleteCommand._snapshot_chunks``)."""
        refs = ";".join(f"{x}={v}" for x, v in sorted(self.length_refs.items()))
        trailer = ";".join(f"{k}={v}" for k, v in sorted(self.trailer.items()))
        pages = ",".join(str(x) for x in self.page_xrefs)
        return f"{self.xref_length}|{refs}|{trailer}|{pages}".encode("utf-8", "surrogatepass")
