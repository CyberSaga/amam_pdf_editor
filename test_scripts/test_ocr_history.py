"""A4: the OCR text layer is independent of Undo/Redo (plans/ocr-layer-survives-undo-design-astra.md).

Real PDFs, the real ``CommandManager`` and the real text-commit engine; only the recognition result is supplied.
Undo and Redo move ordinary edits only.  After every successful step each page shows the OCR text accepted last,
exactly once, whichever restore route the command takes: a whole-document snapshot (``SnapshotCommand``), a page
graph (``AddTextboxCommand``, a consented rebuild), a retained stream patch (``EditTextCommand`` Tier 0 / Tier 1) or a
verified vector step (``VectorDeleteCommand``).
"""

from __future__ import annotations

import sys
from pathlib import Path

import fitz
import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from model import ocr_layer  # noqa: E402
from model.edit_commands import AddTextboxCommand, EditTextCommand, SnapshotCommand  # noqa: E402
from model.geometry import unrotated_to_visual_rect  # noqa: E402
from model.pdf_model import PDFModel  # noqa: E402
from model.text_commit.dto import CommitTier, TextCommitSettings  # noqa: E402
from model.write_gate import Applied  # noqa: E402
from utils.ocr_types import OcrSpan  # noqa: E402

FONT = "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>"
BODY = b"BT /F1 12 Tf 72 700 Td (iii) Tj 0 -40 Td (Downstream line stays) Tj ET"
VECTOR = b" 0 0 0 RG 1 w 72 300 m 172 300 l S 1 0 0 rg 300 300 40 40 re f"


def two_pages(tmp_path: Path, *, shared: bool | str = False, extra: bytes = b"") -> str:
    """Two Letter-like pages with one native Helvetica stream each; ``shared``: one ``/Resources`` object and one
    ``/Contents`` array object for both pages; ``"tables"``: the ``/Resources`` only, ``"inherited"``: from ``/Pages``."""
    doc = fitz.open()
    font = None
    for _ in range(2):
        page = doc.new_page(width=595, height=842)
        content = doc.get_new_xref()
        doc.update_object(content, "<<>>")
        doc.update_stream(content, BODY + extra)
        if font is None:
            font = doc.get_new_xref()
            doc.update_object(font, FONT)
        doc.xref_set_key(page.xref, "Contents", f"{content} 0 R")
        doc.xref_set_key(page.xref, "Resources", f"<< /Font << /F1 {font} 0 R >> >>")
    if shared:
        resources, array = doc.get_new_xref(), doc.get_new_xref()
        doc.update_object(resources, f"<< /Font << /F1 {font} 0 R >> >>")
        doc.update_object(array, f"[{doc[0].get_contents()[0]} 0 R]")
        parent = int(doc.xref_get_key(doc.page_xref(0), "Parent")[1].split()[0])
        for page in doc:
            doc.xref_set_key(page.xref, "Resources", "null" if shared == "inherited" else f"{resources} 0 R")
            if shared is True:
                doc.xref_set_key(page.xref, "Contents", f"{array} 0 R")
        if shared == "inherited":
            doc.xref_set_key(parent, "Resources", f"<< /Font << /F1 {font} 0 R >> >>")
    path = tmp_path / "two.pdf"
    doc.save(str(path))
    doc.close()
    return str(path)


def new_model() -> PDFModel:
    return PDFModel(text_commit_settings=TextCommitSettings(engine="tiered", max_tier=1))


@pytest.fixture
def model(tmp_path):
    m = new_model()
    m.open_pdf(two_pages(tmp_path))
    yield m
    m.close()


def span(text: str, y: float = 400.0) -> OcrSpan:
    return OcrSpan(bbox=(72.0, y, 260.0, y + 16.0), text=text, confidence=0.99)


def ocr(model: PDFModel, page: int, text: str, y: float = 400.0) -> None:
    outcome = model.submit_ocr_page(page, [span(text, y)])
    assert isinstance(outcome, Applied) and outcome.count == 1, outcome


def hits(model: PDFModel, page: int, text: str) -> int:
    return len(model.doc[page - 1].search_for(text))


def assert_ocr(model: PDFModel, expected: dict[int, str], *, gone: tuple[str, ...] = ()) -> None:
    for page, text in expected.items():
        assert hits(model, page, text) == 1, (page, text, model.doc[page - 1].get_text())
    for text in gone:
        for index in range(len(model.doc)):
            assert hits(model, index + 1, text) == 0, (index + 1, text)


def edit(model: PDFModel, new_text: str, *, page: int = 1, probe: str = "iii") -> EditTextCommand:
    """A text edit with the box where the reader sees it, also on a turned page."""
    model.ensure_page_index_built(page)
    block = next(b for b in model.block_manager.get_blocks(page - 1) if probe in (b.text or ""))
    cmd = EditTextCommand(
        model=model,
        page_num=page,
        rect=unrotated_to_visual_rect(model.doc[page - 1], fitz.Rect(block.layout_rect)),
        new_text=new_text,
        font="helv",
        size=12.0,
        color=(0.0, 0.0, 0.0),
        original_text=block.text,
        vertical_shift_left=True,
        page_snapshot_bytes=model._capture_page_snapshot(page - 1),
        old_block_id=None,
        old_block_text=block.text,
    )
    model.command_manager.execute(cmd)
    assert cmd.outcome is not None, cmd.result
    return cmd


def add_textbox(model: PDFModel, text: str, *, page: int = 1) -> AddTextboxCommand:
    cmd = AddTextboxCommand(
        model=model,
        page_num=page,
        visual_rect=fitz.Rect(72, 500, 300, 540),
        text=text,
        font="helv",
        size=12.0,
        color=(0.0, 0.0, 0.0),
        before_page_snapshot_bytes=model._capture_page_snapshot_strict(page - 1),
    )
    model.command_manager.execute(cmd)
    return cmd


def snapshot_edit(model: PDFModel, page: int = 1) -> SnapshotCommand:
    """A highlight, recorded the way the controller records it (whole-document before / after)."""
    before = model._capture_doc_snapshot()
    model.tools.annotation.add_highlight(page, fitz.Rect(72, 660, 200, 676), (1.0, 1.0, 0.0, 0.5))
    cmd = SnapshotCommand(
        model=model,
        command_type="add_highlight",
        affected_pages=[page],
        before_bytes=before,
        after_bytes=model._capture_doc_snapshot(),
        description="highlight",
    )
    model.command_manager.record(cmd)
    return cmd


def content(doc: fitz.Document, page: int = 0) -> list[bytes]:
    """The page's own decoded content streams, without the OCR layer's call."""
    return [doc.xref_stream(x) for x in doc[page].get_contents() if "/AMAMOCR" not in doc.xref_object(x)]


def native_bytes(model: PDFModel, page: int) -> bytes:
    """The page's own content stream: the first one that is not the managed OCR layer's."""
    return content(model.doc, page - 1)[0]


TIERS = {
    # "iii" -> "lll" keeps the advance (Tier 0); "MMM" grows it (Tier 1)
    "tier0": ("lll", CommitTier.TIER0_LOSSLESS_STREAM_PATCH),
    "tier1": ("MMM", CommitTier.TIER1_REBUILD_WITH_VALIDATED_FACE),
}


def make_step(model: PDFModel, kind: str) -> None:
    """One recorded step on page 1: ``"snapshot"``, ``"textbox"`` or an edit at the tier ``kind`` names."""
    if kind == "snapshot":
        snapshot_edit(model)
    elif kind == "textbox":
        add_textbox(model, "AddedBox")
    else:
        text, tier = TIERS[kind]
        assert edit(model, text).outcome.tier is tier


def picture() -> bytes:
    """A small black PNG."""
    pix = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 8, 8))
    pix.clear_with(0)
    return pix.tobytes("png")


def failing_attach(monkeypatch, fails) -> list[int]:
    """``ocr_layer.attach`` raises on the calls ``fails(n)`` names (n from 1); the pages it was called for."""
    real, calls = ocr_layer.attach, []

    def attach(doc, page_xref, layer, *, reuse=None):
        calls.append(page_xref)
        if fails(len(calls)):
            raise RuntimeError("no room")
        return real(doc, page_xref, layer, reuse=reuse)

    monkeypatch.setattr(ocr_layer, "attach", attach)
    return calls


# ------------------------------------------------------------------ the three restore routes, OCR after the edit


def test_a_document_snapshot_step_keeps_the_ocr_of_every_page(model):
    history = model.command_manager
    cmd = snapshot_edit(model, 1)
    ocr(model, 1, "FirstScan")
    ocr(model, 2, "SecondScan")
    for step, annots in ((history.undo, 0), (history.redo, 1), (history.undo, 0)):
        assert step() is True
        assert len(list(model.doc[0].annots())) == annots
        assert_ocr(model, {1: "FirstScan", 2: "SecondScan"})
    assert history._redo_stack[-1] is cmd


def test_a_page_graph_step_keeps_the_ocr_of_its_page(model):
    history = model.command_manager
    cmd = add_textbox(model, "AddedBox")
    ocr(model, 1, "FirstScan")
    ocr(model, 2, "SecondScan")
    for step, boxes in ((history.undo, 0), (history.redo, 1), (history.undo, 0)):
        assert step() is True
        assert hits(model, 1, "AddedBox") == boxes
        assert_ocr(model, {1: "FirstScan", 2: "SecondScan"})
    assert history._redo_stack[-1] is cmd


@pytest.mark.parametrize("tier", list(TIERS))
def test_a_retained_patch_step_survives_a_later_ocr_on_its_page(model, tier):
    history = model.command_manager
    before = native_bytes(model, 1)
    text, expected = TIERS[tier]
    cmd = edit(model, text)
    assert cmd.outcome.tier is expected
    after = native_bytes(model, 1)
    ocr(model, 1, "FirstScan")
    ocr(model, 2, "SecondScan")
    for step, stream in ((history.undo, before), (history.redo, after), (history.undo, before)):
        assert step() is True, model.last_commit_outcome
        assert native_bytes(model, 1) == stream
        assert_ocr(model, {1: "FirstScan", 2: "SecondScan"})
    assert history._redo_stack[-1] is cmd


# ------------------------------------------------------------------ OCR before the edit, a newer OCR after it


@pytest.mark.parametrize("kind", ["snapshot", "textbox", *TIERS])
def test_a_newer_ocr_replaces_the_one_the_history_saw(model, kind):
    history = model.command_manager
    ocr(model, 1, "OldScan")
    before = native_bytes(model, 1)
    make_step(model, kind)
    after = native_bytes(model, 1)
    assert_ocr(model, {1: "OldScan"})
    ocr(model, 1, "NewScan")
    for step, stream in ((history.undo, before), (history.redo, after), (history.undo, before)):
        assert step() is True, model.last_commit_outcome
        assert native_bytes(model, 1) == stream
        assert_ocr(model, {1: "NewScan"}, gone=("OldScan",))


# ------------------------------------------------------------------ OCR between undo and redo keeps the redo branch


@pytest.mark.parametrize("kind", ["snapshot", "textbox", *TIERS])
def test_an_ocr_between_undo_and_redo_keeps_the_redo_branch(model, kind):
    history = model.command_manager
    make_step(model, kind)
    after = native_bytes(model, 1)
    assert history.undo() is True
    ocr(model, 1, "LateScan")
    assert (history.undo_count, history.redo_count) == (0, 1)
    assert history.redo() is True, model.last_commit_outcome
    assert native_bytes(model, 1) == after
    assert_ocr(model, {1: "LateScan"})
    if kind == "textbox":
        assert hits(model, 1, "AddedBox") == 1


def test_a_page_graph_redo_never_writes_over_the_ocr_installed_while_it_was_undone(model):
    """S, A; undo A, undo S; OCR; redo S, redo A.  A's page graph names objects by number: numbers that were free when
    the OCR arrived."""
    history = model.command_manager
    snapshot_edit(model)
    add_textbox(model, "AddedBox")
    assert history.undo() is True
    assert history.undo() is True
    ocr(model, 1, "LateScan")
    ocr(model, 2, "OtherScan")
    assert history.redo() is True
    assert_ocr(model, {1: "LateScan", 2: "OtherScan"})
    assert history.redo() is True
    assert hits(model, 1, "AddedBox") == 1
    assert_ocr(model, {1: "LateScan", 2: "OtherScan"})


# ------------------------------------------------------------------ dirty and counters


def test_ocr_alone_makes_the_session_dirty_until_it_is_saved(model, tmp_path):
    sid = model.get_active_session_id()
    assert model.session_has_unsaved_changes(sid) is False
    ocr(model, 1, "FirstScan")
    assert model.session_has_unsaved_changes(sid) is True
    model.save_as(str(tmp_path / "saved.pdf"))
    assert model.session_has_unsaved_changes(sid) is False
    ocr(model, 1, "SecondScan")
    assert model.session_has_unsaved_changes(sid) is True
