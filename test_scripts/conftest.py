from __future__ import annotations

import logging
import os
import sys
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from PySide6.QtWidgets import QApplication

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
# Print diagnostics (src/printing/print_diagnostics.py) must not append test
# prints to the user's real log; tests that read the log set their own path.
os.environ["PDF_EDITOR_PRINT_LOG"] = os.devnull
os.environ["PDF_EDITOR_RENDER_WORKER"] = "thread"
# Process-mode tests must not depend on the machine's core count or free memory.
os.environ["PDF_EDITOR_RENDER_WORKERS"] = "1"

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# Heartbeat for scripts/run_suite.py (plans/archive/test-suite-never-hangs.md 1.1): inert unless
# PDF_EDITOR_TEST_HEARTBEAT is set.  Registered here, not via addopts "-p", because
# this initial conftest has already put the repo root on sys.path for every launcher
# (python -m pytest, bare pytest, any cwd).
pytest_plugins = ("scripts.pytest_heartbeat", "scripts.pytest_leak_guards", "scripts.pytest_write_guard")


_SETTINGS_DIR_PREFIX = "pdf_editor_test_settings_"


def _sweep_stale_settings_dirs(parent: Path, now: float | None = None) -> None:
    """Remove the per-process settings dirs of children that never reached atexit (run_suite kills a stalled or
    over-ceiling child's tree).  Only dirs a day old or older: a live run's concurrent children keep theirs."""
    import shutil
    import time

    stale_before = (time.time() if now is None else now) - 24 * 3600
    for old in parent.glob(f"{_SETTINGS_DIR_PREFIX}*"):
        try:
            if old.is_dir() and old.stat().st_mtime < stale_before:
                shutil.rmtree(old, ignore_errors=True)
        except OSError:
            continue


def _isolate_preferences_store() -> None:
    """Point the app's preferences at per-process INI files (plans/suite-runtime-step6-qt-parallel.md 2.4).

    ``utils.preferences._make_default_store`` is ``QSettings(ORG, APP)``: on Windows the user's real HKCU key.  A
    test that opens a repository file through the controller adds it to the recent-files list, so every suite run
    wrote the owner's real list, and concurrent Qt children (run_suite --qt-workers) read-modified-wrote one store.
    Each test process now starts from its own empty store, the legacy migration source included; a test that
    injects or monkeypatches a store of its own still gets that one.
    """
    import atexit
    import shutil
    import tempfile

    from utils import preferences

    _sweep_stale_settings_dirs(Path(tempfile.gettempdir()))
    root = Path(tempfile.mkdtemp(prefix=f"{_SETTINGS_DIR_PREFIX}{os.getpid()}_"))

    def ini_store(name: str):
        def make():
            from PySide6.QtCore import QSettings

            return QSettings(str(root / f"{name}.ini"), QSettings.Format.IniFormat)

        return make

    for factory, name in (("_make_default_store", "preferences"), ("_make_legacy_store", "legacy_preferences")):
        if not callable(getattr(preferences, factory, None)):  # a rename must not silently un-isolate the suite
            raise RuntimeError(f"utils.preferences.{factory} is gone: update conftest._isolate_preferences_store")
        setattr(preferences, factory, ini_store(name))
    atexit.register(shutil.rmtree, root, ignore_errors=True)


_isolate_preferences_store()


@pytest.fixture(scope="session")
def qapp() -> QApplication:
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


def _pin_production_text_flags() -> None:
    """Set PyMuPDF's process-global text-extraction flags to the app's values.

    ``PDFModel.__init__`` turns ``small_glyph_heights`` on for the whole
    process and nothing turns it off, so before GATE16-1 a test saw ``False``
    or ``True`` depending on whether an earlier test in the same interpreter
    had built a model (order-dependent failures in multi-file runs).  Every
    test, fixture and collection step now runs under the production values:
    small glyph heights on, PyMuPDF's quad corrections on.  A test that needs
    another value sets it itself; the pin is re-applied after it.
    """
    try:
        import fitz
    except Exception:  # pragma: no cover - PyMuPDF is a hard dependency
        return
    fitz.TOOLS.set_small_glyph_heights(True)
    fitz.TOOLS.unset_quad_corrections(False)


_pin_production_text_flags()


@pytest.fixture(autouse=True)
def _production_text_flags():
    """Each test starts AND ends under the production PyMuPDF text flags."""
    _pin_production_text_flags()
    yield
    _pin_production_text_flags()


@pytest.fixture(autouse=True)
def _logging_enabled():
    """Each test starts AND ends with ``logging.disable`` cleared (GATE16-1a).

    ``logging.disable`` is process-global.  A script-style module that called
    ``logging.disable(logging.CRITICAL)`` at import ran it at collection and
    left ``caplog`` empty for every later test in the process.  Clearing it
    here also covers a test that disables logging and forgets to restore it.
    """
    logging.disable(logging.NOTSET)
    yield
    logging.disable(logging.NOTSET)


@pytest.fixture(autouse=True)
def _drop_child_process_registry_entries():
    """A child launched through ``start_owned_child`` stays registered until its owner's finished
    handling clears it; a fake process that never exits would otherwise leak its entry into the
    process-global registry and make a later quit gate wait for it."""
    yield
    module = sys.modules.get("controller.worker_registry")
    if module is not None:
        registry = module.get_registry()
        for entry in registry.registered():
            if isinstance(entry, module._ChildEntry):
                registry.unregister(entry)


@pytest.fixture
def share_lock_disabled(monkeypatch):
    """Run as if the OD-FS1-LOCK deny-write share lock cannot be taken.

    On Windows an open session refuses every foreign writer of its file, so a
    test that simulates one (in-place rewrite, foreign append, external rename
    or delete) exercises the degraded mode instead: a network share without
    the lock, or a non-Windows host.  The F10-FS-1 on-disk fingerprint gate is
    the defence there, and these tests keep it honest.
    """
    from utils import file_share_lock

    monkeypatch.setattr(file_share_lock, "platform_supported", lambda: False)


@pytest.fixture
def contained_probe_assumed(monkeypatch):
    """Run as if the memory-contained object-probe child can be launched here.

    For tests that stub the child and check what we do with its answers: that
    code is ours and must hold on every platform the suite runs on.  A test
    that launches the real child uses ``platform_marks.needs_contained_child``
    instead.  On Windows this changes nothing.
    """
    from utils import object_probe_platform

    monkeypatch.setattr(object_probe_platform, "contained_probe_supported", lambda: True)


@pytest.fixture(autouse=True)
def _reset_app_stylesheet():
    """Restore QApplication stylesheet to its pre-test state after each test.

    Tests that call view.apply_initial_theme() / app.setStyleSheet(...) leave a
    global stylesheet active; leaked QSS gives QTextEdit subclasses padding that
    shifts pixel-diff comparisons in later rendering tests.
    """
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance()
    before_stylesheet = app.styleSheet() if app is not None else ""
    yield
    if app is not None:
        current_app = QApplication.instance()
        if current_app is not None and current_app.styleSheet() != before_stylesheet:
            current_app.setStyleSheet(before_stylesheet)


def _ensure_test_file_1_pdf() -> None:
    """Provide a synthetic ``test_files/1.pdf`` when the real fixture is absent.

    ``test_files/`` is gitignored, so on a fresh checkout the small-clean sample
    used by the char-run-reconstruction and core-interaction-audit suites is
    missing and those tests error out. Generate a stand-in that satisfies their
    assertions (per-word runs young/the/program/favorite; line paragraphs incl.
    a "run or not run" control line; no replacement characters). Never overwrite
    a real fixture if one is already present.
    """
    target = ROOT / "test_files" / "1.pdf"
    if target.exists():
        return
    try:
        import fitz
    except Exception:
        return
    target.parent.mkdir(parents=True, exist_ok=True)

    def _words_line(page, y: float, words: list[str], size: float = 12.0) -> None:
        x = 72.0
        for word in words:
            page.insert_text((x, y), word, fontsize=size, fontname="helv")
            x += len(word) * size * 0.62 + size * 0.5

    doc = fitz.open()
    page = doc.new_page(width=595, height=842)
    _words_line(page, 120, ["When", "I", "was", "young", "the", "program", "was", "my", "favorite"])
    _words_line(page, 170, ["this", "is", "a", "run", "or", "not", "run", "control", "line"])
    _words_line(page, 220, ["some", "additional", "filler", "text", "for", "the", "document", "body"])
    # Two pytest processes can import this conftest at once (run_suite.py
    # --parallel-lanes on a checkout without test_files/): write a per-process temp
    # file and rename it into place so no reader ever sees a half-written PDF.
    tmp = target.with_name(f".1.pdf.{os.getpid()}.tmp")
    try:
        try:
            doc.save(str(tmp), garbage=0)
        finally:
            doc.close()
        os.replace(tmp, target)
    except OSError:
        # Another process renamed first and holds 1.pdf open (Windows); keep its copy.
        if not target.exists():
            raise
    finally:
        if tmp.exists():
            tmp.unlink()


_ensure_test_file_1_pdf()
