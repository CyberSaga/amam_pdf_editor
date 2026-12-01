"""B7 drafts commit 1a (D15): a session's live handle is never the SOURCE of a full graft.

``Document.insert_pdf`` with annotations, links or widgets on mutates its SOURCE
(it strips widget ``/P`` and marks the source dirty, plans/b7-drafts.md P3), and a
serialization without ``no_new_id`` rewrites the source's trailer ``/ID`` (P5).
Every full graft from a live handle therefore reads ``doc_bytes.isolated_copy``.

1. Runtime purity matrix: the live handle's trailer, every xref object and
   ``is_dirty`` are unchanged by export, the overlay render and the print
   snapshot; the stock print copy (a save, no graft) keeps the widget's ``/P``,
   a grafted copy carries the widget (``insert_pdf`` never writes ``/P`` on a
   graft's destination, see :func:`_assert_grafted_widget`).
2. Static guard: every full ``insert_pdf`` (and ``NavigationGraft.copy_pages``,
   which forwards its source to one) reads a ``with isolated_copy(...) as SRC``
   handle or is listed in :data:`EXEMPT_GRAFTS`; no serializer in
   ``model/tools/`` or ``controller/`` omits ``no_new_id``.

Pure model tests (no Qt).  ``isolated_copy`` is deliberately not imported at
module level: on a tree without it these tests fail on the outcome, not on import.
"""

from __future__ import annotations

import ast
import re
import sys
from collections.abc import Iterator
from pathlib import Path

import fitz
import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from model.pdf_model import PDFModel  # noqa: E402
from model.tools.base import ToolExtension  # noqa: E402

USER_PW = "u-pass"
OWNER_PW = "o-pass"
TRAILER_KEY = "B7Custom"
TRAILER_VALUE = "kept"


# --------------------------------------------------------------------------- fixtures


def _source_bytes(kind: str) -> bytes:
    """Two pages; page 1 has a text widget whose ``/P`` names page 1; a custom trailer key.

    ``aes_repaired``: AES-256 with junk before the header AND a broken
    ``startxref``.  On PyMuPDF 1.27.1 junk before the header alone does not make
    MuPDF repair the file (it accounts for the header offset); the broken
    ``startxref`` does.  The fixture asserts the handle really is repaired.
    """
    doc = fitz.open()
    page = doc.new_page()
    page.insert_text((72, 200), "page one")
    widget = fitz.Widget()
    widget.field_type = fitz.PDF_WIDGET_TYPE_TEXT
    widget.field_name = "b7_field"
    widget.rect = fitz.Rect(72, 72, 260, 100)
    widget.field_value = "value"
    page.add_widget(widget)
    widget_xref = next(iter(page.widgets())).xref
    doc.xref_set_key(widget_xref, "P", f"{page.xref} 0 R")
    doc.new_page().insert_text((72, 200), "page two")
    if kind == "plain":
        data = doc.tobytes(garbage=0)
    else:
        data = doc.tobytes(
            garbage=0,
            encryption=fitz.PDF_ENCRYPT_AES_256,
            user_pw=USER_PW,
            owner_pw=OWNER_PW,
        )
    doc.close()
    marker = b"trailer\n<<"
    assert marker in data, "fixture: classic trailer expected"
    data = data.replace(marker, marker + f"/{TRAILER_KEY} ({TRAILER_VALUE})".encode(), 1)
    if kind == "aes_repaired":
        data = re.sub(rb"startxref\s+\d+", b"startxref\n12", data)
        data = b"JUNK BEFORE THE HEADER\n" + data
    return data


def _widget_parent(doc: fitz.Document, page_index: int = 0) -> tuple[str, str]:
    widgets = list(doc[page_index].widgets())
    assert widgets, "page has no widget"
    return doc.xref_get_key(widgets[0].xref, "P")


def _assert_grafted_widget(doc: fitz.Document) -> None:
    """The widget arrived on page 1 of a GRAFTED copy (export, print overlay).

    ``insert_pdf`` never writes ``/P`` on the widgets it grafts, from any source,
    an untouched one included (measured 1.27.1, 12-01): ``isolated_copy`` keeps
    the SOURCE intact, it cannot give the destination a ``/P``.  Pinned absent;
    this line flips if the owner decides grafted copies get ``/P`` back (TODOS).
    """
    widgets = list(doc[0].widgets())
    assert [(w.field_name, w.field_value) for w in widgets] == [("b7_field", "value")]
    assert _widget_parent(doc) == ("null", "null")


def _live_state(doc: fitz.Document) -> tuple[str, tuple[str, ...], bool]:
    objects = tuple(doc.xref_object(x, compressed=False) for x in range(1, doc.xref_length()))
    return doc.pdf_trailer(), objects, bool(doc.is_dirty)


def _open_copy(path: Path) -> fitz.Document:
    doc = fitz.open(str(path))
    if doc.needs_pass:
        assert doc.authenticate(USER_PW), "copy does not authenticate"
    return doc


@pytest.fixture(params=["plain", "aes_repaired"])
def model(request: pytest.FixtureRequest, tmp_path: Path) -> Iterator[PDFModel]:
    path = tmp_path / f"{request.param}.pdf"
    path.write_bytes(_source_bytes(request.param))
    pdf_model = PDFModel()
    try:
        pdf_model.open_pdf(str(path), password=USER_PW if request.param != "plain" else None)
        live = pdf_model.doc
        assert live is not None
        # The fixture must be able to fail: the live handle carries what the test checks.
        if request.param == "aes_repaired":
            assert live.is_repaired, "fixture: the AES handle must be repaired"
            assert live.is_encrypted is False and (live.metadata or {}).get("encryption")
            # MuPDF's repair rebuilds the trailer without unknown keys (measured
            # 1.27.1), so the custom key goes on the live trailer itself.
            live.xref_set_key(-1, TRAILER_KEY, f"({TRAILER_VALUE})")
        assert _widget_parent(live)[0] == "xref", "fixture: widget /P missing on the live handle"
        assert live.xref_get_key(-1, TRAILER_KEY) == ("string", TRAILER_VALUE)
        pdf_model.tools.watermark.add_watermark(pages=[1], text="B7 DRAFT")
        yield pdf_model
    finally:
        pdf_model.close()


class _PrintOverlay(ToolExtension):
    """A tool that stamps the print copy; no stock tool does today (WatermarkTool
    answers False for ``"print"``), so the overlay branch of
    ``build_print_snapshot`` is driven through this one."""

    def needs_page_overlay(self, session_id: str, page_num: int, purpose: str) -> bool:
        return purpose == "print" and page_num == 1

    def apply_page_overlay(self, session_id: str, page_num: int, page: fitz.Page, purpose: str) -> None:
        page.insert_text((72, 400), "printed overlay")


# --------------------------------------------------------------------------- 1. runtime


def test_export_pages_leaves_the_live_handle_unchanged(model: PDFModel, tmp_path: Path) -> None:
    live = model.doc
    before = _live_state(live)
    out = tmp_path / "export.pdf"
    model.export_pages([1, 2], str(out))
    assert _live_state(live) == before
    with _open_copy(out) as exported:
        assert exported.page_count == 2
        _assert_grafted_widget(exported)


def test_overlay_render_leaves_the_live_handle_unchanged(model: PDFModel) -> None:
    live = model.doc
    session_id = model.get_active_session_id()
    assert model.tools.watermark.needs_page_overlay(session_id, 1, "view")
    before = _live_state(live)
    pix = model.tools.render_page_pixmap(1, scale=0.5, purpose="view")
    assert pix.width > 0
    assert _live_state(live) == before


def test_print_snapshot_leaves_the_live_handle_unchanged(model: PDFModel, tmp_path: Path) -> None:
    """The stock route (a watermark does not overlay print: ``write_pruned_live_copy``)."""
    live = model.doc
    before = _live_state(live)
    dest = tmp_path / "print.pdf"
    model.tools.build_print_snapshot(dest)
    assert _live_state(live) == before
    with _open_copy(dest) as printed:
        assert _widget_parent(printed)[0] == "xref", "print copy lost the widget /P"


def test_print_overlay_snapshot_leaves_the_live_handle_unchanged(
    model: PDFModel, tmp_path: Path
) -> None:
    live = model.doc
    model.tools._extensions.append(_PrintOverlay())
    before = _live_state(live)
    dest = tmp_path / "print_overlay.pdf"
    model.tools.build_print_snapshot(dest)
    assert _live_state(live) == before
    with _open_copy(dest) as printed:
        assert "printed overlay" in printed[0].get_text()
        _assert_grafted_widget(printed)


def test_inactive_tab_password_comes_from_its_own_session(tmp_path: Path) -> None:
    """``isolated_copy`` of a handle authenticates with the OWNING session's password."""
    first = tmp_path / "first.pdf"
    second = tmp_path / "second.pdf"
    first.write_bytes(_source_bytes("aes_repaired"))
    plain = fitz.open()
    plain.new_page()
    plain.save(str(second))
    plain.close()
    pdf_model = PDFModel()
    try:
        pdf_model.open_pdf(str(first), password=USER_PW)
        first_doc = pdf_model.doc
        pdf_model.open_pdf(str(second), append=True)
        assert pdf_model.doc is not first_doc
        assert pdf_model.password is None  # the active tab has none
        assert pdf_model.password_for_handle(first_doc) == USER_PW
        assert pdf_model.password_for_handle(pdf_model.doc) is None
    finally:
        pdf_model.close()


# --------------------------------------------------------------------------- 2. static guard

SCAN_ROOTS = ("model", "controller", "view", "utils")
SCAN_FILES = ("main.py",)
SERIALIZER_ROOTS = ("model/tools", "controller")

# Graft sinks: method name -> (positional index, keyword) of the SOURCE document.
SINKS = {"insert_pdf": (0, "docsrc"), "insert_file": (0, "infile"), "copy_pages": (0, "src")}
SERIALIZERS = {"tobytes", "save", "serialize_in_memory", "serialize_doc", "serialize_document_bytes"}

# (file, function qualname, source expression) -> why a non-isolated source is safe.
EXEMPT_GRAFTS: dict[tuple[str, str, str], str] = {
    ("model/navigation_graft.py", "NavigationGraft.copy_pages", "src"): (
        "forwarding sink: every copy_pages call site is checked by this guard instead"
    ),
    ("model/watermark_raster.py", "rasterize_overlay", "isolated"): (
        "worker raster: source is a private fitz.open(stream=...) of the worker's bytes"
    ),
    ("model/headless_merge.py", "headless_merge", "src"): (
        "CLI merge: a foreign file opened here by _guard_foreign_doc, no session handle"
    ),
    ("model/pdf_model.py", "PDFModel.insert_pages_from_file", "source_doc"): (
        "foreign file opened here by _guard_foreign_doc and closed after the graft"
    ),
    ("model/pdf_model.py", "PDFModel.compose_merged_document_with_origins", "current_doc"): (
        "private clone (_open_numbering_clone or fitz.open of a snapshot), closed after"
    ),
    ("model/pdf_model.py", "PDFModel.compose_merged_document_with_origins", "file_doc"): (
        "foreign file opened here by _guard_foreign_doc and closed after the graft"
    ),
}

# (file, function qualname, call text) -> why a serializer without no_new_id is safe.
EXEMPT_SERIALIZERS: dict[tuple[str, str, str], str] = {
    (
        "model/tools/manager.py",
        "ToolManager.build_print_snapshot",
        "tmp_doc.save(str(dest), garbage=4 if self._model.secure_save_required else 0)",
    ): "tmp_doc is the private print copy built here (fitz.open() + graft), not a live handle",
    (
        "controller/pdf_controller.py",
        "PDFController.merge_ordered_sources_into_current",
        "self.model.serialize_document_bytes(merged_doc, in_memory=True)",
    ): "merged_doc is a new document composed by compose_merged_document_with_origins, closed after",
}


def _py_files() -> list[Path]:
    files = [REPO_ROOT / name for name in SCAN_FILES]
    for root in SCAN_ROOTS:
        files.extend(sorted((REPO_ROOT / root).rglob("*.py")))
    return [f for f in files if f.is_file()]


def _rel(path: Path) -> str:
    return path.relative_to(REPO_ROOT).as_posix()


class _Scan(ast.NodeVisitor):
    def __init__(self) -> None:
        self.stack: list[str] = []
        self.parents: dict[ast.AST, ast.AST] = {}
        self.calls: list[tuple[str, ast.Call]] = []

    def _enter(self, node: ast.AST, name: str) -> None:
        self.stack.append(name)
        self.generic_visit(node)
        self.stack.pop()

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        self._enter(node, node.name)

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        self._enter(node, node.name)

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
        self._enter(node, node.name)

    def visit_Call(self, node: ast.Call) -> None:
        self.calls.append((".".join(self.stack) or "<module>", node))
        self.generic_visit(node)


def _scan(path: Path) -> _Scan:
    tree = ast.parse(path.read_text(encoding="utf-8-sig"), filename=str(path))
    scan = _Scan()
    for parent in ast.walk(tree):
        for child in ast.iter_child_nodes(parent):
            scan.parents[child] = parent
    scan.visit(tree)
    return scan


def _call_name(call: ast.Call) -> str | None:
    if isinstance(call.func, ast.Attribute):
        return call.func.attr
    if isinstance(call.func, ast.Name):
        return call.func.id
    return None


def _kw(call: ast.Call, name: str) -> ast.expr | None:
    return next((k.value for k in call.keywords if k.arg == name), None)


def _is_false(node: ast.expr | None) -> bool:
    return isinstance(node, ast.Constant) and node.value is False


def _source_arg(call: ast.Call, index: int, keyword: str) -> ast.expr | None:
    if len(call.args) > index:
        return call.args[index]
    return _kw(call, keyword)


def _bound_by_isolated_copy(scan: _Scan, call: ast.Call, name: str) -> bool:
    """``call`` sits in the body of a ``with isolated_copy(...) as name`` of its own function."""
    node: ast.AST = call
    while node in scan.parents:
        parent = scan.parents[node]
        if isinstance(parent, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            return False
        if isinstance(parent, (ast.With, ast.AsyncWith)) and node in parent.body:
            for item in parent.items:
                expr = item.context_expr
                if (
                    isinstance(expr, ast.Call)
                    and _call_name(expr) == "isolated_copy"
                    and isinstance(item.optional_vars, ast.Name)
                    and item.optional_vars.id == name
                ):
                    return True
        node = parent
    return False


def _graft_sites() -> list[tuple[str, str, str, int, bool]]:
    """``(file, qualname, source text, line, isolated)`` of every full graft."""
    sites = []
    for path in _py_files():
        scan = _scan(path)
        for qualname, call in scan.calls:
            sink = SINKS.get(_call_name(call) or "")
            if sink is None or not isinstance(call.func, ast.Attribute):
                continue
            if all(_is_false(_kw(call, flag)) for flag in ("annots", "links", "widgets")):
                continue  # content-only graft: measured pure (P3)
            src = _source_arg(call, *sink)
            if src is None:
                continue
            text = ast.unparse(src)
            isolated = isinstance(src, ast.Name) and _bound_by_isolated_copy(scan, call, src.id)
            sites.append((_rel(path), qualname, text, call.lineno, isolated))
    return sites


def test_guard_sees_the_known_graft_sites() -> None:
    """Not vacuous: the scan finds the sinks this commit is about."""
    found = {(f, q) for f, q, _t, _l, _i in _graft_sites()}
    assert ("model/tools/manager.py", "ToolManager.render_page_pixmap") in found
    assert ("model/tools/manager.py", "ToolManager.build_print_snapshot") in found
    assert ("model/pdf_model.py", "PDFModel.export_pages") in found


def test_every_full_graft_reads_an_isolated_copy() -> None:
    offenders = []
    seen_exempt = set()
    for file, qualname, text, line, isolated in _graft_sites():
        if isolated:
            continue
        key = (file, qualname, text)
        if key in EXEMPT_GRAFTS:
            seen_exempt.add(key)
            continue
        offenders.append(f"{file}:{line} {qualname}: source {text!r} is not a with isolated_copy(...) handle")
    stale = sorted(set(EXEMPT_GRAFTS) - seen_exempt)
    assert not offenders, "full insert_pdf grafts from a non-isolated source:\n" + "\n".join(offenders)
    assert not stale, f"EXEMPT_GRAFTS entries that match no site: {stale}"


def _serializer_sites() -> list[tuple[str, str, str, int]]:
    sites = []
    for root in SERIALIZER_ROOTS:
        for path in sorted((REPO_ROOT / root).rglob("*.py")):
            scan = _scan(path)
            for qualname, call in scan.calls:
                name = _call_name(call)
                if name in {"tobytes", "save"} and not isinstance(call.func, ast.Attribute):
                    continue
                if name not in SERIALIZERS:
                    continue
                value = _kw(call, "no_new_id")
                if isinstance(value, ast.Constant) and value.value:
                    continue
                sites.append((_rel(path), qualname, ast.unparse(call), call.lineno))
    return sites


def test_no_serializer_in_tools_or_controller_rewrites_the_trailer_id() -> None:
    sites = _serializer_sites()
    offenders = [
        f"{file}:{line} {qualname}: {text}"
        for file, qualname, text, line in sites
        if (file, qualname, text) not in EXEMPT_SERIALIZERS
    ]
    stale = sorted(set(EXEMPT_SERIALIZERS) - {(f, q, t) for f, q, t, _l in sites})
    assert not offenders, "serializers without a truthy no_new_id:\n" + "\n".join(offenders)
    assert not stale, f"EXEMPT_SERIALIZERS entries that match no site: {stale}"
