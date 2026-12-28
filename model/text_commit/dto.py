"""Immutable DTOs shared across the text-commit engine.

Qt-free by construction (model layer). View-facing request/report types
live in ``model/edit_requests.py``; these are engine-internal contracts.
"""
from __future__ import annotations

import logging
from collections.abc import Mapping
from dataclasses import dataclass
from enum import Enum, IntEnum
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from model.text_commit.donor_fonts import DonorRecord

logger = logging.getLogger(__name__)


class RejectReason:
    """Stable reason codes for refusing a high-fidelity mapping or plan.

    These strings are telemetry- and UI-facing contracts: rename only with
    a migration.  A refusal always carries one of these — never a guess.
    """

    MALFORMED_STREAM = "malformed_stream"
    NO_MATCH = "no_source_match"
    AMBIGUOUS_MATCH = "ambiguous_source_match"
    EVIDENCE_MISMATCH = "evidence_mismatch"
    TARGET_IN_FORM_XOBJECT = "target_in_form_xobject"
    UNSUPPORTED_TEXT_STATE = "unsupported_text_state"
    UNTRACKED_ADVANCE = "untracked_advance"
    UNDECODABLE_TARGET = "undecodable_target"
    FONT_TYPE3 = "font_type3"
    FONT_UNSUPPORTED_ENCODING = "font_unsupported_encoding"
    FONT_CUSTOM_DIFFERENCES = "font_custom_differences"
    FONT_FACE_UNAVAILABLE = "font_face_unavailable"
    FONT_WIDTHS_INCOMPLETE = "font_widths_incomplete"
    NOT_SINGLE_LITERAL_TJ = "not_single_literal_tj"
    MULTI_SPAN_TARGET = "multi_span_target"
    # The engine's own target string was assembled by joining word runs and
    # could not be found in the stream.  Distinct from NO_MATCH, which
    # asserts the *document* lacks the text: here the reconstruction is the
    # suspect, because run parsing strips whitespace and cannot reproduce a
    # source gap wider than one space.
    TARGET_RECONSTRUCTION_UNVERIFIED = "target_reconstruction_unverified"
    STYLE_OVERRIDE_PRESENT = "style_override_present"
    GEOMETRY_OVERRIDE_PRESENT = "geometry_override_present"
    MULTILINE_REPLACEMENT = "multiline_replacement"
    EMPTY_REPLACEMENT = "empty_replacement"
    NO_CHANGE = "no_change"
    ADVANCE_MISMATCH = "advance_mismatch"
    ENCODING_FAILED = "encoding_failed"
    SIGNED_OR_WIDGET_TARGET = "signed_or_widget_target"
    PENDING_MAINTENANCE = "pending_page_maintenance"
    VERIFICATION_FAILED = "verification_failed"
    STALE_PLAN = "stale_plan"
    # UI step 5 (apply by token): the request carried a preview token, but
    # the candidate it names no longer re-binds to the same show on the live
    # page (page/stream xref, op/string range, fingerprint), or a cache miss
    # re-prepared to a DIFFERENT token (or to a refusal).  Terminal: the
    # caller refuses PREVIEW_STALE and never falls back to another engine.
    PREVIEW_STALE = "preview_stale"
    # Task 11 Slice 1 (Tier 1 kern-compensated transplant): each is a NEW
    # name on purpose (Task 10a, TODOS.md:418) -- reusing an existing reason
    # with existing emission sites lets a test survive deletion of its own
    # gate.
    UNSUPPORTED_SHOW_OPERATOR = "unsupported_show_operator"
    SHARED_CONTENT_STREAM = "shared_content_stream"
    DUPLICATE_SOURCE_PAINTER = "duplicate_source_painter"
    GROWTH_REGION_NOT_BLANK = "growth_region_not_blank"
    GROWTH_OUTSIDE_PAGE = "growth_outside_page"
    FONT_RESOURCE_NOT_PROVEN = "font_resource_not_proven"
    # Slice I1 / G1' (plans/true-text-i1.md): an embedded simple font with no
    # /Encoding is drawn through its program's built-in encoding; the planner
    # refuses when the program itself cannot prove the glyph of a REPLACEMENT
    # code (name/cmap disagreement, empty outline, partial table).
    FONT_BUILTIN_ENCODING_UNPROVEN = "font_builtin_encoding_unproven"
    # Task 12 P0-A: replay refused to tokenize a page whose decoded content
    # streams exceed the safe-replay budget (the lexer materializes ~0.77
    # tokens per byte).  A resource refusal, not a stream-shape verdict --
    # it must never be collapsed into MALFORMED_STREAM or NO_MATCH.
    CONTENT_STREAM_TOO_LARGE = "content_stream_too_large_for_safe_replay"
    # Task 12 P0-D (CID/Type0 single-hex-Tj slice): one stable code per
    # independent evidence gate, adopted VERBATIM from the red contract in
    # test_scripts/test_text_commit_cid_hex_tj.py (which keeps its own
    # literal constants on purpose — a rename here must fail those tests,
    # never silently follow). The funnel attributes losses by layer:
    # encoding form / descendant / embedding / ToUnicode / reverse map /
    # CIDToGID / GID / glyph repertoire / width.
    TYPE0_ENCODING_UNSUPPORTED = "type0_encoding_unsupported"
    TYPE0_DESCENDANT_UNSUPPORTED = "type0_descendant_unsupported"
    TYPE0_FONT_NOT_EMBEDDED = "type0_font_not_embedded"
    TYPE0_TOUNICODE_MISSING = "type0_tounicode_missing"
    TYPE0_TOUNICODE_UNPARSEABLE = "type0_tounicode_unparseable"
    TYPE0_TOUNICODE_MULTICHAR = "type0_tounicode_multichar"
    TYPE0_TOUNICODE_AMBIGUOUS = "type0_tounicode_ambiguous"
    TYPE0_UNICODE_UNMAPPED = "type0_unicode_unmapped"
    TYPE0_SOURCE_BYTES_NOT_REPRODUCED = "type0_source_bytes_not_reproduced"
    TYPE0_CIDTOGID_UNREADABLE = "type0_cidtogid_unreadable"
    TYPE0_CID_OUT_OF_MAP_RANGE = "type0_cid_out_of_map_range"
    TYPE0_GID_ZERO = "type0_gid_zero"
    TYPE0_GID_BEYOND_GLYPH_COUNT = "type0_gid_beyond_glyph_count"
    TYPE0_GLYPH_MISSING = "type0_glyph_missing"
    TYPE0_WIDTH_UNPROVABLE = "type0_width_unprovable"
    # Task 13 Priority 1 (marked-content admission): one code per
    # independent gate, adopted VERBATIM from the red contract in
    # test_scripts/test_text_commit_mc_admission.py (which keeps its own
    # literal constants on purpose).  The blanket "inside a marked-content
    # sequence" UNSUPPORTED_TEXT_STATE rejection is replaced by these.
    # Admitted since T16-4X S2 besides a default-visible /OC layer: tagged
    # content (/MCID), artifacts and bare BMC wrappers whose property keys are
    # all inert.  "Not pure layer" now reads "carries more than that"; the
    # code string is telemetry and stays.
    MC_WRAPPER_NOT_PURE_LAYER = "mc_wrapper_not_pure_layer"
    # A named /Properties target of a non-/OC wrapper that is missing,
    # unreadable or not a dictionary.
    MC_PROPERTIES_UNRESOLVED = "mc_properties_unresolved"
    MC_LAYER_NOT_DEFAULT_VISIBLE = "mc_layer_not_default_visible"
    MC_MALFORMED_PAIRING = "mc_malformed_pairing"
    MC_SPLICE_CROSSES_WRAPPER_BOUNDARY = "mc_splice_crosses_wrapper_boundary"
    # Task 13 Priority 2 (rotated-TRM admission): one code per independent
    # shape/direction gate, adopted VERBATIM from the red contract in
    # test_scripts/test_text_commit_trm_admission.py (which keeps its own
    # literal constants on purpose).  The blanket "matrix is rotated,
    # sheared, reflected, or non-uniformly scaled" UNSUPPORTED_TEXT_STATE
    # rejection is replaced by these: only the census-locked quarter-turn
    # family (positive-orientation uniform rotation+scale with a cardinal
    # visual baseline) is admitted.  Attribution follows the FIXED gate
    # precedence in model/text_commit/transforms.py — finite → singular →
    # absolute scale floor → orientation → orthogonality → equal norms →
    # cardinal direction — so telemetry can never drift.  Plan section 2.C
    # (2026-09-29) narrows TRM_REFLECTED: an orthogonal uniform mirror with a
    # cardinal visual baseline and a fill-only ``0 Tr`` is admitted too (Tier
    # 0 equal-advance only, see TRM_REFLECTED_ADVANCE_CHANGE below); every
    # other mirror keeps TRM_REFLECTED, whatever its second defect.
    TRM_NON_FINITE = "trm_non_finite"
    TRM_SINGULAR = "trm_singular"
    TRM_SCALE_BELOW_FLOOR = "trm_scale_below_floor"
    TRM_REFLECTED = "trm_reflected"
    TRM_SHEARED = "trm_sheared"
    TRM_NON_UNIFORM_SCALE = "trm_non_uniform_scale"
    TRM_ROTATION_NOT_QUARTER_TURN = "trm_rotation_not_quarter_turn"
    # Plan section 2.C (2026-09-29): a mirrored TRM that passes every other
    # gate (finite, non-singular, orthogonal, uniform |scale|, cardinal
    # visual baseline, fill-only ``0 Tr``) is admitted -- but ONLY as Tier
    # 0's equal-advance string-operand splice.  A replacement whose advance
    # differs (or is not provable exactly from declared widths) is refused
    # with this NEW name rather than ``ADVANCE_MISMATCH``, which would
    # escalate to Tier 1's whole-operator transplant and grown verify box
    # -- growth geometry no mirrored show has been proven against.  A new
    # name for the Task 11 reason: reusing ``TRM_REFLECTED`` (emitted by the
    # binder) would let this planner gate be deleted unnoticed.
    TRM_REFLECTED_ADVANCE_CHANGE = "trm_reflected_advance_change"
    # Task 15 P4-B2 (review "sol" F2): the page's user-space -> visual
    # transform could not be PROVEN against the page MuPDF renders --
    # a /CropBox that does not intersect the /MediaBox, or a /UserUnit that
    # is not a positive finite scale.  Distinct from every trm_* code: the
    # defect is the PAGE's geometry, not the show operator's matrix, and it
    # refuses the candidate before any geometry is derived from it.
    PAGE_GEOMETRY_UNSUPPORTED = "page_geometry_unsupported"
    # T16-4X S1 (single-item ``TJ`` admission): three NEW names, because the
    # single ``NOT_SINGLE_LITERAL_TJ`` code covered three independent
    # verdicts and reusing it would let any of these gates be deleted
    # without a test noticing (the Task 11 note above).
    #   * TJ_MULTI_ITEM_ARRAY -- RETIRED 2026-12-24 by S4 (``tj_run.py`` edits
    #     multi-item arrays); no emission site.  Kept declared so recorded
    #     evidence still parses; never rename or reuse it.
    #   * TJ_LEADING_KERN_UNPROVEN -- a kern before the item displaces the
    #     ink from ``ShowOp.origin_user``, which the painter core quad and
    #     the ``target_bbox`` fallback both assume is where the ink starts.
    #   * TJ_ITEM_RELEX_FAILED -- the operand byte range does not re-lex to
    #     the recorded operand: an integrity failure, distinct from the
    #     operand-scope refusal, and never papered over as one.
    #   * TJ_KERN_IN_TIER1_RANGE -- RETIRED 2026-12-24 by S4: Tier 1 used to
    #     replace the whole operator and would have deleted the array's kerns;
    #     the "tj_run" grammar keeps them.  Kept declared, as above.
    #   * TJ_RUN_ALIGNMENT_UNPROVEN (S4) -- the edit would swallow a kern wide
    #     enough to be a visible gap, or an item boundary splits a code.
    #   * TJ_KERN_SUM_UNPROVEN (S4) -- the array's kerns, or their sum, are not
    #     finite, so no compensation can be computed.
    TJ_RUN_ALIGNMENT_UNPROVEN = "tj_run_alignment_unproven"
    TJ_KERN_SUM_UNPROVEN = "tj_kern_sum_unproven"
    TJ_MULTI_ITEM_ARRAY = "tj_multi_item_array"
    TJ_LEADING_KERN_UNPROVEN = "tj_leading_kern_unproven"
    TJ_ITEM_RELEX_FAILED = "tj_item_relex_failed"
    TJ_KERN_IN_TIER1_RANGE = "tj_kern_in_tier1_range"
    # T16-4X S1 (render-mode ladder + mode-2 stroke-pen proof, tandem plan
    # Steps 7-8): two NEW names, for the same reason as every block above --
    # ``UNSUPPORTED_TEXT_STATE`` already has several emission sites, so a
    # pen refusal spelled with it could survive deletion of the pen proof by
    # tripping the render-mode rung instead.  The two are NOT one code:
    #   * STROKE_BOUND_UNPROVEN -- the pen itself is not knowable.  A ``0 w``
    #     hairline (device-thinnest, which a half-pen bound understates), a
    #     non-finite width or miter limit, an ExtGState whose resource dict
    #     or object cannot be read, or a name the page does not declare.
    #     The document may well be fine; the EVIDENCE is missing.
    #   * STROKE_BOUND_TOO_LARGE -- the pen IS proven, and proven too fat:
    #     ``abs(w) * max(M, 1.0) > 0.5 * font_size``.  A halo that wide
    #     leaves V0d's diff proof exempting more page than it verifies, so
    #     the show is refused rather than admitted with a useless proof.
    # Splitting them keeps the funnel honest: "we could not read the pen" and
    # "we read it and it is out of scope" are different corpus problems.
    STROKE_BOUND_UNPROVEN = "stroke_bound_unproven"
    STROKE_BOUND_TOO_LARGE = "stroke_bound_too_large"

    # T16-4X S10 (inline /Annots dictionaries): the page lists an annotation
    # as an inline dictionary, not an indirect reference.  It has no xref, so
    # V0b's xref-keyed "annotations untouched" proof cannot identify it, and
    # PyMuPDF's ``page.annots()`` raises AttributeError on it.  A page-shape
    # refusal like SIGNED_OR_WIDGET_TARGET -- never VERIFICATION_FAILED, which
    # would claim a candidate was tried and refuted.
    ANNOTATIONS_NOT_INDIRECT = "annotations_not_indirect"

    # Tier 2R (plans/paragraph-grouping-reflow.md part C): the re-set
    # paragraph would run into what lies below it (only the single-show tiers
    # may answer instead, never the rebuild), its commit was refuted and taken
    # back, or the page would look the same (hidden text).  The last two are
    # terminal once a candidate was drawn: no other tier may answer instead.
    REFLOW_DOES_NOT_FIT = "reflow_does_not_fit"
    LINE_PITCH_DOES_NOT_FIT = "line_pitch_does_not_fit"
    TIER2R_COMMIT_FAILED = "tier2r_commit_failed"
    EDIT_PAINTS_NOTHING = "edit_paints_nothing"


# T16-4X S1 (X3, "one splice primitive, three grammars, one proof
# dispatch"): the grammar a ``PreparedEdit``'s byte range obeys.  Declared
# here, beside the reason codes, because the planner LABELS the splice and
# the verifier DISPATCHES on the label, and a shared literal in two modules
# is how the two drift apart.  ``"string_fragment"`` (S5) and ``"tj_run"``
# (S4) join it as their proof arms land; the verifier refuses any kind it
# does not know, so an unimplemented grammar can never be admitted early.
SPLICE_KIND_STRING_TOKEN = "string_token"
# T16-4X S1 review L1.  Tier 1 replaces the WHOLE show operator
# (``op_start:op_end`` -> ``[(new) K] TJ``, ``patch.
# build_kern_compensated_transplant``) -- a different grammar from Tier 0's
# single string operand, yet ``_build_tier1`` used to leave
# ``PreparedEdit.splice_kind`` on its ``"string_token"`` default.  Harmless
# only for as long as ``verify._target_operator_failure`` branches on TIER
# before it reads the label; named here so the two dispatches agree, and so
# a Tier 1 candidate can never collide with a string-token one in the plan
# token (which folds this value).
SPLICE_KIND_WHOLE_OPERATOR = "whole_operator"
# T16-4X S4 (lane A3, 2026-12-24): a run of string items of a ``TJ`` array
# replaced by ``STRING <kept items, verbatim> NUMBER`` (``tj_run.py``).  The
# brackets, every kept item and every kern outside the rewritten run stay
# byte-identical, and the NUMBER is exactly the displacement the replaced bytes
# lost.  A second Tier 1 edit of the ``[(new) K] TJ`` Tier 1 itself writes is
# the one-item case.
SPLICE_KIND_TJ_RUN = "tj_run"


class CommitStatus(str, Enum):
    COMMITTED = "committed"
    DEGRADED_COMMITTED = "degraded_committed"
    REJECTED = "rejected"
    STALE_PLAN = "stale_plan"
    FAILED = "failed"


class CommitTier(IntEnum):
    TIER0_LOSSLESS_STREAM_PATCH = 0
    TIER1_REBUILD_WITH_VALIDATED_FACE = 1
    TIER2_LEGACY = 2
    # Tried before every other tier; the number is a name, not a rank.
    TIER2R_PARAGRAPH_RESET = 3


# The tiers whose commit is byte-provable and undo-reversible via a single
# validated PatchSet -- as opposed to Tier 2 (legacy redact+reinsert), whose
# undo/redo can only replay a lossier page-level snapshot. Consulted by
# edit_commands.py's reversal-capture gate so a Tier 1 commit gets the same
# high-fidelity undo/redo path as Tier 0.
HIGH_FIDELITY_TIERS: tuple[CommitTier, ...] = (
    CommitTier.TIER0_LOSSLESS_STREAM_PATCH,
    CommitTier.TIER1_REBUILD_WITH_VALIDATED_FACE,
    CommitTier.TIER2R_PARAGRAPH_RESET,
)


class FontResourceAction:
    """How the committed text's font resource relates to the source font.

    No substitution is ever silent: every commit reports one of these per
    style run, and anything but SOURCE_RESOURCE_REUSED surfaces in the UI.
    """

    SOURCE_RESOURCE_REUSED = "source_resource_reused"
    VALIDATED_FACE_EMBEDDED = "validated_face_embedded"
    SYSTEM_FACE_SUBSTITUTED = "system_face_substituted"
    LEGACY_BASE14_SUBSTITUTED = "legacy_base14_substituted"


@dataclass(frozen=True)
class FontOutcome:
    resource_name: str
    source_font_xref: int
    written_font_xref: int | None
    action: str  # a FontResourceAction constant
    missing_glyphs: str = ""


@dataclass(frozen=True)
class CommitOutcome:
    """Full, honest record of what one commit did (stored in history)."""

    status: CommitStatus
    tier: CommitTier | None
    fallback_chain: tuple[str, ...]
    warnings: tuple[str, ...]
    font_outcomes: tuple[FontOutcome, ...]
    verified_properties: tuple[str, ...]
    degraded_reason: str | None
    allows_external_reflow: bool
    # Tier decision trail for SUCCESSFUL tiered commits, reason codes only
    # (never document data): ("tier0:committed",) for a direct Tier 0
    # commit, ("tier0:rejected:advance_mismatch", "tier1:committed") for an
    # escalated one. Empty on legacy and failure outcomes — failure
    # attribution stays in fallback_chain, which remains reserved for true
    # fidelity degrades (Task 12 Step 7 cleanup).
    decision_chain: tuple[str, ...] = ()
    #: Tier 2R: the fonts this commit added to the page (plain data), for the
    #: undo that takes them out again and the redo that puts them back.
    donors: DonorRecord | None = None


_ENGINE_VALUES = ("tiered",)
# Retired 2026-11 (plans/retire-legacy-engine-option.md): a stored value logs a
# warning naming it and runs tiered; the constructor refuses it.
_RETIRED_ENGINES = ("legacy", "shadow")
# Slice 2 of the same plan (2026-11, ruling O3): the tokenless CSS preview
# (``TEXT_COMMIT_PREVIEW=legacy``) is retired the same way.  The only lever
# left for it is the view-level flag ``PDFView.set_text_plan_preview_required``.
_PREVIEW_VALUES = ("plan",)
_RETIRED_PREVIEWS = ("legacy",)


@dataclass(frozen=True)
class TextCommitSettings:
    """Qt-free feature-flag DTO, injected into PDFModel at composition.

    One commit engine remains: ``"tiered"``.  The ``TEXT_COMMIT_ENGINE``
    kill switch (``legacy`` = the redact+reinsert engine, ``shadow`` = legacy
    plus a classification log line) was retired in 2026-11
    (plans/retire-legacy-engine-option.md; PITFALLS "A kill switch kept "for
    safety" outlived its reason and became a second, unconsented write path"):
    it reached ``_apply_redact_insert`` without the consent, ``rebuild_paint``,
    the glyph-loss acknowledgement and the signed/widget hard reject.  The
    rebuild stays available per edit through the explicit consent
    (改用重建文字, ``EditTextRequest.allow_rebuild``).

    - ``engine`` accepts only ``"tiered"``; the constructor raises
      ``ValueError`` for anything else.  A stored
      ``TEXT_COMMIT_ENGINE=legacy|shadow`` logs a warning naming the retired
      value and runs tiered -- never a crash at launch.
    - ``TEXT_COMMIT_TELEMETRY`` (read only by the shadow engine) is never
      parsed and has no effect, but a stored value logs a warning telling the
      user to remove it (owner ruling 2026-11-04; unlike
      ``TEXT_COMMIT_CONFIRM_DEGRADE`` before it, which stays silent).
    - ``preview`` accepts only ``"plan"`` (slice 2 of the same plan, ruling
      O3: ``"legacy"`` was the tokenless CSS preview whose Apply committed a
      freshly prepared candidate instead of the one the user saw verified).
      The constructor raises ``ValueError`` for anything else; a stored
      ``TEXT_COMMIT_PREVIEW=legacy`` logs a warning naming the retired value
      and runs the plan preview.  Tests that need the tokenless editor clear
      the view-level flag ``PDFView.set_text_plan_preview_required`` after
      ``PDFController.activate()`` (``test_scripts/preview_levers.py``).

    Critique step 12 (2026-10-02) made the accepted configuration the
    shipped one: Tier 1 (``max_tier=1``) and the plan preview
    (``preview="plan"``: the inline Apply commits the verified preview by
    token).  Strict refusal stays an explicit opt-in.

    Stored values: these settings are stored ONLY as TEXT_COMMIT_*
    environment variables, and an explicitly set variable always wins -- the
    flip changes defaults, never a stored value (``TEXT_COMMIT_MAX_TIER=0``
    keeps Tier 0) -- except a retired engine or preview value.  An invalid
    value falls back to the default.  The preview default no longer follows
    the engine (one engine is left): it is ``"plan"``.
    """

    engine: str = "tiered"
    max_tier: int = 1
    strict: bool = False
    preview: str = "plan"
    # Paragraphs by the visual line in the text index, and Tier 2R for edits of
    # them (plans/paragraph-grouping-reflow.md).  ``TEXT_COMMIT_PARAGRAPH=1``.
    # Off: the index and every edit are byte-for-byte what they were.
    paragraph_grouping: bool = False
    # ``confirm_degrade`` (the P0-C consent opt-in) was retired in UI step 7:
    # a tiered refusal is now final unless the REQUEST carries the explicit
    # rebuild consent (``EditTextRequest.allow_rebuild``); the Controller
    # passes the confirm callback only for such a request.

    def __post_init__(self) -> None:
        if self.engine not in _ENGINE_VALUES:
            raise ValueError(
                f"TextCommitSettings.engine={self.engine!r} is not supported: only "
                "'tiered' remains (the legacy and shadow engine options were retired)"
            )
        if self.preview not in _PREVIEW_VALUES:
            raise ValueError(
                f"TextCommitSettings.preview={self.preview!r} is not supported: only "
                "'plan' remains (the legacy CSS preview option was retired)"
            )

    @classmethod
    def from_env(cls, env: Mapping[str, str]) -> TextCommitSettings:
        """Parse TEXT_COMMIT_* variables; invalid values fall back loudly."""

        def _choice(name: str, valid: tuple[str, ...], default: str) -> str:
            value = env.get(name, default)
            if value not in valid:
                logger.warning("%s=%r invalid; using %r", name, value, default)
                return default
            return value

        def _flag(name: str) -> bool:
            value = env.get(name, "0")
            if value not in ("0", "1"):
                logger.warning("%s=%r invalid; using 0", name, value)
                return False
            return value == "1"

        default_max_tier = str(cls.max_tier)
        max_tier_raw = env.get("TEXT_COMMIT_MAX_TIER", default_max_tier)
        if max_tier_raw not in ("0", "1"):
            logger.warning(
                "TEXT_COMMIT_MAX_TIER=%r invalid; using %s",
                max_tier_raw,
                default_max_tier,
            )
            max_tier_raw = default_max_tier

        stored_engine = env.get("TEXT_COMMIT_ENGINE")
        if stored_engine in _RETIRED_ENGINES:
            logger.warning(
                "TEXT_COMMIT_ENGINE=%r is retired; using 'tiered' "
                "(a rebuild is available per edit through 改用重建文字)",
                stored_engine,
            )
            engine = "tiered"
        else:
            engine = _choice("TEXT_COMMIT_ENGINE", _ENGINE_VALUES, "tiered")
        if "TEXT_COMMIT_TELEMETRY" in env:
            logger.warning(
                "TEXT_COMMIT_TELEMETRY is retired and has no effect; "
                "remove it from your environment"
            )
        stored_preview = env.get("TEXT_COMMIT_PREVIEW")
        if stored_preview in _RETIRED_PREVIEWS:
            logger.warning(
                "TEXT_COMMIT_PREVIEW=%r is retired; using 'plan' "
                "(the inline Apply commits the verified preview by token)",
                stored_preview,
            )
            preview = "plan"
        else:
            preview = _choice("TEXT_COMMIT_PREVIEW", _PREVIEW_VALUES, "plan")
        return cls(
            engine=engine,
            max_tier=int(max_tier_raw),
            strict=_flag("TEXT_COMMIT_STRICT"),
            preview=preview,
            paragraph_grouping=_flag("TEXT_COMMIT_PARAGRAPH"),
        )


def is_real_fallback_commit(outcome: CommitOutcome | None) -> bool:
    """True when ``outcome`` is a commit that genuinely fell back from an
    attempted higher-fidelity tier to the rebuild -- chain
    ``("tier0:<reason>", "legacy")``.  A bare ``("legacy",)`` chain is excluded:
    the retired legacy engine option recorded it for every edit, and the
    DTO-level tests still build it through ``legacy_commit_outcome()``; no
    product path records it since the rebuild outcome carries the chain its
    consent prompt showed (plans/retire-legacy-engine-option.md, P7).
    Shared by the Controller's degrade-notice gate
    (``PDFController._is_notifiable_degrade``) and ``EditTextCommand``'s
    redo-reprompt gate (Task 12 P0-C) so the two decisions about the same
    outcome shape can never drift apart."""
    return (
        outcome is not None
        and outcome.status is CommitStatus.DEGRADED_COMMITTED
        and outcome.fallback_chain != ("legacy",)
    )


def legacy_commit_outcome() -> CommitOutcome:
    """Outcome describing a legacy redact+reinsert commit (Tier 2)."""
    return CommitOutcome(
        status=CommitStatus.DEGRADED_COMMITTED,
        tier=CommitTier.TIER2_LEGACY,
        fallback_chain=("legacy",),
        warnings=("legacy_engine_fidelity_untracked",),
        font_outcomes=(),
        verified_properties=("text_similarity",),
        degraded_reason="legacy_redact_reinsert",
        allows_external_reflow=True,
    )


def rejected_commit_outcome(reason: str | None, *, tier: str = "tier0") -> CommitOutcome:
    """Outcome of an edit ``tier`` refused with ``reason`` and nothing else ran
    (zero mutation, no legacy fallback)."""
    return CommitOutcome(
        status=CommitStatus.REJECTED,
        tier=None,
        fallback_chain=(f"{tier}:{reason}",),
        warnings=(),
        font_outcomes=(),
        verified_properties=(),
        degraded_reason=reason,
        allows_external_reflow=False,
    )


@dataclass(frozen=True)
class StreamReplacement:
    """One byte-range replacement in a decoded content stream.

    ``start``/``end`` are offsets into the *decoded* stream bytes of
    ``stream_xref`` as they were when the plan was prepared.
    ``expected_bytes`` must equal the source slice and
    ``expected_stream_digest`` the SHA-256 of the whole decoded stream at
    apply time, otherwise the splice refuses to run (stale plan).
    """

    stream_xref: int
    start: int
    end: int
    expected_bytes: bytes
    replacement_bytes: bytes
    expected_stream_digest: str
