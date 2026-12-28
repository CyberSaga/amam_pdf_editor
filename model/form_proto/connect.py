"""U4 prototype: 「選取相連物件」 over a ``VectorIndex`` (pure; no document, no Qt).

Two paths are connected when an END of a drawn line of one meets the other within ``tolerance`` points of page space:
end to end always, and end to the middle of a line (a T) when ``tees``.  Two lines that merely cross are not connected:
on a drawing that is a wire passing over another.  A corner between two segments of one path counts as an end; the inner
chord points of a flattened curve do not.  ``style`` (``style.style_keys``) keeps the walk on one style.

The answer is exact or an exception (:class:`ConnectLimit`): never a part of the component.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

import numpy as np

from model.vector_paths.scan import PAINT_NAMES, PathFlag, VectorIndex

DEFAULT_TOLERANCE = 0.05  # pt; two exporters' roundings of one point differ by far less
MAX_TOLERANCE = 1.0
MAX_PAIRS = 300_000_000  # candidate pairs one selection may test
_BATCH = 4_000_000  # pairs held in memory at once
_SAMPLES = 1_500_000  # points the lines are sampled at; the T cell grows until they fit
_MIN_CELL = 0.125  # pt
_NO_PAINT = PAINT_NAMES.index("n")
_HELD_BACK = int(PathFlag.CTM_SINGULAR | PathFlag.SETS_CLIP)

_Edges = tuple[np.ndarray, np.ndarray]


class ConnectLimit(Exception):
    """The page needs more candidate pairs than :data:`MAX_PAIRS`; nothing was selected."""


@dataclass(frozen=True)
class Components:
    """``label`` per path row: the smallest row of its component; a row that takes no part is its own component."""

    label: np.ndarray
    takes_part: np.ndarray

    def of(self, seed: np.ndarray) -> np.ndarray:
        """Bool per row: every row connected to a seed row."""
        return np.isin(self.label, self.label[seed & self.takes_part]) & self.takes_part


def participants(index: VectorIndex) -> np.ndarray:
    """Rows that draw something the user can see: a locked row (in a layer, in a text object) still conducts."""
    flags = index.paths["flags"].astype(np.int64)
    paints = index.paths["paint"].astype(np.int64)
    return (paints != _NO_PAINT) & ((flags & _HELD_BACK) == 0) & (index.paths["seg_count"] > 0)


def components(
    index: VectorIndex, *, tolerance: float = DEFAULT_TOLERANCE, tees: bool = True, style: np.ndarray | None = None,
) -> Components:
    """Connected components of the page's paths.  ``style`` (``style.style_keys``) joins only rows with equal keys."""
    if not 0.0 < tolerance <= MAX_TOLERANCE:
        raise ValueError(f"tolerance must be in (0, {MAX_TOLERANCE}]")
    n = len(index.paths)
    takes = participants(index)
    if style is not None and style.shape != (n,):
        raise ValueError("one style key per path")
    label: np.ndarray = np.arange(n, dtype=np.int64)
    seg = index.segments[takes[index.segments["path"]]] if n else index.segments
    if len(seg):
        kind = np.zeros(n, dtype=np.int64) if style is None else style
        budget = [MAX_PAIRS]
        x, y, path, chain = _distinct(*_ends(index, seg), kind)
        _merge(label, *chain)
        for edges in _end_to_end(x, y, path, tolerance, kind, budget):
            _merge(label, *edges)
        if tees:
            for edges in _end_to_middle(x, y, path, seg, tolerance, kind, label, budget):
                _merge(label, *edges)
    return Components(label=label, takes_part=takes)


def select_connected(
    index: VectorIndex, seed: np.ndarray, *, tolerance: float = DEFAULT_TOLERANCE, tees: bool = True,
    style: np.ndarray | None = None,
) -> tuple[np.ndarray, int]:
    """``(mask, locked)``: the editable rows connected to ``seed``, and how many connected rows cannot be edited."""
    if seed.dtype != np.bool_ or seed.shape != (len(index.paths),):
        raise ValueError("the seed is a bool per path")
    reached = components(index, tolerance=tolerance, tees=tees, style=style).of(seed) | seed
    editable = (index.paths["flags"].astype(np.int64) & int(PathFlag.EDITABLE)) != 0
    return reached & editable, int((reached & ~editable).sum())


# ------------------------------------------------------------------------------------------------- stages


def _ends(index: VectorIndex, seg: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """``(x, y, path)`` of the ends: both ends of every line, and only the first and last point of a curve."""
    first = np.ones(len(seg), dtype=bool)
    last = np.ones(len(seg), dtype=bool)
    curved = seg["from_cubic"].astype(bool)
    if curved.any():
        # chords of one curve are consecutive; index.cubics names where each curve starts and how long it is
        starts = np.zeros(len(index.segments), dtype=bool)
        stops = np.zeros(len(index.segments), dtype=bool)
        cubics = index.cubics[index.cubics["seg_count"] > 0]
        starts[cubics["seg_start"]] = True
        stops[cubics["seg_start"].astype(np.int64) + cubics["seg_count"] - 1] = True
        kept = participants(index)[index.segments["path"]]
        first = ~curved | starts[kept]
        last = ~curved | stops[kept]
    x = np.concatenate([seg["x0"][first], seg["x1"][last]]).astype(np.float64)
    y = np.concatenate([seg["y0"][first], seg["y1"][last]]).astype(np.float64)
    path = np.concatenate([seg["path"][first], seg["path"][last]]).astype(np.int64)
    return x, y, path


def _cells(x: np.ndarray, y: np.ndarray, size: float) -> tuple[np.ndarray, np.ndarray]:
    return np.floor(x / size).astype(np.int64), np.floor(y / size).astype(np.int64)


def _key(cx: np.ndarray, cy: np.ndarray) -> np.ndarray:
    """One int64 per cell; two far cells may share a key (the distance test then decides), a cell never has two."""
    return cx * np.int64(1 << 32) + cy


def _distinct(
    x: np.ndarray, y: np.ndarray, path: np.ndarray, kind: np.ndarray
) -> tuple[np.ndarray, np.ndarray, np.ndarray, _Edges]:
    """One end per place and kind, and the edges that chain the paths which share it (a hub of k ends costs k edges)."""
    order = np.lexsort((path, kind[path], y, x))
    x, y, path = x[order], y[order], path[order]
    same = (np.diff(x) == 0) & (np.diff(y) == 0) & (np.diff(kind[path]) == 0)
    head = np.concatenate([[True], ~same])
    return x[head], y[head], path[head], (path[:-1][same], path[1:][same])


def _pairs(lo: np.ndarray, hi: np.ndarray, budget: list[int]) -> Iterator[tuple[np.ndarray, np.ndarray]]:
    """``(row, position)`` for every position in ``[lo[row], hi[row])``, in bounded batches."""
    rows = np.flatnonzero(hi > lo)
    counts = (hi - lo)[rows]
    ends = np.cumsum(counts)
    budget[0] -= int(ends[-1]) if len(ends) else 0
    if budget[0] < 0:
        raise ConnectLimit(f"more than {MAX_PAIRS} candidate pairs")
    start = 0
    while start < len(rows):
        done = int(ends[start - 1]) if start else 0
        stop = max(start + 1, int(np.searchsorted(ends, done + _BATCH, "right")))
        part = counts[start:stop]
        row = np.repeat(rows[start:stop], part)
        offset = np.arange(len(row)) - np.repeat(ends[start:stop] - part - done, part)
        yield row, lo[row] + offset
        start = stop


def _end_to_end(
    x: np.ndarray, y: np.ndarray, path: np.ndarray, tolerance: float, kind: np.ndarray, budget: list[int]
) -> Iterator[_Edges]:
    cx, cy = _cells(x, y, tolerance)
    order, ordered = _sorted(_key(cx, cy))
    for ox, oy in ((0, 0), (1, -1), (1, 0), (1, 1), (0, 1)):  # half of the 3 x 3 block: each pair of cells once
        probe = _key(cx + ox, cy + oy)
        for row, at in _pairs(np.searchsorted(ordered, probe, "left"), np.searchsorted(ordered, probe, "right"), budget):
            other = order[at]
            near = kind[path[row]] == kind[path[other]]
            near &= np.hypot(x[row] - x[other], y[row] - y[other]) <= tolerance
            yield path[row][near], path[other][near]


def _end_to_middle(
    x: np.ndarray, y: np.ndarray, path: np.ndarray, seg: np.ndarray, tolerance: float, kind: np.ndarray,
    label: np.ndarray, budget: list[int],
) -> Iterator[_Edges]:
    """Ends within ``tolerance`` of a line.

    Every line is sampled at most one cell apart, so an end that close to it lies within half a cell plus the tolerance
    (at most half a cell) of a sample, hence in the 3 x 3 cells around it.  ``label`` is read live: a pair already joined
    is not tested again."""
    ax, ay, bx, by = (seg[k].astype(np.float64) for k in ("x0", "y0", "x1", "y1"))
    owner = seg["path"].astype(np.int64)
    dx, dy = bx - ax, by - ay
    length = np.hypot(dx, dy)
    cell = max(_MIN_CELL, 2.0 * tolerance)
    while float((np.ceil(length / cell) + 1).sum()) > max(_SAMPLES, 4 * len(seg)):
        cell *= 2.0
    steps = np.maximum(1, np.ceil(length / cell)).astype(np.int64)
    line = np.repeat(np.arange(len(seg)), steps + 1)
    k = np.arange(len(line)) - np.repeat(np.cumsum(steps + 1) - (steps + 1), steps + 1)
    t = k / steps[line]
    cx, cy = _cells(ax[line] + dx[line] * t, ay[line] + dy[line] * t, cell)
    order, ordered = _sorted(_key(*_cells(x, y, cell)))
    square = np.where(length > 0, length * length, 1.0)
    for ox in (-1, 0, 1):
        for oy in (-1, 0, 1):
            probe = _key(cx + ox, cy + oy)
            lo, hi = np.searchsorted(ordered, probe, "left"), np.searchsorted(ordered, probe, "right")
            for row, at in _pairs(lo, hi, budget):
                s, p = line[row], order[at]
                keep = (label[owner[s]] != label[path[p]]) & (kind[owner[s]] == kind[path[p]])
                s, p = s[keep], p[keep]
                px, py = x[p] - ax[s], y[p] - ay[s]
                u = np.clip((px * dx[s] + py * dy[s]) / square[s], 0.0, 1.0)
                hit = np.hypot(px - u * dx[s], py - u * dy[s]) <= tolerance
                yield owner[s][hit], path[p][hit]


def _sorted(key: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    order = np.argsort(key, kind="stable")
    return order, key[order]


def _merge(label: np.ndarray, a: np.ndarray, b: np.ndarray) -> None:
    """Join the components the edges ``a[i] - b[i]`` connect, in place: every row ends at the smallest row of its own."""
    while len(a):
        la, lb = label[a], label[b]
        apart = la != lb
        a, b, la, lb = a[apart], b[apart], la[apart], lb[apart]
        if not len(a):
            return
        np.minimum.at(label, np.maximum(la, lb), np.minimum(la, lb))
        while True:
            jumped = label[label]
            if np.array_equal(jumped, label):
                break
            label[:] = jumped
