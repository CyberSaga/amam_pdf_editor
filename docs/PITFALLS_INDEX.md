# PITFALLS index (generated — do not edit)

Regenerate: `python scripts/build_pitfalls_index.py` · 263 entries.
Read matched entries from `docs/PITFALLS.md` with `Read(offset=<line>, limit=~15)`.

| Line | Title | Area |
|---|---|---|
| 8 | A dialog that is already hidden may still be inside its `exec()` |  |
| 15 | Deduplicating history boundaries: RAM compares bytes, FILE compares hash, a mixed pair never dedups |  |
| 22 | MuPDF disk errors are `FzErrorSystem`, not `OSError`, and a failed remove replaces the fwrite text |  |
| 29 | Wrapping `fitz.Document.save` breaks the /PageMode prelude install |  |
| 36 | Under the write guard, a PyMuPDF method's `__code__` is the guard's: use `inspect.unwrap` |  |
| 43 | `content_textpage` dirties the live handle on a rotated page |  |
| 51 | A spilled redo replaces the stack command with a clone |  |
| 58 | close() only hides a PDFView; an application event filter makes every hidden one cost per event |  |
| 65 | Cancelling a page render restarted its worker and selected in-App fallback |  |
| 72 | A failed API response does not establish that a generation was unbilled |  |
| 81 | `ruff --fix` (F401) silently strips an intentional re-export | `model/pdf_model.py` (R1.1) |
| 91 | Module docstring after `from __future__` makes every import E402 | `model/pdf_optimizer.py` (R1.1) |
| 101 | PDF cm tokens must not use scientific notation | `model/pdf_content_ops.py` |
| 111 | Probe-growth logs must not reference undefined or misleading variables | `model/pdf_model.py` |
| 121 | Rotated text editors need proxy geometry, not just a stored rotation flag | `view/text_editing.py` |
| 131 | Single-line htmlbox edits can drift the text anchor | `model/pdf_model.py` |
| 141 | Edit-mode outlines must follow selectable targets, not coarse blocks | `view/pdf_view.py` |
| 151 | Transparent inline editors still need a separate scene mask | `view/pdf_view.py`, `view/text_editing.py` |
| 161 | Raw clip extraction returns chopped words for drag selection | `model/pdf_model.py`, `model/tools/annotation_tool.py` |
| 171 | Run-anchored browse selection cannot rely on cached `(block_idx, line_idx)` alone | `model/pdf_model.py` |
| 181 | Browse selection must not use block fallback for run anchoring | `model/pdf_model.py`, `controller/pdf_controller.py`, `view/pdf_view.py` |
| 191 | Printer preferences must not overwrite source-following auto layout | `src/printing/print_dialog.py`, `src/printing/qt_bridge.py`, `src/printing/platforms/linux_driver.py` |
| 201 | Qt custom landscape page sizes must use portrait-ordered base dimensions | `src/printing/qt_bridge.py` |
| 211 | CMYK pixmaps must be converted before constructing `QImage` | `src/printing/pdf_renderer.py` |
| 221 | Open-time background work can steal responsiveness from the first visible page | `controller/pdf_controller.py` |
| 231 | Save As default path can drift from the active tab | `controller/pdf_controller.py`, `view/pdf_view.py` |
| 241 | Wide thumbnail sidebars should center, not endlessly stretch | `view/pdf_view.py` |
| 251 | PyMuPDF font sizes are floats, not ints | `model/pdf_model.py`, `view/text_editing.py` |
| 261 | Cross-page move controller signature drift breaks legacy callers | `controller/pdf_controller.py` ??`move_text_across_pages` |
| 271 | TEXT_PRESERVE_LIGATURES breaks push-down re-insert | `model/pdf_model.py` — `_push_down_overlapping_text` |
| 281 | push-down insert_text(helv) drops non-Latin Unicode (€, emoji) | `model/pdf_model.py` — `_push_down_overlapping_text` |
| 291 | Vertical text double-redact erases adjacent horizontal text | `model/pdf_model.py` — `edit_text` vertical branch |
| 301 | Multi-style paragraph edit collapses all runs to one color | `model/pdf_model.py` — `_apply_redact_insert` |
| 311 | Inline editor opens with oversized grey void below single-line text | `view/text_editing.py` — `_compute_editor_proxy_layout`, `create_text_editor` |
| 321 | Inline editor mask samples text into a grey rectangle | `view/text_editing.py` - `refresh_text_editor_mask_color` |
| 331 | Inline editor glyphs look smaller than the underlying PDF text | `view/text_editing.py` — `create_text_editor`, `on_edit_font_size_changed` |
| 341 | Continuous mode `change_scale` only redraws one page | `controller/pdf_controller.py` — `change_scale` |
| 351 | Centering a page requires updating every scene/document x conversion | continuous rendering and interaction geometry (`view/pdf_view.py`, `view/text_selection.py`, `view/object_selection.py`, `view/text_editing.py`) |
| 361 | Tab detachment must be prepare-first and must not share a live document | `controller/session_transfer.py`, `controller/pdf_controller.py`, `main.py` |
| 371 | Zoom combo always shows 100% | `controller/pdf_controller.py`, `view/pdf_view.py` |
| 381 | QToolBar overflow hides Undo/Redo buttons | `view/pdf_view.py` — right toolbar |
| 391 | PDFModel has no `.open()` method — it is `.open_pdf()` | test scripts |
| 401 | focusOutEvent recursive call in text editor finalization | `view/pdf_view.py` — `_finalize_text_edit` |
| 411 | Drag clamp produces invalid rect when target is fully off-page | `model/pdf_model.py` / `view/pdf_view.py` — clamp helpers |
| 421 | Merge list reorder lost on next add/remove | `view/pdf_view.py`, `model/merge_session.py` |
| 431 | Controller activation must be deferred to `activate()` | `controller/pdf_controller.py` |
| 441 | Text index must be rebuilt on-demand after structural ops | `model/pdf_model.py`, `model/text_block.py` |
| 451 | Edit request dataclasses must stay Qt-free | `model/edit_requests.py`, `controller/pdf_controller.py`, `view/text_editing.py` |
| 461 | App-owned object identity must not rely on text-span discovery | `model/pdf_model.py`, `view/pdf_view.py`, `controller/pdf_controller.py` |
| 471 | Low-level Windows GUI injection can diverge from physical browse hits | temporary verification harnesses under `tmp/`, browse/object selection in `view/pdf_view.py` |
| 481 | Browse object drag/selection on `QGraphicsView` must normalize through the viewport | `view/pdf_view.py` |
| 491 | Object rotate handles must be hittable outside the bbox | `view/pdf_view.py` |
| 501 | Textbox move/rotate/delete must purge leftover same-id markers | `model/pdf_model.py` |
| 511 | App-owned image object removal cannot rely on `page.delete_image(xref)` | `model/pdf_model.py` |
| 521 | Native PDF image manipulation must rewrite image invocation operators, not redact page content | `model/pdf_model.py`, `model/pdf_content_ops.py` |
| 531 | Windows `QLocalServer.listen(name)` is not a reliable single-instance guard by itself | `utils/single_instance.py` |
| 541 | Surya's `DetectionPredictor` / `RecognitionPredictor` constructor signature changed | `model/tools/ocr_tool.py` |
| 551 | Fitz `Pixmap` to PIL image must strip alpha before Surya | `model/tools/ocr_tool.py` |
| 561 | PySide6 scene.clear() leaves dangling Python wrappers to deleted C++ items | `view/pdf_view.py` — object selection overlay |
| 571 | Auto-pan right-click exit can double-open the context menu | `view/pdf_view.py` |
| 579 | PyMuPDF rawdict drops span['text'] once Qt is live | `model/pdf_model.py` (text extraction), no-jump E2E gate |
| 586 | Inline editor glyphs differ in size from the rendered PDF | `view/text_editing.py` (inline text editor) |
| 593 | Single-line edits dramatically push surrounding text away | `model/pdf_model.py` — `_apply_redact_insert` pre-push probe |
| 603 | Committed text line height diverges from original PDF | `model/pdf_model.py` — `_apply_redact_insert` (call to `_build_insert_css`) |
| 613 | Editor wrap width wider than source rect causes wrapping divergence | `model/pdf_model.py` — `get_render_width_for_edit` |
| 623 | `_build_insert_css` unconditional clamp defeats explicit tight line heights | `model/pdf_model.py` — `_build_insert_css` |
| 633 | Preview-backed inline editor must keep Qt text painting suppressed | `view/text_editing.py` |
| 643 | Shared insert-path classification prevents preview/commit drift | `model/pdf_model.py`, `view/text_editing.py` |
| 653 | `editor.font` method shadowed by attribute assignment | `view/text_editing.py` — `TextEditManager.create_text_editor` |
| 663 | `PreviewRenderer.render` returned blank QImage with no rasterization | `view/text_editing.py` — `PreviewRenderer.render` |
| 673 | `_classify_insert_path` returned `"fast"` on empty `member_spans`, caller crashed | `model/pdf_model.py` — `_classify_insert_path` / `_apply_redact_insert` |
| 683 | Click-to-edit causes visible glyph-size jump (no-jump UX) | `view/text_editing.py` — `PreviewBackedInlineTextEditor`, `TextEditManager.create_text_editor` |
| 704 | `insert_htmlbox` with default `scale_low` can produce inconsistent vertical metrics across preview and commit | `view/text_editing.py` — `PreviewRenderer.render` |
| 714 | Block outlines in edit-text mode overlap with inline editor affordance | `view/pdf_view.py` — `_draw_all_block_outlines`, `create_text_editor` / `_finalize_text_edit` |
| 724 | Editor font-size combo and Qt widget font can drift after user changes size mid-edit | `view/text_editing.py` — `TextEditManager.on_edit_font_size_changed` |
| 734 | Paper size matching tie-break selects wrong size on precision edge | `src/printing/layout.py` — `match_standard_paper_size` |
| 744 | Form XObject images not discovered by `page.get_images(full=True)` | `model/pdf_content_ops.py` — `discover_native_image_invocations` |
| 754 | Form-space to page-space coordinate transform analytical solution is brittle | `model/pdf_content_ops.py` — `form_rect_to_stream_cm` |
| 764 | Float rotation angle truncated to int on object hit-test retrieval | `view/pdf_view.py` — `_hit_test_objects`, `ObjectHitInfo` |
| 774 | Character-level run assignment fails for overlapping text lines | `model/pdf_model.py` — `get_chars_in_run` |
| 784 | Context menus and dialogs stay light when QSS is window-scoped | `view/theme.py`, `view/pdf_view.py`, `controller/pdf_controller.py` |
| 791 | Ribbon tab QSS leaks onto the sidebar tab widget | `view/theme.py` |
| 798 | Printing once permanently mutated the printer's per-user defaults | `src/printing/platforms/win_driver.py`, `src/printing/print_dialog.py` |
| 805 | extra_options must be JSON-serializable (no raw bytes) | `src/printing/helper_protocol.py`, `src/printing/platforms/win_driver.py` |
| 812 | GDI ignores mid-job page-layout changes; mixed-media must be split | `src/printing/qt_bridge.py`, `src/printing/platforms/win_driver.py` |
| 819 | Windows full-DPI raster spools are huge and slow | `src/printing/platforms/win_driver.py`, `src/printing/qt_bridge.py` |
| 826 | QPrinter.setPageLayout() silently drops the page SIZE on the Windows GDI spooler | `src/printing/qt_bridge.py` |
| 833 | Auto XREF repair on open makes the document memory-backed | `model/pdf_model.py` (`open_pdf`, `_repair_doc_xref_in_memory`) |
| 840 | On-open XREF repair must not use `deflate=True` (20× cost on large files) | `model/pdf_model.py` (`_repair_doc_xref_in_memory`) |
| 847 | On-open XREF repair must NOT round-trip an encrypted document (silent password/permission loss) | `model/pdf_model.py` (`open_pdf`, `_repair_doc_xref_in_memory`) |
| 854 | PyMuPDF `doc.save()` defaults `encryption=PDF_ENCRYPT_NONE` — a plain full save *decrypts* | `model/pdf_model.py` (`_full_save_to_path`, `save_as`) |
| 863 | Reopen-after-save must re-authenticate or the live session is bricked (once encryption is preserved) | `model/pdf_model.py` (`_full_save_to_path`, `save_as`, `_reopen_doc_after_save`) |
| 872 | Undo/redo snapshots: only the *doc-level* path decrypts — page-level restores in place | `model/pdf_model.py` (`_capture_doc_snapshot`, `_restore_doc_from_snapshot`, `_restore_page_from_snapshot`) |
| 880 | On-open XREF repair peak memory is ~1.15× file size (one serialization buffer), not 2× | `model/pdf_model.py` (`_repair_doc_xref_in_memory`) |
| 889 | Search tab restore must persist completed results, not just the query | `controller/pdf_controller.py`, `view/pdf_view.py` |
| 897 | Print path must not double-stamp watermark overlays | `model/tools/watermark_tool.py`, `controller/pdf_controller.py`, `src/printing/subprocess_runner.py` |
| 905 | OCR workers must read from a snapshot, not the live doc | `controller/pdf_controller.py`, `model/tools/ocr_tool.py` |
| 913 | Cooperative OCR cancellation: per-page only | controller/pdf_controller.py _OcrWorker |
| 920 | Adaptive toolbar preset must use measured width, not window state | `view/pdf_view.py` — `_update_toolbar_style` |
| 927 | Toolbar preset stale after fullscreen or theme change | `view/pdf_view.py` — `_update_toolbar_style`, `exit_fullscreen_ui`, `apply_theme` |
| 934 | Qt QSS has no box-shadow or CSS transitions | `view/theme.py`, `view/pdf_view.py` |
| 941 | QColor() cannot parse `rgba(r,g,b,a)` float-alpha strings | `view/theme.py` — `_parse_qcolor` |
| 948 | Focus rings must be colour-only to avoid layout shift | `view/theme.py` — `build_qss` |
| 955 | Free-function extraction silently bypasses method monkeypatching | model/pdf_text_edit.py, model/pdf_object_ops.py (god-module decomposition seams) |
| 962 | Helper-class extraction: getattr(self,…) and staticmethods escape the self.→self._view transform | view/object_selection.py (R3.6 view seam); applies to any PDFView→manager extraction |
| 969 | Undo byte-budget must dedup by content, not id() | model/edit_commands.py — `CommandManager._unique_byte_total` / `_dedup_top_snapshot_pair` / `_trim_undo_stack_if_needed` |
| 976 | OCR invisible text changes doc.tobytes() without bumping render_revision | controller/pdf_controller.py (`capture_worker_snapshot_bytes` cache) + controller/ocr_coordinator.py (`_on_ocr_page_done`) |
| 983 | Thumbnail threading: render off snapshot bytes, never the live doc — and watermarks vanish | controller/thumbnail_coordinator.py (R4.3 hybrid async thumbnails) |
| 990 | Overlay raster caching: only watermarks are overlays, and the cache key must capture base content (R4.1 design-note) | model/tools/manager.py (`render_page_pixmap` overlay branch), model/tools/watermark_tool.py, controller `_render_revision`/`_render_cache` |
| 997 | Optimize-copy of an encrypted PDF must re-apply the password, or it ships unprotected | model/pdf_optimizer.py (`save_optimized_copy` / `reapply_source_encryption`, R5.5) |
| 1004 | Print path wrote a fully decrypted PDF to disk; keep the temp encrypted + pass the password out-of-band | controller/print_coordinator.py + src/printing/subprocess_runner.py + src/printing/helper_main.py (R5.1) |
| 1011 | `Path.write_text` on Windows rewrites LF→CRLF — don't use it to "revert" a tracked file | tooling / any transient edit-then-restore of a source file on Windows |
| 1018 | `verify_no_jump.py` full-suite `--ignore` lines go stale — re-audit on every gate change | tooling / no-jump completion gate (R6.2) |
| 1027 | Object-ops (move/rotate/delete) bypassed GC → unbounded growth + deleted-data recovery | `model/pdf_object_ops.py` (R6-01; reopened R3.4) |
| 1036 | Delete confidentiality must fail closed, not swallow the GC error | `model/pdf_object_ops.py` `_purge_deleted_content` (Codex F4) |
| 1045 | Optimize-copy must bind to its source session, not live `model.doc` | `model/pdf_optimizer.py`, `controller/pdf_controller.py` (R5-03; Codex F1/F2) |
| 1054 | Re-encryption must preserve the auth role and never publish plaintext at the output | `model/pdf_optimizer.py` `reapply_source_encryption` / `save_optimized_copy` (R5-02, R5-04) |
| 1063 | Async thumbnail identity must include a global token, session, and generation | `controller/thumbnail_coordinator.py`, `controller/pdf_controller.py` (R4-01…R4-04; M3.6 foreground priority) |
| 1072 | Completed print runner retained its password until the view was destroyed (R5-05) | `src/printing/subprocess_runner.py` |
| 1081 | A "fail safe" that refuses to act can strand the object it was protecting | `model/pdf_object_ops.py` (`_delete_object_impl` image branch), and any resolve-then-act path |
| 1093 | Rolling back a transaction that changed nothing closes the live `fitz.Document` | `model/pdf_object_ops.py` (`delete_objects_atomic`), `model/pdf_model.py` (`_restore_doc_from_snapshot`) |
| 1103 | The print path wrote two plaintext temps, and `capture_print_snapshot_bytes` is always decrypted | `controller/print_coordinator.py`, `src/printing/*` (R5-01) |
| 1115 | XObject identity requires both the resource binding and the placement | `model/pdf_object_ops.py` app-image resolution and resource pruning |
| 1125 | `QProcess.FailedToStart` has no matching `finished` signal | `src/printing/subprocess_runner.py` |
| 1135 | PDF font identity must be keyed per-xref, never per-basefont | font handling for the text-commit engine design (`plans/archive/2026-07-14-acrobat-parity-text-commit-engine.md`); any code matching spans to fonts |
| 1145 | A quality flag is not observable until the render callback yields | `controller/pdf_controller.py`, `controller/page_render_coordinator.py`, complex-vector continuous rendering |
| 1155 | A growing thumbnail icon box does not upscale its source pixmap | thumbnail rendering and layout (`controller/thumbnail_coordinator.py`, `model/pdf_model.py`, `view/pdf_view.py`) |
| 1165 | Editable combo validation must distinguish draft text from committed values | `view/pdf_view.py`, `view/text_editing.py` — font-size control |
| 1175 | Document snapshots must restore blank-placeholder state too | `model/pdf_model.py`, `model/edit_commands.py` |
| 1185 | A local pre-commit hook is not durable across clones/worktrees -- pair it with a CI gate | `scripts/hooks/` (device-identity guard) |
| 1194 | Normalized PDF token serialization cannot prove lossless text patching | text-commit design; `model/pdf_content_ops.py` |
| 1203 | `Tj`/`TJ` edits must preserve consumed text advance, not just surrounding operators | text-commit design; future `model/text_commit/replay.py` and `patch.py` |
| 1212 | PyMuPDF PDF generation is not byte-deterministic | `scripts/build_fidelity_corpus.py` (fidelity corpus generator) |
| 1219 | PyMuPDF `insert_text` vs TextWriter produce fundamentally different font structures | `scripts/build_fidelity_corpus.py`, `model/text_commit/font_registry.py` (future) |
| 1226 | PyMuPDF merges close `insert_text` calls into a single text block | `scripts/build_fidelity_corpus.py`, test fixtures |
| 1233 | PyMuPDF `Document.get_new_xref()` not `new_xref()` | `scripts/build_fidelity_corpus.py` (direct PDF object construction) |
| 1242 | `fitz.Font(<unknown name>)` raises `FzErrorArgument`, not RuntimeError — and known names may silently alias | `model/text_commit/fonts.py` |
| 1251 | Block-manager runs are word-level: one show op maps to several member spans | `model/pdf_text_edit.py` (V2 engine target derivation); `model/text_block_parsing.py` |
| 1260 | Dropping the last Python reference to an unparented cross-thread QObject is an access violation | PySide6 threading; `controller/text_commit_coordinator.py` |
| 1269 | `insert_pdf` strips the SOURCE page's annotation `/P` key — even on whole-document copies | PyMuPDF; `model/pdf_model.py` undo snapshots |
| 1278 | `insert_pdf` renumbers xrefs — unusable for xref-identical scratch copies | PyMuPDF; `model/text_commit` scratch-first verification |
| 1285 | Pixel-uniformity occlusion checks need edge erosion | model/text_commit/verify.py (Tier-1 spike: verify_tier1_strategy / _region_is_uniform) |
| 1292 | A "graphics-state bleed" ink-tint check must not sample a covering shape's own fill color | model/text_commit/verify.py (Tier-1 spike: verify_tier1_strategy) |
| 1299 | OCG visibility only takes effect after a tobytes()+reopen round trip — and only on a *second* round trip after set_layer | model/text_commit/verify.py (`_ocg_membership_status`) |
| 1306 | A wrong extracted string can hide as a *similarity* problem rather than a visible failure | model/pdf_text_edit.py (`SequenceMatcher` block/page reconciliation) |
| 1313 | `TARGET_IN_FORM_XOBJECT` must be target-scoped — page-scoped labeling mislabels almost every miss on real corpora | model/text_commit/inspect.py (`bind_source_text`) |
| 1320 | Calling `bind_source_text` per target re-replays the whole page — prohibitively slow for multi-target sampling | model/text_commit (measurement/tooling) |
| 1327 | plan -> patch -> verify -> plan runtime import cycle | `model/text_commit` |
| 1337 | mypy loses None-narrowing for a dataclass field re-accessed in a different function | `model/text_commit/plan.py` |
| 1347 | Widening V0c's non-target-span-origin comparison to verify_bbox would false-reject every honest growth commit | `model/text_commit/verify.py` |
| 1357 | Preview verification must capture pre-patch state and reuse the session scratch | `model/text_commit/preview.py`, `model/text_commit/verify.py` |
| 1379 | High-fidelity stale undo must refuse, not snapshot-restore | `model/edit_commands.py` (`EditTextCommand.undo`) |
| 1389 | A reference sample taken inside the region it is proving is self-referential — the load-bearing rule is ink visibility | `model/text_commit/verify.py` (`prove_growth_region_blank`) |
| 1399 | `sh` inside a Form XObject is invisible to every page-level ink reader — a mechanism blocklist only refuses the mechanisms it enumerates | `model/text_commit/verify.py` (growth occupancy gates) |
| 1409 | `get_text("dict"/"rawdict")` geometry is UNROTATED page space — comparing it against a visual-space bbox passes on every unrotated page and is wrong on every `/Rotate` page | `model/text_commit/verify.py` (V0c/V0d), `model/pdf_text_edit.py` (target derivation) |
| 1419 | A certificate that reads its evidence from the post-patch document proves nothing | `model/text_commit/verify.py` (V0e), `model/text_commit/preview.py` |
| 1429 | `TJ` kern advances are materialized as synthesized spaces in dict extraction — verbatim dict text is not the source string | `model/pdf_text_edit.py` (`_dict_line_for_runs`) |
| 1439 | `lex_content_stream` materialized the full token list — a dense page stream is an in-app OOM | `model/text_commit` (pdf_lexer, replay) |
| 1447 | A GUI notice keyed only on outcome status fires under the shipped default too — gate on the fallback chain shape, not just the status enum | `controller/pdf_controller.py` (Task 12 P0-C degrade visibility) |
| 1455 | A per-command flag reset at only one entry point leaks into sibling commit paths | `controller/pdf_controller.py` (Task 12 P0-C degrade visibility) |
| 1463 | Redo re-running the full commit pipeline must NOT re-fire a one-shot GUI notice | `controller/pdf_controller.py` / `model/edit_commands.py` (Task 12 P0-C degrade visibility) |
| 1470 | A two-pass preflight-then-commit consent design can't see a commit-stage-only failure in time | `model/pdf_text_edit.py` (Task 12 P0-C phase 2 consent flow — design-time finding, not a shipped bug) |
| 1478 | A "was this command ever confirmed" flag must check what actually happened, not just that execute() succeeded | `model/edit_commands.py` (Task 12 P0-C phase 2 — adversarial verification finding, high severity) |
| 1486 | A "did the signal emit" outcome is not "did the edit commit" — the View's success toast must pull the real result | `view/pdf_view.py` / `controller/pdf_controller.py` (Task 12 P0-C phase 2 — post-review finding, promoted to a merge blocker) |
| 1494 | A "reset at entry" claim is only true if the reset actually runs before every early-return guard | `controller/pdf_controller.py` (Task 12 P0-C phase 2 toast fix — adversarial verification finding, high + medium) |
| 1502 | A "default text state" percentage is only as good as its condition list | Task 12 coverage evidence (`scripts/measure_type0_funnel.py` vs the 2026-08-12 campaign numbers) |
| 1510 | tracemalloc-wrapped timing windows and iterated-build peaks corrupt benchmark numbers two different ways | measurement harnesses (`scripts/benchmark_*`), tracemalloc + timing interaction |
| 1517 | sys.getsizeof on a slotless dataclass misses the per-instance __dict__ that dominates its memory | memory accounting (`_deep_size`-style recursive sizeof), dataclass instances |
| 1524 | Provenance fields on compared dataclasses silently break equality pins | `model/text_commit/replay.py` (`PageReplay`), frozen-dataclass contracts generally |
| 1531 | PyMuPDF get_pixmap/get_text each build a private DisplayList/TextPage per call | `model/text_commit/verify.py` / `preview.py` render pipeline, any PyMuPDF perf work |
| 1538 | Untyped ctypes windll call silently truncates GetCurrentProcess's pseudo-handle | Windows harness/instrumentation code using ctypes (`GetProcessMemoryInfo` etc.) |
| 1545 | PyMuPDF's DisplayList and TextPage convenience builders use different rotation conventions | PyMuPDF page interpretation, rotated pages |
| 1552 | Composing derotation onto a DisplayList is not raster-byte stable | PyMuPDF raster reuse, `/Rotate`, `/UserUnit`, and CropBox handling |
| 1559 | DisplayList.run is unusable through the PyMuPDF 1.27.1 Python wrapper for clipped stext reuse | PyMuPDF low-level devices |
| 1566 | MEDIABOX_CLIP is not invariant under a quarter-turn CTM | clipped stext extraction on rotated pages |
| 1573 | Rawdict Python object construction can dominate after interpretation reuse | dense-page text verification performance |
| 1580 | A PageInterpretation must not outlive the content-stream mutation window that created it | `PlanPreviewRenderer`, scratch apply/revert lifecycle |
| 1587 | Process-global PyMuPDF rendering switches belong in every reusable baseline key | renderer caches, `fitz.TOOLS` |
| 1594 | Building a TextPage can make inherited rotation explicit | PyMuPDF inherited page attributes, document serialization |
| 1601 | Diagnostic funnels must include page-level production refusals in eligibility | `scripts/measure_type0_funnel.py`, `model/text_commit/inspect.py` |
| 1608 | Same-face proofs must not succeed over an empty glyph witness set | `scripts/audit_same_face.py` |
| 1615 | CMap result caps do not bound repeated range-expansion work | `scripts/measure_type0_funnel.py` |
| 1622 | TTC face multiplicity does not imply distinct glyph programs | `scripts/audit_same_face.py` |
| 1629 | Composite closure includes empty embedded component glyphs | `scripts/audit_same_face.py` |
| 1636 | Shared glyph tables alone do not prove identical rendering programs | `scripts/audit_same_face.py` |
| 1643 | Shared-content diagnostics need a fail-closed inverse index | `scripts/measure_type0_funnel.py`, `model/text_commit/inspect.py` |
| 1650 | FontFile2 rewrites can remain invisible to the live MuPDF font cache | `scripts/probe_type0_mutation_premises.py`, future Type0 augmentation |
| 1657 | `xref_set_key` array paths are not descendant-dictionary mutation | `model/text_commit/cid_fonts.py`, future Type0 augmentation |
| 1664 | MuPDF readback normalization is wider than the PDF-value serializer contract | `model/text_commit/cid_fonts.py` |
| 1671 | Restore stream bytes before restoring the stream dictionary | `scripts/probe_type0_mutation_premises.py`; **now enforced in `model/`** — `model/text_commit/inspect.py` (`restore_stream_storage`) |
| 1678 | `fitz.Font(fontbuffer=...)` returns the head bbox for every glyph | PyMuPDF font wrappers, glyph geometry |
| 1685 | Trace items with `gid = -1` are ToUnicode continuation items | texttrace / `fz_text_span` items |
| 1692 | `get_bboxlog(layers=True)` and `span['font']` carry document identity | census privacy (§10 data policy) |
| 1699 | PyMuPDF's bbox device is a Python callback per drawing op | `scripts/painter_evidence.py:run_bboxlog` (P4-B2 spike), `fitz.JM_new_bbox_device` |
| 1706 | One font unit is not below the gate's 0.05 pt overlap epsilon | `model/text_commit/glyph_boxes.py`, `model/text_commit/plan.py` overlap epsilon |
| 1713 | A box re-derived in a different coordinate space cannot stand in for the original in an overlap test | `scripts/measure_p4b2_shadow_census.py` production-arm re-validation |
| 1720 | A cached per-page bundle fetched from two call sites double-counts its own page-level counters | `scripts/measure_p4b2_shadow_census.py::ShadowCensus._page_evidence` |
| 1727 | get_texttrace()'s linewidth is never the document pen | PyMuPDF `Page.get_texttrace()`; `model/text_commit/replay.py` (ShowOp recording) |
| 1741 | Synthetic bold is a second painter, and the span's bold flag is not set for it | `model/pdf_text_edit.py` legacy redact-and-reinsert; any bold detection over `get_text("dict")` |
| 1749 | A rotation exemption gated at one of two rule sites is no exemption at all | `model/text_block_parsing.py` — `_build_paragraphs` paragraph splitting |
| 1766 | The operator gate masks every gate behind it — a funnel that reports one code is not a funnel | `scripts/measure_tier_funnel.py` (measurement instrument) |
| 1776 | A literal-string bare EOL is one 0x0A, not the raw bytes | `model/text_commit/pdf_lexer.py::decode_literal_string` |
| 1786 | An audit that mirrors a gate goes stale the day the gate moves | `scripts/audit_tier_coverage.py::_classify_show` (measurement instrument) |
| 1797 | Content-stream graphics state scoping requires tracking q/Q pairs, not byte order | Plan design evidence collection (T16-4 E8 evidence re-run) |
| 1807 | Pixel-rendering probes have ±1 pixel quantization on stroke-join metrics | Geometry probes using zoom-level pixel rasterization (T16-4 E6 evidence re-run) |
| 1817 | Content-stream token scanning must skip whitespace between operands and operators | Hand-rolled PDF content-stream parsers using `lex_content_stream` |
| 1826 | Two stroke bounds at two sites — never unify them | `model/text_commit/plan.py` (`target_bbox_page`/V0d halo vs. `target_core`/duplicate-painter gate) |
| 1833 | A leading TJ kern displaces the ink from origin_user | `model/text_commit/plan.py::_tj_inner_item_span` (`tier0_show_gate`) |
| 1840 | A conservative stroke factor below 1.0 is geometrically impossible; an undefined join is a miter | `model/text_commit/plan.py::_stroke_outset_visual`, `_prove_stroke_pen` (T16-4X S1 review H2) |
| 1847 | page_fingerprint must cover every resource an admission reads | `model/text_commit/inspect.py::page_fingerprint` (T16-4X S1 review M1) |
| 1854 | A stroked TWIN needs its own core outset | `model/text_commit/plan.py::duplicate_source_painter_detail` (T16-4X S1 review M2) |
| 1861 | A Tier 1 whole-operator transplant of a TJ array silently deletes its trailing kern | `model/text_commit/plan.py` (Tier 1 render-mode/TJ fence inside `_build_tier1`) |
| 1869 | HVAC scalar extracted font sizes do not reconstruct its text transform | PDF appearance experiments; rotated Identity-H text with horizontal scaling. |
| 1876 | CAD outlined lettering has no reusable font and can vary lineJoin per stroke | Bounded PDF vector-glyph appearance experiments. |
| 1883 | A snapshot comparison that reads only decoded stream bytes cannot see a changed stream dictionary | `model/text_commit/inspect.py` (`read_page_streams`, `capture_stream_storage`), `model/tools/manager.py` (`_ProtectedPageGuard`) |
| 1890 | A Tier 1 splice is a whole operator, a token only names a candidate, and CID text needs a font registry to bind | `model/text_commit/patch.py`, `model/text_commit/plan.py` (`_build_tier1`), `model/text_commit/engine.py` (`cached_candidate_identity_failure`), `model/text_commit/inspect.py` (`bind_source_text`) |
| 1897 | Redo must dispatch on what the first execute committed, and the after-snapshot must be page-level and strict | `model/edit_commands.py` (`EditTextCommand.execute`, `_redo`, `_capture_after_snapshot`) |
| 1904 | Consent must be an explicit argument of this call; a missing callback or missing UI must mean "no" | `model/pdf_text_edit.py` (`edit_text`), `controller/pdf_controller.py` (`_confirm_legacy_fallback`, `_fallback_consent_callback`, cross-page move) |
| 1911 | Finalize must emit while the editor still exists, pull the controller's real result, and re-arm the preview after a refusal | `view/text_editing.py` (`finalize_text_edit_impl`, `_not_applied`, `_teardown_editor`), `controller/pdf_controller.py` (`edit_text`), `view/pdf_view.py` (`display_page`, `_detach_text_editor_before_scene_clear`) |
| 1918 | Switching the active document session before finalize commits the edit into the wrong document, and a plan token cannot tell byte-identical copies apart | `view/pdf_view.py` (`finalize_text_edit_before_session_change`), `controller/pdf_controller.py` (`_refuse_foreign_session`), `view/text_editing.py` (session stamp) |
| 1925 | An in-flight async result is fresh only if its generation matches, so every input that changes the preview must bump it at a chokepoint | `view/text_editing.py` (`PreviewBackedInlineTextEditor`: `configure_render_context`, `_schedule_preview`, `invalidate_plan_preview`, `apply_plan_preview`, `set_plan_preview_state`) |
| 1932 | A preview-side `no_change` gate hides style and position overrides, so the view must rewrite the reason the way the commit side does | `model/text_commit/plan.py` (gate order), `view/text_edit_reasons.py` (`effective_rejection_reason`), `view/text_editing.py` (`current_rejection_reason`) |
| 1939 | Whether a finalize clears the scene depends on the branch actually taken, not on the caller | `view/pdf_view.py` (`display_page`, `initialize_continuous_placeholders`, `reset_document_view`), finalize reasons in `view/text_editing.py` |
| 1946 | Shared panel state must be re-synced at teardown, not only while a live editor exists | `view/pdf_view.py` (`_sync_text_property_panel_state`, `_sync_text_apply_enabled`, `_sync_text_refusal_state`), `view/text_editing.py` (`_teardown_editor`) |
| 1953 | Hiding, disabling or clicking a disabled focused button hands focus to a ClickFocus ancestor and triggers a FOCUS_OUTSIDE finalize; an editor in a proxy needs the view focused first | `view/pdf_view.py` (`text_card`, `_on_text_rebuild_clicked`, focus guard), `view/text_editing.py` (`_not_applied`) |
| 1960 | Normalize an injected settings DTO at one chokepoint, and dataclasses.replace carries the already-resolved derived field | `model/pdf_model.py` (`text_commit_settings` property setter), `model/text_commit/dto.py` (`TextCommitSettings.__post_init__`) |
| 1967 | Flipping a default exposes every side effect that depended on the old default | `view/pdf_view.py` (`_draw_all_block_outlines`, `text_target_mode_combo`, `_on_current_page_switched`), shipped-default flip (critique step 12) |
| 1974 | Fullscreen reaches finalize through set_mode("browse"), a view action that borrows a mode switch and therefore discards | `controller/pdf_controller.py` (`enter_fullscreen`), `view/pdf_view.py` (`set_mode`, `release_text_editor_for_fullscreen`) |
| 1981 | Dead end: nulling the objects a command created at undo time is unsafe (PyMuPDF `InsertedImages` cache) | `model/page_snapshot.py` (`restore_page_graph`), `model/pdf_object_ops.py` (`insert_image` use), save-time pruning design |
| 1990 | A census shape or font bucket read as a case pool, because the two counters have no per-show join | `scripts/census_show_shapes.py::census` and the round-8 candidate selection (`plans/grok-briefs/brief-v12.md` section 3.9) |
| 1997 | Rederive re-quarantines two negative controls after G1′: a refusal reason changed, not an outcome | `scripts/evidence_rederive.py` (`reason` divergence → `remeasure`), slice I1 churn A |
| 2004 | A hint that passes `prepare_plan` can still be unlocatable by the Grok runner | `plans/grok-briefs/` (hints in §3.10-§3.13), `scripts/screen_round_candidates.py`, brief authoring |
| 2011 | A listed F30 file that MuPDF repairs on open ends as a runner error, not a case | `scripts/screen_round_candidates.py`, the brief hint re-check, the Grok runner's M2 save |
| 2018 | Idle compaction never fires below 200k context; the cold cache then costs a full re-read | Claude Code session hygiene (`scripts/hooks/cold_cache_gate.py`, 2026-11-04 retro) |
| 2026 | Windows 11 keeps the .pdf default in UserChoiceLatest | `scripts/windows_file_association.ps1` (`Get-PdfDefaultProgId`) |
| 2034 | Saving a dirty document costs seconds in native garbage collection | save/save-as latency (`PDFModel._atomic_full_save`, `_detach_live_doc_from_source_file`). |
| 2042 | Clip-limited rasters differ from full-page crops on dense vector pages | tile/clip rendering experiments (M5). |
| 2050 | Security parsing bounds do not transfer between adjacent PDF paths | ToUnicode, FreeText, references and content-stream numbers (F1/F24, F12, CF8/CF9). |
| 2058 | PDF optimization must preserve encryption before the final output exists | Optimizer image decode and encrypted output (F3, F8, F11). |
| 2066 | Qt and HTML presentation must not interpret PDF-controlled strings as markup | Font-family markup and Qt messages (F14, CF6). |
| 2074 | Shell lookup, password echo and thumbnail sizing need explicit defaults | File reveal, password entry and thumbnails (F2, F7, CF11). |
| 2082 | Deleted and replaced content needs save-policy state beyond the dirty flag | Signed detection, annotation identity and persistence (F16, CF5, CF17). |
| 2090 | A vector-scan child that outgrows its job memory cap answers resource_limited, which the coordinator shows as TOO_LARGE |  |
| 2097 | QTest.qWait holds the GIL, so a QThread worker in a driver or test runs about 300x slower |  |
| 2104 | A printed ExtGState /LC 1 can be a PDF real | Vector stroke selection and ExtGState resolution. |
| 2116 | `insert_pdf` mutates its SOURCE (strips widget `/P`, dirties it); a serialization without `no_new_id` rewrites the source's trailer `/ID` |  |
| 2123 | A decrypting read (`encryption=NONE`) of an authenticated encrypted live handle rewrites its `/ID` and breaks its next KEEP save (B7 drafts 1b) |  |
| 2130 | `xref_object` / `xref_get_key` raise on a slot a sparse xref table does not list; the serializer raises on an unloadable object (B7 drafts 2) |  |
| 2137 | A byte regex over a re-serialized snapshot is the wrong exclusivity test for an in-place stream write (B7 drafts 2, D16) |  |
| 2144 | `/Resources null` inherits in MuPDF: a page-tree walk that tests key presence stops too early (B7 drafts 2 review r2) |  |
| 2151 | A full `garbage=0` copy is not object-identical: indirect `/Length` becomes direct and unknown trailer keys vanish (B7 drafts 3) |  |
| 2158 | Snapshot dedup that shares equal bytes loses a boundary's bookkeeping once bytes are frozen (`no_new_id=1`) (B7 drafts 3) |  |
| 2165 | A render-process source keyed by the render revision serves a newer revision under the older key (B7 drafts 4a, D17) |  |
| 2172 | A reply dropped because only its source went stale stalls the render batch and the thumbnail pass (B7 drafts 4a, D29) |  |
| 2179 | A retry of the window release could not repair an earlier registry pop (B7 drafts 4b, D30) |  |
| 2186 | A scene rebuild drops the vector highlight while the model selection stays live (B7 drafts 5, D32) |  |
| 2193 | Undo of a vector delete published bytes nobody checked, and a raise mid-restore split document and history (B7 drafts 6a, D34) |  |
| 2200 | Undo/Redo keys deferred during a pumped step replay after it, and a 0 ms timer does not stop them (B7 drafts 6a, D34) |  |
| 2207 | Tests wrote the user's real QSettings store (recent files) on Windows | Test isolation, `utils/preferences.py` store factories, `test_scripts/conftest.py` |
| 2217 | Serializing the open document rewrites its object-stream xref entries, so a file proof read afterwards reads the wrong bytes (B7 drafts 6c, D40) |  |
| 2225 | A MuPDF write retypes integral reals, so an untouched /LC or /LJ renders differently after Save, delete or undo (B7 drafts 6c, D41) |  |
| 2232 | A background PyMuPDF loop freezes the GUI thread unless it pauses, and a growing `QListWidget` re-measures every row |  |
| 2239 | MuPDF writes an encrypted file with the wrong method when `/StmF` and `/StrF` differ, or a stream has `/Crypt` (2026-12-27) |  |
