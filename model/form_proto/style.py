"""U4 prototype: when do two paths of a ``VectorIndex`` have the same style?

The index holds no colour, and its pen table is empty behind a clip or a ``gs``, so the style is read from the content
bytes the index was scanned from: paint operator, line width, cap, join, miter limit, dash, colours and alphas.  The answer
proves that two styles are EQUAL, not what they are: two paths of one container whose state was set by the same operators
and the same resource names look the same, whatever those resources hold.  A form's paths are read with ``form_*``: what the
form inherits through a name is in none of its bytes, so it is known only as "inherited that way".
"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING

import numpy as np

from model.form_proto.ink import Pen
from model.vector_paths.scan import PAINT_NAMES, ExtGStateTable, VectorIndex

if TYPE_CHECKING:
    from model.form_proto.edits import FormIndex

STROKES = frozenset({"S", "s", "B", "B*", "b", "b*"})
_FILLS = frozenset({"f", "F", "f*", "B", "B*", "b", "b*"})

_WS = rb"\x00\t\n\x0c\r "
_START = rb"(?<![^" + _WS + rb"()<>\[\]{}])"  # not after a slash: /g is a name
_END = rb"(?![^" + _WS + rb"()<>\[\]{}/%])"
_NUM = rb"[+\-0-9.]+[" + _WS + rb"]+"
_NAME = rb"/[^" + _WS + rb"()<>\[\]{}/%]*[" + _WS + rb"]*"
# Only operators that change a style are matched; the regex engine skips the path geometry between them.  Comments and
# strings are matched so that nothing is read inside one.  An operator whose operands do not fit its alternative still
# matches as ``bare``: its value is then unknown, never overlooked.
_EVENT = re.compile(
    rb"%[^\r\n]*|<[0-9A-Fa-f" + _WS + rb"]*>|(?P<string>\()"
    + rb"|" + _START + rb"(?P<nums>(?:" + _NUM + rb"){1,4})(?P<op>rg|RG|g|G|k|K|w|J|j|M)" + _END
    + rb"|(?P<name>" + _NAME + rb")(?P<use>gs|cs|CS)" + _END
    + rb"|\[(?P<dash>[^\[\]()<>%/]*)\][" + _WS + rb"]*(?P<phase>[+\-0-9.]+)[" + _WS + rb"]+d" + _END
    + rb"|" + rb"(?P<parts>(?:" + _START + _NUM + rb"|" + _NAME + rb")(?:" + _NUM + rb"|" + _NAME + rb"){0,32})"
    + rb"(?P<set>scn|SCN|sc|SC)" + _END
    + rb"|" + _START + rb"(?P<bare>rg|RG|g|G|k|K|w|J|j|M|d|gs|cs|CS|scn|SCN|sc|SC|q|Q|ID)" + _END
)
_PARENS = re.compile(rb"\\[\s\S]|[()]")
_ARITY = {b"g": 1, b"rg": 3, b"k": 4}

# A state is one value per field.  A value is a number, or a tuple saying how it was set when that is all that is known.
Value = object
State = tuple[Value, ...]
# ``rest``: every ``gs`` the scanner did not resolve; it may have set a blend mode or a soft mask no later operator undoes.
_FIELDS = ("fill", "stroke", "w", "J", "j", "M", "d", "ca", "CA", "rest")
PEN_FIELDS = frozenset(_FIELDS[2:])  # what an unread ``gs`` may set
_AT = {name: k for k, name in enumerate(_FIELDS)}
_INITIAL: State = (("g", 0.0), ("g", 0.0), 1.0, 0.0, 0.0, 10.0, ((), 0.0), 1.0, 1.0, ())
_TABLE_FIELDS = ("w", "J", "j", "M", "ca", "CA")  # the order of an ExtGStateTable row


def style_keys(index: VectorIndex, streams: Sequence[bytes]) -> np.ndarray:
    """int64 per path row: equal keys mean a proved equal style."""
    return _keys(index, streams, None)


def form_style_keys(source: FormIndex) -> np.ndarray:
    """:func:`style_keys` for the paths of a form, with what it inherits through names kept apart from the defaults."""
    return _keys(source.index, [source.prefix, source.form], source.inherited)


def _keys(index: VectorIndex, streams: Sequence[bytes], inherited: Mapping[str, Value] | None) -> np.ndarray:
    if not len(index.paths):
        return np.zeros(0, dtype=np.int64)
    state, states, scale, shape = _in_force(index, streams, inherited)
    rows = np.column_stack([
        state, index.paths["paint"].astype(np.int64), np.round(scale * 1e5).astype(np.int64),
        np.round(shape * 1e5).astype(np.int64),
    ])
    kinds, which = np.unique(rows, axis=0, return_inverse=True)
    seen: dict[object, int] = {}
    keys = [
        seen.setdefault(_look(states[s], PAINT_NAMES[p], z / 1e5, tuple(pen)), len(seen)) for s, p, z, *pen in kinds.tolist()
    ]
    return np.array(keys, dtype=np.int64)[which.reshape(-1)]


def line_widths(index: VectorIndex, streams: Sequence[bytes]) -> np.ndarray:
    """Page-space line width per path row, also where the index gave its pen up; NaN when the bytes do not say."""
    return _widths(index, streams, None)


def form_line_widths(source: FormIndex) -> np.ndarray:
    """:func:`line_widths` for the paths of a form; NaN also where the width came to it through a name."""
    return _widths(source.index, [source.prefix, source.form], source.inherited)


def form_pens(source: FormIndex) -> dict[int, Pen]:
    """Path row -> its pen in the path's own user space, for the rows whose pen the bytes state."""
    if not len(source.index.paths):
        return {}
    state, states, _, _ = _in_force(source.index, [source.prefix, source.form], source.inherited)
    pens = [_pen(s) for s in states]
    return {row: pen for row, s in enumerate(state.tolist()) if (pen := pens[s]) is not None}


def _pen(state: State) -> Pen | None:
    width, cap, join, miter = (state[_AT[k]] for k in ("w", "J", "j", "M"))
    if not (isinstance(width, float) and isinstance(cap, float) and isinstance(join, float) and isinstance(miter, float)):
        return None
    return Pen(width, cap, join, miter, dashed=state[_AT["d"]] != ((), 0.0))


def _widths(index: VectorIndex, streams: Sequence[bytes], inherited: Mapping[str, Value] | None) -> np.ndarray:
    if not len(index.paths):
        return np.zeros(0)
    state, states, scale, _ = _in_force(index, streams, inherited)
    known = np.array([w if isinstance(w, float) else np.nan for w in (s[_AT["w"]] for s in states)])
    return known[state] * scale


def _in_force(
    index: VectorIndex, streams: Sequence[bytes], inherited: Mapping[str, Value] | None
) -> tuple[np.ndarray, list[State], np.ndarray, np.ndarray]:
    """``(state number per row, the states, page points per user unit per row, the pen's shape per row)``.

    The shape is the ellipse a round pen of that scale becomes, as the three numbers of its quadratic form: equal for two
    matrices that differ by a turn or a mirror, not for ``4 0 0 1`` and ``4 0 0 4``.  ``inherited`` replaces fields of the
    state where the second stream starts."""
    if inherited:
        _, ids, states = _changes(streams[0], index.extgstate, _INITIAL)
        start = tuple(inherited.get(name, states[ids[-1]][k]) for k, name in enumerate(_FIELDS))
        offsets, ids, states = _changes(b"".join(streams[1:]), index.extgstate, start)
        offsets = offsets + len(streams[0])
    else:
        offsets, ids, states = _changes(b"".join(streams), index.extgstate, _INITIAL)
    starts = index.paths["path_start"].astype(np.int64) - int(index.streams["global_start"][0])
    a, b, c, d = (index.paths["ctm"][:, k] for k in range(4))
    fa, fb, fc, fd = index.frame[:4]
    a, b, c, d = a * fa + b * fc, a * fb + b * fd, c * fa + d * fc, c * fb + d * fd
    scale = np.hypot((a + d) / 2, (b - c) / 2) + np.hypot((a - d) / 2, (b + c) / 2)  # the index's own width factor
    size = np.where(scale > 0, scale, 1.0) ** 2
    shape = np.stack([a * a + c * c, a * b + c * d, b * b + d * d], axis=1) / size[:, None]
    return ids[np.searchsorted(offsets, starts, "right") - 1], states, scale, shape


def _look(state: State, paint: str, scale: float, shape: tuple[int, ...]) -> tuple:
    """What of ``state`` a paint shows, lengths in page space where their value is known."""
    out: list[object] = [paint, state[_AT["rest"]]]
    if paint in _FILLS:
        out += [state[_AT["fill"]], state[_AT["ca"]]]
    if paint in STROKES:
        out += [shape, state[_AT["stroke"]], state[_AT["CA"]], _length(state[_AT["w"]], scale)]
        out += [state[_AT["J"]], state[_AT["j"]], state[_AT["M"]]]
        dash = state[_AT["d"]]
        if isinstance(dash, tuple) and len(dash) == 2 and isinstance(dash[0], tuple):
            out.append((tuple(_length(v, scale) for v in dash[0]), _length(dash[1], scale) if dash[0] else 0.0))
        else:
            out.append((dash, scale))
    return tuple(out)


def _length(value: Value, scale: float) -> object:
    return round(value * scale, 3) if isinstance(value, float) else (value, scale)


def _changes(data: bytes, table: ExtGStateTable, state: State) -> tuple[np.ndarray, np.ndarray, list[State]]:
    """``(offsets, ids, states)``: from ``offsets[k]`` on, ``states[ids[k]]`` is in force, first the given ``state``.
    Reading stops at an inline image, where the index stops too."""
    numbered: dict[State, int] = {state: 0}
    offsets, ids = [0], [0]
    stack: list[State] = []
    pos = 0
    while (match := _EVENT.search(data, pos)) is not None:
        pos = match.end()
        if match["string"]:
            pos = _string_end(data, match.start())
            continue
        bare = match["bare"]
        if bare == b"ID":
            break
        if bare == b"q":
            stack.append(state)
            continue
        if bare == b"Q":
            state = stack.pop() if stack else state
        elif match["op"] or match["use"] or match["phase"] or match["set"] or bare:
            state = _after(state, match, table)
        else:
            continue  # a comment or a hexadecimal string
        offsets.append(pos)
        ids.append(numbered.setdefault(state, len(numbered)))
    return np.array(offsets, dtype=np.int64), np.array(ids, dtype=np.int64), list(numbered)


def _after(state: State, match: re.Match[bytes], table: ExtGStateTable) -> State:
    values = list(state)
    if match["op"]:
        op = match["op"]
        found = _numbers(match["nums"])
        lower = op.lower()
        if lower in _ARITY:
            values[_AT["stroke" if op.isupper() else "fill"]] = (
                (lower.decode(), *found) if len(found) == _ARITY[lower] else _unknown(match)
            )
        else:
            values[_AT[op.decode()]] = found[0] if len(found) == 1 else _unknown(match)
    elif match["phase"]:
        dash, phase = _numbers(match["dash"]), _numbers(match["phase"])
        values[_AT["d"]] = (dash, phase[0]) if len(phase) == 1 and len(dash) == len(match["dash"].split()) else _unknown(match)
    elif match["use"] == b"gs":
        _apply_gs(values, match["name"].strip(), table)
    elif match["use"]:
        values[_AT["stroke" if match["use"] == b"CS" else "fill"]] = ("space", match["name"].strip())
    elif match["set"]:
        side = _AT["stroke" if match["set"].isupper() else "fill"]
        before = values[side]
        space = before[:2] if isinstance(before, tuple) and before[0] == "space" else before
        values[side] = (*space, "set", *match["parts"].split()) if isinstance(space, tuple) else _unknown(match)
    else:
        op = match["bare"]
        if op == b"gs":
            for field in _FIELDS[2:]:
                values[_AT[field]] = _unknown(match)
        elif op in (b"w", b"J", b"j", b"M", b"d"):
            values[_AT[op.decode()]] = _unknown(match)
        else:
            values[_AT["stroke" if op.isupper() else "fill"]] = _unknown(match)
    return tuple(values)


def _apply_gs(values: list[Value], name: bytes, table: ExtGStateTable) -> None:
    """A state the scanner resolved sets known values.  Any other may set every pen field: the value becomes "``name`` over
    what stood before", which two paths can share; applying the same name again changes nothing."""
    known = table.get(name)
    if known is not None and not any(isinstance(v, float) and math.isnan(v) for v in known):
        for field, value in zip(_TABLE_FIELDS, known, strict=True):
            if value is not None:
                values[_AT[field]] = float(value)
        return
    for field in _FIELDS[2:]:
        before = values[_AT[field]]
        if not (isinstance(before, tuple) and before[:2] == ("gs", name)):
            values[_AT[field]] = ("gs", name, before)


def _unknown(match: re.Match[bytes]) -> Value:
    return ("unknown", match.start())  # equal to nothing set elsewhere


def _numbers(raw: bytes) -> tuple[float, ...]:
    try:
        return tuple(float(v) + 0.0 for v in raw.split())
    except ValueError:
        return ()


def _string_end(data: bytes, pos: int) -> int:
    depth = 0
    for match in _PARENS.finditer(data, pos):
        depth += {b"(": 1, b")": -1}.get(match.group(), 0)
        if depth == 0:
            return match.end()
    return len(data)
