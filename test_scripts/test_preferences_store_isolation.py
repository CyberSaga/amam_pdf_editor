"""The suite never reads or writes the user's real preferences (plans/suite-runtime-step6-qt-parallel.md 2.4).

``utils.preferences._make_default_store`` is ``QSettings(ORG, APP)``: on Windows the user's real HKCU key.  A test that
opens a repository file through the controller appends it to the recent-files list, so before step 6 every suite run
wrote the owner's real list, and two concurrent Qt children (run_suite --qt-workers) shared one store.  conftest now
gives each test process its own INI files, the legacy migration source included.
"""
from __future__ import annotations

import os
import tempfile
import uuid
from pathlib import Path

from PySide6.QtCore import QSettings

from utils import app_identity, preferences

REPO_ROOT = Path(__file__).resolve().parents[1]


def _is_under(path: str, root: str) -> bool:
    try:
        Path(path).resolve().relative_to(Path(root).resolve())
    except ValueError:
        return False
    return True


def test_the_default_store_is_a_per_process_ini_file_not_the_users_store() -> None:
    store = preferences._make_default_store()
    real = QSettings(app_identity.ORG, app_identity.APP)
    assert isinstance(store, QSettings)
    assert store.format() == QSettings.Format.IniFormat
    assert store.fileName() != real.fileName()
    assert _is_under(store.fileName(), tempfile.gettempdir())
    assert f"_{os.getpid()}_" in store.fileName(), "the store must belong to this test process"


def test_the_legacy_migration_source_is_isolated_too() -> None:
    legacy = preferences._make_legacy_store()
    real = QSettings(app_identity.LEGACY_ORG, app_identity.LEGACY_APP)
    assert legacy.fileName() != real.fileName()
    assert legacy.fileName() != preferences._make_default_store().fileName()
    assert _is_under(legacy.fileName(), tempfile.gettempdir())


def _suite_conftest():
    """test_scripts/conftest.py as pytest loaded it (test_scripts is no package; never import it a second time)."""
    import sys

    target = (REPO_ROOT / "test_scripts" / "conftest.py").resolve()
    for module in list(sys.modules.values()):
        file = getattr(module, "__file__", None)
        if file and Path(file).resolve() == target:
            return module
    raise AssertionError("test_scripts/conftest.py is not loaded")


def test_settings_dirs_a_killed_child_left_are_swept_after_a_day(tmp_path: Path) -> None:
    """run_suite kills a stalled child's tree, so its atexit never removes its settings dir."""
    conftest = _suite_conftest()
    now = 1_000_000_000.0
    old = tmp_path / f"{conftest._SETTINGS_DIR_PREFIX}111_abc"
    fresh = tmp_path / f"{conftest._SETTINGS_DIR_PREFIX}222_def"
    other = tmp_path / "unrelated_dir"
    for directory in (old, fresh, other):
        directory.mkdir()
        (directory / "preferences.ini").write_text("", encoding="utf-8")
    os.utime(old, (now - 25 * 3600, now - 25 * 3600))
    os.utime(fresh, (now - 3600, now - 3600))
    os.utime(other, (now - 90 * 24 * 3600, now - 90 * 24 * 3600))
    conftest._sweep_stale_settings_dirs(tmp_path, now)
    assert not old.exists()
    assert fresh.is_dir(), "a live run's concurrent child keeps its dir"
    assert other.is_dir()


def test_preferences_round_trip_through_the_isolated_store() -> None:
    prefs = preferences.UserPreferences()
    # Never on disk, and never under the temp dir (add_recent_file refuses those), wherever the checkout lives.
    root = Path(Path(tempfile.gettempdir()).resolve().anchor)
    path = str(root / f"isolation-probe-{uuid.uuid4().hex}.pdf")
    assert prefs.add_recent_file(path)
    assert preferences.UserPreferences().get_recent_files()[0] == os.path.abspath(path)
    real = QSettings(app_identity.ORG, app_identity.APP)
    stored = real.value("files/recent") or []
    if isinstance(stored, str):  # a one-entry list reads back as a bare string
        stored = [stored]
    assert os.path.abspath(path) not in [str(p) for p in stored]
