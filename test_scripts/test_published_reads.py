"""B7 drafts 4a (plans/b7-drafts.md Order 4a, D17): readers read one published revision.

Red first.  The model hands out a published revision stamp and the bytes of that revision from one read; the worker
snapshot cache, the render-process document source (page renders and PROCESS thumbnails, the continuous search jump)
and the search worker take source and stamp together, and a source made before a later publication never serves the
successor (it is not current and its snapshot is None).  The transaction-only reader guards are gone: the live
thumbnail, the jump paint and the stale-index batch read the published document while a write transaction holds the
gate, and a static check fails if ``live_allowed`` / ``_write_busy`` come back.  Fixtures are built here with fitz.
"""

from __future__ import annotations

import ast
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import fitz

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from controller.pdf_controller import PDFController  # noqa: E402
from model.pdf_model import PDFModel  # noqa: E402
from test_scripts.test_vector_owner_draft import SQUARE, _open, _page_stream, _plan  # noqa: E402


def _text_pdf(tmp_path: Path, name: str = "t.pdf") -> str:
    doc = fitz.open()
    for i in range(3):
        doc.new_page(width=300, height=400).insert_text((40, 60), f"page {i + 1} original")
    path = tmp_path / name
    doc.save(path)
    doc.close()
    return str(path)


def _model(tmp_path: Path) -> PDFModel:
    model = PDFModel()
    model.open_pdf(_text_pdf(tmp_path))
    return model


def _unbumped_write(model: PDFModel, text: str = "WRITTEN") -> None:
    """A model write the controller is not told about (like OCR's invisible text): the render revision stays put."""
    model.doc[0].insert_text((40, 120), text)
    model.edit_count += 1


def _dirty(model: PDFModel) -> None:
    """Unsaved without a write (the content revision stays): render sources are snapshots, not the file."""
    model._sessions_by_id[model.get_active_session_id()].transferred_dirty = True


def _text_of(data: bytes) -> str:
    doc = fitz.open(stream=data, filetype="pdf")
    try:
        return doc[0].get_text()
    finally:
        doc.close()


def _controller(model: PDFModel) -> PDFController:
    ctl = PDFController.__new__(PDFController)
    ctl.model = model
    ctl.view = MagicMock()
    ctl._is_lost = lambda session_id=None: False  # type: ignore[method-assign]
    ctl._render_revision_by_session = {}
    ctl._worker_snapshot_cache = None
    return ctl


# ---- the model: one read gives the stamp and the bytes of the same published revision ---------------------------
def test_a_published_read_carries_the_revision_it_read(tmp_path):
    model = _model(tmp_path)
    first = model.capture_published_snapshot()
    assert first.revision == model.published_revision()
    assert first.revision[0] == model.get_active_session_id()
    assert "page 1 original" in _text_of(first.data)
    _unbumped_write(model)
    second = model.capture_published_snapshot()
    assert second.revision != first.revision
    assert "WRITTEN" in _text_of(second.data) and "WRITTEN" not in _text_of(first.data)


def test_no_published_revision_without_a_document():
    assert PDFModel().published_revision() is None


def test_a_history_free_vector_publish_moves_the_published_revision(tmp_path):
    model = _open(tmp_path)
    token, plan = _plan(model)
    before = model.published_revision()
    assert model.commit_vector_plan(plan, token) is not None, model.last_object_op_refusal
    assert model.published_revision() != before  # no history record, still a new revision (D25)


def test_a_read_during_the_draft_sees_the_complete_preceding_revision(tmp_path):
    """A read that lands in a vector delete's pump gets the published (pre-swap) revision whole, stamped with it."""
    model = _open(tmp_path)
    token, plan = _plan(model)
    before = model.capture_published_snapshot()
    during: list = []

    def on_yield(done: int, total: int) -> None:
        if done == total:
            during.append(model.capture_published_snapshot())

    model.vector_last_pass_ms = 1000.0  # the slow path pumps at T0 and T1
    assert model.commit_vector_plan(plan, token, on_yield=on_yield) is not None, model.last_object_op_refusal
    assert len(during) >= 2
    assert all(read.revision == before.revision and read.data == before.data for read in during)
    after = model.capture_published_snapshot()
    assert after.revision != before.revision and SQUARE not in _page_stream(model)


# ---- the worker snapshot cache is keyed by the published revision -----------------------------------------------
def test_the_worker_snapshot_cache_follows_the_published_revision(tmp_path):
    ctl = _controller(_model(tmp_path))
    first = ctl.capture_worker_snapshot()
    assert first.revision == ctl.model.published_revision()
    assert ctl.capture_worker_snapshot_bytes() is first.data  # same revision: the cached bytes
    _unbumped_write(ctl.model)
    second = ctl.capture_worker_snapshot()
    assert second.revision == ctl.model.published_revision() != first.revision
    assert "WRITTEN" in _text_of(ctl.capture_worker_snapshot_bytes())


# ---- the render-process source (page render, PROCESS thumbnail, continuous search jump) -------------------------
def test_a_process_source_made_before_a_later_revision_never_serves_it(tmp_path):
    ctl = _controller(_model(tmp_path))
    sid = ctl.model.get_active_session_id()
    _dirty(ctl.model)
    _unbumped_write(ctl.model, "FIRST")
    source = ctl._render_document_source(sid)
    assert source.file is None and source.is_current()
    served = source.snapshot_provider()
    assert served == ctl.model.capture_published_snapshot().data  # key and bytes from the same revision
    _unbumped_write(ctl.model, "SECOND")
    assert not source.is_current()
    assert source.snapshot_provider() is None  # never the successor's bytes under the old key
    fresh = ctl._render_document_source(sid)
    assert fresh.doc_key != source.doc_key  # the child's document cache cannot hand the old revision back
    assert "SECOND" in _text_of(fresh.snapshot_provider())


def test_a_process_source_made_during_a_draft_is_stale_after_the_swap(tmp_path):
    model = _open(tmp_path)
    ctl = _controller(model)
    sid = model.get_active_session_id()
    _dirty(model)
    token, plan = _plan(model)
    made: list = []

    def on_yield(done: int, total: int) -> None:
        if done == total and not made:
            made.append(ctl._render_document_source(sid))
            made.append(made[0].snapshot_provider())

    model.vector_last_pass_ms = 1000.0
    assert model.commit_vector_plan(plan, token, on_yield=on_yield) is not None, model.last_object_op_refusal
    source, served = made
    assert SQUARE in fitz.open(stream=served, filetype="pdf")[0].read_contents()  # the preceding revision, whole
    assert not source.is_current() and source.snapshot_provider() is None


# ---- a source made stale by a publication the controller was not told about does not stall the reader (D29) ------
def _stale_backend():
    from PySide6.QtCore import QObject, Signal

    from src.render_worker.process_client import JobOutcome

    class _Backend(QObject):
        job_done = Signal(str, object)
        image_revoked = Signal(str)
        ready = True

        def __init__(self):
            super().__init__()
            self.jobs: list = []
            self.metrics = {"fallbacks": 0}

        def submit(self, job):
            self.jobs.append(job)

        def cancel(self, token):
            self.job_done.emit(token, JobOutcome("cancelled"))

    return _Backend()


def test_a_stale_page_render_reply_for_a_current_request_is_handed_back(qapp):
    """The pool answers ``stale`` when the source's published stamp moved (OCR text, a save) while the controller's
    render identity is still current: the request must end in a consumer, not silently (the batch stays pending)."""
    from PySide6.QtGui import QImage

    from controller.page_render_coordinator import PageRenderCoordinator
    from src.render_worker.process_client import DocSource, JobOutcome

    backend = _stale_backend()
    results, stale = [], []
    coordinator = PageRenderCoordinator(
        result_consumer=lambda *args: results.append(args), failure_consumer=lambda *args: None,
        identity_matches=lambda identity: True, backend=backend, owner="owner",
        stale_consumer=stale.append,
    )
    token = coordinator.request(session_id="s", generation=3, revision=1, page_index=2, quality="high",
                                rendered_scale=1.0, target_scale=1.0, color_profile="srgb", device_pixel_ratio=1.0,
                                document=DocSource("s@1#A", None, lambda: b"pdf"))
    backend.job_done.emit(token, JobOutcome("stale"))
    assert [(i.session_id, i.generation, i.page_index) for i in stale] == [("s", 3, 2)]
    assert not results and not coordinator.has_active_job
    # an image is not stale, and a reply for a request the controller has moved past is not handed back
    token = coordinator.request(session_id="s", generation=4, revision=1, page_index=0, quality="high",
                                rendered_scale=1.0, target_scale=1.0, color_profile="srgb", device_pixel_ratio=1.0,
                                document=DocSource("s@1#B", None, lambda: b"pdf"))
    backend.job_done.emit(token, JobOutcome("image", QImage(1, 1, QImage.Format_RGB888)))
    assert len(stale) == 1 and len(results) == 1


def _blank_pdf() -> bytes:
    doc = fitz.open()
    doc.new_page(width=50, height=50)
    try:
        return doc.tobytes()
    finally:
        doc.close()


def _pump_for(qapp, seconds: float, until=lambda: False) -> None:
    import time

    end = time.monotonic() + seconds
    while time.monotonic() < end and not until():
        qapp.processEvents()
        time.sleep(0.01)


def test_a_thread_render_whose_source_goes_stale_is_handed_back(qapp):
    """Thread mode (and every process fallback): the source goes stale while the thread renders, so the result is
    dropped; the request must still end in the stale consumer, once."""
    from controller.page_render_coordinator import PageRenderCoordinator
    from src.render_worker.process_client import DocSource

    current = [True]
    data = _blank_pdf()
    results, stale = [], []
    coordinator = PageRenderCoordinator(
        result_consumer=lambda *args: results.append(args), failure_consumer=lambda *args: None,
        identity_matches=lambda identity: True, stale_consumer=stale.append,
    )
    coordinator.request(session_id="s", generation=2, revision=1, page_index=0, quality="high", rendered_scale=1.0,
                        target_scale=1.0, color_profile="srgb", device_pixel_ratio=1.0,
                        document=DocSource("s@1#A", None, lambda: data, is_current=lambda: current[0]))
    current[0] = False  # a publication lands while the thread renders
    _pump_for(qapp, 5, until=lambda: not coordinator.has_active_job)
    _pump_for(qapp, 0.1)
    assert not results and [(i.session_id, i.generation) for i in stale] == [("s", 2)]
    coordinator.wait_for_done()


def test_a_capacity_retry_whose_source_went_stale_is_handed_back(qapp):
    from controller.page_render_coordinator import PageRenderCoordinator
    from src.render_worker.process_client import DocSource, JobOutcome

    backend = _stale_backend()
    current = [True]
    stale: list = []
    coordinator = PageRenderCoordinator(
        result_consumer=lambda *args: None, failure_consumer=lambda *args: None,
        identity_matches=lambda identity: True, backend=backend, owner="owner", stale_consumer=stale.append,
    )
    token = coordinator.request(session_id="s", generation=2, revision=1, page_index=0, quality="high",
                                rendered_scale=1.0, target_scale=1.0, color_profile="srgb", device_pixel_ratio=1.0,
                                document=DocSource("s@1#A", None, lambda: b"pdf", is_current=lambda: current[0]))
    backend.job_done.emit(token, JobOutcome("capacity"))
    current[0] = False  # published while the capacity retry waits
    _pump_for(qapp, 1.0, until=lambda: bool(stale))
    _pump_for(qapp, 0.2)
    assert len(stale) == 1 and not coordinator.has_active_job


def test_a_stale_page_render_continues_the_batch_or_requeues_the_single_page(qapp, monkeypatch):
    from controller.page_render_coordinator import PageRenderIdentity

    ctl = PDFController.__new__(PDFController)
    ctl.view = SimpleNamespace(continuous_pages=True)
    batches, dispatched = [], []
    ctl._process_visible_render_batch = lambda sid, gen: batches.append((sid, gen))  # type: ignore[method-assign]
    ctl._dispatch_page_render_request = (  # type: ignore[method-assign]
        lambda sid, page, quality, gen: dispatched.append((sid, page, quality, gen)) or True)
    ctl._render_batch_pending_by_session = {"s": True}
    identity = PageRenderIdentity(token="tok", session_id="s", generation=7, revision=1, page_index=3, quality="high",
                                  rendered_scale=1.0, target_scale=1.0, color_profile="srgb", device_pixel_ratio=1.0)
    ctl._on_page_render_source_stale(identity)
    qapp.processEvents()
    assert batches == [("s", 7)] and ctl._render_batch_pending_by_session["s"] is True  # the batch goes on
    ctl.view.continuous_pages = False
    ctl._single_page_render_target = ("s", 7, 3, None)
    ctl._on_page_render_source_stale(identity)
    assert dispatched == [("s", 3, "high", 7)]  # a fresh source for the same page


def test_a_stale_thumbnail_source_is_resolved_again_and_the_pass_completes(qapp):
    from PySide6.QtGui import QImage

    from controller.thumbnail_coordinator import ThumbnailCoordinator
    from src.render_worker.process_client import DocSource, JobOutcome

    backend = _stale_backend()
    published = [1]
    painted: list[int] = []

    def resolve(_request):
        stamp = published[0]
        return DocSource(f"s@1#{stamp}", None, lambda: b"pdf", is_current=lambda: published[0] == stamp)

    coordinator = ThumbnailCoordinator(
        source_resolver=lambda request: None, live_renderer=lambda *a: QImage(2, 2, QImage.Format_RGB888),
        batch_consumer=lambda start, images: painted.append(start), identity_matches=lambda *a: True,
        backend=backend, owner="owner", process_source_resolver=resolve,
    )
    coordinator.request("s", 1, 0, 2, "srgb")
    first = backend.jobs[-1]
    published[0] = 2  # a publication the controller was not told about (no render revision bump)
    backend.job_done.emit(first.job_id, JobOutcome("stale"))
    for _ in range(5):
        qapp.processEvents()
    assert coordinator.has_active_job, "the pass was dropped instead of resolved again"
    image = QImage(2, 2, QImage.Format_RGB888)
    for _ in range(2):
        job = backend.jobs[-1]
        assert job.doc.doc_key == "s@1#2"
        backend.job_done.emit(job.job_id, JobOutcome("image", image))
        for _ in range(5):
            qapp.processEvents()
    assert painted == [0, 1] and not coordinator.has_active_job


def test_a_callback_holding_the_old_thumbnail_source_does_not_cancel_the_fresh_one(qapp):
    from controller.thumbnail_coordinator import ThumbnailCoordinator
    from src.render_worker.process_client import DocSource, JobOutcome

    backend = _stale_backend()
    cancelled: list[str] = []
    backend.cancel = lambda token: cancelled.append(token)  # type: ignore[method-assign]
    published = [1]

    def resolve(_request):
        stamp = published[0]
        return DocSource(f"s@1#{stamp}", None, lambda: b"pdf", is_current=lambda: published[0] == stamp)

    coordinator = ThumbnailCoordinator(
        source_resolver=lambda request: None, live_renderer=lambda *a: None,
        batch_consumer=lambda *a: None, identity_matches=lambda *a: True,
        backend=backend, owner="owner", process_source_resolver=resolve,
    )
    coordinator.request("s", 1, 0, 3, "srgb")
    old_doc, request = backend.jobs[-1].doc, coordinator._active
    published[0] = 2
    backend.job_done.emit(backend.jobs[-1].job_id, JobOutcome("stale"))
    fresh = backend.jobs[-1]
    assert fresh.doc.doc_key == "s@1#2"
    cancelled.clear()
    coordinator._submit_process_page(request, 1, old_doc)  # a queued next-page call made before the swap
    assert cancelled == [] and fresh.job_id in coordinator._process_jobs


# ---- the search worker gets bytes and stamp from one read -------------------------------------------------------
def test_the_search_worker_reads_one_published_revision(tmp_path, qapp, monkeypatch):
    from controller import search_coordinator as sc

    ctl = _controller(_model(tmp_path))
    handed: list = []

    class _Worker(sc.QObject):
        hits_found = sc.Signal(int, int, list)
        failed = sc.Signal(int, object)
        finished = sc.Signal(int)

        def __init__(self, tool, query, total, gen, doc_bytes):
            super().__init__()
            handed.append(doc_bytes)

        def run(self):
            self.finished.emit(0)

        def request_cancel(self):
            pass

    monkeypatch.setattr(sc, "_SearchWorker", _Worker)
    monkeypatch.setattr(sc, "get_registry", lambda: SimpleNamespace(start_owned=lambda *a, **k: True))
    ctl._get_ui_state = lambda _sid: SimpleNamespace(search_state=None)  # type: ignore[method-assign]
    coordinator = sc.SearchCoordinator(ctl)
    _unbumped_write(ctl.model, "NEEDLE")
    coordinator.search_text("NEEDLE")
    published = ctl.model.capture_published_snapshot()
    assert coordinator.search_revision == published.revision
    assert handed == [published.data]
    coordinator.cancel()


# ---- the transaction-only reader guards are gone ----------------------------------------------------------------
def test_the_stale_index_batch_reads_the_published_document_while_a_transaction_holds_the_gate(tmp_path, qapp):
    ctl = _controller(_model(tmp_path))
    sid = ctl.model.get_active_session_id()
    ctl._load_gen_by_session = {sid: 7}
    ctl.model.block_manager.mark_page_stale(0)
    with ctl.model.write_gate.begin("vector_delete", sid):
        ctl._schedule_index_batch(0, sid, 7)
        assert ctl.model.block_manager.page_state(0) == "clean"


def test_the_jump_paint_reads_the_published_document_while_a_transaction_holds_the_gate(tmp_path, qapp):
    ctl = _controller(_model(tmp_path))
    sid = ctl.model.get_active_session_id()
    ctl.view.scale = 1.0
    ctl.view.continuous_pages = False
    ctl._queue_single_page_render = lambda *a, **k: False  # type: ignore[method-assign]
    ctl._fitz_colorspace_for_session = lambda _sid: fitz.csRGB  # type: ignore[method-assign]
    ctl._get_ui_state = lambda _sid: SimpleNamespace(current_page=0)  # type: ignore[method-assign]
    with ctl.model.write_gate.begin("vector_delete", sid):
        ctl.jump_to_result(2, fitz.Rect(0, 0, 10, 10))
    assert ctl.view.display_page.call_count == 1
    assert ctl.view.display_page.call_args.args[0] == 1


def test_the_live_thumbnail_takes_no_transaction_check():
    import inspect

    from controller.thumbnail_coordinator import ThumbnailCoordinator

    assert "live_allowed" not in inspect.signature(ThumbnailCoordinator.__init__).parameters


PRODUCTION = ("controller", "model", "view", "utils", "src", "main.py")
GONE = frozenset({"live_allowed", "_live_allowed", "_write_busy"})
# reader functions that must not consult the write gate (D17: they read one published revision instead)
READER_FUNCTIONS = {
    "controller/pdf_controller.py": (
        "PDFController.jump_to_result",
        "PDFController._schedule_index_batch",
        "PDFController._drain_stale_index_batch",
        "PDFController._render_live_thumbnail",
        "PDFController._thumbnail_process_source",
        "PDFController._render_document_source",
        "PDFController.capture_worker_snapshot",
        "PDFController.capture_worker_snapshot_bytes",
    ),
    "controller/thumbnail_coordinator.py": ("ThumbnailCoordinator.*",),
    "controller/search_coordinator.py": ("SearchCoordinator.search_text",),
}
GATE_NAMES = frozenset({"write_gate", "_transaction_holds_document", "_write_busy", "WriteGateBusy"})


def _production_files() -> list[Path]:
    files: list[Path] = []
    for root in PRODUCTION:
        path = REPO_ROOT / root
        files.extend([path] if path.is_file() else sorted(path.rglob("*.py")))
    return files


def _names(node: ast.AST) -> set[str]:
    out: set[str] = set()
    for sub in ast.walk(node):
        if isinstance(sub, ast.Name):
            out.add(sub.id)
        elif isinstance(sub, ast.Attribute):
            out.add(sub.attr)
        elif isinstance(sub, ast.arg):
            out.add(sub.arg)
        elif isinstance(sub, ast.keyword) and sub.arg:
            out.add(sub.arg)
        elif isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef)):
            out.add(sub.name)
    return out


def test_the_transaction_only_reader_guards_do_not_come_back():
    found = []
    for path in _production_files():
        tree = ast.parse(path.read_text(encoding="utf-8-sig"), filename=str(path))
        hits = _names(tree) & GONE
        if hits:
            found.append((str(path.relative_to(REPO_ROOT)), sorted(hits)))
    assert found == []


def test_reader_functions_do_not_consult_the_write_gate():
    checked, offenders = set(), []
    for rel, wanted in READER_FUNCTIONS.items():
        tree = ast.parse((REPO_ROOT / rel).read_text(encoding="utf-8-sig"))
        for cls in (n for n in tree.body if isinstance(n, ast.ClassDef)):
            for fn in (n for n in cls.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))):
                qual = f"{cls.name}.{fn.name}"
                if qual in wanted or f"{cls.name}.*" in wanted:
                    checked.add(qual if qual in wanted else f"{cls.name}.*")
                    if _names(fn) & GATE_NAMES:
                        offenders.append(qual)
    missing = {w for ws in READER_FUNCTIONS.values() for w in ws} - checked
    assert missing == set(), f"reader functions renamed or gone: {sorted(missing)}"
    assert offenders == []
