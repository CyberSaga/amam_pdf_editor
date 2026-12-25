"""U4 prototype: exchange characters of text INSIDE a form, glyph by glyph (kerned ``TJ`` arrays, custom encodings).

The shipped Tier 0 engine binds one whole show and one string; a typeset page (one kerned array per line, a private
``/Differences`` encoding) never gets that far, in a form or on a page.  This module covers one narrow case of it:

* the replacement has as many characters, whitespace in the same places;
* every new character is one the SAME form already paints with the SAME font resource, so its code, its glyph and its width
  are the document's own (what a code means is read off MuPDF's extraction at the glyph's computed origin, not guessed from
  an encoding);
* the total advance of every show, word spacing included, stays the same, so nothing after the change moves.

Only bytes inside string operands change: no kern, no operator, no other show.  Everything else refuses.
"""

from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import dataclass

import fitz
import numpy as np

from model.form_proto.edits import page_characters, projection, visual_frame
from model.form_proto.fork import FormEditRefused
from model.form_proto.topology import (
    RESTATING,
    AffineMatrix,
    Occurrence,
    decode_name,
    dict_items,
    object_items,
    page_resources,
    resolve,
)
from model.pdf_content_ops import affine_concat, affine_point
from model.text_commit.glyph_boxes import TjSpan, tj_item_spans
from model.text_commit.pdf_lexer import TokenKind, decode_hex_string, decode_literal_string
from model.text_commit.replay import McWrapper, PageReplay, ShowOp, replay_page_streams

ORIGIN_TOLERANCE = 0.05  # pt between a computed glyph origin and the extracted character
MAX_GLYPHS = 20_000
_SIMPLE = frozenset({"/Type1", "/TrueType", "/MMType1"})


@dataclass(frozen=True)
class Glyph:
    show: int  # position in the replay
    item: int  # position among the show's operand items
    at: int  # byte of the item's decoded string
    font: str
    code: int
    width: float  # 1/1000 em
    origin: tuple[float, float]  # visual page space
    size: float  # visual points
    char: str | None  # what MuPDF extracts there, several characters for a ligature; None: nothing, or a blank


@dataclass(frozen=True)
class GlyphTextPlan:
    new_form: bytes
    boxes: tuple[tuple[float, float, float, float], ...]  # visual page space: everything the change can repaint
    changed: int  # glyphs


@dataclass(frozen=True)
class FormText:
    """The leaf form's glyphs as this occurrence paints them; many targets can be planned on one."""

    prefix: bytes
    form: bytes
    to_visual: AffineMatrix
    widths: dict[str, dict[int, float]]
    properties: dict[str, frozenset[str]]  # the resource name of a marked-content property list -> its keys
    replay: PageReplay
    items: tuple[tuple[TjSpan, ...] | None, ...]
    glyphs: tuple[Glyph, ...]
    boxes: dict[int, tuple[float, float, float, float]]  # glyph -> its character's box
    page_chars: tuple[tuple[str, float, float], ...]  # every non-blank character of the REAL page


def read_form_text(doc: fitz.Document, occurrence: Occurrence) -> FormText:
    with projection(doc, occurrence) as (scratch, page):
        head, leaf = (int(x) for x in page.get_contents())
        prefix, form = scratch.xref_stream(head) or b"", scratch.xref_stream(leaf) or b""
        frame = visual_frame(page).visual
        chars = [c[:4] for c in page_characters(page)]
    to_visual: AffineMatrix = (frame.a, frame.b, frame.c, frame.d, frame.e, frame.f)
    resources = (
        object_items(doc, occurrence.leaf.xref).get("/Resources") if occurrence.leaf.own_resources
        else page_resources(doc, occurrence.page_xref)[1]
    )
    widths = _simple_font_widths(doc, resources)
    replay, items, glyphs = _glyphs(prefix, form, widths, to_visual)
    glyphs, boxes = _with_characters(glyphs, chars)
    real = tuple((c, x, y) for c, x, y, _, _ in page_characters(doc[occurrence.page_index]))
    return FormText(prefix, form, to_visual, widths, _properties(doc, resources), replay, items, tuple(glyphs), boxes, real)


def plan_exchange(text: FormText, target: str, replacement: str, origin: tuple[float, float]) -> GlyphTextPlan:
    """The form's bytes with ``target``, whose first character stands at visual page point ``origin``, replaced."""
    if len(target) != len(replacement) or any(
        a.isspace() != b.isspace() or (a.isspace() and a != b) for a, b in zip(target, replacement, strict=True)
    ):
        raise FormEditRefused("length_changed", "characters are exchanged one for one, spaces stay")
    if target == replacement or not target or target[0].isspace():
        raise FormEditRefused("no_change")
    wanted = "".join(replacement.split())
    codes = _codes(text.glyphs)
    new_codes: dict[int, int] = {}
    at = 0
    for k in _bind(text, "".join(target.split()), origin):
        glyph = text.glyphs[k]
        char = wanted[at : at + len(glyph.char or "")]
        at += len(char)
        if glyph.char == char:
            continue
        found = codes.get((glyph.font, char), set())
        if len(found) != 1:
            raise FormEditRefused("no_code_for_character" if not found else "ambiguous_code")
        new_codes[k] = next(iter(found))
    _require_editable_shows(text, new_codes)
    _require_painted_once(text, new_codes)
    per_show: dict[int, float] = defaultdict(float)
    for k, code in new_codes.items():
        glyph = text.glyphs[k]
        show = text.replay.shows[glyph.show]
        per_show[glyph.show] += (text.widths[glyph.font][code] - glyph.width) / 1000.0 * show.font_size
        per_show[glyph.show] += show.word_spacing * ((code == 32) - (glyph.code == 32))  # Tw follows the code, not the look
    if any(abs(delta) > 1e-6 for delta in per_show.values()):
        raise FormEditRefused("advance_changed", "the text after it would move")
    new_form = _spliced(text, new_codes)
    _prove(text, new_form, new_codes)
    return GlyphTextPlan(new_form=new_form, boxes=_repainted(text, new_codes), changed=len(new_codes))


# ------------------------------------------------------------------------------------------------- reading


def _properties(doc: fitz.Document, resources: str | None) -> dict[str, frozenset[str]]:
    entries = dict_items(doc, (dict_items(doc, resources) or {}).get("/Properties")) or {}
    read = {decode_name(name): dict_items(doc, value) for name, value in entries.items()}
    return {name: frozenset(k.lstrip("/") for k in items) for name, items in read.items() if items is not None}


def _simple_font_widths(doc: fitz.Document, resources: str | None) -> dict[str, dict[int, float]]:
    """Font resource name -> code -> width, for simple fonts that state their widths."""
    out: dict[str, dict[int, float]] = {}
    fonts = dict_items(doc, (dict_items(doc, resources) or {}).get("/Font")) or {}
    for name, value in fonts.items():
        font = dict_items(doc, value) or {}
        listed = resolve(doc, font.get("/Widths"))
        if font.get("/Subtype", "").strip() not in _SIMPLE or listed is None or " R" in listed:
            continue
        try:
            first = int(resolve(doc, font.get("/FirstChar")) or "")
            values = [float(v) for v in listed.strip().strip("[]").split()]
        except ValueError:
            continue
        if 0 <= first <= 255 and values and all(math.isfinite(v) for v in values):
            out[decode_name(name)] = {first + k: v for k, v in enumerate(values) if first + k <= 255}
    return out


def _glyphs(
    prefix: bytes, form: bytes, widths: dict[str, dict[int, float]], to_visual: AffineMatrix
) -> tuple[PageReplay, tuple[tuple[TjSpan, ...] | None, ...], list[Glyph]]:
    """The glyphs of every show whose origins the document proves; the others contribute none (and bind to nothing)."""
    replay = replay_page_streams([(1, prefix), (2, form)])
    if replay.refusal_reason is not None or replay.malformed:
        raise FormEditRefused("text_replay", replay.refusal_reason or "malformed")
    items = tuple(tj_item_spans(form, show) if show.stream_xref == 2 else None for show in replay.shows)
    out: list[Glyph] = []
    for number, (show, spans) in enumerate(zip(replay.shows, items, strict=True)):
        font = decode_name(show.font_resource or "")
        table = widths.get(font)
        if spans is None or table is None or not show.origin_reliable or show.operator not in ("Tj", "TJ"):
            continue
        glyphs = _show_glyphs(form, number, show, spans, font, table, to_visual)
        out += glyphs or []
        if len(out) > MAX_GLYPHS:
            raise FormEditRefused("too_many_glyphs")
    return replay, items, out


def _show_glyphs(
    form: bytes, number: int, show: ShowOp, spans: tuple[TjSpan, ...], font: str, table: dict[int, float],
    to_visual: AffineMatrix,
) -> list[Glyph] | None:
    total = affine_concat(affine_concat(_floats(show.tm), _floats(show.ctm)), to_visual)
    th = show.hscale / 100.0
    size = show.font_size * math.hypot(total[2], total[3])
    if not all(math.isfinite(v) for v in (*total, th, size, show.char_spacing, show.word_spacing, show.rise)):
        return None
    cursor = 0.0
    out: list[Glyph] = []
    for k, span in enumerate(spans):
        if span.kind == "kern":
            cursor -= (span.kern or 0.0) / 1000.0 * show.font_size * th
            continue
        for at, code in enumerate(_decoded(form, span)):
            if code not in table:
                return None
            origin = affine_point(total, cursor, show.rise)
            out.append(Glyph(number, k, at, font, code, table[code], origin, abs(size), None))
            spacing = show.char_spacing + (show.word_spacing if code == 32 else 0.0)
            cursor += (table[code] / 1000.0 * show.font_size + spacing) * th
    return out if math.isfinite(cursor) else None


def _floats(matrix: object) -> AffineMatrix:
    a, b, c, d, e, f = (float(v) for v in matrix)  # type: ignore[attr-defined]
    return (a, b, c, d, e, f)


def _decoded(form: bytes, span: TjSpan) -> bytes:
    raw = form[span.start : span.end]
    return decode_hex_string(raw) if span.token_kind is TokenKind.HEXSTRING else decode_literal_string(raw)


def _with_characters(
    glyphs: list[Glyph], chars: list
) -> tuple[list[Glyph], dict[int, tuple[float, float, float, float]]]:
    """Each glyph with the one character extracted at its origin; none when several claim it or it claims several."""
    if not glyphs or not chars:
        return glyphs, {}
    where = np.array([(x, y) for _, x, y, _ in chars])
    order = np.argsort(where[:, 0], kind="stable")
    xs = where[order, 0]
    claims: dict[int, list[int]] = defaultdict(list)
    for k, glyph in enumerate(glyphs):
        x, y = glyph.origin
        lo = np.searchsorted(xs, x - ORIGIN_TOLERANCE, "left")
        hi = np.searchsorted(xs, x + ORIGIN_TOLERANCE, "right")
        near = [int(c) for c in order[lo:hi] if math.hypot(where[c, 0] - x, where[c, 1] - y) <= ORIGIN_TOLERANCE]
        claims[k] = near
    claimed: dict[int, int] = defaultdict(int)
    for near in claims.values():
        for c in near:
            claimed[c] += 1
    out, boxes = [], {}
    for k, glyph in enumerate(glyphs):
        near = claims[k]
        if len(near) == 1 and claimed[near[0]] == 1:
            char, x, y, box = chars[near[0]]
            rest = near[0] + 1  # the other letters of a ligature: MuPDF puts them, without extent, where the glyph ends
            advance = glyph.width / 1000.0 * glyph.size + ORIGIN_TOLERANCE
            while (
                rest < len(chars) and not claimed.get(rest) and _flat(chars[rest][3])
                and math.dist(chars[rest][1:3], (x, y)) <= advance
            ):
                char += chars[rest][0]
                rest += 1
            out.append(Glyph(**{**glyph.__dict__, "char": char}))
            boxes[k] = box
        else:
            out.append(glyph)
    return out, boxes


def _flat(box: tuple[float, float, float, float]) -> bool:
    return min(box[2] - box[0], box[3] - box[1]) < 0.01


# ------------------------------------------------------------------------------------------------- planning


def _codes(glyphs: tuple[Glyph, ...]) -> dict[tuple[str, str], set[int]]:
    """(font, character) -> its codes, from codes that stand for one and the same character everywhere in the form."""
    meaning: dict[tuple[str, int], set[str | None]] = defaultdict(set)
    for glyph in glyphs:
        meaning[glyph.font, glyph.code].add(glyph.char)
    out: dict[tuple[str, str], set[int]] = defaultdict(set)
    for (font, code), chars in meaning.items():
        known = chars - {None}
        if len(known) == 1:
            out[font, next(iter(known)) or ""].add(code)
    return out


def _bind(text: FormText, wanted: str, origin: tuple[float, float]) -> list[int]:
    """The glyphs that spell ``wanted`` in paint order from ``origin`` on (glyphs without a character are blanks)."""
    starts = [
        k for k, g in enumerate(text.glyphs)
        if g.char is not None and wanted.startswith(g.char) and math.dist(g.origin, origin) <= ORIGIN_TOLERANCE
    ]
    if not starts and sum(math.dist(g.origin, origin) <= ORIGIN_TOLERANCE for g in text.glyphs) > 1:
        raise FormEditRefused("painted_twice")
    if len(starts) != 1:
        raise FormEditRefused("target_not_bound", f"{len(starts)} glyphs at the origin")
    out: list[int] = []
    k, at = starts[0], 0
    while at < len(wanted):
        char = text.glyphs[k].char if k < len(text.glyphs) else ""
        if char is not None:
            if not char or not wanted.startswith(char, at):
                raise FormEditRefused("target_not_bound", "the glyphs do not spell the target")
            out.append(k)
            at += len(char)
        k += 1
    return out


def _require_editable_shows(text: FormText, new_codes: dict[int, int]) -> None:
    for number in {text.glyphs[k].show for k in new_codes}:
        show = text.replay.shows[number]
        if show.render_mode not in (0, 1, 2):
            raise FormEditRefused("render_mode")
        wrappers = text.replay.wrappers_for(show)
        if len(wrappers) != show.mc_depth or not all(_restates_nothing(text, w) for w in wrappers):
            raise FormEditRefused("marked_content")


def _restates_nothing(text: FormText, wrapper: McWrapper) -> bool:
    """Neither a layer nor a property that repeats the text (/ActualText and its kin would keep the old one)."""
    if wrapper.tag is None or wrapper.tag.lstrip("/") == "OC":
        return False
    keys: frozenset[str] | None = frozenset(k.lstrip("/") for k in wrapper.props_dict_keys)
    if wrapper.props_kind == "name":
        keys = text.properties.get(decode_name(wrapper.props_name or ""))
    elif wrapper.props_kind not in ("none", "dict"):
        return False
    return keys is not None and not keys & RESTATING


def _require_painted_once(text: FormText, new_codes: dict[int, int]) -> None:
    """A second copy of the character on the page (a drawn bold, a shadow) would keep the old text."""
    for k in new_codes:
        glyph = text.glyphs[k]
        reach = 0.25 * glyph.size
        twins = sum(g.code == glyph.code and math.dist(g.origin, glyph.origin) < reach for g in text.glyphs)
        here = sum(c == glyph.char and math.dist((x, y), glyph.origin) < reach for c, x, y in text.page_chars)
        if twins != 1 or here != 1:
            raise FormEditRefused("painted_twice")


def _spliced(text: FormText, new_codes: dict[int, int]) -> bytes:
    edits: dict[tuple[int, int], dict[int, int]] = defaultdict(dict)
    for k, code in new_codes.items():
        glyph = text.glyphs[k]
        edits[glyph.show, glyph.item][glyph.at] = code
    pieces: list[bytes] = []
    at = 0
    spans = [((text.items[show] or ())[item], new) for (show, item), new in edits.items()]
    for span, new in sorted(spans, key=lambda e: e[0].start):
        data = bytearray(_decoded(text.form, span))
        for position, code in new.items():
            data[position] = code
        pieces += [text.form[at : span.start], _string(bytes(data), span.token_kind)]
        at = span.end
    return b"".join([*pieces, text.form[at:]])


def _string(data: bytes, kind: TokenKind) -> bytes:
    if kind is TokenKind.HEXSTRING:
        return b"<" + data.hex().encode("ascii") + b">"
    out = bytearray(b"(")
    for byte in data:
        out += b"\\" + bytes([byte]) if byte in b"()\\" else bytes([byte]) if 32 <= byte < 127 else b"\\%03o" % byte
    return bytes(out + b")")


def _prove(text: FormText, new_form: bytes, new_codes: dict[int, int]) -> None:
    """Read the new bytes back: every glyph is the planned one, and no glyph outside a changed stretch moved."""
    replay, _, glyphs = _glyphs(text.prefix, new_form, text.widths, text.to_visual)
    stretches = _stretches(text, new_codes)
    ok = len(glyphs) == len(text.glyphs) and len(replay.shows) == len(text.replay.shows)
    for k, (new, old) in enumerate(zip(glyphs, text.glyphs, strict=False)):
        moved = math.dist(new.origin, old.origin) > 1e-6
        inside = any(first < k <= last for first, last in stretches)
        ok = ok and new.code == new_codes.get(k, old.code) and (not moved or inside)
        ok = ok and (new.show, new.item, new.at, new.font) == (old.show, old.item, old.at, old.font)
    if not ok:
        raise FormEditRefused("verification_failed")


def _stretches(text: FormText, new_codes: dict[int, int]) -> list[tuple[int, int]]:
    """First and last changed glyph of every show the change touches."""
    by_show: dict[int, list[int]] = defaultdict(list)
    for k in new_codes:
        by_show[text.glyphs[k].show].append(k)
    return [(min(ks), max(ks)) for ks in by_show.values()]


def _repainted(text: FormText, new_codes: dict[int, int]) -> tuple[tuple[float, float, float, float], ...]:
    out = []
    for first, last in _stretches(text, new_codes):
        rect = fitz.Rect()
        for k in range(first, last + 1):
            if k in text.boxes:
                rect |= fitz.Rect(text.boxes[k])
        out.append((rect.x0, rect.y0, rect.x1, rect.y1))
    return tuple(out)
