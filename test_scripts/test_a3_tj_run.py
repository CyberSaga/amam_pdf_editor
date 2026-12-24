"""Lane A3, T16-4X S4: editing a ``TJ`` array that holds several strings.

Two shapes, both refused before 2026-12-24:

* pair kerning inside a word, ``[(T) 70 (ext edi) -3 (tor)] TJ``;
* word spaces drawn as kern gaps, ``[(Hello) -333 (World)] TJ``, which the page
  shows as ``Hello World`` although the show holds no space.

What must hold: strings and kerns the edit does not touch stay byte for byte,
everything painted after the show stays where it was, and the strings after the
edited one follow the new text.
"""
from __future__ import annotations

import dataclasses
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace

import fitz
import pytest

import model.text_commit.verify as verify_module
from model.text_block import TextBlockManager
from model.text_commit.dto import (
    SPLICE_KIND_STRING_TOKEN,
    SPLICE_KIND_TJ_RUN,
    CommitStatus,
    RejectReason,
)
from model.text_commit.engine import TieredCommitEngine
from model.text_commit.fonts import DocumentFontRegistry
from model.text_commit.inspect import bind_source_text, read_page_streams, replay_page
from model.text_commit.plan import PlanRejection, PreparedEdit
from model.text_commit.source_run import group_page_runs
from model.text_commit.tj_run import (
    TjRunFailure,
    TjRunPlan,
    align_gaps,
    kerns_between,
    plan_tj_run,
    split_gapped_edit,
    without_gaps,
)
from model.text_commit.glyph_boxes import tj_item_spans
from test_scripts.test_a3_second_edit import _box, _chars, _doc, _prepare, _stream
from test_scripts.type0_fixture_builder import build_identity_h_fixture, encode_cids

CORPUS = Path(__file__).resolve().parents[1] / "test_files" / "mozilla-pdf"
WORD = b"[(T) 70 (ext edi) -3 (tor)] TJ"
GAPS = b"[(One) -300 (tw) 9 (o) -300 (six)] TJ"
TAIL = b" /F1 9 Tf (          tail) Tj"


def _spans(operand: bytes):
    doc = _doc(operand)
    try:
        replayed = replay_page(doc, doc[0]).shows[0]
        stream = _stream(doc)
        spans = tj_item_spans(stream, replayed)
    finally:
        doc.close()
    assert spans is not None
    return stream, spans


# ---------------------------------------------------------------- which items an edit rewrites


@pytest.mark.parametrize(
    ("new", "pieces", "kept_kerns", "dropped"),
    [
        (b"Text editors", (b"tors",), 67.0, 0.0),  # the last item alone
        (b"Best editor", (b"B", b"est edi"), 67.0, 0.0),  # same length: every boundary and kern stays
        (b"Taxi rotide", (b"axi rot", b"ide"), 67.0, 0.0),
        (b"Tent maker", (b"ent maker",), 70.0, -3.0),  # other length: one string, the inner kern goes
    ],
)
def test_the_smallest_run_of_items_is_rewritten(new, pieces, kept_kerns, dropped) -> None:
    stream, spans = _spans(WORD)
    plan = plan_tj_run(stream, spans, new, code_bytes=1)
    assert isinstance(plan, TjRunPlan), plan
    assert plan.pieces == pieces
    assert plan.dropped_kern == dropped
    assert plan.result_kern == pytest.approx(kept_kerns)
    assert plan.source_kern == 67.0


def test_a_run_never_swallows_a_visible_gap_even_when_two_kerns_make_it() -> None:
    for gap in (b"-300", b"-90 -90", b"60 60", b"-90 () -90"):
        stream, spans = _spans(b"[(ab) " + gap + b" (cd)] TJ")
        refused = plan_tj_run(stream, spans, b"aXYZd", code_bytes=1)
        assert isinstance(refused, TjRunFailure), gap
        assert refused.reason == RejectReason.TJ_RUN_ALIGNMENT_UNPROVEN


def test_an_item_boundary_inside_a_two_byte_code_is_refused() -> None:
    stream, spans = _spans(b"[(abc) 5 (d)] TJ")
    refused = plan_tj_run(stream, spans, b"abcd", code_bytes=2)
    assert isinstance(refused, TjRunFailure)
    assert refused.reason == RejectReason.TJ_RUN_ALIGNMENT_UNPROVEN


def test_kerns_between_strings_are_summed_and_the_outer_ones_ignored() -> None:
    _, spans = _spans(b"[(a) -90 -90 (b) (c) 5 (d) -700] TJ")
    assert kerns_between(spans) == (-180.0, 0.0, 5.0)


# ---------------------------------------------------------------- spaces that are gaps


def test_gaps_are_found_only_where_the_page_shows_a_space_the_show_lacks() -> None:
    items, kerns = ("One", "tw", "o", "six"), (-333.0, 9.0, -333.0)
    assert align_gaps(items, kerns, "One two six") == ((3, 1), (7, 3))
    assert without_gaps("One two six", ((3, 1), (7, 3))) == "Onetwosix"
    assert align_gaps(items, kerns, "One tw o six") is None, "9 is not a gap"
    assert align_gaps(items, kerns, "One two six ") is None
    assert align_gaps(items, kerns, "One  two six") is None
    assert align_gaps(("One ", "two"), (-333.0,), "One two") == (), "the space is a real code"


@pytest.mark.parametrize(
    ("new", "written", "window"),
    [
        ("One too six", "Onetoosix", (1, 3)),
        ("Once two six", "Oncetwosix", (0, 1)),
        ("One two sixty", "Onetwosixty", (3, 4)),
        ("One two two six", "Onetwotwo six", (3, 4)),  # which "two" is new cannot be told, and need not be
    ],
)
def test_an_edit_is_mapped_to_the_strings_between_two_gaps(new, written, window) -> None:
    edit = split_gapped_edit("One two six", new, ((3, 1), (7, 3)), 4)
    assert not isinstance(edit, TjRunFailure), edit
    if new != "One two two six":
        assert (edit.replacement_text, edit.window) == (written, window)
    # Whatever the window, putting the gaps back must give the asked text.
    start = len("".join(("One", "tw", "o", "six")[: edit.window[0]]))
    grown = len(edit.replacement_text) - len("Onetwosix")
    stop = len("".join(("One", "tw", "o", "six")[: edit.window[1]])) + grown
    parts = [edit.replacement_text[:start], edit.replacement_text[start:stop], edit.replacement_text[stop:]]
    before = {0: "", 1: "One ", 3: "One two "}[edit.window[0]]
    after = {1: " two six", 3: " six", 4: ""}[edit.window[1]]
    assert before.replace(" ", "") == parts[0] and after.replace(" ", "") == parts[2]
    assert before + parts[1] + after == new


@pytest.mark.parametrize("new", ["Onetwo six", "One six", "Oxy six", "One two ", "One t s"])
def test_an_edit_across_a_gap_is_refused(new) -> None:
    refused = split_gapped_edit("One two six", new, ((3, 1), (7, 3)), 4)
    assert isinstance(refused, TjRunFailure)
    assert refused.reason == RejectReason.TJ_RUN_ALIGNMENT_UNPROVEN


# ---------------------------------------------------------------- on the page


@pytest.mark.parametrize("state", [b"", b"80 Tz", b"0.4 Tc 1.5 Tw"])
@pytest.mark.parametrize("rotate", [0, 90])
@pytest.mark.parametrize(
    ("array", "old", "new", "kept"),
    [
        (WORD, "Text editor", "Text editors", b"[(T) 70 (ext edi) -3 (tors) "),
        (WORD, "Text editor", "Tent maker", b"[(T) 70 (ent maker) "),
        (GAPS, "One two six", "Once two six", b"[(Once) -300 (tw) 9 (o) -300 (six) "),
        (GAPS, "One two six", "One tree six", b"[(One) -300 (tree) -300 (six) "),
        (GAPS, "One two six", "One two sixty", b"[(One) -300 (tw) 9 (o) -300 (sixty) "),
    ],
)
def test_the_edit_keeps_the_other_items_and_the_tail(array, old, new, kept, state, rotate) -> None:
    doc = _doc(array + TAIL, state=state, rotate=rotate)
    engine = TieredCommitEngine(doc)
    tail = _chars(doc[0], "tail")[0]["origin"]
    start = _chars(doc[0], old)[0]["origin"]
    prepared = _prepare(engine, doc, old, new)
    assert isinstance(prepared, PreparedEdit), prepared
    assert prepared.splice_kind == SPLICE_KIND_TJ_RUN
    outcome = engine.commit(prepared)
    assert outcome.status is CommitStatus.COMMITTED, outcome
    assert kept in _stream(doc)
    with fitz.open("pdf", doc.tobytes()) as reopened:
        assert _chars(reopened[0], "tail")[0]["origin"] == pytest.approx(tail, abs=1e-3)
        assert _chars(reopened[0], new)[0]["origin"] == pytest.approx(start, abs=1e-6)
        assert reopened[0].get_pixmap(dpi=96).samples == doc[0].get_pixmap(dpi=96).samples


def test_the_words_after_the_edited_one_follow_it_and_the_gap_keeps_its_width() -> None:
    doc = _doc(GAPS)
    engine = TieredCommitEngine(doc)

    def gap(text: str) -> float:
        chars = _chars(doc[0], text)
        at = text.rindex(" ")
        return chars[at + 1]["origin"][0] - chars[at - 1]["bbox"][2]

    before = gap("One two six")
    prepared = _prepare(engine, doc, "One two six", "One twenty six")
    assert isinstance(prepared, PreparedEdit), prepared
    assert engine.commit(prepared).status is CommitStatus.COMMITTED
    assert gap("One twenty six") == pytest.approx(before, abs=1e-3)


def test_an_equal_width_edit_inside_one_string_stays_at_tier_0() -> None:
    doc = _doc(b"[(20) 9 (26) -300 (July)] TJ")
    engine = TieredCommitEngine(doc)
    prepared = _prepare(engine, doc, "2026 July", "2031 July")
    assert isinstance(prepared, PreparedEdit), prepared
    assert prepared.splice_kind == SPLICE_KIND_STRING_TOKEN
    assert engine.commit(prepared).status is CommitStatus.COMMITTED
    assert b"[(20) 9 (31) -300 (July)] TJ" in _stream(doc)


@pytest.mark.parametrize("new", ["Onetwo six", "Oxy six"])
def test_a_page_edit_across_a_gap_is_refused_and_leaves_the_file_alone(new) -> None:
    doc = _doc(GAPS)
    before = _stream(doc)
    refused = _prepare(TieredCommitEngine(doc), doc, "One two six", new)
    assert isinstance(refused, PlanRejection), refused
    assert refused.reason == RejectReason.TJ_RUN_ALIGNMENT_UNPROVEN
    assert _stream(doc) == before


def test_a_gapped_line_and_the_same_line_written_out_are_two_candidates() -> None:
    """Without an origin the two cannot be told apart; with one, each binds its own show."""
    doc = _doc(GAPS + b" 0 -40 Td (One two six) Tj")
    registry = DocumentFontRegistry(doc)
    page = doc[0]
    both = bind_source_text(doc, page, target_text="One two six", expected_origin=None, registry=registry)
    assert both.reason == RejectReason.AMBIGUOUS_MATCH
    for y, gaps in ((100.0, ((3, 1), (7, 3))), (140.0, ())):
        bound = bind_source_text(
            doc, page, target_text="One two six", expected_origin=(40.0, y), registry=registry
        )
        assert bound.gaps == gaps


def test_a_type0_line_with_gaps_is_bound_and_edited() -> None:
    fixture = build_identity_h_fixture("Buffer Tank")
    doc = fixture.doc

    def code(text: str) -> bytes:
        return b"<" + encode_cids(text).hex().upper().encode() + b">"

    doc.update_stream(
        fixture.content_xref,
        b"BT /%s 12 Tf 1 0 0 1 72 700 Tm [%s -300 %s] TJ ET"
        % (fixture.resource_name.encode(), code("Buffer"), code("Tank")),
    )
    engine = TieredCommitEngine(doc)
    prepared = _prepare(engine, doc, "Buffer Tank", "Buffer Tanks")
    assert isinstance(prepared, PreparedEdit), prepared
    assert engine.commit(prepared).status is CommitStatus.COMMITTED
    assert b"[" + code("Buffer") + b" -300 " + code("Tanks") in doc.xref_stream(fixture.content_xref)
    assert doc[0].get_text().strip() == "Buffer Tanks"


# ---------------------------------------------------------------- which lines the editor may join


@pytest.mark.parametrize(
    ("array", "grouped"),
    [
        (WORD, "Text editor"),
        (GAPS, "One two six"),
        (b"[(ab) -300 (cd) -5 (ef gh)] TJ", "ab cdef gh"),
        (b"[(ab ) -300 (cd)] TJ", "ab cd"),  # the real space is the only one shown
        (b"[(ab\\240) -300 (cd)] TJ", None),  # one space here, two with another font
        (b"[(ab\tcd) 5 (ef)] TJ", None),  # the page shows a space, not a tab
        (b"[(ab) -90 -90 (cd)] TJ", None),  # 180: too near the point where MuPDF adds a space
        (b"[(ab) -90 () -90 (cd)] TJ", None),
        (b"[(ab) -150 (cd)] TJ", None),
        (b"[(ab) -900 (cd)] TJ", None),
        (b"[(ab) -300 ( cd)] TJ", None),  # MuPDF shows two spaces
        (b"[(ab) 300 (cd)] TJ", None),  # overprint
        (b"50 Tz [(ab) -300 (cd)] TJ", None),  # 0.15 em on the page
        (b"[0 (ab) 5 (cd)] TJ", None),
    ],
)
def test_a_line_is_joined_only_when_every_space_in_it_is_certain(array, grouped) -> None:
    doc = _doc(array)
    page = doc[0]
    index = TextBlockManager()
    index.rebuild_page(0, doc)
    groups = group_page_runs(doc, page, index.get_runs(0), registry=DocumentFontRegistry(doc))
    assert {group.text for group in groups.values()} == ({grouped} if grouped else set())
    if grouped:
        assert grouped == page.get_text().strip(), "the editor shows what the page shows"


# ---------------------------------------------------------------- the proof can fail


def test_the_commit_proof_refuses_an_altered_item_kern_or_boundary() -> None:
    doc = _doc(WORD)
    prepared = _prepare(TieredCommitEngine(doc), doc, "Text editor", "Best editor")
    assert isinstance(prepared, PreparedEdit), prepared
    pre, patch = _stream(doc), prepared.replacement
    payload = patch.replacement_bytes
    assert payload.startswith(b"(B) 70 (est edi) -3 (tor) ")

    def failure(raw: bytes):
        post = pre[: patch.start] + raw + pre[patch.end :]
        changed = dataclasses.replace(
            prepared, replacement=dataclasses.replace(patch, replacement_bytes=raw)
        )
        return verify_module._target_operator_failure(changed, {patch.stream_xref: post})

    assert failure(payload) is None
    for wrong in (
        payload.replace(b" 70 ", b" 71 "),  # a kept kern altered
        payload.replace(b" -3 ", b" "),  # a kept kern dropped
        payload.replace(b"(B) 70 (est edi)", b"(Best edi)"),  # a boundary dropped without its kern in K
    ):
        assert wrong != payload
        result = failure(wrong)
        assert result is not None, wrong
        assert result.reason == RejectReason.VERIFICATION_FAILED


def test_a_commit_that_alters_a_kept_string_is_rolled_back() -> None:
    doc = _doc(WORD)
    engine = TieredCommitEngine(doc)
    prepared = _prepare(engine, doc, "Text editor", "Best editor")
    assert isinstance(prepared, PreparedEdit), prepared
    before, patch = _stream(doc), prepared.replacement
    wrong = patch.replacement_bytes.replace(b"(tor)", b"(tar)")
    assert wrong != patch.replacement_bytes
    outcome = engine.commit(
        dataclasses.replace(prepared, replacement=dataclasses.replace(patch, replacement_bytes=wrong))
    )
    assert outcome.status is not CommitStatus.COMMITTED
    assert _stream(doc) == before


def test_a_span_list_that_changed_is_explained_by_glyphs_or_refused() -> None:
    """MuPDF regrouping spans is fine; a glyph that moved, vanished or appeared is not."""
    glyphs = (("a", 1.0, 2.0), ("b", 7.0, 2.0))
    pre = SimpleNamespace(nontarget_origins=((1.0, 2.0),), nontarget_glyphs=glyphs)
    regrouped = ((1.0, 2.0), (7.0, 2.0))
    check = verify_module._only_spans_regrouped
    assert check(pre, regrouped, glyphs)
    assert not check(pre, regrouped, (("a", 1.0, 2.0), ("b", 7.1, 2.0)))
    assert not check(pre, regrouped, glyphs[:1])
    assert not check(pre, (*regrouped, (9.0, 9.0)), glyphs), "a span start no character explains"
    assert not check(SimpleNamespace(nontarget_origins=(), nontarget_glyphs=None), regrouped, glyphs)


# ---------------------------------------------------------------- real files, two renderers


def _poppler(path: Path, page: int, out: Path) -> fitz.Pixmap:
    exe = shutil.which("pdftoppm")
    assert exe is not None
    number = str(page + 1)
    subprocess.run(
        [exe, "-cropbox", "-f", number, "-l", number, "-r", "96", "-png", "-singlefile", str(path), str(out)],
        check=True,
        capture_output=True,
        timeout=60,
    )
    return fitz.Pixmap(str(out) + ".png")


def _changed_rows(before: fitz.Pixmap, after: fitz.Pixmap) -> list[int]:
    assert (before.width, before.height, before.n) == (after.width, after.height, after.n)
    old, new, stride = before.samples, after.samples, before.stride
    return [
        y for y in range(before.height) if old[y * stride : (y + 1) * stride] != new[y * stride : (y + 1) * stride]
    ]


@pytest.mark.skipif(shutil.which("pdftoppm") is None, reason="Poppler is not installed")
@pytest.mark.parametrize(
    ("name", "old", "new"),
    [
        ("issue7544.pdf", "Testing PDF Conversion", "Testing PDFs Conversion"),
        ("issue9940.pdf", "Installation and Configuration", "Installation on Configuration"),
        ("bug1037816.pdf", None, None),
    ],
)
def test_a_real_line_with_gaps_changes_nothing_else_in_either_renderer(tmp_path: Path, name, old, new) -> None:
    source = CORPUS / name
    if not source.exists():
        pytest.skip("local corpus file absent")
    before = tmp_path / "before.pdf"
    shutil.copyfile(source, before)
    doc = fitz.open(before)
    page = doc[0]
    if old is None:
        old = next(
            span["text"]
            for block in page.get_text("dict")["blocks"]
            for line in block.get("lines", ())
            for span in line["spans"]
            if span["text"].startswith("Besluiten")
        )
        new = old.replace("2014", "2015")
    chars = _chars(page, old)
    engine = TieredCommitEngine(doc)
    prepared = engine.prepare(
        page,
        target_text=old,
        replacement_text=new,
        expected_origin=tuple(fitz.Point(chars[0]["origin"]) * page.rotation_matrix),
        target_bbox=_box(page, old),
    )
    assert isinstance(prepared, PreparedEdit), prepared
    assert prepared.binding.gaps, "the case must exercise spaces drawn as gaps"
    streams = dict(read_page_streams(doc, page))
    assert engine.commit(prepared).status is CommitStatus.COMMITTED
    after = tmp_path / "after.pdf"
    doc.save(after)
    doc.close()

    with fitz.open(before) as was, fitz.open(after) as now:
        assert new in now[0].get_text()
        for xref, data in read_page_streams(now, now[0]):
            if xref != prepared.replacement.stream_xref:
                assert data == streams[xref]
        rows = _changed_rows(was[0].get_pixmap(dpi=96), now[0].get_pixmap(dpi=96))
    poppler_rows = _changed_rows(
        _poppler(before, 0, tmp_path / "before"), _poppler(after, 0, tmp_path / "after")
    )
    scale = 96 / 72
    top, bottom = prepared.target_bbox_page[1] * scale - 3, prepared.target_bbox_page[3] * scale + 3
    for label, changed in (("mupdf", rows), ("poppler", poppler_rows)):
        assert changed, f"{label}: the edit is visible"
        assert top <= changed[0] and changed[-1] <= bottom, (label, changed[0], changed[-1], top, bottom)
