"""A save, and an edit of a few pages, re-render only the thumbnails they can have changed (U3).

Every save bumps the render revision, and the thumbnail progress is only valid for the
revision it was recorded at, so the resume after the next visible render restarted at
row 0: an idle 50-page CAD file spent 11-12 s after each 0.2 s save re-rendering all of
its thumbnails.  A partial invalidation (rotate one page) lost its row window the same
way.  These tests pin which rows are requested, not how long it takes.
"""
from __future__ import annotations

from unittest.mock import MagicMock

import fitz
import pytest
from PySide6.QtGui import QImage

import main as main_module
import utils.preferences as preferences
from controller.pdf_controller import PDFController
from test_scripts.qt_teardown import dispose_pdf_view
from test_scripts.test_thumbnails_survive_same_session_render import (
    PAGES,
    _make_pdf,
    _MemoryStore,
    _pump,
    _pump_until,
    _thumbnails_complete,
)

SID = "sid-1"
ROWS = 10


# --- the row window, without a view --------------------------------------------


def _controller(rows: int = ROWS) -> PDFController:
    controller = PDFController.__new__(PDFController)
    controller.model = MagicMock()
    controller.model.doc = MagicMock()
    controller.model.doc.__len__ = lambda _self=None: rows
    controller.model.get_active_session_id.return_value = SID
    controller.model.get_print_watermarks.return_value = []
    controller.model.save_maintenance_pages.return_value = set()
    controller.view = MagicMock()
    controller.view.thumbnail_list.count.return_value = rows
    controller.view.continuous_pages = True
    controller._thumbnail_coordinator = MagicMock()
    controller._thumbnail_resume_pending_by_session = set()
    controller._thumb_gen_by_session = {SID: 5}
    controller._render_gen_by_session = {SID: 7}
    controller._render_revision_by_session = {SID: 3}
    controller._color_profile_for_session = MagicMock(return_value="srgb")
    controller._refresh_annotations_if_renumbered = MagicMock()
    controller._schedule_visible_render = MagicMock()

    def bump(sid=None):
        controller._render_revision_by_session[SID] += 1

    controller._bump_render_revision = bump
    return controller


def _consume(controller: PDFController, rows) -> None:
    for row in rows:
        image = QImage(4, 4, QImage.Format_RGB888)
        image.fill(0)
        controller._consume_thumbnail_images(row, [image])


def _resume(controller: PDFController) -> list[tuple[int, int]]:
    """Pause and resume like one visible render batch; the row ranges requested by it."""
    controller._thumbnail_coordinator.request.reset_mock()
    controller._pause_thumbnails_for_visible_render(SID)
    controller._resume_thumbnails_after_visible_render(SID, 7)
    return [call.args[2:4] for call in controller._thumbnail_coordinator.request.call_args_list]


def test_a_save_keeps_a_finished_pass(qapp) -> None:
    controller = _controller()
    _consume(controller, range(ROWS))

    assert controller._save_with_signature_consent(lambda **_kw: None)

    assert _resume(controller) == []


def test_a_save_continues_an_unfinished_pass_where_it_stopped(qapp) -> None:
    controller = _controller()
    _consume(controller, range(4))

    controller._save_with_signature_consent(lambda **_kw: None)

    assert _resume(controller) == [(4, ROWS)]


def test_a_save_renders_the_pages_its_maintenance_rewrites(qapp) -> None:
    controller = _controller()
    controller.model.save_maintenance_pages.return_value = {2, 4}
    _consume(controller, range(ROWS))

    controller._save_with_signature_consent(lambda **_kw: None)

    assert _resume(controller) == [(2, 5)]


def test_a_failed_save_renders_every_row_again(qapp) -> None:
    controller = _controller()
    _consume(controller, range(ROWS))

    def save(**_kw):
        raise RuntimeError("disk full")

    with pytest.raises(RuntimeError):
        controller._save_with_signature_consent(save)

    assert _resume(controller) == [(0, ROWS)]


@pytest.mark.parametrize("change", ["watermark", "page_count", "background_session", "unknown_maintenance"])
def test_a_save_that_cannot_be_proved_neutral_renders_every_row_again(qapp, change) -> None:
    controller = _controller()
    _consume(controller, range(ROWS))
    if change == "watermark":
        controller.model.get_print_watermarks.return_value = [{"text": "DRAFT"}]
    if change == "unknown_maintenance":
        controller.model.save_maintenance_pages.side_effect = RuntimeError("unreadable")

    def save(**_kw):
        if change == "page_count":
            controller.model.doc.__len__ = lambda _self=None: ROWS + 1
        if change == "background_session":
            controller.model.get_active_session_id.return_value = "sid-2"

    controller._save_with_signature_consent(save, SID)
    controller.model.get_active_session_id.return_value = SID

    assert _resume(controller) == [(0, ROWS + (change == "page_count"))]


def test_an_edit_before_the_save_is_not_forgotten_by_it(qapp) -> None:
    """The edit made every row stale and no row has been rendered since: the save must not vouch for them."""
    controller = _controller()
    _consume(controller, range(ROWS))
    controller._bump_render_revision(SID)

    controller._save_with_signature_consent(lambda **_kw: None)

    assert _resume(controller) == [(0, ROWS)]


def _invalidate(controller: PDFController, affected: list[int]) -> None:
    controller._bump_render_revision(SID)
    controller._invalidate_thumbnails(affected)
    controller._render_gen_by_session[SID] = 7


def test_a_partial_invalidation_keeps_its_window_across_a_pause(qapp) -> None:
    controller = _controller()
    _consume(controller, range(ROWS))

    _invalidate(controller, [6])

    assert _resume(controller) == [(4, 6)]
    _consume(controller, range(4, 6))
    assert _resume(controller) == []


def test_a_partial_invalidation_also_keeps_the_rows_still_owed(qapp) -> None:
    controller = _controller()
    _consume(controller, range(7))

    _invalidate(controller, [3])

    assert _resume(controller) == [(1, ROWS)]


def test_a_partial_invalidation_after_an_untracked_edit_renders_every_row(qapp) -> None:
    controller = _controller()
    _consume(controller, range(ROWS))
    controller._bump_render_revision(SID)  # an edit that names no page

    _invalidate(controller, [6])

    assert _resume(controller) == [(0, ROWS)]


def test_a_late_image_does_not_vouch_for_the_rows_before_it(qapp) -> None:
    """An image of the running pass that lands after an edit covers its own row, not rows 0..n."""
    controller = _controller()
    _consume(controller, range(5))
    controller._bump_render_revision(SID)

    _consume(controller, [5])

    assert _resume(controller) == [(0, ROWS)]


# --- the real App ---------------------------------------------------------------


@pytest.fixture
def running_app(qapp, tmp_path, monkeypatch):
    monkeypatch.setattr(preferences, "_make_default_store", _MemoryStore)
    path = _make_pdf(tmp_path / "long.pdf", PAGES)
    startup = main_module.run(argv=[str(path)], start_event_loop=False)
    app, view, controller = startup["app"], startup["view"], startup["controller"]
    assert _pump_until(app, lambda: _thumbnails_complete(controller, view))
    rendered: list[int] = []
    real_consume = controller._consume_thumbnail_images

    def counting_consume(start, images):
        rendered.extend(range(start, start + len(images)))
        return real_consume(start, images)

    monkeypatch.setattr(controller._thumbnail_coordinator, "_batch_consumer", counting_consume)
    try:
        yield startup, tmp_path, rendered
    finally:
        dispose_pdf_view(view)
        startup["model"].close()
        app.setStyleSheet("")
        app.quit()


def _settled(controller) -> bool:
    return (not controller._thumbnail_coordinator.has_active_job
            and not controller._page_render_coordinator.has_active_job
            and not any(controller._render_batch_pending_by_session.values()))


def _settle(app, controller) -> None:
    _pump(app, 0.3)
    assert _pump_until(app, lambda: _settled(controller))
    _pump(app, 0.3)


def test_saving_the_open_document_renders_no_thumbnail(running_app) -> None:
    startup, tmp_path, rendered = running_app
    app, view, controller = startup["app"], startup["view"], startup["controller"]

    controller.save_as(str(tmp_path / "copy.pdf"))
    _settle(app, controller)

    assert (tmp_path / "copy.pdf").exists()
    assert rendered == []
    assert _thumbnails_complete(controller, view)


def test_rotating_one_page_renders_only_its_window(running_app) -> None:
    startup, tmp_path, rendered = running_app
    app, view, controller = startup["app"], startup["view"], startup["controller"]

    controller.rotate_pages([6], 90)
    _settle(app, controller)

    assert 5 in rendered
    assert set(rendered) <= {4, 5}
    icon = view.thumbnail_list.item(5).icon()
    size = icon.actualSize(icon.availableSizes()[0])
    assert size.width() > size.height()

    rendered.clear()
    controller.save_as(str(tmp_path / "rotated.pdf"))
    _settle(app, controller)
    assert rendered == []


def test_maintenance_pages_are_the_ones_the_save_cleans(tmp_path) -> None:
    from model.pdf_model import PDFModel

    model = PDFModel()
    try:
        model.open_pdf(str(_make_pdf(tmp_path / "m.pdf", 6)))
        for page in (1, 3, 4):
            model.pending_edits.append({"page_idx": page, "rect": fitz.Rect(0, 0, 1, 1)})
        model.fidelity_protected_pages.add(3)
        streams = {p: model.doc[p].read_contents() for p in range(6)}

        assert model.save_maintenance_pages() == {1, 4}

        model.apply_pending_redactions()
        changed = {p for p in range(6) if model.doc[p].read_contents() != streams[p]}
        assert changed <= {1, 4}
        assert model.save_maintenance_pages() == set()
    finally:
        model.close()
