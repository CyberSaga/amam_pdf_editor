"""B7 drafts 6b step (iii): the reachability sweep of history files (design 2.2, rev 3 B-8; tests 8, 9, 18).

The files here are test-created ``hist_*`` / ``live_*`` files in the model's private temp dir, and a FILE boundary is a
test double that only names its file (``StoredRevision.file_path``); the real FILE form (step iv) is exercised in
test_vector_history_file_rung.py.  The D47 (1) invariant (in-flight attempt files, a lease's pending restore) is pinned
here.
"""

from __future__ import annotations

import ast
import gc
import hashlib
import logging
import os
import shutil
import sys
from pathlib import Path
from types import SimpleNamespace

import fitz
import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from model.edit_commands import CommandManager, DocSnapshot, SnapshotCommand, StoredRevision  # noqa: E402
from model.pdf_model import PDFModel  # noqa: E402
from test_scripts.test_vector_history_candidate import _delete, _open  # noqa: E402


class _FileRev(StoredRevision):
    """A FILE boundary as far as the sweep can see: a path in the temp dir, a size and a hash, never bytes."""

    is_ram = False

    def __init__(self, path: Path, book=None, xref_epoch: int | None = 1, page_state=None) -> None:
        self.file_path = Path(path)
        self._hash = hashlib.blake2b(str(path).encode(), digest_size=32).digest()  # one per file: never deduplicated
        self.book, self.xref_epoch, self.page_state = book, xref_epoch, page_state

    @property
    def size(self) -> int:
        return 1

    def content_hash(self) -> bytes:
        return self._hash

    def with_metadata(self, book, xref_epoch, page_state) -> _FileRev:
        return _FileRev(self.file_path, book, xref_epoch, page_state)


def _file(model: PDFModel, stem: str = "hist", suffix: str = ".pdf") -> Path:
    """A test-created file in the model's private temp dir (``private_temp_file`` gives the extended-length form)."""
    path = model.private_temp_file(stem)
    if suffix != ".pdf":
        path = path.with_suffix(suffix)
    path.write_bytes(b"%PDF-1.7 test file\n")
    return path


def _file_cmd(model: PDFModel) -> tuple[SnapshotCommand, list[Path]]:
    before, after = _file(model), _file(model)
    return SnapshotCommand(model, "x", [1], _FileRev(before), _FileRev(after), "file-backed"), [before, after]


def _plain_cmd(model: PDFModel) -> SnapshotCommand:
    snap = model._capture_doc_snapshot()
    return SnapshotCommand(model, "x", [1], snap, snap, "plain")


def _plain_model(tmp_path: Path, name: str = "p.pdf", model: PDFModel | None = None) -> PDFModel:
    path = tmp_path / name
    doc = fitz.open()
    doc.new_page().insert_text((72, 72), f"page of {name}", fontsize=12)
    doc.save(path)
    doc.close()
    model = model or PDFModel()
    model.open_pdf(str(path), append=model.get_active_session_id() is not None)
    return model


def _exists(paths: list[Path]) -> list[bool]:
    return [p.exists() for p in paths]


# ---- what the sweep deletes and what it keeps --------------------------------------------------------------------------
def test_a_legacy_record_sweeps_unreachable_hist_and_live_files_and_keeps_the_rest(tmp_path):
    model = _plain_model(tmp_path)
    try:
        orphans = [_file(model, "hist"), _file(model, "hist", ".part"), _file(model, "live"), _file(model, "live", ".part")]
        others = [_file(model, "recover"), _file(model, "save"), _file(model, "hist", ".txt")]
        cmd, kept = _file_cmd(model)
        model.command_manager.record(cmd)
        assert _exists(orphans) == [False] * 4
        assert _exists(kept) == [True, True]  # reachable from the live undo stack
        assert _exists(others) == [True] * 3  # not a history file name: never the sweep's
        assert model._retired_live_copies == []
    finally:
        model.close()


def test_the_sweep_compares_names_not_path_spellings(tmp_path):
    """``private_temp_file`` returns the extended-length form, the directory listing the plain one."""
    model = _plain_model(tmp_path)
    try:
        _cmd, kept = _file_cmd(model)
        plain =[Path(str(p).removeprefix("\\\\?\\")) for p in kept]
        cmd2 = SnapshotCommand(model, "x", [1], _FileRev(plain[0]), _FileRev(plain[1]), "plain spelling")
        orphan = _file(model)
        model.command_manager.record(cmd2)
        assert _exists(kept) == [True, True]
        assert not orphan.exists()  # the sweep ran
    finally:
        model.close()


def test_the_live_copy_an_open_handle_reads_is_never_swept(tmp_path):
    """``save_as`` to another path rebinds the handle to a private ``live_*.pdf``; no history names it, the handle
    owns it (design 2.5.3: the published handle's own copy is retired by ``_retire_replaced_handle``)."""
    model = _plain_model(tmp_path)
    try:
        model.save_as(str(tmp_path / "copy.pdf"))
        live = model._model_temp_file_of(model.doc)
        assert live is not None and live.name.startswith("live_")
        model.command_manager.record(_plain_cmd(model))
        model._sweep_history_files(collect=True)
        assert live.exists()
        assert live not in model._retired_live_copies and model._retired_live_copies == []
        assert "page of p.pdf" in model.doc[0].get_text()
    finally:
        model.close()


# ---- design test 8: lifetime ------------------------------------------------------------------------------------------
def test_close_session_removes_the_closing_tabs_files_and_keeps_the_other_tabs(tmp_path):
    model = _plain_model(tmp_path, "a.pdf")
    try:
        tab_a = model.get_active_session_id()
        cmd_a, files_a = _file_cmd(model)
        model.command_manager.record(cmd_a)
        _plain_model(tmp_path, "b.pdf", model)
        tab_b = model.get_active_session_id()
        assert tab_b != tab_a
        cmd_b, files_b = _file_cmd(model)
        model.command_manager.record(cmd_b)
        assert _exists(files_a + files_b) == [True] * 4
        assert model.close_session(tab_a)
        assert _exists(files_a) == [False, False]
        assert _exists(files_b) == [True, True]
    finally:
        model.close()


def test_clear_removes_the_files_of_the_cleared_history(tmp_path):
    model = _plain_model(tmp_path)
    try:
        cmd, files = _file_cmd(model)
        model.command_manager.record(cmd)
        model.command_manager.clear()
        assert _exists(files) == [False, False]
    finally:
        model.close()


def test_discarding_the_redo_stack_removes_its_files(tmp_path):
    model = _plain_model(tmp_path)
    try:
        undone, undone_files = _file_cmd(model)
        kept_cmd, kept_files = _file_cmd(model)
        cm = model.command_manager
        cm._undo_stack.append(kept_cmd)
        cm._redo_stack.append(undone)  # an undone FILE-backed command
        cm.record(_plain_cmd(model))  # a new edit: _discard_redo_stack
        assert cm._redo_stack == []
        assert _exists(undone_files) == [False, False]
        assert _exists(kept_files) == [True, True]
    finally:
        model.close()


def test_legacy_undo_and_redo_sweep(tmp_path):
    model = _plain_model(tmp_path)
    try:
        cm = model.command_manager
        cm.record(_plain_cmd(model))
        orphan = _file(model)
        assert cm.undo()
        assert not orphan.exists()
        orphan = _file(model, "live", ".part")
        assert cm.redo()
        assert not orphan.exists()
    finally:
        model.close()


def test_the_saved_marker_keeps_its_files(tmp_path):
    model = _plain_model(tmp_path)
    try:
        cm = model.command_manager
        marker, files = _file_cmd(model)
        cm._saved_marker = marker  # a marker the stacks do not hold
        orphan = _file(model, "live")
        cm.record(_plain_cmd(model))
        assert _exists(files) == [True, True]
        assert not orphan.exists()  # the sweep ran
    finally:
        model.close()


def test_the_command_manager_setter_sweeps_the_replaced_history(tmp_path):
    model = _plain_model(tmp_path)
    try:
        cmd, files = _file_cmd(model)
        model.command_manager.record(cmd)
        model.command_manager = CommandManager()
        assert _exists(files) == [False, False]
    finally:
        model.close()


# ---- design test 18 (B-8) ---------------------------------------------------------------------------------------------
def test_a_session_less_models_history_files_survive_a_sweep(tmp_path):
    model = PDFModel()
    try:
        assert model.get_active_session_id() is None
        cm = model.command_manager  # the legacy manager
        assert cm is model._legacy_command_manager
        cmd, files = _file_cmd(model)
        cm._undo_stack.append(cmd)
        orphan = _file(model, "hist", ".part")
        model._sweep_history_files()
        assert _exists(files) == [True, True]
        assert not orphan.exists()
    finally:
        model.close()


def test_a_publication_keeps_the_legacy_managers_and_the_sessions_files_and_sweeps_an_orphan_part(tmp_path):
    model, _ = _open(tmp_path)
    try:
        legacy_cmd, legacy_files = _file_cmd(model)
        model._legacy_command_manager._undo_stack.append(legacy_cmd)
        session_cmd, session_files = _file_cmd(model)
        model.command_manager.record(session_cmd)
        orphan = _file(model, "hist", ".part")  # a failed hash left it
        _delete(model)  # a real vector delete publishes through _publish_candidate
        assert model.command_manager._undo_stack[0] is session_cmd
        assert _exists(legacy_files + session_files) == [True] * 4
        assert not orphan.exists()
    finally:
        model.close()


def test_close_session_sweeps_after_the_session_is_gone(tmp_path):
    model = _plain_model(tmp_path)
    try:
        sid = model.get_active_session_id()
        cmd, files = _file_cmd(model)
        model.command_manager.record(cmd)
        seen: list[bool] = []
        real = model._sweep_history_files

        def spy(**kwargs):
            seen.append(sid in model._sessions_by_id)
            real(**kwargs)

        model._sweep_history_files = spy
        model.close_session(sid)
        assert seen and seen[-1] is False
        assert _exists(files) == [False, False]
    finally:
        model.close()


# ---- design test 9: a page cycle holds a refused candidate's live_ copy (Windows) -----------------------------------------
def test_a_page_cycle_holding_an_unreachable_live_copy_is_collected_and_the_copy_deleted(tmp_path):
    model = _plain_model(tmp_path)
    temp_root = Path(model.temp_dir.name)
    try:
        copy = model.private_temp_file("live")
        shutil.copyfile(tmp_path / "p.pdf", copy)
        gc.disable()
        try:
            doc = fitz.open(str(copy))
            holder: dict = {"page": doc[0]}
            holder["self"] = holder  # only the collector frees the page, and the page keeps the file open
            del doc, holder
            if sys.platform == "win32":
                with pytest.raises(PermissionError):
                    os.unlink(copy)  # the precondition: Windows refuses while the cycle holds the handle
            model._sweep_history_files()
        finally:
            gc.enable()
        assert not copy.exists()
        assert model._retired_live_copies == []
    finally:
        model.close()
    assert not temp_root.exists() or not list(temp_root.glob("live_*"))


# ---- the hook: real managers only, never raises --------------------------------------------------------------------------
def test_scratch_managers_never_sweep_and_real_ones_do(tmp_path, monkeypatch):
    assert CommandManager.on_mutated is None and CommandManager().on_mutated is None
    model = _plain_model(tmp_path)
    try:
        calls: list[int] = []
        monkeypatch.setattr(model, "_sweep_history_files", lambda **kw: calls.append(1))
        cm = model.command_manager
        cmd = _plain_cmd(model)
        prepared = cm.prepare_record(cmd)
        assert calls == []  # the scratch manager of prepare_record has no hook
        assert prepared.undo[-1] is cmd
        cm.record(cmd)
        assert calls == [1]
        cm.mark_saved()
        assert calls == [1]  # the marker moves to a command the stack holds: nothing becomes unreachable
    finally:
        model.close()


class _Step(SnapshotCommand):
    """A legacy command that executes without a model (``execute`` returns what it is told)."""

    def __init__(self, result=None) -> None:
        snap = DocSnapshot.of(b"x", None, xref_epoch=1)
        super().__init__(SimpleNamespace(), "x", [1], snap, snap, "step")
        self.result = result

    def execute(self):
        return self.result


def test_execute_notifies_only_after_a_recorded_change_and_a_lease_record_waits():
    cm = CommandManager()
    calls: list[int] = []
    cm.on_mutated = lambda: calls.append(1)
    cm.execute(_Step(result=False))  # skipped: no stack change
    assert calls == []
    cm.execute(_Step())
    assert calls == [1]
    # under a lease the transaction may still take the record back (and with it the discarded redo stack): no sweep
    undone = _Step()
    cm._redo_stack.append(undone)
    lease = SimpleNamespace(undo_record=None, published=False)
    cm.record(_Step(), lease)
    assert cm._redo_stack == [] and calls == [1]
    lease.undo_record()
    assert cm._redo_stack == [undone]
    cm.record(_Step())
    assert calls == [1, 1]


def test_the_sweep_never_raises_into_the_caller(tmp_path, monkeypatch, caplog):
    model = _plain_model(tmp_path)
    try:
        def broken(*_a, **_k):
            raise OSError("listing failed")

        monkeypatch.setattr(os, "scandir", broken)
        with caplog.at_level(logging.WARNING, logger="model.pdf_model"):
            model.command_manager.record(_plain_cmd(model))
            model._sweep_history_files()
        assert len(model.command_manager._undo_stack) == 1
        assert any("history files" in r.getMessage() for r in caplog.records)
    finally:
        monkeypatch.undo()
        model.close()


def test_a_temp_dir_removed_underneath_is_nothing_to_sweep_not_a_warning(tmp_path, caplog):
    """A temp cleaner, or the interpreter's finalizer removing the folder before a model's ``__del__`` closes it."""
    model = _plain_model(tmp_path)
    try:
        root = Path(model.temp_dir.name)
        shutil.rmtree(root)
        with caplog.at_level(logging.DEBUG, logger="model.pdf_model"):
            model._sweep_history_files(collect=True)
        assert not [r for r in caplog.records if r.levelno >= logging.WARNING]
    finally:
        model.close()


def test_the_sweep_never_touches_a_tabs_own_file(tmp_path, monkeypatch):
    """After every legacy edit: no stat / resolve of the user's files (a tab on an unreachable share would block every
    edit); the open handles' copies are kept by NAME."""
    model = _plain_model(tmp_path, "a.pdf")
    try:
        model.save_as(str(tmp_path / "copy.pdf"))  # the handle now reads a private live_ copy
        live = model._model_temp_file_of(model.doc)
        _plain_model(tmp_path, "b.pdf", model)
        touched: list[object] = []

        def refuse(*args, **_kwargs):
            touched.append(args)
            raise AssertionError("the sweep looked at a handle's file on disk")

        monkeypatch.setattr(PDFModel, "_backing_file", staticmethod(refuse))
        monkeypatch.setattr(PDFModel, "_model_temp_file_of", refuse)
        orphan = _file(model)
        model._sweep_history_files(collect=True)
        assert touched == []
        assert not orphan.exists()
        assert live is not None and live.exists()
    finally:
        monkeypatch.undo()
        model.close()


def test_the_sweep_lists_the_directory_once(tmp_path, monkeypatch):
    model = _plain_model(tmp_path)
    try:
        real = os.scandir
        calls: list[object] = []

        def counting(path=None):
            calls.append(path)
            return real(path)

        monkeypatch.setattr(os, "scandir", counting)
        model._sweep_history_files()
        assert len(calls) == 1
    finally:
        monkeypatch.undo()
        model.close()


def test_a_closed_model_sweeps_nothing_and_does_not_raise():
    model = PDFModel()
    model.close()
    model._sweep_history_files()  # temp dir gone: a no-op
    bare = PDFModel.__new__(PDFModel)
    bare._sweep_history_files()  # no __init__: a no-op


# ---- D47 (1), the invariant: a sweep never deletes (a) a file an attempt still in progress wrote or opened, nor (b) a
# file a lease's pending-restore commands reach (``lease.undo_record`` would put them back on the live stacks) -------------
def test_a_sweep_fired_from_on_yield_keeps_the_running_attempts_live_copy(tmp_path, monkeypatch):
    from model.vector_paths import history

    monkeypatch.setattr(history, "HISTORY_YIELD_MS", 0)
    model, _ = _open(tmp_path)
    try:
        _delete(model)
        model.set_file_rung_latch(model.get_active_session_id(), True)  # the RAM boundary goes to a live_ copy
        seen: list[tuple[list[str], list[bool], list[str]]] = []

        def on_yield(_done: int, _total: int) -> None:
            live = [p for p in Path(model.temp_dir.name).iterdir() if p.name.startswith("live_")]
            model._sweep_history_files(collect=True)  # e.g. another tab's legacy edit during the pump
            seen.append(([p.name for p in live], [p.exists() for p in live], [p.name for p in model._retired_live_copies]))

        assert model.command_manager.undo(on_yield=on_yield)
        assert seen
        for names, exists, queued in seen:
            assert names and all(exists) and not set(names) & set(queued)  # never queued, never deleted
        published = model._model_temp_file_of(model.doc)
        assert published is not None and published.exists() and published.name in seen[0][0]
    finally:
        model.close()


def test_an_in_flight_attempt_file_survives_sweeps_until_it_is_released(tmp_path):
    model = _plain_model(tmp_path)
    try:
        hist = model.reserve_attempt_file("hist_before")
        part = hist.with_suffix(".part")
        part.write_bytes(b"%PDF-1.7 being written\n")
        hist.write_bytes(b"%PDF-1.7 written, not yet on a live stack\n")
        model.command_manager.record(_plain_cmd(model))  # a sweep (on_mutated)
        model._sweep_history_files(collect=True)
        assert _exists([hist, part]) == [True, True]
        model.release_attempt_file(hist, retire=True)  # a refused attempt: queued for the step entry's sweep
        model._sweep_retired_live_copies(collect=True)
        assert _exists([hist, part]) == [False, False]
        live = model.reserve_attempt_file("live")
        live.write_bytes(b"%PDF-1.7 copy\n")
        model.release_attempt_file(live, retire=False)  # published elsewhere or not: from now on reachability decides
        model._sweep_history_files(collect=True)
        assert not live.exists()  # nothing live names it
        assert model._retired_live_copies == []
    finally:
        model.close()


def test_a_sweep_during_a_lease_keeps_every_file_the_lease_may_restore(tmp_path):
    model = _plain_model(tmp_path)
    try:
        cm = model.command_manager
        evicted, evicted_files = _file_cmd(model)
        cm.record(evicted)  # sweeps: ``undone``'s files are made after it
        undone, undone_files = _file_cmd(model)
        cm._redo_stack.append(undone)
        cm.MAX_UNDO_STACK_SIZE = 1
        files = evicted_files + undone_files
        first, second = _plain_cmd(model), _plain_cmd(model)
        with pytest.raises(RuntimeError, match="abort"):
            with model.write_transaction("vector_test") as lease:
                cm.record(first, lease)  # evicts ``evicted`` and discards ``undone`` from the live stacks
                assert cm._undo_stack == [first] and cm._redo_stack == []
                model._sweep_history_files(collect=True)  # any sweep while the lease may still take the record back
                assert _exists(files) == [True] * 4
                raise RuntimeError("abort")
        assert cm._undo_stack == [evicted] and cm._redo_stack == [undone]  # taken back, files intact
        model._sweep_history_files(collect=True)
        assert _exists(files) == [True] * 4
        with model.write_transaction("vector_test") as lease:
            cm.record(second, lease)  # published this time
            model._sweep_history_files(collect=True)
            assert _exists(files) == [True] * 4
        model._sweep_history_files(collect=True)  # the first sweep after the release takes them
        assert _exists(files) == [False] * 4
    finally:
        model.close()


# ---- the callers of the one chokepoint (design 2.2) ----------------------------------------------------------------------
class _Refs(ast.NodeVisitor):
    def __init__(self, attr: str) -> None:
        self.attr, self.stack, self.found = attr, [], set()

    def _enter(self, node, name):
        self.stack.append(name)
        self.generic_visit(node)
        self.stack.pop()

    def visit_ClassDef(self, node):
        self._enter(node, node.name)

    def visit_FunctionDef(self, node):
        self._enter(node, node.name)

    def visit_Attribute(self, node):
        if node.attr == self.attr and isinstance(node.ctx, ast.Load):
            self.found.add(".".join(self.stack))
        self.generic_visit(node)


def _references(rel: str, attr: str) -> set[str]:
    scan = _Refs(attr)
    scan.visit(ast.parse((REPO_ROOT / rel).read_text(encoding="utf-8-sig")))
    return scan.found


def test_the_sweep_has_exactly_the_listed_callers():
    assert _references("model/pdf_model.py", "_sweep_history_files") == {
        "PDFModel.command_manager",  # the getter binds the hook, the setter sweeps the replaced history
        "PDFModel.close_session",
        "PDFModel.close",
        "PDFModel._publish_candidate",
    }
    for rel in ("model/edit_commands.py", "controller/pdf_controller.py", "model/vector_paths/history.py",
                "model/vector_paths/commit.py"):
        assert _references(rel, "_sweep_history_files") == set(), rel
    assert _references("model/edit_commands.py", "_notify_mutated") == {
        "CommandManager.execute",
        "CommandManager.record",
        "CommandManager._step",
        "CommandManager.clear",
    }
    assert _references("model/edit_commands.py", "on_mutated") == {"CommandManager._notify_mutated"}
