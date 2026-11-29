"""Bounded snapshot of the page's ExtGState pen setters for vector scans."""

from __future__ import annotations

import json
import math
from collections.abc import Mapping
from types import MappingProxyType
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    import fitz


PenUpdate = tuple[float | None, int | None]
ExtGStateTable = Mapping[bytes, PenUpdate]
EMPTY_EXTGSTATE: ExtGStateTable = MappingProxyType({})
UNKNOWN_PEN = (math.nan, math.nan)

MAX_PAGE_HOPS = 8
MAX_INDIRECT_HOPS = 4
MAX_STATE_ENTRIES = 4096
MAX_NAME_BYTES = 127
MAX_TABLE_BYTES = 1 << 20

_NONNEGATIVE = frozenset({"LW", "SM", "FL"})
_BOOLEAN = frozenset({"OP", "op", "SA"})
_CAP_JOIN = frozenset({"LC", "LJ"})
_NAMES = {
    "Type": {"ExtGState"},
    "SMask": {"None"},
    "TR": {"Identity", "Default"},
    "TR2": {"Identity", "Default"},
}
_ALLOWED = _NONNEGATIVE | _BOOLEAN | _CAP_JOIN | _NAMES.keys() | {
    "ca", "CA", "BM", "AIS", "OPM", "RI", "ML",
}


class _OverBudget(Exception):
    """Discard the whole snapshot and scan the page with bytes only."""


def resolve_extgstate(doc: fitz.Document, page_xref: int) -> ExtGStateTable:
    """Copy the effective page resources into immutable, decoded-name pen updates."""
    from fitz import mupdf

    try:
        pdf = mupdf.pdf_document_from_fz_document(doc.this)
        return _Resolver(mupdf).resolve(mupdf.pdf_load_object(pdf, page_xref))
    except (_OverBudget, mupdf.FzErrorBase, RuntimeError, ValueError):
        return EMPTY_EXTGSTATE


class _Resolver:
    def __init__(self, mu: Any) -> None:
        self.mu = mu

    def _direct(self, obj: Any) -> Any:
        mu = self.mu
        seen: set[tuple[int, int]] = set()
        while mu.pdf_is_indirect(obj):
            ref = (mu.pdf_to_num(obj), mu.pdf_to_gen(obj))
            if ref in seen:
                return None
            if len(seen) == MAX_INDIRECT_HOPS:
                raise _OverBudget
            seen.add(ref)
            try:
                obj = mu.pdf_resolve_indirect(obj)
            except (mu.FzErrorBase, RuntimeError):
                return None
        return obj

    def _resources(self, page: Any) -> Any:
        mu = self.mu
        parents: set[tuple[int, int]] = set()
        for hop in range(MAX_PAGE_HOPS + 1):
            if not mu.pdf_is_dict(page):
                return None
            if hop:
                kind = self._direct(mu.pdf_dict_gets(page, "Type"))
                if kind is None or mu.pdf_to_name(kind) != "Pages":
                    return None
            resources = mu.pdf_dict_gets(page, "Resources")
            if mu.pdf_is_indirect(resources) or not mu.pdf_is_null(resources):
                return self._direct(resources)
            parent = mu.pdf_dict_gets(page, "Parent")
            if not mu.pdf_is_indirect(parent):
                return None
            ref = (mu.pdf_to_num(parent), mu.pdf_to_gen(parent))
            if ref in parents:
                return None
            if hop == MAX_PAGE_HOPS:
                raise _OverBudget
            parents.add(ref)
            page = self._direct(parent)
        return None

    def resolve(self, page: Any) -> ExtGStateTable:
        mu = self.mu
        resources = self._resources(page)
        if resources is None or not mu.pdf_is_dict(resources):
            return EMPTY_EXTGSTATE
        states = self._direct(mu.pdf_dict_gets(resources, "ExtGState"))
        if states is None or not mu.pdf_is_dict(states):
            return EMPTY_EXTGSTATE
        count = mu.pdf_dict_len(states)
        if count > MAX_STATE_ENTRIES:
            raise _OverBudget
        table: dict[bytes, PenUpdate] = {}
        seen: set[bytes] = set()
        size = 2  # brackets around the encoded list
        for i in range(count):
            key = mu.pdf_dict_get_key(states, i)
            if not mu.pdf_is_name(key):
                continue
            # SWIG's UTF-8 decoder uses surrogateescape for raw, non-UTF-8 name bytes.
            name = b"/" + mu.pdf_to_name(key).encode("utf-8", "surrogateescape")
            if len(name) - 1 > MAX_NAME_BYTES:
                raise _OverBudget
            if name in seen:
                table.pop(name, None)
                continue
            seen.add(name)
            update = self._state(self._direct(mu.pdf_dict_get_val(states, i)))
            if update is not None:
                row = (name.hex(), *update)
                size += bool(table) + len(json.dumps(row, separators=(",", ":")))
                if size > MAX_TABLE_BYTES:
                    raise _OverBudget
                table[name] = update
        return MappingProxyType(table) if table else EMPTY_EXTGSTATE

    def _state(self, obj: Any) -> PenUpdate | None:
        mu = self.mu
        if obj is None or not mu.pdf_is_dict(obj) or mu.pdf_dict_len(obj) > len(_ALLOWED):
            return None
        lw = lc = None
        seen: set[str] = set()
        for i in range(mu.pdf_dict_len(obj)):
            key = mu.pdf_to_name(mu.pdf_dict_get_key(obj, i))
            if key in seen or key not in _ALLOWED:
                return None
            seen.add(key)
            value = self._direct(mu.pdf_dict_get_val(obj, i))
            if value is None or not self._valid(key, value):
                return None
            if key == "LW":
                lw = mu.pdf_to_real(value)
            elif key == "LC":
                lc = mu.pdf_to_int(value)
        return lw, lc

    def _valid(self, key: str, value: Any) -> bool:
        mu = self.mu
        if key in _NONNEGATIVE or key in {"ca", "CA", "ML"}:
            if not mu.pdf_is_number(value):
                return False
            number = mu.pdf_to_real(value)
            if not math.isfinite(number):
                return False
            if key == "CA":
                return 0 < number <= 1
            if key == "ca":
                return 0 <= number <= 1
            return number >= (1 if key == "ML" else 0)
        if key in _CAP_JOIN or key == "OPM":
            return mu.pdf_is_int(value) and 0 <= mu.pdf_to_int(value) <= (1 if key == "OPM" else 2)
        if key in _BOOLEAN or key == "AIS":
            return mu.pdf_is_bool(value) and (key != "AIS" or not mu.pdf_to_bool(value))
        if key == "BM":
            if mu.pdf_is_array(value):
                value = self._direct(mu.pdf_array_get(value, 0))
            return value is not None and mu.pdf_is_name(value) and mu.pdf_to_name(value) in {"Normal", "Compatible"}
        return mu.pdf_is_name(value) and (key == "RI" or mu.pdf_to_name(value) in _NAMES[key])
