"""Same page, four groupings: the product with the flag off, with it on, A2 without its tag input, and U5's prototype.

The unit is a pair of neighbouring lines, chosen from MuPDF's lines alone, so no grouping under test decides what is
counted.  Truth exists only on tagged pages: two lines are "same" when U5's own reader (``layout_census.tags``) gives them
one owner element, "diff" when it gives them different ones.  A2 READS those tags, so its flag-on answer on a tagged page is
no independent proof; ``blind`` (A2 with the tag provider removed) is the one that may be scored.  Without tags only
agreement between the views is reported.
"""
from __future__ import annotations

import time
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

import fitz

from model import paragraph_grouping
from model.page_content_text import content_text
from model.paragraph_evidence import page_evidence
from model.text_block import PageIndexEntry, extract_page_entry
from model.text_block_parsing import EditableSpan
from scripts.layout_census.bodies import attach_replay, scan_streams
from scripts.layout_census.grouping import PageLines, regroup
from scripts.layout_census.lines import Line
from scripts.layout_census.measure import _Document, _PageMeasure
from model.text_commit import marked_content as mc
from model.text_commit.inspect import read_page_streams
from model.text_commit.replay import DEFAULT_MAX_REPLAY_BYTES, replay_page_streams

VIEWS = ("off", "on", "blind", "u5")
MAX_UNITS = 1500


@dataclass(frozen=True)
class Unit:
    """One MuPDF line, or one cell of it when today's index splits the line."""

    first: EditableSpan
    x0: float
    x1: float
    baseline: float
    size: float
    chars: int


def units(entry: PageIndexEntry) -> list[Unit]:
    members: dict[tuple[int, int, str], list[EditableSpan]] = {}
    for run in entry.spans:
        if run.rotation == 0 and run.text.strip() and run.span_id in entry.run_map:
            members.setdefault((run.block_idx, run.line_idx, entry.run_map[run.span_id]), []).append(run)
    out = []
    for runs in members.values():
        first = min(runs, key=lambda r: r.bbox.x0)
        big = max(runs, key=lambda r: (len(r.text.strip()), r.size))
        out.append(Unit(first, first.bbox.x0, max(r.bbox.x1 for r in runs), big.origin.y, big.size, sum(len(r.text.strip()) for r in runs)))
    return out


def neighbour_pairs(found: list[Unit]) -> list[tuple[Unit, Unit]]:
    """``(line, the nearest line under it)``: overlapping by half, within 2.5 type sizes, of comparable size."""
    out = []
    ordered = sorted(found, key=lambda u: u.baseline)
    for at, upper in enumerate(ordered):
        for lower in ordered[at + 1 :]:
            step = lower.baseline - upper.baseline
            if step >= 2.5 * max(upper.size, 1.0) and step >= 2.5 * lower.size:
                break
            narrow = min(upper.x1 - upper.x0, lower.x1 - lower.x0)
            overlap = min(upper.x1, lower.x1) - max(upper.x0, lower.x0)
            if step <= 0.3 * upper.size or narrow <= 0 or overlap < 0.5 * narrow:
                continue
            if min(upper.size, lower.size) >= 0.85 * max(upper.size, lower.size):
                out.append((upper, lower))
            break
    return out


class _Prototype(_PageMeasure):
    """U5's prototype on one page, its groups and owner sets kept instead of counted."""

    def groups(self) -> tuple[list[tuple[Line, int]], bool] | None:
        streams = read_page_streams(self.doc, self.page)
        if sum(len(data) for _xref, data in streams) > DEFAULT_MAX_REPLAY_BYTES:
            return None
        today, frozen = self._today_lines()
        lines = [line for group in today.values() for line in group]
        replay = replay_page_streams(streams)
        self.shows = {show.seq: show for show in replay.shows}
        self.refs = attach_replay(scan_streams(streams), replay)
        self.wrapper_class = mc.classify_wrappers(self.doc, self.page, replay)
        self.replay = replay
        self._join_shows(lines, replay)
        self._attach_owners(lines)
        made = regroup(PageLines(lines), today, frozen, owners=True, barrier=self._drawing_between()).groups
        return [(line, number) for number, group in enumerate(made) for line in group.lines], bool(self.record["page_tagged"])


def _line_at(lines: list[tuple[Line, int]], unit: Unit) -> tuple[Line, int] | None:
    near = [
        item for item in lines
        if abs(item[0].y - unit.baseline) <= 0.35 * unit.size and item[0].x0 - 1.0 <= unit.x0 <= item[0].x1
    ]
    return min(near, key=lambda item: (abs(item[0].y - unit.baseline), unit.x0 - item[0].x0), default=None)


def compare_page(doc: fitz.Document, prototype: _Document, number: int) -> dict:
    """Counts of one page.  ``prototype`` wraps a second handle: the census clears /Rotate on its own."""
    page = doc[number]
    began = time.perf_counter()
    off = extract_page_entry(number, page)
    middle = time.perf_counter()
    on = extract_page_entry(number, page, paragraph_grouping=True)
    spent = time.perf_counter() - middle
    record: dict = {"p": number, "status": "ok", "ms_off": round((middle - began) * 1000), "ms_on": round(spent * 1000), "rotated": page.rotation != 0}
    for field in ("blocks", "spans", "plain_lines", "fallback_rows"):
        if getattr(off, field) != getattr(on, field):
            record["status"] = f"flag_changed:{field}"
            return record
    record["paras_off"], record["paras_on"] = len(off.paragraphs), len(on.paragraphs)
    record["same_partition"] = {frozenset(p.run_ids) for p in off.paragraphs} == {frozenset(p.run_ids) for p in on.paragraphs}
    found = units(off)
    record["lines"] = len(found)
    if not found or len(found) > MAX_UNITS:
        record["status"] = "too_many_lines" if found else "no_horizontal_text"
        return record
    evidence = page_evidence(page, content_text(page, "rawdict", flags=0).get("blocks", []))
    blind = paragraph_grouping.regroup(
        list(off.paragraphs), off.spans, paragraph_grouping.PageEvidence(evidence.line_text, None, evidence.drawings)
    )
    views = {"off": off.run_map, "on": on.run_map, "blind": {r: p.paragraph_id for p in blind for r in p.run_ids}}
    made = _Prototype(prototype, number).groups()
    record["tagged"] = bool(made and made[1])
    pairs = neighbour_pairs(found)
    record["pairs"] = len(pairs)
    agree: Counter[str] = Counter()
    truth: Counter[str] = Counter()
    for upper, lower in pairs:
        answer = {name: of[upper.first.span_id] == of[lower.first.span_id] for name, of in views.items()}
        above = _line_at(made[0], upper) if made else None
        below = _line_at(made[0], lower) if made else None
        if above and below:
            answer["u5"] = above[1] == below[1]
        agree["".join("-" if view not in answer else str(int(answer[view])) for view in VIEWS)] += 1
        if not (above and below) or not (above[0].owners and below[0].owners):
            truth["no_owner"] += 1
        elif above[0].owners == below[0].owners and len(above[0].owners) == 1:
            truth.update(f"same:{view}:{int(answer[view])}" for view in answer)
        elif not above[0].owners & below[0].owners:
            truth.update(f"diff:{view}:{int(answer[view])}" for view in answer)
        else:
            truth["mixed_owner"] += 1
    record["agree"], record["truth"] = dict(agree), dict(truth)
    return record


def compare_file(path: Path, pages: list[int]) -> dict:
    fitz.TOOLS.mupdf_display_errors(False)
    fitz.TOOLS.mupdf_display_warnings(False)
    out: dict = {"status": "ok", "pages": []}
    with fitz.open(path) as doc, fitz.open(path) as second:
        if doc.needs_pass:
            return {"status": "password", "pages": []}
        prototype = _Document(second)
        for number in pages:
            try:
                out["pages"].append(compare_page(doc, prototype, number))
            except Exception as exc:  # one bad page stays a named row
                out["pages"].append({"p": number, "status": f"error:{type(exc).__name__}"})
    return out
