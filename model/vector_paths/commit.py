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
"""

from __future__ import annotations

import logging
import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import fitz

from model import doc_bytes
from model.object_op_refusal import ObjectOpRefusal, ObjectOpRefused
from model.vector_paths import commit_state as cs
from model.vector_paths.edit import VectorPlan
from model.doc_bytes import source_is_encrypted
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
    return None if text.strip() == "null" and not raw else (cs._canon(text), raw)


def _is_storage(entry: tuple[str, bytes] | None) -> bool:
    """An object stream or cross-reference stream: file storage the full writer re-lays out, never document content."""
    return entry is not None and bool(entry[1]) and _STORAGE_TYPE.search(entry[0]) is not None


def _apply_exactness(doc: fitz.Document, exact: cs.BoundaryExactness) -> None:
    """Put back on a PRIVATE handle (a delete's draft, an Undo/Redo candidate) what MuPDF's full write normalised
    (measured 1.27.1, plans/b7-drafts.md D23): pad the table to ``exact.xref_length`` (reserved numbers, R8-SIG-B),
    set each indirect ``/Length`` of ``exact.length_refs`` only where the object it names holds the stream's raw
    length (otherwise it is left as written, and a later check refuses: never a silent fix), set the trailer's
    document entries that differ.  The one implementation delete and history share (B7 drafts 6a, I-5)."""
    while doc.xref_length() < exact.xref_length:
        doc.get_new_xref()
    for xref, value in exact.length_refs.items():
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


def _match_source(source: fitz.Document, draft: fitz.Document) -> cs.BoundaryExactness:
    """Make the private draft exact against the published ``source`` (``_apply_exactness``: indirect ``/Length``
    references a repaired source no longer carries are not put back, the trailer's document entries, the padding).
    Returns what was put back (the history sidecar, B7 drafts 6a design 2.2): only the references the draft holds
    afterwards.  Reads ``source`` only."""
    refs: dict[int, str] = {}
    for xref in range(1, source.xref_length()):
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
    _apply_exactness(draft, wanted)
    kept = {x: v for x, v in refs.items() if draft.xref_get_key(x, "Length") == ("xref", v)}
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


def _with_trailer(data: bytes, wanted: dict[str, str]) -> bytes:
    """``data`` (a ``garbage=0`` full write: one classic xref table and trailer) with the trailer's document entries
    set to ``wanted``, so undo/redo of the snapshot restore them too (salvaged from lane/b7-step3 ``_restore_classic_
    trailer``).  Only the trailer dictionary between ``trailer`` and ``startxref`` is replaced: no offset moves.
    Checked by reopening.  A layout it does not recognise, or a reopened trailer that differs, returns ``data``
    unchanged (the writer's trailer, as before this step); a MuPDF error while checking propagates (a refusal)."""
    try:
        tail_at = data.rindex(b"\nstartxref\n")
        xref_at = int(data[tail_at + len(b"\nstartxref\n"):].split()[0])
        marker = b"\ntrailer\n"
        trailer_at = data.index(marker, xref_at, tail_at) + len(marker)
        written = cs.exact_dict_items(data[trailer_at:tail_at].decode("latin-1").strip())
        if written is None:
            return data
        storage = [(k, v) for k, v in written if k in _TRAILER_STORAGE]
        if {k: v for k, v in written if k not in _TRAILER_STORAGE} == wanted:
            return data
        body = " ".join(f"{k} {v}" for k, v in [*storage, *wanted.items()])
        patched = b"".join((data[:trailer_at], f"<< {body} >>".encode("latin-1"), data[tail_at:]))
    except (ValueError, IndexError, UnicodeError):
        logger.warning("vector snapshot keeps the writer's trailer (unexpected layout)", exc_info=True)
        return data
    check = fitz.open("pdf", patched)
    try:
        ok = not check.is_repaired and trailer_entries(check) == wanted
    finally:
        check.close()
    if not ok:
        logger.warning("vector snapshot keeps the writer's trailer (the restored one did not read back)")
    return patched if ok else data


def _source_mismatches(
    source: fitz.Document, draft: fitz.Document, page_xref: int, rewritten: frozenset[int], copies: frozenset[int],
) -> list[str]:
    """The outcome check against the published handle: every object outside the write set has the same canonical
    text (``_read``: key order and container spacing aside) and raw stream, the page differs at most in ``/Contents``, every written stream's ``/Length`` is a direct number
    equal to its raw length, the table grew by the copies alone, and the trailer's document entries are identical."""
    bad: list[str] = []
    if draft.xref_length() != source.xref_length() + len(copies):
        bad.append(f"xref length {draft.xref_length()} != {source.xref_length()} + {len(copies)}")
    if len(draft) != len(source) or any(draft.page_xref(i) != source.page_xref(i) for i in range(len(source))):
        bad.append("page list")
    for xref in range(1, source.xref_length()):
        if xref in rewritten:
            continue
        if xref == page_xref:
            a = sorted((k, cs._canon(v)) for k, v in cs.exact_dict_items(xref_object_exact(source, xref)) or [] if k != "/Contents")
            b = sorted((k, cs._canon(v)) for k, v in cs.exact_dict_items(xref_object_exact(draft, xref)) or [] if k != "/Contents")
            if a != b or not a:
                bad.append(f"page {xref}")
            continue
        old = _read(source, xref)
        if _is_storage(old):
            continue
        if old != _read(draft, xref):
            bad.append(f"object {xref}")
    for xref in rewritten | copies:
        kind, value = draft.xref_get_key(xref, "Length")
        if kind != "int" or int(value) != len(draft.xref_stream_raw(xref)):
            bad.append(f"/Length of {xref}")
    canon_source = {k: cs._canon(v) for k, v in trailer_entries(source).items()}
    if canon_source != {k: cs._canon(v) for k, v in trailer_entries(draft).items()}:
        bad.append("trailer")
    return bad


def commit_delete(
    model: PDFModel, plan: VectorPlan, token: int, on_yield: Callable[[int, int], None] | None = None,
    lease: Any = None, *, record: bool = False,
) -> VectorCommitResult | None:
    """Public entry: any exception is a recorded refusal, never a raise, and leaves the published state untouched."""
    try:
        return _run(model, plan, token, on_yield, lease, record)
    except VectorDraftStale as exc:
        # the selection (if any) is the user's newer one: it stays (predecessor M4)
        logger.info("vector commit refused at the swap: %s", exc)
        _fail(model, ObjectOpRefusal.VECTOR_SELECTION_STALE)
        return None
    except Exception:
        logger.exception("vector commit failed outside the draft (gate or capture)")
        model.clear_vector_selection()
        _fail(model, ObjectOpRefusal.OPERATION_FAILED)
        return None


def _run(
    model: PDFModel, plan: VectorPlan, token: int, on_yield: Callable[[int, int], None] | None, lease: Any,
    record: bool,
) -> VectorCommitResult | None:
    from model.pdf_content_ops import page_user_space_matrix

    state = model._stored_vector_selection()
    if state is None or state.token != token or state.handle_generation != model.handle_generation:
        _fail(model, ObjectOpRefusal.VECTOR_SELECTION_STALE)
        return None
    page_num = int(state.page_num)
    if model.vector_editing_blocked is not None or plan.kind != "delete" or not model.doc:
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
        _fail(model, ObjectOpRefusal.VECTOR_PAGE_UNSUPPORTED)
        return None
    edited = [i for i, c in enumerate(plan.new_compressed) if c is not None]
    if not edited or any((plan.new_streams[i] is None) or (plan.planned_digests[i] is None) for i in edited):
        _fail(model, ObjectOpRefusal.VECTOR_NOTHING_EDITABLE)
        return None
    slow = model.vector_last_pass_ms > _SLOW_PASS_MS
    repaired_at_start = _repaired(source)  # a repair from the copy to the outcome check makes every read suspect (U1)
    session_id, generation, revision = model.get_active_session_id(), model.handle_generation, model.content_revision
    from model.edit_commands import DocSnapshot, MaintenanceBook

    book = MaintenanceBook.capture(model)
    page_state = model.capture_page_state()
    epoch = model.xref_epoch
    draft, base = doc_bytes.open_isolated_copy_with_bytes(source, model.password_for_handle(source))
    published = False
    try:
        exact = _match_source(source, draft)
        wanted_trailer = trailer_entries(source)
        before = DocSnapshot.of(_with_trailer(base, wanted_trailer), book, xref_epoch=epoch, page_state=page_state)
        doc = draft
        page = doc[page_num - 1]
        if [int(x) for x in page.get_contents()] != xrefs:
            raise _Refused(ObjectOpRefusal.VECTOR_PAGE_UNSUPPORTED)
        prior = cs.vector_page_prestate(doc, page)
        t0 = cs.digest_table(doc, on_yield=on_yield if slow else None, graph=True)
        model.vector_last_pass_ms = t0.elapsed_ms
        if t0.repaired:  # MuPDF rebuilt the xref table during the read: nothing read before it is authoritative
            raise _Refused(ObjectOpRefusal.VECTOR_PAGE_UNSUPPORTED)

        # ---- declare (D16: in place only for a stream the page owns alone on the parsed object graph)
        array_xref = None
        if prior.contents is not None:
            m = _ONE_REF.match(prior.contents)
            if m and xref_object_exact(doc, int(m.group(1))).strip().startswith("["):
                array_xref = int(m.group(1))
        exclusive = cs.sole_page_streams(t0, page.xref, [xrefs[i] for i in edited], array_xref)
        reach0 = cs.other_pages_reach(doc, t0, page.xref)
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
        t1 = cs.digest_table(doc, on_yield=on_yield if slow else None, graph=True, reuse=t0)  # D33
        model.vector_last_pass_ms = t1.elapsed_ms
        if t1.repaired or t1.load_errors != t0.load_errors:
            raise _Refused(ObjectOpRefusal.VECTOR_COMMIT_REJECTED)
        if copies:  # each copy is referenced by the edited page alone (the inline /Contents array written above)
            index = cs.referrers(t1)
            if any(index.get(x) != [page.xref] for x in predicted.values()):
                raise _Refused(ObjectOpRefusal.VECTOR_COMMIT_REJECTED)
        bad = cs.undeclared(t0, t1, write_set)
        if bad:
            logger.warning("vector commit rejected: undeclared change in xrefs %s", bad[:20])
            raise _Refused(ObjectOpRefusal.VECTOR_COMMIT_REJECTED)
        # D16 outcome check: what every other page reaches is the same set, holds no written xref, and is unchanged
        reach1 = cs.other_pages_reach(doc, t1, page.xref)
        written = write_set.stream_xrefs | write_set.new_xrefs
        if reach1 != reach0 or reach1 & written or any(t0.entries.get(x) != t1.entries.get(x) for x in reach1):
            logger.warning("vector commit rejected: another page's content or resources changed")
            raise _Refused(ObjectOpRefusal.VECTOR_COMMIT_REJECTED)
        # The outcome against the PUBLISHED handle (the digest ignores /Length and /ID, D23)
        mismatches = _source_mismatches(source, doc, page.xref, write_set.stream_xrefs, write_set.new_xrefs)
        if mismatches or _repaired(source) != repaired_at_start:
            logger.warning("vector commit rejected: the draft differs from the published document: %s", mismatches[:20])
            raise _Refused(ObjectOpRefusal.VECTOR_COMMIT_REJECTED)

        # ---- prepare history and index privately, then the one swap
        command = None
        history = None
        if record:
            from dataclasses import replace

            from model.edit_commands import VectorDeleteCommand

            after_data = doc_bytes.serialize_in_memory(doc, garbage=0, no_new_id=1, encryption=fitz.PDF_ENCRYPT_KEEP)
            after = DocSnapshot.of(_with_trailer(after_data, wanted_trailer), book, xref_epoch=epoch, page_state=page_state)
            # B7 drafts 6a: the stored tables are packed (no edges) and the sidecar names what was put back; the
            # history step verifies a candidate against them before it publishes (``model.vector_paths.history``)
            command = VectorDeleteCommand(
                model, "vector_delete", [page_num], before, after, "刪除向量物件",
                digest_before=cs.pack_table(t0), digest_after=cs.pack_table(t1),
                exact_before=replace(exact, xref_length=t0.xref_length),
                exact_after=replace(exact, xref_length=t1.xref_length),
            )
            history = model.command_manager.prepare_record(command, lease)
        from model.vector_paths import index as vector_queries

        if hasattr(plan.derived, "paths"):
            vector_queries.warm(plan.derived)  # the first click after the delete pays no array build
        prepared = PreparedDraft(
            session_id, source, generation, revision, token, page_num, draft, plan.derived, history,
        )
        model._publish_candidate(prepared, lease)
        published = True
        model.last_object_op_refusal = None
        return VectorCommitResult(before, t0, t1, command)
    except _Refused as exc:
        if exc.reason not in KEEPS_SELECTION:
            model.clear_vector_selection()
        _fail(model, exc.reason)
        return None
    finally:
        if not published and model.doc is not draft:
            draft.close()
