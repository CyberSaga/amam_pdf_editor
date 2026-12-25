"""Are two embedded TrueType programs subsets of one face?  (Qt-free, read-only.)

Producers cut one face into several subsets: Word writes a simple font for
WinAnsi characters and a Type0 font for the rest, Acrobat one copy per use.  A
character one subset lacks may be painted from another, and it is the same
letter form only when both were cut from the same face.  The name proves
nothing by itself; the programs must agree:

* the same units per em and hinting (``cvt``, ``fpgm``, ``prep``, the limits
  in ``maxp``), and for two subsets the same glyph count;
* every glyph both hold has the same bytes and the same metrics;
* at least :data:`MIN_SHARED` such glyphs belong to the script of the
  character that is asked for: a face can be redrawn one script at a time.

Two fonts that embed the very same program (Type 1 and CFF included) need no
further proof.  Anything unreadable or renumbered is "not proven".
"""
from __future__ import annotations

import hashlib
import re
import struct
from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass

import fitz

from model.paragraph_grouping import is_cjk
from model.text_commit import sfnt
from model.text_commit.cid_fonts import (
    CidCapabilityFailure,
    GlyphProgram,
    parse_truetype_glyph_program,
    read_embedded_font_program,
)
from model.text_commit.fonts import FontCapability

MIN_SHARED = 20
_SUBSET_TAG = re.compile(r"^/?(?:[A-Z]{6}\+)?")
_HINTING = (b"cvt ", b"fpgm", b"prep")
_DOCUMENT_ERRORS = (RuntimeError, ValueError, fitz.mupdf.FzErrorBase)


@dataclass(frozen=True)
class FaceProgram:
    """One embedded program, as far as the comparison needs it."""

    name: str
    data: bytes
    glyphs: GlyphProgram | None  # None = not TrueType: only the bytes compare
    hinting: bytes | None = None  # digest; None = the face carries no hinting

    def outline(self, gid: int) -> bytes:
        """The glyph's own bytes; empty = no outline here, or none provable."""
        length = self.glyphs.glyph_data_length(gid) if self.glyphs else None
        if not length or self.glyphs is None:
            return b""
        start = self.glyphs.glyf_offset + self.glyphs.loca[gid]
        return self.data[start : start + length]

    @property
    def line_height(self) -> float | None:
        """Ascender - descender + line gap (``hhea``), in em."""
        if self.glyphs is None or self.glyphs.units_per_em <= 0:
            return None
        slot = sfnt.read_directory(self.data).slot(b"hhea")
        if slot is None:
            return None
        up, down, gap = struct.unpack_from(">hhh", self.data, slot.offset + 4)
        height = (up - down + gap) / self.glyphs.units_per_em
        return height if 0.5 <= height <= 4.0 else None

    def metrics(self, gid: int) -> tuple[int, int] | None:
        """``(advance, left side bearing)`` from ``hmtx``."""
        if self.glyphs is None:
            return None
        count, base = self.glyphs.number_of_h_metrics, self.glyphs.hmtx_offset
        if base is None or count <= 0:
            return None
        long_end = 4 * count
        side = 4 * gid + 2 if gid < count else long_end + 2 * (gid - count)
        if side + 2 > self.glyphs.hmtx_length:
            return None
        (advance,) = struct.unpack_from(">H", self.data, base + 4 * min(gid, count - 1))
        (bearing,) = struct.unpack_from(">h", self.data, base + side)
        return advance, bearing


def face_name(basefont: str) -> str:
    """The base font name without a subset tag."""
    return _SUBSET_TAG.sub("", basefont, count=1)


def read_face(doc: fitz.Document, capability: FontCapability) -> FaceProgram | None:
    """The program behind ``capability``, or ``None`` when it proves nothing."""
    if capability.font_xref <= 0:
        return None
    try:
        if capability.subtype == "Type0":
            found = read_embedded_font_program(doc, capability.font_xref)
            if isinstance(found, CidCapabilityFailure) or not found:
                return None
            data = bytes(found)
        else:
            programs = [
                (key, int(value.split()[0]))
                for key in ("FontFile", "FontFile2", "FontFile3")
                for kind, value in [doc.xref_get_key(capability.font_xref, f"FontDescriptor/{key}")]
                if kind == "xref"
            ]
            if len(programs) != 1:
                return None
            key, xref = programs[0]
            data = bytes(doc.xref_stream(xref) or b"")
            if key != "FontFile2":
                name = face_name(capability.basefont)
                return FaceProgram(name=name, data=data, glyphs=None) if data else None
        glyphs = parse_truetype_glyph_program(data)
        if glyphs is None:
            return None
        hinting = hinting_digest(data)
    except _DOCUMENT_ERRORS:
        return None
    return FaceProgram(
        name=face_name(capability.basefont), data=data, glyphs=glyphs, hinting=hinting
    )


def hinting_digest(data: bytes) -> bytes | None:
    """One digest over the hinting programs; ``None`` when there are none."""
    directory = sfnt.read_directory(data)
    tables = []
    for tag in _HINTING:
        slot = directory.slot(tag)
        tables.append(slot.copy(data) if slot is not None else b"")
    limits = directory.slot(b"maxp")
    if limits is not None and any(tables):
        tables.append(limits.copy(data)[14:26])  # maxZones … maxStackElements
    digest = hashlib.sha256()
    for table in tables:
        digest.update(len(table).to_bytes(4, "big"))
        digest.update(table)
    return digest.digest() if any(tables) else None


def same_face(a: FaceProgram, b: FaceProgram, chars: Mapping[int, str]) -> Proof | None:
    """Were two subsets cut from one face?  ``None`` = not proven.

    ``chars`` names the glyphs whose character is known.
    """
    if not a.name or a.name != b.name:
        return None
    if a.data == b.data:
        return Proof(None)
    if a.glyphs is None or b.glyphs is None or a.glyphs.num_glyphs != b.glyphs.num_glyphs:
        return None
    return _proof(shared_glyphs(a, b), chars)


def cut_from(subset: FaceProgram, face: FaceProgram, chars: Mapping[int, str]) -> Proof | None:
    """Was ``subset`` cut from the whole ``face``?  Then every glyph it holds
    is there, unchanged; a later version may have added more."""
    if not holds(subset, face):
        return None
    return _proof(shared_glyphs(subset, face), chars)


def holds(face_part: FaceProgram, face: FaceProgram) -> bool:
    """Is every glyph of ``face_part`` in ``face``, unchanged?"""
    if not face_part.name or face_part.name != face.name:
        return False
    if face_part.glyphs is None or face.glyphs is None:
        return False
    if face_part.glyphs.num_glyphs > face.glyphs.num_glyphs:
        return False
    drawn = {g for g in range(face_part.glyphs.num_glyphs) if face_part.outline(g)}
    return bool(drawn) and shared_glyphs(face_part, face) == drawn


def script_of(char: str) -> str:
    """Which part of a face speaks for ``char`` (coarse: a Unicode block)."""
    if is_cjk(char):
        return "cjk"
    return "latin" if ord(char) < 0x0250 else f"{ord(char) >> 8:04x}"


@dataclass(frozen=True)
class Proof:
    """One face; ``scripts`` it is proven for, ``None`` = the same program."""

    scripts: frozenset[str] | None

    def covers(self, char: str) -> bool:
        return self.scripts is None or script_of(char) in self.scripts


def _proof(shared: frozenset[int] | None, chars: Mapping[int, str]) -> Proof | None:
    count = Counter(script_of(chars[gid]) for gid in shared or () if gid in chars)
    scripts = frozenset(script for script, n in count.items() if n >= MIN_SHARED)
    return Proof(scripts) if scripts else None


def _alike(a: bytes, b: bytes) -> bool:
    """Same bytes; writers align glyphs with up to three zero bytes."""
    if len(a) > len(b):
        a, b = b, a
    return len(b) - len(a) <= 3 and a + b"\0" * (len(b) - len(a)) == b


def shared_glyphs(a: FaceProgram, b: FaceProgram) -> frozenset[int] | None:
    """The glyphs both hold, all alike; ``None`` when anything speaks against
    one face (another em, other hinting, one glyph that differs)."""
    if a.glyphs is None or b.glyphs is None or a.hinting != b.hinting:
        return None
    if a.glyphs.units_per_em != b.glyphs.units_per_em:
        return None
    shared = set()
    for gid in range(min(a.glyphs.num_glyphs, b.glyphs.num_glyphs)):
        outline = a.outline(gid)
        if not outline:
            continue
        other = b.outline(gid)
        if not other:
            continue
        if not _alike(outline, other) or a.metrics(gid) is None or a.metrics(gid) != b.metrics(gid):
            return None
        shared.add(gid)
    return frozenset(shared)
