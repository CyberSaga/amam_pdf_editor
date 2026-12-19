"""Write-effect guard (plans/doc-mutation-gate-proposal.md 4.2, guard 2): a pytest plugin that makes production code
red when it writes the LIVE document handle outside the write gate.

The static guard in ``test_vector_write_gate.py`` reads source and misses what it cannot see (delegations,
``controller/``, free functions).  This one watches the effect: the mutators of ``fitz.Document``, ``Page``, ``Annot``
and ``Widget`` are wrapped for the whole test process, and a call is a finding when

* its direct caller is production code (``model/``, ``controller/``, ``utils/``, ``view/``, ``src/``; never a test, never
  PyMuPDF itself, so a mutator that calls other mutators is judged once, at the production call site),
* the receiver is (a page or annotation of) the active handle of some live ``PDFModel``, and
* the model's write gate is idle: no lease, no ``@gated`` call running, no ``CommandManager`` step in progress.

A finding fails the test at teardown (``UngatedLiveHandleWrite``) unless its SITE (``path:qualified function``) is in
``_KNOWN_UNGATED_SITES``, which may only shrink (pinned by ``test_write_guard.py``).  Setting
``PDF_EDITOR_WRITE_GUARD_REPORT`` to a file path switches the guard to record mode (one JSON line per finding, no
failure, written to ``<path>.<pid>`` so concurrent children never share a file), which is how the allowlist is
discovered; run it through ``scripts/run_suite.py``.

The error text is the instruction: route the write through a gated entry or a command.
"""
from __future__ import annotations

import functools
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

# SITES (``relative/path.py:Qualified.function``) that write the live handle outside the gate today, each with the
# reason it is not routed yet.  ONLY SHRINKS: an entry leaves when the site is routed through a gated entry or a
# command; nothing is ever added (test_write_guard.py pins the count).  Empty until the first record run lands.
_TEST_DRIVEN = "reached outside the gate only through {entry}, which a test drives directly (record run 2026-12-19); not seen from a public entry"
_RESTORE_ANNOTS = _TEST_DRIVEN.format(entry="AnnotationTool._restore_annots (the undo helper)")
_PUSH_DOWN = _TEST_DRIVEN.format(entry="PDFModel._push_down_overlapping_text / _apply_redact_insert")
_KNOWN_UNGATED_SITES: dict[str, str] = {
    "model/page_content_text.py:content_textpage": (
        "REAL READ PATH: PDFModel.ensure_page_index_built, get_text_selection_lines, get_char_context_at_point and the "
        "view's prewarm reach it; on a rotated page it sets /Rotate to 0 and back on the LIVE page, which leaves the "
        "page object's text equal but flips doc.is_dirty (pinned by test_write_guard.py)"
    ),
    "model/text_commit/interpretation.py:interpret_page": (
        "the same transient Page.set_rotation as content_textpage; a test calls it directly, production callers not measured"
    ),
    "model/annot_geometry.py:set_annot_page_rect": _RESTORE_ANNOTS,
    "model/tools/annotation_tool.py:AnnotationTool._copy_annot_info": _RESTORE_ANNOTS,
    "model/tools/annotation_tool.py:AnnotationTool._reattach_annot": _RESTORE_ANNOTS,
    "model/tools/annotation_tool.py:AnnotationTool._restore_annot_entries": _RESTORE_ANNOTS,
    "model/font_stream_compaction.py:compact_new_font_streams": _TEST_DRIVEN.format(entry="font_compaction_scope"),
    "model/font_stream_compaction.py:insert_htmlbox_tracked": _PUSH_DOWN,
    "model/off_axis_shows.py:restore_turned_shows": _PUSH_DOWN,
    "model/pdf_text_edit.py:_redact_owned_glyphs": _PUSH_DOWN,
    "model/text_commit/transforms.py:insert_text_page_space": _PUSH_DOWN,
    "model/text_paint_state.py:_restyle_written": _PUSH_DOWN,
    "model/page_snapshot.py:_write_record": _TEST_DRIVEN.format(entry="PDFModel._restore_page_from_snapshot / EditTextCommand.execute+undo called without a CommandManager"),
    "model/page_snapshot.py:restore_page_graph": _TEST_DRIVEN.format(entry="PDFModel._restore_page_from_snapshot"),
    "model/pdf_model.py:PDFModel._reserve_xref_numbers": _TEST_DRIVEN.format(entry="PDFModel._raise_reserved_xref_length"),
    "model/pdf_object_ops.py:_write_flate_stream": _TEST_DRIVEN.format(entry="_remove_native_image_invocation"),
    "model/text_commit/inspect.py:restore_stream_storage": _TEST_DRIVEN.format(entry="ToolManager.prepare_doc_for_save (production calls it from the gated save entries)"),
    "model/text_commit/patch.py:apply_patchset": _TEST_DRIVEN.format(entry="EditTextCommand.undo without a CommandManager / _attempt_tiered_commit"),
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


def _check(receiver: Any, cls_name: str, name: str) -> None:
    frame = sys._getframe(2)  # 0 = _check, 1 = the wrapper, 2 = whoever called the mutator
    site = production_site(frame.f_code.co_filename, frame.f_code.co_qualname)
    if site is None:
        return
    gate = _live_gate(receiver, cls_name)
    if gate is None or _inside_a_write_context(gate):
        return
    _findings.append((f"{cls_name}.{name}", site, _current_test[0], _entry_site(frame)))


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
            setattr(cls, name, _wrap_mutator(cls_name, name, original))
    from model.edit_commands import CommandManager
    from model.pdf_model import PDFModel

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
    unknown = sorted({(mutator, site) for mutator, site, _, _ in found if site not in _KNOWN_UNGATED_SITES})
    if unknown:
        lines = "\n".join(f"  {site} calls {mutator}" for mutator, site in unknown)
        raise UngatedLiveHandleWrite(
            "production code wrote the live document handle outside the write gate; route this write through a "
            f"gated entry or a command (model/write_gate.py):\n{lines}"
        )
