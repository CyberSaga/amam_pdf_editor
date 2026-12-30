"""U4 prototype: how far the ink of one painted path reaches, from its own operators (pure).

The index keeps flattened lines and one conservative width.  A move that must not be cut by a /BBox needs more: the tip of
a miter join, the corner of a square cap, the dot a zero-length subpath paints.  Everything here is in the path's own user
space, where a pen is round; the caller maps points and reach through the path's matrix.

An engine strokes a curve as straight pieces between points ON the curve, and which points is its own business.  So no
tangent is trusted: every such piece points into the *fan* of the curve's control legs, and a join or a cap at a curve is
bounded over the whole fan.  Between two lines the fan is one direction and the tip is exact.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass, field

import numpy as np

from model.text_commit.pdf_lexer import TokenKind, lex_content_stream

Point = tuple[float, float]
_OPERANDS = {b"m": 2, b"l": 2, b"c": 6, b"v": 4, b"y": 4, b"re": 4, b"h": 0}
_CLOSING_PAINTS = frozenset({"s", "b", "b*"})
_MITER_SLACK = 1.001  # a join this close to the limit counts as mitered: engines round differently
_SHORT = 1e-3  # a leg up to this long may be dropped (MuPDF: length² < FLT_EPSILON), which joins its neighbours directly
_BLUR = 5e-4  # how far float32 operands and a dropped neighbour can shift an end: it turns a leg up to _BLURRED long
_BLURRED = 0.05
_HULL_DEPTH = 3  # a curve's hull is taken over 2**3 pieces


@dataclass(frozen=True)
class Pen:
    width: float
    cap: float
    join: float
    miter: float
    dashed: bool


Fan = tuple[float, float]  # directions counter-clockwise from the first angle, over the second (2 pi: any direction)
_ANY: Fan = (0.0, math.tau)


@dataclass(frozen=True)
class _Leg:
    """A line, a curve, or a run of very short legs."""

    points: tuple[Point, ...]
    curve: bool
    fan: Fan  # the directions of a piece between any two places of the leg
    leaving: Fan  # ... of a piece that starts at its first point
    arriving: Fan  # ... of a piece that ends at its last point
    size: float

    @property
    def straight(self) -> bool:
        return not self.curve and len(self.points) == 2


def _fan(steps: Sequence[Point], size: float) -> Fan:
    """The narrowest fan that holds every step: a sum of the steps with weights >= 0 points into it.

    ``size`` is the length of the leg; a very short one gets the angle its ends can be off by on both sides."""
    angles = sorted(math.atan2(dy, dx) % math.tau for dx, dy in steps if dx or dy)
    if not angles:
        return _ANY
    gap, low = max((b - a, b) for a, b in zip(angles, [*angles[1:], angles[0] + math.tau], strict=True))
    slack = math.asin(min(1.0, _BLUR / size)) if size <= _BLURRED else 0.0
    low, spread = low - slack, max(0.0, math.tau - gap) + 2.0 * slack
    return _ANY if spread >= math.pi - 1e-9 else (low, spread)


def _leg(points: Sequence[Point], curve: bool) -> _Leg | None:
    """``None`` when all points are one."""
    first, last = points[0], points[-1]
    if all(p == first for p in points):
        return None
    steps = [(b[0] - a[0], b[1] - a[1]) for a, b in zip(points, points[1:], strict=False)]
    size = sum(math.hypot(*step) for step in steps)
    fan = _fan(steps, size)
    leaving = _fan([(p[0] - first[0], p[1] - first[1]) for p in points], size) if curve else fan
    arriving = _fan([(last[0] - p[0], last[1] - p[1]) for p in points], size) if curve else fan
    return _Leg(tuple(points), curve, fan, leaving, arriving, size)


@dataclass
class _Subpath:
    start: Point
    legs: list[_Leg] = field(default_factory=list)
    closed: bool = False
    drawn: bool = False

    @property
    def end(self) -> Point:
        return self.legs[-1].points[-1] if self.legs else self.start

    def add(self, points: Sequence[Point]) -> None:
        self.drawn = True
        leg = _leg([self.end, *points], len(points) == 3)
        if leg is not None:
            self.legs.append(leg)

    def close(self) -> None:
        self.add([self.start])
        self.closed = True


def extent(data: bytes, paint: str, pen: Pen | None) -> tuple[np.ndarray, np.ndarray]:
    """``(points, reach)``: the ink lies in the hull of the discs of radius ``reach[k]`` around ``points[k]``.

    ``data`` runs from the first construction operand to the painting operator ``paint``; ``pen`` is ``None`` for a fill
    alone.  ``ValueError`` when the bytes are not exactly one path."""
    subpaths = _subpaths(data, paint)
    if not all(math.isfinite(v) for s in subpaths for p in (s.start, *(q for leg in s.legs for q in leg.points)) for v in p):
        raise ValueError("a coordinate is not finite")
    half = 0.0 if pen is None else abs(pen.width) / 2.0
    if not math.isfinite(half):
        raise ValueError("the pen is not finite")
    out: list[tuple[Point, float]] = []
    for subpath in subpaths:
        out.append((subpath.start, half))
        legs = _merge_short(subpath.legs, subpath.closed)
        for leg in legs:
            reach = half if pen is None or leg.straight else _reach_along(leg, pen, half)
            out += [(p, reach) for p in (_hull(leg.points) if leg.curve else leg.points)]
        if pen is not None:
            out += _tips(subpath, legs, pen, half)
    points = np.array([p for p, _ in out], dtype=np.float64).reshape(-1, 2)
    return points, np.array([reach for _, reach in out], dtype=np.float64)


def _subpaths(data: bytes, paint: str) -> list[_Subpath]:
    out: list[_Subpath] = []
    numbers: list[float] = []
    done = False
    for token in lex_content_stream(data):
        if token.kind in (TokenKind.WHITESPACE, TokenKind.COMMENT):
            continue
        raw = data[token.start : token.end]
        if done or token.kind not in (TokenKind.NUMBER, TokenKind.OPERATOR):
            raise ValueError("the path's bytes hold something else")
        if token.kind is TokenKind.NUMBER:
            numbers.append(float(raw))
            continue
        if raw == paint.encode("ascii"):
            done = True
        elif _OPERANDS.get(raw) != len(numbers):
            raise ValueError("an operator that does not build a path, or its operands do not fit")
        else:
            _build(out, raw, numbers)
        numbers = []
    if not done:
        raise ValueError("the path is not painted")
    if out and paint in _CLOSING_PAINTS:
        out[-1].close()
    return [s for s in out if s.drawn]  # a lone moveto paints nothing


def _build(out: list[_Subpath], op: bytes, v: list[float]) -> None:
    if op == b"m":
        out.append(_Subpath((v[0], v[1])))
        return
    if op == b"re":
        x, y, w, h = v
        box = _Subpath((x, y))
        box.add([(x + w, y)])
        box.add([(x + w, y + h)])
        box.add([(x, y + h)])
        box.close()
        out.append(box)
        return
    if not out:
        raise ValueError("the path does not start with a moveto")
    if op == b"h":
        out[-1].close()
        return
    if out[-1].closed:  # going on after a close starts at the closed subpath's first point
        out.append(_Subpath(out[-1].start))
    here = out[-1].end
    if op == b"l":
        out[-1].add([(v[0], v[1])])
    elif op == b"c":
        out[-1].add([(v[0], v[1]), (v[2], v[3]), (v[4], v[5])])
    elif op == b"v":
        out[-1].add([here, (v[0], v[1]), (v[2], v[3])])
    else:
        out[-1].add([(v[0], v[1]), (v[2], v[3]), (v[2], v[3])])


def _hull(points: tuple[Point, ...], depth: int = _HULL_DEPTH) -> list[Point]:
    """Points whose hull holds the leg.  A cubic is halved a few times: its own control points lie far outside it."""
    if not depth:
        return list(points)
    a, b, c, d = points
    ab, bc, cd = _middle(a, b), _middle(b, c), _middle(c, d)
    abc, bcd = _middle(ab, bc), _middle(bc, cd)
    top = _middle(abc, bcd)
    return _hull((a, ab, abc, top), depth - 1) + _hull((top, bcd, cd, d), depth - 1)


def _middle(a: Point, b: Point) -> Point:
    return ((a[0] + b[0]) / 2.0, (a[1] + b[1]) / 2.0)


def _reach_along(leg: _Leg, pen: Pen, half: float) -> float:
    """How far from a curve its own joins and dashes reach: two pieces of it turn by at most its fan."""
    reach = half
    if pen.join == 0.0:
        reach = max(reach, _miter_reach(0.0, leg.fan[1], pen, half))
    if pen.cap == 2.0 and pen.dashed:
        reach = max(reach, half * math.sqrt(2.0))
    return reach


def _miter_reach(low: float, high: float, pen: Pen, half: float) -> float:
    """The farthest miter tip over every turn from ``low`` to ``high`` radians; 0 when each of them is beveled."""
    near = 0.0 if low <= 0.0 <= high else min(abs(low), abs(high))
    far = max(abs(low), abs(high))
    limit = pen.miter * _MITER_SLACK
    if limit * math.cos((min(near, math.tau - far) if far > math.pi else near) / 2.0) < 1.0:
        return 0.0
    if near <= math.pi <= far:  # a reversal is among them
        return half * limit
    sharpest = math.cos((math.tau - near if near > math.pi else far) / 2.0)
    return half * min(limit, 1.0 / sharpest)


def _tips(subpath: _Subpath, legs: list[_Leg], pen: Pen, half: float) -> list[tuple[Point, float]]:
    """Where miter joins and square caps reach farther than half a width from the path: points of ink, or discs."""
    if not legs:
        x, y = subpath.start
        return [((x + sx * half, y + sy * half), 0.0) for sx in (-1, 1) for sy in (-1, 1)] if pen.cap == 2.0 else []
    out: list[tuple[Point, float]] = []
    if pen.join == 0.0:
        n = len(legs)
        for k in range(n if subpath.closed else n - 1):
            into, away = legs[k], legs[(k + 1) % n]
            out += _join(away.points[0], into, away, pen, half)
            if away.size <= _SHORT and (subpath.closed or k + 2 < n):
                out += _join(away.points[0], into, legs[(k + 2) % n], pen, half)
    if pen.cap == 2.0:
        for k, leg in enumerate(legs):
            if leg.straight:  # a dash may end at any corner
                (x, y), (x1, y1) = leg.points
                ux, uy = (x1 - x) / leg.size, (y1 - y) / leg.size
                ends = [(x, y, -ux, -uy)] if pen.dashed or (k == 0 and not subpath.closed) else []
                if pen.dashed or (k == len(legs) - 1 and not subpath.closed):
                    ends.append((x1, y1, ux, uy))
                out += [((px + half * (dx - s * dy), py + half * (dy + s * dx)), 0.0) for px, py, dx, dy in ends for s in (-1, 1)]
            elif not subpath.closed or pen.dashed:
                out += [(p, half * math.sqrt(2.0)) for p in (leg.points[0], leg.points[-1])]
        if not subpath.closed and legs[0].size <= _SHORT and len(legs) > 1:  # a dropped end leg leaves the cap to the next
            out.append((subpath.start, half * math.sqrt(2.0)))
        if not subpath.closed and legs[-1].size <= _SHORT and len(legs) > 1:
            out.append((subpath.end, half * math.sqrt(2.0)))
    return out


def _merge_short(legs: list[_Leg], closed: bool) -> list[_Leg]:
    """Neighbouring legs an engine may drop, as one: which of their points it keeps, and so where they point, is open."""
    first = next((k for k, leg in enumerate(legs) if leg.size > _SHORT), 0) if closed else 0  # no run across the seam
    out: list[_Leg] = []
    run: list[_Leg] = []
    for leg in [*legs[first:], *legs[:first], None]:
        if leg is not None and leg.size <= _SHORT:
            run.append(leg)
            continue
        if len(run) > 1:
            corners = tuple(p for part in run for p in part.points)
            run = [_Leg(corners, False, _ANY, _ANY, _ANY, sum(part.size for part in run))]
        out += run
        run = []
        if leg is not None:
            out.append(leg)
    return out


def _join(at: Point, into: _Leg, away: _Leg, pen: Pen, half: float) -> list[tuple[Point, float]]:
    """The miter tips possible at ``at`` when ``into`` arrives and ``away`` leaves in any direction of their fans."""
    (first, wide), (then, broad) = into.arriving, away.leaving
    if wide + broad >= math.pi:
        return [(at, _miter_reach(0.0, math.pi, pen, half))]
    low = then - first - wide
    turns = math.floor((low + math.pi) / math.tau) * math.tau
    low -= turns  # in [-pi, pi); ``high`` stays below 2 pi
    high = low + wide + broad
    start = (first + then - turns) / 2.0  # the mean of the two directions, and its range
    stop = start + (wide + broad) / 2.0
    out: list[tuple[Point, float]] = []
    for a, b, side in ((max(low, 0.0), high, -1.0), (low, min(high, 0.0), 1.0)):  # the tip lies outside the turn
        if a > b or (a == b == 0.0):
            continue
        far = _miter_reach(a, b, pen, half)
        if far > 0.0:
            out += [(p, 0.0) for p in _sector(at, start + side * math.pi / 2.0, stop + side * math.pi / 2.0, far)]
    return out


def _sector(at: Point, start: float, stop: float, radius: float) -> list[Point]:
    """Points whose hull, with ``at``, holds the arc of ``radius`` from ``start`` to ``stop`` radians."""
    parts = max(1, math.ceil((stop - start) / (math.pi / 8.0)))
    step = (stop - start) / parts
    out = [(at[0] + radius * math.cos(a), at[1] + radius * math.sin(a)) for a in (start, stop)]
    far = radius / math.cos(step / 2.0)
    middles = [start + (k + 0.5) * step for k in range(parts)] if step > 0.0 else []
    return out + [(at[0] + far * math.cos(a), at[1] + far * math.sin(a)) for a in middles]
