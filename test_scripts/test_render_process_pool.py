from __future__ import annotations

from contextlib import contextmanager

from PySide6.QtCore import QObject, Signal
from PySide6.QtTest import QTest

from src.render_worker.process_client import DocSource, JobOutcome, RenderJob
from src.render_worker.process_pool import RenderProcessPool


class Client(QObject):
    job_done = Signal(str, object)
    stopped = Signal()

    def __init__(self, parent, **kwargs):
        super().__init__(parent)
        self._active = None
        self._queue = []
        self._process = None
        self.loaded_key = None
        self.pid = 0
        self.metrics = dict(starts=0, images=0, doc_loads=0, fallbacks=0,
                            child_peak_mb=None, ipc_bytes=0, frame_gui_ms=[])
        self.jobs = []
        self.cancelled = []
        self.owners = set()

    def register_owner(self):
        owner = str(len(self.owners))
        self.owners.add(owner)
        return owner

    def release_owner(self, owner):
        self.owners.discard(owner)

    def release_document(self, owner, session):
        pass

    def start(self):
        if self._process is None:
            self._process = object()
            self.metrics['starts'] += 1

    def submit(self, job):
        self.start()
        self.jobs.append(job)
        if self._active is None:
            self._active = job
        else:
            self._queue.append(job)

    def cancel(self, token, status='cancelled', **kwargs):
        self.cancelled.append(token)
        # Logical completion need not mean the native call has stopped.
        self.job_done.emit(token, JobOutcome(status))

    def finish(self, status='image'):
        job, self._active = self._active, None
        if job:
            self.loaded_key = job.doc.doc_key
            self.job_done.emit(job.job_id, JobOutcome(status))
        if self._queue:
            self._active = self._queue.pop(0)

    def sample_memory(self):
        pass

    @contextmanager
    def path_loads_held(self, timeout):
        yield

    def shutdown(self):
        self._process = None
        self._active = None
        self._queue.clear()
        self.stopped.emit()


def make(qapp, **kwargs):
    kwargs.setdefault('client_factory', Client)
    pool = RenderProcessPool(**kwargs)
    owner = pool.register_owner()
    pool.foreground_presented(owner, 's@0')
    replies = []
    pool.job_done.connect(lambda token, outcome: replies.append((token, outcome.status)))
    return pool, owner, replies


def job(owner, token, lane='thumb', doc='s@0'):
    return RenderJob(token, owner, lane, DocSource(doc, None, lambda: b'pdf'),
                     0, 1., 'srgb', lane if lane == 'thumb' else 'page')


def test_unknown_reservation_keeps_one_compute_child(qapp):
    pool, owner, _ = make(qapp)
    pool.submit(job(owner, 'a'))
    pool.submit(job(owner, 'b'))
    assert len(pool.children) == 1
    pool.shutdown()


def test_idle_healthy_secondary_serves_foreground_before_primary_recall(qapp):
    pool, owner, _ = make(qapp, expansion_allowed=lambda: True)
    pool.submit(job(owner, 'old-page', lane='page'))
    pool.submit(job(owner, 'background'))
    pool.children[1].finish()
    pool.result_consumed('background')
    pool.cancel('old-page')
    pool.submit(job(owner, 'new-page', lane='page'))
    assert pool.children[1]._active is not None
    assert pool.children[1]._active.job_id == 'new-page'
    assert not pool.children[0]._queue, 'do not recall a healthy busy child when an idle slot exists'
    pool.shutdown()


def test_admitted_second_worker_is_lazy_and_pool_shared_by_owners(qapp):
    pool, owner, _ = make(qapp, expansion_allowed=lambda: True)
    other = pool.register_owner()
    pool.foreground_presented(other, 's@0')
    pool.start()
    assert len(pool.children) == 1
    pool.submit(job(owner, 'a'))
    pool.submit(job(other, 'b'))
    assert len(pool.children) == 2
    assert sum(child._active is not None for child in pool.children) == 2
    pool.shutdown()


def test_completed_background_does_not_starve_queued_foreground(qapp):
    pool, owner, replies = make(qapp, expansion_allowed=lambda: True)
    for token in ('a', 'b', 'c'):
        pool.submit(job(owner, token))
    pool.submit(job(owner, 'visible', lane='page'))
    # Borrowed foreground slot delegates recall to the existing child client.
    assert any(child._queue and child._queue[0].job_id == 'visible' for child in pool.children)
    assert all(not child._queue or len(child._queue) == 1 for child in pool.children)
    pool.shutdown()
    qapp.processEvents()
    assert len({token for token, _ in replies}) == len(replies)


def test_pending_limit_is_explicit_and_does_not_start_more_children(qapp):
    pool, owner, replies = make(qapp, max_pending=2)
    for token in ('a', 'b', 'c', 'd'):
        pool.submit(job(owner, token))
    qapp.processEvents()
    assert ('d', 'capacity') in replies
    assert len(pool._queue) <= 2 and len(pool.children) == 1
    pool.shutdown()


def _wait_until(predicate, timeout_ms: int = 2000) -> bool:
    """Poll the event loop until predicate() holds; a fixed wait races CPU contention from concurrent children."""
    for _ in range(timeout_ms // 10):
        if predicate():
            return True
        QTest.qWait(10)
    return predicate()


def test_cancelled_native_work_still_owns_its_slot(qapp):
    pool, owner, replies = make(qapp)
    pool.submit(job(owner, 'a'))
    child = pool.children[0]
    pool.cancel('a')
    pool.submit(job(owner, 'b'))
    assert child._active.job_id == 'a'
    assert not child._queue
    child.finish()
    assert _wait_until(lambda: child._active is not None and child._active.job_id == 'b')
    assert replies.count(('a', 'cancelled')) == 1
    pool.shutdown()


def test_release_owner_only_cancels_that_windows_work(qapp):
    pool, owner, replies = make(qapp, expansion_allowed=lambda: True)
    other = pool.register_owner()
    pool.submit(job(owner, 'a'))
    pool.submit(job(other, 'b'))
    pool.submit(job(owner, 'c'))
    pool.release_owner(owner)
    qapp.processEvents()
    assert ('a', 'owner_released') in replies and ('c', 'owner_released') in replies
    assert not any(token == 'b' for token, _ in replies)
    pool.shutdown()


def test_pool_shutdown_reaps_children_and_reports_each_job_once(qapp):
    pool, owner, replies = make(qapp, expansion_allowed=lambda: True)
    for token in ('a', 'b', 'c'):
        pool.submit(job(owner, token))
    pool.shutdown()
    qapp.processEvents()
    assert pool._process is None
    assert sorted(token for token, _ in replies) == ['a', 'b', 'c']


def test_pending_document_release_is_scoped_to_revision_session(qapp):
    pool, owner, replies = make(qapp)
    pool.submit(job(owner, 'a', doc='live@0'))
    pool.submit(job(owner, 'b', doc='closed@1'))
    pool.submit(job(owner, 'c', doc='live@1'))
    pool.release_document(owner, 'closed')
    qapp.processEvents()
    assert ('b', 'cancelled') in replies
    assert [item.job_id for item in pool._queue] == ['c']
    pool.shutdown()


def test_admission_alone_does_not_start_second_before_presentation(qapp):
    pool = RenderProcessPool(client_factory=Client, expansion_allowed=lambda: True)
    owner = pool.register_owner()
    pool.submit(job(owner, 'a'))
    pool.submit(job(owner, 'b'))
    assert len(pool.children) == 1
    pool.foreground_presented(owner, 's@0')
    assert len(pool.children) == 2
    pool.shutdown()


def test_unconsumed_images_retain_global_credit(qapp):
    pool, owner, _ = make(qapp, expansion_allowed=lambda: True)
    pool.submit(job(owner, 'a'))
    pool.submit(job(owner, 'b'))
    pool.submit(job(owner, 'c'))
    pool.children[1].finish()
    qapp.processEvents()
    assert len(pool.children[1].jobs) == 1
    pool.result_consumed('b')
    assert len(pool.children[1].jobs) == 2
    pool.shutdown()


def test_closed_owner_returns_its_buffered_credit(qapp):
    pool, owner, _ = make(qapp, expansion_allowed=lambda: True)
    other = pool.register_owner()
    pool.foreground_presented(other, 's@0')
    pool.submit(job(owner, 'a'))
    pool.children[0].finish()
    pool.submit(job(other, 'b'))
    pool.submit(job(other, 'c'))
    assert len(pool.children[0].jobs) == 1
    pool.release_owner(owner)
    assert len(pool.children[0].jobs) == 2
    pool.shutdown()


def test_disabled_primary_does_not_bypass_healthy_worker(qapp):
    pool, owner, replies = make(qapp, expansion_allowed=lambda: True)
    pool.submit(job(owner, 'a'))
    pool.submit(job(owner, 'b'))
    primary, healthy = pool.children
    primary._disabled = True
    primary.finish('transport_lost')
    pool.submit(job(owner, 'visible', lane='page'))
    assert len(primary.jobs) == 1
    assert healthy._queue[0].job_id == 'visible'
    assert not any(token == 'visible' and status == 'unavailable' for token, status in replies)
    pool.shutdown()


def test_cancelled_foreground_activates_real_client_recall(qapp):
    import fitz
    from src.render_worker.process_client import RenderProcessClient
    from test_scripts.test_render_process_client import DelayedExitProcess

    clock = [1.]
    pool = RenderProcessPool(client_factory=lambda parent, **kwargs: RenderProcessClient(
        parent, process_factory=DelayedExitProcess, monotonic=lambda: clock[0], **kwargs))
    owner = pool.register_owner()
    with fitz.open() as document:
        document.new_page()
        data = document.tobytes()
    source = DocSource('s@0', None, lambda: data)
    pool.submit(RenderJob('old', owner, 'page', source, 0, 1., 'srgb'))
    child = pool.children[0]
    process = child._process
    process.reply({'type': 'ready', 'pid': 123, 'fitz_version': fitz.VersionBind})
    process.reply({'type': 'doc_ready', 'doc_key': 's@0', 'page_count': 1})
    pool.cancel('old')
    pool.submit(RenderJob('new', owner, 'page', source, 0, 1., 'srgb'))
    try:
        assert child._recall_timer.isActive()
        clock[0] += .151
        child._check_deadline()
        assert process.kill_requested
        assert child._process is process, 'replacement cannot precede actual exit'
    finally:
        pool.shutdown()
        process.exit_now()
        qapp.processEvents()


def test_foreground_reclaims_other_windows_buffered_thumbnail_credit(qapp):
    pool, owner, replies = make(qapp, expansion_allowed=lambda: True)
    other = pool.register_owner()
    revoked = []
    pool.image_revoked.connect(revoked.append)
    pool.submit(job(owner, 'tail'))
    pool.submit(job(owner, 'slow-prefix'))
    pool.children[0].finish()
    qapp.processEvents()  # the tail is now buffered by its consumer
    pool.submit(job(other, 'visible', lane='page'))
    assert revoked == ['tail']
    assert pool.children[0]._active.job_id == 'visible'
    assert replies.count(('tail', 'image')) == 1
    pool.shutdown()


def test_reentrant_recall_replaces_not_yet_delivered_image(qapp):
    pool, owner, replies = make(qapp, expansion_allowed=lambda: True)
    other = pool.register_owner()
    pool.submit(job(owner, 'tail'))
    pool.submit(job(owner, 'prefix'))
    pool.children[1].finish()
    pool.children[0].finish()

    def consume(token, outcome):
        if token == 'prefix':
            pool.submit(job(other, 'visible', lane='page'))

    pool.job_done.connect(consume)
    qapp.processEvents()
    assert ('tail', 'cancelled') in replies
    assert ('tail', 'image') not in replies
    pool.shutdown()


def test_pool_reports_unavailable_only_when_every_child_is_disabled(qapp):
    pool, _owner, _ = make(qapp, expansion_allowed=lambda: True)
    child = pool.children[0]
    assert pool.unavailable is False
    child._disabled = False
    assert pool.unavailable is False
    child._disabled = True
    assert pool.unavailable is True
    pool.shutdown()


class ParkingClient(Client):
    """Optional children refuse admission at first submit, like the real client."""

    def __init__(self, parent, **kwargs):
        super().__init__(parent)
        self.kwargs = kwargs
        self._parked = False
        self.unparked = 0
        self.can_start = self.kwargs.get('admission') != 'optional'

    def submit(self, job):
        if not self.can_start:
            self._parked = True
            self.job_done.emit(job.job_id, JobOutcome('admission_deferred'))
            return
        super().submit(job)

    def unpark(self):
        self.unparked += 1
        if self.can_start:
            self._parked = False


def test_pool_gives_every_child_the_ledger_and_its_admission_class(qapp):
    from src.render_worker.resource_ledger import ResourceLedger

    ledger = ResourceLedger(byte_limit=1000, slot_limit=2)
    pool, owner, _ = make(qapp, client_factory=ParkingClient, resource_ledger=ledger,
                          required_charge=100, optional_charge=40, expansion_allowed=lambda: True)
    pool.submit(job(owner, 'a'))
    pool.submit(job(owner, 'b'))
    first, second = pool.children
    assert first.kwargs['resource_ledger'] is ledger and second.kwargs['resource_ledger'] is ledger
    assert (first.kwargs['admission'], first.kwargs['process_reservation_bytes']) == ('required', 100)
    assert (second.kwargs['admission'], second.kwargs['process_reservation_bytes']) == ('optional', 40)
    pool.shutdown()


def test_children_get_no_admission_arguments_without_a_ledger(qapp):
    pool, owner, _ = make(qapp, client_factory=ParkingClient, expansion_allowed=lambda: True)
    pool.submit(job(owner, 'a'))
    pool.submit(job(owner, 'b'))
    assert all('resource_ledger' not in child.kwargs and 'admission' not in child.kwargs
               for child in pool.children)
    pool.shutdown()


def test_expansion_waits_for_the_ledger_to_have_room(qapp):
    from src.render_worker.resource_ledger import ResourceLedger

    ledger = ResourceLedger(byte_limit=130, slot_limit=2)
    held = ledger.try_reserve('first', 'process', 100, compute_slots=1, required=True)
    pool, owner, _ = make(qapp, client_factory=ParkingClient, resource_ledger=ledger,
                          required_charge=100, optional_charge=40, expansion_allowed=lambda: True)
    pool.submit(job(owner, 'a'))
    pool.submit(job(owner, 'b'))
    assert len(pool.children) == 1, 'the optional charge does not fit, so no second child is created'
    assert held is not None
    pool.shutdown()


def test_deferred_job_is_served_by_the_primary_and_not_reported_as_done(qapp):
    from src.render_worker.resource_ledger import ResourceLedger

    ledger = ResourceLedger(byte_limit=1000, slot_limit=2)
    pool, owner, replies = make(qapp, client_factory=ParkingClient, resource_ledger=ledger,
                                required_charge=100, optional_charge=40, expansion_allowed=lambda: True)
    pool.submit(job(owner, 'a'))
    pool.submit(job(owner, 'b'))
    qapp.processEvents()
    first, second = pool.children
    assert second._parked
    assert [token for token, _status in replies] == [], 'a deferral is not a completion'
    assert first._active is not None and first._active.job_id == 'a'
    assert 'b' in pool._jobs and pool._jobs['b'][1] is None, 'the deferred job waits in the pool'
    first.finish()
    pool.result_consumed('a')
    assert _wait_until(lambda: first._active is not None and first._active.job_id == 'b')
    first.finish()
    assert _wait_until(lambda: len(replies) >= 2)
    assert [(token, status) for token, status in replies] == [('a', 'image'), ('b', 'image')]
    pool.shutdown()


def test_parked_child_is_not_counted_as_thumbnail_capacity(qapp):
    from src.render_worker.resource_ledger import ResourceLedger

    ledger = ResourceLedger(byte_limit=1000, slot_limit=2)
    pool, owner, _ = make(qapp, client_factory=ParkingClient, resource_ledger=ledger,
                          required_charge=100, optional_charge=40, expansion_allowed=lambda: True)
    pool.submit(job(owner, 'a'))
    pool.submit(job(owner, 'b'))
    qapp.processEvents()
    assert pool.children[1]._parked
    pool._expansion_allowed = lambda: False
    assert pool.thumbnail_window == 1
    pool.shutdown()


def test_parked_child_is_retried_when_admission_returns(qapp):
    from src.render_worker.resource_ledger import ResourceLedger

    ledger = ResourceLedger(byte_limit=1000, slot_limit=2)
    allowed = [True]
    pool, owner, _ = make(qapp, client_factory=ParkingClient, resource_ledger=ledger,
                          required_charge=100, optional_charge=40, expansion_allowed=lambda: allowed[0])
    pool.submit(job(owner, 'a'))
    pool.submit(job(owner, 'b'))
    qapp.processEvents()
    second = pool.children[1]
    assert second._parked
    allowed[0] = False
    attempts = second.unparked
    pool.submit(job(owner, 'c'))
    assert second.unparked == attempts, 'no retry while expansion is not allowed'
    allowed[0] = True
    second.can_start = True
    pool.submit(job(owner, 'd'))
    assert second.unparked == attempts + 1 and not second._parked
    pool.shutdown()


def sized_job(owner, token, size, lane='thumb', doc='s@0'):
    from src.render_worker.process_client import FileRef

    return RenderJob(token, owner, lane, DocSource(doc, FileRef('x.pdf', size, 1), lambda: b'pdf'),
                     0, 1., 'srgb', lane if lane == 'thumb' else 'page')


def test_optional_child_is_not_added_for_a_document_over_the_guard(qapp):
    pool, owner, _ = make(qapp, client_factory=ParkingClient, expansion_allowed=lambda: True,
                          optional_max_doc_bytes=100)
    pool.submit(sized_job(owner, 'a', 101))
    pool.submit(sized_job(owner, 'b', 101))
    assert len(pool.children) == 1
    pool.shutdown()


def test_optional_child_is_added_for_a_document_within_the_guard(qapp):
    pool, owner, _ = make(qapp, client_factory=ParkingClient, expansion_allowed=lambda: True,
                          optional_max_doc_bytes=100)
    pool.submit(sized_job(owner, 'a', 100))
    pool.submit(sized_job(owner, 'b', 100))
    assert len(pool.children) == 2
    pool.shutdown()


def test_unknown_document_size_never_expands_when_a_guard_is_set(qapp):
    pool, owner, _ = make(qapp, client_factory=ParkingClient, expansion_allowed=lambda: True,
                          optional_max_doc_bytes=100)
    pool.submit(job(owner, 'a'))
    pool.submit(job(owner, 'b'))
    assert len(pool.children) == 1
    pool.shutdown()


def test_existing_second_child_does_not_receive_an_oversize_document(qapp):
    pool, owner, _ = make(qapp, client_factory=ParkingClient, expansion_allowed=lambda: True,
                          optional_max_doc_bytes=100)
    pool.submit(sized_job(owner, 'a', 50))
    pool.submit(sized_job(owner, 'b', 50))
    assert len(pool.children) == 2
    first, second = pool.children
    first.finish()
    second.finish()
    pool.result_consumed('a')
    pool.result_consumed('b')
    pool.submit(sized_job(owner, 'big', 500, doc='big@0'))
    qapp.processEvents()
    assert second._active is None and not second._queue
    assert first._active is not None and first._active.job_id == 'big'
    pool.shutdown()


def test_no_guard_keeps_the_previous_behaviour(qapp):
    pool, owner, _ = make(qapp, client_factory=ParkingClient, expansion_allowed=lambda: True)
    pool.submit(job(owner, 'a'))
    pool.submit(job(owner, 'b'))
    assert len(pool.children) == 2
    pool.shutdown()


def test_pool_adds_children_up_to_max_children(qapp):
    pool, owner, _ = make(qapp, client_factory=ParkingClient, expansion_allowed=lambda: True,
                          max_children=3)
    for token in 'abcd':
        pool.submit(job(owner, token))
    assert len(pool.children) == 3
    assert pool.thumbnail_window == 3
    pool.shutdown()


def test_default_pool_never_exceeds_two_children(qapp):
    pool, owner, _ = make(qapp, client_factory=ParkingClient, expansion_allowed=lambda: True)
    for token in 'abcd':
        pool.submit(job(owner, token))
    assert len(pool.children) == 2 and pool.thumbnail_window == 2
    pool.shutdown()


def test_max_children_is_validated():
    import pytest

    for bad in (0, 4, True, 2.0):
        with pytest.raises(ValueError):
            RenderProcessPool(max_children=bad)


def test_thumbnail_window_for_a_document_over_the_guard_is_one(qapp):
    pool, owner, _ = make(qapp, client_factory=ParkingClient, expansion_allowed=lambda: True,
                          optional_max_doc_bytes=100, max_children=3)
    for token in 'abcd':
        pool.submit(sized_job(owner, token, 50))
    assert pool.thumbnail_window == 3
    assert pool.window_for(sized_job(owner, 'x', 50).doc) == 3
    assert pool.window_for(sized_job(owner, 'y', 500).doc) == 1
    assert pool.window_for(job(owner, 'z').doc) == 1, 'unsized documents stay on the primary'
    pool.shutdown()
