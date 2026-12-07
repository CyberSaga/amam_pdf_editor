"""B7 drafts step 4b: window registry transitions (close, transfer, promotion) are deferred WHOLE while a draft is
active (plans/b7-drafts.md Order 4b, plans/b7-class-design-xhigh.md section 3 "Secondary release and primary
promotion").

A draft is held through the real ``model.write_gate`` lease (what a vector delete holds between T0 and its swap).
Registry membership (``startup["view"/"model"/"controller"/"secondary_windows"]``) must not move while a draft holds
a participating window, and must complete exactly once after it ends.  Waits use sleep + processEvents (D20).
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

import fitz
import pytest
from PySide6.QtCore import QPoint
from PySide6.QtGui import QCloseEvent
from PySide6.QtWidgets import QApplication

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import main as main_module  # noqa: E402
from controller.session_transfer import SessionTransferPayload  # noqa: E402


def _pump(ms: int) -> None:
    app = QApplication.instance()
    assert app is not None
    end = time.monotonic() + ms / 1000
    while time.monotonic() < end:
        app.processEvents()
        time.sleep(0.01)


def _make_pdf(path: Path, text: str) -> Path:
    with fitz.open() as doc:
        for number in range(2):
            doc.new_page(width=300, height=400).insert_text((36, 72), f"{text} {number}", fontsize=14)
        doc.save(path)
    return path


def _reopen_admission() -> None:
    from controller.worker_registry import get_registry
    from view import ext_b_subset_worker

    get_registry().open_admission()
    ext_b_subset_worker.allow_new_ext_b_threads()


class _Counts:
    """Counts the release side effects of one window context (retire + model close)."""

    def __init__(self, ctx: dict) -> None:
        self.retire = 0
        self.close = 0
        controller, model = ctx["controller"], ctx["model"]
        real_retire, real_close = controller.retire_background, model.close

        def retire() -> None:
            self.retire += 1
            real_retire()

        def close() -> None:
            self.close += 1
            real_close()

        controller.retire_background = retire
        model.close = close


@pytest.fixture
def windows(qapp, tmp_path, monkeypatch):
    """``make(n)``: a primary with one document plus ``n`` detached secondaries (one document each)."""
    monkeypatch.setattr("controller.pdf_controller.show_error", lambda *a, **k: None)
    monkeypatch.setenv("PDF_EDITOR_RENDER_WORKER", "thread")
    state: dict = {"startup": None, "leases": []}

    def make(n_secondaries: int) -> dict:
        paths = [_make_pdf(tmp_path / f"{n}.pdf", n.upper()) for n in "abcd"[: n_secondaries + 1]]
        startup = main_module.run(argv=[str(p) for p in paths], start_event_loop=False)
        state["startup"] = startup
        _pump(500)
        sids = list(startup["model"].session_ids)
        assert len(sids) == n_secondaries + 1
        rect = startup["view"].frameGeometry()
        for offset, sid in zip((400, 900, 1400), sids[1:]):
            startup["controller"].detach_document_session(sid, QPoint(rect.right() + offset, rect.top() + 50))
            _pump(400)
        assert len(startup["secondary_windows"]) == n_secondaries
        state["views"] = [startup["view"], *(ctx["view"] for ctx in startup["secondary_windows"])]
        return startup

    def hold(ctx_or_startup: dict):
        model = ctx_or_startup["model"]
        lease = model.write_gate.begin("vector_delete", model.get_active_session_id())
        state["leases"].append(lease)
        return lease

    try:
        yield make, hold
    finally:
        for lease in state["leases"]:
            lease.release()
        startup = state["startup"]
        if startup is not None:
            _pump(300)
            for ctx in list(startup["secondary_windows"]):
                ctx["view"].close()
            startup["view"].close()
            _pump(200)
        for view in state.get("views", ()):
            view.close()  # a window a test left outside the registry (or a no-op retry kept open)
            view.hide()
        _pump(100)
        qapp.setStyleSheet("")
        _reopen_admission()


def _released(ctx: dict) -> bool:
    return bool(getattr(ctx["controller"], "_window_context_released", False))


# ---- 1: secondary close/release ---------------------------------------------------------------------------------


def test_secondary_release_is_deferred_whole_while_its_draft_is_active(windows):
    make, hold = windows
    startup = make(1)
    ctx = startup["secondary_windows"][0]
    counts = _Counts(ctx)
    lease = hold(ctx)

    ctx["view"].closed.emit()
    _pump(400)
    assert ctx in startup["secondary_windows"], "the registry dropped a window whose draft is still active"
    assert not _released(ctx)
    assert (counts.retire, counts.close) == (0, 0)
    assert ctx["model"].session_ids, "the model was closed under the draft"

    lease.release()
    _pump(500)
    assert ctx not in startup["secondary_windows"]
    assert _released(ctx)
    assert (counts.retire, counts.close) == (1, 1)


def test_repeated_close_signals_during_a_draft_release_the_context_exactly_once(windows):
    make, hold = windows
    startup = make(1)
    ctx = startup["secondary_windows"][0]
    counts = _Counts(ctx)
    lease = hold(ctx)

    for _ in range(3):
        ctx["view"].closed.emit()
        _pump(150)
    assert startup["secondary_windows"] == [ctx]

    lease.release()
    _pump(500)
    assert startup["secondary_windows"] == []
    assert (counts.retire, counts.close) == (1, 1)
    ctx["view"].closed.emit()  # a late duplicate after completion does nothing
    _pump(300)
    assert startup["secondary_windows"] == []
    assert (counts.retire, counts.close) == (1, 1)


# ---- 2: primary-to-secondary promotion --------------------------------------------------------------------------


def test_promotion_waits_for_the_closing_primarys_draft(windows):
    make, hold = windows
    startup = make(1)
    primary = {"view": startup["view"], "model": startup["model"], "controller": startup["controller"]}
    ctx = startup["secondary_windows"][0]
    counts = _Counts(primary)
    lease = hold(primary)

    primary["view"].hide()  # gone from the screen; its close is refused by the controller while the draft runs
    QApplication.sendEvent(primary["view"], QCloseEvent())
    _pump(400)
    assert startup["view"] is primary["view"]
    assert startup["model"] is primary["model"]
    assert startup["controller"] is primary["controller"]
    assert startup["secondary_windows"] == [ctx]
    assert not _released(primary)
    assert (counts.retire, counts.close) == (0, 0)

    lease.release()
    _pump(500)
    assert startup["view"] is ctx["view"]
    assert startup["model"] is ctx["model"]
    assert startup["controller"] is ctx["controller"]
    assert startup["secondary_windows"] == []
    assert _released(primary)
    assert (counts.retire, counts.close) == (1, 1)
    assert not _released(ctx)


def test_promotion_waits_for_the_candidate_secondarys_draft(windows):
    make, hold = windows
    startup = make(1)
    primary_view, primary_model = startup["view"], startup["model"]
    ctx = startup["secondary_windows"][0]
    lease = hold(ctx)

    primary_view.close()  # accepted: the primary holds nothing
    _pump(400)
    assert not primary_view.isVisible()
    assert startup["view"] is primary_view
    assert startup["model"] is primary_model
    assert startup["secondary_windows"] == [ctx]

    lease.release()
    _pump(500)
    assert startup["view"] is ctx["view"]
    assert startup["controller"] is ctx["controller"]
    assert startup["secondary_windows"] == []
    assert not _released(ctx)


def test_a_candidate_closed_during_its_draft_is_never_promoted(windows):
    """Requirement 5: the primary closes while secondaries[0] holds a draft, and secondaries[0] closes during the
    draft too.  Afterwards the next secondary is the primary, and nothing promoted is torn down a tick later."""
    make, hold = windows
    startup = make(2)
    primary_view = startup["view"]
    b_ctx, c_ctx = startup["secondary_windows"]
    b_counts, c_counts = _Counts(b_ctx), _Counts(c_ctx)
    lease = hold(b_ctx)

    primary_view.close()
    _pump(200)
    b_ctx["view"].hide()
    b_ctx["view"].closed.emit()  # B's close arrives during its own draft
    _pump(400)
    assert startup["view"] is primary_view
    assert startup["secondary_windows"] == [b_ctx, c_ctx]

    lease.release()
    _pump(600)
    assert startup["view"] is c_ctx["view"]
    assert startup["model"] is c_ctx["model"]
    assert startup["controller"] is c_ctx["controller"]
    assert startup["secondary_windows"] == []
    assert (b_counts.retire, b_counts.close) == (1, 1)
    _pump(400)  # no later tick tears the promoted window down
    assert startup["view"] is c_ctx["view"]
    assert not _released(c_ctx)
    assert (c_counts.retire, c_counts.close) == (0, 0)


def test_the_only_candidate_closed_during_its_draft_leaves_a_consistent_registry(windows):
    make, hold = windows
    startup = make(1)
    primary_view, primary_model, primary_controller = startup["view"], startup["model"], startup["controller"]
    b_ctx = startup["secondary_windows"][0]
    lease = hold(b_ctx)

    primary_view.close()
    _pump(200)
    b_ctx["view"].hide()
    b_ctx["view"].closed.emit()
    _pump(300)
    lease.release()
    _pump(600)
    assert startup["view"] is primary_view
    assert startup["model"] is primary_model
    assert startup["controller"] is primary_controller
    assert startup["secondary_windows"] == []
    assert _released(b_ctx)


def test_a_forwarded_open_during_a_deferred_promotion_reaches_the_promoted_window(windows, tmp_path):
    """Review 4b finding 1: while the promotion waits for the candidate's draft, the retired primary is still
    startup["controller"]; a second launch's file must not open into that hidden window."""
    make, hold = windows
    startup = make(1)
    primary_view, primary_model = startup["view"], startup["model"]
    ctx = startup["secondary_windows"][0]
    lease = hold(ctx)
    primary_view.close()
    _pump(300)
    assert startup["view"] is primary_view  # promotion deferred

    extra = _make_pdf(tmp_path / "forwarded.pdf", "FWD")
    startup["handle_forwarded_paths"]([str(extra)])
    _pump(300)
    hidden_names = {primary_model.get_session_meta(s)["display_name"] for s in primary_model.session_ids}
    assert "forwarded.pdf" not in hidden_names, "the forwarded file opened in the hidden, retired primary"

    lease.release()
    _pump(800)
    assert startup["view"] is ctx["view"]
    names = {ctx["model"].get_session_meta(s)["display_name"] for s in ctx["model"].session_ids}
    assert "forwarded.pdf" in names
    assert ctx["view"].isVisible()


# ---- 5b: a failing transition retries a bounded number of times, with a log --------------------------------


def test_a_transition_that_keeps_raising_stops_retrying_and_logs(windows, monkeypatch, caplog):
    """Review 4b nit 1: a step that raises every time must not re-arm the drain every 100 ms forever, silently."""
    make, hold = windows
    startup = make(1)
    ctx = startup["secondary_windows"][0]
    lease = hold(ctx)
    ctx["view"].closed.emit()
    _pump(200)
    assert ctx in startup["secondary_windows"]

    monkeypatch.setattr(main_module, "REGISTRY_MAX_FAILURES", 3)
    model = ctx["model"]
    real_close = model.close
    attempts = {"n": 0}

    def failing_close() -> None:
        attempts["n"] += 1
        raise RuntimeError("injected close failure")

    model.close = failing_close
    try:
        with caplog.at_level("ERROR", logger=main_module.__name__):
            lease.release()
            _pump(1500)  # 15 retry intervals: far more than the cap
        assert attempts["n"] == 3, f"the drain retried {attempts['n']} times past a cap of 3"
        assert any("injected close failure" in (r.exc_text or "") or r.exc_info for r in caplog.records)
        assert any("giving up" in r.getMessage() for r in caplog.records)
        assert ctx in startup["secondary_windows"], "a release given up must not drop the window from the registry"
        assert not _released(ctx)
    finally:
        model.close = real_close


def test_one_failing_release_does_not_block_another_windows_release(windows, monkeypatch):
    """Carbon review 12-07 #1: a release that keeps raising must not strand a second window's deferred release."""
    make, hold = windows
    startup = make(2)
    a_ctx, b_ctx = startup["secondary_windows"]
    monkeypatch.setattr(main_module, "REGISTRY_MAX_FAILURES", 5)
    a_lease, b_lease = hold(a_ctx), hold(b_ctx)
    a_ctx["view"].closed.emit()
    b_ctx["view"].closed.emit()
    _pump(200)
    real_close = a_ctx["model"].close

    def failing_close() -> None:
        raise RuntimeError("injected close failure")

    a_ctx["model"].close = failing_close
    try:
        a_lease.release()
        _pump(250)  # A fails a few times, under the cap
        b_lease.release()
        _pump(600)
        assert b_ctx not in startup["secondary_windows"], "B's release was stranded behind A's failing one"
        assert _released(b_ctx)
        assert a_ctx in startup["secondary_windows"]
    finally:
        a_ctx["model"].close = real_close


def test_a_draft_held_past_the_failure_cap_still_releases(windows, monkeypatch):
    """The cap counts raised steps only: a draft that waits longer than cap x retry interval is not a failure."""
    make, hold = windows
    startup = make(1)
    ctx = startup["secondary_windows"][0]
    monkeypatch.setattr(main_module, "REGISTRY_MAX_FAILURES", 3)
    lease = hold(ctx)
    ctx["view"].closed.emit()
    _pump(1000)  # about 10 deferred retries
    assert ctx in startup["secondary_windows"]
    lease.release()
    _pump(500)
    assert ctx not in startup["secondary_windows"]
    assert _released(ctx)


# ---- 6: shutdown cancels pending retries ------------------------------------------------------------------------


def test_a_pending_retry_is_a_noop_once_the_application_is_closing_down(windows, monkeypatch):
    from PySide6.QtCore import QCoreApplication

    make, hold = windows
    startup = make(1)
    ctx = startup["secondary_windows"][0]
    counts = _Counts(ctx)
    lease = hold(ctx)
    ctx["view"].closed.emit()
    _pump(200)
    assert ctx in startup["secondary_windows"]

    monkeypatch.setattr(QCoreApplication, "closingDown", staticmethod(lambda: True))
    lease.release()
    _pump(500)
    assert ctx in startup["secondary_windows"], "a retry ran while the application was closing down"
    assert (counts.retire, counts.close) == (0, 0)


def test_a_pending_retry_is_a_noop_after_the_shutdown_gate_was_requested(windows, monkeypatch):
    make, hold = windows
    startup = make(1)
    ctx = startup["secondary_windows"][0]
    counts = _Counts(ctx)
    lease = hold(ctx)
    ctx["view"].closed.emit()
    _pump(200)
    assert ctx in startup["secondary_windows"]

    monkeypatch.setattr(QApplication.instance(), "quit", lambda: None)
    startup["quit_gate"].request()  # the run's teardown begins
    lease.release()
    _pump(500)
    assert ctx in startup["secondary_windows"], "a retry ran after teardown began"
    assert (counts.retire, counts.close) == (0, 0)


# ---- 3 / 7: transfer and handoff ---------------------------------------------------------------------------------


def _payload(model) -> SessionTransferPayload:
    sid = model.get_active_session_id()
    return SessionTransferPayload.from_model(model, sid, current_page=0, scale=1.0, color_profile="srgb")


def test_hand_off_refuses_before_opening_a_window_while_the_source_holds_a_draft(windows):
    make, hold = windows
    startup = make(1)
    hold(startup)
    callback = startup["controller"]._session_handoff_callback
    rect = startup["view"].frameGeometry()
    far = QPoint(rect.right() + 2000, rect.top() + 50)  # over no editor window: the create_detached_window path

    assert callback(_payload(startup["model"]), far) is False
    _pump(300)
    assert len(startup["secondary_windows"]) == 1, "a detached window was created during the source's draft"


def test_hand_off_from_a_secondary_with_a_draft_opens_no_window(windows):
    make, hold = windows
    startup = make(1)
    ctx = startup["secondary_windows"][0]
    hold(ctx)
    callback = ctx["controller"]._session_handoff_callback
    rect = ctx["view"].frameGeometry()

    assert callback(_payload(ctx["model"]), QPoint(rect.right() + 2000, rect.top() + 50)) is False
    _pump(300)
    assert startup["secondary_windows"] == [ctx]


def _drop_point_over(view) -> QPoint:
    view.raise_()
    view.activateWindow()
    _pump(300)
    bar = view.document_tab_bar
    drop = bar.mapToGlobal(QPoint(bar.width() // 2, bar.height() // 2))
    widget = QApplication.widgetAt(drop)
    if widget is None or widget.window() is not view:
        pytest.skip("the drop point is not over the target window on this desktop")
    return drop


def test_hand_off_onto_a_target_holding_a_draft_moves_nothing(windows):
    make, hold = windows
    startup = make(1)
    ctx = startup["secondary_windows"][0]
    primary_sids = list(startup["model"].session_ids)
    target_sids = list(ctx["model"].session_ids)
    hold(ctx)
    ctx["view"].resize(900, 600)
    ctx["view"].move(80, 80)
    drop = _drop_point_over(ctx["view"])

    assert startup["controller"]._session_handoff_callback(_payload(startup["model"]), drop) is False
    _pump(300)
    assert list(ctx["model"].session_ids) == target_sids
    assert list(startup["model"].session_ids) == primary_sids
    assert startup["secondary_windows"] == [ctx]


def test_an_emptied_secondary_waits_for_its_draft_before_auto_closing(windows):
    make, hold = windows
    startup = make(1)
    ctx = startup["secondary_windows"][0]
    counts = _Counts(ctx)
    startup["view"].resize(1000, 700)
    startup["view"].move(40, 40)
    _pump(200)
    drop = _drop_point_over(startup["view"])

    sid = ctx["model"].get_active_session_id()
    ctx["controller"].detach_document_session(sid, drop)  # drag back: the tab moves, the 0 ms auto-close is queued
    assert len(startup["model"].session_ids) == 2
    assert not ctx["model"].session_ids
    lease = hold(ctx)  # a draft begins on the emptied window before the auto-close runs
    _pump(400)
    assert ctx["view"].isVisible(), "the window closed under an active draft"
    assert ctx in startup["secondary_windows"]
    assert (counts.retire, counts.close) == (0, 0)

    lease.release()
    _pump(600)
    assert not ctx["view"].isVisible()
    assert startup["secondary_windows"] == []
    assert (counts.retire, counts.close) == (1, 1)


def test_idle_drag_back_still_auto_closes_the_emptied_secondary(windows):
    make, _hold = windows
    startup = make(1)
    ctx = startup["secondary_windows"][0]
    startup["view"].resize(1000, 700)
    startup["view"].move(40, 40)
    _pump(200)
    drop = _drop_point_over(startup["view"])

    ctx["controller"].detach_document_session(ctx["model"].get_active_session_id(), drop)
    _pump(500)
    assert len(startup["model"].session_ids) == 2
    assert not ctx["view"].isVisible()
    assert startup["secondary_windows"] == []
