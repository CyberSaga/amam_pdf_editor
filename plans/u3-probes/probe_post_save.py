"""U3 probe: what runs after a save in the real App, and for how long.

One child interpreter per arm.  The PDF is copied to a scratch directory first, so
neither the corpus file nor its hard links are ever opened for writing.  The settings
store is in memory.  The App runs with its default render mode (process pool).

``done_ms`` here = the save call starts -> no thumbnail job, no page job, no pending
visible batch for 250 ms (the hold itself is subtracted).

Arms (each on a fresh App):
  save_idle     open, let everything finish, Save As
  save_idle2    the same, then a second Save As
  rotate        open, settle, rotate page 1 by 90 degrees, no save (control)
  rotate_save   open, settle, rotate page 1, settle, Save As
  rotate_save_now  open, settle, rotate page 1, Save As at once
  delete_save   open, settle, delete page 2, settle, Save As
  edit_save     open, settle, change one text span (--edit PAGE:PREFIX) through the controller, settle, Save As

Run: .venv/Scripts/python.exe plans/u3-probes/probe_post_save.py --file X.pdf --out DIR [--arms a,b] [--runs N]
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(os.environ.get("U3_ROOT") or Path(__file__).resolve().parents[2])  # another tree = the "before" arm
ARMS = ("save_idle", "save_idle2", "rotate", "rotate_save", "rotate_save_now", "delete_save", "edit_save")


def _load() -> float:
    from cpu_load import cpu_percent

    return cpu_percent()


def child(args: argparse.Namespace) -> None:
    sys.path[:0] = [str(ROOT), str(ROOT / "scripts")]
    os.chdir(ROOT)
    import benchmark_ui_perf as bench

    ns = argparse.Namespace(file=args.file, repo_root=str(ROOT), profile=None, t0=time.time(),
                            json_out=args.json_out, render_worker="process", startup_only=False)
    app = bench._Child(ns)
    app.startup()
    app.open_document()
    controller, model = app.controller, app.model
    log: list[tuple[float, str, object]] = []
    t_ref = [time.perf_counter()]

    def mark(kind: str, value: object = None) -> None:
        log.append((round((time.perf_counter() - t_ref[0]) * 1000, 1), kind, value))

    backend = controller._thumbnail_coordinator._backend
    original_submit = backend.submit

    def submit(job):
        mark("submit", [job.lane if hasattr(job, "lane") else "?", job.page_index if hasattr(job, "page_index") else None])
        return original_submit(job)

    backend.submit = submit

    def timed(owner, name: str, kind: str) -> None:
        original = getattr(owner, name)

        def wrapper(*a, **kw):
            t0 = time.perf_counter()
            try:
                return original(*a, **kw)
            finally:
                mark(kind, round((time.perf_counter() - t0) * 1000, 1))

        setattr(owner, name, wrapper)

    timed(model, "save_as", "model.save_as")
    timed(controller._thumbnail_coordinator, "wait_for_done", "wait_for_done")
    timed(controller, "_save_active_document_to", "save_handler_total")
    timed(controller, "capture_worker_snapshot", "snapshot_capture")
    consume = controller._thumbnail_coordinator._batch_consumer

    def consumed(start, images):
        mark("thumb_painted", start)
        return consume(start, images)

    controller._thumbnail_coordinator._batch_consumer = consumed
    app._heartbeat = bench.HeartbeatProbe()
    steps: list[dict] = []

    def step(name: str, action, settle: bool = True) -> None:
        log.clear()
        t_ref[0] = time.perf_counter()
        app._heartbeat.start()
        action()
        returned = (time.perf_counter() - t_ref[0]) * 1000
        if settle:
            app._settle_background(name)
        done = (time.perf_counter() - t_ref[0]) * 1000 - (bench.SETTLE_HOLD_S * 1000 if settle else 0)
        app._heartbeat.stop()
        pages = [v for _t, k, v in log if k == "submit"]
        steps.append({
            "step": name, "action_ms": round(returned, 1), "done_ms": round(done, 1),
            "thumb_submits": sum(1 for lane, _p in pages if lane == "thumb"),
            "page_submits": sum(1 for lane, _p in pages if lane != "thumb"),
            "thumb_pages_painted": [v for _t, k, v in log if k == "thumb_painted"],
            "last_paint_ms": max((t for t, k, _v in log if k == "thumb_painted"), default=None),
            "gui": app._heartbeat.metrics(),
            "phases": [(t, k, v) for t, k, v in log if k not in {"submit", "thumb_painted"}],
        })

    out = Path(args.file).with_name("saved_copy.pdf")
    out2 = Path(args.file).with_name("saved_copy_2.pdf")
    app._settle_background("open")
    arm = args.arm
    if arm in {"rotate", "rotate_save", "rotate_save_now"}:
        step("rotate", lambda: controller.rotate_pages([1], 90), settle=arm != "rotate_save_now")
    elif arm == "delete_save":
        step("delete", lambda: controller.delete_pages([2]))
    elif arm == "edit_save":
        import controller.pdf_controller as controller_module

        notices: list[str] = []  # a modal would wait for ever off screen
        controller_module.show_error = lambda *a, **k: notices.append(str(a[1:]))
        number, prefix = args.edit.split(":", 1)
        page = int(number)
        model.ensure_page_index_built(page)
        span = next(s for b in model.doc[page - 1].get_text("dict")["blocks"] for ln in b.get("lines", ()) for s in ln["spans"]
                    if s["text"].startswith(prefix))
        before = model.doc[page - 1].get_text()
        revision = controller._render_revision(model.get_active_session_id())
        step("edit", lambda: controller.edit_text(page, __import__("fitz").Rect(span["bbox"]), span["text"].rstrip() + "1", span["font"],
                                                  span["size"], (0.0, 0.0, 0.0), span["text"]))
        assert model.doc[page - 1].get_text() != before, f"the edit was refused {notices}"
        steps[-1]["phases"].append((0, "render revisions", controller._render_revision(model.get_active_session_id()) - revision))
        steps[-1]["phases"].append((0, "notices", notices))
    if arm != "rotate":
        step("save_as", lambda: controller.save_as(str(out)))
        assert out.exists(), "save wrote nothing"
    if arm == "save_idle2":
        step("save_as_2", lambda: controller.save_as(str(out2)))
    result = {"arm": arm, "file": Path(args.file).name, "pages": len(model.doc),
              "open_ms": app.result["samples"], "steps": steps,
              "metrics": {k: v for k, v in backend.metrics.items()
                          if isinstance(v, (int, float, str, dict))}}
    Path(args.json_out).write_text(json.dumps(result, indent=1, default=str), encoding="utf-8")
    app._startup["render_client"].shutdown()
    sys.stdout.flush()
    os._exit(0)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--file", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--arms", default=",".join(ARMS))
    parser.add_argument("--runs", type=int, default=1)
    parser.add_argument("--label", default="base")
    parser.add_argument("--platform", default="offscreen")
    parser.add_argument("--edit", default="7:Telecommunications Infrastruct", help="a span of test-large-file.pdf")
    parser.add_argument("--arm")
    parser.add_argument("--json-out")
    args = parser.parse_args()
    if args.arm:
        child(args)
        return 0
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    for run in range(args.runs):
        for arm in args.arms.split(","):
            with tempfile.TemporaryDirectory(prefix="u3_", ignore_cleanup_errors=True) as tmp:
                copy = Path(tmp) / Path(args.file).name
                shutil.copyfile(args.file, copy)
                target = out / f"{args.label}-{Path(args.file).stem}-{arm}-{run}.json"
                env = dict(os.environ, QT_QPA_PLATFORM=args.platform)
                env.pop("PDF_EDITOR_RENDER_WORKER", None)
                load = _load()
                proc = subprocess.run(
                    [sys.executable, __file__, "--file", str(copy), "--out", str(out), "--arm", arm, "--edit", args.edit,
                     "--json-out", str(target)], env=env, capture_output=True, text=True,
                    encoding="utf-8", errors="replace", timeout=900)
                if proc.returncode or not target.exists():
                    print(arm, "FAILED", proc.returncode, proc.stderr[-1500:], flush=True)
                    continue
                data = json.loads(target.read_text(encoding="utf-8"))
                data["cpu_percent_before"] = load
                target.write_text(json.dumps(data, indent=1), encoding="utf-8")
                for s in data["steps"]:
                    print(f"{data['file'][:18]:18} {arm:16} {s['step']:10} action={s['action_ms']:8.1f} "
                          f"done={s['done_ms']:8.1f} thumbs={s['thumb_submits']:3}/{data['pages']} "
                          f"pagejobs={s['page_submits']:2} gap_max={s['gui']['gap_max_ms']:.0f} cpu={load}", flush=True)
                    for t, k, v in s["phases"]:
                        print(f"      {t:9.1f} {k} {v}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
