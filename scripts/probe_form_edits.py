"""U4 probe: real edits inside the Form XObjects of real files, judged by two engines (read only; edits private copies).

    .venv\\Scripts\\python.exe scripts/probe_form_edits.py test_files --out tmp/u4_edits
    .venv\\Scripts\\python.exe scripts/probe_form_edits.py test_files --only <sha prefix> --lines 30 --runs 60 --out ...

Text: the tier funnel's own samples (text lines, then word runs) of the form as its occurrence paints it.  The replacement
exchanges the first two neighbouring characters that differ, so the advance is equal and every glyph exists; a target
without such a pair is counted, not edited.  Vectors: some editable paths are deleted, some moved.

An edit is ``ok`` only when all of this holds after saving and reopening:
 - every object of the document but the new ones and the page's /Contents and /Resources is unchanged;
 - in MuPDF AND Poppler no pixel of the page differs outside the edited place, not even by 1 of 255;
 - text: only string operands differ between the old and the new form; the replacement is extracted at the target's origin;
   every other character of the page is where it was, and no character changed font, size or colour;
 - vectors: a new scan gives the same paths but the edited one, which is gone or lies exactly at the shift (1/1000 pt);
   the ink a move puts back is, in both engines, as large as the ink the deletion took away and lies at the shift;
 - another page that paints the same form renders identically in both engines.
Weaker outcomes are counted apart and are NOT proved edits: ``invisible`` changes no pixel (covered or white ink),
``visible_in_one_engine``, ``moved_ink_differs`` (often a partly covered path).  Rows name files by hash;
no document text, no file name.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
import tempfile
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for entry in (str(ROOT), str(ROOT / "test_scripts")):
    if entry not in sys.path:
        sys.path.insert(0, entry)

SHIFT = (5.0, -3.0)  # unrotated page points
MAX_WALKED_PAGES = 60
MAX_PIXELS = 16_000_000
PAD = 2.0


def swapped(text: str) -> str | None:
    for i in range(len(text) - 1):
        a, b = text[i], text[i + 1]
        if a != b and not a.isspace() and not b.isspace():
            return text[:i] + b + a + text[i + 2 :]
    return None


class File:
    """One corpus file: its serialized base, and the renders of the pages edits touch."""

    def __init__(self, path: Path, folder: Path) -> None:
        import fitz

        from model import doc_bytes

        self.folder = folder
        with fitz.open(path) as doc:
            self.base: bytes = doc_bytes.serialize_in_memory(doc, encryption=fitz.PDF_ENCRYPT_KEEP)
        self.doc = fitz.open("pdf", self.base)
        self._renders: dict[int, tuple[int, dict]] = {}
        self._small: dict[int, dict] = {}

    def renders(self, data: bytes, page: int, dpi: int) -> dict:
        import form_oracles as oracle

        return {
            "mupdf": oracle.render_mupdf(data, page, dpi)[0],
            "poppler": oracle.render_poppler(data, self.folder, page, dpi)[0],
        }

    def before(self, page: int) -> tuple[int, dict]:
        if page not in self._renders:
            rect = self.doc[page].rect
            dpi = 144
            while dpi > 9 and rect.width * rect.height * (dpi / 72) ** 2 > MAX_PIXELS:
                dpi //= 2
            self._renders[page] = (dpi, self.renders(self.base, page, dpi))
        return self._renders[page]

    def small(self, page: int) -> dict:
        if page not in self._small:
            self._small[page] = self.renders(self.base, page, 72)
        return self._small[page]


def only_strings_differ(old: bytes, new: bytes) -> bool:
    """The same tokens in the same order, but for what stands inside string operands."""
    from model.text_commit.pdf_lexer import TokenKind, lex_content_stream

    skipped = (TokenKind.WHITESPACE, TokenKind.COMMENT)
    strings = (TokenKind.STRING, TokenKind.HEXSTRING)

    def shape(data: bytes) -> list:
        return [b"(" if t.kind in strings else data[t.start : t.end] for t in lex_content_stream(data) if t.kind not in skipped]

    return shape(old) == shape(new)


def styles(page) -> Counter:
    return Counter(
        (span["font"], round(span["size"], 3), span["color"])
        for block in page.get_text("rawdict")["blocks"] for line in block.get("lines", ()) for span in line["spans"]
        for char in span["chars"] if not char["c"].isspace()
    )


def text_changed_only_here(before: list, after: list, wanted: str, origin, boxes: list) -> str:
    """``""``, or what the extracted characters contradict (both lists from ``edits.page_characters``)."""
    import math

    def spot(c) -> tuple:
        return (c[0], round(c[1], 1), round(c[2], 1))

    starts = [k for k, c in enumerate(after) if math.dist(c[1:3], origin) <= 1.0 and c[0] == wanted[:1]]
    if not any("".join(c[0] for c in after[k : k + len(wanted)]) == wanted for k in starts):
        return "extraction"
    old, new = Counter(map(spot, before)), Counter(map(spot, after))
    for c in (old - new) + (new - old):
        if not any(b[0] - 1 <= c[1] <= b[2] + 1 and b[1] - 1 <= c[2] <= b[3] + 1 for b in boxes):
            return "other_text"
    return ""


def moved_ink_differs(before, deleted, moved, shift: tuple[float, float]) -> bool:
    """The ink that came back is not the ink that went away, shifted (its bounds, to a pixel and a half)."""
    import form_oracles as oracle
    import numpy as np

    def bounds(a, b):
        ys, xs = np.nonzero(oracle.changed(a, b, 40))
        return np.array([xs.min(), ys.min(), xs.max(), ys.max()], dtype=float) if len(ys) else None

    gone, back = bounds(before, deleted), bounds(deleted, moved)
    if gone is None or back is None:
        return True
    return bool(np.abs(back - gone - np.array([*shift, *shift])).max() > 1.5)


def judge(file: File, occ, new_leaf: bytes, boxes: list, check, elsewhere: int | None) -> tuple[str, dict]:
    """The verdict of one edit and its renders; ``check(document, page number)`` is the edit's own proof, ``""`` when it holds."""
    import fitz
    import form_oracles as oracle

    from model.form_proto import fork, topology
    from model.vector_paths import commit_state as cs

    draft = fitz.open("pdf", file.base)
    try:
        table, items = cs.digest_table(draft), topology.object_items(draft, occ.page_xref)
        result = fork.fork_occurrence(draft, occ, new_leaf)
        if fork.foreign_changes(table, items, draft, result):
            return "FAIL_structure", {}
        saved = draft.tobytes(garbage=0, no_new_id=True)
    finally:
        draft.close()
    with fitz.open("pdf", saved) as again:
        why = check(again, occ.page_index)
    if why:
        return f"FAIL_{why}", {}
    dpi, old = file.before(occ.page_index)
    new = file.renders(saved, occ.page_index, dpi)
    seen = {}
    for engine in ("mupdf", "poppler"):
        if old[engine].shape != new[engine].shape:
            return f"FAIL_{engine}_size", {}
        mask = oracle.changed(old[engine], new[engine])
        seen[engine] = bool(mask.any())
        for box in boxes:
            mask = oracle.outside(mask, box, PAD, dpi)
        if mask.any():
            return f"FAIL_{engine}_outside", {}
    if elsewhere is not None:
        other, was = file.renders(saved, elsewhere, 72), file.small(elsewhere)
        if any(oracle.worst(other[engine], was[engine]) for engine in was):
            return "FAIL_other_page", {}
    if seen["mupdf"] != seen["poppler"]:
        return "visible_in_one_engine", new
    return ("ok" if seen["mupdf"] else "invisible"), new


def probe_text(file: File, occ, lines: int, runs: int, elsewhere: int | None) -> tuple[Counter, Counter]:
    """The same samples through the shipped Tier 0 engine and through the prototype's glyph-level exchange."""
    from measure_tier_funnel import (
        _build_resolve_result,
        _line_and_run_samples,
        _StubModel,
        _tier0_target_from_resolve,
    )

    from model.form_proto import edits, fork, glyph_text
    from model.text_commit.engine import TieredCommitEngine

    tier0: Counter = Counter()
    exchange: Counter = Counter()
    try:
        with edits.projection(file.doc, occ) as (scratch, page):
            number = page.number
            stub = _StubModel(scratch)
            found = stub.block_manager.get_runs(number)
            samples = _line_and_run_samples(found, lines, runs)[0] if found else []
            engine = TieredCommitEngine(scratch, max_tier=0)
            before = edits.page_characters(file.doc[occ.page_index])
            looks = styles(file.doc[occ.page_index])
            old_leaf = file.doc.xref_stream(occ.leaf.xref)
            text = None
            for members in samples:
                target = _tier0_target_from_resolve(stub, number, _build_resolve_result(found, members))
                replacement = swapped(target.text) if target is not None else None
                for tally in (tier0, exchange):
                    tally["samples"] += 1
                    tally["attempted"] += replacement is not None
                    tally["unresolved"] += target is None
                    tally["no_two_characters_to_swap"] += target is not None and replacement is None
                if target is None or replacement is None:
                    continue
                wanted = "".join(replacement.split())

                def proof(new_leaf, boxes, wanted=wanted, origin=target.origin):
                    def check(doc, page_number):
                        if not only_strings_differ(old_leaf, new_leaf):
                            return "other_operators"
                        if styles(doc[page_number]) != looks:
                            return "style"
                        return text_changed_only_here(before, edits.page_characters(doc[page_number]), wanted, origin, boxes)

                    return judge(file, occ, new_leaf, boxes, check, elsewhere)[0]

                try:
                    plan = edits.plan_text_on(engine, page, occ, target.text, replacement, target.origin, before)
                    box = plan.prepared.verify_bbox_page or plan.prepared.target_bbox_page
                    tier0[proof(plan.new_form, [box])] += 1
                except fork.FormEditRefused as exc:
                    tier0[f"refused:{exc.code}:{exc.detail if exc.code == 'text' else ''}"] += 1
                try:
                    text = text or glyph_text.read_form_text(file.doc, occ)
                    exact = glyph_text.plan_exchange(text, target.text, replacement, target.origin)
                    exchange[proof(exact.new_form, list(exact.boxes))] += 1
                except fork.FormEditRefused as exc:
                    exchange[f"refused:{exc.code}"] += 1
    except fork.FormEditRefused as exc:
        tier0[f"occurrence_refused:{exc.code}"] += 1
        exchange[f"occurrence_refused:{exc.code}"] += 1
    return +tier0, +exchange


def probe_vectors(file: File, occ, count: int, elsewhere: int | None) -> tuple[Counter, Counter]:
    import fitz
    import numpy as np

    from model.form_proto import edits, fork, style, topology
    from model.vector_paths.scan import PAINT_NAMES, PathFlag

    deleted: Counter = Counter()
    moved: Counter = Counter()
    try:
        source = edits.index_form(file.doc, occ)
    except fork.FormEditRefused as exc:
        deleted[f"occurrence_refused:{exc.code}:{exc.detail if exc.code == 'scan' else ''}"] += 1
        return deleted, moved
    index = source.index
    rows = np.flatnonzero((index.paths["flags"].astype(np.int64) & int(PathFlag.EDITABLE)) != 0)
    deleted["paths"], deleted["editable_paths"] = len(index.paths), len(rows)
    widths = style.form_line_widths(source)
    to_visual = edits.visual_frame(file.doc[occ.page_index]).quarter_turn
    # the fork renames, it never reorders: the edited occurrence is the one at the same place of the walk
    place = topology.walk_page(file.doc, occ.page_index).occurrences.index(occ)

    def segments_of(ix, row):
        s = ix.segments[ix.segments["path"] == row]
        return np.stack([s["x0"], s["y0"], s["x1"], s["y1"]], axis=1).astype(np.float64)

    for row in rows[np.unique(np.linspace(0, len(rows) - 1, min(count, len(rows))).astype(int))] if len(rows) else []:
        mask = np.zeros(len(index.paths), dtype=bool)
        mask[row] = True
        lines = segments_of(index, row)
        stroked = PAINT_NAMES[int(index.paths["paint"][row])] in style.STROKES
        if stroked and not np.isfinite(widths[row]):
            deleted["not_judged:unknown_width"] += 1
            continue
        corners = len(lines) > 1
        reach = float(widths[row]) * (5.0 if corners else 0.75) if stroked else 0.0  # miter limit 10; a square cap
        x, y = lines[:, [0, 2]], lines[:, [1, 3]]
        rect = fitz.Rect(x.min() - reach, y.min() - reach, x.max() + reach, y.max() + reach)
        old_box = tuple(rect * to_visual)
        new_box = tuple((rect + (*SHIFT, *SHIFT)) * to_visual)

        def rescan(doc, page_number):
            return edits.index_form(doc, topology.walk_page(doc, page_number).occurrences[place]).index

        def gone(doc, page_number, row=row):
            now = rescan(doc, page_number)
            keep = index.segments["path"] != row
            same = len(now.paths) == len(index.paths) - 1 and len(now.segments) == int(keep.sum())
            fields = ("x0", "y0", "x1", "y1")
            return "" if same and all(np.array_equal(now.segments[f], index.segments[f][keep]) for f in fields) else "rescan"

        def shifted(doc, page_number, row=row):
            now = rescan(doc, page_number)
            if len(now.segments) != len(index.segments):
                return "rescan"
            mine = index.segments["path"] == row
            for field, delta in zip(("x0", "y0", "x1", "y1"), (*SHIFT, *SHIFT), strict=True):
                off = now.segments[field].astype(np.float64) - index.segments[field] - np.where(mine, delta, 0.0)
                if np.abs(off[~mine]).max(initial=0.0) > 0 or np.abs(off[mine]).max(initial=0.0) > 1e-3:
                    return "rescan"
            return ""

        kept = {}
        for tally, make, check, boxes in (
            (deleted, lambda: edits.delete_paths(source, mask), gone, [old_box]),  # noqa: B023
            (moved, lambda: edits.move_paths(source, mask, *SHIFT), shifted, [old_box, new_box]),  # noqa: B023
        ):
            tally["attempted"] += 1
            try:
                data = make()
            except fork.FormEditRefused as exc:
                tally[f"refused:{exc.code}"] += 1
                continue
            verdict, renders = judge(file, occ, data, boxes, check, elsewhere)
            if tally is deleted:
                kept = renders
            elif verdict == "ok":
                dpi, before = file.before(occ.page_index)
                step = (fitz.Point(SHIFT) * to_visual - fitz.Point(0, 0) * to_visual) * (dpi / 72)
                if not kept or any(moved_ink_differs(before[e], kept[e], renders[e], tuple(step)) for e in renders):
                    verdict = "moved_ink_differs"
            tally[verdict] += 1
    return deleted, moved


def probe_file(path: Path, args: argparse.Namespace) -> dict:
    import fitz

    from model.form_proto import topology

    fitz.TOOLS.mupdf_display_errors(False)
    totals = {"text_tier0": Counter(), "text_exchange": Counter(), "delete": Counter(), "move": Counter()}
    with tempfile.TemporaryDirectory() as folder:
        file = File(path, Path(folder))
        reader = topology.FormReader(file.doc)
        walks = [topology.walk_page(file.doc, n, reader=reader) for n in range(min(len(file.doc), MAX_WALKED_PAGES))]
        pages_of: dict[int, list[int]] = {}
        for number, walk in enumerate(walks):
            for occ in walk.occurrences:
                pages_of.setdefault(occ.leaf.xref, []).append(number)
        for kind in ("text", "vector"):
            done: set[int] = set()
            for walk in walks:
                for occ in walk.occurrences:
                    leaf = occ.leaf
                    has = leaf.content.shows if kind == "text" else leaf.content.paints
                    if not has or leaf.xref in done or len(done) >= args.forms:
                        continue
                    done.add(leaf.xref)
                    elsewhere = next((n for n in pages_of[leaf.xref] if n != occ.page_index), None)
                    shared = "shared_form" if len(pages_of[leaf.xref]) > 1 else "single_use_form"
                    if kind == "text":
                        shipped, exchanged = probe_text(file, occ, args.lines, args.runs, elsewhere)
                        totals["text_tier0"].update({**shipped, "occurrences": 1, shared: 1})
                        totals["text_exchange"].update({**exchanged, "occurrences": 1, shared: 1})
                    else:
                        gone, moved = probe_vectors(file, occ, args.paths, elsewhere)
                        totals["delete"].update({**gone, "occurrences": 1, shared: 1})
                        totals["move"].update(moved)
    return {"status": "ok", **{k: dict(v) for k, v in totals.items()}}


def _child(path: Path, args: argparse.Namespace) -> dict:
    command = [
        sys.executable, str(Path(__file__).resolve()), "--child", str(path), "--lines", str(args.lines), "--runs",
        str(args.runs), "--forms", str(args.forms), "--paths", str(args.paths),
    ]
    try:
        done = subprocess.run(command, capture_output=True, timeout=args.timeout, check=False, stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        return {"status": "timeout"}
    try:
        return json.loads(done.stdout.decode("utf-8").strip().splitlines()[-1])
    except (ValueError, IndexError):
        last = (done.stderr.decode("utf-8", "replace").strip().splitlines() or [""])[-1]
        return {"status": "crash", "code": done.returncode, "error": last.split(":")[0][:60]}


def summarize(rows: list[dict]) -> dict:
    total = {k: Counter() for k in ("text_tier0", "text_exchange", "delete", "move")}
    for row in rows:
        for key, counter in total.items():
            counter.update(row.get(key, {}))
    files = {k: sum(bool(r.get(k, {}).get("ok")) for r in rows) for k in total}
    return {
        "files": len(rows), "status": dict(Counter(r["status"] for r in rows)), "files_with_a_proved_edit": files,
        **{k: dict(v.most_common()) for k, v in total.items()},
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("folder", nargs="?", type=Path)
    parser.add_argument("--child", type=Path)
    parser.add_argument("--out", type=Path)
    parser.add_argument("--census", type=Path, help="rows.jsonl of census_form_topology.py: probe only files it lists")
    parser.add_argument("--only", nargs="*", default=[], help="SHA-256 prefixes")
    parser.add_argument("--every", type=int, default=1, help="keep one file of every N of the largest group")
    parser.add_argument("--lines", type=int, default=4)
    parser.add_argument("--runs", type=int, default=4)
    parser.add_argument("--forms", type=int, default=2)
    parser.add_argument("--paths", type=int, default=3)
    parser.add_argument("--timeout", type=float, default=240.0)
    parser.add_argument("--workers", type=int, default=4)
    args = parser.parse_args()
    if args.child is not None:
        print(json.dumps(probe_file(args.child, args)))
        return 0
    if args.folder is None or args.out is None:
        parser.error("a folder and --out are required")
    listed: dict[str, str] | None = None
    if args.census is not None:
        census = [json.loads(line) for line in args.census.read_text(encoding="utf-8").splitlines()]
        census = [r for r in census if r["status"] == "ok" and r["counts"].get("occ_editable_content")]
        largest = Counter(r["group"] for r in census).most_common(1)[0][0]
        thinned = sorted(r["sha256_16"] for r in census if r["group"] == largest)[:: args.every]
        listed = {r["sha256_16"]: r["group"] for r in census if r["group"] != largest or r["sha256_16"] in thinned}
    files: dict[str, Path] = {}
    for path in sorted(args.folder.rglob("*")):
        if path.suffix.lower() == ".pdf" and path.is_file():
            sha = hashlib.sha256(path.read_bytes()).hexdigest()
            if (listed is None or sha[:16] in listed) and (not args.only or any(sha.startswith(p) for p in args.only)):
                files.setdefault(sha, path)
    args.out.mkdir(parents=True, exist_ok=True)
    with ThreadPoolExecutor(args.workers) as pool:
        results = list(pool.map(lambda p: _child(p, args), files.values()))
    rows = [{"sha256_16": sha[:16], "group": (listed or {}).get(sha[:16], ""), **row}
            for sha, row in zip(files, results, strict=True)]
    (args.out / "rows.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    summary = summarize(rows)
    (args.out / "summary.json").write_text(json.dumps(summary, indent=1), encoding="utf-8")
    print(json.dumps(summary, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
