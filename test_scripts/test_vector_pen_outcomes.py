"""B7 pick outcomes on PDFs constructed and rendered by MuPDF."""

from __future__ import annotations

import io
import json
import math
from dataclasses import dataclass
from unittest.mock import patch

import fitz
import numpy as np
import pytest

from model.vector_paths import transport
from model.vector_paths.edit import plan_delete
from model.vector_paths.extgstate import resolve_extgstate
from model.vector_paths.index import select
from model.vector_paths.scan import PAINT_NAMES, PathFlag, scan_page


def _legacy_pick(index, point, tol):
    """Frozen 470b9e0a click logic for S strokes, n clips and the closed straight f underlay."""
    px, py = point
    for i in range(len(index.paths) - 1, -1, -1):
        row = index.paths[i]
        if not row["flags"] & int(PathFlag.EDITABLE):
            continue
        paint = PAINT_NAMES[row["paint"]]
        assert paint in {"S", "f"}
        width = float(row["line_width"])
        radius = max(tol, width / 2 if math.isfinite(width) and width > 0 else 0) if paint == "S" else tol
        dots = index.dots[index.dots["path"] == i]
        if ((dots["x"] - px) ** 2 + (dots["y"] - py) ** 2 <= radius**2).any():
            return i
        a0, count = int(row["seg_start"]), int(row["seg_count"])
        x0, y0, x1, y1 = row["bbox"].astype(np.float64)
        broad = radius + (0.0025 if paint == "f" else 0)
        if not count or not (x0 - broad <= px <= x1 + broad and y0 - broad <= py <= y1 + broad):
            continue
        seg = index.segments[a0 : a0 + count]
        ax, ay, bx, by = (seg[k] for k in ("x0", "y0", "x1", "y1"))
        dx, dy = bx - ax, by - ay
        length2 = dx**2 + dy**2
        t = np.zeros(count)
        nz = length2 > 0
        t[nz] = ((px - ax[nz]) * dx[nz] + (py - ay[nz]) * dy[nz]) / length2[nz]
        t = np.clip(t, 0, 1)
        if (np.hypot(px - (ax + t * dx), py - (ay + t * dy)) <= radius).any():
            return i
        if paint == "f":
            assert not seg["from_cubic"].any()
            cross = dx * (py - ay) - dy * (px - ax)
            up = (ay <= py) & (py < by) & (cross > 0)
            down = (by <= py) & (py < ay) & (cross < 0)
            if up.sum() != down.sum():
                return i
    return None


PAGE = 200
SCALE = 8
LINE = "40 50 m 80 50 l"
CUBIC = "40 50 m 50 64 70 64 80 50 c"
IDENTITY = (1, 0, 0, 1, 0, 0)
ANISOTROPIC = (2, 0, 0, 0.5, -15, 45)
ROTATED = (0, 1, -1, 0, 150, 15)
SHEARED = (1.5, 0.5, 0.5, 1, -25, -25)
CLIP = "30 35 60 50 re W n"


@dataclass(frozen=True)
class Stroke:
    cap: int
    construction: str = LINE
    transform: tuple = IDENTITY
    setup: str = ""
    width: int = 12
    # The fixture declares exactly which D3 predicate is permitted at its probes.
    butt: tuple[int, int] | None = None
    dot: tuple[int, int] | None = None
    required_removal: tuple[int, int] | None = None
    # Explicit raster and pick assertions where the differential may have no changes.
    sample: tuple[int, int, bool, bool] | None = None

    def permits_removal(self, point, tol):
        x, y = point
        linear = fitz.Matrix(*self.transform[:4], 0, 0)
        if self.butt is not None:
            lo, hi = self.butt
            if lo == hi:
                return tol == 0 or abs(fitz.Point(x - lo, y - 50) * linear) > tol
            if x < lo or x > hi:
                end = lo if x < lo else hi
                delta = fitz.Point(x - end, y - 50)
                return abs(delta * linear) > tol
        if self.dot is not None:
            delta = fitz.Point(x - self.dot[0], y - self.dot[1])
            return abs(delta) > self.width / 2 and abs(delta * linear) > tol
        return False


STROKES = [
    pytest.param(Stroke(0, butt=(40, 80), required_removal=(83, 50)), id="butt"),
    pytest.param(Stroke(1, sample=(83, 50, True, True)), id="round"),
    pytest.param(Stroke(2, sample=(83, 50, True, True)), id="square"),
    pytest.param(Stroke(0, "40 50 m 40 50 l", butt=(40, 40), required_removal=(40, 50)), id="zero-line-butt"),
    pytest.param(Stroke(1, "40 50 m 40 50 l", sample=(43, 50, True, True)), id="zero-line-round"),
    pytest.param(Stroke(2, "40 50 m 40 50 l", sample=(40, 50, False, True)), id="zero-line-square"),
    pytest.param(Stroke(0, "40 50 m h 40 85 m 55 85 l", sample=(40, 50, False, False)), id="zero-close-butt"),
    pytest.param(Stroke(1, "40 50 m h 40 85 m 55 85 l", sample=(43, 50, True, True)), id="zero-close-round"),
    pytest.param(Stroke(2, "40 50 m h 40 85 m 55 85 l", sample=(40, 50, False, False)), id="zero-close-square"),
    pytest.param(Stroke(1, "40 50 m h"), id="isolated-zero-close-round"),
    pytest.param(Stroke(0, setup="[10 10] 0 d", sample=(43, 50, True, True)), id="dash"),
    pytest.param(Stroke(0, setup=CLIP), id="clipped-line"),
    pytest.param(Stroke(0, CUBIC, setup=CLIP), id="clipped-cubic"),
    pytest.param(Stroke(0, CUBIC), id="cubic"),
    pytest.param(Stroke(0, setup="[] 0 d", butt=(40, 80), required_removal=(83, 50)), id="solid-dash-reset"),
    pytest.param(Stroke(0, "40 50 m 60 50 l 60 65 l"), id="joined-butt"),
    pytest.param(Stroke(0, transform=ANISOTROPIC, butt=(40, 80)), id="anisotropic-butt"),
    pytest.param(Stroke(2, transform=ROTATED), id="rotated-square"),
    pytest.param(Stroke(0, transform=SHEARED, butt=(40, 80)), id="sheared-butt"),
    pytest.param(Stroke(1, "40 50 m h 40 85 m 55 85 l", ANISOTROPIC, dot=(40, 50),
                        required_removal=(40, 58)), id="anisotropic-closed-dot"),
    pytest.param(Stroke(1, "40 50 m 40 50 l", ANISOTROPIC, dot=(40, 50),
                        required_removal=(40, 58)), id="anisotropic-zero-line-dot"),
    pytest.param(Stroke(0, width=0), id="hairline"),
]
PROBES = [(x, y) for x in (33, 37, 40, 43, 46, 50, 55, 60, 70, 77, 80, 83, 87)
          for y in (40, 43, 45, 47, 50, 53, 55, 57, 58, 60, 64, 67)]


def _install_stream(doc, page, body):
    xref = doc.get_new_xref()
    doc.update_object(xref, "<< >>")
    doc.update_stream(xref, body)
    doc.xref_set_key(page.xref, "Contents", f"{xref} 0 R")
    return xref


def _stroke_pdf(stroke):
    cm = " ".join(map(str, stroke.transform))
    # The editable white fill reveals every change of topmost row. Delete the last,
    # distant row through plan_delete so row IDs for the probes stay comparable.
    body = (f"1 g 0 0 {PAGE} {PAGE} re f q {cm} cm {stroke.setup} "
            f"{stroke.width} w {stroke.cap} J {stroke.construction} S Q "
            "190 190 2 2 re f").encode("ascii")
    with fitz.open() as doc:
        page = doc.new_page(width=PAGE, height=PAGE)
        xref = _install_stream(doc, page, body)
        frame = page.transformation_matrix
        pix = page.get_pixmap(matrix=fitz.Matrix(SCALE, SCALE), colorspace=fitz.csGRAY)
        streams = (doc.xref_stream(xref),)
    return streams, frame, pix


def _picked(mask):
    hits = np.flatnonzero(mask).tolist()
    assert len(hits) <= 1
    return hits[0] if hits else None


def _mask(index, point, tol):
    return select(index, (*point, *point), tol, "click")


def _serialized(index):
    # Mock only the filesystem sink. This is the exact NPY payload the child writes.
    sink = io.BytesIO()
    with sink, patch.object(transport, "open", create=True) as open_file:
        open_file.return_value.__enter__.return_value = sink
        transport.save_index(index, "index.npy")
        return sink.getvalue()


@pytest.mark.parametrize("fast", [False, True], ids=["G", "F"])
@pytest.mark.parametrize("stroke", STROKES)
def test_empty_table_picks_match_470b9e0a_and_d3_removes_only_blank_hits(stroke, fast):
    streams, frame, pix = _stroke_pdf(stroke)
    index = scan_page(streams, tuple(frame), accelerated=fast)
    assert index.scanner == ("F" if fast else "G")
    matrix = fitz.Matrix(*stroke.transform) * frame
    stroke_row = len(index.paths) - 2
    removed = set()
    failures = []
    for probe in PROBES:
        point = tuple(fitz.Point(*probe) * matrix)
        for tol in (0.0, 2.0):
            before = _legacy_pick(index, point, tol)
            after = _picked(_mask(index, point, tol))
            if after == before:
                continue
            if before != stroke_row or after != 0 or not stroke.permits_removal(probe, tol):
                failures.append((probe, tol, before, after))
            x, y = point
            assert pix.pixel(int(x * SCALE), int(y * SCALE))[0] == 255, (probe, before, after)
            if tol == 0:
                removed.add(probe)
    assert not failures, f"{len(failures)} picks changed outside D3: {failures[:5]}"
    if stroke.required_removal is not None:
        assert stroke.required_removal in removed
    if stroke.sample is not None:
        x, y, ink, picked = stroke.sample
        point = fitz.Point(x, y) * matrix
        pixel = pix.pixel(int(point.x * SCALE), int(point.y * SCALE))[0]
        assert pixel < 200 if ink else pixel == 255
        assert _picked(_mask(index, tuple(point), 0.0)) == (stroke_row if picked else 0)


@pytest.mark.parametrize("fast", [False, True], ids=["G", "F"])
@pytest.mark.parametrize("stroke", STROKES)
def test_pick_masks_match_child_transport_and_delete_derived_index(stroke, fast):
    streams, frame, _ = _stroke_pdf(stroke)
    direct = scan_page(streams, tuple(frame), accelerated=fast)
    payload = _serialized(direct)
    loaded = transport._read(io.BytesIO(payload), len(payload))
    assert loaded.stroke_pen.tobytes() == direct.stroke_pen.tobytes()
    deletion = np.arange(len(direct.paths)) == len(direct.paths) - 1
    derived = plan_delete(direct, deletion, streams).derived
    assert len(derived.paths) == len(direct.paths) - 1
    matrix = fitz.Matrix(*stroke.transform) * frame
    for probe in PROBES:
        point = tuple(fitz.Point(*probe) * matrix)
        for tol in (0.0, 2.0):
            direct_mask = _mask(direct, point, tol)
            assert not direct_mask[-1]
            assert np.array_equal(_mask(loaded, point, tol), direct_mask), (probe, tol)
            assert np.array_equal(_mask(derived, point, tol), direct_mask[:-1]), (probe, tol)


@pytest.mark.parametrize("schema", [None, 1, 3, 2.0])
def test_loader_rejects_missing_or_unsupported_vector_index_schema(schema):
    index = scan_page([b"40 50 m 80 50 l S"], IDENTITY)
    data = np.load(io.BytesIO(_serialized(index)), allow_pickle=False).tobytes()
    size = int.from_bytes(data[:8], "little")
    meta = json.loads(data[8 : 8 + size])
    if schema is None:
        meta.pop("schema", None)
    else:
        meta["schema"] = schema
    head = json.dumps(meta).encode()
    payload = len(head).to_bytes(8, "little") + head + data[8 + size :]
    sink = io.BytesIO()
    np.save(sink, np.frombuffer(payload, dtype=np.uint8), allow_pickle=False)
    with pytest.raises(ValueError, match="schema"):
        transport._read(io.BytesIO(sink.getvalue()), sink.tell())


@pytest.mark.parametrize("key", ["LC", "LJ", "OPM"])
@pytest.mark.parametrize("value", [-1, 3, 4294967297])
def test_extgstate_constrained_integers_use_the_full_pdf_integer(key, value):
    with fitz.open() as doc:
        page = doc.new_page()
        doc.xref_set_key(page.xref, "Resources", f"<< /ExtGState << /G1 << /LW 12 /{key} {value} >> >> >>")
        xref = _install_stream(doc, page, b"/G1 gs 40 50 m 80 50 l S")
        snapshot = resolve_extgstate(doc, page.xref)
        index = scan_page([doc.xref_stream(xref)], tuple(page.transformation_matrix), extgstate=snapshot)
        assert math.isnan(index.paths["line_width"][0])
        assert b"/G1" not in snapshot


@pytest.mark.parametrize("object_streams", [False, True], ids=["regular", "compressed"])
@pytest.mark.parametrize("layout", ["embedded", "indirect", "inherited"])
def test_raw_duplicate_decoded_extgstate_name_has_unknown_pen(layout, object_streams):
    with fitz.open() as doc:
        page = doc.new_page()
        raw_states = "<< /G1 << /LW 12 >> /AltX << /LW 20 >> /Good << /LW 8 >> >>"
        if layout == "indirect":
            states_xref = doc.get_new_xref()
            doc.update_object(states_xref, raw_states)
            raw_states = f"{states_xref} 0 R"
        holder = page.xref
        if layout == "inherited":
            holder = int(doc.xref_get_key(page.xref, "Parent")[1].split()[0])
            doc.xref_set_key(page.xref, "Resources", "null")
        doc.xref_set_key(holder, "Resources", f"<< /ExtGState {raw_states} >>")
        _install_stream(doc, page, b"/G1 gs 40 50 m 80 50 l S /Good gs 40 70 m 80 70 l S")
        source = doc.tobytes(use_objstms=int(object_streams))
    assert source.count(b"/AltX") == 1
    # Replace equal-length bytes after serialization so MuPDF cannot collapse the
    # duplicate while writing the test fixture or invalidate the xref offsets.
    with fitz.open(stream=source.replace(b"/AltX", b"/G#31"), filetype="pdf") as doc:
        assert not doc.is_repaired
        page = doc[0]
        snapshot = resolve_extgstate(doc, page.xref)
        index = scan_page([page.read_contents()], tuple(page.transformation_matrix), extgstate=snapshot)
        assert math.isnan(index.paths["line_width"][0])
        assert b"/G1" not in snapshot
        assert snapshot[b"/Good"] == (8, None)
        assert index.paths["line_width"][1] == 8
