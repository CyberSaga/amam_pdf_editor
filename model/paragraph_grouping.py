"""Regroup a page's extracted text into visual paragraphs (Qt-free).

``text_block_parsing._build_paragraphs`` follows MuPDF's block boundaries, and
MuPDF opens a block where the first line of a list item is indented differently
from the lines after it.  A numbered item therefore arrives as two paragraphs,
the second one fused with the next item.  This pass splits and merges those
paragraphs by the visual line (design part A of
``plans/paragraph-grouping-reflow.md``).

It runs only when ``TextCommitSettings.paragraph_grouping`` is on; the index is
untouched otherwise.  It reads the paragraphs the parser built and never the
document, except through the two lazy providers of :class:`PageEvidence`.
"""
from __future__ import annotations

import logging
import re
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace

import fitz

from model.rtl_text import contains_rtl
from model.text_block_parsing import EditableParagraph, EditableSpan

logger = logging.getLogger(__name__)

Rect = tuple[float, float, float, float]

#: Two x positions are the same edge within this distance (points).
_EDGE = 1.0
#: A baseline step equals the pitch within this fraction.
_PITCH = 0.05
_MIN_OVERLAP = 0.5
#: Type smaller than this share of its neighbour's may be a super-/subscript.
_SMALL = 0.85
#: Largest step, in type sizes, that joins two one-line blocks: with one
#: structure owner, and by geometry alone (0 = never).
SINGLE_LINE_STEP_OWNED = 2.5
SINGLE_LINE_STEP = 1.9
#: A line narrower than this many type sizes cannot prove a column: two equal
#: numbers under each other reach the same edge as well.
_MIN_PROSE_EM = 8.0
#: The leader of a table-of-contents entry; the entry ends with its line.
_LEADER = re.compile(r"(?:[.．…·_‥]\s?){5,}\s*[\dIVXLCivxlc]{0,6}\s*$")
_SENTENCE_END = "。．.！？!?：:"
_CLOSERS = "」』）〕】》〉\"')]”’"
_CLOSING_PUNCT = frozenset("、。，．：；！？）」』】〕〉》｝］”’,.;:!?)]}")

_CJK_DIGITS = "〇零一二三四五六七八九十百"
_MARKERS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("bullet", re.compile(r"^[•●○◦▪■□◆◇▶►‣⁃·∙\-–—*§](?=\s|$)|^[•●○◦▪■□◆◇▶►‣⁃]")),
    ("decimal_multi", re.compile(r"^\d{1,3}(?:\.\d{1,3})+\.?")),
    ("decimal_dot", re.compile(r"^\d{1,3}\.")),
    ("decimal_paren", re.compile(r"^\d{1,3}[)）]")),
    ("paren_decimal", re.compile(r"^[(（]\d{1,3}[)）]")),
    ("paren_cjk", re.compile(rf"^[(（][{_CJK_DIGITS}]{{1,4}}[)）]")),
    ("cjk", re.compile(rf"^[{_CJK_DIGITS}]{{1,4}}[、．]")),
    ("alpha_dot", re.compile(r"^[A-Za-z]\.")),
    ("alpha_paren", re.compile(r"^[A-Za-z][)）]")),
    ("paren_alpha", re.compile(r"^[(（][A-Za-z][)）]")),
    ("roman", re.compile(r"^[ivxIVX]{2,5}[.)]")),
    ("circled", re.compile(r"^[①-⑳⑴-⒇]")),
    # Symbol fonts without a Unicode map: Word's bullets are U+F0B7, U+F0A7.
    ("symbol", re.compile("^[\uf020-\uf0ff](?=\\s|$)")),
)
#: Markers that stand directly against the text they number.
_TIGHT_MARKERS = frozenset({"cjk", "paren_cjk", "circled", "bullet", "paren_decimal"})


#: Characters that take no place on the line; Skia writes one after a label.
_ZERO_WIDTH = dict.fromkeys(map(ord, "\u200b\u200c\u200d\u2060\ufeff"))


def _visible(text: str) -> str:
    return text.translate(_ZERO_WIDTH).strip()


def _cjk(char: str) -> bool:
    code = ord(char)
    return (
        0x2E80 <= code <= 0x9FFF
        or 0xF900 <= code <= 0xFAFF
        or 0xFE30 <= code <= 0xFE4F
        or 0xFF00 <= code <= 0xFFEF
        or 0x20000 <= code <= 0x3FFFF
    )


def is_cjk(char: str) -> bool:
    """CJK ideograph, kana, full-width form or CJK punctuation."""
    return bool(char) and _cjk(char[0])


@dataclass(frozen=True)
class VisualLine:
    """One line of a paragraph: the runs that share a baseline, left to right."""

    runs: tuple[EditableSpan, ...]
    x0: float
    x1: float
    y0: float
    y1: float
    baseline: float
    size: float
    font: str
    text: str
    #: Text of the line with the document's own white space (see ``LineText``).
    block_idx: int

    @property
    def box(self) -> Rect:
        return (self.x0, self.y0, self.x1, self.y1)


@dataclass(frozen=True)
class LineText:
    """Text of one visual line with the white space the document paints.

    ``inferred`` holds the offsets of spaces MuPDF inferred from a gap: no
    glyph paints them.
    """

    text: str
    inferred: frozenset[int] = frozenset()


@dataclass
class PageEvidence:
    """What the pass may ask about the page beyond the extracted runs.

    Every provider is optional; a missing one means "unknown", which never
    merges two paragraphs and never splits one.
    """

    line_text: Callable[[VisualLine], LineText | None] | None = None
    owners: Callable[[VisualLine], frozenset[str]] | None = None
    drawings: Callable[[], Sequence[Rect]] | None = None
    _drawn: list[Rect] | None = field(default=None, repr=False)

    def owner_set(self, line: VisualLine) -> frozenset[str]:
        return self.owners(line) if self.owners is not None else frozenset()

    def rects(self) -> Sequence[Rect]:
        if self._drawn is None:
            self._drawn = list(self.drawings()) if self.drawings is not None else []
        return self._drawn


# =============================================================== visual lines


def visual_lines(runs: Sequence[EditableSpan]) -> list[VisualLine]:
    """Cluster a paragraph's runs into lines, top to bottom.

    MuPDF's own line is the unit.  Two of them are one visual line when their
    baselines agree within a third of the type size and they stand side by side
    (MuPDF ends a line at a wide gap).  A raised or lowered small line
    (superscript, footnote number) belongs to the line it stands against, even
    when MuPDF reports it as a line of its own.
    """
    by_line: dict[tuple[int, int], list[EditableSpan]] = {}
    for run in runs:
        if (run.text or "").strip():
            by_line.setdefault((run.block_idx, run.line_idx), []).append(run)
    groups: list[list[EditableSpan]] = []
    # Ordinary lines first: a small line needs its host to exist.
    largest = max((_dominant(m)[1] for m in by_line.values()), default=0.0)
    for key in sorted(by_line, key=lambda k: (_dominant(by_line[k])[1] < _SMALL * largest, k)):
        members = by_line[key]
        base, size = _dominant(members)
        x0 = min(float(r.bbox.x0) for r in members)
        host: list[EditableSpan] | None = None
        for other in groups:
            other_base, other_size = _dominant(other)
            if _is_script_of(members, base, size, other, other_base, other_size):
                host = other
                break
            if abs(other_base - base) > max(size, other_size) / 3.0:
                continue
            if x0 >= max(float(r.bbox.x1) for r in other) - _EDGE or max(
                float(r.bbox.x1) for r in members
            ) <= min(float(r.bbox.x0) for r in other) + _EDGE:
                host = other
                break
        if host is None:
            groups.append(list(members))
        else:
            host.extend(members)
    lines = [_visual_line(group) for group in groups]
    lines.sort(key=lambda line: (line.baseline, line.x0))
    return lines


def _is_script_of(
    small: Sequence[EditableSpan], base: float, size: float,
    host: Sequence[EditableSpan], host_base: float, host_size: float,
) -> bool:
    """Is ``small`` a superscript or subscript set against ``host``?"""
    if size >= _SMALL * host_size or not 0.05 * host_size < abs(base - host_base):
        return False
    if abs(base - host_base) > 0.75 * host_size:
        return False
    x0 = min(float(r.bbox.x0) for r in small)
    x1 = max(float(r.bbox.x1) for r in small)
    near = 0.35 * host_size
    touches = any(
        -near <= x0 - float(r.bbox.x1) <= near or -near <= float(r.bbox.x0) - x1 <= near
        for r in host
    )
    covered = any(
        min(x1, float(r.bbox.x1)) - max(x0, float(r.bbox.x0)) > near for r in host
    )
    return touches and not covered


def _dominant(runs: Sequence[EditableSpan]) -> tuple[float, float]:
    """Baseline and size carried by most of the characters."""
    weights: Counter[tuple[float, float]] = Counter()
    for run in runs:
        weights[(round(float(run.origin.y), 2), round(float(run.size), 2))] += len(
            run.text.strip()
        )
    (baseline, size), _count = weights.most_common(1)[0]
    return baseline, size


def _visual_line(runs: list[EditableSpan]) -> VisualLine:
    ordered = sorted(runs, key=lambda r: (float(r.bbox.x0), r.span_idx))
    baseline, size = _dominant(ordered)
    fonts: Counter[str] = Counter()
    for run in ordered:
        fonts[run.font] += len(run.text.strip())
    return VisualLine(
        runs=tuple(ordered),
        x0=min(float(r.bbox.x0) for r in ordered),
        x1=max(float(r.bbox.x1) for r in ordered),
        y0=min(float(r.bbox.y0) for r in ordered),
        y1=max(float(r.bbox.y1) for r in ordered),
        baseline=baseline,
        size=size,
        font=fonts.most_common(1)[0][0],
        text=" ".join(r.text.strip() for r in ordered),
        block_idx=ordered[0].block_idx,
    )


# =================================================================== markers


def list_marker(line: VisualLine) -> tuple[str, float] | None:
    """``(class, x where the text after the marker starts)`` or ``None``.

    The marker must stand apart from its text: by white space or by a gap of
    at least half the type size.  Markers that are written tight in Chinese
    typography (``一、``, ``（一）``, ``①``) need no gap.
    """
    parts = [_visible(run.text) for run in line.runs]
    text = " ".join(part for part in parts if part)
    for name, pattern in _MARKERS:
        match = pattern.match(text)
        if match is None:
            continue
        rest = text[match.end() :]
        label = len(match.group(0))
        seen = 0
        for at, run in enumerate(line.runs):
            seen += len(parts[at])
            if seen < label:
                continue
            exact = seen == label
            if exact and at + 1 < len(line.runs):
                following = line.runs[at + 1]
                gap = float(following.bbox.x0) - float(run.bbox.x1)
                if rest[:1].isspace() or gap >= 0.25 * line.size:
                    if gap > 0.0 or name in _TIGHT_MARKERS:
                        return name, float(following.bbox.x0)
            break
        # "1.請" is a label, "3.5" is a number.
        if rest and (name in _TIGHT_MARKERS or is_cjk(rest)):
            return name, line.x0
        return None
    return None


# ==================================================================== measure


def _overlap(first: VisualLine, second: VisualLine) -> float:
    shared = min(first.x1, second.x1) - max(first.x0, second.x0)
    narrower = min(first.x1 - first.x0, second.x1 - second.x0)
    return shared / narrower if narrower > 0 else 0.0


def _beside(
    line: VisualLine, page_lines: Sequence[VisualLine]
) -> list[tuple[float, float]]:
    """Extents of the lines left or right of this line's block."""
    own = [other for other in page_lines if other.block_idx == line.block_idx]
    return [
        (other.x0, other.x1)
        for other in page_lines
        if (other.x0 >= line.x1 - _EDGE or other.x1 <= line.x0 + _EDGE)
        and any(
            abs(other.baseline - mine.baseline) <= 0.5 * line.size
            and (other.x0 >= mine.x1 - _EDGE or other.x1 <= mine.x0 + _EDGE)
            for mine in own
        )
    ]


def column_measure(
    line: VisualLine, page_lines: Sequence[VisualLine]
) -> float | None:
    """The right edge at least two lines of the column reach; else ``None``.

    A line that also covers what stands beside this one is not of its column:
    prose under a table says nothing about the width of a cell.
    """
    beside = _beside(line, page_lines)
    ends = sorted(
        (
            other.x1
            for other in page_lines
            if abs(other.size - line.size) <= 0.5
            and _overlap(line, other) >= _MIN_OVERLAP
            and not any(
                min(other.x1, x1) - max(other.x0, x0) > _EDGE for x0, x1 in beside
            )
        ),
        reverse=True,
    )
    for wider, narrower in zip(ends, ends[1:]):
        if wider - narrower <= _EDGE:
            return wider
    return None


def _first_word_width(line: VisualLine) -> float:
    """Width of what a line break before ``line`` had to carry down."""
    first = line.runs[0]
    text = first.text.strip()
    width = float(first.bbox.x1) - float(first.bbox.x0)
    if not text:
        return width
    if not _cjk(text[0]):
        at = 0
        while at < len(text) and not _cjk(text[at]) and not text[at].isspace():
            at += 1
        return width * at / len(text)
    at = 1
    while at < len(text) and text[at] in _CLOSING_PUNCT:
        at += 1
    return width * at / len(text)


def line_is_full(
    line: VisualLine, following: VisualLine, page_lines: Sequence[VisualLine]
) -> bool | None:
    """Would the next line's first word have fitted?  ``None`` = no measure."""
    measure = column_measure(line, page_lines)
    if measure is None:
        return None
    latin_gap = 0.0 if _cjk(following.text[:1] or " ") else 0.2 * line.size
    return line.x1 + latin_gap + _first_word_width(following) > measure + 0.5


# ================================================================ regrouping


@dataclass
class _Group:
    """A paragraph under construction."""

    source: EditableParagraph
    lines: list[VisualLine]
    changed: bool = False
    #: MuPDF's block held several columns: geometry alone never merges it.
    in_columns: bool = False


def _eligible(paragraph: EditableParagraph) -> bool:
    return paragraph.rotation == 0 and not contains_rtl(paragraph.text)


def _known_different(a: frozenset[str], b: frozenset[str]) -> bool:
    return bool(a) and bool(b) and a.isdisjoint(b)


def _known_equal(a: frozenset[str], b: frozenset[str]) -> bool:
    return bool(a) and a == b


def _splits_before(
    group: list[VisualLine],
    at: int,
    page_lines: Sequence[VisualLine],
    evidence: PageEvidence,
) -> bool:
    """Rule 2: does a new paragraph start at ``group[at]``?

    ``group`` is the paragraph as split so far: ``group[0]`` is its first line.
    """
    line, above, first = group[at], group[at - 1], group[0]
    owners_above, owners_here = evidence.owner_set(above), evidence.owner_set(line)
    if _known_different(owners_above, owners_here):
        return True
    if _known_equal(owners_above, owners_here):
        return False
    if _LEADER.search(above.text):
        return True
    if min(above.size, line.size) < _SMALL * max(above.size, line.size):
        return True
    if _changes_type(group[:at], line) and line_is_full(above, line, page_lines) is not True:
        return True
    marker = list_marker(line)
    if marker is not None and line.x0 <= first.x0 + _EDGE:
        if line_is_full(above, line, page_lines) is False:
            return True
        head = list_marker(first)
        if head is not None and head[0] == marker[0] and abs(first.x0 - line.x0) <= _EDGE:
            return True
    return _starts_by_indent(group, at, page_lines)


def _changes_type(above: Sequence[VisualLine], line: VisualLine) -> bool:
    """Is ``line`` set in another size, or wholly in fonts new to the text above?"""
    if abs(above[-1].size - line.size) > 0.5:
        return True
    seen = {run.font for upper in above for run in upper.runs}
    return all(run.font not in seen for run in line.runs)


def _starts_by_indent(
    group: list[VisualLine], at: int, page_lines: Sequence[VisualLine]
) -> bool:
    """A first-line indent opens a paragraph (LaTeX and book typography).

    The line stands right of its neighbours, the lines around it share the
    left edge it steps in from, and the line above does not run on: it is
    short, or it ends a sentence.
    """
    line, above = group[at], group[at - 1]
    step = line.x0 - above.x0
    if not 0.5 * line.size <= step <= 4.0 * line.size:
        # Two one-line paragraphs in a row: the line above is indented too.
        if abs(step) > _EDGE or at < 2:
            return False
        step = line.x0 - group[at - 2].x0
        if not 0.5 * line.size <= step <= 4.0 * line.size:
            return False
    if at + 1 < len(group) and not (
        group[at + 1].x0 <= line.x0 - 0.5 * line.size or abs(group[at + 1].x0 - line.x0) <= _EDGE
    ):
        return False
    if line_is_full(above, line, page_lines) is False:
        return True
    tail = above.text.rstrip().rstrip(_CLOSERS)
    return at + 1 < len(group) and group[at + 1].x0 < line.x0 - _EDGE and (
        tail[-1:] in tuple(_SENTENCE_END)
    )


def ends_with_hard_break(
    line: VisualLine, following: VisualLine, page_lines: Sequence[VisualLine]
) -> bool:
    """Did the author end this line, rather than the margin?

    Only a line that stops well short of a known column edge counts; a ragged
    edge or a carried-down word leaves less.  A wrong "hard" would freeze a
    break the next edit should move, a wrong "soft" joins two lines, so doubt
    answers "soft" (rule D4 of ``plans/paragraph-reflow.md``).
    """
    measure = column_measure(line, page_lines)
    if measure is None or line.text.rstrip().endswith("-"):
        return False
    slack = measure - line.x1
    return slack >= max(3.0 * line.size, _first_word_width(following) + line.size)


def _merges(
    upper: _Group,
    lower: _Group,
    page_lines: Sequence[VisualLine],
    evidence: PageEvidence,
) -> bool:
    """Rule 3: is ``lower`` the continuation of ``upper``?"""
    a, b = upper.lines[-1], lower.lines[0]
    owners_a, owners_b = evidence.owner_set(a), evidence.owner_set(b)
    if _known_different(owners_a, owners_b):
        return False
    same_owner = _known_equal(owners_a, owners_b)
    if a.font != b.font and _family(a.font) != _family(b.font):
        # The dominant font of a line changes with its script; the paragraph's
        # does not.
        if not same_owner and _family(upper.source.font) != _family(lower.source.font):
            return False
    if abs(a.size - b.size) > 0.5:
        return False
    if not same_owner and (list_marker(b) is not None or _LEADER.search(a.text)):
        return False
    if (upper.in_columns or lower.in_columns) and not same_owner:
        return False
    # A short line inside one structure element is a break its author made; the
    # text keeps it as a hard break.
    if not same_owner and line_is_full(a, b, page_lines) is not True:
        return False
    step = b.baseline - a.baseline
    pitch = _pitch(upper.lines) or _pitch(lower.lines)
    if pitch is None:
        # Two one-line blocks have no pitch to compare with.
        most = SINGLE_LINE_STEP_OWNED if same_owner else SINGLE_LINE_STEP
        if not a.size <= step <= most * a.size:
            return False
        if not same_owner and a.x1 - a.x0 < _MIN_PROSE_EM * a.size:
            return False
    elif abs(step - pitch) > _PITCH * pitch:
        return False
    if not _continues_at(upper, b.x0) and not (
        same_owner and abs(b.x0 - upper.lines[0].x0) <= 4.0 * a.size
    ):
        return False
    if any(_between(rect, a, b) for rect in evidence.rects()):
        return False
    for other in page_lines:
        if other is a or other is b:
            continue
        if any(
            abs(other.baseline - line.baseline) <= 1.0
            and (other.x0 >= line.x1 or other.x1 <= line.x0)
            and abs(other.size - line.size) <= 0.5
            and min(abs(other.x0 - line.x1), abs(line.x0 - other.x1)) < 6 * line.size
            for line in (a, b)
        ):
            return False
    if not owners_a and not owners_b:
        tail = a.text.rstrip().rstrip(_CLOSERS)
        if tail[-1:] and tail[-1] in _SENTENCE_END:
            return False
    return True


def _family(font: str) -> str:
    """Family name without subset tag, style or the PostScript/Monotype tail."""
    name = re.split(r"[,\-]", font.split("+", 1)[-1], maxsplit=1)[0]
    return re.sub(r"(?:PS)?(?:MT)?$", "", name).lower()


def _pitch(lines: Sequence[VisualLine]) -> float | None:
    if len(lines) < 2:
        return None
    steps = sorted(b.baseline - a.baseline for a, b in zip(lines, lines[1:]))
    return steps[len(steps) // 2]


def _continues_at(upper: _Group, x: float) -> bool:
    if len(upper.lines) > 1:
        return abs(upper.lines[1].x0 - x) <= _EDGE
    first = upper.lines[0]
    if abs(first.x0 - x) <= _EDGE:
        return True
    marker = list_marker(first)
    return marker is not None and abs(marker[1] - x) <= _EDGE


def _between(rect: Rect, upper: VisualLine, lower: VisualLine) -> bool:
    """Does a drawing separate the two baselines (a rule, a box edge)?"""
    x0, y0, x1, y1 = rect
    if min(x1, upper.x1, lower.x1) - max(x0, upper.x0, lower.x0) <= 0:
        return False
    if y1 - y0 > 2.0:
        return upper.baseline < y0 < lower.baseline or upper.baseline < y1 < lower.baseline
    middle = (y0 + y1) / 2.0
    # An underline hugs its baseline; a separating rule stands clear of it.
    return upper.baseline + 0.3 * upper.size < middle < lower.baseline - 0.7 * lower.size


def regroup(
    paragraphs: list[EditableParagraph],
    runs: Sequence[EditableSpan],
    evidence: PageEvidence | None = None,
) -> list[EditableParagraph]:
    """Split and merge ``paragraphs`` by the visual line; recompose their text.

    Paragraphs outside the pass (rotated, right-to-left) are returned as they
    are, in their places.
    """
    evidence = evidence or PageEvidence()
    by_id = {run.span_id: run for run in runs}
    per_block = Counter(p.block_idx for p in paragraphs)
    multi_column = {block for block, count in per_block.items() if count > 1}

    page_lines: list[VisualLine] = []
    prepared: list[tuple[EditableParagraph, list[VisualLine] | None]] = []
    for paragraph in paragraphs:
        members = [by_id[rid] for rid in paragraph.run_ids if rid in by_id]
        lines = visual_lines(members) if paragraph.rotation == 0 else []
        page_lines.extend(lines)
        usable = bool(lines) and _eligible(paragraph)
        prepared.append((paragraph, lines if usable else None))

    groups: list[_Group | EditableParagraph] = []
    for paragraph, usable_lines in prepared:
        if usable_lines is None:
            groups.append(paragraph)
            continue
        columns = paragraph.block_idx in multi_column
        start = 0
        for at in range(1, len(usable_lines)):
            if _splits_before(usable_lines[start:], at - start, page_lines, evidence):
                groups.append(_Group(paragraph, usable_lines[start:at], True, columns))
                start = at
        groups.append(_Group(paragraph, usable_lines[start:], start > 0, columns))

    merged = _merge_groups(groups, page_lines, evidence)
    return _number(merged, by_id, evidence, page_lines)


def _merge_groups(
    groups: list[_Group | EditableParagraph],
    page_lines: Sequence[VisualLine],
    evidence: PageEvidence,
) -> list[_Group | EditableParagraph]:
    movable = [g for g in groups if isinstance(g, _Group)]
    movable.sort(key=lambda g: (g.lines[0].baseline, g.lines[0].x0))
    gone: set[int] = set()
    for lower in movable:
        head = lower.lines[0]
        above = [
            line
            for line in page_lines
            if line.baseline < head.baseline - 0.5 and _overlap(line, head) >= _MIN_OVERLAP
        ]
        if not above:
            continue
        nearest = max(above, key=lambda line: line.baseline)
        upper = next(
            (
                g
                for g in movable
                if g is not lower and id(g) not in gone and g.lines[-1] is nearest
            ),
            None,
        )
        if upper is None or not _merges(upper, lower, page_lines, evidence):
            continue
        # Merge into the upper group; its later continuations see the union.
        lower.lines[:0] = upper.lines
        lower.source = replace(upper.source, run_ids=list(upper.source.run_ids))
        lower.changed = True
        gone.add(id(upper))
    kept: list[_Group | EditableParagraph] = []
    for group in groups:
        if isinstance(group, _Group) and id(group) in gone:
            continue
        kept.append(group)
    return kept


# =============================================================== composition


def join_separator(upper: str, lower: str) -> str:
    """What stands between two lines of one paragraph in its text."""
    if not upper or not lower:
        return ""
    if upper[-1].isspace() or upper[-1] == "-" or lower[0].isspace():
        return ""
    # Chinese and Japanese put no space at a line end, beside Latin text either;
    # a space the producer painted there is already in ``upper``.
    if is_cjk(upper[-1]) or is_cjk(lower[0]):
        return ""
    return " "


def compose_text(lines: Sequence[LineText], hard: Sequence[bool] = ()) -> str:
    """The paragraph's text: painted white space kept, lines joined softly.

    ``hard[i]``: line ``i`` ends with a hard break, written as a newline.
    """
    out = ""
    for at, line in enumerate(lines):
        text = re.sub(r"\s+", " ", line.text)
        if at and at <= len(hard) and hard[at - 1]:
            out = out.rstrip() + "\n" + text.lstrip()
        else:
            out += join_separator(out, text) + text
    return out.strip()


def hard_breaks(
    lines: Sequence[VisualLine], page_lines: Sequence[VisualLine]
) -> list[bool]:
    """For every line but the last: does it end with a hard break?"""
    return [
        ends_with_hard_break(a, b, page_lines) for a, b in zip(lines, lines[1:])
    ]


def _line_text(line: VisualLine, evidence: PageEvidence) -> LineText:
    if evidence.line_text is not None:
        found = evidence.line_text(line)
        if found is not None and found.text.strip():
            return found
    return LineText(line.text)


def _number(
    groups: list[_Group | EditableParagraph],
    by_id: dict[str, EditableSpan],
    evidence: PageEvidence,
    page_lines: Sequence[VisualLine],
) -> list[EditableParagraph]:
    """Give every changed group the lowest free id of its first line's block."""
    taken = {
        group.paragraph_id if isinstance(group, EditableParagraph) else group.source.paragraph_id
        for group in groups
        if isinstance(group, EditableParagraph) or not group.changed
    }
    out: list[EditableParagraph] = []
    for group in groups:
        if isinstance(group, EditableParagraph):
            out.append(group)
            continue
        source = group.source
        text = compose_text(
            [_line_text(line, evidence) for line in group.lines],
            hard_breaks(group.lines, page_lines),
        )
        run_ids = [run.span_id for line in group.lines for run in line.runs]
        if not group.changed:
            # Whitespace-only runs of the block stay members of the paragraph.
            out.append(replace(source, text=text or source.text))
            continue
        first = group.lines[0].runs[0]
        page, block = source.page_idx, group.lines[0].block_idx
        number = 0
        while f"pg{page}_b{block}_p{number}" in taken:
            number += 1
        taken.add(f"pg{page}_b{block}_p{number}")
        members = [by_id[rid] for rid in run_ids]
        box = fitz.Rect(members[0].bbox)
        fonts: Counter[str] = Counter()
        colors: Counter[tuple] = Counter()
        for run in members:
            box.include_rect(run.bbox)
            weight = max(1, len(run.text.strip()))
            fonts[run.font] += weight
            colors[tuple(run.color)] += weight
        same_block = [r.line_idx for r in members if r.block_idx == block]
        out.append(
            EditableParagraph(
                paragraph_id=f"pg{page}_b{block}_p{number}",
                page_idx=page,
                block_idx=block,
                bbox=box,
                text=text,
                font=fonts.most_common(1)[0][0],
                size=float(sum(float(r.size) for r in members) / len(members)),
                color=tuple(colors.most_common(1)[0][0]),
                dir_vec=(float(first.dir_vec[0]), float(first.dir_vec[1])),
                rotation=0,
                run_ids=run_ids,
                line_start=min(same_block),
                line_end=max(same_block),
            )
        )
    return out
