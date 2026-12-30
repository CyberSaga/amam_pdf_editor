"""Check results and the report.

A check has one of these outcomes:

``pass``   it held.
``fail``   it did not hold, and it is not a recorded gap: a regression, or a new finding.
``known``  it did not hold in the way ``known_gaps.KNOWN_GAPS`` records: not a new finding.
``fixed``  it held although ``known_gaps`` records it as a gap: remove the entry.
``error``  the area stopped before reaching its remaining checks.
``skip``   the area could not run (a test file is missing).
"""
from __future__ import annotations

import json
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from scripts.gui_acceptance.known_gaps import KNOWN_GAPS

if TYPE_CHECKING:
    from scripts.gui_acceptance.driver import App

BLOCKING = ("fail", "error")
#: A gap between two event-loop turns longer than this fails an area's ``responsive`` check.
STALL_LIMIT_MS = 1000


@dataclass
class Check:
    id: str
    status: str
    detail: str = ""
    shot: str = ""


@dataclass
class AreaResult:
    area: str
    checks: list[Check] = field(default_factory=list)
    stalls: list[list[float]] = field(default_factory=list)
    seconds: float = 0.0
    notes: list[str] = field(default_factory=list)

    @property
    def blocking(self) -> bool:
        return any(check.status in BLOCKING for check in self.checks)


class Recorder:
    """Collects one area's checks.  ``app`` is ``None`` until the app is up."""

    def __init__(self, area: str) -> None:
        self.result = AreaResult(area)
        self.app: App | None = None
        self._started = time.monotonic()
        self._measured_stalls: list[list[float]] = []

    def check(self, name: str, ok: object, detail: object = "") -> bool:
        """Record ``<area>.<name>``.  A failing check gets a screenshot."""
        check_id = f"{self.result.area}.{name}"
        gap = KNOWN_GAPS.get(check_id)
        text = str(detail)
        if ok:
            status = "fixed" if gap else "pass"
        elif gap and gap.seen in text:
            status = "known"
            text += f" | recorded gap: {gap.note}"
        else:
            status = "fail"
            if gap:
                text += f" | NOT the recorded gap, which shows {gap.seen!r}"
        shot = ""
        if not ok and self.app is not None:
            try:
                shot = self.app.shot(name.replace(".", "_"))
            except Exception as exc:  # a screenshot must never cost the check itself
                text += f" | no screenshot: {exc}"
        self.result.checks.append(Check(check_id, status, text[:1200], shot))
        self.drain_stalls()
        print(f"  [{status:5}] {check_id} {text[:300]}", flush=True)
        return bool(ok)

    def record(self, name: str, status: str, detail: str) -> None:
        self.result.checks.append(Check(f"{self.result.area}.{name}", status, detail[:2000]))
        shown = detail.strip().splitlines()[-1][:300] if status == "error" and detail.strip() else detail[:300]
        print(f"  [{status:5}] {self.result.area}.{name} {shown}", flush=True)

    def note(self, text: str) -> None:
        self.result.notes.append(text)
        print(f"  note: {text[:300]}", flush=True)

    def drain_stalls(self) -> list[list[float]]:
        """Move the app's recorded stalls into the result; the ones since the last drain."""
        if self.app is None:
            return []
        try:
            new = self.app.stalls()
        except Exception:
            return []
        self.result.stalls.extend(new)
        return new

    def measured_stalls(self) -> list[list[float]]:
        """Stalls since the last drain, for a check that measures them itself: they are judged by
        that check and left out of the area's ``responsive`` check."""
        new = self.drain_stalls()
        self._measured_stalls.extend(new)
        return new

    def finish(self) -> AreaResult:
        self.drain_stalls()
        unmeasured = [s for s in self.result.stalls if s not in self._measured_stalls]
        if self.app is not None and not any(c.status == "skip" for c in self.result.checks):
            worst = max((s[1] for s in unmeasured), default=0)
            self.check(
                "responsive", worst <= STALL_LIMIT_MS,
                f"longest stall {worst:.0f} ms (limit {STALL_LIMIT_MS}); stalls over 400 ms: "
                f"{[int(s[1]) for s in unmeasured if s[1] > 400]}",
            )
        self.result.seconds = round(time.monotonic() - self._started, 1)
        return self.result


def write_report(out_dir: Path, results: list[AreaResult], meta: dict[str, object]) -> dict[str, object]:
    """Write ``report.json`` and ``report.md`` into ``out_dir``; the summary dict."""
    checks = [check for result in results for check in result.checks]
    counts = {status: sum(1 for c in checks if c.status == status) for status in ("pass", "fail", "known", "fixed", "error", "skip")}
    reached = {check.id for check in checks}
    areas_run = {result.area for result in results}
    not_reached = sorted(gap for gap in KNOWN_GAPS if gap.split(".", 1)[0] in areas_run and gap not in reached)
    summary: dict[str, object] = {
        **meta,
        "verdict": "FAIL" if counts["fail"] or counts["error"] else "PASS",
        "counts": counts,
        "known_gaps_not_reached": not_reached,
        "areas": [asdict(result) for result in results],
    }
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "report.json").write_text(json.dumps(summary, ensure_ascii=False, indent=1), encoding="utf-8")

    lines = [
        f"# GUI acceptance: {summary['verdict']}",
        "",
        " | ".join(f"{status} {count}" for status, count in counts.items()),
        "",
        *(f"- {key}: {value}" for key, value in meta.items()),
        "",
    ]
    for title, statuses in (("Failed or stopped", BLOCKING), ("Fixed: remove from known_gaps.py", ("fixed",)), ("Skipped", ("skip",))):
        rows = [c for c in checks if c.status in statuses]
        if rows:
            lines += [f"## {title}", ""]
            for c in rows:
                lines += [f"- **{c.id}** ({c.status}): {c.detail}" + (f"  \n  screenshot: `{c.shot}`" if c.shot else "")]
            lines.append("")
    known = [c for c in checks if c.status == "known"]
    if known:
        lines += ["## Recorded gaps still present (not regressions)", "", *(f"- {c.id}: {c.detail}" for c in known), ""]
    if not_reached:
        lines += ["## Recorded gaps this run never reached", "", *(f"- {gap}" for gap in not_reached), ""]
    lines += ["## Areas", ""]
    for result in results:
        tally = {s: sum(1 for c in result.checks if c.status == s) for s in counts}
        worst = max((s[1] for s in result.stalls), default=0)
        lines.append(
            f"- {result.area}: {result.seconds} s, "
            + ", ".join(f"{s} {n}" for s, n in tally.items() if n)
            + f", longest stall {worst:.0f} ms"
        )
        lines += [f"  - note: {note}" for note in result.notes]
    lines += ["", "## Passed", "", *(f"- {c.id}" + (f": {c.detail}" if c.detail else "") for c in checks if c.status == "pass"), ""]
    (out_dir / "report.md").write_text("\n".join(lines), encoding="utf-8")
    return summary


def summarize(reports: list[dict[str, object]]) -> tuple[list[str], str]:
    """The totals of a run made in several commands: printable lines and the verdict.  Give each
    area's first run only; a re-run is reported next to the totals, not inside them."""
    areas = [area for report in reports for area in report["areas"]]  # type: ignore[union-attr]
    names = [area["area"] for area in areas]
    twice = sorted({name for name in names if names.count(name) > 1})
    if twice:
        raise ValueError(f"in more than one report: {', '.join(twice)}; leave the re-run out")
    heads = sorted({str(report.get("head")) for report in reports})
    if len(heads) > 1:
        raise ValueError(f"the reports are from different commits: {', '.join(heads)}")
    found = [check for area in areas for check in area["checks"]]
    order = ("pass", "fail", "known", "fixed", "error", "skip")

    def tally(checks: list[dict[str, str]]) -> dict[str, int]:
        return {status: sum(1 for c in checks if c["status"] == status) for status in order}

    totals = tally(found)
    verdict = "FAIL" if totals["fail"] or totals["error"] else "PASS"
    seconds = sum(area["seconds"] for area in areas)
    lines = [f"{verdict} at {heads[0] if heads else 'unknown'}: " + " | ".join(f"{s} {n}" for s, n in totals.items()) + f" | {len(areas)} areas, {seconds:.0f} s", ""]
    for area in areas:
        lines.append(f"{area['area']:16} {area['seconds']:6.1f} s  " + ", ".join(f"{s} {n}" for s, n in tally(area["checks"]).items() if n))
    for status in order[1:]:
        rows = [c for c in found if c["status"] == status]
        if rows:
            lines += ["", f"{status}:", *(f"  {c['id']}: {c['detail'][:300]}" + (f" | {c['shot']}" if c["shot"] and status == "fail" else "") for c in rows)]
    return lines, verdict


_HOLDS = ("pass", "fixed")


def compare(now: dict[str, object], base: dict[str, object]) -> tuple[list[str], list[str]]:
    """The lines of ``compare.md`` for two summaries of the same areas, and the checks that hold on
    the base and not now.  Only this proves where a gap came from: a recorded gap that the base also
    shows predates the range; one the base does not show came in with it."""
    def statuses(summary: dict[str, object]) -> dict[str, str]:
        return {c["id"]: c["status"] for area in summary["areas"] for c in area["checks"]}  # type: ignore[union-attr]

    current, before = statuses(now), statuses(base)
    groups: dict[str, list[str]] = {"broke": [], "predates": [], "new": [], "unknown": []}
    for check_id, status in current.items():
        old = before.get(check_id)
        row = f"- {check_id}: now {status}, base {old or 'not reached'}"
        if status in _HOLDS:
            if old in ("fail", "known"):
                groups["new"].append(row)
        elif status in ("fail", "known"):
            if old in _HOLDS:
                groups["broke"].append(row)
            elif old in ("fail", "known"):
                groups["predates"].append(row)
            else:
                groups["unknown"].append(row)
    lines = [f"# GUI acceptance: {now.get('head')} against base {base.get('head')}", ""]
    for key, title in (
        ("broke", "Holds on the base, not now: came in with the range"),
        ("predates", "Does not hold on either: predates the range"),
        ("unknown", "Does not hold now, the base run never reached it: no evidence either way"),
        ("new", "Holds now, not on the base: added or repaired in the range"),
    ):
        lines += [f"## {title}", "", *(groups[key] or ["- none"]), ""]
    stopped = [f"- {c['id']}: {str(c['detail'])[-300:]}" for area in base["areas"] for c in area["checks"] if c["status"] == "error"]  # type: ignore[union-attr]
    if stopped:
        lines += ["## Base areas that stopped early (their later checks are 'not reached')", "", *stopped, ""]
    return lines, [row.split(":", 1)[0][2:] for row in groups["broke"]]
