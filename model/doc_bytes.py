"""Whole-document serialization through MuPDF's native output (H10-2 Part B).

PyMuPDF's ``tobytes()`` and ``save(io.BytesIO)`` route every ``fz_write`` through
a Python file object (``JM_new_output_fileptr``), and MuPDF's classic xref writer
makes about one write per table row.  A document whose xref declares 4M slots took
18.6 s per snapshot that way; the same 80,001,834 bytes written to a file took
0.35 s (0.056 s vs 0.18 s on an ordinary 47 MB file).  The bytes are identical.

``serialize_doc`` is the one place a snapshot is made:

* by default it writes a temp file in ``scratch_dir`` (MuPDF's native file
  output), reads it back and removes it at once; when that file cannot be
  written (the directory vanished, the volume is full) the same bytes come from
  the in-memory sink instead, so no edit ever depends on a writable disk
  (``tobytes`` never did; F12-H102-2);
* a DECRYPTED copy of an encrypted document never touches disk: when the output
  would be plaintext of a file that is encrypted on disk (``encryption`` other
  than KEEP on a document whose trailer carries ``/Encrypt``), or when the caller
  says so (``in_memory=True``: a copy that was already decrypted, a
  secure-latched session), MuPDF writes into an in-memory ``fz_buffer`` instead.

Both sinks produce the bytes ``tobytes`` would (pinned by ``test_doc_bytes.py``).
The in-memory sink mirrors ``Document.save``'s private prelude, so it relies on
PyMuPDF internals bounded by the ``>=1.27,<1.28`` pin; if any is missing it falls
back to ``tobytes`` (slow, still in memory).

The save prelude itself is replaced here, once, at import
(:func:`install_page_mode_preserving_prelude`): PyMuPDF's ``JM_embedded_clean``
puts ``/PageMode /UseAttachments`` on the Catalog of every document that carries
attachments, on every ``save`` / ``saveIncr`` / ``tobytes`` / ``write``, which
overwrote an author's ``/UseOutlines`` and changed the live Catalog inside a text
commit's ``prepare()``.  :func:`embedded_clean_keeping_page_mode` is that prelude
without the ``/PageMode`` write, so every save path, both sinks here and ``tobytes``
alike, keeps the key as it was (or absent) and the sinks stay byte-identical to
``tobytes``.  ``Document.save`` itself is wrapped the same way
(:func:`install_spaced_empty_names`): a document that holds an empty PDF name is
written with the options that keep it.

No Qt.
"""

from __future__ import annotations

import errno
import functools
import hashlib
import inspect
import logging
import os
import re
import tempfile
import threading
import types
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path

import fitz

from utils.pdf_object_source import (
    MuPdfObjectError,
    empty_name_was_written,
    printed_objects,
    text_holds_empty_name,
    written_bytes_hold_empty_name,
    xref_object_exact,
)

logger = logging.getLogger(__name__)

# MuPDF's allocator messages ("malloc (N bytes) failed", "calloc (N x M bytes) failed", "realloc (N bytes) failed")
# and its libraries' exhaustion in words ("zlib error: out of memory" / "insufficient memory", "hash table resize
# failed; out of memory"; strings in mupdfcpp64.dll 1.27.1, 6a Carbon slice review 1)
_NATIVE_OOM = re.compile(r"\b(?:malloc|calloc|realloc) \([^)]*bytes\) failed|\bout of memory\b|\binsufficient memory\b")


def is_out_of_memory(exc: BaseException) -> bool:
    """:func:`_is_out_of_memory_one` on ``exc``, looking through ``fitz.open``'s own wrapper only.

    ``fitz.open`` re-raises a native allocation failure as ``FileDataError('Failed to open stream')`` and the real
    ``FzErrorSystem`` sits only on ``__context__`` (6b acceptance D-A, D59, reproduced under a real memory cap); a
    top-level check read it as unreadable data and skipped the restart on FILE.  Only that wrapper is looked through:
    any other exception that merely happened WHILE an allocation failure was handled (a disk error on the restart) is
    its own failure, so the walk stops at the first link that is not a ``FileDataError``.
    """
    cur: BaseException | None = exc
    for _ in range(4):
        if cur is None:
            return False
        if _is_out_of_memory_one(cur):
            return True
        if not isinstance(cur, fitz.FileDataError):
            return False
        cur = cur.__cause__ or cur.__context__
    return False


def _is_out_of_memory_one(exc: BaseException) -> bool:
    """True for a Python ``MemoryError`` AND for MuPDF's own allocation failure.

    Probe P-1 (B7 drafts 6b, 12-09, PyMuPDF 1.27.1, Windows job-object memory cap): a native allocation failure in
    ``fitz.open``'s reads, a stream decode or the native serializer raises ``FzErrorSystem`` ("code=2: realloc
    (N bytes) failed"), never ``MemoryError``; through a Python output callback it is ``FzErrorGeneric`` carrying
    "<class 'MemoryError'>".  ``FzErrorSystem`` also covers I/O errors, so the message decides.
    """
    if isinstance(exc, MemoryError):
        return True
    if isinstance(exc, OSError) and exc.errno == errno.ENOMEM:  # the C library's own allocation failure (5v review 2)
        return True
    base = getattr(getattr(fitz, "mupdf", None), "FzErrorBase", None)
    # MuPdfObjectError: MuPDF's error re-raised message-only by xref_object_exact (LS-3; 6b Carbon design review B-1)
    if not isinstance(exc, MuPdfObjectError) and (base is None or not isinstance(exc, base)):
        return False
    text = str(exc)
    return bool(_NATIVE_OOM.search(text)) or "<class 'MemoryError'>" in text


# MuPDF's file-operation failures (fz_write / fz_close_output / fz_tell / fz_seek / remove / open on its native file
# output; strings in mupdfcpp64.dll 1.27.1).  A failed write removes the partial file, and a failing remove REPLACES
# the original "cannot fwrite: ..." text (probe P-2, B7 drafts 6b design 2.8), so the remove counts too.
# "cannot seek" / "cannot tell in file" / "read error" are MuPDF's INPUT stream (the lazily read document), not our disk.
_NATIVE_FILE_OP = re.compile(r"\bcannot (?:fwrite|fclose|ftell|fseek|remove file|open file)\b")


def describe_error(exc: BaseException | None) -> str:
    """``Type: message`` for a log line: ``str(MemoryError())`` is empty (B7 drafts D59)."""
    return "no cause recorded" if exc is None else f"{type(exc).__name__}: {exc}".removesuffix(": ")


def is_storage_failure(exc: BaseException) -> bool:
    """True for a failed write to disk: ``OSError``, or MuPDF's ``FzErrorSystem`` naming a file operation.

    Only meaningful around a write to the caller's OWN private path (:func:`save_private`, the FILE rung's tail
    patch and copy; B7 drafts 6b design 2.8), never around parsing, where "cannot open file" is the input's.  The
    real full-disk text needs a size-limited volume and is not measured (P-2 owed); the class and the masking
    remove message are.  Never true for an allocation failure (:func:`is_out_of_memory`).
    """
    if isinstance(exc, OSError):
        return exc.errno != errno.ENOMEM  # a memory failure is :func:`is_out_of_memory`'s, never the disk sentence
    system = getattr(getattr(fitz, "mupdf", None), "FzErrorSystem", None)
    if system is None or not isinstance(exc, system):
        return False
    return bool(_NATIVE_FILE_OP.search(str(exc)))


# A whole-document ``encryption=KEEP`` snapshot of a live document.  The model owns
# the real one (``PDFModel.serialize_document_bytes``: its private temp dir, and
# memory only once the session is secure-latched); a text-commit engine or preview
# session without a model behind it falls back to :func:`keep_snapshot_in_memory`.
SnapshotSerializer = Callable[[fitz.Document], bytes]

# The bare global name ``Document.save`` calls its prelude by (pinned by
# ``test_catalog_page_mode.py``, which also reads ``save``'s source for the call).
_SAVE_PRELUDE = "JM_embedded_clean"

# PyMuPDF's own prelude as it was before :func:`install_page_mode_preserving_prelude`
# replaced it (``None`` when the name is missing).  Kept only so a test can check
# :func:`embedded_clean_keeping_page_mode` against it.
STOCK_SAVE_PRELUDE: Callable[[object], None] | None = None


def embedded_clean_keeping_page_mode(pdf: object) -> None:
    """PyMuPDF's save prelude ``JM_embedded_clean`` minus its ``/PageMode`` write.

    The original (1.27) drops an empty ``/Collection`` from the Catalog and then,
    when ``/Names/EmbeddedFiles/Names`` exists, puts ``/PageMode /UseAttachments``
    without looking at the existing value.  This keeps the first step and never
    touches ``/PageMode``: a present key keeps its value, an absent one stays
    absent.  Writing the old value back after the original instead would still
    mark the Catalog changed, and an incremental save would append it (the Grok
    runner's structure phase diffs exactly that).  ``pdf`` is the
    ``mupdf.PdfDocument`` ``Document.save`` passes.
    """
    mupdf = fitz.mupdf
    root = mupdf.pdf_dict_get(mupdf.pdf_trailer(pdf), mupdf.PDF_ENUM_NAME_Root)
    if not root.m_internal:
        return
    collection = mupdf.pdf_dict_get(root, mupdf.PDF_ENUM_NAME_Collection)
    if collection.m_internal and mupdf.pdf_dict_len(collection) == 0:
        mupdf.pdf_dict_del(root, mupdf.PDF_ENUM_NAME_Collection)


def install_page_mode_preserving_prelude() -> bool:
    """Make every PyMuPDF save in this process run :func:`embedded_clean_keeping_page_mode`.

    ``Document.save`` (and so ``saveIncr``, ``ez_save``, ``write``, ``tobytes``)
    resolves the prelude as a module global at call time, so replacing it in
    ``save``'s own namespace covers every save path, with or without this module's
    sinks in between.  Idempotent; ``False`` (logged) when the name is gone, i.e. a
    PyMuPDF outside the pin changed the save path.

    The install is an import-time side effect, so it only reaches processes that
    import this module (any ``model`` import does): a process that saves while
    importing only ``fitz`` (a script, the print helper subprocess) keeps the stock
    prelude and its ``/PageMode /UseAttachments`` write.
    """
    global STOCK_SAVE_PRELUDE
    namespace = fitz.Document.save.__globals__
    current = namespace.get(_SAVE_PRELUDE)
    if current is None:
        logger.warning("PyMuPDF save prelude %s not found; /PageMode is not protected", _SAVE_PRELUDE)
        return False
    if current is not embedded_clean_keeping_page_mode:
        STOCK_SAVE_PRELUDE = current
    namespace[_SAVE_PRELUDE] = embedded_clean_keeping_page_mode
    setattr(fitz, _SAVE_PRELUDE, embedded_clean_keeping_page_mode)
    return True


install_page_mode_preserving_prelude()


# An empty name (``/`` alone) followed by a number, a reference or a keyword.  MuPDF's tight writer glues the two:
# ``/XObject << / 7 0 R >>`` becomes ``/XObject<</7 0 R>>``, which reads back as a name ``7`` with no object, so an
# image or font is lost on a save without a single edit (U1 F-C; 3 of 4,419 corpus files).
_NAME_SCAN = "_pdf_editor_empty_name_scan"  # per handle: (slots looked at, an empty name was found)
# A bigger table is not searched for a plain write (about 2 us per object, on every new handle): it is written spaced
# without looking, see ``_spaced_options``.
MAX_NAME_SCAN_SLOTS = 200_000


def holds_empty_name(
    doc: fitz.Document, *, however_large: bool = False, between: Callable[[], None] | None = None,
) -> bool | None:
    """Whether an object of ``doc`` holds an empty name the tight writer would glue to the next token.

    ``None``: more than ``MAX_NAME_SCAN_SLOTS`` slots are still to be searched and were not (``however_large`` searches
    them anyway; ``between`` runs every few hundred objects, for a caller that lets the window repaint).
    The answer is kept on the handle.  A later call reads only the slots added since (a graft always adds objects); object
    text put back into an older slot is checked as it is written (``note_written_text``, called by the restore functions
    and ``xref_set_key_exact``), and a write that renumbers starts the search again.  A found name stays found.
    """
    if empty_name_was_written(doc):
        return True
    length = doc.xref_length()
    done, found = getattr(doc, _NAME_SCAN, (1, False))
    if done > length:  # the table was rebuilt or renumbered
        done = 1
    if not found and done < length:
        if length - done > MAX_NAME_SCAN_SLOTS and not however_large:
            return None
        repaired = doc.is_repaired
        found = _search_objects(doc, done, between)
        if not found and doc.is_repaired != repaired:  # MuPDF rebuilt the table on the way: these are other slots now
            length = doc.xref_length()
            found = _search_objects(doc, 1, between)
    setattr(doc, _NAME_SCAN, (length, found))
    return found or empty_name_was_written(doc)  # ``between`` may have let a write in


def _search_objects(doc: fitz.Document, start: int, between: Callable[[], None] | None) -> bool:
    for text in printed_objects(doc, start):
        if text_holds_empty_name(text):
            return True
        if between is not None:
            between()
    return False


def carry_name_search(source: fitz.Document, copy: fitz.Document) -> None:
    """``copy`` was opened from a whole write of ``source``: what is known about ``source`` holds for it too, so a large
    table is searched once and not once per copy.  Call it before anything else is written to either."""
    if source.is_closed or source.is_encrypted or not source.is_pdf:
        return
    found = holds_empty_name(source)
    if found is not None:
        setattr(copy, _NAME_SCAN, (copy.xref_length(), found))


def pack_written_copy(
    doc: fitz.Document, write: Callable[[], None], written: str | Path, reopen: Callable[[], fitz.Document]
) -> fitz.Document:
    """Run ``write`` (a whole write of ``doc`` to the file ``written``) and return ``reopen()``, the copy that will be
    packed into object streams.  Packing must know whether there is an empty name (``_spaced_options``).  The copy is
    not searched object by object for it when ``doc`` was searched, or else when the written bytes can be: a table too
    large to search is written spaced.  An encrypted file hides its strings from that, so its copy is searched."""
    searchable = not (doc.is_closed or doc.is_encrypted) and doc.is_pdf
    found = holds_empty_name(doc) if searchable else True  # before the write: it may renumber ``doc``
    write()
    copy = reopen()
    try:
        if found is None and not source_is_encrypted(copy):
            found = written_bytes_hold_empty_name(Path(written).read_bytes())
        if found is False:
            setattr(copy, _NAME_SCAN, (copy.xref_length(), False))
    except BaseException:
        copy.close()
        raise
    return copy


def _spaced_options(doc: fitz.Document, *, pretty: int = 0, packs: bool = False) -> dict[str, int]:
    """The ``Document.save`` options that keep an empty name of ``doc``: ``{}`` when the caller's own do.

    Only the pretty writer puts a space after the name; objects inside object streams are always written tight, and
    the ``clean`` pass drops the resource (``packs``: the caller asked for either).  So a caller that writes spaced and
    does not pack needs no search.  A table too large to search is written spaced; one that will be packed is searched
    whatever its size, because spacing does not help there and dropping the object streams can double a large file.
    """
    if doc.is_closed or doc.is_encrypted or not doc.is_pdf:
        return {}  # the save itself raises
    if pretty and not packs:
        return {}
    found = holds_empty_name(doc, however_large=packs)
    if found is None:
        return {"pretty": 1}
    return {"pretty": 1, "use_objstms": 0, "clean": 0} if found else {}


def _after_write(doc: fitz.Document, garbage: int) -> None:
    """``garbage`` 2 and above renumbers the handle that is written, so the slots searched before are other slots."""
    if garbage >= 2 and not doc.is_closed:
        setattr(doc, _NAME_SCAN, (1, getattr(doc, _NAME_SCAN, (1, False))[1]))


def install_spaced_empty_names() -> bool:
    """Make every PyMuPDF save in this process apply :func:`_spaced_options`.

    ``saveIncr``, ``ez_save``, ``write`` and ``tobytes`` all end in ``Document.save``, so wrapping it covers them;
    :func:`serialize_in_memory` asks for itself.  The wrapper is built on ``save``'s own global namespace, because
    :func:`install_page_mode_preserving_prelude` and its test read the prelude from ``Document.save.__globals__``.
    Idempotent.  Like the prelude it only reaches a process that imports this module.
    """
    stock = fitz.Document.save
    if getattr(stock, _NAME_SCAN, False):
        return True
    signature = inspect.signature(stock)
    if not {"garbage", "pretty", "use_objstms", "clean"} <= set(signature.parameters):
        logger.warning("PyMuPDF's save changed its options; an empty PDF name is not protected")
        return False
    spaced_options, after_write = _spaced_options, _after_write

    # Only closure variables below: the globals of the installed function are PyMuPDF's, not this module's.
    def save(self, *args, **kwargs):  # type: ignore[no-untyped-def]
        bound = signature.bind(self, *args, **kwargs)
        asked = bound.arguments
        packs = bool(asked.get("use_objstms") or asked.get("clean"))
        asked.update(spaced_options(self, pretty=asked.get("pretty", 0), packs=packs))
        try:
            return stock(*bound.args, **bound.kwargs)
        finally:
            after_write(self, asked.get("garbage", 0))

    wrapper = types.FunctionType(save.__code__, stock.__globals__, "save", None, save.__closure__)
    functools.update_wrapper(wrapper, stock)
    setattr(wrapper, _NAME_SCAN, True)
    fitz.Document.save = wrapper
    return True


install_spaced_empty_names()


def source_is_encrypted(doc: fitz.Document) -> bool:
    """``True`` when ``doc``'s file is encrypted on disk (any scheme, owner-only too).

    Reads the trailer's encryption string from ``metadata``: it stays set after
    ``authenticate()`` and never touches the crypt state (``needs_pass`` on an
    authenticated handle would clobber its key, R9 M9-1).
    """
    try:
        return bool((doc.metadata or {}).get("encryption"))
    except (RuntimeError, ValueError, AttributeError):
        return True  # unknown: treat as encrypted, i.e. keep plaintext in memory


class EncryptedRewriteError(RuntimeError):
    """A whole write of this encrypted document would damage it, so it was refused before anything was written
    (OA-20261225-01 = A).  The message is plain zh-TW and can be shown as it is."""


ENCRYPTED_REWRITE_MESSAGE = (
    "這個加密檔的加密設定比較特殊，整份重寫會讓部分內容損壞，因此已取消，沒有寫出任何檔案。"
    "檔案仍可檢視；小幅修改（例如新增註解）可以用「儲存」存回原檔。"
    "如果編輯過程必須整份重寫檔案（例如刪除頁面、改寫文字或復原），就無法儲存。"
)
ENCRYPTED_VIEW_ONLY_MESSAGE = (
    "這個加密檔的加密設定比較特殊，寫入任何修改都會讓頁面內容損壞，因此只能檢視，"
    "無法編輯、搜尋、辨識文字、儲存、另存或列印。檔案沒有變更。"
)
UNSAVABLE_EDIT_MESSAGE = (
    "注意：目前的修改無法儲存，也無法另存。\n這個加密檔的加密設定比較特殊，這次的編輯需要整份重寫檔案，"
    "而重寫會讓部分內容損壞。原檔沒有變更；要繼續使用，請不儲存並關閉檔案後重新開啟。"
)


def encrypted_rewrite_loss(doc: fitz.Document) -> str | None:
    """What MuPDF's whole write with ``encryption=KEEP`` damages in ``doc``: ``"content"``, ``"metadata"`` (only a
    metadata stream, nothing a page shows) or ``None``.  Reads only.

    An append encrypts the streams it writes with the same wrong method, so a ``"content"`` file takes no write at all
    (``PDFModel._before_write``); on a ``"metadata"`` file an append is right.

    Two faults of the writer (1.27.1; every encrypted file of the corpus compared stream by stream, 2026-12-27):

    * it encrypts streams with the method for STRINGS (``/StrF``), a reader decrypts them with ``/StmF``;
    * it encrypts a stream with a ``/Crypt`` filter of its own, which a reader takes as it is.

    A stream with no bytes gets a wrong ``/Length`` too; it holds nothing to lose and is not reported."""
    if not isinstance(doc, fitz.Document) or doc.is_closed or not doc.is_pdf or not source_is_encrypted(doc):
        return None

    def method(role: str) -> str:
        kind, name = doc.xref_get_key(-1, f"Encrypt/{role}")
        if kind != "name" or name == "/Identity":
            return "/None"
        return doc.xref_get_key(-1, f"Encrypt/CF{name}/CFM")[1]

    if method("StmF") != method("StrF"):
        return "content"
    loss = None
    for xref in range(1, doc.xref_length()):
        try:
            if not doc.xref_is_stream(xref) or "/Crypt" not in _filters(doc, xref):
                continue
            if doc.xref_get_key(xref, "Type")[1] != "/Metadata":
                return "content"
            loss = "metadata"
        except (RuntimeError, ValueError, fitz.mupdf.FzErrorBase) as exc:
            # an unreadable object is none a write could damage further
            logger.warning("encrypted document: the filter of object %d cannot be read: %s", xref, exc)
    return loss


def _filters(doc: fitz.Document, xref: int) -> list[str]:
    kind, value = doc.xref_get_key(xref, "Filter")
    if kind == "xref":
        value = xref_object_exact(doc, int(value.split()[0]))
    return re.findall(r"/[^\s/\[\]]+", value)


def refuse_lossy_rewrite(doc: fitz.Document) -> None:
    """Raise :class:`EncryptedRewriteError` when a file or a hand-off made by a whole write of ``doc`` would be damaged
    in any way.  Snapshots that never leave the program refuse damaged page content only (:func:`serialize_doc`)."""
    refuse_loss(encrypted_rewrite_loss(doc))


def refuse_loss(loss: str | None) -> None:
    if loss is not None:
        raise EncryptedRewriteError(ENCRYPTED_VIEW_ONLY_MESSAGE if loss == "content" else ENCRYPTED_REWRITE_MESSAGE)


def _refuse_lossy_snapshot(doc: fitz.Document, encryption: int) -> None:
    """A snapshot with damaged pages would come back as the document (undo) or as a blank picture (render)."""
    if encryption == fitz.PDF_ENCRYPT_KEEP and encrypted_rewrite_loss(doc) == "content":
        refuse_loss("content")


def serialize_doc(
    doc: fitz.Document,
    *,
    encryption: int,
    garbage: int = 0,
    no_new_id: int = 1,
    deflate: int = 0,
    scratch_dir: str | Path | None = None,
    in_memory: bool = False,
) -> bytes:
    """``doc.tobytes(garbage=, no_new_id=, deflate=, encryption=)``, byte-identical.

    ``encryption`` has no default: KEEP preserves the source encryption, anything
    else decrypts.  ``no_new_id`` defaults to 1, unlike ``tobytes``: 0 makes MuPDF put
    a new ``/ID`` into the trailer of ``doc`` itself (P5), so a snapshot of a live
    handle would change what it reads; a caller that wants a new id says so.
    ``scratch_dir`` is where the temp file goes (``None``: the
    system temp dir).  A file sink that fails for a disk reason (``OSError``, or the
    ``FzErrorBase`` MuPDF raises for a failed open/write) is retried through the
    in-memory sink; an error of the document itself (zero pages, ...) is raised by
    whichever sink sees it first.
    """
    options = {
        "garbage": garbage,
        "no_new_id": no_new_id,
        "deflate": deflate,
        "encryption": encryption,
    }
    _refuse_lossy_snapshot(doc, encryption)
    if in_memory or (encryption != fitz.PDF_ENCRYPT_KEEP and source_is_encrypted(doc)):
        return serialize_in_memory(doc, **options)
    try:
        return serialize_via_file(doc, scratch_dir, **options)
    except (OSError, fitz.mupdf.FzErrorBase) as exc:
        # Only reachable for KEEP / plaintext-source documents, so the in-memory
        # retry is no weaker than the file sink.  A real document error surfaces
        # again from the retry.  ``str(exc)``, never the exception: its traceback
        # holds the ``serialize_via_file`` frame with the SWIG document, and a
        # kept log record would keep the MuPDF file open (the WinError 5 class,
        # see ``xref_compaction``).
        logger.warning("snapshot temp file unavailable (%s); serializing in memory", str(exc))
        return serialize_in_memory(doc, **options)


def keep_snapshot_in_memory(doc: fitz.Document) -> bytes:
    """The fail-closed :data:`SnapshotSerializer`: KEEP bytes, never a temp file.

    A garbage=0 serialization still holds whatever a destructive edit removed, and
    only the model knows whether its session is latched, so a caller without a
    model keeps the bytes in memory rather than guess.
    """
    return serialize_doc(doc, encryption=fitz.PDF_ENCRYPT_KEEP, in_memory=True)


@contextmanager
def isolated_copy(doc: fitz.Document, password: str | None) -> Iterator[fitz.Document]:
    """A private, authenticated copy of ``doc`` for the duration of the ``with``.

    The one source a full ``insert_pdf`` graft (annotations, links or widgets on)
    may read when ``doc`` is a session's live handle: such a graft mutates its
    SOURCE (strips widget ``/P``, marks it dirty; plans/b7-drafts.md P3).  The copy
    comes from :func:`serialize_in_memory` with ``garbage=0`` (numbering kept, so
    page/xref numbers mean the same in both), ``no_new_id=1`` (without it the
    write rewrites ``doc``'s own trailer ``/ID``, P5) and ``encryption=KEEP``
    (crypt-state safe on an authenticated handle); never a disk file, so an
    encrypted source's plaintext never spills.  ``password`` must be the password
    of the session that owns ``doc`` (``PDFModel.password_for_handle``), not the
    active tab's.  ``needs_pass`` is read once, on the fresh copy only (R9 M9-1).
    Raises ``RuntimeError`` when an encrypted copy cannot be unlocked.  Closed on
    exit; anything grafted from it is already copied into the destination.
    """
    copy = open_isolated_copy(doc, password)
    try:
        yield copy
    finally:
        copy.close()


def open_isolated_copy(doc: fitz.Document, password: str | None) -> fitz.Document:
    """The copy :func:`isolated_copy` yields, for a caller that owns and closes it."""
    return open_isolated_copy_with_bytes(doc, password)[0]


def open_isolated_copy_with_bytes(
    doc: fitz.Document, password: str | None, *, between: Callable[[], None] | None = None,
) -> tuple[fitz.Document, bytes]:
    """:func:`open_isolated_copy` and the bytes it was opened from (the vector draft keeps them as its
    undo before-image, B7 drafts 3).  The bytes are MuPDF's full ``garbage=0`` write: every stream gets a
    direct ``/Length`` and unknown trailer keys are not written (measured 1.27.1); the caller that needs
    those restores them on the private copy (``model.vector_paths.commit``).  ``between`` runs after the write and
    before the open, two native calls that are long on a large document (the vector draft pumps there, D62)."""
    data = serialize_in_memory(doc, garbage=0, no_new_id=1, encryption=fitz.PDF_ENCRYPT_KEEP)
    if between is not None:
        between()
    copy = fitz.open("pdf", data)
    try:
        if copy.needs_pass and (password is None or copy.authenticate(password) == 0):
            raise RuntimeError("isolated copy: the session password does not unlock the document")
        carry_name_search(doc, copy)
    except BaseException:
        copy.close()
        raise
    return copy, data


class IsolatedCopyCache:
    """One :func:`open_isolated_copy` kept for as long as its key holds (B7 drafts 1b).

    The owner passes a key that changes whenever the source's content may have
    changed (``PDFModel.cached_isolated_copy``: handle identity and generation, the
    write gate's ``write_epoch``); a borrow under another key closes the old copy and serializes a new one.  One slot: a borrow for another handle
    evicts.  The copy lives in memory only and is closed by :meth:`clear`.

    A borrower may graft from the copy (``insert_pdf`` strips the SOURCE's widget
    ``/P`` and dirties it, P3); that changes nothing a later graft or render
    reads.  The lock is held for the whole borrow, so a copy is never used from
    two threads at once nor closed under a borrower.
    """

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._key: tuple[object, ...] | None = None
        self._copy: fitz.Document | None = None

    @property
    def key(self) -> tuple[object, ...] | None:
        return self._key

    @property
    def copy(self) -> fitz.Document | None:
        return self._copy

    @contextmanager
    def borrow(
        self, doc: fitz.Document, password: str | None, key: tuple[object, ...]
    ) -> Iterator[fitz.Document]:
        with self._lock:
            if self._copy is None or self._key != key or self._copy.is_closed:
                self.clear()
                self._copy = open_isolated_copy(doc, password)
                self._key = key
            yield self._copy

    def clear(self) -> None:
        with self._lock:
            copy, self._copy, self._key = self._copy, None, None
            if copy is not None and not copy.is_closed:
                copy.close()


def serialize_via_file(
    doc: fitz.Document,
    scratch_dir: str | Path | None = None,
    *,
    encryption: int,
    garbage: int = 0,
    no_new_id: int = 1,
    deflate: int = 0,
) -> bytes:
    """The bytes ``doc.save(<temp file>, ...)`` writes; the temp file is removed."""
    fd, name = tempfile.mkstemp(
        prefix="snap_", suffix=".pdf", dir=None if scratch_dir is None else str(scratch_dir)
    )
    os.close(fd)
    path = Path(name)
    try:
        doc.save(
            name, garbage=garbage, no_new_id=no_new_id, deflate=deflate, encryption=encryption
        )
        return path.read_bytes()
    finally:
        try:
            path.unlink(missing_ok=True)
        except OSError:
            logger.warning("could not remove snapshot temp file %s", path)


def _save_to_path(doc: fitz.Document, path: str, **options: int) -> None:
    """The one native whole-document file write of :func:`save_private` (a test double replaces it)."""
    doc.save(path, **options)


def save_private(
    source: fitz.Document,
    path: str | Path,
    *,
    garbage: int = 0,
    no_new_id: int = 1,
    encryption: int = fitz.PDF_ENCRYPT_KEEP,
) -> None:
    """Write ``source`` whole to ``path``, a private file of the caller's (B7 drafts 6b design 2.5 step 1).

    The FILE rung's serializer chokepoint (D15): the bytes :func:`serialize_in_memory` returns for the same
    options, through MuPDF's native file output (``Document.save``), so both rungs hold identical boundaries.  The
    defaults read a published handle without changing its content: ``garbage=0`` keeps the numbering and
    ``no_new_id=1`` never rewrites the source's trailer ``/ID`` (P5).

    Refuses (``ValueError``, before anything is written) a source whose file is encrypted on disk, whatever
    ``encryption`` says: content of an encrypted source never reaches disk (owner 11-28, design 2.4), and the
    FILE rung never runs for one.  ``ValueError``, not ``PermissionError``: an ``OSError`` would read as a full
    disk.  Any writer failure propagates unchanged (never wrapped, never re-raised by message: B-1), so the caller
    classifies it with :func:`is_storage_failure` / :func:`is_out_of_memory`.  ``path`` is the caller's own
    (``.part`` naming, hashing, renaming and removal are the caller's).
    """
    if source_is_encrypted(source):
        raise ValueError("save_private: an encrypted source never spills to disk")
    _save_to_path(source, str(path), garbage=garbage, no_new_id=no_new_id, encryption=encryption)


# B7 drafts 6b step (iv): the byte-level file primitives of the FILE rung (design 2.1, 2.6).  Together with
# :func:`save_private` they are the only writers of a private history / candidate file (D15: nothing outside this module
# writes a document).  Every failure propagates unchanged, so the caller classifies it (:func:`is_storage_failure` around
# a write of its own path, :func:`is_out_of_memory`).
_FILE_CHUNK = 1 << 20  # a FILE revision is read in chunks: hashing it never allocates the whole document


def write_private_bytes(data: bytes | bytearray | memoryview, path: str | Path) -> None:
    """Write ``data`` to ``path``, a NEW private file of the caller's (exclusive create: an existing file is never
    overwritten or modified), and close it.  ``TypeError`` for anything but bytes, before anything is created."""
    if not isinstance(data, (bytes, bytearray, memoryview)):
        raise TypeError(f"write_private_bytes: not bytes: {type(data).__name__}")
    with open(path, "xb") as handle:
        handle.write(data)


class PrivateSourceReadError(Exception):
    """Reading the SOURCE of :func:`copy_private_file` failed (a stored file that cannot be read), as opposed to
    writing its target.  Deliberately not an ``OSError``: :func:`is_storage_failure` reads an ``OSError`` as a full
    disk, and only a write of the caller's own path may mean that (design 2.8, D46 c).  ``__cause__`` is the error."""


def copy_private_file(source: str | Path, target: str | Path) -> None:
    """Copy ``source`` to ``target``, a NEW private file (exclusive create), in chunks; both are closed on return.

    The source is opened before the target is created.  A failure to open or read the source raises
    :class:`PrivateSourceReadError`; a failure to create or write the target propagates unchanged (``OSError`` /
    MuPDF-free, for :func:`is_storage_failure`).  An allocation failure propagates as it is."""
    try:
        reader = open(source, "rb")
    except OSError as exc:
        raise PrivateSourceReadError(f"cannot open {source}: {exc}") from exc
    with reader, open(target, "xb") as writer:
        while True:
            try:
                chunk = reader.read(_FILE_CHUNK)
            except OSError as exc:
                raise PrivateSourceReadError(f"cannot read {source}: {exc}") from exc
            if not chunk:
                break
            writer.write(chunk)


def hash_private_file(path: str | Path) -> tuple[int, bytes]:
    """``(size, BLAKE2b-256)`` of the file at ``path``, read in chunks (never the whole file at once)."""
    digest = hashlib.blake2b(digest_size=32)
    size = 0
    with open(path, "rb") as handle:
        while chunk := handle.read(_FILE_CHUNK):
            digest.update(chunk)
            size += len(chunk)
    return size, digest.digest()


def rename_private_file(source: str | Path, target: str | Path) -> None:
    """Move a finished ``.part`` to its final name (``os.replace``: one rename on the same volume)."""
    os.replace(source, target)


# B7 drafts 6b step (v) (design 2.5 step 2, B-9): the delete's FILE rung puts the trailer's document entries back by
# patching the TAIL of its own freshly written ``.part`` (the bytes from ``trailer`` to EOF), never the rest of the file.
def read_private_tail(path: str | Path, start: int) -> tuple[int, bytes]:
    """``(offset, bytes)``: the bytes of the file at ``path`` from ``offset`` to EOF.  ``start`` >= 0 is the offset; a
    negative ``start`` counts from EOF (the last ``-start`` bytes, or the whole file when shorter).  Any failure
    propagates unchanged (a READ: the caller never asks :func:`is_storage_failure` about it, D46 c)."""
    with open(path, "rb") as handle:
        if start < 0:
            size = handle.seek(0, os.SEEK_END)
            start = max(0, size + start)
        handle.seek(start)
        return start, handle.read()


def write_private_tail(path: str | Path, at: int, data: bytes | bytearray | memoryview) -> None:
    """Overwrite the existing private file at ``path`` from offset ``at`` with ``data`` and cut it there: the file
    ends with ``data`` (a shorter tail leaves no old bytes after it).  ``TypeError`` for anything but bytes, before the
    file is opened.  Any failure propagates unchanged (a write of the caller's own path: :func:`is_storage_failure`)."""
    if not isinstance(data, (bytes, bytearray, memoryview)):
        raise TypeError(f"write_private_tail: not bytes: {type(data).__name__}")
    with open(path, "r+b") as handle:
        handle.seek(at)
        handle.write(data)
        handle.truncate()


def serialize_in_memory(
    doc: fitz.Document,
    *,
    encryption: int,
    garbage: int = 0,
    no_new_id: int = 1,
    deflate: int = 0,
    pretty: int = 0,
) -> bytes:
    """The bytes ``doc.tobytes(...)`` returns, written by MuPDF into an ``fz_buffer``.

    Mirrors ``Document.save`` for these options: the same argument checks, the
    same ``PdfWriteOptions``, and its prelude (``resynth_required = 0``,
    :func:`embedded_clean_keeping_page_mode`, ``JM_ensure_identity`` unless
    ``no_new_id``), then ``pdf_write_document`` into a native output instead of
    the Python one.
    """
    mupdf = fitz.mupdf
    as_pdf = getattr(fitz, "_as_pdf_document", None)
    ensure_identity = getattr(fitz, "JM_ensure_identity", None)
    if as_pdf is None or ensure_identity is None:
        logger.debug("native in-memory sink unavailable; serializing through tobytes")
        return doc.tobytes(
            garbage=garbage, no_new_id=no_new_id, deflate=deflate, encryption=encryption, pretty=pretty
        )
    if doc.is_closed or doc.is_encrypted:
        raise ValueError("document closed or encrypted")
    if doc.page_count < 1:
        raise ValueError("cannot save with zero pages")
    _refuse_lossy_snapshot(doc, encryption)
    pdf = as_pdf(doc)
    opts = mupdf.PdfWriteOptions()
    opts.do_incremental = 0
    opts.do_ascii = 0
    opts.do_compress = deflate
    opts.do_compress_images = 0
    opts.do_compress_fonts = 0
    opts.do_decompress = 0
    opts.do_garbage = garbage
    opts.do_pretty = _spaced_options(doc, pretty=pretty).get("pretty", pretty)
    opts.do_linear = 0
    opts.do_clean = 0
    opts.do_sanitize = 0
    opts.dont_regenerate_id = no_new_id
    opts.do_appearance = 0
    opts.do_encrypt = encryption
    opts.permissions = 4095
    opts.do_preserve_metadata = 1
    opts.do_use_objstms = 0
    opts.compression_effort = 0
    pdf.m_internal.resynth_required = 0
    embedded_clean_keeping_page_mode(pdf)
    if no_new_id == 0:
        ensure_identity(pdf)
    buffer = mupdf.FzBuffer(1 << 16)
    out = mupdf.FzOutput(buffer)
    try:
        mupdf.pdf_write_document(pdf, out, opts)
    finally:
        _after_write(doc, garbage)
    out.fz_close_output()
    return bytes(buffer.fz_buffer_extract())
