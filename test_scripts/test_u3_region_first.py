"""U3 region first in the App: off by default; on, the visible part comes first and the full page always follows."""
from __future__ import annotations

import os
import subprocess
import sys

import fitz
import pytest
from PySide6.QtGui import QColor, QImage, QPixmap

from controller.page_render_coordinator import PageRenderCoordinator
from src.render_worker.process_client import JobOutcome
from test_scripts.test_page_render_process import Backend
from test_scripts.test_render_process_client import job, ready_client
from utils.feature_flags import region_first_enabled

pytest_plugins = ("test_scripts.test_search_jump_highlight",)


def test_the_flag_is_off_unless_switched_on():
    assert not region_first_enabled({})
    for value in ("", "0", "off", "false", "no", "2", "maybe"):
        assert not region_first_enabled({"PDF_EDITOR_REGION_FIRST": value})
    for value in ("1", "on", "TRUE", " yes "):
        assert region_first_enabled({"PDF_EDITOR_REGION_FIRST": value})


@pytest.fixture
def scene(mvc, pdf_path, monkeypatch):
    """A real continuous scene of three pages at 300 %, page 1 alone on screen, with a backend the test answers for."""
    monkeypatch.setenv("PDF_EDITOR_REGION_FIRST", "1")
    model, view, controller = mvc
    controller.open_pdf(str(pdf_path))
    controller._page_render_coordinator.wait_for_done()
    backend = Backend()
    controller._render_client = backend
    controller._render_owner = "test-owner"
    backend.release_owner = lambda owner: None
    backend.release_document = lambda *args: None
    controller._page_render_coordinator = PageRenderCoordinator(
        result_consumer=controller._consume_page_render_image,
        failure_consumer=controller._on_page_render_failed,
        identity_matches=controller._page_render_identity_matches,
        stale_consumer=controller._on_page_render_source_stale,
        backend=backend, owner="test-owner", parent=view)
    monkeypatch.setattr(model, "get_page_pixmap", lambda *a, **k: pytest.fail("raster on the GUI thread"))
    return model, view, controller, backend


def zoom(scene, qapp, scale=3.0, page=0):
    controller, backend = scene[2], scene[3]
    backend.jobs.clear()
    controller._render_cache.clear()  # the preview made at open would be taken from here
    controller._render_cache_total_bytes = 0
    controller.change_scale(page, scale)
    qapp.processEvents()


def answer(backend, qapp, color=0xFFFFFF, region=None):
    """Answer the latest job; ``region`` = its own view, unless a box is given."""
    asked = backend.jobs[-1]
    box = asked.view if region == "view" else region
    size = (box[2] - box[0], box[3] - box[1]) if box else (100, 150)
    image = QImage(*size, QImage.Format.Format_RGB888)
    image.fill(QColor(color))
    backend.job_done.emit(asked.job_id, JobOutcome("image", image, region=box))
    qapp.processEvents()
    return asked


def quality(scene, page=0):
    return scene[2]._page_quality_map(scene[0].get_active_session_id()).get(page)


def shape(asked):
    return asked.page_index, round(asked.scale, 3), asked.view is not None


def test_off_no_job_has_a_view_and_the_order_is_todays(scene, qapp, monkeypatch):
    monkeypatch.delenv("PDF_EDITOR_REGION_FIRST")
    zoom(scene, qapp)
    backend = scene[3]
    monkeypatch.setattr(scene[2], "_region_first_order", lambda *a: pytest.fail("reordered while off"))
    while scene[2]._page_render_coordinator.has_active_job:
        answer(backend, qapp)
    assert [shape(j) for j in backend.jobs] == [(0, 0.5, False), (0, 3.0, False), (1, 0.5, False)]
    assert not getattr(scene[1], "_page_regions", {})


def test_on_the_visible_part_comes_between_preview_and_full_page(scene, qapp):
    _model, view, controller, backend = scene
    zoom(scene, qapp)
    answer(backend, qapp)
    part = answer(backend, qapp, region="view")
    assert quality(scene) == "low"  # a part is not the page: caching, repaint notice and thumbnails still wait
    assert not any(key[4] == "high" for key in controller._render_cache)
    x0, y0, x1, y1 = part.view
    shown = view.visible_page_box(0)
    assert x0 <= max(0, shown[0]) and y0 <= max(0, shown[1]) and y1 >= shown[3]
    item = view._page_regions[0]
    assert (item.pos().x(), item.pos().y()) == (view.page_items[0].pos().x() + x0, view.page_items[0].pos().y() + y0)
    answer(backend, qapp)
    assert quality(scene) == "high"
    assert not view._page_regions and item.scene() is None
    answer(backend, qapp)
    assert [shape(j) for j in backend.jobs] == [(0, 0.5, False), (0, 3.0, True), (0, 3.0, False), (1, 0.5, False)]


def test_a_refused_view_brings_the_full_page_and_is_not_asked_again(scene, qapp):
    backend = scene[3]
    zoom(scene, qapp)
    answer(backend, qapp)
    assert backend.jobs[-1].view is not None
    answer(backend, qapp)  # the worker sent the full page instead
    assert quality(scene) == "high" and not getattr(scene[1], "_page_regions", {})
    assert [shape(j)[0] for j in backend.jobs] == [0, 0, 1]


def test_no_view_when_half_the_page_is_on_screen_or_with_a_watermark(scene, qapp):
    model, _view, _controller, backend = scene
    zoom(scene, qapp, scale=0.6)
    while scene[2]._page_render_coordinator.has_active_job:
        answer(backend, qapp)
    assert [j.view for j in backend.jobs if j.page_index == 0] == [None, None]  # preview, full page
    model.tools.watermark.add_watermark(pages=[1], text="mark", opacity=0.4)
    zoom(scene, qapp)
    while scene[2]._page_render_coordinator.has_active_job:
        answer(backend, qapp)
    assert len(backend.jobs) > 1 and all(j.view is None for j in backend.jobs)


@pytest.mark.parametrize("change", ["scale", "revision"])
def test_a_late_region_of_an_old_scale_or_revision_is_dropped(scene, qapp, change):
    model, view, controller, backend = scene
    zoom(scene, qapp)
    answer(backend, qapp)
    old = backend.jobs[-1]
    assert old.view is not None
    if change == "scale":
        controller.change_scale(0, 3.2)
    else:
        controller._bump_render_revision(model.get_active_session_id())
    image = QImage(old.view[2] - old.view[0], old.view[3] - old.view[1], QImage.Format.Format_RGB888)
    backend.job_done.emit(old.job_id, JobOutcome("image", image, region=old.view))
    assert not getattr(view, "_page_regions", {})


def test_a_region_on_screen_goes_with_the_next_scale(scene, qapp):
    view, backend = scene[1], scene[3]
    zoom(scene, qapp)
    answer(backend, qapp)
    answer(backend, qapp, region="view")
    count = len([i for i in view.scene.items() if hasattr(i, "pixmap")])
    assert count == len(view.page_items) + 1
    scene[2].change_scale(0, 3.2)
    assert len([i for i in view.scene.items() if hasattr(i, "pixmap")]) == len(view.page_items)
    qapp.processEvents()  # the preview comes from the cache this time
    answer(backend, qapp, region="view")  # the entry of the rebuilt scene names a deleted item
    assert list(view._page_regions) == [0]


def test_the_page_with_the_most_on_screen_leads_and_full_pages_come_after_every_part(scene, qapp):
    """A slow neighbour with a strip on screen (HVAC p24: 2-4 s) held back the page being read."""
    _model, view, _controller, backend = scene
    zoom(scene, qapp, page=1)
    bar = view.graphics_view.verticalScrollBar()
    bar.setValue(int(view.page_y_positions[1]) - 60)  # 60 px of page 1, then page 2
    assert view.visible_page_range() == (0, 1)
    while scene[2]._page_render_coordinator.has_active_job:
        answer(backend, qapp, region="view" if backend.jobs[-1].view else None)
    kinds = [("full" if j.scale > 1 else "low") if j.view is None else "part" for j in backend.jobs]
    order = [(j.page_index, kind) for j, kind in zip(backend.jobs, kinds, strict=True)]
    assert order == [(1, "low"), (1, "part"), (0, "low"), (0, "part"), (1, "full"), (0, "full"), (2, "low")]


def test_the_in_app_fallback_delivers_a_full_page(scene, qapp):
    """The thread renders the whole page whatever was asked, so its image must not be laid down as a part."""
    backend, coordinator = scene[3], scene[2]._page_render_coordinator
    zoom(scene, qapp)
    answer(backend, qapp)
    active = coordinator._active.identity
    assert active.view is not None
    image = QImage(100, 150, QImage.Format.Format_RGB888)
    coordinator._accept_result(active, image)  # as the thread's ``rendered`` signal calls it
    assert quality(scene) == "high" and not getattr(scene[1], "_page_regions", {})


def test_the_region_lies_above_its_page_and_below_everything_else(scene, qapp):
    view = scene[1]
    zoom(scene, qapp)
    marker = view.scene.addRect(0, 0, 50, 50)  # an item with no z value of its own
    pixmap = QPixmap(80, 80)
    pixmap.fill(QColor("red"))
    for page in (0, 2):
        view.show_page_region(page, pixmap, 0, 0, (1836, 2376))
    for page in (0, 2):
        page_item, item = view.page_items[page], view._page_regions[page]
        drawn = [i for i in view.scene.items(item.sceneBoundingRect().center()) if i in (page_item, item, marker)]
        assert drawn.index(item) < drawn.index(page_item)  # topmost first
    stack = view.scene.items()
    assert stack.index(marker) < stack.index(view._page_regions[0])


def test_the_client_passes_the_view_and_refuses_a_region_it_did_not_ask_for(qapp):
    from dataclasses import replace

    for asked, sent, good in (((10, 10, 30, 30), [10, 10, 30, 30], True), ((10, 10, 30, 30), [12, 10, 30, 28], True),
                              ((10, 10, 30, 30), [9, 10, 30, 30], False), (None, [0, 0, 20, 20], False)):
        client, seen = ready_client(qapp), []
        client.job_done.connect(lambda _token, outcome, seen=seen: seen.append(outcome))
        try:
            client.submit(replace(job(client, "j"), view=asked))
            client._process.reply({"type": "doc_ready", "doc_key": "s@0", "page_count": 1})
            header = client._process.commands[-1].header
            assert header.get("view") == (None if asked is None else list(asked))
            w, h = sent[2] - sent[0], sent[3] - sent[1]
            client._process.reply({"type": "image", "job": "j", "w": w, "h": h, "stride": 3 * w, "n": 3, "alpha": False,
                                   "region": sent}, bytes(3 * w * h))
            assert [o.status for o in seen] == ["image" if good else "transport_lost"]
            assert seen[0].region == (tuple(sent) if good else None)
        finally:
            client.shutdown()


_GRAB = """
import sys
import fitz
from PySide6.QtWidgets import QApplication
from PySide6.QtGui import QColor, QPixmap
from PySide6.QtCore import QPointF
from model.page_raster import HotPageRaster
from utils.helpers import qimage_from_samples
from view.pdf_view import PDFView
app = QApplication([])
dpr, zoom = float(sys.argv[1]), 2.25
doc = fitz.open()
for size in ((401.3, 330.7), (420.3, 361.7)):  # the narrower page sits at a fractional x
    page = doc.new_page(width=size[0], height=size[1])
    for k in range(30):
        page.draw_line((3 + 5 * k, 2), (395 - 9 * k, 325), width=0.4 + k / 11, color=(k / 30, 0, 0.5))
    page.insert_text((40, 160), "pixels at any screen scale", fontsize=19)
view = PDFView()
view.resize(900, 700)
view.show()
view.scale = zoom
view.graphics_view.setBackgroundBrush(QColor("#204060"))  # white would hide white past a page's edge
view.initialize_continuous_placeholders([(p.rect.width, p.rect.height) for p in doc], zoom, 0)
def pixmap(raster):
    result = QPixmap.fromImage(qimage_from_samples(raster.samples, raster.width, raster.height, raster.stride, raster.alpha))
    result.setDevicePixelRatio(dpr)
    return result
viewport = view.graphics_view.viewport()
assert abs(viewport.devicePixelRatioF() - dpr) < 1e-6, viewport.devicePixelRatioF()
for number, fx, fy in ((0, 0.6, 0.4), (0, 1.0, 1.0), (1, 0.6, 0.4), (1, 1.0, 1.0), (1, 0.0, 0.0)):  # the corners show the page's edges
    hot = HotPageRaster(doc)
    box = view.page_items[number].sceneBoundingRect()
    view.graphics_view.centerOn(QPointF(box.x() + box.width() * fx, box.y() + box.height() * fy))
    app.processEvents()
    view.update_page_in_scene_scaled(number, pixmap(hot.render(number, 0.5, "srgb")), 0.5, zoom)
    x0, y0, x1, y1 = view.visible_page_box(number)
    raster, part = hot.region(number, zoom * dpr, "srgb", (max(0, int(x0 * dpr) - 64), max(0, int(y0 * dpr) - 64),
                                                           int(x1 * dpr) + 64, int(y1 * dpr) + 64))
    sharp = hot.render(number, zoom * dpr, "srgb")
    preview = viewport.grab().toImage()
    view.show_page_region(number, pixmap(raster), part[0] / dpr, part[1] / dpr, (sharp.width / dpr, sharp.height / dpr))
    region = viewport.grab().toImage()
    view.update_page_in_scene_scaled(number, pixmap(sharp), zoom, zoom)
    full = viewport.grab().toImage()
    assert region != preview, "the region is not on screen"
    assert region == full, f"page {number + 1} at {fx}, {fy} differs"
print("EQUAL", viewport.grab().width())
sys.stdout.flush()
import os
os._exit(0)
"""


@pytest.mark.parametrize("dpr", ["1", "1.25", "1.5"])
def test_the_screen_shows_the_same_pixels_with_the_region_and_with_the_full_page(dpr):
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen", QT_SCALE_FACTOR=dpr, PYTHONPATH=os.getcwd())
    run = subprocess.run([sys.executable, "-c", _GRAB, dpr], env=env, capture_output=True, text=True, timeout=90,
                         encoding="utf-8", errors="replace")
    assert run.returncode == 0 and "EQUAL" in run.stdout, run.stderr[-1500:]
    assert fitz.VersionBind  # the child renders with the same MuPDF
