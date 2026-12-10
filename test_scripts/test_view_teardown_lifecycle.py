"""The application-wide interaction-epoch filter and harness views do not outlive their window (12-09 suite audit).

Measured 12-09 (WSL, a ``main.run`` launch / close loop): every launch left its ``PDFView`` alive, each kept its
application-level ``InteractionEpochFilter`` installed, and the filter calls per launch grew from 3.7 k to 318 k in
ten launches (wall 0.45 -> 1.12 s and climbing).  ``test_text_commit_finalize_policy.py`` went from 2 s to 50 s per
test along the file for the same reason.  Two fixes, both pinned here:

* product -- ``PDFView`` arms the filter from ``showEvent`` until an accepted close (a re-shown window arms it
  again; a vetoed close keeps it), so a hidden or never-shown view costs nothing per event;
* harness -- ``_App.close`` destroys its view (``qt_teardown.destroy_closed_view``), which never deletes a view
  whose worker thread still runs.
"""

from __future__ import annotations

import sys
import threading
from pathlib import Path

import pytest
from PySide6.QtCore import QCoreApplication, QEvent, QObject, QThread

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from test_scripts.qt_teardown import destroy_closed_view  # noqa: E402
from view.interaction_epoch import InteractionEpochFilter  # noqa: E402
from view.pdf_view import PDFView  # noqa: E402


@pytest.fixture
def filter_calls(monkeypatch) -> list[object]:
    """Every InteractionEpochFilter that QApplication::notify consulted, in order."""
    calls: list[object] = []
    original = InteractionEpochFilter.eventFilter

    def spy(self, obj, event):
        calls.append(self)
        return original(self, obj, event)

    monkeypatch.setattr(InteractionEpochFilter, "eventFilter", spy)
    return calls


def _seen_after_one_event(calls: list[object], view: PDFView) -> int:
    """How often ``view``'s filter saw one event sent through QApplication::notify (1 armed, 0 not)."""
    start = len(calls)
    QCoreApplication.sendEvent(QObject(), QEvent(QEvent.Type.User))
    return sum(1 for seen in calls[start:] if seen is view._interaction_epoch_filter)


def _pdf_views(qapp) -> list[PDFView]:
    return [widget for widget in qapp.topLevelWidgets() if isinstance(widget, PDFView)]


class _VetoingController:
    def handle_app_close(self, event) -> None:
        event.ignore()


def test_filter_is_armed_only_while_the_window_is_shown(qapp, filter_calls) -> None:
    view = PDFView()
    try:
        assert _seen_after_one_event(filter_calls, view) == 0, "a never-shown view must not filter the app"
        view.show()
        qapp.processEvents()
        assert _seen_after_one_event(filter_calls, view) == 1
        assert view.close(), "no controller: the close is accepted"
        assert _seen_after_one_event(filter_calls, view) == 0, "an accepted close disarms the filter"
        view.show()
        qapp.processEvents()
        assert _seen_after_one_event(filter_calls, view) == 1, "a re-shown window arms it again"
    finally:
        view.close()
        assert destroy_closed_view(view)


def test_a_vetoed_close_keeps_the_filter_armed(qapp, filter_calls) -> None:
    view = PDFView()
    try:
        view.show()
        qapp.processEvents()
        view.controller = _VetoingController()
        assert view.close() is False
        assert view.isVisible()
        assert _seen_after_one_event(filter_calls, view) == 1, "the window stays open, so does its filter"
    finally:
        view.controller = None
        view.close()
        assert destroy_closed_view(view)


def test_destroy_closed_view_disarms_a_view_it_cannot_delete(qapp, filter_calls) -> None:
    """A vetoed close leaves the filter armed; a view destroy_closed_view only hides must not keep filtering."""
    view = PDFView()
    release = threading.Event()

    class _Blocked(QThread):
        def run(self) -> None:
            release.wait(10)

    view.show()
    qapp.processEvents()
    view.controller = _VetoingController()
    assert view.close() is False
    assert _seen_after_one_event(filter_calls, view) == 1
    thread = _Blocked(view)
    thread.start()
    try:
        with pytest.warns(RuntimeWarning, match="_Blocked still running"):
            assert destroy_closed_view(view, thread_wait_ms=50) is False
        assert _seen_after_one_event(filter_calls, view) == 0, "a hidden leftover view must not filter the app"
    finally:
        release.set()
        assert thread.wait(10000)
        view.controller = None
    assert destroy_closed_view(view) is True


def test_destroy_closed_view_never_reports_a_live_view_gone(qapp, monkeypatch) -> None:
    """Only a view already destroyed reads as gone: a RuntimeError from the thread probe is not swallowed into True."""
    from test_scripts import qt_teardown

    view = PDFView()

    def broken_probe(view, wait_ms):
        raise RuntimeError("Internal C++ object (QThread) already deleted.")

    monkeypatch.setattr(qt_teardown, "_running_child_threads", broken_probe)
    with pytest.raises(RuntimeError):
        destroy_closed_view(view)
    assert any(widget is view for widget in _pdf_views(qapp)), "the view is alive and was not deleted"
    monkeypatch.undo()
    assert destroy_closed_view(view) is True


def test_app_harness_close_leaves_no_pdf_view_behind(qapp, monkeypatch, tmp_path) -> None:
    from test_scripts.test_text_commit_finalize_by_result import _App, _author

    baseline = len(_pdf_views(qapp))
    for round_ in range(2):
        app = _App(monkeypatch, _author(tmp_path / f"doc{round_}.pdf"))
        assert len(_pdf_views(qapp)) == baseline + 1
        app.close()
        assert len(_pdf_views(qapp)) == baseline, f"launch {round_}: the harness close left its PDFView alive"


def test_destroy_closed_view_never_deletes_a_view_under_a_running_thread(qapp) -> None:
    view = PDFView()
    release = threading.Event()

    class _Blocked(QThread):
        def run(self) -> None:
            release.wait(10)

    thread = _Blocked(view)
    thread.start()
    try:
        with pytest.warns(RuntimeWarning, match="_Blocked still running"):
            assert destroy_closed_view(view, thread_wait_ms=50) is False
        assert any(widget is view for widget in _pdf_views(qapp)), "hidden, not deleted (~QThread would abort)"
        assert not view.isVisible()
    finally:
        release.set()
        assert thread.wait(10000)
    assert destroy_closed_view(view) is True
    assert not any(widget is view for widget in _pdf_views(qapp))
