"""Bounded snapshot of the page's ExtGState pen and alpha setters for vector scans.

B7 drafts 6c (plans/b7-drafts-6c-design.md 2.1, 2.6, C-6, C-8, section 9): one capture per page per published
revision returns ``ExtGStateCapture(table, digest, deps)``; later consumers run :func:`identity_holds` over ``deps``
(one tight print per recorded object, no lexing, no inflating) instead of resolving again.  The duplicate-key proof
reads the holder's raw bytes on a handle opened from a file and records its verdict in a per-model
:class:`ExtGStateAttestations`; on a handle the session serialized, only that map decides.
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import numbers
import struct
import sys
from collections.abc import Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    import fitz

logger = logging.getLogger(__name__)

# (/LW, /LC, /LJ, /ML, /ca, /CA) of one admitted state; None keeps the field the state does not set.
StateUpdate = tuple[float | None, int | None, int | None, float | None, float | None, float | None]
ExtGStateTable = Mapping[bytes, StateUpdate]
EMPTY_EXTGSTATE: ExtGStateTable = MappingProxyType({})
# an identity sentinel (scanners test it with ``is``): an unknown state, pen AND alpha
UNKNOWN_PEN = (math.nan, math.nan, math.nan, math.nan, math.nan, math.nan)

MAX_PAGE_HOPS = 8
MAX_INDIRECT_HOPS = 4
MAX_STATE_ENTRIES = 4096
MAX_NAME_BYTES = 127
MAX_TABLE_BYTES = 1 << 20
MAX_INFLATED_BYTES = 4 << 20  # C-8: object-stream bytes one resolve may inflate
MAX_LEXED_BYTES = 1 << 20  # C-8: raw bytes one resolve may lex (headers and proofs)
MAX_ATTESTATIONS = 8192  # C-6 (c): verdicts one map records; nothing new past it, nothing ever dropped
_MAX_SOURCE_DEPTH = 256

_NONNEGATIVE = frozenset({"LW", "SM", "FL"})
_BOOLEAN = frozenset({"OP", "op", "SA"})
_CAP_JOIN = frozenset({"LC", "LJ"})
_NAMES = {
    "Type": {"ExtGState"},
    "SMask": {"None"},
    "TR": {"Identity", "Default"},
    "TR2": {"Identity", "Default"},
}
_ALLOWED = _NONNEGATIVE | _BOOLEAN | _CAP_JOIN | _NAMES.keys() | {
    "ca", "CA", "BM", "AIS", "OPM", "RI", "ML",
}
_INT_FIELDS = (1, 2)  # /LC /LJ
_FIELD_MIN = (0.0, 0, 0, 1.0, 0.0, 0.0)
_FIELD_MAX = (math.inf, 2, 2, math.inf, 1.0, 1.0)
_DIGEST_TAG = b"B7-EXTGSTATE-TABLE-1\x00"


class _OverBudget(Exception):
    """Discard the whole snapshot and scan the page with bytes only."""


class _NoFileProof(Exception):
    """The file cannot prove a holder free of repeated keys (its xref entry no longer says where it was read from, its
    object stream is held in memory, the bytes do not parse): the attestation map decides instead, or the page is over
    budget."""


# ----------------------------------------------------------------------------- the table, its rows and its digest


def _float32(value: float) -> float:
    """``value`` rounded to float32 (what MuPDF reads), with -0.0 folded into 0.0."""
    try:
        return struct.unpack("<f", struct.pack("<f", value))[0] + 0.0
    except OverflowError:
        raise ValueError("ExtGState value beyond float32 range") from None


def _checked_name(name: object) -> bytes:
    """``/`` and 0 to 127 decoded bytes: the empty name ``/`` is a legal PDF name."""
    if type(name) is not bytes or not name.startswith(b"/") or len(name) - 1 > MAX_NAME_BYTES:
        raise ValueError("an ExtGState table name is /name bytes of at most 127 decoded bytes")
    return name


def _checked_update(update: object) -> StateUpdate:
    if not isinstance(update, tuple) or len(update) != 6:
        raise ValueError("an ExtGState update has six fields")
    out: list[Any] = []
    for k, value in enumerate(update):
        if value is None:
            out.append(None)
            continue
        if isinstance(value, bool) or not isinstance(value, numbers.Real):
            raise ValueError("an ExtGState field is a number or None")
        if k in _INT_FIELDS:
            if not isinstance(value, numbers.Integral):
                raise ValueError("an ExtGState cap or join is an integer")
            value = int(value)
        else:
            try:
                value = float(value)
            except OverflowError:
                raise ValueError("ExtGState value beyond float range") from None
            if not math.isfinite(value):
                raise ValueError("an ExtGState value is finite")
            value = _float32(value)
        if not _FIELD_MIN[k] <= value <= _FIELD_MAX[k]:
            raise ValueError("an ExtGState value outside its range")
        out.append(value)
    return tuple(out)  # type: ignore[return-value]


def frozen_table(table: Mapping[bytes, StateUpdate]) -> ExtGStateTable:
    """A validated, immutable copy of ``table`` in name order (float32 values, -0.0 folded).  ``ValueError`` when it
    is not a table the resolver could have produced."""
    if table is EMPTY_EXTGSTATE or not table:
        return EMPTY_EXTGSTATE
    if len(table) > MAX_STATE_ENTRIES:
        raise ValueError("an ExtGState table over the entry budget")
    names = [_checked_name(name) for name in table]
    return MappingProxyType({name: _checked_update(table[name]) for name in sorted(names)})


def table_digest(table: Mapping[bytes, StateUpdate]) -> bytes:
    """sha256 of the table (design 2.6): a version tag, rows in decoded-name byte order, length-prefixed names, an
    explicit tag per field (KEEP or a value), float32 values and integer cap/join.  No xref enters it."""
    return _digest_of_frozen(frozen_table(table))


def _digest_of_frozen(frozen: ExtGStateTable) -> bytes:
    """:func:`table_digest` of a table :func:`frozen_table` just returned (no second validation pass)."""
    h = hashlib.sha256(_DIGEST_TAG)
    h.update(struct.pack("<I", len(frozen)))
    for name, update in frozen.items():
        h.update(struct.pack("<I", len(name)))
        h.update(name)
        for k, value in enumerate(update):
            if value is None:
                h.update(b"\x00")
            elif k in _INT_FIELDS:
                h.update(b"\x02" + struct.pack("<q", value))
            else:
                h.update(b"\x01" + struct.pack("<f", value))
    return h.digest()


EMPTY_DIGEST = table_digest(EMPTY_EXTGSTATE)


def table_rows(table: Mapping[bytes, StateUpdate]) -> list[list[Any]]:
    """JSON rows ``[name hex, lw, lc, lj, ml, ca, CA]`` in name order (the transport file; the child job later)."""
    return [[name.hex(), *update] for name, update in frozen_table(table).items()]


def table_from_rows(rows: object) -> ExtGStateTable:
    """The table of :func:`table_rows`; ``ValueError`` for a malformed, unsorted or repeated row."""
    if not isinstance(rows, list) or len(rows) > MAX_STATE_ENTRIES:
        raise ValueError("bad ExtGState rows")
    out: dict[bytes, StateUpdate] = {}
    previous = b""
    for row in rows:
        if not isinstance(row, list) or len(row) != 7 or type(row[0]) is not str:
            raise ValueError("bad ExtGState row")
        name = _checked_name(bytes.fromhex(row[0]))
        if name <= previous:
            raise ValueError("ExtGState rows are not sorted by name or repeat a name")
        previous = name
        out[name] = _checked_update(tuple(row[1:]))
    return MappingProxyType(out) if out else EMPTY_EXTGSTATE


# ----------------------------------------------------------------------------- C-6 the attestation map


class ExtGStateAttestations:
    """Per-model duplicate-key verdicts, keyed by (decoded state name, sha256 of the tight print of the state
    dictionary as the resolver resolved it).  A refusal dominates a proof and never expires; past ``limit`` keys
    nothing new is recorded and existing keys are never dropped (design C-6)."""

    def __init__(self, limit: int = MAX_ATTESTATIONS) -> None:
        self.limit = limit
        self._refused: dict[tuple[bytes, bytes], bool] = {}
        self._refusals = 0

    def __len__(self) -> int:
        return len(self._refused)

    @property
    def refusals(self) -> int:
        return self._refusals

    def refused(self, name: bytes, digest: bytes) -> bool | None:
        """True: a refusal is recorded; False: only proofs; None: nothing recorded (a miss)."""
        return self._refused.get((name, digest))

    def record(self, name: bytes, digest: bytes, *, refused: bool) -> bool:
        """Record one verdict; False when the key is new and the map is full (nothing recorded)."""
        key = (name, digest)
        old = self._refused.get(key)
        if old is None:
            if len(self._refused) >= self.limit:
                return False
            self._refused[key] = refused
            self._refusals += refused
        elif refused and not old:
            self._refused[key] = True
            self._refusals += 1
        return True


# ----------------------------------------------------------------------------- 9.1-9.2 capture and identity


@dataclass(frozen=True)
class ExtGStateDeps:
    """What a capture read: per object ``(num, gen, xref entry type, entry gen, entry offset, in-memory stream buffer,
    reals, sha256 of the tight print)`` (``None`` for the digest when it could not be read, see :func:`_fingerprint`),
    the provenance and the map's refusal count."""

    objects: tuple[tuple[Any, ...], ...]
    serialized: bool
    refusals: int
    attestations: ExtGStateAttestations | None = field(default=None, compare=False, repr=False)


@dataclass(frozen=True)
class ExtGStateCapture:
    """``own_bytes``: an estimate of the memory this capture holds alone; ``shared``: the :class:`_MemoEntry` whose table
    and dependency records it reuses (counted once for all the pages that share it), else None."""

    table: ExtGStateTable
    digest: bytes
    deps: ExtGStateDeps
    own_bytes: int = field(default=0, compare=False)
    shared: Any = field(default=None, compare=False, repr=False)


class _MemoEntry:
    """What every page that shares one indirect ``/Resources`` object shares: the frozen table, its digest and the
    records of the objects read below ``/Resources`` (the ExtGState dictionary, the states, the containers lexed)."""

    __slots__ = ("attested_only", "chain", "digest", "nbytes", "refusals", "suffix", "table")

    def __init__(self, chain: tuple[Any, ...], suffix: dict[int, tuple[Any, ...]], attested_only: bool, refusals: int) -> None:
        self.chain = chain  # the records of the references from the page's /Resources to the dictionary
        self.suffix = suffix
        self.attested_only = attested_only
        self.refusals = refusals
        self.table: ExtGStateTable = EMPTY_EXTGSTATE
        self.digest = b""
        self.nbytes = 0


class ResourcesMemo:
    """Captures that share an indirect ``/Resources`` object resolve it once (B7 drafts 6c (e)).  Valid for ONE live
    handle and published revision (the model makes one per stamp).  A hit is not trusted by itself: the capture that
    used it runs the identity check over all its records, and the caller then resolves again without the memo when that
    fails (:func:`capture_extgstate` reports ``used``)."""

    MAX_BYTES = 16 << 20  # what the memo itself may pin; the captures that use an entry hold it on their own

    def __init__(self) -> None:
        self.entries: dict[tuple[tuple[int, ...], bool], _MemoEntry] = {}
        self.hits = 0
        self.nbytes = 0

    def publish(self, key: tuple[tuple[int, ...], bool], entry: _MemoEntry) -> None:
        """Keep ``entry`` for the pages after it; past ``MAX_BYTES`` the memo starts over (a page that holds an entry
        keeps it alive, so this only stops the memo pinning tables no capture holds any more)."""
        old = self.entries.pop(key, None)
        if old is not None:
            self.nbytes -= old.nbytes
        if self.nbytes + entry.nbytes > self.MAX_BYTES:
            self.clear()
        self.entries[key] = entry
        self.nbytes += entry.nbytes

    def discard(self, entry: _MemoEntry) -> None:
        for key in [k for k, v in self.entries.items() if v is entry]:
            self.nbytes -= self.entries.pop(key).nbytes

    def clear(self) -> None:
        self.entries.clear()
        self.nbytes = 0


def _record_bytes(record: tuple[Any, ...]) -> int:
    """A rough resident size of one dependency record (tuple, reals, 32-byte digest, a few ints)."""
    reals = record[6] if len(record) > 6 and record[6] else ()
    return sys.getsizeof(record) + 65 + sys.getsizeof(reals) + 56 * len(reals) + 84


def _table_bytes(table: ExtGStateTable) -> int:
    if not table:
        return 0
    total = sys.getsizeof(table) + 232  # the proxy and its dictionary
    for name, update in table.items():
        total += sys.getsizeof(name) + sys.getsizeof(update) + 24 * sum(value is not None for value in update) + 64
    return total


def _print_tight(mu: Any, obj: Any) -> bytes:
    """MuPDF's tight print of ``obj`` (an indirect reference inside it prints as ``n g R``, never followed)."""
    import fitz

    printer = getattr(fitz, "JM_object_to_buffer", None)
    if printer is None:
        raise RuntimeError("this PyMuPDF lacks JM_object_to_buffer: no ExtGState identity")
    return bytes(mu.fz_buffer_extract_copy(printer(obj, 1, 0)))


def _reals(mu: Any, obj: Any) -> tuple[tuple[int, float], ...]:
    """(leaf position in print order, value) of every real number inside ``obj``, references not followed.

    The tight print writes an integral real like the integer (``/LC 1.0`` as ``/LC 1``) while ``_valid`` admits only
    the integer, so the print alone is not a typed encoding; the print plus these positions is.  ``ValueError`` past
    the source depth (the record is then unreadable: a miss)."""
    found: list[tuple[int, float]] = []
    leaf = 0
    stack = [(obj.m_internal, 0)]
    while stack:
        item, depth = stack.pop()
        if mu.ll_pdf_is_indirect(item):
            leaf += 1
        elif mu.ll_pdf_is_real(item):
            found.append((leaf, mu.ll_pdf_to_real(item)))
            leaf += 1
        elif mu.ll_pdf_is_dict(item):
            if depth == _MAX_SOURCE_DEPTH:
                raise ValueError("ExtGState dependency nested too deep")
            children = [mu.ll_pdf_dict_get_val(item, i) for i in range(mu.ll_pdf_dict_len(item))]
            stack.extend((child, depth + 1) for child in reversed(children))
        elif mu.ll_pdf_is_array(item):
            if depth == _MAX_SOURCE_DEPTH:
                raise ValueError("ExtGState dependency nested too deep")
            children = [mu.ll_pdf_array_get(item, i) for i in range(mu.ll_pdf_array_len(item))]
            stack.extend((child, depth + 1) for child in reversed(children))
        else:
            leaf += 1
    return tuple(found)


def _unreadable(num: int, gen: int) -> tuple[Any, ...]:
    """The record of an object that could not be read: it never verifies."""
    return (num, gen, None, None, None, None, None, None)


def _fingerprint(mu: Any, pdf: Any, num: int, gen: int, resolved: Any = None) -> tuple[Any, ...]:
    """One dependency record ``(num, gen, xref entry type, entry gen, entry offset, the entry holds an in-memory stream
    buffer, :func:`_reals`, sha256 of the tight print)``; a number outside the xref or a free entry is recorded as such.
    The print digest stays last and untyped: it is also the attestation key of an indirect state (``_state_digest``),
    which must not tell ``/LW 2.0`` from the ``/LW 2`` a serialization writes.
    ``resolved``: the object ``num gen R`` already resolved to (the capture has it in hand), else it is resolved here."""
    if not 0 < num < mu.pdf_xref_len(pdf):
        return (num, gen, "", 0, 0, False, (), hashlib.sha256(b"null").digest())
    entry = mu.ll_pdf_get_xref_entry_no_change(pdf.m_internal, num)
    if entry is None:
        kind, entry_gen, offset, buffered = "", 0, 0, False
    else:
        kind, entry_gen, offset, buffered = str(entry.type), int(entry.gen), int(entry.ofs), entry.stm_buf is not None
    obj = mu.pdf_resolve_indirect(mu.pdf_new_indirect(pdf, num, gen)) if resolved is None else resolved
    return (num, gen, kind, entry_gen, offset, buffered, _reals(mu, obj), hashlib.sha256(_print_tight(mu, obj)).digest())


def _pdf_of(mupdf: Any, doc: fitz.Document) -> Any:
    """The MuPDF PDF document of an open PDF; a closed or non-PDF handle would be a NULL pointer in C (a segfault)."""
    if doc.is_closed or not doc.is_pdf:
        raise ValueError("not an open PDF document")
    return mupdf.pdf_document_from_fz_document(doc.this)


def capture_extgstate(
    doc: fitz.Document,
    page_xref: int,
    *,
    attestations: ExtGStateAttestations | None,
    serialized: bool,
    memo: ResourcesMemo | None = None,
) -> ExtGStateCapture:
    """Resolve the page's table once and record every input the resolve read (design 9.1, 9.2).

    ``memo`` (6c (e)): pages that share an indirect ``/Resources`` object reuse the table and the records of the first
    one that resolved it, when the references down to it and the map's refusal count are unchanged; the caller verifies
    the whole capture (:func:`identity_holds`) and retries without the memo when it does not hold.

    ``serialized``: the handle was produced by the session serializing (a delete draft, an Undo/Redo candidate): no
    file proof runs and ``attestations`` decides each admitted state, a miss making the page over budget.  Otherwise
    (a handle opened from a file) the file proof always runs, wins, and its verdict is recorded in ``attestations``.
    Over budget or unreadable: the EMPTY table (bytes-only), logged."""
    from fitz import mupdf

    resolver = _Resolver(mupdf, None, attestations=attestations, serialized=serialized, memo=memo)
    hit = fresh = None
    try:
        resolver.pdf = _pdf_of(mupdf, doc)
        resolved = resolver.resolve(page_xref)
        hit, fresh = resolver.hit, resolver.fresh
        table = hit.table if hit is not None else frozen_table(resolved)  # a hit's table is already frozen
    except _OverBudget as exc:
        hit = fresh = None
        logger.info("ExtGState snapshot of page xref %d over budget (bytes-only): %s", page_xref, exc)
        table = EMPTY_EXTGSTATE
    except (mupdf.FzErrorBase, RuntimeError, ValueError) as exc:
        hit = fresh = None
        logger.debug("ExtGState snapshot of page xref %d unreadable (bytes-only): %s", page_xref, exc)
        table = EMPTY_EXTGSTATE
    refusals = attestations.refusals if attestations is not None else 0
    shared = hit
    if fresh is not None and memo is not None and resolver.memo_key is not None:
        # the first resolve of this /Resources: publish what the pages after it may reuse, when every record in it
        # could be read (an unreadable one never verifies: no page could reuse it)
        fresh.table = table
        fresh.digest = _digest_of_frozen(table)
        fresh.refusals = refusals
        fresh.attested_only = resolver.attested_only
        fresh.nbytes = _table_bytes(table) + sum(_record_bytes(r) for r in fresh.suffix.values())
        if all(r[-1] is not None for r in fresh.suffix.values()):
            memo.publish(resolver.memo_key, fresh)
        shared = fresh
    deps = ExtGStateDeps(tuple(resolver.deps.values()), serialized, refusals, attestations)
    digest = shared.digest if shared is not None else _digest_of_frozen(table)
    own = 8 * len(deps.objects) + (0 if shared is not None else _table_bytes(table))
    own += sum(_record_bytes(r) for num, r in resolver.deps.items() if shared is None or shared.suffix.get(num) is not r)
    return ExtGStateCapture(table, digest, deps, own, shared)


def identity_holds(
    doc: fitz.Document, deps: ExtGStateDeps, attestations: ExtGStateAttestations | None, *, serialized: bool,
) -> bool:
    """True when a fresh capture would read exactly what ``deps`` recorded: the same provenance, the same map and
    refusal count, and every object with the same xref entry and the same tight print.  Any difference, any read
    failure, anything unverifiable: False.  Prints one object per dependency; lexes and inflates nothing."""
    if deps.serialized != serialized or deps.attestations is not attestations:
        return False
    if (attestations.refusals if attestations is not None else 0) != deps.refusals:
        return False
    if not deps.objects:
        return True
    from fitz import mupdf

    record: tuple[Any, ...] = (None,)
    try:
        pdf = _pdf_of(mupdf, doc)
        for record in deps.objects:
            if record[-1] is None or _fingerprint(mupdf, pdf, record[0], record[1]) != record:
                return False
    except (mupdf.FzErrorBase, RuntimeError, ValueError, AttributeError, TypeError) as exc:
        logger.debug("ExtGState identity check could not read object %s (a miss): %s: %s", record[0], type(exc).__name__, exc)
        return False
    return True


def layout_moved(doc: fitz.Document, deps: ExtGStateDeps) -> bool:
    """True when an object ``deps`` recorded in an object stream (entry type ``o``) now has an ``n`` entry: a MuPDF
    write of the live handle moves every such entry (D60).  Reads xref entries only; any failure: False."""
    from fitz import mupdf

    try:
        pdf = _pdf_of(mupdf, doc)
        length = mupdf.pdf_xref_len(pdf)
        for record in deps.objects:
            if record[2] == "o" and 0 < record[0] < length:
                entry = mupdf.ll_pdf_get_xref_entry_no_change(pdf.m_internal, record[0])
                if entry is not None and str(entry.type) == "n":
                    return True
    except (mupdf.FzErrorBase, RuntimeError, ValueError, AttributeError, TypeError) as exc:
        logger.debug("ExtGState layout check could not read the xref (no move assumed): %s: %s", type(exc).__name__, exc)
        return False
    return False


def layout_only_drift(stored: ExtGStateDeps, fresh: ExtGStateDeps) -> bool:
    """True when ``fresh`` (a capture taken now) differs from ``stored`` ONLY by object-stream entries that became
    plain ones (D60, fix b'): every record that differs is a strict ``o`` -> ``n`` move of the same object (same
    number and generation, same entry offset and stream-buffer flag, the same reals and print digest; the entry
    gen may change, it is the ObjStm index of an ``o`` entry); a stored record missing from ``fresh`` must be the
    object stream that held a moved object (nothing is read from it any more); ``fresh`` reads nothing ``stored`` did
    not.  Same provenance, map and refusal count; at least one move.  Pure: compares the two record sets only."""
    if fresh.serialized != stored.serialized or fresh.attestations is not stored.attestations:
        return False
    if fresh.refusals != stored.refusals:
        return False
    old = {record[0]: record for record in stored.objects}
    new = {record[0]: record for record in fresh.objects}
    if len(old) != len(stored.objects) or len(new) != len(fresh.objects) or not new.keys() <= old.keys():
        return False
    moved: set[int] = set()
    for num, record in new.items():
        before = old[num]
        if record[-1] is None or before[-1] is None:
            return False
        if record == before:
            continue
        if before[2] != "o" or record[2] != "n":
            return False
        if (record[0], record[1], record[4], record[5], record[6], record[7]) != (
            before[0], before[1], before[4], before[5], before[6], before[7]
        ):
            return False
        moved.add(num)
    if not moved:
        return False
    containers = {old[num][4] for num in moved}
    return all(num in containers for num in old.keys() - new.keys())


def resolve_extgstate(doc: fitz.Document, page_xref: int) -> ExtGStateTable:
    """The table alone, as before 6c: the file proof runs and nothing is recorded (no map)."""
    return capture_extgstate(doc, page_xref, attestations=None, serialized=False).table


# ----------------------------------------------------------------------------- the resolver


class _Container:
    """One object stream, inflated once per resolve, its header lexed once into (number, offset) pairs."""

    def __init__(self, buffer: Any, size: int, first: int, pairs: list[tuple[int, int]]) -> None:
        self.buffer = buffer
        self.size = size
        self.first = first
        self.pairs = pairs


def _lex_header(mu: Any, buffer: Any, count: int, first: int) -> tuple[list[tuple[int, int]], int]:
    """The ``count`` (number, offset) pairs before ``/First`` and the bytes lexed for them."""
    stream = mu.fz_open_buffer(buffer)
    with _source_window(mu, stream.m_internal, 0, first) as bounded:
        reader = _RawStateNames(mu, bounded)
        pairs = []
        for k in range(count):
            number = reader.integer()
            pairs.append((number, reader.integer(advance=k < count - 1)))  # the window ends at /First
        return pairs, mu.ll_fz_tell(bounded)


class _Resolver:
    def __init__(
        self, mu: Any, pdf: Any, *, attestations: ExtGStateAttestations | None, serialized: bool,
        memo: ResourcesMemo | None = None,
    ) -> None:
        self.mu = mu
        self.pdf = pdf
        self.attestations = attestations
        self.serialized = serialized
        self.memo = memo
        self.memo_key: tuple[tuple[int, ...], bool] | None = None
        self.hit: _MemoEntry | None = None  # the memo entry this resolve reused
        self.fresh: _MemoEntry | None = None  # the entry this resolve fills for the memo (published by the caller)
        self.suffix_deps: dict[int, tuple[Any, ...]] | None = None  # records of everything read below /Resources
        self.resources_chain: list[int] = []  # the numbers of the references from /Resources to its dictionary
        self.deps: dict[int, tuple[Any, ...]] = {}
        self.inflated = 0
        self.lexed = 0
        self.containers: dict[int, _Container] = {}
        self.attested_only = serialized

    def _note(self, num: int, gen: int = 0, resolved: Any = None) -> None:
        """Record one indirect object the resolve dereferenced or lexed (design 9.2)."""
        record = self.deps.get(num)
        if record is None:
            try:
                record = _fingerprint(self.mu, self.pdf, num, gen, resolved)
            except (self.mu.FzErrorBase, RuntimeError, ValueError) as exc:
                logger.debug("ExtGState dependency %d %d R unreadable (its identity misses): %s: %s", num, gen, type(exc).__name__, exc)
                record = _unreadable(num, gen)
            self.deps[num] = record
        if self.suffix_deps is not None:  # an object the page itself read first is still part of what the table read
            self.suffix_deps.setdefault(num, record)

    def _direct(self, obj: Any, chain: list[int] | None = None) -> Any:
        mu = self.mu
        seen: set[tuple[int, int]] = set()
        while mu.pdf_is_indirect(obj):
            ref = (mu.pdf_to_num(obj), mu.pdf_to_gen(obj))
            if chain is not None:
                chain.append(ref[0])
            if ref in seen:
                self._note(*ref)
                return None
            if len(seen) == MAX_INDIRECT_HOPS:
                self._note(*ref)
                raise _OverBudget("indirect hops")
            seen.add(ref)
            try:
                resolved = mu.pdf_resolve_indirect(obj)
            except (mu.FzErrorBase, RuntimeError):
                self._note(*ref)
                return None
            self._note(*ref, resolved)
            obj = resolved
        return obj

    def _resources(self, page: Any) -> tuple[Any, tuple[str, ...]]:
        mu = self.mu
        parents: set[tuple[int, int]] = set()
        for hop in range(MAX_PAGE_HOPS + 1):
            if not mu.pdf_is_dict(page):
                return None, ()
            if hop:
                kind = self._direct(mu.pdf_dict_gets(page, "Type"))
                if kind is None or mu.pdf_to_name(kind) != "Pages":
                    return None, ()
            resources = mu.pdf_dict_gets(page, "Resources")
            if mu.pdf_is_indirect(resources) or not mu.pdf_is_null(resources):
                path = () if mu.pdf_is_indirect(resources) else ("Resources",)
                self.resources_chain = []
                return self._direct(resources, self.resources_chain), path
            parent = mu.pdf_dict_gets(page, "Parent")
            if not mu.pdf_is_indirect(parent):
                return None, ()
            ref = (mu.pdf_to_num(parent), mu.pdf_to_gen(parent))
            if ref in parents:
                return None, ()
            if hop == MAX_PAGE_HOPS:
                raise _OverBudget("page tree hops")
            parents.add(ref)
            page = self._direct(parent)
        return None, ()

    def resolve(self, page_xref: int) -> ExtGStateTable:
        mu = self.mu
        self._note(page_xref)
        resources, path = self._resources(mu.pdf_load_object(self.pdf, page_xref))
        if resources is None or not mu.pdf_is_dict(resources):
            return EMPTY_EXTGSTATE
        if self.memo is None or path or not self.resources_chain:
            return self._resolve_states(resources, path)
        key = (tuple(self.resources_chain), self.serialized)
        chain = tuple(self.deps.get(num) for num in self.resources_chain)
        refusals = self.attestations.refusals if self.attestations is not None else 0
        entry = self.memo.entries.get(key)
        # an object the page's own walk read (its Pages node) may also be part of the entry's suffix: the live record
        # must still equal the entry's, or the replay below would hide the edit from the page's identity check
        if (
            entry is not None and entry.chain == chain and entry.refusals == refusals
            and all(self.deps.get(num, record) == record for num, record in entry.suffix.items())
        ):
            self.memo.hits += 1
            self.hit = entry
            for num, record in entry.suffix.items():
                self.deps.setdefault(num, record)
            self.attested_only = entry.attested_only
            return entry.table
        self.memo_key = key
        self.fresh = _MemoEntry(chain, {}, False, 0)
        self.suffix_deps = self.fresh.suffix
        try:
            return self._resolve_states(resources, path)
        finally:
            self.suffix_deps = None

    def _resolve_states(self, resources: Any, path: tuple[str, ...]) -> ExtGStateTable:
        mu = self.mu
        ref = mu.pdf_dict_gets(resources, "ExtGState")
        states = self._direct(ref)
        if states is None or not mu.pdf_is_dict(states):
            return EMPTY_EXTGSTATE
        count = mu.pdf_dict_len(states)
        if count > MAX_STATE_ENTRIES:
            raise _OverBudget("state entries")
        if not count:
            return EMPTY_EXTGSTATE
        path = () if mu.pdf_is_indirect(ref) else (*path, "ExtGState")
        file_proof = not self.serialized and self.pdf.m_internal.file is not None
        found = self._proof(mu.pdf_obj_parent_num(states), path) if file_proof else (set(), set())
        self.attested_only = self.serialized or found is None  # no proof from the file: the map decides every state
        ambiguous, repeated = found or (set(), set())
        table: dict[bytes, StateUpdate] = {}
        seen: set[bytes] = set()
        size = 2  # brackets around the encoded list
        for i in range(count):
            key = mu.pdf_dict_get_key(states, i)
            if not mu.pdf_is_name(key):
                continue
            # SWIG's UTF-8 decoder uses surrogateescape for raw, non-UTF-8 name bytes.
            decoded = mu.pdf_to_name(key)
            name = b"/" + decoded.encode("utf-8", "surrogateescape")
            if len(name) - 1 > MAX_NAME_BYTES:
                raise _OverBudget("name length")
            if name in seen:
                table.pop(name, None)
                continue
            seen.add(name)
            raw = mu.pdf_dict_get_val(states, i)
            state = self._direct(raw)
            if state is None or not mu.pdf_is_dict(state):
                continue  # a malformed value (an indirect 42, a name): that state is unknown, its siblings stay
            update = self._state(state)
            if update is None:
                continue  # unknown whatever the raw bytes say: no proof is needed
            if not self._proved(decoded, name, raw, state, ambiguous, repeated, file_proof):
                continue  # a key twice (/LW 4 /LW 16, /G1 and /G#31): the typed dictionary kept only one
            row = (name.hex(), *update)
            size += bool(table) + len(json.dumps(row, separators=(",", ":")))
            if size > MAX_TABLE_BYTES:
                raise _OverBudget("encoded table size")
            table[name] = update
        return MappingProxyType(table) if table else EMPTY_EXTGSTATE

    def _proved(
        self, decoded: str, name: bytes, raw: Any, state: Any, ambiguous: set[str], repeated: set[str], file_proof: bool,
    ) -> bool:
        """The duplicate-key verdict of one admitted state (design C-6): True = proved free of duplicates."""
        mu = self.mu
        if self.attested_only:
            return self._attested(name, raw, state)
        if not file_proof:
            refused = False  # a new document has only the current, in-memory dictionary: no key can repeat
        else:
            refused = decoded in ambiguous or decoded in repeated
            if not refused and mu.pdf_is_indirect(raw):
                inner = self._proof(mu.pdf_obj_parent_num(state), ())
                if inner is None:
                    return self._attested(name, raw, state)
                refused = bool(inner[0])
        if self.attestations is not None and not self.attestations.record(
            name, self._state_digest(raw, state), refused=refused,
        ):
            raise _OverBudget("the attestation map is full")
        return not refused

    def _attested(self, name: bytes, raw: Any, state: Any) -> bool:
        """The map's verdict for this name and printed state (a serialized handle, or a holder the file cannot prove)."""
        if self.attestations is None:
            raise _OverBudget("no file proof and no attestation map")
        refused = self.attestations.refused(name, self._state_digest(raw, state))
        if refused is None:
            raise _OverBudget(f"no file proof and no attestation for {name!r}")
        return not refused

    def _proof(self, holder: int, path: tuple[str, ...]) -> tuple[set[str], set[str]] | None:
        """:meth:`_duplicate_names`, or ``None`` when the file cannot prove this holder (budget overruns still raise).

        A document serialized while open has its object-stream entries rewritten to point at the container number, so
        the bytes at that offset are not the holder's; the same holder then falls back to the attestations recorded
        while the entries were the file's."""
        try:
            return self._duplicate_names(holder, path)
        except (_NoFileProof, ValueError) as exc:
            logger.debug("ExtGState holder %d has no file proof (the attestation map decides): %s: %s", holder, type(exc).__name__, exc)
            return None

    def _state_digest(self, raw: Any, state: Any) -> bytes:
        """sha256 of the state dictionary's tight print: an indirect state's is its dependency record's."""
        mu = self.mu
        if mu.pdf_is_indirect(raw):
            record = self.deps.get(mu.pdf_obj_parent_num(state))
            if record is not None and record[-1] is not None:
                return record[-1]
        return hashlib.sha256(_print_tight(mu, state)).digest()

    def _charge_lexed(self, used: int) -> None:
        self.lexed += used
        if self.lexed > MAX_LEXED_BYTES:
            raise _OverBudget("lexed bytes")

    def _lex_room(self) -> int:
        return min(MAX_TABLE_BYTES, MAX_LEXED_BYTES - self.lexed + 1)

    def _container(self, number: int) -> _Container:
        """Open, inflate and lex the header of one object stream, once per resolve (C-8)."""
        found = self.containers.get(number)
        if found is not None:
            return found
        mu, pdf = self.mu, self.pdf
        self._note(number)
        if self.deps[number][5]:
            # Its bytes are in memory, not the file's: they prove nothing about the holder.  The record keeps the
            # buffered flag (a fresh capture takes the same way), so this verifies on the untouched handle.
            raise _NoFileProof(f"object stream {number} is held in memory")
        compressed = mu.pdf_load_object(pdf, number)
        first, count = mu.pdf_dict_gets(compressed, "First"), mu.pdf_dict_gets(compressed, "N")
        if not mu.pdf_is_int(first) or not 0 <= mu.pdf_to_int64(first) < MAX_TABLE_BYTES:
            raise _OverBudget("object stream header")
        if not mu.pdf_is_int(count) or not 0 < mu.pdf_to_int64(count) <= mu.pdf_xref_len(pdf):
            raise ValueError("bad object stream count")
        room = MAX_INFLATED_BYTES - self.inflated
        stream = mu.pdf_open_stream_number(pdf, number)
        bounded = mu.fz_open_null_filter(stream, room + 1, 0)
        buffer = mu.fz_read_all(bounded, 0)
        size = int(buffer.m_internal.len)
        self.inflated += size
        if size > room:
            raise _OverBudget("inflated object-stream bytes")
        first_value = int(mu.pdf_to_int64(first))
        if first_value > size:
            raise ValueError("object stream header beyond its data")
        if first_value >= self._lex_room():
            raise _OverBudget("lexed bytes")
        pairs, used = _lex_header(mu, buffer, int(mu.pdf_to_int64(count)), first_value)
        self._charge_lexed(used)
        found = self.containers[number] = _Container(buffer, size, first_value, pairs)
        return found

    def _duplicate_names(self, holder: int, path: tuple[str, ...]) -> tuple[set[str], set[str]]:
        """(keys seen twice in the dictionary at ``path``, keys whose inline dictionary value repeats a key).

        The typed dictionary has already collapsed aliases such as /G1 and /G#31, and /LW 4 /LW 16."""
        mu, pdf = self.mu, self.pdf
        file = pdf.m_internal.file
        position = mu.ll_fz_tell(file)  # the file is shared with every other reader of the handle
        try:
            self._note(holder)  # may load an object stream through the same file
            entry = mu.ll_pdf_get_xref_entry_no_change(pdf.m_internal, holder)
            if entry is None or entry.type not in ("n", "o") or entry.ofs <= 0:
                # A rewritten holder in an opened PDF no longer has an xref
                # offset proving that it was free of duplicates.
                raise _NoFileProof("a holder without a file offset")
            room = self._lex_room()
            if room <= 0:
                raise _OverBudget("lexed bytes")
            if entry.type == "n":
                with _source_window(mu, file, entry.ofs, room) as stream:
                    return self._lex_names(stream, path, holder=(holder, entry.gen), window=room)
            container = self._container(entry.ofs)  # loads and inflates through the same file
            ordinal = entry.gen
            if not 0 <= ordinal < len(container.pairs) or container.pairs[ordinal][0] != holder:
                raise ValueError("bad ExtGState object stream offset")
            target = container.first + container.pairs[ordinal][1]
            if not container.first <= target < container.size:
                raise ValueError("bad ExtGState object stream offset")
            source = mu.fz_open_buffer(container.buffer)
            room = self._lex_room()
            with _source_window(mu, source.m_internal, target, room) as stream:
                return self._lex_names(stream, path, holder=None, window=room)
        finally:
            mu.ll_fz_seek(file, position, 0)

    def _lex_names(
        self, stream: Any, path: tuple[str, ...], *, holder: tuple[int, int] | None, window: int,
    ) -> tuple[set[str], set[str]]:
        mu = self.mu
        try:
            reader = _RawStateNames(mu, stream)
            if holder is not None:
                if reader.integer() != holder[0] or reader.integer() != holder[1]:
                    raise ValueError("wrong ExtGState holder")
                reader.expect(mu.PDF_TOK_OBJ)
            names = reader.names(path)
        except ValueError:
            used = mu.ll_fz_tell(stream)
            self._charge_lexed(used)
            if used >= window:  # the source ran on past the window the budget allowed: over budget, not unreadable
                raise _OverBudget("lexed bytes") from None
            raise
        self._charge_lexed(mu.ll_fz_tell(stream))
        return names, reader.repeated

    def _state(self, obj: Any) -> StateUpdate | None:
        mu = self.mu
        if obj is None or not mu.pdf_is_dict(obj) or mu.pdf_dict_len(obj) > len(_ALLOWED):
            return None
        lw = lc = lj = ml = ca = stroke_ca = None
        seen: set[str] = set()
        for i in range(mu.pdf_dict_len(obj)):
            key = mu.pdf_to_name(mu.pdf_dict_get_key(obj, i))
            if key in seen or key not in _ALLOWED:
                return None
            seen.add(key)
            value = self._direct(mu.pdf_dict_get_val(obj, i))
            if value is None or not self._valid(key, value):
                return None
            if key == "LW":
                lw = mu.pdf_to_real(value)
            elif key == "LC":
                lc = mu.pdf_to_int64(value)
            elif key == "LJ":
                lj = mu.pdf_to_int64(value)
            elif key == "ML":
                ml = mu.pdf_to_real(value)
            elif key == "ca":
                ca = mu.pdf_to_real(value)
            elif key == "CA":
                stroke_ca = mu.pdf_to_real(value)
        return lw, lc, lj, ml, ca, stroke_ca

    def _valid(self, key: str, value: Any) -> bool:
        mu = self.mu
        if key in _NONNEGATIVE or key in {"ca", "CA", "ML"}:
            if not mu.pdf_is_number(value):
                return False
            number = mu.pdf_to_real(value)
            if not math.isfinite(number):
                return False
            if key in ("ca", "CA"):
                return 0 <= number <= 1  # 6c: /CA 0 is admitted (the probe draws the alpha)
            return number >= (1 if key == "ML" else 0)
        if key in _CAP_JOIN or key == "OPM":
            return mu.pdf_is_int(value) and 0 <= mu.pdf_to_int64(value) <= (1 if key == "OPM" else 2)
        if key in _BOOLEAN or key == "AIS":
            return mu.pdf_is_bool(value) and (key != "AIS" or not mu.pdf_to_bool(value))
        if key == "BM":
            if mu.pdf_is_array(value):
                value = self._direct(mu.pdf_array_get(value, 0))
            return value is not None and mu.pdf_is_name(value) and mu.pdf_to_name(value) in {"Normal", "Compatible"}
        return mu.pdf_is_name(value) and (key == "RI" or mu.pdf_to_name(value) in _NAMES[key])


@contextmanager
def _source_window(mu: Any, stream: Any, offset: int, length: int = MAX_TABLE_BYTES):
    """Lex at most ``length`` bytes (the table byte budget, or what the work budget has left) from ``offset``."""
    bounded = mu.ll_fz_open_null_filter(stream, max(0, length), offset)
    try:
        yield bounded
    finally:
        mu.ll_fz_drop_stream(bounded)


class _RawStateNames:
    """Use MuPDF's name lexer before its dictionary parser can merge the keys."""

    def __init__(self, mu: Any, stream: Any) -> None:
        self.mu = mu
        self.stream = stream
        self.lex = mu.PdfLexbuf(mu.PDF_LEXBUF_SMALL)
        self.repeated: set[str] = set()  # leaf keys whose inline dictionary repeats one of its own keys
        self._advance()

    def _advance(self) -> None:
        self.token = self.mu.ll_pdf_lex(self.stream, self.lex.m_internal)
        if self.token in (self.mu.PDF_TOK_EOF, self.mu.PDF_TOK_ERROR):
            raise ValueError("incomplete ExtGState source")

    def expect(self, token: int) -> None:
        if self.token != token:
            raise ValueError("unexpected token in ExtGState source")
        self._advance()

    def integer(self, *, advance: bool = True) -> int:
        if self.token != self.mu.PDF_TOK_INT:
            raise ValueError("expected integer in ExtGState source")
        value = self.lex.m_internal.i
        if advance:
            self._advance()
        return value

    def names(self, path: tuple[str, ...]) -> set[str]:
        mu = self.mu
        self.expect(mu.PDF_TOK_OPEN_DICT)
        found = False
        duplicates: set[str] = set()
        seen: set[str] = set()
        count = 0
        while self.token != mu.PDF_TOK_CLOSE_DICT:
            if self.token != mu.PDF_TOK_NAME:
                raise ValueError("expected dictionary key in ExtGState source")
            key = self.lex.m_internal.scratch
            if not path:
                count += 1
                if count > MAX_STATE_ENTRIES or self.lex.m_internal.len > MAX_NAME_BYTES:
                    raise _OverBudget("raw state entries")
                if key in seen:
                    duplicates.add(key)
                seen.add(key)
            self._advance()
            if path and key == path[0]:
                if found:
                    raise ValueError("ambiguous ExtGState holder")
                found = True
                duplicates = self.names(path[1:])
                self._advance()  # nested dictionary's closing token
            elif not path and self.token == mu.PDF_TOK_OPEN_DICT:
                if self._keys_repeat():
                    self.repeated.add(key)
            else:
                self._skip_value()
        if path and not found:
            raise ValueError("missing ExtGState holder")
        return duplicates

    def _keys_repeat(self) -> bool:
        """Walk one inline dictionary (through its closing token); True when a key occurs twice."""
        mu = self.mu
        self.expect(mu.PDF_TOK_OPEN_DICT)
        seen: set[str] = set()
        repeat = False
        while self.token != mu.PDF_TOK_CLOSE_DICT:
            if self.token != mu.PDF_TOK_NAME:
                raise ValueError("expected dictionary key in ExtGState source")
            key = self.lex.m_internal.scratch
            repeat |= key in seen
            seen.add(key)
            self._advance()
            self._skip_value()
        self._advance()
        return repeat

    def _skip_value(self) -> None:
        mu = self.mu
        if self.token == mu.PDF_TOK_INT:
            self._advance()
            if self.token == mu.PDF_TOK_INT:
                self._advance()
                self.expect(mu.PDF_TOK_R)
            return
        opening = {mu.PDF_TOK_OPEN_DICT: mu.PDF_TOK_CLOSE_DICT, mu.PDF_TOK_OPEN_ARRAY: mu.PDF_TOK_CLOSE_ARRAY}
        if self.token not in opening:
            if self.token in opening.values() or self.token in (mu.PDF_TOK_OBJ, mu.PDF_TOK_ENDOBJ, mu.PDF_TOK_STREAM):
                raise ValueError("missing dictionary value in ExtGState source")
            self._advance()
            return
        levels = [opening[self.token]]
        self._advance()
        while levels:
            if self.token in opening:
                if len(levels) == _MAX_SOURCE_DEPTH:
                    raise _OverBudget("source depth")
                levels.append(opening[self.token])
            elif self.token in opening.values():
                if self.token != levels.pop():
                    raise ValueError("unbalanced containers in ExtGState source")
            self._advance()
