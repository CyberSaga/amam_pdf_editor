"""Card B5 (design plan Step 4): selection queries over a VectorIndex.

Geometry is the path as constructed, in unrotated page space (D18).  A click takes the topmost candidate that has
ink under it.  Given the page's ``probe.PageInk`` (``ink=``, built from the same streams as the index), the real page
rendered around the click decides whether there is ink at all (no ink: no pick), and a row the probe can draw is
picked only where its own ink meets that real ink (B7 D8): fill-only rows, and stroking rows with a known pen.  Every
other row keeps the bytes-only test behind that gate; without ``ink`` every row keeps it, ungated: a stroke within max(tolerance, half its page-space
width) of a segment or a round dot, and the fill (non-zero or even-odd by the paint operator) with segments.subpath
as the contour topology.  In that test a part whose KNOWN alpha (the paint table, 6c C-1) is below ``probe.VISIBLE``
/ 255 never hits: the fill part by its fill alpha, the stroke part and the round dots by the stroke alpha, judged
apart; an unknown alpha (NaN) keeps the hit (C-5).  Touch and contain are marquee tests.  Design:
plans/b5-fill-topology-clipped-design.md.

numpy is imported here only; the module is imported lazily by the model.
"""

from __future__ import annotations

from typing import Literal

import logging
import math
import time

import numpy as np

from model.vector_paths import limits, probe
from model.vector_paths.scan import PAINT_NAMES, PathFlag, VectorIndex

Rect = tuple[float, float, float, float]
logger = logging.getLogger(__name__)

_clock = time.perf_counter  # the click deadline's clock (tests replace it)


class _NoPick(Exception):
    """The click picks nothing and stops both passes of select_counting_skipped (never a lower row)."""

    reason: str | None = None  # a subclass names it; None reads as a blank click


class _ClickDeadline(_NoPick):
    """A click's candidate walk passed limits.CLICK_DEADLINE_S (D9)."""

    reason = "timed_out"


class _ClickUnresolved(_NoPick):
    """The topmost reached row would win only through ink the index cannot resolve (a clipped dot, D11)."""

    reason = "unresolved"

EDGE_BATCH = 65536  # edges per numpy crossing pass; a module constant so tests can force a batch break
CUBIC_EXTRA = 0.0025  # pt: one-sided allowance for a fill click beside a cubic (the stored chords are 0.01 pt)

_EDITABLE = int(PathFlag.EDITABLE)
_STROKE = frozenset({"S", "s", "B", "B*", "b", "b*"})
_FILL = frozenset({"f", "F", "f*", "B", "B*", "b", "b*"})
_EVEN_ODD = frozenset({"f*", "B*", "b*"})
_MODES = ("click", "touch", "contain")
_HOW = ("replace", "add", "toggle")


def _cached(index: VectorIndex) -> dict:
    """Per-index derived arrays (an index never changes after the scan): computed once, not per query."""
    cache = index.__dict__.get("_query_cache")
    if cache is None:
        cache = index.__dict__["_query_cache"] = {}
    return cache


def warm(index: VectorIndex) -> None:
    """Build every per-index query array now (called when the index is installed)."""
    cache = _cached(index)
    editable, countable = _editable(index), _countable(index)
    cache["eligible"] = editable | countable
    _click_arrays(index)


def resident_bytes(index: VectorIndex) -> int:
    """Bytes held by pen and paint metadata and query caches beyond the base index tables (the page ink included)."""
    total = sum(int(t.nbytes) for t in (index.pens, index.pen_id, index.paints, index.paint_id, index.clips))
    for value in _cached(index).values():
        total += _bytes_of(value)
    return total


def _bytes_of(value: object) -> int:
    if isinstance(value, np.ndarray):
        return int(value.nbytes)
    if isinstance(value, (bytes, bytearray)):
        return len(value)
    if isinstance(value, tuple):
        return sum(_bytes_of(v) for v in value)
    if isinstance(value, probe.PageInk):
        return int(value.nbytes)
    raise TypeError(f"uncounted query cache entry {type(value).__name__}")


def _click_arrays(index: VectorIndex) -> tuple:
    cache = _cached(index)
    if "click" not in cache:
        paths = index.paths
        codes_ = paths["paint"].astype(np.int64)
        lw = paths["line_width"].astype(np.float64)
        half = np.where(np.isfinite(lw) & (lw > 0), lw / 2.0, 0.0)
        stroke_row = np.array([name in _STROKE for name in PAINT_NAMES], dtype=bool)[codes_]
        pen_id = index.pen_id.astype(np.int64)
        known = pen_id >= 0
        # The probe's broad phase reaches the farthest ink a known pen draws: a square cap's corner (sqrt 2) and a
        # miter spike (at most the miter limit), in page space, plus two probe pixels for anti-aliasing and hairlines.
        reach = np.zeros(len(paths))
        if known.any():
            pen = index.pens[pen_id[known]]
            factor = np.maximum(np.where(pen["cap"] == 2, math.sqrt(2.0), 1.0), np.where(pen["join"] == 0, pen["miter"], 1.0))
            reach[known] = half[known] * factor
        reach += 2.0 / probe.ZOOM
        cache["click"] = (
            paths["bbox"].astype(np.float64),
            codes_,
            stroke_row,
            np.array([name in _FILL for name in PAINT_NAMES], dtype=bool)[codes_],
            half,
            reach,
            probe.probeable(index, np.arange(len(paths)), known),
        )
    return cache["click"]


def _invisible(index: VectorIndex) -> tuple[np.ndarray, np.ndarray]:
    """(fill part invisible, stroke part invisible) per row: the KNOWN alpha of the row's paint is below VISIBLE / 255
    (6c C-1).  NaN (unknown) compares False and keeps today's hit (C-5); an index without a paint id per row has no
    known alpha."""
    cache = _cached(index)
    if "invisible" not in cache:
        n = len(index.paths)
        fill = np.zeros(n, dtype=bool)
        stroke = np.zeros(n, dtype=bool)
        if n and len(index.paint_id) == n and len(index.paints):
            ids = index.paint_id.astype(np.int64)
            ok = (ids >= 0) & (ids < len(index.paints))
            limit = probe.VISIBLE / 255.0
            with np.errstate(invalid="ignore"):
                fill[ok] = index.paints["fill_alpha"][ids[ok]].astype(np.float64) < limit
                stroke[ok] = index.paints["stroke_alpha"][ids[ok]].astype(np.float64) < limit
        cache["invisible"] = (fill, stroke)
    return cache["invisible"]


def _editable(index: VectorIndex) -> np.ndarray:
    cache = _cached(index)
    if "editable" not in cache:
        cache["editable"] = (index.paths["flags"].astype(np.int64) & _EDITABLE) != 0
    return cache["editable"]


_HAIRLINE = 1.0  # pt: the thinnest line or fill a viewer draws covers one device pixel, whatever its size
_CLIP_MARGIN = 1e-3  # pt: outward rounding of the ink bound (MuPDF works in float32), plus a relative part


def _clip_rects(index: VectorIndex) -> np.ndarray:
    """(len(index.clips), 4) float64: the clip in force at each clipped row as one page-space rectangle, or the empty
    rectangle (+inf, +inf, -inf, -inf) where it is not proved to be one (plans/a5-clipped-design.md)."""
    clips, paths, seg = index.clips, index.paths, index.segments
    unknown = np.array([np.inf, np.inf, -np.inf, -np.inf])
    out = np.tile(unknown, (len(clips), 1))
    setters = np.unique(clips["by"][clips["by"] >= 0].astype(np.int64))
    if not len(setters):
        return out
    rect = np.tile(unknown, (len(setters), 1))
    flags = paths["flags"][setters].astype(np.int64)
    count = paths["seg_count"][setters]
    bad = int(PathFlag.IMPURE | PathFlag.SPANS_STREAMS | PathFlag.IN_OC | PathFlag.CTM_SINGULAR)
    shape = np.flatnonzero(((flags & bad) == 0) & ((count == 3) | (count == 4)))  # an open one is closed by the clip
    if len(shape):
        first = paths["seg_start"][setters[shape]].astype(np.int64)
        last = first + count[shape] - 1
        rows = first[:, None] + np.arange(3)
        corner = np.empty((len(shape), 4, 2))
        corner[:, :3, 0], corner[:, :3, 1] = seg["x0"][rows], seg["y0"][rows]
        corner[:, 3, 0], corner[:, 3, 1] = seg["x1"][first + 2], seg["y1"][first + 2]
        chained = (seg["x1"][rows[:, :2]] == seg["x0"][rows[:, 1:]]) & (seg["y1"][rows[:, :2]] == seg["y0"][rows[:, 1:]])
        one = (seg["subpath"][first] == seg["subpath"][last]) & ~seg["from_cubic"][rows].any(axis=1) & ~seg["from_cubic"][last]
        closed = (count[shape] == 3) | (
            (seg["x0"][last] == corner[:, 3, 0]) & (seg["y0"][last] == corner[:, 3, 1])
            & (seg["x1"][last] == corner[:, 0, 0]) & (seg["y1"][last] == corner[:, 0, 1])
        )
        same = corner == np.roll(corner, -1, axis=1)  # (k, side, axis): which coordinate each side keeps
        turns = (same[:, :, 0] != same[:, :, 1]).all(axis=1) & (same[:, 0, 0] == same[:, 2, 0]) & (same[:, 0, 0] != same[:, 1, 0])
        low, high = corner.min(axis=1), corner.max(axis=1)
        ok = chained.all(axis=1) & one & closed & turns & (same[:, 1, 0] == same[:, 3, 0])
        # opposite sides on opposite edges: a path walked back over itself repeats a corner
        ok &= (corner[:, 0] != corner[:, 2]).all(axis=1) & (corner[:, 1] != corner[:, 3]).all(axis=1)
        rect[shape[ok]] = np.concatenate([low[ok], high[ok]], axis=1)
    # the setter's own row names the clip it was intersected with; pointer doubling folds the chains
    at = np.searchsorted(clips["path"], setters)
    nested = (at < len(clips)) & (clips["path"][np.minimum(at, len(clips) - 1)] == setters)
    outer = np.where(nested, clips["by"][np.minimum(at, len(clips) - 1)], -1).astype(np.int64)
    rect[outer < -1] = unknown
    parent = np.where(outer >= 0, np.searchsorted(setters, outer), -1)
    while (parent >= 0).any():
        k = np.flatnonzero(parent >= 0)
        above = rect[parent[k]]
        low, high = np.maximum(rect[k, :2], above[:, :2]), np.minimum(rect[k, 2:], above[:, 2:])
        parent_next = parent[parent[k]]
        rect[k, :2], rect[k, 2:] = low, high
        parent[k] = parent_next
    named = clips["by"] >= 0
    out[named] = rect[np.searchsorted(setters, clips["by"][named])]
    return out


def inside_clip(index: VectorIndex, delta: tuple[float, float] = (0.0, 0.0)) -> np.ndarray:
    """Bool per path: no clip applies, or the whole ink shifted by ``delta`` (page space) is proved to lie strictly
    inside the clip in force, so the clip removes nothing there.  The ink bound is the path's box grown by the reach of
    its pen, by a hairline for a stroke or a thin fill, and by the rounding margin."""
    cache = _cached(index)
    if "clip_room" not in cache:
        clips = index.clips
        rows = clips["path"].astype(np.int64)
        box = index.paths["bbox"][rows].astype(np.float64)
        stroke = np.array([name in _STROKE for name in PAINT_NAMES], dtype=bool)[index.paths["paint"][rows].astype(np.int64)]
        thin = np.minimum(box[:, 2] - box[:, 0], box[:, 3] - box[:, 1]) < _HAIRLINE
        with np.errstate(invalid="ignore"):
            reach = np.where(stroke, index.paths["line_width"][rows].astype(np.float64) / 2.0 * clips["spike"], 0.0)
        reach += np.where(stroke | thin, _HAIRLINE, 0.0) + _CLIP_MARGIN
        reach += 8 * float(np.finfo(np.float32).eps) * np.abs(box).max(axis=1, initial=0.0)
        rect = _clip_rects(index)
        # how far each row may go left, down, right and up; NaN or no room = not proved
        room = np.concatenate([rect[:, :2] - (box[:, :2] - reach[:, None]), rect[:, 2:] - (box[:, 2:] + reach[:, None])], axis=1)
        room[(index.paths["flags"][rows].astype(np.int64) & int(PathFlag.DEGENERATE)) != 0] = np.nan
        cache["clip_room"] = room
    room = cache["clip_room"]
    inside = (index.paths["flags"].astype(np.int64) & int(PathFlag.CLIPPED)) == 0
    if len(room):
        d = np.array([float(delta[0]), float(delta[1])])
        stays = (room[:, :2] < 0) & (room[:, 2:] > 0) & (room[:, :2] < d) & (room[:, 2:] > d)
        inside[index.clips["path"]] = stays.all(axis=1)
    return inside


def movable_rows(index: VectorIndex) -> np.ndarray:
    """The rows a move may shift (D21 revision 11; owner 11-26: a selection moves its movable subset).

    Editable, not cut by a clip (``inside_clip``; the destination is the plan's check), and nothing in the state stays
    behind on the page: a ``gs`` is harmless only when the page's ExtGState table admits every one in force (its alphas
    are then known: no soft mask, no blend mode), and a colour space or pattern name is not resolved here, so it refuses."""
    cache = _cached(index)
    if "movable" not in cache:
        flags = index.paths["flags"].astype(np.int64)
        n = len(flags)
        known = np.zeros(n, dtype=bool)
        if n and len(index.paint_id) == n and len(index.paints):
            ids = index.paint_id.astype(np.int64)
            ok = (ids >= 0) & (ids < len(index.paints))
            known[ok] = np.isfinite(index.paints["fill_alpha"][ids[ok]]) & np.isfinite(index.paints["stroke_alpha"][ids[ok]])
        anchored = (flags & int(PathFlag.PAGE_ANCHORED)) != 0
        resolved = known & ((flags & int(PathFlag.COLOUR_SPACE)) == 0)
        cache["movable"] = _editable(index) & inside_clip(index) & (~anchored | resolved)
    return cache["movable"]


_COUNT_REASONS = int(PathFlag.IMPURE | PathFlag.SPANS_STREAMS | PathFlag.IN_OC | PathFlag.SETS_CLIP)
_PAINT_N = PAINT_NAMES.index("n")


def _countable(index: VectorIndex) -> np.ndarray:
    cache = _cached(index)
    if "countable" not in cache:
        cache["countable"] = _countable_uncached(index)
    return cache["countable"]


def _countable_uncached(index: VectorIndex) -> np.ndarray:
    """Non-editable rows the user would see: a visible paint (not `n`) held back by IMPURE, SPANS_STREAMS, IN_OC or
    SETS_CLIP.  A singular CTM draws nothing and paint `n` draws nothing: neither is "skipped" (owner 11-26)."""
    flags = index.paths["flags"].astype(np.int64)
    return (
        ((flags & _EDITABLE) == 0)
        & ((flags & _COUNT_REASONS) != 0)
        & ((flags & int(PathFlag.CTM_SINGULAR)) == 0)
        & (index.paths["paint"].astype(np.int64) != _PAINT_N)
    )


def _check_mask(index: VectorIndex, mask: np.ndarray) -> None:
    if mask.shape != (len(index.paths),):
        raise ValueError("mask length does not match the index")


def _ranges(starts: np.ndarray, counts: np.ndarray) -> np.ndarray:
    """Concatenated arange(start, start + count) for every pair, without a Python loop."""
    counts = counts.astype(np.int64)
    total = int(counts.sum())
    if total == 0:
        return np.zeros(0, dtype=np.int64)
    ends = np.cumsum(counts)
    offsets = np.arange(total, dtype=np.int64) - np.repeat(ends - counts, counts)
    return np.repeat(starts.astype(np.int64), counts) + offsets


def cached_ink(index: VectorIndex) -> probe.PageInk | None:
    """The page ink a click on this index already verified, if any."""
    found = _cached(index).get("ink")
    return found if isinstance(found, probe.PageInk) else None


def attach_ink(index: VectorIndex, ink: probe.PageInk) -> None:
    """Keep ``ink`` with this index's query cache (verified against its stream digests)."""
    _ink(index, ink)


def _ink(index: VectorIndex, ink: probe.PageInk | None) -> probe.PageInk | None:
    """The page ink when it was built from the streams this index was scanned from (checked once per pair)."""
    if ink is None:
        return None
    cache = _cached(index)
    if cache.get("ink") is ink:
        return ink
    if not probe.matches(index, ink):
        raise ValueError("the page ink was built from other streams than the index")
    cache["ink"] = ink
    return ink


def select(
    index: VectorIndex, rect: Rect, tolerance: float, mode: Literal["click", "touch", "contain"],
    *, ink: probe.PageInk | None = None,
) -> np.ndarray:
    """Bool mask over paths; non-editable rows are never set.  ``ink`` enables the real-ink gate and probe for a click."""
    if not len(index.paths):
        return np.zeros(0, dtype=bool)
    source = _ink(index, ink)
    if source is not None:
        source.begin_click()
    deadline = _clock() + limits.CLICK_DEADLINE_S if mode == "click" else None
    try:
        return _select(index, rect, tolerance, mode, _editable(index), source, deadline)
    except _NoPick:
        return np.zeros(len(index.paths), dtype=bool)


def select_counting_skipped(
    index: VectorIndex, rect: Rect, tolerance: float, mode: Literal["click", "touch", "contain"],
    *, ink: probe.PageInk | None = None,
) -> tuple[np.ndarray, int]:
    """(mask, skipped): one geometry pass over all rows, split by EDITABLE.

    skipped = countable rows the geometry reaches (a click: 1 when nothing editable is hit but a countable row is);
    see _countable.  The mask equals select(...) except for a click that a countable row stops (D9 deadline, D11
    unresolved clipped dot): the walk here reaches countable rows, select() never does, so here it picks nothing."""
    mask, skipped, _reason = select_with_reason(index, rect, tolerance, mode, ink=ink)
    return mask, skipped


def select_with_reason(
    index: VectorIndex, rect: Rect, tolerance: float, mode: Literal["click", "touch", "contain"],
    *, ink: probe.PageInk | None = None,
) -> tuple[np.ndarray, int, str | None]:
    """select_counting_skipped plus why a click picked nothing when it was not blank: "timed_out" (D9) or
    "unresolved" (D11); None otherwise (a hit, a blank click, a marquee)."""
    n = len(index.paths)
    if n == 0:
        if mode not in _MODES:
            raise ValueError(f"unknown mode {mode!r}")
        return np.zeros(0, dtype=bool), 0, None
    source = _ink(index, ink)
    if source is not None:
        source.begin_click()  # one render cache across both passes below
    deadline = _clock() + limits.CLICK_DEADLINE_S if mode == "click" else None  # one deadline for both passes too
    editable = _editable(index)
    countable = _countable(index)
    cache = _cached(index)
    if "eligible" not in cache:
        cache["eligible"] = editable | countable
    try:
        hit = _select(index, rect, tolerance, mode, cache["eligible"], source, deadline)  # rows nobody sees never cover a row
        if mode == "click":
            if not hit.any():
                return hit, 0, None
            if bool((hit & editable).any()):
                return hit, 0, None
            # the topmost visible row under the click is not editable: look underneath it for an editable one
            mask = _select(index, rect, tolerance, mode, editable, source, deadline)
            return mask, int(not mask.any()), None
    except _NoPick as stop:
        return np.zeros(n, dtype=bool), 0, stop.reason
    return hit & editable, int((hit & countable).sum()), None


def skipped_by_query(
    index: VectorIndex, rect: Rect, tolerance: float, mode: Literal["click", "touch", "contain"],
    *, ink: probe.PageInk | None = None,
) -> int:
    return select_counting_skipped(index, rect, tolerance, mode, ink=ink)[1]


def _select(
    index: VectorIndex, rect: Rect, tolerance: float, mode: str, editable: np.ndarray, source: probe.PageInk | None,
    deadline: float | None = None,
) -> np.ndarray:
    if mode not in _MODES:
        raise ValueError(f"unknown mode {mode!r}")
    n = len(index.paths)
    out = np.zeros(n, dtype=bool)
    if n == 0:
        return out
    x0, y0, x1, y1 = (float(v) for v in rect)
    if mode == "click":
        return _click(index, (x0 + x1) / 2.0, (y0 + y1) / 2.0, max(0.0, float(tolerance)), editable, source, deadline)
    if not (x1 > x0 and y1 > y0):
        return out
    bbox = index.paths["bbox"].astype(np.float64)
    has_seg = index.paths["seg_count"] > 0
    cand = editable & has_seg & (bbox[:, 0] <= x1) & (bbox[:, 2] >= x0) & (bbox[:, 1] <= y1) & (bbox[:, 3] >= y0)
    inside = (bbox[:, 0] >= x0) & (bbox[:, 2] <= x1) & (bbox[:, 1] >= y0) & (bbox[:, 3] <= y1)
    if mode == "contain":
        return cand & inside
    out |= cand & inside  # fast path: the box is inside, so every segment is
    rest = np.flatnonzero(cand & ~inside)
    if rest.size:
        starts = index.paths["seg_start"][rest]
        counts = index.paths["seg_count"][rest]
        seg_ids = _ranges(starts, counts)
        hit = _segments_touch(index.segments[seg_ids], (x0, y0, x1, y1))
        owner = np.repeat(np.arange(rest.size), counts.astype(np.int64))
        hit_rows = np.zeros(rest.size, dtype=bool)
        hit_rows[owner[hit]] = True
        out[rest[hit_rows]] = True
    if len(index.dots):  # a dot touches by its centre (Astra B7 section 2)
        dots = index.dots
        owner = dots["path"].astype(np.int64)
        inside_dot = (dots["x"] >= x0) & (dots["x"] <= x1) & (dots["y"] >= y0) & (dots["y"] <= y1)
        out[owner[inside_dot & editable[owner]]] = True
    return out


def _segments_touch(seg: np.ndarray, rect: Rect) -> np.ndarray:
    """Liang-Barsky over many segments at once: True where the closed segment meets the closed rectangle."""
    x0, y0, x1, y1 = rect
    ax, ay, bx, by = (seg[k].astype(np.float64) for k in ("x0", "y0", "x1", "y1"))
    dx, dy = bx - ax, by - ay
    t0: np.ndarray = np.zeros(len(seg))
    t1: np.ndarray = np.ones(len(seg))
    ok = np.ones(len(seg), dtype=bool)
    with np.errstate(divide="ignore", invalid="ignore"):
        for p, q in ((-dx, ax - x0), (dx, x1 - ax), (-dy, ay - y0), (dy, y1 - ay)):
            parallel = p == 0
            ok &= ~(parallel & (q < 0))
            r = np.where(parallel, 0.0, q / np.where(parallel, 1.0, p))
            t0 = np.where(~parallel & (p < 0), np.maximum(t0, r), t0)
            t1 = np.where(~parallel & (p > 0), np.minimum(t1, r), t1)
    return ok & (t0 <= t1)


# --------------------------------------------------------------------------- click


def _click(
    index: VectorIndex, px: float, py: float, tol: float, editable: np.ndarray, source: probe.PageInk | None,
    deadline: float | None = None,
) -> np.ndarray:
    paths = index.paths
    out = np.zeros(len(paths), dtype=bool)
    gated = source is not None
    if source is not None:
        tol = min(tol, probe.MAX_TOLERANCE)  # wider than the view ever asks: gated at the limit, never ungated
    bbox, codes, stroke_row, fill_row, half, reach, probe_row = _click_arrays(index)
    legacy = np.where(stroke_row, np.maximum(tol, half), tol) + np.where(fill_row, CUBIC_EXTRA, 0.0)
    probed = probe_row if source is not None and source.can_probe else np.zeros(len(paths), dtype=bool)
    radius = np.where(probed, reach + tol, legacy)
    near = (
        editable
        & ((paths["seg_count"] > 0) | probed)  # the probe also sees a lone dot ('x y m h' under a round cap)
        & (bbox[:, 0] - radius <= px)
        & (bbox[:, 2] + radius >= px)
        & (bbox[:, 1] - radius <= py)
        & (bbox[:, 3] + radius >= py)
    )
    dot_hit = _dot_click_rows(index, px, py, tol, half, editable)
    candidates = np.flatnonzero(near | dot_hit)[::-1]  # topmost (largest row) first
    has_dot = _has_dot(index)
    clipped = (paths["flags"] & int(PathFlag.CLIPPED)) != 0
    region = None
    blank = False
    if source is not None:
        if candidates.size == 0:
            return out
        pad = float(reach[candidates[probed[candidates]]].max()) if bool(probed[candidates].any()) else 0.0
        try:
            region = source.region(px, py, tol, pad)
        except Exception:  # noqa: BLE001 - a MuPDF render error: keep the bytes-only test, never fail the click
            logger.warning("real-page ink render failed; this click keeps the bytes-only test", exc_info=True)
            gated = False
        if gated:
            if region is None:
                return out  # the click square is off the page
            blank = not region.any()
            if blank and not bool((has_dot & probed)[candidates].any()):
                return out  # the real page has no ink near the click: nothing is picked (D8 gate)
    for i in candidates:
        if deadline is not None and _clock() > deadline:
            logger.info("vector click: %d candidates not walked within %.2f s; nothing picked", candidates.size, limits.CLICK_DEADLINE_S)
            raise _ClickDeadline  # rows above a lower hit are unresolved: picking it could pick covered ink
        row = int(i)
        if gated and source is not None and region is not None:
            if probed[row]:
                if not has_dot[row] and not _row_hits(
                    index, row, PAINT_NAMES[int(codes[row])], px, py, tol + float(reach[row]), 0.0, alpha_gate=False,
                ):
                    continue  # no segment within its reach of the click: its ink cannot be there (exact lower bound)
                # (geometry only: the probe draws the row's own alpha and decides, design 2.4)
                found = region.row_meets_ink(index, row)
                if found is not None:
                    if found:
                        out[row] = True
                        break
                    continue
            if blank:
                continue  # bare paper here: only a probed round dot (a clipped render cannot show it) may win
        if _row_hits(index, row, PAINT_NAMES[int(codes[row])], px, py, tol, float(half[row])):
            out[row] = True
            break
        if dot_hit[row]:
            if gated and clipped[row]:
                # MuPDF draws a clipped dot only when the unknown clip holds it and the rest of its path:
                # unresolved, and it may cover a lower row, so nothing is picked (plan vector-delete-ui D11)
                raise _ClickUnresolved
            out[row] = True
            break
    return out


def _has_dot(index: VectorIndex) -> np.ndarray:
    """Bool per row: the row stores a round-cap dot (see probe.Region.row_meets_ink for why it matters)."""
    cache = _cached(index)
    if "has_dot" not in cache:
        rows = np.zeros(len(index.paths), dtype=bool)
        if len(index.dots):
            rows[index.dots["path"].astype(np.int64)] = True
        cache["has_dot"] = rows
    return cache["has_dot"]


def _dot_click_rows(index: VectorIndex, px: float, py: float, tol: float, half: np.ndarray, editable: np.ndarray) -> np.ndarray:
    """Bool per row: a stored round-cap dot reaches the query (the bytes-only test)."""
    rows = np.zeros(len(index.paths), dtype=bool)
    dots = index.dots
    if len(dots) == 0:
        return rows
    owner = dots["path"]
    dx, dy = px - dots["x"], py - dots["y"]
    visible = ~_invisible(index)[1][owner]  # a dot is stroke ink: an invisible stroke alpha never hits (C-1)
    rows[owner[(dx * dx + dy * dy <= np.maximum(tol, half[owner]) ** 2) & editable[owner] & visible]] = True
    return rows


def _stroke_hits(seg: np.ndarray, px: float, py: float, tol: float, half: float) -> bool:
    if not len(seg):
        return False
    a = np.stack([seg["x0"], seg["y0"]], axis=1)
    b = np.stack([seg["x1"], seg["y1"]], axis=1)
    return bool((_point_segment_distance(px, py, a, b) <= max(tol, half)).any())


def _point_segment_distance(px: float, py: float, a: np.ndarray, b: np.ndarray) -> np.ndarray:
    """Distances from (px, py) to each segment a[i] -> b[i] (arrays of shape (K, 2))."""
    d = b - a
    len2 = d[:, 0] ** 2 + d[:, 1] ** 2
    t: np.ndarray = np.zeros(len(a))
    nz = len2 > 0
    t[nz] = ((px - a[nz, 0]) * d[nz, 0] + (py - a[nz, 1]) * d[nz, 1]) / len2[nz]
    t = np.clip(t, 0.0, 1.0)
    cx = a[:, 0] + t * d[:, 0]
    cy = a[:, 1] + t * d[:, 1]
    return np.hypot(px - cx, py - cy)


def _row_hits(
    index: VectorIndex, i: int, name: str, px: float, py: float, tol: float, half: float, *, alpha_gate: bool = True,
) -> bool:
    """The bytes-only test of row ``i``.  ``alpha_gate``: a part whose known alpha is below VISIBLE never hits (C-1);
    False for the probe's broad-phase reach bound, which is geometry only."""
    row = index.paths[i]
    a0, k = int(row["seg_start"]), int(row["seg_count"])
    seg = index.segments[a0 : a0 + k]
    fill_off = stroke_off = False
    if alpha_gate:
        fill_rows, stroke_rows = _invisible(index)
        fill_off, stroke_off = bool(fill_rows[i]), bool(stroke_rows[i])
    if name in _STROKE and not stroke_off and _stroke_hits(seg, px, py, tol, half):
        return True
    if name in _FILL and not fill_off:
        return _fill_hits(index, i, seg, a0, name in _EVEN_ODD, px, py, tol)
    return False


def _fill_edges(index: VectorIndex, i: int, seg: np.ndarray, a0: int) -> tuple[np.ndarray, np.ndarray]:
    """Edges (E, 4) for winding, and a bool array marking edges that come from a cubic (they get the extra allowance)."""
    edges = np.stack([seg["x0"], seg["y0"], seg["x1"], seg["y1"]], axis=1).astype(np.float64)
    cubic = seg["from_cubic"].astype(bool)
    if cubic.any():
        edges, cubic = _bisect_cubic_chords(index, i, seg, a0, edges, cubic)
    sub = seg["subpath"]
    if len(sub):
        cuts = np.flatnonzero(np.diff(sub) != 0)
        first = np.concatenate([[0], cuts + 1])
        last = np.concatenate([cuts, [len(sub) - 1]])
        fx, fy = seg["x0"][first], seg["y0"][first]
        lx, ly = seg["x1"][last], seg["y1"][last]
        open_run = (fx != lx) | (fy != ly)
        if open_run.any():
            closing = np.stack([lx[open_run], ly[open_run], fx[open_run], fy[open_run]], axis=1).astype(np.float64)
            edges = np.concatenate([edges, closing])
            cubic = np.concatenate([cubic, np.zeros(len(closing), dtype=bool)])
    return edges, cubic


def _bisect_cubic_chords(index: VectorIndex, i: int, seg: np.ndarray, a0: int, edges: np.ndarray, cubic: np.ndarray):
    """Replace each stored chord of a cubic by two chords through the curve's parameter midpoint (quarters the error)."""
    cub = index.cubics
    sel = cub[cub["path"] == i]
    pieces: list[np.ndarray] = []
    flags: list[np.ndarray] = []
    covered = np.zeros(len(seg), dtype=bool)
    for c in sel:
        n = int(c["seg_count"])
        s0 = int(c["seg_start"]) - a0
        if n <= 0 or s0 < 0 or s0 + n > len(seg):
            continue
        p = np.asarray(c["pts"], dtype=np.float64).reshape(4, 2)
        t = (2.0 * np.arange(n) + 1.0) / (2.0 * n)
        u = 1.0 - t
        mid = (u**3)[:, None] * p[0] + (3 * u**2 * t)[:, None] * p[1] + (3 * u * t**2)[:, None] * p[2] + (t**3)[:, None] * p[3]
        e = edges[s0 : s0 + n]
        first = np.concatenate([e[:, :2], mid], axis=1)
        second = np.concatenate([mid, e[:, 2:]], axis=1)
        pieces.append(np.stack([first, second], axis=1).reshape(-1, 4))
        flags.append(np.ones(2 * n, dtype=bool))
        covered[s0 : s0 + n] = True
    keep = edges[~covered]
    keep_flags = cubic[~covered]
    if not pieces:
        return edges, cubic
    return np.concatenate([keep, *pieces]), np.concatenate([keep_flags, *flags])


def _fill_hits(index: VectorIndex, i: int, seg: np.ndarray, a0: int, even_odd: bool, px: float, py: float, tol: float) -> bool:
    edges, cubic = _fill_edges(index, i, seg, a0)
    if len(edges) == 0:
        return False
    # outline: on or within tolerance (cubic halves get the one-sided allowance)
    a, b = edges[:, 0:2], edges[:, 2:4]
    near = _point_segment_distance(px, py, a, b) <= np.where(cubic, tol + CUBIC_EXTRA, tol)
    if bool(near.any()):
        return True
    total = 0
    for s in range(0, len(edges), max(1, int(EDGE_BATCH))):
        e = edges[s : s + EDGE_BATCH]
        ex0, ey0, ex1, ey1 = e[:, 0], e[:, 1], e[:, 2], e[:, 3]
        d = (ex1 - ex0) * (py - ey0) - (ey1 - ey0) * (px - ex0)
        up = (ey0 <= py) & (py < ey1) & (d > 0)
        down = (ey1 <= py) & (py < ey0) & (d < 0)
        total += int(up.sum()) - int(down.sum())
    return (total % 2 == 1) if even_odd else total != 0


# --------------------------------------------------------------------------- selection helpers


def combine(old: np.ndarray, new: np.ndarray, how: Literal["replace", "add", "toggle"]) -> np.ndarray:
    if how not in _HOW:
        raise ValueError(f"unknown combine {how!r}")
    if old.shape != new.shape:
        raise ValueError("masks differ in length")
    if how == "replace":
        return new.copy()
    if how == "add":
        return old | new
    return old ^ new


# pt: endpoints this close are one point.  The stored coordinates carry float32 rounding, so a line drawn twice (in the
# other direction, or under another matrix) differs by up to about 1e-4; a plotter's next pen stroke is 0.06 away.
_SAME_POINT = 1e-3
_BESIDE = 0.5  # pt: how far a parallel line may lie to count as beside another one


def _single_strokes(index: VectorIndex) -> np.ndarray:
    """The editable, visible paths that are one stroked segment and no dot."""
    paths = index.paths
    out = _editable(index) & (paths["seg_count"] == 1) & (paths["paint"] == PAINT_NAMES.index("S"))
    out &= inside_clip(index) & ~_invisible(index)[1]
    out[index.dots["path"]] = False
    return out


def line_overlaps(index: VectorIndex, mask: np.ndarray) -> tuple[np.ndarray, np.ndarray] | None:
    """(coincident, nearby): the lines with the chosen line's endpoints in page space (itself included), and the
    other lines of the same length and direction within 0.5 pt of it.  None unless one straight stroke is chosen."""
    paths = index.paths
    chosen = np.flatnonzero(mask)
    if len(chosen) != 1:
        return None
    row = chosen[0]
    eligible = _single_strokes(index)
    if not eligible[row]:
        return None
    # A bounding box only narrows the search. Opposite diagonals can share a box.
    box = paths["bbox"][row]
    for axis in range(4):
        eligible &= np.abs(paths["bbox"][:, axis] - box[axis]) <= _BESIDE
    rows = np.flatnonzero(eligible)
    segments = index.segments[paths["seg_start"][rows]]
    target = index.segments[paths["seg_start"][row]]
    dx = target["x1"] - target["x0"]
    dy = target["y1"] - target["y0"]
    if target["from_cubic"] or (dx == 0 and dy == 0):
        return None
    exact = np.zeros(len(paths), dtype=bool)
    nearby = np.zeros(len(paths), dtype=bool)
    straight = ~segments["from_cubic"]
    for x0, y0, x1, y1 in (("x0", "y0", "x1", "y1"), ("x1", "y1", "x0", "y0")):
        start_dx = segments[x0] - target["x0"]
        start_dy = segments[y0] - target["y0"]
        end_dx = segments[x1] - target["x1"]
        end_dy = segments[y1] - target["y1"]
        gap = np.max(np.abs([start_dx, start_dy, end_dx, end_dy]), axis=0)
        exact[rows] |= straight & (gap <= _SAME_POINT)
        translated = (np.abs(start_dx - end_dx) <= _SAME_POINT) & (np.abs(start_dy - end_dy) <= _SAME_POINT)
        nearby[rows] |= straight & translated & (np.hypot(start_dx, start_dy) <= _BESIDE)
    return exact, nearby & ~exact


def widen_lines(index: VectorIndex, mask: np.ndarray) -> np.ndarray | None:
    """``mask`` and every line of the same length and direction within 0.5 pt of one of its lines.  None unless the
    mask holds only such lines of one length and direction.  One step: a wide line needs one more call per 0.5 pt."""
    chosen = np.flatnonzero(mask)
    if len(chosen) == 0:
        return None
    rows = np.flatnonzero(_single_strokes(index))
    segments = index.segments[index.paths["seg_start"][rows]]
    straight = ~segments["from_cubic"]
    rows, segments = rows[straight], segments[straight]
    at = int(np.searchsorted(rows, chosen[0]))
    if at == len(rows) or rows[at] != chosen[0]:
        return None
    start = np.stack([segments["x0"], segments["y0"]], axis=1).astype(np.float64)
    end = np.stack([segments["x1"], segments["y1"]], axis=1).astype(np.float64)
    along = end[at] - start[at]
    if not along.any():
        return None
    same = np.abs(end - start - along).max(axis=1)
    turned = np.abs(start - end - along).max(axis=1)
    begin = np.where((turned < same)[:, None], end, start)  # where the line starts, read in the chosen direction
    off = np.minimum(same, turned)
    # A step may have added lines a rounding away from another first line: a chosen one gets more room than a new one.
    family = (off <= _SAME_POINT) | (np.isin(rows, chosen) & (off <= 10 * _SAME_POINT))
    rows, begin = rows[family], begin[family]
    held = np.isin(rows, chosen)
    if int(held.sum()) != len(chosen):
        return None
    out = mask.copy()
    seeds = begin[held]
    close = np.all((begin >= seeds.min(axis=0) - _BESIDE) & (begin <= seeds.max(axis=0) + _BESIDE), axis=1)
    rows, begin = rows[close], begin[close]
    for first in range(0, len(seeds), 256):
        gap = begin[:, None, :] - seeds[None, first:first + 256, :]
        out[rows[(np.hypot(gap[..., 0], gap[..., 1]) <= _BESIDE).any(axis=1)]] = True
    return out


def summary(index: VectorIndex, mask: np.ndarray) -> tuple[int, int, tuple[float, float, float, float] | None]:
    """(selected, skipped, bbox): a masked row that is not editable is skipped, never selected."""
    _check_mask(index, mask)
    editable = _editable(index)
    chosen = mask & editable
    skipped = int((mask & _countable(index)).sum())
    count = int(chosen.sum())
    if count == 0:
        return 0, skipped, None
    box = index.paths["bbox"][chosen].astype(np.float64)
    return count, skipped, (float(box[:, 0].min()), float(box[:, 1].min()), float(box[:, 2].max()), float(box[:, 3].max()))


def selected_segments(index: VectorIndex, mask: np.ndarray) -> np.ndarray:
    """float32 (K, 4) of the selected editable rows' segments (display only)."""
    _check_mask(index, mask)
    rows = np.flatnonzero(mask & _editable(index))
    if rows.size == 0:
        return np.zeros((0, 4), dtype=np.float32)
    ids = _ranges(index.paths["seg_start"][rows], index.paths["seg_count"][rows])
    seg = index.segments[ids]
    return np.stack([seg["x0"], seg["y0"], seg["x1"], seg["y1"]], axis=1).astype(np.float32)
