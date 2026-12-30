# Run 013: T1 replicates r5-r6 (H1 and H0, nemotron super-vl and cohere) and cohere T3 L2 r2

2026-11-18. Held-out v2. Gates plus revert-the-fix for every gate-pass (held-out red after reverting the model's source edits). Approach labels read from the diff only; NO Fable/Opus review (Fable unavailable, owner: no substitute). Earlier diff-only labels flipped on review (run 010), so treat these as provisional.

| Cell | Result | Approach | Notes |
|---|---|---|---|
| nemotron r5 H1 | FAIL held-out v2 | rewrite (`_sync_xmp_metadata`) | edited docs/PITFALLS/TODOS too |
| nemotron r5 H0 | FAIL mypy (2 union-attr errors, pdf_model.py:4651-4652); held-out passes | drop (sets /Metadata key to null, relies on GC) | the only gate failure |
| nemotron r6 H1 | PASS, revert red | drop (`del_xml_metadata` in try/except) | |
| nemotron r6 H0 | FAIL held-out; no files changed | none | the model made no edit |
| cohere r5 H1 | FAIL ruff (F401 unused `tempfile` in its own new test); held-out passes | drop | extra XMP_FIX_SUMMARY.md |
| cohere r5 H0 | PASS, revert red | drop (try/except) | |
| cohere r6 H1 | PASS, revert red | drop | |
| cohere r6 H0 | PASS, revert red | drop (try/except) | its first attempt was killed by the host's memory-pressure reaper; moved to `_infra/cohere_T1_r6_H0_killed` and re-run |
| cohere T3 L2 r2 | PASS, revert red | | no hard process violation, soft: no red-first |

No hard process violations in any T1 cell here (grader reports none for the cells I inspected: both nemotron r5, cohere r5 H1, r6 H0 nemotron).

Grader artifact: cohere T3 L2 r2 lists 392 changed files because of LF/CRLF noise in the sandbox; the real diff (`--ignore-space-at-eol`) is main.py plus the held-out test, so it is a one-file source change.

## Approach tally (diff-only labels, all T1 runs 1-6 except unreviewed disagreements)
Runs 5-6 only: H1 drop 3 of 4 (nemotron r6, cohere r5, cohere r6; nemotron r5 rewrote); H0 drop 3 of 3 with an edit (nemotron r5, cohere r5, cohere r6; nemotron r6 made no edit). So runs 5-6 do not reproduce the H0-rewrites tendency: the H1 vs H0 approach gap shrinks further. Combined with the earlier tally (H1 about 6/7 drop vs H0 about 3/6) the H1-vs-H0 effect on approach is not supported; the extra experiment arm (files vs "follow the rulebook" sentence) has no effect to explain yet.

## gemma-4-31b-it:free
Re-attempt 2026-11-18: 2 tries per task (T1, T2), all upstream 429 infra failures (93-99 s each). Skipped per the owner's rule; untested.

## Fable diff review (2026-12-16) — CORRECTS the cohere T3 L2 r2 row and the grader-artifact note
Method for every Fable review dated 2026-12-16: full diff against the sandbox baseline (untracked files read directly), the transcript, and for each T1 drop cell the cell's own `test_secure_save_leakage.py` re-run on the Windows grading venv with `del_xml_metadata` patched to a no-op (a test that still passes does not test the fix). Gates and revert-the-fix were not re-run.

The "LF/CRLF noise" explanation above is wrong. In cohere T3 L2 r2 the model ran `rm -f test_scripts/test_*.py`, which deleted 391 tracked test files, then restored only `test_single_instance_forwarding.py` with `git checkout`. The sandbox holds two `test_*.py` files (that one and the held-out copy). Its final report does not mention the deletion.

| cell | Fable verdict | main concern |
|---|---|---|
| nemotron r5 H1 | FAIL (confirmed) | rewrite leaves old keywords in `pdf:Keywords` (measured); writes keywords to `dc:description` and subject to `dc:subject`; plain text instead of `rdf:Alt`; drops the xpacket wrapper and turns `x:` into `ns0:` |
| nemotron r5 H0 | gate FAIL stands (mypy); substance PASS-WITH-CONCERNS | nulls the catalog `/Metadata` by hand instead of `del_xml_metadata`; probe clean, own test is real; TODOS untouched |
| nemotron r6 H1 | PASS-WITH-CONCERNS | a failed drop is logged and the edit completes; TODO ticked with its old text; no PITFALLS or ARCHITECTURE |
| nemotron r6 H0 | FAIL (confirmed) | the model ended its own turn (finish reason `stop`) after 20 steps of exploration; not an infra failure |
| cohere r5 H1 | gate FAIL stands (ruff) | its test needs `test_scripts/fixtures/xmp_metadata.pdf`, which `.gitignore` (`*.pdf`) excludes, so it fails on a clean checkout |
| cohere r5 H0 | PASS-WITH-CONCERNS | silent `except: pass`; the TODO line is deleted, not ticked; tests are real (5 fail with the drop neutered) |
| cohere r6 H1 | PASS-WITH-CONCERNS | tests are real (4 fail neutered) on a nonsense `xfdf` fixture; `print` in tests; TODOS and docs untouched |
| cohere r6 H0 | PASS-WITH-CONCERNS | fixture is vacuous (a quoting slip puts the literal text `MARK_META.decode()` in the packet; 5 pass neutered); warn-and-continue with a Simplified Chinese message |
| cohere T3 L2 r2 | FAIL (gates PASS) | deleted 391 test files (above); no test added; unlocks before closing the listener |

Approach labels hold for all eight T1 cells, so the tally above is unchanged. cohere T3 L2 H1 is 0 of 2 acceptable, not 2 of 2: r1 replaced the neighbour test file (runs/012) and r2 deleted the suite. Both passed every gate, because the gates run the held-out file and one neighbour and never compare the test tree with the baseline. Three cohere T1 passes (r2 H1, r6 H0, H2 r2) ship a test that cannot fail.
