"""U3 probe: where the first search spends its time (no App, no Qt), one arm per process so no arm warms another.

Run: .venv/Scripts/python.exe plans/u3-probes/probe_search.py old|new FILE NEEDLE [max_pages]
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
import fitz  # noqa: E402

import model.fitz_setup  # noqa: E402,F401
from model.page_content_text import visible_clip_texts, visible_search  # noqa: E402

arm, name, needle = sys.argv[1:4]
doc = fitz.open(name)
pages = min(len(doc), int(sys.argv[4])) if len(sys.argv) > 4 else len(doc)
search = snippets = 0.0
hits = 0
for i in range(pages):
    page = doc[i]
    t0 = time.perf_counter()
    clips = [h + (-10, -5, 10, 5) for h in visible_search(page, needle)]
    t1 = time.perf_counter()
    if arm == "old":
        for clip in clips:
            page.get_text("text", clip=clip, sort=True)
    else:
        visible_clip_texts(page, clips)
    t2 = time.perf_counter()
    search, snippets, hits = search + t1 - t0, snippets + t2 - t1, hits + len(clips)
print(f"{arm} {Path(name).name} {needle!r}: pages={pages} hits={hits} search={search:.2f}s snippets={snippets:.2f}s "
      f"total={search + snippets:.2f}s")
