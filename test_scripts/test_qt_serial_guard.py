"""Class guards for concurrent Qt children (plans/suite-runtime-step6-qt-parallel.md 2.3, 2.4).

scripts/run_suite.py runs up to ``--qt-workers`` Qt test files at once.  A Qt file that reads a wall clock and asserts
an ordering (``<``, ``<=``, ``>``, ``>=``) may be timing something that CPU contention can break, so it either carries
the module-level ``pytest.mark.qt_serial`` (run_suite then runs it with no other Qt child alive) or is listed in
``ALLOWLIST`` with the reason it is safe beside other children.  The allowlist may only shrink: drop an entry when its
file stops matching, and lower ``_ALLOWLIST_CEILING`` with it; never raise the ceiling to add a file -- read the file
against plan 2.2 and mark it, or make its clock use contention-proof.

Pure lane: this file imports no Qt; it reads sources with ``ast``.
"""
from __future__ import annotations

import ast
from pathlib import Path

from scripts import run_suite

REPO_ROOT = Path(__file__).resolve().parents[1]
TEST_DIR = REPO_ROOT / "test_scripts"

_CLOCKS = frozenset(
    {"perf_counter", "perf_counter_ns", "monotonic", "monotonic_ns", "time", "time_ns", "process_time", "process_time_ns"}
)
# Qt timers that measure elapsed time; constructing one counts as reading a clock.
_QT_CLOCK_CLASSES = frozenset({"QElapsedTimer", "QDeadlineTimer"})
_ORDERING_ASSERT_METHODS = frozenset({"assertLess", "assertLessEqual", "assertGreater", "assertGreaterEqual"})

# Guard hits that stay parallel: file name -> why its clock reads and ordering asserts are safe beside other children.
# Each entry was read against plan 2.2 on 2026-12-10 (a reader, and an Opus judge for the costly or risky ones).
ALLOWLIST: dict[str, str] = {
    "test_cjk_ext_b_font.py": "clock only in a 20 s wait-until deadline; ordering asserts compare name length and byte size",
    "test_multi_tab_plan.py": "clock only in pump loops and 3-10 s wait-until deadlines (>= 13x); asserts compare layout",
    "test_object_probe_child_text.py": "perf_counter only measures and prints; ordering asserts compare span counts, sizes",
    "test_object_probe_stdout_flood.py": "perf_counter times a ~1 ms in-memory parse against a 2.0 s limit (>= 200x)",
    "test_pdf_merge_workflow.py": "clock only in fixed event-pump windows; ordering asserts compare revisions, xref counts",
    "test_print_speed.py": "one 20 s spool budget vs 0.86-0.96 s measured (21x); 3x contention still leaves ~7x",
    "test_published_reads.py": "clock only in 5 s / 1 s wait-until loops for millisecond events; asserts count yields",
    "test_render_fault_matrix_live.py": "clock only in 10-30 s wait-until deadlines and a fake-clock seed; asserts counts >= 1",
    "test_render_process_client.py": "clock only forges an already-expired deadline; the ordering assert is frame_gui_ms > 0",
    "test_save_recovery_error_message.py": "clock only in a fixed-length event pump; the one ordering assert is a file size > 0",
    "test_search_jump_highlight.py": "clock only in pump loops (no outcome deadline); asserts compare scene-rect geometry",
    "test_shell_tab_ux.py": "clock only in a 2 s wait-until for a 20 ms toast and settle pumps; asserts compare sizes",
    "test_startup_timeline.py": "clock only in a 20 s wait-until (16x); asserts sort events, wall > 1e9, a sleep lower bound",
    "test_table_objects.py": "clock only in a 30 s wait-until for the probe child's answer; '<' compares drawing y0",
    "test_text_commit_apply_by_token.py": "clock only in pumps and a 15 s wait-until; asserts compare run count, plan generation",
    "test_text_commit_editor_mouse_gestures.py": "clock only in 10-15 s wait-untils and settle pumps (its 50 ms budget test "
    "moved to the qt_serial test_text_commit_ring_ratio_cost.py); asserts compare caret and geometry",
    "test_text_commit_finalize_by_result.py": "clock only in pumps, 30 s wait-untils and event stamps; asserts compare counts",
    "test_text_commit_finalize_policy.py": "monotonic() only stamps toasts; ordering asserts are counts and pixel widths",
    "test_text_commit_ui_real_corpus.py": "clock only in 10-300 s wait-until deadlines and settle pumps; asserts compare sizes",
    "test_text_edit_rotated_page_gui.py": "clock only in 3 s / 15 s wait-untils and pumps; asserts compare rects, pixels, ink",
    "test_thumbnail_fill_width.py": "clock only in 100-1500 ms settle pumps; ordering asserts compare icon / viewport widths",
    "test_thumbnails_survive_same_session_render.py": "clock only in a 20 s wait-until and fixed pumps; asserts a row count",
    "test_vector_scan_child.py": "clock only in 20 s / 90 s wait-until deadlines; asserts compare a header length to a cap",
}
_ALLOWLIST_CEILING = 23


def _source(path: Path) -> str:
    return path.read_text(encoding="utf-8", errors="replace").lstrip("\ufeff")


def _reads_wall_clock(tree: ast.AST) -> bool:
    """A call of a ``time`` clock (``import time [as t]`` or ``from time import <clock> [as c]``), or a Qt
    ``QElapsedTimer`` / ``QDeadlineTimer``."""
    modules: set[str] = set()
    functions: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules.update(alias.asname or alias.name for alias in node.names if alias.name == "time")
        elif isinstance(node, ast.ImportFrom) and node.module == "time":
            functions.update(alias.asname or alias.name for alias in node.names if alias.name in _CLOCKS)
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        name = func.attr if isinstance(func, ast.Attribute) else func.id if isinstance(func, ast.Name) else None
        if name in _QT_CLOCK_CLASSES:
            return True
        if isinstance(func, ast.Attribute) and func.attr in _CLOCKS and isinstance(func.value, ast.Name):
            if func.value.id in modules:
                return True
        elif isinstance(func, ast.Name) and func.id in functions:
            return True
    return False


def _has_ordering_assert(tree: ast.AST) -> bool:
    for node in ast.walk(tree):
        if isinstance(node, ast.Assert):
            for sub in ast.walk(node.test):
                if isinstance(sub, ast.Compare) and any(
                    isinstance(op, (ast.Lt, ast.LtE, ast.Gt, ast.GtE)) for op in sub.ops
                ):
                    return True
        elif (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr in _ORDERING_ASSERT_METHODS
        ):
            return True
    return False


def _test_files() -> list[Path]:
    return run_suite.discover(TEST_DIR)


def _is_qt(path: Path, source: str) -> bool:
    return run_suite.classify(source, f"test_scripts/{path.name}") == "qt"


def _guard_hit(source: str) -> bool:
    tree = ast.parse(source)
    return _reads_wall_clock(tree) and _has_ordering_assert(tree)


def test_qt_files_that_time_and_compare_are_serial_or_allowlisted() -> None:
    offenders = []
    for path in _test_files():
        source = _source(path)
        if not _is_qt(path, source) or path.name in ALLOWLIST or run_suite.is_qt_serial(source):
            continue
        if _guard_hit(source):
            offenders.append(path.name)
    assert offenders == [], (
        "these Qt files read a wall clock and assert an ordering, but are neither pytest.mark.qt_serial nor in "
        "ALLOWLIST; read each against plans/suite-runtime-step6-qt-parallel.md 2.2 (a)-(c) and mark it or make "
        f"its clock use contention-proof: {offenders}"
    )


def test_the_allowlist_names_live_guard_hits_with_reasons_and_only_shrinks() -> None:
    assert len(ALLOWLIST) == _ALLOWLIST_CEILING, (
        "the allowlist may only shrink: lower _ALLOWLIST_CEILING to len(ALLOWLIST) when you drop an entry; "
        "mark a new file qt_serial instead of adding it"
    )
    stale = []
    for name, reason in ALLOWLIST.items():
        path = TEST_DIR / name
        assert len(reason.split()) >= 4, f"{name}: give the reason it is safe beside other Qt children"
        if not path.is_file():
            stale.append(f"{name}: no such file")
            continue
        source = _source(path)
        if not _is_qt(path, source):
            stale.append(f"{name}: not in the Qt lane")
        elif run_suite.is_qt_serial(source):
            stale.append(f"{name}: already qt_serial")
        elif not _guard_hit(source):
            stale.append(f"{name}: no longer reads a clock and asserts an ordering")
    assert stale == [], f"drop these entries and lower _ALLOWLIST_CEILING: {stale}"


_NOT_YET_MARK = "not-yet check:"


def _fixed_waits_then_assert(source: str) -> list[int]:
    """Lines of a ``qWait(<constant>)`` statement directly followed by an ``assert``.

    A fixed wait then an assert bets that a timer or queued event lands inside the wait; CPU contention from a
    concurrent child (or the pure job) can push it past the end.  A wait that checks something has *not* happened
    yet is safe (contention only delays it) and says so with a ``# not-yet check: <reason>`` comment on its line.
    """
    tree = ast.parse(source)
    lines = source.splitlines()
    found = []
    for node in ast.walk(tree):
        for field in ("body", "orelse", "finalbody"):
            body = getattr(node, field, None)
            if not isinstance(body, list):
                continue
            for stmt, after in zip(body, body[1:]):
                if not (isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Call) and isinstance(after, ast.Assert)):
                    continue
                call = stmt.value
                func = call.func
                name = func.attr if isinstance(func, ast.Attribute) else func.id if isinstance(func, ast.Name) else None
                if name != "qWait" or not call.args or not isinstance(call.args[0], ast.Constant):
                    continue
                here = lines[stmt.lineno - 1]
                comment = here.split("#", 1)[1].strip() if "#" in here else ""
                if comment.startswith(_NOT_YET_MARK) and len(comment[len(_NOT_YET_MARK):].split()) >= 3:
                    continue
                found.append(stmt.lineno)
    return sorted(found)


def test_qt_files_never_assert_after_a_fixed_wait() -> None:
    offenders = []
    for path in _test_files():
        source = _source(path)
        if not _is_qt(path, source):
            continue
        offenders += [f"{path.name}:{line}" for line in _fixed_waits_then_assert(source)]
    assert offenders == [], (
        "a fixed QTest.qWait(N) followed by an assert races CPU contention from concurrent run_suite children; poll "
        "until the condition holds (with a generous deadline), or mark a not-yet check with "
        f"'# {_NOT_YET_MARK} <reason>': {offenders}"
    )


def test_the_fixed_wait_guard_sees_the_pattern() -> None:
    hit = "def t():\n    QTest.qWait(130)\n    assert done\n"
    marked = "def t():\n    QTest.qWait(50)  # not-yet check: the 100 ms timer cannot have fired\n    assert not done\n"
    polled = "def t():\n    while not done:\n        QTest.qWait(10)\n    assert done\n"
    assert _fixed_waits_then_assert(hit) == [2]
    assert _fixed_waits_then_assert(marked) == []
    assert _fixed_waits_then_assert(polled) == []
    assert _reads_wall_clock(ast.parse("timer = QElapsedTimer()\n"))
    assert _reads_wall_clock(ast.parse("deadline = QtCore.QDeadlineTimer(100)\n"))


def _qt_serial_uses(tree: ast.Module) -> tuple[list[int], list[int]]:
    """(lines of qt_serial inside a module-level pytestmark, lines of every qt_serial attribute anywhere)."""
    allowed: list[int] = []
    for stmt in tree.body:
        targets = stmt.targets if isinstance(stmt, ast.Assign) else [stmt.target] if isinstance(stmt, ast.AnnAssign) else []
        if any(isinstance(t, ast.Name) and t.id == "pytestmark" for t in targets):
            allowed += [n.lineno for n in ast.walk(stmt) if isinstance(n, ast.Attribute) and n.attr == "qt_serial"]
    every = [n.lineno for n in ast.walk(tree) if isinstance(n, ast.Attribute) and n.attr == "qt_serial"]
    return allowed, every


def test_qt_serial_is_a_module_level_qt_mark_with_a_reason() -> None:
    problems = []
    for path in sorted(TEST_DIR.glob("*.py")):
        source = _source(path)
        try:
            tree = ast.parse(source)
        except SyntaxError:
            continue
        allowed, every = _qt_serial_uses(tree)
        misplaced = sorted(set(every) - set(allowed))
        if misplaced:
            problems.append(f"{path.name}:{misplaced[0]}: qt_serial outside the module-level pytestmark has no effect")
        if not allowed:
            continue
        if not path.name.startswith("test_") or not _is_qt(path, source):
            problems.append(f"{path.name}: qt_serial on a file run_suite does not run as a Qt job")
        if not run_suite.is_qt_serial(source):
            problems.append(f"{path.name}: run_suite does not read this pytestmark as qt_serial")
        lines = source.splitlines()
        line = allowed[0]
        here = lines[line - 1]
        above = lines[line - 2].strip() if line >= 2 else ""
        comment = here.split("#", 1)[1] if "#" in here else above.lstrip("#") if above.startswith("#") else ""
        if len(comment.split()) < 3:
            problems.append(f"{path.name}:{line}: give the qt_serial reason in a comment beside it")
    assert problems == []


def test_the_runner_reads_every_marked_file_as_serial() -> None:
    marked = [p for p in _test_files() if run_suite.is_qt_serial(_source(p))]
    jobs = run_suite.build_jobs(marked, "qt", None, [])
    assert [job.name for job in jobs if not job.serial] == []
    assert len(jobs) == len(marked)


def _calls(tree: ast.AST, names: set[str]) -> list[ast.Call]:
    found = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            func = node.func
            name = func.attr if isinstance(func, ast.Attribute) else func.id if isinstance(func, ast.Name) else None
            if name in names:
                found.append(node)
    return found


def test_tests_never_take_the_real_single_instance_name() -> None:
    """2.4: without server_name= both calls use the per-user production pipe, shared by every concurrent child
    (and the owner's running app); tests pass a uuid-based name instead."""
    offenders = []
    for path in sorted(TEST_DIR.glob("test_*.py")):
        tree = ast.parse(_source(path))
        for call in _calls(tree, {"try_become_server", "send_to_running_instance"}):
            if not any(keyword.arg == "server_name" for keyword in call.keywords):
                offenders.append(f"{path.name}:{call.lineno}")
    assert offenders == []


_PIPE_NAME_CALLS = frozenset({"_listen_server", "removeServer"})  # the name is the first argument


def test_tests_never_use_a_fixed_pipe_name() -> None:
    """2.4: a constant pipe name is shared by every concurrent run of its file (two run_suite invocations, or a
    copy of the pattern in another file beside it in the pool); build it with uuid, as test_single_instance_forwarding
    does.  Checks the name given to ``_listen_server`` / ``QLocalServer.removeServer`` and every ``server_name=``."""
    offenders = []
    for path in sorted(TEST_DIR.glob("*.py")):
        try:
            tree = ast.parse(_source(path))
        except SyntaxError:
            continue
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            called = func.attr if isinstance(func, ast.Attribute) else func.id if isinstance(func, ast.Name) else None
            names = [keyword.value for keyword in node.keywords if keyword.arg == "server_name"]
            if node.args and called in _PIPE_NAME_CALLS:
                names.append(node.args[0])
            if any(isinstance(name, ast.Constant) and isinstance(name.value, str) for name in names):
                offenders.append(f"{path.name}:{node.lineno}")
    assert offenders == [], f"a fixed single-instance pipe name (build it with uuid.uuid4().hex): {offenders}"


def test_main_run_becomes_the_single_instance_server_only_with_the_event_loop() -> None:
    """2.4: the test harness runs main.run(start_event_loop=False), so concurrent children never contend for the
    production pipe; pinned structurally because a run with the loop would block the test."""
    tree = ast.parse(_source(REPO_ROOT / "main.py"))
    run = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "run")
    guarded = [
        call
        for stmt in ast.walk(run)
        if isinstance(stmt, ast.If) and isinstance(stmt.test, ast.Name) and stmt.test.id == "start_event_loop"
        for call in _calls(stmt, {"try_become_server"})
    ]
    every = _calls(run, {"try_become_server"})
    assert every, "main.run no longer calls try_become_server: update this pin"
    assert {id(c) for c in every} <= {id(c) for c in guarded}
