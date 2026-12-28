"""Watermark changes in the undo history.  Model layer: no Qt.

A watermark is not in the document while it is open: the tool keeps a list, draws it over the pages and bakes it into
what a save writes.  A whole-document snapshot therefore holds no watermark (it carries only the page ids the list is
keyed by), and restoring one leaves the list alone.  So a change of the list gets a record of its own, which holds the
list and no document bytes.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Any, TypeVar

from model.edit_commands import EditCommand

if TYPE_CHECKING:
    from model.pdf_model import PDFModel
    from model.tools.watermark_tool import WatermarkListState

T = TypeVar("T")


class WatermarkCommand(EditCommand):
    """One add, update or removal of a watermark.

    Undo and redo SWAP the live list with the stored one instead of installing a fixed before / after: a merge that
    uses the document twice adds the copied pages to the watermarks that cover them, and undoing the merge leaves those
    page ids with the entry.  Undo merge, undo add, redo add, redo merge finds them again only if the undo of the add
    kept the entry as it was then."""

    changes_watermarks = True  # the controller redraws every page and reloads the list

    def __init__(self, model: Any, session_id: str, before: WatermarkListState, description: str) -> None:
        self._model = model
        self._session_id = session_id
        self._other = before
        self._description = description

    @property
    def description(self) -> str:
        return self._description

    def _swap(self) -> None:
        tool = self._model.tools.watermark
        live = tool.capture_list_state(self._session_id)
        tool.restore_list_state(self._session_id, self._other)
        self._other = live

    def execute(self) -> None:
        self._swap()

    def undo(self) -> None:
        self._swap()


def record_change(model: PDFModel, description: str, change: Callable[[], T]) -> T:
    """Run ``change``, a call of one of the watermark tool's mutators, and record it as one undo step.

    All or nothing: when the change or the record raises, the list is what it was and the history has no step.  A
    change that changed nothing is not recorded."""
    session_id = model.get_active_session_id()
    if not session_id:
        return change()  # refuses by itself
    tool = model.tools.watermark
    with tool.change_for_history(session_id) as before:
        result = change()
        if tool.capture_list_state(session_id) != before:
            model.command_manager.record(WatermarkCommand(model, session_id, before, description))
    return result


__all__ = ["WatermarkCommand", "record_change"]
