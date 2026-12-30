"""Single-pass scan of a decoded content stream (standard library only; CAD card A5, H17, H18).

``StreamScan`` is a pure function of the decoded bytes, so its cache key is the BLAKE2b of those
bytes: ``add_image_object``, undo, redo and saves need no invalidation hook.  The scanner keeps no
token list; it records, for every ``Do``, the byte spans a splice edit needs.
"""
from __future__ import annotations

import hashlib
import math
import re
from collections import OrderedDict
from collections.abc import Callable, Iterator
from dataclasses import dataclass

from model.inline_image_boundary import InlineImage, ProofWork, inline_image_end

_DELIM_BYTES = b"()<>[]{}/%"
_WHITESPACE_BYTES = b" \t\r\n\x0c\x00"
_CONTENT_OPERATORS = {
    "b", "B", "b*", "B*", "BDC", "BI", "BMC", "BT", "BX", "c", "cm", "CS", "cs", "d", "d0", "d1",
    "Do", "DP", "EI", "EMC", "ET", "EX", "f", "F", "f*", "G", "g", "gs", "h", "i", "ID", "j", "J",
    "K", "k", "l", "m", "M", "MP", "n", "q", "Q", "re", "RG", "rg", "ri", "s", "S", "sc", "SC",
    "scn", "SCN", "sh", "T*", "Tc", "Td", "TD", "Tf", "Tj", "TJ", "TL", "Tm", "Tr", "Ts", "Tw",
    "Tz", "v", "w", "W", "W*", "y", "'", "\"",
}

CmValues = tuple[float, float, float, float, float, float]
Span = tuple[int, int]

# The scan cache holds at most this many ``DoRecord`` rows in total (H18, card A5).
SCAN_CACHE_MAX_RECORDS = 200_000

# Failure status the in-process discovery records for a page whose scan set the cache refused
# (D12, P3).  Unlike a child's ``resource_limited`` (which skips the long streams the child could not
# scan), it hides the page's images the in-process scan refused; both name the cause to the user.
INLINE_REFUSED = "resource_limited_inline"


def iter_token_spans(stream: bytes) -> Iterator[tuple[int, int]]:
    """``(start, end)`` of each token ``tokenize_content_stream`` returns, in order."""
    i = 0
    n = len(stream)
    image: InlineImage | None = None  # the proved inline image whose ID is still ahead
    work = ProofWork(n)  # shared by every BI: this scan reads on behind a refused one
    while i < n:
        current = stream[i]
        if current in _WHITESPACE_BYTES:
            i += 1
            continue
        if current == 0x25:  # %
            i += 1
            while i < n and stream[i] not in (0x0D, 0x0A):
                i += 1
            continue
        if current == 0x2F:  # /
            start = i
            i += 1
            while i < n and stream[i] not in _WHITESPACE_BYTES and stream[i] not in _DELIM_BYTES:
                i += 1
            yield start, i
            continue
        if current == 0x28:  # (
            start = i
            i += 1
            depth = 1
            while i < n and depth > 0:
                byte = stream[i]
                if byte == 0x5C:  # backslash
                    i += 2
                    continue
                if byte == 0x28:
                    depth += 1
                elif byte == 0x29:
                    depth -= 1
                i += 1
            yield start, min(i, n)
            continue
        if current == 0x3C:  # <
            start = i
            if i + 1 < n and stream[i + 1] == 0x3C:
                yield start, start + 2
                i += 2
                continue
            i += 1
            while i < n and stream[i] != 0x3E:
                i += 1
            if i < n:
                i += 1
            yield start, i
            continue
        if current == 0x3E and i + 1 < n and stream[i + 1] == 0x3E:  # >>
            yield i, i + 2
            i += 2
            continue
        if current in (0x5B, 0x5D, 0x7B, 0x7D):  # [ ] { }
            yield i, i + 1
            i += 1
            continue
        start = i
        if image is not None and start == image.id_start:
            # one token from ID to the last payload byte: image data is never read as operators
            i = image.ei_start
            image = None
            yield start, i
            continue
        i += 1
        while i < n and stream[i] not in _WHITESPACE_BYTES and stream[i] not in _DELIM_BYTES:
            i += 1
        yield start, i
        if i - start == 2 and stream[start:i] == b"BI":
            image = inline_image_end(stream, i, work)


@dataclass(frozen=True)
class DoRecord:
    name: str  # no slash; "" when the Do has no operand
    do_operator_index: int
    do_span: Span  # [first operand token start, Do token end)
    cm_operator_index: int | None
    cm_span: Span | None  # [first operand token start of that cm, start of the cm token)
    cm_values: CmValues | None
    q_operator_index: int | None
    q_end_operator_index: int | None
    q_span: Span | None  # [first operand token start of the q, Q token end); None when never closed
    q_do_count: int  # every Do inside that q, nested ones included; 0 without a q


@dataclass(frozen=True)
class StreamScan:
    length: int
    operator_count: int
    dos: tuple[DoRecord, ...]


def parse_cm_values(operands: list[bytes] | tuple[bytes, ...]) -> CmValues | None:
    """The last six operands as floats, as ``_cm_values_from_operands`` reads them."""
    if len(operands) < 6:
        return None
    try:
        values = tuple(float(raw.decode("latin-1")) for raw in operands[-6:])
    except Exception:
        return None
    # a non-finite operand ("nan", "inf") is no matrix; it would not survive the JSON round trip either
    return values if all(math.isfinite(v) for v in values) else None  # type: ignore[return-value]


def _close_frame(q_stack: list[int], q_counts: list[int], info: list) -> None:
    """Finalise a popped q: its count is complete; the parent's count includes it."""
    count = q_counts.pop()
    info[3] = count
    if q_counts:
        q_counts[-1] += count


class ScanStopped(Exception):
    """``scan_stream`` was asked to stop (``should_stop`` answered true); no scan exists."""


#: ``scan_stream`` asks ``should_stop`` once per this many tokens
STOP_CHECK_TOKENS = 4096
#: ... and after every token longer than this.  A single token is lexed in one step (not
#: interruptible), so a stop waits at most for the one token being lexed (~0.3 s for 8 MiB).
LONG_TOKEN_BYTES = 64 * 1024


def scan_stream(stream: bytes, should_stop: Callable[[], bool] | None = None) -> StreamScan:
    """One pass over ``iter_token_spans``; the rules of ``discover_native_image_invocations`` and
    ``_q_bounds_by_operator_index``, token for token.  No token list is built.

    ``should_stop`` (the background verifier's cancel flag) is asked every ``STOP_CHECK_TOKENS``
    tokens and raises ``ScanStopped``; never stopped, the result is the same as without it."""
    ticks = 0
    operator_index = -1
    operand_start: int | None = None  # byte start of the first operand since the last operator
    last_operands: list[Span] = []  # at most the last six operand spans
    operand_count = 0
    q_stack: list[int] = []
    # per q operator index: [first operand start, end operator index, end offset, Do count]
    q_info: dict[int, list] = {}
    # per depth: (cm operator index, cm_span, cm_values) of the last cm
    last_cm_by_depth: list[tuple[int, Span, CmValues | None] | None] = [None]
    raw_dos: list[tuple] = []
    q_counts: list[int] = []  # per open q: Dos seen directly in it plus those of its closed children
    for start, end in iter_token_spans(stream):
        if should_stop is not None:
            ticks += 1
            # also after a long token (a huge literal is one tick but real time)
            if (ticks % STOP_CHECK_TOKENS == 0 or end - start > LONG_TOKEN_BYTES) and should_stop():
                raise ScanStopped
        text = stream[start:end].decode("latin-1")
        if text not in _CONTENT_OPERATORS:
            if operand_start is None:
                operand_start = start
            operand_count += 1
            last_operands.append((start, end))
            if len(last_operands) > 6:
                del last_operands[0]
            continue
        operator_index += 1
        first = start if operand_start is None else operand_start
        if text == "q":
            q_stack.append(operator_index)
            q_counts.append(0)
            q_info[operator_index] = [first, None, None, 0]
            last_cm_by_depth.append(None)
        elif text == "Q":
            if q_stack:
                info = q_info[q_stack.pop()]
                info[1] = operator_index
                info[2] = end
                _close_frame(q_stack, q_counts, info)
            if len(last_cm_by_depth) > 1:
                last_cm_by_depth.pop()
        elif text == "cm":
            values = (
                parse_cm_values([stream[a:b] for a, b in last_operands]) if operand_count >= 6 else None
            )
            last_cm_by_depth[-1] = (operator_index, (first, start), values)
        elif text == "Do":
            name = stream[last_operands[-1][0] : last_operands[-1][1]].decode("latin-1").lstrip("/") if operand_count else ""
            if q_counts:
                q_counts[-1] += 1  # own Dos only; a closing Q adds them to the parent (linear)
            raw_dos.append(
                (name, operator_index, (first, end), last_cm_by_depth[-1], q_stack[-1] if q_stack else None)
            )
        operand_start = None
        last_operands = []
        operand_count = 0
    while q_stack:  # q's never closed: the same finalisation, innermost first
        _close_frame(q_stack, q_counts, q_info[q_stack.pop()])
    records: list[DoRecord] = []
    for name, do_index, do_span, cm, q_index in raw_dos:
        q_end_index = q_span = None
        q_count = 0
        if q_index is not None:
            first_q, q_end_index, q_end_offset, q_count = q_info[q_index]
            if q_end_offset is not None:
                q_span = (first_q, q_end_offset)
        records.append(
            DoRecord(
                name=name,
                do_operator_index=do_index,
                do_span=do_span,
                cm_operator_index=cm[0] if cm else None,
                cm_span=cm[1] if cm else None,
                cm_values=cm[2] if cm else None,
                q_operator_index=q_index,
                q_end_operator_index=q_end_index,
                q_span=q_span,
                q_do_count=q_count,
            )
        )
    return StreamScan(length=len(stream), operator_count=operator_index + 1, dos=tuple(records))


def _shift(offset: int, end: int, delta: int) -> int:
    return offset + delta if offset >= end else offset


def derive_after_replace(
    scan: StreamScan, start: int, end: int, new_len: int, new_cm_values: CmValues | None
) -> StreamScan:
    """``scan`` of the stream after bytes ``[start, end)`` (a ``cm_span``) became ``new_len`` bytes."""
    delta = new_len - (end - start)
    records: list[DoRecord] = []
    for rec in scan.dos:
        cm_span = rec.cm_span
        cm_values = rec.cm_values
        if cm_span == (start, end):
            cm_span = (start, start + new_len)
            cm_values = new_cm_values
        elif cm_span is not None:
            cm_span = (_shift(cm_span[0], end, delta), _shift(cm_span[1], end, delta))
        q_span = rec.q_span
        if q_span is not None:
            q_span = (_shift(q_span[0], end, delta), _shift(q_span[1], end, delta))
        records.append(
            DoRecord(
                name=rec.name,
                do_operator_index=rec.do_operator_index,
                do_span=(_shift(rec.do_span[0], end, delta), _shift(rec.do_span[1], end, delta)),
                cm_operator_index=rec.cm_operator_index,
                cm_span=cm_span,
                cm_values=cm_values,
                q_operator_index=rec.q_operator_index,
                q_end_operator_index=rec.q_end_operator_index,
                q_span=q_span,
                q_do_count=rec.q_do_count,
            )
        )
    return StreamScan(length=scan.length + delta, operator_count=scan.operator_count, dos=tuple(records))


def derive_after_remove(
    scan: StreamScan, start: int, end: int, removed_operators: int, new_len: int
) -> StreamScan:
    """``scan`` of the stream after bytes ``[start, end)`` became ``new_len`` bytes and
    ``removed_operators`` operators left.  The range is a ``Do`` or the ``q..Q`` block of one."""
    delta = new_len - (end - start)
    dropped = [r for r in scan.dos if r.do_span[0] >= start and r.do_span[1] <= end]
    if not dropped:
        raise ValueError("the removed range holds no Do record")
    first_removed = min(
        r.q_operator_index
        if r.q_span == (start, end) and r.q_operator_index is not None
        else r.do_operator_index
        for r in dropped
    )
    last_removed = first_removed + removed_operators - 1

    def moved(index: int | None) -> int | None:
        return index - removed_operators if index is not None and index > last_removed else index

    records: list[DoRecord] = []
    for rec in scan.dos:
        if rec in dropped:
            continue
        q_count = rec.q_do_count
        q_idx = rec.q_operator_index
        if (
            q_idx is not None
            and q_idx < first_removed
            and (rec.q_end_operator_index is None or rec.q_end_operator_index > last_removed)
        ):
            q_count -= len(dropped)
        records.append(
            DoRecord(
                name=rec.name,
                do_operator_index=moved(rec.do_operator_index),  # type: ignore[arg-type]
                do_span=(_shift(rec.do_span[0], end, delta), _shift(rec.do_span[1], end, delta)),
                cm_operator_index=moved(rec.cm_operator_index),
                cm_span=None
                if rec.cm_span is None
                else (_shift(rec.cm_span[0], end, delta), _shift(rec.cm_span[1], end, delta)),
                cm_values=rec.cm_values,
                q_operator_index=moved(q_idx),
                q_end_operator_index=moved(rec.q_end_operator_index),
                q_span=None
                if rec.q_span is None
                else (_shift(rec.q_span[0], end, delta), _shift(rec.q_span[1], end, delta)),
                q_do_count=q_count,
            )
        )
    return StreamScan(
        length=scan.length + delta,
        operator_count=scan.operator_count - removed_operators,
        dos=tuple(records),
    )


# ---- cache -----------------------------------------------------------------------------------

_cache: OrderedDict[bytes, StreamScan] = OrderedDict()
_cache_records = 0
# TODO: unbounded (a few dozen bytes per stream); bound it with the cache if it ever matters.
_alias: dict[tuple[bytes, str], bytes] = {}
# Scans that failed in the child, scoped to (handle generation, page number, set key): the set key
# is the ordered distinct content keys of every stream discovery reads on that page.  A failure may
# be transient (child MemoryError, ledger refusal, crash), so it is no fact about the bytes: it dies
# with its handle (CAD card D12 literal).  LRU, ``MAX_FAILED_SETS`` entries; the value is the
# recorded status.
MAX_FAILED_SETS = 256
_failed_sets: OrderedDict[tuple[int, int, tuple[bytes, ...]], str] = OrderedDict()
_INDIRECT_REF = re.compile(r"\d+\s+\d+\s+R")


def content_key(stream: bytes) -> bytes:
    return hashlib.blake2b(stream, digest_size=16).digest()


def scan_size(scan: StreamScan) -> int:
    """What a scan costs the cache: its ``DoRecord`` rows, at least one (an empty scan still holds
    a dict entry)."""
    return max(1, len(scan.dos))


def cached_scan(key: bytes) -> StreamScan | None:
    scan = _cache.get(key)
    if scan is not None:
        _cache.move_to_end(key)
    return scan


def _evict_front(excess: int, protected: frozenset[bytes] | set[bytes]) -> bool:
    """Drop least recently used entries not in ``protected`` until ``excess`` records are free.
    All-or-nothing: ``False`` (nothing evicted) when the unprotected entries cannot free that much."""
    global _cache_records
    victims: list[bytes] = []
    freed = 0
    for key, scan in _cache.items():
        if freed >= excess:
            break
        if key in protected:
            continue
        victims.append(key)
        freed += scan_size(scan)
    if freed < excess:
        return False
    for key in victims:
        _cache_records -= scan_size(_cache.pop(key))
    return True


def store_scan(key: bytes, scan: StreamScan, keep: frozenset[bytes] = frozenset()) -> bool:
    """Keep ``scan`` under ``key``; the least recently used entries go first, never ``keep`` (the
    page's other streams).  ``False`` and nothing stored or evicted when it cannot fit: a scan over
    the record cap is refused, never kept alone (a page must not wait for an answer that cannot be
    stored)."""
    global _cache_records
    size = scan_size(scan)
    if size > SCAN_CACHE_MAX_RECORDS:
        return False
    old = _cache.get(key)
    excess = _cache_records - (scan_size(old) if old is not None else 0) + size - SCAN_CACHE_MAX_RECORDS
    if excess > 0 and not _evict_front(excess, set(keep) | {key}):
        return False
    old = _cache.pop(key, None)
    if old is not None:
        _cache_records -= scan_size(old)
    _cache[key] = scan
    _cache_records += size
    return True


def admit_set(members: dict[bytes, StreamScan]) -> bool:
    """Admit the scans of one page as a set (the chokepoint of every multi-stream store).

    The members together cost more than the cap: nothing is stored and nothing is evicted
    (``False``).  Otherwise cached members become most recently used, new ones are inserted and
    the entries of other pages go from the front; a member is never evicted by its own set."""
    global _cache_records
    if sum(scan_size(scan) for scan in members.values()) > SCAN_CACHE_MAX_RECORDS:
        return False
    for key, scan in members.items():
        if key in _cache:
            _cache.move_to_end(key)
        else:
            _cache[key] = scan
            _cache_records += scan_size(scan)
    excess = _cache_records - SCAN_CACHE_MAX_RECORDS
    if excess > 0:
        _evict_front(excess, set(members))  # always succeeds: the members alone fit
    return True


def clear_scan_cache() -> None:
    global _cache_records, _verified_records
    _cache.clear()
    _alias.clear()
    _failed_sets.clear()
    _cache_records = 0
    _verified.clear()
    _verified_records = 0
    _awaiting.clear()


# ---- verified scans (parent-lexed) -----------------------------------------------------------
#
# A writer never uses an offset a child reported (A4 class), so it lexes the stream itself.  For a
# long stream that lex (about 150 ms per MB) must not run on the GUI thread: a worker lexes it in
# the parent, off the GUI thread, and the result is kept here, apart from the child-answer cache
# (``_cache``), keyed by the decoded bytes.  A scan in this cache was produced by ``scan_stream``
# in this process, never read from an answer.

#: a writer lexes a stream up to this long inline (about 40 ms); a longer one needs a verified scan
MUTATION_INLINE_SCAN_LIMIT_BYTES = 262144
#: the verified cache holds at most this many ``DoRecord`` rows in total, like the answer cache
MAX_VERIFIED_RECORDS = SCAN_CACHE_MAX_RECORDS
#: at most this many unverified streams are remembered for a background lex (decoded bytes, so each
#: is at most one stream decode cap)
MAX_AWAITING_STREAMS = 2

_verified: OrderedDict[bytes, StreamScan] = OrderedDict()
_verified_records = 0
# (page number, content key) -> decoded stream a refused edit wants lexed in the background
_awaiting: OrderedDict[tuple[int, bytes], bytes] = OrderedDict()


def verified_scan(key: bytes) -> StreamScan | None:
    scan = _verified.get(key)
    if scan is not None:
        _verified.move_to_end(key)
    return scan


def store_verified(key: bytes, scan: StreamScan) -> bool:
    """Keep a scan the PARENT lexed (or derived from one) under ``key``; least recently used
    entries go first.  ``False`` and nothing stored when it alone is over the record cap."""
    global _verified_records
    size = scan_size(scan)
    if size > MAX_VERIFIED_RECORDS:
        return False
    old = _verified.pop(key, None)
    if old is not None:
        _verified_records -= scan_size(old)
    while _verified and _verified_records + size > MAX_VERIFIED_RECORDS:
        _verified_records -= scan_size(_verified.popitem(last=False)[1])
    _verified[key] = scan
    _verified_records += size
    return True


def request_verification(page_num: int, key: bytes, stream: bytes) -> None:
    """Remember that an edit of ``page_num`` was refused for want of a verified scan of ``stream``."""
    slot = (int(page_num), key)
    _awaiting[slot] = stream
    _awaiting.move_to_end(slot)
    while len(_awaiting) > MAX_AWAITING_STREAMS:
        _awaiting.popitem(last=False)


def take_verification_requests() -> list[tuple[int, bytes, bytes]]:
    """``(page, content key, decoded stream)`` of every remembered request, which are then forgotten."""
    taken = [(page, key, stream) for (page, key), stream in _awaiting.items()]
    _awaiting.clear()
    return taken


def alias_usable(dict_text: str) -> bool:
    """The raw-stream alias is valid only when the stream dictionary holds no indirect reference."""
    return _INDIRECT_REF.search(dict_text) is None


def alias_key(raw: bytes, dict_text: str) -> tuple[bytes, str]:
    return (hashlib.blake2b(raw, digest_size=16).digest(), dict_text)


def lookup_alias(alias: tuple[bytes, str]) -> bytes | None:
    return _alias.get(alias)


def store_alias(alias: tuple[bytes, str], key: bytes) -> None:
    _alias[alias] = key


def mark_set_failed(generation: int, page_num: int, set_key: tuple[bytes, ...], reason: str = "") -> None:
    key = (int(generation), int(page_num), tuple(set_key))
    if _failed_sets.get(key) != INLINE_REFUSED:  # a refusal stays: a late child failure of the same set must not lift it
        _failed_sets[key] = reason
    _failed_sets.move_to_end(key)
    while len(_failed_sets) > MAX_FAILED_SETS:
        _failed_sets.popitem(last=False)


def set_failed(generation: int, page_num: int, set_key: tuple[bytes, ...]) -> bool:
    key = (int(generation), int(page_num), tuple(set_key))
    if key not in _failed_sets:
        return False
    _failed_sets.move_to_end(key)
    return True


def failure_reason(generation: int, page_num: int, set_key: tuple[bytes, ...]) -> str | None:
    """The recorded status of a failed set (``""`` when none was given); ``None`` when not failed."""
    return _failed_sets.get((int(generation), int(page_num), tuple(set_key)))


def retire_failed_sets(live_generations: frozenset[int] | set[int]) -> None:
    """Forget the failed sets of every handle not in ``live_generations`` (the model calls this
    whenever a handle is replaced or closed)."""
    for key in [k for k in _failed_sets if k[0] not in live_generations]:
        del _failed_sets[key]


# ---- JSON for the child ----------------------------------------------------------------------


def to_json(scan: StreamScan) -> dict:
    return {
        "length": scan.length,
        "operator_count": scan.operator_count,
        "dos": [
            [
                r.name,
                r.do_operator_index,
                list(r.do_span),
                r.cm_operator_index,
                None if r.cm_span is None else list(r.cm_span),
                None if r.cm_values is None else list(r.cm_values),
                r.q_operator_index,
                r.q_end_operator_index,
                None if r.q_span is None else list(r.q_span),
                r.q_do_count,
            ]
            for r in scan.dos
        ],
    }


_MAX_STREAM_BYTES = 1 << 40


def _json_int(value: object, low: int = 0, high: int = _MAX_STREAM_BYTES) -> int:
    """``value`` when it is a JSON integer (not a bool, float or string) within ``[low, high]``."""
    if type(value) is not int or not low <= value <= high:
        raise ValueError(f"scan field is not an integer in [{low}, {high}]")
    return value


def _json_span(value: object, length: int) -> Span:
    if type(value) is not list or len(value) != 2:
        raise ValueError("scan span is not a pair")
    start, end = _json_int(value[0], 0, length), _json_int(value[1], 0, length)
    if start > end:
        raise ValueError("scan span is inverted")
    return start, end


def _json_number(value: object) -> float:
    if type(value) not in (int, float):
        raise ValueError("scan number is not a number")
    try:
        number = float(value)  # type: ignore[arg-type]  # a huge int raises OverflowError
    except OverflowError as exc:
        raise ValueError("scan number is out of range") from exc
    if not math.isfinite(number):
        raise ValueError("scan number is not finite")
    return number


def from_json(obj: dict) -> StreamScan:
    """The scan a child answered, every field validated (type, finite, range): the answer is untrusted.

    Anything off raises ``ValueError``; nothing is coerced (a bool, a float where an integer is
    meant, a numeric string, an infinity, an out-of-range offset all raise)."""
    if type(obj) is not dict:
        raise ValueError("scan is not an object")
    length = _json_int(obj["length"])
    operator_count = _json_int(obj["operator_count"], 0, length)
    rows = obj["dos"]
    if type(rows) is not list:
        raise ValueError("scan dos is not a list")
    dos = []
    for row in rows:
        if type(row) is not list or len(row) != 10:
            raise ValueError("scan row is malformed")
        name, do_index, do_span, cm_index, cm_span, cm_values, q_index, q_end, q_span, q_count = row
        if type(name) is not str:
            raise ValueError("scan name is not a string")
        if cm_values is not None:
            if type(cm_values) is not list or len(cm_values) != 6:
                raise ValueError("scan cm values are not six numbers")
            cm_values = tuple(_json_number(v) for v in cm_values)
        last = max(operator_count - 1, 0)
        dos.append(
            DoRecord(
                name=name,
                do_operator_index=_json_int(do_index, 0, last),
                do_span=_json_span(do_span, length),
                cm_operator_index=None if cm_index is None else _json_int(cm_index, 0, last),
                cm_span=None if cm_span is None else _json_span(cm_span, length),
                cm_values=cm_values,  # type: ignore[arg-type]
                q_operator_index=None if q_index is None else _json_int(q_index, 0, last),
                q_end_operator_index=None if q_end is None else _json_int(q_end, 0, last),
                q_span=None if q_span is None else _json_span(q_span, length),
                q_do_count=_json_int(q_count, 0, len(rows)),
            )
        )
    return StreamScan(length=length, operator_count=operator_count, dos=tuple(dos))


_NUMBER_TOKEN = re.compile(rb"[+-]?(?:\d+(?:\.\d*)?|\.\d+)\Z")


def verify_cm_span(stream: bytes, span: Span) -> CmValues | None:
    """The six matrix values when ``stream[span]`` is exactly six number tokens and the next token
    after the span is the ``cm`` operator; ``None`` otherwise.  A span a child reported is only
    ever spliced after this holds (A4): the writer replaces exactly an operand list of one ``cm``."""
    start, end = span
    if not 0 <= start < end <= len(stream):
        return None
    if start > 0 and stream[start - 1] not in _WHITESPACE_BYTES and stream[start - 1] not in _DELIM_BYTES:
        return None  # starts inside a token
    body = stream[start:end]
    if b"%" in body:
        return None
    tokens = [body[a:b] for a, b in iter_token_spans(body)]
    if len(tokens) != 6 or not all(_NUMBER_TOKEN.match(t) for t in tokens):
        return None
    # no token may straddle the span's end: a separator sits on one side of it, then 'cm' follows
    if stream[end - 1] not in _WHITESPACE_BYTES and (end >= len(stream) or stream[end] not in _WHITESPACE_BYTES):
        return None
    follow = next(iter_token_spans(stream[end : end + 64]), None)
    if follow is None or stream[end + follow[0] : end + follow[1]] != b"cm":
        return None
    values = tuple(float(t) for t in tokens)
    if not all(math.isfinite(v) for v in values):
        return None
    return values  # type: ignore[return-value]


def verify_do_span(stream: bytes, span: Span) -> bool:
    """True when ``stream[span]`` ends exactly at a ``Do`` token and holds nothing but its operand
    tokens before it (at most one name, plus whatever non-operator operands came with it)."""
    start, end = span
    if not 0 <= start < end <= len(stream):
        return False
    if start > 0 and stream[start - 1] not in _WHITESPACE_BYTES and stream[start - 1] not in _DELIM_BYTES:
        return False
    if end < len(stream) and stream[end] not in _WHITESPACE_BYTES and stream[end] not in _DELIM_BYTES:
        return False
    body = stream[start:end]
    tokens = [body[a:b] for a, b in iter_token_spans(body)]
    if not tokens or tokens[-1] != b"Do":
        return False
    return all(t.decode("latin-1") not in _CONTENT_OPERATORS for t in tokens[:-1])
