"""Bind a paragraph of the index to the glyphs, bytes and spacing that paint it.

Design part B.1 of ``plans/paragraph-grouping-reflow.md`` as revised in
``plans/a2-decisions.md``.  Read-only and Qt-free: takes a page pass and a plain
target, returns a :class:`ParagraphSource` or raises :class:`BindRefusal` with
the reason.  On any doubt it refuses; a refusal costs the user nothing but
today's behaviour.
"""
from __future__ import annotations

import logging
from collections.abc import Iterable, Sequence, Set
from dataclasses import dataclass, replace
from statistics import median
from typing import Any, Protocol

import fitz

from model.paragraph_grouping import VisualLine, is_cjk
from model.rtl_text import contains_rtl
from model.text_commit.inspect import _deref_pdf_object, _effective_extgstate
from model.text_commit.page_pass import (
    REPLACEMENT_KEYS,
    PageGlyph,
    PagePass,
    Rect,
    ShowRecord,
)
from model.text_commit.struct_owners import (
    LINKED_TYPES,
    OwnerChain,
    StructureUnreadable,
    owner_chains,
)
from model.text_reflow import (
    ShareEvidence,
    SourceLine,
    Token,
    detect_justification,
    natural_width,
    plain_end,
    units,
)

logger = logging.getLogger(__name__)

#: A trace glyph belongs to a run when it lies on the run's own origin line.
_ORIGIN_TOL = 0.05
_START_TOL = 0.3
_CENTRE_TOL = 0.5
#: The index spells ligatures out (MuPDF's default extraction).
_LIGATURES = {
    "\ufb00": "ff", "\ufb01": "fi", "\ufb02": "fl", "\ufb03": "ffi", "\ufb04": "ffl",
    "\ufb05": "ft", "\ufb06": "st",
}
#: The next unit must miss the edge by this share of the type size before its
#: line break counts as the author's.
_AUTHOR_BREAK_SLACK = 0.1
_HYPHENS = "-\u2010\u00ad"


class BindRefusal(Exception):
    """The paragraph cannot be re-set; ``reason`` is the ``tier2r:`` suffix."""

    def __init__(self, reason: str, detail: str = "") -> None:
        super().__init__(f"{reason}: {detail}" if detail else reason)
        self.reason = reason
        self.detail = detail


@dataclass(frozen=True)
class TargetLine:
    """One visual line of the paragraph as the index sees it (page space)."""

    box: Rect
    baseline: float
    #: ``(x0, x1, origin y)`` of every run of the line.
    runs: tuple[tuple[float, float, float], ...]


@dataclass(frozen=True)
class ParagraphBindTarget:
    """What the index knows; the binder never reads the index itself."""

    page_index: int
    text: str
    lines: tuple[TargetLine, ...]
    #: x where the text after the label starts; ``None`` = no label.
    label_end: float | None = None
    #: Right edge other lines of the column prove; ``None`` = not proven.
    column_right: float | None = None
    #: Left edges of the column's other paragraphs with two or more lines.
    column_starts: tuple[float, ...] = ()
    #: The paragraphs under this one in its column, top down: what has to move
    #: when it grows and there is no room.  Theirs are empty.
    below: tuple[ParagraphBindTarget, ...] = ()


def bind_target(
    page_index: int,
    text: str,
    lines: Sequence[VisualLine],
    *,
    label_end: float | None,
    column_right: float | None = None,
    column_starts: Iterable[float] = (),
) -> ParagraphBindTarget:
    return ParagraphBindTarget(
        page_index=page_index,
        text=text,
        lines=tuple(
            TargetLine(
                box=line.box,
                baseline=line.baseline,
                runs=tuple(
                    (float(r.bbox.x0), float(r.bbox.x1), float(r.origin.y)) for r in line.runs
                ),
            )
            for line in lines
        ),
        label_end=label_end,
        column_right=column_right,
        column_starts=tuple(column_starts),
    )


@dataclass(frozen=True)
class GlyphAtom:
    """One glyph of the paragraph, in reading order (user-space lengths)."""

    index: int
    glyph: PageGlyph
    line: int
    #: Offset of its first character in the paragraph text; -1 = white space
    #: the text does not show (a line end, a collapsed double space).
    text_at: int
    text: str
    #: Font size in user space.
    size: float
    #: Gap to the previous atom of the same line beyond its natural advance.
    lead: float
    #: Height above the line's baseline (superscripts).
    rise: float
    space: bool
    label: bool
    #: ``""``, ``" "`` (the text has a space no glyph paints) or a newline.
    before: str


@dataclass(frozen=True)
class SourceLayout:
    """Lines and edges of the source (user space, y up)."""

    lines: tuple[SourceLine, ...]
    baselines: tuple[float, ...]
    right: float
    pitch: float
    justification: ShareEvidence
    #: Largest narrowing of one share pair that the producer itself used.
    shrink: float
    #: Gap of a word space no glyph paints, and of two CJK glyphs side by side.
    word_gap: float
    cjk_gap: float | None


@dataclass(frozen=True)
class ParagraphSource:
    """A bound paragraph: everything the planner needs, no document handle."""

    target: ParagraphBindTarget
    atoms: tuple[GlyphAtom, ...]
    tokens: tuple[Token, ...]
    layout: SourceLayout
    shows: tuple[int, ...]


class Neighbour(Protocol):
    """What the gap rules read of a glyph, bound or about to be typed."""

    @property
    def text(self) -> str: ...
    @property
    def space(self) -> bool: ...
    @property
    def label(self) -> bool: ...
    @property
    def before(self) -> str: ...
    @property
    def line(self) -> int: ...


def atom_class(before: Neighbour | None, atom: Neighbour) -> str | None:
    """The justification class of the gap in front of ``atom``."""
    if before is None or atom.label or before.label or atom.space:
        return None
    if before.space:
        return "space"
    if atom.before == " ":
        return "gap"
    if is_cjk(before.text[-1:]) and is_cjk(atom.text[:1]):
        return "cjk"
    return None


def is_opportunity(before: Neighbour | None, atom: Neighbour) -> bool:
    """May a line start here, line-start and line-end rules aside?"""
    if before is None or atom.label or before.label:
        return False
    if before.space or atom.before:
        return True
    left, right = before.text[-1:], atom.text[:1]
    if left in _HYPHENS and left and before.line != atom.line:
        return True
    # A script change is a break in the producers measured (Word, WPS).
    return is_cjk(left) or is_cjk(right)


def bind_paragraph(
    doc: fitz.Document, page: fitz.Page, analysis: PagePass, target: ParagraphBindTarget
) -> ParagraphSource:
    """The paragraph's atoms and layout, or :class:`BindRefusal`."""
    if analysis.refusal is not None:
        raise BindRefusal(analysis.refusal)
    if not target.lines:
        raise BindRefusal("empty")
    if contains_rtl(target.text):
        raise BindRefusal("rtl")
    if any(0xAC00 <= ord(c) <= 0xD7A3 or 0x1100 <= ord(c) <= 0x11FF for c in target.text):
        # Korean breaks between words but its producers paint no space there.
        raise BindRefusal("hangul")
    members = _members(analysis, target)
    shows = {g.show for _l, g in members}
    edge = target.label_end
    label = {
        g.index for line, g in members
        if edge is not None and line == 0 and g.page_origin[0] < edge - 0.05
    }
    movable = {g.show for g in analysis.glyphs if g.show in shows and g.index not in label}
    _check_shows(doc, page, analysis, sorted(shows), shows - movable)
    atoms = _atoms(analysis, target, members, label)
    tokens, layout = _layout(target, atoms)
    return ParagraphSource(
        target=target,
        atoms=atoms,
        tokens=tokens,
        layout=layout,
        shows=tuple(sorted({a.glyph.show for a in atoms})),
    )


# =============================================================== membership


def _members(
    analysis: PagePass, target: ParagraphBindTarget
) -> list[tuple[int, PageGlyph]]:
    """``(line, glyph)`` of the paragraph in reading order."""
    x0 = min(line.box[0] for line in target.lines) - 1.0
    y0 = min(line.box[1] for line in target.lines) - 1.0
    y1 = max(line.box[3] for line in target.lines) + 1.0
    near = [
        g for g in analysis.glyphs if y0 <= g.page_origin[1] <= y1 and g.page_origin[0] >= x0
    ]
    found: dict[int, int] = {}
    blanks: list[tuple[int, PageGlyph]] = []
    for glyph in near:
        x, y = glyph.page_origin
        for number, line in enumerate(target.lines):
            inside = any(
                abs(y - origin) <= _ORIGIN_TOL
                and left - _ORIGIN_TOL <= x
                and (x < right - 1e-6 or (glyph.advance <= 1e-6 and x <= right + _ORIGIN_TOL))
                for left, right, origin in line.runs
            )
            if inside:
                if glyph.show in analysis.unbound or not glyph.trace:
                    raise BindRefusal(
                        "show_unbound", analysis.unbound.get(glyph.show, "no trace glyph")
                    )
                found[glyph.index] = number
                break
            if glyph.trace and glyph.text.isspace() and abs(y - line.baseline) <= 1.0:
                blanks.append((number, glyph))
    if not found:
        raise BindRefusal("show_unbound", "no glyph of the page stream")
    shows = {analysis.glyphs[i].show for i in found}
    # White space between the runs, and what hangs after the last glyph.
    for number, glyph in blanks:
        if glyph.index in found:
            continue
        line = target.lines[number]
        x = glyph.page_origin[0]
        if line.box[0] <= x <= line.box[2] or (
            line.box[2] - 0.5 <= x and (glyph.show in shows or x <= line.box[2] + 0.5)
        ):
            found[glyph.index] = number
    # Inside one show the stream order is the reading order as long as a step
    # back stays under one em (a TeX accent is painted over its letter).
    ordered: list[tuple[int, float, int]] = []
    last: tuple[int, int, float] | None = None
    for i in sorted(found):
        glyph, number = analysis.glyphs[i], found[i]
        x = glyph.page_origin[0]
        if last is not None and last[:2] == (number, glyph.show):
            if 0.0 < last[2] - x < font_size(analysis.shows[glyph.show]):
                x = last[2]
        last = (number, glyph.show, x)
        ordered.append((number, x, i))
    ordered.sort()
    return [(number, analysis.glyphs[i]) for number, _x, i in ordered]


_ZERO_WIDTH = "\u200b\u2060\ufeff"
_REFUSED_PROPS = (b"/ActualText", b"/Alt", b"/E ", b"/E(", b"/E<")


def _check_shows(
    doc: fitz.Document, page: fitz.Page, analysis: PagePass, shows: Sequence[int],
    fixed: Set[int],
) -> None:
    """``fixed`` are shows no edit can change (all of them list label): words
    the author gave for them stay true."""
    # Graphics states and owners belong to the page, and one plan may bind many
    # of its paragraphs: each is read once, by the first show that needs it.
    notes = analysis.notes
    for index in shows:
        show = analysis.shows[index]
        if show.op_start < 0:
            raise BindRefusal("operand_in_another_stream")
        if not show.clip.proven:
            raise BindRefusal("unproven_clip")
        if "graphics_states" not in notes:
            notes["graphics_states"] = _effective_extgstate(doc, page) or {}
        _check_graphics_state(doc, show, notes["graphics_states"])
        for at in show.mc_stack:
            mark = analysis.marked[at]
            if mark.tag == "Artifact":
                raise BindRefusal("artifact")
            if mark.tag == "OC":
                raise BindRefusal("optional_content")
            if mark.keys is None:
                # Its property list was not read: it may carry other words
                # for the text, or name an owner nobody looked at.
                raise BindRefusal("marked_content_unreadable")
            if index not in fixed and (
                mark.keys & REPLACEMENT_KEYS
                or any(key in mark.props for key in _REFUSED_PROPS)
            ):
                raise BindRefusal("replacement_text")
            if mark.mcid is None:
                continue
            for node in _owners(doc, page, notes).get(mark.mcid, ()):
                if index not in fixed and (
                    node.has_actual_text or node.has_alt or node.has_expansion
                ):
                    raise BindRefusal("replacement_text")
                if node.kind in LINKED_TYPES:
                    raise BindRefusal("linked_owner", node.kind)


def _owners(
    doc: fitz.Document, page: fitz.Page, notes: dict[str, Any]
) -> dict[int, OwnerChain]:
    """Who owns the page's marked content, read once per page pass.

    A tree that cannot be read owns nothing provably and frees nothing
    either: every show with an id is refused, never passed as unowned.
    """
    if "owner_chains" not in notes:
        try:
            notes["owner_chains"] = owner_chains(doc, page)
        except StructureUnreadable as unreadable:
            logger.info("structure tree unreadable on page %s: %s", page.number, unreadable)
            notes["owner_chains"] = None
    chains: dict[int, OwnerChain] | None = notes["owner_chains"]
    if chains is None:
        raise BindRefusal("structure_unreadable")
    return chains


def _check_graphics_state(
    doc: fitz.Document, show: ShowRecord, states: dict[str, object]
) -> None:
    """A soft mask hides by place, and a font set by ``gs`` is not ``Tf``'s."""
    masked = False
    for name in show.gs_names:
        entry = _deref_pdf_object(doc, states.get(name))
        if not isinstance(entry, dict):
            raise BindRefusal("graphics_state_unknown")
        if "Font" in entry:
            raise BindRefusal("font_in_graphics_state")
        if "SMask" in entry:
            masked = isinstance(_deref_pdf_object(doc, entry["SMask"]), dict)
    if masked:
        raise BindRefusal("soft_mask")


# ==================================================================== atoms


def font_size(show: ShowRecord) -> float:
    return show.state.size * abs(show.tm[3] * show.ctm[3])


def _atoms(
    analysis: PagePass,
    target: ParagraphBindTarget,
    members: Sequence[tuple[int, PageGlyph]],
    label: Set[int],
) -> tuple[GlyphAtom, ...]:
    """``label`` are the page glyphs (by index) of the list label."""
    text = target.text
    at = 0
    out: list[GlyphAtom] = []
    height = analysis.to_page[5]
    for number, glyph in members:
        show = analysis.shows[glyph.show]
        space = glyph.text.isspace() or glyph.text == ""
        previous = out[-1] if out else None
        same_line = previous is not None and previous.line == number
        lead = 0.0
        if previous is not None and same_line:
            lead = glyph.origin[0] - previous.glyph.origin[0] - previous.glyph.advance
        before, text_at = "", -1
        if space:
            # A tool that puts nothing between a label and its text paints a
            # blank there and says "zero-width space" about it (Google Docs).
            if at < len(text) and text[at] != "\n" and (
                text[at].isspace() or text[at] in _ZERO_WIDTH
            ):
                text_at, at = at, at + 1
        else:
            while at < len(text) and text[at].isspace():
                # The text has white space here that no glyph paints.
                before = "\n" if text[at] == "\n" or before == "\n" else " "
                at += 1
            shown = _LIGATURES.get(glyph.text, glyph.text)
            if not text.startswith(shown, at):
                raise BindRefusal(
                    "source_text_mismatch", f"{shown!r} against {text[at : at + 8]!r}"
                )
            text_at, at = at, at + len(shown)
        out.append(
            GlyphAtom(
                index=len(out),
                glyph=glyph,
                line=number,
                text_at=text_at,
                text=glyph.text,
                size=font_size(show),
                lead=lead,
                rise=(height - target.lines[number].baseline) * -1.0 + glyph.origin[1],
                space=space,
                label=glyph.index in label,
                before=before,
            )
        )
    if text[at:].strip():
        raise BindRefusal("source_text_mismatch", f"{text[at : at + 12]!r} has no glyph")
    return tuple(out)


# =================================================================== layout


def _layout(
    target: ParagraphBindTarget, atoms: tuple[GlyphAtom, ...]
) -> tuple[tuple[Token, ...], SourceLayout]:
    pairs = list(zip((None, *atoms), atoms))
    classes = [atom_class(a, b) if a is None or a.line == b.line else None for a, b in pairs]
    raw = [
        Token(
            key=b.index,
            text=b.text,
            advance=b.glyph.advance,
            lead=b.lead,
            size=b.size,
            space=b.space,
            opportunity=is_opportunity(a, b),
            hard=b.before == "\n",
        )
        for a, b in pairs
    ]
    lines: list[SourceLine] = []
    baselines: list[float] = []
    count = len(target.lines)
    for number in range(count):
        own = [atom for atom in atoms if atom.line == number]
        body = [atom for atom in own if not atom.label]
        shown = [atom for atom in body if not atom.space]
        if not shown:
            raise BindRefusal("label_without_text" if own else "empty_line")
        # Leading white space of a line belongs to the line before it.
        start = shown[0].index
        end = own[-1].index + 1
        following = next((a for a in atoms[end:] if not a.space), None)
        lines.append(
            SourceLine(start, end, shown[0].glyph.origin[0], following is None
                       or following.before == "\n")
        )
        baselines.append(shown[0].glyph.origin[1] - shown[0].rise)
    _check_left_anchoring(target, lines, raw)
    right = max(plain_end(raw, line) for line in lines)
    tracking = [0.0] + [a.glyph.spacing for a in atoms[:-1]]
    evidence = detect_justification(raw, lines, classes, tracking, right)
    word_gap = _gap("gap", evidence, raw, classes)
    cjk_gap = _gap("cjk", evidence, raw, classes)
    if count == 1:
        right = max(right, target.column_right or right)
    tokens: list[Token] = []
    shrink = 0.0
    for i, (token, name) in enumerate(zip(raw, classes)):
        atom = atoms[i]
        lead = token.lead
        share = name is not None and name in evidence.baselines
        if share and evidence.justified:
            lead -= evidence.line_shares[atom.line]
            shrink = max(shrink, evidence.baselines[name or ""] - token.lead)
        if i and atoms[i - 1].line != atom.line:
            lead = _join_lead(atoms[i - 1], atom, word_gap, cjk_gap)
            share = share or (atom_class(atoms[i - 1], atom) or "") in evidence.baselines
        tokens.append(Token(**{**token.__dict__, "lead": lead, "share": share}))
    if not evidence.justified:
        tokens = _keep_authors_breaks(tokens, lines, right)
    steps = [a - b for a, b in zip(baselines, baselines[1:])]
    if any(step <= 0 for step in steps):
        raise BindRefusal("line_order")
    pitch = median(steps) if steps else 1.2 * max(a.size for a in atoms)
    layout = SourceLayout(
        lines=tuple(
            replace(line, last_of_segment=line.end >= len(tokens) or tokens[line.end].hard)
            for line in lines
        ),
        baselines=tuple(baselines),
        right=right,
        pitch=pitch,
        justification=evidence,
        shrink=shrink if evidence.justified else 0.0,
        word_gap=word_gap or 0.25 * max(a.size for a in atoms),
        cjk_gap=cjk_gap,
    )
    return tuple(tokens), layout


def _keep_authors_breaks(
    tokens: list[Token], lines: Sequence[SourceLine], right: float
) -> list[Token]:
    """Mark a ragged line that ends although its next unit had room.

    The author ended it there (an address, a list of names): the re-set may
    not pull the next line up into it.  The index text stays as it is.
    """
    out = list(tokens)
    for line, following in zip(lines, lines[1:]):
        if line.last_of_segment:
            continue
        unit_end = units(tokens, following.start, following.end)[0][1]
        width = natural_width(tokens, line.start, unit_end)
        if line.x0 + width <= right - _AUTHOR_BREAK_SLACK * tokens[line.start].size:
            out[following.start] = replace(tokens[following.start], hard=True)
    return out


def _join_lead(
    before: GlyphAtom, atom: GlyphAtom, word_gap: float | None, cjk_gap: float | None
) -> float:
    """The gap two atoms take when a former line end lands inside a line."""
    if atom.before == " ":
        return word_gap or 0.25 * atom.size
    if cjk_gap is not None and atom_class(before, atom) == "cjk":
        return cjk_gap
    return before.glyph.spacing


def _gap(
    name: str, evidence: ShareEvidence, raw: Sequence[Token], classes: Sequence[str | None]
) -> float | None:
    """The plain gap of a class: its baseline, else the median of the source."""
    if name in evidence.baselines:
        return evidence.baselines[name]
    leads = [raw[i].lead for i, found in enumerate(classes) if found == name]
    return median(leads) if leads else None


def _check_left_anchoring(
    target: ParagraphBindTarget, lines: Sequence[SourceLine], tokens: Sequence[Token]
) -> None:
    """Every line hangs from a left edge, or the paragraph is refused."""
    if len(lines) == 1:
        return
    starts = [line.x0 for line in lines]
    first, rest = starts[0], starts[1:]
    if max(rest) - min(rest) > _START_TOL:
        raise BindRefusal("alignment", "continuation lines start apart")
    if abs(first - rest[0]) > _CENTRE_TOL:
        ends = [line.x0 + natural_width(tokens, line.start, line.end) for line in lines]
        middles = [(a + b) / 2.0 for a, b in zip(starts, ends)]
        for values in (middles, ends):
            if max(values) - min(values) <= _CENTRE_TOL:
                raise BindRefusal("alignment", "centred or right-aligned")
        if len(rest) == 1 and target.label_end is None and not any(
            abs(rest[0] - other) <= _START_TOL for other in target.column_starts
        ):
            raise BindRefusal("alignment", "one continuation line proves no edge")
