"""D61 re-check (U1): a closed tab leaves nothing alive, on the application's own path.

D61 suspected that a closed session survives a vector delete.  D64 showed the reference was the mutation test's own
closure.  Here nothing but weak references is kept, over open -> select -> delete -> undo -> redo -> close, with a second
tab open so the model itself lives on.
"""
from __future__ import annotations

import gc
import weakref
from pathlib import Path

import pytest

from model.pdf_model import PDFModel
from test_scripts.test_vector_history_candidate import SQUARE, _delete, _open, _page_stream


class _DocumentLifetime:
    """A weak-referenceable marker owned only by the non-weak-referenceable PyMuPDF Document."""


def _use(model: PDFModel, refs: dict[str, weakref.ref], *, history: str) -> str:
    """Drive the tab; leave weak references only.  A function of its own, so its frame is gone when the caller looks."""
    command = _delete(model)
    if history != "delete":
        assert model.command_manager.undo() and SQUARE in _page_stream(model)
    if history == "redo":
        assert model.command_manager.redo() and SQUARE not in _page_stream(model)
    session = model._active_session()
    refs["session"] = weakref.ref(session)
    session.doc._u1_lifetime = _DocumentLifetime()
    refs["document"] = weakref.ref(session.doc._u1_lifetime)
    refs["command"] = weakref.ref(command)
    refs["history"] = weakref.ref(model.command_manager)
    refs["capture"] = weakref.ref(model.vector_page_source(1)[2])
    return model.get_active_session_id()


@pytest.mark.parametrize("history", ["delete", "undo", "redo"])
def test_a_closed_tab_releases_session_document_history_and_capture(tmp_path: Path, history: str) -> None:
    model, _path = _open(tmp_path, name="stays.pdf")
    try:
        _open(tmp_path, name="closes.pdf", model=model)
        refs: dict[str, weakref.ref] = {}
        session_id = _use(model, refs, history=history)
        assert all(ref() is not None for ref in refs.values()), "control: everything is alive while the tab is open"
        assert model.close_session(session_id)
        gc.collect()
        assert [name for name, ref in refs.items() if ref() is not None] == []
        assert len(model.session_ids) == 1
    finally:
        model.close()


def test_the_check_sees_a_reference_that_is_really_held(tmp_path: Path) -> None:
    """Control: one strong reference, as D61's mutation test held, and the closed session is reported alive."""
    model, _path = _open(tmp_path)
    try:
        refs: dict[str, weakref.ref] = {}
        session_id = _use(model, refs, history="delete")
        held = model._active_session()
        document = held.doc
        model.close_session(session_id)
        gc.collect()
        assert refs["session"]() is held
        assert refs["document"]() is document._u1_lifetime
    finally:
        model.close()
