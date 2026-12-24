"""The accepted OCR text of a session, independent of Undo / Redo (A4).  Model layer: no Qt.

One rule carries the whole design: **every native writer, fingerprint and history record sees the page without its OCR
layer; the layer accepted last is put back afterwards.**  So Undo and Redo move ordinary edits only, a Tier 0 / Tier 1
patch or a page graph recorded before a recognition still fits after it, and no restore can bring old OCR text back.

* :class:`OcrStore` - per session: which recognition each LOGICAL page holds now (never a page number, never an xref).
* :func:`base_page` - the bracket: layer off, native work, layer on.  Re-entrant.
* :func:`all_or_nothing` - around the brackets of one operation: when the operation succeeded and a layer does not go
  back on, every page of it is taken back.
* :func:`history_step` - bracket and take-back around one ``CommandManager`` step on a page.
* :func:`compose` - for a whole-document restore: the current layers written into the replacement document while it is
  still private (``PDFModel._restore_doc_from_snapshot``, ``vector_paths.history``).
* :func:`settle_draft` - for a vector delete, which edits a private draft with the layer on: the layer must not keep
  the replaced content reachable.
* :func:`revoke` - a redaction removes the text it covers for good: Undo does not bring it back, Redo removes what was
  recognised in between.

Every function here that writes the live document enters the write gate itself (``write_gate.write_scope``): it refuses
while another transaction holds the document, before the first write, whoever calls it.

``model.ocr_layer`` holds the physical format.
"""

from __future__ import annotations

import functools
import logging
import math
from collections.abc import Callable, Iterable, Iterator, Sequence
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

import fitz

from model import ocr_layer
from model.object_op_refusal import ObjectOpRefusal, ObjectOpRefused
from model.ocr_layer import OcrLayer
from model.page_snapshot import restore_page_graph
from model.write_gate import write_scope

if TYPE_CHECKING:
    from model.pdf_model import PDFModel

logger = logging.getLogger(__name__)

Rects = tuple[tuple[float, float, float, float], ...]
_EVERYWHERE = (-math.inf, -math.inf, math.inf, math.inf)


@dataclass
class Revocation:
    """One redaction of an operation that is not recorded yet.  ``rects``: PDF user space, which no later crop or newer
    recognition moves.  ``before``: the layer it cut, to take it back."""

    page_id: int
    rects: Rects
    before: OcrLayer | None
    changed: bool


@dataclass
class OcrStore:
    """The OCR state of one session.  ``layers`` holds a page only once this session accepted, read or cleared one
    there; ``None`` is a cleared page (its text must not come back out of an old snapshot)."""

    page_ids: tuple[int, ...] = ()
    next_id: int = 0
    layers: dict[int, OcrLayer | None] = field(default_factory=dict)
    saved: dict[int, str] = field(default_factory=dict)  # page id -> digest of the layer the file on disk holds
    pending: list[Revocation] = field(default_factory=list)
    # xref epoch -> the longest table seen in it.  An undone command's page graph names objects by numbers that may lie
    # past the end of the restored table; OCR objects must not take them.
    floors: dict[int, int] = field(default_factory=dict)
    identity_lost: bool = False
    open_pages: dict[int, int] = field(default_factory=dict)  # page index -> bracket depth
    stepping: bool = False

    def seed(self, count: int) -> None:
        self.page_ids = tuple(range(self.next_id, self.next_id + count))
        self.next_id += count

    def fit(self, count: int) -> None:
        if len(self.page_ids) == count:
            return
        if self.page_ids:
            logger.error("page list changed without notifying the OCR store (%d -> %d)", len(self.page_ids), count)
            self.identity_lost = self.identity_lost or self.dirty
        self.seed(count)

    @property
    def dirty(self) -> bool:
        return self.identity_lost or any(
            (layer.digest if (layer := self.layers[page_id]) is not None else None) != self.saved.get(page_id)
            for page_id in self.page_ids
            if page_id in self.layers
        )

    def mark_saved(self) -> None:
        self.saved = {page_id: layer.digest for page_id, layer in self.layers.items() if layer is not None}
        self.identity_lost = False

    def restructure(self, origins: Sequence[int | None], old_count: int) -> None:
        from model.tools.watermark_tool import _remap_page_ids  # the one page-identity rule (F17-COH-3)

        self.fit(old_count)
        self.page_ids, self.next_id, copies = _remap_page_ids(self.page_ids, self.next_id, origins)
        for page_id, extra in copies.items():
            if page_id in self.layers:
                self.layers.update(dict.fromkeys(extra, self.layers[page_id]))

    def renew(self, index: int) -> None:
        """The page's content was replaced by another drawing of it (straighten): the text no longer fits."""
        ids = list(self.page_ids)
        ids[index] = self.next_id
        self.next_id += 1
        self.page_ids = tuple(ids)

    def adopt_ids(self, state: object, count: int | None) -> None:
        if isinstance(state, tuple) and (count is None or len(state) == count):
            self.page_ids = state
            self.next_id = max(self.next_id, max(state, default=-1) + 1)
        elif count is not None:
            self.fit(count)

    def take_back(self, mark: int = 0) -> None:
        for entry in reversed(self.pending[mark:]):
            if entry.changed:
                self.layers[entry.page_id] = entry.before
        del self.pending[mark:]

    def take_back_page(self, page_id: int) -> None:
        for entry in reversed([e for e in self.pending if e.page_id == page_id]):
            if entry.changed:
                self.layers[page_id] = entry.before
        self.pending = [e for e in self.pending if e.page_id != page_id]


def _store(model: Any, *, fit: bool = True) -> OcrStore | None:
    """The active session's store.  ``fit``: check it against the live page count (not in the middle of a page-list
    change, which reports itself through ``on_pages_restructured`` when it is done)."""
    tool = getattr(getattr(model, "tools", None), "ocr", None)
    get = getattr(tool, "store", None)
    if get is None or getattr(model, "doc", None) is None:
        return None
    store = get()
    if not isinstance(store, OcrStore):
        return None
    if fit:
        store.fit(len(model.doc))
    return store


def _is_page(doc: Any, page_idx: int) -> bool:
    return bool(doc is not None and doc.is_pdf and 0 <= page_idx < len(doc))


# ------------------------------------------------------------------ the current layer


def _layer_of(store: OcrStore, doc: fitz.Document, page_idx: int) -> OcrLayer | None:
    """The page's current layer.  A layer the file already held is taken over, verified, the first time it matters."""
    page_id = store.page_ids[page_idx]
    if page_id not in store.layers:
        layer = ocr_layer.read(doc, doc.page_xref(page_idx))
        if layer is None:
            return None
        store.layers[page_id] = layer
        store.saved.setdefault(page_id, layer.digest)
    return store.layers[page_id]


def page_layer(model: PDFModel, page_idx: int) -> OcrLayer | None:
    store = _store(model)
    doc = model.doc
    if store is None or doc is None or not _is_page(doc, page_idx):
        return None
    return _layer_of(store, doc, page_idx)


def note_table(model: PDFModel, doc: fitz.Document | None = None) -> None:
    """Remember how long the live table is, before anything can shorten it."""
    store = _store(model, fit=False)
    live = model.doc if doc is None else doc
    if store is not None and live is not None and live.is_pdf:
        epoch = model.xref_epoch
        store.floors[epoch] = max(store.floors.get(epoch, 0), int(live.xref_length()))


def _reconcile(doc: fitz.Document, page_xref: int, layer: OcrLayer | None, floor: int) -> bool:
    """Make the page carry exactly ``layer``, over the content the page has now; no write when it already does."""
    ref = ocr_layer.find(doc, page_xref)
    if layer is None:
        return ocr_layer.detach(doc, page_xref) is not None
    if ref is not None and ref.digest == layer.digest:
        return ocr_layer.settle(doc, page_xref, floor=floor)
    old = ocr_layer.read(doc, page_xref) if ref is not None else None
    ocr_layer.detach(doc, page_xref)
    try:
        ocr_layer.pad(doc, floor)
        ocr_layer.attach(doc, page_xref, layer)
    except BaseException:
        if old is not None:
            ocr_layer.attach(doc, page_xref, old, reuse=ref)
        raise
    return True


def _attach_current(model: PDFModel, store: OcrStore, page_idx: int) -> bool:
    doc = model.doc
    if doc is None or not _is_page(doc, page_idx) or len(store.page_ids) != len(doc) or store.page_ids[page_idx] not in store.layers:
        return False
    layer = store.layers[store.page_ids[page_idx]]
    return _reconcile(doc, doc.page_xref(page_idx), layer, store.floors.get(model.xref_epoch, 0))


def _refresh_index(model: PDFModel, page_idx: int, *, rebuild: bool) -> None:
    """The text index of a page whose layer came or went: rebuilt when it was in use, else left for the next reader."""
    model._invalidate_source_runs([page_idx])
    manager = model.block_manager
    if rebuild and manager.page_state(page_idx) == "clean":
        try:
            manager.rebuild_page(page_idx, model.doc)
            return
        except Exception:  # noqa: BLE001 - derived data: the next reader builds it
            logger.exception("text index rebuild after an OCR layer change failed (page %s)", page_idx + 1)
    manager.mark_page_stale(page_idx)


# ------------------------------------------------------------------ brackets


def _gated(model: Any, name: str, lease: Any = None) -> Any:
    return write_scope(getattr(model, "write_gate", None), name, lease)


@contextmanager
def base_page(model: PDFModel, page_idx: int) -> Iterator[None]:
    """The page without its OCR layer inside the block, with the layer accepted last afterwards.

    An exception takes back the revocations made inside.  A recognition that arrives meanwhile (a consent dialog runs
    an event loop) waits until the page is whole."""
    with _gated(model, "base_page"):
        yield from _base_page(model, page_idx)


def _base_page(model: PDFModel, page_idx: int) -> Iterator[None]:
    store = _store(model)
    doc = model.doc
    if store is None or doc is None or not _is_page(doc, page_idx) or page_idx in store.open_pages:
        mark = len(store.pending) if store is not None else 0
        try:
            yield
        except BaseException:
            if store is not None:
                store.take_back(mark)
            raise
        return
    layer = _layer_of(store, doc, page_idx)
    note_table(model)
    if ocr_layer.detach(doc, doc.page_xref(page_idx)) is not None:
        _refresh_index(model, page_idx, rebuild=True)
    mark = len(store.pending)
    store.open_pages[page_idx] = 1
    try:
        yield
    except BaseException:
        store.take_back(mark)
        store.open_pages.pop(page_idx, None)
        try:
            _put_back(model, store, page_idx, layer)
        except Exception:  # noqa: BLE001 - the operation's own error is the one to report
            logger.exception("putting the OCR layer back after a failed operation failed (page %s)", page_idx + 1)
            model.mark_session_damaged("OCR layer could not be put back")
        raise
    store.open_pages.pop(page_idx, None)
    _put_back(model, store, page_idx, layer)
    _drain(model, store)


@dataclass
class Whole:
    """``guarded``: a page has a layer, so there is something to take back.  ``done``: the operation itself succeeded.
    ``taken_back``: it was undone because a layer did not go back on."""

    guarded: bool = False
    done: bool = False
    taken_back: bool = False


@contextmanager
def all_or_nothing(model: PDFModel, pages: Sequence[int]) -> Iterator[Whole]:
    """Around the brackets of ``pages`` (0-based).  An operation rolls itself back when IT fails; this is for the one
    failure it cannot see: it is done (``done``) and a layer does not go back on.  Then every page, the maintenance
    book, the edit count and the OCR text the operation redacted are what they were, and the error goes on.  When even
    that fails the session is marked damaged.  Inside another bracket the outer one answers for the page."""
    whole = Whole()
    store = _store(model)
    pages = [page_idx for page_idx in pages if _is_page(model.doc, page_idx)]
    if (
        store is None
        or any(page_idx in store.open_pages for page_idx in pages)
        or all(_layer_of(store, model.doc, page_idx) is None for page_idx in pages)
    ):
        yield whole
        return
    from model.edit_commands import MaintenanceBook

    before = {page_idx: model._capture_page_snapshot_strict(page_idx) for page_idx in pages}
    book = MaintenanceBook.capture(model, pages)
    edit_count, mark = model.edit_count, len(store.pending)
    whole.guarded = True
    try:
        yield whole
    except BaseException:
        if whole.done:
            store.take_back(mark)  # first: the pages below get the text back that the operation redacted
            try:
                for page_idx, snapshot in before.items():
                    with base_page(model, page_idx):
                        restore_page_graph(model.doc, page_idx, snapshot, xref_epoch=model.xref_epoch)
                    _refresh_index(model, page_idx, rebuild=True)
                if book is not None:
                    book.restore(model)
                if model.edit_count != edit_count:
                    model.edit_count = edit_count
                whole.taken_back = True
            except Exception:
                logger.exception("taking back an operation without its OCR layer failed (pages %s)", pages)
                model.mark_session_damaged("operation could not be taken back")
        raise


@contextmanager
def rewriting(model: PDFModel, page_idx: int) -> Iterator[None]:
    """:func:`base_page`, all or nothing, for page maintenance that no command records."""
    with all_or_nothing(model, [page_idx]) as whole, base_page(model, page_idx):
        yield
        whole.done = True


def on_base_page(
    pages: Callable[..., Iterable[int]], *, appends: bool = False, refuses: bool = False
) -> Callable[[Any], Any]:
    """Decorator for a ``PDFModel`` method that rewrites page content: it runs inside :func:`base_page` of the pages
    ``pages(*args, **kwargs)`` names (1-based), all or nothing.  ``appends``: the method adds content with MuPDF, which
    writes a ``/Contents`` array and a resource table in place; a page that shares them gets its own first.
    ``refuses``: the method answers ``False`` with ``last_object_op_refusal`` when it changed nothing, so an operation
    that was taken back does too (the user is told); one that could not be taken back always raises."""

    def decorate(fn: Any) -> Any:
        @functools.wraps(fn)
        def wrapper(model: Any, *args: Any, **kwargs: Any) -> Any:
            numbers = sorted(set(pages(*args, **kwargs)))
            whole = Whole()
            try:
                with all_or_nothing(model, [n - 1 for n in numbers]) as whole, ExitStack() as stack:
                    for page_num in numbers:
                        stack.enter_context(base_page(model, page_num - 1))
                        if appends and _is_page(model.doc, page_num - 1):
                            ocr_layer.isolate(model.doc, page_num - 1)
                    result = fn(model, *args, **kwargs)
                    whole.done = True
                    return result
            except Exception:
                if not (refuses and whole.taken_back):
                    raise
                logger.exception("%s was taken back: the page's OCR layer could not be put back", fn.__name__)
                model.last_object_op_refusal = ObjectOpRefused(ObjectOpRefusal.OPERATION_FAILED)
                return False

        return wrapper

    return decorate


def restore_page(model: PDFModel, page_idx: int, restore: Callable[[], object]) -> None:
    """``restore()`` writes a captured page graph back (it never holds OCR text).  Outside a history step this takes an
    operation back, so the text that operation redacted and nobody recorded comes back as well."""
    with base_page(model, page_idx):
        restore()
        store = _store(model)
        if store is not None and not store.stepping and _is_page(model.doc, page_idx):
            store.take_back_page(store.page_ids[page_idx])


def _put_back(model: PDFModel, store: OcrStore, page_idx: int, before: OcrLayer | None) -> None:
    if _attach_current(model, store, page_idx) or before is not None:
        _refresh_index(model, page_idx, rebuild=True)
    doc = model.doc
    if doc is not None and _is_page(doc, page_idx):  # a layer that is not ours lets go of what the edit replaced
        ocr_layer.settle(doc, doc.page_xref(page_idx), floor=store.floors.get(model.xref_epoch, 0))


def _drain(model: PDFModel, store: OcrStore) -> None:
    if not store.open_pages and not store.stepping and getattr(model, "_ocr_pending", None):
        model.drain_pending_ocr()


def busy(model: PDFModel) -> bool:
    """A page is being edited without its layer: a recognition must wait."""
    store = _store(model, fit=False)
    return store is not None and bool(store.open_pages or store.stepping)


@dataclass
class Step:
    """What ``CommandManager`` reports back: ``done`` stays False for a command that refused or raised."""

    done: bool = False


def _page_of(cmd: Any) -> int | None:
    """The one page (0-based) a page-level command writes, ``None`` for a whole-document command."""
    from model.edit_commands import SnapshotCommand

    page_num = getattr(cmd, "_page_num", None)
    return None if isinstance(cmd, SnapshotCommand) or not isinstance(page_num, int) else page_num - 1


@contextmanager
def history_step(model: PDFModel, cmd: Any, direction: str, lease: Any = None) -> Iterator[Step]:
    """Around one ``execute`` / ``undo`` / ``redo`` of ``cmd``.  ``CommandManager`` moves its stacks after the block.
    ``lease``: the one the step was called with; the layer writes around the step are the holder's.  A command that
    writes no single page is not wrapped in a gated call: its restore composes the layers on a private document."""
    step = Step()
    store = _store(model)
    if store is None or store.stepping:
        yield step
        return
    store.pending.clear()  # an operation nobody recorded; it cannot be this step's
    note_table(model)
    store.stepping = True
    try:
        if direction == "redo":
            _revoke_again(model, store, cmd)
        page_idx = _page_of(cmd)
        if page_idx is None or not _is_page(model.doc, page_idx):
            yield step
        else:
            with _gated(model, "history_step", lease):
                yield from _page_step(model, cmd, page_idx, step)
    except BaseException:
        step.done = False
        raise
    finally:
        store.stepping = False
        if not step.done:
            cut = any(entry.changed for entry in store.pending)
            store.take_back()
            if cut:
                with _gated(model, "history_step", lease):
                    _settle_all(model, store)
    if direction == "execute":
        attach_revocations(model, cmd)
    store.pending.clear()
    _drain(model, store)


def _page_step(model: PDFModel, cmd: Any, page_idx: int, step: Step) -> Iterator[Step]:
    state = dict(vars(cmd))
    whole = Whole()
    try:
        with all_or_nothing(model, [page_idx]) as whole, base_page(model, page_idx):
            yield step
            whole.done = step.done
    except BaseException:
        if whole.guarded and whole.done:  # the command stays on its stack, as it was before the step
            step.done = False
            vars(cmd).clear()
            vars(cmd).update(state)
        raise


def _settle_all(model: PDFModel, store: OcrStore) -> None:
    """After the store was put back: every known page carries what the store says."""
    for page_idx in range(len(store.page_ids)):
        try:
            if _attach_current(model, store, page_idx):
                _refresh_index(model, page_idx, rebuild=True)
        except Exception:
            logger.exception("putting the OCR layer back failed (page %s)", page_idx + 1)
            model.mark_session_damaged("OCR layer could not be put back")


# ------------------------------------------------------------------ whole-document restore


def compose(model: PDFModel, fresh: fitz.Document, page_state: object, epoch: int | None, *, rollback: bool) -> None:
    """Write the session's current layers into ``fresh``, a private document about to replace the live one.

    Raises when a layer cannot be written; nothing the session uses was touched.  ``rollback``: the restore puts back
    an operation that failed, so its unrecorded revocations are taken back first."""
    store = _store(model)
    if store is None or not fresh.is_pdf:
        return
    note_table(model)
    if rollback and not store.stepping:
        store.take_back()
    page_ids = page_state.get("OcrTool") if isinstance(page_state, dict) else None
    if not isinstance(page_ids, tuple) or len(page_ids) != len(fresh):
        page_ids = store.page_ids
    if len(page_ids) != len(fresh):
        return
    floor = store.floors.get(epoch if epoch is not None else model.xref_epoch, 0)
    for index, page_id in enumerate(page_ids):
        if page_id in store.layers:
            open_now = index in store.open_pages  # its bracket puts the layer on when it closes
            _reconcile(fresh, fresh.page_xref(index), None if open_now else store.layers[page_id], floor)
        ocr_layer.settle(fresh, fresh.page_xref(index), floor=floor)  # also a file's own layer nobody asked for yet


def settle_draft(model: PDFModel, draft: fitz.Document, page_idx: int) -> None:
    """The layer on a page of ``draft``, whose content a vector delete just replaced and verified, keeps the content
    the page has now.  Until then it refers to the replaced streams, and they would stay in every saved file.  The
    draft is private; a raise means nothing is published."""
    store = _store(model, fit=False)
    note_table(model)
    floor = 0 if store is None else store.floors.get(model.xref_epoch, 0)
    ocr_layer.settle(draft, draft.page_xref(page_idx), floor=floor)


# ------------------------------------------------------------------ accept, clear, revoke


def accept(model: PDFModel, page_idx: int, layer: OcrLayer | None) -> None:
    """``layer`` is the page's OCR from now on (``None``: cleared).  All or nothing: on a failure the page, the store
    and the text index are what they were."""
    with _gated(model, "accept"):
        _accept(model, page_idx, layer)


def _accept(model: PDFModel, page_idx: int, layer: OcrLayer | None) -> None:
    store = _store(model)
    if store is None or not _is_page(model.doc, page_idx):
        raise ocr_layer.OcrLayerError("no such page")
    old = _layer_of(store, model.doc, page_idx)
    page_id = store.page_ids[page_idx]
    known = page_id in store.layers
    note_table(model)
    store.layers[page_id] = layer
    try:
        _attach_current(model, store, page_idx)
        model.block_manager.rebuild_page(page_idx, model.doc)
    except BaseException:
        store.layers[page_id] = old
        try:
            _attach_current(model, store, page_idx)
        except Exception:
            logger.exception("could not undo the failed OCR write on page %s", page_idx + 1)
            model.vector_editing_blocked = "OCR write recovery failed"
            model.mark_session_damaged("OCR write recovery failed")
        if not known:
            del store.layers[page_id]
        model.block_manager.mark_page_stale(page_idx)
        raise
    model._invalidate_source_runs([page_idx])
    for entry in store.pending:  # taking an earlier redaction back must not bring the text back that this one replaced
        entry.changed = entry.changed and entry.page_id != page_id
    if old is not None:
        model.note_saved_content_replaced()  # the replaced text must not stay readable in an earlier revision


def page_replaced(model: PDFModel, page_idx: int) -> None:
    """The page is another drawing now (straighten): a new logical page, without OCR text.  Undo brings the old back."""
    store = _store(model)
    if store is not None:
        store.renew(page_idx)


def revoke(model: PDFModel, page_idx: int, rects: Iterable[Any]) -> None:
    """A redaction just removed the page's text inside ``rects`` (unrotated page space): the OCR text there goes too.

    Call inside :func:`base_page`, next to ``apply_redactions``."""
    store = _store(model)
    found = [r for r in map(fitz.Rect, rects) if not r.is_empty]
    if store is None or model.doc is None or not found or not _is_page(model.doc, page_idx):
        return
    matrix = ocr_layer.user_space(model.doc[page_idx])
    # a page whose space cannot be proven: which text was covered is unknown, so none of it may stay
    areas: Rects = (_EVERYWHERE,) if matrix is None else tuple(ocr_layer.to_user(r, matrix) for r in found)
    with _gated(model, "revoke"):
        ocr_layer.settle(model.doc, model.doc.page_xref(page_idx), floor=store.floors.get(model.xref_epoch, 0))
        ocr_layer.forget_strings(model.doc, page_idx)
        _cut(model, store, store.page_ids[page_idx], areas, _layer_of(store, model.doc, page_idx))
        if page_idx not in store.open_pages and _attach_current(model, store, page_idx):
            _refresh_index(model, page_idx, rebuild=True)


def _cut(model: PDFModel, store: OcrStore, page_id: int, rects: Rects, layer: OcrLayer | None) -> None:
    left = layer.without(rects) if layer is not None else None
    changed = left is not layer
    store.pending.append(Revocation(page_id, rects, layer, changed))
    if changed:
        store.layers[page_id] = left
        # what was redacted must not survive in an earlier revision or as an unreferenced object of the saved file
        model.note_saved_content_replaced()
        model.secure_save_required = True


def attach_revocations(model: PDFModel, cmd: Any) -> None:
    """The redactions of the operation ``cmd`` records: redoing it removes OCR text again."""
    store = _store(model)
    if store is None or not store.pending:
        return
    cmd.ocr_revocations = tuple((entry.page_id, entry.rects) for entry in store.pending)
    store.pending.clear()


def _revoke_again(model: PDFModel, store: OcrStore, cmd: Any) -> None:
    for page_id, rects in getattr(cmd, "ocr_revocations", ()):
        if page_id in store.page_ids and page_id not in store.layers:
            _layer_of(store, model.doc, store.page_ids.index(page_id))
        _cut(model, store, page_id, rects, store.layers.get(page_id))


# ------------------------------------------------------------------ preview


@contextmanager
def preview_source(
    model: PDFModel, page_idx: int
) -> Iterator[tuple[fitz.Document, Callable[[fitz.Document], bytes] | None]]:
    """``(document, serializer)`` a text-edit preview is prepared on: what the commit will see.

    The live document, unless the page has an OCR layer: then a private copy (same xref numbers) without it, so the
    preview's page fingerprint is the one the commit computes.  The live handle is only read."""
    doc = model.doc
    if page_layer(model, page_idx) is None:
        yield doc, model.serialize_document_bytes
        return
    copy = model._reauthenticate_if_needed(fitz.open("pdf", model.serialize_document_bytes(doc)))
    try:
        if copy.is_encrypted:  # still locked: the caller's own check says so
            yield doc, model.serialize_document_bytes
            return
        ocr_layer.detach(copy, copy.page_xref(page_idx))
        yield copy, None
    finally:
        copy.close()


__all__ = [
    "OcrStore",
    "accept",
    "all_or_nothing",
    "attach_revocations",
    "base_page",
    "busy",
    "compose",
    "history_step",
    "note_table",
    "on_base_page",
    "page_layer",
    "page_replaced",
    "preview_source",
    "restore_page",
    "revoke",
    "rewriting",
    "settle_draft",
]
