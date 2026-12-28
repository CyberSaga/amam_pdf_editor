"""U3 probe: the first search of a document in the real App, from the search signal to the full result list.

One child interpreter per run; ``U3_ROOT`` = another source tree is the "before" arm.
Run: .venv/Scripts/python.exe plans/u3-probes/probe_search_app.py FILE QUERY OUT.json
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(os.environ.get("U3_ROOT") or Path(__file__).resolve().parents[2])


def child(file: str, query: str, out: str) -> None:
    sys.path[:0] = [str(ROOT), str(ROOT / "scripts")]
    os.chdir(ROOT)
    import benchmark_ui_perf as bench

    app = bench._Child(argparse.Namespace(file=file, repo_root=str(ROOT), profile=None, t0=time.time(), json_out=out,
                                          render_worker="process", startup_only=False))
    app.startup()
    app.open_document()
    app._settle_background("open")
    search = app.controller._search_coordinator
    heartbeat = bench.HeartbeatProbe()
    heartbeat.start()
    t0 = time.perf_counter()
    app.view.sig_search.emit(query)
    first = app._wait(lambda: bool(search._search_accumulated_hits)) and (time.perf_counter() - t0) * 1000
    done = app._wait(lambda: search._search_finished, 120)
    total = (time.perf_counter() - t0) * 1000
    heartbeat.stop()
    hits = search._search_accumulated_hits
    digest = hashlib.sha256(repr([(page, text, tuple(rect.rect if hasattr(rect, "ul") else rect)) for page, text, rect in hits])
                            .encode()).hexdigest()[:16]
    import model.pdf_model as used
    Path(out).write_text(json.dumps({"done": done, "total_ms": round(total), "first_hit_ms": round(first), "hits": len(hits),
                                     "digest": digest, "gui": heartbeat.metrics(), "source": used.__file__}), encoding="utf-8")
    app._startup["render_client"].shutdown()
    sys.stdout.flush()
    os._exit(0)


if __name__ == "__main__":
    if len(sys.argv) == 5 and sys.argv[4] == "child":
        child(*sys.argv[1:4])
    from cpu_load import cpu_percent

    load = cpu_percent()
    names = [str(Path(sys.argv[1]).resolve()), sys.argv[2], str(Path(sys.argv[3]).resolve())]
    code = subprocess.run([sys.executable, __file__, *names, "child"], env=dict(os.environ, QT_QPA_PLATFORM="offscreen"),
                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=300).returncode
    print("exit", code, "cpu before", load, Path(names[2]).read_text(encoding="utf-8") if not code else "")
