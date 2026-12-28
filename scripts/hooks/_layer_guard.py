"""Shared AST layer-boundary guard used by edit-time hooks and test_layer_boundaries.py."""
from __future__ import annotations

import ast
from pathlib import Path

VIEW_FITZ_OPEN_ALLOWLIST: dict[str, int] = {
    "view/text_editing.py": 1,
}

VIEW_MODEL_IMPORT_NAME_ALLOWLIST: dict[tuple[str, str], frozenset[str]] = {
    ("view/dialogs/optimize.py", "model.pdf_optimizer"): frozenset({"PdfOptimizeOptions"}),
    ("view/dialogs/audit.py", "model.pdf_optimizer"): frozenset({"PdfAuditReport"}),
    ("view/object_selection.py", "model.object_requests"): frozenset(
        {
            "BatchDeleteObjectsRequest",
            "DeleteObjectRequest",
            "OBJECT_LOOKUP_PENDING",
            "ObjectRef",
            "RotateObjectRequest",
        }
    ),
    ("view/pdf_view.py", "model.object_requests"): frozenset(
        {
            "BatchMoveObjectsRequest",
            "InsertImageObjectRequest",
            "MoveObjectRequest",
            "OBJECT_LOOKUP_PENDING",
            "ResizeObjectRequest",
            "TEXT_LOOKUP_PENDING",
        }
    ),
    ("view/text_selection.py", "model.object_requests"): frozenset({"TEXT_LOOKUP_PENDING"}),
    ("view/text_editing.py", "model.edit_requests"): frozenset(
        {"EditTextRequest", "MoveTextRequest", "StyleOverrides"}
    ),
    ("view/text_editing.py", "model.edit_commands"): frozenset({"EditTextResult"}),
}


def _count_fitz_open(tree: ast.AST) -> int:
    count = 0
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "open"
            and isinstance(node.func.value, ast.Name)
            and node.func.value.id == "fitz"
        ):
            count += 1
    return count


def _check_model_file(rel: str, tree: ast.AST) -> list[str]:
    forbidden = {"PySide6", "PyQt5", "PyQt6", "view", "controller", "scripts", "fontTools", "fonttools"}
    violations: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.split(".")[0] in forbidden:
                    violations.append(f"{rel}:{node.lineno} import {alias.name} (forbidden in model/)")
        elif isinstance(node, ast.ImportFrom) and node.level == 0:
            top = (node.module or "").split(".")[0]
            if top in forbidden:
                violations.append(f"{rel}:{node.lineno} from {node.module} (forbidden in model/)")
    return violations


def _check_utils_file(rel: str, tree: ast.AST) -> list[str]:
    forbidden = {"controller", "view", "model"}
    violations: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                parts = alias.name.split(".")
                if parts[0] in forbidden or (parts[0] == "PySide6" and len(parts) > 1 and parts[1] == "QtWidgets"):
                    violations.append(f"{rel}:{node.lineno} import {alias.name} (forbidden in utils/)")
        elif isinstance(node, ast.ImportFrom) and node.level == 0:
            mod = node.module or ""
            parts = mod.split(".")
            if parts[0] in forbidden or mod.startswith("PySide6.QtWidgets"):
                violations.append(f"{rel}:{node.lineno} from {mod} (forbidden in utils/)")
            elif mod == "PySide6" and any(a.name == "QtWidgets" for a in node.names):
                violations.append(f"{rel}:{node.lineno} from PySide6 import QtWidgets (forbidden in utils/)")
    return violations


def _check_view_file(rel: str, tree: ast.AST) -> list[str]:
    violations: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                top = alias.name.split(".")[0]
                if top in ("controller", "model"):
                    violations.append(f"{rel}:{node.lineno} import {alias.name} (forbidden in view/)")
        elif isinstance(node, ast.ImportFrom) and node.level == 0:
            mod = node.module or ""
            top = mod.split(".")[0]
            if top == "controller":
                violations.append(f"{rel}:{node.lineno} from {mod} (forbidden in view/)")
            elif top == "model":
                allowed = VIEW_MODEL_IMPORT_NAME_ALLOWLIST.get((rel, mod))
                if allowed is None:
                    violations.append(f"{rel}:{node.lineno} from {mod} (module edge not allowlisted in view/)")
                else:
                    for alias in node.names:
                        if alias.name not in allowed:
                            violations.append(
                                f"{rel}:{node.lineno} from {mod} import {alias.name} (not in VIEW_MODEL_IMPORT_NAME_ALLOWLIST)"
                            )
    fitz_count = _count_fitz_open(tree)
    allowed_open = VIEW_FITZ_OPEN_ALLOWLIST.get(rel, 0)
    if fitz_count > allowed_open:
        violations.append(f"{rel}: {fitz_count} fitz.open( call(s), allowlist permits {allowed_open}")
    return violations


def check_file_layer_boundaries(path: Path, repo_root: Path) -> list[str]:
    """Return MVC layer-boundary violations for *path* relative to *repo_root*."""
    try:
        rel = path.resolve().relative_to(repo_root.resolve()).as_posix()
    except ValueError:
        return []
    if not rel.endswith(".py") or "__pycache__" in rel.split("/"):
        return []
    if not rel.startswith(("model/", "view/", "utils/")):
        return []
    try:
        tree = ast.parse(path.read_text(encoding="utf-8-sig"))
    except (OSError, SyntaxError):
        return []
    if rel.startswith("model/"):
        return _check_model_file(rel, tree)
    if rel.startswith("utils/"):
        return _check_utils_file(rel, tree)
    return _check_view_file(rel, tree)


def check_files_layer_boundaries(files: list[Path], repo_root: Path) -> list[str]:
    """Check all *files* against MVC layer boundaries."""
    violations: list[str] = []
    for path in files:
        violations.extend(check_file_layer_boundaries(path, repo_root))
    return violations
