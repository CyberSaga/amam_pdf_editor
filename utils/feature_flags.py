"""Switches a user can set in the environment to turn a feature on or off."""

from __future__ import annotations

import os
from collections.abc import Mapping

VECTOR_EDIT_ENV = "PDF_EDITOR_VECTOR_EDIT"
VECTOR_MOVE_ENV = "PDF_EDITOR_VECTOR_MOVE"
REGION_FIRST_ENV = "PDF_EDITOR_REGION_FIRST"
_OFF = frozenset({"0", "off", "false", "no"})
_ON = frozenset({"1", "on", "true", "yes"})


def vector_edit_enabled(environ: Mapping[str, str] | None = None) -> bool:
    """Vector-path selection and delete (card B7).  On by default since 2026-12-23 (OA-20261223-02 = A, contract
    plans/vector-delete-ui-acceptance.md); ``PDF_EDITOR_VECTOR_EDIT=0`` (or off / false / no) turns it off."""
    value = (os.environ if environ is None else environ).get(VECTOR_EDIT_ENV, "")
    return value.strip().lower() not in _OFF


def vector_move_enabled(environ: Mapping[str, str] | None = None) -> bool:
    """Dragging a vector selection to another place (lane A5).  Off by default: the owner has approved the delete, not the
    move.  ``PDF_EDITOR_VECTOR_MOVE=1`` (or on / true / yes) turns it on while vector editing itself is on."""
    value = (os.environ if environ is None else environ).get(VECTOR_MOVE_ENV, "")
    return value.strip().lower() in _ON and vector_edit_enabled(environ)


def region_first_enabled(environ: Mapping[str, str] | None = None) -> bool:
    """Show the visible part of a large page before the full page is done (plans/u3-region-first-design.md).  Off by
    default; ``PDF_EDITOR_REGION_FIRST=1`` (or on / true / yes) turns it on."""
    value = (os.environ if environ is None else environ).get(REGION_FIRST_ENV, "")
    return value.strip().lower() in _ON
