"""Corpus sweep of every entry point that claims to only READ the open document (doc-mutation-gate follow-up, U1).

For each PDF: open a scratch copy through ``PDFModel.open_pdf``, call every read-only entry, and after each one look for

* ``dirty``     ``doc.is_dirty`` moved,
* ``repaired``  MuPDF rebuilt the xref table (every in-memory edit is gone when that happens),
* ``length``    the xref table grew or shrank,
* ``trailer``   the trailer reads differently (a write without ``no_new_id`` puts a new ``/ID`` into its SOURCE),
* ``layout``    an existing entry changed its type, generation or offset,
* ``content``   an object's typed value or a stream's bytes changed (typed: ``/LC 1.0`` and ``/LC 1`` print alike).

``is_dirty``, a repair and an ``o -> n`` move never go back, so a reader that changes anything ends the handle's life and
the next reader starts on a fresh one: an earlier offender cannot hide a later one.  Two further legs compare what a
MuPDF write produces with the source: the typed values, and the rendered pages (a retyped real can draw differently).

The reader table (:data:`READERS`) is shared with ``test_scripts/test_readonly_entries.py``, whose inventory test fails
when a public entry is neither gated, driven here, nor exempt with a reason.

    python scripts/readonly_entry_sweep.py --corpus test_files --out <dir> [--code-root <tree>] [--workers 3] [--limit N]

The run is resumable: a file whose result is in ``<out>/results.*.jsonl`` is skipped.  Every file ends in exactly one
outcome, so the counts add up to the corpus.  Results hold the first 16 hex digits of a file's SHA-256; only
``<out>/manifest.json`` (never committed) maps them to paths.
"""
from __future__ import annotations

import argparse
import collections
import contextlib
import faulthandler
import hashlib
import json
import logging
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import zlib
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parents[1]
FILE_TIMEOUT_S = 420.0
MAX_FULL_DIGEST_SLOTS = 60_000
MAX_SCAN_BYTES = 300_000
RENDER_SCALE = 0.75
# Passwords the corpora document for their own files (pdf.js test manifest, sample-files README); nothing private.
CORPUS_PASSWORDS = (
    "", "openpassword", "permissionpassword", "asdfasdf", "abc", "\u00e6\u00f8\u00e5", "ELXRTQWS", "test", "Hello",
    "123456", "password", "owner", "user", "secret", "\u20ac", "bcd", "qwerty", "\u00a3",
)
PRODUCTION_DIRS = ("model", "controller", "utils", "view", "src")


# ------------------------------------------------------------------------------------------------ handle state


def pdf_of(doc: Any) -> Any:
    from fitz import mupdf

    return mupdf.pdf_document_from_fz_document(doc.this)


def layout_of(doc: Any) -> list[tuple[Any, ...] | None]:
    """(type, gen, offset) of every entry.  Loads nothing: safe above the open-time walk's cap."""
    from fitz import mupdf

    pdf = pdf_of(doc)
    entry_of, raw = mupdf.ll_pdf_get_xref_entry_no_change, pdf.m_internal
    rows: list[tuple[Any, ...] | None] = []
    for xref in range(1, mupdf.pdf_xref_len(pdf)):
        try:
            entry = entry_of(raw, xref)
            rows.append(None if entry is None else (entry.type, entry.gen, entry.ofs))
        except Exception:  # noqa: BLE001 - a slot the sparse table does not list
            rows.append(None)
    return rows


@dataclass
class Light:
    """What can be read without loading an object."""

    dirty: bool
    repaired: bool
    length: int
    layout: int
    trailer: str = ""

    def changes(self, other: Light) -> list[str]:
        out = []
        if self.dirty != other.dirty:
            out.append("dirty")
        if self.repaired != other.repaired:
            out.append("repaired")
        if self.length != other.length:
            out.append("length")
        if self.layout != other.layout:
            out.append("layout")
        if self.trailer != other.trailer:
            out.append("trailer")
        return out


def light_state(doc: Any) -> Light:
    digest = hash(tuple(layout_of(doc)))
    return Light(bool(doc.is_dirty), bool(doc.is_repaired), int(doc.xref_length()), digest, doc.pdf_trailer(compressed=True))


def typed_reals(mu: Any, obj: Any) -> list[tuple[int, str, float]]:
    """(leaf position, nearest dictionary key, value) of each real number in ``obj``; references are not followed."""
    found: list[tuple[int, str, float]] = []
    leaf = 0
    stack: list[tuple[Any, str, int]] = [(obj, "", 0)]
    while stack:
        item, key, depth = stack.pop()
        if mu.ll_pdf_is_indirect(item):
            leaf += 1
        elif mu.ll_pdf_is_real(item):
            found.append((leaf, key, float(mu.ll_pdf_to_real(item))))
            leaf += 1
        elif depth < 64 and mu.ll_pdf_is_dict(item):
            pairs = [
                (mu.ll_pdf_dict_get_val(item, i), mu.ll_pdf_to_name(mu.ll_pdf_dict_get_key(item, i)), depth + 1)
                for i in range(mu.ll_pdf_dict_len(item))
            ]
            stack.extend(reversed(pairs))
        elif depth < 64 and mu.ll_pdf_is_array(item):
            stack.extend((mu.ll_pdf_array_get(item, i), key, depth + 1) for i in reversed(range(mu.ll_pdf_array_len(item))))
        else:
            leaf += 1
    return found


@dataclass
class Content:
    """Typed digest of every object, the decoded-independent stream bytes, and the trailer."""

    rows: dict[int, tuple[int, int, int]]  # xref -> (text, reals, raw stream) checksums
    integral: dict[int, tuple[tuple[int, str, float], ...]]  # xref -> its reals whose value is a whole number
    trailer: str

    def diff(self, other: Content) -> dict[str, list[int]]:
        out: dict[str, list[int]] = {"text": [], "type": [], "stream": [], "presence": []}
        for xref in self.rows.keys() | other.rows.keys():
            a, b = self.rows.get(xref), other.rows.get(xref)
            if a is None or b is None:
                out["presence"].append(xref)
                continue
            if a[0] != b[0]:
                out["text"].append(xref)
            elif a[1] != b[1]:
                out["type"].append(xref)
            if a[2] != b[2]:
                out["stream"].append(xref)
        if self.trailer != other.trailer:
            out["trailer"] = [-1]
        return {name: sorted(xrefs) for name, xrefs in out.items() if xrefs}


def content_state(doc: Any, *, streams: bool = True) -> Content:
    """Loads EVERY object (a lazily damaged table is repaired here): never call it above the open-time cap first."""
    from fitz import mupdf

    pdf = pdf_of(doc)
    rows: dict[int, tuple[int, int, int]] = {}
    integral: dict[int, tuple[tuple[int, str, float], ...]] = {}
    for xref in range(1, doc.xref_length()):
        try:
            text = doc.xref_object(xref, compressed=True)
        except Exception as exc:  # noqa: BLE001 - an object that does not parse is part of the state
            rows[xref] = (zlib.crc32(type(exc).__name__.encode()), 0, 0)
            continue
        reals: list[tuple[int, str, float]] = []
        if text != "null":
            try:
                reals = typed_reals(mupdf, mupdf.pdf_load_object(pdf, xref).m_internal)
            except Exception:  # noqa: BLE001
                reals = [(-1, "unreadable", 0.0)]
        whole = tuple(r for r in reals if r[2] == int(r[2])) if all(abs(r[2]) < 1e15 for r in reals) else ()
        if whole:
            integral[xref] = whole
        raw = 0
        if streams:
            try:
                if doc.xref_is_stream(xref):
                    raw = zlib.crc32(doc.xref_stream_raw(xref) or b"")
            except Exception:  # noqa: BLE001
                raw = -1
        rows[xref] = (zlib.crc32(text.encode("utf-8", "surrogatepass")), hash(tuple(reals)), raw)
    return Content(rows, integral, doc.pdf_trailer(compressed=True))


# ------------------------------------------------------------------------------------------------ write recorder


class WriteRecorder:
    """Which production function changed the handle through a PyMuPDF mutator, gated or not (native writes are the state
    probe's job).  Wraps the mutators the write guard watches; ``target`` is the handle under test."""

    def __init__(self, code_root: Path) -> None:
        self.target: Any = None
        self.calls: collections.Counter[tuple[str, str, str]] = collections.Counter()
        self._root = os.path.normcase(str(code_root)) + os.sep

    def install(self, mutators: dict[str, tuple[str, ...]]) -> None:
        import fitz

        for cls_name, names in mutators.items():
            cls = getattr(fitz, cls_name)
            for name in names:
                original = getattr(cls, name, None)
                if original is not None:
                    setattr(cls, name, self._wrapped(cls_name, name, original))

    def _wrapped(self, cls_name: str, name: str, original: Any) -> Any:
        def call(receiver: Any, *args: Any, **kwargs: Any) -> Any:
            if self.target is not None and self._doc_of(receiver, cls_name) is self.target:
                self._record(f"{cls_name}.{name}")
            return original(receiver, *args, **kwargs)

        call.__name__ = name
        return call

    @staticmethod
    def _doc_of(receiver: Any, cls_name: str) -> Any:
        try:
            if cls_name == "Document":
                return receiver
            return receiver.parent if cls_name == "Page" else receiver.parent.parent
        except Exception:  # noqa: BLE001 - an orphaned child belongs to no handle
            return None

    def _record(self, label: str) -> None:
        frame: Any = sys._getframe(2)  # 0 = here, 1 = the wrapper, 2 = whoever called the mutator
        via = ""
        while frame is not None:
            path = os.path.normcase(os.path.abspath(frame.f_code.co_filename))
            if path.startswith(self._root):
                relative = path[len(self._root) :].replace(os.sep, "/")
                if relative.split("/", 1)[0] in PRODUCTION_DIRS and frame.f_code.co_name != "_compat_get_text":
                    self.calls[(label, f"{relative}:{frame.f_code.co_qualname}", via)] += 1
                    return
            elif f"{os.sep}pymupdf{os.sep}" in path:
                via = frame.f_code.co_name  # the outermost PyMuPDF function above the production frame
            frame = frame.f_back
        self.calls[(label, "", via)] += 1

    def take(self) -> list[list[Any]]:
        rows = [[*key, count] for key, count in sorted(self.calls.items())]
        self.calls.clear()
        return rows


# ------------------------------------------------------------------------------------------------ the readers


@dataclass
class PageTarget:
    """What the point and run readers need, found on a scout handle so the tested handle is untouched before the call."""

    page_num: int
    rotation: int
    rect: Any
    centre: Any = None
    run: Any = None


@dataclass
class Context:
    model: Any
    page: PageTarget
    pages: list[PageTarget]
    out: Path
    word: str = "the"
    small: bool = True  # the file is small enough for the slow whole-document readers

    @property
    def sid(self) -> str:
        return self.model.get_active_session_id()

    def path(self, name: str) -> Path:
        target = self.out / name
        with contextlib.suppress(OSError):
            target.unlink()
        return target


class NotApplicable(Exception):
    """This page or file does not have what the reader needs."""


Reader = Callable[[Context], Any]


def _run(c: Context) -> Any:
    if c.page.run is None:
        raise NotApplicable
    return c.page.run


def _slow(c: Context) -> None:
    if not c.small:
        raise NotApplicable


def _optimized_copy(c: Context) -> None:
    _slow(c)
    c.model.save_optimized_copy(str(c.path("optimized.pdf")), session_id=c.sid)


def _optimized_from_snapshot(c: Context) -> None:
    _slow(c)
    snapshot = c.model.capture_optimize_source(c.sid)
    c.model.save_optimized_copy_from_snapshot(snapshot, str(c.path("optimized2.pdf")))


def _audit(c: Context) -> None:
    c.model._audit_report_cache_key = c.model._audit_report_cache_value = None
    c.model.build_pdf_audit_report()


def _isolated(c: Context) -> None:
    with c.model.cached_isolated_copy():
        pass


def _size(c: Context) -> None:
    from model import pdf_optimizer

    pdf_optimizer.current_document_size_bytes(c.model, c.sid)


def _working_doc(c: Context) -> None:
    from model import pdf_optimizer

    pdf_optimizer.build_working_doc_for_optimized_copy(c.model, c.sid).close()


def _serialize(c: Context) -> None:
    import fitz

    c.model.serialize_document_bytes(c.model.doc, garbage=0, no_new_id=1, encryption=fitz.PDF_ENCRYPT_KEEP)


def _vector_pick(c: Context) -> None:
    from model.object_requests import VectorSelectionQuery
    from model.vector_paths.scan import scan_page

    n = c.page.page_num
    streams, frame, capture = c.model.vector_page_source(n)
    if sum(map(len, streams)) > MAX_SCAN_BYTES:
        raise NotApplicable
    table = getattr(capture, "table", None)
    index = scan_page(list(streams), frame) if table is None else scan_page(list(streams), frame, extgstate=table)
    c.model.install_vector_index(n, index)
    c.model.vector_index(n)
    c.model.vector_index_current(n)
    c.model.prepare_vector_ink(n)
    r = c.page.rect
    info = c.model.vector_select(VectorSelectionQuery(n, (r.x0, r.y0, r.x1, r.y1), 3.0, "touch", "replace"))
    c.model.vector_selection_mask()
    c.model.vector_selection_segments()
    c.model.vector_selection_presentation()
    token = c.model.live_vector_selection_token()
    if info is not None and token is not None:
        c.model.vector_selection_page(token)
        inputs = c.model.vector_plan_inputs(token)
        if inputs is not None:
            selected, mask, _streams = inputs
            try:
                c.model.plan_vector_move(token, 1.0, 1.0)
            except ValueError as exc:
                if str(exc) not in {
                    "nothing movable is selected", "the move leaves the page",
                    "the move would carry a path to the edge of its clip",
                }:
                    raise
            c.model.reselect_moved_vectors(n, mask.copy(), selected)
            token = c.model.live_vector_selection_token()
            if token is not None:
                c.model.vector_line_overlaps(token)
                c.model.select_coincident_vector_lines(token)
                c.model.widen_vector_line_selection(c.model.live_vector_selection_token())
    c.model.clear_vector_selection()


def _prepare_edit(c: Context) -> None:
    run = _run(c)
    text = run.text
    if not text.strip():
        raise NotApplicable
    c.model.get_tiered_commit_engine().prepare(
        c.model.doc[c.page.page_num - 1],
        target_text=text,
        replacement_text=text[::-1],
        expected_origin=tuple(run.origin),
        target_bbox=tuple(run.bbox),
    )


def _preview_target(c: Context) -> None:
    from model.pdf_text_edit import derive_tier0_preview_target

    run = _run(c)
    derive_tier0_preview_target(
        c.model, page_num=c.page.page_num, rect=_visual_rect(c), original_text=run.text,
        target_span_id=run.span_id, target_mode="run",
    )


def _preview_session(c: Context) -> None:
    """What the controller runs when an inline editor opens (``PDFController`` plan preview)."""
    from model.text_commit.preview import open_preview_session

    open_preview_session(
        c.model.doc, c.page.page_num - 1, "u1", password=c.model.password, serialize=c.model.serialize_document_bytes,
    )


def _visual_rect(c: Context) -> Any:
    import fitz
    from model.geometry import unrotated_to_visual_rect

    return fitz.Rect(unrotated_to_visual_rect(c.model.doc[c.page.page_num - 1], fitz.Rect(_run(c).bbox)))


def _ocr_keys(c: Context) -> None:
    snapshot = c.model.capture_worker_snapshot_bytes()
    c.model.ocr_source_keys_from_snapshot(snapshot, [p.page_num for p in c.pages])


# Entry name -> (scope, call).  A key is the public name; "tools.x.y" names a tool method; "+" marks a helper below an
# entry that is driven on its own.  scope "doc": once per file; "page": once per sampled page.
READERS: dict[str, tuple[str, Reader]] = {
    # whole document
    "list_sessions": ("doc", lambda c: c.model.list_sessions()),
    "get_toc": ("doc", lambda c: c.model.get_toc()),
    "get_toc_rows": ("doc", lambda c: c.model.get_toc_rows()),
    "get_editable_metadata": ("doc", lambda c: c.model.get_editable_metadata()),
    "has_unsaved_changes": ("doc", lambda c: c.model.has_unsaved_changes()),
    "active_document_is_encrypted": ("doc", lambda c: c.model.active_document_is_encrypted()),
    "get_print_watermarks": ("doc", lambda c: c.model.get_print_watermarks()),
    "tools.annotation.get_all_annotations": ("doc", lambda c: c.model.tools.annotation.get_all_annotations()),
    "tools.watermark.get_watermarks": ("doc", lambda c: c.model.tools.watermark.get_watermarks()),
    "tools.ocr.store": ("doc", lambda c: c.model.tools.ocr.store()),
    "save_maintenance_pages": ("doc", lambda c: c.model.save_maintenance_pages()),
    "paragraph_line_spacing": ("page", lambda c: c.model.paragraph_line_spacing(c.page.page_num, _run(c).span_id)),
    "build_pdf_audit_report": ("doc", _audit),
    "capture_worker_snapshot_bytes": ("doc", lambda c: c.model.capture_worker_snapshot_bytes()),
    "capture_published_snapshot": ("doc", lambda c: c.model.capture_published_snapshot()),
    "capture_session_transfer_bytes": ("doc", lambda c: c.model.capture_session_transfer_bytes()),
    "capture_print_snapshot_bytes": ("doc", lambda c: c.model.capture_print_snapshot_bytes()),
    "capture_optimize_source": ("doc", lambda c: c.model.capture_optimize_source(c.sid)),
    "capture_page_state": ("doc", lambda c: c.model.capture_page_state()),
    "ocr_source_keys_from_snapshot": ("doc", _ocr_keys),
    "build_print_snapshot": ("doc", lambda c: c.model.build_print_snapshot(c.path("print.pdf"))),
    "write_pruned_live_copy": ("doc", lambda c: c.model.write_pruned_live_copy(c.path("pruned.pdf"), garbage=3)),
    "cached_isolated_copy": ("doc", _isolated),
    "serialize_document_bytes": ("doc", _serialize),
    "+current_document_size_bytes": ("doc", _size),
    "+build_working_doc_for_optimized_copy": ("doc", _working_doc),
    "compose_merged_document": ("doc", lambda c: c.model.compose_merged_document([{"source_kind": "current"}]).close()),
    "save_optimized_copy": ("doc", _optimized_copy),
    "save_optimized_copy_from_snapshot": ("doc", _optimized_from_snapshot),
    "export_pages": ("doc", lambda c: c.model.export_pages([p.page_num for p in c.pages], str(c.path("export.pdf")))),
    "export_pages:image": (
        "doc",
        lambda c: c.model.export_pages([c.pages[0].page_num], str(c.path("export.png")), as_image=True, dpi=36),
    ),
    # one page: rendering and labels
    "get_page_label": ("page", lambda c: c.model.get_page_label(c.page.page_num)),
    "get_page_pixmap": ("page", lambda c: c.model.get_page_pixmap(c.page.page_num, scale=0.3)),
    "get_page_snapshot": ("page", lambda c: c.model.get_page_snapshot(c.page.page_num, scale=0.3)),
    "get_thumbnail": ("page", lambda c: c.model.get_thumbnail(c.page.page_num)),
    "detect_page_skew": ("page", lambda c: c.model.detect_page_skew(c.page.page_num, max_angle=1.0, step=1.0)),
    # one page: text
    "ensure_page_index_built": ("page", lambda c: c.model.ensure_page_index_built(c.page.page_num)),
    "refresh_structural_indexes": ("page", lambda c: c.model.refresh_structural_indexes([c.page.page_num])),
    "get_text_blocks": ("page", lambda c: c.model.get_text_blocks(c.page.page_num - 1)),
    "get_text_targets": (
        "page", lambda c: c.model.get_text_targets(c.page.page_num - 1, "paragraph", blocks_fallback=True),
    ),
    "get_text_info_at_point": (
        "page", lambda c: c.model.get_text_info_at_point(c.page.page_num, c.page.centre),
    ),
    "get_text_in_rect": ("page", lambda c: c.model.get_text_in_rect(c.page.page_num, c.page.rect)),
    "get_text_selection_bounds": ("page", lambda c: c.model.get_text_selection_bounds(c.page.page_num, c.page.rect)),
    "get_text_selection_snapshot": (
        "page", lambda c: c.model.get_text_selection_snapshot(c.page.page_num, c.page.rect),
    ),
    "get_text_selection_snapshot_from_run": (
        "page",
        lambda c: c.model.get_text_selection_snapshot_from_run(c.page.page_num, _run(c).span_id, c.page.centre),
    ),
    "get_text_selection_lines": (
        "page", lambda c: c.model.get_text_selection_lines(c.page.page_num, _run(c).span_id, c.page.centre),
    ),
    "get_char_context_at_point": (
        "page", lambda c: c.model.get_char_context_at_point(c.page.page_num, c.page.centre),
    ),
    "get_chars_in_run": ("page", lambda c: c.model.get_chars_in_run(c.page.page_num, _run(c).span_id)),
    "get_render_width_for_edit": (
        "page", lambda c: c.model.get_render_width_for_edit(c.page.page_num, c.page.rect),
    ),
    "visual_rect_to_unrotated": ("page", lambda c: c.model.visual_rect_to_unrotated(c.page.page_num, c.page.rect)),
    "tools.search.search_page": ("page", lambda c: c.model.tools.search.search_page(c.page.page_num, c.word)),
    "tools.annotation.get_text_bounds": (
        "page", lambda c: c.model.tools.annotation.get_text_bounds(c.page.page_num, c.page.rect),
    ),
    "+derive_tier0_preview_target": ("page", _preview_target),
    "get_tiered_commit_engine": ("page", _prepare_edit),
    "+open_preview_session": ("page", _preview_session),
    # one page: objects, images, OCR, vectors
    "get_object_info_at_point": (
        "page", lambda c: c.model.get_object_info_at_point(c.page.page_num, c.page.centre),
    ),
    "has_ocr_layer": ("page", lambda c: c.model.has_ocr_layer(c.page.page_num)),
    "ocr_text_at": ("page", lambda c: c.model.ocr_text_at(c.page.page_num, c.page.centre)),
    "edits_need_a_refused_write": ("page", lambda c: c.model.edits_need_a_refused_write()),
    "refuse_unsavable_rewrite": ("page", lambda c: c.model.refuse_unsavable_rewrite()),
    "image_scan_input": ("page", lambda c: c.model.image_scan_input(c.page.page_num)),
    "image_scan_set_key": ("page", lambda c: c.model.image_scan_set_key(c.page.page_num)),
    "image_scan_lookup": ("page", lambda c: c.model.image_scan_lookup(c.page.page_num)),
    "image_scan_jobs": ("page", lambda c: c.model.image_scan_jobs(c.page.page_num)),
    "ocr_source_key": ("page", lambda c: c.model.ocr_source_key(c.page.page_num)),
    "vector_page_source": ("page", lambda c: c.model.vector_page_source(c.page.page_num)),
    "vector_page_capture": ("page", lambda c: c.model.vector_page_capture(c.page.page_num)),
    "vector_select": ("page", _vector_pick),
    # whole document again, and last
    "tools.search.search_text": ("doc", lambda c: c.model.tools.search.search_text(c.word)),
}


# ------------------------------------------------------------------------------------------------ one file


def sample_pages(doc: Any, limit: int = 400) -> tuple[list[int], dict[str, int]]:
    """First two, last, up to three pages per kind of /Rotate, one page with annotations; and the /Rotate census."""
    count = len(doc)
    chosen = [0, 1, count - 1]
    census: collections.Counter[str] = collections.Counter()
    annotated = False
    for i in range(min(count, limit)):
        try:
            xref = doc.page_xref(i)
            own = doc.xref_get_key(xref, "Rotate")
            page = doc[i]
            shown = page.rotation
        except Exception:  # noqa: BLE001
            census["unreadable"] += 1
            continue
        if shown:
            kind = "inherited" if own[0] == "null" else "indirect" if own[0] == "xref" else "own"
            if kind == "own" and own[1] not in ("90", "180", "270"):
                kind = "odd"
            census[kind] += 1
            if census[kind] <= 3:
                chosen.append(i)
        elif own[0] not in ("null",) and own[1] != "0":
            census["odd-unrotated"] += 1
            if census["odd-unrotated"] <= 3:
                chosen.append(i)
        if not annotated and doc.xref_get_key(xref, "Annots")[0] != "null":
            annotated = True
            chosen.append(i)
    return sorted({i for i in chosen if 0 <= i < count}), dict(census)


def _open_raw(path: Path) -> tuple[Any, str | None]:
    """(authenticated raw handle, password).  ``needs_pass`` is read once, before authenticating (R9 M9-1)."""
    import fitz

    doc = fitz.open(str(path))
    if not doc.needs_pass:
        return doc, None
    for word in CORPUS_PASSWORDS:
        if doc.authenticate(word):
            return doc, word
    doc.close()
    raise PermissionError("no documented password opens it")


def _short(exc: BaseException) -> str:
    return f"{type(exc).__name__}: {str(exc)[:160]}"


class FileRun:
    """All legs on one file."""

    def __init__(self, path: Path, scratch: Path, recorder: WriteRecorder, *, edited: bool = False) -> None:
        self.path, self.scratch, self.recorder, self.edited = path, scratch, recorder, edited
        self.password: str | None = None
        self.model: Any = None
        self.start: Light | None = None
        self.content: Content | None = None
        self.result: dict[str, Any] = {}
        self.targets: list[PageTarget] = []
        self.opens = 0

    # -- handles

    def fresh(self) -> Any:
        from model.pdf_model import PDFModel

        self.drop()
        model = PDFModel()
        model.open_pdf(str(self.path), password=self.password)
        self.opens += 1
        self.model = model
        if self.edited:  # a session with unsaved work takes other branches (no file-backed shortcut, an overlay)
            self._edit(model)
        state = light_state(model.doc)
        if self.start is None or self.edited:
            self.start = state
            if self.edited and state.length <= MAX_FULL_DIGEST_SLOTS:
                self.content = content_state(model.doc)  # an annotation carries its time: no two sessions are equal
        elif state != self.start:
            self.result.setdefault("unstable_open", []).append(self.start.changes(state))
            self.start = state
        self.recorder.target = model.doc
        self.recorder.calls.clear()
        return model

    @staticmethod
    def _edit(model: Any) -> None:
        import fitz

        with contextlib.suppress(Exception):
            model.tools.annotation.add_rect(1, fitz.Rect(20, 20, 60, 60), stroke_color=(1, 0, 0, 1), fill_color=None)
        with contextlib.suppress(Exception):
            model.tools.watermark.add_watermark(pages=[1], text="U1")

    def drop(self) -> None:
        self.recorder.target = None
        if self.model is not None:
            with contextlib.suppress(Exception):
                self.model.close()
            self.model = None

    # -- legs

    def source_leg(self) -> bool:
        """The file as PyMuPDF reads it, the typed census, and one MuPDF write of it compared by type and by pixels."""
        import fitz
        from model import doc_bytes

        try:
            raw, self.password = _open_raw(self.path)
        except PermissionError as exc:
            self.result.update(outcome="needs_password", error=_short(exc))
            return False
        except Exception as exc:  # noqa: BLE001
            self.result.update(outcome="refused", error=_short(exc))
            return False
        try:
            if not raw.is_pdf or len(raw) == 0:
                self.result.update(outcome="refused", error="not a PDF or no pages")
                return False
            before = light_state(raw)
            pages, census = sample_pages(raw)
            loaded = light_state(raw)
            self.result.update(
                pages=len(raw), sampled=len(pages), rotate=census, slots=before.length, raw_repaired=before.repaired,
                encrypted=doc_bytes.source_is_encrypted(raw),
                objstm=sum(1 for row in layout_of(raw) if row is not None and row[0] == "o"),
                page_load=before.changes(loaded),
            )
            self.sample = pages
            if before.length <= MAX_FULL_DIGEST_SLOTS:
                self._write_leg(raw, pages, fitz)
        finally:
            raw.close()
        return True

    def _write_leg(self, raw: Any, pages: list[int], fitz: Any) -> None:
        from model import doc_bytes

        source = content_state(raw, streams=False)
        keys: collections.Counter[str] = collections.Counter()
        for whole in source.integral.values():
            keys.update(key for _leaf, key, _value in whole)
        self.result["integral_reals"] = dict(keys.most_common(40))
        self.source_content = source
        try:
            copy = doc_bytes.open_isolated_copy(raw, self.password)
        except Exception as exc:  # noqa: BLE001
            self.result["write_error"] = _short(exc)
            return
        try:
            after = content_state(copy, streams=False)
            retyped: collections.Counter[str] = collections.Counter()
            for xref, whole in source.integral.items():
                if xref in after.rows and after.rows[xref][0] == source.rows[xref][0] and xref not in after.integral:
                    retyped.update(key for _leaf, key, _value in whole)
            self.result["retyped"] = dict(retyped.most_common(40))
            drawn = []
            for i in pages:
                with contextlib.suppress(Exception):
                    a = raw[i].get_pixmap(matrix=fitz.Matrix(RENDER_SCALE, RENDER_SCALE))
                    b = copy[i].get_pixmap(matrix=fitz.Matrix(RENDER_SCALE, RENDER_SCALE))
                    if (a.width, a.height) != (b.width, b.height):
                        drawn.append([i, -1, -1])
                    elif a.samples != b.samples:
                        deltas = [abs(x - y) for x, y in zip(a.samples, b.samples, strict=True)]
                        drawn.append([i, sum(1 for d in deltas if d), max(deltas)])
            self.result["write_changes_pixels"] = drawn
        finally:
            copy.close()

    def open_leg(self) -> bool:
        """The session's handle right after ``open_pdf`` against the file."""
        try:
            model = self.fresh()
        except Exception as exc:  # noqa: BLE001
            self.result.update(outcome="refused_by_app", error=_short(exc))
            return False
        assert self.start is not None
        backing = "file" if model._backing_file(model.doc) is not None else "memory"
        row: dict[str, Any] = {"backing": backing, "dirty": self.start.dirty, "slots": self.start.length}
        if self.start.length <= MAX_FULL_DIGEST_SLOTS:
            if not self.edited:
                self.content = content_state(model.doc)
            settled = light_state(model.doc)
            if settled != self.start:  # null control: loading everything must change nothing after the open-time walk
                row["null_control"] = self.start.changes(settled)
                self.start = settled
            source = getattr(self, "source_content", None)
            if source is not None and self.content is not None and self.start.length == self.result.get("slots"):
                diff = Content({x: (r[0], r[1], 0) for x, r in self.content.rows.items()}, {}, "").diff(
                    Content(source.rows, {}, "")
                )
                row["content_vs_file"] = {name: len(xrefs) for name, xrefs in diff.items()}
        self.result["open"] = row
        return True

    def scout(self) -> None:
        """Points and runs per sampled page, found on a handle that is thrown away."""
        import fitz
        from model.geometry import unrotated_to_visual_rect

        words: list[str] = []
        for i in self.sample:
            page = self.model.doc[i]
            rect = fitz.Rect(page.rect)
            target = PageTarget(i + 1, page.rotation, rect, (rect.tl + rect.br) / 2)
            with contextlib.suppress(Exception):
                self.model.ensure_page_index_built(i + 1)
                runs = [r for r in self.model.block_manager.get_runs(i) if (r.text or "").strip()]
                if runs:
                    target.run = runs[0]
                    box = fitz.Rect(unrotated_to_visual_rect(page, fitz.Rect(runs[0].bbox)))
                    target.centre = (box.tl + box.br) / 2
                    words += runs[0].text.split()
            self.targets.append(target)
        self.word = next((w for w in words if len(w) >= 3 and w.isascii()), "the")

    def readers_leg(self) -> None:
        findings: list[dict[str, Any]] = []
        errors: dict[str, str] = {}
        driven: collections.Counter[str] = collections.Counter()
        small = self.path.stat().st_size < 3_000_000 and (self.start is None or self.start.length < 6_000)
        self.fresh()
        for name, (scope, call) in READERS.items():
            if name == "tools.search.search_text" and self.result["pages"] > 60:
                continue
            for target in self.targets if scope == "page" else self.targets[:1]:
                context = Context(self.model, target, self.targets, self.scratch, self.word, small)
                try:
                    call(context)
                    driven[name] += 1
                except NotApplicable:
                    continue
                except Exception as exc:  # noqa: BLE001 - a reader that refuses still must not have written
                    errors.setdefault(name, _short(exc))
                finding = self.judge(name, target)
                if finding is not None:
                    findings.append(finding)
                    self.fresh()
        if self.content is not None and self.model is not None:
            tail = self.content.diff(content_state(self.model.doc))
            if tail:
                self.result["unattributed_content"] = {k: v[:20] for k, v in tail.items()}
        self.result.update(findings=findings, reader_errors=errors, driven=dict(driven), opens=self.opens)

    def judge(self, name: str, target: PageTarget) -> dict[str, Any] | None:
        assert self.start is not None
        now = light_state(self.model.doc)
        changed = self.start.changes(now)
        writes = self.recorder.take()
        if not changed and not writes:
            return None
        row: dict[str, Any] = {"reader": name, "changed": changed, "writes": writes}
        if target is not None and READERS[name][0] == "page":
            row.update(page=target.page_num, rotation=target.rotation)
        if changed and self.content is not None:
            diff = self.content.diff(content_state(self.model.doc))
            if diff:
                row["content"] = {k: v[:12] for k, v in diff.items()}
        return row

    def run(self) -> dict[str, Any]:
        try:
            if self.source_leg() and self.open_leg():
                self.scout()
                self.readers_leg()
                self.result["outcome"] = "ok"
        finally:
            self.drop()
        return self.result


# ------------------------------------------------------------------------------------------------ child and driver


def child(args: argparse.Namespace) -> int:
    code_root = Path(args.code_root).resolve()
    sys.path.insert(0, str(code_root))
    logging.disable(logging.CRITICAL)
    import fitz

    fitz.TOOLS.mupdf_display_errors(False)
    fitz.TOOLS.mupdf_display_warnings(False)
    import model.pdf_model  # noqa: F401 - the production patches go in first
    from scripts.pytest_write_guard import MUTATORS

    recorder = WriteRecorder(code_root)
    recorder.install(MUTATORS)
    todo = json.loads(Path(args.child).read_text(encoding="utf-8"))
    with open(args.results, "a", encoding="utf-8") as out, tempfile.TemporaryDirectory(dir=args.out) as scratch:
        for key, path in todo:
            out.write(json.dumps({"start": key, "at": time.time()}) + "\n")
            out.flush()
            began = time.perf_counter()
            # where a file that runs into the time limit was (the parent ends the process at the limit)
            stacks = open(Path(args.out) / f"stack.{key}.txt", "w", encoding="utf-8")  # noqa: SIM115
            faulthandler.dump_traceback_later(max(1.0, args.timeout * 0.9), file=stacks)
            copy = Path(scratch) / f"{key}.pdf"
            shutil.copyfile(path, copy)
            try:
                row = FileRun(copy, Path(scratch), recorder, edited=args.edited).run()
            except Exception as exc:  # noqa: BLE001 - the tool's own failure is an outcome, not a silent gap
                import traceback

                row = {"outcome": "tool_error", "error": _short(exc), "trace": traceback.format_exc()[-1200:]}
            faulthandler.cancel_dump_traceback_later()
            stacks.close()
            if not Path(stacks.name).stat().st_size:
                Path(stacks.name).unlink()
            row.update(key=key, seconds=round(time.perf_counter() - began, 2))
            out.write(json.dumps(row) + "\n")
            out.flush()
            for left in Path(scratch).iterdir():
                with contextlib.suppress(OSError):
                    left.unlink()
    return 0


def read_results(folder: Path) -> dict[str, dict[str, Any]]:
    done: dict[str, dict[str, Any]] = {}
    for name in sorted(folder.glob("results.*.jsonl")):
        for line in name.read_text(encoding="utf-8").splitlines():
            with contextlib.suppress(json.JSONDecodeError):
                row = json.loads(line)
                if "start" not in row:
                    done[row["key"]] = row
    return done


def build_manifest(corpus: Path) -> dict[str, dict[str, Any]]:
    manifest: dict[str, dict[str, Any]] = {}
    for path in sorted(corpus.rglob("*")):
        if path.suffix.lower() != ".pdf" or not path.is_file():
            continue
        digest = hashlib.sha256(path.read_bytes()).hexdigest()[:16]
        row = manifest.setdefault(digest, {"paths": [], "size": path.stat().st_size})
        row["paths"].append(str(path))
    return manifest


def _worker(slot: int, queue: list[list[Any]], lock: threading.Lock, args: argparse.Namespace) -> None:
    out = Path(args.out)
    results = out / f"results.{slot}.jsonl"
    turn = 0
    while True:
        with lock:
            batch = [queue.pop(0) for _ in range(min(args.batch, len(queue)))]
        if not batch:
            return
        while batch:
            turn += 1
            todo = out / f"todo.{slot}.json"
            todo.write_text(json.dumps(batch), encoding="utf-8")
            command = [
                sys.executable, str(Path(__file__).resolve()), "--child", str(todo), "--results", str(results),
                "--out", str(out), "--code-root", args.code_root, "--timeout", str(args.timeout),
                *(["--edited"] if args.edited else []),
            ]
            process = subprocess.Popen(command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            stuck = False
            while process.poll() is None:
                time.sleep(1.0)
                done, started = read_one(results)
                open_files = [k for k, _ in batch if k in started and k not in done]
                if open_files and time.time() - started[open_files[0]] > args.timeout:
                    process.kill()  # this tool's own child
                    process.wait()
                    stuck = True
            done, started = read_one(results)
            left = [item for item in batch if item[0] not in done]
            if left:
                key = next((k for k, _ in left if k in started), left[0][0])
                row = {"key": key, "outcome": "timeout" if stuck else "crash", "exit": process.returncode}
                with open(results, "a", encoding="utf-8") as handle:
                    handle.write(json.dumps(row) + "\n")
                left = [item for item in left if item[0] != key]
            batch = left


def read_one(path: Path) -> tuple[set[str], dict[str, float]]:
    done: set[str] = set()
    started: dict[str, float] = {}
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines()[-400:]:
            with contextlib.suppress(json.JSONDecodeError):
                row = json.loads(line)
                if "start" in row:
                    started[row["start"]] = row["at"]
                else:
                    done.add(row["key"])
    return done, started


def summarize(out: Path, manifest: dict[str, dict[str, Any]]) -> dict[str, Any]:
    done = read_results(out)
    outcomes = collections.Counter(row.get("outcome", "?") for row in done.values())
    by_reader: dict[str, collections.Counter[str]] = collections.defaultdict(collections.Counter)
    sites: collections.Counter[str] = collections.Counter()
    for row in done.values():
        for finding in row.get("findings", ()):
            kind = "+".join(finding["changed"]) or "transient"
            if finding.get("content"):
                kind += " CONTENT:" + ",".join(sorted(finding["content"]))
            by_reader[finding["reader"]][kind] += 1
            for label, site, via, _n in finding["writes"]:
                sites[f"{label} @ {site}" + (f" via {via}" if via else "")] += 1
    return {
        "files": sum(len(v["paths"]) for v in manifest.values()),
        "distinct": len(manifest),
        "done": len(done),
        "outcomes": dict(outcomes),
        "pages": sum(row.get("pages", 0) for row in done.values()),
        "sampled_pages": sum(row.get("sampled", 0) for row in done.values()),
        "reader_calls": sum(sum(row.get("driven", {}).values()) for row in done.values()),
        "by_reader": {name: dict(kinds) for name, kinds in sorted(by_reader.items())},
        "write_sites": dict(sites.most_common()),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--corpus")
    parser.add_argument("--out", required=True)
    parser.add_argument("--code-root", default=str(HERE))
    parser.add_argument("--workers", type=int, default=3)
    parser.add_argument("--batch", type=int, default=25)
    parser.add_argument("--limit", type=int, default=0, help="a stratified sample of this many files")
    parser.add_argument("--only", nargs="*", default=[], help="keys of the files to run (a file name's key is in manifest.json)")
    parser.add_argument("--timeout", type=float, default=FILE_TIMEOUT_S, help="seconds a file may take")
    parser.add_argument("--edited", action="store_true", help="add an annotation and a watermark before the readers run")
    parser.add_argument("--summary", action="store_true", help="only print the summary of a finished run")
    parser.add_argument("--child")
    parser.add_argument("--results")
    args = parser.parse_args(argv)
    if args.child:
        return child(args)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    listing = out / "manifest.json"
    if not listing.exists():
        listing.write_text(json.dumps(build_manifest(Path(args.corpus)), indent=0), encoding="utf-8")
    manifest = json.loads(listing.read_text(encoding="utf-8"))
    if not args.summary:
        done = read_results(out)
        keys = sorted(args.only or manifest)  # digest order: every folder of the corpus is mixed
        if args.limit:
            keys = keys[:: max(1, len(keys) // args.limit)][: args.limit]
        queue = [[key, manifest[key]["paths"][0]] for key in keys if key not in done]
        lock = threading.Lock()
        threads = [
            threading.Thread(target=_worker, args=(slot, queue, lock, args)) for slot in range(args.workers)
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
    print(json.dumps(summarize(out, manifest), indent=1, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
