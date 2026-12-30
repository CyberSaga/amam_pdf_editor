"""Where the paragraph tier ends and the one-line engine begins (flag on).

* an edit nobody would see is refused, by every tier, with its own reason;
* a paragraph that does not fit is offered to the one-line engine;
* a paragraph tier that breaks leaves the one-line preview working.
"""
from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

import fitz
import pytest

from model.edit_commands import EditTextResult
from model.pdf_model import PDFModel
from model.text_commit import preview, tier2r
from model.text_commit.dto import CommitTier, RejectReason, TextCommitSettings
from model.text_commit.verify import VerificationFailure
from test_scripts import a2_paragraph_fixtures as fx
from test_scripts.a2_retypeset_harness import _command, _objects, _open, _preview, _streams

ITEM = "1. " + "".join(fx.ITEM_1)
OWN = "Alpha beta gamma delta epsilon zeta eta."
FITS = OWN.replace(" eta.", " eta theta.")
#: Too wide for the column, and there is no room for a second line; still on the page.
WIDE = OWN.replace(" eta.", " eta theta iota kappa lambda.")
#: Past the edge of the page as well.
TOO_WIDE = OWN.replace(" eta.", " eta theta iota kappa lambda mu nu xi.")


@pytest.fixture
def closing():
    models: list[PDFModel] = []
    yield lambda model: models.append(model) or model
    for model in models:
        model.close()


def _lines(tmp_path: Path, *, on: bool = True, change=None) -> PDFModel:
    """One short line, and three longer ones close below it; one operator each."""
    path = tmp_path / f"lines{on}.pdf"
    with fitz.open() as doc:
        page = doc.new_page(width=300, height=400)
        page.insert_text((40, 100), OWN, fontsize=8, fontname="helv")
        for at in range(3):
            page.insert_text(
                (50, 114 + 14 * at), "Kappa lambda mu nu xi omicron pi rho sigma tau upsi.",
                fontsize=8, fontname="helv",
            )
        if change is not None:
            change(doc)
        doc.save(str(path))
    model = PDFModel(text_commit_settings=TextCommitSettings(paragraph_grouping=on))
    model.open_pdf(str(path))
    model.ensure_page_index_built(1)
    model.set_text_target_mode("paragraph")
    return model


# ------------------------------------------------------- an edit nobody would see


def _invisible(doc: fitz.Document) -> None:
    (xref,) = doc[0].get_contents()
    body = doc.xref_stream(xref)
    assert body.count(b" BT") > 5
    doc.update_stream(xref, body.replace(b" BT", b" BT 3 Tr"))


def _covered(doc: fitz.Document) -> None:
    (xref,) = doc[0].get_contents()
    doc.update_stream(xref, doc.xref_stream(xref) + b"\nq 0.8 g 0 0 596 843 re f Q")


@pytest.mark.parametrize("hide", [_invisible, _covered])
def test_an_edit_of_text_nobody_sees_is_refused_with_its_reason(closing, tmp_path, hide) -> None:
    model = closing(_open(tmp_path, change=hide))
    model.set_text_target_mode("paragraph")
    before = _objects(model)
    wanted = ITEM.replace("設計送審", "設計檢查送審")
    shown = _preview(model, wanted)
    assert (shown.plan_token, shown.reject_reason) == (None, RejectReason.EDIT_PAINTS_NOTHING)
    asked: list[object] = []
    command = _command(
        model, wanted, allow_rebuild=True, confirm_fallback=lambda chain: asked.append(chain) or True
    )
    assert command.execute() is False
    assert command.result is EditTextResult.REJECTED
    assert model.last_commit_outcome.degraded_reason == RejectReason.EDIT_PAINTS_NOTHING
    assert asked == [] and _objects(model) == before


def test_the_one_line_engine_does_not_take_what_nobody_would_see(closing, tmp_path, monkeypatch) -> None:
    model = closing(_lines(tmp_path))
    monkeypatch.setattr(tier2r, "verify", lambda *_a: RejectReason.EDIT_PAINTS_NOTHING)
    before = _streams(model)
    assert _preview(model, FITS, "Alpha").reject_reason == RejectReason.EDIT_PAINTS_NOTHING
    assert _command(model, FITS, "Alpha").execute() is False
    assert model.last_commit_outcome.degraded_reason == RejectReason.EDIT_PAINTS_NOTHING
    assert _streams(model) == before


def test_the_reason_is_in_words_and_offers_no_rebuild() -> None:
    from view.text_edit_reasons import rebuild_offered_for, rejection_reason_text

    code = str(RejectReason.EDIT_PAINTS_NOTHING)
    assert "看不見" in rejection_reason_text(code) and code not in rejection_reason_text(code)
    assert rebuild_offered_for(code) is False


# ------------------------------------------------------------------- it does not fit


def test_a_line_that_does_not_fit_is_edited_as_with_the_flag_off(closing, tmp_path) -> None:
    on, off = closing(_lines(tmp_path)), closing(_lines(tmp_path, on=False))
    before = _streams(on)
    shown = _preview(on, WIDE, "Alpha")
    assert shown.plan_token is not None and not tier2r.is_token(shown.plan_token), shown.reject_reason
    assert shown.shift_token is None
    on.cache_verified_candidate(shown.plan_token, shown.prepared)
    command = _command(on, WIDE, "Alpha", plan_token=shown.plan_token, requires_preview_token=True)
    on.command_manager.execute(command)
    assert command.result is EditTextResult.SUCCESS
    assert command.outcome.tier is CommitTier.TIER1_REBUILD_WITH_VALIDATED_FACE
    assert _command(off, WIDE, "Alpha").execute() is True
    assert _streams(on) == _streams(off) != before
    assert on.command_manager.undo() is True and _streams(on) == before


def test_without_a_preview_the_commit_hands_over_too(closing, tmp_path) -> None:
    model = closing(_lines(tmp_path))
    command = _command(model, WIDE, "Alpha")
    assert command.execute() is True
    assert command.outcome.tier is CommitTier.TIER1_REBUILD_WITH_VALIDATED_FACE


def test_when_neither_can_the_paragraph_reason_stands(closing, tmp_path) -> None:
    model = closing(_lines(tmp_path))
    before = _streams(model)
    shown = _preview(model, TOO_WIDE, "Alpha")
    assert (shown.plan_token, shown.reject_reason) == (None, RejectReason.REFLOW_DOES_NOT_FIT)
    asked: list[object] = []
    command = _command(
        model, TOO_WIDE, "Alpha", allow_rebuild=True,
        confirm_fallback=lambda chain: asked.append(chain) or True,
    )
    assert command.execute() is False
    assert model.last_commit_outcome.degraded_reason == RejectReason.REFLOW_DOES_NOT_FIT
    assert asked == [] and _streams(model) == before


def _clipped(doc: fitz.Document) -> None:
    """A cell without a border: the line is cut off 5 pt right of its end."""
    xref = doc[0].get_contents()[0]
    doc.update_stream(xref, b"q 30 285 170 30 re W n\n" + doc.xref_stream(xref) + b"\nQ")


def test_a_line_a_clip_would_cut_off_is_refused(closing, tmp_path) -> None:
    """The single-show tiers look for no clip, but cut-off text cannot be read back, so they refuse too."""
    model = closing(_lines(tmp_path, change=_clipped))
    before = _streams(model)
    shown = _preview(model, WIDE, "Alpha")
    assert (shown.plan_token, shown.reject_reason) == (None, RejectReason.REFLOW_DOES_NOT_FIT)
    assert _command(model, WIDE, "Alpha").execute() is False
    assert model.last_commit_outcome.degraded_reason == RejectReason.REFLOW_DOES_NOT_FIT
    assert _streams(model) == before


def test_a_clip_as_wide_as_the_page_hides_nothing(closing, tmp_path) -> None:
    def clip(doc: fitz.Document) -> None:
        xref = doc[0].get_contents()[0]
        doc.update_stream(xref, b"q 0 0 300 400 re W n\n" + doc.xref_stream(xref) + b"\nQ")

    assert _command(closing(_lines(tmp_path, change=clip)), WIDE, "Alpha").execute() is True


def _one_stream(doc: fitz.Document) -> None:
    """Paragraphs below can only be moved within one content stream."""
    first, *rest = doc[0].get_contents()
    doc.update_stream(first, b"\n".join(doc.xref_stream(x) for x in (first, *rest)))
    doc.xref_set_key(doc[0].xref, "Contents", f"{first} 0 R")


def _one_stream_and_a_note(doc: fitz.Document) -> None:
    _one_stream(doc)
    fx.add_bare_note(doc)
    doc.xref_set_key(next(doc[0].annots()).xref, "Rect", "[200 20 280 60]")


@pytest.mark.parametrize("change", [_one_stream, _one_stream_and_a_note])
def test_making_room_is_offered_after_the_one_line_try_was_taken_back(
    closing, tmp_path, monkeypatch, change
) -> None:
    """A note without an appearance reports another box after a write, until the page is drawn."""
    refuted = MagicMock(return_value=VerificationFailure(RejectReason.VERIFICATION_FAILED, "probe"))
    monkeypatch.setattr(preview, "verify_tier1_commit", refuted)
    shown = _preview(closing(_lines(tmp_path, change=change)), WIDE, "Alpha", earlier=[FITS])
    assert refuted.called and shown.reject_reason == RejectReason.REFLOW_DOES_NOT_FIT
    assert shown.shift_token.startswith(tier2r.SHIFT_PREFIX)


def test_making_room_is_still_offered_when_only_that_helps(closing, tmp_path) -> None:
    model = closing(_open(tmp_path))
    model.set_text_target_mode("paragraph")
    shown = _preview(model, ITEM.replace("設計送審", fx.GROW))
    assert (shown.plan_token, shown.reject_reason) == (None, RejectReason.REFLOW_DOES_NOT_FIT)
    assert shown.shift_token.startswith(tier2r.SHIFT_PREFIX)


def test_a_paragraph_that_fits_stays_with_the_paragraph_tier(closing, tmp_path) -> None:
    model = closing(_lines(tmp_path))
    assert tier2r.is_token(_preview(model, FITS, "Alpha").plan_token)


# ------------------------------------------------------------ the paragraph tier breaks


@pytest.mark.parametrize("where", ["prepare", "prove"])
def test_a_paragraph_error_in_the_worker_leaves_the_one_line_preview(
    closing, tmp_path, monkeypatch, where: str
) -> None:
    off = _preview_off(closing(_lines(tmp_path, on=False)))
    model = closing(_lines(tmp_path))
    monkeypatch.setattr(tier2r.PageSession, where, MagicMock(side_effect=KeyError("probe")))
    shown = _preview(model, FITS, "Alpha")
    assert shown.plan_token == off.plan_token and shown.png_bytes == off.png_bytes


def test_with_no_one_line_target_the_error_is_named_as_one(closing, tmp_path, monkeypatch) -> None:
    model = closing(_lines(tmp_path))
    monkeypatch.setattr(tier2r.PageSession, "prepare", MagicMock(side_effect=KeyError("probe")))
    assert _preview(model, FITS, "Alpha", single_target=False).reject_reason == "preview_error"


def _preview_off(model: PDFModel):
    return _preview(model, FITS, "Alpha", paragraph=False)


def test_a_paragraph_error_after_a_write_leaves_a_clean_scratch(closing, tmp_path, monkeypatch) -> None:
    """The raising call left its patch on the scratch: the one-line plan must not be made on that."""
    off = _preview_off(closing(_lines(tmp_path, on=False)))

    def dirty(self, _prepared, _look=None):
        for xref in self.page.get_contents():
            self._doc.update_stream(xref, b" ")
        raise KeyError("probe")

    monkeypatch.setattr(tier2r.PageSession, "prove", dirty)
    shown = _preview(closing(_lines(tmp_path)), FITS, "Alpha")
    assert shown.plan_token == off.plan_token and shown.png_bytes == off.png_bytes
