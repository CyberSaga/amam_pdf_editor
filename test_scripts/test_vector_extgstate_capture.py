"""B7 drafts 6c commit 1 (design plans/b7-drafts-6c-design.md 2.1, 2.6, C-6, C-7, C-8, 9.1-9.4): the ExtGState resolver
reads alpha, keeps a per-model attestation map, resolves object streams in one pass under one work budget, and returns a
capture (table, digest, dependencies) whose identity a later check recomputes without lexing or inflating anything.

Every document is built here (fitz, then saved or serialized), never read from test_files.
"""

from __future__ import annotations

import logging
import math

import fitz
import pytest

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
