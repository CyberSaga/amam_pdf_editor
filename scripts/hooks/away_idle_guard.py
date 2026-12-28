#!/usr/bin/env python3
"""Away idle guard (Stop hook): while the owner is away, no turn ends without a closing check.

Owner 2026-12-08: 「你是只記在記憶裡嗎？那太不可靠了」.  That night the session went idle at
01:00 with ungated work left (the full suite, an independent design review, doc fixes), and the
07:00 report cron was set for the wrong day, so no report came.  Memory explains; this refuses.

Away window: the owner's newest away message (睡 / 晚安 / 出門 / 離開 / 叫我 / 持續工作 /
"going to bed" / "keep working" ...) opens it; owner messages within FOLLOW_UP_MIN after it are
follow-up instructions and keep it open, a later one means the owner is back.  It lasts until the
wake time the away message names (「七點」「7點」「07:00」「7am」: the next such time after the
message) or AWAY_DEFAULT_H hours.

While the window is open, a Stop is blocked unless the final message carries a closing check: a
line containing 「收工檢查」, then item lines `- <item>：<status>` covering every REQUIRED item.
A status starts with 已做 / 進行中 / 背景中 / 不適用 / 被擋; 不適用 and 被擋 need a reason after
it.  When the away message names a wake time and asks to be called or reported to, a CronCreate
made after the away message must fire within WAKE_SLACK_MIN of that time (its pinned minute, hour,
day and month), else the stop is blocked: the 12-08 cron pointed at 12-09.

The first stop is blocked; the retry (`stop_hook_active`) passes, so the hook cannot loop.
Subagents are skipped.  A bad payload or a broken parse fails open.
AWAY_IDLE_GUARD_MODE: block (default), warn (a visible systemMessage), off.
"""
from __future__ import annotations

import os
import re
import sys
import time
from datetime import datetime, timedelta

import _hookkit as kit

HOOK = "away_idle_guard"
FOLLOW_UP_MIN = 30
AWAY_DEFAULT_H = 8
WAKE_SLACK_MIN = 90
TAIL_BYTES = 30_000_000

AWAY_RE = re.compile(
    r"我(?:要|先|去)睡|要睡了|先睡了|去睡了|睡覺了|晚安|我要出門|先出門|我(?:要|先)離開|離開電腦|不在電腦|再叫我|叫醒我"
    r"|持續工作|繼續工作到"
    r"|(?:到)?(?:晨報|明早|早上|天亮)[^。\n]{0,16}?(?:不要停|別停|不停|持續|繼續)"
    r"|(?:不要|別)(?:在中途)?停下(?:來)?[^。\n]{0,16}?(?:直到|到)(?:晨報|明早|早上|天亮|\d{1,2}\s*點|\d{1,2}\s*[:：]\s*\d{2})"
    r"|\bgoing to (?:bed|sleep)\b|\bgood ?night\b|\bkeep working\b|\bwake me\b|\bi'?m (?:off|away)\b",
    re.I,
)
CALL_RE = re.compile(r"叫我|叫醒|回報|\bwake me\b|\breport (?:to me|back)\b", re.I)
REQUIRED = ("完整測試", "審查", "文件", "喚醒")
STATUSES = ("已做", "進行中", "背景中", "不適用", "被擋")
NEEDS_REASON = ("不適用", "被擋")
HEADING = "收工檢查"
ITEM_RE = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s*(?:\*\*)?(.+?)(?:\*\*)?\s*[：:]\s*(.+?)\s*$")

_ZH_DIGITS = {"零": 0, "一": 1, "二": 2, "兩": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}
CLOCK_RE = re.compile(r"(\d{1,2})\s*[:：]\s*(\d{2})")
ZH_HOUR_RE = re.compile(r"(\d{1,2}|[零一二兩三四五六七八九十]{1,3})\s*點\s*(半|\d{1,2}\s*分)?")
EN_HOUR_RE = re.compile(r"\b(\d{1,2})\s*(am|pm)\b", re.I)
# a period word counts only right before the hour it qualifies (「晚上我要睡了，明早七點」 is 07:00)
EVENING_BEFORE_RE = re.compile(r"(?:晚上|下午|傍晚|今晚)\s*$")
MORNING_BEFORE_RE = re.compile(r"(?:凌晨|半夜)\s*$")
# 「一點」 is also "a bit": an hour of one counts only after a time word (「凌晨一點」「明天一點」)
TIME_CONTEXT_BEFORE_RE = re.compile(r"(?:早上|上午|中午|下午|晚上|凌晨|半夜|明早|明天|今天|今晚|明晚)\s*$")


def _zh_number(token: str) -> int | None:
    if token.isdigit():
        return int(token)
    if token == "十":
        return 10
    if token.startswith("十"):
        rest = _ZH_DIGITS.get(token[1:])
        return 10 + rest if rest is not None else None
    if token.endswith("十") and len(token) == 2:
        tens = _ZH_DIGITS.get(token[0])
        return tens * 10 if tens is not None else None
    if len(token) == 3 and token[1] == "十":
        tens, ones = _ZH_DIGITS.get(token[0]), _ZH_DIGITS.get(token[2])
        return tens * 10 + ones if tens is not None and ones is not None else None
    return _ZH_DIGITS.get(token)


def _times(text: str) -> list[tuple[int, int, int]]:
    """Every (position, hour, minute) the text names as a clock time."""
    found: list[tuple[int, int, int]] = []
    for m in CLOCK_RE.finditer(text):
        found.append((m.start(), int(m.group(1)), int(m.group(2))))
    for m in EN_HOUR_RE.finditer(text):
        found.append((m.start(), int(m.group(1)) % 12 + (12 if m.group(2).lower() == "pm" else 0), 0))
    for m in ZH_HOUR_RE.finditer(text):
        hour = _zh_number(m.group(1))
        if hour is None:
            continue
        before = text[max(0, m.start() - 4) : m.start()]
        if hour == 1 and not m.group(1).isdigit() and not TIME_CONTEXT_BEFORE_RE.search(before):
            continue  # 「多做一點」: a quantity, not one o'clock
        extra = m.group(2) or ""
        minute = 30 if extra == "半" else int(re.sub(r"\D", "", extra) or 0)
        if EVENING_BEFORE_RE.search(before) and hour < 12:
            hour += 12
        elif EVENING_BEFORE_RE.search(before) and hour == 12:
            hour = 0  # 「晚上十二點」 is midnight
        elif MORNING_BEFORE_RE.search(before) and hour == 12:
            hour = 0
        found.append((m.start(), hour, minute))
    return [t for t in found if 0 <= t[1] < 24 and 0 <= t[2] < 60]


def wake_clock(text: str) -> tuple[int, int] | None:
    """(hour, minute) the away message names for the call: the time nearest the call word, else the first one."""
    times = sorted(_times(text))
    if not times:
        if "晨報" in text:
            return (8, 0)
        return None
    call = CALL_RE.search(text)
    if call is None:
        return times[0][1], times[0][2]
    best = min(times, key=lambda t: abs(call.start() - t[0]))
    return best[1], best[2]


def wake_time(text: str, sent: float) -> datetime | None:
    clock = wake_clock(text)
    if clock is None:
        return None
    base = datetime.fromtimestamp(sent)
    target = base.replace(hour=clock[0], minute=clock[1], second=0, microsecond=0)
    if target <= base:
        target += timedelta(days=1)
    return target


def away_window(messages: list[tuple[float, str]], now: float) -> tuple[float, str, datetime | None, float] | None:
    """(away message time, its text, its wake time or None, window end) when the owner is away now."""
    messages = [(ts, text) for ts, text in messages if ts]  # an unstamped record cannot open or close a window
    for i in range(len(messages) - 1, -1, -1):
        ts, text = messages[i]
        if not AWAY_RE.search(text):
            continue
        later = messages[i + 1 :]
        if any(t - ts > FOLLOW_UP_MIN * 60 for t, _ in later):
            return None  # the owner came back after this away message
        wake = wake_time(text, ts) if ts else None
        end = wake.timestamp() if wake else ts + AWAY_DEFAULT_H * 3600
        return (ts, text, wake, end) if ts and now < end else None
    return None


def closing_check_problems(message: str) -> list[str]:
    lines = message.split("\n")
    start = next((i for i, line in enumerate(lines) if HEADING in line), None)
    if start is None:
        return [f"no 「{HEADING}」 section"]
    items: dict[str, str] = {}
    for line in lines[start + 1 :]:
        m = ITEM_RE.match(line)
        if m:
            items[m.group(1).strip()] = m.group(2).strip()
    problems: list[str] = []
    for required in REQUIRED:
        hit = next((name for name in items if required in name), None)
        if hit is None:
            problems.append(f"item 「{required}」 missing")
            continue
        status = items[hit].lstrip("*_ ")
        word = next((s for s in STATUSES if status.startswith(s)), None)
        if word is None:
            problems.append(f"item 「{hit}」 has no status ({' / '.join(STATUSES)})")
        elif word in NEEDS_REASON and len(status[len(word) :].strip(" ：:，,（()）")) < 4:
            problems.append(f"item 「{hit}」 says {word} without a reason")
    return problems


def _field(spec: str, low: int, high: int) -> set[int] | None:
    """Values of one cron field (``*``, ``n``, ``a-b``, ``*/s``, ``a-b/s``, lists); None when unparsable."""
    out: set[int] = set()
    for part in spec.split(","):
        base, _, step_text = part.partition("/")
        try:
            step = int(step_text) if step_text else 1
            if base == "*":
                start, stop = low, high
            elif "-" in base:
                a, b = base.split("-", 1)
                start, stop = int(a), int(b)
            else:
                start = stop = int(base)
                if step_text:
                    stop = high
        except ValueError:
            return None
        if step < 1 or start < low or stop > high or start > stop:
            return None
        out.update(range(start, stop + 1, step))
    return out


def _cron_matches(cron: str):
    """A predicate ``datetime -> bool`` for a 5-field cron (dom/dow OR when both are restricted), or None."""
    fields = cron.split()
    if len(fields) != 5:
        return None
    parsed = [_field(spec, lo, hi) for spec, (lo, hi) in zip(fields, ((0, 59), (0, 23), (1, 31), (1, 12), (0, 7)))]
    if any(values is None for values in parsed):
        return None
    minute, hour, dom, month, dow = (values or set() for values in parsed)
    days = {d % 7 for d in dow}  # 0 and 7 are Sunday
    dom_any, dow_any = fields[2] == "*", fields[4] == "*"

    def matches(t: datetime) -> bool:
        if t.minute not in minute or t.hour not in hour or t.month not in month:
            return False
        on_dom, on_dow = t.day in dom, (t.isoweekday() % 7) in days
        if dom_any or dow_any:
            return on_dom and on_dow
        return on_dom or on_dow

    return matches


def _failed_tool_ids(records: list[dict]) -> set[str]:
    out: set[str] = set()
    for rec in records:
        content = (rec.get("message") or {}).get("content") if rec.get("type") == "user" else None
        if isinstance(content, list):
            for block in content:
                if isinstance(block, dict) and block.get("type") == "tool_result" and block.get("is_error"):
                    out.add(str(block.get("tool_use_id")))
    return out


def wake_cron_problem(records: list[dict], away_ts: float, wake: datetime) -> str | None:
    failed = _failed_tool_ids(records)
    crons: list[str] = []
    for rec in records:
        if rec.get("type") != "assistant":
            continue
        ts = kit.parse_ts(rec.get("timestamp"))
        if ts is None or ts < away_ts:
            continue
        content = (rec.get("message") or {}).get("content")
        if not isinstance(content, list):
            continue
        for block in content:
            if isinstance(block, dict) and block.get("type") == "tool_use" and block.get("name") == "CronCreate":
                cron = str((block.get("input") or {}).get("cron") or "")
                if cron and str(block.get("id")) not in failed:
                    crons.append(cron)
    if not crons:
        return f"no CronCreate after the away message although the owner asked to be called at {wake:%m-%d %H:%M}"
    after = datetime.fromtimestamp(away_ts)
    window = [wake + timedelta(minutes=d) for d in range(-WAKE_SLACK_MIN, WAKE_SLACK_MIN + 1)]
    for cron in crons:
        matches = _cron_matches(cron)
        if matches is not None and any(t > after and matches(t) for t in window):
            return None
    return (
        f"no CronCreate fires near the owner's wake time {wake:%m-%d %H:%M} "
        f"(made: {', '.join(crons[:4])}; check day and month)"
    )


def decide(message: str, records: list[dict], now: float) -> str | None:
    window = away_window(kit.owner_messages(records), now)
    if window is None:
        return None
    away_ts, away_text, wake, end = window
    problems = closing_check_problems(message)
    if wake is not None and CALL_RE.search(away_text):
        cron = wake_cron_problem(records, away_ts, wake)
        if cron:
            problems.append(cron)
    if not problems:
        return None
    until = time.strftime("%m-%d %H:%M", time.localtime(end))
    return (
        f"AWAY IDLE GUARD ({HOOK}): the owner is away until {until} (their message: \"{away_text[:80]}\"), "
        "and this turn would end with:\n" + "\n".join(f"  - {p}" for p in problems) + "\n"
        "Before going idle, do every item that does not need the owner (run_suite, independent reviews, "
        "measurements, doc/TODOS fixes, the next plan step a decided design allows), make sure a wake-up "
        "CronCreate fires at the owner's time (right day), then end the message with a 「收工檢查」 "
        "section: `- 完整測試：<status>`, `- 審查：<status>`, `- 文件：<status>`, `- 喚醒：<status>` plus any "
        "other item, each status one of 已做 / 進行中 / 背景中 / 不適用 + reason / 被擋 + reason. "
        "Waiting on a background task you started is 背景中."
    )


def mode() -> str:
    value = os.environ.get("AWAY_IDLE_GUARD_MODE", "block").strip().lower()
    return value if value in ("block", "warn", "off") else "block"


def main() -> int:
    payload = kit.read_payload()
    if payload is None:
        return kit.fail_open(HOOK, "stdin is not a JSON object")
    current = mode()
    if current == "off" or kit.is_subagent(payload) or payload.get("stop_hook_active"):
        return 0
    try:
        records = kit.tail_records(payload.get("transcript_path"), max_bytes=TAIL_BYTES)
        reason = decide(str(payload.get("last_assistant_message") or ""), records, time.time())
    except Exception as exc:  # a broken guard must never lock the session
        return kit.fail_open(HOOK, f"{exc.__class__.__name__}: {exc}")
    if not reason:
        return 0
    if current == "warn":
        return kit.emit({"systemMessage": reason})
    return kit.block_stop(reason)


if __name__ == "__main__":
    sys.exit(main())
