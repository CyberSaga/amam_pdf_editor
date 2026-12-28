"""B7 drafts 6a: Undo/Redo of a vector delete, verified on a private candidate before publication.

plans/b7-drafts-6a-design.md section 2.3 (B-lite).  ``step_verified_history`` runs on the GUI thread inside a pinned
``write_transaction("vector_undo" | "vector_redo")``: open a private candidate from the stored snapshot
(``candidate_from``, the seam 6b's temp-file rung goes behind), put back what the full write normalised with the
command's sidecar (``commit._apply_exactness``, the helper delete uses), verify the candidate against the stored
packed digest table and the sidecar (pumped through ``on_yield``), pad to the reserved floor, prepare the history step
and the maintenance book privately, then ONE swap (``PDFModel._publish_candidate``, shared with delete) publishes
document, history and bookkeeping together.  A refusal anywhere before the swap closes the candidate and changes
nothing: no latch (nothing was published), no revision bump, the command stays on its stack.  Model layer: no Qt.

B7 drafts 6b step (iv) (plans/b7-drafts-6b-design.md rev 3, 2.3, 2.6): the storage ladder's two rungs.  A RAM boundary
is tried on the RAM rung first (opened from its bytes); an allocation failure ANYWHERE in that attempt (the open, the
fix-up, the digest and exactness passes, the history move, the book) discards the attempt whole and restarts it ONCE on
the FILE rung (the bytes written to a private ``live_`` copy, opened by path), after the baseline the RAM attempt was
decided against is checked again (STALE on any change: ``on_yield`` pumps).  The FILE rung is refused (MEMORY) when
``PDFModel.file_rung_allowed`` says no (tainted, encrypted, fallback temp dir); an allocation failure on it is MEMORY, a
write of its own copy that fails for storage is DISK; there is no third attempt.  A FILE boundary (``FileRevision``) is
checked (existence, size, hash: UNREADABLE on any mismatch), copied to its own ``live_`` copy and opened by path.  After a
RAM failure the session is latched to the FILE rung (sticky, only while that rung is allowed; a storage failure clears
it).  A refused attempt's ``live_`` copy is queued to the retire queue in the attempt's ``finally`` and swept by the
step's outermost entry once the attempt's frame has returned (Windows keeps a file open while a handle lives).
"""

from __future__ import annotations

import logging
import os
import sys
import traceback
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

import fitz

from model import doc_bytes, ocr_history
from model.doc_bytes import is_out_of_memory
from model.object_op_refusal import ObjectOpRefusal
from model.vector_paths import commit as commit_module
from model.vector_paths import commit_state as cs

if TYPE_CHECKING:
    from model.edit_commands import HistoryStepRefused, SpillWriter, StoredRevision
    from model.pdf_model import PDFModel

logger = logging.getLogger(__name__)

# Work between two pumps of a history step's verification (digest pass and sidecar check alike, I-9).  Tests set 0.
HISTORY_YIELD_MS = 50

_RAM = "ram"
_FILE = "file"
# The RAM rung's answer when it ran out of memory (design 2.3, B-5): returned, never raised, so the FILE attempt starts
# after the ``except`` clause ended and no traceback of the RAM attempt is alive while the FILE attempt runs.
_RESTART = object()


@dataclass(frozen=True)
class PreparedHistoryStep:
    """Everything one history swap installs, and the published state it was verified against."""

    session_id: Any
    source: fitz.Document
    generation: int
    revision: tuple[int, int]
    draft: fitz.Document  # the verified candidate
    history: Any  # edit_commands.PreparedHistory
    xref_epoch: int | None
    book: tuple[list, set] | None  # MaintenanceBook.compute(...) of the snapshot's book
    page_state: dict | None
    affected_pages: list[int]
    command: Any
    elapsed_ms: float


@dataclass(frozen=True, eq=False)
class _Baseline:
    """The published state a step is decided against, captured ONCE before its first attempt (design 2.3, B-5): the
    FILE attempt compares it instead of re-sampling ``model.doc`` (which could publish over a change the RAM attempt's
    pump let in), and the publication's admission checks the same values."""

    session_id: Any
    source: Any
    generation: int
    revision: tuple[int, int]
    history_revision: int

    @classmethod
    def capture(cls, model: PDFModel, manager: Any) -> _Baseline:
        return cls(
            model.get_active_session_id(), model.doc, model.handle_generation, model.content_revision,
            manager.revision,
        )

    def holds(self, model: PDFModel, manager: Any) -> bool:
        return (
            model.get_active_session_id() == self.session_id
            and model.doc is self.source
            and model.handle_generation == self.generation
            and model.content_revision == self.revision
            and manager.revision == self.history_revision
        )


def _refused(reason: ObjectOpRefusal, detail: str) -> HistoryStepRefused:
    from model.edit_commands import HistoryStepRefused

    return HistoryStepRefused(reason, detail)


def _write_refusal(exc: BaseException, what: str) -> HistoryStepRefused:
    """The refusal of a failed write of the attempt's OWN private file (the only place the storage classifier is
    asked, design 2.8)."""
    if is_out_of_memory(exc):
        return _refused(ObjectOpRefusal.VECTOR_HISTORY_MEMORY, f"{what}: out of memory")
    if doc_bytes.is_storage_failure(exc):
        logger.warning("vector history step refused: writing %s failed: %s", what, exc)
        return _refused(ObjectOpRefusal.VECTOR_HISTORY_DISK, f"{what}: {exc}")
    logger.warning("vector history step refused: writing %s failed: %s", what, exc)
    return _refused(ObjectOpRefusal.VECTOR_HISTORY_UNREADABLE, f"{what}: {exc}")


def _open_by_path(path: Path) -> fitz.Document:
    """The FILE rung's one open: the candidate's own copy, by path (D19), the type named (the name could be ``.part``)."""
    return fitz.open(str(path), filetype="pdf")


def _copy_checked(revision: StoredRevision, live_path: Path) -> None:
    """A FILE revision's file, checked (existence, size, hash) and copied to ``live_path`` (design 2.6).  Existence,
    size and hash are decided BEFORE the storage classifier is asked about the copy (D46 c: a missing file is an
    ``OSError`` too); a mismatch or a missing file is UNREADABLE, never a repair."""
    unreadable = ObjectOpRefusal.VECTOR_HISTORY_UNREADABLE
    assert revision.file_path is not None
    source = Path(revision.file_path)
    try:
        size = os.stat(source).st_size
    except OSError as exc:  # missing or unreadable: the stored step is gone, not a full disk
        logger.warning("vector history step refused: the stored step's file cannot be read: %s", exc)
        raise _refused(unreadable, f"the stored step's file cannot be read: {exc}") from exc
    if size != revision.size:
        logger.warning("vector history step refused: the stored step's file has %d bytes, not %d", size, revision.size)
        raise _refused(unreadable, f"size {size} != {revision.size}")
    try:
        actual = doc_bytes.hash_private_file(source)
    except Exception as exc:  # noqa: BLE001 - reading the stored step failed: a refusal, never a crash
        if is_out_of_memory(exc):
            raise _refused(ObjectOpRefusal.VECTOR_HISTORY_MEMORY, "hashing the stored step") from exc
        logger.warning("vector history step refused: the stored step's file cannot be read: %s", exc)
        raise _refused(unreadable, f"hashing the stored step: {exc}") from exc
    if actual != (revision.size, revision.content_hash()):
        logger.warning("vector history step refused: the stored step's file does not match its hash")
        raise _refused(unreadable, "the stored step's file does not match its hash")
    try:
        doc_bytes.copy_private_file(source, live_path)
    except doc_bytes.PrivateSourceReadError as exc:  # the stored file, not our disk: never the storage classifier
        logger.warning("vector history step refused: the stored step's file cannot be read: %s", exc)
        raise _refused(unreadable, f"copying the stored step: {exc}") from exc
    except Exception as exc:  # noqa: BLE001
        if not source.exists():
            raise _refused(unreadable, "the stored step's file disappeared") from exc
        raise _write_refusal(exc, "the candidate copy") from exc


def candidate_from(
    model: PDFModel, revision: StoredRevision | bytes, *, live_path: Path | None = None,
) -> fitz.Document:
    """The private candidate of a stored boundary.

    RAM rung (``live_path`` None): a RAM revision opened from its bytes.  FILE rung (``live_path``: a fresh
    ``live_<uuid>.pdf`` the caller reserved with ``PDFModel.reserve_attempt_file``): a RAM revision's bytes are written
    there through ``doc_bytes.write_private_bytes``, a FILE revision is checked and copied there (:func:`_copy_checked`);
    either is opened BY PATH.  The FILE rung's own refusals raise ``HistoryStepRefused`` (UNREADABLE, DISK, MEMORY);
    any other failure propagates for the caller to classify.  A non-RAM revision with no file, or offered on the RAM
    rung, raises ``TypeError`` before anything is opened (design 2.1)."""
    from model.edit_commands import StoredRevision, ram_bytes_of

    if isinstance(revision, StoredRevision) and not revision.is_ram:
        if revision.file_path is None or live_path is None:
            raise TypeError(f"{type(revision).__name__} opens on the FILE rung only, from its file")
        _copy_checked(revision, live_path)
        doc = _open_by_path(live_path)
    elif live_path is None:
        doc = fitz.open("pdf", ram_bytes_of(revision))
    else:
        data = ram_bytes_of(revision)
        try:
            doc_bytes.write_private_bytes(data, live_path)
        except Exception as exc:  # noqa: BLE001
            raise _write_refusal(exc, "the candidate copy") from exc
        del data
        doc = _open_by_path(live_path)
    try:
        return model._reauthenticate_if_needed(doc)
    except BaseException:  # the handle is private: close it now, not at GC (6a Carbon slice review 6)
        doc.close()
        raise


def step_verified_history(
    model: PDFModel, manager: Any, cmd: Any, direction: str,
    on_yield: Callable[[int, int], None] | None, on_published: Callable[[Any], None] | None,
) -> None:
    """The verified Undo (``direction="undo"``) or Redo of ``cmd`` (a ``VectorDeleteCommand``).  Returns after the
    publication; raises ``HistoryStepRefused`` (nothing changed), ``HistoryOwnerMismatch`` (D24, nothing read) or
    ``WriteGateBusy`` (nothing read).  Nothing raised after the swap reaches the caller (I-14)."""
    from model.edit_commands import HistoryStepStale

    manager._check_owner(cmd)  # D24, before anything is read
    stack = manager._undo_stack if direction == "undo" else manager._redo_stack
    if direction not in ("undo", "redo") or not stack or stack[-1] is not cmd:
        raise HistoryStepStale("the command is not the top of its stack")
    if not model.doc:
        raise HistoryStepStale("no open document")

    def notify() -> None:  # write_transaction's on_published takes no arguments; a raise here is logged (2.3 step 12)
        if on_published is None:
            return
        try:
            on_published(cmd)
        except Exception:  # noqa: BLE001 - published and complete: a failed refresh is never a modal
            logger.exception("the refresh after a verified %s failed", direction)

    try:
        with model.write_transaction(f"vector_{direction}", on_published=notify) as lease:
            _verify_and_publish(model, manager, cmd, direction, on_yield, lease)
    finally:
        # the outermost entry, after every attempt's frame has returned: a refused attempt queued its live_ copy
        # (design 2.2: one collection for a page cycle that still holds the handle, Windows)
        _sweep_refused_copies(model)


def _spill_writer(model: PDFModel, session_id: Any, spilled: list[Path]) -> SpillWriter | None:
    """The writer an attempt hands to ``prepare_record`` / ``prepare_step`` for the spill before eviction (design 2.7),
    or None when the session may not spill (``PDFModel.file_rung_allowed``: tainted, encrypted, fallback temp dir; the
    command stays in RAM and today's eviction rule applies).  Each call reserves a fresh ``hist_`` file BEFORE anything
    is written (D48 U2: the sweep keeps it until the attempt releases it) and records it in ``spilled`` first, so the
    attempt's ``finally`` releases it whatever is raised afterwards (:func:`_release_spilled`); the revision keeps the
    RAM boundary's content and metadata.  Failures propagate for the manager to classify."""
    if not model.file_rung_allowed(session_id):
        return None

    def spill(revision: StoredRevision | bytes) -> StoredRevision:
        from model.edit_commands import ram_bytes_of, write_file_revision

        path = model.reserve_attempt_file("hist")
        spilled.append(path)
        return write_file_revision(
            path, ram_bytes_of(revision), book=getattr(revision, "book", None),
            xref_epoch=getattr(revision, "xref_epoch", None), page_state=getattr(revision, "page_state", None),
        )

    return spill


def _release_spilled(model: PDFModel, spilled: list[Path], history: Any, published: bool) -> None:
    """End the attempt's hold on its spill files: a file the published history reaches stays (reachability decides
    from now on); every other one (the attempt was refused, a spill failed half-way, or dedup shared an equal FILE
    neighbour instead) is queued to the retire queue now, for the entry's sweep."""
    from model.edit_commands import EditCommand, stored_file_paths_of

    keep: set[str] = set()
    if published and history is not None:
        marker = history.saved_marker
        commands = [*history.undo, *history.redo, *([marker] if isinstance(marker, EditCommand) else [])]
        keep = {os.path.normcase(path.name) for path in stored_file_paths_of(commands)}
    for path in spilled:
        model.release_attempt_file(path, retire=os.path.normcase(path.name) not in keep)


def _sweep_refused_copies(model: PDFModel) -> None:
    if not getattr(model, "_retired_live_copies", None):
        return
    try:
        model._sweep_retired_live_copies(collect=True)
    except Exception:  # noqa: BLE001 - the sweep only frees disk; the next one retries
        logger.warning("sweeping a refused history attempt's copy failed", exc_info=True)


def _verify_and_publish(
    model: PDFModel, manager: Any, cmd: Any, direction: str, on_yield: Callable[[int, int], None] | None, lease: Any,
) -> None:
    """The rung choice (design 2.3): a FILE boundary has one rung; a RAM boundary tries RAM first unless the session
    is latched to FILE, and restarts once on FILE after an allocation failure."""
    from model.edit_commands import HistoryStepRefused, HistoryStepStale, StoredRevision

    # a StoredRevision: opened only by candidate_from
    boundary = cmd._before_bytes if direction == "undo" else cmd._after_bytes
    baseline = _Baseline.capture(model, manager)  # ONCE, before the first attempt (B-5)
    session_id = baseline.session_id
    if not (isinstance(boundary, StoredRevision) and not boundary.is_ram):
        if not (model.file_rung_latched(session_id) and model.file_rung_allowed(session_id)):
            if _ram_rung(model, manager, cmd, direction, boundary, on_yield, lease, baseline) is not _RESTART:
                return
            if not model.file_rung_allowed(session_id):
                # the session may not spill (tainted, encrypted, fallback temp dir): MEMORY, and no latch (B-7), so
                # the next step tries RAM again
                logger.warning("vector %s refused: out of memory, and the FILE rung is not allowed here", direction)
                raise HistoryStepRefused(ObjectOpRefusal.VECTOR_HISTORY_MEMORY, "RAM rung out of memory; FILE refused")
            model.set_file_rung_latch(session_id, True)  # sticky until the session closes (design 2.3)
            if not baseline.holds(model, manager):
                raise HistoryStepStale("the published document or the history changed during the RAM attempt")
            logger.info("vector %s: out of memory on the RAM rung; restarting on the FILE rung", direction)
    try:
        _attempt(model, manager, cmd, direction, boundary, on_yield, lease, baseline, _FILE)
    except HistoryStepRefused as refusal:
        if refusal.reason == ObjectOpRefusal.VECTOR_HISTORY_DISK:
            model.set_file_rung_latch(session_id, False)  # the disk failed: RAM first again (design 2.3)
        if refusal.reason == ObjectOpRefusal.VECTOR_HISTORY_MEMORY:
            logger.warning(
                "vector %s refused: out of memory on the FILE rung (%s): %s",
                direction, refusal, doc_bytes.describe_error(refusal.__cause__),
            )
        raise


def _ram_rung(
    model: PDFModel, manager: Any, cmd: Any, direction: str, boundary: Any,
    on_yield: Callable[[int, int], None] | None, lease: Any, baseline: _Baseline,
) -> object | None:
    """The RAM attempt: ``None`` when it published, :data:`_RESTART` when it ran out of memory; every other refusal
    propagates.  The exhausted attempt's frames are cleared, so nothing of it is alive while FILE runs."""
    from model.edit_commands import HistoryStepRefused

    outer = sys.exc_info()[1]  # what the caller was handling on entry: never the attempt's to clear (F1)
    try:
        _attempt(model, manager, cmd, direction, boundary, on_yield, lease, baseline, _RAM)
    except HistoryStepRefused as refusal:
        if type(refusal) is not HistoryStepRefused or refusal.reason != ObjectOpRefusal.VECTOR_HISTORY_MEMORY:
            raise
        logger.info(
            "vector %s: the RAM rung ran out of memory (%s): %s",
            direction, refusal, doc_bytes.describe_error(refusal.__cause__),
        )
        _drop_frames(refusal, outer)
    else:
        return None
    return _RESTART


def _drop_frames(exc: BaseException, outer: BaseException | None = None) -> None:
    """Clear the locals of every finished frame an exception chain's tracebacks hold, and drop the tracebacks.

    ``outer`` is the exception the CALLER was already handling when the step was entered: a raise inside the attempt
    chains to it through ``__context__``, but it is not the attempt's to clear (review 12-20, F1): the walk neither
    clears it nor descends into it."""
    pending: list[BaseException | None] = [exc]
    seen: set[int] = set() if outer is None else {id(outer)}
    while pending:
        current = pending.pop()
        if current is None or id(current) in seen:
            continue
        seen.add(id(current))
        if current.__traceback__ is not None:
            traceback.clear_frames(current.__traceback__)
            current.__traceback__ = None
        pending += [current.__cause__, current.__context__]


def _drop_cause_frames(exc: BaseException | None, outer: BaseException | None = None) -> None:
    """:func:`_drop_frames` for what caused ``exc`` (its ``__cause__`` / ``__context__`` chain), leaving ``exc``'s own
    traceback alone: ``exc`` is still propagating to the caller, which reports it."""
    if exc is None:
        return
    for cause in (exc.__cause__, exc.__context__):
        if cause is not None and cause is not exc:
            _drop_frames(cause, outer)


def _attempt(
    model: PDFModel, manager: Any, cmd: Any, direction: str, boundary: Any,
    on_yield: Callable[[int, int], None] | None, lease: Any, baseline: _Baseline, rung: str,
) -> None:
    """One attempt on one rung, from ``baseline`` to the publish swap.  Raises ``HistoryStepRefused`` (nothing
    changed).  Its ``live_`` copy (FILE rung) is reserved before anything is written and released in ``finally``:
    queued for the retire queue when the attempt did not publish."""
    from model.edit_commands import HistoryOwnerMismatch, HistoryStepRefused, HistoryStepStale, MaintenanceBook

    outer = sys.exc_info()[1]  # what the caller was handling on entry: never the attempt's to clear (F1)
    undo = direction == "undo"
    stored = cmd.vector_digest_before if undo else cmd.vector_digest_after
    exact = cmd.exact_before if undo else cmd.exact_after
    yield_ms = HISTORY_YIELD_MS
    candidate: fitz.Document | None = None
    prepared: PreparedHistoryStep | None = None
    live_path: Path | None = None
    history: Any = None
    spilled: list[Path] = []  # the spill-before-eviction files of a redo (design 2.7), released in ``finally``
    published = False
    try:
        try:
            if rung == _FILE:
                live_path = model.reserve_attempt_file("live")  # registered before anything is written (D47 (1) a)
            candidate = candidate_from(model, boundary, live_path=live_path)
        except HistoryStepRefused:
            raise
        except Exception as exc:  # noqa: BLE001 - an unreadable stored step is a refusal, never a crash
            if is_out_of_memory(exc):  # MemoryError or MuPDF's native allocation failure (probe P-1)
                raise HistoryStepRefused(ObjectOpRefusal.VECTOR_HISTORY_MEMORY, "candidate open") from exc
            logger.warning("vector %s refused: the stored step does not open: %s", direction, exc)
            raise HistoryStepRefused(ObjectOpRefusal.VECTOR_HISTORY_UNREADABLE, str(exc)) from exc
        # (a candidate that stayed locked reads as a digest mismatch; needs_pass is read only where audited)
        if cs._is_repaired(candidate):
            logger.warning("vector %s refused: the stored step reopens repaired", direction)
            raise HistoryStepRefused(ObjectOpRefusal.VECTOR_HISTORY_UNREADABLE, "repaired")
        try:
            commit_module._apply_exactness(candidate, exact)  # I-5: fix the candidate, never loosen the check
            now = cs.digest_table(candidate, on_yield=on_yield, yield_every_ms=yield_ms, graph=False)
            same = not now.repaired and cs.equivalent(cs.pack_table(now), stored)
            differing = [] if same else cs.differing_xrefs(now, stored)
            elapsed = now.elapsed_ms
            del now  # the fresh dict table goes before the sidecar check (peak, design 2.7)
            bad = [] if same else [f"digest (xrefs {differing})"]
            bad += commit_module.exactness_mismatches(candidate, exact, on_yield, yield_ms)
        except Exception as exc:  # noqa: BLE001 - fix-up or check failed on the PRIVATE candidate: a refusal, never
            # the "document may be damaged" modal over a document nobody touched (6a review should-fix 2)
            if is_out_of_memory(exc):
                raise HistoryStepRefused(ObjectOpRefusal.VECTOR_HISTORY_MEMORY, "verification") from exc
            logger.exception("vector %s refused: the stored step could not be verified", direction)
            raise HistoryStepRefused(ObjectOpRefusal.VECTOR_HISTORY_UNREADABLE, f"verification: {exc}") from exc
        if bad:
            logger.warning("vector %s refused before publication: %s", direction, bad[:20])
            raise HistoryStepRefused(ObjectOpRefusal.VECTOR_HISTORY_MISMATCH, "; ".join(bad[:20]))
        model._reserve_xref_numbers(candidate, model.reserved_xref_length)  # still private (the doc setter's padding)
        try:  # A4: verified as stored; only now does the page get the OCR text accepted last (history never rewinds it)
            state, stored_epoch = getattr(boundary, "page_state", None), getattr(boundary, "xref_epoch", None)
            ocr_history.compose(model, candidate, state, stored_epoch, rollback=False)
        except Exception as exc:  # noqa: BLE001 - still private: a refusal, nothing changed
            if is_out_of_memory(exc):
                raise HistoryStepRefused(ObjectOpRefusal.VECTOR_HISTORY_MEMORY, "OCR text") from exc
            logger.exception("vector %s refused: the page's OCR text could not be written", direction)
            raise HistoryStepRefused(ObjectOpRefusal.VECTOR_HISTORY_UNREADABLE, f"OCR text: {exc}") from exc
        try:
            history = manager.prepare_step(direction, spill=_spill_writer(model, baseline.session_id, spilled))
        except HistoryOwnerMismatch:
            raise
        except RuntimeError as exc:  # "nothing to undo/redo": the stack moved since the pre-check
            raise HistoryStepStale(str(exc)) from exc
        except Exception as exc:  # noqa: BLE001 - persistent: not "press again"
            if is_out_of_memory(exc):
                raise HistoryStepRefused(ObjectOpRefusal.VECTOR_HISTORY_MEMORY, "history") from exc
            logger.exception("vector %s refused: the history step could not be prepared", direction)
            raise HistoryStepRefused(ObjectOpRefusal.VECTOR_HISTORY_UNREADABLE, f"history: {exc}") from exc
        book = getattr(boundary, "book", None)
        try:
            computed = book.compute(model) if isinstance(book, MaintenanceBook) else None
        except Exception as exc:  # noqa: BLE001
            if is_out_of_memory(exc):
                raise HistoryStepRefused(ObjectOpRefusal.VECTOR_HISTORY_MEMORY, "bookkeeping") from exc
            logger.exception("vector %s refused: the bookkeeping could not be prepared", direction)
            raise HistoryStepRefused(ObjectOpRefusal.VECTOR_HISTORY_UNREADABLE, f"bookkeeping: {exc}") from exc
        epoch = getattr(boundary, "xref_epoch", None)
        page_state = getattr(boundary, "page_state", None)
        prepared = PreparedHistoryStep(
            baseline.session_id, baseline.source, baseline.generation, baseline.revision, candidate, history,
            epoch if isinstance(epoch, int) and not isinstance(epoch, bool) else None,
            computed, page_state if isinstance(page_state, dict) else None,
            list(cmd._index_pages or cmd._affected_pages), cmd, elapsed,
        )
        model._publish_candidate(prepared, lease)  # admission (HistoryStepStale), swap, guarded after-swap duties
        published = True
    finally:
        if not published:
            # the refusal's causes keep the finished frames of the passes that failed, and their locals hold MuPDF
            # objects of the candidate (a page, the pdf_document wrapper): cleared BEFORE the close, so the close
            # releases the candidate's file (design 2.2; Windows will not delete an open file)
            _drop_cause_frames(sys.exc_info()[1], outer)
        if not published and candidate is not None and model.doc is not candidate:
            # this frame keeps no MuPDF handle past the close (design 2.2): ``prepared.draft`` is the candidate too
            doomed, candidate, prepared = candidate, None, None
            try:
                doomed.close()
            except Exception:  # noqa: BLE001 - a private handle nobody else holds
                logger.debug("closing a refused history candidate failed", exc_info=True)
            del doomed
        if live_path is not None:
            # published: the handle keeps its copy by name from now on; refused: queued for the entry's sweep
            model.release_attempt_file(live_path, retire=not published)
        _release_spilled(model, spilled, history, published)
