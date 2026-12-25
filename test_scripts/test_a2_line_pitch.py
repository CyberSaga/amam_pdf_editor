"""Line spacing, and making room for a paragraph that grows."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
for _path in (ROOT, ROOT / "test_scripts"):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))
import a2_paragraph_fixtures as fx  # noqa: E402
from a2_retypeset_harness import targets  # noqa: E402

from model.text_commit.fonts import DocumentFontRegistry  # noqa: E402
from model.text_commit.page_pass import build_page_pass  # noqa: E402
from model.text_commit.paragraph_source import BindRefusal, bind_paragraph  # noqa: E402
from model.text_commit.patch import apply_patchset  # noqa: E402
from model.text_commit.retypeset import (  # noqa: E402
    ReflowDoesNotFit,
    outside_changed,
    plan_line_pitch,
    plan_retypeset,
    raster,
    verify_retypeset,
)

GROW = "設計" + "檢查" * 20 + "送審"


def _bind(doc, *starts: str):
    analysis = build_page_pass(doc, doc[0], DocumentFontRegistry(doc))
    found = targets(doc)
    return analysis, [
        bind_paragraph(doc, doc[0], analysis, next(t for t in found if t.text.startswith(s)))
        for s in starts
    ]


def _commit(doc, analysis, plan) -> list[str]:
    picture = raster(doc[0])
    apply_patchset(doc, doc[0], plan.patchset)
    page = doc.reload_page(doc[0])
    assert verify_retypeset(analysis, plan, doc, page) is None
    assert outside_changed(picture, raster(page), plan.band) == 0
    return [t.text for t in targets(doc)]


def _baselines(doc, starts: str) -> list[float]:
    (target,) = [t for t in targets(doc) if t.text.startswith(starts)]
    return [line.baseline for line in target.lines]


@pytest.mark.parametrize("shape", sorted(fx.SHAPES))
@pytest.mark.parametrize("pitch", [19.36, 24.0])
def test_a_pitch_moves_lines_up_and_down_only(shape: str, pitch: float) -> None:
    spec = fx.plain_page([(fx.ITEM_1, 300.0)])
    with fx.build(spec, shape) as doc:
        texts = [t.text for t in targets(doc)]
        analysis, sources = _bind(doc, "請A標")
        plan = plan_line_pitch(doc, doc[0], analysis, sources, pitch)
        for glyph, atom in zip(plan.glyphs, sources[0].atoms):
            assert (glyph.x, glyph.code, glyph.font) == (
                atom.glyph.origin[0], atom.glyph.code,
                analysis.shows[atom.glyph.show].state.font,
            )
        assert _commit(doc, analysis, plan) == texts
        first, *rest = _baselines(doc, "請A標")
        assert first == pytest.approx(300.0, abs=0.02)
        assert rest == pytest.approx([300.0 + pitch, 300.0 + 2 * pitch], abs=0.02)


def test_the_pitch_the_paragraph_has_is_no_change() -> None:
    with fx.build(fx.plain_page([(fx.ITEM_1, 300.0)])) as doc:
        analysis, sources = _bind(doc, "請A標")
        with pytest.raises(BindRefusal) as caught:
            plan_line_pitch(doc, doc[0], analysis, sources, 21.0)
    assert caught.value.reason == "no_change"


@pytest.mark.parametrize("pitch", [5.0, 200.0])
def test_a_pitch_nobody_can_read_is_refused(pitch: float) -> None:
    with fx.build(fx.plain_page([(fx.ITEM_1, 300.0)])) as doc:
        analysis, sources = _bind(doc, "請A標")
        with pytest.raises(BindRefusal) as caught:
            plan_line_pitch(doc, doc[0], analysis, sources, pitch)
    assert caught.value.reason == "line_pitch_out_of_range"


def test_a_wider_pitch_stops_at_the_next_paragraph() -> None:
    with fx.build(fx.list_page()) as doc:
        analysis, sources = _bind(doc, "1.")
        with pytest.raises(ReflowDoesNotFit):
            plan_line_pitch(doc, doc[0], analysis, sources, 28.0)


def test_two_items_take_a_pitch_together_and_keep_the_gap_between_them() -> None:
    page = fx.plain_page([(fx.ITEM_1, 300.0), (fx.ITEM_1[:2], 372.0)])
    with fx.build(page) as doc:
        texts = [t.text for t in targets(doc)]
        analysis = build_page_pass(doc, doc[0], DocumentFontRegistry(doc))
        sources = [bind_paragraph(doc, doc[0], analysis, t) for t in targets(doc)]
        plan = plan_line_pitch(doc, doc[0], analysis, sources, 25.0)
        assert _commit(doc, analysis, plan) == texts
        ys = [line.baseline for t in targets(doc) for line in t.lines]
    # 342 -> 372 was 9 more than a line
    assert ys == pytest.approx([300, 325, 350, 384, 409], abs=0.02)


# ------------------------------------------------------------- the shift variant


def test_the_next_paragraphs_move_down_by_what_the_edit_adds() -> None:
    with fx.build(fx.list_page()) as doc:
        before = {t.text: [line.baseline for line in t.lines] for t in targets(doc)}
        analysis, (item, second, heading) = _bind(doc, "1.", "2.", "七")
        wanted = item.target.text.replace("設計送審", GROW)
        with pytest.raises(ReflowDoesNotFit):
            plan_retypeset(doc, doc[0], DocumentFontRegistry(doc), analysis, item, wanted)
        plan = plan_retypeset(
            doc, doc[0], DocumentFontRegistry(doc), analysis, item, wanted,
            followers=[second, heading],
        )
        texts = _commit(doc, analysis, plan)
        after = {t.text: [line.baseline for line in t.lines] for t in targets(doc)}
    assert texts == [wanted if t == item.target.text else t for t in before]
    added = len(after[wanted]) - 3
    assert added == 1
    growth = after[wanted][-1] - before[item.target.text][-1]
    assert growth == pytest.approx(21.0, abs=0.1)
    for text in (second.target.text, heading.target.text):
        moved = [b - a for a, b in zip(before[text], after[text])]
        assert moved == pytest.approx([growth] * len(moved), abs=0.02)


def test_moving_one_paragraph_onto_the_one_after_it_is_refused() -> None:
    with fx.build(fx.list_page()) as doc:
        analysis, (item, second) = _bind(doc, "1.", "2.")
        with pytest.raises(ReflowDoesNotFit):
            plan_retypeset(
                doc, doc[0], DocumentFontRegistry(doc), analysis, item,
                item.target.text.replace("設計送審", GROW), followers=[second],
            )


def test_paragraphs_out_of_order_are_not_one_column() -> None:
    with fx.build(fx.list_page()) as doc:
        analysis, (item, second) = _bind(doc, "1.", "2.")
        with pytest.raises(BindRefusal) as caught:
            plan_line_pitch(doc, doc[0], analysis, [second, item], 24.0)
    assert caught.value.reason == "not_one_column"


# ------------------------------------------------------------- table rules


def _table(page, rule_y: float, one_path: bool, left: float = fx.BODY - 60) -> bytes:
    """A frame around everything with one rule in it at ``rule_y``."""
    y = lambda page_y: fx.HEIGHT - page_y  # noqa: E731
    far = fx.BODY - 60, fx.RIGHT + 20
    edges = [
        (far[0], 150, far[1], 150), (far[0], 700, far[1], 700), (far[0], 150, far[0], 700),
        (far[1], 150, far[1], 700), (left, rule_y, far[1], rule_y),
    ]
    drawn = [f"{a} {y(b)} m {c} {y(d)} l" for a, b, c, d in edges]
    ops = " ".join(drawn) + " S" if one_path else " ".join(e + " S" for e in drawn)
    return fx.with_ops(page, ops.encode())


def _two_items(one_path: bool, rule_y: float, left: float):
    page = fx.build(fx.plain_page([(fx.ITEM_1, 300.0), (fx.ITEM_1[:1], 385.0)]))
    doc = _table(page, rule_y, one_path, left)
    analysis = build_page_pass(doc, doc[0], DocumentFontRegistry(doc))
    sources = [bind_paragraph(doc, doc[0], analysis, t) for t in targets(doc)]
    assert len(sources) == 2
    return doc, analysis, sources


@pytest.mark.parametrize("one_path", [True, False])
@pytest.mark.parametrize("left", [fx.BODY - 60, fx.BODY + 260.0])
def test_tighter_lines_do_not_pull_the_next_item_over_a_rule(one_path: bool, left: float) -> None:
    """It would come to rest above the rule, clear of it: 385 -> 359.5.  The
    second rule starts beside the short last line of the first item."""
    doc, analysis, sources = _two_items(one_path, 372.0, left)
    with doc, pytest.raises((BindRefusal, ReflowDoesNotFit)):
        plan_line_pitch(doc, doc[0], analysis, sources, 12.5)


@pytest.mark.parametrize("one_path", [True, False])
def test_wider_lines_do_not_push_an_item_over_a_rule(one_path: bool) -> None:
    doc, analysis, sources = _two_items(one_path, 350.0, fx.BODY - 60)
    with doc, pytest.raises((BindRefusal, ReflowDoesNotFit)):
        plan_line_pitch(doc, doc[0], analysis, sources, 31.0)


@pytest.mark.parametrize("one_path", [True, False])
@pytest.mark.parametrize("room, fits", [(9.0, False), (18.0, False), (30.0, True)])
def test_moved_paragraphs_stay_above_the_rule_below_them(
    one_path: bool, room: float, fits: bool
) -> None:
    page = fx.build(fx.list_page())
    last = max(line.baseline for t in targets(page) for line in t.lines)
    with _table(page, last + room, one_path) as doc:
        analysis, (item, second, heading) = _bind(doc, "1.", "2.", "七")

        def plan():
            return plan_retypeset(
                doc, doc[0], DocumentFontRegistry(doc), analysis, item,
                item.target.text.replace("設計送審", GROW), followers=[second, heading],
            )

        if fits:
            _commit(doc, analysis, plan())
        else:
            with pytest.raises((BindRefusal, ReflowDoesNotFit)):
                plan()


# ------------------------------------------------------------- through the model


def _open(tmp_path: Path, spec, **settings):
    from model.pdf_model import PDFModel
    from model.text_commit.dto import TextCommitSettings

    path = tmp_path / "page.pdf"
    with fx.build(spec) as doc:
        doc.save(str(path))
    model = PDFModel(text_commit_settings=TextCommitSettings(**settings))
    model.open_pdf(str(path))
    model.ensure_page_index_built(1)
    return model


def _run_of(model, starts: str) -> str:
    (paragraph,) = [
        p for p in model.block_manager.get_paragraphs(0) if p.text.startswith(starts)
    ]
    return paragraph.run_ids[0]


def _command(model, starts: str, multiple: float, connected: bool = False):
    from model.edit_commands import LineSpacingCommand

    command = LineSpacingCommand(
        model, 1, _run_of(model, starts), multiple, connected=connected,
        page_snapshot_bytes=model._capture_page_snapshot(0),
    )
    model.command_manager.execute(command)
    return command


def _model_baselines(model, starts: str) -> list[float]:
    manager = model.block_manager
    ids = [p for p in manager.get_paragraphs(0) if p.text.startswith(starts)][0].run_ids
    return sorted({round(manager.find_run_by_id(0, r).origin[1], 1) for r in ids})


def test_the_multiple_is_measured_against_the_fonts_own_line(tmp_path) -> None:
    model = _open(tmp_path, fx.list_page(), paragraph_grouping=True)
    try:
        def objects() -> list[tuple[str, bytes | None]]:
            doc = model.doc
            return [(doc.xref_object(x), doc.xref_stream_raw(x)) for x in range(1, doc.xref_length())]

        before = objects()
        now = model.paragraph_line_spacing(1, _run_of(model, "1."))
        assert objects() == before  # reading it writes nothing
        # hhea of the test face: 820 + 204 + 204 over 1024
        assert now.single == pytest.approx(14.04 * (fx.ASCENT - fx.DESCENT + 204) / fx.UPM, abs=1e-6)
        assert now.pitch == pytest.approx(21.06, abs=0.07)
        assert [t.text[:2] for t in now.connected] == ["1.", "2."]
        assert model.paragraph_line_spacing(1, _run_of(model, "七")) is None
    finally:
        model.close()


def test_spacing_keeps_managed_ocr_separate_through_history(tmp_path) -> None:
    from test_scripts.test_ocr_history import assert_ocr, ocr

    model = _open(tmp_path, fx.list_page(), paragraph_grouping=True)
    try:
        run = _run_of(model, "1.")
        before = _model_baselines(model, "1.")
        own = model.paragraph_line_spacing(1, run).target
        ocr(model, 1, "ScanOnly", 670.0)
        model.ensure_page_index_built(1)
        assert _run_of(model, "1.") == run
        from model.pdf_text_edit import derive_paragraph_preview_target

        paragraph = model.block_manager.find_paragraph_for_run(0, run)
        span = model.block_manager.find_run_by_id(0, run)
        preview = derive_paragraph_preview_target(
            model, page_num=1, rect=span.bbox, original_text=paragraph.text,
            target_span_id=run, target_mode="paragraph",
        )
        assert preview == own
        assert model.paragraph_line_spacing(1, run).target == own
        assert _command(model, "1.", 1.0, connected=True).outcome is not None
        after = _model_baselines(model, "1.")
        assert after != before
        assert_ocr(model, {1: "ScanOnly"})
        assert model.command_manager.undo()
        assert_ocr(model, {1: "ScanOnly"})
        assert _model_baselines(model, "1.") == before
        assert model.command_manager.redo()
        assert_ocr(model, {1: "ScanOnly"})
        assert _model_baselines(model, "1.") == after
    finally:
        model.close()


def test_spacing_undo_and_redo(tmp_path) -> None:
    model = _open(tmp_path, fx.list_page(), paragraph_grouping=True)
    try:
        single = model.paragraph_line_spacing(1, _run_of(model, "1.")).single
        streams = [model.doc.xref_stream(x) for x in model.doc[0].get_contents()]
        texts = [p.text for p in model.block_manager.get_paragraphs(0)]
        before = _model_baselines(model, "1.")
        assert _command(model, "1.", 1.0, connected=True).outcome is not None
        after = [model.doc.xref_stream(x) for x in model.doc[0].get_contents()]
        first, second, third = _model_baselines(model, "1.")
        assert first == before[0]
        assert third - first == pytest.approx(2 * single, abs=0.2)
        assert second - first == pytest.approx(single, abs=0.2)
        # the next item follows at the same step, the heading stays
        assert _model_baselines(model, "2.")[0] - third == pytest.approx(single, abs=0.2)
        assert _model_baselines(model, "七")[0] == pytest.approx(559.3, abs=0.1)
        assert [p.text for p in model.block_manager.get_paragraphs(0)] == texts
        assert model.command_manager.undo() is True
        assert [model.doc.xref_stream(x) for x in model.doc[0].get_contents()] == streams
        assert model.command_manager.redo() is True
        assert [model.doc.xref_stream(x) for x in model.doc[0].get_contents()] == after
    finally:
        model.close()


@pytest.mark.parametrize("case", ["no_room", "same", "flag_off"])
def test_what_cannot_be_set_changes_nothing(tmp_path, case: str) -> None:
    from model.edit_commands import EditTextResult

    model = _open(tmp_path, fx.list_page(), paragraph_grouping=case != "flag_off")
    try:
        streams = [model.doc.xref_stream(x) for x in model.doc[0].get_contents()]
        if case == "same":
            now = model.paragraph_line_spacing(1, _run_of(model, "1."))
            result = _command(model, "1.", now.multiple).result
            result = _command(model, "1.", model.paragraph_line_spacing(
                1, _run_of(model, "1.")).multiple).result
            streams = [model.doc.xref_stream(x) for x in model.doc[0].get_contents()]
            assert result is EditTextResult.NO_CHANGE
        elif case == "no_room":
            command = _command(model, "1.", 2.0)
            assert command.result is EditTextResult.REJECTED
            assert model.last_commit_outcome.degraded_reason == "line_pitch_does_not_fit"
            assert not model.command_manager.can_undo()
        else:
            run = model.block_manager.get_runs(0)[3].span_id
            assert model.paragraph_line_spacing(1, run) is None
            result = model.set_paragraph_line_spacing(1, run, 2.0)
            assert result is EditTextResult.TARGET_SPAN_NOT_FOUND
        assert [model.doc.xref_stream(x) for x in model.doc[0].get_contents()] == streams
    finally:
        model.close()
