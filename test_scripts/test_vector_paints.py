"""B7 drafts 6c commit 1 (design plans/b7-drafts-6c-design.md 2.2, 2.3, C-2, C-4 (3)): fill and stroke alpha in both
scanners, the index schema 4 paint table (``paints`` + ``paint_id``) and its transport.

Expected alphas come from the PDF semantics of ``/ca`` ``/CA`` under q/Q, written out by hand per row; G and F must
both produce them byte for byte.
"""

from __future__ import annotations

import io
import json
import math
from unittest.mock import patch

import fitz
import numpy as np
import pytest

from model.vector_paths import transport
from model.vector_paths.extgstate import EMPTY_EXTGSTATE, resolve_extgstate, table_digest, table_rows
from model.vector_paths.index import resident_bytes
from model.vector_paths.limits import ACCELERATE_ABOVE_BYTES
from model.vector_paths.scan import scan_page

PAGE = (1.0, 0.0, 0.0, -1.0, 0.0, 200.0)
NAN = math.nan
KEEP = None
F32 = np.float32


def _resolved(states: str):
    with fitz.open() as doc:
        page = doc.new_page(width=200, height=200)
        doc.xref_set_key(page.xref, "Resources", f"<< /ExtGState << {states} >> >>")
        source = doc.tobytes()
    with fitz.open(stream=source, filetype="pdf") as doc:
        return resolve_extgstate(doc, doc[0].xref)


def _alphas(index) -> list[tuple[float, float]]:
    rows = index.paints[index.paint_id]
    return [(float(f), float(s)) for f, s in zip(rows["fill_alpha"], rows["stroke_alpha"], strict=True)]


def _same_alphas(got, expected) -> bool:
    def eq(a, b):
        return (math.isnan(a) and math.isnan(b)) or a == b

    return len(got) == len(expected) and all(eq(a, c) and eq(b, d) for (a, b), (c, d) in zip(got, expected, strict=True))


def _both(streams, table):
    g = scan_page(streams, PAGE, extgstate=table)
    f = scan_page(streams, PAGE, accelerated=True, extgstate=table)
    assert (g.scanner, f.scanner) == ("G", "F")
    for name in ("paints", "paint_id", "pens", "pen_id", "paths"):
        assert getattr(g, name).tobytes() == getattr(f, name).tobytes(), name
    assert g.extgstate_digest == f.extgstate_digest == table_digest(table)
    assert dict(g.extgstate) == dict(f.extgstate) == dict(table)
    return g, f


# ----------------------------------------------------------------------------- R2 at scanner level

LADDER_STATES = "/F0 << /ca 0 >> /F2 << /ca 0.02 >> /F5 << /ca 0.5 >> /F10 << /ca 1 >> /S0 << /CA 0 >>"
LADDER = (
    b"0 G 2 w 10 50 m 190 50 l S "  # 0: the line
    b"q /F0 gs 0 0 1 rg 20 40 30 20 re f Q "  # 1: ca 0
    b"q /F2 gs 0 0 1 rg 60 40 30 20 re f Q "  # 2: ca 0.02
    b"q /F5 gs 0 0 1 rg 100 40 30 20 re f Q "  # 3: ca 0.5
    b"q /F10 gs 0 0 1 rg 140 40 30 20 re f Q "  # 4: ca 1
    b"0.5 g 10 80 180 20 re f "  # 5: a fill
    b"q /S0 gs 4 w 10 90 m 190 90 l S Q"  # 6: CA 0 stroke over it
)


def test_alpha_ladder_rows_carry_their_paint_ids_and_alphas_in_g_and_f():
    table = _resolved(LADDER_STATES)
    g, _ = _both([LADDER], table)
    assert g.paint_id.dtype == np.int32 and g.paints.dtype.names == ("fill_alpha", "stroke_alpha")
    assert g.paints["fill_alpha"].dtype == np.float32
    assert g.paint_id.tolist() == [0, 1, 2, 3, 0, 0, 4]
    expected = [(1, 1), (0, 1), (float(F32(0.02)), 1), (0.5, 1), (1, 1), (1, 1), (1, 0)]
    assert _same_alphas(_alphas(g), expected)
    assert len(g.paints) == 5


def test_soft_mask_uncertainty_is_sticky_until_Q():
    table = _resolved("/A << /ca 1 /CA 1 >> /H << /ca 0.5 >>")  # /SM is not in the table: unknown
    body = (
        b"q /SM gs /A gs 0 0 10 10 re f Q "  # 0: /ca 1 after the unknown state in the same q: still unknown
        b"0 0 10 10 re f "  # 1: after Q: known again
        b"q /SM gs q /H gs 0 0 10 10 re f Q Q "  # 2: a nested q inherits the uncertainty
        b"q /H gs q /SM gs Q 0 0 10 10 re f Q "  # 3: the inner Q restores the known state
        b"/H gs 0 0 m 5 5 l B"  # 4: both alphas known
    )
    g, _ = _both([body], table)
    assert _same_alphas(_alphas(g), [(NAN, NAN), (1, 1), (NAN, NAN), (0.5, 1), (0.5, 1)])


def test_unknown_alpha_is_one_canonical_nan_row():
    g, _ = _both([b"/X gs 0 0 5 5 re f q /Y gs 1 1 m 2 2 l S Q"], EMPTY_EXTGSTATE)
    assert g.paint_id.tolist() == [0, 0]
    assert g.paints.view(np.uint32).tolist() == [0x7FC00000, 0x7FC00000]


# ----------------------------------------------------------------------------- R7 additions (C-2)


def test_first_painted_row_under_ca_zero_takes_id_zero_without_a_preseeded_default():
    table = _resolved("/Z << /ca 0 >>")
    g, _ = _both([b"/Z gs 0 0 5 5 re f 1 1 m 2 2 l S"], table)
    assert g.paint_id.tolist() == [0, 0]
    assert _same_alphas(_alphas(g), [(0, 1), (0, 1)]) and len(g.paints) == 1


def test_soft_mask_over_two_paths_in_a_stream_above_the_accelerate_threshold():
    table = _resolved("/A << /ca 0.5 >>")
    filler = b"0 0 m 1 1 l S\n" * (ACCELERATE_ABOVE_BYTES // 14 + 1)
    body = filler + b"q /SM gs /A gs 0 0 10 10 re f 5 5 m 9 9 l S Q /A gs 0 0 1 1 re f"
    assert len(body) > ACCELERATE_ABOVE_BYTES
    g, f = _both([body], table)
    assert f.accelerated
    tail = _alphas(g)[-3:]
    assert _same_alphas(tail, [(NAN, NAN), (NAN, NAN), (0.5, 1)])


def test_a_comment_only_stream_on_a_page_with_extgstate():
    table = _resolved("/A << /ca 0.5 >>")
    g, f = _both([b"% only a comment\n"], table)
    assert len(g.paints) == len(g.paint_id) == len(f.paints) == 0
    assert f.extgstate_digest == table_digest(table)


def test_empty_table_gives_the_default_paint_and_nan_after_any_gs():
    g, _ = _both([b"0 0 5 5 re f 1 1 m 2 2 l S"], EMPTY_EXTGSTATE)
    assert g.paint_id.tolist() == [0, 0] and _same_alphas(_alphas(g), [(1, 1), (1, 1)])
    g, _ = _both([b"0 0 5 5 re f /G gs 1 1 m 2 2 l S"], EMPTY_EXTGSTATE)
    assert g.paint_id.tolist() == [0, 1] and _same_alphas(_alphas(g), [(1, 1), (NAN, NAN)])
    assert g.extgstate_digest == table_digest(EMPTY_EXTGSTATE)


def test_f5_an_empty_state_name_reaches_both_scanners_and_the_transport():
    table = _resolved("/ << /ca 0.5 >> /G1 << /CA 0.25 >>")
    assert set(table) == {b"/", b"/G1"}
    g, f = _both([b"q / gs 0 0 5 5 re f Q /G1 gs 1 1 m 2 2 l S"], table)
    assert _same_alphas(_alphas(g), [(0.5, 1), (1, 0.25)])
    for index in (g, f):
        loaded = _load(_serialized(index))
        assert dict(loaded.extgstate) == dict(table) and loaded.extgstate_digest == table_digest(table)
        assert loaded.paints.tobytes() == index.paints.tobytes()


def test_a_malformed_table_is_refused_before_the_scan():
    with pytest.raises(ValueError):
        scan_page([b"0 0 5 5 re f"], PAGE, extgstate={b"/A": (None, None, None, None, 2.0, None)})


# ----------------------------------------------------------------------------- 2.3 transport schema 4


def _serialized(index) -> bytes:
    sink = io.BytesIO()
    with sink, patch.object(transport, "open", create=True) as open_file:
        open_file.return_value.__enter__.return_value = sink
        transport.save_index(index, "index.npy")
        return sink.getvalue()


def _load(payload: bytes):
    return transport._read(io.BytesIO(payload), len(payload))


def _with_meta(payload: bytes, change) -> bytes:
    data = np.load(io.BytesIO(payload), allow_pickle=False).tobytes()
    size = int.from_bytes(data[:8], "little")
    meta = json.loads(data[8 : 8 + size])
    change(meta)
    head = json.dumps(meta).encode()
    sink = io.BytesIO()
    np.save(sink, np.frombuffer(len(head).to_bytes(8, "little") + head + data[8 + size :], dtype=np.uint8), allow_pickle=False)
    return sink.getvalue()


@pytest.mark.parametrize("fast", [False, True], ids=["G", "F"])
def test_transport_carries_paints_and_the_table_snapshot(fast):
    table = _resolved(LADDER_STATES)
    direct = scan_page([LADDER], PAGE, accelerated=fast, extgstate=table)
    payload = _serialized(direct)
    meta = json.loads(np.load(io.BytesIO(payload)).tobytes()[8:][: int.from_bytes(np.load(io.BytesIO(payload)).tobytes()[:8], "little")])
    assert meta["schema"] == 4 and meta["extgstate_digest"] == table_digest(table).hex()
    assert meta["extgstate"] == table_rows(table)
    loaded = _load(payload)
    assert loaded.paints.tobytes() == direct.paints.tobytes()
    assert loaded.paint_id.tobytes() == direct.paint_id.tobytes()
    assert dict(loaded.extgstate) == dict(table) and loaded.extgstate_digest == direct.extgstate_digest
    assert loaded.nbytes == direct.nbytes  # paints stay outside the base-table nbytes


def test_transport_refuses_schema_3_a_wrong_digest_and_malformed_rows():
    table = _resolved("/A << /ca 0.5 >>")
    payload = _serialized(scan_page([b"/A gs 0 0 5 5 re f"], PAGE, extgstate=table))
    _load(payload)

    def schema3(meta):
        meta["schema"] = 3

    def digest(meta):
        meta["extgstate_digest"] = table_digest(EMPTY_EXTGSTATE).hex()

    def no_digest(meta):
        del meta["extgstate_digest"]

    def alpha2(meta):
        meta["extgstate"][0][5] = 2.0

    def renamed(meta):
        meta["extgstate"][0][0] = b"/B".hex()

    for change, match in ((schema3, "schema"), (digest, "digest"), (no_digest, "digest"), (alpha2, "ExtGState"), (renamed, "digest")):
        with pytest.raises(ValueError, match=match):
            _load(_with_meta(payload, change))


def _two_paint_index():
    table = _resolved("/A << /ca 0.5 >>")
    index = scan_page([b"0 0 5 5 re f /A gs 1 1 5 5 re f 2 2 5 5 re f"], PAGE, extgstate=table)
    assert index.paint_id.tolist() == [0, 1, 1]
    return index


def _bad_noncanonical_nan(index):
    index.paints.view(np.uint32)[0] = 0x7FC00001


def _bad_negative_zero(index):
    index.paints["fill_alpha"][0] = -0.0


def _bad_alpha_two(index):
    index.paints["stroke_alpha"][1] = 2.0


def _bad_id_minus_one(index):
    index.paint_id[2] = -1


def _bad_id_out_of_range(index):
    index.paint_id[2] = 2


def _bad_first_use(index):
    index.paint_id[:] = [1, 0, 0]


def _bad_duplicate(index):
    index.paints[1] = index.paints[0]


@pytest.mark.parametrize(
    "tamper",
    [_bad_noncanonical_nan, _bad_negative_zero, _bad_alpha_two, _bad_id_minus_one, _bad_id_out_of_range, _bad_first_use, _bad_duplicate],
)
def test_transport_refuses_a_malformed_paint_table(tamper):
    index = _two_paint_index()
    tamper(index)
    with pytest.raises(ValueError, match="paint"):
        _load(_serialized(index))


def test_resident_bytes_counts_the_paint_table():
    index = _two_paint_index()
    expected = sum(int(getattr(index, n).nbytes) for n in ("pens", "pen_id", "paints", "paint_id"))
    assert int(index.paints.nbytes) == 8 * 2 and int(index.paint_id.nbytes) == 4 * 3
    assert resident_bytes(index) == expected
