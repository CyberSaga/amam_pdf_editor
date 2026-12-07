"""Structural repository conventions converted from AGENTS.md/CLAUDE.md prose.

Pure AST/filesystem checks: fast, no Qt/PyMuPDF required. Each check is paired
with a synthetic negative test proving it catches violations rather than passing
vacuously.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
PROD_ROOTS = ("model", "controller", "view", "utils", "src")


def _prod_py_files() -> list[Path]:
    files = [REPO_ROOT / "main.py"]
    for root_name in PROD_ROOTS:
        root = REPO_ROOT / root_name
        if root.is_dir():
            files.extend(
                sorted(p for p in root.rglob("*.py") if "__pycache__" not in p.parts)
            )
    return files


def find_basicconfig_calls(path: Path, source: str | None = None) -> list[int]:
    """Return 1-based line numbers of ``logging.basicConfig(...)`` calls in *path*."""
    text = source if source is not None else path.read_text(encoding="utf-8-sig")
    tree = ast.parse(text)
    lines: list[int] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            func = node.func
            if (
                isinstance(func, ast.Attribute)
                and func.attr == "basicConfig"
                and isinstance(func.value, ast.Name)
                and func.value.id == "logging"
            ):
                lines.append(node.lineno)
    return sorted(lines)


def find_missing_init_dirs(repo_root: Path) -> list[str]:
    """Return POSIX paths of subpackages containing ``.py`` files without ``__init__.py``."""
    missing: list[str] = []
    for root_name in PROD_ROOTS:
        base = repo_root / root_name
        if not base.is_dir():
            continue
        dirs = [base, *(d for d in sorted(base.rglob("*")) if d.is_dir())]
        for d in dirs:
            if "__pycache__" in d.parts:
                continue
            # `src` is an intentional PEP 420 namespace parent (pyproject.toml).
            if d == repo_root / "src":
                continue
            if any(d.glob("*.py")) and not (d / "__init__.py").is_file():
                missing.append(d.relative_to(repo_root).as_posix())
    return missing


def expected_pitfalls_index(pitfalls_text: str) -> str:
    """Compute expected ``docs/PITFALLS_INDEX.md`` content from ``docs/PITFALLS.md``."""
    lines = pitfalls_text.splitlines()
    entries: list[tuple[int, str, str]] = []
    for i, line in enumerate(lines, start=1):
        if line.startswith("## "):
            entries.append((i, line[3:].strip(), ""))
        elif entries and not entries[-1][2]:
            m = re.match(r"\*\*Area:\*\*\s*(.+)", line.strip())
            if m:
                entries[-1] = (entries[-1][0], entries[-1][1], m.group(1).strip())
    out = [
        "# PITFALLS index (generated — do not edit)",
        "",
        f"Regenerate: `python scripts/build_pitfalls_index.py` · {len(entries)} entries.",
        "Read matched entries from `docs/PITFALLS.md` with `Read(offset=<line>, limit=~15)`.",
        "",
        "| Line | Title | Area |",
        "|---|---|---|",
    ]
    out += [f"| {n} | {title} | {area} |" for n, title, area in entries]
    return "\n".join(out) + "\n"


def tool_manager_registered_classes(source: str) -> set[str]:
    """Return class names assigned to ``self.<attr> = <Tool>(...)`` in ``ToolManager.__init__``."""
    tree = ast.parse(source)
    found: set[str] = set()
    for node in tree.body:
        if isinstance(node, ast.ClassDef) and node.name == "ToolManager":
            for item in node.body:
                if isinstance(item, ast.FunctionDef) and item.name == "__init__":
                    for sub in ast.walk(item):
                        if (
                            isinstance(sub, ast.Assign)
                            and isinstance(sub.value, ast.Call)
                            and isinstance(sub.value.func, ast.Name)
                        ):
                            for tgt in sub.targets:
                                if (
                                    isinstance(tgt, ast.Attribute)
                                    and isinstance(tgt.value, ast.Name)
                                    and tgt.value.id == "self"
                                ):
                                    found.add(sub.value.func.id)
    return found


def controller_init_connect_lines(source: str) -> list[int]:
    """Return line numbers of ``.connect(...)`` calls inside ``PDFController.__init__``."""
    tree = ast.parse(source)
    hits: list[int] = []
    for node in tree.body:
        if isinstance(node, ast.ClassDef) and node.name == "PDFController":
            for item in node.body:
                if isinstance(item, ast.FunctionDef) and item.name == "__init__":
                    for sub in ast.walk(item):
                        if (
                            isinstance(sub, ast.Call)
                            and isinstance(sub.func, ast.Attribute)
                            and sub.func.attr == "connect"
                        ):
                            hits.append(sub.lineno)
    return sorted(hits)


def test_logging_basicconfig_only_in_main() -> None:
    offenders: list[str] = []
    for path in _prod_py_files():
        rel = path.relative_to(REPO_ROOT).as_posix()
        if rel == "main.py":
            continue
        lines = find_basicconfig_calls(path)
        if lines:
            offenders.extend(f"{rel}:{ln}" for ln in lines)
    assert not offenders, f"logging.basicConfig outside main.py: {offenders}"
    assert find_basicconfig_calls(Path("x.py"), "import logging\nlogging.basicConfig(level=logging.INFO)\n") == [2]


def test_every_package_dir_has_init_py(tmp_path: Path) -> None:
    missing = find_missing_init_dirs(REPO_ROOT)
    assert not missing, f"Package dirs missing __init__.py: {missing}"

    pkg = tmp_path / "model" / "new_subpkg"
    pkg.mkdir(parents=True)
    (pkg / "helper.py").write_text("x = 1\n", encoding="utf-8")
    assert find_missing_init_dirs(tmp_path) == ["model/new_subpkg"]


def test_pitfalls_index_matches_pitfalls_md() -> None:
    pitfalls = (REPO_ROOT / "docs" / "PITFALLS.md").read_text(encoding="utf-8")
    index = (REPO_ROOT / "docs" / "PITFALLS_INDEX.md").read_text(encoding="utf-8")
    expected = expected_pitfalls_index(pitfalls)
    assert index == expected, "docs/PITFALLS_INDEX.md is stale; run scripts/build_pitfalls_index.py"
    assert expected_pitfalls_index("## Second\n**Area:** core\n") != expected


def test_tool_manager_only_registers_sanctioned_extensions() -> None:
    src = (REPO_ROOT / "model" / "tools" / "manager.py").read_text(encoding="utf-8-sig")
    allowed = {"AnnotationTool", "WatermarkTool", "SearchTool", "OcrTool"}
    assert tool_manager_registered_classes(src) == allowed

    bad = "class ToolManager:\n    def __init__(self, model):\n        self.extra = ExtraTool(model)\n"
    assert "ExtraTool" in (tool_manager_registered_classes(bad) - allowed)


def test_pdf_controller_init_does_not_connect_signals_before_activate() -> None:
    src = (REPO_ROOT / "controller" / "pdf_controller.py").read_text(encoding="utf-8-sig")
    assert controller_init_connect_lines(src) == []

    bad = "class PDFController:\n    def __init__(self, m, v):\n        v.sig.connect(self._h)\n"
    assert controller_init_connect_lines(bad) == [3]


def find_vacuous_assertions(path: Path, source: str | None = None) -> list[tuple[int, str]]:
    """Return ``(lineno, kind)`` for trivially vacuous assertions in test code."""
    text = source if source is not None else path.read_text(encoding="utf-8-sig")
    tree = ast.parse(text)
    hits: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Assert):
            continue
        test = node.test
        if isinstance(test, ast.Constant) and test.value is True:
            hits.append((node.lineno, "assert True"))
        elif (
            isinstance(test, ast.Compare)
            and len(test.ops) == 1
            and len(test.comparators) == 1
            and isinstance(test.ops[0], ast.GtE)
            and isinstance(test.left, ast.Call)
            and isinstance(test.left.func, ast.Name)
            and test.left.func.id == "len"
            and isinstance(test.comparators[0], ast.Constant)
            and test.comparators[0].value == 0
        ):
            hits.append((node.lineno, "assert len(...) >= 0"))
    return sorted(hits)


def test_tests_contain_no_vacuous_tautology_assertions() -> None:
    offenders: list[str] = []
    for path in sorted((REPO_ROOT / "test_scripts").glob("*.py")):
        for ln, kind in find_vacuous_assertions(path):
            offenders.append(f"{path.name}:{ln} ({kind})")
    assert not offenders, f"Vacuous assertions found: {offenders}"
    assert find_vacuous_assertions(Path("t.py"), "def test_x():\n    assert True\n    assert len(items) >= 0\n") == [
        (2, "assert True"),
        (3, "assert len(...) >= 0"),
    ]


def test_ruff_catches_tautology_and_exception_antipatterns(tmp_path: Path) -> None:
    import subprocess
    import sys

    sample = tmp_path / "bad_rules.py"
    sample.write_text(
        "def f() -> None:\n"
        "    assert False, 'bad'\n"
        "    1 == 1\n",
        encoding="utf-8",
    )
    res = subprocess.run(
        [sys.executable, "-m", "ruff", "check", "--no-cache", "--config", str(REPO_ROOT / "pyproject.toml"), str(sample)],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert res.returncode == 1
    assert "B011" in res.stdout and "B015" in res.stdout


# --- a failure path must not re-arm its own timer (B7 drafts 4b review nit 1) -------------------------------------
# A `finally:`/`except` that schedules the enclosing function again retries forever, every tick, when the step
# keeps raising -- and the original exception is the only trace.  Retry from the success path, and count raised
# attempts with a cap and a log (main.py _drain_registry, REGISTRY_MAX_FAILURES).

_TIMER_CALLS = ("singleShot", "callLater", "call_later")


def _callee_name(call: ast.Call) -> str | None:
    func = call.func
    if isinstance(func, ast.Attribute):
        return func.attr
    return func.id if isinstance(func, ast.Name) else None


def _referenced_names(node: ast.AST) -> set[str]:
    names: set[str] = set()
    for sub in ast.walk(node):
        if isinstance(sub, ast.Name):
            names.add(sub.id)
        elif isinstance(sub, ast.Attribute):
            names.add(sub.attr)
    return names


def _timer_targets(fn: ast.AST) -> set[str]:
    """Names referenced by the callback argument of every timer call inside *fn*."""
    targets: set[str] = set()
    for sub in ast.walk(fn):
        if isinstance(sub, ast.Call) and _callee_name(sub) in _TIMER_CALLS:
            for arg in [*sub.args[1:], *(kw.value for kw in sub.keywords)]:
                targets |= _referenced_names(arg)
    return targets


def find_failure_path_self_rearms(source: str) -> list[tuple[int, str]]:
    """(line, function) for each call in a `finally:` or `except` body that re-arms the enclosing function:
    a timer call whose callback names it, or a call to a sibling scheduler whose timer callback names it."""
    tree = ast.parse(source)
    functions = [n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]
    schedulers: dict[str, set[str]] = {}
    for fn in functions:  # same-named methods of different classes add up instead of overwriting each other
        schedulers.setdefault(fn.name, set()).update(_timer_targets(fn))
    hits: list[tuple[int, str]] = []
    for fn in functions:
        for node in ast.walk(fn):
            if not isinstance(node, ast.Try):
                continue
            for body in (node.finalbody, *(handler.body for handler in node.handlers)):
                for stmt in body:
                    for sub in ast.walk(stmt):
                        if not isinstance(sub, ast.Call):
                            continue
                        name = _callee_name(sub)
                        callbacks = [*sub.args[1:], *(kw.value for kw in sub.keywords)]
                        direct = name in _TIMER_CALLS and any(fn.name in _referenced_names(a) for a in callbacks)
                        via = name in schedulers and name != fn.name and fn.name in schedulers[name]
                        if direct or via:
                            hits.append((sub.lineno, fn.name))
    return sorted(set(hits))


def test_no_failure_path_re_arms_its_own_timer() -> None:
    offenders = []
    for path in _prod_py_files():
        for line, name in find_failure_path_self_rearms(path.read_text(encoding="utf-8-sig")):
            offenders.append(f"{path.relative_to(REPO_ROOT).as_posix()}:{line} ({name})")
    assert offenders == [], "a finally/except re-arms its own timer (unbounded silent retry): " + ", ".join(offenders)


def test_failure_path_rearm_scan_catches_both_shapes() -> None:
    direct = (
        "def tick():\n"
        "    try:\n"
        "        step()\n"
        "    finally:\n"
        "        QTimer.singleShot(100, tick)\n"
    )
    via_scheduler = (
        "def schedule(ms):\n"
        "    QTimer.singleShot(ms, functools.partial(drain, object()))\n"
        "def drain(token):\n"
        "    try:\n"
        "        step()\n"
        "    except Exception:\n"
        "        schedule(100)\n"
    )
    success_path = (
        "def schedule(ms):\n"
        "    QTimer.singleShot(ms, drain)\n"
        "def drain():\n"
        "    try:\n"
        "        step()\n"
        "    except Exception:\n"
        "        log()\n"
        "    schedule(100)\n"
        "def deliver_later():\n"
        "    try:\n"
        "        pass\n"
        "    finally:\n"
        "        QTimer.singleShot(0, other)\n"
    )
    keyword = direct.replace("singleShot(100, tick)", "singleShot(100, functor=tick)")
    assert find_failure_path_self_rearms(direct) == [(5, "tick")]
    assert find_failure_path_self_rearms(keyword) == [(5, "tick")]
    assert find_failure_path_self_rearms(via_scheduler) == [(7, "drain")]
    assert find_failure_path_self_rearms(success_path) == []
