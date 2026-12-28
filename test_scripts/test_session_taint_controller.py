"""B7 drafts 6b step (iii), design 2.4 (rev 3 B-3), test 3's controller-side taint cases: the merge INTO the current
document taints its session, ``save_ordered_sources_as_new`` (a read of the session) taints nothing, and a tainted
tab moved to another window keeps the taint (``SessionTransferPayload``).  The controller methods run on a stand-in
``self`` (no window): only their own bodies are under test."""

from __future__ import annotations

import sys
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace

import fitz
import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from controller.pdf_controller import PDFController  # noqa: E402
from controller.session_transfer import SessionTransferPayload  # noqa: E402
from model.pdf_model import PDFModel  # noqa: E402

OWNER_ONLY = {"encryption": fitz.PDF_ENCRYPT_AES_256, "owner_pw": "owner-only", "user_pw": ""}


def _pdf(path: Path, text: str, **save_kwargs) -> Path:
    doc = fitz.open()
    doc.new_page().insert_text((72, 72), text, fontsize=12)
    doc.save(path, **save_kwargs)
    doc.close()
    return path


def _model(tmp_path: Path, name: str = "current.pdf") -> PDFModel:
    model = PDFModel()
    model.open_pdf(str(_pdf(tmp_path / name, f"text of {name}")))
    return model


def _controller(model: PDFModel) -> SimpleNamespace:
    def _nothing(*_a, **_k):
        return None

    return SimpleNamespace(
        model=model,
        _choose_merge_encryption=lambda keep_encryption, uses_current=False: (True, False),
        _cancel_search=_nothing,
        _invalidate_active_render_state=_nothing,
        _invalidate_thumbnails=_nothing,
        _rebuild_continuous_scene=_nothing,
        _schedule_stale_index_drain=_nothing,
        _update_undo_redo_tooltips=_nothing,
        _background_file_readers_released=lambda **_k: nullcontext(),
        open_pdf=_nothing,
    )


@pytest.mark.parametrize("encrypted", [True, False])
def test_a_merge_into_the_current_document_taints_only_for_an_encrypted_source(tmp_path, encrypted):
    model = _model(tmp_path)
    try:
        source = _pdf(tmp_path / "source.pdf", "SECRET", **(OWNER_ONLY if encrypted else {}))
        PDFController.merge_ordered_sources_into_current(
            _controller(model), [{"source_kind": "current"}, {"source_kind": "file", "path": str(source)}]
        )
        assert len(model.doc) == 2 and "SECRET" in model.doc[1].get_text()
        assert model.holds_encrypted_content is encrypted
        assert model.file_rung_allowed() is (not encrypted)
    finally:
        model.close()


def test_save_ordered_sources_as_new_taints_nothing(tmp_path):
    model = _model(tmp_path)
    try:
        source = _pdf(tmp_path / "source.pdf", "SECRET", **OWNER_ONLY)
        out = tmp_path / "merged.pdf"
        PDFController.save_ordered_sources_as_new(
            _controller(model), [{"source_kind": "current"}, {"source_kind": "file", "path": str(source)}], str(out)
        )
        with fitz.open(out) as merged:
            assert len(merged) == 2
        assert model.holds_encrypted_content is False
        assert model.file_rung_allowed() is True
    finally:
        model.close()


@pytest.mark.parametrize("tainted", [True, False])
def test_a_tab_moved_to_another_window_keeps_its_taint(tmp_path, tainted):
    sender = _model(tmp_path)
    receiver = PDFModel()
    try:
        if tainted:
            sender.insert_pages_from_file(str(_pdf(tmp_path / "source.pdf", "SECRET", **OWNER_ONLY)), [1], 2)
        assert sender.holds_encrypted_content is tainted
        payload = SessionTransferPayload.from_model(
            sender, sender.get_active_session_id(), current_page=0, scale=1.0, color_profile="default"
        )
        assert payload.holds_encrypted_content is tainted
        receiver.import_session_transfer(payload)
        assert receiver.holds_encrypted_content is tainted
        assert receiver.file_rung_allowed() is (not tainted)
    finally:
        receiver.close()
        sender.close()


def test_an_imported_encrypted_document_is_tainted_even_from_a_payload_without_the_field(tmp_path):
    """A hand-built payload (no field) of an encrypted document: the import is an open of an encrypted file."""
    sender = PDFModel()
    receiver = PDFModel()
    try:
        sender.open_pdf(str(_pdf(tmp_path / "enc.pdf", "SECRET", **OWNER_ONLY)))
        payload = SessionTransferPayload.from_model(
            sender, sender.get_active_session_id(), current_page=0, scale=1.0, color_profile="default"
        )
        bare = SimpleNamespace(**{k: v for k, v in vars(payload).items() if k != "holds_encrypted_content"})
        receiver.import_session_transfer(bare)
        assert receiver.holds_encrypted_content is True
    finally:
        receiver.close()
        sender.close()
