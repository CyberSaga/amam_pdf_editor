"""B7 drafts 6a: Undo/Redo of a vector delete, verified on a private candidate before publication.

plans/b7-drafts-6a-design.md section 2.3 (B-lite).  ``step_verified_history`` runs on the GUI thread inside a pinned
``write_transaction("vector_undo" | "vector_redo")``: open a private candidate from the stored snapshot
(``candidate_from``, the seam 6b's temp-file rung goes behind), put back what the full write normalised with the
command's sidecar (``commit._apply_exactness``, the helper delete uses), verify the candidate against the stored
packed digest table and the sidecar (pumped through ``on_yield``), pad to the reserved floor, prepare the history step
and the maintenance book privately, then ONE swap (``PDFModel._publish_candidate``, shared with delete) publishes
document, history and bookkeeping together.  A refusal anywhere before the swap closes the candidate and changes
nothing: no latch (nothing was published), no revision bump, the command stays on its stack.  Model layer: no Qt.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import fitz

from model.doc_bytes import is_out_of_memory
from model.object_op_refusal import ObjectOpRefusal
from model.vector_paths import commit as commit_module
from model.vector_paths import commit_state as cs

if TYPE_CHECKING:
    from model.edit_commands import StoredRevision
    from model.pdf_model import PDFModel

logger = logging.getLogger(__name__)

# Work between two pumps of a history step's verification (digest pass and sidecar check alike, I-9).  Tests set 0.
HISTORY_YIELD_MS = 50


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


def candidate_from(model: PDFModel, revision: StoredRevision | bytes) -> fitz.Document:
    """The private candidate of a stored boundary (RAM).  6b adds the temp-file rung behind this seam (D19); until
    then a non-RAM revision raises ``TypeError`` before anything is opened (an unreadable step, design 2.1)."""
    from model.edit_commands import ram_bytes_of

    doc = fitz.open("pdf", ram_bytes_of(revision))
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

    with model.write_transaction(f"vector_{direction}", on_published=notify) as lease:
        _verify_and_publish(model, manager, cmd, direction, on_yield, lease)


def _verify_and_publish(
    model: PDFModel, manager: Any, cmd: Any, direction: str, on_yield: Callable[[int, int], None] | None, lease: Any,
) -> None:
    from model.edit_commands import HistoryOwnerMismatch, HistoryStepRefused, HistoryStepStale, MaintenanceBook

    undo = direction == "undo"
    boundary = cmd._before_bytes if undo else cmd._after_bytes  # a StoredRevision: opened only by candidate_from
    stored = cmd.vector_digest_before if undo else cmd.vector_digest_after
    exact = cmd.exact_before if undo else cmd.exact_after
    # the base the step is decided against (2.3 step 2); nothing is assigned on the model before the swap
    session_id, source = model.get_active_session_id(), model.doc
    generation, revision = model.handle_generation, model.content_revision
    yield_ms = HISTORY_YIELD_MS
    candidate: fitz.Document | None = None
    published = False
    try:
        try:
            candidate = candidate_from(model, boundary)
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
        try:
            history = manager.prepare_step(direction)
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
            session_id, source, generation, revision, candidate, history,
            epoch if isinstance(epoch, int) and not isinstance(epoch, bool) else None,
            computed, page_state if isinstance(page_state, dict) else None,
            list(cmd._index_pages or cmd._affected_pages), cmd, elapsed,
        )
        model._publish_candidate(prepared, lease)  # admission (HistoryStepStale), swap, guarded after-swap duties
        published = True
    finally:
        if not published and candidate is not None and model.doc is not candidate:
            try:
                candidate.close()
            except Exception:  # noqa: BLE001 - a private handle nobody else holds
                logger.debug("closing a refused history candidate failed", exc_info=True)
