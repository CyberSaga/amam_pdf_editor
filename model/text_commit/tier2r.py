"""Tier 2R: admit, prove and commit one paragraph re-set (Qt-free).

The engine's other tiers patch one show operator; this one re-sets a whole
visual paragraph (``retypeset``).  It keeps their contract: nothing is planned
or read by rendering on the live document, a candidate is proven on a scratch
copy, the live commit applies one fingerprint-gated :class:`PatchSet`, is
verified on a snapshot of the result, and is taken back on any doubt.

A preview token names what was proven, bytes included.  The commit never looks
a candidate up: it plans again on a copy of today's document and commits only
the same token.
"""
from __future__ import annotations

import hashlib
import logging
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, replace

import fitz

from model import paragraph_grouping as grouping
from model.edit_requests import StyleOverrides
from model.text_block_parsing import EditableParagraph, EditableSpan
from model.text_commit import donor_fonts, retypeset
from model.text_commit.dto import (
    CommitOutcome,
    CommitStatus,
    CommitTier,
    FontOutcome,
    FontResourceAction,
    RejectReason,
)
from model.text_commit.fonts import DocumentFontRegistry
from model.text_commit.inspect import (
    InlineAnnotationError,
    find_pages_sharing_content_stream,
    page_fingerprint,
    page_has_widgets_or_signatures,
    renumber_invariant_page_fingerprint,
    require_indirect_annotations,
)
from model.text_commit.page_pass import PagePass, build_page_pass
from model.text_commit.paragraph_source import (
    BindRefusal,
    ParagraphBindTarget,
    ParagraphSource,
    bind_paragraph,
    bind_target,
)
from model.text_commit.patch import AppliedPatch, SpliceError, StalePlanError, apply_patchset
from model.text_commit.transforms import UnsupportedPageGeometryError, page_visual_frame

logger = logging.getLogger(__name__)

TOKEN_PREFIX = "2r:"
#: The paragraphs below move down to make room; only the user can choose it.
SHIFT_PREFIX = TOKEN_PREFIX + "shift:"
#: Most paragraphs an edit may push down.
_MAX_SHIFTED = 40

_DOCUMENT_ERRORS = (RuntimeError, ValueError, fitz.mupdf.FzErrorBase)


def is_token(token: str | None) -> bool:
    return token is not None and token.startswith(TOKEN_PREFIX)


def takes(style_overrides: StyleOverrides | None, new_rect: object | None) -> bool:
    """A restyle or a drag is not a text edit in place: other paths own them."""
    return new_rect is None and not (style_overrides is not None and style_overrides.changed)


@dataclass(frozen=True)
class PreparedRetypeset:
    """A planned re-set of one paragraph, not yet proven."""

    token: str
    plan: retypeset.RetypesetPlan
    #: The page before anything is added to it.
    analysis: PagePass
    #: What the plan adds to the page.
    donors: tuple[donor_fonts.DonorFont, ...]


@dataclass(frozen=True)
class Refusal:
    """Why this tier does not take the edit.

    ``reason`` is a stable code; ``terminal`` means no other tier may answer
    in its place.  A paragraph that does not fit is the one exception
    (:attr:`one_line_may_answer`).
    """

    reason: str
    terminal: bool = False

    @property
    def one_line_may_answer(self) -> bool:
        """No room to re-set the paragraph, but a single-show tier proves its
        own room.  If it refuses too, this reason stands: a rebuild would run
        into the same neighbours."""
        return self.reason == RejectReason.REFLOW_DOES_NOT_FIT


def _refuted(failure: str, otherwise: str, *, terminal: bool) -> Refusal:
    """The refusal for a candidate :meth:`PageSession.prove` did not accept."""
    if failure == RejectReason.EDIT_PAINTS_NOTHING:
        # Another tier would change the same hidden text and call it done.
        return Refusal(failure, terminal=True)
    return Refusal(otherwise, terminal=terminal)


def refuted_preview(failure: str) -> Refusal:
    """:func:`_refuted` for a candidate that was only shown, never committed."""
    return _refuted(failure, RejectReason.VERIFICATION_FAILED, terminal=False)


# ==================================================================== targets


def paragraph_target(
    page_idx: int,
    paragraph: EditableParagraph,
    paragraphs: Sequence[EditableParagraph],
    runs: Sequence[EditableSpan],
) -> ParagraphBindTarget | None:
    """What the index says about ``paragraph``; ``None`` = not for this tier."""
    if paragraph.rotation != 0:
        return None
    by_id = {run.span_id: run for run in runs}

    def lines_of(of: EditableParagraph) -> list[grouping.VisualLine]:
        if of.rotation != 0:
            return []
        return grouping.visual_lines([by_id[r] for r in of.run_ids if r in by_id])

    own = lines_of(paragraph)
    if not own:
        return None
    others = [
        (other, lines)
        for other in paragraphs if other.paragraph_id != paragraph.paragraph_id
        for lines in [lines_of(other)] if lines
    ]
    everything = [line for lines in (own, *(lines for _p, lines in others)) for line in lines]

    def target(
        of: EditableParagraph, lines: list[grouping.VisualLine], rest: list[float]
    ) -> ParagraphBindTarget:
        marker = grouping.list_marker(lines[0])
        return bind_target(
            page_idx,
            of.text,
            lines,
            label_end=marker[1] if marker else None,
            column_right=grouping.column_measure(lines[0], everything),
            column_starts=rest,
        )

    found = target(paragraph, own, [lines[1].x0 for _p, lines in others if len(lines) > 2])
    left, right = min(line.x0 for line in own), max(line.x1 for line in own)
    below = []
    for other, lines in sorted(others, key=lambda item: item[1][0].baseline):
        if lines[0].baseline <= own[-1].baseline:
            continue
        x0, x1 = min(line.x0 for line in lines), max(line.x1 for line in lines)
        if min(x1, right) > max(x0, left):
            below.append(target(other, lines, []))
            if len(below) == _MAX_SHIFTED:
                break
            left, right = min(left, x0), max(right, x1)
    return replace(found, below=tuple(below))


# ================================================================== admission


def admit_page(doc: fitz.Document, page: fitz.Page) -> None:
    """The page-level gates every high-fidelity tier shares."""
    if page_has_widgets_or_signatures(doc, page):
        raise BindRefusal(RejectReason.SIGNED_OR_WIDGET_TARGET)
    try:
        require_indirect_annotations(page)
    except InlineAnnotationError as exc:
        raise BindRefusal(RejectReason.ANNOTATIONS_NOT_INDIRECT) from exc
    try:
        page_visual_frame(page)
    except UnsupportedPageGeometryError as exc:
        raise BindRefusal(RejectReason.PAGE_GEOMETRY_UNSUPPORTED) from exc


class PageSession:
    """One page of one scratch document, read once and planned on many times.

    ``doc`` must be a copy the caller owns: planning reads images and
    annotations, which warms MuPDF's store.
    """

    def __init__(self, doc: fitz.Document, page_number: int) -> None:
        self._doc = doc
        self._number = page_number
        self._registry = DocumentFontRegistry(doc)
        self._analysis: PagePass | None = None
        self._sources: dict[ParagraphBindTarget, ParagraphSource | BindRefusal] = {}
        self._picture: fitz.Pixmap | None = None
        self._embedded: dict[str, int] = {}

    @contextmanager
    def _with_fonts(self, fonts: Sequence[donor_fonts.DonorFont]) -> Iterator[None]:
        """The scratch page with ``fonts`` on it, and without them afterwards."""
        if not fonts:
            yield
            return
        for font in fonts:
            if font.identity not in self._embedded:
                self._embedded[font.identity] = donor_fonts.embed(self._doc, font)
        before = donor_fonts.page_text(self._doc, self.page)
        try:
            donor_fonts.add_fonts(
                self._doc, self.page, {f.name: self._embedded[f.identity] for f in fonts}
            )
            self._registry.bump_generation()
            yield
        finally:
            donor_fonts.restore_page(self._doc, self.page, before)
            self._registry.bump_generation()

    @property
    def page(self) -> fitz.Page:
        return self._doc[self._number]

    def _source(self, target: ParagraphBindTarget) -> tuple[PagePass, ParagraphSource]:
        page = self.page
        if self._analysis is None:
            admit_page(self._doc, page)
            self._analysis = build_page_pass(self._doc, page, self._registry)
        found = self._sources.get(target)
        if found is None:
            try:
                found = bind_paragraph(self._doc, page, self._analysis, target)
            except BindRefusal as refusal:
                found = refusal
            self._sources[target] = found
        if isinstance(found, BindRefusal):
            raise found
        return self._analysis, found

    def prepare(self, target: ParagraphBindTarget, new_text: str) -> PreparedRetypeset | Refusal:
        """The edit with everything around the paragraph left where it is."""

        def plan(donors: Mapping[str, str]) -> tuple[PagePass, retypeset.RetypesetPlan]:
            analysis, source = self._source(target)
            return analysis, retypeset.plan_retypeset(
                self._doc, self.page, self._registry, analysis, source, new_text, donors=donors
            )

        return self._prepared(target, TOKEN_PREFIX, plan)

    def prepare_shift(
        self, target: ParagraphBindTarget, new_text: str
    ) -> PreparedRetypeset | Refusal:
        """The edit with the fewest paragraphs below moved down to make room."""

        def plan(donors: Mapping[str, str]) -> tuple[PagePass, retypeset.RetypesetPlan]:
            analysis, source = self._source(target)
            followers: list[ParagraphSource] = []
            edit: retypeset.LaidOutEdit | None = None
            for below in target.below:
                followers.append(self._source(below)[1])
                if edit is None:
                    edit = retypeset.lay_out_edit(
                        self._doc, self.page, self._registry, analysis, source, new_text,
                        donors=donors,
                    )
                try:
                    return analysis, retypeset.plan_shift(
                        self._doc, self.page, analysis, source, new_text, edit, followers
                    )
                except retypeset.ReflowDoesNotFit:
                    continue
            raise retypeset.ReflowDoesNotFit("no room below")

        return self._prepared(target, SHIFT_PREFIX, plan)

    def prepare_pitch(
        self, targets: Sequence[ParagraphBindTarget], pitch: float
    ) -> PreparedRetypeset | Refusal:
        """Consecutive paragraphs with their lines ``pitch`` points apart."""

        def plan(_donors: Mapping[str, str]) -> tuple[PagePass, retypeset.RetypesetPlan]:
            bound = [self._source(target) for target in targets]
            analysis = bound[0][0]
            return analysis, retypeset.plan_line_pitch(
                self._doc, self.page, analysis, [source for _a, source in bound], pitch
            )

        return self._prepared(targets[0], TOKEN_PREFIX, plan)

    def _prepared(
        self,
        target: ParagraphBindTarget,
        prefix: str,
        planned: Callable[[Mapping[str, str]], tuple[PagePass, retypeset.RetypesetPlan]],
    ) -> PreparedRetypeset | Refusal:
        fonts: tuple[donor_fonts.DonorFont, ...] = ()
        try:
            try:
                analysis, plan = planned({})
            except retypeset.GlyphsMissing as lacking:
                supplied = donor_fonts.supply(
                    self._doc, self._registry.page_capabilities(self.page), lacking.missing
                )
                if supplied is None:
                    raise
                fonts, names = supplied
                with self._with_fonts(fonts):
                    analysis, plan = planned(names)
                    # Planned on the page as it was read; applied with the fonts.
                    plan = replace(plan, patchset=replace(
                        plan.patchset,
                        expected_page_fingerprint=page_fingerprint(self._doc, self.page),
                    ))
            for stream in {r.stream_xref for r in plan.patchset.replacements}:
                if find_pages_sharing_content_stream(
                    self._doc, stream_xref=stream, page_number=self._number
                ):
                    raise BindRefusal(RejectReason.SHARED_CONTENT_STREAM)
        except retypeset.ReflowDoesNotFit:
            return Refusal(RejectReason.REFLOW_DOES_NOT_FIT, terminal=True)
        except BindRefusal as refusal:
            return Refusal(refusal.reason, terminal=refusal.reason == RejectReason.NO_CHANGE)
        except _DOCUMENT_ERRORS as exc:
            logger.warning("tier2r cannot plan on this page: %s", type(exc).__name__)
            return Refusal("page_unreadable")
        return PreparedRetypeset(
            token=prefix + _digest(target, plan, analysis.fingerprint, fonts),
            plan=plan,
            analysis=analysis,
            donors=fonts,
        )

    def prove(
        self, prepared: PreparedRetypeset, look: Callable[[fitz.Page], None] | None = None
    ) -> str | None:
        """Apply on the scratch, verify, let the caller ``look``, take it back.

        ``None`` = proven, else a short diagnostic for the log.
        """
        picture = self.picture()
        with self._with_fonts(prepared.donors):
            try:
                applied = apply_patchset(
                    self._doc, self.page, prepared.plan.patchset, compress=False
                )
            except (StalePlanError, SpliceError) as exc:
                return type(exc).__name__
            try:
                page = self.page
                failure = verify(prepared, picture, self._doc, page)
                if failure is None and look is not None:
                    look(page)
                return failure
            finally:
                applied.revert(self._doc)
                donor_fonts.settle(self.page)

    def picture(self) -> fitz.Pixmap:
        """The page as it is, for comparing what lies outside the edit."""
        if self._picture is None:
            self._picture = retypeset.raster(self.page)
        return self._picture


def _digest(
    target: ParagraphBindTarget,
    plan: retypeset.RetypesetPlan,
    fingerprint: str,
    fonts: Sequence[donor_fonts.DonorFont],
) -> str:
    digest = hashlib.sha256()
    for part in (
        repr(target),
        plan.new_text,
        fingerprint,
        str(plan.patchset.page_xref),
        *(font.identity for font in fonts),
    ):
        digest.update(part.encode("utf-8", "surrogatepass"))
        digest.update(b"\x00")
    for r in plan.patchset.replacements:
        digest.update(f"{r.stream_xref}:{r.start}:{r.end}:{r.expected_stream_digest}".encode())
        digest.update(r.replacement_bytes)
        digest.update(b"\x00")
    return digest.hexdigest()


def verify(
    prepared: PreparedRetypeset, before: fitz.Pixmap, doc: fitz.Document, page: fitz.Page
) -> str | None:
    """Does ``page`` show the plan and nothing else new?  ``None`` = yes."""
    failure = retypeset.verify_retypeset(prepared.analysis, prepared.plan, doc, page)
    if failure is not None:
        return failure
    after = retypeset.raster(page)
    if before.samples == after.samples:
        # Invisible text, or something opaque on top of it (decision 48).
        return RejectReason.EDIT_PAINTS_NOTHING
    changed = retypeset.outside_changed(before, after, prepared.plan.band)
    return f"outside:{changed}" if changed else None


# ===================================================================== commit


def commit(
    doc: fitz.Document,
    page: fitz.Page,
    target: ParagraphBindTarget,
    new_text: str,
    *,
    snapshot: Callable[[], fitz.Document | None],
    token: str | None = None,
) -> CommitOutcome | Refusal:
    """Set ``target`` to ``new_text``.

    With a ``token`` only the very candidate the preview proved is committed;
    a shift token is the user's choice to move the paragraphs below.
    """
    shift = token is not None and token.startswith(SHIFT_PREFIX)
    return _commit(
        doc, page,
        lambda session: (session.prepare_shift if shift else session.prepare)(target, new_text),
        snapshot, token,
    )


def commit_line_pitch(
    doc: fitz.Document,
    page: fitz.Page,
    targets: Sequence[ParagraphBindTarget],
    pitch: float,
    *,
    snapshot: Callable[[], fitz.Document | None],
) -> CommitOutcome | Refusal:
    """Set consecutive paragraphs of one column to one line pitch."""
    return _commit(
        doc, page, lambda session: session.prepare_pitch(targets, pitch), snapshot, None
    )


def _commit(
    doc: fitz.Document,
    page: fitz.Page,
    prepare: Callable[[PageSession], PreparedRetypeset | Refusal],
    snapshot: Callable[[], fitz.Document | None],
    token: str | None,
) -> CommitOutcome | Refusal:
    """Prove the change on a copy of ``doc``, then make it on ``doc`` itself.

    ``snapshot`` returns an authenticated throwaway copy, or ``None``.
    """
    number = int(page.number or 0)
    copy = snapshot()
    if copy is None:
        return Refusal("snapshot_unavailable")
    try:
        session = PageSession(copy, number)
        prepared = prepare(session)
        if isinstance(prepared, Refusal):
            if token is not None:
                logger.info("tier2r candidate is gone: %s", prepared.reason)
                return Refusal(RejectReason.PREVIEW_STALE, terminal=True)
            return prepared
        if token is not None and prepared.token != token:
            return Refusal(RejectReason.PREVIEW_STALE, terminal=True)
        if prepared.plan.patchset.page_xref != page.xref:
            return Refusal(RejectReason.TIER2R_COMMIT_FAILED, terminal=True)
        failure = session.prove(prepared)
        if failure is not None:
            logger.info("tier2r candidate refuted on scratch: %s", failure)
            return _refuted(
                failure, RejectReason.TIER2R_COMMIT_FAILED, terminal=token is not None
            )
        before = session.picture()
    finally:
        copy.close()

    page_before = donor_fonts.page_text(doc, page) if prepared.donors else ""
    applied: AppliedPatch | None = None

    def take_back() -> None:
        """Undo all this commit wrote to ``doc``: the stream, then the page.

        Every way out of the commit that is not a success comes through here,
        whatever was raised and wherever: a patched stream is never left
        behind for the caller to find (it has no handle to revert with).
        """
        try:
            if applied is not None:
                applied.revert(doc)
        finally:
            if prepared.donors:
                donor_fonts.restore_page(doc, page, page_before)

    xrefs: dict[str, int] = {}
    absent = None
    try:
        patchset = prepared.plan.patchset
        if prepared.donors:
            if page_fingerprint(doc, page) != prepared.analysis.fingerprint:
                raise StalePlanError("the page is not the one that was planned on")
            (stream,) = {r.stream_xref for r in patchset.replacements}
            absent = renumber_invariant_page_fingerprint(doc, page, elide_stream_xref=stream)
            xrefs = {font.name: donor_fonts.embed(doc, font) for font in prepared.donors}
            donor_fonts.add_fonts(doc, page, xrefs)
            # The very same page, plus the fonts just added.
            patchset = replace(patchset, expected_page_fingerprint=page_fingerprint(doc, page))
        applied = apply_patchset(doc, page, patchset)
        donor_fonts.settle(doc[number])
    except (StalePlanError, SpliceError) as exc:
        take_back()
        logger.info("tier2r plan is stale on the live page: %s", type(exc).__name__)
        return Refusal(RejectReason.PREVIEW_STALE, terminal=True)
    except BaseException:
        take_back()
        raise
    donors = None
    try:
        failure = _verify_live(prepared, before, snapshot, number)
        if failure is None and prepared.donors:
            donors = donor_fonts.record(doc, page, prepared.donors, xrefs, page_before, absent)
    except StalePlanError as exc:
        failure = str(exc)
    except BaseException:
        take_back()
        raise
    if failure is not None:
        take_back()
        logger.warning("tier2r live verification failed, reverted: %s", failure)
        return _refuted(failure, RejectReason.TIER2R_COMMIT_FAILED, terminal=True)
    return CommitOutcome(
        status=CommitStatus.COMMITTED,
        tier=CommitTier.TIER2R_PARAGRAPH_RESET,
        fallback_chain=(),
        warnings=(),
        font_outcomes=_font_outcomes(prepared, doc, page),
        verified_properties=("glyphs", "placement", "outside_raster", "reopen"),
        degraded_reason=None,
        allows_external_reflow=False,
        decision_chain=("tier2r:committed",),
        donors=donors,
    )


def _verify_live(
    prepared: PreparedRetypeset,
    before: fitz.Pixmap,
    snapshot: Callable[[], fitz.Document | None],
    number: int,
) -> str | None:
    result = snapshot()
    if result is None:
        return "snapshot_unavailable"
    try:
        return verify(prepared, before, result, result[number])
    finally:
        result.close()


def _font_outcomes(
    prepared: PreparedRetypeset, doc: fitz.Document, page: fitz.Page
) -> tuple[FontOutcome, ...]:
    """Fonts the page had, and those added from the very face it is set in."""
    added = {font.name for font in prepared.donors}
    xrefs = {str(font[4]): int(font[0]) for font in doc.get_page_fonts(page.number)}
    return tuple(
        FontOutcome(
            resource_name=name,
            source_font_xref=xrefs.get(name, 0),
            written_font_xref=xrefs.get(name, 0),
            action=(
                FontResourceAction.VALIDATED_FACE_EMBEDDED if name in added
                else FontResourceAction.SOURCE_RESOURCE_REUSED
            ),
        )
        for name in sorted({glyph.font for glyph in prepared.plan.glyphs})
    )
