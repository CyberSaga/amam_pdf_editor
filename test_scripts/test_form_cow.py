"""U4 prototype: copy-on-write edits inside shared Form XObjects, judged by two renderers and the whole object table.

Every edited twin is compared with an EXPECTED document written by hand (form_twins), in MuPDF and Poppler, page by page.
The canary shows the oracle catches the naive edit (writing the shared form in place)."""

from __future__ import annotations

from pathlib import Path

import fitz
import numpy as np
import pytest

from model.form_proto import edits, fork, topology
from model.vector_paths import commit_state as cs
from test_scripts import form_oracles as oracle
from test_scripts import form_twins as twins

by_case = pytest.mark.parametrize("case", twins.CASES, ids=lambda c: c.name)
PAGE_SHIFT = (6.0, -4.0)  # unrotated page points, y down


def _open(data: bytes) -> fitz.Document:
    return fitz.open("pdf", data)


def _occurrence(doc: fitz.Document, case: twins.Case) -> topology.Occurrence:
    walk = topology.walk_page(doc, 0)
    assert len(walk.occurrences) == case.expected_calls
    return walk.occurrences[case.occurrence]


def _save(doc: fitz.Document) -> bytes:
    return doc.tobytes(garbage=0, no_new_id=True)


def _form_shift(case: twins.Case) -> tuple[float, float]:
    """PAGE_SHIFT in leaf form space, from the twin's own construction (numpy, no product code)."""
    a, b, c, d, _, _ = case.page_ctm
    unit = 2.0 if case.name == "rotated_page" else 1.0  # /UserUnit: one user unit is two page points
    x, y = np.linalg.solve(np.array([[a, c], [b, d]]), np.array([PAGE_SHIFT[0], -PAGE_SHIFT[1]]) / unit)
    return float(x), float(y)


def _assert_matches(edited: bytes, expected: bytes, before: bytes, tmp_path: Path) -> None:
    got, want = oracle.render_both(edited, tmp_path / "got"), oracle.render_both(expected, tmp_path / "want")
    old = oracle.render_both(before, tmp_path / "old")
    for engine in got:  # MuPDF always, Poppler where it is installed
        assert len(got[engine]) == len(want[engine]) == len(old[engine])
        for number, (g, w, o) in enumerate(zip(got[engine], want[engine], old[engine], strict=True)):
            assert oracle.worst(g, w) <= oracle.EDGE, (engine, number)
            if number:
                assert oracle.worst(g, o) == 0, (engine, "another page changed", number)
        assert oracle.changed(got[engine][0], old[engine][0], oracle.EDGE).any(), (engine, "nothing changed")


def _fork(case: twins.Case, make):
    """(before bytes, edited bytes, saved and reopened) with the whole-document proof run on the draft."""
    before = case.spec.build()
    doc = _open(before)
    occurrence = _occurrence(doc, case)
    new_leaf = make(doc, occurrence)
    table, page_items = cs.digest_table(doc), topology.object_items(doc, occurrence.page_xref)
    sources = {link.form.xref: (doc.xref_stream_raw(link.form.xref), doc.xref_object(link.form.xref)) for link in occurrence.links}
    result = fork.fork_occurrence(doc, occurrence, new_leaf)
    assert fork.foreign_changes(table, page_items, doc, result) == []
    for xref, kept in sources.items():
        assert (doc.xref_stream_raw(xref), doc.xref_object(xref)) == kept
    edited = _save(doc)
    doc.close()
    return before, edited


# ------------------------------------------------------------------------------------------------- topology


@by_case
def test_the_walk_composes_the_matrix_chain(case):
    doc = _open(case.spec.build())
    occurrence = _occurrence(doc, case)
    assert occurrence.to_user == pytest.approx(case.page_ctm, abs=1e-6)
    assert not occurrence.singular


def test_a_self_referencing_form_is_a_cycle_not_a_hang():
    spec = twins.Spec((twins.Page(twins.do(twins.SMALL, "Loop")),), {"Loop": twins.Form(b"/Loop Do", forms=("Loop",))})
    walk = topology.walk_page(_open(spec.build()), 0)
    assert (len(walk.occurrences), walk.cycles) == (1, 1)


def test_state_and_ctm_cross_a_stream_boundary_and_q_restores_them():
    content = b"q 2 0 0 2 0 0 cm 3 w 5 Tc /Sym Do Q /Sym Do"
    facts = topology.read_content([(1, content[:20]), (2, content[20:])])
    assert [c.ctm for c in facts.calls] == [(2, 0, 0, 2, 0, 0), topology.IDENTITY]
    assert [[op.raw for op in c.state] for c in facts.calls] == [[b"3 w", b"5 Tc"], []]


# ------------------------------------------------------------------------------------------------- edits


@by_case
def test_deleting_a_path_changes_one_occurrence(case, tmp_path):
    def make(doc, occurrence):
        source = edits.index_form(doc, occurrence)
        assert len(source.index.paths) == 3
        return edits.delete_paths(source, np.array([False, True, False]))

    before, edited = _fork(case, make)
    _assert_matches(edited, case.expected(twins.symbol(skip=(1,))), before, tmp_path)


@by_case
def test_moving_a_path_lands_where_the_page_shift_says(case, tmp_path):
    def make(doc, occurrence):
        return edits.move_paths(edits.index_form(doc, occurrence), np.array([False, True, True]), *PAGE_SHIFT)

    shift = _form_shift(case)
    before, edited = _fork(case, make)
    _assert_matches(edited, case.expected(twins.symbol(shift={1: shift, 2: shift})), before, tmp_path)


@by_case
def test_replacing_text_changes_one_occurrence(case, tmp_path):
    doc = _open(case.spec.build())
    origin = _text_origin(doc, _occurrence(doc, case))
    try:
        before, edited = _fork(case, lambda d, o: edits.plan_text(d, o, "ABAB", "BABA", origin).new_form)
    except fork.FormEditRefused as exc:
        assert (case.name, exc.code) in TEXT_REFUSED, exc
        assert exc.detail == TEXT_REFUSED[case.name, exc.code]
        return
    assert case.name not in {name for name, _ in TEXT_REFUSED}
    _assert_matches(edited, case.expected(twins.symbol(text="BABA")), before, tmp_path)


# the shipped engine's own gates on the composed matrix: the same text drawn directly on a page refuses the same way
TEXT_REFUSED = {
    ("rotated_scaled", "text"): "trm_non_uniform_scale",
    ("sheared", "text"): "trm_sheared",
    ("mirrored", "text"): "trm_reflected",
}


def _text_origin(doc: fitz.Document, occurrence: topology.Occurrence) -> tuple[float, float]:
    from model.pdf_content_ops import affine_point
    from model.text_commit.transforms import page_visual_frame

    point = fitz.Point(*affine_point(occurrence.to_user, 10, 60)) * page_visual_frame(doc[0]).visual
    return point.x, point.y


# ------------------------------------------------------------------------------------------------- the oracle itself


@pytest.mark.parametrize("name", ["twice_on_a_page", "nested", "inherited_and_shared_contents"])
def test_canary_writing_the_shared_form_in_place_fails_the_oracle(name, tmp_path):
    case = next(c for c in twins.CASES if c.name == name)
    before = case.spec.build()
    doc = _open(before)
    occurrence = _occurrence(doc, case)
    table = cs.digest_table(doc)
    doc.update_stream(occurrence.leaf.xref, twins.symbol(skip=(1,)))
    assert cs.digest_table(doc).entries != table.entries
    with pytest.raises(AssertionError):
        _assert_matches(_save(doc), case.expected(twins.symbol(skip=(1,))), before, tmp_path)


def test_canary_a_tenth_of_a_point_fails_the_oracle(tmp_path):
    case = twins.CASES[0]
    x, y = _form_shift(case)
    before, edited = _fork(
        case, lambda d, o: edits.move_paths(edits.index_form(d, o), np.array([False, True, True]), *PAGE_SHIFT)
    )
    with pytest.raises(AssertionError):
        _assert_matches(edited, case.expected(twins.symbol(shift={1: (x + 0.1, y), 2: (x + 0.1, y)})), before, tmp_path)


def test_a_configured_renderer_that_is_gone_fails_and_is_not_skipped(monkeypatch, tmp_path):
    """``None`` means not installed, and skips; a ``PDF_EDITOR_PDFTOPPM`` that names no file is a fault of the set-up."""
    gone = str(tmp_path / "gone" / "pdftoppm.exe")
    monkeypatch.setenv("PDF_EDITOR_PDFTOPPM", gone)
    assert oracle.pdftoppm() == gone
    with pytest.raises(FileNotFoundError):
        oracle.render_poppler(twins.CASES[0].spec.build(), tmp_path / "render", page=0)


# ------------------------------------------------------------------------------------------------- refusals


def _refused(spec: twins.Spec, code: str, make=None, index: int = 0) -> None:
    data = spec.build()
    doc = _open(data)
    occurrence = topology.walk_page(doc, 0).occurrences[index]
    kept = _save(doc)
    with pytest.raises(fork.FormEditRefused) as caught:
        leaf = make(doc, occurrence) if make else b""
        fork.fork_occurrence(doc, occurrence, leaf)
    assert caught.value.code == code, caught.value
    assert _save(doc) == kept


def _one(form: twins.Form, content: bytes | None = None) -> twins.Spec:
    return twins.Spec((twins.Page(content or twins.do(twins.SMALL)),), {"Sym": form})


def test_what_cannot_be_proved_is_refused_and_nothing_changes():
    sym = twins.Form(twins.symbol())
    _refused(_one(twins.Form(twins.symbol(), extra="/StructParents 0")), "structure_parent")
    _refused(_one(sym, twins.do((1, 0, 0, 0, 40, 40))), "singular_matrix")
    _refused(_one(twins.Form(b"q 1 0 0 1 cm Q")), "malformed_content")
    _refused(_one(sym, b"BT /Sym Do ET"), "do_in_text_object")
    middle = twins.Form(twins.do(twins.SMALL), bbox=(0, 0, 400, 300), own_resources=False)
    _refused(twins.Spec((twins.Page(b"/Mid Do"),), {"Sym": sym, "Mid": middle}), "container_without_resources", index=1)


def test_a_layer_a_clip_or_the_form_box_refuses_the_vector_edit():
    row = np.array([False, True, False])

    def move(dx):
        return lambda doc, occ: edits.move_paths(edits.index_form(doc, occ), row, dx, 0.0)

    sym = twins.Form(twins.symbol())
    _refused(_one(sym, b"/OC /P BDC " + twins.do(twins.SMALL) + b" EMC"), "optional_content", move(1.0))
    _refused(_one(sym, b"0 0 300 300 re W n " + twins.do(twins.SMALL)), "clipped", move(1.0))
    _refused(_one(sym), "leaves_bbox", move(90.0))
    _refused(_one(sym), "selection", lambda d, o: edits.delete_paths(edits.index_form(d, o), np.zeros(3, bool)))


def test_a_stale_occurrence_is_refused():
    doc = _open(_one(twins.Form(twins.symbol())).build())
    occurrence = topology.walk_page(doc, 0).occurrences[0]
    doc.update_stream(occurrence.leaf.xref, twins.symbol(text="BBBB"))
    with pytest.raises(fork.FormEditRefused) as caught:
        fork.fork_occurrence(doc, occurrence, b"")
    assert caught.value.code == "stale"


def test_an_encrypted_document_is_refused():
    plain = _open(_one(twins.Form(twins.symbol())).build())
    doc = _open(plain.tobytes(encryption=fitz.PDF_ENCRYPT_AES_256, owner_pw="o", user_pw=""))
    occurrence = topology.walk_page(doc, 0).occurrences[0]
    assert fork.refusal(doc, occurrence).code == "encrypted"


# ------------------------------------------------------------------------------------------------- after the edit


def test_a_second_edit_forks_the_fork_and_the_source_can_be_edited_too():
    case = twins.CASES[0]
    doc = _open(case.spec.build())
    source = topology.walk_page(doc, 0).occurrences[0].leaf.xref
    first = fork.fork_occurrence(doc, topology.walk_page(doc, 0).occurrences[0], twins.symbol(skip=(0,)))
    second = fork.fork_occurrence(doc, topology.walk_page(doc, 0).occurrences[0], twins.symbol(skip=(0, 1)))
    assert second.forked[0][0] == first.forked[0][1]
    other = topology.walk_page(doc, 0).occurrences[1]
    assert other.leaf.xref == source
    fork.fork_occurrence(doc, other, twins.symbol(skip=(2,)))
    leaves = [doc.xref_stream(o.leaf.xref) for o in topology.walk_page(doc, 0).occurrences]
    assert leaves == [twins.symbol(skip=(0, 1)), twins.symbol(skip=(2,))]


def test_the_last_user_leaves_an_orphan_that_a_collecting_save_drops():
    doc = _open(_one(twins.Form(twins.symbol(text="SECRET"))).build())
    occurrence = topology.walk_page(doc, 0).occurrences[0]
    result = fork.fork_occurrence(doc, occurrence, twins.symbol(text="PUBLIC"))
    assert occurrence.leaf.xref in fork.orphaned(doc, result)

    def streams(data):
        d = _open(data)
        return b"".join(d.xref_stream(x) or b"" for x in range(1, d.xref_length()) if d.xref_is_stream(x))

    assert b"SECRET" in streams(doc.tobytes(garbage=0))  # the limit the report states
    kept = streams(doc.tobytes(garbage=1))
    assert b"SECRET" not in kept and b"PUBLIC" in kept
