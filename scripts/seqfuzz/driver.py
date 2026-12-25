"""One sequence against the real app: ``main.run``, its controllers, its windows, its save path.

Only product calls run inside ``_product``: what they raise is a finding.  Anything else that raises is a harness error
and must never count as a failure of the product (``run_case`` lets it out)."""
from __future__ import annotations

import gc
import hashlib
import json
import logging
import math
import os
import re
import sys
import threading
import time
import traceback
import weakref
from collections.abc import Callable, Iterable
from dataclasses import replace
from pathlib import Path
from typing import Any

from scripts.seqfuzz import winproc
from scripts.seqfuzz.corpus import Case
from scripts.seqfuzz.known import count
from scripts.seqfuzz.ops import Op
from scripts.seqfuzz.refmodel import Obs, Outcome, Mark, PageObs, Reference, Violation, Word, changed_pixels, copy_differs, mark_of, words_differ

STEP_WAIT_S = 90.0
SCREEN_WAIT_S = 10.0  # for the renderer to put the current page on the screen
REFUSAL_LOG = "text_edit_refusals.py:log_edit_failure"  # the app logs an orderly refusal (text does not fit) as an error
MARK_STYLE: dict[str, Any] = {"angle": 45, "opacity": 0.4, "font_size": 36, "color": (0.5, 0.5, 0.5), "font": "helv",
                              "offset_x": 0, "offset_y": 0, "line_spacing": 1.3}
# Of an updated watermark: another value for every entry, or an update that ignores one would not show.
MARK_RESTYLE: dict[str, Any] = {"angle": 30, "opacity": 0.6, "font_size": 28, "color": (0.6, 0.2, 0.3), "font": "cour",
                                "offset_x": 24, "offset_y": -18, "line_spacing": 1.1}
MARKS_IN_FILE = "__pdf_editor_watermarks"  # the attachment that the next open of a saved file takes its list from


class HarnessError(RuntimeError):
    """The fuzzer itself could not go on: says nothing about the product."""


def _safe(text: str) -> str:
    """A product message without quoted names, paths or digits runs that could carry document content."""
    text = re.sub(r"「[^」]*」|'[^']*'|\"[^\"]*\"", "<…>", str(text))
    return re.sub(r"[A-Za-z]:[\\/][^\s,，。)]*", "<path>", text)[:160]


def _view_ref(window: dict[str, Any]) -> weakref.ref:
    return weakref.ref(window["view"])


def pen_width(paints: Iterable[str], widths: Iterable[float]) -> float | None:
    """The widest pen that draws in a selection.  A fill draws none, whatever width its row carries.  None: a stroke
    whose width the app does not know (its index says NaN), so nothing bounds the ink of that stroke."""
    stroked = [float(w) for paint, w in zip(paints, widths, strict=True) if paint.upper().rstrip("*") in ("S", "B")]
    return max(stroked, default=0.0) if all(math.isfinite(w) for w in stroked) else None


def room_for(old: str, new: str, size: float, extent: float) -> float:
    """How far past ``extent``, the length of ``old`` on its line, ``new`` may reach: no glyph is wider than its size.
    The same letters in another order need none.  Fewer letters may need some: "Fz001" is wider than "filler"."""
    return 0.0 if sorted(old) == sorted(new) else max(0.0, len(new) * size - extent)


def turned(text: str) -> str:
    """``text`` back to front, the white space around it left where it is: made of glyphs that its font has."""
    core = text.strip()
    back = core[::-1] if core[::-1] != core else core + core[0]
    return text.replace(core, back, 1)


ROOT = Path(__file__).resolve().parents[2]


def raised_in_product(exc: BaseException) -> str:
    """Where in the app ``exc`` was raised; empty when the innermost frame of this repository is not the app's."""
    ours = [f for f in traceback.extract_tb(exc.__traceback__) if Path(f.filename).resolve().is_relative_to(ROOT)
            and ".venv" not in Path(f.filename).parts]
    if not ours or Path(ours[-1].filename).resolve().relative_to(ROOT).parts[0] not in ("controller", "model", "utils", "view"):
        return ""
    return f"{Path(ours[-1].filename).name}:{ours[-1].name}"


class _LogTap(logging.Handler):
    def __init__(self, sink: list[str]) -> None:
        super().__init__(logging.ERROR)
        self._sink = sink

    def emit(self, record: logging.LogRecord) -> None:
        where = f"{Path(record.pathname).name}:{record.funcName}"
        cause = record.exc_info[1] if record.exc_info else None
        self._sink.append(f"{where}: {type(cause).__name__ if cause else record.levelname}: {_safe(record.getMessage())}")


class _FakeOcr:
    """Stands in for the recognition engine only: the coordinator, its thread and the document write are the app's."""

    def __init__(self) -> None:
        self.answer: dict[int, list] = {}
        self.gate = threading.Event()
        self.gate.set()

    def install(self, model: Any) -> None:
        from utils.ocr_types import OcrAvailability

        tool = model.tools.ocr
        tool.availability = lambda: OcrAvailability(available=True)
        tool.ocr_pages = self._ocr_pages

    def _ocr_pages(self, pages: list[int], languages: Any = ("en",), **_: Any) -> dict[int, list]:
        self.gate.wait(STEP_WAIT_S)
        return {p: self.answer.get(p, []) for p in pages}


class Driver:
    def __init__(self, case: Case, workdir: Path, *, lean: bool = False) -> None:
        self.case, self.workdir, self.lean = case, workdir, lean
        self.path = case.make(workdir / "document.pdf")
        self.lock = raw_encryption(self.path)  # of the file the app opens: a file made anew has other random values
        self.files = {self.path: _digest(self.path)}  # every file the app opened or saved, as it must be until the next save to it
        self.errors: list[str] = []  # logged errors and uncaught exceptions of the running step
        self.dialogs: list[str] = []
        self.toasts: list[str] = []
        self.extra: list[Violation] = []
        self.previews: dict[str, tuple[str | None, str]] = {}  # preview session -> (plan token, why there is none)
        self.ocr = _FakeOcr()
        self.late: Op | None = None
        self.late_outcome: Outcome | None = None
        self.submitted: list[str] = []
        self.moved: list[weakref.ref] = []  # the views of the windows that moved tabs opened
        self.counter = 0
        self._fresh: Any = None  # the copy that this observation draws watermarks on
        self._marked: dict[int, Any] = {}  # its pages with their watermarks
        self._start()

    # ------------------------------------------------------------------ the app

    def _start(self) -> None:
        from PySide6.QtWidgets import QApplication, QMessageBox

        import main
        from controller.vector_edit_coordinator import VectorEditCoordinator
        from model.pdf_model import PDFModel
        from view.pdf_view import PDFView

        self.app = QApplication.instance() or QApplication([])
        self._coordinator_type = VectorEditCoordinator
        logging.getLogger().addHandler(_LogTap(self.errors))

        def hook(kind: Any, value: BaseException, trace: Any) -> None:
            frames = [f for f in traceback.extract_tb(trace) if "seqfuzz" not in f.filename]
            where = f"{Path(frames[-1].filename).name}:{frames[-1].name}" if frames else "?"
            self.errors.append(f"{where}: {kind.__name__}: {_safe(str(value))}")

        sys.excepthook = hook
        threading.excepthook = lambda args: hook(args.exc_type, args.exc_value, args.exc_traceback)
        role, button = QMessageBox.ButtonRole, QMessageBox.StandardButton

        def note(level: str, answer: Any) -> Callable[..., Any]:
            def static(_parent: Any = None, _title: str = "", text: str = "", *_a: Any, **_k: Any) -> Any:
                self.dialogs.append(f"{level}: {_safe(text)}")
                return answer
            return static

        def execute(box: Any) -> int:
            """Any other modal: the button that keeps the least (discard), else the escape / default one."""
            buttons = box.buttons()
            chosen = next((b for b in buttons if box.buttonRole(b) == role.DestructiveRole), None)
            chosen = chosen or box.escapeButton() or box.defaultButton() or (buttons[0] if buttons else None)
            self.dialogs.append(f"modal: {_safe(box.text())}")
            box.clickedButton = lambda: chosen
            return 0

        QMessageBox.critical = staticmethod(note("critical", button.Ok))
        QMessageBox.warning = staticmethod(note("warning", button.Ok))
        QMessageBox.information = staticmethod(note("information", button.Ok))
        QMessageBox.question = staticmethod(note("question", button.Yes))  # consent to a rebuild
        QMessageBox.exec = execute
        show_toast = PDFView._show_toast

        def toast(view: Any, message: str, *args: Any, **kwargs: Any) -> None:
            self.toasts.append(_safe(message))
            show_toast(view, message, *args, **kwargs)

        PDFView._show_toast = toast
        deliver = PDFView.apply_text_edit_plan_preview

        def preview(view: Any, **answer: Any) -> None:
            self.previews[answer["session_key"]] = (answer["plan_token"], str(answer.get("reject_reason")))
            deliver(view, **answer)

        PDFView.apply_text_edit_plan_preview = preview
        PDFView.ask_pdf_password = lambda _view, _path: self.case.password
        submit = PDFModel.submit_ocr_page

        def submit_ocr(model: Any, *args: Any, **kwargs: Any) -> Any:
            outcome = submit(model, *args, **kwargs)
            self.submitted.append(type(outcome).__name__)
            return outcome

        PDFModel.submit_ocr_page = submit_ocr
        self.ctx = main.run(argv=[str(self.path)], start_event_loop=False)
        if not isinstance(self.ctx, dict):
            raise HarnessError("main.run did not return its context")
        self.window: dict[str, Any] = self.ctx
        self._settle(lambda: self.model.doc is not None, "the document did not open")
        self._adopt()

    def _adopt(self) -> None:
        """Prepare the active window: no scan child process, the fake recognition engine."""
        self.controller._vector_edit_coordinator = self._coordinator_type(self.controller, in_process=True)
        self.ocr.install(self.model)
        self.view.show()
        self._pump()

    model = property(lambda self: self.window["model"])
    view = property(lambda self: self.window["view"])
    controller = property(lambda self: self.window["controller"])

    def _pump(self, seconds: float = 0.03) -> None:
        """Run the app's events in a real event loop, as ``app.exec()`` does.  ``processEvents()`` keeps back what
        ``deleteLater()`` posts (objects the app let go of would look leaked), and sending those events by themselves
        overtakes others: a thread deleted before its own ``finished`` arrives never ends for its owner."""
        from PySide6.QtCore import QEventLoop, QTimer

        loop = QEventLoop()
        QTimer.singleShot(max(1, round(seconds * 1000)), loop.quit)
        loop.exec()

    def _settle(self, ready: Callable[[], bool], why: str, *, seconds: float = STEP_WAIT_S) -> None:
        end = time.monotonic() + seconds
        while not ready():
            if time.monotonic() > end:
                raise HarnessError(f"timed out: {why}")
            self._pump(0.01)

    def _product(self, call: Callable[..., Any], *args: Any) -> Any:
        """Run one product entry; an exception out of it is recorded as a finding of the running step."""
        try:
            return call(*args)
        except Exception as exc:
            sys.excepthook(type(exc), exc, exc.__traceback__)
            return None

    # ------------------------------------------------------------------ observation

    def observe(self) -> Obs:
        try:
            return self._observe()
        finally:
            self._marked.clear()
            if self._fresh is not None:
                self._fresh.close()
                self._fresh = None

    def _true_page(self, number: int) -> Any:
        """The page as the user must see it.  With a watermark: of a copy made for this observation, drawn on anew.  The app
        draws such a page from a copy that it keeps, and a kept copy that is out of date agrees with its own screen."""
        model = self.model
        if not any(number in mark["pages"] for mark in model.tools.watermark.get_watermarks()):
            return model.doc[number - 1]
        if self._fresh is None:
            self._fresh = self._copy()
        if number not in self._marked:
            page = self._fresh[number - 1]
            model.tools.watermark.apply_page_overlay(model.get_active_session_id(), number, page, "view")
            self._marked[number] = page
        return self._marked[number]

    def _copy(self) -> Any:
        """A copy of the live document, made by the tool and in memory only."""
        import fitz

        copy = fitz.open("pdf", self.model.doc.tobytes(garbage=0, no_new_id=1, encryption=fitz.PDF_ENCRYPT_KEEP))
        if copy.needs_pass and not copy.authenticate(self.case.password or ""):
            raise HarnessError("the copy of the document does not open with the password of the case")
        return copy

    def _turned_back(self, number: int, rotation: int) -> PageObs:
        """The page as it is now, seen at ``rotation``."""
        from scripts.seqfuzz.observe import page_obs

        copy = self._copy()
        try:
            page = copy[number - 1]
            page.set_rotation(rotation)
            return page_obs(page)
        finally:
            copy.close()

    def _true_image(self, number: int, scale: float) -> Any:
        """``_true_page`` drawn here, at the scale that the app would draw it at."""
        import fitz

        from model.pdf_model import _safe_render_scale
        from scripts.seqfuzz.observe import raster

        page = self._true_page(number)
        scale = _safe_render_scale(page, scale)
        return raster(page.get_pixmap(matrix=fitz.Matrix(scale, scale), alpha=False))

    def _observe(self) -> Obs:
        import fitz

        from scripts.seqfuzz.observe import page_obs, raster, tokens_elsewhere

        model, doc = self.model, self.model.doc
        if doc is None or doc.is_closed:
            raise HarnessError("the active window has no document")
        marks = tuple(mark_of(w) for w in model.tools.watermark.get_watermarks())
        pages: dict[int, PageObs] = {}
        for number in self.case.pages:
            pages[number] = page = page_obs(doc[number - 1])
            if any(number in mark.pages for mark in marks):
                true = page_obs(self._true_page(number))
                pages[number] = replace(page, marked=true.pixels, marked_words=true.words)
                count, top = changed_pixels(raster(model.get_page_pixmap(number, page.scale)), true.pixels)
                if count:
                    self._bad("STALE_IMAGE", f"page {number}: {count} pixel(s) of the app's image with watermarks differ, by up to {top}")
        obs = Obs(
            pages=pages, page_count=len(doc), elsewhere=tokens_elsewhere(doc, pages), marks=marks, dirty=bool(model.has_unsaved_changes()),
            undo=model.command_manager.undo_count, redo=model.command_manager.redo_count,
            encryption=(doc.metadata or {}).get("encryption"), permissions=int(doc.permissions),
        )
        if not self.lean:
            copy = fitz.open("pdf", self.controller.capture_worker_snapshot_bytes())
            try:
                obs.repaired = bool(copy.is_repaired)
                for number, page in pages.items() if len(copy) == len(doc) else ():
                    if differs := copy_differs(page, page_obs(copy[number - 1])):
                        self._bad("STALE_WORKER", f"page {number} of the workers' copy: {differs}")
                if len(copy) != len(doc) or tokens_elsewhere(copy, pages) != obs.elsewhere:
                    self._bad("STALE_WORKER", f"the workers' copy has {len(copy)} of {len(doc)} pages, or other recognised lines on those not observed")
            finally:
                copy.close()
            for number in self.case.pages:
                self._check_index(number)
            self._check_screen()
        if model.session_damaged:
            self._bad("DAMAGED_SESSION", "the session is marked damaged")
        if model.vector_editing_blocked:
            self._bad("VECTOR_BLOCKED", _safe(str(model.vector_editing_blocked)))
        return obs

    def _check_index(self, number: int) -> None:
        """The text index the user edits and searches with equals a fresh reading of the page."""
        from model.text_block import extract_page_entry

        self.model.ensure_page_index_built(number)
        have = [Word(s.text, tuple(s.bbox)) for s in self.model.block_manager.get_spans(number - 1)]
        want = [Word(s.text, tuple(s.bbox)) for s in extract_page_entry(number - 1, self.model.doc[number - 1]).spans]
        if differs := words_differ(have, want):
            self._bad("STALE_INDEX", f"page {number}: {differs}")

    def _check_screen(self) -> None:
        """Every page in the viewport shows the document's page, sharp and pixel for pixel (allowing the renderer time to arrive).

        No share of the page is let through: one word in a drawing is less than any share that would be worth having.  The
        right image is drawn here, from the document as it is now, and comes out of no cache of the app."""
        view = self.view
        first, last = view.visible_page_range()
        waiting = sorted({int(view.current_page), *range(first, last + 1)})
        wanted: dict[int, Any] = {}
        end = time.monotonic() + SCREEN_WAIT_S
        while True:
            states = {}
            for index in waiting:
                if index not in wanted:
                    wanted[index] = self._true_image(index + 1, view.scale)
                shown = self._shown(index)
                if shown is None:
                    states[index] = "no image is shown"
                elif shown.shape != wanted[index].shape:
                    states[index] = f"the image is {shown.shape[1]}x{shown.shape[0]}, the page {wanted[index].shape[1]}x{wanted[index].shape[0]}"
                elif (found := changed_pixels(shown, wanted[index]))[0]:
                    states[index] = f"{found[0]} of {shown.shape[0] * shown.shape[1]} pixels differ, by up to {found[1]}"
            waiting = sorted(states)
            if not waiting:
                return
            if time.monotonic() > end:
                for index in waiting:
                    self._bad("STALE_SCREEN", f"page {index + 1}: {states[index]}")
                return
            self._pump(0.05)

    def _shown(self, index: int) -> Any:
        """The image the window shows for a page; None while it has none."""
        import numpy as np

        items = self.view.page_items
        image = items[index].pixmap().toImage() if index < len(items) else None
        if image is None or image.isNull():
            return None
        image = image.convertToFormat(type(image).Format.Format_RGB888)
        height, width = image.height(), image.width()
        return np.frombuffer(image.constBits(), np.uint8).reshape(height, image.bytesPerLine())[:, : width * 3].reshape(height, width, 3).copy()

    def _bad(self, code: str, detail: str) -> None:
        self.extra.append(Violation(code, self.step.kind, detail))

    # ------------------------------------------------------------------ running

    step = Op("undo")

    def run(self, ops: list[Op], known: Callable[[Violation], str | None]) -> dict[str, Any]:
        """Run ``ops`` until the first violation that ``known`` does not name.  The result is plain JSON data."""
        rows: list[dict[str, Any]] = []
        report: dict[str, Any] = {"status": "ok", "violations": [], "known": {}, "steps": rows}

        def judge(position: int, step: Op, out: Outcome) -> bool:
            seen = None
            try:
                seen = self.observe()
            except Exception as exc:  # the app failed at reading its own state: a finding, and nothing left to compare
                where = raised_in_product(exc)
                if not where:
                    raise
                self._bad("STATE_UNREADABLE", f"{where}: {type(exc).__name__}: {_safe(str(exc))}")
            found = [*(self.reference.check(step, seen, out) if seen else ()), *self._step_findings(step, out)]
            state = "applied" if out.applied else "skipped" if out.skipped else "refused" if out.refused else "nothing"
            rows.append({"at": position, "op": step.label(), "state": state, "note": _safe(out.skipped or out.refused),
                         "ocr": len(seen.tokens) if seen else None,  # recognised lines in the document after the step
                         **({"rebuilt": not out.keeps_look} if step.kind == "text_edit" and out.applied else {}), **winproc.usage()})
            new = []
            for violation in found:
                name = known(violation)
                if name:
                    count(report["known"], name, violation)
                else:
                    new.append({"signature": violation.signature, "code": violation.code, "kind": violation.kind,
                                "at": position, "detail": violation.detail})
            if new:
                report.update(status="violation", violations=new)
            return bool(new)

        self._clear()
        self.reference = Reference(self.observe())
        opening = self._step_findings(self.step, Outcome(applied=True))
        if opening:
            report.update(status="violation", violations=[
                {"signature": f"{v.code}/open", "code": v.code, "kind": "open", "at": -1, "detail": v.detail} for v in opening])
            return report
        for position, step in enumerate(ops):
            self.step = step
            self._clear()
            carried = self.late  # an answer still under way: it lands after this step
            out = self._carry_out(getattr(self, f"_do_{step.kind}"), step)
            self._pump()
            if judge(position, step, out):
                return report
            if carried is not None and self.late is carried:
                self.step = carried
                self._clear()
                if judge(position, carried, self._carry_out(self._land_late)):
                    return report
        if self.late is not None:
            self.step = self.late
            self._clear()
            judge(len(ops), self.step, self._carry_out(self._land_late))
        return report

    def _carry_out(self, act: Callable[..., Outcome], *args: Any) -> Outcome:
        """One step.  What the app raises when it is asked for a target or a list is a finding, as in ``_product``."""
        try:
            return act(*args)
        except Exception as exc:
            where = raised_in_product(exc)
            if not where:
                raise
            self._bad("STEP_RAISED", f"{where}: {type(exc).__name__}: {_safe(str(exc))}")
            return Outcome(refused="the app raised")

    def _clear(self) -> None:
        for sink in (self.errors, self.dialogs, self.toasts, self.extra, self.submitted):
            sink.clear()

    def _step_findings(self, step: Op, out: Outcome) -> list[Violation]:
        found = list(self.extra)
        for text in dict.fromkeys(self.errors):
            if not (out.refused and text.startswith(REFUSAL_LOG)):
                found.append(Violation("ERROR_LOGGED", step.kind, text))
        critical = [d for d in self.dialogs if d.startswith("critical")]
        if critical and out.applied:
            found.append(Violation("ERROR_SHOWN", step.kind, critical[0]))
        if out.refused and step.kind in ("rotate", "watermark", "save_reopen", "tab_detach"):
            found.append(Violation("STEP_REFUSED", step.kind, out.refused))
        found += self._files_touched(step.kind)
        if self.case.password is not None:
            for name in winproc.plaintext_pdfs(self.workdir):
                found.append(Violation("PLAINTEXT_ON_DISK", step.kind, name))
        return found

    def _files_touched(self, kind: str) -> list[Violation]:
        """No step but a save changes a file, and that one its target only: the file it leaves by a save-as stays."""
        found = []
        for path, held in self.files.items():
            if (now := _digest(path)) != held:
                self.files[path] = now  # reported once
                found.append(Violation("FILE_TOUCHED", kind, f"{path.name}: {held or 'gone'} -> {now or 'gone'}"))
        return found

    def _refusal(self) -> str:
        """What the app told the user in this step, if anything."""
        said = [d for d in self.dialogs if d.startswith("critical")] or self.toasts or self.dialogs
        return said[-1] if said else "no message"

    def _page(self, step: Op) -> int:
        number = self.case.pages[step.page % len(self.case.pages)]
        if self.view.current_page != number - 1:
            self._product(self.controller.change_page, number - 1)
            self._pump()
        return number

    @staticmethod
    def _pick(step: Op, candidates: list) -> list:
        """The candidates, starting at the one ``pick`` points to."""
        start = min(int(step.pick * len(candidates)), len(candidates) - 1)
        return candidates[start:] + candidates[:start]

    def _depth(self) -> int:
        return self.model.command_manager.undo_count

    # ------------------------------------------------------------------ operations

    def _do_text_edit(self, step: Op) -> Outcome:
        import fitz

        from model.edit_requests import EditTextRequest, StyleOverrides
        from model.text_commit.dto import is_real_fallback_commit
        from scripts.seqfuzz.observe import TOKEN

        number = self._page(step)
        model = self.model
        model.ensure_page_index_built(number)
        targets = [t for t in model.get_text_targets(number - 1, "run") if len(t.text.strip()) >= 2]
        targets.sort(key=lambda t: (round(t.bbox[1], 1), round(t.bbox[0], 1), t.text))
        hit = None
        for target in self._pick(step, targets)[:12] if targets else []:
            box = fitz.Rect(target.bbox)
            hit = model.get_text_info_at_point(number, fitz.Point((box.x0 + box.x1) / 2, (box.y0 + box.y1) / 2))
            if hit is not None and len(hit.target_text.strip()) >= 2 and not TOKEN.search("".join(hit.target_text.split())):
                break
            hit = None
        if hit is None:
            return Outcome(skipped="no editable text")
        old = hit.target_text
        rebuild = step.variant == "rebuild"
        self.counter += 1
        new = f"Fz{self.counter:03d}" if rebuild else turned(old)
        depth = self._depth()
        token = None
        if not rebuild:
            token, reason = self._preview(number, hit, new)
            if token is None:  # Apply stays disabled in the app: there is no request to send
                return Outcome(refused=f"preview refused: {reason}", page=number)
        self._product(self.controller.edit_text, EditTextRequest(
            page=number, rect=fitz.Rect(hit.target_bbox), new_text=new, font=hit.font, size=float(hit.size),
            color=tuple(hit.color), original_text=old, target_span_id=hit.target_span_id, target_mode=hit.target_mode,
            source_ref=hit.source_ref, allow_rebuild=rebuild, plan_token=token, requires_preview_token=not rebuild,
            style_overrides=StyleOverrides(), session_id=model.get_active_session_id()))
        self._pump()
        if self._depth() == depth:
            result = getattr(self.controller, "_last_edit_result", None)
            if token is not None:
                self._bad("PREVIEW_NOT_HONOURED", f"the edit was refused right after its preview was verified: {getattr(result, 'name', result)}")
            return Outcome(refused=f"{getattr(result, 'name', result)}: {self._refusal()}", page=number)
        # Consent is not proof of a rebuild: the app tries an edit in place first, also for a request that allows a rebuild.
        rebuilt = is_real_fallback_commit(model.last_commit_outcome)
        if rebuilt and not rebuild:
            self._bad("REBUILD_WITHOUT_CONSENT", "an edit in place was carried out as a rebuild")
        pad = float(hit.size) * 0.6 + 2
        core = fitz.Rect(hit.target_bbox)
        wide = int(hit.rotation) % 180 == 0
        if not rebuilt:  # wider text grows along its line, into blank space only
            more = room_for(old, new, float(hit.size), core.width if wide else core.height)
            core += (-more, 0, more, 0) if wide else (0, -more, 0, more)
        else:  # the consented rebuild says it may move the neighbours on the line: the line is its region
            sheet = model.doc[number - 1].rect
            core = fitz.Rect(0, core.y0 - 1, sheet.width, core.y1 + 1) if wide else fitz.Rect(core.x0 - 1, 0, core.x1 + 1, sheet.height)
        return Outcome(applied=True, page=number, old_text=old, new_text=new, keeps_look=not rebuilt, core=(tuple(core),),
                       own=tuple(hit.target_bbox), region=(tuple(core + (-pad, -pad, pad, pad)),))

    def _preview(self, number: int, hit: Any, new: str) -> tuple[str | None, str]:
        """The app's verified preview of an edit in place, asked for as the inline editor does: (token, why none)."""
        from model.edit_requests import StyleOverrides

        self.counter += 1
        key, box = f"seqfuzz-{self.counter}", tuple(float(v) for v in hit.target_bbox)
        self.previews.clear()
        self._product(self.controller.on_text_edit_plan_preview_request, {
            "session_key": key, "page_idx": number - 1, "rect": box, "original_text": hit.target_text,
            "target_span_id": hit.target_span_id, "target_mode": hit.target_mode, "source_ref": hit.source_ref,
            "replacement_text": new, "generation": 1, "clip_rect": box, "render_scale": 1.0,
            "style_overrides": StyleOverrides(), "new_rect": None, "document_session_id": self.model.get_active_session_id()})
        self._settle(lambda: key in self.previews or bool(self.errors), "the preview did not answer")
        token, reason = self.previews.get(key, (None, "the preview failed"))
        if token is None:
            self._product(self.controller._end_text_edit_plan_preview_session)
        return token, reason

    def _do_vector_delete(self, step: Op) -> Outcome:
        import fitz
        import numpy as np

        from model.geometry import unrotated_to_visual_point
        from model.vector_paths.scan import PAINT_NAMES, PathFlag

        number = self._page(step)
        model, controller, view = self.model, self.controller, self.view
        rect = model.doc[number - 1].rect
        if model.vector_index_current(number) is None:
            self._product(controller._on_vector_select, number, rect.width / 2, rect.height / 2, 2.0, "replace", 0)
            self._settle(lambda: getattr(controller, "_vector_pending", None) is None, "the vector scan did not answer")
        index = model.vector_index_current(number)
        if index is None:
            return Outcome(refused=f"no index: {self._refusal()}", page=number)
        editable = (index.paths["flags"].astype(np.int64) & int(PathFlag.EDITABLE)) != 0
        rows = np.flatnonzero(editable & (index.paths["seg_count"] > 0)).tolist()
        token = 0
        for row in self._pick(step, rows)[:12] if rows else []:
            segment = index.segments[int(index.paths[row]["seg_start"])]
            point = unrotated_to_visual_point(model.doc[number - 1], fitz.Point(
                (segment["x0"] + segment["x1"]) / 2, (segment["y0"] + segment["y1"]) / 2))
            if point not in rect:
                continue
            self._product(controller._on_vector_select, number, point.x, point.y, 2.0, "replace", 0)
            self._settle(lambda: getattr(controller, "_vector_pending", None) is None, "the vector scan did not answer")
            token = int(view._ensure_vector_selection_manager().token or 0)
            if token:
                break
        if not token:
            return Outcome(skipped=f"no vector path was picked ({len(rows)} of {len(editable)} editable)", page=number)
        shown = model.vector_selection_presentation()
        mask = model.vector_selection_mask()
        picked = index.paths[mask] if mask is not None else index.paths[:0]
        pens = pen_width([PAINT_NAMES[int(p)] for p in picked["paint"]], picked["line_width"])
        if pens is None:  # asked before the delete: a region nobody can state must not pass as a checked one
            return Outcome(skipped="a stroke of unknown width was picked", page=number)
        box = fitz.Rect(shown.visual_bbox)
        pad = 3 + 2 * pens
        depth = self._depth()
        self._product(controller._on_vector_delete, token)
        self._pump()
        if self._depth() == depth:
            return Outcome(refused=self._refusal(), page=number)
        drawn = sum(2 if PAINT_NAMES[int(p)].upper().startswith("B") else 1 for p in picked["paint"])
        return Outcome(applied=True, page=number, region=(tuple(box + (-pad, -pad, pad, pad)),), paths=drawn)

    def _do_table_delete(self, step: Op) -> Outcome:
        from model import table_objects
        from model.object_requests import DeleteObjectRequest

        number = self._page(step)
        rects = table_objects.table_rects(self.model, number)
        if not rects:
            return Outcome(skipped="no table", page=number)
        rects.sort(key=lambda r: (round(r.y0, 1), round(r.x0, 1)))
        rect = self._pick(step, rects)[0]
        depth = self._depth()
        self._product(self.controller.delete_object, DeleteObjectRequest(
            object_id=table_objects.table_object_id(number, rect), object_kind="table", page_num=number))
        self._pump()
        if self._depth() == depth:
            return Outcome(refused=self._refusal(), page=number)
        return Outcome(applied=True, page=number, core=(tuple(rect),), region=(tuple(rect + (-3, -3, 3, 3)),))

    def _do_rotate(self, step: Op) -> Outcome:
        number, degrees, depth = self._page(step), int(step.variant), self._depth()
        self._product(self.controller.rotate_pages, [number], degrees)
        if self._depth() == depth:
            return Outcome(refused=self._refusal(), page=number)
        self._pump()
        before = self.reference.current.pages[number].rotation
        return Outcome(applied=True, page=number, degrees=degrees, turned_back=self._turned_back(number, before))

    def _do_watermark(self, step: Op) -> Outcome:
        number = self._page(step)
        held = self.model.tools.watermark.get_watermarks()
        marks = [mark_of(w) for w in held]
        text = f"WM{len(self.reference.current.marks)}{step.page}{int(step.pick * 1000):03d}"
        if step.variant == "add":
            marks.append(mark_of({"text": text, "pages": (number,), **MARK_STYLE}))
            self._product(lambda: self.controller.add_watermark([number], text, **MARK_STYLE))
        elif not held:
            return Outcome(skipped="no watermark", page=number)
        else:
            chosen = self._pick(step, held)[0]
            place = held.index(chosen)
            if step.variant == "update":
                marks[place] = mark_of({"text": text, "pages": (number,), **MARK_RESTYLE})
                self._product(lambda: self.controller.update_watermark(chosen["id"], [number], text, **MARK_RESTYLE))
            else:
                del marks[place]
                self._product(self.controller.remove_watermark, chosen["id"])
        return Outcome(applied=True, page=number, marks=tuple(marks))

    def _do_ocr_apply(self, step: Op) -> Outcome:
        from utils.ocr_types import OcrRequest, OcrSpan

        number = self._page(step)
        if self.late is not None:  # the app allows one recognition at a time
            self._product(self.controller.start_ocr, OcrRequest(page_indices=(number - 1,), languages=("en",)))
            return Outcome(refused=self._refusal(), page=number)
        rect = self.model.doc[number - 1].rect
        tokens: dict[str, tuple[float, ...]] = {}
        spans = []
        for line in range(2):
            self.counter += 1
            token = f"OCRQ{self.counter:04d}Z"
            x = rect.width * 0.08 + 6 * line
            y = rect.height * (0.05 + 0.85 * step.pick) + 14 * line
            tokens[token] = (x, y, x + 80, y + 10)
            spans.append(OcrSpan(tokens[token], token, 0.99))
        self.ocr.answer = {number: spans}
        out = Outcome(page=number, tokens=tokens)
        late = step.variant == "late"
        if late:
            self.ocr.gate.clear()
        self._product(self.controller.start_ocr, OcrRequest(page_indices=(number - 1,), languages=("en",)))
        if self.controller._ocr_coordinator._ocr_thread is None:
            self.ocr.gate.set()
            out.refused = self._refusal()
            return out
        self.late_from = self.controller
        if late:
            self.late, self.late_outcome = step, out
            return Outcome(page=number)
        return self._ocr_answered(out)

    def _ocr_answered(self, out: Outcome) -> Outcome:
        self._settle(lambda: self.late_from._ocr_coordinator._ocr_thread is None, "the OCR run did not end")
        self._pump()
        out.applied = "Applied" in self.submitted
        if not out.applied:
            out.refused = ", ".join(self.submitted) or "the answer was dropped"
        return out

    def _land_late(self) -> Outcome:
        out, self.late, self.late_outcome = self.late_outcome, None, None
        assert out is not None
        self.ocr.gate.set()
        return self._ocr_answered(out)

    def _do_undo(self, step: Op) -> Outcome:
        return self._history("undo")

    def _do_redo(self, step: Op) -> Outcome:
        return self._history("redo")

    def _history(self, direction: str) -> Outcome:
        manager = self.model.command_manager
        before = (manager.undo_count, manager.redo_count)
        self._pump()  # an earlier step may still be settling: a real key press comes a turn later
        self._product(getattr(self.controller, direction))
        self._pump()
        if (manager.undo_count, manager.redo_count) != before:
            return Outcome(applied=True)
        return Outcome() if not (self.toasts or self.dialogs) else Outcome(refused=self._refusal())

    def _do_save_reopen(self, step: Op) -> Outcome:
        controller = self.controller
        path = self.path
        if step.variant == "save_as":
            self.counter += 1
            path = self.workdir / f"saved{self.counter:03d}.pdf"
            self._product(controller.save_as, str(path))
        else:
            self._product(controller.save)
        self._pump()
        if any(d.startswith(("critical", "modal")) for d in self.dialogs) or not path.is_file():
            return Outcome(refused=self._refusal())
        self.files[path] = _digest(path)
        out = Outcome(applied=True, saved=self._read_file(path))
        self.path = path
        if step.variant == "reopen":
            self._product(controller.on_tab_close_requested, controller.model.session_ids.index(
                controller.model.get_active_session_id()))
            self._pump()
            self._product(controller.open_pdf, str(path))
            self._settle(lambda: self.model.doc is not None or bool(self.dialogs), "the saved file did not open", seconds=30)
            if self.model.doc is None:
                raise HarnessError(f"the saved file did not reopen: {self._refusal()}")
            out.new_history = True
            self._adopt()
        return out

    def _read_file(self, path: Path) -> Obs | None:
        """The file as another program finds it: its pages, and its lock as written.  None: it cannot be read."""
        import fitz

        from scripts.seqfuzz.observe import read_pages, tokens_elsewhere

        if harmed := lock_changes(self.lock, raw_encryption(path)):
            self._bad("SAVED_LOCK", harmed)
        doc = fitz.open("pdf", path.read_bytes())
        try:
            if doc.needs_pass and (self.case.password is None or not doc.authenticate(self.case.password)):
                self._bad("SAVED_LOCKED", "the saved file does not open with the password it was opened with")
                return None
            return Obs(
                pages=read_pages(doc, self.case.pages), page_count=len(doc), repaired=bool(doc.is_repaired),
                elsewhere=tokens_elsewhere(doc, self.case.pages), marks=self._stored_marks(doc),
                encryption=(doc.metadata or {}).get("encryption"), permissions=int(doc.permissions))
        finally:
            doc.close()

    def _stored_marks(self, doc: Any) -> tuple[Mark, ...]:
        """The watermark list in a saved file."""
        if MARKS_IN_FILE not in doc.embfile_names():
            return ()
        try:
            return tuple(mark_of(entry) for entry in json.loads(doc.embfile_get(MARKS_IN_FILE)))
        except (KeyError, TypeError, ValueError) as exc:
            self._bad("SAVED_MARKS", f"the list stored in the file cannot be read: {type(exc).__name__}")
            return ()

    def _do_tab_detach(self, step: Op) -> Outcome:
        from PySide6.QtCore import QPoint

        controller, session = self.controller, self.model.get_active_session_id()
        windows = self.ctx["secondary_windows"]
        before = list(windows)
        self._product(controller.detach_document_session, session, QPoint(2000, 100))
        self._pump()
        fresh = [w for w in windows if not any(w is old for old in before)]
        if not fresh or fresh[-1]["model"].doc is None:
            return Outcome(refused=self._refusal())
        self.window = fresh[-1]
        self.moved.append(_view_ref(self.window))
        self._adopt()
        return Outcome(applied=True)

    # ------------------------------------------------------------------ the end

    def close(self) -> list[Violation]:
        """Close every window as the user does (discarding), run the app's quit gate, and look for what stays."""
        from controller.worker_registry import get_registry

        self.step = Op("undo")
        self._clear()
        self.ocr.gate.set()
        found = []
        for window in [*list(self.ctx["secondary_windows"]), self.ctx]:
            view = window.get("view")
            if view is not None and view.isVisible():
                view.close()
                self._pump(0.1)
                if view.isVisible():
                    found.append(Violation("CLOSE_REFUSED", "close", self._refusal()))
            view = window = None
        found += self._closed_windows_kept()
        gate = self.ctx["quit_gate"]
        gate.request()
        end = time.monotonic() + 30
        while not gate.done() and time.monotonic() < end:
            self._pump(0.02)
        if not gate.done():
            found.append(Violation("LEAK_WORKERS", "close", f"{len(get_registry().alive())} worker(s) still run"))
        self._pump(0.1)
        threads = [t.name for t in threading.enumerate() if t is not threading.main_thread() and not t.daemon and t.is_alive()]
        if threads:
            found.append(Violation("LEAK_THREADS", "close", ", ".join(threads)[:160]))
        children = winproc.children(os.getpid())
        if children:
            found.append(Violation("LEAK_PROCESSES", "close", ", ".join(children)[:160]))
        for text in dict.fromkeys(self.errors):
            found.append(Violation("ERROR_LOGGED", "close", text))
        return found + self._files_touched("close")

    def _closed_windows_kept(self) -> list[Violation]:
        """Every window a moved tab opened is closed by now: its view, and the model and controller behind it, must go."""
        self.window = self.ctx
        self.late_from = None
        self._pump(0.1)
        gc.collect()
        kept = sum(ref() is not None for ref in self.moved)
        return [Violation("LEAK_WINDOWS", "close", f"{kept} of {len(self.moved)} closed window(s) are still in memory")] if kept else []


# O, U: what the owner's and the user's password are checked against; OE, UE: the file's key under each; Perms: P, sealed.
ENCRYPT_KEYS = ("Filter", "V", "R", "Length", "P", "StmF", "StrF", "CF/StdCF/CFM", "EncryptMetadata", "O", "U", "OE", "UE", "Perms")
ASKS = "asks for a password"


def _digest(path: Path) -> str:
    """Size and hash of a file; empty when it is gone."""
    if not path.is_file():
        return ""
    data = path.read_bytes()
    return f"{len(data)} bytes, {hashlib.sha256(data).hexdigest()[:12]}"


def raw_encryption(path: Path) -> dict[str, str] | None:
    """The entries of the file's encryption dictionary as they are written, no password needed, and whether the file asks
    for one; None = not encrypted."""
    import fitz

    with fitz.open("pdf", path.read_bytes()) as doc:
        if doc.xref_get_key(-1, "Encrypt")[0] == "null":
            return None
        return {ASKS: str(bool(doc.needs_pass)), **{key: doc.xref_get_key(-1, f"Encrypt/{key}")[1] for key in ENCRYPT_KEYS}}


def lock_changes(before: dict[str, str] | None, after: dict[str, str] | None) -> str:
    """What a save changed in the lock of a file, by name (the values belong to a password).  A save changes none of it."""
    if before is None or after is None:
        return "" if before == after else f"{'not ' if before is None else ''}encrypted before, {'not ' if after is None else ''}encrypted now"
    changed = [key for key in before if before[key] != after[key]]
    return f"changed: {', '.join(changed)}" if changed else ""
