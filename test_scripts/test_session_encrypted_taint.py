"""B7 drafts 6b step (iii): the session taint ``holds_encrypted_content`` and the FILE-rung permission (design 2.4,
rev 3 B-3; test 3's taint cases).  Model only; the controller's merge and the tab transfer are in
test_session_taint_controller.py.  The plaintext-canary listing of the temp dir is a step (v) test (nothing spills
yet)."""

from __future__ import annotations

import sys
from pathlib import Path

import fitz
import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from model.pdf_model import PDFModel  # noqa: E402

OWNER_ONLY = {"encryption": fitz.PDF_ENCRYPT_AES_256, "owner_pw": "owner-only", "user_pw": ""}
USER_PW = {"encryption": fitz.PDF_ENCRYPT_AES_256, "owner_pw": "owner", "user_pw": "user"}


def _pdf(path: Path, text: str, **save_kwargs) -> Path:
    doc = fitz.open()
    doc.new_page().insert_text((72, 72), text, fontsize=12)
    doc.save(path, **save_kwargs)
    doc.close()
    return path


def _model(tmp_path: Path, name: str = "plain.pdf", **save_kwargs) -> PDFModel:
    path = _pdf(tmp_path / name, f"text of {name}", **save_kwargs)
    model = PDFModel()
    password = save_kwargs.get("user_pw") or None
    model.open_pdf(str(path), password=password)
    return model


def test_a_plain_session_is_not_tainted_and_may_use_the_file_rung(tmp_path):
    model = _model(tmp_path)
    try:
        assert model.holds_encrypted_content is False
        assert model.file_rung_allowed() is True
        assert model.file_rung_allowed(model.get_active_session_id()) is True
    finally:
        model.close()


@pytest.mark.parametrize("kind", ["owner_only", "user_password"])
def test_opening_an_encrypted_file_taints_the_session(tmp_path, kind):
    model = _model(tmp_path, "enc.pdf", **(OWNER_ONLY if kind == "owner_only" else USER_PW))
    try:
        assert model.holds_encrypted_content is True
        assert model.file_rung_allowed() is False
    finally:
        model.close()


def test_inserting_pages_from_an_owner_password_only_source_taints_and_is_never_cleared(tmp_path):
    model = _model(tmp_path)
    try:
        before = model._capture_doc_snapshot()
        source = _pdf(tmp_path / "owner_only.pdf", "SECRET", **OWNER_ONLY)
        with fitz.open(source) as probe:  # B-3's premise: no password flag says it, the trailer's string does
            assert not probe.needs_pass and not probe.is_encrypted and probe.metadata.get("encryption")
        assert model.insert_pages_from_file(str(source), [1], 2) == [2]
        assert model.holds_encrypted_content is True
        assert model.file_rung_allowed() is False
        model._restore_doc_from_snapshot(before)  # the grafted pages are gone again (an undo)...
        assert len(model.doc) == 1
        assert model.holds_encrypted_content is True  # ...the taint is not: the session's lifetime
    finally:
        model.close()


@pytest.mark.parametrize("tainted", [True, False])
def test_snapshots_of_a_plain_document_holding_grafted_encrypted_pages_never_reach_the_temp_dir(
    tmp_path, monkeypatch, tainted
):
    """D47 (3): the document's own file is plain, so its KEEP snapshot is plaintext, grafted secret included."""
    from model import doc_bytes

    model = _model(tmp_path)
    try:
        source = _pdf(tmp_path / "source.pdf", "SECRET", **(OWNER_ONLY if tainted else {}))
        assert model.insert_pages_from_file(str(source), [1], 2) == [2]
        assert model.holds_encrypted_content is tainted
        written: list[object] = []
        real = doc_bytes.serialize_via_file
        monkeypatch.setattr(doc_bytes, "serialize_via_file", lambda *a, **k: written.append(a[1]) or real(*a, **k))
        for data in (model._capture_doc_snapshot(), model.capture_session_transfer_bytes()):
            with fitz.open("pdf", bytes(data)) as copy:
                assert "SECRET" in copy[1].get_text()
        assert len(written) == (0 if tainted else 2)  # a plain session keeps the native file sink (H10-2)
    finally:
        model.close()


def test_an_encrypted_session_keeps_the_file_sink_for_its_encrypted_snapshots(tmp_path, monkeypatch):
    """Its KEEP bytes are ciphertext: nothing to protect, so no second in-memory copy of a large document."""
    from model import doc_bytes

    model = _model(tmp_path, "enc.pdf", **USER_PW)
    try:
        written: list[object] = []
        real = doc_bytes.serialize_via_file
        monkeypatch.setattr(doc_bytes, "serialize_via_file", lambda *a, **k: written.append(a[1]) or real(*a, **k))
        assert model.holds_encrypted_content is True
        data = bytes(model._capture_doc_snapshot())
        with fitz.open("pdf", data) as copy:
            assert copy.needs_pass
        assert len(written) == 1
    finally:
        model.close()


def test_inserting_pages_from_a_plain_source_taints_nothing(tmp_path):
    model = _model(tmp_path)
    try:
        source = _pdf(tmp_path / "other.pdf", "other")
        assert model.insert_pages_from_file(str(source), [1], 2) == [2]
        assert model.holds_encrypted_content is False
    finally:
        model.close()


def test_the_taint_belongs_to_the_session_that_grafted(tmp_path):
    model = _model(tmp_path, "a.pdf")
    try:
        tab_a = model.get_active_session_id()
        source = _pdf(tmp_path / "owner_only.pdf", "SECRET", **OWNER_ONLY)
        model.insert_pages_from_file(str(source), [1], 1)
        model.open_pdf(str(_pdf(tmp_path / "b.pdf", "b")), append=True)
        tab_b = model.get_active_session_id()
        assert model.holds_encrypted_content is False
        assert model.file_rung_allowed(tab_a) is False
        assert model.file_rung_allowed(tab_b) is True
    finally:
        model.close()


def test_compose_reports_an_encrypted_source_and_taints_nothing(tmp_path):
    """compose_merged_document_with_origins also serves the read-only save_ordered_sources_as_new: it reports,
    the mutating caller taints."""
    model = _model(tmp_path)
    try:
        source = _pdf(tmp_path / "owner_only.pdf", "SECRET", **OWNER_ONLY)
        plain = _pdf(tmp_path / "plain_source.pdf", "plain")
        reports: list[bool] = []
        merged, _origins = model.compose_merged_document_with_origins(
            [{"source_kind": "current"}, {"source_kind": "file", "path": str(plain)}],
            on_encrypted_source=lambda: reports.append(True),
        )
        merged.close()
        assert reports == []
        merged, _origins = model.compose_merged_document_with_origins(
            [{"source_kind": "current"}, {"source_kind": "file", "path": str(source)}],
            on_encrypted_source=lambda: reports.append(True),
        )
        merged.close()
        assert reports == [True]
        assert model.holds_encrypted_content is False
        merged = model.compose_merged_document([{"source_kind": "file", "path": str(source)}])  # no callback: fine
        merged.close()
        assert model.holds_encrypted_content is False
    finally:
        model.close()


def test_an_encrypted_source_document_refuses_the_file_rung_even_untainted(tmp_path):
    model = _model(tmp_path, "enc.pdf", **OWNER_ONLY)
    try:
        session = model._sessions_by_id[model.get_active_session_id()]
        session.holds_encrypted_content = False  # only to show the source check stands on its own
        assert model.file_rung_allowed() is False
    finally:
        model.close()


def test_a_fallback_temp_dir_refuses_the_file_rung(tmp_path, monkeypatch):
    import tempfile

    monkeypatch.chdir(tmp_path)  # the fallback is cwd/pdf_temp: never the worktree
    real = tempfile.TemporaryDirectory

    def first_fails(*args, **kwargs):
        if "dir" not in kwargs:
            raise PermissionError("no system temp dir")
        return real(*args, **kwargs)

    monkeypatch.setattr(tempfile, "TemporaryDirectory", first_fails)
    model = PDFModel()
    monkeypatch.setattr(tempfile, "TemporaryDirectory", real)
    try:
        assert Path(model.temp_dir.name).parent == tmp_path / "pdf_temp"
        model.open_pdf(str(_pdf(tmp_path / "plain.pdf", "plain")))
        assert model.holds_encrypted_content is False
        assert model.file_rung_allowed() is False
    finally:
        model.close()


def test_no_document_or_a_closed_model_refuses_the_file_rung(tmp_path):
    model = PDFModel()
    try:
        assert model.file_rung_allowed() is False  # no session, no document
        assert model.file_rung_allowed("no-such-session") is False
    finally:
        model.close()
    model = _model(tmp_path)
    model.close()
    assert model.file_rung_allowed() is False  # temp dir gone
