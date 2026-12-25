"""Card C1 (design plan Step 10): the move plan over a VectorIndex.

Pure bytes in, plan out.  A move changes only bytes that draw the moved paths (D8): the ``e f`` operands of a block's own
``cm`` when the block holds nothing else (D8a, the proof of D17), else ``q 1 0 0 1 tx ty cm`` ... ``Q`` around the path's
span (D8b).  The wrapper is itself a D8a block, so a second move of the same path does not nest.  Every plan is checked
against its own rescan before it is returned: the same rows, each moved CTM shifted by the delta, every other unchanged.
"""

from __future__ import annotations

import math
import re
from collections.abc import Callable, Sequence
from decimal import Decimal

import numpy as np

from model.vector_paths.edit import VectorPlan, _checked_inputs, _finish, _whole_blocks
from model.vector_paths.index import inside_clip, movable_rows
from model.vector_paths.scan import VectorIndex

# ``\d+(?:\.\d*)?`` not ``\d+\.?\d*``: the latter is quadratic on a long run of digits
_CM_OPERANDS = re.compile(
    rb"(?:[+-]?(?:\d+(?:\.\d*)?|\.\d+)[\x00\t\n\x0c\r ]+){4}([+-]?(?:\d+(?:\.\d*)?|\.\d+))[\x00\t\n\x0c\r ]+([+-]?(?:\d+(?:\.\d*)?|\.\d+))"
)
_MOVE_ERROR = 1e-4  # pt: what rounding the written operands may cost
_MAX_DIGITS = 12
#: the rescan check: MuPDF and the scanner read float32 operands, so a far-away origin carries that much error already
_SHIFT_TOLERANCE = 1e-3


def _inverse(m: np.ndarray) -> np.ndarray:
    """The inverse of (..., 2, 2) linear parts; ``ValueError`` for one that has none."""
    det = m[..., 0, 0] * m[..., 1, 1] - m[..., 0, 1] * m[..., 1, 0]
    if not (np.abs(det) > 0).all():
        raise ValueError("a matrix without an inverse")
    out = np.empty_like(m)
    out[..., 0, 0], out[..., 1, 1] = m[..., 1, 1] / det, m[..., 0, 0] / det
    out[..., 0, 1], out[..., 1, 0] = -m[..., 0, 1] / det, -m[..., 1, 0] / det
    return out


def _digits(scale: float) -> int:
    """Decimals whose rounding error, multiplied by ``scale``, stays under ``_MOVE_ERROR``."""
    need = math.ceil(math.log10(max(scale, 1e-300) / _MOVE_ERROR)) if scale > 0 else 0
    if need > _MAX_DIGITS:
        raise ValueError("a scale too large to move with this precision")
    return max(6, need)


def _operand(value: Decimal) -> bytes:
    text = format(value, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return b"0" if text in ("", "-0") else text.encode("ascii")


def plan_move(
    index: VectorIndex,
    mask: np.ndarray,
    streams: Sequence[bytes],
    delta: tuple[float, float],
    *,
    cancel: Callable[[], bool] | None = None,
) -> VectorPlan | None:
    """Move the movable rows of ``mask`` by ``delta`` (unrotated page space, the space of ``index``'s geometry); the rows
    a move refuses (``movable_rows``) stay where they are.  ``None`` when the delta writes no other byte.  A movable row
    that would reach its clip refuses the whole move: no part of the selection is left behind unasked."""
    mask, source_digests = _checked_inputs(index, mask, streams, cancel)
    dx, dy = float(delta[0]), float(delta[1])
    if not (math.isfinite(dx) and math.isfinite(dy)):
        raise ValueError("a move delta is finite")
    selected = mask & movable_rows(index)
    if not selected.any():
        raise ValueError("nothing movable is selected")
    if not inside_clip(index, (dx, dy))[selected].all():
        raise ValueError("the move would carry a path to the edge of its clip")
    paths, blocks = index.paths, index.blocks
    gstart = index.streams["global_start"].astype(np.int64)
    frame = np.array(index.frame[:4], dtype=np.float64).reshape(2, 2)
    user = np.array([dx, dy]) @ _inverse(frame)
    ctm = paths["ctm"].reshape(-1, 6)
    edits: list[list[tuple[int, int, bytes]]] = [[] for _ in streams]

    covered: np.ndarray = np.zeros(len(paths), dtype=bool)
    block_of = paths["block"].astype(np.int64)
    first_path = np.full(len(blocks), len(paths), dtype=np.int64)
    np.minimum.at(first_path, block_of[block_of >= 0], np.flatnonzero(block_of >= 0))
    done = []
    for k in _whole_blocks(index, selected).tolist():
        row = blocks[k]
        start, end = int(row["cm_operand_start"]), int(row["cm_operand_end"])
        path = int(first_path[k])
        if int(row["n_cm"]) != 1 or start < 0 or end > int(paths["path_start"][path]):
            continue
        sid = int(np.searchsorted(gstart, start, side="right")) - 1
        base = int(gstart[sid])
        m = _CM_OPERANDS.fullmatch(streams[sid], start - base, end - base)
        if m is None:  # a comment between the operands, say: wrap instead
            continue
        own = np.array([float(v) for v in streams[sid][start - base : end - base].split()[:4]]).reshape(2, 2)
        outer = _inverse(own) @ ctm[path, :4].reshape(2, 2)  # what applies after the block's own cm
        shift = user @ _inverse(outer)
        digits = _digits(float(np.abs(outer).sum()))
        for group, amount in ((1, shift[0]), (2, shift[1])):
            old = Decimal(m.group(group).decode("ascii"))
            step = Decimal(repr(float(amount))).quantize(Decimal(1).scaleb(-digits))
            if step:
                edits[sid].append((*m.span(group), _operand(old + step)))
        done.append(k)
    if done:
        covered = np.isin(block_of, np.array(done, dtype=np.int64))

    for i in np.flatnonzero(selected & ~covered).tolist():
        linear = ctm[i, :4].reshape(2, 2)
        shift = user @ _inverse(linear)
        digits = _digits(float(np.abs(linear).sum()))
        tx, ty = (_operand(Decimal(repr(float(v))).quantize(Decimal(1).scaleb(-digits))) for v in shift)
        if tx == b"0" and ty == b"0":
            continue
        start, end = int(paths["path_start"][i]), int(paths["paint_end"][i])
        sid = int(np.searchsorted(gstart, start, side="right")) - 1
        a, b = start - int(gstart[sid]), end - int(gstart[sid])
        edits[sid].append((a, b, b"q 1 0 0 1 " + tx + b" " + ty + b" cm " + streams[sid][a:b] + b" Q"))

    if not any(edits):
        return None
    ranges: list[np.ndarray] = []
    new_streams: list[bytes | None] = []
    for src, changes in zip(streams, edits, strict=True):
        changes.sort()
        ranges.append(np.array([c[:2] for c in changes], dtype=np.int64).reshape(-1, 2))
        if not changes:
            new_streams.append(None)
            continue
        pieces: list[bytes] = []
        pos = 0
        for a, b, text in changes:
            pieces += (src[pos:a], text)
            pos = b
        pieces.append(src[pos:])
        new_streams.append(b"".join(pieces))
    plan = _finish("move", index, mask, streams, source_digests, ranges, new_streams, cancel)
    _check_moved(index, plan.derived, selected, user)
    return plan


def _check_moved(before: VectorIndex, after: VectorIndex, moved: np.ndarray, user: np.ndarray) -> None:
    """The rescan of the planned bytes shows the move and nothing else, or ``ValueError``."""
    old, new = before.paths, after.paths
    if len(old) != len(new) or before.stopped_at_inline_image != after.stopped_at_inline_image:
        raise ValueError("the planned move changes the number of paths")
    if not np.array_equal(before.clips, after.clips) or not movable_rows(after)[moved].all():
        raise ValueError("the planned move changes a clip or leaves one")
    same = [name for name in ("paint", "flags") if (old[name] != new[name]).any()]
    want = old["ctm"].reshape(-1, 6).astype(np.float64).copy()
    want[moved, 4:6] += user
    off = np.abs(want - new["ctm"].reshape(-1, 6))
    slack = _SHIFT_TOLERANCE + 4 * float(np.finfo(np.float32).eps) * np.abs(want).max(axis=1, initial=0.0)
    if same or (off[:, 4:6] > slack[:, None]).any() or (off[~moved] != 0).any() or (off[moved, :4] > 1e-9 * (1 + np.abs(want[moved, :4]))).any():
        raise ValueError(f"the planned move is not the asked one ({same or 'matrix'})")
