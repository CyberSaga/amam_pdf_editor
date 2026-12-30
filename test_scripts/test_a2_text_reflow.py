"""Tier 2R line breaker: hand-computed layouts and an independent twin."""
from __future__ import annotations

import random

import pytest

from model.text_reflow import (
    FIT_TOLERANCE,
    HANG_MARKS,
    MAX_SHARE_EM,
    NO_LINE_END,
    NO_LINE_START,
    Frame,
    LineSpan,
    SourceLine,
    Token,
    UnbreakableOverflow,
    break_lines,
    detect_justification,
    natural_width,
    place_line,
)


def tokens(text: str, em: float = 10.0) -> list[Token]:
    """CJK is one em wide; Latin half an em; every CJK/CJK gap takes share."""
    out: list[Token] = []
    for at, char in enumerate(text):
        wide = ord(char) > 0x2000
        before = text[at - 1] if at else ""
        out.append(
            Token(
                key=at, text=char, advance=em if wide else em / 2, size=em,
                ink_right=(em * 0.3 if char in HANG_MARKS else em if wide else em / 2),
                space=char == " ",
                opportunity=bool(at) and (wide or ord(before) > 0x2000 or before == " "),
                share=bool(at) and wide and ord(before) > 0x2000,
            )
        )
    return out


def lay(text: str, width: float, frame: Frame | None = None) -> list[str]:
    toks = tokens(text)
    frame = frame or Frame(width)
    spans = break_lines(toks, 0, len(toks), lambda _i: width, frame)
    return [text[s.start : s.end] for s in spans]


def test_cjk_breaks_at_the_last_glyph_that_fits() -> None:
    assert lay("一二三四五六七", 30.0) == ["一二三", "四五六", "七"]


def test_the_fit_tolerance_is_the_only_overflow_allowed() -> None:
    assert lay("一二三四", 30.0 - FIT_TOLERANCE + 0.01) == ["一二三", "四"]
    assert lay("一二三四", 30.0 - FIT_TOLERANCE - 0.01) == ["一二", "三四"]


def test_a_latin_word_moves_down_whole_and_its_space_hangs() -> None:
    # "ab " = 10 pt of text + a space that does not count; "cde" = 15.
    assert lay("ab cde", 15.0) == ["ab ", "cde"]


def test_a_closing_mark_takes_the_glyph_before_it_down_without_hang_room() -> None:
    assert lay("一二三，四", 30.0) == ["一二", "三，四"]


def test_a_closing_mark_hangs_when_its_whole_advance_has_room() -> None:
    assert lay("一二三，四", 30.0, Frame(30.0, hang_room=10.0)) == ["一二三，", "四"]
    assert lay("一二三，四", 30.0, Frame(30.0, hang_room=9.9)) == ["一二", "三，四"]


def test_a_mark_after_white_space_does_not_hang() -> None:
    # The mark ends at 35 pt; counting the text before the spaces says 25.
    toks = tokens("「b  ，一")
    with pytest.raises(UnbreakableOverflow):
        break_lines(toks, 0, len(toks), lambda _i: 33.0, Frame(33.0))


def test_an_opening_bracket_never_ends_a_line() -> None:
    assert lay("一二（三四）", 30.0) == ["一二", "（三", "四）"]


def test_a_unit_wider_than_the_line_is_refused() -> None:
    with pytest.raises(UnbreakableOverflow):
        lay("abcdefgh", 15.0)


def test_the_first_line_has_its_own_width() -> None:
    toks = tokens("一二三四五")
    widths = [20.0, 30.0]
    spans = break_lines(toks, 0, 5, lambda i: widths[min(i, 1)], Frame(30.0))
    assert [(s.start, s.end) for s in spans] == [(0, 2), (2, 5)]


def test_justification_spreads_the_slack_over_the_share_pairs() -> None:
    toks = tokens("一二三四")
    frame = Frame(right=103.0, justified=True)
    xs, share = place_line(toks, LineSpan(0, 3, False), 70.0, frame)
    assert share == pytest.approx(1.5)  # 33 - 30 over two gaps
    assert xs == pytest.approx([70.0, 81.5, 93.0])
    xs, share = place_line(toks, LineSpan(0, 3, True), 70.0, frame)
    assert share == 0.0
    assert xs == pytest.approx([70.0, 80.0, 90.0])


def test_a_gap_over_half_an_em_stays_ragged() -> None:
    toks = tokens("一二三")
    limit = 20.0 + MAX_SHARE_EM * 10.0
    assert place_line(toks, LineSpan(0, 2, False), 0.0, Frame(limit, justified=True))[1] == 5.0
    assert (
        place_line(toks, LineSpan(0, 2, False), 0.0, Frame(limit + 0.1, justified=True))[1] == 0.0
    )


def _spread(text: str, lines: list[tuple[int, int]], share: list[float]) -> list[Token]:
    out = []
    for token in tokens(text):
        line = next(n for n, (a, b) in enumerate(lines) if a <= token.key < b)
        starts = token.key == lines[line][0]
        lead = share[line] if token.share and not starts else 0.0
        out.append(Token(**{**token.__dict__, "lead": lead}))
    return out


def test_a_short_last_line_still_shows_justification() -> None:
    text = "一二三四五六七八九"
    cuts = [(0, 4), (4, 8), (8, 9)]
    classes = [None] + ["cjk"] * 8

    def detect(share: list[float]) -> bool:
        toks = _spread(text, cuts, share)
        # Line 2 is one em wider in type, so equal ends need unequal gaps.
        lines = [SourceLine(a, b, x, b == 9) for (a, b), x in zip(cuts, (0.0, 1.5, 0.0))]
        return detect_justification(toks, lines, classes, [0.0] * 9, 43.0).justified

    assert detect([1.0, 0.5, 0.0])
    # The same widening on every line is tracking until the last line denies it.
    assert not detect([1.0, 1.0, 0.0])


def _detect(share: list[float], right: float):
    text = "一二三四五六七八九十百千"
    cuts = [(0, 4), (4, 8), (8, 12)]
    toks = _spread(text, cuts, share)
    lines = [SourceLine(a, b, 0.0, b == 12) for a, b in cuts]
    classes = [None] + ["cjk"] * 11
    return detect_justification(toks, lines, classes, [0.0] * 12, right)


def test_even_widening_on_every_inner_line_is_justification() -> None:
    found = _detect([1.0, 1.0, 0.0], 43.0)
    assert found.justified
    assert found.line_shares == pytest.approx((1.0, 1.0, 0.0))


def test_lines_that_miss_the_edge_are_ragged() -> None:
    assert not _detect([1.0, 0.2, 0.0], 43.0).justified


def test_unwidened_lines_are_not_called_justified() -> None:
    assert not _detect([0.0, 0.0, 0.0], 40.0).justified


# -------------------------------------------------------------------- twin


def _twin(toks: list[Token], width: float, room: float) -> list[tuple[int, int]] | None:
    """Second implementation, written from the design text: longest prefix.

    For each line it tries every legal end from the far side, where the module
    walks forward unit by unit.
    """

    def legal(at: int) -> bool:
        if at == len(toks):
            return True
        if not toks[at].opportunity or toks[at].space or toks[at].text in NO_LINE_START:
            return False
        left = [t for t in toks[:at] if not t.space]
        return not (left and left[-1].text in NO_LINE_END)

    def fits(a: int, b: int) -> bool:
        shown = toks[a:b]
        while shown and shown[-1].space:
            shown = shown[:-1]
        total = sum(t.advance for t in shown)
        if total <= width + FIT_TOLERANCE:
            return True
        if len(shown) < 2 or shown[-1].text not in HANG_MARKS or shown[-2].space:
            return False
        body = total - shown[-1].advance
        if body > width + FIT_TOLERANCE:
            return False
        return body - width + max(shown[-1].advance, shown[-1].ink_right) <= room

    out: list[tuple[int, int]] = []
    start = 0
    while start < len(toks):
        ends = [e for e in range(len(toks), start, -1) if legal(e) and fits(start, e)]
        if not ends:
            return None
        out.append((start, ends[0]))
        start = ends[0]
    return out


def test_an_independent_breaker_agrees_on_500_random_paragraphs() -> None:
    rng = random.Random(20261224)
    refused = 0
    for _case in range(500):
        text = "".join(
            rng.choice("一二三四五六七八，。（）「」ab cd ") for _ in range(rng.randint(1, 40))
        ).strip() or "一"
        width = rng.choice([25.0, 33.0, 47.5, 60.0, 88.0])
        room = rng.choice([0.0, 4.0, 10.0])
        toks = tokens(text)
        expected = _twin(toks, width, room)
        try:
            spans = break_lines(toks, 0, len(toks), lambda _i: width, Frame(width, room))
            got = [(s.start, s.end) for s in spans]
        except UnbreakableOverflow:
            got = None
        assert got == expected, (text, width, room)
        refused += got is None
    assert 0 < refused < 250  # both outcomes are exercised


def test_natural_width_counts_leads_between_glyphs_only() -> None:
    toks = [Token(0, "一", 10.0, lead=9.0), Token(1, "二", 10.0, lead=1.0)]
    assert natural_width(toks, 0, 2) == 21.0
