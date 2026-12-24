"""A4: the physical ``/AMAMOCR`` layer (model/ocr_layer.py), on plain documents: no session, no history.

The gate of the whole track is the first group: after a detach the page is the page it was, for the Tier 0 / Tier 1
fingerprint, for its own object text and for every page that shares an object with it.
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
from model.text_commit.inspect import page_fingerprint  # noqa: E402
from model.text_commit.transforms import insert_text_page_space  # noqa: E402
from utils.pdf_object_source import xref_object_exact  # noqa: E402

FONT = "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>"
BODY = b"BT /F1 12 Tf 72 700 Td (native line) Tj ET"


def insert(page: fitz.Page, item: tuple[str, str, float]):
    text, font, y = item
    insert_text_page_space(page, fitz.Point(72, y), text, fontname=font, fontsize=12, render_mode=3, rotate=0)
    return text, (72.0, y - 12, 200.0, y + 3)


def layer_for(doc: fitz.Document, index: int = 0, *items: tuple[str, str, float]) -> ocr_layer.OcrLayer:
    built = ocr_layer.build(doc, doc.page_xref(index), items or (("scanned words", "helv", 400.0),), insert)
    assert built is not None
    return built


def document(shape: str) -> fitz.Document:
    """Two pages; ``shape`` says where /Contents and /Resources live."""
    doc = fitz.open()
    font = doc.get_new_xref()
    doc.update_object(font, FONT)
    table = f"<< /Font << /F1 {font} 0 R >> >>"
    streams = []
    for _ in range(2):
        page = doc.new_page(width=595, height=842)
        xref = doc.get_new_xref()
        doc.update_object(xref, "<<>>")
        doc.update_stream(xref, BODY if shape != "unbalanced" else b"q 2 0 0 2 30 30 cm " + BODY)
        streams.append(xref)
        doc.xref_set_key(page.xref, "Contents", f"{xref} 0 R")
        doc.xref_set_key(page.xref, "Resources", table)
        del page
    pages = [doc.page_xref(i) for i in range(2)]
    if shape in ("shared", "shared-xobject"):
        res, arr = doc.get_new_xref(), doc.get_new_xref()
        extra = ""
        if shape == "shared-xobject":
            sub, form = doc.get_new_xref(), doc.get_new_xref()
            doc.update_object(form, "<< /Type /XObject /Subtype /Form /BBox [0 0 9 9] >>")
            doc.update_stream(form, b"0 0 9 9 re f")
            doc.update_object(sub, f"<< /{ocr_layer.MARK} {form} 0 R >>")  # the name we would like is taken
            extra = f" /XObject {sub} 0 R"
        doc.update_object(res, table[:-2] + extra + " >>")
        doc.update_object(arr, f"[{streams[0]} 0 R]")
        for xref in pages:
            doc.xref_set_key(xref, "Resources", f"{res} 0 R")
            doc.xref_set_key(xref, "Contents", f"{arr} 0 R")
    elif shape == "inherited":
        tree = int(doc.xref_get_key(pages[0], "Parent")[1].split()[0])
        doc.xref_set_key(tree, "Resources", table)
        for i, xref in enumerate(pages):
            text = f"<< /Type /Page /Parent {tree} 0 R /MediaBox [0 0 595 842] /Contents {streams[i]} 0 R >>"
            doc.update_object(xref, text)
    elif shape == "empty":
        tree = int(doc.xref_get_key(pages[0], "Parent")[1].split()[0])
        for xref in pages:
            doc.update_object(xref, f"<< /Type /Page /Parent {tree} 0 R /MediaBox [0 0 595 842] >>")
    out = fitz.open("pdf", doc.tobytes())
    doc.close()
    return out


SHAPES = ["direct", "shared", "shared-xobject", "inherited", "empty", "unbalanced"]


def facts(doc: fitz.Document) -> list[tuple[str, str, bytes]]:
    return [
        (page_fingerprint(doc, page), xref_object_exact(doc, page.xref), page.get_pixmap(dpi=40).samples)
        for page in doc
    ]


@pytest.mark.parametrize("shape", SHAPES)
def test_attach_then_detach_gives_back_the_exact_page(shape):
    doc = document(shape)
    before = facts(doc)
    page = doc[0]  # loaded before the write
    ref = ocr_layer.attach(doc, page.xref, layer_for(doc))
    assert len(page.search_for("scanned words")) == 1
    assert len(doc[1].search_for("scanned words")) == 0
    assert facts(doc)[1] == before[1]  # the other page, whatever it shares, was not touched
    assert page.get_pixmap(dpi=40).samples == before[0][2]
    assert ocr_layer.base_page_text(doc, page.xref) == before[0][1]  # and that was a read
    assert ocr_layer.find(doc, page.xref) == ref
    assert ocr_layer.detach(doc, page.xref) == ref
    assert facts(doc) == before
    assert ocr_layer.find(doc, page.xref) is None and ocr_layer.detach(doc, page.xref) is None


@pytest.mark.parametrize("shape", SHAPES)
def test_the_text_lands_where_the_plain_writer_puts_it(shape):
    doc, plain = document(shape), document("empty")
    insert(plain[0], ("scanned words", "helv", 400.0))
    ocr_layer.attach(doc, doc.page_xref(0), layer_for(doc))
    got, want = doc[0].search_for("scanned words"), plain[0].search_for("scanned words")
    assert len(got) == len(want) == 1 and abs(got[0] - want[0]) < 0.01


@pytest.mark.parametrize("shape", SHAPES)
def test_a_renumbering_save_keeps_the_layer_and_its_base(shape):
    doc = document(shape)
    base = doc[0].get_text(), doc[0].get_pixmap(dpi=40).samples
    layer = layer_for(doc)
    ocr_layer.attach(doc, doc.page_xref(0), layer)
    saved = fitz.open("pdf", doc.tobytes(garbage=4, deflate=True))
    page_xref = saved.page_xref(0)
    assert ocr_layer.read(saved, page_xref) == layer
    assert len(saved[0].search_for("scanned words")) == 1
    ocr_layer.detach(saved, page_xref)
    assert (saved[0].get_text(), saved[0].get_pixmap(dpi=40).samples) == base
    ocr_layer.attach(saved, page_xref, layer)
    assert len(saved[0].search_for("scanned words")) == 1


@pytest.mark.parametrize("shape", SHAPES)
def test_isolating_a_page_changes_only_who_owns_its_tables(shape):
    doc = document(shape)
    before = facts(doc)
    shares = shape in ("shared", "shared-xobject", "inherited")
    assert ocr_layer.isolate(doc, 0) is shares
    after = facts(doc)
    assert [(f[0], f[2]) for f in after] == [(b[0], b[2]) for b in before]  # Tier 0 / Tier 1 see the same page
    assert after[1] == before[1] and (after[0][1] == before[0][1]) is not shares
    assert ocr_layer.isolate(doc, 0) is False
    doc[0].insert_text((72, 600), "only here", fontname="tiro")
    assert "only here" in doc[0].get_text() and facts(doc)[1] == before[1]


CJK = [
    ("測試文字", "china-t", 200.0),
    ("こんにちは", "japan", 260.0),
    ("한글문서", "korea", 320.0),
    ("Invoice 42", "helv", 380.0),
]


def test_cjk_fonts_live_in_the_form_and_every_script_is_found():
    doc = document("shared")
    layer = layer_for(doc, 0, *CJK)
    before = doc[0].get_pixmap(dpi=40).samples
    ocr_layer.attach(doc, doc.page_xref(0), layer)
    for current in (doc, fitz.open("pdf", doc.tobytes(garbage=4, deflate=True))):
        for text, _font, _y in CJK:
            assert len(current[0].search_for(text)) == 1, text
            assert len(current[1].search_for(text)) == 0
        assert current[0].get_pixmap(dpi=40).samples == before
    assert "china-t" not in xref_object_exact(doc, int(doc.xref_get_key(doc.page_xref(1), "Resources")[1].split()[0]))


def test_a_write_that_came_in_while_attached_survives_the_detach():
    doc = document("shared")
    ocr_layer.attach(doc, doc.page_xref(0), layer_for(doc))
    doc[0].insert_text((72, 600), "late native", fontname="tiro")
    ocr_layer.detach(doc, doc.page_xref(0))
    text = doc[0].get_text()
    assert "late native" in text and "native line" in text and "scanned words" not in text
    assert "late native" not in doc[1].get_text()
    assert "tiro" not in xref_object_exact(doc, int(doc.xref_get_key(doc.page_xref(1), "Resources")[1].split()[0]))


def kept(doc: fitz.Document, index: int = 0) -> tuple[str, str]:
    """What the layer of the page keeps as the base /Contents and /Resources."""
    return marker(doc, ocr_layer.find(doc, doc.page_xref(index)).call_xref)


def marker(doc: fitz.Document, call_xref: int) -> tuple[str, str]:
    mu = fitz.mupdf
    link = mu.pdf_dict_gets(ocr_layer._load(ocr_layer._pdf(doc), call_xref), ocr_layer.MARK)
    out = []
    for key in ("Contents", "Resources"):
        value = mu.pdf_dict_gets(link, key)
        if not value.m_internal:
            out.append("null")
        elif mu.pdf_is_indirect(value):
            out.append(f"{mu.pdf_to_num(value)} {mu.pdf_to_gen(value)} R")
        else:
            out.append(bytes(mu.fz_buffer_extract_copy(fitz.JM_object_to_buffer(value, 1, 0))).decode("ascii"))
    return tuple(out)


@pytest.mark.parametrize("shape", SHAPES)
def test_a_layer_over_its_own_base_has_nothing_to_settle(shape):
    doc = document(shape)
    ocr_layer.attach(doc, doc.page_xref(0), layer_for(doc))
    before = facts(doc)
    assert ocr_layer.settle(doc, doc.page_xref(0)) is False and ocr_layer.settle(doc, doc.page_xref(1)) is False
    assert facts(doc) == before


@pytest.mark.parametrize("verifies", [True, False], ids=["ours", "digest-broken"])
@pytest.mark.parametrize("shape", ["direct", "shared", "shared-xobject", "inherited"])
def test_settling_lets_go_of_replaced_content_and_changes_nothing_else(shape, verifies):
    doc = document(shape)
    first, second = doc.page_xref(0), doc.page_xref(1)
    ref = ocr_layer.attach(doc, first, layer_for(doc))
    ocr_layer.attach(doc, second, layer_for(doc, 1))
    if not verifies:
        doc.update_stream(ref.form_xref, doc.xref_stream(ref.form_xref) + b" ")
    old = next(x for x in doc[0].get_contents() if x != ref.call_xref)
    new = doc.get_new_xref()
    doc.update_object(new, "<<>>")
    doc.update_stream(new, b"BT /F1 12 Tf 72 700 Td (native) Tj ET")
    doc.xref_set_key(first, "Contents", f"[{ref.call_xref} 0 R {new} 0 R]")
    look, sibling = doc[0].get_pixmap(dpi=60).samples, xref_object_exact(doc, second)
    resources = marker(doc, ref.call_xref)[1]
    text = doc[0].get_text()
    old_call = xref_object_exact(doc, ref.call_xref)
    assert f"{old} 0 R" in old_call or shape.startswith("shared")

    assert ocr_layer.settle(doc, first, floor=doc.xref_length() + 7) is True

    assert (doc[0].get_pixmap(dpi=60).samples, doc[0].get_text()) == (look, text)
    assert xref_object_exact(doc, second) == sibling
    assert ocr_layer.settle(doc, first) is False
    now = ocr_layer.find(doc, first)
    if verifies:
        assert now.call_xref > ref.call_xref + 7
        assert (now.form_xref, now.name, now.digest) == (ref.form_xref, ref.name, ref.digest)
        assert doc[0].get_contents() == [now.call_xref, new] and ocr_layer.read(doc, first) is not None
        assert kept(doc) == (f"[{new} 0 R]", resources)
        assert xref_object_exact(doc, ref.call_xref) == old_call
        ocr_layer.detach(doc, first)
        assert doc[0].get_contents() == [new] and "scanned" not in doc[0].get_text()
    else:  # not ours: it stays where it is, with the base values gone from its marker
        assert now is None and doc[0].get_contents() == [ref.call_xref, new]
        assert marker(doc, ref.call_xref) == ("null", "null")
        assert ocr_layer.detach(doc, first) is None and doc[0].get_text() == text


def test_an_unchanged_version_keeps_its_form_and_a_failed_attach_changes_nothing(monkeypatch):
    doc = document("direct")
    xref = doc.page_xref(0)
    layer = layer_for(doc)
    first = ocr_layer.attach(doc, xref, layer)
    ref = ocr_layer.detach(doc, xref)
    assert ocr_layer.attach(doc, xref, layer, reuse=ref).form_xref == first.form_xref
    with pytest.raises(ocr_layer.OcrLayerError):
        ocr_layer.attach(doc, xref, layer)
    ocr_layer.detach(doc, xref)
    before = xref_object_exact(doc, xref)
    real, calls = ocr_layer._put, []

    def failing(obj, key, value):
        calls.append(key)
        if len(calls) == 2:
            raise RuntimeError("injected")
        real(obj, key, value)

    monkeypatch.setattr(ocr_layer, "_put", failing)
    with pytest.raises(RuntimeError, match="injected"):
        ocr_layer.attach(doc, xref, layer)
    assert xref_object_exact(doc, xref) == before


def test_a_changed_layer_is_not_ours_and_other_boxes_do_not_move_the_text():
    doc = document("direct")
    xref = doc.page_xref(0)
    layer = layer_for(doc)
    ref = ocr_layer.attach(doc, xref, layer)
    doc.update_stream(ref.form_xref, layer.stream().replace(b"3 Tr", b"0 Tr"))
    assert ocr_layer.read(doc, xref) is None and ocr_layer.find(doc, xref) is None
    for box, unit in ((fitz.Rect(0, 0, 595, 842), 1), (fitz.Rect(30, 200, 400, 700), 1), (fitz.Rect(30, 200, 400, 700), 2)):
        other = document("direct")
        other[0].set_mediabox(box)
        other.xref_set_key(other.page_xref(0), "UserUnit", str(unit))
        ocr_layer.attach(other, other.page_xref(0), layer)
        assert ocr_layer.read(other, other.page_xref(0)) == layer
        hit = ocr_layer.to_user(other[0].search_for("scanned words")[0], ocr_layer.user_space(other[0]))
        assert abs(hit[0] - 72) < 0.01 and hit[1] < 442 < hit[3]  # written at y = 400 from the top of an 842 pt page
        assert layer.without([hit]) is None and layer.without([(hit[0], hit[3] + 5, hit[2], hit[3] + 20)]) is layer


def test_only_the_touched_spans_are_revoked():
    doc = document("direct")
    layer = layer_for(doc, 0, *CJK)
    assert layer.without([(0, 0, 10, 10)]) is layer
    kept = layer.without([(100, 842 - 256, 101, 842 - 255)])  # PDF user space: y runs upwards
    assert [s.text for s in kept.spans] == ["測試文字", "한글문서", "Invoice 42"] and kept.digest != layer.digest
    ocr_layer.attach(doc, doc.page_xref(0), kept)
    assert not doc[0].search_for("こんにちは") and doc[0].search_for("Invoice 42")
    assert layer.without([(0, 0, 595, 842)]) is None


def test_an_encrypted_document_keeps_a_readable_layer():
    plain = document("shared")
    data = plain.tobytes(encryption=fitz.PDF_ENCRYPT_AES_256, user_pw="u", owner_pw="o")
    doc = fitz.open("pdf", data)
    assert doc.authenticate("u")
    layer = layer_for(doc)
    before = facts(doc)
    ocr_layer.attach(doc, doc.page_xref(0), layer)
    again = fitz.open("pdf", doc.tobytes(encryption=fitz.PDF_ENCRYPT_KEEP))
    assert again.needs_pass and again.authenticate("u")
    assert ocr_layer.read(again, again.page_xref(0)) == layer
    ocr_layer.detach(doc, doc.page_xref(0))
    assert facts(doc) == before
