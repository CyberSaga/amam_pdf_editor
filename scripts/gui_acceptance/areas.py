"""The acceptance areas: one user flow each, on a fresh app.

Every area is a function ``(app, recorder, fixtures)``.  It acts through real input (``app.click``,
``app.key`` ...) and judges through state read from the app (``app.ev``) or from files the app wrote.
An area never reaches into the app to make something happen that a user does with the mouse.

The flows assume a maximised window on a screen of at least 1920 x 1080 logical pixels.
"""
from __future__ import annotations

import shutil
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from scripts.gui_acceptance.checks import Recorder
from scripts.gui_acceptance.driver import App

REPO = Path(__file__).resolve().parents[2]
TEST_FILES = REPO / "test_files"

SMALL = "test-hierarchy-bookmarks.pdf"  # 3 pages, plain text, bookmarks
LAYOUT = "test-complexed-layout.pdf"
ONE_PAGE = "1.pdf"
LARGE = "test-large-file.pdf"  # 402 pages
PARAGRAPH_DOC = "generated-paragraphs.pdf"  # built here: a numbered list whose item 1 runs over three lines
DRAWING = "vector-chb.pdf"  # a CAD sheet, ~13 000 vector objects
#: (file, 0-based page) of the text-edit matrix.
MATRIX = (
    (ONE_PAGE, 0), ("test-horizontal-texts.pdf", 0), (SMALL, 0), ("office-report-23p.pdf", 1), ("issue18208.pdf", 0),
    ("test-colored-background.pdf", 0), (LAYOUT, 0),
)
EDIT_MODES = ("word", "paragraph")
#: The recorded freeze of the large-document search is 2 to 3 s; past this it has got worse.
LARGE_SEARCH_FREEZE_CEILING_MS = 4500

_EDIT_MODE_COMBO = (
    "[c for c in view.findChildren(W.QComboBox) if c.isVisible()"
    " and '段' in ''.join(c.itemText(k) for k in range(c.count()))][0]"
)
_APPLY_BUTTONS = "[b for b in view.findChildren(W.QPushButton) if b.isVisible() and b.text() == '套用']"
_ANNOTS = "[[x.type[1], [round(v) for v in x.rect], (x.info.get('content') or '')[:20]] for x in model.doc[{page}].annots()]"
_PAGES = "len(model.doc)"
_IMAGES = "len(model.doc[0].get_images())"
_IMAGE_BOXES = "[list(b) for x in model.doc[0].get_images() for b in model.doc[0].get_image_rects(x[0])]"
_UNDO_ON = "view._action_undo.isEnabled()"


class MissingFixture(Exception):
    """A test file the area needs is not in ``test_files/``."""


class Fixtures:
    """Working copies of the test files, and the place the app saves into, for one area."""

    def __init__(self, area_dir: Path) -> None:
        self._docs = area_dir / "docs"
        self._out = area_dir / "out"
        self._docs.mkdir(parents=True, exist_ok=True)
        self._out.mkdir(parents=True, exist_ok=True)

    def doc(self, name: str) -> Path:
        """A private copy of ``test_files/<name>``: the area may change and save it."""
        target = self._docs / name
        if not target.exists() and name == PARAGRAPH_DOC:
            from test_scripts import a2_paragraph_fixtures as paragraphs

            with paragraphs.build(paragraphs.list_page(), "acrobat") as built:
                built.save(str(target))
        if not target.exists():
            source = TEST_FILES / name
            if not source.is_file():
                raise MissingFixture(f"test_files/{name} is missing")
            shutil.copyfile(source, target)
        return target

    def out(self, name: str) -> Path:
        return self._out / name

    def image(self) -> Path:
        from PIL import Image, ImageDraw

        target = self._docs / "picture.png"
        if not target.exists():
            picture = Image.new("RGB", (240, 160), (30, 110, 200))
            ImageDraw.Draw(picture).rectangle((20, 20, 220, 140), outline=(255, 255, 255), width=6)
            picture.save(target)
        return target


@dataclass(frozen=True)
class Area:
    name: str
    run: Callable[[App, Recorder, Fixtures], None]
    about: str
    #: Test files given on the app's command line, so the area starts with them open.
    opens: tuple[str, ...] = ()
    #: Environment the app starts with: the feature flags an area needs that are off by default.
    env: tuple[tuple[str, str], ...] = ()


# ---- shared steps ----------------------------------------------------------------------------------------


def _annots(app: App, page: int = 0) -> list[list[Any]]:
    return app.ev(_ANNOTS.format(page=page))


def _settle(app: App, save_as: Path | None = None, tries: int = 5) -> list[str]:
    """Answer the dialogs a command leaves open: a Windows file dialog gets ``save_as`` (Esc without
    one), a Qt dialog gets Enter.  The titles it saw, in order."""
    seen: list[str] = []
    for _ in range(tries):
        if app.native_dialog_open():
            seen.append("file dialog: " + app.foreground()[2])
            if save_as is None:
                app.key("esc", 0.6)
            else:
                app.native_dialog(save_as, wait=1.5)
                save_as = None
            continue
        dialog = app.dialog()
        if not dialog:
            if not app.wait("bool(app.activeModalWidget())", 0.6):
                break
            continue
        seen.append(f"{dialog[1]}: " + " / ".join(text for cls, text in dialog[2] if cls == "QLabel" and text)[:160])
        app.key("enter", 0.8)
    return seen


def _undo(app: App, wait: float = 1.0) -> None:
    app.focus_page_area()
    app.key("ctrl+z", wait)


def _redo(app: App, wait: float = 1.0) -> None:
    app.focus_page_area()
    app.key("ctrl+y", wait)


def _draw_rectangle(app: App, x0: float = 350, y0: float = 120, x1: float = 450, y1: float = 180) -> None:
    app.ribbon("編輯", "矩形")
    app.drag(*app.page_point(0, x0, y0), *app.page_point(0, x1, y1), wait=1.0)
    _settle(app)


def _pdf(path: Path) -> dict[str, Any]:
    """What a saved file holds, read with PyMuPDF outside the app."""
    import fitz

    try:
        with fitz.open(path) as doc:
            first = doc[0]
            return {
                "pages": len(doc), "repaired": doc.is_repaired, "annots": [a.type[1] for a in first.annots()],
                "text": first.get_text(), "bytes": path.stat().st_size,
            }
    except Exception as exc:  # FzErrorBase is a RuntimeError; a missing file is an OSError
        return {"error": f"{type(exc).__name__}: {exc}"}


# ---- areas -----------------------------------------------------------------------------------------------


def open_view(app: App, r: Recorder, fx: Fixtures) -> None:
    import fitz

    layout = fx.doc(LAYOUT)
    with fitz.open(layout) as doc:
        pages = len(doc)
    app.open_file(layout)
    tab = app.ev("view.document_tab_bar.tabText(view.document_tab_bar.currentIndex())")
    r.check("open_with_dialog", app.ev(_PAGES) == pages and layout.name in tab, f"pages {app.ev(_PAGES)} of {pages}, tab {tab!r}")

    app.click(*app.center("view.fit_view_btn"), wait=1.0)
    fitted = app.ev("view.scale")
    centre = app.viewport_center()
    app.wheel(*centre, 3, ctrl=True, wait=1.0)
    r.check("ctrl_wheel_zooms_in", app.ev("view.scale") > fitted, f"{fitted:.3f} -> {app.ev('view.scale'):.3f}")
    bar = "view.graphics_view.verticalScrollBar().value()"
    before = app.ev(bar)
    app.wheel(*centre, -10)
    r.check("wheel_scrolls", app.ev(bar) > before, f"scroll {before} -> {app.ev(bar)}")

    app.go_to_page(2)
    r.check("page_box_jumps", app.ev("view.current_page") == 1, f"current page index {app.ev('view.current_page')}")
    focus = app.ev("type(app.focusWidget()).__name__")
    r.check("page_jump_returns_focus", focus != "QLineEdit", f"focus is on {focus} after Enter in the page box")
    app.set_zoom(150)
    r.check("zoom_box_sets_scale", abs(app.ev("view.scale") - 1.5) < 0.01, f"scale {app.ev('view.scale'):.3f}")

    app.focus_page_area()
    app.key("f5", 1.0)
    full = app.ev("view.isFullScreen()")
    app.key("esc", 1.0)
    r.check("f5_full_screen_and_back", full and not app.ev("view.isFullScreen()"),
            f"full screen after F5: {full}, after Esc: {app.ev('view.isFullScreen()')}")

    small = fx.doc(SMALL)
    app.open_file(small)
    tabs = app.ev("view.document_tab_bar.count()")
    second = app.page_text(0)[:40]
    app.tab_of("view.document_tab_bar", 0)
    first = app.page_text(0)[:40]
    app.tab_of("view.document_tab_bar", 1)
    r.check("document_tabs_switch", tabs == 2 and first != second and app.page_text(0)[:40] == second,
            f"{tabs} tabs; tab 1 starts {first!r}, tab 2 starts {second!r}")

    reached = []
    for index in range(app.ev("view.left_sidebar.count()")):
        app.tab_of("view.left_sidebar.tabBar()", index, wait=0.5)
        reached.append(app.ev("view.left_sidebar.currentIndex()") == index)
    outline = app.ev("[t.topLevelItemCount() for t in view.bookmark_panel.findChildren(W.QTreeWidget)]")
    r.check("sidebar_tabs_switch", reached and all(reached), f"reached {reached}")
    r.check("bookmarks_listed", any(outline), f"top-level bookmark items {outline}")

    themes = app.ev("list(view._theme_switcher._chips)")
    active = app.ev("view._prefs.get_theme()")
    other = next(theme for theme in themes if theme != active)
    app.click(*app.center(f"view._theme_switcher._chips[{other!r}]"), wait=0.8)
    switched = app.ev("view._prefs.get_theme()")
    app.click(*app.center(f"view._theme_switcher._chips[{active!r}]"), wait=0.8)
    r.check("theme_chip_switches", switched == other and app.ev("view._prefs.get_theme()") == active,
            f"{active} -> {switched} -> {app.ev('view._prefs.get_theme()')}")


def search(app: App, r: Recorder, fx: Fixtures) -> None:
    count = "view.search_results_list.count()"
    app.ribbon("常用", "搜尋")
    app.type("the", 0.1)
    app.key("enter", 0.5)
    app.wait(count, 8)
    r.check("finds_hits", app.ev(count) > 3, f"{app.ev(count)} results for 'the'")
    app.click(*app.ev(
        "(lambda l: (lambda p: [p.x(), p.y()])(l.viewport().mapToGlobal(l.visualItemRect(l.item(3)).center())))"
        "(view.search_results_list)"), wait=1.0)
    r.check("click_result_selects_it", app.ev("view.current_search_index") == 3,
            f"current result index {app.ev('view.current_search_index')}")
    app.click(*app.center("view.next_btn"), wait=0.6)
    after_next = app.ev("view.current_search_index")
    app.click(*app.center("view.prev_btn"), wait=0.6)
    r.check("next_and_previous_step", after_next == 4 and app.ev("view.current_search_index") == 3,
            f"next -> {after_next}, previous -> {app.ev('view.current_search_index')}")
    texts = app.ev("[view.search_results_list.item(i).text() for i in range(min(20, view.search_results_list.count()))]")
    broken = [text for text in texts if "   " in text]
    r.check("snippets_readable", not broken, f"{len(broken)} of {len(texts)} snippets have runs of blanks, e.g. {broken[:2]}")

    app.open_file(fx.doc(LARGE), timeout=40)
    r.drain_stalls()
    worsts: list[int] = []
    last, took = -1, 0.0
    for word in ("the", "and", "the"):  # one timing is noise: three searches, judged by the middle one
        app.ribbon("常用", "搜尋")
        app.key("ctrl+a", 0.1)
        app.type(word, 0.1)
        app.key("enter", 0.3)
        started = time.monotonic()
        last, steady = -1, 0
        while time.monotonic() - started < 40 and steady < 6:  # the list fills in batches: wait until it stops growing
            time.sleep(0.5)
            now = app.ev(count)
            steady = steady + 1 if now == last and now else 0
            last = now
        took = time.monotonic() - started - 3.0
        worsts.append(int(max((s[1] for s in r.measured_stalls()), default=0)))
    r.check("large_document_finds_hits", last > 1000, f"{last} results in about {took:.1f} s")
    middle = sorted(worsts)[1]
    r.check("large_document_stays_responsive", middle <= 1000,
            f"longest freeze of each of three searches {worsts} ms, middle {middle} ms")
    r.check("large_document_freeze_not_worse", middle <= LARGE_SEARCH_FREEZE_CEILING_MS,
            f"middle {middle} ms of {worsts}; the recorded gap is 2 to 3 s, the ceiling {LARGE_SEARCH_FREEZE_CEILING_MS} ms")


def _pick_word(app: App, page: int) -> list[Any] | None:
    """A plain word on ``page`` that is on screen: the one a third of the way down, else the next visible."""
    words = app.words(page)
    plain = [w for w in words if len(w[4]) >= 3 and w[4].isascii() and w[4].isalpha() and 60 < w[1] < 550] or words
    left, top, width, height = app.viewport()
    for word in plain[len(plain) // 3:] + plain[: len(plain) // 3]:
        x, y = app.page_point(page, (word[0] + word[2]) / 2, (word[1] + word[3]) / 2)
        if left + 5 < x < left + width - 5 and top + 5 < y < top + height - 5:
            return word
    return None


def _edit_word(app: App, page: int, mode: int) -> dict[str, Any]:
    """Open the inline editor on a word, delete its last character, apply.  ``mode`` is the row of the
    edit-scope box (0 word, 1 paragraph)."""
    if app.ev("view.current_mode") != "edit_text":
        app.key("f2", 0.3)
    app.click(*app.center(_EDIT_MODE_COMBO), wait=0.3)
    app.key("home", 0.1)
    for _ in range(mode):
        app.key("down", 0.1)
    app.key("enter", 0.3)
    word = _pick_word(app, page)
    if word is None:
        return {"outcome": "no word on screen"}
    before = app.page_text(page)
    app.click(*app.page_point(page, (word[0] + word[2]) / 2, (word[1] + word[3]) / 2), wait=0.5)
    if not app.ev("bool(view.text_editor)"):
        return {"outcome": "no editor", "word": word[4]}
    app.key("end", 0.05)
    app.key("back", 0.9)
    reasons = app.ev("[l.text() for l in view.findChildren(W.QLabel) if l.isVisible() and l.wordWrap() and l.text()]")
    if app.ev(f"[b.isEnabled() for b in {_APPLY_BUTTONS}]") == [True]:
        app.click(*app.center(_APPLY_BUTTONS + "[0]"), wait=1.0)
    committed = app.page_text(page) != before
    app.dismiss()
    result: dict[str, Any] = {"outcome": "committed" if committed else "refused", "word": word[4], "reasons": reasons}
    if committed:
        app.key("ctrl+z", 0.8)
        result["undo_restores"] = app.page_text(page) == before
        app.key("ctrl+y", 0.8)
        result["redo_reapplies"] = app.page_text(page) != before
        app.key("ctrl+z", 0.8)
    return result


def text_edit(app: App, r: Recorder, fx: Fixtures) -> None:
    for name in (ONE_PAGE, LAYOUT):
        stem = Path(name).stem
        if name != ONE_PAGE:
            app.open_file(fx.doc(name))
        result = _edit_word(app, 0, 0)
        r.check(f"word_edit_commits.{stem}", result["outcome"] == "committed", result)
        if result["outcome"] == "committed":
            r.check(f"word_edit_undo_redo.{stem}", result["undo_restores"] and result["redo_reapplies"], result)

    app.key("f2", 0.3) if app.ev("view.current_mode") != "edit_text" else None
    word = _pick_word(app, 0)
    before = app.page_text(0)
    app.click(*app.page_point(0, (word[0] + word[2]) / 2, (word[1] + word[3]) / 2), wait=0.5)
    opened = app.ev("bool(view.text_editor)")
    app.type("zz", 0.4)
    app.key("esc", 0.6)
    app.dismiss()
    r.check("esc_cancels_edit", opened and app.page_text(0) == before and not app.ev("bool(view.text_editor)"),
            f"editor opened: {opened}; page text unchanged: {app.page_text(0) == before}")

    app.open_file(fx.doc(SMALL))
    app.set_zoom(100)
    app.ribbon("編輯", "新增文字框")
    app.click(*app.page_point(0, 350, 60), wait=1.0)
    app.type("新增 Hello 123", 0.8)
    app.click(*app.page_point(0, 560, 700), wait=1.5)
    r.check("add_text_box", "Hello 123" in app.page_text(0) and not app.ev("bool(view.text_editor)"),
            f"text on page: {'Hello 123' in app.page_text(0)}; editor still open: {app.ev('bool(view.text_editor)')}")
    _undo(app)
    r.check("add_text_box_undo", "Hello 123" not in app.page_text(0), "the new text is gone after Ctrl+Z")


def text_matrix(app: App, r: Recorder, fx: Fixtures) -> None:
    unexplained = []
    for index, (name, page) in enumerate(MATRIX):
        if index or name not in AREAS["text_matrix"].opens:
            app.open_file(fx.doc(name))
        if page:
            app.go_to_page(page + 1)
            app.focus_page_area()
        for mode, label in enumerate(EDIT_MODES):
            try:
                result = _edit_word(app, page, mode)
            except Exception as exc:  # one cell must not cost the rest of the matrix
                app.dismiss()
                result = {"outcome": f"stopped: {str(exc)[-200:]}"}
            ok = result["outcome"] == "committed" and result.get("undo_restores") and result.get("redo_reapplies")
            r.check(f"{label}.{Path(name).stem}", ok, result)
            if result["outcome"] == "refused" and not result.get("reasons"):
                unexplained.append(f"{label}.{Path(name).stem}")
    r.check("refusals_say_why", not unexplained, f"refused with no visible reason: {unexplained}")


_PARAS = "[p.text for p in model.block_manager.get_paragraphs(0)]"
_PARA_TOPS = "{p.text[:2]: round(p.bbox.y0, 1) for p in model.block_manager.get_paragraphs(0)}"
_EDITOR = "view.text_editor.widget()"


def _open_paragraph(app: App, starts: str) -> str:
    """Click the paragraph that starts with ``starts`` in paragraph scope; the editor's text ("" if none opened)."""
    if app.ev("view.current_mode") != "edit_text":
        app.key("f2", 0.3)
    app.click(*app.center(_EDIT_MODE_COMBO), wait=0.3)
    app.key("home", 0.1)
    app.key("down", 0.1)
    app.key("enter", 0.3)
    box = app.ev(f"[list(p.bbox) for p in model.block_manager.get_paragraphs(0) if p.text.startswith({starts!r})][0]")
    app.click(*app.page_point(0, (box[0] + box[2]) / 2, box[1] + 5), wait=0.8)
    return app.ev(f"{_EDITOR}.toPlainText() if view.text_editor else ''")


def _replace_all(app: App, text: str) -> None:
    """Replace the editor's whole text the way a user pastes over it."""
    app.ev(f"app.clipboard().setText({text!r})")
    app.key("ctrl+a", 0.1)
    app.key("ctrl+v", 0.3)


def paragraph(app: App, r: Recorder, fx: Fixtures) -> None:
    """Paragraph editing, with ``TEXT_COMMIT_PARAGRAPH=1`` (off by default)."""
    from test_scripts.a2_paragraph_fixtures import GROW

    app.set_zoom(100)
    app.ev("model.ensure_page_index_built(1)")
    start, tops = app.ev(_PARAS), app.ev(_PARA_TOPS)
    text = _open_paragraph(app, "1.")
    r.check("paragraph_opens_whole", "設計送審" in text and "施工圖面檢查單" in text, f"editor text {text!r}")

    wanted = text.replace("設計送審", "設計檢查送審")
    r.drain_stalls()
    _replace_all(app, wanted)
    app.wait("view.text_apply_btn.isVisible() and view.text_apply_btn.isEnabled()", 8)
    stalls = r.measured_stalls()
    worst = max((s[1] for s in stalls), default=0)
    r.check("long_replace_stays_responsive", worst <= 1000,
            f"longest freeze {worst:.0f} ms while a {len(wanted)}-character paragraph was replaced")
    status = app.ev("view.text_plan_status_label.text()")
    if app.ev("view.text_apply_btn.isVisible() and view.text_apply_btn.isEnabled()"):
        app.click(*app.center("view.text_apply_btn"), wait=1.5)
    edited = app.ev(_PARAS)
    r.check("edit_commits", wanted in edited and not app.ev("bool(view.text_editor)"), f"status {status!r}; paragraphs {edited}")
    app.dismiss()
    _undo(app)
    undone = app.ev(_PARAS)
    _redo(app)
    redone = app.ev(_PARAS)
    _undo(app)
    r.check("edit_undo_redo", undone == start and wanted in redone and app.ev(_PARAS) == start,
            f"undo restores: {undone == start}; redo reapplies: {wanted in redone}")

    text = _open_paragraph(app, "1.")
    grown = text.replace("設計送審", GROW)
    _replace_all(app, grown)
    offered = app.wait("view.text_shift_btn.isVisible()", 8)
    status = app.ev("view.text_plan_status_label.text()")
    r.check("no_room_offers_to_move_what_follows", bool(offered) and not app.ev("view.text_apply_btn.isEnabled()"),
            f"status {status!r}")
    if offered:
        app.click(*app.center("view.text_shift_btn"), wait=1.5)
    after = app.ev(_PARA_TOPS)
    r.check("making_room_moves_the_next_item_down",
            grown in app.ev(_PARAS) and after.get("1.") == tops.get("1.") and after.get("2.", 0) > tops.get("2.", 0) + 15,
            f"tops {tops} -> {after}")
    app.dismiss()
    _undo(app)
    r.check("making_room_undo", app.ev(_PARAS) == start and app.ev(_PARA_TOPS) == tops, f"tops after Ctrl+Z {app.ev(_PARA_TOPS)}")

    _open_paragraph(app, "1.")
    row = "view.line_spacing_row"
    shown = app.ev(f"{row}.isVisible() and {row}.combo.currentText()")
    r.check("line_spacing_row_shows_current", bool(shown), f"row shows {shown!r}")
    if shown:
        app.click(*app.center(f"{row}.combo.lineEdit()"), wait=0.3)
        app.key("ctrl+a", 0.1)
        app.type("1", 0.5)
        if not app.ev(f"{row}.connected_cb.isChecked()"):
            # the box itself: the widget is wider than its label, and only the box and label take the click
            app.click(*app.ev(f"(lambda q: (lambda p: [p.x(), p.y()])(q.mapToGlobal(C.QPoint(10, q.height() // 2))))({row}.connected_cb)"), wait=0.3)
        ready = app.ev(f"{row}.apply_btn.isEnabled()")
        typed = app.ev(f"[{row}.combo.currentText(), {row}.connected_cb.isChecked(), bool(view.text_editor)]")
        if ready:
            app.click(*app.center(f"{row}.apply_btn"), wait=1.5)
        said = _settle(app)
        after = app.ev(_PARA_TOPS)
        r.check("tighter_line_spacing_pulls_the_next_item_up",
                ready and after.get("1.") == tops.get("1.") and after.get("2.", 999) < tops.get("2.", 0) - 8,
                f"box, linked, editor open {typed}; apply enabled: {ready}; app said {said}; tops {tops} -> {after}")
        app.dismiss()
        _undo(app)
        r.check("line_spacing_undo", app.ev(_PARA_TOPS) == tops, f"tops after Ctrl+Z {app.ev(_PARA_TOPS)}")


def annotate(app: App, r: Recorder, fx: Fixtures) -> None:
    app.set_zoom(100)
    _draw_rectangle(app)
    r.check("rectangle", [a[0] for a in _annots(app)] == ["Square"], _annots(app))
    app.ribbon("編輯", "螢光筆")
    app.drag(*app.page_point(0, 80, 300), *app.page_point(0, 300, 315), wait=1.0)
    _settle(app)
    r.check("highlight", len(_annots(app)) == 2, _annots(app))
    app.ribbon("編輯", "標記線")
    app.drag(*app.page_point(0, 80, 340), *app.page_point(0, 300, 352), wait=1.0)
    _settle(app)
    r.check("markup_line", len(_annots(app)) == 3, _annots(app))
    app.ribbon("編輯", "新增註解")
    app.click(*app.page_point(0, 500, 300), wait=0.8)
    asked = app.dialog()
    if asked:
        app.type("測試註解")
        app.dialog_button("OK", 1.0)
    notes = [a for a in _annots(app) if "測試註解" in a[2]]
    r.check("note", bool(asked) and len(notes) == 1, f"dialog {asked and asked[1]!r}; annotations {_annots(app)}")

    total = len(_annots(app))
    for _ in range(total):
        _undo(app, 0.7)
    undone = len(_annots(app))
    for _ in range(total):
        _redo(app, 0.7)
    r.check("undo_all_then_redo_all", undone == 0 and len(_annots(app)) == total,
            f"{total} annotations -> {undone} after {total} undos -> {len(_annots(app))} after {total} redos")

    flags = "[x.flags for x in model.doc[0].annots()]"
    shown = app.ev(flags)
    app.ribbon("編輯", "顯示/隱藏註解", wait=1.0)
    hidden = app.ev(flags)
    app.ribbon("編輯", "顯示/隱藏註解", wait=1.0)
    r.check("show_hide_annotations", hidden != shown and app.ev(flags) == shown,
            f"annotation flags {shown} -> {hidden} -> {app.ev(flags)}")


def objects(app: App, r: Recorder, fx: Fixtures) -> None:
    app.set_zoom(100)
    _draw_rectangle(app)
    drawn = _annots(app)
    app.ribbon("編輯", "操作物件")
    app.click(*app.page_point(0, 400, 150), wait=0.8)  # the middle: every edge is a resize handle
    app.drag(*app.page_point(0, 400, 150), *app.page_point(0, 440, 200), wait=1.0)
    moved = _annots(app)
    was, now = (drawn[0][1], moved[0][1]) if len(drawn) == 1 and len(moved) == 1 else ([0] * 4, [0] * 4)
    same_size = abs((now[2] - now[0]) - (was[2] - was[0])) <= 2 and abs((now[3] - now[1]) - (was[3] - was[1])) <= 2
    r.check("drag_moves_rectangle", same_size and now[0] - was[0] > 20 and now[1] - was[1] > 20, f"{drawn} -> {moved}")
    app.click(*app.page_point(0, now[0] + 1, (now[1] + now[3]) / 2), wait=0.8)
    app.drag(*app.page_point(0, now[0] + 1, (now[1] + now[3]) / 2), *app.page_point(0, now[0] + 31, (now[1] + now[3]) / 2), wait=1.0)
    sized = _annots(app)
    after = sized[0][1] if len(sized) == 1 else [0] * 4
    r.check("drag_handle_resizes_rectangle", after[0] - now[0] > 15 and abs(after[2] - now[2]) <= 2, f"{moved} -> {sized}")
    moved = sized
    app.key("delete", 1.0)
    gone = _annots(app)
    _undo(app)
    r.check("delete_and_undo_rectangle", gone == [] and _annots(app) == moved, f"after Delete {gone}, after Ctrl+Z {_annots(app)}")

    if app.ev("view.current_mode") != "objects":  # the button is a toggle: a second click would leave the mode
        app.ribbon("編輯", "操作物件")
    app.ribbon("編輯", "插入圖片", wait=1.0)
    app.native_dialog(fx.image())
    _settle(app)
    inserted = app.ev(_IMAGES)
    r.check("insert_image", inserted == 1, f"images on page 1: {inserted}")
    box = app.ev(_IMAGE_BOXES)[0]  # a new image is not selected: click it first, as a user does
    app.click(*app.page_point(0, (box[0] + box[2]) / 2, (box[1] + box[3]) / 2), wait=0.8)
    app.key("delete", 1.0)
    deleted = app.ev(_IMAGES)
    _undo(app)
    r.check("delete_and_undo_image", deleted == 0 and app.ev(_IMAGES) == 1, f"after Delete {deleted}, after Ctrl+Z {app.ev(_IMAGES)}")

    app.ribbon("常用", "快照", wait=1.0)
    told = _settle(app)
    app.ribbon("編輯", "貼上圖片", wait=1.5)
    _settle(app)
    r.check("snapshot_then_paste_image", app.ev(_IMAGES) == 2, f"snapshot said {told}; images on page 1: {app.ev(_IMAGES)}")


def pages(app: App, r: Recorder, fx: Fixtures) -> None:
    rotation = "model.doc[view.current_page].rotation"
    start_pages, start_rotation = app.ev(_PAGES), app.ev(rotation)
    app.ribbon("頁面", "旋轉頁", wait=0.8)
    _settle(app)
    rotated = app.ev(rotation)
    r.check("rotate_page", rotated != start_rotation, f"rotation {start_rotation} -> {rotated}")
    app.ribbon("頁面", "插入空白頁", wait=0.8)
    _settle(app)
    r.check("insert_blank_page", app.ev(_PAGES) == start_pages + 1, f"{start_pages} -> {app.ev(_PAGES)} pages")
    _undo(app)
    _undo(app)
    r.check("undo_blank_and_rotation", app.ev(_PAGES) == start_pages and app.ev(rotation) == start_rotation,
            f"{app.ev(_PAGES)} pages, rotation {app.ev(rotation)}")

    app.ribbon("頁面", "從檔案插入頁", wait=1.0)
    app.native_dialog(fx.doc(ONE_PAGE), wait=1.0)
    if app.wait("bool(app.activeModalWidget())", 3):
        app.type("1")
    told = _settle(app)
    r.check("insert_pages_from_file", app.ev(_PAGES) == start_pages + 1, f"{app.ev(_PAGES)} pages; dialogs: {told}")
    _undo(app)
    r.check("undo_insert_from_file", app.ev(_PAGES) == start_pages, f"{app.ev(_PAGES)} pages")

    app.go_to_page(start_pages)
    app.ribbon("頁面", "刪除頁", wait=0.8)
    asked = app.dialog()
    if asked:
        app.dialog_button("確定", 1.2)
    _settle(app)
    r.check("delete_page_asks_then_deletes", bool(asked) and app.ev(_PAGES) == start_pages - 1,
            f"asked: {asked and asked[1]!r}; {app.ev(_PAGES)} pages")
    _undo(app, 1.2)
    r.check("undo_delete_page", app.ev(_PAGES) == start_pages, f"{app.ev(_PAGES)} pages")

    exported = fx.out("exported.pdf")
    app.ribbon("頁面", "匯出頁", wait=0.8)
    told = _settle(app, save_as=exported)
    saved = _pdf(exported)
    r.check("export_page", saved.get("pages", 0) >= 1, f"{saved if 'error' in saved else saved['pages']} page(s); dialogs: {told}")

    merged = fx.out("merged.pdf")
    app.ribbon("頁面", "合併PDF", wait=1.0)
    app.dialog_button("選擇檔案", 1.0)
    app.native_dialog(fx.doc(ONE_PAGE), wait=1.0)
    app.dialog_button("確認合併", 1.0)
    told = _settle(app, save_as=merged)
    saved = _pdf(merged)
    r.check("merge_into_new_file", saved.get("pages") == start_pages + 1,
            f"{saved if 'error' in saved else saved['pages']} page(s), expected {start_pages + 1}; dialogs: {told}")


def file_ops(app: App, r: Recorder, fx: Fixtures) -> None:
    app.set_zoom(100)
    app.ribbon("檔案", "文件資訊", wait=0.8)
    info = app.dialog()
    app.dismiss()
    r.check("document_info_opens", bool(info), f"dialog {info and info[:2]}")

    _draw_rectangle(app)
    saved_as = fx.out("saved-as.pdf")
    app.focus_page_area()
    app.key("ctrl+shift+s", 1.0)
    told = _settle(app, save_as=saved_as)
    first = _pdf(saved_as)
    r.check("save_as_writes_the_edit", first.get("annots") == ["Square"] and not first.get("repaired"),
            f"{first.get('error') or first.get('annots')}; dialogs: {told}")
    r.check("save_as_clears_modified", "已修改" not in app.ev("view.status_bar.currentMessage()"),
            app.ev("view.status_bar.currentMessage()"))

    _draw_rectangle(app, 350, 220, 450, 280)
    app.focus_page_area()
    app.key("ctrl+s", 2.0)
    told = _settle(app)
    second = _pdf(saved_as)
    r.check("save_updates_the_file", second.get("annots") == ["Square", "Square"], f"{second.get('error') or second.get('annots')}; dialogs: {told}")

    optimized = fx.out("optimized.pdf")
    app.ribbon("檔案", "另存為最佳化的副本", wait=1.0)
    if app.dialog():
        app.dialog_button("確定", 1.0)
    app.native_dialog(optimized, wait=1.0)
    app.wait("not app.activeModalWidget()", 20)
    time.sleep(1.0)
    told = _settle(app)
    copy = _pdf(optimized)
    r.check("optimized_copy", copy.get("pages") == second.get("pages") and not copy.get("repaired"),
            f"{copy.get('error') or copy.get('bytes')} bytes against {second.get('bytes')}; dialogs: {told}")

    app.focus_page_area()
    app.key("ctrl+p", 1.0)
    printing = app.wait("bool(app.activeModalWidget())", 8)
    title = (app.dialog() or [None, None])[1]
    app.dismiss()
    r.check("print_dialog_opens", bool(printing), f"dialog {title!r}")

    marks = "len(model.tools.watermark.get_watermarks())"
    app.ribbon("編輯", "添加浮水印", wait=0.8)
    app.ev("keep.__setitem__('wm', app.activeModalWidget().findChildren(W.QTextEdit))")
    app.click(*app.center("keep['wm'][0]"))
    app.ev("keep.__setitem__('wm', None)")
    app.key("ctrl+a")
    app.type("機密 DRAFT")
    app.dialog_button("OK", 1.5)
    _settle(app)
    r.check("add_watermark", app.ev(marks) == 1, f"{app.ev(marks)} watermark(s)")
    annots = len(_annots(app))
    _undo(app)
    r.check("watermark_undo_removes_it", app.ev(marks) == 0 and len(_annots(app)) == annots,
            f"after Ctrl+Z: {app.ev(marks)} watermark(s), {len(_annots(app))} of {annots} annotations left")

    if not app.ev(_UNDO_ON) and "已修改" not in app.ev("view.status_bar.currentMessage()"):
        _draw_rectangle(app, 350, 320, 450, 380)
    app.focus_page_area()
    app.key("alt+f4", 1.2)
    asked = app.dialog()
    if asked:
        app.dialog_button("取消", 0.8)
    r.check("close_asks_about_unsaved_changes", bool(asked) and app.ev("view.isVisible()"),
            f"dialog {asked and asked[1]!r}; window still open: {app.ev('view.isVisible()')}")


def vector(app: App, r: Recorder, fx: Fixtures) -> None:
    drawings = "len(model.doc[0].get_drawings())"
    app.click(*app.center("view.fit_view_btn"), wait=1.0)
    total = app.ev(drawings)
    app.ribbon("常用", "編輯向量物件", wait=0.8)
    r.check("vector_mode", app.ev("view.current_mode") == "vector", app.ev("view.current_mode"))
    lines = app.ev(
        "[[d['rect'].x0, d['rect'].y0, d['rect'].x1, d['rect'].y1] for d in model.doc[0].get_drawings()"
        " if d['type'] == 's' and d['rect'].width > 60 and d['rect'].height < 3][:6]"
    )
    removed, took = False, 0.0
    for x0, y0, x1, y1 in lines:  # a long, thin stroke: its middle is an unambiguous click target
        app.click(*app.page_point(0, (x0 + x1) / 2, (y0 + y1) / 2), wait=1.5)
        started = time.monotonic()
        app.key("delete", 0.2)
        removed = bool(app.wait(f"{drawings} < {total}", 6))
        took = time.monotonic() - started
        if removed:
            break
    r.check("click_then_delete_removes_one_object", removed and app.ev(drawings) == total - 1,
            f"{total} -> {app.ev(drawings)} drawings in {took:.1f} s (tried {len(lines)} strokes)")
    r.check("delete_is_quick", removed and took < 3.0, f"{took:.1f} s")
    _undo(app, 2.0)
    restored = app.ev(drawings)
    _redo(app, 2.0)
    r.check("vector_undo_redo", restored == total and app.ev(drawings) == total - 1,
            f"after Ctrl+Z {restored}, after Ctrl+Y {app.ev(drawings)} (started with {total})")


def select_copy(app: App, r: Recorder, fx: Fixtures) -> None:
    app.open_file(fx.doc(SMALL))
    words = [w for w in app.words(0) if 60 < w[1] < 500 and len(w[4]) > 3 and w[4].isalnum()]
    word = words[1]
    y = (word[1] + word[3]) / 2
    copied = []
    for _ in range(2):
        app.ev("app.clipboard().clear()")
        app.drag(*app.page_point(0, word[0] + 1, y), *app.page_point(0, word[2] - 1, y + 1), wait=0.8, steps=20)
        app.key("ctrl+c", 0.5)
        copied.append(app.ev("app.clipboard().text()"))
    r.check("first_drag_after_open_copies", copied[0].strip() == word[4], f"selected {word[4]!r}, clipboard {copied[0]!r}")
    r.check("drag_select_then_copy", copied[1].strip() == word[4], f"selected {word[4]!r}, clipboard {copied[1]!r}")

    app.click(*app.page_point(0, 300, 185), button="r", wait=0.6)
    entries = app.ev("[x.text() for m in [app.activePopupWidget()] if m for x in m.actions() if x.text()]")
    app.dismiss()
    r.check("context_menu_opens", len(entries) > 5, f"{len(entries)} entries: {entries[:6]}")


def ui(app: App, r: Recorder, fx: Fixtures) -> None:
    right = app.ev("[[b.text() or b.toolTip(), b.isVisible()] for b in view.toolbar_right.findChildren(W.QToolButton)"
                   " if b.objectName() != 'qt_toolbar_ext_button']")
    hidden = [text for text, visible in right if not visible]
    r.check("right_toolbar_shows_every_button", right and not hidden, f"hidden: {hidden}; all: {right}")

    bare = []
    for index in range(app.ev("view.toolbar_tabs.count()")):
        app.tab_of("view.toolbar_tabs.tabBar()", index, wait=0.3)
        bare += app.ev(
            "[b.text() for b in view.toolbar_tabs.currentWidget().findChildren(W.QToolButton)"
            " if b.isVisible() and b.text() and b.icon().isNull()]"
        )
        overflow = app.ev(
            "[b.text() for b in view.toolbar_tabs.currentWidget().findChildren(W.QToolButton)"
            " if b.objectName() == 'qt_toolbar_ext_button' and b.isVisible()]"
        )
        name = app.ev(f"view.toolbar_tabs.tabText({index})")
        r.check(f"ribbon_fits_the_window.{index}", not overflow, f"tab {name!r} has an overflow arrow: {bool(overflow)}")
    r.check("ribbon_buttons_have_icons", not bare, f"no icon: {bare}")

    hint = "Ctrl+K" in app.ev("view.status_bar.currentMessage()")
    app.focus_page_area()
    app.key("ctrl+k", 0.6)
    opened = app.ev("bool(app.activeModalWidget() or app.activePopupWidget())")
    app.dismiss()
    r.check("ctrl_k_hint_does_something", opened or not hint, f"status bar offers Ctrl+K: {hint}; pressing it opened something: {opened}")


AREAS: dict[str, Area] = {
    area.name: area
    for area in (
        Area("open_view", open_view, "open with the file dialog, zoom, scroll, page jump, full screen, tabs, side panels, theme"),
        Area("search", search, "search a small and a 402-page document, step through results", opens=(SMALL,)),
        Area("text_edit", text_edit, "edit a word, undo/redo, cancel with Esc, add a text box", opens=(ONE_PAGE,)),
        Area("text_matrix", text_matrix, "delete one character in 7 documents x word/paragraph scope", opens=(ONE_PAGE,)),
        Area("paragraph", paragraph, "flag TEXT_COMMIT_PARAGRAPH on: replace a paragraph, make room, line spacing, undo",
             opens=(PARAGRAPH_DOC,), env=(("TEXT_COMMIT_PARAGRAPH", "1"),)),
        Area("annotate", annotate, "rectangle, highlight, markup line, note, undo/redo all, show/hide", opens=(SMALL,)),
        Area("objects", objects, "move, resize and delete an annotation, insert/delete/paste an image", opens=(SMALL,)),
        Area("pages", pages, "rotate, insert blank, insert from file, delete, export, merge", opens=(SMALL,)),
        Area("file_ops", file_ops, "document info, save as, save, optimized copy, print dialog, watermark, close prompt", opens=(SMALL,)),
        Area("vector", vector, "CAD sheet: select a vector object, delete, undo, redo", opens=(DRAWING,)),
        Area("select_copy", select_copy, "drag-select text and copy it, context menu"),
        Area("ui", ui, "toolbar buttons visible, icons present, advertised shortcut works", opens=(SMALL,)),
    )
}
