"""The write-effect guard (scripts/pytest_write_guard.py): what it flags, what it lets through, and that its
allowlist only shrinks."""

from __future__ import annotations

from pathlib import Path

import fitz
import pytest

from model.edit_commands import AddTextboxCommand
from model.pdf_model import PDFModel
from scripts import pytest_write_guard as guard

# The allowlist may only shrink: lower these numbers when a path is routed, never raise them.  Keyed on (site, entry)
# since B7 step 7 (F4): the 18 sites of before plus the two the guard could not see until it knew ``xref_set_key_exact``
# (F3: ``_translate_annot``, ``_remove_native_image_invocation``), one key per recorded way in.  2026-12-24: 20 -> 18
# sites and 42 -> 27 paths, the rotated-page reads no longer write (model/unrotated_page.py).
KNOWN_UNGATED_SITES_CEILING = 18
KNOWN_UNGATED_PATHS_CEILING = 27


@pytest.fixture
def model(tmp_path: Path):
    path = tmp_path / "blank.pdf"
    doc = fitz.open()
    doc.new_page(width=595, height=842)
    doc.save(str(path), garbage=0)
    doc.close()
    m = PDFModel()
    m.open_pdf(str(path))
    guard.take_findings()  # the open itself is gated; start from a clean slate regardless
    yield m
    m.close_all_sessions()


def test_the_allowlist_only_shrinks() -> None:
    assert len({site for site, _entry in guard._KNOWN_UNGATED_SITES}) <= KNOWN_UNGATED_SITES_CEILING
    assert len(guard._KNOWN_UNGATED_SITES) <= KNOWN_UNGATED_PATHS_CEILING
    for name in {part for key in guard._KNOWN_UNGATED_SITES for part in key}:
        path, _, function = name.partition(":")
        assert (guard.ROOT / path).is_file(), f"{name}: the file is gone, drop the entry"
        last = function.replace(".<locals>", "").replace(".<lambda>", "").split(".")[-1]
        assert last in (guard.ROOT / path).read_text(encoding="utf-8-sig"), f"{name}: renamed?"


def test_production_site_only_names_production_files() -> None:
    root = guard.ROOT
    assert guard.production_site(str(root / "model" / "pdf_model.py"), "PDFModel.save_as") == "model/pdf_model.py:PDFModel.save_as"
    assert guard.production_site(str(root / "test_scripts" / "test_x.py"), "test_x") is None
    assert guard.production_site(str(root / "scripts" / "run_suite.py"), "main") is None
    assert guard.production_site(str(root.parent / "elsewhere" / "model" / "a.py"), "f") is None


def test_a_write_from_test_code_is_not_a_finding(model: PDFModel) -> None:
    model.doc.xref_set_key(model.doc.pdf_catalog(), "B7Probe", "(x)")
    assert guard.take_findings() == []


def test_a_gated_entry_is_not_a_finding(model: PDFModel) -> None:
    model.insert_blank_page(1)
    assert guard.take_findings() == []


def test_a_command_step_is_not_a_finding(model: PDFModel) -> None:
    snapshot = model._capture_page_snapshot(0)
    model.command_manager.execute(
        AddTextboxCommand(model, 1, fitz.Rect(72, 72, 400, 112), "x", "helv", 14, (0, 0, 0), snapshot)
    )
    model.command_manager.undo()
    model.command_manager.redo()
    assert guard.take_findings() == []


def test_a_lease_holder_may_write(model: PDFModel) -> None:
    with model.write_transaction("x") as lease:
        model.insert_blank_page(1, write_lease=lease)
    assert guard.take_findings() == []


def test_a_write_to_a_private_copy_is_not_a_finding(model: PDFModel, tmp_path: Path) -> None:
    with model.cached_isolated_copy() as copy:
        assert copy is not model.doc
    assert guard.take_findings() == []


def _rotated_model(tmp_path: Path) -> PDFModel:
    doc = fitz.open()
    page = doc.new_page()
    page.insert_text((72, 200), "rotated page")
    page.set_rotation(90)
    path = tmp_path / "rotated.pdf"
    doc.save(str(path), garbage=0)
    doc.close()
    rotated = PDFModel()
    rotated.open_pdf(str(path))
    guard.take_findings()
    return rotated


def test_indexing_a_rotated_live_page_is_not_a_write_but_the_old_recipe_still_is_a_finding(tmp_path: Path) -> None:
    """The index used to set a rotated live page to 0 and back, which flipped ``doc.is_dirty`` (found 2026-12-19, fixed
    2026-12-24 by ``model.unrotated_page``).  The same recipe written by production code is still caught."""
    rotated = _rotated_model(tmp_path)
    try:
        live = rotated.doc
        page_object = live.xref_object(live[0].xref, compressed=False)
        rotated.ensure_page_index_built(1)
        assert guard.take_findings() == []
        assert live.is_dirty is False
        assert live.xref_object(live[0].xref, compressed=False) == page_object

        read = _production(
            "def read(page):\n    old = page.rotation\n    page.set_rotation(0)\n    page.set_rotation(old)\n", "read"
        )
        read(live[0])
        assert {site for _m, site, _t, _entry in guard.take_findings()} == {"model/write_guard_probe.py:read"}
        assert live.xref_object(live[0].xref, compressed=False) == page_object, "the content is restored"
        assert live.is_dirty is True, "and still the live handle is dirty"
    finally:
        rotated.close_all_sessions()


def test_every_allowlisted_site_has_a_reason_that_names_how_it_is_reached() -> None:
    assert all(len(reason) > 30 for reason in guard._KNOWN_UNGATED_SITES.values())


# ---- F3 / F4 (plans/doc-mutation-gate-proposal.md 9.2) and the vector-transaction rule (B7 step 7, D57) ------------
def _production(source: str, name: str, module: str = "model/write_guard_probe.py"):
    """``name`` compiled from ``source`` as if it stood in ``module`` of this repository (a fake production frame)."""
    namespace: dict = {}
    exec(compile(source, str(guard.ROOT / module), "exec"), namespace)  # noqa: S102 - test-only source above
    return namespace[name]


_EXACT = (
    "from utils.pdf_object_source import exact_set_key, xref_set_key_exact\n"
    "def write(doc):\n    xref_set_key_exact(doc, doc.pdf_catalog(), 'B7Probe', '(x)')\n"
    "def routed(doc):\n    with exact_set_key(doc):\n        doc.xref_set_key(doc.pdf_catalog(), 'B7Probe', '(x)')\n"
)


@pytest.mark.parametrize("name", ["write", "routed"])
def test_an_exact_key_write_is_a_finding_at_its_caller(model: PDFModel, name: str) -> None:
    """F3: ``pdf_dict_puts`` bypasses ``Document.xref_set_key``; the import-by-name and the instance patch both count."""
    _production(_EXACT, name)(model.doc)
    assert {(m, s) for m, s, _t, _e in guard.take_findings()} == {
        ("xref_set_key_exact", f"model/write_guard_probe.py:{name}")
    }


def test_an_exact_key_write_under_a_gated_entry_or_on_a_private_copy_is_not_a_finding(model: PDFModel) -> None:
    write = _production(_EXACT, "write")
    with model.write_gate.begin("text"):
        write(model.doc)
    with fitz.open() as private:
        private.new_page()
        write(private)
    assert guard.take_findings() == []


@pytest.mark.parametrize(
    ("options", "finds"), [("", True), (", annots=False, links=False, widgets=False", False), (", annots=False", True)]
)
def test_a_full_graft_from_the_live_handle_is_a_finding(model: PDFModel, options: str, finds: bool) -> None:
    """F3: ``insert_pdf`` strips widget /P of its SOURCE and dirties it, except for a content-only graft (P3, D15)."""
    graft = _production(
        f"def graft(target, live):\n    target.insert_pdf(live{options})\n", "graft"
    )
    with fitz.open() as target:
        graft(target, model.doc)
    found = {(m, s) for m, s, _t, _e in guard.take_findings()}
    assert found == ({("Document.insert_pdf(source)", "model/write_guard_probe.py:graft")} if finds else set())


def test_a_write_to_the_published_handle_inside_an_unpublished_vector_transaction_is_a_finding(model: PDFModel) -> None:
    """D57: a vector transaction writes its private draft only, so until its swap ANY production write to the published
    handle came from a handler its pump let run.  The held lease used to hide exactly those."""
    write = _production(
        "def write(doc):\n    doc.xref_set_key(doc.pdf_catalog(), 'B7Probe', '(x)')\n", "write"
    )
    with model.write_transaction("vector_delete") as lease:
        write(model.doc)
        assert [(m, s) for m, s, _t, _e in guard.take_findings()] == [
            (f"Document.xref_set_key {guard.IN_VECTOR_TRANSACTION}", "model/write_guard_probe.py:write")
        ]
        lease.published = True
        write(model.doc)
        assert guard.take_findings() == []
        lease.published = False


@pytest.mark.parametrize("read", ["get_text()", "get_text('rawdict')", "get_texttrace()", "get_drawings()", "search_for('x')"])
def test_a_pymupdf_read_that_writes_a_rotated_page_counts_inside_a_vector_transaction(model: PDFModel, read: str) -> None:
    """D57: PyMuPDF sets a rotated page's /Rotate to 0 and back to read it, below any production call the guard judged."""
    reader = _production(f"def read(page):\n    page.{read}\n", "read")
    page = model.doc[0]
    with model.write_transaction("vector_delete"):
        reader(page)
        assert guard.take_findings() == []  # not rotated: nothing written
        page.set_rotation(90)  # by the test
        reader(page)
        found = guard.take_findings()
        assert found and {s for _m, s, _t, _e in found} == {"model/write_guard_probe.py:read"}
        assert all(guard.IN_VECTOR_TRANSACTION in m for m, _s, _t, _e in found)
        page.get_text()  # by the test, through pdf_model's get_text shim
        assert guard.take_findings() == []
    reader(page)  # outside a transaction: the known text-fidelity class
    assert guard.take_findings() == []


def test_a_vector_transaction_finding_is_never_excused_by_the_allowlist() -> None:
    (site, entry) = next(iter(guard._KNOWN_UNGATED_SITES))
    plain = ("Page.set_rotation", site, "t", entry)
    pumped = (f"Page.set_rotation {guard.IN_VECTOR_TRANSACTION}", site, "t", entry)
    assert guard.unknown_findings([plain]) == []
    assert guard.unknown_findings([pumped]) == [pumped]


def test_the_allowlist_is_keyed_by_site_and_entry() -> None:
    """F4: a new ungated path to an allowlisted site is a finding."""
    (site, entry) = next(iter(guard._KNOWN_UNGATED_SITES))
    known = ("Page.set_rotation", site, "t", entry)
    new_path = ("Page.set_rotation", site, "t", "controller/pdf_controller.py:PDFController.brand_new")
    assert guard.unknown_findings([known]) == []
    assert guard.unknown_findings([new_path]) == [new_path]
