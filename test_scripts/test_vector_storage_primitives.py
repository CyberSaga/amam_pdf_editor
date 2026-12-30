"""B7 drafts 6b step (ii) (plans/b7-drafts-6b-design.md 2.4, 2.5 step 1, 2.8): the storage ladder's primitives.

``doc_bytes.save_private`` (the D15 serializer chokepoint for the FILE rung: a whole-document write to a private
path), ``doc_bytes.is_storage_failure`` (the disk-full / I/O classifier next to ``is_out_of_memory``) and the three
refusal codes the rungs will record (``VECTOR_MEMORY``, ``VECTOR_DISK_FULL``, ``VECTOR_HISTORY_DISK``).  Nothing
calls ``save_private`` from the commit yet (step v).  No window; the sentence tables come from
``controller.object_op_refusals`` (so ``run_suite`` files this under its Qt lane).  New names are reached inside each
test, so a tree without them fails per test, not at collection.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

import fitz
import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from model.object_op_refusal import ObjectOpRefusal  # noqa: E402
from test_scripts import test_vector_stream_exclusivity as vse  # noqa: E402

_LATIN = re.compile(r"[A-Za-z]")
# The text probe P-2 measured (12-09): a failed write whose partial-file removal failed too (design 2.8).  Without
# "code=2: ": the FzErrorSystem constructor adds that prefix to ``str(exc)`` itself, as MuPDF's own raise does.
REMOVE_FAILED = "cannot remove file 'C:/x/hist_1.part': Invalid argument"


def _source(build, storage: str) -> bytes:
    doc = build()
    try:
        return doc.tobytes(garbage=0) if storage == "plain" else vse._objstm_bytes(doc)
    finally:
        doc.close()


def _encrypted_source() -> bytes:
    doc = fitz.open()
    doc.new_page().insert_text((72, 100), "secret page")
    try:
        return doc.tobytes(encryption=fitz.PDF_ENCRYPT_AES_256, owner_pw="o-pass", user_pw="u-pass")
    finally:
        doc.close()


def _owner_only_source() -> bytes:
    """Encrypted with an owner password only: opens with ``needs_pass`` and ``is_encrypted`` both False (B-3)."""
    doc = fitz.open()
    doc.new_page().insert_text((72, 100), "owner only")
    try:
        return doc.tobytes(encryption=fitz.PDF_ENCRYPT_AES_256, owner_pw="o-pass", user_pw="")
    finally:
        doc.close()


# --------------------------------------------------------------------------- save_private


@pytest.mark.parametrize("build", vse.SHARING_BUILDERS, ids=vse.SHARING_IDS)
@pytest.mark.parametrize("storage", ["plain", "objstm"])
def test_save_private_writes_what_document_save_writes(tmp_path, build, storage) -> None:
    """Byte-identical to ``Document.save`` with the same options, and to the RAM rung's in-memory write (both rungs
    hold the same boundary, design 2.5.2).  Two fresh handles from the same bytes: one save may move the layout of
    the handle it reads (objstm), so a second save of that handle is not the reference."""
    from model import doc_bytes

    data = _source(build, storage)
    ours, reference = fitz.open("pdf", data), fitz.open("pdf", data)
    try:
        target = tmp_path / "hist_ours.part"
        doc_bytes.save_private(ours, target)
        expected_path = tmp_path / "reference.pdf"
        reference.save(str(expected_path), garbage=0, no_new_id=1, encryption=fitz.PDF_ENCRYPT_KEEP)
        written = target.read_bytes()
        assert written == expected_path.read_bytes()
        ram = fitz.open("pdf", data)
        try:
            assert written == doc_bytes.serialize_in_memory(ram, garbage=0, no_new_id=1, encryption=fitz.PDF_ENCRYPT_KEEP)
        finally:
            ram.close()
    finally:
        ours.close()
        reference.close()
    with fitz.open(str(target), filetype="pdf") as reopened:  # a ``.part`` name: the type is named (B-9)
        assert reopened.page_count >= 1 and not reopened.is_repaired


def test_save_private_keeps_the_trailer_id(tmp_path) -> None:
    """``no_new_id=1`` by default: the source's trailer ``/ID`` is neither rewritten nor replaced in the file (P5)."""
    from model import doc_bytes

    data = _source(vse.SHARING_BUILDERS[0], "plain")
    doc = fitz.open("pdf", data)
    try:
        before = doc.pdf_trailer()
        doc_bytes.save_private(doc, tmp_path / "a.part")
        assert doc.pdf_trailer() == before
        with fitz.open(str(tmp_path / "a.part"), filetype="pdf") as written:
            assert written.xref_get_key(-1, "ID") == doc.xref_get_key(-1, "ID")
    finally:
        doc.close()


@pytest.mark.parametrize("encryption", [fitz.PDF_ENCRYPT_KEEP, fitz.PDF_ENCRYPT_NONE], ids=["keep", "none"])
@pytest.mark.parametrize("kind", ["user_password", "owner_only"])
def test_save_private_refuses_an_encrypted_source_and_writes_nothing(tmp_path, monkeypatch, encryption, kind) -> None:
    """Owner 11-28 / design 2.4: content of an encrypted source never reaches disk unencrypted, and the FILE rung
    never runs on an encrypted source at all.  The refusal is a ``ValueError`` (never an ``OSError``, which the
    storage classifier would read as a full disk) and nothing is written, the save seam is not even reached."""
    from model import doc_bytes

    data = _encrypted_source() if kind == "user_password" else _owner_only_source()
    doc = fitz.open("pdf", data)
    try:
        if doc.needs_pass:
            assert doc.authenticate("u-pass")
        assert doc_bytes.source_is_encrypted(doc)
        calls: list[object] = []
        monkeypatch.setattr(doc_bytes, "_save_to_path", lambda *a, **k: calls.append(a))
        target = tmp_path / "hist_x.part"
        with pytest.raises(ValueError) as refused:
            doc_bytes.save_private(doc, target, encryption=encryption)
        assert not doc_bytes.is_storage_failure(refused.value)
        assert not doc_bytes.is_out_of_memory(refused.value)
        assert calls == [] and not target.exists() and list(tmp_path.iterdir()) == []
    finally:
        doc.close()


@pytest.mark.parametrize(
    ("exc", "storage", "oom"),
    [
        (fitz.mupdf.FzErrorSystem(REMOVE_FAILED), True, False),
        (fitz.mupdf.FzErrorSystem("cannot fwrite: No space left on device"), True, False),
        (OSError(28, "No space left on device"), True, False),
        (fitz.mupdf.FzErrorSystem("realloc (43046721 bytes) failed"), False, True),
        (MemoryError(), False, True),
    ],
    ids=["remove_masks_fwrite", "fwrite", "oserror", "native_oom", "python_oom"],
)
def test_a_failed_private_write_raises_the_writers_own_error(tmp_path, monkeypatch, exc, storage, oom) -> None:
    """A test double at the save seam (the real full-disk text is owed, P-2): ``save_private`` re-raises the
    writer's exception unchanged (a wrapped or message-only re-raise is the B-1 class: the classifiers would miss
    it), so the caller classifies it: a storage failure is DISK, an allocation failure is MEMORY, never both."""
    from model import doc_bytes

    seen: list[tuple[object, str, dict]] = []

    def failing(doc, path, **options):
        seen.append((doc, str(path), options))
        raise exc

    monkeypatch.setattr(doc_bytes, "_save_to_path", failing)
    doc = fitz.open("pdf", _source(vse.SHARING_BUILDERS[0], "plain"))
    try:
        target = tmp_path / "hist_y.part"
        with pytest.raises(type(exc)) as raised:
            doc_bytes.save_private(doc, target)
        assert raised.value is exc
        assert doc_bytes.is_storage_failure(raised.value) is storage
        assert doc_bytes.is_out_of_memory(raised.value) is oom
        assert seen == [(doc, str(target), {"garbage": 0, "no_new_id": 1, "encryption": fitz.PDF_ENCRYPT_KEEP})]
    finally:
        doc.close()


def test_save_private_on_an_empty_document_is_not_a_storage_failure(tmp_path) -> None:
    from model import doc_bytes

    empty = fitz.open()
    try:
        with pytest.raises(Exception) as raised:
            doc_bytes.save_private(empty, tmp_path / "z.part")
        assert not doc_bytes.is_storage_failure(raised.value)
    finally:
        empty.close()


# --------------------------------------------------------------------------- is_storage_failure


@pytest.mark.parametrize(
    ("exc", "expected"),
    [
        # design 2.8: OSError, or MuPDF's FzErrorSystem naming a file operation (probe P-2, mupdfcpp64.dll strings)
        (OSError(28, "No space left on device"), True),
        (OSError(12, "Cannot allocate memory"), False),  # ENOMEM is a memory failure, never the disk sentence
        (PermissionError(13, "Access is denied"), True),
        (fitz.mupdf.FzErrorSystem(REMOVE_FAILED), True),
        (fitz.mupdf.FzErrorSystem("cannot fwrite: No space left on device"), True),
        (fitz.mupdf.FzErrorSystem("cannot fclose: Invalid argument"), True),
        (fitz.mupdf.FzErrorSystem("cannot ftell: Invalid argument"), True),
        (fitz.mupdf.FzErrorSystem("cannot fseek: Invalid argument"), True),
        # MuPDF's INPUT side (its output file says "cannot fseek"): the document being read, not our disk (D46 d)
        (fitz.mupdf.FzErrorSystem("cannot seek: Invalid argument"), False),
        (fitz.mupdf.FzErrorSystem("cannot open file 'C:/x/hist_1.part': Permission denied"), True),
        # not a file operation, or not MuPDF's system error
        (fitz.mupdf.FzErrorSystem("realloc (43046721 bytes) failed"), False),
        (fitz.mupdf.FzErrorSystem("hash table resize failed; out of memory"), False),
        (fitz.mupdf.FzErrorSystem("cannot write to file: no space left on device"), False),
        (fitz.mupdf.FzErrorGeneric("cannot fwrite: No space left on device"), False),
        (fitz.mupdf.FzErrorFormat("cannot open file 'x.pdf'"), False),
        (RuntimeError("cannot fwrite: No space left on device"), False),
        (MemoryError(), False),
        (ValueError("document closed or encrypted"), False),
    ],
)
def test_is_storage_failure_knows_mupdfs_file_operation_errors(exc, expected) -> None:
    from model.doc_bytes import is_storage_failure

    assert is_storage_failure(exc) is expected


def test_a_storage_failure_is_never_an_allocation_failure_and_back() -> None:
    from model.doc_bytes import is_out_of_memory, is_storage_failure

    storage = [OSError(28, "No space"), fitz.mupdf.FzErrorSystem(REMOVE_FAILED),
               fitz.mupdf.FzErrorSystem("cannot fwrite: x")]
    allocation = [MemoryError(), fitz.mupdf.FzErrorSystem("realloc (5 bytes) failed"),
                  fitz.mupdf.FzErrorGeneric("Director error: <class 'MemoryError'>: ")]
    assert all(is_storage_failure(e) and not is_out_of_memory(e) for e in storage)
    assert all(is_out_of_memory(e) and not is_storage_failure(e) for e in allocation)


# --------------------------------------------------------------------------- refusal codes (draft sentences, U-6b-1)


def test_the_three_storage_refusal_codes_exist_with_plain_sentences() -> None:
    from controller.object_op_refusals import REASON_SENTENCES

    for name, value in (
        ("VECTOR_MEMORY", "vector_memory"),
        ("VECTOR_DISK_FULL", "vector_disk_full"),
        ("VECTOR_HISTORY_DISK", "vector_history_disk"),
    ):
        code = ObjectOpRefusal[name]
        assert code.value == value
        sentence = REASON_SENTENCES[code]
        assert sentence.strip() and not _LATIN.search(sentence), sentence
        assert sentence != REASON_SENTENCES[ObjectOpRefusal.OPERATION_FAILED]
    assert REASON_SENTENCES[ObjectOpRefusal.VECTOR_MEMORY] != REASON_SENTENCES[ObjectOpRefusal.VECTOR_DISK_FULL]


def test_the_history_disk_refusal_takes_the_redo_wording_swap() -> None:
    from controller.object_op_refusals import REASON_SENTENCES, history_refusal_sentence

    undo = history_refusal_sentence(ObjectOpRefusal.VECTOR_HISTORY_DISK, "undo")
    redo = history_refusal_sentence(ObjectOpRefusal.VECTOR_HISTORY_DISK, "redo")
    assert undo == REASON_SENTENCES[ObjectOpRefusal.VECTOR_HISTORY_DISK]
    assert "復原" in undo and "重做" not in undo
    assert "重做" in redo and "復原" not in redo
    # the memory sentence names no direction, so it has nothing to swap
    memory = ObjectOpRefusal.VECTOR_HISTORY_MEMORY
    assert history_refusal_sentence(memory, "redo") == history_refusal_sentence(memory, "undo")


def test_only_the_memory_and_disk_delete_refusals_keep_the_selection() -> None:
    """Design 2.4 (B-4) / 2.8: a delete refused for memory or disk keeps the selection (retry = press Del again);
    every other refusal raised inside the draft still clears it, as before."""
    from model.vector_paths.commit import KEEPS_SELECTION

    assert KEEPS_SELECTION == frozenset({ObjectOpRefusal.VECTOR_MEMORY, ObjectOpRefusal.VECTOR_DISK_FULL})


def _wrapped_open_failure(cause: BaseException) -> BaseException:
    """What ``fitz.open`` raises on a native allocation failure: ``FileDataError`` with the real cause on __context__."""
    try:
        try:
            raise cause
        except Exception:
            raise fitz.FileDataError("Failed to open stream")
    except fitz.FileDataError as wrapped:
        return wrapped


def test_an_allocation_failure_wrapped_by_the_open_is_still_an_allocation_failure() -> None:
    """6b acceptance D-A (D59): ``fitz.open`` re-raises a native calloc failure as ``FileDataError`` and the real cause
    sits only on ``__context__``; the classifier must see it, or a stored step reads as 'unreadable' and skips the restart."""
    from model.doc_bytes import is_out_of_memory, is_storage_failure

    oom = _wrapped_open_failure(fitz.mupdf.FzErrorSystem("code=2: calloc (334093 x 40 bytes) failed"))
    assert is_out_of_memory(oom) and not is_storage_failure(oom)
    plain = _wrapped_open_failure(fitz.mupdf.FzErrorFormat("syntax error: unexpected token"))
    assert not is_out_of_memory(plain)
    assert not is_out_of_memory(fitz.FileDataError("Failed to open stream"))  # no cause: a real bad file


def test_a_disk_error_raised_while_an_allocation_failure_is_handled_stays_a_storage_failure() -> None:
    """The chain walk looks through ``fitz.open``'s wrapper only: a restart's ENOSPC whose __context__ is the RAM
    rung's allocation failure is the disk's, not memory's."""
    from model.doc_bytes import is_out_of_memory, is_storage_failure

    try:
        try:
            raise fitz.mupdf.FzErrorSystem("code=2: realloc (5 bytes) failed")
        except Exception:
            raise OSError(28, "No space left on device")
    except OSError as disk:
        assert is_storage_failure(disk) and not is_out_of_memory(disk)
