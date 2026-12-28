"""Run the click-through acceptance and write a report.

    .venv\\Scripts\\python.exe -m scripts.gui_acceptance --changed          areas the uncommitted changes touch
    .venv\\Scripts\\python.exe -m scripts.gui_acceptance --changed main     areas that differ from main
    .venv\\Scripts\\python.exe -m scripts.gui_acceptance --areas search,ui  named areas
    .venv\\Scripts\\python.exe -m scripts.gui_acceptance --all
    .venv\\Scripts\\python.exe -m scripts.gui_acceptance --list
    ... --base a040a3ad     afterwards run the same areas on that revision's app and compare
    .venv\\Scripts\\python.exe -m scripts.gui_acceptance --extra FILE      the areas a script for one change adds
    .venv\\Scripts\\python.exe -m scripts.gui_acceptance --summary DIR ... totals of reports already written

Each area starts its own app window and sends it real mouse and keyboard input: leave the mouse and
keyboard alone while it runs.  Exit code 0: no check failed.  1: a check failed or an area stopped.
2: nothing ran.
"""
from __future__ import annotations

import argparse
import fnmatch
import io
import json
import os
import runpy
import secrets
import signal
import subprocess
import sys
import time
import traceback
import zipfile
from datetime import datetime
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from scripts.gui_acceptance.areas import AREAS, Area, Fixtures, MissingFixture  # noqa: E402
from scripts.gui_acceptance.checks import AreaResult, Recorder, compare, summarize, write_report  # noqa: E402
from scripts.gui_acceptance.driver import App, InputRefused  # noqa: E402

EVERYTHING = tuple(AREAS)
_TEXT = ("text_edit", "text_matrix", "paragraph")
_EDITS = ("text_edit", "annotate", "objects", "pages", "vector", "vector_move", "file_ops")
#: Path pattern -> areas whose flow runs that code.  Every matching row counts.  A product path that
#: matches no row runs everything: unknown reach is not "no reach".
RULES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("scripts/gui_acceptance/*", EVERYTHING),
    ("main.py", EVERYTHING),
    ("view/pdf_view.py", EVERYTHING),
    ("view/canvas_view.py", EVERYTHING),
    ("controller/pdf_controller.py", EVERYTHING),
    ("model/pdf_model.py", EVERYTHING),
    ("model/edit_commands.py", _EDITS),
    ("model/edit_requests.py", _EDITS),
    ("controller/history_key_filter.py", _EDITS),
    ("model/text_commit/*", _TEXT),
    ("model/form_proto/*", _TEXT),
    ("model/text_*.py", _TEXT),
    ("model/paragraph_*.py", _TEXT),
    ("model/pdf_text_edit.py", _TEXT),
    ("model/pdf_content_ops.py", _TEXT),
    ("model/page_content_text.py", _TEXT),
    ("model/joined_edit_runs.py", _TEXT),
    ("model/off_axis_shows.py", _TEXT),
    ("model/rtl_text.py", _TEXT),
    ("controller/text_*.py", _TEXT),
    ("view/text_edit*.py", _TEXT),
    ("view/text_inline_action_bar.py", _TEXT),
    ("view/text_live_strip.py", _TEXT),
    ("view/line_spacing_row.py", _TEXT),
    ("utils/text_chars.py", _TEXT),
    ("model/tools/search_tool.py", ("search",)),
    ("controller/search_coordinator.py", ("search",)),
    ("model/text_index_jobs.py", ("search", "text_edit")),
    ("model/selection_text.py", ("select_copy",)),
    ("view/text_selection.py", ("select_copy",)),
    ("model/tools/annotation_tool.py", ("annotate", "objects")),
    ("model/annot_geometry.py", ("annotate", "objects")),
    ("view/floating_note.py", ("annotate",)),
    ("view/object_selection.py", ("objects",)),
    ("model/object_*.py", ("objects",)),
    ("model/pdf_object_ops.py", ("objects",)),
    ("controller/object_op_refusals.py", ("objects",)),
    ("model/inline_image_*.py", ("objects",)),
    ("model/vector_paths/*", ("vector", "vector_move")),
    ("view/vector_selection.py", ("vector", "vector_move")),
    ("controller/vector_edit_coordinator.py", ("vector", "vector_move")),
    ("controller/object_probe_*.py", ("vector", "open_view")),
    ("utils/vector_selection_dto.py", ("vector",)),
    ("src/object_probe/*", ("vector", "open_view")),
    ("model/merge_session.py", ("pages",)),
    ("model/headless_merge.py", ("pages",)),
    ("model/page_refs.py", ("pages",)),
    ("model/navigation_graft.py", ("pages",)),
    ("model/outline_ops.py", ("pages", "open_view")),
    ("model/unrotated_page.py", ("pages", "text_edit")),
    ("controller/session_transfer.py", ("pages", "open_view")),
    ("view/dialogs/merge.py", ("pages",)),
    ("view/dialogs/export.py", ("pages",)),
    ("model/pdf_optimizer.py", ("file_ops",)),
    ("model/*_compaction.py", ("file_ops",)),
    ("model/signed_append_save.py", ("file_ops",)),
    ("model/write_gate.py", ("file_ops",)),
    ("model/doc_bytes.py", ("file_ops",)),
    ("model/watermark_raster.py", ("file_ops",)),
    ("model/tools/watermark_*.py", ("file_ops",)),
    ("view/dialogs/optimize.py", ("file_ops",)),
    ("view/dialogs/watermark.py", ("file_ops",)),
    ("view/dialogs/metadata.py", ("file_ops",)),
    ("view/message_boxes.py", ("file_ops", "pages")),
    ("controller/print_coordinator.py", ("file_ops",)),
    ("src/printing/*", ("file_ops",)),
    ("src/render_worker/*", ("open_view", "search", "region_first")),
    ("controller/page_render_coordinator.py", ("open_view", "region_first")),
    ("controller/thumbnail_coordinator.py", ("open_view",)),
    ("model/page_raster.py", ("open_view", "region_first")),
    ("model/page_region_raster.py", ("open_view", "region_first")),
    ("view/detachable_tab_bar.py", ("open_view",)),
    ("utils/preferences.py", ("open_view", "ui")),
    ("utils/theme_ids.py", ("open_view", "ui")),
    ("view/theme.py", ("open_view", "ui")),
    ("view/glyph_icons.py", ("ui",)),
    ("view/icons.py", ("ui",)),
    ("view/resources/*", ("ui",)),
    ("view/dialogs/password.py", ("encrypted",)),
    ("model/doc_bytes.py", ("encrypted",)),
    ("model/signed_append_save.py", ("encrypted",)),
    ("model/*_compaction.py", ("encrypted",)),
    ("src/render_worker/worker_main.py", ("encrypted",)),
    ("view/dialogs/ocr.py", ("ocr",)),
    ("controller/ocr_coordinator.py", ("ocr",)),
    ("model/tools/ocr_*.py", ("ocr",)),
    ("model/ocr_layer.py", ("ocr", *_EDITS)),  # taken off and put back around every edit and undo step
    ("model/ocr_history.py", ("ocr", *_EDITS)),
    ("utils/ocr_types.py", ("ocr",)),
    ("view/text_editing.py", ("ime",)),
    ("view/text_live_strip.py", ("ime",)),
)
_PRODUCT = ("model/", "view/", "controller/", "utils/", "src/")


def areas_for(paths: list[str]) -> tuple[list[str], dict[str, list[str]]]:
    """The areas to run for these changed paths, in ``AREAS`` order, and why: area -> paths."""
    why: dict[str, list[str]] = {}
    for path in paths:
        hits = [areas for pattern, areas in RULES if fnmatch.fnmatchcase(path, pattern)]
        if not hits and path.startswith(_PRODUCT) and path.endswith(".py"):
            hits = [EVERYTHING]
        for areas in hits:
            for area in areas:
                why.setdefault(area, []).append(path)
    return [area for area in AREAS if area in why], why


def changed_paths(base: str) -> list[str]:
    """Tracked paths that differ from ``base`` in the working tree, plus untracked files."""
    out: set[str] = set()
    for command in (["git", "diff", "--name-only", base], ["git", "ls-files", "--others", "--exclude-standard"]):
        done = subprocess.run(command, cwd=REPO, capture_output=True, text=True, encoding="utf-8", check=False)
        if done.returncode:
            raise SystemExit(f"{' '.join(command)} failed: {done.stderr.strip()}")
        out.update(line.strip() for line in done.stdout.splitlines() if line.strip())
    return sorted(out)


def _git_head() -> str:
    done = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=REPO, capture_output=True, text=True, check=False)
    return done.stdout.strip() or "unknown"


#: What ``--base`` exports from the other revision: the app.  The runner, the checks and the test
#: files stay the ones of this tree, so both runs are judged by the same checks.
_APP_PATHS = ("main.py", "model", "view", "controller", "utils", "src")


def export_app(rev: str, to: Path) -> str:
    """Unpack ``rev``'s app code into ``to``; the short hash it resolved to."""
    done = subprocess.run(["git", "rev-parse", "--short", f"{rev}^{{commit}}"], cwd=REPO, capture_output=True, text=True, check=False)
    if done.returncode:
        raise SystemExit(f"--base {rev}: not a revision ({done.stderr.strip()})")
    packed = subprocess.run(["git", "archive", "--format=zip", rev, "--", *_APP_PATHS], cwd=REPO, capture_output=True, check=False)
    if packed.returncode:
        raise SystemExit(f"git archive {rev} failed: {packed.stderr.decode(errors='replace').strip()}")
    to.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(io.BytesIO(packed.stdout)) as archive:
        archive.extractall(to)
    return done.stdout.strip()


def load_extra(path: Path) -> dict[str, Area]:
    """The areas of a script for one change: a Python file with ``AREAS``, a list of ``Area``.  They run
    and are reported as the built-in ones are; the script itself stays outside the repository."""
    if not path.is_file() or path.suffix != ".py":
        raise SystemExit(f"--extra {path}: not a Python file")
    module = runpy.run_path(str(path), run_name="gui_acceptance_extra")
    extra: list[Area] = list(module.get("AREAS", ()))
    names = [area.name for area in extra]
    if not extra:
        raise SystemExit(f"--extra {path}: it defines no AREAS")
    clash = sorted({name for name in names if name in AREAS or names.count(name) > 1})
    if clash:
        raise SystemExit(f"--extra {path}: area name(s) already taken: {', '.join(clash)}")
    return dict(zip(names, extra, strict=True))


def run_area(area: Area, out_dir: Path, max_seconds: float, app_root: Path = REPO) -> tuple[AreaResult, bool]:
    """Run one area on a fresh app.  The result, and whether input was refused (the desktop is not
    usable, so later areas would only repeat the failure)."""
    area_dir = out_dir / area.name
    shots = area_dir / "shots"
    shots.mkdir(parents=True, exist_ok=True)
    recorder = Recorder(area.name)
    fixtures = Fixtures(area_dir)
    print(f"== {area.name}: {area.about}", flush=True)
    try:
        opens = [str(fixtures.doc(name)) for name in area.opens]
    except MissingFixture as exc:
        recorder.record("ran", "skip", str(exc))
        return recorder.finish(), False

    token = secrets.token_hex(16)
    ready = area_dir / "ready.json"
    ready.unlink(missing_ok=True)
    refused = False
    with open(area_dir / "host.log", "w", encoding="utf-8") as log:
        host = subprocess.Popen(
            [sys.executable, "-B", "-u", str(Path(__file__).with_name("host.py")), "--run-dir", str(area_dir),
             "--max-seconds", str(max_seconds), "--app-root", str(app_root), *opens],
            cwd=REPO, stdout=log, stderr=subprocess.STDOUT,
            env={**os.environ, **dict(area.env), "GUI_ACCEPTANCE_TOKEN": token, "PYTHONIOENCODING": "utf-8"},
        )
        app_pid = None
        try:
            end = time.monotonic() + 90
            while not ready.exists():
                if host.poll() is not None:
                    raise RuntimeError(f"the app exited with code {host.returncode} before its window was up (see host.log)")
                if time.monotonic() > end:
                    raise RuntimeError("the app window was not up after 90 s")
                time.sleep(0.2)
            started = json.loads(ready.read_text(encoding="utf-8"))
            app_pid = started["pid"]
            app = App(started["port"], token, shots)
            recorder.app = app
            app.ev("keep.__setitem__('clipboard', (lambda m: {f: bytes(m.data(f)) for f in m.formats()})(app.clipboard().mimeData()))")
            app.ev("(view.windowHandle().setScreen(app.primaryScreen()), view.showMaximized())")
            app.wait("view.isMaximized() and view.isActiveWindow()", 5)
            if opens:
                app.wait("bool(model.doc)", 30)
                time.sleep(1.5)
            app.front()
            recorder.drain_stalls()
            area.run(app, recorder, fixtures)
        except MissingFixture as exc:
            recorder.record("ran", "skip", str(exc))
        except InputRefused as exc:
            refused = True
            recorder.record("completed", "error", f"input refused: {exc}")
        except Exception:
            shot = ""
            if recorder.app is not None:
                try:
                    shot = recorder.app.shot("stopped")
                except Exception:
                    shot = ""
            recorder.record("completed", "error", "stopped at: " + traceback.format_exc()[-1500:].rstrip() + (f" | screenshot: {shot}" if shot else ""))
        finally:
            result = recorder.finish()
            _close(recorder, host, app_pid, area_dir)
    return result, refused


def _close(recorder: Recorder, host: subprocess.Popen[bytes], app_pid: int | None, area_dir: Path) -> None:
    """Close the app the way a user does, answer the unsaved-changes prompt with discard, and record
    how it ended.  An app that does not leave is ended by its process id (the one this run started)."""
    app = recorder.app
    asked_to_leave = False
    if app is not None and host.poll() is None:
        try:
            app.dismiss()
            app.ev(
                "(lambda m: ([m.setData(f, C.QByteArray(b)) for f, b in keep['clipboard'].items()],"
                " app.clipboard().setMimeData(m)))(C.QMimeData())"
            )
            app.focus_page_area()
            app.key("alt+f4", 1.0)
            asked_to_leave = True
            for _ in range(4):
                if host.poll() is not None or not app.dialog():
                    break
                app.dialog_button("放棄", 0.8)
        except Exception as exc:
            recorder.note(f"closing the window did not go cleanly: {str(exc)[-300:]}")
    forced = False
    try:
        host.wait(30 if asked_to_leave else 5)
    except subprocess.TimeoutExpired:
        forced = True
        if app_pid is not None:
            try:
                os.kill(app_pid, signal.SIGTERM)
            except OSError:
                pass
        host.kill()
        host.wait(10)
    fault = (area_dir / "fault.log").read_text(encoding="utf-8", errors="replace").strip() if (area_dir / "fault.log").exists() else ""
    log = (area_dir / "host.log").read_text(encoding="utf-8", errors="replace")
    problems = []
    if forced:
        problems.append("the app did not exit within 30 s of Alt+F4 and was ended")
    if host.returncode != 0:
        problems.append(f"exit code {host.returncode}")
    if fault:
        problems.append("fault.log: " + fault[:300])
    if "Traceback (most recent call last)" in log:
        problems.append("host.log has a traceback: " + log[log.index("Traceback (most recent call last)"):][:500])
    if not any(c.status == "skip" for c in recorder.result.checks):
        status = "pass" if not problems else "fail"
        recorder.record("clean_exit", status, "; ".join(problems))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    pick = parser.add_mutually_exclusive_group()
    pick.add_argument("--areas", help="comma-separated area names")
    pick.add_argument("--all", action="store_true", help="every area")
    pick.add_argument("--changed", nargs="?", const="HEAD", metavar="BASE", help="areas for the paths that differ from BASE (default HEAD)")
    pick.add_argument("--list", action="store_true", help="print the areas and the path rules, run nothing")
    pick.add_argument("--summary", nargs="+", type=Path, metavar="DIR", help="print the totals of these report directories, run nothing")
    parser.add_argument("--extra", type=Path, metavar="FILE", help="a script whose AREAS are added; without --areas, --all or --changed: run just those")
    parser.add_argument("--plan", action="store_true", help="with --changed: print the chosen areas and why, run nothing")
    parser.add_argument("--out", type=Path, help="report directory (default test_artifacts/gui_acceptance/<time>)")
    parser.add_argument("--max-seconds", type=float, default=420.0, help="per area: the app ends itself after this long")
    parser.add_argument("--base", metavar="REV", help="then run the same areas on REV's app code and write compare.md (doubles the time)")
    args = parser.parse_args(argv)
    if isinstance(sys.stdout, io.TextIOWrapper):  # piped output is cp950 here: a character it lacks must not stop an area
        sys.stdout.reconfigure(errors="replace")

    if args.summary:
        try:
            lines, verdict = summarize([json.loads((path / "report.json").read_text(encoding="utf-8")) for path in args.summary])
        except (OSError, ValueError) as exc:
            raise SystemExit(f"--summary: {exc}") from exc
        print("\n".join(lines))
        return 1 if verdict == "FAIL" else 0
    if not (args.list or args.all or args.areas or args.changed or args.extra):
        parser.error("give one of --areas, --all, --changed, --extra, --list, --summary")
    extra = load_extra(args.extra) if args.extra else {}
    available = {**AREAS, **extra}

    if args.list:
        for area in available.values():
            print(f"{area.name:12} {area.about}")
        print()
        for pattern, areas in RULES:
            print(f"{pattern:42} -> {'everything' if areas == EVERYTHING else ', '.join(areas)}")
        print(f"{'any other .py under ' + ' '.join(_PRODUCT):42} -> everything")
        return 0
    if sys.platform != "win32":
        raise SystemExit("gui_acceptance drives a Windows desktop; it cannot run here")

    why: dict[str, list[str]] = {}
    if args.all:
        names = list(available)
    elif args.areas:
        names = [name.strip() for name in args.areas.split(",") if name.strip()]
        unknown = [name for name in names if name not in available]
        if unknown:
            raise SystemExit(f"unknown area(s) {unknown}; known: {', '.join(available)}")
    elif not args.changed:
        names = list(extra)
    else:
        names, why = areas_for(changed_paths(args.changed))
        for name in names:
            shown = why[name][:4] + ([f"... {len(why[name]) - 4} more"] if len(why[name]) > 4 else [])
            print(f"{name:12} because of {', '.join(shown)}")
        if not names:
            print(f"no path that differs from {args.changed} reaches the app window: nothing to run")
            return 2
        if args.plan:
            return 0
        names += list(extra)

    out_dir = args.out or REPO / "test_artifacts" / "gui_acceptance" / datetime.now().strftime("%Y%m%d_%H%M%S")
    out_dir = out_dir.resolve()
    meta: dict[str, object] = {
        "started": datetime.now().isoformat(timespec="seconds"), "head": _git_head(), "areas_requested": names,
        "selection": f"--changed {args.changed}" if args.changed else ("--all" if args.all else "--areas" if args.areas else "--extra"),
        "report_dir": str(out_dir),
    }
    if args.extra:
        meta["extra"] = str(args.extra.resolve())
    chosen = [available[name] for name in names]
    summary = _run_all(chosen, out_dir, args.max_seconds, meta, REPO)
    print(f"\n{summary['verdict']}: {summary['counts']}\nreport: {out_dir / 'report.md'}", flush=True)
    failed = summary["verdict"] == "FAIL"
    if args.base:
        base_dir = out_dir / "base"
        base_head = export_app(args.base, base_dir / "tree")
        print(f"\n==== the same areas on {args.base} ({base_head}) ====", flush=True)
        base_meta = {**meta, "started": datetime.now().isoformat(timespec="seconds"), "head": base_head, "report_dir": str(base_dir)}
        base = _run_all(chosen, base_dir, args.max_seconds, base_meta, base_dir / "tree")
        lines, broke = compare(summary, base)
        (out_dir / "compare.md").write_text("\n".join(lines), encoding="utf-8")
        print(f"compare: {out_dir / 'compare.md'}" + (f"\n{len(broke)} check(s) hold on {base_head} and not now: {broke}" if broke else ""), flush=True)
        failed = failed or bool(broke)
    return 1 if failed else 0


def _run_all(chosen: list[Area], out_dir: Path, max_seconds: float, meta: dict[str, object], app_root: Path) -> dict[str, object]:
    results: list[AreaResult] = []
    for index, area in enumerate(chosen):
        result, refused = run_area(area,out_dir, max_seconds, app_root)
        results.append(result)
        write_report(out_dir, results, meta)
        if refused:
            for later in chosen[index + 1:]:
                skipped = Recorder(later.name)
                skipped.record("completed", "error", "not run: input was refused in an earlier area (locked screen, or another window kept the foreground)")
                results.append(skipped.result)
            break
    return write_report(out_dir, results, meta)


if __name__ == "__main__":
    raise SystemExit(main())
