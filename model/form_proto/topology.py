"""U4 prototype: the form *occurrences* of a page (read only).

``page.get_xobjects()`` lists resources; an edit needs the invocations: which ``Do``, in which stream, under which CTM,
inside which other form.  ``walk_page`` interprets the page's content (state carried across its streams) and every form it
paints, and returns one :class:`Occurrence` per painted form, the chain of ``Do`` operators from the page down to it.

Matrices are Python floats end to end (``fitz.Matrix`` rounds to float32).  Everything a caller cannot rely on is recorded
on the occurrence or the walk, never guessed: a cycle, an unresolved name, a budget stop.
"""

from __future__ import annotations

import hashlib
import math
import re
from collections.abc import Iterator
from dataclasses import dataclass, field

import fitz

from model.pdf_content_ops import AffineMatrix, affine_concat
from model.text_commit.pdf_lexer import TokenKind, lex_content_stream
from model.vector_paths.commit_state import exact_dict_items
from utils.pdf_object_source import xref_object_exact

IDENTITY: AffineMatrix = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)
MAX_DEPTH = 28  # MuPDF and Poppler both stop runaway nesting; a real chain is far below this
MAX_OCCURRENCES = 50_000  # per page
MAX_DECODED_BYTES = 256 * 1024 * 1024  # per walk, every distinct stream once
SINGULAR_DET = 1e-12

_REF = re.compile(r"^\s*(\d+)\s+\d+\s+R\s*$")
_REFS = re.compile(r"(\d+)\s+\d+\s+R(?![^\s/<>\[\](){}%])")
_NUMBERS = re.compile(r"[+-]?(?:\d+\.?\d*|\.\d+)")
_NAME_ESCAPE = re.compile(r"#([0-9A-Fa-f]{2})")
_DEVICE_SPACES = frozenset({"DeviceGray", "DeviceRGB", "DeviceCMYK"})
_SHOWS = frozenset({b"Tj", b"TJ", b"'", b'"'})
_PAINTS = frozenset({b"S", b"s", b"f", b"F", b"f*", b"B", b"B*", b"b", b"b*"})
_PAINT_WORD = re.compile(rb"(?<![^\x00\t\n\x0c\r ])(?:S|s|F|f\*?|B\*?|b\*?)(?![^\x00\t\n\x0c\r ])")
# state operator -> the key under which only its last value matters
_NUMERIC_STATE = {
    b"w": "w", b"J": "J", b"j": "j", b"M": "M", b"d": "d", b"i": "i", b"ri": "ri",
    b"Tc": "Tc", b"Tw": "Tw", b"Tz": "Tz", b"TL": "TL", b"Tr": "Tr", b"Ts": "Ts",
}
_FILL_COLOUR = frozenset({b"g", b"rg", b"k"})
_STROKE_COLOUR = frozenset({b"G", b"RG", b"K"})
RESTATING = frozenset({"ActualText", "Alt", "E", "OCGs", "MCID"})  # MCID: the structure tree may restate the text


class TopologyLimit(Exception):
    """A page needs more than a budget allows; the walk returns nothing rather than a part of it."""


def decode_name(raw: str) -> str:
    """A name without its slash, ``#xx`` escapes resolved: two spellings of one name compare equal."""
    return _NAME_ESCAPE.sub(lambda m: chr(int(m.group(1), 16)), raw.lstrip("/"))


# ------------------------------------------------------------------------------------------------- object reading


def reference(text: str | None) -> int | None:
    """The object number when ``text`` is one indirect reference."""
    match = _REF.match(text or "")
    return int(match.group(1)) if match else None


def resolve(doc: fitz.Document, text: str | None) -> str | None:
    """``text`` with a leading chain of references followed; ``None`` for an absent, null or unreadable value."""
    for _ in range(9):
        if text is None or text.strip() in ("", "null"):
            return None
        xref = reference(text)
        if xref is None:
            return text
        if not 0 < xref < doc.xref_length():
            return None
        try:
            text = xref_object_exact(doc, xref)
        except (RuntimeError, ValueError):
            return None
    return None


def dict_items(doc: fitz.Document, text: str | None) -> dict[str, str] | None:
    """The entries of the dictionary ``text`` is, or refers to (keys keep their slash and spelling)."""
    resolved = resolve(doc, text)
    items = exact_dict_items(resolved) if resolved is not None else None
    return None if items is None else dict(items)


def object_items(doc: fitz.Document, xref: int) -> dict[str, str]:
    """The entries of object ``xref`` (a stream's dictionary); empty when it is not a readable dictionary."""
    return dict_items(doc, f"{xref} 0 R") or {}


def numbers(doc: fitz.Document, text: str | None, count: int) -> tuple[float, ...] | None:
    """Exactly ``count`` finite numbers of the array ``text`` is, or refers to; no indirect elements."""
    resolved = resolve(doc, text)
    if resolved is None or not resolved.strip().startswith("[") or _REFS.search(resolved):
        return None
    body = resolved.strip()[1:-1].split()
    if len(body) != count or not all(_NUMBERS.fullmatch(v) for v in body):
        return None
    values = tuple(float(v) for v in body)
    return values if all(math.isfinite(v) for v in values) else None


def page_resources(doc: fitz.Document, page_xref: int) -> tuple[int | None, str | None]:
    """``(holder, value)`` of the page's effective ``/Resources``: its own, else the nearest ancestor's."""
    node, seen = page_xref, set()
    while node not in seen:
        seen.add(node)
        items = object_items(doc, node)
        value = items.get("/Resources")
        if value is not None and value.strip() != "null":
            return node, value
        parent = reference(items.get("/Parent"))
        if parent is None:
            break
        node = parent
    return None, None


# ------------------------------------------------------------------------------------------------- content reading


@dataclass(frozen=True)
class StateOp:
    """One graphics-state operator still in force: its bytes, and the resource names they need."""

    key: str
    raw: bytes
    names: tuple[tuple[str, str], ...] = ()  # (resource category, name)


@dataclass(frozen=True)
class Marked:
    """One marked-content sequence open around a ``Do``."""

    tag: str
    keys: frozenset[str] | None  # names in its inline property list (nothing for BMC); None: unreadable
    properties: str | None = None  # or the /Properties name it refers to


State = tuple[StateOp, ...]  # in execution order, at most one entry per key except ``gs``


@dataclass(frozen=True)
class DoCall:
    """One ``Do`` of one container, in that container's own space."""

    stream_index: int
    stream_xref: int
    name: str  # decoded
    name_span: tuple[int, int]  # the operand token, slash included
    do_span: tuple[int, int]
    ctm: AffineMatrix  # since the start of the container
    state: State
    in_text: bool
    in_oc: bool
    clipped: bool
    clips_if_inherited: bool = False  # text was shown before it under a render mode only the invoker knows
    marked: tuple[Marked, ...] = ()


@dataclass(frozen=True)
class ContentFacts:
    """What one container's content does, independent of who invokes it."""

    calls: tuple[DoCall, ...]
    shows: int
    paints: int
    inline_images: int
    malformed: bool
    nbytes: int
    digest: bytes = b""  # of the decoded streams: an equal-length change is a change


class _Run:
    """The state one container's interpretation carries."""

    def __init__(self) -> None:
        self.ctm = IDENTITY
        self.state: dict[str, StateOp] = {}
        self.clipped = False
        self.maybe_clipped = False  # clipped when the invoker's text render mode is a clip mode
        self.stack: list[tuple[AffineMatrix, dict[str, StateOp], bool, bool]] = []
        self.marked: list[Marked] = []
        self.in_text = False
        self.text_clip = self.maybe_text_clip = False  # pending until ET
        self.malformed = False

    def put(self, op: StateOp) -> None:
        self.state.pop(op.key, None)  # re-inserted at the end: order is execution order
        self.state[op.key] = op

    def show(self) -> None:
        """Text shown under render modes 4 to 7 joins the clip at the next ET."""
        mode = self.state.get("Tr")
        if mode is None:
            self.maybe_text_clip = True
        elif clips_text(mode):
            self.text_clip = True

    def end_text(self) -> None:
        self.in_text = False
        self.clipped |= self.text_clip
        self.maybe_clipped |= self.maybe_text_clip
        self.text_clip = self.maybe_text_clip = False


def clips_text(mode: StateOp) -> bool:
    """Whether a ``Tr`` operator sets a clip mode; an unreadable operand counts as one."""
    try:
        return float(mode.raw.split()[-2]) not in (0.0, 1.0, 2.0, 3.0)
    except (ValueError, IndexError):
        return True


def _marked(operands: list[tuple[TokenKind, bytes]], op: bytes) -> Marked:
    names = [decode_name(v.decode("latin-1")) if k is TokenKind.NAME else None for k, v in operands]
    tag = (names[0] if names else None) or ""
    if op == b"BMC":
        return Marked(tag, frozenset() if len(operands) == 1 and tag else None)
    if len(operands) == 2 and names[1] is not None:
        return Marked(tag, None, names[1])
    if len(operands) >= 3 and operands[1][0] is TokenKind.DICT_OPEN and tag:
        return Marked(tag, frozenset(n for n in names[1:] if n is not None))  # a value that is a name counts too
    return Marked(tag, None)


def _double_quote(run: _Run, operands: list[tuple[TokenKind, bytes]]) -> None:
    """``aw ac string "`` leaves ``aw Tw`` and ``ac Tc`` in force."""
    if len(operands) < 3 or any(k is not TokenKind.NUMBER for k, _ in operands[-3:-1]):
        run.malformed = True
        return
    run.put(StateOp("Tw", operands[-3][1] + b" Tw"))
    run.put(StateOp("Tc", operands[-2][1] + b" Tc"))


def _colour(run: _Run, op: bytes, raw: bytes, operands: list[tuple[TokenKind, bytes]]) -> None:
    """Colour of one side: ``fill`` / ``stroke`` holds the space (or a device colour), ``...+`` a later sc / scn."""
    side = "stroke" if op[:1].isupper() else "fill"
    names = [decode_name(v.decode("latin-1")) for k, v in operands if k is TokenKind.NAME]
    if op in (b"sc", b"SC", b"scn", b"SCN"):
        run.put(StateOp(side + "+", raw, tuple(("Pattern", n) for n in names)))
        return
    run.state.pop(side + "+", None)
    space = names[-1] if names else ""
    run.put(StateOp(side, raw, (("ColorSpace", space),) if op in (b"cs", b"CS") and space not in _DEVICE_SPACES else ()))


def read_content(streams: list[tuple[int, bytes]], *, coalesce: bool = False) -> ContentFacts:
    """Interpret one container's streams: ``Do`` calls with their CTM and state, and counts.

    ``coalesce`` skips inert path runs in one step (the census); the calls and counts are the same, but a ``J``, ``i``
    or device colour set inside such a run is not in ``DoCall.state``, so an edit must read without it."""
    run = _Run()
    calls: list[DoCall] = []
    shows = paints = inline_images = 0
    for index, (xref, data) in enumerate(streams):
        operands: list[tuple[TokenKind, bytes]] = []
        first: int | None = None
        last_span = (0, 0)
        depth = 0
        for token in lex_content_stream(data, coalesce_inert=coalesce):
            kind = token.kind
            if kind is TokenKind.INERT_RUN:
                span = data[token.start : token.end]
                paints += len(_PAINT_WORD.findall(span))
                if b"W" in span:
                    run.clipped = True
                operands, first = [], None
                continue
            if kind in (TokenKind.WHITESPACE, TokenKind.COMMENT):
                continue
            if kind is TokenKind.MALFORMED:
                run.malformed = True
                continue
            if kind is TokenKind.INLINE_IMAGE_DATA:
                inline_images += 1
                operands, first = [], None
                continue
            if first is None:
                first = token.start
            if kind is not TokenKind.OPERATOR or data[token.start : token.end] in (b"true", b"false", b"null"):
                if kind in (TokenKind.ARRAY_OPEN, TokenKind.DICT_OPEN):
                    depth += 1
                elif kind in (TokenKind.ARRAY_CLOSE, TokenKind.DICT_CLOSE):
                    depth = max(0, depth - 1)
                operands.append((kind, data[token.start : token.end]))
                last_span = (token.start, token.end)
                continue
            op = data[token.start : token.end]
            raw = data[first : token.end]
            if op == b"q":
                run.stack.append((run.ctm, dict(run.state), run.clipped, run.maybe_clipped))
            elif op == b"Q":
                if run.stack:
                    run.ctm, run.state, run.clipped, run.maybe_clipped = run.stack.pop()
                else:
                    run.malformed = True
            elif op == b"cm":
                tail = operands[-6:]
                if len(tail) == 6 and all(k is TokenKind.NUMBER for k, _ in tail):
                    a, b, c, d, e, f = (float(v) for _, v in tail)
                    run.ctm = affine_concat((a, b, c, d, e, f), run.ctm)
                else:
                    run.malformed = True
            elif op in _NUMERIC_STATE:
                run.put(StateOp(_NUMERIC_STATE[op], raw))
            elif op == b"Tf":
                names = [decode_name(v.decode("latin-1")) for k, v in operands if k is TokenKind.NAME]
                run.put(StateOp("Tf", raw, (("Font", names[-1] if names else ""),)))
            elif op == b"gs":
                name = decode_name(operands[-1][1].decode("latin-1")) if operands else ""
                run.put(StateOp(f"gs:{name}", raw, (("ExtGState", name),)))
            elif op in _FILL_COLOUR or op in _STROKE_COLOUR or op in (b"cs", b"CS", b"sc", b"SC", b"scn", b"SCN"):
                _colour(run, op, raw, operands)
            elif op in (b"W", b"W*"):
                run.clipped = True
            elif op in (b"BMC", b"BDC"):
                run.marked.append(_marked(operands, op))
            elif op == b"EMC":
                if run.marked:
                    run.marked.pop()
            elif op == b"BT":
                run.in_text = True
            elif op == b"ET":
                run.end_text()
            elif op == b"TD":  # also sets the leading, which outlives the text object
                if len(operands) == 2 and operands[1][0] is TokenKind.NUMBER:
                    leading = operands[1][1]
                    run.put(StateOp("TL", (leading[1:] if leading[:1] == b"-" else b"-" + leading.lstrip(b"+")) + b" TL"))
                else:
                    run.malformed = True
            elif op in _SHOWS:
                shows += 1
                if op == b'"':
                    _double_quote(run, operands)
                run.show()
            elif op in _PAINTS:
                paints += 1
            elif op == b"Do":
                if operands and operands[-1][0] is TokenKind.NAME and depth == 0:
                    calls.append(
                        DoCall(
                            stream_index=index, stream_xref=xref, name=decode_name(operands[-1][1].decode("latin-1")),
                            name_span=last_span, do_span=(last_span[0], token.end), ctm=run.ctm,
                            state=tuple(run.state.values()), in_text=run.in_text,
                            in_oc=any(m.tag == "OC" for m in run.marked), clipped=run.clipped,
                            clips_if_inherited=run.maybe_clipped, marked=tuple(run.marked),
                        )
                    )
                else:
                    run.malformed = True
            operands, first, depth = [], None, 0
    return ContentFacts(
        calls=tuple(calls), shows=shows, paints=paints, inline_images=inline_images, malformed=run.malformed,
        nbytes=sum(len(d) for _, d in streams), digest=hashlib.sha256(b"\n".join(d for _, d in streams)).digest(),
    )


# ------------------------------------------------------------------------------------------------- occurrences


@dataclass(frozen=True)
class FormFacts:
    """One Form XObject object, read once per walk."""

    xref: int
    matrix: AffineMatrix
    bbox: tuple[float, float, float, float] | None
    own_resources: bool
    keys: frozenset[str]
    content: ContentFacts
    geometry_ok: bool  # /Matrix absent or six numbers, /BBox four numbers
    dictionary: bytes = b""  # digest of the form's dictionary as printed


@dataclass(frozen=True)
class Link:
    """One step of a chain: ``container`` paints ``form`` with ``call``."""

    container_xref: int  # the page object, or the form whose content holds the Do
    call: DoCall
    form: FormFacts


@dataclass(frozen=True)
class Occurrence:
    """One painted form: the page's ``Do``, then one ``Do`` per enclosing form, down to ``leaf``."""

    page_index: int
    page_xref: int
    links: tuple[Link, ...]

    @property
    def leaf(self) -> FormFacts:
        return self.links[-1].form

    @property
    def depth(self) -> int:
        return len(self.links)

    @property
    def to_user(self) -> AffineMatrix:
        """Leaf form space -> the page's default user space: /Matrix, then the CTM at the Do, level by level."""
        total = IDENTITY
        for link in reversed(self.links):
            total = affine_concat(affine_concat(total, link.form.matrix), link.call.ctm)
        return total

    @property
    def clipped(self) -> bool:
        """A clip other than the /BBoxes may be in force where the leaf is painted."""
        inherited = False  # the render mode the page starts with paints
        for link in self.links:
            if link.call.clipped or (inherited and link.call.clips_if_inherited):
                return True
            mode = next((op for op in link.call.state if op.key == "Tr"), None)
            inherited = inherited if mode is None else clips_text(mode)
        return False

    @property
    def singular(self) -> bool:
        a, b, c, d, _, _ = self.to_user
        return not abs(a * d - b * c) > SINGULAR_DET


@dataclass
class PageWalk:
    page_index: int
    page_xref: int
    direct: ContentFacts
    occurrences: list[Occurrence] = field(default_factory=list)
    cycles: int = 0
    unresolved: int = 0  # a Do whose name no resource holds, or whose target is unreadable
    images: int = 0
    malformed_forms: int = 0
    cyclic_forms: set[int] = field(default_factory=set)  # forms that paint themselves, directly or through others


class FormReader:
    """Form facts and resource maps of one document state, read once each."""

    def __init__(self, doc: fitz.Document, *, coalesce: bool = False) -> None:
        self.doc = doc
        self.coalesce = coalesce
        self._forms: dict[int, FormFacts | None] = {}
        self._maps: dict[str, dict[str, int]] = {}
        self._decoded = 0

    def _charge(self, size: int) -> None:
        self._decoded += size
        if self._decoded > MAX_DECODED_BYTES:
            raise TopologyLimit(f"decoded content exceeds {MAX_DECODED_BYTES} bytes")

    def form(self, xref: int) -> FormFacts | None:
        """``None`` when ``xref`` is not a readable Form XObject."""
        if xref not in self._forms:
            self._forms[xref] = self._read_form(xref)
        return self._forms[xref]

    def _read_form(self, xref: int) -> FormFacts | None:
        items = object_items(self.doc, xref)
        if (resolve(self.doc, items.get("/Subtype")) or "").strip() != "/Form":
            return None
        try:
            data = self.doc.xref_stream(xref)
        except (RuntimeError, ValueError, fitz.mupdf.FzErrorBase):
            return None
        if data is None:
            return None
        self._charge(len(data))
        matrix = numbers(self.doc, items.get("/Matrix"), 6)
        bbox = numbers(self.doc, items.get("/BBox"), 4)
        absent = resolve(self.doc, items.get("/Matrix")) is None
        return FormFacts(
            xref=xref,
            matrix=IDENTITY if matrix is None else (matrix[0], matrix[1], matrix[2], matrix[3], matrix[4], matrix[5]),
            bbox=None if bbox is None else (
                min(bbox[0], bbox[2]), min(bbox[1], bbox[3]), max(bbox[0], bbox[2]), max(bbox[1], bbox[3])
            ),
            own_resources=dict_items(self.doc, items.get("/Resources")) is not None,
            keys=frozenset(items),
            content=read_content([(xref, data)], coalesce=self.coalesce),
            geometry_ok=(absent or matrix is not None) and bbox is not None,
            dictionary=hashlib.sha256(repr(sorted(items.items())).encode("utf-8", "surrogatepass")).digest(),
        )

    def xobjects(self, resources: str | None) -> dict[str, int]:
        """Decoded name -> xref of the ``/XObject`` entries of the resource dictionary ``resources``."""
        if resources is None:
            return {}
        if resources not in self._maps:
            found: dict[str, int] = {}
            holder = dict_items(self.doc, resources) or {}
            for name, value in (dict_items(self.doc, holder.get("/XObject")) or {}).items():
                xref = reference(value)
                if xref is not None:
                    found[decode_name(name)] = xref
            self._maps[resources] = found
        return self._maps[resources]

    def is_image(self, xref: int) -> bool:
        return (resolve(self.doc, object_items(self.doc, xref).get("/Subtype")) or "").strip() == "/Image"


def page_streams(doc: fitz.Document, page: fitz.Page) -> list[tuple[int, bytes]]:
    return [(int(x), doc.xref_stream(int(x)) or b"") for x in page.get_contents()]


def walk_page(doc: fitz.Document, page_index: int, *, reader: FormReader | None = None) -> PageWalk:
    """Every form occurrence ``page_index`` paints, in paint order, parents before children."""
    reader = reader or FormReader(doc)
    page = doc[page_index]
    streams = page_streams(doc, page)
    reader._charge(sum(len(d) for _, d in streams))
    direct = read_content(streams, coalesce=reader.coalesce)
    walk = PageWalk(page_index=page_index, page_xref=page.xref, direct=direct)
    _, resources = page_resources(doc, page.xref)
    for occurrence in _descend(reader, walk, direct.calls, page.xref, resources, ()):
        walk.occurrences.append(occurrence)
        if len(walk.occurrences) > MAX_OCCURRENCES:
            raise TopologyLimit(f"page paints more than {MAX_OCCURRENCES} forms")
    return walk


def _descend(
    reader: FormReader, walk: PageWalk, calls: tuple[DoCall, ...], container: int, resources: str | None,
    above: tuple[Link, ...],
) -> Iterator[Occurrence]:
    names = reader.xobjects(resources)
    for call in calls:
        xref = names.get(call.name)
        if xref is None:
            walk.unresolved += 1
            continue
        form = reader.form(xref)
        if form is None:
            if reader.is_image(xref):
                walk.images += 1
            else:
                walk.unresolved += 1
            continue
        start = next((k for k, link in enumerate(above) if link.form.xref == xref), None)
        if start is not None:
            walk.cycles += 1
            walk.cyclic_forms.update(link.form.xref for link in above[start:])
            continue
        if len(above) >= MAX_DEPTH:
            raise TopologyLimit(f"forms nest deeper than {MAX_DEPTH}")
        if form.content.malformed:
            walk.malformed_forms += 1
        links = (*above, Link(container_xref=container, call=call, form=form))
        yield Occurrence(page_index=walk.page_index, page_xref=walk.page_xref, links=links)
        if form.content.calls:
            # a form without its own /Resources resolves names where its invoker does (MuPDF and Poppler)
            inner = object_items(reader.doc, xref).get("/Resources") if form.own_resources else resources
            yield from _descend(reader, walk, form.content.calls, xref, inner, links)
