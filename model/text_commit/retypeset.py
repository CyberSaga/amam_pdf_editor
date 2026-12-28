"""Tier 2R: re-set an edited paragraph in its own fonts.

Design part C of ``plans/paragraph-grouping-reflow.md`` as revised in
``plans/a2-decisions.md``.  The unit of rewriting is ONE show operator.  Every
glyph stays in the operator that painted it and an inserted glyph joins its
neighbour's, so marked content, clip, colour, render mode and paint order are
the source's own and cannot change; only positions, and the glyphs the user
typed, are new.

``plan_retypeset`` is read-only.  ``verify_retypeset`` reads a patched copy and
says whether it paints exactly what was planned and nothing else changed.
Neither knows the model, the index or Qt.
"""
from __future__ import annotations

import difflib
import hashlib
import logging
from collections import Counter
from collections.abc import Mapping, Sequence, Set
from dataclasses import dataclass, replace
from typing import Any

import fitz

from model.paragraph_grouping import is_cjk
from model.text_commit.cid_fonts import CidCapabilityFailure
from model.text_commit.dto import RejectReason, StreamReplacement
from model.text_commit.fonts import DocumentFontRegistry, FontCapability
from model.text_commit.inspect import read_page_streams
from model.text_commit.page_pass import PagePass, Rect, ShowRecord, build_page_pass
from model.text_commit.paragraph_source import (
    BindRefusal,
    GlyphAtom,
    ParagraphSource,
    atom_class,
    font_size,
    is_opportunity,
)
from model.text_commit.same_face import FaceProgram, Proof, face_name, read_face, same_face
from model.text_commit.patch import PatchSet
from model.text_reflow import (
    Frame,
    LineSpan,
    SourceLine,
    Token,
    UnbreakableOverflow,
    break_is_legal,
    break_lines,
    natural_width,
    place_line,
    units,
)

logger = logging.getLogger(__name__)

#: A glyph that moved less than this (points) did not move.
#: Refusals that only say the encoding was not understood; the font's own
#: /Widths are read all the same.
_ENCODING_UNKNOWN = (
    RejectReason.FONT_CUSTOM_DIFFERENCES, RejectReason.FONT_UNSUPPORTED_ENCODING
)
_STILL = 1e-4
#: Planned and painted origin agree within this (points).
_PLACE_TOL = 0.02
#: Ink of a line around its baseline, in type sizes: above, below.
_ABOVE, _BELOW = 0.80, 0.22
_RASTER_SCALE = 2.0
_RASTER_HALO = 3.0
#: Baseline steps this close to the line pitch are the line pitch.
_PITCH_NOISE = 0.05


class ReflowDoesNotFit(BindRefusal):
    """The paragraph would run into what lies below it."""

    def __init__(self, detail: str) -> None:
        super().__init__("reflow_does_not_fit", detail)


@dataclass(frozen=True)
class PlannedGlyph:
    """One glyph of the re-set paragraph (user space)."""

    text: str
    code: bytes
    font: str
    advance: float
    size: float
    x: float
    y: float
    home: int  # the show that paints it
    line: int
    source: int | None  # atom index; None = typed
    gid: int | None


@dataclass(frozen=True)
class RetypesetPlan:
    """What to write, and what the page must look like afterwards."""

    new_text: str
    glyphs: tuple[PlannedGlyph, ...]
    touched: tuple[int, ...]
    patchset: PatchSet
    #: Page-space area the edit may repaint.
    band: Rect
    lines_after: int
    #: Baselines of the lines after the edit (user space).
    baselines: tuple[float, ...]


@dataclass(frozen=True)
class _Item:
    """One glyph of the new text before it has a place."""

    text: str
    code: bytes
    font: str
    advance: float
    size: float
    home: int
    rise: float
    lead: float
    space: bool
    label: bool
    before: str
    line: int
    source: int | None
    gid: int | None
    hard: bool = False


# ================================================================= edit mapping


def map_edit(old: str, new: str, caret: int | None = None) -> list[int | None]:
    """For every character of ``new`` its offset in ``old``, or ``None``.

    An insertion inside repeated text can sit in several places; ``caret`` (the
    offset in ``new`` right after the typed text) picks the one the user made.
    """
    grown = len(new) - len(old)
    if caret is not None and grown > 0 and grown <= caret <= len(new):
        at = caret - grown
        if new[:at] == old[:at] and new[caret:] == old[at:]:
            return [*range(at), *([None] * grown), *range(at, len(old))]
    head = 0
    while head < min(len(old), len(new)) and old[head] == new[head]:
        head += 1
    tail = 0
    while tail < min(len(old), len(new)) - head and old[-1 - tail] == new[-1 - tail]:
        tail += 1
    out: list[int | None] = [None] * len(new)
    out[:head] = range(head)
    if tail:
        out[len(new) - tail :] = range(len(old) - tail, len(old))
    middle_old, middle_new = old[head : len(old) - tail], new[head : len(new) - tail]
    matcher = difflib.SequenceMatcher(None, middle_old, middle_new, autojunk=False)
    for block in matcher.get_matching_blocks():
        for at in range(block.size):
            out[head + block.b + at] = head + block.a + at
    return out


# ================================================================ glyph supply


def _script(char: str) -> str:
    return "cjk" if is_cjk(char) else "other"


class GlyphsMissing(BindRefusal):
    """No font of the page can write these ``(font of the page, character)``."""

    def __init__(self, missing: Sequence[tuple[str, str]]) -> None:
        super().__init__(
            "glyph_unavailable", " ".join(sorted({f"U+{ord(c):04X}" for _f, c in missing}))
        )
        self.missing = tuple(missing)


class _Fonts:
    """Codes for typed characters, from fonts the page already has.

    A character is set in the face its neighbours are set in: from that very
    font, from another subset of the same face (``same_face``), or from the
    glyphs the caller added out of that very face (``donors``).  There is no
    other choice: any other font would change the look without a word.
    """

    def __init__(
        self,
        doc: fitz.Document,
        analysis: PagePass,
        source: ParagraphSource,
        capabilities: dict[str, FontCapability],
        donors: Mapping[str, str],
    ) -> None:
        self._doc = doc
        #: ``{font of the page: the font added for characters it lacks}``.
        self._donors = donors
        self._stands_for = {new: font for font, new in donors.items()}
        self.missing: list[tuple[str, str]] = []
        self._analysis = analysis
        self._capabilities = capabilities
        self._programs: dict[str, FaceProgram | None] = {}
        self._subsets: dict[str, tuple[tuple[str, Proof], ...]] = {}
        self._painted: dict[tuple[str, str], tuple[bytes, int]] = {}
        self._reverse: dict[tuple[str, str], set[int]] = {}
        for glyph in analysis.glyphs:
            if glyph.trace:
                font = analysis.shows[glyph.show].state.font or ""
                self._painted.setdefault((font, glyph.text), (glyph.code, glyph.gid))
                self._reverse.setdefault((font, glyph.text), set()).add(glyph.gid)
        #: Which script each font of the paragraph paints in it.
        self.paints: set[tuple[str, str]] = {
            (analysis.shows[atom.glyph.show].state.font or "", _script(atom.text[:1]))
            for atom in source.atoms
            if not atom.space and not atom.label
        }

    def find(self, char: str, face: str) -> tuple[str, bytes, float, int | None] | None:
        """``(font, code, width in 1/1000 em, gid)`` for ``char`` in the face
        of the font named ``face``, or ``None``."""
        found = self._code(face, char)
        if found is not None:
            return (face, *found)
        for font, proof in self._other_subsets(face):
            found = self._code(font, char) if proof.covers(char) else None
            if found is not None:
                return (font, *found)
        donor = self._donors.get(face)
        found = self._code(donor, char) if donor is not None else None
        return (donor, *found) if donor is not None and found is not None else None

    def face_of(self, font: str) -> str:
        """The page's own font a donor speaks for, or ``font`` itself."""
        return self._stands_for.get(font, font)

    def font_of(self, atom: GlyphAtom) -> str:
        return self._analysis.shows[atom.glyph.show].state.font or ""

    def _program(self, font: str) -> FaceProgram | None:
        if font not in self._programs:
            capability = self._capabilities.get(font)
            self._programs[font] = read_face(self._doc, capability) if capability else None
        return self._programs[font]

    def _other_subsets(self, face: str) -> tuple[tuple[str, Proof], ...]:
        if face not in self._subsets:
            own = self._capabilities.get(face)
            name = face_name(own.basefont) if own else ""
            program = self._program(face) if name else None
            found = []
            chars = {
                gid: char for (font, char), (_code, gid) in self._painted.items() if font == face
            }
            for font, capability in sorted(self._capabilities.items()):
                if program is None or font == face or face_name(capability.basefont) != name:
                    continue
                other = self._program(font)
                proof = same_face(program, other, chars) if other is not None else None
                if proof is not None:
                    found.append((font, proof))
            self._subsets[face] = tuple(found)
        return self._subsets[face]

    def _code(self, font: str, char: str) -> tuple[bytes, float, int | None] | None:
        capability = self._capabilities.get(font)
        if capability is None:
            return None
        painted = self._painted.get((font, char))
        if painted is not None and len(self._reverse[(font, char)]) != 1:
            return None  # the page paints ``char`` with several glyphs
        why_not = capability.tier0_reject_reason
        if why_not in _ENCODING_UNKNOWN and painted is not None:
            # The encoding does not say which code is ``char``, but the page
            # itself does: this code of this font already paints it here.
            width = capability.width_of_code(painted[0][0]) if len(painted[0]) == 1 else None
            if width is None:
                return None
            return painted[0], width, painted[1]
        if why_not is not None:
            return None
        if painted is not None:
            code, gid = painted
        elif capability.cid is not None:
            cids = capability.cid.encode_strict(char)
            if isinstance(cids, CidCapabilityFailure):
                return None
            if capability.cid.glyph_gate(cids, char) is not None:
                return None
            resolved = capability.cid.gid_for(cids[0])
            if isinstance(resolved, CidCapabilityFailure):
                return None
            code, gid = capability.cid.encode_cids(cids), resolved
        else:
            encoded = capability.encode_simple(char)
            if encoded is None or capability.uncovered_codes(char):
                return None
            width = capability.string_width(char, 1000.0)
            return None if width is None else (encoded, width, None)
        if capability.cid is not None:
            return code, capability.cid.width_of_cid(int.from_bytes(code, "big")), gid
        declared = capability.width_of_code(code[0])
        if declared is None:
            declared = capability.string_width(char, 1000.0) if char.isascii() else None
        if capability.builtin_encoding_unproven(char, code):
            return None
        return None if declared is None else (code, declared, gid)


# ===================================================================== planning


def _scale(show: ShowRecord) -> tuple[float, float]:
    return show.tm[0] * show.ctm[0], show.tm[3] * show.ctm[3]


def _items(
    analysis: PagePass,
    source: ParagraphSource,
    fonts: _Fonts,
    new_text: str,
    caret: int | None,
) -> list[_Item]:
    """The glyphs of the new text in reading order."""
    old_text = source.target.text
    kept = map_edit(old_text, new_text, caret)
    if [i for i, c in enumerate(old_text) if c == "\n"] != [
        k for k, c in zip(kept, new_text) if c == "\n"
    ]:
        raise BindRefusal("hard_break_edit")
    starts = {a.text_at: a for a in source.atoms if a.text_at >= 0}
    present = {k for k in kept if k is not None}
    span = _spans(source)
    blank_shows = set(source.shows) - {a.glyph.show for a in source.atoms if not a.space}

    out: list[_Item] = []
    pending, hard = "", False

    def push(item: _Item) -> None:
        nonlocal pending, hard
        out.append(replace(item, before=pending or item.before, hard=hard or item.hard))
        pending, hard = "", False

    def follow_silent(atom: GlyphAtom) -> None:
        # White space the text does not show stays behind its neighbour.
        for at in range(atom.index + 1, len(source.atoms)):
            silent = source.atoms[at]
            if silent.text_at >= 0:
                return
            push(_kept_item(analysis, source, silent))

    for atom in source.atoms:
        if atom.text_at >= 0:
            break
        push(_kept_item(analysis, source, atom))

    last_old = -1
    j = 0
    while j < len(new_text):
        k = kept[j]
        if k is not None:
            # An author's break in front of deleted text moves to what follows.
            for gone in range(last_old + 1, k):
                skipped = starts.get(gone)
                if skipped is not None and gone not in present:
                    hard = hard or (
                        source.tokens[skipped.index].hard and skipped.before != "\n"
                    )
            last_old = k
            atom_at = starts.get(k)
            if atom_at is not None and kept[j : j + span[k]] == list(range(k, k + span[k])):
                item = _kept_item(analysis, source, atom_at)
                if atom_at.before and not pending:
                    # The separator in front of it was deleted, or a typed
                    # glyph took it: a break there went with it.
                    item = replace(
                        item, before="", hard=False, lead=_spacing_before(source, atom_at)
                    )
                push(item)
                follow_silent(atom_at)
                last_old = k + span[k] - 1
                j += span[k]
                continue
            if new_text[j].isspace() and atom_at is None:
                pending = "\n" if new_text[j] == "\n" or pending == "\n" else " "
                behind = starts.get(k + 1)
                if behind is not None and source.tokens[behind.index].hard:
                    hard = True
                j += 1
                continue
        char = new_text[j]
        j += 1
        if char == "\n" or (not char.isprintable() and not char.isspace()):
            raise BindRefusal("hard_break_edit" if char == "\n" else "control_character")
        owner = _owner(source, blank_shows, out, starts, kept, j)
        show = analysis.shows[owner.glyph.show]
        face = _face(fonts, source, out, starts, kept[j:], char, show)
        found = fonts.find(char, face)
        if found is None:
            if char == " ":
                pending = pending or " "
                continue
            fonts.missing.append((face, char))
            continue
        font, code, width, gid = found
        sx, _sy = _scale(show)
        state = show.state
        advance = width / 1000.0 * state.size * state.tz / 100.0 * sx
        spacing = state.tc * state.tz / 100.0 * sx
        previous = out[-1] if out else None
        item = _Item(
            text=char, code=code, font=font, advance=advance, size=font_size(show),
            home=show.index, rise=owner.rise, lead=spacing, space=char.isspace(), label=False,
            before="", line=previous.line if previous else 0, source=None, gid=gid,
        )
        if pending == " ":
            item = replace(item, lead=source.layout.word_gap)
        elif atom_class(previous, item) == "cjk" and source.layout.cjk_gap is not None:
            item = replace(item, lead=source.layout.cjk_gap)
        push(item)
    if fonts.missing:
        raise GlyphsMissing(fonts.missing)
    return _whole_words(out)


def _whole_words(items: list[_Item]) -> list[_Item]:
    """A word typed onto the first word of a line starts that line itself."""
    out = list(items)
    for at in range(1, len(out)):
        if not out[at].hard or out[at].before:
            continue
        first = at
        while (
            first > 0
            and out[first - 1].source is None
            and not is_opportunity(out[first - 1], out[first])
        ):
            first -= 1
        if first < at:
            out[at] = replace(out[at], hard=False)
            out[first] = replace(out[first], hard=True)
    return out


def _spans(source: ParagraphSource) -> dict[int, int]:
    """How many characters of the paragraph text each atom stands for, by ``text_at``."""
    text = source.target.text
    spans: dict[int, int] = {}
    following = len(text)
    for atom in reversed(source.atoms):
        if atom.text_at < 0:
            continue
        # setdefault: of two atoms at one offset the later one counts.
        spans.setdefault(
            atom.text_at,
            1 if atom.space else len(text[atom.text_at : following].rstrip()) or 1,
        )
        following = atom.text_at
    return spans


def _spacing_before(source: ParagraphSource, atom: GlyphAtom) -> float:
    return source.atoms[atom.index - 1].glyph.spacing if atom.index else 0.0


def _kept_item(analysis: PagePass, source: ParagraphSource, atom: GlyphAtom) -> _Item:
    token = source.tokens[atom.index]
    return _Item(
        text=atom.text, code=atom.glyph.code,
        font=analysis.shows[atom.glyph.show].state.font or "",
        advance=atom.glyph.advance, size=atom.size, home=atom.glyph.show, rise=atom.rise,
        lead=token.lead, space=atom.space, label=atom.label, before=atom.before,
        line=atom.line, source=atom.index, gid=atom.glyph.gid, hard=token.hard,
    )


def _face(
    fonts: _Fonts,
    source: ParagraphSource,
    out: Sequence[_Item],
    starts: dict[int, GlyphAtom],
    behind: Sequence[int | None],
    char: str,
    show: ShowRecord,
) -> str:
    """The font whose face a typed character is set in.

    That of its neighbour when it paints the script of ``char`` here; else of
    the nearest glyph of that script (Latin and Chinese have fonts of their
    own); else the neighbour's after all.
    """
    home, script = show.state.font or "", _script(char)
    if char.isspace() or (home, script) in fonts.paints:
        return home
    for item in reversed(out):
        if not item.space and not item.label and _script(item.text[:1]) == script:
            return fonts.face_of(item.font)
    for k in behind:
        atom = starts.get(k) if k is not None else None
        if atom is not None and not atom.space and not atom.label:
            if _script(atom.text[:1]) == script:
                return fonts.font_of(atom)
    return home


def _owner(
    source: ParagraphSource,
    blank_shows: Set[int],
    out: Sequence[_Item],
    starts: dict[int, GlyphAtom],
    kept: Sequence[int | None],
    after: int,
) -> GlyphAtom:
    """The bound glyph whose show and style a typed character takes.

    ``blank_shows`` paint white space only; none of them takes ink.
    """

    def usable(atom: GlyphAtom | None) -> bool:
        return atom is not None and not atom.label and atom.glyph.show not in blank_shows

    for item in reversed(out):
        if item.source is None:
            continue
        atom = source.atoms[item.source]
        if usable(atom):
            return atom
    for k in kept[after:]:
        atom_right = starts.get(k) if k is not None else None
        if atom_right is not None and usable(atom_right):
            return atom_right
    # Everything was replaced: the first glyph of the old text gives the style.
    for atom in source.atoms:
        if usable(atom):
            return atom
    raise BindRefusal("no_insert_owner")


def _tokens(source: ParagraphSource, items: Sequence[_Item]) -> list[Token]:
    baselines = source.layout.justification.baselines
    justified = source.layout.justification.justified
    out: list[Token] = []
    for at, item in enumerate(items):
        before = items[at - 1] if at else None
        name = atom_class(before, item)
        out.append(
            Token(
                key=at, text=item.text, advance=item.advance, lead=item.lead, size=item.size,
                ink_right=item.advance, space=item.space,
                opportunity=is_opportunity(before, item),
                share=justified and name is not None and name in baselines,
                hard=item.hard or item.before == "\n",
            )
        )
    return out


@dataclass(frozen=True)
class _Line:
    """A line of the result: items ``[start, end)`` and their origins."""

    start: int
    end: int
    xs: tuple[float, ...]
    ys: tuple[float, ...]
    baseline: float


def _same_glyphs(source: ParagraphSource, items: Sequence[_Item], at: int, atom: int) -> bool:
    return items[at].source == atom and items[at].before == source.atoms[atom].before


def _lay_out(
    source: ParagraphSource, items: Sequence[_Item], tokens: Sequence[Token], frame: Frame
) -> list[_Line]:
    """Every line of the paragraph after the edit, segment by segment.

    A segment is the text between two breaks the author made; an edit never
    adds or removes one.  Its lines move down by what the ones above gained.
    """
    layout = source.layout
    body = layout.lines[0].start
    if len(items) < body or any(not _same_glyphs(source, items, n, n) for n in range(body)):
        raise BindRefusal("label_edit")
    if all(token.space for token in tokens[body:]):
        raise BindRefusal("empty_paragraph")

    old: list[list[int]] = [[]]
    for number, line in enumerate(layout.lines):
        old[-1].append(number)
        if line.last_of_segment and number + 1 < len(layout.lines):
            old.append([])
    cuts = [body, *(at for at in range(body + 1, len(tokens)) if tokens[at].hard), len(tokens)]
    new = list(zip(cuts, cuts[1:]))
    if len(new) != len(old):
        raise BindRefusal("hard_break_edit", "the edit removes a line the author ended")

    lines: list[_Line] = []
    drop = 0.0
    for numbers, (start, stop) in zip(old, new):
        if all(token.space for token in tokens[start:stop]):
            raise BindRefusal("hard_break_edit", "the edit empties a line")
        gained = _set_segment(source, items, tokens, frame, numbers, start, stop, drop, lines)
        drop += gained * layout.pitch
    return lines


def _set_segment(
    source: ParagraphSource,
    items: Sequence[_Item],
    tokens: Sequence[Token],
    frame: Frame,
    numbers: Sequence[int],
    start: int,
    stop: int,
    drop: float,
    lines: list[_Line],
) -> int:
    """Append the lines of one segment; how many more there are than before."""
    layout = source.layout

    def line_end(number: int) -> int:
        """Leading white space of a line counts to the line above it."""
        following = number + 1
        return layout.lines[following].start if following < len(layout.lines) else len(source.atoms)

    old_start, old_stop = layout.lines[numbers[0]].start, line_end(numbers[-1])
    head = 0
    limit = min(stop - start, old_stop - old_start)
    while head < limit and _same_glyphs(source, items, start + head, old_start + head):
        head += 1
    tail = 0
    while tail < limit - head and _same_glyphs(
        source, items, stop - 1 - tail, old_stop - 1 - tail
    ):
        tail += 1
    shift_front = start - old_start
    shift_back = stop - old_stop

    def keep(number: int, lower: float, offset: int) -> None:
        first, last = layout.lines[number].start, line_end(number)
        own = source.atoms[first:last]
        lines.append(
            _Line(
                first + offset, last + offset,
                tuple(a.glyph.origin[0] for a in own),
                tuple(a.glyph.origin[1] - lower for a in own),
                layout.baselines[number] - lower,
            )
        )

    if head == stop - start == old_stop - old_start:
        for number in numbers:
            keep(number, drop, shift_front)
        return 0

    # The line the edit is in.  Typed text goes with the glyph before it.
    first_old = old_start + head
    deleted = old_stop - tail > first_old
    probe = first_old if deleted else max(first_old - 1, old_start)
    edited = max(n for n in numbers if layout.lines[n].start <= probe or n == numbers[0])
    from_line, at = edited, layout.lines[edited].start + shift_front
    if edited > numbers[0]:
        # The break above it is decided again when its first unit changed.
        above = layout.lines[edited - 1]
        gone = at >= stop
        unit_end = at if gone else units(tokens, at, stop)[0][1]
        if gone or (
            start + head < unit_end
            and (
                not break_is_legal(tokens, at)
                or natural_width(tokens, above.start + shift_front, unit_end)
                <= frame.right - above.x0
            )
        ):
            from_line, at = edited - 1, above.start + shift_front

    def left(position: int) -> float:
        return layout.lines[numbers[min(position, len(numbers) - 1)]].x0

    for number in numbers:
        if number < from_line:
            keep(number, drop, shift_front)
    first_position = numbers.index(from_line)
    try:
        spans = break_lines(
            tokens, at, stop, lambda i: frame.right - left(i), frame, first_position
        )
    except UnbreakableOverflow as exc:
        raise BindRefusal("unbreakable_overflow") from exc

    # From a new line that starts exactly where a source line starts, behind
    # the last change, the source's own lines follow.
    source_line_at = {layout.lines[n].start + shift_back: n for n in numbers}
    position = first_position
    baseline = layout.baselines[from_line] - drop
    for span in spans:
        if position < len(numbers):
            baseline = layout.baselines[numbers[position]] - drop
        elif position > first_position:
            baseline -= layout.pitch
        same = source_line_at.get(span.start)
        if same is not None and same > from_line and span.start >= stop - tail:
            for number in numbers[numbers.index(same) :]:
                keep(number, layout.baselines[same] - baseline, shift_back)
                position += 1
            return position - len(numbers)
        lines.append(_placed(items, tokens, span, left(position), frame, baseline))
        position += 1
    return position - len(numbers)


def _placed(
    items: Sequence[_Item],
    tokens: Sequence[Token],
    span: LineSpan,
    anchor: float,
    frame: Frame,
    baseline: float,
) -> _Line:
    xs, _share = place_line(tokens, span, anchor, frame)
    ys = tuple(baseline + item.rise for item in items[span.start : span.end])
    return _Line(span.start, span.end, tuple(xs), ys, baseline)


@dataclass(frozen=True)
class LaidOutEdit:
    """The edited paragraph in its new lines, not yet checked against the page."""

    planned: tuple[PlannedGlyph, ...]
    lines: tuple[_Line, ...]
    obstacles: _Obstacles


def plan_retypeset(
    doc: fitz.Document,
    page: fitz.Page,
    registry: DocumentFontRegistry,
    analysis: PagePass,
    source: ParagraphSource,
    new_text: str,
    *,
    caret: int | None = None,
    followers: Sequence[ParagraphSource] = (),
    donors: Mapping[str, str] | None = None,
) -> RetypesetPlan:
    """Plan the edit, or raise :class:`BindRefusal`.  Never mutates.

    ``followers``: see :func:`plan_shift`.
    """
    edit = lay_out_edit(
        doc, page, registry, analysis, source, new_text, caret=caret, donors=donors
    )
    if followers:
        return plan_shift(doc, page, analysis, source, new_text, edit, followers)
    return _finish(
        doc, page, analysis, source, new_text, edit.planned, edit.lines, edit.obstacles
    )


def lay_out_edit(
    doc: fitz.Document,
    page: fitz.Page,
    registry: DocumentFontRegistry,
    analysis: PagePass,
    source: ParagraphSource,
    new_text: str,
    *,
    caret: int | None = None,
    donors: Mapping[str, str] | None = None,
) -> LaidOutEdit:
    """The part of a plan that does not depend on what moves below."""
    if new_text == source.target.text:
        raise BindRefusal(RejectReason.NO_CHANGE)
    if not new_text.strip():
        raise BindRefusal("empty_paragraph")
    fonts = _Fonts(doc, analysis, source, registry.page_capabilities(page), donors or {})
    items = _items(analysis, source, fonts, new_text, caret)
    tokens = _tokens(source, items)
    obstacles = _Obstacles(page, analysis, source)
    right = _measure(analysis, source, obstacles)
    frame = Frame(
        right=right,
        hang_room=_hang_room(analysis, source, right, obstacles),
        justified=source.layout.justification.justified,
    )
    lines = _lay_out(source, items, tokens, frame)

    planned: list[PlannedGlyph] = []
    prefix = source.layout.lines[0].start
    for at in range(prefix):
        atom = source.atoms[at]
        planned.append(_planned(items[at], atom.glyph.origin[0], atom.glyph.origin[1], 0))
    for number, line in enumerate(lines):
        for at, x, y in zip(range(line.start, line.end), line.xs, line.ys):
            planned.append(_planned(items[at], x, y, number))
    if [p.source for p in planned] != [item.source for item in items]:
        raise BindRefusal("internal_error", "a glyph has no place")
    return LaidOutEdit(tuple(planned), tuple(lines), obstacles)


def plan_shift(
    doc: fitz.Document,
    page: fitz.Page,
    analysis: PagePass,
    source: ParagraphSource,
    new_text: str,
    edit: LaidOutEdit,
    followers: Sequence[ParagraphSource],
) -> RetypesetPlan:
    """Plan ``edit`` with ``followers`` moved out of its way.

    ``followers`` are the next paragraphs of the column in order.  They move
    down as one when the edited paragraph gets more lines, and up never: a
    shorter paragraph leaves its room to the author.
    """
    grown = source.layout.baselines[-1] - edit.lines[-1].baseline
    if grown <= _STILL:
        raise BindRefusal("nothing_to_shift")
    group = merge_sources([source, *followers])
    planned = list(edit.planned)
    behind = len(source.atoms)
    for atom in group.atoms[behind:]:
        number = atom.line - len(source.layout.lines) + len(edit.lines)
        x, y = atom.glyph.origin
        planned.append(_planned(_kept_item(analysis, group, atom), x, y - grown, number))
    lines = [
        *edit.lines,
        *(
            _Line(line.start, line.end, (), (), baseline - grown)
            for line, baseline in zip(
                group.layout.lines[len(source.layout.lines) :],
                group.layout.baselines[len(source.layout.lines) :],
            )
        ),
    ]
    return _finish(
        doc, page, analysis, group, new_text, planned, lines, _Obstacles(page, analysis, group)
    )


def plan_line_pitch(
    doc: fitz.Document,
    page: fitz.Page,
    analysis: PagePass,
    sources: Sequence[ParagraphSource],
    pitch: float,
) -> RetypesetPlan:
    """Set the baselines of consecutive paragraphs ``pitch`` apart.

    The first line stays, no glyph moves sideways, and a step wider than the
    line pitch (between two paragraphs) keeps what it has on top of it.
    """
    source = merge_sources(sources)
    layout = source.layout
    if len(layout.lines) < 2:
        raise BindRefusal("single_line")
    size = max(atom.size for atom in source.atoms)
    if not 0.8 * size <= pitch <= 6.0 * size:
        raise BindRefusal("line_pitch_out_of_range")
    baselines = [layout.baselines[0]]
    for upper, lower in zip(layout.baselines, layout.baselines[1:]):
        extra = upper - lower - layout.pitch
        baselines.append(
            baselines[-1] - pitch - (extra if extra > _PITCH_NOISE * layout.pitch else 0.0)
        )
    if all(abs(a - b) <= _STILL for a, b in zip(baselines, layout.baselines)):
        raise BindRefusal(RejectReason.NO_CHANGE)
    planned = [
        _planned(
            _kept_item(analysis, source, atom), atom.glyph.origin[0],
            atom.glyph.origin[1] + baselines[atom.line] - layout.baselines[atom.line], atom.line,
        )
        for atom in source.atoms
    ]
    lines = [
        _Line(line.start, line.end, (), (), baseline)
        for line, baseline in zip(layout.lines, baselines)
    ]
    return _finish(
        doc, page, analysis, source, source.target.text, planned, lines,
        _Obstacles(page, analysis, source),
    )


def merge_sources(sources: Sequence[ParagraphSource]) -> ParagraphSource:
    """Consecutive bound paragraphs as one unit whose glyphs keep their order."""
    first = sources[0]
    if len(sources) == 1:
        return first
    atoms: list[GlyphAtom] = []
    tokens: list[Token] = []
    lines: list[SourceLine] = []
    shows: list[int] = []
    for source in sources:
        if source.target.page_index != first.target.page_index:
            raise BindRefusal("not_one_column")
        before, above = len(atoms), len(lines)
        # The text offsets stay each paragraph's own: nothing reads them here.
        atoms += [
            replace(atom, index=atom.index + before, line=atom.line + above)
            for atom in source.atoms
        ]
        tokens += source.tokens
        lines += [
            replace(line, start=line.start + before, end=line.end + before)
            for line in source.layout.lines
        ]
        shows += source.shows
    baselines = tuple(b for source in sources for b in source.layout.baselines)
    if any(lower >= upper for upper, lower in zip(baselines, baselines[1:])):
        raise BindRefusal("not_one_column")
    if len(set(shows)) != len(shows):
        raise BindRefusal("show_shared", "two of the paragraphs share an operator")
    pitches = [s.layout.pitch for s in sources if len(s.layout.lines) > 1]
    return ParagraphSource(
        target=replace(
            first.target,
            text="\n".join(source.target.text for source in sources),
            lines=tuple(line for source in sources for line in source.target.lines),
        ),
        atoms=tuple(atoms),
        tokens=tuple(tokens),
        layout=replace(
            first.layout, lines=tuple(lines), baselines=baselines,
            pitch=pitches[0] if pitches else first.layout.pitch,
        ),
        shows=tuple(shows),
    )


def _finish(
    doc: fitz.Document,
    page: fitz.Page,
    analysis: PagePass,
    source: ParagraphSource,
    new_text: str,
    planned: Sequence[PlannedGlyph],
    lines: Sequence[_Line],
    obstacles: _Obstacles,
) -> RetypesetPlan:
    """Check the places against the page and write the operators."""
    obstacles.check(planned, lines)
    touched = _touched(analysis, source, planned)
    if not touched:
        # A separator that is only a gap (after a list label): the text
        # differs, the page would not.  Never report that as an edit.
        raise BindRefusal("edit_paints_nothing")
    if len({analysis.shows[show].stream_xref for show in touched}) > 1:
        # Undo replays one changed stream (``patch.build_reversal_patchset``).
        raise BindRefusal("several_streams")
    replacements = _emit(doc, page, analysis, planned, touched)
    return RetypesetPlan(
        new_text=new_text,
        glyphs=tuple(planned),
        touched=tuple(sorted(touched)),
        patchset=PatchSet(
            page_xref=page.xref,
            replacements=replacements,
            expected_page_fingerprint=analysis.fingerprint,
        ),
        band=_band(analysis, source, planned),
        lines_after=len(lines),
        baselines=tuple(line.baseline for line in lines),
    )


def _planned(item: _Item, x: float, y: float, line: int) -> PlannedGlyph:
    return PlannedGlyph(
        text=item.text, code=item.code, font=item.font, advance=item.advance, size=item.size,
        x=x, y=y, home=item.home, line=line, source=item.source, gid=item.gid,
    )


# ==================================================================== geometry


def _box(glyph: PlannedGlyph) -> Rect:
    return (
        glyph.x, glyph.y - _BELOW * glyph.size, glyph.x + glyph.advance,
        glyph.y + _ABOVE * glyph.size,
    )


def _union(boxes: Sequence[Rect]) -> Rect:
    return (
        min(b[0] for b in boxes), min(b[1] for b in boxes),
        max(b[2] for b in boxes), max(b[3] for b in boxes),
    )


def _meets(a: Rect, b: Rect) -> bool:
    return min(a[2], b[2]) - max(a[0], b[0]) > 0 and min(a[3], b[3]) - max(a[1], b[1]) > 0


def _band(
    analysis: PagePass, source: ParagraphSource, planned: Sequence[PlannedGlyph]
) -> Rect:
    old = [
        (
            a.glyph.origin[0], a.glyph.origin[1] - 0.35 * a.size,
            a.glyph.origin[0] + a.glyph.advance, a.glyph.origin[1] + 1.1 * a.size,
        )
        for a in source.atoms
    ]
    new = [
        (g.x, g.y - 0.35 * g.size, g.x + g.advance, g.y + 1.1 * g.size) for g in planned
    ]
    return analysis.page_rect(_union([*old, *new]))


@dataclass(frozen=True)
class _Thing:
    """Something the page paints that is not the paragraph (page space)."""

    box: Rect
    kind: str


class _Obstacles:
    """What stands around the paragraph.

    A thing that holds the whole paragraph (a cell frame, a tinted panel) is a
    container: the result has to stay inside it.  Everything else has to stay
    as clear of the paragraph as it was.
    """

    def __init__(self, page: fitz.Page, analysis: PagePass, source: ParagraphSource) -> None:
        self._analysis = analysis
        own = {t for a in source.atoms for t in a.glyph.trace}
        self.text = [
            _Thing(_shrink(t.bbox), "text")
            for t in analysis.trace if t.index not in own and not t.text.isspace()
        ]
        self.source_lines = [
            analysis.page_rect(
                _union([
                    (
                        a.glyph.origin[0], a.glyph.origin[1] - _BELOW * a.size,
                        a.glyph.origin[0] + max(a.glyph.advance, 0.1),
                        a.glyph.origin[1] + _ABOVE * a.size,
                    )
                    for a in source.atoms if a.line == number and not a.space
                ])
            )
            for number in range(len(source.target.lines))
        ]
        self.hull = _union(self.source_lines)
        self.paint: list[_Thing] = []
        self.containers: list[_Thing] = []
        between = [
            (min(a[0], b[0]), a[3], max(a[2], b[2]), b[1])
            for a, b in zip(self.source_lines, self.source_lines[1:])
        ]
        for thing in _paint_around(page, analysis, self.hull):
            if _encloses(thing.box, self.hull):
                self.containers.append(thing)
            elif any(_meets(thing.box, gap) for gap in between):
                # A rule between two of its lines: moving either would cross it.
                raise BindRefusal("object_in_text", thing.kind)
            elif any(_meets(thing.box, line) for line in self.source_lines):
                # An underline, a highlight, a link or a rule inside the text
                # would not follow the words it belongs to.
                raise BindRefusal("object_in_text", thing.kind)
            else:
                self.paint.append(thing)
        for thing in self.text:
            if any(_depth(thing.box, line) > 0.5 for line in self.source_lines):
                # A shadow or a second painting of the same words.
                raise BindRefusal("source_ink_overlap")

    def right_of(self, x: float) -> float | None:
        """Left edge of the nearest thing right of ``x`` beside the paragraph."""
        edges = [
            thing.box[0] for thing in (*self.text, *self.paint)
            if thing.box[0] >= x - 0.5
            and min(thing.box[3], self.hull[3]) - max(thing.box[1], self.hull[1]) > 0.5
        ]
        edges += [thing.box[2] for thing in self.containers]
        return min(edges) if edges else None

    def check(self, planned: Sequence[PlannedGlyph], lines: Sequence[_Line]) -> None:
        """Every line of the result stands clear of everything else."""
        analysis = self._analysis
        for number, line in enumerate(lines):
            shown = [g for g in planned if g.line == number and not g.text.isspace()]
            if not shown:
                continue
            box = analysis.page_rect(_union([_box(g) for g in shown]))
            if any(_covers(old, box) for old in self.source_lines):
                continue  # no ink where there was none
            page_box = analysis.cropbox
            if box[3] > page_box[3]:
                raise ReflowDoesNotFit("the page ends")
            if box[2] > page_box[2] or box[0] < page_box[0] or box[1] < page_box[1]:
                raise BindRefusal("ink_collision", "page edge")
            below = box[3] > self.hull[3] + 0.5
            for thing in self.containers:
                if not _encloses(thing.box, box):
                    if below and box[3] > thing.box[3] + 0.5:
                        raise ReflowDoesNotFit("the frame around it ends")
                    raise BindRefusal("ink_collision", "frame")
            if below:
                # Everything on the way down counts, also what the line would
                # come to rest behind (the border of a table row).
                way = (box[0], self.hull[3], box[2], box[3])
                for thing in self.paint:
                    if _meets(thing.box, way):
                        raise ReflowDoesNotFit(thing.kind)
            allowed = self._depth_before(line.baseline)
            for thing in (*self.text, *self.paint):
                if _meets(thing.box, box) and _depth(thing.box, box) > allowed.get(
                    id(thing), 0.0
                ):
                    if below or self._is_below(thing):
                        raise ReflowDoesNotFit(thing.kind)
                    raise BindRefusal("ink_collision", thing.kind)
        self._check_clips(planned)

    def _is_below(self, thing: _Thing) -> bool:
        return thing.box[1] >= self.source_lines[-1][1]

    def _depth_before(self, baseline: float) -> dict[int, float]:
        """How deep text already reached into the source line at this place.

        Tight setting lets descenders and the next line's accents share a
        strip; that much, on the same baseline, is the author's own.
        """
        y = self._analysis.page_rect((0.0, baseline, 0.0, baseline))[1]
        for line in self.source_lines:
            if line[1] < y < line[3]:
                return {
                    id(thing): _depth_y(thing.box, line) + 0.02
                    for thing in self.text if 0.0 < _depth_y(thing.box, line) <= 0.35
                }
        return {}

    def _check_clips(self, planned: Sequence[PlannedGlyph]) -> None:
        for glyph in planned:
            clip = self._analysis.shows[glyph.home].clip.rect
            if clip is None or glyph.text.isspace():
                continue
            left, bottom, right, top = _box(glyph)
            if (
                left < clip[0] - 0.5 or right > clip[2] + 0.5
                or bottom < clip[1] - 0.5 or top > clip[3] + 0.5
            ):
                raise BindRefusal("clip_too_tight")


def _paint_around(page: fitz.Page, analysis: PagePass, hull: Rect) -> list[_Thing]:
    """What the page paints beside text, as seen from inside ``hull``.

    One path may draw a whole table.  Its box surrounds the paragraph, which
    says nothing about the rules in it: such a path counts edge by edge.
    """
    paint = analysis.notes.get("paint")
    if paint is None:
        paint = analysis.notes["paint"] = _paint(page)
    around = [t for t in paint if t.kind.endswith("-path") and _encloses(t.box, hull)]
    if not around:
        return list(paint)
    parts = analysis.notes.get("parts")
    if parts is None:
        parts = analysis.notes["parts"] = [
            (tuple(drawing["rect"]), _edges(drawing)) for drawing in page.get_cdrawings()
        ]
    inner = [
        part for box, edges in parts
        if _encloses(_grown(box, 1.0), hull) for part in edges
    ]
    return [*paint, *inner]


def _grown(box: Sequence[float], by: float) -> Rect:
    return (box[0] - by, box[1] - by, box[2] + by, box[3] + by)


def _edges(drawing: dict[str, Any]) -> list[_Thing]:
    """The straight pieces of one path; a filled rectangle stays whole."""
    half = max(0.05, float(drawing.get("width") or 0.0) / 2.0)
    out: list[_Thing] = []

    def line(*points: Sequence[float]) -> None:
        xs, ys = [p[0] for p in points], [p[1] for p in points]
        box = (float(min(xs)), float(min(ys)), float(max(xs)), float(max(ys)))
        out.append(_Thing(_grown(box, half), "rule"))

    for item in drawing["items"]:
        if item[0] == "re":
            x0, y0, x1, y1 = (float(v) for v in item[1][:4])
            if "f" in drawing["type"]:
                out.append(_Thing((x0, y0, x1, y1), "fill"))
            else:
                corners = [(x0, y0), (x1, y0), (x1, y1), (x0, y1), (x0, y0)]
                for a, b in zip(corners, corners[1:]):
                    line(a, b)
        elif item[0] == "qu":
            ul, ur, ll, lr = item[1]
            for a, b in ((ul, ur), (ur, lr), (lr, ll), (ll, ul)):
                line(a, b)
        else:
            line(*item[1:])
    return out


def _paint(page: fitz.Page) -> list[_Thing]:
    out: list[_Thing] = []

    def add(box: Sequence[float], kind: str) -> None:
        rect = (float(box[0]), float(box[1]), float(box[2]), float(box[3]))
        if rect[2] - rect[0] < 1e5:
            out.append(_Thing(rect, kind))

    for kind, box in page.get_bboxlog():
        if not kind.endswith("-text") and not kind.startswith("clip"):
            add(box, kind)
    for info in page.get_image_info():
        add(info["bbox"], "image")
    for annot in page.annots() or ():
        add(tuple(annot.rect), "annotation")
    for widget in page.widgets() or ():
        add(tuple(widget.rect), "widget")
    for link in page.get_links():
        add(tuple(link["from"]), "link")
    return out


def _depth_y(thing: Rect, line: Rect) -> float:
    """Share of the lower of the two heights the boxes have in common."""
    common = min(thing[3], line[3]) - max(thing[1], line[1])
    low = min(thing[3] - thing[1], line[3] - line[1])
    if common <= 0.0:
        return 0.0
    return common / low if low > 0.5 else 1.0


def _depth(thing: Rect, line: Rect) -> float:
    if min(thing[2], line[2]) - max(thing[0], line[0]) <= 0.05:
        return 0.0
    return _depth_y(thing, line)


def _covers(old: Rect, new: Rect) -> bool:
    return (
        old[0] <= new[0] + _STILL and old[1] <= new[1] + _STILL
        and old[2] >= new[2] - _STILL and old[3] >= new[3] - _STILL
    )


def _shrink(box: Rect) -> Rect:
    """A neighbour's line box holds white space above and below its ink."""
    height = box[3] - box[1]
    if height <= 2.0:
        return box
    return (box[0], box[1] + 0.12 * height, box[2], box[3] - 0.12 * height)


def _encloses(outer: Rect, inner: Rect) -> bool:
    return (
        outer[0] <= inner[0] + 0.5 and outer[1] <= inner[1] + 0.5
        and outer[2] >= inner[2] - 0.5 and outer[3] >= inner[3] - 0.5
    )


def _measure(analysis: PagePass, source: ParagraphSource, obstacles: _Obstacles) -> float:
    """The right edge the paragraph is set to."""
    right = source.layout.right
    if len(source.layout.lines) > 1:
        return right
    # One line shows no measure: the column's, else the page's own margin.
    if source.target.column_right is None:
        margin = min((g.page_origin[0] for g in analysis.glyphs), default=0.0)
        right = max(right, analysis.cropbox[2] - max(margin, 18.0))
    near = obstacles.right_of(source.layout.right)
    if near is not None:
        right = max(source.layout.right, min(right, near - 2.0))
    return right


def _hang_room(
    analysis: PagePass, source: ParagraphSource, right: float, obstacles: _Obstacles
) -> float:
    room = analysis.cropbox[2] - right
    for index in source.shows:
        clip = analysis.shows[index].clip.rect
        if clip is not None:
            room = min(room, clip[2] - right)
    near = obstacles.right_of(right)
    if near is not None:
        room = min(room, near - 1.0 - right)
    return max(0.0, room)


# ==================================================================== emission


def _touched(
    analysis: PagePass, source: ParagraphSource, planned: Sequence[PlannedGlyph]
) -> set[int]:
    """Shows whose bytes have to change."""
    now: dict[int, list[PlannedGlyph]] = {}
    for glyph in planned:
        now.setdefault(glyph.home, []).append(glyph)
    was: dict[int, list[GlyphAtom]] = {}
    for atom in source.atoms:
        was.setdefault(atom.glyph.show, []).append(atom)
    touched: set[int] = set()
    for show, atoms in was.items():
        glyphs = now.get(show, [])
        same = [g.source for g in glyphs] == [a.index for a in atoms] and all(
            abs(g.x - a.glyph.origin[0]) <= _STILL and abs(g.y - a.glyph.origin[1]) <= _STILL
            for g, a in zip(glyphs, atoms)
        )
        if not same:
            touched.add(show)
    counts = Counter(g.show for g in analysis.glyphs)
    pending = sorted(touched)
    while pending:
        show = pending.pop()
        if show not in was or len(was[show]) != counts[show]:
            raise BindRefusal("show_shared", "the operator paints other text too")
        following = show + 1
        if (
            analysis.shows[show].next_needs_cursor
            and following < len(analysis.shows)
            and following not in touched
        ):
            touched.add(following)
            pending.append(following)
    return touched


def _number(value: float, digits: int = 5) -> str:
    text = f"{value:.{digits}f}".rstrip("0").rstrip(".")
    return "0" if text in ("-0", "") else text


def _string(codes: Sequence[bytes]) -> str:
    data = b"".join(codes)
    if codes and len(codes[0]) == 2:
        return "<" + data.hex().upper() + ">"
    out = ""
    for value in data:
        if value in b"()\\":
            out += "\\" + chr(value)
        elif 0x20 <= value <= 0x7E:
            out += chr(value)
        else:
            out += f"\\{value:03o}"
    return "(" + out + ")"


def _show_bytes(
    show: ShowRecord, glyphs: Sequence[tuple[int, PlannedGlyph]]
) -> bytes:
    """Operators that paint ``glyphs`` (with their reading-order index)."""
    state = show.state
    sx, sy = _scale(show)
    th = state.tz / 100.0
    parts: list[str] = []
    if show.operator == '"':
        parts.append(f"{_number(state.tw)} Tw {_number(state.tc)} Tc")
    font = state.font or ""
    array: list[str] = []
    codes: list[bytes] = []
    cursor = 0.0
    last: tuple[int, PlannedGlyph] | None = None

    def close_string() -> None:
        if codes:
            array.append(_string(codes))
            codes.clear()

    def close_array() -> None:
        close_string()
        if array:
            parts.append("[" + "".join(array) + "]TJ")
            array.clear()

    for index, glyph in glyphs:
        fresh = (
            last is None or last[0] != index - 1 or last[1].line != glyph.line
            or abs(last[1].y - glyph.y) > _STILL
        )
        if fresh:
            close_array()
            x = (glyph.x - show.ctm[4]) / show.ctm[0]
            y = (glyph.y - state.ts * sy - show.ctm[5]) / show.ctm[3]
            parts.append(
                f"{_number(show.tm[0], 7)} 0 0 {_number(show.tm[3], 7)} "
                f"{_number(x)} {_number(y)} Tm"
            )
            cursor = glyph.x
        if glyph.font != font:
            close_array()
            parts.append(f"/{_name(glyph.font)} {_number(state.size, 7)} Tf")
            font = glyph.font
        gap = (glyph.x - cursor) / sx
        kern = -gap * 1000.0 / (state.size * th)
        if abs(kern) >= 0.005:
            close_string()
            text = _number(kern, 3)
            array.append(text)
            cursor -= float(text) / 1000.0 * state.size * th * sx
        codes.append(glyph.code)
        spacing = state.tc + (state.tw if glyph.code == b" " else 0.0)
        cursor += glyph.advance + spacing * th * sx
        last = (index, glyph)
    close_array()
    if font != (state.font or ""):
        parts.append(f"/{_name(state.font or '')} {_number(state.size, 7)} Tf")
    if show.next_needs_line_matrix or show.next_needs_cursor:
        parts.append(" ".join(_number(v, 7) for v in show.tlm) + " Tm")
    return (" " + " ".join(parts) + " ").encode("latin-1")


def _name(name: str) -> str:
    """A resource name as PDF syntax; :func:`page_pass` hands it decoded."""
    out = ""
    for value in name.encode("latin-1", "strict"):
        if 0x21 <= value <= 0x7E and chr(value) not in "#()<>[]{}/%":
            out += chr(value)
        else:
            out += f"#{value:02X}"
    return out


def _emit(
    doc: fitz.Document,
    page: fitz.Page,
    analysis: PagePass,
    planned: Sequence[PlannedGlyph],
    touched: set[int],
) -> tuple[StreamReplacement, ...]:
    streams = dict(read_page_streams(doc, page))
    digests = {xref: hashlib.sha256(data).hexdigest() for xref, data in streams.items()}
    by_show: dict[int, list[tuple[int, PlannedGlyph]]] = {show: [] for show in touched}
    for index, glyph in enumerate(planned):
        if glyph.home in by_show:
            by_show[glyph.home].append((index, glyph))
    out = []
    for number in sorted(touched):
        show = analysis.shows[number]
        if show.op_start < 0:
            raise BindRefusal("operand_in_another_stream")
        out.append(
            StreamReplacement(
                stream_xref=show.stream_xref,
                start=show.op_start,
                end=show.op_end,
                expected_bytes=streams[show.stream_xref][show.op_start : show.op_end],
                replacement_bytes=_show_bytes(show, by_show[number]),
                expected_stream_digest=digests[show.stream_xref],
            )
        )
    return tuple(out)


# ================================================================ verification


def verify_retypeset(
    before: PagePass, plan: RetypesetPlan, doc: fitz.Document, page: fitz.Page
) -> str | None:
    """Does the patched ``page`` paint exactly the plan?  ``None`` = yes."""
    after = build_page_pass(doc, page, DocumentFontRegistry(doc), fingerprint="unused")
    if after.refusal is not None:
        return f"page:{after.refusal}"
    touched = set(plan.touched)

    def key(font: str | None, code: bytes) -> tuple[str, bytes]:
        return font or "", code

    expected: dict[tuple[str, bytes], list[tuple[float, float, int | None]]] = {}
    for g in before.glyphs:
        if g.show not in touched:
            expected.setdefault(key(before.shows[g.show].state.font, g.code), []).append(
                (g.origin[0], g.origin[1], g.gid if g.trace else None)
            )
    for p in plan.glyphs:
        if p.home in touched:
            expected.setdefault(key(p.font, p.code), []).append((p.x, p.y, p.gid))
    total = sum(len(v) for v in expected.values())
    if total != len(after.glyphs):
        return f"glyph_count:{total}!={len(after.glyphs)}"
    for glyph in after.glyphs:
        options = expected.get(key(after.shows[glyph.show].state.font, glyph.code), [])
        at = next(
            (
                i for i, (x, y, _gid) in enumerate(options)
                if abs(x - glyph.origin[0]) <= _PLACE_TOL
                and abs(y - glyph.origin[1]) <= _PLACE_TOL
            ),
            None,
        )
        if at is None:
            return "glyph_moved"
        _x, _y, gid = options.pop(at)
        if gid is not None and gid >= 0 and glyph.gid != gid:
            return "glyph_changed"
    if len(after.unbound) > len(before.unbound):
        return "show_unbound"
    if len(after.trace) != len(before.trace) + _extra_trace(before, plan):
        return "trace_count"
    return None


def _extra_trace(before: PagePass, plan: RetypesetPlan) -> int:
    per_glyph = {
        show: 2 if before.shows[show].state.tr == 2 else 1 for show in plan.touched
    }
    new = sum(per_glyph[g.home] for g in plan.glyphs if g.home in per_glyph)
    old = sum(len(g.trace) for g in before.glyphs if g.show in per_glyph)
    return new - old


def outside_changed(before: fitz.Pixmap, after: fitz.Pixmap, band: Rect) -> int:
    """Number of changed pixels outside ``band`` (page space, both at the scale)."""
    if (before.width, before.height, before.n) != (after.width, after.height, after.n):
        return before.width * before.height
    a, b = before.samples, after.samples
    if a == b:
        return 0
    n, stride = before.n, before.stride
    x0 = max(0, int((band[0] - _RASTER_HALO) * _RASTER_SCALE)) * n
    x1 = min(before.width, int((band[2] + _RASTER_HALO) * _RASTER_SCALE) + 1) * n
    y0 = int((band[1] - _RASTER_HALO) * _RASTER_SCALE)
    y1 = int((band[3] + _RASTER_HALO) * _RASTER_SCALE) + 1
    changed = 0
    for y in range(before.height):
        row_a, row_b = a[y * stride : (y + 1) * stride], b[y * stride : (y + 1) * stride]
        if row_a == row_b:
            continue
        pieces = (
            ((0, x0), (x1, len(row_a))) if y0 <= y <= y1 else ((0, len(row_a)),)
        )
        for start, end in pieces:
            if row_a[start:end] != row_b[start:end]:
                changed += sum(
                    row_a[i : i + n] != row_b[i : i + n] for i in range(start, end, n)
                )
    return changed


def raster(page: fitz.Page) -> fitz.Pixmap:
    return page.get_pixmap(matrix=fitz.Matrix(_RASTER_SCALE, _RASTER_SCALE), alpha=False)
