"""Synthetic pages with a known answer, sent through the same children as the corpus.

Positive: the reference paragraph of A2's own tests in the stream shapes of five producers must be edited (``done``), with and
without a planted OCR layer.  Negative: a page whose text stream a second page shows must be refused and left alone.
"""
from __future__ import annotations

import hashlib
from pathlib import Path

import fitz

from scripts.para_funnel.edits import click_points
from test_scripts import a2_paragraph_fixtures as fx


def _case(folder: Path, name: str, doc: fitz.Document, lane: str, expect: str) -> dict:
    path = folder / f"{name}.pdf"
    if not path.exists():
        doc.save(path)
    sha = hashlib.sha256(path.read_bytes()).hexdigest()[:16]
    with fitz.open(path) as saved:
        # The longest paragraph is the item A2's tests edit; the seed of the file must not choose a heading here.
        point = next(p for p in click_points(saved[0], 0, sha) if p["shape"] == "multi")
    return {"key": f"{name}:{lane}", "path": path.name, "sha": sha, "page": 0, **point, "kind": "repeat", "lane": lane, "expect": expect}


def control_cases(folder: Path) -> list[dict]:
    folder.mkdir(parents=True, exist_ok=True)
    out = []
    for shape in sorted(fx.SHAPES):
        with fx.build(fx.plain_page([(fx.ITEM_1, 300.0)]), shape) as doc:
            out += [_case(folder, shape, doc, lane, "done") for lane in ("on", "ocr")]
    with fx.build(fx.plain_page([(fx.ITEM_1, 300.0)]), "acrobat") as doc:
        doc.new_page()
        doc.xref_set_key(doc[1].xref, "Contents", f"{doc[0].get_contents()[0]} 0 R")
        doc.xref_set_key(doc[1].xref, "Resources", doc.xref_get_key(doc[0].xref, "Resources")[1])
        with fitz.open("pdf", doc.tobytes(garbage=0, no_new_id=True)) as shared:
            out.append(_case(folder, "shared_stream", shared, "on", "refused:shared_content_stream"))
    return out
