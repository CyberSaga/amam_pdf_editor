"""Merge a detached tab back while its own window covers the target (docs/to_Update.md line 21).

The press that starts a drag brings the source window to the front, so with overlapping windows the
topmost window at the release point is the source itself, not the window whose tab bar the user
aims at.  These tests send Qt mouse events to the source's tab bar, so the whole
press / move / release path runs.
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

import fitz
import pytest
from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
from PySide6.QtGui import QMouseEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QWidget

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import main as main_module  # noqa: E402
from test_scripts.qt_teardown import dispose_pdf_view  # noqa: E402


def _pump(ms: int = 200) -> None:
    end = time.monotonic() + ms / 1000
    while time.monotonic() < end:
        QApplication.processEvents()
        time.sleep(0.01)


def _make_pdf(path: Path, text: str) -> Path:
    with fitz.open() as doc:
        doc.new_page(width=300, height=400).insert_text((36, 72), text, fontsize=14)
        doc.save(path)
    return path


@pytest.fixture
def pair(qapp, tmp_path, monkeypatch):
    """``(startup, secondary)``: a.pdf in the primary, b.pdf detached, the secondary covering the
    primary's tab bar while its own tab bar is lower down."""
    monkeypatch.setattr("controller.pdf_controller.show_error", lambda *a, **k: None)
    monkeypatch.setenv("PDF_EDITOR_RENDER_WORKER", "thread")
    paths = [_make_pdf(tmp_path / f"{name}.pdf", name.upper()) for name in "ab"]
    startup = main_module.run(argv=[str(p) for p in paths], start_event_loop=False)
    primary = startup["view"]
    contexts = [{key: startup[key] for key in ("view", "controller", "model")}]
    try:
        _pump(500)
        rect = primary.frameGeometry()
        startup["controller"].detach_document_session(
            startup["model"].get_active_session_id(), QPoint(rect.right() + 400, rect.top())
        )
        _pump(400)
        secondary = startup["secondary_windows"][0]
        contexts.append(secondary)
        primary.resize(700, 500)
        secondary["view"].resize(700, 500)
        primary.move(40, 200)
        _pump(100)
        _cover(primary, secondary["view"])
        yield startup, secondary
    finally:
        contexts.extend(ctx for ctx in startup["secondary_windows"] if ctx not in contexts)
        for ctx in reversed(contexts):  # models close first: no unsaved-changes prompt
            dispose_pdf_view(ctx["view"], ctx["controller"], ctx["model"])
        qapp.setStyleSheet("")


def _bar_center(view) -> QPoint:
    bar = view.document_tab_bar
    return bar.mapToGlobal(bar.rect().center())


def _cover(target, source) -> None:
    """Put ``source`` in front so that its page area lies over ``target``'s tab bar."""
    offset = _bar_center(source) - source.pos()
    source.move(_bar_center(target) - offset - QPoint(0, 80))
    source.raise_()
    source.activateWindow()
    _pump(200)


def _drag(view, global_pos: QPoint, *, release: bool = True) -> None:
    bar = view.document_tab_bar
    start = bar.tabRect(bar.currentIndex()).center()
    end = bar.mapFromGlobal(global_pos)
    QTest.mousePress(bar, Qt.MouseButton.LeftButton, pos=start)
    _send_move(bar, (start + end) / 2)
    _send_move(bar, end)
    if release:
        QTest.mouseRelease(bar, Qt.MouseButton.LeftButton, pos=end)


def _send_move(bar, pos: QPoint) -> None:
    """QTest.mouseMove carries no pressed button for widgets; a drag needs one."""
    left = Qt.MouseButton.LeftButton
    QApplication.sendEvent(
        bar,
        QMouseEvent(
            QEvent.Type.MouseMove,
            QPointF(pos),
            QPointF(bar.mapToGlobal(pos)),
            Qt.MouseButton.NoButton,
            left,
            Qt.KeyboardModifier.NoModifier,
        ),
    )


def _names(model) -> set[str]:
    return {model.get_session_meta(sid)["display_name"] for sid in model.session_ids}


def test_drop_on_a_tab_bar_covered_by_the_source_window_merges(pair):
    startup, secondary = pair
    drop = _bar_center(startup["view"])
    assert QApplication.widgetAt(drop).window() is secondary["view"], "the setup must cover the target"
    model = secondary["model"]
    model.doc[0].insert_text((36, 120), "DIRTY")
    model.edit_count += 1

    _drag(secondary["view"], drop)
    _pump(500)

    target = startup["model"]
    assert _names(target) == {"a.pdf", "b.pdf"}
    assert target.session_has_unsaved_changes(target.get_active_session_id()) is True
    assert "DIRTY" in target.doc[0].get_text()
    assert startup["secondary_windows"] == []
    assert not secondary["view"].isVisible()


def _hint(view):
    hint = view._tab_drop_hint
    return hint if hint is not None and hint.isVisible() else None


def test_the_drag_marks_the_covered_target_and_the_mark_goes_away(pair):
    startup, secondary = pair
    source, target = secondary["view"], startup["view"]
    drop = _bar_center(target)

    _drag(source, drop, release=False)
    hint = _hint(source)
    assert hint is not None
    assert hint.geometry() == target.document_tab_drop_zone()
    assert "a.pdf" in hint.text()
    bar = source.document_tab_bar
    _send_move(bar, bar.mapFromGlobal(drop + QPoint(3, 0)))  # the visible mark does not hide the target
    assert _hint(source) is hint

    _send_move(bar, bar.mapFromGlobal(drop + QPoint(0, 150)))  # the source's page, off the target's bar
    assert _hint(source) is None
    _send_move(bar, bar.mapFromGlobal(drop))
    assert _hint(source) is hint
    _send_move(bar, bar.rect().center())  # back over the source's own bar: nothing would move
    assert _hint(source) is None
    _send_move(bar, bar.mapFromGlobal(drop))
    QApplication.sendEvent(bar, QEvent(QEvent.Type.WindowDeactivate))  # the release may never come
    assert _hint(source) is None
    QTest.mouseRelease(bar, Qt.MouseButton.LeftButton, pos=bar.rect().center())
    assert len(startup["secondary_windows"]) == 1


def test_an_empty_covered_primary_takes_its_only_tab_back(pair):
    startup, secondary = pair
    startup["view"].sig_tab_close_requested.emit(0)
    _pump(200)
    target = startup["view"]
    assert not startup["model"].session_ids and not target.document_tab_bar.isVisible()
    drop = target.document_tab_drop_zone().center()
    assert QApplication.widgetAt(drop).window() is secondary["view"]

    _drag(secondary["view"], drop)
    _pump(500)
    assert _names(startup["model"]) == {"b.pdf"}
    assert startup["secondary_windows"] == []


def test_a_drop_on_the_source_page_opens_one_window_and_leaves_no_empty_one(pair):
    startup, secondary = pair
    drop = _bar_center(startup["view"]) + QPoint(0, 150)
    assert QApplication.widgetAt(drop).window() is secondary["view"]

    _drag(secondary["view"], drop)
    _pump(500)
    assert _names(startup["model"]) == {"a.pdf"}
    assert len(startup["secondary_windows"]) == 1
    assert startup["secondary_windows"][0] is not secondary
    assert _names(startup["secondary_windows"][0]["model"]) == {"b.pdf"}
    assert not secondary["view"].isVisible()


def test_a_minimized_window_takes_no_drop(pair):
    startup, secondary = pair
    drop = _bar_center(startup["view"])
    startup["view"].showMinimized()
    _pump(100)
    _drag(secondary["view"], drop, release=False)
    assert _hint(secondary["view"]) is None
    bar = secondary["view"].document_tab_bar
    QTest.mouseRelease(bar, Qt.MouseButton.LeftButton, pos=bar.mapFromGlobal(drop))
    _pump(500)
    assert _names(startup["model"]) == {"a.pdf"}


@pytest.mark.parametrize("holder", ["source", "target"])
def test_an_unfinished_edit_refuses_the_covered_drop_and_loses_nothing(pair, holder):
    startup, secondary = pair
    model = (secondary if holder == "source" else startup)["model"]
    lease = model.write_gate.begin("vector_delete", model.get_active_session_id())
    drop = _bar_center(startup["view"])
    try:
        _drag(secondary["view"], drop, release=False)
        assert _hint(secondary["view"]) is None
        bar = secondary["view"].document_tab_bar
        QTest.mouseRelease(bar, Qt.MouseButton.LeftButton, pos=bar.mapFromGlobal(drop))
        _pump(300)
        assert _names(startup["model"]) == {"a.pdf"}
        assert _names(secondary["model"]) == {"b.pdf"}
        assert startup["secondary_windows"] == [secondary]
        assert secondary["view"].isVisible()
    finally:
        lease.release()


def test_sliding_along_the_mark_to_a_place_covered_by_another_window_drops_the_mark(pair):
    startup, secondary = pair
    source, target = secondary["view"], startup["view"]
    zone = target.document_tab_drop_zone()
    source.move(target.x(), target.y() + 300)  # the target's bar is visible
    foreign = QWidget()  # not an editor window: stands for whatever covers the bar's right part
    foreign.setGeometry(zone.center().x() + 50, zone.top() - 20, 200, 80)
    foreign.show()
    foreign.raise_()
    _pump(100)
    visible, covered = zone.center(), zone.center() + QPoint(100, 0)
    try:
        assert QApplication.topLevelAt(covered) is foreign
        _drag(source, visible, release=False)
        assert _hint(source) is not None
        bar = source.document_tab_bar
        _send_move(bar, bar.mapFromGlobal(covered))
        assert _hint(source) is None, "the mark promises a merge the drop would not do"
    finally:
        foreign.close()
        foreign.deleteLater()


def test_the_mark_stays_on_the_front_window_of_two_with_coinciding_bars(pair, tmp_path):
    startup, secondary = pair
    primary, source = startup["view"], secondary["view"]
    startup["controller"].open_pdf(str(_make_pdf(tmp_path / "c.pdf", "C")))
    _pump(200)
    startup["controller"].detach_document_session(startup["model"].get_active_session_id(), QPoint(2500, 50))
    _pump(300)
    front = startup["secondary_windows"][1]
    front["view"].setGeometry(primary.geometry())
    source.move(primary.x(), primary.y() + 300)
    front["view"].raise_()
    _pump(200)
    drop = _bar_center(front["view"])
    assert primary.document_tab_drop_zone().contains(drop)
    assert QApplication.topLevelAt(drop) is front["view"]

    _drag(source, drop, release=False)
    bar = source.document_tab_bar
    _send_move(bar, bar.mapFromGlobal(drop + QPoint(2, 0)))
    assert "c.pdf" in _hint(source).text()
    QTest.mouseRelease(bar, Qt.MouseButton.LeftButton, pos=bar.mapFromGlobal(drop))
    _pump(500)
    assert _names(front["model"]) == {"b.pdf", "c.pdf"}
    assert _names(startup["model"]) == {"a.pdf"}


@pytest.mark.parametrize("merge", [True, False], ids=["into_the_secondary", "into_a_new_window"])
def test_a_primary_emptied_by_a_drag_closes_and_a_secondary_takes_over(pair, tmp_path, merge):
    startup, secondary = pair
    old_view, old_controller = startup["view"], startup["controller"]
    # The offscreen platform ignores raise_(): the secondary, created later, is always in front.
    drop = _bar_center(secondary["view"]) if merge else old_view.frameGeometry().topRight() + QPoint(300, 0)
    _drag(old_view, drop)
    _pump(700)

    assert not old_view.isVisible()
    assert old_controller._window_context_released is True
    assert startup["view"] is secondary["view"] and startup["view"].isVisible()
    assert startup["controller"] is secondary["controller"]
    assert _names(startup["model"]) == ({"a.pdf", "b.pdf"} if merge else {"b.pdf"})
    assert [_names(ctx["model"]) for ctx in startup["secondary_windows"]] == ([] if merge else [{"a.pdf"}])

    startup["handle_forwarded_paths"]([str(_make_pdf(tmp_path / "c.pdf", "C"))])  # opened from Explorer
    _pump(300)
    assert "c.pdf" in _names(secondary["model"])


def test_an_emptied_primary_waits_for_its_unfinished_edit_before_closing(pair):
    startup, secondary = pair
    old_view, model = startup["view"], startup["model"]
    _drag(old_view, _bar_center(secondary["view"]))
    assert not model.session_ids
    lease = model.write_gate.begin("vector_delete", None)
    try:
        _pump(400)
        assert old_view.isVisible() and startup["view"] is old_view
    finally:
        lease.release()
    _pump(700)
    assert not old_view.isVisible() and startup["view"] is secondary["view"]


def test_closing_the_last_tab_without_a_drag_keeps_the_primary(pair):
    startup, _secondary = pair
    startup["view"].sig_tab_close_requested.emit(0)
    _pump(500)
    assert not startup["model"].session_ids
    assert startup["view"].isVisible()
