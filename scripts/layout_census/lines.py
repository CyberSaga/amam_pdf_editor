"""Visual lines of a page and the per-line facts the plan's rules read (plan A.1, A.2 marker, B.1 atoms).

A :class:`Glyph` never leaves this process: the census writes counts and geometry, never document text.
"""
from __future__ import annotations

import re
import unicodedata
from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field

BASELINE_EM = 0.3  # D3
# The plan's break set, verbatim (C.3 "Legal break").
NO_LINE_START = frozenset("、。，．：；！？）」』】〕〉》｝］”’")
OPENING = frozenset("（「『【〔〈《｛［“‘([{")
_SENTENCE_END = frozenset("。．.！？!?：:")
_TRAILING_CLOSERS = frozenset("」』）〕】》〉\"')]")


@dataclass
class Glyph:
    c: str
    x: float  # origin
    x1: float  # advance end
    y: float  # baseline
    size: float
    font: str
    synthetic: bool = False
    tc: float = 0.0  # character spacing in force after this glyph, page units

    @property
    def space(self) -> bool:
        return self.c.isspace()


def script(c: str) -> str:
    """``cjk`` / ``hangul`` / ``cjk_punct`` / ``latin`` / ``mark`` / ``space`` for one character."""
    if not c or c.isspace():
        return "space"
    code = ord(c[0])
    if 0xAC00 <= code <= 0xD7AF or 0x1100 <= code <= 0x11FF:
        return "hangul"
    if 0x3400 <= code <= 0x9FFF or 0x3040 <= code <= 0x30FF or 0xF900 <= code <= 0xFAFF or 0x20000 <= code <= 0x3FFFF:
        return "cjk"
    if 0x3000 <= code <= 0x303F or 0xFF00 <= code <= 0xFF65:
        return "cjk_punct"
    category = unicodedata.category(c[0])
    return "latin" if category[0] in "LN" else "mark"


def is_cjk(c: str) -> bool:
    return script(c) in ("cjk", "cjk_punct", "hangul")


@dataclass
class Line:
    glyphs: list[Glyph]
    para: str
    size: float
    font: str
    y: float
    x0: float
    x1: float
    owners: frozenset[int] = frozenset()
    label_tag: bool = False
    seqs: list[int] = field(default_factory=list)  # joined ShowOp.seq

    @property
    def content(self) -> list[Glyph]:
        glyphs = self.glyphs
        end = len(glyphs)
        while end and glyphs[end - 1].space:
            end -= 1
        start = 0
        while start < end and glyphs[start].space:
            start += 1
        return glyphs[start:end]


def font_family(name: str) -> str:
    """The face name without subset tag and style words."""
    base = re.sub(r"^[A-Z]{6}\+", "", name)
    base = re.split(r"[-,]", base)[0]
    return re.sub(r"(Bold|Italic|Oblique|Regular|Medium|MT|PS)+$", "", base) or base


def build_line(glyphs: Iterable[Glyph], para: str) -> Line | None:
    ordered = sorted(glyphs, key=lambda g: (g.x, g.x1))
    inked = [g for g in ordered if not g.space]
    if not inked:
        return None
    sizes = Counter(round(g.size, 2) for g in inked)
    top = max(sizes.values())
    size = max(s for s, n in sizes.items() if n == top)
    ys = Counter(round(g.y, 2) for g in inked)
    return Line(
        glyphs=ordered,
        para=para,
        size=size,
        font=Counter(g.font for g in inked).most_common(1)[0][0],
        y=ys.most_common(1)[0][0],
        x0=inked[0].x,
        x1=max(g.x1 for g in inked),
    )


def cluster_lines(glyphs: Sequence[Glyph], para: str) -> list[Line]:
    """Baseline clusters (D3): a glyph joins the running cluster when its baseline is within 0.3 em of it."""
    out: list[Line] = []
    group: list[Glyph] = []
    base = 0.0
    for glyph in sorted(glyphs, key=lambda g: g.y):
        if group and abs(glyph.y - base) > BASELINE_EM * max(glyph.size, group[0].size):
            line = build_line(group, para)
            if line is not None:
                out.append(line)
            group = []
        if not group:
            base = glyph.y
        group.append(glyph)
    if group and (line := build_line(group, para)) is not None:
        out.append(line)
    return out


def x_overlap(a: Line, b: Line) -> float:
    """Shared x extent as a fraction of the narrower line."""
    shared = min(a.x1, b.x1) - max(a.x0, b.x0)
    return shared / max(min(a.x1 - a.x0, b.x1 - b.x0), 0.01)


def column_measure(line: Line, page_lines: Sequence[Line]) -> float | None:
    """A.1: the largest x1 that at least two lines of the column and size reach within 1 pt."""
    ends = sorted(
        (o.x1 for o in page_lines if abs(o.size - line.size) <= 0.5 and x_overlap(o, line) >= 0.5), reverse=True
    )
    return next((a for a, b in zip(ends, ends[1:]) if a - b <= 1.0), None)


def first_word_width(line: Line) -> float:
    """A.1's first word: a Latin/digit word, or one CJK character with its closing punctuation."""
    content = line.content
    end = 1
    if is_cjk(content[0].c):
        while end < len(content) and content[end].c in NO_LINE_START:
            end += 1
    else:
        while (
            end < len(content)
            and not content[end].space
            and not is_cjk(content[end].c)
            and content[end].x - content[end - 1].x1 <= 0.2 * line.size
        ):
            end += 1
    return content[end - 1].x1 - content[0].x


def fullness(line: Line, following: Line, measure: float | None) -> str:
    if measure is None:
        return "unknown"
    return "full" if first_word_width(following) > measure - line.x1 else "short"


_CJK_DIGITS = "一二三四五六七八九十百"
_MARKERS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("bullet", re.compile(r"[-*•▪●]")),
    ("digit", re.compile(r"\d+[.)]")),
    ("multi_level", re.compile(r"\d+(?:\.\d+)+\.?")),
    ("paren_digit", re.compile(r"[(（]\d+[)）]")),
    ("letter", re.compile(r"[A-Za-z][.)]")),
    ("cjk_enum", re.compile(rf"[{_CJK_DIGITS}]+、")),
    ("cjk_paren", re.compile(rf"[（(][{_CJK_DIGITS}]+[)）]")),
    ("circled", re.compile(r"[①-⑳]")),
)
_TIGHT = ("digit", "paren_digit", "cjk_enum", "cjk_paren", "circled")


def first_token(line: Line) -> tuple[str, bool]:
    """The glyphs before the first whitespace or gap of 0.5 x size, and whether anything follows them."""
    content = line.content
    text = content[0].c
    for prev, glyph in zip(content, content[1:]):
        if glyph.space or glyph.x - prev.x1 >= 0.5 * line.size:
            return text, True
        text += glyph.c
    return text, False


def marker_class(line: Line) -> str | None:
    """A.2's list marker: a listed pattern that whitespace, a wide gap or a ``/Lbl`` tag separates from the text."""
    token, _more = first_token(line)
    return next((name for name, pattern in _MARKERS if pattern.fullmatch(token)), None)


def body_start(line: Line) -> float:
    """x of the first body glyph: after the marker and its gap when the line has one."""
    if marker_class(line) is None:
        return line.x0
    token, more = first_token(line)
    if not more:
        return line.x0
    rest = [g for g in line.content[len(token) :] if not g.space]
    return rest[0].x if rest else line.x0


def odd_marker(line: Line) -> str | None:
    """An enumerator A.2 does not recognise: glued to its text, or a symbol outside the pattern's bullet list."""
    if marker_class(line) is not None:
        return None
    token, more = first_token(line)
    for name, pattern in _MARKERS:
        match = pattern.match(token) if name in _TIGHT else None
        if match and len(token) > match.end() and is_cjk(token[match.end()]):
            return f"glued_{name}"
    if more and len(token) == 1 and unicodedata.category(token)[0] in "SPC" and token not in "\"'“‘([{（「『【":
        return f"symbol_U+{ord(token):04X}"
    if more and re.fullmatch(r"[ivxIVX]+[.)]|[a-zA-Z]\)|\([a-zA-Zivx]+\)|\[\d+\]|第[一二三四五六七八九十百\d]+[條章節項款]", token):
        return "roman_letter_or_article"
    return None


def ends_sentence(line: Line) -> bool:
    content = line.content
    end = len(content)
    while end and content[end - 1].c in _TRAILING_CLOSERS:
        end -= 1
    return bool(end) and content[end - 1].c in _SENTENCE_END
