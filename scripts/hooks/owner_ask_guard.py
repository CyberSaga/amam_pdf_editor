#!/usr/bin/env python3
"""Owner-ask guard (Stop hook): questions for the owner go through the queue.

plans/owner-load-reduction.md §3.2.  The memory-only rule "只報影響使用者的事"
(11-28) failed the next day; this hook checks the final message instead.

It finds sentences that ask the owner to choose, approve, confirm or reply
(zh-TW and English cues; past references such as 「照你選的 A」 do not count;
fenced code is ignored).  Such a sentence passes only on a line carrying an
open queue ID, `[OA-YYYYMMDD-NN]`, as `owner_ask.py brief` writes it, or on an
indented line under one.  No heading exempts anything.

The first stop is blocked (`stop_hook_active` false) with the sentences and
what to do; the rewritten message then passes, so the hook cannot loop.
Subagents are skipped.  A bad payload fails open.

OWNER_ASK_GUARD_MODE: block (default), warn (a visible systemMessage, never
blocks: the §6 downgrade), off.
"""
from __future__ import annotations

import os
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import _hookkit as kit  # noqa: E402
import owner_ask  # noqa: E402

HOOK = "owner_ask_guard"

# Past references and negations, removed before the cues are matched.
STRIP_RE = re.compile(
    r"你(?:之前|先前|已經|已|當時)?(?:同意|選定?|決定|批准|核准|確認|裁示|指定)(?:的|過|了)"
    r"|(?:不再|不|無|不用)需要你(?:來)?(?:決定|確認|批准)?"
    r"|不用你(?:來)?(?:決定|確認)"
    r"|你(?:之前|先前|已經|曾)?說過"
    r"|沒有(?:要|需要)?等你決定"
)

ZH_CUE_RE = re.compile(
    r"要你|請你|需要你|等你|由你|你同意|你決定|你選|你確認|你批准|你核准|你回覆|看你"
    r"|請(?:決定|確認|批准|核准|選|回覆|回答|告訴我|指示)|告訴我你|要怎麼做|怎麼做比較好"
    r"|要不要|要我[^。！？\n]{0,40}嗎|你的決定|請說|說一聲|告訴我|要的話|如果你(?:認為|想|要|覺得|希望)"
)
ZH_QUESTION_RE = re.compile(r"(?:決定|同意|批准|選|確認|核准|是否|還是|哪|可以嗎|好嗎|行嗎|嗎)")
EN_CUE_RE = re.compile(
    r"\b(?:shall|should) (?:I|we)\b|\bwant me to\b|\bdo you want\b|\bwould you like\b"
    r"|\byour (?:call|decision|go-ahead|approval|word)\b|\bdecisions? for you\b|\bneeds? your\b"
    r"|\bplease (?:confirm|decide|approve|choose|reply|answer|let me know|tell me)\b|\blet me know\b",
    re.I,
)
EN_QUESTION_RE = re.compile(r"\b(?:ok(?:ay)? to|go ahead|approve|which (?:one|option)|prefer)\b", re.I)

ID_RE = re.compile(r"\[(OA-\d{8}-\d{2,})\]")
FENCE_RE = re.compile(r"^\s*(```|~~~)")
SENTENCE_RE = re.compile(r"[^。！？?!\n]*(?:[。！？?!]+|$)|(?<=\. )")


def _sentences(line: str) -> list[str]:
    parts: list[str] = []
    for chunk in re.split(r"(?<=[。！？?!])|(?<=\.)\s+", line):
        chunk = chunk.strip()
        if chunk:
            parts.append(chunk)
    return parts


def _is_ask(sentence: str) -> bool:
    s = STRIP_RE.sub("", sentence)
    if ZH_CUE_RE.search(s) or EN_CUE_RE.search(s):
        return True
    if s.rstrip("*_ ").endswith(("？", "?")):
        return bool(ZH_QUESTION_RE.search(s) or EN_QUESTION_RE.search(s))
    return False


def _lines_outside_fences(text: str) -> list[str]:
    out: list[str] = []
    fenced = False
    for line in text.splitlines():
        if FENCE_RE.match(line):
            fenced = not fenced
            continue
        if not fenced:
            out.append(line)
    return out


def ask_sentences(text: str, open_ids: set[str] | None = None) -> list[str]:
    """Ask sentences not covered by an open queue item, in order."""
    found: list[str] = []
    in_item = False
    for line in _lines_outside_fences(text):
        if line.strip() == owner_ask.BRIEF_HEADING and open_ids is not None:
            continue  # the heading brief writes; the items under it are still checked one by one
        ids = ID_RE.findall(line)
        if ids:
            in_item = bool(open_ids) and all(i in open_ids for i in ids)  # type: ignore[operator]
            if in_item:
                continue
        elif in_item and line.startswith((" ", "\t")) and line.strip():
            continue
        else:
            in_item = False
        found.extend(s for s in _sentences(line) if _is_ask(s))
    return found


def decide(message: str, *, stop_hook_active: bool, open_ids: set[str]) -> str | None:
    if stop_hook_active:
        return None
    asks = ask_sentences(message, open_ids)
    if not asks:
        return None
    shown = "\n".join(f"  - {s[:200]}" for s in asks[:8])
    more = f"\n  ... and {len(asks) - 8} more" if len(asks) > 8 else ""
    return (
        f"OWNER-ASK GUARD ({HOOK}): this message asks the owner outside the decision queue "
        f"(plans/owner-load-reduction.md §3.2):\n{shown}{more}\n"
        "For each one: if it is internal (I: mechanism, data structure, threshold, which model) or "
        "process (P), decide it yourself and log it in plans/<feature>-decisions.md; do not ask. "
        "Lane commits and gated pushes under §3.8 are standing, not questions. If it changes what the "
        "user sees (U), file/data risk (R) or scope/time/cost (S), run "
        "`python scripts/owner_ask.py add --class U|R|S --question ... --option-a ... --option-b ... "
        "--recommend ... --key ...`, then rewrite the message with the output of "
        "`python scripts/owner_ask.py brief` as the only place the owner is asked. "
        "If add refuses (cap or repeated key), follow its message."
    )


def mode() -> str:
    value = os.environ.get("OWNER_ASK_GUARD_MODE", "block").strip().lower()
    return value if value in ("block", "warn", "off") else "block"


def main() -> int:
    payload = kit.read_payload()
    if payload is None:
        return kit.fail_open(HOOK, "stdin is not a JSON object")
    current = mode()
    if current == "off" or kit.is_subagent(payload):
        return 0
    message = str(payload.get("last_assistant_message") or "")
    if not message.strip():
        return 0
    reason = decide(
        message,
        stop_hook_active=bool(payload.get("stop_hook_active")),
        open_ids=owner_ask.open_ids(owner_ask.queue_path()),
    )
    if not reason:
        return 0
    if current == "warn":
        return kit.emit({"systemMessage": reason})
    return kit.block_stop(reason)


if __name__ == "__main__":
    sys.exit(main())
