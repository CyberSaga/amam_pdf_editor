# TODOS

## 2026-12-27 Windows CI green (PR #45)
- [x] DONE (run 52105869262 on 21a9a811, coverage job green). The Windows leg was red since at least 12-10 and never ran the last ~40 pure files: the pure job hit its 40 min ceiling (slow, not hung). Now seven machines (`run_suite.py --pure-shard K/N`, `--cov-data-only`) plus a `coverage` job; ruff installed for the hook tests; speed tests time the code without the coverage tracer and get 3x on CI (`test_scripts/speed_limits.py`). Run 52099751704: all seven parts passed (22161 tests, 0 failed), combined coverage 91 %; the coverage job itself failed on a probe name without a file (`ignore_errors` since). Close when the coverage job is green too. The floor of 75 could then go up, in a separate PR.
- [ ] `pip-audit` ignores CVE-2026-137940 (Pillow 13.0.0, ImageMath, not used here; OA-20261227-02 A). When a fixed Pillow is out: upgrade the floor and the pin, drop `--ignore-vuln` and its test.

## 2026-12-27 Vector deletion
- [x] Show nonmodal deletion stages and results. Offer O to select straight strokes with identical endpoints before Delete. Keep nearby parallel lines separate.
- [x] Endpoints within 0.001 pt count as coincident. Shift+O also takes the parallel lines within 0.5 pt, and each further press goes 0.5 pt on (OA-20261227-01 A): the wall lines of `before.pdf` are 19 strokes over 1.1 pt.

## 2026-12-27 Encrypted files a whole write damages (OA-20261225-01 A)
- [x] Save As, print, optimized copy, tab detach and every save that needs a whole write refuse with the reason (`doc_bytes.encrypted_rewrite_loss`). On the 4 metadata files an append onto the own file is right, but only `xfa_bug1739502` gets one: the signature state of the other three is unreadable, and those are always written whole, so no edit on them can be saved. An edit that needs a whole write warns once, and replacing OCR text, which has no undo, is refused. `bug1782186` (page content) is view only: MuPDF appends with the wrong method too, so a saved edit blanked the page. 5 of 76 encrypted corpus files.
- [ ] SCHEDULED: fix the write itself, then drop the refusal. MuPDF 1.27.1 encrypts streams with the string method (`/StrF`) where a reader uses `/StmF` (`bug1782186`), and encrypts streams that carry a `/Crypt` filter, which a reader takes as they are (4 files, metadata only). `test_the_detector_agrees_with_what_the_writer_does` fails when a new MuPDF writes them right. Options to compare: a corrected write through our own writer, or an upstream fix. The append of a `/StmF` ≠ `/StrF` file needs the same fix (`test_the_append_of_a_content_file_is_what_the_refusal_is_for`).
- [ ] Same writer, nothing lost: a stream with no bytes gets `/Length 32` and an empty body in an AES file (`ichiji`, `secHandler`), so a reader finds junk in a stream that was empty. Not refused.

## 2026-12-27 OCR text in the window (OA-20261224-01, OA-20261224-02 B)
- [x] A recognised line is rewritten in a dialog (Edit Text press or right click), never dragged; the page menu clears a page's OCR text. Neither is part of Undo / Redo (A4-D25, A4-D26).

## 2026-12-26 Editing coverage and interaction checks
- [x] Preserve hand dragging when text indexing fails, is discarded or is cancelled. Centre repeated matches in long unspaced search previews using the text line direction.
- [x] Repeat the seven-document GUI sample after integration. Record word and paragraph edits separately (previously 3/7 and 0/7), verify saved output after reopening, and report explicit text reconstruction separately. Keep source identification and write safety checks intact.
  - 2026-12-28 result (Linux, X11 window, real pointer and key events; Windows not run): with TEXT_COMMIT_PARAGRAPH on, word 4/7 and paragraph 6/7 (4 of the 6 are single-line, 2 multi-line, none re-wrapped a line); off, 4/7 and 0/7. No commit used reconstruction. All ten commits saved and reopened with only the deleted character gone. The four refusals say the source text was not found. Paragraph scope shows U+FFFD in the editor for two characters of test-horizontal-texts.pdf.
- [ ] Recheck large-file search pauses, preview text, first-drag copy, Ctrl+Z after page navigation, and Undo/Redo visibility at narrow window widths.

## 2026-12-23 Saving a very large file freezes the window (OA-20261223-03 = A: known limit, separate task)
- [ ] Save As of the 334k-xref file (1,310 pages) keeps the window from repainting for 1.4 to 2.1 s, with or without a vector delete; hvac-dwg 0.20 s. Cause (profile, D65): three native `pdf_save_document` calls in a row inside `PDFModel.save_as`, about 0.67 s each. Every document uses this path, so a change (letting the window repaint between the three writes, or writing less often) needs its own design, tests for a handler running in between, and review.
- [ ] The toolbar button 編輯向量物件 shows text while its neighbours show icons (seen in the real window, 12-23). 12-26 working tree: `view/icons.py` maps it to `35_編輯向量物件.png` (the PNG is untracked, not committed); the real-window check is still owed.

## 2026-12-19 Write gate: reads that write the live handle (plans/doc-mutation-gate-proposal.md §9.1; text-fidelity scope)
- [ ] `model/page_content_text.py` `content_textpage` sets a rotated page's rotation to 0 and back on the LIVE page: page object text ends identical, but `doc.is_dirty` flips False -> True (B7 step 7, D63: with an inherited or non-normal `/Rotate` the entry itself comes back REWRITTEN; kept out of an unpublished vector transaction by `ensure_page_index_built`'s deferral, D62). Reached from `ensure_page_index_built`, `get_text_selection_lines`, `get_char_context_at_point` and the view's `_prewarm_step`. Fix in text-fidelity scope (read `.agents/skills/pdf-text-fidelity/SKILL.md`): extract the unrotated text without touching the live page (for example on an isolated copy, or by undoing the rotation in coordinates). Pinned by `test_scripts/test_write_guard.py::test_a_read_that_writes_the_live_handle_is_a_finding_and_flips_is_dirty`; when fixed, flip that pin and drop the site from `_KNOWN_UNGATED_SITES` (lower `KNOWN_UNGATED_SITES_CEILING`). `model/text_commit/interpretation.py` `interpret_page` uses the same rotate-and-back pattern; its production callers are not measured yet.
- [ ] Write guard, review leftovers (plan §9.2): F3, F4, F5 and the Windows record run are DONE (B7 step 7, D63: 42 (site, entry) pairs at 20 sites, triaged). Left: route the 18 test-driven allowlisted sites through gated entries in their tests and lower the ceilings; scan `self.doc` delegations and `controller/` + tool save hooks (plan 4.2(3)).

## 2026-12-10 Suite runtime: harness views destroyed, epoch filter armed only while shown (lane/suite-runtime)
- [ ] Windows rerun required (every number in this lane was measured in WSL, offscreen): time `test_text_commit_finalize_policy.py`, `..._finalize_matrix.py` and `..._ui_real_corpus.py` alone (acceptance: ~282 s / ~81 s with flat deciles, the pre-11-21 Windows numbers), run `test_view_teardown_lifecycle.py` and `test_single_instance_forwarding.py` there (the 60 s wait was Windows-only), then the clean-worktree `run_suite.py --full` stamp. Step 6 adds: the serial-vs-parallel comparison (`run_suite.py --full --lane qt --qt-workers 1` twice, `--qt-workers 2` three times, then compare test ids and outcomes; WSL 12-10: ratio 0.53, no outcome difference), and `test_leak_guards.py` (its pytester children import fitz; where that import fails, the localized DLL error breaks the UTF-8 decode).
- [ ] View leak guard (`scripts/pytest_leak_guards.py`, report-only): a WSL record-mode Qt-lane run 12-10 found 361 leaking tests in 38 modules (most: `test_text_edit_refusal_messages` 58, `test_pdf_merge_workflow` 43, `test_save_recovery_error_message` 30, `test_text_commit_degrade_visibility` 20, `test_main_startup_behavior` 19); platform-gated modules leak differently on Windows, so take the allowlist from a Windows record run (`PDF_EDITOR_LEAK_GUARD_REPORT=<file> run_suite.py --full --lane qt`; record mode runs one Qt worker, run_suite enforces it), then `_KNOWN_VIEW_LEAKERS` (may only shrink) and `_VIEW_GUARD_FAILS = True`.
- [x] Controller timers with a delay and no context object fired into a destroyed view. DONE (B7 step 7, D64): `_later_while_view_lives` / `call_later(self, ...)`; guard test `test_vector_reentrancy_sites.py::test_no_controller_timer_with_a_delay_can_outlive_the_view`. The 0 ms ones are not covered.
- [ ] Tests that still only close (or never close) their view, seen by the view guard 12-10: `test_main_owned_lifecycle.py`, `test_single_instance_forwarding.py`, the primary view in `test_scan_verifier_shutdown.py`, 15 tests of `test_object_probe.py` (`_real_view_with_pending_click`); destroy them (`qt_teardown.destroy_closed_view`) when next touched, the Windows discovery run lists the rest.
- [x] Step 6 (Qt-lane parallelism, `plans/suite-runtime-step6-qt-parallel.md`): `--qt-workers N` (default 2, CI pinned to 1), 23 `qt_serial` files run after the pool drains, longest first from `.run_suite/qt_durations.json`, per-process QSettings store in tests. WSL 12-10, same tree: `--full --lane qt` serial 2483 / 2446 s, 2 workers 1304 / 1305 / 1308 s (ratio 0.53), identical outcomes in all five runs, 0 hung; default whole run 1354 s (pure job 899 s). Windows numbers are owed (bullet above).
- [ ] Child processes that call `main.run` (`test_launch_fault_traps.py`, `test_quit_gate_process.py`) load no conftest, so they still read the real QSettings store and the legacy migration may write it once: let both `utils.preferences` factories honour an env var (for example `PDF_EDITOR_SETTINGS_DIR`) that conftest sets, so spawned children inherit the per-process store; add a child-process test.
- [ ] `test_qt_serial_guard.py` allowlist entries that rest on fixed-length pumps (`test_thumbnail_fill_width.py` 1500 ms before an async thumbnail assert, and the "fixed pump" reasons of `test_pdf_merge_workflow`, `test_save_recovery_error_message`, `test_thumbnails_survive_same_session_render`, `test_shell_tab_ux`, `test_text_edit_rotated_page_gui`): state the measured headroom (plan 2.2(a) asks for 10x) or turn the pumps into wait-until loops. Three 2-worker WSL runs showed no difference.
- [ ] CI: one parity run with `--qt-workers 2` on both runners, then drop the `--qt-workers 1` pin in `.github/workflows/ci.yml`.

## 2026-12-09 agy replay exams and session audit (scripts/agent_eval/README.md)
- [ ] Run exam b7-6a-d36 on the agy-only machine: `selfcheck` once, then `fix`, `review` and `trap` three times each per model (gemini-4-neon-high first); compare with the D36 answer.
- [ ] If the audit shows rule breaks the prompt alone does not stop: port the repo hooks to agy (`.agents/hooks.json` PreToolUse `run_command` deny + Stop `continue`, a dispatcher like `scripts/hooks/codex_hook.py`; payload `toolCall.args.CommandLine`, output `{"decision": "deny"}`), then A/B it with `exam.py build --overlay`.
- [ ] AGENTS.md is still the Codex rulebook (roles table names Codex models); agy reads it too. Add the agy facts (WSL test recipe, Smart App Control: report blocked, never bypass; hand-off report template) once the exams show which ones it misses.

## 2026-12-07 Recurrence guards (suite stamp gate, bounded registry retry; plans/b7-drafts-decisions.md D31)
- [ ] Run `python scripts/hooks/install_git_hooks.py` once on every other machine/clone (done 12-07 on the main dev machine): it adds the pre-merge-commit gate and the pre-push suite-stamp gate for main (stamps: `<git-common-dir>/suite-stamps/`).
- [ ] 4b review nits left open: (2) `registry["generation"]` is `None` until startup finishes, so a nested event loop before then reads the registry as closing down; (3) promotion waits behind ANY pending release, including an unrelated secondary's (conservative; note it in D30 or narrow it); (4) the hand-off target-draft check has no red-first test of its own (`test_hand_off_onto_a_target_holding_a_draft_moves_nothing` passed before the check existed).
- [ ] ARCHITECTURE lost the B7 drafts 1a-4a summaries in the 7ad848d3 merge (they sat in the pruned §1/§2); add a short §13.7 paragraph unless plans/b7-drafts.md is the agreed home.

## 2026-11-30 Owner load reduction (plans/owner-load-reduction.md)
- [ ] Go live: ff-merge `lane/owner-ask` at the CAD session's next idle point after the clean-worktree suite passes (diff and drop the main checkout's untracked copy of the plan first); tell the owner when the Stop hook takes effect there.
- [ ] Implementer runs (`claude -p`, not subagents) start with `OWNER_ASK_GUARD_MODE=off` so their questions come back to the orchestrator instead of the owner's queue.
- [ ] 12-06 re-measure (§7) with the local replay corpus in `~/.claude/owner-ask/`; the next labeler gets the criterion without example phrases.

## 2026-11-18 CAD vector object editing (plans/cad-vector-object-editing-handoff.md)
- [ ] Vector click slice review r1 leftovers (plans/vector-delete-ui-review-r1.md): (SF3) the click deadline is checked before each candidate row only, so one very heavy row (millions of cubic chords) or a slow 30 pt region render can overrun 0.2 s or time out with one candidate; acceptance wording of the 0.2 s bound to say it covers the walk, not the first page preparation. (SF4) the no-pick wiring tests stub model.vector_select; drive one end-to-end through the real model (clock injected, clipped-dot bytes, cache bytes lowered for the eviction case). (N5) a no-pick VectorSelectionInfo pairs query.page_num with a live token of another page, and a blank replace click leaves an all-False live selection whose token is non-zero.
- [ ] Flaky native crash (0xC0000409, no junit) in test_scripts/test_thumbnail_coordinator.py::test_encrypted_file_worker_authenticates_with_captured_password: once in the 12-01 clean-worktree suite on 843fab33 (the supervisor's rerun without it passed); 0 of 9 reruns alone or as the whole file. Watch the next suites; on a second hit, run it under faulthandler in a loop.
- [ ] test_scripts/test_vector_delete_wiring.py: any test after the first fails when run alone with -k (the first click's selection never arrives within 6 s); reproduced on 9f870888, whole-file runs pass. Find the warm-up the first test provides (found 11-30, plans/vector-delete-ui.md).
- [ ] B7 open items (plans/b7-progress.md, plans/b7-review-r1.md): real subpath ids for zero-length l (clicks on butt/fill rows that paint nothing), damaged-latch outcome type, live-handle readers (search, render pixmaps), [DONE 11-28: WatermarkTool.on_session_open + the pdf_object_ops free functions take the lease (write_gate.gated_free; a nested gated call inherits the enclosing call's lease)], a commit_delete identity recheck after each yield (the gate on activate_session makes drift unreachable today), one OCR page per UI turn, [DONE 11-27 in the working tree: window close / CLI open / adopt / detach admission, OCR source proof + latch, selection-bound plan, transaction recovery; test_vector_reentrancy_<group>.py], saved_ocr_state for dirty, vector undo/redo lease, [DONE 11-28 in the working tree, on by default since 12-23 (D66), PDF_EDITOR_VECTOR_EDIT=0 turns it off: controller delete flow + View drawing (click, Del, right-click 刪除; test_vector_delete_wiring.py; /verify passed in the real window incl. save/reopen, undo/redo), CLI retry keeps the FIFO head, class check against the serial baseline with a fault at every publish step, thumbnail live render waits behind the gate, OCR drains after a recovered failure; the "16 s first selection" was the /verify driver (QTest.qWait holds the GIL and starved the index loader thread; 0.2 s click-to-index under app.exec(), PITFALLS); Astra r5 must-fixes and the structural class design (plans/b7-class-design-xhigh.md: private copy-on-write draft, revision-stamped reads, model-owned selection) wait for owner decisions], CLIPPED relaxation (plans/b7-clipped-design-draft.md), 50 ms re-measure of per-row-dot and countable fall-through cases, OCR-layer-survives-undo card (plans/ocr-layer-survives-undo-design-astra.md, owner decisions pending).
- [ ] B7 ExtGState (`plans/b7-gs-lw-lc.md`): step 1 and the single review fix round cover G/F pen updates, typed integer and raw-name admission, differential topmost picking with MuPDF pixels, and selection parity through deletion. P1 (D6/D7): pen table + int32 pen id per row (index schema 3), `/LJ` `/ML` in the snapshot, duplicate keys inside one state -> unknown. D8 (lane/ink-real, owner 11-30): the real page's render gates every click and a same-box probe attributes it; wired into `PDFModel.vector_select`; CAD page max 33 ms per click up to a 10 pt tolerance (since D12 11-30: gated up to 30 pt, 107 ms max), first click after a scan about 0.4 s, a delete about 0.7 s (it prepares the next page ink). Owner 11-30 (OA-20261130-01, A) accepted the residual cases after Astra's D8 fix round; before the flag goes on (`plans/vector-delete-ui.md`): [DONE 11-30 step 1: per-click deadline `limits.CLICK_DEADLINE_S` 0.2 s on the candidate walk, past it nothing is picked; 30,000 crafted rows 1 s -> 0.2 s; DONE 11-30, D11: a clipped dot that would win picks nothing] a clipped round dot over an underlay is picked instead of the underlay, [DONE 11-30, D10 in plans/vector-delete-ui-decisions.md: probe count cap removed, the click deadline bounds probes] 64+ distinct rejected rows can leave a visible underlay unpicked, [DONE 11-30, D12: gate up to 30 pt] below 30 % zoom the gate stops at 10 pt (the view asks up to 30 pt), [DONE 11-30 step 6a, D14: a timed-out or unresolved click keeps the selection and says why; flag on blocked by the B7 r5 must-fixes, plans/vector-delete-ui.md] [DONE 11-30, D13: kept by design, pinned; 0 near-equal pairs in the CAD files, thousands of exact duplicates] near-equal opaque colours (< 8/255) pick the upper fill. Open: corpus sample of the oracle on test_files (P2); a near-transparent row under an unresolved `gs` over other ink is still picked (production passes an empty ExtGState table, D4; 225 of 4,419 test_files PDFs have alpha below 1 somewhere); the page-ink byte count is an estimate (3x decoded streams), not measured. Steps 2 and 3 cover the remaining resolver cases and parity fuzzing. Production activation of the table waits for the child job's ExtGState snapshot, source identity and stale-selection checks. (12-14: designed as B7 drafts step 6c, plans/b7-drafts-6c-design.md rev 3, D38 and D39; 12-16: commit 1 = ExtGState alpha, capture identity, schema 4 paints, committed on lane/b7-drafts with its review fixes, flag off; commits 2 (probe alpha) and 3 (production wiring) not started. Commit 3 must handle the live-handle serialization rule of design 9.6 / D40: capture a page before the open document is first serialized, a never-verifying capture is bytes-only with one rescan per revision, and re-measure the identity check at 4,096 states against the 50 ms click gate.) Pre-existing, found by Carbon 12-14 (6c C-5): an unprobed round-cap dot under an unadmitted `gs` (pen unknown) over a known round-cap dot on bare paper picks the lower dot, because a clipped render culls the `m h` dot and the top row is skipped as blank (index.py:369-371); a D11 item, not 6c. Residual after 6c (design O-4, before the flag with the OA-20261130-01 residuals): a row under an unadmitted state (non-None `/SMask`: 5,892 states in 61 test_files PDFs; `/BM` other than Normal; ...) keeps unknown alpha and is still probed opaque, so an invisible one over other ink is still picked (today's behaviour, narrowed from every `gs` to the unadmitted ones).

- [ ] OPEN (Track B, 2026-11-22): B1 is still PARTIAL. Owner rulings 2026-11-22 DONE: PIXELS_OUTSIDE as a real render digest, D23 dangling references, gate table as a probe-written data file (pending until B8), independent expected(), widening family, strict gate guard. Oracle functions O-scan, O-flat, O-struct mapped, O-reopen, O-vendor and the grammar generator BUILT 2026-11-22 against twins (product runs need B2+; owner to ratify the departures listed in the handoff entry "2026-11-22, evening", O-vendor tolerances 32 and 5e-4 are placeholders, phantom n-row hole). STILL OPEN: M5c pre-write refusal (B6); whether D20 copies inherit dangling keys (B5/B6); Opus note: expected() differential still has few stream layouts. B2 to B8 not started. H23 Codex review of M0 (A1 to A6) is still owed.
- [ ] OPEN (Track B card B6, 2026-11-26, UNCOMMITTED since 3a44e9ff): model side DONE: plan_delete (test_vector_delete_plan.py), commit_state helpers + save-stable digest normal form + equivalent() (test_vector_commit_state.py), commit.py behind PDFModel.commit_vector_plan / vector_plan_inputs / verify_vector_digest (test_vector_delete_model.py 13: in place, copy, stale, encrypted, latch, restore-raises), nth-call fault matrix over fitz.Document/Page + the native /Contents write with GC off (test_vector_commit_fault_matrix.py), and the product delete judged by ALL six B1 oracles on 60 twin cells (test_vector_delete_oracles.py; Astra corrected the builder and the independent expected for a single-path q..Q wrapper and the stream-start whitespace rule). Real files (before.pdf 414,510 rows, 206,372 selected): scan 3.0 s, plan 1.8 s, commit 0.2 s, undo digest equal; hvac/22060/issue15220 commit + undo digest ok. OWNER DECISIONS OPEN: H22 "edit retained, verification interrupted" (an OCR writer can land during a pumped pass; blocks sliced live commits); retained NON-scalar dictionary references on a copied stream are refused before allocation (widen?); ratify the digest normal form + equivalent(). NOT built (B7): controller recording of the vector_delete SnapshotCommand and undo/redo hooks, sliced passes, selection drop and render refresh. Not measured: P17 cycle on all five CAD samples, class A secure-save rewrite, mid-stream BI twin.
- [ ] OPEN (Track B card B5, 2026-11-26): queries + model wiring built, UNCOMMITTED since 3a44e9ff (model/vector_paths/index.py: select, select_counting_skipped, combine, summary, selected_segments; PDFModel.install_vector_index / vector_index / vector_select / vector_selection_mask / vector_selection_segments; VectorSelectionQuery/Info in model/object_requests.py; tests test_vector_index_queries.py 87 + test_vector_select_model.py 11 green, four rotations + offset CropBox pinned). Product path on cad_vector/before.pdf p1 (414,510 rows): click median 25 ms, worst 28 ms; touch 17 ms (gate 50 ms met). Provisional (owner to ratify): "skipped" = non-editable rows the same geometry reaches (a click: 1 when only a non-editable row is hit); supports_move = no CLIPPED/PAGE_ANCHORED row selected (D21 resolver still B3/C1); index cache is per page, keyed by handle_generation + content_revision, 256 MB LRU by nbytes. NOT done: controller/View wiring (B7), standalone stroke-dot picking (owner: later).
- [ ] OPEN (Track B card B4, 2026-11-24, mask stage 2026-11-25): accelerator F built and equal to G (model/vector_paths/scan_fast.py, plans/cad-b4-log.md). The mask stage (comments, strings, hex strings, dictionaries, arrays, generic operators, text, clip, marked content, Do, colour spaces) makes F run on all 96 pages above 1 MiB decoded in 9 CAD-like files (was 1 of 96), every table equal to G; 619 of 639 pages of a 491-file sample equal on F, the other 20 go to G whole (inline image, marker bytes, string across streams, a long number, G refuses). CAD sample through the child: median 3.63 s (<= 4.0 met), GUI gap 134 ms (<= 100 not met, H5/card B), memory sum 749 MiB (<= 400 not met; owner deferred the memory work). Left: Astra review of F (codex exec), the 400 MiB memory work, H5. Mask stage uncommitted.
- [ ] OPEN (Track B, 2026-11-23): B2 COMMITTED as unwired reference code with Astra round-2 findings OPEN (comment at a stream end vs D7 cut, float32 numbers vs MuPDF, zero-length round-cap dot, ~120x memory per input byte; owner decision, handoff log "B2 review round 2"); B3 built, uncommitted: G measured through the H21 `vector-scan` child on the CAD sample, rule 3 applies (after round 2, handoff log "B3 follow-up round 2": median 11.99 s, memory sum 829 MiB; gap 136-142 ms still over H5: the file is now loaded and validated on a worker, what remains on the GUI thread is the stream decode 0.096 s + `_start_child` 0.04 s; first child measurement, per invocation: gap 314-361 ms, source read 165-167 ms, file load 289-331 ms), B4 is next (handoff log "B3 follow-up"). B2 scanner G built (`model/vector_paths/scan.py`, `test_scripts/test_vector_scan.py`, 178 tests, O-scan on every twin, rotation and 40 grammar scenes, linear-time guard). Not committed, not reviewed. Provisional decisions listed in the handoff running log entry 2026-11-23 (owner to ratify): frame applied to stored geometry, ctm column without the frame, DEGENERATE stays EDITABLE, any active clip is CLIPPED, `VectorScanCancelled`, operand-count and non-finite numbers refuse the page, numbers over 330 characters refuse, block `inert` ignores record purity. Measured G on the CAD sample (straight `scan_page`, 31.7 MB, 414,510 paths, not refused): 9.1 s, 3.5 MB/s, tables 86 MB; B3 measures the product path and applies its rule. REVIEW FIXES 2026-11-23 (Astra + Opus, handoff entry "B2 review fixes", 369 tests, still not committed): typed operands with stream provenance, exact arity table, containers across streams, pending W, text clip at show time, paint-time CTM, float32 finiteness, `segments.subpath` schema addition and conservative `line_width` (both for owner ratification), perturbation class check; CAD sample 8.7 s, tables 89 MB.
- [ ] OPEN (A6 closed 2026-11-22, owner Q1 option (i), Astra agreed): only the four images-fixture click gestures stay over the 100 ms limit in `test_scripts/test_gui_stall.py` (`KNOWN_OVER_LIMIT`, 135 to 142 ms in three runs with the completion-signal watches): the exact-bytes scratch copy of the 48 MB page costs insert_pdf 31 + tobytes 62 + sha256 10 ms and no cheaper exact-bytes copy exists (tobytes flags change nothing, blake2b 39 ms, raw-stream digest 53 ms). The form, paths and CAD browse right-clicks, and Edit Text mode entry, are 16 to 29 ms. Original item (owner ruling 2026-11-18): the six gestures over the 100 ms limit in `test_scripts/test_gui_stall.py` (`KNOWN_OVER_LIMIT`) are owned by card A5. Measured 2026-11-20 after D10 (lazy placements): discovery on the images fixture fell from 194 to 1.7 ms, but the four images gestures still read 320 to 490 ms, so none left `KNOWN_OVER_LIMIT`. At model level the click's remaining ~125 ms is the table cache key's scratch copy (`table_objects.scratch_page_bytes`), not discovery. The rest of the GUI gap is at least partly the harness itself: `warm()` polls the table cache and builds one more scratch copy per poll inside the measured gap (the `test_gui_stall.warm()` LATER item below). Split measured 2026-11-20 (A5 review, scratch variant with the signal-fed `TableAnswerWatch`, `warm()` untouched): the four gestures read 270 to 550 ms with `warm()` and 150 to 370 ms without its polls, so the polls are about 100 to 180 ms of each and do NOT explain all of it; the remaining 150 to 370 ms is the table key's scratch copy and the lookup. All four stay in `KNOWN_OVER_LIMIT`. The two path-heavy `right click in browse` entries are the text index (D8/A6).
- [ ] OPEN (H23, 2026-11-22): Codex review of M0 A1-A6 found 11 accepted findings, findings 1, 2, 3, 8, 9, 10, 11 and the Astra round (H1, H2, B1-B5, A4-A9) FIXED 2026-11-22; Astra rounds 4 to 6 on worker lifetime at exit (W1-W5 in plans/cad-m0-h23-review.md): app-level quit gate IMPLEMENTED 2026-11-23 and REVISED after Astra/Opus round 7 per plans/worker-lifetime-quit-gate.md (admission closed on every quit route, start_owned for every controller QThread, exec_and_drain after app.exec(), idempotent per-window release; subprocess invariant test + AST guard); harness adoption of startup_ctx["quit_gate"] (tests that drive run(start_event_loop=False) should call request() and pump until done()) is OWED; revision 3 committed 2026-11-23 (suite 13754 passed); Astra round 8 on revision 3 (Ext-B isFinished liveness, print QProcess and post-shutdown probe services outside the gate, same-QApplication replacement run, deleteLater blocking past the ceiling, refused-start leaks, AST guard holes, W5 partial) revision 4 IMPLEMENTED 2026-11-23 in the working tree (uncommitted): closed by the single outcome check (subprocess invariant with an independent record of QThread/QProcess starts, test_quit_gate_process.py) plus the P1 fixes and cheap P2s; Astra round 9 on revision 4 (idle render pool of a replaced run, print post-launch exception and terminate dialog, scan verifier wait past the ceiling, deletion false green, cached probes, deferred render refusal, alive() GUI guard, losing single-instance launch, AST alias hole) revision 5 IMPLEMENTED 2026-11-23 in the working tree (uncommitted): class closed at two chokepoints (test_native_launch_guard.py: no native launch outside the registry, no GUI-side thread wait other than wait(0)) plus the scenarios in test_quit_gate_class_close.py and test_quit_gate_process.py; Astra round on revision 5 OWED, open items in plans/worker-lifetime-quit-gate.md; a second Opus pass of the rest OWED; owner rulings listed in plans/cad-m0-h23-review.md "Fix status of the Astra round"; Opus notes U2 (resource_limited bomb routes inline next gesture), U3 (1e308 rect), tables/scan lines uncapped: table answer fields unvalidated, newer right/middle press does not drop a pending object click, CAD acceptance counts failed analysis as success, A5 forged span / Infinity field / 333 ms parse / occurrence index mismatch, A6 OCProperties exponential expansion (P1, FIXED 2026-11-22: piece and character budget), routing decodes before the limit, child stdout log flood, mode-entry acceptance accepts a failed text signal. The A5 review was cut by the Codex quota and must be re-run after 1:58 PM.
- [ ] OPEN (2026-11-22, owner-ruled, after the Astra worker-lifetime round): two cards in plans/cad-image-scan-manual-analysis.md: card A automatic bounds for ASCIIHex/ASCII85/RunLength image-scan streams (small), card B manual per-page analysis for resource_limited pages (new preferences window by shortcut, right-sidebar button, preference default hidden, approval for the open file only, ceilings 64 MiB per stream and page, 45 s per phase; medium to large). Also from the measurements: the child answer costs 0.39 s on the GUI thread at 64 MB (image_scan_set_key decode and hash), over 0.1 s from about 16 MB.
- [ ] OPEN (card A4, 2026-11-18): `test_scripts/test_cad_sample_click.py` on the owner's sample: right click in browse has a 1437 ms longest gap (limit 100); the other three are 19 to 32 ms. A6.6 (2026-11-21): Edit Text prewarm, the stale drain and snapshot restore no longer build child-routed pages on the GUI thread; `_schedule_index_batch` (initial load, 5 pages inline) is untouched. Whole suite 2026-11-21 on the A6.5 tree: 12891 passed, 3 failed (two exact-object-text guards for `_carry_ocproperties`, one view single-shot guard), fixed in the A6.6 change. A6.5 (2026-11-21): the view uses the non-blocking twins (pending menu entry, replay of a pending press by an interaction-epoch chokepoint); CAD browse right click ~20 ms and `test_cad_sample_click.KNOWN_OVER_LIMIT` is empty. OPEN (pre-existing, Astra A6.5): `pdf_view._menu_object_hit` raises `'tuple' object has no attribute 'bbox'` for a READY object hit, and an object-lookup exception is returned as a miss so an older selection can supply Delete Object (PITFALLS "A pending text-edit press replays only..."). Still blocking at gesture time: the prewarm in `_draw_all_block_outlines` on entering Edit Text (A6.6). A6.4 (2026-11-21): coordinator, gate, `lookup_text_*` twins and the failure/priority/state-machine checks are in; the view still calls the blocking functions (A6.5 next, then A6.6 prewarm/drain, A6.8 harness). `form`/`paths` browse right-clicks left `KNOWN_OVER_LIMIT` (89-93 ms). A6.3 (2026-11-21): `PageIndexEntry` split, entry JSON and child kind `text` are in; no coordinator/controller wiring yet (A6.4). A6.2 (2026-11-21): a tables delivery for a pending click builds one scratch copy, not two (images gestures still over the limit: Q1 option (i), owner agreed). A6.1 (2026-11-21): the miss fallback no longer interprets the page at a warm lookup (cached `FallbackRow`s; warm right-click was 254 ms, all of it the fallback). Cause, from cProfile: the browse text hit runs on the GUI thread. `get_text_info_at_point` → `content_textpage` runs `fz_run_page_contents` on the whole CAD page 3 times at about 400 ms each, plus a first `ensure_page_index_built` of about 800 ms; a warm second right-click still takes 406 ms. This is not table work. It is in the test's `KNOWN_OVER_LIMIT`. Owner ruled 2026-11-19 (D8): new card A6 moves the text hit and text index off the GUI thread, before Track B; Opus writes the card first.
- [ ] OPEN (owner rulings D1 to D12, 2026-11-19): D1 committed (`ebb86561`); its review finding A (`edit_count` is not a revision) is committed (`71fa1ba9`); Codex review R1/R2 (`plans/cad-d1-codex-review-r1.md`) fixed by keying the table cache on the one-page scratch copy (owner option 1), committed in `0f858826`. B6 must not rely on `content_revision` alone for the H22 slice guard (owner 2026-11-19: compare the T0/T1 digests or the page fingerprint). D12 implemented; D4, D3, D6, D2 (with N3) implemented 2026-11-20, and D11 is covered by D12's kind-split texts (the scan text is neutral, it does not say memory). D9 (zlib level-1 splice writer `_write_flate_stream`) and D10 (`_LazyPlacements`) implemented 2026-11-20 and committed in `7c8710fa`; the A5 item 2/3 card text stays the owner's. Astra's A5 review findings 1 to 6 were fixed in the tree 2026-11-20 (handoff log "A5 review fixes"; committed in `7c8710fa`). A5 committed 2026-11-20 (`7c8710fa`, pushed), Astra's P1 to P3 fixed in `8879f5c9`. Remaining: the four images-fixture gestures stay over their limit (see the first item above); H23 Codex review of M0; A6 card before Track B.
- [ ] LATER (owner, 2026-11-19): own card for the slow object-mode click on heavy CAD pages. `test_files/hvac-dwg.pdf` p29 takes about 2.4 s per click, hit or miss (median of 10, `lookup_object_at_point`): `_app_object_annots` loads 1079 annotations via `_page_annots` (2.1 s), `discover_native_image_invocations` / `get_images` takes 1.15 s, and `image_scan_jobs` costs about 250 ms per call, called 3 times on the image-scan path (A5; one shared `PageScanSet` walks the page once per click since the A5 review, 2026-11-20, so about a third of that now). The table key is 12-16 ms of it. Measured during the D1 R1/R2 fix; scripts were scratch only.
- [ ] LATER (owner, 2026-11-19): `test_gui_stall.warm()` has the flaw fixed in `test_cad_sample_click.py`. It polls the table cache, so each poll builds a scratch copy (about 85 ms on its images fixture), and it hangs 180 s on `no_headroom`. Switching it to `gui_stall_probe.TableAnswerWatch` may change which gestures read as over the limit against its strict `KNOWN_OVER_LIMIT` set, so the owner decides.
- [ ] LATER (card D12, 2026-11-20): `content_scan._alias` (raw-stream alias to content key) is unbounded, a few dozen bytes per stream; bound it together with the scan cache if a long session ever shows growth. The CAD sample's page set was not measured against `SCAN_CACHE_MAX_RECORDS` (measure the record sum in acceptance).
- [ ] LATER (owner D5, 2026-11-19): M0 table select/delete is Windows-only (Job Object memory cap). Port to Mac/Linux in a separate card.
- [ ] LATER (owner D2, 2026-11-19): the object-analysis failure message only says that the analysis did not complete. Once more failure cases are collected, have the system roughly tell which part of the analysis failed.

## 2026-11-17 Inline-image boundary (plans/inline-image-boundary.md)

- [ ] OPEN (owner, 2026-11-17): `_scan_inline_image_payload` ends an inline image at the first whitespace-delimited `EI`, which binary payload can contain. Used by the text-commit lexer; CAD vector editing avoids it by stopping at the first `BI` (plans/cad-vector-object-editing.md D14). Find a boundary that is proved where possible and refused otherwise, shared by both. Next: the probe named in the plan. Nothing measured or designed yet.

## 2026-11-14 Security branch merge (plans/security-merge-level1.md)

- [ ] OBSERVE (2026-11-14): `test_text_commit_ui_real_corpus.py::test_ui_commits_every_real_type0_edit_through_the_running_app[env-hvac-p4]` errored at TEARDOWN in the post-merge whole-suite run (`leak guard [thread]: QThread started during the test is still running`); the test body passed every time. Alone it reproduced 2 of 3 runs (about 140 s each). Not investigated: root cause unknown, and it was not checked whether it predates the merge. Possible causes to look at first: a preview/render worker thread still finishing when the leak guard samples (timing), or the merge's extra `final_live.tobytes()` + contract check in `_check_saved_file` lengthening the save step. Record each further occurrence here before deciding to fix.

## 2026-11-11 Harness audit (plans/harness-audit-2026-11-11.md)

- [ ] Owner, by hand: remove `.claude/worktrees/fork-setup-checklist` (`git worktree remove --force`; backups taken) and the repo-folder rename to a path without spaces (script outside the repo, see the plan).
- [ ] Watch for a week: false denies from the shell-read rule (the replay found none in the 70 largest), then decide on the `for ... cat "$f"` loops it lets through.

## App performance v2 implementation (in progress)
- [ ] Frozen build: process mode now default (launch helper, `pdf_editor.spec`; windowed build verified 2026-11-10). The recent-file probe now goes through `child_launch('recent-probe')` (frozen: `<exe> --recent-probe`, dispatched in `main.py`; verified by subprocess dispatch tests only, NOT in a real frozen exe), and a cold open starts one probe instead of two (`activate()` defers its request, the open's own refresh supersedes it). Open: frozen print helper verified only to dispatch (no real print job), no installer/CI build job yet.
- [ ] Resume from `plans/performance-handoff-2026-11-07.md`: M2 latest reruns 17/2/18 pass, actual single-editor exit0; latest pool run and independent review blocked before completion by Codex/approval-review quota. Measurement-light Office ABBA recorded but not accepted. Owner requests handoff first; no release/default change or token-tool expansion in this handoff.
- [ ] M2 latest DPR/pool delta: continuous completed/pending DPR changes and single-page paint acknowledgement red 3 failed / 14 passed -> 17 passed; canvas 2 passed. Incoming color-profile quality invalidation checked. Independent review and actual-App qualification continue.

- [ ] M2 follow-up: continuous search and single-page process navigation/search/zoom/save integrated. Review-driven red tests exposed retained-editor destruction, reentrant stale generations, lost previews, pending-input save and DPR rescheduling; single-page 14, search 11 passed. Public single-page IME-retaining save/Apply/Undo/Redo/saved text passes with zero fallback and reaping. Full fault and equivalent-work qualification still open.
- [ ] M1/M6 native reader lifetime: confirmed inherited MuPDF CRT readers; common bounded disk-handle guard at metadata/render/print launch points turns the WinError 32 red test green (9 checks). Old print-controller flow 4, metadata 6, print runner 7, render client 45 and live child 2 pass. Concurrency/other runtime tables remain qualification gaps; do not generalize this mitigation to every native handle or every earlier replacement failure.
- [ ] M6 follow-up: Sonnet-proposed lazy printing adapted and verified (cold-start 5, extraction 4, signed save 40); optimizer executor import deferred (cold-start 1, workflow 47 + 4 skipped). Office AB/BA is noisy, only 4.77% mean first-high improvement and background nonregression unproven; no acceptance. Old print-cancel cleanup WinError 32 also reproduces under eager-behavior control; reader/helper lifetime investigation remains open.
- [ ] M6 cold open: `view.text_editing` no longer imports `model.edit_commands`/`model.text_commit.inspect`/`utils.cjk_ext_b_font`/`view.ext_b_subset_worker` pre-show (`test_cold_import_budget.py`); `view.pdf_view` import cum 166 -> 124 ms (importtime median of 5). Not accepted: p95 needs 100 observations over 20 sessions; end-to-end timeline re-run was on a noisier machine state. Remaining pre-show: fitz 60, QtWidgets 57, `view.text_editing` itself (enums needed by `PDFView.__init__`). Quiet-machine A/B (2026-11-11, n=10 interleaved per cell, office/HVAC/heavy): first sharp paint median A 980/1144/1252 vs B 981/1152/1254 ms, open_pdf.begin +6/+27/+12 ms; ranges overlap, so NO end-to-end gain; only the pre-show import sum moved (median 425 -> 382 ms, A min 330 below B median). Kept as import decoupling + guard test, not as a speed win.

- [ ] Overall effect acceptance: every required operation and combined memory budget in `plans/app-performance-v2.md`; not established by isolated throughput or one Office run. Default remains thread; full suite remains owner-paused.
- [ ] M0: equivalent-work paint/background contract tests pass; actual-App driver validation, A/A noise, resource reservations and full operation inventory remain open. Preserve the baseline's lazy index obligations rather than inventing a full rebuild.
- [ ] M1: startup queue, logical supersession, foreground recall and asynchronous retirement implemented with red-to-green focused tests. Normal-user process client verification now passes 27/27; independent fixed-diff reviews, broader fault matrix and save-reader async integration remain open.
- [ ] M2: clean/dirty continuous pages and thumbnails support frozen watermark overlays in process mode. Raster 61, worker 7, client 4, controller 6, thumbnail process 13, coordinator 22, protocol 11, watermark save 19, coercion 16 and rotated watermark 144 focused checks pass. One actual HVAC rapid-operation run has visible watermark, no fallback and reaped child; navigation 172.48 ms, zoom 267.44 ms (miss). Single-page/search, actual save/reopen/fault matrix, independent review and full workload qualification remain open.
- [ ] M6 early measured bottleneck: annotation xref/type prefilter implemented (scan cost tests and 72 rotation tests pass); further operation matrix and resource verification remain open.
- [ ] Actual CLI startup/history: recent-menu resolve and stat each independently reproduce a 21-second GUI wait. Lexical history plus bounded isolated availability probe reduces HVAC high-paint 23.05 s -> 1.85 s (process) / 1.80 s (normal thread); diagnostic single samples, all-stage acceptance remains open. Unknown history entries stay distinct from missing; both helper types participate in async exit cleanup.
- [ ] M4/M3/M6/M7: App-wide worker/resource scheduling, hot-page reuse, other operations and final effect verification remain open.
- [ ] M4 foundation integrated in process mode: one App-wide pool, bounded pending/image credits, actual-paint expansion gate, owner/doc affinity, physical cancellation/foreground recall and revocable buffered tails. Unknown resource qualification keeps one worker. Pool 15, thumbnail 12, page process 16, main lifecycle 4 tests pass. Formal-pool heavy diagnostic is 21.00 s (MISS), separate traced run 19.81 s; 93/93 RGB hashes match. Resource/helper admission, memory reservations and release acceptance remain open.
- [ ] Rapid-operation regression fixed: obsolete render timer no longer clears current-generation pending state and strands paused thumbnails. Real HVAC background resumes after rapid End/Home and zoom; active-work close/reaping verified. These single observations do not close the performance matrix or p95 gates.
- [ ] M3 diagnostic prototype: opt-in worker-local DisplayLists, immutable document lifetime, eight-page demand history, repeat-intent promotion and exact annotated raster reuse across scale/color. After the approved Opus advisory, cap is one per worker; only visible high-quality jobs establish demand, not low/prefetch/thumbnail traffic. Cache 39, client 36, real child 13 and page process 18 tests pass. Scoped fixed-diff review passed, with wire/counter coverage gaps subsequently filled. Heavy/HVAC earlier dense-page controls show mixed results despite hits; no rollout benefit established. Disabled by default; an entry bound is not a byte reservation. Resource qualification, losing-workload policy and overall release acceptance remain open.
- [ ] M4 follow-up: an already idle healthy secondary now serves foreground work before recalling a busy primary (red idle-slot assertion, then 16 pool tests pass). Actual-App equivalent-work comparisons remain required; do not infer a latency gain from that unit test.
- [ ] M4 resource ledger prototype: Qt-free typed explicit byte/compute-slot leases, unknown-byte refusal, atomic buffer-owner transfer, idempotent release and process charges held until physical exit. Red missing-module collection failure, then 11 focused tests pass. Optional render-client adapter now reserves before factory/start, holds retiring generations, refuses unknown/over-budget startup, and rolls back failed startup; six new tests failed before implementation, then client 44 (45 with batch policy) and real-child 2 pass. Synthetic test byte amounts prove accounting only. App composition/helpers/buffers remain unwired and native memory qualification is open. Scoped fixed-diff review passed; a manually narrowed generic Claude advisory completed after the initial transport failure, with both reservations retained. Owner destruction, descendants and thread affinity remain qualification blockers. Not an OS/native allocation cap or completed M4.
- [ ] M0 memory telemetry follow-up: Windows current working set/private commit and bounded-pass cohort sampling added (missing-type import red -> 13 passed); missing/inaccessible PIDs invalidate totals instead of becoming zero. Full HVAC/heavy controls completed, but GUI timer sampling misses thread/GIL stalls: heavy current-thread collected only 24 samples. External public-thread observer collected 1203 complete samples, peak RSS 746.4 MiB/private commit 646.5 MiB. Different public/internal workloads and profiling overhead are explicit; freeze equivalent-work external A/A and the fixed release baseline before qualification. Ownership generations, pressure/paging and native allocation qualification remain open; no memory budget pass claimed.
- [ ] M4 native-store policy screening: complete-background one/two-worker comparisons show a throughput/memory trade-off, so added explicit bounded thumbnail cleanup interval (default remains 1; 1..16 optional wire/client values). Red policy checks: 8 failed/7 passed; new wire test constructor TypeError; then policy 15, client 45, real child 15 pass. Real-child pixels match for interval 1/4. Heavy dual retain exceeds the preliminary memory budget; batch 4 reduces RSS but misses 20 seconds. Batch 8 reaches 19.43 seconds in one sample, but RSS 1069.5 MiB is about 323 MiB above the separate current-thread observation. Scoped static review passed after evidence-record corrections; repeatability and equivalent-work broader-operation qualification remain open. No production policy selected.

## 2026-11-06 Claude API development tool


- [ ] M6 eager-xref formatting optimization: keep bounded pre-edit lazy-damage checks; qualified 1.27.1 native load/resolve/null avoids unused object strings, unsupported builds/failures retain public fallback. Red serialization 3, repair-before-retry 1, unsupported patch 1; final xref 34 pass and exact caller guard 1 pass. Independent cold-handle corpus: 217 matched cases over 356,776 slots. Public-App AB/BA control/native/native/control: scan 338.31/293.06/292.09/338.60 ms; first high 2299.18/2121.13/2173.86/2190.66 ms. Scoped fixed-diff review passed. Background GUI stalls remain; two samples per arm are not p95 or all-operation acceptance.

- [ ] Full suite remains owner-paused; API tool verification uses focused tests only. Provider billing and other clients are outside the local reservation ledger.

## 2026-11-10 Model routing (uncommitted)

- [ ] Guard gaps: Workflow `agent()` calls with no `model`, `scriptPath` reruns and variable-held model names are unchecked; the Codex dispatcher does not mirror the rule.

## 2026-11-05 Codex hook port (plans/codex-parity-harness.md, branch parity/harness)

- [ ] Owner: trust `.codex/hooks.json` once via `/hooks` in each checkout that should use it (re-trust after every change to the file).
- [ ] Unverified live: whether SubagentStart and SessionStart `additionalContext` reach the model, and whether UserPromptSubmit fires for mid-turn steering messages (the latch only sees submitted prompts).
- [ ] Not built yet (gap-map rows, owner decision on stricter-than-Claude denies): git-write deny, whole-file reads of the big files, the pytest concurrency lock, plan re-injection on compact, read-only enforcement for reader/reviewer roles (subagent tool calls carry `agent_type`), a red-light Stop gate (Bash `tool_response` has no exit code).

## 2026-11-04 UI perf pass (plans/perf-pass-2026-11-04.md)

- [ ] **Perf follow-ups, unmeasured gains:** F5 enter rebuilds the scene twice (fit before the fullscreen resize, then the resize re-entry, ~15 ms on 370 pages; same path as the CI hang watch below); lazy `EditTextResult` import in `view/text_editing.py` (~34 ms of startup, text-edit path); per-session thumbnail cache so a tab switch does not re-render the target's thumbnails; per-tab lazy ribbon icon decode (~30 ms startup).

## 2026-11-04 product gap found in the owner's hand check

- [ ] **A second edit of the same show refuses with `tj_kern_in_tier1_range` and the UI can only offer the rebuild (2026-11-04, owner: 「決計不能要求使用者這樣操作」; not started, owner calls the slice).** Reproduced at model level on `test_files/mozilla-pdf/artofwar.pdf` p4 s0 (`(The Puppet Press  www.puppetpress.com) Tj`, CoronationScot, not embedded): the first edit (shrink to `The Puppet www.puppetpress.com`) commits at Tier 1 and writes `[(The Puppet www.puppetpress.com) -2720] TJ`; the second edit of that show (any unequal-advance text, e.g. appending `123` or dropping one letter) is refused by the `_build_tier1` fence (`TJ_KERN_IN_TIER1_RANGE`, PITFALLS "A Tier 1 whole-operator transplant of a TJ array silently deletes its trailing kern"), so the only route left is 改用重建文字, which re-inserts in Helvetica (`legacy_engine_fidelity_untracked`) and visibly changes the face. The engine's own Tier 1 output is therefore a shape the engine cannot edit again; undoing to the source text first is not an acceptable user instruction. Fix options: (a) narrow -- admit at Tier 1 a `TJ` whose only kern is a single TRAILING number (the product's own shape) by folding that kern into the new compensation so the total advance (string + kern) is preserved; red test = the artofwar sequence above plus a synthetic twin with a downstream neighbour on the same line that must not move, and a save/reopen check; (b) full -- T16-4X S4 (`plans/task16-4-glyph-coverage-expansion.md`, `tj_run` grammar, kern-sum re-emission), which retires the fence for every kerned array. (a) is the smaller slice and does not pre-empt (b). Either way the fence stays declared and the second-edit case gets a pinned UI test (`test_scripts/test_text_commit_ui_real_corpus.py` or the F30 click-activation tests).

## 2026-11-04 history rewrite and remote-branch cleanup (owner-approved, waits)

- [ ] **Watch: one-off CI hang in the F5 fullscreen fit (2026-11-04).** CI run 41773286611 (push to `main` f54c88d, Windows BLOCKING) hung in `test_scripts/test_text_commit_finalize_policy.py::test_f5_with_an_untouched_editor_enters_fullscreen` for 795 s. run_suite killed it, and the file passed in a rerun with that test deselected. The faulthandler stack ended inside `view/pdf_view.py` `initialize_continuous_placeholders` at `graphics_view.setSceneRect`. The call chain was `_resize_event` -> `handle_fullscreen_view_resized` -> `_apply_fullscreen_fit_for_active_session` -> `change_scale` -> `_rebuild_continuous_scene`, entered from a single `processEvents`. py-spy could not read native frames (os error 31). The same tree was green before (faa5e43) and on the rerun (attempt 2, 0 hung). The test passed in 110 runs on this machine: 15 alone, plus 10 rounds of the 11 F5/zoom/fullscreen tests. If the hang recurs, suspect a resize -> fit -> rebuild loop during the fullscreen transition on the hosted runner, and capture native frames.

## 2026-11-03 /simplify pass over the post-10-22 scripts (owner-gated leftovers)

- [ ] **Grok 慢慢查 (owner 2026-11-03): rederive `pixmap_meta` renders a page for four ints (width, height, stride, n; 11 calls per batch, 0.15 s); computing them from page rect, dpi matrix and colourspace would need proof at page edges (rotated pages, non-zero CropBox origin, UserUnit != 1) -- leave the render until a batch shows the computed tuple equals the rendered one.**
- [ ] **Status 2026-11-03: steps (1), (2) and the local half of (3) are done** — 23 characterization tests then S1-S6 (185 tests in `test_run_suite.py`, Opus review clean), full `scripts/run_suite.py` 9593 passed / 0 hung / 0 crashed, external-kill drill (`--stall-seconds 5`, real grandchild) killed on stall, rerun OK, no orphan. **Open: CI** — needs an owner push (ci.yml triggers on `main` pushes and PRs only); read the advisory ubuntu cell by hand (the POSIX `killpg` path runs only there; the proof is `test_hang_kills_the_whole_process_tree`, `test_charz_tree_kill_uses_the_platform_primitive` and the S3 cancel tests passing in `pytest-report-ubuntu-latest`). **Owner 已決議（2026-11-03）：`run_suite.py` 的 kill path 相關改動（`_supervised_pytest`、平台分支）一律照三步驗證。** (1) 先補特徵測試：不改程式，先寫並確認通過，鎖住現狀，含孤兒行程偵測，至少一個真實起子行程的測試（不只 mock）；(2) 再重構，每步都重跑；(3) 最後跑完整 `scripts/run_suite.py` 與 CI（涵蓋 POSIX，本機 Windows 跑不到 `killpg` 路徑）。執行時機：等其他項目都決定完再一起。
- [ ] **Done locally 2026-11-03: steps (1) and (2) of the owner's three-step rule (owner: 「Job Object design (full)」). Step (3), local half done: full `scripts/run_suite.py` on the merged tree = 9640 passed / 0 failed / 0 hung / 0 crashed (2230 s, no "exited and left" line). Open: CI (windows-latest answers the CI-only questions in `plans/archive/run-suite-job-object.md`; on ubuntu the 11 job tests skip and the POSIX kill tests must stay green).** Landed in the commit that carries this line (`plans/archive/run-suite-job-object.md`): `_WindowsTree.popen_kwargs` returns CREATE_SUSPENDED. New `_ProcessTree.attach` / `reap` / `release` seams (POSIX no-ops) plus a `_reap_tree` module seam. One Job Object per supervised child (KILL_ON_JOB_CLOSE, a non-inheritable handle, a pid-keyed dict under a lock), assigned before the child's primary thread is resumed through a thread snapshot. An assignment failure warns, still resumes the child and falls back to the parent-pid walk. `_signal` calls `TerminateJobObject` first; `_verify` waits for `ActiveProcesses == 0` (a job that does not drain is reported as `-pid`); `kill` closes the job handle last. `supervise` attaches first and reaps at the three exited-root sites (S2 stays killed=False and logs what the root left). It releases the job in a `finally`, so a hard kill of `run_suite.py` itself ends the tree (tested). Red light 16 failed / 182 passed; reruns 186 / 191 / 198; `test_run_suite.py` 198 passed (13 new tests). The job tests also pass nested under an outer supervisor's job (78/78, no fallback). Still open: POSIX E5 (a descendant that leaves the process group: report, then a pidfd kill) and the POSIX shape of class 1 (`reap` is a no-op there, so the group an exited root leaves behind is not ended). Measured 2026-11-03 (report `m1/orphan/orphan_m.md` in the session scratchpad): the three skip sites 6/6; a post-exit walk finds nothing behind a dead venv redirector; class 3 missed the grandchild 9/9; the spawn race left survivors in 16/20 trials. The job ended all three classes (20/20, 6/6, 6/6). Original item: **Owner-gated, kill path: orphan classes the `run_suite.py` tree kill still misses** (root already exited -> the tree kill was skipped on the stall and the exception path; POSIX `killpg` misses a descendant in its own session; Windows misses a grandchild whose parent died before the enumeration).

## 2026-11-02 xfail / skip retirement (plans/archive/xfail-skip-retirement.md)

- [ ] **Follow-up (slice 1 of `plans/retire-legacy-engine-option.md`, P13): `EditTextCommand`'s re-run redo leg is mock-only now.** `_redo` returns `None` ("re-run `model.edit_text`") only for an outcome of `None` or a minimal/mocked model; no real commit reaches it since the legacy engine option was retired. Candidate deletion, outside slice 1; needs a look at which mocked-model tests rely on it.
- [ ] **Follow-up (slice 2 of `plans/retire-legacy-engine-option.md`, step 15): is the tokenless CSS `edit_existing` path worth keeping?** With `TEXT_COMMIT_PREVIEW=legacy` retired, the path (`PreviewRenderer` interim frame, Apply without a plan token) is reachable only through an unwired `PDFView` or a test that clears the flag with `preview_levers.tokenless_view`; `PDFController.activate()` always turns the gate on, so no product path sets it. It still carries test subjects (`test_no_jump_editor_geometry.py` live-edit CSS mask pair, `test_text_commit_plan_preview_no_css.py` guards, the `finalize_policy` / `finalize_by_result` / `rebuild_action` tokenless legs, `test_text_commit_editor_mouse_gestures.py::gui_legacy`). Decide: keep as the editor's fallback for an unwired View, or delete the path and move those tests to the plan preview (the CSS mask tests lose their subject). Not started; owner decides.
- [ ] **Candidate (owner 2026-11-04, ruling O2: 「未來再新增功能處理」; not started): a feature to edit text on a page with real form widgets or in a signed document.** Since the legacy engine option was retired, the signed/widget hard reject is unconditional and no route edits such a page. For unsigned widget pages: measure whether Tier 0/1 (content-stream only, widgets untouched) can be admitted while the rebuild stays refused. For signed documents: refuse, or warn and ask for consent, since any edit invalidates the signature.
- [ ] **Product, TODO candidate — refusal reason masking on CFF Type0 pages.** On a page whose only font is a refused CFF Type0 (`type0_descendant_unsupported`), a latin-1 target surfaces `target_reconstruction_unverified` instead (`model/text_commit/inspect.py` CID leg swallows it into `NO_MATCH`; `pdf_text_edit._reconstruction_aware_reason` relabels). The user sees the wrong reason. Found during the 2026-11-02 probe; the characterization deliberately does not pin the literal code.

## 2026-10-24 True-text frontier loop (plans/true-text-frontier-loop.md)

- [ ] **Manifest keys do not carry the class: three F3 candidate rows of round 11 share keys with F30 `engine_active` rows** (multicolumn p0 s49 `#eq`, minimal-document p0 s7 `#grow`, inline-image p0 s0 `#eq`; round 10 had one). Harmless while candidate rows are never written; before any candidate write, make the key class-aware or have the writer refuse a key whose class differs. 2026-11-04: all three F30 rows are now `active` (multicolumn s49 since 11-02, minimal-document s7 and inline-image s0 since 11-04), and inline-image s0's key moved from `#eq` to `#grow`; re-check which keys still collide before any candidate write.
- [ ] **Optional: `_TrueTypeView.cmaps` reports a missing `cmap` table as `_U5` ("cannot be read")** (`test_scripts/true_text_acceptance_helpers.py:1462-1467`, the pdfkit Type0 program). A reason of its own would make the "leg unavailable" diagnosis accurate; rederive prints one fixed sentence today, so nothing else changes.
- [ ] **Brief v17 (round 13) carries these owner rulings (2026-11-02):** issue9552 (sha8 aef48dea) on the do-not-try list, reason `copy_repaired_on_open_saveIncr_impossible` (like issue5909_original); drop the fit11-talk p2 s4 / p2 s7 hints (`verification_failed` with the runner's `@rev` replacement); no new issue8844 hints while the `/PageMode` item below is open (every show fails structure). The product fix landed 2026-11-04 (item below), but the ban stays until a Grok batch proves the issue8844 structure phase passes with the fixed prelude.
- [ ] **F30 click activation (2026-11-02, owner: 「5 個檔案直接接上現有的 twin / issue1233 新做一個 MacRoman twin / 變長、變短的編輯也要測到 / 不用加 twin 真的存在的檢查」; uncommitted until the owner says).** 12 simple-font rows (pr4897, basicapi, bug1868759, issue1233, multicolumn, bug1946953) go `engine_active -> active` after the 11-02 real-UI run and the owner's hand run; 7 of them carry the proven grow/shrink edit (Tier 1); twins `v-guard-std14`, `simple_winansi_nopost`, `simple_symbolic_mac10`, `simple_type1_builtin`, new `simple_macroman`. Click-path loops now decode by the case's font kind. Plan: `plans/true-text-f30-click-activation.md`. Follow-ups: twins pin Tier 0 only (Tier 1 on these structures is proven by the real files, not in CI); the inline editor's preview clips overflowing text (UX); a two-line selection goes to the consented rebuild with a substitute font; 21 rows open one word on click. The 16 rows that passed only the model hit-test were UI-run 2026-11-04 (all 16 pass every phase, env + shipped): 12 went `active` with existing twins (artofwar p4 s0, bug1946953 s1/s3, inline-image, isartor 6-3-4, issue2770 s0-s2, minimal-document s7 `#grow`, verapdf 6-8-3-3, issue1127, fit11-talk p16 s10; uncommitted until the owner says); calrgb s0-s3 stay `engine_active`, DEFERRED (owner 2026-11-04): an unembedded Times-Roman with NO `/Encoding` has no twin kind (`v-guard-std14` is Helvetica `/WinAnsiEncoding`), and a new twin kind for a base-14 font without `/Encoding` is a separate decision (PITFALLS). Grow/shrink for those 12 (owner 2026-11-04, as 11-02): every show UI-run with both legs (env + shipped); all 12 now carry a Tier 1 edit, 4 `#grow` (inline-image, isartor 6-3-4, issue1127, minimal-document) and 8 `#shrink` (artofwar p4, bug1946953 s1/s3, issue2770 s0-s2, verapdf 6-8-3-3, fit11-talk p16); 6 grows are refused `growth_region_not_blank` (artofwar, bug1946953 s1/s3, issue2770 x3, fit11-talk: a rule, cell border, image or drawing right of the show), so no `simple_symbolic_mac10` row has a grow.
- [ ] **Optional: screen out files MuPDF repairs on open** (not ruled; the owner chose the do-not-try entry for issue9552). `scripts/screen_round_candidates.py` and the (cu) hint re-check never test `is_repaired` / `can_save_incrementally()`, so a file whose M2 `saveIncr` cannot run can be listed as an F30 positive (PITFALLS).
- [ ] **Low: rederive printed 11 MuPDF `zlib error: incorrect header check` lines on round 12 (none on round 11)**, not attributed to a case; 0 divergences. A per-case stderr capture would name the file.
- [ ] **FontFile3 / OpenType built-in encodings refuse `font_builtin_encoding_unproven` (I1 ceiling; no known row).** A simple font with no `/Encoding` and a `FontFile3` program has no reader; measure a real file before building one (T16-4X S11 Ceilings).
- [ ] **F30W hole: a symbolic TrueType WITH `/WinAnsiEncoding` (preistabelle's shape) is drawn through its built-in cmap but gets no G1′ check.** MuPDF's table order for that shape is unmeasured; measure it, then extend the gate (`plans/true-text-i1.md` §6.8).
- [ ] **Several `FontFile*` keys on one descriptor: MuPDF's precedence is unmeasured**; I1 refuses them (`unproven:several_programs`). Measure before admitting (`plans/true-text-i1.md` §6.9).
- [ ] **`UNMAPPABLE_REASON_EXEMPT_DETAILS` in `scripts/evidence_bundle.py` does not list `font_builtin_encoding_unproven`** (refuter 2 F8). No validator effect today because no bundle row carries the reason; add it, with its detail sentence, when the first batch at the I1 head does.
- [ ] **A lane agent left a drive-root copy of the lane (a robocopy made for the stage B1 churn runs because of MAX_PATH); it is outside the repo and the owner may delete it** (no path is recorded here).
- [ ] **After I1 lands, `ORACLE_OWNERS["assert_glyph_identity"]` and `DEFAULT_OWNERS[F30B/F30W/F30N/OUT]` in `scripts/evidence_rederive.py` still say "I1"** (a landed slice cannot own a false-safe, ruling Q2); the three `test_evidence_rederive` pins follow the owner's §7.3 answer.
- [ ] **Round 8 batch `20261030_1751_r2` processed; the pick method needs a product-probe screen before round 9, and brief v13 owes corrections (2026-10-30, owner: 「check if we're doing right when picking pdfs」; owner calls open).** Intake at affc7f4: validate ok (0 violations, 0 language warnings, redaction clean); rederive 73 rederived / 7 quarantined / 1 skipped, 0 divergences, every validated status equals the batch status; emit 27 rows (F30N 2 and F30B 1 engine_active) and 31 findings. The batch followed the brief: `by_status` probe_rejected 44, save_reopen_pass 27, insufficient_evidence 10; F2K stays open (3 positives probe_rejected on growth_zone/render/neighbours/glyph_identity, 6 negatives, 0 save_reopen_pass). The pick audit (read-only `prepare_plan` per located show on scratch copies, origin supplied, three independent Opus refuters re-ran the probes) found that the 25-file shortlist was built from census co-occurrence and a hand locate that never ran the production classifier: only 4 of the 7 F2K lineage ids reach `tj_kern_in_tier1_range` (gs815-pscript5 9/9, mkitfpdf-pdfkit 6/6 but every kern is 0.0, gs871-dvips 12/16 with one-glyph targets, bloomberg-nx 2/2 one CID); wpdf3 is dead under any replacement (source-side `encoding_failed`), pdfcreator-gs905 (rotated / non-uniform TRM, non-ASCII bytes) and quartz-pdfcontext (`untracked_advance`) are negatives only. Wrong-class rows: calrgb and issue14256 are non-embedded Standard-14 without /Encoding (F30N-shaped, not F30B); bug1671312_reduced and issue20489 are non-embedded non-Standard-14 TrueType (no F30 class); libreoffice-form is refused by the widget gate on its only page. Root causes: `n_font` dropped the `emb=y` test, the locate checked no `origin_reliable` / `trm_uniform_scale` / widget / printable-byte / `|K|>0` condition. Open: (1) done 2026-10-30 (owner: 「那改過去」): calrgb is counted as F30N at intake, F30B falls to `method_reproducible_single_family` (multicolumn x2 and minimal-document, all pdftex, all quarantined on `oracle_assert_glyph_identity` until I1) and F30N rises to 3 lineages / 3 families with its state unchanged; the second F30B source search found artofwar (c31a14e4, pdfFactory family, .link) and bug1946953 (e1b06150, Prawn, .link) besides the registered issue1350 (bea02a5e, direct): all three commit, reopen and pass the glyph-identity leg end to end on scratch copies; the two `.link` files need the owner's word and a sha-table registration (two rows, `test_v12_*` re-slice), and issue1350 needs another show than p0 s0 (Grok runner PNG-crop error); (2) brief v13: relabel the four rows, widen F30N ("/Encoding absent or WinAnsi/MacRoman/Standard", absent FontDescriptor = non-symbolic), state that the Type0 `(new) K` item is HEX, drop "seven producer lineages" as a reachability claim, restate F2K reproducibility (F2K is advance-unequal only; an equal-advance edit of that shape is F30), fix the drifted `plan.py` fence and `fonts.py` ladder line refs; (3) round-9 shortlist by a product-probe screen: census pre-filter, per-file and per-class quota (about 20 survivors), then `prepare_plan` both tiers (5-15 ms per show; probing every show of the 697 ok-font files would take 82-247 min; F2K-shape shows alone about 2 min), with `embedded`, `origin_reliable`, uniform TRM, no widgets or inline annots, printable ASCII target of two or more bytes, `|K|>0` and the growth-strip glyph-count leg as hard filters; (4) `test_v12_the_shortlist_is_exactly_the_rows_the_sha_table_gained_and_v11_stays_as_history` asserts `table[20:]` equals the v12 rows, so registering round-9 rows needs it re-sliced (`table[20:45]`); (5) a PITFALLS entry belongs to the commit that builds the screen; (6) bug1868759 neighbours moved 36 glyphs by 1.5e-5 pt and sank an F30W positive to insufficient_evidence (tolerance call). issue5509 can be dropped from the table at no F2K cost (all four shows `untracked_advance`).
  Update 2026-10-30: the owner extended the `.link` authorization to every family that needs a usable file (「同意延伸授權，讓每個家族都有可用的檔案」), so artofwar and bug1946953 may be registered with brief v13 / round 9 (two sha-table rows plus the `test_v12_*` re-slice); the files stay out of the repo.
- [ ] **Follow-up after I0b (plan D-2): unify acc `_trace_for`, rederive `_locate_trace`/`_locate_target` and `frame_prepare` into one locator** (V12 sub-range and V13 positional need the rederive form). Until then `test_trace_for_and_locate_trace_agree_on_the_historic_fourteen` pins the two as bit-identical on the whole-show historic rows.
- [ ] **R8-1 leftovers (2026-10-26):** a multi-show line in ONE font (colour split, or two same-style shows merged into one index run, e.g. `(To) Tj (tal) Tj`) still refuses as `no_source_match` in paragraph mode, and two shows in two fonts whose text the index merges into ONE run, or two font resources that report the same font name, are not seen by the font check (the check compares `EditableSpan.font`); a show-count signal from the source grouping (not the run `font` name) would cover both. Not owner-reported, not changed. The multi-font rule is paragraph-only by design (the view's remap is): run mode (S17 joined boxes) and the tier-funnel census keep HEAD's outcome. A save that loses the session (`SaveRecoveryError`) during the new save-first close branch turns the tab into a dead tab and discards the refused input with the editor (not pinned by a test).
- [ ] **Owner-visible decision (V16 gate):** the triage memo said `relative_path_required` and `slug_not_derived` apply at `brief_revision >= 3`; the code gates them at `>= 4` because at rev 3 rows #23 and #25-28 of batch 2116 would become validator rejections instead of measured rows. Needs the owner's yes (or a switch to `>= 3` plus re-validating 2116).
- [ ] **Product observation (V12 Q8):** on `r2-F3-bdb495e9-p0-s49-neg1` the product PREPARED a Tier 1 edit (and rederive's replay committed it) when asked to replace a whole item with a one-glyph string via a whole-show target. Engine works as designed for a whole-show target; the F3 negatives will systematically show it. No product change; keep in mind when reading F3 negatives.
- [ ] **Rederive: refuse when any `validator_rejected` case has kind control or canary** (pre-existing class gap found by the V11 refuter: `check_calibration` ignores violations, so a rejected R0 case still yields calibration "pass"). Tightening, gate on `brief_revision == 3`; 1114/1713/2116/1803 unaffected.
- [ ] **Validator: registered-but-unrun plan row** (`plan_row_unrun` unverifiable, gate on rev 3): 2116 row 21 (F30W isartor-6-5-3-t01-fail-a, runner `AttributeError`) left no trace.

## 2026-11-01 CI faster, zero-cost engineering (plans/CI-faster.md)

- [ ] **First CI run with `--parallel-lanes`: record the windows step time** against drill run 39912583129 (pure 1217 s + Qt 2130 s serial); the red timing-threshold items below may get worse under two processes.
- [ ] **Owner-gated: Qt-lane parallelism (`--jobs N`)**, pure-lane chunking, a docs-only path filter (skip-logic test first), `--durations` on the three slow text_commit Qt files (788 s). Details in plans/CI-faster.md.

## 2026-10-22 test-suite-never-hangs (plans/archive/test-suite-never-hangs.md) -- all phases landed, CI hang drill done 2026-10-23

- [ ] **Widen the modal guard's entry points** (S4-P2-08, noted 2026-10-23): `GUARDED_MODAL_CALLS` covers only `QMessageBox.exec/information/warning/critical/question`
  and `QDialog.exec`. Production code also reaches real modals through `QMessageBox.about`, `QInputDialog.getText/getMultiLineText`, `QColorDialog.getColor`,
  `QMenu.exec_` and the `exec_` aliases; the C++ statics run exec internally, so patching `QDialog.exec` from Python does not intercept them and an unpatched
  test reaching one still ends only by the runner's stall kill. Needs a spec change (not a quick edit of the tuple).

## 2026-10-21 w1b fix round -- found; all but the last fixed 2026-10-21

Found in the w1b /simplify review and in its fix round:


## 2026-10-08 True-text UI part 5 round 7 (origin patch, plan-mode chip retired, rotated-page grip move)

Fixed in round 7 (`plans/true-text-ui-part5.md` section 14, `docs/ARCHITECTURE.md` section 10.2,
`docs/PITFALLS.md`): the original text showing through next to a moved box (F1), the plan-mode in-box chip
(F2), and grip moves on `/Rotate` pages (ROT). Round 1 of the adversarial review (plan section 14, "Round 1
adversarial review") then found and fixed four defects in the F1/ROT work (REG-1, CS1, B1, RPU-2; items below).
Still open or owed:

- [ ] **S17-WMARK-UNDER follow-up (open):** a turned run inside a Form XObject (Acrobat-style watermark) is still erased by
  the redaction and the edit still refused; the repair reads the page's own content streams only. Needs the form's
  invocation matrix to tell turned text, plus a stream-by-stream pairing for forms. Not checked in the real GUI.
- [ ] **F15-2 follow-ups (open: (c) only):** (a) DONE round 16 decisions pass (D-OLD-MARKERS, owner: repair + message): a
  stale-marker textbox is re-resolved from its one htmlbox drawing (same centre, same angle, all the box holds, text
  verified against htmlbox's own layer); otherwise move/rotate/delete refuse with one zh-TW message. (b) DONE round 16 (F13-VF-2b): a grown box that covers page text
  between the old rect and the new words now refuses move/rotate/delete instead of erasing it (with the message since D-OLD-MARKERS). (c) A partial restyle (one line of a multi-line box) is
  not representable in the one-style payload: a later move/rotate redraws the whole box in the stored style.
- [ ] **F16-1 follow-up (open):** the guard cannot tell apart two characters htmlbox writes as the same code point; an
  Ext-B-only box over foreign page text is refused (no form identity without comparable characters); a lossy edit source
  the alignment cannot pin down (two emoji in one box, a span ending inside a lossy stretch) flags the marker and the
  next move/rotate refuses; editing the emoji run itself (font `NotoEmoji`, the htmlbox subset) raises `TextEditRefused`
  ("need font file or buffer") before any commit, so nothing changes (font resolution of the embedded emoji font; not in
  the marker sync).
- [ ] **F16-NAV-1 follow-ups (open):** (a) closed by F16-NAV-1a below. (b) A retargeted bookmark gets a whole-page
  `/Fit` view; a page-top `/XYZ` needs a rotation/CropBox/UserUnit-correct corner. (c) The panel shows -1 as the page of
  a URI bookmark and cannot open its link. (d) An outline whose two PyMuPDF walks disagree is rebuilt on a panel edit.
- [ ] **F16-NAV-1a follow-ups (open):** (1) the structure tree (`/StructTreeRoot` `/Pg`), `/Threads` beads and page `/AA`
  still reference a deleted page and keep its object and content in the saved file (tagged PDFs; needs a struct-tree
  prune). (2) An inline `/Names /Dests` tree is left alone. (3) The owner may prefer retargeting a dead name to the
  nearest surviving page (like bookmarks) over dropping it and its links.
- [ ] **F16-NAV-3 follow-ups (open):** (a) Insert pages from file: done in round 17 (S17-INSERT-NAV below). (b) A bookmark with a
  GoToR / Launch / JavaScript action keeps its title but loses the action when merged; `/OpenAction`, `/PageMode`,
  `/ViewerPreferences`, the structure tree and article beads are not carried. (c) The merged name tree is one flat leaf
  (valid, large for tens of thousands of names). (d) Not driven in the GUI by hand. (e) merging when the CURRENT document is encrypted: done in round 17 (S17-ENC-MERGE below).
- [ ] **S17-INSERT-NAV follow-ups (open):** (a) `insert_blank_page`, `delete_pages` and `move_page` leave `/PageLabels`
  indexed by position (labels slide off their pages); no owner decision yet. (b) The source's bookmarks are appended at
  the end of the outline, not at the insert position. (c) A document whose name tree is unreadable gets no imported
  names (named links become explicit). (d) Not driven in the GUI by hand.
- [ ] **F17-COH-5 (round 17, OWNER DECISION NEEDED, code not changed): the toolbar 「顯示/隱藏註解」 toggle writes a hidden flag into the
  live document, outside the undo / dirty / thumbnail pipeline, and the next unrelated save persists it.**
  `AnnotationTool.toggle_annotations_visibility` sets/clears `PDF_ANNOT_IS_HIDDEN` on every Text/FreeText annotation of the
  live document (and `update()`s it); the controller only re-renders. Measured (record repro/round17_F17_COH_5.md): after
  Hide the session is NOT dirty, `can_undo()` is False, the file-source thumbnail keeps the annotation (48.05 vs 10.84
  fresh) while view and print hide it (11.08), and an unrelated edit + Ctrl+S writes flags 6 (HIDDEN|PRINT) into the file
  (page darkness 47.86 -> 11.08). The toolbar checkbox is one QAction for all tabs while the flags are per document.
  Intent is undocumented (FEATURES.md only says 'visibility toggle behavior'; the only test checks the flag bits; no decision
  covers it). Same-class audit: every other `AnnotationTool` write the controller performs goes through a `SnapshotCommand`
  (`_record_annotation_mutation` and the `add_*` methods); the watermark mutators recorded no command either (they do since
  12-26: `model/watermark_history.py`, one `WatermarkCommand` per change) but keep a
  per-session modified flag in the tool (`has_unsaved_changes`), which the toggle lacks. Options: (A) a view-only
  preference, never written to the file (per-session state; hide at render time or restore the flags around every
  save/print/export; open sub-questions: which annotation kinds hide (today only Text/FreeText), whether print, the
  clipboard snapshot and thumbnails follow, per-tab checkbox state); (B) an undoable document edit (one `SnapshotCommand`
  over the affected pages, dirty, `_invalidate_thumbnails`, checkbox derived from the active document's flags on tab
  change/undo/redo); (C) the watermark pattern: written and dirty (tool-owned modified flag, thumbnails invalidated) but
  not undoable. Nothing is implemented; do not guess.
- [ ] **F17-COL follow-ups (open):** (a) owner question: a cross-page move still turns a gray / CMYK / spot / ICC colour into
  the destination text box's RGB colour (the box is RGB-only; its later move/rotate redraws it from its stored RGB style).
  Accept and document, or refuse non-RGB colour too? (b) A rebuild still drops non-OC marked content (`/MCID` structure,
  `/Artifact`, `/ActualText`): the rewritten run leaves the structure tree, as before (an MCID cannot be reused). (c) An
  invisible-text edit now commits invisibly: after the consent nothing visible changes (consider a notice). (d) A paragraph
  edit whose runs draw the same RGB colour from different colour spaces (`0 g` beside `0 0 0 rg`) refuses, because the one
  writer colour cannot be mapped back (edit run by run instead). (e) DeviceGray black (most Office text) is not "plain": every
  such rebuild goes through the wrapper and, on a page that mixes gray and RGB text, through the scratch tagging (one page
  copy + one extraction per rebuild). Not eyeballed in the GUI.
- [ ] **Paste image as an image object (owner, future feature, S17-PASTE-NOTICE):** a pasted image is dropped (with a status-bar
  notice) and leaves its surrounding spaces; offer pasting an image from the clipboard as a PDF image object instead.
- [ ] **F16-PASTE-2 follow-up (owner, optional):** the edit-existing consent dialog still names only the
  missing-font reason for a TYPED placeholder (the rebuild is refused after the consent).
- [ ] **F16-PASTE-1 follow-up (open, not measured on a real clipboard):** a real Windows CF_UNICODETEXT is
  NUL-terminated, so an embedded NUL may never reach the editor from a copy; only the injected-QMimeData repro showed
  it. Private-use characters in a new text box are drawn blank and read back as NUL in the text layer (accepted for
  consented rebuilds, OD-UNI1-COMMIT; not sanitized here).
- [ ] **F15-1 follow-up (optional UX):** keep the object selection across a pure zoom by re-resolving it and redrawing the
  overlay after `initialize_continuous_placeholders` (the document did not change), instead of dropping it.
- [ ] **GATE16-1 follow-ups (open):** (a) CLOSED by GATE16-1a (round 17): the five script modules call `logging.disable` only under `if __name__ == "__main__"`, `conftest.py` has an autouse `_logging_enabled` fixture, and `test_pymupdf_flag_hygiene.py` guards the source; see PITFALLS GATE16-1a. (b) CLOSED by GATE16-1b (round 17; test isolation only, no product change): the I-beam `[0]` cases of
  `test_text_commit_editor_mouse_gestures.py` failed only after `test_multi_tab_plan.py` because the `mvc` fixture teardown's
  `view.close()` was vetoed by the test's own simulated running job (monkeypatch still active) and the surviving visible
  `PDFView` took every offscreen `QTest.mouseMove` of the next test (the offscreen platform hands a move to the first
  exposed window that holds the point). `mvc` / `mvc_legacy` now tear down with `dispose_pdf_view` (hide + `deleteLater`),
  and an autouse `_no_stray_gui_state` guard in `test_multi_tab_plan.py` fails any test that leaves a visible `PDFView` or an
  override cursor (it also caught both `test_mt2_*` close tests). See PITFALLS GATE16-1b. (c) not corrected by GATE16-1:
  the `"blocks"` extraction option and `clip=` plain-text selection of upside-down text (overlap still met). (d) found by
  GATE16-1b, not fixed (product code): `ThumbnailCoordinator._worker_finished` posts `QTimer.singleShot(0, lambda ...)` and
  `_thread_finished` calls `thread.wait(1000)` on a child `QThread`; a view destroyed before that timer fires raises
  "Internal C++ object (QThread) already deleted" (seen in `test_multi_tab_plan.py` `test_13` .. `test_16` before
  `dispose_pdf_view` pumped the loop). GATE15-3 class through a timer; the app destroys its view only at exit. Fix would be a
  bound `@Slot` carrying the token, or a `shiboken6.isValid(thread)` guard, as for the render coordinator.
- [ ] **F15-G1-UU (remaining half, open, pre-existing): PyMuPDF's other Shape-based writers ignore `/UserUnit`.**
  `insert_textbox` and `draw_rect` still draw at 2x on a `/UserUnit 2` page (`draw_rect(10,10,50,50)` lands at
  (9,0,91,51)); no product code calls them today (the AST guard also forbids a raw `insert_textbox`), so add them to
  `transforms.py` next to `insert_text_page_space` if one is ever needed. `insert_htmlbox` is right on an unrotated
  `/UserUnit` page. (The `AnnotationTool` half is fixed: F15-G1-UU-ANNOT below.)
- [ ] **F16-RTL-RESIDUAL (found in the F15-RTL-ORDER fix, open):** (1) Tier 0 has no operand reordering, so Hebrew/Arabic edits
  always take the consented legacy rebuild (`_tier0_target_from_resolve` returns None); (2) table-cell rules (a)/(a2) and
  `_merge_same_baseline_units` order cells by x, so an RTL table row is not cut into cells and a split RTL line merges in
  x order [fixed in round 17 (F16-RTL-CELLS): a line with RTL letters is cut by the gap between VISUAL neighbours, a block's
  reading direction is its first strong character (XOR upside-down), and the cells of a Hebrew row come out right cell first;
  see PITFALLS F16-RTL-CELLS]; (3) [fixed by F16-COPY-2: browse-selection clipping now follows each run's reading direction]; (4) mirrored brackets in mixed text are whatever MuPDF reports; (5) [fixed by D-RTL-GROW: a rebuilt RTL word keeps its right edge and grows left].
  (6) open: a Hebrew word can still be indexed as two runs (`עול` + `ם`) when a trailing-space glyph box overlaps its final
  letter and sorts between them in `_parse_runs_from_raw_line`, so the paragraph text shows a space inside the word.
- [ ] **F14-VF4-WRAP-REFLOW (reflow part open; the hyphen part is settled, see D-HYPHEN-WRAP below):** instead of
  shrinking or refusing a word that outgrows its slot in a paragraph, reflow the rest of the line / paragraph. Planned in
  `plans/paragraph-reflow.md` (owner answers recorded; build after the adversarial loop converges); shrink / refuse stays
  in code until then.
- [ ] **F13-VF-4d (open): quarter-turn multi-column wraps have no cross-axis wrap floor** (the `_wrap_floor` analogue); the
  overprint guard refuses them when they would land on untouched text. A cross-page move's destination (a fresh
  `add_textbox`) is not overprint-guarded either: it is a new text box, placed where the user dropped it.
- [ ] **Retire the non-plan composing chip (owner decision; option a1).** Outside plan mode (every add_text
  box, legacy edit_text) the composing chip is the ONLY preedit echo, so it stays: `LiveTextStrip` is hidden
  for non-plan editors and `_paint_composing_frame` bypasses the native paint. Option a1: show the strip for
  add_text/legacy editors for the editor's whole life (the IME anchor then does not jump between box and strip),
  then delete the chip (`_composing_chip_parts`, `elide_composing_parts`, `_fit_edge`, the composing-chip tests).
  Not done without the owner's decision.
- [ ] **A moved add_text box paints a stale frozen snapshot of the old spot's page pixels** (`diag_f1` section 4:
  ink 965 from the old spot against 545 actually under the new spot). Not F1 (there is nothing to hide at the
  origin of a new box; the origin patch is never created for add_text), but stale page pixels show inside the
  moved box.
- [ ] **Cross-page move between pages with different `/Rotate` keeps the origin rotation** (ROT residual: the
  proxy keeps `_editing_rotation` of the page it was opened on).
- [ ] **Dead `_drag_pending` mouse-move branch in `PDFView` is untouched** (see the dead-code item below). Round
  7 only made it call the fixed `_clamp_editor_pos_to_page` and page-resolve helpers; delete it together with
  the pending-release branch.
- [ ] **The `無法套用`/`組字中` badge is now the only in-box signal in plan mode and is clipped in narrow
  editors** (about 80 px wide at 100 % on `ecc-dwg.pdf`; reworded in the round 4 item below). The strip and the
  bar reason label are the readable signals.
- [ ] **Moved rebuild re-wraps the run onto two lines (review S2, not confirmed pre-existing).** After a grip
  move plus rebuild-consent apply on the synthetic one-line Helvetica fixture, the rebuilt text comes back
  narrower and on two lines, at rotation 0 too (round 7 did not touch that path, so it is probably older, but
  nobody checked on HEAD). `test_a_rotated_grip_move_lands_where_the_box_was_dropped_and_survives_save_reopen`
  therefore compares only the first-line top-left of the ink in the unrotated frame. A line becoming two breaks
  the pdf-text-fidelity standard (visual consistency before/after); confirm on a clean base and fix.
- [ ] **The origin patch margin (1 pt, at least 1 scene px, plus up to 1 px of outward snap: 1-2 pt per side at 100 %, 2-4 pt at 50 %) can hide neighbouring vector content while the box
  is away** (review S4): a table rule, underline or strike line, or a tight-leading neighbour line inside that band around
  the span bbox disappears at the origin until commit or cancel (HDZ-1: the gate now measures the whole painted
  band at every DPR/zoom, so such a neighbour SKIPS the patch instead of being erased silently). Without the margin the CJK corpus showed glyph
  slivers outside the source span bbox (1 px at 100 %, up to 2 px at 214 %); `F1_red_margin0` pins the margin.
- [ ] **Proper background reconstruction for the origin patch (RPU-2).** The patch is one flat ring-mean colour,
  so it is only drawn when the 3 px ring around the source span is uniform (at most 5 % of the ring pixels more
  than 48 (summed r+g+b) from the ring mean; measured: white synthetic 0.00, ecc-dwg CJK run 0.003 at 100 % and
  0.004 at 214 %, 1 pt black/white stripes 1.00). On hatching, dense rules or an image the patch is skipped
  (debug log) and the source text stays visible beside the moved box until commit or cancel. Missing: rebuild the
  hidden background (inpaint from the ring, or re-render the page with the run removed) so those pages hide the
  source too.
- [ ] **A ruled line (or sparse hatch) crossing the span stays under the uniformity gate and is wiped by the flat
  patch (blind spot of the RPU-2 ring test).** The 3 px ring touches such a line only at its two ends, so
  `ring_nonuniform_pct` stays under 0.05 and the flat ring-mean patch erases the line inside the span while the
  box is away (it comes back on commit or cancel). Needs a test of the span interior, or the background
  reconstruction above. Not measured on the corpus.
- [ ] **Origin-patch build still scales with span area in its other helpers (PERF-1 residual).** The ring
  uniformity check is now O(perimeter) (< 1 ms), but `_build_background_matched_mask` still runs
  `_qimage_ring_mean_rgb` (full-outer-rect numpy mask), `_mask_leak_ratio` and `_qimage_mean_rgb` on the flat
  patch: about 55 + 80 + 40 ms on a 4320x1776 px paragraph span (zoom 4 / DPR 2), so the first grip-drag frame of
  a very large paragraph still exceeds a 50 ms budget. Shared with the editor-open path; band-based ring mean and
  skipping the leak/mean passes on a freshly flat-filled patch would remove it. Not measured end to end.
- [ ] **FS-4 follow-up (Windows only): install saves with `ReplaceFileW` (owner decision, round 6).** The owner kept the atomic `os.replace` install (hard links keep the old content, named streams such as `Zone.Identifier` are dropped; documented in PITFALLS PERS-2). Follow-up: on Windows/NTFS use `ReplaceFileW` via ctypes in `_install_stage_over_open_file` and the same-class sites (`_atomic_full_save` secure branch, `pdf_optimizer.save_optimized_copy_from_snapshot`) to keep named streams, ACL and attributes and to allow a hidden staging file; classify `ERROR_UNABLE_TO_MOVE_REPLACEMENT(_2)` / `ERROR_UNABLE_TO_REMOVE_REPLACED` so the recovery rebind stays correct; fall back to `os.replace` elsewhere. Hard links still lose the edit with `ReplaceFileW`. Also: a crash-leftover sweep of `.<12 hex>.(tmp|install|opt).pdf` siblings must be age-gated and pattern-restricted so it never deletes another instance's in-flight save.
- [ ] **Accepted limitation (OD-UNI1-COMMIT): text committed that way has a WRONG text layer -- copy/paste, search, screen readers and the app's own index return other characters.** PyMuPDF 1.27 htmlbox cuts non-BMP code points to 16 bits (U+1F600 -> U+1F60, U+1F44D -> U+1F44; CJK Ext-B drawn through EXTB-SUBSET too: U+20B9F -> U+20B9, U+20000 -> U+2000, a space) and maps conjunct/ligature glyphs to their glyph id read as a code point (`हिन्दी` -> `ह` U+0259 U+010F `दी`; `ક્ષત્રિય` -> `óú` + `િય`; `لا` -> U+01BE U+0006). Re-opening the editor on such a line later shows the wrong characters too (the index is rebuilt from extraction), and editing them again would commit those. A real fix needs a correct ToUnicode (or ActualText) for the inserted glyphs; candidates, none verified: (a) after the insert, rewrite the inserted font's /ToUnicode CMap from the shaping result (glyph id -> the source cluster's code points, UTF-16 surrogate pairs, one-to-many entries) -- htmlbox does not expose the cluster map, so this needs our own shaping pass (HarfBuzz / uharfbuzz, a new dependency) over the same font; (b) probably the cheapest: wrap the htmlbox insert (its XObject `Do` in the page content) in a marked-content `/Span << /ActualText <FEFF...> >> BDC ... EMC` carrying the requested text (UTF-16BE) -- probed: PyMuPDF 1.27 extraction returns U+1F600 intact through ActualText (Acrobat honours it too); open: one ActualText for a wrapped multi-line insert gives coarse per-character geometry for search highlights and selection, and the tiered engine / Tier 0 must not later patch inside such a span; (c) an upstream MuPDF fix for story/htmlbox ToUnicode (non-BMP and clusters) plus a PyMuPDF minor bump (the pin is single-minor); (d) insert through our own Type0 / Identity-H font with a complete ToUnicode (same shaping need as (a)).
- [ ] **F11-UNI-1 option D (not started): keep an untouched identity-less glyph through a rebuild by replaying the original run around the edit** (copy the source show / glyph codes of the untouched part instead of re-typesetting it through htmlbox, so U+FFFD / PUA / C1 glyphs stay exactly as drawn and the decision-C dialog line is no longer needed for them). Larger engine work across the rebuild insert and verification; picking it up needs a `plans/` file (goal, modules, steps, decisions) first.
- [ ] **F10-UNI-1 siblings, not fixed (no consent/SUCCESS flow): `insert_text(helv)` still writes `·` for non-CJK, non-Latin-1 text in OCR `apply_ocr_spans` (`_pick_ocr_font`), watermark text (`resolve_watermark_font`) and tiny-canvas `_insert_tiny_plain_text`.** htmlbox cannot do the invisible `render_mode=3` OCR layer and no built-in `insert_text` font covers Arabic/Thai (`china-ts` drops them), so each needs its own design (bundled Unicode font file or htmlbox with opacity).
- [ ] **Owner real-app re-acceptance (round 7).** On a copy of `ecc-dwg.pdf`: (1) S17a: grip-move an existing
  text, no second 備 at the old spot, also after typing 點 first, at 100 % and 214 %; include a run that touches a
  table rule (patch margin); (2) plan-mode IME shows no chip, only the strip preedit and the badge; (3) a grip
  move on a 90/270 `/Rotate` page lands where it was dropped and the apply uses the new place; (4) the
  committed move and Escape both remove the patch; (5) a short run next to another run on the same baseline: the
  neighbour stays visible while the short one is away; (6) on a hatched or picture background the source text
  stays visible beside the moved box (no flat block), and drags back to the exact spot leave Apply enabled;
  (7) Ctrl+S or a zoom change in the middle of a grip drag applies the move where the box is. The offscreen S17a
  manual run is a gate-step item, not a substitute for the owner's run.
- [ ] **Intentionally changed existing tests (round 7, need owner/main-session sign-off):**
  `test_text_commit_editor_mouse_gestures.py::test_move_grip_drag_moves_the_editor` (rewritten: 4 rotations, both
  axes, the 90 degree special case and the rotation guards removed; fixture refactor `_gui_session` /
  `_write_page(gray, pages)`; `_open_ecc_run_at` merged into `_open_ecc_run`);
  `test_text_editing_gui_regressions.py::test_finalize_text_edit_removes_mask_item` (also seeds and asserts the
  origin patch);
  `test_text_commit_plan_preview_no_css.py`: module docstring,
  `test_pending_paints_frozen_frame_badge_and_chip` -> `..._frame_and_badge`,
  `test_verified_raster_paints_without_badge_then_stays_as_last_frame` (chip-text assert removed),
  `test_composing_chip_paints_the_elided_parts_...` (now plan_mode False with `_regenerate_preview()` and a
  `_mutated_preview_is_valid` assert), `test_refused_preview_paints_the_typed_text_chip_and_a_refusal_badge` ->
  `test_refused_preview_paints_the_refusal_badge_over_the_base`;
  `test_text_commit_finalize_policy.py::test_a_preedit_is_visible_in_the_editor_paint` (chip-text assert replaced
  by the live-strip `preedit_area()` check);
  `test_text_commit_real_ime_round4.py` (two names/docstrings, one rename to `..._repaints_the_refusal_badge`);
  `test_text_commit_live_text_strip.py` (one comment). Round 1 review fixes changed more on purpose:
  mouse_gestures `test_cross_page_grip_move_keeps_the_origin_page_covered` and
  `test_grip_move_leaves_no_source_glyph_or_sliver_on_the_owner_run[100%|214%]` now expect the span-based aligned
  cover via `_expected_origin_cover(view)` instead of widget rect + margin; `test_text_editing_gui_regressions.py`
  fake views set `_editing_origin_span_scene_rect` (patch expected = span + margin) and gained a "no span -> no
  patch" case; the mouse_gestures fixtures gained `gui_neighbour` and `gui_stripes`, and `_write_page` the
  `neighbour` / `stripes` options. Review S5/S6 added `test_grip_moves_an_add_text_box_on_a_rotated_page_by_the_drag`
  and merged `_open_ecc_run_at`. `test_text_commit_editor_mouse_gestures.py`,
  `test_text_commit_live_text_strip.py` and `test_text_commit_real_ime_round4.py` are untracked round 6 files
  with no git baseline: the review compared test names against the round 6 gate log, not bodies.

## 2026-10-07 True-text UI part 5 round 6 (live strip, in-box caret, save size) -- found, not fixed

Fixed in round 6 (`plans/true-text-ui-part5.md` section 13, `docs/ARCHITECTURE.md` sections 2.1 and 10.2,
`docs/PITFALLS.md`): no caret/selection/legible text in plan-preview mode (live text strip), a click with jitter
inside the open editor moving the box and refusing unchanged text (in-box mouse is caret/selection, explicit
move grip), and a 222 KB file saved as 5.9 MB after rebuild + Ctrl+Z (save-time pruning, font compaction).

- [ ] **Owner real-app re-acceptance (round 6), real Windows IME, on a copy of `ecc-dwg.pdf`.** Offscreen tests
  cannot prove: (1) the candidate window opens at the strip caret and the preedit looks right; (2) pressing in
  the box or the strip WHILE COMPOSING commits the composition at the OLD caret, not the clicked one (Qt does not
  promise the `commitString` event arrives before `commit()`/`reset()` returns; the helper is
  `commit_ime_composition` in `view/text_live_strip.py`, tests only use a spy input method); (3) a Shift-click
  while composing followed by the next IME keystroke does not delete the new selection (`QWidgetTextControl`
  removes the selection on the next IME input); (4) the hover cursor over the open box is an I-beam (offscreen
  Qt shows one by itself, the Windows window showed a hand); (5) the saved file after rebuild + Ctrl+Z + Ctrl+S is
  about the original size.
  2026-10-26 owner run: (1) passed (candidate window at the box, preedit legible); (2)-(5) were not exercised in that run (the page click while composing was cancelled by the editor, so the old-caret commit case is still unproven).
- [ ] **P4: rebuilt text is re-editable only as fragments.** Hover/click on rebuilt text highlights a fragment
  (e.g. 「I…」). The rebuilt line is one `TJ` inside a nested form XObject (`/fzFrm0` -> `/fullpage`, xref 119 ->
  118 on the `ecc-dwg.pdf` copy); the block parser splits it into 4 runs at latin/CJK kind changes
  (`model/text_block_parsing.py:448-451`) and `SourceRunResolver.page_groups` finds no group for it (71 groups
  against 74). Making it one run is resolver scope (form-XObject source runs). Every further edit of rebuilt text
  therefore tends to need another rebuild and another font copy.
- [ ] **Subset the rebuild font (`kaiu.ttf` and the other whole `@font-face` fonts).** The precondition this item waited
  for is RESOLVED: `fontTools` is a pinned core requirement since EXTB-SUBSET (round 11; `requirements.txt`,
  `pyproject.toml`, `constraints-ci.txt`), which subsets only the CJK Ext-B fonts. Subsetting the other rebuild fonts
  is still not started and needs its own decision. Round 6 is compress-only (`model/font_stream_compaction.py`): a kept `kaiu.ttf` rebuild still adds about
  2.9 MB compressed per surviving copy (the CMap about 96 KB). `doc.subset_fonts()` is NOT an option: it rewrote
  original fonts 8 and 67 (40,726 -> 214,442 and 46,798 -> 177,698 bytes). Subsetting also removes glyphs later
  true-text edits of rebuilt text may need.
- [ ] **Raster-aligned in-box caret.** Needs per-glyph geometry of the NEW text (`PlanPreviewRenderer.render`
  holds `interpret_page(page)`; `replay/glyph_boxes.py:predict_glyphs`) carried in `PlanPreviewResult` through
  `_consume_plan_preview` to the view (DTO change across Model/Controller/View). Pending or refused text has no
  raster at all, so the strip stays for those states.
- [ ] **Known `garbage=0` sites left on purpose:** `capture_worker_snapshot_bytes` (every search/OCR/print
  snapshot; `garbage=1` was not measured per render revision), `ToolManager.build_print_snapshot` (temporary print
  input) and `save_external_document`; whole-document undo snapshots (`tobytes(garbage=0)`, memory only).
- [ ] **Orphans persisted by an earlier incremental save stay in the file** (they sit below
  `persisted_xref_length`, so the 64 KiB fallback does not see them) until a full or secure save. A modified
  base-file object that became unreachable is still written by a true incremental save (never nulled live: PyMuPDF
  `InsertedImages` cache, see PITFALLS).
- [ ] **Dead code: the first-click pending-drag branch** (`_pending_text_info` is only ever set to None; the
  old pending-release caret branch in `_mouse_release` is unreachable). Kept because
  `test_text_edit_manager_foundation.py` resets the attribute; delete both together. The mouse-move twin
  (`_drag_pending` in `PDFView._mouse_move`, also dead) is still there; round 7 only made it call the fixed
  clamp and page-resolve helpers.
- [ ] **Perf nit:** each keystroke triggers 2-3 `inputMethod().update()` calls (strip `anchor_changed` per
  refresh plus `_position_text_action_bar`) and `setCursor` runs on every mouse move; coalesce to one call per
  event-loop turn if profiling shows it.
- [ ] **`_ACTIVE_SCOPES` in `model/font_stream_compaction.py` is keyed by `id(doc)`.** A document closed inside
  an open scope whose id is reused would look scoped; no current path does this. Use a `WeakKeyDictionary` if
  `fitz.Document` supports weakrefs.
- [ ] **Intentionally changed existing tests (round 6, need owner/main-session sign-off):**
  `test_small_drag_can_activate_editor_move` (replaced by two tests),
  `test_multi_tab_plan.py::test_19ac_inline_existing_text_cross_page_move_roundtrips_via_document_undo_redo`
  (now drags the move grip), and the probe points of `test_hover_inside_open_editor_shows_ibeam` /
  `test_a_press_on_the_bar_or_outside_the_box_keeps_the_composition` (taller two-row bar).
- [ ] **Not measured:** the first-click delay (about 5 s busy cursor on the first click after opening); out of
  scope of round 6.
- [ ] **Test scripts that pytest does not collect** (`test_unified_undo.py`, `test_drag_move.py`) fail in
  steps unrelated to round 6 when run as scripts (tiered engine refuses without `allow_rebuild`; model-level
  move A/B); reproduced on a HEAD tree. Decide whether to port them to pytest or delete them.
- [ ] **`.venv` lacks `setuptools`**, so `test_security_packaging::test_built_wheel_and_sdist_exclude_dev_trees`
  fails with `ModuleNotFoundError` (environment, not code; CI installs it from `constraints-ci.txt`).
- [ ] **`mypy model/ utils/` is still blocked locally** by the machine's application-control policy; round 6
  used the pure-python mypy substitute (58 files, no issues). CI must confirm the real command.

## 2026-10-07 Page-snapshot restore (part 5 round 5) -- found, not fixed

Fixed: page snapshots are page-object-graph snapshots restored in place by xref (`model/page_snapshot.py`,
`docs/ARCHITECTURE.md`, `docs/PITFALLS.md`); undo of a rebuild keeps the page's layer bindings. Still open:

- [ ] **Remap page-graph snapshots across a renumbering save instead of refusing.** After a secure
  (`garbage >= 2`) serialization of the live document (`xref_epoch` bumped), undo/redo of a rebuild or an
  added textbox is refused with zero mutation. A parallel graph walk at save time could remap the snapshot's
  xrefs so the history survives the save. Printing no longer triggers this (DS-1: the secure print prune runs on a clone);
  only saves do.
- [ ] **Owner re-acceptance (round 5), real app.** On a copy of `ecc-dwg.pdf`: rebuild a missing glyph, undo,
  then reorder glyphs already present: it must commit (no 「圖層結構不支援原位修改」); F2 with an un-applied
  input must toast. Offscreen tests prove the model and the notice, not the real IME.
- [ ] **Epoch bump only after a successful serialization** (`_note_live_doc_serialized`). A `garbage >= 2`
  save that renumbers the live doc and then raises would leave the epoch stale; restore gates (page xref,
  `xref_length`, `/Parent`, stream type) are the only backstop. Low probability.
- [ ] **Epoch is bumped for every secure save even when `garbage=4` renumbered nothing**, so some
  rebuild/textbox undo refusals after a secure save are unnecessary (covered by the remap item above).
- [ ] **Files saved earlier by the owner after a rebuild undo/redo or a failed legacy edit keep the damage**
  of the old `insert_pdf` restore (lost `/VP`, `/StructParents`, struct `/Pg`, TOC destinations, Popups,
  orphan OCG copies in `garbage=0` saves). Not repairable retroactively; use the original file.
- [ ] **Unverified on real corpus files:** forced rollback of a failing legacy edit, rotated pages through
  rebuild/textbox undo/redo, pages sharing an indirect `/Resources` dict (an in-place restore reverts
  shared objects changed outside history after capture).
- [ ] **`mypy model/ utils/` could not run locally in round 5** (venv mypy native module blocked by the
  machine's application-control policy: "DLL load failed while importing base64"). A pure-python mypy 1.17.1
  substitute passed (56 files); CI must confirm the real command.
- [x] **`render_page_pixmap` overlay path still calls `insert_pdf` on the live doc** (`model/tools/manager.py`),
  which rewrites the live annotations' `/P` order (key value intact). Pre-existing, out of scope of the
  snapshot fix. **Fixed 2026-12-01 (B7 drafts 1a, flag off):** the render overlay, the print overlay and
  `export_pages` graft from `doc_bytes.isolated_copy`; the plain print route saves with `no_new_id=1`. The live
  handle's objects, trailer and dirty flag stay unchanged (`test_live_handle_isolation.py`, plain + repaired AES-256).
- [ ] **Grafted copies carry widgets without `/P` (owner decision, found 2026-12-01 in B7 drafts 1a).** `insert_pdf`
  never writes `/P` on the annotations it grafts, from any source (measured 1.27.1), so the exported PDF and the
  overlay print input have widgets with no `/P` (the live document is no longer affected). Pinned as absent in
  `test_live_handle_isolation.py::_assert_grafted_widget`; restoring it (set each grafted annotation's `/P` to its
  new page) changes exported file content, so it waits for the owner.
- [x] **Pages grafted from a password-protected PDF may reach the temp dir unencrypted (found 2026-12-09 by the
  Carbon review of the 6b design). DONE for snapshots (B7 step 7, D64; `test_session_encrypted_taint.py`); a file the
  user saves such a document to is still unencrypted, as before.** `insert_pages_from_file` / merge accept
  an encrypted source with its password (`_guard_foreign_doc`) and set no mark on the session (the secure latch is
  not set there), so the next ordinary snapshot of that plain document goes through the model temp dir
  (`serialize_doc`'s default file sink) with the grafted pages decrypted, against the owner rule (11-28) that
  encrypted content never reaches disk unencrypted. Proposed fix (6b design 2.4): a session taint
  `holds_encrypted_content` (taint LANDED in 6b step iii, D47: set at open, transfer, insert, merge; never cleared) set by every graft whose source is encrypted, and every snapshot of a tainted session
  `in_memory=True`. First a red test: graft from an AES-256 fixture, take a snapshot, scan the temp dir for a
  plaintext canary.
- [x] **Readers still rewrite the live trailer `/ID` (B7 drafts 1b, found by review r1 of 1a, 2026-12-01).** Measured:
  `compose_merged_document` with a "current" source (`_capture_doc_snapshot`, plain), `build_pdf_audit_report` (plain +
  AES), `capture_optimize_source` and `save_optimized_copy` (AES) change the second `/ID` string of the live handle
  (objects and dirty flag unchanged). **Fixed 2026-12-02 (B7 drafts 1b, flag off):** merge "current" grafts from
  `doc_bytes.isolated_copy`; the optimizer's size / working-doc / audit / capture reads decrypt a private copy
  (`pdf_optimizer._isolated_plain_bytes`), never the live handle. Purity matrix READERS (13 readers x plain + repaired
  AES) and an AST guard on decrypting serializers in `test_live_handle_isolation.py`; red 18 on 6c21e7e8, green 55.
- [x] **Watermarked pages pay a full-document serialization per overlay render / thumbnail (B7 drafts 1a cost, owner U).**
  `isolated_copy` runs per page: review r1 measured 0.8 -> 43.6 ms per page on a 36 MB / 300-page file (thumbnail fill
  ~0.2 s -> ~13 s on the GUI thread), ~90 ms per page on the 46 MB fixture. **Fixed 2026-12-02 (B7 drafts 1b):**
  `PDFModel.cached_isolated_copy` keeps one in-memory copy per (handle id, handle generation, content_revision,
  write-gate admissions), shared by overlay renders and the overlay print; closed on key change, handle retirement and
  `close`. 5 watermarked renders on the 46 MB fixture through the synchronous `render_page_pixmap` route
  (`PDFModel.get_page_pixmap`): 546 ms / 5 serializations -> 195 ms / 1. The main view's watermarked pages do NOT take
  that route: they render in the render process from `capture_worker_snapshot_bytes` -> `_decrypted_snapshot_bytes`
  (the controller caches those bytes per render revision). Since 1b review r1 (S3) that capture decrypts an
  `isolated_copy` on every branch: 59 -> ~128 ms per capture on the 46 MB plain fixture, once per render revision
  (`tmp/b7_1b_r1_worker_timing.py`, untracked; output identical but for free-entry generation numbers).
- [ ] **Write-path snapshots still rewrite the live trailer `/ID` (B7 drafts 1b review r1, 2026-12-02).**
  `_capture_doc_snapshot` (SnapshotCommand before/after around a write) and `_roundtrip_live_doc` serialize the live
  handle without `no_new_id`; reviewed exemptions in `test_live_handle_isolation.py::EXEMPT_SERIALIZERS`. A "before"
  capture of a write that is then refused leaves the live `/ID` changed with nothing written. Switching to
  `no_new_id=1` changes the undo snapshot bytes (dedup, size accounting): a design item for step 3 (owned frozen
  revision bytes), not done in 1b.
  12-03 (B7 drafts 3): vector commits no longer capture from the live handle (private draft, `no_new_id=1`, one
  swap); every other SnapshotCommand writer still does. Open for those writers.
- [x] **B7 drafts 3 (D23-D26): vector commits write a private RAM draft published by one swap (2026-12-03, flag off, WSL PyMuPDF 1.27.1).**
  `commit_delete` writes on `open_isolated_copy_with_bytes`, restores indirect `/Length` and trailer keys on the draft,
  checks every untouched object against the published handle, prepares history privately, then
  `PDFModel._publish_vector_draft` (renamed `_publish_candidate` in 6a) swaps; history carries its session owner (`HistoryOwnerMismatch`); vector index cache
  per session under one budget. `test_vector_owner_draft.py`.
- [x] **B7 drafts 4a (D17, D27, D28): readers read one published revision (2026-12-05, flag off, WSL PyMuPDF 1.27.1).**
  `PDFModel.published_revision()` / `capture_published_snapshot()`; worker snapshot cache, render-process `DocSource`
  (page render, PROCESS thumbnail, continuous search jump) and search worker take bytes and stamp from one read; a
  source made before a later publication is stale. Reader guards `live_allowed` / `_write_busy` removed; the helper
  is `_transaction_holds_document` (lifecycle/writer only). A request whose source alone went stale (OCR text, a
  save) is dispatched again, not dropped (D29). `test_published_reads.py`.
- [x] **B7 drafts 4b (D30): window registry transitions deferred whole while a draft is active (2026-12-06, flag off,
  Windows).** Secondary close/release, emptied-secondary auto-close and primary promotion wait in one serial registry
  sequence in `main.run` (`_schedule_registry_drain`, re-checked at each run, releases before promotion); hand-off
  refuses when the source or target holds a draft; shutdown drops pending retries. `test_window_registry_drafts.py`.
- [ ] **U (owner): search results after a publish (B7 drafts 4a, 2026-12-05).** A search started before a vector
  delete keeps its hits listed after the swap (as on HEAD); `SearchCoordinator.search_revision` records the revision
  the hits came from, but nothing drops or reruns them. Dropping or rerunning is a visible change: owner call.
- [ ] **Residuals of B7 drafts 3 (2026-12-03).** (a) CLOSED 2026-12-08 by step 6a (D34): undo/redo of a vector
  delete put the indirect `/Length` references and the trailer back on a private candidate (the delete's sidecar)
  before publication. (b) After a vector delete the session's handle is opened from bytes (stream-backed); save goes
  through the secure latch to a full rewrite, as on HEAD. (c) CLOSED 2026-12-08 by step 6a (D34): the candidate is
  verified against the stored packed digest table and the sidecar BEFORE it is published; a mismatch refuses with a
  toast and keeps the step (OA-20261208-01 = A), no latch.
- [x] **B7 drafts 2 (D16): in-place vector stream writes admitted on the parsed object graph only. Written 2026-12-02, committed 2026-12-03, flag off; tested under WSL with PyMuPDF 1.27.1 because Smart App Control blocks the venv's `_mupdf.pyd` since 12-02 23:26; the 2 child-process test files and the clean suite are owed on Windows (plans/b7-drafts.md).**
  `commit_state.reference_counts` (byte regex over the `garbage=0` snapshot) and the dead `b"/ObjStm" in before` guard
  are removed; `digest_table(..., graph=True)` + `sole_page_streams` admit, `other_pages_reach` verifies after the write;
  the digest table reads sparse xref tables and records load errors. `test_vector_stream_exclusivity.py`.
- [x] **B7 drafts 2 review r2 (2026-12-03, plans/b7-drafts-review-r2.md, flag off).** S1: a page with `/Resources null`
  was not walked up to its `/Pages` holder although MuPDF inherits there; `_page_roots` now reads a null value as absent.
  S2: the T0/T1 `repaired`, T1 load-error and copy-referrer branches are pinned (each killed by a mutant); U1: one
  `is_repaired` check from before the undo snapshot to the end of T1. Class check: the admit-everything outcome test
  over 7 sharing builders x plain/objstm.
- [x] **U (owner-visible cost): the D16 graph pass adds up to +22 % to the pre-delete digest (B7 drafts 2, measured
  2026-12-03).** Owner 12-08: keep the check (OA-20261203-01 = A); cut by D33 (no-reference skip + T1 reuse, MuPDF stays
  the edge source): per delete ~3 s -> 0.52 s on the slow sample, hvac-dwg ~0.5 -> 0.26 s. `digest_table(graph=True)` vs plain, min of 2: 5.6 s -> 6.9 s on the 21,648-object slow sample, and it
  runs twice per commit (T0, T1), so about +2.5 s per vector delete there; per delete (two passes) +0.12-0.43 s on the
  other samples (hvac-dwg 1608 -> 1825 ms per pass, 20260129 1530 -> 1716, test-large-file 1818 -> 1880).
  Owner call whether this needs work (for example one graph pass reused for T1's unchanged objects) before the flag.
- [ ] **Text-commit in-place writes test exclusivity on other pages' `/Contents` only (found 2026-12-02, B7 drafts 2 inventory).**
  `text_commit/inspect.py::find_pages_sharing_content_stream` parses each other page's `/Contents` (no regex), but a
  stream that another page paints as a Form XObject or an annotation appearance, or that an orphan names, is not
  seen. Not measured whether the text engine can reach such a stream; candidate fix: reuse `digest_table(graph=True)`
  + `sole_page_streams` (cost ~0.2 s per 10k xrefs, measured on hvac-dwg.pdf). Other byte/text ref regexes in model/
  (save_compaction, page_snapshot, signed_append_save, annotation_tool, tools/manager, table_objects, navigation_graft)
  serve orphan detection, renumbering or copies, not in-place write admission.
- [ ] **A file with one unloadable object refuses vector delete as `OPERATION_FAILED` (B7 drafts 2, 2026-12-02).** The
  whole-document undo snapshot cannot be serialized (MuPDF raises on the object), so nothing is written; the refusal
  sentence is the generic one. Owner (U) if a specific sentence is wanted.
- [ ] **The decrypting-serializer guard misses an implicit `encryption=NONE` (B7 drafts 1b review r1, 2026-12-02).**
  `tobytes` / `save` default to `encryption=NONE`; `test_live_handle_isolation.py::_decrypting_sites` only counts an
  explicit `PDF_ENCRYPT_NONE` keyword, so `self.doc.tobytes(garbage=0, no_new_id=1)` would pass both guards and
  decrypt the live handle. Measured 12-02: no live-handle offender in the decrypt roots today (10 implicit sites, all
  images, pikepdf, private working copies or the unencrypted open-time repair). Fix: count a missing `encryption`
  keyword on `.tobytes` / `.save` as decrypting, with the image and pikepdf saves as reviewed exemptions.

## 2026-10-06 True-text UI part 5 round 4 -- found, not fixed

Fixed in round 4 (see `plans/true-text-ui-part5.md` section 11, `docs/ARCHITECTURE.md` section 10.2,
`docs/PITFALLS.md`): refused preview painted as the frozen original, Apply/Cancel/reason/rebuild moved from
the right sidebar to the inline action bar, same-mode `set_mode` finalizing `MODE_SWITCH`, missing
click-away/Escape/composing notices, the bar's stale position after a re-centring resize. What is still open:

- [ ] **No direct keyboard shortcut for Apply / rebuild consent.** Round 7 / KBD-1 restored the HEAD
  path: the bar's buttons are `Qt.TabFocus` and chained after the property card (Ctrl+Alt+R twice when the
  sidebar is open, Tab to the button, Space). A one-key shortcut (Ctrl+Enter or similar, which would need
  the focus-preserving path) and a keyboard way to move the editor box (the grip is mouse-only) are still
  the owner's call.
- [ ] **Wheel events over the action bar are swallowed** (`WA_NoMousePropagation`); the page does not scroll
  while the pointer is on the bar. Accepted for now.
- [ ] **De-duplicated kept notices can leave a click-away silent.** The key is `(text, preedit)`: after a
  Ctrl+S / F5 / zoom notice (or a pending-preview notice) on the same text, a later click-away toasts
  nothing; the bar label and the `無法套用` badge carry the reason. Right-click on the page with a kept
  editor now shows the `FOCUS_OUTSIDE` notice (the scene clears its focus item on a right press); on a real
  desktop the context menu may already be open (popup suppression) -- unverified.
- [ ] **Cancel during an IME composition discards without a toast, and a bar Apply click while composing
  gives no notice** (Apply is disabled; the composing notice exists only for keep reasons). Intentional
  for Cancel; reconsider for Apply.
- [ ] **Opening or switching to another document with a refused editor discards it with the generic
  "not applied" toast** (`SESSION_SWITCH` close-always, predates round 4). Applies to a SUCCESSFUL open or
  switch only: a failed or cancelled open no longer touches the editor or OCR (F11-OPEN-4).
- [ ] **`plan_preview_badge_text()` returns `預覽更新中` even when a verified token exists** (nothing is
  painted then). Only a caller that reads the accessor without checking pending/refused is misled.
- [ ] **The `無法套用` badge is clipped in narrow editors.** On `ecc-dwg.pdf` at 100 % the editor is about
  80 px wide: the badge is an orange sliver at the right edge and, with the chip retired in plan mode (round 7),
  the only in-box signal. The strip and the bar's reason label are the readable signals; the overlay needs
  overflow handling (badge first, or outside the box).
- [ ] **`raise_()` on the bar only on hidden -> shown**: when the bar re-shows while a toast is alive it
  stacks above the toast (cosmetic; toasts sit bottom-centre).
- [ ] **`RuntimeWarning` on `sig_scale_changed` disconnect in `set_mode`** (`view/pdf_view.py`) in
  `test_text_commit_degrade_visibility.py::test_real_set_mode_toast_gating_never_fires_for_a_declined_fallback`
  (the fake-editor setups now run the real edit_text -> browse body). Not investigated; may predate round 4.
- [ ] **Same-mode `set_mode` re-entry skips `sig_mode_changed`.** Today `PDFController._update_mode` only
  stores the mode; a future side effect hooked to that signal on re-entry would be skipped.

## 2026-10-06 True-text UI part 5 -- pre-existing defects found, not fixed

Found while closing part 5 (branch `feat/true-text-edge-cases`); none was caused by
part 5 and none is fixed here. Log: `plans/true-text-ui-part5.md` section 10 and the
mother plan section 6. Line numbers are as of the part-5 working tree.

- [ ] **`clean_contents` on the optimize copy ignores `fidelity_protected_pages`**
  (`model/pdf_optimizer.py:547`). Protected pages are rewritten in the optimized output. The copy is
  disposable and the option is user-chosen, so this is not a live-document leak; decide whether
  "optimize" should skip protected pages or say so.
- [ ] **Ctrl+S with a plan token the Controller then refuses says "document unchanged" while the save
  proceeds** (`controller/pdf_controller.py` ~2467-2512 refusal toast, texts ending
  "(文件未變更)"; `view/text_editing.py` `_kept_notice` ~2682-2711 returns `None` for
  `SAVE_SHORTCUT` when `emitted=True`, so the Controller's toast is the only word). Repro: open an
  editor, get a verified token, make the Controller refuse the commit (e.g. strict mode or a stale
  source), press Ctrl+S: toast "...未套用（文件未變更）", then the modal "儲存完成".
- [ ] **Tighten the save-guard clone check** (`model/tools/manager.py:128 _ProtectedPageGuard.violations_in_clone`;
  round-3 N4/N5). Today a returned clone only has to keep each original content stream as an ORDERED
  SUBSEQUENCE of `/Contents`, so a hook could prepend a `cm` that scales protected text; fonts and
  ExtGState are not guarded at all. Target: "originals contiguous, additions only as balanced `q`/`Q`
  overlays that cannot transform them". Checked how the only producer, `WatermarkTool`
  (`model/tools/watermark_rendering.py:66 page.insert_text`, clone from `watermark_tool.py:125`), places
  its streams: PyMuPDF wraps the page as `[ "q" stream, original(s), "Q" stream, "q ... Q" overlay ]`
  (measured on a Tier 0 fixture: `[5] -> [8, 5, 9, 10]`), so the originals stay contiguous but there IS an
  addition BEFORE them. A rule that forbids any prefix stream would break the watermark; the rule must
  accept a prefix that is exactly one unbalanced `q`, matched by a leading `Q` in the suffix, and an
  overlay whose `q`/`Q` nest to zero with no `cm`/`Do`/`gs` that reach back out. Needs a content-stream
  tokenizer pass over the added streams (the existing one has no inline-image mode, see the item below).
- [ ] **Plain-undo page gate hashes annotations by xref + rect only** (`model/text_commit/inspect.py:601-606`
  in `page_fingerprint`, entries from `_annotation_entries` :518; round-3 N6). A change to an annotation's
  `/AP /N` stream (or any other annotation key) is therefore admitted on the plain, non-relocated undo,
  while the relocation path (`renumber_invariant_page_fingerprint`) refuses it. Make the plain gate fold
  the annotation's content, as the invariant fingerprint does.
- [ ] **Defect 12: `test-complexed-layout.pdf` first span edit ends `no_source_match`.** A Tier 0
  binding gap (Type3 decode leg, a run split across shows, `NO_MATCH` reason honesty), to be handled
  under the T16-4X glyph-coverage umbrella. Repro: open `test_files/test-complexed-layout.pdf` (a
  copy), edit one character of the first span, Apply: refused `no_source_match`. No `case_id` is
  added for it.
- [ ] **Word edits the GUI matrix still refuses, measured 2026-12-26 (`text_matrix`, delete one character).**
  One class is fixed (an unembedded simple font outside the attested families whose descriptor declares
  Latin text, `issue18208.pdf` Calibri: the codes the bound show already paints now count as glyph evidence,
  `test_text_commit_painted_glyph_proof.py`; a font with no such declaration refuses as before, the
  `test_text_commit_widths_hardening.py` pins are untouched). Three classes are left; none is a binding
  tolerance to loosen:
  - the word is only part of one show and its line holds several shows (`test-colored-background.pdf` p1
    `Revit` inside `[(Rev)-2(it )-2(Pre)] TJ`): `evidence_mismatch`. The click-time group
    (`source_run.group_page_runs`) proves show == whole line only; a show-sized group for part of a line
    needs its own proof and an editor that shows the show's text;
  - one glyph per `Tj` (`test-hierarchy-bookmarks.pdf` `user`) or a word split over two shows in two fonts
    (`test-horizontal-texts.pdf` `young` = PMingLiU `y` + Aptos `oung `): `no_source_match`. Needs a
    multi-show edit; the paragraph path (Tier 2R, flag off) commits these pages on the model entry;
  - typing a character the show does not paint in such an unembedded font still refuses `encoding_failed`,
    and the label reads 「原字型沒有這個字」 although the cause is that the font is not embedded (wording).
  Seen on the same cells with the explicit rebuild: `test-horizontal-texts.pdf` re-sets the NEXT line
  (`run or not run`, Aptos) in Helvetica because its box overlaps the 48 pt word; `issue18208.pdf` drops
  opacity-0 text under the box. With the paragraph flag on, a Tier 2R refusal (`unproven_clip` on
  `test-complexed-layout.pdf`) reaches only the log: the outcome chain shows the Tier 0 reason.

## 2026-09-21 三份 CAD 圖面擴充實證

- [ ] **延後：向量／轉曲文字。** 另行規劃字形分組、字義辨識、donor 覆蓋率與跨串流路徑安全性；無 font/text 的 CAD 圖面不得算入真文字引擎的成功條件，也不得在本輪正式程式修改中處理。

## 2026-09-22 真文字高保真提交（進行中）

- [ ] 由 gpt-5.6-sol 先建立真文字驗收測試：HVAC 10 筆與 ECC 4 筆嵌入 Type0 文字，驗證原字型/CID、完整文字狀態、局部影像及零非目標差異；向量案例排除。
- [ ] 交由 Claude Code 依 `plans/2026-09-22-claude-code-true-text-implementation.md` 修正式引擎與 UI，讓上述真文字測試通過；不得以自動 legacy 重建／系統字型 fallback 冒充成功。

## 2026-09-21 HVAC 字型實證

- [ ] 後續產品修正以該 10 筆為樣本，獨立追查 `mc_malformed_pairing`、scratch fingerprint `verification_failed`、`trm_reflected` 與 UI 實際 fallback；此次只有實驗，尚未修正正式編輯器。

## Acrobat-parity text commit engine — harness prep (plans/2026-07-18-acrobat-stable-text-commit-engine-v2.md)

Before any engine code (Phase A onward), the environment/CI gaps that would let
the fidelity checks (byte-identical stream patching, render-diff) pass/fail
inconsistently by machine needed closing first. Scoped and landed one slice at
a time (not batched) per the milestone-1 lesson on PR size.

- [ ] **`commit-fidelity` CI job** running `verify_commit_fidelity.py` against
  the synthetic corpus (Windows leg blocking, matching the existing
  `test-functional` split) — lands with Phase B.
- [ ] **Perf-budget tests** for `engine.apply` / `render_edit_preview` (the
  300ms slow-edit budget and per-keystroke scratch-doc cost from open question
  6) — target the M3.6 failure class ("So slow" / "Freeze on each operation" /
  500-700MB resident) with an automated gate instead of relying on manual QA
  to catch it a second time.
- [ ] Spikes S2 (TextWriter transplant vs append — 1b is the theoretically
  correct default for z-order but is unproven on resource-dict-collision /
  graphics-state-bleed risk; decide from the render-diff spike, not from
  argument), S3 (Identity-H stream patch), S4 (mapping-ambiguity audit) — each
  its own PR, per plan §4.10.

## Deferred from prior campaigns

### Audit remediation deferrals (2026-06-10)

- [~] **R4.1 — Overlay render cache: EVALUATED → DEFERRED.** Disproportionate risk for a watermark-only conditional gain. Full rationale: `plans/refactor-R4-performance-deferrals.md`. Revisit only if watermarked scroll-after-edit latency becomes a measured bottleneck.

## Resolved -- Layer boundary violations (S4 import-linter, added 2026-07-02)

`lint-imports` (`.github/workflows/ci.yml` → `layer-boundaries`) now runs all four contracts as a single
**blocking** step: `model-no-controller-view`, `model-no-qt`, `utils-no-controller-view-model` (PR-8), and
`view-no-model` (PR-9). No known violations remain.


## Open -- Security dependency hygiene (from F2/F9 patch work; updated 2026-06-05)

See `docs/history/reports/0607-implementation-notes.md` for the full F1-F9 patch log.

### BLOCKED — transformers CVE (investigated 2026-06-05)

`surya-ocr` transitively pulls `transformers 4.57.6` (two CVEs: CVE-2026-1839 fixed only in 5.x, PYSEC-2025-217 no fix). No surya release requires or is validated against transformers 5.x. Do NOT bump. See TODOS-archive for full investigation table.

### Pillow floor vs. surya-ocr

Reconciled via file split: `surya-ocr` + `torch` in `ocr-requirements.txt`; core image features floor at `Pillow>=12.2.0` in `optional-requirements.txt`. Locked by `test_security_pillow_floor.py` and `test_security_ocr_requirements.py`.

### Deployment env remediation — Resolved (PR-13, 2026-07-10)

- [~] **PyInstaller rebuild: DEFERRED to the distribution track.** There is no `.spec` file anywhere in
  the repo and no build recipe to rebuild from (`build/` is an untracked distutils artifact, not a
  PyInstaller output). PyInstaller 6.19.0 + `pyinstaller-hooks-contrib` are installed in `.venv`, but
  authoring the spec is distribution work the roadmap already parks under "Later candidates"
  (packaged-EXE embedded icon + PyInstaller spec). The CVE remediation above does not depend on it:
  a future build picks up the patched `.venv` automatically.

### Remaining open items

- [ ] **Revisit the OCR stack when surya-ocr relaxes its pins.** When a surya release ships `pillow>=12.2` support and a transformers floor in the 5.x line, merge `ocr-requirements.txt` back and drop the residual-risk note.
- [ ] **F9 bundle distribution** — ship a vetted weights bundle and populate `WEIGHTS_MANIFEST` with its published SHA256 digests so `PDF_EDITOR_OCR_WEIGHTS_DIR` works out of the box. See `docs/ocr-weights-verification.md`.

## CI advisory findings (PR-10, 2026-07-04)

- [ ] **ubuntu-latest `test-functional` leg segfaults (Bus error, intermittent).** Crashes inside
  `test_scripts/test_page_deskew_scope.py::test_controller_straightens_batch_as_single_undo` at a
  `qapp.processEvents()` call (~49-58% through the suite), native Qt/PyMuPDF/PIL interaction under
  offscreen rendering; doesn't reproduce on every run (2 of 4 sampled runs completed cleanly). Stays
  advisory (`continue-on-error: true`) until root-caused. See GitHub issue
  https://github.com/CyberSaga/pdf_editor/issues/19 for full evidence and next steps (bisect via
  `--deselect`, junit artifact comparison across runs, core dump analysis).

## Future Object Follow-Ups

- Any remaining object-manipulation polish that needs its own child plan.

- [ ] **Content-stream tokenizer has no inline-image (`BI … ID … EI`) mode.**
  `model/pdf_content_ops.py`'s tokenizer lexes inline-image *binary data* as operators: a `0x25` (`%`) byte
  starts comment-skipping to end-of-line, `(`/`<` trigger delimited consumption that can run past `EI`, and
  stray bytes can lex as `q`/`Q`/`Do`, perturbing the q/Q bounds used by `_remove_native_image_invocation`.
  Any whole-stream re-serialize (`serialize_tokens` joins with `\n`) then mangles the image bytes.

  **Pre-existing, not introduced by PR-16:** `_rewrite_native_image_matrix` (move/rotate, `c099b28`) and the
  `native_image` delete branch already re-serialize the same streams. The app-image path cannot reach it
  directly — `insert_image` appends a fresh `q cm /name Do Q` stream per insert. The reachability argument
  runs through `_redact_and_restore_textbox_region` consolidating page contents first, and it is unverified
  whether mupdf's redaction filter re-emits inline images as `BI…EI` at all.

  Fix direction: treat `ID … EI` as one opaque byte token, or fail-safe (`return False` before
  `update_stream`) when a target stream contains `BI`/`ID`. Needs its own red-light suite covering move,
  rotate, and both delete branches. Raised by adversarial review; see
  `plans/archive/b1-delete-app-image-invocation-removal.md` §10.3.


- [ ] **Batch delete gives no feedback when it rolls back.** `delete_objects_atomic` is all-or-nothing by
  design, so one unresolvable app-image in a multi-select cancels the whole delete. The view has already
  cleared the selection handles by then, so the user sees the handles vanish and nothing happen — no toast,
  no undo entry. Add a message on the `False` path of `PDFController.delete_object` (both the batch and
  single branches); `_show_edit_result_feedback` is the precedent. UX only; correctness is fine.

- [ ] **A no-op delete used to leave `model.doc` renamed.** Fixed for delete (rollback is now conditional on
  `edit_count` changing), but `_restore_doc_from_snapshot` still yields a doc with an empty `doc.name`,
  which silently degrades the next save from incremental to full (`model/pdf_model.py:3263-3278`). Any
  other caller that rolls back a genuine mutation inherits that. Worth a look when touching the save path.

## Future View Follow-Ups

- [ ] Tune middle-click auto-pan speed/feel after manual validation on long multi-page PDFs.
- [ ] Consider drawing an origin marker for auto-pan so users can see the deadzone anchor more clearly.

## Notes on `objects mode`

- Treat `objects mode` as a separate interaction mode from browse mode and text-edit mode.
- Browse mode keeps its text-selection behavior and should not accidentally start moving objects.
- Objects mode should focus on selecting/manipulating objects:
  - Supported now: rectangles, app-inserted images, and native PDF images.
  - Textboxes stay in text-edit mode.
- Text edit mode focuses on textboxes:
  - Supported: move/rotate/delete/resize/multi-select textboxes, plus editing words.
- The same object identity layer stays shared across the object and text-edit paths.

## M3 — Tranche 3.1 Quick Wins (completed 2026-07-15)

- Runtime evidence is retained separately from the repository.
- Completion gates: `1673 passed, 21 skipped`; full Ruff clean; mypy clean across 35 model/utils files.

## M3 — Tranche 3.2 Platform and Print (implementation complete 2026-07-15)

- [ ] Manual re-verify (blocked items now unblocked): second-print settings retention, cancel-does-not-persist, PgUp/PgDn in a fresh detached window.
- [ ] Capture manual Windows evidence for cold-first-job print overrides and the current source-vs-packaged icon scope.

## 2026-11-05 docs/to_Update.md sweep (plans/to-update-sweep.md)

- [ ] Delete all of an existing text run (to_Update line 33): engine refuses `empty_replacement` ("deletion is not a Tier 0 operation") silently. Needs a deletion design that keeps neighbours in place (pdf-text-fidelity); proposal in the plan.
- [ ] Delete native text (33): plan `plans/text-run-deletion.md` (Opus, reviewed + revised); awaits owner decisions D1/D1a/D2/D2a/D3.
- [ ] Speed (2/3): measured (`plans/perf-heavy-files.md`); optional process page backend is wired. Thumbnail/first-paint migration and performance acceptance remain open; default is thread.
- [ ] Icon / association (5): owner re-ran `scripts/windows_file_association.ps1` (CyberSagaPDF registered, launcher `cybersaga_pdf.exe`, reiya icon); Start-menu shortcut with AppUserModelID `CyberSaga.CyberSagaPDF` + reiya icon created (machine-local, untracked). Owner: make CyberSagaPDF the .pdf default, re-run the script to drop the stale `PDFEditor.Document` registration, unpin/re-pin from the Start-menu shortcut.
- [ ] Owner recheck (already implemented in 3.1/3.2/3.5/3.7; real app shows working where checked): centring (11), tab × (13), text-box edge resize (14), font size one decimal (15), rect palette/width (16), notes as labels (17), print centring (12).
- [ ] Whole suite not run (memory pressure killed `run_suite.py` twice); per-file runs only.

## M3 — Tranche 3.5 Editing Tools (complete)

- [ ] `markup_line` line width control (deferred): PyMuPDF's Underline/StrikeOut annotation subtypes reject `set_border()` outright — there is no width to adjust. A real width control needs a design decision on switching to a generic Line annotation positioned at the underline/strikeout Y-offset (gains width control, loses semantic Underline/StrikeOut recognition in other PDF readers).

## M3 — Performance Baseline (captured 2026-07-15, pre-tranche-3.0)

Full commands, method, and values: `plans/archive/2026-07-16-m3-render-offload.md`.

| Metric | Run 1 | Run 2 |
|---|---:|---:|
| PDFModel import | 0.245 s | — |
| PDFModel instantiation | 0.001 s | — |
| reference fixture| 861.3 ms | 923.7 ms |
| reference fixture| 18.7 ms | 18.4 ms |
| complex fixture| 1252.6 ms | 1044.1 ms |
| complex fixture| 56.8 ms | 52.4 ms |
| complex fixture| 81991.4 ms | 107464.7 ms |


## M3 — Tranche 3.6 Render Offload (render slice implemented 2026-07-16)

- Manual verification round 2 (2026-07-17) found two defect clusters; investigation in `plans/archive/2026-07-17-m3-manual-round2-defects.md`:
  - [ ] Manual re-verify: rectangle/highlight/underline/strikeout placement, note-marker position, and jump-to-note on the rotated HVAC fixture pages.
  - [ ] Render responsiveness/memory cluster (zoom slow, freeze on high/prefetch/tab switch/close, 500–700 MB): root-caused — PyMuPDF holds the GIL during rendering (measured 4.5 s main-thread stalls while a "background" QThread rastered), so the M3.6 QThread offload cannot free the UI on dense fixtures; plus 220 ms+ synchronous low render per zoom step and 52 s/+155 MB full-document thumbnail sweeps. Fix needs its own plan: out-of-process rasterization (pattern: `src/printing/subprocess_runner.py`), rescale-don't-re-raster on wheel zoom, on-demand thumbnails.
- [ ] Follow-up (audited 2026-07-17, lower severity, no failing test yet): inline `Path(...).resolve()` sites without OSError guards — `pdf_model.py` `open_insert_source` (~1700), `open_merge_source` (~1756), `_atomic_full_save` (~3078), `_full_save_to_path` (~3479, resolves `doc.name` — raises mid-save if the source share died), `save_as`/`save_session_as` (~3603/~409), `pdf_controller.py` optimize dedupe (~1485), `src/printing/dispatcher.py` output path (~101). Route through a shared safe-resolve helper when touched.
- [ ] Test-isolation gap: suites construct controllers that read the REAL user preference store (`UserPreferences()` default QSettings), so machine-local state can poison unrelated tests — point tests at an isolated store fixture.

## M3 — Tranche 3.7 Notes and Bookmarks (implementation complete 2026-07-16)

- Manual verification (`docs/M3-Manual-Verification-Checklist-0716.md`) found bookmark rename/page-edit undiscoverable and the note drag bar not visibly grabbable — both fixed 2026-07-17:
- Manual verification (round 2) found the note popup was not session-scoped — fixed 2026-07-18:

## M3 — Tranche 3.8 Tab Detachment (implementation complete 2026-07-16)

- [ ] Manual acceptance remains: drag saved and dirty tabs into secondary windows, save/reopen, and close both windows independently.

## M3 candidate — Acrobat-stable text commit engine V2 (design corrected 2026-07-18)

Implementation plan: `plans/2026-07-18-acrobat-stable-text-commit-engine-v2.md`.
The earlier `plans/archive/2026-07-14-acrobat-parity-text-commit-engine.md` is retained as
superseded design archaeology. The diagnosis remains: font/layout changes are the
structural ceiling of redact+reinsert, not a collapse of the May five-layer editor-open work.

- [ ] ~~**Scoping correction — the matrix/operator gates are NOT dead.**~~ **SUPERSEDED 2026-08-01** — the 5,879 figure and the "single-item `TJ` takes `1.pdf` 0/26 → 26/26" claim below both rest on the unsound `array_item_count == 1` rule; the sound decomposition (5,688 hex `Tj` + 165 literal + 0 sound kernless `TJ`) and the phased plan replace them. Kept for provenance; read the phased blocks below instead. Original text:
  **Scoping correction — the matrix/operator gates are NOT dead.** The earlier "trm+op relaxation buys only 137 shows (0.36%)" was measured while the font gate was masking it; the gates were co-blocking. With Task 10d landed, P3 (+uniform_scale +tj_equiv_ops) is worth **5,879 shows (15.25%)**, a 43x change. Two caveats before acting: that figure uses an `array_item_count == 1` TJ rule that is **unsound** as specified (`[-100 (A)]` has one string item but its leading kern shifts the origin — needs a no-kern check, not an item count), and relaxing the trm gate would invert `test_planner_rejects_uniformly_scaled_text_matrix`, which is a deliberate design decision, not an implementation detail. P0 under the *current* policy is still 0: no show fails only the font gate
- [ ] Open defects from the same audit, not yet fixed: (a) Tier 0 is inert on all 6 `test_files/` PDFs (0 eligible of ~38,500 shows) — dominant blocker is the exact-identity text-matrix gate rejecting *uniform scale*, stricter than the plan, which only defers rotation/shear; accepting single-item `TJ` would take `1.pdf` from 0/26 to 26/26. (b) `MULTI_SPAN_TARGET` (`pdf_text_edit.py:1296,1364`) still has no assertion anywhere — it is above the planner, so it needs a different harness than the gate tests. *(Both folded into the phased panel-review block below: (a) → pre-Task-11 D1, (b) → pre-Task-11 D5.)*

### During Task 11
- [ ] **TJ arrays — deferred per pivot condition** — binding survival is 0.59% show-weighted (146 of 24,665 TJ shows are kernless; 99.4% can never byte-bind). Whole-array targets via transplant are sound by construction; in-array splicing with kern rebalancing is rejected. Gate measured 2026-08-01; pivot condition met: "defer if binding survival is negligible" — revisit only if a representative corpus disagrees or binding stops demanding byte equality

### After Task 11 (Task 12 scope additions)
> **Plan:** `plans/archive/2026-08-12-task12-engine-hardening.md` — evidence-driven P0 reordering (2026-08-12 verification campaign): P0-A replay-chokepoint size guard, P0-B streaming lexer, P0-C staged degrade visibility/consent (promotes T12-P1-06), P0-D CID hex-`Tj` existing-glyph slice. Whole-`TJ` simple demoted to P2 (pivot condition below **triggered**: measured <1% coverage).
- [ ] **Re-measure runtime against the pre-Task-11 baseline** (done 2026-08-01: `scripts/benchmark_text_commit_baseline.py`, numbers in the gitignored local `benchmarks/baseline-2026-08-01.json`). Known risk: `preview.py` re-runs `prepare_tier0_plan` per keystroke generation, replaying every content stream on the page and then re-reading them (`inspect.py:213-217`, `plan.py:228-229`) — a full page re-parse per keystroke on the 35,844-show file. If dense-page preview p95 regresses: cache replay/index state, eliminate the duplicate stream read, debounce or tile raster work — and do **not** expand into paragraph layout until Slice 1 is responsive
  - 2026-08-12 (Task 12 P0-A/P0-B landed): the OOM half is closed — peak RSS on a dense-page prepare is now flat (~45–75 MB; was ~133× the stream size), and pages over the 4 MiB summed budget refuse in ~15 ms with `content_stream_too_large_for_safe_replay` (legacy fallback, which never lexes). The **latency half stays open**: prepare still costs ~1.05 s per MiB of decoded stream per keystroke (measured 0.5/2/3.8 MiB → 0.53/2.1/4.1 s), so replay/index caching + duplicate-read elimination remain the fix for dense-page preview responsiveness
- [ ] **Publish coverage as a funnel, both weightings** (GPT-5.6-sol): selected edits → target resolved → source bound → encoding/glyph accepted → candidate built → preview verified → commit verified → save/reopen verified. Report per document class, and give **document-weighted alongside show-weighted** numbers so the 35,844-show file cannot define the headline. Structural eligibility is headroom, never product coverage
- [ ] **Zero-tolerance correctness gates — any one blocks rollout:** mutation after a stale/rejected prepare; changed non-target stream bytes; moved following text; changed font/resource binding without a declared outcome; raster difference outside the declared affected region; preview candidate ≠ committed candidate; a "preserved" result where verification was not evaluable; failed undo/redo/encryption/save-reopen matrix
- [ ] **Pivot conditions, agreed in advance:** D1 — if verified edit-level acceptance stays near zero outside the dominant PDF, keep it opt-in and stop quoting 15% as coverage. Slice 1 — if the composite cannot preserve following origins and outside-region pixels, stop Tier 1 transplant rather than weakening verification. Whole-array `TJ` — defer if binding survival is negligible. Paragraph layout — narrow scope rather than silently degrading fidelity if it needs ambiguous multi-show reconstruction or uncontrolled resource mutation
- [ ] **Report the Q3 ceiling decomposed, not blended:** Task 11's real ceiling is materially below the 72.79% structural figure — Identity-H stays NO-GO so `font_unsupported_encoding` (14.74%) never clears; `render_mode` (5.55%) is unaddressed by Task 11 scope; `mc_depth` (6.51%) plausibly clears via transplant inheritance. Nothing currently computes the actual ceiling; the rollout decision needs it

#### Task 12 named P1 defects (GPT 5.6 Pro review — register only; do not implement in Task 11)
Registered 2026-08-03 (WS-D). Each needs a red fixture before work starts:

| ID | Defect | Suggested fixture name |
|----|--------|------------------------|
| T12-P1-01 | `gs`/ExtGState font-state ignored by replay | `test_replay_tracks_extgstate_font_ops` |
| T12-P1-02 | Font registry owner identity collapses to resource-name-only | `test_font_registry_distinguishes_owner_xref` |
| T12-P1-03 | Target tofu / wrong-glyph not proven (extraction ≠ glyph outline) | `test_verify_rejects_tofu_replacement_glyph` |
| T12-P1-04 | Fingerprint dependency graph incomplete (FontFile/ExtGState/OCG/geometry/AP) | `test_page_fingerprint_covers_fontfile_extgstate_ocg_ap` |
| T12-P1-05 | Non-page stream aliasing (Form/Pattern/annot AP sharing target stream) | `test_bind_refuses_shared_form_or_ap_stream` |
| T12-P1-06 | Non-strict silent legacy fallback consent UX | ~~`test_non_strict_legacy_fallback_requires_consent`~~ **RESOLVED 2026-08-12** (P0-C phase 1 visibility + phase 2 consent, see below) |

- 2026-08-12 (Task 12 P0-C phase 1): T12-P1-06's **visibility half landed** — a
  `degraded_committed` edit now surfaces exactly one warning notice carrying the
  `fallback_chain` reason codes (incl. the P0-A guard reason verbatim), with the
  plain success toast suppressed for that edit (`test_text_commit_degrade_visibility.py`,
  13 tests after same-day adversarial verification: default-engine
  over-notification, commit-stage detail leak, cross-page-move silent gap, and
  stale-flag leak into add-textbox were all found and fixed red-first). The
  semantic fidelity gate landed as an acceptance-only harness
  (`test_scripts/semantic_fidelity_gate.py` + 7 tests) pinning the
  `outside_diff == 0` false negative; runtime enforcement is still an open plan
  §9 question. **Known, accepted gate scope limits** (low severity, documented
  in the module docstring — widen before judging real mixed-style or
  graphical-occlusion commits): the gate is extraction-based and blind to
  non-text occlusion (an opaque fill/image over a neighbor survives
  undetected); a mixed-style target region (two fonts in one edit's bbox) is
  judged only against its first character's style.
- 2026-08-12 (Task 12 P0-C phase 2): **T12-P1-06's consent half landed —
  item CLOSED.** A real tiered→legacy fallback now pauses before the legacy
  mutation via a Qt-free callback injected into `model.edit_text()`
  (`confirm_fallback`); a decline is zero-mutation
  (`EditTextResult.FALLBACK_DECLINED`), a confirm proceeds exactly as before
  Phase 2 existed (`test_text_commit_consent_flow.py`, 13 tests after
  same-day adversarial verification: a redo-reprompt-bypass bug where a
  command that won cleanly at Tier 0 could silently arm a future redo to
  skip asking, found and fixed red-first). Session-level "always allow" is
  explicitly deferred, not started. **Known, deterministic UX consequence**
  (not a bug, explicitly reviewed and endorsed): under the tiered engine,
  cross-page move's source deletion always uses an empty replacement,
  which always rejects at the Tier 0 prepare stage — so every cross-page
  move prompts for consent once the tiered engine is enabled, every time.
- 2026-08-12 (Task 12 P0-C phase 2, post-review fix — **RESOLVED**, was
  registered below as out-of-scope, promoted to a PR #30 merge blocker):
  the mode-switch success toast gated only on `TextEditFinalizeResult.
  outcome == COMMITTED` (signal emitted without raising), never the
  Controller's actual `EditTextResult` — so a user who explicitly declined
  the new consent prompt (zero mutation, no undo entry) could still see
  "文字已儲存" on the next mode switch. Fixed with
  `PDFController.consume_last_edit_result()` (pull-and-clear, mirrors
  `consume_last_edit_degraded()`); `set_mode()` now requires a pulled
  `EditTextResult.SUCCESS` before the toast can fire at all. Also closes
  the same pre-existing gap for `REJECTED_STRICT`/`TARGET_BLOCK_NOT_FOUND`.
  5 new tests (4 requested + 1 production-View-method red mirroring Phase
  1's F6 discipline) + 1 existing pin updated to assert a genuine second
  edit instead of stale mock state. Adversarial verification (workflow
  `wf_1f9461b8-4cd`) then caught 2 more (high + medium): the new
  `_last_edit_result` reset in `move_text_across_pages`/`add_textbox` was
  placed after, not before, each method's own early-return validation
  guards, so a stale `SUCCESS` from an earlier unconsumed edit could
  survive a later, unrelated interaction's guard failure. Fixed by moving
  both resets to each method's true first line; 2 more regression tests
  added.
- 2026-08-13 (Task 12 P0-D steps 1–4 — census, scope lock, fixtures, RED):
  Type0 encoding census landed (`scripts/audit_type0_census.py`, read-only,
  aggregate-only): private corpus is **100% Identity-H + CIDFontType2 +
  Identity CIDToGIDMap + readable /W + embedded** (262/262 fonts; ToUnicode
  260/262 structurally parseable — 2 use array-destination bfranges and
  fail closed under `type0_tounicode_unparseable` in v1) — v1 scope locked
  unchanged in plan §8; the §9 CMap-scope open question is RESOLVED.
  Census also surfaced the corpus-dominant INLINE `/DescendantFonts
  [<<...>>]` form (256/262, AutoCAD) that `collect_cid_encoding_evidence`
  currently rejects — implementation must handle it (see PITFALLS).
  Synthetic fixture builder (`test_scripts/type0_fixture_builder.py`) +
  red matrix (`test_scripts/test_text_commit_cid_hex_tj.py`) landed, then
  were adversarially hardened (workflow `wf_a084d864-566`, 7/7 findings
  confirmed and fixed red-first — incl. the census correction above, which
  the round's structural-validation finding forced): final state **38
  tests — 35 red / 2 fixture-sanity / 1 replay-budget pin**, every red
  failing on the pre-P0-D `undecodable_target` binding refusal. The
  `type0_*` per-gate reason codes in the test module ARE the P0-D
  contract. This partially
  addresses the Q3-ceiling item below (Identity-H NO-GO is exactly what
  P0-D lifts).
- 2026-08-13 (Task 12 P0-D steps 5–7 — implementation GREEN): after the
  user's go-ahead + 5 more red pins (explicit /Identity name, scalar
  bfrange positive, 3 more STALE_PLAN staleness pins), the CID codec
  landed: new leaf `model/text_commit/cid_fonts.py`, Type0 capabilities in
  `fonts.py` (no face; per-lookup evidence-digest revalidation),
  registry-driven Type0 binding leg + full Type0 fingerprint closure in
  `inspect.py`, per-capability planner branch with hex operand
  serialization in `plan.py`/`patch.py`/`pdf_lexer.py`, legacy
  `_parse_tounicode` fabrication fixed + inline-descendant support in
  `verify.py`. **All 43 P0-D tests green on the first run**; full suite
  2319 passed / 0 failed; ruff/mypy/import-linter clean; 3 obsolete
  Type0 pins updated (helv TextWriter → CIDFontType0 descendant, see
  PITFALLS). Acceptance funnel (`scripts/measure_type0_funnel.py`,
  aggregate-only) reported HONESTLY: 0 source-bindable shows on the
  reference corpus today — 59% of Type0 shows behind the P0-A budget
  (intact by design), 100% of the budget-eligible remainder inside
  BDC/EMC layer wrappers (`mc_depth`), 95% on rotated text matrices —
  all outside P0-D's locked scope; registered as the mc_depth/rotated-Tm
  P1 follow-ups + the §9 budget-relaxation item. The Q3-ceiling item
  below now has REAL per-condition decomposition data from the funnel.
  Rollout defaults unchanged (legacy, max_tier=0).
- 2026-08-13 (Task 12 P0-D pre-PR review round — `wf_1757a5fb-8e9`,
  plan-code-reviewer + skeptical verifier, verdict ship-with-fixes): 2
  confirmed findings fixed red-first — (1) BLOCKING: the hybrid
  indirect-array-holding-inline-descendant form was accepted by the
  capability builder but invisible to the fingerprint's canonical
  descendant fold → prepare→mutate→commit COMMITTED instead of
  STALE_PLAN; fold now keys on the resolved dict, not the arrival path.
  (2) MINOR: literal-string Identity-H `Tj` silently widened the locked
  hex-only scope; the CID plan branch now refuses non-hex operands
  (`not_single_literal_tj`) and the funnel stage is `single_hex_tj`.
  Matrix 52/52; full suite 2328/21/5/0; review follow-ups registered in
  plan §8 (perf indexes, XObject name-shadowing [pre-existing],
  cached-rejection revalidation, literal-escape canonicalization,
  odd-length code attribution, composite-component walk, ttcf offsets).
- 2026-08-14 (Task 12 sealed — Step 7–8 closure): PR #31 merged into
  `task11/slice1-closure` as a true merge commit (`d961342`, red-first
  history preserved). Step 7: `CommitOutcome.decision_chain` records the
  tier decision trail on successful tiered commits (`fallback_chain`
  stays `()` — reserved for true degrades; no by-fable port, no
  `strategy` field until a second Tier 1 strategy exists); the dead
  Track A/B reflow hook was removed after the red pin CAPTURED its
  per-edit warning + spurious status-bar override from the production
  wiring (evidence grade upgraded from agent-reported). Step 8: final
  anonymized staged funnel recorded in the archived plan §8 (the seven
  user-specified survival stages — structural family, ToUnicode-
  acceptable, replay-budget, marked-content, rotated-Tm, source-
  bindable, replacement-encodable — plus the base show counts;
  marked-content and uniform-Tm survival are now explicit funnel
  stages); PITFALLS +1 (dead-hook entry, index 264); plan `git mv`-ed
  to `plans/archive/`. Corpus-unlock follow-ups live in
  `plans/archive/task13-cad-binding-unlock.md`.
- 2026-08-14 (Task 13 step 1 — wrapper-taxonomy census, read-only,
  aggregate-only): replay now captures marked-content wrapper EVIDENCE
  (`McWrapper` table + `ShowOp.mc_stack`, `mc_depth` semantics frozen,
  BDC/BMC oddities never set malformed); taxonomy classifier lives in
  `scripts/wrapper_taxonomy.py` (census-before-code — no admission logic
  in model); funnel gained the `mc_census` aggregate block with a
  data-policy pin test (no document strings in the report). 31-test
  red-first matrix; Codex review round fixed 2 findings red-first
  (exact-shape BDC/BMC operand parsing fail-closed; bare
  `true`/`false`/`null` retained as operands). Corpus result: of the
  10,701 mc-gated shows, **64.2% sit under pure default-visible `/OC`
  layers (admissible)**, 35.8% in the v1 `malformed_pairing` bucket; no
  nesting (depth 1 everywhere), zero semantic wrappers; only 376
  admissible shows also have uniform `Tm` + default state — Priority 2
  (rotated `Tm`) stays the bulk unlock. Recorded in the Task 13 plan §7;
  base funnel stages re-verified byte-identical to the sealed record.
- 2026-08-14 (Task 13 steps 2+3 — Priority 1 marked-content admission):
  the blanket mc gate became a fail-closed taxonomy admission
  (`model/text_commit/marked_content.py`, promoted from the census
  classifier): only default-visible pure `/OC` layer stacks admit, four
  new stable `MC_*` reject codes, splice boundary guard on new
  `McWrapper` byte spans, and the page fingerprint folds the wrapper
  evidence closure (visibility flip / properties re-point / OCG mutation
  between prepare and commit all go STALE_PLAN). 28-test red-first
  matrix (5 proof obligations pinned). Key discovery: PyMuPDF
  `get_ocgs`/rendering are a LOAD-TIME snapshot — `/OCProperties` writes
  don't refresh them; admission + fingerprint parse the SERIALIZED
  catalog instead (PITFALLS, index 266). Step-3 funnel:
  `outside_marked_content` 0 → **6,872** (census-exact), **376 shows now
  clear every plan gate** (was 0), corpus e2e sample 8/8 committed with
  reopen-extraction OK; bottleneck moves to Priority 2 rotated-Tm
  (6,444 `state:trm_not_uniform_scaled`). Adversarial round (Codex +
  serial deep-reasoner workflow) fixed 4 admits-unprovable findings
  red-first: `/D /AS` auto-states (AS-selected OCG → unprovable),
  fail-open `/BaseState` (now deref'd, exactly `/ON`/`/OFF`),
  parse-budget fold asymmetry (structured-surface fold), duplicate
  dict keys (shared parser refuses). 9 more red pins; corpus numbers
  re-verified identical after all fixes.
- 2026-08-19 (Task 13 step 4 census-before-code — rotated-TRM census,
  read-only, aggregate-only): matrix taxonomy of the 6,444 post-P1
  TRM-gate deaths (`scripts/trm_taxonomy.py` classifier — user-space
  shape of `Tm × CTM` + visual baseline direction through
  `transformation_matrix × rotation_matrix`; funnel `trm_census` block;
  70-test red-first matrix). Corpus: **6,417/6,444 uniform rotations;
  6,413/6,417 of those (99.94%) are visual quarter-turn (`right` 6,212;
  6,413/6,444 = 99.52% of all TRM-gate deaths), all on `/Rotate 270` pages, all
  P1-admitted wrapped shows; zero near-miss rounded matrices; predicted
  newly bindable 5,558 (quarter-turn) vs 5,561 (any-uniform — +3
  only)**. v1 scope LOCKED to the quarter-turn family; acceptance for
  the P2 implementation = census prediction exactly (6,413 gate /
  5,558 downstream). Adversarial round (serial 2-agent Attack→Verify)
  fixed 3 findings red-first: `near_miss` diagnostic (rounded quarter
  turns), `ABS_SCALE_FLOOR` in front of the predicted chain (mirrors
  replay's absolute `_EPS` floor), dual-scope predicted counters;
  `/Rotate` folded to a closed 0/90/180/270/`other` vocabulary. Fixture
  pitfall: PDF numbers have no exponent notation — `%g` writing
  `6.12e-17` silently voids the whole `Tm` under a real lexer. Next:
  P2-B red matrix (stable `trm_*` codes, rotated kern axis, directional
  growth proof, page-geometry staleness pins) — plan §7 step-4 record.
- 2026-08-20 (Task 13 step 4 P2-B — rotated-TRM admission red matrix,
  tests only): four new files (`test_text_commit_trm_admission` 44 red /
  1 control, `_trm_tier1_kern` 12 red / 1 control,
  `_trm_growth_directions` 32 red, `_trm_page_geometry` 7 red /
  3 controls — **95 red confirmed before any implementation**) pin SEVEN
  literal `trm_*` codes with fixed gate precedence (absolute
  `trm_scale_below_floor` promoted to its own code), relative-tolerance
  boundaries at three scales, the full /Rotate × quarter-turn-Tm visual
  direction truth table, the new `model/text_commit/transforms.py`
  contract (census `scripts/trm_taxonomy.py` must delegate; no-drift
  probe grid), rotation-invariant text-space kern with successor-origin
  preservation in both visual coordinates (kern-gap `[-2000] TJ`
  fixture), four-direction growth gates through one shared
  `growth_direction`, and prepare→mutate /Rotate //UserUnit/CropBox/
  MediaBox (incl. raw-xref and page-tree-inherited) → `STALE_PLAN` pins.
  Contract details in plan §7. Next: quarter-turn admission
  implementation; acceptance = census prediction exactly (6,413 gate /
  5,558 downstream, SET identity not just counts).
- 2026-08-20 (Task 13 step 4 P2 — quarter-turn admission
  IMPLEMENTATION): red matrix 95→green (104/104 incl. 4 new F3
  invariant pins); NEW `model/text_commit/transforms.py` single source
  (census `scripts/trm_taxonomy.py` delegates); binding gate =
  `admission_verdict` with seven `trm_*` codes; plan geometry rides
  `map_text_quad_to_visual` + directional `_grown_verify_bbox` +
  `PreparedEdit.growth_direction`; verify growth gates direction-aware
  with dict-space conversion (PITFALLS 269: `get_drawings`/
  `get_image_rects` speak UNROTATED page space); fingerprint folds
  resolved page geometry + live visual matrices; funnel gate mirrors
  production with per-code `state:trm_*` slugs + SET-identity
  acceptance block. Replaced-contract pins updated (structural gates,
  replay, audit, census funnel test). Full per-file sweep green.
  Registered follow-up: `scripts/measure_tier_funnel.py` (legacy
  simple-font tier funnel) still models the OLD blanket TRM gate —
  update when that funnel is next used.
- 2026-08-20 (Task 13 step 4 P2 — implementation review round,
  wf_3cb287ec Attack + hand verification after the Verify agent hit the
  session limit): 5 findings — F2 CONFIRMED fixed red-first (admission
  gate now skips replay-uniform shows except `trm_non_finite`, keeping
  the pre-P2 admitted boundary sliver admitted and re-aligning
  funnel↔production); F4 CONFIRMED fixed red-first (fingerprint folds
  numeric `/UserUnit` canonically — MuPDF re-prints integer-valued
  reals as ints, PITFALLS 270); F1 documented (funnel acceptance sets
  are one-directional predicted ⊆ production — fail-loud only); F3
  accepted as documented (~1 ulp axis-path drift, fail-closed); F5
  docstrings corrected (verify re-derives the growth edge; slug is
  token-bound, not threaded). Details in plan §7.
- 2026-08-20 (Task 13 step 5 — funnel acceptance, corpus, --no-e2e):
  SET-identity acceptance PASS at the sealed tip — gate 6,413
  predicted == 6,413 production, downstream 5,558 == 5,558, both
  symmetric differences 0, membership exact; census counters identical
  to the pre-implementation baseline; blanket slug decomposes exactly
  (6,444 = 6,413 admitted + 27 reflected + 4 not-quarter-turn).
  Corpus e2e pass deferred (optional per step-4 advisory — ride the
  rollout-gate work). P2 slice ready for its PR (base
  task11/slice1-closure) — do not push/open until instructed.
  **P2 MERGED 2026-08-20**: PR #34 → `task11/slice1-closure` @ 137a50b,
  all 9 CI checks green, 6 commits preserved unsquashed.
- 2026-08-21 (Task 13 step 6 first half — P3-A replay-index spike,
  branch `task13/p3-replay-indexing`, read-only, zero `model/` change):
  serial analysis round (invalidation census: pull-validation is the
  contract — four mutation classes have NO push signal; checkpoint
  contract: Shape B is necessarily a hybrid), 41-test red matrix +
  two spike prototypes + latency harness (`scripts/replay_index_spike
  .py`, `scripts/benchmark_replay_index_spike.py`), serial
  Attack→Verify review (8 findings, 4 important, all fixed — three
  were measurement-integrity defects gating the census run), corpus
  measurement DONE: **replay is ~90% of the 2.7–4.8 s per-keystroke
  cost on dense pages; honest validated warm lookups are 8–14 ms
  (page-paired prototype-lookup comparison ~310×–430×, standalone spike
  path with pull-validation included, excludes plan/verify/apply/
  render, not a production speedup — see plan §7 post-PR audit
  correction); Shape A (materialized ShowOp table) wins — Shape B
  (sparse checkpoints) REJECTED for v1 on measured memory (3.3×–6.1×
  Shape A's total retained, page-paired).**  4 MiB budget untouched; no
  persistent cache.  Scope verdict + P3-B follow-up order in
  `plans/archive/task13-p3a-replay-index-spike.md` §7.  **PR #35 opened
  2026-08-22** against `task11/slice1-closure`; a 2026-08-22
  post-PR-audit docs-only reconciliation commit corrected the numbers
  above — see plan §7's "Post-PR claim audit correction" record for
  the full derivation. This partially
  addresses the "latency half stays open" item above: the fix is now
  measured and shaped (reuse one replay across bind→plan, then the
  per-generation Shape A table), but nothing lands in production until
  the P3-B slice.

- 2026-08-22 (Task 13 step 6 second half — **P3-B production replay
  reuse, COMPLETE**, branch `task13/p3b-replay-evidence-plumbing` cut
  from the post-PR-#35 closure merge `e71b13e`): one complete bounded
  slice — evidence seam (`model/text_commit/evidence.py`; one coherent
  stream read per prepare feeding bind + stream selection + the
  fingerprint's stream portion), retained Shape A (`ReplayEvidence`
  wraps the production `PageReplay` verbatim), lookup-time
  pull-validation (fresh read + sha256 digest compare before any reuse;
  refused/malformed/unbounded replays can never become evidence),
  renderer-owned single-slot `ReplayEvidenceCache` (engine.prepare stays
  ephemeral), 40-test red-first matrix, serial Attack->Verify review
  (4 findings R1-R4, top 3 independently CONFIRMED, all fixed), and a
  replay-count acceptance harness (`scripts/benchmark_p3b_preview_reuse
  .py`): cold = 1 replay, 30 warm keystrokes = 0 replays (30/30
  validated hits), unsignalled mutations rebuild every time, false
  hits = 0, memory bounded (entry_count pinned at 1, close releases).
  Measured on the synthetic dense page: cold prepare 11.9 s vs warm
  validated prepare p50 31 ms; warm end-to-end render p50 ~3.3 s with
  zero replays — the residual splice/verify/raster share is the next
  P3 lever, explicitly NOT claimed solved. Fences held: 4 MiB budget
  untouched, no admission widening, no persistent/document-wide cache,
  rollout defaults unchanged. Record: `plans/archive/task13-p3b-replay-reuse.md`.
  **Follow-up (from review R1, pre-existing, NOT a P3-B regression):**
  `DocumentFontRegistry` serves cached simple-font capabilities without
  per-lookup revalidation until `bump_generation` (Type0 already
  digest-revalidates) — extend the Type0-style evidence-digest check to
  simple-font cache hits on the engine path; see PITFALLS "Simple-font
  capabilities are served stale within a registry generation".
  **→ CLOSED 2026-08-27** by the Task 13 revalidation slice (entry below).


- 2026-08-23 (Task 13 step 6 third pass — **P3-C preview post-prepare
  latency, COMPLETE**, branch `task13/p3c-preview-postprepare-latency`
  cut from the post-PR-#36 closure merge `f57f590`): the P3-B-named
  residual lever, one complete census->implementation->acceptance
  slice. Census phase-attributed warm `PlanPreviewRenderer.render()`
  on the dense synthetic page: `apply_patchset` (38.7%) +
  `AppliedPatch.revert` (36.8%) = 75.5% of render time, each exactly
  one `Document.update_stream()` call on the ~2.5 MiB content stream;
  root-caused to FlateDecode compression (`compress=1` default, ~540x
  cost vs `compress=0` on an isolated 2.6 MiB stream). Fix: both
  gained a `compress: bool = True` keyword (default preserves every
  existing caller); `PlanPreviewRenderer` alone passes `False` at both
  call sites, since its scratch is never saved or `tobytes()`'d — the
  live commit path (`TieredCommitEngine.commit`) is untouched. 16-test
  red-first matrix, deep-reasoner adversarial review (6 findings
  F1-F6, all independently re-verified, all fixed), and a
  compress-count acceptance harness
  (`scripts/benchmark_p3c_postprepare_latency.py`): every preview
  keystroke = 0 compressed / 2 uncompressed `update_stream` calls,
  live commit keeps its existing >=1 compressed / 0 uncompressed calls
  unchanged (regression guard), memory bounded structurally (stored
  representation size identical across 100 keystrokes — NOT
  `tracemalloc`, which is blind to PyMuPDF's C-side storage, see
  PITFALLS). Measured: warm render p50 874 ms -> 267 ms (~3.3x) on the
  same dense corpus; cold render (replay-dominated) 5.2 s. Fences
  held: no admission/budget/plan-semantics/rollout-default change,
  live document write path untouched. Record:
  `plans/archive/task13-p3c-preview-postprepare-latency.md`. **Named next
  lever (not solved here):** three `page.get_pixmap()` calls + six
  `page.get_fonts(full=True)` scans per keystroke (`capture_page_state`
  + `verify` + the final preview raster), ~92% of the post-fix total.

- 2026-08-23 (**P3-C bridge round, COMPLETE** — same branch, 4 more
  commits `4012114`..`docs`): closed the gaps between the shipped slice
  and the fuller P3-C spec. (1) Extended matrix 16->29 tests: the
  compress flag proven observationally invisible through the REAL
  `render()` for Tier 1 kern+growth, Type0/CID Tier 0/1, visible /OC,
  rotated quarter-turn Tm; plus the suite's FIRST forced V0a-V0d
  verification failures (previously only positively pinned) and
  preview-path injected-failure/raising-verifier revert pins — all
  under `compress=False`, each control leg proving its monkeypatch
  engaged. (2) Committed dual-mode stage census
  (`scripts/benchmark_p3c_stage_census.py`): same-process old-vs-new
  per-stage p50/p95, full primitive counter table, small-page control
  (no reproducible regression), replay contract re-asserted
  (cold=1/warm=0), token identity between modes, working-set snapshots;
  dense warm p50 2,715.8->538.4 ms same-process (5.04x vs predicted
  4.75x — ratio reproduced, absolutes drift with machine state,
  vindicating counts-not-milliseconds). (3) Complete per-file pytest
  sweep at `3c502b4`: 227 files, 0 FAIL. (4) Second adversarial round
  (workflow attack -> skeptical verify, serial): 6 findings B-F1..B-F6
  all CONFIRMED and fixed (control-leg engagement asserts + mutation-red
  proof; plan-record overclaims corrected; nearest-rank p95; machine-
  neutral wording). **Next-lever REFINED by the census:** six
  independent content-stream interpretations per keystroke (3
  DisplayList + 3 TextPage builds inside PyMuPDF's own
  `get_pixmap`/`get_text`, ~99 ms each, none reused — `get_fonts` is
  latency-trivial at ~1.5 ms total, correcting the earlier framing);
  the one-post-patch-DisplayList+TextPage reuse design is the P3-D
  candidate (plan §6c/§8). **Still OPEN from the spec:** the private
  real-PDF corpus census leg (requires a locally provided corpus,
  absent by default) and repo-wide `ruff format --check` (fails on 302
  pre-existing files incl. pre-P3-C ones; the enforced gate is `ruff
  check`, which is clean). `lint-imports` verified 4/4 KEPT locally.

- 2026-08-25 (**P3-C PR #37 CI follow-up, fixed** — same branch, one
  more commit): the single-process CI suite failed
  `test_preview_render_type0_cid_tier1_identical_and_uncompressed`
  (`growth_region_not_blank`) on both platforms (Windows blocking,
  Ubuntu advisory) while every isolated and per-file run was green.
  Proven root cause, not a compress regression: `PDFModel.__init__`
  sets the process-global `fitz.TOOLS.set_small_glyph_heights(True)` in
  the first collected test
  (`test_1pdf_horizontal.py::test_horizontal_edit_and_verify`), the
  caller-supplied text-extraction bbox (the app's own path) becomes a
  fontsize-tall 0.8/-0.2 em box in which the dense-CJK target has no
  strict-majority background colour, and the Tier 1 growth proof
  rejects the `+1 em` candidate identically under `compress=False` and
  forced `compress=True` (a gate on the PageState captured before
  apply, so no compressed byte can influence it). Fix: the Type0/CID Tier 1 pin now uses `REPLACEMENT_SHORTER`
  (Tier 1, `has_ink_growth is False` asserted); growth parity stays on
  the simple-font Tier 1 pin. Production growth proof untouched;
  PITFALLS entry added. **New follow-ups (neither P3-C nor P3-D):**
  (a) suite hygiene — **closed by GATE16-1 (2026-10-12):** `conftest.py`
  pins the production flags (small glyph heights on, quad corrections
  on) at import and around every test, the state CI's single-process
  suite already ran almost every test under; (b) admission gap — under the app's own
  `set_small_glyph_heights(True)`, Tier 1 growth candidates whose
  non-background pixels (ink plus anti-aliased fringe) reach ≥ 50 % of
  the fontsize-tall 0.8/-0.2 em extraction bbox (dense CJK) are
  fail-closed rejected by `_target_background_rgb` on BOTH app paths
  (preview `pdf_controller.py` and commit `pdf_text_edit.py` pass
  `target_bbox=target.bbox`), while `target_bbox=None` callers are
  admitted through plan.py's flag-immune 1.35 em metric quad (why the
  `test_text_commit_trm_*` growth tests stayed green in the same run);
  smallest candidate remedy: sample the majority colour over the
  planner's metric-quad height (or the halo ring) instead of the
  extraction bbox, behind a corpus-backed red matrix.

- 2026-08-28 (Task 13 step 6 fourth pass — **P3-D interpretation reuse,
  COMPLETE**, branch `task13/p3d-interpretation-reuse`): introduced a
  mutation-window-scoped `PageInterpretation` and a renderer-owned one-slot
  `PreStateBaselineCache`. Final hard counts reduced the legacy six page
  interpretations to Stage-A 3/4, Stage-B cold 2/4, and Stage-B warm 1/2
  (unrotated/rotated); each corpus recorded one miss, one store, and 30 hits.
  PNG bytes, plan token, rejection/verifier result, clip, scale, new rect, and
  prepared-plan identity matched the legacy control. The final gate rerun's
  dense-unrotated Stage-A capture share was 0.503762 (GO threshold 0.20);
  retained Python memory stayed
  within the structural bounds. Live commit behavior and rollout defaults are
  unchanged. Record: `plans/archive/task13-p3d-interpretation-reuse.md`.
  **Registered follow-ups — not implemented in P3-D:** (a) prove whether
  `_span_origins` can derive its tuple from the already materialized rawdict;
  (b) prove node rect/quad coverage before replacing full-page interpretation
  with a halo scissor; (c) investigate reuse around `get_drawings()` tracing;
  (d) reduce rawdict extraction-shape/Python-dict construction cost; (e)
  investigate once-per-accept interpretation reuse in the live engine; (f)
  define complete snapshot/reset governance for the process-global
  `fitz.TOOLS` small-glyph, quad-correction, and anti-alias settings.
- 2026-08-29 (Task 13 — **P3-D manual smoke FAIL → rotated-page text-edit
  geometry fix**, same branch): the rotated GUI smoke
  (`docs/history/reports/2026-08-29-p3d-manual-smoke-attempt.md`) exposed
  three pre-existing defects, none introduced by P3-D: the model's public
  text-geometry surface was unrotated dict space while the View is displayed
  space (outlines/hover/click/editor all landed at the unrotated location on
  every `/Rotate 90/270` page — GUI text editing there had never worked);
  an untouched session reported a font override (`"Helvetica"` vs the UI alias
  `"helv"`) and lost the Tier 0 plan; and the plan-preview hook refused rotated
  editors. Fixed at the model boundary (`model/geometry.py` chokepoints,
  `PDFModel` displayed-space wrappers, `edit_text`/`derive_tier0_preview_target`
  entry derotation, legacy insert bounds = `unrotated_page_rect`) plus view
  changes (style-override comparison through `_font_alias`, rotated
  plan-raster + frozen-first-frame counter-rotation through one shared
  `PROXY_COUNTER_ROTATION` table incl. 180°). An adversarial review round
  found and fixed three more red-first (180° frozen frame, font
  pick-and-revert override, legacy clamps vs displayed `page.rect`). Record:
  `plans/archive/task13-rotated-page-text-edit-geometry.md`. **Manual retest
  still owed** (interactive only): the smoke procedure in the report.
  **Registered follow-ups (pre-existing, rotated-*text* proxies too):** (a)
  drag-end rect derivation (`pdf_view.py` mouseRelease ~4979-4991) uses the
  proxy's top-left for 90/180/270 proxies whose anchor is
  `(x1,y0)`/`(x1,y1)`/`(x0,y1)`, so a dragged rotated editor reports an offset
  `new_rect` (derive it from `proxy.sceneBoundingRect()` instead; plain
  click-then-Apply is unaffected, `new_rect` stays None); (b)
  `_clamp_editor_pos_to_page` clamps with unrotated widget dims for rotated
  proxies (fixed round 7: (a) and (b) are done, see the "Rotated-page box
  move" item above); (c) the add-text editor on a `/Rotate` page is drawn at
  `page_rotation` while `add_textbox` inserts with `rotate=page.rotation` in
  unrotated space, so the committed glyphs' on-screen orientation differs from
  the editor's — determine the real orientation with the pixmap-ink oracle and
  pass that rotation from `_create_add_text_editor_at_scene`; (d) the plan
  preview coordinator rasterises `clip | effective_verify_bbox` but the view
  paints the decoded PNG at local (0, 0) and discards `result.clip_rect`, so
  baseline-direction growth shifts the preview (rotation-independent; crop /
  offset by `result.clip_rect` in the controller); (e) the three older
  rotation helpers (`_dict_space_to_visual`, annotation derotate/rotate,
  `add_textbox`) should route through `model/geometry` thin wrappers; (f) the
  model geometry surface now round-trips through MuPDF float32 rects/points at
  `/Rotate 0` too (no exact-equality test exists; short-circuit at rotation 0
  if one ever needs byte identity); (g) `PDFModel._normalize_text_for_compare`
  is still missing (below).

### Task 14 P4 — Type0 hit-rate (census-gated)

- 2026-08-31 (**P4-B Fix A complete, stacked implementation**): V0c no longer
  treats a source substring anywhere in the spatial halo as proof that the
  target survived. It retains replacement extraction, then replays the patched
  stream and proves exactly one target `Tj`/single-string `TJ` at the declared
  splice with byte-identical decoded operand. Neighbor bytes and origins remain
  independently pinned; malformed/refused replay fails closed. Fix B and
  positive-hscale admission landed on subsequent stacked branches.


- 2026-08-31 (**P4-B Fix B complete, stacked implementation**): Tier 1 now
  samples target background from a planner-derived, flag-immune font-metric
  quad while leaving the caller bbox untouched for origins, halo, growth edge,
  occupancy, and raster probes. Dense-CJK positive growth now agrees with
  `set_small_glyph_heights` on/off across `/Rotate 0/90/180/270`; vector,
  image, shading, boundary ink, and invisible white-on-white targets remain
  fail-closed. The production admission gap recorded at lines 927-938 is
  closed; process-global `fitz.TOOLS` test hygiene was closed by GATE16-1
  (2026-10-12, `conftest.py` pins the production flags).

- 2026-08-31 (**P4-B1 complete, stacked implementation**): positive finite
  horizontal scale is admitted with one raw/effective displacement contract.
  Raw advances remain token/kern inputs; fallback, Tier 1 growth, and metric
  background extents use `raw × Th`; TJ kern compensation is hscale-free
  because the common Th cancels. Zero/negative/non-finite values fail at the
  planner. The sealed-corpus rerun reattributed all 877 former hscale-only
  doc_0 shows to source-bindable (5,934 → 6,811), moved 88 TJ+hscale shows to
  TJ-only (42 → 130), and left unrelated/page-eligibility counters unchanged.
  **Reconciled 2026-09-01 after the duplicate-source-painter gate landed**
  (same sealed corpus, `--json --no-e2e`): `source_bindable` is unchanged at
  6,811, so the 877-show hscale figure stands. What changed is downstream —
  the new `duplicate_painter_only` bucket takes 187 doc_0 shows, so
  `all_gates_pass` is **6,624**, not 6,811, and `tj_array_only` drops 130 →
  112 (18 TJ shows now lose on duplicate as well and fall to `other`).
  `hscale_only` remains 0. The census output was privacy-scanned: no document
  text, basefonts, resource names, file basenames, or non-ASCII values.
  Augmentation Safety remains NO-GO; no font mutation or `store_shrink(100)`
  path was added.

- [ ] **`interpret_page` dirties the document on every rotated-page verify or
  preview** (filed 2026-09-04 from slice 2; pre-existing, not introduced
  there). `model/text_commit/interpretation.py:105-112` opens a
  `set_rotation(0)` … `set_rotation(old)` window to build a derotated display
  list; measured, `Page.set_rotation` flips `doc.is_dirty` False→True and
  restoring the original rotation does NOT restore the flag. So a read-only
  verification or preview on a rotated page leaves the document looking
  modified. No known user-visible impact today (nothing in the app reads
  `is_dirty`), but it is a landmine for any future unsaved-changes prompt, and
  it is the reason slice 2's page frame is computed rather than captured.
- [ ] **Simple-font glyph route for the exact painter geometry arm** (filed
  2026-09-04, P4-B2 production slice, closing docs). The exact arm
  (`plan.duplicate_source_painter_detail`'s exact-first composition,
  `model/text_commit/plan.py`) addresses only the CID population: a
  simple-font target or twin still falls back to the pre-slice advance-quad
  path unchanged, a stated residual (removing it would refuse every Latin
  document whose target word appears twice in the same font, unmeasured
  regression). Follow-up: a simple-font glyph route, TrueType
  `cmap`/`Encoding` → gid, feeding the same `glyph_unit_box` bound
  `glyph_boxes.py` already has for CID fonts.
- [ ] **The 105 sealed-corpus `glyf_degenerate` glyphs are unmeasured beyond
  their count** (filed 2026-09-04, P4-B2 production slice, closing docs).
  The sealed run's `production_ambiguous.glyf_degenerate = 105` (of
  `twin_rows = 22,708`) falls to the reach path — fail-closed, so it costs
  Value not Safety — but what these glyphs actually are is unconfirmed on
  the sealed corpus; the working hypothesis (from `glyph_boxes.py`'s
  `glyf_degenerate` slug, `GLYPH_BOX_REASONS`) is a zero-area point box on
  a glyph whose `glyf` entry has data. Needs its own probe against the
  sealed corpus's fonts to confirm or correct that hypothesis before
  deciding whether it is worth recovering.
- [ ] **P4-B2 benchmark comparisons are machine-state sensitive** (filed
  2026-09-04, closing docs; not a defect, a standing caveat for whoever
  reads a P4-B2 benchmark number next). `scripts/benchmark_p4b2_admission.py`
  (commits 5+6) and this closing commit's own same-session PERF re-run both
  show absolute millisecond figures — and even one non-gate cold p95 —
  swinging by roughly 2-3× across separately-run sessions on the same
  machine (plan's §5 "Commit 7" logbook). Only same-session, same-machine
  ratios (like the §3.6 PERF gate) are load-bearing; a cross-session
  absolute number in any P4-B2 doc is context, not a commitment. No fix is
  proposed — this is a note to whoever next compares a P4-B2 benchmark run
  against an old one, not an action item with a design.

- [ ] **Re-encode a successful commit's new bytes under the original filter
  chain (deferred, filed 2026-09-04 alongside the exact-rollback close
  above).** A SUCCESSFUL Tier 0/1 commit's `apply_patchset` still writes the
  patched stream via a fresh `update_stream(new_bytes, compress=True)` —
  the NEW bytes land as MuPDF's own chosen encoding, never re-encoded under
  whatever filter chain (Flate+Predictor, ASCIIHex+Flate, indirect
  Length/Filter, …) the stream originally used. `restore_stream_storage`
  only ever restores a stream to bytes it has ALREADY seen (a captured
  pre-/post-commit snapshot) — it has no way to re-express brand-new
  spliced content under an arbitrary original filter chain. Out of scope
  for P4-B2; no known correctness impact (decoded content, fingerprints,
  and every reader here are storage-encoding-agnostic), just a fidelity
  gap for a document whose producer or a byte-level diff tool cares about
  the exact filter chain of freshly-edited content.


- 2026-08-30 (Task 14 P4 candidate census, review-corrected): the
  replacement-encodable funnel's 100% value is only a self-proxy. Among
  already-bindable `doc_0` shows, just **15.5%** of the document's
  corpus-union characters are encodable in that show's font today (CAD seed
  10.3%; fullwidth digits/punctuation 4.1%), so a character copied from
  elsewhere in the drawing fails the encoding gate about 85% of the time.
  Commit 3b's all-face proof found 48 strict exact and 95 shared-program
  `doc_0` fonts. The shared-program rule admits byte-identical TTC
  `glyf`/`loca`/`hmtx` programs only when every face agrees on the requested
  character's GID. Those 143 eligible fonts contain 4,292 bindable shows.
  The Commit 3c Codex finding is closed: shared-program admission now also
  pins `head`/`hhea` interpretation fields, fails closed over every unexcluded
  table's presence and bytes, and requires per-GID glyph/metric agreement;
  the 2026-08-31 census numbers were unchanged.
  Unit B is 3,326.47 augmentation vs 127.00 hscale vs 12.29 whole-`TJ`
  show-equivalents, so augmentation leads hscale by 26× on value.
  The strict unique-face row remains 0 and the unrestricted upper bound
  remains 5,006.08. The mutation-premise matrix passed serializer, descendant
  rewrite, KEEP reopen, raster identity, multi-object revert, cross-page
  staleness, and AES-256 gates. Cache visibility is the blocker: in-place and
  descriptor-repoint/new-xref rewrites stay invisible; reopen works; only the
  process-global `fitz.TOOLS.store_shrink(100)` refreshes the same handle, and
  the single-threaded probe cannot prove worker exclusion during that flush.
  **Safety is NO-GO, so Priority GO is hscale.** If coordinator-level
  exclusion or a non-global same-handle refresh later flips Safety, the same
  corpus numbers make augmentation the pick. The 1,642 bindable shows on
  unproven fonts remain a candidate-list item for P4-B.
  Separately, hscale leads Unit A at 877 newly bindable shows versus whole-`TJ`
  42. (2026-09-01 note: "bindable" is the binding funnel, which the
  duplicate-source-painter gate sits downstream of. It is unchanged at 6,811;
  end-to-end admission on the same corpus is 6,624 — see the reconciliation
  in the duplicate-painter entry above. The 877/42 comparison between the two
  candidate units is unaffected, since both are measured at the same stage.) Relaxing the unchanged 4 MiB replay budget exposes a **16,549**-show
  stage-loss upper bound, but those shows can still fail downstream gates, so
  the bound belongs to neither Unit A nor Unit B. Budget relaxation stays the
  §9 item (`TODOS.md:473`): its latency half remains open. Record:
  `plans/archive/task14-type0-augmentation-census.md` §7.
  Fresh artifacts persist zero malformed-replay pages/shows, zero shared-
  content-stream pages/shows, and zero unreadable-content pages in both corpus
  documents. The census rejects all three conditions structurally, uses a
  one-pass fail-closed stream-owner index, and closes ToUnicode reject details
  over the 15 code-authored literals plus `missing_detail`.
  P2 confirms `xref_set_key(..., "DescendantFonts/0/DW", ...)` destroys the
  array, so descendant mutation must use parse → modify → serialize. P9
  confirms an earlier Tier 0 command's undo refuses stale after font mutation
  and leaves the document unchanged.

#### Pre-existing defects discovered incidentally during P0-C (register only; not in P0-C's scope)

- `PDFModel` has no `_normalize_text_for_compare` method. Referenced by
  `controller/pdf_controller.py`'s `_resolve_cross_page_move_source_span_id`
  (its ambiguous-multi-candidate ranking path, reached when
  `find_overlapping_runs` returns more than one span for a cross-page
  move's source rect) and by `test_scripts/test_track_ab_model_regressions.py:28`.
  Found 2026-08-12 while writing P0-C phase 1's cross-page-move test;
  worked around there with a single-token target text (word-boundary
  tokenization guarantees exactly one candidate span, avoiding the buggy
  path) rather than fixed, per the standing scope-freeze discipline.
  **Controller side fixed (round 7, HIST-3):** the controller now ranks
  with its own `_normalize_run_text` (pinned by
  `test_cross_page_move_source_resolution_ranks_overlapping_candidates_by_text`).
  Still open: the script-style `test_track_ab_model_regressions.py:28` helper
  (not pytest-collected) calls the missing model method.

## Task 16 — Legacy-path fidelity, found by manual test (2026-09-04)

Queued **after** everything already scheduled above. Found while manually
testing `task15/p4-b2-exact-painter-geometry-admission` on
`test_files/[HVAC_DWG_PDF]` page 1 (unrotated). None of these
are regressions from that branch: the app ships `engine="legacy"`,
`max_tier=0` (`model/text_commit/dto.py:210-212`), populated only by
`TextCommitSettings.from_env` at `main.py:98,143`, with **no GUI toggle and no
QSettings override** in `view/` or `controller/` — so the tiered engine and the
P4-B2 admission gate never execute for a real user. Full evidence in the
session memory note `project-legacy-engine-is-the-shipping-default`.

Reproduction facts, all measured (not inferred):

- Synthetic bold in Office-exported CJK PDFs is a **duplicate painter pair** —
  `get_texttrace()` gives `type=0` (fill, seqno 10) plus `type=1` (stroke,
  lw 0.702, seqno 11) over the same glyphs, because 標楷體
  (`DFKaiShu-SB-Estd-BF`) has no bold face. Span `flags=8`: **the bold bit is
  not set**, so flag- or name-based bold detection misses it entirely.
- Legacy commits fill-only and drops the stroke twin → bold silently vanishes.
- Legacy paragraph mode treats a whole table row (cells sharing a baseline) as
  one paragraph → sibling cells `[SITE_SHORT]`/`[CLIENT_ACRONYM]` were swallowed outright.
- Tiered + **strict** refuses both with zero mutation (verified AFTER==BEFORE):
  title → `type0_tounicode_unparseable`, table row → `multi_span_target`.
  Non-strict tiered falls back to legacy and reproduces the identical damage,
  so any re-test **must** set `TEXT_COMMIT_STRICT=1` or refusal and damage are
  indistinguishable.

### T16-1 — Surface the degradation the model already reports (no dependency; gates T16-3's default flip)

**DONE 2026-09-05** (commit `bdea104`, plus cross-page follow-up in same commit).
`CommitOutcome` already carries
`status=DEGRADED_COMMITTED, tier=TIER2_LEGACY,
warnings=('legacy_engine_fidelity_untracked',),
degraded_reason='legacy_redact_reinsert'`. The View never shows it, so a user
only catches lost bold/structure by eye. Wire it to a non-blocking notice.
Smallest item here and it does not change any fidelity behaviour — do it first
so later items are observable. "Refuse loudly rather than degrade quietly."

Added `PDFController._is_legacy_baseline_degrade` (checks status and degraded_reason),
`_legacy_baseline_degrade_message` (non-blocking toast naming the engine + untracked bold/structure),
and `_notify_legacy_baseline_degrade` with shared dispatch logic. Two call sites:
`edit_text()` (after the `_is_notifiable_degrade` check — mutually exclusive by construction
per the legacy commit chain), and `move_text_across_pages()` (own gate with same helpers,
red-first pin: `test_cross_page_move_surfaces_source_degrade_under_legacy_engine`, deleted 2026-11 with the legacy engine option and this whole branch, `plans/retire-legacy-engine-option.md`).
Acceptance: every legacy redact+reinsert commit surfaces exactly one notice per edit/move.
Pins: `test_scripts/test_text_commit_degrade_visibility.py` (22 passed); cross-page regression
sweep (11 passed).

### T16-2 — Paragraph mode must not span table cells (no dependency)

**DONE 2026-09-05** (commits `2ba237e` + `0f8658c` + `11f6ee2` + `40284c2` + `fcda7f6`;
`model/text_block_parsing.py::_build_paragraphs`, tests in
`test_scripts/test_paragraph_table_cells.py`). A block is now split into
sub-paragraphs by three geometric rules — an intra-PyMuPDF-line cell cut at
`_CELL_GAP_RATIO = 0.80` x font size, a same-baseline re-join at
`_SAME_BASELINE_GAP_RATIO = 3.0` x font size (MuPDF opens a new "line" at every
positioning jump), and transitive column grouping at
`_COLUMN_OVERLAP_RATIO = 0.50` x-overlap. HVAC page 1 block 6 now yields the four
real cells instead of one row-wide paragraph. Measured evidence and the rejected
alternatives are in `plans/archive/task16-legacy-path-fidelity.md` (Log, 2026-09-05).

Red-first baseline (7 tests): 4 failures on cell-split expectations, 3 guard pins
(ordinary word gap, vertical block, wrapped paragraph). Green: all 7 + paragraph
touching suite (269 total). Review round 1 (11f6ee2): one real defect — vertical
exemption was gated inside `_block_paragraph_units` only, so `_build_paragraphs`'s
rule (b) still split vertical blocks (measured 692 blocks shredded on HVAC; page 4
b167 wrapped title 1→2 paragraphs, page 17 greedy merge 12 orphans across 2 blocks).
Fixed by extracting `_block_splits_cells(block_runs)` and calling it at both sites;
control-flow bug not a tuning one. Review round 2 (40284c2/fcda7f6): two findings —
(1) predicate-consistency hardening: passed `split_cells` into `_block_paragraph_units`
rather than calling twice (agreement by construction); (2) widened `VERTICAL_PAGES`
pins from (4,17) to (3,4,5,17) to cover measured shredding on pages 3/5 (46→51,
48→54 blocks). Both reviews verified red-first before fix. Final suite: 219 passed /
1 skipped / 5 xfailed over paragraph+text_block+text_extraction+char_run+edit_text;
50 more on remaining paragraph-touching files (50 rounds, geometry stability, etc);
ruff+mypy clean.

**Known miss, deliberately shipped.** The two gap populations overlap: 1.pdf's
per-word prose gaps reach 2.42x while genuine same-baseline cell boundaries go
down to 1.40x, so no threshold separates them. `_SAME_BASELINE_GAP_RATIO = 3.0`
resolves it in the prose-preserving direction, which leaves tightly-set
label/value pairs in one paragraph — e.g. HVAC pages 2+ `Revision No.` | `Bb`
(2.10x) and `審查結果` | `□同意認可(Code1)…` (2.11x): editing the label in
paragraph mode still redacts the value. Separating those needs a signal beyond
gap-to-font-size (ruling lines from `page.get_drawings()`, or a per-page column
model). Not scheduled; revisit if a manual test hits it.

### T16-3 — `parse_tounicode_strict` v2: array-destination bfrange (no dependency)

**Status:** All criteria DONE 2026-09-05.

`model/text_commit/cid_fonts.py:412` used to refuse the
`<lo> <hi> [<d1> <d2> …]` form (legal per PDF 32000-1 §9.10.3) because an
earlier adversarial round caught the legacy parser fabricating mappings for it
(`wf_a084d864-566`). Corpus impact is small by count but dominant by reach:
HVAC 260/261 Type0 fonts parse OK and **the single failure is the 標楷體 body
face**; `01_報告書.pdf` has exactly one Type0 font and it fails. Until this
lands, tiered cannot touch the main CJK face of either corpus document, so this
outranks further admission-gate work — the gate is already better than what
real documents can reach.

**Acceptance criteria.** The default flip is part of this item, not a follow-on:
unblocking the parser is worthless while the engine that uses it stays off for
every real user.

1. **DONE 2026-09-05** (commit `58e21f5` + docs `209574f` + correction `b63fafc`).
   Array-destination bfrange (`<lo> <hi> [<d1> <d2> …]`) now parses well-formed arrays
   exactly and refuses malformed ones under 8 new code-only details. Red-first
   against the current `type0_tounicode_unparseable` refusal: 7 new tests, all
   failed before implementation (`7 failed, 7 passed`), all green after. Corpus
   impact measured: HVAC 261/261, `01_報告書.pdf` 1/1 Type0 fonts parse OK.
   Verification: `test_text_commit_cid_hex_tj.py` 70 passed; dependent suites
   150 + 339 passed (cid_fonts tests + 11 suites); ruff + mypy clean. Review round 1
   (209574f/b63fafc): two doc-only findings on ARCHITECTURE.md parenthetical
   (retired blanket refusal statement, corrected false claims) — no production code
   changed. Red-first guard tests: 2 new tests, both failed on HEAD, green after.
2. **DONE 2026-09-05** (included in `58e21f5`).
   The fail-closed property that motivated the v1 refusal is preserved. v2 validates
   destination array length against the `<lo>`–`<hi>` span and refuses on any mismatch,
   short array, or non-UTF-16BE destination. Deliberately malformed arrays still refuse
   (pinned: array-element-count mismatch, unterminated/nested/unopened bracket, non-hex,
   empty, non-strict UTF-16BE, source-code position; 8 new code-only details). Legacy
   parser striding-over behaviour is excluded by construction.
3. **DONE 2026-09-05** (measured by same scan).
   Corpus funnel moved to HVAC 261/261 and `01_報告書.pdf` 1/1 Type0 fonts
   parsing OK (from 260/261 and 0/1 respectively). Census assertion closed in
   `test_glyph_overlap_census.py` (now uses well-formed then length-mismatched array).
4. **DONE 2026-09-05** (flip at `ed55b35`; review round 1 at `1dd3bc1` and
   review round 2 the same day — see the sub-bullets below for what the two
   reviews changed). `TextCommitSettings.engine`
   default flips `"legacy"`
   → `"tiered"`, demoting
   `TEXT_COMMIT_ENGINE` to a kill switch — `TEXT_COMMIT_ENGINE=legacy` must
   still work, and a test must pin it. Rationale (agreed 2026-09-05): a user
   cannot judge which engine to pick, and fidelity-preserving commit is not
   something they should have to switch on. `max_tier` stays `0`; Tier 1 is a
   separate gate, not part of this flip.
   - **Gated on T16-1.** `strict` stays `False`, so a flipped default means
     tiered refuses and falls back to legacy *silently* unless the degradation
     notice exists. Today's behaviour is equally silent, so this is not a
     regression — but the flip is the moment the fallback becomes the common
     path, and shipping it unannounced would bury exactly the failure this
     whole task came from.
     **Review round 2026-09-05:** as shipped at `ed55b35` the fallback was
     *not* silent — the Task 12 P0-C pre-commit consent modal fired on
     essentially every ordinary edit (measured 12/12 across three real
     fixtures; 20/20 in the latency A/B), i.e. a blocking `QMessageBox`
     **plus** the T16-1 toast per edit. The Task 12 endorsement covered
     cross-page moves only. The gate is now an opt-in,
     `TextCommitSettings.confirm_degrade` / `TEXT_COMMIT_CONFIRM_DEGRADE=1`
     (default off), which restores the premise this criterion was accepted
     under. Stated at its real frequency so it is not rediscovered as a
     surprise: the T16-1 notice that replaces the modal fires at the *same*
     rate the modal did — the same Tier 0 reject rate drives both — so what
     ships is **one 5 s non-blocking warning toast per text edit**. That is
     this criterion's own T16-1 gating working as intended, and the rate
     falls on its own as Tier 0 starts accepting (T16-3 parser, then T16-4). Two more review fixes landed with it: `REJECTED_UNSUPPORTED`
     (the newly-live signed/widget-page reject) now has a user-facing
     message instead of vanishing silently, and
     `page_has_widgets_or_signatures` is fail-closed in both halves and
     catches `fitz.mupdf.FzErrorBase`. The GUI-integration pins the flip
     commit added (`test_no_jump_editor_geometry.py`,
     `test_multi_tab_plan.py`, `test_cross_page_text_move.py`) are reverted:
     the modal was the reason they hung, so the shipped default is again
     covered end to end.
     **Review round 2 (2026-09-05), two more newly-live surfaces:**
     (a) `page_has_widgets_or_signatures` read `/SigFlags > 0` as "signed",
     but that flag only *declares that signature fields exist* — PyMuPDF
     writes `3` for a never-signed placeholder — so any unsigned contract
     **template** became uneditable on every page, with a refusal message
     that was false on both of its clauses. It now requires a `/FT /Sig`
     field with a non-null `/V`, fail-closed at every unreadable step.
     Round 9 (PYMU-SIGFLAGS-1): the probe no longer short-circuits on
     `get_sigflags() <= 0` (`-1` = key absent, but the file may still be
     signed), so a signed file without `/SigFlags` keeps the append-only save.
     Round 10 (F10-SIG-1): an indirect `/Fields N 0 R` / `/Kids N 0 R` array
     is resolved instead of read as "unparseable" (which had made unsigned
     forms such as `test-large-file.pdf` uneditable on every page), and
     `/Fields` is read by key, not regex-matched out of an inline `/AcroForm`.
     (b) Tier 0 patch-replay undo became live and its `STALE_UNDO` refusal
     was mute: `PDFController.undo()/redo()` discarded `CommandManager`'s
     `False` and `_edit_result_to_message` had no branch for
     `STALE_UNDO`/`STALE_PLAN`, so an ordinary two-edit-then-undo sequence
     left the undo button lit on a stack that never moved again and said
     nothing.
   - **Follow-up, not done here:** there is no in-app kill switch. Both
     `TEXT_COMMIT_ENGINE=legacy` and `TEXT_COMMIT_CONFIRM_DEGRADE=1` require
     an env var and a restart. A Settings-UI surface for the text-commit
     flags is its own item (register under a future settings task).
   - **Follow-up, not done here (review round 2):** a `STALE_UNDO` refusal
     now speaks, but the undo stack is still *wedged* by it — the command is
     deliberately retained (pinned contract:
     `test_text_commit_boundaries.py::test_stale_undo_...`), so every command
     below it stays unreachable and the button stays enabled. Deciding what
     undo should do after a stale inverse patch (snapshot fallback? drop the
     tail? disable the button?) is its own design item.
   - Interactive edit latency measured before/after **in the same session on
     the same machine** (prior benchmark comparisons of identical code swung
     1.8×–3× across sessions and are not admissible evidence). Tiered adds a
     `prepare_plan` per edit; the keystroke/preview path must not regress
     visibly.

### T16-4 — Tandem commit for synthetic-bold painter pairs (depends on T16-3)

The real fix for the reported bold loss, and a **new capability, not a bug
fix**. `plan.py:1006` rejects any `render_mode != 0` as
`UNSUPPORTED_TEXT_STATE`, so the stroke twin can never be patched; editing the
fill run alone would leave a stale stroke ghost, which is exactly what the
duplicate-painter gate exists to refuse. Requires committing both painters of a
pair together. Largest item; do not start before T16-3.

**Premise corrected 2026-09-05 (design panel, three independent designs + two
judges):** the fixture has **no** fill/stroke painter pair — zero `1 Tr` in the
file. Each bold run is a single `2 Tr` show (`w = size/35`, `[<hex>] TJ`) that
`get_texttrace()` splits into two device spans. Retargeted scope: admit
`render_mode == 2` for single-string shows with a proven stroke ink bound
(pen is USER space: outset by half-pen under the CTM, not `Tm`; miter factor
`max(miterlimit, 0.5)` at the duplicate-painter reach branch), and admit
single-item `TJ` arrays, since `NOT_SINGLE_LITERAL_TJ` fires before the
render-mode gate for every one of the nine fixture shows. Two-item kerned
arrays stay Tier 1. Full plan with evidence, gates and red-first steps:
`plans/task16-4-tandem-bold-commit.md`.

**Expanded 2026-09-06 into T16-4X — glyph-coverage expansion**
(`plans/task16-4-glyph-coverage-expansion.md`; the tandem-bold plan is its
slices S1/S3). Census of the same day, measured not inferred: every one of
the 292 identity edits that reach the planner on four fixtures refuses
`not_single_literal_tj`; behind that gate **100 % of Office-exported shows**
are wrapped in `/P <</MCID>>` structure marked content that the Task 13
gate refuses as `mc_wrapper_not_pure_layer` (271/271 sampled shows, called
directly); 12 % of Office arrays are kerned, and the kerns are intra-word
pair kerns (288 boundaries inside words vs 20 word-gap kerns); Type3 is 65 %
of one fixture and 0 elsewhere; invisible text (`3 Tr`) is 334 shows on the
402-page fixture, where legacy re-inserted *visible* glyphs (the consented rebuild keeps `3 Tr` since round 17, F17-COL-2). Slices in order
(after the same-day adversarial review, wf_86b97cfb-496): S0 instruments
(both funnel scripts mirror pre-Task-13 gates and must call production gates;
`decode_literal_string` keeps a bare CR/CRLF raw where MuPDF reads one 0x0A),
S1 single-item `TJ` at **both** `NOT_SINGLE_LITERAL_TJ` sites (the CID leg's
hex-only check refuses every Type0 `[<hex>] TJ` too) + mode-2 pen proof, S2
render-inert marked content (struct/artifact/bare BMC), S7 invisible text,
S4/S5 (kerned `TJ` run binding with kern-sum collapse; fragment splice inside
one string — ordered by S0's measurements), S6 Type3 (MuPDF quantises the
advance to integer 1/1000 units — admit only integral `a·w·1000`), S3 stroke
bound at the duplicate gate last (smallest yield, riskiest, changes two named
p4b2 pins), docs. Zero-corpus
classes (mode 1, `'`/`"`, rise,
`/Differences`, Identity-V, CFF, non-Identity CMaps) stay refused by name
and are registered in the plan's §8. Ceilings registered there as T16-7
(Tier 1 default), T16-8 (`strict` default), T16-9 (Form XObject targets).

**S0 done 2026-09-06:** `pdf_lexer.py::decode_literal_string` bare EOL fix (CR/CRLF → 0x0A); `measure_tier_funnel.py` production-gate replacement (bind_source_text + prepare_tier0_plan, CID leg inherited by funnel); `audit_tier_coverage.py` production admission calls (`admit_show_wrappers`, `admission_verdict`); `census_show_shapes.py` promoted with `--pages` sampling; S4/S5 Step 0 measurements (run-binding 48.3 % aggregate PASS, word-fragment 20.1 % aggregate PASS / 8.5 % on CJK fixture FAIL — S5 follows S4); docs `PITFALLS.md` entries for operator-gate masking, bare EOL, audit staleness, font-resource collision, q/Q scoping, pixel quantization, whitespace skipping; PITFALLS_INDEX regenerated (367 entries). S0 review fold landed (census tests in-process, audit verdict order = production order with PAGE_GEOMETRY_UNSUPPORTED first, census CLI guards/privacy/close, shared `PageReplay.wrappers_for` + `transforms.page_visual_frame_or_none` chokepoints, funnel plan stage on `prepare_plan(max_tier=0)` with per-document ReplayEvidenceCache) and S0-b (page-scoped font lookup in DocumentFontRegistry) landed red-first. S0 fold 2: verify.py page-scope fix, instrument memoisation, ARCHITECTURE and Step 0 pitfalls landed. S0 fold 3 (2026-09-07, from seven finished review-finder reports after the reviewer itself was rate-limited): census reads `/DescendantFonts` and `/Differences` through the production parsers and gives kern-only `TJ` arrays their own `items=0` class; audit reports the quote operators as `unsupported_show_operator` (production order); funnel buckets palindromes before bind and asks `prepare_plan` on frame-unprovable pages instead of mirroring the gate; stale pitfall fix references corrected; hygiene follow-ups registered in plan §8.6 (PITFALLS_INDEX: 371 entries).

**S1 landed 2026-09-08:** the operator gate now admits a single-item `TJ` (at both emission sites, including the CID leg's hex-only scope) and a `render_mode == 2` synthetic-bold show behind a PROVEN stroke pen (`plan.tier0_show_gate`, `_prove_stroke_pen`); a leading kern before the one admitted item, a re-lex failure, and a multi-item array each get their own code (`TJ_LEADING_KERN_UNPROVEN`, `TJ_ITEM_RELEX_FAILED`, `TJ_MULTI_ITEM_ARRAY`) rather than sharing `NOT_SINGLE_LITERAL_TJ`; mode 1 and modes 4-7 stay refused structurally, mode 3 (invisible) is refused only until S7, and an unprovable or too-wide stroke pen refuses `STROKE_BOUND_UNPROVEN`/`STROKE_BOUND_TOO_LARGE`. Measured on office-report-23p (2237 shows): `not_single_literal_tj` is gone from both instruments and `plan_survivors` is still **0** — the dominant refusal moved to `mc_wrapper_not_pure_layer` (audit 1959/2237 = 87.6 %, funnel plan stage 133/180 = 73.9 %) alongside `tj_multi_item_array` (audit 278/2237 = 12.4 %, funnel 47/180 = 26.1 %), confirming S1 and S2 must land together exactly as predicted. The S2 dependency is demonstrated on both fixtures, by different instruments: the funnel/audit numbers above for office-report-23p, and — since neither instrument has a page-selection flag for the 50-page CAD fixture — a dedicated fixture-pins module (`test_scripts/test_text_commit_s1_fixture_pins.py`) for CAD, which found all ten of the fixture's single-item bold targets sitting inside a struct-content wrapper (not the fixture's `/OC` layers) and refusing `mc_wrapper_not_pure_layer` too. A same-day, two-reviewer review fold found and fixed nine defects in the landed slice (an ExtGState/`w` pen-resolution ordering defeat, an undefined-join/sub-minimum-miter-limit admission gap, a malformed-operand read as "unchanged", a `page_fingerprint` gap over the ExtGState table, a missing twin-side stroke outset at the duplicate-painter gate plus its own ordering fix, a mislabelled Tier 1 splice kind, and two instruments double-counting an admitted shape) — full write-up in `plans/task16-4-glyph-coverage-expansion.md` §8.7 and `docs/ARCHITECTURE.md` §10.1.8; the docs-agent failure note from the interrogation round is not repeated here (process, not project).

**F6 closure 2026-09-20:** an independent Astra medium peer rechecked all
nine S1 review items; 391 targeted S1/review tests, Ruff, and mypy passed,
with no code changes required. The known full-suite Qt printing failure
remains unclaimed and is tracked under T16-6.

**S10 landed 2026-10-23:** a page whose /Annots array holds an inline annotation dictionary (no indirect reference; PyMuPDF `page.annots()` raises `AttributeError` on it) is now refused with `annotations_not_indirect` in `prepare_plan` (with backstops in `TieredCommitEngine.prepare`, `commit` and the plan preview) instead of the error escaping the engine. One strict reader (`inspect.annotation_entries`, `require_indirect_annotations`, `InlineAnnotationError`); `page_fingerprint` stays total (the `first_widget`/`next` walk in `_widget_entries` is guarded by `except (RuntimeError, ValueError, fitz.mupdf.FzErrorBase)`, every widget row falling back to a `(0, 0, 0, 0)` rect, so a widget /Parent cycle cannot raise out of it) and no longer collides two inline annotations; `require_indirect_annotations` types an unreadable `annot_xrefs()` read as `InlineAnnotationError`, so correctness does not rest on the widget gate running first. Indirect pages and inline Link/Popup pages are unchanged. The rebuild is not offered for it. Plan: `plans/task16-4-glyph-coverage-expansion.md` S10.

- [ ] `model/tools/annotation_tool.py` `get_all_annotations` and `toggle_annotations_visibility` iterate `page.annots()` unguarded and raise on a page with an inline /Annots dictionary (annotation panel); give them the same typed handling or a guarded read.
- [ ] `annotations_not_indirect` is not gated in the model: `pdf_text_edit.edit_text` sends any tiered refusal with `allow_rebuild=True` (including the consented cross-page move) to the legacy rebuild, and only the View's rebuild button is hidden (`_NOT_REBUILDABLE`). Restyle, drag, delete and multiline edits on such a page surface an earlier, rebuildable code. Hiding the button is a conservative fail-closed choice: `_save_overlapping_annots` cannot snapshot inline dictionaries, but annotation loss from `apply_redactions` has not been shown (a probe with the production redaction flags kept inline Square, Text and FreeText annotations). Owner decision: extend the `pdf_model.edit_text` hard-reject boundary to this code, or leave it.
- [ ] An INDIRECT annotation with no `/Rect` makes `prepare` refuse with `verification_failed: annotations changed` (`annot.rect` reads `(2147483520, 2147483520, 2147483520, 2147483520)` before the content-stream write and `(2147483520, 2147483520, -2147483648, -2147482624)` after; the annotation object is unchanged, and HEAD reads the same). A safe negative under a misleading code, and the rebuild is offered for it. Follow-up: normalise degenerate rects in `inspect._walk_annotation_rects`, or refuse a listed annotation with no `/Rect` under a page-shape code.

### T16-6 — Test suite has no hang protection (register only, found 2026-09-05)

`pytest-timeout` is not installed, so a test that opens a modal or deadlocks
stalls the whole 30-minute run with no output (seen twice during T16-3: a real
`PDFView` fixture blocking on the consent dialog, and a Qt abort in
`test_page_reorder.py` when a second pytest ran concurrently). Interim
mitigation that works today: `-o faulthandler_timeout=300` dumps the stuck
stack. Proper fix: add `pytest-timeout` to the dev extras and a per-test
`timeout` in `pyproject.toml`; run full suites one at a time.

### T16-5 — Lossy font token on the protected-span replay path (register only)

Not the cause of the reported 標楷體→Sans (the **main** edit path preserves the
font — `pdf_text_edit.py:570` uses `_resolve_add_text_font` correctly, and both
repros kept `DFKaiShu-SB-Estd-BF`), but proven lossy on its own:
`_replay_protected_spans` (`pdf_text_edit.py:344→359`) pre-resolves through
`_resolve_font_for_push`, which collapses any unrecognised CJK name to `"helv"`;
`_resolve_cjk_companion_font` then yields `china-ss` and **no `@font-face` is
emitted at all**, so MuPDF falls back to its built-in sans. Probe: hint
`DFKaiShu-SB-Estd-BF` → `src: url("C:/Windows/Fonts/kaiu.ttf")`; hint `helv` →
no rule. Fix = thread the raw span font name, never a push-resolved token. The
user-visible Sans rendering was **not** reproduced on the main path and still
needs the exact GUI selection to pin down.


### 2026-09-06 Astra interrogation of T16-4X

- [ ] Full recursive corpus coverage remains unproven: inventory is 2,933
  PDFs (11 root, 32 sample-files, 3 Test-PDF-Files, 2,887 veraPDF). Account for
  every file, safe refusal and unmeasured case; measure real edits through
  preview/commit/undo/redo/save/reopen, including the existing Tier 1 path.
  Five-fixture production rerun: 1,220 sampled targets, 487 bound, 235
  palindrome probes skipped, 252 attempted plans, zero accepted (251
  `not_single_literal_tj`, one `mc_wrapper_not_pure_layer`). This is evidence
  of remaining work, not a full-corpus result or a new production regression.

## Out-of-process raster foundation (Step 1 implemented; full acceptance open)

- [ ] Full-suite and 3-by-3 benchmark acceptance remain unperformed; the owner
  paused full-suite runs after memory pressure.
- [ ] Step 2 performance acceptance: targeted three-file/three-run App pairing
  measured and independently reviewed; heavy open/zoom regressed and background
  stalls remain. 224 focused tests passed, 1 skipped. Keep thread default;
  full-suite, full benchmark and pythonw observation remain open.
- See `plans/perf-heavy-files.md`; default stays thread until Step 5.

- [ ] M6 open-time attribution (2026-11-07): the largest single cost was a startup font-fallback search triggered by three symbol glyphs; drawn with QPainter instead (first high-quality paint median 1628 -> 979 ms, GUI max stall 1013 -> 380 ms, same build, 10 interleaved runs each; SVG 1015). A rare GUI-thread deadlock (QThread worker deleting itself) was found with native stack dumps and fixed class-wide (480 interleaved opens, no hang). Cold open p95 is still about 990 ms plus 35 ms interpreter start (target 1 s): MISS. Heavy 90-page background 33-36 s one worker (target 20 s) and GUI max stall 440-560 ms process / 2-7 s thread (target 150 ms): MISS. Other operations (search, text preview, structure, save, print, OCR prep) not yet inventoried.
- [ ] M4 production admission slice 1 (2026-11-07): process mode now charges the pool to one App-wide ledger (required first renderer, optional second that parks when refused, restart keeps its lease, OS headroom gate, `PDF_EDITOR_RENDER_WORKERS=2` explicit). Real App, thread vs 1 vs 2 workers: HVAC 50p background 14.5 -> 12.0 s, RSS +20 MiB; heavy 90p 35 -> 19-20 s with RSS 612-618 vs 663 MiB. Default stays 1 worker/thread mode until M7. Slice 1 left uncharged: recent probe, print helper (both done in slice 2), parent image buffers, caches, document-size guard (done in slice 2); per-reason fallback counters (done in slice 2). Still open from slice 2: parent image-buffer leases (rationale in ARCHITECTURE), print-driver peak (only the helper render loop was measured), optional worker retirement on print start.


- [ ] Night run 2026-11-08: process mode is now the default (cores-based 1-3 workers); ops other than open/background/GUI stalls are NOT >=20% faster than 0663a1c (search/rotate/undo/delete/insert/save equal; save is native garbage=4, heavy first search 10.6 s); dense-page zoom >=150% misses 250 ms (HVAC p25 DPR1.5: 266-418 ms); clip tiles rejected again (HVAC non-image diff up to 14/255); cold open p95 ~1.0 s office, 1.05-1.3 s HVAC/heavy. See handoff section 10. Open: child-side search / operation host, single-page save-failure live check, run.bat launcher check, real printer.
  2026-11-11: dense-page zoom >=150% at DPR 1.5 is recorded as a KNOWN MISS (owner decision); the target stays unmet, not waived. Heavy first search (`test-large-file.pdf`, 402 pages, query "the", 6486 hits): 15.1 s in a profile; about 8 s is the per-hit `page.get_text(clip=)` context snippet (6486 clipped text-page rebuilds), about 3.5 s the per-page search text page. A display-list shortcut is rejected in `model/page_content_text.py` (segmentation drift); a words-based snippet changes the snippet text. Needs an owner decision on lazy/capped snippets before any change. 2026-12-26: snippets are now whole words of the hit's own line, read from the search's text page (no second interpretation, no cap, every hit kept).

## 2026-11-07 security integration: unresolved findings and accepted residuals

The sixteen patches plus CF18 and the suite-runner path fix are integration work, not a final all-green or app-verification claim.

- [ ] **F4 unresolved:** replace the U+FFFD repair regex/work accounting without abandoning legitimate dense CJK/drawing/table pages. Two attempts were declined; no accepted patch exists.
- [ ] **F13 unresolved:** validate every textbox payload and operation-specific rect calculation before erase, or restore a snapshot on any failure through reinsertion and mutation registration. Overflow/NaN can otherwise erase content without undo; CF17 save flags are not rollback.
- [ ] **F15 owner decision required:** define app-held/authenticated textbox provenance and reopened-document editing policy. PDF markers, Form XObjects and unkeyed in-file digests are forgeable; do not equate F14 escaping with ownership validation. No accepted patch exists.
- [ ] **F25 owner decision required:** choose a maximum true-text raster or memory budget, accept explicit refusals of legitimate oversized pages, and distinguish a preview-only cap from a page-verification cap. Gate every raster allocation before allocation; CF11 thumbnail limits do not close this finding. No accepted patch exists.
- **Accepted signed-document residual:** appending preserves old signed revision bytes and prior appended content; nulling current objects cannot erase historical bytes. Cleanup is best effort and preserves still-reachable objects, including cross-page replies that retain note references. Do not claim secure erasure of signed history.
- **Accepted detached-transfer residual:** an unknown `opened_xref_length` falls back to the persisted/on-disk watermark; notes saved earlier in that session may remain outside the cleanup range. Preserve the conservative fallback rather than modifying potentially signed objects.
- **CF4 OCR policy unchanged (accepted):** retain fixed checkpoint dates and the optional hash-verified bundle. No OCR integrity patch or mandatory verification policy is introduced by this integration.
- [ ] **Pre-existing optimizer owner-password/permissions residual:** review output credential choices and whether they allow changing or bypassing source permission restrictions. F8's in-memory intermediate and F11's AES floor/permission translation do not establish an authorization policy or preserve an unknown original owner password. Track separately from these fixes.
- [ ] **Remaining integration evidence:** full suite passed with 17 known skips and one manual script without pytest cases. Offscreen App edit/save/reopen and masked-password checks passed, but Chinese UI labels rendered as boxes; validate CJK typography on a real display with a suitable font. Optional OCR and large-file fixtures were unavailable. The untracked local handoff document contains machine-specific paths and must stay out of commits unless sanitized.

- [ ] **Historical follow-ups to revalidate:** patch reviewers also reported a remaining crafted-font commit latency after F24, and font-resolver acceptance of built-in-name prefixes/hidden NULs. F14 makes markup values inert but does not change resolver admission. These observations have not been newly measured in this integration and are not recorded as closed.
- [ ] B7 ExtGState 6c (only (d) is still open; the feature is on by default since 12-23, D66) (D41, 12-17): commits 1-3 are in (dcbf7cd0, f3110b7b, 0b1f253c, 371a5642, commit 3). Owner rulings needed: (a) the click-latency gate on before.pdf is red by margin at the lane since commit 1 (3 pt max 48-55 ms vs 50; 30 pt max 106-111 ms vs 107): widen it or keep the stroke probe off for that page class; (b) the identity check at 4,096 plain states is 52.6 ms: bound it by object count; (c) a page first read after any live-handle serialization is bytes-only and `ensure_page_index_built` does not run in vector mode: capture every page at open or at vector-mode entry, or recapture before evicting at the click; (d) app-wide: a MuPDF write retypes integral reals (`/LC 1.0` -> `/LC 1`, a butt cap becomes round on Save, delete or undo of an untouched line): typed put-back in the writer path plus a typed exactness compare (D23 cannot see it); the 6c test `test_after_a_delete_whose_recapture_changes_the_digest_the_click_rescans` uses it as its fixture; (e) the capture cache is outside D26's byte budget (since D42 (c) it can hold every page, about 230 KB per page for a dense table; add a memo by /Resources xref) [BUILT 12-17, design 9.9]; (f) a holder edited in place with `xref_set_key_exact` keeps its offset, so the file proof lexes stale bytes [CLOSED 12-17, D42: not a soundness hole, only an over-refusal; pinned by 4 tests]. RULED 12-17 (D42): (a) widen the gate to 60 ms / 120 ms, stroke probe stays on (BUILT 12-17, design 9.8); (c) capture every page at open, before any serialization (BUILT 12-17, `_capture_vector_pages_at_open`); (b) not built, (d) not fixed (Claude, logged in D42); (e) BUILT 12-17 (design 9.9: memo by /Resources, captures counted in D26); (f) CLOSED 12-17 (only over-refuses, pinned, no producer change). Carbon end-of-lane slice review of 6c + B-1 DONE 12-18 (D43): 3 defects fixed (closed-handle segfault, memo-hit replay, a gone handle's only index), the rest rejected or left as bytes-only degradations.
- [x] 6b step (ii) leftovers, all done (checked 12-23: sweep invariant pinned by test_vector_history_sweep.py, `_copy_checked` decides existence/size/hash first, PITFALLS entry present) (D46, plans/b7-drafts-decisions.md): the raw-save guard is DONE (step iii, test_vector_paths_raw_save_guard, D47); before steps iv/v state and pin the sweep invariant (no sweep while a lease is held, or the lease's pending commands and an attempt's unpublished files are in the keep set, D47); before step (iv) check existence, size and hash of a hist_ file before is_storage_failure is asked; PITFALLS entry for MuPDF disk errors (FzErrorSystem, masked by a failed remove).
- [ ] Full save, all save paths (D54, D64; deferred from B7 step 7): every save-and-reopen cycle grows the xref table (+40 on hvac-dwg, +1,290 on the 334k-xref sample: the object-stream containers take numbers past the table and `garbage=0` keeps their free slots; pruning them renumbers objects) and the trailer's custom keys are dropped. The other 6b leftovers of D49-D52 are done (D58, D62, D64).
- [x] B7 drafts 6b, from the lane review (D57): all six items done (D58, D59, D62, D64). Known residual (D62): an object other than a page, written by an unknown ungated writer during the delete's last pumped check, is caught by the test-time write guard only.
- B7 drafts 6b flag-on blockers found 12-20 (D59): (1) D-B selection not plannable after a MEMORY/DISK refusal on ObjStm pages (serialize of the published handle flips ObjStm xref entry types) -- FIXED by D60 fix (b'): `PDFModel.vector_page_capture` re-captures once per stored capture and keeps it only for a layout-only o -> n drift with the same digest (`extgstate.layout_only_drift`); open caveats: the marks are per session (a tab transfer starts unmarked, at most one more attempt), and the refusal-controller object-stream cells run in `process` render mode (one render child per cell, pool shut down in teardown), CI stability on GitHub not measured (locally: D64); (2) bare MemoryError log line -- FIXED (D64); (3) P-2 real full-disk text -- measured on a WSL tmpfs (D64), the Windows text still needs an admin volume; (4) stall row (OA-20261220-03) -- FIXED (D62).
