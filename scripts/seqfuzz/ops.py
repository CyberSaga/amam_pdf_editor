"""The operations of a sequence and their generator.

An operation is an INTENT, not a resolved target: ``page`` is a slot of the case's page arena and ``pick`` a fraction
that the driver maps onto whatever candidates exist when the step runs.  A shrunk sequence (steps removed) therefore
still replays: a later step resolves against the document it finds."""
from __future__ import annotations

import json
import random
from collections.abc import Iterable
from dataclasses import asdict, dataclass, replace

VARIANTS: dict[str, tuple[str, ...]] = {
    "text_edit": ("strict", "rebuild"),
    "vector_delete": ("click",),
    "table_delete": ("one",),
    "ocr_apply": ("now", "late"),  # late: the recognition answers only after the next step
    "watermark": ("add", "update", "remove"),
    "rotate": ("90", "180", "270"),
    "undo": ("",),
    "redo": ("",),
    "save_reopen": ("reopen", "save", "save_as"),  # save / save_as keep the tab and its history
    "tab_detach": ("",),
}
KINDS: tuple[str, ...] = tuple(VARIANTS)
UNTARGETED = frozenset({"undo", "redo", "save_reopen", "tab_detach"})  # page and pick mean nothing for these
WEIGHTS: dict[str, int] = {
    "text_edit": 5, "vector_delete": 4, "table_delete": 2, "ocr_apply": 3, "watermark": 3, "rotate": 3,
    "undo": 6, "redo": 4, "save_reopen": 3, "tab_detach": 2,
}


@dataclass(frozen=True)
class Op:
    kind: str
    page: int = 0
    pick: float = 0.0
    variant: str = ""

    def __post_init__(self) -> None:
        if self.kind not in VARIANTS:
            raise ValueError(f"unknown operation {self.kind!r}")
        if self.variant not in VARIANTS[self.kind]:
            raise ValueError(f"{self.kind}: unknown variant {self.variant!r}")

    def label(self) -> str:
        return f"{self.kind}{':' + self.variant if self.variant else ''}@{self.page}/{self.pick:.3f}"


def op(kind: str, page: int = 0, pick: float = 0.0, variant: str | None = None) -> Op:
    """An ``Op`` with the kind's first variant when none is given (for hand-written regressions)."""
    return Op(kind, page, pick, VARIANTS[kind][0] if variant is None else variant)


def parse(label: str) -> Op:
    """The step a ``label()`` names; the variant, the page and the pick may be left out: ``rotate:90@1``, ``undo``."""
    name, _, target = label.partition("@")
    kind, _, variant = name.partition(":")
    page, _, pick = target.partition("/")
    return op(kind, int(page or 0), float(pick or 0), variant or None)


def generate(seed: int, length: int, *, pages: int, kinds: Iterable[str] = KINDS) -> list[Op]:
    """``length`` operations from ``seed``; the same arguments always give the same list."""
    rng = random.Random(f"seqfuzz-1:{seed}")
    allowed = [k for k in KINDS if k in set(kinds)]
    weights = [WEIGHTS[k] for k in allowed]
    out = []
    for _ in range(length):
        kind = rng.choices(allowed, weights)[0]
        page, pick, variant = rng.randrange(max(1, pages)), round(rng.random(), 3), rng.choice(VARIANTS[kind])
        out.append(Op(kind, 0, 0.0, variant) if kind in UNTARGETED else Op(kind, page, pick, variant))
    return out


def simpler(step: Op) -> list[Op]:
    """Simpler candidates for one step, most aggressive first (used after no step can be removed)."""
    first = VARIANTS[step.kind][0]
    options = [
        replace(step, page=0, pick=0.0, variant=first),
        replace(step, page=0),
        replace(step, pick=0.0),
        replace(step, variant=first),
    ]
    return [o for i, o in enumerate(options) if o != step and o not in options[:i]]


def dumps(ops: Iterable[Op]) -> list[dict]:
    return [asdict(o) for o in ops]


def loads(rows: Iterable[dict] | str) -> list[Op]:
    data = json.loads(rows) if isinstance(rows, str) else rows
    return [Op(**row) for row in data]
