"""U4 census: how Form XObjects nest, transform and are shared in a folder of PDFs (read only).

    .venv\\Scripts\\python.exe scripts/census_form_topology.py test_files --out tmp/u4_census

One child process per distinct file (SHA-256) with a timeout, so a damaged file costs one row.  ``rows.jsonl`` holds one row
per file, named by hash and top folder only (no file name, no document text); ``summary.json`` holds the aggregate.  Every
file ends in exactly one status, so each count has its denominator: ok, locked, not_openable, budget, timeout, crash.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
import subprocess
import sys
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

NAMED_STATE = ("ExtGState", "Font", "ColorSpace", "Pattern")
SCAN_OBJECTS = 200_000  # objects searched for forms reached without a Do


def matrix_class(m: tuple[float, ...]) -> str:
    a, b, c, d = m[:4]
    size = max(abs(a), abs(b), abs(c), abs(d))
    det = a * d - b * c
    if size == 0 or not abs(det) > 1e-12:
        return "singular"
    eps = 1e-6 * size
    if abs(a * c + b * d) > 1e-6 * size * size:
        return "sheared"
    kind = "axis" if abs(b) <= eps and abs(c) <= eps else "quarter" if abs(a) <= eps and abs(d) <= eps else "rotated"
    if det < 0:
        return f"{kind}_reflected"
    if abs(math.hypot(a, b) - math.hypot(c, d)) > eps:
        return f"{kind}_nonuniform"
    if kind == "axis" and abs(a - 1) <= 1e-6:
        return "translation" if any(abs(v) > 1e-6 for v in m[4:]) else "identity"
    return f"{kind}_uniform" if a > 0 or kind != "axis" else "half_turn"


def _reached_without_do(doc, topology) -> dict[str, set[int]]:
    """Form xrefs an annotation appearance, a soft mask, a tiling pattern or a Type 3 font leads to."""
    found: dict[str, set[int]] = {"appearance": set(), "softmask": set(), "pattern": set(), "type3": set()}
    reader = topology.FormReader(doc, coalesce=True)
    for xref in range(1, min(doc.xref_length(), SCAN_OBJECTS)):
        try:
            text = doc.xref_object(xref, compressed=True)
        except (RuntimeError, ValueError):
            continue
        if "/AP" in text:
            states = [(topology.object_items(doc, xref)).get("/AP")]
            for _ in range(2):  # /AP -> /N -> an optional dictionary of states
                following = []
                for value in states:
                    target = topology.reference(value)
                    if target is not None and doc.xref_is_stream(target):
                        found["appearance"].add(target)
                    else:
                        following += list((topology.dict_items(doc, value) or {}).values())
                states = following
            found["appearance"].update(t for t in map(topology.reference, states) if t is not None and doc.xref_is_stream(t))
        if "/Luminosity" in text or "/Alpha" in text:
            found["softmask"].update(int(m) for m in re.findall(r"/G (\d+) \d+ R", text))
        for mark, kind in (("/PatternType 1", "pattern"), ("/Type3", "type3")):
            if mark in text:
                found[kind].update(reader.xobjects(topology.object_items(doc, xref).get("/Resources")).values())
    return found


def census_file(path: Path) -> dict:
    import fitz

    from model.form_proto import fork, topology

    fitz.TOOLS.mupdf_display_errors(False)
    try:
        doc = fitz.open(path)
        if doc.needs_pass:
            return {"status": "locked"}
        if not doc.is_pdf:
            return {"status": "not_openable", "why": "not a pdf"}
        pages = len(doc)
    except Exception as exc:  # noqa: BLE001 - a damaged file is a row, not a stop
        return {"status": "not_openable", "why": type(exc).__name__}
    reader = topology.FormReader(doc, coalesce=True)
    out: Counter[str] = Counter()
    depths: Counter[int] = Counter()
    matrices: Counter[str] = Counter()
    refusals: Counter[str] = Counter()
    uses: Counter[int] = Counter()  # occurrences per form object, over the document
    page_uses: dict[int, set[int]] = {}
    repeated_on_a_page: set[int] = set()
    broken_pages = 0
    for number in range(pages):
        try:
            walk = topology.walk_page(doc, number, reader=reader)
        except topology.TopologyLimit as exc:
            return {"status": "budget", "why": str(exc), "pages": pages}
        except Exception:  # noqa: BLE001
            broken_pages += 1
            continue
        here = Counter(o.leaf.xref for o in walk.occurrences)
        form_shows = sum(o.leaf.content.shows for o in walk.occurrences)
        form_paints = sum(o.leaf.content.paints for o in walk.occurrences)
        out["pages_with_forms"] += bool(here)
        out["cycles"] += walk.cycles
        out["unresolved_do"] += walk.unresolved
        out["image_do"] += walk.images
        out["direct_shows"] += walk.direct.shows
        out["direct_paints"] += walk.direct.paints
        out["form_shows"] += form_shows
        out["form_paints"] += form_paints
        out["pages_text_only_in_forms"] += bool(form_shows and not walk.direct.shows)
        out["pages_paths_only_in_forms"] += bool(form_paints and not walk.direct.paints)
        for xref, count in here.items():
            uses[xref] += count
            page_uses.setdefault(xref, set()).add(number)
            if count > 1:
                repeated_on_a_page.add(xref)
        for occ in walk.occurrences:
            depths[occ.depth] += 1
            matrices[matrix_class(occ.to_user)] += 1
            why = fork.chain_refusal(occ)
            refusals["forkable" if why is None else why.code] += 1
            leaf, call = occ.leaf, occ.links[-1].call
            out["occ_editable_content"] += bool(leaf.content.shows or leaf.content.paints)
            out["occ_nonidentity_form_matrix"] += leaf.matrix != topology.IDENTITY
            out["occ_without_own_resources"] += not leaf.own_resources
            out["occ_optional_content"] += any(k.call.in_oc or "/OC" in k.form.keys for k in occ.links)
            out["occ_transparency_group"] += "/Group" in leaf.keys
            out["occ_clipped_at_do"] += any(k.call.clipped for k in occ.links)
            out["occ_numeric_state"] += any(not op.names and op.key not in ("fill", "stroke", "fill+", "stroke+")
                                            for op in call.state)
            for category in NAMED_STATE:
                out[f"occ_named_{category}"] += any(c == category for op in call.state for c, _ in op.names)
    painted = set(uses)
    shared = {x for x, n in uses.items() if n > 1}
    try:
        elsewhere = _reached_without_do(doc, topology)
    except Exception:  # noqa: BLE001
        elsewhere = {}
        out["reach_scan_failed"] += 1
    facts = {x: reader.form(x) for x in painted}
    out.update({
        "forms_painted": len(painted),
        "forms_shared": len(shared),
        "forms_repeated_on_a_page": len(repeated_on_a_page),
        "forms_on_several_pages": sum(len(p) > 1 for p in page_uses.values()),
        "forms_shared_with_text": sum(facts[x].content.shows > 0 for x in shared),
        "forms_shared_with_paths": sum(facts[x].content.paints > 0 for x in shared),
        "forms_with_text": sum(f.content.shows > 0 for f in facts.values()),
        "forms_with_paths": sum(f.content.paints > 0 for f in facts.values()),
        **{f"painted_and_{kind}": len(found & painted) for kind, found in elsewhere.items()},
    })
    return {
        "status": "ok", "pages": pages, "broken_pages": broken_pages, "counts": {k: v for k, v in out.items() if v},
        "depths": dict(depths), "matrices": dict(matrices), "refusals": dict(refusals),
        "max_uses": max(uses.values(), default=0),
    }


def _child(path: Path, timeout: float) -> dict:
    command = [sys.executable, str(Path(__file__).resolve()), "--child", str(path)]
    try:
        done = subprocess.run(command, capture_output=True, timeout=timeout, check=False, stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        return {"status": "timeout"}
    try:
        return json.loads(done.stdout.decode("utf-8").strip().splitlines()[-1])
    except (ValueError, IndexError):
        return {"status": "crash", "code": done.returncode}


def summarize(rows: list[dict]) -> dict:
    groups: dict[str, dict] = {}
    for name in ["all", *sorted({r["group"] for r in rows})]:
        chosen = [r for r in rows if name in ("all", r["group"])]
        ok = [r for r in chosen if r["status"] == "ok"]
        merged = {key: Counter() for key in ("counts", "depths", "matrices", "refusals")}
        for row in ok:
            for key, total in merged.items():
                total.update({str(k): v for k, v in row[key].items()})
        groups[name] = {
            "files": len(chosen), "status": dict(Counter(r["status"] for r in chosen)),
            "pages": sum(r["pages"] for r in ok), "broken_pages": sum(r["broken_pages"] for r in ok),
            "files_with_forms": sum(bool(r["depths"]) for r in ok),
            "files_with_shared_forms": sum(r["max_uses"] > 1 for r in ok),
            "files_nested": sum(any(int(d) > 1 for d in r["depths"]) for r in ok),
            "max_depth": max((int(d) for r in ok for d in r["depths"]), default=0),
            "max_uses_of_one_form": max((r["max_uses"] for r in ok), default=0),
            **{key: dict(total.most_common()) for key, total in merged.items()},
        }
    return groups


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", nargs="?", type=Path)
    parser.add_argument("--child", type=Path)
    parser.add_argument("--out", type=Path)
    parser.add_argument("--timeout", type=float, default=300.0)
    parser.add_argument("--workers", type=int, default=6)
    args = parser.parse_args()
    if args.child is not None:
        print(json.dumps(census_file(args.child)))
        return 0
    if args.folder is None or args.out is None:
        parser.error("a folder and --out are required")
    files: dict[str, tuple[Path, str]] = {}
    seen = 0
    for path in sorted(args.folder.rglob("*")):
        if path.suffix.lower() == ".pdf" and path.is_file():
            seen += 1
            parts = path.relative_to(args.folder).parts
            group = parts[0] if len(parts) > 1 else "top"
            files.setdefault(hashlib.sha256(path.read_bytes()).hexdigest(), (path, group))
    args.out.mkdir(parents=True, exist_ok=True)
    with ThreadPoolExecutor(args.workers) as pool:
        results = list(pool.map(lambda item: _child(item[1][0], args.timeout), files.items()))
    rows = [{"sha256_16": sha[:16], "group": group, **row}
            for (sha, (_, group)), row in zip(files.items(), results, strict=True)]
    (args.out / "rows.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    summary = {"files_seen": seen, "distinct": len(files), "groups": summarize(rows)}
    (args.out / "summary.json").write_text(json.dumps(summary, indent=1), encoding="utf-8")
    print(json.dumps({k: summary["groups"]["all"][k] for k in ("files", "status", "files_with_forms")}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
