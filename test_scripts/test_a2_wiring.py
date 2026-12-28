"""Tier 2R through the model: index flag, preview token, commit, undo, redo."""
from __future__ import annotations

import json

import fitz
import pytest

from test_scripts.a2_paragraph_fixtures import index_of  # noqa: E402
from model import text_index_jobs
from model.edit_commands import EditTextResult
from model.pdf_model import PDFModel
from model.text_block import extract_page_entry, page_entry_to_json
from model.text_commit import tier2r
from model.text_commit.dto import CommitTier, RejectReason, TextCommitSettings
from test_scripts import a2_paragraph_fixtures as fx
from test_scripts.a2_retypeset_harness import (
    _command,
    _hit,
    _objects,
    _open,
    _preview,
    _streams,
    _wait,
    targets,
)

ITEM = "1. " + "".join(fx.ITEM_1)  # the gap after the label reads as a space


@pytest.fixture
def opened(tmp_path):
    models = []

    def _make(**kwargs):
        models.append(_open(tmp_path, **kwargs))
        models[-1].set_text_target_mode("paragraph")
        return models[-1]

    yield _make
    for model in models:
        model.close()


# --------------------------------------------------------------------- index


def test_the_flag_is_off_by_default_and_read_from_the_environment() -> None:
    assert TextCommitSettings().paragraph_grouping is False
    assert TextCommitSettings.from_env({}).paragraph_grouping is False
    assert TextCommitSettings.from_env({"TEXT_COMMIT_PARAGRAPH": "1"}).paragraph_grouping is True


def test_with_the_flag_off_nothing_of_a2_runs(opened, monkeypatch) -> None:
    def forbidden(*_a, **_k):
        raise AssertionError("A2 code ran with the flag off")

    monkeypatch.setattr("model.paragraph_grouping.regroup", forbidden)
    monkeypatch.setattr(tier2r, "commit", forbidden)
    monkeypatch.setattr(tier2r, "paragraph_target", forbidden)
    model = opened(settings=TextCommitSettings())
    paragraph = index_of(model).get_paragraphs(0)[-2]
    before = _streams(model)
    model.edit_text(
        1, fitz.Rect(paragraph.bbox), paragraph.text + "圖", target_mode="paragraph",
        original_text=paragraph.text,
    )
    assert _streams(model) == before
    assert text_index_jobs.child_request(model, 3) == b"2"


def test_the_flag_changes_only_the_paragraphs_of_the_index() -> None:
    with fx.build(fx.list_page()) as doc:
        off = page_entry_to_json(extract_page_entry(0, doc[0]))
        on = page_entry_to_json(extract_page_entry(0, doc[0], paragraph_grouping=True))
    assert off["paragraphs"] != on["paragraphs"]
    assert ITEM in [p["text"] for p in on["paragraphs"]]
    assert set(off) == {"paragraphs", "run_map", "blocks", "spans", "plain_lines", "fallback_rows"}
    for key in ("blocks", "spans", "plain_lines", "fallback_rows"):
        assert off[key] == on[key]


def test_the_index_child_answers_the_same_paragraphs(opened) -> None:
    from src.object_probe import helper_main

    model = opened(spec=fx.list_page(tagged=False))
    request = text_index_jobs.child_request(model, 1)
    answer = helper_main._answer_text([model.doc.tobytes(), request])
    texts = [p["text"] for p in json.loads(json.dumps(answer))["entry"]["paragraphs"]]
    assert texts == [p.text for p in index_of(model).get_paragraphs(0)]


# ------------------------------------------------------------ commit and undo


@pytest.mark.parametrize("shape", sorted(fx.SHAPES))
def test_commit_undo_redo(opened, shape: str) -> None:
    model = opened(shape=shape)
    wanted = ITEM.replace("設計送審", "設計檢查送審")
    before, objects = _streams(model), _objects(model)
    command = _command(model, wanted)
    history = model.command_manager
    history.execute(command)
    assert command.outcome is not None, (command.result, model.last_commit_outcome)
    assert command.outcome.tier is CommitTier.TIER2R_PARAGRAPH_RESET
    assert command.outcome.decision_chain == ("tier2r:committed",)
    assert command.outcome.allows_external_reflow is False
    after = _streams(model)
    assert after != before
    assert wanted in [p.text for p in index_of(model).get_paragraphs(0)]
    assert history.undo() is True
    assert _streams(model) == before
    assert _objects(model) == objects
    assert ITEM in [p.text for p in index_of(model).get_paragraphs(0)]
    assert history.redo() is True
    assert _streams(model) == after


def test_a_second_edit_of_the_result_works(opened) -> None:
    model = opened()
    once = ITEM.replace("設計送審", "設計檢查送審")
    assert _command(model, once).execute() is True
    twice = once.replace("現場", "")
    assert _command(model, twice).execute() is True
    assert twice in [p.text for p in index_of(model).get_paragraphs(0)]


def test_an_encrypted_document_commits_and_saves(opened, tmp_path) -> None:
    model = opened(encryption=fitz.PDF_ENCRYPT_AES_256, user_pw="x", owner_pw="x")
    wanted = ITEM.replace("設計送審", "設計檢查送審")
    assert _command(model, wanted).execute() is True
    data = model.doc.tobytes(encryption=fitz.PDF_ENCRYPT_KEEP)
    with fitz.open("pdf", data) as again:
        assert again.authenticate("x")
        assert "檢查送審" in again[0].get_text().replace("\n", "")


# --------------------------------------------------------------------- token


def test_the_preview_token_commits_what_the_preview_showed(opened) -> None:
    model = opened()
    wanted = ITEM.replace("設計送審", "設計檢查送審")
    before = _streams(model)
    shown = _preview(model, wanted)
    assert tier2r.is_token(shown.plan_token), shown.reject_reason
    assert _streams(model) == before
    command = _command(model, wanted, plan_token=shown.plan_token, requires_preview_token=True)
    assert command.execute() is True, command.result
    clip = fitz.Rect(shown.clip_rect)
    # the editor paints the raster from its own corner
    assert tuple(clip.tl) == pytest.approx(tuple(fitz.Rect(_hit(model)[0].target_bbox).tl), abs=1e-3)
    painted = model.doc[0].get_pixmap(matrix=fitz.Matrix(2, 2), clip=clip)
    assert painted.samples == fitz.Pixmap(shown.png_bytes).samples


@pytest.mark.parametrize("case", ["other_text", "page_changed", "made_up"])
def test_a_token_for_something_else_is_stale(opened, case: str) -> None:
    model = opened()
    wanted = ITEM.replace("設計送審", "設計檢查送審")
    token = _preview(model, wanted).plan_token
    if case == "other_text":
        wanted = wanted.replace("業主", "廠商")
    elif case == "page_changed":
        (xref,) = model.doc[0].get_contents()
        model.doc.update_stream(xref, model.doc.xref_stream(xref) + b" ")
    else:
        token = tier2r.TOKEN_PREFIX + "0" * 64
    before = _streams(model)
    command = _command(model, wanted, plan_token=token, requires_preview_token=True)
    assert command.execute() is False
    assert command.result is EditTextResult.PREVIEW_STALE
    assert _streams(model) == before


# ------------------------------------------------------------------ refusals


def _refused(model: PDFModel, wanted: str, **extra) -> tuple[EditTextResult, str | None]:
    before = _streams(model)
    command = _command(model, wanted, **extra)
    assert command.execute() is False
    assert _streams(model) == before
    outcome = model.last_commit_outcome
    return command.result, outcome.degraded_reason if outcome else None


def test_no_room_is_final_even_with_a_rebuild_consent(opened) -> None:
    wanted = ITEM.replace("設計送審", fx.GROW)
    asked = []
    result = _refused(
        opened(), wanted, allow_rebuild=True,
        confirm_fallback=lambda chain: asked.append(chain) or True,
    )
    assert result == (EditTextResult.REJECTED, RejectReason.REFLOW_DOES_NOT_FIT)
    assert asked == []


def test_an_edit_this_tier_cannot_take_reports_the_old_reason(opened) -> None:
    result = _refused(opened(), ITEM.replace("範本", "樣本"))
    assert result == (EditTextResult.REJECTED, RejectReason.MULTI_SPAN_TARGET)


def test_unchanged_text_is_nothing_to_do(opened) -> None:
    assert _refused(opened(), ITEM)[0] is EditTextResult.NO_CHANGE


def test_an_edit_that_would_paint_nothing_is_never_reported_as_done(opened) -> None:
    result = _refused(opened(), ITEM.replace("1. ", "1.", 1))
    assert result == (EditTextResult.REJECTED, RejectReason.MULTI_SPAN_TARGET)


@pytest.mark.parametrize("raises", [False, True])
def test_a_refuted_live_commit_is_taken_back(opened, monkeypatch, raises: bool) -> None:
    model = opened()
    before = _objects(model)

    def refute(*_a):
        if raises:
            raise RuntimeError("probe")
        return "refuted"

    monkeypatch.setattr(tier2r, "_verify_live", refute)
    command = _command(model, ITEM.replace("設計送審", "設計檢查送審"))
    if raises:
        with pytest.raises(RuntimeError):
            command.execute()
    else:
        assert command.execute() is False
        assert model.last_commit_outcome.degraded_reason == RejectReason.TIER2R_COMMIT_FAILED
    assert _objects(model) == before


def test_a_page_with_a_form_field_is_refused(opened) -> None:
    model = opened()
    widget = fitz.Widget()
    widget.rect, widget.field_type = fitz.Rect(20, 20, 60, 40), fitz.PDF_WIDGET_TYPE_TEXT
    widget.field_name = "a"
    model.doc[0].add_widget(widget)
    session = tier2r.PageSession(fitz.open("pdf", model.doc.tobytes()), 0)
    _hit_info, paragraph = _hit(model)
    manager = model.block_manager
    target = tier2r.paragraph_target(
        0, paragraph, manager.get_paragraphs(0), manager.get_runs(0)
    )
    answer = session.prepare(target, ITEM + "圖")
    assert answer.reason == RejectReason.SIGNED_OR_WIDGET_TARGET


def test_a_stream_another_page_shows_is_refused(opened) -> None:
    model = opened()
    model.doc.new_page()
    (xref,) = model.doc[0].get_contents()
    model.doc.xref_set_key(model.doc[1].xref, "Contents", f"{xref} 0 R")
    result = _refused(model, ITEM.replace("設計送審", "設計檢查送審"))
    assert result[0] is EditTextResult.REJECTED


# ------------------------------------------- editor -> preview worker -> commit


def test_a_click_a_typed_word_and_click_away(qapp, tmp_path, monkeypatch) -> None:
    """The whole product path with the flag on, one line longer than before."""
    from PySide6.QtCore import QPointF, Qt
    from PySide6.QtTest import QTest

    from controller.pdf_controller import PDFController
    from test_scripts.qt_teardown import dispose_pdf_view
    from view.pdf_view import PDFView, TextEditFinalizeReason

    dialogs: list[str] = []
    monkeypatch.setattr(
        "controller.pdf_controller.QMessageBox.information",
        staticmethod(lambda *a, **k: dialogs.append("information")),
    )
    monkeypatch.setattr("controller.pdf_controller.show_error", lambda *a, **k: dialogs.append(str(a)))
    path = tmp_path / "gui.pdf"
    with fx.build(fx.plain_page([(fx.ITEM_1, 300.0)]), "acrobat") as doc:
        doc.save(str(path))
    model = PDFModel(text_commit_settings=TextCommitSettings(preview="plan", paragraph_grouping=True))
    view = PDFView()
    controller = PDFController(model, view)
    view.controller = controller
    controller.activate()
    try:
        view.resize(1200, 900)
        view.show()
        controller.open_pdf(str(path))
        assert _wait(lambda: model.doc is not None)
        view.set_mode("edit_text")
        combo = view.text_target_mode_combo
        combo.setCurrentIndex(combo.findData("paragraph"))
        model.ensure_page_index_built(1)
        text = "".join(fx.ITEM_1)
        _hit_info, paragraph = _hit(model, "請A標")
        _wait(lambda: False, 0.4)
        box, scale = fitz.Rect(paragraph.bbox), view._render_scale or 1.0
        centre = QPointF(
            view._page_scene_x(0) + (box.x0 + box.x1) / 2 * scale,
            view._page_scene_y(0) + (box.y0 + 5) * scale,
        )
        view.graphics_view.centerOn(centre)
        _wait(lambda: False, 0.1)
        QTest.mouseClick(
            view.graphics_view.viewport(), Qt.LeftButton, Qt.NoModifier,
            view.graphics_view.mapFromScene(centre),
        )
        assert _wait(lambda: view.text_editor is not None)
        editor = view.text_editor.widget()
        assert editor.toPlainText() == text
        wanted = text.replace("設計送審", "設計檢查送審")
        before = _streams(model)
        editor.setPlainText(wanted)
        assert _wait(lambda: tier2r.is_token(editor.current_plan_token())), dialogs
        assert _streams(model) == before
        box_height = editor.height()
        # one more line, then fewer: the box shows all of it, then goes back
        longer = text.replace("設計送審", fx.GROW)
        editor.setPlainText(longer)
        assert _wait(lambda: tier2r.is_token(editor.current_plan_token())), editor.plan_rejection_reason()
        grown = editor.height()
        assert grown > box_height + 10
        assert view._text_editor_mask_item.rect().height() >= grown - 2
        editor.setPlainText(wanted)
        assert _wait(lambda: tier2r.is_token(editor.current_plan_token()))
        assert editor.height() == box_height
        view._finalize_text_edit_impl(TextEditFinalizeReason.CLICK_AWAY)
        assert _wait(lambda: _streams(model) != before), (dialogs, model.last_commit_outcome)
        assert model.last_commit_outcome.tier is CommitTier.TIER2R_PARAGRAPH_RESET
        assert wanted in [p.text for p in index_of(model).get_paragraphs(0)]
        assert dialogs == []
    finally:
        dispose_pdf_view(view, controller, model)


# ------------------------------------------------------------- notes on the page


@pytest.fixture
def noted(tmp_path):
    """A page with a sticky note nobody has drawn an appearance for."""
    model = _open(tmp_path, change=fx.add_bare_note)
    model.set_text_target_mode("paragraph")
    yield model
    model.close()


def test_a_note_on_the_page_does_not_block_undo(noted: PDFModel) -> None:
    """MuPDF reports another box for it until the page is drawn again."""
    before = _streams(noted)
    for old, new in (("範本", "本範"), ("本範", "範範本")):
        text = _hit(noted, "1.")[0].target_text
        command = _command(noted, text.replace(old, new))
        noted.command_manager.execute(command)
        assert command.result is EditTextResult.SUCCESS
    after = _streams(noted)
    history = noted.command_manager
    assert history.undo() and history.undo()
    assert _streams(noted) == before
    assert history.redo() and history.redo()
    assert _streams(noted) == after


def test_a_note_on_the_page_does_not_end_the_preview(noted: PDFModel) -> None:
    with fitz.open("pdf", noted.doc.tobytes()) as copy:
        target = next(t for t in targets(copy) if t.text.startswith("1."))
        session = tier2r.PageSession(copy, 0)
        for new in ("本範", "範範本", "本範", "範範本"):
            prepared = session.prepare(target, target.text.replace("範本", new))
            assert not isinstance(prepared, tier2r.Refusal)
            assert session.prove(prepared) is None
