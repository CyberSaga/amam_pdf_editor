from __future__ import annotations

import threading
import uuid
from collections.abc import Callable
from dataclasses import dataclass, replace

import fitz
from PySide6.QtCore import QObject, QThread, Signal, Slot
from PySide6.QtGui import QImage

from controller.worker_registry import get_registry
from model.page_raster import rasterize_page
from src.render_worker.outcomes import RenderTimedOut, RenderTransportLost
from src.render_worker.process_client import DocSource, RenderJob, count_fallback
from utils.helpers import qimage_from_samples
from utils.qt_deferred import call_later
from utils.qt_workers import retire_worker_with


_THREAD_TOKEN_PROPERTY = "page_render_token"


@dataclass(frozen=True)
class PageRenderIdentity:
    token: str
    session_id: str
    generation: int
    revision: int
    page_index: int
    quality: str
    rendered_scale: float
    target_scale: float
    color_profile: str
    device_pixel_ratio: float
    # Device px (x0, y0, x1, y1).  In a request: this part alone will do.  In a result: the part the image covers;
    # None = the image is the full page, also when a part was asked for.
    view: tuple[int, int, int, int] | None = None


@dataclass(frozen=True)
class PageRenderRequest:
    identity: PageRenderIdentity
    snapshot_bytes: bytes | None = None
    document: DocSource | None = None


class _PageRenderWorker(QObject):
    rendered = Signal(object, object)
    failed = Signal(object, object)
    finished = Signal(object, bool)

    def __init__(self, request: PageRenderRequest) -> None:
        super().__init__()
        self._request: PageRenderRequest | None = request
        self._cancelled = threading.Event()

    def cancel(self) -> None:
        self._cancelled.set()

    @Slot()
    def run(self) -> None:
        request = self._request
        if request is None:
            return
        identity = request.identity
        doc: fitz.Document | None = None
        succeeded = False
        try:
            if self._cancelled.is_set() or QThread.currentThread().isInterruptionRequested():
                return
            doc = fitz.open(stream=request.snapshot_bytes, filetype="pdf")
            if identity.page_index < 0 or identity.page_index >= len(doc):
                raise ValueError(f"page_index={identity.page_index} out of range")
            raster = rasterize_page(
                doc, identity.page_index,
                identity.rendered_scale * identity.device_pixel_ratio,
                identity.color_profile,
                watermarks_json=request.document.watermarks_json if request.document else b'[]',
            )
            if self._cancelled.is_set() or QThread.currentThread().isInterruptionRequested():
                return
            self.rendered.emit(identity, qimage_from_samples(
                raster.samples, raster.width, raster.height, raster.stride, raster.alpha,
            ))
            succeeded = True
        except Exception as exc:
            if not self._cancelled.is_set():
                self.failed.emit(identity, exc)
        finally:
            if doc is not None:
                doc.close()
            self._request = None
            self.finished.emit(identity, succeeded)


class PageRenderCoordinator(QObject):
    """Run page-raster jobs one active at a time, each on its own ``QThread`` (a
    cancelled job's thread finishes by itself), and retain only the latest
    pending request."""

    def __init__(
        self,
        *,
        result_consumer: Callable[[PageRenderIdentity, QImage], None],
        failure_consumer: Callable[[PageRenderIdentity, Exception], None],
        identity_matches: Callable[[PageRenderIdentity], bool],
        parent: QObject | None = None,
        backend=None,
        owner: str | None = None,
        refusal_consumer: Callable[[PageRenderIdentity], None] | None = None,
        stale_consumer: Callable[[PageRenderIdentity], None] | None = None,
    ) -> None:
        super().__init__(parent)
        # Called when a request ends WITHOUT a result because shutdown refused it (a refused thread
        # start from any dispatch path, or the pool answering ``owner_released``): the batch owner
        # must release whatever it holds for that request, no completion will ever arrive.
        self._refusal_consumer = refusal_consumer
        # D29: called when a request the controller still wants ends because its document source went stale (the
        # model published a revision the controller's render identity does not track, e.g. OCR text or a save):
        # the owner dispatches it again against a fresh source instead of waiting for a reply that never comes.
        self._stale_consumer = stale_consumer
        self._answered: set[str] = set()  # tokens whose result or failure reached its consumer
        self._result_consumer = result_consumer
        self._failure_consumer = failure_consumer
        self._identity_matches = identity_matches
        self._active: PageRenderRequest | None = None
        self._pending: PageRenderRequest | None = None
        self._threads: dict[str, tuple[QThread, _PageRenderWorker]] = {}
        self._cancelled_tokens: set[str] = set()
        self._backend = backend
        self._owner = owner
        self._process_tokens: set[str] = set()
        self._capacity_waiting: set[str] = set()
        if backend is not None:
            backend.job_done.connect(self._on_job_done)

    @property
    def active_token(self) -> str | None:
        return self._active.identity.token if self._active is not None else None

    @property
    def has_active_job(self) -> bool:
        return self._active is not None or self._pending is not None

    def request(
        self,
        *,
        session_id: str,
        generation: int,
        revision: int,
        page_index: int,
        quality: str,
        rendered_scale: float,
        target_scale: float,
        color_profile: str,
        device_pixel_ratio: float,
        snapshot_bytes: bytes | None = None,
        document: DocSource | None = None,
        view: tuple[int, int, int, int] | None = None,
    ) -> str | None:
        """Queue or start a render; the token, or ``None`` when shutdown refused the thread start."""
        identity = PageRenderIdentity(
            token=str(uuid.uuid4()),
            session_id=session_id,
            generation=generation,
            revision=revision,
            page_index=page_index,
            quality=quality,
            rendered_scale=float(rendered_scale),
            target_scale=float(target_scale),
            color_profile=color_profile,
            device_pixel_ratio=float(device_pixel_ratio),
            view=view,
        )
        request = PageRenderRequest(identity=identity, snapshot_bytes=snapshot_bytes, document=document)
        if self._active is not None:
            self._pending = request
            self._cancel_active()
        elif not self._start_worker(request):
            return None
        return identity.token

    def cancel(self, session_id: str | None = None) -> None:
        pending = self._pending
        if pending is not None and (
            session_id is None or pending.identity.session_id == session_id
        ):
            self._pending = None
        active = self._active
        if active is not None and (
            session_id is None or active.identity.session_id == session_id
        ):
            self._cancel_active()

    def wait_for_done(self, timeout_ms: int = 1000) -> bool:
        self.cancel()
        stopped = True
        for thread, _worker in list(self._threads.values()):
            thread.requestInterruption()
            thread.quit()
            stopped = thread.wait(timeout_ms) and stopped
        return stopped

    def _cancel_active(self) -> None:
        active = self._active
        if active is None:
            return
        token = active.identity.token
        self._cancelled_tokens.add(token)
        if token in self._capacity_waiting:
            self._capacity_waiting.discard(token)
            self._thread_finished(token)
            return
        if token in self._process_tokens:
            self._backend.cancel(token)
            return
        entry = self._threads.get(token)
        if entry is not None:
            thread, worker = entry
            worker.cancel()
            thread.requestInterruption()

    def _start_worker(self, request: PageRenderRequest) -> bool:
        """``False`` only when shutdown refused the start of a render thread."""
        identity = request.identity
        if request.document is not None and self._backend is not None:
            self._active = request
            self._process_tokens.add(identity.token)
            self._backend.submit(RenderJob(
                identity.token, self._owner, 'page', request.document,
                identity.page_index, identity.rendered_scale * identity.device_pixel_ratio,
                identity.color_profile, foreground_intent=str(identity.generation),
                promotion_allowed=identity.quality == 'high', view=identity.view,
            ))
            return True
        return self._start_thread(request)

    def _start_thread(self, request: PageRenderRequest) -> bool:
        identity = request.identity
        if request.snapshot_bytes is None:
            try:
                data = request.document.snapshot_provider() if request.document else None
                if data is None:  # the source went stale before its bytes were read (stale consumer, D29)
                    self._active = request
                    self._thread_finished(identity.token)
                    return True
                request = PageRenderRequest(identity, data, request.document)
            except Exception as exc:
                self._active = request
                self._accept_failure(identity, exc)
                self._thread_finished(identity.token)
                return True
        thread = QThread()  # no parent: the registry owns it until its OS thread has left (U3, 0xC0000409)
        worker = _PageRenderWorker(request)
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.rendered.connect(self._accept_result)
        worker.failed.connect(self._accept_failure)
        worker.finished.connect(thread.quit)
        retirement = retire_worker_with(thread, worker)
        # GATE15-3: never connect the thread's signal to a lambda that captures
        # ``self``.  The connection lives on the QThread, so the lambda kept this
        # coordinator's Python wrapper alive until the thread was destroyed (while
        # the thread was still this object's child, its own destruction then freed
        # the coordinator, which deleted the very thread being destroyed: native
        # abort in an unrelated later processEvents).  A bound-slot connection
        # holds no strong reference and is severed with the receiver; the token
        # travels on the thread itself and is read back through ``sender()``.
        thread.setProperty(_THREAD_TOKEN_PROPERTY, identity.token)
        thread.finished.connect(self._on_thread_finished_signal)
        # No ``finished -> deleteLater``: ``dispose=True`` lets the registry delete the exited thread.
        self._active = request
        self._threads[identity.token] = (thread, worker)

        def cancel_thread() -> None:  # non-blocking, idempotent: the quit gate repeats it
            worker.cancel()
            thread.requestInterruption()

        if not get_registry().start_owned(thread, cancel_thread, dispose=True):
            retirement.release()
            # Shutdown began: nothing started (the registry discarded the thread), so unwind exactly
            # as a finished job would and tell the requester nothing is in flight.
            self._thread_finished(identity.token)
            self._notify_refused(identity)
            return False
        return True

    def _notify_refused(self, identity: PageRenderIdentity) -> None:
        if self._refusal_consumer is not None:
            self._refusal_consumer(identity)

    def _notify_stale(self, identity: PageRenderIdentity) -> None:
        if self._stale_consumer is not None:
            self._stale_consumer(identity)

    @Slot(str, object)
    def _on_job_done(self, token, outcome):
        if token not in self._process_tokens:
            return
        self._process_tokens.discard(token)
        try:
            self._consume_process_reply(token, outcome)
        finally:
            consumed = getattr(self._backend, 'result_consumed', None)
            if consumed:
                consumed(token)

    def _consume_process_reply(self, token, outcome):
        request = self._active
        if request is None or request.identity.token != token:
            return
        identity = request.identity
        if outcome.status == 'owner_released':
            self._pending = None
            if self._is_wanted(identity):
                # The pool was shut down (or admission closed at its launch): no image will come, also not from a
                # fresh source, so this is a refusal even when the source went stale meanwhile.
                self._thread_finished(token, answered=True)
                self._notify_refused(identity)
                return
        if self._is_current(identity):
            if outcome.status == 'image':
                self._accept_result(identity, outcome.image, outcome.region)
            elif outcome.status == 'capacity':
                self._capacity_waiting.add(token)
                call_later(self, 100, lambda: self._retry_capacity(request))
                return
            elif outcome.status in {'unavailable', 'oversize', 'error'}:
                count_fallback(self._backend.metrics, outcome)
                self._start_thread(request)
                return
            elif outcome.status in {'transport_lost', 'timeout'}:
                exc = RenderTransportLost() if outcome.status == 'transport_lost' else RenderTimedOut()
                self._accept_failure(identity, exc)
            elif outcome.status == 'stale':  # the pool saw a stale source that reads current again here
                self._thread_finished(token, answered=True)
                self._notify_stale(identity)
                return
        self._thread_finished(token)  # a wanted request whose source alone went stale goes to the stale consumer

    def _retry_capacity(self, request):
        token = request.identity.token
        if token not in self._capacity_waiting:
            return
        self._capacity_waiting.discard(token)
        if self._is_current(request.identity):
            self._start_worker(request)
        elif self._active is request:
            self._thread_finished(token)

    def _is_current(self, identity: PageRenderIdentity) -> bool:
        active = self._active
        return bool(self._is_wanted(identity) and (active.document is None or active.document.is_current()))

    def _is_wanted(self, identity: PageRenderIdentity) -> bool:
        """The controller still wants this request; its document source may have gone stale (D29)."""
        active = self._active
        return bool(
            active is not None
            and active.identity == identity
            and identity.token not in self._cancelled_tokens
            and self._identity_matches(identity)
        )

    @Slot(object, object)
    def _accept_result(self, identity: PageRenderIdentity, image: QImage,
                       region: tuple[int, int, int, int] | None = None) -> None:
        # The in-App thread always renders the full page, so its signal carries no region.
        if self._is_current(identity):
            self._answered.add(identity.token)
            self._result_consumer(identity if identity.view == region else replace(identity, view=region), image)

    @Slot(object, object)
    def _accept_failure(self, identity: PageRenderIdentity, exc: Exception) -> None:
        if self._is_current(identity):
            self._answered.add(identity.token)
            self._failure_consumer(identity, exc)

    @Slot()
    def _on_thread_finished_signal(self) -> None:
        sender = self.sender()
        token = sender.property(_THREAD_TOKEN_PROPERTY) if sender is not None else None
        if isinstance(token, str):
            self._thread_finished(token)

    def _thread_finished(self, token: str, *, answered: bool = False) -> None:
        # No wait here: the thread is registry-owned (``dispose=True``), which joins it with
        # ``wait(0)`` on the GUI thread and deletes it afterwards.
        # D29 chokepoint: the active request ends here on every path (process reply, capacity retry, thread result or
        # failure, unreadable snapshot).  If the controller still wants it, no consumer was called, and only its
        # source went stale, it is handed to the stale consumer so the owner dispatches it again.
        active = self._active
        stale = (
            not answered
            and token not in self._answered
            and active is not None
            and active.identity.token == token
            and self._is_wanted(active.identity)
            and not self._is_current(active.identity)
        )
        self._answered.discard(token)
        self._threads.pop(token, None)
        self._cancelled_tokens.discard(token)
        if self._active is not None and self._active.identity.token == token:
            self._active = None
        pending = self._pending
        self._pending = None
        if pending is not None:
            self._start_worker(pending)
        elif stale and active is not None:
            self._notify_stale(active.identity)
