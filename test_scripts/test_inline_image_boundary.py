"""The end of an inline image is proved from the bytes or refused (lane A5, plans/inline-image-boundary.md).

``test_the_proof_and_mupdf_agree`` holds the prover to the renderer; the other tests pin each rung, each refusal and
the three consumers (text replay, vector scanner, image scanner).
"""
from __future__ import annotations

import base64
import itertools
import random
import re
import time
import zlib

import fitz
import pytest

from model.content_scan import scan_stream
from model.inline_image_boundary import _WORD_VALUE, inline_image_end
from model.inline_image_resources import device_space_redefined
from model.pdf_content_ops import serialize_tokens, tokenize_content_stream
from model.text_commit.dto import CommitStatus, RejectReason
from model.text_commit.engine import PlanRejection, TieredCommitEngine
from model.text_commit.pdf_lexer import TokenKind, lex_content_stream
from model.vector_paths.scan import PathFlag, scan_page
from test_scripts.speed_limits import time_limit, untraced

GHOST = b" EI 50 50 5 5 re f "
TAIL = b" 10 10 5 5 re f "
IDENTITY = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)


def _gray(n: int) -> bytes:
    return b"/W %d /H 1 /BPC 8 /CS /G" % n


def _image(entries: bytes, payload: bytes, sep: bytes = b" ", end: bytes = b"\nEI") -> bytes:
    return b"BI " + entries + b" ID" + sep + payload + end


def _a85(raw: bytes) -> bytes:
    return base64.a85encode(raw) + b"~>"


def _run_length(raw: bytes) -> bytes:
    return b"".join(bytes([len(raw[i : i + 128]) - 1]) + raw[i : i + 128] for i in range(0, len(raw), 128)) + b"\x80"


S20 = b"\x80" * 20
PROVED = {
    "raw": _image(_gray(20), S20),
    "raw, payload holds EI": _image(_gray(len(GHOST)), GHOST),
    "raw, CR LF after ID": _image(_gray(20), S20, sep=b"\r\n"),
    "raw, no space before EI": _image(_gray(20), S20, end=b"EI"),
    "long names": _image(b"/Width 20 /Height 1 /BitsPerComponent 8 /ColorSpace /DeviceGray", S20),
    "mask": _image(b"/W 9 /H 2 /IM true /D [1 0]", b"\x80" * 4),
    "mask with a gray space": _image(b"/W 9 /H 2 /IM true /BPC 1 /CS /DeviceGray", b"\x80" * 4),
    "indexed": _image(b"/W 20 /H 1 /BPC 8 /CS [/I /RGB 1 <000000 ffffff>]", S20),
    "indexed, string table": _image(rb"/W 20 /H 1 /BPC 8 /CS [/Indexed /DeviceGray 1 (\(b)]", S20),
    "length agrees": _image(_gray(20) + b" /L 20", S20),
    "flate": _image(_gray(20) + b" /F /Fl", zlib.compress(S20)),
    "flate, stored, payload holds EI": _image(_gray(60) + b" /F /Fl", zlib.compress(GHOST + b"\x80" * 41, 0)),
    "flate, png predictor": _image(
        _gray(20) + b" /F /Fl /DP <</Predictor 15 /Columns 20>>", zlib.compress(b"\x00" + S20)
    ),
    "ascii85": _image(_gray(20) + b" /F /A85", _a85(S20)),
    "ascii85 of flate": _image(_gray(20) + b" /F [/A85 /Fl]", _a85(zlib.compress(S20))),
    "ascii85, a line is EI": _image(_gray(80) + b" /F /A85", b"s8W-!" * 9 + b"\nEI\nabc" + b"s8W-!" * 10 + b"~>"),
    "asciihex": _image(_gray(20) + b" /F /AHx", b"80" * 20 + b">"),
    "run length": _image(_gray(20) + b" /F /RL", _run_length(S20)),
    "run length, payload holds EI": _image(_gray(60) + b" /F /RL", _run_length(GHOST + b"\x80" * 41)),
}
REFUSED = {
    "no EI at the computed end": _image(_gray(4), S20),
    "too few bytes": _image(_gray(400), S20),
    "named colour space": _image(b"/W 20 /H 1 /BPC 8 /CS /CS0", S20),
    "no colour space": _image(b"/W 20 /H 1 /BPC 8", S20),
    "no bit depth": _image(b"/W 20 /H 1 /CS /G", S20),
    "no height": _image(b"/W 20 /BPC 8 /CS /G", S20),
    "duplicate key": _image(_gray(20) + b" /W 20", S20),
    "duplicate key, long name": _image(_gray(20) + b" /Width 20", S20),
    "unknown key": _image(_gray(20) + b" /Foo 1", S20),
    "length disagrees": _image(_gray(20) + b" /L 19", S20),
    "length alone": _image(b"/W 20 /H 1 /F /LZW /L 20", S20),
    "lzw": _image(_gray(20) + b" /F /LZW", S20),
    "ccitt": _image(b"/W 8 /H 1 /IM true /F /CCF", S20),
    "mask of eight bits": _image(b"/W 8 /H 20 /IM true /BPC 8", S20),
    "flate too short": _image(_gray(30) + b" /F /Fl", zlib.compress(S20)),
    "flate, bad checksum": _image(_gray(20) + b" /F /Fl", zlib.compress(S20)[:-1] + b"\x00"),
    "flate, cut": _image(_gray(20) + b" /F /Fl", zlib.compress(S20)[:-3]),
    # MuPDF stops decoding at the last sample and finds the EI in what is left
    "flate, EI past the samples": _image(_gray(4) + b" /F /Fl", zlib.compress(S20 + GHOST + S20, 0)),
    "ascii85, EI past the samples": _image(_gray(4) + b" /F /A85", b"s8W-!" * 20 + b"\nEI \n" + b"s8W-!" * 9 + b"~>"),
    "run length, EI past the samples": _image(_gray(4) + b" /F /RL", _run_length(S20 + GHOST + S20)),
    "ascii85 without its >": _image(_gray(20) + b" /F /A85", _a85(S20)[:-1] + b" "),
    # MuPDF does not read three run-length layers to the end: it takes the EI inside the data
    "three layers, payload holds EI": _image(
        _gray(60) + b" /F [/RL /RL /RL]", _run_length(_run_length(_run_length(GHOST + b"\x80" * 41)))
    ),
    "three layers": _image(_gray(20) + b" /F [/AHx /A85 /Fl]", (_a85(zlib.compress(S20))).hex().encode() + b">"),
    "EI glued to a word": _image(_gray(20), S20, end=b"\nEIx"),
    "string key": b"BI (W) 1 ID x EI",
    "no ID": b"BI /W 1 /H 1 ",
    "unbalanced array": b"BI /W 1 /D ] ID x EI",
}


@pytest.mark.parametrize("name", PROVED)
def test_a_proved_image_ends_at_its_own_ei(name: str) -> None:
    data = PROVED[name]
    image = inline_image_end(data + TAIL, 2)
    assert image is not None
    assert (image.ei_start, data[image.id_start : image.id_start + 2]) == (len(data) - 2, b"ID")


@pytest.mark.parametrize("name", REFUSED)
def test_an_end_that_is_not_proved_is_refused(name: str) -> None:
    assert inline_image_end(REFUSED[name] + TAIL, 2) is None


#: MuPDF throws such an image out and runs its data as operators, whatever the filter says about the data's end
BAD_ENTRIES = {
    "no height": {b"/H": None},
    "no width": {b"/W": None},
    "zero width": {b"/W": b"0"},
    "width is a name": {b"/W": b"/x"},
    "a depth of 32": {b"/BPC": b"32"},
    "a depth of 3": {b"/BPC": b"3"},
    "a depth of 0": {b"/BPC": b"0"},
    "a space of the resources": {b"/CS": b"/CS0"},
    "a space that is a number": {b"/CS": b"7"},
    "a space in an array": {b"/CS": b"[/DeviceGray]"},
    "indexed over a resource": {b"/CS": b"[/I /CS0 1 <000000ffffff>]"},
    "indexed over an array": {b"/CS": b"[/I [/DeviceRGB] 1 <000000ffffff>]"},
    "indexed, limit is a name": {b"/CS": b"[/I /RGB /x <00>]"},
    "indexed, table is a number": {b"/CS": b"[/I /RGB 1 7]"},
    "indexed, too long": {b"/CS": b"[/I /G 1 <00> foo]"},
    "a word that ends no reference": {b"/D": b"[1 R]"},
    "a key without a value": {b"/DP": b"<</A>>"},
    "a key that is no name": {b"/D": b"<<1 2>>"},
    "two values for a key": {b"/Intent": b"<</A 1 2>>"},
    "a broken value two levels down": {b"/D": b"[[<</A 1 /B>>]]"},
}
FILTERED = {
    "raw": (None, lambda raw: raw),
    "ascii85": (b"/A85", _a85),
    "asciihex": (b"/AHx", lambda raw: raw.hex().encode() + b">"),
    "run length": (b"/RL", _run_length),
    "flate": (b"/Fl", lambda raw: zlib.compress(raw, 0)),
    "ascii85 of run length": (b"[/A85 /RL]", lambda raw: _a85(_run_length(raw))),
}


@pytest.mark.parametrize("filtered", FILTERED)
@pytest.mark.parametrize("bad", BAD_ENTRIES)
def test_a_dictionary_mupdf_rejects_proves_nothing(bad: str, filtered: str) -> None:
    name, encode = FILTERED[filtered]
    entries = {b"/W": b"20", b"/H": b"1", b"/BPC": b"8", b"/CS": b"/G", b"/F": name}
    good = b" ".join(k + b" " + v for k, v in entries.items() if v is not None)
    assert inline_image_end(_image(good, encode(S20)) + TAIL, 2) is not None
    entries |= BAD_ENTRIES[bad]
    data = _image(b" ".join(k + b" " + v for k, v in entries.items() if v is not None), encode(S20)) + TAIL
    assert inline_image_end(data, 2) is None


def test_random_dictionaries_and_mupdf_agree() -> None:
    """The payload draws a square when MuPDF rejects the image and runs its data."""
    rnd = random.Random(20261225)
    ghost = b" 50 50 5 5 re f "
    raw = b"\x80" * 20 + ghost + b"\x80" * 204
    text = b"s8W-!" * 4 + ghost + b"s8W-!" * 60 + b"~>"
    payloads = {
        None: raw, b"/A85": text, b"/RL": _run_length(raw), b"/Fl": zlib.compress(raw, 0),
        b"[/RL /Fl]": _run_length(zlib.compress(raw, 0)), b"/AHx": b"80" * 240 + b">",
    }
    odd = [
        None, b"0", b"-1", b"3", b"32", b"70000", b"/x", b"foo", b"null", b"true", b"[1 R]", b"[foo]", b"[1 0]", b"(a)",
        b"<</A>>", b"<<1 2>>", b"<</A 1>>", b"<</Predictor 1>>",
    ]
    spaces = [
        None, b"/G", b"/RGB", b"/DeviceCMYK", b"/CS0", b"/Pattern", b"7", b"[/DeviceGray]", b"[/I /RGB 1 <000000ffffff>]",
        b"[/I /RGB 1 <00>]", b"[/I /G 1 (ab)]", b"[/I /CS0 1 <000000ffffff>]", b"[/I /RGB /x <00>]", b"[/I /RGB 1 7]",
        b"[/I /RGB 300 <00>]", b"[/I [/DeviceRGB] 1 <000000ffffff>]", b"[/I /G 1 foo]",
    ]
    usual = {b"/W": b"60", b"/H": b"1", b"/BPC": b"8", b"/IM": None, b"/D": None, b"/DP": None, b"/I": None}
    proved = 0
    for _ in range(3000):
        filters, payload = rnd.choice(list(payloads.items()))
        space = rnd.choice(spaces)
        if filters in (None, b"/Fl"):
            payload = raw[: 60 * {b"/RGB": 3, b"/DeviceCMYK": 4}.get(space, 1)]
            payload = payload if filters is None else zlib.compress(payload, 0)
        entries = usual | {b"/CS": space, b"/F": filters}
        for key in rnd.sample(list(usual), rnd.choice([0, 1, 1, 2])):
            entries[key] = rnd.choice(odd)
        items = [k + b" " + v for k, v in entries.items() if v is not None]
        rnd.shuffle(items)
        data = _image(b" ".join(items), payload) + TAIL
        if inline_image_end(data, 2) is None:
            continue
        proved += 1
        assert _drawn(data)[0] == [(10, 185)], data[:200]
    assert proved > 300


def _drawn(body: bytes, resources: str = "<<>>") -> tuple[list[tuple[int, int]], int]:
    with fitz.open() as doc:
        page = doc.new_page(width=200, height=200)
        page.insert_text((5, 5), "x")
        doc.xref_set_key(page.xref, "Resources", resources)
        doc.update_stream(page.get_contents()[0], body)
        with fitz.open("pdf", doc.tobytes()) as again:
            rects = sorted((round(d["rect"].x0), round(d["rect"].y0)) for d in again[0].get_drawings())
            return rects, len(again[0].get_image_info())


def test_the_proof_and_mupdf_agree() -> None:
    rnd = random.Random(20261224)
    proved = with_ghost = 0
    for _ in range(1100):
        space, n = rnd.choice([(b"/G", 1), (b"/RGB", 3), (b"/DeviceCMYK", 4), (b"[/I /RGB 1 <000000ffffff>]", 1)])
        bits, w, h = rnd.choice([1, 2, 4, 8, 8, 16]), rnd.randint(1, 60), rnd.randint(1, 12)
        need = (w * n * bits + 7) // 8 * h
        body = bytearray(rnd.choice([0x80, 0x45, 0x49, 0x20, rnd.randrange(256)]) for _ in range(need))
        if need > len(GHOST) + 2 and rnd.random() < 0.6:
            at = rnd.randint(0, need - len(GHOST))
            body[at : at + len(GHOST)] = GHOST
        extra = rnd.choice([0, 0, 0, 5, -1, 40, 9000])
        pad = b"\x80" * max(0, extra - len(GHOST)) + GHOST[: max(0, extra)]
        samples = bytes(body[:extra]) if extra < 0 else bytes(body) + pad
        filters, payload = rnd.choice([
            (b"", samples), (b"/F /Fl", zlib.compress(samples, 0)), (b"/F [/Fl]", zlib.compress(samples)),
            (b"/F /A85", _a85(samples)), (b"/F [/A85 /Fl]", _a85(zlib.compress(samples, 0))),
            (b"/F /RL", _run_length(samples)), (b"/F /AHx", samples.hex().encode() + b">"),
            (b"/F [/RL /RL]", _run_length(_run_length(samples))),
            (b"/F [/RL /Fl]", _run_length(zlib.compress(samples, 0))),
            (b"/F [/RL /RL /RL]", _run_length(_run_length(_run_length(samples)))),
            (b"/F [/RL /RL /Fl]", _run_length(_run_length(zlib.compress(samples, 0)))),
        ])
        entries = b"/W %d /H %d /BPC %d /CS %s %s" % (w, h, bits, space, filters)
        data = _image(entries, payload, rnd.choice([b" ", b"\n", b"\r\n"]), rnd.choice([b"\nEI", b" EI", b"EI"])) + TAIL
        image = inline_image_end(data, 2)
        if image is None:
            continue
        proved += 1
        with_ghost += GHOST in data[: image.ei_start]
        rest = data[image.ei_start + 2 :]
        want = [(10, 185)] * rest.count(TAIL) + [(50, 145)] * rest.count(GHOST[3:])
        assert _drawn(data) == (want, 1), data[:200]
    assert proved > 300 and with_ghost > 60  # the sample must exercise the claim


def test_many_images_take_linear_time() -> None:
    one = _image(_gray(20) + b" /F /Fl", zlib.compress(S20)) + b"\n"

    def seconds(count: int) -> float:
        data = one * count + b"\x80" * 200_000
        start = time.perf_counter()
        pos = 0
        for _ in range(count):
            image = inline_image_end(data, pos + 2)
            assert image is not None
            pos = image.ei_start + 3
        return time.perf_counter() - start

    small = min(seconds(500) for _ in range(3))
    assert min(seconds(4000) for _ in range(3)) < 8 * 4 * small + 0.05


# ------------------------------------------------------------------------------------------------- the text replay


def _page(body: bytes, *more: bytes) -> fitz.Document:
    """A page of the content streams ``body`` and ``more``."""
    doc = fitz.open()
    page = doc.new_page()
    page.insert_text((72, 72), "x", fontname="helv")
    doc.xref_set_key(page.xref, "Resources", "<</Font<</F1 %d 0 R>>>>" % page.get_fonts()[0][0])
    doc.update_stream(page.get_contents()[0], body)
    xrefs = [page.get_contents()[0]]
    for part in more:
        xrefs.append(doc.get_new_xref())
        doc.update_object(xrefs[-1], "<<>>")
        doc.update_stream(xrefs[-1], part, new=True)
    doc.xref_set_key(page.xref, "Contents", "[" + " ".join(f"{x} 0 R" for x in xrefs) + "]")
    again = fitz.open("pdf", doc.tobytes())
    doc.close()
    return again


def _edit(body: bytes, *more: bytes) -> str:
    with _page(body, *more) as doc:
        engine = TieredCommitEngine(doc)
        plan = engine.prepare(doc[0], target_text="LISTEN", replacement_text="SILENT", expected_origin=(72.0, 142.0))
        if isinstance(plan, PlanRejection):
            return str(plan.reason)
        outcome = engine.commit(plan)
        assert outcome.status is CommitStatus.COMMITTED
        return doc[0].get_text().strip()


SHOW = b"\nBT /F1 12 Tf 72 700 Td (LISTEN) Tj ET"


@pytest.mark.parametrize("state", [b"3 Tr ", b"7 Tr ", b"1 Tr 1 w "])
def test_payload_bytes_do_not_unlock_an_edit_the_engine_refuses(state: bytes) -> None:
    ghost = b"\x80 EI 0 Tr \x80\x80"
    clean = _edit(state + _image(_gray(len(ghost)), b"\x80" * len(ghost)) + SHOW)
    assert clean == RejectReason.UNSUPPORTED_TEXT_STATE
    assert _edit(state + _image(_gray(len(ghost)), ghost) + SHOW) == clean


@pytest.mark.parametrize("ghost", [b" EI 50 Tz ", b" EI /X BMC ", b" EI (open ", b" EI BT 1 0 0 1 72 700 Tm (LISTEN) Tj ET "])
def test_payload_bytes_do_not_block_a_good_edit(ghost: bytes) -> None:
    payload = b"\x80" + ghost + b"\x80"
    assert _edit(_image(_gray(len(payload)), payload) + SHOW) == "SILENT"


def test_an_image_whose_end_is_not_proved_refuses_the_edit() -> None:
    assert _edit(_image(b"/W 8 /H 1 /IM true /F /CCF", b"\x00\x10\x01") + SHOW) == RejectReason.MALFORMED_STREAM


_GHOST_TR = _image(_gray(6), b"\x80 3 Tr")
_OPEN = b"BI /W 8 /H 1 /BPC 8 /CS /G"
UNFINISHED = {  # MuPDF gives up on (or reads differently) a BI the bytes do not finish; the text after it is invisible
    "BI": (b"BI " + _GHOST_TR,),
    "BI unknown key": (b"BI /A /B " + _GHOST_TR,),
    "BI word value": (b"BI /W foo " + _GHOST_TR,),
    "BI EI": (b"BI /W 1 /H 1 EI " + _GHOST_TR,),
    "no ID": (b"3 Tr " + _OPEN + b" >> 0 Tr xxxxxxxx EI ",),
    "eaten operand": (b"3 Tr BI /W 0 Tr",),
    "next stream eats the operand": (b"3 Tr BI /W 1", b"0 Tr"),
    "next stream closes the dictionary": (b"3 Tr " + _OPEN, b">> 0 Tr xxxxxxxxx EI "),
    "next stream is the payload": (b"3 Tr " + _OPEN + b" ID", b"0 Tr xxxxxxxxxxx EI "),
}


@pytest.mark.parametrize("name", UNFINISHED)
def test_a_bi_the_bytes_do_not_finish_refuses_the_edit(name: str) -> None:
    *before, last = UNFINISHED[name]
    streams = (*before, last + SHOW)
    with _page(*streams) as doc:
        assert [span["type"] for span in doc[0].get_texttrace()] == [3]  # premise: MuPDF draws the text invisible
    assert _edit(*streams) == RejectReason.MALFORMED_STREAM


def _kinds(data: bytes) -> list[tuple[TokenKind, bytes]]:
    tokens = list(lex_content_stream(data))
    assert b"".join(data[t.start : t.end] for t in tokens) == data  # the tiling invariant
    return [(t.kind, data[t.start : t.end]) for t in tokens if t.kind is not TokenKind.WHITESPACE]


def test_the_lexer_yields_the_whole_payload_or_marks_the_rest_malformed() -> None:
    kinds = _kinds(_image(_gray(len(GHOST)), GHOST, sep=b"\r\n") + b" Q")
    assert (TokenKind.INLINE_IMAGE_DATA, GHOST + b"\n") in kinds and kinds[-1] == (TokenKind.OPERATOR, b"Q")
    for data in (b"ID abc EI Q", REFUSED["lzw"] + b" Q", b"BI /W 1 ID", b"BI", b"BI /W 1 ", b"ID", b"BI BI /W 1"):
        assert _kinds(b"q " + data) == [(TokenKind.OPERATOR, b"q"), (TokenKind.MALFORMED, data)]


def test_a_page_that_redefines_gray_is_noticed() -> None:
    calibrated = "<</ColorSpace<</G [/CalRGB<</WhitePoint[1 1 1]>>]>>>>"
    data = _image(_gray(8), b"\x80" * 8) + b" \x80\x80 EI" + TAIL * 3
    assert _drawn(data, calibrated) != _drawn(data)  # MuPDF really reads the image differently
    with fitz.open() as doc:
        page = doc.new_page()
        profile = doc.get_new_xref()  # an unreadable profile: MuPDF takes the alternate space, not /N
        doc.update_object(profile, "<</N 1/Alternate/DeviceRGB>>")
        doc.update_stream(profile, b"", new=True)
        by_alternate = f"<</ColorSpace<</G [/ICCBased {profile} 0 R]>>>>"
        for resources, expected in (
            (calibrated, True), (by_alternate, True), ("<</ColorSpace<</G /DeviceGray>>>>", False), ("<<>>", False)
        ):
            doc.xref_set_key(page.xref, "Resources", resources)
            assert device_space_redefined(doc, doc[0], [data]) is expected
            assert device_space_redefined(doc, doc[0], [b"0 0 m 1 1 l S"]) is False


# --------------------------------------------------------------------------------------------- the vector scanner


@pytest.mark.parametrize("accelerated", [False, True])
def test_paths_after_a_proved_image_are_indexed(accelerated: bool) -> None:
    first, image, last = b"0 0 m 5 5 l S\n", _image(_gray(len(GHOST)), GHOST), b"\nq 7 7 m 8 8 l S Q"
    index = scan_page((first + image + last,), IDENTITY, accelerated=accelerated)
    assert not index.stopped_at_inline_image and index.indexed_end == len(first + image + last)
    assert [int(v) for v in index.paths["paint_end"]] == [len(first) - 1, len(first + image + last) - 2]


def test_an_image_inside_a_path_or_a_block_is_not_ignored() -> None:
    image = _image(_gray(4), b"\x80" * 4)
    index = scan_page((b"0 0 m " + image + b" 5 5 l S q 1 0 0 1 2 2 cm " + image + b" 0 0 m 5 5 l S Q",), IDENTITY)
    assert int(index.paths["flags"][0]) & PathFlag.IMPURE and not int(index.paths["flags"][1]) & PathFlag.IMPURE
    assert [bool(v) for v in index.blocks["inert"]] == [False]


def test_an_unproved_image_still_stops_the_scan() -> None:
    first = b"0 0 m 5 5 l S "
    index = scan_page((first + REFUSED["ccitt"] + b" 7 7 m 8 8 l S",), IDENTITY)
    assert index.stopped_at_inline_image and index.indexed_end == len(first) and len(index.paths) == 1


# ---------------------------------------------------------------------------------------------- the image scanner


def test_payload_bytes_are_no_operators_for_the_image_scanner() -> None:
    ghost = b"\x80 EI Q /Im9 Do ( % \x80"
    data = b"q " + _image(_gray(len(ghost)), ghost) + b" Q\nq 9 0 0 9 1 1 cm /Im0 Do Q"
    assert [d.name for d in scan_stream(data).dos] == ["Im0"]
    again = serialize_tokens(tokenize_content_stream(data))
    assert ghost in again and [d.name for d in scan_stream(again).dos] == ["Im0"]


def test_a_dictionary_nested_beyond_reason_is_refused() -> None:
    """It raised RecursionError out of the scanners."""
    for depth in (100, 1500):
        data = _image(_gray(1) + b" /D " + b"[" * depth + b"]" * depth, b"a")
        assert inline_image_end(data, 2) is None
        assert scan_stream(data + b" /Im0 Do").dos[0].name == "Im0"
        assert _kinds(data) == [(TokenKind.MALFORMED, data)]


def _fill(unit: bytes, size: int, tail: bytes = b"") -> bytes:
    return (unit * (size // len(unit) + 1))[: size - len(tail)] + tail


def _jumping_jpegs(groups: int) -> bytes:
    """``groups`` of 64,000 bytes; every image of a group is one segment that reaches the group's one EOI."""
    one = b"BI /W 1 /H 1 /F /DCT ID \xff\xd8\xff\xe1"
    count = 63_990 // (len(one) + 3)
    body = b"".join(one + (63_997 - i * (len(one) + 3) - len(one)).to_bytes(2, "big") + b" " for i in range(count))
    return (body.ljust(63_997, b"-") + b"\xff\xd9 ") * groups


_FLATE_BIG = b"BI /W 30000 /H 2000 /BPC 8 /CS /G /F /Fl ID "
HOSTILE = {  # the image scanner reads on behind every refused BI, so each of them could cost the rest of the stream
    "arrays never closed": lambda n: _fill(b"BI /D [ ", n),
    "arrays holding strings": lambda n: _fill(b"BI /D [(a) ", n),
    "dictionaries never closed": lambda n: _fill(b"BI /DP << ", n),
    "deep arrays, closed": lambda n: _fill(b"BI /D [ " * 200 + b"1 " * 3496 + b"] " * 200, n),
    "ascii85 never closed": lambda n: _fill(b"BI /W 1 /H 1 /F /A85 ID ", n),
    "ascii85 of a wrong length": lambda n: _fill(b"BI /W 9 /H 9 /BPC 8 /CS /G /F /A85 ID EI ", n, b"!" * 20 + b"~> EI "),
    "asciihex never closed": lambda n: _fill(b"BI /W 1 /H 1 /F /AHx ID ", n),
    "run length never closed": lambda n: _fill(b"BI /W 1 /H 1 /F /RL ID ", n),
    "run length of a wrong length": lambda n: _fill(b"BI /W 9 /H 9 /BPC 8 /CS /G /F /RL ID EI ", n, b"\x80" * 300),
    "run length, long runs": lambda n: _fill(
        b"BI /W 9 /H 9 /BPC 8 /CS /G /F /RL ID " + b"\x81a" * 200 + b" EI ", n, b"\x80"
    ),
    "flate, stored blocks": lambda n: _fill(_FLATE_BIG + b"x\x01\x00\xf0\xff\x0f ", n),
    "flate, one large picture": lambda n: _fill(
        _FLATE_BIG + zlib.compress(bytes(60_000_000)) + b" EI ", n
    ),
    "jpeg, stuffed": lambda n: _fill(
        b"BI /W 1 /H 1 /F /DCT ID \xff\xd8\xff\xda\x00\x02 " + b"\xff\x00" * 60, n
    ),
    "jpeg, segments that jump to one end": lambda n: _jumping_jpegs(n // 32_000),
    "flate, no zlib header": lambda n: _fill(b"BI /W 1 /H 1 /BPC 8 /CS /G /F /Fl ID x ", n),
    "words BI": lambda n: _fill(b"BI ", n),
    "one long word of digits": lambda n: b"BI " + b"0" * n + b"x",
    "one long value of digits": lambda n: b"BI /W " + b"0" * (n // 2) + b"." + b"0" * (n // 2) + b"x",
    "escaped brackets": lambda n: _fill(rb"BI /D /x\( ", n),
}


@pytest.mark.parametrize("name", HOSTILE)
def test_refused_images_do_not_stall_the_image_scanner(name: str) -> None:
    """Streams up to 128 KB are scanned on the GUI thread: under 100 ms, and never quadratic."""

    def seconds(size: int) -> float:
        data = HOSTILE[name](size)
        best = float("inf")
        for _ in range(5):
            with untraced():
                start = time.perf_counter()
                scan_stream(data)
                best = min(best, time.perf_counter() - start)
            if best > 1:
                break
        return best

    long = seconds(128 << 10)
    assert long < time_limit(0.1)
    assert long < 8 * seconds(32 << 10) + 0.01  # four times the bytes; quadratic would be sixteen


def test_a_value_word_is_the_number_syntax_it_was() -> None:
    old = re.compile(rb"[+-]?(?:\d+\.?\d*|\.\d+)|true|false|null")
    words = [bytes(w) for n in range(7) for w in itertools.product(b"+-.0x", repeat=n)]
    for word in (*words, b"true", b"false", b"null", b"truex", b"0" * 50 + b".5"):
        assert bool(_WORD_VALUE.fullmatch(word)) == bool(old.fullmatch(word)), word


def test_refused_images_do_not_cost_a_later_image_its_proof() -> None:
    ghost = b"\x80 /Im9 Do \x80"
    refused = _image(b"/W 8 /H 8 /IM true /F /CCF /DP <</K -1 /Columns 8>>", b"abc") + b"\n"
    data = refused * 5000 + _image(_gray(len(ghost)) + b" /F /Fl", zlib.compress(ghost, 0)) + b" /Im0 Do"
    assert [d.name for d in scan_stream(data).dos] == ["Im0"]
