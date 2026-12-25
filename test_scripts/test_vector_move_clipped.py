"""Lane A5, the CLIPPED relaxation (plans/a5-clipped-design.md): a clipped path moves only when its whole ink is proved to lie
strictly inside one axis-parallel rectangle clip, where it is and where it goes.  The positive cases are checked on the
page MuPDF renders: the moved picture equals a page drawn at the new place without any clip."""

from __future__ import annotations

import io
import math
import random

import fitz
import numpy as np
import pytest

from model.vector_paths import transport
from model.vector_paths.index import movable_rows, resident_bytes
from model.vector_paths.move import plan_move
from model.vector_paths.scan import PathFlag, scan_page

PAGE = (1.0, 0.0, 0.0, -1.0, 0.0, 200.0)
CLIP = b"20 20 160 160 re W n "
SQUARE = b"1 0 0 rg 60 60 30 30 re f"


def _both(body: bytes, frame=PAGE):
    g = scan_page([body], frame)
    f = scan_page([body], frame, accelerated=True)
    assert (g.scanner, f.scanner) == ("G", "F")
    assert g.clips.tobytes() == f.clips.tobytes()
    assert g.paths.tobytes() == f.paths.tobytes()
    return g


def _pixels(body: bytes, zoom: float) -> np.ndarray:
    with fitz.open() as doc:
        page = doc.new_page(width=200, height=200)
        page.insert_text((5, 5), " ")
        doc.update_stream(page.get_contents()[0], body)
        pix = page.get_pixmap(matrix=fitz.Matrix(zoom, zoom), alpha=False)
        return np.frombuffer(pix.samples, np.uint8).reshape(pix.height, pix.width, 3).copy()


def _last(index) -> np.ndarray:
    return np.arange(len(index.paths)) == len(index.paths) - 1


# --------------------------------------------------------------------------------------------------------- what may move

PROVED = {
    "re": CLIP + SQUARE,
    "even odd": b"20 20 160 160 re W* n " + SQUARE,
    "lines closed by h": b"20 20 m 180 20 l 180 180 l 20 180 l h W n " + SQUARE,
    "lines left open": b"20 20 m 180 20 l 180 180 l 20 180 l W n " + SQUARE,
    "negative size": b"180 180 -160 -160 re W n " + SQUARE,
    "two clips": b"0 0 200 200 re W n " + CLIP + SQUARE,
    "turned a quarter": b"0 1 -1 0 200 0 cm " + CLIP + SQUARE,
    "thick stroke": CLIP + b"4 w 1 j 60 60 m 90 90 l 120 60 l S",
    "miter stroke": CLIP + b"2 w 80 80 m 100 80 l 80 82 l S",
    "restored by Q": CLIP + b"q 0 0 5 5 re W n Q " + SQUARE,
    "clip and paint in one q": b"q " + CLIP + b"q 1 0 0 1 0 0 cm " + SQUARE + b" Q Q",
}


@pytest.mark.parametrize("name", PROVED)
@pytest.mark.parametrize("zoom", [1, 2, 4])
def test_a_proved_clipped_path_moves_and_the_picture_is_the_one_without_the_clip(name, zoom) -> None:
    body = PROVED[name]
    index = _both(body)
    pick = _last(index)
    assert index.paths["flags"][pick][0] & PathFlag.CLIPPED and movable_rows(index)[pick][0]
    plan = plan_move(index, pick, [body], (13.0, -7.0))
    free = body.replace(b"W* n", b"n").replace(b"W n", b"n")
    free_index = scan_page([free], PAGE)
    expected = plan_move(free_index, _last(free_index), [free], (13.0, -7.0))
    assert (_pixels(plan.new_streams[0], zoom) == _pixels(expected.new_streams[0], zoom)).all()
    assert (_pixels(body, zoom) != _pixels(plan.new_streams[0], zoom)).any()


REFUSED = {
    "touches the clip": CLIP + b"20 60 30 30 re f",
    "outside the clip": CLIP + b"0 0 10 10 re f",
    "stroke width reaches out": CLIP + b"12 w 1 j 24 60 m 60 60 l 60 90 l S",
    "miter spike reaches out": CLIP + b"4 w 60 100 m 25 101 l 60 102 l S",
    "square cap reaches out": CLIP + b"16 w 2 J 1 j 30 60 m 60 60 l S",
    "hairline next to the clip": CLIP + b"0 w 1 j 20.5 60 m 60 60 l S",
    "thin fill next to the clip": CLIP + b"20.5 60 0.01 30 re f",
    "two rectangles": b"20 20 70 160 re 95 20 85 160 re W n " + SQUARE,
    "a triangle": b"20 20 m 180 20 l 20 180 l h W n " + SQUARE,
    "slanted": b"20 20 m 180 21 l 180 180 l 20 180 l h W n " + SQUARE,
    "walked back over itself": b"20 20 m 180 20 l 20 20 l 20 180 l h W n " + SQUARE,
    "bow tie": b"20 20 m 180 180 l 180 20 l 20 180 l h W n " + SQUARE,
    "skewed": b"q 1 0 0.2 1 0 0 cm " + CLIP + b"60 60 30 30 re f Q",
    "round": b"20 20 m 20 180 180 180 180 20 c h W n " + SQUARE,
    "nested narrow clip": CLIP + b"65 65 10 10 re W n " + SQUARE,
    "empty intersection": CLIP + b"190 190 5 5 re W n " + SQUARE,
    "unknown under a rectangle": b"20 20 m 180 20 l 20 180 l h W n " + CLIP + SQUARE,
    "no path": b"W n " + SQUARE,
    "text clip": b"BT 7 Tr (X) Tj ET " + CLIP + SQUARE,
    "no area": b"20 20 160 0 re W n " + SQUARE,
    "optional content clip": b"/OC /A BDC " + CLIP + b"EMC " + SQUARE,
    "unknown pen": b"/G gs " + CLIP + b"60 60 m 90 90 l S",
    "bad cap": CLIP + b"7 J 60 60 m 90 90 l S",
}


@pytest.mark.parametrize("name", REFUSED)
def test_what_is_not_proved_stays_refused(name) -> None:
    index = _both(REFUSED[name])
    pick = _last(index)
    assert index.paths["flags"][pick][0] & PathFlag.CLIPPED
    assert not movable_rows(index)[pick][0]
    with pytest.raises(ValueError):
        plan_move(index, pick, [REFUSED[name]], (1.0, 1.0))


def test_a_clip_is_gone_after_its_q() -> None:
    index = _both(b"q " + CLIP + b"Q " + SQUARE)
    assert not index.paths["flags"][-1] & PathFlag.CLIPPED and len(index.clips) == 0


@pytest.mark.parametrize("delta", [(95.0, 0.0), (-45.0, 0.0), (0.0, 90.0), (0.0, -90.0), (500.0, 0.0)])
def test_a_move_out_of_the_clip_refuses_the_whole_selection(delta) -> None:
    body = b"q " + CLIP + SQUARE + b" Q 0 0 1 rg 100 100 5 5 re f"
    index = _both(body)
    every = movable_rows(index)
    assert every.tolist() == [False, True, True]
    with pytest.raises(ValueError, match="clip"):
        plan_move(index, every, [body], delta)
    assert plan_move(index, np.array([False, False, True]), [body], delta) is not None  # the free path alone still moves


def test_a_moved_clipped_path_can_move_again_and_back() -> None:
    body = CLIP + SQUARE
    index = _both(body)
    first = plan_move(index, _last(index), [body], (20.0, 0.0))
    back = plan_move(first.derived, _last(index), first.new_streams, (-20.0, 0.0))
    assert (_pixels(back.new_streams[0], 2) == _pixels(body, 2)).all()


def test_the_clip_setter_never_moves() -> None:
    body = CLIP + SQUARE
    index = _both(body)
    assert movable_rows(index).tolist() == [False, True]


# ------------------------------------------------------------------------------------------------------------- the table


def test_the_table_names_the_setter_and_the_reach_of_the_pen() -> None:
    body = (b"0 0 200 200 re W n " + CLIP + SQUARE + b" 1 0 0 RG 4 w 1 1 m 9 9 l S 2 J 1 j 1 1 m 9 9 l S "
            b"0 J 1 1 m 9 9 l S BT 7 Tr (X) Tj ET 1 1 m 9 9 l S")
    clips = _both(body).clips
    assert clips["path"].tolist() == [1, 2, 3, 4, 5, 6]
    assert clips["by"].tolist() == [0, 1, 1, 1, 1, -2]
    assert clips["spike"].tolist() == [0.0, 0.0, 10.0, math.sqrt(2.0), 1.0, 1.0]


def _program(rng: random.Random) -> bytes:
    """Random q/Q nesting, clips of every kind, pens and paints; always balanced."""
    out: list[bytes] = []
    depth = 0
    for _ in range(rng.randrange(5, 60)):
        kind = rng.randrange(12)
        x, y, w, h = (rng.randrange(0, 190) for _ in range(4))
        if kind == 0:
            out.append(b"q")
            depth += 1
        elif kind == 1 and depth:
            out.append(b"Q")
            depth -= 1
        elif kind <= 3:
            out.append(b"%d %d %d %d re %s %s" % (x, y, w, h, rng.choice((b"W", b"W*")), rng.choice((b"n", b"f", b"S"))))
        elif kind == 4:
            out.append(b"%d %d m %d %d l %d %d l h W n" % (x, y, w, h, y, x))
        elif kind == 5:
            out.append(rng.choice((b"W n", b"BT 7 Tr (X) Tj ET", b"BT 0 Tr (X) Tj ET", b"/G gs", b"W 1 1 m 2 2 l S")))
        elif kind == 6:
            out.append(rng.choice((b"2 w", b"0 w", b"1 J", b"2 J", b"0 J", b"5 J", b"0 j", b"1 j", b"3 M", b"0.5 M", b"9 j")))
        elif kind == 7:
            out.append(rng.choice((b"1 0 0 1 3 4 cm", b"0 1 -1 0 200 0 cm", b"2 0 0 2 0 0 cm", b"1 0 .2 1 0 0 cm")))
        else:
            out.append(b"%d %d m %d %d l %s" % (x, y, w, h, rng.choice((b"S", b"B", b"f", b"n"))))
    return b" ".join(out + [b"Q"] * depth)


@pytest.mark.parametrize("seed", range(300))
def test_both_scanners_write_the_same_clip_table(seed) -> None:
    index = _both(_program(random.Random(seed)))
    clipped = np.flatnonzero((index.paths["flags"] & int(PathFlag.CLIPPED)) != 0)
    assert index.clips["path"].tolist() == clipped.tolist()
    assert (index.clips["by"] < index.clips["path"]).all() and not (index.clips["by"] == -1).any()


def _saved(index, tmp_path) -> bytes:
    path = tmp_path / "i.npy"
    transport.save_index(index, path)
    return path.read_bytes()


def test_the_child_file_carries_the_table_and_resident_bytes_counts_it(tmp_path) -> None:
    index = _both(CLIP + SQUARE)
    data = _saved(index, tmp_path)
    loaded = transport._read(io.BytesIO(data), len(data))
    assert loaded.clips.tobytes() == index.clips.tobytes() and loaded.nbytes == index.nbytes
    assert movable_rows(loaded).tolist() == [False, True]
    empty = _both(SQUARE)
    assert resident_bytes(index) - resident_bytes(empty) >= index.clips.nbytes > 0


@pytest.mark.parametrize("field, value", [
    ("by", -1), ("by", 1), ("by", -3), ("by", 99), ("path", 0), ("spike", -1.0), ("spike", math.nan),
])
def test_a_damaged_clip_table_is_refused(tmp_path, field, value) -> None:
    index = scan_page([CLIP + SQUARE], PAGE)
    index.clips[field][0] = value
    data = _saved(index, tmp_path)
    with pytest.raises(ValueError, match="clip"):
        transport._read(io.BytesIO(data), len(data))


def test_a_setter_reference_must_name_a_path_that_sets_a_clip(tmp_path) -> None:
    index = scan_page([b"1 1 m 2 2 l S " + CLIP + SQUARE], PAGE)
    index.clips["by"][0] = 0
    data = _saved(index, tmp_path)
    with pytest.raises(ValueError, match="clip"):
        transport._read(io.BytesIO(data), len(data))
