"""Did the edit do what was asked and nothing else?  Read from MuPDF's trace and pixels, not from the engine.

``before`` and ``after`` are :class:`Picture` objects of one page.  Every check has a name; :func:`compare` returns the names
that failed.  Nothing here imports ``model.text_commit``: a planner and a verifier that share a mistake would agree.
"""
from __future__ import annotations

import re
import unicodedata
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, field

import fitz

SCALE, ZOOM = 2.0, 6.0
HALO = 3.0  # points around an edited box in which anti-aliasing may change
MOVE = 0.03  # points: the same place
LOOSE = 0.1  # type sizes: beyond the kerning of a pair new to the paragraph (331 measurable commits: 0.045 at most)
CHECKS = (
    "nothing_painted", "text_wrong", "neighbour_glyphs_changed", "style_changed", "glyph_shape_changed",
    "letter_spacing_changed", "first_glyph_moved", "off_baseline", "left_of_column", "off_page", "new_overlap", "pixels_outside_changed", "still_glyph_pixels_changed",
)

Box = tuple[float, float, float, float]


@dataclass(frozen=True)
class Mark:
    """One painted glyph of the page trace."""

    char: int
    gid: int
    x: float
    y: float
    box: Box
    font: str
    size: float
    color: tuple
    type: int
    direction: tuple
    step: float | None = None  # to the next glyph of the span in type sizes; None across a space or a line end
    follower: int = 0  # the character of that glyph

    @property
    def style(self) -> tuple:
        return (self.font, round(self.size, 2), self.color, self.type, self.direction)


@dataclass
class Picture:
    marks: list[Mark]
    raster: fitz.Pixmap
    zoomed: dict[Box, bytes] = field(default_factory=dict)


def _family(name: str) -> str:
    return re.sub(r"^[A-Z]{6}\+", "", name)


def marks_of(page: fitz.Page, ignore: str = "") -> list[Mark]:
    """Ink-bearing glyphs in paint order.  ``ignore``: words of a planted OCR layer, left out by their text."""
    out = []
    for span in page.get_texttrace():
        if ignore and span["type"] == 3 and ignore in "".join(chr(c[0]) for c in span["chars"] if c[0] > 0):
            continue
        color = tuple(round(v, 3) for v in span["color"] or ())
        chars = span["chars"]
        for at, (ucs, gid, origin, box) in enumerate(chars):
            if ucs > 0 and (chr(ucs).isspace() or ucs in (0x200B, 0x2060, 0xFEFF)):
                continue
            follower = chars[at + 1] if at + 1 < len(chars) else None
            direction = tuple(round(v, 4) for v in span["dir"])
            step = None
            if follower is not None and follower[0] > 0 and not chr(follower[0]).isspace() and span["size"]:
                dx, dy = follower[2][0] - origin[0], follower[2][1] - origin[1]
                if abs(dx * direction[1] - dy * direction[0]) <= 0.5:  # a span may run over a line end
                    step = (dx * direction[0] + dy * direction[1]) / span["size"]
            out.append(Mark(ucs, gid, *origin, tuple(box), _family(span["font"]), span["size"], color, span["type"], direction, step, follower[0] if step is not None else 0))
    return out


def picture(page: fitz.Page, ignore: str = "") -> Picture:
    return Picture(marks_of(page, ignore), page.get_pixmap(matrix=fitz.Matrix(SCALE, SCALE), alpha=False))


def split_marks(before: Sequence[Mark], after: Sequence[Mark]) -> tuple[list[Mark], list[Mark], list[Mark]]:
    """``(still, removed, added)``: the same glyph in the same style at the same place is still."""
    left: dict[tuple, list[Mark]] = {}
    for mark in before:
        left.setdefault((mark.char, mark.gid, mark.style), []).append(mark)
    still, added = [], []
    for mark in after:
        options = left.get((mark.char, mark.gid, mark.style), [])
        at = next((i for i, m in enumerate(options) if abs(m.x - mark.x) <= MOVE and abs(m.y - mark.y) <= MOVE), None)
        if at is None:
            added.append(mark)
        else:
            still.append(options.pop(at))
    return still, [m for rest in left.values() for m in rest], added


def _letters(text: str) -> Counter[str]:
    """Character counts with ligatures spelled out and white space gone."""
    out: Counter[str] = Counter()
    for char in text:
        spelled = unicodedata.normalize("NFKC", char) if 0xFB00 <= ord(char) <= 0xFB06 else char
        out.update(c for c in spelled if not c.isspace() and c not in "\u200b\u200c\u200d\u2060\ufeff\u00ad")
    return out


def _painted(marks: Sequence[Mark]) -> Counter[str]:
    # fill-and-stroke text (synthetic bold) is traced twice at one place; one of the two spells the text
    filled = {(m.char, round(m.x, 1), round(m.y, 1)) for m in marks if m.type != 1}
    shown = [m for m in marks if m.type != 1 or (m.char, round(m.x, 1), round(m.y, 1)) not in filled]
    return _letters("".join(chr(m.char) if m.char > 0 else "\ufffd" for m in shown))


def _spacing(paragraph: Sequence[Mark], added: Sequence[Mark], old_text: str, new_text: str) -> float | None:
    """How far, in type sizes, a new glyph's step to its neighbour leaves the range that glyph had in the paragraph.

    Many producers draw the space between words by moving on, with no space glyph.  Only the text tells such a gap from loose
    letters, so a pair counts when the text has it inside a word and never across a space.
    """
    def inside(text: str) -> set[tuple[int, int]]:
        words = text.split()
        pairs = {(ord(a), ord(b)) for word in words for a, b in zip(word, word[1:])}
        return pairs - {(ord(a[-1]), ord(b[0])) for a, b in zip(words, words[1:])}

    before, after = inside(old_text), inside(new_text)
    known: dict[tuple, list[float]] = {}
    for mark in paragraph:
        if mark.step is not None and (mark.char, mark.follower) in before:
            known.setdefault((mark.char, mark.style), []).append(mark.step)
    ranges = {key: (min(steps), max(steps)) for key, steps in known.items()}
    off = [
        max(ranges[key][0] - m.step, m.step - ranges[key][1], 0.0)
        for m in added if m.step is not None and (m.char, m.follower) in after and (key := (m.char, m.style)) in ranges
    ]
    return round(max(off), 4) if off else None


def _ink(box: Box) -> Box:
    w, h = box[2] - box[0], box[3] - box[1]
    return (box[0] + 0.1 * w, box[1] + 0.28 * h, box[2] - 0.1 * w, box[3] - 0.25 * h)


def _touch(a: Box, b: Box) -> bool:
    return min(a[2], b[2]) > max(a[0], b[0]) and min(a[3], b[3]) > max(a[1], b[1])


def _overlaps(own: Sequence[Mark], rest: Sequence[Mark], lines: Sequence[Box]) -> int:
    boxes = [_ink(m.box) for m in own]
    hull = (min(b[0] for b in boxes), min(b[1] for b in boxes), max(b[2] for b in boxes), max(b[3] for b in boxes))
    near = [b for b in (*(_ink(m.box) for m in rest), *lines) if _touch(b, hull)]
    return sum(_touch(a, b) for a in boxes for b in near)


def path_edges(page: fitz.Page, limit: int = 4000) -> list[Box]:
    """Edges of drawn paths and boxes of images, as thin rectangles."""
    out: list[Box] = []

    def edge(x0: float, y0: float, x1: float, y1: float) -> None:
        out.append((min(x0, x1) - 0.05, min(y0, y1) - 0.05, max(x0, x1) + 0.05, max(y0, y1) + 0.05))

    for drawing in page.get_drawings():
        for item in drawing["items"]:
            if item[0] == "l":
                edge(item[1].x, item[1].y, item[2].x, item[2].y)
            elif item[0] == "re":
                r = item[1]
                edge(r.x0, r.y0, r.x1, r.y0)
                edge(r.x0, r.y1, r.x1, r.y1)
                edge(r.x0, r.y0, r.x0, r.y1)
                edge(r.x1, r.y0, r.x1, r.y1)
        if len(out) > limit:
            break
    return out


def outside_difference(before: fitz.Pixmap, after: fitz.Pixmap, boxes: Sequence[Box], scale: float = SCALE) -> tuple[int, int]:
    """``(changed pixels, largest channel step)`` where no box (grown by the halo) covers the page.

    Rasters of different sizes count as wholly changed.
    """
    if (before.width, before.height, before.n) != (after.width, after.height, after.n):
        return before.width * before.height, 255
    if before.samples_mv == after.samples_mv:
        return 0, 0
    a, b, n, stride = bytes(before.samples_mv), bytes(after.samples_mv), before.n, before.stride
    spans = [
        (int((x0 - HALO) * scale), int((y0 - HALO) * scale), int((x1 + HALO) * scale) + 1, int((y1 + HALO) * scale) + 1)
        for x0, y0, x1, y1 in boxes
    ]
    changed = step = 0
    for y in range(before.height):
        row_a, row_b = a[y * stride : (y + 1) * stride], b[y * stride : (y + 1) * stride]
        if row_a == row_b:
            continue
        covered = [(x0, x1) for x0, y0, x1, y1 in spans if y0 <= y <= y1]
        for x in range(before.width):
            here, there = row_a[x * n : (x + 1) * n], row_b[x * n : (x + 1) * n]
            if here != there and not any(x0 <= x <= x1 for x0, x1 in covered):
                changed += 1
                step = max(step, *(abs(p - q) for p, q in zip(here, there)))
    return changed, step


def is_blank(raster: fitz.Pixmap, boxes: Sequence[Box], scale: float = SCALE) -> bool:
    """Does the raster show one flat colour in every box?  Then this renderer does not draw the text there."""
    for box in boxes:
        area = fitz.IRect(*(int(v * scale) for v in box)) & raster.irect
        rows = {
            bytes(raster.samples_mv[y * raster.stride + area.x0 * raster.n : y * raster.stride + area.x1 * raster.n])
            for y in range(area.y0, area.y1)
        }
        pixels = {row[i : i + raster.n] for row in rows for i in range(0, len(row), raster.n)}
        if len(pixels) > 1:
            return False
    return True


def _zoomed_changed(before: fitz.Page, after: fitz.Page, still: Sequence[Mark], moved: Sequence[Mark], limit: int = 12) -> list[int] | None:
    """At 6x, glyphs that stayed: ``[changed, largest channel step]``; ``None`` = none stands clear of the moved ones."""
    clear = [m for m in still if not any(_touch((m.box[0] - 1, m.box[1] - 1, m.box[2] + 1, m.box[3] + 1), o.box) for o in moved)]
    if not clear:
        return None
    every = max(1, len(clear) // limit)
    changed = step = 0
    for mark in clear[::every][:limit]:
        clip = fitz.Rect(mark.box) & before.rect
        if clip.is_empty:
            continue
        shots = [p.get_pixmap(matrix=fitz.Matrix(ZOOM, ZOOM), clip=clip, alpha=False).samples for p in (before, after)]
        if shots[0] != shots[1]:
            changed += 1
            step = max(step, *(abs(p - q) for p, q in zip(*shots)))
    return [changed, step]


def compare(
    before: Picture, after: Picture, old_text: str, new_text: str, runs: Sequence[tuple[float, float, float]], boxes: Sequence[Box],
    pages: tuple[fitz.Page, fitz.Page] | None = None, edges: Sequence[Box] = (),
) -> tuple[list[str], dict]:
    """``(failed checks, measurements)``.

    ``runs``: ``(x0, x1, baseline y)`` of the paragraph's runs before the edit; ``boxes``: their boxes.  They come from the
    index and say which glyphs belong to the paragraph.  ``pages``: live handles for the 6x crops.
    """
    still, removed, added = split_marks(before.marks, after.marks)
    failed: list[str] = []
    facts: dict = {"still": len(still), "removed": len(removed), "added": len(added)}

    def own(mark: Mark) -> bool:
        return any(x0 - 1.0 <= mark.x <= x1 + 1.0 and abs(mark.y - y) <= 0.5 for x0, x1, y in runs)

    if before.raster.samples_mv == after.raster.samples_mv:
        failed.append("nothing_painted")
        facts["hidden"] = "invisible" if all(m.type == 3 for m in [*removed, *added]) else "covered"
    strangers = [m for m in removed if not own(m)]
    if strangers:
        failed.append("neighbour_glyphs_changed")
        facts["strangers"] = len(strangers)
    wanted, got = _letters(new_text), _painted(added)
    wanted.subtract(_letters(old_text))
    got.subtract(_painted(removed))
    if {k: v for k, v in wanted.items() if v} != {k: v for k, v in got.items() if v}:
        failed.append("text_wrong")
    paragraph = [m for m in before.marks if own(m)]
    now = [m for m in still if own(m)] + added
    facts["glyphs"] = len(paragraph)
    if paragraph and added:
        styles = {m.style for m in paragraph}
        if any(m.style not in styles for m in added):
            failed.append("style_changed")
        # A font may hold two glyphs of one character (numerals, alternates): any of those already there will do.
        shapes: dict[tuple, set[tuple[float, float]]] = {}
        for mark in paragraph:
            shapes.setdefault((mark.char, mark.style), set()).add((mark.box[2] - mark.box[0], mark.box[3] - mark.box[1]))
        for mark in added:
            known = shapes.get((mark.char, mark.style))
            here = (mark.box[2] - mark.box[0], mark.box[3] - mark.box[1])
            if known and not any(abs(w - here[0]) <= 0.05 and abs(h - here[1]) <= 0.05 for w, h in known):
                failed.append("glyph_shape_changed")
                break
        facts["spacing"] = _spacing(paragraph, added, old_text, new_text)
        if (facts["spacing"] or 0) > LOOSE:
            failed.append("letter_spacing_changed")
        top = min(m.y for m in paragraph)
        # The highest glyph may be a superscript in mid-line: the first line is all that stands within 3/4 of its type size.
        reach = 0.75 * max(m.size for m in paragraph)
        first = min((m for m in paragraph if m.y - top <= reach), key=lambda m: m.x)
        if first in removed and not any(abs(m.x - first.x) <= MOVE and abs(m.y - first.y) <= MOVE and m.char == first.char for m in added):
            failed.append("first_glyph_moved")
        bottom = max(m.y for m in paragraph)
        lines = {round(m.y, 2) for m in paragraph}
        if any(m.y < bottom - MOVE and not any(abs(m.y - y) <= 0.05 for y in lines) for m in added):
            failed.append("off_baseline")
        if min(m.x for m in added) < min(m.x for m in paragraph) - 0.5:
            failed.append("left_of_column")
    if added:
        frame = pages[0].rect if pages else fitz.Rect(0, 0, before.raster.width / SCALE, before.raster.height / SCALE)
        if any(m.box[2] > frame.x1 + 0.5 or m.y > frame.y1 or m.x < frame.x0 - 0.5 or m.y < frame.y0 for m in added):
            failed.append("off_page")
    if paragraph and now:
        rest = [m for m in before.marks if not own(m)]
        facts["overlap"] = [_overlaps(paragraph, rest, edges), _overlaps(now, rest, edges)]
        if facts["overlap"][1] > facts["overlap"][0]:
            failed.append("new_overlap")
    facts["outside_px"], facts["outside_step"] = outside_difference(before.raster, after.raster, [*boxes, *(m.box for m in added)])
    if facts["outside_px"]:
        failed.append("pixels_outside_changed")
    if pages is not None and (added or removed):
        facts["still_6x"] = _zoomed_changed(pages[0], pages[1], [m for m in still if own(m)], [*added, *removed])
        if facts["still_6x"] and facts["still_6x"][0]:
            failed.append("still_glyph_pixels_changed")
    return failed, facts


def same_page(first: Picture, second: Picture) -> list[str]:
    """What tells two renderings of a page apart: undo, redo and reopen must return nothing."""
    out = []
    _still, removed, added = split_marks(first.marks, second.marks)
    if removed or added:
        out.append("glyphs")
    if first.raster.samples_mv != second.raster.samples_mv:
        out.append("pixels")
    return out
