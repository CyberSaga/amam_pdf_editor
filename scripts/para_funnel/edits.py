"""Where a case clicks and what it types: fixed rules, no text of the document in any record.

The click point comes from the flag-OFF index, so what A2 can group does not decide what is tried.  Right-to-left, Korean,
rotated-page and form text stays in: a refusal is a result.
"""
from __future__ import annotations

import re

import fitz

from model.geometry import unrotated_to_visual_point
from model.paragraph_grouping import is_cjk
from model.text_block import extract_page_entry
from scripts.para_funnel.split import seeded

MIN_CHARS = 8
KINDS = ("repeat", "drop", "novel")
SHAPES = ("multi", "single")


def compact(text: str) -> str:
    """Text without white space and zero-width characters: what a glyph check can compare."""
    return re.sub("[\\s\u200b\u200c\u200d\u2060\ufeff]+", "", text)


def click_points(page: fitz.Page, number: int, sha: str) -> list[dict]:
    """At most one several-line and one single-line paragraph of the page, by the seed of the file."""
    entry = extract_page_entry(number, page)
    runs = {run.span_id: run for run in entry.spans}
    by_shape: dict[str, list[tuple[str, fitz.Point]]] = {shape: [] for shape in SHAPES}
    for paragraph in entry.paragraphs:
        members = [runs[r] for r in paragraph.run_ids if r in runs and runs[r].text.strip()]
        if paragraph.rotation != 0 or not members or len(compact(paragraph.text)) < MIN_CHARS:
            continue
        shape = "multi" if max(r.origin.y for r in members) - min(r.origin.y for r in members) > 0.5 * members[0].size else "single"
        box = members[len(members) // 2].bbox
        by_shape[shape].append((paragraph.paragraph_id, fitz.Point((box.x0 + box.x1) / 2, (box.y0 + box.y1) / 2)))
    out = []
    for shape, found in by_shape.items():
        if found:
            paragraph_id, point = seeded("click", sha, number, shape).choice(sorted(found, key=lambda item: item[0]))
            seen = unrotated_to_visual_point(page, point)
            out.append({"shape": shape, "x": round(seen.x, 3), "y": round(seen.y, 3)})
    return out


def edited(text: str, kind: str, sha: str) -> str | None:
    """The new text; ``None`` when the rule finds nothing to change.

    ``repeat`` types a word of the paragraph a second time (every glyph is there), ``drop`` removes a word, ``novel`` types
    one character the paragraph does not hold (its glyph may be missing from a subset).  The first word is never touched.
    """
    words = [m for m in re.finditer(r"[^\s]+", text)]
    choose = seeded("edit", sha, kind)
    if len(words) >= 4 and not any(is_cjk(c) for c in text):
        word = words[choose.randrange(1, len(words) - 1)]
        at, piece, gap = word.start(), word.group(), " "
        rest = text[word.end() + 1 :]
    else:
        inner = [i for i in range(3, len(text) - 2) if not text[i - 1 : i + 2].isspace() and text[i].isalnum()]
        if not inner:
            return None
        at = choose.choice(inner)
        piece, gap, rest = text[at], "", text[at + 1 :]
    if kind == "repeat":
        return text[:at] + piece + gap + text[at:]
    if kind == "drop":
        return text[:at] + rest
    pool = "圖驗審核甲乙丙丁" if any(is_cjk(c) for c in text) else "QXZJKWVqxzjkwv7384"
    fresh = next((c for c in pool if c not in text), None)
    return None if fresh is None else text[:at] + fresh + text[at:]
