# B7 drafts step 6c: production ExtGState table (design draft, revision 2)

Status: DRAFT by Claude, 12-14. Not implemented. Rev 1 went to Carbon the same day (8 findings, 7 must-fix, all
checked against the code, section 8); this is rev 2, the one fix round (D21): not sent to Carbon again, the
end-of-lane slice review covers the implementation. Where section 8 and an earlier section disagree, section 8 wins.
Owner items are marked U/R/S and go through the queue (`scripts/owner_ask.py`) only when the slice reaches them;
none is asked by this draft.

## 0. What is already decided

- plans/b7-gs-lw-lc.md D1 (allowlist B), D2 (budgets 8 / 4 / 4,096 / 127 B / 1 MiB; over budget = bytes-only, no
  refusal), D4 (production passes an EMPTY table until the reader-revision class is fixed), D6-D8 (pen table + pen
  id per row, index schema 3; the real page render gates every click and a same-box probe attributes it).
- The reader-revision class D4 waited for is fixed: 4a (D17, D28: the published revision stamp
  `(session id, handle_generation, content_revision)`), 5 (D32: selection carries that stamp; `install_vector_index`
  refuses an index scanned under another revision; `_live_vector_selection` drops a selection whose revision or index
  moved). So 6c no longer needs its own dispatch revision: the stamp is that revision.
- `resolve_extgstate` (model/vector_paths/extgstate.py) and both scanners' `extgstate=` parameter exist and are
  tested (gs-lw-lc step 1 + review round); every production caller passes the default `EMPTY_EXTGSTATE`.
- Verification review S5a (12-01, plans/vector-delete-ui-verification-r1.md): a fully transparent (`/ca 0`) fill over
  a visible line is picked instead of the line, in G and F.

## 1. Why wiring the table alone does not fix S5a

The gate is right: `PageInk` renders the real page, so the line under the invisible fill is ink. The wrong pick is
in attribution:

- `probe._content` (probe.py:282) draws every candidate as `0 G 0 g`, opaque, with no `gs`.
- `probe.probeable` (probe.py:329) admits every fill-only row that is not clipped, impure, stream-spanning or
  singular; the rows it refuses (a `q <box> re W n` wrapper makes every row CLIPPED) take the bytes-only test behind
  the gate, which reads no alpha either (rev 2, C-1).
- `resolve_extgstate` validates `/ca` and `/CA` but drops their values: `PenUpdate` is `(LW, LC, LJ, ML)` only.
  A `/ca`-only state is admitted as a pen no-op (gs-lw-lc table row "(None, None)").

So with the table wired, the `/ca 0` fill becomes a known-pen row and is still drawn opaque, meets the line's ink,
and wins as the topmost row. 6c therefore has two halves: (A) alpha reaches the probe; (B) the table reaches
production with an identity that every consumer checks.

## 2. Shape

### 2.1 Resolver: alpha is part of the update (A)

- `PenUpdate` becomes `StateUpdate = (lw, lc, lj, ml, fill_alpha, stroke_alpha)`; `None` keeps the field (as today).
  `/ca` -> fill_alpha, `/CA` -> stroke_alpha, both finite in [0, 1].
- `/CA 0` is admitted (today `_valid` requires `0 < CA`). With the probe drawing real alpha (2.4) an invisible stroke
  is no longer a hazard to admit; it is the case to get right.
- `/SMask` other than `/None`, `/BM` other than `/Normal` `/Compatible`, `/TR` `/TR2` functions, and every key
  outside allowlist B keep making the whole state unknown (today's rule). Unknown now means unknown pen AND unknown
  alpha for both paints.
- `/D` (dash from `gs`) stays OUT of 6c: such a state stays unknown (bytes-only test behind the real-ink gate, where a
  dash-gap pixel without other ink is already no pick). The plans/b7-drafts.md line "dash from `gs`" is narrowed to
  this. Step 0 counts `/D` states in test_files; a later item if the count matters.

### 2.2 Scanners: alpha state in lockstep (G and F)

- Graphics state gains `fill_alpha`, `stroke_alpha` (float, NaN = unknown), saved by `q`, restored by `Q`, initial 1.0.
- At `gs`: admitted update sets the supplied fields, keeps the rest (including NaN); `UNKNOWN_PEN` lookup sets both
  alphas to NaN (with width, cap, join, miter as today). A later admitted `/ca` does NOT clear NaN that came from an
  unadmitted soft mask in the same `q` level: soft-mask uncertainty is a separate sticky bit (`soft_unknown`) that only
  `Q` clears (gs-lw-lc design 2, "a later valid /LW cannot establish that an earlier soft mask disappeared").
  Effective alpha = NaN while `soft_unknown`, else the tracked value.
- F emits alpha setter events next to its width/cap events and passes the same table through its whole-page fallback
  to G. `test_vector_scan_fast._same` compares the new table byte for byte (it already compares pens and dots).

### 2.3 Index schema 4: a paint table

- New `paints` table, dtype `[("fill_alpha", "<f4"), ("stroke_alpha", "<f4")]` (NaN = unknown), deduplicated like
  `pens`, plus `paint_id` int32 per row. Kept apart from `pens` because `pen_id == -1` already means "unknown pen"
  and fill-only rows need alpha without a pen. Every row gets a paint id (the default `(1, 1)` row is id 0 on every
  page that paints anything).
- `transport`: `_INDEX_SCHEMA = 4`; `_validate_paints` (each alpha NaN or finite in [0, 1]; ids in range, first-use
  order, no duplicate rows, as `_validate_pens`); metadata gains `extgstate_digest` (hex, 2.6). Missing or other
  schema, wrong digest -> load refused (`SCAN_ERROR`), nothing installed.
- Resident memory: 8 bytes per distinct paint + 4 per row; counted in `resident_bytes` like the pen tables.

### 2.4 Probe draws the row's alpha (A)

- The probe page (private, never saved) gets one ExtGState resource per distinct finite alpha pair the click needs,
  created lazily under the probe lock: `/Ak <</ca f /CA s>>`, k from a dict on the `PageInk`. `_content` and
  `_dot_content` emit `/Ak gs` after `0 G 0 g`. A row whose alphas are both 1 emits nothing (today's bytes, so every
  opaque result is unchanged).
- Then the existing read decides: on painted pixels the row shows as a blend, `255 * a` of change, below `VISIBLE`
  (8/255) for `a < 8/255`; on bare paper as coverage `255 * a`. A `/ca 0` fill has no own ink and falls through to the
  line. A `/ca 0.5` fill over a line does tint it and is picked: the oracle (real page with that row's paint replaced
  by `n`) agrees, since removing it changes the pixels.
- The `seen` cache key gains the paint id (two identical paths at different alpha are different probes).

### 2.5 Unknown alpha: a decided outcome (REPLACED in rev 2 by section 8, C-5: unknown alpha keeps today's opaque probe)

A row whose effective alpha is NaN (unadmitted `gs`, soft mask) cannot be drawn truthfully. Marking it unprobeable
does not help: it then falls to the bytes-only test behind the gate, and the gate passes because the line beneath is
ink. Rule (D11 shape): when, walking topmost first, the first row that would win has unknown alpha for the paint it
uses, the probe keeps walking; if any lower row also meets the real ink, the click returns `unresolved` (picks
nothing, keeps the selection, says why: D14 message 「無法判定的點選」); if none does, the unknown-alpha row is the only
explanation of the ink there and wins. Oracle tests pin both branches. Cost: one extra probe walk only on clicks whose
top candidate is unknown-alpha. Step 0 measures how many CAD clicks this turns into `unresolved`; above 1 % of
random clicks on either CAD file it becomes an owner item (U) before the flag.

### 2.6 One snapshot, one identity, every consumer (B)

Capture: `vector_page_source(page_num)` returns `(streams, frame, table)` from one GUI-thread read; `table` =
`resolve_extgstate(doc, page.xref)`. The digest (gs-lw-lc design 3): version tag, rows sorted by decoded name bytes,
length-prefixed names, an explicit tag per field (KEEP vs value), float32 values, integer cap/join; renumbering xrefs
does not change it; a known no-op hashes differently from a missing name. Computed by one function
(`extgstate.table_digest`) used by the parent, the child, the loader and the checks below.

| Consumer | Today | 6c |
|---|---|---|
| in-process worker (vector_edit_coordinator.py:84) | no table | `scan_page(..., extgstate=table)` |
| child job (vector_edit_coordinator.py:308, helper_main.py:149) | head `frame, dir, lengths` | job schema 2: + `extgstate` rows + `extgstate_digest`; child validates rows and recomputes the digest, mismatch = `SCAN_ERROR`; head over 4 MiB refused by the parent before submit (`TOO_LARGE`) and by the child before parsing |
| loaded index (transport) | schema 3 | schema 4 with `extgstate_digest`; the coordinator compares it with the digest it sent, mismatch = refused |
| `install_vector_index` | revision stamp | unchanged: the stamp (D28) already refuses an index of another revision |
| `PageInk` / `probe.matches` (pdf_model.py:5008, probe.py:332) | stream digests | + the ink build resolves the table again and `matches` compares its digest with the index's; mismatch = no ink (bytes-only, as today for a stream mismatch) |
| `VectorSelectionInfo.digest` (pdf_model.py:5081) | sha256 of stream digests | sha256 of stream digests + ExtGState digest |
| `plan_delete` + derived rescan (edit.py:86, :148) | stream digests; rescan with no table | `vector_plan_inputs` returns the fresh table; its digest must equal the index's, else `VECTOR_SELECTION_STALE`; the derived rescan uses that same table (else the derived index stops matching a fresh scan); `VectorPlan.extgstate_digest` |
| `commit._run` pre-write (commit.py:345-350) | stream digests, frame | + live table digest == `plan.extgstate_digest`, else STALE before the draft is opened |

Is the digest redundant with the revision stamp? For writes through the model, yes: every model write moves
`content_revision` or `handle_generation` (D28), and the selection, index and plan all carry the stamp. It is kept
because (1) the child and the transport file are outside the model and need a self-checking payload, (2) a raw
`xref_set_key` by code that bypasses the write gate is exactly the class gs-lw-lc design 3 named, and the check
costs one resolve. The tests mutate `/LW` and `/ca` by a raw write with the revision held still, so the digest is what
refuses them.

### 2.7 A holder with no file bytes after a delete (probe P-6c-1, measured 12-14; the rule is REPLACED in rev 2 by section 8, C-6)

`_duplicate_names` proves "no key twice" by lexing the holder's bytes from the file. When resources are inline, the
holder is the page dictionary. A delete on the D16 copy path rewrites the page's `/Contents`, and the published
handle after the swap is the edited draft.

P-6c-1 (scratchpad probe, PyMuPDF 1.27.1, Windows venv; private document opened from bytes, inline
`/Resources <</ExtGState <</G0 <</ca 0>> /G1 <</LW 8>>>>>>`): opened, the page entry is `('n', 193)` and the table
has both names; after `xref_set_key(page, "Contents", ...)` (what the delete does) the entry is `('n', 0)` and
`resolve_extgstate` returns EMPTY; the same after `update_object` on the page. `pdf_obj_is_dirty` on the loaded page
is 0 in all three states, so the dirty bit cannot tell an edited holder from a clean one. So without a rule, the
first delete on an inline-resource page silently turns the table off for that page (S5a and the pen gains return).

Rule: an attestation per session. Every successful raw-lex proof records `(holder xref, sha256 of the exact print of
the holder's ExtGState subtree, values resolved as the resolver resolves them) -> the proof's (ambiguous, repeated)
name sets` on the session (bounded: one entry per page holder, dropped with the session). A later resolve whose holder
has no offset looks the live subtree's print digest up: hit = the recorded sets are used; miss = over budget (EMPTY,
bytes-only, logged). The draft carries the source session's attestations into the published handle (same session id;
D16's outcome check, commit.py:275, already proves every page key except `/Contents` unchanged). A save and reopen
gives the holder an offset again and the file proof runs as before. Red test R8 (section 4) plus R8b: a raw edit of
the inline ExtGState after the delete (print digest changes) -> EMPTY, not the old proof.

### 2.8 GUI-thread cost (REPLACED in rev 2 by section 8, C-8)

`resolve_extgstate` (with the raw-lex duplicate pass) now runs on the GUI thread at every scan request, every ink
build, every plan and every commit. Budget: 10 ms per call on both CAD files and on the 4,096-state limit file, measured
in step 0 (median and max of 20). Over budget: the plan and commit checks reuse the index's table when the revision
stamp is unchanged and only the ink build and scan request resolve; if a single resolve is over budget, it becomes a
finding before any wiring.

## 3. Alternatives

- Treat every fill with `ca < 1` as unprobeable: does not fix S5a (2.5). Rejected.
- Compare candidate colour to the real pixel colour instead of drawing alpha: needs the row's colour state (patterns,
  colour spaces) and fails for any blend. Rejected; alpha via a probe ExtGState is one resource dictionary.
- Read alpha from MuPDF's own interpreter (a filtered device over the page): per click it is the full-page cost D6
  measured (300 ms on CAD). Rejected.
- Drop the digest and rely on the revision stamp: leaves the child/transport payload unchecked and the raw-write class
  open (2.6). Rejected.

## 4. Red-light tests (write first; G and F; in-process and child where it matters)

Expected picks come from the oracle (real page rendered as is and with the candidate row's paint replaced by `n`;
the topmost row whose removal changes a pixel within the tolerance, or nothing), never from the code under test.

- R1 S5a: `/ca 0` fill over a visible line, click on the line -> the line. Today: the fill.
- R2 alpha ladder: fill at `ca` 0, 0.02, 0.5, 1 over a line -> line, line, fill, fill; stroke at `CA` 0 over a fill ->
  the fill.
- R3 unknown alpha (2.5): fill under `/SMask <<...>>` over a line -> `unresolved`; the same fill over bare paper ->
  the fill. `/ca 1` after the soft mask in the same `q` -> still unknown; after `Q` -> known.
- R4 production path: through `PDFModel` + `VectorEditCoordinator` (child and in-process) a `gs /LW 8` stroke is picked
  at 3 pt from its centreline (today: not picked, width NaN), and the loaded index's `extgstate_digest` equals the
  parent's.
- R5 stale by raw write: after selection, `xref_set_key` on the shared ExtGState `/LW` (then `/ca`) with the revision
  held still -> `plan_delete` returns STALE; after planning -> `commit_delete` STALE before the draft opens; zero
  writes, no history record, the selection kept.
- R6 transport and job: schema 3 file, wrong digest, malformed row (NaN width, alpha 2, unsorted names, duplicate
  name), head at 4 MiB - 1 and 4 MiB + 1 -> refused / accepted as stated.
- R7 parity: `_same` over the fuzz programs with generated tables including alpha and soft masks; empty table output
  byte-identical to schema 3's tables plus the default paint row.
- R8 dirty holder (2.7): inline resources, `/ca 0` fill over a line plus another row; delete the other row; on the
  published handle click the line -> the line; the derived index equals a fresh rescan (all tables, digest).
- R9 ink digest: an index whose table digest differs from the live page's -> no ink, bytes-only, logged.

## 5. Step 0 (before red tests; numbers go into this file)

- P-6c-1: DONE 12-14 (2.7): edited holder `('n', 0)`, table EMPTY, dirty bit 0 throughout.
- Census on test_files: states with `/ca` or `/CA` < 1 (file-wide count exists: 225 of 4,419 files), states with
  `/D`, states with a non-None `/SMask`.
  Measured 12-14 (scratchpad census.py; `/Type /ExtGState` objects file-wide, printed form, so an untyped state is
  missed): 4,419 files, 15,832 states. `/D`: 1 state in 1 file (O-2 closed: out of 6c). Non-None `/SMask`: 5,892
  states in 61 files (2.5's unknown-alpha rule applies there). `/ca` or `/CA` below 1: 4,798 states in 122 files
  (the earlier 225 counted any alpha key below 1 by another method). `/ca 0`: 58 states in 16 files; `/CA 0`: 77 in
  17 (the S5a class and the newly admitted `/CA 0`).
- Both CAD files: rows with known pen / known alpha with the table wired (today: every row pen -1), and the share of
  100 random clicks plus the densest cell that 2.5 turns `unresolved`.
  Measured 12-14 (Windows venv, page 1, scratchpad step0.py): test_files/cad_vector/before.pdf 414,510 rows, pen known
  0 % with the empty table, 95.6 % (396,211) with the table; its one state `/GS0` (`/OP /OPM /SA /SM /op`) is
  admitted as a no-op, so every row's alpha is known (1). test_files/hvac-dwg.pdf page 1: 421 rows, pen known 0 % with
  and without the table (unknown for reasons other than `gs`); `/GS7` (`/BM /Normal /ca 1`) and `/GS8` (`/CA 1`)
  admitted, alpha known. So on both CAD files 2.5 can turn no click `unresolved` (no unadmitted state), and O-1 does
  not arise from them; the click-latency re-measure with pens known on before.pdf is still owed (the probe now draws
  the 95.6 % stroked rows that used to take the bytes-only test).
- Resolver cost (2.8): before.pdf median 0.18 ms, max 0.41 ms; hvac-dwg median 0.36, max 0.53 (20 runs each). The
  4,096-state limit file is still owed.

## 6. Ordering (one implementer run, three commits on the lane)

1. Resolver alpha + scanners + schema 4 + transport (R2-R3 at scanner level, R6 schema half, R7).
2. Probe draws alpha + unknown-alpha rule (R1-R3 end to end, R9).
3. Production wiring: `vector_page_source` triple, job schema 2, digest at every consumer, holder rule (R4, R5, R6
   job half, R8).
Flag PDF_EDITOR_VECTOR_EDIT stays OFF. Slice review covers 6c with the rest of the lane (D21).

## 7. Open points

- O-1: closed in rev 2 (C-5: no `unresolved` from unknown alpha).
- O-2: `/D` in `gs` (2.1): closed by the census (1 state in 4,419 files).
- O-3: forms (`Do`) are not descended (unchanged): a form's own ExtGState never enters the table.
- O-4 (residual, TODOS, before the flag with the others of OA-20261130-01): a row under an unadmitted state (non-None
  `/SMask` 5,892 states in 61 files, `/BM` other than Normal, ...) is still probed opaque, so an invisible one over
  other ink is still picked (C-5). Not an owner ask by itself: it is today's behaviour, narrowed from every `gs` to
  the unadmitted ones.

## 8. Carbon design review of rev 1 (12-14) and what changed

agy plan mode, read-only, one run with the B-1 code review (that part: plans/b7-drafts-decisions.md D38 note). Each
finding was checked against the code before it was taken; all eight hold. C-n = Carbon's item n.

- C-1 (must-fix, true: probe.py:326 refuses CLIPPED, and CAD/office pages wrap content in `q <box> re W n`): the
  alpha must also gate the rows the probe does not draw. Change: in `index._row_hits` / `dot_hit` (the bytes-only
  test), a fill part whose known fill alpha is below `VISIBLE / 255` and a stroke part or dot whose known stroke
  alpha is below it never hit (`B`: both parts judged apart). Unknown alpha (NaN) keeps today's hit. Red test R1c:
  R1 inside a `q 0 0 W H re W n ... Q` wrapper, G and F.
- C-2 (must-fix, true: transport.py:231-233 requires first-use order and every row used; scan_fast.py:1310
  `np.unique` on a structured key does not merge NaN; `_finish_empty` takes no table): the paint table is built in
  first-use order with no pre-seeded default (a page with no path has an empty table, valid); alpha values are
  canonicalised before keying (one NaN bit pattern, `-0.0` -> `0.0`, float32), and both scanners dedupe on those bytes;
  `_finish_empty` receives the table and writes its digest. R7 adds: first painted row under `/ca 0`, a soft mask over
  two paths in a stream above the accelerate threshold (F's path), a comment-only stream on a page with ExtGState.
- C-3 (concern, taken: probe.py:72-73 puts `/Resources << >>` inline on the probe page, which stays loaded across
  clicks): `_probe_pdf` creates an indirect, empty `/ExtGState` dictionary once and the page's `/Resources` points to
  it; new `/Ak` entries are written into that dictionary with `xref_set_key_exact` (the test_exact_object_text guard),
  never by replacing the page object. Red test: a second click needing a new alpha level after the first click's
  render still sees it (R2 run as one `PageInk` across all levels).
- C-4 (must-fix, true: `_vector_page_ink` returns the cached ink without any check, pdf_model.py:5002-5004;
  `vector_index` checks only the revision; the controller calls `plan_delete(*inputs)` at pdf_controller.py:5503; the
  info field is `stream_digest`, object_requests.py:126): (1) a new model method `vector_index_current(page_num)`
  resolves the table (measured 0.2-0.5 ms), compares its digest with the installed index's and evicts that page's
  index on a mismatch (with it the ink and the selection), then returns `vector_index(page_num)`; the controller's
  click path calls it instead of `vector_index` at pdf_controller.py:5398, so an evicted page takes the existing
  pending-click + `ensure_index` branch (checked 12-14: a `None` from `vector_select` itself would only drop the
  click, `_vector_apply_query`; one controller line changes); `vector_index` itself stays a revision check (it runs
  inside every `_live_vector_selection`); `vector_plan_inputs` runs the same check and returns `None` (STALE toast)
  on a mismatch instead of raising; (2) `PageInk` takes
  the table `vector_page_source` already resolved (no second resolve); (3) `vector_plan_inputs` keeps returning a
  3-tuple and `plan_delete` keeps its signature: the table rides on the index (`index.extgstate`, the immutable
  snapshot the scan used, transported as the job rows), so the derived rescan reads it there and the controller call
  site does not change; the controller test that runs the real delete covers it; (4) the field is
  `VectorSelectionInfo.stream_digest`, renamed nowhere: its value becomes sha256(stream digests + table digest).
- C-5 (must-fix, true): the 2.5 rule is withdrawn. Its "only explanation of the ink" is false because `PageInk`
  renders text, images and shadings that are not rows; it walks only the candidates of pass 2 (`index.py:255`); and
  on an EMPTY table (over budget, or an attestation miss) every `gs` row has unknown alpha, so a page with a white
  background rectangle would answer `unresolved` to every click, against D2 ("over budget = bytes-only, no refusal").
  Rev 2: unknown alpha keeps today's behaviour exactly (opaque probe, bytes-only hit); known alpha below VISIBLE never
  wins (2.4, C-1). R3 becomes: under a soft mask the fill is still picked over a line (pinned as today's behaviour,
  O-4) and an over-budget page picks exactly what it picks today (schema-3 comparison). C-5's third case (an unprobed
  soft-masked round dot over a known dot on bare paper picks the lower dot, index.py:369-371) does not depend on 6c;
  it goes to TODOS as a pre-existing D11 item.
- C-6 (must-fix, true: the draft is opened from `serialize_in_memory` bytes, so after the first delete every holder
  has a file offset again and its bytes hold MuPDF's collapsed dictionary: the file proof then admits a state the
  source refused, the table digest flips, the derived index no longer matches a fresh scan, and an attestation keyed
  by holder xref misses indirect state holders, sessionless models and renumbering). Rule, replacing 2.7: a per-model
  attestation map (the active session's, the model's own without a session) keyed by (decoded name, sha256 of the
  exact print of the STATE dictionary as the resolver resolved it); value = refused (ambiguous/repeated) or proved.
  (a) On a handle opened from a file by the user (open, reopen after save) the file proof always runs and its verdict
  wins; it is recorded. (b) On a handle the session produced by serializing (the delete draft, an Undo/Redo
  candidate; the model marks it at the swap) no file proof ever runs: the map decides, and a refusal recorded for that
  (name, print) anywhere in the session dominates a proof (MuPDF prints `<</LW 4 /LW 16>>` and a clean `<</LW 16>>`
  alike, so the same key can hold both: refused wins, an under-select); a miss is over budget (bytes-only). (c)
  Refusals never expire; past 8,192 entries a new state is not recorded and a page that needs it is over budget
  (logged), existing entries are never dropped (a dropped refusal would re-admit the duplicate on the next draft). An
  in-app write that adds a state to an inline-resource page misses on a serialized handle and stays bytes-only until a
  save and reopen (logged; no such production write exists today). R8 is rebuilt: a stream shared with page 2 forces the D16 copy path, the test
  asserts the page entry's offset is 0 after the delete, then clicks; R8c: a source with `/G1 <</LW 4 /LW 16>>`
  keeps `/G1` refused after a delete, an Undo and a Redo, and the derived index equals a fresh rescan; R8d: two pages
  with an inline `/G1` that prints the same, clean on one and `/LW 4 /LW 16` on the other, scanned in both orders on
  the opened file (each page keeps its own file verdict) and after a delete (both refused).
- C-7 (must-fix, true): R4 picks today already (`tol` 3 pt vs ink to 4 pt): R4 clicks at 3.5 pt with `tol` 1 pt.
  R5's raw `xref_set_key` drops the state from the table, so it passes even if the digest ignored values: a unit test
  hashes two tables that differ only in one `/LW` value, one `/ca` value, KEEP vs a value, and asserts four different
  digests; R5 then mutates through `xref_set_key_exact` on an indirect state that keeps its proof (the attestation
  miss turns it EMPTY, also a digest change; both variants asserted). R8 as in C-6. R7 as in C-2.
- C-8 (must-fix, true: extgstate.py:180-197 reopens and re-inflates the object stream and re-lexes its header from
  byte 0 for every indirect state, O(N^2) up to 4,096 states): one resolve opens each object stream once, lexes its
  header once into a number -> offset map, and shares ONE work budget across all its proofs (4 MiB inflated, 1 MiB
  lexed; past it the page is over budget, bytes-only); attestation hits (C-6) skip proofs entirely. 2.8's "reuse the
  index's table" fallback is dropped (it would disable C-4's raw-write check). Step 0 adds the worst case: 4,096
  indirect states saved with `use_objstms=1`, budget 10 ms per resolve. The click-latency re-measure on before.pdf
  (95.6 % of rows now probed) is a gate before commit 3: max 50 ms at 3 pt, 107 ms at 30 pt (D12), else the probe
  for strokes stays off on that page class and the number goes in this file.

Ordering after rev 2: commit 1 = resolver alpha, attestation map, one-pass object streams, scanners, schema 4,
transport (R2, R7, digest unit test); commit 2 = probe alpha with the pre-allocated resource and the bytes-only alpha
gate (R1, R1c, R2 end to end, R3 pins, R9); commit 3 = production wiring incl. click-time digest check and eviction
(R4, R5, R6, R8, R8c), after the latency gate.
