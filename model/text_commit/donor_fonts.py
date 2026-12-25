"""Glyphs a document lacks, from the installed face it was set in.  (Qt-free.)

The new font is a fresh object beside the ones the page has: a Type0 font of
exactly the typed characters, their glyph numbers and hinting unchanged.  No
existing font, and no other page, is touched.

Undo takes the page's font key out again; redo puts it back.  Between the two
the file may have been saved, renumbered or stripped of unused objects, so
neither trusts an object number or saved object text: the font is recognised
by its content, and the page has to end up exactly as recorded.
"""
from __future__ import annotations

import hashlib
import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

import fitz

from model.text_commit.cid_fonts import PdfRef
from model.text_commit.fonts import FontCapability
from model.text_commit.inspect import (
    _ContentWalker,
    renumber_invariant_page_fingerprint,
    xref_object_exact,
)
from model.text_commit.patch import StalePlanError
from model.text_commit.same_face import FaceProgram, face_name, holds, read_face
from model.text_commit.system_faces import SystemFace, installed_face
from utils.pdf_object_source import note_written_text, xref_set_key_exact

logger = logging.getLogger(__name__)

_UNREADABLE = (RuntimeError, ValueError, KeyError, IndexError, fitz.mupdf.FzErrorBase)
_MAX_PARENTS = 64


@dataclass(frozen=True)
class DonorFont:
    """Plain data of one font to embed; no object number in it."""

    name: str  # resource name on the page
    base: str  # the face, as the document names it
    face_digest: str
    glyphs: tuple[tuple[str, int, float], ...]  # (character, glyph, width / 1000 em)
    program: bytes
    ascent: int
    descent: int
    box: tuple[int, int, int, int]
    flags: int
    slant: int

    @property
    def identity(self) -> str:
        return f"{self.name}:{self.face_digest}:{','.join(str(g) for _c, g, _w in self.glyphs)}"


@dataclass(frozen=True)
class DonorRecord:
    """What undo and redo need to know about the fonts a commit added."""

    fonts: tuple[DonorFont, ...]
    digests: tuple[str, ...]
    xrefs: tuple[int, ...]  # where they were; only a hint
    page_before: str
    page_after: str
    absent: str  # the page without them, the edited stream left out

    @property
    def byte_size(self) -> int:
        return (
            sum(len(font.program) for font in self.fonts)
            + len(self.page_before) + len(self.page_after)
        )


# =================================================================== choosing


def supply(
    doc: fitz.Document,
    capabilities: Mapping[str, FontCapability],
    missing: Sequence[tuple[str, str]],
) -> tuple[tuple[DonorFont, ...], dict[str, str]] | None:
    """``(fonts, {page font: new font})`` for ``(page font, character)`` pairs,
    or ``None`` when one of the characters has no proven source."""
    faces: dict[str, SystemFace] = {}
    wanted: dict[str, dict[str, int]] = {}
    of: dict[str, tuple[str, FontCapability]] = {}
    for font, char in missing:
        if font not in of:
            capability = capabilities.get(font)
            program = read_face(doc, capability) if capability is not None else None
            if capability is None or program is None:
                return None
            face = _installed(doc, capabilities, program)
            if face is None:
                return None
            faces[face.digest] = face
            of[font] = (face.digest, capability)
        digest = of[font][0]
        gid = faces[digest].gid(char)
        if gid is None or not faces[digest].speaks_for(char):
            return None
        wanted.setdefault(digest, {})[char] = gid
    fonts, names = [], {}
    free = (n for n in range(10_000) if f"FD{n}" not in capabilities)
    for digest in sorted(wanted):
        face, name = faces[digest], f"FD{next(free)}"
        capability = next(c for d, c in of.values() if d == digest)
        fonts.append(DonorFont(
            name=name,
            base=face_name(capability.basefont),
            face_digest=digest,
            glyphs=tuple(
                (char, gid, face.width(gid)) for char, gid in sorted(wanted[digest].items())
            ),
            program=face.subset(wanted[digest].values()),
            ascent=face.ascent, descent=face.descent, box=face.box,
            flags=_descriptor_number(doc, capability, "Flags", 4),
            slant=_descriptor_number(doc, capability, "ItalicAngle", 0),
        ))
        names.update({font: name for font, (d, _c) in of.items() if d == digest})
    return tuple(fonts), names


def _installed(
    doc: fitz.Document, capabilities: Mapping[str, FontCapability], program: FaceProgram
) -> SystemFace | None:
    """Asked for the largest subset of that name on the page first: a small
    one may hold too few glyphs to prove anything."""
    found = installed_face(program)
    if found is not None:
        return found
    for _name, capability in sorted(capabilities.items()):
        if face_name(capability.basefont) == program.name:
            other = read_face(doc, capability)
            if other is not None and other.data != program.data:
                found = installed_face(other)
                if found is not None and holds(program, found.program):
                    return found
    return None


def _descriptor_number(
    doc: fitz.Document, capability: FontCapability, key: str, default: int
) -> int:
    path = "DescendantFonts" if capability.subtype == "Type0" else ""
    try:
        owner = capability.font_xref
        if path:
            kind, value = doc.xref_get_key(owner, path)
            if kind == "xref":
                value = xref_object_exact(doc, int(value.split()[0]))
            owner = int(value.strip("[] \n").split()[0])
        kind, value = doc.xref_get_key(owner, f"FontDescriptor/{key}")
        return round(float(value)) if kind in {"int", "float", "real"} else default
    except _UNREADABLE:
        return default


# ================================================================== embedding


def _pdf_name(text: str) -> str:
    return "".join(
        chr(b) if 0x21 <= b <= 0x7E and chr(b) not in "#%()/<>[]{}" else f"#{b:02X}"
        for b in text.encode("utf-8", "surrogateescape")
    )


def _number(value: float) -> str:
    return f"{value:.4f}".rstrip("0").rstrip(".")


def _to_unicode(glyphs: Sequence[tuple[str, int, float]]) -> bytes:
    lines = [
        "/CIDInit /ProcSet findresource begin", "12 dict begin", "begincmap",
        "/CIDSystemInfo <</Registry (Adobe) /Ordering (UCS) /Supplement 0>> def",
        "/CMapName /Adobe-Identity-UCS def", "/CMapType 2 def",
        "1 begincodespacerange", "<0000> <FFFF>", "endcodespacerange",
    ]
    for at in range(0, len(glyphs), 100):
        part = glyphs[at : at + 100]
        lines.append(f"{len(part)} beginbfchar")
        lines += [
            f"<{gid:04X}> <{char.encode('utf-16-be').hex().upper()}>" for char, gid, _w in part
        ]
        lines.append("endbfchar")
    lines += ["endcmap", "CMapName currentdict /CMap defineresource pop", "end", "end"]
    return "\n".join(lines).encode("ascii")


def embed(doc: fitz.Document, font: DonorFont) -> int:
    """Add the font's objects; the Type0 font's number."""

    def stream(data: bytes, entries: str = "") -> int:
        xref = int(doc.get_new_xref())
        doc.update_object(xref, f"<<{entries}>>")
        doc.update_stream(xref, data, new=True, compress=True)
        return xref

    def plain(text: str) -> int:
        xref = int(doc.get_new_xref())
        doc.update_object(xref, text)
        return xref

    seed = hashlib.sha256(font.identity.encode()).digest()
    name = "".join(chr(65 + b % 26) for b in seed[:6]) + "+" + _pdf_name(font.base)
    program = stream(font.program, f"/Length1 {len(font.program)}")
    descriptor = plain(
        f"<</Type/FontDescriptor/FontName/{name}/Flags {font.flags}"
        f"/FontBBox[{' '.join(str(v) for v in font.box)}]/ItalicAngle {font.slant}"
        f"/Ascent {font.ascent}/Descent {font.descent}/CapHeight {font.ascent}/StemV 80"
        f"/FontFile2 {program} 0 R>>"
    )
    widths = "".join(
        f"{gid}[{_number(width)}]" for _c, gid, width in sorted(font.glyphs, key=lambda g: g[1])
    )
    descendant = plain(
        f"<</Type/Font/Subtype/CIDFontType2/BaseFont/{name}"
        "/CIDSystemInfo<</Registry(Adobe)/Ordering(Identity)/Supplement 0>>"
        f"/FontDescriptor {descriptor} 0 R/CIDToGIDMap/Identity/DW 1000/W[{widths}]>>"
    )
    unicode_map = stream(_to_unicode(font.glyphs))
    return plain(
        f"<</Type/Font/Subtype/Type0/BaseFont/{name}/Encoding/Identity-H"
        f"/DescendantFonts[{descendant} 0 R]/ToUnicode {unicode_map} 0 R>>"
    )


def content_digest(doc: fitz.Document, xref: int) -> str | None:
    """What the font at ``xref`` is, whatever its objects are numbered."""
    try:
        text = _ContentWalker(doc).value(PdfRef(xref))
    except _UNREADABLE:
        return None
    return hashlib.sha256(text.encode("utf-8", "surrogatepass")).hexdigest()


# ============================================================ the page's table


def page_text(doc: fitz.Document, page: fitz.Page) -> str:
    return str(xref_object_exact(doc, page.xref))


def settle(page: fitz.Page) -> None:
    """Draw a corner of a page that carries notes; every write here ends so.

    After a write MuPDF reports the raw ``/Rect`` of a note without an
    appearance until the page is drawn, then the box of its icon.  The page
    fingerprint holds that box; undo, redo and the next preview compare it.
    """
    try:
        if page.first_annot is not None:
            page.get_pixmap(clip=fitz.Rect(0, 0, 1, 1))
    except (RuntimeError, ValueError, fitz.mupdf.FzErrorBase) as exc:
        logger.debug("page not settled: %s", type(exc).__name__)


def restore_page(doc: fitz.Document, page: fitz.Page, text: str) -> None:
    note_written_text(doc, text)
    doc.update_object(page.xref, text)
    settle(page)


def _own_text(doc: fitz.Document, kind: str, value: str) -> str:
    return str(xref_object_exact(doc, int(value.split()[0]))) if kind == "xref" else value


def _inherited(doc: fitz.Document, page_xref: int) -> str:
    at = page_xref
    for _ in range(_MAX_PARENTS):
        kind, value = doc.xref_get_key(at, "Parent")
        if kind != "xref":
            break
        at = int(value.split()[0])
        kind, value = doc.xref_get_key(at, "Resources")
        if kind != "null":
            return _own_text(doc, kind, value)
    return "<<>>"


def add_fonts(doc: fitz.Document, page: fitz.Page, fonts: Mapping[str, int]) -> None:
    """Give the page a font table of its own with ``fonts`` in it.

    A table it shares with another page, or inherits, is copied, not changed.
    """
    own = page.xref
    kind, value = doc.xref_get_key(own, "Resources")
    if kind != "dict":
        text = _inherited(doc, own) if kind == "null" else _own_text(doc, kind, value)
        xref_set_key_exact(doc, own, "Resources", text)
    kind, value = doc.xref_get_key(own, "Resources/Font")
    if kind != "dict":
        xref_set_key_exact(
            doc, own, "Resources/Font", "<<>>" if kind == "null" else _own_text(doc, kind, value)
        )
    for name, xref in fonts.items():
        if doc.xref_get_key(own, f"Resources/Font/{name}")[0] != "null":
            raise StalePlanError("font name in use")
        xref_set_key_exact(doc, own, f"Resources/Font/{name}", f"{xref} 0 R")
    settle(page)


# ============================================================== undo and redo


def record(
    doc: fitz.Document,
    page: fitz.Page,
    fonts: tuple[DonorFont, ...],
    xrefs: Mapping[str, int],
    page_before: str,
    absent: str | None,
) -> DonorRecord:
    digests = [content_digest(doc, xrefs[font.name]) for font in fonts]
    if absent is None or None in digests:
        raise StalePlanError("the added font cannot be recognised again")
    return DonorRecord(
        fonts=fonts,
        digests=tuple(d for d in digests if d is not None),
        xrefs=tuple(xrefs[font.name] for font in fonts),
        page_before=page_before,
        page_after=page_text(doc, page),
        absent=absent,
    )


def attach(doc: fitz.Document, page: fitz.Page, of: DonorRecord) -> None:
    """Redo, before the stream is patched: the page has its fonts again."""
    xrefs = {}
    for font, digest, hint in zip(of.fonts, of.digests, of.xrefs):
        alive = 0 < hint < doc.xref_length() and content_digest(doc, hint) == digest
        xref = hint if alive else embed(doc, font)
        if not alive and content_digest(doc, xref) != digest:
            raise StalePlanError("the font cannot be made again")
        xrefs[font.name] = xref
    add_fonts(doc, page, xrefs)


def detach(doc: fitz.Document, page: fitz.Page, of: DonorRecord, stream_xref: int) -> None:
    """Undo, after the stream was put back: the page is as it was before.

    Raises :class:`StalePlanError` when it is not; the caller restores.
    """

    def as_before() -> bool:
        settle(page)
        return of.absent == renumber_invariant_page_fingerprint(
            doc, page, elide_stream_xref=stream_xref
        )

    now = page_text(doc, page)
    if now == of.page_after:
        restore_page(doc, page, of.page_before)
        if as_before():
            return
        restore_page(doc, page, now)
    for font, digest in zip(of.fonts, of.digests):
        path = f"Resources/Font/{font.name}"
        kind, value = doc.xref_get_key(page.xref, path)
        if kind != "xref" or content_digest(doc, int(value.split()[0])) != digest:
            raise StalePlanError("the added font is not there")
        xref_set_key_exact(doc, page.xref, path, "null")
    for path in ("", "Resources/Font", "Resources"):
        if path:
            xref_set_key_exact(doc, page.xref, path, "null")
        if as_before():
            return
    raise StalePlanError("the page changed since")


