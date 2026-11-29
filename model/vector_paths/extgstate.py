"""Bounded snapshot of the page's ExtGState pen setters for vector scans."""

from __future__ import annotations

import json
import math
from collections.abc import Mapping
from contextlib import contextmanager
from types import MappingProxyType
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    import fitz


# (/LW, /LC, /LJ, /ML) of one admitted state; None keeps the field the state does not set.
PenUpdate = tuple[float | None, int | None, int | None, float | None]
ExtGStateTable = Mapping[bytes, PenUpdate]
EMPTY_EXTGSTATE: ExtGStateTable = MappingProxyType({})
UNKNOWN_PEN = (math.nan, math.nan, math.nan, math.nan)  # an identity sentinel: scanners test it with ``is``

MAX_PAGE_HOPS = 8
MAX_INDIRECT_HOPS = 4
MAX_STATE_ENTRIES = 4096
MAX_NAME_BYTES = 127
MAX_TABLE_BYTES = 1 << 20
_MAX_SOURCE_DEPTH = 256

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
        return _Resolver(mupdf, pdf).resolve(mupdf.pdf_load_object(pdf, page_xref))
    except (_OverBudget, mupdf.FzErrorBase, RuntimeError, ValueError):
        return EMPTY_EXTGSTATE


class _Resolver:
    def __init__(self, mu: Any, pdf: Any) -> None:
        self.mu = mu
        self.pdf = pdf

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

    def _resources(self, page: Any) -> tuple[Any, tuple[str, ...]]:
        mu = self.mu
        parents: set[tuple[int, int]] = set()
        for hop in range(MAX_PAGE_HOPS + 1):
            if not mu.pdf_is_dict(page):
                return None, ()
            if hop:
                kind = self._direct(mu.pdf_dict_gets(page, "Type"))
                if kind is None or mu.pdf_to_name(kind) != "Pages":
                    return None, ()
            resources = mu.pdf_dict_gets(page, "Resources")
            if mu.pdf_is_indirect(resources) or not mu.pdf_is_null(resources):
                path = () if mu.pdf_is_indirect(resources) else ("Resources",)
                return self._direct(resources), path
            parent = mu.pdf_dict_gets(page, "Parent")
            if not mu.pdf_is_indirect(parent):
                return None, ()
            ref = (mu.pdf_to_num(parent), mu.pdf_to_gen(parent))
            if ref in parents:
                return None, ()
            if hop == MAX_PAGE_HOPS:
                raise _OverBudget
            parents.add(ref)
            page = self._direct(parent)
        return None, ()

    def resolve(self, page: Any) -> ExtGStateTable:
        mu = self.mu
        resources, path = self._resources(page)
        if resources is None or not mu.pdf_is_dict(resources):
            return EMPTY_EXTGSTATE
        ref = mu.pdf_dict_gets(resources, "ExtGState")
        states = self._direct(ref)
        if states is None or not mu.pdf_is_dict(states):
            return EMPTY_EXTGSTATE
        count = mu.pdf_dict_len(states)
        if count > MAX_STATE_ENTRIES:
            raise _OverBudget
        if not count:
            return EMPTY_EXTGSTATE
        path = () if mu.pdf_is_indirect(ref) else (*path, "ExtGState")
        holder = mu.pdf_obj_parent_num(states)
        ambiguous, repeated = self._duplicate_names(holder, path)
        table: dict[bytes, PenUpdate] = {}
        seen: set[bytes] = set()
        size = 2  # brackets around the encoded list
        for i in range(count):
            key = mu.pdf_dict_get_key(states, i)
            if not mu.pdf_is_name(key):
                continue
            # SWIG's UTF-8 decoder uses surrogateescape for raw, non-UTF-8 name bytes.
            decoded = mu.pdf_to_name(key)
            if decoded in ambiguous:
                continue
            name = b"/" + decoded.encode("utf-8", "surrogateescape")
            if len(name) - 1 > MAX_NAME_BYTES:
                raise _OverBudget
            if name in seen:
                table.pop(name, None)
                continue
            seen.add(name)
            raw = mu.pdf_dict_get_val(states, i)
            state = self._direct(raw)
            if state is None or not mu.pdf_is_dict(state):
                continue  # a malformed value (an indirect 42, a name): that state is unknown, its siblings stay
            if decoded in repeated or (
                state is not None and mu.pdf_is_indirect(raw)
                and self._duplicate_names(mu.pdf_obj_parent_num(state), ())[0]
            ):
                continue  # a key twice inside one state (/LW 4 /LW 16): the typed dictionary kept only one
            update = self._state(state)
            if update is not None:
                row = (name.hex(), *update)
                size += bool(table) + len(json.dumps(row, separators=(",", ":")))
                if size > MAX_TABLE_BYTES:
                    raise _OverBudget
                table[name] = update
        return MappingProxyType(table) if table else EMPTY_EXTGSTATE

    def _duplicate_names(self, holder: int, path: tuple[str, ...]) -> tuple[set[str], set[str]]:
        """(keys seen twice in the dictionary at ``path``, keys whose inline dictionary value repeats a key).

        The typed dictionary has already collapsed aliases such as /G1 and /G#31, and /LW 4 /LW 16."""
        mu, pdf = self.mu, self.pdf
        file = pdf.m_internal.file
        if file is None:
            return set(), set()  # a new document has only the current, in-memory dictionary
        entry = mu.ll_pdf_get_xref_entry_no_change(pdf.m_internal, holder)
        if entry is None or entry.type not in ("n", "o") or entry.ofs <= 0:
            # A rewritten holder in an opened PDF no longer has an xref
            # offset proving that it was free of duplicates.
            raise _OverBudget
        position = mu.ll_fz_tell(file)
        try:
            if entry.type == "n":
                with _source_window(mu, file, entry.ofs) as stream:
                    reader = _RawStateNames(mu, stream)
                    if reader.integer() != holder or reader.integer() != entry.gen:
                        raise ValueError("wrong ExtGState holder")
                    reader.expect(mu.PDF_TOK_OBJ)
                    return reader.names(path), reader.repeated
            container, ordinal = entry.ofs, entry.gen
            compressed = mu.pdf_load_object(pdf, container)
            first = mu.pdf_dict_gets(compressed, "First")
            if not mu.pdf_is_int(first) or not 0 <= mu.pdf_to_int64(first) < MAX_TABLE_BYTES:
                raise _OverBudget
            stream = mu.pdf_open_stream_number(pdf, container)
            with _source_window(mu, stream.m_internal, 0) as bounded:
                reader = _RawStateNames(mu, bounded)
                for _ in range(ordinal):
                    reader.integer()
                    reader.integer()
                number, offset = reader.integer(), reader.integer(advance=False)
                target = mu.pdf_to_int64(first) + offset
                if number != holder or offset < 0 or not mu.ll_fz_tell(bounded) <= target < MAX_TABLE_BYTES:
                    raise ValueError("bad ExtGState object stream offset")
                mu.ll_fz_seek(bounded, target, 0)
                reader = _RawStateNames(mu, bounded)
                return reader.names(path), reader.repeated
        finally:
            mu.ll_fz_seek(file, position, 0)

    def _state(self, obj: Any) -> PenUpdate | None:
        mu = self.mu
        if obj is None or not mu.pdf_is_dict(obj) or mu.pdf_dict_len(obj) > len(_ALLOWED):
            return None
        lw = lc = lj = ml = None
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
                lc = mu.pdf_to_int64(value)
            elif key == "LJ":
                lj = mu.pdf_to_int64(value)
            elif key == "ML":
                ml = mu.pdf_to_real(value)
        return lw, lc, lj, ml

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
            return mu.pdf_is_int(value) and 0 <= mu.pdf_to_int64(value) <= (1 if key == "OPM" else 2)
        if key in _BOOLEAN or key == "AIS":
            return mu.pdf_is_bool(value) and (key != "AIS" or not mu.pdf_to_bool(value))
        if key == "BM":
            if mu.pdf_is_array(value):
                value = self._direct(mu.pdf_array_get(value, 0))
            return value is not None and mu.pdf_is_name(value) and mu.pdf_to_name(value) in {"Normal", "Compatible"}
        return mu.pdf_is_name(value) and (key == "RI" or mu.pdf_to_name(value) in _NAMES[key])


@contextmanager
def _source_window(mu: Any, stream: Any, offset: int):
    """Lex at most the table byte budget from the corresponding xref source."""
    bounded = mu.ll_fz_open_null_filter(stream, MAX_TABLE_BYTES, offset)
    try:
        yield bounded
    finally:
        mu.ll_fz_drop_stream(bounded)


class _RawStateNames:
    """Use MuPDF's name lexer before its dictionary parser can merge the keys."""

    def __init__(self, mu: Any, stream: Any) -> None:
        self.mu = mu
        self.stream = stream
        self.lex = mu.PdfLexbuf(mu.PDF_LEXBUF_SMALL)
        self.repeated: set[str] = set()  # leaf keys whose inline dictionary repeats one of its own keys
        self._advance()

    def _advance(self) -> None:
        self.token = self.mu.ll_pdf_lex(self.stream, self.lex.m_internal)
        if self.token in (self.mu.PDF_TOK_EOF, self.mu.PDF_TOK_ERROR):
            raise ValueError("incomplete ExtGState source")

    def expect(self, token: int) -> None:
        if self.token != token:
            raise ValueError("unexpected token in ExtGState source")
        self._advance()

    def integer(self, *, advance: bool = True) -> int:
        if self.token != self.mu.PDF_TOK_INT:
            raise ValueError("expected integer in ExtGState source")
        value = self.lex.m_internal.i
        if advance:
            self._advance()
        return value

    def names(self, path: tuple[str, ...]) -> set[str]:
        mu = self.mu
        self.expect(mu.PDF_TOK_OPEN_DICT)
        found = False
        duplicates: set[str] = set()
        seen: set[str] = set()
        count = 0
        while self.token != mu.PDF_TOK_CLOSE_DICT:
            if self.token != mu.PDF_TOK_NAME:
                raise ValueError("expected dictionary key in ExtGState source")
            key = self.lex.m_internal.scratch
            if not path:
                count += 1
                if count > MAX_STATE_ENTRIES or self.lex.m_internal.len > MAX_NAME_BYTES:
                    raise _OverBudget
                if key in seen:
                    duplicates.add(key)
                seen.add(key)
            self._advance()
            if path and key == path[0]:
                if found:
                    raise ValueError("ambiguous ExtGState holder")
                found = True
                duplicates = self.names(path[1:])
                self._advance()  # nested dictionary's closing token
            elif not path and self.token == mu.PDF_TOK_OPEN_DICT:
                if self._keys_repeat():
                    self.repeated.add(key)
            else:
                self._skip_value()
        if path and not found:
            raise ValueError("missing ExtGState holder")
        return duplicates

    def _keys_repeat(self) -> bool:
        """Walk one inline dictionary (through its closing token); True when a key occurs twice."""
        mu = self.mu
        self.expect(mu.PDF_TOK_OPEN_DICT)
        seen: set[str] = set()
        repeat = False
        while self.token != mu.PDF_TOK_CLOSE_DICT:
            if self.token != mu.PDF_TOK_NAME:
                raise ValueError("expected dictionary key in ExtGState source")
            key = self.lex.m_internal.scratch
            repeat |= key in seen
            seen.add(key)
            self._advance()
            self._skip_value()
        self._advance()
        return repeat

    def _skip_value(self) -> None:
        mu = self.mu
        if self.token == mu.PDF_TOK_INT:
            self._advance()
            if self.token == mu.PDF_TOK_INT:
                self._advance()
                self.expect(mu.PDF_TOK_R)
            return
        opening = {mu.PDF_TOK_OPEN_DICT: mu.PDF_TOK_CLOSE_DICT, mu.PDF_TOK_OPEN_ARRAY: mu.PDF_TOK_CLOSE_ARRAY}
        if self.token not in opening:
            if self.token in opening.values() or self.token in (mu.PDF_TOK_OBJ, mu.PDF_TOK_ENDOBJ, mu.PDF_TOK_STREAM):
                raise ValueError("missing dictionary value in ExtGState source")
            self._advance()
            return
        levels = [opening[self.token]]
        self._advance()
        while levels:
            if self.token in opening:
                if len(levels) == _MAX_SOURCE_DEPTH:
                    raise _OverBudget
                levels.append(opening[self.token])
            elif self.token in opening.values():
                if self.token != levels.pop():
                    raise ValueError("unbalanced containers in ExtGState source")
            self._advance()
