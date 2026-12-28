"""The registry deletes a finished QThread only after its owner heard ``finished``.

A sweep triggered by an unrelated start (or by the quit poll) sees the exited thread while its ``finished`` calls are
still queued on the GUI thread.  Deleting it then left the owner with a dead wrapper: closing the window raised
"Internal C++ object (QThread) already deleted", and the owner's slot never became free again."""

from __future__ import annotations

import fitz
import pytest
import shiboken6
from PySide6.QtCore import QCoreApplication, QEvent, QThread

from controller.page_render_coordinator import PageRenderCoordinator
from controller.thumbnail_coordinator import ThumbnailCoordinator, ThumbnailFileSource
from controller.worker_registry import WorkerRegistry, get_registry
from test_scripts.qt_teardown import flush_deferred_deletes


def _pdf_bytes() -> bytes:
    doc = fitz.open()
    doc.new_page(width=120, height=80)
    data = doc.tobytes()
    doc.close()
    return data


def _exit_without_events(thread: QThread) -> None:
    """The OS thread leaves while no GUI-thread event is processed (``quit`` is thread-safe)."""
    for _ in range(300):
        thread.quit()
        if thread.wait(20):
            return
    raise AssertionError("worker thread did not finish")


def _flush_deletes_only() -> None:
    """What ``QTest.qWait`` does between two event passes: ``DeferredDelete`` ahead of the queued calls."""
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)


def _render_coordinator() -> PageRenderCoordinator:
    return PageRenderCoordinator(
        result_consumer=lambda *_a: None, failure_consumer=lambda *_a: None, identity_matches=lambda _i: True,
    )


def _request(coordinator: PageRenderCoordinator) -> str | None:
    return coordinator.request(
        session_id="s", generation=1, revision=0, page_index=0, quality="high", rendered_scale=1.0, target_scale=1.0,
        color_profile="srgb", device_pixel_ratio=1.0, snapshot_bytes=_pdf_bytes(),
    )


@pytest.mark.parametrize("sweep", ["alive", "_sweep"])
def test_finished_is_delivered_before_the_thread_is_deleted(qapp, sweep) -> None:
    registry = WorkerRegistry()
    thread = QThread()
    heard: list[bool] = []
    thread.finished.connect(lambda: heard.append(shiboken6.isValid(thread)))
    assert registry.start_owned(thread, dispose=True)
    _exit_without_events(thread)
    getattr(registry, sweep)()
    assert registry.registered() == []  # it no longer runs: the quit gate does not wait for the delivery
    _flush_deletes_only()
    assert shiboken6.isValid(thread) and heard == []
    qapp.processEvents()
    assert heard == [True]
    flush_deferred_deletes()
    assert not shiboken6.isValid(thread)


def test_closing_after_an_early_sweep_does_not_touch_a_deleted_render_thread(qapp) -> None:
    coordinator = _render_coordinator()
    assert _request(coordinator)
    (thread, _worker), = coordinator._threads.values()
    _exit_without_events(thread)
    get_registry().alive()
    _flush_deletes_only()
    coordinator.cancel()  # PDFController.handle_app_close
    assert coordinator.wait_for_done(1000) is True
    qapp.processEvents()
    assert coordinator.active_token is None and coordinator._threads == {}
    flush_deferred_deletes()


def test_an_early_sweep_does_not_jam_the_render_slot(qapp) -> None:
    coordinator = _render_coordinator()
    assert _request(coordinator)
    (thread, _worker), = coordinator._threads.values()
    _exit_without_events(thread)
    get_registry().alive()
    _flush_deletes_only()
    qapp.processEvents()
    assert not coordinator.has_active_job  # else every later page render waits for a thread that is gone
    flush_deferred_deletes()


def test_an_early_sweep_does_not_leave_a_deleted_thumbnail_thread(qapp, tmp_path) -> None:
    path = tmp_path / "a.pdf"
    path.write_bytes(_pdf_bytes())
    stat = path.stat()
    coordinator = ThumbnailCoordinator(
        source_resolver=lambda _r: ThumbnailFileSource(str(path), stat.st_size, stat.st_mtime_ns, None),
        live_renderer=lambda *_a: None, batch_consumer=lambda *_a: None, identity_matches=lambda *_a: True,
    )
    coordinator.request("s", 1, 0, 1, "srgb")
    (thread, _worker), = coordinator._threads.values()
    _exit_without_events(thread)
    get_registry().alive()
    _flush_deletes_only()
    coordinator.cancel()
    assert coordinator.wait_for_done(1000) is True
    for _ in range(50):  # its slot is freed one timer turn after the worker finished
        qapp.processEvents()
        QThread.msleep(1)
    assert coordinator._threads == {}
    flush_deferred_deletes()


def test_thumbnail_slot_is_free_once_its_thread_can_be_deleted(qapp, tmp_path) -> None:
    """One event pass delivers ``finished`` and queues the deletion; a slot freed by a later timer was still taken."""
    path = tmp_path / "a.pdf"
    path.write_bytes(_pdf_bytes())
    stat = path.stat()
    coordinator = ThumbnailCoordinator(
        source_resolver=lambda _r: ThumbnailFileSource(str(path), stat.st_size, stat.st_mtime_ns, None),
        live_renderer=lambda *_a: None, batch_consumer=lambda *_a: None, identity_matches=lambda *_a: True,
    )
    coordinator.request("s", 1, 0, 1, "srgb")
    (thread, _worker), = coordinator._threads.values()
    _exit_without_events(thread)
    get_registry().alive()
    qapp.processEvents()
    _flush_deletes_only()
    coordinator.cancel()
    assert coordinator.wait_for_done(1000) is True
    flush_deferred_deletes()
