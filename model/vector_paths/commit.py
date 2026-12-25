"""Card B6 part 2 + B7 drafts 3: the vector delete transaction (plans/b6-commit-design-astra.md, plans/b7-drafts.md).

``commit_delete(model, plan, token, on_yield, lease, record=)`` runs on the GUI thread.  Order: bind (token, session,
index), gate (decoded digests, frame, page object, encryption) on the published handle, which is only read; then a
private RAM draft (``doc_bytes.open_isolated_copy_with_bytes``, the D15 chokepoint) made exact (``_match_source``:
indirect ``/Length`` references and trailer entries the full writer drops are put back on the draft) and checked
object by object against the source.  On the draft: capture T0, declare (in place only for an exclusive stream;
otherwise a copy), write, verify (planned digest, filter keys, retained dictionary, Rule B, D16 reach), then the
outcome check against the published handle (``_source_mismatches``: every object outside the write set identical,
written ``/Length`` exact, trailer identical).  The history record and the index are prepared privately; one swap
(``PDFModel._publish_candidate``, shared with Undo/Redo since B7 drafts 6a) publishes handle, history and index together.  Any failure before the swap
discards the draft: the published document, history and index were never touched, so there is nothing to restore.

B7 drafts 6b step (v) (plans/b7-drafts-6b-design.md rev 3, 2.3-2.5, 2.8): the storage ladder's two rungs for the
delete.  The gate runs once; the RAM attempt (the draft above) comes first unless the session is latched to FILE; an
allocation failure ANYWHERE in it (the before-image, the draft open, the bookkeeping captures, the trailer check, the
digest passes, the ``after`` image, ``prepare_record``) discards it whole and restarts the delete ONCE on the FILE rung,
after the baseline (session, handle, generation, content and history revisions) captured before the RAM attempt is
checked again.  The FILE rung writes the before-image with ``doc_bytes.save_private`` into a reserved ``hist_`` file,
copies the writer's bytes to the draft's own reserved ``live_`` copy (opened by path), puts the trailer back by patching
the file's tail (:func:`_with_trailer_file`, checked by reopening by path), hashes and renames
(``edit_commands.write_document_revision``); ``after`` the same way.  Refusals: FILE not allowed (tainted, fallback temp
dir) or an allocation failure on FILE = ``VECTOR_MEMORY``; a failed write of our own file = ``VECTOR_DISK_FULL`` (both
keep the selection); a failed read of our own file = OPERATION_FAILED.  The sticky latch is the session's one flag,
shared with Undo/Redo; a DISK refusal clears it.
"""

from __future__ import annotations

import functools
import logging
import re
import sys
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

import fitz

from model import doc_bytes, ocr_history
from model.object_op_refusal import ObjectOpRefusal, ObjectOpRefused
from model.vector_paths import commit_state as cs
from model.vector_paths.edit import VectorPlan
from model.doc_bytes import is_out_of_memory, source_is_encrypted
from utils.pdf_object_source import xref_object_exact, xref_set_key_exact

if TYPE_CHECKING:
    from model.edit_commands import StoredRevision
    from model.pdf_model import PDFModel

logger = logging.getLogger(__name__)

LATCH_RESTORE_MISMATCH = "此文件在還原後與原狀不一致，本次工作階段已停用向量編輯"
_SLOW_PASS_MS = 400.0
_REF = re.compile(r"\d+\s+\d+\s+R(?![^\s/<>\[\](){}%])")
_ONE_REF = re.compile(r"^(\d+)\s+\d+\s+R$")
_DROPPED = frozenset({"/Filter", "/DecodeParms", "/DL", "/Length"})
# Trailer keys that describe the file's storage, not the document: the writer owns them.
_TRAILER_STORAGE = frozenset({"/Size", "/Prev", "/XRefStm", "/Type", "/W", "/Index", "/Length", "/Filter", "/DecodeParms", "/DL"})
# Refusals raised inside the draft that keep the selection (B7 drafts 6b, design 2.4 B-4 / 2.8): out of memory or
# disk says nothing about the selection, so Del retries it; every other draft refusal clears it.
KEEPS_SELECTION = frozenset({ObjectOpRefusal.VECTOR_MEMORY, ObjectOpRefusal.VECTOR_DISK_FULL})


@dataclass(frozen=True)
class VectorCommitResult:
    before_bytes: StoredRevision  # the before-image, read through the StoredRevision API (6b, design 2.1)
    digest_before: cs.DigestTable
    digest_after: cs.DigestTable
    command: Any = None  # the recorded SnapshotCommand when the commit published a history record


@dataclass(frozen=True)
class PreparedDraft:
    """Everything one publish swap installs, and the published state it was prepared against."""

    session_id: Any
    source: fitz.Document
    generation: int
    revision: tuple[int, int]
    token: int
    page_num: int
    draft: fitz.Document
    index: Any
    history: Any  # edit_commands.PreparedHistory | None


class VectorDraftStale(RuntimeError):
    """The published document, history or selection moved while the draft was prepared (refused at the swap)."""


class _Refused(Exception):
    def __init__(self, reason: ObjectOpRefusal) -> None:
        super().__init__(reason.value)
        self.reason = reason


def _fail(model: PDFModel, reason: ObjectOpRefusal) -> None:
    model.last_object_op_refusal = ObjectOpRefused(reason)
    return None


def _repaired(doc: fitz.Document) -> bool:
    """``doc.is_repaired``, read before the draft is made and again after the outcome check (r2 U1, D22)."""
    return cs._is_repaired(doc)


def _items(doc: fitz.Document, xref: int) -> list[tuple[str, str]]:
    text = xref_object_exact(doc, xref)
    items = cs.exact_dict_items(text)
    if items is None:
        raise _Refused(ObjectOpRefusal.VECTOR_PAGE_UNSUPPORTED)
    return items


def trailer_entries(doc: fitz.Document) -> dict[str, str]:
    """The trailer's document entries (``/ID``, ``/Root``, ``/Info``, custom keys), exact text; storage keys excluded."""
    items = cs.exact_dict_items(xref_object_exact(doc, -1))
    if items is None:
        raise _Refused(ObjectOpRefusal.VECTOR_PAGE_UNSUPPORTED)
    return {k: v for k, v in items if k not in _TRAILER_STORAGE}


_STORAGE_TYPE = re.compile(r"/Type\s*/(?:ObjStm|XRef)(?![A-Za-z0-9])")


# The outcome check asks for an object of the published handle and then for the same object of the draft: the text is
# mostly the same, and then its canonical form (much of the check's time) is made once for the pair.
_canon_of_last = functools.lru_cache(maxsize=1)(cs._canon)


def _read(doc: fitz.Document, xref: int) -> tuple[str, bytes] | None:
    """(canonical text, raw stream) of a slot; ``None`` for a slot that holds no object: free, unlisted, ``null``, or
    one that cannot be loaded (both D22 cases; T0/T1 already compare load errors on the draft).  Canonical =
    ``commit_state._canon``: MuPDF's full write re-prints dictionaries (/Type and /Subtype first, nested ones too;
    hvac-dwg: 1,438 of 10,679 objects), key order and container spacing are not content; strings, names, numbers
    and references (so an indirect ``/Length``) stay exact."""
    try:
        text = xref_object_exact(doc, xref)
        raw = doc.xref_stream_raw(xref) if doc.xref_is_stream(xref) else b""
    except Exception as exc:  # noqa: BLE001 - an unreadable slot reads as no object on both sides
        if doc_bytes.is_out_of_memory(exc):  # exhaustion is no fact about the slot (6a Carbon slice review 1)
            raise
        return None
    return None if text.strip() == "null" and not raw else (_canon_of_last(text), raw)


def _is_storage(entry: tuple[str, bytes] | None) -> bool:
    """An object stream or cross-reference stream: file storage the full writer re-lays out, never document content."""
    return entry is not None and bool(entry[1]) and _STORAGE_TYPE.search(entry[0]) is not None


def _apply_exactness(doc: fitz.Document, exact: cs.BoundaryExactness, pace: cs.Pacer | None = None) -> None:
    """Put back on a PRIVATE handle (a delete's draft, an Undo/Redo candidate) what MuPDF's full write normalised
    (measured 1.27.1, plans/b7-drafts.md D23): pad the table to ``exact.xref_length`` (reserved numbers, R8-SIG-B),
    set each indirect ``/Length`` of ``exact.length_refs`` only where the object it names holds the stream's raw
    length (otherwise it is left as written, and a later check refuses: never a silent fix), set the trailer's
    document entries that differ.  The one implementation delete and history share (B7 drafts 6a, I-5)."""
    while doc.xref_length() < exact.xref_length:
        doc.get_new_xref()
    for xref, value in exact.length_refs.items():
        if pace is not None:
            pace.step()
        try:
            if not doc.xref_is_stream(xref) or doc.xref_get_key(xref, "Length") == ("xref", value):
                continue
        except Exception as exc:  # noqa: BLE001 - an unreadable slot is left as the writer made it
            if doc_bytes.is_out_of_memory(exc):
                raise
            continue
        m = _ONE_REF.match(value.strip())
        if m is None:
            continue
        held = xref_object_exact(doc, int(m.group(1))).strip()
        if held.isdigit() and int(held) == len(doc.xref_stream_raw(xref)):
            xref_set_key_exact(doc, xref, "Length", value)
    have = trailer_entries(doc)
    for key, value in exact.trailer.items():
        if have.get(key) != value:
            xref_set_key_exact(doc, -1, key[1:], value)


def _match_source(source: fitz.Document, draft: fitz.Document, pace: cs.Pacer | None = None) -> cs.BoundaryExactness:
    """Make the private draft exact against the published ``source`` (``_apply_exactness``: indirect ``/Length``
    references a repaired source no longer carries are not put back, the trailer's document entries, the padding).
    Returns what was put back (the history sidecar, B7 drafts 6a design 2.2): only the references the draft holds
    afterwards.  Reads ``source`` only.  ``pace`` pumps between two objects; what a handler could change meanwhile is
    compared again by the outcome check (``_source_mismatches``)."""
    pace = pace if pace is not None else cs.Pacer(None)
    refs: dict[int, str] = {}
    length = source.xref_length()
    for xref in range(1, length):
        pace(xref, length)
        try:
            if not source.xref_is_stream(xref) or not draft.xref_is_stream(xref):
                continue
            kind, value = source.xref_get_key(xref, "Length")
        except Exception as exc:  # noqa: BLE001 - an unreadable slot is left as the writer made it
            if doc_bytes.is_out_of_memory(exc):
                raise
            continue
        if kind == "xref" and _ONE_REF.match(value.strip()):
            refs[xref] = value
    wanted = cs.BoundaryExactness(
        source.xref_length(), refs, trailer_entries(source), tuple(source.page_xref(i) for i in range(len(source))),
    )
    _apply_exactness(draft, wanted, pace)
    kept = {}
    for x, v in refs.items():
        pace.step()
        if draft.xref_get_key(x, "Length") == ("xref", v):
            kept[x] = v
    return cs.BoundaryExactness(draft.xref_length(), kept, wanted.trailer, wanted.page_xrefs)


def exactness_mismatches(
    doc: fitz.Document, exact: cs.BoundaryExactness, on_yield: Callable[[int, int], None] | None = None,
    yield_every_ms: float = 50.0,
) -> list[str]:
    """The sidecar check of a history candidate (B7 drafts 6a, B-lite, design 2.3 step 5): the table length and the
    page list are the stored ones, every ``length_refs`` entry is exactly that reference and the object it names holds
    the raw length, the trailer's document entries are equal (canonical), the handle was not repaired.  Only the
    sidecar's entries are read (no second full stream walk); ``on_yield(done, total)`` every ``yield_every_ms``."""
    bad: list[str] = []
    if doc.xref_length() != exact.xref_length:
        bad.append(f"xref length {doc.xref_length()} != {exact.xref_length}")
    if tuple(doc.page_xref(i) for i in range(len(doc))) != tuple(exact.page_xrefs):
        bad.append("page list")
    items = sorted(exact.length_refs.items())
    total = len(items)
    slice_start = time.perf_counter()
    for done, (xref, value) in enumerate(items, 1):
        try:
            ok = doc.xref_get_key(xref, "Length") == ("xref", value)
            m = _ONE_REF.match(value.strip())
            if ok and m is not None:
                held = xref_object_exact(doc, int(m.group(1))).strip()
                ok = held.isdigit() and int(held) == len(doc.xref_stream_raw(xref))
            else:
                ok = False
        except Exception as exc:  # noqa: BLE001 - an unreadable slot is a mismatch, never a pass
            if doc_bytes.is_out_of_memory(exc):  # ...but exhaustion is MEMORY, not a mismatch (6a Carbon review 1)
                raise
            ok = False
        if not ok:
            bad.append(f"/Length of {xref}")
        if on_yield is not None and (time.perf_counter() - slice_start) * 1000.0 >= yield_every_ms:
            on_yield(done, total)
            slice_start = time.perf_counter()
    try:
        trailer = {k: cs._canon(v) for k, v in trailer_entries(doc).items()}
    except _Refused:
        trailer = None
    if trailer != {k: cs._canon(v) for k, v in exact.trailer.items()}:
        bad.append("trailer")
    if _repaired(doc):
        bad.append("repaired")
    return bad


_STARTXREF = b"\nstartxref\n"
_TRAILER = b"\ntrailer\n"
# The FILE form reads the ``startxref`` line from the file's last bytes (MuPDF ends a write with ``startxref``, the
# offset and ``%%EOF``); the trailer itself is then read from the xref table's offset on, however long the table (B-9).
_STARTXREF_WINDOW = 4096


def _trailer_splice(data: bytes, wanted: dict[str, str], start: int = 0) -> tuple[int, bytes] | None:
    """Where and what ``_with_trailer`` changes, for both rungs (design 2.5 step 2, so their boundaries are identical by
    construction): ``(trailer_at, tail)``, the bytes of ``data`` from ``trailer_at`` (relative to ``data``) to EOF
    replaced by ``tail`` (the trailer dictionary with ``wanted`` set, then ``startxref`` to EOF unchanged), or ``None``
    when ``data`` already holds ``wanted`` or its trailer is no dictionary we read.  ``data`` is the file from offset
    ``start`` on (``0``: the whole file); ``startxref`` names a file offset.  Raises ``ValueError`` / ``IndexError`` /
    ``UnicodeError`` for a layout it does not recognise."""
    tail_at = data.rindex(_STARTXREF)
    xref_at = int(data[tail_at + len(_STARTXREF):].split()[0]) - start
    trailer_at = data.index(_TRAILER, xref_at, tail_at) + len(_TRAILER)
    written = cs.exact_dict_items(data[trailer_at:tail_at].decode("latin-1").strip())
    if written is None:
        return None
    storage = [(k, v) for k, v in written if k in _TRAILER_STORAGE]
    if {k: v for k, v in written if k not in _TRAILER_STORAGE} == wanted:
        return None
    body = " ".join(f"{k} {v}" for k, v in [*storage, *wanted.items()])
    return trailer_at, b"".join((f"<< {body} >>".encode("latin-1"), data[tail_at:]))


def _trailer_reads_back(check: fitz.Document, wanted: dict[str, str]) -> bool:
    """The check both rungs make after putting the trailer back (reopened: from bytes on RAM, by path on FILE)."""
    return not check.is_repaired and trailer_entries(check) == wanted


def _with_trailer(data: bytes, wanted: dict[str, str]) -> bytes:
    """``data`` (a ``garbage=0`` full write: one classic xref table and trailer) with the trailer's document entries
    set to ``wanted``, so undo/redo of the snapshot restore them too (salvaged from lane/b7-step3 ``_restore_classic_
    trailer``).  Only the trailer dictionary between ``trailer`` and ``startxref`` is replaced: no offset moves.
    Checked by reopening.  A layout it does not recognise, or a reopened trailer that differs, returns ``data``
    unchanged (the writer's trailer, as before this step); a MuPDF error while checking propagates (a refusal)."""
    try:
        splice = _trailer_splice(data, wanted)
    except (ValueError, IndexError, UnicodeError):
        logger.warning("vector snapshot keeps the writer's trailer (unexpected layout)", exc_info=True)
        return data
    if splice is None:
        return data
    trailer_at, tail = splice
    patched = b"".join((data[:trailer_at], tail))
    check = fitz.open("pdf", patched)
    try:
        ok = _trailer_reads_back(check, wanted)
    finally:
        check.close()
    if not ok:
        logger.warning("vector snapshot keeps the writer's trailer (the restored one did not read back)")
    return patched if ok else data


def _open_by_path(path: Path) -> fitz.Document:
    """The delete's FILE-rung open (D19): by path, the type named (the name may end ``.part``, B-9)."""
    return fitz.open(str(path), filetype="pdf")


@contextmanager
def _writing(what: str) -> Iterator[None]:
    """Around a write of the attempt's OWN private file, the only place the storage classifier is asked (design 2.8):
    an allocation failure is ``VECTOR_MEMORY``, a storage failure ``VECTOR_DISK_FULL`` (both keep the selection);
    anything else propagates unchanged."""
    try:
        yield
    except Exception as exc:
        if is_out_of_memory(exc):
            raise _Refused(ObjectOpRefusal.VECTOR_MEMORY) from exc
        if doc_bytes.is_storage_failure(exc):
            logger.warning("vector delete refused: writing %s failed: %s", what, exc)
            raise _Refused(ObjectOpRefusal.VECTOR_DISK_FULL) from exc
        raise


@contextmanager
def _reading(what: str) -> Iterator[None]:
    """Around a READ of the attempt's own file inside a write (the tail, the check's reopen): a failure that the
    storage classifier would read as a full disk (``OSError``, MuPDF's "cannot open file") becomes
    ``doc_bytes.PrivateSourceReadError`` (D46 c: a removed or locked file is no full disk); an allocation failure and
    any other error propagate unchanged."""
    try:
        yield
    except Exception as exc:
        if is_out_of_memory(exc) or not doc_bytes.is_storage_failure(exc):
            raise
        raise doc_bytes.PrivateSourceReadError(f"reading {what}: {exc}") from exc


def _with_trailer_file(path: Path, wanted: dict[str, str]) -> None:
    """:func:`_with_trailer` on a private file the attempt just wrote (design 2.5 step 2, B-9): the tail is located as
    on RAM (``startxref``'s offset, then ``trailer`` after it, read from that offset, not from a fixed window), the
    original bytes from ``trailer`` to EOF are kept, the replacement written and the file cut after it, then checked by
    reopening BY PATH; a check that does not read back restores the kept bytes (the file is the writer's again).  The
    same layout rules as RAM, so both rungs end with the same bytes.  A failed write is ``_Refused`` (``_writing``);
    a failed read is ``PrivateSourceReadError`` (``_reading``), never the disk refusal; a MuPDF error while checking
    propagates."""
    try:
        with _reading("the snapshot's tail"):
            _start, window = doc_bytes.read_private_tail(path, -_STARTXREF_WINDOW)
        line_at = window.rindex(_STARTXREF)
        xref_at = int(window[line_at + len(_STARTXREF):].split()[0])
        if xref_at < 0:
            raise ValueError(f"startxref {xref_at}")
        del window
        with _reading("the snapshot's trailer"):
            start, region = doc_bytes.read_private_tail(path, xref_at)
        splice = _trailer_splice(region, wanted, start)
    except (ValueError, IndexError, UnicodeError):
        logger.warning("vector snapshot file keeps the writer's trailer (unexpected layout)", exc_info=True)
        return
    if splice is None:
        return
    trailer_at, tail = splice
    kept = region[trailer_at:]  # a few KB: the trailer, startxref and %%EOF
    del region
    with _writing("the snapshot's trailer"):
        doc_bytes.write_private_tail(path, start + trailer_at, tail)
    with _reading("the patched snapshot"):
        check = _open_by_path(path)
    try:
        ok = _trailer_reads_back(check, wanted)
    finally:
        check.close()
    if not ok:
        logger.warning("vector snapshot file keeps the writer's trailer (the restored one did not read back)")
        with _writing("the snapshot's original trailer"):
            doc_bytes.write_private_tail(path, start + trailer_at, kept)


def _source_mismatches(
    source: fitz.Document, draft: fitz.Document, page_xref: int, rewritten: frozenset[int], copies: frozenset[int],
    pace: cs.Pacer | None = None,
) -> list[str]:
    """The outcome check against the published handle: every object outside the write set has the same canonical
    text (``_read``: key order and container spacing aside) and raw stream, the page differs at most in ``/Contents``, every written stream's ``/Length`` is a direct number
    equal to its raw length, the table grew by the copies alone, and the trailer's document entries are identical.

    ``pace`` pumps between two objects (D62).  Gated writes are refused while the lease is held, so a handler can
    change the published handle only through an ungated one; the known kind (``content_textpage`` on a rotated page)
    writes page objects.  Read AFTER the last yield: the table length, the page list, every page object, the trailer,
    and (by the caller, ``_own_content_moved``) the edited page's own content, which this check leaves out.  Any
    OTHER object is compared once, at its turn: a write to it after that is kept out by the write gate and, for an
    ungated writer, only by the test-time write guard (no such writer is known)."""
    bad: list[str] = []
    length = source.xref_length()
    pages = {source.page_xref(i) for i in range(len(source))}
    for xref in range(1, length):
        if pace is not None:
            pace(xref, length)
        if xref in rewritten or xref == page_xref or xref in pages:
            continue
        old = _read(source, xref)
        if _is_storage(old):
            continue
        if old != _read(draft, xref):
            bad.append(f"object {xref}")
    # ---- no yield below this line
    if draft.xref_length() != source.xref_length() + len(copies) or source.xref_length() != length:
        bad.append(f"xref length {draft.xref_length()} != {source.xref_length()} + {len(copies)}")
    page_list = [source.page_xref(i) for i in range(len(source))]
    if [draft.page_xref(i) for i in range(len(draft))] != page_list or set(page_list) != pages:
        bad.append("page list")
    for xref in sorted(pages | ({page_xref} if 0 < page_xref < length else set())):
        if xref in rewritten:
            continue
        if xref != page_xref:
            if _read(source, xref) != _read(draft, xref):
                bad.append(f"object {xref}")
            continue
        a = sorted((k, cs._canon(v)) for k, v in cs.exact_dict_items(xref_object_exact(source, xref)) or [] if k != "/Contents")
        b = sorted((k, cs._canon(v)) for k, v in cs.exact_dict_items(xref_object_exact(draft, xref)) or [] if k != "/Contents")
        if a != b or not a:
            bad.append(f"page {xref}")
    for xref in rewritten | copies:
        kind, value = draft.xref_get_key(xref, "Length")
        if kind != "int" or int(value) != len(draft.xref_stream_raw(xref)):
            bad.append(f"/Length of {xref}")
    canon_source = {k: cs._canon(v) for k, v in trailer_entries(source).items()}
    if canon_source != {k: cs._canon(v) for k, v in trailer_entries(draft).items()}:
        bad.append("trailer")
    return bad


def _own_content_moved(source: fitz.Document, page_num: int, start: cs.PagePrestate, plan: VectorPlan) -> bool:
    """What the delete replaces, read again on the published handle after the last yield: ``/Contents`` and each content
    stream's bytes and dictionary are those of the attempt's start, the bytes also those the plan was made from.  The
    outcome check skips them (they are the write set), so a write a pump let in would be published over (D62)."""
    now = cs.vector_page_prestate(source, source[page_num - 1])
    return now != start or tuple(s.decoded_sha256 for s in now.streams) != tuple(plan.source_digests)


class _HandlerFailed(Exception):
    """An event handler run by a pump raised a file error.  Not an ``OSError``: the pumps inside the FILE rung's writes
    must not read it as OUR disk being full (``doc_bytes.is_storage_failure``).  ``__cause__`` is the error."""


def _handlers_apart(on_yield: Callable[[int, int], None] | None) -> Callable[[int, int], None] | None:
    if on_yield is None:
        return None

    def pump(done: int, total: int) -> None:
        try:
            on_yield(done, total)
        except Exception as exc:
            if doc_bytes.is_storage_failure(exc):
                raise _HandlerFailed("an event handler failed while the delete was pumping") from exc
            raise

    return pump


_RAM = "ram"
_FILE = "file"


@dataclass(frozen=True, eq=False)
class _Gate:
    """What the gate read on the published handle, once, before the first attempt: every attempt starts from the
    published handle and these (design 2.3: a restart is never resumed from a half-done draft)."""

    state: Any  # the live VectorSelectionState the plan was made for
    page_num: int
    xrefs: tuple[int, ...]
    edited: tuple[int, ...]
    slow: bool  # read once: each attempt's passes overwrite ``vector_last_pass_ms``, a restart pumps as the first did
    repaired_at_start: bool


def commit_delete(
    model: PDFModel, plan: VectorPlan, token: int, on_yield: Callable[[int, int], None] | None = None,
    lease: Any = None, *, record: bool = False,
) -> VectorCommitResult | None:
    """Public entry: any exception is a recorded refusal, never a raise, and leaves the published state untouched.
    The outermost entry of the delete's storage ladder: once every attempt's frame has returned, the files a refused
    FILE attempt queued are swept with a collection (design 2.2: Windows deletes no file a handle still holds)."""
    try:
        return _run(model, plan, token, on_yield, lease, record)
    except VectorDraftStale as exc:
        # the selection (if any) is the user's newer one: it stays (predecessor M4)
        logger.info("vector commit refused at the swap: %s", exc)
        _fail(model, ObjectOpRefusal.VECTOR_SELECTION_STALE)
        return None
    except Exception:
        logger.exception("vector commit failed (gate, capture or an unclassified error in the attempt)")
        model.clear_vector_selection()
        _fail(model, ObjectOpRefusal.OPERATION_FAILED)
        return None
    finally:
        from model.vector_paths.history import _sweep_refused_copies

        _sweep_refused_copies(model)


def _refuse(model: PDFModel, reason: ObjectOpRefusal) -> None:
    """Record a draft refusal; out of memory or disk says nothing about the selection (``KEEPS_SELECTION``)."""
    if reason not in KEEPS_SELECTION:
        model.clear_vector_selection()
    _fail(model, reason)


def _run(
    model: PDFModel, plan: VectorPlan, token: int, on_yield: Callable[[int, int], None] | None, lease: Any,
    record: bool,
) -> VectorCommitResult | None:
    """The gate, then the rung choice (B7 drafts 6b, design 2.3): RAM first unless the session is latched to FILE (and
    FILE is allowed); an allocation failure anywhere in the RAM attempt restarts the delete ONCE on FILE, after the
    baseline the RAM attempt was decided against is checked again (STALE on any change: ``on_yield`` pumps).  FILE
    refused (tainted, fallback temp dir) is ``VECTOR_MEMORY`` with no latch (B-7); an allocation failure on FILE is
    ``VECTOR_MEMORY`` (no third attempt); a storage failure on FILE is ``VECTOR_DISK_FULL`` and clears the latch.  The
    latch is the session's one flag, shared with Undo/Redo (``model.vector_paths.history``)."""
    from model.vector_paths.history import _RESTART, _Baseline

    _prepare_source(model, on_yield)
    gate = _gate(model, plan, token)  # after the last yield of the preparation
    if gate is None:
        return None
    manager = model.command_manager
    baseline = _Baseline.capture(model, manager)  # ONCE, before the first attempt (B-5)
    session_id = baseline.session_id
    if not (model.file_rung_latched(session_id) and model.file_rung_allowed(session_id)):
        outcome = _ram_rung(model, plan, token, on_yield, lease, record, gate, baseline)
        if outcome is not _RESTART:
            return outcome if isinstance(outcome, VectorCommitResult) else None
        if not model.file_rung_allowed(session_id):
            # the session may not spill (tainted, fallback temp dir): MEMORY, and no latch (B-7), so the next delete
            # tries RAM again; an encrypted source never got here (the gate refused it)
            logger.warning("vector delete refused: out of memory, and the FILE rung is not allowed here")
            _fail(model, ObjectOpRefusal.VECTOR_MEMORY)
            return None
        model.set_file_rung_latch(session_id, True)  # sticky until the session closes (design 2.3)
        if not baseline.holds(model, manager) or model._live_vector_selection() is not gate.state:
            logger.info("vector delete refused: the document, history or selection changed during the RAM attempt")
            _fail(model, ObjectOpRefusal.VECTOR_SELECTION_STALE)
            return None
        logger.info("vector delete: out of memory on the RAM rung; restarting on the FILE rung")
    try:
        return _attempt(model, plan, token, on_yield, lease, record, gate, baseline, _FILE)
    except _Refused as exc:
        if exc.reason == ObjectOpRefusal.VECTOR_MEMORY:  # HEAD logged this with its traceback; the cause's frames are cleared
            logger.warning(
                "vector delete refused: out of memory on the FILE rung: %s", doc_bytes.describe_error(exc.__cause__)
            )
        if exc.reason == ObjectOpRefusal.VECTOR_DISK_FULL:
            model.set_file_rung_latch(session_id, False)  # the disk failed: RAM first again (design 2.3)
        _refuse(model, exc.reason)
        return None


def _prepare_source(model: PDFModel, on_yield: Callable[[int, int], None] | None) -> None:
    """What a delete needs from a very large table before anything is copied, in steps so that the window repaints:
    every object loaded (``write_gate.begin(holder_prepares=True)``: the lease did not do it), and the table searched
    for an empty name.  Without the search the two undo images would be written spaced, 7 MiB larger each on the
    334k-slot sample.  A smaller table was read at open, and the first write searches it."""
    pace = cs.Pacer(_handlers_apart(on_yield))
    model._settle_table_before_write(pace.step)
    source = model.doc
    if source and source.xref_length() > doc_bytes.MAX_NAME_SCAN_SLOTS:
        try:
            doc_bytes.holds_empty_name(source, however_large=True, between=pace.step)
        except Exception as exc:
            if not doc_bytes.is_out_of_memory(exc):
                raise
            logger.info("vector delete: no memory to search for an empty name; the undo images are written spaced")


def _ram_rung(
    model: PDFModel, plan: VectorPlan, token: int, on_yield: Callable[[int, int], None] | None, lease: Any,
    record: bool, gate: _Gate, baseline: Any,
) -> object:
    """The RAM attempt: its result, ``None`` after a recorded refusal, or ``history._RESTART`` when it ran out of
    memory (returned, never raised, so the FILE attempt starts after this ``except`` clause ended; the exhausted
    attempt's frames are cleared, so nothing of it is alive while FILE runs).  Other exceptions propagate."""
    from model.vector_paths.history import _RESTART, _drop_frames

    outer = sys.exc_info()[1]  # what the caller was handling on entry: never the attempt's to clear (D48 F1)
    try:
        return _attempt(model, plan, token, on_yield, lease, record, gate, baseline, _RAM)
    except _Refused as exc:
        if exc.reason != ObjectOpRefusal.VECTOR_MEMORY:
            _refuse(model, exc.reason)
            return None
        logger.info("vector delete: the RAM rung ran out of memory (%s)", doc_bytes.describe_error(exc.__cause__))
        _drop_frames(exc, outer)
    return _RESTART


#: plan kind -> (command type, the undo label); a kind that is not here has no commit
_COMMANDS = {"delete": ("vector_delete", "刪除向量物件"), "move": ("vector_move", "移動向量物件")}


def _gate(model: PDFModel, plan: VectorPlan, token: int) -> _Gate | None:
    """Bind (token, session, index) and gate (decoded digests, frame, page object, ExtGState capture, encryption) on
    the published handle, which is only read; ``None`` after a recorded refusal."""
    from model.pdf_content_ops import page_user_space_matrix

    state = model._stored_vector_selection()
    if state is None or state.token != token or state.handle_generation != model.handle_generation:
        _fail(model, ObjectOpRefusal.VECTOR_SELECTION_STALE)
        return None
    page_num = int(state.page_num)
    if model.vector_editing_blocked is not None or plan.kind not in _COMMANDS or not model.doc:
        _fail(model, ObjectOpRefusal.VECTOR_PAGE_UNSUPPORTED)
        return None
    if model._live_vector_selection() is not state:  # revision, session and installed index (D32)
        _fail(model, ObjectOpRefusal.VECTOR_SELECTION_STALE)
        return None
    from model.vector_paths.edit import selection_digest

    if plan.selection_digest != selection_digest(state.mask):  # the plan was computed from another selection than the live one
        _fail(model, ObjectOpRefusal.VECTOR_SELECTION_STALE)
        return None
    source = model.doc
    page = source[page_num - 1]
    xrefs = [int(x) for x in page.get_contents()]
    lengths = {len(xrefs), len(plan.source_digests), len(plan.new_streams), len(plan.new_compressed), len(plan.planned_digests)}
    if lengths != {len(xrefs)}:
        _fail(model, ObjectOpRefusal.VECTOR_SELECTION_STALE)
        return None
    import hashlib

    if tuple(hashlib.sha256(source.xref_stream(x) or b"").digest() for x in xrefs) != tuple(plan.source_digests):
        _fail(model, ObjectOpRefusal.VECTOR_SELECTION_STALE)
        return None
    if page_user_space_matrix(page) != tuple(plan.frame):
        _fail(model, ObjectOpRefusal.VECTOR_SELECTION_STALE)
        return None
    # B7 drafts 6c (design 9.1): the page's ExtGState capture still holds (identity check, no resolve) and is the table
    # the plan was made under; a raw write that bypassed the revision is refused here, before the draft opens
    capture = model.vector_page_capture(page_num)
    if capture is None or bytes(capture.digest) != bytes(plan.extgstate_digest):
        logger.info("vector commit refused: the page's ExtGState capture is %s", "gone" if capture is None else "another table than the plan's")
        _fail(model, ObjectOpRefusal.VECTOR_SELECTION_STALE)
        return None
    if len(set(xrefs)) != len(xrefs) or sum(1 for i in range(len(source)) if source.page_xref(i) == page.xref) != 1:
        _fail(model, ObjectOpRefusal.VECTOR_PAGE_UNSUPPORTED)
        return None
    if source_is_encrypted(source):  # not is_encrypted/needs_pass: both go False/clobber the key once authenticated
        _fail(model, ObjectOpRefusal.VECTOR_PAGE_UNSUPPORTED)  # before any rung: an encrypted source never spills
        return None
    edited = [i for i, c in enumerate(plan.new_compressed) if c is not None]
    if not edited or any((plan.new_streams[i] is None) or (plan.planned_digests[i] is None) for i in edited):
        _fail(model, ObjectOpRefusal.VECTOR_NOTHING_EDITABLE)
        return None
    slow = model.vector_last_pass_ms > _SLOW_PASS_MS
    repaired_at_start = _repaired(source)  # a repair from the copy to the outcome check makes every read suspect (U1)
    return _Gate(state, page_num, tuple(xrefs), tuple(edited), slow, repaired_at_start)


def _write_before_image(
    source: fitz.Document, part: Path, live: Path, wanted: dict[str, str], pace: cs.Pacer,
) -> None:
    """The FILE rung's before-image (design 2.5 steps 1-3): the published handle written whole into the reserved
    ``part`` through the D15 chokepoint, copied to the draft's own ``live`` copy (the writer's bytes, the bytes the RAM
    rung's draft opens), then the trailer put back on the file (:func:`_with_trailer_file`)."""
    with _writing("the before-image"):
        doc_bytes.save_private(source, part, garbage=0, no_new_id=1, encryption=fitz.PDF_ENCRYPT_KEEP)
    pace.step()
    with _writing("the draft's copy"):
        doc_bytes.copy_private_file(part, live)
    pace.step()
    _with_trailer_file(part, wanted)
    pace.step()


def _write_after_image(draft: fitz.Document, part: Path, wanted: dict[str, str], pace: cs.Pacer) -> None:
    """The FILE rung's ``after`` (design 2.5 step 5): the verified draft written whole into the reserved ``part``, then
    the same trailer patch."""
    with _writing("the after-image"):
        doc_bytes.save_private(draft, part, garbage=0, no_new_id=1, encryption=fitz.PDF_ENCRYPT_KEEP)
    pace.step()
    _with_trailer_file(part, wanted)
    pace.step()


def _attempt(
    model: PDFModel, plan: VectorPlan, token: int, on_yield: Callable[[int, int], None] | None, lease: Any,
    record: bool, gate: _Gate, baseline: Any, rung: str,
) -> VectorCommitResult:
    """One attempt on one rung, from the published handle (``baseline``) to the publish swap.  Returns the result after
    the publication.  Raises ``_Refused`` (nothing published; an allocation failure ANYWHERE before the swap is
    ``VECTOR_MEMORY``, the RAM rung's restart signal), ``VectorDraftStale`` (admission) or, on the RAM rung, any other
    failure unchanged (the entry's OPERATION_FAILED, as before step v; on FILE it is ``_Refused(OPERATION_FAILED)``, so
    its frames are cleared before the draft's file is closed).  FILE rung (design 2.5): every file is reserved before
    anything is written and released in ``finally``, queued for the retire queue when the attempt did not publish."""
    from model.edit_commands import DocSnapshot, MaintenanceBook, write_document_revision
    from model.vector_paths.history import _drop_cause_frames, _release_spilled, _spill_writer

    outer = sys.exc_info()[1]  # what the caller was handling on entry: never the attempt's to clear (D48 F1)
    source = baseline.source
    page_num, xrefs, edited, slow = gate.page_num, list(gate.xrefs), list(gate.edited), gate.slow
    # every local that may hold a MuPDF object of the draft is cleared in ``finally`` before the draft is closed
    draft: Any = None
    doc: Any = None
    page: Any = None
    prepared: Any = None
    reserved: list[Path] = []
    history: Any = None
    spilled: list[Path] = []  # the spill-before-eviction files (design 2.7), released in ``finally`` by reachability
    published = False
    pace = cs.Pacer(_handlers_apart(on_yield), finals=slow)  # one clock for the whole attempt (D62)
    in_pass = pace if on_yield is not None else None  # a digest pass asks it per object: the pacer alone keeps time
    try:
        try:
            book = MaintenanceBook.capture(model)
            page_state = model.capture_page_state()
            epoch = model.xref_epoch
            wanted_trailer = trailer_entries(source)
            own = cs.vector_page_prestate(source, source[page_num - 1])  # before the first pump (_own_content_moved)
            before: StoredRevision
            if rung == _FILE:
                hist = model.reserve_attempt_file("hist")  # registered BEFORE anything is written (D48 U2)
                reserved.append(hist)
                live = model.reserve_attempt_file("live")
                reserved.append(live)
                with _writing("the before-image"):  # the rename (a write); its hash is a read (PrivateSourceReadError)
                    before = write_document_revision(
                        hist, lambda part: _write_before_image(source, part, live, wanted_trailer, pace),
                        book=book, xref_epoch=epoch, page_state=page_state,
                    )
                pace.step()
                # its own copy, never the history file (design 2.5 step 3); the source is not encrypted (the gate and
                # file_rung_allowed), so the copy needs no password
                draft = _open_by_path(live)
                doc_bytes.carry_name_search(source, draft)
                pace.step()
                exact = _match_source(source, draft, pace)
            else:
                draft, base = doc_bytes.open_isolated_copy_with_bytes(
                    source, model.password_for_handle(source), between=pace.step,
                )
                pace.step()
                exact = _match_source(source, draft, pace)
                pace.step()
                before = DocSnapshot.of(_with_trailer(base, wanted_trailer), book, xref_epoch=epoch, page_state=page_state)
                del base
            pace.step()
            doc = draft
            page = doc[page_num - 1]
            if [int(x) for x in page.get_contents()] != xrefs:
                raise _Refused(ObjectOpRefusal.VECTOR_PAGE_UNSUPPORTED)
            prior = cs.vector_page_prestate(doc, page)
            t0 = cs.digest_table(doc, on_yield=in_pass, yield_every_ms=0, graph=True)
            model.vector_last_pass_ms = t0.elapsed_ms
            if t0.repaired:  # MuPDF rebuilt the xref table during the read: nothing read before it is authoritative
                raise _Refused(ObjectOpRefusal.VECTOR_PAGE_UNSUPPORTED)

            # ---- declare (D16: in place only for a stream the page owns alone on the parsed object graph)
            array_xref = None
            if prior.contents is not None:
                m = _ONE_REF.match(prior.contents)
                if m and xref_object_exact(doc, int(m.group(1))).strip().startswith("["):
                    array_xref = int(m.group(1))
            pace.step()
            exclusive = cs.sole_page_streams(t0, page.xref, [xrefs[i] for i in edited], array_xref)
            pace.step()
            reach0 = cs.other_pages_reach(doc, t0, page.xref)
            pace.step()
            in_place: dict[int, bool] = {}
            retained: dict[int, list[tuple[str, str]]] = {}
            for i in edited:
                x = xrefs[i]
                items = _items(doc, x)
                has_ref = any(_REF.search(v) for k, v in items if k != "/Length") or any(
                    k == "/Length" and _REF.search(v) for k, v in items
                )
                in_place[i] = x in exclusive and not has_ref
                keep = []
                for k, v in items:
                    if k in _DROPPED:
                        continue
                    if not in_place[i] and _REF.search(v):
                        resolved = cs._resolve_scalar(doc, v)
                        if _REF.search(resolved):
                            raise _Refused(ObjectOpRefusal.VECTOR_PAGE_UNSUPPORTED)
                        v = resolved
                    keep.append((k, v))
                retained[i] = keep
            copies = [i for i in edited if not in_place[i]]
            predicted = {i: t0.xref_length + n for n, i in enumerate(copies)}
            targets = {t for _s, t in t0.dangling}
            if any(x in targets for x in predicted.values()):
                raise _Refused(ObjectOpRefusal.VECTOR_PAGE_UNSUPPORTED)
            write_set = cs.WriteSet(
                page.xref, frozenset(xrefs[i] for i in edited if in_place[i]), frozenset(predicted.values())
            )

            # ---- write (the private draft only)
            final: list[int] = list(xrefs)
            for i in edited:
                data = plan.new_compressed[i]
                assert data is not None
                if in_place[i]:
                    target = xrefs[i]
                else:
                    target = doc.get_new_xref()
                    if target != predicted[i]:
                        raise _Refused(ObjectOpRefusal.VECTOR_COMMIT_REJECTED)
                    doc.update_object(target, "<< /Filter /FlateDecode >>")
                    final[i] = target
                doc.update_stream(target, data, compress=False)
                length = doc.xref_get_key(target, "Length")[1]
                body = " ".join(f"{k} {v}" for k, v in retained[i])
                doc.update_object(target, f"<< /Filter /FlateDecode /Length {length} {body} >>")
            if copies:
                gens = {int(a): int(b) for a, b in re.findall(r"(\d+)\s+(\d+)\s+R", prior.contents or "")}
                fresh = set(predicted.values())
                refs = " ".join(f"{x} {0 if x in fresh else gens.get(x, 0)} R" for x in final)
                xref_set_key_exact(doc, page.xref, "Contents", f"[ {refs} ]")

            # ---- verify
            page = doc[page_num - 1]
            now = cs.vector_page_prestate(doc, page)
            if [s.xref for s in now.streams] != final or len(now.streams) != len(prior.streams):
                raise _Refused(ObjectOpRefusal.VECTOR_COMMIT_REJECTED)
            for i, (old, new) in enumerate(zip(prior.streams, now.streams, strict=True)):
                if i in edited:
                    if new.decoded_sha256 != plan.planned_digests[i]:
                        raise _Refused(ObjectOpRefusal.VECTOR_COMMIT_REJECTED)
                    if doc.xref_get_key(new.xref, "Filter") != ("name", "/FlateDecode"):
                        raise _Refused(ObjectOpRefusal.VECTOR_COMMIT_REJECTED)
                    if any(doc.xref_get_key(new.xref, k)[0] != "null" for k in ("DecodeParms", "DL")):
                        raise _Refused(ObjectOpRefusal.VECTOR_COMMIT_REJECTED)
                    keep_old = tuple((k, v) for k, v in old.dictionary if k not in _DROPPED)
                    keep_new = tuple((k, v) for k, v in new.dictionary if k not in _DROPPED)
                    if keep_old != keep_new:
                        raise _Refused(ObjectOpRefusal.VECTOR_COMMIT_REJECTED)
                elif new != old:
                    raise _Refused(ObjectOpRefusal.VECTOR_COMMIT_REJECTED)
            pace.step()
            t1 = cs.digest_table(doc, on_yield=in_pass, yield_every_ms=0, graph=True, reuse=t0)  # D33
            model.vector_last_pass_ms = t1.elapsed_ms
            if t1.repaired or t1.load_errors != t0.load_errors:
                raise _Refused(ObjectOpRefusal.VECTOR_COMMIT_REJECTED)
            if copies:  # each copy is referenced by the edited page alone (the inline /Contents array written above)
                index = cs.referrers(t1)
                if any(index.get(x) != [page.xref] for x in predicted.values()):
                    raise _Refused(ObjectOpRefusal.VECTOR_COMMIT_REJECTED)
            pace.step()
            bad = cs.undeclared(t0, t1, write_set)
            if bad:
                logger.warning("vector commit rejected: undeclared change in xrefs %s", bad[:20])
                raise _Refused(ObjectOpRefusal.VECTOR_COMMIT_REJECTED)
            pace.step()
            # D16 outcome check: what every other page reaches is the same set, holds no written xref, and is unchanged
            reach1 = cs.other_pages_reach(doc, t1, page.xref)
            pace.step()
            written = write_set.stream_xrefs | write_set.new_xrefs
            if reach1 != reach0 or reach1 & written or any(t0.entries.get(x) != t1.entries.get(x) for x in reach1):
                logger.warning("vector commit rejected: another page's content or resources changed")
                raise _Refused(ObjectOpRefusal.VECTOR_COMMIT_REJECTED)
            # ---- the record's images and packed tables: private to this attempt, and long on a large document, so they
            # are made BEFORE the outcome check, which stays the last thing the pump can interrupt (D62)
            command = None
            history = None
            if record:
                from dataclasses import replace

                from model.edit_commands import VectorDeleteCommand

                after: StoredRevision
                if rung == _FILE:
                    hist_after = model.reserve_attempt_file("hist")  # registered BEFORE anything is written
                    reserved.append(hist_after)
                    verified = doc
                    with _writing("the after-image"):
                        after = write_document_revision(
                            hist_after, lambda part: _write_after_image(verified, part, wanted_trailer, pace),
                            book=book, xref_epoch=epoch, page_state=page_state,
                        )
                    del verified
                else:
                    after_data = doc_bytes.serialize_in_memory(doc, garbage=0, no_new_id=1, encryption=fitz.PDF_ENCRYPT_KEEP)
                    pace.step()
                    after = DocSnapshot.of(_with_trailer(after_data, wanted_trailer), book, xref_epoch=epoch, page_state=page_state)
                    del after_data
                pace.step()
                # B7 drafts 6a: the stored tables are packed (no edges) and the sidecar names what was put back; the
                # history step verifies a candidate against them before it publishes (``model.vector_paths.history``)
                digest_before = cs.pack_table(t0)
                pace.step()
                digest_after = cs.pack_table(t1)
                command = VectorDeleteCommand(
                    model, _COMMANDS[plan.kind][0], [page_num], before, after, _COMMANDS[plan.kind][1],
                    digest_before=digest_before, digest_after=digest_after,
                    exact_before=replace(exact, xref_length=t0.xref_length),
                    exact_after=replace(exact, xref_length=t1.xref_length),
                )

            # The outcome against the PUBLISHED handle (the digest ignores /Length and /ID, D23): the last yields
            mismatches = _source_mismatches(source, doc, page.xref, write_set.stream_xrefs, write_set.new_xrefs, pace)
            if not mismatches and _own_content_moved(source, page_num, own, plan):
                mismatches = ["the edited page's own content"]
            if mismatches or _repaired(source) != gate.repaired_at_start:
                logger.warning("vector commit rejected: the draft differs from the published document: %s", mismatches[:20])
                raise _Refused(ObjectOpRefusal.VECTOR_COMMIT_REJECTED)

            # A4: verified as written; only now the page's OCR layer lets go of the streams the delete replaced (it
            # names the base content, so they would stay in the saved file).  The record keeps the verified image.
            ocr_history.settle_draft(model, doc, page_num - 1)

            # ---- prepare history and index privately, then the one swap: nothing below yields
            if command is not None:
                history = model.command_manager.prepare_record(
                    command, lease, spill=_spill_writer(model, baseline.session_id, spilled),
                )
            from model.vector_paths import index as vector_queries

            if hasattr(plan.derived, "paths"):
                vector_queries.warm(plan.derived)  # the first click after the delete pays no array build
            prepared = PreparedDraft(
                baseline.session_id, source, baseline.generation, baseline.revision, token, page_num, draft,
                plan.derived, history,
            )
            model._publish_candidate(prepared, lease)
            published = True
            model.last_object_op_refusal = None
            return VectorCommitResult(before, t0, t1, command)
        except (_Refused, VectorDraftStale):
            raise
        except Exception as exc:
            if published or (draft is not None and model.doc is draft):
                raise  # after the swap: published and complete, never a refusal (D25)
            if is_out_of_memory(exc):  # MemoryError or MuPDF's native allocation failure (probe P-1), anywhere
                raise _Refused(ObjectOpRefusal.VECTOR_MEMORY) from exc
            if rung == _FILE:
                logger.exception("vector delete refused on the FILE rung")
                raise _Refused(ObjectOpRefusal.OPERATION_FAILED) from exc
            raise
    finally:
        if not published:
            # the refusal's causes keep the finished frames of the passes that failed, and their locals hold MuPDF
            # objects of the draft (a page, the pdf_document wrapper): cleared BEFORE the close, so the close releases
            # the draft's ``live_`` file (design 2.2; Windows will not delete an open file)
            _drop_cause_frames(sys.exc_info()[1], outer)
            doomed = draft if draft is not None and model.doc is not draft else None
            draft = doc = page = prepared = None
            if doomed is not None:
                try:
                    doomed.close()
                except Exception:  # noqa: BLE001 - a private handle nobody else holds
                    logger.debug("closing a refused vector draft failed", exc_info=True)
                del doomed
        for path in reserved:
            # published: the handle keeps its copy by name and the record its files; refused: queued for the entry's
            # sweep (design 2.5 step 6)
            model.release_attempt_file(path, retire=not published)
        _release_spilled(model, spilled, history, published)
