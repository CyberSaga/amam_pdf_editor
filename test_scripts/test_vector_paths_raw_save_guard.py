"""B7 drafts 6b, owed item D46 (a): under ``model/vector_paths`` no document is written by a raw ``save`` /
``tobytes`` / ``ez_save`` call; every whole-document serialization goes through ``model/doc_bytes`` (the D15
chokepoint: ``save_private``, ``serialize_in_memory``, ...).  A raw ``source.save(path, no_new_id=1)`` passes both D15
guards of test_live_handle_isolation.py (reproduced 12-19), so this static check is its own.

The receiver's type is unknown to a static scan: every method call by those names is a finding unless listed below
(numpy arrays, never documents).  A non-vacuity test plants a call in a scratch copy of the tree."""

from __future__ import annotations

import ast
import shutil
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
ROOT = "model/vector_paths"
# Every PyMuPDF / MuPDF document writer (review 12-20, reproduced bypasses): a name scan; ``getattr(d, "save")(p)``,
# an alias (``w = d.save``) and ``functools.partial(d.save, p)`` cannot be caught statically and are not covered.
RAW_WRITERS = frozenset(
    {
        "save", "tobytes", "ez_save", "write", "saveIncr", "save_snapshot", "journal_save", "convert_to_pdf",
        "pdf_save_document", "pdf_write_document",
    }
)

# (file, function qualname, call text) -> why it is not a document write.
NOT_A_DOCUMENT: dict[tuple[str, str, str], str] = {
    ("model/vector_paths/edit.py", "selection_digest", "np.ascontiguousarray(mask, dtype=bool).tobytes()"): (
        "numpy array bytes (the selection mask digest)"
    ),
    ("model/vector_paths/transport.py", "save_index", "np.save(handle, np.concatenate(parts), allow_pickle=False)"): (
        "numpy array file write (the vector index transport)"
    ),
    ("model/vector_paths/transport.py", "_validate_paints", "paints.tobytes()"): "numpy array bytes (paint table)",
    ("model/vector_paths/transport.py", "_validate_pens", "pens.tobytes()"): "numpy array bytes (pen table)",
}


class _Calls(ast.NodeVisitor):
    def __init__(self) -> None:
        self.stack: list[str] = []
        self.found: list[tuple[str, ast.Call]] = []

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
        func = node.func
        if isinstance(func, ast.Attribute) and func.attr in RAW_WRITERS:
            self.found.append((".".join(self.stack) or "<module>", node))
        elif isinstance(func, ast.Name) and func.id in RAW_WRITERS:  # an imported bare name, e.g. ``from x import save``
            self.found.append((".".join(self.stack) or "<module>", node))
        self.generic_visit(node)


def raw_document_writes(repo: Path) -> list[tuple[str, str, str, int]]:
    """``(file, qualname, call text, line)`` of every raw writer call under ``repo / ROOT``."""
    sites = []
    files = sorted((repo / ROOT).rglob("*.py"))
    assert files, f"nothing to scan under {repo / ROOT}"  # never vacuous by a moved folder
    for path in files:
        scan = _Calls()
        scan.visit(ast.parse(path.read_text(encoding="utf-8-sig"), filename=str(path)))
        rel = path.relative_to(repo).as_posix()
        for qualname, call in scan.found:
            sites.append((rel, qualname, ast.unparse(call), call.lineno))
    return sites


def _offenders(repo: Path) -> tuple[list[str], list[tuple[str, str, str]]]:
    sites = raw_document_writes(repo)
    offenders = [f"{f}:{line} {q}: {text}" for f, q, text, line in sites if (f, q, text) not in NOT_A_DOCUMENT]
    stale = sorted(set(NOT_A_DOCUMENT) - {(f, q, t) for f, q, t, _l in sites})
    return offenders, stale


def test_no_raw_document_write_under_vector_paths():
    offenders, stale = _offenders(REPO_ROOT)
    assert not offenders, "document writes outside model/doc_bytes:\n" + "\n".join(offenders)
    assert not stale, f"NOT_A_DOCUMENT entries that match no call: {stale}"


def test_a_planted_raw_save_in_a_scratch_copy_is_found(tmp_path):
    """Non-vacuity: the D46 (a) reproduction, planted in a COPY of the tree (never the real one)."""
    shutil.copytree(REPO_ROOT / ROOT, tmp_path / ROOT, ignore=shutil.ignore_patterns("__pycache__"))
    assert _offenders(tmp_path) == ([], [])  # the copy is as clean as the tree
    commit = tmp_path / ROOT / "commit.py"
    commit.write_text(
        commit.read_text(encoding="utf-8-sig")
        + "\n\ndef _planted(source, path):\n    source.save(path, no_new_id=1)\n"
        + "\n\ndef _planted_bytes(draft):\n    return draft.tobytes(garbage=0)\n"
        + "\n\ndef _planted_ez(draft, path):\n    draft.ez_save(path)\n",
        encoding="utf-8",
    )
    offenders, _stale = _offenders(tmp_path)
    assert [o.split(" ", 1)[1] for o in offenders] == [
        "_planted: source.save(path, no_new_id=1)",
        "_planted_bytes: draft.tobytes(garbage=0)",
        "_planted_ez: draft.ez_save(path)",
    ]
