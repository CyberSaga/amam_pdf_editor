"""Structure of the text objects (``BT .. ET`` bodies) of a page, one named clause per rule of plan section 4.

The plan calls a body *rewritable* when a list of conditions holds.  :func:`scan_streams` evaluates every condition
on its own, so a body reports ALL the clauses it fails: a funnel that stops at the first one hides the others
(docs/PITFALLS.md, "The operator gate masks every gate behind it").

The lexer runs WITHOUT ``coalesce_inert``: coalescing hides the path and colour operators these clauses are about.
Text state and matrices come from the product replay, joined by the end offset of the show operator.
"""
from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, field

from model.text_commit.pdf_lexer import TokenKind, lex_content_stream
from model.text_commit.replay import PageReplay, ShowOp

_EPS = 1e-6
_TRIVIA = (TokenKind.WHITESPACE, TokenKind.COMMENT)
SHOW_OPS = frozenset({b"Tj", b"TJ", b"'", b'"'})
COLOUR_OPS = frozenset({b"g", b"G", b"rg", b"RG", b"k", b"K"})  # the plan's list, verbatim
COLOUR_SPACE_OPS = frozenset({b"cs", b"CS", b"sc", b"SC", b"scn", b"SCN"})  # colour too, but not in the plan's list
BODY_OPS = frozenset({b"Tc", b"Tf", b"Tm", b"Tj", b"TJ", b"Tw", b"Tz"})
_PATH_BUILD = frozenset({b"m", b"l", b"c", b"v", b"y", b"h"})
_PATH_PAINT = frozenset({b"n", b"f", b"F", b"f*", b"S", b"s", b"B", b"B*", b"b", b"b*"})
_LINE_OPS = frozenset({b"Td", b"TD", b"T*", b"TL"})
_MC_OPS = frozenset({b"BDC", b"BMC", b"EMC", b"MP", b"DP"})
_KEYWORDS = (b"true", b"false", b"null")
_ALLOWED_BEFORE_BT = frozenset({"colour", "clip"})

_Args = list[tuple[TokenKind, bytes]]


@dataclass
class _Scope:
    """One ``q .. Q`` scope; the page's top level is the scope with ``is_page``."""

    is_page: bool = False
    pre_ops: Counter = field(default_factory=Counter)  # operators since q, paths folded into clip / path
    clips: list[bool] = field(default_factory=list)  # True: the form "re W n" with one rectangle
    has_cm: bool = False
    has_gs: bool = False
    text_objects: list[int] = field(default_factory=list)


@dataclass
class Body:
    index: int
    clauses: set[str] = field(default_factory=set)
    foreign_ops: Counter = field(default_factory=Counter)
    shows: list[int] = field(default_factory=list)  # ShowOp.seq


@dataclass(frozen=True)
class ShowRef:
    """Where a show sits: its body and the innermost MCID (or the property name that must be resolved to one)."""

    body: int
    mcid: int | None
    mcid_name: str | None
    tags: tuple[str, ...]


@dataclass
class PageScan:
    bodies: list[Body]
    shows: dict[tuple[int, int], ShowRef]  # (stream position, end offset of the operator) -> ref


def _op_group(op: bytes) -> str:
    if op in _LINE_OPS:
        return "line_positioning"
    if op in (b"'", b'"'):
        return "quote_show"
    if op in _MC_OPS:
        return "marked_content"
    if op in COLOUR_OPS:
        return "colour"
    if op in COLOUR_SPACE_OPS:
        return "colour_space"
    return {b"gs": "gs", b"Tr": "render_mode", b"Ts": "rise"}.get(op, "other")


class _Scanner:
    def __init__(self) -> None:
        self.bodies: list[Body] = []
        self.body_scopes: list[_Scope] = []
        self.shows: dict[tuple[int, int], ShowRef] = {}
        self.scopes = [_Scope(is_page=True)]
        self.marked: list[tuple[str, int | None, str | None]] = []  # (tag, mcid, property name)
        self.body: Body | None = None
        self.closed: Body | None = None  # the body whose ET was the last operator
        self.own_tm = False
        self.seen_tf = False
        self.rects = 0
        self.curves = 0
        self.pending_clip = False

    def operator(self, op: bytes, args: _Args, key: tuple[int, int]) -> None:
        closed, self.closed = self.closed, None
        if closed is not None and op != b"Q" and not self.scopes[-1].is_page:
            closed.clauses.add("scope:operators_after_ET")
        if op == b"BT":
            self._open_body()
        elif op == b"ET":
            self.closed, self.body = self.body, None
        elif op == b"q":
            self.scopes[-1].pre_ops["q_block"] += 1
            self.scopes.append(_Scope())
        elif op == b"Q":
            if len(self.scopes) > 1:
                self.scopes.pop()
        else:
            self._scope_operator(op)
            self._marked_content(op, args)
            if self.body is not None:
                self._body_operator(self.body, op, args, key)

    def _open_body(self) -> None:
        scope = self.scopes[-1]
        body = self.body = Body(index=len(self.bodies))
        self.bodies.append(body)
        self.body_scopes.append(scope)
        scope.text_objects.append(body.index)
        self.own_tm = self.seen_tf = False
        if scope.is_page:
            body.clauses.add("scope:no_enclosing_q")
        else:
            body.clauses |= {f"scope:before_BT_{n}" for n in scope.pre_ops if n not in _ALLOWED_BEFORE_BT}
            if scope.pre_ops["clip"] > 1:
                body.clauses.add("scope:more_than_one_clip")
        if not all(all(s.clips) for s in self.scopes):
            body.clauses.add("outer:clip_not_one_rectangle")
        if any(s.has_cm for s in self.scopes):
            body.clauses.add("outer:cm_in_open_scope")
        if any(s.has_gs for s in self.scopes):
            body.clauses.add("outer:gs_in_open_scope")

    def _scope_operator(self, op: bytes) -> None:
        scope = self.scopes[-1]
        if op == b"re":
            self.rects += 1
        elif op in _PATH_BUILD:
            self.curves += 1
        elif op in (b"W", b"W*"):
            self.pending_clip = True
        elif op in _PATH_PAINT:
            if self.pending_clip:
                good = self.rects == 1 and self.curves == 0 and op == b"n"
                scope.clips.append(good)
                scope.pre_ops["clip" if good else "clip_other_form"] += 1
            else:
                scope.pre_ops["path"] += 1
            self.rects = self.curves = 0
            self.pending_clip = False
        elif op in (b"cm", b"gs"):
            if op == b"cm":
                scope.has_cm = True
            else:
                scope.has_gs = True
            scope.pre_ops[op.decode()] += 1
        elif op in COLOUR_OPS or op in COLOUR_SPACE_OPS or op in _MC_OPS:
            scope.pre_ops[_op_group(op)] += 1
        elif self.body is None:
            text_state = op in BODY_OPS or op in _LINE_OPS or op in (b"Tr", b"Ts")
            scope.pre_ops["text_state" if text_state else "other"] += 1

    def _marked_content(self, op: bytes, args: _Args) -> None:
        if op in (b"BDC", b"BMC"):
            self.marked.append(_marked_content_entry(args))
        elif op == b"EMC" and self.marked:
            self.marked.pop()

    def _body_operator(self, body: Body, op: bytes, args: _Args, key: tuple[int, int]) -> None:
        if op not in BODY_OPS:
            body.foreign_ops[_op_group(op)] += 1
        if op == b"Tm":
            self.own_tm = True
            _judge_tm(body, args)
        elif op == b"Tf":
            self.seen_tf = True
        elif op in SHOW_OPS:
            if not self.own_tm:
                body.clauses.add("body:show_without_own_Tm")
            if not self.seen_tf:
                body.clauses.add("body:no_Tf_before_show")
            self.own_tm = False
            mcid, name = next(((m, n) for _t, m, n in reversed(self.marked) if m is not None or n is not None), (None, None))
            self.shows[key] = ShowRef(body.index, mcid, name, tuple(t for t, _m, _n in self.marked))

    def result(self) -> PageScan:
        for body, scope in zip(self.bodies, self.body_scopes, strict=True):
            if len(scope.text_objects) > 1 and not scope.is_page:
                body.clauses.add("scope:several_text_objects")
            body.clauses |= {f"body:op_{name}" for name in body.foreign_ops}
        return PageScan(bodies=self.bodies, shows=self.shows)


def scan_streams(streams: Sequence[tuple[int, bytes]]) -> PageScan:
    """Walk the page's streams in order; graphics, text and marked-content state carries across them."""
    scanner = _Scanner()
    for position, (_xref, data) in enumerate(streams):
        operands: _Args = []
        for token in lex_content_stream(data):
            if token.kind in _TRIVIA:
                continue
            raw = data[token.start : token.end]
            if token.kind is not TokenKind.OPERATOR or raw in _KEYWORDS:
                operands.append((token.kind, raw))
                continue
            scanner.operator(raw, operands, (position, token.end))
            operands = []
    return scanner.result()


def _marked_content_entry(args: _Args) -> tuple[str, int | None, str | None]:
    tag = args[0][1][1:].decode("latin-1") if args and args[0][0] is TokenKind.NAME else "?"
    if len(args) == 2 and args[1][0] is TokenKind.NAME:
        return tag, None, args[1][1][1:].decode("latin-1")
    for (kind, raw), (next_kind, next_raw) in zip(args, args[1:]):
        if kind is TokenKind.NAME and raw == b"/MCID" and next_kind is TokenKind.NUMBER:
            return tag, int(float(next_raw)), None
    return tag, None, None


def _judge_tm(body: Body, args: _Args) -> None:
    tail = args[-6:]
    if len(tail) != 6 or any(kind is not TokenKind.NUMBER for kind, _raw in tail):
        body.clauses.add("body:Tm_malformed")
        return
    a, b, c, d = (float(raw) for _kind, raw in tail[:4])
    shape = matrix_shape((a, b, c, d))
    if shape != "identity":
        body.clauses.add(f"body:Tm_{shape}")


def matrix_shape(linear: Sequence[float]) -> str:
    """The linear part of a matrix as one word."""
    a, b, c, d = linear
    if abs(b) > _EPS or abs(c) > _EPS:
        return "skewed_or_rotated"
    if abs(a - 1) <= _EPS and abs(d - 1) <= _EPS:
        return "identity"
    if a > 0 and abs(a - d) <= 1e-4 * max(abs(a), 1.0):
        return "uniform_scale"
    if a > 0 and d < 0:
        return "y_flip"
    return "other_scale"


def attach_replay(scan: PageScan, replay: PageReplay) -> dict[int, ShowRef]:
    """Join replay shows to bodies and add the clauses that need the effective text state.

    Returns ``ShowOp.seq -> ShowRef``.  ``/Contents`` may list one stream twice, so a show is matched to the first
    unused position of its stream.
    """
    positions: dict[int, list[int]] = {}
    for position, xref in enumerate(replay.stream_xrefs):
        positions.setdefault(xref, []).append(position)
    joined: dict[int, ShowRef] = {}
    used: set[tuple[int, int]] = set()
    for show in replay.shows:
        for position in positions.get(show.stream_xref, ()):
            key = (position, show.op_end)
            if key in scan.shows and key not in used:
                used.add(key)
                ref = joined[show.seq] = scan.shows[key]
                body = scan.bodies[ref.body]
                body.shows.append(show.seq)
                body.clauses |= state_clauses(show)
                break
    return joined


def state_clauses(show: ShowOp) -> set[str]:
    """Clauses about the effective state at one show (inherited values included)."""
    found: set[str] = set()
    if abs(show.word_spacing) > _EPS:
        found.add("state:Tw_not_0")
    if abs(show.hscale - 100.0) > _EPS:
        found.add("state:Tz_not_100")
    if abs(show.rise) > _EPS:
        found.add("state:rise_not_0")
    if show.render_mode != 0:
        found.add(f"state:Tr_{show.render_mode}")
    shape = matrix_shape(show.ctm[:4])
    if shape != "identity":
        found.add(f"ctm:{shape}")
    elif abs(show.ctm[4]) > _EPS or abs(show.ctm[5]) > _EPS:
        found.add("ctm:translation")
    return found
