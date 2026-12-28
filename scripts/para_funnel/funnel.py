"""One case through the product: click, preview, commit, undo, redo, save, reopen - and what stopped it.

The path is the controller's (``on_text_edit_plan_preview_request`` and Apply) without the widgets: model-level evidence, not
UI evidence.  Every case ends in exactly one ``end``:

* ``done`` - A2 committed and every check of every stage passed; ``failed:<stage>`` - A2 committed and a check failed;
* ``unverified:<stage>`` - A2 committed, everything measured is right, and one witness cannot judge;
* ``refused:<reason>`` - A2 refused, no other tier wrote, and the document is untouched;
* ``other_tier`` - a one-show tier answered instead: an edit happened, but not A2's;
* ``changed_on_refusal`` - refused and yet the document differs; ``not_tried:<why>`` - the case never reached an engine;
* ``error:<type>``, and from the parent ``timeout`` / ``crash``.
"""
from __future__ import annotations

import hashlib
import logging
import os
import re
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path

import fitz

from model import ocr_history
from model.edit_commands import EditTextCommand, EditTextResult
from model.pdf_model import PDFModel
from model.pdf_text_edit import derive_paragraph_preview_target, derive_tier0_preview_target
from model.text_commit import tier2r
from model.text_commit.dto import CommitTier, FontResourceAction, TextCommitSettings
from model.text_commit.preview import PlanPreviewRenderer, PlanPreviewRequest, PlanPreviewResult, open_preview_session
from utils.ocr_types import OcrSpan
from scripts.para_funnel import checks
from scripts.para_funnel.edits import compact, edited

LANES = ("on", "ocr", "off")
POPPLER = os.environ.get("PDF_EDITOR_PDFTOPPM", "")  # the variable the project's other Poppler checks read
OCR_NEAR, OCR_FAR = "zqnear", "zqfar"
OCR_MARK = "zq"
STAGES = ("opened", "hit", "text", "target", "preview", "commit", "undo", "redo", "save", "reopen", "second")
_REFUSED = re.compile(r"tier2r (?:refused|candidate refuted on scratch|candidate is gone)[^:=]*(?:: |.*reason=)(\S+)")


class _Reasons(logging.Handler):
    """The engine names a non-final refusal only in its log; the user-facing result replaces it."""

    def __init__(self) -> None:
        super().__init__(logging.DEBUG)
        self.found: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        match = _REFUSED.search(record.getMessage())
        if match:
            self.found.append(match.group(1).split(":")[0])

    def last(self, fallback: str | None) -> str:
        return self.found[-1] if self.found else str(fallback)


def digest(doc: fitz.Document) -> dict[int, str]:
    """Every object of the document, streams included."""
    out = {}
    for xref in range(1, doc.xref_length()):
        try:
            body = doc.xref_object(xref).encode("utf-8", "replace")
            if doc.xref_is_stream(xref):
                body += b"\0" + (doc.xref_stream_raw(xref) or b"")
        except (RuntimeError, ValueError, fitz.mupdf.FzErrorBase) as exc:
            body = type(exc).__name__.encode()
        out[xref] = hashlib.blake2b(body, digest_size=12).hexdigest()
    return out


def _changed(before: dict[int, str], after: dict[int, str]) -> int:
    """Objects that differ; the freed number a taken-back object leaves behind (``null``) is not a difference."""
    empty = hashlib.blake2b(b"null", digest_size=12).hexdigest()
    return sum(before.get(x, empty) != after.get(x, empty) for x in before.keys() | after.keys())


@dataclass
class State:
    """The document before the edit, for "nothing changed"."""

    picture: checks.Picture
    objects: dict[int, str]
    streams: list[bytes]
    ocr: list[int] | None


def _streams(doc: fitz.Document, number: int) -> list[bytes]:
    return [doc.xref_stream(x) or b"" for x in doc[number].get_contents()]


class Case:
    def __init__(self, path: Path, case: dict, work: Path) -> None:
        self.case, self.work, self.path = case, work, path
        self.number = int(case["page"])
        self.lane = case["lane"]
        self.record: dict = {"stages": [], "ms": {}}
        self.reasons = _Reasons()
        self.ignore = OCR_MARK if self.lane == "ocr" else ""

    # -- driving --------------------------------------------------------------------------------------------------------
    def run(self) -> dict:
        logger = logging.getLogger("model")
        level = logger.level
        logger.setLevel(logging.INFO)
        logger.addHandler(self.reasons)
        model = PDFModel(text_commit_settings=TextCommitSettings(preview="plan", paragraph_grouping=self.lane != "off"))
        try:
            self.record["end"] = self._drive(model)
        except Exception as exc:  # the stage list says where; the text of an exception may quote the document
            self.record["end"] = f"error:{type(exc).__name__}"
        finally:
            logger.removeHandler(self.reasons)
            logger.setLevel(level)
            model.close()
        return self.record

    def _pass(self, stage: str) -> None:
        self.record["stages"].append(stage)

    def _picture(self, doc: fitz.Document) -> checks.Picture:
        return checks.picture(doc[self.number], self.ignore)

    def _ocr_words(self, doc: fitz.Document) -> list[int] | None:
        return [len(doc[self.number].search_for(word)) for word in (OCR_NEAR, OCR_FAR)] if self.lane == "ocr" else None

    def _ocr_seen(self, stage: str, doc: fitz.Document) -> None:
        if (words := self._ocr_words(doc)) is not None:
            self.record.setdefault("ocr", {})[stage] = words

    def _state(self, doc: fitz.Document) -> State:
        return State(self._picture(doc), digest(doc), _streams(doc, self.number), self._ocr_words(doc))

    def _touched(self, before: State, doc: fitz.Document) -> bool:
        """Did anything change?  A refused commit takes the OCR layer off and puts it back under new object numbers, so
        on a page that has one the page itself is compared: picture, streams and the recognised words."""
        if self.lane != "ocr":
            return _changed(before.objects, digest(doc)) > 0
        picture, rest = self._picture(doc), (_streams(doc, self.number), self._ocr_words(doc))
        return bool(checks.same_page(before.picture, picture)) or (before.streams, before.ocr) != rest

    def _drive(self, model: PDFModel) -> str:
        model.open_pdf(str(self.path))
        self._pass("opened")
        doc = model.doc
        self.record["rotated"] = doc[self.number].rotation != 0
        model.set_text_target_mode("paragraph")
        model.ensure_page_index_built(self.number + 1)
        point = fitz.Point(self.case["x"], self.case["y"])
        hit = model.get_text_info_at_point(self.number + 1, point)
        if hit is None:
            return "not_tried:nothing_hit"
        if self.lane == "ocr":
            self._plant_ocr(model, fitz.Rect(hit.target_bbox))
            model.ensure_page_index_built(self.number + 1)
            hit = model.get_text_info_at_point(self.number + 1, point)
            if hit is None or OCR_MARK in hit.target_text:
                return "not_tried:ocr_text_hit"
            self._ocr_seen("planted", doc)
        self._pass("hit")
        old = hit.target_text
        self.record["chars"], self.record["text_sha"] = len(compact(old)), hashlib.sha256(old.encode("utf-8", "replace")).hexdigest()[:12]
        new = edited(old, self.case["kind"], self.case["sha"])
        if new is None or compact(new) == compact(old):
            return "not_tried:no_edit_for_text"
        self._pass("text")

        where = dict(
            page_num=self.number + 1, rect=fitz.Rect(hit.target_bbox), original_text=old, target_span_id=hit.target_span_id,
            target_mode="paragraph", source_ref=hit.source_ref,
        )
        single = derive_tier0_preview_target(model, **where)
        paragraph = derive_paragraph_preview_target(model, **where) if self.lane != "off" else None
        runs = self._runs(model, hit)
        self.record["lines"] = len({round(y, 1) for _x0, _x1, y in runs[0]})
        state = self._state(doc)
        before = state.picture
        self.edges = checks.path_edges(doc[self.number])
        if single is None and paragraph is None:
            return self._refused(model, hit, new, state, "target_none")
        if paragraph is not None or self.lane == "off":
            self._pass("target")

        began = time.perf_counter()
        shown = self._preview(model, hit, new, single, paragraph)
        self.record["ms"]["preview"] = round((time.perf_counter() - began) * 1000)
        if shown is None:
            return self._refused(model, hit, new, state, "snapshot_unavailable")
        self.record["shift_offered"] = shown.shift_token is not None
        if self._touched(state, doc):
            return "failed:preview_wrote"
        if shown.plan_token is None:
            return self._refused(model, hit, new, state, self.reasons.last(shown.reject_reason))
        ours = tier2r.is_token(shown.plan_token)
        if ours:
            self._pass("preview")
        else:
            self.record["a2_said"] = self.reasons.last("not_asked" if paragraph is None else shown.reject_reason)
            model.cache_verified_candidate(shown.plan_token, shown.prepared)

        command = self._command(model, hit, new, shown.plan_token)
        began = time.perf_counter()
        model.command_manager.execute(command)
        self.record["ms"]["commit"] = round((time.perf_counter() - began) * 1000)
        self.record["result"] = command.result.name
        outcome = command.outcome
        if command.result is not EditTextResult.SUCCESS or outcome is None:
            self.record["reason"] = self.reasons.last(getattr(model.last_commit_outcome, "degraded_reason", None))
            return "changed_on_refusal" if self._touched(state, doc) else f"refused:commit:{self.record['reason']}"
        self.record["tier"] = outcome.tier.name if outcome.tier else None
        if outcome.tier is not CommitTier.TIER2R_PARAGRAPH_RESET:
            undone = bool(model.command_manager.undo()) and not checks.same_page(before, self._picture(doc))
            self.record["other_undone"] = undone
            return "other_tier"
        self.record["donor"] = any(f.action is FontResourceAction.VALIDATED_FACE_EMBEDDED for f in outcome.font_outcomes)
        return self._prove(model, hit, old, new, runs, state, shown)

    # -- the steps ------------------------------------------------------------------------------------------------------
    def _plant_ocr(self, model: PDFModel, near: fitz.Rect) -> None:
        """Two recognised words: one over the first line of the paragraph, one in a corner away from it."""
        page = model.doc[self.number].rect
        top = page.y0 + 4 if near.y0 > page.y0 + 40 else page.y1 - 16
        spans = [
            OcrSpan(bbox=(near.x0, near.y0, near.x0 + 60, near.y0 + 10), text=OCR_NEAR, confidence=0.99),
            OcrSpan(bbox=(page.x0 + 6, top, page.x0 + 60, top + 10), text=OCR_FAR, confidence=0.99),
        ]
        model.submit_ocr_page(self.number + 1, spans)

    def _runs(self, model: PDFModel, hit: object) -> tuple[list[tuple[float, float, float]], list[checks.Box]]:
        manager = model.block_manager
        paragraph = manager.find_paragraph_for_run(self.number, hit.target_span_id)  # type: ignore[attr-defined]
        found = [manager.find_run_by_id(self.number, r) for r in (paragraph.run_ids if paragraph else ())]
        known = [r for r in found if r is not None]
        return (
            [(float(r.bbox.x0), float(r.bbox.x1), float(r.origin.y)) for r in known],
            [(float(r.bbox.x0), float(r.bbox.y0), float(r.bbox.x1), float(r.bbox.y1)) for r in known],
        )

    def _preview(self, model: PDFModel, hit, new: str, single, paragraph) -> PlanPreviewResult | None:
        with ocr_history.preview_source(model, self.number) as (source, serialize):
            session = open_preview_session(source, self.number, "case", password=model.password, max_tier=1, serialize=serialize)
        if session is None:
            return None
        renderer = PlanPreviewRenderer(session)
        try:
            return renderer.render(PlanPreviewRequest(
                session_key="case", generation=1, target_text=single.text if single else paragraph.text,
                replacement_text=single.replacement_for(new) if single else new, expected_origin=single.origin if single else None,
                target_bbox=single.bbox if single else None, clip_rect=tuple(hit.target_bbox), render_scale=2.0,
                whitespace_reconstructed=bool(single and single.whitespace_reconstructed), paragraph=paragraph,
                paragraph_text=new if paragraph else "", paragraph_only=single is None,
            ))
        finally:
            renderer.close()

    def _command(self, model: PDFModel, hit, new: str, token: str | None) -> EditTextCommand:
        return EditTextCommand(
            model=model, page_num=self.number + 1, rect=hit.target_bbox, new_text=new, font=hit.font, size=hit.size, color=hit.color,
            original_text=hit.target_text, vertical_shift_left=True, page_snapshot_bytes=model._capture_page_snapshot(self.number),
            old_block_id=None, old_block_text=None, target_span_id=hit.target_span_id, target_mode="paragraph", plan_token=token,
            requires_preview_token=token is not None, source_ref=hit.source_ref,
        )

    def _refused(self, model: PDFModel, hit, new: str, state: State, reason: str) -> str:
        """No token: Apply has nothing to commit.  The commit is asked anyway, without one, and must refuse as well."""
        self.record["reason"] = reason
        command = self._command(model, hit, new, None)
        model.command_manager.execute(command)
        self.record["result"] = command.result.name
        if command.result is EditTextResult.SUCCESS:
            self.record["tier"] = command.outcome.tier.name if command.outcome and command.outcome.tier else None
            return "preview_and_commit_disagree"
        self.record["commit_reason"] = getattr(model.last_commit_outcome, "degraded_reason", None)
        return "changed_on_refusal" if self._touched(state, model.doc) else f"refused:{reason}"

    def _prove(self, model: PDFModel, hit, old: str, new: str, runs, state: State, shown) -> str:
        before = state.picture
        doc, history, facts = model.doc, model.command_manager, self.record.setdefault("facts", {})
        done, streams = self._picture(doc), _streams(doc, self.number)
        self._ocr_seen("committed", doc)
        with fitz.open(self.path) as source:
            failed, facts["commit"] = checks.compare(
                before, done, old, new, *runs, pages=(source[self.number], doc[self.number]), edges=self.edges
            )
        clip = fitz.Rect(shown.clip_rect)
        live = doc[self.number].get_pixmap(matrix=fitz.Matrix(2, 2), clip=clip)
        if live.samples != fitz.Pixmap(shown.png_bytes).samples:
            failed.append("preview_differs")
        again = model.get_text_info_at_point(self.number + 1, fitz.Point(runs[1][0][0] + 1.0, runs[0][0][2] - 1.0))
        facts["regrouped_same"] = bool(again) and compact(again.target_text) == compact(new)
        if failed:
            self.record["failed"] = failed
            return "failed:commit"
        self._pass("commit")

        undone = history.undo()
        self._ocr_seen("undone", doc)
        failed = checks.same_page(before, self._picture(doc)) + ([] if _streams(doc, self.number) == state.streams else ["bytes"])
        facts["undo_objects"] = _changed(state.objects, digest(doc))
        if not undone or failed:
            self.record["failed"] = failed or ["undo_refused"]
            return "failed:undo"
        self._pass("undo")
        redone = history.redo()
        self._ocr_seen("redone", doc)
        failed = checks.same_page(done, self._picture(doc)) + ([] if _streams(doc, self.number) == streams else ["bytes"])
        if not redone or failed:
            self.record["failed"] = failed or ["redo_refused"]
            return "failed:redo"
        self._pass("redo")

        target = self.work / "saved.pdf"
        model.save_as(str(target))
        self._pass("save")
        with fitz.open(target) as saved:
            failed = checks.same_page(done, self._picture(saved))
            self._ocr_seen("reopened", saved)
            facts["control"] = self._control(before)
        if failed:
            self.record["failed"] = failed
            return "failed:reopen"
        self._pass("reopen")
        if not POPPLER:
            return "done"
        _still, removed, added = checks.split_marks(before.marks, done.marks)
        verdict = facts["poppler"] = self._second_renderer(target, runs[1], [m.box for m in removed], [m.box for m in added])
        if verdict["said"] == "same":
            self._pass("second")
            return "done"
        return f"unverified:second_{verdict['said']}" if verdict["said"] == "blind" else f"failed:second_{verdict['said']}"

    def _poppler(self, name: str, source: Path) -> fitz.Pixmap:
        command = [POPPLER, "-r", "144", "-cropbox", "-singlefile", "-f", str(self.number + 1), "-l", str(self.number + 1)]
        subprocess.run([*command, str(source), str(self.work / name)], check=True, capture_output=True, timeout=60)
        return fitz.Pixmap(str(self.work / f"{name}.ppm"))

    def _second_renderer(self, saved: Path, old: list[checks.Box], removed: list[checks.Box], added: list[checks.Box]) -> dict:
        """Poppler on the source against Poppler on the saved file.

        ``blind``: Poppler paints nothing where the old text stands, so it cannot judge.  When pixels away from the paragraph
        differ, the source is also saved WITHOUT the edit and becomes the base: what the save alone changes is not the
        edit's (``by_save``).  ``quarter_pixel``: Poppler places glyphs in steps of a quarter pixel, and a step of 64 of 255
        is one of them; it is still a difference.
        """
        before, after = self._poppler("a", self.path), self._poppler("b", saved)
        if removed and checks.is_blank(before, removed) and checks.is_blank(after, added):
            return {"said": "blind"}
        out: dict = {}
        pixels, step = checks.outside_difference(before, after, [*old, *added])
        if pixels:
            plain = PDFModel()
            try:
                plain.open_pdf(str(self.path))
                plain.save_as(str(self.work / "plain.pdf"))
            finally:
                plain.close()
            out["by_save"] = pixels
            before = self._poppler("c", self.work / "plain.pdf")
            pixels, step = checks.outside_difference(before, after, [*old, *added])
        out.update(outside_px=pixels, step=step)
        if pixels:
            out["said"] = "quarter_pixel" if step <= 64 else "outside_changed"
        else:
            out["said"] = "same" if before.samples_mv != after.samples_mv else "nothing_painted"
        return out

    def _control(self, before: checks.Picture) -> list[str]:
        """The untouched source rendered again: anything here is noise of the renderer, not of the edit."""
        with fitz.open(self.path) as source:
            return checks.same_page(before, self._picture(source))


def run_case(path: Path, case: dict, work: Path) -> dict:
    fitz.TOOLS.mupdf_display_errors(False)
    fitz.TOOLS.mupdf_display_warnings(False)
    return Case(path, case, work).run()


def run_locked(path: Path, _case: dict, _work: Path) -> dict:
    """A file that needs a password this run does not have: opening is refused and nothing of it is read or written."""
    fitz.TOOLS.mupdf_display_errors(False)
    model = PDFModel(text_commit_settings=TextCommitSettings(preview="plan", paragraph_grouping=True))
    try:
        model.open_pdf(str(path))
    except Exception as exc:
        return {"end": "refused:password", "stages": [], "error": type(exc).__name__, "left_open": model.doc is not None}
    finally:
        model.close()
    return {"end": "opened_without_password", "stages": ["opened"]}
