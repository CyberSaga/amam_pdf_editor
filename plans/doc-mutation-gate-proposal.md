# Document change epochs and effect guards (proposal, rev 3)

Status: PROPOSAL, reviewed once by Carbon (gemini-4-carbon-high, plan mode, 2026-12-17); rev 2 folds in the
findings Claude verified against the code; rev 3 (2026-12-19) folds in the 6c rulings (D42) and re-anchors
every line reference on `lane/b7-drafts` 089f5b5b (6c and its slice review D43 done, flag off). Not
scheduled. Branch `plan/doc-mutation-gate`. Uncommitted.

**Lane status 2026-12-19 (owner said 「開工守門」): steps 0-5 built, see section 9.** `serialize_epoch` was
NOT built: the purity matrix needed no counter, only a measured list of the readers that serialize.

Timing: its own lane. Its preconditions (6c complete, rulings (b) and (c)) are met as of 089f5b5b. The
line references below are re-checked; the full inventories (G1's mutator and scope lists) are re-run as
step 0 of the lane, because the guard's first red run is the real list.

Origin: the owner asked whether a design can stop the ExtGState table being changed behind our back, using
the process from Lauren Tan's talk "All Code Is Slop (Except Mine)" (Hexis summary): (1) can a design make
it impossible, (2) can a lint or test catch it, (3) how many copies of the same workaround already exist.

## 0. What changed in rev 3 (6c rulings, D42)

- (b) was decided: NO bound by object count on the identity check (real maximum 408 states, 3.5 ms). So the
  click fast path has nothing to save and is DROPPED. `identity_holds` stays at click, plan and commit.
- (c) was decided and built: with the flag on, `open_pdf` captures every page's ExtGState table at open,
  before any live serialization, within a 2 s budget and stopping before the 8,192-entry attestation map
  fills (design 9.8). D41 (6) is therefore closed for every page the open reached; pages past the budget
  or the cap stay bytes-only after a serialization (never a wrong pick).
- With the fast path gone, `serialize_epoch` has no consumer in this lane. It stays in the proposal only as
  the signal the purity matrix uses to allow layout changes (4.2 (1)); if the matrix can tell serializing
  readers apart without it, drop it (decide in step 2).

## 0b. What changed in rev 2 (review outcome)

- The headline benefit of rev 1, skipping the click-time identity check, is demoted. On the real corpus the
  check costs at most 3.5 ms (issue840 p1, 408 states; D40 (3)); the 52.6 ms is the synthetic 4,096-state
  cap. If the owner takes ruling (b) (bound the check by object count), the skip saves at most 3.5 ms
  while making click correctness depend on test coverage. Decide the skip only if (b) is rejected.
- The lane's real value is the GUARDS: they close holes that let D40 (live serialization moving object
  locations) go unnoticed until 6c's review found it.
- Rev 1's plan to fold serialization into `published_revision` and the cached-copy key is withdrawn: it
  breaks `capture_published_snapshot` (`capture_published_snapshot`, pdf_model.py 5904, re-reads the stamp after serializing) and
  makes `IsolatedCopyCache.borrow` invalidate its own key.
- Rev 1's G1 was wrong in part (an effect-keyed AST guard already exists); G3 and G4 are corrected below.

## 1. The recurring error and its copies

Derived data built from the live `fitz.Document` must be dropped or re-checked when the document changes.
At 089f5b5b at least seven mechanisms answer "is this still current?":

| # | Mechanism | Where | Verdict (rev 2) |
|---|---|---|---|
| 1 | `published_revision()` (session, `handle_generation`, `content_revision`) | pdf_model.py 5896 | keep unchanged: publication stamp, not a change detector |
| 2 | `cached_isolated_copy` key | pdf_model.py 1434 | DONE 2026-12-19: (id(doc), generation, `write_epoch`) |
| 3 | vector index + `identity_holds` at click, plan, commit | `vector_index_current` (pdf_model.py 5102), `identity_holds` (extgstate.py) | keep unchanged (D42 (b): no fast path) |
| 4 | `vector_serialized_generation` | `_vector_handle_serialized` (pdf_model.py 5272) | keep: provenance (can a file proof run), not staleness |
| 5 | tables/text probe key (page, sha256 of page bytes) | table_objects.py 325 | keep: content-addressed, survives handles and saves |
| 6 | text index `mark_page_stale` by hand | text_block.py 417 | keep: per page and page-shift aware |
| 7 | `make_active_audit_cache_key` keyed on `edit_count` | pdf_optimizer.py 462-476 | REPRODUCED and FIXED 2026-12-19 by keying on `content_revision` (test_audit_cache_follows_undo.py); still missed command-less gated writes (G4); DONE 2026-12-19: now `write_epoch` |

Only #2 and #7 are pure workarounds for a missing signal. #7 was a real staleness bug: two textbox adds,
one undo, same key, stale audit (content stream 68 B served, 34 B real). Reproduced and fixed as step 0.

## 2. What already exists

- `model/write_gate.py`: lease, `@gated` entries, `admissions` moving on entry and exit of `_admit`.
- `test_vector_write_gate.py`:
  - `test_every_pdfmodel_method_that_bumps_edit_count_is_gated_or_explained` (convention-keyed);
  - `writer_candidates` + `test_every_public_method_that_reaches_a_mutator_or_delegates_is_gated_or_explained`
    (lines 620-701): EFFECT-keyed, 28 fitz mutators in `_MUTATORS`, over `PDFModel`, `AnnotationTool`,
    `WatermarkTool`;
  - `test_every_public_free_object_op_is_gated_or_explained` (pdf_object_ops).
- `test_live_handle_isolation.py`: reader purity matrix (`_live_state`: trailer, object text, `is_dirty`)
  plus static guards on grafts and serializer options.
- Chokepoints: `_roundtrip_live_doc`, `model/doc_bytes.py` serializers.

## 3. The gaps (rev 2, verified)

- **G1 The effect guard's reach.** It scans only `PDFModel`, the two tools and `pdf_object_ops`, and its
  `_MUTATORS` list misses `clean_contents`, `del_xml_metadata`, `Annot.update`, `embfile_add`/`embfile_del`,
  `get_new_xref`, `draw_*`, `xref_set_key_exact` and raw `mupdf.pdf_dict_*` writes. Out of scope today:
  `controller/`, `model/edit_commands.py`, `_ProtectedPageGuard.roll_back` (tools/manager.py 165-179),
  `WatermarkTool.prepare_doc_for_save` (watermark_tool.py 206-214). Delegations passing `self.doc` are not
  followed (test line 650).
- **G2 The purity matrix is blind to location changes and never sees object streams.** `_live_state`
  compares object text; xref entry type/gen/offset/stream buffer are not compared. The fixtures are written
  with `tobytes(garbage=0)` and no object streams, so D40's case is not exercised.
- **G3 Read-side serialization moves no counter.** Committed Save, OCR and text commit DO move `admissions`
  and `content_revision`. The ones that move neither: `cached_isolated_copy`, worker/print/transfer
  snapshots (pdf_model.py 5896 onward), the text-commit preview (`TieredCommitEngine.prepare`), optimizer,
  audit, export and merge copies, and `write_pruned_live_copy` (pdf_model.py 6000; the save at 6015), which calls
  `doc.save` on the LIVE handle directly, outside `doc_bytes`, for `garbage < 2` (verified).
- **G4 Counters with partial coverage.** `content_revision` misses command-less gated writes (annotations).
  `admissions` misses `CommandManager` execute/record/undo/redo, which call `gate.check`, not `_admit`
  (edit_commands.py 1527; verified), and leases taken with `DocumentWriteGate.begin`. Undo of a text edit
  rewrites page objects in place through `restore_page_graph` (model/page_snapshot.py 248) and moves neither.

## 4. Proposal

### 4.1 Two epochs, not one

- `write_epoch`: moves on `_admit` entry AND exit, on lease begin and release, on `CommandManager`
  execute/record/undo/redo, on the `edit_count` setter, and on handle swaps. Means "content may have
  changed".
- `serialize_epoch`: moves whenever the live handle is serialized: a live-handle registry in `doc_bytes`
  (registered and unregistered at the handle lifecycle sites: the `doc` setter, `_publish_candidate`,
  `open_pdf`, `import_session_transfer`, `close_session`; keyed by `id(doc)` with explicit unregister,
  since weakref support on the SWIG `Document` is not verified), plus `write_pruned_live_copy` and
  `_save_doc`. Means "object locations may have changed, content did not".

Kept separate because consumers need different answers: the cached render copy cares only about content
(`write_epoch`); the ExtGState capture cares about both.

### 4.2 Guards (the main deliverable)

1. **Extend the purity matrix (G2).** `_live_state` adds per-object xref entry metadata
   (type, gen, offset, has-stream-buffer), `xref_object` exact text and `xref_stream_raw`; add an
   object-stream fixture. Rule: object text, streams, trailer and `is_dirty` stay STRICTLY equal for every
   reader (D15 unchanged); only xref layout may change, and only when `serialize_epoch` moved.
2. **Runtime effect guard in the suite (option C).** A conftest fixture patches the mutators of
   `fitz.Document`, `Page`, `Annot`, `Widget`, plus `xref_set_key_exact`, `pdf_dict_*` wrappers and
   `insert_pdf`'s source argument; when the receiver is a registered live handle (or a page or annotation
   of one), it asserts `write_epoch` is inside an admission or a command step. Shrink-only allowlist;
   the error text says "route this write through a gated entry or a command".
3. **Widen the static guard (G1):** add the missing mutators to `_MUTATORS`, extend the scanned scopes to
   `controller/`, `edit_commands.py` and the tools' save hooks, follow `self.doc` delegations.

Option A (a `LiveDocument` wrapper type) is dropped: wrapping `Page`, `Annot`, `Widget` and the SWIG
`.this` callers is high churn for less coverage than option C.

### 4.3 Consumers

- #2 cached copy key → (handle_generation, `write_epoch`).
- #7 audit cache key → `write_epoch`.
- #1, #3, #4, #5, #6 unchanged. (Rev 2's click fast path is dropped per D42 (b). Kept for the record: had
  it been built, its tuple needed `attestations.refusals`, because a capture of ANOTHER page adds a
  refusal at a fixed epoch, which `identity_holds` catches; Carbon's counterexample 1.)

## 5. What it does not solve

- (d) MuPDF printing `/LC 1.0` as `/LC 1` (D41 (7)).
- MuPDF's C-level lazy xref repair on a read (`_read_every_object_at_open` skips tables above
  `MAX_READ_ALL_SLOTS`; pdf_model.py 1875-1888) can change entry offsets with no Python mutator. With no
  fast path this only matters to the purity matrix: a fixture past that cap may show layout changes with
  no epoch moved (not measured).
- Paths no test drives (option C is runtime).
- D41 (6) for pages the open-time capture did not reach (2 s budget, 8,192 attestation cap; D42 (c)).
  Those pages fall back to bytes-only, which is safe.

## 6. Order (all five built 2026-12-19, section 9)

1. Add `write_epoch` and `serialize_epoch` (no consumer yet).
2. Extend the purity matrix with the object-stream fixture (strict rule above). Red first: readers that
   serialize show layout changes with `serialize_epoch` moved, which the rule allows; anything else is a
   real finding.
3. Add the runtime effect guard and widen the static guard, current offenders in a shrink-only
   allowlist; route them until it is empty (`write_pruned_live_copy`, `CommandManager` steps, the
   tools' save hooks first).
4. Switch #2 and #7.

## 7. Open questions for the owner (later, not now)

- Start this lane now (preconditions met as of 089f5b5b)?
- #7 audit-cache staleness: reproduced and fixed ahead of the lane (uncommitted on this branch).

## 7b. Review sizing (harness rule, 2026-12-19)

Before any external review of this lane, estimate the diff. Carbon gets a step only if it can read the
whole step at once (6c's D43 review was cut into 7 parts of 25 KB and lost context). Otherwise use a
reviewer that can read it whole; a split must carry the code each part calls, not the diff alone. Every
finding is judged here against the code, with its evidence strength (reproduced / test / code read only /
judgement). Steps 1, 2 and 4 are small; step 3 (the runtime guard plus routing the offenders) is the one
to size first.

## 9. Implementation log (2026-12-19, uncommitted on `plan/doc-mutation-gate`)

Evidence strength in brackets: [reproduced] ran and saw it, [test] a test pins it, [code] read only.

1. `write_epoch` (model/write_gate.py `DocumentWriteGate.touch`): moves on `_admit` entry and exit, lease begin
   and release, every `CommandManager.revision` write (a property now, so execute / record / undo / redo and
   the history install all count), the `edit_count` setter, the `doc` setter and the `_publish_candidate` swap.
   [test] test_write_epoch.py (11 cases, reads leave it alone, never repeats).
2. Purity matrix (test_live_handle_isolation.py): third fixture `objstm` (objects inside /ObjStm), `_live_state`
   now also compares every stream's raw bytes, `_live_layout` compares xref entry type / gen / offset / stream
   offset / stream buffer (read through `mupdf.ll_pdf_get_xref_entry_no_change`).
   [reproduced] across all 14 readers x 3 fixtures: content never changes. On `objstm`, 11 serializing readers
   DO move the xref layout (`LAYOUT_MOVERS`), `write_epoch` does not move; the 3 others and every reader on the
   two classic fixtures leave it alone. That is the D40 case, now pinned both ways (a mover that stops moving,
   or a non-mover that starts, fails). `serialize_epoch` is not needed for this: DROPPED.
3. Runtime effect guard (scripts/pytest_write_guard.py, autouse through test_scripts/conftest.py): wraps the
   `fitz` Document / Page / Annot / Widget mutators and the history steps; a finding is a production call
   (model/, controller/, utils/, view/, src/) on a live handle while the gate is idle. `save` / `saveIncr` are
   deliberately NOT mutators (a serialization is a read; wrapping `Document.save` also broke
   `doc_bytes.install_page_mode_preserving_prelude`). Record mode: `PDF_EDITOR_WRITE_GUARD_REPORT=<path>`.
   [reproduced] one whole-suite record run + one rerun of the 23 flagged files gave 18 sites, now in the
   shrink-only `_KNOWN_UNGATED_SITES` with the entry each was reached through. 16 of them are reached only
   through private helpers or ungated entries that tests drive directly (`_push_down_overlapping_text`,
   `_restore_annots`, `EditTextCommand.execute` without a manager, `ToolManager.prepare_doc_for_save`) [record];
   an allowlisted site hides a real caller from the guard, so routing those tests through gated entries is how
   the list shrinks.
   Static guard (G1): `_MUTATORS` now includes every runtime-guard mutator except names an AST scan cannot tell
   from dict methods; it surfaced two WatermarkTool hooks, now explained in `NOT_A_WRITE_ENTRY`. NOT done:
   scanning `controller/`, `edit_commands.py` and the tools' save hooks by class (the runtime guard covers them
   when a test drives them).
4. Consumers: #2 and #7 keyed on `write_epoch`. [test] test_a_write_under_a_bare_lease_reaches_the_next_overlay_render
   (a write the old key missed), test_audit_cache_follows_undo.py.

### 9.1 A real finding the guard made: a read that writes (owner decision)

`model/page_content_text.py content_textpage` (reached by `ensure_page_index_built`, `get_text_selection_lines`,
`get_char_context_at_point` and the view's prewarm) calls `page.set_rotation(0)` and back on the LIVE page
whenever the page is rotated. [reproduced] on a page rotated 90: the page object's text is identical afterwards,
but `doc.is_dirty` flips False -> True. The purity matrix does not see it because no fixture page is rotated.
Pinned by `test_a_read_that_writes_the_live_handle_is_a_finding_and_flips_is_dirty`. A fix means running
`fz_run_page_contents` without unrotating the page, which is text-fidelity code (index geometry must not
drift), so it is NOT done here. `interpret_page` has the same pattern (production callers not measured).

### 9.2 plan-code-reviewer on 8d5750f4 (2026-12-19), judged against the code

Verdict ship-with-fixes. Production half (write_epoch, touch at every write path, both cache keys) confirmed:
undo/redo audit tests and the 3 bare-lease render tests red on 089f5b5b, green on 8d5750f4 [reproduced by the reviewer].

| # | Finding | Evidence | State |
|---|---|---|---|
| F1 | guard installed from a function-scoped fixture, so a module/session-scoped PDFModel in a file's first test is never tracked (e.g. test_ocr_e2e.py `eng_model`) | reproduced (reviewer probe); install order confirmed by code read | FIXED, uncommitted: `pytest_configure` calls `install()`. Not re-recorded: sites the 18-entry record run missed may now surface on a full run. `_findings.clear()` at fixture setup still drops findings made during module-fixture setup. |
| F2 | `_installed = True` set before imports/wrapping, so a failed install leaves the guard silently off | code read | FIXED, uncommitted: flag set after the last wrap; failure now aborts at configure |
| F3 | `xref_set_key_exact` (`pdf_dict_puts`), `exact_set_key` instance patch and `insert_pdf` source argument are invisible to the runtime guard | reproduced (fake production frame) | OPEN, plan 4.2(2) scope not built; in TODOS |
| F4 | allowlist keyed by site only, count-only ceiling: an entry can be swapped, a new ungated path to an allowlisted site passes | code read + grep | OPEN; key on (site, entry) is the fix; in TODOS |
| F5 | docs not updated: PITFALLS.md 2077-2078 old cache key, ARCHITECTURE.md 437 lacks the plugin, stale comments (write_gate.py 61-62, plugin "Empty until...", plan header "uncommitted") | code read | OPEN |
| - | 4.2(3) `self.doc` delegation scan not built; "11 cases" in 9.1 is 9 collected; nits (thread-local steps not per gate, tautology in `test_reads_leave_it_alone`, execute case green without the setter) | code read / reproduced | OPEN, minor |

Dropped by the reviewer after checking: `edit_count` setter on `__new__` models, `Shape.commit`/`TextWriter`, lazy
`CommandManager.write_gate` binding. After the F1/F2 fix: 227 passed (guard, epoch, audit, vector write gate, isolation), ruff clean.
Reviewer did not run the whole suite or a Windows `--full` record run.

## 8. Review log

- Carbon review 1 (2026-12-17), raw output kept outside the repo. Verified by Claude against the code:
  the existing effect-keyed guard (`_MUTATORS`, test lines 620-701); `CommandManager._check_gate` calls
  `gate.check` (edit_commands.py 1525); `write_pruned_live_copy` saves the live handle directly
  (pdf_model.py 6000-6015 at 089f5b5b); `make_active_audit_cache_key` ends in `model.edit_count`, which undo and redo
  never change (`content_revision` docstring). Taken on the reviewer's evidence, not re-run: the
  counterexamples on `restore_page_graph` and lazy repair; the audit staleness itself is not reproduced.
