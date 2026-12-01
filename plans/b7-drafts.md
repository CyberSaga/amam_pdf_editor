# B7 drafts: steps 3-6 before vector delete goes on (OA-20261130-03 = A)

<!-- Paths are repo-relative on purpose (device-guard). -->

## Current state / next step (at most 40 lines)
- Owner 12-01: A (B7 class-design steps 3-6 before the flag, no rush). Design by Carbon (agy, gemini-4-carbon-high; Astra unavailable), critique and landing by Claude. Lane `lane/b7-drafts` from 843fab33 (vector-delete-ui + guard-fp). Flag PDF_EDITOR_VECTOR_EDIT stays OFF until the last commit.
- Source design: plans/b7-class-design-xhigh.md sections 2-5 (owner, private drafts, published reads, model selection, verified history). Halted predecessor: lane/b7-step3 (bcd0a91f, 4c390da7), halted 11-29 by the recurrence rule.
- Decisions: plans/b7-drafts-decisions.md (D15-D21).
- Done: commit 1a (graft chokepoint + guard), 12-01. D15 NOT closed: 1b owed before commit 2 = run the purity matrix over every reader in write_gate.NOT_A_WRITE_ENTRY + capture_* readers; review r1 found 4 that still rewrite the live trailer /ID (merge "current" via _capture_doc_snapshot, build_pdf_audit_report, capture_optimize_source, save_optimized_copy on AES).
- Open for the owner from 1a: (U) grafted copies (export, overlay print) carry widgets without /P (TODOS); (U) a watermarked page now pays a full-document in-memory serialization per overlay render and per thumbnail (review r1: 0.8 -> 43.6 ms/page on 36 MB/300 pages; ~90 ms on the 46 MB fixture), fix = cache the copy per published revision (step 3) or accept.

## Order (one implementer run each, red test first, commit to the lane only; Carbon review + verification at the end, §3.8)
1. Live-handle chokepoint (D15). Every path that hands a session's handle to insert_pdf or a serializer goes through one model helper; a guard test fails on any new direct call. Fixes the three 4c390da7 must-fixes' class (export graft /P, overlay source on repaired encrypted handles) at HEAD, flag off.
2. Parsed-graph stream exclusivity (D16) + sparse-xref digest. Replaces the byte-regex reference count before any in-place stream write.
3. Owner, private RAM draft, one publish swap: salvage from b7step3 (owner draft, history owner check, exact /Length, trailer) adapted to HEAD's per-model vector cache (pdf_model.py _vector_indexes at :4606/:4619/:4686 becomes per session). Reader guards (live_allowed, _write_busy) stay until 4a.
4a. Revision-stamped readers (D17): worker snapshot, PROCESS thumbnail, continuous search, stale-index batch read one published revision; remove the transaction-only reader guards.
4b. Window registry transitions (close, transfer, promotion) deferred whole while a draft is active.
5. Model-owned versioned selection + intent sequence + frozen planner mask (D18); Del/menu only for a token drawn in the current scene; zoom redraws the selection (U, rides in the acceptance contract).
6a. Undo/Redo verified on a private candidate before publication.
6b. Storage ladder: RAM draft, then a private temp-file checkpoint (unencrypted sources only); CAD corpus qualification (sparse xref, ObjStm, two save/reopen cycles, peak memory, GUI heartbeat).
6c. Production ExtGState table (TODOS B7 ExtGState item, D4): the index child receives the page's resolved ExtGState snapshot with source identity and stale-selection checks, so alpha, /LW, /LC, dash from `gs` reach the probe. Before it, a fully transparent (/ca 0) fill over a visible line is picked (reproduced 12-01, verification review S5a); listed before the flag in TODOS and in OA-20261130-01.
7. Flag on (default stays the owner's call through the acceptance contract), after the slice gate.

## Critique of the Carbon design (12-01)
- Kept: four classes (live handle, regex trust, split selection, registry), salvage table, order, probes.
- Changed: (a) the "AST guard on a session handle" is not decidable as written; the guard names concrete receivers (attribute chains ending in `.doc` of a model/session/owner, `_doc`) plus a reviewed exemption list, AND a runtime purity check: after every reader entry point the published handle's xref objects and trailer are unchanged (the outcome check, D15). (b) step 4 split into 4a/4b (one run each). (c) flag-on commit waits for the owner's acceptance contract (U); Carbon replaces Astra in the gate. (d) rung 2 (suffix splicing) dropped: P4 shows a snapshot of a path-opened draft is a standalone file.
- Probe results (run by Claude 12-01, PyMuPDF 1.27.1; Carbon's sandbox could not run the venv):
  - P1 (fixed probe): pdf_load_object keeps indirect refs unresolved (page 2 /Contents -> 9 0 R, an array holding 8); a hex-escaped /Obj#53tm container parses like /ObjStm. Parsed-graph counting sees aliases and compressed objects.
  - P2: a repaired AES-256 handle serialises twice with encryption KEEP, garbage 0, no_new_id, and the result still authenticates.
  - P3 (fixed probe, /P set on the widget): default insert_pdf from a live handle strips widget /P and dirties the source; annots/links/widgets=False leaves every xref and the trailer unchanged and the source clean. So content-only grafts may read the live handle; full grafts must go through the chokepoint.
  - P5 (12-01): tobytes(garbage 0, encryption KEEP) leaves the live handle's objects and trailer unchanged when no_new_id=1, on plain and AES-256, clean and repaired handles; with no_new_id=0 the trailer /ID changes. The clone keeps widget /P and authenticates. So the chokepoint is one pure in-memory copy (no_new_id=1) for every handle kind.
  - P4: pdf_write_snapshot on a path-opened draft starts with the base file (784 -> 1040 bytes): standalone.

## Running log
- 12-01 lane opened; Carbon design run (read-only), probes P1-P4 rerun, plan written.
- 12-01 commit 1a: `doc_bytes.isolated_copy` (in-memory, garbage 0, no_new_id 1, KEEP; owning session's password via `PDFModel.password_for_handle`) feeds the render overlay, print overlay and export_pages grafts; `write_pruned_live_copy` garbage<2 saves the live handle with no_new_id=1 (it rewrote the live /ID). test_live_handle_isolation.py: purity matrix {plain, AES-256 repaired} x {export, render overlay, print stock, print overlay} + AST guard (EXEMPT_GRAFTS: 6 reviewed sites, copy_pages treated as a forwarding sink); red 10/12 on HEAD, green 12/12. Measured: junk before the header alone does not make 1.27.1 repair (a broken startxref does); repair drops unknown trailer keys; insert_pdf never writes /P on a graft's destination, from any source (pinned absent, owner item). The print overlay branch has no production trigger (WatermarkTool answers False for print); driven by a test ToolExtension. Cost: ~90 ms per isolated graft on the 46 MB / 402-page fixture.
- 12-01 1a review r1 (plan-code-reviewer, Opus): ship to the lane; serializer guard widened to save + serialize_document_bytes (2 reviewed exemptions, stale-exemption check) and insert_file added as a sink; open items moved to the state block above (reader /ID class = 1b, per-page cost = owner U). /verify: real app opened a watermarked form PDF, overlay render left the live handle byte-identical, widget /P kept, no unsaved marker; export through the UI not driven (native file dialog).
