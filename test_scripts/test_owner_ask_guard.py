"""Tests for scripts/hooks/owner_ask_guard.py (Stop hook, plans/owner-load-reduction.md §3.2).

The guard finds sentences that ask the owner to decide, approve, confirm or
reply.  Such a sentence passes only on a line that carries an open queue ID
written by `owner_ask.py brief` (or an indented line under one).  It does not
depend on any heading.  The replay over the real 11-24..11-29 transcript is
the local-only test at the end.
"""
from __future__ import annotations

import io
import json
import os
import sys
from datetime import datetime
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(REPO_ROOT / "scripts" / "hooks"))
sys.path.insert(0, str(REPO_ROOT / "scripts"))

import owner_ask as oa  # noqa: E402
import owner_ask_guard as guard  # noqa: E402

ASKS = [
    "要不要 commit？",
    "這是設計變動，要不要做請你決定。",
    "## 要你決定",
    "是否採用「驗證期間延後 OCR 套用」？",
    "你選定後我再往下做。",
    "要怎麼做？",
    "如果你認為被拒絕時 Del 應該落回物件刪除，請告訴我，我會改。",
    "**請回覆：** 記憶體規則、gs 三項。",
    "要不要做 CLIPPED，看你是否預期有不在圖層內的大量裁切內容。",
    "要我把 B4 的 implementer prompt 拿來派工嗎？",
    "Shall I run the probe?",
    "Should I commit this now?",
    "Want me to start step 4?",
    "Please confirm the memory cap.",
    "It's your call.",
    "Do you want the strict rule?",
    "你選 A 還是 B？",
    "你選 A 或 B。",
    "你選 A 嗎？",
    "「要不要先做 B？」",
    "請你看「方案 A」，選一個。",
    "你選 A？",
    "最後一個問題：「要不要我先做 B？」",
    "1. 「要不要我先做 B？」",
    "測試已通過。「要不要我先做 B？」",
    "你選 A 我就開始做。",
    "你選 A 的話我就開始。",
    "你選 A，我就照做。",
    "最後一個問句：「要不要我先做 B？」",
    "兩個選項：「保留還是刪除？」",
    "標題：「要不要先 push？」",
    "訊息：「要不要重跑？」",
    "測試：「要不要重跑？」",
]

NOT_ASKS = [
    "曲線上的點擊允許 0.0025 pt 單向誤差，用的是你同意的方案。",
    "照你選的 A，接線測試會鎖住 controller。",
    "這與你選的 A 有出入，我先維持 A，不改。",
    "那項不再需要你決定。",
    "全套測試跑完我會回報。",
    "我現在開始實作，從紅燈測試做起。",
    "B4 還沒開始；你沒有指定時間。",
    "The suite passed and nothing is pushed.",
    "I should note that the cache was cold.",
    "決定：照交接文件，用獨立模式。",
    "你已經選了 B，所以我照 B 做。",
    "我沒有替你選，也沒有套用任何一項。",
    "我不會替你決定這件事。",
    "我沒有照這個意思等你。",
    "沒有在等你回覆。",
    "這代表啟動時機原本由你掌握。",
    "已記錄你選 B 的決定：O-4 維持現狀。",
    "- **O-4：** 已記錄你選 A，O-4 維持已知限制，不改程式碼。",
    "在你回覆之前，我繼續做不依賴它的事：Carbon 審查前的大小估算。",
    "這個建議在你回覆前還沒有第二意見。",
    "完成後我會對照程式碼判讀結果，再決定要不要走決策佇列重新決定。",
    "Windows 實測、Carbon 審查和 /verify 我照常往下做，不等你的答覆。",
    "所以第一次刪除改成「依檔案大小決定要不要讓出」，可以重用現有路徑。",
    "頁面不替待決事項下結論，也沒有要你選。",
    "刪除卡頓的決策（OA-20261220-03）仍在等你回覆，只擋開旗標這一步。",
    "卡頓（OA-20261220-03），這項要等你回覆。",
    "`lane/b7-drafts` 沒有推送，推送由你手動做。",
]


@pytest.mark.parametrize("text", ASKS)
def test_ask_sentences_are_found(text: str) -> None:
    assert guard.ask_sentences(text), text


# The exemption class (Astra 11-30): an exemption must never swallow a real ask.  Every
# ask stays an ask when numbered, after a finished status sentence, or quoted after a
# lead-in that does not mark an example.
WRAPS = ["1. {}", "- {}", "測試已通過。{}", "最後一個問題：「{}」", "問句：「{}」", "選項：「{}」",
         "標題：「{}」", "訊息：「{}」", "測試：「{}」"]


@pytest.mark.parametrize("wrap", WRAPS)
@pytest.mark.parametrize("text", ASKS)
def test_exemptions_never_swallow_an_ask(text: str, wrap: str) -> None:
    assert guard.ask_sentences(wrap.format(text)), wrap.format(text)


@pytest.mark.parametrize("text", NOT_ASKS)
def test_reports_and_past_references_are_not_asks(text: str) -> None:
    assert guard.ask_sentences(text) == [], text


def test_asks_inside_code_fences_are_ignored() -> None:
    assert guard.ask_sentences("例子：\n```\n要不要 commit？\n```\n完成。") == []


@pytest.fixture()
def queue(tmp_path: Path) -> Path:
    q = tmp_path / "queue.jsonl"
    oa.add_item(q, cls="U", question="刪除後要不要一次 Undo 整批？", option_a="整批", option_b="逐個",
                recommend="A，你選哪個我都照做", key="k1", now=datetime(2026, 11, 30, 9))
    return q


def test_brief_output_passes(queue: Path) -> None:
    msg = "向量刪除的測試都通過了。\n\n" + oa.brief(queue)
    assert guard.decide(msg, stop_hook_active=False, allowed=oa.brief_lines(queue)) is None


def test_ask_outside_the_brief_block_is_blocked(queue: Path) -> None:
    msg = oa.brief(queue) + "\n\n另外，要不要順便 push？"
    reason = guard.decide(msg, stop_hook_active=False, allowed=oa.brief_lines(queue))
    assert reason and "要不要順便 push" in reason
    assert "owner_ask.py add" in reason and "decisions.md" in reason


def test_block_reason_forbids_starting_unrequested_work(queue: Path) -> None:
    msg = "要現在啟動 Opus 實作續跑，需要你把 session 切回 Opus（`/model`）。"
    reason = guard.decide(msg, stop_hook_active=False, allowed=oa.brief_lines(queue))
    assert reason is not None
    assert "do NOT use this retry to start unrequested work" in reason
    assert "rewrite the reply without the ask and stop" in reason


@pytest.mark.parametrize(
    "text",
    [
        "我沒有頭緒，等你決定。",
        "這件事由你決定。",
        "要我替你選一個嗎？",
    ],
)
def test_similar_real_asks_still_caught(text: str) -> None:
    assert guard.ask_sentences(text), text


def test_unknown_or_answered_id_does_not_exempt(queue: Path) -> None:
    fake = "- [OA-20261130-07] 要不要改成紅色？"
    assert guard.decide(fake, stop_hook_active=False, allowed=oa.brief_lines(queue))
    genuine = oa.brief(queue)
    oa.answer_item(queue, "OA-20261130-01", "A", now=datetime(2026, 11, 30, 10))
    assert guard.decide(genuine, stop_hook_active=False, allowed=oa.brief_lines(queue))


def test_open_id_with_a_substituted_question_is_blocked(queue: Path) -> None:
    msg = "- [OA-20261130-01] （U）要不要順便 push？"
    assert guard.decide(msg, stop_hook_active=False, allowed=oa.brief_lines(queue))


def test_unrelated_ask_indented_under_a_real_item_is_blocked(queue: Path) -> None:
    msg = oa.brief(queue) + "\n  - 要不要順便 push？"
    reason = guard.decide(msg, stop_hook_active=False, allowed=oa.brief_lines(queue))
    assert reason and "push" in reason


@pytest.mark.parametrize("fence", ["```\n~~~\n```", "````\n```\n````", "~~~\n```\n~~~"])
def test_ask_after_a_fence_with_other_delimiters_is_found(fence: str) -> None:
    assert guard.ask_sentences(fence + "\nShould I push?")


@pytest.mark.parametrize("text", ["Please\nconfirm the memory cap.", "Can you confirm the memory cap?",
                                  "請你\n確認記憶體上限。"])
def test_wrapped_and_polite_asks_are_found(text: str) -> None:
    assert guard.ask_sentences(text), text


@pytest.mark.parametrize("text", ["No action needs your approval.", "Nothing here needs your decision."])
def test_negated_needs_your_is_not_an_ask(text: str) -> None:
    assert guard.ask_sentences(text) == [], text


def test_heading_alone_does_not_exempt(queue: Path) -> None:
    msg = "**等你決定**\n- 要不要 commit？"
    assert guard.decide(msg, stop_hook_active=False, allowed=oa.brief_lines(queue))


def test_second_stop_passes() -> None:
    assert guard.decide("要不要 commit？", stop_hook_active=True, allowed=set()) is None


def test_clean_message_passes() -> None:
    assert guard.decide("全套測試通過，已 commit 到 lane。", stop_hook_active=False, allowed=set()) is None


def _run(payload: object, env: dict[str, str], monkeypatch: pytest.MonkeyPatch) -> tuple[int, str]:
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    raw = payload if isinstance(payload, str) else json.dumps(payload)
    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(raw.encode("utf-8"))))
    out = io.BytesIO()
    monkeypatch.setattr(sys, "stdout", io.TextIOWrapper(out, encoding="ascii"))
    code = guard.main()
    sys.stdout.flush()
    return code, out.getvalue().decode("ascii")


def test_main_blocks_in_block_mode(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    env = {"OWNER_ASK_QUEUE": str(tmp_path / "q.jsonl"), "OWNER_ASK_GUARD_MODE": "block"}
    code, out = _run({"last_assistant_message": "要不要 commit？", "stop_hook_active": False}, env, monkeypatch)
    assert code == 0 and json.loads(out)["decision"] == "block"


def test_main_warns_without_blocking_in_warn_mode(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    env = {"OWNER_ASK_QUEUE": str(tmp_path / "q.jsonl"), "OWNER_ASK_GUARD_MODE": "warn"}
    code, out = _run({"last_assistant_message": "要不要 commit？", "stop_hook_active": False}, env, monkeypatch)
    obj = json.loads(out)
    assert code == 0 and "decision" not in obj and "owner_ask" in obj["systemMessage"]


def test_main_off_mode_and_subagents_pass(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    env = {"OWNER_ASK_QUEUE": str(tmp_path / "q.jsonl"), "OWNER_ASK_GUARD_MODE": "off"}
    assert _run({"last_assistant_message": "要不要 commit？"}, env, monkeypatch) == (0, "")
    env["OWNER_ASK_GUARD_MODE"] = "block"
    assert _run({"last_assistant_message": "要不要 commit？", "agent_id": "a1"}, env, monkeypatch) == (0, "")


def test_main_fails_open_when_the_queue_is_unreadable(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    q = tmp_path / "q.jsonl"
    q.write_bytes(b"\xff\xfe not utf-8")
    env = {"OWNER_ASK_QUEUE": str(q), "OWNER_ASK_GUARD_MODE": "block"}
    code, out = _run({"last_assistant_message": "Should I enable Undo?", "stop_hook_active": False}, env, monkeypatch)
    assert code == 1 and out == ""


def test_retry_stop_reads_no_queue(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(*_a: object, **_k: object) -> set[str]:
        raise AssertionError("queue read on a retry stop")
    monkeypatch.setattr(oa, "brief_lines", boom)
    env = {"OWNER_ASK_QUEUE": str(tmp_path / "q.jsonl"), "OWNER_ASK_GUARD_MODE": "block"}
    assert _run({"last_assistant_message": "要不要 commit？", "stop_hook_active": True}, env, monkeypatch) == (0, "")


def test_main_fails_open_on_bad_payload(monkeypatch: pytest.MonkeyPatch) -> None:
    code, out = _run("not json", {}, monkeypatch)
    assert code == 1 and out == ""


# --------------------------------------------------------------------------- replay (local only)

CORPUS_DIR = Path(os.environ.get("OWNER_ASK_REPLAY_DIR", str(Path.home() / ".claude" / "owner-ask")))
CORPUS = CORPUS_DIR / "replay-corpus-1124-1129.json"
LABELS = CORPUS_DIR / "labels-frozen-1124-1129.json"


@pytest.mark.local_only
@pytest.mark.skipif(not (CORPUS.exists() and LABELS.exists()), reason="replay corpus is local and untracked")
def test_replay_recall_and_false_positives() -> None:
    """§6 stop condition: every labelled ask is caught; at most 3 non-asks flagged."""
    texts = {m["id"]: m["text"] for m in json.loads(CORPUS.read_text(encoding="utf-8"))["messages"]}
    labels = json.loads(LABELS.read_text(encoding="utf-8"))["labels"]
    missed = [lab["id"] for lab in labels if lab["ask"] and not guard.ask_sentences(texts[lab["id"]])]
    flagged = [lab["id"] for lab in labels if not lab["ask"] and guard.ask_sentences(texts[lab["id"]])]
    assert missed == [], f"asks the guard missed: {missed}"
    assert len(flagged) <= 3, f"non-asks flagged: {flagged}"
