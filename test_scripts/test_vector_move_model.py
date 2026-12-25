"""Lane A5, CAD M2 Move, model half: the published move, its undo, redo, save and reopen, in every page frame.
Positions are read back by MuPDF (``get_drawings``), never from the planner's own index."""

from __future__ import annotations

import sys
from pathlib import Path

import fitz
import numpy as np
import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from model.object_requests import VectorSelectionQuery  # noqa: E402
from model.pdf_model import PDFModel  # noqa: E402
from model.vector_paths.scan import scan_page  # noqa: E402

LINE = b"0 0 0 RG 1 w 20 370 m 120 370 l S\n"
OWN_CM = b"q 1 0 0 1 10 20 cm 1 0 0 rg 140 140 40 40 re f Q\n"  # D8a: the block's own cm is rewritten
SCALED = b"q 2 0 0 2 0 0 cm 0 0 1 rg 75 80 20 20 re f Q\n"  # D8a under a scale: the delta stays in page points
SQUARE = {"line": LINE + b"1 0 0 rg 150 160 40 40 re f", "own_cm": LINE + OWN_CM, "scaled": LINE + SCALED}


def _open(tmp_path: Path, body: bytes, rotation: int = 0, crop=None, unit: float | None = None, resources=None) -> PDFModel:
    doc = fitz.open()
    page = doc.new_page(width=300, height=400)
    page.insert_text((5, 5), " ")
    doc.update_stream(page.get_contents()[0], body)
    if resources:
        doc.xref_set_key(page.xref, "Resources", resources)
    if crop:
        page.set_cropbox(fitz.Rect(*crop))
    if rotation:
        page.set_rotation(rotation)
    if unit:
        doc.xref_set_key(page.xref, "UserUnit", str(unit))
    path = tmp_path / "m.pdf"
    doc.save(path)
    doc.close()
    model = PDFModel()
    model.open_pdf(str(path))
    _index(model)
    return model


def _index(model: PDFModel) -> None:
    streams, frame, capture = model.vector_page_source(1)
    model.install_vector_index(1, scan_page(list(streams), frame, extgstate=capture.table))


def _drawn(doc: fitz.Document) -> list[tuple[float, ...]]:
    """The visual rectangle of every drawing, in paint order.  The turn is done here: ``page.rotation_matrix`` leaves
    /UserUnit out (measured against the pixels), and ``page.rect`` does not."""
    page = doc[0]
    w, h = page.rect.width, page.rect.height
    turn = {0: (1, 0, 0, 1, 0, 0), 90: (0, 1, -1, 0, w, 0), 180: (-1, 0, 0, -1, w, h), 270: (0, -1, 1, 0, 0, h)}
    return [tuple(fitz.Rect(d["rect"]) * fitz.Matrix(*turn[page.rotation])) for d in page.get_drawings()]


def _pick(model: PDFModel, rect) -> object:
    x, y = (rect[0] + rect[2]) / 2, (rect[1] + rect[3]) / 2
    info = model.vector_select(VectorSelectionQuery(1, (x, y, x, y), 1.0, "click", "replace"))
    assert info is not None and info.count == 1
    return info


def _move(model: PDFModel, token: int, dx: float, dy: float):
    plan = model.plan_vector_move(token, dx, dy)
    assert plan is not None
    command = model.record_vector_delete(plan, token)
    assert command is not None, model.last_object_op_refusal
    return plan, command


def _shifted(rect, dx, dy) -> tuple[float, ...]:
    return (rect[0] + dx, rect[1] + dy, rect[2] + dx, rect[3] + dy)


def _stream(model: PDFModel) -> bytes:
    return b"".join(model.doc.xref_stream(x) for x in model.doc[0].get_contents())


@pytest.mark.parametrize("frame", [
    {}, {"rotation": 90}, {"rotation": 180}, {"rotation": 270}, {"crop": (10, 20, 280, 390)},
    {"rotation": 90, "crop": (10, 20, 280, 390)}, {"unit": 2.0}, {"unit": 2.0, "rotation": 90},
    {"unit": 2.0, "rotation": 180}, {"unit": 2.0, "rotation": 270},
], ids=str)
@pytest.mark.parametrize("shape", SQUARE)
def test_a_move_shifts_only_the_picked_path_by_the_visual_delta(tmp_path, shape, frame) -> None:
    model = _open(tmp_path, SQUARE[shape], **frame)
    line, square = _drawn(model.doc)
    before = _stream(model)
    info = _pick(model, square)
    assert info.supports_move
    _move(model, info.token, 12.5, 7.25)
    moved_line, moved = _drawn(model.doc)
    assert moved_line == pytest.approx(line, abs=1e-3)
    assert moved == pytest.approx(_shifted(square, 12.5, 7.25), abs=1e-3)
    model.command_manager.undo()
    assert _stream(model) == before
    model.command_manager.redo()
    assert _drawn(model.doc)[1] == pytest.approx(_shifted(square, 12.5, 7.25), abs=1e-3)
    out = tmp_path / "saved.pdf"
    model.save_as(str(out))
    with fitz.open(out) as saved:
        assert _drawn(saved)[1] == pytest.approx(_shifted(square, 12.5, 7.25), abs=1e-3)
        assert saved.is_repaired is False


def test_a_move_is_its_own_history_entry_and_moving_again_reuses_the_same_cm(tmp_path) -> None:
    model = _open(tmp_path, SQUARE["line"])
    square = _drawn(model.doc)[1]
    info = _pick(model, square)
    mask = model.vector_selection_mask()
    plan, command = _move(model, info.token, 10, 0)
    assert (command.description, model.command_manager.undo_count) == ("移動向量物件", 1)
    assert model.reselect_moved_vectors(1, mask, plan.derived)
    again = model.vector_selection_presentation()
    assert again.count == 1 and again.visual_bbox == pytest.approx(_shifted(square, 10, 0), abs=1.0)
    _move(model, again.token, 0, 10)
    assert _drawn(model.doc)[1] == pytest.approx(_shifted(square, 10, 10), abs=1e-3)
    assert _stream(model).count(b"cm") == 1
    model.command_manager.undo()
    assert _drawn(model.doc)[1] == pytest.approx(_shifted(square, 10, 0), abs=1e-3)


def test_a_mixed_selection_moves_its_movable_part_only(tmp_path) -> None:
    body = LINE + b"q 0 0 100 400 re W n 20 300 m 120 300 l S Q"  # the clip cuts the second line
    model = _open(tmp_path, body)
    line, clipped = _drawn(model.doc)
    info = model.vector_select(VectorSelectionQuery(1, (0, 0, 0, 0), 0.0, "all", "replace"))
    assert (info.count, info.movable_count) == (2, 1)
    _move(model, info.token, 5, 5)
    after = _drawn(model.doc)
    assert after[0] == pytest.approx(_shifted(line, 5, 5), abs=1e-3)
    assert after[1] == pytest.approx(clipped, abs=1e-3)


@pytest.mark.parametrize("name, body, resources", [
    ("soft mask", b"/G gs 150 160 40 40 re f",
     "<</ExtGState<</G<</SMask<</S/Alpha/G 4 0 R>>>>>>>>"),
    ("pattern", b"/Pattern cs /P scn 150 160 40 40 re f",
     "<</Pattern<</P<</PatternType 2/Shading<</ShadingType 2/ColorSpace/DeviceGray/Coords[0 0 9 9]"
     "/Function<</FunctionType 2/Domain[0 1]/C0[0]/C1[1]/N 1>>>>>>>>>>"),
    ("clip", b"q 0 0 170 400 re W n 150 160 40 40 re f Q", None),
])
def test_paint_that_belongs_to_the_page_cannot_be_moved(tmp_path, name, body, resources) -> None:
    model = _open(tmp_path, body, resources=resources)
    before = _stream(model)
    info = model.vector_select(VectorSelectionQuery(1, (0, 0, 0, 0), 0.0, "all", "replace"))
    assert info.count == 1 and not info.supports_move
    with pytest.raises(ValueError):
        model.plan_vector_move(info.token, 5, 5)
    assert _stream(model) == before and model.command_manager.undo_count == 0


def test_a_constant_alpha_does_not_pin_a_path(tmp_path) -> None:
    model = _open(tmp_path, b"/G gs 150 160 40 40 re f", resources="<</ExtGState<</G<</ca .5/CA .5>>>>>>")
    square = _drawn(model.doc)[0]
    _move(model, _pick(model, square).token, 9, 9)
    assert _drawn(model.doc)[0] == pytest.approx(_shifted(square, 9, 9), abs=1e-3)


def test_a_move_off_the_page_is_refused_and_a_zero_move_writes_nothing(tmp_path) -> None:
    model = _open(tmp_path, SQUARE["line"])
    info = _pick(model, _drawn(model.doc)[1])
    with pytest.raises(ValueError):
        model.plan_vector_move(info.token, 1000, 0)
    assert model.plan_vector_move(info.token, 0, 0) is None
    assert model.plan_vector_move(info.token + 1, 5, 5) is None  # not the live selection


def test_a_plan_made_before_another_edit_is_refused(tmp_path) -> None:
    model = _open(tmp_path, SQUARE["line"])
    info = _pick(model, _drawn(model.doc)[1])
    old = model.plan_vector_move(info.token, 5, 5)
    _move(model, info.token, 10, 0)
    now = _stream(model)
    assert model.record_vector_delete(old, info.token) is None
    assert _stream(model) == now and model.command_manager.undo_count == 1


def test_pixels_outside_the_move_do_not_change(tmp_path) -> None:
    model = _open(tmp_path, SQUARE["line"])
    square = fitz.Rect(_drawn(model.doc)[1])

    def pixels() -> np.ndarray:
        pix = model.doc[0].get_pixmap(alpha=False)
        return np.frombuffer(pix.samples, np.uint8).reshape(pix.height, pix.width, 3)

    before = pixels()
    _move(model, _pick(model, tuple(square)).token, 60, -50)
    changed = np.argwhere((before != pixels()).any(axis=2))
    old, new = square + (-1, -1, 1, 1), square + (59, -51, 61, -49)
    assert len(changed)
    assert all(old.contains(fitz.Point(x, y)) or new.contains(fitz.Point(x, y)) for y, x in changed.tolist())


@pytest.mark.parametrize("frame", [{}, {"rotation": 90}, {"unit": 2.0, "rotation": 270}, {"crop": (10, 20, 280, 390)}], ids=str)
def test_a_path_inside_its_clip_moves_and_stops_at_the_clip(tmp_path, frame) -> None:
    model = _open(tmp_path, b"q 100 100 150 200 re W n 1 0 0 rg 150 160 40 40 re f Q", **frame)
    before, square = _stream(model), _drawn(model.doc)[0]
    info = _pick(model, square)
    assert info.supports_move
    with pytest.raises(ValueError, match="clip"):
        model.plan_vector_move(info.token, 110, 0) if not frame.get("unit") else model.plan_vector_move(info.token, 210, 0)
    _move(model, info.token, 12.5, 7.25)
    assert _drawn(model.doc)[0] == pytest.approx(_shifted(square, 12.5, 7.25), abs=1e-3)
    model.command_manager.undo()
    assert _stream(model) == before


@pytest.mark.parametrize("rotation", [90, 180, 270])
def test_a_click_on_bare_paper_of_a_scaled_turned_page_picks_nothing(tmp_path, rotation) -> None:
    """The ink gate reads the page where the click is: it was read where the page without /UserUnit would be."""
    model = _open(tmp_path, SQUARE["line"], unit=2.0, rotation=rotation)
    x0, y0, x1, y1 = _drawn(model.doc)[1]
    for x, y in ((x0 - 9, y0 - 9), (x1 + 9, y1 + 9), (x0 / 2, y0 / 2)):
        assert model.vector_select(VectorSelectionQuery(1, (x, y, x, y), 1.0, "click", "replace")).count == 0
