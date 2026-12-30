"""U3: a coordinator that goes away never destroys a worker thread that is still leaving.

The rare native crash of ``test_thumbnail_coordinator.py`` (0xC0000409, no Python traceback) was Qt's own fatal
"QThread: Destroyed while thread '' is still running": the worker's ``QThread`` was a child of its coordinator, the
coordinator stopped tracking it when the worker REPORTED finished, and ``~QObject`` then deleted it a moment before
its OS thread had left.  A thread belongs to the worker registry alone, which keeps it until ``wait(0)`` succeeds.

Each case runs in a child interpreter (the failure kills the process) with a thread that needs a while to leave.
"""
from __future__ import annotations

import ast
import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]

CHILD = r'''
import gc
import sys
import time

sys.path.insert(0, sys.argv[1])
import fitz
from PySide6.QtCore import QEventLoop, QThread, QTimer
from PySide6.QtWidgets import QApplication

app = QApplication([])
from controller.worker_registry import get_registry


class SlowToLeave(QThread):
    """The event loop has ended and every worker signal was sent; the OS thread is still there."""

    def run(self):
        self.exec()
        time.sleep(0.5)


def pump(predicate, seconds=10.0):
    end = time.monotonic() + seconds
    while not predicate():
        assert time.monotonic() < end, "timed out"
        app.processEvents(QEventLoop.ProcessEventsFlag.AllEvents, 20)


def blank_pdf():
    doc = fitz.open()
    doc.new_page()
    data = doc.tobytes()
    doc.close()
    return data


def thumbnail():
    import controller.thumbnail_coordinator as module
    from pathlib import Path

    module.QThread = SlowToLeave
    path = Path(sys.argv[3]) / "a.pdf"
    path.write_bytes(blank_pdf())
    stat = path.stat()
    source = module.ThumbnailFileSource(str(path), stat.st_size, stat.st_mtime_ns, None)
    painted = []
    coordinator = module.ThumbnailCoordinator(
        source_resolver=lambda _request: source, live_renderer=lambda *_a: None,
        batch_consumer=lambda _start, images: painted.append(images), identity_matches=lambda *_a: True)
    coordinator.request("sid", 1, 0, 1, "srgb")
    pump(lambda: painted)
    coordinator.cancel()
    coordinator.wait_for_done(1)  # timed out: the thread is still leaving


def page_render():
    import controller.page_render_coordinator as module

    module.QThread = SlowToLeave
    rendered = []
    coordinator = module.PageRenderCoordinator(
        result_consumer=lambda *_a: rendered.append(True), failure_consumer=lambda *_a: None,
        identity_matches=lambda *_a: True)
    coordinator.request(session_id="sid", generation=1, revision=0, page_index=0, quality="high", rendered_scale=1.0,
                        target_scale=1.0, color_profile="srgb", device_pixel_ratio=1.0, snapshot_bytes=blank_pdf())
    pump(lambda: rendered)
    coordinator.wait_for_done(1)  # timed out: the thread is still leaving


def plan_preview(end_first):
    import controller.text_commit_coordinator as module

    module.QThread = SlowToLeave
    coordinator = module.TextCommitPreviewCoordinator(
        result_consumer=lambda *_a: None, failure_consumer=lambda *_a: None, identity_matches=lambda *_a: True)
    coordinator.begin_session(module.PreviewSessionInput("key", 1, blank_pdf(), ""))
    pump(lambda: coordinator._thread.isRunning())
    if end_first:
        coordinator.wait_for_done(1)  # timed out: the thread is still leaving


{"thumbnail": thumbnail, "page_render": page_render, "plan_preview_ended": lambda: plan_preview(True),
 "plan_preview_open": lambda: plan_preview(False)}[sys.argv[2]]()
gc.collect()  # the coordinator is gone
print("COORDINATOR-GONE", flush=True)
assert get_registry().registered(), "nothing was left running: the case proves nothing"
pump(lambda: not get_registry().alive())
print("THREAD-LEFT", flush=True)
'''


@pytest.mark.parametrize("case", ["thumbnail", "page_render", "plan_preview_ended", "plan_preview_open"])
def test_a_dropped_coordinator_leaves_its_still_leaving_thread_to_the_registry(tmp_path: Path, case: str) -> None:
    script = tmp_path / "child.py"
    script.write_text(CHILD, encoding="utf-8")
    env = {**os.environ, "QT_QPA_PLATFORM": "offscreen", "QT_FORCE_STDERR_LOGGING": "1", "PYTHONUTF8": "1"}
    run = subprocess.run([sys.executable, str(script), str(REPO_ROOT), case, str(tmp_path)], capture_output=True,
                         text=True, encoding="utf-8", errors="replace", timeout=120, cwd=REPO_ROOT, env=env)
    report = f"exit 0x{run.returncode & 0xFFFFFFFF:08X}\n{run.stdout}\n{run.stderr[-1500:]}"
    assert run.returncode == 0, report
    assert run.stdout.split() == ["COORDINATOR-GONE", "THREAD-LEFT"], report


def _parented_threads(source: str) -> list[int]:
    """Lines constructing a bare ``QThread`` with an argument: its only parameter is the parent."""
    return sorted(
        node.lineno for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.Call) and (node.args or node.keywords)
        and (node.func.id if isinstance(node.func, ast.Name) else getattr(node.func, "attr", None)) == "QThread"
    )


def test_no_worker_thread_is_a_child_of_the_object_that_started_it() -> None:
    assert _parented_threads("a = QThread()\nb = QThread(self)\nc = QtCore.QThread(parent=view)\n") == [2, 3]
    offenders = {
        path.relative_to(REPO_ROOT).as_posix(): lines
        for folder in ("controller", "view", "src")
        for path in sorted((REPO_ROOT / folder).rglob("*.py"))
        if (lines := _parented_threads(path.read_text(encoding="utf-8-sig")))
    }
    assert offenders == {}, "destroying the parent destroys a QThread that may still be running (0xC0000409)"
