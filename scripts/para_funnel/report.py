"""Tables of one U5 v2 run.  Every rate has its denominator beside it, and nothing measured is left out of one.

A result set with a missing, doubled or unknown case is refused: a report that silently drops what crashed would be green.
"""
from __future__ import annotations

import statistics
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Sequence

from scripts.para_funnel.differential import VIEWS

ROLES = ("holdout", "tuned")
REACHED = ("opened", "hit", "text", "target", "preview", "commit", "undo", "redo", "save", "reopen", "second")
#: These views read the tags that serve as truth, so their agreement with the tags proves nothing.
CIRCULAR = ("on", "u5")
#: A2's scoring script and probes opened the first six pages of a file at most: later pages were never looked at.
SCORED_PAGES = 6


def table(head: Sequence[str], rows: Iterable[Sequence[object]]) -> str:
    lines = ["| " + " | ".join(head) + " |", "|" + "---|" * len(head)]
    lines += ["| " + " | ".join(str(cell) for cell in row) + " |" for row in rows]
    return "\n".join(lines) + "\n"


def share(part: int, whole: int) -> str:
    return f"{part}/{whole} ({100 * part / whole:.1f} %)" if whole else "0/0"


def matched(cases: Sequence[dict], results: Sequence[dict]) -> list[dict]:
    """The results in case order; anything missing, doubled or unknown stops the report."""
    wanted, got = Counter(c["key"] for c in cases), Counter(r["key"] for r in results)
    if wanted != got:
        raise SystemExit(f"cases and results differ: missing {sum((wanted - got).values())}, extra {sum((got - wanted).values())}")
    by_key = {r["key"]: r for r in results}
    return [by_key[c["key"]] for c in cases]


def _count(rows: Sequence[dict], test: Callable[[dict], bool]) -> int:
    return sum(1 for row in rows if test(row))


# ----------------------------------------------------------------------------------------------------------- grouping


def _pages(groups: Sequence[dict]) -> list[tuple[dict, dict]]:
    return [(row, page) for row in groups for page in row["pages"] if page["status"] == "ok"]


def grouping_tables(groups: Sequence[dict]) -> str:
    pages = _pages(groups)
    kinds = [(role, tagged) for role in ROLES for tagged in (False, True)]
    out = ["### 頁面去向\n", table(("狀態", "檔"), sorted(Counter(r["status"] for r in groups).items()))]
    out.append(table(("頁狀態", "頁"), sorted(Counter(p["status"] for r in groups for p in r["pages"]).items())))
    rows = []
    for role, tagged in kinds:
        own = [(r, p) for r, p in pages if r["role"] == role and p["tagged"] == tagged]
        pairs = sum(p["pairs"] for _r, p in own)
        agree: Counter[str] = Counter()
        for _r, page in own:
            agree.update(page["agree"])
        differ = [sum(n for key, n in agree.items() if key[0] != key[at] and key[at] != "-") for at in (1, 2)]
        rows.append((
            role, "有" if tagged else "無", len({r["path"] for r, _p in own}), len(own),
            share(_count([p for _r, p in own], lambda p: not p["same_partition"]), len(own)), pairs,
            share(differ[0], pairs), share(differ[1], pairs),
            share(sum(n for key, n in agree.items() if key[1] == key[3]), sum(n for key, n in agree.items() if key[3] != "-")),
        ))
    out += ["\n### 新舊分組差異（同頁同一組相鄰行）\n", table(
        ("角色", "標籤", "檔", "頁", "分段有變的頁", "相鄰行對", "新舊判斷不同", "不給標籤時新舊不同", "A2 與 U5 原型一致"), rows)]
    out.append("\n### 對標籤的正確性（只有帶標籤的頁有真值）\n")
    rows = []
    tagged_pages = [(r, p) for r, p in pages if p["tagged"]]
    groups_of_pages = [
        ("holdout", [(r, p) for r, p in tagged_pages if r["role"] == "holdout"]),
        ("tuned", [(r, p) for r, p in tagged_pages if r["role"] == "tuned"]),
        ("tuned，A2 沒看過的頁", [(r, p) for r, p in tagged_pages if r["role"] == "tuned" and p["p"] >= SCORED_PAGES]),
    ]
    for role, own in groups_of_pages:
        for view in VIEWS:
            cells: list[object] = [role, view, "循環，不算證據" if view in CIRCULAR else "可計分"]
            for kind, right in (("same", 1), ("diff", 0)):
                total: Counter[int] = Counter()
                per_file: dict[str, Counter[int]] = defaultdict(Counter)
                for r, page in own:
                    for answer in (0, 1):
                        n = page["truth"].get(f"{kind}:{view}:{answer}", 0)
                        total[answer] += n
                        per_file[r["path"]][answer] += n
                means = [c[right] / sum(c.values()) for c in per_file.values() if sum(c.values())]
                cells += [share(total[right], sum(total.values())), f"{100 * statistics.fmean(means):.1f} %（{len(means)} 檔）" if means else "無"]
            rows.append(cells)
    out.append(table(("角色", "分組", "地位", "同段保留（行對）", "同段（檔平均）", "異段切開（行對）", "異段（檔平均）"), rows))
    truth: Counter[str] = Counter()
    for _r, page in pages:
        if page["tagged"]:
            truth.update({k: v for k, v in page["truth"].items() if ":" not in k})
    out.append(f"\n帶標籤頁上沒有真值而未計分的行對：{dict(truth)}\n")
    slow = sorted(p["ms_on"] - p["ms_off"] for _r, p in pages)
    if slow:
        out.append(f"\n開旗標每頁多花（毫秒）：中位 {slow[len(slow) // 2]}、p95 {slow[int(len(slow) * 0.95)]}、最大 {slow[-1]}\n")
    return "\n".join(out)


# ------------------------------------------------------------------------------------------------------------- funnel


def bucket(end: str) -> str:
    return end.split(":")[0]


def funnel_table(rows: Sequence[dict]) -> str:
    body = []
    for lane in ("on", "ocr", "off"):
        for role in ROLES:
            own = [r for r in rows if r["lane"] == lane and r["role"] == role]
            reached = Counter(stage for r in own for stage in r.get("stages", ()))
            body.append((lane, role, len(own), *(reached[s] for s in REACHED), _count(own, lambda r: r["end"] == "done")))
    return table(("路徑", "角色", "案例", *REACHED, "done"), body)


def ends_table(rows: Sequence[dict]) -> str:
    kinds = sorted({bucket(r["end"]) for r in rows})
    body = []
    for lane in ("on", "ocr", "off", "locked"):
        for role in ROLES:
            own = Counter(bucket(r["end"]) for r in rows if r["lane"] == lane and r["role"] == role)
            if own:
                body.append((lane, role, sum(own.values()), *(own[k] for k in kinds)))
    return table(("路徑", "角色", "案例", *kinds), body)


def family_table(rows: Sequence[dict]) -> str:
    body = []
    for name in sorted({r["family"] for r in rows}):
        own = [r for r in rows if r["family"] == name and r["lane"] == "on"]
        cells: list[object] = [name]
        for role in ROLES:
            part = [r for r in own if r["role"] == role]
            cells += [len({r["path"] for r in part}), share(_count(part, lambda r: r["end"] == "done"), len(part))]
        reasons = Counter(r["end"].split(":", 1)[1] for r in own if r["end"].startswith("refused:"))
        cells.append("、".join(f"{k} {v}" for k, v in reasons.most_common(3)))
        if own:
            body.append(cells)
    return table(("產製器", "留出檔", "留出完成", "調參檔", "調參完成", "最常見拒絕"), body)


def kind_table(rows: Sequence[dict]) -> str:
    body = []
    for shape, kind in ((s, k) for s in ("multi", "single") for k in ("repeat", "drop", "novel")):
        cells: list[object] = [{"multi": "多行段", "single": "單行"}[shape], {"repeat": "重打段內一詞", "drop": "刪一詞", "novel": "打段內沒有的字"}[kind]]
        for role in ROLES:
            own = [r for r in rows if (r["lane"], r["role"], r["shape"], r["kind"]) == ("on", role, shape, kind)]
            cells.append(share(_count(own, lambda r: r["end"] == "done"), len(own)))
        body.append(cells)
    return table(("段落", "編輯", "留出完成", "調參完成"), body)


def reason_table(rows: Sequence[dict]) -> str:
    refused = [r for r in rows if r["lane"] == "on" and r["end"].startswith("refused:")]
    files: dict[str, set[str]] = defaultdict(set)
    counts: Counter[tuple[str, str]] = Counter()
    for row in refused:
        reason = row["end"].split(":", 1)[1]
        files[reason].add(row["path"])
        counts[(reason, row["role"])] += 1
    order = sorted(files, key=lambda k: -sum(counts[(k, role)] for role in ROLES))
    return table(("拒絕原因", "留出案例", "調參案例", "檔"), [(k, counts[(k, "holdout")], counts[(k, "tuned")], len(files[k])) for k in order])


def ocr_tables(rows: Sequence[dict]) -> str:
    plain = {r["key"].rsplit(":", 1)[0]: r for r in rows if r["lane"] == "on"}
    pairs = Counter()
    for row in rows:
        if row["lane"] == "ocr":
            other = plain[row["key"].rsplit(":", 1)[0]]
            pairs[(bucket(other["end"]), bucket(row["end"]))] += 1
    out = [table(("同案例無 OCR", "同案例有 OCR", "案例"), [(a, b, n) for (a, b), n in sorted(pairs.items())])]
    seen: Counter[tuple[str, str]] = Counter()
    for row in rows:
        for stage, (near, far) in (row.get("ocr") or {}).items():
            seen[(stage, f"壓在段落上 {near}、別處 {far}")] += 1
    order = {name: at for at, name in enumerate(("planted", "committed", "undone", "redone", "reopened"))}
    out.append(table(("時點", "搜得到的 OCR 字", "案例"), [(a, b, n) for (a, b), n in sorted(seen.items(), key=lambda i: (order[i[0][0]], i[0][1]))]))
    return "\n".join(out)


def against_today(rows: Sequence[dict]) -> str:
    today = {r["key"].rsplit(":", 1)[0]: r for r in rows if r["lane"] == "off"}
    pairs: Counter[tuple[str, str]] = Counter()
    for row in rows:
        if row["lane"] == "on" and row["key"].rsplit(":", 1)[0] in today:
            pairs[(bucket(today[row["key"].rsplit(":", 1)[0]]["end"]), bucket(row["end"]))] += 1
    return table(("旗標關", "旗標開", "同點同規則案例"), [(a, b, n) for (a, b), n in sorted(pairs.items())])


def observations(rows: Sequence[dict]) -> str:
    done = [r for r in rows if r.get("facts") and r["lane"] in ("on", "ocr")]
    facts = [r["facts"] for r in done]
    refused = [r for r in rows if r["end"].startswith("refused:")]
    checked = [f for f in facts if "poppler" in f]
    return table(("觀察", "數字"), [
        ("提交後重新點同一處，段落文字等於新文字", share(_count(facts, lambda f: bool(f.get("regrouped_same"))), len(facts))),
        ("有字形可作 6 倍放大比對的提交", share(_count(facts, lambda f: f.get("commit", {}).get("still_6x") is not None), len(facts))),
        ("第二渲染器（Poppler）的判斷", "、".join(f"{k} {v}" for k, v in Counter(f["poppler"]["said"] for f in checked).most_common())),
        ("其中段外差異不編輯只另存就有", _count(checked, lambda f: "by_save" in f["poppler"] and not f["poppler"]["outside_px"])),
        ("原檔重渲染對照有雜訊", share(_count(facts, lambda f: bool(f.get("control"))), len(facts))),
        ("補進同字型字形的提交", share(_count(done, lambda r: bool(r.get("donor"))), len(done))),
        ("拒絕後文件未變", share(len(refused), len(refused) + _count(rows, lambda r: r["end"] == "changed_on_refusal"))),
        ("放不下，但可推開下方段落（未提交這條路）", _count(rows, lambda r: bool(r.get("shift_offered")))),
        ("語料原檔雜湊不變", share(_count(rows, lambda r: r.get("source_kept") is True), _count(rows, lambda r: "source_kept" in r))),
    ])


def _why(row: dict) -> str:
    facts = row.get("facts") or {}
    commit, poppler = facts.get("commit", {}), facts.get("poppler", {})
    parts = list(row.get("failed", ()))
    parts += [f"文字原本就看不見（{commit['hidden']}）"] if "hidden" in commit else []
    parts += [f"6 倍下 {commit['still_6x'][0]} 字，最大色階差 {commit['still_6x'][1]}"] if "still_glyph_pixels_changed" in parts else []
    parts += [f"Poppler 段外 {poppler['outside_px']} 像素，最大色階差 {poppler['step']}"] if poppler.get("outside_px") else []
    return "、".join(parts) or row.get("error", "") or row.get("tier", "")


def failures(rows: Sequence[dict]) -> str:
    bad = [r for r in rows if bucket(r["end"]) not in ("done", "refused", "not_tried", "other_tier")]  # unverified rows are listed too
    if not bad:
        return "無。\n"
    return table(("案例", "檔", "產製器", "結局", "沒過的檢查"), [
        (r["key"], r["path"].rsplit("/", 1)[-1], r["family"], r["end"], _why(r)) for r in bad
    ])


def render(cases: Sequence[dict], results: Sequence[dict], groups: Sequence[dict]) -> str:
    rows = matched(cases[1:], results[1:])
    return "\n".join([
        "# U5 v2 量測表\n", "由 `python -m scripts.para_funnel report` 產生；判讀見 `plans/u5v2-report.md`。\n",
        f"- 案例：`{cases[0]}`\n- 漏斗：`{results[0]}`\n- 分組：`{groups[0]}`\n",
        "## 一、分組\n", grouping_tables(groups[1:]), "## 二、漏斗\n", "### 走到哪一關\n", funnel_table(rows), "### 結局\n", ends_table(rows),
        "### 產製器（旗標開、無 OCR）\n", family_table(rows), "### 編輯種類（旗標開、無 OCR）\n", kind_table(rows), "### 拒絕原因（旗標開、無 OCR）\n", reason_table(rows),
        "### 失敗、錯誤、逾時逐筆\n", failures(rows), "### OCR 共存\n", ocr_tables(rows), "### 同一點，旗標關與開\n", against_today(rows),
        "### 其他觀察\n", observations(rows),
    ])
