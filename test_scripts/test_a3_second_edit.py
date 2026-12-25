"""Lane A3: a show Tier 1 already edited can be edited again (TODOS 2026-11-04).

A width-changing edit writes ``[(new) K] TJ``.  The next one used to be refused
with ``tj_kern_in_tier1_range`` because a whole-operator transplant would have
deleted ``K``.  Now the string item alone is replaced by ``(newer) K2`` and the
old kern stays byte-identical, so the total advance is still the source's.
"""
from __future__ import annotations

import dataclasses
import hashlib
from pathlib import Path

import fitz
import pytest

import model.text_commit.verify as verify_module
from model.text_commit.dto import (
    SPLICE_KIND_TJ_RUN,
    CommitStatus,
    CommitTier,
    RejectReason,
)
from model.text_commit.engine import TieredCommitEngine
from model.text_commit.inspect import page_fingerprint, read_page_streams, replay_page
from model.text_commit.patch import apply_patchset, build_reversal_patchset
from model.text_commit.plan import PlanRejection, PreparedEdit
from model.text_commit.preview import (
    PlanPreviewRenderer,
    PlanPreviewRequest,
    open_preview_session,
)
from model.text_commit.transforms import page_visual_frame
from test_scripts import true_text_acceptance_helpers as helpers

ARTOFWAR = Path(__file__).resolve().parents[1] / "test_files" / "mozilla-pdf" / "artofwar.pdf"


def _doc(operand_and_tail: bytes, *, state: bytes = b"", rotate: int = 0) -> fitz.Document:
    doc = fitz.open()
    page = doc.new_page(width=400, height=300)
    font = doc.get_new_xref()
    doc.update_object(
        font,
        "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>",
    )
    doc.xref_set_key(page.xref, "Resources", f"<< /Font << /F1 {font} 0 R >> >>")
    content = doc.get_new_xref()
    doc.update_object(content, "<<>>")
    doc.update_stream(
        content, b"BT " + state + b" /F1 12 Tf 40 200 Td " + operand_and_tail + b" ET"
    )
    doc.xref_set_key(page.xref, "Contents", f"{content} 0 R")
    if rotate:
        page.set_rotation(rotate)
    return doc


def _chars(page: fitz.Page, probe: str) -> list[dict]:
    for block in page.get_text("rawdict")["blocks"]:
        for line in block.get("lines", ()):
            chars = [char for span in line["spans"] for char in span["chars"]]
            at = "".join(char["c"] for char in chars).find(probe)
            if at >= 0:
                return chars[at : at + len(probe)]
    raise AssertionError(f"{probe!r} is not on the page")


def _box(page: fitz.Page, probe: str) -> tuple[float, float, float, float]:
    rect = fitz.Rect()
    for char in _chars(page, probe):
        rect |= fitz.Rect(char["bbox"])
    rect = rect * page.rotation_matrix
    rect.normalize()
    return tuple(rect)


def _prepare(engine: TieredCommitEngine, doc: fitz.Document, old: str, new: str):
    page = doc[0]
    return engine.prepare(
        page,
        target_text=old,
        replacement_text=new,
        expected_origin=tuple(fitz.Point(_chars(page, old)[0]["origin"]) * page.rotation_matrix),
        target_bbox=_box(page, old),
    )


def _edit(engine: TieredCommitEngine, doc: fitz.Document, old: str, new: str) -> PreparedEdit:
    prepared = _prepare(engine, doc, old, new)
    assert isinstance(prepared, PreparedEdit), prepared
    outcome = engine.commit(prepared)
    assert outcome.status is CommitStatus.COMMITTED, outcome
    return prepared


def _stream(doc: fitz.Document) -> bytes:
    return doc.xref_stream(doc[0].get_contents()[0])


@pytest.mark.parametrize("state", [b"", b"80 Tz", b"0.4 Tc 1.5 Tw"])
@pytest.mark.parametrize("rotate", [0, 90, 270])
def test_three_edits_in_a_row_keep_the_neighbour_and_the_first_kern(state: bytes, rotate: int) -> None:
    doc = _doc(b"(Hello there you) Tj /F1 9 Tf (          tail) Tj", state=state, rotate=rotate)
    engine = TieredCommitEngine(doc)
    tail = _chars(doc[0], "tail")[0]["origin"]

    first = _edit(engine, doc, "Hello there you", "Hello you")
    assert first.tier is CommitTier.TIER1_REBUILD_WITH_VALIDATED_FACE
    first_stream = _stream(doc)
    first_kern = first.replacement.replacement_bytes.split(b") ")[1].split(b"]")[0]

    second = _edit(engine, doc, "Hello you", "Hello you 12")
    assert second.tier is CommitTier.TIER1_REBUILD_WITH_VALIDATED_FACE
    assert second.splice_kind == SPLICE_KIND_TJ_RUN
    assert second.replacement.expected_bytes == b"(Hello you)"
    assert b" " + first_kern + b"] TJ" in _stream(doc), "the first kern stays byte-identical"
    assert _chars(doc[0], "tail")[0]["origin"] == pytest.approx(tail, abs=1e-3)

    _edit(engine, doc, "Hello you 12", "Hi")
    assert first_kern in _stream(doc)
    assert _chars(doc[0], "tail")[0]["origin"] == pytest.approx(tail, abs=1e-3)
    assert _stream(doc) != first_stream
    assert len(replay_page(doc, doc[0]).shows) == 2

    reopened = fitz.open("pdf", doc.tobytes())
    assert "Hi" in reopened[0].get_text()
    assert _chars(reopened[0], "tail")[0]["origin"] == pytest.approx(tail, abs=1e-3)
    assert reopened[0].get_pixmap(dpi=96).samples == doc[0].get_pixmap(dpi=96).samples


def test_growing_back_into_the_gap_the_first_edit_left_is_measured_from_the_glyphs() -> None:
    """The kern is not ink: growth is computed from the string advance alone, never from string plus kern."""
    doc = _doc(b"(Hello there you) Tj")
    engine = TieredCommitEngine(doc)
    _edit(engine, doc, "Hello there you", "Hello")
    second = _prepare(engine, doc, "Hello", "Hello there")
    assert isinstance(second, PreparedEdit), second
    assert second.has_ink_growth
    assert second.source_advance == pytest.approx(27.336, abs=0.01)


def test_ink_in_the_gap_still_refuses_the_growing_second_edit() -> None:
    doc = _doc(b"(Hello there you) Tj")
    engine = TieredCommitEngine(doc)
    _edit(engine, doc, "Hello there you", "Hello")
    x1 = _box(doc[0], "Hello")[2]
    xref = doc[0].get_contents()[0]
    doc.update_stream(xref, _stream(doc) + b" q 0 0 0 rg %.2f 198 6 9 re f Q" % (x1 + 8))
    before = _stream(doc)
    refused = _prepare(engine, doc, "Hello", "Hello there")
    assert isinstance(refused, PlanRejection)
    assert refused.reason == RejectReason.GROWTH_REGION_NOT_BLANK
    assert _stream(doc) == before


def test_preview_and_commit_share_one_candidate_and_undo_redo_are_byte_exact() -> None:
    doc = _doc(b"[(Hello you) -2720.000000] TJ")
    page = doc[0]
    engine = TieredCommitEngine(doc)
    before = _stream(doc)
    streams, fingerprint = read_page_streams(doc, page), page_fingerprint(doc, page)
    prepared = _prepare(engine, doc, "Hello you", "Hello you 12")
    assert isinstance(prepared, PreparedEdit), prepared

    session = open_preview_session(doc, 0, "a3", max_tier=1)
    assert session is not None
    renderer = PlanPreviewRenderer(session)
    result = renderer.render(
        PlanPreviewRequest(
            session_key="a3",
            generation=1,
            target_text="Hello you",
            replacement_text="Hello you 12",
            expected_origin=tuple(_chars(page, "Hello you")[0]["origin"]),
            target_bbox=_box(page, "Hello you"),
            clip_rect=tuple(page.rect),
            render_scale=1.0,
        )
    )
    renderer.close()
    assert result.plan_token == prepared.token

    assert engine.commit(prepared).status is CommitStatus.COMMITTED
    after = _stream(doc)
    reversal = build_reversal_patchset(doc, doc[0], streams, fingerprint)
    assert reversal is not None
    forward, inverse = reversal
    apply_patchset(doc, doc[0], inverse)
    assert _stream(doc) == before
    apply_patchset(doc, doc[0], forward)
    assert _stream(doc) == after


# ---------------------------------------------------------------- the proof can fail


def _tampered(prepared: PreparedEdit, payload: bytes, **changes) -> PreparedEdit:
    return dataclasses.replace(
        prepared,
        replacement=dataclasses.replace(prepared.replacement, replacement_bytes=payload),
        **changes,
    )


def _operator_failure(doc: fitz.Document, prepared: PreparedEdit):
    pre = _stream(doc)
    patch = prepared.replacement
    assert hashlib.sha256(pre).hexdigest() == patch.expected_stream_digest
    post = pre[: patch.start] + patch.replacement_bytes + pre[patch.end :]
    return verify_module._target_operator_failure(prepared, {patch.stream_xref: post})


@pytest.mark.parametrize("source", [b"[(Hello you) -2720.000000] TJ", b"(Hello you) Tj"])
def test_a_dropped_or_altered_compensation_is_refused_by_the_operator_proof(source: bytes) -> None:
    """Both Tier 1 grammars: no neighbour is needed on the page for the proof to see a wrong kern."""
    doc = _doc(source)
    prepared = _prepare(TieredCommitEngine(doc), doc, "Hello you", "Hello you 12")
    assert isinstance(prepared, PreparedEdit), prepared
    assert _operator_failure(doc, prepared) is None
    payload = prepared.replacement.replacement_bytes
    kern = payload.split(b") ")[1].split(b"]")[0]
    for wrong in (
        payload.replace(b" " + kern, b""),
        payload.replace(kern, b"%.6f" % (float(kern) + 0.01)),
        payload.replace(kern, kern + b" 5"),
        payload.replace(b"12) ", b"12) (x) "),
        payload.replace(b"(Hello you 12) " + kern, kern + b" (Hello you 12)"),  # moves the text itself
    ):
        assert wrong != payload
        failure = _operator_failure(doc, _tampered(prepared, wrong))
        assert failure is not None, wrong
        assert failure.reason == RejectReason.VERIFICATION_FAILED


def test_the_run_proof_checks_its_range_before_its_payload() -> None:
    doc = _doc(b"[(Hello you) -2720.000000] TJ")
    prepared = _prepare(TieredCommitEngine(doc), doc, "Hello you", "Hello you 12")
    assert isinstance(prepared, PreparedEdit), prepared
    pre, patch = _stream(doc), prepared.replacement
    swallowed = pre.index(b"]", patch.end)  # the range that would delete the old kern
    wide = dataclasses.replace(
        prepared,
        replacement=dataclasses.replace(patch, end=swallowed, expected_bytes=pre[patch.start : swallowed]),
    )
    failure = _operator_failure(doc, wide)
    assert failure is not None and "range" in failure.detail
    mislabelled = dataclasses.replace(prepared, splice_kind="whole_operator")
    assert _operator_failure(doc, mislabelled) is not None


@pytest.mark.parametrize(
    ("kern", "reason"),
    [(b"1e400", RejectReason.MALFORMED_STREAM), (b"9" * 400, RejectReason.TJ_KERN_SUM_UNPROVEN)],
    ids=["exponent", "400-digits"],
)
def test_a_non_finite_kern_is_refused(kern: bytes, reason: str) -> None:
    doc = _doc(b"[(Hello you) " + kern + b"] TJ")
    before = _stream(doc)
    result = TieredCommitEngine(doc).prepare(
        doc[0], target_text="Hello you", replacement_text="Hello you 12", expected_origin=(40.0, 100.0)
    )
    assert isinstance(result, PlanRejection), result
    assert result.reason == reason
    assert _stream(doc) == before


@pytest.mark.skipif(not ARTOFWAR.exists(), reason="local corpus file absent")
def test_the_owner_case_artofwar_page_4_edits_twice_and_keeps_its_face(tmp_path: Path) -> None:
    source = fitz.open(ARTOFWAR)
    doc = fitz.open()
    doc = fitz.open("pdf", source.tobytes(encryption=fitz.PDF_ENCRYPT_KEEP))
    source.close()
    engine = TieredCommitEngine(doc)

    def edit(old: str, new: str) -> PreparedEdit:
        page = doc[4]
        chars = _chars(page, old)
        box = fitz.Rect()
        for char in chars:
            box |= fitz.Rect(char["bbox"])
        prepared = engine.prepare(
            page,
            target_text=old,
            replacement_text=new,
            expected_origin=tuple(chars[0]["origin"]),
            target_bbox=tuple(box),
        )
        assert isinstance(prepared, PreparedEdit), prepared
        assert engine.commit(prepared).status is CommitStatus.COMMITTED
        return prepared

    def face(probe: str) -> tuple[str, float]:
        for block in doc[4].get_text("dict")["blocks"]:
            for line in block.get("lines", ()):
                for span in line["spans"]:
                    if probe in span["text"]:
                        return span["font"], span["size"]
        raise AssertionError(probe)

    old = "The Puppet Press  www.puppetpress.com"
    before = face("Puppet Press")
    edit(old, "The Puppet www.puppetpress.com")
    second = edit("The Puppet www.puppetpress.com", "The Puppet www.puppetpress.com123")
    assert second.splice_kind == SPLICE_KIND_TJ_RUN
    edit("The Puppet www.puppetpress.com123", "The Puppet www.puppetpress.co")
    assert face("The Puppet") == before
    path = tmp_path / "saved.pdf"
    doc.save(path)
    with fitz.open(path) as reopened:
        assert "The Puppet www.puppetpress.co" in reopened[4].get_text()


# ------------------------------------------ foreign ink beside, not in, the growth zone


def _growing(extra: bytes, new: str = "Hello 1234") -> tuple[fitz.Document, object]:
    doc = _doc(b"(Hello) Tj ET " + extra + b" BT")
    page = doc[0]
    chars = _chars(page, "Hello")
    x0, _, x1, _ = _box(page, "Hello")
    baseline = chars[0]["origin"][1]
    prepared = TieredCommitEngine(doc).prepare(
        page,
        target_text="Hello",
        replacement_text=new,
        expected_origin=tuple(chars[0]["origin"]),
        target_bbox=(x0, baseline - 9.0, x1, baseline + 1.0),
    )
    return doc, prepared


UNDERLINE = b"q 0 0 0 rg 30 198 300 0.4 re f Q"  # 0.6 pt under the box, inside its 2 pt halo


def test_growing_above_an_underline_commits_and_leaves_the_line_alone() -> None:
    """The artofwar header: a rule just under the text used to refuse every wider edit."""
    doc, prepared = _growing(UNDERLINE)
    assert isinstance(prepared, PreparedEdit), prepared
    line = fitz.Rect(30, 101.4, 330, 102.2)
    before = doc[0].get_pixmap(dpi=96, clip=line).samples
    source = fitz.open("pdf", doc.tobytes())
    outcome = TieredCommitEngine(doc).commit(prepared)
    assert outcome.status is CommitStatus.COMMITTED
    assert "growth_margin_ink_unchanged" in outcome.verified_properties
    assert "growth_region_blank_pre_edit" not in outcome.verified_properties, "the margin was not blank"
    assert doc[0].get_pixmap(dpi=96, clip=line).samples == before

    def oracle(after: fitz.Document | None) -> str | None:
        return helpers.check_growth_zone_was_blank(
            source,
            0,
            replay_page(source, source[0]).shows[0],
            page_visual_frame(source[0]),
            prepared.target_bbox_page,
            prepared.effective_verify_bbox,
            prepared.source_advance,
            prepared=None,
            x_pre=0.0,
            k_inner=0.0,
            after_doc=after,
        )

    assert oracle(doc) is None, "the evidence oracle agrees with the product"
    assert "not uniform" in str(oracle(None)), "without the edited file nothing proves the rule untouched"
    damaged = fitz.open("pdf", doc.tobytes())
    xref = damaged[0].get_contents()[0]
    damaged.update_stream(xref, _stream(damaged) + b" q 1 0 0 rg 60 198 4 0.4 re f Q")
    assert "touches neighbouring ink" in str(oracle(damaged))


@pytest.mark.parametrize(
    ("extra", "new"),
    [
        (UNDERLINE, "Hello gypq"),  # descenders cross the line
        (UNDERLINE, "gypgy 1234"),  # ... under the OLD text, not under the growth
        (b"q 0 0 0 rg 30 190 300 8.4 re f Q", "gypgy 1234"),  # a thick bar painted over them
        # a pixel-aligned solid rule: a descender ending ON it changes no ink pixel
        (b"q 0 0 0 rg 30 194.25 300 3 re f Q", "Hello gypq"),
        (b"q 0 0 0 rg 90 199 1 6 re f Q", "Hello 1234"),  # ink inside the zone
        (b"q 0 0 0 rg 98.5 199 1 6 re f Q", "Hello 1234"),  # ink closer than 2 pt past its end
    ],
)
def test_ink_the_new_glyphs_touch_or_run_into_still_refuses(extra: bytes, new: str) -> None:
    doc, result = _growing(extra, new)
    before = _stream(doc)
    assert isinstance(result, PlanRejection), result
    assert result.reason == RejectReason.GROWTH_REGION_NOT_BLANK
    assert _stream(doc) == before
