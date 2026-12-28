# B7 ExtGState / ink probe: internal decisions (owner-load-reduction §3.1 I-class; not owner questions)

| Date | Decision | Why |
|---|---|---|
| 11-30 | D8 base is lane/gs-p1-opus (d5115c12); the Sol arm stays halted | §3.7 Opus only; d5115c12 suite 17870/0 |
| 11-30 | Page ink built lazily on the first click of an installed index, on the GUI thread, cached in the index's query cache | the scan already makes that click wait; one owner of the live handle; stale exactly with the index |
| 11-30 | Ink = alpha above 0 on transparent paper | a white fill stays selectable (as before), bare paper is not |
| 11-30 | Tolerance region: the pixel holding the point at 0; else pixels strictly inside the circle | symmetric at both butt ends (Astra P1 Opus #2) |
| 11-30 | MAX_PROBES 64 distinct renders, MAX_PAD 16 pt, wider clicks gated at MAX_TOLERANCE 10 pt; tolerance above 6 pt renders coarser (48 px square) | densest CAD cell: 30 pt cost 100 ms (per-path render cost); Astra D8 #2: never ungated |
| 11-30 | VISIBLE = 8/255 in the gate, the probe and all three oracles | faint coverage differs between clipped and full renders; the viewer's tiles are clipped renders |
| 11-30 | Hairline oracle skips points touching pixels whose visible change depends on tiling (6 pt tiles, 4 offsets), at most half | measured library fact; no clipped render can match the full page there |
| 11-30 | The controller builds the next page ink right after a delete publishes (+0.4 s on the CAD page), outside the transaction | the first click after a delete was 549 ms; inside commit_delete it hid injected faults (test_vector_commit_fault_matrix) |
| 11-30 | A render or build failure keeps the bytes-only test (warning logged), never fails the click | owner: 不要崩潰 |
| 11-30 | Page-ink byte count = 3x decoded streams (estimate) | no allocation counter in this venv (no psutil); recorded in TODOS |
| 11-30 | Verification Reviewer not run for this slice | selection only, writes nothing to the file (§3.8 step 3 applies to writing slices) |
| 11-30 | Two existing test points moved: test_vector_select_model fill click to the fill's centre (the old point is the fill's edge once the CropBox applies); pen_outcomes oracle tolerance edge made strict on both sides | the old point/edge encoded the radius test's boundary, not what the page shows |
