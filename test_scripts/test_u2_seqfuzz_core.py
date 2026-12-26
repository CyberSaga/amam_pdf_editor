"""U2 sequence fuzzer, the pure half: generator, delta debugging and the reference model.  Every rule of the reference
model is shown to fire on a made-up defect: a fuzzer whose oracle cannot fail proves nothing."""
from __future__ import annotations

import os
import subprocess
import sys
from dataclasses import replace
from pathlib import Path

import numpy as np
import pytest

from scripts.run_sequence_fuzz import _summary
from scripts.seqfuzz import ops as ops_mod
from scripts.seqfuzz import runner
from scripts.seqfuzz import winproc
from scripts.seqfuzz import driver as driver_mod
from scripts.seqfuzz.driver import MARK_RESTYLE, MARK_STYLE, Driver, _digest, lock_changes, pen_width, raised_in_product, raw_encryption, room_for, turned
from scripts.seqfuzz.fidelity import Look, look_changes
from scripts.seqfuzz.known import known
from scripts.seqfuzz.ops import KINDS, Op, op
from scripts.seqfuzz.refmodel import Mark, Obs, Outcome, PageObs, Reference, Violation, Word, changed_pixels, copy_differs, mark_of, misdrawn
from scripts.seqfuzz.runner import signature
from scripts.seqfuzz.shrink import shrink

# ---------------------------------------------------------------------------- generator


def test_a_seed_gives_one_sequence_and_it_survives_json():
    a = ops_mod.generate(7, 40, pages=2)
    assert a == ops_mod.generate(7, 40, pages=2) != ops_mod.generate(8, 40, pages=2)
    assert ops_mod.loads(ops_mod.dumps(a)) == a == [ops_mod.parse(o.label()) for o in a]
    assert {o.kind for s in range(20) for o in ops_mod.generate(s, 40, pages=2)} == set(KINDS)
    assert all(o.page == 0 and o.pick == 0.0 for o in a if o.kind in ops_mod.UNTARGETED)


def test_an_unknown_operation_or_variant_is_refused():
    with pytest.raises(ValueError):
        Op("format_disk")
    with pytest.raises(ValueError):
        Op("undo", variant="twice")


# ---------------------------------------------------------------------------- shrinking


def _noise(n: int) -> list[Op]:
    return ops_mod.generate(3, n, pages=3, kinds=("rotate", "watermark", "save_reopen"))


def test_shrinking_finds_the_two_steps_that_matter_in_their_order():
    seq = [*_noise(9), op("text_edit", 2, 0.7), *_noise(8), op("undo"), *_noise(5)]

    def fails(candidate: list[Op]) -> bool:
        kinds = [o.kind for o in candidate]
        return "text_edit" in kinds and "undo" in kinds[kinds.index("text_edit"):]

    result = shrink(seq, fails)
    assert result.ops == [op("text_edit"), op("undo")]  # removed to two steps, and the target simplified
    assert not result.exhausted


def test_a_shrunk_sequence_is_one_minimal():
    seq = ops_mod.generate(11, 30, pages=2)

    def fails(candidate: list[Op]) -> bool:
        return sum(o.kind == "undo" for o in candidate) >= 3

    result = shrink(seq, fails)
    assert [o.kind for o in result.ops] == ["undo"] * 3
    assert not any(fails(result.ops[:i] + result.ops[i + 1:]) for i in range(3))


def test_shrinking_stops_at_its_budget_and_says_so():
    seq = ops_mod.generate(5, 40, pages=2)
    result = shrink(seq, lambda c: len(c) >= 7, max_runs=4)
    assert result.exhausted and result.runs == 4 and len(result.ops) >= 7


def test_a_sequence_that_does_not_fail_is_not_shrunk():
    with pytest.raises(ValueError):
        shrink([op("undo")], lambda _c: False)


# ---------------------------------------------------------------------------- reference model


def _page(**change) -> PageObs:
    base = PageObs(
        rotation=0, size=(40.0, 20.0), words=(Word("alpha", (2, 2, 10, 6)), Word("beta", (20, 12, 30, 16))),
        tokens={}, pixels=np.full((20, 40, 3), 255, np.uint8), stream=b"s0",
    )
    return replace(base, **change)


def _obs(*pages: PageObs, **change) -> Obs:
    return replace(Obs({n: p for n, p in enumerate(pages or (_page(), _page()), 1)}, 2), **change)


def _ink(page: PageObs, x: int, y: int) -> PageObs:
    pixels = page.pixels.copy()
    pixels[y, x] = 0
    return replace(page, pixels=pixels)


EDIT = Outcome(applied=True, page=1, region=((0, 0, 12, 8),), old_text="alpha", new_text="gamma")


def _edited(page: PageObs) -> PageObs:
    """Page 1 after the edit ``EDIT`` describes."""
    changed = replace(page, words=(Word("gamma", (2, 2, 11, 6)), page.words[1]), stream=b"s1")
    return _ink(changed, 3, 3)


def _rotated(before: Obs, *, page: int = 1, degrees: int = 90, **harm) -> Outcome:
    """A rotation of ``page``; ``harm`` is what the page has changed in once it is turned back."""
    return Outcome(applied=True, page=page, degrees=degrees, turned_back=replace(before.pages[page], **harm))


def _codes(found) -> set[str]:
    return {v.code for v in found}


def test_a_correct_edit_undo_redo_save_run_has_no_violation():
    start = _obs()
    ref = Reference(start)
    edited = _obs(_edited(_page()), _page(), dirty=True, undo=1)
    assert ref.check(op("text_edit"), edited, EDIT) == []
    assert ref.check(op("undo"), _obs(redo=1), Outcome(applied=True)) == []
    assert ref.check(op("redo"), edited, Outcome(applied=True)) == []
    clean = replace(edited, dirty=False)
    assert ref.check(op("save_reopen", variant="save"), clean, Outcome(applied=True, saved=clean)) == []
    assert ref.check(op("undo"), _obs(redo=1, dirty=True), Outcome(applied=True)) == []  # saved marker is behind now
    assert ref.check(op("undo"), _obs(redo=1, dirty=True), Outcome()) == []  # empty history: nothing to do


def test_full_width_text_and_ligatures_are_compared_in_one_spelling():
    """An observation folds compatibility forms, so the text a step committed must be folded the same way."""
    edited = replace(_edited(_page()), words=(Word("fi:ma", (2, 2, 11, 6)), _page().words[1]))
    out = replace(EDIT, new_text="\ufb01\uff1a ma")
    assert Reference(_obs()).check(op("text_edit"), _obs(edited, _page(), dirty=True, undo=1), out) == []


def test_another_copy_of_the_replaced_text_on_the_line_is_not_the_replaced_text():
    twice = _page(words=(*_page().words, Word("alpha", (30, 2, 38, 6))))
    edited = replace(_edited(twice), words=(Word("gamma", (2, 2, 11, 6)), *twice.words[1:]))
    line = replace(EDIT, core=((0, 0, 40, 8),), region=((0, 0, 40, 8),))
    assert Reference(_obs(twice, _page())).check(op("text_edit"), _obs(edited, _page(), dirty=True, undo=1), line) == []


def _drawn(text: str, times: int = 1) -> tuple[Word, ...]:
    return tuple(Word(c, (2.0 + i, 2.0, 3.0 + i, 6.0)) for _ in range(times) for i, c in enumerate(text))


@pytest.mark.parametrize("copies, codes", [(2, set()), (1, {"EDIT_CHARACTERS"})])
def test_text_drawn_twice_to_look_bold_is_replaced_twice(copies, codes):
    bold = _page(words=_drawn("alpha", 2))
    edited = _ink(replace(bold, words=_drawn("gamma", copies), stream=b"s1"), 3, 3)
    seen = _obs(edited, _page(), dirty=True, undo=1)
    assert _codes(Reference(_obs(bold, _page())).check(op("text_edit"), seen, EDIT)) == codes


# ---- how the text looks (an edit in place)

LOOK = Look("Helvetica", 10.0, (1.0, 0.0), (0, (0.0,), 1.0))
PAGE = ((0.0, 0.0, 400.0, 400.0),)


def _line(text: str, look: Look = LOOK, x: float = 20.0, y: float = 50.0, gap: float = 0.0) -> tuple[Word, ...]:
    """``text`` as a page draws it: every glyph half as wide as its size, white space not listed."""
    out = []
    for char in text:
        if not char.isspace():
            out.append(Word(char, (x, y - look.size, x + look.size / 2, y), look, (x, y)))
        x += look.size / 2 + gap
    return tuple(out)


@pytest.mark.parametrize("after, codes", [
    (_line("dc ba"), []),
    (_line("dc ba", replace(LOOK, font="Times")), ["EDIT_FONT"]),
    (_line("dc ba", replace(LOOK, size=9.0)), ["EDIT_SIZE"]),
    (_line("dc ba", replace(LOOK, paint=(0, (1.0,), 1.0))), ["EDIT_PAINT"]),
    (_line("dc ba", y=50.3), ["EDIT_BASELINE"]),
    (_line("dc ba", x=21.0), ["EDIT_START"]),
    (_line("dc ba", gap=0.2), ["EDIT_SPACING"]),
    (_line("dc ba", replace(LOOK, direction=(0.0, 1.0))), ["EDIT_DIRECTION"]),
    (_line("xx"), ["EDIT_LOOK_UNREAD"]),
    (tuple(replace(w, look=None) for w in _line("dc ba")), ["EDIT_LOOK_UNREAD"]),
])
def test_everything_but_the_characters_must_stay(after, codes):
    assert [code for code, _ in look_changes(_line("ab cd"), after, "ab cd", "dc ba", PAGE, PAGE)] == codes


def test_text_drawn_twice_is_compared_copy_by_copy():
    stroke = replace(LOOK, paint=(1, (0.0,), 1.0))
    bold, turned_bold = _line("abcd") + _line("abcd", stroke), _line("dcba") + _line("dcba", stroke)
    assert look_changes(bold, turned_bold, "abcd", "dcba", PAGE, PAGE) == []
    lost = look_changes(bold, _line("dcba") * 2, "abcd", "dcba", PAGE, PAGE)
    assert [code for code, _ in lost] == ["EDIT_PAINT"]


def test_a_twin_of_the_text_elsewhere_does_not_excuse_a_change():
    twin = _line("abcd", replace(LOOK, size=9.0), y=80.0)
    found = look_changes(_line("abcd") + twin, _line("dcba", replace(LOOK, size=9.0)) + twin, "abcd", "dcba", PAGE, PAGE)
    assert [code for code, _ in found] == ["EDIT_SIZE"]
    assert look_changes(_line("aa"), _line("aaa"), "aa", "aaa", PAGE, PAGE) == []


def test_only_an_edit_in_place_must_keep_the_look():
    before, after = (_page(words=_line(t, s), size=(400.0, 400.0)) for t, s in (("abcd", LOOK), ("dcba", replace(LOOK, size=9.0))))
    seen = _obs(replace(after, stream=b"s1"), _page(), dirty=True, undo=1)
    out = Outcome(applied=True, page=1, region=PAGE, old_text="abcd", new_text="dcba", keeps_look=True)
    assert _codes(Reference(_obs(before, _page())).check(op("text_edit"), seen, out)) == {"EDIT_SIZE"}
    assert Reference(_obs(before, _page())).check(op("text_edit"), seen, replace(out, keeps_look=False)) == []


@pytest.mark.parametrize("text, expected", [("abc", "cba"), (" ab c ", " c ba "), ("anna", "annaa"), ("11 ", "111 ")])
def test_the_turned_text_keeps_the_white_space_around_it(text, expected):
    assert turned(text) == expected


GOOD = _obs(_edited(_page()), _page(), dirty=True, undo=1)


@pytest.mark.parametrize("seen, code", [
    (replace(GOOD, pages={**GOOD.pages, 1: _ink(GOOD.pages[1], 30, 5)}), "OUTSIDE_PIXELS"),
    (replace(GOOD, pages={**GOOD.pages, 1: replace(GOOD.pages[1], words=GOOD.pages[1].words[:1])}),
     ("OUTSIDE_TEXT", "EDIT_CHARACTERS")),
    (replace(GOOD, pages={**GOOD.pages, 2: _ink(_page(), 1, 1)}), "OTHER_PAGE_PIXELS"),
    (replace(GOOD, pages={**GOOD.pages, 2: _page(rotation=90)}), "OTHER_PAGE_ROTATION"),
    (replace(GOOD, pages={**GOOD.pages, 1: replace(GOOD.pages[1], words=_page().words[1:])}), ("EDIT_TEXT_MISSING", "EDIT_CHARACTERS")),
    (replace(GOOD, pages={**GOOD.pages, 1: replace(GOOD.pages[1], words=(*_page().words, *GOOD.pages[1].words[:1]))}), ("EDIT_OLD_TEXT_KEPT", "EDIT_CHARACTERS")),
    (replace(GOOD, pages={**GOOD.pages, 1: replace(GOOD.pages[1], stream=b"s0")}), "NO_EFFECT"),
    (replace(GOOD, dirty=False), "DIRTY_MISSING"),
    (replace(GOOD, undo=0), "HISTORY_DEPTH"),
    (replace(GOOD, page_count=1), "PAGE_COUNT"),
    (replace(GOOD, encryption="AES"), "ENCRYPTION"),
    (replace(GOOD, permissions=-1), "ENCRYPTION"),
    (replace(GOOD, repaired=True), "DAMAGED"),
    (replace(GOOD, marks=(Mark("WM", (1,)),)), "MARKS"),
])
def test_each_defect_of_an_edit_is_named(seen, code):
    assert _codes(Reference(_obs()).check(op("text_edit"), seen, EDIT)) == ({code} if isinstance(code, str) else set(code))


def test_a_refused_step_may_change_nothing():
    ref = Reference(_obs())
    assert ref.check(op("table_delete"), _obs(), Outcome(refused="no")) == []
    seen = _obs(_ink(_page(tokens={"T1": (1, 1, 2, 2)}), 0, 0), _page())
    assert _codes(ref.check(op("table_delete"), seen, Outcome(refused="no"))) == {
        "REFUSED_BUT_CHANGED_PIXELS", "REFUSED_BUT_CHANGED_OCR", "DIRTY_MISSING_OCR"}


RULE, PATH = (0.0, -0.5, 12.0, 0.5), (3.0, 3.0, 5.0, 5.0)  # a rule on the frame of the region of ``EDIT``, a path inside it


@pytest.mark.parametrize("kind, left, selected, codes", [
    ("vector_delete", (RULE,), 1, set()),
    ("vector_delete", (RULE, PATH), 1, {"VECTOR_PATHS"}),  # reported as deleted, still there
    ("vector_delete", (), 1, {"VECTOR_PATHS"}),  # another one went with it
    ("vector_delete", (RULE,), 2, {"VECTOR_PATHS"}),  # its fill is gone, its stroke is not
    ("vector_delete", (RULE, (3.0, 3.0, 6.0, 6.0)), 1, {"VECTOR_PATHS"}),  # drawn otherwise instead
    ("table_delete", (), 0, set()),
    ("table_delete", (RULE,), 0, {"TABLE_RULES_KEPT"}),
    ("table_delete", ((4.0, 4.0, 4.0, 4.0),), 0, set()),  # a path that draws nothing
    ("table_delete", ((3.0, 3.0, 30.0, 3.0),), 0, set()),  # a drawing that only crosses the table stays
])
def test_a_delete_must_take_its_paths(kind, left, selected, codes):
    before = _page(paths=(RULE, PATH))
    after = _page(paths=left, stream=b"s1", words=_page().words[kind == "table_delete":])
    out = Outcome(applied=True, page=1, region=EDIT.region, paths=selected)
    seen = _obs(_ink(after, 3, 3), _page(), dirty=True, undo=1)
    assert _codes(Reference(_obs(before, _page())).check(op(kind), seen, out)) == codes


def test_a_listed_watermark_must_be_drawn():
    marks = (Mark("WM", (1,)),)
    for marked, codes in ((_ink(_page(), 9, 9).pixels, set()), (_page().pixels, {"MARK_NOT_DRAWN"})):
        seen = _obs(_page(marked=marked), _page(), marks=marks, dirty=True, undo=1)
        assert _codes(Reference(_obs()).check(op("watermark"), seen, Outcome(applied=True, marks=marks))) == codes


MARKED = (*_page().words, Word("WM1", (12, 8, 16, 11)))


@pytest.mark.parametrize("drawn, codes", [
    ((*MARKED, Word("WM2", (17, 8, 19, 11))), set()),
    (MARKED, {"MARK_NOT_DRAWN"}),  # the page looks different with the first one, so the pixels say nothing
    ((*MARKED, Word("WM2", (17, 8, 19, 11)), Word("WM2", (17, 8, 19, 11))), {"MARK_NOT_DRAWN"}),
], ids=["both", "one", "one twice"])
def test_every_listed_watermark_must_be_drawn_once(drawn, codes):
    marks = (Mark("WM1", (1,)), Mark("WM 2", (1, 2)))
    other = _page(marked=_ink(_page(), 9, 9).pixels, marked_words=(*_page().words, Word("WM2", (17, 8, 19, 11))))
    seen = _obs(_page(marked=_ink(_page(), 9, 9).pixels, marked_words=drawn), other, marks=marks, dirty=True, undo=1)
    assert _codes(Reference(_obs()).check(op("watermark"), seen, Outcome(applied=True, marks=marks))) == codes


LISTED = mark_of({"id": "a", "text": "WM1", "pages": [1], **MARK_STYLE})
RESTYLED = mark_of({"id": "a", "text": "WM1", "pages": [1], **MARK_RESTYLE})


def _marked_obs(mark: Mark, *other: Mark, **change) -> Obs:
    return _obs(_page(marked=_ink(_page(), 9, 9).pixels), _page(), marks=(mark, *other), **{"dirty": True, **change})


def test_an_update_asks_for_another_value_of_every_entry():
    """Else an update that ignores one of them would look right."""
    assert [name for name, _ in set(LISTED.look) - set(RESTYLED.look)] and dict(LISTED.look).keys() == dict(RESTYLED.look).keys()
    assert all(MARK_STYLE[name] != MARK_RESTYLE[name] for name in MARK_STYLE)


@pytest.mark.parametrize("name", list(MARK_STYLE))
@pytest.mark.parametrize("step", [op("rotate"), op("undo"), op("save_reopen"), op("save_reopen", variant="save"), op("tab_detach"), op("ocr_apply")], ids=Op.label)
def test_no_other_step_changes_the_look_of_a_watermark(step, name):
    other = mark_of({"text": "WM1", "pages": [1], **MARK_STYLE, name: MARK_RESTYLE[name]})
    for mark, named in ((LISTED, False), (other, True)):
        before = _marked_obs(LISTED)
        found = Reference(before).check(step, _marked_obs(mark), _rotated(before, degrees=0))
        assert [v.detail for v in found if v.code == "MARKS"] == [f"the look of a watermark is another one: {name}"] * named


def test_a_watermark_step_gives_the_look_it_was_asked_for_and_keeps_the_order():
    second = LISTED._replace(text="WM2")
    out = Outcome(applied=True, page=1, marks=(RESTYLED, second))
    for marks, codes in (((RESTYLED, second), set()), ((LISTED, second), {"MARKS"}), ((second, RESTYLED), {"MARKS"})):
        found = Reference(_marked_obs(LISTED, second)).check(op("watermark", variant="update"), _marked_obs(*marks, undo=1), out)
        assert _codes(found) == codes


def test_a_watermark_step_is_one_step_of_the_history():
    """Its undo and redo bring back exactly the list of before and after, and nothing is unsaved once it is undone."""
    bare, second = _obs(), LISTED._replace(text="WM2")
    one = _marked_obs(LISTED, undo=1)

    def added() -> Reference:
        ref = Reference(bare)
        assert ref.check(op("watermark"), one, Outcome(applied=True, page=1, marks=(LISTED,))) == []
        return ref

    ref = added()
    assert ref.check(op("undo"), replace(bare, redo=1), Outcome(applied=True)) == []
    assert ref.check(op("redo"), one, Outcome(applied=True)) == []
    assert _codes(added().check(op("undo"), replace(one, undo=0, redo=1), Outcome(applied=True))) == {"MARKS"}
    assert _codes(added().check(op("undo"), replace(bare, redo=1, dirty=True), Outcome(applied=True))) == {"DIRTY_SPURIOUS"}
    ref = added()
    ref.check(op("undo"), replace(bare, redo=1), Outcome(applied=True))
    assert _codes(ref.check(op("redo"), _marked_obs(second, undo=1), Outcome(applied=True))) == {"MARKS"}
    unrecorded = Reference(bare).check(op("watermark"), replace(one, undo=0), Outcome(applied=True, page=1, marks=(LISTED,)))
    assert _codes(unrecorded) == {"HISTORY_DEPTH"}
    same = Reference(_marked_obs(LISTED, dirty=False))
    assert same.check(op("watermark", variant="update"), _marked_obs(LISTED, dirty=False), Outcome(applied=True, page=1, marks=(LISTED,))) == []


def _mark_letters(mark: Mark, **wrong) -> tuple[Word, ...]:
    """Three letters, each two thirds of the size wide, as a page of 400 x 300 shows the mark; ``wrong`` replaces its entries."""
    look = {**dict(mark.look), **wrong}
    turn, em = np.radians(look["angle"]), look["font_size"]
    way, down = np.array([np.cos(turn), -np.sin(turn)]), np.array([np.sin(turn), np.cos(turn)])
    start = np.array([200 + look["offset_x"], 150 + look["offset_y"]]) - way * em + down * 0.35 * em
    font = {"helv": "Helvetica", "cour": "Courier"}[look["font"]]
    return tuple(Word(letter, (0, 0, 1, 1), Look(font, em, tuple(way), (0, look["color"], look["opacity"])), tuple(start + way * em * 2 / 3 * i))
                 for i, letter in enumerate(mark.text))


@pytest.mark.parametrize("mark", [LISTED, RESTYLED], ids=["added", "updated"])
@pytest.mark.parametrize("wrong, named", [
    ({}, ""), ({"angle": 60.0}, "angle, place"), ({"opacity": 0.5}, "opacity"), ({"font_size": 35.0}, "place, size"), ({"color": (0.5, 0.5, 0.6)}, "colour"),
    ({"offset_x": 60.0}, "place"), ({"offset_y": 30.0}, "place"),
], ids=lambda v: v if isinstance(v, str) else None)
def test_a_watermark_is_drawn_as_it_is_listed(mark, wrong, named):
    assert misdrawn((400.0, 300.0), _mark_letters(mark, **wrong), [mark]) == named
    assert misdrawn((400.0, 300.0), (*_mark_letters(LISTED), *_mark_letters(mark, **wrong)), [LISTED, mark]) == named  # the second of two


def test_a_watermark_in_another_font_is_named():
    assert misdrawn((400.0, 300.0), _mark_letters(LISTED, font="cour"), [LISTED]) == "font"


def test_the_same_watermark_looks_the_same_after_a_step():
    """Where the page under it did not change, the page with it did not either."""
    was = _marked_obs(LISTED, dirty=False)
    for x, codes in ((9, set()), (12, {"MARK_REDRAWN"})):
        seen = _obs(_page(marked=_ink(_page(), x, 9).pixels), _page(), marks=(LISTED,))
        assert _codes(Reference(was).check(op("ocr_apply"), seen, Outcome(applied=True, page=1))) == codes
    both = _page(pixels=_ink(_page(), 3, 3).pixels, marked=_ink(_ink(_page(), 9, 9), 3, 3).pixels, stream=b"s1")  # the page changed, and so did the picture
    seen = _obs(both, _page(), marks=(LISTED,), dirty=True, undo=1)
    assert Reference(was).check(op("vector_delete"), seen, Outcome(applied=True, page=1, region=EDIT.region)) == []


def test_a_faint_change_of_a_saved_page_with_a_watermark_is_seen_under_it_too():
    was, saved = _marked_obs(LISTED), _marked_obs(LISTED).pages[1].marked
    for y, x in ((3, 3), (9, 9)):  # on the page, and in the ink of the watermark
        harmed = saved.astype(np.int16)
        harmed[y, x] += 38 if harmed[y, x, 0] == 0 else -38
        file = _obs(_page(pixels=harmed.astype(np.uint8)), _page(), marks=(LISTED,))
        found = Reference(was).check(op("save_reopen", variant="save"), replace(was, dirty=False), Outcome(applied=True, saved=file))
        assert _codes(found) == {"SAVED_PIXELS"}


COPY_LINE = {"T1": (3.0, 8.0, 9.0, 11.0)}


@pytest.mark.parametrize("change, differs", [
    ({}, ""),
    ({"tokens": {}}, "1 missing"),  # not a pixel tells: the text is invisible, and a search does not find it
    ({"tokens": {**COPY_LINE, "T2": (3.0, 12.0, 9.0, 15.0)}}, "1 too many"),
    ({"tokens": {"T1": (3.0, 9.0, 9.0, 12.0)}}, "1 elsewhere"),
    ({"tokens": {"T1": (3.0, 8.0, 12.0, 11.0)}}, "1 elsewhere"),
    ({"shown": frozenset({"T1"})}, "1 drawn visibly or twice"),
    ({"doubled": frozenset({"T1"})}, "1 drawn visibly or twice"),
    ({"words": ()}, "2 word(s) gone"),
    ({"words": (_page().words[0], Word("beta", (21, 12, 31, 16)))}, "1 word(s) moved"),
    ({"pixels": _ink(_page(), 9, 9).pixels}, "1 pixel(s) differ"),
    ({"rotation": 180}, "rotation 0"),
])
def test_a_copy_for_the_workers_is_compared_in_all_that_they_read(change, differs):
    found = copy_differs(_page(tokens=COPY_LINE), _page(**{"tokens": COPY_LINE, **change}))
    assert differs in found and bool(found) == bool(differs)


def test_vector_and_table_deletes_are_checked_for_the_text_they_may_take():
    region = ((0, 0, 12, 8),)
    after = _obs(_ink(_page(stream=b"s1", words=_page().words[1:]), 3, 3), _page(), dirty=True, undo=1)
    out = Outcome(applied=True, page=1, region=region)
    assert _codes(Reference(_obs()).check(op("vector_delete"), after, out)) == {"VECTOR_TOUCHED_TEXT"}
    assert Reference(_obs()).check(op("table_delete"), after, out) == []
    kept = _obs(_page(stream=b"s1"), _page(), dirty=True, undo=1)
    assert _codes(Reference(_obs()).check(op("table_delete"), kept, out)) == {"TABLE_TEXT_KEPT"}


def test_a_rotation_must_turn_the_page_and_keep_its_words():
    out = _rotated(_obs())
    turned = _page(rotation=90, size=(20.0, 40.0), pixels=np.full((40, 20, 3), 255, np.uint8))
    assert Reference(_obs()).check(op("rotate"), _obs(turned, _page(), dirty=True, undo=1), out) == []
    wrong = replace(turned, rotation=180, words=turned.words[:1])
    assert _codes(Reference(_obs()).check(op("rotate"), _obs(wrong, _page(), dirty=True, undo=1), out)) == {
        "ROTATION", "ROTATE_TEXT"}


DRAWN = {"paths": ((1.0, 1.0, 5.0, 5.0), (1.0, 1.0, 5.0, 5.0)), "pictures": ("a", "b")}


@pytest.mark.parametrize("harm, codes", [
    ({}, set()),
    ({"pixels": np.full((20, 40, 3), 247, np.uint8)}, set()),  # 8 levels: the limit of every other comparison
    ({"pixels": np.zeros((20, 40, 3), np.uint8)}, {"ROTATE_PIXELS"}),
    ({"words": _page().words[:1]}, {"ROTATE_TEXT"}),
    ({"words": (Word("alpha", (3, 2, 11, 6)), _page().words[1])}, {"ROTATE_TEXT"}),  # there, and 1 pt beside its place
    ({"paths": ()}, {"ROTATE_PATHS"}),
    ({"paths": DRAWN["paths"][:1]}, {"ROTATE_PATHS"}),  # one of two on the same spot: no pixel tells
    ({"pictures": ("a",)}, {"ROTATE_PICTURES"}),
    ({"size": (40.0, 30.0)}, {"ROTATE_ROTATION"}),
], ids=["nothing", "noise", "blank", "text gone", "text moved", "drawings gone", "a covered drawing gone", "picture gone", "cropped"])
def test_what_is_on_a_turned_page_is_what_was_there_before(harm, codes):
    before = _obs(_page(**DRAWN), _page())
    after = _obs(_page(**DRAWN, rotation=90, size=(20.0, 40.0)), _page(), dirty=True, undo=1)
    assert _codes(Reference(before).check(op("rotate"), after, _rotated(before, **harm))) == codes


def test_a_rotation_whose_content_was_not_read_is_never_a_checked_one():
    with pytest.raises(ValueError):
        Reference(_obs()).check(op("rotate"), _obs(_page(rotation=90)), Outcome(applied=True, page=1, degrees=90))


def test_a_save_may_drop_a_drawing_that_draws_nothing():
    """The app cleans an edited page when it saves; MuPDF then drops a fill of ``layout`` that lies in an empty clip."""
    whole, less = _obs(_page(**DRAWN), _page()), _obs(_page(paths=DRAWN["paths"][:1], pictures=DRAWN["pictures"]), _page())
    assert Reference(whole).check(op("save_reopen", variant="save"), less, Outcome(applied=True, saved=less)) == []


def _after_edit() -> Reference:
    ref = Reference(_obs())
    assert ref.check(op("text_edit"), GOOD, EDIT) == []
    return ref


def test_an_undo_that_restores_another_page_or_is_ignored_is_named():
    half = _obs(_ink(_page(), 3, 3), _page(), redo=1)
    assert _codes(_after_edit().check(op("undo"), half, Outcome(applied=True))) == {"UNDO_PIXELS"}
    assert _codes(_after_edit().check(op("undo"), GOOD, Outcome())) == {"HISTORY_IGNORED"}
    assert _codes(_after_edit().check(op("undo"), GOOD, Outcome(refused="stale"))) == {"HISTORY_REFUSED"}
    assert "UNDO_FROM_NOTHING" in _codes(Reference(_obs()).check(op("undo"), _obs(), Outcome(applied=True)))


def _with_token(obs: Obs, number: int, *tokens: str, **change) -> Obs:
    page = obs.pages[number]
    held = {**page.tokens, **{t: (14.0, 1.0, 18.0, 4.0) for t in tokens}}
    return replace(obs, pages={**obs.pages, number: replace(page, tokens=held)}, **change)


LINE = {"T1": (14.0, 1.0, 18.0, 4.0)}  # beside the region of ``EDIT``


def test_recognised_text_must_be_there_and_is_something_to_save():
    out = Outcome(applied=True, page=1, tokens=LINE)
    assert Reference(_obs()).check(op("ocr_apply"), _with_token(_obs(), 1, "T1", dirty=True), out) == []
    assert _codes(Reference(_obs()).check(op("ocr_apply"), _with_token(_obs(), 1, "T1"), out)) == {"DIRTY_MISSING_OCR"}
    assert _codes(Reference(_obs()).check(op("ocr_apply"), _obs(), out)) == {"OCR_MISSING"}
    # saved with the file, and lost by an undo: the loss is something to save as well
    ref = Reference(_with_token(_obs(), 1, "T1"))
    assert ref.check(op("text_edit"), _with_token(GOOD, 1, "T1"), EDIT) == []
    assert _codes(ref.check(op("undo"), _obs(redo=1), Outcome(applied=True))) == {"OCR_LOST", "DIRTY_MISSING_OCR"}


def _ocr_codes(found) -> list[tuple[str, bool]]:
    return [(v.code, known(v) is not None) for v in found if v.code.startswith("OCR")]


def _planted(box: tuple = LINE["T1"], rotation: int = 0, *, at: tuple | None = None) -> Reference:
    """A document whose first page, shown at ``rotation``, got the line that was recognised ``at`` a box and lies in ``box``."""
    ref = Reference(_obs(_page(rotation=rotation), _page()))
    here = _obs(_page(rotation=rotation, tokens={"T1": box}), _page(), dirty=True)
    assert ref.check(op("ocr_apply"), here, Outcome(applied=True, page=1, tokens={"T1": at or box})) == []
    return ref


@pytest.mark.parametrize("rotation", [0, 90, 180, 270])
def test_a_line_that_is_not_where_it_was_recognised_is_a_defect_on_every_page(rotation):
    here = _obs(_page(rotation=rotation, tokens={"T1": (13.0, 1.0, 39.0, 4.0)}), _page(), dirty=True)  # too long
    found = Reference(_obs(_page(rotation=rotation), _page())).check(op("ocr_apply"), here, Outcome(applied=True, page=1, tokens=LINE))
    assert _ocr_codes(found) == [("OCR_MISPLACED", False)]


GONE = _obs(_page(rotation=90), _page())


@pytest.mark.parametrize("step, out", [
    (op("rotate"), _rotated(GONE)),
    (op("rotate"), _rotated(GONE, page=2)),
    (op("watermark"), Outcome(applied=True)),
    (op("save_reopen", variant="save"), Outcome(applied=True)),
    (op("save_reopen"), Outcome(applied=True, new_history=True)),
    (op("tab_detach"), Outcome(applied=True)),
    (op("ocr_apply"), Outcome(applied=True, page=1)),
    (op("text_edit"), replace(EDIT, page=2)),
    (op("vector_delete"), replace(EDIT, page=2)),
    (op("table_delete"), replace(EDIT, page=2)),
], ids=lambda v: v.label() if isinstance(v, Op) else f"page{v.page}")
def test_a_recognised_line_that_another_step_loses_is_a_defect(step, out):
    assert _ocr_codes(_planted(rotation=90).check(step, GONE, out)) == [("OCR_LOST", False)]


def test_a_recognised_line_covers_the_box_it_was_recognised_in():
    """Its letters end before the table, the box of the picture that they repeat reaches into it: the app takes it."""
    table, letters, box = op("table_delete"), (13.0, 1.0, 18.0, 4.0), (11.0, 1.0, 18.0, 4.0)
    kept = _obs(_page(tokens={"T1": letters}), _page(), dirty=True)

    def checked(ref: Reference, held: Obs, gone: Obs, out: Outcome) -> list[list[tuple[str, bool]]]:
        return [_ocr_codes(ref().check(table, seen, out)) for seen in (held, gone)]

    assert checked(lambda: _planted(letters, at=box), kept, _obs(), EDIT) == [[("OCR_KEPT", False)], []]
    assert checked(lambda: _planted(letters), kept, _obs(), EDIT) == [[], [("OCR_LOST", False)]]

    def reopened() -> Reference:
        ref = _planted(letters, at=box)
        assert ref.check(op("save_reopen"), replace(kept, dirty=False), Outcome(applied=True, new_history=True)) == []
        return ref

    assert checked(reopened, kept, _obs(), EDIT) == [[("OCR_KEPT", False)], []]

    turned = _page(rotation=90, size=(20.0, 40.0))  # the box is now at (16, 11, 19, 18), the letters begin at 13

    def rotated() -> Reference:
        ref = _planted(letters, at=box)
        held = _obs(replace(turned, tokens={"T1": (16.0, 13.0, 19.0, 18.0)}), _page(), dirty=True, undo=1)
        assert ref.check(op("rotate"), held, _rotated(_obs())) == []
        return ref

    out = replace(EDIT, region=((10.0, 0.0, 20.0, 12.0),))
    assert checked(rotated, _obs(replace(turned, tokens={"T1": (16.0, 13.0, 19.0, 18.0)}), _page()), _obs(turned, _page()), out) == [
        [("OCR_KEPT", False)], []]


# Its line, across the whole page; the replaced text is a part of it.
REBUILT = replace(EDIT, core=((0.0, 1.0, 40.0, 7.0),), region=((0.0, 0.0, 40.0, 8.0),), own=(2.0, 2.0, 10.0, 6.0))


@pytest.mark.parametrize("box, gone, kept", [
    ((4.0, 2.0, 8.0, 5.0), [], [("OCR_KEPT", False)]), ((9.0, 2.0, 30.0, 5.0), [], [("OCR_KEPT", False)]),
    ((32.0, 2.0, 38.0, 5.0), [("OCR_LOST", False)], []), ((4.0, 9.0, 8.0, 12.0), [("OCR_LOST", False)], []),
], ids=["on the edited text", "reaching into it", "far along its line", "beside its line"])
@pytest.mark.parametrize("rotation", [0, 90, 180, 270])
def test_a_rebuild_takes_the_recognised_text_on_the_replaced_text_and_no_other(rotation, box, gone, kept):
    """A rebuild redacts what it replaces: what repeats that text is gone with it, and nothing else on its line is."""
    for tokens, codes in (({}, gone), ({"T1": box}, kept)):
        after = _obs(replace(_edited(_page(rotation=rotation)), tokens=tokens), _page())
        assert _ocr_codes(_planted(box, rotation).check(op("text_edit", variant="rebuild"), after, REBUILT)) == codes


def test_recognised_text_over_a_neighbour_that_was_written_again_need_not_go():
    """Its glyphs overlap the replaced text and are back in their place.  From the page alone nobody can tell whether they
    were redacted, so both ways hold here; what the app does is pinned in ``test_ocr_history_edges.py``."""
    words, line = (_page().words[0], Word("n", (11.0, 2.0, 15.0, 6.0))), {"T1": (11.5, 2.0, 14.5, 5.0)}
    out = replace(REBUILT, own=(2.0, 2.0, 16.0, 6.0))
    for held, tokens, codes in ((True, line, []), (True, {}, []), (False, line, [("OCR_KEPT", False)]), (False, {}, [])):
        after = replace(_edited(_page()), words=(Word("gamma", (2, 2, 11, 6)), *words[1 if held else 2:]), tokens=tokens)
        found = Reference(_obs(_page(words=words, tokens=line), _page())).check(op("text_edit", variant="rebuild"), _obs(after, _page()), out)
        assert _ocr_codes(found) == codes


def test_recognised_text_that_becomes_visible_is_named_once():
    planted, visible = (_with_token(_obs(), 1, "T1") for _ in range(2))
    visible.pages[1].shown = frozenset({"T1"})
    ref = Reference(planted)
    assert _ocr_codes(ref.check(op("watermark"), visible, Outcome(applied=True))) == [("OCR_SHOWN", False)]
    assert _ocr_codes(ref.check(op("watermark"), visible, Outcome(applied=True))) == []


WITHIN, BESIDE = (4.0, 1.0, 8.0, 4.0), (13.0, 1.0, 39.0, 4.0)  # of the region of ``EDIT``


@pytest.mark.parametrize("box", [WITHIN, BESIDE], ids=["within", "beside"])
@pytest.mark.parametrize("rotation", [0, 90])
@pytest.mark.parametrize("step", [op("vector_delete"), op("text_edit"), op("text_edit", variant="rebuild")], ids=Op.label)
def test_a_step_that_erases_nothing_may_not_lose_recognised_text(step, rotation, box):
    """A vector delete removes paths, and a text edit in place, asked for as a rebuild or not, replaces characters."""
    gone = _obs(_page(rotation=rotation), _page())
    out = replace(EDIT, own=(2.0, 2.0, 10.0, 6.0), keeps_look=True)
    assert _ocr_codes(_planted(box, rotation).check(step, gone, out)) == [("OCR_LOST", False)]


@pytest.mark.parametrize("kind", ["vector_delete", "table_delete"])
def test_text_inside_the_region_goes_only_with_a_step_that_erases_it(kind):
    ref = Reference(_obs(_page(tokens={"T1": WITHIN}), _page()))
    assert _ocr_codes(ref.check(op(kind), _obs(), EDIT)) == ([("OCR_LOST", False)] if kind == "vector_delete" else [])


@pytest.mark.parametrize("gap, gone, kept", [
    (-0.1, [], [("OCR_KEPT", False)]), (0.01, [], []), (0.1, [("OCR_LOST", False)], []), (2.0, [("OCR_LOST", False)], [])])
def test_a_table_takes_the_text_that_touches_its_frame_and_none_beside_it(gap, gone, kept):
    """Known to ``EDGE``.  The wider region is for the ink of the rules, not for text."""
    table = replace(EDIT, core=((0.0, 0.0, 12.0, 8.0),), region=((-3.0, -3.0, 15.0, 11.0),))
    here = _obs(_page(tokens={"T1": (4.0, 8.0 + gap, 11.0, 11.0 + gap)}), _page())
    assert _ocr_codes(Reference(here).check(op("table_delete"), _obs(), table)) == gone
    assert _ocr_codes(Reference(here).check(op("table_delete"), here, table)) == kept


@pytest.mark.parametrize("neighbour, codes", [
    ((14.0, 2.0, 18.0, 6.0), set()), ((20.0, 2.0, 24.0, 6.0), {"EDIT_NEIGHBOUR_MOVED"}), (None, {"EDIT_CHARACTERS", "EDIT_NEIGHBOUR_MOVED"})])
def test_an_edit_in_place_leaves_the_text_beside_it_where_it_is(neighbour, codes):
    """Longer text gets room along its line, but a neighbour in that room may not be pushed away.  A rebuild may push."""
    look = replace(LOOK, size=4.0)
    old, new = (tuple(replace(w, box=(w.box[0], 2.0, w.box[2], 6.0)) for w in _line(t, look, x=2.0, y=6.0)) for t in ("abcd", "abcde"))
    before = _page(words=(*old, Word("z", (14.0, 2.0, 18.0, 6.0))))
    after = _page(words=(*new, *([Word("z", neighbour)] if neighbour else [])), stream=b"s1")
    wide = ((0.0, 0.0, 30.0, 8.0),)
    out = Outcome(applied=True, page=1, old_text="abcd", new_text="abcde", region=wide, core=wide, own=(2.0, 2.0, 10.0, 6.0), keeps_look=True)
    seen = _obs(after, _page(), dirty=True, undo=1)
    assert _codes(Reference(_obs(before, _page())).check(op("text_edit"), seen, out)) == codes
    if neighbour:
        assert Reference(_obs(before, _page())).check(op("text_edit"), seen, replace(out, keeps_look=False)) == []


@pytest.mark.parametrize("kind", KINDS)
def test_no_defect_of_recognised_text_is_on_record(kind):
    """U2-1, 2, 6 and 7 are fixed: what they were let through under would hide the next one."""
    codes = ("OCR_LOST", "OCR_KEPT", "OCR_BACK", "OCR_MOVED", "OCR_MISPLACED", "OCR_SHOWN", "DIRTY_MISSING_OCR", "HISTORY_REFUSED_AFTER_OCR")
    assert [code for code in codes if known(Violation(code, kind, ""))] == []


@pytest.mark.parametrize("kind", ["text_edit", "vector_delete", "table_delete"])
def test_no_undo_or_redo_loses_what_was_recognised_since(kind):
    """Some restore a page and some the whole document, to a state older than the recognised text."""
    def lose(way: str) -> list[tuple[str, bool]]:
        ref = Reference(_obs())
        ref.check(op(kind), GOOD, EDIT)
        state = GOOD
        if way == "redo":
            state = _obs(redo=1)
            assert ref.check(op("undo"), state, Outcome(applied=True)) == []
        ref.check(op("ocr_apply"), _with_token(state, 2, "T1"), Outcome(applied=True, page=2, tokens=LINE))
        after = _obs(redo=1) if way == "undo" else GOOD
        return _ocr_codes(ref.check(op(way), after, Outcome(applied=True)))

    assert lose("undo") == lose("redo") == [("OCR_LOST", False)]


@pytest.mark.parametrize("kind, page, expected", [
    ("text_edit", 1, ("HISTORY_REFUSED_AFTER_OCR", False)),
    ("text_edit", 2, ("HISTORY_REFUSED", False)),  # recognised text on another page is no reason
    ("vector_delete", 1, ("HISTORY_REFUSED", False)),
    ("table_delete", 1, ("HISTORY_REFUSED", False)),
    ("rotate", 1, ("HISTORY_REFUSED", False)),
])
def test_a_refusal_is_put_down_to_recognised_text_only_for_a_text_edit_of_its_page(kind, page, expected):
    def refused(way: str) -> list[tuple[str, bool]]:
        ref = Reference(_obs())
        ref.check(op(kind), GOOD, replace(EDIT, degrees=90, turned_back=_page()))
        state = GOOD
        if way == "redo":
            state = _obs(redo=1)
            assert ref.check(op("undo"), state, Outcome(applied=True)) == []
        state = _with_token(state, page, "T1")
        ref.check(op("ocr_apply"), state, Outcome(applied=True, page=page, tokens=LINE))
        return [(v.code, known(v) is not None) for v in ref.check(op(way), state, Outcome(refused="stale"))]

    assert refused("undo") == refused("redo") == [expected]


def _codes_of_ocr(ref: Reference, step: Op, seen: Obs, out: Outcome) -> list[tuple[str, bool]]:
    return _ocr_codes(ref.check(step, seen, out))


@pytest.mark.parametrize("in_file", [True, False], ids=["in the file", "planted since"])
@pytest.mark.parametrize("kind", ["table_delete", "vector_delete", "rotate"])
def test_an_undo_leaves_the_recognised_lines_as_they_are_now(kind, in_file):
    """A line that is there stays in its place, and one that a table delete took for good does not come back."""
    whole, taken = _with_token(_obs(), 1, "T1"), kind == "table_delete"
    after = GOOD if taken else _with_token(GOOD, 1, "T1")

    def undone(seen: Obs) -> list[tuple[str, bool]]:
        ref = Reference(whole if in_file else _obs())
        if not in_file:
            ref.check(op("ocr_apply"), whole, Outcome(applied=True, page=1, tokens=LINE))
        out = replace(EDIT, degrees=0, turned_back=whole.pages[1], region=((0.0, 0.0, 20.0, 8.0),))
        assert _codes_of_ocr(ref, op(kind), after, out) == []
        return _codes_of_ocr(ref, op("undo"), seen, Outcome(applied=True))

    lost, back = ("OCR_LOST", False), ("OCR_BACK", False)
    assert undone(whole) == ([back] if taken else [])
    assert undone(_obs()) == ([] if taken else [lost])
    assert undone(_with_token(_obs(), 2, "T1")) == ([back] if taken else [lost, back])  # on another page
    moved = _with_token(_obs(), 1, "T1")
    moved.pages[1].tokens["T1"] = (14.0, 2.0, 18.0, 5.0)
    assert undone(moved) == ([back] if taken else [("OCR_MOVED", False)])


@pytest.mark.parametrize("box, stays, goes", [
    ((4.0, 1.0, 8.0, 4.0), [("OCR_KEPT", False)], []), ((14.0, 1.0, 18.0, 4.0), [], [("OCR_LOST", False)])], ids=["on it", "beside it"])
@pytest.mark.parametrize("step", [op("table_delete"), op("text_edit", variant="rebuild")], ids=Op.label)
def test_a_redone_redaction_also_takes_what_was_recognised_since(step, box, stays, goes):
    """The page is read again after the undo: the redo takes the text away, and with it what repeats it."""
    for tokens, codes in (({"T2": box}, stays), ({}, goes)):
        ref = Reference(_obs())
        ref.check(step, GOOD, replace(EDIT, own=(2.0, 2.0, 10.0, 6.0) if step.kind == "text_edit" else None))
        ref.check(op("undo"), _obs(redo=1), Outcome(applied=True))
        read = _obs(_page(tokens={"T2": box}), _page(), redo=1, dirty=True)
        assert ref.check(op("ocr_apply"), read, Outcome(applied=True, page=1, tokens={"T2": box})) == []
        after = _obs(replace(_edited(_page()), tokens=tokens), _page(), undo=1, dirty=True)
        assert _codes_of_ocr(ref, op("redo"), after, Outcome(applied=True)) == codes


def test_an_undone_rotation_turns_the_lines_recognised_since():
    turned, size = _page(rotation=90, size=(20.0, 40.0)), (20.0, 40.0)
    for box, codes in ((LINE["T1"], []), ((16.0, 14.0, 19.0, 18.0), [("OCR_MOVED", False)])):
        ref = Reference(_obs())
        ref.check(op("rotate"), _obs(turned, _page(), undo=1, dirty=True), _rotated(_obs()))
        read = {"T1": (16.0, 14.0, 19.0, 18.0)}  # where ``LINE`` is on the turned page
        assert ref.check(op("ocr_apply"), _obs(replace(turned, tokens=read, size=size), _page(), undo=1, dirty=True),
                         Outcome(applied=True, page=1, tokens=read)) == []
        assert _codes_of_ocr(ref, op("undo"), _obs(_page(tokens={"T1": box}), _page(), redo=1, dirty=True), Outcome(applied=True)) == codes


def test_a_second_recognition_replaces_the_first_on_its_page_only():
    new = {"T2": (2.0, 9.0, 6.0, 12.0)}
    for page, here, codes in (
            (1, {1: new}, []), (1, {1: {**LINE, **new}}, [("OCR_KEPT", False)]),
            (2, {1: LINE, 2: new}, []), (2, {2: new}, [("OCR_LOST", False)])):
        seen = _obs(*(_page(tokens=dict(here.get(n, {}))) for n in (1, 2)), dirty=True)
        assert _codes_of_ocr(_planted(), op("ocr_apply"), seen, Outcome(applied=True, page=page, tokens=new)) == codes


def _harm(number: int = 1, **change):
    return lambda obs: replace(obs, pages={**obs.pages, number: replace(obs.pages[number], **change)})


OCR_FAULTS = {
    "nothing": (lambda obs: obs, []),
    "gone": (_harm(tokens={}), [("OCR_LOST", False)]),
    "moved": (_harm(tokens={"T1": (30.0, 1.0, 34.0, 4.0)}), [("OCR_MOVED", False)]),
    "larger": (_harm(tokens={"T1": (30.0, 14.0, 38.0, 20.0)}), [("OCR_MOVED", False)]),
    "twice": (_harm(doubled=frozenset({"T1"})), [("OCR_DOUBLED", False)]),
    "visible": (_harm(shown=frozenset({"T1"})), [("OCR_SHOWN", False)]),
    "on another page too": (_harm(2, tokens=LINE), [("OCR_STRAY", False)]),
    "on a page nobody edits": (lambda obs: replace(obs, elsewhere=frozenset({(7, "T1")})), [("OCR_STRAY", False)]),
}
OCR_STEPS = [op("text_edit"), op("text_edit", variant="rebuild"), op("vector_delete"), op("table_delete"), op("ocr_apply"),
             op("watermark"), op("rotate"), op("undo"), op("redo"), op("save_reopen"), op("save_reopen", variant="save"), op("tab_detach")]


def test_the_steps_below_are_all_there_are():
    assert {step.kind for step in OCR_STEPS} == set(KINDS)


@pytest.mark.parametrize("fault", OCR_FAULTS)
@pytest.mark.parametrize("step, before", [
    (step, before) for step in OCR_STEPS for before in (("text_edit", "table_delete") if step.kind in ("undo", "redo") else ("",))
], ids=lambda v: v.label() if isinstance(v, Op) else v)
def test_no_step_may_harm_recognised_text_unseen(step, fault, before):
    """Every operation times every harm.  The line lies outside the edited region; no such harm is a defect on record."""
    line = {"T1": (30.0, 14.0, 34.0, 17.0)}
    start, edited = _obs(_page(tokens=line), _page()), _obs(replace(_edited(_page()), tokens=line), _page())
    ref = Reference(start)
    if before:  # the step that is undone
        ref.check(op(before), edited, EDIT)
        if step.kind == "redo":
            ref.check(op("undo"), start, Outcome(applied=True))
    out = replace(EDIT, tokens={}, degrees=90, new_history=step.variant == "reopen", turned_back=start.pages[1])
    good = start if step.kind in ("undo", "ocr_apply") else edited
    if step.kind == "rotate":  # clockwise: what was at the bottom is at the left
        good = _obs(_page(tokens={"T1": (3.0, 30.0, 6.0, 34.0)}, rotation=90, size=(20.0, 40.0)), _page())
    harm, codes = OCR_FAULTS[fault]
    if before and fault == "on another page too":
        codes = [("OCR_BACK", False)]  # a line that neither state of the undone step holds
    assert _codes_of_ocr(ref, step, harm(good), out) == codes


@pytest.mark.parametrize("fault, code", [("on another page too", "REFUSED_BUT_CHANGED_OCR"), ("on a page nobody edits", "OCR_STRAY")])
def test_a_refused_step_may_not_write_recognised_text(fault, code):
    here = _with_token(_obs(), 1, "T1")
    found = Reference(here).check(op("rotate"), OCR_FAULTS[fault][0](here), Outcome(refused="no"))
    assert [v.code for v in found if not v.code.startswith("DIRTY")] == [code]


@pytest.mark.parametrize("pages, elsewhere, codes", [
    ({1: LINE}, (), []),
    ({1: LINE, 2: LINE}, (), ["OCR_STRAY"]),
    ({1: LINE}, ((7, "T1"),), ["OCR_STRAY"]),
    ({2: LINE}, (), ["OCR_MISSING", "OCR_STRAY"]),
    ({1: {**LINE, "T0": (2.0, 9.0, 6.0, 12.0)}}, (), ["OCR_STRAY"]),  # on the right page, but nobody recognised it
], ids=["right", "two pages", "a page nobody edits", "the wrong page", "another line"])
def test_a_recognition_writes_its_own_lines_on_its_own_page_only(pages, elsewhere, codes):
    seen = _obs(*(_page(tokens=dict(pages.get(n, {}))) for n in (1, 2)), elsewhere=frozenset(elsewhere), dirty=True)
    out = Outcome(applied=True, page=1, tokens=LINE)
    assert sorted(v.code for v in Reference(_obs()).check(op("ocr_apply"), seen, out)) == codes
    unsaved = Reference(_obs()).check(op("ocr_apply"), replace(seen, dirty=False), out)
    assert sorted(v.code for v in unsaved) == ["DIRTY_MISSING_OCR", *codes]


@pytest.mark.parametrize("box, codes", [
    (WITHIN, [("OCR_KEPT", False)]), ((11.0, 1.0, 16.0, 4.0), [("OCR_KEPT", False)]), (BESIDE, [])],
    ids=["within", "across the frame", "beside"])
def test_a_table_delete_takes_the_recognised_text_that_touches_the_table(box, codes):
    before, after = (_obs(replace(page, tokens={"T1": box}), _page()) for page in (_page(), _edited(_page())))
    assert _codes_of_ocr(Reference(before), op("table_delete"), after, EDIT) == codes


@pytest.mark.parametrize("degrees, box", [(90, (16.0, 14.0, 19.0, 18.0)), (180, (22.0, 16.0, 26.0, 19.0)), (270, (1.0, 22.0, 4.0, 26.0))])
def test_recognised_text_turns_with_its_page(degrees, box):
    size = (40.0, 20.0) if degrees == 180 else (20.0, 40.0)
    seen = _obs(_page(rotation=degrees, size=size, tokens={"T1": box}), _page())
    out = _rotated(_obs(), degrees=degrees)
    assert _codes_of_ocr(Reference(_with_token(_obs(), 1, "T1")), op("rotate"), seen, out) == []
    seen.pages[1].tokens["T1"] = tuple(v + 1 for v in box)
    assert _codes_of_ocr(Reference(_with_token(_obs(), 1, "T1")), op("rotate"), seen, out) == [("OCR_MOVED", False)]


def test_a_refused_step_may_not_move_recognised_text():
    before, seen = _with_token(_obs(), 1, "T1"), _with_token(_obs(), 1, "T1")
    seen.pages[1].tokens["T1"] = (14.0, 2.0, 18.0, 5.0)
    assert _codes_of_ocr(Reference(before), op("rotate"), seen, Outcome(refused="no")) == [("OCR_MOVED", False)]


@pytest.mark.parametrize("harm, code", [
    ({"tokens": {}}, "SAVED_OCR"), ({"tokens": {"T1": (14.0, 2.0, 18.0, 5.0)}}, "SAVED_OCR_MOVED"),
    ({"doubled": frozenset({"T1"})}, "SAVED_OCR_DOUBLED"), ({"shown": frozenset({"T1"})}, "SAVED_OCR_SHOWN"),
    ({"number": 2, "tokens": LINE}, "SAVED_OCR_STRAY"), ({"elsewhere": frozenset({(7, "T1")})}, "SAVED_OCR_STRAY")])
def test_the_recognised_text_of_the_file_is_that_of_the_screen(harm, code):
    here = _with_token(_obs(), 1, "T1")
    saved = replace(here, **harm) if "elsewhere" in harm else _harm(**harm)(here)
    found = Reference(here).check(op("save_reopen", variant="save"), here, Outcome(applied=True, saved=saved))
    assert _codes(found) == {code}


@pytest.mark.parametrize("step", [op("text_edit", variant="rebuild"), op("text_edit"), op("vector_delete"), op("table_delete")], ids=Op.label)
def test_what_is_drawn_under_recognised_text_is_no_part_of_the_edit(step):
    """The line reaches beyond the region of the step, on the edited text or not: it excuses no lost drawing and no lost
    picture there (a rebuild took the rules under such a line: U2-7)."""
    line = {"T1": (8.0, 4.0, 12.0, 16.0)}
    rebuild = step.variant == "rebuild"
    out = replace(EDIT, own=(2.0, 2.0, 10.0, 6.0) if step.kind == "text_edit" else None, keeps_look=not rebuild)
    before = _obs(_ink(_page(tokens=line, pictures=("a", "a")), 10, 14), _page())
    after = _obs(replace(_edited(_page(tokens=line, pictures=("a",)))), _page(), dirty=True, undo=1)
    found = {(v.code, known(v) is not None) for v in Reference(before).check(step, after, out)}
    assert {("OUTSIDE_PIXELS", False), ("PICTURE_LOST", False)} <= found


def test_defects_on_record_are_counted_by_their_code():
    rows = [{"case": "synthetic", "result": {"status": "ok", "steps": [], "violations": [], "known": k}} for k in (
        {"a defect": {"ONE_CODE/undo": 2}}, {"a defect": {"ONE_CODE/undo": 1, "ANOTHER/table_delete": 1}})]
    assert _summary(rows)["known"] == {"a defect": {"ONE_CODE/undo": 3, "ANOTHER/table_delete": 1}}


def test_the_saved_file_is_compared_with_the_screen():
    marks = (Mark("WM", (1,)),)
    marked = _ink(_page(), 9, 9).pixels
    shown = _obs(_page(marked=marked), _page(), marks=marks, dirty=True, undo=1)
    ref = Reference(_obs())
    assert ref.check(op("watermark"), shown, Outcome(applied=True, marks=marks)) == []
    good = _obs(_page(pixels=marked), _page(), marks=marks)
    clean = replace(shown, dirty=False)
    save = op("save_reopen", variant="save")
    assert ref.check(save, clean, Outcome(applied=True, saved=good)) == []
    cases = {
        "SAVED_PIXELS": _obs(_page(), _page(), marks=marks),
        "SAVED_MARKS": replace(good, marks=()),
        "SAVED_TEXT": _obs(_page(pixels=marked), _page(words=()), marks=marks),
        "SAVED_ENCRYPTION": replace(good, encryption="AES"),
        "SAVED_DAMAGED": replace(good, repaired=True),
        "SAVED_PAGE_COUNT": replace(good, page_count=1),
    }
    for code, saved in cases.items():
        assert _codes(ref.check(save, clean, Outcome(applied=True, saved=saved))) == {code}
    planted = Reference(_with_token(_obs(), 1, "T1"))
    here = _with_token(_obs(), 1, "T1")
    assert _codes(planted.check(save, here, Outcome(applied=True, saved=_obs()))) == {"SAVED_OCR"}


def test_the_text_of_a_saved_page_with_a_watermark_is_compared_too():
    marks, image, save = (Mark("WM1", (1,)),), _ink(_page(), 9, 9).pixels, op("save_reopen", variant="save")
    shown = _obs(_page(marked=image, marked_words=MARKED), _page(), marks=marks, dirty=True, undo=1)
    for words, codes in ((MARKED, set()), (MARKED[1:], {"SAVED_TEXT"}), (_page().words, {"SAVED_TEXT"})):
        ref = Reference(_obs())
        assert ref.check(op("watermark"), shown, Outcome(applied=True, marks=marks)) == []
        saved = _obs(_page(pixels=image, words=words), _page(), marks=marks)
        assert _codes(ref.check(save, replace(shown, dirty=False), Outcome(applied=True, saved=saved))) == codes


def test_a_moved_tab_keeps_its_unsaved_state_and_starts_a_new_history():
    moved = replace(GOOD, undo=0)
    assert _after_edit().check(op("tab_detach"), moved, Outcome(applied=True)) == []
    assert _codes(_after_edit().check(op("tab_detach"), replace(moved, dirty=False), Outcome(applied=True))) == {
        "DIRTY_MISSING"}
    for dirty, codes in ((True, set()), (False, {"DIRTY_MISSING"})):  # recognised text is unsaved work like any other
        assert _codes(_planted().check(op("tab_detach"), _with_token(_obs(), 1, "T1", dirty=dirty), Outcome(applied=True))) == codes


def test_a_dirty_flag_that_is_wrong_is_reported_once():
    ref = Reference(_obs())
    assert _codes(ref.check(op("undo"), _obs(dirty=True), Outcome())) == {"DIRTY_SPURIOUS"}
    assert ref.check(op("redo"), _obs(dirty=True), Outcome()) == []


def _edit_and_undo(ref: Reference) -> list[set[str]]:
    """An edit and its undo in an app whose flag was stuck on "unsaved" before."""
    return [_codes(ref.check(op("text_edit"), GOOD, EDIT)),
            _codes(ref.check(op("undo"), _obs(redo=1, dirty=True), Outcome(applied=True)))]


def test_a_flag_stuck_on_unsaved_stays_one_finding_until_the_app_clears_it():
    """run4: the flag a moved tab brought along came back as a new defect of a later undo."""
    ref = Reference(_obs())
    assert _codes(ref.check(op("tab_detach"), _obs(dirty=True), Outcome(applied=True))) == {"DIRTY_SPURIOUS"}
    assert _edit_and_undo(ref) == [set(), set()]
    # once the app said "saved", the same flag is a new finding
    assert ref.check(op("redo"), _obs(redo=1), Outcome(refused="no"))  # a refused redo is named; the flag is right again
    assert _codes(ref.check(op("rotate"), _obs(redo=1, dirty=True), Outcome(refused="no"))) == {
        "DIRTY_SPURIOUS_AFTER_WRITE"}
    # and so is one that survives a save
    ref = Reference(_obs())
    ref.check(op("tab_detach"), _obs(dirty=True), Outcome(applied=True))
    still = _obs(dirty=True)
    assert _codes(ref.check(op("save_reopen", variant="save"), still, Outcome(applied=True, saved=still))) == {"DIRTY_SPURIOUS"}


def test_a_lost_flag_is_named_after_a_stuck_one():
    ref = Reference(_obs())
    ref.check(op("tab_detach"), _obs(dirty=True), Outcome(applied=True))
    assert _codes(ref.check(op("text_edit"), replace(GOOD, dirty=False), EDIT)) == {"DIRTY_MISSING"}


def test_a_moved_tab_is_the_defect_on_record_only_after_a_write():
    def moved(ref: Reference) -> list[tuple[str, bool]]:
        return [(v.code, known(v) is not None) for v in ref.check(op("tab_detach"), _obs(dirty=True), Outcome(applied=True))]

    assert moved(Reference(_obs())) == [("DIRTY_SPURIOUS", False)]
    undone = _after_edit()
    assert undone.check(op("undo"), _obs(redo=1), Outcome(applied=True)) == []
    assert moved(undone) == [("DIRTY_SPURIOUS_AFTER_WRITE", True)]
    assert moved(undone) == []  # moved again with the flag it brought along: the same finding


def test_the_paths_of_a_page_are_read_as_displayed_and_empty_ones_as_empty():
    """64 paths of ``cad_rotated`` draw nothing; their empty box lay "inside" every table once the page was turned."""
    import fitz

    from scripts.seqfuzz.observe import page_obs

    doc = fitz.open()
    page = doc.new_page(width=200, height=100)
    page.set_rotation(90)
    fitz.TOOLS._insert_contents(page, b"q 0 0 1 RG 10 70 30 20 re B 5 5 m S Q\n", True)
    kept = page_obs(page).paths
    assert len(kept) == 3 and (0.0, 0.0, 0.0, 0.0) in kept
    assert (70.0, 10.0, 90.0, 40.0) in kept  # the fill: 10 to 30 pt below the top, turned clockwise


def test_recognised_text_is_found_on_the_pages_that_are_not_observed():
    import fitz

    from scripts.seqfuzz.observe import tokens_elsewhere

    doc = fitz.open()
    for turn in (0, 90, 0):
        page = doc.new_page(width=200, height=200)
        page.set_rotation(turn)
        page.insert_text((20, 50), "OCRQ0001Z", render_mode=3)
    assert tokens_elsewhere(doc, (1,)) == {(2, "OCRQ0001Z"), (3, "OCRQ0001Z")}
    assert tokens_elsewhere(doc, (1, 2, 3)) == set()


def test_looking_at_a_page_does_not_change_how_it_is_drawn():
    """Hashing a picture made the next drawing of ``cad`` differ in 6,891 pixels: a stale copy that was none."""
    import fitz

    from scripts.seqfuzz.observe import page_obs, raster, scale_for

    noise = np.random.default_rng(1).integers(0, 256, (540, 540, 3), np.uint8).tobytes()
    doc = fitz.open()
    page = doc.new_page(width=200, height=200)
    page.insert_image(fitz.Rect(20, 20, 118, 118), pixmap=fitz.Pixmap(fitz.csRGB, 540, 540, noise, False))
    data = doc.tobytes()

    def drawn(look: bool) -> np.ndarray:
        fitz.TOOLS.store_shrink(100)
        copy = fitz.open("pdf", data)
        if look:
            assert len(page_obs(copy[0]).pictures) == 1
        scale = scale_for(copy[0].rect)
        return raster(copy[0].get_pixmap(matrix=fitz.Matrix(scale, scale), alpha=False))

    assert changed_pixels(drawn(False), drawn(True), delta=0) == (0, 0)


@pytest.mark.parametrize("old, new, room", [
    ("filler", "Fz001", 38.0),  # fewer letters and wider: 22 pt become 33 pt, and the last one lies past the old end
    ("Cell", "Fz001", 38.0),
    ("filler", "rellif", 0.0),  # the same letters are as wide as before
    ("wide words here", "Fz001", 0.0),
])
def test_wider_text_has_room_however_few_letters_it_has(old, new, room):
    assert room_for(old, new, 12.0, 60.0 if len(old) > 6 else 22.0) == room


# ---------------------------------------------------------------------------- the screen and the lock of the file


def _screen_findings(monkeypatch, shown: dict[int, np.ndarray], *, at: int = 0, visible: tuple[int, int] = (0, 0)) -> list[str]:
    """The real check, with the image of each page made up.  Two white pages, 40 x 20, with a line of one light grey level."""
    from types import SimpleNamespace

    from PySide6.QtGui import QImage

    monkeypatch.setattr(driver_mod, "SCREEN_WAIT_S", 0.0)
    page = _screen()
    items = []
    for index in range(max(shown) + 1):
        have = shown.get(index)
        image = QImage() if have is None else QImage(have.tobytes(), have.shape[1], have.shape[0], have.shape[1] * 3, QImage.Format.Format_RGB888).copy()
        items.append(SimpleNamespace(pixmap=lambda image=image: SimpleNamespace(toImage=lambda: image)))
    found: list[str] = []
    fake = SimpleNamespace(
        view=SimpleNamespace(current_page=at, scale=1.0, page_items=items, visible_page_range=lambda: visible),
        _true_image=lambda _n, _s: page,
        _pump=lambda _s: None, _bad=lambda code, detail: found.append(f"{code} {detail.partition(':')[0]}"))
    fake._shown = lambda index: Driver._shown(fake, index)
    Driver._check_screen(fake)
    return found


def _screen(ink: int | None = None) -> np.ndarray:
    page = np.full((200, 400, 3), 255, np.uint8)
    if ink is not None:
        page[7, 9] = ink
    return page


@pytest.mark.parametrize("shown, findings", [
    (_screen(), []),
    (_screen(250), []),  # drawing the same page twice may differ by 5
    (_screen(240), ["STALE_SCREEN page 1"]),  # one pixel of 80,000 is an old image
    (_screen(0), ["STALE_SCREEN page 1"]),
    (_screen()[::2, ::2], ["STALE_SCREEN page 1"]),  # the quick image that the sharp one never replaced
    (None, ["STALE_SCREEN page 1"]),
], ids=["right", "noise", "one faint pixel", "one pixel", "half size", "no image"])
def test_the_screen_shows_the_page_pixel_for_pixel(monkeypatch, shown, findings):
    assert _screen_findings(monkeypatch, {0: shown}) == findings


def test_every_page_in_the_viewport_is_looked_at(monkeypatch):
    pages = {0: _screen(), 1: _screen(0), 2: _screen(0)}
    assert _screen_findings(monkeypatch, pages) == []  # out of sight: the app draws it when it comes into view
    assert _screen_findings(monkeypatch, pages, visible=(0, 1)) == ["STALE_SCREEN page 2"]
    assert _screen_findings(monkeypatch, pages, at=2) == ["STALE_SCREEN page 3"]


def _locked(path, user: str = "u", owner: str = "o", **options) -> dict[str, str] | None:
    import fitz

    doc = fitz.open()
    doc.new_page()
    path.write_bytes(doc.tobytes(**{"encryption": fitz.PDF_ENCRYPT_AES_256, "user_pw": user, "owner_pw": owner, **options}))
    return raw_encryption(path)


def test_the_lock_of_a_file_is_compared_with_the_passwords_in_it(tmp_path):
    import fitz

    path = tmp_path / "a.pdf"
    before = _locked(path)
    doc = fitz.open(path)
    doc.authenticate("u")
    (tmp_path / "b.pdf").write_bytes(doc.tobytes(encryption=fitz.PDF_ENCRYPT_KEEP))
    doc.close()
    assert lock_changes(before, raw_encryption(tmp_path / "b.pdf")) == ""  # a save keeps it to the letter
    assert "asks for a password" in lock_changes(before, _locked(path, user=""))
    for changed in ({"user": "x"}, {"owner": "x"}):
        found = lock_changes(before, _locked(path, **changed))
        assert " O" in found and " U" in found and "asks" not in found
    assert lock_changes(before, _locked(path, encryption=fitz.PDF_ENCRYPT_NONE)) == "encrypted before, not encrypted now"
    assert lock_changes(None, before) == "not encrypted before, encrypted now"
    assert lock_changes(None, None) == ""


def test_only_the_target_of_a_save_may_change_on_disk(tmp_path):
    from types import SimpleNamespace

    old, new = tmp_path / "document.pdf", tmp_path / "saved001.pdf"
    old.write_bytes(b"first")
    new.write_bytes(b"second")
    fake = SimpleNamespace(files={path: _digest(path) for path in (old, new)})

    def named() -> list[tuple[str, str]]:
        return [(v.signature, v.detail.partition(":")[0]) for v in Driver._files_touched(fake, "save_reopen")]

    assert named() == []
    old.write_bytes(b"FIRST")  # as long as before
    assert named() == [("FILE_TOUCHED/save_reopen", "document.pdf")]
    assert named() == []  # once
    new.unlink()
    assert named() == [("FILE_TOUCHED/save_reopen", "saved001.pdf")]


# ---------------------------------------------------------------------------- what the driver reads from the system


def test_an_error_is_the_apps_only_when_the_app_raised_it():
    from model.edit_requests import MoveTextRequest

    def caught(call) -> BaseException:
        with pytest.raises(Exception) as info:
            call()
        return info.value

    from utils.preferences import UserPreferences

    assert raised_in_product(caught(lambda: MoveTextRequest())) == ""  # a wrong call is the caller's error
    assert raised_in_product(caught(lambda: [][1])) == ""
    assert raised_in_product(caught(lambda: UserPreferences(store=object()).get_theme()))  # inside the app


@pytest.mark.parametrize("paints, widths, expected", [
    (["f"], [float("nan")], 0.0),  # layout page 1: a fill under a pen the index does not know
    (["f*", "F", "S"], [9.0, float("nan"), 2.0], 2.0),
    (["b*", "s"], [3.0, 1.0], 3.0),
    (["B"], [float("nan")], None),
    (["S", "S"], [1.0, float("nan")], None),
    ([], [], 0.0),
])
def test_only_a_stroke_has_a_pen_and_an_unknown_one_has_no_bound(paints, widths, expected):
    assert pen_width(paints, widths) == expected


def test_a_region_that_is_not_a_number_is_never_a_checked_region():
    with pytest.raises(ValueError):
        changed_pixels(_page().pixels, _page().pixels, outside=[(float("nan"),) * 4])


@pytest.mark.parametrize("born, expected", [
    (99, []),  # older than its parent: an earlier owner of the id started it (copilotapp.exe in run3)
    (100, ["child.exe (8)"]),
    (101, ["child.exe (8)"]),
])
def test_a_process_older_than_its_parent_is_not_its_child(monkeypatch, born, expected):
    monkeypatch.setattr(winproc.sys, "platform", "win32")
    monkeypatch.setattr(winproc, "_processes", lambda: {
        7: (1, 100, "me.exe"), 8: (7, born, "child.exe"), 9: (1, 200, "other.exe")})
    assert winproc.children(7) == expected


@pytest.mark.skipif(sys.platform != "win32", reason="reads the Windows process list")
def test_the_start_of_every_process_is_known():
    """Also of those that Windows does not let this program open: a two days old MicrosoftEdgeUpdate.exe, whose parent's id
    a run had got, was reported as a leak of that run."""
    running = winproc._processes()
    assert os.getpid() in running and 4 in running  # this process, and the kernel's own
    assert [name for pid, (_, born, name) in running.items() if pid and born <= 0] == []


@pytest.mark.skipif(sys.platform != "win32", reason="reads the Windows process list")
def test_a_real_child_is_seen_while_it_lives():
    child = subprocess.Popen([sys.executable, "-c", "input()"], stdin=subprocess.PIPE)
    try:
        assert any(name.endswith(f"({child.pid})") for name in winproc.children(os.getpid()))
    finally:
        child.communicate(b"\n")
    assert not any(name.endswith(f"({child.pid})") for name in winproc.children(os.getpid()))


@pytest.mark.parametrize("code, written, status", [
    (None, b'{"status": "ok", "viola', "timeout"),  # killed while it wrote its answer
    (3, b"", "crash"),
    (3, b'{"detail": "\xe4', "crash"),  # cut inside a character
    (0, b'{"status": "ok", "viola', "harness"),  # the child ended as it should: the answer is the fuzzer's own fault
])
def test_an_answer_that_cannot_be_read_is_a_result_and_not_a_stop(monkeypatch, code, written, status):
    def child(command, **options):
        (Path(command[-1]).parent / "result.json").write_bytes(written)
        if code is None:
            raise subprocess.TimeoutExpired(command, options["timeout"])
        return subprocess.CompletedProcess(command, code)

    monkeypatch.setattr(runner.subprocess, "run", child)
    result = runner.run_sequence("synthetic", [], timeout=1)
    assert result["status"] == status and result["known"] == {} and result["steps"] == []
    assert signature(result) == (None if status == "harness" else f"{status.upper()}/process")
    assert "result.json" in result["error"]
    assert _summary([{"case": "synthetic", "result": result}])["status"] == {status: 1}
