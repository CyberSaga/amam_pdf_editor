"""The app under test: the real ``main.run`` window plus a local command channel for the driver.

Differences from a normal launch, all on purpose:

* settings go to an ini file in the run directory, so the user's own preferences are not touched;
* ``main.run(start_event_loop=False)`` skips the single-instance hand-off, so an app the user already
  has open is left alone;
* a loopback socket evaluates expressions on the GUI thread (widget geometry, document state).  Each
  request must carry the run's token;
* a 20 ms timer records every gap over ``STALL_MS`` between two turns of the event loop;
* the process ends itself after ``--max-seconds``, whatever state it is in.
"""
from __future__ import annotations

import argparse
import faulthandler
import hmac
import json
import os
import signal
import socketserver
import sys
import threading
import time
import traceback
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[2]
STALL_MS = 150
REPLY_SECONDS = 60


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--run-dir", required=True, type=Path)
    parser.add_argument("--max-seconds", type=float, default=600.0)
    parser.add_argument("--app-root", type=Path, default=REPO, help="the tree whose app code runs (another revision for a base run)")
    parser.add_argument("files", nargs="*")
    args = parser.parse_args(argv)
    token = os.environ.get("GUI_ACCEPTANCE_TOKEN", "")
    if not token:
        parser.error("GUI_ACCEPTANCE_TOKEN is not set")
    run_dir: Path = args.run_dir
    run_dir.mkdir(parents=True, exist_ok=True)

    sys.path.insert(0, str(args.app_root))
    os.chdir(args.app_root)
    sys.dont_write_bytecode = True
    fault_log = open(run_dir / "fault.log", "w", encoding="utf-8")  # noqa: SIM115 - lives as long as the process
    faulthandler.enable(fault_log)
    _arm_deadline(args.max_seconds)

    from PySide6.QtCore import QObject, QSettings, Qt, QTimer, Signal
    from PySide6.QtWidgets import QApplication

    import utils.preferences as preferences

    preferences._make_default_store = lambda: QSettings(str(run_dir / "prefs.ini"), QSettings.Format.IniFormat)
    preferences._make_legacy_store = lambda: QSettings(str(run_dir / "legacy.ini"), QSettings.Format.IniFormat)

    import main as app_main

    stalls: list[list[float]] = []
    last_beat = [time.perf_counter()]

    def beat() -> None:
        now = time.perf_counter()
        gap_ms = (now - last_beat[0]) * 1000
        last_beat[0] = now
        if gap_ms > STALL_MS:
            stalls.append([round(time.time(), 2), round(gap_ms)])

    class Bridge(QObject):
        job = Signal(object)

        def __init__(self) -> None:
            super().__init__()
            self.namespace: dict[str, Any] = {}
            self.job.connect(self.run_job, Qt.ConnectionType.QueuedConnection)

        def run_job(self, job: tuple[str, threading.Event, dict[str, Any]]) -> None:
            code, done, out = job
            # ``main.run`` fills these in when the first document opens: read them per request.
            self.namespace.update(ctl=ctx["controller"], model=ctx["model"])
            try:
                try:
                    out["r"] = eval(code, self.namespace)
                except SyntaxError:
                    self.namespace["r"] = None
                    exec(code, self.namespace)
                    out["r"] = self.namespace["r"]
            except Exception:
                out["e"] = traceback.format_exc()
            done.set()

    class Handler(socketserver.StreamRequestHandler):
        def handle(self) -> None:
            reply: dict[str, Any] = {}
            try:
                request = json.loads(self.rfile.readline())
                if not hmac.compare_digest(str(request.get("token", "")), token):
                    reply = {"e": "bad token"}
                else:
                    done = threading.Event()
                    bridge.job.emit((request["code"], done, reply))
                    if not done.wait(REPLY_SECONDS):
                        reply = {"e": f"GUI thread did not answer in {REPLY_SECONDS} s"}
            except RuntimeError:  # the bridge is gone: the app is closing
                reply = {"e": "app is closing"}
            except (ValueError, KeyError, AttributeError) as exc:
                reply = {"e": f"bad request: {exc}"}
            self.wfile.write((json.dumps(reply, default=repr) + "\n").encode("utf-8"))

    app = QApplication([sys.argv[0]])
    bridge = Bridge()
    ctx = app_main.run(list(args.files), start_event_loop=False)
    if not isinstance(ctx, dict):
        return int(ctx)

    import PySide6.QtCore as qt_core
    import PySide6.QtGui as qt_gui
    import PySide6.QtWidgets as qt_widgets

    bridge.namespace.update(
        W=qt_widgets, C=qt_core, G=qt_gui, app=app, view=ctx["view"], ctl=ctx["controller"], model=ctx["model"],
        ctx=ctx, stalls=stalls, keep={}, os=os,
    )
    timer = QTimer()
    timer.timeout.connect(beat)
    last_beat[0] = time.perf_counter()  # the loop starts here: building the window is start-up, not a stall
    timer.start(20)

    server = socketserver.ThreadingTCPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    ready = {"port": server.server_address[1], "pid": os.getpid()}
    (run_dir / "ready.json.tmp").write_text(json.dumps(ready), encoding="utf-8")
    os.replace(run_dir / "ready.json.tmp", run_dir / "ready.json")

    code = app_main.run_event_loop(ctx)
    print("EXIT", code, flush=True)
    return int(code)


def _arm_deadline(seconds: float) -> None:
    """End this process after ``seconds``.  ``os.kill`` on Windows is TerminateProcess, which does not
    wait on the interpreter or on Qt, so it also ends a window whose GUI thread is stuck."""

    def expire() -> None:
        time.sleep(seconds)
        print(f"DEADLINE {seconds:.0f} s passed: ending the app", flush=True)
        os.kill(os.getpid(), signal.SIGTERM)

    threading.Thread(target=expire, daemon=True).start()


if __name__ == "__main__":
    raise SystemExit(main())
