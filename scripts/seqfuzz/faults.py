"""Made-up product defects, injected into a running app: the proof that the fuzzer sees such defects end to end."""
from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any


def undo_forgets_a_page(driver: Any) -> None:
    """Undo reports success, moves the stack and leaves the document as it was."""
    from model.edit_commands import EditTextCommand

    EditTextCommand.undo = lambda self: True


def ocr_loses_a_line(driver: Any) -> None:
    from model.pdf_model import PDFModel

    write = PDFModel.apply_ocr_spans
    PDFModel.apply_ocr_spans = lambda self, page, spans, **kw: write(self, page, list(spans)[:-1], **kw)


def ocr_lands_on_two_pages(driver: Any) -> None:
    """The recognised lines are written on the next page of the document as well."""
    from model.pdf_model import PDFModel

    write = PDFModel.apply_ocr_spans

    def twice(self: Any, page: int, spans: Any, **kw: Any) -> int:
        done = write(self, page, spans, **kw)
        write(self, page % len(self.doc) + 1, spans, **kw)
        return done

    PDFModel.apply_ocr_spans = twice


def save_clears_the_watermarks(driver: Any) -> None:
    from model.tools.watermark_tool import WatermarkTool

    saved = WatermarkTool.on_session_saved

    def lose(self: Any, session_id: str) -> None:
        saved(self, session_id)
        for wm in self.get_watermarks():
            self.remove_watermark(wm["id"])
        saved(self, session_id)

    WatermarkTool.on_session_saved = lose


def never_dirty(driver: Any) -> None:
    from model.pdf_model import PDFModel

    PDFModel.session_has_unsaved_changes = lambda self, session_id: False


def rotate_turns_the_neighbour(driver: Any) -> None:
    from model.pdf_model import PDFModel

    turn = PDFModel.rotate_pages
    PDFModel.rotate_pages = lambda self, pages, degrees: turn(self, [*pages, *(p % len(self.doc) + 1 for p in pages)], degrees)


def leaked_thread(driver: Any) -> None:
    import threading

    threading.Thread(target=threading.Event().wait, name="seqfuzz-fault").start()


def _redraw_the_edit(old: bytes, new: bytes) -> None:
    """After a commit in place, change how the edited text is drawn and nothing else (the ``synthetic`` case's streams)."""
    from model.text_commit.engine import TieredCommitEngine

    commit = TieredCommitEngine.commit

    def worse(self: Any, prepared: Any) -> Any:
        outcome = commit(self, prepared)
        stream = self._doc.xref_stream(prepared.stream_xref)
        if stream.count(old) != 1:
            raise RuntimeError("the made-up defect found nothing to change")
        self._doc.update_stream(prepared.stream_xref, stream.replace(old, new))
        return outcome

    TieredCommitEngine.commit = worse


def edit_shrinks_the_text(driver: Any) -> None:
    _redraw_the_edit(b"/helv 12 Tf", b"/helv 10.8 Tf")


def edit_lifts_the_baseline(driver: Any) -> None:
    _redraw_the_edit(b"/helv 12 Tf", b"/helv 12 Tf 0.5 Ts")


def edit_spreads_the_letters(driver: Any) -> None:
    _redraw_the_edit(b"/helv 12 Tf", b"/helv 12 Tf 0.2 Tc")


def vector_delete_takes_the_ocr_text(driver: Any) -> None:
    """A vector delete that also erases the invisible text inside its selection box."""
    from controller.pdf_controller import PDFController
    from scripts.seqfuzz.observe import page_obs

    delete = PDFController._on_vector_delete

    def greedy(self: Any, token: int) -> Any:
        import fitz

        shown = self.model.vector_selection_presentation()
        number, box = driver.case.pages[0], fitz.Rect(shown.visual_bbox)
        hit = [fitz.Rect(line) for line in page_obs(self.model.doc[number - 1]).tokens.values() if fitz.Rect(line).intersects(box)]
        if not hit:
            raise RuntimeError("the made-up defect found nothing to change")
        done = delete(self, token)
        page = self.model.doc[number - 1]
        for line in hit:
            page.add_redact_annot(line)
        page.apply_redactions(images=fitz.PDF_REDACT_IMAGE_NONE, graphics=fitz.PDF_REDACT_LINE_ART_NONE)
        return done

    PDFController._on_vector_delete = greedy


def vector_delete_keeps_the_path(driver: Any) -> None:
    """A vector delete that is reported and recorded, and leaves every path where it was."""
    from controller.pdf_controller import PDFController

    delete = PDFController._on_vector_delete

    def idle(self: Any, token: int) -> Any:
        doc = self.model.doc
        number = driver.case.pages[0] - 1
        held = {xref: doc.xref_stream(xref) for xref in doc[number].get_contents()}
        done = delete(self, token)
        doc = self.model.doc  # the delete put another one in its place
        for xref in doc[number].get_contents():
            doc.update_stream(xref, held[xref] + b"\n")
        return done

    PDFController._on_vector_delete = idle


def table_delete_keeps_the_rules(driver: Any) -> None:
    import fitz

    erase = fitz.Page.apply_redactions
    fitz.Page.apply_redactions = lambda self, **kw: erase(self, **{**kw, "graphics": fitz.PDF_REDACT_LINE_ART_NONE})


def watermark_is_not_drawn(driver: Any) -> None:
    from model.tools.watermark_tool import WatermarkTool

    WatermarkTool.apply_page_overlay = lambda self, *_args, **_kw: None


def the_second_watermark_is_not_drawn(driver: Any) -> None:
    from model.tools.watermark_tool import WatermarkTool

    of_page = WatermarkTool._get_watermarks_for_page
    WatermarkTool._get_watermarks_for_page = lambda self, *args: of_page(self, *args)[:1]


OTHER_LOOK: dict[str, Any] = {"angle": 0.0, "font_size": 90.0, "opacity": 1.0, "color": (1.0, 0.0, 0.0)}


def _restyled(marks: Any) -> list[dict]:
    return [{**wm, **OTHER_LOOK} for wm in marks]


def reopen_restyles_the_watermarks(driver: Any) -> None:
    """The list read from a saved file has every text on its pages, and looks different."""
    from model.tools.watermark_tool import WatermarkTool

    load = WatermarkTool._load_watermarks_from_doc
    WatermarkTool._load_watermarks_from_doc = lambda self, doc: _restyled(load(self, doc))


def detach_restyles_the_watermarks(driver: Any) -> None:
    from model.tools.watermark_tool import WatermarkTool

    adopt = WatermarkTool.adopt_session_watermarks
    WatermarkTool.adopt_session_watermarks = lambda self, session, marks, **kw: adopt(self, session, _restyled(marks), **kw)


def _restyle_the_live_list(tool: Any, session_id: str) -> None:
    for wm in tool._watermarks_by_session.get(session_id, ()):
        wm.update(OTHER_LOOK)


def save_restyles_the_watermarks(driver: Any) -> None:
    from model.tools.watermark_tool import WatermarkTool

    saved = WatermarkTool.on_session_saved

    def restyle(self: Any, session_id: str) -> None:
        saved(self, session_id)
        _restyle_the_live_list(self, session_id)

    WatermarkTool.on_session_saved = restyle


def rotate_restyles_the_watermarks(driver: Any) -> None:
    from model.pdf_model import PDFModel

    turn = PDFModel.rotate_pages

    def restyle(self: Any, *args: Any) -> Any:
        _restyle_the_live_list(self.tools.watermark, self.get_active_session_id())
        return turn(self, *args)

    PDFModel.rotate_pages = restyle


def add_ignores_the_watermark_style(driver: Any) -> None:
    """The new watermark has its text and its page, and the look of the defaults."""
    from model.tools.watermark_tool import WatermarkTool

    add = WatermarkTool.add_watermark
    WatermarkTool.add_watermark = lambda self, pages, text, *_style, **_kw: add(self, pages, text)


def update_ignores_the_watermark_style(driver: Any) -> None:
    from model.tools.watermark_tool import WatermarkTool

    update = WatermarkTool.update_watermark
    WatermarkTool.update_watermark = lambda self, wm_id, *, text, pages, **_style: update(self, wm_id, text=text, pages=pages)


def _draw_watermarks_with(change: Callable[[dict], dict]) -> None:
    """The list stays right; whatever draws a watermark (view, print, save) draws it otherwise, everywhere alike."""
    from model.tools import watermark_rendering, watermark_tool

    draw = watermark_rendering.apply_watermarks_to_page

    def wrong(page: Any, marks: list[dict]) -> None:
        draw(page, [{**wm, **change(wm)} for wm in marks])

    watermark_rendering.apply_watermarks_to_page = watermark_tool.apply_watermarks_to_page = wrong


def watermarks_are_drawn_aside(driver: Any) -> None:
    _draw_watermarks_with(lambda wm: {"offset_x": wm.get("offset_x", 0) + 30})


def watermarks_are_drawn_too_faint(driver: Any) -> None:
    _draw_watermarks_with(lambda wm: {"opacity": wm["opacity"] / 2})


def watermarks_are_drawn_askew(driver: Any) -> None:
    _draw_watermarks_with(lambda wm: {"angle": -wm["angle"]})


def the_file_stores_another_watermark_style(driver: Any) -> None:
    """The ink in the file is right; the list beside it, which the next open draws from, is not."""
    from model.tools.watermark_tool import WatermarkTool

    write = WatermarkTool._write_watermarks_embed
    WatermarkTool._write_watermarks_embed = lambda self, doc, marks: write(self, doc, _restyled(marks))


def a_save_with_watermarks_darkens_the_fills(driver: Any) -> None:
    """The copy that is written gets the light fills of every page 38 levels darker (the ``synthetic`` case's streams)."""
    from model.tools.watermark_tool import WatermarkTool

    prepare = WatermarkTool.prepare_doc_for_save

    def darken(self: Any, *args: Any) -> Any:
        copy = prepare(self, *args)
        light, hits = b"0.8 0.9 1 rg", 0
        for page in copy or ():
            for xref in page.get_contents():
                stream = copy.xref_stream(xref)
                if light in stream:
                    copy.update_stream(xref, stream.replace(light, b"0.65 0.75 0.85 rg"))
                    hits += 1
        if not hits:
            raise RuntimeError("the made-up defect found nothing to change")
        return copy

    WatermarkTool.prepare_doc_for_save = darken


def table_list_raises(driver: Any) -> None:
    """The app raises while it is asked where the tables of a page are."""
    from model import table_objects

    table_objects.page_input_for = None


def _is_token(span: Any) -> bool:
    from scripts.seqfuzz.observe import TOKEN

    return TOKEN.fullmatch("".join(span.text.split())) is not None


def rebuild_forgets_the_ocr_text(driver: Any) -> None:
    """A rebuild erases the invisible text on the glyphs it replaces, and neither writes it anew nor notices."""
    from model import pdf_text_edit

    write, validate = pdf_text_edit._replay_protected_spans, pdf_text_edit._validate_protected_spans

    def forget(model: Any, page: Any, spans: Any, *args: Any) -> None:
        kept = [s for s in spans if not _is_token(s)]
        if len(kept) == len(spans):
            raise RuntimeError("the made-up defect found nothing to change")
        write(model, page, kept, *args)

    pdf_text_edit._replay_protected_spans = forget
    pdf_text_edit._validate_protected_spans = lambda model, page, spans, *args: validate(
        model, page, [s for s in spans if not _is_token(s)], *args)


def rebuild_shows_the_ocr_text(driver: Any) -> None:
    """A rebuild writes the invisible text anew as ordinary, visible text."""
    from model import pdf_text_edit

    write = pdf_text_edit._replay_protected_spans

    def plain(model: Any, page: Any, spans: Any, *args: Any) -> None:
        if not any(_is_token(s) for s in spans):
            raise RuntimeError("the made-up defect found nothing to change")
        write(model, page, spans, None)

    pdf_text_edit._replay_protected_spans = plain


def undo_forgets_the_ocr_text(driver: Any) -> None:
    """The undo of a table delete brings the table back and not the recognised lines that went with it."""
    import fitz

    from model.edit_commands import SnapshotCommand
    from scripts.seqfuzz.observe import page_obs

    undo = SnapshotCommand.undo

    def forget(self: Any) -> None:
        number = driver.case.pages[0]
        held = page_obs(self._model.doc[number - 1]).tokens
        undo(self)
        page = self._model.doc[number - 1]
        seen = page_obs(page)
        drawn = [fitz.Rect(word.box) for word in seen.words]
        back = [box for token, box in seen.tokens.items() if token not in held]
        if not back:
            raise RuntimeError("the made-up defect found nothing to change")
        for x0, y0, x1, y1 in back:  # one letter of each line, where no visible one goes with it
            spots = (fitz.Rect(x, (y0 + y1) / 2, x + 1, (y0 + y1) / 2 + 1) for x in range(int(x0) + 1, int(x1) - 1))
            spot = next(s for s in spots if not any(s.intersects(box) for box in drawn))
            page.add_redact_annot(spot * page.derotation_matrix, fill=False, cross_out=False)
        page.apply_redactions(images=fitz.PDF_REDACT_IMAGE_NONE, graphics=fitz.PDF_REDACT_LINE_ART_NONE)
        self._model.refresh_structural_indexes(self._affected_pages)  # else the stale index gives the defect away

    SnapshotCommand.undo = forget


def edit_swaps_the_font(driver: Any) -> None:
    for page in driver.model.doc:
        page.insert_font("tiro")
    _redraw_the_edit(b"/helv 12 Tf", b"/tiro 12 Tf")


def the_screen_keeps_the_old_page(driver: Any) -> None:
    """Every page is drawn on the screen once: after an edit the first image is shown again."""
    from view.pdf_view import PDFView

    show = PDFView.update_page_in_scene_scaled
    shown = ((page, item.pixmap()) for page, item in enumerate(driver.view.page_items))
    first = {(page, pix.width(), pix.height()): pix for page, pix in shown}

    def stale(self: Any, page: int, pix: Any, *scales: Any) -> None:
        show(self, page, first.setdefault((page, pix.width(), pix.height()), pix), *scales)

    PDFView.update_page_in_scene_scaled = stale


def the_watermark_copy_is_never_renewed(driver: Any) -> None:
    """The copy behind every page with a watermark outlives the edits of its document: the app's image and its screen agree."""
    from model.doc_bytes import IsolatedCopyCache

    borrow = IsolatedCopyCache.borrow
    IsolatedCopyCache.borrow = lambda self, doc, password, key: borrow(self, doc, password, key[:2])  # without the write epoch


def the_workers_miss_the_ocr_text(driver: Any) -> None:
    """Search and the other workers go on with the copy made before the recognition, until the next write."""
    from controller.pdf_controller import PDFController
    from model.pdf_model import PDFModel

    write, capture = PDFModel.apply_ocr_spans, PDFController.capture_worker_snapshot
    held: dict[str, Any] = {}

    def apply(self: Any, *args: Any, **kw: Any) -> int:
        before = driver.controller.capture_worker_snapshot()
        done = write(self, *args, **kw)
        held.update(snapshot=before, revision=self.published_revision())
        return done

    def stale(self: Any) -> Any:
        return held["snapshot"] if held and self.model.published_revision() == held["revision"] else capture(self)

    PDFModel.apply_ocr_spans = apply
    PDFController.capture_worker_snapshot = stale


def _save_with(driver: Any, **passwords: str) -> None:
    """Every saved file is written once more with other passwords, under the same cipher and permissions."""
    from model.pdf_model import PDFModel, file_share_lock
    from scripts.seqfuzz.corpus import OWNER_PW, PERMISSIONS, USER_PW

    save = PDFModel.save_as

    def harmed(self: Any, new_path: str, **kw: Any) -> Any:
        import fitz

        done = save(self, new_path, **kw)
        path = Path(new_path)
        with fitz.open("pdf", path.read_bytes()) as doc:
            doc.authenticate(OWNER_PW)
            data = doc.tobytes(encryption=driver.case.encrypt, permissions=PERMISSIONS,
                               **{"owner_pw": OWNER_PW, "user_pw": USER_PW, **passwords})
        with file_share_lock.suspended(path):  # the app keeps others from writing to its file
            path.write_bytes(data)
        return done

    PDFModel.save_as = harmed


def save_drops_the_user_password(driver: Any) -> None:
    _save_with(driver, user_pw="")


def save_changes_the_user_password(driver: Any) -> None:
    _save_with(driver, user_pw="another")


def save_changes_the_owner_password(driver: Any) -> None:
    _save_with(driver, owner_pw="another")


def state_cannot_be_read(driver: Any) -> None:
    """The app raises while its own state is read (after the first, good reading)."""
    from model.pdf_model import PDFModel

    rotate = PDFModel.rotate_pages

    def broken(self: Any, *args: Any) -> Any:
        done = rotate(self, *args)
        self._decrypted_snapshot_bytes = None
        return done

    PDFModel.rotate_pages = broken


def _harm_the_turned_page(harm: Callable[[Any, Any], bool]) -> None:
    """A rotation that turns the page as asked and damages what is on it, before anything else looks at the page."""
    from model.pdf_model import PDFModel

    turn = PDFModel.rotate_pages

    def harmed(self: Any, pages: Any, degrees: int) -> Any:
        done = turn(self, pages, degrees)
        if not harm(self.doc, self.doc[pages[0] - 1]):
            raise RuntimeError("the made-up defect found nothing to change")
        self.refresh_structural_indexes(list(pages))  # else the stale index gives the defect away
        return done

    PDFModel.rotate_pages = harmed


def rotate_clears_the_page(driver: Any) -> None:
    def clear(doc: Any, page: Any) -> bool:
        for xref in page.get_contents():
            doc.update_stream(xref, b" ")
        return bool(page.get_contents())

    _harm_the_turned_page(clear)


def rotate_drops_the_drawings(driver: Any) -> None:
    """The boxes and lines of a ``synthetic`` page go; its text and its table stay."""
    def drop(doc: Any, page: Any) -> bool:
        drawn = [xref for xref in page.get_contents() if b"60 195 45 45 re" in doc.xref_stream(xref)]
        for xref in drawn:
            doc.update_stream(xref, b" ")
        return bool(drawn)

    _harm_the_turned_page(drop)


def rotate_shifts_the_page(driver: Any) -> None:
    """Every word and line is there, 2 pt beside its place."""
    def shift(doc: Any, page: Any) -> bool:
        import fitz

        fitz.TOOLS._insert_contents(page, b"1 0 0 1 2 0 cm\n", False)
        return True

    _harm_the_turned_page(shift)


def save_as_destroys_the_old_file(driver: Any) -> None:
    """The new file is right; the one the document was opened from has 4 bytes left."""
    from model.pdf_model import PDFModel, file_share_lock

    save = PDFModel.save_as

    def destroy(self: Any, new_path: str, **kw: Any) -> Any:
        old = driver.path
        done = save(self, new_path, **kw)
        if Path(new_path) == old:
            raise RuntimeError("the made-up defect found nothing to change")
        with file_share_lock.suspended(old):
            old.write_bytes(b"%PDF")
        return done

    PDFModel.save_as = destroy


def closing_empties_the_file(driver: Any) -> None:
    """A window that is closed without a save writes to its file all the same."""
    from model.pdf_model import file_share_lock

    gate = driver.ctx["quit_gate"]
    request = gate.request

    def empty(*args: Any) -> Any:
        with file_share_lock.suspended(driver.path):
            driver.path.write_bytes(b"")
        return request(*args)

    gate.request = empty


FAULTS: dict[str, Callable[[Any], None]] = {f.__name__: f for f in (
    undo_forgets_a_page, ocr_loses_a_line, ocr_lands_on_two_pages, save_clears_the_watermarks, never_dirty, rotate_turns_the_neighbour, leaked_thread,
    edit_shrinks_the_text, edit_lifts_the_baseline, edit_spreads_the_letters, edit_swaps_the_font,
    state_cannot_be_read, vector_delete_takes_the_ocr_text,
    vector_delete_keeps_the_path, table_delete_keeps_the_rules, watermark_is_not_drawn, the_second_watermark_is_not_drawn, table_list_raises,
    the_screen_keeps_the_old_page, the_watermark_copy_is_never_renewed, the_workers_miss_the_ocr_text, save_drops_the_user_password, save_changes_the_user_password, save_changes_the_owner_password,
    reopen_restyles_the_watermarks, detach_restyles_the_watermarks, save_restyles_the_watermarks, rotate_restyles_the_watermarks,
    add_ignores_the_watermark_style, update_ignores_the_watermark_style, watermarks_are_drawn_aside, watermarks_are_drawn_too_faint,
    watermarks_are_drawn_askew, the_file_stores_another_watermark_style, a_save_with_watermarks_darkens_the_fills,
    rebuild_forgets_the_ocr_text, rebuild_shows_the_ocr_text, undo_forgets_the_ocr_text,
    rotate_clears_the_page, rotate_drops_the_drawings, rotate_shifts_the_page, save_as_destroys_the_old_file, closing_empties_the_file)}
