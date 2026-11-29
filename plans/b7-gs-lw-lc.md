# B7 follow-up: resolve ExtGState /LW and /LC for the vector index (separate round, owner go-ahead 2026-11-28)

## Current state (at most 40 lines)
- Step 1 and the single review fix round are in this lane. Production scanners still get the empty default. Vector index schema 2 carries per-row stroke pen metadata across the child result.
- The step 1 fix restores bytes-only dot emission in both scanners. A clipped dot whose cap depends on the snapshot still requires visibility proof. The reference scanner defaults to the empty table.
- Owner 11-28: "gs 的 /LC、/LW 允許另開一輪". Design by Astra (effort xhigh) below.
- Before step 1, any gs set width and cap to NaN. Both scanners still do this for unresolved names.
- The design needs more than the table lookup: (1) the resolved table must be part of the source identity (stream digests + frame + ExtGState digest), carried on the index, the selection and the plan, checked before the first write; (2) a stricter click test for strokes that gain hits, because the current circular radius already selects blank pixels (Astra probe: a point 2 pt past a butt end, and the narrow side of an anisotropic dot, were selected by both scanners and rendered white by MuPDF).
- The child job schema, resource digest, source identity and stale-selection work remain deferred. Index schema 2 is independent of those changes.
- 11-29 owner: "驗證上面的數字是否還能更好，照建議實作". Lane: worktree wt_gs, branch lane/gs-lwlc from 470b9e0a.
- Measured 11-29 (test_files, 4,422 PDFs; counts are /Type /ExtGState objects file-wide, not gs invocations): allowlist A (/LW /LC /Type /ca) admits 55 of 15,688 states and 0 of the 22 that set /LW or /LC. Widened allowlist B (below) admits 6,829 (44 %) and 12 of 22. Main gain: opacity/blend-only gs stops wiping the known width.
- Budgets measured vs limit: page-tree depth 4 (8), name 36 B (127), est. table ~118 KB (1 MiB), entries 4,100 in one veraPDF limit-test fail file (4,096 -> that page falls back to bytes-only). Indirect hops seen only as 0/1, so the limit of 4 is not validated by data. Budgets kept.

- 11-29 03:46 LANE HALTED (stop rule decided before the review): Astra on b3d1c00f closed the 4 earlier must-fix but found 3 new ones in the same classes: (1) the strict test uses the broad-phase half-width for the transverse check, so an anisotropic CTM (2 0 0 .5) selects white; joined butt subpaths skip endpoint refinement; (2) a resolved gs with a dash suppresses picks inside painted dashes; (3) duplicate keys inside one state (/LW 4 /LW 16) are admitted. b255a885 suite 17645/0; b3d1c00f suite aborted (not pushable). Nothing pushed.
- 11-29 P1 implemented in lane/gs-p1-opus (uncommitted; log below): schema 3 pen table + pen ids, the ink probe behind `select(..., streams=)`, D3 code removed. Next: owner review of the diff, then P2 (corpus oracle sample + CAD latency). Production still passes neither a table nor `streams` (D4).
- Class proposal for the owner: stop deriving ink geometry by hand. For candidates the strict test would change, ask MuPDF: render the candidate row alone into a few-pixel clip around the click, ink = hit. One oracle for caps, dashes, CTMs and joins; latency to be measured against the 50 ms budget.

## Decisions (11-29)
- D1 allowlist B (supersedes A): /LW (finite >= 0), /LC (PDF integer 0/1/2), optional /Type /ExtGState, /ca valid, /CA finite in (0,1], /BM /Normal or /Compatible (name or array starting with one), /SMask /None, /AIS false, /TR and /TR2 /Identity or /Default, /OP /op (booleans), /OPM (0/1), /SA (boolean), /SM /FL (finite >= 0), /RI (name), /LJ (0/1/2), /ML (finite >= 1). Device-only keys (/HT /HT2 /BG /BG2 /UCR /UCR2 /TK) and anything else -> NaN as today. Values read as typed MuPDF objects, never reparsed from printed text. /SMask /None does NOT clear soft-mask uncertainty carried from an earlier state.
- D2 budgets as designed (8 / 4 / 4,096 / 127 B / 1 MiB / 4 MiB); over budget -> keep today's bytes-only selection (no refusal).
- D3 the strict hit test (straight-segment strip within its endpoints, round dot by actual radius in user space) replaces today's test for all straight strokes, gs or not (fixes the over-select past a butt end). Flag PDF_EDITOR_VECTOR_EDIT stays OFF.
- D4 scope: steps 1-3 of section 5 only, in model/vector_paths, with every production caller still passing an EMPTY table (no user-visible change). Section 3 (source identity, dispatch revision, stale refusal) and step 4 are the reader-revision class that halted lane/b7-step3: held until the owner directs the class fix.
- D5 (owner, 11-29): vector index metadata schema 2 carries the per-row pen data for strict picking. The loader rejects missing and unsupported schemas. Direct, child-loaded and delete-derived indexes must agree on the same empty-table source and probes. D4 still defers the ExtGState table in the child job, source identity and digests, dispatch revision, stale refusal, and controller/view changes.
- Stop rule (decided before the first review): one fix round per finding class; if Astra's review after that round has a must-fix in the same class, the lane halts into the briefing. Nothing pushed without the gate.
- Next: sections 5.2 and 5.3 remain separate runs.
- D6 (owner 11-29 "往這個方向試試看"): the MuPDF ink probe replaces the analytic strict test (D3) for click mode. Broad-phase candidates are probed topmost first; the first one with ink wins. Probe = an in-memory one-page fitz document, separate from the live handle, never saved, one per process (the child gets its own): `cm` for frame∘ctm, the row's pen operators, the row's own path bytes (path_start..paint_end) with the paint forced to `S` (or the fill op for fills), black, opaque, no gs; clip = click rect ± tolerance in the same space. Rows with an unknown pen keep today's test. Touch and contain modes are unchanged.
- D7: pen state is a deduplicated pen table (width, cap, join, miter limit, dash array, dash phase) plus one int32 pen id per row (index schema 3; replaces the schema-2 per-row columns). A duplicate key inside one ExtGState makes that state unknown.
- Measured 11-29 (library fact): one row alone rendered into a 2x1 pt clip at 288 dpi = 0.04 ms median, 0.08 ms max over 200 runs; correct for an anisotropic 2 0 0 .5 CTM (half-width 1 pt: 0.8 pt in, 1.5 pt out) and for a [3 2] dash (on/off). The whole CAD page rendered into a 6 pt clip = 300 ms, so only the row-alone probe fits the 50 ms budget.
- Steps: P1 pen table + probe in click mode + duplicate-key rule, red tests on fitz-built pages (incl. rotated page, non-zero MediaBox origin, anisotropic CTM, dash, butt/square/round caps, joined butt subpaths) whose expected ink comes from an independent oracle: the real page rendered into the clip twice, as is and with that row's paint operator replaced by `n`; the pixel difference is the ink. P2 corpus sample of that oracle (allowed disagreement: a higher row also hits; white ink) + latency on test_files/cad_vector/before.pdf (random clicks and the densest overlap spot; limit 50 ms max).
- Stop rule for P1/P2 (decided before any review): one fix round per finding class; a must-fix in the same class after it halts the lane into the briefing. The oracle is the class check: a geometry finding that the oracle does not catch is a must-fix on the oracle, not on the probe.
## Design (Astra, xhigh; paths made relative)

## Result

Resolve `/LW` and `/LC` on the model thread and pass an immutable snapshot to both scanners. **Two changes are necessary for this to be safe:** bind the snapshot to the index and delete plan, and give newly resolved strokes a stricter click test. Feeding a resolved width directly into today’s click radius selects demonstrably blank pixels.

### 1. Resolution and graphics-state semantics

- Capture the effective `/Resources/ExtGState` alongside the streams and frame in one GUI-thread read. Use the nearest page or `/Pages` ancestor that supplies `/Resources`. A local empty dictionary shadows the parent entirely. Follow ordinary indirect references with cycle and depth limits. The scanner receives only page `/Contents` and does not descend through `Do`. A form may reuse `/G` with a different definition without affecting the page lookup. Future form scanning would require a separate snapshot per invocation scope. [pdf_model.py:4335](model/pdf_model.py:4335) · [pdf_content_ops.py:428](model/pdf_content_ops.py:428) · [plan.py:1325](model/text_commit/plan.py:1325) · [scan.py:124](model/vector_paths/scan.py:124)
- Use **typed MuPDF objects** for the dictionary and its values. In the installed build, `xref_object_exact` prints PDF real `/LC 1.0` as `/LC 1`. MuPDF still sees a real and skips the setter. Reparsing that printed dictionary could invent a round dot. Accept finite, nonnegative MuPDF-float widths, including zero, and PDF **integer** caps `0`, `1`, `2`. Treat invalid values conservatively without coercion or clamping. [pdf_object_source.py:116](utils/pdf_object_source.py:116) · [MuPDF 1.27.1 ExtGState dispatch](https://github.com/ArtifexSoftware/mupdf/blob/1.27.1/source/pdf/pdf-interpret.c#L833-L846)
- Give `scan_page` a keyword-only table keyed by decoded PDF name **bytes**, using the scanner’s leading-slash convention and decoding `#xx` exactly once. An empty table preserves today’s bytes-only behavior. Proposed admission includes `/LW`, `/LC`, optional valid `/Type`, and valid nonstroking `/ca`, including the `/ca`-only case already reported for B7. [scan.py:300](model/vector_paths/scan.py:300) · [B7 review:24](plans/b7-review-r1.md:24)

| Lookup at `gs` | Width after `gs` | Cap after `gs` |
|---|---|---|
| Admitted `(lw, lc)` | Set `lw` | Set `lc` |
| Admitted `(lw, None)` or `(None, lc)` | Set if supplied, otherwise keep prior width | Set if supplied, otherwise keep prior cap |
| Admitted `(None, None)`, e.g. valid `/ca` only | Keep prior width, including NaN | Keep prior cap, including NaN |
| Missing name, `/Font` only, malformed field, ambiguous name, broken reference, or unsupported entry | NaN | NaN |

`/LW` is in user space. Apply the CTM and page frame **at stroke time**. MuPDF dispatches `/LW` through `w`, stores the unscaled float, and supplies the current CTM to `fz_stroke_path`. `q/Q` saves and restores the pen. A later `w` or `J` restores knowledge of its own field independently. [ISO 32000-1 §§8.4.3.2, 8.4.5](https://opensource.adobe.com/dc-acrobat-sdk-docs/pdfstandards/PDF32000_2008.pdf) · [MuPDF width setter](https://github.com/ArtifexSoftware/mupdf/blob/1.27.1/source/pdf/pdf-op-run.c#L2307-L2318) · [MuPDF stroke call](https://github.com/ArtifexSoftware/mupdf/blob/1.27.1/source/pdf/pdf-op-run.c#L906-L915)

### 2. Scanner parity and hit testing

- **G** applies the two field updates at `gs`. **F** uses its existing name offsets and emits independent scoped setter events for width and cap. `KEEP` emits no event for that field. An unknown lookup emits a NaN event for each. Pass the same snapshot through F’s whole-page fallback to G. Preserve `PAGE_ANCHORED`, block resource records, and existing edit/move eligibility. [scan.py:705](model/vector_paths/scan.py:705) · [scan.py:790](model/vector_paths/scan.py:790) · [scan_fast.py:710](model/vector_paths/scan_fast.py:710) · [scan_fast.py:768](model/vector_paths/scan_fast.py:768) · [scan.py:1175](model/vector_paths/scan.py:1175)
- Keep `line_width = LW × σmax` for finding **candidates**. It is rounded outward, and the current final distance test also rounds every segment end. For rows gaining hits through this change, retain nominal width and eligibility for widening. Inverse-transform the candidate through the paint CTM composed with the frame. Accept a straight segment’s interior strip only within its longitudinal endpoints. Test a proven mixed-path round dot in user space using its actual radius. A hairline earns no additional page-space radius. Keep the caller’s existing tolerance independent. [scan.py:962](model/vector_paths/scan.py:962) · [scan.py:998](model/vector_paths/scan.py:998) · [scan.py:1076](model/vector_paths/scan.py:1076) · [index.py:235](model/vector_paths/index.py:235) · [index.py:261](model/vector_paths/index.py:261)
- Grant new hits only where the stroke is proved solid and visible. A dash gap, active clip, soft mask, unknown stroking opacity, pattern, unreliable transform, or unproved curve gets the existing conservative behavior. Carry that uncertainty through subsequent partial `gs` updates and restore it on `Q`. A later valid `/LW` cannot establish that an earlier soft mask disappeared. This gate also applies when emitting newly resolved dots, since marquee touch reads the dot table directly. [index.py:184](model/vector_paths/index.py:184) · [scan_fast.py:1241](model/vector_paths/scan_fast.py:1241)

### 3. Source identity and lifetime

- Define source identity as **ordered stream digests + frame + ExtGState digest**. Keep `stream_digests` one-for-one with `/Contents`. Hash the complete admitted table in decoded-name byte order with a version tag, length-prefixed names, explicit `KEEP` tags, normalized float32 widths and integer caps. A known no-op must hash differently from a missing entry. Equivalent xref renumbering should hash identically. Include the composite identity in `VectorSelectionInfo`. [transport.py:173](model/vector_paths/transport.py:173) · [pdf_model.py:4678](model/pdf_model.py:4678)
- A direct `xref_set_key` on a shared state, an ancestor `/Resources` replacement, or a resource-name rebind can change paint with identical `/Contents`. The model revision advances through edit/history bookkeeping. The controller render revision advances through an explicit bump. Neither observes a raw xref write. Capture session, handle, revision and source identity at dispatch. Compare the returned identity to the request and the live page before installation. Revalidate the bounded resource digest on cache use and invalidate the selection on mismatch. Today an asynchronous result can be installed under the revision current **at arrival**. [pdf_model.py:1453](model/pdf_model.py:1453) · [pdf_model.py:4589](model/pdf_model.py:4589) · [pdf_controller.py:1168](controller/pdf_controller.py:1168) · [pdf_controller.py:5317](controller/pdf_controller.py:5317)
- Give `plan_delete` a freshly captured snapshot. Compare its identity with the selected index and rescan the derived streams with that same table. Carry the digest on `VectorPlan`. Under the write lease, compare live resources, selected index and plan immediately before the first write, after any yielding pre-pass. A mismatch returns `VECTOR_SELECTION_STALE` before mutation. Preserve the existing stream, frame and selection-mask checks. [pdf_model.py:4367](model/pdf_model.py:4367) · [edit.py:79](model/vector_paths/edit.py:79) · [edit.py:142](model/vector_paths/edit.py:142) · [commit.py:107](model/vector_paths/commit.py:107) · [commit.py:131](model/vector_paths/commit.py:131)

### 4. Child protocol and limits

- Keep the two payloads and outer object-probe protocol v2. Introduce an explicit **vector job schema 2** in the JSON payload head with `dir`, `frame`, `lengths`, sorted `[name_hex, lw_or_null, lc_or_null]` rows and the digest. The child validates and recomputes the digest. Give `index.npy` metadata an explicit **vector index schema 2**, the digest, and the per-row data needed for the narrow hit test. Keep the NPY envelope at 1.0. Reject missing or unsupported schemas and mismatched digests before install. The in-process worker takes the identical snapshot. [vector_edit_coordinator.py:198](controller/vector_edit_coordinator.py:198) · [vector_edit_coordinator.py:308](controller/vector_edit_coordinator.py:308) · [helper_main.py:113](src/object_probe/helper_main.py:113) · [transport.py:112](model/vector_paths/transport.py:112)
- Proposed limits are 8 page-tree hops, 4 indirect hops per lookup, 4,096 state entries, 127 decoded bytes per name, 1 MiB encoded table and 4 MiB total job head. Bound dictionary enumeration and total resolver work before materializing the table. Check declared head/blob sizes before the child reads them. Reject duplicate decoded names, invalid types, nonfinite numbers and manifest mismatches. Aggregate overflow returns `TOO_LARGE`. Existing limits are 64 KiB for the **outer** header, 100,000 streams, 256 MiB decoded content, 64 MiB output metadata and 512 MiB output payload. [limits.py:9](model/vector_paths/limits.py:9) · [helper_main.py:32](src/object_probe/helper_main.py:32) · [helper_main.py:188](src/object_probe/helper_main.py:188) · [transport.py:50](model/vector_paths/transport.py:50)

### 5. Red-light order and owner decisions

1. Start with a real PDF and zero tolerance. A resolved fat stroke and a mixed round dot must hit sampled ink. The narrow side of an anisotropic dot, a point past a butt end, and a dash gap must miss. Put an editable path underneath the blank probes to catch selection of the wrong parent. [test_vector_dots.py:186](test_scripts/test_vector_dots.py:186)
2. Test direct, indirect, inherited and locally shadowed resources, same-name forms, escaped names, PDF real `/LC 1.0`, `/Font` only, broken references, one-field updates, `w/J`, nested `q/Q` and state across `/Contents` boundaries. [test_vector_page_source.py:48](test_scripts/test_vector_page_source.py:48) · [test_vector_dots.py:49](test_scripts/test_vector_dots.py:49)
3. Extend `_same` to compare **dots**, new pen data and digest byte-for-byte. It currently compares five tables and omits dots. Generate resource tables alongside both admitted and sloppy fuzz programs. Assert actual F admission on supported cases, identical fallback/refusals, and preserved empty-table behavior. [test_vector_scan_fast.py:25](test_scripts/test_vector_scan_fast.py:25) · [test_vector_scan_fast.py:259](test_scripts/test_vector_scan_fast.py:259) · [test_vector_scan_fast.py:597](test_scripts/test_vector_scan_fast.py:597)
4. Exercise the real child, in-process worker and transport round trip. Test old schema, wrong digest, malformed rows and each budget boundary. Mutate only `/LW` or `/LC` during dispatch, after selection and after planning. Require stale refusal, zero writes and no history record. Then delete a different row and verify a surviving `gs` dot after derived-index installation and save/reopen. [test_vector_scan_child.py:311](test_scripts/test_vector_scan_child.py:311) · [test_vector_delete_model.py:126](test_scripts/test_vector_delete_model.py:126) · [test_vector_delete_plan.py:116](test_scripts/test_vector_delete_plan.py:116)

**Owner decisions.** Ratify the initial dictionary allowlist and resource budgets, and whether over-budget pages should refuse or retain bytes-only selection. I recommend starting with the proved straight-stroke and round-dot cases above. Gate expansion and cache revalidation on painted-pixel tests and the existing 50 ms CAD click budget. [B7 performance baseline:30](plans/b7-progress.md:30)

## Evidence

- In-memory PyMuPDF/MuPDF **1.27.1** raster probe, exit 0. At 4× zoom, `/LW 4` measured **16 pixels** at identity and **32 pixels** with a 2× CTM, whether `cm` preceded or followed `gs`. Changing only the resource width from 8 to 2 changed the rendered cross-section from 32 to 8 pixels with the same stream SHA-256.
- G/F query probe, exit 0. With a `4 × 1` CTM, both scanners’ literal-pen equivalent selected a point 4 pt along the dot’s narrow axis. MuPDF rendered it white and rendered the corresponding long-axis point black. Both scanners also selected a white point 2 pt past a butt endpoint.

## Not performed

No edits or pytest runs were requested. The additional live-model cache probe, invoked through `.venv\Scripts\python.exe -B -`, stopped at `PDFModel()` with `PermissionError: [WinError 5] 存取被拒。: '<repo>/pdf_temp'`. The revision and cache findings above come from the working-tree source.

## Fence log

Scope stayed within the B7 `/LW` and `/LC` design. Form descent, general clipping support and move eligibility remain separate owner decisions.

## Verified

Tried to refute paint-time width, the safety of the current circular hit radius, and preservation of `/LC` type through object printing. The raster confirmed paint-time width. The white-pixel hits and real-to-integer printout ruled out both shortcuts.

## Log
- 11-28 design requested and recorded; no code.
- 11-29 step 1 red, before source edits: `test_vector_gs_ink.py`, exit 1 (12 failed, 6 passed). Failing `test_stroke_click_agrees_with_sampled_ink` cases in both G and F: `gs-width`, `gs-round-dot`, `anisotropic-narrow-side`, `butt`, `dash-gap`, `opacity-only`. Raster assertions passed. The upper stroke selected instead of the lower fill on the blank probes, or the lower fill selected instead of the upper stroke on the ink probes.
- 11-29 step 1 green: `test_vector_gs_ink.py` 18 passed, `test_vector_scan_fast.py` 2,660 passed. `test_exact_object_text.py`, `test_vector_dots.py` and `test_vector_page_source.py` had 166, 36 and 1 passes, respectively, and 21, 5 and 14 fixture setup errors due to Windows sandbox access denial on the pytest temporary root.
- Step 1 review red, before the follow-up fix: four failures in G and F across `dash-centreline-gap` and `literal-cubic`. Zero tolerance now denies the dashed centreline fallback. Cubic chords retain the legacy radius where the stroke is proved and the byte stream already establishes width.
- Step 1 final checks: 22 raster tests and 2,660 fast-scanner tests passed. The same 40 temporary-root setup errors blocked the remaining three files. Full-tree ruff, model/utils mypy and the PITFALLS index regeneration passed.
- Step 1 clipped-dot and constructor fix, red before source edits (`test_vector_gs_ink.py` and `test_the_scanner_has_no_dead_tick_attribute`): `5 failed, 26 passed` (exit 1). Both scanners reported `AssertionError: assert 0 == 1` for the literal cap and for `J` after `gs`. The existing constructor test reported `TypeError: _Scanner.__init__() missing 1 required positional argument: 'extgstate'`.
- Step 1 clipped-dot and constructor fix checks, with `-p no:cacheprovider`: gs ink 30 passed, reference scanner 522 passed, fast scanner 2,660 passed, index queries 87 passed. Movable subset had 2 passes and 11 temporary-root setup errors, and dots had 36 passes and 5 temporary-root setup errors (`PermissionError: [WinError 5]`). A direct G/F scan emitted the reported clip's dot at `(120, 280)` with the empty default and confirmed that `Q` restores cap provenance. Full-tree ruff and model/utils mypy passed.
- Single review fix round, red before source edits. `test_vector_pen_outcomes.py` exited 1 with **67 failed, 36 passed**. The frozen 470b9e0a reference compares topmost picks on generated PDFs. MuPDF renders every changed-pick probe, and the same grid is used for index transport and delete-derived selection.

  ```text
  round-G: AssertionError: ((37, 45), 1, 0)  [raster pixel 0, expected 255]
  clipped-cubic-G: topmost picks changed outside D3
  test_pick_masks_match_child_transport_and_delete_derived_index[butt-G] FAILED
  test_loader_rejects_missing_or_unsupported_vector_index_schema[None] FAILED
  test_extgstate_constrained_integers_use_the_full_pdf_integer[4294967297-LC] FAILED
  test_raw_duplicate_decoded_extgstate_name_has_unknown_pen[embedded] FAILED
  67 failed, 36 passed
  ```

- The picker starts from the bytes-only radius. It narrows only single straight butt subpaths and proven round dots, with caller tolerance kept in page space. A degenerate butt segment has no strip. Literal dashed and clipped rows, curves, joins, and other cap extensions retain their former reach. The zero-length square `l` remains a legacy hit at its blank center under the explicit D3 exceptions.
- Typed integer admission uses the full 64-bit value. MuPDF's lexer checks keys in the bounded raw holder before the dictionary can collapse aliases. Values still come from typed MuPDF objects. Both normal and compressed xref objects are covered. A file-backed holder with no verifiable source offset falls back to bytes-only.
- Schema 2 declares a binary per-row pen table in the index metadata. The base `nbytes` contract and the total resident-memory budget are both preserved. The NPY envelope stays at 1.0. Focused outcome checks passed, including raw aliases in embedded, indirect and inherited resources. The first regression run caught a base `nbytes` regression in the dots tests, which the transport accounting now preserves.
- Final serial gate used `.venv\Scripts\python.exe -m pytest -q --tb=short -p no:cacheprovider` on each requested file.

  | Test file | Passed | Setup errors |
  | --- | ---: | ---: |
  | `test_vector_gs_ink.py` | 30 | 0 |
  | `test_vector_pen_outcomes.py` | 107 | 0 |
  | `test_vector_scan.py` | 522 | 0 |
  | `test_vector_scan_fast.py` | 2,660 | 0 |
  | `test_vector_dots.py` | 36 | 5 |
  | `test_vector_index_queries.py` | 87 | 0 |
  | `test_vector_scan_child.py` | 17 | 83 |
  | `test_vector_movable_subset.py` | 2 | 11 |
  | `test_vector_delete_model.py` | 1 | 14 |
  | `test_exact_object_text.py` | 166 | 21 |

  All 134 setup errors were `PermissionError: [WinError 5]` on the sandbox's pytest temporary root. The final run had no assertion failures. Full-tree ruff, model/utils mypy, PITFALLS index regeneration, and `git diff --check` passed. The full suite was outside the requested gate.

- Fence observations: the current nonempty-table dash policy can suppress a painted dash when a resolved `gs` is active. The owner comparison and D5 parity use the empty-table case. Also, a malformed decimal beyond MuPDF's signed 64-bit representation can already have wrapped inside the PDF parser before the typed value is exposed. D1 checks the complete typed 64-bit value. The fix does not add lexical value validation beyond the typed integer gate.
- Independent plan review confirmed no defect within A–D. Fixture-dependent regression confirmation remains blocked at the pytest temporary root.
- 11-29 P1 (Opus lane lane/gs-p1-opus, from 7befd808). Red first, before any source edit:
  - New `test_scripts/test_vector_ink_probe.py`: 77 failed, 13 passed. The 13 passes are the oracle-label checks, except `fill`, whose fill was the same grey as the underlay; that fixture was fixed. The failures were `TypeError: select() got an unexpected keyword argument 'streams'`, missing `pens`/`pen_id`, the duplicate `/LW` state still admitted (`{b'/G1': (16.0, None)}`) and the 2-tuple snapshot.
  - Today's click without `streams`, checked against the oracle, picked wrong in 10 of 14 cases in both G and F: rotated square-cap corner, MediaBox-origin miter spike and butt start, anisotropic narrow side, literal dash gap, resolved-gs dash, square-cap corner, joined butt (miter corner, both butt ends), gs round join, and closed `s` miter spike.
  - Converted files: `test_vector_pen_outcomes.py` 95 failed / 13 passed, `test_vector_gs_ink.py` 18 failed / 12 passed, `test_vector_scan_fast.py` 1,175 failed / 1,506 passed (`_same` now compares dots, pens and pen ids).
- P1 design as built:
  - `select`/`select_counting_skipped`/`skipped_by_query` take keyword-only `streams=`, verified against `stream_digests` once per index and cached. Without it every row keeps the pre-D3 radius test, which is today's production behaviour.
  - Probeable rows are fill-only rows, and stroking rows with a pen id ≥ 0 that are not CLIPPED, IMPURE, SPANS_STREAMS or CTM_SINGULAR. Their broad phase reaches half × max(√2 for a square cap, ML for a miter join) + 2 px, and a lone round-cap dot row is a candidate.
  - The probe (`probe.py`) keeps the row's own paint operator (`s`/`b` close implicitly) and forces `0 G 0 g`.
- Dead end, measured: rendering into the click clip alone misses miter spikes. MuPDF drops a segment and its join when the segment lies farther than about half the width outside the clip. The fix widens the clip by the row's reach, costing under 1 ms up to a 256 pt margin (PITFALLS entry). The spec's clip-rendered oracle would have hidden this, so the test oracle renders the whole page.
- P1 green, serial, `-q --tb=short -p no:cacheprovider`:
  - Test files: ink_probe 91, pen_outcomes 108, gs_ink 30, scan_fast 2,681, dots 41, page_source 15 and exact_object_text 187 passed. The first exact_object_text run failed `test_xref_set_key_is_called_only_by_the_exact_helper` on the probe's own `xref_set_key`. The probe now opens a minimal PDF that already has its `/Contents`.
  - Static checks: `ruff check .` clean, mypy model/ utils/ clean, PITFALLS index regenerated.
  - Informal check: dashed and round-cap cubics, 160,000 pixel-centre clicks, 0 disagreements with the full-page oracle, median 0.24 ms and max 4.4 ms per click. This is not the P2 latency gate.
- Advisor finding, fixed red-first: a probed row whose probe cannot answer (reach off the probe page, a number ≥ 2**31, a MuPDF error) lost its round-dot fallback.
  - Red: the new case `unprobeable-reach-dot` (`8 w 1 J 1000000 M ... 50 50 m h S`) failed in G and F, picking the underlay at the dot.
  - Fix: `dot_hit` now covers every editable row and applies only when the probe gives no answer. The pad check runs before the content is built.
  - Green: ink_probe 96, pen_outcomes 108, gs_ink 30, dots 41, page_source 15, exact_object_text 187. ruff and mypy clean.
- Owner items from P1:
  - The test oracle renders the whole page, not the click clip as P1 wrote it, and the probe widens D6's "click rect ± tolerance" clip by the row's reach. Both are needed because of MuPDF's clip culling (PITFALLS). Ratify both. For P2, a whole CAD sheet at 288 dpi is costly, so use a clip widened by a fixed generous margin there.
  - With D3 removed, callers without `streams=` are back to the 470b9e0a radius test. That includes production (`PDFModel.vector_select`), so the over-select past butt ends returns there. Wiring is outside P1.
  - Not run: plan-code-reviewer (this session has no Agent tool), the other vector test files (`test_vector_scan`, `test_vector_scan_child`, `test_vector_index_queries`, `test_vector_movable_subset`, `test_vector_select_model`, `test_vector_delete_*`) and `run_suite.py`. Child parity was checked through `transport._read` on the payload bytes, not through a real child process.
