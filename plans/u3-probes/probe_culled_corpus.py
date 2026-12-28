"""U3 probe: the culled replay of probe_culled_replay.py against the full raster, over many files.

A view is ``admitted`` by the rule of ``image_uses.py`` (no Type 3 glyphs; no image whose kept copy a skipped use could
have made different).  ``old_rule`` counts the views the first rule admitted (no image outside the view at all).
Cold pages are compared with ``page.get_pixmap``.  Every other page is compared "warm" with the full raster of the SAME
recording, both starting with the store that recording leaves at twice the scale: a page run loads image objects of its
own, so page and recording already differ from each other in a warm store (``page_vs_list``), whole page against whole page.
Every view is compared byte for byte (no tolerance).  ``cropped`` counts the views where rendering straight
into a view-sized canvas (``get_pixmap(clip=)``, the refused direct clip) differs, so a zero is not idle.
MuPDF's store is emptied before every raster: a scaled image left in it changes the NEXT full raster of the same
page too (bug1749563.pdf p1: full against full differs), which says nothing about culling.
Files run in child interpreters of CHUNK files, each with a time limit, so one file that hangs or crashes MuPDF
costs its chunk only and is named.
Run: ... probe_culled_corpus.py SECONDS PAGES_PER_FILE FILE_LIST.txt
"""
from __future__ import annotations

import random
import re
import subprocess
from concurrent.futures import ThreadPoolExecutor
import sys
import time
from pathlib import Path

import fitz

sys.path.insert(0, str(Path(__file__).resolve().parent))
from culled_raster import culled  # noqa: E402
from image_uses import image_uses, order_free_images, view_is_safe  # noqa: E402

MAX_PIXELS = 12_000_000
CHUNK, CHUNK_SECONDS, JOBS = 20, 20, 4


def child(budget: float, per_file: int, names: list[str]) -> int:
    rng = random.Random(names[0])
    start = time.perf_counter()
    files = pages = admitted = page_vs_list = old_rule = refused_differs = views = wrong = cropped = skipped = blank = 0
    for name in names:
        print("AT", name, flush=True)
        if time.perf_counter() - start > budget:
            print("BUDGET STOP before", Path(name).name)
            break
        try:
            doc = fitz.open(name)
            count = len(doc) if doc.is_pdf else 0
        except Exception:  # noqa: BLE001 - a corpus file may be damaged
            skipped += 1
            continue
        files += count > 0
        for index in sorted(rng.sample(range(count), min(per_file, count))):
            if time.perf_counter() - start > budget:
                break
            try:
                page = doc[index]
                listing = page.get_displaylist(annots=True)
                scale = rng.choice((1.0, 1.5, 2.25, 3.0, 3.375))
                if page.rect.width * page.rect.height * scale * scale > MAX_PIXELS:
                    scale = (MAX_PIXELS / (page.rect.width * page.rect.height)) ** 0.5
                matrix = fitz.Matrix(scale, scale)
                uses, type3 = image_uses(page, listing)
                free = order_free_images(uses, scale, page.rect)
                warm = pages % 2 == 1

                def start_store(page=page, scale=scale, warm=warm):
                    fitz.TOOLS.store_shrink(100)
                    if warm:
                        larger = min(2 * scale, (MAX_PIXELS / (page.rect.width * page.rect.height)) ** 0.5)
                        listing.get_pixmap(matrix=fitz.Matrix(larger, larger), alpha=False)

                start_store()
                full = (listing if warm else page).get_pixmap(matrix=matrix, alpha=False)
                if warm:
                    start_store()
                    page_vs_list += page.get_pixmap(matrix=matrix, alpha=False).samples != full.samples
                pages += 1
                for _ in range(3):
                    w, h = max(1, full.width // 3), max(1, full.height // 3)
                    x, y = full.x + rng.randint(0, full.width - w), full.y + rng.randint(0, full.height - h)
                    box = fitz.IRect(x, y, x + w, y + h)
                    want = fitz.Pixmap(fitz.csRGB, box, False)
                    want.copy(full, box)
                    views += 1
                    ok = not type3 and view_is_safe(uses, free, fitz.Rect(box) / scale)
                    old_rule += all(use.box.intersects(fitz.Rect(box) / scale) for use in uses)
                    admitted += ok
                    blank += len(set(want.samples)) == 1
                    start_store()
                    if culled(listing, scale, box).samples != want.samples:
                        wrong += ok
                        refused_differs += not ok
                        print(f"  {'DIFFERS' if ok else 'refused view DIFFERS'} {Path(name).name} p{index + 1} scale={scale:.3f} {tuple(box)}", flush=True)
                    fitz.TOOLS.store_shrink(100)
                    direct = listing.get_pixmap(matrix=matrix, alpha=False, clip=fitz.Rect(box) / scale)
                    cropped += (direct.irect != box) or direct.samples != want.samples
            except Exception as exc:  # noqa: BLE001
                skipped += 1
                print(f"  {Path(name).name} p{index + 1}: {type(exc).__name__} {exc}"[:200])
    print(f"files={files} pages={pages} views={views} admitted={admitted} old_rule={old_rule} blank={blank} culled_differs={wrong} refused_differs={refused_differs} page_vs_list={page_vs_list} direct_differs={cropped} skipped={skipped}")
    return 1 if wrong else 0


def run_chunk(per_file: str, chunk: list[str]) -> tuple[list[str], int | str]:
    try:
        run = subprocess.run([sys.executable, __file__, "child", per_file, *chunk], stdout=subprocess.PIPE,
                             stderr=subprocess.DEVNULL, timeout=CHUNK_SECONDS + 10)
        return run.stdout.decode("utf-8", "replace").splitlines(), run.returncode
    except subprocess.TimeoutExpired as exc:
        return (exc.stdout or b"").decode("utf-8", "replace").splitlines(), "timeout"


def main() -> int:
    if sys.argv[1] == "child":
        return child(CHUNK_SECONDS, int(sys.argv[2]), sys.argv[3:])
    sys.stdout.reconfigure(encoding="utf-8")
    start, total, lost = time.perf_counter(), {}, []
    names = Path(sys.argv[3]).read_text(encoding="utf-8").splitlines()
    chunks = [names[at:at + CHUNK] for at in range(0, len(names), CHUNK)]
    done = 0

    def timed(chunk):
        return run_chunk(sys.argv[2], chunk) if time.perf_counter() - start < float(sys.argv[1]) else None

    with ThreadPoolExecutor(JOBS) as pool:
        for chunk, result in zip(chunks, pool.map(timed, chunks), strict=True):
            if result is None:
                continue
            out, code = result
            done += len(chunk)
            for line in out:
                if "DIFFERS" in line or "BUDGET" in line:
                    print(line, flush=True)
            if out and "culled_differs=" in out[-1]:
                for key, value in re.findall(r"(\w+)=(\d+)", out[-1]):
                    total[key] = total.get(key, 0) + int(value)
            else:
                at = [line[3:] for line in out if line.startswith("AT ")]
                lost.append((code, at[-1] if at else "?"))
    print(f"given={done}/{len(names)}", total, "chunks lost at", lost)
    return 1 if total.get("culled_differs") else 0


if __name__ == "__main__":
    raise SystemExit(main())
