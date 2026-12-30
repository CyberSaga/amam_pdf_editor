"""U5 v2 tool: the synthetic controls, one counter-example per check, and the accounting that keeps a report honest."""
from __future__ import annotations

import ast
import json
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import MagicMock

import fitz
import pytest

ROOT = Path(__file__).resolve().parents[1]
for _path in (ROOT, ROOT / "test_scripts"):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from test_scripts import a2_paragraph_fixtures as fx  # noqa: E402

from controller import pdf_controller  # noqa: E402
from model import ocr_history  # noqa: E402
from model.edit_commands import CommandManager  # noqa: E402
from model.text_commit import tier2r  # noqa: E402
from model.text_commit.dto import TextCommitSettings  # noqa: E402
from scripts.para_funnel import __main__ as runner  # noqa: E402
from scripts.para_funnel import checks, differential, funnel, report, split  # noqa: E402
from scripts.para_funnel.control import control_cases  # noqa: E402
from scripts.para_funnel.edits import KINDS, compact, edited  # noqa: E402

TEXT = "".join(fx.ITEM_1)


@pytest.fixture(scope="module")
def controls(tmp_path_factory) -> tuple[Path, dict[str, dict]]:
    folder = tmp_path_factory.mktemp("controls")
    return folder, {case["key"]: case for case in control_cases(folder)}


def _run(controls, key: str, work: Path, **changes) -> dict:
    folder, cases = controls
    case = {**cases[key], **changes}
    copy = work / "case.pdf"
    copy.write_bytes((folder / case["path"]).read_bytes())
    return funnel.run_case(copy, case, work)


# ---------------------------------------------------------------------------------------------------------- controls


@pytest.mark.parametrize("lane", ["on", "ocr"])
@pytest.mark.parametrize("shape", sorted(fx.SHAPES))
def test_a_page_a2_must_edit_reaches_the_end(controls, tmp_path, shape: str, lane: str) -> None:
    record = _run(controls, f"{shape}:{lane}", tmp_path)
    assert record["end"] == "done", record
    assert tuple(record["stages"]) == funnel.STAGES[: None if funnel.POPPLER else -1]
    assert record["facts"]["control"] == []
    if lane == "ocr":
        assert set(map(tuple, record["ocr"].values())) == {(1, 1)}
        assert list(record["ocr"]) == ["planted", "committed", "undone", "redone", "reopened"]


def test_a_refusal_leaves_the_document_alone(controls, tmp_path) -> None:
    record = _run(controls, "shared_stream:on", tmp_path)
    assert record["end"] == "refused:shared_content_stream" and "preview" not in record["stages"]


def test_a_refusal_on_an_ocr_page_with_an_undrawn_note_changes_nothing(controls, tmp_path) -> None:
    """The first full run held a page handle of its own across the OCR layer and blamed the product for the note it lost."""
    folder, cases = controls
    case = {**cases["shared_stream:on"], "lane": "ocr"}
    with fitz.open(folder / case["path"]) as doc:
        note = doc[0].add_highlight_annot(fitz.Rect(60, 60, 200, 80))
        doc.xref_set_key(note.xref, "AP", "null")
        doc.save(tmp_path / "noted.pdf")
    assert funnel.run_case(tmp_path / "noted.pdf", case, tmp_path)["end"] == "refused:shared_content_stream"


def test_the_flag_off_lane_never_enters_a2(controls, tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(tier2r, "commit", MagicMock(side_effect=AssertionError("A2 ran")))
    monkeypatch.setattr(tier2r, "paragraph_target", MagicMock(side_effect=AssertionError("A2 ran")))
    record = _run(controls, "acrobat:on", tmp_path, lane="off")
    assert not record["end"].startswith(("done", "error")), record


def test_an_engine_that_refuses_everything_invalidates_the_run(monkeypatch, tmp_path) -> None:
    refused = {"acrobat:on": {"end": "refused:object_in_text", "expect": "done"}}
    monkeypatch.setattr(runner, "controls", lambda *_a: refused)
    with pytest.raises(SystemExit, match="INVALID"):
        runner.main(["run", "--cases", str(tmp_path / "c"), "--corpus", str(tmp_path), "--out", str(tmp_path / "o")])
    assert not (tmp_path / "o").exists()


def test_a_record_never_holds_text_of_the_document(controls, tmp_path) -> None:
    folder, cases = controls
    record = json.dumps({**cases["word:on"], **_run(controls, "word:on", tmp_path)}, ensure_ascii=False)
    assert not any(TEXT[i : i + 3] in record for i in range(len(TEXT) - 2))


# ------------------------------------------------------------------------------------------ faults the driver must name


def test_a_lost_undo_a_changed_redo_and_a_write_on_refusal_are_named(controls, tmp_path, monkeypatch) -> None:
    with monkeypatch.context() as patch:
        patch.setattr(CommandManager, "undo", lambda self: True)
        assert _run(controls, "acrobat:on", tmp_path)["end"] == "failed:undo"
    with monkeypatch.context() as patch:
        patch.setattr(CommandManager, "redo", lambda self: True)
        assert _run(controls, "acrobat:on", tmp_path)["end"] == "failed:redo"
    real = tier2r.commit

    def writes_then_refuses(doc, page, *args, **kwargs):
        page.draw_line((10, 10), (60, 60))
        return tier2r.Refusal("object_in_text")

    with monkeypatch.context() as patch:
        patch.setattr(tier2r, "commit", writes_then_refuses)
        assert _run(controls, "shared_stream:on", tmp_path)["end"] == "changed_on_refusal"
    assert tier2r.commit is real


def test_an_edit_another_tier_made_is_not_counted_for_a2(controls, tmp_path, monkeypatch) -> None:
    """A one-show line: when Tier 2R steps aside, Tier 1 writes, and the case must say so."""
    folder, cases = controls
    with fx.build(fx.PageSpec([fx.Run("Alpha beta gamma delta epsilon", 80.0, 500.0)]), "acrobat") as doc:
        doc.save(tmp_path / "line.pdf")
    case = {**cases["acrobat:on"], "x": 120.0, "y": fx.HEIGHT - 503.0}
    assert funnel.run_case(tmp_path / "line.pdf", case, tmp_path)["end"] == "done"
    monkeypatch.setattr(tier2r.PageSession, "prepare", lambda *_a: tier2r.Refusal("object_in_text"))
    record = funnel.run_case(tmp_path / "line.pdf", case, tmp_path)
    assert record["end"] == "other_tier" and record["a2_said"] == "object_in_text" and record["other_undone"], record


def test_ocr_words_lost_by_an_undo_show_in_the_record(controls, tmp_path, monkeypatch) -> None:
    real = CommandManager.undo

    def undo_and_drop(self):
        answer = real(self)
        model = self._undo_stack[-1]._model if self._undo_stack else self._redo_stack[-1]._model
        ocr_history.accept(model, 0, None)
        return answer

    monkeypatch.setattr(CommandManager, "undo", undo_and_drop)
    record = _run(controls, "acrobat:ocr", tmp_path)
    assert record["ocr"]["committed"] == [1, 1] and record["ocr"]["undone"] == [0, 0], record


def test_a_locked_file_is_refused_and_its_text_is_written_nowhere(tmp_path) -> None:
    with fitz.open() as doc:
        doc.new_page().insert_text((72, 72), "plainsecret")
        doc.save(tmp_path / "locked.pdf", encryption=fitz.PDF_ENCRYPT_AES_256, user_pw="u", owner_pw="o")
    record = funnel.run_locked(tmp_path / "locked.pdf", {}, tmp_path)
    assert record["end"] == "refused:password" and record["left_open"] is False
    assert [p.name for p in tmp_path.iterdir()] == ["locked.pdf"]
    assert "plainsecret" not in json.dumps(record)


# --------------------------------------------------------------------------------------- one counter-example per check

LINE = b"BT /F1 12 Tf 72 700 Td (alpha beta gamma) Tj ET "
OTHER = b"BT /F1 12 Tf 72 640 Td (neighbour) Tj ET "
RUNS = ([(72.0, 170.0, 142.0)], [(72.0, 130.0, 170.0, 146.0)])


def _page(content: bytes) -> fitz.Document:
    doc = fitz.open()
    page = doc.new_page(width=300, height=842)
    # Simple fonts: one byte is one character.  F3 is F1 by name with wrong widths: the glyphs stand apart.
    font = "/{} <</Type/Font/Subtype/Type1/BaseFont/{}/Encoding/WinAnsiEncoding{}>>"
    wide = "/FirstChar 32/LastChar 126/Widths[" + "900 " * 95 + "]"
    fonts = font.format("F1", "Helvetica", "") + font.format("F2", "Times-Roman", "") + font.format("F3", "Helvetica", wide)
    doc.xref_set_key(page.xref, "Resources", f"<</Font<<{fonts}>>>>")
    xref = doc.get_new_xref()
    doc.update_object(xref, "<<>>")
    doc.update_stream(xref, content)
    doc.xref_set_key(page.xref, "Contents", f"{xref} 0 R")
    return fitz.open("pdf", doc.tobytes())


def _verdict(after: bytes, new: str = "alpha beta beta gamma", before: bytes = LINE + OTHER) -> set[str]:
    with _page(before) as a, _page(after) as b:
        failed, _facts = checks.compare(
            checks.picture(a[0]), checks.picture(b[0]), "alpha beta gamma", new, *RUNS, pages=(a[0], b[0]), edges=checks.path_edges(a[0])
        )
    return set(failed)


def _line(text: bytes, state: bytes = b"/F1 12 Tf 72 700 Td") -> bytes:
    return b"BT " + state + b" (" + text + b") Tj ET " + OTHER


def test_a_right_edit_passes_every_check() -> None:
    assert _verdict(_line(b"alpha beta beta gamma")) == set()


NEW = b"alpha beta beta gamma"
SABOTAGE = {
    "nothing_painted": LINE + OTHER,
    "text_wrong": _line(b"alpha beta bets gamma"),
    "neighbour_glyphs_changed": _line(NEW).replace(b"72 640", b"72.5 640"),
    "style_changed": _line(NEW, b"/F2 12 Tf 72 700 Td"),
    "letter_spacing_changed": _line(NEW, b"/F3 12 Tf 72 700 Td"),
    "first_glyph_moved": _line(NEW, b"/F1 12 Tf 73 700 Td"),
    "left_of_column": b"BT /F1 12 Tf 72 700 Td (alpha beta gamma) Tj -30 0 Td (beta) Tj ET " + OTHER,
    "off_page": b"BT /F1 12 Tf 72 700 Td (alpha beta gamma) Tj 215 0 Td (beta) Tj ET " + OTHER,
    "new_overlap": b"BT /F1 12 Tf 72 700 Td (alpha beta gamma) Tj 0 -60 Td (beta) Tj ET " + OTHER,
    "pixels_outside_changed": _line(NEW) + b"10 10 40 40 re f ",
    "still_glyph_pixels_changed": _line(NEW) + b"1 1 1 rg 74 701 4 4 re f ",
}


def test_every_check_has_a_counter_example() -> None:
    # These two need two lines, or two glyphs of one character: their own tests below.
    assert {*SABOTAGE, "off_baseline", "glyph_shape_changed"} == set(checks.CHECKS)


@pytest.mark.parametrize("name", sorted(SABOTAGE))
def test_every_check_fires_on_its_own_fault(name: str) -> None:
    assert name in _verdict(SABOTAGE[name])


def test_a_glyph_between_two_baselines_is_off_baseline() -> None:
    two = LINE + b"BT /F1 12 Tf 72 680 Td (delta) Tj ET "
    runs = ([*RUNS[0], (72.0, 105.0, 162.0)], [*RUNS[1], (72.0, 150.0, 105.0, 166.0)])
    bent = b"BT /F1 12 Tf 72 700 Td (alpha beta ) Tj 0 -3 Td 60 0 Td (beta gamma) Tj ET BT /F1 12 Tf 72 680 Td (delta) Tj ET "
    with _page(two) as a, _page(bent) as b:
        failed, _facts = checks.compare(checks.picture(a[0]), checks.picture(b[0]), "alpha beta gammadelta", "alpha beta beta gammadelta", *runs)
    assert "off_baseline" in failed


def test_a_word_gap_drawn_without_a_space_glyph_is_not_loose_spacing() -> None:
    """The pinned real cases caught this false alarm: a dropped word brought two others together across such a gap."""
    def line(*words: bytes) -> bytes:
        return b"BT /F1 12 Tf 72 700 Td [" + b" -300 ".join(b"(" + w + b")" for w in words) + b"] TJ ET "

    with _page(line(b"alpha", b"beta", b"gamma")) as a, _page(line(b"alpha", b"gamma")) as b:
        failed, facts = checks.compare(checks.picture(a[0]), checks.picture(b[0]), "alpha beta gamma", "alpha gamma", *RUNS)
    assert failed == [] and facts["spacing"] == 0


def test_a_second_glyph_of_one_character_is_not_a_changed_shape() -> None:
    """The pilot's false alarm: a font with two forms of one character, both already in the paragraph."""
    def mark(x: float, width: float) -> checks.Mark:
        return checks.Mark(97, 1, x, 142.0, (x, 130.0, x + width, 146.0), "F", 12.0, (), 0, (1.0, 0.0))

    raster = [fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 600, 600), False) for _ in range(2)]
    for pixmap, value in zip(raster, (255, 254)):
        pixmap.clear_with(value)
    before = checks.Picture([mark(72, 6), mark(80, 7)], raster[0])
    after = checks.Picture([mark(72, 6), mark(80, 7), mark(90, 6)], raster[1])
    failed, _facts = checks.compare(before, after, "aa", "aaa", *RUNS)
    assert "glyph_shape_changed" not in failed
    after.marks[-1] = mark(90, 6.5)
    assert "glyph_shape_changed" in checks.compare(before, after, "aa", "aaa", *RUNS)[0]


def test_a_superscript_in_mid_line_is_not_the_first_glyph() -> None:
    line = b"BT /F1 12 Tf 72 700 Td (alpha beta ) Tj /F1 7 Tf 4 Ts (2) Tj /F1 12 Tf 0 Ts ( gamma) Tj ET "
    moved = line.replace(b"beta ", b"beta beta ")
    runs = ([*RUNS[0], (120.0, 160.0, 138.0)], RUNS[1])
    with _page(line) as a, _page(moved) as b:
        failed, _facts = checks.compare(checks.picture(a[0]), checks.picture(b[0]), "alpha beta 2 gamma", "alpha beta beta 2 gamma", *runs)
    assert failed == []


@pytest.mark.parametrize(("state", "cover", "why"), [(b"3 Tr ", b"", "invisible"), (b"", b"1 1 1 rg 60 690 200 20 re f ", "covered")])
def test_an_edit_nobody_can_see_is_never_done(state: bytes, cover: bytes, why: str) -> None:
    pages = [_page(b"BT " + state + b"/F1 12 Tf 72 700 Td (" + text + b") Tj ET " + cover) for text in (b"alpha beta gamma", NEW)]
    failed, facts = checks.compare(*(checks.picture(d[0]) for d in pages), "alpha beta gamma", NEW.decode(), *RUNS)
    assert failed == ["nothing_painted"] and facts["hidden"] == why


def test_a_blank_box_is_told_from_a_painted_one() -> None:
    with _page(LINE) as doc:
        raster = checks.picture(doc[0]).raster
    assert checks.is_blank(raster, [(72, 300, 140, 316)]) and not checks.is_blank(raster, [(72, 130, 140, 146)])


def test_what_a_save_alone_changes_is_not_blamed_on_the_edit(controls, tmp_path, monkeypatch) -> None:
    """The second renderer, faked: ``a`` the source, ``b`` the edited file, ``c`` the source saved without the edit."""
    def shot(*spots: tuple[int, int, int, int]) -> fitz.Pixmap:
        pixmap = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 200, 200), False)
        pixmap.clear_with(255)
        for spot in spots:
            pixmap.set_rect(fitz.IRect(spot), (0, 0, 0))
        return pixmap

    old, new, far = (20, 20, 40, 40), (20, 20, 60, 40), (150, 150, 160, 160)
    folder, cases = controls
    case = funnel.Case(folder / cases["acrobat:on"]["path"], cases["acrobat:on"], tmp_path)
    box = [(10.0, 10.0, 30.0, 20.0)]  # points; the raster has two pixels a point
    for saved_plain, said in ((shot(old, far), "same"), (shot(old), "outside_changed")):
        shots = {"a": shot(old), "b": shot(new, far), "c": saved_plain}
        monkeypatch.setattr(case, "_poppler", lambda name, _source, shots=shots: shots[name])
        verdict = case._second_renderer(tmp_path / "saved.pdf", box, box, box)
        assert verdict["said"] == said and verdict["by_save"] == 100, verdict
    shots = {"a": shot(), "b": shot()}
    monkeypatch.setattr(case, "_poppler", lambda name, _source: shots[name])
    assert case._second_renderer(tmp_path / "saved.pdf", box, box, box) == {"said": "blind"}


def test_the_checks_do_not_ask_the_engine() -> None:
    tree = ast.parse((ROOT / "scripts/para_funnel/checks.py").read_text(encoding="utf-8"))
    names = {a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
    names |= {n.module or "" for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)}
    assert not [n for n in names if n.split(".")[0] == "model"]


# ------------------------------------------------------------------------------------------------- rules and accounting


def test_edits_are_reproducible_and_change_what_they_say() -> None:
    for text in (TEXT, "Alpha beta gamma delta epsilon zeta"):
        for kind in KINDS:
            new = edited(text, kind, "ab")
            assert new == edited(text, kind, "ab") and new is not None
            assert (len(compact(new)) < len(compact(text))) == (kind == "drop")
            assert new[:3] == text[:3]
    assert set(edited(TEXT, "novel", "ab") or "") - set(TEXT)
    assert edited("1 2", "repeat", "ab") is None


def test_the_split_is_fixed_before_any_result() -> None:
    assert len(split.seen()) == 507
    rows = [
        {"sha": f"{i:016x}", "path": f"t/{i}.pdf", "tree": "t", "status": "ok", "paras": [1], "producer": "Skia/PDF", "creator": ""}
        for i in range(30)
    ] + [{"sha": "f" * 16, "path": "v/a.pdf", "tree": "veraPDF-corpus-staging", "status": "ok", "paras": [1]}]
    natural = split.natural_rows(rows)
    assert len(natural) == 30 and {r["role"] for r in natural} == {split.HOLDOUT}
    first = [r["sha"] for r in split.stratified(natural, 5)]
    assert first == [r["sha"] for r in split.stratified(list(reversed(natural)), 5)] and len(first) == 5
    assert split.role(next(iter(split.seen()))) == split.TUNED


def test_a_report_refuses_missing_doubled_and_unknown_cases() -> None:
    cases = [{"key": "a"}, {"key": "b"}]
    assert [r["n"] for r in report.matched(cases, [{"key": "b", "n": 2}, {"key": "a", "n": 1}])] == [1, 2]
    for results in ([{"key": "a"}], [{"key": "a"}, {"key": "b"}, {"key": "b"}], [{"key": "a"}, {"key": "c"}]):
        with pytest.raises(SystemExit, match="differ"):
            report.matched(cases, results)


def test_a_score_against_tags_the_view_has_read_is_marked_circular() -> None:
    page = {"p": 0, "status": "ok", "tagged": True, "pairs": 1, "agree": {"1111": 1}, "same_partition": True, "ms_on": 1, "ms_off": 1}
    page["truth"] = {f"same:{view}:1": 1 for view in differential.VIEWS}
    text = report.grouping_tables([{"path": "a.pdf", "role": "tuned", "status": "ok", "pages": [page]}])
    status = {line.split(" | ")[1]: line.split(" | ")[2] for line in text.splitlines() if line.startswith("| tuned | ") and "計分" in line or "循環" in line}
    assert status == {"off": "可計分", "blind": "可計分", "on": "循環，不算證據", "u5": "循環，不算證據"}


def test_an_output_of_another_revision_is_not_continued(tmp_path) -> None:
    out = tmp_path / "o.jsonl"
    runner.fan_out(out, {"head": "a"}, [("k", lambda: {"end": "done"})], 1)
    calls: list[int] = []
    runner.fan_out(out, {"head": "a"}, [("k", lambda: calls.append(1) or {})], 1)
    assert calls == []
    with pytest.raises(SystemExit, match="other inputs"):
        runner.fan_out(out, {"head": "b"}, [], 1)


def test_a_hang_and_a_crash_stay_in_the_denominator(tmp_path) -> None:
    assert runner.child(["one-points", str(tmp_path / "none.pdf"), "x", "0"], 60)["end"] == "crash"
    assert runner.child(["one-points", str(tmp_path / "none.pdf"), "x", "0"], 0.01)["end"] == "timeout"


# --------------------------------------------------------------------------------------------------- the differential


def _compared(tmp_path: Path, **spec) -> dict:
    path = tmp_path / "page.pdf"
    with fx.build(fx.list_page(**spec)) as doc:
        doc.save(path)
    (page,) = differential.compare_file(path, [0])["pages"]
    return page


def test_the_differential_scores_the_product_on_tags_and_only_compares_without(tmp_path) -> None:
    tagged = _compared(tmp_path)
    assert tagged["status"] == "ok" and tagged["tagged"] and not tagged["same_partition"]
    truth = tagged["truth"]
    # Item 1 has three lines; the first also holds the number, which has a tag of its own, so that pair has no single owner.
    assert (truth["same:on:1"], truth["diff:on:0"], truth["mixed_owner"]) == (1, 3, 1), truth
    assert truth.get("same:on:0", 0) == truth.get("diff:on:1", 0) == 0
    assert truth.get("same:off:0", 0) + truth.get("diff:off:1", 0) > 0  # today's index is wrong on this page
    plain = _compared(tmp_path, tagged=False)
    assert not plain["tagged"] and not [k for k in plain["truth"] if ":" in k]
    assert sum(plain["agree"].values()) == plain["pairs"]


def test_the_differential_calls_the_product_not_a_model_of_it(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr("model.paragraph_grouping.regroup", MagicMock(side_effect=RuntimeError("asked")))
    assert _compared(tmp_path)["status"] == "error:RuntimeError"


# ----------------------------------------------------------------- one target failing leaves the other (flag on)


@pytest.mark.parametrize("broken", ["paragraph", "tier0"])
def test_a_failing_preview_target_leaves_the_other_one_working(monkeypatch, broken: str) -> None:
    controller = pdf_controller.PDFController.__new__(pdf_controller.PDFController)
    controller.model, controller.view = MagicMock(), MagicMock()
    controller.model.text_commit_settings = TextCommitSettings(preview="plan", paragraph_grouping=True)
    controller._text_commit_preview_coordinator = MagicMock()
    controller._plan_preview_session_key = controller._plan_preview_target = None
    monkeypatch.setattr(pdf_controller, "open_preview_session", MagicMock())
    found = MagicMock(text="a", whitespace_reconstructed=False)
    for name in ("tier0", "paragraph"):
        derive = MagicMock(side_effect=ValueError) if name == broken else MagicMock(return_value=found)
        monkeypatch.setattr(pdf_controller, f"derive_{name}_preview_target", derive)
    controller.on_text_edit_plan_preview_request({
        "session_key": "s", "page_idx": 0, "rect": (0, 0, 9, 9), "generation": 1, "clip_rect": (0, 0, 9, 9), "replacement_text": "b",
    })
    controller.view.apply_text_edit_plan_preview.assert_not_called()
    asked = controller._text_commit_preview_coordinator.request.call_args.kwargs
    assert asked["paragraph"] is (None if broken == "paragraph" else found)
    assert asked["paragraph_only"] is (broken == "tier0")
    assert asked["target_text"] == "a"


# ------------------------------------------------------------------------------- pinned cases of the real corpus

PINNED = json.loads((ROOT / "scripts/para_funnel/pinned.json").read_text(encoding="utf-8"))


def test_the_pinned_sample_holds_refusals_too() -> None:
    """No case fails since 2026-12-28; that the runner sees a failure is shown on the controls above."""
    ends = {row["end"].split(":")[0] for row in PINNED}
    assert {"done", "refused"} <= ends
    assert len({row["family"] for row in PINNED}) >= 15 and {row["role"] for row in PINNED} == {"tuned", "holdout"}
    assert all(split.role(row["sha"]) == row["role"] for row in PINNED)


@pytest.mark.needs_fixtures
def test_the_pinned_real_cases_end_as_recorded(monkeypatch) -> None:
    """Every case again, each in its own child.  A better end is a change too: look at it, then pin again."""
    corpus = ROOT / "test_files"
    if not all((corpus / row["path"]).is_file() for row in PINNED):
        pytest.skip("the public corpus is not on this machine")
    monkeypatch.delenv("PDF_EDITOR_PDFTOPPM", raising=False)
    with ThreadPoolExecutor(4) as pool:
        results = list(pool.map(lambda row: runner._one_case({k: v for k, v in row.items() if k != "end"}, corpus, 120), PINNED))
    assert all(r["source_kept"] for r in results)
    changed = {row["key"]: (row["end"], r["end"], r.get("failed")) for row, r in zip(PINNED, results) if r["end"] != row["end"]}
    assert changed == {}
