# B7 drafts 6a: Undo/Redo verified on a private candidate before publication (design)

<!-- Paths are repo-relative on purpose (device-guard). Design only: nothing here is implemented. -->

Order item 6a of plans/b7-drafts.md. Governing decisions: D15, D19, D23-D26, D32, D33 (plans/b7-drafts-decisions.md);
source design: plans/b7-class-design-xhigh.md section 3 ("Verify the stored whole-document digest on a privately
prepared Undo/Redo revision before publishing it") and section 5 row 6 ("Corrupt an unrelated object in an Undo/Redo
candidate and require refusal before publication"); r5 should-fix "Undo/Redo never verify the saved vector digests"
(plans/b7-review-r5.md); TODOS residual "B7 drafts 3 (a) and (c)". D23's closing clause "(undo/redo fidelity is 6a)"
is BINDING: 6a must restore the `/Length` form and trailer entries, not only verify. Base read: lane/b7-drafts working
tree with step 5 uncommitted (12-08). Revision 2 (same day) after an independent critique; its points are folded in.
Revision 3 (12-08 afternoon) after an independent code-checked review (Opus, read-only): prepare_step specified as a
hand-written stack move, D33 interaction, packed-table contents and peak count, post-swap duties named (handle
retire, resolver, page state), one success refresh, I-19 hardened, tests 4.1-3/10/17 and churn corrected, U-6a-1
decided. Decision number for the implementer: D34 (D33 is taken by the graph-edge shortcuts).

## 1. Problem statement

### 1.1 What Undo/Redo of a vector delete does today

The controller's delete (`PDFController._on_vector_delete` -> `PDFModel.record_vector_delete` ->
`commit_vector_plan(record=True)` -> `model/vector_paths/commit.py:_run`) records an ordinary `SnapshotCommand`
(`command_type="vector_delete"`) through `CommandManager.prepare_record`, published in the swap
(`PDFModel._publish_vector_draft`). Its two boundaries:

- `before` = `DocSnapshot.of(_with_trailer(base, wanted_trailer), book, xref_epoch, page_state)`, where `base` is the
  D15 isolated-copy serialization of the published handle (`garbage=0`, `no_new_id=1`, KEEP).
- `after` = the same over `serialize_in_memory(draft, garbage=0, no_new_id=1, KEEP)` of the verified draft.
- `vector_digest_before = t0`, `vector_digest_after = t1`: `DigestTable`s taken on the DRAFT, i.e. after
  `_match_source` padded the xref table to the source's length, put indirect `/Length` references back and set the
  trailer entries back. Both carry `edges` (graph pass).

`PDFController.undo()` / `redo()` call `_cancel_search()` first, then `command_manager.undo()` / `redo()` with no
lease. The manager checks the gate (`_check_gate(None)`: raises `WriteGateBusy` while any transaction holds it) and
the history owner (D24), then calls `cmd.undo()` / `cmd.execute()`, which is
`PDFModel._restore_doc_from_snapshot(bytes)` followed by `refresh_structural_indexes(affected)`.
`_restore_doc_from_snapshot`:

1. opens a new handle from the bytes (`fitz.open("pdf", bytes)`, re-authenticated when needed),
2. closes the published handle,
3. assigns through the `doc` setter, which runs `_retire_replaced_handle` and, for a session, the epoch/generation
   updates and `_retire_dead_handle_results` BEFORE `session.doc = value`, then
   `_reserve_xref_numbers(new, reserved_xref_length)` (pdf_model.py ~938-962),
4. sets the snapshot's xref epoch, restores the maintenance book, then the tools' page state.

Only after `cmd.undo()` returns does the manager move the command between its stacks; its `finally` moves
`revision` on every return (edit_commands.py ~1604-1607 / ~1639-1642).

It does not write INTO the published handle (no in-place restore), but it publishes a new handle with no check at
all. Facts from the code:

- (F1) No verification. `vector_digest_before/after` are written in commit.py and never read in production
  (`verify_vector_digest` is called only by tests). r5 should-fix and TODOS residual (c) are open. Two documents
  describe a controller call that does not exist: the comment at model/edit_commands.py ~1266-1268 and
  plans/cad-vector-object-editing-handoff.md:349; 6a fixes both texts.
- (F2) Not atomic. The old handle is closed before the setter runs; inside the setter the retire calls run before
  the handle is assigned; the book, page state and `refresh_structural_indexes` run after it. A raise in any of them
  leaves the session on a new (or closed) handle while the manager does not move the stack: the document is at
  `before(V)` and history still says `V` is applied. The controller then shows the modal
  `_report_history_step_failure` dialog, whose docstring (pdf_controller.py ~5277-5279: "a raise leaves both stacks
  exactly as they were and the command stays retryable") is wrong for this case; 6a corrects it.
- (F3) No admission. Nothing compares the published revision (session, generation, content revision) or the history
  revision with what the step was decided against, and no lease is held, so the D27/D30 lifecycle deferral
  (`_transaction_holds_document()`) does not cover the step. Today the step never yields, so this is latent; a
  verification pass on a CAD file must yield (Astra measured Undo/Redo verify 0.56 s on hvac-dwg and 11-16 s on the
  50.5 MB / 334k-xref file, plans/b7-class-design-xhigh.md "Storage ladder"), and then it is real.
- (F4) Fidelity (D23, binding for 6a). The bytes carry direct `/Length` (MuPDF's full write normalises them). The
  trailer's document entries are kept only when `_with_trailer` recognises the layout (commit.py ~169-186);
  otherwise the writer's trailer (custom keys dropped).
- (F5) Busy path. A busy gate reaches the generic `except Exception` and opens the modal dialog instead of the busy
  sentence, after `_cancel_search()` has already cancelled a running search. (No vector undo refuses today: a vector
  `SnapshotCommand` never returns False. The "refused step still bumps the revision" behaviour exists only for the
  legacy STALE_UNDO / STALE_PLAN commands and stays theirs.)
- (F6) Selection (D32). The success branch runs `_invalidate_active_render_state`, `_drop_object_selection` (object
  selection) and the refresh; the vector selection is not cleared in the model or the view, and the intent sequence
  does not advance. The stamp check keeps Del safe (stale-token toast), but a dead box stays drawn and a pending scan
  answer is dropped only when it arrives.

### 1.2 Why this conflicts with the draft/publish-swap model

- D25: a publication is admission with nothing assigned, then plain assignments only; a failure before the swap
  leaves everything untouched, a failure after it leaves a complete successor. F2 and F3 break both halves.
- D15/D23: delete publishes only a draft that passed the outcome check against the published handle
  (`_source_mismatches`). Undo/redo publish bytes nobody checked, in a form D23 explicitly left to 6a (F1, F4).
- The class design's rule "verify before publishing, never latch after" (r5 item 1 class): wiring
  `verify_vector_digest` after today's restore would only latch a bad document that readers already saw. That is the
  r5 inner-rollback shape again.
- D24/D32: the owner check exists, but the step publishes without the selection/intent rules every other
  publication follows.

### 1.3 Possible false refusals a verified design must close first

t0/t1 describe the draft AFTER `_match_source`; the stored bytes can reopen to something else:

- (a) Xref length, UNVERIFIED. `equivalent()` compares `xref_length`. `_match_source` pads the draft to the
  source's length ("reserved numbers, R8-SIG-B", commit.py ~131-134); the setter pads a restored handle to the
  session's `reserved_xref_length` (pdf_model.py ~952). Whether a `garbage=0` write drops trailing empty slots is not
  established: `_reserve_xref_numbers`' docstring says only a pruning save (`garbage >= 1`) drops them
  (pdf_model.py ~1042-1043), which contradicts the need for the pad in `_match_source`. No vector test sets
  `reserved_xref_length`. Treated as a risk until test 4.1-2a exists; the put-back below is harmless if it never
  fires.
- (b) Trailer, only when `_with_trailer` falls back (unrecognised layout, or a reopened trailer that differs).
  `equivalent()` compares the trailer leg minus `commit_state._TRAILER_SKIP` (`ID`, `Size`, `Length`, `Prev`, `W`,
  `Index`, `Filter`, `DecodeParms`, `Type`, `XRef`, `DL`; commit_state.py ~144), so a dropped custom key fails it.
  Today's `verify_vector_digest` after a plain undo would fail the same way.
- (c) `/Length` form: invisible to the digest (stripped), so not a refusal; it is the D23 fidelity gap (F4).

## 2. Design (recommended: B-lite, section 3)

### 2.1 Scope and routing

- Verified path for every `VectorDeleteCommand(SnapshotCommand)`: the subclass commit.py makes, which carries the
  vector digests and the exactness sidecar (2.2); routing is `isinstance`, not `vector_digest_before is not None` (a
  hand-built command with digests set but no sidecar cannot be restored exactly). Being a `SnapshotCommand` keeps
  `_dedup_top_snapshot_pair` and `_unique_byte_total` working. Its plain `undo()` / `execute()` raise
  `UnverifiedHistoryStep` (no caller can restore it unverified).
- Every other `SnapshotCommand`, `EditTextCommand`, `AddTextboxCommand` keeps its current path, including its
  revision bump on a False return. Extending the candidate path to them is the open owner item "whether cloning
  extends beyond vector edits" (class design), not 6a.
- The hook lives in `CommandManager.undo/redo`, not in the controller: `CommandManager.history_executor` (bound by
  `PDFModel.command_manager`, like `active_owner`) is called for a verified command. This is the hook position and
  publish order plans/ocr-layer-survives-undo-design-astra.md section 1/4 already chose ("check the top -> build the
  candidate -> restore -> verify -> [reconcile OCR -> verify OCR] -> publish document, command state and stack"); 6a
  builds it without the bracketed OCR steps, so the OCR card plugs in instead of replacing it.
- Signature: `CommandManager.undo(lease=None, *, on_yield=None, on_published=None)` / `redo(...)`, forwarded to
  `history_executor(manager, cmd, direction, on_yield, on_published)`; the controller passes
  `on_yield=self._vector_pump` and its success refresh as `on_published` (delete's `notify_published` order: the
  refresh runs before queued OCR drains). Return contract `True` / `False` unchanged, plus
  `HistoryStepRefused(reason)` for a refusal of the verified path (typed, so the controller tells it from a crash).

### 2.2 The exactness sidecar (captured at delete time)

`_match_source(source, draft)` already computes what the candidate needs; it returns it as `BoundaryExactness`
(frozen):

- `xref_length`: the length the table was taken at (t0 for `before`, t1 for `after`),
- `length_refs`: `{stream xref: "N G R"}` for every indirect `/Length` it put back,
- `trailer`: `trailer_entries(source)` (exact text),
- `page_xrefs`: the page object list.

`after_exact` has the SAME `length_refs` and trailer as `before_exact` (an in-place stream is admitted only when its
dictionary holds no reference, `/Length` included, commit.py ~327-330, and copies are new xrefs with direct
lengths), and `xref_length = t1.xref_length`. Stored on the command, not on the `DocSnapshot`: dedup may share bytes
with a neighbour command that has no sidecar. A few bytes per indirect `/Length`; counted with the packed tables
(2.7).

### 2.3 The step (model, GUI thread)

`PDFModel._step_verified_history(manager, cmd, direction, on_yield, on_published)`:

1. Admission pre-check, nothing read from the document: D24 `manager._check_owner(cmd)` (raises
   `HistoryOwnerMismatch`), the command is the top of the right stack, `self.doc` is open. Take
   `write_transaction("vector_undo" | "vector_redo", on_published=<guarded wrapper>)` (pinned lease: D27/D30
   lifecycle deferral; OCR queued and drained after the release). The kind MUST start with `vector` (the lease stays
   pinned only for such kinds, pdf_model.py ~4597). `write_transaction`'s `on_published` takes no arguments
   (~4589): the wrapper closes over the command, like delete's `notify()` (~4502). `WriteGateBusy` propagates.
   `HistoryOwnerMismatch` is a `RuntimeError` subclass: every handler that maps a `RuntimeError` (e.g. from
   `check_prepared`) to STALE catches `HistoryOwnerMismatch` first.
2. Record the base: `session_id`, `source = self.doc`, `handle_generation`, `content_revision`, `manager.revision`.
3. Candidate: `fitz.open("pdf", bytes)` + `_reauthenticate_if_needed` (vector deletes refuse encrypted sources, so a
   no-op today; kept so 6b and any later widening share one path). Seam: `candidate_from(snapshot)`; 6b adds the
   temp-file rung behind it (D19). `is_repaired` after open -> refuse `VECTOR_HISTORY_UNREADABLE`.
4. Put-back on the private candidate (`_apply_exactness(candidate, exact)`, the helper `_match_source` itself uses
   after this step, one implementation): pad to `exact.xref_length`; set each `length_refs` entry where the named
   object holds the stream's raw length (D23's rule); set the trailer entries that differ. Closes 1.3 (a)(b) and the
   D23 fidelity gap (c) before any check.
5. Verify (all on the candidate, pumped via `on_yield` every 50 ms of work):
   - `cs.digest_table(candidate, on_yield=on_yield)` with `graph=False` (equivalence does not read edges; D33's
     `reuse=` does not apply either: it needs the same handle, and the candidate is new), then the comparison in
     PACKED form: pack `now` with the same packer and compare it with the stored blob (stored = t0 for undo, t1 for
     redo), keeping `equivalent()`'s moved-container rule (commit_state.py ~731-734) and its `xref_length` compare
     (~740). One implementation: `equivalent()` itself is re-expressed over the packed form, so the dict form is
     never rebuilt from a blob (peak, 2.7).
   - Sidecar-entries-only length check, no second full stream walk: for each `length_refs` entry the candidate holds
     exactly that reference and the named object holds the raw length; `xref_length` and the page list equal; the
     trailer entries equal (canonical); not repaired. (Implementation choice: a separate loop over the sidecar only,
     or a hook in `digest_table`'s slot loop; either way it yields.) Streams outside the sidecar are not re-walked:
     their direct `/Length` is the writer's own and the digest already covers their content.
   - Any mismatch -> refuse `VECTOR_HISTORY_MISMATCH` (log the first 20 xrefs). No latch: nothing was published.
6. Pad to the session's `reserved_xref_length` (what the `doc` setter does today), still private.
7. Prepare history privately: `manager.prepare_step(direction) -> PreparedHistory` (next to `prepare_record`, same
   private-copy rule) is a HAND-WRITTEN stack move on private copies of the stacks, and never calls the command:
   NOT `prepare_record`'s pattern of driving a scratch manager (edit_commands.py ~1560-1573), because a scratch
   `undo()`/`redo()` calls `cmd.undo()`/`execute()` (~1605, ~1640), which raise under I-2, and a scratch manager
   that inherited `history_executor` would re-enter the executor. Undo: pop the undo top, push it on redo,
   `rewound_since_saved = True` when the step leaves the saved marker's position (today's rule). Redo: pop the redo
   top, push it on undo, then the same dedup (`_dedup_top_snapshot_pair`) and trim (`_trim`, with `_note_evicted`)
   the live `redo()` runs, on the copies. `PreparedHistory` gains `rewound_since_saved` (CF17). Redo's dedup may
   re-point `cmd._before_bytes` to an equal neighbour object before admission (edit_commands.py ~1736): benign (same
   bytes, same metadata, by the dedup rule) and the same precedent `prepare_record` already accepts. Pinned by
   4.1-17.
8. Prepare bookkeeping privately: the restored `pending_edits` list and `fidelity_protected_pages` set computed from
   the snapshot's `MaintenanceBook` (today `book.restore` assigns into the model; split into compute + assign, the
   legacy path calls the same pair), the snapshot's `xref_epoch`.
9. Admission (nothing assigned; any change -> `HistoryStepStale`, refusal `VECTOR_HISTORY_STALE`, retryable): lease
   live, active session == base session, `self.doc is source`, generation and content revision unchanged,
   `manager.check_prepared(prepared)` (D24 again plus the history revision).
10. The swap: one chokepoint shared with delete (`_publish_vector_draft` generalised to `_publish_candidate`), plain
    assignments only, NOT through the `doc` setter (its retire calls run before the assignment, F2): `session.doc`,
    new `handle_generation`, `xref_epoch` from the snapshot, `tiered_commit_engine = None`,
    `persisted_xref_length = None`, new `edit_revision`, `vector_indexes = {}`, `vector_selection = None`,
    `pending_edits`, `fidelity_protected_pages`, history stacks + marker + revision + `rewound_since_saved`
    (`install_prepared`). `edit_count` is NOT changed (undo/redo never changed it; the saved-marker identity decides
    dirtiness). `secure_save_required` stays True (I-12). `lease.published = True`. The no-session branch (the
    `_legacy_*` fields, pdf_model.py ~4554-4562) gets the same assignments, as delete's swap does.
11. After the swap, every step guarded (`try/except Exception: logger.exception`), never raised, in this order:
    `_retire_replaced_handle(source, candidate)` (it queues a private `live_*.pdf` temp file for deletion,
    pdf_model.py ~6572-6595; both the `doc` setter ~943 and delete's swap ~4576 call it, and a swap that bypasses
    the setter must call it too, or save -> delete -> undo leaks the temp file); the source-run resolver's
    `invalidate(page)` for every affected page (delete's swap does it at ~4573-4575, no undo path does today);
    tools' `restore_page_state(snapshot.page_state)` ALWAYS, as the legacy path does (~5827-5828): no "only when it
    differs" shortcut, because `WatermarkTool.capture_page_state` mutates tool state (`_reconcile`,
    watermark_tool.py ~388) and skipping the restore also skips `_materialize` (~409);
    `refresh_structural_indexes(affected)` (NOT lazy: it clears and rebuilds the affected pages inline,
    ~2255-2266, so its time counts toward the unpumped stall and is measured in 4.4); `_retire_dead_handle_results`,
    close the replaced handle, `_sweep_retired_live_copies`, `_trim_vector_cache`. Reason: a raise inside the
    `write_transaction` block after the swap reaches
    `_recover_unpublished`, which sets `lease.published = False` (pdf_model.py ~4631), so `on_published` is skipped
    (~4615) and the user sees an error over a completed publication.
12. `write_transaction` ends in its existing order: `on_published(cmd)` runs while the lease is still held, then
    the lease is released, then queued OCR drains (each proof re-checked against the new revision). The
    `on_published` passed in is wrapped so a raise in the controller refresh is logged, not propagated: otherwise it
    escapes through `write_transaction`'s `finally`, through the manager, into the controller's generic `except`
    (modal 「復原失敗」 over a published step).
13. The executor returns to the manager, which does nothing more for a verified command: no stack move (the swap
    installed the stacks, so the stack moves exactly once) and no `finally: self.revision = next_revision()` (the
    revision `install_prepared` set is the published one; a second bump would make a stamp a reader just took stale
    for nothing, D29 re-dispatch churn). Anything the manager still does after the executor returns is inside the
    same guard.

A refusal anywhere in 1-9 closes the candidate, moves no revision, sets no latch and leaves the command on its stack.

### 2.4 Controller

- One success routine, run exactly once per step: the controller passes its success routine as `on_published` for
  EVERY undo/redo, and the manager calls it after a legacy step's stack move as well (inside the manager, after
  `cmd.undo()`/`execute()` returned True). The controller keeps no success branch of its own after
  `command_manager.undo()` returns, so a verified step (which already ran it inside `write_transaction`) is not
  refreshed twice and the intent is not advanced twice. 4.2-2 asserts exactly one call.
- `undo()` / `redo()`:
  - Ignore the call while a history step of this controller runs or within the same event-loop turn after it ends
    (I-19: queued Ctrl+Z/Ctrl+Y delivered after the pump are dropped, not replayed). Key auto-repeat stays ON
    (owner 12-08: 「我想要連續復原」): an application event filter drops an Undo/Redo key event whose timestamp
    precedes the end of the last history step, because Qt may deliver posted events before the user input it
    deferred under `ExcludeUserInputEvents` (pdf_controller.py ~5471), which would lift a timer-only guard too
    early. Holding Ctrl+Z therefore keeps undoing: the next auto-repeat that arrives AFTER a step ends starts the
    next step (instant steps repeat exactly as today); releasing the key stops at once, with no backlog replayed.
  - `WriteGateBusy` -> `_refuse_busy("undo"/"redo")` (busy sentence, no modal dialog).
  - `HistoryStepRefused` -> toast `REASON_SENTENCES[reason]` (sentences: owner item U-6a-1),
    `_update_undo_redo_tooltips()`, no refresh; the same refusal pressed again toasts again (no dedup of toasts).
  - Other exceptions keep `_report_history_step_failure`; its docstring is corrected (F2). `_cancel_search()` runs
    on this branch too: a legacy restore that raised may have left a half-restored document (F2).
  - `_cancel_search()` otherwise moves to the success routine (I-20): a busy or refused step changed nothing, so a
    running search keeps running.
- Success (EVERY command, not only vector ones: every undo/redo is a publication, D32 (2)): `_cancel_search()`,
  `_invalidate_vector_selection()` (model selection, view box, intent advance = pending scan and its message
  cancelled), then today's `_invalidate_active_render_state`, `_drop_object_selection`, `_refresh_after_command`,
  tooltips. For the verified path this is the `on_published` callback.

### 2.5 View

No new view code expected: the box is cleared by the controller; `_displayed_token()` already gates Del and the
menu. The red test pins it (4.3).

### 2.6 Selection, index, revision (D32 interaction)

- The swap clears the session's selection and empties its index cache (handle changed; the pre-delete index is not
  carried on the command: memory, and the scan child re-derives it on the next click).
- A scan answer that lands during the pumped verification installs under the pre-step revision and is then dropped
  by the swap (empty cache); a scan request made before the step is cancelled by the intent advance; one answered
  after it is dropped by the revision check (D32 (3)). User input is deferred during the pump
  (`ExcludeUserInputEvents` defers, it does not drop, pdf_controller.py ~5471): clicks and keys arrive after the
  step; history keys are handled by I-19.
- `published_revision()` moves (new generation): readers re-dispatch through D29; search hits of the older revision
  stay listed (open owner item from 4a, unchanged).

### 2.7 Memory cost

- Eviction runs on `_unique_byte_total`, which sums `_snapshot_chunks()` (edit_commands.py ~1742-1791);
  `_byte_size` has no production caller. So the digest tables are counted only if they are chunks: the command
  stores each table WITHOUT `edges` and WITHOUT `edge_keys` (D33 added 16 B per xref; the dict tables commands hold
  today are larger than first assumed and uncounted), PACKED (always, no threshold) into one bytes blob
  (`xref_length` first, then sorted `xref` uint32 + 16-byte entry digest, about 20 B per xref; pages, containers, trailer and dangling serialised after it), and
  `VectorDeleteCommand._snapshot_chunks()` returns `(before, after, packed_t0, packed_t1, sidecar_blob)`. On the
  334k-xref sample that is about 6.7 MB per table, 13 MB per command, against two full serializations. The step
  compares in packed form (2.3 step 5), never unpacking the stored blob.
- Counting makes eviction earlier on CAD files; the 512 MiB / 100 policy and "newest kept even if oversized" are the
  owner's (11-28) and unchanged. 6b acceptance adds the row "how many vector deletes fit in the 512 MiB budget on the
  334k-xref sample".
- Peak during a step: published handle + candidate handle + one digest pass, INCLUDING the pass's own Python dict
  table `now` (tens of MB on the 334k-xref file, estimated, not measured) until it is packed; the stored side stays
  packed. Had the stored blob been unpacked too, a second whole-document dict would have doubled that. Measured only
  for delete (143 MiB extra
  on hvac-dwg, 539 MiB on the 334k-xref file, storage-ladder note); whether `fitz.open("pdf", bytes)` copies the
  buffer is not established. Undo/redo peak RAM and time are OWED in the 6a acceptance run; the ladder (6b) owns what
  happens when a candidate does not fit.

### 2.8 Failure and refusal table

| Where | Outcome | User sees (sentences: U-6a-1) |
|---|---|---|
| gate busy | nothing read, search kept | busy sentence |
| owner mismatch (D24) | nothing read | today's history-failure dialog (unreachable by construction) |
| candidate open raises / repaired | candidate closed | UNREADABLE toast, step stays |
| digest or sidecar mismatch | candidate closed, no latch | MISMATCH toast, step stays (repeats on every try) |
| stale at admission | candidate closed | STALE toast, retry works |
| MemoryError while preparing | candidate closed | memory toast (6b replaces it with the next rung) |
| raise after the swap, in the manager tail or in `on_published` | logged; successor complete; stack moved once; `lease.published` stays True | normal refresh (or a partial one if the refresh itself raised), no modal |
| process death | nothing on disk changed (RAM only) | n/a |

## 3. Alternatives

| | Shape | For | Against |
|---|---|---|---|
| A | Verified private candidate, digest only (`equivalent` vs t0/t1), padding + trailer put back first; `/Length` stays direct. | Smallest change; closes F1-F3, F5, F6 and the false refusals. | Violates D23's binding "(undo/redo fidelity is 6a)": undone revisions keep direct `/Length`. |
| B-lite (recommended) | A plus the sidecar's indirect `/Length` put back, and a length check over the sidecar entries only (2.3 step 5). | Meets D23's clause; one `_apply_exactness` helper shared by delete and history; cost = a few bytes per indirect `/Length` and a loop over those entries only, no second full stream walk. | No on-disk effect: `secure_save_required` stays True through undo and the secure save is a full rewrite (`SECURE_SAVE_GARBAGE_LEVEL = 1`), which writes direct `/Length` again. It does NOT make the next delete's check stronger (`_source_mismatches` compares the draft against the published `model.doc`, whatever form it has, commit.py ~265/~412). It DOES change how the next delete writes: a stream whose `/Length` is indirect again is copied, not written in place (commit.py ~327-330), so a delete after undo behaves like the first delete did on the original file (without the put-back it would write in place where the first one copied). The reason is D23's clause and that consistency. |
| B-full | B-lite plus a check that every other stream's `/Length` is a direct number equal to its raw length. | Catches a writer that emitted a wrong direct length. | A second walk over every stream (raw reads) on top of the digest pass, on CAD files where the pass already costs seconds; the digest already covers stream content. Rejected for 6a. |
| C | Restore as today, then `verify_vector_digest`; on mismatch restore the previous bytes and latch. | Few lines; matches the original B6 wiring note. | Publishes an unverified revision readers can see (D25), recovery writes the published session again (r5 inner-rollback class), no atomicity for F2. Rejected. |
| D | Inverse-patch replay: undo writes the deleted streams' old bytes onto a D15 draft of the CURRENT published handle and runs the delete's own verification; redo replays the plan. | Tiny history; `/Length` exact for free; OCR or other non-history writes on other pages survive (the OCR card's goal). | A second commit kind with its own declared-change rule; the delete's copies stay as orphans so the result is not digest-equal to t0; redo must re-plan against a moved document. Deferred: revisit with 6b's memory numbers or the OCR card. |
| E | Keep the previous published handle alive as the undo target. | Instant. | Native memory per boundary; in-place writes after the delete change the kept handle. Rejected. |

## 4. Red-light tests (to write first; none run for this design)

### 4.1 Model (pure, no Qt; new file test_vector_history_candidate.py)

1. Tampered unrelated object: replace one object's text in `before` (same length, valid xref) -> undo refused
   `VECTOR_HISTORY_MISMATCH` before publication: `model.doc is` the same handle, every xref object and the trailer
   unchanged (D15 purity compare), generation, content revision and manager revision unchanged, stacks unchanged,
   `vector_editing_blocked is None`. Same for redo/`after`. Red today: the step publishes it.
2. False-refusal fixtures (each must UNDO and REDO successfully): (a) raise the reserved xref floor after the delete
   (`_raise_reserved_xref_length`, the path pdf_model.py ~7208 takes after an append save) and also a source with
   trailing free numbers; (b) a trailer layout `_with_trailer` does not recognise plus a custom trailer key (force
   its fallback); (c) indirect `/Length` on an untouched stream. (a) also settles whether 1.3 (a) is real; the
   result goes into the decisions file either way.
3. Exactness (B-lite): after delete -> undo, the published handle compared with the fixture REOPENED FROM DISK (the
   swap closes the pre-delete handle, pdf_model.py ~4583; an isolated copy will not do, its garbage=0 write makes
   `/Length` direct) through `_source_mismatches`-style reads finds nothing (indirect `/Length` back, trailer equal);
   for redo, capture the exact per-object texts of the post-delete published handle before the undo (the helper at
   test_vector_owner_draft.py ~107) and compare after the redo. Red today (direct `/Length`).
4. Sidecar tamper: a `length_refs` entry naming an object that holds another length -> refusal, not a silent fix.
5. Fault matrix (extends test_vector_commit_fault_matrix's nth-call pattern over fitz.Document/Page and the
   manager): a fault before the swap leaves everything untouched; a fault after it leaves a successor that passes
   `verify_vector_digest` and the sidecar check, with the stack moved exactly once.
6. Raise after the swap: a fault injected (a) in a post-swap step, (b) in the manager code after the executor
   returns, (c) in `on_published` -> no exception reaches the caller, `lease.published` stays True, the stack moved
   exactly once, the refresh callback ran (for (a), (b)), the published handle is the verified candidate.
7. Stale admission: from `on_yield`, a test hook replaces the handle / records a history entry ->
   `VECTOR_HISTORY_STALE`, untouched; a second undo without the hook succeeds.
8. D24: the manager of an inactive session -> `HistoryOwnerMismatch` with zero `fitz.open` calls (recorded).
9. No unverified route: `VectorDeleteCommand.undo()` / `execute()` raise (runtime guard). Static half, decidable only
   on names (a guard over byte values is not: dedup can make `V.before` the same object as a neighbour's `after`,
   b7-drafts.md critique (a)): `VectorDeleteCommand(` is constructed only in model/vector_paths/commit.py, and
   `history_executor` is called only from `CommandManager`.
10. Bookkeeping: save -> delete -> undo -> `has_pending_changes()` False and `rewound_since_saved` True; delete ->
    save -> undo -> redo: `xref_epoch` equals the snapshot's at each step and `has_pending_changes()` is False only
    at the saved state; `edit_count` unchanged by the steps; `secure_save_required` True; selection None;
    `vector_indexes == {}`; book restored; after save -> delete -> undo the replaced handle's private `live_*.pdf`
    temp file is queued for deletion (`_retire_replaced_handle` ran); the source-run resolver was invalidated for
    the affected page; tools' `restore_page_state` ran.
11. Budget: the stored tables have no `edges` and no `edge_keys` and carry `xref_length`; `VectorDeleteCommand._snapshot_chunks()` returns the packed tables
    and the sidecar; `_unique_byte_total` grows by their length; a trim test with a small `MAX_UNDO_STACK_BYTES`
    evicts by that counted total.
12. Two consecutive deletes whose shared boundary is deduped (V1.after is V2.before): undo V2, undo V1, redo V1,
    redo V2 all verify; each command's own sidecar is used.
13. Interleaving: delete V, text edit E (page snapshot), undo E, undo V, redo V, redo E -> each published state equals
    an independently built serial expectation; E's page snapshot epoch still valid after V's candidate swap.
14. Revision: after a successful verified step `content_revision` equals the value installed by the swap (no second
    bump); after a refusal it equals the value before the step. Legacy pin: a legacy command whose undo returns False
    still bumps `revision` (unchanged contract).
15. Stall: on a fixture with many sidecar entries, `on_yield` fires during the sidecar check as well as during the
    digest pass (no unpumped stretch over 50 ms of work).
16. OCR queued during the pumped verification drains after the release; a result whose page changed is `Stale`
    (pins today's OCR-not-history behaviour; the OCR card changes it later).
17. `prepare_step` (undo and redo, incl. a redo that dedups and trims) makes zero `fitz.open` calls, zero
    `history_executor` calls and zero `cmd.undo()`/`execute()` calls (spies), leaves the live stacks untouched, and
    its prepared stacks equal what the legacy live `undo()`/`redo()` produce on a copy of the same history.

Expected churn (existing tests that reach the changed paths; adapt, do not delete): test_vector_owner_draft.py
(~250-368: `command_manager.undo()/redo()` after `record_vector_delete`, now routed through the verified path; the
trailer assertions at ~325 keep passing and gain `/Length` exactness), test_vector_write_gate.py ~347,
test_vector_delete_wiring.py ~140 (`controller.undo()`), test_vector_delete_model.py ~204 (a hand-built plain
`SnapshotCommand` with digests set by hand: stays on the legacy path under I-1; keep it as the legacy pin),
test_vector_commit_fault_matrix.py (names `_publish_vector_draft`, renamed `_publish_candidate`),
test_vector_owner_draft.py ~254/~256 (call `verify_vector_digest` on the stored tables, which become packed blobs).

### 4.2 Controller (Qt, sleep + processEvents per D20)

1. Undo while the gate is held -> busy sentence, no modal dialog (spy `show_error`), a running search is NOT
   cancelled. Red today.
2. Ctrl+Z after a real vector delete runs the verified path (spy on the executor), refreshes EXACTLY ONCE (spy on
   the success routine; also for a legacy command's undo), clears the box,
   advances the intent (a pending scan of another page is cancelled and its status message cleared). Red today.
3. A refused undo toasts the reason sentence, does not refresh, does not cancel search, keeps tooltips consistent;
   pressing again toasts again and the stack is unchanged both times.
4. A raise injected in the controller refresh (`on_published`) -> logged, no modal, stack moved once.
5. Ctrl+Z pressed while the step pumps -> after the step, exactly one undo happened (I-19). A key event sent with
   `postEvent` is not window-system input and is not deferred by `ExcludeUserInputEvents`, so this test alone does
   not prove the ordering: it pins the guard and the timestamp filter (feed an event whose timestamp precedes the
   step's end); the real-key acceptance row (4.4) is the gate. Second half: an auto-repeat event stamped AFTER the
   step's end starts the next step (held Ctrl+Z keeps undoing), and on a non-vector history every repeat undoes
   one step as today.
6. Undo of a NON-vector command while a vector selection is live also clears box + model selection (D32 (2)).
7. Reentrancy: add the undo/redo transaction as an ENTRY of vector_reentrancy_harness (today undo/redo is only a
   delivered receiver): receivers delivered at intermediate and final yields of the verification pass read the
   complete preceding revision; outcome equals the serial run (two windows).

### 4.3 View

1. After undo and after redo (single page and continuous), `_displayed_token()` is None, no highlight item is in the
   scene, Del and the menu emit nothing.

### 4.4 Acceptance evidence (rows in plans/vector-delete-ui-acceptance.md, owner acceptance contract)

- hvac-dwg and the 334k-xref sample: delete -> undo -> redo -> save -> reopen, twice; digest equivalence and the
  sidecar check at every step; time per step and the longest unpumped stretch (1 s stall limit); peak private bytes
  against HEAD's undo; Windows numbers (WSL numbers are not enough, plan state block).
- Real app: hold Ctrl+Z (key auto-repeat) through a long verification on the 334k-xref sample -> one step per
  completed verification while held, no queued burst after release (I-19); on an ordinary history, holding Ctrl+Z
  undoes continuously as today.
- /verify in the real app: delete, Ctrl+Z, Ctrl+Y on a CAD page with a live selection on another page; the
  injected-corruption build (test hook) shows the refusal sentence and the document unchanged.
- 6b row (added here, measured in 6b): how many vector deletes fit in the 512 MiB budget on the 334k-xref sample.
- Carbon slice review (D21) covers 6a with steps 3-5 at the end.

## 5. Risks

- False refusals beyond 1.3 (a MuPDF writer change in a later pin, a stored file whose reopen repairs). Mitigated by
  the fixtures in 4.1-2 and by refusing (never publishing) when in doubt; residual: a delete whose undo is always
  refused (U-6a-1). Mitigation idea, not in 6a: a reopen check of `before` at record time (one more digest pass per
  delete; measure first).
- Latency: one digest pass per step (0.56 s hvac-dwg, 11-16 s on the 334k-xref file, Astra). Always pumped (I-9);
  progress text belongs to the stall contract (6b acceptance).
- Memory: two handles during a step; tables now counted, so fewer undo steps fit on CAD files (6b row).
- Divergence: vector and non-vector undo take different routes until the owner decides on widening (S, existing).
- The `MaintenanceBook` compute/assign split touches a chokepoint shared by every snapshot restore; the legacy path
  must keep calling the same pair (test_multi_tab_plan's restore tests are the regression net).
- I-19 changes key handling for all undo/redo (not only vector): a second press made DURING a slow step is dropped
  (the user presses again after seeing the step); a held key keeps undoing. Instant steps are unaffected. Pinned by
  4.2-5 and the acceptance row.

## 6. Ordering against 6b / 6c / 7

1. 6a first: it defines the candidate seam (`candidate_from`) and the shared publish chokepoint that 6b's ladder
   extends to Delete, Undo and Redo alike; 6b's CAD qualification (two save/reopen cycles, peak memory, heartbeat,
   deletes per 512 MiB) must measure undo/redo, which only exists verified after 6a.
2. 6b: RAM -> private temp-file checkpoint rung behind `candidate_from` (unencrypted only, D19), the oversized newest
   command on disk (owner 11-28), stall/progress numbers.
3. 6c is independent (scan child ExtGState snapshot); it may run before or after 6b, never interleaved with 6a's
   commit.
4. 7 (flag on) after all three and the slice gate.

Doc fixes that ride in the 6a commit: the comment at model/edit_commands.py ~1266-1268, the paragraph at
plans/cad-vector-object-editing-handoff.md:349, the `_report_history_step_failure` docstring
(pdf_controller.py ~5277-5279), TODOS residual (a)/(c) closed, D34 in the decisions file.

## 7. Decisions

### 7.1 Owner items (U/R/S)

- U-6a-1: DECIDED, owner 12-08, OA-20261208-01 = A (refuse + toast, keep the step). The sentence texts below were
  not part of the question; they are Claude's drafts (reversible, owner 12-08 authorised reversible calls) and ride
  in the acceptance contract (plans/vector-delete-ui-acceptance.md) where the owner sees them before the flag.
  What the user sees when Undo/Redo of a vector delete cannot be done:
  - Realistic causes: the saved undo data reopens differently after a PyMuPDF/MuPDF version change, or MuPDF repairs
    the stored file when reopening it. Never transient: the stored data does not change, so a mismatch repeats on
    every try.
  - A (default): the step is refused, the document stays exactly as shown, and the step stays at the top of the
    history. Older steps cannot be undone past it (a permanent wall in this session's history), but nothing is
    discarded; saving works as usual.
  - B: the same refusal, then the history from that step down is dropped: those undo steps are gone for good, the
    redo stack is dropped too, and if the saved state lay in the dropped part the document reads as modified until
    the next save (edit_commands.py ~1683-1685, ~1694-1696).
  - Recommendation A.
  - Sentences (part of this item): mismatch 「無法復原這一步：保存的復原資料檢查不一致，文件沒有變更。」 (redo:
    「無法重做這一步：保存的重做資料檢查不一致，文件沒有變更。」); unreadable 「無法復原這一步：保存的復原資料無法開啟，文件沒有變更。」;
    stale 「文件剛有變動，這一步沒有執行，請再按一次。」; memory 「記憶體不足，這一步沒有執行，文件沒有變更。」 (6b
    replaces the memory case with the disk rung).
- Existing, cited, not re-asked: whether the verified candidate path extends beyond vector edits (S, class design
  "Not decided"); OCR written after a delete is lost when the delete is undone (U, owner 11-26
  「OCR 不隨 Undo 消失，另開卡」, plans/ocr-layer-survives-undo-design-astra.md; 6a keeps today's behaviour and the hook
  position that card needs); latency and progress for long steps (U, 6b acceptance contract, 1 s stall limit); undo
  retention 512 MiB / 100 and the oversized newest command (owner 11-28).
- No new R item: candidates live in RAM, encrypted sources are refused before any draft exists (D32 (7)), and no
  history step writes to disk in 6a.

### 7.2 Internal decisions (I), each with its reason

- I-1 Routing by `isinstance(cmd, VectorDeleteCommand)`: the sidecar that makes an exact restore possible is the
  criterion; a hand-built command with digests only stays legacy; the subclass keeps dedup and the budget.
- I-2 Hook inside `CommandManager.undo/redo` via `history_executor`, and the vector command's own `undo()/execute()`
  raise: no caller can reach an unverified restore. Same position as the OCR card's design.
- I-3 Prepared history step (`prepare_step`, private stacks, `rewound_since_saved` in the prepared value) installed in
  the swap: the D25 shape of `prepare_record`, but a hand-written stack move that never calls the command (a
  scratch manager would call `cmd.undo()`/`execute()`, which raise under I-2, or re-enter the executor). Redo's dedup re-pointing `_before_bytes` before admission is accepted as
  benign, same precedent as `prepare_record`.
- I-4 B-lite: D23's "(undo/redo fidelity is 6a)" is binding, so `/Length` form and trailer are put back; the check is
  restricted to the sidecar entries (no second full stream walk, B-full rejected for cost). Stated plainly: no
  on-disk effect (secure full rewrite) and no effect on the next delete's outcome check; it does make the next
  delete copy (not write in place) a stream whose `/Length` is indirect, as the first delete did.
- I-5 Fix the candidate (padding, trailer, `/Length`) BEFORE the digest pass rather than loosening `equivalent()`:
  the stored tables stay the strict reference, and the fix-up uses the same helper delete uses.
- I-6 `graph=False` for the verification pass: `equivalent()` does not read edges.
- I-7 A verification refusal sets NO latch: nothing was published; the latch was for "a wrong document is published",
  which this design makes unreachable.
- I-8 A refusal of the verified path moves no revision: nothing changed, so revision-keyed caches stay valid. Legacy
  commands keep their "always bump" rule (they may have written).
- I-9 Always pass `on_yield` for history steps, also through the sidecar check: delete pumps only after a slow pass,
  and "a session's first delete does not pump at all" is an open stall finding; the first undo of a CAD file must
  not stall.
- I-10 Every successful undo/redo (any command) invalidates the vector selection and advances the intent: D32 (2)
  says a publication clears the selection; the intent advance is what the session scene render already does.
- I-11 Index cache emptied, no index carried on the command: memory, and the scan re-derives it.
- I-12 `secure_save_required` stays True after undo of a delete: precedent, every destructive op sets the latch and
  no undo resets it (pdf_model.py ~2626, ~2756, ~2825, ~5641; pdf_object_ops.py ~2874-2876); after an undo it only
  costs a full rewrite.
- I-13 `edit_count` untouched by history steps: unchanged semantics; dirtiness is the saved-marker identity.
- I-14 Every after-swap step, the manager tail and `on_published` are guarded and logged, never raised; the swap
  bypasses the `doc` setter: a raise after publication must neither unset `lease.published` nor reach the modal
  dialog, and the setter's retire calls run before its assignment.
- I-15 Digest tables stored without `edges`, always packed into one blob (~20 B per xref) and returned from
  `_snapshot_chunks`, because eviction counts only chunks (`_byte_size` has no production caller); an uncounted
  per-xref table on a 334k-xref file would grow history memory outside the owner's 512 MiB policy.
- I-16 Inverse-patch undo (alternative D) deferred, not rejected: revisit with 6b's memory numbers or the OCR card.
- I-17 Whole-document snapshots of NON-vector commands keep direct `/Length` (residual, as on HEAD): semantically the
  same PDF, the save rewrites lengths anyway; widening is the owner's S item above.
- I-18 Refusal reasons are new `ObjectOpRefusal` members (`VECTOR_HISTORY_MISMATCH`, `VECTOR_HISTORY_STALE`,
  `VECTOR_HISTORY_UNREADABLE`, `VECTOR_HISTORY_MEMORY`) with `REASON_SENTENCES` entries, so the controller's toast
  path is the one delete uses; the sentence texts are U-6a-1's.
- I-19 Undo/redo requests that were queued while a history step pumped (deferred by `ExcludeUserInputEvents`) are
  dropped, not replayed: the controller ignores undo/redo while its step runs and until a zero-delay timer after the
  step ends, plus a timestamp filter (key events stamped before the step's end are dropped), because the claim "the
  deferred input is delivered before the timer" is unverified on Qt 6/Windows (posted events may go first).
  Auto-repeat stays on (owner 12-08 wants held Ctrl+Z to keep undoing): repeats arriving after a step ends start the
  next step, so a held key undoes one step per completed verification and stops when released. Replaying a burst of held-key repeats would chain many
  multi-second verifications the user never saw the result of; the user presses again after seeing one step.
- I-20 `_cancel_search()` runs only on a successful step: a busy or refused step changed nothing, so a running search
  is not cancelled.
