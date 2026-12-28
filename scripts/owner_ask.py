#!/usr/bin/env python3
"""Owner decision queue (plans/owner-load-reduction.md §3.2).

Every question for the owner goes through here, never as free text in a
message.  Only three classes reach the owner:

  U  user-visible behaviour     R  file/data risk, security, irreversible
  S  scope, time, cost

I (internal mechanism) and P (process, tools, model comparisons) are refused:
the agent decides them and logs them in plans/<feature>-decisions.md.

* At most DAILY_CAP ordinary items are added per local date, counted across
  every session that shares the queue file.  Critical items (R always; S or U
  marked --critical for security, irreversible, scope growth or cost) are
  exempt and always listed first.
* A repeated --key is refused with the date it was asked and the answer.
* Only reversible, non-critical U items may carry a default; it takes effect at
  the first session after --default-after unless the owner objects.  Silence
  is never consent for anything else.

The queue is a local, untracked jsonl file: $OWNER_ASK_QUEUE, else
~/.claude/owner-ask/queue.jsonl.  Lines are append-only: an item line and,
later, an answer line {"answer_for": id, ...}.

  owner_ask.py add --class U --question ... --option-a ... --option-b ...
                   --recommend ... --key ... [--critical]
                   [--default A --default-after 2026-12-01T08:00]
  owner_ask.py answer OA-20261130-01 --text "選 A"
  owner_ask.py brief          # the 等你決定 block, one queue ID per item
"""
from __future__ import annotations

import argparse
import contextlib
import json
import os
import sys
import time
from collections.abc import Iterator
from datetime import datetime
from pathlib import Path

DAILY_CAP = 2
OWNER_CLASSES = ("U", "R", "S")
REFUSED_CLASSES = ("I", "P")
REQUIRED = ("question", "option_a", "option_b", "recommend", "key")
BRIEF_HEADING = "**等你決定**"
EMPTY_BRIEF = "- 目前沒有等你決定的事。"
LOCK_TIMEOUT_S = 5.0
LOCK_STALE_S = 30.0


class QueueUnreadable(Exception):
    """The queue file exists but cannot be read or decoded."""


def queue_path() -> Path:
    env = os.environ.get("OWNER_ASK_QUEUE")
    if env:
        return Path(env)
    return Path.home() / ".claude" / "owner-ask" / "queue.jsonl"


def _rows(queue: Path) -> list[dict]:
    try:
        text = queue.read_bytes().decode("utf-8")
    except FileNotFoundError:
        return []
    except (OSError, UnicodeDecodeError) as exc:
        raise QueueUnreadable(f"queue {queue} is unreadable: {exc}") from exc
    rows: list[dict] = []
    for line in text.split("\n"):  # physical lines only; U+2028 etc. stay inside a JSON string
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(row, dict):
            rows.append(row)
    return rows


def _clean(value: str) -> str:
    """One line of text: every line break (incl. U+2028/U+2029/U+0085) becomes a space."""
    return " ".join(part.strip() for part in str(value or "").splitlines() if part.strip())


def _parse_time(value: object) -> datetime | None:
    try:
        return datetime.fromisoformat(str(value))
    except ValueError:
        return None


def _items(rows: list[dict], now: datetime | None = None) -> list[dict]:
    """Item rows with their answer folded in (the last non-blank answer line wins).

    An unanswered U item whose default is due (`default_after` <= now) counts as
    answered by its default, in every view (brief, open IDs, repeated key).
    """
    items = [dict(r) for r in rows if isinstance(r.get("id"), str) and isinstance(r.get("key"), str)]
    by_id = {it["id"]: it for it in items}
    for it in items:
        if not str(it.get("answer") or "").strip():
            it["answer"] = None
    for r in rows:
        target = by_id.get(r.get("answer_for"))  # type: ignore[arg-type]
        if target is not None and str(r.get("answer") or "").strip():
            target["answer"] = r.get("answer")
            target["answered_at"] = r.get("at")
    if now is not None:
        for it in items:
            due = _parse_time(it.get("default_after"))
            if (it.get("answer") is None and it.get("default") and it.get("cls") == "U"
                    and not it.get("critical") and due is not None and due <= now):
                it["answer"] = f"預設 {it['default']}（{it['default_after']} 之後生效，你沒有反對）"
    return items


@contextlib.contextmanager
def _locked(queue: Path) -> Iterator[bool]:
    """Cross-process lock around read-validate-append; yields False on timeout."""
    lock = queue.with_name(queue.name + ".lock")
    lock.parent.mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + LOCK_TIMEOUT_S
    fd = None
    while fd is None:
        try:
            fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            try:
                if time.time() - lock.stat().st_mtime > LOCK_STALE_S:
                    lock.unlink()
                    continue
            except OSError:
                pass
            if time.monotonic() >= deadline:
                yield False
                return
            time.sleep(0.05)
    try:
        yield True
    finally:
        os.close(fd)
        with contextlib.suppress(OSError):
            lock.unlink()


def _append(queue: Path, row: dict) -> None:
    queue.parent.mkdir(parents=True, exist_ok=True)
    with open(queue, "a", encoding="utf-8", newline="\n") as fh:
        fh.write(json.dumps(row, ensure_ascii=False) + "\n")


def _is_critical(item: dict) -> bool:
    return item.get("cls") == "R" or bool(item.get("critical"))


def add_item(
    queue: Path,
    *,
    cls: str,
    question: str,
    option_a: str,
    option_b: str,
    recommend: str,
    key: str,
    critical: bool = False,
    default: str | None = None,
    default_after: str | None = None,
    session: str | None = None,
    now: datetime | None = None,
) -> tuple[int, str]:
    """Append one item; (0, message with the new ID) or (2, why it was refused)."""
    now = now or datetime.now()
    with _locked(queue) as got:
        if not got:
            return 2, f"queue lock busy for {LOCK_TIMEOUT_S} s (another session is writing); retry"
        try:
            return _add_locked(queue, cls=cls, question=question, option_a=option_a, option_b=option_b,
                               recommend=recommend, key=key, critical=critical, default=default,
                               default_after=default_after, session=session, now=now)
        except QueueUnreadable as exc:
            return 2, f"{exc}; nothing was added"


def _add_locked(
    queue: Path, *, cls: str, question: str, option_a: str, option_b: str, recommend: str, key: str,
    critical: bool, default: str | None, default_after: str | None, session: str | None, now: datetime,
) -> tuple[int, str]:
    question, option_a, option_b, recommend, key = (
        _clean(question), _clean(option_a), _clean(option_b), _clean(recommend), _clean(key))
    cls = (cls or "").strip().upper()
    if cls in REFUSED_CLASSES:
        return 2, (
            f"class {cls} is not an owner question: decide it yourself and log it in "
            "plans/<feature>-decisions.md (the briefing shows only the count). If the choice changes "
            "what the user sees, the file risk, or scope/time/cost, rewrite it as a U, R or S question."
        )
    if cls not in OWNER_CLASSES:
        return 2, f"class must be one of U, R, S (got {cls!r})"
    values = {"question": question, "option_a": option_a, "option_b": option_b,
              "recommend": recommend, "key": key}
    for name in REQUIRED:
        if not str(values[name] or "").strip():
            return 2, f"{name} is empty"
    is_critical = cls == "R" or critical
    if default is not None:
        if cls != "U" or is_critical:
            return 2, "只有可逆、非重大的 U 項目可以有預設；R、安全、不可逆、擴大範圍、增加花費沒有預設"
        if not default_after or _parse_time(default_after) is None:
            return 2, "a default needs a valid --default-after (ISO time, e.g. 2026-12-01T08:00)"

    items = _items(_rows(queue), now)
    for it in items:
        if it["key"] == key:
            asked = str(it.get("asked_at", ""))[:10]
            if it.get("answer") is None:
                return 2, f"key {key!r} was already asked on {asked} as {it['id']} and is 尚未回覆; wait for it"
            return 2, f"key {key!r} was already asked on {asked} as {it['id']}; the owner answered: {it['answer']}"

    day = now.strftime("%Y-%m-%d")
    today = [it for it in items if str(it.get("asked_at", "")).startswith(day)]
    if not is_critical and sum(not _is_critical(it) for it in today) >= DAILY_CAP:
        return 2, (
            f"today's {DAILY_CAP} ordinary owner questions are used up (all sessions). Hold this one for "
            "tomorrow's briefing, or mark it --critical only if it is R, security, irreversible, scope "
            "growth or cost."
        )

    stamp = now.strftime("%Y%m%d")
    taken = [it["id"] for it in items if it["id"].startswith(f"OA-{stamp}-")]
    seq = max((int(i.rsplit("-", 1)[1]) for i in taken if i.rsplit("-", 1)[1].isdigit()), default=0) + 1
    item_id = f"OA-{stamp}-{seq:02d}"
    _append(queue, {
        "id": item_id, "cls": cls, "critical": is_critical, "question": question,
        "option_a": option_a, "option_b": option_b, "recommend": recommend,
        "key": key, "default": _clean(default) if default else None, "default_after": default_after, "session": session,
        "asked_at": now.isoformat(timespec="seconds"), "answer": None,
    })
    return 0, f"queued {item_id}; put the output of `owner_ask.py brief` in your message"


def answer_item(queue: Path, item_id: str, text: str, now: datetime | None = None) -> tuple[int, str]:
    now = now or datetime.now()
    text = _clean(text)
    if not text:
        return 2, "the answer is blank; nothing was recorded"
    with _locked(queue) as got:
        if not got:
            return 2, f"queue lock busy for {LOCK_TIMEOUT_S} s (another session is writing); retry"
        try:
            known = {it["id"] for it in _items(_rows(queue))}
        except QueueUnreadable as exc:
            return 2, f"{exc}; nothing was recorded"
        if item_id not in known:
            return 2, f"no item {item_id}"
        _append(queue, {"answer_for": item_id, "answer": text, "at": now.isoformat(timespec="seconds")})
    return 0, f"recorded the answer to {item_id}"


def open_items(queue: Path, now: datetime | None = None) -> list[dict]:
    """Unanswered items, critical first.  Raises QueueUnreadable."""
    items = [it for it in _items(_rows(queue), now or datetime.now()) if it.get("answer") is None]
    return sorted(items, key=lambda it: (not _is_critical(it), it["id"]))


def open_ids(queue: Path, now: datetime | None = None) -> set[str]:
    return {it["id"] for it in open_items(queue, now)}


def brief_lines(queue: Path, now: datetime | None = None) -> set[str]:
    """The stripped lines `brief` prints now: the only lines the guard lets ask the owner."""
    return {line.strip() for line in brief(queue, now).split("\n") if line.strip()}


def brief(queue: Path, now: datetime | None = None) -> str:
    items = open_items(queue, now)
    if not items:
        return f"{BRIEF_HEADING}\n{EMPTY_BRIEF}"
    lines = [BRIEF_HEADING]
    for it in items:
        tag = "重大" if _is_critical(it) else it["cls"]
        lines.append(f"- [{it['id']}] （{tag}）{it['question']}")
        lines.append(f"  - 選 A：{it['option_a']}")
        lines.append(f"  - 選 B：{it['option_b']}")
        lines.append(f"  - 建議：{it['recommend']}")
        if it.get("default"):
            lines.append(f"  - 預設：{it['default']}，{it['default_after']} 之後的第一個 session 生效，除非你反對。")
        else:
            lines.append("  - 沒有預設：你沒回覆，受影響的工作就暫停。")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="owner_ask.py", description=__doc__.split("\n")[0])
    parser.add_argument("--queue", type=Path, default=None)
    sub = parser.add_subparsers(dest="cmd", required=True)
    p_add = sub.add_parser("add")
    p_add.add_argument("--class", dest="cls", required=True)
    for name in ("question", "option-a", "option-b", "recommend", "key"):
        p_add.add_argument(f"--{name}", required=True)
    p_add.add_argument("--critical", action="store_true")
    p_add.add_argument("--default")
    p_add.add_argument("--default-after")
    p_add.add_argument("--session")
    p_ans = sub.add_parser("answer")
    p_ans.add_argument("id")
    p_ans.add_argument("--text", required=True)
    sub.add_parser("brief")
    args = parser.parse_args(argv)
    queue = args.queue or queue_path()
    if args.cmd == "brief":
        try:
            out, code = brief(queue), 0
        except QueueUnreadable as exc:
            out, code = str(exc), 2
    elif args.cmd == "answer":
        code, out = answer_item(queue, args.id, args.text)
    else:
        code, out = add_item(
            queue, cls=args.cls, question=args.question, option_a=args.option_a,
            option_b=args.option_b, recommend=args.recommend, key=args.key, critical=args.critical,
            default=args.default, default_after=args.default_after, session=args.session,
        )
    stream = sys.stdout if code == 0 else sys.stderr
    stream.buffer.write((out + "\n").encode("utf-8"))
    stream.flush()
    return code


if __name__ == "__main__":
    sys.exit(main())
