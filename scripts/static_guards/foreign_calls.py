"""Rule ``foreign-calls``: a Windows API call through ctypes must declare what it passes and what it returns.

Without ``restype`` ctypes returns a C int: a HANDLE or a 64-bit count comes back truncated.  Without ``argtypes`` a
Python int is passed as 32 bits (PITFALLS: "Untyped ctypes windll call silently truncates GetCurrentProcess's
pseudo-handle").  Both fail without an error.

Finding: ``<library>.<Function>(...)`` (or a call through a name bound to it) where

* ``restype``: the result is used, the module never sets the function's ``restype``, and the function is not one of
  ``_RETURNS_BOOL`` (a Win32 BOOL is a C int, so the default is right);
* ``argtypes``: an argument is neither a literal nor an explicit ctypes value, and ``argtypes`` is never set.

A library is ``ctypes.windll/oledll/cdll.<name>`` or a name / attribute bound to one or to ``WinDLL(...)`` and
friends.  Declarations are matched by function name inside one module, not by order.
"""
from __future__ import annotations

import ast
from collections.abc import Mapping
from dataclasses import dataclass

from scripts.static_guards.mupdf_errors import dotted

_LOADERS = frozenset({"WinDLL", "OleDLL", "CDLL", "PyDLL", "LoadLibrary"})
#: Documented BOOL results.  Add a name only after reading its Win32 signature.
_RETURNS_BOOL = frozenset(
    """
    AssignProcessToJobObject CloseHandle DuplicateHandle GetExitCodeProcess GetProcessTimes Process32FirstW
    Process32NextW QueryInformationJobObject SetInformationJobObject TerminateJobObject TerminateProcess Thread32First
    Thread32Next
    """.split()
)
_NAMESPACES = frozenset({"windll", "oledll", "cdll"})


@dataclass(frozen=True)
class Finding:
    path: str
    line: int
    function: str
    missing: tuple[str, ...]

    @property
    def key(self) -> tuple[str, str, tuple[str, ...]]:
        return self.path, self.function, self.missing


def find(sources: Mapping[str, str]) -> list[Finding]:
    out = [f for path, source in sources.items() if "ctypes" in source for f in _module(path, ast.parse(source, path))]
    return sorted(out, key=lambda f: (f.path, f.line))


def _module(path: str, tree: ast.Module) -> list[Finding]:
    libraries: set[str] = set()
    aliases: dict[str, str] = {}
    declared: set[tuple[str, str]] = set()
    assigns = [n for n in ast.walk(tree) if isinstance(n, (ast.Assign, ast.AnnAssign)) and n.value is not None]
    pairs = [(t, n.value) for n in assigns for t in (n.targets if isinstance(n, ast.Assign) else [n.target])]

    def is_library(node: ast.AST) -> bool:
        if isinstance(node, ast.Call):
            return dotted(node.func).rsplit(".", 1)[-1] in _LOADERS
        if isinstance(node, ast.Attribute) and dotted(node.value).rsplit(".", 1)[-1] in _NAMESPACES:
            return True
        return dotted(node) in libraries

    def function_of(node: ast.AST) -> str | None:
        if isinstance(node, ast.Attribute) and is_library(node.value):
            return node.attr
        return aliases.get(dotted(node))

    for _ in range(3):  # a library name may be bound from another one further down the walk
        libraries |= {dotted(target) for target, value in pairs if is_library(value)}
    for target, value in pairs:
        if (name := function_of(value)) is not None:
            aliases[dotted(target)] = name
    for target, _value in pairs:
        if isinstance(target, ast.Attribute) and target.attr in ("restype", "argtypes"):
            if (name := function_of(target.value)) is not None:
                declared.add((name, target.attr))

    discarded = {id(n.value) for n in ast.walk(tree) if isinstance(n, ast.Expr)}
    out = []
    for call in (n for n in ast.walk(tree) if isinstance(n, ast.Call)):
        name = function_of(call.func)
        if name is None or name in _LOADERS:
            continue
        missing = []
        if id(call) not in discarded and name not in _RETURNS_BOOL and (name, "restype") not in declared:
            missing.append("restype")
        if (name, "argtypes") not in declared and not all(_explicit(arg) for arg in call.args):
            missing.append("argtypes")
        if missing:
            out.append(Finding(path, call.lineno, name, tuple(missing)))
    return out


def _explicit(arg: ast.expr) -> bool:
    if isinstance(arg, ast.UnaryOp):
        arg = arg.operand
    if isinstance(arg, ast.Constant):
        return not isinstance(arg.value, int) or abs(arg.value) < 2**31
    if isinstance(arg, ast.Call):
        name = dotted(arg.func)
        return name.startswith(("ctypes.", "wintypes.")) or name.rsplit(".", 1)[-1] in ("byref", "pointer")
    return False
