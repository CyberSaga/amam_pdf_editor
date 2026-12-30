#!/usr/bin/env python3
"""Stop latch: "stop means stop" as a refusal, not a memory.

Memory `feedback-stop-means-stop`: "stop when this round finishes" = gate,
report, idle; queued passes wait for a fresh go-ahead.  On 2026-10-13 a /goal
loop ran a further waking day after the owner typed exactly that.

`--event tool` (PreToolUse on Agent|Workflow|ScheduleWakeup|CronCreate|Monitor):
reads the session transcript's tail, finds the owner's latest message (typed
prompts and mid-turn queued messages; harness notifications, slash lines and
replayed scheduled prompts do not count) and denies the call while that
message is a stop instruction.  The owner's next non-stop message lifts it.
`ScheduleWakeup(stop=true)` is always allowed (it ends a loop).

`--event prompt` (UserPromptSubmit): when the typed prompt is a stop
instruction, tells the model the latch is armed.  Never blocks a prompt.

Both skip inside subagents (their transcript is not the owner's).
"""
from __future__ import annotations

import re
import sys
import time

import _hookkit as kit

HOOK = "stop_latch"
LATCHED_TOOLS = ("Agent", "Workflow", "ScheduleWakeup", "CronCreate", "Monitor")

# Text that is not the owner's instruction even though it sits in their message:
# pasted documents, quoted lines, and the remote-control attachment marker.
# Only the marker goes: the owner's own words often follow the quoted block
# (`<!-- attach -->\n> quoted reply\n\nmy question`).
PASTED_RE = re.compile(r"<pasted_content\b[^>]*>.*?(?:</pasted_content>|\Z)", re.S)
ATTACH_RE = re.compile(r"<!--\s*attach\s*-->")
QUOTE_LINE_RE = re.compile(r"^\s*>.*$", re.M)

STOP_PATTERNS = [
    re.compile(r"^\W*(?:please\s+|pls\s+)?stop\b", re.I),
    re.compile(
        r"(?<!can't )(?<!can’t )(?<!cannot )(?<!couldn't )(?<!won't )(?<!not )"
        r"\bstop\s+(?:when|after|once|now|here|there|it|this|that|the\s+loop|the\s+run|"
        r"everything|all|dispatching|spawning|launching|running)\b",
        re.I,
    ),
    re.compile(
        r"\b(?:do\s+not|don'?t|dont)\s+(?:start|launch|run|spawn|dispatch|kick\s+off)\s+"
        r"(?:another|any\s+more|more|new|the\s+next|a\s+new)\b",
        re.I,
    ),
    re.compile(r"\bno\s+more\s+(?:rounds?|passes|agents?|runs?|workflows?|batches)\b", re.I),
    # `停掉卡住的測試` (kill that stuck test) is not a stop-work instruction, and
    # `停在第 0 步` (stopped at step 0) describes where the work stopped.
    re.compile(r"^\W*(?:請|先|就|可以|該|麻煩)?(?:停止|暫停|停下|停住|停(?![掉在]))"),
    # One clause only: `做完，要停在第 0 步` crosses a comma and is not `做完就停`.
    re.compile(
        r"(?:跑完|做完|結束|這輪|這一輪|本輪|這回合)[^。，,；;！!？?\n]{0,12}?"
        r"(?:就|再|後|之後)?(?:停止|停下|停(?!在))"
    ),
    # `你不該停` / `不可以停` / `沒先停` are the opposite of a stop.
    re.compile(r"(?<![不別沒])(?<!不應)(?:可以|該|先)停了?(?!在)"),
    re.compile(r"(?:別|不要|不准|不得|不用)(?:再)?(?:跑|派|開|啟動|起|發)(?:下一輪|新的|更多|另一|下一個|下一批|任何|其他)"),
    # A clause that ends on the stop: `進入 B7 前先 commit 並停下。`
    re.compile(r"(?:並|就|然後|再|後|之後|先)\s*(?:停下|停止|停住|暫停)(?:來|吧)?\s*(?:[。.!！]|$)", re.M),
    # `就只能停在這裡吧` (2026-11, agy quota gone) ends the step here.
    re.compile(r"停在這(?:裡|邊|兒)(?:吧|就好)?\s*(?:[。.!！]|$)", re.M),
]

# A clause that asks why the work stopped (`為什麼凌晨就停下來`, `why did you
# stop here?`) or tells the model not to stop (`不要停`) is the opposite of a
# stop instruction, whatever stop words it holds.  The veto reaches one clause
# only, and a bare question mark is no veto: `這輪做完就停，好嗎？` and `Stop when
# this round finishes, ok?` are still stops.
CLAUSE_END_RE = re.compile(r"(?<=[。！!？?；;，,\n])")
NOT_AN_ORDER_RE = re.compile(
    r"為什麼|為何|怎麼|幹嘛|幹麼|不懂"
    r"|(?:不要|別|不准|不能|不該|不用|不可|切勿)[^。，,；;！!？?\n]{0,8}?(?:停|暫停)"
    r"|\bwhy\b|\bhow\s+come\b|\b(?:don'?t|do\s+not|never)\s+stop\b|\bkeep\s+going\b",
    re.I,
)


def instruction_text(text: str) -> str:
    """The owner's own words: pasted documents, attachment markers and quoted lines removed."""
    t = PASTED_RE.sub(" ", text)
    t = ATTACH_RE.sub(" ", t)
    t = QUOTE_LINE_RE.sub(" ", t)
    return t.strip()


def _clause_at(text: str, pos: int) -> str:
    """The clause of *text* that holds position *pos*, with its closing mark."""
    start = 0
    for m in CLAUSE_END_RE.finditer(text):
        if m.start() > pos:
            return text[start : m.start()]
        start = m.start()
    return text[start:]


def stop_match(text: str) -> str | None:
    """The words that make *text* a stop instruction, or None when it is not one.

    A pattern hit counts only when the clause holding it is not a "why did it
    stop" complaint or a "don't stop".
    """
    t = instruction_text(text)
    if not t:
        return None
    for pattern in STOP_PATTERNS:
        for m in pattern.finditer(t):
            if not NOT_AN_ORDER_RE.search(_clause_at(t, m.start())):
                return m.group().strip() or t[:40]
    return None


def is_stop_phrase(text: str) -> bool:
    return stop_match(text) is not None


def _skill_command_times(records: list[dict]) -> list[float]:
    """When the owner typed a skill or custom slash command (`/explainer`).

    Such a command asks for work, so it lifts the latch like a typed message.
    The transcript records it as a user turn opening with `<command-message>`
    (built-ins such as /compact or /model open with `<command-name>` and do
    not count).  A scheduled prompt that replays a slash command is not the
    owner and does not count either.
    """
    replayed = kit.scheduled_prompts(records)
    out: list[float] = []
    for rec in records:
        if rec.get("type") != "user" or rec.get("isMeta") or rec.get("isSidechain"):
            continue
        message = rec.get("message")
        content = message.get("content") if isinstance(message, dict) else None
        text = content if isinstance(content, str) else None
        if isinstance(content, list):
            text = "\n".join(
                b["text"] for b in content
                if isinstance(b, dict) and b.get("type") == "text" and isinstance(b.get("text"), str)
            ) or None
        if not text or not text.lstrip().startswith("<command-message>"):
            continue
        name = re.search(r"<command-name>\s*(/[^<\s]+)\s*</command-name>", text)
        args = re.search(r"<command-args>(.*?)</command-args>", text, re.S)
        typed = f"{name.group(1) if name else ''} {args.group(1).strip() if args else ''}".strip()
        if typed and kit._replays(typed, replayed):
            continue
        ts = kit.parse_ts(rec.get("timestamp"))
        if ts is not None:
            out.append(ts)
    return out


def armed_by(records: list[dict]) -> str | None:
    """The owner's latest message when it is a stop instruction, else None.

    A skill command the owner typed after that message lifts it.
    """
    messages = kit.owner_messages(records)
    if not messages:
        return None
    ts, text = messages[-1]
    if not is_stop_phrase(text):
        return None
    if ts and any(when > ts for when in _skill_command_times(records)):
        return None
    return text


def _reason(text: str, when: float | None) -> str:
    stamp = time.strftime("%Y-%m-%d %H:%M", time.localtime(when)) if when else "earlier"
    return (
        f"STOP LATCH ({HOOK}): the owner's latest message ({stamp}) reads as a stop instruction "
        f"(matched \u300c{stop_match(text) or ''}\u300d in \"{text[:160]}\"). Finish the running gate "
        "in the foreground, report, then idle. No new Agent, Workflow, ScheduleWakeup, Cron or "
        "Monitor until the owner's next non-stop message or skill command. If that message in "
        "fact asks you to keep working, say in the first line of your reply that the latch "
        "misread it, quoting the matched words, and carry on the work in the foreground with "
        "the tools that are not latched."
    )


def run_tool_event(payload: dict) -> int:
    if kit.is_subagent(payload):
        return 0
    tool_name = str(payload.get("tool_name") or "")
    tool_input = payload.get("tool_input") if isinstance(payload.get("tool_input"), dict) else {}
    if tool_name not in LATCHED_TOOLS:
        return 0
    if tool_name == "ScheduleWakeup" and tool_input.get("stop"):
        return 0
    records = kit.tail_records(payload.get("transcript_path"))
    text = armed_by(records)
    if text is None:
        return 0
    when = kit.owner_messages(records)[-1][0] or None
    return kit.deny(_reason(text, when))


def run_prompt_event(payload: dict) -> int:
    if kit.is_subagent(payload):
        return 0
    prompt = str(payload.get("prompt") or "").strip()
    if not prompt or kit.is_harness_text(prompt) or kit.is_slash(prompt):
        return 0
    matched = stop_match(prompt)
    if matched is None:
        return 0
    # The owner sees the arming at once (systemMessage), so a misread shows
    # before it blocks anything, not only when a later spawn is denied.
    return kit.emit({
        "systemMessage": (
            f"stop_latch：依「{matched}」判為停止指令，暫停派 agent／workflow／排程。"
            "判錯時下一則訊息或任何 /技能 指令即解除。"
        ),
        "hookSpecificOutput": {
            "hookEventName": "UserPromptSubmit",
            "additionalContext": (
                f"STOP LATCH armed by this message (matched \u300c{matched}\u300d): finish the running "
                "gate in the foreground, report, idle. Agent, Workflow, ScheduleWakeup, Cron and "
                "Monitor calls are denied until the owner's next non-stop message or skill "
                "command. Check the reading now: if the message in fact asks you to keep "
                "working (a complaint or a question about stopping), say in the first line of "
                "your reply that the latch misread it, and do the work in the foreground with "
                "the tools that are not latched."
            ),
        },
    })


def main(argv: list[str]) -> int:
    event = argv[argv.index("--event") + 1] if "--event" in argv else "tool"
    payload = kit.read_payload()
    if payload is None:
        return kit.fail_open(HOOK, "hook input is not JSON")
    try:
        return run_prompt_event(payload) if event == "prompt" else run_tool_event(payload)
    except Exception as exc:  # a broken latch must never lock the session
        return kit.fail_open(HOOK, f"{exc.__class__.__name__}: {exc}")


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
