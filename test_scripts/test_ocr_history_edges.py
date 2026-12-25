"""A4, the corners of ``model/ocr_history.py``: redaction, refusals and faults, page structure, vector steps, the text
index, dirty state, other tabs and windows, encrypted and shared pages.  Real PDFs and the real model."""

from __future__ import annotations

import dataclasses
import sys
from pathlib import Path

import fitz
import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from controller.session_transfer import SessionTransferPayload  # noqa: E402
from model import ocr_history, ocr_layer  # noqa: E402
from model.edit_commands import EditTextResult, SnapshotCommand  # noqa: E402
from model.geometry import unrotated_to_visual_point  # noqa: E402
from model.object_requests import DeleteObjectRequest  # noqa: E402
from model.pdf_model import PDFModel  # noqa: E402
from model.pdf_optimizer import PdfOptimizeOptions  # noqa: E402
from model.text_block import OCR_BLOCK_BASE, extract_page_entry, is_ocr_block  # noqa: E402
from model.text_commit.dto import TextCommitSettings  # noqa: E402
from model.text_commit.inspect import page_fingerprint  # noqa: E402
from model.text_commit.cid_fonts import parse_pdf_value  # noqa: E402
from model.write_gate import WriteGateBusy  # noqa: E402
from scripts import pytest_write_guard  # noqa: E402
from test_scripts.test_ocr_history import (  # noqa: E402
    BODY,
    TIERS,
    add_textbox,
    assert_ocr,
    edit,
    hits,
    native_bytes,
    ocr,
    snapshot_edit,
    two_pages,
)
from test_scripts.test_vector_history_candidate import _delete, _open  # noqa: E402
from utils.pdf_object_source import xref_object_exact  # noqa: E402

OVER_NATIVE = 130.0  # an OCR line drawn over the native "iii" (baseline y = 142 from the top)


def new_model() -> PDFModel:
    return PDFModel(text_commit_settings=TextCommitSettings(engine="tiered", max_tier=1))


@pytest.fixture
def model(tmp_path):
    m = new_model()
    m.open_pdf(two_pages(tmp_path))
    yield m
    m.close()


@pytest.fixture(autouse=True)
def layer_writes_are_gated(monkeypatch):
    """The write guard (``scripts/pytest_write_guard.py``) sees fitz mutators; a layer is also taken off and put on by
    writing the page's two keys through MuPDF directly.  Every such write to a live handle needs the write gate too."""
    ungated: list[str] = []

    def watched(name):
        real = getattr(ocr_layer, name)

        def call(doc, *args, **kwargs):
            gate = pytest_write_guard._live_gate(doc, "Document")
            if gate is not None and not pytest_write_guard._inside_a_write_context(gate):
                ungated.append(name)
            return real(doc, *args, **kwargs)

        monkeypatch.setattr(ocr_layer, name, call)

    watched("attach")
    watched("detach")
    watched("settle")
    watched("forget_strings")
    yield
    assert not ungated, f"layer writes outside the write gate: {ungated}"


def dirty(model: PDFModel) -> bool:
    return model.session_has_unsaved_changes(model.get_active_session_id())


def recorded(model: PDFModel, name: str, pages: list[int], operation) -> SnapshotCommand:
    """``operation()`` recorded the way the controller records a whole-document step."""
    before = model._capture_doc_snapshot()
    assert operation() is not False
    cmd = SnapshotCommand(
        model=model,
        command_type=name,
        affected_pages=pages,
        before_bytes=before,
        after_bytes=model._capture_doc_snapshot(),
        description=name,
    )
    model.command_manager.record(cmd)
    return cmd


def rebuild(model: PDFModel, new_text: str, page: int = 1, probe: str = "iii") -> EditTextResult:
    """The consented rebuild (redact + insert): text no tier can write with the page's own font."""
    model.ensure_page_index_built(page)
    run = next(r for r in model.block_manager.get_runs(page - 1) if probe in (r.text or ""))
    return model.edit_text(
        page,
        fitz.Rect(run.bbox),
        new_text,
        font=run.font,
        size=float(run.size),
        color=tuple(run.color),
        original_text=run.text,
        target_span_id=run.span_id,
        target_mode="run",
        allow_rebuild=True,
        confirm_fallback=lambda _chain: True,
    )


# ------------------------------------------------------------------ redaction


def test_text_a_rebuild_redacted_never_comes_back(model):
    history = model.command_manager
    ocr(model, 1, "SecretScan", OVER_NATIVE)
    cmd = recorded(model, "rebuild", [1], lambda: rebuild(model, "中文") is EditTextResult.SUCCESS)
    assert cmd.ocr_revocations
    assert hits(model, 1, "SecretScan") == 0
    assert history.undo() is True
    assert hits(model, 1, "iii") == 1 and hits(model, 1, "SecretScan") == 0
    ocr(model, 1, "SecretAgain", OVER_NATIVE)  # recognised again from the picture that is back
    assert history.redo() is True
    assert hits(model, 1, "SecretAgain") == 0
    assert model.secure_save_required is True


def test_a_redaction_takes_only_the_ocr_it_covers(model):
    ocr_spans = [("Covered", OVER_NATIVE), ("Elsewhere", 500.0)]
    from test_scripts.test_ocr_history import span

    model.submit_ocr_page(1, [span(text, y) for text, y in ocr_spans])
    recorded(model, "rebuild", [1], lambda: rebuild(model, "中文") is EditTextResult.SUCCESS)
    assert (hits(model, 1, "Covered"), hits(model, 1, "Elsewhere")) == (0, 1)


@pytest.mark.parametrize("saved", [False, True], ids=["unsaved", "saved"])
def test_a_rebuild_keeps_the_ocr_over_a_neighbour_it_writes_again(tmp_path, saved):
    """The rebuild erases every run that overlaps the edited one and writes the others anew: their text is still on the
    page, so the OCR over them is no redacted text.  What lies on the edited run goes for good."""
    from utils.ocr_types import OcrSpan

    with fitz.open() as doc:
        page = doc.new_page(width=420, height=300)
        page.insert_text((50, 100), "iii", fontsize=12)
        page.insert_text((45, 110), "neighbour-that-runs-on", fontsize=12)
        doc.save(tmp_path / "neighbour.pdf")
    m = new_model()
    try:
        m.open_pdf(str(tmp_path / "neighbour.pdf"))
        lines = [("OverEdited", (50, 91, 58, 99)), ("OverNeighbour", (100, 101, 160, 111)), ("Elsewhere", (50, 200, 120, 210))]
        m.submit_ocr_page(1, [OcrSpan(bbox=box, text=text, confidence=0.99) for text, box in lines])
        if saved:
            m.save_as(str(tmp_path / "neighbour.pdf"))

        def found() -> list[int]:
            return [hits(m, 1, text) for text, _box in lines]

        assert found() == [1, 1, 1]
        recorded(m, "rebuild", [1], lambda: rebuild(m, "中文") is EditTextResult.SUCCESS)
        assert hits(m, 1, "neighbour-that-runs-on") == 1
        assert found() == [0, 1, 1]
        assert m.command_manager.undo() is True
        assert found() == [0, 1, 1]
        assert m.command_manager.redo() is True
        assert found() == [0, 1, 1]
    finally:
        m.close()


def test_a_plain_tier_edit_keeps_the_ocr_line_over_it(model):
    ocr(model, 1, "OverLine", OVER_NATIVE)
    edit(model, TIERS["tier0"][0])
    assert hits(model, 1, "OverLine") == 1


def test_a_redaction_that_is_rolled_back_gives_the_ocr_text_back(model, monkeypatch):
    ocr(model, 1, "SecretScan", OVER_NATIVE)
    before = native_bytes(model, 1)
    import model.pdf_text_edit as pte

    real = pte._redact_owned_glyphs
    monkeypatch.setattr(
        pte, "_redact_owned_glyphs", lambda *a, **k: real(*a, **k)._replace(lost_foreign=["neighbour"])
    )
    with pytest.raises(Exception):  # noqa: B017 - any refusal type; the state below is the claim
        rebuild(model, "中文")
    assert native_bytes(model, 1) == before
    assert_ocr(model, {1: "SecretScan"})
    assert ocr_history._store(model).pending == []


def test_a_document_rollback_gives_unrecorded_redactions_back(model):
    """The cross-page move: the source is deleted, then the destination fails and the whole document is put back."""
    ocr(model, 1, "SecretScan", OVER_NATIVE)
    before = model._capture_doc_snapshot()
    assert rebuild(model, "中文") is EditTextResult.SUCCESS
    assert hits(model, 1, "SecretScan") == 0
    model.replace_active_document_from_snapshot(before, [1, 2])
    assert hits(model, 1, "iii") == 1
    assert_ocr(model, {1: "SecretScan"})


def test_redacted_ocr_is_not_in_the_saved_file(model, tmp_path):
    ocr(model, 1, "SecretScan", OVER_NATIVE)
    path = model.get_session_meta(model.get_active_session_id())["path"]
    model.save_as(path)
    recorded(model, "rebuild", [1], lambda: rebuild(model, "中文") is EditTextResult.SUCCESS)
    model.save_as(path)
    with fitz.open(path) as saved:
        blob = b"".join(
            (saved.xref_stream(x) or b"") if saved.xref_is_stream(x) else saved.xref_object(x).encode()
            for x in range(1, saved.xref_length())
        )
    assert b"SecretScan" not in blob and b"SecretScan".hex().encode() not in blob


def test_deleting_a_table_takes_the_ocr_inside_it(tmp_path):
    from test_scripts.test_table_objects import _make_pdf

    m = new_model()
    try:
        m.open_pdf(str(_make_pdf(tmp_path / "t.pdf")))
        ocr(m, 1, "InsideTable", 236.0)
        info = m.get_object_info_at_point(1, fitz.Point(170, 245))
        assert info is not None and info.object_kind == "table"
        request = DeleteObjectRequest(object_id=info.object_id, object_kind="table", page_num=1)
        recorded(m, "delete", [1], lambda: m.delete_object(request))
        assert hits(m, 1, "R0C0") == 0 and hits(m, 1, "InsideTable") == 0
        assert m.command_manager.undo() is True
        assert hits(m, 1, "R0C0") == 1 and hits(m, 1, "InsideTable") == 0
    finally:
        m.close()


# ------------------------------------------------------------------ refusals and faults: nothing half-done


@pytest.mark.parametrize("kind", ["snapshot", "textbox", *TIERS])
@pytest.mark.parametrize("direction", ["undo", "redo"])
def test_a_step_whose_ocr_cannot_go_back_changes_nothing(model, monkeypatch, kind, direction):
    history = model.command_manager
    if kind == "snapshot":
        snapshot_edit(model)
    elif kind == "textbox":
        add_textbox(model, "AddedBox")
    else:
        edit(model, TIERS[kind][0])
    if direction == "redo":
        assert history.undo() is True
    ocr(model, 1, "KeptScan")
    counts = (history.undo_count, history.redo_count)
    before, text, annots = native_bytes(model, 1), model.doc[0].get_text(), len(list(model.doc[0].annots()))
    real, failed = ocr_layer.attach, []

    def attach(doc, page_xref, layer, *, reuse=None):
        if not failed:
            failed.append(1)
            raise RuntimeError("no room")
        return real(doc, page_xref, layer, reuse=reuse)

    monkeypatch.setattr(ocr_layer, "attach", attach)
    with pytest.raises(RuntimeError, match="no room"):
        getattr(history, direction)()
    assert failed
    assert (history.undo_count, history.redo_count) == counts
    assert native_bytes(model, 1) == before and model.doc[0].get_text() == text
    assert len(list(model.doc[0].annots())) == annots
    assert not model.session_damaged
    assert getattr(history, direction)() is True  # and the step still works afterwards
    assert_ocr(model, {1: "KeptScan"})


def test_a_document_step_that_fails_on_the_second_page_changes_neither(model, monkeypatch):
    history = model.command_manager
    snapshot_edit(model)
    ocr(model, 1, "FirstScan")
    ocr(model, 2, "SecondScan")
    handle, before = model.doc, model.doc.tobytes(no_new_id=True)
    counts, edits = (history.undo_count, history.redo_count), model.edit_count
    real, seen = ocr_layer.attach, []

    def attach(doc, page_xref, layer, *, reuse=None):
        seen.append(page_xref)
        if len(seen) == 2:
            raise RuntimeError("second page")
        return real(doc, page_xref, layer, reuse=reuse)

    monkeypatch.setattr(ocr_layer, "attach", attach)
    with pytest.raises(RuntimeError, match="second page"):
        history.undo()
    assert model.doc is handle and handle.tobytes(no_new_id=True) == before
    assert (history.undo_count, history.redo_count) == counts and model.edit_count == edits
    assert history.undo() is True
    assert not list(model.doc[0].annots())
    assert_ocr(model, {1: "FirstScan", 2: "SecondScan"})


@pytest.mark.parametrize("what", ["font", "stream"])
@pytest.mark.parametrize("tier", list(TIERS))
def test_a_page_somebody_else_changed_still_refuses_the_undo(model, tier, what):
    """Taking the OCR layer off must not hide a real change: the Tier 0 / Tier 1 fingerprint keeps its meaning."""
    edit(model, TIERS[tier][0])
    ocr(model, 1, "FirstScan")
    font = next(f[0] for f in model.doc.get_page_fonts(0) if f[4] == "F1")
    if what == "font":
        model.doc.update_object(font, "<< /Type /Font /Subtype /Type1 /BaseFont /Courier /Encoding /WinAnsiEncoding >>")
    else:
        own = next(x for x in model.doc[0].get_contents() if "/AMAMOCR" not in model.doc.xref_object(x))
        model.doc.update_stream(own, model.doc.xref_stream(own) + b" 0 0 5 5 re f")
    changed = native_bytes(model, 1)
    counts = (model.command_manager.undo_count, model.command_manager.redo_count)
    assert model.command_manager.undo() is False
    assert native_bytes(model, 1) == changed
    assert (model.command_manager.undo_count, model.command_manager.redo_count) == counts
    assert_ocr(model, {1: "FirstScan"})


def test_a_failed_accept_leaves_the_old_layer(model, monkeypatch):
    ocr(model, 1, "OldScan")
    count = model.edit_count
    monkeypatch.setattr(
        model.block_manager, "rebuild_page", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("index"))
    )
    from test_scripts.test_ocr_history import span

    model.submit_ocr_page(1, [span("NewScan")])
    assert_ocr(model, {1: "OldScan"}, gone=("NewScan",))
    assert model.edit_count == count
    monkeypatch.undo()
    model.drain_pending_ocr()
    assert_ocr(model, {1: "NewScan"}, gone=("OldScan",))


def test_ocr_that_arrives_inside_an_edit_waits_until_the_page_is_whole(model):
    from test_scripts.test_ocr_history import span

    ocr(model, 1, "OldScan")
    seen = []

    def consent(_chain):
        seen.append((hits(model, 1, "OldScan"), model.submit_ocr_page(1, [span("NewScan")])))
        return False

    model.ensure_page_index_built(1)
    run = next(r for r in model.block_manager.get_runs(0) if "iii" in (r.text or ""))
    result = model.edit_text(
        1, fitz.Rect(run.bbox), "中文", font=run.font, size=float(run.size), color=tuple(run.color),
        original_text=run.text, target_span_id=run.span_id, target_mode="run", allow_rebuild=True,
        confirm_fallback=consent,
    )  # fmt: skip
    assert result is EditTextResult.FALLBACK_DECLINED and seen and seen[0][0] == 0
    assert model.pending_ocr_count == 0
    assert_ocr(model, {1: "NewScan"}, gone=("OldScan",))


def test_a_bracket_refuses_while_another_transaction_holds_the_document(model):
    ocr(model, 1, "FirstScan")
    before = model.doc.tobytes(no_new_id=True)
    entered = []
    with model.write_gate.begin("vector_delete", model.get_active_session_id()):
        with pytest.raises(WriteGateBusy):
            with ocr_history.base_page(model, 0):
                entered.append(1)
        with pytest.raises(WriteGateBusy):
            model.clear_ocr_layer(1)
        with pytest.raises(WriteGateBusy):
            ocr_history.accept(model, 0, None)
        with pytest.raises(WriteGateBusy):
            ocr_history.revoke(model, 0, [fitz.Rect(0, 0, 595, 842)])
    assert not entered and model.doc.tobytes(no_new_id=True) == before
    store = ocr_history._store(model)
    assert not store.open_pages and not store.pending
    assert_ocr(model, {1: "FirstScan"})


@pytest.mark.parametrize("kind", ["snapshot", "textbox"])
def test_the_holder_of_the_document_steps_through_history_on_ocr_pages(model, kind):
    snapshot_edit(model) if kind == "snapshot" else add_textbox(model, "AddedBox")
    ocr(model, 1, "FirstScan")
    history = model.command_manager
    with model.write_gate.begin("batch", model.get_active_session_id()) as lease:
        for step in (history.undo, history.redo, history.undo):
            assert step(lease=lease) is True
            assert_ocr(model, {1: "FirstScan"})
        assert model.clear_ocr_layer(1, write_lease=lease) is True


# ------------------------------------------------------------------ page structure


def test_the_ocr_follows_its_page_through_structure_steps(model):
    history = model.command_manager
    ocr(model, 1, "FirstScan")
    ocr(model, 2, "SecondScan")
    recorded(model, "insert", [1], lambda: model.insert_blank_page(1))
    assert_ocr(model, {2: "FirstScan", 3: "SecondScan"})
    ocr(model, 2, "FirstAgain")
    assert history.undo() is True
    assert len(model.doc) == 2
    assert_ocr(model, {1: "FirstAgain", 2: "SecondScan"}, gone=("FirstScan",))
    assert history.redo() is True
    assert_ocr(model, {2: "FirstAgain", 3: "SecondScan"}, gone=("FirstScan",))


@pytest.mark.parametrize("boxes", ["plain", "cropped", "userunit"])
@pytest.mark.parametrize("angle", [0, 90, 180, 270])
def test_the_text_keeps_its_place_on_turned_cropped_and_scaled_pages(tmp_path, angle, boxes):
    """Recognised where the reader sees it, and still there after each restore route and a turn of the page."""
    path = str(tmp_path / "turned.pdf")
    with fitz.open(two_pages(tmp_path)) as doc:
        if boxes == "cropped":
            doc[0].set_cropbox(fitz.Rect(40, 60, 555, 800))
        elif boxes == "userunit":
            doc.xref_set_key(doc.page_xref(0), "UserUnit", "2")
        doc[0].set_rotation(angle)
        doc.save(path)
    m = new_model()
    try:
        m.open_pdf(path)
        snapshot_edit(m)
        add_textbox(m, "AddedBox")
        ocr(m, 1, "FirstScan", 300.0)
        seen = m.doc[0].search_for("FirstScan")  # in unrotated page space
        assert len(seen) == 1
        line = next(
            line
            for block in m.doc[0].get_text("rawdict")["blocks"]
            for line in block.get("lines", [])
            if "".join(c["c"] for s in line["spans"] for c in s["chars"]) == "FirstScan"
        )
        # Where the reader sees it: the pen starts at the left end of the box, 0.12 of its height above the bottom, and
        # runs to the right.  (PyMuPDF's own box of a line that runs at 180 degrees is off by a few points.)
        first, last = line["spans"][0]["chars"][0], line["spans"][-1]["chars"][-1]
        start, end = (unrotated_to_visual_point(m.doc[0], fitz.Point(c["origin"])) for c in (first, last))
        assert abs(start.x - 72.0) < 0.1 and abs(start.y - (316.0 - 0.12 * 16.0)) < 0.1
        assert abs(end.y - start.y) < 0.1 and 40.0 < end.x - start.x < 80.0
        assert abs(line["spans"][0]["size"] - 0.9 * 16.0) < 0.05
        history = m.command_manager
        for step in (history.undo, history.undo, history.redo, history.redo):
            assert step() is True
            now = m.doc[0].search_for("FirstScan")
            assert len(now) == 1 and max(abs(a - b) for a, b in zip(now[0], seen[0])) < 0.01
        recorded(m, "rotate", [1], lambda: m.rotate_pages([1], 90))
        turned = m.doc[0].search_for("FirstScan")
        assert len(turned) == 1 and max(abs(a - b) for a, b in zip(turned[0], seen[0])) < 0.01  # turns with the paper
        assert history.undo() is True
        assert max(abs(a - b) for a, b in zip(m.doc[0].search_for("FirstScan")[0], seen[0])) < 0.01
    finally:
        m.close()


def test_a_deleted_page_comes_back_with_the_ocr_it_had(model):
    history = model.command_manager
    ocr(model, 1, "FirstScan")
    ocr(model, 2, "SecondScan")
    recorded(model, "delete", [1], lambda: model.delete_pages([1]))
    assert_ocr(model, {1: "SecondScan"}, gone=("FirstScan",))
    ocr(model, 1, "SecondAgain")
    assert history.undo() is True
    assert_ocr(model, {1: "FirstScan", 2: "SecondAgain"}, gone=("SecondScan",))


def test_a_straightened_page_starts_without_ocr_and_undo_brings_it_back(model):
    ocr(model, 1, "FirstScan")
    recorded(model, "straighten", [1], lambda: model.straighten_page(1, 2.0))
    assert_ocr(model, {}, gone=("FirstScan",))
    ocr(model, 1, "LevelScan")
    assert model.command_manager.undo() is True
    assert_ocr(model, {1: "FirstScan"}, gone=("LevelScan",))
    assert model.command_manager.redo() is True
    assert_ocr(model, {1: "LevelScan"}, gone=("FirstScan",))


def test_pages_inserted_from_a_file_bring_their_ocr_and_keep_it(model, tmp_path):
    (tmp_path / "src").mkdir()
    source = new_model()
    try:
        source.open_pdf(two_pages(tmp_path / "src"))
        ocr(source, 1, "FileScan")
        path = str(tmp_path / "src" / "scan.pdf")
        source.save_as(path)
    finally:
        source.close()
    ocr(model, 1, "FirstScan")
    recorded(model, "insert", [2], lambda: model.insert_pages_from_file(path, [1], 2))
    assert_ocr(model, {1: "FirstScan", 2: "FileScan"})
    assert ocr_layer.read(model.doc, model.doc.page_xref(1)) is not None
    edit(model, TIERS["tier0"][0], page=2)
    ocr(model, 2, "FileAgain")
    assert model.command_manager.undo() is True, model.last_commit_outcome
    assert_ocr(model, {1: "FirstScan", 2: "FileAgain"}, gone=("FileScan",))


def test_a_merge_result_keeps_the_current_ocr_and_its_undo_too(model, tmp_path):
    (tmp_path / "other").mkdir()
    ocr(model, 1, "FirstScan")
    merged, origins = model.compose_merged_document_with_origins(
        [{"source_kind": "current"}, {"source_kind": "file", "path": two_pages(tmp_path / "other")}],
        keep_encryption=True,
        bake_watermarks=False,
    )
    before = model._capture_doc_snapshot()
    try:
        model.replace_active_document_from_snapshot(merged.tobytes(), [1], page_origins=origins)
    finally:
        merged.close()
    cmd = SnapshotCommand(
        model=model, command_type="merge", affected_pages=[1], before_bytes=before,
        after_bytes=model._capture_doc_snapshot(), description="merge",
    )  # fmt: skip
    model.command_manager.record(cmd)
    assert len(model.doc) == 4
    assert_ocr(model, {1: "FirstScan"})
    ocr(model, 1, "NewScan")
    assert model.command_manager.undo() is True
    assert len(model.doc) == 2
    assert_ocr(model, {1: "NewScan"}, gone=("FirstScan",))
    assert model.command_manager.redo() is True
    assert_ocr(model, {1: "NewScan"}, gone=("FirstScan",))


def test_an_optimized_copy_keeps_the_layer_managed(model, tmp_path):
    ocr(model, 1, "FirstScan")
    out = str(tmp_path / "small.pdf")
    model.save_optimized_copy(out, PdfOptimizeOptions(content_cleanup=True))
    with fitz.open(out) as saved:
        layer = ocr_layer.read(saved, saved.page_xref(0))
        assert layer is not None and [s.text for s in layer.spans] == ["FirstScan"]
        assert "FirstScan" in saved[0].get_text() and "iii" in saved[0].get_text()


# ------------------------------------------------------------------ vector steps


def test_verified_vector_steps_keep_the_newest_ocr(tmp_path):
    m, _path = _open(tmp_path)
    try:
        ocr(m, 1, "OldScan", 40.0)
        ocr(m, 2, "OtherScan", 40.0)
        _delete(m)
        _delete(m, (70.0, 30.0))  # a second step: its boundary digests hold the OCR of that moment
        ocr(m, 1, "NewScan", 40.0)
        history = m.command_manager
        for step in (history.undo, history.undo, history.redo, history.redo, history.undo):
            assert step() is True, m.last_object_op_refusal
            assert_ocr(m, {1: "NewScan", 2: "OtherScan"}, gone=("OldScan",))
        assert not m.vector_editing_blocked
    finally:
        m.close()


# ------------------------------------------------------------------ the text index


def test_native_ids_do_not_change_when_a_layer_arrives(model):
    before = extract_page_entry(0, model.doc[0])
    reference = page_fingerprint(model.doc, model.doc[0])
    ocr(model, 1, "FirstScan")
    after = extract_page_entry(0, model.doc[0])
    assert [b.block_id for b in after.blocks if "FirstScan" not in b.text] == [b.block_id for b in before.blocks]
    assert [s for s in after.spans if not is_ocr_block(s.block_idx)] == list(before.spans)
    own = [s for s in after.spans if is_ocr_block(s.block_idx)]
    assert [s.text for s in own] == ["FirstScan"] and all(s.block_idx >= OCR_BLOCK_BASE for s in own)
    with ocr_history.base_page(model, 0):
        assert page_fingerprint(model.doc, model.doc[0]) == reference


def test_ocr_text_is_found_and_copied_but_is_no_edit_target(model):
    ocr(model, 1, "FirstScan")
    point = fitz.Point(90, 408)
    assert model.get_text_info_at_point(1, point, allow_fallback=True) is None
    hit = model.get_text_info_at_point(1, point, allow_fallback=False)
    assert hit is not None and hit.target_text == "FirstScan"


@pytest.mark.parametrize("with_ocr", [False, True], ids=["plain", "ocr"])
def test_hits_and_outlines_reuse_the_page_replay(model, monkeypatch, with_ocr):
    """The source-run resolver keeps its answer for the SAME run list, so hiding the OCR runs may not build a new one."""
    from model.text_commit import source_run

    if with_ocr:
        ocr(model, 1, "FirstScan")
    model.ensure_page_index_built(1)
    replays, real = [], source_run.replay_page_streams
    monkeypatch.setattr(source_run, "replay_page_streams", lambda *a, **k: (replays.append(1), real(*a, **k))[1])
    point = fitz.Point(76, 139)
    for _ in range(3):
        assert model.get_text_info_at_point(1, point).target_text == "iii"
        assert model.get_text_info_at_point(1, point, allow_fallback=False).target_text == "iii"
        texts = [t.text for t in model.get_text_targets(0, "run")]
        assert "iii" in texts and "FirstScan" not in texts  # an outline is what a click can edit
    assert len(replays) == 1
    if with_ocr:
        ocr(model, 1, "NewScan")
        assert model.get_text_info_at_point(1, point).target_text == "iii"
        assert "NewScan" in [r.text for r in model.block_manager.get_runs(0)]


def test_an_edit_hit_names_the_same_show_with_and_without_the_layer(model):
    point = fitz.Point(76, 139)
    before = model.get_text_info_at_point(1, point)
    ocr(model, 1, "FirstScan")
    after = model.get_text_info_at_point(1, point)
    assert before.source_ref is not None
    assert after.source_ref == before.source_ref and after.target_span_id == before.target_span_id


# ------------------------------------------------------------------ dirty: what the file on disk holds


def test_dirty_compares_with_the_ocr_on_disk(model, tmp_path):
    ocr(model, 1, "FirstScan")
    model.save_as(str(tmp_path / "a.pdf"))
    ocr(model, 1, "OtherScan")
    assert dirty(model)
    ocr(model, 1, "FirstScan")  # the text on disk again
    assert not dirty(model)
    assert model.clear_ocr_layer(1) is True
    assert dirty(model) and hits(model, 1, "FirstScan") == 0
    assert model.clear_ocr_layer(1) is False


def test_undo_to_the_saved_state_stays_clean_with_saved_ocr(model, tmp_path):
    ocr(model, 1, "FirstScan")
    model.save_as(str(tmp_path / "a.pdf"))
    edit(model, TIERS["tier0"][0])
    assert dirty(model)
    assert model.command_manager.undo() is True
    assert not dirty(model)
    ocr(model, 1, "NewScan")
    assert dirty(model)  # U2-1: nothing in the undo history says so


def test_a_layer_in_the_file_is_taken_over_on_reopen(model, tmp_path):
    ocr(model, 1, "FirstScan")
    path = str(tmp_path / "a.pdf")
    model.save_as(path)
    again = new_model()
    try:
        again.open_pdf(path)
        assert not dirty(again)
        base = native_bytes(again, 1)
        edit(again, TIERS["tier1"][0])
        assert_ocr(again, {1: "FirstScan"})
        assert again.command_manager.undo() is True
        assert native_bytes(again, 1) == base
        assert not dirty(again)
        ocr(again, 1, "NewScan")
        assert dirty(again)
        assert again.command_manager.redo() is True
        assert_ocr(again, {1: "NewScan"}, gone=("FirstScan",))
    finally:
        again.close()


def test_a_cleared_layer_does_not_come_back(model):
    history = model.command_manager
    ocr(model, 1, "FirstScan")
    snapshot_edit(model)
    add_textbox(model, "AddedBox")
    model.clear_ocr_layer(1)
    for step in (history.undo, history.undo, history.redo, history.redo):
        assert step() is True
        assert_ocr(model, {}, gone=("FirstScan",))


# ------------------------------------------------------------------ U2: the shortest sequences of the fuzzer, model side


def moved(model: PDFModel) -> SessionTransferPayload:
    return SessionTransferPayload.from_model(
        model, model.get_active_session_id(), current_page=0, scale=1.0, color_profile="srgb"
    )


def test_u2_1_unsaved_ocr_is_still_unsaved_in_the_next_window(model, tmp_path):
    ocr(model, 1, "FirstScan")
    payload = moved(model)
    assert payload.dirty and model.session_has_unsaved_changes(model.get_active_session_id())
    # what U2-3 will send: the session's own answer, without edit_count (that fix is U2's)
    payload = dataclasses.replace(payload, dirty=dirty(model))
    other = new_model()
    try:
        sid = other.import_session_transfer(payload)
        assert other.session_has_unsaved_changes(sid) and hits(other, 1, "FirstScan") == 1
        out = str(tmp_path / "moved.pdf")
        other.save_as(out)
        assert not other.session_has_unsaved_changes(sid)
        with fitz.open(out) as saved:
            assert "FirstScan" in saved[0].get_text()
    finally:
        other.close()


@pytest.mark.parametrize("tier", list(TIERS))
def test_u2_2_text_edit_then_ocr_then_undo(model, tier):
    base = native_bytes(model, 1)
    edit(model, TIERS[tier][0])
    ocr(model, 1, "FirstScan")
    assert model.command_manager.undo() is True, model.last_commit_outcome
    assert native_bytes(model, 1) == base and not model.command_manager.can_undo()
    assert_ocr(model, {1: "FirstScan"})


def test_u2_3_saved_ocr_is_clean_by_the_sessions_own_answer(model, tmp_path):
    ocr(model, 1, "FirstScan")
    edit(model, TIERS["tier0"][0])
    model.save_as(str(tmp_path / "a.pdf"))
    assert not dirty(model)
    other = new_model()
    try:
        sid = other.import_session_transfer(dataclasses.replace(moved(model), dirty=dirty(model)))
        assert not other.session_has_unsaved_changes(sid)
        edit(other, "iii", probe="lll")
        assert other.session_has_unsaved_changes(sid)
        assert other.command_manager.undo() is True
        assert not other.session_has_unsaved_changes(sid)
        assert_ocr(other, {1: "FirstScan"})
        other.clear_ocr_layer(1)
        assert other.session_has_unsaved_changes(sid)
    finally:
        other.close()


# ------------------------------------------------------------------ two tabs, shared objects, encryption


def test_two_tabs_keep_their_own_ocr(model, tmp_path):
    (tmp_path / "b").mkdir()
    first = model.get_active_session_id()
    edit(model, TIERS["tier0"][0])
    ocr(model, 1, "FirstTab")
    model.open_pdf(two_pages(tmp_path / "b"), append=True)
    ocr(model, 1, "SecondTab")
    snapshot_edit(model)
    assert model.command_manager.undo() is True
    assert_ocr(model, {1: "SecondTab"}, gone=("FirstTab",))
    model.activate_session(first)
    assert model.command_manager.undo() is True
    assert_ocr(model, {1: "FirstTab"}, gone=("SecondTab",))


def look(model: PDFModel, page: int) -> tuple[str, bytes, str]:
    fitz_page = model.doc[page - 1]
    return fitz_page.get_text(), fitz_page.get_pixmap(dpi=50).samples, page_fingerprint(model.doc, fitz_page)


@pytest.mark.parametrize("sibling_ocr", [False, True], ids=["plain-sibling", "ocr-sibling"])
@pytest.mark.parametrize("kind", ["snapshot", "textbox", "rebuild", "tier0", "tier1"])
def test_pages_that_share_objects_stay_apart(tmp_path, kind, sibling_ocr):
    """The sibling page never changes: not by the edit, not by the OCR, not by any history step.  Tier 0 / Tier 1 patch
    a content stream in place, so for them the pages share everything but that stream (the test below has the rest)."""
    m = new_model()
    try:
        m.open_pdf(two_pages(tmp_path, shared="tables" if kind in TIERS else True))
        if sibling_ocr:
            ocr(m, 2, "SecondScan")
        sibling = look(m, 2)
        if kind == "snapshot":
            snapshot_edit(m)
        elif kind == "textbox":
            add_textbox(m, "AddedBox")
        elif kind == "rebuild":
            recorded(m, "rebuild", [1], lambda: rebuild(m, "中文") is EditTextResult.SUCCESS)
        else:
            assert edit(m, TIERS[kind][0]).outcome.tier is TIERS[kind][1]
        assert look(m, 2) == sibling
        ocr(m, 1, "FirstScan")
        assert look(m, 2) == sibling
        for step in (m.command_manager.undo, m.command_manager.redo, m.command_manager.undo):
            assert step() is True, m.last_commit_outcome
            assert_ocr(m, {1: "FirstScan"})
            assert look(m, 2) == sibling
    finally:
        m.close()


@pytest.mark.parametrize("tier", list(TIERS))
def test_a_patch_of_a_stream_two_pages_share_is_refused_and_leaves_both_ocr_layers(tmp_path, tier):
    """The engine's own rule (plan.py, SHARED_CONTENT_STREAM); taking the layers off and on must not get around it."""
    m = new_model()
    try:
        m.open_pdf(two_pages(tmp_path, shared=True))
        ocr(m, 1, "FirstScan")
        ocr(m, 2, "SecondScan")
        before = look(m, 1), look(m, 2)
        with pytest.raises(AssertionError, match="rejected"):
            edit(m, TIERS[tier][0])
        assert m.last_commit_outcome.degraded_reason == "shared_content_stream"
        assert not m.command_manager.can_undo()
        assert (look(m, 1)[:2], look(m, 2)) == (before[0][:2], before[1])
        assert_ocr(m, {1: "FirstScan", 2: "SecondScan"})
    finally:
        m.close()


@pytest.mark.parametrize("with_ocr", [False, True], ids=["plain", "ocr"])
@pytest.mark.parametrize("where", [True, "tables", "inherited"], ids=["array", "tables", "inherited"])
@pytest.mark.parametrize("kind", ["textbox", "image"])
def test_what_is_added_to_a_page_is_not_added_to_the_page_it_shares_with(tmp_path, kind, where, with_ocr):
    """MuPDF appends to a /Contents array and a resource table in place, whoever else uses them."""
    m = new_model()
    try:
        m.open_pdf(two_pages(tmp_path, shared=where))
        if with_ocr:
            ocr(m, 1, "FirstScan")
        first, second = look(m, 1), look(m, 2)
        tables = _sibling_tables(m, 2)
        if kind == "textbox":
            add_textbox(m, "AddedBox")
        else:
            pix = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 8, 8))
            pix.clear_with(0)
            picture = pix.tobytes("png")
            recorded(m, "add_image", [1], lambda: m.add_image_object(1, fitz.Rect(300, 400, 360, 460), picture))
        assert look(m, 1)[1] != first[1]
        assert look(m, 2) == second and _sibling_tables(m, 2) == tables
        assert m.command_manager.undo() is True
        assert look(m, 1)[:2] == first[:2] and look(m, 2) == second and _sibling_tables(m, 2) == tables
        assert m.command_manager.redo() is True
        assert look(m, 1)[1] != first[1] and look(m, 2) == second and _sibling_tables(m, 2) == tables
        if with_ocr:
            assert_ocr(m, {1: "FirstScan"})
            assert hits(m, 2, "FirstScan") == 0
    finally:
        m.close()


def _sibling_tables(model: PDFModel, page: int) -> tuple:
    """What the page's resources name (fonts, XObjects), read through sharing and inheritance."""
    fitz_page = model.doc[page - 1]
    fonts = sorted((f[0], f[4]) for f in model.doc.get_page_fonts(fitz_page.number, full=True))
    return fonts, sorted((x[0], x[1]) for x in model.doc.get_page_xobjects(fitz_page.number))


@pytest.mark.parametrize("kind", ["snapshot", "textbox", "tier0"])
def test_an_encrypted_file_stays_encrypted_and_keeps_its_ocr(tmp_path, kind):
    plain = two_pages(tmp_path)
    locked = str(tmp_path / "locked.pdf")
    with fitz.open(plain) as doc:
        doc.save(locked, encryption=fitz.PDF_ENCRYPT_AES_256, owner_pw="owner", user_pw="user")
    m = new_model()
    try:
        m.open_pdf(locked, password="user")
        if kind == "snapshot":
            snapshot_edit(m)
        elif kind == "textbox":
            add_textbox(m, "AddedBox")
        else:
            edit(m, TIERS[kind][0])
        ocr(m, 1, "FirstScan")
        for step in (m.command_manager.undo, m.command_manager.redo, m.command_manager.undo):
            assert step() is True, m.last_commit_outcome
            assert_ocr(m, {1: "FirstScan"})
        out = str(tmp_path / "out.pdf")
        m.save_as(out)
    finally:
        m.close()
    assert b"FirstScan" not in Path(out).read_bytes()
    with fitz.open(out) as saved:
        assert saved.needs_pass and saved.authenticate("user")
        assert "FirstScan" in saved[0].get_text()


def test_the_fixture_pages_start_with_the_native_stream(model):
    assert native_bytes(model, 1) == BODY


# ------------------------------------------------------------------ a page of its own, next to a page with OCR


@pytest.mark.parametrize("kind", ["textbox", "image"])
@pytest.mark.parametrize("shared", [True, "tables", "inherited"])
def test_an_addition_does_not_write_a_table_a_page_with_ocr_keeps_for_later(tmp_path, shared, kind):
    """Page 1 shows its private table while the OCR is on; the shared one it goes back to is in the layer's call."""
    m = new_model()
    m.open_pdf(two_pages(tmp_path, shared=shared))
    try:
        doc = m.doc
        first, second = doc.page_xref(0), doc.page_xref(1)
        parent = int(doc.xref_get_key(first, "Parent")[1].split()[0])
        kept = {parent}
        for key in ("Contents", "Resources"):
            sort, value = doc.xref_get_key(first, key)
            if sort == "xref":
                kept.add(int(value.split()[0]))
        before = {x: xref_object_exact(doc, x) for x in kept}
        bare, page_two = xref_object_exact(doc, first), xref_object_exact(doc, second)
        ocr(m, 1, "FirstScan")

        def add() -> None:
            if kind == "textbox":
                add_textbox(m, "AddedBox", page=2)
                return
            pixmap = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 4, 4), False)
            pixmap.clear_with(0)
            recorded(m, "image", [2], lambda: m.add_image_object(2, fitz.Rect(300, 500, 360, 560), pixmap.tobytes("png")))

        add()
        for step in (None, m.command_manager.undo, m.command_manager.redo, m.command_manager.undo):
            assert step is None or step() is True
            assert {x: xref_object_exact(m.doc, x) for x in kept} == before
            assert_ocr(m, {1: "FirstScan"})
            assert hits(m, 1, "AddedBox") == 0
        assert xref_object_exact(m.doc, second) == page_two
        assert m.clear_ocr_layer(1) is True
        # the fixture's "/Resources null" is an absent key in PDF; detach does not write it again
        cleared, wanted = (parse_pdf_value(text) for text in (xref_object_exact(m.doc, first), bare))
        assert cleared == {key: value for key, value in wanted.items() if value is not None}
    finally:
        m.close()
