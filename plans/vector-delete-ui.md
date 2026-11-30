# Vector delete into the UI (owner Q2, 11-30)

<!-- Paths are repo-relative on purpose (device-guard). -->

## Current state / next step (at most 40 lines)
- Goal: CAD vector delete reachable by the user (flag `PDF_EDITOR_VECTOR_EDIT` on in vector mode). Move comes after (owner Q2).
- Lane `lane/vector-delete-ui` from 9f870888. Flag stays OFF until the last step; each step: red test, targeted tests, commit to the lane. Astra once at slice end (plans/owner-load-reduction.md §3.8), then the verification review (writing slice).
- Rides with this slice: `lane/guard-fp` c72be524 (owner_ask_guard stays strict, OA-20261130-02 A; class test only).
- Step 1 DONE 11-30: per-click deadline on the candidate walk (D9).
- Next, in order (from TODOS, B7 ExtGState item; residuals the owner accepted for D8 but listed before the flag goes on):
  2. Clipped round dot over an underlay is picked instead of the underlay.
  3. 64+ distinct rejected rows can leave a visible underlay unpicked (with D9 bounding time, the probe count cap may become time-based: measure per-probe render cost on test_files/cad_vector/before.pdf first).
  4. Below 30 % zoom the gate stops at 10 pt (the view asks up to 30 pt).
  5. Near-equal opaque colours (< 8/255) pick the upper fill.
  Steps 2, 4, 5 are geometry classes that halted two lanes: each needs an outcome check through the oracle (tests compare to the real page render), not another patch.
  6. UI wiring and flag on; user message when a click times out (D9) is part of the acceptance contract.
- Acceptance contract `plans/vector-delete-ui-acceptance.md`: to draft; owner approval needs an ask slot (daily cap used on 11-30).

## Running log
- 11-30 step 1. Measured before (30,000 distinct overlapping strokes, one click, ink gate on): 972 ms, all in the per-row Python walk (`_content` 1.0 s and `_row_hits` 0.77 s cumulative under the profiler; 103 clip renders 0.14 s). After: 200 ms, nothing picked. Tests: test_scripts/test_vector_click_deadline.py (injected clock: no pick, walk stops, no second pass; marquee unaffected; real-time check on 30,000 rows).
