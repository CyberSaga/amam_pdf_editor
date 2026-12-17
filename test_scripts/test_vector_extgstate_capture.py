"""B7 drafts 6c commit 1 (design plans/b7-drafts-6c-design.md 2.1, 2.6, C-6, C-7, C-8, 9.1-9.4): the ExtGState resolver
reads alpha, keeps a per-model attestation map, resolves object streams in one pass under one work budget, and returns a
capture (table, digest, dependencies) whose identity a later check recomputes without lexing or inflating anything.

Every document is built here (fitz, then saved or serialized), never read from test_files.
"""

from __future__ import annotations

import dataclasses
import importlib
import logging
import math
import pkgutil

import fitz
import pytest

import model.vector_paths
from model.vector_paths import extgstate as eg
from model.vector_paths.extgstate import (
    EMPTY_EXTGSTATE,
    MAX_ATTESTATIONS,
    ExtGStateAttestations,
    capture_extgstate,
    identity_holds,
    resolve_extgstate,
    table_digest,
    table_from_rows,
    table_rows,
)
from utils.pdf_object_source import xref_set_key_exact

KEEP = None


def _with_states(states: str, *, object_streams: bool = False) -> bytes:
    """A one-page PDF whose page resources hold ``/ExtGState << states >>`` (inline), serialized."""
    with fitz.open() as doc:
        page = doc.new_page()
        doc.xref_set_key(page.xref, "Resources", f"<< /ExtGState << {states} >> >>")
        return doc.tobytes(use_objstms=int(object_streams))


def _table(states: str) -> dict:
    with fitz.open(stream=_with_states(states), filetype="pdf") as doc:
        return dict(resolve_extgstate(doc, doc[0].xref))


# ----------------------------------------------------------------------------- 2.1 resolver alpha


def test_ca_is_the_fill_alpha_and_CA_the_stroke_alpha():
    table = _table("/F << /ca 0.5 >> /S << /CA 0.25 >> /B << /LW 3 /ca 0 /CA 1 >>")
    assert table[b"/F"] == (KEEP, KEEP, KEEP, KEEP, 0.5, KEEP)
    assert table[b"/S"] == (KEEP, KEEP, KEEP, KEEP, KEEP, 0.25)
    assert table[b"/B"] == (3.0, KEEP, KEEP, KEEP, 0.0, 1.0)


def test_stroke_alpha_zero_is_admitted():
    assert _table("/S << /CA 0 >>")[b"/S"] == (KEEP, KEEP, KEEP, KEEP, KEEP, 0.0)


@pytest.mark.parametrize(
    "state",
    ["/ca 1.5", "/CA -0.1", "/ca /Half", "/CA 2", "/D [[3 2] 0]", "/SMask << /S /Alpha >>", "/BM /Multiply", "/TR /Foo"],
)
def test_unadmitted_alpha_or_state_stays_unknown_for_pen_and_alpha(state):
    assert b"/G" not in _table(f"/G << /LW 4 {state} >>")


def test_a_known_no_op_state_keeps_every_field():
    assert _table("/N << /Type /ExtGState /OP false >>")[b"/N"] == (KEEP,) * 6


# ----------------------------------------------------------------------------- 2.6 / C-7 the table digest


def test_digest_tells_values_keep_and_missing_names_apart():
    base = {b"/G": (4.0, KEEP, KEEP, KEEP, 0.5, KEEP)}
    lw = {b"/G": (5.0, KEEP, KEEP, KEEP, 0.5, KEEP)}
    ca = {b"/G": (4.0, KEEP, KEEP, KEEP, 0.25, KEEP)}
    keep = {b"/G": (4.0, KEEP, KEEP, KEEP, KEEP, KEEP)}
    digests = {table_digest(t) for t in (base, lw, ca, keep)}
    assert len(digests) == 4
    # a known no-op differs from a missing name
    assert table_digest({b"/N": (KEEP,) * 6}) != table_digest(EMPTY_EXTGSTATE)
    # the digest reads values, not their spelling or the dictionary order
    assert table_digest({b"/A": (1, 0, KEEP, KEEP, KEEP, KEEP), b"/B": (KEEP,) * 6}) == table_digest(
        {b"/B": (KEEP,) * 6, b"/A": (1.0, 0, KEEP, KEEP, KEEP, KEEP)}
    )
    assert table_digest({b"/A": (0.0,) + (KEEP,) * 5}) == table_digest({b"/A": (-0.0,) + (KEEP,) * 5})
    assert len(table_digest(base)) == 32


def test_renumbering_xrefs_does_not_change_the_digest():
    def page_with(padding: int) -> bytes:
        with fitz.open() as doc:
            for _ in range(padding):
                spare = doc.get_new_xref()
                doc.update_object(spare, "<< /Spare true >>")
            page = doc.new_page()
            state = doc.get_new_xref()
            doc.update_object(state, "<< /LW 7 /ca 0.5 >>")
            doc.xref_set_key(page.xref, "Resources", f"<< /ExtGState << /G {state} 0 R /K << /CA 0 >> >> >>")
            return doc.tobytes()

    digests = []
    for padding in (0, 5):
        with fitz.open(stream=page_with(padding), filetype="pdf") as doc:
            table = resolve_extgstate(doc, doc[0].xref)
            assert table[b"/G"] == (7.0, KEEP, KEEP, KEEP, 0.5, KEEP)
            digests.append(table_digest(table))
    assert digests[0] == digests[1]


def test_rows_round_trip_and_malformed_rows_are_refused():
    table = {b"/B": (2.0, 1, 2, 3.0, 0.5, 0.0), b"/A": (KEEP,) * 6}
    rows = table_rows(table)
    assert [r[0] for r in rows] == [b"/A".hex(), b"/B".hex()]
    back = table_from_rows(rows)
    assert dict(back) == table and table_digest(back) == table_digest(table)
    bad = [
        [[b"/A".hex(), math.nan, None, None, None, None, None]],  # NaN width
        [[b"/A".hex(), None, None, None, None, 2.0, None]],  # alpha 2
        [[b"/B".hex()] + [None] * 6, [b"/A".hex()] + [None] * 6],  # unsorted names
        [[b"/A".hex()] + [None] * 6, [b"/A".hex()] + [None] * 6],  # duplicate name
        [[b"/A".hex(), None, 3, None, None, None, None]],  # cap outside 0..2
        [[b"/A".hex(), None, 1.0, None, None, None, None]],  # cap not an integer
        [[b"A".hex()] + [None] * 6],  # not a name
        [[b"/A".hex()] + [None] * 5],  # short row
    ]
    for rows in bad:
        with pytest.raises(ValueError):
            table_from_rows(rows)


# ----------------------------------------------------------------------------- C-6 the attestation map


def _duplicate_lw_pdf(layout: str, *, clean_second_page: bool = False) -> bytes:
    """Page 1: ``/G1 << /LW 4 /LW 16 >>`` (a key twice: MuPDF keeps /LW 16), page 2 (optional): a clean
    ``/G1 << /LW 16 >>`` that prints exactly like page 1's collapsed state."""
    with fitz.open() as doc:
        first = doc.new_page()
        state = "<< /LW 4 /LX 16 >>"
        if layout == "indirect":
            xref = doc.get_new_xref()
            doc.update_object(xref, state)
            state = f"{xref} 0 R"
        doc.xref_set_key(first.xref, "Resources", f"<< /ExtGState << /G1 {state} >> >>")
        if clean_second_page:
            second = doc.new_page()
            clean = "<< /LW 16 >>"
            if layout == "indirect":
                xref = doc.get_new_xref()
                doc.update_object(xref, clean)
                clean = f"{xref} 0 R"
            doc.xref_set_key(second.xref, "Resources", f"<< /ExtGState << /G1 {clean} >> >>")
        source = doc.tobytes()
    assert source.count(b"/LX 16") == 1
    return source.replace(b"/LX 16", b"/LW 16")  # equal length: the xref offsets stay valid


def test_opened_handle_runs_the_file_proof_and_records_the_verdict():
    attestations = ExtGStateAttestations()
    with fitz.open(stream=_with_states("/G1 << /LW 8 /ca 0.5 >>"), filetype="pdf") as doc:
        capture = capture_extgstate(doc, doc[0].xref, attestations=attestations, serialized=False)
    assert capture.table[b"/G1"] == (8.0, KEEP, KEEP, KEEP, 0.5, KEEP)
    assert capture.digest == table_digest(capture.table)
    assert len(attestations) == 1 and attestations.refusals == 0


def test_serialized_handle_reads_the_map_and_a_miss_is_over_budget(caplog):
    source = _with_states("/G1 << /LW 8 /ca 0.5 >>")
    attestations = ExtGStateAttestations()
    with fitz.open(stream=source, filetype="pdf") as doc:
        opened = capture_extgstate(doc, doc[0].xref, attestations=attestations, serialized=False)
        draft = doc.tobytes()
    with fitz.open(stream=draft, filetype="pdf") as doc:
        hit = capture_extgstate(doc, doc[0].xref, attestations=attestations, serialized=True)
        with caplog.at_level(logging.INFO, logger=eg.__name__):
            miss = capture_extgstate(doc, doc[0].xref, attestations=ExtGStateAttestations(), serialized=True)
    assert hit.table == opened.table and hit.digest == opened.digest
    assert miss.table == EMPTY_EXTGSTATE
    assert miss.digest == table_digest(EMPTY_EXTGSTATE)
    assert any("budget" in r.getMessage() for r in caplog.records)


def test_serialized_handle_runs_no_file_proof(monkeypatch):
    source = _with_states("/G1 << /LW 8 >>")
    attestations = ExtGStateAttestations()
    with fitz.open(stream=source, filetype="pdf") as doc:
        capture_extgstate(doc, doc[0].xref, attestations=attestations, serialized=False)
    lexed = []
    original = eg._RawStateNames.__init__

    def counting(self, *args, **kwargs):
        lexed.append(1)
        original(self, *args, **kwargs)

    monkeypatch.setattr(eg._RawStateNames, "__init__", counting)
    with fitz.open(stream=source, filetype="pdf") as doc:
        capture = capture_extgstate(doc, doc[0].xref, attestations=attestations, serialized=True)
    assert b"/G1" in capture.table and not lexed


@pytest.mark.parametrize("layout", ["embedded", "indirect"])
@pytest.mark.parametrize("order", ["duplicate-first", "clean-first"])
def test_a_recorded_refusal_dominates_a_proof_with_the_same_print(layout, order):
    source = _duplicate_lw_pdf(layout, clean_second_page=True)
    attestations = ExtGStateAttestations()
    pages = [0, 1] if order == "duplicate-first" else [1, 0]
    with fitz.open(stream=source, filetype="pdf") as doc:
        assert not doc.is_repaired
        tables = {}
        for number in pages:
            tables[number] = capture_extgstate(doc, doc[number].xref, attestations=attestations, serialized=False).table
        # on the opened file each page keeps its own file verdict, in either order
        assert b"/G1" not in tables[0]
        assert tables[1][b"/G1"] == (16.0, KEEP, KEEP, KEEP, KEEP, KEEP)
        assert attestations.refusals == 1 and len(attestations) == 1
        again = capture_extgstate(doc, doc[1].xref, attestations=attestations, serialized=False).table
        assert again[b"/G1"][0] == 16.0
        draft = doc.tobytes()
    with fitz.open(stream=draft, filetype="pdf") as doc:
        for number in (0, 1):  # MuPDF printed both states alike: the refusal decides on the serialized handle
            capture = capture_extgstate(doc, doc[number].xref, attestations=attestations, serialized=True)
            assert b"/G1" not in capture.table


def test_the_map_never_drops_an_entry_and_is_full_at_8192():
    assert MAX_ATTESTATIONS == 8192
    attestations = ExtGStateAttestations()
    for k in range(MAX_ATTESTATIONS):
        assert attestations.record(b"/N%d" % k, b"\0" * 32, refused=k % 2 == 0)
    assert len(attestations) == MAX_ATTESTATIONS and attestations.refusals == MAX_ATTESTATIONS // 2
    assert not attestations.record(b"/new", b"\0" * 32, refused=True)  # nothing new past the cap
    assert attestations.record(b"/N1", b"\0" * 32, refused=True)  # an existing key still takes a refusal
    assert attestations.refused(b"/N1", b"\0" * 32) is True
    assert attestations.record(b"/N0", b"\0" * 32, refused=False)  # a proof never clears a refusal
    assert attestations.refused(b"/N0", b"\0" * 32) is True
    assert len(attestations) == MAX_ATTESTATIONS and attestations.refusals == MAX_ATTESTATIONS // 2 + 1
    assert attestations.refused(b"/new", b"\0" * 32) is None


def test_a_page_whose_state_cannot_be_recorded_is_over_budget():
    full = ExtGStateAttestations()
    for k in range(MAX_ATTESTATIONS):
        full.record(b"/N%d" % k, b"\1" * 32, refused=False)
    with fitz.open(stream=_with_states("/G1 << /LW 8 >>"), filetype="pdf") as doc:
        assert capture_extgstate(doc, doc[0].xref, attestations=full, serialized=False).table == EMPTY_EXTGSTATE
        # the table-only call (no map) still runs today's file proof
        assert resolve_extgstate(doc, doc[0].xref)[b"/G1"][0] == 8.0
    assert len(full) == MAX_ATTESTATIONS


# ----------------------------------------------------------------------------- 9.4 R10 identity


def _identity_pdf(path) -> dict:
    """Page with inherited resources: Pages/Resources -> indirect ExtGState holder -> /A (indirect, /LW 5 0 R),
    /B (inline, /BM [7 0 R]), /C (a reference to a free object); plus an unrelated object."""
    with fitz.open() as doc:
        page = doc.new_page()
        parent = int(doc.xref_get_key(page.xref, "Parent")[1].split()[0])
        width = doc.get_new_xref()
        doc.update_object(width, "4")
        blend = doc.get_new_xref()
        doc.update_object(blend, "/Normal")
        missing = doc.get_new_xref()  # reserved, never written: a free entry in the file
        state = doc.get_new_xref()
        doc.update_object(state, f"<< /LW {width} 0 R /ca 0.5 >>")
        holder = doc.get_new_xref()
        doc.update_object(holder, f"<< /A {state} 0 R /B << /CA 0.25 /BM [ {blend} 0 R ] >> /C {missing} 0 R >>")
        unrelated = doc.get_new_xref()
        doc.update_object(unrelated, "<< /Foo 1 >>")
        doc.xref_set_key(page.xref, "Resources", "null")
        doc.xref_set_key(parent, "Resources", f"<< /ExtGState {holder} 0 R >>")
        doc.save(str(path))
    return {
        "parent": parent, "width": width, "blend": blend, "missing": missing, "state": state, "holder": holder,
        "unrelated": unrelated,
    }


MUTATIONS = {
    "parent-resources": lambda d, x: d.xref_set_key(x["parent"], "Resources", "<< /ExtGState << >> >>"),
    "ancestor-type": lambda d, x: d.xref_set_key(x["parent"], "Type", "/Pagez"),
    "indirect-lw-value": lambda d, x: d.update_object(x["width"], "6"),
    "bm-first-item": lambda d, x: d.update_object(x["blend"], "/Multiply"),
    "missing-created": lambda d, x: d.update_object(x["missing"], "<< /LW 9 >>"),
    "holder-same-text": lambda d, x: d.update_object(x["holder"], d.xref_object(x["holder"], compressed=True)),
}


def _open_captured(path):
    attestations = ExtGStateAttestations()
    doc = fitz.open(str(path))
    capture = capture_extgstate(doc, doc[0].xref, attestations=attestations, serialized=False)
    return doc, capture, attestations


def test_identity_holds_on_the_untouched_document(tmp_path):
    path = tmp_path / "identity.pdf"
    _identity_pdf(path)
    doc, capture, attestations = _open_captured(path)
    with doc:
        assert capture.table[b"/A"] == (4.0, KEEP, KEEP, KEEP, 0.5, KEEP)
        assert capture.table[b"/B"] == (KEEP, KEEP, KEEP, KEEP, KEEP, 0.25)
        assert b"/C" not in capture.table
        page = doc[0]  # the reads production makes before a click
        page.read_contents()
        page.get_pixmap(matrix=fitz.Matrix(0.2, 0.2))
        assert identity_holds(doc, capture.deps, attestations, serialized=False)


@pytest.mark.parametrize("mutation", list(MUTATIONS))
def test_identity_misses_after_a_raw_write_to_any_dependency(tmp_path, mutation):
    path = tmp_path / "identity.pdf"
    xrefs = _identity_pdf(path)
    doc, capture, attestations = _open_captured(path)
    with doc:
        MUTATIONS[mutation](doc, xrefs)
        assert not identity_holds(doc, capture.deps, attestations, serialized=False)


def test_identity_misses_after_a_new_refusal_or_a_provenance_flip(tmp_path):
    path = tmp_path / "identity.pdf"
    _identity_pdf(path)
    doc, capture, attestations = _open_captured(path)
    with doc:
        assert not identity_holds(doc, capture.deps, attestations, serialized=True)
        assert not identity_holds(doc, capture.deps, ExtGStateAttestations(), serialized=False)
        assert attestations.record(b"/Z", b"\0" * 32, refused=True)
        assert not identity_holds(doc, capture.deps, attestations, serialized=False)


def test_identity_holds_after_an_unrelated_raw_write(tmp_path):
    path = tmp_path / "identity.pdf"
    xrefs = _identity_pdf(path)
    doc, capture, attestations = _open_captured(path)
    with doc:
        doc.update_object(xrefs["unrelated"], "<< /Foo 2 >>")
        assert identity_holds(doc, capture.deps, attestations, serialized=False)


# ----------------------------------------------------------------------------- C-8 one work budget per resolve


def _indirect_states_pdf(count: int, *, object_streams: bool) -> bytes:
    with fitz.open() as doc:
        page = doc.new_page()
        entries = []
        for k in range(count):
            xref = doc.get_new_xref()
            doc.update_object(xref, f"<< /LW {k + 1} >>")
            entries.append(f"/G{k} {xref} 0 R")
        doc.xref_set_key(page.xref, "Resources", "<< /ExtGState << " + " ".join(entries) + " >> >>")
        return doc.tobytes(use_objstms=int(object_streams))


@pytest.mark.parametrize("object_streams", [False, True], ids=["plain", "objstm"])
def test_past_the_lexed_budget_the_page_is_over_budget(monkeypatch, caplog, object_streams):
    source = _indirect_states_pdf(40, object_streams=object_streams)
    with fitz.open(stream=source, filetype="pdf") as doc:
        assert len(resolve_extgstate(doc, doc[0].xref)) == 40
        monkeypatch.setattr(eg, "MAX_LEXED_BYTES", 300)
        with caplog.at_level(logging.INFO, logger=eg.__name__):
            assert resolve_extgstate(doc, doc[0].xref) == EMPTY_EXTGSTATE
    assert any("lexed bytes" in r.getMessage() for r in caplog.records)


def test_past_the_inflated_budget_the_page_is_over_budget(monkeypatch, caplog):
    source = _indirect_states_pdf(40, object_streams=True)
    with fitz.open(stream=source, filetype="pdf") as doc:
        assert len(resolve_extgstate(doc, doc[0].xref)) == 40
        monkeypatch.setattr(eg, "MAX_INFLATED_BYTES", 100)
        with caplog.at_level(logging.INFO, logger=eg.__name__):
            assert resolve_extgstate(doc, doc[0].xref) == EMPTY_EXTGSTATE
    assert any("inflated" in r.getMessage() for r in caplog.records)


# ----------------------------------------------------------------------------- 9.4 R11 linear work


def test_object_streams_are_read_once_and_the_identity_check_only_prints(monkeypatch):
    count = eg.MAX_STATE_ENTRIES
    with fitz.open() as doc:
        page = doc.new_page()
        entries = []
        for k in range(count):
            xref = doc.get_new_xref()
            doc.update_object(xref, f"<< /Type /ExtGState /LW {k % 7 + 1} >>")
            entries.append(f"/G{k} {xref} 0 R")
        holder = doc.get_new_xref()
        doc.update_object(holder, "<< " + " ".join(entries) + " >>")
        doc.xref_set_key(page.xref, "Resources", f"<< /ExtGState {holder} 0 R >>")
        source = doc.tobytes(use_objstms=1)
    calls = {"header": 0, "reader": 0, "print": 0}
    header, reader, printer = eg._lex_header, eg._RawStateNames.__init__, eg._print_tight

    def count_header(*args, **kwargs):
        calls["header"] += 1
        return header(*args, **kwargs)

    def count_reader(self, *args, **kwargs):
        calls["reader"] += 1
        reader(self, *args, **kwargs)

    def count_print(*args, **kwargs):
        calls["print"] += 1
        return printer(*args, **kwargs)

    monkeypatch.setattr(eg, "_lex_header", count_header)
    monkeypatch.setattr(eg._RawStateNames, "__init__", count_reader)
    monkeypatch.setattr(eg, "_print_tight", count_print)
    attestations = ExtGStateAttestations()
    with fitz.open(stream=source, filetype="pdf") as doc:
        pdf = fitz.mupdf.pdf_document_from_fz_document(doc.this)
        containers = set()
        for xref in range(1, doc.xref_length()):
            entry = fitz.mupdf.ll_pdf_get_xref_entry_no_change(pdf.m_internal, xref)
            if entry is not None and entry.type == "o":
                containers.add(entry.ofs)
        assert len(containers) > 1
        capture = capture_extgstate(doc, doc[0].xref, attestations=attestations, serialized=False)
        assert len(capture.table) == count
        assert calls["header"] == len(containers)  # each container's header once per resolve
        assert calls["reader"] <= count + 1 + len(containers)  # one reader per state, the holder and each header
        for key in calls:
            calls[key] = 0
        assert identity_holds(doc, capture.deps, attestations, serialized=False)
        assert calls == {"header": 0, "reader": 0, "print": len(capture.deps.objects)}


# ----------------------------------------------------------------------------- 6c commit 1 review fixes (F1-F5, N1-N4)


def _one_state_pdf(state: str, *, object_streams: bool = False) -> tuple[bytes, int]:
    """A saved one-page PDF whose ``/ExtGState << /G1 n 0 R >>`` names one indirect state; returns (bytes, n)."""
    with fitz.open() as doc:
        page = doc.new_page()
        xref = doc.get_new_xref()
        doc.update_object(xref, state)
        doc.xref_set_key(page.xref, "Resources", f"<< /ExtGState << /G1 {xref} 0 R >> >>")
        return doc.tobytes(use_objstms=int(object_streams)), xref


@pytest.mark.parametrize(
    ("key", "before", "after", "admitted_after"),
    [
        ("LC", "1", "1.0", False),
        ("LJ", "2", "2.0", False),
        ("OPM", "1", "1.0", False),
        ("BM", "[/Normal 1]", "[/Normal 1.0]", True),  # inside an array: the table keeps the state, the record still moves
        ("LW", "3", "4", True),  # control: a value change the print already shows
    ],
)
def test_f1_an_in_place_int_to_real_write_is_an_identity_miss(key, before, after, admitted_after):
    source, xref = _one_state_pdf(f"<< /{key} {before} /CA 0.5 >>")
    attestations = ExtGStateAttestations()
    with fitz.open(stream=source, filetype="pdf") as doc:
        capture = capture_extgstate(doc, doc[0].xref, attestations=attestations, serialized=False)
        assert b"/G1" in capture.table
        printed = doc.xref_object(xref, compressed=True)
        xref_set_key_exact(doc, xref, key, after)  # in place: the xref entry keeps its offset
        if key != "LW":
            assert doc.xref_object(xref, compressed=True) == printed  # MuPDF prints the real like the integer
        assert not identity_holds(doc, capture.deps, attestations, serialized=False)
        fresh = capture_extgstate(doc, doc[0].xref, attestations=ExtGStateAttestations(), serialized=False)
        assert fresh.deps.objects != capture.deps.objects
        assert (b"/G1" in fresh.table) is admitted_after


def test_f1_a_real_inside_a_nested_inline_dictionary_is_part_of_the_record():
    with fitz.open() as doc:
        page = doc.new_page()
        holder = doc.get_new_xref()
        doc.update_object(holder, "<< /G1 << /LW 2 /CA 0.5 >> >>")
        doc.xref_set_key(page.xref, "Resources", f"<< /ExtGState {holder} 0 R >>")
        source = doc.tobytes()
    attestations = ExtGStateAttestations()
    with fitz.open(stream=source, filetype="pdf") as doc:
        capture = capture_extgstate(doc, doc[0].xref, attestations=attestations, serialized=False)
        assert capture.table[b"/G1"][0] == 2.0
        xref_set_key_exact(doc, holder, "G1/LW", "2.0")
        assert doc.xref_object(holder, compressed=True) == "<</G1<</LW 2/CA .5>>>>"
        assert not identity_holds(doc, capture.deps, attestations, serialized=False)


@pytest.mark.parametrize("layout", ["inline", "indirect"])
def test_f1_an_integral_real_still_reaches_the_draft_through_the_map(layout):
    """The attestation key stays the print digest: MuPDF serializes /LW 2.0 as /LW 2, and the draft must hit."""
    state = "<< /LW 2.0 /ca 1.0 /CA 1.0 >>"
    with fitz.open() as doc:
        page = doc.new_page()
        if layout == "indirect":
            xref = doc.get_new_xref()
            doc.update_object(xref, state)
            state = f"{xref} 0 R"
        doc.xref_set_key(page.xref, "Resources", f"<< /ExtGState << /G1 {state} >> >>")
        source = doc.tobytes()
    attestations = ExtGStateAttestations()
    with fitz.open(stream=source, filetype="pdf") as doc:
        opened = capture_extgstate(doc, doc[0].xref, attestations=attestations, serialized=False)
        draft = doc.tobytes(garbage=0, no_new_id=1)
    assert opened.table[b"/G1"] == (2.0, KEEP, KEEP, KEEP, 1.0, 1.0)
    with fitz.open(stream=draft, filetype="pdf") as doc:
        again = capture_extgstate(doc, doc[0].xref, attestations=attestations, serialized=True)
    assert again.table == opened.table and again.digest == opened.digest


def test_f2_every_dataclass_default_in_vector_paths_is_hashable():
    """Python 3.11 refuses a dataclass default whose class has no __hash__ (mappingproxy gained one only in 3.12, where
    hashing a proxy over a dict still raises): hashing each default catches on 3.12 what 3.11 refuses at import."""
    checked = 0
    for info in pkgutil.iter_modules(model.vector_paths.__path__):
        module = importlib.import_module(f"{model.vector_paths.__name__}.{info.name}")
        for obj in vars(module).values():
            if not (isinstance(obj, type) and dataclasses.is_dataclass(obj) and obj.__module__ == module.__name__):
                continue
            for item in dataclasses.fields(obj):
                if item.default is dataclasses.MISSING:
                    continue
                assert type(item.default).__hash__ is not None, f"{obj.__qualname__}.{item.name}"
                hash(item.default)  # TypeError: an unhashable default such as a mappingproxy over a dict
                checked += 1
    assert checked


def test_f3_an_unreadable_dependency_is_logged_and_misses(monkeypatch, caplog):
    source, xref = _one_state_pdf("<< /LW 3 >>")
    original = eg._fingerprint

    def failing(mu, pdf, num, gen, resolved=None):
        if num == xref:
            raise RuntimeError("unreadable")
        return original(mu, pdf, num, gen, resolved)

    attestations = ExtGStateAttestations()
    with fitz.open(stream=source, filetype="pdf") as doc:
        with monkeypatch.context() as patch, caplog.at_level(logging.DEBUG, logger=eg.__name__):
            patch.setattr(eg, "_fingerprint", failing)
            capture = capture_extgstate(doc, doc[0].xref, attestations=attestations, serialized=False)
        assert any(str(xref) in r.getMessage() and "RuntimeError" in r.getMessage() for r in caplog.records)
        assert not identity_holds(doc, capture.deps, attestations, serialized=False)
        caplog.clear()
        good = capture_extgstate(doc, doc[0].xref, attestations=attestations, serialized=False)
        with monkeypatch.context() as patch, caplog.at_level(logging.DEBUG, logger=eg.__name__):
            patch.setattr(eg, "_fingerprint", failing)
            assert not identity_holds(doc, good.deps, attestations, serialized=False)
        assert any(str(xref) in r.getMessage() and "RuntimeError" in r.getMessage() for r in caplog.records)
        assert identity_holds(doc, good.deps, attestations, serialized=False)


def test_f4_an_in_memory_same_length_container_rewrite_is_a_miss():
    with fitz.open() as doc:
        page = doc.new_page()
        width = doc.get_new_xref()
        doc.update_object(width, "4")
        state = doc.get_new_xref()
        doc.update_object(state, f"<< /LW {width} 0 R /ML 9 >>")
        doc.xref_set_key(page.xref, "Resources", f"<< /ExtGState << /G1 {state} 0 R >> >>")
        source = doc.tobytes(use_objstms=1)
    for compress in (0, 1):
        attestations = ExtGStateAttestations()
        with fitz.open(stream=source, filetype="pdf") as doc:
            capture = capture_extgstate(doc, doc[0].xref, attestations=attestations, serialized=False)
            assert capture.table[b"/G1"] == (4.0, KEEP, KEEP, 9.0, KEEP, KEEP)
            pdf =fitz.mupdf.pdf_document_from_fz_document(doc.this)
            container = fitz.mupdf.ll_pdf_get_xref_entry_no_change(pdf.m_internal, state).ofs
            data = doc.xref_stream(container)
            changed = data.replace(b"/ML 9", b"/LW 9")  # a key twice in the state: MuPDF would keep only one
            assert len(changed) == len(data) and changed != data
            doc.update_stream(container, changed, compress=compress)
            assert not identity_holds(doc, capture.deps, attestations, serialized=False), compress


def test_f4_object_stream_identity_holds_after_production_reads():
    source = _indirect_states_pdf(3, object_streams=True)
    attestations = ExtGStateAttestations()
    with fitz.open(stream=source, filetype="pdf") as doc:
        capture = capture_extgstate(doc, doc[0].xref, attestations=attestations, serialized=False)
        assert len(capture.table) == 3
        page = doc[0]
        page.read_contents()
        page.get_pixmap(matrix=fitz.Matrix(0.2, 0.2))
        assert identity_holds(doc, capture.deps, attestations, serialized=False)


@pytest.mark.parametrize("object_streams", [False, True], ids=["plain", "objstm"])
def test_f5_an_empty_state_name_is_a_name_and_its_siblings_survive(object_streams):
    source = _with_states("/ << /LW 2 >> /G1 << /LW 3 >>", object_streams=object_streams)
    with fitz.open(stream=source, filetype="pdf") as doc:
        capture = capture_extgstate(doc, doc[0].xref, attestations=ExtGStateAttestations(), serialized=False)
    assert dict(capture.table) == {b"/": (2.0,) + (KEEP,) * 5, b"/G1": (3.0,) + (KEEP,) * 5}
    rows = table_rows(capture.table)
    assert rows[0][0] == b"/".hex()
    back = table_from_rows(rows)
    assert dict(back) == dict(capture.table) and table_digest(back) == capture.digest
    assert table_digest({b"/": (KEEP,) * 6}) != table_digest({b"/G1": (KEEP,) * 6})


def test_n1_a_value_beyond_float_range_is_a_value_error():
    for row in (
        [b"/A".hex(), 10**400, None, None, None, None, None],
        [b"/A".hex(), None, None, None, None, 10**400, None],
        [b"/A".hex(), None, 10**400, None, None, None, None],
        [b"/A".hex(), None, None, None, -(10**400), None, None],
    ):
        with pytest.raises(ValueError):
            table_from_rows([row])


def test_n2_the_object_stream_proof_restores_the_file_position():
    with fitz.open() as doc:
        page = doc.new_page()
        holder = doc.get_new_xref()
        doc.update_object(holder, "<< /G1 << /LW 2 >> >>")
        doc.xref_set_key(page.xref, "Resources", f"<< /ExtGState {holder} 0 R >>")
        source = doc.tobytes(use_objstms=1)
    mu = fitz.mupdf
    with fitz.open(stream=source, filetype="pdf") as doc:
        pdf = mu.pdf_document_from_fz_document(doc.this)
        assert mu.ll_pdf_get_xref_entry_no_change(pdf.m_internal, holder).type == "o"
        resolver = eg._Resolver(mu, pdf, attestations=None, serialized=False)
        file = pdf.m_internal.file
        mu.ll_fz_seek(file, 0, 0)
        assert resolver._duplicate_names(holder, ()) == (set(), set())
        assert mu.ll_fz_tell(file) == 0


def test_n3_a_new_in_memory_document_records_its_proofs():
    attestations = ExtGStateAttestations()
    with fitz.open() as doc:
        page = doc.new_page()
        doc.xref_set_key(page.xref, "Resources", "<< /ExtGState << /G1 << /LW 8 /ca 0.5 >> >> >>")
        capture = capture_extgstate(doc, page.xref, attestations=attestations, serialized=False)
        assert capture.table[b"/G1"] == (8.0, KEEP, KEEP, KEEP, 0.5, KEEP)
        assert len(attestations) == 1 and attestations.refusals == 0
        draft = doc.tobytes(garbage=0, no_new_id=1)
    with fitz.open(stream=draft, filetype="pdf") as doc:
        again = capture_extgstate(doc, doc[0].xref, attestations=attestations, serialized=True)
    assert again.table == capture.table and again.digest == capture.digest


def test_n3_a_new_in_memory_document_with_a_full_map_is_over_budget():
    full = ExtGStateAttestations()
    for k in range(MAX_ATTESTATIONS):
        full.record(b"/N%d" % k, b"\1" * 32, refused=False)
    with fitz.open() as doc:
        page = doc.new_page()
        doc.xref_set_key(page.xref, "Resources", "<< /ExtGState << /G1 << /LW 8 >> >> >>")
        assert capture_extgstate(doc, page.xref, attestations=full, serialized=False).table == EMPTY_EXTGSTATE
        assert resolve_extgstate(doc, page.xref)[b"/G1"][0] == 8.0  # no map: nothing to record, admitted as before


def test_n4_a_holder_over_the_lexed_budget_on_the_first_proof_is_over_budget(caplog):
    with fitz.open() as doc:
        page = doc.new_page()
        doc.xref_set_key(page.xref, "Junk", "(" + "x" * (eg.MAX_LEXED_BYTES + 4096) + ")")
        doc.xref_set_key(page.xref, "Resources", "<< /ExtGState << /G1 << /LW 8 >> >> >>")
        source = doc.tobytes()
    with fitz.open(stream=source, filetype="pdf") as doc:
        with caplog.at_level(logging.DEBUG, logger=eg.__name__):
            assert resolve_extgstate(doc, doc[0].xref) == EMPTY_EXTGSTATE
    messages = [(r.levelno, r.getMessage()) for r in caplog.records]
    assert any(level == logging.INFO and "over budget" in text and "lexed bytes" in text for level, text in messages)
    assert not any("unreadable" in text for _, text in messages)

# ----------------------------------------------------------------------------- R1 and the live-handle serialization


def _objstm_states_source(count: int = 2) -> tuple[bytes, list[int]]:
    """A one-page PDF in object streams: ``count`` indirect states, one of them naming an indirect width."""
    with fitz.open() as doc:
        page = doc.new_page()
        width = doc.get_new_xref()
        doc.update_object(width, "4")
        states = []
        for k in range(count):
            xref = doc.get_new_xref()
            doc.update_object(xref, f"<< /LW {width} 0 R /ML {9 + k} >>" if k == 0 else f"<< /LW {k + 1} /ca 0.5 >>")
            states.append(xref)
        names = " ".join(f"/G{k} {xref} 0 R" for k, xref in enumerate(states))
        doc.xref_set_key(page.xref, "Resources", f"<< /ExtGState << {names} >> >>")
        return doc.tobytes(use_objstms=1), states


def _container_of(doc, number):
    pdf = fitz.mupdf.pdf_document_from_fz_document(doc.this)
    return fitz.mupdf.ll_pdf_get_xref_entry_no_change(pdf.m_internal, number).ofs


@pytest.mark.parametrize("layout", ["inline", "indirect"])
@pytest.mark.parametrize("object_streams", [False, True], ids=["plain", "objstm"])
def test_r1_a_capture_verifies_on_the_untouched_handle_for_every_layout(layout, object_streams):
    with fitz.open() as doc:
        page = doc.new_page()
        state = "<< /LW 3 /ca 0.5 >>"
        if layout == "indirect":
            xref = doc.get_new_xref()
            doc.update_object(xref, state)
            state = f"{xref} 0 R"
        doc.xref_set_key(page.xref, "Resources", f"<< /ExtGState << /G1 {state} >> >>")
        source = doc.tobytes(use_objstms=int(object_streams))
    attestations = ExtGStateAttestations()
    with fitz.open(stream=source, filetype="pdf") as doc:
        capture = capture_extgstate(doc, doc[0].xref, attestations=attestations, serialized=False)
        assert capture.table[b"/G1"] == (3.0, KEEP, KEEP, KEEP, 0.5, KEEP)
        assert identity_holds(doc, capture.deps, attestations, serialized=False)


def test_r1_an_object_stream_held_in_memory_at_capture_is_bytes_only_and_still_verifies(caplog):
    source, states = _objstm_states_source()
    with fitz.open(stream=source, filetype="pdf") as doc:
        container = _container_of(doc, states[0])
        doc.update_stream(container, doc.xref_stream(container), compress=0)  # the same bytes, now held in memory
        attestations = ExtGStateAttestations()
        with caplog.at_level(logging.DEBUG, logger=eg.logger.name):
            capture = capture_extgstate(doc, doc[0].xref, attestations=attestations, serialized=False)
        assert capture.table is EMPTY_EXTGSTATE  # the bytes prove nothing and the map has no verdict yet
        assert "held in memory" in caplog.text
        assert identity_holds(doc, capture.deps, attestations, serialized=False)


def test_r1_a_container_buffered_after_the_proof_keeps_the_table_through_the_map():
    source, states = _objstm_states_source()
    attestations = ExtGStateAttestations()
    with fitz.open(stream=source, filetype="pdf") as doc:
        first = capture_extgstate(doc, doc[0].xref, attestations=attestations, serialized=False)
        assert len(first.table) == 2
        container = _container_of(doc, states[0])
        doc.update_stream(container, doc.xref_stream(container), compress=0)
        assert not identity_holds(doc, first.deps, attestations, serialized=False)
        second = capture_extgstate(doc, doc[0].xref, attestations=attestations, serialized=False)
        assert second.digest == first.digest and len(second.table) == 2
        assert identity_holds(doc, second.deps, attestations, serialized=False)


@pytest.mark.parametrize("compress", [0, 1])
def test_serialization_of_the_live_handle_keeps_the_table_through_the_map(tmp_path, compress):
    """``serialize_in_memory`` runs on the open document and rewrites its object-stream entries (``o`` to ``n`` with the
    container number as offset): the identity misses once, the recapture reads the same table from the map."""
    from model.doc_bytes import serialize_in_memory

    source, states = _objstm_states_source()
    path = tmp_path / "objstm.pdf"
    path.write_bytes(source)
    attestations = ExtGStateAttestations()
    with fitz.open(str(path)) as doc:
        before = capture_extgstate(doc, doc[0].xref, attestations=attestations, serialized=False)
        assert len(before.table) == 2
        serialize_in_memory(doc, garbage=0, no_new_id=1, encryption=fitz.PDF_ENCRYPT_KEEP)
        pdf = fitz.mupdf.pdf_document_from_fz_document(doc.this)
        assert fitz.mupdf.ll_pdf_get_xref_entry_no_change(pdf.m_internal, states[0]).type == "n"  # the flip
        assert not identity_holds(doc, before.deps, attestations, serialized=False)
        after = capture_extgstate(doc, doc[0].xref, attestations=attestations, serialized=False)
        assert after.digest == before.digest and dict(after.table) == dict(before.table)
        assert identity_holds(doc, after.deps, attestations, serialized=False)
        serialize_in_memory(doc, garbage=0, no_new_id=1, encryption=fitz.PDF_ENCRYPT_KEEP)
        assert identity_holds(doc, after.deps, attestations, serialized=False)  # a second serialization changes nothing
        doc.update_object(states[1], "<< /LW 9 /ca 0.5 >>")  # an edit the map never saw
        edited = capture_extgstate(doc, doc[0].xref, attestations=attestations, serialized=False)
        assert edited.table is EMPTY_EXTGSTATE


def test_a_page_first_captured_after_the_live_handle_was_serialized_is_bytes_only(tmp_path):
    from model.doc_bytes import serialize_in_memory

    source, _ = _objstm_states_source()
    path = tmp_path / "objstm.pdf"
    path.write_bytes(source)
    with fitz.open(str(path)) as doc:
        serialize_in_memory(doc, garbage=0, no_new_id=1, encryption=fitz.PDF_ENCRYPT_KEEP)
        capture = capture_extgstate(doc, doc[0].xref, attestations=ExtGStateAttestations(), serialized=False)
        assert capture.table is EMPTY_EXTGSTATE  # nothing proved it while the entries were the file's

# ----------------------------------------------------------------------------- (f) a holder edited in place

_STALE_API = "xref_set_key_exact keeps the xref offset, so the file proof lexes the bytes the file had"


def _entry_offset(doc, xref):
    from pymupdf import mupdf

    pdf = mupdf.pdf_specifics(doc)
    return int(mupdf.ll_pdf_get_xref_entry_no_change(pdf.m_internal, xref).ofs)


def test_f_an_in_place_edit_keeps_the_xref_offset():
    """The premise of (f): nothing clears the offset, so ``_NoFileProof`` never fires for an edited holder."""
    source, xref = _one_state_pdf("<< /LW 3 /CA 0.5 >>")
    with fitz.open(stream=source, filetype="pdf") as doc:
        before = _entry_offset(doc, xref)
        assert before > 0
        xref_set_key_exact(doc, xref, "LW", "4")
        assert _entry_offset(doc, xref) == before, _STALE_API


def test_f_a_stale_file_proof_only_over_refuses():
    """A state whose bytes repeat a key stays refused after an in-place edit collapsed it, and a name added by the
    edit is admitted: the writer API cannot create a repeated key, so the old bytes can only refuse more, never less."""
    source = _duplicate_lw_pdf("indirect")
    attestations = ExtGStateAttestations()
    with fitz.open(stream=source, filetype="pdf") as doc:
        page = doc[0].xref
        opened = capture_extgstate(doc, page, attestations=attestations, serialized=False)
        assert b"/G1" not in opened.table  # /LW 4 /LW 16: refused
        state = int(doc.xref_get_key(page, "Resources/ExtGState/G1")[1].split()[0])
        xref_set_key_exact(doc, state, "CA", "0.5")  # the typed dictionary now holds one /LW, in place
        xref_set_key_exact(doc, page, "Resources/ExtGState/G2", "<< /LW 7 >>")
        after = capture_extgstate(doc, page, attestations=attestations, serialized=False)
        assert b"/G1" not in after.table, _STALE_API  # over-refused: the live object has no repeated key left
        assert after.table[b"/G2"][0] == 7.0  # the name the edit added has no repeat in any bytes
        assert after.deps.objects != opened.deps.objects


def test_f_a_bad_state_linked_into_an_edited_holder_stays_refused():
    """Neon 12-17: the edited holder's stale bytes say nothing about a state it now points to; that state's own
    unedited bytes (a key twice) are lexed at its own, valid offset."""
    source = _duplicate_lw_pdf("indirect")
    with fitz.open(stream=source, filetype="pdf") as doc:
        page = doc[0].xref
        bad = int(doc.xref_get_key(page, "Resources/ExtGState/G1")[1].split()[0])
        xref_set_key_exact(doc, page, "Resources/ExtGState/G1", "<< /LW 5 >>")  # inline, clean: admitted
        xref_set_key_exact(doc, page, "Resources/ExtGState/G2", f"{bad} 0 R")  # the unedited bad object
        table = capture_extgstate(doc, page, attestations=ExtGStateAttestations(), serialized=False).table
        assert table[b"/G1"][0] == 5.0
        assert b"/G2" not in table


def test_f_an_inline_extgstate_added_where_the_old_bytes_had_none_is_read():
    with fitz.open(stream=_with_states("/G0 << /LW 2 >>"), filetype="pdf") as doc:
        page = doc[0].xref
        xref_set_key_exact(doc, page, "Resources/ExtGState/G1", "<< /LW 6 >>")
        table = capture_extgstate(doc, page, attestations=ExtGStateAttestations(), serialized=False).table
        assert table[b"/G1"][0] == 6.0 and table[b"/G0"][0] == 2.0


def test_a_closed_or_non_pdf_handle_is_bytes_only_not_a_segfault():
    """Carbon slice review 12-18 (3): ``pdf_document_from_fz_document`` hands C a NULL pointer for these."""
    doc = fitz.open()
    page = doc.new_page().xref
    attestations = ExtGStateAttestations()
    held = capture_extgstate(doc, page, attestations=attestations, serialized=False)
    doc.close()
    assert capture_extgstate(doc, page, attestations=attestations, serialized=False).table == EMPTY_EXTGSTATE
    assert not identity_holds(doc, dataclasses.replace(held.deps, objects=held.deps.objects or ((1,) * 7 + (b"x",),)), attestations, serialized=False)
    with fitz.open(stream=b"plain text", filetype="txt") as text:
        assert capture_extgstate(text, 1, attestations=None, serialized=False).table == EMPTY_EXTGSTATE
