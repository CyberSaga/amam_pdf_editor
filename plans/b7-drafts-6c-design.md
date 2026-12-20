# B7 drafts step 6c: production ExtGState table (design, revision 3)

Status: Claude, 12-14 / 12-15. Rev 1 went to Carbon the same day (8 findings, 7 must-fix, all checked against the
code, section 8); rev 2 was the one fix round (D21). Rev 3 (12-15, owner) adds section 9: the table is resolved once
per page per published revision and every later consumer runs a cheap identity check (A); that one resolve gets a
state-scaled cost with C-8's work caps instead of 10 ms (B). Not sent to Carbon again; the end-of-lane slice review
covers the implementation. Where sections disagree: 9 wins over 8, 8 over the earlier ones.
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
- 12-15 (Windows venv, idle machine; scratchpad gs_scale.py, realtop.py, click_latency.py):
  - Click-latency gate (C-8) PASSES, narrowly. before.pdf page 1, index scanned with the table (pen known 95.6 %),
    205 clicks through `PDFModel.vector_select` (5 densest 20 pt cells + 200 row centres, seed 12), first click
    excluded (ink build 420-440 ms). Two runs: 3 pt median 22.4-22.9 ms, p95 26-29, max 47.2-48.5 (gate 50);
    10 pt max 51-54; 30 pt median 60, p95 102-104, max 105.8-106.8 (gate 107). Empty table on the same points: 3 pt
    max 34.5, 30 pt max 102.8. Probes per click median 1, max 99 at 3 pt (one dense cell). No click got a
    no-pick reason. The margin is 0.2-2.8 ms (30 pt: 0.2 ms on the second run): a slower machine misses it, so
    commit 3 should not add work to the click.
  - 4,096-state resolve FAILS the 10 ms budget, and C-8's remedy alone does not close it. Generated page, 4,096
    indirect `/Type /ExtGState` states, median of 5: in object streams (17 streams) 2,062 ms; plain objects 235 ms.
    Linear in the state count both ways (objstm 512/1,024/2,048: 180/358/1,029 ms; plain: 29/58/117 ms). The objstm
    surplus is `_duplicate_names` re-lexing the stream header per state (1.05 M `integer()` calls), which C-8's
    one-pass header map removes; the remaining ~57 us per state (raw-lex duplicate pass about half, typed `_state`
    about a quarter) is the floor, so 10 ms holds only up to about 170 states.
  - Real pages over budget today (test_files, page-level `/ExtGState` counts, first 200 pages per file): 5,575 pages
    carry a table; 84 have more than 8 states, 4 more than 256. mozilla-pdf/issue840.pdf p1 (408 states) 17.6 ms,
    issue18765.pdf p1 (268) 13.0 ms; issue4387 p1 (102) 5.0 ms; issue14821 p1 (54) 2.6 ms. The veraPDF 6-1-12-t06
    page (4,100 entries) is refused at the limit in 0.0 ms.
  - Finding (open, before commit 1): the 10 ms budget and `MAX_STATE_ENTRIES` 4,096 cannot both hold. Ways out, not
    chosen: a lower count limit (pages above it bytes-only, as over budget), one resolve per published revision with
    a cheaper per-click identity check than a fresh resolve (C-4 needs the raw-write check), or a budget that scales
    with the state count.
  - 12-15 analysis (Claude, then Codex Astra on the same question, read-only; both agree; not adopted yet): the last
    two do not conflict. A = when to resolve: once per page per published revision, at capture; click, plan and
    commit run a cheap identity check; a mismatch at click evicts index, ink and selection (C-4 path), at plan or
    commit returns STALE. B = how long that one resolve may take: a state-scaled budget, with C-8's work caps kept.
    B alone puts the full resolve on every click (235 ms at 4,096 states after C-8, gate 50 ms), so A comes first.
    `table_digest` stays for the child, the transport and the derived index; the cheap check only says the local
    snapshot is still valid. Prototype check (scratchpad fp.py: sha256 over `xref_object(compressed=True)` of the
    page, the holder and each state it references): 4,096 states 6.7 ms (objstm) / 10.0 ms (plain), 408 states
    0.9 ms, 1 state 0.02 ms; a raw `xref_set_key` on a state changes it. To be sound the check must cover every input
    the resolver reads, recorded during the full resolve, and any input it cannot verify is a miss: the page, the
    `Parent` chain with each ancestor's `/Type` (extgstate.py:82-99), the effective `/Resources` and `/ExtGState`,
    every indirect hop with its generation (`_direct`, :63-77) incl. values inside states and the first `/BM` array
    item (:242-244), missing or refused entries, the xref entry type and offset of every holder the duplicate proof
    read (a raw write can keep the print and drop the offset, P-6c-1), the handle's provenance (opened from a file vs
    serialized, C-6) and the attestation map's size (a new refusal can only make a cached admission stale). Open
    beyond A: the first resolve still stalls the GUI thread up to ~235 ms on a 4,096-state page (real corpus max
    17.6 ms); moving it off the thread needs a snapshot that keeps the raw evidence (Astra), not taken now.
  - Resolved 12-15 by the owner: A + B adopted (section 9); the first resolve stays on the GUI thread.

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
  the unadmitted ones. Decided 12-19 (owner, OA-20261219-01 = B, D44): stays as it is and is a known limit; the real
  effect (how many clicks on the 61 soft-mask files and the CAD files land on an invisible row) is measured before
  the flag goes on, then re-decided. Answering `unresolved` instead is not "a few clicks": C-5 shows it would hit
  every click on a page whose table is empty.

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
  for strokes stays off on that page class and the number goes in this file. WIDENED 12-17 (D42, owner): the gate is
  now 60 ms at 3 pt and 120 ms at 30 pt and the probe stays on for every page class (section 9.8).

Ordering after rev 2: commit 1 = resolver alpha, attestation map, one-pass object streams, scanners, schema 4,
transport (R2, R7, digest unit test); commit 2 = probe alpha with the pre-allocated resource and the bytes-only alpha
gate (R1, R1c, R2 end to end, R3 pins, R9); commit 3 = production wiring incl. click-time digest check and eviction
(R4, R5, R6, R8, R8c), after the latency gate.

## 9. Rev 3 (12-15, owner): resolve once per revision, identity check after (A); state-scaled resolve (B)

Why: step 0 (section 5, 12-15) measured the resolve at about 57 us per state after C-8, 235 ms at the 4,096-state
limit, 17.6 ms on a real page (issue840, 408 states), while rev 2 ran it at every click, plan and commit and the
click-latency gate on before.pdf has 0.2 ms to spare at 30 pt. A 10 ms budget and the 4,096 limit cannot both hold.
Claude and Codex Astra (read-only, 12-15) both recommend A first and B only for the one resolve; owner adopted it
12-15 and ruled that the first resolve stays on the GUI thread.

### 9.1 When the table is resolved (A)

- One full resolve per page per published revision, at capture: `vector_page_source` (the scan request) returns the
  streams, the frame and an `ExtGStateCapture(table, digest, deps)`. Nothing else resolves while that capture is the
  page's; a rescan after an eviction captures again.
- Every later consumer runs `extgstate.identity_holds(doc, capture.deps, attestations)` instead of a resolve:
  - click (`vector_index_current`, C-4 (1)): a miss evicts the page's index, ink and selection; the click takes the
    existing pending-click + `ensure_index` branch, which captures again.
  - `vector_plan_inputs`: a miss returns `None` (STALE toast), no re-resolve.
  - `commit._run` before the draft opens: a miss, or `capture.digest != plan.extgstate_digest`, is
    `VECTOR_SELECTION_STALE`, zero writes.
  - the ink build: uses `capture.table` (no resolve) after an identity check; a miss = no ink (bytes-only).
  - D60 exception (12-20), at the one chokepoint `PDFModel.vector_page_capture`: a MuPDF write of the live handle
    that publishes nothing (snapshots, isolated copies, the delete's before-image) moves its object-stream entries
    o -> n without a new revision, and the records include the entry type, so every stored capture would miss. When a
    stored `o` record now reads `n` (`extgstate.layout_moved`), the page is captured once more and the result kept
    only if it verifies, its digest equals the stored one and `extgstate.layout_only_drift` holds (every differing
    record a strict o -> n move with the same number, generation, offset, reals and print; only the emptied object
    stream may drop out). Otherwise the consumer sees the miss as above. One attempt per stored capture (a weak
    per-session mark); the fingerprint keeps the entry type.
- Publish rebinds (delete, Undo, Redo): every publish serializes, so the new handle has other offsets and the
  serialized provenance, and the old deps would miss on the first click after every delete (a whole-page rescan,
  seconds on before.pdf). So at each publish the model captures again on the new handle (one resolve, decided by the
  C-6 attestation map, no file proof) for each page whose index it keeps; the derived or carried index stays installed
  only if the new capture's `table_digest` equals the digest that index was built with, and the cache entry's capture
  is replaced by the new one; if the digests differ the page has no index and the next click rescans. Hence
  `ExtGStateCapture` is produced without a scan, and the capture lives on the model's cache entry, not on the index.
  Cost: one resolve per kept page per publish (a few ms on real pages). Red test (commit 3): after a delete the first
  click does not evict (a counter on evictions/rescans), and after a delete whose re-capture changes the digest it
  does.
- `table_digest` (2.6) is unchanged and still the identity the child job, the transport file, the loaded index and
  the derived rescan compare. The identity check only answers "is the local snapshot still what a fresh resolve would
  return"; it never crosses a process.

### 9.2 What the identity check covers (the fingerprint scope)

The resolver records its dependencies while it resolves; the check recomputes each one and any difference, any
failure to read one, or any dependency it cannot verify is a miss (a miss costs one resolve, never a wrong hit).

- Every indirect object the resolver dereferenced or whose raw bytes the duplicate proof read, as
  `(num, gen, xref entry type, xref entry offset, sha256 of the object's tight print)`, the print NOT following
  references (each referenced object is its own dependency):
  - the page, each `Parent` node walked with its `/Type` (extgstate.py:82-99), an indirect `/Resources`, an indirect
    `/ExtGState` holder;
  - each indirect state and every indirect hop inside it (`_direct`, :63-77), including values such as `/LW 5 0 R`
    and the first `/BM` array item (:242-244);
  - a reference that resolves to nothing or fails is recorded as missing (a later raw write that creates it is a
    miss);
  - the holders the duplicate proof lexed, and for a compressed object its object-stream container. The entry type
    and offset are part of the key because a raw write can keep the print and drop the offset (P-6c-1: `update_object`
    with the same text); a container or holder without a file offset at check time is a miss.
- Inline (direct) dictionaries are covered by the print of the indirect object that holds them.
- The handle's provenance (opened from a file by the user vs serialized by the session, C-6 (a)/(b)) and the
  attestation map's refusal count: a new refusal can only make a cached admission stale; a new proof never can (on an
  opened handle the file verdict wins, on a serialized handle nothing records).
- The revision stamp is checked first and separately (`vector_index`, D28); the identity check runs only inside an
  unchanged stamp.

Cost (prototype, scratchpad fp.py, `xref_object(compressed=True)` + sha256): 1 state 0.02 ms, 408 states 0.9 ms,
4,096 states 6.7 ms (objstm) / 10.0 ms (plain). The check does no lexing and no inflating; work is one print per
dependency (pinned by a counter test, not by wall time).

### 9.3 How long the one resolve may take (B)

- No wall-clock budget for the capture resolve. Its work is capped as before: 4,096 states, 127-byte names, 1 MiB
  encoded table (D2), and C-8's per-resolve object-stream budget (4 MiB inflated, 1 MiB lexed); past any cap the
  page is over budget (EMPTY table, bytes-only, logged), as today. So its cost scales with the state count.
- C-8's one-pass object streams are required (each container opened and inflated once, its header lexed once into a
  number -> offset map): measured today 2,062 ms vs 235 ms for the same 4,096 states.
- Acceptance numbers after commit 1 (dev machine, idle, recorded in section 5, not a CI test): 4,096 states in
  object streams and plain both at most about 0.08 ms per state (about 330 ms); issue840 p1 at most its 12-15 value.
  A counter test pins linearity: each object-stream header is lexed once per resolve and the lexer work is bounded by
  a constant per state plus the headers.
- The capture resolve stays on the GUI thread (owner 12-15). Worst case is one stall of about 235-330 ms per page per
  revision on a page near the limit; the corpus maximum is 17.6 ms.

### 9.4 Red-light tests added by rev 3

- R10 identity (unit, commit 1): a capture then `identity_holds` is True on the untouched document; then one raw write
  each, every one a miss: page `/Resources` inherited from a `Parent` changed at the parent; an ancestor's `/Type`
  changed; an indirect `/LW 5 0 R` value changed at object 5; a `/BM [ 7 0 R ]` first item changed at object 7; a
  missing reference created by `update_object`; a holder rewritten by `update_object` with the same text (print
  equal, offset gone); a refusal recorded in the attestation map; provenance flipped. An unrelated object's raw write
  is a hit.
- R11 linear work (unit, commit 1): 4,096 indirect states saved with `use_objstms=1`: each container header is lexed
  once (counter on `_RawStateNames` / the header map), the identity check prints exactly `len(deps)` objects and
  lexes nothing.
- R5 (commit 3) runs through the identity check: the raw write with the revision held still is refused at click
  (eviction), at plan (STALE) and at commit (STALE, zero writes).

### 9.5 Ordering after rev 3

- commit 1 = resolver alpha, attestation map, one-pass object streams, the dependency record and `identity_holds`
  (`ExtGStateCapture`), scanners, schema 4, transport (R2, R7, the C-7 digest unit test, R10, R11, attestation-map
  unit tests at resolver level).
- commit 2 = probe alpha with the pre-allocated resource and the bytes-only alpha gate (R1, R1c, R2 end to end, R3
  pins, R9).
- commit 3 = production wiring: the capture on the model cache entry, the identity check at click, plan, commit and
  ink build, eviction, the publish rebind (R4, R5, R6, R8, R8c, the no-evict-after-delete test); the click-latency
  gate re-measured on the final code.

### 9.6 After the commit 1 review (12-16): R1, and the live handle that serializes itself

Found by the re-review of f3110b7b and a probe on the acceptance files; fixed in the commit after f3110b7b.

- **R1.** A capture whose object-stream container already held its bytes in memory (`stm_buf`) built a full table but
  its record was marked unreadable, so it never verified, even on the untouched handle. Now such a container is "no file
  proof" (`_NoFileProof`): the bytes in memory prove nothing about the holder, the record keeps the buffered flag and
  verifies on the untouched handle, and the state is decided by the attestation map (a miss: the page is bytes-only).
  A test now captures then runs `identity_holds` on the untouched handle for every layout (inline or indirect state,
  plain or object streams).
- **Live-handle serialization (found 12-16, pre-existing in the model).** `serialize_in_memory`, `open_isolated_copy` and
  `serialize_doc` run on the LIVE handle (`model/doc_bytes.py:244`; callers: the commit D15 draft,
  `cached_isolated_copy`, the text-commit snapshots, Save, the optimizer). Serializing rewrites the source's xref:
  object-stream entries go from `o` (container, ordinal) to `n` with the container number as offset. Measured on
  `before.pdf` (`[/GS0]` to `[]`), `hvac-dwg.pdf` (`[/GS7, /GS8]` to `[]`) and `cad_vector/before.pdf`: after one
  snapshot a fresh capture read the holder at that bogus offset ("expected integer"), the page went bytes-only and the
  known pens would have dropped from 95.6 % to 0 %. Fix: a holder the file cannot prove (offset gone, container in
  memory, bytes that do not parse) is no longer a reason to give up the page; the attestation map decides each state
  there, by name and print digest, recorded while the entries were still the file's. The identity check misses once
  after a serialization (the entries changed), the recapture reads the same table (same `table_digest`), and a second
  serialization changes nothing. An edit the map never saw is a miss and the page is bytes-only. The three files above
  keep their tables after a snapshot (probe in the session scratchpad), and `commit_state.slot_kind` (D16) only tests
  for a listed entry (`n` or `o`), so it is unaffected.
- **Commit 3 must.** (a) Capture a page (which records its verdicts in the map) before the live handle is first
  serialized, or accept that a page first read after a snapshot is bytes-only: it cannot be proved any more. Capturing
  when the page index is built is the cheap place; recording the original object-stream locations at open would remove
  the limit and is the next step if the corpus shows it matters. (b) Count a never-verifying capture as bytes-only with
  one rescan per revision, never per click. (c) Add the PITFALLS entry's rule to the commit review list.
- **Numbers (dev machine, noisy fast/slow states, an idle rerun is owed):** issue840 page 1 capture 23.7 ms (9.3 limit
  17.6 ms), identity check 3.5 ms; 4,096 states capture about 210 ms (51-53 us per state, inside the 0.08 ms), identity
  check 32 ms, up to 54 ms in the slow state; the 9.2 prototype figure of 6.7 ms was 5 to 8 times low. Rulings: D40.

### 9.7 After the commit 3 review (12-17)

Commit 2 = 371a5642, commit 3 as in D41. The review found no wrong hit, no stale capture reused after a write, no eviction or rescan loop and no thread-safety problem; one must-fix (a plan or commit identity miss refused STALE with no log line) is fixed with a log and a test. Open, owner-gated before the flag (TODOS, D41): the click-latency gate is red by margin on the lane since commit 1; the identity check at 4,096 plain states is 52.6 ms; the D40 (a) premise (capture when the page index is built) does not hold in vector mode; `/LC 1.0` after a MuPDF write is an app-wide serializer bug; R8's offset-0 premise was wrong for `xref_set_key_exact` (measured, test pins it).
Idle-machine numbers (12-17, two runs): issue840 page 1 capture 24.5 / 23.9 ms, identity check 3.6 / 3.5 ms; 4,096 states with object streams capture 221-224 ms (54 us per state), identity check 33 ms; plain objects capture 260-283 ms, identity check 33-34 ms in the first run and 52.6 ms in the implementer's. Unchanged from 9.6: the earlier slow numbers were machine noise.

### 9.8 After the owner rulings (12-17, D42): the gate widened, every page captured at open

- **(a) Gate widened; the stroke probe stays on.** C-8's click-latency gate on before.pdf page 1 (414,510 rows, 95.6 %
  of them probed) is 60 ms at 3 pt and 120 ms at 30 pt instead of 50 / 107. Measured on the final code (three runs of
  the 205-point D12 method, `select` alone and the production pair `vector_index_current` + `select`): 3 pt max
  47.6-55.4 ms, 30 pt max 103.4-107.6 ms, medians 23 and 59 ms; all inside the new numbers (3 pt margin 4.6 ms, 30 pt
  margin 12.4 ms). The worst click is still the one dense cell where 99 rows are probed. No tracked test or script
  pinned 50 / 107 (the gate lived in this file and the scratchpad scripts), so only this file changes.
- **(c) Every page is captured at open.** `PDFModel.open_pdf` calls `_capture_vector_pages_at_open` right after the
  session is registered: one `_vector_capture(page, recapture=False)` per page, before the render worker snapshot, Save,
  print, OCR, a text commit, a delete on another page or a structural undo can serialize the live handle (design 9.6,
  D40 (1)). A failed page is logged at WARNING (`open-time ExtGState capture of page N failed`) and the open and the
  other pages go on. It runs only while `PDF_EDITOR_VECTOR_EDIT` is on, like the early capture it completes (Claude's reversible call; with
  the flag off the open costs one environment read). The
  early capture in `ensure_page_index_built` stays (idempotent per revision). The reopen after Save is not captured
  again: the attestation map (keyed by state name and print digest) already holds the verdicts the open recorded and
  a Save writes the same prints, so a page first captured on the reopened handle reads the file as written.
  `import_session_transfer` (a detached window) is not captured (Claude's reversible call): `capture_session_transfer_bytes` writes
  `garbage=0` without object streams, so the imported pages keep their tables after a serialization anyway (probe in the
  review: with and without an import-time capture the tables survive; raw object-stream bytes would lose them).
- **Whole-document cost (12-17, dev machine, not measured before):** before.pdf 1 page 2 ms; issue840 2 pages 61 ms
  (page 1 31 ms, 408 states); office-report-23p 8 ms; hvac-dwg 50 pages 93 ms; test-large-file 402 pages 245 ms.
  All 1,444 files of `test_files/mozilla-pdf` under 30 MB (3.2 s in all): worst issue20722 222 pages 398 ms, intelisa
  424 pages 273 ms, issue16485 636 pages 114 ms; one page of `Pages-tree-refs.pdf` fails to capture (broken page tree,
  logged, the open succeeds). The attestation map keeps one verdict per (name, print digest), shared across pages: the
  most any file recorded is 408 (issue840) of 8,192, so the cap does not bind on this corpus.
- **Bounds added after the review (12-17).** The first version had no limit: a file whose pages all share one dense
  table (408 indirect states in object streams, synthetic) took 24.6-30.7 ms per page on the GUI thread (50 pages 1.2 s,
  200 pages 6.1 s, about 2 minutes at the 5,000-page limit) and kept about 230 KB of captures per page; and 10,000
  distinct states against the 8,192 map cap filled the map in page order at open, so the pages past the cap went EMPTY
  for the whole session (before (c) only clicked pages used entries). Now `_capture_vector_pages_at_open` stops after
  `_OPEN_CAPTURE_BUDGET_S` = 2 s, and when `len(map) + MAX_STATE_ENTRIES` would pass the map's limit (a full map makes the
  next page EMPTY), each stop logged once at INFO; the pages left are captured on first use as before (and are then
  bytes-only if a serialization came first, the same limit as before (c)). Not built, before the flag (TODOS, with (e)):
  a memo by `/Resources` xref so pages that share a table resolve it once, and the captures' memory outside D26's budget.
- Tests (`test_vector_extgstate_wiring.py`): `test_open_captures_every_page_before_any_serialization_of_the_live_handle`
  (two object-stream pages with their own states; red on the unfixed model: no capture existed at open), the flag-off
  control, the failing-page test, the time budget (`_OPEN_CAPTURE_BUDGET_S`) and the nearly-full-map stop.

### 9.9 Open item (e), built 12-17: pages that share a table resolve it once; the captures count in D26

- **Memo by `/Resources`.** `_Resolver.resolve` keys everything below an INDIRECT `/Resources` (the ExtGState dictionary,
  its states, the object streams lexed) by `(numbers of the references from /Resources to its dictionary, serialized)`.
  The first page that resolves it publishes a `_MemoEntry` (frozen table, digest, the records of what it read, the
  refusal count) to a per-handle `ResourcesMemo`; the next page reuses the same table and record objects, so they are
  shared in memory, and still reads its own page and `/Parent` chain. A hit needs the page's own records of the
  references down to the dictionary to equal the entry's (a `/Resources` redirected to another ExtGState dictionary
  misses) and the attestation map's refusal count to be unchanged. A direct `/Resources` dictionary is never memoized.
  Failures and any entry with an unreadable record are never published.
- **A hit is not trusted by itself.** `_capture_vector_page_on` runs the page's `identity_holds` over all its records
  (one tight print each, about 3.5 ms for 408 states); when a capture that used the memo does not hold (a state edited
  in place after the entry was made), that entry is discarded and the page is resolved again without the memo, so a
  stale entry costs one resolve and never a wrong table. The rebind on a candidate handle never uses the memo. The memo is
  per (handle generation, published revision) and capped at 16 MiB (`ResourcesMemo.MAX_BYTES`; it starts over past it,
  the captures that hold an entry keep it alive).
- **Measured (synthetic, 408 indirect states in object streams, every page shares one `/Resources`):** open of 50 pages
  1.2 s -> 0.20 s, 200 pages 6.1 s -> 0.71 s with all 200 captured (3.5 ms per page); resident about 250 KB per page ->
  about 10-15 KB per page. Real documents are unchanged (the 1,444-file sweep: same 408 maximum attestations, the same one
  broken page tree).
- **D26.** `vector_capture_bytes()` estimates the captures (a shared table and its records counted once) and
  `_trim_vector_cache` adds it to the indexes' bytes. Over the budget it drops captures before any index: the ones of a
  handle that is gone, then pages without an index (other sessions first), a shared table leaving the count when its
  last page goes; if indexes are then evicted, the captures they pinned go too (`_trim_vector_captures`). A dropped
  capture costs a read at first use; **its duplicate-key verdicts stay in the session's attestation map, so a page read
  before any serialization of the live handle is still table-backed after it** (what survives a serialization is the
  map, not the capture; checked by test). Claude's call (reversible): the open does not stop at a byte cap; past 64 MiB
  (`_OPEN_CAPTURE_BYTES`, a quarter of the budget) it still reads every page (within the 2 s budget) and drops the
  capture, so D42 (c)'s purpose holds for every page.
- **Review.** Neon (gemini-4-neon-high, read-only, code inlined) reviewed the plan: five memo-correctness holes (the
  `/Resources` records must be compared on a hit; prefix and suffix records must not share one dict; failures are never
  memoized; the rebind must not use the memo), the double verification, and that a byte cap on the open would cause
  the bytes-only case it was meant to avoid (so the open drops captures instead). It then reviewed the diff: seven
  findings (the memo pinned memory outside every count; an unreadable record could be published; the trim counted only a
  page's own bytes; indexed pages' captures were left behind when their index went; the legacy caches could differ in
  length; the open counted other tabs' captures; a bytes-only capture reported no bytes), all checked and fixed.
- Tests (`test_vector_extgstate_wiring.py`): the pages share one table and one set of records; one resolve for the whole
  document; the bytes of eight pages are less than twice one; a state edited in place and a `/Resources` redirected after
  the first resolve are not served from the memo; over the budget unindexed captures go first and the verdicts stay;
  an indexed page keeps its capture; an evicted index takes its capture; a shared table is counted once; the memo cap;
  the open's byte cap keeps the verdicts. Six of the first eight tests are red on HEAD; the two invalidation tests guard
  the memo.

### 9.10 (f): a holder edited in place (12-17, D42)

`xref_set_key_exact` keeps the holder's xref offset (measured 284 -> 284, no dirty flag), so the file proof lexes the
bytes the file had. The writer API cannot create a repeated key, so those bytes can only over-refuse (a state whose old
bytes repeated a key stays refused after the edit collapsed it); a key added by the edit is not in them, a state the
edit links to is lexed at its own offset, and a new indirect object has no offset and goes to the attestation map.
No producer change: clearing the offset needs a MuPDF internal write, and comparing lexed names with live keys would
make every edited page attestation-only and empty its table. Pinned by `test_f_*` in test_vector_extgstate_capture.py;
Neon (12-17) found no counter-example and asked for the two link/inline tests, which were added.

Final tree (e)+(f), 12-17 night: whole suite 18,582 passed, 0 failed (stamp 3ed025fd1947); click latency on before.pdf p1, two idle runs (impl_d42 click_latency_d42.py): 3 pt max 41-56 ms (gate 60), 30 pt max 104-108 ms (gate 120), no evictions, no unresolved clicks.

### 9.11 Carbon slice review (12-18, D43)

Three defects confirmed and fixed (closed-handle segfault, memo-hit replay over a live record, a gone handle's only
index never trimmed), the rest rejected or left as bytes-only degradations; see D43 for each and the reason.
