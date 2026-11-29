"""Tests for scripts/owner_ask.py, the owner decision queue (plans/owner-load-reduction.md §3.2).

Only U/R/S items reach the owner; I/P are refused toward plans/<feature>-decisions.md.
At most 2 ordinary items a day across sessions; critical items (R, security,
irreversible, scope growth, cost) are exempt and listed first.  A repeated
dedupe key is refused with the earlier date and answer.
"""
from __future__ import annotations

import json
import sys
from datetime import datetime
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(REPO_ROOT / "scripts"))

import owner_ask as oa  # noqa: E402

DAY1 = datetime(2026, 11, 30, 9, 0)
DAY2 = datetime(2026, 12, 1, 9, 0)


def _add(queue: Path, now: datetime = DAY1, **kw: object) -> tuple[int, str]:
    args = {
        "cls": "U",
        "question": "刪除向量後，要不要讓 Undo 一次還原整批？",
        "option_a": "按一次 Undo 還原整批刪除",
        "option_b": "每個物件各自 Undo",
        "recommend": "A",
        "key": "vector-delete-undo-granularity",
        "critical": False,
        "default": None,
        "default_after": None,
    }
    args.update(kw)
    return oa.add_item(queue, now=now, **args)  # type: ignore[arg-type]


@pytest.fixture()
def queue(tmp_path: Path) -> Path:
    return tmp_path / "queue.jsonl"


def test_add_writes_item_with_dated_id(queue: Path) -> None:
    code, msg = _add(queue)
    assert code == 0
    rows = [json.loads(line) for line in queue.read_text(encoding="utf-8").splitlines()]
    assert len(rows) == 1
    assert rows[0]["id"] == "OA-20261130-01"
    assert rows[0]["cls"] == "U" and rows[0]["answer"] is None
    assert "OA-20261130-01" in msg


@pytest.mark.parametrize("cls", ["I", "P", "i", "p"])
def test_internal_and_process_classes_are_refused(queue: Path, cls: str) -> None:
    code, msg = _add(queue, cls=cls)
    assert code != 0
    assert "decisions.md" in msg
    assert not queue.exists()


@pytest.mark.parametrize("cls", ["", "X", "UR"])
def test_unknown_class_is_refused(queue: Path, cls: str) -> None:
    code, _ = _add(queue, cls=cls)
    assert code != 0 and not queue.exists()


@pytest.mark.parametrize("field", ["question", "option_a", "option_b", "recommend", "key"])
def test_empty_required_field_is_refused(queue: Path, field: str) -> None:
    code, msg = _add(queue, **{field: "  "})
    assert code != 0 and not queue.exists()
    assert field in msg


def test_repeated_key_is_refused_with_date_and_answer(queue: Path) -> None:
    assert _add(queue)[0] == 0
    assert oa.answer_item(queue, "OA-20261130-01", "選 A", now=DAY1)[0] == 0
    code, msg = _add(queue, now=DAY2, question="另一種問法")
    assert code != 0
    assert "2026-11-30" in msg and "選 A" in msg
    assert len(queue.read_text(encoding="utf-8").splitlines()) == 2  # item + answer, nothing new


def test_repeated_key_while_still_open_says_not_answered(queue: Path) -> None:
    _add(queue)
    code, msg = _add(queue)
    assert code != 0 and "OA-20261130-01" in msg and "尚未回覆" in msg


def test_third_ordinary_item_of_the_day_is_refused(queue: Path) -> None:
    assert _add(queue, key="k1")[0] == 0
    assert _add(queue, key="k2")[0] == 0
    code, msg = _add(queue, key="k3")
    assert code != 0 and "2" in msg
    assert _add(queue, key="k3", now=DAY2)[0] == 0  # the next day counts afresh


def test_cap_counts_items_from_every_session(queue: Path) -> None:
    _add(queue, key="k1", session="cad")
    _add(queue, key="k2", session="tooling")
    assert _add(queue, key="k3", session="other")[0] != 0


def test_critical_items_bypass_the_cap(queue: Path) -> None:
    _add(queue, key="k1")
    _add(queue, key="k2")
    assert _add(queue, key="k3", critical=True, cls="S")[0] == 0
    assert _add(queue, key="k4", cls="R")[0] == 0  # R is always critical


def test_critical_items_do_not_use_up_the_cap(queue: Path) -> None:
    _add(queue, key="c1", cls="R")
    _add(queue, key="k1")
    assert _add(queue, key="k2")[0] == 0


def test_default_only_on_reversible_u_items(queue: Path) -> None:
    assert _add(queue, key="u", default="A", default_after="2026-12-01T08:00")[0] == 0
    code, msg = _add(queue, key="r", cls="R", default="A", default_after="2026-12-01T08:00")
    assert code != 0 and "預設" in msg
    code, _ = _add(queue, key="c", cls="S", critical=True, default="A", default_after="2026-12-01T08:00")
    assert code != 0


def test_default_needs_a_time(queue: Path) -> None:
    code, msg = _add(queue, default="A", default_after=None)
    assert code != 0 and "default-after" in msg


def test_answer_unknown_id_is_refused(queue: Path) -> None:
    _add(queue)
    assert oa.answer_item(queue, "OA-20261130-09", "A", now=DAY1)[0] != 0


def test_brief_lists_open_items_critical_first_with_ids(queue: Path) -> None:
    _add(queue, key="k1", question="一般問題？")
    _add(queue, key="c1", cls="R", question="會不會留下未加密副本？")
    text = oa.brief(queue, now=DAY1)
    assert text.startswith("**等你決定**")
    assert text.index("OA-20261130-02") < text.index("OA-20261130-01")
    assert "會不會留下未加密副本？" in text and "建議" in text
    assert "沒有預設" in text  # an R item says silence is not consent


def test_brief_omits_answered_items_and_says_when_empty(queue: Path) -> None:
    _add(queue)
    oa.answer_item(queue, "OA-20261130-01", "A", now=DAY1)
    assert "OA-20261130-01" not in oa.brief(queue, now=DAY1)
    assert "沒有" in oa.brief(queue, now=DAY1)
    assert "沒有" in oa.brief(queue.parent / "missing.jsonl", now=DAY1)


def test_open_ids(queue: Path) -> None:
    _add(queue, key="k1")
    _add(queue, key="k2")
    oa.answer_item(queue, "OA-20261130-01", "A", now=DAY1)
    assert oa.open_ids(queue) == {"OA-20261130-02"}


def test_ids_are_unique_after_an_answer_line(queue: Path) -> None:
    _add(queue, key="k1")
    oa.answer_item(queue, "OA-20261130-01", "A", now=DAY1)
    _add(queue, key="c1", cls="R")
    assert oa.open_ids(queue) == {"OA-20261130-02"}


def test_malformed_lines_are_ignored(queue: Path) -> None:
    queue.write_text("not json\n{\"id\": 3}\n", encoding="utf-8")
    assert _add(queue)[0] == 0
    assert oa.open_ids(queue) == {"OA-20261130-01"}


def test_queue_path_from_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("OWNER_ASK_QUEUE", str(tmp_path / "q.jsonl"))
    assert oa.queue_path() == tmp_path / "q.jsonl"
    monkeypatch.delenv("OWNER_ASK_QUEUE")
    assert oa.queue_path().name == "queue.jsonl"


def test_cli_add_and_brief(queue: Path, capsys: pytest.CaptureFixture[str]) -> None:
    argv = ["--queue", str(queue), "add", "--class", "U", "--question", "Q？", "--option-a", "a",
            "--option-b", "b", "--recommend", "A", "--key", "cli-key"]
    assert oa.main(argv) == 0
    assert oa.main(argv) != 0  # repeated key
    capsys.readouterr()
    assert oa.main(["--queue", str(queue), "brief"]) == 0
    assert "Q？" in capsys.readouterr().out


@pytest.mark.parametrize("sep", [chr(0x2028), chr(0x2029), chr(0x85), "\n", "\r"])
def test_line_separators_in_fields_survive_a_round_trip(queue: Path, sep: str) -> None:
    assert _add(queue, question=f"選 A{sep}還是 B？")[0] == 0
    assert oa.open_ids(queue) == {"OA-20261130-01"}
    assert _add(queue)[0] != 0  # the key is still known
    assert all(sep not in line for line in oa.brief_lines(queue))


def test_unreadable_queue_refuses_mutations(queue: Path) -> None:
    queue.write_bytes(b"\xff\xfe not utf-8")
    code, msg = _add(queue)
    assert code != 0 and "unreadable" in msg
    with pytest.raises(oa.QueueUnreadable):
        oa.open_ids(queue)


def test_due_default_resolves_the_item_in_every_view(queue: Path) -> None:
    _add(queue, default="A", default_after="2026-12-01T08:00")
    before, after = datetime(2026, 12, 1, 7), datetime(2026, 12, 2, 9)
    assert oa.open_ids(queue, now=before) == {"OA-20261130-01"}
    assert oa.open_ids(queue, now=after) == set()
    assert "OA-20261130-01" not in oa.brief(queue, now=after)
    code, msg = _add(queue, now=after)
    assert code != 0 and "預設" in msg


def test_owner_answer_before_the_deadline_wins(queue: Path) -> None:
    _add(queue, default="A", default_after="2026-12-01T08:00")
    oa.answer_item(queue, "OA-20261130-01", "選 B", now=DAY1)
    code, msg = _add(queue, now=datetime(2026, 12, 3, 9))
    assert code != 0 and "選 B" in msg


def test_bad_default_time_is_refused(queue: Path) -> None:
    code, msg = _add(queue, default="A", default_after="never")
    assert code != 0 and "default-after" in msg


@pytest.mark.parametrize("text", ["", "   ", "\n"])
def test_blank_answer_is_refused(queue: Path, text: str) -> None:
    _add(queue, cls="R")
    assert oa.answer_item(queue, "OA-20261130-01", text, now=DAY1)[0] != 0
    assert oa.open_ids(queue) == {"OA-20261130-01"}


def test_whitespace_answer_on_disk_counts_as_unanswered(queue: Path) -> None:
    _add(queue, cls="R")
    with open(queue, "a", encoding="utf-8") as fh:
        fh.write(json.dumps({"answer_for": "OA-20261130-01", "answer": "  ", "at": "x"}) + "\n")
    assert oa.open_ids(queue) == {"OA-20261130-01"}


def test_concurrent_adds_hold_the_lock(queue: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A second writer arriving between another writer's read and append must wait for it."""
    _add(queue, key="k0")
    real_append = oa._append
    inner: list[tuple[int, str]] = []

    def racing_append(q: Path, row: dict) -> None:
        if not inner and row.get("key") == "shared":
            monkeypatch.setattr(oa, "LOCK_TIMEOUT_S", 0.2)
            inner.append(_add(queue, key="shared"))  # lock held by the outer add -> times out
        real_append(q, row)

    monkeypatch.setattr(oa, "_append", racing_append)
    assert _add(queue, key="shared")[0] == 0
    assert inner and inner[0][0] != 0 and "lock" in inner[0][1]
    assert len(oa.open_ids(queue)) == 2
