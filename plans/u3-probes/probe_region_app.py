"""U3 probe: region first (PDF_EDITOR_REGION_FIRST) off against on, in the real App.

One child interpreter per run, arms alternating.  A sample = zoom the page from 100 % to ZOOM with the view on one of
five places of the page, render cache emptied first (MuPDF's own store stays warm in both arms).
``sharp_ms`` / ``full_ms``: zoom call -> first canvas paint with the zoomed page's visible part sharp / its full page.
``all_*``: the same for every page on screen (a neighbour can show a strip; HVAC p24 alone takes 2-4 s to render).
``--grab`` compares the viewport showing the region with the viewport showing the full page, bit by bit, instead.

Run: .venv/Scripts/python.exe plans/u3-probes/probe_region_app.py --file X.pdf --pages 25,26 --out DIR [--runs N]
"""
from __future__ import annotations

import argparse
import json
import os
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
KINDS = ("sharp", "full", "all_sharp", "all_full")
SPOTS = ((0.5, 0.5), (0.2, 0.25), (0.8, 0.3), (0.3, 0.75), (0.75, 0.8))


def child(args: argparse.Namespace) -> None:
    sys.path[:0] = [str(ROOT), str(ROOT / "scripts")]
    os.chdir(ROOT)
    import benchmark_ui_perf as bench
    from PySide6.QtCore import QPointF

    app = bench._Child(argparse.Namespace(file=args.file, repo_root=str(ROOT), profile=None, t0=time.time(),
                                          json_out=args.json_out, render_worker="process", startup_only=False))
    app.startup()
    app.view.resize(*args.window)
    app.open_document()
    controller, view = app.controller, app.view
    viewport = view.graphics_view.viewport()
    app._settle_background("open")
    state: dict = {}

    def painted() -> None:
        now = (time.perf_counter() - state["t0"]) * 1000 if "t0" in state else 0.0
        if "page" not in state:
            return
        first, last = view.visible_page_range(prefetch=0)
        pages, full = set(range(first, last + 1)), state["full_pages"]
        for kind, done in (("sharp", state["page"] in full | state["region_pages"]), ("full", state["page"] in full),
                           ("all_sharp", pages <= full | state["region_pages"]), ("all_full", pages <= full)):
            if done and kind not in state:
                state[kind] = now
                if args.grab and kind.startswith("all_"):
                    state[kind + "_grab"] = viewport.grab().toImage()

    show_region, apply_page = view.show_page_region, controller._apply_page_render_pixmap

    def region(page, *rest):
        show_region(page, *rest)
        if "page" in state:
            state["region_pages"].add(page)

    def full(sid, page, quality, *rest):
        apply_page(sid, page, quality, *rest)
        if "page" in state and quality == "high" and abs(view.scale - state["zoom"]) < 1e-6:
            state["full_pages"].add(page)

    view.show_page_region, controller._apply_page_render_pixmap = region, full
    view.graphics_view.painted.connect(painted)
    samples = []
    for page in (int(p) - 1 for p in args.pages.split(",")):
        for zoom in (float(z) for z in args.zooms.split(",")):
            for fx, fy in SPOTS:
                state.clear()
                controller.change_scale(page, 1.0)
                view.scroll_to_page(page)
                app._settle_background("reset")
                controller._render_cache.clear()
                controller._render_cache_total_bytes = 0
                state.update(page=page, zoom=zoom, region_pages=set(), full_pages=set(), t0=time.perf_counter())
                controller.change_scale(page, zoom)
                box = view.page_items[page].sceneBoundingRect()
                view.graphics_view.centerOn(QPointF(box.x() + fx * box.width(), box.y() + fy * box.height()))
                ok = app._wait(lambda: "all_full" in state)
                item = view.page_items[page].pixmap()
                visible = view.visible_page_range(prefetch=0)
                sample = {"page": page + 1, "zoom": zoom, "spot": [fx, fy], "ok": ok, "visible": list(visible),
                          **{kind + "_ms": state.get(kind) for kind in KINDS},
                          "region": page in state["region_pages"], "pixmap": [item.width(), item.height()],
                          "dpr": item.devicePixelRatio()}
                if args.grab and "all_full_grab" in state:
                    a, b = state["all_sharp_grab"], state["all_full_grab"]
                    sample["grab_equal"] = a.size() == b.size() and a == b
                    sample["grab_size"] = [a.width(), a.height()]
                    if not sample["grab_equal"]:
                        spots = [(x, y) for y in range(a.height()) for x in range(a.width()) if a.pixel(x, y) != b.pixel(x, y)]
                        xs, ys = [x for x, _ in spots], [y for _, y in spots]
                        sample["grab_diff"] = {"pixels": len(spots), "box": [min(xs), min(ys), max(xs), max(ys)],
                                               "first": [hex(a.pixel(*spots[0])), hex(b.pixel(*spots[0]))],
                                               "page_tops": [view.page_items[p].sceneBoundingRect().y() - view.graphics_view.mapToScene(0, 0).y()
                                                             for p in range(visible[0], visible[1] + 1)]}
                        a.save(str(Path(args.json_out).with_suffix(f".{len(samples)}a.png")))
                        b.save(str(Path(args.json_out).with_suffix(f".{len(samples)}b.png")))
                samples.append(sample)
                app._settle_background("sample")
    peaks = controller._render_client.metrics.get("child_peak_mb")
    Path(args.json_out).write_text(json.dumps({
        "viewport": [viewport.width(), viewport.height()], "samples": samples, "child_peak_mb": peaks,
        "gui_peak_mb": bench.peak_rss_mb()}, indent=1), encoding="utf-8")
    app._startup["render_client"].shutdown()
    sys.stdout.flush()
    os._exit(0)


def _p95(values: list[float]) -> float:
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, round(0.95 * (len(ordered) - 1)))]


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--file", required=True)
    parser.add_argument("--pages", default="25,26")
    parser.add_argument("--zooms", default="1.5,2.25")
    parser.add_argument("--out", required=True)
    parser.add_argument("--runs", type=int, default=2)
    parser.add_argument("--dpr", default="1.5")
    parser.add_argument("--window", type=int, nargs=2, default=[1500, 1000])
    parser.add_argument("--grab", action="store_true")
    parser.add_argument("--arm")
    parser.add_argument("--json-out")
    args = parser.parse_args()
    if args.arm:
        child(args)
        return 0
    from cpu_load import cpu_percent

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    pooled: dict[tuple, list[dict]] = {}
    failed = 0
    for run in range(args.runs):
        for arm in (["on"] if args.grab else ["off", "on"] if run % 2 == 0 else ["on", "off"]):
            target = out / f"region-{arm}-{args.dpr}-{run}.json"
            env = dict(os.environ, QT_QPA_PLATFORM="offscreen", QT_SCALE_FACTOR=args.dpr,
                       PDF_EDITOR_REGION_FIRST="1" if arm == "on" else "0")
            env.pop("PDF_EDITOR_RENDER_WORKER", None)
            load = cpu_percent()
            with tempfile.TemporaryFile() as err:
                code = subprocess.run([sys.executable, __file__, "--arm", arm, "--json-out", str(target), "--file", args.file,
                                       "--pages", args.pages, "--zooms", args.zooms, "--out", args.out,
                                       "--window", *map(str, args.window), *(["--grab"] if args.grab else [])],
                                      env=env, stdout=subprocess.DEVNULL, stderr=err, timeout=600).returncode
                if code:
                    err.seek(0)
                    print(arm, "FAILED", code, err.read()[-1500:].decode("utf-8", "replace"))
                    failed += 1
                    continue
            data = json.loads(target.read_text(encoding="utf-8"))
            print(f"run {run} {arm}: cpu before {load} %, viewport {data['viewport']} dpr {args.dpr}, "
                  f"child peak {data['child_peak_mb']} MB, gui peak {data['gui_peak_mb']} MB", flush=True)
            for sample in data["samples"]:
                pooled.setdefault((sample["page"], sample["zoom"], arm), []).append(sample)
    for (page, zoom, arm), group in sorted(pooled.items()):
        line = f"p{page} zoom {zoom} {arm:3} n={len(group)} regions={sum(s['region'] for s in group)} "
        if args.grab:
            equal = [s.get("grab_equal") for s in group]
            failed += equal.count(True) != len(group)
            print(line + f"grab equal {equal.count(True)}/{len(group)}")
            continue
        for key in (kind + "_ms" for kind in KINDS):
            values = [s[key] for s in group if s[key] is not None]
            line += f" {key} median {statistics.median(values):4.0f} p95 {_p95(values):4.0f}"
        print(line)
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
