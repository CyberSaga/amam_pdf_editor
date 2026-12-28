"""U4 prototype: edits INSIDE a form occurrence, planned in page space (both use the product's own engines unmodified).

A form's bytes alone do not say where they land.  Every edit therefore reads them behind a *prefix*: the numeric graphics
state each enclosing container had at its ``Do``, the CTM there and the form's ``/Matrix``, level by level.  Behind it the
vector scanner answers in page space, and the text engine sees the show with its real, composed matrix.  Only the form's
own bytes are ever rewritten; the prefix never reaches the document.

State a container set through a NAMED resource (``gs``, ``Tf``, a colour space) cannot be repeated in front of the form,
whose names mean other resources.  :func:`prefix_of` returns those names; an edit that could depend on one refuses.
"""

from __future__ import annotations

import math
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass

import fitz
import numpy as np

from model import doc_bytes
from model.form_proto import ink, style
from model.form_proto.fork import FormEditRefused, refusal
from model.form_proto.topology import (
    RESTATING,
    AffineMatrix,
    Occurrence,
    StateOp,
    decode_name,
    dict_items,
    object_items,
    page_lineage,
    page_resources,
    resolve,
)
from model.pdf_content_ops import affine_concat, affine_invert, page_user_space_matrix
from model.text_commit.dto import RejectReason
from model.text_commit.engine import TieredCommitEngine
from model.text_commit.pdf_lexer import splice_stream
from model.text_commit.plan import PlanRejection, PreparedEdit
from model.text_commit.transforms import PageVisualFrame, page_visual_frame_or_none
from model.vector_paths.edit import plan_delete
from model.vector_paths.limits import VectorPageRefused
from model.vector_paths.scan import PAINT_NAMES, PathFlag, VectorIndex, scan_page
from utils.pdf_object_source import xref_set_key_exact

# ExtGState entries that change neither a glyph's shape nor its place nor whether it is painted
_TEXT_NEUTRAL_GS = frozenset({
    "/Type", "/SA", "/OP", "/op", "/OPM", "/BG", "/BG2", "/UCR", "/UCR2", "/TR", "/TR2", "/HT", "/FL", "/SM", "/RI",
    "/AIS", "/BM", "/CA", "/ca", "/LW", "/LC", "/LJ", "/ML", "/D",
})
# ... and those that neither stay where they are when a path moves (a soft mask does) nor widen its ink (a pen does)
_MOVE_NEUTRAL_GS = (_TEXT_NEUTRAL_GS | {"/TK"}) - {"/LW", "/LC", "/LJ", "/ML", "/D"}
# the ExtGState entries the style reading knows, and what they set; any other entry is one unknown more
_GS_FIELDS = {"/LW": "w", "/LC": "J", "/LJ": "j", "/ML": "M", "/D": "d", "/ca": "ca", "/CA": "CA"}
SHADOW_REACH = 0.25  # em between a character and a second painting of it
_COORDINATE_DIGITS = 9  # a moved path's cm, in the path's own user space


def _number(value: float, digits: int = 12) -> bytes:
    """Fixed point only: a content stream has no exponent notation."""
    text = f"{value:.{digits}f}".rstrip("0").rstrip(".")
    return (text if text not in ("", "-0", "-") else "0").encode("ascii")


def _cm(matrix: AffineMatrix) -> bytes:
    return b" ".join(_number(v) for v in matrix) + b" cm\n"


@dataclass(frozen=True)
class Prefix:
    content: bytes
    named: tuple[tuple[int, str, str], ...]  # (container xref, resource category, name) that could not be repeated


def _inherited_style(doc: fitz.Document, occurrence: Occurrence) -> dict[str, style.Value]:
    """Style field -> how a container set it, for every field whose value at the leaf came through a name."""
    out: dict[str, style.Value] = {}
    for link in occurrence.links:
        at = link.container_xref
        for op in link.call.state:
            side = op.key.rstrip("+")
            if op.key.startswith("gs:"):
                entry = _named_resource(doc, at, "ExtGState", op.names[0][1])
                keys = None if entry is None else entry.keys() - {"/Type"}
                fields = style.PEN_FIELDS if keys is None else {_GS_FIELDS.get(k, "rest") for k in keys}
                out.update({field: ("inherited", at, op.key, out.get(field)) for field in fields})
            elif side in ("fill", "stroke"):
                if op.key == side and not op.names:
                    out.pop(side, None)
                elif op.names or side in out:
                    out[side] = ("inherited", at, op.raw, out.get(side) if op.key != side else None)
            else:
                out.pop(op.key, None)
    return out


def prefix_of(occurrence: Occurrence, *, clip: bool) -> Prefix:
    """What stands in force when the leaf form's first operator runs.  ``clip`` adds every level's ``/BBox``."""
    out: list[bytes] = []
    named: list[tuple[int, str, str]] = []
    for link in occurrence.links:
        for op in link.call.state:
            if op.names:
                named.extend((link.container_xref, category, name) for category, name in op.names)
            elif not _needs_named_space(op, link.call.state):
                out.append(op.raw + b"\n")
        out.append(_cm(link.call.ctm))
        out.append(_cm(link.form.matrix))
        if clip and link.form.bbox is not None:
            x0, y0, x1, y1 = link.form.bbox
            out.append(b" ".join(_number(v) for v in (x0, y0, x1 - x0, y1 - y0)) + b" re W n\n")
    return Prefix(b"".join(out), tuple(named))


def _needs_named_space(op: StateOp, state: tuple[StateOp, ...]) -> bool:
    """An ``sc`` / ``scn`` whose colour space came from a named resource means nothing without it."""
    return op.key in ("fill+", "stroke+") and any(o.key == op.key[:-1] and o.names for o in state)


def _editable_occurrence(doc: fitz.Document, occurrence: Occurrence) -> bytes:
    why = refusal(doc, occurrence)
    if why is not None:
        raise why
    if any(link.call.in_oc or "/OC" in link.form.keys for link in occurrence.links):
        raise FormEditRefused("optional_content", "the form is painted under a layer")
    return doc.xref_stream(occurrence.leaf.xref) or b""


# ------------------------------------------------------------------------------------------------- vectors


@dataclass(frozen=True)
class FormIndex:
    """The leaf form's paths in unrotated page space.  ``index.streams`` is ``(prefix, form)``; the prefix has no row."""

    occurrence: Occurrence
    prefix: bytes
    form: bytes
    index: VectorIndex
    inherited: dict[str, style.Value]  # what the prefix could not repeat, for ``style.form_style_keys``
    fixed: str = ""  # an inherited named state that a moved path would not take along, or that makes its ink unknown


def index_form(doc: fitz.Document, occurrence: Occurrence) -> FormIndex:
    form = _editable_occurrence(doc, occurrence)
    frame = page_user_space_matrix(doc[occurrence.page_index])
    if frame is None:
        raise FormEditRefused("page_frame")
    whole = prefix_of(occurrence, clip=False)
    prefix = whole.content
    try:
        index = scan_page([prefix, form], frame, accelerated=len(form) > (1 << 20))
    except VectorPageRefused as exc:
        raise FormEditRefused("scan", exc.code) from exc
    if len(index.paths) and int(index.paths["path_start"].min()) < len(prefix):
        raise FormEditRefused("scan", "the prefix painted a path")
    fixed = _state_beyond(doc, whole, _MOVE_NEUTRAL_GS)
    fixed = fixed or next((f"/{name} scn" for _, category, name in whole.named if category == "Pattern"), "")
    return FormIndex(occurrence, prefix, form, index, _inherited_style(doc, occurrence), fixed)


def delete_paths(source: FormIndex, mask: np.ndarray) -> bytes:
    """The leaf form's bytes without the selected editable paths (``vector_paths.edit.plan_delete``)."""
    try:
        plan = plan_delete(source.index, mask, [source.prefix, source.form])
    except ValueError as exc:
        raise FormEditRefused("selection", str(exc)) from exc
    if plan.new_streams[0] is not None or plan.new_streams[1] is None:
        raise FormEditRefused("selection", "the cut left the form")
    return plan.new_streams[1]


def move_paths(source: FormIndex, mask: np.ndarray, dx: float, dy: float) -> bytes:
    """The leaf form's bytes with the selected paths shifted by ``(dx, dy)`` points of unrotated page space.

    Each path becomes ``q 1 0 0 1 tx ty cm <its bytes> Q``: a translation in the path's own user space leaves its line
    width, dashes and direction alone.  ``tx ty`` is the page shift through the inverse of the path's composed matrix."""
    index = source.index
    if mask.shape != (len(index.paths),) or mask.dtype != np.bool_:
        raise FormEditRefused("selection", "the mask is not a bool per path")
    if not (math.isfinite(dx) and math.isfinite(dy)):
        raise FormEditRefused("selection", "the shift is not finite")
    rows = np.flatnonzero(mask)
    flags = index.paths["flags"].astype(np.int64)
    if not rows.size or not bool((flags[rows] & int(PathFlag.EDITABLE)).all()):
        raise FormEditRefused("selection", "nothing selected, or a selected path is not editable")
    if bool((flags[rows] & int(PathFlag.PAGE_ANCHORED)).any()):
        raise FormEditRefused("anchored_paint", "a pattern or an ExtGState stays where it is (D21)")
    if source.fixed:
        raise FormEditRefused("inherited_state", f"{source.fixed} is in force where the form is painted")
    if bool((flags[rows] & int(PathFlag.CLIPPED)).any()) or source.occurrence.clipped:
        raise FormEditRefused("clipped", "the shifted path may leave a clip nobody measured")
    _require_inside_boxes(source, rows, dx, dy)

    pieces: list[bytes] = []
    at = 0
    base = len(source.prefix)
    for row in rows.tolist():  # paint order is byte order
        start, end = int(index.paths["path_start"][row]) - base, int(index.paths["paint_end"][row]) - base
        a, b, c, d, _, _ = affine_invert(affine_concat(as_matrix(index.paths["ctm"][row]), as_matrix(index.frame)))
        tx, ty = dx * a + dy * c, dx * b + dy * d
        shift = b"q 1 0 0 1 " + _number(tx, _COORDINATE_DIGITS) + b" " + _number(ty, _COORDINATE_DIGITS) + b" cm "
        pieces += [source.form[at:start], shift, source.form[start:end], b" Q"]
        at = end
    pieces.append(source.form[at:])
    return b"".join(pieces)


def as_matrix(values: object) -> AffineMatrix:
    """Six numbers of any kind (an array row, a ``fitz.Matrix``) as Python floats."""
    a, b, c, d, e, f = (float(v) for v in values)  # type: ignore[attr-defined]
    return (a, b, c, d, e, f)


def _require_inside_boxes(source: FormIndex, rows: np.ndarray, dx: float, dy: float) -> None:
    """The shifted ink stays inside every level's /BBox, or the move would silently cut it."""
    index = source.index
    pens = style.form_pens(source)
    frame = as_matrix(index.frame)
    levels: list[tuple[AffineMatrix, tuple[float, float, float, float] | None]] = []
    to_page = frame
    for link in source.occurrence.links:
        to_page = affine_concat(affine_concat(link.form.matrix, link.call.ctm), to_page)
        levels.append((affine_invert(to_page), link.form.bbox))
    base = len(source.prefix)
    for row in rows.tolist():
        data = source.form[int(index.paths["path_start"][row]) - base : int(index.paths["paint_end"][row]) - base]
        paint = PAINT_NAMES[int(index.paths["paint"][row])]
        try:
            if paint in style.STROKES and row not in pens:
                raise ValueError("the pen came through a name or an operand nobody read")
            points, reach = ink.extent(data, paint, pens[row] if paint in style.STROKES else None)
        except ValueError as exc:
            raise FormEditRefused("unknown_ink", str(exc)) from exc
        shifted = affine_concat(affine_concat(as_matrix(index.paths["ctm"][row]), frame), (1.0, 0.0, 0.0, 1.0, dx, dy))
        for from_page, box in levels:
            a, b, c, d, e, f = affine_concat(shifted, from_page)
            x, y = points[:, 0] * a + points[:, 1] * c + e, points[:, 0] * b + points[:, 1] * d + f
            wide, high = reach * math.hypot(a, c), reach * math.hypot(b, d)
            if box is None or not (
                (x - wide).min(initial=math.inf) >= box[0] and (x + wide).max(initial=-math.inf) <= box[2]
                and (y - high).min(initial=math.inf) >= box[1] and (y + high).max(initial=-math.inf) <= box[3]
            ):
                raise FormEditRefused("leaves_bbox", "the shifted path would be cut by the form's /BBox")


# ------------------------------------------------------------------------------------------------- text


@dataclass(frozen=True)
class FormTextPlan:
    new_form: bytes
    prepared: PreparedEdit  # its boxes are visual page space of the real page


def leaf_resources(doc: fitz.Document, occurrence: Occurrence) -> str | None:
    """The ``/Resources`` the leaf form's names mean: its own, else the page's (a leaf the page itself paints)."""
    if occurrence.leaf.own_resources:
        return object_items(doc, occurrence.leaf.xref).get("/Resources")
    return page_resources(doc, occurrence.page_xref)


@contextmanager
def projection(doc: fitz.Document, occurrence: Occurrence) -> Iterator[tuple[fitz.Document, fitz.Page]]:
    """A scratch copy of ``doc`` with one more page that paints the leaf form alone, exactly where the page does.

    Its /Contents is ``[prefix, the form's own stream]`` and its /Resources are the form's, so the text engine reads the
    real bytes at their real offsets, with the real fonts, under the composed matrix and the page's boxes."""
    data = _editable_occurrence(doc, occurrence)
    if not data:
        raise FormEditRefused("empty_form")
    prefix = prefix_of(occurrence, clip=True)
    _require_text_neutral(doc, prefix)
    _require_no_restated_text(doc, occurrence)
    if occurrence.depth > 1 and not occurrence.leaf.own_resources:
        raise FormEditRefused("leaf_without_resources", "its names mean the enclosing form's resources")
    resources = leaf_resources(doc, occurrence)
    scratch = fitz.open("pdf", doc_bytes.serialize_in_memory(doc, encryption=fitz.PDF_ENCRYPT_KEEP))
    try:
        page = scratch.new_page()
        head = int(scratch.get_new_xref())
        scratch.update_object(head, "<<>>")
        scratch.update_stream(head, prefix.content)
        for key in ("MediaBox", "CropBox", "Rotate", "UserUnit"):
            value = _inherited(doc, occurrence.page_xref, f"/{key}")
            if value is not None:
                xref_set_key_exact(scratch, page.xref, key, value)
        xref_set_key_exact(scratch, page.xref, "Resources", resources or "<<>>")
        xref_set_key_exact(scratch, page.xref, "Contents", f"[{head} 0 R {occurrence.leaf.xref} 0 R]")
        yield scratch, scratch.reload_page(page)
    finally:
        scratch.close()


def plan_text(
    doc: fitz.Document, occurrence: Occurrence, target: str, replacement: str, origin: tuple[float, float]
) -> FormTextPlan:
    """The leaf form's bytes with ``target`` (at visual page point ``origin``) replaced, as the shipped engine plans it.

    Tier 0 only: Tier 1 may grow, and its blank-region proof would read the projection, which does not hold the rest of
    the real page.  The engine's refusals come back unchanged as ``FormEditRefused("text", <RejectReason>)``."""
    with projection(doc, occurrence) as (scratch, page):
        engine = TieredCommitEngine(scratch, max_tier=0)
        return plan_text_on(
            engine, page, occurrence, target, replacement, origin, page_characters(doc[occurrence.page_index])
        )


def plan_text_on(
    engine: TieredCommitEngine, page: fitz.Page, occurrence: Occurrence, target: str, replacement: str,
    origin: tuple[float, float], painted: list[Character],
) -> FormTextPlan:
    """:func:`plan_text` on an open :func:`projection` (many targets, one projection; planning does not change it).

    ``painted`` are the :func:`page_characters` of the REAL page: the projection does not show what else paints there."""
    prepared = engine.prepare(page, target_text=target, replacement_text=replacement, expected_origin=origin)
    if isinstance(prepared, PlanRejection):
        raise FormEditRefused("text", prepared.reason)
    if prepared.replacement.stream_xref != occurrence.leaf.xref:
        raise FormEditRefused("text", RejectReason.VERIFICATION_FAILED)
    _require_painted_once(page_characters(page), painted, target, origin)
    form = page.parent.xref_stream(occurrence.leaf.xref) or b""
    return FormTextPlan(new_form=splice_stream(form, [prepared.replacement]), prepared=prepared)


Character = tuple[str, float, float, tuple[float, float, float, float], float]  # what, origin, box, size


def visual_frame(page: fitz.Page) -> PageVisualFrame:
    frame = page_visual_frame_or_none(page)
    if frame is None:
        raise FormEditRefused("page_frame")
    return frame


def page_characters(page: fitz.Page) -> list[Character]:
    """Every non-blank extracted character, its origin, its box and its font size, in visual page space."""
    turn = visual_frame(page).quarter_turn  # extraction answers in the unrotated page

    def seen(char: dict) -> tuple[float, float, tuple[float, float, float, float]]:
        point, box = fitz.Point(char["origin"]) * turn, fitz.Rect(char["bbox"]) * turn
        return point.x, point.y, (box.x0, box.y0, box.x1, box.y1)

    return [
        (char["c"], *seen(char), float(span["size"]))
        for block in page.get_text("rawdict")["blocks"] for line in block.get("lines", ())
        for span in line["spans"] for char in span["chars"] if not char["c"].isspace()
    ]


def _require_painted_once(
    projected: list[Character], painted: list[Character], target: str, origin: tuple[float, float]
) -> None:
    """A second painting of the target on the real page (a shadow, a drawn bold, another occurrence) would keep the old text."""
    wanted = "".join(target.split())
    starts = [k for k, c in enumerate(projected) if c[0] == wanted[:1] and math.dist(c[1:3], origin) <= 1.0]
    if not starts:
        raise FormEditRefused("target_not_bound", "no extracted character at the origin")
    first = min(starts, key=lambda k: math.dist(projected[k][1:3], origin))
    own = projected[first : first + len(wanted)]
    if "".join(c[0] for c in own) != wanted:
        raise FormEditRefused("target_not_bound", "the extracted characters do not spell the target")
    letters = {c[0] for c in own}
    near = [c for c in painted if c[0] in letters]
    for char, x, y, _, size in own:  # each painted character is the target's own once; what is left over is a copy
        mine = next((c for c in near if c[0] == char and math.dist(c[1:3], (x, y)) <= 0.05), None)
        if mine is None:
            raise FormEditRefused("target_not_bound", "the page does not show the target where the form paints it")
        near.remove(mine)
    for char, x, y, _, size in own:
        if any(c[0] == char and math.dist(c[1:3], (x, y)) < SHADOW_REACH * size for c in near):
            raise FormEditRefused("painted_twice")


def _require_text_neutral(doc: fitz.Document, prefix: Prefix) -> None:
    # an inherited Tf leaves the projected show without a font: the engine refuses it by itself
    beyond = _state_beyond(doc, prefix, _TEXT_NEUTRAL_GS)
    if beyond:
        raise FormEditRefused("inherited_state", f"{beyond} is in force where the form is painted")


def _state_beyond(doc: fitz.Document, prefix: Prefix, neutral: frozenset[str]) -> str:
    """The first inherited ``gs`` that is unreadable or sets something outside ``neutral``; ``""`` for none."""
    for container, category, name in prefix.named:
        if category != "ExtGState":
            continue
        entry = _named_resource(doc, container, category, name)
        if entry is None or any(
            key not in neutral and not (key == "/SMask" and (resolve(doc, value) or "").strip() == "/None")
            for key, value in entry.items()
        ):
            return f"/{name} gs"
    return ""


def _require_no_restated_text(doc: fitz.Document, occurrence: Occurrence) -> None:
    """Marked content open around a ``Do`` holds the form's text too: /ActualText and its kin would keep the old one."""
    for link in occurrence.links:
        for mark in link.call.marked:
            keys = mark.keys
            if mark.properties is not None:
                entry = _named_resource(doc, link.container_xref, "Properties", mark.properties)
                keys = None if entry is None else frozenset(decode_name(k) for k in entry)
            if keys is None or keys & RESTATING:
                raise FormEditRefused("marked_content", f"/{mark.tag} around the form may restate its text")


def _named_resource(doc: fitz.Document, container: int, category: str, name: str) -> dict[str, str] | None:
    items = object_items(doc, container)
    if items.get("/Type", "").strip() == "/Page":
        resources = page_resources(doc, container)
    else:
        resources = items.get("/Resources")
    entries = dict_items(doc, (dict_items(doc, resources) or {}).get(f"/{category}")) or {}
    return next((dict_items(doc, v) for k, v in entries.items() if decode_name(k) == name), None)


def _inherited(doc: fitz.Document, page_xref: int, key: str) -> str | None:
    """A page attribute's value, its own or inherited, with references resolved."""
    values = (resolve(doc, items.get(key)) for items in page_lineage(doc, page_xref))
    return next((value for value in values if value is not None), None)
