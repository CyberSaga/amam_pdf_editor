"""A missing glyph comes from a proven subset of the same face, or not at all."""
from __future__ import annotations

import io
import sys
from array import array
from pathlib import Path

import fitz
import pytest
from fontTools.ttLib import TTFont, newTable

ROOT = Path(__file__).resolve().parents[1]
for _path in (ROOT, ROOT / "test_scripts"):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))
import a2_paragraph_fixtures as fx  # noqa: E402
from a2_retypeset_harness import bind, edit  # noqa: E402

from model.text_commit.fonts import DocumentFontRegistry  # noqa: E402
from model.text_commit.paragraph_source import BindRefusal  # noqa: E402
from model.text_commit.retypeset import plan_retypeset  # noqa: E402
from model.text_commit.same_face import cut_from, face_name, read_face, same_face  # noqa: E402

SHOWN = "".join(sorted({c for line in (*fx.ITEM_1, *fx.ITEM_2) for c in line if ord(c) > 0x2000}))
KAI = "XYZABC+A2TestKai"
CHARS = {gid: char for char, gid in fx.GID.items()}


def _hinted(program: bytes, value: int, stack: int = 0) -> bytes:
    font = TTFont(io.BytesIO(program), recalcTimestamp=False)
    font["cvt "] = table = newTable("cvt ")
    table.values = array("h", [value, 7])
    font["maxp"].maxStackElements = stack
    out = io.BytesIO()
    font.save(out)
    return out.getvalue()


def _wider(program: bytes, char: str) -> bytes:
    font = TTFont(io.BytesIO(program), recalcTimestamp=False)
    name = f"g{fx.GID[char]:04d}"
    width, bearing = font["hmtx"][name]
    font["hmtx"][name] = (width + 1, bearing)
    out = io.BytesIO()
    font.save(out)
    return out.getvalue()


def _with_fonts(**fonts: tuple[str, str, bytes | None]) -> fitz.Document:
    """The list page with more fonts in its resources: ``name=(chars, base font, program)``."""
    doc = fx.build(fx.list_page())
    for resource, (chars, base, program) in fonts.items():
        xref = fx.add_type0(doc, chars, base, program)
        doc.xref_set_key(doc[0].xref, f"Resources/Font/{resource}", f"{xref} 0 R")
    return fitz.open("pdf", doc.tobytes(garbage=0))


def _proven(one: bytes, other: bytes, name: str = KAI) -> bool:
    with _with_fonts(F7=(SHOWN, "ABCDEF+A2TestKai", one), F8=(SHOWN, name, other)) as doc:
        fonts = DocumentFontRegistry(doc).page_capabilities(doc[0])
        a, b = read_face(doc, fonts["F7"]), read_face(doc, fonts["F8"])
        assert a is not None and b is not None
        proofs = same_face(a, b, CHARS), same_face(b, a, CHARS)
        assert proofs[0] == proofs[1]
        return proofs[0] is not None and proofs[0].covers("樣")


def test_two_subsets_of_one_face_are_proven() -> None:
    assert _proven(fx.face(SHOWN), fx.face(SHOWN[5:] + "樣"))


@pytest.mark.parametrize(
    "case", ["name", "outline", "width", "hinting", "limits", "too_little", "nothing_shared"]
)
def test_what_differs_or_stays_open_is_not_proven(case: str) -> None:
    one, other, name = fx.face(SHOWN), fx.face(SHOWN + "樣"), KAI
    if case == "name":
        name = "XYZABC+A2TestKaiBold"
    elif case == "outline":
        other = fx.face(SHOWN + "樣", bend=SHOWN[3])
    elif case == "width":
        other = _wider(other, SHOWN[3])
    elif case == "hinting":
        one, other = _hinted(one, 1), _hinted(other, 2)
    elif case == "limits":
        one, other = _hinted(one, 1), _hinted(other, 1, stack=9)
    elif case == "too_little":  # only 19 glyphs in common
        other = fx.face(SHOWN[:18] + "樣")
    else:
        one, other = _hinted(fx.face(SHOWN[:5]), 1), _hinted(fx.face(SHOWN[5:]), 1)
        one, other = _without_notdef(one), _without_notdef(other)
    assert not _proven(one, other, name)


def _without_notdef(program: bytes) -> bytes:
    from fontTools.ttLib.tables._g_l_y_f import Glyph

    font = TTFont(io.BytesIO(program), recalcTimestamp=False)
    font["glyf"][".notdef"] = Glyph()
    out = io.BytesIO()
    font.save(out)
    return out.getvalue()


def test_equal_hinting_does_not_make_a_few_shared_glyphs_enough() -> None:
    assert not _proven(_hinted(fx.face(SHOWN[:6]), 3), _hinted(fx.face(SHOWN[5:]), 3))
    assert _proven(_hinted(fx.face(SHOWN[:30]), 3), _hinted(fx.face(SHOWN[5:]), 3))


def test_a_script_is_proven_by_its_own_glyphs() -> None:
    """Thirty Chinese glyphs say nothing about the Latin ones."""
    with _with_fonts(
        F7=(SHOWN, KAI, fx.face(SHOWN + "AB")), F8=(SHOWN, KAI, fx.face(SHOWN + "BCD"))
    ) as doc:
        fonts = DocumentFontRegistry(doc).page_capabilities(doc[0])
        proof = same_face(*(read_face(doc, fonts[f]) for f in ("F7", "F8")), CHARS)
    assert proof is not None and proof.covers("樣") and not proof.covers("C")


def test_a_whole_face_holds_every_glyph_of_its_subset() -> None:
    with _with_fonts(
        F7=(SHOWN, KAI, fx.face(SHOWN)), F8=(SHOWN, KAI, fx.face(None)),
        F9=(SHOWN, KAI, fx.face(SHOWN[1:] + "樣")),
    ) as doc:
        fonts = DocumentFontRegistry(doc).page_capabilities(doc[0])
        subset, whole, partial = (read_face(doc, fonts[f]) for f in ("F7", "F8", "F9"))
    assert cut_from(subset, whole, CHARS) is not None
    assert cut_from(subset, partial, CHARS) is None  # all others alike, one is missing


def test_the_subset_tag_is_not_part_of_the_name() -> None:
    assert face_name("ABCDEF+A2TestKai") == face_name("/A2TestKai") == "A2TestKai"
    assert face_name("ABCDE+A2TestKai") == "ABCDE+A2TestKai"


# ------------------------------------------------------------- through the edit


def _refused(doc: fitz.Document, old: str, new: str) -> str:
    analysis, source = bind(doc, "1.")
    with pytest.raises(BindRefusal) as caught:
        plan_retypeset(
            doc, doc[0], DocumentFontRegistry(doc), analysis, source,
            source.target.text.replace(old, new),
        )
    return caught.value.reason


def test_a_missing_glyph_is_painted_from_the_other_subset_on_the_page() -> None:
    with _with_fonts(F9=(SHOWN + "樣", KAI, None)) as doc:
        before = doc.xref_object(doc[0].xref)
        done = edit(doc, "1.", "範本", "樣本")
        assert doc.xref_object(doc[0].xref) == before
        (typed,) = [g for g in done.plan.glyphs if g.source is None]
        assert (typed.text, typed.font) == ("樣", "F9")
        assert typed.advance == pytest.approx(14.04)
        # and the result is an ordinary paragraph: edit it again
        edit(doc, "1.", "樣本", "本樣")


def test_the_subset_that_shows_the_paragraph_is_used_first() -> None:
    with _with_fonts(F9=(SHOWN + "樣", KAI, None)) as doc:
        done = edit(doc, "1.", "設計送審", "設計檢查送審")
    assert {g.font for g in done.plan.glyphs if g.source is None} == {"F2"}


@pytest.mark.parametrize("fake", ["other_name", "forged_outline"])
def test_a_font_that_only_looks_the_same_supplies_nothing(fake: str) -> None:
    if fake == "other_name":
        font = (SHOWN + "樣", "XYZABC+A2TestMing", None)
    else:
        font = (SHOWN + "樣", KAI, fx.face(SHOWN + "樣", bend=SHOWN[3]))
    with _with_fonts(F9=font) as doc:
        assert _refused(doc, "範本", "樣本") == "glyph_unavailable"


def test_a_latin_letter_never_falls_back_to_the_chinese_font() -> None:
    """The paragraph's Latin font lacks it; the Chinese one has a letter form
    of its own.  Using that would change the font without a word."""
    with fx.build(
        fx.list_page(), cjk_chars=SHOWN + "六決議事項七說明Z", latin_chars="AC12. "
    ) as doc:
        assert _refused(doc, "請A標", "請AZ標") == "glyph_unavailable"
        # next to Chinese only, too: the paragraph's Latin is what counts
        assert _refused(doc, "範本", "範Z本") == "glyph_unavailable"


def test_alignment_bytes_are_not_a_difference() -> None:
    from model.text_commit.same_face import _alike

    assert _alike(b"\1\2\3", b"\1\2\3\0") and _alike(b"\1\2\3\0\0\0", b"\1\2\3")
    assert not _alike(b"\1\2\3", b"\1\2\3\4")
    assert not _alike(b"\1\2\3", b"\1\2\3\0\0\0\0")
