"""U4 prototype: connected and same-style selection over a VectorIndex, against a brute-force reference."""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from model.form_proto import connect, style  # noqa: E402
from model.vector_paths.scan import PathFlag, scan_page  # noqa: E402

FRAME = (1.0, 0.0, 0.0, -1.0, 0.0, 800.0)


def _index(content: bytes):
    return scan_page([content], FRAME), [content]


def _pick(content: bytes, row: int = 0, *, styled: bool = False, **options) -> tuple[list[int], int]:
    index, streams = _index(content)
    seed = np.zeros(len(index.paths), dtype=bool)
    seed[row] = True
    kind = style.style_keys(index, streams) if styled else None
    mask, locked = connect.select_connected(index, seed, style=kind, **options)
    return np.flatnonzero(mask).tolist(), locked


def test_ends_connect_through_other_paths_and_a_gap_does_not():
    chain = b"0 0 m 10 0 l S 10 0 m 10 10 l S 10 10 m 20 10 l S 20.2 10 m 30 10 l S"
    assert _pick(chain) == ([0, 1, 2], 0)
    assert _pick(chain, tolerance=0.3) == ([0, 1, 2, 3], 0)


def test_a_tee_connects_only_when_asked_and_a_crossing_never():
    assert _pick(b"0 0 m 100 0 l S 50 0 m 50 40 l S") == ([0, 1], 0)
    assert _pick(b"0 0 m 100 0 l S 50 0 m 50 40 l S", tees=False) == ([0], 0)
    assert _pick(b"0 0 m 100 0 l S 50 -20 m 50 40 l S") == ([0], 0)


def test_the_inner_points_of_a_curve_are_not_ends():
    index, _ = _index(b"0 0 m 0 60 100 60 100 0 c S")
    middle = index.segments[len(index.segments) // 2]
    x, y = float(middle["x0"]), 800.0 - float(middle["y0"])
    curve = b"0 0 m 0 60 100 60 100 0 c S "
    touching = f"{x:.6f} {y:.6f} m {x:.6f} 200 l S".encode()
    assert _pick(curve + touching, tees=False) == ([0], 0)
    assert _pick(curve + touching) == ([0, 1], 0)  # it does meet the curve: a tee
    assert _pick(curve + b"100 0 m 150 0 l S", tees=False) == ([0, 1], 0)


def test_a_locked_row_conducts_but_is_not_selected():
    content = b"0 0 m 10 0 l S /OC /L BDC 10 0 m 20 0 l S EMC 20 0 m 30 0 l S"
    index, _ = _index(content)
    assert not int(index.paths["flags"][1]) & int(PathFlag.EDITABLE)
    assert _pick(content) == ([0, 2], 1)


def _same(first: bytes, second: bytes, extgstate=None) -> bool:
    """Whether two lines, each drawn after its own setup inside q .. Q, have one style."""
    content = b"q " + first + b" 0 0 m 10 0 l S Q q " + second + b" 10 0 m 20 0 l S Q"
    index = scan_page([content], FRAME, extgstate=extgstate or {})
    keys = style.style_keys(index, [content])
    assert len(keys) == 2
    return bool(keys[0] == keys[1])


@pytest.mark.parametrize("first, second, same", [
    (b"1 0 0 RG 1 w", b"1.0 0 .0 RG 1 w", True),
    (b"1 0 0 RG", b"0 0 1 RG", False),
    (b"1 w", b"2 w", False),
    (b"1 w", b"[3] 0 d 1 w", False),
    (b"[3 1] 0 d", b"[3.0 1.] 0 d", True),
    (b"1 J", b"0 J", False),
    (b"1 w", b"2 0 0 2 0 0 cm 0.5 w", True),  # the same width on the page
    (b"[2] 0 d", b"2 0 0 2 0 0 cm 0.5 w [2] 0 d", False),  # the dash is twice as long
    (b"/P CS /X SCN", b"/P CS /X SCN", True),  # unknown colour, set the same way
    (b"/P CS /X SCN", b"/P CS /Y SCN", False),
    (b"/P CS 0.5 SCN", b"/Q CS 0.5 SCN", False),
    (b"/G gs", b"/G gs", True),
    (b"/G gs", b"/G gs /G gs", True),
    (b"/G gs", b"/H gs", False),
    (b"/G gs", b"", False),  # /G may set anything
    (b"5 w /G gs", b"/G gs", False),
    (b"/G gs 1 w", b"/G gs 3 w", False),
    (b"(1 0 0 RG \\( ) Tj", b"", True),
    (b"% 1 0 0 RG\n", b"", True),
    (b"0 0 1 rg", b"1 0 0 rg", True),  # a stroke does not show the fill colour
])
def test_two_styles_are_equal_only_when_the_bytes_prove_it(first, second, same):
    assert _same(first, second) is same


def test_a_resolved_extgstate_gives_values_instead_of_names():
    table = {b"/A": (2.0, None, None, None, None, 0.5), b"/B": (2.0, None, None, None, None, 0.5)}
    assert _same(b"/A gs", b"/B gs", table)
    assert not _same(b"/A gs", b"", table)
    assert not _same(b"/A gs", b"/B gs 3 w", table)


def test_same_style_stops_the_walk():
    line = b"%d 0 m %d 0 l S "
    head = b"1 0 0 RG 1 w " + line % (0, 10)
    assert _pick(head + line % (10, 20) + b"2 w " + line % (20, 30), styled=True) == ([0, 1], 0)


def _reference(index, tolerance: float, tees: bool, kind) -> np.ndarray:
    """Every pair of paths, every pair of segments, plain Python."""
    n = len(index.paths)
    takes = connect.participants(index)
    label = list(range(n))

    def root(i):
        while label[i] != i:
            i = label[i]
        return i

    seg = [tuple(float(s[k]) for k in ("x0", "y0", "x1", "y1")) for s in index.segments]
    own = [int(p) for p in index.segments["path"]]
    for i in range(len(seg)):
        for j in range(len(seg)):
            a, b = own[i], own[j]
            if a == b or not (takes[a] and takes[b]) or (kind is not None and kind[a] != kind[b]):
                continue
            for px, py in (seg[i][:2], seg[i][2:]):
                x0, y0, x1, y1 = seg[j]
                if tees:
                    dx, dy = x1 - x0, y1 - y0
                    size = dx * dx + dy * dy
                    u = min(1.0, max(0.0, ((px - x0) * dx + (py - y0) * dy) / size)) if size else 0.0
                    near = np.hypot(px - x0 - u * dx, py - y0 - u * dy)
                else:
                    near = min(np.hypot(px - x0, py - y0), np.hypot(px - x1, py - y1))
                if near <= tolerance:
                    ra, rb = root(a), root(b)
                    label[max(ra, rb)] = min(ra, rb)
    return np.array([root(i) for i in range(n)])


@pytest.mark.parametrize("seed", range(8))
def test_components_equal_the_brute_force_reference(seed):
    rng = np.random.default_rng(seed)
    grid = rng.integers(0, 12, size=(70, 4)) * 5.0 + rng.normal(0, 0.03, size=(70, 4))
    colours = rng.choice([b"1 0 0 RG", b"0 G"], size=70)
    content = b" ".join(
        c + f" {a:.4f} {b:.4f} m {x:.4f} {y:.4f} l S".encode() for c, (a, b, x, y) in zip(colours, grid, strict=True)
    )
    index, streams = _index(content)
    for tees in (False, True):
        for kind in (None, style.style_keys(index, streams)):
            for tolerance in (0.05, 0.9):
                got = connect.components(index, tolerance=tolerance, tees=tees, style=kind)
                assert np.array_equal(got.label, _reference(index, tolerance, tees, kind)), (tees, tolerance)


def test_a_page_beyond_the_budget_raises_instead_of_answering_in_part(monkeypatch):
    monkeypatch.setattr(connect, "MAX_PAIRS", 10)
    with pytest.raises(connect.ConnectLimit):
        _pick(b"".join(b"0 %d m 100 %d l S " % (y, y) for y in range(20)))


def test_an_empty_page_and_a_bad_seed():
    index, _ = _index(b"")
    assert connect.components(index).label.size == 0
    index, _ = _index(b"0 0 m 1 1 l S")
    with pytest.raises(ValueError):
        connect.select_connected(index, np.zeros(2, dtype=bool))
    with pytest.raises(ValueError):
        connect.components(index, tolerance=1.5)
