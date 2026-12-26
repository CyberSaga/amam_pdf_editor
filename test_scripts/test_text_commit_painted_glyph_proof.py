"""Glyph evidence for an unembedded simple font outside the attested families.

``FontCapability.missing_glyphs`` reports EVERY character missing for a simple font with no face, no built-in proof
and no attested family, so a word in such a font (the real ``issue18208.pdf``: unembedded ``/Calibri``, TrueType,
WinAnsi, ``/Widths``) refused even a pure deletion, ``EUR -> EU``, with ``encoding_failed``: the source string itself
did not pass the reverse-encoder check.  The planner now hands the encoder the codes the bound source show already
paints; for a font the document itself declares Latin text (unembedded, no subset tag, descriptor Nonsymbolic and not
Symbolic) a replacement may re-use those codes and nothing else.

Pinned here:

* positive: deleting or re-ordering characters the show already paints commits natively and re-uses the source font;
* negatives kept: a character the show does not paint, a quote slot under an encoding that is not quote-safe,
  non-ASCII, and a font the Tier 0 gate refuses all still refuse, and the content stream stays byte-identical;
* a font the document does NOT declare Latin text (no descriptor, no /Flags, Symbolic, a subset tag) refuses even a
  re-ordering of painted characters, exactly as ``test_text_commit_widths_hardening.py`` pins it;
* the attested-family list is not widened: without painted codes the capability answers exactly as before;
* a font WITH a face or a built-in proof ignores the painted codes (the program stays the authority).
"""

from __future__ import annotations

import hashlib
import sys
from dataclasses import replace
from pathlib import Path

import fitz
import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from model.edit_commands import EditTextResult  # noqa: E402
from model.pdf_model import PDFModel  # noqa: E402
from model.text_commit.dto import (  # noqa: E402
    CommitStatus,
    CommitTier,
    FontResourceAction,
    RejectReason,
)
from model.text_commit.engine import TieredCommitEngine  # noqa: E402
from model.text_commit.fonts import DocumentFontRegistry, FontCapability  # noqa: E402
from model.text_commit.plan import PlanRejection, PreparedEdit  # noqa: E402

TARGET = "EUR"
OTHER = "keep this line"
_RANGE = (32, 126)
_WIDTHS = {"E": 488.0, "U": 642.0, "R": 543.0, "X": 519.0}
_REAL_FILE = ROOT / "test_files" / "issue18208.pdf"
_REAL_SHA256 = "427714e62e608b35156adde2d7f376fd93a51b9db2dc0c096ea7014166d762e4"


def _widths_src() -> str:
    first, last = _RANGE
    return "[" + " ".join(f"{_WIDTHS.get(chr(code), 500.0):g}" for code in range(first, last + 1)) + "]"


def _doc(
    *,
    basefont: str = "Calibri",
    target: str = TARGET,
    descriptor: str | None = "/Flags 32",
    widths: bool = True,
) -> fitz.Document:
    """One page, two lines in ONE unembedded TrueType font: WinAnsi, /Widths, a descriptor with no font program
    (the shape of ``issue18208.pdf``'s /F0).  ``basefont`` picks an unattested (Calibri) or attested (Arial) family;
    ``descriptor`` is the descriptor's extra entries (``None``: no descriptor at all); ``widths=False`` drops /Widths."""
    doc = fitz.open()
    page = doc.new_page(width=595, height=842)
    content_xref = doc.get_new_xref()
    doc.update_object(content_xref, "<<>>")
    stream = f"BT /F1 12 Tf 72 700 Td ({target}) Tj ET BT /F1 12 Tf 72 660 Td ({OTHER}) Tj ET".encode("ascii")
    doc.update_stream(content_xref, stream)
    doc.xref_set_key(page.xref, "Contents", f"{content_xref} 0 R")
    entries = f"/Type /Font /Subtype /TrueType /BaseFont /{basefont} /Encoding /WinAnsiEncoding"
    if widths:
        entries += f" /FirstChar {_RANGE[0]} /LastChar {_RANGE[1]} /Widths {_widths_src()}"
    if descriptor is not None:
        descriptor_xref = doc.get_new_xref()
        doc.update_object(descriptor_xref, f"<< /Type /FontDescriptor /FontName /{basefont} {descriptor} >>")
        entries += f" /FontDescriptor {descriptor_xref} 0 R"
    font_xref = doc.get_new_xref()
    doc.update_object(font_xref, f"<< {entries} >>")
    doc.xref_set_key(page.xref, "Resources", f"<< /Font << /F1 {font_xref} 0 R >> >>")
    return doc


def _capability(doc: fitz.Document) -> FontCapability:
    capability = DocumentFontRegistry(doc).capability(doc[0], "F1")
    assert capability is not None
    return capability


def _span(page: fitz.Page, probe: str) -> dict:
    for block in page.get_text("dict")["blocks"]:
        for line in block.get("lines", []):
            for span in line["spans"]:
                if span["text"].strip() == probe:
                    return span
    raise AssertionError(f"span {probe!r} not found")


def _prepare(doc: fitz.Document, replacement: str, *, target: str = TARGET) -> PreparedEdit | PlanRejection:
    page = doc[0]
    span = _span(page, target)
    return TieredCommitEngine(doc, max_tier=1).prepare(
        page,
        target_text=target,
        replacement_text=replacement,
        expected_origin=tuple(span["origin"]),
        target_bbox=tuple(span["bbox"]),
    )


def _content(doc: fitz.Document) -> bytes:
    return b"".join(doc.xref_stream(xref) for xref in doc[0].get_contents())


# --- the capability ----------------------------------------------------------------------------------------------


def test_an_unattested_unembedded_font_still_proves_nothing_on_its_own():
    """The closed attested-family list is untouched: with no painted codes the answer is the old one."""
    capability = _capability(_doc())
    assert capability.face is None and capability.builtin_proof is None
    assert capability.embedded is False and capability.ascii_repertoire_attested is False
    assert capability.painted_codes_attested is True  # the descriptor says Nonsymbolic, not Symbolic
    assert capability.supports_simple_encoding and capability.tier0_reject_reason is None
    assert capability.advance_source == "widths"
    assert capability.missing_glyphs(TARGET) == TARGET
    assert capability.encode_simple(TARGET) is None
    assert capability.encode_simple("EU") is None


def test_painted_codes_prove_themselves_and_nothing_else():
    capability = _capability(_doc())
    painted = TARGET.encode("ascii")
    assert capability.encode_simple(TARGET, painted=painted) == b"EUR"
    assert capability.encode_simple("EU", painted=painted) == b"EU"
    assert capability.encode_simple("RUE", painted=painted) == b"RUE"
    assert capability.missing_glyphs("EUX", painted=painted) == "X"
    assert capability.encode_simple("EUX", painted=painted) is None
    assert capability.encode_simple("EU R", painted=painted) is None  # the show paints no space
    # Outside printable ASCII a byte value is not the character: a painted 0xE9 proves nothing about "é".
    assert capability.missing_glyphs("\u00e9", painted=bytes([0xE9])) == "\u00e9"
    assert capability.encode_simple("\u00e9", painted=bytes([0xE9])) is None


def test_painted_codes_do_not_override_the_other_encoder_conditions():
    capability = _capability(_doc())
    quoted = b"it's"
    assert capability.encoding == "WinAnsiEncoding"
    assert capability.encode_simple("it's", painted=quoted) == quoted  # WinAnsi is quote-safe
    unnamed = replace(capability, encoding="")
    assert unnamed.encode_simple("its", painted=quoted) == b"its"
    assert unnamed.encode_simple("it's", painted=quoted) is None  # quote slot under an unknown encoding
    refused = replace(capability, tier0_reject_reason=RejectReason.FONT_CUSTOM_DIFFERENCES)
    assert refused.encode_simple("EU", painted=b"EUR") is None
    not_simple = replace(capability, supports_simple_encoding=False)
    assert not_simple.encode_simple("EU", painted=b"EUR") is None
    undeclared = replace(capability, painted_codes_attested=False)
    assert undeclared.missing_glyphs("EU", painted=b"EUR") == "EU"
    assert undeclared.encode_simple("EU", painted=b"EUR") is None


class _EmptyFace:
    """A face that has no glyph at all."""

    def has_glyph(self, code: int) -> int:
        return 0


class _EmptyProof:
    """A built-in proof whose program reaches no glyph."""

    def present(self, code: int) -> bool:
        return False


def test_a_face_or_a_builtin_proof_stays_the_authority_over_painted_codes():
    capability = _capability(_doc())
    with_face = replace(capability, face=_EmptyFace())  # type: ignore[arg-type]
    assert with_face.missing_glyphs("EU", painted=b"EUR") == "EU"
    assert with_face.encode_simple("EU", painted=b"EUR") is None
    with_proof = replace(capability, builtin_proof=_EmptyProof())  # type: ignore[arg-type]
    assert with_proof.missing_glyphs("EU", painted=b"EUR") == "EU"
    assert with_proof.encode_simple("EU", painted=b"EUR") is None


# --- the planner and the engine ----------------------------------------------------------------------------------


@pytest.mark.parametrize("replacement", ["EU", "RUE", "E"])
def test_reusing_painted_characters_commits_with_the_source_font(replacement: str):
    doc = _doc()
    font_xrefs_before = sorted(font[0] for font in doc[0].get_fonts())
    other_before = _span(doc[0], OTHER)
    prepared = _prepare(doc, replacement)
    assert isinstance(prepared, PreparedEdit), prepared
    outcome = TieredCommitEngine(doc, max_tier=1).commit(prepared)
    assert outcome.status is CommitStatus.COMMITTED, outcome
    assert outcome.tier in (CommitTier.TIER0_LOSSLESS_STREAM_PATCH, CommitTier.TIER1_REBUILD_WITH_VALIDATED_FACE)
    assert [font.action for font in outcome.font_outcomes] == [FontResourceAction.SOURCE_RESOURCE_REUSED]
    assert outcome.font_outcomes[0].written_font_xref == outcome.font_outcomes[0].source_font_xref

    page = doc[0]
    edited = _span(page, replacement)
    assert (edited["font"], edited["size"]) == ("Calibri", 12.0)
    assert edited["origin"] == pytest.approx((72.0, 142.0))
    assert TARGET not in page.get_text()
    other_after = _span(page, OTHER)
    assert (other_after["font"], other_after["size"], other_after["origin"], other_after["bbox"]) == (
        other_before["font"],
        other_before["size"],
        other_before["origin"],
        other_before["bbox"],
    )
    assert sorted(font[0] for font in page.get_fonts()) == font_xrefs_before  # no font added or replaced


@pytest.mark.parametrize("replacement", ["EUX", "EURO", "eur", "EU R"])
def test_a_character_the_show_does_not_paint_is_still_refused(replacement: str):
    doc = _doc()
    before = _content(doc)
    rejection = _prepare(doc, replacement)
    assert isinstance(rejection, PlanRejection), rejection
    assert rejection.reason is RejectReason.ENCODING_FAILED
    assert _content(doc) == before
    assert _span(doc[0], TARGET)["text"].strip() == TARGET


@pytest.mark.parametrize(
    "variant",
    [
        {"descriptor": None},  # no descriptor: the document says nothing about the character set
        {"descriptor": ""},  # a descriptor with no /Flags
        {"descriptor": "/Flags 4"},  # Symbolic
        {"descriptor": "/Flags 36"},  # Symbolic and Nonsymbolic at once: contradictory, not an affirmation
        {"basefont": "ABCDEF+Calibri"},  # a subset tag with no embedded program
        {"basefont": "AcmeBarcode-Regular", "descriptor": None},  # the widths-hardening fixture's family
    ],
    ids=["no-descriptor", "no-flags", "symbolic", "symbolic-and-nonsymbolic", "subset-tag", "acme-barcode"],
)
def test_a_font_not_declared_latin_text_refuses_even_painted_characters(variant: dict):
    doc = _doc(**variant)
    capability = _capability(doc)
    assert capability.face is None and capability.painted_codes_attested is False
    assert capability.encode_simple("RUE", painted=b"EUR") is None
    before = _content(doc)
    for replacement in ("RUE", "EU"):
        rejection = _prepare(doc, replacement)
        assert isinstance(rejection, PlanRejection), rejection
        assert rejection.reason is RejectReason.ENCODING_FAILED
    assert _content(doc) == before


def test_painted_codes_do_not_stand_in_for_a_missing_width_table():
    """No /Widths and no face: nothing proves an advance, whatever the show paints."""
    doc = _doc(widths=False)
    capability = _capability(doc)
    assert capability.painted_codes_attested is True
    assert capability.tier0_reject_reason == RejectReason.FONT_FACE_UNAVAILABLE
    before = _content(doc)
    rejection = _prepare(doc, "EU")
    assert isinstance(rejection, PlanRejection), rejection
    assert rejection.reason == RejectReason.FONT_FACE_UNAVAILABLE
    assert _content(doc) == before


def test_an_attested_family_is_not_narrowed_to_the_painted_codes():
    """Arial is on the attested list: it may still type a character the show never painted."""
    doc = _doc(basefont="Arial")
    assert _capability(doc).ascii_repertoire_attested is True
    prepared = _prepare(doc, "EUX")
    assert isinstance(prepared, PreparedEdit), prepared
    outcome = TieredCommitEngine(doc, max_tier=1).commit(prepared)
    assert outcome.status is CommitStatus.COMMITTED, outcome
    assert _span(doc[0], "EUX")["font"] == "Arial"


# --- the model entry the UI calls --------------------------------------------------------------------------------


def _edit_through_model(path: Path, page_index: int, word: str, new_text: str) -> tuple[object, object, bytes, bytes]:
    """Click ``word`` in run mode and send the edit with the hit's own target fields, as the controller does."""
    model = PDFModel()
    model.open_pdf(str(path))
    try:
        page_num = page_index + 1
        model.ensure_page_index_built(page_num)
        model.set_text_target_mode("run")
        box = next(fitz.Rect(w[:4]) for w in model.doc[page_index].get_text("words") if w[4] == word)
        hit = model.get_text_info_at_point(page_num, fitz.Point((box.x0 + box.x1) / 2, (box.y0 + box.y1) / 2))
        assert hit is not None and hit.target_text == word, hit
        before = model.doc.tobytes()
        result = model.edit_text(
            page_num,
            fitz.Rect(hit.target_bbox),
            new_text,
            font=hit.font,
            size=float(hit.size),
            color=tuple(hit.color),
            original_text=hit.target_text,
            target_span_id=hit.target_span_id,
            target_mode=hit.target_mode,
            source_ref=hit.source_ref,
        )
        return result, model.last_commit_outcome, before, model.doc.tobytes()
    finally:
        model.close()


def _page_streams(data: bytes, page_index: int) -> list[bytes]:
    with fitz.open("pdf", data) as doc:
        return [doc.xref_stream(xref) for xref in doc[page_index].get_contents()]


def test_model_edit_deletes_a_painted_character_without_a_rebuild(tmp_path: Path):
    path = tmp_path / "unembedded.pdf"
    _doc().save(str(path))
    result, outcome, _before, after = _edit_through_model(path, 0, TARGET, "EU")
    assert result is EditTextResult.SUCCESS
    assert outcome is not None and outcome.status is CommitStatus.COMMITTED
    assert tuple(outcome.fallback_chain) == ()
    assert [font.action for font in outcome.font_outcomes] == [FontResourceAction.SOURCE_RESOURCE_REUSED]
    with fitz.open("pdf", after) as reopened:
        assert _span(reopened[0], "EU")["font"] == "Calibri"
        assert sorted({font[3] for font in reopened[0].get_fonts()}) == ["Calibri"]


def test_model_edit_typing_an_unpainted_character_is_refused_and_writes_nothing(tmp_path: Path):
    path = tmp_path / "unembedded.pdf"
    _doc().save(str(path))
    result, outcome, before, after = _edit_through_model(path, 0, TARGET, "EUX")
    assert result is EditTextResult.REJECTED
    assert outcome is not None and tuple(outcome.fallback_chain) == ("tier0:encoding_failed",)
    assert _page_streams(after, 0) == _page_streams(before, 0)


@pytest.mark.needs_fixtures
def test_real_file_issue18208_word_deletion_commits_natively(tmp_path: Path):
    """The acceptance cell ``text_matrix.word.issue18208`` at the model entry: ``EUR -> EU`` on the real page."""
    if not _REAL_FILE.is_file() or hashlib.sha256(_REAL_FILE.read_bytes()).hexdigest() != _REAL_SHA256:
        pytest.skip("test_files/issue18208.pdf (pdf.js corpus) is not on this machine")
    work = tmp_path / _REAL_FILE.name
    work.write_bytes(_REAL_FILE.read_bytes())
    result, outcome, before, after = _edit_through_model(work, 0, "EUR", "EU")
    assert result is EditTextResult.SUCCESS
    assert outcome is not None and outcome.status is CommitStatus.COMMITTED
    assert tuple(outcome.fallback_chain) == ()
    assert [font.action for font in outcome.font_outcomes] == [FontResourceAction.SOURCE_RESOURCE_REUSED]
    with fitz.open("pdf", before) as old, fitz.open("pdf", after) as new:
        assert sorted(font[:5] for font in new[0].get_fonts()) == sorted(font[:5] for font in old[0].get_fonts())
        span = _span(new[0], "EU")
        assert (span["font"], span["size"]) == ("Calibri", 8.0)
        assert span["origin"] == pytest.approx(_span(old[0], "EUR")["origin"])

    refused, refusal, before, after = _edit_through_model(work, 0, "EUR", "EUX")
    assert refused is EditTextResult.REJECTED
    assert refusal is not None and tuple(refusal.fallback_chain) == ("tier0:encoding_failed",)
    assert _page_streams(after, 0) == _page_streams(before, 0)
