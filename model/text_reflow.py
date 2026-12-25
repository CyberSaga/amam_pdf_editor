"""Line breaking and spacing for a paragraph re-set in its own fonts.

Pure arithmetic: no document, no PyMuPDF, no Qt.  Design part C.3 of
``plans/paragraph-grouping-reflow.md`` (as revised in
``plans/a2-decisions.md``).  The planner and the verifier both call the
functions here, so there is one definition of "fits", "hangs", "share" and
"gap"; ``test_scripts/test_a2_text_reflow.py`` holds a second, independent
implementation that must agree on random input.

Vocabulary
----------
* **Token**: one glyph of the paragraph in reading order.
* **Content** of a line: its tokens up to the last one that is not white space.
  White space after the content hangs: it is placed, never counted.
* **Natural width**: the content's advances plus the lead of every content
  token but the first.
* **Unit**: the tokens from one legal break to the next.
* **Hanging**: one closing mark may stand past the right edge when it would
  otherwise start the next line and there is room for its ink (owner decision
  2026-11-15).
"""
from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass

#: A line may exceed the measure by this much: the producer's own rounding.
FIT_TOLERANCE = 0.3
#: A justified line whose gaps would open by more than this share of an em
#: stays ragged.
MAX_SHARE_EM = 0.5

#: Marks that never start a line.
NO_LINE_START = frozenset("、。，．：；！？）」』】〕〉》｝］”’" + "﹐﹑﹒﹔﹕﹖﹗…‥,.;:!?)]}%‰℃°")
#: Marks that never end a line.
NO_LINE_END = frozenset("（「『【〔〈《｛［“‘([{")
#: The marks that may hang.  Full-width marks and closing quotes only: Latin
#: producers do not hang ``.`` or ``,``, they carry the whole word.
HANG_MARKS = frozenset("、。，．：；！？）」』】〕〉》｝］”’")


@dataclass(frozen=True)
class Token:
    """One glyph as the breaker sees it (all lengths in points)."""

    key: int
    text: str
    advance: float
    lead: float = 0.0
    size: float = 0.0
    #: Right edge of the glyph's ink measured from its origin.
    ink_right: float = 0.0
    space: bool = False
    #: A line may start at this token (before the line-start / line-end rules).
    opportunity: bool = False
    #: The gap in front of this token takes the line's justification share.
    share: bool = False
    #: A hard break stands in front of this token.
    hard: bool = False


@dataclass(frozen=True)
class Frame:
    """The measure of the paragraph: right edge, room past it, alignment."""

    right: float
    hang_room: float = 0.0
    justified: bool = False


@dataclass(frozen=True)
class LineSpan:
    """Tokens ``[start, end)`` of one laid-out line."""

    start: int
    end: int
    last_of_segment: bool


class UnbreakableOverflow(ValueError):
    """One unit is wider than the line it must stand on."""


def content_end(tokens: Sequence[Token], start: int, end: int) -> int:
    """The index just past the last token that is not white space."""
    while end > start and tokens[end - 1].space:
        end -= 1
    return end


def natural_width(tokens: Sequence[Token], start: int, end: int) -> float:
    """Natural width of ``[start, end)``, trailing white space not counted."""
    stop = content_end(tokens, start, end)
    if stop <= start:
        return 0.0
    width = sum(t.advance for t in tokens[start:stop])
    return width + sum(t.lead for t in tokens[start + 1 : stop])


def line_em(tokens: Sequence[Token], start: int, end: int) -> float:
    """The font size carried by most of the content (the larger on a tie)."""
    counts: dict[float, int] = {}
    for token in tokens[start : content_end(tokens, start, end)]:
        counts[token.size] = counts.get(token.size, 0) + 1
    if not counts:
        return 0.0
    most = max(counts.values())
    return max(size for size, count in counts.items() if count == most)


def is_hang_mark(token: Token) -> bool:
    return token.text in HANG_MARKS


def body_end(tokens: Sequence[Token], start: int, end: int) -> int:
    """Content end without a final hang mark.

    A mark that is the only token, or that stands after white space, does not
    hang: past the edge it would no longer touch the text it closes.
    """
    stop = content_end(tokens, start, end)
    if (
        stop - start >= 2
        and is_hang_mark(tokens[stop - 1])
        and not tokens[stop - 2].space
    ):
        return stop - 1
    return stop


def trailing_mark_start(tokens: Sequence[Token], start: int, end: int) -> int:
    """Where the run of hang marks that ends the content begins.

    A line made of marks only keeps its first token as text.
    """
    stop = content_end(tokens, start, end)
    at = stop
    while at > start + 1 and is_hang_mark(tokens[at - 1]):
        at -= 1
    return at


def break_is_legal(tokens: Sequence[Token], at: int) -> bool:
    """May a line start at token ``at``?"""
    if at <= 0 or at >= len(tokens):
        return False
    token = tokens[at]
    if token.hard:
        return True
    if not token.opportunity or token.space:
        return False
    if token.text[:1] in NO_LINE_START:
        return False
    before = at - 1
    while before >= 0 and tokens[before].space:
        before -= 1
    return not (before >= 0 and tokens[before].text[-1:] in NO_LINE_END)


def line_share(
    tokens: Sequence[Token],
    start: int,
    end: int,
    available: float,
    justified: bool,
    last_of_segment: bool,
    hanging: bool = False,
) -> float:
    """What every share pair of the line gains so that the line ends at the edge."""
    if not justified or last_of_segment:
        return 0.0
    stop = body_end(tokens, start, end) if hanging else content_end(tokens, start, end)
    pairs = sum(1 for t in tokens[start + 1 : stop] if t.share)
    if pairs == 0:
        return 0.0
    slack = max(0.0, available - natural_width(tokens, start, stop))
    share = slack / pairs
    return share if share <= MAX_SHARE_EM * line_em(tokens, start, end) else 0.0


def line_hangs(
    tokens: Sequence[Token],
    start: int,
    end: int,
    available: float,
    frame: Frame,
    last_of_segment: bool,
) -> bool:
    """Does the line's final mark stand past the right edge?"""
    stop = content_end(tokens, start, end)
    body = body_end(tokens, start, end)
    if body == stop:
        return False
    if natural_width(tokens, start, stop) <= available + FIT_TOLERANCE:
        return False
    body_width = natural_width(tokens, start, body)
    if body_width > available + FIT_TOLERANCE:
        return False
    mark = tokens[stop - 1]
    share = line_share(
        tokens, start, end, available, frame.justified, last_of_segment, hanging=True
    )
    base = 0.0 if share > 0.0 else body_width - available
    extra = share if mark.share else 0.0
    reach = base + mark.lead + extra + max(mark.advance, mark.ink_right)
    return reach <= frame.hang_room


def _fits(
    tokens: Sequence[Token],
    start: int,
    end: int,
    available: float,
    frame: Frame,
    last_of_segment: bool,
) -> bool:
    if natural_width(tokens, start, end) <= available + FIT_TOLERANCE:
        return True
    return line_hangs(tokens, start, end, available, frame, last_of_segment)


def segment_end(tokens: Sequence[Token], start: int) -> int:
    """End of the segment that holds ``start``: the next hard break."""
    at = start + 1
    while at < len(tokens) and not tokens[at].hard:
        at += 1
    return at


def units(tokens: Sequence[Token], start: int, end: int) -> list[tuple[int, int]]:
    """Legal-break units of ``[start, end)``."""
    cuts = [start]
    cuts.extend(at for at in range(start + 1, end) if break_is_legal(tokens, at))
    cuts.append(end)
    return list(zip(cuts, cuts[1:]))


def break_lines(
    tokens: Sequence[Token],
    start: int,
    end: int,
    available: Callable[[int], float],
    frame: Frame,
    first_line: int = 0,
) -> list[LineSpan]:
    """Greedy first fit over the units of one segment.

    ``available(i)`` is the width of the segment's line ``i``; the first line
    produced here is ``first_line``.  Raises :class:`UnbreakableOverflow` when
    a unit does not fit a line of its own.
    """
    pieces = units(tokens, start, end)
    has_content = [content_end(tokens, a, b) > a for a, b in pieces]
    lines: list[LineSpan] = []
    line_start = start
    number = first_line
    for index, (a, b) in enumerate(pieces):
        last = not any(has_content[index + 1 :])
        if _fits(tokens, line_start, b, available(number), frame, last):
            continue
        if not has_content[index]:
            continue  # white space never starts a line: it hangs on this one
        if a == line_start:
            raise UnbreakableOverflow(tokens[a].text)
        lines.append(LineSpan(line_start, a, False))
        number += 1
        line_start = a
        if not _fits(tokens, a, b, available(number), frame, last):
            raise UnbreakableOverflow(tokens[a].text)
    lines.append(LineSpan(line_start, end, True))
    return lines


def place_line(
    tokens: Sequence[Token],
    line: LineSpan,
    anchor: float,
    frame: Frame,
) -> tuple[list[float], float]:
    """x of every token of the line, and the share its gaps received."""
    available = frame.right - anchor
    hanging = line_hangs(
        tokens, line.start, line.end, available, frame, line.last_of_segment
    )
    share = line_share(
        tokens,
        line.start,
        line.end,
        available,
        frame.justified,
        line.last_of_segment,
        hanging,
    )
    stop = content_end(tokens, line.start, line.end)
    xs: list[float] = []
    x = anchor
    for at in range(line.start, line.end):
        token = tokens[at]
        if at > line.start:
            x += token.lead
            if token.share and at < stop:
                x += share
        xs.append(x)
        x += token.advance
    return xs, share


# ============================================================ source layout


@dataclass(frozen=True)
class SourceLine:
    """One line of the source paragraph as measured on the page.

    ``leads`` are the measured gaps, producer justification included; the
    first entry is unused.
    """

    start: int
    end: int
    x0: float
    last_of_segment: bool


@dataclass(frozen=True)
class ShareEvidence:
    """What the source says about justification (design part B.1)."""

    justified: bool
    baselines: dict[str, float]
    line_shares: tuple[float, ...]


#: A gap this much wider than the class baseline is evidence of widening.
_WIDEN_EPS = 0.02
#: No gap of a justified line may be narrower than its share by more than this.
_EVEN_SPREAD_EM = 0.05
#: Two lines are widened differently when their mean gaps differ by this much.
_VARY = 0.05
#: A class needs this many pairs on last lines before it has a baseline.
_MIN_BASELINE_PAIRS = 3


def _median(values: Sequence[float]) -> float:
    ordered = sorted(values)
    middle = len(ordered) // 2
    if len(ordered) % 2:
        return ordered[middle]
    return (ordered[middle - 1] + ordered[middle]) / 2.0


def detect_justification(
    tokens: Sequence[Token],
    lines: Sequence[SourceLine],
    classes: Sequence[str | None],
    tracking: Sequence[float],
    right: float,
) -> ShareEvidence:
    """Decide whether the producer justified the paragraph.

    ``classes[i]`` names the class of the gap in front of token ``i``
    (``"cjk"``, ``"space"``, ``"gap"`` or ``None``) and ``tracking[i]`` is the
    character spacing in force inside that gap.  Every doubt answers "ragged":
    a ragged answer keeps the producer's gaps, a wrong "justified" would
    stretch them.
    """

    def pairs(line: SourceLine) -> list[int]:
        stop = content_end(tokens, line.start, line.end)
        return [i for i in range(line.start + 1, stop) if classes[i] is not None]

    pool: dict[str, list[int]] = {}
    for line in lines:
        if line.last_of_segment:
            for i in pairs(line):
                pool.setdefault(classes[i] or "", []).append(i)
    base = {
        name: _median([tokens[i].lead for i in found])
        for name, found in pool.items()
        if len(found) >= _MIN_BASELINE_PAIRS
    }
    base_tracking = {
        name: _median([tracking[i] for i in pool[name]]) for name in base
    }
    for name in ("cjk", "space"):
        if name not in base and _varies(name, lines, pairs, tokens, classes):
            # The last line is too short to show the plain gap.  A glyph's own
            # advance is the plain gap when the widening differs from line to
            # line: tracking is one value for the whole paragraph.
            base[name] = base_tracking[name] = 0.0

    ragged = ShareEvidence(False, base, tuple(0.0 for _ in lines))
    inner = [line for line in lines if not line.last_of_segment]
    if not inner or not base:
        return ragged

    shares: list[float] = []
    with_pairs = evidence = 0
    for line in lines:
        usable = [i for i in pairs(line) if classes[i] in base]
        if line.last_of_segment or not usable:
            shares.append(0.0)
        else:
            widen = [tokens[i].lead - base[classes[i] or ""] for i in usable]
            share = max(0.0, sum(widen) / len(widen))
            shares.append(share)
            with_pairs += 1
            unexplained = any(
                w - (tracking[i] - base_tracking[classes[i] or ""]) > _WIDEN_EPS
                for i, w in zip(usable, widen)
            )
            if share > _WIDEN_EPS and unexplained:
                evidence += 1
            em = line_em(tokens, line.start, line.end)
            if min(widen) < share - _EVEN_SPREAD_EM * em:
                return ragged
        if not line.last_of_segment and not _is_flush(tokens, line, right):
            return ragged
    if with_pairs == 0 or evidence == 0 or evidence * 2 < with_pairs:
        return ragged
    return ShareEvidence(True, base, tuple(shares))


def _varies(
    name: str,
    lines: Sequence[SourceLine],
    pairs: Callable[[SourceLine], list[int]],
    tokens: Sequence[Token],
    classes: Sequence[str | None],
) -> bool:
    """Do the inner lines widen the gaps of one class by different amounts?"""
    means = []
    for line in lines:
        found = [tokens[i].lead for i in pairs(line) if classes[i] == name]
        if found and not line.last_of_segment:
            means.append(sum(found) / len(found))
    return len(means) >= 2 and min(means) >= 0.0 and max(means) - min(means) > _VARY


def _is_flush(tokens: Sequence[Token], line: SourceLine, right: float) -> bool:
    """Does the line end at the measure, by its text or by a closing mark?"""
    stop = content_end(tokens, line.start, line.end)
    first_mark = trailing_mark_start(tokens, line.start, line.end)
    for at in range(first_mark, stop + 1):
        width = natural_width(tokens, line.start, at)
        if abs(line.x0 + width - right) <= FIT_TOLERANCE:
            return True
    return False


def plain_end(tokens: Sequence[Token], line: SourceLine) -> float:
    """Right end of the line's text, its trailing marks set aside."""
    stop = trailing_mark_start(tokens, line.start, line.end)
    return line.x0 + natural_width(tokens, line.start, stop)
