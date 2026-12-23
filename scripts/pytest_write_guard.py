"""Write-effect guard (plans/doc-mutation-gate-proposal.md 4.2, guard 2): a pytest plugin that makes production code
red when it writes the LIVE document handle outside the write gate.

The static guard in ``test_vector_write_gate.py`` reads source and misses what it cannot see (delegations,
``controller/``, free functions).  This one watches the effect: the mutators of ``fitz.Document``, ``Page``, ``Annot``
and ``Widget`` are wrapped for the whole test process, and a call is a finding when

* its direct caller is production code (``model/``, ``controller/``, ``utils/``, ``view/``, ``src/``; never a test, never
  PyMuPDF itself, so a mutator that calls other mutators is judged once, at the production call site),
* the receiver is (a page or annotation of) the active handle of some live ``PDFModel``, and
* the model's write gate is idle: no lease, no ``@gated`` call running, no ``CommandManager`` step in progress.

Three more watched paths (B7 step 7): an exact key write (``utils.pdf_object_source``, ``pdf_dict_puts``, also through
the ``exact_set_key`` instance patch), attributed to the production function that asked for it; the SOURCE document of a
graft that is not content-only; and ANY write to the published handle while a vector delete / undo / redo holds the
lease and has not published: that transaction writes a private draft only, so the writer is a handler its pump let run.

A finding fails the test at teardown (``UngatedLiveHandleWrite``) unless its (SITE, ENTRY) pair (``path:qualified
function`` of the write, and of the outermost production function above it) is in ``_KNOWN_UNGATED_SITES``, which may
only shrink (pinned by ``test_write_guard.py``); a write inside a vector transaction is never excused.  Setting
``PDF_EDITOR_WRITE_GUARD_REPORT`` to a file path switches the guard to record mode (one JSON line per finding, no
failure, written to ``<path>.<pid>`` so concurrent children never share a file), which is how the allowlist is
discovered; run it through ``scripts/run_suite.py``.

The error text is the instruction: route the write through a gated entry or a command.
"""
from __future__ import annotations

import functools
import inspect
import json
import os
import sys
import threading
import weakref
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[1]
REPORT_ENV = "PDF_EDITOR_WRITE_GUARD_REPORT"
_PRODUCTION_DIRS = ("model", "controller", "utils", "view", "src")

# fitz class name -> the methods that change a document.  ``save`` / ``saveIncr`` / ``ez_save`` are NOT here: serializing
# the live handle is a read (it may move the xref layout, never the content); the purity matrix in
# ``test_live_handle_isolation.py`` owns it.  (Wrapping ``Document.save`` would also hide its ``__globals__`` from
# ``model.doc_bytes.install_page_mode_preserving_prelude``.)
MUTATORS: dict[str, tuple[str, ...]] = {
    "Document": (
        "add_layer add_ocg bake copy_page del_toc_item del_xml_metadata delete_page delete_pages embfile_add embfile_del "
        "embfile_upd fullcopy_page get_new_xref insert_file insert_page insert_pdf move_page new_page recolor "
        "scrub select set_language set_layer set_layer_ui_config set_markinfo set_metadata set_oc "
        "set_ocmd set_page_labels set_pagelayout set_pagemode set_toc set_toc_item set_xml_metadata subset_fonts "
        "switch_layer update_object update_stream xref_copy xref_set_key"
    ).split(),
    "Page": (
        "add_caret_annot add_circle_annot add_file_annot add_freetext_annot add_highlight_annot add_ink_annot "
        "add_line_annot add_polygon_annot add_polyline_annot add_rect_annot add_redact_annot add_squiggly_annot "
        "add_stamp_annot add_strikeout_annot add_text_annot add_underline_annot add_widget apply_redactions "
        "clean_contents delete_annot delete_image delete_link delete_widget draw_bezier draw_circle draw_curve "
        "draw_line draw_oval draw_polyline draw_quad draw_rect draw_sector draw_squiggle draw_zigzag insert_font "
        "insert_htmlbox insert_image insert_link insert_text insert_textbox remove_rotation set_artbox "
        "set_bleedbox set_contents set_cropbox set_language set_mediabox set_rotation set_trimbox show_pdf_page "
        "update_link wrap_contents"
    ).split(),
    "Annot": (
        "delete_responses set_apn_bbox set_apn_matrix set_blendmode set_border set_colors set_flags set_info "
        "set_irt_xref set_language set_line_ends set_name set_oc set_opacity set_open set_popup set_rect "
        "set_rotation update update_file"
    ).split(),
    "Widget": "reset update".split(),
}

# (SITE, ENTRY) pairs (``relative/path.py:Qualified.function``) that write the live handle outside the gate today, each
# with the reason it is not routed yet.  ONLY SHRINKS: a pair leaves when the path is routed through a gated entry or a
# command (test_write_guard.py pins both counts).  From the Windows --full record run of 2026-12-23 (B7 step 7), each
# pair triaged against its production callers; no finding of that run was inside a vector transaction.
_TEST_DRIVEN = (
    "a test calls {entry} directly, below the gate (record run); its production callers are {callers}, and no finding "
    "came through them"
)
_EDIT = "PDFModel.edit_text and the gated object operations"
_RESTORE_ANNOTS_ENTRY = "model/tools/annotation_tool.py:AnnotationTool._restore_annots"
_RESTORE_ANNOTS = _TEST_DRIVEN.format(entry="AnnotationTool._restore_annots", callers=_EDIT)
_PUSH_DOWN_ENTRY = "model/pdf_model.py:PDFModel._push_down_overlapping_text"
_REDACT_INSERT_ENTRY = "model/pdf_model.py:PDFModel._apply_redact_insert"
_INSERT_ENTRIES = (_PUSH_DOWN_ENTRY, _REDACT_INSERT_ENTRY)
_PUSH_DOWN = _TEST_DRIVEN.format(entry="PDFModel._push_down_overlapping_text / _apply_redact_insert", callers="PDFModel.edit_text")
_SNAPSHOT_ENTRY = "model/pdf_model.py:PDFModel._restore_page_from_snapshot"
_SNAPSHOT = _TEST_DRIVEN.format(
    entry="PDFModel._restore_page_from_snapshot, or an EditTextCommand without a CommandManager",
    callers="the commands a CommandManager runs and edit_text's rollback",
)
_IMAGE_DELETE_ENTRY = "model/pdf_object_ops.py:_remove_native_image_invocation"
_IMAGE_DELETE = _TEST_DRIVEN.format(entry="_remove_native_image_invocation", callers="_delete_object_impl (gated delete_object)")
_ROTATED_READ = (
    "REAL READ PATH, open defect (text-fidelity code, the owner decides): on a rotated page content_textpage sets "
    "/Rotate to 0 and back on the LIVE page, which flips doc.is_dirty and can leave an inherited or odd /Rotate "
    "rewritten (pinned by test_write_guard.py).  Kept out of an unpublished vector transaction by "
    "ensure_page_index_built's deferral (D62); there it is always a finding"
)
_KNOWN_UNGATED: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    ("model/page_content_text.py:content_textpage", _ROTATED_READ, (
        "controller/pdf_controller.py:PDFController._schedule_index_batch.<locals>.<lambda>",
        "model/pdf_model.py:PDFModel.ensure_page_index_built",
        "model/pdf_model.py:PDFModel.get_char_context_at_point",
        "model/pdf_model.py:PDFModel.get_text_in_rect",
        "model/pdf_model.py:PDFModel.get_text_selection_lines",
        "model/pdf_model.py:PDFModel.get_text_selection_snapshot",
        "model/pdf_text_edit.py:derive_tier0_preview_target",
        "view/pdf_view.py:PDFView._prewarm_step.<locals>.<lambda>",
        "view/text_editing.py:PreviewBackedInlineTextEditor._regenerate_preview",
        "view/text_inline_action_bar.py:EditorMoveGrip.mouseReleaseEvent",
        # no production caller, or below the entries above; a test calls them directly
        "model/pdf_model.py:PDFModel.get_chars_in_run",
        "model/page_content_text.py:content_text",
        "model/text_block.py:TextBlockManager.rebuild_page",
        "model/text_block.py:extract_page_entry",
    )),
    (
        "model/text_commit/interpretation.py:interpret_page",
        "the same transient Page.set_rotation; a test calls it on the live page, production (verify.py, preview.py) was "
        "not seen writing outside the gate",
        ("model/text_commit/interpretation.py:interpret_page",),
    ),
    ("model/annot_geometry.py:set_annot_page_rect", _RESTORE_ANNOTS, (_RESTORE_ANNOTS_ENTRY,)),
    ("model/tools/annotation_tool.py:AnnotationTool._copy_annot_info", _RESTORE_ANNOTS, (_RESTORE_ANNOTS_ENTRY,)),
    ("model/tools/annotation_tool.py:AnnotationTool._restore_annot_entries", _RESTORE_ANNOTS, (_RESTORE_ANNOTS_ENTRY,)),
    ("model/tools/annotation_tool.py:AnnotationTool._reattach_annot", _RESTORE_ANNOTS, (_RESTORE_ANNOTS_ENTRY, _PUSH_DOWN_ENTRY)),
    # seen since the guard knows xref_set_key_exact (F3): the write is as old as the function
    ("model/tools/annotation_tool.py:AnnotationTool._translate_annot", _RESTORE_ANNOTS, (_RESTORE_ANNOTS_ENTRY, _PUSH_DOWN_ENTRY)),
    ("model/pdf_object_ops.py:_remove_native_image_invocation", _IMAGE_DELETE, (_IMAGE_DELETE_ENTRY,)),
    ("model/pdf_object_ops.py:_write_flate_stream", _IMAGE_DELETE, (_IMAGE_DELETE_ENTRY,)),
    (
        "model/font_stream_compaction.py:compact_new_font_streams",
        _TEST_DRIVEN.format(entry="font_compaction_scope (as the insert helpers do)", callers=_EDIT),
        ("model/font_stream_compaction.py:font_compaction_scope",),
    ),
    ("model/font_stream_compaction.py:insert_htmlbox_tracked", _PUSH_DOWN, _INSERT_ENTRIES),
    ("model/off_axis_shows.py:restore_turned_shows", _PUSH_DOWN, (_PUSH_DOWN_ENTRY,)),
    ("model/pdf_text_edit.py:_redact_owned_glyphs", _PUSH_DOWN, _INSERT_ENTRIES),
    ("model/text_commit/transforms.py:insert_text_page_space", _PUSH_DOWN, _INSERT_ENTRIES),
    ("model/text_paint_state.py:_restyle_written", _PUSH_DOWN, _INSERT_ENTRIES),
    ("model/page_snapshot.py:_write_record", _SNAPSHOT, (
        _SNAPSHOT_ENTRY, "model/edit_commands.py:EditTextCommand.execute", "model/edit_commands.py:EditTextCommand.undo",
    )),
    ("model/page_snapshot.py:restore_page_graph", _SNAPSHOT, (_SNAPSHOT_ENTRY,)),
    (
        "model/pdf_model.py:PDFModel._reserve_xref_numbers",
        _TEST_DRIVEN.format(entry="PDFModel._raise_reserved_xref_length", callers="the gated page insert"),
        ("model/pdf_model.py:PDFModel._raise_reserved_xref_length",),
    ),
    (
        "model/text_commit/inspect.py:restore_stream_storage",
        _TEST_DRIVEN.format(entry="ToolManager.prepare_doc_for_save", callers="the gated save entries"),
        ("model/tools/manager.py:ToolManager.prepare_doc_for_save",),
    ),
    (
        "model/text_commit/patch.py:apply_patchset",
        _TEST_DRIVEN.format(
            entry="_attempt_tiered_commit, or EditTextCommand.undo without a CommandManager",
            callers="PDFModel.edit_text and the CommandManager",
        ),
        ("model/pdf_text_edit.py:_attempt_tiered_commit", "model/edit_commands.py:EditTextCommand.undo"),
    ),
)
_KNOWN_UNGATED_SITES: dict[tuple[str, str], str] = {
    (site, entry): reason for site, reason, entries in _KNOWN_UNGATED for entry in entries
}

_MODELS: weakref.WeakSet[Any] = weakref.WeakSet()
_state = threading.local()
_findings: list[tuple[str, str, str, str]] = []  # (mutator, site, test nodeid at the time, outermost production entry)
_current_test: list[str] = [""]
_installed = False


class UngatedLiveHandleWrite(RuntimeError):
    """Production code wrote the live document handle outside the write gate."""


def _norm(path: str) -> str:
    return os.path.normcase(os.path.abspath(path))


_ROOT_NORM = _norm(str(ROOT))
_TESTS_NORM = _norm(str(ROOT / "test_scripts")) + os.sep
_EXACT_SOURCE_NORM = _norm(str(ROOT / "utils" / "pdf_object_source.py"))
_PYMUPDF_DIR = os.path.normcase(os.path.join("", "site-packages", "pymupdf", ""))
# Tag of a finding made while a vector transaction held the lease and had not published (never allowlisted).
IN_VECTOR_TRANSACTION = "[inside an unpublished vector transaction]"


def production_site(filename: str, qualname: str) -> str | None:
    """``path:function`` when ``filename`` is production code of this repository, else ``None``."""
    path = _norm(filename)
    prefix = _ROOT_NORM + os.sep
    if not path.startswith(prefix):
        return None
    relative = path[len(prefix) :].replace(os.sep, "/")
    if relative.split("/", 1)[0] not in _PRODUCTION_DIRS:
        return None
    return f"{relative}:{qualname}"


def _live_gate(receiver: Any, cls_name: str) -> Any:
    """The write gate of the model whose active handle ``receiver`` is (or belongs to); ``None`` if it is no live handle."""
    try:
        if cls_name == "Document":
            doc = receiver
        elif cls_name == "Page":
            doc = receiver.parent
        else:  # Annot, Widget: a page's child
            doc = receiver.parent.parent
    except Exception:
        return None
    for model in list(_MODELS):
        gate = getattr(model, "write_gate", None)
        if gate is None:
            continue
        handles = [getattr(model, "_legacy_doc", None)]
        handles += [getattr(s, "doc", None) for s in getattr(model, "_sessions_by_id", {}).values()]
        if any(handle is doc for handle in handles):
            return gate
    return None


def _inside_a_write_context(gate: Any) -> bool:
    return bool(gate._lease is not None or gate._admitted or getattr(_state, "steps", 0) > 0)


def _inside_an_unpublished_vector_transaction(gate: Any) -> bool:
    """A vector delete / undo / redo holds the lease and has not swapped yet.  It writes its private draft only, so a
    write to the PUBLISHED handle now came from a handler its pump let run: the lease does not excuse it (D57).  A
    gated call admitted with that lease is the holder's own and does not count."""
    lease = gate._lease
    return bool(
        lease is not None and str(lease.kind).startswith("vector") and not lease.published and not gate._admitted
    )


def _note(label: str, site: str, receiver: Any, cls_name: str, frame: Any) -> None:
    gate = _live_gate(receiver, cls_name)
    if gate is None:
        return
    if _inside_an_unpublished_vector_transaction(gate):
        label = f"{label} {IN_VECTOR_TRANSACTION}"
    elif _inside_a_write_context(gate):
        return
    _findings.append((label, site, _current_test[0], _entry_site(frame)))


def _check(receiver: Any, cls_name: str, name: str) -> None:
    frame = sys._getframe(2)  # 0 = _check, 1 = the wrapper, 2 = whoever called the mutator
    site = production_site(frame.f_code.co_filename, frame.f_code.co_qualname)
    if site is not None:
        _note(f"{cls_name}.{name}", site, receiver, cls_name, frame)
        return
    reader = _reader_that_writes(frame)
    if reader is not None:
        gate = _live_gate(receiver, cls_name)
        if gate is not None and _inside_an_unpublished_vector_transaction(gate):
            called, caller = reader
            site = production_site(caller.f_code.co_filename, caller.f_code.co_qualname)
            _note(f"{cls_name}.{name} (in {called})", str(site), receiver, cls_name, caller)


def _reader_that_writes(frame: Any) -> tuple[str, Any] | None:
    """A PyMuPDF method that is no mutator but calls one: ``Page.get_textpage`` / ``get_text`` / ``get_texttrace`` /
    ``get_drawings`` / ``get_bboxlog`` / ``find_tables`` set a rotated page's /Rotate to 0 and back.  Returns
    ``(outermost PyMuPDF function, the production frame that called it)``; ``None`` when a test called it, or when a
    wrapped mutator is in between (judged there).  Used inside an unpublished vector transaction only: outside one such
    a read is the known text-fidelity class (TODOS 2026-12-19), not a D57 write."""
    called = ""
    while frame is not None and (
        _PYMUPDF_DIR in _norm(frame.f_code.co_filename)
        or frame.f_code.co_name == "_compat_get_text"  # pdf_model's rawdict shim IS fitz.Page.get_text
    ):
        called = frame.f_code.co_name
        frame = frame.f_back
    if frame is None or not called or production_site(frame.f_code.co_filename, "") is None:
        return None
    return called, frame


def _exact_write_frame(frame: Any) -> Any:
    """The production frame an exact key write belongs to: past ``utils/pdf_object_source.py`` itself and past
    PyMuPDF (whose methods reach it through the ``exact_set_key`` instance patch); ``None`` when a test wrote."""
    while frame is not None:
        path = _norm(frame.f_code.co_filename)
        if path.startswith(_TESTS_NORM):
            return None
        if path != _EXACT_SOURCE_NORM and production_site(path, "") is not None:
            return frame
        frame = frame.f_back
    return None


def _entry_site(frame: Any) -> str:
    """The OUTERMOST production function under the test: what the test called (a public entry, or an internal
    helper a unit test drives directly).  Recorded so the allowlist can be read for what it is."""
    entry = ""
    while frame is not None:
        filename = frame.f_code.co_filename
        site = production_site(filename, frame.f_code.co_qualname)
        if site is not None:
            entry = site
        elif _norm(filename).startswith(_TESTS_NORM):
            break
        frame = frame.f_back
    return entry


def _wrap_mutator(cls_name: str, name: str, original: Any) -> Any:
    @functools.wraps(original)
    def wrapper(self: Any, *args: Any, **kwargs: Any) -> Any:
        _check(self, cls_name, name)
        return original(self, *args, **kwargs)

    wrapper.__write_guard__ = True  # type: ignore[attr-defined]
    return wrapper


def _wrap_graft(name: str, original: Any) -> Any:
    """``insert_pdf`` / ``insert_file``: the receiver as every mutator, and the SOURCE document when the graft is not
    content-only (P3, measured: a default graft strips the source's widget /P and dirties it; with annots, links and
    widgets off it leaves every object of the source alone)."""
    signature = inspect.signature(original)
    source_name = list(signature.parameters)[1]
    carried = [flag for flag in ("annots", "links", "widgets") if flag in signature.parameters]

    @functools.wraps(original)
    def wrapper(self: Any, *args: Any, **kwargs: Any) -> Any:
        _check(self, "Document", name)
        try:
            bound = signature.bind(self, *args, **kwargs)
        except TypeError:
            return original(self, *args, **kwargs)  # the call itself raises, with its own message
        bound.apply_defaults()
        if name == "insert_file" or any(bound.arguments[flag] for flag in carried):
            frame = sys._getframe(1)
            site = production_site(frame.f_code.co_filename, frame.f_code.co_qualname)
            if site is not None:
                _note(f"Document.{name}(source)", site, bound.arguments[source_name], "Document", frame)
        return original(self, *args, **kwargs)

    wrapper.__write_guard__ = True  # type: ignore[attr-defined]
    return wrapper


def _wrap_exact_write(original: Any) -> Any:
    """``utils.pdf_object_source._set_object_value``: the one place an exact key write (``pdf_dict_puts``) happens,
    looked up when called, so it also catches ``from ... import xref_set_key_exact`` and the ``exact_set_key`` patch."""

    @functools.wraps(original)
    def wrapper(doc: Any, *args: Any, **kwargs: Any) -> Any:
        frame = _exact_write_frame(sys._getframe(1))
        if frame is not None:
            site = production_site(frame.f_code.co_filename, frame.f_code.co_qualname)
            _note("xref_set_key_exact", str(site), doc, "Document", frame)
        return original(doc, *args, **kwargs)

    wrapper.__write_guard__ = True  # type: ignore[attr-defined]
    return wrapper


def _wrap_step(original: Any) -> Any:
    @functools.wraps(original)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        _state.steps = getattr(_state, "steps", 0) + 1
        try:
            return original(*args, **kwargs)
        finally:
            _state.steps -= 1

    wrapper.__write_guard__ = True  # type: ignore[attr-defined]
    return wrapper


def install() -> None:
    """Wrap the mutators and the history steps once per process (idempotent)."""
    global _installed
    if _installed:
        return
    import fitz

    for cls_name, names in MUTATORS.items():
        cls = getattr(fitz, cls_name, None)
        if cls is None:
            continue
        for name in names:
            original = cls.__dict__.get(name)
            if original is None or getattr(original, "__write_guard__", False) or not callable(original):
                continue
            graft = cls_name == "Document" and name in ("insert_pdf", "insert_file")
            setattr(cls, name, _wrap_graft(name, original) if graft else _wrap_mutator(cls_name, name, original))
    from model.edit_commands import CommandManager
    from model.pdf_model import PDFModel
    from utils import pdf_object_source

    pdf_object_source._set_object_value = _wrap_exact_write(pdf_object_source._set_object_value)

    for step in ("execute", "record", "undo", "redo"):
        setattr(CommandManager, step, _wrap_step(getattr(CommandManager, step)))
    original_init = PDFModel.__init__

    @functools.wraps(original_init)
    def tracked_init(self: Any, *args: Any, **kwargs: Any) -> None:
        _MODELS.add(self)
        original_init(self, *args, **kwargs)

    PDFModel.__init__ = tracked_init  # type: ignore[method-assign]
    _installed = True  # only after every wrap succeeded: a half-installed guard must fail loudly, not run off


def pytest_configure(config: pytest.Config) -> None:
    # Before any fixture builds a model: a module- or session-scoped PDFModel must be tracked too.
    install()


def take_findings() -> list[tuple[str, str, str, str]]:
    """Return and clear the findings so far (for the guard's own tests)."""
    taken = list(_findings)
    _findings.clear()
    return taken


def unknown_findings(found: list[tuple[str, str, str, str]]) -> list[tuple[str, str, str, str]]:
    """The findings that fail a test: every write inside an unpublished vector transaction, and every other whose
    (site, entry) is not allowlisted."""
    return [
        f for f in found if f[0].endswith(IN_VECTOR_TRANSACTION) or (f[1], f[3]) not in _KNOWN_UNGATED_SITES
    ]


@pytest.fixture(autouse=True)
def _write_guard(request: pytest.FixtureRequest) -> Iterator[None]:
    install()
    _findings.clear()
    _current_test[0] = request.node.nodeid
    yield
    found = take_findings()
    if not found:
        return
    report = os.environ.get(REPORT_ENV)
    if report:
        # One file per process: the suite's children run side by side and appends to one file are not atomic.
        with open(f"{report}.{os.getpid()}", "a", encoding="utf-8") as handle:
            for mutator, site, test, entry in sorted(set(found)):
                handle.write(json.dumps({"mutator": mutator, "site": site, "test": test, "entry": entry}) + "\n")
        return
    unknown = sorted({(mutator, site, entry) for mutator, site, _, entry in unknown_findings(found)})
    if unknown:
        lines = "\n".join(f"  {site} calls {mutator}, reached through {entry}" for mutator, site, entry in unknown)
        raise UngatedLiveHandleWrite(
            "production code wrote the live document handle outside the write gate; route this write through a "
            f"gated entry or a command (model/write_gate.py):\n{lines}"
        )
