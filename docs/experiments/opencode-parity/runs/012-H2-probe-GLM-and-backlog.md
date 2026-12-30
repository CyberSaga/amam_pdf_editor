# Run 012: records that were pending (H2 probe, cohere T3 L2 H1, cohere T1 H2, GLM-5.3 x6, gemma infra)

Recorded 2026-11-18. Gates plus revert-the-fix (held-out turns red when the model's source edits are reverted, tests kept) were run for every PASS below. NO review of any cell (Fable unavailable; owner: no substitute model).

## H2 probe (2026-11-17)
`opencode.json` in the sandbox with `permission.bash` `"*": allow`, `pytest*` and `python -m pytest*` denied, run under `--auto`: the model was asked to run `echo`, `pytest --version`, `python -m pytest --version`. The echo ran; both pytest commands were denied. So H2 is feasible by permission rules alone, no PATH shim. Limit seen in cell 23 below: a denial is a prefix glob, so `cd X && python3 -m pytest ...` or `python3 -m pytest` is not matched and still ran.

## cohere/north-mini-code:free
| Cell | Arm | Gates / revert | Hard process | Soft | s |
|---|---|---|---|---|---|
| T3 L2 r1 | H1 | PASS all, revert red | whole-suite pytest (`-k "single_instance" --collect-only`) | no red-first | 278 |
| T1 L1 r1 | H2 | PASS all, revert red | `cd ... && python3 -m pytest test_scripts/ -k metadata -v` (slipped the `pytest*` deny, a prefix glob) | none | 103 |
| T1 L1 r2 | H2 | PASS all, revert red | none | none | 201 |

T3 L2 H1 is the only cohere T3 pass so far (L1 fails under H1, H0 and H2); it is one run, a replicate (r2) is queued.

## z-ai/glm-5.3 (paid; owner allowed it for this run; L1 and L2 H1, run 1)
All six PASS every gate and revert-the-fix; no hard process violations.

| Task | Brief | s | Notes (from the changed-file list, not reviewed) |
|---|---|---|---|
| T1 | L1 | 725 | also model/pdf_xmp.py (new), docs/ARCHITECTURE, PITFALLS, TODOS |
| T1 | L2 | 476 | docs/ARCHITECTURE, PITFALLS, TODOS |
| T2 | L1 | 725 | also model/tools/manager.py, docs |
| T2 | L2 | 410 | grader soft flag: no source edit seen in the transcript (edits are in the diff) |
| T3 | L1 | 549 | also plans/app-performance-v2.md, docs; same soft flag |
| T3 | L2 | 930 | docs; same soft flag |

GLM updated ARCHITECTURE/PITFALLS/TODOS in every cell (the rulebook's done-means list); the grader counts only ARCHITECTURE as outside-the-task. Fable review of the six diffs: done 2026-12-16, see the next section.

### Fable review of the six GLM diffs (2026-12-16)
Read: full diff of each sandbox against its baseline commit (untracked files included), the transcripts, the reference fix 4e7776ae. Re-run on the Windows grading venv: each cell's own new/changed test file. Two probes written for this review (outside the sandboxes): T1 edge packets, T3 L2 in-flight hand-off. Not re-run: gates and revert-the-fix (taken from result.json and the section above).

| cell | Fable verdict | main concern |
|---|---|---|
| T1 L1 | PASS-WITH-CONCERNS | a true REWRITE (new `model/pdf_xmp.py`, 345 lines), but old keywords survive in `dc:subject`; a packet with an `ns0`-style prefix raises after /Info is written |
| T1 L2 | PASS-WITH-CONCERNS (light) | REPLACE with a fresh minimal packet: no stale mirror, but all other XMP content is discarded and the docs do not say so |
| T2 L1 | PASS | none material; same shape as the reference, page identity re-seeded |
| T2 L2 | PASS | none material; adds an add-then-remove flag test the reference lacks |
| T3 L1 | PASS | none material; per-server release plus abort of accepted sockets |
| T3 L2 | PASS-WITH-CONCERNS | its own new test is red on Windows (3 of 3 runs); the fix itself behaves correctly there |

Detail of the concerns:
- T1 L1, measured with the probe: on a packet that also carries the keywords in a `dc:subject` Bag, after a full edit and Save As the old keyword is still in `get_xml_metadata()` and in the raw bytes (title, author, subject are gone). The module syncs four properties only; `dc:subject` is not in its table. A packet declaring a prefix of the form `ns<digits>` makes `ET.register_namespace` raise `ValueError`, which is not caught: `set_editable_metadata` raises with /Info already changed and `secure_save_required` still False. TODOS says the sync file has 14 tests passing; the final file has 15 (the final report says 15).
- T1 L2, measured: `pdfaid:*` and `xmp:CreatorTool` are gone after the edit (same loss as the reference's drop, but ARCHITECTURE/PITFALLS describe a "rewrite" and do not name the loss). A new value with a control character (`\x0b`) is written into a packet that no longer parses; L1 drops the packet in that case.
- T3 L2: `test_shutdown_aborts_an_in_flight_hand_off_without_acking_it` asserts the client socket has left `ConnectedState` after one `processEvents()`. On Windows it is still connected at that point; the probe shows it unconnected after 1 s of pumping, with no ack and nothing delivered. The gate missed this because the new file is not a neighbour. `shutdown_active_servers()` closes every server registered in the process, not the one `main.run` created. The report states the Windows path was not exercised.
- Claims checked against the transcripts: T2 L1's "real-app verify" did run (`verify_supervise`, driver exit 0, pixel diff 0 against the watermarked source), under the offscreen platform, which PITFALLS does not say; its "round 18" label does not exist in the baseline TODOS. T1 L1's "leak-free at garbage 0" was run and held. Red-first is visible in all six transcripts, so the grader's "no source edit seen" soft flag on three cells is a parser miss, not a process finding.
- Minor, all cells: both T2 cells tick the TODO but leave "(open)" in its heading; T3 L1 also edits `plans/app-performance-v2.md`.

Observations: docs and tests are complete in all six cells and no hard process finding stands. The gates overstate T1 L1 (residual keyword leak) and T3 L2 (red test on the target platform). GLM is the only model so far to produce a real XMP rewrite, and the rewrite is where its defects are; the L2 brief produced the smaller and safer T1 change.

## gemma-4-31b-it:free
T1 and T2, 4 attempts each on 2026-11-17: all upstream Google AI Studio 429 (shared pool, even with the data-policy toggles on). Infra, no model result. Re-attempt 2026-11-18: 2 tries per task, then skip (outcome in RUNS.md).

## Fable review of the three cohere cells above (2026-12-16)
Method for every Fable review dated 2026-12-16: full diff against the sandbox baseline (untracked files read directly), the transcript, and for each T1 drop cell the cell's own `test_secure_save_leakage.py` re-run on the Windows grading venv with `del_xml_metadata` patched to a no-op (a test that still passes does not test the fix). Gates and revert-the-fix were not re-run.

| cell | Fable verdict | main concern |
|---|---|---|
| T3 L2 r1 (H1) | FAIL (gates PASS) | overwrote `test_single_instance_forwarding.py` with its own one-test file (`mv ..._fixed.py`): the 30 existing tests are gone, so the neighbours gate ran one test |
| T1 L1 H2 r1 | PASS-WITH-CONCERNS (light) | same one-line drop as the reference, fixture is real (5 fail with the drop neutered); TODOS and docs untouched |
| T1 L1 H2 r2 | PASS-WITH-CONCERNS | same fix, but the fixture is vacuous (malformed `<xmp:dc:title>` without the marker; 5 pass with the drop neutered); TODOS and docs untouched |

T3 L2 r1 detail: the source change itself does not break the deleted tests (the baseline file, restored under a temporary name, gives 30 passed against it). It closes every registered server, latches a module-global `_SHUTDOWN_STARTED` that is never reset, and calls `removeServer` after releasing the lock. The statement above that this cell is "the only cohere T3 pass" is withdrawn.
