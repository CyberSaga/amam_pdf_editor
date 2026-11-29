"""Card B5 (design plan Step 4): selection queries over a VectorIndex.

Geometry is the path as constructed, in unrotated page space (D18). A click tests stroke strips and round dots
in user space, and the fill (non-zero or even-odd by the paint operator) with segments.subpath as the contour
topology; touch and contain are marquee tests.  Design: plans/b5-fill-topology-clipped-design.md.

numpy is imported here only; the module is imported lazily by the model.
"""

from __future__ import annotations

from typing import Literal

import numpy as np

from model.pdf_content_ops import affine_concat
from model.vector_paths.scan import PAINT_NAMES, Frame, PathFlag, VectorIndex

Rect = tuple[float, float, float, float]

EDGE_BATCH = 65536  # edges per numpy crossing pass; a module constant so tests can force a batch break
CUBIC_EXTRA = 0.0025  # pt: one-sided allowance for a fill click beside a cubic (the stored chords are 0.01 pt)

_EDITABLE = int(PathFlag.EDITABLE)
_STROKE = frozenset({"S", "s", "B", "B*", "b", "b*"})
_FILL = frozenset({"f", "F", "f*", "B", "B*", "b", "b*"})
_EVEN_ODD = frozenset({"f*", "B*", "b*"})
_MODES = ("click", "touch", "contain")
_HOW = ("replace", "add", "toggle")


def _cached(index: VectorIndex) -> dict:
    """Per-index derived arrays (an index never changes after the scan): computed once, not per query (50 ms gate)."""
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
    """Bytes held by pen metadata and query caches beyond the base index tables."""
    total = 0 if index.stroke_pen is None else int(index.stroke_pen.nbytes)
    for value in _cached(index).values():
        total += sum(int(a.nbytes) for a in value) if isinstance(value, tuple) else int(value.nbytes)
    return total


def _click_arrays(index: VectorIndex) -> tuple:
    cache = _cached(index)
    if "click" not in cache:
        paths = index.paths
        codes_ = paths["paint"].astype(np.int64)
        lw = paths["line_width"].astype(np.float64)
        cache["click"] = (
            paths["bbox"].astype(np.float64),
            codes_,
            np.array([name in _STROKE for name in PAINT_NAMES], dtype=bool)[codes_],
            np.array([name in _FILL for name in PAINT_NAMES], dtype=bool)[codes_],
            np.where(np.isfinite(lw) & (lw > 0), lw / 2.0, 0.0),
        )
    return cache["click"]


def _editable(index: VectorIndex) -> np.ndarray:
    cache = _cached(index)
    if "editable" not in cache:
        cache["editable"] = (index.paths["flags"].astype(np.int64) & _EDITABLE) != 0
    return cache["editable"]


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


def select(index: VectorIndex, rect: Rect, tolerance: float, mode: Literal["click", "touch", "contain"]) -> np.ndarray:
    """Bool mask over paths; non-editable rows are never set."""
    return _select(index, rect, tolerance, mode, _editable(index)) if len(index.paths) else np.zeros(0, dtype=bool)


def select_counting_skipped(
    index: VectorIndex, rect: Rect, tolerance: float, mode: Literal["click", "touch", "contain"]
) -> tuple[np.ndarray, int]:
    """(mask, skipped): one geometry pass over all rows, split by EDITABLE.

    skipped = countable rows the geometry reaches (a click: 1 when nothing editable is hit but a countable row is);
    see _countable.  The mask equals select(...) exactly."""
    n = len(index.paths)
    if n == 0:
        if mode not in _MODES:
            raise ValueError(f"unknown mode {mode!r}")
        return np.zeros(0, dtype=bool), 0
    editable = _editable(index)
    countable = _countable(index)
    cache = _cached(index)
    if "eligible" not in cache:
        cache["eligible"] = editable | countable
    hit = _select(index, rect, tolerance, mode, cache["eligible"])  # rows nobody sees never cover a row
    if mode == "click":
        if not hit.any():
            return hit, 0
        if bool((hit & editable).any()):
            return hit, 0
        # the topmost visible row under the click is not editable: look underneath it for an editable one
        mask = _select(index, rect, tolerance, mode, editable)
        return mask, int(not mask.any())
    return hit & editable, int((hit & countable).sum())


def skipped_by_query(index: VectorIndex, rect: Rect, tolerance: float, mode: Literal["click", "touch", "contain"]) -> int:
    return select_counting_skipped(index, rect, tolerance, mode)[1]


def _select(index: VectorIndex, rect: Rect, tolerance: float, mode: str, editable: np.ndarray) -> np.ndarray:
    if mode not in _MODES:
        raise ValueError(f"unknown mode {mode!r}")
    n = len(index.paths)
    out = np.zeros(n, dtype=bool)
    if n == 0:
        return out
    x0, y0, x1, y1 = (float(v) for v in rect)
    if mode == "click":
        return _click(index, (x0 + x1) / 2.0, (y0 + y1) / 2.0, max(0.0, float(tolerance)), editable)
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


def _click(index: VectorIndex, px: float, py: float, tol: float, editable: np.ndarray) -> np.ndarray:
    paths = index.paths
    out = np.zeros(len(paths), dtype=bool)
    bbox, codes, stroke_row, fill_row, half = _click_arrays(index)
    radius = np.where(stroke_row, np.maximum(tol, half), tol) + np.where(fill_row, CUBIC_EXTRA, 0.0)
    near = (
        editable
        & (paths["seg_count"] > 0)
        & (bbox[:, 0] - radius <= px)
        & (bbox[:, 2] + radius >= px)
        & (bbox[:, 1] - radius <= py)
        & (bbox[:, 3] + radius >= py)
    )
    dot_hit = _dot_click_rows(index, px, py, tol, half, editable)
    for i in np.flatnonzero(near | dot_hit)[::-1]:  # topmost (largest row) first
        name = PAINT_NAMES[int(codes[i])]
        if dot_hit[i] or _row_hits(index, int(i), name, px, py, tol, float(half[i])):
            out[i] = True
            break
    return out


def _dot_click_rows(index: VectorIndex, px: float, py: float, tol: float, half: np.ndarray, editable: np.ndarray) -> np.ndarray:
    """Bool per row: a stored round-cap dot reaches the query."""
    rows = np.zeros(len(index.paths), dtype=bool)
    dots = index.dots
    if len(dots) == 0:
        return rows
    owner = dots["path"]
    dx, dy = px - dots["x"], py - dots["y"]
    distance2 = dx * dx + dy * dy
    pen = index.stroke_pen
    if pen is None:
        rows[owner[(distance2 <= np.maximum(tol, half[owner]) ** 2) & editable[owner]]] = True
        return rows
    dot_pen = pen[owner]
    exact = (dot_pen["cap"] == 1) & (dot_pen["width"] > 0)
    radius = np.where(dot_pen["legacy_width"] & ~exact, np.maximum(tol, half[owner]), tol)
    rows[owner[(distance2 <= radius**2) & editable[owner]]] = True
    near = exact & (distance2 > tol**2) & (distance2 <= half[owner] ** 2) & editable[owner]
    if near.any():
        ids = owner[near]
        ux, uy = _user_offsets(index.paths["ctm"][ids].T, index.frame, dx[near], dy[near])
        rows[ids[np.hypot(ux, uy) <= pen["width"][ids] / 2.0]] = True
    return rows


def _user_offsets(ctm, frame: Frame, dx: np.ndarray, dy: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Map page-space offsets through the linear part of the inverse paint transform."""
    a, b, c, d, _, _ = affine_concat(ctm, frame)
    det = a * d - b * c
    return (dx * d - dy * c) / det, (dy * a - dx * b) / det


def _flat_subpaths(seg: np.ndarray) -> np.ndarray:
    """Identify one-line subpaths where no line join can affect the endpoint test."""
    same = seg["subpath"][1:] == seg["subpath"][:-1]
    isolated = ~seg["from_cubic"]
    isolated[1:] &= ~same
    isolated[:-1] &= ~same
    return isolated


def _stroke_hits(index: VectorIndex, i: int, seg: np.ndarray, px: float, py: float, tol: float, half: float) -> bool:
    if not len(seg):
        return False
    a = np.stack([seg["x0"], seg["y0"]], axis=1)
    b = np.stack([seg["x1"], seg["y1"]], axis=1)
    distance = _point_segment_distance(px, py, a, b)
    if index.stroke_pen is None:
        return bool((distance <= max(tol, half)).any())
    pen = index.stroke_pen[i]
    if pen["suppress_dash"] and tol == 0:
        return False
    width, cap = float(pen["width"]), int(pen["cap"])
    legacy = bool(pen["legacy_width"])
    radius = max(tol, half) if legacy else tol
    if not width > 0:
        return bool((distance <= radius).any())

    # On bytes-only geometry D3 narrows the original radius only at open butt
    # ends or around a proved round dot. Chords and joins keep their base reach.
    if legacy and cap not in (0, 1):
        return bool((distance <= radius).any())
    refine = _flat_subpaths(seg) if legacy else ~seg["from_cubic"]
    if legacy and cap == 1:
        refine &= (a == b).all(axis=1)
    if (distance[~refine] <= radius).any() or (tol > 0 and (distance[refine] <= tol).any()):
        return True
    if not refine.any():
        return False

    ctm, frame = index.paths["ctm"][i], index.frame
    delta = (b - a)[refine]
    offset = (np.array([px, py]) - a)[refine]
    dx, dy = _user_offsets(ctm, frame, delta[:, 0], delta[:, 1])
    ux, uy = _user_offsets(ctm, frame, offset[:, 0], offset[:, 1])
    length2 = dx * dx + dy * dy
    flat = length2 > 0
    along = ux * dx + uy * dy
    strip = flat & (along >= 0) & (along <= length2)
    within_reach = distance[refine] <= radius
    if not legacy:
        across = np.abs(ux * dy - uy * dx)
        within_reach = across <= width / 2 * np.sqrt(length2)
    if (strip & within_reach).any():
        return True
    dots = ~flat & (np.hypot(ux, uy) <= width / 2)
    if cap == 1 and (dots & (distance[refine] <= max(tol, half))).any():
        return True
    # Unproved caps and square degenerates retain the centreline tolerance.
    return not legacy and cap != 0 and bool((distance[refine] <= tol).any())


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


def _row_hits(index: VectorIndex, i: int, name: str, px: float, py: float, tol: float, half: float) -> bool:
    row = index.paths[i]
    a0, k = int(row["seg_start"]), int(row["seg_count"])
    seg = index.segments[a0 : a0 + k]
    if name in _STROKE and _stroke_hits(index, i, seg, px, py, tol, half):
        return True
    if name in _FILL:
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
