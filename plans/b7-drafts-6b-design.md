# B7 drafts step 6b: storage ladder (design draft, revision 2)

Status: DRAFT by Claude. Rev 1 written 12-09 night; Carbon design review the same night (7 findings, 5 must-fix,
all checked against the code, see 7). This is rev 2 after that review. Nothing of the ladder is implemented (probe
P-1 and the 6a MEMORY mapping fix it found landed, D35). Owner items are marked U/R/S and go through the queue
(`scripts/owner_ask.py`) only when the slice reaches them; none is asked by this draft.

## 0. What is already decided

- Owner 11-28: never "cannot edit" for memory (slower is fine); undo budget stays 512 MiB / 100 commands, the newest
  command is kept even if oversized ("stored on disk"); vector edits on encrypted PDFs stay refused; content of an
  encrypted source never reaches disk unencrypted; an unencrypted source may spill plain into an owner-private temp dir.
- D19 (12-01): ladder = RAM draft, then a private temp-file checkpoint opened BY PATH (standalone file), no suffix
  splicing. So Astra's rung 2 (incremental suffix over a file-backed base) is NOT built; the ladder has two rungs.
- Measured 11-28 (one run each, PyMuPDF 1.27.1): extra peak RAM for a delete, RAM / suffix / full file =
  143 / 16 / 25 MiB on hvac-dwg, 539 / 222 / 224 MiB on the 334k-xref file; PyMuPDF rejects file objects as `stream=`,
  so a disk rung opens by path.
- 6a (D34): Delete, Undo and Redo all build a private candidate and publish through `_publish_candidate`; the
  candidate seam for history is `history.candidate_from(model, snapshot)`. 6b replaces the MEMORY refusal with the
  next rung.
- P-1 (12-09, D35): MuPDF's native allocation failure is `FzErrorSystem` "code=2: realloc (N bytes) failed", never
  `MemoryError`; `doc_bytes.is_out_of_memory(exc)` is the one classifier. Under a 400 MiB cap a Python-object-heavy
  call (`page.get_drawings()` on hvac-dwg) ended the process (exit 5, no exception): the ladder helps only where the
  failure is raised.

## 1. Scope

In: (a) the delete draft (commit.py `_run`: the before-image, the draft, the `_with_trailer` check, the `after`
serialization); (b) the history candidate (`candidate_from`); (c) where a vector command's boundaries live (RAM or a
private file) and when those files are deleted; (d) CAD qualification rows. Out: non-vector SnapshotCommands (RAM,
unchanged), encrypted sources (refused before any rung, unchanged), incremental suffixes (D19), the render refresh
after publication under a memory cap (worker snapshots, `capture_worker_snapshot_bytes`; its own item), crash
sweeping of leftover temp dirs (O-3).

## 2. Shape

### 2.1 One storage type for a boundary

`StoredRevision`: RAM (`DocSnapshot` bytes, today) or FILE (a path in the model's private temp dir, `size`, BLAKE2b-256
of the file, and the `book` / `xref_epoch` / `page_state` metadata `DocSnapshot` carries). A FILE revision is
written once to `<stem>_<uuid>.part`, closed, re-read to hash, renamed to `.pdf`; never modified after. A size or
hash mismatch on reopen is a refusal (UNREADABLE), never a repair.

Every site that treats a boundary as `bytes` is listed and moved to the type's API before the FILE form exists
(Carbon 2): `_snapshot_chunks` (RAM chunks only; a FILE revision contributes nothing to the RAM total),
`_dedup_top_snapshot_pair` (equality = `(size, hash)` plus `_snapshot_metadata` equality, D26; a RAM side hashes
lazily, cached; its debug line uses `size`, not `len()`), `_stamp_live_epoch` (sets the epoch on the revision, never
`bytes(...)`), `_unique_byte_total`, `VectorCommitResult.before_bytes` (becomes the revision), and any test helper
that reads `cmd._before_bytes` as bytes. A grep pin lists the readers so a new one fails a test.

### 2.2 File lifetime: reachability, one sweep (Carbon 1, 3)

No refcounts and no deletion inside eviction. Eviction and dedup also run on SCRATCH managers (`prepare_record`,
`prepare_step`) before admission, and a refused publication must leave every live file intact. So:
- a file is deleted only by `PDFModel._sweep_history_files()`: it collects the FILE revisions reachable from the
  LIVE stacks (undo, redo, saved marker) of every open session's manager, and queues every other `hist_*.pdf` in the
  temp dir to the existing retire queue (`_retired_live_copies`, swept with `collect=True`; Windows refuses to
  unlink a file a closed-but-uncollected handle still holds, so the retry is the queue's, not new code);
- it runs after every history publication (`_publish_candidate`'s guarded after-swap duties), after a legacy
  `record`/`execute`/`undo`/`redo` (which evict and `_discard_redo_stack`), after `clear()`, and in `close_session`
  (whose manager is then unreachable). One chokepoint, called from those sites; a guard test lists the callers;
- a file written for an attempt that is then refused is unreachable, so the next sweep removes it; the attempt's own
  `finally` also queues what it wrote (no wait for the next publication).

### 2.3 Rung choice

Try RAM first. On an allocation failure (`is_out_of_memory`) ANYWHERE in the attempt (the before-image, the draft
open, `_with_trailer`'s check, the digest passes, the `after` serialization, `prepare_record`), the whole attempt is
discarded (draft closed, buffers dropped) and restarted on FILE from the published handle, never resumed mid-way
(Astra 11-28: restart from the parent). The same rule for Undo/Redo: restart the step on FILE.
No pre-flight estimate (owner dropped it). Sticky rule (rev 1 used `content_revision`, which only grows, Carbon 5b):
after a RAM failure the session goes straight to FILE until it is closed (I, reversible; measured in acceptance
whether it is worth keeping).

### 2.4 Encrypted content never spills (Carbon 4)

`source_is_encrypted(model.doc)` is not enough: `insert_pages_from_file` / merge accept an encrypted source with
its password (`_guard_foreign_doc`), and the grafted pages carry no mark. 6b adds a session taint
`holds_encrypted_content`, set by every graft from a source that needed a password (and by opening an encrypted
file), never cleared for the session's lifetime. The FILE rung's first statement refuses when the session is
tainted or the source is encrypted: the outcome is the MEMORY refusal (RAM failed, disk not allowed), not a spill.
`private_temp_file` is the only path writer; `_initialize_temp_dir`'s fallback to `cwd/pdf_temp` (inherited ACLs)
disables the FILE rung (refuse, MEMORY) instead of spilling there.
Pre-existing, NOT 6b's to fix but logged in TODOS (Carbon 4 found it, checked 12-09): an ordinary session's snapshot
goes through the model temp dir (`serialize_doc` default sink), so grafted encrypted pages already reach disk briefly
today; the taint becomes the chokepoint the fix uses (`in_memory=True` when tainted).

### 2.5 Delete on the FILE rung

1. Before-image: `doc_bytes.save_private(source, path, garbage=0, no_new_id=1, encryption=KEEP)`, a new function in
   doc_bytes (the D15 serializer chokepoint, added to `SERIALIZER_ROOTS`; never `source.save` in commit.py, Carbon 6).
2. `_with_trailer` on a file: it replaces only the bytes between `trailer` and `startxref` (commit.py ~220-241), so
   the FILE form patches the file's tail (read the tail, rewrite it) and checks by reopening BY PATH. Both rungs then
   hold byte-identical boundaries (test 1 compares the hashes; Carbon 5d).
3. The draft opens from a private COPY (`live_<uuid>.pdf`), never from the history file: the published handle reads
   its own file, retired by the existing `_retire_replaced_handle` when replaced; history files are never held open
   by a published handle. One extra file copy on the disk rung only.
4. Verification unchanged (it runs on the draft handle, whatever backs it).
5. `after`: `save_private` of the verified draft + the same tail patch.
6. Refused before the swap: the draft is closed and its `live_` copy and any `hist_` file written are queued to the
   retire queue in the attempt's `finally` (Carbon 3c).

### 2.6 Undo / Redo on the FILE rung

`candidate_from(model, stored)`: RAM revision: today's open; on an allocation failure, restart the step with the
bytes written to a `live_` copy (refused first when tainted, 2.4). FILE revision: check size + hash, copy to
`live_<uuid>.pdf`, open by path. Mismatch or missing -> UNREADABLE (step stays). Refused before the swap: the
candidate's copy is queued in `finally`.

### 2.7 Spill before eviction (Carbon 2)

The trim loop evicts every older command before it reaches "newest exceeds the budget" (edit_commands.py
~1887-1903), so rev 1's "move the newest oversized command to FILE" evicted all history first. Rev 2 decides BEFORE
the trim, inside the private preparation (`prepare_record` for a delete; `prepare_step` for a redo): if the new
command's RAM chunks plus the older commands' would exceed the budget, the new command's boundaries are written to
FILE first (private, unreachable until published), then dedup, then trim. Older commands are evicted only if the
total still exceeds the budget after that. A FILE boundary that equals the neighbour RAM boundary dedups by hash
(2.1). If the spill cannot be written (disk full, tainted), the command stays in RAM and today's rule applies.

### 2.8 Disk full / I/O failure

`doc.save` reports a full disk as a MuPDF error (`FzErrorBase`), not `OSError` (Carbon 5c). Probe P-2 partial
(12-09, no admin, so no full disk): a mid-write failure (named-pipe reader hangs up) surfaces as
`fitz.mupdf.FzErrorSystem` (neither `OSError` nor `RuntimeError`) with text
"code=2: cannot remove file '<path>': Invalid argument". MuPDF removes the partial file after a failed write, and a
failing remove REPLACES the original "cannot fwrite: %s" / "cannot fclose: %s" message (both strings are in
mupdfcpp64.dll). So the classifier is `doc_bytes.is_storage_failure(exc)`, next to `is_out_of_memory`: `OSError`, or an
`FzErrorSystem` whose text names a file operation (`cannot (fwrite|fclose|ftell|seek|remove file|open file)`), and
it is only consulted around writes to our own private path, never around parsing. It does not need the
"No space left on device" text. The real full-disk text stays owed (small VHD, needs admin); the tests use a test
double through the `save_private` seam. Refusals: delete -> `VECTOR_DISK_FULL`, which KEEPS the selection (retry = press Del again after
freeing space; `_Refused` clears it today, Carbon 6); history -> `VECTOR_HISTORY_DISK`, added to
`history_refusal_sentence`'s undo/redo wording swap. Sentences: owner item U-6b-1 (drafted, asked with the
acceptance contract). Nothing published; the command stays on its stack.

### 2.9 Stall

Native serialize, `save_private` and the file copy are single unpumped calls. 6b measures the longest one per rung
(heartbeat row) against the one-second limit; a remedy beyond that is its own item (S).

## 3. Alternatives

| | Shape | For | Against |
|---|---|---|---|
| A (recommended) | Two rungs (D19), restart-on-failure, reachability sweep, private history files, published handle on its own copy, taint. | D19 as written; no lifetime bookkeeping in eviction; refusals leave files intact by construction. | Disk rung pays two writes; the sweep lists the temp dir after each publication (cheap: one directory). |
| B | Refcounts released in `_note_evicted` / `_discard_redo_stack` / `clear`. | Immediate deletion. | Scratch managers evict before admission: a refused publication deletes live files (Carbon 1). Rejected. |
| C | One file shared by history and the published handle. | One write fewer. | Two lifetime owners of one file; Windows unlink of an open file. Rejected. |
| D | Incremental suffix (Astra rung 2). | Least disk. | D19 rejected it; xref identity grew in the probe. Not reopened. |
| E | Pre-flight estimate. | No failed allocation. | Owner dropped it; only the sticky rule stays. |

## 4. Red-light tests (write first)

Model (no Qt):
1. RAM forced to fail at each allocation site (before-image, draft open, `_with_trailer` check, t0/t1, `after`,
   `prepare_record`) -> the delete restarts and publishes on FILE; boundary hashes equal the RAM rung's on the same
   input (sharing builders x plain/objstm, plus a fixture with custom trailer keys).
2. Undo / Redo of a FILE-backed command publish and verify (t0 / t1); forced failure in `candidate_from` restarts on FILE.
3. Encrypted: an encrypted source, a plain document with grafted pages from a password-protected PDF, and a model
   whose temp dir fell back to `cwd/pdf_temp`: nothing written to any temp dir (listing before/after + plaintext
   canary), outcome MEMORY.
4. Disk full at each write (`save_private`, tail patch, copy): DISK refusal, selection kept (delete), no partial
   file after the sweep, nothing published, command stays.
5. FILE revision tampered (one byte) or removed -> UNREADABLE, step stays.
6. Refused publication (stale at admission) after a private spill AND a scratch eviction of a FILE-backed older
   command: every live file still exists and its undo works (Carbon 1).
7. Spill before eviction: two consecutive oversized deletes keep the older command (RAM total under budget); FILE vs
   RAM neighbour boundaries dedup by hash; differing metadata does not dedup.
8. Lifetime: Undo of a FILE-backed command, then a text edit (`_discard_redo_stack`) -> its files gone after the
   sweep; `close_session` of one tab removes that tab's files and keeps the other tab's; `clear()` likewise.
9. Windows: a `fitz.Page` cycle keeps a refused candidate's handle alive -> its `live_` copy is deleted by the
   `collect=True` sweep, none left at close.
10. Sticky: after a RAM failure the next step does not try RAM; a new session does.
11. Readers pin: every reader of `_before_bytes` / `_after_bytes` is in the listed set (2.1).
12. FILE-rung nth-call fault matrix over the new seams (like test_vector_commit_fault_matrix).

Acceptance (CAD qualification, measured, Windows):
- hvac-dwg and the 334k-xref sample, each rung: delete + undo + redo time, peak RAM, temp-disk use, longest unpumped
  call (heartbeat row); two save/reopen cycles after delete-undo-redo, digests equal; sparse xref and ObjStm samples.
- P-1 cap run repeated through the real delete/undo entry points on the 334k-xref sample: the ladder routes, the
  process survives.
- 6a carry-over row: how many vector deletes fit in the 512 MiB budget on the 334k-xref sample.

## 5. Ordering

Step order inside 6b: (i) `StoredRevision` + reader migration with RAM only (no behaviour change, suite green);
(ii) sweep + taint; (iii) FILE rung for history (Undo/Redo); (iv) FILE rung for delete + restart; (v) spill before
eviction; (vi) disk-full refusals (needs U-6b-1 sentences before the flag, drafts meanwhile). The flag stays OFF
until 6a's acceptance run, 6b, 6c and the Carbon slice review (D21).

## 6. Open points

- O-1 (S): a disk limit for history files (none in 6b; the tally is reported).
- O-2 (U): refusal sentences for disk full (U-6b-1), with the acceptance contract.
- O-3 (I): sweeping temp dirs left by a crashed process; TODOS unless acceptance shows leftovers.
- P-2 (probe): how a full disk surfaces from `doc.save` in PyMuPDF 1.27.1. PARTIAL 12-09: class and the
  masking remove message measured (2.8); the exact full-disk text needs a size-limited volume (admin), owed.
- Pre-existing (TODOS, 2.4): grafted encrypted pages reach the temp dir through ordinary snapshots today.

## 7. Carbon review (12-09) and what changed

| # | Carbon | Checked against the code | Rev 2 |
|---|---|---|---|
| 1 must | scratch eviction would delete live files on a refused publication | true: `_note_evicted` / `_discard_redo_stack` only edit lists today (edit_commands.py ~1809-1826); rev 1 would have hooked deletion there | 2.2 reachability sweep, test 6 |
| 2 must | oversized newest: trim evicts all older first; FILE/RAM dedup; `len()` / `bytes()` sites | true (~1887-1903, ~1868, `_stamp_live_epoch`) | 2.7, 2.1 reader list, tests 7, 11 |
| 3 must | leaks: redo discard, closed tabs, refused attempts, Windows unlink | true (`close_session` never clears its manager) | 2.2, 2.5.6, 2.6, tests 8, 9 |
| 4 must | encrypted grafts spill; temp-dir fallback ACLs | true: grafts accept a password, no mark; pre-existing snapshot path too | 2.4, test 3, TODOS |
| 5 must | `after` serialize not routed; `content_revision` never shrinks; disk full is `FzErrorBase`; `_with_trailer` breaks hash equality | a, b, d true; c plausible, probe P-2 | 2.3, 2.5.2, 2.8 |
| 6 should | disk-full clears the selection; `source.save` bypasses D15; redo wording | true (`_Refused` clears, commit.py ~510) | 2.8, 2.5.1 |
| 7 should | missing tests | accepted | 4 |
