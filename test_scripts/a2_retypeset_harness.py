"""Drive one Tier 2R edit on a synthetic page and prove what it painted, on
the document itself or through the model."""
from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

import fitz

from model import paragraph_grouping as grouping
from model.edit_commands import EditTextCommand
from model.page_content_text import content_text
from model.paragraph_evidence import page_evidence
from model.pdf_model import PDFModel
from model.pdf_text_edit import derive_paragraph_preview_target, derive_tier0_preview_target
from model.text_block import extract_page_entry
from model.text_commit import retypeset
from model.text_commit.dto import TextCommitSettings
from model.text_commit.fonts import DocumentFontRegistry
from model.text_commit.page_pass import PagePass, build_page_pass
from model.text_commit.paragraph_source import (
    ParagraphBindTarget,
    ParagraphSource,
    bind_paragraph,
    bind_target,
)
from model.text_commit.patch import apply_patchset
from model.text_commit.preview import (
    PlanPreviewRenderer,
    PlanPreviewRequest,
    open_preview_session,
)
from test_scripts import a2_paragraph_fixtures as fx
from test_scripts.a2_paragraph_fixtures import index_of

ON = TextCommitSettings(paragraph_grouping=True)


def targets(doc: fitz.Document) -> list[ParagraphBindTarget]:
    """Every paragraph of page 1 as grouping sees it."""
    page = doc[0]
    entry = extract_page_entry(0, page)
    raw = content_text(page, "rawdict", flags=0)["blocks"]
    found = grouping.regroup(list(entry.paragraphs), entry.spans, page_evidence(page, raw))
    by_id = {span.span_id: span for span in entry.spans}
    lines = [
        grouping.visual_lines([by_id[r] for r in p.run_ids]) if p.rotation == 0 else []
        for p in found
    ]
    everything = [line for own in lines for line in own]
    out = []
    for paragraph, own in zip(found, lines):
        if not own:
            continue
        marker = grouping.list_marker(own[0])
        out.append(
            bind_target(
                0, paragraph.text, own, label_end=marker[1] if marker else None,
                column_right=grouping.column_measure(own[0], everything),
                column_starts=[
                    other[1].x0 for other in lines if other is not own and len(other) > 2
                ],
            )
        )
    return out


@dataclass
class Edited:
    source: ParagraphSource
    after: PagePass
    plan: retypeset.RetypesetPlan


def bind(
    doc: fitz.Document, starts: str, found: list[ParagraphBindTarget] | None = None
) -> tuple[PagePass, ParagraphSource]:
    """``found``: the page's :func:`targets`, when the caller already has them."""
    registry = DocumentFontRegistry(doc)
    analysis = build_page_pass(doc, doc[0], registry)
    (target,) = [t for t in found or targets(doc) if t.text.startswith(starts)]
    return analysis, bind_paragraph(doc, doc[0], analysis, target)


def commit(doc: fitz.Document, analysis: PagePass, plan: retypeset.RetypesetPlan) -> fitz.Page:
    """Apply ``plan``, prove it, and give back the page as it is now."""
    picture = retypeset.raster(doc[0])
    apply_patchset(doc, doc[0], plan.patchset)
    page = doc.reload_page(doc[0])
    assert retypeset.verify_retypeset(analysis, plan, doc, page) is None
    assert retypeset.outside_changed(picture, retypeset.raster(page), plan.band) == 0
    return page


def edit(doc: fitz.Document, starts: str, old: str, new: str, caret: int | None = None) -> Edited:
    """Replace ``old`` by ``new`` in the paragraph that begins with ``starts``."""
    found = targets(doc)
    others = [t.text for t in found if not t.text.startswith(starts)]
    analysis, source = bind(doc, starts, found)
    text = source.target.text
    assert text.count(old) == 1, (old, text)
    wanted = text.replace(old, new)
    plan = retypeset.plan_retypeset(
        doc, doc[0], DocumentFontRegistry(doc), analysis, source, wanted, caret=caret
    )
    page = commit(doc, analysis, plan)
    again = [t.text for t in targets(doc)]
    assert wanted in again, (wanted, again)
    assert [t for t in again if t != wanted] == others
    return Edited(source, build_page_pass(doc, page, DocumentFontRegistry(doc)), plan)


def line_texts(plan: retypeset.RetypesetPlan) -> list[str]:
    out: dict[int, str] = {}
    for glyph in plan.glyphs:
        out[glyph.line] = out.get(glyph.line, "") + glyph.text
    return [out[number] for number in sorted(out)]


# ------------------------------------------------------------- through the model


def _open(
    tmp_path: Path,
    spec: fx.PageSpec | None = None,
    shape: str = "acrobat",
    settings: TextCommitSettings = ON,
    change: Callable[[fitz.Document], None] | None = None,
    **save,
) -> PDFModel:
    """``spec`` (default: the list page) as an opened file with page 1 indexed.

    ``change`` edits the document before it is saved.  ``save``: encryption
    options, with "x" as the password.
    """
    path = tmp_path / "page.pdf"
    with fx.build(spec or fx.list_page(), shape) as doc:
        if change is not None:
            change(doc)
        doc.save(str(path), **save)
    model = PDFModel(text_commit_settings=settings)
    model.open_pdf(str(path), **({"password": "x"} if save else {}))
    model.ensure_page_index_built(1)
    return model


def _hit(model: PDFModel, starts: str = "1."):
    (paragraph,) = [
        p for p in index_of(model).get_paragraphs(0) if p.text.startswith(starts)
    ]
    run = model.block_manager.find_run_by_id(0, paragraph.run_ids[-1])
    box = fitz.Rect(run.bbox)
    hit = model.get_text_info_at_point(
        1, fitz.Point((box.x0 + box.x1) / 2, (box.y0 + box.y1) / 2)
    )
    assert hit is not None
    return hit, paragraph


def _command(model: PDFModel, new_text: str, starts: str = "1.", **extra) -> EditTextCommand:
    hit, paragraph = _hit(model, starts)
    return EditTextCommand(
        model=model, page_num=1, rect=hit.target_bbox, new_text=new_text, font=hit.font,
        size=hit.size, color=hit.color, original_text=hit.target_text, vertical_shift_left=True,
        page_snapshot_bytes=model._capture_page_snapshot(0),
        old_block_id=None, old_block_text=None,
        target_span_id=hit.target_span_id, target_mode="paragraph", **extra,
    )


def _streams(model: PDFModel) -> list[bytes]:
    return [model.doc.xref_stream(x) for x in model.doc[0].get_contents()]


def _objects(model: PDFModel) -> list[tuple[str, bytes | None]]:
    doc = model.doc
    return [
        (doc.xref_object(x), doc.xref_stream_raw(x) if doc.xref_is_stream(x) else None)
        for x in range(1, doc.xref_length())
    ]


def _preview(
    model: PDFModel, new_text: str, starts: str = "1.", *, paragraph: bool = True, single_target: bool = True,
    earlier: Sequence[str] = (),
):
    """What the window asks for one keystroke; ``paragraph=False``: as with the flag off.

    ``earlier``: the keystrokes before it, in the same editor.
    """
    hit, _paragraph = _hit(model, starts)
    where = dict(
        page_num=1, rect=hit.target_bbox, original_text=hit.target_text,
        target_span_id=hit.target_span_id, target_mode="paragraph",
    )
    target = derive_paragraph_preview_target(model, **where) if paragraph else None
    single = derive_tier0_preview_target(model, **where) if single_target else None
    assert (target if paragraph else single) is not None
    session = open_preview_session(
        model.doc, 0, "a2", password=model.password, serialize=model.serialize_document_bytes
    )
    renderer = PlanPreviewRenderer(session)
    try:
        for generation, text in enumerate((*earlier, new_text), 1):
            shown = renderer.render(
                PlanPreviewRequest(
                    session_key="a2", generation=generation,
                    target_text=single.text if single else target.text,
                    replacement_text=single.replacement_for(text) if single else text,
                    expected_origin=single.origin if single else None,
                    target_bbox=single.bbox if single else None,
                    clip_rect=tuple(hit.target_bbox), render_scale=2.0, paragraph=target,
                    paragraph_text=text, paragraph_only=single is None,
                )
            )
        return shown
    finally:
        renderer.close()


def _wait(until: Callable[[], object], seconds: float = 20.0) -> bool:
    """Let the window work until ``until()`` holds, in steps, not by the clock."""
    from PySide6.QtTest import QTest

    for _ in range(int(seconds * 100)):
        if until():
            return True
        QTest.qWait(10)
    return bool(until())
