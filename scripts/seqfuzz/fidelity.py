"""Does an edit in place leave the text looking as it did?  "Not jumping" as ``.agents/skills/pdf-text-fidelity`` defines
it: the font, the scale, the baseline and the start, the paint and the letter spacing stay; only the characters change.

Read from what the page draws (``get_texttrace``), not from what the app says it did.  Not seen here: a horizontal and a
vertical scale that change against each other (the trace reports one size), and what a glyph's outline looks like.  Pure."""
from __future__ import annotations

import unicodedata
from collections.abc import Iterable, Iterator
from dataclasses import dataclass

Rect = tuple[float, float, float, float]
SIZE_TOLERANCE = 0.01  # points
PLACE_TOLERANCE = 0.05  # points: a fifteenth of a pixel at 96 dpi


@dataclass(frozen=True)
class Look:
    font: str
    size: float  # as drawn, with the matrices in it
    direction: tuple[float, float]  # displayed page space
    paint: tuple  # render type, colour, opacity


@dataclass(frozen=True)
class Word:
    text: str
    box: Rect  # displayed page space, points
    look: Look | None = None  # None: read from a source that does not say
    origin: tuple[float, float] = (0.0, 0.0)


def plain(text: str) -> str:
    """``text`` as an observation spells it: compatibility forms folded (full width, ligatures), no white space."""
    return "".join(unicodedata.normalize("NFKC", text).split())


def off_by(a: Iterable[float], b: Iterable[float]) -> float:
    """The largest difference between two boxes, points or colours, number by number."""
    return max(abs(p - q) for p, q in zip(a, b))


def center_in(box: Rect, regions: Iterable[Rect]) -> bool:
    x, y = (box[0] + box[2]) / 2, (box[1] + box[3]) / 2
    return any(r[0] <= x <= r[2] and r[1] <= y <= r[3] for r in regions)


def runs(words: tuple[Word, ...], text: str, regions: tuple[Rect, ...]) -> list[tuple[Word, ...]]:
    """Every place where ``text`` is drawn in one go, character after character, with all of them inside ``regions``."""
    wanted, whole, starts = plain(text), "", {}
    for index, word in enumerate(words):
        starts[len(whole)] = index
        whole += word.text
    starts[len(whole)] = len(words)
    found, at = [], whole.find(wanted) if wanted else -1
    while at >= 0:
        first, last = starts.get(at), starts.get(at + len(wanted))
        if first is not None and last is not None and all(center_in(w.box, regions) for w in words[first:last]):
            found.append(words[first:last])
        at = whole.find(wanted, at + 1)
    return found


def _along(word: Word, way: tuple[float, float]) -> float:
    return word.origin[0] * way[0] + word.origin[1] * way[1]


def _across(word: Word, way: tuple[float, float]) -> float:
    return word.origin[1] * way[0] - word.origin[0] * way[1]


def _gaps(run: tuple[Word, ...], text: str, way: tuple[float, float]) -> list[float]:
    """The space between neighbours that the text does not separate with white space.  Upright and sideways text only."""
    if min(abs(way[0]), abs(way[1])) > 1e-3:
        return []
    apart, length = set(), 0  # the offsets in the plain text that white space precedes
    for char in unicodedata.normalize("NFKC", text):
        if char.isspace():
            apart.add(length)
        else:
            length += 1
    out, length = [], 0
    for left, right in zip(run, run[1:]):
        length += len(left.text)
        if length not in apart:
            advance = (left.box[2] - left.box[0]) * abs(way[0]) + (left.box[3] - left.box[1]) * abs(way[1])
            out.append(_along(right, way) - _along(left, way) - advance)
    return out


def _differs(old: tuple[Word, ...], old_text: str, new: tuple[Word, ...], new_text: str) -> Iterator[tuple[str, str]]:
    before, after = [w.look for w in old if w.look], [w.look for w in new if w.look]
    if len(before) != len(old) or len(after) != len(new):
        yield "EDIT_LOOK_UNREAD", "the drawn text carries no look"
        return
    if strange := {x.font for x in after} - {x.font for x in before}:
        yield "EDIT_FONT", f"{len(strange)} font(s) that the replaced text did not use"
    sizes = [x.size for x in before]
    if off := [x.size for x in after if min(abs(x.size - s) for s in sizes) > SIZE_TOLERANCE]:
        yield "EDIT_SIZE", f"{sizes[0]:.3f} pt -> {off[0]:.3f} pt"
    if {x.paint for x in after} - {x.paint for x in before}:
        yield "EDIT_PAINT", "another colour, opacity or render mode"
    way = before[0].direction
    if any(off_by(x.direction, way) > 1e-3 for x in after):
        yield "EDIT_DIRECTION", "the text runs another way"
        return
    lines = [_across(w, way) for w in old]
    if (away := max(min(abs(_across(w, way) - y) for y in lines) for w in new)) > PLACE_TOLERANCE:
        yield "EDIT_BASELINE", f"{away:.3f} pt off the baseline"
    indent = [len(t) - len(t.lstrip()) for t in (old_text, new_text)]
    if indent[0] == indent[1] and (away := abs(_along(new[0], way) - _along(old[0], way))) > PLACE_TOLERANCE:
        yield "EDIT_START", f"starts {away:.3f} pt from where it did"
    had, has = _gaps(old, old_text, way), _gaps(new, new_text, way)
    if had and has and (min(has) < min(had) - PLACE_TOLERANCE or max(has) > max(had) + PLACE_TOLERANCE):
        yield "EDIT_SPACING", f"letter gaps {min(had):.3f}..{max(had):.3f} pt -> {min(has):.3f}..{max(has):.3f} pt"


def look_changes(
    before: tuple[Word, ...], after: tuple[Word, ...], old_text: str, new_text: str,
    core: tuple[Rect, ...], region: tuple[Rect, ...],
) -> list[tuple[str, str]]:
    """(code, detail) of everything but the characters that the edit changed in the text it replaced.

    Text drawn twice (a fill, then a stroke) is compared copy by copy, both ways: neither may be lost or change."""
    old, new = runs(before, old_text, core), runs(after, new_text, region)
    if plain(old_text) not in plain(new_text):  # another copy of the same text that is still there was not replaced
        stay = {tuple(w.origin for w in run) for run in runs(after, old_text, core)}
        old = [run for run in old if tuple(w.origin for w in run) not in stay]
    there = {tuple(w.origin for w in run) for run in runs(before, new_text, region)}
    new = [run for run in new if tuple(w.origin for w in run) not in there]
    if not old or not new:
        return [("EDIT_LOOK_UNREAD", f"the {'committed' if old else 'replaced'} text is not drawn in one go")]

    def closest(pairs: Iterable[tuple[tuple[Word, ...], tuple[Word, ...]]]) -> list[tuple[str, str]]:
        return min((list(_differs(a, old_text, b, new_text)) for a, b in pairs), key=len)

    found = [d for b in new for d in closest((a, b) for a in old)] + [d for a in old for d in closest((a, b) for b in new)]
    return list({code: (code, detail) for code, detail in reversed(found)}.values())[::-1]
