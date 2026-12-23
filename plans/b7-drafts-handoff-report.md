# B7 step 7 hand-off report (main session, Claude Opus)

The owner answered OA-20261223-01, -02 and -03 with A on 12-23: the acceptance contract is approved, vector delete is ON by default (`PDF_EDITOR_VECTOR_EDIT=0` turns it off), and the save pause of the 334k file is a known limit with its own TODOS item. Committed to `lane/b7-drafts` only; not pushed, not merged, no pull request.

## Review
- Reviewer: end-of-lane slice review = `plan-code-reviewer` agent, Claude Opus, effort high, read-only. The exact model ID was not printed by the tool. Carbon was not used: the diff is about 190 KB and it cannot read that at once (the owner's sizing rule); no separate owner waiver was asked for.
- Findings: must-fix 0, should-fix 4 (all handled: S1 re-read of the edited page after the last yield, S2 a handler's file error is no longer called a full disk, S3 decision log, S4 re-measured on the final product code), nits 3 (2 fixed, 1 recorded as a limit: the part that cannot yield grows with the page count).
- Verification review: `deep-reasoner` agent, Claude Sonnet, effort high, fresh context, read-only; 8 defects from it and 2 from the main session, injected one at a time in an isolated copy. 8 caught at once, 2 after a test was added, none left. Details and the evidence for each contract row: `plans/vector-delete-ui-verification-r2.md`.

## Suite on the FINAL tree
- A report cannot name the stamp of the commit it is part of. The final commit, `git rev-parse HEAD^{tree}`, the suite result and the output of `scripts/suite_stamp.py check HEAD` are in `tmp/b7-opus-progress.md` (not tracked); `scripts/suite_stamp.py check HEAD` in this checkout repeats the answer.
- Before the default changed, on the uncommitted tree: Windows, `scripts/run_suite.py --full`, 12-23: 19,117 passed, 0 failed, 19 skipped, 0 hung. That run gave no stamp and does not count as the final one.
- First full run on the clean default-on commit 1d6772e9: 19,126 passed, 3 failed, 19 skipped, stamp FAILED. The three tests pinned "each object read once at open"; with vector editing on, the open reads each page object once more by design (D66). They now pin the exact reads with the flag on and off; no product code changed.
- `test_vector_refusal_controller.py` (object-stream cells in process render mode) passed in both earlier full runs with 2 Qt workers, 14.8 s and 15.0 s.
- `ruff check .` clean; `mypy model/ utils/` clean, 108 files.

## What was done
| Dispatch item | State | Where |
|---|---|---|
| 1. No freeze over 1 s on Delete | done | D62; Delete key to finished page: hvac-dwg 0.173 s, 334k-xref 0.628 s; memory and file, first and later deletes at most 0.672 s, with spilled history 0.775 s (first delete before: 2.6 s and 52.2 s). The total time did not shrink: about 44 s on the 334k file |
| 1. D57, no unguarded write from a handler at any yield | done, one residual | every entry point × every yield stage, index and render batches included (`test_vector_reentrancy_*.py`); the outcome check re-reads pages and the edited page after the last yield; residual in D62 |
| 2. Guard F3, F4, F5 and the record-mode triage | done | D63: 512 findings = 42 (site, entry) pairs at 20 sites, each with a reason, none inside a vector transaction |
| 3. D61 and the 6b leftovers | done or deferred with a reason | D64; deferred: xref growth and custom trailer keys on full save |
| 4. Contract evidence, reviews, injected defects | done, every row passes | `plans/vector-delete-ui-verification-r2.md`, D65 |
| 4. Default on | done, red first | D66; real window with the variable unset and set to 0 |

`content_textpage` still marks a rotated page dirty (text fidelity, not changed). It does not block the flag: index builds of rotated pages wait while a vector transaction is open.

## Older items that were due before the flag
Checked one by one on 12-23; the code comments that still called them open were corrected with the default change.

| Item (plans/b7-review-r5.md, vector-delete-ui-verification-r1.md) | State | Closed by |
|---|---|---|
| r5-1, r5-2 publication, recovery, rollback identity | closed by design | private draft and one swap, nothing published before it: test_vector_owner_draft.py, test_vector_commit_fault_matrix.py |
| r5-3 OCR proof ignores an image's /Decode | closed | test_ocr_proof_and_fifo.py (decode-only edit rejected) |
| r5-4 mask changed in a callback | closed | test_vector_selection_model_owned.py (mask frozen before the first callback) |
| r5-5 live readers, window lifecycle, thumbnail snapshots | closed | test_published_reads.py, test_window_registry_drafts.py, test_vector_reentrancy_*.py |
| r5-6 low-level commit without a lease | closed for the controller | test_vector_delete_wiring.py (never commits without a lease) |
| r5 invisible selection, Clear then Shift-click, old menu; r1 S1, S4 | closed | test_vector_selection_model_owned.py |
| r5 older scan replaces a newer click; r1 S6 (b) | closed | the same file (slow scan of page A, edit during the scan) |
| r5 drain exception loses queued OCR | closed | test_ocr_proof_and_fifo.py (fault keeps the queue) |
| r5 undo/redo never verify digests | closed | test_vector_history_candidate.py |
| watermark open hook and object free functions take no lease | closed | `model/write_gate.py` GATED_FREE_FUNCTIONS and the WatermarkTool list; test_vector_write_gate.py |
| r1 S2, S5 (a) graphics-state pens and alpha | closed, except masks and blend modes (accepted, OA-20261220-02 = A) | test_vector_extgstate_wiring.py |
| r1 S5 (b) zero-length and clipped lines | closed | probe of 12-23: not picked |
| r1 S3 very zoomed-out clicks use coarse pixels; r1 S6 (a) one very heavy row can overrun 0.2 s | **open, minor** | TODOS SF3; not seen on real files (densest cell 0.037 s) |

## Content dropped in a merge or rewrite
| Dropped (file, section) | Where it lives now (file:section, or "discarded: <why>") |
|---|---|
| plans/vector-delete-ui-acceptance.md, three separate click rows | the same file, row 點選 |
| the same file, five conditions the first rewrite lost (ordinary history repeats while held; delete/undo/redo with a selection on another page; the out-of-memory undo sentence; peak memory against HEAD's undo; held Ctrl+Z on a real machine with the 334k sample) | restored in the same file, rows 復原／重做 and 復原／重做的拒絕訊息, each with evidence in vector-delete-ui-verification-r2.md |
| scripts/pytest_write_guard.py, 18 site-only entries | the same file, 42 (site, entry) entries |

## Checks not run
| Check | Why not | Blocks merge? (yes / no, with reason) |
|---|---|---|
| GitHub CI | needs a push | yes, as for every branch |
| A really full disk on Windows | needs a separate volume (administrator); measured on Linux only | no: the refusal path is fault-injected on Windows, the contract row allows listing it |
| A temp file locked by antivirus | not reproduced | no: an accepted limit in the contract |
| 1 s at 22,000 pages and more | extrapolated from 6,000 blank pages (0.265 s) | no: beyond the contract's files |
| Object-by-object comparison of 133 render-snapshot files | the comparison covered 1,116 of the files whose bytes differ, all equal | no: sampled evidence, plus tests |
| Save under 1 s on the 334k file | not met (1.4 to 2.1 s), existing save flow | no: known limit, separate TODOS item, OA-20261223-03 = A |
| A person's hand on the keyboard | keys were posted by script to the real window as Windows messages | no; worth a short try |
