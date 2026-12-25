"""The installed face an embedded subset was cut from.  (Qt-free, read-only.)

A subset holds only the glyphs its document needed.  When the very same face is
installed (:func:`~model.text_commit.same_face.cut_from` proves it glyph by
glyph; a matching name only picks the candidates), the character a user types
is taken from there.  No likeness, no replacement font: not proven = no face.

TrueType outlines only, and only faces whose ``fsType`` lets a document that
can be edited carry them.
"""
from __future__ import annotations

import hashlib
import logging
import os
import struct
import sys
import threading
from array import array
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field, replace
from pathlib import Path

from model.text_commit import sfnt
from model.text_commit.cid_fonts import parse_truetype_glyph_program
from model.text_commit.same_face import FaceProgram, Proof, cut_from, hinting_digest

logger = logging.getLogger(__name__)

_SUFFIXES = {".ttf", ".ttc", ".otf"}
_NAME_IDS = {1, 4, 6}
#: What a subset needs to draw; everything else stays behind.
_DRAWING = (b"cvt ", b"fpgm", b"glyf", b"head", b"hhea", b"hmtx", b"loca", b"maxp", b"prep")
_KEPT = (*_DRAWING, b"OS/2", b"cmap")
_INSTALLABLE, _EDITABLE, _NO_SUBSETTING = 0x0000, 0x0008, 0x0100
_CACHED_FACES = 4


@dataclass(frozen=True)
class SystemFace:
    """One installed face, as a stand-alone program."""

    program: FaceProgram
    digest: str
    ascent: int
    descent: int
    box: tuple[int, int, int, int]
    proof: Proof | None  # what the document's subset proves; None = asked of no one yet
    _cmap: dict[int, int] = field(repr=False)

    def speaks_for(self, char: str) -> bool:
        return self.proof is not None and self.proof.covers(char)

    def gid(self, char: str) -> int | None:
        """The glyph that draws ``char``; ``None`` when the face has none."""
        found = self._cmap.get(ord(char))
        return found if found and self.program.outline(found) else None

    def width(self, gid: int) -> float:
        """Advance in 1/1000 em."""
        metrics, glyphs = self.program.metrics(gid), self.program.glyphs
        if metrics is None or glyphs is None:
            return 0.0
        return metrics[0] * 1000.0 / glyphs.units_per_em

    def subset(self, gids: Iterable[int]) -> bytes:
        """``.notdef`` and ``gids`` under their own numbers; same bytes, hinting
        included.  The same input always gives the same output."""
        glyphs = self.program.glyphs
        assert glyphs is not None
        data = self.program.data
        wanted = self._with_components({0, *gids})
        glyf, loca = bytearray(), [0]
        for gid in range(glyphs.num_glyphs):
            if gid in wanted:
                outline = self.program.outline(gid)
                glyf += outline + b"\0" * (-len(outline) % 4)
            loca.append(len(glyf))
        directory = sfnt.read_directory(data)
        tables: dict[bytes, bytes] = {}
        for tag in _DRAWING:
            slot = directory.slot(tag)
            if slot is not None:
                tables[tag] = slot.copy(data)
        tables[b"glyf"] = bytes(glyf) or b"\0\0\0\0"
        tables[b"loca"] = struct.pack(f">{len(loca)}I", *loca)
        head = bytearray(tables[b"head"])
        struct.pack_into(">h", head, 50, 1)  # indexToLocFormat: long offsets
        tables[b"head"] = bytes(head)
        return _program(tables)

    def _with_components(self, gids: set[int]) -> set[int]:
        done: set[int] = set()
        todo = list(gids)
        while todo:
            gid = todo.pop()
            if gid in done:
                continue
            done.add(gid)
            todo.extend(_components(self.program.outline(gid)))
        return done


def _components(outline: bytes) -> Iterator[int]:
    if len(outline) < 12 or struct.unpack_from(">h", outline)[0] >= 0:
        return
    at = 10
    while at + 4 <= len(outline):
        flags, gid = struct.unpack_from(">HH", outline, at)
        yield gid
        at += 4 + (4 if flags & 0x0001 else 2)
        at += 2 if flags & 0x0008 else 4 if flags & 0x0040 else 8 if flags & 0x0080 else 0
        if not flags & 0x0020:
            return


def _checksum(data: bytes) -> int:
    words = array("I", data + b"\0" * (-len(data) % 4))
    if sys.byteorder == "little":
        words.byteswap()
    return sum(words) & 0xFFFFFFFF


def _program(tables: dict[bytes, bytes]) -> bytes:
    """A TrueType file of ``tables`` with correct checksums."""
    head = bytearray(tables[b"head"])
    struct.pack_into(">I", head, 8, 0)
    tables = {**tables, b"head": bytes(head)}
    count = len(tables)
    power = count.bit_length() - 1
    out = bytearray(struct.pack(
        ">IHHHH", 0x00010000, count, 16 << power, power, 16 * (count - (1 << power))
    ))
    at = 12 + 16 * count
    body = bytearray()
    head_at = 0
    # Header, directory and every padded table are whole words, so the sum over
    # the file is the sum of theirs.
    total = 0
    for tag in sorted(tables):
        data = tables[tag]
        if tag == b"head":
            head_at = at + len(body)
        checksum = _checksum(data)
        total += checksum
        out += tag + struct.pack(">III", checksum, at + len(body), len(data))
        body += data + b"\0" * (-len(data) % 4)
    total += _checksum(bytes(out))
    out += body
    struct.pack_into(">I", out, head_at + 8, (0xB1B0AFBA - total) & 0xFFFFFFFF)
    return bytes(out)


# =================================================================== discovery


def font_directories() -> list[Path]:
    """Where this system keeps fonts, for all users and for this one."""
    if sys.platform == "win32":
        roots = [os.environ.get("SystemRoot"), os.environ.get("LOCALAPPDATA")]
        tails = ["Fonts", "Microsoft/Windows/Fonts"]
        return [Path(root) / tail for root, tail in zip(roots, tails) if root]
    if sys.platform == "darwin":
        places = ["/System/Library/Fonts", "/Library/Fonts", "~/Library/Fonts"]
    else:
        places = ["/usr/share/fonts", "/usr/local/share/fonts", "~/.local/share/fonts", "~/.fonts"]
    return [Path(place).expanduser() for place in places]


def _key(name: str) -> str:
    return "".join(name.split()).casefold()


@dataclass(frozen=True)
class _Entry:
    path: Path
    offset: int  # of the table directory: a collection holds several


def _directory(handle: object, offset: int) -> dict[bytes, tuple[int, int]]:
    read, seek = handle.read, handle.seek  # type: ignore[attr-defined]
    seek(offset + 4)
    (count,) = struct.unpack(">H", read(2))
    seek(offset + 12)
    raw = read(16 * count)
    return {
        raw[i : i + 4]: struct.unpack(">II", raw[i + 8 : i + 16])
        for i in range(0, len(raw) - 15, 16)
    }


def _names(table: bytes) -> Iterator[str]:
    _format, count, strings = struct.unpack_from(">HHH", table)
    for i in range(count):
        platform, _enc, _lang, name, length, offset = struct.unpack_from(">6H", table, 6 + 12 * i)
        if name in _NAME_IDS:
            raw = table[strings + offset : strings + offset + length]
            yield raw.decode("latin-1" if platform == 1 else "utf-16-be", "ignore")


def _scan(directories: Iterable[Path]) -> dict[str, list[_Entry]]:
    found: dict[str, list[_Entry]] = {}
    for directory in directories:
        try:
            paths = sorted(p for p in directory.rglob("*") if p.suffix.lower() in _SUFFIXES)
        except OSError:
            continue
        for path in paths:
            try:
                with path.open("rb") as handle:
                    start = handle.read(12)
                    offsets = [0]
                    if start[:4] == b"ttcf":
                        (members,) = struct.unpack(">I", start[8:12])
                        offsets = list(struct.unpack(f">{members}I", handle.read(4 * members)))
                    for offset in offsets:
                        tables = _directory(handle, offset)
                        if b"glyf" not in tables or b"name" not in tables:
                            continue
                        at, length = tables[b"name"]
                        handle.seek(at)
                        for name in {_key(n) for n in _names(handle.read(length))}:
                            found.setdefault(name, []).append(_Entry(path, offset))
            except (OSError, struct.error, ValueError):
                logger.debug("font file not readable: %s", path.suffix)
    return found


def _read_cmap(table: bytes) -> dict[int, int]:
    """Unicode -> glyph from the widest subtable this understands (4, 12)."""
    (count,) = struct.unpack_from(">H", table, 2)
    best: tuple[int, int] | None = None
    for i in range(count):
        platform, encoding, offset = struct.unpack_from(">HHI", table, 4 + 8 * i)
        (kind,) = struct.unpack_from(">H", table, offset)
        if (platform == 0 or (platform, encoding) in {(3, 1), (3, 10)}) and kind in (4, 12):
            best = max(best or (0, 0), (kind, offset))
    if best is None:
        return {}
    kind, base = best
    out: dict[int, int] = {}
    if kind == 12:
        (groups,) = struct.unpack_from(">I", table, base + 12)
        for i in range(groups):
            first, last, gid = struct.unpack_from(">III", table, base + 16 + 12 * i)
            out.update(zip(range(first, last + 1), range(gid, gid + last - first + 1)))
        return out
    (twice,) = struct.unpack_from(">H", table, base + 6)
    n = twice // 2
    ends = struct.unpack_from(f">{n}H", table, base + 14)
    starts = struct.unpack_from(f">{n}H", table, base + 16 + twice)
    deltas = struct.unpack_from(f">{n}H", table, base + 16 + 2 * twice)
    ranges_at = base + 16 + 3 * twice
    ranges = struct.unpack_from(f">{n}H", table, ranges_at)
    for i in range(n):
        for code in range(starts[i], min(ends[i], 0xFFFE) + 1):
            if ranges[i] == 0:
                gid = (code + deltas[i]) & 0xFFFF
            else:
                at = ranges_at + 2 * i + ranges[i] + 2 * (code - starts[i])
                if at + 2 > len(table):
                    continue
                (gid,) = struct.unpack_from(">H", table, at)
                gid = (gid + deltas[i]) & 0xFFFF if gid else 0
            if gid:
                out[code] = gid
    return out


def _load(entry: _Entry, name: str) -> SystemFace | None:
    """The face at ``entry`` under the name the document gave it."""
    try:
        with entry.path.open("rb") as handle:
            directory = _directory(handle, entry.offset)
            tables = {}
            for tag in _KEPT:
                if tag in directory:
                    handle.seek(directory[tag][0])
                    tables[tag] = handle.read(directory[tag][1])
        (fs_type,) = struct.unpack_from(">H", tables[b"OS/2"], 8)
        if fs_type & 0x000F not in (_INSTALLABLE, _EDITABLE) or fs_type & _NO_SUBSETTING:
            return None
        cmap = _read_cmap(tables.pop(b"cmap"))
        del tables[b"OS/2"]
        data = _program(tables)
        glyphs = parse_truetype_glyph_program(data)
        if glyphs is None:
            return None
        em = 1000.0 / glyphs.units_per_em
        up, down = struct.unpack_from(">hh", tables[b"hhea"], 4)
        box = struct.unpack_from(">4h", tables[b"head"], 36)
        return SystemFace(
            program=FaceProgram(name=name, data=data, glyphs=glyphs, hinting=hinting_digest(data)),
            digest=hashlib.sha256(data).hexdigest(),
            ascent=round(up * em),
            descent=round(down * em),
            box=(round(box[0] * em), round(box[1] * em), round(box[2] * em), round(box[3] * em)),
            proof=None,
            _cmap=cmap,
        )
    except (OSError, struct.error, KeyError, ValueError, ZeroDivisionError):
        logger.debug("installed face not usable: %s", entry.path.suffix)
        return None


_lock = threading.Lock()
_index: tuple[tuple[Path, ...], dict[str, list[_Entry]]] | None = None
_proven: dict[tuple[str, bytes], SystemFace | None] = {}


def installed_face(program: FaceProgram) -> SystemFace | None:
    """The installed face ``program`` is a subset of, or ``None``.

    Searched once per embedded program; the preview worker and the commit ask
    from different threads and must get the same answer.
    """
    global _index
    if program.glyphs is None or not program.name:
        return None
    with _lock:
        places = tuple(font_directories())
        if _index is None or _index[0] != places:
            _index = (places, _scan(places))
            _proven.clear()
        key = (program.name, hashlib.sha256(program.data).digest())
        if key not in _proven:
            while len(_proven) >= _CACHED_FACES:
                _proven.pop(next(iter(_proven)))
            _proven[key] = _prove(program, _index[1].get(_key(program.name), ()))
        return _proven[key]


def _prove(program: FaceProgram, entries: Iterable[_Entry]) -> SystemFace | None:
    for entry in entries:
        face = _load(entry, program.name)
        if face is None:
            continue
        proof = cut_from(program, face.program, {gid: chr(c) for c, gid in face._cmap.items()})
        if proof is not None:
            return replace(face, proof=proof)
    return None
