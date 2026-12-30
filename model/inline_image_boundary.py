"""Where an inline image ends, proved from the bytes or refused (plans/inline-image-boundary.md; lane A5).

``BI <dictionary> ID <payload> EI`` has no reliable terminator: the payload may hold the bytes ``EI``.  Taking the first
one that looks like an operator let payload bytes act as operators (measured 2026-12-24: a payload holding ``EI 0 Tr``
overwrote a real ``3 Tr`` and an edit the engine refuses was committed).  ``inline_image_end`` returns the end only when
the dictionary and the payload's own structure fix it, else ``None``; it never searches for a plausible ``EI``.

Pure bytes, standard library only, so the text replay, the vector scanner and the image scanner share it.

The rule to agree with is MuPDF's (probed on 1.27): it decodes the W x H samples the dictionary asks for and then takes
the first ``EI`` followed by a byte <= 0x20, ``<``, ``/`` or the end.  Consequences:

* data after the last sample is searched, so a filter's own end marker proves the end only if no ``EI`` MuPDF would
  accept lies before it, or if the decoded length is exactly the W x H sample length (nothing is left over to search);
* a zlib stream shorter than the samples makes MuPDF read on past it (the rest of the page is lost), so the sample
  length must be known and reached;
* a dictionary MuPDF cannot read or load (no height, a depth of 32, a colour space it does not know, ``[1 R]``) makes it
  drop the image and run the payload as operators, whatever the filter says: every entry is checked first;
* ``/L`` is not read by MuPDF.  It can contradict a proof, never supply one.

A page can redefine a device colour space by name in its resources; bytes cannot show that.  Callers that have the
document check it with ``model.inline_image_resources``.
"""
from __future__ import annotations

import math
import re
import zlib
from collections.abc import Callable
from typing import NamedTuple

_WS = b"\x00\t\n\x0c\r "
_TOKEN = re.compile(
    rb"[\x00\t\n\x0c\r ]*(?:"
    rb"(/[^\x00\t\n\x0c\r ()<>\[\]{}/%]*)"  # 1 name
    rb"|([^\x00\t\n\x0c\r ()<>\[\]{}/%]+)"  # 2 word
    rb"|(<<|>>|\[|\])"  # 3 bracket
    rb"|(<[0-9A-Fa-f\x00\t\n\x0c\r ]*>)"  # 4 hex string
    rb"|(\((?:[^()\\]|\\.)*\)))",  # 5 string without nested parentheses
    re.DOTALL,
)
#: what MuPDF accepts as the end of the image once it has its samples
_CANDIDATE = re.compile(rb"EI(?=[\x00-\x20</]|\Z)")
_EI_HERE = re.compile(rb"[\x00\t\n\x0c\r ]*(EI)(?=[\x00\t\n\x0c\r ]|\Z)")
_LONG_KEY = {
    b"BPC": b"BitsPerComponent", b"CS": b"ColorSpace", b"D": b"Decode", b"DP": b"DecodeParms", b"F": b"Filter",
    b"H": b"Height", b"IM": b"ImageMask", b"I": b"Interpolate", b"L": b"Length", b"W": b"Width",
}
_KNOWN_KEYS = frozenset(_LONG_KEY.values()) | {b"Intent"}
_COMPONENTS = {
    b"/G": 1, b"/DeviceGray": 1, b"/RGB": 3, b"/DeviceRGB": 3, b"/CMYK": 4, b"/DeviceCMYK": 4,
}
_LONG_FILTER = {
    b"/A85": b"/ASCII85Decode", b"/AHx": b"/ASCIIHexDecode", b"/Fl": b"/FlateDecode", b"/RL": b"/RunLengthDecode",
    b"/DCT": b"/DCTDecode",
}
_DEPTHS = (1, 2, 4, 8, 16)
#: a word MuPDF reads as a value; ``R`` and every other keyword can make it give up on the whole dictionary
#: (``\d+(?:\.\d*)?`` not ``\d+\.?\d*``: the latter is quadratic on a long run of digits)
_WORD_VALUE = re.compile(rb"[+-]?(?:\d+(?:\.\d*)?|\.\d+)|true|false|null")
MAX_DICT_TOKENS = 4096
#: arrays and dictionaries inside one another; real images need two (``/DP [<<...>>]``)
MAX_NESTING = 3
#: MuPDF does not read a third layer to its end (``[/RL /RL /RL]`` around exact samples made it take an ``EI`` of the
#: payload); chains of one and two agreed with it on every random case
MAX_FILTERS = 2
#: decoded bytes one proof may produce; more is refused, not trusted
MAX_DECODED = 64 << 20
#: an ``EI`` this close to a filter's end may sit in a trailer the decoder had no reason to read
_TRAILER = 16
_A85_BODY = re.compile(rb"[!-uz\x00\t\n\x0c\r ]*")
_AHX_BODY = re.compile(rb"[0-9A-Fa-f\x00\t\n\x0c\r ]*")

Value = bytes | list  # a token, or the tokens of an array / dictionary


class InlineImage(NamedTuple):
    """Offsets in the stream: the ``ID`` word, the first payload byte, the ``EI`` word."""

    id_start: int
    data_start: int
    ei_start: int


class _Unproved(Exception):
    pass


class ProofWork:
    """What the proofs over one stream may cost together, in estimated nanoseconds; when it is gone, images are refused.

    A caller that reads on behind a refused image meets the next ``BI`` inside bytes the refused proof already walked,
    so without a common limit the time grows with the square of the length (18 s for 128 KB of ASCII85).  The estimates
    are constants and no clock is read: the same bytes give the same answer on every machine.  A proof that holds gets
    its walk back, because the caller steps over the bytes it walked; what it decoded stays spent.  A dictionary costs
    nothing here: it cannot reach past the next ``BI``.

    It also remembers where the next ``EI`` is, so payloads that overlap (many images that reach one end) search
    each byte of the stream once.  One object serves one stream."""

    __slots__ = ("_ei_at", "_ei_from", "decoded", "left")

    def __init__(self, length: int | None = None) -> None:
        self.left: float = math.inf if length is None else 10_000_000 + 130 * length
        self.decoded = 0
        self._ei_from = self._ei_at = -1  # no candidate starts in [_ei_from, _ei_at)

    def first_ei(self, data: bytes, start: int) -> int:
        """Where the first ``EI`` MuPDF would accept at or after ``start`` begins; the length when there is none."""
        if not self._ei_from <= start <= self._ei_at:
            found = _CANDIDATE.search(data, start)
            self._ei_from, self._ei_at = start, len(data) if found is None else found.start()
        return self._ei_at

    def spend(self, cost: int) -> None:
        self.left -= cost
        if self.left < 0:
            raise _Unproved


def inline_image_end(data: bytes, bi_end: int, work: ProofWork | None = None) -> InlineImage | None:
    """The image whose ``BI`` operator ends at ``bi_end``, or ``None`` when its end is not proved.

    ``work`` is shared by the calls over one stream; a caller that stops at the first refused image needs none."""
    work = work or ProofWork()
    before, decoded = work.left, work.decoded
    try:
        entries, id_start, start = _dictionary(data, bi_end)
        _check_entries(entries)
        work.spend(0)
        end = _payload_end(data, start, entries, work)
        length = entries.get(b"Length")
        if length is not None and start + _integer(length) != end:
            return None
    except _Unproved:
        return None
    after = _EI_HERE.match(data, end)
    if after is None:
        return None
    work.left = before - (work.decoded - decoded)
    return InlineImage(id_start, start, after.start(1))


# ------------------------------------------------------------------------------------------------ the dictionary


def _dictionary(data: bytes, pos: int) -> tuple[dict[bytes, Value], int, int]:
    entries: dict[bytes, Value] = {}
    key: bytes | None = None
    stack: list[list] = []
    closers: list[bytes] = []
    for _ in range(MAX_DICT_TOKENS):
        m = _TOKEN.match(data, pos)
        if m is None:
            raise _Unproved
        pos = m.end()
        token: Value = m.group(m.lastindex or 0)
        if m.lastindex == 2 and token == b"ID" and not stack:
            if key is not None or pos >= len(data) or data[pos] not in _WS:
                raise _Unproved
            # MuPDF drops CR LF as one separator
            return entries, m.start(2), pos + (2 if data[pos : pos + 2] == b"\r\n" else 1)
        if m.lastindex == 2 and _WORD_VALUE.fullmatch(m.group(2)) is None:
            raise _Unproved
        if m.lastindex == 3:
            if token in (b"[", b"<<"):
                if len(stack) == MAX_NESTING:
                    raise _Unproved
                stack.append([])
                closers.append(b"]" if token == b"[" else b">>")
                continue
            if not stack or closers.pop() != token:
                raise _Unproved
            is_array = token == b"]"
            token = stack.pop()
            if not is_array:
                token = [b"<<", *token]
        if stack:
            stack[-1].append(token)
        elif key is None:
            if m.lastindex != 1 or not isinstance(token, bytes):
                raise _Unproved
            key = _LONG_KEY.get(token[1:], token[1:])
            if key not in _KNOWN_KEYS or key in entries:  # MuPDF and other readers disagree on which duplicate wins
                raise _Unproved
        else:
            entries[key] = token
            key = None
    raise _Unproved


def _integer(value: Value | None) -> int:
    if not isinstance(value, bytes) or not value.isdigit() or len(value) > 9:
        raise _Unproved
    return int(value)


def _check_entries(entries: dict[bytes, Value]) -> None:
    """Refuse a dictionary MuPDF may reject: it would then run the payload as operators."""
    for value in entries.values():
        _check_value(value)
    width, height = _integer(entries.get(b"Width")), _integer(entries.get(b"Height"))
    if width < 1 or height < 1 or width * height > MAX_DECODED:
        raise _Unproved
    bits, space = entries.get(b"BitsPerComponent"), entries.get(b"ColorSpace")
    if bits is not None and _integer(bits) not in _DEPTHS:
        raise _Unproved
    if space is not None:
        _space_components(space)
    if entries.get(b"ImageMask") not in (None, b"true", b"false"):
        raise _Unproved


def _check_value(value: Value) -> None:
    """Well-formed arrays and dictionaries; ``_dictionary`` lets only names, strings and value words in."""
    if isinstance(value, bytes):
        return
    if value[:1] == [b"<<"]:
        keys = value[1::2]
        if len(value) % 2 == 0 or not all(isinstance(k, bytes) and k[:1] == b"/" for k in keys):
            raise _Unproved
        value = value[2::2]
    for item in value:
        _check_value(item)


def _space_components(space: Value) -> int:
    """Components a sample of a device space, or of an Indexed space over one; any other space is refused."""
    if isinstance(space, list):
        if len(space) != 4 or space[0] not in (b"/I", b"/Indexed") or not isinstance(space[1], bytes):
            raise _Unproved
        _space_components(space[1])
        _integer(space[2])
        if not isinstance(space[3], bytes) or space[3][:1] not in (b"(", b"<"):
            raise _Unproved
        return 1
    found = _COMPONENTS.get(space)
    if found is None:  # a name of the page's resources, or no space at all
        raise _Unproved
    return found


def _sample_layout(entries: dict[bytes, Value]) -> tuple[int, int]:
    """(bytes per row, rows) of the samples the dictionary (checked before) asks for."""
    width, height = _integer(entries.get(b"Width")), _integer(entries.get(b"Height"))
    mask = entries.get(b"ImageMask")
    space = entries.get(b"ColorSpace")
    bits = entries.get(b"BitsPerComponent")
    if mask == b"true":
        if space not in (None, b"/G", b"/DeviceGray") or bits not in (None, b"1"):  # one bit a sample either way
            raise _Unproved
        return (width + 7) // 8, height
    if space is None:
        raise _Unproved
    return (width * _space_components(space) * _integer(bits) + 7) // 8, height


# --------------------------------------------------------------------------------------------------- the payload


def _filters(entries: dict[bytes, Value]) -> list[bytes]:
    value = entries.get(b"Filter")
    if value is None:
        return []
    names = value if isinstance(value, list) else [value]
    if not names or len(names) > MAX_FILTERS:
        raise _Unproved
    out = []
    for name in names:
        long = _LONG_FILTER.get(name, name) if isinstance(name, bytes) else b""
        if long not in _ENDS:  # LZW, CCITT and the rest have no end these bytes can prove
            raise _Unproved
        out.append(long)
    return out


def _payload_end(data: bytes, start: int, entries: dict[bytes, Value], work: ProofWork) -> int:
    filters = _filters(entries)
    if not filters:
        row, rows = _sample_layout(entries)
        if row * rows > len(data) - start:
            raise _Unproved
        return start + row * rows
    if filters[0] == b"/FlateDecode":
        end, produced = _inflate(data, start, work)
        if len(filters) == 1 and produced < _filtered_length(entries, filters):
            raise _Unproved
    else:
        end = _ENDS[filters[0]](data, start, work)
    work.spend((end - start) // 8)
    first = work.first_ei(data, start)
    if first >= end:
        return end
    # an EI lies inside: the end holds only if MuPDF needs every decoded byte to fill the samples
    last = first
    for m in _CANDIDATE.finditer(data, first + 2, end + 3):
        work.spend(200)
        if m.start() < end:
            last = m.start()
    if last >= end - _TRAILER or _decoded_length(data[start:end], filters, work) != _filtered_length(entries, filters):
        raise _Unproved
    return end


def _ascii85_end(data: bytes, start: int, work: ProofWork) -> int:
    end = _A85_BODY.match(data, start).end()  # type: ignore[union-attr]  # the class matches the empty string
    work.spend(2 * (end - start))
    if data[end : end + 2] != b"~>":
        raise _Unproved
    return end + 2


def _asciihex_end(data: bytes, start: int, work: ProofWork) -> int:
    end = _AHX_BODY.match(data, start).end()  # type: ignore[union-attr]
    work.spend(2 * (end - start))
    if data[end : end + 1] != b">":
        raise _Unproved
    return end + 1


def _run_length_end(data: bytes, start: int, work: ProofWork) -> int:
    i, n = start, len(data)
    while i < n:
        work.spend(150)
        c = data[i]
        if c == 128:
            return i + 1
        i += c + 2 if c < 128 else 2
    raise _Unproved


def _inflate(data: bytes, start: int, work: ProofWork) -> tuple[int, int]:
    """(end of the zlib stream, decoded length); its checksum is verified by zlib."""
    z = zlib.decompressobj()
    pos, step, total = start, 512, 0
    pending = b""
    try:
        while not z.eof:
            if not pending:
                if pos >= len(data):
                    raise _Unproved
                pending = data[pos : pos + step]
                pos += len(pending)
                step = min(step * 4, 1 << 16)
            produced = len(z.decompress(pending, 1 << 20))
            work.spend(2 * len(pending) + produced)
            work.decoded += produced
            total += produced
            pending = z.unconsumed_tail
            if total > MAX_DECODED:
                raise _Unproved
    except zlib.error:
        raise _Unproved from None
    return pos - len(z.unused_data), total


def _flate_end(data: bytes, start: int, work: ProofWork) -> int:
    return _inflate(data, start, work)[0]


def _jpeg_end(data: bytes, start: int, work: ProofWork) -> int:
    n = len(data)
    if data[start : start + 2] != b"\xff\xd8":
        raise _Unproved
    i = start + 2
    while i + 1 < n:
        if data[i] != 0xFF:
            break
        while i + 1 < n and data[i + 1] == 0xFF:
            work.spend(100)
            i += 1
        work.spend(300)
        marker = data[i + 1] if i + 1 < n else 0
        i += 2
        if marker == 0xD9:
            return i
        if marker == 0x01 or 0xD0 <= marker <= 0xD7:
            continue
        if marker == 0 or i + 1 >= n:
            break
        size = data[i] << 8 | data[i + 1]
        if size < 2:
            break
        i += size
        if marker == 0xDA:  # entropy-coded data runs to the next marker that is no stuffing and no restart
            while True:
                found = data.find(b"\xff", i)
                work.spend(200 + ((n if found < 0 else found) - i) // 8)
                i = found
                if i < 0 or i + 1 >= n:
                    raise _Unproved
                if data[i + 1] == 0 or 0xD0 <= data[i + 1] <= 0xD7:
                    i += 2
                    continue
                break
    raise _Unproved


_ENDS: dict[bytes, Callable[[bytes, int, ProofWork], int]] = {
    b"/ASCII85Decode": _ascii85_end,
    b"/ASCIIHexDecode": _asciihex_end,
    b"/FlateDecode": _flate_end,
    b"/RunLengthDecode": _run_length_end,
    b"/DCTDecode": _jpeg_end,
}


# ----------------------------------------------------------------------- exact decoded length (an EI lies inside)


def _filtered_length(entries: dict[bytes, Value], filters: list[bytes]) -> int:
    """What the last filter must produce: the samples, plus one tag byte a row under a PNG predictor."""
    row, rows = _sample_layout(entries)
    parms = entries.get(b"DecodeParms")
    if parms is None or parms == b"null":
        return row * rows
    if len(filters) != 1 or filters[0] != b"/FlateDecode" or not isinstance(parms, list) or parms[:1] != [b"<<"]:
        raise _Unproved
    pairs = parms[1:]
    if len(pairs) % 2 or len(set(map(repr, pairs[::2]))) != len(pairs) // 2:
        raise _Unproved
    table = {repr(k): v for k, v in zip(pairs[::2], pairs[1::2], strict=True)}

    def number(name: bytes, default: int) -> int:
        value = table.pop(repr(name), None)
        return default if value is None else _integer(value)

    predictor = number(b"/Predictor", 1)
    colors, bits, columns = number(b"/Colors", 1), number(b"/BitsPerComponent", 8), number(b"/Columns", 1)
    if table:
        raise _Unproved
    if predictor == 1:
        return row * rows
    if not 10 <= predictor <= 15 or (colors * bits * columns + 7) // 8 != row:
        raise _Unproved
    return (row + 1) * rows


def _decoded_length(payload: bytes, filters: list[bytes], work: ProofWork) -> int:
    """Length after every filter; each must use up exactly what the one before it produced."""
    for i, name in enumerate(filters):
        last = i == len(filters) - 1
        if name == b"/FlateDecode":
            end, length = _inflate(payload, 0, work)
            if end != len(payload) or not last:
                raise _Unproved
            return length
        if name == b"/ASCII85Decode":
            work.spend(100 * len(payload))
            payload = _ascii85(payload[:-2])
        elif name == b"/RunLengthDecode":
            payload = _run_length(payload, work)
        else:  # ASCIIHex text holds no EI; a JPEG may carry unread segments
            raise _Unproved
        if last:
            return len(payload)
        if _ENDS[filters[i + 1]](payload, 0, work) != len(payload):
            raise _Unproved
    raise _Unproved


def _ascii85(body: bytes) -> bytes:
    import base64

    try:
        return base64.a85decode(body, ignorechars=_WS)
    except ValueError:
        raise _Unproved from None


def _run_length(body: bytes, work: ProofWork) -> bytes:
    out = bytearray()
    i = 0
    while body[i] != 128:
        work.spend(300)
        c = body[i]
        if c < 128:
            out += body[i + 1 : i + 2 + c]
            i += c + 2
        else:
            out += body[i + 1 : i + 2] * (257 - c)
            i += 2
        if len(out) > MAX_DECODED:
            raise _Unproved
    return bytes(out)
