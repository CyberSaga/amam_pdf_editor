"""The U5 layout census: a positive control in the plan's reference shape, then one flipped condition at a time.

Without the control a census that says "0 % admitted" proves nothing: the tool itself could be the reason.
"""
from __future__ import annotations

import fitz
import pytest

from model.text_commit.replay import replay_page_streams
from scripts.layout_census.bodies import attach_replay, scan_streams
from scripts.layout_census.grouping import PageLines, hard_break, regroup
from scripts.layout_census.lines import Glyph, build_line, cluster_lines, column_measure, fullness, marker_class, odd_marker
from scripts.layout_census.measure import _satellites, even_pages, measure_file
from scripts.layout_census.report import family, render
from scripts.layout_census.spacing import alignment, break_kind, greedy_check, looks_justified, plan_justification

# One show in the shape of plan section 2: "/Span<</MCID n>>BDC q <clip> re W* n 0 g 0 G BT [Tc] Tf Tm TJ ET Q EMC".
REFERENCE = (
    b"/Span<</MCID %d/Lang(en-US)>>BDC q 0 0 612 792 re W* n 0 g 0 G BT .24 Tc /helv 14 Tf "
    b"1 0 0 1 %s %s Tm [(Alpha beta) -8 (gamma)]TJ ET Q EMC\n"
)


def _reference(x: float = 72, y: float = 700, mcid: int = 0) -> bytes:
    return REFERENCE % (mcid, b"%g" % x, b"%g" % y)


def _clauses(stream: bytes) -> list[set[str]]:
    scan = scan_streams([(1, stream)])
    attach_replay(scan, replay_page_streams([(1, stream)]))
    return [body.clauses for body in scan.bodies]


def test_the_reference_shape_is_rewritable() -> None:
    assert _clauses(_reference() + _reference(y=679, mcid=1)) == [set(), set()]


@pytest.mark.parametrize(
    ("old", "new", "expected"),
    [
        (b"1 0 0 1 72 700 Tm", b"72 700 Td", {"body:op_line_positioning", "body:show_without_own_Tm"}),
        (b"1 0 0 1 72 700 Tm", b"10 0 0 10 72 700 Tm", {"body:Tm_uniform_scale"}),
        (b"1 0 0 1 72 700 Tm", b"1 0 0 -1 72 700 Tm", {"body:Tm_y_flip"}),
        (b"]TJ ET", b"]TJ (more) Tj ET", {"body:show_without_own_Tm"}),
        (b"BT .24 Tc", b"BT 0 g .24 Tc", {"body:op_colour"}),
        (b"BT .24 Tc", b"BT /P <</MCID 9>>BDC EMC .24 Tc", {"body:op_marked_content"}),
        (b"0 g 0 G BT", b"/Cs1 cs 0 scn BT", {"scope:before_BT_colour_space"}),
        (b"0 g 0 G BT", b"/G1 gs BT", {"scope:before_BT_gs", "outer:gs_in_open_scope"}),
        (b"re W* n", b"re 1 1 5 5 re W* n", {"scope:before_BT_clip_other_form", "outer:clip_not_one_rectangle"}),
        (b"0 g 0 G BT", b"1 0 0 1 5 0 cm BT", {"scope:before_BT_cm", "outer:cm_in_open_scope", "ctm:translation"}),
        (b"ET Q", b"ET 0 0 5 5 re f Q", {"scope:operators_after_ET"}),
        (b"BT .24 Tc", b"BT .5 Tw .24 Tc", {"state:Tw_not_0"}),
        (b"BT .24 Tc", b"BT 90 Tz .24 Tc", {"state:Tz_not_100"}),
        (b"/helv 14 Tf", b"", {"body:no_Tf_before_show"}),
    ],
)
def test_one_flipped_condition_fails_exactly_its_clauses(old: bytes, new: bytes, expected: set[str]) -> None:
    stream = _reference()
    assert stream.count(old) == 1
    flipped, untouched = _clauses(stream.replace(old, new) + _reference(y=679, mcid=1))
    assert flipped == expected
    # "Tw 0" is inherited state: resetting nothing after the Q leaves the neighbour clean.
    assert untouched == set()


def test_a_second_text_object_disqualifies_both_and_page_level_text_has_no_scope() -> None:
    shared = b"q BT /helv 9 Tf 1 0 0 1 0 0 Tm (a)Tj ET BT /helv 9 Tf 1 0 0 1 0 9 Tm (b)Tj ET Q "
    first, second, bare = _clauses(shared + b"BT /helv 9 Tf 1 0 0 1 0 0 Tm (c)Tj ET")
    assert "scope:several_text_objects" in first and "scope:several_text_objects" in second
    assert bare == {"scope:no_enclosing_q"}


def _line(text: str, x: float, y: float, *, size: float = 10.0, gap: float | None = None, para: str = "p", advance: float = 5.0):
    """Glyphs of 5 pt advance (CJK: one em); ``gap`` set: word spaces are synthetic and that wide."""
    glyphs = []
    for c in text:
        width = size if ord(c) > 0x2E80 else advance
        if c == " " and gap is not None:
            glyphs.append(Glyph(c, x, x + gap, y, size, "F", synthetic=True))
            x += gap
            continue
        glyphs.append(Glyph(c, x, x + width, y, size, "F"))
        x += width
    line = build_line(glyphs, para, 0)
    assert line is not None
    return line


def _regroup(*paragraphs, owners: bool = False):
    lines = [line for paragraph in paragraphs for line in paragraph]
    today = {f"p{i}": list(paragraph) for i, paragraph in enumerate(paragraphs)}
    return regroup(PageLines(lines), today, set(), owners=owners, barrier=lambda _a, _b: False)


def test_marker_patterns_and_the_enumerators_they_miss() -> None:
    assert marker_class(_line("1. word", 0, 0)) == "digit"
    assert marker_class(_line("3.5 percent", 0, 0)) == "multi_level"
    assert marker_class(_line("五、標題", 0, 0)) is None
    assert odd_marker(_line("五、標題", 0, 0)) == "glued_cjk_enum"
    assert odd_marker(_line("– dash item", 0, 0)) == "symbol_U+2013"
    assert odd_marker(_line("plain words", 0, 0)) is None


def test_column_measure_needs_two_lines_that_agree() -> None:
    page = [_line("x" * 20, 0, 0), _line("x" * 20, 0, 12), _line("x" * 25, 0, 24)]
    assert column_measure(page[0], page) == pytest.approx(100.0)
    assert column_measure(page[0], page[1:]) is None
    assert fullness(page[0], page[1], 100.0) == "full"
    assert fullness(_line("xx", 0, 0), _line("ab cd", 0, 12), 100.0) == "short"


def test_a_fused_list_is_split_and_a_full_line_continues() -> None:
    items = [_line("1. " + "x" * 17, 0, 0), _line("2. " + "x" * 17, 0, 12)]
    assert _regroup(items).splits == {"sibling_marker": 1}
    prose = [[_line("x" * 20, 0, 0), _line("x" * 20, 0, 12)], [_line("x" * 20, 0, 24)]]
    merged = _regroup(*prose)
    assert merged.merges == 1 and len(merged.groups) == 1


def test_an_indented_paragraph_after_a_full_line_stays_fused() -> None:
    """The census finding for part A.2.c, pinned: both lines end at the margin, so "no shared right edge" is false."""
    fused = [_line("x" * 20, 0, 0), _line("x" * 20, 0, 12), _line("x" * 18, 10, 24), _line("x" * 20, 0, 36)]
    assert hard_break(PageLines(fused), fused, 1)
    assert _regroup(fused).splits == {}
    short = [fused[0], _line("x" * 9, 0, 12), *fused[2:]]
    assert _regroup(short).splits == {"indent_after_hard_break": 1}


def test_superscripts_become_lines_of_their_own_beyond_the_baseline_tolerance() -> None:
    host = _line("word", 0, 100).glyphs
    assert len(cluster_lines([*host, Glyph("2", 21, 24, 97.5, 6, "F")], "p", 0)) == 1
    assert len(cluster_lines([*host, Glyph("2", 21, 24, 96.0, 6, "F")], "p", 0)) == 2


def _justified(kern_gaps: bool) -> list:
    """Three full lines whose word gaps are 5, 7 and 9 pt, and a last line at 5 pt."""
    out = []
    for i, gap in enumerate((5.0, 7.0, 9.0, 5.0)):
        words = 5
        advance = (100.0 - 4 * gap) / (words * 3) if i < 3 else 5.0
        line = _line("abc abc abc abc abc", 0, 12.0 * i, gap=gap, advance=advance)
        if not kern_gaps:
            for g in line.glyphs:
                if g.space:
                    g.synthetic, g.x1 = False, g.x + 5.0
        out.append(line)
    return out


def test_kern_made_word_spaces_are_justified_text_the_plan_calls_ragged() -> None:
    kerned, glyphs = _justified(True), _justified(False)
    assert looks_justified(kerned) and looks_justified(glyphs)
    assert plan_justification(kerned) == (False, ["no_candidate_pair"])
    assert plan_justification(glyphs) == (True, [])
    ragged = [_line("x" * n, 0, 12.0 * i) for i, n in enumerate((20, 17, 19, 5))]
    assert not looks_justified(ragged)


def test_break_kinds_and_greedy_breaks() -> None:
    assert break_kind(_line("中文", 0, 0), _line("PDF", 0, 12)) == "cjk_latin_no_space"
    assert break_kind(_line("中文", 0, 0), _line("中文", 0, 12)) == "cjk_cjk"
    assert break_kind(_line("word ", 0, 0), _line("next", 0, 12)) == "space_glyph"
    assert break_kind(_line("hyphen-", 0, 0), _line("ated", 0, 12)) == "hyphen"
    lines = [_line("x" * 20, 0, 0), _line("x" * 9, 0, 12), _line("ab cd", 0, 24)]
    check = greedy_check(lines, justified=False)
    assert (check.breaks, check.early_as_spaced) == (2, 1)


def test_alignment_refuses_centred_and_admits_a_hanging_indent() -> None:
    centred = [_line("x" * 8, 30, 0), _line("x" * 20, 0, 12), _line("x" * 20, 0, 24)]
    assert alignment(centred, 30, False, ()) == (False, "centred")
    hanging = [_line("1. " + "x" * 17, 0, 0), _line("x" * 17, 15, 12)]
    assert alignment(hanging, 15, True, ()) == (True, "flush")
    assert alignment([_line("x" * 9, 5, 0), _line("x" * 9, 0, 12)], 5, False, ()) == (False, "two_lines_unproven")


def _tagged_pdf(path, streams: list[bytes]) -> None:
    """One page per stream; each page has two MCIDs owned by two /P elements."""
    doc = fitz.open()
    for stream in streams:
        page = doc.new_page()
        page.insert_text((10, 10), "x", fontname="helv")
        doc.update_stream(page.get_contents()[0], stream)
    root, tree = doc.get_new_xref(), doc.get_new_xref()
    nums = []
    for number, page in enumerate(doc):
        elements = []
        for mcid in (0, 1):
            element = doc.get_new_xref()
            doc.update_object(element, f"<</Type/StructElem/S/P/P {root} 0 R/Pg {page.xref} 0 R/K {mcid}>>")
            elements.append(f"{element} 0 R")
        doc.xref_set_key(page.xref, "StructParents", str(number))
        nums.append(f"{number} [{' '.join(elements)}]")
    doc.update_object(tree, f"<</Nums[{' '.join(nums)}]>>")
    doc.update_object(root, f"<</Type/StructTreeRoot/ParentTree {tree} 0 R>>")
    doc.xref_set_key(doc.pdf_catalog(), "StructTreeRoot", f"{root} 0 R")
    doc.save(path)
    doc.close()


def test_a_document_is_measured_end_to_end(tmp_path) -> None:
    target = tmp_path / "reference.pdf"
    good = _reference() + _reference(y=600, mcid=1)
    _tagged_pdf(target, [good, good.replace(b"1 0 0 1 72 600 Tm", b"2 0 0 2 72 600 Tm")])
    before = target.read_bytes()
    record = measure_file(target, page_cap=8)
    assert target.read_bytes() == before
    assert record["status"] == "ok" and record["tagged"]
    assert [page["bodies_ok"] for page in record["pages"]] == [2, 1]
    assert [page["pairs"].get("diff:000") for page in record["pages"]] == [1, 1]
    assert sorted(tuple(p["cl"]) for p in record["paras"]) == [(), (), (), ("body:Tm_uniform_scale",)]
    assert "Alpha" not in str(record)

    broken = tmp_path / "broken.pdf"
    broken.write_bytes(b"not a pdf")
    assert measure_file(broken, 8)["status"] in ("open_error", "no_pages")


def test_even_pages_spreads_over_the_document() -> None:
    assert even_pages(3, 8) == [0, 1, 2]
    assert even_pages(100, 4) == [0, 33, 66, 99]


def test_producer_families_and_the_report_denominators(tmp_path) -> None:
    assert family("Skia/PDF m144", "Mozilla/5.0 Chrome") == "chromium"
    assert family("Skia/PDF m103 Google Docs Renderer", "") == "google_docs"
    assert family("pdfTeX-1.40.21", "LaTeX with hyperref") == "tex"
    assert family("Adobe Acrobat Pro 22", "Adobe Acrobat Pro 22") == "acrobat_resave"
    assert family("Adobe PDF Library 15.0", "Adobe InDesign 15.0 (Windows)") == "indesign"
    assert family("macOS Version 14 Quartz PDFContext", "Pages") == "quartz"
    assert family("", "") == "unknown"
    target = tmp_path / "reference.pdf"
    _tagged_pdf(target, [_reference() + _reference(y=600, mcid=1)])
    rows = [
        {"path": "a", "sha": "1", "tree": "t", "size": 1, "page_cap": 8, **measure_file(target, 8)},
        {"path": "b", "sha": "1", "tree": "t", "size": 1, "page_cap": 8, "status": "duplicate"},
        {"path": "c", "sha": "2", "tree": "t", "size": 1, "page_cap": 8, "status": "timeout", "pages": [], "paras": []},
    ]
    text = render(rows)
    assert "| t | 3 | 1 | 0 | 0 | 1 | 0 | 0 | 1 |" in text


def test_a_superscript_inside_a_paragraph_makes_part_a_cut_it() -> None:
    """The raised glyph is its own D3 line, and the lines around it read as "indented, then back to the margin"."""
    raised = build_line([Glyph("2", 60, 63, 15.5, 6, "Body")], "p", 0)
    assert raised is not None
    host = [_line("x" * 20, 0, 0), raised, _line("x" * 20, 0, 20), _line("x" * 20, 0, 32)]
    cut = _regroup(host)
    assert cut.splits == {"indent_after_hard_break": 1}
    assert [len(group.lines) for group in cut.groups] == [1, 3]
    assert _regroup([host[0], *host[2:]]).splits == {}
    assert [line.size for line in _satellites(host)] == [6]


def test_a_flush_heading_stays_fused_with_the_body_under_it() -> None:
    """A.2.c needs a different start x, so a heading at the body's margin is not cut although its break is hard."""
    heading = _line("x" * 8, 0, 0)  # 60 pt of the 100 pt measure stay free
    body = [_line("xxxx " + "x" * 15, 0, 12), _line("x" * 20, 0, 24)]  # its first word needs 20 pt
    fused = [heading, *body]
    assert hard_break(PageLines(fused), fused, 0)
    assert _regroup(fused).splits == {}

    unbroken = [heading, _line("x" * 20, 0, 12), body[1]]  # a 100 pt word would not have fitted: no evidence of a break
    assert not hard_break(PageLines(unbroken), unbroken, 0)
    assert _regroup(unbroken).splits == {}

    indented = [heading, _line("xxxx " + "x" * 11, 20, 12), body[1]]  # control: the same heading over an indented body
    assert _regroup(indented).splits == {"indent_after_hard_break": 1}
