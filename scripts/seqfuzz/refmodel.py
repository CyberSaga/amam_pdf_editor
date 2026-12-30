"""The reference model: what every step may and may not change, stated without the product's code.

The observable state of a document is four channels, and every operation owns some of them:

* CONTENT  pixels, visible words and rotation of the pages, without watermarks and OCR text: the undo history's channel;
* OCR      invisible tokens the fuzzer planted, each one once and where it was written.  Not history (A4): an undo or redo
           neither brings one back nor drops one.  A redaction takes for good what it covers, no more and no less: a table
           delete what touches the table, a rebuild what touches the text it replaces, the redo of either the same again.
           A recognition adds what it recognised on the page it read, in place of what was recognised there before.
           Nothing else may lose, move, double or show one;
* MARKS    the watermark list: texts, pages, looks, order.  History like the content (one step per change), drawn over the
           content, baked on save, taken back on open; only a watermark step, its undo and its redo change it;
* META     dirty flag, history depth, encryption and permissions, page count.

``Reference.check`` compares the observation taken after a step with what the channels say, returns the violations and
adopts the observation.  A code names its cause, not only its symptom (``DIRTY_MISSING_OCR`` is a dirty flag that is
wrong because of OCR text and nothing else), so a known defect is matched by one code and hides no other.
Violation details hold counts and page numbers, never document text.  Pure: numpy only."""
from __future__ import annotations

import math
from collections import Counter
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from typing import Any, NamedTuple

import numpy as np

from scripts.seqfuzz.fidelity import Rect, Word, center_in, look_changes, off_by, plain
from scripts.seqfuzz.ops import Op

PIXEL_DELTA = 8  # a channel that moved by more than this is a changed pixel
WORD_TOLERANCE = 0.25  # points
MARK_FONTS = {"helv": "Helvetica", "cour": "Courier"}  # what a page calls the fonts that the fuzzer asks for
# Points: how well the edge of a redaction is known here.  A recognised line as the app records it (its letters and the box
# it was recognised in) and as ``Reference._area`` states it differ by 0.0005, a letter's box by 0 to 0.017 (six cases).
EDGE = 0.02
RULE_BEYOND = 1.0  # points: the outer rules of a table lie on its frame, half their pen outside it
Report = Callable[[str, str], None]


class Mark(NamedTuple):
    """One watermark of the list, without its id."""

    text: str
    pages: tuple[int, ...]
    look: tuple[tuple[str, Any], ...] = ()  # every other entry by name: angle, size, opacity, colour, font, offsets, line spacing


Marks = tuple[Mark, ...]  # in the order of the list, which is the order they are drawn in


def mark_of(entry: dict[str, Any]) -> Mark:
    """An entry of the app's list, of the list stored in a file, or of what a step asked for."""
    def value(v: Any) -> Any:
        return tuple(round(float(c), 6) for c in v) if isinstance(v, (tuple, list)) else v if isinstance(v, str) else round(float(v), 6)

    return Mark(entry["text"], tuple(entry["pages"]), tuple(sorted((k, value(v)) for k, v in entry.items() if k not in ("id", "text", "pages"))))


def marks_differ(want: Marks, have: Marks) -> str:
    """Empty when the lists are equal; else what differs, by name."""
    if want == have:
        return ""
    if [m[:2] for m in want] != [m[:2] for m in have]:
        return f"{len(want)} watermark(s) expected, {len(have)} there (or other ones, or in another order)"
    names = {name for a, b in zip(want, have) for name, _ in set(a.look) ^ set(b.look)}
    return f"the look of a watermark is another one: {', '.join(sorted(names))}"


@dataclass(frozen=True)
class Violation:
    code: str
    kind: str
    detail: str

    @property
    def signature(self) -> str:
        return f"{self.code}/{self.kind}"


@dataclass
class PageObs:
    rotation: int
    size: tuple[float, float]
    words: tuple[Word, ...]  # without the OCR tokens
    tokens: dict[str, Rect]  # OCR token -> where it is, displayed space
    shown: frozenset[str] = field(default_factory=frozenset, kw_only=True)  # the tokens that are drawn visibly: none may be
    doubled: frozenset[str] = field(default_factory=frozenset, kw_only=True)  # the tokens that are there more than once: none may be
    pictures: tuple[object, ...] = field(default=(), kw_only=True)  # what tells one picture on the page from another
    paths: tuple[Rect, ...] = field(default=(), kw_only=True)  # the box of every stroke and every fill
    pixels: np.ndarray  # H x W x 3, without watermarks
    marked: np.ndarray | None = None  # with them, drawn anew on a copy of this very document; None = the page has none
    marked_words: tuple[Word, ...] | None = None  # ``words`` with those of the watermarks; None = not read
    stream: bytes = b""  # digest of the page's content streams
    scale: float = 1.0


@dataclass
class Obs:
    pages: dict[int, PageObs]  # 1-based page number; the case's arena only
    page_count: int
    elsewhere: frozenset[tuple[int, str]] = field(default_factory=frozenset, kw_only=True)  # OCR tokens on the other pages: none may be
    marks: Marks = ()
    dirty: bool = False
    undo: int = 0
    redo: int = 0
    encryption: str | None = None
    permissions: int = -4
    repaired: bool = False

    @property
    def tokens(self) -> frozenset[tuple[int, str]]:
        return frozenset(_places(self.pages))


@dataclass
class Outcome:
    """What the driver saw the product do with one step."""

    applied: bool = False
    skipped: str = ""  # no candidate for this step: the product was not asked
    refused: str = ""  # the product said no
    page: int = 0
    region: tuple[Rect, ...] = ()  # displayed space, before the step: the only place the page's pixels may change
    core: tuple[Rect, ...] = ()  # the same without the halo of ink around it, for words; empty = ``region``
    old_text: str = ""
    new_text: str | None = None
    keeps_look: bool = False  # an edit in place: only the characters may change, not how they are drawn
    own: Rect | None = None  # a text edit: the box of the replaced text, without the room around it
    tokens: dict[str, Rect] = field(default_factory=dict)  # recognised line -> where it was recognised, displayed space
    paths: int = 0  # a vector delete: the strokes and fills of the selected paths
    degrees: int = 0
    turned_back: PageObs | None = None  # a rotation: the turned page on a copy, at the angle it had before
    marks: Marks | None = None  # the list a watermark step asked for
    saved: Obs | None = None  # the file on disk, read back by plain PyMuPDF
    new_history: bool = False  # the step ended with a session whose history starts empty


class Erased(NamedTuple):
    """What a step redacts on its page, displayed space before the step."""

    may: tuple[Rect, ...] = ()  # a recognised line that does not touch this stays
    must: tuple[Rect, ...] = ()  # one that touches this goes: the text it repeats is gone


@dataclass
class _Entry:
    kind: str
    page: int  # the page it changed
    before: dict[int, PageObs]
    after: dict[int, PageObs]
    erased: Erased = Erased()
    marks: tuple[Marks, Marks] | None = None  # a watermark step: the list before it and after it


def _places(pages: dict[int, PageObs]) -> dict[tuple[int, str], Rect]:
    return {(n, t): box for n, page in pages.items() for t, box in page.tokens.items()}


def _turned(box: Rect, size: tuple[float, float], degrees: int) -> Rect:
    """Where ``box`` of a page shown at ``size`` is after the page was turned clockwise."""
    (x0, y0, x1, y1), (width, height) = box, size
    return {90: (height - y1, x0, height - y0, x1), 180: (width - x1, height - y1, width - x0, height - y0),
            270: (y0, width - x1, y1, width - x0)}.get(degrees % 360, box)


def _displaced(expected: dict[tuple[int, str], Rect], there: dict[tuple[int, str], Rect]) -> int:
    """How many of the ``expected`` lines that are there are not where they should be, or not as large."""
    return sum(off_by(box, there[key]) > WORD_TOLERANCE for key, box in expected.items() if key in there)


def changed_pixels(
    a: np.ndarray, b: np.ndarray, *, outside: Iterable[Rect] = (), scale: float = 1.0, delta: int = PIXEL_DELTA,
) -> tuple[int, int]:
    """(pixels that differ, largest channel difference), ignoring the ``outside`` rectangles (points)."""
    if a.shape != b.shape:
        return max(a.shape[0] * a.shape[1], b.shape[0] * b.shape[1]), 255
    diff = np.abs(a.astype(np.int16) - b.astype(np.int16)).max(axis=2)
    for x0, y0, x1, y1 in outside:
        top, left = max(0, int(y0 * scale)), max(0, int(x0 * scale))
        diff[top: max(0, int(np.ceil(y1 * scale)) + 1), left: max(0, int(np.ceil(x1 * scale)) + 1)] = 0
    return int((diff > delta).sum()), int(diff.max(initial=0))


def misdrawn(size: tuple[float, float], letters: Iterable[Word], marks: Iterable[Mark]) -> str:
    """Empty when ``letters``, what a page of ``size`` draws beyond its own text, are ``marks`` in their looks and places; else
    what is wrong, by name.  Read from the page: a drawing function that is wrong everywhere alike agrees with itself.

    A line of text is centred on the page's centre plus the offsets.  Along the line that is known to half a letter only."""
    rest, wrong = list(letters), set()
    for mark in marks:
        count, look = len(plain(mark.text)), dict(mark.look)
        run, rest = rest[:count], rest[count:]
        if not look or not run:
            continue
        turn, em = math.radians(look["angle"]), look["font_size"]
        way, down = (math.cos(turn), -math.sin(turn)), (math.sin(turn), math.cos(turn))
        for word in run:
            if word.look is None:
                continue
            kind, colour, opacity = word.look.paint
            wrong |= {name for name, bad in (
                ("angle", off_by(word.look.direction, way) > 0.001),
                ("size", abs(word.look.size - em) > 0.01),
                ("colour", kind != 0 or len(colour) != 3 or off_by(colour, look["color"]) > 0.002),
                ("opacity", abs(opacity - look["opacity"]) > 0.002),
                ("font", MARK_FONTS.get(look["font"], word.look.font) != word.look.font)) if bad}
        x, y = size[0] / 2 + look["offset_x"], size[1] / 2 + look["offset_y"]
        first, last = run[0].origin, run[-1].origin
        below = (first[0] - x) * down[0] + (first[1] - y) * down[1]  # the baseline: capitals are 0.7 of the size high
        ahead = (x - (first[0] + last[0]) / 2) * way[0] + (y - (first[1] + last[1]) / 2) * way[1]  # half the last letter's width
        if abs(below - 0.35 * em) > 0.1 or not -0.1 <= ahead <= em / 2:
            wrong.add("place")
    return ", ".join(sorted(wrong))


def _touches(box: Rect, regions: Iterable[Rect]) -> bool:
    return any(box[0] < r[2] and r[0] < box[2] and box[1] < r[3] and r[1] < box[3] for r in regions)


def _grown(box: Rect, by: float) -> Rect:
    return box[0] - by, box[1] - by, box[2] + by, box[3] + by


def _inside(box: Rect, frame: Rect, *, pad: float) -> bool:
    return box[0] >= frame[0] - pad and box[1] >= frame[1] - pad and box[2] <= frame[2] + pad and box[3] <= frame[3] + pad


def _overprints(page: PageObs, text: str, region: tuple[Rect, ...]) -> int:
    """How often ``text`` is drawn on one spot: a producer makes text bold by drawing it twice (fill, then stroke)."""
    drawn = Counter((w.text, tuple(round(v, 1) for v in w.box)) for w in page.words if center_in(w.box, region))
    return min((max((n for (t, _box), n in drawn.items() if t == ch), default=1) for ch in text), default=1)


def words_differ(a: Iterable[Word], b: Iterable[Word], *, outside: Iterable[Rect] = (), move: bool = True) -> str:
    """Empty when both pages carry the same words (at the same places when ``move``); else what differs, in counts."""
    regions = tuple(outside)
    left = [w for w in a if not _touches(w.box, regions)]
    right = [w for w in b if not _touches(w.box, regions)]
    if [(w.text, w.box) for w in left] == [(w.text, w.box) for w in right]:  # as nearly always
        return ""
    gone = Counter(w.text for w in left) - Counter(w.text for w in right)
    new = Counter(w.text for w in right) - Counter(w.text for w in left)
    if gone or new:
        return f"{sum(gone.values())} word(s) gone, {sum(new.values())} new"
    if not move:
        return ""
    where: dict[str, list[Rect]] = {}
    for word in right:
        where.setdefault(word.text, []).append(word.box)
    moved = 0
    for word in left:
        boxes = where[word.text]
        gaps = [off_by(box, word.box) for box in boxes]
        best = gaps.index(min(gaps))
        boxes.pop(best)
        moved += gaps[best] > WORD_TOLERANCE
    return f"{moved} word(s) moved" if moved else ""


def _same_drawings(number: int, a: PageObs, b: PageObs, bad: Report, code: str) -> None:
    """The same strokes, fills and pictures at the same places, those that something else covers too.  Not for a step that may
    save: the app then cleans the pages it edited, and MuPDF drops a drawing that an empty clip hides (one in ``layout``)."""
    for name, had, has in (("PATHS", a.paths, b.paths), ("PICTURES", a.pictures, b.pictures)):
        gone, extra = Counter(had) - Counter(has), Counter(has) - Counter(had)
        if gone or extra:
            bad(f"{code}_{name}", f"page {number}: {gone.total()} gone, {extra.total()} new")


def copy_differs(page: PageObs, copy: PageObs) -> str:
    """Empty when ``copy`` is a true copy of ``page``; else what differs.  Text on its own: recognised text has no pixels."""
    if page.rotation != copy.rotation or page.size != copy.size:
        return f"rotation {page.rotation} {page.size} -> {copy.rotation} {copy.size}"
    found = []
    count, top = changed_pixels(page.pixels, copy.pixels)
    if count:
        found.append(f"{count} pixel(s) differ, by up to {top}")
    if words := words_differ(page.words, copy.words):
        found.append(words)
    lost, extra = page.tokens.keys() - copy.tokens.keys(), copy.tokens.keys() - page.tokens.keys()
    moved = _displaced(_places({1: page}), _places({1: copy}))
    harmed = (page.shown ^ copy.shown) | (page.doubled ^ copy.doubled)
    if lost or extra or moved or harmed:
        found.append(f"recognised lines: {len(lost)} missing, {len(extra)} too many, {moved} elsewhere, {len(harmed)} drawn visibly or twice")
    return "; ".join(found)


def _neighbours_moved(before: Iterable[Word], after: Iterable[Word], out: Outcome) -> int:
    """How many characters beside the replaced text, in the room that a longer text may use, are gone from their place."""
    if out.own is None:
        return 0
    places: dict[str, list[Rect]] = {}
    for word in after:
        places.setdefault(word.text, []).append(word.box)
    moved = 0
    for word in before:
        if _touches(word.box, out.core) and not center_in(word.box, (out.own,)):
            boxes = places.get(word.text, [])
            at = next((i for i, box in enumerate(boxes) if off_by(box, word.box) <= WORD_TOLERANCE), None)
            if at is None:
                moved += 1
            else:
                boxes.pop(at)
    return moved


def _replaced(before: PageObs, after: PageObs, own: Rect) -> tuple[Rect, ...]:
    """The boxes of the characters inside ``own`` that are gone from their place: a rebuild writes a neighbour that overlaps
    the edited text anew where it was, and that one was not replaced."""
    held = [(word.text, word.box) for word in after.words]
    return tuple(word.box for word in before.words if center_in(word.box, (own,)) and not any(
        text == word.text and off_by(box, word.box) <= WORD_TOLERANCE for text, box in held))


class Reference:
    def __init__(self, start: Obs) -> None:
        self.current = start
        # recognised line -> (the box it was recognised in, the page's size and rotation then); the file keeps it, so a save does
        self._recognised: dict[str, tuple[Rect, tuple[float, float], int]] = {}
        self._reset(start)

    def _reset(self, obs: Obs) -> None:
        self.undo: list[_Entry] = []
        self.redo: list[_Entry] = []
        self._written = False  # anything at all was written to this document since it was opened
        self._saved(obs)

    def _saved(self, obs: Obs) -> None:
        """The document equals its file from here."""
        self._saved_top: _Entry | None = self.undo[-1] if self.undo else None
        self._saved_marks, self._saved_tokens = obs.marks, obs.tokens
        self._transferred = False
        self._dirty_wrong = ""  # the code of a wrong flag that was reported and that the app has not put right since

    # ------------------------------------------------------------------ one step

    def check(self, step: Op, seen: Obs, out: Outcome) -> list[Violation]:
        found: list[Violation] = []

        def bad(code: str, detail: str) -> None:
            found.append(Violation(code, step.kind, detail))

        was = self.current
        if seen.page_count != was.page_count:
            bad("PAGE_COUNT", f"{was.page_count} -> {seen.page_count}")
        if (seen.encryption, seen.permissions) != (was.encryption, was.permissions):
            bad("ENCRYPTION", f"{was.encryption}/{was.permissions} -> {seen.encryption}/{seen.permissions}")
        if seen.repaired and not was.repaired:
            bad("DAMAGED", "a copy of the live document needs repair")
        if differs := marks_differ(self._expected_marks(step, was, out), seen.marks):
            bad("MARKS", differs)
        for number, page in seen.pages.items():
            if page.marked is not None and not changed_pixels(page.marked, page.pixels)[0]:
                bad("MARK_NOT_DRAWN", f"page {number}: a watermark is listed, and the page looks the same without it")
            elif page.marked_words is not None:
                drawn = Counter("".join(w.text for w in page.marked_words)) - Counter("".join(w.text for w in page.words))
                listed = Counter("".join(plain(text) for text, on, _look in seen.marks if number in on))
                if drawn != listed:
                    bad("MARK_NOT_DRAWN", f"page {number}: {(listed - drawn).total()} character(s) of the listed watermarks are not drawn, {(drawn - listed).total()} are too many")
                elif wrong := misdrawn(page.size, page.marked_words[len(page.words):], (m for m in seen.marks if number in m.pages)):
                    bad("MARK_MISDRAWN", f"page {number}: a watermark is not drawn as it is listed: {wrong}")
            if number in was.pages and (changed := self._marks_redrawn(number, was, seen)):
                bad("MARK_REDRAWN", f"page {number}: {changed} pixel(s) differ where the page without its watermarks does not")
            if fresh := page.shown - (was.pages[number].shown if number in was.pages else frozenset()):
                bad("OCR_SHOWN", f"page {number}: {len(fresh)} recognised line(s) are drawn visibly")
            if fresh := page.doubled - (was.pages[number].doubled if number in was.pages else frozenset()):
                bad("OCR_DOUBLED", f"page {number}: {len(fresh)} recognised line(s) are there more than once")
        fresh_lines = seen.elsewhere - was.elsewhere  # no step aims at those pages
        if out.applied and step.kind not in ("undo", "redo"):  # these two answer to the recorded states, a refused step to ``was``
            fresh_lines |= seen.tokens - was.tokens - {(out.page, t) for t in out.tokens if step.kind == "ocr_apply"}
        if fresh_lines:
            bad("OCR_STRAY", f"page(s) {sorted({n for n, _ in fresh_lines})}: {len(fresh_lines)} recognised line(s) that were not recognised there")
        if out.applied:
            self._written = self._written or step.kind not in ("undo", "redo", "save_reopen", "tab_detach", "watermark")
            getattr(self, f"_{step.kind}")(was, seen, out, bad)
        else:
            self._same_pages(was.pages, seen.pages, bad, "REFUSED_BUT_CHANGED")
            if was.tokens != seen.tokens:
                bad("REFUSED_BUT_CHANGED_OCR", f"{len(was.tokens)} recognised line(s) -> {len(seen.tokens)}")
            self._tokens_in_place(_places(was.pages), seen, bad)
            if step.kind in ("undo", "redo"):
                self._history_did_nothing(step.kind, was, out, bad)
        self._meta(seen, bad)
        self.current = seen
        return found

    def _expected_marks(self, step: Op, was: Obs, out: Outcome) -> Marks:
        if out.applied and step.kind == "watermark" and out.marks is not None:
            return out.marks
        stack = {"undo": self.undo, "redo": self.redo}.get(step.kind)
        if out.applied and stack and (recorded := stack[-1].marks) is not None:
            return recorded[step.kind == "redo"]
        return was.marks

    @staticmethod
    def _marks_redrawn(number: int, was: Obs, seen: Obs) -> int:
        """Pixels of a page with the same watermarks as before that changed more than the page under them did."""
        a, b = was.pages[number], seen.pages[number]
        same = [m for m in was.marks if number in m.pages] == [m for m in seen.marks if number in m.pages]
        if not same or a.marked is None or b.marked is None or a.rotation != b.rotation or a.pixels.shape != b.pixels.shape:
            return 0
        under, over = (np.abs(p.astype(np.int16) - q.astype(np.int16)).max(axis=2) for p, q in ((a.pixels, b.pixels), (a.marked, b.marked)))
        return int((over > under + PIXEL_DELTA).sum())

    def _same_pages(self, a: dict[int, PageObs], b: dict[int, PageObs], bad: Report, code: str, skip: int = 0) -> None:
        for number, page in a.items():
            if number != skip and number in b:
                self._same_page(number, page, b[number], bad, code)

    @staticmethod
    def _same_page(number: int, a: PageObs, b: PageObs, bad: Report, code: str) -> None:
        if a.rotation != b.rotation or off_by(a.size, b.size) > 0.01:
            bad(f"{code}_ROTATION", f"page {number}: {a.rotation} {a.size} -> {b.rotation} {b.size}")
            return
        count, top = changed_pixels(a.pixels, b.pixels)
        if count:
            bad(f"{code}_PIXELS", f"page {number}: {count} pixel(s) differ, by up to {top}")
        if words := words_differ(a.words, b.words):
            bad(f"{code}_TEXT", f"page {number}: {words}")

    @staticmethod
    def _tokens_in_place(expected: dict[tuple[int, str], Rect], seen: Obs, bad: Report) -> None:
        """A recognised line lies on the picture of its text: elsewhere, or in another size, it is of no use."""
        if moved := _displaced(expected, _places(seen.pages)):
            bad("OCR_MOVED", f"{moved} recognised line(s) are not where they were, or not as large")

    def _area(self, page: PageObs, token: str) -> Rect:
        """What a recognised line covers on ``page``: its letters, and the box it was recognised in, turned with the page."""
        box = page.tokens[token]
        if token not in self._recognised:
            return box
        at, size, rotation = self._recognised[token]
        at = _turned(at, size, page.rotation - rotation)
        return min(box[0], at[0]), min(box[1], at[1]), max(box[2], at[2]), max(box[3], at[3])

    def _tokens_kept(
        self, was: Obs, seen: Obs, bad: Report, *, page: int = 0, erased: Erased = Erased(), renewed: bool = False,
        turned: dict[int, int] | None = None,
    ) -> None:
        """Every recognised line stays, in its place on a page that may have been ``turned``, but for two reasons to go, and
        with these it must: a redaction on ``page`` took the text it repeats, or the page was read again (``renewed``)."""
        lost = kept = 0
        for number, token in was.tokens:
            may = must = False
            if number == page:
                area = self._area(was.pages[number], token)
                may = renewed or _touches(_grown(area, EDGE), erased.may)
                must = renewed or _touches(_grown(area, -EDGE), erased.must)
            if (number, token) in seen.tokens:
                kept += must
            else:
                lost += not may
        if lost:
            bad("OCR_LOST", f"{lost} recognised line(s) are gone that nothing took")
        if kept:
            bad("OCR_KEPT", f"page {page}: {kept} recognised line(s) are still there that this step takes")
        self._tokens_in_place({(n, t): _turned(box, was.pages[n].size, (turned or {}).get(n, 0))
                               for (n, t), box in _places(was.pages).items()}, seen, bad)

    # ------------------------------------------------------------------ edits of the content

    def _local_edit(self, kind: str, was: Obs, seen: Obs, out: Outcome, bad: Report, *, erased: Erased = Erased()) -> None:
        """The other pages stay, and this page changes only inside the edited region."""
        self._same_pages(was.pages, seen.pages, bad, "OTHER_PAGE", skip=out.page)
        self._tokens_kept(was, seen, bad, page=out.page, erased=erased)
        a, b = was.pages[out.page], seen.pages[out.page]
        if a.rotation != b.rotation or a.size != b.size:
            bad("OUTSIDE_ROTATION", f"page {out.page}: {a.rotation} {a.size} -> {b.rotation} {b.size}")
        else:
            count, top = changed_pixels(a.pixels, b.pixels, outside=out.region, scale=a.scale)
            if count:
                bad("OUTSIDE_PIXELS", f"page {out.page}: {count} pixel(s) outside the edit differ, by up to {top}")
            if words := words_differ(a.words, b.words, outside=out.core or out.region):
                bad("OUTSIDE_TEXT", f"page {out.page}: outside the edit {words}")
        if lost := Counter(a.pictures) - Counter(b.pictures):  # inside the region too: no edit takes one
            bad("PICTURE_LOST", f"page {out.page}: {lost.total()} picture(s) are gone or were changed")
        if a.stream and a.stream == b.stream:
            bad("NO_EFFECT", f"page {out.page}: reported as done, the page's content is byte-identical")
        self._push(kind, out.page, was, seen, erased)

    def _push(self, kind: str, page: int, was: Obs, seen: Obs, erased: Erased = Erased(), marks: tuple[Marks, Marks] | None = None) -> None:
        self.undo.append(_Entry(kind, page, was.pages, seen.pages, erased, marks))
        self.redo.clear()

    def _text_edit(self, was: Obs, seen: Obs, out: Outcome, bad: Report) -> None:
        erased = Erased()  # an edit in place redacts nothing
        if out.own is not None and not out.keeps_look:
            erased = Erased((out.own,), _replaced(was.pages[out.page], seen.pages[out.page], out.own))
        self._local_edit("text_edit", was, seen, out, bad, erased=erased)
        there, here = (
            "".join(w.text for w in obs.pages[out.page].words if center_in(w.box, out.core or out.region))
            for obs in (was, seen))
        old, new = plain(out.old_text), plain(out.new_text or "")
        if new and new not in here:
            bad("EDIT_TEXT_MISSING", f"page {out.page}: the committed text is not on the page")
        if old and old not in new and here.count(old) >= max(1, there.count(old)):
            bad("EDIT_OLD_TEXT_KEPT", f"page {out.page}: the replaced text is still on the page")
        before = Counter("".join(w.text for w in was.pages[out.page].words))
        after = Counter("".join(w.text for w in seen.pages[out.page].words))
        copies = _overprints(was.pages[out.page], old, out.core or out.region)
        expected = before + Counter(new * copies) - Counter(old * copies)
        gone, extra = expected - after, after - expected
        if gone or extra:  # wherever they went: an edit replaces its own characters and no other
            bad("EDIT_CHARACTERS", f"page {out.page}: {gone.total()} character(s) too few, {extra.total()} too many")
        if out.keeps_look:
            if moved := _neighbours_moved(was.pages[out.page].words, seen.pages[out.page].words, out):
                bad("EDIT_NEIGHBOUR_MOVED", f"page {out.page}: {moved} character(s) beside the replaced text are not where they were")
            for code, detail in look_changes(was.pages[out.page].words, seen.pages[out.page].words, out.old_text,
                                             out.new_text or "", out.core or out.region, out.region):
                if code != "EDIT_LOOK_UNREAD" or new in here:  # a missing text has its own name
                    bad(code, f"page {out.page}: {detail}")

    def _vector_delete(self, was: Obs, seen: Obs, out: Outcome, bad: Report) -> None:
        self._local_edit("vector_delete", was, seen, out, bad)
        if words := words_differ(was.pages[out.page].words, seen.pages[out.page].words):
            bad("VECTOR_TOUCHED_TEXT", f"page {out.page}: {words}")
        before, after = (Counter(obs.pages[out.page].paths) for obs in (was, seen))
        gone, extra = (before - after).total(), (after - before).total()
        if (gone, extra) != (out.paths, 0):
            bad("VECTOR_PATHS", f"page {out.page}: {out.paths} stroke(s) and fill(s) were selected, {gone} are gone, {extra} are new")

    def _table_delete(self, was: Obs, seen: Obs, out: Outcome, bad: Report) -> None:
        self._local_edit("table_delete", was, seen, out, bad, erased=Erased(out.core or out.region, out.core or out.region))
        left = [w for w in seen.pages[out.page].words if center_in(w.box, out.core or out.region)]
        if left:
            bad("TABLE_TEXT_KEPT", f"page {out.page}: {len(left)} word(s) are still inside the deleted table")
        rules = sum(any(_inside(box, frame, pad=RULE_BEYOND) for frame in out.core or out.region)
                    for box in seen.pages[out.page].paths if box[:2] != box[2:])  # an empty box: nothing is drawn (64 in ``cad_rotated``)
        if rules:
            bad("TABLE_RULES_KEPT", f"page {out.page}: {rules} stroke(s) or fill(s) are still inside the deleted table")

    def _rotate(self, was: Obs, seen: Obs, out: Outcome, bad: Report) -> None:
        self._same_pages(was.pages, seen.pages, bad, "OTHER_PAGE", skip=out.page)
        self._tokens_kept(was, seen, bad, turned={out.page: out.degrees})
        a, b = was.pages[out.page], seen.pages[out.page]
        if b.rotation != (a.rotation + out.degrees) % 360:
            bad("ROTATION", f"page {out.page}: {a.rotation} + {out.degrees} -> {b.rotation}")
        if words := words_differ(a.words, b.words, move=False):
            bad("ROTATE_TEXT", f"page {out.page}: {words}")
        if out.turned_back is None:
            raise ValueError("a rotation without the page turned back: its content would go unchecked")
        # Not the turned image against the old one: letters and thin lines are smoothed differently at another angle.
        self._same_page(out.page, a, out.turned_back, bad, "ROTATE")
        _same_drawings(out.page, a, out.turned_back, bad, "ROTATE")
        self._push("rotate", out.page, was, seen)

    # ------------------------------------------------------------------ history

    def _undo(self, was: Obs, seen: Obs, out: Outcome, bad: Report) -> None:
        self._history(self.undo, self.redo, "before", "UNDO", seen, bad)

    def _redo(self, was: Obs, seen: Obs, out: Outcome, bad: Report) -> None:
        self._history(self.redo, self.undo, "after", "REDO", seen, bad)

    def _history(self, source: list, target: list, side: str, code: str, seen: Obs, bad: Report) -> None:
        if not source:
            bad(f"{code}_FROM_NOTHING", "the step did something with an empty history")
            return
        entry = source.pop()
        target.append(entry)
        state: dict[int, PageObs] = getattr(entry, side)
        self._same_pages(state, seen.pages, bad, code)
        # The recorded states say nothing about recognised lines: those of now stay, whenever they were recognised.  What a
        # redaction took does not come back with the text it took; done again, it also takes what was recognised in between.
        was = self.current
        self._tokens_kept(was, seen, bad, page=entry.page, erased=entry.erased if code == "REDO" else Erased(),
                          turned={n: page.rotation - was.pages[n].rotation for n, page in state.items()})
        if back := seen.tokens - was.tokens:
            bad("OCR_BACK", f"{len(back)} recognised line(s) are there that were not there before the {code.lower()}")

    def _history_did_nothing(self, kind: str, was: Obs, out: Outcome, bad: Report) -> None:
        stack = self.undo if kind == "undo" else self.redo
        if not stack:
            return
        entry = stack[-1]
        side = entry.after if kind == "undo" else entry.before  # the state this step starts from
        # A name for the cause (U2-2 until A4): only a text edit wants its own page exactly as it left it.
        ocr_since = entry.kind == "text_edit" and side[entry.page].tokens.keys() != was.pages[entry.page].tokens.keys()
        why = out.refused or "no message"
        code = "HISTORY_REFUSED" if out.refused else "HISTORY_IGNORED"
        bad(f"{code}_AFTER_OCR" if ocr_since else code, f"{kind} of a {entry.kind} on page {entry.page}: {why}")

    # ------------------------------------------------------------------ channels beside the history

    def _ocr_apply(self, was: Obs, seen: Obs, out: Outcome, bad: Report) -> None:
        self._same_pages(was.pages, seen.pages, bad, "OCR_CHANGED")
        page = seen.pages[out.page]
        self._recognised.update({t: (box, page.size, page.rotation) for t, box in out.tokens.items()})
        self._tokens_kept(was, seen, bad, page=out.page, renewed=bool(out.tokens))  # no answer replaces nothing
        missing = [t for t in out.tokens if t not in seen.pages[out.page].tokens]
        if missing:
            bad("OCR_MISSING", f"page {out.page}: {len(missing)} of {len(out.tokens)} recognised line(s) are not there")
        astray = [t for t, box in out.tokens.items() if t in seen.pages[out.page].tokens
                  and not _inside(seen.pages[out.page].tokens[t], box, pad=box[3] - box[1])]
        if astray:
            bad("OCR_MISPLACED",
                f"page {out.page}, rotation {page.rotation}: {len(astray)} line(s) are not where they were recognised: "
                f"{[round(v) for v in out.tokens[astray[0]]]} -> {[round(v) for v in page.tokens[astray[0]]]}")

    def _watermark(self, was: Obs, seen: Obs, out: Outcome, bad: Report) -> None:
        self._same_pages(was.pages, seen.pages, bad, "WATERMARK_CHANGED")
        self._tokens_kept(was, seen, bad)
        if out.marks is not None and out.marks != was.marks:  # an update to what is there already is no step
            self._push("watermark", out.page, was, seen, marks=(was.marks, out.marks))

    def _save_reopen(self, was: Obs, seen: Obs, out: Outcome, bad: Report) -> None:
        self._same_pages(was.pages, seen.pages, bad, "SAVE_CHANGED")
        self._tokens_kept(was, seen, bad)
        if out.saved is not None:
            self._file(was, out.saved, bad)
        if out.new_history:
            self._reset(seen)
        else:
            self._saved(seen)

    def _file(self, was: Obs, saved: Obs, bad: Report) -> None:
        """The file, read back without the app: what the user saw before the save."""
        if (saved.encryption, saved.permissions) != (was.encryption, was.permissions):
            bad("SAVED_ENCRYPTION", f"{was.encryption}/{was.permissions} -> {saved.encryption}/{saved.permissions}")
        if saved.page_count != was.page_count:
            bad("SAVED_PAGE_COUNT", f"{was.page_count} -> {saved.page_count}")
        if saved.repaired:
            bad("SAVED_DAMAGED", "the saved file needs repair")
        if stray := (saved.tokens | saved.elsewhere) - was.tokens - was.elsewhere:
            bad("SAVED_OCR_STRAY", f"page(s) {sorted({n for n, _ in stray})}: {len(stray)} recognised line(s) of the file are not on the screen")
        if differs := marks_differ(was.marks, saved.marks):
            bad("SAVED_MARKS", f"the list stored in the file: {differs}")
        for number, page in was.pages.items():
            other = saved.pages.get(number)
            if other is None:
                continue
            marked = page.marked is not None
            count, top = changed_pixels(page.marked if page.marked is not None else page.pixels, other.pixels)
            if count:
                bad("SAVED_PIXELS", f"page {number}: {count} pixel(s) of the file differ from the screen, by up to {top}")
            shown = page.marked_words if marked else page.words
            if shown is not None and (words := words_differ(shown, other.words)):
                bad("SAVED_TEXT", f"page {number}: {words}")
            elif marked and (wrong := misdrawn(other.size, other.words[len(page.words):], (m for m in was.marks if number in m.pages))):
                bad("SAVED_MARKS", f"page {number}: a watermark is not drawn as it is listed: {wrong}")
            if lost := page.tokens.keys() - other.tokens.keys():
                bad("SAVED_OCR", f"page {number}: {len(lost)} recognised line(s) are not in the file")
            if moved := _displaced(_places({number: page}), _places({number: other})):
                bad("SAVED_OCR_MOVED", f"page {number}: {moved} recognised line(s) are elsewhere in the file")
            for name, harmed in (("DOUBLED", other.doubled - page.doubled), ("SHOWN", other.shown - page.shown)):
                if harmed:
                    bad(f"SAVED_OCR_{name}", f"page {number}: {len(harmed)} recognised line(s) of the file")

    def _tab_detach(self, was: Obs, seen: Obs, out: Outcome, bad: Report) -> None:
        self._same_pages(was.pages, seen.pages, bad, "DETACH_CHANGED")
        self._tokens_kept(was, seen, bad)
        self._transferred = bool(self._why_unsaved(was))  # asked before the history goes
        self.undo, self.redo, self._saved_top = [], [], None  # the new window's history starts empty

    # ------------------------------------------------------------------ dirty flag and history depth

    def _why_unsaved(self, obs: Obs) -> set[str]:
        """The channels in which the document differs from its file."""
        reasons = set()
        if self._transferred:
            reasons.add("transferred")
        if (self.undo[-1] if self.undo else None) is not self._saved_top:
            reasons.add("history")
        if obs.marks != self._saved_marks:
            reasons.add("marks")
        if obs.tokens != self._saved_tokens:
            reasons.add("ocr")
        return reasons

    def _meta(self, seen: Obs, bad: Report) -> None:
        if (seen.undo, seen.redo) != (len(self.undo), len(self.redo)):
            bad("HISTORY_DEPTH", f"{len(self.undo)}/{len(self.redo)} undo/redo steps expected, {seen.undo}/{seen.redo} there")
        reasons = self._why_unsaved(seen)
        code = ""
        if reasons and not seen.dirty:
            code = "DIRTY_MISSING_OCR" if reasons == {"ocr"} else "DIRTY_MISSING"
        elif not reasons and seen.dirty:
            # Two causes: a write that was undone or saved is still counted, or a flag out of nowhere.  A stuck one keeps its name.
            stuck = self._dirty_wrong.startswith("DIRTY_SPURIOUS")
            code = self._dirty_wrong if stuck else "DIRTY_SPURIOUS_AFTER_WRITE" if self._written else "DIRTY_SPURIOUS"
        if code and code != self._dirty_wrong:  # reported at the step that made it wrong, not at every later one
            bad(code, f"unsaved: {', '.join(sorted(reasons)) or 'nothing'}; the app says {'unsaved' if seen.dirty else 'saved'}")
        # A flag stuck on "unsaved" is right by chance while there is something to save: it is still the same one after.
        if code or not (seen.dirty and self._dirty_wrong.startswith("DIRTY_SPURIOUS")):
            self._dirty_wrong = code
