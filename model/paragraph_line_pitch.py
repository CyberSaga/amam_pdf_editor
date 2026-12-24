"""Line spacing of indexed paragraphs through Tier 2R (Qt-free).

A multiple is measured against the line height the paragraph's own fonts ask
for (``hhea``: ascender - descender + line gap), as word processors do; a font
that does not say counts 1.2 em.
"""
from __future__ import annotations

import logging
import statistics
from collections.abc import Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING

import fitz

from model.edit_commands import EditTextResult
from model.pdf_object_ops import textbox_page_words
from model.text_block_parsing import EditableParagraph
from model.text_commit import tier2r
from model.text_commit.dto import CommitOutcome, CommitStatus, RejectReason
from model.text_commit.paragraph_source import ParagraphBindTarget
from model.text_commit.same_face import read_face

if TYPE_CHECKING:
    from model.pdf_model import PDFModel

logger = logging.getLogger(__name__)

_DEFAULT_LINE_HEIGHT = 1.2
_SAME_PITCH = 0.05
_SAME_START_PT = 1.0


@dataclass(frozen=True)
class LineSpacing:
    """What the paragraph is set to now."""

    pitch: float
    single: float  # points of a line at multiple 1.0
    #: Paragraphs of the same level around it that share its spacing.
    connected: tuple[ParagraphBindTarget, ...]
    target: ParagraphBindTarget

    @property
    def multiple(self) -> float:
        return self.pitch / self.single


def line_spacing(model: PDFModel, page_num: int, run_id: str) -> LineSpacing | None:
    """The spacing of the paragraph ``run_id`` belongs to; ``None`` when Tier 2R
    is off, the run is unknown, or the paragraph has a single line."""
    if not model.text_commit_settings.paragraph_grouping or model.doc is None:
        return None
    page_idx = page_num - 1
    if not 0 <= page_idx < len(model.doc):
        return None
    model.ensure_page_index_built(page_num)
    manager = model.block_manager
    paragraph = manager.find_paragraph_for_run(page_idx, run_id)
    if paragraph is None:
        return None
    paragraphs, runs = manager.get_paragraphs(page_idx), manager.get_runs(page_idx)

    def target(of: EditableParagraph) -> ParagraphBindTarget | None:
        return tier2r.paragraph_target(page_idx, of, paragraphs, runs)

    own = target(paragraph)
    if own is None or len(own.lines) < 2:
        return None
    column = [t for t in map(target, paragraphs) if t is not None and _one_column(own, t)]
    column.sort(key=lambda t: t.lines[0].baseline)
    at = column.index(own)
    first = last = at
    while first > 0 and _same_level(own, column[first - 1]):
        first -= 1
    while last + 1 < len(column) and _same_level(own, column[last + 1]):
        last += 1
    return LineSpacing(
        pitch=_pitch(own),
        single=_single(model, page_idx, paragraph),
        connected=tuple(column[first : last + 1]),
        target=own,
    )


def set_line_spacing(
    model: PDFModel, page_num: int, run_id: str, multiple: float, *, connected: bool
) -> EditTextResult:
    """Set the paragraph (and its connected ones) to ``multiple`` lines."""
    model.last_commit_outcome = None
    now = line_spacing(model, page_num, run_id)
    if now is None:
        return EditTextResult.TARGET_SPAN_NOT_FOUND
    if textbox_page_words(model, page_num):
        # A text box of ours keeps its own record of where its words are.
        return _refused(model, "textbox_on_page")
    targets = now.connected if connected else (now.target,)
    page_idx = page_num - 1
    engine = model.get_tiered_commit_engine()
    doc: fitz.Document = model.doc
    answer = tier2r.commit_line_pitch(
        doc, doc[page_idx], targets, multiple * now.single,
        snapshot=engine.scratch_copy,
    )
    if isinstance(answer, tier2r.Refusal):
        logger.info("line spacing refused page=%s reason=%s", page_num, answer.reason)
        if answer.reason == RejectReason.NO_CHANGE:
            return EditTextResult.NO_CHANGE
        return _refused(
            model,
            RejectReason.LINE_PITCH_DOES_NOT_FIT
            if answer.reason == RejectReason.REFLOW_DOES_NOT_FIT
            else answer.reason,
        )
    engine.registry.bump_generation()
    model.block_manager.rebuild_page(page_idx, doc)
    model.fidelity_protected_pages.add(page_idx)
    model.edit_count += 1
    model.last_commit_outcome = answer
    return EditTextResult.SUCCESS


def _refused(model: PDFModel, reason: str) -> EditTextResult:
    model.last_commit_outcome = CommitOutcome(
        status=CommitStatus.REJECTED, tier=None, fallback_chain=(f"tier2r:{reason}",),
        warnings=(), font_outcomes=(), verified_properties=(), degraded_reason=reason,
        allows_external_reflow=False,
    )
    return EditTextResult.REJECTED


def _pitch(target: ParagraphBindTarget) -> float:
    ys = [line.baseline for line in target.lines]
    return statistics.median(b - a for a, b in zip(ys, ys[1:]))


def _continuation(target: ParagraphBindTarget) -> float:
    return target.lines[-1].box[0]


def _one_column(own: ParagraphBindTarget, other: ParagraphBindTarget) -> bool:
    left, right = _span(own.lines), _span(other.lines)
    return min(left[1], right[1]) > max(left[0], right[0])


def _span(lines: Sequence[object]) -> tuple[float, float]:
    boxes = [line.box for line in lines]  # type: ignore[attr-defined]
    return min(b[0] for b in boxes), max(b[2] for b in boxes)


def _height(target: ParagraphBindTarget) -> float:
    return statistics.median(line.box[3] - line.box[1] for line in target.lines)


def _same_level(own: ParagraphBindTarget, other: ParagraphBindTarget) -> bool:
    """A paragraph whose lines start where ours do, in the same size.

    One of a single line has no pitch to compare; it belongs when it carries a
    label at the same place (an item of the same list).
    """
    if abs(_height(own) - _height(other)) > _SAME_PITCH * _height(own):
        return False
    if len(other.lines) > 1:
        return (
            abs(_pitch(own) - _pitch(other)) <= _SAME_PITCH * _pitch(own)
            and abs(_continuation(own) - _continuation(other)) <= _SAME_START_PT
        )
    if own.label_end is None or other.label_end is None:
        return False
    return (
        abs(own.lines[0].box[0] - other.lines[0].box[0]) <= _SAME_START_PT
        and abs(own.label_end - other.label_end) <= _SAME_START_PT
    )


def _single(model: PDFModel, page_idx: int, paragraph: EditableParagraph) -> float:
    """Height of one line: the tallest the paragraph's own fonts ask for."""
    doc: fitz.Document = model.doc
    page: fitz.Page = doc[page_idx]
    capabilities = model.get_tiered_commit_engine().registry.page_capabilities(page)
    size, names = 0.0, set()
    for run_id in paragraph.run_ids:
        run = model.block_manager.find_run_by_id(page_idx, run_id)
        if run is not None and run.text.strip():
            size = max(size, float(run.size))
            names.add(run.font.split("+")[-1])
    heights = []
    for capability in capabilities.values():
        if capability.basefont.split("+")[-1].lstrip("/") in names:
            program = read_face(doc, capability)
            height = program.line_height if program is not None else None
            if height:
                heights.append(height)
    return (max(heights) if heights else _DEFAULT_LINE_HEIGHT) * size
