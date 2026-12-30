from __future__ import annotations

import argparse
import functools
import logging
import os
import sys
from typing import Any

# Frozen builds re-run the app exe as their own children (src.render_worker.launch). Dispatch
# before any Qt or app import: a child must never construct a GUI or enter single-instance handoff.
# A windowed frozen child that raises would open PyInstaller's modal error dialog and hang the
# parent's wait, so any escaping exception becomes a stderr traceback plus a plain exit code.
_CHILD_FAILURE_EXIT = 70


def _run_child(entry) -> None:
    try:
        code = entry()
    except SystemExit:
        raise
    except BaseException:
        if sys.stderr is not None:
            import traceback

            traceback.print_exc(file=sys.stderr)
        raise SystemExit(_CHILD_FAILURE_EXIT) from None
    raise SystemExit(code)


def _render_worker_entry() -> int:
    from src.render_worker.worker_main import main

    return main()


def _print_helper_entry() -> int:
    from src.printing.helper_main import main

    return main(sys.argv[2:])


def _recent_probe_entry() -> int:
    from utils.recent_file_worker import main

    main()
    return 0


def _object_probe_entry() -> int:
    from src.object_probe.helper_main import main

    return main()


if __name__ == "__main__" and sys.argv[1:2] == ["--render-worker"]:
    _run_child(_render_worker_entry)
if __name__ == "__main__" and sys.argv[1:2] == ["--print-helper"]:
    _run_child(_print_helper_entry)
if __name__ == "__main__" and sys.argv[1:2] == ["--recent-probe"]:
    _run_child(_recent_probe_entry)
if __name__ == "__main__" and sys.argv[1:2] == ["--object-probe"]:
    _run_child(_object_probe_entry)

from utils import timeline  # noqa: E402

# PDF_EDITOR_TIMELINE=<file>: opt-in first-sharp-paint timeline (children above never reach this).
# A spawned multiprocessing worker (ProcessPoolExecutor) re-imports this file as __mp_main__: it must not write.
if __name__ != "__mp_main__":
    timeline.start()

from utils.app_identity import APP_USER_MODEL_ID, ARGPARSE_PROG  # noqa: E402


def _configure_logging() -> logging.Logger:
    # Default to WARNING for shipped builds so absolute file paths and full
    # tracebacks are not emitted to the console; opt into DEBUG via the
    # PDF_EDITOR_DEBUG environment variable (any non-empty value).
    level = logging.DEBUG if os.environ.get("PDF_EDITOR_DEBUG") else logging.WARNING
    logging.basicConfig(level=level, format="%(asctime)s - %(levelname)s - %(message)s")
    return logging.getLogger(__name__)


def parse_cli(argv: list[str] | None = None) -> argparse.Namespace:
    cli_args = list(sys.argv[1:] if argv is None else argv)
    parser = argparse.ArgumentParser(prog=ARGPARSE_PROG)
    parser.add_argument("files", nargs="*", help="PDF files to open")
    parser.add_argument("--merge", dest="merge_output", metavar="OUTPUT", help="Merge inputs into OUTPUT and exit")
    args = parser.parse_args(cli_args)
    if args.merge_output and not args.files:
        parser.error("--merge requires at least one input file")
    return args


def run_merge_and_exit(args: argparse.Namespace) -> int:
    from model.headless_merge import headless_merge

    headless_merge(args.files, args.merge_output)
    return 0


def _set_windows_app_user_model_id() -> None:
    """Give Windows an explicit AppUserModelID so the taskbar uses the app's own
    window icon and grouping instead of inheriting the host python(w).exe
    identity. No-op off Windows. Must run before the first window is shown.
    """
    if sys.platform != "win32":
        return
    try:
        import ctypes

        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_USER_MODEL_ID)
    except (OSError, AttributeError):  # pragma: no cover - Windows-only shell call
        pass


_REJECTED_CLI_FILES_SHOWN = 10
#: Retry interval of the one window-registry drain while a draft defers a transition (D30).
REGISTRY_RETRY_MS = 100
#: Consecutive RAISED drain attempts before the drain stops re-arming and logs an error (a draft that
#: merely defers a transition is not a failure and is retried for as long as it lasts).
REGISTRY_MAX_FAILURES = 50


def _rejected_cli_files_message(rejected: list[str]) -> str:
    """Traditional Chinese text naming the command-line files that cannot be opened."""
    shown = rejected[:_REJECTED_CLI_FILES_SHOWN]
    lines = ["以下檔案無法開啟（檔案不存在、無法存取，或副檔名不是 .pdf）：", ""]
    lines.extend(f"• {name}" for name in shown)
    hidden = len(rejected) - len(shown)
    if hidden > 0:
        lines.append(f"…以及另外 {hidden} 個檔案")
    return "\n".join(lines)


def _show_rejected_cli_files_dialog(rejected: list[str]) -> None:
    from PySide6.QtWidgets import QApplication, QMessageBox

    from view.message_boxes import plain_text

    app = QApplication.instance()
    if app is None:
        # A hand-off runs before any application exists; the box needs one, with the identity and
        # icon the (window-first) launch used to give it.
        from view.icons import load_app_icon

        _set_windows_app_user_model_id()
        app = QApplication([sys.argv[0]])
        app.setWindowIcon(load_app_icon())
    QMessageBox.warning(None, "無法開啟檔案", plain_text(_rejected_cli_files_message(rejected)))


def _hand_off_to_running_instance(cli_args: list[str]) -> int:
    """Second launch: forward the files to the running instance (exit code).

    The receiver rejects a whole message if any token fails its filter, which
    used to drop the valid files with no message (F11-3). The same per-token
    predicate runs here first: the valid tokens go as ONE message so they open,
    and the rejected ones are named in a dialog (shown after the hand-off so the
    valid files are not held up by a modal box). Nothing is forwarded only when
    every token was rejected; a bare launch forwards the empty message, which
    raises the running window. The receiver's own filter is unchanged."""
    from utils.single_instance import partition_forwardable_argv, send_to_running_instance

    valid, rejected = partition_forwardable_argv(cli_args)
    forwarded = send_to_running_instance(valid) if valid or not rejected else False
    if rejected:
        _show_rejected_cli_files_dialog(rejected)
    return 0 if forwarded else 1


class _ForwardedPaths:
    """Hand-offs that arrive before the window exists.

    The single-instance server is up before the view is built, so a message can land while the
    view is still being constructed. It is held and replayed, in order, on the first event-loop
    turn after ``bind`` (as a socket backlog would be); delivery is direct afterwards."""

    def __init__(self) -> None:
        self._handler: Any = None
        self._held: list[list[str]] = []
        self._live = False

    def deliver(self, paths: list[str]) -> None:
        if self._live:
            self._handler(paths)
        else:
            self._held.append(list(paths))

    def bind(self, handler: Any) -> None:
        from PySide6.QtCore import QTimer

        self._handler = handler
        QTimer.singleShot(0, self._replay)

    def _replay(self) -> None:
        # One failing message must cost only itself (as a throwing callback always did), and the
        # buffer must go live regardless, or every later hand-off would be acked and dropped.
        try:
            while self._held:
                paths = self._held.pop(0)
                try:
                    self._handler(paths)
                except Exception:
                    logging.getLogger(__name__).exception("held hand-off could not be delivered")
        finally:
            self._live = True


def run(argv: list[str] | None = None, start_event_loop: bool = True) -> int | dict[str, Any]:
    args = parse_cli(argv)
    cli_args = list(args.files)

    _configure_logging()

    if args.merge_output:
        return run_merge_and_exit(args)

    if start_event_loop:
        # A second launch never builds a window: with a live primary it hands off before any Qt
        # application, QtWidgets import or view construction (the probe needs only QtNetwork).
        from utils.single_instance import running_instance_alive

        if running_instance_alive():
            return _hand_off_to_running_instance(cli_args)

    _set_windows_app_user_model_id()

    from PySide6.QtWidgets import QApplication

    from controller.worker_registry import get_registry as _open_registry

    app = QApplication.instance()
    if app is None:
        app = QApplication([sys.argv[0], *cli_args])

    forwarded = _ForwardedPaths()
    server = None
    if start_event_loop:
        # Become the server (or lose the race and hand off) before the heavy view imports and the
        # window build; hand-offs that arrive meanwhile are held by ``forwarded``.
        from utils.single_instance import try_become_server

        server = try_become_server(forwarded.deliver)
        if server is None:
            return _hand_off_to_running_instance(cli_args)

    # A run that takes ownership starts with thread admission open: a previous run's shutdown in this
    # process (tests, an embedded host) closed it.  Opened only HERE, after the hand-off branches: a
    # launch that loses the server race owns nothing and must not reopen a previous run's closed gate.
    # Ext-B is only reopened if its module was ever loaded.
    _open_registry().open_admission()
    _ext_b = sys.modules.get("view.ext_b_subset_worker")
    if _ext_b is not None:
        _ext_b.allow_new_ext_b_threads()

    from view.icons import load_app_icon
    from view.pdf_view import PDFView

    # App-wide default icon so dialogs/secondary windows inherit it too.
    app.setWindowIcon(load_app_icon())

    view = PDFView(defer_heavy_panels=not cli_args)
    # Apply the saved theme once here, at the composition root, so the view
    # constructor stays free of global side effects and the switcher is live
    # even on the empty shell (before any controller exists).
    view.apply_initial_theme()
    timeline.mark("view_built")
    startup_ctx: dict[str, Any] = {
        "app": app,
        "model": None,
        "view": view,
        "controller": None,
        "single_instance_server": server,
        "secondary_windows": [],
    }

    # ---- window registry transitions (B7 drafts 4b, D30) -------------------------------------------
    # Close/release, emptied-secondary auto-close and promotion move registry membership
    # (startup_ctx view/model/controller/secondary_windows).  While a participating window holds a
    # draft (``_transaction_holds_document``) the transition is deferred WHOLE: nothing is popped,
    # retired or closed.  Deferred transitions form ONE serial sequence driven by one timer token
    # (a newer schedule supersedes an older timer), re-checked at the moment it runs, in a fixed
    # order: releases, then emptied-secondary closes, then promotion (so a window closed during its
    # draft is never promoted).  Once teardown began every pending transition is dropped.
    registry: dict[str, Any] = {
        "releases": [],  # pending releases: ("secondary", context) | ("window", (controller, model))
        "emptied": [],  # source views whose emptied-secondary auto-close waits
        "promotion": False,  # a close of the primary asked for a promotion
        "forwarded": [],  # single-instance hand-offs held while a promotion waits, delivered after it
        "token": None,  # the one live drain timer; an older timer finds a different token and returns
        "due": 0.0,
        "torn_down": False,  # set by the run's first shutdown request
        "failures": 0,  # consecutive drain runs that raised outside a release; capped at REGISTRY_MAX_FAILURES
        "release_failures": {},  # id(release key) -> [key, raised attempts]; one failing release never blocks others
    }

    def _holds_draft(controller: Any) -> bool:
        return controller is not None and controller._transaction_holds_document() is True

    def _controller_of(target_view: Any) -> Any:
        if target_view is startup_ctx["view"]:
            return startup_ctx["controller"]
        for ctx in startup_ctx["secondary_windows"]:
            if ctx["view"] is target_view:
                return ctx["controller"]
        return getattr(target_view, "controller", None)

    def _registry_closing() -> bool:
        from PySide6.QtCore import QCoreApplication

        if registry["torn_down"] or QCoreApplication.closingDown():
            return True
        return getattr(app, "_pdf_shutdown_generation", None) is not registry.get("generation")

    def _drop_pending_transitions() -> None:
        registry["releases"].clear()
        registry["emptied"].clear()
        registry["promotion"] = False
        registry["forwarded"].clear()
        registry["token"] = None

    def _has_pending_transitions() -> bool:
        return bool(registry["releases"] or registry["emptied"] or registry["promotion"])

    def _schedule_registry_drain(delay_ms: int, *, fresh: bool = True) -> None:
        """Arm the ONE drain timer (never a second independent one): a schedule due no earlier than
        the armed timer is a no-op; an earlier one takes over the token, and the older timer finds
        the token changed and does nothing."""
        import time as _time

        from PySide6.QtCore import QTimer

        if _registry_closing():
            _drop_pending_transitions()
            return
        if fresh:  # a new registry request (not the drain's own retry) gets a full failure budget again
            registry["failures"] = 0
        due = _time.monotonic() + delay_ms / 1000
        if registry["token"] is not None and registry["due"] <= due:
            return
        token = object()
        registry["token"], registry["due"] = token, due
        QTimer.singleShot(delay_ms, functools.partial(_drain_registry, token))

    def _drain_registry(token: object) -> None:
        if token is not registry["token"]:
            return  # superseded by a newer schedule of the same sequence
        registry["token"] = None
        if _registry_closing():
            _drop_pending_transitions()  # teardown: a pending retry is a no-op
            return
        try:
            _run_registry_transitions()
        except Exception:
            # A failing emptied-close/promotion/forwarded step must not re-arm forever in silence: retry a
            # bounded number of times, logging every failure (a failing RELEASE is isolated per entry in
            # _run_registry_transitions).  At the cap the work stays queued and the drain stops until the
            # next registry request schedules it (D31).
            registry["failures"] += 1
            log = logging.getLogger(__name__)
            if registry["failures"] >= REGISTRY_MAX_FAILURES:
                log.exception(
                    "window registry transition failed %d times in a row; giving up retrying until the next "
                    "registry request",
                    registry["failures"],
                )
                return
            log.exception(
                "window registry transition failed (attempt %d of %d); retrying",
                registry["failures"],
                REGISTRY_MAX_FAILURES,
            )
        else:
            registry["failures"] = 0
        if _has_pending_transitions():
            _schedule_registry_drain(REGISTRY_RETRY_MS, fresh=False)

    def _release_key(entry: tuple[str, Any]) -> Any:
        kind, payload = entry
        return payload["controller"] if kind == "secondary" else payload[0]

    def _release_pending(entry: tuple[str, Any]) -> bool:
        key = _release_key(entry)
        return any(_release_key(pending) is key for pending in registry["releases"])

    def _remove_secondary(context: dict[str, Any]) -> None:
        secondaries = startup_ctx["secondary_windows"]
        for index, ctx in enumerate(secondaries):
            if ctx is context:
                del secondaries[index]
                return

    def _try_release(entry: tuple[str, Any]) -> bool:
        """Complete one pending release now; ``False`` (nothing changed) while it holds a draft."""
        kind, payload = entry
        if kind == "secondary":
            controller, model = payload["controller"], payload["model"]
        else:
            controller, model = payload
        if _holds_draft(controller):
            return False
        _release_window(controller, model)
        if kind == "secondary":
            _remove_secondary(payload)  # membership leaves with the release, exactly once
        return True

    def _request_release(entry: tuple[str, Any]) -> None:
        """A close/destroyed arrived for one window: release now when nothing holds it, else queue
        the whole transition once (repeated signals during the draft add nothing)."""
        if _release_pending(entry):
            return
        if _try_release(entry):
            return
        registry["releases"].append(entry)
        _schedule_registry_drain(REGISTRY_RETRY_MS)

    def _discard(pending: list[Any], item: Any) -> None:
        """Remove ``item`` by identity; an entry queued meanwhile (a nested signal) stays."""
        for index, candidate in enumerate(pending):
            if candidate is item:
                del pending[index]
                return

    def _release_failed(entry: tuple[str, Any]) -> bool:
        """Count and log one raised release attempt; ``True`` once it reached the cap (give it up)."""
        key = _release_key(entry)
        slot = registry["release_failures"].get(id(key))
        if slot is None or slot[0] is not key:
            slot = registry["release_failures"][id(key)] = [key, 0]
        slot[1] += 1
        log = logging.getLogger(__name__)
        if slot[1] >= REGISTRY_MAX_FAILURES:
            del registry["release_failures"][id(key)]
            log.exception(
                "window release failed %d times in a row; giving up on it (its window context stays unreleased)",
                slot[1],
            )
            return True
        log.exception("window release failed (attempt %d of %d); retrying", slot[1], REGISTRY_MAX_FAILURES)
        return False

    def _run_registry_transitions() -> None:
        for entry in list(registry["releases"]):
            try:
                released = _try_release(entry)
            except Exception:
                if _release_failed(entry):
                    _discard(registry["releases"], entry)  # given up: the other transitions go on
                continue  # one failing release never blocks the others in this run
            if released:
                registry["release_failures"].pop(id(_release_key(entry)), None)
                _discard(registry["releases"], entry)
        for source_view in list(registry["emptied"]):
            if not _holds_draft(_controller_of(source_view)):
                _discard(registry["emptied"], source_view)
                _close_if_emptied(source_view)
        if registry["promotion"] and not registry["releases"]:
            registry["promotion"] = not _try_promote_secondary()
        if not registry["promotion"]:
            held, registry["forwarded"][:] = list(registry["forwarded"]), []
            for paths in held:
                handle_forwarded_paths(paths)

    def _release_window(controller: Any, model: Any) -> bool:
        """Retire one window context's background work (its search and OCR are cancelled, its
        threads stay in the worker registry until finished) and close its model, ONCE per
        controller.  Used by an accepted close, by ``destroyed`` and by a promotion, which can all
        reach the same context (a promoted window is released when it closes AND when the next
        secondary is promoted).  ``True`` when this call released it.  ``False`` without any effect
        while the window holds a draft: the CALLER defers its whole transition (D30), this
        function never schedules a retry of its own."""
        if controller is not None:
            if getattr(controller, "_window_context_released", False):
                return False
            if _holds_draft(controller):  # a transaction holds the document: nothing is torn down until it ends
                return False
            controller._window_context_released = True
            controller.retire_background()
            controller.release_render_owner()
        if model is not None:
            try:
                model.close()
            except BaseException:
                if controller is not None:
                    controller._window_context_released = False  # the close did not finish: a later release may try again
                raise
        return True

    def create_detached_window(payload, global_pos) -> bool:
        from controller.pdf_controller import PDFController
        from model.pdf_model import PDFModel
        from model.text_commit.dto import TextCommitSettings

        detached_view = PDFView()
        detached_view.apply_initial_theme()
        detached_model = PDFModel(
            text_commit_settings=TextCommitSettings.from_env(os.environ)
        )
        session_id = detached_model.import_session_transfer(payload)
        detached_controller = PDFController(detached_model, detached_view, render_client=startup_ctx.get('render_client'))
        detached_view.controller = detached_controller
        detached_controller.activate()
        detached_controller.set_session_handoff_callback(functools.partial(hand_off_session, detached_view))
        detached_view.sig_document_tab_drag_moved.connect(functools.partial(preview_tab_drop, detached_view))
        state = detached_controller._get_ui_state(session_id)
        state.current_page = min(payload.current_page, len(detached_model.doc) - 1)
        state.scale = payload.scale
        state.color_profile = payload.color_profile
        detached_controller._refresh_document_tabs()
        detached_controller._render_active_session(initial_page_idx=state.current_page)
        context = {
            "model": detached_model,
            "view": detached_view,
            "controller": detached_controller,
        }
        startup_ctx["secondary_windows"].append(context)

        def release_context() -> None:
            # `closed`, `destroyed` and a promotion all release; the controller-keyed release is
            # idempotent, so the context is released exactly once whichever comes first.  While
            # the window holds a draft the whole transition (release AND registry removal) waits
            # in the registry sequence (D30).
            _request_release(("secondary", context))

        # Views are not WA_DeleteOnClose (the tab handoff holds view references), so `destroyed`
        # does not follow a close: `closed` (accepted closes only) releases the context.
        detached_view.closed.connect(release_context)
        detached_view.destroyed.connect(release_context)
        if hasattr(global_pos, "x") and hasattr(global_pos, "y"):
            detached_view.move(global_pos)
        detached_view.show()
        detached_view.raise_()
        detached_view.activateWindow()
        from PySide6.QtCore import Qt

        detached_view.graphics_view.setFocus(Qt.FocusReason.ActiveWindowFocusReason)
        return True

    def _window_contexts() -> list[tuple[Any, Any]]:
        """(view, controller) of every editor window, primary first."""
        contexts = [(startup_ctx["view"], startup_ctx["controller"])]
        contexts.extend((ctx["view"], ctx["controller"]) for ctx in startup_ctx["secondary_windows"])
        return contexts

    def _drop_target_view(source_view: Any, global_pos: Any) -> Any | None:
        """The editor window a tab of ``source_view`` released at ``global_pos`` merges into, if any.
        No side effects: it answers every move of the drag as well as the drop.

        A visible other editor window takes the drop anywhere on it.  Where ``source_view`` itself
        is on top (the press raised it, so it covers any window it overlaps), a window behind it
        takes the drop on its document tab bar only: elsewhere the user sees just the source.
        A place covered by another program matches nothing."""
        if not (hasattr(global_pos, "x") and hasattr(global_pos, "y")):
            return None
        window = source_view.window_under_dragged_tab(global_pos)
        if window is None:
            return None
        others = [view for view, _controller in _window_contexts() if view is not source_view and view.isVisible()]
        if any(view is window for view in others):
            return window
        if window is not source_view:
            return None
        zones = [
            (abs(zone.center().y() - global_pos.y()), index, view)
            for index, view in enumerate(others)
            if not view.isMinimized() and not view.isFullScreen()
            and (zone := view.document_tab_drop_zone()).contains(global_pos)
        ]
        return min(zones)[2] if zones else None

    def _drop_target_window(source_view: Any, global_pos: Any) -> tuple[Any, Any] | None:
        """``_drop_target_view`` with its controller (a primary without one gets it here)."""
        target_view = _drop_target_view(source_view, global_pos)
        if target_view is None:
            return None
        target_controller = _controller_of(target_view)
        if target_controller is None and target_view is startup_ctx["view"]:
            target_controller = attach_and_activate_controller()
            target_view.ensure_heavy_panels_initialized()
        return (target_view, target_controller) if target_controller is not None else None

    def preview_tab_drop(source_view: Any, global_pos: Any) -> None:
        """Mark the window that would take the dragged tab; no mark while a draft would refuse it."""
        target_view = _drop_target_view(source_view, global_pos)
        if target_view is not None and (
            _holds_draft(_controller_of(source_view)) or _holds_draft(_controller_of(target_view))
        ):
            target_view = None
        source_view.show_tab_drop_hint(target_view)

    def _close_later_if_emptied(source_view: Any) -> None:
        # After the sender has closed its copy of the session; through the registry sequence, so a
        # draft the source begins meanwhile defers the auto-close.
        if source_view not in registry["emptied"]:
            registry["emptied"].append(source_view)
        _schedule_registry_drain(0)

    def _close_if_emptied(source_view: Any) -> None:
        """Close a window whose last tab was dragged away.  The primary too, while another window is
        open: its close promotes a secondary.  Only a drag gets here; Ctrl+W keeps the empty shell."""
        if source_view is startup_ctx["view"]:
            model = startup_ctx["model"]
            if (
                model is not None
                and not model.session_ids
                and any(ctx["view"].isVisible() for ctx in startup_ctx["secondary_windows"])
            ):
                source_view.close()
            return
        for ctx in startup_ctx["secondary_windows"]:
            if ctx["view"] is source_view and not ctx["model"].session_ids:
                source_view.close()
                return

    def hand_off_session(source_view: Any, payload: Any, global_pos: Any) -> bool:
        """A tab dragged out of ``source_view``: released over another editor
        window it moves there (to_Update line 25), anywhere else it opens a
        new window. ``True`` lets the sender drop its copy of the tab.

        Refused (``False``, nothing created, moved or closed) while the source or the target holds
        a draft: checked BEFORE the new-window path, so registry membership never splits (D30)."""
        source_controller = _controller_of(source_view)
        if _holds_draft(source_controller):
            source_controller._refuse_busy("hand_off_session")
            return False
        target = _drop_target_window(source_view, global_pos)
        if target is None:
            created = create_detached_window(payload, global_pos)
            if created:
                _close_later_if_emptied(source_view)  # its only tab was dragged out again
            return created
        target_view, target_controller = target
        if _holds_draft(target_controller):
            target_controller._refuse_busy("hand_off_session")
            return False
        if not target_controller.adopt_transferred_session(payload):
            return False
        if target_view.isMinimized():
            target_view.showNormal()
        target_view.raise_()
        target_view.activateWindow()
        from PySide6.QtCore import Qt

        target_view.graphics_view.setFocus(Qt.FocusReason.ActiveWindowFocusReason)
        _close_later_if_emptied(source_view)
        return True

    def attach_and_activate_controller() -> Any:
        controller = startup_ctx["controller"]
        if controller is not None:
            return controller
        from controller.pdf_controller import PDFController
        from model.pdf_model import PDFModel
        from model.text_commit.dto import TextCommitSettings

        model = PDFModel(
            text_commit_settings=TextCommitSettings.from_env(os.environ)
        )
        controller = PDFController(model, view, render_client=startup_ctx.get('render_client'))
        # The same idempotent release every window context uses: its accepted close, its destruction
        # and a promotion can all reach it, and only the first does the work.
        def release_primary(*_ignored: Any) -> None:
            _request_release(("window", (controller, model)))

        view.closed.connect(release_primary)
        view.destroyed.connect(release_primary)
        view.controller = controller
        controller.activate()
        controller.set_session_handoff_callback(functools.partial(hand_off_session, view))
        view.sig_document_tab_drag_moved.connect(functools.partial(preview_tab_drop, view))
        startup_ctx["model"] = model
        startup_ctx["controller"] = controller
        for path in view.drain_pending_open_paths():
            controller.open_pdf(path)
        return controller

    def handle_forwarded_paths(paths: list[str]) -> None:
        if registry["promotion"] and not startup_ctx["view"].isVisible():
            # A promotion waits for a draft: the primary entry still names the closed window, so
            # the hand-off is held and delivered to whichever window is primary once it ran (D30).
            registry["forwarded"].append(list(paths))
            return
        controller = startup_ctx["controller"]
        if controller is not None:
            controller.handle_forwarded_cli(paths)
            return
        if paths:
            view._queue_or_open_paths(paths)
        if view.isMinimized():
            view.showNormal()
        view.raise_()
        view.activateWindow()

    # Additive key: the single-instance hand-off target, so a caller without the server can drive it.
    startup_ctx["handle_forwarded_paths"] = handle_forwarded_paths

    def _try_promote_secondary() -> bool:
        """Promote ``secondaries[0]`` when the primary is gone.  ``True`` when nothing is left to do
        (promoted, or no promotion needed); ``False`` -- nothing changed -- while the closing
        primary or the candidate holds a draft (D30): the registry sequence tries again.  Only
        called from that sequence, after every pending release, so a candidate closed during its
        draft has already left ``secondary_windows``."""
        primary_view = startup_ctx["view"]
        if primary_view.isVisible():
            return True
        secondaries = startup_ctx["secondary_windows"]
        if not secondaries:
            return True
        promoted = secondaries[0]
        old_model = startup_ctx["model"]
        old_controller = startup_ctx['controller']
        if _holds_draft(old_controller) or _holds_draft(promoted["controller"]):
            return False
        # Its workers leave the window contexts here but stay in the worker registry until finished,
        # so the final quit still waits for them.  A no-op when its own close already released it.
        # Released BEFORE the registry moves: a failing release leaves the registry untouched.
        _release_window(old_controller, old_model)
        _remove_secondary(promoted)
        startup_ctx["view"] = promoted["view"]
        startup_ctx["model"] = promoted["model"]
        startup_ctx["controller"] = promoted["controller"]
        _install_close_promotion(promoted["view"])
        return True

    def _request_promotion() -> None:
        registry["promotion"] = True
        _schedule_registry_drain(0)  # after the close event finished: the visibility is settled

    def _install_close_promotion(target_view: Any) -> None:
        from PySide6.QtCore import QEvent, QObject

        class _CloseWatcher(QObject):
            def eventFilter(self, obj: Any, event: Any) -> bool:  # noqa: N802 - QObject virtual override
                if event.type() == QEvent.Close:
                    _request_promotion()
                return False

        watcher = _CloseWatcher(target_view)
        target_view.installEventFilter(watcher)

    _install_close_promotion(view)

    view.sig_backend_bootstrap_requested.connect(attach_and_activate_controller)

    if start_event_loop:
        forwarded.bind(handle_forwarded_paths)

    from src.render_worker.config import render_worker_mode
    if render_worker_mode() == 'process':
        from src.render_worker.admission import (
            OPTIONAL_MAX_DOC_BYTES,
            OPTIONAL_RENDER_CHARGE,
            REQUIRED_RENDER_CHARGE,
            app_ledger,
            expansion_allowed,
        )
        from src.render_worker.config import render_worker_count
        from src.render_worker.process_pool import RenderProcessPool

        ledger = app_ledger(app)
        client = RenderProcessPool(
            app,
            resource_ledger=ledger,
            required_charge=REQUIRED_RENDER_CHARGE,
            optional_charge=OPTIONAL_RENDER_CHARGE,
            optional_max_doc_bytes=OPTIONAL_MAX_DOC_BYTES,
            max_children=max(2, render_worker_count()),
            expansion_allowed=expansion_allowed,
            # Admission where the child launches: a retry queued before shutdown began cannot start one.
            child_launcher=_open_registry().start_owned_child,
        )
        startup_ctx['render_client'] = client
        startup_ctx['resource_ledger'] = ledger
        # Keep the event loop alive to reap the owned raster child. The normal
        # last-window close must not destroy a running QProcess on the GUI thread.
        # QProcess.start is asynchronous: overlap interpreter/worker imports
        # with native window creation and CLI document initialization.
        client.start()

    from PySide6.QtCore import QTimer
    from controller.object_probe_runner import ObjectProbeRunner
    import time

    import controller.worker_registry as worker_registry_module
    from controller.worker_registry import get_registry as get_worker_registry
    from controller.recent_file_probe import RecentFileProbe

    recent_probe = RecentFileProbe.for_app(app, ledger=startup_ctx.get('resource_ledger'))
    startup_ctx['recent_probe'] = recent_probe
    # Nothing is started here: the child launches on the first cold table analysis.
    object_probe = ObjectProbeRunner.for_app(app, ledger=startup_ctx.get('resource_ledger'))
    app.setQuitOnLastWindowClosed(False)
    previous_shutdown = getattr(app, '_pdf_owned_shutdown', None)
    if previous_shutdown is not None:
        app.lastWindowClosed.disconnect(previous_shutdown)
        app.aboutToQuit.disconnect(app._pdf_last_check)
    generation = object()
    app._pdf_shutdown_generation = generation
    registry["generation"] = generation  # a replaced run's pending registry transitions become no-ops
    # A replacement run takes over EVERY service of the previous one that has not been shut down,
    # idle ones included: an idle render pool can still launch a child later (a queued retry).
    services = [service for service in getattr(app, '_pdf_owned_services', ())
                if service._process is not None or not getattr(service, '_closing', False)]
    for service in (recent_probe, object_probe, startup_ctx.get('render_client')):
        if service is not None and service not in services:
            services.append(service)
    app._pdf_owned_services = services
    quit_requested = False  # the gate issued app.quit()
    poll_started = False
    quit_started_at: float | None = None  # first shutdown request, by any route

    def _pending_services() -> list[Any]:
        return [service for service in services if service._process is not None]

    def _running_workers() -> list[Any]:
        """Everything that must finish before the process may exit: the registry's workers and the
        Ext-B subset threads (view-owned, covered here instead of the registry)."""
        from view.ext_b_subset_worker import live_ext_b_subset_threads

        return [*get_worker_registry().alive(), *live_ext_b_subset_threads()]

    def _leave_now(survivors: list[Any]) -> None:
        # A normal exit with a live Python thread under PySide6 can deadlock in ExitProcess: past the
        # ceiling the process logs what is still running, flushes its handlers and leaves.
        logging.getLogger(__name__).warning(
            "quit ceiling of %d ms reached with %d worker(s)/service(s) still running: %r",
            worker_registry_module.QUIT_CEILING_MS, len(survivors), survivors,
        )
        logging.shutdown()
        os._exit(0)

    def _begin_shutdown() -> None:
        """The first shutdown request by ANY route (last window closed, a direct ``app.quit()``,
        ``aboutToQuit``): close thread admission, cancel every worker, then ask the services to stop.
        Idempotent; later calls only repeat the (cheap) cancel, so a worker admitted before
        admission closed is cancelled too."""
        nonlocal quit_started_at
        if app._pdf_shutdown_generation is not generation:
            return  # a replaced run never mutates the registry: the current run's gate owns it
        if quit_started_at is not None:
            get_worker_registry().cancel_all(repeat=True)
            return
        quit_started_at = time.monotonic()
        registry["torn_down"] = True  # pending registry retries (D30) are cancelled from here on
        _drop_pending_transitions()
        if server is not None:
            from utils.single_instance import release_server

            release_server(server)
        get_worker_registry().close_admission()
        from view.ext_b_subset_worker import refuse_new_ext_b_threads

        refuse_new_ext_b_threads()
        # The registry, not the window contexts, owns controller worker threads (a retired
        # primary's worker is in no context).
        get_worker_registry().cancel_all()
        for service in services:
            service.shutdown()

    def _ceiling_passed() -> bool:
        elapsed_ms = (time.monotonic() - quit_started_at) * 1000 if quit_started_at is not None else 0.0
        return elapsed_ms >= worker_registry_module.QUIT_CEILING_MS

    def _poll_owned_shutdown() -> None:
        # The generation is checked BEFORE anything touches the registry: a poll scheduled by a
        # replaced run must not cancel the replacement's workers.
        if app._pdf_shutdown_generation is not generation:
            return
        # Every timer pass cancels again: cheap and idempotent, it reaches entries admitted
        # after the first pass.
        get_worker_registry().cancel_all(repeat=True)
        finish_owned_shutdown()

    def finish_owned_shutdown() -> None:
        nonlocal quit_requested
        # A timer from a previous run on the same QApplication must not quit a
        # replacement run. Retiring services are carried into the new registry.
        if app._pdf_shutdown_generation is not generation or quit_requested:
            return
        pending_services = _pending_services()
        running = _running_workers()
        if not pending_services and not running:
            # aboutToQuit is synchronous: mark before quit can emit it.
            quit_requested = True
            app.quit()
            return
        if _ceiling_passed():
            _leave_now([*running, *pending_services])
            return
        QTimer.singleShot(10, _poll_owned_shutdown)

    def shutdown_owned_processes() -> None:
        """Request the quit: close admission and cancel every worker and service, then poll (never
        block the GUI thread) until none is running; ``finish_owned_shutdown`` calls ``app.quit``."""
        nonlocal poll_started
        if app._pdf_shutdown_generation is not generation:
            app._pdf_owned_shutdown()  # a handle of a replaced run: the current run owns shutdown
            return
        _begin_shutdown()
        if poll_started:
            return
        poll_started = True
        finish_owned_shutdown()

    def last_check_before_quit() -> None:
        """aboutToQuit: ANY quit route ends here, including a direct ``app.quit()`` that skipped the
        gate.  It only closes admission and cancels (never waits: ``exec_and_drain`` waits after the
        loop returned) and logs what is still running."""
        if app._pdf_shutdown_generation is not generation:
            return
        _begin_shutdown()
        left = _running_workers()
        if left:
            logging.getLogger(__name__).warning("quitting with %d worker(s) still running: %r", len(left), left)

    def exec_and_drain() -> int:
        """``app.exec()`` plus the completion guarantee: whichever route ended the loop (the gate's
        quit, a direct ``app.quit()``/``exit``), return only after every owned worker and service
        finished, driving the event loop meanwhile; past the ceiling log the survivors and leave."""
        code = app.exec()
        # One active drain owner per application: when another run replaced this one while it was
        # in the loop, THAT run's drain finishes the job (it owns the shared registry and services).
        return app._pdf_drain(code)

    def drain_after_exec(code: int) -> int:
        from PySide6.QtCore import QCoreApplication

        if app._pdf_shutdown_generation is not generation:
            return app._pdf_drain(code)
        _begin_shutdown()
        while True:
            if app._pdf_shutdown_generation is not generation:
                return app._pdf_drain(code)  # replaced while draining: hand the obligation on
            get_worker_registry().cancel_all(repeat=True)
            pending_services = _pending_services()
            running = _running_workers()
            if not pending_services and not running:
                return code
            if _ceiling_passed():
                _leave_now([*running, *pending_services])
            QCoreApplication.processEvents()
            time.sleep(0.01)

    def quit_gate_done() -> bool:
        if app._pdf_shutdown_generation is not generation:
            return app._pdf_quit_done()
        return quit_started_at is not None and not _pending_services() and not _running_workers()

    startup_ctx["quit_gate"] = _QuitGate(shutdown_owned_processes, quit_gate_done, exec_and_drain)
    app._pdf_owned_shutdown = shutdown_owned_processes
    app._pdf_last_check = last_check_before_quit
    app._pdf_drain = drain_after_exec
    app._pdf_quit_done = quit_gate_done
    app.lastWindowClosed.connect(shutdown_owned_processes)
    app.aboutToQuit.connect(last_check_before_quit)

    view.show()
    timeline.mark("shown")

    if cli_args:
        attach_and_activate_controller()
        view.ensure_heavy_panels_initialized()
        for path in cli_args:
            startup_ctx["controller"].open_pdf(path)
    if not start_event_loop:
        return startup_ctx

    return exec_and_drain()


class _QuitGate:
    """The handle ``run`` puts in ``startup_ctx["quit_gate"]`` for callers that own the event loop
    themselves (``run(start_event_loop=False)``): ``request()`` starts the shutdown, ``done()`` is
    true once it began and nothing owned is running any more, ``run_event_loop()`` is the gated
    ``app.exec()`` ``run`` itself uses."""

    def __init__(self, request: Any, done: Any, run_event_loop: Any) -> None:
        self.request = request
        self.done = done
        self.run_event_loop = run_event_loop


def run_event_loop(startup_ctx: dict[str, Any]) -> int:
    """The gated ``app.exec()`` of a ``run(start_event_loop=False)`` context: returns only after every
    owned worker and service finished (or the ceiling passed and the process left)."""
    return startup_ctx["quit_gate"].run_event_loop()


if __name__ == "__main__":
    raise SystemExit(run())
