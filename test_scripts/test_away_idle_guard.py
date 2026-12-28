"""Tests for scripts/hooks/away_idle_guard.py (Stop hook, owner 2026-12-08).

While the owner is away, a turn may end only with a 「收工檢查」 section covering the required
items, and a wake-up cron must fire at the owner's time.  The replay of the real 12-07/12-08
night (went idle at 01:00, cron set for 12-09) is the local-only test at the end.
"""
from __future__ import annotations

import io
import json
import os
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(REPO_ROOT / "scripts" / "hooks"))

import away_idle_guard as guard  # noqa: E402

NIGHT = datetime(2026, 12, 8, 0, 38)  # local time of the away message
GOOD_CHECK = """工作摘要。

**收工檢查**
- 完整測試：背景中（run_suite 跑到一半）
- 審查：已做
- 文件：已做
- 喚醒：已做（07:01 的提醒）
"""


def _iso(dt: datetime) -> str:
    return dt.astimezone().isoformat()


def _user(text: str, at: datetime) -> dict:
    return {"type": "user", "timestamp": _iso(at), "message": {"role": "user", "content": text}}


def _cron(cron: str, at: datetime) -> dict:
    return {
        "type": "assistant",
        "timestamp": _iso(at),
        "message": {"content": [{"type": "tool_use", "name": "CronCreate", "input": {"cron": cron, "prompt": "報告"}}]},
    }


def _night(*extra: dict) -> list[dict]:
    return [_user("我要睡了，持續工作明早七點再叫我", NIGHT), *extra]


def _now(dt: datetime) -> float:
    return dt.timestamp()


# --------------------------------------------------------------------------- the away window


@pytest.mark.parametrize(
    ("text", "clock"),
    [
        ("明早七點再叫我", (7, 0)),
        ("明天 7 點叫我", (7, 0)),
        ("明早七點半叫我", (7, 30)),
        ("十點叫我", (10, 0)),
        ("晚上十一點回報", (23, 0)),
        ("wake me at 7am", (7, 0)),
        ("07:15 report", (7, 15)),
        ("我要睡了", None),
        ("晚上我要睡了，明早七點叫我", (7, 0)),  # a period word elsewhere in the message does not shift the hour
        ("今天多做一點，明早七點叫我", (7, 0)),  # 「一點」 as "a bit"
        ("明早七點叫我，不要用到 16:09 的檔", (7, 0)),  # the time nearest the call word wins
        ("晚上十二點叫我", (0, 0)),
        ("凌晨一點叫我", (1, 0)),
        ("到晨報之前都不要停下來", (8, 0)),
    ],
)
def test_the_wake_clock_is_read_from_the_away_message(text, clock):
    assert guard.wake_clock(text) == clock


def test_the_wake_time_is_the_next_such_time_after_the_message():
    assert guard.wake_time("明早七點再叫我", NIGHT.timestamp()) == datetime(2026, 12, 8, 7, 0)
    evening = datetime(2026, 12, 7, 23, 50).timestamp()
    assert guard.wake_time("明早七點再叫我", evening) == datetime(2026, 12, 8, 7, 0)


@pytest.mark.parametrize(
    "text", ["離開全螢幕不預期編輯圖形", "縮放取消待處理的掃描聽起來不能接受", "Step 5 要怎麼做", "我昨天睡了三小時，報告寫好了嗎"],
)
def test_ordinary_messages_do_not_open_a_window(text):
    records = [_user(text, NIGHT)]
    assert guard.decide("沒有檢查段落", records, _now(NIGHT + timedelta(hours=1))) is None


def test_a_follow_up_instruction_keeps_the_window_and_a_later_message_closes_it():
    follow = _user("若佇列好的任務都做完了但距離七點還有兩小時以上，請找任務", NIGHT + timedelta(minutes=5))
    records = _night(follow)
    assert guard.decide("沒有檢查段落", records, _now(NIGHT + timedelta(hours=1))) is not None
    back = _user("為什麼在凌晨 1 點多就停下來了？", NIGHT + timedelta(hours=15))
    assert guard.decide("沒有檢查段落", [*records, back], _now(NIGHT + timedelta(hours=15, minutes=1))) is None


def test_the_window_ends_at_the_wake_time():
    records = _night(_cron("1 7 8 12 *", NIGHT + timedelta(minutes=1)))
    assert guard.decide("沒有檢查段落", records, _now(datetime(2026, 12, 8, 7, 5))) is None


def test_morning_report_phrase_opens_an_away_window():
    records = [_user("到晨報之前都不要停下來", NIGHT)]
    reason = guard.decide("沒有檢查段落", records, _now(NIGHT + timedelta(hours=2)))
    assert reason is not None and "收工檢查" in reason


# --------------------------------------------------------------------------- the closing check


def test_a_turn_without_the_closing_check_is_blocked_while_away():
    records = _night(_cron("1 7 8 12 *", NIGHT + timedelta(minutes=1)))
    reason = guard.decide("現在沒有排隊中的工作，07:01 提醒會照預定回報。", records, _now(NIGHT + timedelta(hours=1)))
    assert reason is not None and "收工檢查" in reason


def test_a_complete_closing_check_and_a_right_cron_pass():
    records = _night(_cron("1 7 8 12 *", NIGHT + timedelta(minutes=1)))
    assert guard.decide(GOOD_CHECK, records, _now(NIGHT + timedelta(hours=1))) is None


@pytest.mark.parametrize(
    ("check", "problem"),
    [
        (GOOD_CHECK.replace("- 審查：已做\n", ""), "「審查」 missing"),
        (GOOD_CHECK.replace("審查：已做", "審查：等一下"), "no status"),
        (GOOD_CHECK.replace("審查：已做", "審查：被擋"), "without a reason"),
        (GOOD_CHECK.replace("文件：已做", "文件：不適用"), "without a reason"),
    ],
)
def test_each_closing_check_item_needs_a_status_and_blocked_needs_a_reason(check, problem):
    assert any(problem in p for p in guard.closing_check_problems(check)), guard.closing_check_problems(check)


def test_blocked_with_a_reason_passes():
    check = GOOD_CHECK.replace("審查：已做", "審查：被擋（OA-20261208-01 沒有預設，審查對象還沒寫）")
    assert guard.closing_check_problems(check) == []


# --------------------------------------------------------------------------- the wake-up cron


def test_a_cron_on_the_wrong_day_is_blocked():
    """The 12-08 failure: the owner wakes 12-08 07:00, the cron fired 12-09 07:01."""
    records = _night(_cron("1 7 9 12 *", NIGHT + timedelta(minutes=1)))
    reason = guard.decide(GOOD_CHECK, records, _now(NIGHT + timedelta(hours=1)))
    assert reason is not None and "wake time 12-08 07:00" in reason


def test_no_cron_at_all_is_blocked_when_the_owner_asked_to_be_called():
    reason = guard.decide(GOOD_CHECK, _night(), _now(NIGHT + timedelta(hours=1)))
    assert reason is not None and "no CronCreate" in reason


def test_a_daily_cron_at_the_wake_hour_passes():
    records = _night(_cron("57 6 * * *", NIGHT + timedelta(minutes=1)))
    assert guard.decide(GOOD_CHECK, records, _now(NIGHT + timedelta(hours=1))) is None


@pytest.mark.parametrize(
    ("cron", "ok"),
    [
        ("0 6,7 * * *", True),  # a list
        ("*/15 6-8 * * *", True),  # a step over a range
        ("0 7 * * 2", True),  # 2026-12-08 is a Tuesday
        ("0 7 * * 1", False),  # Mondays only: no wake-up on Tuesday
        ("0 7 9 12 *", False),
    ],
)
def test_cron_fields_are_read_in_full(cron, ok):
    records = _night(_cron(cron, NIGHT + timedelta(minutes=1)))
    reason = guard.decide(GOOD_CHECK, records, _now(NIGHT + timedelta(hours=1)))
    assert (reason is None) is ok, reason


def test_a_cron_call_that_returned_an_error_does_not_count():
    call = _cron("1 7 8 12 *", NIGHT + timedelta(minutes=1))
    call["message"]["content"][0]["id"] = "toolu_x"
    failed = {
        "type": "user",
        "timestamp": _iso(NIGHT + timedelta(minutes=1, seconds=5)),
        "message": {"content": [{"type": "tool_result", "tool_use_id": "toolu_x", "is_error": True, "content": "bad"}]},
    }
    reason = guard.decide(GOOD_CHECK, _night(call, failed), _now(NIGHT + timedelta(hours=1)))
    assert reason is not None and "no CronCreate" in reason


def test_an_away_message_without_a_call_needs_no_cron():
    records = [_user("我要出門，持續工作", NIGHT)]
    assert guard.decide(GOOD_CHECK, records, _now(NIGHT + timedelta(hours=1))) is None


# --------------------------------------------------------------------------- the hook process


def _run(payload: dict, monkeypatch, capsys) -> tuple[int, str]:
    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(json.dumps(payload).encode("utf-8")), encoding="utf-8"))
    code = guard.main()
    return code, capsys.readouterr().out


def test_the_retry_stop_and_subagents_pass(tmp_path, monkeypatch, capsys):
    path = tmp_path / "t.jsonl"
    now = datetime.now()
    path.write_text(json.dumps(_user("我要睡了，持續工作", now - timedelta(minutes=10))) + "\n", encoding="utf-8")
    base = {"transcript_path": str(path), "last_assistant_message": "沒有檢查段落"}
    code, out = _run(base, monkeypatch, capsys)
    assert code == 0 and '"decision": "block"' in out.replace("'", '"')
    assert _run({**base, "stop_hook_active": True}, monkeypatch, capsys) == (0, "")
    assert _run({**base, "agent_id": "x"}, monkeypatch, capsys) == (0, "")


def test_a_bad_payload_fails_open(monkeypatch, capsys):
    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(b"not json"), encoding="utf-8"))
    assert guard.main() == 1  # kit.fail_open: a non-blocking error, the stop goes through
    assert "NOT checked" in capsys.readouterr().err


def test_warn_and_off_modes(tmp_path, monkeypatch, capsys):
    path = tmp_path / "t.jsonl"
    now = datetime.now()
    path.write_text(json.dumps(_user("我要睡了，持續工作", now - timedelta(minutes=10))) + "\n", encoding="utf-8")
    base = {"transcript_path": str(path), "last_assistant_message": "沒有檢查段落"}
    monkeypatch.setenv("AWAY_IDLE_GUARD_MODE", "warn")
    code, out = _run(base, monkeypatch, capsys)
    assert code == 0 and "systemMessage" in out and "block" not in out
    monkeypatch.setenv("AWAY_IDLE_GUARD_MODE", "off")
    assert _run(base, monkeypatch, capsys) == (0, "")


# --------------------------------------------------------------------------- replay (local only)


REAL = Path(os.environ.get("AWAY_GUARD_REPLAY_TRANSCRIPT", "")) if os.environ.get("AWAY_GUARD_REPLAY_TRANSCRIPT") else None


@pytest.mark.skipif(REAL is None or not REAL.exists(), reason="set AWAY_GUARD_REPLAY_TRANSCRIPT to the 12-08 session jsonl")
def test_replay_the_12_08_night_would_have_been_blocked():
    import _hookkit as kit

    records = kit.tail_records(REAL, max_bytes=guard.TAIL_BYTES)
    away = [(ts, t) for ts, t in kit.owner_messages(records) if "明早七點再叫我" in t]
    if not away:
        pytest.skip("the away message is not in the transcript tail")
    ts = away[-1][0]
    upto = [r for r in records if (kit.parse_ts(r.get("timestamp")) or 0) <= ts + 2 * 3600]
    reason = guard.decide("現在沒有排隊中的工作，07:01 提醒會照預定回報。", upto, ts + 2 * 3600)
    assert reason is not None and "收工檢查" in reason
