"""Which items of a ``TJ`` array an edit rewrites, and which it keeps (T16-4X S4).

A producer that kerns writes one word as several strings::

    [(T) 70 (ext edi) -3 (tor)] TJ

An edit must keep every item it does not change byte for byte, kerns
included.  :func:`plan_tj_run` finds the smallest contiguous run of string
items that has to be rewritten (common leading and trailing items stay), and
the one splice that does it::

    before   ... (old item) k (kept item) ...        ] TJ
    after    ... (new text) k (kept item) K ...      ] TJ

``K`` goes after the LAST string item, not after the changed one, so the kept
items follow the new text instead of being overprinted by it, and everything
painted after the show stays where it was.

When the rewritten run keeps its LENGTH (a date, a number, a typo), it also keeps
its item boundaries and every kern between them: only the strings change.
Otherwise its new text is one string, the kerns that were inside the run
disappear with the boundaries they belonged to, and ``K`` compensates their
sum.  Kerning wider than :data:`MAX_DROPPED_KERN` between two strings is not pair
kerning but a gap the reader sees, so an edit that would swallow one is refused.

Many producers (TeX, justified text) draw every word space as such a gap and
write no space code at all.  The page then reads ``Hello World`` where the show
holds ``[(Hello) -333 (World)]``.  :func:`align_gaps` finds which spaces of the
text on the page are gaps, and :func:`split_gapped_edit` maps an edit of that
text onto the strings between two gaps; the gaps themselves never change.

Pure byte work: no font, no document, no Qt.  Widths are the caller's.
"""
from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass

from model.text_commit.dto import RejectReason
from model.text_commit.glyph_boxes import TjItem, TjSpan
from model.text_commit.pdf_lexer import (
    TokenKind,
    decode_hex_string,
    decode_literal_string,
)

# Thousandths of an em.  Measured (2026-09-30, Helvetica 12 pt): MuPDF shows a
# kern of -150 as a space and one of -100 as nothing.
MAX_DROPPED_KERN = 100.0


@dataclass(frozen=True)
class TjRunFailure:
    reason: str
    detail: str


@dataclass(frozen=True)
class TjRunPlan:
    """The rewrite of one ``TJ`` array; offsets are absolute in its stream."""

    item_start: int  # first rewritten string item
    item_end: int  # end of the last rewritten string item
    last_end: int  # end of the array's last string item (where ``K`` goes)
    pieces: tuple[bytes, ...]  # the new DECODED strings of the rewritten run
    gaps: tuple[tuple[int, int], ...]  # the byte ranges kept between ``pieces``
    single_item: bool  # exactly one item rewritten
    dropped_kern: float  # sum of the kerns inside the rewritten run
    source_kern: float  # sum of the kerns between the first and last string
    result_items: tuple[TjItem, ...]  # the array after the edit, without ``K``

    @property
    def result_kern(self) -> float:
        return self.source_kern - self.dropped_kern


@dataclass(frozen=True)
class GappedEdit:
    """An edit of the page text, in the characters the show really holds."""

    source_text: str
    replacement_text: str
    window: tuple[int, int]  # the string items the edit may rewrite, [first, end)


def item_bytes(stream: bytes, span: TjSpan) -> bytes:
    raw = stream[span.start : span.end]
    if span.token_kind is TokenKind.HEXSTRING:
        return decode_hex_string(raw)
    return decode_literal_string(raw)


def kern_sum(spans: tuple[TjSpan, ...], start: int, end: int) -> float:
    """Sum of the kern numbers lying inside ``[start, end)``."""
    return sum(
        span.kern
        for span in spans
        if span.kern is not None and start <= span.start and span.end <= end
    ) + 0.0


def kerns_between(spans: Sequence[TjSpan]) -> tuple[float, ...]:
    """The summed kerning between each string item and the next one.

    Summed because ``-90 -90`` moves the pen exactly as far as ``-180``.
    """
    sums: list[float] = []
    seen_string = False
    pending = 0.0
    for span in spans:
        if span.kern is not None:
            pending += span.kern
            continue
        if seen_string:
            sums.append(pending)
        seen_string, pending = True, 0.0
    return tuple(sums)


def align_gaps(
    items: Sequence[str], kerns: Sequence[float], shown: str
) -> tuple[tuple[int, int], ...] | None:
    """The spaces of ``shown`` (the text on the page) that are kern gaps.

    ``items`` are the decoded strings of the array, ``kerns`` the kerning
    between them (:func:`kerns_between`).  Each result is (index of the space in
    ``shown``, index of the string item after it).  ``None`` when ``shown`` is
    not exactly the items with one space at some of the wide gaps.
    """
    gaps: list[tuple[int, int]] = []
    at = 0
    for index, item in enumerate(items):
        if not shown.startswith(item, at):
            return None
        at += len(item)
        if (
            index < len(kerns)
            and kerns[index] < -MAX_DROPPED_KERN
            and shown[at : at + 1] == " "
            and not item.endswith(" ")
            and not items[index + 1].startswith(" ")
        ):
            gaps.append((at, index + 1))
            at += 1
    return tuple(gaps) if at == len(shown) else None


def without_gaps(shown: str, gaps: Sequence[tuple[int, int]]) -> str:
    """``shown`` as the show holds it: no character where a gap is."""
    skipped = {at for at, _ in gaps}
    return "".join(char for at, char in enumerate(shown) if at not in skipped)


def split_gapped_edit(
    shown: str, replacement: str, gaps: Sequence[tuple[int, int]], item_count: int
) -> GappedEdit | TjRunFailure:
    """Map ``shown`` -> ``replacement`` onto the strings between two gaps.

    The changed stretch (what is left after the common start and end) must lie
    between two gaps: a gap has no character to replace, so an edit that removes
    or overwrites one is refused.
    """
    head = 0
    limit = min(len(shown), len(replacement))
    while head < limit and shown[head] == replacement[head]:
        head += 1
    tail = 0
    while tail < limit - head and shown[-1 - tail] == replacement[-1 - tail]:
        tail += 1
    end = len(shown) - tail
    starts = [0, *(at + 1 for at, _ in gaps)]
    ends = [*(at for at, _ in gaps), len(shown)]
    items = [0, *(item for _, item in gaps), item_count]
    for part, (start, stop) in enumerate(zip(starts, ends, strict=True)):
        if not start <= head <= end <= stop:
            continue
        grown = len(replacement) - len(shown)
        texts = [shown[a:b] for a, b in zip(starts, ends, strict=True)]
        texts[part] = replacement[start : stop + grown]
        if not texts[part]:
            break
        return GappedEdit(
            without_gaps(shown, gaps), "".join(texts), (items[part], items[part + 1])
        )
    return TjRunFailure(
        RejectReason.TJ_RUN_ALIGNMENT_UNPROVEN,
        "the edit changes a word space that is drawn as a gap",
    )


def plan_tj_run(
    stream: bytes,
    spans: tuple[TjSpan, ...],
    new: bytes,
    *,
    code_bytes: int,
    window: tuple[int, int] | None = None,
) -> TjRunPlan | TjRunFailure:
    """Plan the rewrite of ``spans`` (:func:`glyph_boxes.tj_item_spans`) so the
    array shows ``new``.

    ``code_bytes`` is the font's code length (2 for Identity-H, 1 for a simple
    font); an item boundary inside a code is refused.  ``window`` (``[first,
    end)`` of the string items) limits the rewrite to those items: around a gap
    the bytes alone do not say on which side a repeated word was changed.
    """
    strings = [span for span in spans if span.kind == "string"]
    if not strings:
        return TjRunFailure(
            RejectReason.TJ_ITEM_RELEX_FAILED, "TJ array carries no string item"
        )
    if any(span.kern is not None and not math.isfinite(span.kern) for span in spans):
        return TjRunFailure(
            RejectReason.TJ_KERN_SUM_UNPROVEN,
            "TJ array carries a kern number that is not finite",
        )
    old = [item_bytes(stream, span) for span in strings]
    if len(new) % code_bytes or any(len(data) % code_bytes for data in old):
        return TjRunFailure(
            RejectReason.TJ_RUN_ALIGNMENT_UNPROVEN,
            "a TJ item boundary falls inside a character code",
        )

    # Keep whole leading, then whole trailing items, but always leave at least
    # one item and one code to write.
    first, stop = window if window is not None else (0, len(old))
    before, after = b"".join(old[:first]), b"".join(old[stop:])
    head, tail = len(before), len(new) - len(after)
    if (
        not 0 <= first < stop <= len(old)
        or tail - head < code_bytes
        or not new.startswith(before)
        or not new.endswith(after)
    ):
        return TjRunFailure(
            RejectReason.TJ_RUN_ALIGNMENT_UNPROVEN,
            "the edit does not lie inside the strings it was mapped to",
        )
    last = stop - 1
    while (
        first < last
        and new.startswith(old[first], head, tail)
        and tail - head - len(old[first]) >= code_bytes
    ):
        head += len(old[first])
        first += 1
    while (
        last > first
        and new.endswith(old[last], head, tail)
        and tail - head - len(old[last]) >= code_bytes
    ):
        tail -= len(old[last])
        last -= 1

    item_start, item_end = strings[first].start, strings[last].end
    changed = new[head:tail]
    keeps_length = len(changed) == sum(len(data) for data in old[first : last + 1])
    pieces: list[bytes] = [changed]
    gaps: list[tuple[int, int]] = []
    if keeps_length:
        pieces, at = [], 0
        for data in old[first : last + 1]:
            pieces.append(changed[at : at + len(data)])
            at += len(data)
        gaps = [
            (left.end, right.start)
            for left, right in zip(strings[first:last], strings[first + 1 : last + 1])
        ]
    dropped = () if keeps_length else kerns_between(spans)[first:last]
    # An empty string paints nothing, so the kerns on its two sides are one gap.
    gap = widest = 0.0
    for kern, data in zip(dropped, old[first + 1 : last + 1]):
        gap += kern
        widest = max(widest, abs(gap))
        if data:
            gap = 0.0
    if widest > MAX_DROPPED_KERN:
        return TjRunFailure(
            RejectReason.TJ_RUN_ALIGNMENT_UNPROVEN,
            "the edit spans a kern wide enough to be a visible gap",
        )
    source_kern = kern_sum(spans, strings[0].start, strings[-1].end)
    if not math.isfinite(source_kern):
        return TjRunFailure(
            RejectReason.TJ_KERN_SUM_UNPROVEN, "the TJ array's kern sum overflows"
        )

    items: list[TjItem] = []
    unwritten = list(pieces)
    for span in spans:
        inside = item_start <= span.start < item_end
        if span.kern is not None:
            if not inside or keeps_length:
                items.append(TjItem("kern", span.kern))
        elif not inside:
            items.append(TjItem("string", item_bytes(stream, span)))
        elif unwritten:
            items.append(TjItem("string", unwritten.pop(0)))
    return TjRunPlan(
        item_start=item_start,
        item_end=item_end,
        last_end=strings[-1].end,
        pieces=tuple(pieces),
        gaps=tuple(gaps),
        single_item=first == last,
        dropped_kern=sum(dropped),
        source_kern=source_kern,
        result_items=tuple(items),
    )
