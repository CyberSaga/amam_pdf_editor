# B7 drafts 1b, review r1 (fix round, 2026-12-02)

Reviewed: e9835016 (commit 1b: readers through isolated copies, render copy cache). Governing decision: D15
(plans/b7-drafts-decisions.md). Fixes landed in one commit on lane/b7-drafts, flag off.

## Findings and fixes

| ID | Finding | Fix | Red evidence | Green |
|----|---------|-----|--------------|-------|
| S1 | The `content_revision` leg of the `cached_isolated_copy` key had no test; CommandManager execute / record / undo / redo move only it, not `write_gate.admissions`. `test_a_recorded_edit_between_renders_reaches_the_next_render` tested the admissions leg (its `add_rect`) under a misleading name. | `test_command_step_reaches_the_next_overlay_render[execute/undo/redo]` (each step on its own: the steps before it run with the cache dropped) and `test_command_record_reaches_the_next_overlay_render`, x plain / repaired AES. The command draws on page 1 directly, outside the gate, and asserts `admissions` did not move. Old test renamed `test_a_tool_write_after_another_pages_render_reaches_that_page`, its `edit_count` bump removed, asserts `content_revision` unchanged. Adapted from a scratchpad probe. | Against `pdf_model.py` with `content_revision` removed from the key (temporary mutant, reverted): 8 failed, each at its own step's "the render read a stale cached copy" assertion; the 4 admissions-leg tests passed. | 12 passed with the real key. |
| S2 | Reader inventory parity was prose (a comment listing the non-driven readers), so a new reader in `NOT_A_WRITE_ENTRY` or a new `PDFModel.capture_*` could go untested. | READERS keyed by the real `PDFModel` names; `EXEMPT_READERS` dict name -> reason (10 entries); `test_reader_matrix_covers_the_reader_inventory` asserts `set(READERS) \| set(EXEMPT_READERS) == set(NOT_A_WRITE_ENTRY) \| {PDFModel.capture_*}`, no overlap, stale entries fail both ways. The two optimizer helpers below the entry points (`current_document_size_bytes`, `build_working_doc_for_optimized_copy`) stay driven in `HELPER_READERS` (must be real `pdf_optimizer` functions). | With the old keys: 1 failed, 9 inventory names unmatched (`build_pdf_audit_report`, 4 `capture_*`, `compose_merged_document`, `get_object_info_at_point`, `refresh_structural_indexes`, `write_pruned_live_copy`). | Passed; the matrix still runs 13 readers x 2 fixtures. |
| S3 | `_decrypted_snapshot_bytes` serialized the plain live handle with `encryption=NONE` (and, because `SECURE_SAVE_GARBAGE_LEVEL` is 1, the secure print with `garbage=1` too, never reaching the clone branch); `_open_numbering_clone` / `_open_authenticated` was a second copy helper authenticating with `self.password`. | Every branch decrypts a fresh `doc_bytes.isolated_copy(doc, password_for_handle(doc))`; `write_pruned_live_copy` (garbage >= 2) and `_open_emptied_encrypted_container` use `isolated_copy` / `open_isolated_copy`; `_open_numbering_clone` removed; `_open_authenticated` takes the password (`password_for_handle`) and only reopens the pruned merge container. `model/pdf_model.py` added to `SERIALIZER_ROOTS` and `DECRYPT_ROOTS`; 9 new reviewed `EXEMPT_SERIALIZERS` entries (2 image writes, 3 private documents, the forwarding `serialize_document_bytes`, `_save_doc`, `_roundtrip_live_doc`, `_capture_doc_snapshot`). Runtime test `test_decrypted_snapshot_serializes_the_live_handle_only_as_a_copy` records every `serialize_doc` / `serialize_in_memory` call on the live handle. | Runtime test: 3 failed (plain worker, plain print, plain secure print: `encryption=1`, the last with `garbage=1`), 3 passed (AES already cloned). Widened static scan before the fix: `DEC _decrypted_snapshot_bytes doc` not isolated (plus `clone` not isolated). | Passed; static guards clean with the exemptions. |
| S4 | ARCHITECTURE 1b paragraph and the 1b PITFALLS entry said `admissions` moves on every gated write; `DocumentWriteGate.begin()` does not bump it. The TODOS cost line presented 546 -> 195 ms as the watermarked-page cost, but the main view renders through the render process. | Wording now says what `write_gate._admit` does (admitted + returned `@gated` / `@gated_free` calls, nested included; not `begin()`, not a direct handle write, which the command manager covers via `content_revision`); same in the `cached_isolated_copy` docstring. TODOS and the plan state block name the synchronous `render_page_pixmap` route for 546 -> 195 and the render-process route separately. Gate behaviour unchanged. | n/a (docs) | n/a |

## Measured

- S3 output: old plain-branch bytes vs the isolated-copy bytes on the 46 MB / 402-page fixture: same length, same
  objects, streams, trailer and numbering; 37 bytes differ, all free-entry generation numbers (00001 f -> 00002 f, one
  more serialization round). Not byte-identical, semantically the same.
- S3 cost: 59 ms -> ~128 ms per `capture_worker_snapshot_bytes` on that fixture (two runs, 5 captures each), paid once
  per render revision (the controller caches the bytes per revision). User-visible latency on the main view route:
  reported to the owner (plan state block, U).
- Not taken: serving `_decrypted_snapshot_bytes` from `cached_isolated_copy`. The cached copy is grafted from, and a
  full `insert_pdf` strips the source's widget `/P` and dirties it (P3), so its bytes are no longer the live
  document's; a NONE serialization of an authenticated encrypted copy would also break that copy's crypt state for the
  next borrower. A fresh copy per capture is the correct form.

## Residuals (TODOS)

- `_capture_doc_snapshot` and `_roundtrip_live_doc` still rewrite the live `/ID` (write paths, reviewed exemptions);
  a refused write after a "before" capture leaves the `/ID` changed. Step 3 design item.
- The decrypt guard counts only an explicit `PDF_ENCRYPT_NONE`; `tobytes` / `save` default to NONE. No live-handle
  offender today (10 implicit sites, all images / pikepdf / private copies / unencrypted open-time repair).
- On a failed authentication the copy now raises `doc_bytes`' English message instead of
  "worker/print 快照重新驗證密碼失敗"; no test asserts it and no controller path was found that shows it verbatim.

## Recurrence
- This round: a check whose input is a hand-written list (READERS prose, guard roots that skipped `model/pdf_model.py`, a cache-key leg nobody exercised) left live-handle reads and key legs outside the check; S3 is the same class as 1a r1's "readers still rewrite the live `/ID`" finding.
- Previous round: 1a review r1 (D15): reader `/ID` rewrites outside the graft guard, serializer guard roots too narrow (widened to save + serialize_document_bytes).
- Same mechanism: yes (second round on D15: the reader set and the guard roots are enumerated by hand, so a reader the list does not name is not checked).
- Class fix: check the outcome against a derived inventory, not a longer list: the S2 parity test (READERS + EXEMPT_READERS must equal `NOT_A_WRITE_ENTRY` + every `PDFModel.capture_*`, stale entries fail) plus the runtime recording test (every serialization of the live handle during a capture is KEEP, `no_new_id`, `garbage=0`). Open form-check gap: an implicit `encryption=NONE` (missing keyword) is not counted as decrypting; one-line fix in TODOS. Both class checks ran green in this round.
