"""Prototype of plan part A (A.1-A.4): split and merge today's index paragraphs from geometry and owner evidence.

Interpretations the plan leaves open are named here so a reader can change them: the measure of a hard break is the
column measure, or the widest line of a paragraph of three or more lines; the "successor pattern" of D4 is read as
"line i+1 is indented against line i and line i+2 returns to line i's start".
"""
from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field

from scripts.layout_census.lines import (
    Line,
    column_measure,
    ends_sentence,
    first_word_width,
    font_family,
    fullness,
    marker_class,
    x_overlap,
)

Barrier = Callable[[Line, Line], bool]


@dataclass
class Group:
    lines: list[Line]
    today: set[str] = field(default_factory=set)  # paragraph ids of today's index it was built from


@dataclass
class PageLines:
    """The page's horizontal left-to-right lines with their measures (each measure is computed once)."""

    lines: list[Line]
    measures: dict[int, float | None] = field(default_factory=dict)

    def measure(self, line: Line) -> float | None:
        key = id(line)
        if key not in self.measures:
            self.measures[key] = column_measure(line, self.lines)
        return self.measures[key]


def hard_break(page: PageLines, lines: Sequence[Line], i: int) -> bool:
    """D4 for line ``i`` of a paragraph (the last line always is one)."""
    if i + 1 >= len(lines):
        return True
    line, following = lines[i], lines[i + 1]
    if line.content[-1].c in "-‐":
        return False
    measure = page.measure(line)
    if measure is None and len(lines) >= 3:
        measure = max(other.x1 for other in lines)
    if measure is not None and measure - line.x1 >= first_word_width(following) + 0.25 * line.size:
        return True
    indented = following.x0 - line.x0 > 0.5 * line.size
    return indented and i + 2 < len(lines) and abs(lines[i + 2].x0 - line.x0) <= 1.0


def split_reason(page: PageLines, lines: Sequence[Line], start: int, i: int, owners: bool) -> str | None:
    """A.2: why a paragraph that starts at ``start`` is cut before line ``i``, or None."""
    first, previous, line = lines[start], lines[i - 1], lines[i]
    broken = hard_break(page, lines, i - 1)
    marker = marker_class(line) or ("label" if owners and line.label_tag else None)
    if marker is not None and line.x0 <= first.x0 + 1.0:
        if broken or fullness(previous, line, page.measure(previous)) == "short":
            return "marker_after_short_line"
        if marker_class(first) == marker and abs(first.x0 - line.x0) <= 1.0:
            return "sibling_marker"
    if owners and previous.owners and line.owners and not (previous.owners & line.owners):
        return "owner"
    if broken and abs(line.x0 - previous.x0) > 1.0:
        shares_centre = abs((line.x0 + line.x1) - (previous.x0 + previous.x1)) / 2 <= 1.0
        same_owner = owners and bool(previous.owners) and previous.owners == line.owners
        if not shares_centre and abs(line.x1 - previous.x1) > 1.0 and not same_owner:
            return "indent_after_hard_break"
    return None


def _pitch(lines: Sequence[Line]) -> float | None:
    steps = sorted(b.y - a.y for a, b in zip(lines, lines[1:]))
    return steps[len(steps) // 2] if steps else None


def merge_refusal(page: PageLines, above: Group, below: Group, owners: bool, barrier: Barrier) -> str | None:
    """A.3: the first condition that keeps ``below`` out of ``above``, or None when they merge."""
    last, first = above.lines[-1], below.lines[0]
    if font_family(last.font) != font_family(first.font):
        return "font_family"
    if abs(last.size - first.size) > 0.5:
        return "size"
    if marker_class(first) is not None:
        return "marker"
    last_owners = last.owners if owners else frozenset()
    first_owners = first.owners if owners else frozenset()
    same_owner = bool(last_owners) and last_owners == first_owners
    state = fullness(last, first, page.measure(last))
    if state == "short" or (state == "unknown" and not same_owner):
        return f"last_line_{state}"
    step = first.y - last.y
    pitch = _pitch(above.lines) or _pitch(below.lines)
    if pitch is None:
        if not (last.size <= step <= 2.0 * last.size and same_owner):
            return "two_single_lines"
    elif abs(step - pitch) > 0.05 * pitch:
        return "pitch"
    continuation = above.lines[1].x0 if len(above.lines) > 1 else above.lines[0].x0
    if abs(first.x0 - continuation) > 1.0 and not (len(above.lines) == 1 and _after_marker(above.lines[0], first.x0)):
        return "indent"
    if barrier(last, first):
        return "drawing_between"
    for other in page.lines:
        for line in (last, first):
            if other is not line and abs(other.y - line.y) <= 0.3 * line.size and (other.x0 >= line.x1 or other.x1 <= line.x0):
                return "same_baseline_sibling"
    if last_owners and first_owners and not (last_owners & first_owners):
        return "owner"
    if not last_owners and not first_owners and ends_sentence(last):
        return "sentence_end"
    return None


def _after_marker(line: Line, x: float) -> bool:
    if marker_class(line) is None:
        return False
    content = line.content
    for prev, glyph in zip(content, content[1:]):
        if not glyph.space and (prev.space or glyph.x - prev.x1 >= 0.5 * line.size):
            return abs(glyph.x - x) <= 1.0
    return False


def closest_above(groups: Sequence[Group], line: Line) -> Group | None:
    best: tuple[float, Group] | None = None
    for group in groups:
        for other in group.lines:
            if other.y < line.y - 0.01 and x_overlap(other, line) >= 0.5 and (best is None or other.y > best[0]):
                best = (other.y, group)
    return best[1] if best else None


@dataclass
class Regrouped:
    groups: list[Group]
    splits: dict[str, int] = field(default_factory=dict)
    refusals: dict[str, int] = field(default_factory=dict)
    merges: int = 0


def regroup(page: PageLines, today: dict[str, list[Line]], frozen: set[str], *, owners: bool, barrier: Barrier) -> Regrouped:
    """Apply A.2 then A.3 to today's paragraphs; ``frozen`` ids (cell-split blocks) pass through unchanged."""
    result = Regrouped(groups=[])
    pieces: list[Group] = []
    for para_id, lines in today.items():
        start = 0
        if para_id not in frozen:
            for i in range(1, len(lines)):
                reason = split_reason(page, lines, start, i, owners)
                if reason is not None:
                    result.splits[reason] = result.splits.get(reason, 0) + 1
                    pieces.append(Group(list(lines[start:i]), {para_id}))
                    start = i
        pieces.append(Group(list(lines[start:]), {para_id}))
    pieces.sort(key=lambda g: (g.lines[0].y, g.lines[0].x0))
    for piece in pieces:
        target = None if piece.today & frozen else closest_above(result.groups, piece.lines[0])
        if target is not None and not target.today & frozen:
            refusal = merge_refusal(page, target, piece, owners, barrier)
            if refusal is None:
                target.lines.extend(piece.lines)
                target.today |= piece.today
                result.merges += 1
                continue
            result.refusals[refusal] = result.refusals.get(refusal, 0) + 1
        result.groups.append(piece)
    return result
