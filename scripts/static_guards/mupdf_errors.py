"""Rule ``mupdf-errors``: a handler around a PyMuPDF call must be able to catch MuPDF's own exceptions.

``fitz.mupdf.FzErrorBase`` derives from ``Exception`` only, so ``except (RuntimeError, ValueError)`` around
``doc.xref_get_key(...)`` reads as "an unreadable object is handled" while a damaged file still escapes as
``FzErrorFormat``.  ``xref_object`` is the exception: PyMuPDF 1.27.1 runs it in its C++ module, which turns the same
damage into a ``RuntimeError``, so there a handler that catches ``RuntimeError`` is enough (PITFALLS: "MuPDF disk errors are `FzErrorSystem`", "`fitz.Font(<unknown name>)` raises
`FzErrorArgument`", "`xref_object` / `xref_get_key` raise on a slot a sparse xref table does not list").

Finding: a ``try`` whose body calls PyMuPDF directly, with handlers, where neither it nor an enclosing ``try`` of the
same function names ``FzErrorBase`` / ``Exception`` / ``BaseException`` or is bare.  Named tuples of exceptions
(module, class or function level) are resolved across the given modules; a name that cannot be resolved, or that has
a second definition in the file that does not cover, does not count as covering.

Out of reach: a call made through a helper function other than those in ``_PASS_THROUGH``, a PyMuPDF call with no
``try`` at all, ``getattr(doc, name)()``, and a method of ``_DOCUMENT_ONLY`` on a receiver not named like a document.
"""
from __future__ import annotations

import ast
import re
from collections.abc import Iterator, Mapping
from dataclasses import dataclass

#: Methods only PyMuPDF objects have in this code base (names Qt, numpy or pathlib share are in _DOCUMENT_ONLY).
_METHODS = frozenset(
    """
    xref_object xref_get_key xref_get_keys xref_set_key xref_stream xref_stream_raw update_stream update_object
    get_pixmap get_texttrace get_drawings get_cdrawings get_bboxlog get_images get_fonts get_xobjects get_image_info
    get_image_rects get_textpage get_displaylist get_text search_for find_tables get_links annots widgets
    insert_pdf insert_htmlbox insert_font insert_image insert_textbox show_pdf_page extract_font extract_image
    load_page delete_page delete_pages copy_page fullcopy_page move_page get_toc set_toc ez_save saveIncr
    apply_redactions add_redact_annot clean_contents read_contents set_contents wrap_contents
    get_textbox get_page_fonts get_page_images get_page_pixmap get_page_text get_page_xobjects get_new_xref new_page
    add_freetext_annot add_highlight_annot add_underline_annot add_strikeout_annot add_rect_annot add_text_annot
    add_ink_annot add_stamp_annot delete_annot insert_link update_link delete_link add_widget delete_widget
    draw_rect draw_line draw_oval draw_bezier set_metadata convert_to_pdf get_ocgs add_ocg set_layer get_layer
    set_page_labels get_page_labels pdf_catalog page_xref pdf_trailer xref_length xref_is_stream xref_is_font xref_copy
    set_cropbox set_mediabox set_oc embfile_get embfile_names get_sigflags subset_fonts scrub set_xml_metadata
    get_xml_metadata reload_page init_doc glyph_advance text_length has_glyph
    """.split()
)
_DOCUMENT_ONLY = frozenset({"tobytes", "save", "select", "set_rotation", "insert_text"})
_DOCUMENT_NAME = re.compile(r"(^|_)(doc|document|page)\d*$")
_FACTORIES = frozenset(f"{module}.{name}" for module in ("fitz", "pymupdf") for name in ("open", "Document", "Font", "Pixmap"))
#: Repo functions that let MuPDF's exception through (``xref_object_exact`` does not: it raises a RuntimeError).
_PASS_THROUGH = frozenset({"xref_set_key_exact", "xref_key_holder", "read_page_streams"})
#: Methods whose MuPDF errors arrive as a RuntimeError.  Add one only with a test that shows it on a damaged file.
_AS_RUNTIME_ERROR = frozenset({"xref_object"})
_COVERING = frozenset({"Exception", "BaseException", "FzErrorBase"})
_FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)
_Try = ast.Try | ast.TryStar


@dataclass(frozen=True)
class Finding:
    path: str
    line: int
    where: str  # Class.function, stable under edits elsewhere in the file: the allowlist key
    calls: tuple[str, ...]
    caught: str

    @property
    def key(self) -> tuple[str, str, tuple[str, ...]]:
        return self.path, self.where, self.calls


def dotted(node: ast.AST) -> str:
    if isinstance(node, ast.Attribute):
        return f"{dotted(node.value)}.{node.attr}"
    return node.id if isinstance(node, ast.Name) else "?"


def find(sources: Mapping[str, str]) -> list[Finding]:
    trees = {path: ast.parse(source, path) for path, source in sources.items()}
    constants = _exception_constants(trees)
    out: list[Finding] = []
    for path, tree in trees.items():
        for where, node, enclosing in _tries(tree):
            calls = tuple(sorted({c for c in map(_mupdf_call, _own_calls(node.body)) if c}))
            if not calls or any(_covers(outer, path, constants, _COVERING) for outer in (node, *enclosing)):
                continue
            if any(_covers(outer, path, constants, _COVERING | {"RuntimeError"}) for outer in (node, *enclosing)):
                calls = tuple(c for c in calls if c not in _AS_RUNTIME_ERROR)
            if calls:
                caught = " | ".join(ast.unparse(h.type) for h in node.handlers if h.type is not None)
                out.append(Finding(path, node.lineno, where, calls, caught))
    return sorted(out, key=lambda f: (f.path, f.line))


def _mupdf_call(call: ast.Call) -> str | None:
    name = dotted(call.func)
    if name in _FACTORIES:
        return name
    if name.rsplit(".", 1)[-1] in _PASS_THROUGH:
        return name.rsplit(".", 1)[-1]
    if not isinstance(call.func, ast.Attribute):
        return None
    method = call.func.attr
    receiver = dotted(call.func.value).rsplit(".", 1)[-1].lower()
    if method in _METHODS or (method in _DOCUMENT_ONLY and _DOCUMENT_NAME.search(receiver)):
        return method
    return None


def _tries(tree: ast.Module) -> Iterator[tuple[str, _Try, list[_Try]]]:
    """Every ``try`` that has handlers, with its scope name and the ``try`` bodies of the same function around it."""

    def walk(node: ast.AST, scope: tuple[str, ...], around: list[_Try]) -> Iterator[tuple[str, _Try, list[_Try]]]:
        if isinstance(node, (*_FUNCTIONS, ast.ClassDef)):
            scope = (*scope, getattr(node, "name", "<lambda>"))
            around = []
        if isinstance(node, _Try):
            if node.handlers:
                yield ".".join(scope) or "<module>", node, around
            for child in node.body:
                yield from walk(child, scope, [*around, node] if node.handlers else around)
            for child in (*node.handlers, *node.orelse, *node.finalbody):
                yield from walk(child, scope, around)
            return
        for child in ast.iter_child_nodes(node):
            yield from walk(child, scope, around)

    yield from walk(tree, (), [])


def _own_calls(body: list[ast.stmt]) -> Iterator[ast.Call]:
    """Calls this ``try`` answers for: not those of a nested function or of an inner ``try`` with handlers."""
    stack: list[ast.AST] = list(body)
    while stack:
        node = stack.pop()
        if isinstance(node, (*_FUNCTIONS, ast.ClassDef)):
            continue
        if isinstance(node, _Try) and node.handlers:
            stack += [*node.handlers, *node.orelse, *node.finalbody]
            continue
        if isinstance(node, ast.Call):
            yield node
        stack += ast.iter_child_nodes(node)


# ------------------------------------------------------------------ what a handler catches

_Constants = dict[tuple[str, str], list[ast.expr]]


def _exception_constants(trees: Mapping[str, ast.Module]) -> _Constants:
    """Every ``NAME = ...`` by (path, name), whatever its scope, with ``from m import NAME`` followed one step."""
    found: _Constants = {}
    for path, tree in trees.items():
        for node in ast.walk(tree):
            if isinstance(node, (ast.Assign, ast.AnnAssign)) and node.value is not None:
                for target in node.targets if isinstance(node, ast.Assign) else [node.target]:
                    if isinstance(target, ast.Name):
                        found.setdefault((path, target.id), []).append(node.value)
    for path, tree in trees.items():
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module and not node.level:
                origin = node.module.replace(".", "/") + ".py"
                for alias in node.names:
                    if (origin, alias.name) in found:
                        found.setdefault((path, alias.asname or alias.name), found[origin, alias.name])
    return found


def _covers(node: _Try, path: str, constants: _Constants, wanted: frozenset[str]) -> bool:
    return any(h.type is None or _names_cover(h.type, path, constants, wanted, 0) for h in node.handlers)


def _names_cover(expr: ast.expr, path: str, constants: _Constants, wanted: frozenset[str], depth: int) -> bool:
    if isinstance(expr, ast.Tuple):
        return any(_names_cover(item, path, constants, wanted, depth) for item in expr.elts)
    if isinstance(expr, ast.Starred):
        return _names_cover(expr.value, path, constants, wanted, depth)
    if isinstance(expr, ast.BinOp):  # (A, B) + MORE
        return any(_names_cover(side, path, constants, wanted, depth) for side in (expr.left, expr.right))
    name = dotted(expr).rsplit(".", 1)[-1]
    if name in wanted:
        return True
    if depth > 4:
        return False
    if isinstance(expr, ast.Name):
        values = [(path, v) for v in constants.get((path, name), ())]
    else:  # module.CONSTANT, self.CONSTANT: the owner is not followed, so every definition of that name must cover
        values = [(p, v) for (p, n), found in constants.items() if n == name for v in found]
    return bool(values) and all(_names_cover(v, p, constants, wanted, depth + 1) for p, v in values)
