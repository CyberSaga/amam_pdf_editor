"""Identity-H / CIDFontType2 evidence readers and codec (Task 12 P0-D).

LEAF module by design: imports only ``dto`` (plus fitz/stdlib), so the
planner, binding, font registry, and verifier can all consume ONE set of
parsed evidence without an import cycle (``plan → patch → verify →
inspect → fonts`` must never loop back here).

Everything here is fail-closed and bounded. The corpus facts this module
must honor (plan §8, census 2026-08-13):

- The descendant CIDFont is usually an INLINE dictionary in
  ``/DescendantFonts [<<...>>]`` (256/262 corpus fonts, AutoCAD) — parsed
  with a bounded token-aware object parser, never a regex key search.
- ``/DW`` absent (spec default 1000) and ``/CIDToGIDMap`` absent
  (spec-implicit Identity) are the DOMINANT forms.
- ``/CIDSystemInfo`` carries nonstandard producer strings — never gated on.
- Array-destination ``bfrange`` (PDF 32000-1 §9.10.3) is PARSED, not
  strided over (Task 16 T16-3): a well-formed array explodes into one
  per-code record, and ANY malformed array refuses the whole stream with
  ``type0_tounicode_unparseable``.  Widening the grammar never widens
  into guessing.

Reason codes are the P0-D contract pinned by
``test_scripts/test_text_commit_cid_hex_tj.py`` — one stable code per
independent gate, and every detail string is code-only (gate class,
counts, structural state): never document text, font names, file names,
or paths.
"""
from __future__ import annotations

import hashlib
import heapq
import math
import re
import struct
from bisect import bisect_right
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from functools import cached_property

import fitz

from model.text_commit import sfnt
from model.text_commit.dto import RejectReason
from utils.pdf_object_source import xref_object_exact

# ------------------------------------------------------------------ bounds

_MAX_OBJECT_TEXT = 1 << 20  # serialized object bodies fed to the parser
_MAX_TOKENS = 50_000
_MAX_DEPTH = 32
_MAX_TOUNICODE_BYTES = 2 << 20
_MAX_TOUNICODE_RECORDS = 65_536
_MAX_CIDTOGID_BYTES = 65_536 * 2  # one uint16 per addressable CID
_MAX_FONT_PROGRAM_BYTES = sfnt.MAX_FONT_PROGRAM_BYTES  # one home with simple_font_programs
_MAX_W_RECORDS = 65_536

_TWO_BYTE_CODE_LIMIT = 0x10000


@dataclass(frozen=True)
class CidCapabilityFailure:
    """A typed, fail-closed refusal from one evidence gate."""

    reason: str  # a RejectReason type0_* constant
    detail: str  # code-only: gate class / counts / structural state


# ==================================================== bounded object parser
#
# A minimal PDF object-syntax parser for SERIALIZED bodies returned by
# ``xref_get_key``/``xref_object``. Token-aware: a ``/Subtype`` inside a
# string operand or a nested dictionary cannot fool it the way a regex key
# search can. Bounded in text length, token count, and nesting depth.


@dataclass(frozen=True)
class PdfRef:
    xref: int


class PdfParseError(ValueError):
    """Raised on malformed or over-budget serialized object text."""


_TOKEN_RE = re.compile(
    rb"<<|>>|\[|\]|/[^\s/<>\[\](){}%]*|\(|<[0-9A-Fa-f\s]*>"
    rb"|[+-]?\d+\.\d*|[+-]?\.\d+|[+-]?\d+|true|false|null|R"
)
_NUMBER_START = b"+-.0123456789"
_SPACE_RE = re.compile(rb"\s*")


def _tokenize(data: bytes) -> list[bytes]:
    if len(data) > _MAX_OBJECT_TEXT:
        raise PdfParseError("serialized object over the parse budget")
    tokens: list[bytes] = []
    skip_space, match_token = _SPACE_RE.match, _TOKEN_RE.match
    pos = 0
    while True:
        space = skip_space(data, pos)
        if space is not None:  # always: the pattern matches the empty string
            pos = space.end()
        if pos >= len(data):
            break
        if data[pos] == 0x28:  # "("
            # Literal string: balanced parens with backslash escapes.
            depth = 1
            end = pos + 1
            while end < len(data) and depth:
                c = data[end : end + 1]
                if c == b"\\":
                    end += 2
                    continue
                if c == b"(":
                    depth += 1
                elif c == b")":
                    depth -= 1
                end += 1
            if depth:
                raise PdfParseError("unterminated literal string")
            tokens.append(data[pos:end])
            pos = end
        else:
            match = match_token(data, pos)
            if match is None:
                raise PdfParseError(
                    f"unrecognized object syntax at byte {pos}"
                )
            tokens.append(match.group(0))
            pos = match.end()
        if len(tokens) > _MAX_TOKENS:
            raise PdfParseError("serialized object over the token budget")
    return tokens


def _parse_value(tokens: list[bytes], pos: int, depth: int) -> tuple[object, int]:
    if depth > _MAX_DEPTH:
        raise PdfParseError("object nesting over the depth budget")
    if pos >= len(tokens):
        raise PdfParseError("truncated object")
    token = tokens[pos]
    if token[0] in _NUMBER_START:  # first: a font's /W and /Widths are nearly all numbers
        if b"." in token:
            return float(token), pos + 1
        # An indirect reference is "int int R"; resolve by lookahead.
        if pos + 2 < len(tokens) and tokens[pos + 2] == b"R" and tokens[pos + 1].isdigit():
            return PdfRef(int(token)), pos + 3
        return int(token), pos + 1
    if token == b"<<":
        result: dict[str, object] = {}
        pos += 1
        while pos < len(tokens) and tokens[pos] != b">>":
            key_token = tokens[pos]
            if not key_token.startswith(b"/"):
                raise PdfParseError("dictionary key is not a name")
            value, pos = _parse_value(tokens, pos + 1, depth + 1)
            key = key_token[1:].decode("latin-1")
            # Duplicate keys are refused outright (Task 13 P1 review
            # round): last-key-wins here vs whichever entry mupdf's
            # lookup returns is a real divergence, and viewer behavior on
            # duplicates is undefined — an object that cannot be read
            # unambiguously is not provable evidence.
            if key in result:
                raise PdfParseError("duplicate dictionary key")
            result[key] = value
        if pos >= len(tokens):
            raise PdfParseError("unterminated dictionary")
        return result, pos + 1
    if token == b"[":
        items: list[object] = []
        pos += 1
        while pos < len(tokens) and tokens[pos] != b"]":
            value, pos = _parse_value(tokens, pos, depth + 1)
            items.append(value)
        if pos >= len(tokens):
            raise PdfParseError("unterminated array")
        return items, pos + 1
    if token.startswith(b"/"):
        return token.decode("latin-1"), pos + 1
    if token.startswith(b"("):
        return token[1:-1], pos + 1
    if token.startswith(b"<"):
        digits = bytes(c for c in token[1:-1] if not bytes((c,)).isspace())
        if len(digits) % 2:
            digits += b"0"
        return bytes.fromhex(digits.decode("ascii")), pos + 1
    if token == b"true":
        return True, pos + 1
    if token == b"false":
        return False, pos + 1
    if token == b"null":
        return None, pos + 1
    if token == b"R":
        raise PdfParseError("stray R outside an indirect reference")
    return int(token.decode("latin-1")), pos + 1  # a stray closer: ValueError


def parse_pdf_value(data: bytes | str) -> object:
    """Parse one serialized PDF value (dict/array/scalar), bounded."""
    if isinstance(data, str):
        data = data.encode("latin-1", errors="replace")
    tokens = _tokenize(data)
    value, end = _parse_value(tokens, 0, 0)
    if end != len(tokens):
        raise PdfParseError("trailing tokens after object")
    return value


_PDF_NAME_DELIMITERS = frozenset("()<>[]{}/%")


def _validated_pdf_name(value: str, *, leading_slash: bool) -> str:
    body = value[1:] if leading_slash else value
    if not body or any(
        char.isspace() or char in _PDF_NAME_DELIMITERS for char in body
    ):
        raise ValueError("PDF name contains whitespace or delimiters")
    try:
        body.encode("latin-1")
    except UnicodeEncodeError as exc:
        raise ValueError("PDF name is outside the supported byte range") from exc
    return f"/{body}"


def _serialize_pdf_float(value: float) -> str:
    if not math.isfinite(value):
        raise ValueError("PDF numbers must be finite")
    text = repr(value)
    if "e" in text.lower():
        text = format(Decimal(text), "f")
    if "." not in text:
        text += ".0"
    return text


def serialize_pdf_value(value: object) -> str:
    """Serialize the bounded parser's supported PDF object-value subset.

    Byte strings always use hexadecimal syntax. The parser deliberately does
    not unescape PDF literal strings, so emitting parenthesized strings would
    not provide a type- and byte-preserving round trip.
    """
    if isinstance(value, dict):
        items: list[str] = []
        for key, item in value.items():
            if not isinstance(key, str):
                raise ValueError("PDF dictionary keys must be strings")
            items.append(
                f"{_validated_pdf_name(key, leading_slash=False)} "
                f"{serialize_pdf_value(item)}"
            )
        return "<< " + " ".join(items) + " >>"
    if isinstance(value, list):
        return "[ " + " ".join(serialize_pdf_value(item) for item in value) + " ]"
    if isinstance(value, PdfRef):
        if value.xref <= 0:
            raise ValueError("PDF indirect reference xref must be positive")
        return f"{value.xref} 0 R"
    if isinstance(value, str):
        if not value.startswith("/"):
            raise ValueError("only PDF name strings are serializable")
        return _validated_pdf_name(value, leading_slash=True)
    if isinstance(value, bytes):
        return f"<{value.hex().upper()}>"
    if isinstance(value, bool):
        return "true" if value else "false"
    if value is None:
        return "null"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        return _serialize_pdf_float(value)
    raise ValueError(f"unsupported PDF value type: {type(value).__name__}")


def canonical_pdf_text(value: object) -> str:
    """Order- and whitespace-independent canonical form for digesting.

    Dict keys sorted; numbers normalized; refs as ``R<xref>``; strings as
    hex. Two serializations of the same object tree (e.g. the live
    document vs a ``tobytes()`` scratch copy that re-ordered an inline
    dictionary's keys) canonicalize identically.
    """
    if isinstance(value, dict):
        inner = ",".join(
            f"/{key}:{canonical_pdf_text(item)}"
            for key, item in sorted(value.items())
        )
        return "<<" + inner + ">>"
    if isinstance(value, list):
        return "[" + ",".join(canonical_pdf_text(item) for item in value) + "]"
    if isinstance(value, PdfRef):
        return f"R{value.xref}"
    if isinstance(value, bytes):
        return "s" + value.hex()
    if isinstance(value, bool):
        return "true" if value else "false"
    if value is None:
        return "null"
    if isinstance(value, float):
        return f"{value:.6f}".rstrip("0").rstrip(".")
    return str(value)


# The one kind label every numeric ``xref_get_key`` kind folds to.  MuPDF
# never reports a kind by this name, so it cannot collide with a real one.
_NUMERIC_FOLD_KIND = "num"


def canonical_pdf_scalar(kind: str, value: str) -> tuple[str, str]:
    """``(kind, value)`` from ``doc.xref_get_key`` in round-trip-stable form.

    MuPDF keeps an integral real (``/CA 1.0``) as a REAL object and prints it
    minimally as ``1``; a ``tobytes()`` scratch copy re-parses that text as an
    INTEGER, so the pair flips ``("float", "1")`` -> ``("int", "1")`` while
    nothing about the document changed (plan §2.A, measured on the HVAC/ECC
    corpus).  PDF numbers are one semantic class, so both kinds fold to
    ``_NUMERIC_FOLD_KIND`` with the EXACT decimal text of the value: ``1``,
    ``1.0``, ``1.000`` and ``-0`` vs ``0`` agree; ``1`` vs ``0.999999`` (or
    vs a 31st-decimal difference) does not.  No rounding and no tolerance --
    ``Decimal(str)`` is exact and ``format(..., "f")`` never touches the
    context precision (``Decimal.normalize`` WOULD round to 28 digits, which
    is why it is not used).

    Every other kind, and any numeric text ``Decimal`` cannot read as a
    finite number, is returned unchanged: fail-closed, the pair still
    distinguishes what it distinguished before.
    """
    if kind not in ("int", "float"):
        return kind, value
    try:
        number = Decimal(value.strip())
    except InvalidOperation:
        return kind, value
    if not number.is_finite():
        return kind, value
    text = format(number, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    if text in ("", "-", "-0"):
        text = "0"
    return _NUMERIC_FOLD_KIND, text


# ======================================================= descendant resolve


def resolve_descendant(
    doc: fitz.Document, font_xref: int
) -> tuple[int | None, dict[str, object] | None]:
    """``(descendant_xref, parsed_descendant_dict)`` for either corpus form.

    ``/DescendantFonts [N 0 R]`` (or an indirect array) dereferences to the
    descendant object; the inline ``[<<...>>]`` form parses in place and
    reports ``descendant_xref=None``. ``(None, None)`` means unreadable.
    """
    try:
        kind, value = doc.xref_get_key(font_xref, "DescendantFonts")
    except (RuntimeError, ValueError, fitz.mupdf.FzErrorBase):
        return None, None
    if kind == "xref":
        try:
            target = int(value.split()[0])
            value = xref_object_exact(doc, target)
        except (RuntimeError, ValueError, IndexError, fitz.mupdf.FzErrorBase):
            return None, None
    elif kind != "array":
        return None, None
    try:
        parsed = parse_pdf_value(value)
    except PdfParseError:
        return None, None
    if not isinstance(parsed, list) or not parsed:
        return None, None
    first = parsed[0]
    if isinstance(first, PdfRef):
        try:
            body = xref_object_exact(doc, first.xref)
            inner = parse_pdf_value(body)
        except (RuntimeError, ValueError, fitz.mupdf.FzErrorBase, PdfParseError):
            return None, None
        if not isinstance(inner, dict):
            return None, None
        return first.xref, inner
    if isinstance(first, dict):
        return None, first
    return None, None


def _deref(doc: fitz.Document, value: object) -> object:
    """One level of indirection: a PdfRef resolves to its parsed object."""
    if not isinstance(value, PdfRef):
        return value
    try:
        return parse_pdf_value(xref_object_exact(doc, value.xref))
    except (RuntimeError, ValueError, fitz.mupdf.FzErrorBase, PdfParseError):
        raise PdfParseError(f"unresolvable indirect object {value.xref}")


# ========================================================= ToUnicode parser

# What the bytes-regex ``\s`` / ``\d`` of the former block scans matched —
# NOT PDF whitespace (no NUL): the scan must keep accepting exactly what
# those regexes accepted.
_CMAP_SPACE = b" \t\n\r\x0b\x0c"
_CMAP_DIGITS = b"0123456789"
_HEX_ITEM_RE = re.compile(rb"<([0-9A-Fa-f\s]*)>|(\S)")
# CMap comments run % to end-of-line, and CMap hex strings cannot contain
# % — so a line-based strip is safe and required: a commented-out block is
# NOT evidence (adversarial round wf_a93b4e6c-e0f, F9).
_CMAP_COMMENT_RE = re.compile(rb"%[^\r\n]*")


def _first_owner_segments(
    intervals: list[tuple[int, int, int]],
) -> tuple[list[int], list[int]]:
    """Cut inclusive integer intervals ``(lo, hi, index)``, ``lo <= hi``,
    into half-open segments ``[bounds[j], bounds[j + 1])``, each owned by
    the LOWEST ``index`` covering it (``-1``: no interval covers it).

    This is a first-wins record scan, precomputed: the owner of ``code``
    is ``owners[bisect_right(bounds, code) - 1]``.  Nothing lies below
    ``bounds[0]``, and the last segment is always unowned.
    """
    by_lo = sorted(intervals)
    bounds = sorted(
        {lo for lo, _hi, _index in intervals}
        | {hi + 1 for _lo, hi, _index in intervals}
    )
    owners: list[int] = []
    live: list[tuple[int, int]] = []  # min-heap of (index, hi)
    pending = 0
    for bound in bounds:
        while pending < len(by_lo) and by_lo[pending][0] <= bound:
            _lo, hi, index = by_lo[pending]
            heapq.heappush(live, (index, hi))
            pending += 1
        while live and live[0][1] < bound:
            heapq.heappop(live)  # ended before this segment: dead for good
        owners.append(live[0][0] if live else -1)
    return bounds, owners


class _StabTree:
    """Centered interval tree over inclusive integer intervals
    ``(start, end, index, shift)``: :meth:`stab` collects every interval
    containing a point in O(log n + hits)."""

    __slots__ = ("center", "by_start", "by_end", "left", "right")

    def __init__(self, intervals: list[tuple[int, int, int, int]]) -> None:
        # ``intervals`` is sorted by start and non-empty; splitting at the
        # median start halves it on each side, so the depth is O(log n).
        self.center = intervals[len(intervals) // 2][0]
        left: list[tuple[int, int, int, int]] = []
        right: list[tuple[int, int, int, int]] = []
        here: list[tuple[int, int, int, int]] = []
        for item in intervals:
            if item[1] < self.center:
                left.append(item)
            elif item[0] > self.center:
                right.append(item)
            else:
                here.append(item)
        self.by_start = here  # still sorted by start
        self.by_end = sorted(here, key=lambda item: item[1], reverse=True)
        self.left = _StabTree(left) if left else None
        self.right = _StabTree(right) if right else None

    def stab(self, point: int, out: list[tuple[int, int, int, int]]) -> None:
        node: _StabTree | None = self
        while node is not None:
            if point < node.center:
                for item in node.by_start:
                    if item[0] > point:
                        break
                    out.append(item)
                node = node.left
            elif point > node.center:
                for item in node.by_end:
                    if item[1] < point:
                        break
                    out.append(item)
                node = node.right
            else:
                out.extend(node.by_start)
                return


@dataclass(frozen=True)
class ToUnicodeMap:
    """Parsed CMap records in document order (order is the tiebreak the
    deterministic first-wins reverse encoder relies on).

    Lookups go through indexes built lazily, once per map, from
    ``records``.  A scan per code cost O(codes x records) on the GUI
    thread, and a budget-sized map holds 65,536 records.  The indexes
    are cached attributes, not fields, so equality, hashing and repr
    still see only ``records``.
    """

    # ("char", cid, cid, text) | ("range", lo, hi, base_scalar_text)
    records: tuple[tuple[str, int, int, str], ...]

    @cached_property
    def _decode_index(self) -> tuple[dict[int, int], list[int], list[int]]:
        """``(single, bounds, owners)``: the first record covering each
        code.  ``single`` maps the code of each one-code record (``lo ==
        hi``, either kind) to the first such record.  The segments hold
        the first multi-code record.  A record with ``lo > hi`` covers
        nothing."""
        single: dict[int, int] = {}
        wide: list[tuple[int, int, int]] = []
        for index, (_kind, lo, hi, _text) in enumerate(self.records):
            if lo == hi:
                single.setdefault(lo, index)
            elif lo < hi:
                wide.append((lo, hi, index))
        bounds, owners = _first_owner_segments(wide)
        return single, bounds, owners

    def decode_cid(self, cid: int) -> str | None:
        """Text of one CID per the FIRST record covering it, else None.

        Multi-char (ligature-style) texts are returned as-is — the caller
        decides whether touching one is a refusal (it is, for v1).
        """
        single, bounds, owners = self._decode_index
        winner = single.get(cid, -1)
        segment = bisect_right(bounds, cid) - 1
        if segment >= 0:
            owner = owners[segment]
            if owner >= 0 and (winner < 0 or owner < winner):
                winner = owner
        if winner < 0:
            return None
        kind, lo, _hi, text = self.records[winner]
        if kind == "char":
            return text
        return chr(ord(text) + (cid - lo))

    @cached_property
    def _reverse_index(
        self,
    ) -> tuple[bool, dict[str, list[tuple[int, int]]], _StabTree | None]:
        """``(has_range, exact, tree)`` for :meth:`cids_for_char`.

        ``exact[text]`` lists ``(record index, cid)`` in record order for
        every ``char`` record (its ``lo``) and every one-code ``range``
        record.  A multi-code range maps ``cid -> chr(cid + shift)`` with
        ``shift = ord(base) - lo``.  Ranges sharing a shift give the same
        CID for a character, so only the first record covering that CID
        counts.  Each shift group is cut into first-owner segments,
        shifted into character space, and put in ``tree``.  A stab
        then returns at most one hit per group, and every hit is a
        distinct CID.
        """
        exact: dict[str, list[tuple[int, int]]] = {}
        groups: dict[int, list[tuple[int, int, int]]] = {}
        has_range = False
        for index, (kind, lo, hi, text) in enumerate(self.records):
            if kind == "char":
                exact.setdefault(text, []).append((index, lo))
                continue
            has_range = True
            # Raises TypeError for a non-scalar base, as the scan's
            # ord(text) did on every lookup; nothing is cached then.
            base = ord(text)
            if lo == hi:
                exact.setdefault(text, []).append((index, lo))
            elif lo < hi:
                groups.setdefault(base - lo, []).append((lo, hi, index))
        pieces: list[tuple[int, int, int, int]] = []
        for shift, intervals in groups.items():
            bounds, owners = _first_owner_segments(intervals)
            for segment, owner in enumerate(owners):
                if owner >= 0:
                    pieces.append(
                        (
                            bounds[segment] + shift,
                            bounds[segment + 1] - 1 + shift,
                            owner,
                            shift,
                        )
                    )
        pieces.sort()
        return has_range, exact, (_StabTree(pieces) if pieces else None)

    def cids_for_char(self, char: str) -> tuple[int, ...]:
        """Every CID mapping to exactly ``char``, in document order."""
        has_range, exact, tree = self._reverse_index
        hits = list(exact.get(char, ()))
        if has_range:
            point = ord(char)  # the scan's ord(char): TypeError if not a scalar
            if tree is not None:
                stabbed: list[tuple[int, int, int, int]] = []
                tree.stab(point, stabbed)
                hits.extend(
                    (owner, point - shift) for _start, _end, owner, shift in stabbed
                )
            hits.sort()  # record order
        matches: list[int] = []
        seen: set[int] = set()
        for _index, cid in hits:
            if cid not in seen:
                seen.add(cid)
                matches.append(cid)
        return tuple(matches)


def _hex_items(block: bytes) -> list[bytes] | None:
    """The hex-string operands of one ``bfchar`` block, or None when the
    block contains anything else (an ``[`` array operand — which the
    ``bfchar`` grammar does not define — stray tokens, malformed hex).

    ``bfrange`` blocks go through :func:`_bfrange_operands` instead: there
    a bracket IS grammar (PDF 32000-1 §9.10.3), so it needs its own
    tokenizer and its own per-construct refusal codes."""
    items: list[bytes] = []
    for match in _HEX_ITEM_RE.finditer(block):
        if match.group(2) is not None:
            return None  # any non-hex-string, non-whitespace content
        # Whitespace inside a hex string is spec-legal; normalize it away
        # before the digit-count checks.
        items.append(b"".join(match.group(1).split()))
    return items


_BFRANGE_TOKEN_RE = re.compile(rb"<([0-9A-Fa-f\s]*)>|(\[)|(\])|(\S)")


class _CMapGrammarError(ValueError):
    """Internal: one refused CMap construct plus its code-only detail."""

    def __init__(self, detail: str) -> None:
        super().__init__(detail)
        self.detail = detail


def _bfrange_operands(block: bytes) -> list[bytes | tuple[bytes, ...]]:
    """The operands of one ``bfrange`` block, in document order.

    A hex string becomes its normalized digits (spec-legal internal
    whitespace removed); a bracketed destination array becomes a tuple of
    its elements.  Anything else raises :class:`_CMapGrammarError` with a
    code-only detail: an unterminated, nested, unopened, or
    non-hex-bearing array is refused outright rather than recovered from.
    """
    operands: list[bytes | tuple[bytes, ...]] = []
    array: list[bytes] | None = None
    for match in _BFRANGE_TOKEN_RE.finditer(block):
        hex_digits, open_bracket, close_bracket, stray = match.groups()
        if stray is not None:
            raise _CMapGrammarError(
                "bfrange destination array holds a non-hex token"
                if array is not None
                else "malformed bfrange block"
            )
        if open_bracket is not None:
            if array is not None:
                raise _CMapGrammarError(
                    "bfrange destination array is nested"
                )
            array = []
        elif close_bracket is not None:
            if array is None:
                raise _CMapGrammarError(
                    "bfrange destination array closes without opening"
                )
            operands.append(tuple(array))
            array = None
        elif array is None:
            operands.append(b"".join(hex_digits.split()))
        else:
            array.append(b"".join(hex_digits.split()))
    if array is not None:
        raise _CMapGrammarError("bfrange destination array is unterminated")
    return operands


def _explode_bfrange_array(
    lo: int,
    hi: int,
    elements: tuple[bytes, ...],
    records: list[tuple[str, int, int, str]],
) -> str | None:
    """Append one ``("char", code, code, text)`` record per array element.

    Returns a code-only refusal detail INSTEAD when the array fails to
    determine every code of ``lo..hi`` exactly once — a partially
    determined array is a guess, and the caller refuses the whole parse.
    Multi-char (ligature) elements are kept verbatim, exactly as
    ``bfchar`` keeps them: the ligature exclusion is a downstream gate,
    not a parse failure.
    """
    if len(elements) != hi - lo + 1:
        return (
            "bfrange destination array element count disagrees with "
            "the code range"
        )
    for offset, element in enumerate(elements):
        if not element:
            return "bfrange destination array element is empty"
        text = _decode_utf16be_hex(element)
        if not text:
            return (
                "bfrange destination array element is not valid UTF-16BE"
            )
        records.append(("char", lo + offset, lo + offset, text))
    return None


def _cmap_blocks(
    data: bytes, begin: bytes, end: bytes
) -> list[tuple[bytes, bytes]]:
    """``(declared count, body)`` of every ``<digits> <space> begin ... end``
    block, in document order, in linear time.

    Returns exactly what ``re.findall(rb"(\\d+)\\s+" + begin + rb"(.*?)" +
    end, data, re.DOTALL)`` returned, without its cost: the lazy body re-ran
    to the end of the buffer for every counted ``begin`` with no ``end``
    after it, so a 2 MiB run of ``1 beginbfchar `` took ~1e11 steps on the
    GUI thread (CWE-1333).  A ``begin`` not preceded by whitespace and a
    digit run is skipped, as the regex skipped it; a counted ``begin`` with
    no ``end`` ends the scan with the blocks found so far, as findall
    dropped that tail (no later ``begin`` can have an ``end`` either).
    """
    blocks: list[tuple[bytes, bytes]] = []
    pos = 0
    while (start := data.find(begin, pos)) >= 0:
        # Both keywords end in a letter, so the count before this begin
        # cannot reach back past ``pos``: the slices stay disjoint and the
        # whole scan linear.
        head = data[pos:start]
        spaced = head.rstrip(_CMAP_SPACE)
        count = spaced[len(spaced.rstrip(_CMAP_DIGITS)):]
        pos = start + len(begin)
        if len(spaced) == len(head) or not count:
            continue
        stop = data.find(end, pos)
        if stop < 0:
            return blocks
        blocks.append((count, data[pos:stop]))
        pos = stop + len(end)
    return blocks


def parse_tounicode_strict(data: bytes) -> ToUnicodeMap | CidCapabilityFailure:
    """The strict ToUnicode grammar: bfchar plus bfrange with a scalar OR
    an array destination (PDF 32000-1 §9.10.3), which may mix freely in
    one stream and inside one block.

    Everything else fails closed as ``type0_tounicode_unparseable``, and
    so does any array that does not determine every code of its range
    exactly once.  The legacy parser strode over arrays while fabricating
    mappings (adversarial round wf_a084d864-566); parsing one more form
    (Task 16 T16-3) must never become guessing, so each malformed
    construct keeps its own code-only detail.  Array elements explode
    into per-code ``("char", ...)`` records and count against
    ``_MAX_TOUNICODE_RECORDS`` like any other record.
    """
    unparseable = RejectReason.TYPE0_TOUNICODE_UNPARSEABLE
    if len(data) > _MAX_TOUNICODE_BYTES:
        return CidCapabilityFailure(
            unparseable, "ToUnicode stream over the parse budget"
        )
    data = _CMAP_COMMENT_RE.sub(b"", data)
    records: list[tuple[str, int, int, str]] = []

    char_blocks = _cmap_blocks(data, b"beginbfchar", b"endbfchar")
    range_blocks = _cmap_blocks(data, b"beginbfrange", b"endbfrange")
    if not char_blocks and not range_blocks:
        return CidCapabilityFailure(
            unparseable, "no bfchar or bfrange records"
        )

    for declared, block in char_blocks:
        items = _hex_items(block)
        if items is None or len(items) % 2:
            return CidCapabilityFailure(
                unparseable, "malformed bfchar block"
            )
        if len(items) // 2 != int(declared):
            return CidCapabilityFailure(
                unparseable, "bfchar record count disagrees with declaration"
            )
        for i in range(0, len(items), 2):
            source, destination = items[i], items[i + 1]
            if len(source) != 4:
                return CidCapabilityFailure(
                    unparseable, "bfchar source code is not 2 bytes"
                )
            text = _decode_utf16be_hex(destination)
            if text is None or not text:
                return CidCapabilityFailure(
                    unparseable, "bfchar destination is not valid UTF-16BE"
                )
            cid = int(source, 16)
            records.append(("char", cid, cid, text))

    for declared, block in range_blocks:
        try:
            operands = _bfrange_operands(block)
        except _CMapGrammarError as exc:
            return CidCapabilityFailure(unparseable, exc.detail)
        # ``declared`` counts bfrange ENTRIES (<lo> <hi> <dst> triples), not
        # the records they expand to: one array destination is ONE entry
        # however many codes it covers.  Do not "fix" this into len(records).
        entries = 0
        index = 0
        while index < len(operands):
            if len(operands) - index < 3:
                return CidCapabilityFailure(
                    unparseable, "malformed bfrange block"
                )
            lo_hex = operands[index]
            hi_hex = operands[index + 1]
            destination_operand = operands[index + 2]
            index += 3
            entries += 1
            if isinstance(lo_hex, tuple):
                return CidCapabilityFailure(
                    unparseable,
                    "bfrange destination array in a source-code position",
                )
            if isinstance(hi_hex, tuple):
                return CidCapabilityFailure(
                    unparseable,
                    "bfrange destination array in a source-code position",
                )
            if len(lo_hex) != 4 or len(hi_hex) != 4:
                return CidCapabilityFailure(
                    unparseable, "bfrange source codes are not 2 bytes"
                )
            lo, hi = int(lo_hex, 16), int(hi_hex, 16)
            if lo > hi:
                return CidCapabilityFailure(
                    unparseable, "bfrange low code exceeds high code"
                )
            if isinstance(destination_operand, tuple):
                array_failure = _explode_bfrange_array(
                    lo, hi, destination_operand, records
                )
                if array_failure is not None:
                    return CidCapabilityFailure(unparseable, array_failure)
                continue
            text = _decode_utf16be_hex(destination_operand)
            if text is None or len(text) != 1:
                # A range destination must be ONE scalar: ranges increment
                # by Unicode scalar value, and the legacy "bump the last
                # code unit" guess is exactly what v1 forbids.
                return CidCapabilityFailure(
                    unparseable,
                    "bfrange destination is not a single Unicode scalar",
                )
            if ord(text) + (hi - lo) > 0x10FFFF:
                return CidCapabilityFailure(
                    unparseable, "bfrange increments past the Unicode range"
                )
            records.append(("range", lo, hi, text))
        if entries != int(declared):
            return CidCapabilityFailure(
                unparseable, "bfrange record count disagrees with declaration"
            )

    if len(records) > _MAX_TOUNICODE_RECORDS:
        return CidCapabilityFailure(
            unparseable, "ToUnicode record count over the parse budget"
        )
    return ToUnicodeMap(records=tuple(records))


def _decode_utf16be_hex(hex_digits: bytes) -> str | None:
    """Strict UTF-16BE decode of a destination hex string, else None."""
    if not hex_digits or len(hex_digits) % 4:
        return None
    try:
        raw = bytes.fromhex(hex_digits.decode("ascii"))
        return raw.decode("utf-16-be", errors="strict")
    except (ValueError, UnicodeDecodeError):
        return None


# ====================================================== glyph program (TTF)


@dataclass(frozen=True)
class GlyphProgram:
    """GID-level presence evidence read from an embedded TrueType program.

    Unicode lookups (``fitz.Font.has_glyph``) are USELESS for subsets —
    the subsetter strips the cmap — so presence is proven from
    ``maxp``/``head``/``loca``/``glyf`` alone (docs/PITFALLS.md).
    """

    num_glyphs: int
    loca: tuple[int, ...]  # num_glyphs + 1 offsets into glyf
    glyf_length: int
    # Re-addressing evidence: enough to re-read the SAME program bytes later
    # for point-level ink bounds (``model/text_commit/glyph_boxes.py``)
    # without a second sfnt pass.  Offsets are absolute in the bytes handed
    # to :func:`parse_truetype_glyph_program` (a ``ttcf`` collection is
    # refused, so there is one table directory at offset 0).  These
    # are EVIDENCE, not validation: a value out of range is refused at the
    # use site, never here, so a font that parses today still parses.
    units_per_em: int = 0
    index_to_loc_format: int = 0
    glyf_offset: int = 0
    # None / 0 are the defaults of a hand-built GlyphProgram only:
    # parse_truetype_glyph_program never yields them, because sfnt.read_directory
    # refuses a program without a usable hmtx and hhea.
    hmtx_offset: int | None = None  # None: no hmtx table, no provable lsb
    hmtx_length: int = 0
    number_of_h_metrics: int = 0  # hhea; 0 when hhea is missing or unreadable

    def glyph_data_length(self, gid: int) -> int | None:
        """Outline byte length, or None when loca proves NOTHING for gid.

        A non-monotonic pair or a range past the end of glyf is corrupt
        evidence, not an outline — callers must refuse, never trust the
        subtraction (adversarial round wf_a93b4e6c-e0f, F4).
        """
        if gid < 0 or gid + 1 >= len(self.loca):
            return None
        start, end = self.loca[gid], self.loca[gid + 1]
        if end < start or end > self.glyf_length:
            return None
        return end - start


def parse_truetype_glyph_program(data: bytes) -> GlyphProgram | None:
    """Parse the sfnt tables presence proof needs; None when unreadable.

    The table directory is read by :mod:`model.text_commit.sfnt` (first
    in-range entry wins, head >= 54 bytes, hmtx and hhea required (None when
    missing or unusable), hmtx clipped to whole words inside the program, a
    ``ttcf`` collection refused, any nonzero indexToLocFormat a long loca as FreeType reads it); this function adds the loca tuple and the
    re-addressing evidence.
    """
    if not data or len(data) > _MAX_FONT_PROGRAM_BYTES:
        return None
    try:
        t = sfnt.read_glyph_tables(data)
    except sfnt.SfntError:
        return None
    # One bulk big-endian unsigned unpack straight from ``data`` (step 12
    # latency: the per-glyph slice + int.from_bytes loop cost ~8 ms per HVAC
    # font on the GUI-thread click path); equal to that loop, pinned by
    # test_text_commit_click_latency.  read_glyph_tables proved the loca slot
    # holds num_glyphs + 1 entries inside ``data``.
    count = t.num_glyphs + 1
    if t.long_loca:
        offsets = list(struct.unpack_from(f">{count}I", data, t.loca.offset))
    else:
        offsets = [
            value * 2 for value in struct.unpack_from(f">{count}H", data, t.loca.offset)
        ]
    # sfnt.read_directory REQUIRES hmtx (non-empty) and hhea (>= 36 bytes at its
    # offset), so both slots exist here; the None branches below are kept only
    # as defensive typing.  The number_of_h_metrics guard stays on the STATED
    # hhea length (>= 36): a stated 34/35 over intact data reads 0 here, which
    # glyph_boxes refuses for lsb (conservative, pre-existing).
    hmtx = t.directory.slot(b"hmtx")
    hhea = t.directory.slot(b"hhea")
    return GlyphProgram(
        num_glyphs=t.num_glyphs,
        loca=tuple(offsets),
        glyf_length=t.glyf.length,
        units_per_em=t.units_per_em,
        index_to_loc_format=1 if t.long_loca else 0,
        glyf_offset=t.glyf.offset,
        hmtx_offset=None if hmtx is None else hmtx.offset,
        hmtx_length=0 if hmtx is None else hmtx.length,
        number_of_h_metrics=(
            int.from_bytes(data[hhea.offset + 34 : hhea.offset + 36], "big")
            if hhea is not None and hhea.length >= 36
            else 0
        ),
    )


# ============================================================== /W and /DW


def parse_w_records(
    doc: fitz.Document, value: object
) -> tuple[tuple[int, int, tuple[float, ...] | float], ...] | None:
    """The two record forms of PDF 32000-1 §9.7.4.3, one-level indirect.

    Returns ``(c_first, c_last, widths)`` records where ``widths`` is a
    per-CID tuple (bracket form) or a single uniform float (triple form);
    ``None`` means present-but-malformed (never downgraded to absent).
    """
    try:
        value = _deref(doc, value)
    except PdfParseError:
        return None
    if not isinstance(value, list):
        return None
    records: list[tuple[int, int, tuple[float, ...] | float]] = []
    i = 0
    while i < len(value):
        first = value[i]
        # bool is an int subclass — a PDF `true` token must never become
        # CID 1 (adversarial round wf_a93b4e6c-e0f, F8).
        if not isinstance(first, int) or isinstance(first, bool) or first < 0:
            return None
        if i + 1 >= len(value):
            return None
        second = value[i + 1]
        if isinstance(second, PdfRef):
            # A /W ELEMENT that is itself indirect is one level deeper than
            # the staleness closure (page fingerprint + cache digest)
            # follows — refuse rather than read evidence the fingerprint
            # cannot see go stale (adversarial round wf_a93b4e6c-e0f, F2).
            return None
        if isinstance(second, list):
            widths: list[float] = []
            for item in second:
                if not isinstance(item, (int, float)) or isinstance(item, bool):
                    return None
                widths.append(float(item))
            if not widths:
                return None
            records.append((first, first + len(widths) - 1, tuple(widths)))
            i += 2
        else:
            if (
                not isinstance(second, int)
                or isinstance(second, bool)
                or second < first
            ):
                return None
            if i + 2 >= len(value):
                return None
            third = value[i + 2]
            if not isinstance(third, (int, float)) or isinstance(third, bool):
                return None
            records.append((first, second, float(third)))
            i += 3
        if len(records) > _MAX_W_RECORDS:
            return None
    return tuple(records)


# =============================================================== capability


@dataclass(frozen=True)
class IdentityHCidCapability:
    """Everything the tiers may do with one Identity-H/CIDFontType2 font.

    Immutable; every field is document evidence, never inference. CID ==
    2-byte big-endian code (Identity-H). ``evidence_digest`` covers the
    builder-visible evidence values for SAME-DOCUMENT cache revalidation
    (the page fingerprint separately covers cross-serialization staleness).
    """

    font_xref: int
    descendant_xref: int | None  # None == inline descendant form
    tounicode: ToUnicodeMap
    cidtogid_table: bytes | None  # None == Identity (name or implicit)
    w_records: tuple[tuple[int, int, tuple[float, ...] | float], ...]
    default_width: float
    glyphs: GlyphProgram
    evidence_digest: str

    # ------------------------------------------------------------ decode

    def decode_show_bytes(self, data: bytes) -> str | CidCapabilityFailure:
        if len(data) % 2:
            return CidCapabilityFailure(
                RejectReason.TYPE0_SOURCE_BYTES_NOT_REPRODUCED,
                "show operand is not a whole number of 2-byte codes",
            )
        out: list[str] = []
        for i in range(0, len(data), 2):
            cid = int.from_bytes(data[i : i + 2], "big")
            text = self.tounicode.decode_cid(cid)
            if text is None:
                return CidCapabilityFailure(
                    RejectReason.TYPE0_UNICODE_UNMAPPED,
                    "a source code has no ToUnicode mapping",
                )
            if len(text) != 1:
                return CidCapabilityFailure(
                    RejectReason.TYPE0_TOUNICODE_MULTICHAR,
                    "a source code maps to a multi-character cluster, "
                    "which is outside the v1 reversibility scope",
                )
            out.append(text)
        return "".join(out)

    # ------------------------------------------------------------ encode

    def encode_first_wins(self, text: str) -> bytes | CidCapabilityFailure:
        """Deterministic reverse encoding: FIRST mapping in document order.

        Used ONLY for the source-reproduction proof — the result must then
        byte-equal the show operand, so a competing earlier mapping is
        caught by comparison, never trusted.
        """
        out = bytearray()
        for char in text:
            cids = self.tounicode.cids_for_char(char)
            if not cids:
                return CidCapabilityFailure(
                    RejectReason.TYPE0_UNICODE_UNMAPPED,
                    "no CID maps to a character of the bound source text",
                )
            out += cids[0].to_bytes(2, "big")
        return bytes(out)

    def encode_strict(
        self, text: str
    ) -> tuple[int, ...] | CidCapabilityFailure:
        """Replacement encoding: every character must map to EXACTLY one
        CID — zero is unmapped, two or more is ambiguity, both refusals."""
        cids: list[int] = []
        for char in text:
            matches = self.tounicode.cids_for_char(char)
            if not matches:
                return CidCapabilityFailure(
                    RejectReason.TYPE0_UNICODE_UNMAPPED,
                    "no CID maps to a replacement character",
                )
            if len(matches) > 1:
                return CidCapabilityFailure(
                    RejectReason.TYPE0_TOUNICODE_AMBIGUOUS,
                    f"{len(matches)} CIDs map to one replacement character",
                )
            cids.append(matches[0])
        return tuple(cids)

    # ------------------------------------------------------- glyph gates

    def gid_for(self, cid: int) -> int | CidCapabilityFailure:
        if self.cidtogid_table is None:
            return cid  # Identity: explicit name or the spec-implicit default
        index = cid * 2
        if index + 2 > len(self.cidtogid_table):
            return CidCapabilityFailure(
                RejectReason.TYPE0_CID_OUT_OF_MAP_RANGE,
                "a required CID lies beyond the CIDToGIDMap table",
            )
        return int.from_bytes(self.cidtogid_table[index : index + 2], "big")

    def glyph_gate(
        self, cids: tuple[int, ...], text: str
    ) -> CidCapabilityFailure | None:
        """The three distinct GID-stage refusals, in gate-chain order."""
        for cid, char in zip(cids, text):
            gid = self.gid_for(cid)
            if isinstance(gid, CidCapabilityFailure):
                return gid
            if gid == 0:
                return CidCapabilityFailure(
                    RejectReason.TYPE0_GID_ZERO,
                    "the CIDToGIDMap resolves a required CID to .notdef",
                )
            if gid >= self.glyphs.num_glyphs:
                return CidCapabilityFailure(
                    RejectReason.TYPE0_GID_BEYOND_GLYPH_COUNT,
                    "a resolved GID lies beyond the embedded glyph count",
                )
            data_length = self.glyphs.glyph_data_length(gid)
            if data_length is None or (data_length == 0 and not char.isspace()):
                return CidCapabilityFailure(
                    RejectReason.TYPE0_GLYPH_MISSING,
                    "the embedded subset carries no outline for a "
                    "required glyph",
                )
        return None

    # ------------------------------------------------------------ widths

    def width_of_cid(self, cid: int) -> float:
        """Advance in 1/1000 text-space units; /W first match, else /DW.

        Unlike the simple-font /Widths heuristic, a declared zero is
        believed: CID width records legitimately declare zero-advance
        marks, and /DW (default 1000) is the spec's own fallback, not a
        guess.
        """
        for first, last, widths in self.w_records:
            if first <= cid <= last:
                if isinstance(widths, tuple):
                    return widths[cid - first]
                return widths
        return self.default_width

    def advance_points(
        self, cids: tuple[int, ...], size: float, char_spacing: float
    ) -> float:
        """Consumed advance in points. Word spacing never applies: PDF
        32000-1 §9.3.3 applies it only to SINGLE-byte code 32, and
        Identity-H codes are always two bytes."""
        total = sum(self.width_of_cid(cid) for cid in cids)
        return total / 1000.0 * size + char_spacing * len(cids)

    def encode_cids(self, cids: tuple[int, ...]) -> bytes:
        return b"".join(cid.to_bytes(2, "big") for cid in cids)


# ============================================================ construction


def _stream_bytes(doc: fitz.Document, xref: int) -> bytes | None:
    try:
        return doc.xref_stream(xref)
    except (RuntimeError, ValueError, fitz.mupdf.FzErrorBase):
        return None


def compute_cid_evidence_digest(doc: fitz.Document, font_xref: int) -> str:
    """Digest every builder-visible evidence value the capability read.

    SAME-DOCUMENT identity only — used by the registry cache to refuse a
    stale capability, not by the page fingerprint. Stream evidence is folded
    exactly as the builder consumes it: decoded ``xref_stream()`` bytes via
    :func:`_stream_bytes`. Hashing stored bytes instead would miss direct or
    indirect decoding-metadata rewrites that change the builder's input while
    leaving ``xref_stream_raw()`` byte-identical.
    """
    digest = hashlib.sha256()

    def fold(marker: bytes, payload: bytes | None) -> None:
        digest.update(marker)
        digest.update(b"\x00" if payload is None else payload)
        digest.update(b"\x1e")

    try:
        kind, value = doc.xref_get_key(font_xref, "Encoding")
        fold(b"enc", f"{kind}:{value}".encode("latin-1", "replace"))
        kind, value = doc.xref_get_key(font_xref, "ToUnicode")
        fold(b"tu-ref", f"{kind}:{value}".encode("latin-1", "replace"))
        if kind == "xref":
            try:
                target = int(value.split()[0])
                fold(b"tu", _stream_bytes(doc, target))
            except (ValueError, IndexError):
                fold(b"tu", None)
        descendant_xref, descendant = resolve_descendant(doc, font_xref)
        if descendant is None:
            fold(b"desc", None)
        else:
            fold(b"desc", canonical_pdf_text(descendant).encode("utf-8"))
            # Every indirect target the capability build dereferences must
            # fold here too, or an external write to it revalidates a stale
            # capability (adversarial round wf_a93b4e6c-e0f, F3): /W, /DW,
            # and the descriptor — for BOTH descriptor forms.
            for key in ("W", "DW", "FontDescriptor"):
                value_obj = descendant.get(key)
                if isinstance(value_obj, PdfRef):
                    try:
                        fold(
                            key.encode("ascii"),
                            xref_object_exact(doc, value_obj.xref).encode(
                                "latin-1", "replace"
                            ),
                        )
                    except (RuntimeError, ValueError, fitz.mupdf.FzErrorBase):
                        fold(key.encode("ascii"), None)
            cidtogid = descendant.get("CIDToGIDMap")
            if isinstance(cidtogid, PdfRef):
                fold(b"c2g", _stream_bytes(doc, cidtogid.xref))
            descriptor: object = descendant.get("FontDescriptor")
            if isinstance(descriptor, PdfRef):
                try:
                    descriptor = parse_pdf_value(xref_object_exact(doc, descriptor.xref))
                except (
                    RuntimeError,
                    ValueError,
                    fitz.mupdf.FzErrorBase,
                    PdfParseError,
                ):
                    descriptor = None
            if isinstance(descriptor, dict):
                font_file = descriptor.get("FontFile2")
                if isinstance(font_file, PdfRef):
                    fold(b"ff2", _stream_bytes(doc, font_file.xref))
    except (RuntimeError, ValueError, fitz.mupdf.FzErrorBase):
        fold(b"err", b"unreadable")
    return digest.hexdigest()


def _program_from_descendant(
    doc: fitz.Document, descendant: dict
) -> bytes | None:
    """``FontDescriptor → FontFile2`` decoded bytes of a descendant CIDFont.

    The ONLY sanctioned way to reach an embedded program in this package:
    ``Document.extract_font`` returns the BaseFont name alongside the buffer
    and would leak it into any caller's report (plan §10 privacy).
    """
    descriptor = descendant.get("FontDescriptor")
    if isinstance(descriptor, PdfRef):
        try:
            descriptor = _deref(doc, descriptor)
        except PdfParseError:
            descriptor = None
    if not isinstance(descriptor, dict):
        return None
    font_file = descriptor.get("FontFile2")
    if not isinstance(font_file, PdfRef):
        return None
    return _stream_bytes(doc, font_file.xref)


def read_embedded_font_program(
    doc: fitz.Document, font_xref: int
) -> bytes | None:
    """The embedded TrueType program behind a Type0 font xref, or ``None``.

    Walks the SAME chain :func:`build_identity_h_cid_capability` walks, so a
    later re-read addresses exactly the bytes the capability was proven from.
    """
    try:
        _, descendant = resolve_descendant(doc, font_xref)
    except (RuntimeError, ValueError, fitz.mupdf.FzErrorBase, PdfParseError):
        return None
    if descendant is None:
        return None
    return _program_from_descendant(doc, descendant)


def build_identity_h_cid_capability(
    doc: fitz.Document, font_xref: int
) -> IdentityHCidCapability | CidCapabilityFailure:
    """Build the full evidence chain for one Type0 font, fail-closed.

    Gate order matches the funnel: encoding form → descendant subtype →
    embedded program → ToUnicode (missing, then grammar) → CIDToGIDMap →
    /W and /DW. Each refusal carries its own stable reason code.
    """
    if font_xref <= 0:
        return CidCapabilityFailure(
            RejectReason.TYPE0_DESCENDANT_UNSUPPORTED,
            "inline font resource dictionary is not addressable",
        )
    try:
        kind, value = doc.xref_get_key(font_xref, "Encoding")
    except (RuntimeError, ValueError, fitz.mupdf.FzErrorBase):
        kind, value = "null", "null"
    if kind != "name" or value.lstrip("/") != "Identity-H":
        return CidCapabilityFailure(
            RejectReason.TYPE0_ENCODING_UNSUPPORTED,
            "encoding is not the Identity-H name form "
            f"(structural kind: {kind})",
        )

    descendant_xref, descendant = resolve_descendant(doc, font_xref)
    if descendant is None:
        return CidCapabilityFailure(
            RejectReason.TYPE0_DESCENDANT_UNSUPPORTED,
            "descendant CIDFont is missing or unreadable",
        )
    if descendant.get("Subtype") != "/CIDFontType2":
        return CidCapabilityFailure(
            RejectReason.TYPE0_DESCENDANT_UNSUPPORTED,
            "descendant subtype is not CIDFontType2",
        )

    program_data = _program_from_descendant(doc, descendant)
    if not program_data:
        return CidCapabilityFailure(
            RejectReason.TYPE0_FONT_NOT_EMBEDDED,
            "descendant declares no readable FontFile2 program",
        )
    glyphs = parse_truetype_glyph_program(program_data)
    if glyphs is None:
        return CidCapabilityFailure(
            RejectReason.TYPE0_GLYPH_MISSING,
            "embedded program's glyph tables are unreadable; no glyph "
            "can be proven present",
        )

    try:
        tu_kind, tu_value = doc.xref_get_key(font_xref, "ToUnicode")
    except (RuntimeError, ValueError, fitz.mupdf.FzErrorBase):
        tu_kind, tu_value = "null", "null"
    if tu_kind == "null":
        return CidCapabilityFailure(
            RejectReason.TYPE0_TOUNICODE_MISSING,
            "font declares no ToUnicode CMap",
        )
    tounicode_bytes: bytes | None = None
    if tu_kind == "xref":
        try:
            tounicode_bytes = _stream_bytes(doc, int(tu_value.split()[0]))
        except (ValueError, IndexError):
            tounicode_bytes = None
    if not tounicode_bytes:
        return CidCapabilityFailure(
            RejectReason.TYPE0_TOUNICODE_UNPARSEABLE,
            "ToUnicode is present but its stream is unreadable or empty",
        )
    tounicode = parse_tounicode_strict(tounicode_bytes)
    if isinstance(tounicode, CidCapabilityFailure):
        return tounicode

    cidtogid_table: bytes | None = None
    cidtogid = descendant.get("CIDToGIDMap")
    if cidtogid is None or cidtogid == "/Identity":
        cidtogid_table = None
    elif isinstance(cidtogid, PdfRef):
        cidtogid_table = _stream_bytes(doc, cidtogid.xref)
        if (
            not cidtogid_table
            or len(cidtogid_table) % 2
            or len(cidtogid_table) > _MAX_CIDTOGID_BYTES
        ):
            return CidCapabilityFailure(
                RejectReason.TYPE0_CIDTOGID_UNREADABLE,
                "CIDToGIDMap stream is missing, odd-length, or over budget",
            )
    else:
        return CidCapabilityFailure(
            RejectReason.TYPE0_CIDTOGID_UNREADABLE,
            "CIDToGIDMap is neither Identity nor a readable stream",
        )

    w_value = descendant.get("W")
    if w_value is None:
        w_records: tuple[tuple[int, int, tuple[float, ...] | float], ...] = ()
    else:
        parsed_w = parse_w_records(doc, w_value)
        if parsed_w is None:
            return CidCapabilityFailure(
                RejectReason.TYPE0_WIDTH_UNPROVABLE,
                "/W is present but malformed; present-but-unusable is "
                "never downgraded to absent",
            )
        w_records = parsed_w

    dw_value = descendant.get("DW")
    if dw_value is None:
        default_width = 1000.0
    else:
        try:
            dw_value = _deref(doc, dw_value)
        except PdfParseError:
            dw_value = None
        if (
            not isinstance(dw_value, (int, float))
            or isinstance(dw_value, bool)
            or not (float(dw_value) == float(dw_value))  # NaN guard
        ):
            return CidCapabilityFailure(
                RejectReason.TYPE0_WIDTH_UNPROVABLE,
                "/DW is present but is not a finite number",
            )
        default_width = float(dw_value)

    return IdentityHCidCapability(
        font_xref=font_xref,
        descendant_xref=descendant_xref,
        tounicode=tounicode,
        cidtogid_table=cidtogid_table,
        w_records=w_records,
        default_width=default_width,
        glyphs=glyphs,
        evidence_digest=compute_cid_evidence_digest(doc, font_xref),
    )
