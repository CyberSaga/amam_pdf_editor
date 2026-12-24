"""Tables from census records.  Rates are FILE-weighted: the mean over files of each file's own share.

A 402-page drawing set and a one-page letter count the same; a paragraph-weighted rate would describe the few largest
files.  A family with fewer than :data:`MIN_FILES` measured files gets counts and no rate.  The veraPDF tree is kept
out of every family table: its files are synthetic conformance snippets, and they are two thirds of the corpus.
"""
from __future__ import annotations

import re
import statistics
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Sequence

MIN_FILES = 3
SYNTHETIC_TREES = frozenset({"veraPDF-corpus-staging"})

# First match wins.  Patterns run on "producer || creator"; a creator pattern after "||" needs that side.
_FAMILIES: tuple[tuple[str, str], ...] = (
    ("google_docs", r"google docs"),
    ("chromium", r"^skia|headlesschrome"),
    ("quartz", r"^[^|]*quartz"),
    ("tex", r"^[^|]*(?:pdftex|pdfetex|xetex|xdvipdfmx|dvipdfm|luatex|luahbtex|miktex)"),
    ("indesign", r"indesign"),
    ("quark", r"quark"),
    ("word_pdfmaker", r"pdfmaker"),
    ("illustrator", r"illustrator"),
    ("libreoffice", r"libreoffice|openoffice|neooffice|staroffice"),
    ("livecycle_forms", r"livecycle|designer \d|adep document|experience manager"),
    ("word_export", r"^[^|]*microsoft\W+(?:365 的 microsoft\W+)?(?:office )?word|^[^|]*microsoft 365 的 microsoft\W+ word"),
    ("office_other", r"^[^|]*microsoft"),
    ("autocad", r"autocad|pdfplot"),
    ("distiller", r"^[^|]*distiller"),
    ("ghostscript", r"^[^|]*(?:ghostscript|pdfcreator|primopdf|cutepdf)"),
    ("acrobat_resave", r"^[^|]*acrobat"),
    ("adobe_library_other", r"^[^|]*adobe pdf library"),
    ("cairo", r"^[^|]*cairo"),
    ("qt", r"^qt |wkhtml"),
    ("css_engine", r"prince|weasyprint|antenna|formatter|apache fop|dompdf|mpdf|\bpd4ml|flying saucer"),
    ("pdflib", r"^[^|]*pdflib"),
    ("verapdf_builder", r"verapdf"),
    ("library", r"itext|reportlab|fpdf|tcpdf|prawn|pdfkit|pdfsharp|pdf-lib|jspdf|pdftk|pypdf|pdfium|aspose|syncfusion|telerik|foxit|pdf-?xchange|pdftools|3-heights|developer express|crystal|jasper|big faust"),
)

# Clause groups a widened design would admit together (names of bodies.py / measure.py).
RELAXATIONS: dict[str, frozenset[str]] = {
    "colour operators in or before BT": frozenset({"body:op_colour", "body:op_colour_space", "scope:before_BT_colour_space"}),
    "line positioning (Td TD T* TL ' \")": frozenset({"body:op_line_positioning", "body:op_quote_show"}),
    "show without its own Tm (cursor replay)": frozenset({"body:show_without_own_Tm"}),
    "scaled or flipped Tm / CTM, cm in scope": frozenset({
        "body:Tm_uniform_scale", "body:Tm_y_flip", "body:Tm_other_scale", "ctm:uniform_scale", "ctm:y_flip",
        "ctm:other_scale", "ctm:translation", "outer:cm_in_open_scope", "scope:before_BT_cm",
    }),
    "text object without a private q scope": frozenset({
        "scope:no_enclosing_q", "scope:several_text_objects", "scope:operators_after_ET", "scope:before_BT_text_state",
        "scope:before_BT_path", "scope:before_BT_q_block", "scope:before_BT_other", "scope:before_BT_marked_content",
        "scope:more_than_one_clip",
    }),
    "marked content inside BT": frozenset({"body:op_marked_content"}),
    "body shared by several paragraphs": frozenset({"para:body_shared_between_paragraphs"}),
    "ExtGState in scope": frozenset({"outer:gs_in_open_scope", "scope:before_BT_gs", "body:op_gs"}),
    "Tw / Tz / rise": frozenset({"state:Tw_not_0", "state:Tz_not_100", "state:rise_not_0", "body:op_rise"}),
    "clip of another form": frozenset({"scope:before_BT_clip_other_form", "outer:clip_not_one_rectangle"}),
    "several content streams": frozenset({"page:several_streams", "body:no_Tf_before_show"}),
    "render mode": frozenset({"body:op_render_mode", "state:Tr_1", "state:Tr_2", "state:Tr_3", "body:op_other"}),
    "alignment (S9)": frozenset({
        "align:centred", "align:right_aligned", "align:continuation_starts_differ", "align:ends_agree",
        "align:two_lines_unproven",
    }),
    "bare or artifact wrapper": frozenset({
        "wrapper:bmc_bare", "wrapper:artifact", "wrapper:bdc_other", "wrapper:props_unresolved",
    }),
    "annotation or link over the band": frozenset({"para:annotation_in_band", "owner:Link", "owner:Annot"}),
}


def family(producer: str, creator: str) -> str:
    text = f"{producer or ''}||{creator or ''}".lower()
    if text == "||":
        return "unknown"
    return next((name for name, pattern in _FAMILIES if re.search(pattern, text)), "other")


def _table(head: Sequence[str], rows: Iterable[Sequence[object]]) -> str:
    lines = ["| " + " | ".join(head) + " |", "|" + "---|" * len(head)]
    lines += ["| " + " | ".join(str(cell) for cell in row) + " |" for row in rows]
    return "\n".join(lines) + "\n"


def _percent(shares: Sequence[float]) -> str:
    return f"{100 * statistics.fmean(shares):.0f} %" if len(shares) >= MIN_FILES else f"({len(shares)} files)"


class Census:
    """Measured files (duplicates and failures removed), grouped by producer family."""

    def __init__(self, rows: Sequence[dict]) -> None:
        self.rows = rows
        self.files = [r for r in rows if r["status"] == "ok" and r["paras"]]
        for row in self.files:
            row["family"] = family(row.get("producer", ""), row.get("creator", ""))
        self.natural = [r for r in self.files if r["tree"] not in SYNTHETIC_TREES]
        groups: dict[str, list[dict]] = defaultdict(list)
        for row in self.natural:
            groups[row["family"]].append(row)
        self.families = sorted(groups.items(), key=lambda item: (-len(item[1]), item[0]))

    def share(self, files: Iterable[dict], keep: Callable[[dict], bool], hit: Callable[[dict], bool]) -> str:
        """File-weighted share of the paragraphs passing ``keep`` for which ``hit`` holds."""
        shares = []
        for row in files:
            kept = [p for p in row["paras"] if keep(p)]
            if kept:
                shares.append(sum(map(hit, kept)) / len(kept))
        return _percent(shares)


def denominators(rows: Sequence[dict]) -> str:
    order = ("duplicate", "password", "open_error", "timeout", "crash", "no_pages")
    trees = sorted({r["tree"] for r in rows})
    body = []
    for tree in trees:
        members = [r for r in rows if r["tree"] == tree]
        status = Counter(r["status"] for r in members)
        measured = [r for r in members if r["status"] == "ok"]
        with_text = sum(1 for r in measured if r["paras"])
        body.append([tree, len(members), *(status[name] for name in order), with_text, len(measured) - with_text])
    head = ["tree", "files", "byte-identical copy", "password", "cannot open", "timeout", "crash", "no pages",
            "measured with horizontal text", "opened, nothing to measure"]
    pages = Counter(p["status"] for r in rows for p in r.get("pages", ()))
    return _table(head, body) + "\nSampled pages by status: " + ", ".join(f"{k} {n}" for k, n in pages.most_common()) + "\n"


def _multi(paragraph: dict) -> bool:
    return paragraph["n"] >= 2


def families_table(census: Census) -> str:
    rows = []
    for name, files in census.families:
        pages = [p for r in files for p in r["pages"] if p["status"] == "ok"]
        rows.append([
            name, len(files), len(pages), sum(len(r["paras"]) for r in files), sum(_multi(p) for r in files for p in r["paras"]),
            sum(1 for r in files if any(p.get("page_tagged") for p in r["pages"])),
            sum(1 for r in files if any(p.get("columns", 0) >= 2 for p in r["pages"])),
            sum(1 for r in files if any(p.get("grid_rows", 0) >= 3 for p in r["pages"])),
            sum(1 for r in files if any(p.get("cjk", 0) >= 20 for p in r["pages"])),
            sum(1 for r in files if any(q.get("cl_pairs") for q in r["paras"])),
        ])
    return _table(["family", "files", "pages", "paragraphs", "of 2+ lines", "files with tagged pages", "with 2+ columns",
                   "with table-like rows", "with CJK (20+ glyphs)", "with CJK next to Latin"], rows)


def clauses_table(census: Census) -> str:
    """For each family the clauses that most paragraphs fail, all of them counted (not only the first)."""
    rows = []
    for name, files in census.families:
        totals: dict[str, list[float]] = defaultdict(list)
        for row in files:
            counts = Counter(c for p in row["paras"] for c in p["cl"])
            for clause, count in counts.items():
                totals[clause].append(count / len(row["paras"]))
        ranked = sorted(totals.items(), key=lambda item: -sum(item[1]))[:7]
        cells = ", ".join(f"{clause} {100 * sum(shares) / len(files):.0f} %" for clause, shares in ranked)
        rows.append([name, len(files), census.share(files, lambda _p: True, lambda p: not p["cl"]),
                     sum(1 for r in files if any(not p["cl"] for p in r["paras"])), cells if len(files) >= MIN_FILES else "(thin)"])
    return _table(["family", "files", "paragraphs admitted (measured clauses)", "files with an admitted paragraph", "clauses failed, share of paragraphs"], rows)


def relax(files: Sequence[dict], steps: int = 8) -> list[tuple[str, float]]:
    """Greedy order of relaxations by the file-weighted admitted share they add (single step, then pairs)."""
    allowed: frozenset[str] = frozenset()
    left = dict(RELAXATIONS)
    weighted: list[tuple[float, frozenset[str]]] = [
        (1 / len(files) / len(r["paras"]), frozenset(p["cl"])) for r in files for p in r["paras"]
    ]
    out = []
    for _ in range(min(steps, len(left))):
        def gain(names: Sequence[str], base: frozenset[str] = allowed) -> float:
            extra = base.union(*(left[n] for n in names))
            return sum(w for w, clauses in weighted if clauses <= extra)

        now = gain(())
        best = max(left, key=lambda n: gain((n,)))
        if gain((best,)) - now < 0.005:
            # No single relaxation helps: take the one whose clauses block the most weight still refused.
            refused = [(w, c - allowed) for w, c in weighted if not c <= allowed]
            best = max(left, key=lambda n: sum(w for w, c in refused if c & left[n]))
        allowed |= left.pop(best)
        out.append((best, sum(w for w, clauses in weighted if clauses <= allowed)))
    return out


def relax_table(census: Census) -> str:
    rows = []
    groups = [("ALL natural trees", census.natural), *((n, f) for n, f in census.families if len(f) >= 8)]
    for name, files in groups:
        if files:
            rows.append([name, len(files), "; ".join(f"+{label} -> {100 * share:.0f} %" for label, share in relax(files))])
    return _table(["family", "files", "greedy relaxation order -> share of paragraphs then admitted"], rows)


def grouping_table(census: Census) -> str:
    rows = []
    for name, files in census.families:
        pairs = Counter()
        used = 0
        for row in files:
            found = Counter()
            for page in row["pages"]:
                found.update(page.get("pairs", {}))
            used += bool(found)
            pairs.update(found)
        same = sum(n for k, n in pairs.items() if k.startswith("same:") and k[5:].isdigit())
        diff = sum(n for k, n in pairs.items() if k.startswith("diff:") and k[5:].isdigit())
        if not same + diff:
            continue

        def rate(truth: str, index: int, total: int, good: str) -> str:
            hits = sum(n for k, n in pairs.items() if k.startswith(truth + ":") and k[5:].isdigit() and k[5 + index] == good)
            return f"{hits}/{total} ({100 * hits / total:.0f} %)" if total else "-"

        rows.append([name, used, *(rate("same", i, same, "1") for i in range(3)), *(rate("diff", i, diff, "0") for i in range(3))])
    return _table(["family", "tagged files", "same owner kept together: today", "part A, tags withheld", "part A with tags",
                   "different owners kept apart: today", "part A, tags withheld", "part A with tags"], rows)


def misses_table(census: Census) -> str:
    rows = []
    for name, files in census.families:
        pairs = Counter()
        for row in files:
            for page in row["pages"]:
                pairs.update(page.get("pairs", {}))
        cells = []
        for label in ("miss_geo", "miss_own"):
            found = Counter({k.split(":", 1)[1]: n for k, n in pairs.items() if k.startswith(label + ":")})
            cells.append(", ".join(f"{k} {n}" for k, n in found.most_common(6)) or "-")
        if cells != ["-", "-"]:
            rows.append([name, *cells])
    return _table(["family", "why one owner's lines stay apart: tags withheld", "with tags"], rows)


def cuts_table(census: Census) -> str:
    rows = []
    for name, files in census.families:
        pages = [page for row in files for page in row["pages"]]
        cuts = Counter()
        fused = {"fused_geo": Counter(), "fused_own": Counter()}
        for page in pages:
            cuts.update(page.get("cuts", {}))
            for key, count in page.get("pairs", {}).items():
                label, _, rest = key.partition(":")
                if label in fused:
                    fused[label][rest] += count
        if cuts["all"] or any(fused.values()):
            shown = [", ".join(f"{k} {n}" for k, n in c.most_common(5)) or "-" for c in fused.values()]
            rows.append([name, f"{cuts['at_satellite']}/{cuts['all']}", *shown])
    return _table(["family", "A.2 cuts at a raised or lowered small line / all cuts (tags withheld)",
                   "two owners fused: tags withheld", "with tags"], rows)


def fullness_table(census: Census) -> str:
    rows = []
    for name, files in census.families:
        pairs = Counter()
        for row in files:
            for page in row["pages"]:
                pairs.update(page.get("pairs", {}))
        cells = []
        for truth in ("same", "diff"):
            counts = [pairs[f"{truth}:upper_{state}"] for state in ("full", "short", "unknown")]
            total = sum(counts)
            cells.append(" / ".join(f"{100 * c / total:.0f} %" for c in counts) + f" of {total}" if total else "-")
        hard, soft = pairs["same:d4_hard"], pairs["same:d4_soft"]
        if cells != ["-", "-"]:
            rows.append([name, *cells, f"{hard}/{hard + soft}" if hard + soft else "-"])
    return _table(["family", "line continues in the same owner: full / short / unknown", "owner changes after the line: full / short / unknown",
                   "D4 calls a break inside one owner hard"], rows)


def spacing_table(census: Census) -> str:
    rows = []
    for name, files in census.families:
        long = [p for r in files for p in r["paras"] if p["n"] >= 3]
        looks = [p for p in long if p["lj"]]
        carrier = Counter(p["sc"] for p in looks)
        why = Counter(w for p in looks for w in p["why"])
        rows.append([
            name, len(long), len(looks), sum(1 for r in files if any(p["n"] >= 3 and p["lj"] for p in r["paras"])),
            sum(p["pj"] for p in looks), sum(p["pj"] for p in long if not p["lj"]),
            ", ".join(f"{k} {n}" for k, n in carrier.most_common()) or "-",
            sum(p["tw"] for p in looks), ", ".join(f"{k} {n}" for k, n in why.most_common(4)) or "-",
        ])
    return _table(["family", "paragraphs of 3+ lines", "look justified", "in files", "B.1 agrees", "B.1 says justified, geometry does not",
                   "word spaces made by", "of these with Tw", "why B.1 says ragged"], rows)


def breaks_table(census: Census) -> str:
    rows = []
    for name, files in census.families:
        kinds = Counter()
        greedy = [0, 0, 0, 0]
        for row in files:
            for p in row["paras"]:
                if _multi(p):
                    kinds.update(p["br"])
                    greedy = [a + b for a, b in zip(greedy, p["gr"])] if p["lj"] else greedy
        total = sum(kinds.values())
        if not total:
            continue
        rows.append([name, total, *(kinds[k] for k in ("space_glyph", "latin_no_space", "hyphen", "cjk_cjk", "cjk_latin_no_space", "hangul_no_space")),
                     f"{greedy[2]}/{greedy[0]}" if greedy[0] else "-", f"{greedy[3]}/{greedy[0]}" if greedy[0] else "-"])
    return _table(["family", "line breaks", "space glyph at the end", "Latin, no space", "hyphen", "CJK/CJK", "CJK/Latin, no space",
                   "Hangul, no space", "justified: next unit would fit at natural gaps", "justified: line compressed"], rows)


def shapes_table(census: Census) -> str:
    rows = []
    for name, files in census.families:
        multi = [p for r in files for p in r["paras"] if _multi(p)]
        if not multi:
            continue
        shape = Counter(p["al"] for p in multi)
        odd = Counter()
        for r in files:
            for p in r["paras"]:
                odd.update(p.get("om", {}))
        rows.append([
            name, len(multi), ", ".join(f"{k} {n}" for k, n in shape.most_common(5)),
            f"{sum(not p['pitch_ok'] for p in multi)} / {sum(not p['exact_pitch'] for p in multi)}",
            sum(p.get("sat", 0) for p in multi), sum(bool(p.get("mix")) for p in multi),
            ", ".join(f"{k} {n}" for k, n in odd.most_common(5)) or "-",
        ])
    return _table(["family", "paragraphs of 2+ lines", "alignment shape", "pitch off by > 5 % / > 0.1 pt", "raised or lowered small lines",
                   "mixed sizes", "enumerators A.2 does not know"], rows)


def fonts_table(census: Census) -> str:
    rows = []
    for name, files in census.families:
        kinds: dict[str, float] = Counter()
        for r in files:
            seen = Counter(k for p in r["paras"] for k in (p["fo"] or ["none"]))
            for kind, count in seen.items():
                kinds[kind] += count / sum(seen.values()) / len(files)
        truetype = census.share(files, lambda p: bool(p["fo"]), lambda p: all("/ttf" in k and "no_tounicode" not in k for k in p["fo"]))
        rows.append([name, len(files), truetype, ", ".join(f"{k} {100 * v:.0f} %" for k, v in sorted(kinds.items(), key=lambda i: -i[1])[:4])])
    return _table(["family", "files", "paragraphs whose every font is an embedded TrueType program", "font kinds"], rows)


def room_table(census: Census) -> str:
    rows = []
    for name, files in census.families:
        rows.append([name, len(files),
                     census.share(files, _multi, lambda p: p["room"] is not None and p["room"] < 1.9),
                     census.share(files, _multi, lambda p: p["room"] is None)])
    return _table(["family", "files", "no free line below (next line closer than 1.9 pitches)", "nothing below on the page"], rows)


def owners_table(census: Census) -> str:
    rows = []
    for name, files in census.families:
        kinds = Counter()
        for r in files:
            for page in r["pages"]:
                kinds.update(page.get("owner_kinds", {}))
        if kinds:
            total = sum(kinds.values())
            rows.append([name, total, ", ".join(f"{k} {100 * n / total:.0f} %" for k, n in kinds.most_common(8))])
    return _table(["family", "tagged shows", "nearest owner type"], rows)


def render(rows: Sequence[dict]) -> str:
    census = Census(rows)
    sections = (
        ("Denominators", denominators(rows)),
        ("Producer families (natural trees)", families_table(census)),
        ("S1 / S4: clauses", clauses_table(census)),
        ("S1 / S4: what a wider admission would buy", relax_table(census)),
        ("S2: owner types", owners_table(census)),
        ("S2: neighbouring lines against tags", grouping_table(census)),
        ("S2: why one paragraph stays in pieces", misses_table(census)),
        ("S2: cuts at small lines, and two paragraphs left fused", cuts_table(census)),
        ("S2: line fullness against tags", fullness_table(census)),
        ("S2 / S8: shapes", shapes_table(census)),
        ("S3 / S4: justification", spacing_table(census)),
        ("S3: line breaks", breaks_table(census)),
        ("S6: fonts", fonts_table(census)),
        ("S7: room below", room_table(census)),
    )
    return "\n".join(f"## {title}\n\n{text}" for title, text in sections)
