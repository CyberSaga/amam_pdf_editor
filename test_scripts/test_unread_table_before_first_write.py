"""No edit may exist on a handle MuPDF can still repair (U1, F-A).

``open_pdf`` loads every object once so that a lazily damaged xref table is rebuilt BEFORE any edit exists
(OD-FS1-READALL), but not for a table above ``xref_compaction.MAX_READ_ALL_SLOTS`` or one that declares more slots than
the file can hold.  On such a file a pure READ of another page (render, thumbnail, search, a worker snapshot) met the
damaged object after an edit, MuPDF rebuilt the table from the file, and every in-memory edit was gone without a word:
``is_dirty`` even went back to False.  The rule now: the first write of a session reads the objects the open skipped.
"""
from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import fitz
import pytest

from model import xref_compaction
from model.pdf_model import PDFModel

EDIT = "MYEDIT"
VICTIM = 8  # page 3's content stream: only a read of page 3 (or of the whole document) loads it


def _pdf(path: Path, slots: int, *, declared: int = 0, damaged: bool = True, watermark: bool = False) -> Path:
    """Three pages, a classic table of ``slots`` entries, ``VICTIM``'s entry 3 bytes off.  ``declared``: a lone last
    slot far away, so the table claims more slots than the file has bytes for."""
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R 4 0 R 5 0 R] /Count 3 >>",
    ]
    objects += [
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 300 300] /Resources << /Font << /F1 9 0 R >> >> /Contents %d 0 R >>"
        % (6 + i)
        for i in range(3)
    ]
    for i in range(3):
        stream = b"BT /F1 14 Tf 40 200 Td (lazy-page-%d) Tj ET" % i
        objects.append(b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream")
    objects.append(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
    objects += [b"<</A 1>>"] * (slots - 1 - len(objects))
    out = bytearray(b"%PDF-1.7\n")
    offsets = []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += b"%d 0 obj\n%s\nendobj\n" % (number, body)
    if damaged:
        offsets[VICTIM - 1] += 3
    start = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    out += b"".join(b"%010d 00000 n \n" % offset for offset in offsets)
    size = len(objects) + 1
    if declared:
        out += b"%d 1\n0000000009 00000 f \n" % (declared - 1)
        size = declared
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (size, start)
    path.write_bytes(bytes(out))
    probe = fitz.open(str(path))
    try:
        assert probe.is_repaired is False, "fixture: the damage must not be noticed at open"
        assert probe.page_count == 3 and probe.xref_length() == size
    finally:
        probe.close()
    return path


def _textbox(model: PDFModel) -> None:
    """``PDFController.add_textbox``: the page snapshot, then the command."""
    from model.edit_commands import AddTextboxCommand

    model.command_manager.execute(
        AddTextboxCommand(
            model=model, page_num=1, visual_rect=fitz.Rect(40, 120, 260, 180), text=EDIT, font="helv", size=14.0,
            color=(0.0, 0.0, 0.0), before_page_snapshot_bytes=model._capture_page_snapshot_strict(0),
        )
    )


def _annotation(model: PDFModel) -> None:
    model.tools.annotation.add_rect(1, fitz.Rect(50, 50, 100, 100), stroke_color=(1, 0, 0, 1), fill_color=None)


def _has_textbox(model: PDFModel) -> bool:
    return EDIT in model.doc[0].get_text("text")


def _has_annotation(model: PDFModel) -> bool:
    return len(list(model.doc[0].annots())) > 0


WRITES: dict[str, tuple[Callable[[PDFModel], None], Callable[[PDFModel], bool]]] = {
    "command": (_textbox, _has_textbox),
    "tool": (_annotation, _has_annotation),
}
READS: dict[str, Callable[[PDFModel, Path], Any]] = {
    "get_page_pixmap": lambda m, _p: m.get_page_pixmap(3, scale=0.3),
    "get_thumbnail": lambda m, _p: m.get_thumbnail(3),
    "ensure_page_index_built": lambda m, _p: m.ensure_page_index_built(3),
    "search_text": lambda m, _p: m.tools.search.search_text("lazy"),
    "capture_worker_snapshot_bytes": lambda m, _p: m.capture_worker_snapshot_bytes(),
    "build_print_snapshot": lambda m, p: m.build_print_snapshot(p / "print.pdf"),
}


@pytest.fixture
def small_cap(monkeypatch: pytest.MonkeyPatch) -> int:
    """The production cap is 200,000 slots; a small one drives the same branch (one test uses the real cap)."""
    monkeypatch.setattr(xref_compaction, "MAX_READ_ALL_SLOTS", 50)
    return 60


def _open(path: Path) -> PDFModel:
    model = PDFModel()
    model.open_pdf(str(path))
    assert model.doc.is_repaired is False, "fixture: the open must not have met the damage"
    return model


@pytest.mark.parametrize("read", sorted(READS))
@pytest.mark.parametrize("write", sorted(WRITES))
def test_a_read_after_an_edit_keeps_the_edit(tmp_path: Path, small_cap: int, write: str, read: str) -> None:
    model = _open(_pdf(tmp_path / "big.pdf", small_cap))
    edit, survived = WRITES[write]
    try:
        edit(model)
        assert survived(model)
        READS[read](model, tmp_path)
        assert survived(model), f"{read} threw the edit away"
        assert "lazy-page-2" in model.doc[2].get_text("text"), "the damaged object reads after the repair"
    finally:
        model.close()


def test_the_edit_reaches_the_file_and_undo_still_works(tmp_path: Path, small_cap: int) -> None:
    path = _pdf(tmp_path / "big.pdf", small_cap)
    model = _open(path)
    try:
        _textbox(model)
        model.get_page_pixmap(3, scale=0.3)
        model.save_as(str(path))
        assert _has_textbox(model)
        model.command_manager.undo()
        assert not _has_textbox(model)
    finally:
        model.close()
    with fitz.open(str(path)) as saved:
        assert saved.is_repaired is False
        assert EDIT in saved[0].get_text("text")
        assert "lazy-page-2" in saved[2].get_text("text")


def test_a_lease_reads_the_rest_before_its_holder_writes(tmp_path: Path, small_cap: int) -> None:
    """The vector delete and the OCR write go through ``write_gate.begin``, not a gated entry."""
    model = _open(_pdf(tmp_path / "big.pdf", small_cap))
    try:
        with model.write_gate.begin("ocr_page", model.get_active_session_id()):
            assert model.doc.is_repaired is True, "the table must be settled before the lease holder writes"
    finally:
        model.close()


def test_the_watermark_ink_taken_back_at_open_counts_as_a_write(
    tmp_path: Path, small_cap: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``on_session_open`` strips the ink an earlier save baked: the one write that happens inside the open."""
    from model.tools import watermark_tool

    path = _pdf(tmp_path / "big.pdf", small_cap)
    seen: list[bool] = []
    monkeypatch.setattr(
        watermark_tool.WatermarkTool, "_load_watermarks_from_doc",
        lambda _self, _doc: [{"id": "w", "pages": [1], "text": "U1"}],
    )
    monkeypatch.setattr(
        watermark_tool, "strip_marked_watermarks", lambda doc, _marks: seen.append(bool(doc.is_repaired)),
    )
    model = PDFModel()
    try:
        model.open_pdf(str(path))
        assert seen == [True], "the ink was taken back on a table MuPDF could still rebuild from the file"
    finally:
        model.close()


def test_a_session_that_only_reads_never_pays_for_the_walk(tmp_path: Path, small_cap: int, monkeypatch) -> None:
    calls: list[int] = []
    original = xref_compaction.read_objects_in_use
    monkeypatch.setattr(xref_compaction, "read_objects_in_use", lambda *a: calls.append(1) or original(*a))
    model = _open(_pdf(tmp_path / "big.pdf", small_cap, damaged=False))
    try:
        model.get_page_pixmap(1, scale=0.3)
        model.ensure_page_index_built(2)
        model.capture_worker_snapshot_bytes()
        assert calls == []
        _annotation(model)
        _textbox(model)
        assert calls == [1], "one walk per session, at its first write"
        assert model.doc.is_repaired is False
    finally:
        model.close()


def test_a_table_the_open_already_read_is_not_read_again(tmp_path: Path, monkeypatch) -> None:
    calls: list[int] = []
    monkeypatch.setattr(xref_compaction, "read_objects_in_use", lambda *_a: calls.append(1))
    model = _open(_pdf(tmp_path / "small.pdf", 60, damaged=False))
    try:
        _annotation(model)
        assert calls == []
    finally:
        model.close()


def test_the_real_cap_and_a_table_larger_than_its_file(tmp_path: Path) -> None:
    """The shipping constants: 200,100 real slots, and 8,000,000 declared slots in a file of a few kilobytes."""
    slots = xref_compaction.MAX_READ_ALL_SLOTS + 100
    for path in (_pdf(tmp_path / "real.pdf", slots), _pdf(tmp_path / "unbacked.pdf", 60, declared=8_000_000)):
        model = PDFModel()
        try:
            model.open_pdf(str(path))
            assert model.doc.is_repaired is False
            _annotation(model)
            model.get_page_pixmap(3, scale=0.3)
            assert _has_annotation(model), path.name
        finally:
            model.close()


# ---- the vector delete: its first step on a large table must not hold the window (acceptance row "no freeze over 1 s")


def _vector_ready(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, damaged: bool = False):
    """A model with a planned vector delete on page 1 of a file the open did not read whole."""
    from model.vector_paths import commit_state as cs
    from model.vector_paths.scan import scan_page
    from test_scripts.test_vector_owner_draft import _plan

    square = b"150 160 40 40 re f 20 370 m 120 370 l S"
    path = _pdf(tmp_path / "vector.pdf", 60, damaged=False)
    data = path.read_bytes()
    old = b"BT /F1 14 Tf 40 200 Td (lazy-page-0) Tj ET"
    assert data.count(old) == 1 and len(old) >= len(square)
    data = data.replace(old, square.ljust(len(old))).replace(b"/MediaBox [0 0 300 300]", b"/MediaBox [0 0 400 400]")
    if damaged:
        at = data.index(b"%010d 00000 n " % data.index(b"%d 0 obj" % VICTIM))
        data = data[:at] + b"%010d" % (data.index(b"%d 0 obj" % VICTIM) + 3) + data[at + 10:]
    path.write_bytes(data)
    monkeypatch.setattr(cs, "PACE_MS", 0.0)
    monkeypatch.setattr(xref_compaction, "WALK_STEP", 1, raising=False)
    model = _open(path)
    streams, frame, _capture = model.vector_page_source(1)
    model.install_vector_index(1, scan_page(list(streams), frame))
    session = model._active_session()
    assert session.unread_objects is True, "fixture: the open skipped the walk"
    return model, session, *_plan(model)


def _inside(name: str) -> bool:
    import sys

    frame = sys._getframe(1)
    while frame is not None:
        if frame.f_code.co_name == name:
            return True
        frame = frame.f_back
    return False


def _squares(model: PDFModel) -> bool:
    return b"re f" in b"".join(model.doc.xref_stream(x) for x in model.doc[0].get_contents())


def test_a_vector_delete_lets_the_window_repaint_while_it_reads_the_rest(tmp_path: Path, small_cap: int, monkeypatch) -> None:
    from model import doc_bytes

    model, session, token, plan = _vector_ready(tmp_path, monkeypatch)
    events: list[str] = []
    real = doc_bytes.serialize_in_memory
    monkeypatch.setattr(doc_bytes, "serialize_in_memory", lambda *a, **k: (events.append("write"), real(*a, **k))[1])
    try:
        cmd = model.record_vector_delete(
            plan, token, on_yield=lambda _d, _t: events.append("walk" if _inside("read_objects_in_use") else "yield"),
        )
        assert cmd is not None and not _squares(model)
        assert events.count("walk") >= 50, "the walk ran in one piece"
        assert events.index("walk") < events.index("write")
        assert session.unread_objects is False
    finally:
        model.close()


@pytest.mark.parametrize("read_meanwhile", [False, True], ids=["walk-meets-it", "a-paint-meets-it"])
def test_a_vector_delete_survives_a_damaged_table(tmp_path: Path, small_cap: int, monkeypatch, read_meanwhile: bool) -> None:
    """F-A for the delete: the repair happens before the draft is made, also when a paint in a pump sets it off.  The
    click was made on the table before it, so that one delete is refused as stale; the next one goes through."""
    from model.object_op_refusal import ObjectOpRefusal
    from model.vector_paths.scan import scan_page
    from test_scripts.test_vector_owner_draft import _plan

    model, _session, token, plan = _vector_ready(tmp_path, monkeypatch, damaged=True)
    painted: list[int] = []

    def on_yield(_done: int, _total: int) -> None:
        if read_meanwhile and not painted:
            painted.append(1)
            model.get_page_pixmap(3, scale=0.3)

    try:
        assert model.record_vector_delete(plan, token, on_yield=on_yield) is None
        assert model.last_object_op_refusal.reason == ObjectOpRefusal.VECTOR_SELECTION_STALE
        assert _squares(model) and model.doc.is_repaired is True
        streams, frame, _capture = model.vector_page_source(1)
        model.install_vector_index(1, scan_page(list(streams), frame))
        token, plan = _plan(model)
        assert model.record_vector_delete(plan, token, on_yield=on_yield) is not None, model.last_object_op_refusal
        assert not _squares(model)
        model.get_page_pixmap(3, scale=0.3)
        assert not _squares(model), "the read threw the delete away"
        assert "lazy-page-2" in model.doc[2].get_text("text")
        model.save_as(str(tmp_path / "out.pdf"))
    finally:
        model.close()
    with fitz.open(str(tmp_path / "out.pdf")) as saved:
        assert saved.is_repaired is False and "lazy-page-2" in saved[2].get_text("text")


def test_a_delete_refused_during_the_walk_leaves_the_rest_to_the_next_write(tmp_path: Path, small_cap: int, monkeypatch) -> None:
    model, session, token, plan = _vector_ready(tmp_path, monkeypatch)

    def on_yield(_done: int, _total: int) -> None:
        if _inside("read_objects_in_use"):
            raise RuntimeError("a paint handler failed")

    try:
        assert model.record_vector_delete(plan, token, on_yield=on_yield) is None
        assert _squares(model) and session.unread_objects is True and not model.write_gate.active
        _annotation(model)
        assert session.unread_objects is False
    finally:
        model.close()


@pytest.mark.parametrize("onto_itself", [False, True], ids=["new-file", "same-file"])
def test_a_save_without_an_edit_does_not_pay_for_the_walk(tmp_path: Path, small_cap: int, monkeypatch, onto_itself: bool) -> None:
    """A write to a new file: there is no edit a repair could drop, and it loads every object itself; the next edit still
    pays.  Back onto the open file it pays first: MuPDF cannot append once it has rebuilt the table, and the full save
    that followed the failed append could not replace the file (``PermissionError``)."""
    calls: list[int] = []
    original = xref_compaction.read_objects_in_use
    monkeypatch.setattr(xref_compaction, "read_objects_in_use", lambda *a: calls.append(1) or original(*a))
    path = _pdf(tmp_path / "big.pdf", small_cap)
    target = path if onto_itself else tmp_path / "copy.pdf"
    model = _open(path)
    try:
        model.save_as(str(target))
        assert calls == ([1] if onto_itself else [])
        _textbox(model)
        assert calls == [1]
        model.get_page_pixmap(3, scale=0.3)
        assert _has_textbox(model)
        model.save_as(str(target))
    finally:
        model.close()
    with fitz.open(str(target)) as saved:
        assert saved.is_repaired is False
        assert EDIT in saved[0].get_text("text") and "lazy-page-2" in saved[2].get_text("text")
