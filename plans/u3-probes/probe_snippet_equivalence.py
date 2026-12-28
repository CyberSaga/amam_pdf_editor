"""U3 probe: does visible_clip_texts give, for every search hit, the text of a page run of its own?

Compared as strings with ``page.get_text("text", clip=, sort=True)``; ``plain`` counts the hits a plain
display list (no tile around the recording) would get wrong.
Run: ... probe_snippet_equivalence.py SECONDS FILE=NEEDLE [FILE=NEEDLE ...]
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
import fitz  # noqa: E402

import model.fitz_setup  # noqa: E402,F401
from model import page_content_text as pct  # noqa: E402

HITS_PER_PAGE = 40


def plain(page: fitz.Page, clips: list[fitz.Rect]) -> list[str]:
    rotation = page.rotation
    if rotation:
        page.set_rotation(0)
    try:
        recording = page.get_displaylist().this
    finally:
        if rotation:
            page.set_rotation(rotation)
    return [page.get_text("text", textpage=pct._replayed_textpage(page, recording, c), sort=True) for c in clips]


def main() -> int:
    budget = float(sys.argv[1])
    start = time.perf_counter()
    files = pages_hit = hits = wrong = plain_wrong = fallbacks = failed = 0
    old = new = 0.0
    # a silent fall back to the slow path would make "equal" say nothing
    pct.logger.debug = lambda *a, **k: globals().__setitem__("FELL", globals().get("FELL", 0) + 1)
    for spec in sys.argv[2:]:
        if time.perf_counter() - start > budget:
            print("BUDGET STOP before", spec)
            break
        name, needle = spec.rsplit("=", 1)
        try:
            doc = fitz.open(name)
            count = len(doc)
        except Exception:  # noqa: BLE001 - a corpus file may be damaged
            failed += 1
            continue
        files += 1
        for index in sorted(range(count), key=lambda i: (i % 7, i)):
            if time.perf_counter() - start > budget:
                print("BUDGET STOP in", Path(name).name)
                break
            try:
                page = doc[index]
                clips = [h + (-10, -5, 10, 5) for h in pct.visible_search(page, needle)[:HITS_PER_PAGE]]
                if len(clips) < 2:
                    continue
                t0 = time.perf_counter()
                a = [page.get_text("text", clip=c, sort=True) for c in clips]
                t1 = time.perf_counter()
                b = pct.visible_clip_texts(page, clips)
                t2 = time.perf_counter()
                c = plain(page, clips)
            except Exception as exc:  # noqa: BLE001
                print(f"  {Path(name).name} p{index + 1}: {type(exc).__name__} {exc}")
                continue
            pages_hit += 1
            hits += len(clips)
            old, new = old + t1 - t0, new + t2 - t1
            bad = sum(x != y for x, y in zip(a, b, strict=True))
            wrong += bad
            plain_wrong += sum(x != y for x, y in zip(a, c, strict=True))
            if bad:
                print(f"  MISMATCH {Path(name).name} p{index + 1}: {bad}")
    fallbacks = globals().get("FELL", 0)
    print(f"files={files} not_opened={failed} pages={pages_hit} hits={hits} mismatch={wrong} plain_list_mismatch={plain_wrong} "
          f"fallbacks={fallbacks} per_hit={old:.2f}s once={new:.2f}s")
    return 1 if wrong else 0


if __name__ == "__main__":
    raise SystemExit(main())
