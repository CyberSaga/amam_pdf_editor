"""Page pass: one read-only analysis of a page's text for Tier 2R.

Tier 2R (``plans/paragraph-grouping-reflow.md``, design part B.0) re-sets a
paragraph in its ORIGINAL fonts by rewriting the show operators that paint it.
To do that it must know, for every glyph of the page, which bytes paint it,
under which complete text state, and where.  ``replay.py`` answers this per
show operator and only for the state Tier 0/1 need; this module walks the
stream once with the plain lexer and keeps what a re-set needs:

* the full text and paint state at every show (``ShowRecord.state``), so a
  rewritten run can restate it and the bytes after a rewrite can be handed the
  state they had before;
* the cursor through several shows that follow one positioning operator
  (LaTeX, LibreOffice, Skia), which the replay marks unreliable;
* the CHUNK of a show: the maximal run of operators inside one ``BT … ET``
  that this module can restate.  Marked content, ``gs`` and every operator
  outside the text/paint alphabet end a chunk, so a rewrite that stays inside
  one chunk can never cross a marked-content sequence, a ``q`` scope or an
  ExtGState;
* the effective clip as a rectangle, or the fact that it is not one;
* the join with MuPDF's own text trace: glyph id, Unicode and page position of
  every predicted glyph.  A glyph that does not join exactly one trace glyph is
  unbound, and nothing downstream may move it.

The result is plain data: no document handle, no PyMuPDF object.
"""
from __future__ import annotations

import logging
import math
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace
from typing import Any

import fitz

from model.text_commit.fonts import DocumentFontRegistry, FontCapability
from model.text_commit.glyph_boxes import matrix_concat
from model.text_commit.inspect import _deref_pdf_object, page_fingerprint, read_page_streams
from model.text_commit.marked_content import resolve_properties_mapping
from model.text_commit.pdf_lexer import (
    TokenKind,
    decode_hex_string,
    decode_literal_string,
    lex_content_stream,
)
from model.text_commit.replay import DEFAULT_MAX_REPLAY_BYTES

logger = logging.getLogger(__name__)

Matrix = tuple[float, float, float, float, float, float]
Rect = tuple[float, float, float, float]
Point = tuple[float, float]

_IDENTITY: Matrix = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)
_EPS = 1e-6

#: A predicted glyph and a trace glyph are the same glyph when their origins
#: agree within this many points on both axes.  MuPDF computes in single
#: precision, so a page coordinate near 800 carries about 6e-5 of rounding;
#: the producer's own rounding adds nothing because both sides read the same
#: operands.  Two different glyphs of one line are never this close unless they
#: are overprinted, which the join reports as ambiguous.
GLYPH_JOIN_TOL = 0.01

_NAME_ESCAPE = re.compile(r"#([0-9A-Fa-f]{2})")


def _is_diagonal(m: Matrix) -> bool:
    return abs(m[1]) <= _EPS and abs(m[2]) <= _EPS


# ===================================================================== state


@dataclass(frozen=True)
class TextState:
    """Everything a rewritten run has to restate, as it stood at one show.

    The paint entries are the producer's own operator text (``b"0 g"``,
    ``b"/CS0 cs 0 0 0 scn"``): restating the bytes cannot change a colour
    space or round a component.
    """

    tc: float = 0.0
    tw: float = 0.0
    tz: float = 100.0
    tl: float = 0.0
    font: str | None = None
    size: float = 0.0
    tr: int = 0
    ts: float = 0.0
    fill: bytes = b"0 g"
    stroke: bytes = b"0 G"
    width: bytes = b"1 w"


@dataclass(frozen=True)
class Clip:
    """The effective clip in user space; ``None`` = nothing clips yet."""

    rect: Rect | None = None
    proven: bool = True


@dataclass(frozen=True)
class ArrayItem:
    """One item of a show operand: a decoded string, or a kern number."""

    data: bytes | None
    kern: float = 0.0


@dataclass(frozen=True)
class ShowRecord:
    """One text-showing operator with the state it ran under."""

    index: int
    stream_xref: int
    operator: str
    #: Byte range of operands and operator; -1 when the operands stand in an
    #: earlier stream than the operator (such a show cannot be spliced).
    op_start: int
    op_end: int
    body: int  # ordinal of its BT … ET
    chunk: int  # ordinal of its chunk (module docstring)
    state: TextState
    tm: Matrix  # text matrix when the show starts, cursor included
    tlm: Matrix  # line matrix: what a following Td is relative to
    ctm: Matrix
    clip: Clip
    items: tuple[ArrayItem, ...]
    mc_stack: tuple[int, ...]
    gs_names: tuple[str, ...]
    #: The operator after this one in the same body, and whether the bytes
    #: that follow still need the line matrix / the cursor of this show.
    next_needs_line_matrix: bool = False
    next_needs_cursor: bool = False


#: Property-list keys that put other words in the place of the glyphs.
REPLACEMENT_KEYS = frozenset({"ActualText", "Alt", "E"})


@dataclass(frozen=True)
class MarkedContent:
    """One ``BDC``/``BMC`` … ``EMC`` sequence of the page.

    ``keys`` and ``mcid`` are the property list's own, whether it stands in
    the stream (``/Tag << … >>``) or in the page's ``/Properties`` under the
    name the operator gives (``/Tag /Name``).
    """

    index: int
    tag: str
    props: bytes  # raw operand after the tag; b"" for BMC
    #: Top-level keys of the property list, names decoded; empty for ``BMC``.
    #: ``None`` = the list could not be read: nothing is known about it, so a
    #: reader that decides by its keys or its owner has to refuse.
    keys: frozenset[str] | None = frozenset()
    #: The list's ``/MCID``; ``None`` = it has none.
    mcid: int | None = None
    #: The ``/Properties`` name of a ``BDC /Tag /Name``; ``None`` otherwise.
    resource: str | None = None


@dataclass(frozen=True)
class PageGlyph:
    """One painted glyph: which bytes paint it, and where it lies.

    ``origin`` is in PDF user space with the rise applied; ``page_origin`` is
    where MuPDF draws the glyph, in PyMuPDF page space (the two can differ by a
    few hundredths of a point, see ``_Interpreter._drift``).  ``advance`` is the natural advance in user space (the
    font's width only); ``spacing`` is what ``Tc`` and ``Tw`` add after it.
    """

    index: int
    show: int
    code: bytes
    origin: Point
    page_origin: Point
    advance: float
    spacing: float
    gid: int = -1
    text: str = ""
    #: Indexes into ``PagePass.trace``: one for a filled glyph, two for a
    #: filled and stroked one.  Empty = this glyph is not bound.
    trace: tuple[int, ...] = ()


@dataclass(frozen=True)
class TraceGlyph:
    """One glyph as MuPDF's text trace reports it (page space)."""

    index: int
    seqno: int
    kind: int  # 0 fill, 1 stroke, 3 invisible
    font: str
    gid: int
    text: str
    origin: Point
    bbox: Rect


@dataclass(frozen=True)
class PagePass:
    """The whole analysis; see the module docstring."""

    fingerprint: str
    cropbox: Rect  # page space: (0, 0, width, height)
    to_page: Matrix  # user space -> page space
    shows: tuple[ShowRecord, ...]
    glyphs: tuple[PageGlyph, ...]
    trace: tuple[TraceGlyph, ...]
    marked: tuple[MarkedContent, ...]
    refusal: str | None = None
    #: Shows that could not be bound, with a short reason.
    unbound: dict[int, str] = field(default_factory=dict)
    #: Trace glyphs no show of the page stream painted (Form XObjects, …).
    foreign_trace: tuple[int, ...] = ()
    #: What later steps read once per page (never part of the analysis).
    notes: dict[str, Any] = field(default_factory=dict, compare=False, repr=False)

    def page_rect(self, rect: Rect) -> Rect:
        """A user-space rectangle in page space."""
        a, _b, _c, d, e, f = self.to_page
        xs = (rect[0] * a + e, rect[2] * a + e)
        ys = (rect[1] * d + f, rect[3] * d + f)
        return (min(xs), min(ys), max(xs), max(ys))


# ============================================================== interpreter


class _Malformed(Exception):
    """The stream cannot be interpreted; the page is refused."""


@dataclass
class _GState:
    text: TextState = field(default_factory=TextState)
    ctm: Matrix = _IDENTITY
    clip: Clip = field(default_factory=Clip)
    fill_space: bytes = b""
    stroke_space: bytes = b""
    gs_names: tuple[str, ...] = ()


_PATH_OPS = frozenset({b"m", b"l", b"c", b"v", b"y", b"h"})
_PAINT_OPS = frozenset(
    {b"S", b"s", b"f", b"F", b"f*", b"B", b"B*", b"b", b"b*", b"n"}
)
_TEXT_STATE = {
    b"Tc": "tc",
    b"Tw": "tw",
    b"Tz": "tz",
    b"TL": "tl",
    b"Ts": "ts",
}
_FILL_DIRECT = frozenset({b"g", b"rg", b"k"})
_STROKE_DIRECT = frozenset({b"G", b"RG", b"K"})


def _unescape(name: str) -> str:
    """A name without its slash, with ``#xx`` read as the byte it spells."""
    return _NAME_ESCAPE.sub(lambda m: chr(int(m.group(1), 16)), name)


def _decode_name(raw: bytes) -> str:
    return _unescape(raw[1:].decode("latin-1"))


_Operand = tuple[TokenKind, int, int]
_Properties = tuple[frozenset[str], int | None]
_SCALARS = frozenset(
    {TokenKind.NUMBER, TokenKind.STRING, TokenKind.HEXSTRING, TokenKind.NAME, TokenKind.OPERATOR}
)
_OPENS = {TokenKind.DICT_OPEN: TokenKind.DICT_CLOSE, TokenKind.ARRAY_OPEN: TokenKind.ARRAY_CLOSE}


def _value_end(tokens: Sequence[_Operand], at: int, end: int) -> int | None:
    """Index after the one value that starts at ``at``; ``None`` = no value."""
    kind = tokens[at][0]
    if kind in _SCALARS:
        return at + 1
    if kind not in _OPENS:
        return None
    closes = [_OPENS[kind]]
    at += 1
    while at < end and closes:
        kind = tokens[at][0]
        if kind in _OPENS:
            closes.append(_OPENS[kind])
        elif kind is closes[-1]:
            closes.pop()
        elif kind not in _SCALARS:
            return None
        at += 1
    return None if closes else at


def _inline_properties(data: bytes, tokens: Sequence[_Operand]) -> _Properties | None:
    """Keys and ``/MCID`` of a property list written in the stream, or ``None``.

    Read token by token: an ``/MCID`` inside a string or a nested dictionary
    is not the list's own, and a key spelled with ``#`` escapes is the key it
    spells.  A list that is not key/value pairs, names a key twice or gives
    ``/MCID`` anything but one whole number reads as ``None``.
    """
    end = len(tokens) - 1
    if end < 1 or tokens[0][0] is not TokenKind.DICT_OPEN:
        return None
    if tokens[end][0] is not TokenKind.DICT_CLOSE:
        return None
    keys: set[str] = set()
    mcid: int | None = None
    at = 1
    while at < end:
        kind, start, stop = tokens[at]
        if kind is not TokenKind.NAME or at + 1 >= end:
            return None
        key = _decode_name(data[start:stop])
        after = _value_end(tokens, at + 1, end)
        if key in keys or after is None:
            return None
        keys.add(key)
        if key == "MCID":
            kind, start, stop = tokens[at + 1]
            if after != at + 2 or kind is not TokenKind.NUMBER or not data[start:stop].isdigit():
                return None
            mcid = int(data[start:stop])
        at = after
    return frozenset(keys), mcid


def _marked_content(
    index: int, data: bytes, op: bytes, operands: Sequence[_Operand]
) -> MarkedContent:
    """What a ``BMC``/``BDC`` opens.

    Only the three operand shapes the operators have are read: ``/Tag``,
    ``/Tag /Name`` and ``/Tag << … >>``.  Anything else keeps ``keys=None``.
    """
    tag = props = b""
    if operands and operands[0][0] is TokenKind.NAME:
        tag = data[operands[0][1] : operands[0][2]]
        if op == b"BDC" and len(operands) > 1:
            props = data[operands[1][1] : operands[-1][2]]
    unread = MarkedContent(index, _decode_name(tag) if tag else "", props, keys=None)
    rest = operands[1:]
    if not tag or (op == b"BMC") != (not rest):
        return unread
    if op == b"BMC":
        return replace(unread, keys=frozenset())
    if len(rest) == 1 and rest[0][0] is TokenKind.NAME:
        return replace(unread, resource=_decode_name(props))
    found = _inline_properties(data, rest)
    if found is None:
        return unread
    return replace(unread, keys=found[0], mcid=found[1])


def _resolve_named(
    doc: fitz.Document, page: fitz.Page, marked: Sequence[MarkedContent]
) -> tuple[MarkedContent, ...]:
    """Give every ``BDC /Tag /Name`` the keys and ``/MCID`` of the list it names.

    The table is the page's own ``/Properties``, the one the page fingerprint
    folds.  A name it does not answer (no table, a table the page inherits,
    two spellings of the name, an entry that is no dictionary) stays unread.
    """
    if all(mark.resource is None for mark in marked):
        return tuple(marked)
    spelled: dict[str, list[object]] = {}
    for name, value in (resolve_properties_mapping(doc, page) or {}).items():
        spelled.setdefault(_unescape(name), []).append(value)
    read: dict[str, _Properties | None] = {}
    out: list[MarkedContent] = []
    for mark in marked:
        if mark.resource is None:
            out.append(mark)
            continue
        if mark.resource not in read:
            read[mark.resource] = _named_properties(doc, spelled.get(mark.resource, ()))
        found = read[mark.resource]
        out.append(mark if found is None else replace(mark, keys=found[0], mcid=found[1]))
    return tuple(out)


def _named_properties(doc: fitz.Document, values: Sequence[object]) -> _Properties | None:
    if len(values) != 1:
        return None
    target = _deref_pdf_object(doc, values[0])
    if not isinstance(target, dict):
        return None
    entries = {_unescape(key): value for key, value in target.items()}
    if len(entries) != len(target):
        return None
    mcid = entries.get("MCID")
    if "MCID" in entries and (not isinstance(mcid, int) or isinstance(mcid, bool) or mcid < 0):
        # Also a reference: the fingerprint folds the list, not what it points to.
        return None
    return frozenset(entries), mcid if isinstance(mcid, int) else None


class _Interpreter:
    """Walks the page's streams and collects shows with their full state."""

    def __init__(self, width_of: "Callable[[TextState, bytes], list[_Code] | None]") -> None:
        self._width_of = width_of
        self.shows: list[ShowRecord] = []
        self.codes: list[list[_Placed] | None] = []
        self.marked: list[MarkedContent] = []
        self._mc_open: list[int] = []
        self._gs = _GState()
        self._stack: list[_GState] = []
        self._tm: Matrix = _IDENTITY
        self._tlm: Matrix = _IDENTITY
        self._cursor_known = True
        # MuPDF rounds every declared width to a whole 1/1000 em before it
        # advances (measured on LaTeX fonts, whose widths carry a fraction:
        # 0.05 pt after 54 glyphs).  The document's own arithmetic stays the
        # layout; the drift says where MuPDF draws the glyph, for the join.
        self._drift = 0.0
        self._in_bt = False
        self._body = -1
        self._chunk = -1
        self._chunk_open = False
        self._path: list[Rect | None] = []
        self._pending_clip = False
        self._split = False
        # A show whose followers have not been seen yet.
        self._tail: int | None = None

    # ------------------------------------------------------------- driver

    def run(self, streams: list[tuple[int, bytes]]) -> None:
        carried: list[tuple[TokenKind, int, int]] = []
        carry = b""
        for xref, data in streams:
            # A splice stays inside one stream, so a chunk does too.
            self._end_chunk()
            operands: list[tuple[TokenKind, int, int]] = []
            for token in lex_content_stream(data):
                kind = token.kind
                if kind in (TokenKind.WHITESPACE, TokenKind.COMMENT):
                    continue
                if kind is TokenKind.MALFORMED:
                    raise _Malformed("malformed_token")
                if kind is TokenKind.INLINE_IMAGE_DATA:
                    operands.clear()
                    continue
                if kind is TokenKind.OPERATOR:
                    op = data[token.start : token.end]
                    if op in (b"true", b"false", b"null"):
                        operands.append((kind, token.start, token.end))
                        continue
                    if carried:
                        # Streams join between tokens, so an operand may stand
                        # in the stream before its operator (Acrobat does it).
                        shift = len(carry) + 1
                        joined = carried + [(k, a + shift, b + shift) for k, a, b in operands]
                        self._split = True
                        self._operator(
                            xref, carry + b" " + data, op, joined, token.end + shift
                        )
                        self._split = False
                        self._end_chunk()
                        carried, carry = [], b""
                    else:
                        self._operator(xref, data, op, operands, token.end)
                    operands.clear()
                    continue
                operands.append((kind, token.start, token.end))
            if operands:
                shift = len(carry) + 1 if carry else 0
                first = operands[0][1]
                carried += [(k, a - first + shift, b - first + shift) for k, a, b in operands]
                carry += (b" " if carry else b"") + data[first : operands[-1][2]]

    # ----------------------------------------------------------- operators

    def _numbers(
        self, data: bytes, operands: list[tuple[TokenKind, int, int]], count: int
    ) -> list[float]:
        if len(operands) < count:
            raise _Malformed("missing_operand")
        out: list[float] = []
        for kind, start, end in operands[-count:]:
            if kind is not TokenKind.NUMBER:
                raise _Malformed("operand_not_a_number")
            value = float(data[start:end])
            if not math.isfinite(value):
                raise _Malformed("operand_not_finite")
            out.append(value)
        return out

    def _set_text(self, **changes: object) -> None:
        self._gs.text = replace(self._gs.text, **changes)  # type: ignore[arg-type]

    def _end_chunk(self) -> None:
        self._chunk_open = False

    def _follow(self, needs_line_matrix: bool, needs_cursor: bool) -> None:
        """Tell the last show what the operator after it reads from it."""
        if self._tail is None:
            return
        show = self.shows[self._tail]
        self.shows[self._tail] = replace(
            show,
            next_needs_line_matrix=needs_line_matrix,
            next_needs_cursor=needs_cursor,
        )
        self._tail = None

    def _operator(
        self,
        xref: int,
        data: bytes,
        op: bytes,
        operands: list[tuple[TokenKind, int, int]],
        op_end: int,
    ) -> None:
        gs = self._gs
        if op in _TEXT_STATE:
            self._set_text(**{_TEXT_STATE[op]: self._numbers(data, operands, 1)[0]})
        elif op == b"Tf":
            size = self._numbers(data, operands, 1)[0]
            if len(operands) < 2 or operands[-2][0] is not TokenKind.NAME:
                raise _Malformed("tf_without_name")
            name = _decode_name(data[operands[-2][1] : operands[-2][2]])
            self._set_text(font=name, size=size)
        elif op == b"Tr":
            self._set_text(tr=int(self._numbers(data, operands, 1)[0]))
        elif op == b"w":
            value = data[operands[-1][1] : operands[-1][2]] if operands else b"1"
            self._numbers(data, operands, 1)
            self._set_text(width=value + b" w")
        elif op in _FILL_DIRECT or op in _STROKE_DIRECT:
            count = {b"g": 1, b"G": 1, b"rg": 3, b"RG": 3}.get(op, 4)
            self._numbers(data, operands, count)
            raw = data[operands[-count][1] : op_end]
            if op in _FILL_DIRECT:
                gs.fill_space = b""
                self._set_text(fill=raw)
            else:
                gs.stroke_space = b""
                self._set_text(stroke=raw)
        elif op in (b"cs", b"CS"):
            if not operands:
                raise _Malformed("colour_space_without_name")
            raw = data[operands[-1][1] : op_end]
            if op == b"cs":
                gs.fill_space = raw
                self._set_text(fill=raw)
            else:
                gs.stroke_space = raw
                self._set_text(stroke=raw)
        elif op in (b"sc", b"scn", b"SC", b"SCN"):
            if not operands:
                raise _Malformed("colour_without_operand")
            raw = data[operands[0][1] : op_end]
            if op in (b"sc", b"scn"):
                self._set_text(fill=(gs.fill_space + b" " + raw).strip())
            else:
                self._set_text(stroke=(gs.stroke_space + b" " + raw).strip())
        elif op == b"BT":
            self._in_bt = True
            self._body += 1
            self._tm = self._tlm = _IDENTITY
            self._cursor_known = True
            self._drift = 0.0
            self._end_chunk()
            self._tail = None
        elif op == b"ET":
            self._in_bt = False
            self._end_chunk()
            self._follow(False, False)
        elif op == b"Tm":
            values = self._numbers(data, operands, 6)
            self._follow(False, False)
            self._tm = self._tlm = (
                values[0], values[1], values[2], values[3], values[4], values[5]
            )
            self._cursor_known = True
            self._drift = 0.0
        elif op in (b"Td", b"TD"):
            tx, ty = self._numbers(data, operands, 2)
            if op == b"TD":
                self._set_text(tl=-ty)
            self._next_line(tx, ty)
        elif op == b"T*":
            self._next_line(0.0, -gs.text.tl)
        elif op in (b"Tj", b"TJ", b"'", b'"'):
            self._show(xref, data, op, operands, op_end)
        elif op == b"q":
            self._stack.append(
                _GState(gs.text, gs.ctm, gs.clip, gs.fill_space, gs.stroke_space, gs.gs_names)
            )
            self._end_chunk()
        elif op == b"Q":
            if self._stack:
                self._gs = self._stack.pop()
            self._end_chunk()
        elif op == b"cm":
            v = self._numbers(data, operands, 6)
            gs.ctm = matrix_concat((v[0], v[1], v[2], v[3], v[4], v[5]), gs.ctm)
            self._end_chunk()
        elif op == b"gs":
            if operands and operands[-1][0] is TokenKind.NAME:
                name = _decode_name(data[operands[-1][1] : operands[-1][2]])
                gs.gs_names = gs.gs_names + (name,)
            else:
                raise _Malformed("gs_without_name")
            self._end_chunk()
        elif op in (b"BDC", b"BMC"):
            self._mc_open.append(len(self.marked))
            self.marked.append(_marked_content(len(self.marked), data, op, operands))
            self._end_chunk()
        elif op == b"EMC":
            if not self._mc_open:
                raise _Malformed("emc_underflow")
            self._mc_open.pop()
            self._end_chunk()
        else:
            self._path_operator(data, op, operands)
            self._end_chunk()

    def _path_operator(
        self, data: bytes, op: bytes, operands: list[tuple[TokenKind, int, int]]
    ) -> None:
        gs = self._gs
        if op == b"re":
            x, y, w, h = self._numbers(data, operands, 4)
            if _is_diagonal(gs.ctm):
                a, _b, _c, d, e, f = gs.ctm
                xs = (x * a + e, (x + w) * a + e)
                ys = (y * d + f, (y + h) * d + f)
                self._path.append((min(xs), min(ys), max(xs), max(ys)))
            else:
                self._path.append(None)
        elif op in _PATH_OPS:
            self._path.append(None)
        elif op in (b"W", b"W*"):
            self._pending_clip = True
        elif op in _PAINT_OPS:
            if self._pending_clip:
                gs.clip = _intersect_clip(gs.clip, self._path)
                self._pending_clip = False
            self._path = []

    def _next_line(self, tx: float, ty: float) -> None:
        self._follow(True, False)
        self._tlm = matrix_concat((1.0, 0.0, 0.0, 1.0, tx, ty), self._tlm)
        self._tm = self._tlm
        self._cursor_known = True
        self._drift = 0.0

    # --------------------------------------------------------------- shows

    def _show(
        self,
        xref: int,
        data: bytes,
        op: bytes,
        operands: list[tuple[TokenKind, int, int]],
        op_end: int,
    ) -> None:
        if not self._in_bt:
            raise _Malformed("show_outside_text_object")
        if not operands:
            raise _Malformed("show_without_operand")
        op_start = operands[-1][1]
        items: list[ArrayItem] = []
        if op == b"TJ":
            if operands[-1][0] is not TokenKind.ARRAY_CLOSE:
                raise _Malformed("tj_without_array")
            depth = len(operands) - 2
            while depth >= 0 and operands[depth][0] is not TokenKind.ARRAY_OPEN:
                depth -= 1
            if depth < 0:
                raise _Malformed("tj_without_array")
            op_start = operands[depth][1]
            parts = operands[depth + 1 : -1]
        else:
            if op == b'"':
                aw, ac = self._numbers(data, operands[:-1], 2)
                self._set_text(tw=aw, tc=ac)
                op_start = operands[-3][1]
            if op in (b"'", b'"'):
                self._next_line(0.0, -self._gs.text.tl)
            parts = operands[-1:]
        for kind, start, end in parts:
            raw = data[start:end]
            if kind is TokenKind.NUMBER:
                value = float(raw)
                if not math.isfinite(value):
                    raise _Malformed("kern_not_finite")
                items.append(ArrayItem(None, value))
            elif kind is TokenKind.STRING:
                items.append(ArrayItem(decode_literal_string(raw)))
            elif kind is TokenKind.HEXSTRING:
                items.append(ArrayItem(decode_hex_string(raw)))
            else:
                raise _Malformed("show_operand")

        self._follow(False, True)
        if not self._chunk_open:
            self._chunk += 1
            self._chunk_open = True
        gs = self._gs
        show = ShowRecord(
            index=len(self.shows),
            stream_xref=xref,
            operator=op.decode("latin-1"),
            op_start=-1 if self._split else op_start,
            op_end=-1 if self._split else op_end,
            body=self._body,
            chunk=self._chunk,
            state=gs.text,
            tm=self._tm,
            tlm=self._tlm,
            ctm=gs.ctm,
            clip=gs.clip,
            items=tuple(items),
            mc_stack=tuple(self._mc_open),
            gs_names=gs.gs_names,
        )
        placed = self._place(show) if self._cursor_known else None
        self.shows.append(show)
        self.codes.append(placed)
        self._tail = show.index

    def _place(self, show: ShowRecord) -> "list[_Placed] | None":
        """Cursor walk over one show; ``None`` when a width is not declared."""
        state = show.state
        th = state.tz / 100.0
        cursor = drawn = 0.0
        placed: list[_Placed] = []
        for item in show.items:
            if item.data is None:
                shift = item.kern / 1000.0 * state.size * th
                cursor -= shift
                drawn -= shift
                continue
            codes = self._width_of(state, item.data)
            if codes is None:
                self._cursor_known = False
                return None
            for code, width in codes:
                natural = width / 1000.0 * state.size * th
                extra = state.tc * th
                if code == b" ":
                    extra += state.tw * th
                placed.append(
                    _Placed(code, cursor, self._drift + drawn - cursor, natural, extra)
                )
                cursor += natural + extra
                drawn += math.floor(width + 0.5) / 1000.0 * state.size * th + extra
        self._drift += drawn - cursor
        self._tm = matrix_concat((1.0, 0.0, 0.0, 1.0, cursor, 0.0), show.tm)
        return placed


_Code = tuple[bytes, float]


@dataclass(frozen=True)
class _Placed:
    code: bytes
    cursor: float
    drift: float  # see ``_Interpreter._drift``
    natural: float
    extra: float


def _intersect_clip(clip: Clip, path: list[Rect | None]) -> Clip:
    if len(path) != 1 or path[0] is None:
        return Clip(clip.rect, False)
    rect = path[0]
    if clip.rect is None:
        return Clip(rect, clip.proven)
    old = clip.rect
    return Clip(
        (
            max(old[0], rect[0]),
            max(old[1], rect[1]),
            min(old[2], rect[2]),
            min(old[3], rect[3]),
        ),
        clip.proven,
    )


# ==================================================================== fonts


def split_codes(capability: FontCapability | None, data: bytes) -> list[_Code] | None:
    """The character codes of a shown string with their declared widths.

    ``None`` when the document does not declare the advance of every code: the
    cursor after such a string is unknown, so nothing may be placed after it.
    """
    if capability is None:
        return None
    if capability.cid is not None:
        if len(data) % 2:
            return None
        out: list[_Code] = []
        for at in range(0, len(data), 2):
            code = data[at : at + 2]
            width = capability.cid.width_of_cid(int.from_bytes(code, "big"))
            if not math.isfinite(width):
                return None
            out.append((code, width))
        return out
    if capability.subtype not in ("Type1", "TrueType"):
        return None
    if capability.widths is not None:
        out = []
        for value in data:
            at = value - capability.first_char
            if not 0 <= at < len(capability.widths):
                return None
            out.append((bytes([value]), capability.widths[at]))
        return out
    if capability.advance_source == "face" and capability.face is not None:
        out = []
        for value in data:
            if not 0x20 <= value <= 0x7E:
                return None
            out.append((bytes([value]), capability.face.glyph_advance(value) * 1000.0))
        return out
    return None


# ==================================================================== trace


def _base_name(name: str) -> str:
    return name.split("+", 1)[-1] if re.match(r"^[A-Z]{6}\+", name) else name


def read_trace(page: fitz.Page) -> tuple[TraceGlyph, ...]:
    """MuPDF's text trace as plain records, one per painted glyph.

    A glyph that stands for several characters (a ligature) is reported as one
    glyph followed by entries with glyph id -1 at the same place; their
    characters are folded into the first.
    """
    out: list[TraceGlyph] = []
    for span in page.get_texttrace():
        for ucs, gid, origin, bbox in span["chars"]:
            char = chr(ucs) if 0 < ucs <= 0x10FFFF else "�"
            if gid < 0 and out and out[-1].seqno == span["seqno"]:
                out[-1] = replace(out[-1], text=out[-1].text + char)
                continue
            out.append(
                TraceGlyph(
                    index=len(out),
                    seqno=int(span["seqno"]),
                    kind=int(span["type"]),
                    font=str(span["font"]),
                    gid=int(gid),
                    text=char,
                    origin=(float(origin[0]), float(origin[1])),
                    bbox=(
                        float(bbox[0]), float(bbox[1]), float(bbox[2]), float(bbox[3])
                    ),
                )
            )
    return tuple(out)


_TRACE_KINDS = {0: (0,), 1: (1,), 2: (0, 1), 3: (3,)}


class _TraceIndex:
    """Trace glyphs by position, for the join."""

    def __init__(self, trace: tuple[TraceGlyph, ...]) -> None:
        self._cells: dict[tuple[int, int], list[TraceGlyph]] = {}
        for glyph in trace:
            self._cells.setdefault(self._cell(glyph.origin), []).append(glyph)

    @staticmethod
    def _cell(point: Point) -> tuple[int, int]:
        return (math.floor(point[0]), math.floor(point[1]))

    def near(self, point: Point) -> list[TraceGlyph]:
        cx, cy = self._cell(point)
        found: list[TraceGlyph] = []
        for x in (cx - 1, cx, cx + 1):
            for y in (cy - 1, cy, cy + 1):
                for glyph in self._cells.get((x, y), ()):
                    if (
                        abs(glyph.origin[0] - point[0]) <= GLYPH_JOIN_TOL
                        and abs(glyph.origin[1] - point[1]) <= GLYPH_JOIN_TOL
                    ):
                        found.append(glyph)
        return found


# ================================================================= the pass


def build_page_pass(
    doc: fitz.Document,
    page: fitz.Page,
    registry: DocumentFontRegistry,
    *,
    fingerprint: str | None = None,
) -> PagePass:
    """Analyse ``page``.  Never raises for page content: a page this module
    cannot read comes back with ``refusal`` set and no shows."""
    to_page = page.transformation_matrix
    base = PagePass(
        fingerprint=fingerprint or page_fingerprint(doc, page),
        cropbox=(0.0, 0.0, float(page.rect.width), float(page.rect.height)),
        to_page=(to_page.a, to_page.b, to_page.c, to_page.d, to_page.e, to_page.f),
        shows=(),
        glyphs=(),
        trace=(),
        marked=(),
    )
    if page.rotation:
        return replace(base, refusal="page_rotated")
    try:
        return _analyse(doc, page, registry, base)
    except (fitz.mupdf.FzErrorBase, RuntimeError, ValueError) as exc:
        logger.warning("page %d cannot be read: %s", page.number, exc)
        return replace(base, refusal="page_unreadable")


def _analyse(
    doc: fitz.Document, page: fitz.Page, registry: DocumentFontRegistry, base: PagePass
) -> PagePass:
    streams = read_page_streams(doc, page)
    if sum(len(data) for _x, data in streams) > DEFAULT_MAX_REPLAY_BYTES:
        return replace(base, refusal="content_stream_too_large")

    capabilities = registry.page_capabilities(page)

    def width_of(state: TextState, data: bytes) -> list[_Code] | None:
        return split_codes(capabilities.get(state.font or ""), data)

    walker = _Interpreter(width_of)
    try:
        walker.run(streams)
    except _Malformed as exc:
        return replace(base, refusal=f"malformed:{exc}")

    trace = read_trace(page)
    glyphs, unbound = _join(walker, capabilities, trace, base.to_page)
    painted = {index for glyph in glyphs for index in glyph.trace}
    return replace(
        base,
        shows=tuple(walker.shows),
        glyphs=glyphs,
        trace=trace,
        marked=_resolve_named(doc, page, walker.marked),
        unbound=unbound,
        foreign_trace=tuple(t.index for t in trace if t.index not in painted),
    )


def _join(
    walker: _Interpreter,
    capabilities: dict[str, FontCapability],
    trace: tuple[TraceGlyph, ...],
    to_page: Matrix,
) -> tuple[tuple[PageGlyph, ...], dict[int, str]]:
    """Pair every predicted glyph with the trace glyph(s) that paint it."""
    index = _TraceIndex(trace)
    taken: set[int] = set()
    unbound: dict[int, str] = {}
    glyphs: list[PageGlyph] = []
    # One code of one font resource is one glyph.  The map is learned from the
    # page and a contradiction unbinds the show: it would mean the prediction
    # paired a glyph with somebody else's ink.
    learned: dict[tuple[int, bytes], int] = {}
    for show, placed in zip(walker.shows, walker.codes, strict=True):
        if placed is None:
            unbound[show.index] = "advance_unknown"
            continue
        state = show.state
        capability = capabilities.get(state.font or "")
        trm = matrix_concat(show.tm, show.ctm)
        kinds = _TRACE_KINDS.get(state.tr)
        reason: str | None = None
        if kinds is None:
            reason = "render_mode"
        elif not (_is_diagonal(show.tm) and _is_diagonal(show.ctm)):
            reason = "matrix_not_upright"
        elif trm[0] <= _EPS or trm[3] <= _EPS or state.tz <= 0 or state.size <= 0:
            reason = "matrix_not_upright"
        for item in placed:
            # The rise is a text-space offset, so it goes through the matrix.
            x = item.cursor * trm[0] + state.ts * trm[2] + trm[4]
            y = item.cursor * trm[1] + state.ts * trm[3] + trm[5]
            drawn = x + item.drift * trm[0]
            page_origin = (
                drawn * to_page[0] + y * to_page[2] + to_page[4],
                drawn * to_page[1] + y * to_page[3] + to_page[5],
            )
            glyph = PageGlyph(
                index=len(glyphs),
                show=show.index,
                code=item.code,
                origin=(x, y),
                page_origin=page_origin,
                advance=item.natural * trm[0],
                spacing=item.extra * trm[0],
            )
            if reason is None and kinds is not None:
                found, why = _partners(
                    index, taken, page_origin, kinds, capability, item.code
                )
                if found is None:
                    reason = why
                else:
                    key = (capability.font_xref if capability else 0, item.code)
                    if learned.setdefault(key, found[0].gid) != found[0].gid:
                        reason = "code_paints_two_glyphs"
                    else:
                        taken.update(t.index for t in found)
                        glyph = replace(
                            glyph,
                            gid=found[0].gid,
                            text=found[0].text,
                            trace=tuple(t.index for t in found),
                        )
            glyphs.append(glyph)
        if reason is not None:
            unbound[show.index] = reason
    return tuple(glyphs), unbound


def _partners(
    index: _TraceIndex,
    taken: set[int],
    origin: Point,
    kinds: tuple[int, ...],
    capability: FontCapability | None,
    code: bytes,
) -> tuple[list[TraceGlyph] | None, str]:
    """The trace glyph of each wanted kind at ``origin``, or why there is none."""
    near = [t for t in index.near(origin) if t.index not in taken]
    found: list[TraceGlyph] = []
    for kind in kinds:
        options = [t for t in near if t.kind == kind]
        if len(options) > 1 and capability is not None and capability.cid is not None:
            gid = capability.cid.gid_for(int.from_bytes(code, "big"))
            options = [t for t in options if t.gid == gid]
        if len(options) > 1 and capability is not None:
            name = _base_name(capability.basefont)
            options = [t for t in options if _base_name(t.font) == name]
        if not options:
            return None, "no_trace_partner"
        if len(options) > 1:
            return None, "ambiguous_glyph_join"
        found.append(options[0])
    if len({t.gid for t in found}) != 1:
        return None, "ambiguous_glyph_join"
    return found, ""
