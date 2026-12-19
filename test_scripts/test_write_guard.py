"""The write-effect guard (scripts/pytest_write_guard.py): what it flags, what it lets through, and that its
allowlist only shrinks."""

from __future__ import annotations

from pathlib import Path

import fitz
import pytest

from model.edit_commands import AddTextboxCommand
from model.pdf_model import PDFModel
from scripts import pytest_write_guard as guard

# The allowlist may only shrink: lower this number when a site is routed, never raise it.
KNOWN_UNGATED_SITES_CEILING = 18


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
    assert len(guard._KNOWN_UNGATED_SITES) <= KNOWN_UNGATED_SITES_CEILING
    for site in guard._KNOWN_UNGATED_SITES:
        path, _, function = site.partition(":")
        assert (guard.ROOT / path).is_file(), f"{site}: the file is gone, drop the entry"
        assert function.split(".")[-1] in (guard.ROOT / path).read_text(encoding="utf-8-sig"), f"{site}: renamed?"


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


def test_a_read_that_writes_the_live_handle_is_a_finding_and_flips_is_dirty(tmp_path: Path) -> None:
    """The guard can fail, on a REAL read path: ``content_textpage`` sets a rotated live page to 0 and back, so the
    page object reads the same afterwards but ``doc.is_dirty`` has flipped (found 2026-12-19).  When that is fixed
    (the owner decides: it is text-fidelity code), this test flips: drop the pin and the allowlist entry."""
    rotated = _rotated_model(tmp_path)
    try:
        live = rotated.doc
        page_object = live.xref_object(live[0].xref, compressed=False)
        assert live.is_dirty is False
        rotated.ensure_page_index_built(1)
        found = guard.take_findings()
        assert any(site == "model/page_content_text.py:content_textpage" and entry.endswith("ensure_page_index_built") for _m, site, _t, entry in found)
        assert live.xref_object(live[0].xref, compressed=False) == page_object, "the content is restored"
        assert live.is_dirty is True, "the read left the live handle dirty"
    finally:
        rotated.close_all_sessions()


def test_every_allowlisted_site_has_a_reason_that_names_how_it_is_reached() -> None:
    assert all(len(reason) > 30 for reason in guard._KNOWN_UNGATED_SITES.values())
