from __future__ import annotations

import itertools
import re
import time

import pytest

from model.content_scan import verify_cm_span
from model.text_commit import pdf_lexer, transforms
from model.text_commit.pdf_lexer import TokenKind, lex_content_stream
from model.vector_paths.move import _CM_OPERANDS

_OLD_NUMBER_RE = re.compile(rb"\A[+-]?(?:\d+\.?\d*|\.\d+)\Z")
_OLD_TRANSFORM_RE = re.compile(r"^[+-]?(?:[0-9]+\.?[0-9]*|\.[0-9]+)$")

_HAND_CASES = [
    b"1", b"-1", b"+.5", b"1.", b".", b"-", b"1.2.3", b"00012", b"1e5", b"",
    b"+", b"+-1", b"-.", b"-.5", b"5.5", b"1\n", b"0" * 50,
]


def _words(alphabet: bytes, max_len: int):
    for n in range(max_len + 1):
        for combo in itertools.product(alphabet, repeat=n):
            yield bytes(combo)


def test_number_classifier_matches_old_regex_exhaustively():
    for word in itertools.chain(_HAND_CASES, _words(b"+-.0123x", 6)):
        assert bool(pdf_lexer._NUMBER_RE.match(word)) == bool(_OLD_NUMBER_RE.match(word)), word


def test_transform_number_regex_matches_old_regex():
    alphabet = b"+-.0123x\n"
    for word in itertools.chain(_HAND_CASES, _words(alphabet, 5)):
        text = word.decode("latin-1")
        assert bool(transforms._PDF_NUMBER_RE.match(text)) == bool(_OLD_TRANSFORM_RE.match(text)), word


def test_long_digit_word_lexes_in_linear_time():
    n = 40_000
    data = b"BT ET\n" + b"0" * n + b"x\n"
    for coalesce in (False, True):
        start = time.perf_counter()
        tokens = list(lex_content_stream(data, coalesce_inert=coalesce))
        elapsed = time.perf_counter() - start
        assert elapsed < 0.5, f"coalesce_inert={coalesce}: {elapsed:.2f}s"
        assert b"".join(data[t.start:t.end] for t in tokens) == data
    plain = list(lex_content_stream(data))
    word = [t for t in plain if t.end - t.start == n + 1]
    assert len(word) == 1 and word[0].kind is TokenKind.OPERATOR


@pytest.mark.parametrize("head", [b"BI ", b"BI /W ", b"BI /D [ 1."])
def test_long_digit_word_in_an_inline_image_is_linear(head):
    """The dictionary of an inline image has its own number syntax (``inline_image_boundary``)."""
    data = head + b"0" * 40_000 + b"x\n"
    for coalesce in (False, True):
        start = time.perf_counter()
        tokens = list(lex_content_stream(data, coalesce_inert=coalesce))
        assert time.perf_counter() - start < 0.5
        assert b"".join(data[t.start:t.end] for t in tokens) == data


def test_long_digit_cm_span_is_refused_in_linear_time():
    stream = b"1 0 0 1 0 " + b"0" * 40_000 + b"x cm"
    start = time.perf_counter()
    assert verify_cm_span(stream, (0, len(stream) - 3)) is None
    assert time.perf_counter() - start < 0.5


def test_long_digit_move_operands_are_refused_in_linear_time():
    for operands in (b"1 0 0 1 0 " + b"0" * 40_000 + b"x", b"1 0 0 1 " + b"0" * 40_000 + b"x 0"):
        start = time.perf_counter()
        assert _CM_OPERANDS.fullmatch(operands) is None
        assert time.perf_counter() - start < 0.5


def test_move_operands_match_the_old_regex():
    number = rb"[+-]?(?:\d+\.?\d*|\.\d+)"
    ws = rb"[\x00\t\n\x0c\r ]+"
    old = re.compile(rb"(?:" + number + ws + rb"){4}(" + number + rb")" + ws + rb"(" + number + rb")")
    for word in itertools.chain(_HAND_CASES, _words(b"+-.01x ", 5)):
        for operands in (b"1 0 0 1 " + word + b" 5", b"1 0 0 1 5 " + word, word + b" 0 0 1 5 5"):
            new, was = _CM_OPERANDS.fullmatch(operands), old.fullmatch(operands)
            assert (new and new.regs) == (was and was.regs), operands


def test_long_digit_word_still_a_number_when_pure():
    data = b"0" * 40_000 + b" "
    tokens = [t for t in lex_content_stream(data) if t.kind is not TokenKind.WHITESPACE]
    assert len(tokens) == 1 and tokens[0].kind is TokenKind.NUMBER


def test_transform_number_regex_is_linear():
    text = "0" * 40_000 + "x"
    start = time.perf_counter()
    assert transforms._PDF_NUMBER_RE.match(text) is None
    assert time.perf_counter() - start < 0.5
