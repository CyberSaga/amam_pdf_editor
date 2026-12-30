"""Which files A2 was tuned on, and which file goes into the frozen sample.

``a2_seen.json`` lists the files (first 16 hex digits of the SHA-256) that A2's scoring script and probes opened, or that
its notes name.  It was rebuilt from A2's own scripts with their seeds; the rebuilt sizes 66, 88 and 155 equal the sizes
A2 wrote down.  Everything else is held out.  The split is made of file identity only, before any result exists.
"""
from __future__ import annotations

import hashlib
import json
import random
from collections import defaultdict
from collections.abc import Iterable, Sequence
from functools import lru_cache
from pathlib import Path

from scripts.layout_census.report import SYNTHETIC_TREES, family

SEEN_FILE = Path(__file__).with_name("a2_seen.json")
SEED = 20261225
TUNED, HOLDOUT = "tuned", "holdout"


@lru_cache(maxsize=1)
def seen() -> frozenset[str]:
    return frozenset(json.loads(SEEN_FILE.read_text(encoding="utf-8"))["sha16"])


def role(sha16: str) -> str:
    return TUNED if sha16 in seen() else HOLDOUT


def seeded(*parts: object) -> random.Random:
    """The same choice on every machine and Python version (``hash`` is salted, this is not)."""
    return random.Random(hashlib.sha256("|".join(map(str, (SEED, *parts))).encode()).digest())


def natural_rows(census: Iterable[dict]) -> list[dict]:
    """One row per distinct natural file of a census; synthetic trees and byte-identical copies are left out."""
    rows = [r for r in census if r["tree"] not in SYNTHETIC_TREES and r["status"] != "duplicate"]
    for row in rows:
        row["family"] = family(row.get("producer", ""), row.get("creator", ""))
        row["role"] = role(row["sha"])
    return rows


def stratified(rows: Sequence[dict], per_stratum: int) -> list[dict]:
    """Up to ``per_stratum`` files of every (producer family, role) that has text, in a seeded order."""
    strata: dict[tuple[str, str], list[dict]] = defaultdict(list)
    for row in rows:
        if row["status"] == "ok" and row["paras"]:
            strata[(row["family"], row["role"])].append(row)
    out = []
    for key in sorted(strata):
        members = sorted(strata[key], key=lambda r: r["sha"])
        out += seeded("files", *key).sample(members, min(per_stratum, len(members)))
    return out


#: Trees whose files are public downloads; a pinned case may name them.
PUBLIC_TREES = ("mozilla-pdf", "sample-files-main", "Test-PDF-Files-master")


def without_second_renderer(end: str) -> str:
    """The end of a case on a machine without Poppler."""
    return "done" if end.startswith(("failed:second", "unverified:second")) else end


def pinned(results: Sequence[dict]) -> list[dict]:
    """A small sample to repeat in the test suite, chosen by rule and not by outcome.

    Of every producer family the first click point by file hash, a held-out file before a tuned one; and every case whose end
    is a failure.  ``novel`` edits stay out: their result depends on the fonts of the machine.
    """
    usable = [r for r in results if r["path"].split("/")[0] in PUBLIC_TREES and r["lane"] in ("on", "ocr") and r["kind"] in ("repeat", "drop")]
    points: dict[str, str] = {}
    for row in sorted(usable, key=lambda r: (r["role"] != HOLDOUT, r["sha"], r["key"])):
        points.setdefault(row["family"], row["key"].rsplit(":", 2)[0])
    kept = [r for r in usable if r["key"].rsplit(":", 2)[0] in points.values() or r["end"].startswith(("failed", "changed", "error"))]
    fields = ("key", "path", "sha", "family", "role", "page", "shape", "x", "y", "kind", "lane")
    return [{**{f: r[f] for f in fields}, "end": without_second_renderer(r["end"])} for r in sorted(kept, key=lambda r: r["key"])]
