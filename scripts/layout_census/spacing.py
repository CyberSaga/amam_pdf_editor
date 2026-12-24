"""Prototype of the plan's B.1 / C.2 / C.3 line arithmetic on source lines: alignment, justification share, breaks.

``looks_justified`` is the census's own geometric reading (line ends coincide while the word or character gaps differ
from line to line).  It is compared with the plan's verdict, never substituted for it.
"""
from __future__ import annotations

import statistics
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass

from scripts.layout_census.lines import NO_LINE_START, OPENING, Glyph, Line, is_cjk, script

FLUSH_PT = 0.3
EVIDENCE_PT = 0.02
MIN_LAST_LINE_PAIRS = 3


def atoms(line: Line) -> list[Glyph]:
    """The line's content without synthetic spaces: those have no glyph, so the plan has no atom for them."""
    return [g for g in line.content if not g.synthetic]


def plain_end(line: Line) -> float:
    """B.1: the advance end of the last atom before the trailing run of hang marks."""
    content = atoms(line)
    end = len(content)
    while end > 1 and content[end - 1].c in NO_LINE_START:
        end -= 1
    return content[end - 1].x1


def _is_flush(line: Line, measure: float) -> bool:
    content = atoms(line)
    start = len(content)
    while start > 1 and content[start - 1].c in NO_LINE_START:
        start -= 1
    return any(abs(g.x1 - measure) <= FLUSH_PT for g in content[start - 1 :])


def _candidate_pairs(line: Line) -> list[tuple[str, float, float]]:
    """``(class, lead-in, Tc of the left atom)`` for the pairs that may carry justification."""
    out = []
    for a, b in zip(atoms(line), atoms(line)[1:]):
        if b.space:
            continue
        if a.space:
            out.append(("space", b.x - a.x1, a.tc))
        elif is_cjk(a.c) and is_cjk(b.c):
            out.append(("cjk", b.x - a.x1, a.tc))
    return out


def plan_justification(lines: Sequence[Line]) -> tuple[bool, list[str]]:
    """B.1's verdict and every condition that fails (``(1)`` .. ``(4)`` of the plan, and the missing baseline)."""
    if len(lines) < 2:
        return False, ["one_line"]
    base: dict[str, tuple[float, float]] = {}
    last = _candidate_pairs(lines[-1])
    for name in ("space", "cjk"):
        pairs = [p for p in last if p[0] == name]
        if len(pairs) >= MIN_LAST_LINE_PAIRS:
            base[name] = (statistics.median(p[1] for p in pairs), statistics.median(p[2] for p in pairs))
    failed: list[str] = []
    all_pairs = [_candidate_pairs(line) for line in lines[:-1]]
    if not any(all_pairs):
        failed.append("no_candidate_pair")
    elif not base:
        failed.append("no_last_line_baseline")
    measure = max(plain_end(line) for line in lines)
    if not all(_is_flush(line, measure) for line in lines[:-1]):
        failed.append("not_flush")
    evidence = with_pairs = 0
    even = True
    for line, pairs in zip(lines, all_pairs):
        widen = [(lead - base[name][0], lead - base[name][0] - (tc - base[name][1])) for name, lead, tc in pairs if name in base]
        if not widen:
            continue
        with_pairs += 1
        share = max(0.0, statistics.fmean(w for w, _r in widen))
        evidence += share > EVIDENCE_PT and any(r > EVIDENCE_PT for _w, r in widen)
        even = even and min(w for w, _r in widen) >= share - 0.05 * line.size
    if with_pairs and (evidence < 1 or 2 * evidence < with_pairs):
        failed.append("no_widening_evidence")
    if not even:
        failed.append("uneven_spread")
    return not failed, failed


def _word_gaps(line: Line) -> list[float]:
    """Ink-to-ink word gaps, whatever makes them (a space glyph, a kern, a new show)."""
    gaps: list[float] = []
    previous: Glyph | None = None
    pending = False
    for glyph in line.content:
        if glyph.space:
            pending = True
            continue
        if previous is not None and pending:
            gaps.append(glyph.x - previous.x1)
        previous, pending = glyph, False
    return gaps


def _tight_cjk_gaps(line: Line) -> list[float]:
    content = line.content
    return [b.x - a.x1 for a, b in zip(content, content[1:]) if is_cjk(a.c) and is_cjk(b.c)]


def looks_justified(lines: Sequence[Line]) -> bool:
    if len(lines) < 3:
        return False
    body, size = lines[:-1], lines[0].size
    ends = [line.x1 for line in body]
    # Protruding punctuation (margin kerning, optical margins) moves an end by up to a mark's width.
    if statistics.median(ends) - min(ends) > 0.1 * size or max(ends) - statistics.median(ends) > 0.6 * size:
        return False
    for gaps in (_word_gaps, _tight_cjk_gaps):
        means = [statistics.fmean(g) for g in map(gaps, body) if len(g) >= 2]
        if len(means) >= 2 and max(means) - min(means) > 0.02 * size:
            return True
    return False


def space_carrier(lines: Sequence[Line]) -> str:
    """How the paragraph makes its word spaces: glyphs, gaps without a glyph, both, or none."""
    kinds = Counter(g.synthetic for line in lines for g in line.content if g.space)
    if not kinds:
        return "none"
    if kinds[True] and kinds[False]:
        return "mixed" if min(kinds.values()) > 0.05 * sum(kinds.values()) else ("gap" if kinds[True] > kinds[False] else "glyph")
    return "gap" if kinds[True] else "glyph"


def break_kind(line: Line, following: Line) -> str:
    """What sits at a source line break: decides A.6's join and whether B.1 has an opportunity there."""
    if line.glyphs[-1].space and not line.glyphs[-1].synthetic:
        return "space_glyph"
    a, b = line.content[-1].c, following.content[0].c
    if a in "-‐­":
        return "hyphen"
    left, right = script(a), script(b)
    if "hangul" in (left, right):
        return "hangul_no_space"
    if left == right == "cjk" or (is_cjk(a) and is_cjk(b)):
        return "cjk_cjk"
    if is_cjk(a) != is_cjk(b):
        return "cjk_latin_no_space"
    return "latin_no_space"


def _opportunity(a: Glyph, b: Glyph) -> bool:
    """B.1 opportunity and C.3 legal break between two neighbouring glyphs of one line."""
    if b.space or b.c in NO_LINE_START:
        return False
    if a.space:
        return True
    return is_cjk(a.c) and is_cjk(b.c) and a.c not in OPENING


def first_unit(line: Line) -> float:
    """Natural width of the first C.3 unit of the line (its trailing space is not counted)."""
    content = line.content
    width = content[0].x1 - content[0].x
    for a, b in zip(content, content[1:]):
        if _opportunity(a, b):
            break
        if not b.space:
            width += (b.x - a.x1 if not a.space else 0.0) + b.x1 - b.x
    return width


@dataclass(frozen=True)
class GreedyCheck:
    """C.3 against the producer's own breaks, for the non-last lines of one paragraph."""

    breaks: int
    early_as_spaced: int  # the next unit fits at the source spacing: D4 calls this a hard break
    early_natural: int  # it fits once a justified line is set back to the last line's word gap
    compressed: int  # the line at natural gaps is wider than the measure


def greedy_check(lines: Sequence[Line], *, justified: bool) -> GreedyCheck:
    measure = max(plain_end(line) for line in lines)
    natural_gap = None
    last_gaps = _word_gaps(lines[-1])
    if justified and last_gaps:
        natural_gap = statistics.median(last_gaps)
    early = natural = compressed = 0
    for line, following in zip(lines, lines[1:]):
        kind = break_kind(line, following)
        joint = 0.0 if kind in ("cjk_cjk", "hyphen") else (natural_gap or 0.25 * line.size)
        unit = first_unit(following)
        early += line.x1 + joint + unit <= measure + FLUSH_PT
        if natural_gap is not None:
            gaps = _word_gaps(line)
            end = line.x1 - sum(gaps) + natural_gap * len(gaps)
            natural += end + joint + unit <= measure + FLUSH_PT
            compressed += end > measure + FLUSH_PT
    return GreedyCheck(len(lines) - 1, early, natural, compressed)


def alignment(lines: Sequence[Line], body_start: float, labelled: bool, column_starts: Sequence[float]) -> tuple[bool, str]:
    """B.1 left anchoring: ``(admitted, shape)``."""
    if len(lines) == 1:
        return True, "one_line"
    starts = [line.x0 for line in lines[1:]]
    if max(starts) - min(starts) > FLUSH_PT:
        spread = _spread([(line.x0 + line.x1) / 2 for line in lines])
        if spread <= 1.0:
            return False, "centred"
        if _spread([line.x1 for line in lines]) <= 1.0:
            return False, "right_aligned"
        return False, "continuation_starts_differ"
    if abs(body_start - starts[0]) > 0.5:
        if _spread([(line.x0 + line.x1) / 2 for line in lines]) <= 0.5:
            return False, "centred"
        if _spread([line.x1 for line in lines]) <= 0.5:
            return False, "ends_agree"
    shape = "flush" if abs(body_start - starts[0]) <= 0.5 else ("first_line_indent" if body_start > starts[0] else "hanging")
    if len(lines) == 2 and not labelled and abs(starts[0] - lines[0].x0) > FLUSH_PT and not any(
        abs(starts[0] - x) <= FLUSH_PT for x in column_starts
    ):
        return False, "two_lines_unproven"
    return True, shape


def _spread(values: Sequence[float]) -> float:
    return max(values) - min(values)
