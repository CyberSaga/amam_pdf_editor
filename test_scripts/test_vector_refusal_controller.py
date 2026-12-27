"""B7 drafts 6b step (vii) (plans/b7-drafts-6b-design.md rev 3, 2.8 and section 4 "Controller (Qt, B-12)"): the
controller side of the storage ladder's refusal codes, through the REAL model path.

The faults are injected at the model's own seams (``commit_state.digest_table``, ``doc_bytes._save_to_path``,
``doc_bytes.write_private_bytes``, a removed ``hist_`` file), so ``commit._refuse`` / ``KEEPS_SELECTION``,
``vector_paths.history`` and the controller's toast all run for real; only the enum pin stubs the model's answer.
The sentences are imported from ``controller.object_op_refusals``, never written here: their wording is the owner's
item U-6b-1 and may change without breaking these tests.  A real window (main.run); Qt waits are sleep +
processEvents (D20)."""

from __future__ import annotations

import errno
import logging
import sys
import time
from pathlib import Path

import fitz
import pytest
from PySide6.QtCore import QEvent, QPointF, Qt
from PySide6.QtGui import QKeyEvent
from PySide6.QtTest import QTest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import main  # noqa: E402
from controller import pdf_controller as controller_module  # noqa: E402
from controller.object_op_refusals import REASON_SENTENCES, history_refusal_sentence, vector_refusal_sentence  # noqa: E402
from controller.vector_edit_coordinator import VectorEditCoordinator  # noqa: E402
from model import doc_bytes  # noqa: E402
from model.object_op_refusal import ObjectOpRefusal, ObjectOpRefused  # noqa: E402
from model.vector_paths import commit_state as cs  # noqa: E402
from model.vector_paths import history  # noqa: E402

BODY = b"0 0 0 RG 1 w 20 370 m 120 370 l S 1 0 0 rg 150 160 40 40 re f"
SQUARE = fitz.Point(170, 220)  # the filled square, visual (top-left origin) page coordinates
LINE = fitz.Point(70, 30)
SQUARE_OP = b"150 160 40 40 re f"
LINE_OP = b"20 370 m 120 370 l S"
OOM_TEXT = "realloc (43046721 bytes) failed"
GENERIC = REASON_SENTENCES[ObjectOpRefusal.OPERATION_FAILED]


def _oom() -> BaseException:
    return fitz.mupdf.FzErrorSystem(OOM_TEXT)  # probe P-1: MuPDF's native allocation failure


def _full() -> OSError:
    return OSError(errno.ENOSPC, "No space left on device")


def _make_pdf(path: Path, *, objstm: bool = False) -> str:
    """``objstm``: the page dictionary and its resources sit in an object stream (D60: a MuPDF write of the live handle
    moves their xref entries o -> n)."""
    doc = fitz.open()
    page = doc.new_page(width=300, height=400)
    page.insert_text((5, 5), " ")
    doc.update_stream(page.get_contents()[0], BODY)
    doc.save(path, use_objstms=1 if objstm else 0)
    doc.close()
    return str(path)


def _pump(qapp, seconds: float = 0.2) -> None:
    for _ in range(max(1, round(seconds / 0.005))):  # counted ticks: a pump length, not a wall-clock bound
        qapp.processEvents()
        time.sleep(0.005)


def _wait(qapp, predicate, seconds: float = 6.0) -> bool:
    for _ in range(max(1, round(seconds / 0.01))):  # counted ticks: stretches under CPU load, never shortens
        qapp.processEvents()
        if predicate():
            return True
        time.sleep(0.01)
    return predicate()


def _start(qapp, monkeypatch, tmp_path, *, objstm: bool = False):
    """``objstm``: the shipping render mode (``process``): its child renders an unedited saved file from the file, so
    nothing serializes the live handle before the click.  ``thread`` mode renders from a snapshot of the live handle at
    the first paint, which moves the object-stream entries before any selection exists (D60)."""
    monkeypatch.setenv("PDF_EDITOR_RENDER_WORKER", "process" if objstm else "thread")
    monkeypatch.setenv("PDF_EDITOR_VECTOR_EDIT", "1")
    startup = main.run(argv=[_make_pdf(tmp_path / "a.pdf", objstm=objstm)], start_event_loop=False)
    controller, view, model = startup["controller"], startup["view"], startup["model"]
    view.show()
    _pump(qapp)
    controller._vector_edit_coordinator = VectorEditCoordinator(controller, in_process=True)  # no child process
    errors: list = []
    monkeypatch.setattr(controller_module, "show_error", lambda *a, **k: errors.append(a))
    toasts: list[str] = []
    monkeypatch.setattr(view, "_show_toast", lambda message, *a, **k: toasts.append(str(message)))
    return controller, view, model, errors, toasts


def _close(view, model, qapp, controller=None) -> None:
    model.command_manager.mark_saved()
    model.edit_count = 0
    model.secure_save_required = False
    view.close()
    # past the refresh's 180 ms viewport-anchor timer (pdf_controller), or it fires in the next test on a deleted scene
    _pump(qapp, 0.3)
    pool = getattr(controller, "_render_client", None)
    try:
        qapp.setStyleSheet("")
        from test_scripts.qt_teardown import destroy_closed_view

        destroy_closed_view(view)  # close() only hides it (12-09 suite audit)
    finally:
        if pool is not None:  # process render mode: stop the child, so its ledger lease is free for the next window
            pool.shutdown()
            assert _wait(qapp, lambda: not pool.has_live_processes, 30.0)


def _mgr(view):
    return view._ensure_vector_selection_manager()


def _click_visual(qapp, view, point: fitz.Point) -> None:
    scene = view._doc_rect_to_scene_rect(0, fitz.Rect(point.x, point.y, point.x + 1, point.y + 1)).center()
    pos = view.graphics_view.mapFromScene(QPointF(scene))
    QTest.mouseClick(view.graphics_view.viewport(), Qt.LeftButton, Qt.NoModifier, pos)
    qapp.processEvents()


def _stream(model) -> bytes:
    return b"".join(model.doc.xref_stream(x) for x in model.doc[0].get_contents())


def _select(qapp, view, point: fitz.Point) -> int:
    view.set_mode("vector")
    _mgr(view).clear()
    _click_visual(qapp, view, point)
    assert _wait(qapp, lambda: _mgr(view)._displayed_token() is not None)
    return _mgr(view).token


def _press_delete(view) -> QKeyEvent:
    event = QKeyEvent(QEvent.KeyPress, Qt.Key_Delete, Qt.NoModifier)
    view.keyPressEvent(event)
    return event


def _fail(monkeypatch, owner, name: str, exc_factory, times: int | None = None) -> list[int]:
    """``owner.name`` raises ``exc_factory()`` on its first ``times`` calls (``None``: every call), then runs the real
    one.  Restore by setting the real function again: ``monkeypatch.undo()`` would also drop the window's env."""
    calls: list[int] = []
    real = getattr(owner, name)

    def flaky(*args, **kwargs):
        calls.append(1)
        if times is None or len(calls) <= times:
            raise exc_factory()
        return real(*args, **kwargs)

    monkeypatch.setattr(owner, name, flaky)
    return calls


# the real seams, for a restore inside a test (``monkeypatch.undo()`` would also drop the window's env)
_REAL = {
    (cs, "digest_table"): cs.digest_table,
    (doc_bytes, "_save_to_path"): doc_bytes._save_to_path,
    (doc_bytes, "copy_private_file"): doc_bytes.copy_private_file,
}


def _objstm_deps(model, page: int = 1) -> list[tuple[str, str]]:
    """(stored entry type, live entry type) of every object-stream dependency of the page's stored ExtGState capture."""
    pdf = fitz.mupdf.pdf_document_from_fz_document(model.doc.this)
    out = []
    for record in model._vector_capture_cache()[page][2].deps.objects:
        if record[2] == "o":
            entry = fitz.mupdf.ll_pdf_get_xref_entry_no_change(pdf.m_internal, record[0])
            out.append(("o", str(entry.type)))
    return out


def _restore(monkeypatch, owner, name: str) -> None:
    monkeypatch.setattr(owner, name, _REAL[(owner, name)])


def _count(monkeypatch, obj, name: str) -> list:
    calls: list = []
    real = getattr(obj, name)

    def spy(*a, **k):
        calls.append(a)
        return real(*a, **k)

    monkeypatch.setattr(obj, name, spy)
    return calls


def _spy_candidates(monkeypatch) -> list:
    """Every history ``candidate_from`` call: None for a RAM open, the ``live_`` path for a FILE-rung open."""
    calls: list = []
    real = history.candidate_from

    def spy(model, revision, **kwargs):
        calls.append(kwargs.get("live_path"))
        return real(model, revision, **kwargs)

    monkeypatch.setattr(history, "candidate_from", spy)
    return calls


def _assert_nothing_drawn_and_actions(view, model, *, can_undo: bool, can_redo: bool) -> None:
    assert _mgr(view)._displayed_token() is None and model.live_vector_selection_token() is None
    assert _mgr(view).delete_pressed() is False  # Del has nothing to act on
    assert view._action_undo.isEnabled() is can_undo and view._action_redo.isEnabled() is can_redo


# ---- (1) a delete refused for memory or disk keeps the selection drawn; an unclassified failure clears it --------------
@pytest.mark.parametrize("objstm", [False, True], ids=["plain", "objstm"])
@pytest.mark.parametrize("case", ["memory_file_refused", "memory_on_file", "disk_full"])
def test_a_storage_refused_delete_keeps_the_selection_drawn_says_why_and_del_retries_it(
    qapp, monkeypatch, tmp_path, case, objstm,
):
    """Two MEMORY paths: FILE refused (tainted) ends in ``_run`` after the RAM rung; an allocation failure ON the FILE
    rung (latched) is a draft refusal that goes through ``commit._refuse`` / ``KEEPS_SELECTION``.

    ``objstm`` (D60): every fault lands AFTER the before-image serialized the live handle, which moves the page's
    object-stream entries o -> n; the retry must still plan (the layout-only drift is not a stale selection).  The
    disk-full cell therefore faults at the draft's copy (``copy_private_file``), after ``save_private`` wrote."""
    controller, view, model, errors, toasts = _start(qapp, monkeypatch, tmp_path, objstm=objstm)
    try:
        sid = model.get_active_session_id()
        token = _select(qapp, view, SQUARE)  # the fault goes in after the click: the click path is not under test
        if objstm:  # the stored capture was taken before any move: it still reads object-stream entries
            assert _objstm_deps(model) and all(live == "o" for _, live in _objstm_deps(model))
        if case.startswith("memory"):
            if case == "memory_file_refused":
                model.note_encrypted_content()  # FILE refused (tainted): the RAM rung's allocation failure is final
            else:
                model.set_file_rung_latch(sid, True)  # straight to FILE, which runs out of memory too
            owner, name = cs, "digest_table"
            calls = _fail(monkeypatch, owner, name, _oom)
            reason = ObjectOpRefusal.VECTOR_MEMORY
        else:
            model.set_file_rung_latch(sid, True)  # straight to FILE, where the before-image write meets a full disk
            owner, name = (doc_bytes, "copy_private_file") if objstm else (doc_bytes, "_save_to_path")
            calls = _fail(monkeypatch, owner, name, _full)
            reason = ObjectOpRefusal.VECTOR_DISK_FULL
        before = _stream(model)
        toasts.clear()
        assert _press_delete(view).isAccepted()
        assert _wait(qapp, lambda: toasts)
        assert calls  # the fault was reached on the real path
        if objstm:  # the fault came after a MuPDF write of the live handle: the layout moved
            assert _objstm_deps(model) and all(live == "n" for _, live in _objstm_deps(model))
        assert model.last_object_op_refusal is not None and model.last_object_op_refusal.reason == reason
        assert toasts == [REASON_SENTENCES[reason]]
        assert model.live_vector_selection_token() == token  # KEEPS_SELECTION: the model kept it...
        assert _mgr(view)._displayed_token() == token  # ...and the view keeps it drawn
        assert _stream(model) == before and model.command_manager.undo_count == 0 and errors == []
        if case == "disk_full":
            assert not model.file_rung_latched(sid)  # a storage failure clears the latch: RAM first again
        elif case == "memory_on_file":
            assert model.file_rung_latched(sid)  # only a storage failure clears it
        _restore(monkeypatch, owner, name)
        toasts.clear()
        assert _press_delete(view).isAccepted()  # retry = press Del again on the drawn selection
        assert _wait(qapp, lambda: SQUARE_OP not in _stream(model)), (model.last_object_op_refusal, toasts)
        assert LINE_OP in _stream(model) and model.command_manager.undo_count == 1
        assert toasts == ["已刪除 1 個向量物件｜Ctrl+Z 復原"] and errors == []
        assert view._vector_progress.isHidden()
        _assert_nothing_drawn_and_actions(view, model, can_undo=True, can_redo=False)
    finally:
        _close(view, model, qapp, controller)


def test_an_unclassified_delete_failure_clears_the_selection_and_says_the_generic_sentence(qapp, monkeypatch, tmp_path):
    """Only the memory and disk codes keep the selection: any other failure in the draft still clears it, in the model
    and on screen, and the toast is the generic sentence (no storage wording)."""
    controller, view, model, errors, toasts = _start(qapp, monkeypatch, tmp_path)
    try:
        token = _select(qapp, view, SQUARE)
        assert model.live_vector_selection_token() == token
        calls = _fail(monkeypatch, cs, "digest_table", lambda: RuntimeError("an unclassified failure"))
        before = _stream(model)
        toasts.clear()
        assert _press_delete(view).isAccepted()
        assert _wait(qapp, lambda: toasts)
        assert calls
        assert model.last_object_op_refusal is not None
        assert model.last_object_op_refusal.reason == ObjectOpRefusal.OPERATION_FAILED
        assert toasts == [GENERIC]
        _assert_nothing_drawn_and_actions(view, model, can_undo=False, can_redo=False)
        assert _stream(model) == before and model.command_manager.undo_count == 0 and errors == []
    finally:
        _close(view, model, qapp)


# ---- (2) a refused Undo/Redo says its sentence in the step's wording and leaves the history ------------------------------
_HISTORY_REASONS = {
    "disk": ObjectOpRefusal.VECTOR_HISTORY_DISK,
    "memory": ObjectOpRefusal.VECTOR_HISTORY_MEMORY,
    "unreadable": ObjectOpRefusal.VECTOR_HISTORY_UNREADABLE,
}


@pytest.mark.parametrize("direction", ["undo", "redo"])
@pytest.mark.parametrize("case", list(_HISTORY_REASONS))
def test_a_refused_history_step_says_its_sentence_in_the_steps_wording_and_leaves_the_history(
    qapp, monkeypatch, tmp_path, case, direction,
):
    controller, view, model, errors, toasts = _start(qapp, monkeypatch, tmp_path)
    try:
        sid = model.get_active_session_id()
        cm = model.command_manager
        if case == "unreadable":
            model.set_file_rung_latch(sid, True)  # the delete stores its boundaries as hist_ files
        _select(qapp, view, SQUARE)
        assert _press_delete(view).isAccepted()
        assert _wait(qapp, lambda: SQUARE_OP not in _stream(model))
        cmd = cm._undo_stack[-1]
        if direction == "redo":
            controller.undo()
            _pump(qapp, 0.2)
            assert SQUARE_OP in _stream(model) and cm._redo_stack[-1] is cmd
        stack = cm._undo_stack if direction == "undo" else cm._redo_stack
        counts = (cm.undo_count, cm.redo_count)
        reason = _HISTORY_REASONS[case]
        if case == "disk":
            model.set_file_rung_latch(sid, True)  # straight to FILE, whose write of the draft's copy meets a full disk
            calls = _fail(monkeypatch, doc_bytes, "write_private_bytes", _full)
        elif case == "memory":
            model.note_encrypted_content()  # FILE refused: the RAM rung's allocation failure is final
            calls = _fail(monkeypatch, cs, "digest_table", _oom, times=1)
        else:
            from model.edit_commands import FileRevision

            boundaries = cmd.stored_boundaries()  # (before, after) through the API, no boundary attribute read
            assert all(isinstance(b, FileRevision) for b in boundaries)
            target = Path(boundaries[0 if direction == "undo" else 1].file_path)
            assert target.exists()
            target.unlink()  # the stored step is gone from the temp dir
            calls = [1]
        refreshes = _count(monkeypatch, controller, "_refresh_after_command")
        before = _stream(model)
        toasts.clear()
        getattr(controller, direction)()
        _pump(qapp, 0.1)
        sentence = history_refusal_sentence(reason, direction)
        assert calls
        assert toasts == [sentence]
        assert sentence.strip() and sentence != GENERIC
        assert (cm.undo_count, cm.redo_count) == counts and stack[-1] is cmd  # the step stays where it was
        assert _stream(model) == before and refreshes == [] and errors == []
        assert view._action_undo.isEnabled() is cm.can_undo() and view._action_redo.isEnabled() is cm.can_redo()
        other = history_refusal_sentence(reason, "redo" if direction == "undo" else "undo")
        if case == "memory":
            assert other == sentence  # the memory sentence names no direction
        else:
            assert other != sentence  # the undo/redo wording swap
        if case == "disk":
            assert not model.file_rung_latched(sid)
    finally:
        _close(view, model, qapp)


# ---- (3) every refusal code reaches the user as its own sentence -------------------------------------------------------
def test_every_refusal_code_reaches_the_user_as_its_own_sentence(qapp, monkeypatch, tmp_path, caplog):
    """The enum pin through the controller: for every ``ObjectOpRefusal`` a refused delete toasts that code's sentence,
    never the controller's generic fallback (it would log "refused without a known reason"), and no code but
    OPERATION_FAILED says the generic sentence; the history sentence of every code is non-empty in both directions."""
    controller, view, model, errors, toasts = _start(qapp, monkeypatch, tmp_path)
    try:
        token = _select(qapp, view, SQUARE)
        current: list[ObjectOpRefusal] = []

        def refused(plan, token_, **_kw):
            model.last_object_op_refusal = ObjectOpRefused(current[-1])
            return None  # nothing published; the stub leaves the model's selection alone

        monkeypatch.setattr(model, "record_vector_delete", refused)
        caplog.set_level(logging.WARNING, logger=controller_module.logger.name)
        shown: dict[ObjectOpRefusal, list[str]] = {}
        for code in ObjectOpRefusal:
            current.append(code)
            toasts.clear()
            controller._on_vector_delete(token)
            shown[code] = list(toasts)
        assert "without a known reason" not in caplog.text
        assert list(shown) == list(ObjectOpRefusal)
        for code, got in shown.items():
            assert code in REASON_SENTENCES, code
            assert got == [REASON_SENTENCES[code]], code
            assert got[0].strip(), code
            if code is not ObjectOpRefusal.OPERATION_FAILED:
                assert got[0] != GENERIC, code
        for code in ObjectOpRefusal:
            for direction in ("undo", "redo"):
                sentence = history_refusal_sentence(code, direction)
                assert sentence.strip(), (code, direction)
                assert code is ObjectOpRefusal.OPERATION_FAILED or sentence != GENERIC, (code, direction)
            assert history_refusal_sentence(code, "undo") == REASON_SENTENCES[code]  # no fallback to the generic text
        assert errors == []
    finally:
        _close(view, model, qapp)


def test_a_move_refused_by_the_model_toasts_the_move_wording(qapp, monkeypatch, tmp_path):
    monkeypatch.setenv("PDF_EDITOR_VECTOR_MOVE", "1")
    controller, view, model, errors, toasts = _start(qapp, monkeypatch, tmp_path)
    try:
        token = _select(qapp, view, SQUARE)

        def refused(plan, token_, **_kw):
            model.last_object_op_refusal = ObjectOpRefused(ObjectOpRefusal.VECTOR_MEMORY)
            return None

        monkeypatch.setattr(model, "plan_vector_move", lambda *_a: object())
        monkeypatch.setattr(model, "record_vector_delete", refused)
        toasts.clear()
        controller._on_vector_move(token, 10.0, 0.0)
        assert toasts == [vector_refusal_sentence(ObjectOpRefusal.VECTOR_MEMORY, moving=True)]
        assert "沒有移動" in toasts[0] and errors == []
    finally:
        _close(view, model, qapp)


def test_the_sentences_are_the_contracts_word_for_word():
    """The other tests import the table, so a changed sentence would pass them (verification review, item 9).  These are
    the sentences of plans/vector-delete-ui-acceptance.md and OA-20261220-01."""
    r = ObjectOpRefusal
    assert REASON_SENTENCES[r.VECTOR_PAGE_UNSUPPORTED] == "這一頁或這份文件目前無法用這種方式編輯向量線條。"
    assert REASON_SENTENCES[r.VECTOR_MEMORY] == "記憶體不足，選取的線條沒有刪除，選取仍保留，可以稍後再試一次。"
    assert REASON_SENTENCES[r.VECTOR_DISK_FULL] == (
        "暫存空間不足或無法寫入，選取的線條沒有刪除；選取仍保留，釋出磁碟空間後可以再試一次。"
    )
    for direction, verb in (("undo", "復原"), ("redo", "重做")):
        said = {code: history_refusal_sentence(code, direction) for code in r}
        assert said[r.VECTOR_HISTORY_MISMATCH] == f"無法{verb}這一步：保存的{verb}資料檢查不一致，文件沒有變更。"
        assert said[r.VECTOR_HISTORY_UNREADABLE] == f"無法{verb}這一步：保存的{verb}資料無法開啟，文件沒有變更。"
        assert said[r.VECTOR_HISTORY_DISK] == f"無法{verb}這一步：暫存空間不足或無法寫入，文件沒有變更。"
        assert said[r.VECTOR_HISTORY_STALE] == "文件剛有變動，這一步沒有執行，請再按一次。"
        assert said[r.VECTOR_HISTORY_MEMORY] == "記憶體不足，這一步沒有執行，文件沒有變更。"


def test_a_refused_move_says_it_did_not_move():
    r = ObjectOpRefusal
    assert vector_refusal_sentence(r.VECTOR_MEMORY, moving=True) == "記憶體不足，選取的線條沒有移動，選取仍保留，可以稍後再試一次。"
    assert vector_refusal_sentence(r.VECTOR_DISK_FULL, moving=True) == (
        "暫存空間不足或無法寫入，選取的線條沒有移動；選取仍保留，釋出磁碟空間後可以再試一次。"
    )
    for code in r:
        assert vector_refusal_sentence(code, moving=False) == REASON_SENTENCES[code], code
        assert "沒有刪除" not in vector_refusal_sentence(code, moving=True), code


# ---- (4) end to end: a FILE-rung delete, then Undo and Redo, through the controller ------------------------------------
@pytest.mark.parametrize("entry", ["latched", "restart"])
def test_a_file_rung_delete_then_undo_and_redo_through_the_controller(qapp, monkeypatch, tmp_path, entry):
    from model.edit_commands import FileRevision

    controller, view, model, errors, toasts = _start(qapp, monkeypatch, tmp_path)
    try:
        sid = model.get_active_session_id()
        cm = model.command_manager
        _select(qapp, view, SQUARE)
        if entry == "latched":
            model.set_file_rung_latch(sid, True)
        else:
            _fail(monkeypatch, cs, "digest_table", _oom, times=1)  # the RAM rung runs out of memory once: restart
        toasts.clear()
        assert _press_delete(view).isAccepted()
        assert _wait(qapp, lambda: SQUARE_OP not in _stream(model))
        assert LINE_OP in _stream(model) and cm.undo_count == 1 and cm.redo_count == 0
        cmd = cm._undo_stack[-1]
        boundaries = cmd.stored_boundaries()
        assert len(boundaries) == 2 and all(isinstance(b, FileRevision) for b in boundaries)
        files = [Path(b.file_path) for b in boundaries]
        assert all(f.exists() and f.name.startswith("hist_") for f in files)
        copy = model._model_temp_file_of(model.doc)
        assert copy is not None and copy.name.startswith("live_")  # the published handle is the draft's own copy
        assert model.file_rung_latched(sid)  # sticky until the tab closes
        assert model.verify_vector_digest(cmd.vector_digest_after)
        _assert_nothing_drawn_and_actions(view, model, can_undo=True, can_redo=False)
        opens = _spy_candidates(monkeypatch)
        controller.undo()
        _pump(qapp, 0.3)
        assert SQUARE_OP in _stream(model) and LINE_OP in _stream(model)
        assert (cm.undo_count, cm.redo_count) == (0, 1) and cm._redo_stack[-1] is cmd
        assert len(opens) == 1 and opens[0] is not None  # latched: the step opened on FILE, RAM not tried
        assert model.verify_vector_digest(cmd.vector_digest_before)
        _assert_nothing_drawn_and_actions(view, model, can_undo=False, can_redo=True)
        controller.redo()
        _pump(qapp, 0.3)
        assert SQUARE_OP not in _stream(model) and LINE_OP in _stream(model)
        assert (cm.undo_count, cm.redo_count) == (1, 0)
        assert len(opens) == 2 and opens[1] is not None
        assert model.verify_vector_digest(cmd.vector_digest_after)
        _assert_nothing_drawn_and_actions(view, model, can_undo=True, can_redo=False)
        assert all(f.exists() for f in files)  # history files outlive the steps that read them
        assert toasts == ["已刪除 1 個向量物件｜Ctrl+Z 復原"] and errors == []
        _select(qapp, view, LINE)  # the next selection in the latched session deletes too
        assert _press_delete(view).isAccepted()
        assert _wait(qapp, lambda: LINE_OP not in _stream(model))
        assert cm.undo_count == 2 and errors == []
        assert toasts == ["已刪除 1 個向量物件｜Ctrl+Z 復原"] * 2
    finally:
        _close(view, model, qapp)
