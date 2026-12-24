"""Drive one Tier 2R edit on a synthetic page and prove what it painted."""
from __future__ import annotations

from dataclasses import dataclass

import fitz

from model import paragraph_grouping as grouping
from model.page_content_text import content_text
from model.paragraph_evidence import page_evidence
from model.text_block import extract_page_entry
from model.text_commit import retypeset
from model.text_commit.fonts import DocumentFontRegistry
from model.text_commit.page_pass import PagePass, build_page_pass
from model.text_commit.paragraph_source import (
    ParagraphBindTarget,
    ParagraphSource,
    bind_paragraph,
    bind_target,
)
from model.text_commit.patch import apply_patchset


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
    before: PagePass
    after: PagePass
    plan: retypeset.RetypesetPlan
    texts: list[str]


def bind(doc: fitz.Document, starts: str) -> tuple[PagePass, ParagraphSource]:
    registry = DocumentFontRegistry(doc)
    analysis = build_page_pass(doc, doc[0], registry)
    (target,) = [t for t in targets(doc) if t.text.startswith(starts)]
    return analysis, bind_paragraph(doc, doc[0], analysis, target)


def edit(doc: fitz.Document, starts: str, old: str, new: str, caret: int | None = None) -> Edited:
    """Replace ``old`` by ``new`` in the paragraph that begins with ``starts``."""
    others = [t.text for t in targets(doc) if not t.text.startswith(starts)]
    analysis, source = bind(doc, starts)
    text = source.target.text
    assert text.count(old) == 1, (old, text)
    wanted = text.replace(old, new)
    plan = retypeset.plan_retypeset(
        doc, doc[0], DocumentFontRegistry(doc), analysis, source, wanted, caret=caret
    )
    picture = retypeset.raster(doc[0])
    apply_patchset(doc, doc[0], plan.patchset)
    page = doc.reload_page(doc[0])
    assert retypeset.verify_retypeset(analysis, plan, doc, page) is None
    assert retypeset.outside_changed(picture, retypeset.raster(page), plan.band) == 0
    again = [t.text for t in targets(doc)]
    assert wanted in again, (wanted, again)
    assert [t for t in again if t != wanted] == others
    after = build_page_pass(doc, page, DocumentFontRegistry(doc))
    return Edited(source, analysis, after, plan, again)


def line_texts(plan: retypeset.RetypesetPlan) -> list[str]:
    out: dict[int, str] = {}
    for glyph in plan.glyphs:
        out[glyph.line] = out.get(glyph.line, "") + glyph.text
    return [out[number] for number in sorted(out)]
