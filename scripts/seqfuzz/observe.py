"""Reading a document's observable state with plain PyMuPDF, live or from its saved file."""
from __future__ import annotations

import hashlib
import re
import unicodedata
from collections.abc import Iterable

import fitz
import numpy as np

from scripts.seqfuzz.fidelity import Look, Word
from scripts.seqfuzz.refmodel import PageObs, Rect

TOKEN = re.compile(r"OCRQ[0-9]{4}Z")
TOKEN_REST = re.compile(r"[OCRQZ0-9]*")  # what a deleted region left of a token
INVISIBLE = 3  # ``get_texttrace`` type of render mode 3
MAX_SIDE = 1600.0


def scale_for(rect: fitz.Rect) -> float:
    return min(1.5, MAX_SIDE / max(rect.width, rect.height, 1.0))


def raster(pix: fitz.Pixmap) -> np.ndarray:
    array = np.frombuffer(pix.samples, np.uint8).reshape(pix.height, pix.stride)
    return array[:, : pix.width * pix.n].reshape(pix.height, pix.width, pix.n)[:, :, :3].copy()


def _characters(page: fitz.Page) -> list[Word]:
    """Every drawn character but white space, in drawing order, in displayed page space."""
    out = []
    turn = page.rotation_matrix
    for span in page.get_texttrace():
        letters = "".join(chr(c[0]) for c in span["chars"] if c[0] > 0)
        if span["type"] == INVISIBLE and TOKEN_REST.fullmatch(letters) and not TOKEN.fullmatch(letters):
            continue
        way = fitz.Point(span["dir"]) * fitz.Matrix(turn.a, turn.b, turn.c, turn.d, 0, 0)
        look = Look(span["font"], float(span["size"]), (way.x, way.y), (
            span["type"], tuple(round(c, 3) for c in span["color"] or ()), round(span["opacity"], 3)))
        for code, glyph, origin, box in span["chars"]:
            text = unicodedata.normalize("NFKC", chr(code)) if code > 0 and code != 0xFFFD else f"\\{glyph};"
            if text.strip():
                r = fitz.Rect(box) * turn
                start = fitz.Point(origin) * turn
                out.append(Word(text, (r.x0, r.y0, r.x1, r.y1), look, (start.x, start.y)))
    return out


def _pictures(page: fitz.Page) -> tuple[object, ...]:
    """Place and stored form of every picture.  Not ``hashes=True``: that decodes the whole picture into MuPDF's store, and the
    page is drawn from that copy from then on, a little differently (the app's own drawings too)."""
    return tuple((*(round(v, 1) for v in p["bbox"]), p["width"], p["height"], p["size"]) for p in page.get_image_info())


def _paths(page: fitz.Page) -> tuple[Rect, ...]:
    """The box of every stroke and every fill the page draws, displayed space; a path with both counts twice.  One that
    draws nothing has MuPDF's empty box, whose corners are the wrong way round: (0, 0, 0, 0) here."""
    turn = page.rotation_matrix
    boxes = (fitz.Rect(box) * turn if box[0] <= box[2] and box[1] <= box[3] else fitz.Rect(0, 0, 0, 0) for kind, box in page.get_bboxlog() if kind in ("stroke-path", "fill-path"))
    return tuple((round(r.x0, 1), round(r.y0, 1), round(r.x1, 1), round(r.y1, 1)) for r in boxes)


def _content_digest(page: fitz.Page) -> bytes:
    digest = hashlib.sha256()
    for xref in page.get_contents():
        digest.update(page.parent.xref_stream(xref) or b"")
        digest.update(b"\n")
    return digest.digest()


def page_obs(page: fitz.Page, *, drawings: bool = True) -> PageObs:
    """``drawings=False`` leaves out the pictures, the paths and the digest of the content: a copy and a saved file are
    compared by what the page shows only."""
    chars = _characters(page)
    flat, starts = [], []
    length = 0
    for char in chars:
        starts.append(length)
        flat.append(char.text)
        length += len(char.text)
    whole = "".join(flat)
    tokens: dict[str, Rect] = {}
    shown: set[str] = set()
    doubled: set[str] = set()
    hidden: list[tuple[int, int]] = []
    for match in TOKEN.finditer(whole):
        letters = [char for start, char in zip(starts, chars) if match.start() <= start < match.end()]
        boxes = [char.box for char in letters]
        if any(char.look is None or char.look.paint[0] != INVISIBLE for char in letters):
            shown.add(match.group())
        if match.group() in tokens:
            doubled.add(match.group())
        tokens[match.group()] = (
            min(b[0] for b in boxes), min(b[1] for b in boxes), max(b[2] for b in boxes), max(b[3] for b in boxes))
        hidden.append(match.span())
    words = tuple(
        char for start, char in zip(starts, chars) if not any(a <= start < b for a, b in hidden))
    scale = scale_for(page.rect)
    return PageObs(
        rotation=int(page.rotation), size=(float(page.rect.width), float(page.rect.height)), words=words,
        tokens=tokens, shown=frozenset(shown), doubled=frozenset(doubled),
        pictures=_pictures(page) if drawings else (), paths=_paths(page) if drawings else (),
        pixels=raster(page.get_pixmap(matrix=fitz.Matrix(scale, scale), alpha=False)),
        stream=_content_digest(page) if drawings else b"", scale=scale,
    )


def tokens_elsewhere(doc: fitz.Document, observed: Iterable[int]) -> frozenset[tuple[int, str]]:
    """The OCR tokens on the pages that are not observed.  Text only: about 10 ms for the 21 such pages of ``office``."""
    seen = set(observed)
    return frozenset((n, token) for n in range(1, len(doc) + 1) if n not in seen
                     for token in TOKEN.findall("".join(doc[n - 1].get_text().split())))


def read_pages(doc: fitz.Document, numbers: Iterable[int]) -> dict[int, PageObs]:
    return {n: page_obs(doc[n - 1], drawings=False) for n in numbers if n <= len(doc)}
