# Vector delete into the UI (owner Q2, 11-30)

<!-- Paths are repo-relative on purpose (device-guard). -->

## Current state / next step (at most 40 lines)
- Goal: CAD vector delete reachable by the user (flag `PDF_EDITOR_VECTOR_EDIT` on in vector mode). Move comes after (owner Q2).
- Lane `lane/vector-delete-ui` from 9f870888. Flag stays OFF until the last step; each step: red test, targeted tests, commit to the lane. Astra once at slice end (plans/owner-load-reduction.md §3.8), then the verification review (writing slice).
- Rides with this slice: `lane/guard-fp` c72be524 (owner_ask_guard stays strict, OA-20261130-02 A; class test only).
- Step 1 DONE 11-30: per-click deadline on the candidate walk (D9).
- Step 3 DONE 11-30: probe count cap removed, the deadline bounds probes (D10).
- Step 6a DONE 11-30: a timed-out or unresolved click keeps the selection and shows why (D14); flag stays OFF, 6b blocked (see item 6a below).
- Step 5 DONE 11-30: near-equal opaque stacks keep the topmost pick (D13); corpus has 0 near-equal pairs, thousands of exact duplicates.
- Note: on both CAD files every row has pen_id -1 (production passes no ExtGState table, D4), so the probe runs on fills only; line clicks there use the bytes-only radius test behind the real-ink gate, not a per-line render.
- Step 4 DONE 11-30: the gate answers up to 30 pt, the view's widest click (D12).
- Step 2 DONE 11-30: a clipped dot that would win picks nothing (D11), checked against full-page renders.
- Next, in order (from TODOS, B7 ExtGState item; residuals the owner accepted for D8 but listed before the flag goes on):
  2. DONE (D11).
  3. DONE (D10).
  4. DONE (D12).
  5. DONE (D13: kept, pinned by a test; no product change).
  Steps 2, 4, 5 are geometry classes that halted two lanes: each needs an outcome check through the oracle (tests compare to the real page render), not another patch.
  6a. DONE 11-30: no-pick reason (D14). 6b flag on: BLOCKED by the B7 r5 must-fixes of the flag-on delete flow (plans/b7-review-r5.md: atomic publication, rollback target identity, invisible Delete, an older scan replacing a newer click, live readers); their fix is plans/b7-class-design-xhigh.md steps 3-6 (private drafts), halted 11-29. Owner item (S/R) when an ask slot frees: run that work before the flag, or ship the flag with them open.
  6. (original note) UI wiring and flag on. A timed-out click must be distinguishable from a blank click: today `vector_select` combines an empty fresh mask with `replace` and clears the selection, so the model needs a no-pick reason on the returned info (`timed_out` D9, `unresolved` D11: both raise `index._NoPick`); the UI keeps the selection on either and shows the message for the reason (acceptance rows 「太密的點選」 and 「無法判定的點選」).
- Acceptance contract `plans/vector-delete-ui-acceptance.md`: drafted 11-30, not approved; owner approval needs an ask slot (daily cap used on 11-30).

## Running log
- 11-30 step 1. Measured before (30,000 distinct overlapping strokes, one click, ink gate on): 972 ms, all in the per-row Python walk (`_content` 1.0 s and `_row_hits` 0.77 s cumulative under the profiler; 103 clip renders 0.14 s). After: 200 ms, nothing picked. Tests: test_scripts/test_vector_click_deadline.py (injected clock: no pick, walk stops, no second pass; marquee unaffected; real-time check on 30,000 rows).
- 11-30 step 1 check (advisor): the deadline also covers the per-index cache builds inside `select_counting_skipped` (the display list is built before it, in `_vector_page_ink`). Measured on test_files/cad_vector/before.pdf, fresh index, densest cell (10,946 rows), through `PDFModel.vector_select`: cold select 25.1 ms at 3 pt, 28.7 ms at 10 pt; warm 23.2 / 28.7 ms. Far under 0.2 s, so the deadline stays at entry. 21 other vector test files pass one by one; `mypy model/ utils/` clean.
- 11-30 step 3. Measured per-probe cost (D10 numbers). Red: test_scripts/test_vector_real_ink.py::test_many_distinct_rejected_rows_never_hide_the_visible_underlay (64/70/200 distinct strokes over a fill, the fill was not picked); green after removing the cap. Whole file 123 passed.
- 11-30 step 2. Oracle test test_scripts/test_vector_clipped_dot_oracle.py: clip (none / holds the dot / misses it) x rest of path (none / inside the clip / outside) x (paper / grey fill), G and F; expected = topmost row whose paint removal changes a full-page pixel within 3 pt, or nothing. Red: 6 cases picked the invisible dot over the visible fill. Green after D11 (36 passed). Corpus: 0 clipped dot rows in the two CAD files.
- 11-30 step 4. Red: test_scripts/test_vector_real_ink.py::test_a_zoomed_out_click_is_gated_at_its_own_tolerance (butt-rot90 oracle at 20 and 30 pt, G and F: oracle row 1, picked nothing). Green after D12; the wider-than-the-gate test now clicks at 60 pt. Whole file 127 passed. Cost numbers in D12.
- 11-30 step 5. Census and D13 (no code change). Pin test test_scripts/test_vector_stacked_fills.py (differences 0/5/7/8/30, G and F, select and the production path): overlap -> upper, lower-only point -> lower, paper -> nothing; it passes on the current code by design (a pin, not a red test).
- 11-30 step 6a. Red: test_scripts/test_vector_no_pick_reason.py (4: timed out under replace and toggle, unresolved, blank still clears) and test_vector_delete_wiring.py::test_a_click_that_picks_nothing_for_a_reason_keeps_the_selection_and_says_why (2) failed on the missing field; green after D14. Found while wiring: the view has no marquee (a drag is ignored, view/vector_selection.py), so the acceptance messages no longer suggest 框選.
- 12-01 slice gate: OA-20261130-03 = A (B7 steps 3-6 before the flag, plans/b7-drafts.md on lane/b7-drafts). guard-fp merged (843fab33). Clean-worktree suite on 843fab33: 18512 passed, 1 native crash in an untouched thumbnail test (passes 9 of 9 reruns; TODOS). Carbon slice review (replaces Astra): plans/vector-delete-ui-review-r1.md, MF1 refuted by the oracle, SF2 pinned + docstring, rest TODOS. Acceptance contract filed as OA-20261201-01 (U) with the zoom and encrypted rows.
- 11-30 step 6a review (plan-code-reviewer, ship-with-fixes): F1 a no-pick click after an eviction left a dead selection on screen; fixed (token 0 -> view cleared), red shown by removing the controller line (whole-file run: "assert 1 is None"). Found: every test in test_vector_delete_wiring.py except the first fails when run alone (initial selection never arrives); same on base 9f870888, so pre-existing order dependence; whole-file runs (run_suite) pass. Logged in TODOS.
