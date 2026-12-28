"""The documents a sequence runs on.  Every case is a private file made for the run: a copy of a read-only source, or a
document built in memory.  An encrypted case is written encrypted from the first byte (its plaintext never reaches a
disk).  Sources are looked up in ``test_files/`` (read only: the files there may be hard links to other checkouts)."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import fitz

ROOT = Path(__file__).resolve().parents[2]
SOURCES = ROOT / "test_files"
OWNER_PW, USER_PW = "seqfuzz-owner", "seqfuzz-user"  # test constants of made-up files
PERMISSIONS = fitz.PDF_PERM_PRINT | fitz.PDF_PERM_COPY | fitz.PDF_PERM_ACCESSIBILITY


@dataclass(frozen=True)
class Case:
    name: str
    traits: str
    pages: tuple[int, ...]  # the arena: the 1-based pages that operations aim at and observations cover
    source: str = ""  # relative to test_files/
    build: Callable[[], fitz.Document] | None = None
    password: str | None = None  # what the run opens the file with
    encrypt: int = fitz.PDF_ENCRYPT_NONE

    @property
    def available(self) -> bool:
        return not self.source or (SOURCES / self.source).is_file()

    def make(self, target: Path) -> Path:
        """Write the case's file to ``target`` (inside the run's own directory)."""
        if self.build is None and self.encrypt == fitz.PDF_ENCRYPT_NONE:
            target.write_bytes((SOURCES / self.source).read_bytes())
            return target
        doc = self.build() if self.build is not None else fitz.open("pdf", (SOURCES / self.source).read_bytes())
        try:
            options: dict = {"garbage": 0, "deflate": True}
            if self.encrypt != fitz.PDF_ENCRYPT_NONE:
                options.update(encryption=self.encrypt, owner_pw=OWNER_PW, user_pw=USER_PW, permissions=PERMISSIONS)
            else:
                options["use_objstms"] = 1
            target.write_bytes(doc.tobytes(**options))
        finally:
            doc.close()
        return target


def _table(page: fitz.Page, x: float, y: float, word: str) -> None:
    for row in range(4):
        page.draw_line((x, y + 24 * row), (x + 240, y + 24 * row), width=1)
    for col in range(4):
        page.draw_line((x + 80 * col, y), (x + 80 * col, y + 72), width=1)
    for row in range(3):
        for col in range(3):
            page.insert_text((x + 80 * col + 8, y + 24 * row + 16), f"{word}{row}{col}", fontsize=10)


# Written by hand the way a CAD export writes them: PyMuPDF's own shapes set the pen inside the path, which the app
# does not offer for deletion.  Some paths overlap, one is dashed, one is a curve.
VECTORS = b"""q 1 w 0 0 0.6 RG 0.8 0.9 1 rg
60 195 45 45 re B 130 195 45 45 re B 200 195 45 45 re S 225 205 45 45 re f
0.7 0 0 RG 2 w 60 160 m 340 90 l S
0 0.5 0 RG [6 3] 0 d 60 80 m 140 140 220 20 330 80 c S [] 0 d
0.2 g 300 200 m 340 240 l 350 195 l h f
Q
"""


def _page(doc: fitz.Document, word: str, *, rotation: int = 0) -> fitz.Page:
    page = doc.new_page(width=420, height=560)
    for line in range(4):
        page.insert_text((50, 60 + 28 * line), f"{word} line {line} plain words", fontsize=12)
    _table(page, 60, 200, word[:2])
    fitz.TOOLS._insert_contents(page, VECTORS, True)
    page.set_rotation(rotation)
    return page


def synthetic() -> fitz.Document:
    """Two pages with text, a table and vectors in many content streams; the second page is rotated."""
    doc = fitz.open()
    _page(doc, "First")
    _page(doc, "Second", rotation=90)
    return doc


def shared_streams() -> fitz.Document:
    """Two pages that point at the same content stream objects and the same resources."""
    doc = fitz.open()
    _page(doc, "Shared")
    doc.new_page(width=420, height=560)
    for key in ("Contents", "Resources"):
        doc.xref_set_key(doc.page_xref(1), key, doc.xref_get_key(doc.page_xref(0), key)[1])
    return doc


CASES: dict[str, Case] = {c.name: c for c in (
    Case("synthetic", "text+table+vectors, many content streams, ObjStm, one rotated page", (1, 2), build=synthetic),
    Case("shared", "two pages sharing one content stream object", (1, 2), build=shared_streams),
    Case("encrypted", "synthetic, AES-256, restricted permissions, opened as owner", (1, 2), build=synthetic,
         password=OWNER_PW, encrypt=fitz.PDF_ENCRYPT_AES_256),
    Case("encrypted_user", "synthetic, AES-128, restricted permissions, opened as user", (1, 2), build=synthetic,
         password=USER_PW, encrypt=fitz.PDF_ENCRYPT_AES_128),
    Case("streams", "small page, 26 content streams", (1,), source="1.pdf"),
    Case("cad", "CAD export, 4 content streams, text+tables+vectors", (1,), source="ecc-dwg.pdf"),
    Case("cad_rotated", "CAD, /Rotate 90, ObjStm, 8 content streams, no text", (1,), source="vector-airport.pdf"),
    Case("cad_large", "CAD, /Rotate 270, ObjStm, 32 MB content stream", (1,), source="before.pdf"),
    Case("office", "Office export, 23 pages, ObjStm", (3, 11), source="office-report-23p.pdf"),
    Case("office_encrypted", "the same, AES-256, opened as owner", (3, 11), source="office-report-23p.pdf",
         password=OWNER_PW, encrypt=fitz.PDF_ENCRYPT_AES_256),
    Case("layout", "dense magazine layout, 2 pages", (1, 2), source="test-complexed-layout.pdf"),
    Case("vertical", "vertical CJK text", (1,), source="test-vertical-texts.pdf"),
)}
