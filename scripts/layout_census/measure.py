"""One document -> one JSON record: page facts, and per paragraph every plan rule it meets or fails.

The record holds counts, geometry, rule names and the producer strings.  It never holds document text.  The document
is opened read-only and is never saved; ``/Rotate`` is cleared on the disposable handle so that extraction, replay
origins and the plan's page space agree (the original value is kept as the clause ``page:rotated``).
"""
from __future__ import annotations

import bisect
import statistics
from collections import Counter, defaultdict
from collections.abc import Callable
from pathlib import Path

import fitz

from model.page_content_text import content_text, content_textpage
from model.rtl_text import contains_rtl
from model.text_block import extract_page_entry
from model.text_commit import marked_content as mc
from model.text_commit.inspect import _origin_in_page_space, read_page_streams
from model.text_commit.replay import DEFAULT_MAX_REPLAY_BYTES, PageReplay, ShowOp, replay_page_streams
from model.text_commit.transforms import page_visual_frame_or_none
from scripts.layout_census.bodies import PageScan, ShowRef, attach_replay, scan_streams
from scripts.layout_census.grouping import Barrier, Group, PageLines, hard_break, merge_refusal, regroup
from scripts.layout_census.lines import (
    Glyph,
    Line,
    cluster_lines,
    first_token,
    fullness,
    is_cjk,
    marker_class,
    odd_marker,
    script,
    x_overlap,
)
from scripts.layout_census.spacing import (
    alignment,
    break_kind,
    greedy_check,
    looks_justified,
    plan_justification,
    space_carrier,
)
from scripts.layout_census.tags import LAYOUT_BARRIERS, StructureTree
from utils.pdf_object_source import xref_object_exact

MAX_LINES = 1500
MAX_DRAWINGS = 20000
_ADMITTED_WRAPPERS = frozenset({mc.CLASS_OC_LAYER_VISIBLE, mc.CLASS_STRUCT_CONTENT})


def even_pages(count: int, cap: int) -> list[int]:
    if count <= cap:
        return list(range(count))
    return sorted({round(i * (count - 1) / (cap - 1)) for i in range(cap)}) if cap > 1 else [0]


def measure_file(path: Path, page_cap: int, progress: Callable[[dict], None] = lambda _record: None) -> dict:
    fitz.TOOLS.mupdf_display_errors(False)
    fitz.TOOLS.mupdf_display_warnings(False)
    record: dict = {"status": "ok", "pages": [], "paras": []}
    try:
        doc = fitz.open(path)
    except Exception as exc:  # any open failure is a named row, never a missing one
        return {**record, "status": "open_error", "detail": type(exc).__name__}
    with doc:
        if doc.needs_pass:
            return {**record, "status": "password"}
        meta = doc.metadata or {}
        record.update(producer=meta.get("producer") or "", creator=meta.get("creator") or "", page_count=doc.page_count)
        if not doc.is_pdf or doc.page_count == 0:
            return {**record, "status": "no_pages"}
        context = _Document(doc)
        record["tagged"] = context.tree.root is not None
        record["marked"] = context.marked
        for number in even_pages(doc.page_count, page_cap):
            try:
                page_record, paragraphs = _PageMeasure(context, number).run()
            except Exception as exc:  # one bad page must not hide the rest of the file
                page_record, paragraphs = {"p": number, "status": f"error:{type(exc).__name__}"}, []
            record["pages"].append(page_record)
            record["paras"].extend(paragraphs)
            progress(record)
    return record


class _Document:
    def __init__(self, doc: fitz.Document) -> None:
        self.doc = doc
        self.tree = StructureTree(doc)
        try:
            self.marked = "/Marked true" in xref_object_exact(doc, doc.pdf_catalog()).replace("\n", " ")
        except Exception:
            self.marked = False
        uses: Counter[int] = Counter()
        for number in range(min(doc.page_count, 1000)):
            try:
                uses.update(set(doc[number].get_contents()))
            except Exception:
                continue
        self.shared_streams = {xref for xref, count in uses.items() if count > 1}


class _PageMeasure:
    def __init__(self, context: _Document, number: int) -> None:
        self.context = context
        self.doc = context.doc
        self.number = number
        self.page = context.doc[number]
        self.rotated = self.page.rotation != 0
        if self.rotated:
            self.page.set_rotation(0)
        self.record: dict = {"p": number, "status": "ok"}
        self.duplicates: Counter[str] = Counter()

    def run(self) -> tuple[dict, list[dict]]:
        record = self.record
        streams = read_page_streams(self.doc, self.page)
        record["bytes"] = sum(len(data) for _xref, data in streams)
        if record["bytes"] > DEFAULT_MAX_REPLAY_BYTES:
            record["status"] = "over_replay_budget"
            return record, []
        today, frozen = self._today_lines()
        lines = [line for group in today.values() for line in group]
        record["lines"] = len(lines)
        if not lines:
            record["status"] = "no_horizontal_text"
            return record, []
        if len(lines) > MAX_LINES:
            record["status"] = "too_many_lines"
            return record, []

        replay = replay_page_streams(streams)
        scan = scan_streams(streams)
        refs = attach_replay(scan, replay)
        self.shows = {show.seq: show for show in replay.shows}
        self.refs = refs
        self.scan = scan
        self.wrapper_class = mc.classify_wrappers(self.doc, self.page, replay)
        self.replay = replay
        self._join_shows(lines, replay)
        self._attach_owners(lines)
        self.fonts = self._font_kinds()
        self.page_clauses = self._page_clauses(streams)
        self.annotations = self._annotation_rects()

        page = PageLines(lines)
        barrier = self._drawing_between()
        geometric = regroup(page, today, frozen, owners=False, barrier=barrier)
        tagged = regroup(page, today, frozen, owners=True, barrier=barrier)
        self._page_facts(record, page, today, frozen, scan, replay)
        record["split"], record["merge"] = tagged.splits, tagged.merges
        record["split_geo"], record["merge_geo"] = geometric.splits, geometric.merges
        record["refused_geo"] = geometric.refusals
        record["pairs"] = self._score_pairs(page, geometric.groups, tagged.groups, barrier)
        record["cuts"] = self._cuts(today, geometric.groups)
        record["groups_today"], record["groups_a"] = len(today), len(tagged.groups)
        return record, self._paragraphs(page, tagged.groups)

    @staticmethod
    def _cuts(today: dict[str, list[Line]], geometric: list[Group]) -> dict[str, int]:
        """Cuts part A makes inside today's paragraphs, and how many touch a raised or lowered small line."""
        group_of = {id(line): i for i, group in enumerate(geometric) for line in group.lines}
        out = {"all": 0, "at_satellite": 0}
        for lines in today.values():
            small = {id(line) for line in _satellites(lines)}
            for a, b in zip(lines, lines[1:]):
                if group_of[id(a)] != group_of[id(b)]:
                    out["all"] += 1
                    out["at_satellite"] += id(a) in small or id(b) in small
        return out

    # -- lines -------------------------------------------------------------------------------------------------------
    def _today_lines(self) -> tuple[dict[str, list[Line]], set[str]]:
        """The product index's paragraphs as visual lines; ids of cell-split blocks are returned as frozen."""
        entry = extract_page_entry(self.number, self.page)
        raw = content_text(self.page, "rawdict", textpage=content_textpage(self.page, 0)).get("blocks", [])
        runs: dict[tuple[int, int], list] = defaultdict(list)
        for span in entry.spans:
            if span.rotation == 0 and span.span_id in entry.run_map:
                runs[(span.block_idx, span.line_idx)].append(span)
        glyphs: dict[str, list[Glyph]] = defaultdict(list)
        block_of: dict[str, int] = {}
        other_direction = rtl = 0
        for block_index, block in enumerate(raw):
            for line_index, line in enumerate(block.get("lines", ()) if block.get("type") == 0 else ()):
                direction = line.get("dir") or (1.0, 0.0)
                members = sorted(runs.get((block_index, line_index), ()), key=lambda s: s.bbox.x0)
                if abs(direction[1]) > 0.01 or direction[0] < 0:
                    other_direction += 1
                    continue
                if not members:
                    continue
                text = "".join(ch["c"] for span in line["spans"] for ch in span["chars"])
                if contains_rtl(text):
                    rtl += 1
                    continue
                starts = [m.bbox.x0 for m in members]
                for span in line["spans"]:
                    for ch in span["chars"]:
                        glyph = Glyph(ch["c"], ch["origin"][0], max(ch["bbox"][2], ch["origin"][0]), ch["origin"][1], span["size"], span["font"], bool(ch.get("synthetic")))
                        member = members[max(0, bisect.bisect_right(starts, (glyph.x + glyph.x1) / 2) - 1)]
                        para = entry.run_map[member.span_id]
                        block_of[para] = block_index
                        glyphs[para].append(glyph)
        self.record["lines_other_direction"] = other_direction
        self.record["lines_rtl"] = rtl
        today = {}
        for para, members_ in glyphs.items():
            lines = cluster_lines(self._without_overprint(para, members_), para, block_of[para])
            if lines:
                today[para] = lines
        per_block = Counter(block_of[para] for para in today)
        return today, {para for para in today if per_block[block_of[para]] > 1}

    def _without_overprint(self, para: str, glyphs: list[Glyph]) -> list[Glyph]:
        """Drop a glyph painted again within 0.5 pt (synthetic bold, shadows) and count it for the paragraph."""
        seen: dict[tuple[str, int, int], Glyph] = {}
        kept = []
        for glyph in glyphs:
            column, row = round(glyph.x * 2), round(glyph.y * 2)
            keys = [(glyph.c, column + i, row + j) for i in (-1, 0, 1) for j in (-1, 0, 1)]
            if not glyph.space and any(k in seen and abs(seen[k].x - glyph.x) <= 0.5 for k in keys):
                self.duplicates[para] += 1
                continue
            seen[(glyph.c, column, row)] = glyph
            kept.append(glyph)
        return kept

    def _join_shows(self, lines: list[Line], replay: PageReplay) -> None:
        frame = page_visual_frame_or_none(self.page)
        by_y = sorted(lines, key=lambda line: line.y)
        ys = [line.y for line in by_y]
        joined = 0
        placed: dict[int, list[tuple[float, ShowOp]]] = defaultdict(list)
        for show in replay.shows:
            origin = _origin_in_page_space(self.page, show, frame=frame)
            if origin is None or not show.decoded_bytes:
                continue
            x, y = origin
            best: tuple[float, Line] | None = None
            for line in by_y[bisect.bisect_left(ys, y - 12.0) : bisect.bisect_right(ys, y + 12.0)]:
                reach = 0.35 * line.size
                if abs(line.y - y) > reach or not line.x0 - 3 * line.size <= x <= line.x1 + line.size:
                    continue
                outside = max(line.x0 - x, x - line.x1, 0.0)
                cost = outside + abs(line.y - y)
                if best is None or cost < best[0]:
                    best = (cost, line)
            if best is not None:
                joined += 1
                best[1].seqs.append(show.seq)
                placed[id(best[1])].append((x, show))
        self.record["shows"], self.record["shows_joined"] = len(replay.shows), joined
        for line in lines:
            shows = sorted(placed.get(id(line), ()), key=lambda item: item[0])
            if not any(show.char_spacing for _x, show in shows):
                continue
            starts = [x for x, _show in shows]
            for glyph in line.glyphs:
                show = shows[max(0, bisect.bisect_right(starts, glyph.x + 0.05) - 1)][1]
                scale = (show.tm[0] * show.ctm[0]) or 1.0
                glyph.tc = show.char_spacing * abs(scale) * show.hscale / 100.0

    def _attach_owners(self, lines: list[Line]) -> None:
        self.owner_info: dict[int, tuple[int | None, str, frozenset[str]]] = {}
        parents = self.context.tree.page_parents(self.page)
        mapping = mc.resolve_properties_mapping(self.doc, self.page) if parents else None
        kinds: Counter[str] = Counter()
        for seq, ref in self.refs.items():
            mcid = ref.mcid if ref.mcid is not None else self._named_mcid(mapping, ref)
            if mcid is not None and parents and "Artifact" not in ref.tags:
                self.owner_info[seq] = self.context.tree.owner(parents, mcid)
                kinds[self.owner_info[seq][1]] += 1
        for line in lines:
            infos = [self.owner_info[s] for s in line.seqs if s in self.owner_info]
            line.owners = frozenset(info[0] for info in infos if info[0] is not None)
            line.label_tag = bool(infos) and "Lbl" in infos[0][2]
        self.record["owner_kinds"] = dict(kinds)
        self.record["page_tagged"] = bool(parents)

    def _named_mcid(self, mapping: dict[str, object] | None, ref: ShowRef) -> int | None:
        target = mc._deref(self.doc, (mapping or {}).get(ref.mcid_name or ""))
        value = target.get("MCID") if isinstance(target, dict) else None
        return int(value) if isinstance(value, (int, float)) else None

    # -- page facts --------------------------------------------------------------------------------------------------
    def _font_kinds(self) -> dict[str, str]:
        kinds = {}
        for xref, ext, kind, base, name, _encoding, referencer in self.page.get_fonts(full=True):
            if referencer:
                continue
            label = f"{kind}/{ext}"
            if kind == "Type0" and self.doc.xref_get_key(xref, "ToUnicode")[0] == "null":
                label += "/no_tounicode"
            if len(base) > 7 and base[6] == "+":
                label += "/subset"
            kinds[name] = label
        return kinds

    def _page_clauses(self, streams: list[tuple[int, bytes]]) -> set[str]:
        clauses = set()
        if len(streams) != 1:
            clauses.add("page:several_streams")
        if any(xref in self.context.shared_streams for xref, _data in streams):
            clauses.add("page:shared_stream")
        if self.rotated:
            clauses.add("page:rotated")
        if self.replay.malformed:
            clauses.add("page:malformed_stream")
        return clauses

    def _annotation_rects(self) -> list[fitz.Rect]:
        rects: list[fitz.Rect] = []
        try:
            rects += [fitz.Rect(link["from"]) for link in self.page.get_links()]
            rects += [fitz.Rect(a.rect) for a in self.page.annots() or ()]
            rects += [fitz.Rect(w.rect) for w in self.page.widgets() or ()]
        except (AttributeError, RuntimeError, ValueError):  # a broken /Annots entry: what was read so far still counts
            self.record["annotations_unreadable"] = True
        return rects

    def _drawing_between(self) -> Barrier:
        boxes = [box for kind, box, *_rest in self.page.get_bboxlog() if kind in ("fill-path", "stroke-path", "fill-image", "fill-shade")]
        self.record["drawings"] = len(boxes)
        boxes = boxes[:MAX_DRAWINGS]

        def between(upper: Line, lower: Line) -> bool:
            return any(
                box[1] >= upper.y - 0.1 * upper.size and box[3] <= lower.y - 0.5 * lower.size and box[0] < upper.x1 and box[2] > upper.x0
                for box in boxes
            )

        return between

    def _page_facts(self, record: dict, page: PageLines, today: dict[str, list[Line]], frozen: set[str], scan: PageScan, replay: PageReplay) -> None:
        lines = page.lines
        record["has_form"] = replay.has_xobject_invocation
        record["streams"] = len(replay.stream_xrefs)
        record["bodies"] = len(scan.bodies)
        record["bodies_ok"] = sum(1 for body in scan.bodies if body.shows and not body.clauses)
        record["bodies_with_shows"] = sum(1 for body in scan.bodies if body.shows)
        record["body_clauses"] = dict(Counter(c for body in scan.bodies if body.shows for c in body.clauses))
        record["cell_split"] = len(frozen)
        record["glyphs"] = sum(1 for line in lines for g in line.glyphs if not g.space)
        scripts = Counter(script(g.c) for line in lines for g in line.glyphs)
        record["cjk"], record["latin"], record["hangul"] = scripts["cjk"], scripts["latin"], scripts["hangul"]
        record["measure"] = dict(Counter("known" if page.measure(line) is not None else "none" for line in lines))
        record["columns"] = _column_count(today)
        record["grid_rows"] = _grid_rows(lines)

    def _score_pairs(self, page: PageLines, geometric: list[Group], tagged: list[Group], barrier: Barrier) -> dict[str, int]:
        """Neighbouring lines with known owners: is "same paragraph" right for today's index and for part A?

        Keys: ``<truth>:<today><geometry only><with owners>`` with 1 = "same paragraph", plus the fullness of the upper
        line and the D4 verdict per truth.  ``miss_geo:`` / ``miss_own:`` name what keeps one owner's lines apart.
        """
        geo = {id(line): i for i, group in enumerate(geometric) for line in group.lines}
        own = {id(line): i for i, group in enumerate(tagged) for line in group.lines}
        ordered = sorted(page.lines, key=lambda line: line.y)
        out: Counter[str] = Counter()
        for index, lower in enumerate(ordered):
            if not lower.owners:
                continue
            upper = next((u for u in reversed(ordered[:index]) if u.y < lower.y - 0.01 and x_overlap(u, lower) >= 0.5), None)
            if upper is None or not upper.owners:
                continue
            truth = "same" if upper.owners & lower.owners else "diff"
            verdict = "".join(
                "1" if hit else "0"
                for hit in (upper.para == lower.para, geo[id(upper)] == geo[id(lower)], own[id(upper)] == own[id(lower)])
            )
            out[f"{truth}:{verdict}"] += 1
            out[f"{truth}:upper_{fullness(upper, lower, page.measure(upper))}"] += 1
            if truth == "diff":
                features = "+".join((
                    "same_left" if abs(upper.x0 - lower.x0) <= 1.0 else "other_left",
                    "size" if abs(upper.size - lower.size) > 0.5 else "font" if upper.font != lower.font else "same_font",
                    "after_hard_break" if hard_break(page, [upper, lower], 0) else "after_full_line",
                ))
                for label, index_of in (("fused_geo", geo), ("fused_own", own)):
                    if index_of[id(upper)] == index_of[id(lower)]:
                        out[f"{label}:{features}"] += 1
            if truth == "same":
                for label, index_of, groups in (("miss_geo", geo, geometric), ("miss_own", own, tagged)):
                    a, b = index_of[id(upper)], index_of[id(lower)]
                    if a != b:
                        out[f"{label}:{self._why_apart(page, groups[a], groups[b], upper, lower, label == 'miss_own', barrier)}"] += 1
                out[f"same:d4_{'hard' if hard_break(page, [upper, lower], 0) else 'soft'}"] += 1
        return dict(out)

    @staticmethod
    def _why_apart(page: PageLines, above: Group, below: Group, upper: Line, lower: Line, owners: bool, barrier: Barrier) -> str:
        if upper.para == lower.para:
            return "split_by_A2"
        if above.lines[-1] is not upper or below.lines[0] is not lower:
            return "not_the_joining_lines"
        return merge_refusal(page, above, below, owners, barrier) or "cell_split_block"

    # -- paragraphs --------------------------------------------------------------------------------------------------
    def _paragraphs(self, page: PageLines, groups: list[Group]) -> list[dict]:
        users: dict[int, set[int]] = defaultdict(set)
        for index, group in enumerate(groups):
            for line in group.lines:
                for seq in line.seqs:
                    if seq in self.refs:
                        users[self.refs[seq].body].add(index)
        starts = []
        for group in groups:
            if len(group.lines) >= 3 and alignment(group.lines, _body_start(group.lines[0]), marker_class(group.lines[0]) is not None, ())[0]:
                starts.append((group.lines[1].x0, group))
        return [self._paragraph(page, group, users, starts) for group in groups]

    def _paragraph(self, page: PageLines, group: Group, users: dict[int, set[int]], starts: list[tuple[float, Group]]) -> dict:
        lines = group.lines
        seqs = [seq for line in lines for seq in line.seqs if seq in self.refs]
        shows = [self.shows[seq] for seq in seqs]
        clauses = set(self.page_clauses)
        order: list[int] = []
        for line in lines:
            for seq in sorted((s for s in line.seqs if s in self.refs), key=lambda s: (self.shows[s].origin_user[0], s)):
                index = self.refs[seq].body
                if index not in order:
                    order.append(index)
        for index in order:
            clauses |= self.scan.bodies[index].clauses
            if len(users[index]) > 1:
                clauses.add("para:body_shared_between_paragraphs")
        if order != sorted(order):
            clauses.add("para:stream_order")
        if not seqs:
            clauses.add("para:text_in_form_xobject" if self.record.get("has_form") else "para:no_show_found")
        for show in shows:
            for wrapper in self.replay.wrappers_for(show):
                kind = self.wrapper_class[wrapper.wrapper_id]
                if kind not in _ADMITTED_WRAPPERS or "E" in wrapper.props_dict_keys:
                    clauses.add(f"wrapper:{kind}")
        roles = set().union(*(self.owner_info[s][2] for s in seqs if s in self.owner_info)) & LAYOUT_BARRIERS
        clauses |= {f"owner:{role}" for role in roles}
        fonts = sorted({self.fonts.get(show.font_resource or "", "unknown") for show in shows})
        if any(kind.startswith("Type3") for kind in fonts):
            clauses.add("para:type3")
        labelled = marker_class(lines[0]) is not None or lines[0].label_tag
        neighbours = [x for x, other in starts if other is not group and any(x_overlap(a, b) > 0 for a in lines for b in other.lines)]
        anchored, shape = alignment(lines, _body_start(lines[0]) if labelled else lines[0].x0, labelled, neighbours)
        if not anchored:
            clauses.add(f"align:{shape}")
        box = fitz.Rect(min(line.x0 for line in lines), lines[0].y - lines[0].size, max(line.x1 for line in lines), lines[-1].y + 0.3 * lines[-1].size)
        if any(rect.intersects(box) for rect in self.annotations):
            clauses.add("para:annotation_in_band")
        if any(self.duplicates[para] for para in group.today):
            clauses.add("para:overprinted_glyphs")

        glyphs = [g for line in lines for g in line.glyphs if not g.space]
        out: dict = {
            "p": self.number, "n": len(lines), "sz": round(lines[0].size, 2), "g": len(glyphs),
            "cjk": round(sum(is_cjk(g.c) for g in glyphs) / len(glyphs), 2),
            "lat": round(sum(script(g.c) == "latin" for g in glyphs) / len(glyphs), 2),
            "cl": sorted(clauses), "fo": fonts, "bo": len(order), "sh": len(seqs),
            "today": len(group.today), "own": len(frozenset().union(*(line.owners for line in lines))),
            "tw": any(show.word_spacing for show in shows), "tc": len({round(show.char_spacing, 3) for show in shows}) > 1,
        }
        if (marker := marker_class(lines[0])) is not None:
            out["mk"] = marker
        if odd := Counter(filter(None, map(odd_marker, lines))):
            out["om"] = dict(odd)
        if satellites := _satellites(lines):
            out["sat"] = len(satellites)
        if any(abs(g.size - lines[0].size) > 0.15 * lines[0].size for g in glyphs):
            out["mix"] = True
        mixed = sum(1 for line in lines for a, b in zip(line.content, line.content[1:]) if not a.space and not b.space and {script(a.c), script(b.c)} == {"cjk", "latin"})
        if mixed:
            out["cl_pairs"] = mixed
        below = [o.y for o in page.lines if o.y > lines[-1].y + 0.5 and any(x_overlap(o, line) > 0 for line in lines[-1:])]
        steps = [b.y - a.y for a, b in zip(lines, lines[1:])]
        pitch = statistics.median(steps) if steps else 1.2 * lines[-1].size
        out["room"] = round((min(below) - lines[-1].y) / pitch, 2) if below and pitch > 0 else None
        if len(lines) >= 2:
            justified, why = plan_justification(lines)
            looks = looks_justified(lines)
            check = greedy_check(lines, justified=looks)
            out.update(
                al=shape, lj=looks, pj=justified, why=why, sc=space_carrier(lines),
                br=dict(Counter(break_kind(a, b) for a, b in zip(lines, lines[1:]))),
                gr=[check.breaks, check.early_as_spaced, check.early_natural, check.compressed],
                pitch_ok=all(abs(step - pitch) <= 0.05 * pitch for step in steps),
                exact_pitch=max(steps) - min(steps) <= 0.1,
            )
        return out


def _body_start(line: Line) -> float:
    """x of the first body glyph: after the marker and its gap when the line has one."""
    if marker_class(line) is None:
        return line.x0
    token, more = first_token(line)
    if not more:
        return line.x0
    rest = [g for g in line.content[len(token) :] if not g.space]
    return rest[0].x if rest else line.x0


def _satellites(lines: list[Line]) -> list[Line]:
    """Lines that are the raised or lowered small glyphs of a neighbour: D3 (0.3 em) gives them a line of their own."""
    found: dict[int, Line] = {}
    for a, b in zip(lines, lines[1:]):
        small, host = (a, b) if a.size < b.size else (b, a)
        if small.size < 0.85 * host.size and abs(a.y - b.y) <= 0.75 * host.size and small.x0 >= host.x0 - host.size and small.x1 <= host.x1 + 2 * host.size:
            found[id(small)] = small
    return list(found.values())


def _column_count(today: dict[str, list[Line]]) -> int:
    """Text columns: x-disjoint paragraphs of three or more lines whose y ranges overlap by at least three lines."""
    boxes = [(min(line.x0 for line in ls), max(line.x1 for line in ls), ls[0].y, ls[-1].y, ls[0].size) for ls in today.values() if len(ls) >= 3]
    best = 1 if boxes else 0
    for left, right, top, bottom, size in boxes:
        beside = [b for b in boxes if (b[0] >= right or b[1] <= left) and min(bottom, b[3]) - max(top, b[2]) >= 2 * size]
        disjoint: list[tuple[float, float]] = []
        for other in sorted(beside, key=lambda b: b[1]):
            if all(other[0] >= hi or other[1] <= lo for lo, hi in disjoint):
                disjoint.append((other[0], other[1]))
        best = max(best, 1 + len(disjoint))
    return best


def _grid_rows(lines: list[Line]) -> int:
    """Rows holding three or more x-disjoint short pieces: the shape of a table."""
    rows: dict[int, list[Line]] = defaultdict(list)
    for line in lines:
        rows[round(line.y / 2)].append(line)
    return sum(1 for row in rows.values() if len(row) >= 3)
