from __future__ import annotations

import copy
import dataclasses
import errno
import hashlib
import itertools
import logging
from abc import ABC, abstractmethod
from collections.abc import Callable, Iterable
from contextlib import nullcontext
from enum import Enum
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

import fitz

from model import doc_bytes
from model.text_commit.dto import (
    HIGH_FIDELITY_TIERS,
    CommitOutcome,
    CommitStatus,
    RejectReason,
    is_real_fallback_commit,
)
from model.page_snapshot import PageSnapshotStale
from model.text_commit.donor_fonts import DonorRecord, attach, detach, page_text, restore_page
from model.text_commit.inspect import (
    StreamStorage,
    capture_stream_storage,
    find_pages_sharing_content_stream,
    page_fingerprint,
    read_page_streams,
    renumber_invariant_page_fingerprint,
    restore_stream_storage,
)
from model.text_commit.patch import (
    PatchSet,
    SpliceError,
    StalePlanError,
    apply_patchset,
    build_reversal_patchset,
)

if TYPE_CHECKING:
    # 避免循環 import：只在型別檢查期間引入 PDFModel
    from model.edit_requests import RebuildConsent

logger = logging.getLogger(__name__)

# Read/write failures a retained-patch replay converts into "stale" (never
# escaping undo()/redo()).  ``StalePlanError``/``SpliceError`` are handled
# separately: they are raised before any mutation.
_REPLAY_READ_ERRORS = (RuntimeError, OSError, fitz.mupdf.FzErrorBase)


def _rekeyed_patchset(
    patchset: PatchSet, *, page_xref: int, stream_xref: int, fingerprint: str
) -> PatchSet:
    """``patchset`` (exactly one replacement) keyed to another page / stream
    numbering and expecting ``fingerprint`` instead."""
    return dataclasses.replace(
        patchset,
        page_xref=page_xref,
        replacements=(dataclasses.replace(patchset.replacements[0], stream_xref=stream_xref),),
        expected_page_fingerprint=fingerprint,
    )


class EditTextResult(str, Enum):
    SUCCESS = "success"
    NO_CHANGE = "no_change"
    TARGET_BLOCK_NOT_FOUND = "target_block_not_found"
    TARGET_SPAN_NOT_FOUND = "target_span_not_found"
    # V2 strict mode: the edit failed every enabled high-fidelity tier and
    # the degraded legacy engine is not permitted to run. No mutation happened.
    REJECTED_STRICT = "rejected_strict"
    # V2 hard-reject boundary: signed documents / widget-bearing pages are
    # categorically refused for the tiered engine, in strict *or*
    # non-strict mode. No mutation happened.
    REJECTED_UNSUPPORTED = "rejected_unsupported"
    # V2 redo safety: a Tier 0 commit's retained forward patch no longer
    # matches the current page fingerprint (the document changed since the
    # commit it is replaying). Redo refused; zero mutation happened.
    STALE_PLAN = "stale_plan"
    # V2 undo safety: a high-fidelity tier commit's retained inverse patch
    # is fingerprint-stale. Undo refused; zero mutation; command retained.
    # Never falls back to page-snapshot restore for these commands.
    STALE_UNDO = "stale_undo"
    # P0-C phase 2: a tiered attempt genuinely fell back to the legacy
    # engine and the user declined the pre-mutation consent prompt. Zero
    # mutation happened -- this is not an error and must not produce an
    # error toast (see PDFController._edit_result_to_message).
    FALLBACK_DECLINED = "fallback_declined"
    # UI step 4: the request named a source show (``source_ref``) that the
    # commit side could not re-derive at the resolved target -- a twin, a
    # stale view, or a group that no longer proves. Refused before any tier
    # or legacy attempt; zero mutation.
    TARGET_SOURCE_MISMATCH = "target_source_mismatch"
    # UI step 5 (apply by token): the inline Apply requires a verified
    # preview token (``EditTextRequest.requires_preview_token``) and the
    # request carries none. Refused before any tier or legacy attempt; zero
    # mutation. Not an error: the preview is still being computed.
    PREVIEW_PENDING = "preview_pending"
    # UI step 5: the request's token no longer names the candidate the live
    # page would commit (another show, a changed page, a different text).
    # Refused with zero mutation; never a legacy fallback.
    PREVIEW_STALE = "preview_stale"
    # UI step 7 (no silent legacy): the tiered engine refused and the
    # request carries no explicit rebuild consent (``allow_rebuild``).  The
    # refusal is final -- never a legacy fallback, strict or not.  The real
    # reason code is ``last_commit_outcome.degraded_reason``; zero mutation.
    REJECTED = "rejected"


# ──────────────────────────────────────────────────────────────────────────────
# 抽象基類
# ──────────────────────────────────────────────────────────────────────────────

class EditCommand(ABC):
    """
    所有可撤銷編輯操作的抽象基類（Command Pattern）。

    子類必須實作 execute() 與 undo()。
    - execute()：首次執行，或 redo 時呼叫。
    - undo()   ：撤銷，還原至 execute() 前的狀態。

    CommandManager 使用此介面管理 undo/redo 堆疊，
    不需要知道具體操作的實作細節。
    """

    # The session whose history recorded this command (``CommandManager.owner_id`` at record / execute;
    # None = unowned, e.g. a standalone manager).  Undo and redo refuse a command another history owns
    # (B7 drafts 3: a command restores whole-document bytes into whatever session is active).
    history_owner: Any = None

    @abstractmethod
    def execute(self) -> None:
        """執行操作（首次或 redo）。"""
        ...

    @abstractmethod
    def undo(self) -> None:
        """撤銷操作，還原至 execute() 前的狀態。"""
        ...

    @property
    def description(self) -> str:
        """操作的人類可讀描述，供 UI 顯示（如「復原: 編輯文字『…』」）。預設回傳類別名。"""
        return self.__class__.__name__

    def _byte_size(self) -> int:
        """回傳此指令持有的快照位元組數（byte-budget 修剪用）。預設 0。"""
        return 0

    def _snapshot_chunks(self) -> tuple[StoredRevision | bytes, ...]:
        """Return all snapshot byte objects held in RAM by this command (for unique-byte accounting)."""
        return ()

    def stored_boundaries(self) -> tuple[StoredRevision | bytes, ...]:
        """Every whole-document boundary this command stores, in RAM or not (B7 drafts 6b, design 2.2: the
        reachability sweep asks each one for its file).  Default: none."""
        return ()


# ──────────────────────────────────────────────────────────────────────────────
# EditTextCommand
# ──────────────────────────────────────────────────────────────────────────────

class EditTextCommand(EditCommand):
    """
    文字編輯指令：封裝單次 edit_text 操作的前後狀態，支援 undo/redo。

    undo 策略（page-level 快照）：
      - 以 page-level 快照（bytes）還原頁面，避免每次操作都儲存整份 PDF，
        顯著降低記憶體消耗與 I/O 開銷。
      - 快照應在 CommandManager.execute() 呼叫 cmd.execute() 之前由外部擷取，
        並在建構本物件時傳入 page_snapshot_bytes。
      - undo() 後需重建該頁 TextBlock 索引，確保後續查詢正確。

    頁面快照格式（model/page_snapshot.py）：
      model 提供兩個 helper（pdf_model.py）：
        def _capture_page_snapshot(self, page_num_0based: int) -> PageSnapshot:
            \"\"\"擷取頁面物件圖（頁面物件 + 其可達的所有物件，依 xref 記錄
            物件文字與 raw stream bytes）；本身即是 bytes。\"\"\"

        def _restore_page_from_snapshot(self, page_num_0based: int, snapshot) -> None:
            \"\"\"依「相同 xref」原地寫回該物件圖；絕不 insert_pdf 嫁接（嫁接會複製
            物件，使頁面 / OCG / 字型失去身分）。xref 編號已變（secure save 重新
            編號）時以 PageSnapshotStale 拒絕，且零變動。\"\"\"

    Controller 建立指令的範例（Phase 4）：
        snapshot = model._capture_page_snapshot(page - 1)
        cmd = EditTextCommand(
            model=model,
            page_num=page,
            rect=rect,
            new_text=new_text,
            font=font,
            size=size,
            color=color,
            original_text=original_text,
            vertical_shift_left=vertical_shift_left,
            page_snapshot_bytes=snapshot,
            old_block_id=target_block.block_id if target_block else None,
            old_block_text=original_text,
        )
        command_manager.execute(cmd)
    """

    def __init__(
        self,
        model: Any,                         # PDFModel；用 Any 避免循環 import
        page_num: int,                      # 1-based（與 edit_text 介面一致）
        rect: fitz.Rect,
        new_text: str,
        font: str,
        size: float,
        color: tuple,
        original_text: str | None,
        vertical_shift_left: bool,
        page_snapshot_bytes: bytes,         # execute() 前擷取的頁面 bytes 快照
        old_block_id: str | None,        # 目標 block 的 ID（供 undo 後索引驗證用）
        old_block_text: str | None,      # 目標 block 修改前的文字（Log / debug 用）
        new_rect: Any | None = None,     # 拖曳移動後的目標位置（None = 不移動）
        target_span_id: str | None = None,
        target_mode: str | None = None,
        reflow_fn: Any | None = None,    # callable()，在 model.edit_text() 後呼叫做 displacement reflow
        style_overrides: Any | None = None,  # StyleOverrides；使用者實際碰過的樣式欄位
        plan_token: str | None = None,   # V2 prepared-plan token（stale 檢查用）
        confirm_fallback: Callable[[tuple[str, ...]], bool | RebuildConsent] | None = None,
        source_ref: Any | None = None,   # SourceShowRef；commit 端重推 group 後比對
        requires_preview_token: bool = False,  # UI step 5：僅 inline 套用設定
        allow_rebuild: bool = False,     # UI step 7：明確重建同意（僅「改用重建文字…」）
        place_anyway: bool = False,      # S17：拖曳框「仍要放在這裡」（本次編輯不套用重疊保護）
    ):
        self._model = model
        self._page_num = page_num
        self._rect = fitz.Rect(rect)        # 存副本，避免被外部改動
        self._new_text = new_text
        self._font = font
        self._size = float(size)
        self._color = color
        self.result: EditTextResult = EditTextResult.SUCCESS
        self._original_text = original_text
        self._vertical_shift_left = vertical_shift_left
        self._page_snapshot_bytes = page_snapshot_bytes
        self._old_block_id = old_block_id
        self._old_block_text = old_block_text
        self._new_rect = fitz.Rect(new_rect) if new_rect is not None else None
        self._target_span_id = target_span_id
        self._target_mode = target_mode
        self._reflow_fn = reflow_fn         # displacement reflow callback（Track A/B）
        self.style_overrides = style_overrides  # redo 需保留原始 intent
        self.plan_token = plan_token
        self.source_ref = source_ref
        self.requires_preview_token = bool(requires_preview_token)
        self.allow_rebuild = bool(allow_rebuild)
        self.place_anyway = bool(place_anyway)
        # UI step 4: the ref guards the FIRST execute (the user's click
        # against today's page). Redo replays the already-proven decision and
        # re-derives the show from the restored page via the target span
        # and the whole-show original text instead of the ref (a renumbering
        # save moves the xrefs the ref names).
        self._source_ref_proven = False
        self._confirm_fallback = confirm_fallback
        self.outcome: Any | None = None     # CommitOutcome，execute() 後由 model 提供
        self._executed = False              # 防止在未 execute 前呼叫 undo
        # UI step 8: whether this command's effect is CURRENTLY on the page
        # (True after a successful execute/redo, False after undo) -- so
        # execute() can tell a redo from a first run.
        self._applied = False
        # UI step 8: a CONSENTED rebuild (a tiered attempt that genuinely
        # fell back to legacy, ``is_real_fallback_commit``) redoes by
        # restoring the page exactly as its first execute left it -- never by
        # re-running model.edit_text() (which would re-run legacy
        # redact+reinsert, could re-prompt, and need not land the same
        # bytes).  The user's consent covers THIS command's result only.
        self._after_page_snapshot_bytes: bytes | None = None
        self._post_protected = False

        # V2 tier-aware reversal (Task 9; Task 11 Slice 1 widened this to
        # every high-fidelity tier): when the first execute() commits via a
        # high-fidelity tier (dto.HIGH_FIDELITY_TIERS -- Tier 0 or Tier 1),
        # these hold a validated forward/inverse PatchSet pair built from the
        # observed before/after stream diff (see model.text_commit.patch.
        # build_reversal_patchset). Populated once, replayed by every later
        # undo()/redo() instead of re-running the full model.edit_text()
        # pipeline (which would re-prepare from scratch on a different page
        # state and cannot reproduce the exact same committed bytes). Stay
        # ``None`` for every non-high-fidelity-tier command (Tier 2/legacy),
        # which keeps the original page-snapshot undo/full-redo behavior.
        self._tier0_forward_patchset: PatchSet | None = None
        self._tier0_inverse_patchset: PatchSet | None = None
        # Task 15 P4-B2 slice 1: exact stream storage (raw bytes + object
        # dict), not just decoded bytes, restored after replaying the
        # inverse/forward patch -- undo restores original-fidelity storage
        # (pre-commit, captured in execute()); redo restores the storage
        # this very command's commit produced (post-commit, captured in
        # _capture_tier0_reversal). A successful FRESH commit still lands
        # as MuPDF's own chosen encoding -- re-encoding new bytes under the
        # original filter chain is out of scope (TODOS).
        self._pre_storage: tuple[StreamStorage, ...] = ()
        self._post_storage: tuple[StreamStorage, ...] = ()
        # Whether the forward patch is CURRENTLY applied to the live
        # document (True right after commit/redo, False right after undo).
        self._tier0_active = False
        # Part 5 Stage C: the page's xref layout (page, content streams,
        # fonts, annotations) the retained patch sets are keyed by.  A garbage
        # save renumbers the live document, after which the retained xrefs
        # name other objects; history is keyed by PAGE, so a stale replay
        # whose layout moved is relocated by content (see
        # ``_relocated_patchset``) instead of stranding the edit.
        self._tier0_layout: tuple[Any, ...] | None = None
        # Renumbering-invariant page fingerprint taken at commit (the patched
        # stream's bytes elided): the ONLY thing that lets a replay relocate
        # after the document's xref layout moved.  ``None`` = unprovable, so
        # no relocation is ever admitted for this command.
        self._tier0_invariant: str | None = None
        # fidelity_protected_pages membership for this page *before* the
        # very first execute() -- restored verbatim by every undo(),
        # whichever restore path (patch replay or snapshot fallback) runs.
        self._pre_protected = False
        # Page-level maintenance bookkeeping this command owns: a consented
        # rebuild (legacy rewrite) queues a ``clean_contents`` entry and
        # revokes the page's protection (``mark_page_content_dirty``), while
        # undo/redo restore PAGE BYTES.  The book rides with the bytes, same
        # as ``AddTextboxCommand``/``SnapshotCommand`` -- an undone rebuild
        # must not leave its entry behind to clean a later Tier 0 stream.
        self._pre_book: MaintenanceBook | None = None
        self._post_book: MaintenanceBook | None = None

    @property
    def description(self) -> str:
        preview = (
            (self._new_text[:20] + "…")
            if len(self._new_text) > 20
            else self._new_text
        )
        return f"編輯文字「{preview}」（頁面 {self._page_num}）"

    def _byte_size(self) -> int:
        after = self._after_page_snapshot_bytes
        donors = self._donors()
        return (
            len(self._page_snapshot_bytes)
            + (len(after) if after is not None else 0)
            + (donors.byte_size if donors is not None else 0)
        )

    def _snapshot_chunks(self) -> tuple[bytes, ...]:
        after = self._after_page_snapshot_bytes
        if after is not None:
            return (self._page_snapshot_bytes, after)
        return (self._page_snapshot_bytes,)

    def execute(self) -> bool:  # type: ignore[override]
        """
        執行文字編輯：直接委派給 model.edit_text()。
        快照已在 CommandManager.execute() 建構本物件時事先擷取，此處不重複。

        Intentional LSP widening: EditCommand.execute() is annotated -> None
        (test_edit_command_execute_contract_stays_optional_for_non_edit_text_commands
        pins that), but this override returns bool so CommandManager can detect
        a no-op edit (False) and skip the undo-stack record — see
        test_edit_text_command_execute_annotation_is_bool. The `is False` check
        in CommandManager.execute()/redo() treats every other subclass's None
        return as "recordable", so the wider return type is safe at every call
        site; only mypy's strict override variance objects.

        V2 tier-aware redo: if a *previous* execute() on this command
        committed via Tier 0 and it is currently undone (``_tier0_active``
        False), CommandManager.redo() calling this same method must NOT
        re-run the whole model.edit_text() pipeline from scratch — that
        would re-classify/re-prepare against whatever the page looks like
        now and cannot guarantee reproducing the exact same committed
        bytes. Instead it replays the retained forward PatchSet directly
        (see ``_redo_tier0``): success or a stale-safe, zero-mutation
        refusal, never a silent fall-through to the legacy engine.

        UI step 8: every redo is dispatched by what the FIRST execute
        committed (``_redo``) -- a consented rebuild restores its
        after-snapshot, a high-fidelity commit without a recorded reversal
        refuses ``STALE_PLAN``.  Only a command with no such record (an
        outcome of ``None``, mocked models) still re-runs; since the legacy
        engine option was retired (2026-11) no real commit reaches that leg.
        """
        if self._executed and not self._applied:
            redone = self._redo()
            if redone is not None:
                return redone

        page_idx = self._page_num - 1
        # Best-effort: minimal/mocked models (unit tests exercising only
        # style-intent/reflow plumbing) may not expose fidelity_protected_pages
        # or a real fitz doc at all -- degrade to "no reversal tracking" for
        # those exactly like before this command grew tier0 awareness,
        # rather than requiring every caller to be a full PDFModel.
        pre_protected = False
        pre_streams: tuple[tuple[int, bytes], ...] = ()
        pre_storage: tuple[StreamStorage, ...] = ()
        pre_fingerprint: str | None = None
        pre_page: fitz.Page | None = None
        pre_book = MaintenanceBook.capture(self._model, [page_idx])
        try:
            pre_protected = page_idx in self._model.fidelity_protected_pages
            pre_page = self._model.doc[page_idx]
            pre_streams = tuple(read_page_streams(self._model.doc, pre_page))
            # Task 15 P4-B2 slice 1: exact storage per pre-existing stream,
            # so a later undo can restore original-fidelity encoding, not
            # just decoded bytes -- see _capture_tier0_reversal for the
            # post-commit counterpart.
            pre_storage = tuple(
                capture_stream_storage(self._model.doc, xref)
                for xref, _ in pre_streams
            )
            pre_fingerprint = page_fingerprint(self._model.doc, pre_page)
        except (
            AttributeError,
            IndexError,
            ValueError,
            TypeError,
            RuntimeError,
            fitz.mupdf.FzErrorBase,
        ) as exc:
            logger.debug(
                "EditTextCommand.execute(): pre-edit stream capture skipped page=%s %s",
                self._page_num,
                type(exc).__name__,
            )

        self.result = self._first_execute()
        if self.result is not EditTextResult.SUCCESS:
            self._executed = False
            logger.debug(
                "EditTextCommand.execute(): skipped record for result=%s",
                self.result.value,
            )
            return False
        # V2 plumbing: history keeps the full CommitOutcome of this commit.
        self.outcome = getattr(self._model, "last_commit_outcome", None)
        self._source_ref_proven = True
        self._pre_protected = pre_protected
        self._pre_book = pre_book
        self._pre_storage = pre_storage
        if (
            self.outcome is not None
            and self.outcome.tier in HIGH_FIDELITY_TIERS
            and pre_fingerprint is not None
            and pre_page is not None
        ):
            self._capture_tier0_reversal(page_idx, pre_streams, pre_fingerprint)
        # Displacement reflow：將後續塊向上/下推移（Track A/B 引擎）。
        # 高保真 tier 的 outcome 會禁止外部 reflow（不得移動鄰居）。
        allows_reflow = (
            self.outcome.allows_external_reflow if self.outcome is not None else True
        )
        if self._reflow_fn is not None and allows_reflow:
            try:
                self._reflow_fn()
            except Exception as _rf_e:
                logger.warning(f"EditTextCommand reflow_fn 失敗（不影響主編輯）: {_rf_e}")
        # UI step 8: only a REAL (consented) fallback records an
        # after-snapshot.  An outcome without one (mocked models; formerly
        # the retired legacy engine option's baseline) keeps the re-run redo.
        self._after_page_snapshot_bytes = None
        if is_real_fallback_commit(self.outcome):
            self._after_page_snapshot_bytes = self._capture_after_snapshot(page_idx)
            try:
                self._post_protected = page_idx in self._model.fidelity_protected_pages
            except (AttributeError, TypeError):
                self._post_protected = False
        self._post_book = MaintenanceBook.capture(self._model, [page_idx])
        self._executed = True
        self._applied = True
        logger.debug(f"EditTextCommand.execute(): {self.description}")
        return True

    def _first_execute(self) -> EditTextResult:
        """The model call this command stands for."""
        return self._model.edit_text(
            self._page_num,
            self._rect,
            self._new_text,
            self._font,
            self._size,
            self._color,
            self._original_text,
            self._vertical_shift_left,
            new_rect=self._new_rect,
            target_span_id=self._target_span_id,
            target_mode=self._target_mode,
            style_overrides=self.style_overrides,
            # UI step 5: the token binds the FIRST execute to the previewed
            # candidate.  A re-execute (redo of a command with no retained
            # forward patch) replays the decision already made -- like the
            # source_ref below, the token (now stale) and its requirement
            # stay with the first execute.
            plan_token=None if self._source_ref_proven else self.plan_token,
            # UI step 8: a consented rebuild is never re-run (its redo
            # restores the after-snapshot), so this is always the FIRST
            # decision's callback -- asked at most once per command.
            confirm_fallback=self._confirm_fallback,
            source_ref=None if self._source_ref_proven else self.source_ref,
            requires_preview_token=(
                False if self._source_ref_proven else self.requires_preview_token
            ),
            allow_rebuild=self.allow_rebuild,
            place_anyway=self.place_anyway,
        )

    def _capture_after_snapshot(self, page_idx: int) -> bytes | None:
        """The page exactly as this rebuild left it, or ``None`` (then redo
        refuses).  Strict page-level capture only: a whole-document snapshot
        would be misapplied by a page restore."""
        try:
            return self._model._capture_page_snapshot_strict(page_idx)
        except (
            AttributeError,
            IndexError,
            ValueError,
            TypeError,
            RuntimeError,
            fitz.mupdf.FzErrorBase,
        ) as exc:
            logger.warning(
                "EditTextCommand: rebuild after-snapshot not captured page=%s %s; "
                "redo will refuse",
                self._page_num,
                type(exc).__name__,
            )
            return None

    def _redo(self) -> bool | None:
        """UI step 8 redo dispatch, by what the first execute committed.

        ``None`` means "no replay record: re-run" (minimal/mocked models;
        no real commit since the legacy engine option was retired in 2026-11).  Never re-runs a consented
        rebuild or a high-fidelity commit."""
        if self._tier0_forward_patchset is not None:
            return self._redo_tier0()
        outcome = self.outcome
        if outcome is not None and getattr(outcome, "tier", None) in HIGH_FIDELITY_TIERS:
            # Case (h): a Tier 0/1 commit whose reversal was not recorded.
            # Re-preparing against today's page cannot reproduce the
            # committed bytes and could land another tier -- refuse.
            return self._refuse_redo("high-fidelity commit has no recorded reversal")
        if is_real_fallback_commit(outcome):
            if self._after_page_snapshot_bytes is None:
                return self._refuse_redo("rebuild has no after-snapshot")
            return self._redo_from_after_snapshot()
        return None

    @staticmethod
    def _stale_outcome(detail: str) -> CommitOutcome:
        """The zero-mutation ``STALE_PLAN`` outcome of a refused undo/redo."""
        return CommitOutcome(
            status=CommitStatus.STALE_PLAN,
            tier=None,
            fallback_chain=(f"tier0:{RejectReason.STALE_PLAN}",),
            warnings=(),
            font_outcomes=(),
            verified_properties=(),
            degraded_reason=detail,
            allows_external_reflow=False,
        )

    def _refuse_redo(self, detail: str) -> bool:
        """Zero-mutation ``STALE_PLAN`` redo refusal (command stays on the
        redo stack; never a fall-through to another engine)."""
        logger.warning(
            "EditTextCommand.redo(): refused (%s); zero mutation page=%s",
            detail,
            self._page_num,
        )
        self._model.last_commit_outcome = self._stale_outcome(detail)
        self.result = EditTextResult.STALE_PLAN
        return False

    def _refuse_undo(self, detail: str) -> bool:
        """Zero-mutation ``STALE_UNDO`` undo refusal (command stays on the
        undo stack); the caller logs what went stale."""
        self._model.last_commit_outcome = self._stale_outcome(detail)
        self.result = EditTextResult.STALE_UNDO
        return False

    def _redo_from_after_snapshot(self) -> bool:
        """Restore the page exactly as the consented rebuild left it."""
        after = self._after_page_snapshot_bytes
        if after is None:
            return self._refuse_redo("rebuild has no after-snapshot")
        page_idx = self._page_num - 1
        try:
            self._model._restore_page_from_snapshot(page_idx, after)
        except PageSnapshotStale as exc:
            return self._refuse_redo(str(exc))
        self._restore_protection_membership(page_idx, self._post_book, self._post_protected)
        self._model.block_manager.rebuild_page(page_idx, self._model.doc)
        self._model.last_commit_outcome = self.outcome
        self.result = EditTextResult.SUCCESS
        self._applied = True
        logger.debug(
            "EditTextCommand.redo(): rebuild after-snapshot restored page %s",
            self._page_num,
        )
        return True

    def _capture_tier0_reversal(
        self,
        page_idx: int,
        pre_streams: tuple[tuple[int, bytes], ...],
        pre_fingerprint: str,
    ) -> None:
        """After a successful high-fidelity tier commit (Tier 0 or Tier 1),
        retain a forward/inverse PatchSet pair so future undo()/redo() replay
        the exact validated intent instead of re-running model.edit_text().
        Best-effort: if the observed diff doesn't look like exactly one
        high-fidelity stream patch, this command silently keeps using the
        page-snapshot fallback for undo/redo instead (never guesses).
        """
        try:
            page = self._model.doc[page_idx]
        except (IndexError, ValueError):
            return
        if self._donors() is not None:
            # Redo adds the fonts first: it patches the page that has them.
            pre_fingerprint = page_fingerprint(self._model.doc, page, streams=pre_streams)
        reversal = build_reversal_patchset(self._model.doc, page, pre_streams, pre_fingerprint)
        if reversal is None:
            logger.debug(
                "EditTextCommand: tier0 reversal not captured (page=%s), "
                "falling back to page-snapshot undo/redo",
                self._page_num,
            )
            return
        self._tier0_forward_patchset, self._tier0_inverse_patchset = reversal
        self._tier0_active = True
        self._tier0_layout = self._page_xref_layout(page)
        forward, _inverse = reversal
        self._tier0_invariant = renumber_invariant_page_fingerprint(
            self._model.doc, page, elide_stream_xref=forward.replacements[0].stream_xref
        )
        # Task 15 P4-B2 slice 1: the exact storage of the ONE stream this
        # commit patched (build_reversal_patchset guarantees exactly one),
        # captured right after the commit that produced it -- redo restores
        # THIS encoding, not whatever a fresh compress=True splice would
        # pick.
        try:
            self._post_storage = tuple(
                capture_stream_storage(self._model.doc, replacement.stream_xref)
                for replacement in forward.replacements
            )
        except (
            AttributeError,
            IndexError,
            ValueError,
            TypeError,
            RuntimeError,
            fitz.mupdf.FzErrorBase,
        ) as exc:
            # Best-effort like every other capture in this class: a failure
            # here must not turn a successful commit into a raised exception
            # from execute(). Degrade to "no post-commit storage tracked" --
            # redo() then falls back to whatever apply_patchset's own
            # compress=True splice produces, exactly the pre-slice behaviour.
            logger.debug(
                "EditTextCommand: post-commit storage capture skipped page=%s %s",
                self._page_num,
                type(exc).__name__,
            )
            self._post_storage = ()

    def _donors(self) -> DonorRecord | None:
        """The fonts this commit added to the page (Tier 2R), if any."""
        found = getattr(self.outcome, "donors", None)
        return found if isinstance(found, DonorRecord) else None

    def _replay_with_donors(self, donors: DonorRecord, *, inverse: bool) -> None:
        """Undo: the stream back, then the added fonts out.  Redo: the fonts
        in, then the stream.  Both or neither; raises like a stale replay."""
        doc = self._model.doc
        page = doc[self._page_num - 1]
        text = page_text(doc, page)
        retained = (
            self._tier0_forward_patchset, self._tier0_inverse_patchset,
            self._pre_storage, self._post_storage, self._tier0_layout,
        )
        streams = [capture_stream_storage(doc, xref) for xref in page.get_contents()]
        try:
            if inverse:
                self._apply_retained_patchset(inverse=True)
                patchset = self._tier0_inverse_patchset
                if patchset is None:
                    raise StalePlanError("no retained reversal")
                detach(doc, doc[self._page_num - 1], donors, patchset.replacements[0].stream_xref)
            else:
                attach(doc, page, donors)
                self._apply_retained_patchset(inverse=False)
        except BaseException as exc:
            for storage in streams:
                restore_stream_storage(doc, storage)
            restore_page(doc, doc[self._page_num - 1], text)
            (
                self._tier0_forward_patchset, self._tier0_inverse_patchset,
                self._pre_storage, self._post_storage, self._tier0_layout,
            ) = retained
            if isinstance(exc, _REPLAY_READ_ERRORS):
                raise StalePlanError(f"replay unreadable ({type(exc).__name__})") from exc
            raise

    @staticmethod
    def _page_xref_layout(page: fitz.Page) -> tuple[Any, ...]:
        """Every xref the retained patch sets (and the page fingerprint) are
        keyed by: the page, its content streams, its fonts, its annotations.

        Only the annotation IDENTITY is needed, so ``annot_xrefs()`` (one read
        of the /Annots array) is used; ``page.annots()`` builds a full Annot
        object per entry, O(n^2) on a dense page, and this runs on every Tier
        0/1 commit and every relocation."""
        try:
            annots = tuple(entry[0] for entry in page.annot_xrefs())
        except (RuntimeError, ValueError, fitz.mupdf.FzErrorBase):
            annots = ()
        return (
            page.xref,
            tuple(page.get_contents()),
            tuple(entry[0] for entry in page.get_fonts(full=True)),
            annots,
        )

    def _relocated_patchset(
        self, doc: fitz.Document, page: fitz.Page, patchset: PatchSet
    ) -> PatchSet | None:
        """``patchset`` re-keyed to where the document's CURRENT numbering put
        its stream, or ``None`` (the caller then refuses, zero mutation).

        Never raises a MuPDF/read error: a failure anywhere in the relocation
        is "cannot prove", i.e. ``None``.
        """
        try:
            return self._relocate(doc, page, patchset)
        except (RuntimeError, ValueError, IndexError, TypeError, fitz.mupdf.FzErrorBase) as exc:
            logger.warning(
                "EditTextCommand: relocation failed (%s); refused, zero mutation page=%s",
                type(exc).__name__,
                self._page_num,
            )
            return None

    def _relocate(
        self, doc: fitz.Document, page: fitz.Page, patchset: PatchSet
    ) -> PatchSet | None:
        """The relocation proper (see :meth:`_relocated_patchset`).

        Only when the xref layout really moved since the commit (a garbage
        save renumbers the live document, even for a save to a new path); an
        unchanged layout with a failing fingerprint is genuine staleness.  The
        stream is found again by its EXACT expected bytes, must be the one
        such stream, and must belong to this page alone (``garbage=4`` merges
        identical objects; patching a shared one would silently edit another
        page).  The splice then still re-checks the expected bytes and the
        stream digest, so the byte identity gate is unchanged.

        A moved layout is admitted ONLY as a true renumbering: the page's
        renumbering-invariant fingerprint (everything ``page_fingerprint``
        covers, by content, the patched stream elided) must equal the one
        stored at commit.  A font, ExtGState, annotation, ``/Rotate``, box or
        extra content stream changed since is a foreign edit, not a
        renumbering, and refuses exactly like an unchanged layout does.
        """
        if self._tier0_layout is None or self._page_xref_layout(page) == self._tier0_layout:
            return None
        if self._tier0_invariant is None:
            return None
        if len(patchset.replacements) != 1:
            return None
        replacement = patchset.replacements[0]
        contents = list(page.get_contents())
        candidates = {
            xref
            for xref in contents
            if (doc.xref_stream(xref) or b"") == replacement.expected_bytes
        }
        if len(candidates) != 1:
            return None
        (stream_xref,) = candidates
        if contents.count(stream_xref) != 1:
            return None
        # Fail-closed, and reads /Contents by xref instead of loading every page.
        if find_pages_sharing_content_stream(
            doc, stream_xref=stream_xref, page_number=page.number
        ):
            return None
        current_invariant = renumber_invariant_page_fingerprint(
            doc, page, elide_stream_xref=stream_xref
        )
        if current_invariant is None or current_invariant != self._tier0_invariant:
            logger.warning(
                "EditTextCommand: layout moved but the page also changed beyond "
                "a renumbering; relocation refused, zero mutation page=%s",
                self._page_num,
            )
            return None
        return _rekeyed_patchset(
            patchset,
            page_xref=page.xref,
            stream_xref=stream_xref,
            fingerprint=page_fingerprint(doc, page),
        )

    def _apply_retained_patchset(self, *, inverse: bool) -> None:
        """Apply the retained inverse (undo) or forward (redo) patch set.

        Raises exactly what :func:`apply_patchset` raises when the replay is
        genuinely stale.  When the document was renumbered since the commit
        the patch set is relocated by content first; on success the retained
        pair is re-keyed to the current numbering, the opposite side
        expecting the page exactly as this replay just produced it (the same
        invariant :func:`build_reversal_patchset` records at commit time).
        """
        doc = self._model.doc
        page = doc[self._page_num - 1]
        forward, inverse_set = self._tier0_forward_patchset, self._tier0_inverse_patchset
        patchset, other = (inverse_set, forward) if inverse else (forward, inverse_set)
        if patchset is None or other is None:
            raise StalePlanError("no retained reversal")
        # Round-3 N2: ``update_stream`` can write and THEN raise.  Capture the
        # stream(s) this patch set will touch before the first apply so that
        # case is put back exactly (the relocated path below does the same).
        # Best-effort: a renumbered document makes these xrefs meaningless,
        # but they are only ever restored when the apply itself failed
        # mid-write, which needs the fingerprint gate -- hence a matching
        # layout -- to have passed first.
        plain_storage: list[StreamStorage] = []
        for replacement in patchset.replacements:
            try:
                plain_storage.append(capture_stream_storage(doc, replacement.stream_xref))
            except (*_REPLAY_READ_ERRORS, ValueError, IndexError):
                pass
        try:
            apply_patchset(doc, page, patchset)
            return
        except StalePlanError:
            relocated = self._relocated_patchset(doc, page, patchset)
            if relocated is None:
                raise
        except _REPLAY_READ_ERRORS as exc:
            for storage in plain_storage:
                restore_stream_storage(doc, storage)
            raise StalePlanError(f"replay unreadable ({type(exc).__name__})") from exc
        # Everything that can raise is computed BEFORE the splice, so nothing
        # after it can leave a half-applied replay: the opposite side's
        # expected fingerprint is the page exactly as this replay will leave it
        # (the one patched stream swapped for its replacement bytes; every other
        # fingerprint input is untouched by the splice).
        replacement = relocated.replacements[0]
        stream_xref = replacement.stream_xref
        try:
            layout_after = self._page_xref_layout(page)
            streams_after = [
                (xref, replacement.replacement_bytes if xref == stream_xref else data)
                for xref, data in read_page_streams(doc, page)
            ]
            other_fingerprint = page_fingerprint(doc, page, streams=streams_after)
            before_storage = capture_stream_storage(doc, stream_xref)
        except _REPLAY_READ_ERRORS as exc:
            raise StalePlanError(
                f"relocation bookkeeping unreadable ({type(exc).__name__})"
            ) from exc
        try:
            apply_patchset(doc, page, relocated)
        except _REPLAY_READ_ERRORS as exc:
            # StalePlanError/SpliceError are raised before any mutation; a
            # MuPDF error here may be mid-write, so put the stream back.
            restore_stream_storage(doc, before_storage)
            raise StalePlanError(f"relocated replay failed ({type(exc).__name__})") from exc
        other_rekeyed = _rekeyed_patchset(
            other, page_xref=page.xref, stream_xref=stream_xref, fingerprint=other_fingerprint
        )
        if inverse:
            self._tier0_inverse_patchset, self._tier0_forward_patchset = relocated, other_rekeyed
        else:
            self._tier0_forward_patchset, self._tier0_inverse_patchset = relocated, other_rekeyed
        # The captured storage dictionaries carry pre-renumbering indirect
        # references; restoring them over a renumbered object would corrupt
        # it.  The replay's own compressed write stands (decoded content is
        # exact) and the next save re-serializes the stream anyway.
        self._pre_storage = ()
        self._post_storage = ()
        self._tier0_layout = layout_after
        logger.debug(
            "EditTextCommand: tier0 patch set relocated after a renumbering page=%s",
            self._page_num,
        )

    def _redo_tier0(self) -> bool:
        """Replay the retained forward PatchSet — the same validated intent
        as the original high-fidelity tier commit — or fail STALE with zero
        mutation.

        Never falls through to the legacy engine: a stale forward patch
        means the document changed since the commit it is replaying, so the
        only safe outcomes are "identical replay" or "refuse, untouched".
        """
        forward = self._tier0_forward_patchset
        if forward is None:
            # execute() only routes here when the forward patch exists;
            # defensive refusal keeps mypy honest and mutates nothing.
            return False
        page_idx = self._page_num - 1
        donors = self._donors()
        try:
            if donors is not None:
                self._replay_with_donors(donors, inverse=False)
            else:
                self._apply_retained_patchset(inverse=False)
        except (StalePlanError, SpliceError, IndexError, ValueError) as exc:
            logger.warning(
                "EditTextCommand.redo(): tier0 forward patch stale (%s)",
                type(exc).__name__,
            )
            return self._refuse_redo(str(exc))

        # Task 15 P4-B2 slice 1: apply_patchset's own update_stream just
        # re-encoded the patched stream fresh (compress=True); restore the
        # EXACT storage the original commit produced, captured in
        # _capture_tier0_reversal -- best-effort, never raises.
        for storage in self._post_storage:
            restore_stream_storage(self._model.doc, storage)

        # A Tier 0 replay always leaves the page protected (without a book).
        self._restore_protection_membership(page_idx, self._post_book, True)
        self._model.block_manager.rebuild_page(page_idx, self._model.doc)
        self._tier0_active = True
        self._applied = True
        self.result = EditTextResult.SUCCESS
        # Same validated intent as the original commit -- outcome is left
        # untouched (it already describes the committed state this replay
        # reproduces byte-for-byte); only refresh the model's transient
        # "last operation" field for callers that read it directly.
        self._model.last_commit_outcome = self.outcome
        logger.debug(
            "EditTextCommand.redo(): tier0 forward patch replayed for page %s",
            self._page_num,
        )
        return True

    def _restore_protection_membership(
        self, page_idx: int, book: MaintenanceBook | None, protected: bool
    ) -> None:
        """Put the page's maintenance bookkeeping back with its restored
        bytes: pending ``clean_contents`` entries AND protection membership
        (``book``), or ``protected`` membership alone for a model that
        exposes no book."""
        if book is not None:
            book.restore(self._model)
        elif protected:
            self._model.fidelity_protected_pages.add(page_idx)
        else:
            self._model.fidelity_protected_pages.discard(page_idx)

    def undo(self) -> bool:  # type: ignore[override]
        """
        還原頁面至 execute() 前的狀態。

        V2 tier-aware path: if this command committed via a high-fidelity
        tier and the retained inverse PatchSet is still fingerprint-valid,
        replay it directly -- byte-identical source stream, annotation
        xrefs untouched. If the inverse is stale, refuse with STALE_UNDO
        and zero mutation (command retained on the undo stack) — never
        fall through to page-snapshot restore for high-fidelity commands.
        Non-high-fidelity commands restore their page-graph snapshot IN PLACE
        by xref (page / OCG / font identity kept); when the xref numbering moved
        since the capture that restore refuses the same way (``STALE_UNDO``,
        zero mutation, command retained).

        Intentional LSP widening (same pattern as execute): returns bool so
        CommandManager.undo() can detect STALE_UNDO (False) and keep the
        command on the undo stack.
        """
        if not self._executed:
            logger.warning("EditTextCommand.undo(): 尚未執行過，跳過還原")
            return True  # allow CommandManager to pop a no-op entry

        page_num_0based = self._page_num - 1

        if self._tier0_inverse_patchset is not None and self._tier0_active:
            donors = self._donors()
            try:
                if donors is not None:
                    self._replay_with_donors(donors, inverse=True)
                else:
                    self._apply_retained_patchset(inverse=True)
            except (StalePlanError, SpliceError, IndexError, ValueError) as exc:
                logger.warning(
                    "EditTextCommand.undo(): tier0 inverse patch stale (%s); "
                    "undo refused, zero mutation",
                    type(exc).__name__,
                )
                return self._refuse_undo(str(exc))
            # Task 15 P4-B2 slice 1: apply_patchset's own update_stream just
            # re-encoded the patched stream fresh (compress=True); restore
            # the EXACT pre-commit storage, captured in execute() -- undo is
            # original-fidelity, not just decoded-byte-identical.
            # Best-effort per stream, never raises.
            for storage in self._pre_storage:
                restore_stream_storage(self._model.doc, storage)
            self._restore_protection_membership(
                page_num_0based, self._pre_book, self._pre_protected
            )
            self._tier0_active = False
            self._applied = False
            self._model.block_manager.rebuild_page(page_num_0based, self._model.doc)
            logger.debug(
                f"EditTextCommand.undo(): tier0 inverse patch restored 頁面 {self._page_num}，"
                f"原文字='{self._old_block_text}'"
            )
            return True

        # Legacy / non-high-fidelity: in-place page-graph restore (zero
        # mutation + STALE_UNDO when the xref numbering moved since capture).
        try:
            self._model._restore_page_from_snapshot(
                page_num_0based, self._page_snapshot_bytes
            )
        except PageSnapshotStale as exc:
            logger.warning(
                "EditTextCommand.undo(): page snapshot stale (%s); "
                "undo refused, zero mutation",
                exc,
            )
            return self._refuse_undo(str(exc))
        self._restore_protection_membership(
            page_num_0based, self._pre_book, self._pre_protected
        )
        self._tier0_active = False
        self._applied = False

        self._model.block_manager.rebuild_page(page_num_0based, self._model.doc)

        logger.debug(
            f"EditTextCommand.undo(): 已還原頁面 {self._page_num}，"
            f"原文字='{self._old_block_text}'"
        )
        return True


# ──────────────────────────────────────────────────────────────────────────────
# Snapshot-command bookkeeping (one mechanism for every snapshot-restoring command)
# ──────────────────────────────────────────────────────────────────────────────


class LineSpacingCommand(EditTextCommand):
    """Line spacing of one or more paragraphs.

    One content stream changes, exactly as in a Tier 0-2R text edit, so undo,
    redo and relocation are :class:`EditTextCommand`'s own.
    """

    def __init__(
        self,
        model: Any,
        page_num: int,
        run_id: str,
        multiple: float,
        *,
        connected: bool,
        page_snapshot_bytes: bytes,
    ) -> None:
        super().__init__(
            model=model, page_num=page_num, rect=fitz.Rect(), new_text="", font="", size=0.0,
            color=(0.0, 0.0, 0.0), original_text=None, vertical_shift_left=True,
            page_snapshot_bytes=page_snapshot_bytes, old_block_id=None, old_block_text=None,
            target_span_id=run_id, target_mode="paragraph",
        )
        self._multiple = float(multiple)
        self._connected = bool(connected)

    @property
    def description(self) -> str:
        return f"行距 {self._multiple:g} 倍（頁面 {self._page_num}）"

    def _first_execute(self) -> EditTextResult:
        return self._model.set_paragraph_line_spacing(
            self._page_num, self._target_span_id, self._multiple, connected=self._connected
        )


class MaintenanceBook:
    """The page-level maintenance state that must travel with restored bytes.

    A content rewrite changes two things next to the document: it queues a
    ``clean_contents`` entry (``pending_edits``) and revokes the page's
    fidelity protection (``fidelity_protected_pages``), both through
    ``PDFModel.mark_page_content_dirty``.  A snapshot restore puts the BYTES
    back; without this book the restored, verified Tier 0 stream is left
    unprotected and pending, and the next save runs ``clean_contents`` over it.

    ``pages=None`` covers the whole document (a document snapshot);
    otherwise only those 0-based page indices (a page snapshot) -- the
    bookkeeping of every other page is left exactly as it is.
    """

    __slots__ = ("entries", "pages", "protected")

    def __init__(
        self,
        entries: tuple[tuple[int, tuple[float, ...]], ...],
        protected: frozenset[int],
        pages: frozenset[int] | None,
    ) -> None:
        self.entries = entries
        self.protected = protected
        self.pages = pages

    @classmethod
    def capture(cls, model: Any, pages: Iterable[int] | None = None) -> MaintenanceBook | None:
        """The model's current book, or ``None`` when the model does not expose
        the maintenance state (minimal/mocked models): restore is then a no-op,
        exactly like every other optional capture in this module."""
        wanted = None if pages is None else frozenset(int(p) for p in pages)
        try:
            entries = tuple(
                (int(e["page_idx"]), tuple(fitz.Rect(e["rect"])))
                for e in model.pending_edits
                if wanted is None or e.get("page_idx") in wanted
            )
            protected = frozenset(
                int(p) for p in model.fidelity_protected_pages if wanted is None or p in wanted
            )
        except (AttributeError, TypeError, KeyError, ValueError):
            return None
        return cls(entries, protected, wanted)

    def compute(self, model: Any) -> tuple[list, set]:
        """The ``(pending_edits, fidelity_protected_pages)`` this book restores, computed without assigning (B7
        drafts 6a: a verified history step prepares it before admission and assigns it in its swap)."""
        restored = [{"page_idx": p, "rect": fitz.Rect(r)} for p, r in self.entries]
        wanted = self.pages
        if wanted is None:
            pending = restored
            protected: set = set()
        else:
            pending = [e for e in model.pending_edits if e.get("page_idx") not in wanted] + restored
            protected = set(model.fidelity_protected_pages) - wanted
        protected.update(self.protected)
        return pending, protected

    @staticmethod
    def assign(model: Any, computed: tuple[list, set]) -> None:
        """Plain assignments of a :meth:`compute` result (the protected set keeps its identity, as before the split)."""
        pending, protected = computed
        model.pending_edits = pending
        live = model.fidelity_protected_pages
        live.clear()
        live.update(protected)

    def restore(self, model: Any) -> None:
        self.assign(model, self.compute(model))


def _blake2b_256(data: bytes) -> bytes:
    return hashlib.blake2b(data, digest_size=32).digest()


class StoredRevision:
    """One stored document boundary of a history command (B7 drafts 6b, design 2.1).

    The RAM form is :class:`DocSnapshot` (the bytes themselves); step 6b adds a FILE form (a private temp file, its
    size and hash).  Every site that sizes, compares, budgets or restores a boundary goes through this API or the
    module helpers (``revision_size`` / ``revision_hash`` / ``ram_bytes_of``), never ``len()`` / ``==`` /
    ``bytes(...)``, so a FILE revision is never read as bytes.  Equality of two boundaries is ``(size, hash)`` plus
    the metadata (``_snapshot_metadata``).
    """

    is_ram: bool = False
    book: MaintenanceBook | None = None
    xref_epoch: int | None = None
    page_state: dict[str, object] | None = None
    # The private temp file holding the content (the FILE form, step iv); None for the RAM form.  The one thing the
    # reachability sweep reads (``PDFModel._sweep_history_files``, design 2.2): a file no live stack names is deleted.
    file_path: Path | None = None

    @property
    def size(self) -> int:
        raise NotImplementedError

    def content_hash(self) -> bytes:
        """BLAKE2b-256 of the stored document bytes."""
        raise NotImplementedError

    def ram_snapshot(self) -> bytes:
        """The bytes a restore opens; a non-RAM revision raises ``TypeError`` (it never reaches a bytes reader)."""
        raise TypeError(f"{type(self).__name__} is not a RAM revision")

    def with_metadata(
        self, book: MaintenanceBook | None, xref_epoch: int | None, page_state: dict[str, object] | None,
    ) -> StoredRevision:
        """A new revision of the same content carrying this metadata; ``self`` is left unchanged."""
        raise NotImplementedError


def revision_size(snapshot: StoredRevision | bytes) -> int:
    """The stored size of a boundary (a revision, or the plain bytes a non-vector command may hold)."""
    if isinstance(snapshot, StoredRevision):
        return snapshot.size
    if isinstance(snapshot, (bytes, bytearray)):
        return len(snapshot)
    raise TypeError(f"not a stored boundary: {type(snapshot).__name__}")


def revision_hash(snapshot: StoredRevision | bytes) -> bytes:
    """BLAKE2b-256 of a boundary: cached on a revision, computed each time for plain bytes."""
    if isinstance(snapshot, StoredRevision):
        return snapshot.content_hash()
    if isinstance(snapshot, (bytes, bytearray)):
        return _blake2b_256(snapshot)
    raise TypeError(f"not a stored boundary: {type(snapshot).__name__}")


def ram_bytes_of(snapshot: StoredRevision | bytes) -> bytes:
    """The bytes to open for a boundary held in RAM; ``TypeError`` for a non-RAM revision or a non-boundary."""
    if isinstance(snapshot, StoredRevision):
        return snapshot.ram_snapshot()
    if isinstance(snapshot, (bytes, bytearray)):
        return snapshot
    raise TypeError(f"not a stored boundary: {type(snapshot).__name__}")


def _holds_ram(boundary: object) -> bool:
    """A boundary held in RAM: a RAM revision or plain bytes (the dedup direction rule's notion of RAM)."""
    return bool(getattr(boundary, "is_ram", isinstance(boundary, (bytes, bytearray))))


def _ram_chunks(*boundaries: StoredRevision | bytes) -> tuple[StoredRevision | bytes, ...]:
    """The boundaries that occupy RAM (the undo budget's chunks); a non-RAM revision contributes nothing."""
    return tuple(b for b in boundaries if not isinstance(b, StoredRevision) or b.is_ram)


class DocSnapshot(bytes, StoredRevision):
    """Whole-document snapshot bytes plus the :class:`MaintenanceBook` taken at
    the same instant.

    ``PDFModel._capture_doc_snapshot`` is the one place every before/after pair
    of a :class:`SnapshotCommand` comes from, so carrying the book on the bytes
    puts the bookkeeping capture at that single chokepoint -- no controller call
    site (there are dozens) has to remember it.  It is still plain ``bytes`` to
    everything else.  It is also the RAM form of :class:`StoredRevision`.
    """

    is_ram = True
    _content_hash: bytes | None = None
    book: MaintenanceBook | None = None
    # The live document's xref-numbering epoch at capture (garbage=0 keeps the
    # numbering, so restoring this snapshot reinstates it).
    xref_epoch: int | None = None
    # The tools' page-bound state at capture (``ToolManager.capture_page_state``): the
    # page identity a watermark's pages are derived from.  A restore puts it back with
    # the bytes, so undo / redo of a delete / move / insert / merge return the exact
    # watermark lists, also for a watermark added after the op (F17-COH-3).
    page_state: dict[str, object] | None = None

    @classmethod
    def of(
        cls,
        data: bytes | memoryview,
        book: MaintenanceBook | None,
        xref_epoch: int | None = None,
        page_state: dict[str, object] | None = None,
    ) -> DocSnapshot:
        snapshot = cls(data)
        snapshot.book = book
        snapshot.xref_epoch = xref_epoch
        snapshot.page_state = page_state
        return snapshot

    @property
    def size(self) -> int:
        return len(self)

    def content_hash(self) -> bytes:
        digest = self._content_hash
        if digest is None:  # lazily, once: a snapshot is never modified
            digest = self._content_hash = _blake2b_256(self)
        return digest

    def ram_snapshot(self) -> bytes:
        return self

    def with_metadata(
        self, book: MaintenanceBook | None, xref_epoch: int | None, page_state: dict[str, object] | None,
    ) -> DocSnapshot:
        twin = DocSnapshot.of(self, book, xref_epoch=xref_epoch, page_state=page_state)
        twin._content_hash = self._content_hash  # same content
        return twin


class FileRevision(StoredRevision):
    """The FILE form of :class:`StoredRevision` (B7 drafts 6b, design 2.1): a private ``hist_<stem>_<uuid>.pdf`` in the
    model's temp dir, its ``size`` and the BLAKE2b-256 of the file, plus the metadata a :class:`DocSnapshot` carries.

    Made only by :func:`write_file_revision` (written once to ``.part``, closed, re-read to hash, renamed) and never
    modified afterwards.  It is never read as bytes: ``ram_snapshot()`` raises ``TypeError``, and the history step opens
    it on the FILE rung only (``vector_paths.history.candidate_from``: existence, size and hash first; a mismatch or a
    missing file is UNREADABLE, never a repair).  Its file is deleted only by the reachability sweep
    (``PDFModel._sweep_history_files``) once no live stack names it."""

    is_ram = False

    def __init__(
        self,
        path: str | Path,
        size: int,
        digest: bytes,
        book: MaintenanceBook | None = None,
        xref_epoch: int | None = None,
        page_state: dict[str, object] | None = None,
    ) -> None:
        if not isinstance(size, int) or isinstance(size, bool) or size < 0:
            raise ValueError(f"FileRevision: bad size {size!r}")
        if not isinstance(digest, bytes) or len(digest) != 32:
            raise ValueError("FileRevision: the digest is a 32-byte BLAKE2b-256")
        self.file_path = Path(path)
        self._size = size
        self._digest = digest
        self.book = book
        self.xref_epoch = xref_epoch
        self.page_state = page_state

    @property
    def size(self) -> int:
        return self._size

    def content_hash(self) -> bytes:
        return self._digest

    def with_metadata(
        self, book: MaintenanceBook | None, xref_epoch: int | None, page_state: dict[str, object] | None,
    ) -> FileRevision:
        # the same file: the reachability sweep keeps it while either revision is on a live stack
        assert self.file_path is not None
        return FileRevision(self.file_path, self._size, self._digest, book, xref_epoch, page_state)

    def __repr__(self) -> str:
        name = self.file_path.name if self.file_path is not None else None
        return f"FileRevision({name!r}, size={self._size})"


def write_file_revision(
    path: str | Path,
    data: bytes | bytearray | memoryview,
    *,
    book: MaintenanceBook | None = None,
    xref_epoch: int | None = None,
    page_state: dict[str, object] | None = None,
) -> FileRevision:
    """Write ``data`` as a :class:`FileRevision` at ``path`` (a fresh ``hist_<stem>_<uuid>.pdf`` from
    ``PDFModel.private_temp_file`` / ``reserve_attempt_file``; design 2.1).

    Written once to ``<path stem>.part`` through ``doc_bytes.write_private_bytes`` (the D15 chokepoint) and closed,
    re-read to hash (``doc_bytes.hash_private_file``: the hash is the FILE's, not the input's), checked for its size,
    then renamed to ``path``.  ``TypeError`` for anything but bytes, before anything is written.  Any failure propagates
    unchanged for the caller to classify (``doc_bytes.is_storage_failure`` / ``is_out_of_memory``); the ``.part`` is
    removed when it can be, else left to the sweep (which matches ``.part`` too).  The document form (``save_private``
    + the trailer tail patch, step v) is :func:`write_document_revision`."""
    if not isinstance(data, (bytes, bytearray, memoryview)):
        raise TypeError(f"write_file_revision: not bytes: {type(data).__name__}")
    expected = data.nbytes if isinstance(data, memoryview) else len(data)
    return _sealed_file_revision(
        path, lambda part: doc_bytes.write_private_bytes(data, part), expected, book, xref_epoch, page_state,
    )


def write_document_revision(
    path: str | Path,
    write: Callable[[Path], None],
    *,
    book: MaintenanceBook | None = None,
    xref_epoch: int | None = None,
    page_state: dict[str, object] | None = None,
) -> FileRevision:
    """The document form of :func:`write_file_revision` (B7 drafts 6b step v, design 2.5): ``write(part)`` writes the
    whole ``<path stem>.part`` (the delete's ``doc_bytes.save_private`` plus its trailer tail patch, checked by
    reopening; the caller classifies its own write failures inside ``write``), then the same discipline: closed,
    re-read to hash, renamed to ``path``, never modified afterwards.  Any failure propagates for the caller to
    classify; the ``.part`` is removed when it can be, else left to the sweep."""
    return _sealed_file_revision(path, write, None, book, xref_epoch, page_state)


def _sealed_file_revision(
    path: str | Path,
    write: Callable[[Path], None],
    expected: int | None,
    book: MaintenanceBook | None,
    xref_epoch: int | None,
    page_state: dict[str, object] | None,
) -> FileRevision:
    """``write`` the ``.part``, hash the FILE (not the input), check ``expected`` (when known), rename.  A failure to
    re-read the ``.part`` is ``doc_bytes.PrivateSourceReadError``: a READ of our own file never asks the storage
    classifier (design 2.8, D46 c: a ``.part`` someone removed is an ``OSError`` too); a failed rename is a write and
    propagates unchanged."""
    final = Path(path)
    part = final.with_suffix(".part")
    try:
        write(part)
        try:
            size, digest = doc_bytes.hash_private_file(part)
        except OSError as exc:
            if exc.errno == errno.ENOMEM:  # an allocation failure stays one (the caller maps it to MEMORY)
                raise
            raise doc_bytes.PrivateSourceReadError(f"cannot re-read {part.name}: {exc}") from exc
        if expected is not None and size != expected:  # the file read back is not what was written: the disk lost bytes
            raise OSError(errno.EIO, f"wrote {expected} bytes, read back {size}", str(part))
        doc_bytes.rename_private_file(part, final)
    except BaseException:
        try:
            part.unlink(missing_ok=True)
        except OSError:
            logger.debug("a failed FILE revision's .part stays for the sweep: %s", part, exc_info=True)
        raise
    return FileRevision(final, size, digest, book, xref_epoch, page_state)


def stored_file_paths_of(commands: Iterable[Any]) -> list[Path]:
    """The files of every FILE boundary ``commands`` hold (``EditCommand.stored_boundaries``); a RAM boundary and a
    non-command name none.  The reachability sweep's one reader (design 2.2)."""
    paths: list[Path] = []
    for cmd in commands:
        boundaries = getattr(cmd, "stored_boundaries", None)
        if not callable(boundaries):
            continue
        for boundary in boundaries():
            path = getattr(boundary, "file_path", None) if isinstance(boundary, StoredRevision) else None
            if path is not None:
                paths.append(Path(path))
    return paths


def _stamp_live_epoch(model: Any, after_bytes: StoredRevision | bytes) -> StoredRevision | bytes:
    """Give a bare ``after`` snapshot the live document's xref epoch.

    ``after`` is the state the live document is in when the command is
    recorded.  Bytes that did not come from ``_capture_doc_snapshot`` (the
    controller's merge builds its own garbage=0 bytes) carry no epoch, so
    redoing them would install a FRESH epoch for the identical numbering and
    strand every page-snapshot command stacked above.  The epoch and the
    tools' page state (the merge renumbers the pages a watermark is on) are
    stamped, no maintenance book: restoring behaves as before otherwise.
    """
    if isinstance(getattr(after_bytes, "xref_epoch", None), int):
        return after_bytes
    epoch = getattr(model, "xref_epoch", None)
    if not isinstance(epoch, int) or isinstance(epoch, bool):
        return after_bytes
    capture = getattr(model, "capture_page_state", None)
    page_state = capture() if callable(capture) else None
    if not isinstance(page_state, dict):
        page_state = getattr(after_bytes, "page_state", None)
    if isinstance(after_bytes, StoredRevision):  # restamped through the revision, never read as bytes (6b, 2.1)
        return after_bytes.with_metadata(
            _book_of(after_bytes), epoch, page_state if isinstance(page_state, dict) else None,
        )
    return DocSnapshot.of(
        after_bytes,
        _book_of(after_bytes),
        xref_epoch=epoch,
        page_state=page_state if isinstance(page_state, dict) else None,
    )


def _book_of(snapshot: object) -> MaintenanceBook | None:
    book = getattr(snapshot, "book", None)
    return book if isinstance(book, MaintenanceBook) else None


# ──────────────────────────────────────────────────────────────────────────────
# SnapshotCommand
# ──────────────────────────────────────────────────────────────────────────────

class AddTextboxCommand(EditCommand):
    """Atomic add-textbox command with page-level undo/redo boundaries."""

    def __init__(
        self,
        model: Any,
        page_num: int,
        visual_rect: fitz.Rect,
        text: str,
        font: str,
        size: float,
        color: tuple,
        before_page_snapshot_bytes: bytes,
    ) -> None:
        self._model = model
        self._page_num = int(page_num)
        self._visual_rect = fitz.Rect(visual_rect)
        self._text = text
        self._font = font
        self._size = float(size)
        self._color = color
        self._before_page_snapshot_bytes = before_page_snapshot_bytes
        self._after_page_snapshot_bytes: bytes | None = None
        self._executed = False
        # Page-level maintenance bookkeeping this command owns (part 5 stage
        # B): the add queues a clean_contents entry and revokes the page's
        # fidelity protection (``mark_page_content_dirty``), while undo/redo
        # restore PAGE BYTES only.  Capture both sides so undo/redo put the
        # pending entries and protection membership back with the bytes.
        self._pre_book: MaintenanceBook | None = None
        self._post_book: MaintenanceBook | None = None

    @property
    def description(self) -> str:
        preview = (self._text[:20] + "...") if len(self._text) > 20 else self._text
        return f"新增文字框 '{preview}'（頁 {self._page_num}）"

    def _byte_size(self) -> int:
        after = self._after_page_snapshot_bytes
        return len(self._before_page_snapshot_bytes) + (len(after) if after is not None else 0)

    def _snapshot_chunks(self) -> tuple[bytes, ...]:
        after = self._after_page_snapshot_bytes
        if after is not None:
            return (self._before_page_snapshot_bytes, after)
        return (self._before_page_snapshot_bytes,)

    def execute(self) -> bool | None:  # type: ignore[override]
        page_idx = self._page_num - 1
        if not self._executed:
            self._pre_book = MaintenanceBook.capture(self._model, [page_idx])
            self._model.add_textbox(
                self._page_num,
                self._visual_rect,
                self._text,
                font=self._font,
                size=self._size,
                color=self._color,
            )
            self._after_page_snapshot_bytes = self._model._capture_page_snapshot_strict(page_idx)
            self._post_book = MaintenanceBook.capture(self._model, [page_idx])
            self._executed = True
            logger.debug("AddTextboxCommand.execute(first): %s", self.description)
            return None

        if self._after_page_snapshot_bytes is None:
            raise RuntimeError("AddTextboxCommand redo 缺少 after page snapshot")
        try:
            self._model._restore_page_from_snapshot(page_idx, self._after_page_snapshot_bytes)
        except PageSnapshotStale as exc:
            logger.warning("AddTextboxCommand.redo(): refused (%s); zero mutation", exc)
            return False
        if self._post_book is not None:
            self._post_book.restore(self._model)
        self._model.block_manager.rebuild_page(page_idx, self._model.doc)
        logger.debug("AddTextboxCommand.execute(redo): %s", self.description)
        return True

    def undo(self) -> bool:  # type: ignore[override]
        if not self._executed:
            logger.warning("AddTextboxCommand.undo(): 尚未執行，略過")
            return True
        page_idx = self._page_num - 1
        try:
            self._model._restore_page_from_snapshot(page_idx, self._before_page_snapshot_bytes)
        except PageSnapshotStale as exc:
            logger.warning("AddTextboxCommand.undo(): refused (%s); zero mutation", exc)
            return False
        if self._pre_book is not None:
            self._pre_book.restore(self._model)
        self._model.block_manager.rebuild_page(page_idx, self._model.doc)
        logger.debug("AddTextboxCommand.undo(): %s", self.description)
        return True


class SnapshotCommand(EditCommand):
    """
    文件整體快照指令：以 before/after bytes 快照實作完整的 undo/redo。

    適用於 delete_pages、rotate_pages、insert_blank_page、
    add_highlight、add_rect、add_annotation 等操作。

    設計原則：
      - before_bytes：操作前整份文件的 bytes（undo 用）
      - after_bytes ：操作後整份文件的 bytes（redo 用）
      - execute() 是 redo 的入口，還原至 after_bytes
      - undo()    是撤銷的入口，還原至 before_bytes
      - 兩者都會清空舊 cache，並只重建 `affected_pages`（其餘頁面走 lazy rebuild）
        目的：避免大檔在 undo/redo 後做全文件重建而卡住 UI。

    Controller 建立範例：
        before = model._capture_doc_snapshot()
        model.delete_pages([3])
        after  = model._capture_doc_snapshot()
        cmd = SnapshotCommand(
            model=model,
            command_type="delete_pages",
            affected_pages=[3],  # should be the model-returned "actual affected pages" after validation
            before_bytes=before,
            after_bytes=after,
            description="刪除頁面 3",
        )
        model.command_manager.record(cmd)   # ← 用 record，不用 execute

    is_structural：True 表示操作會影響頁數/頁序（delete/insert/move），
                   Controller 的 undo/redo 需要全量重建縮圖與場景。
    changes_page_geometry：True 表示 undo/redo 可能改變頁面尺寸或頁面清單
                   （structural 全部，加上 rotate/straighten：頁數頁序不變，
                   但頁面寬高可變）。Controller 依此丟棄頁面尺寸快取並重排
                   連續場景（F17-COH-1）。
    """

    _STRUCTURAL_TYPES = frozenset({
        "delete_pages",
        "insert_blank_page",
        "insert_pages_from_file",
        "move_page",
        "merge_pdfs",
        "move_text_across_pages",
    })

    # Every op whose forward path drops the controller's page-size cache
    # (``clear_page_sizes=True``) belongs here, or its undo/redo keeps the
    # stale sizes (F17-COH-1: a rotation swaps width and height without
    # touching count or order).  Guarded by a source scan of the controller
    # (test_multi_tab_plan.py::test_04j).
    _PAGE_GEOMETRY_TYPES = _STRUCTURAL_TYPES | frozenset({
        "rotate_pages",
        "straighten_pages",
    })

    # Vector delete (card B6): the digest tables of the document before and after the commit.  Only
    # :class:`VectorDeleteCommand` (built by model/vector_paths/commit.py) carries them for production; its undo/redo
    # are verified on a private candidate BEFORE publication (B7 drafts 6a, ``model.vector_paths.history``).  On a
    # plain SnapshotCommand they are inert (a hand-built command with digests stays on the legacy path, I-1).
    vector_digest_before: Any = None
    vector_digest_after: Any = None

    def __init__(
        self,
        model: Any,
        command_type: str,
        affected_pages: list,
        before_bytes: StoredRevision | bytes,
        after_bytes: StoredRevision | bytes,
        description: str,
        *,
        before_placeholder_active: bool | None = None,
        after_placeholder_active: bool | None = None,
        index_pages: list[int] | None = None,
    ):
        self._model = model
        self._command_type = command_type
        self._affected_pages = list(affected_pages)
        self._before_bytes = before_bytes
        self._after_bytes = _stamp_live_epoch(model, after_bytes)
        self._description = description
        self._before_placeholder_active = before_placeholder_active
        self._after_placeholder_active = after_placeholder_active
        self._index_pages = list(index_pages) if index_pages is not None else None

    @property
    def description(self) -> str:
        return self._description

    @property
    def is_structural(self) -> bool:
        """True 時 Controller 的 undo/redo 需要全量重建縮圖與場景。"""
        return self._command_type in self._STRUCTURAL_TYPES

    @property
    def changes_page_geometry(self) -> bool:
        """True when undo/redo can change a page's size or the page list.

        A superset of ``is_structural``: a rotation keeps page count and order
        but swaps a page's width and height, so the Controller must drop its
        page-size cache and lay the scene out again (F17-COH-1).
        """
        return self._command_type in self._PAGE_GEOMETRY_TYPES

    @property
    def affected_pages(self) -> list:
        return self._affected_pages

    def _byte_size(self) -> int:
        # the RAM the boundaries hold, sized through the revision (6b, design 2.1)
        return sum(revision_size(c) for c in self._snapshot_chunks())

    def _snapshot_chunks(self) -> tuple[StoredRevision | bytes, ...]:
        return _ram_chunks(self._before_bytes, self._after_bytes)

    def stored_boundaries(self) -> tuple[StoredRevision | bytes, ...]:
        return (self._before_bytes, self._after_bytes)

    def execute(self) -> None:
        """redo：從 after_bytes 還原文件，並重建 TextBlock 索引。"""
        # ram_bytes_of: a non-RAM revision raises here, before it can reach fitz.open (6b, design 2.1)
        self._model._restore_doc_from_snapshot(ram_bytes_of(self._after_bytes))
        if self._after_placeholder_active is not None:
            self._model._set_blank_placeholder_active(self._after_placeholder_active)
        # Structural redo avoids the old eager full rebuild and only restores the hot pages.
        self._model.refresh_structural_indexes(self._index_pages or self._affected_pages)
        logger.debug(f"SnapshotCommand.execute() [redo]: {self._description}")

    def undo(self) -> None:
        """撤銷：從 before_bytes 還原文件，並重建 TextBlock 索引。"""
        self._model._restore_doc_from_snapshot(ram_bytes_of(self._before_bytes))
        if self._before_placeholder_active is not None:
            self._model._set_blank_placeholder_active(self._before_placeholder_active)
        # The remaining pages are rebuilt later through the model/controller lazy path.
        self._model.refresh_structural_indexes(self._index_pages or self._affected_pages)
        logger.debug(f"SnapshotCommand.undo(): {self._description}")


class UnverifiedHistoryStep(RuntimeError):
    """A :class:`VectorDeleteCommand` was asked to restore itself without the verified history step (B7 drafts 6a,
    I-2): there is no unverified route to its snapshots."""


class HistoryStepRefused(Exception):
    """A verified Undo/Redo refused before publication (B7 drafts 6a): nothing was assigned, no revision moved, the
    command stays on its stack.  ``reason`` is an ``ObjectOpRefusal`` the controller turns into a sentence."""

    def __init__(self, reason: Any, detail: str = "") -> None:
        super().__init__(detail or str(getattr(reason, "value", reason)))
        self.reason = reason


class HistoryStepStale(HistoryStepRefused):
    """The published document or the history moved while the candidate was verified (refused at admission;
    retryable)."""

    def __init__(self, detail: str = "") -> None:
        from model.object_op_refusal import ObjectOpRefusal

        super().__init__(ObjectOpRefusal.VECTOR_HISTORY_STALE, detail)


class VectorDeleteCommand(SnapshotCommand):
    """The history record of a vector delete or move (B7 drafts 6a, card C1).  Its boundaries are restored only through
    ``CommandManager.history_executor`` (``PDFModel._step_verified_history``): a private candidate is opened from the
    snapshot, made exact with the boundary's sidecar (``exact_before`` / ``exact_after``) and verified against the
    stored packed digest table (``vector_digest_before`` / ``vector_digest_after``) before one swap publishes it.
    ``undo()`` / ``execute()`` raise.  Built only by model/vector_paths/commit.py."""

    def __init__(
        self,
        model: Any,
        command_type: str,
        affected_pages: list,
        before_bytes: StoredRevision | bytes,
        after_bytes: StoredRevision | bytes,
        description: str,
        *,
        digest_before: bytes,
        digest_after: bytes,
        exact_before: Any,
        exact_after: Any,
    ) -> None:
        super().__init__(model, command_type, affected_pages, before_bytes, after_bytes, description)
        self.vector_digest_before = digest_before
        self.vector_digest_after = digest_after
        self.exact_before = exact_before
        self.exact_after = exact_after
        self._sidecar_blob = exact_before.to_bytes() + b"\x00" + exact_after.to_bytes()

    def _snapshot_chunks(self) -> tuple[StoredRevision | bytes, ...]:
        # the packed tables and the sidecar are history memory too: eviction counts only chunks (design 2.7, I-15);
        # a boundary contributes only while it is held in RAM (6b, design 2.1)
        return (
            *_ram_chunks(self._before_bytes, self._after_bytes),
            self.vector_digest_before, self.vector_digest_after, self._sidecar_blob,
        )

    def execute(self) -> None:
        raise UnverifiedHistoryStep("a vector delete is redone only through the verified history step")

    def undo(self) -> None:
        raise UnverifiedHistoryStep("a vector delete is undone only through the verified history step")


# ──────────────────────────────────────────────────────────────────────────────
# CommandManager
# ──────────────────────────────────────────────────────────────────────────────

_SAVED_UNREACHABLE = object()
"""Saved-marker value for a saved state that undo/redo can no longer return to."""


class HistoryOwnerMismatch(RuntimeError):
    """A history step was asked of a manager whose session is not the active one, or for a command another
    session's history recorded.  Raised before anything is read or written (B7 drafts 3)."""


SpillWriter = Callable[[StoredRevision | bytes], StoredRevision]
"""Writes one RAM boundary to a new FILE revision (same content and metadata) for the spill before eviction (B7 drafts
6b, design 2.7); built by the vector attempts (``model.vector_paths.history._spill_writer``), which reserve every file
before it is written and release it themselves."""


@dataclasses.dataclass(frozen=True)
class PreparedHistory:
    """A record applied to private copies of a manager's stacks (``CommandManager.prepare_record``); installed
    by ``CommandManager.install_prepared`` only while the manager is still at ``base_revision``."""

    base_revision: int
    undo: list
    redo: list
    saved_marker: object | None
    revision: int
    rewound_since_saved: bool | None = None  # a prepared history step sets it (CF17); None = leave it as it is


def _snapshot_metadata(snapshot: object) -> tuple:
    """What a :class:`DocSnapshot` carries beside its bytes, comparable by value."""
    book = getattr(snapshot, "book", None)
    book_key = None if book is None else (book.entries, book.protected, book.pages)
    return (book_key, getattr(snapshot, "xref_epoch", None), getattr(snapshot, "page_state", None))


_REVISIONS = itertools.count(1)


def next_revision() -> int:
    """A process-unique, increasing document revision tick (H3 as amended 2026-11-19)."""
    return next(_REVISIONS)


class CommandManager:
    """
    管理可撤銷指令的 undo/redo 堆疊（Command Pattern 的 Invoker）。

    Phase 6：統一 undo 堆疊，取代舊的檔案式 _save_state / undo / redo 機制。
    所有操作（文字編輯用 execute()，其他操作用 record()）統一由此管理器管理。

    使用流程：
        # 建構指令（包含事先擷取的頁面快照）
        snapshot = model._capture_page_snapshot(page - 1)
        cmd = EditTextCommand(model, page, rect, new_text, ...,
                              page_snapshot_bytes=snapshot, ...)
        # 執行並記錄
        command_manager.execute(cmd)
        ...
        # 撤銷 / 重做
        command_manager.undo()
        command_manager.redo()
        # 儲存後標記（重要：避免 has_pending_changes 誤報）
        command_manager.mark_saved()
    """

    MAX_UNDO_STACK_SIZE = 100
    MAX_UNDO_STACK_BYTES = 512 * 1024 * 1024  # 512 MiB

    def __init__(self):
        self._undo_stack: list[EditCommand] = []
        self._redo_stack: list[EditCommand] = []
        # A value never seen before after every execute / record / undo / redo, even a refused
        # or failed one (it may have written part of the document).  Unlike ``edit_count`` it
        # moves on undo and redo; the H22 slice guard compares it.  (The table cache keys on the
        # page's scratch-copy bytes instead: ``table_objects.PageInput``, H3.)
        self._revision: int = next_revision()
        # The saved marker identifies the saved STATE, not a stack length: the command
        # on top of the undo stack when mark_saved() ran (None = the empty base state).
        # A length can't tell "save -> undo -> a different edit" from the saved state,
        # nor survive eviction past the saved point; an identity can.
        # _SAVED_UNREACHABLE = the saved state can no longer be reached by undo/redo.
        self._saved_marker: object | None = None
        # An undo or redo ran since the last mark_saved(): it rewrote objects in
        # place, possibly ones the file on disk holds (a saved edit undone), so
        # the next save back of an unsigned document must not append (CF17).
        self._rewound_since_saved = False

    @property
    def revision(self) -> int:
        return self._revision

    @revision.setter
    def revision(self, value: int) -> None:
        # Every history step moves it, so it also moves the gate's write_epoch (a step that fails half-way
        # still counts: it may have written part of the document).
        self._revision = value
        if self.write_gate is not None:
            self.write_gate.touch()

    @property
    def rewound_since_saved(self) -> bool:
        """True when an undo/redo succeeded after the last ``mark_saved()`` (CF17)."""
        return self._rewound_since_saved

    # ──────────────────────────────────────────────────────────────────────────
    # 公開介面
    # ──────────────────────────────────────────────────────────────────────────

    write_gate: Any = None  # set by PDFModel.command_manager; None for a standalone manager
    # The session this history belongs to (bound when its DocumentSession is made) and the model's
    # "which session is active" (bound by PDFModel.command_manager).  None: a standalone / legacy
    # manager, no owner check (B7 drafts 3).
    owner_id: Any = None
    active_owner: Callable[[], Any] | None = None
    # B7 drafts 6b (design 2.2): called after a change of the live stacks that can make a stored boundary unreachable
    # (record / execute / a legacy undo or redo, which evict and discard the redo stack; clear).  Set only on a REAL
    # manager, by PDFModel.command_manager (the reachability sweep); a class attribute None, so the scratch manager of
    # prepare_record / prepare_step never sweeps.  A verified step sweeps in its own publication instead.
    on_mutated: Callable[[], Any] | None = None
    # B7 drafts 6b (design 2.7): the spill writer of a scratch manager, set only by prepare_record / prepare_step for
    # the duration of that preparation; None on every real manager, so a legacy record / execute / redo never spills.
    _spill_writer: SpillWriter | None = None

    # A4 (model.ocr_history), bound by PDFModel.command_manager on a REAL manager: what runs around one legacy step (the
    # page's OCR layer comes off and goes back on) and when a finished operation is recorded.
    step_scope: Callable[[Any, str, Any], Any] | None = None  # (command, direction, the caller's lease)
    on_recorded: Callable[[Any], Any] | None = None

    def _step_scope(self, cmd: EditCommand, direction: str, lease: Any) -> Any:
        if self.step_scope is None:
            return nullcontext(SimpleNamespace(done=False))
        return self.step_scope(cmd, direction, lease)

    def _notify_mutated(self) -> None:
        hook = self.on_mutated
        if hook is None:
            return
        try:
            hook()
        except Exception:  # noqa: BLE001 - the history change is done; a failed sweep only leaves files for the next
            logger.exception("the history sweep after a history change failed")

    def stored_file_paths(self) -> list[Path]:
        """The files of every stored boundary the LIVE history can still reach: the undo and redo stacks and the
        saved marker (design 2.2).  A RAM boundary names none."""
        commands: list[EditCommand] = [*self._undo_stack, *self._redo_stack]
        marker = self._saved_marker
        if isinstance(marker, EditCommand):
            commands.append(marker)
        return stored_file_paths_of(commands)

    def _check_gate(self, lease: Any = None) -> None:
        if self.write_gate is not None:
            self.write_gate.check(lease)
            self.write_gate.prepare_write()

    def _check_owner(self, cmd: EditCommand | None = None) -> None:
        """Refuse a step through the history of a session that is not active, or of a command another
        history recorded.  Before anything is read or written."""
        owner = self.owner_id
        if owner is None:
            return
        active = self.active_owner
        if active is not None and active() != owner:
            raise HistoryOwnerMismatch("this history belongs to a session that is not the active one")
        recorded = getattr(cmd, "history_owner", None) if cmd is not None else None
        if recorded is not None and recorded != owner:
            raise HistoryOwnerMismatch("the command belongs to another session's history")

    def execute(self, cmd: EditCommand, lease: Any = None) -> None:
        """
        執行指令並推入 undo 堆疊；同時清空 redo 堆疊（新操作使歷史失效）。

        Args:
            cmd: 已建構（含快照）且尚未 execute() 的 EditCommand 物件。
        注意：若指令已在外部執行完（如 SnapshotCommand），請改用 record()。
        """
        self._check_gate(lease)
        self._check_owner(cmd)
        self._stamp_owner(cmd)
        try:
            with self._step_scope(cmd, "execute", lease) as step:
                executed = cmd.execute()
                step.done = executed is not False
        finally:
            self.revision = next_revision()
        if executed is False:
            logger.debug(
                "CommandManager.execute(): command skipped undo record: %s",
                cmd.description,
            )
            return
        self._undo_stack.append(cmd)
        self._dedup_top_snapshot_pair()
        self._trim_undo_stack_if_needed()

        # 新操作使原 redo 歷史失效
        if self._redo_stack:
            logger.debug(
                f"CommandManager.execute(): 清空 redo 堆疊（{len(self._redo_stack)} 筆）"
            )
            self._discard_redo_stack()

        logger.debug(
            f"CommandManager.execute(): {cmd.description}，"
            f"undo 堆疊大小={len(self._undo_stack)}"
        )
        self._notify_mutated()

    def record(self, cmd: EditCommand, lease: Any = None) -> None:
        """
        記錄「已在外部執行完畢」的指令到 undo 堆疊（不重複呼叫 execute()）。

        適用情境：Controller 已先執行操作、後補建 SnapshotCommand 的流程：
            before = model._capture_doc_snapshot()
            model.delete_pages(pages)          # 操作已完成
            after  = model._capture_doc_snapshot()
            cmd = SnapshotCommand(...)
            model.command_manager.record(cmd)  # 補記，不重複執行

        Args:
            cmd: 已執行完的 EditCommand 物件（SnapshotCommand 等）。
        """
        self._check_gate(lease)
        self._check_owner(cmd)
        self._stamp_owner(cmd)
        if self.on_recorded is not None:
            self.on_recorded(cmd)
        # All-or-nothing: a failure in dedup, trim or the redo discard puts the history back as it was, and the
        # publish flag is the last thing set, so a lease that THIS method publishes always has a complete record
        # behind it.  (A history-free vector commit also publishes its lease, at the draft swap, with no record:
        # owner option A, B7 drafts 3 D25.)
        undo0, redo0, marker0 = list(self._undo_stack), list(self._redo_stack), self._saved_marker
        try:
            self.revision = next_revision()
            self._undo_stack.append(cmd)
            self._dedup_top_snapshot_pair()
            # 6b design 2.7: dedup, then the budget decision (a no-op unless prepare_record gave this scratch manager a
            # spill writer), then trim
            self._spill_top_if_over_budget(clone=False)
            self._trim_undo_stack_if_needed()
            if self._redo_stack:
                logger.debug(
                    f"CommandManager.record(): 清空 redo 堆疊（{len(self._redo_stack)} 筆）"
                )
                self._discard_redo_stack()
        except BaseException:
            self._undo_stack[:] = undo0
            self._redo_stack[:] = redo0
            self._saved_marker = marker0
            self.revision = next_revision()
            raise
        if lease is not None:
            def _undo_record() -> None:
                self._undo_stack[:] = undo0
                self._redo_stack[:] = redo0
                self._saved_marker = marker0
                self.revision = next_revision()

            lease.undo_record = _undo_record
            # D47 (1) (b): the commands ``_undo_record`` would put back (evicted, discarded redo, the old marker).  The
            # reachability sweep keeps their files while the live lease can still take this record back.
            lease.pending_restore = [*undo0, *redo0, *([marker0] if isinstance(marker0, EditCommand) else [])]
            lease.published = True
        logger.debug(
            f"CommandManager.record(): {cmd.description}，"
            f"undo 堆疊大小={len(self._undo_stack)}"
        )
        if lease is None:
            # Under a lease the transaction may still take this record back (``lease.undo_record`` restores the
            # evicted commands and the discarded redo stack), so this call does not sweep.  Any OTHER sweep during the
            # lease keeps those files too: ``PDFModel._reachable_temp_file_names`` adds the live lease's
            # ``pending_restore`` commands while its ``undo_record`` is set (D47 (1) (b), pinned in
            # test_vector_history_sweep.py); after the release the first sweep takes what the published record evicted.
            self._notify_mutated()

    def _stamp_owner(self, cmd: EditCommand) -> None:
        if self.owner_id is not None and getattr(cmd, "history_owner", None) is None:
            cmd.history_owner = self.owner_id

    def prepare_record(
        self, cmd: EditCommand, lease: Any = None, *, spill: SpillWriter | None = None,
    ) -> PreparedHistory:
        """``record(cmd)`` applied to private copies of the stacks (dedup, trim and the redo discard included):
        the live history is not touched until :meth:`install_prepared` (B7 drafts 3).  The commands themselves
        are shared, so nothing here may change an existing command: dedup only re-points ``cmd``'s own
        before-image.  ``spill`` (B7 drafts 6b, design 2.7): the caller's writer of a RAM boundary to a FILE revision;
        when the deduped history would exceed the byte budget, ``cmd`` (a vector delete, which no live stack holds yet)
        has its RAM boundaries written to FILE before the trim (:meth:`_spill_top_if_over_budget`)."""
        self._check_gate(lease)
        self._check_owner(cmd)
        draft = self._scratch_copy()
        draft._spill_writer = spill
        draft.record(cmd)
        return PreparedHistory(self.revision, draft._undo_stack, draft._redo_stack, draft._saved_marker, draft.revision)

    # the methods a scratch manager takes over from this one when a test or a subclass replaced them on the instance
    _SCRATCH_OVERRIDABLE = (
        "_dedup_top_snapshot_pair", "_spill_top_if_over_budget", "_trim_undo_stack_if_needed", "_discard_redo_stack",
    )

    def _scratch_copy(self) -> CommandManager:
        """A scratch manager over private copies of this one's stacks (``prepare_record`` / ``prepare_step``): no
        write gate, no sweep hook, no history executor (class defaults)."""
        draft = CommandManager()
        draft._undo_stack = list(self._undo_stack)
        draft._redo_stack = list(self._redo_stack)
        draft._saved_marker = self._saved_marker
        draft._rewound_since_saved = self._rewound_since_saved
        draft.owner_id = self.owner_id
        draft.MAX_UNDO_STACK_SIZE = self.MAX_UNDO_STACK_SIZE
        draft.MAX_UNDO_STACK_BYTES = self.MAX_UNDO_STACK_BYTES
        # the class's methods, so a test or a subclass that replaces one on this manager is honoured
        for name in self._SCRATCH_OVERRIDABLE:
            if name in self.__dict__:
                setattr(draft, name, self.__dict__[name])
        return draft

    def check_prepared(self, prepared: PreparedHistory) -> None:
        """Raise before anything is assigned when :meth:`install_prepared` may not run: another session is active
        (``HistoryOwnerMismatch``) or the history moved since :meth:`prepare_record` (``RuntimeError``)."""
        self._check_owner()
        if self.revision != prepared.base_revision:
            raise RuntimeError("the history moved while the record was prepared")

    def install_prepared(self, prepared: PreparedHistory) -> None:
        """The publication of a :meth:`prepare_record` result, after :meth:`check_prepared`: plain assignments only."""
        self._undo_stack = prepared.undo
        self._redo_stack = prepared.redo
        self._saved_marker = prepared.saved_marker
        self.revision = prepared.revision
        if prepared.rewound_since_saved is not None:
            self._rewound_since_saved = prepared.rewound_since_saved

    # The verified history step for a VectorDeleteCommand (B7 drafts 6a): bound by PDFModel.command_manager next to
    # ``active_owner``; called as ``history_executor(manager, cmd, direction, on_yield, on_published)`` and only from
    # this class (pinned by test_vector_history_candidate.py).  A class attribute: a scratch manager never inherits it.
    history_executor: Callable[..., Any] | None = None

    def prepare_step(self, direction: str, *, spill: SpillWriter | None = None) -> PreparedHistory:
        """The undo (``"undo"``) or redo (``"redo"``) stack move applied to private copies of the stacks, for a
        verified step that installs it in its publish swap (B7 drafts 6a, I-3).  Hand-written: it never calls the
        command (a scratch manager's undo/redo would, and a vector command's undo/execute raise).  Redo runs the same
        dedup and trim the live ``redo()`` runs, on the copies; dedup may re-point the command's own before-image to
        an equal neighbour (same precedent as :meth:`prepare_record`).  ``spill`` (B7 drafts 6b, design 2.7): between
        that dedup and the trim, a redo whose deduped history exceeds the byte budget puts a CLONE of the command with
        FILE revisions on the draft's undo stack; the live command is never changed (B-2)."""
        self._check_owner()
        draft = self._scratch_copy()
        if direction == "undo":
            if not draft._undo_stack:
                raise RuntimeError("nothing to undo")
            draft._redo_stack.append(draft._undo_stack.pop())
        elif direction == "redo":
            if not draft._redo_stack:
                raise RuntimeError("nothing to redo")
            draft._undo_stack.append(draft._redo_stack.pop())
            draft._dedup_top_snapshot_pair()
            draft._spill_writer = spill
            draft._spill_top_if_over_budget(clone=True)
            draft._trim_undo_stack_if_needed()
        else:
            raise ValueError(direction)
        draft._rewound_since_saved = True  # today's rule: every successful undo/redo (CF17)
        return PreparedHistory(
            self.revision, draft._undo_stack, draft._redo_stack, draft._saved_marker, next_revision(), True,
        )

    def _step(self, direction: str, lease: Any, on_yield: Any, on_published: Any) -> bool:
        self._check_gate(lease)
        stack = self._undo_stack if direction == "undo" else self._redo_stack
        if not stack:
            logger.debug("CommandManager.%s(): stack empty", direction)
            return False
        cmd = stack[-1]
        self._check_owner(cmd)
        if isinstance(cmd, VectorDeleteCommand):
            if self.history_executor is None:
                raise UnverifiedHistoryStep("no verified history step is bound to this history")
            # the executor publishes document, stacks and revision in one swap and runs on_published itself; the
            # manager moves nothing and bumps nothing afterwards (design 2.3 step 13)
            self.history_executor(self, cmd, direction, on_yield, on_published)
            try:
                self._note_verified_step(cmd, direction)
            except Exception:  # noqa: BLE001 - published and complete: never raised after the swap (I-14)
                logger.exception("after a published %s: the history's own tail failed", direction)
            return True
        try:
            with self._step_scope(cmd, direction, lease) as step:
                done = cmd.undo() if direction == "undo" else cmd.execute()
                step.done = done is not False
        finally:
            self.revision = next_revision()
        if done is False:
            logger.debug("CommandManager.%s(): command skipped: %s", direction, cmd.description)
            return False
        if direction == "undo":
            self._undo_stack.pop()
            self._redo_stack.append(cmd)
            self._rewound_since_saved = True
        else:
            self._redo_stack.pop()
            self._undo_stack.append(cmd)
            self._rewound_since_saved = True
            self._dedup_top_snapshot_pair()
            self._trim_undo_stack_if_needed()
        logger.debug(
            f"CommandManager.{direction}(): {cmd.description}，"
            f"undo 堆疊大小={len(self._undo_stack)}，"
            f"redo 堆疊大小={len(self._redo_stack)}"
        )
        self._notify_mutated()  # a legacy redo may evict (a verified step sweeps in its publication)
        if on_published is not None:  # one success routine for every step (design 2.4), after the stack move
            try:
                on_published(cmd)
            except Exception:  # noqa: BLE001 - the step is done; a failed refresh is logged, never a modal
                logger.exception("the refresh after a %s failed", direction)
        return True

    def _note_verified_step(self, cmd: EditCommand, direction: str) -> None:
        logger.debug(
            f"CommandManager.{direction}() [verified]: {cmd.description}，"
            f"undo 堆疊大小={len(self._undo_stack)}，"
            f"redo 堆疊大小={len(self._redo_stack)}"
        )

    def undo(self, lease: Any = None, *, on_yield: Any = None, on_published: Any = None) -> bool:
        """
        撤銷最近一次操作。

        ``on_yield(done, total)`` pumps a long verified step; ``on_published(cmd)`` is the caller's one success
        routine, run once after the step published (B7 drafts 6a).

        Returns:
            True 若成功撤銷，False 若 undo 堆疊為空，或 the command refused
            (e.g. high-fidelity STALE_UNDO — command retained on the stack).
            A verified step that refuses raises ``HistoryStepRefused`` (nothing moved, no revision bump).
        """
        return self._step("undo", lease, on_yield, on_published)

    def redo(self, lease: Any = None, *, on_yield: Any = None, on_published: Any = None) -> bool:
        """
        重做最近一次被撤銷的操作。

        Returns:
            True 若成功重做，False 若 redo 堆疊為空。  See :meth:`undo` for the keywords and the refusal.
        """
        return self._step("redo", lease, on_yield, on_published)

    def mark_saved(self) -> None:
        """
        標記當前狀態（undo 堆疊頂端的指令；空堆疊 = 基底狀態）為「已儲存狀態」。
        應在 PDFModel.save_as()（或 save()）成功後呼叫。

        The marker is the top command itself (identity), not the stack length, so a
        different history of the same length is never mistaken for the saved state.

        Phase 3 整合範例（pdf_model.py 的 save_as 末尾）：
            self.command_manager.mark_saved()
        """
        self._saved_marker = self._undo_stack[-1] if self._undo_stack else None
        self._rewound_since_saved = False
        logger.debug(
            f"CommandManager.mark_saved(): 已儲存標記，"
            f"undo_depth={len(self._undo_stack)}"
        )

    def _discard_redo_stack(self) -> None:
        """Drop the redo history; a saved state that lived only there is unreachable now
        (and the marker must not keep its command and snapshots alive)."""
        marker = self._saved_marker
        if marker is not None and any(c is marker for c in self._redo_stack):
            self._saved_marker = _SAVED_UNREACHABLE
        self._redo_stack.clear()

    def _note_evicted(self, evicted: list[EditCommand]) -> None:
        """Eviction removed the oldest commands: the empty base state and any evicted
        saved command can no longer be returned to by undo (the document still carries
        their effects), so the saved state is unreachable and must read as dirty."""
        if not evicted:
            return
        marker = self._saved_marker
        if marker is None or any(c is marker for c in evicted):
            self._saved_marker = _SAVED_UNREACHABLE

    def clear(self) -> None:
        """清空所有堆疊（開啟新 PDF 或關閉 PDF 時呼叫）。"""
        undo_count = len(self._undo_stack)
        redo_count = len(self._redo_stack)
        self._undo_stack.clear()
        self._redo_stack.clear()
        # Reset the saved marker so has_pending_changes() reads False after clear().
        self._saved_marker = None
        logger.debug(
            f"CommandManager.clear(): 已清空 undo({undo_count}) + redo({redo_count}) 堆疊"
        )
        self._notify_mutated()

    # ──────────────────────────────────────────────────────────────────────────
    # 狀態查詢
    # ──────────────────────────────────────────────────────────────────────────

    def _dedup_top_snapshot_pair(self) -> None:
        """堆疊頂端相鄰兩筆 SnapshotCommand 邊界快照相同時，共用同一 bytes 物件。

        典型情境：操作 N 的 after_bytes 與操作 N+1 的 before_bytes 內容相同
        （兩次 _capture_doc_snapshot 之間文件未變動）。bytes 不可變、還原端
        （fitz.open("pdf", ...)）內部複製，共用安全；可省下一份整文件快照。
        僅對 SnapshotCommand（整文件快照）做此最佳化。
        """
        if len(self._undo_stack) < 2:
            return
        prev = self._undo_stack[-2]
        curr = self._undo_stack[-1]
        if not isinstance(prev, SnapshotCommand) or not isinstance(curr, SnapshotCommand):
            return
        if isinstance(prev, VectorDeleteCommand) and isinstance(curr, VectorDeleteCommand):
            # the packed digest tables of one boundary too: the budget counts equal chunks once (content-keyed), so
            # two equal tables must be one object in RAM (6a Carbon slice review 4)
            if (
                prev.vector_digest_after is not curr.vector_digest_before
                and prev.vector_digest_after == curr.vector_digest_before
            ):
                curr.vector_digest_before = prev.vector_digest_after
        shared, own = prev._after_bytes, curr._before_bytes
        if shared is own:
            return
        # Equal bytes are not an equal boundary when the bookkeeping riding on them differs (a book or the
        # tools' page state changed between two captures of the same document, B7 drafts 3): sharing would
        # make undo of ``curr`` restore ``prev``'s bookkeeping.  Direction rule (6b design 2.7: dedup never re-points a
        # FILE boundary at a RAM one, and a non-vector command stays RAM): two RAM sides compare bytes directly (a
        # memcmp, measured 23x cheaper than two BLAKE2b passes on the GUI thread, 12-19); two non-RAM sides compare
        # (size, BLAKE2b-256) through the revision API; a mixed pair is never deduplicated.
        size = revision_size(shared)
        shared_ram = getattr(shared, "is_ram", isinstance(shared, bytes))
        own_ram = getattr(own, "is_ram", isinstance(own, bytes))
        if shared_ram != own_ram:
            return
        if shared_ram:
            same_content = size == revision_size(own) and shared == own
        else:
            same_content = size == revision_size(own) and revision_hash(shared) == revision_hash(own)
        if same_content and _snapshot_metadata(shared) == _snapshot_metadata(own):
            curr._before_bytes = shared
            logger.debug("CommandManager: deduplicated adjacent snapshot boundary (%s bytes shared)", size)

    def _spill_top_if_over_budget(self, *, clone: bool) -> None:
        """The spill before eviction (B7 drafts 6b, design 2.7), after dedup and before the trim; a no-op without a
        spill writer (every real manager).  When the top command is a vector delete with a RAM boundary and the
        DEDUPED RAM total (``_unique_byte_total``) exceeds the byte budget, its RAM boundaries are written to FILE
        revisions, the before-image too even when dedup aliased it to the neighbour's RAM ``after`` (un-aliased: the
        neighbour may be evicted next); then dedup runs again, so a FILE boundary shares an equal FILE neighbour (by
        size, hash and metadata; never a RAM one, D45).  ``clone``: a redo, whose command a live stack still holds, puts
        a CLONE with the FILE revisions on this draft's undo stack (and moves the saved marker to it) instead of
        changing the command (B-2).  A spill that cannot be written (a storage failure, or the file that cannot be read
        back) leaves the command in RAM and today's eviction rule applies; an allocation failure propagates (the
        attempt's: a restart on FILE, or MEMORY there); any other error propagates."""
        spill = self._spill_writer
        if spill is None or not self._undo_stack:
            return
        cmd = self._undo_stack[-1]
        if not isinstance(cmd, VectorDeleteCommand):
            return
        before, after = cmd._before_bytes, cmd._after_bytes
        if not (_holds_ram(before) or _holds_ram(after)):
            return
        # what the budget decision sees is what survives count eviction (5vi review F2: spilling a command whose
        # older neighbours the count trim drops anyway is a needless full-document write)
        total = self._unique_byte_total(skip=max(0, len(self._undo_stack) - self.MAX_UNDO_STACK_SIZE))
        if total <= self.MAX_UNDO_STACK_BYTES:
            return
        try:
            if _holds_ram(before):
                before = spill(before)
            if _holds_ram(after):
                after = spill(after)
        except Exception as exc:
            if doc_bytes.is_out_of_memory(exc):
                raise
            if not (doc_bytes.is_storage_failure(exc) or isinstance(exc, doc_bytes.PrivateSourceReadError)):
                raise
            logger.warning(
                "CommandManager: the vector delete's boundaries stay in RAM (the spill could not be written: %s)", exc,
            )
            return
        target = copy.copy(cmd) if clone else cmd
        target._before_bytes = before
        target._after_bytes = after
        if target is not cmd:
            self._undo_stack[-1] = target
            if self._saved_marker is cmd:
                self._saved_marker = target
        logger.info(
            "CommandManager: history RAM %s bytes over the budget %s; the newest vector delete's boundaries went to FILE",
            total, self.MAX_UNDO_STACK_BYTES,
        )
        self._dedup_top_snapshot_pair()

    def _trim_undo_stack_if_needed(self) -> None:
        """Evict oldest undo entries when count or byte budget is exceeded."""
        overflow = len(self._undo_stack) - self.MAX_UNDO_STACK_SIZE
        if overflow > 0:
            self._note_evicted(self._undo_stack[:overflow])
            del self._undo_stack[:overflow]
            logger.debug(
                "CommandManager: evicted %s oldest undo commands to enforce max=%s",
                overflow,
                self.MAX_UNDO_STACK_SIZE,
            )

        total_bytes = self._unique_byte_total()
        if total_bytes <= self.MAX_UNDO_STACK_BYTES:
            return
        dropped: list[EditCommand] = []
        while len(self._undo_stack) > 1 and total_bytes > self.MAX_UNDO_STACK_BYTES:
            dropped.append(self._undo_stack.pop(0))
            total_bytes = self._unique_byte_total()
        if dropped:
            self._note_evicted(dropped)
            logger.debug(
                "CommandManager: evicted %s oldest undo commands to enforce byte budget=%s (remaining=%s bytes)",
                len(dropped),
                self.MAX_UNDO_STACK_BYTES,
                total_bytes,
            )
        if total_bytes > self.MAX_UNDO_STACK_BYTES:
            logger.warning(
                "CommandManager: newest command (%s bytes) exceeds byte budget %s — keeping it",
                total_bytes,
                self.MAX_UNDO_STACK_BYTES,
            )

    def _unique_byte_total(self, skip: int = 0) -> int:
        """RAM bytes of the stack; ``skip`` leaves out that many oldest commands (the ones count eviction drops)."""
        # Dedup by CONTENT, not id(): adjacent boundary pairs are aliased to one
        # object by _dedup_top_snapshot_pair, but byte-identical snapshots that are
        # *non-adjacent* (e.g. a fresh capture matching an earlier doc state) remain
        # distinct objects. An id()-keyed sum double-counts those against the budget
        # and evicts prematurely. bytes are hashable (CPython caches the hash on the
        # object), so a content-keyed set is exact and amortized-cheap across the
        # repeated calls in the trim loop.
        # Chunks are what a command holds in RAM (a non-RAM revision is never a chunk, 6b design 2.1); a RAM
        # revision is bytes, so the content-keyed set stays as it was.
        seen: set[StoredRevision | bytes] = set()
        total = 0
        for cmd in self._undo_stack[skip:]:
            for chunk in cmd._snapshot_chunks():
                if chunk not in seen:
                    seen.add(chunk)
                    total += revision_size(chunk)
        return total

    def can_undo(self) -> bool:
        """是否有可撤銷的操作（供 UI 啟用/停用 Undo 按鈕）。"""
        return bool(self._undo_stack)

    def can_redo(self) -> bool:
        """是否有可重做的操作（供 UI 啟用/停用 Redo 按鈕）。"""
        return bool(self._redo_stack)

    @property
    def undo_count(self) -> int:
        """undo 堆疊中的操作數量。"""
        return len(self._undo_stack)

    @property
    def redo_count(self) -> int:
        """redo 堆疊中的操作數量。"""
        return len(self._redo_stack)

    def has_pending_changes(self) -> bool:
        """
        是否有尚未存檔的文字編輯變更。

        Compares the CURRENT state (top undo command; None = empty base) with the
        saved state by identity, not by stack length:
          - 執行了編輯但尚未存檔 → True
          - 存檔後再 undo（檔案內容已與磁碟不同）→ True
          - 存檔 → undo → 不同的新編輯（堆疊長度相同）→ True
          - 存檔點被淘汰（超出上限）後 → True，即使 undo 到堆疊為空
          - 剛存檔後 / undo→redo 回到存檔點 / clear() 後 → False

        設計說明：此方法僅追蹤文字編輯（EditTextCommand）的變更狀態，
        檔案整體是否已儲存仍由 pdf_model.py 的 has_unsaved_changes() 主控。
        Phase 4 可考慮將兩者整合。
        """
        current = self._undo_stack[-1] if self._undo_stack else None
        return current is not self._saved_marker
