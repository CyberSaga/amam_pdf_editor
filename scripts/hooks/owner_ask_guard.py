#!/usr/bin/env python3
"""Owner-ask guard (Stop hook): questions for the owner go through the queue.

plans/owner-load-reduction.md §3.2.  The memory-only rule "只報影響使用者的事"
(11-28) failed the next day; this hook checks the final message instead.

It finds sentences that ask the owner to choose, approve, confirm or reply
(zh-TW and English cues; past references such as 「照你選的 A」 do not count;
fenced code is ignored).  Such a sentence passes only on a line carrying an
exact line that `owner_ask.py brief` prints for an open item right now (the
heading, an item line with its queue ID `[OA-YYYYMMDD-NN]`, or one of its
option lines).  A substituted question or an extra line under a real item is
checked like any other line.  Soft-wrapped prose is joined before matching.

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
    r"|沒(?:有)?(?:要|需要|在|去|照[^，,。！？\n]{0,10})?等你(?:決定|確認|回覆)?"
    r"|(?:沒(?:有)?|不|不會|並未)替你(?:選|決定|批准|核准|確認)"
    r"|(?:原本|本來)(?:就)?由你(?:掌握|控制)"
    r"|已(?:記錄|登記|記下|收到)你(?:選|決定|同意|確認|回覆)[^，,。！？?!\n]{0,12}"
    r"|不等你(?:的)?(?:答覆|回覆|決定|確認|指示)?"
    r"|(?:沒(?:有)?|不|不會|並未)(?:要你|請你)(?:選|決定|確認|回覆|批准|核准)?"
    r"|在?你(?:回覆|答覆|決定|確認)(?:之)?前"
    r"|(?<!你)(?<!請)(?:(?:完成後|到時|之後|屆時)?我(?:會|再)[^。！？?!\n]{0,24}?(?:再)?|依[^，,。！？?!\n]{1,12}?|先[^，,。！？?!\n]{1,12}?再)決定要不要"
    r"|(?:（|\()OA-\d{8}-\d{2}(?:）|\))[^。！？?!\n]{0,12}?(?:仍在|還在|仍|還|這項要|要)?等你(?:回覆|答覆|決定)"
    r"|由你(?:自己|自行|手動)"
)
STRIP_EN_RE = re.compile(r"\b(?:no|nothing)\b[^.?!\n]{0,40}\bneeds? your\b", re.I)

ZH_CUE_RE = re.compile(
    r"要你|請你|需要你|等你|由你|你同意|你決定|你選|你確認|你批准|你核准|你回覆|看你"
    r"|請(?:決定|確認|批准|核准|選|回覆|回答|告訴我|指示)|告訴我你|要怎麼做|怎麼做比較好"
    r"|要不要|要我[^。！？\n]{0,40}嗎|你的決定|請說|說一聲|告訴我|要的話|如果你(?:認為|想|要|覺得|希望)"
)
ZH_QUESTION_RE = re.compile(r"(?:決定|同意|批准|選|確認|核准|是否|還是|哪|可以嗎|好嗎|行嗎|嗎)")
EN_CUE_RE = re.compile(
    r"\b(?:shall|should) (?:I|we)\b|\bwant me to\b|\bdo you want\b|\bwould you like\b"
    r"|\byour (?:call|decision|go-ahead|approval|word)\b|\bdecisions? for you\b|\bneeds? your\b"
    r"|\b(?:can|could|would|will) you (?:confirm|decide|approve|choose|pick|check|review|reply|tell)\b"
    r"|\bplease (?:confirm|decide|approve|choose|reply|answer|let me know|tell me)\b|\blet me know\b",
    re.I,
)
EN_QUESTION_RE = re.compile(r"\b(?:ok(?:ay)? to|go ahead|approve|which (?:one|option)|prefer)\b", re.I)

FENCE_RE = re.compile(r"^\s*(`{3,}|~{3,})")
BLOCK_START_RE = re.compile(r"^\s*(?:[-*+]\s|\d+[.)]\s|#|\||>)")
SENTENCE_END = tuple("。！？?!.:：;；")


def _sentences(line: str) -> list[str]:
    parts: list[str] = []
    for chunk in re.split(r"(?<=[。！？?!])|(?<=\.)\s+", line):
        chunk = chunk.strip()
        if chunk:
            parts.append(chunk)
    return parts


def _is_ask(sentence: str) -> bool:
    s = STRIP_EN_RE.sub("", STRIP_RE.sub("", sentence))
    if ZH_CUE_RE.search(s) or EN_CUE_RE.search(s):
        return True
    if s.rstrip("*_ ").endswith(("？", "?")):
        return bool(ZH_QUESTION_RE.search(s) or EN_QUESTION_RE.search(s))
    return False


def _lines_outside_fences(text: str) -> list[str]:
    """Lines outside fenced code; a fence closes only on its own character, at least as long."""
    out: list[str] = []
    opener: str | None = None
    for line in text.split("\n"):
        m = FENCE_RE.match(line)
        if opener is None:
            if m:
                opener = m.group(1)
                continue
            out.append(line)
        elif m and m.group(1)[0] == opener[0] and len(m.group(1)) >= len(opener) and not line.strip()[len(m.group(1)):].strip():
            opener = None
    return out


def _join(prev: str, cur: str) -> str:
    sep = "" if prev and cur and not prev[-1].isascii() and not cur[0].isascii() else " "
    return prev + sep + cur


def _paragraph_lines(lines: list[str], allowed: set[str]) -> list[str]:
    """Checked lines with soft wraps joined; exempt brief lines are dropped and break paragraphs."""
    out: list[str] = []
    open_para = False
    for line in lines:
        stripped = line.strip()
        if not stripped or stripped in allowed:
            open_para = False
            continue
        if open_para and out and not out[-1].endswith(SENTENCE_END) and not BLOCK_START_RE.match(line):
            out[-1] = _join(out[-1], stripped)
        else:
            out.append(stripped)
        open_para = True
    return out


def ask_sentences(text: str, allowed: set[str] | None = None) -> list[str]:
    """Ask sentences on lines that are not exact current brief lines, in order."""
    found: list[str] = []
    for line in _paragraph_lines(_lines_outside_fences(text), allowed or set()):
        found.extend(s for s in _sentences(line) if _is_ask(s))
    return found


def decide(message: str, *, stop_hook_active: bool, allowed: set[str]) -> str | None:
    if stop_hook_active:
        return None
    asks = ask_sentences(message, allowed)
    if not asks:
        return None
    shown = "\n".join(f"  - {s[:200]}" for s in asks[:8])
    more = f"\n  ... and {len(asks) - 8} more" if len(asks) > 8 else ""
    return (
        f"OWNER-ASK GUARD ({HOOK}): this message asks the owner outside the decision queue "
        f"(plans/owner-load-reduction.md §3.2):\n{shown}{more}\n"
        "This guard only checks your wording — do NOT use this retry to start unrequested "
        "work, edits, or background tasks; if the owner only asked a question or status, "
        "just rewrite the reply without the ask and stop. "
        "However, if an active lane has an authorized, ungated next step you were about to "
        "dispatch, never claim '接下來我做…' while going idle without actually dispatching it. "
        "For each one: if it is internal (I: mechanism, data structure, threshold, which model) or "
        "process (P), decide it yourself and log it in plans/<feature>-decisions.md; do not ask. "
        "Lane commits and gated pushes under §3.8 are standing, not questions. If it changes what the "
        "user sees (U), file/data risk (R) or scope/time/cost (S), run "
        "`python scripts/owner_ask.py add --class U|R|S --question ... --option-a ... --option-b ... "
        "--recommend ... --key ...`, then rewrite the message with the output of "
        "`python scripts/owner_ask.py brief`, pasted verbatim, as the only place the owner is asked. "
        "If add refuses (cap or repeated key), follow its message. When the owner answers an item, run "
        "`python scripts/owner_ask.py answer <ID> --text ...` before acting on it."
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
    if not message.strip() or payload.get("stop_hook_active") or not ask_sentences(message):
        return 0  # nothing to check, or the retry stop: no queue read at all
    try:
        allowed = owner_ask.brief_lines(owner_ask.queue_path())
    except owner_ask.QueueUnreadable as exc:
        return kit.fail_open(HOOK, str(exc))
    reason = decide(message, stop_hook_active=False, allowed=allowed)
    if not reason:
        return 0
    if current == "warn":
        return kit.emit({"systemMessage": reason})
    return kit.block_stop(reason)


if __name__ == "__main__":
    sys.exit(main())
