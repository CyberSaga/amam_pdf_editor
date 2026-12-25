"""U4 prototype: exchanging characters inside a form, glyph by glyph (kerned arrays, private encodings)."""

from __future__ import annotations

import sys
from pathlib import Path

import fitz
import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
for entry in (str(REPO_ROOT), str(REPO_ROOT / "test_scripts")):
    if entry not in sys.path:
        sys.path.insert(0, entry)

import form_oracles as oracle  # noqa: E402

from model.form_proto import fork, glyph_text, topology  # noqa: E402

HEAD = b"BT /F1 20 Tf 10 40 Td "
KERNED = b"[(AB) -120 (C) 35 (DAB) -400 (BC)] TJ ET"
EDITED = b"[(BA) -120 (C) 35 (DAB) -400 (BC)] TJ ET"
# a private encoding: code 1 is A, 2 is B, 3 is C, 4 is D; widths are Helvetica's own, B is given A's
FONT = (
    b"<</Type/Font/Subtype/Type1/BaseFont/Helvetica/FirstChar 1/LastChar 4/Widths[667 667 722 722]"
    b"/Encoding<</Type/Encoding/Differences[1/A/B/C/D]>>>>"
)


def _coded(content: bytes) -> bytes:
    """(ABCD) -> its private codes, inside string operands."""
    out, inside = bytearray(), False
    for byte in content:
        inside = byte == 0x28 or (inside and byte != 0x29)
        out += b"\\%03o" % (byte - 64) if inside and 65 <= byte <= 68 else bytes([byte])
    return bytes(out)


def _document(form: bytes, page: bytes = b"q 1.5 0 0 1.5 30 60 cm /Fm Do Q q 1 0 0 1 30 20 cm /Fm Do Q", extra: bytes = b"") -> bytes:
    bodies = [
        b"<</Type/Catalog/Pages 2 0 R>>", b"<</Type/Pages/Count 1/Kids[3 0 R]>>",
        b"<</Type/Page/Parent 2 0 R/MediaBox[0 0 400 200]/Contents 4 0 R/Resources<</XObject<</Fm 5 0 R/New 7 0 R>>/Font<</F1 6 0 R>>>>>>",
        b"<</Length %d>>stream\n" % len(page) + page + b"\nendstream",
        b"", FONT, b"",
    ]
    head = b"<</Type/XObject/Subtype/Form/BBox[0 0 200 80]/Resources<</Font<</F1 6 0 R>>%b>>/Length %d>>stream\n"
    bodies[4] = head % (extra, len(form)) + form + b"\nendstream"
    new = form.replace(_coded(KERNED), _coded(EDITED))
    bodies[6] = head % (extra, len(new)) + new + b"\nendstream"
    out, offsets = bytearray(b"%PDF-1.7\n"), []
    for number, body in enumerate(bodies, 1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % number + body + b"\nendobj\n"
    start = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(bodies) + 1) + b"".join(b"%010d 00000 n \n" % o for o in offsets)
    return bytes(out + b"trailer\n<</Size %d/Root 1 0 R>>\nstartxref\n%d\n%%%%EOF\n" % (len(bodies) + 1, start))


FORM = _coded(HEAD + KERNED)
FIRST = (30 + 1.5 * 10, 200 - (60 + 1.5 * 40))  # visual origin of the first glyph of the first occurrence


def _read(data: bytes) -> tuple[fitz.Document, topology.Occurrence, glyph_text.FormText]:
    doc = fitz.open("pdf", data)
    occurrence = topology.walk_page(doc, 0).occurrences[0]
    return doc, occurrence, glyph_text.read_form_text(doc, occurrence)


def _refused(form: bytes, target: str, replacement: str, code: str, **options) -> None:
    _, _, text = _read(_document(form, **options))
    with pytest.raises(fork.FormEditRefused) as caught:
        glyph_text.plan_exchange(text, target, replacement, FIRST)
    assert caught.value.code == code, caught.value


def test_a_kerned_array_in_a_private_encoding_is_edited_at_one_occurrence(tmp_path):
    before = _document(FORM)
    doc, occurrence, text = _read(before)
    plan = glyph_text.plan_exchange(text, "ABCDAB BC", "BACDAB BC", FIRST)
    assert plan.new_form == _coded(HEAD + EDITED)
    assert plan.changed == 2
    fork.fork_occurrence(doc, occurrence, plan.new_form)
    got = doc.tobytes(no_new_id=True)
    want = _document(FORM, page=b"q 1.5 0 0 1.5 30 60 cm /New Do Q q 1 0 0 1 30 20 cm /Fm Do Q")
    pages = [oracle.render_both(data, tmp_path) for data in (before, got, want)]
    for name in pages[0]:
        old, new, expected = (rendered[name][0] for rendered in pages)
        assert oracle.worst(new, expected) == 0, name
        touched = oracle.changed(old, new)
        assert touched.any(), name
        for box in plan.boxes:
            touched = oracle.outside(touched, box, 1.0)
        assert not touched.any(), name
    words = fitz.open("pdf", got)[0].get_text().split()
    assert "".join(words) == "BACDABBCABCDABBC"


@pytest.mark.parametrize("degrees", [90, 180, 270])
def test_a_turned_page_binds_and_changes_the_same_bytes(degrees):
    x, y = FIRST  # on the 400 x 200 page before it is turned
    origin = {90: (200 - y, x), 180: (400 - x, 200 - y), 270: (y, 400 - x)}[degrees]
    doc = fitz.open("pdf", _document(FORM))
    doc[0].set_rotation(degrees)
    _, _, text = _read(doc.tobytes())
    assert glyph_text.plan_exchange(text, "ABCDAB BC", "BACDAB BC", origin).new_form == _coded(HEAD + EDITED)


def test_only_the_changed_string_item_is_rewritten():
    _, _, text = _read(_document(_coded(HEAD + b"[<0102> -120 (C)] TJ ET")))
    assert glyph_text.plan_exchange(text, "ABC", "BAC", FIRST).new_form == _coded(HEAD + b"[<0201> -120 (C)] TJ ET")


def test_what_the_document_does_not_prove_is_refused():
    _refused(FORM, "ABC", "AB", "length_changed")
    _refused(FORM, "ABCDAB BC", "ABCDABB C", "length_changed")
    _refused(FORM, "ABC", "ABC", "no_change")
    _refused(FORM, "ABC", "AZC", "no_code_for_character")
    _refused(FORM, "ABC", "CBC", "advance_changed")  # a C is wider than an A
    _refused(FORM, "ABD", "BAD", "target_not_bound")
    _refused(FORM, "BCD", "CBD", "target_not_bound")  # not at the origin
    _refused(FORM.replace(b"/F1 20 Tf", b"/F1 20 Tf 7 Tr"), "ABC", "BAC", "render_mode")


def test_a_second_painting_of_the_character_is_refused():
    _refused(FORM + b" " + FORM, "ABC", "BAC", "painted_twice")
    shadow = FORM.replace(b"10 40 Td", b"10.5 39.5 Td")
    _refused(FORM + b" " + shadow, "ABC", "BAC", "painted_twice")
    over = b"q 1.5 0 0 1.5 30 60 cm /Fm Do Q q 1.5 0 0 1.5 30.6 60 cm /Fm Do Q"
    _refused(FORM, "ABC", "BAC", "painted_twice", page=over)


@pytest.mark.parametrize("opening, properties, admitted", [
    (b"/Artifact BMC ", b"", True),
    (b"/PlacedPDF /P0 BDC ", b"/Properties<</P0<</Metadata 5 0 R>>>>", True),
    (b"/PlacedPDF /P0 BDC ", b"", False),  # the name leads nowhere
    (b"/Span /P0 BDC ", b"/Properties<</P0<</ActualText(ABC)>>>>", False),
    (b"/Span <</ActualText(ABC)>> BDC ", b"", False),
    (b"/P <</MCID 0>> BDC ", b"", False),
])
def test_marked_content_that_may_restate_the_text_is_refused(opening, properties, admitted):
    form = opening + FORM + b" EMC"
    if admitted:
        _, _, text = _read(_document(form, extra=properties))
        assert glyph_text.plan_exchange(text, "ABC", "BAC", FIRST).changed == 2
    else:
        _refused(form, "ABC", "BAC", "marked_content", extra=properties)
