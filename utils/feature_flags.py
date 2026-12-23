"""Switches a user can set in the environment to turn a feature off."""

from __future__ import annotations

import os
from collections.abc import Mapping

VECTOR_EDIT_ENV = "PDF_EDITOR_VECTOR_EDIT"
_OFF = frozenset({"0", "off", "false", "no"})


def vector_edit_enabled(environ: Mapping[str, str] | None = None) -> bool:
    """Vector-path selection and delete (card B7).  On by default since 2026-12-23 (OA-20261223-02 = A, contract
    plans/vector-delete-ui-acceptance.md); ``PDF_EDITOR_VECTOR_EDIT=0`` (or off / false / no) turns it off."""
    value = (os.environ if environ is None else environ).get(VECTOR_EDIT_ENV, "")
    return value.strip().lower() not in _OFF
