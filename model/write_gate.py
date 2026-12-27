"""Document write gate (card B7 step 1, plans/b7-design-astra.md section 1).  No Qt.

One lease per model while a multi-step write (a vector delete pass, later undo/redo of one) is in flight.  Every
other write entry refuses with WriteGateBusy before it touches anything; an OCR result is queued instead
(plan A: OCR stays out of the undo history, so it must never land between a transaction's capture and its record).
"""

from __future__ import annotations

import functools
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any


class WriteGateBusy(RuntimeError):
    """A write entry was called while another transaction holds the document."""


class TransactionRecoveryFailed(RuntimeError):
    """A transaction could not be put back (or its rollback target is no longer the document it wrote)."""


class Lease:
    """The holder's proof of ownership; a context manager that releases on exit."""

    def __init__(self, gate: DocumentWriteGate, kind: str, session_id: Any) -> None:
        self._gate = gate
        self.published = False  # set by CommandManager.record(cmd, lease=): the history record is the publish
        self.undo_write: Callable[[], None] | None = None  # set by a commit that wrote: puts the document back if it is never published
        self.rebind: list[tuple[int, Any]] = []  # (page, derived index) to install again once the record moved the revision
        self.undo_record: Callable[[], None] | None = None  # set by CommandManager.record: takes the history record back
        # set with undo_record: the commands it would put back on the live stacks; the history-file sweep keeps their
        # files while undo_record is set (B7 drafts 6b, D47 (1) (b))
        self.pending_restore: list[Any] = []
        self.pinned = False  # a pinned lease holds one session: its holder may not switch or close sessions
        self.identity: tuple[Any, ...] | None = None  # (session id, doc id, handle generation) the transaction began on
        self.kind = kind
        self.session_id = session_id

    @property
    def live(self) -> bool:
        return self._gate._lease is self

    def release(self) -> None:
        if self._gate._lease is self:
            self._gate._lease = None
            self._gate.touch()

    def __enter__(self) -> Lease:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.release()


class DocumentWriteGate:
    def __init__(self) -> None:
        self._lease: Lease | None = None
        # the leases of the gated calls running right now, innermost last: a gated call made from inside one (a
        # PDFModel method calling its pdf_object_ops free function, open_pdf calling the watermark open hook) is
        # admitted with the enclosing call's lease, so the holder's own nested writes pass and nobody else's do.
        self._admitted: list[Lease | None] = []
        # Bumped when a gated write starts and when it ends: how many gated calls ran.  Caches key on write_epoch.
        self.admissions = 0
        # "The document content may have changed": moves on every admission (entry and exit), lease begin and
        # release, CommandManager execute / record / undo / redo, an edit_count write and a handle swap.  It only
        # ever grows, so a cache keyed on it (the render copy, PDFModel.cached_isolated_copy) can never see an old
        # value again, and a write that moves no revision still retires it (doc-mutation-gate proposal 4.1).
        self.write_epoch = 0
        # Run before every write is let in (``PDFModel._before_write``): what must be true of the handle before an edit
        # exists on it.  It must be cheap when there is nothing to do; a raise refuses the write.
        self.before_write: Callable[[], None] | None = None

    def prepare_write(self) -> None:
        """A write is about to start: a gated entry, a lease or a ``CommandManager`` step.  Reads never come here."""
        if self.before_write is not None:
            self.before_write()

    def touch(self) -> None:
        """Record that the document content may have changed (see ``write_epoch``)."""
        self.write_epoch += 1

    @property
    def active(self) -> bool:
        return self._lease is not None

    @property
    def lease(self) -> Lease | None:
        """The live lease (read-only; the history-file sweep reads its pending restore, D47 (1))."""
        return self._lease

    @property
    def kind(self) -> str | None:
        return None if self._lease is None else self._lease.kind

    @property
    def drafting(self) -> bool:
        """A vector delete / undo / redo holds the document and has not swapped yet: it compares its private draft with
        the published handle between pumps, so nothing may write that handle, not even a write that is put back (D62)."""
        lease = self._lease
        return lease is not None and lease.kind.startswith("vector") and not lease.published

    @property
    def session_id(self) -> Any:
        return None if self._lease is None else self._lease.session_id

    def begin(self, kind: str, session_id: Any = None, *, holder_prepares: bool = False) -> Lease:
        """``holder_prepares``: the holder does the work of ``prepare_write`` itself, in steps, before it writes (the
        vector delete, which must let the window repaint: ``commit_delete``)."""
        if self._lease is not None:
            raise WriteGateBusy(f"document is busy: {self._lease.kind}")
        if not holder_prepares:
            self.prepare_write()
        self._lease = Lease(self, kind, session_id)
        self.touch()
        return self._lease

    def holds(self, lease: Lease | None) -> bool:
        return lease is not None and self._lease is lease

    def check(self, lease: Lease | None = None) -> None:
        """Pass when free, or when the given lease is the live one (the holder's own calls)."""
        if lease is not None and self._lease is not lease:
            raise WriteGateBusy("the lease is not the live one")  # released, or issued by another gate
        if self._lease is not None and self._lease is not lease:
            raise WriteGateBusy(f"document is busy: {self._lease.kind}")


@dataclass(frozen=True)
class Applied:
    count: int


@dataclass(frozen=True)
class Deferred:
    queued: int


@dataclass(frozen=True)
class Stale:
    reason: str


# Every PDFModel method that writes the document through a public entry.  Wrapped by install(); the
# inventory test (test_vector_write_gate.py) fails when a method that bumps edit_count is in neither table.
GATED_MODEL_METHODS: tuple[str, ...] = (
    "insert_blank_page",
    "insert_pages_from_file",
    "delete_pages",
    "rotate_pages",
    "straighten_page",
    "move_page",
    "set_editable_metadata",
    "set_toc",
    "apply_pending_redactions",
    "apply_ocr_spans",
    "clear_ocr_layer",
    "rewrite_ocr_text",
    "add_textbox",
    "add_image_object",
    "edit_text",
    "set_paragraph_line_spacing",
    "move_object",
    "resize_object",
    "rotate_object",
    "delete_object",
    "delete_objects_atomic",
    "replace_active_document_from_snapshot",
    "save_as",
    "save_session_as",
    "open_pdf",
    "close",
    "close_session",
    "close_all_sessions",
    "import_session_transfer",
    "activate_session",  # G1: the active session never changes inside a transaction
)

# Entries that change which session is active or end one: a pinned lease may not call them even with itself as the lease.
SESSION_CHANGING = frozenset(
    {"activate_session", "open_pdf", "close", "close_session", "close_all_sessions", "import_session_transfer"}
)

# Gated entries that are no write of the active document by themselves, so they do not call ``prepare_write``: the session
# changes, the open hook, which writes only when it takes ink back (``WatermarkTool.on_session_open`` settles the table then), and
# the saves with the page cleaning they start with (``apply_pending_redactions`` cleans the pages of earlier edits): every
# edit they write out came through an entry that prepared, and without one there is nothing to lose (a save back onto the
# open file prepares by itself, before it decides whether it may append).
NO_WRITE_YET = SESSION_CHANGING | {"on_session_open", "save_as", "save_session_as", "apply_pending_redactions"}

# edit_count bumpers that are not entries of their own (name -> why).
NOT_A_WRITE_ENTRY: dict[str, str] = {
    "compose_merged_document": "builds a NEW document; the live one is only read",
    "compose_merged_document_with_origins": "builds a NEW document; the live one is only read",
    "export_pages": "writes a copy file; the live document is not changed",
    "save_external_document": "saves a document the caller owns (not the live handle)",
    "write_pruned_live_copy": "writes a copy file; the live document is not changed",
    "build_pdf_audit_report": "read-only report",
    "build_preview_insert_css": "pure string builder",
    "capture_optimize_source": "reads the live document into bytes",
    "get_object_info_at_point": "read-only hit test",
    "has_ocr_layer": "reads whether the page has managed OCR text",
    "ocr_text_at": "read-only hit test of the managed OCR text",
    "paragraph_line_spacing": "reads the text index and the paragraph's fonts; set_paragraph_line_spacing is the writer",
    "refresh_structural_indexes": "rebuilds derived indexes, not document content",
    "save_optimized_copy": "writes a copy file from a snapshot",
    "save_optimized_copy_from_snapshot": "writes a copy file from a snapshot",
    "commit_vector_plan": "takes its own lease (see write_transaction)",
    "record_vector_delete": "takes its own lease through write_transaction; writes a private draft, one publish swap",
    "write_transaction": "takes its own lease and invokes the guarded OCR drain after release",
    "submit_ocr_page": "queues the result and delegates writes to drain_pending_ocr",
    "drain_pending_ocr": "waits for an idle gate, then takes its own lease for each OCR write",
    "doc": "property: the live handle accessor (retires dead handles), not a writer",
    # G1 (doc-mutation-gate proposal): the widened mutator list reaches the watermark tool's two save-side hooks.
    "prepare_derived_document": "bakes into a NEW derived document the caller built; the live one is not touched",
    "prepare_doc_for_save": "runs inside the gated save entries on the document they hand it (the live handle only there); "
    "watched by the write-effect guard (scripts/pytest_write_guard.py)",
}


# model/pdf_object_ops.py free functions (model first) that write the document; gated where they are defined, so a
# direct call refuses as the PDFModel method does.  The inventory test lists every public model-first function there.
GATED_FREE_FUNCTIONS: tuple[str, ...] = (
    "add_image_object",
    "add_textbox",
    "sync_textbox_markers_after_text_edit",
    "move_object",
    "rotate_object",
    "resize_object",
    "delete_object",
    "delete_objects_atomic",
)
FREE_NOT_A_WRITE: dict[str, str] = {
    "get_object_info_at_point": "read-only hit test",
    "textbox_page_words": "reads the page words",
}

# ToolManager extensions that write the document (class name -> methods); their gate is model.write_gate.
GATED_TOOL_METHODS: dict[str, tuple[str, ...]] = {
    "AnnotationTool": (
        "add_highlight",
        "add_underline",
        "add_strikeout",
        "add_rect",
        "add_annotation",
        "update_annotation",
        "move_annotation",
        "delete_annotation",
        "toggle_annotations_visibility",
    ),
    # on_session_open strips the saved watermark ink from the document it is given (activation gate, Astra r3)
    "WatermarkTool": ("add_watermark", "remove_watermark", "update_watermark", "on_session_open"),
}


@contextmanager
def write_scope(gate: Any, name: str, lease: Lease | None = None) -> Iterator[None]:
    """One gated write: refused before anything is touched while another transaction holds the document, and calls made
    inside are admitted with its lease.  For a writer that is no method (``model.ocr_history``)."""
    if not isinstance(gate, DocumentWriteGate):
        yield
        return
    if lease is None and gate._admitted:
        lease = gate._admitted[-1]  # nested in a gated call: that call's lease
    gate.check(lease)
    if lease is not None and lease.pinned and name in SESSION_CHANGING:
        raise WriteGateBusy(f"a {lease.kind} transaction is pinned to its session")
    if name not in NO_WRITE_YET:
        gate.prepare_write()
    gate._admitted.append(lease)
    gate.admissions += 1
    gate.touch()
    try:
        yield
    finally:
        gate.admissions += 1
        gate.touch()
        gate._admitted.pop()


def gated(fn: Any) -> Any:
    @functools.wraps(fn)
    def wrapper(self: Any, *args: Any, **kwargs: Any) -> Any:
        lease = kwargs.pop("write_lease", None)
        gate = getattr(self, "write_gate", None) or getattr(getattr(self, "_model", None), "write_gate", None)
        with write_scope(gate, fn.__name__, lease):
            return fn(self, *args, **kwargs)

    wrapper.__write_gated__ = True  # type: ignore[attr-defined]
    return wrapper


def gated_free(fn: Any) -> Any:
    """For a free function whose first argument is the model."""

    @functools.wraps(fn)
    def wrapper(model: Any, *args: Any, **kwargs: Any) -> Any:
        lease = kwargs.pop("write_lease", None)
        with write_scope(getattr(model, "write_gate", None), fn.__name__, lease):
            return fn(model, *args, **kwargs)

    wrapper.__write_gated__ = True  # type: ignore[attr-defined]
    return wrapper


def install_free(namespace: dict[str, Any]) -> None:
    for name in GATED_FREE_FUNCTIONS:
        namespace[name] = gated_free(namespace[name])


def install_tools(classes: dict[str, type]) -> None:
    for cls_name, names in GATED_TOOL_METHODS.items():
        for name in names:
            setattr(classes[cls_name], name, gated(getattr(classes[cls_name], name)))


def install(cls: type) -> None:
    for name in GATED_MODEL_METHODS:
        setattr(cls, name, gated(getattr(cls, name)))
