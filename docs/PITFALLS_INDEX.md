# PITFALLS index (generated — do not edit)

Regenerate: `python scripts/build_pitfalls_index.py` · 264 entries.
Read matched entries from `docs/PITFALLS.md` with `Read(offset=<line>, limit=~15)`.

| Line | Title | Area |
|---|---|---|
| 8 | A finished QThread deleted before its owner heard `finished` |  |
| 14 | A dialog that is already hidden may still be inside its `exec()` |  |
| 21 | Deduplicating history boundaries: RAM compares bytes, FILE compares hash, a mixed pair never dedups |  |
| 28 | MuPDF disk errors are `FzErrorSystem`, not `OSError`, and a failed remove replaces the fwrite text |  |
| 35 | Wrapping `fitz.Document.save` breaks the /PageMode prelude install |  |
| 42 | Under the write guard, a PyMuPDF method's `__code__` is the guard's: use `inspect.unwrap` |  |
| 49 | `content_textpage` dirties the live handle on a rotated page |  |
| 57 | A spilled redo replaces the stack command with a clone |  |
| 64 | close() only hides a PDFView; an application event filter makes every hidden one cost per event |  |
| 71 | Cancelling a page render restarted its worker and selected in-App fallback |  |
| 78 | A failed API response does not establish that a generation was unbilled |  |
| 87 | `ruff --fix` (F401) silently strips an intentional re-export | `model/pdf_model.py` (R1.1) |
| 97 | Module docstring after `from __future__` makes every import E402 | `model/pdf_optimizer.py` (R1.1) |
| 107 | PDF cm tokens must not use scientific notation | `model/pdf_content_ops.py` |
| 117 | Probe-growth logs must not reference undefined or misleading variables | `model/pdf_model.py` |
| 127 | Rotated text editors need proxy geometry, not just a stored rotation flag | `view/text_editing.py` |
| 137 | Single-line htmlbox edits can drift the text anchor | `model/pdf_model.py` |
| 147 | Edit-mode outlines must follow selectable targets, not coarse blocks | `view/pdf_view.py` |
| 157 | Transparent inline editors still need a separate scene mask | `view/pdf_view.py`, `view/text_editing.py` |
| 167 | Raw clip extraction returns chopped words for drag selection | `model/pdf_model.py`, `model/tools/annotation_tool.py` |
| 177 | Run-anchored browse selection cannot rely on cached `(block_idx, line_idx)` alone | `model/pdf_model.py` |
| 187 | Browse selection must not use block fallback for run anchoring | `model/pdf_model.py`, `controller/pdf_controller.py`, `view/pdf_view.py` |
| 197 | Printer preferences must not overwrite source-following auto layout | `src/printing/print_dialog.py`, `src/printing/qt_bridge.py`, `src/printing/platforms/linux_driver.py` |
| 207 | Qt custom landscape page sizes must use portrait-ordered base dimensions | `src/printing/qt_bridge.py` |
| 217 | CMYK pixmaps must be converted before constructing `QImage` | `src/printing/pdf_renderer.py` |
| 227 | Open-time background work can steal responsiveness from the first visible page | `controller/pdf_controller.py` |
| 237 | Save As default path can drift from the active tab | `controller/pdf_controller.py`, `view/pdf_view.py` |
| 247 | Wide thumbnail sidebars should center, not endlessly stretch | `view/pdf_view.py` |
| 257 | PyMuPDF font sizes are floats, not ints | `model/pdf_model.py`, `view/text_editing.py` |
| 267 | Cross-page move controller signature drift breaks legacy callers | `controller/pdf_controller.py` ??`move_text_across_pages` |
| 277 | TEXT_PRESERVE_LIGATURES breaks push-down re-insert | `model/pdf_model.py` — `_push_down_overlapping_text` |
| 287 | push-down insert_text(helv) drops non-Latin Unicode (€, emoji) | `model/pdf_model.py` — `_push_down_overlapping_text` |
| 297 | Vertical text double-redact erases adjacent horizontal text | `model/pdf_model.py` — `edit_text` vertical branch |
| 307 | Multi-style paragraph edit collapses all runs to one color | `model/pdf_model.py` — `_apply_redact_insert` |
| 317 | Inline editor opens with oversized grey void below single-line text | `view/text_editing.py` — `_compute_editor_proxy_layout`, `create_text_editor` |
| 327 | Inline editor mask samples text into a grey rectangle | `view/text_editing.py` - `refresh_text_editor_mask_color` |
| 337 | Inline editor glyphs look smaller than the underlying PDF text | `view/text_editing.py` — `create_text_editor`, `on_edit_font_size_changed` |
| 347 | Continuous mode `change_scale` only redraws one page | `controller/pdf_controller.py` — `change_scale` |
| 357 | Centering a page requires updating every scene/document x conversion | continuous rendering and interaction geometry (`view/pdf_view.py`, `view/text_selection.py`, `view/object_selection.py`, `view/text_editing.py`) |
| 367 | Tab detachment must be prepare-first and must not share a live document | `controller/session_transfer.py`, `controller/pdf_controller.py`, `main.py` |
| 377 | Zoom combo always shows 100% | `controller/pdf_controller.py`, `view/pdf_view.py` |
| 387 | QToolBar overflow hides Undo/Redo buttons | `view/pdf_view.py` — right toolbar |
| 397 | PDFModel has no `.open()` method — it is `.open_pdf()` | test scripts |
| 407 | focusOutEvent recursive call in text editor finalization | `view/pdf_view.py` — `_finalize_text_edit` |
| 417 | Drag clamp produces invalid rect when target is fully off-page | `model/pdf_model.py` / `view/pdf_view.py` — clamp helpers |
| 427 | Merge list reorder lost on next add/remove | `view/pdf_view.py`, `model/merge_session.py` |
| 437 | Controller activation must be deferred to `activate()` | `controller/pdf_controller.py` |
| 447 | Text index must be rebuilt on-demand after structural ops | `model/pdf_model.py`, `model/text_block.py` |
| 457 | Edit request dataclasses must stay Qt-free | `model/edit_requests.py`, `controller/pdf_controller.py`, `view/text_editing.py` |
| 467 | App-owned object identity must not rely on text-span discovery | `model/pdf_model.py`, `view/pdf_view.py`, `controller/pdf_controller.py` |
| 477 | Low-level Windows GUI injection can diverge from physical browse hits | temporary verification harnesses under `tmp/`, browse/object selection in `view/pdf_view.py` |
| 487 | Browse object drag/selection on `QGraphicsView` must normalize through the viewport | `view/pdf_view.py` |
| 497 | Object rotate handles must be hittable outside the bbox | `view/pdf_view.py` |
| 507 | Textbox move/rotate/delete must purge leftover same-id markers | `model/pdf_model.py` |
| 517 | App-owned image object removal cannot rely on `page.delete_image(xref)` | `model/pdf_model.py` |
| 527 | Native PDF image manipulation must rewrite image invocation operators, not redact page content | `model/pdf_model.py`, `model/pdf_content_ops.py` |
| 537 | Windows `QLocalServer.listen(name)` is not a reliable single-instance guard by itself | `utils/single_instance.py` |
| 547 | Surya's `DetectionPredictor` / `RecognitionPredictor` constructor signature changed | `model/tools/ocr_tool.py` |
| 557 | Fitz `Pixmap` to PIL image must strip alpha before Surya | `model/tools/ocr_tool.py` |
| 567 | PySide6 scene.clear() leaves dangling Python wrappers to deleted C++ items | `view/pdf_view.py` — object selection overlay |
| 577 | Auto-pan right-click exit can double-open the context menu | `view/pdf_view.py` |
| 585 | PyMuPDF rawdict drops span['text'] once Qt is live | `model/pdf_model.py` (text extraction), no-jump E2E gate |
| 592 | Inline editor glyphs differ in size from the rendered PDF | `view/text_editing.py` (inline text editor) |
| 599 | Single-line edits dramatically push surrounding text away | `model/pdf_model.py` — `_apply_redact_insert` pre-push probe |
| 609 | Committed text line height diverges from original PDF | `model/pdf_model.py` — `_apply_redact_insert` (call to `_build_insert_css`) |
| 619 | Editor wrap width wider than source rect causes wrapping divergence | `model/pdf_model.py` — `get_render_width_for_edit` |
| 629 | `_build_insert_css` unconditional clamp defeats explicit tight line heights | `model/pdf_model.py` — `_build_insert_css` |
| 639 | Preview-backed inline editor must keep Qt text painting suppressed | `view/text_editing.py` |
| 649 | Shared insert-path classification prevents preview/commit drift | `model/pdf_model.py`, `view/text_editing.py` |
| 659 | `editor.font` method shadowed by attribute assignment | `view/text_editing.py` — `TextEditManager.create_text_editor` |
| 669 | `PreviewRenderer.render` returned blank QImage with no rasterization | `view/text_editing.py` — `PreviewRenderer.render` |
| 679 | `_classify_insert_path` returned `"fast"` on empty `member_spans`, caller crashed | `model/pdf_model.py` — `_classify_insert_path` / `_apply_redact_insert` |
| 689 | Click-to-edit causes visible glyph-size jump (no-jump UX) | `view/text_editing.py` — `PreviewBackedInlineTextEditor`, `TextEditManager.create_text_editor` |
| 710 | `insert_htmlbox` with default `scale_low` can produce inconsistent vertical metrics across preview and commit | `view/text_editing.py` — `PreviewRenderer.render` |
| 720 | Block outlines in edit-text mode overlap with inline editor affordance | `view/pdf_view.py` — `_draw_all_block_outlines`, `create_text_editor` / `_finalize_text_edit` |
| 730 | Editor font-size combo and Qt widget font can drift after user changes size mid-edit | `view/text_editing.py` — `TextEditManager.on_edit_font_size_changed` |
| 740 | Paper size matching tie-break selects wrong size on precision edge | `src/printing/layout.py` — `match_standard_paper_size` |
| 750 | Form XObject images not discovered by `page.get_images(full=True)` | `model/pdf_content_ops.py` — `discover_native_image_invocations` |
| 760 | Form-space to page-space coordinate transform analytical solution is brittle | `model/pdf_content_ops.py` — `form_rect_to_stream_cm` |
| 770 | Float rotation angle truncated to int on object hit-test retrieval | `view/pdf_view.py` — `_hit_test_objects`, `ObjectHitInfo` |
| 780 | Character-level run assignment fails for overlapping text lines | `model/pdf_model.py` — `get_chars_in_run` |
| 790 | Context menus and dialogs stay light when QSS is window-scoped | `view/theme.py`, `view/pdf_view.py`, `controller/pdf_controller.py` |
| 797 | Ribbon tab QSS leaks onto the sidebar tab widget | `view/theme.py` |
| 804 | Printing once permanently mutated the printer's per-user defaults | `src/printing/platforms/win_driver.py`, `src/printing/print_dialog.py` |
| 811 | extra_options must be JSON-serializable (no raw bytes) | `src/printing/helper_protocol.py`, `src/printing/platforms/win_driver.py` |
| 818 | GDI ignores mid-job page-layout changes; mixed-media must be split | `src/printing/qt_bridge.py`, `src/printing/platforms/win_driver.py` |
| 825 | Windows full-DPI raster spools are huge and slow | `src/printing/platforms/win_driver.py`, `src/printing/qt_bridge.py` |
| 832 | QPrinter.setPageLayout() silently drops the page SIZE on the Windows GDI spooler | `src/printing/qt_bridge.py` |
| 839 | Auto XREF repair on open makes the document memory-backed | `model/pdf_model.py` (`open_pdf`, `_repair_doc_xref_in_memory`) |
| 846 | On-open XREF repair must not use `deflate=True` (20× cost on large files) | `model/pdf_model.py` (`_repair_doc_xref_in_memory`) |
| 853 | On-open XREF repair must NOT round-trip an encrypted document (silent password/permission loss) | `model/pdf_model.py` (`open_pdf`, `_repair_doc_xref_in_memory`) |
| 860 | PyMuPDF `doc.save()` defaults `encryption=PDF_ENCRYPT_NONE` — a plain full save *decrypts* | `model/pdf_model.py` (`_full_save_to_path`, `save_as`) |
| 869 | Reopen-after-save must re-authenticate or the live session is bricked (once encryption is preserved) | `model/pdf_model.py` (`_full_save_to_path`, `save_as`, `_reopen_doc_after_save`) |
| 878 | Undo/redo snapshots: only the *doc-level* path decrypts — page-level restores in place | `model/pdf_model.py` (`_capture_doc_snapshot`, `_restore_doc_from_snapshot`, `_restore_page_from_snapshot`) |
| 886 | On-open XREF repair peak memory is ~1.15× file size (one serialization buffer), not 2× | `model/pdf_model.py` (`_repair_doc_xref_in_memory`) |
| 895 | Search tab restore must persist completed results, not just the query | `controller/pdf_controller.py`, `view/pdf_view.py` |
| 903 | Print path must not double-stamp watermark overlays | `model/tools/watermark_tool.py`, `controller/pdf_controller.py`, `src/printing/subprocess_runner.py` |
| 911 | OCR workers must read from a snapshot, not the live doc | `controller/pdf_controller.py`, `model/tools/ocr_tool.py` |
| 919 | Cooperative OCR cancellation: per-page only | controller/pdf_controller.py _OcrWorker |
| 926 | Adaptive toolbar preset must use measured width, not window state | `view/pdf_view.py` — `_update_toolbar_style` |
| 933 | Toolbar preset stale after fullscreen or theme change | `view/pdf_view.py` — `_update_toolbar_style`, `exit_fullscreen_ui`, `apply_theme` |
| 940 | Qt QSS has no box-shadow or CSS transitions | `view/theme.py`, `view/pdf_view.py` |
| 947 | QColor() cannot parse `rgba(r,g,b,a)` float-alpha strings | `view/theme.py` — `_parse_qcolor` |
| 954 | Focus rings must be colour-only to avoid layout shift | `view/theme.py` — `build_qss` |
| 961 | Free-function extraction silently bypasses method monkeypatching | model/pdf_text_edit.py, model/pdf_object_ops.py (god-module decomposition seams) |
| 968 | Helper-class extraction: getattr(self,…) and staticmethods escape the self.→self._view transform | view/object_selection.py (R3.6 view seam); applies to any PDFView→manager extraction |
| 975 | Undo byte-budget must dedup by content, not id() | model/edit_commands.py — `CommandManager._unique_byte_total` / `_dedup_top_snapshot_pair` / `_trim_undo_stack_if_needed` |
| 982 | OCR invisible text changes doc.tobytes() without bumping render_revision | controller/pdf_controller.py (`capture_worker_snapshot_bytes` cache) + controller/ocr_coordinator.py (`_on_ocr_page_done`) |
| 989 | Thumbnail threading: render off snapshot bytes, never the live doc — and watermarks vanish | controller/thumbnail_coordinator.py (R4.3 hybrid async thumbnails) |
| 996 | Overlay raster caching: only watermarks are overlays, and the cache key must capture base content (R4.1 design-note) | model/tools/manager.py (`render_page_pixmap` overlay branch), model/tools/watermark_tool.py, controller `_render_revision`/`_render_cache` |
| 1003 | Optimize-copy of an encrypted PDF must re-apply the password, or it ships unprotected | model/pdf_optimizer.py (`save_optimized_copy` / `reapply_source_encryption`, R5.5) |
| 1010 | Print path wrote a fully decrypted PDF to disk; keep the temp encrypted + pass the password out-of-band | controller/print_coordinator.py + src/printing/subprocess_runner.py + src/printing/helper_main.py (R5.1) |
| 1017 | `Path.write_text` on Windows rewrites LF→CRLF — don't use it to "revert" a tracked file | tooling / any transient edit-then-restore of a source file on Windows |
| 1024 | `verify_no_jump.py` full-suite `--ignore` lines go stale — re-audit on every gate change | tooling / no-jump completion gate (R6.2) |
| 1033 | Object-ops (move/rotate/delete) bypassed GC → unbounded growth + deleted-data recovery | `model/pdf_object_ops.py` (R6-01; reopened R3.4) |
| 1042 | Delete confidentiality must fail closed, not swallow the GC error | `model/pdf_object_ops.py` `_purge_deleted_content` (Codex F4) |
| 1051 | Optimize-copy must bind to its source session, not live `model.doc` | `model/pdf_optimizer.py`, `controller/pdf_controller.py` (R5-03; Codex F1/F2) |
| 1060 | Re-encryption must preserve the auth role and never publish plaintext at the output | `model/pdf_optimizer.py` `reapply_source_encryption` / `save_optimized_copy` (R5-02, R5-04) |
| 1069 | Async thumbnail identity must include a global token, session, and generation | `controller/thumbnail_coordinator.py`, `controller/pdf_controller.py` (R4-01…R4-04; M3.6 foreground priority) |
| 1078 | Completed print runner retained its password until the view was destroyed (R5-05) | `src/printing/subprocess_runner.py` |
| 1087 | A "fail safe" that refuses to act can strand the object it was protecting | `model/pdf_object_ops.py` (`_delete_object_impl` image branch), and any resolve-then-act path |
| 1099 | Rolling back a transaction that changed nothing closes the live `fitz.Document` | `model/pdf_object_ops.py` (`delete_objects_atomic`), `model/pdf_model.py` (`_restore_doc_from_snapshot`) |
| 1109 | The print path wrote two plaintext temps, and `capture_print_snapshot_bytes` is always decrypted | `controller/print_coordinator.py`, `src/printing/*` (R5-01) |
| 1121 | XObject identity requires both the resource binding and the placement | `model/pdf_object_ops.py` app-image resolution and resource pruning |
| 1131 | `QProcess.FailedToStart` has no matching `finished` signal | `src/printing/subprocess_runner.py` |
| 1141 | PDF font identity must be keyed per-xref, never per-basefont | font handling for the text-commit engine design (`plans/archive/2026-07-14-acrobat-parity-text-commit-engine.md`); any code matching spans to fonts |
| 1151 | A quality flag is not observable until the render callback yields | `controller/pdf_controller.py`, `controller/page_render_coordinator.py`, complex-vector continuous rendering |
| 1161 | A growing thumbnail icon box does not upscale its source pixmap | thumbnail rendering and layout (`controller/thumbnail_coordinator.py`, `model/pdf_model.py`, `view/pdf_view.py`) |
| 1171 | Editable combo validation must distinguish draft text from committed values | `view/pdf_view.py`, `view/text_editing.py` — font-size control |
| 1181 | Document snapshots must restore blank-placeholder state too | `model/pdf_model.py`, `model/edit_commands.py` |
| 1191 | A local pre-commit hook is not durable across clones/worktrees -- pair it with a CI gate | `scripts/hooks/` (device-identity guard) |
| 1200 | Normalized PDF token serialization cannot prove lossless text patching | text-commit design; `model/pdf_content_ops.py` |
| 1209 | `Tj`/`TJ` edits must preserve consumed text advance, not just surrounding operators | text-commit design; future `model/text_commit/replay.py` and `patch.py` |
| 1218 | PyMuPDF PDF generation is not byte-deterministic | `scripts/build_fidelity_corpus.py` (fidelity corpus generator) |
| 1225 | PyMuPDF `insert_text` vs TextWriter produce fundamentally different font structures | `scripts/build_fidelity_corpus.py`, `model/text_commit/font_registry.py` (future) |
| 1232 | PyMuPDF merges close `insert_text` calls into a single text block | `scripts/build_fidelity_corpus.py`, test fixtures |
| 1239 | PyMuPDF `Document.get_new_xref()` not `new_xref()` | `scripts/build_fidelity_corpus.py` (direct PDF object construction) |
| 1248 | `fitz.Font(<unknown name>)` raises `FzErrorArgument`, not RuntimeError — and known names may silently alias | `model/text_commit/fonts.py` |
| 1257 | Block-manager runs are word-level: one show op maps to several member spans | `model/pdf_text_edit.py` (V2 engine target derivation); `model/text_block_parsing.py` |
| 1266 | Dropping the last Python reference to an unparented cross-thread QObject is an access violation | PySide6 threading; `controller/text_commit_coordinator.py` |
| 1275 | `insert_pdf` strips the SOURCE page's annotation `/P` key — even on whole-document copies | PyMuPDF; `model/pdf_model.py` undo snapshots |
| 1284 | `insert_pdf` renumbers xrefs — unusable for xref-identical scratch copies | PyMuPDF; `model/text_commit` scratch-first verification |
| 1291 | Pixel-uniformity occlusion checks need edge erosion | model/text_commit/verify.py (Tier-1 spike: verify_tier1_strategy / _region_is_uniform) |
| 1298 | A "graphics-state bleed" ink-tint check must not sample a covering shape's own fill color | model/text_commit/verify.py (Tier-1 spike: verify_tier1_strategy) |
| 1305 | OCG visibility only takes effect after a tobytes()+reopen round trip — and only on a *second* round trip after set_layer | model/text_commit/verify.py (`_ocg_membership_status`) |
| 1312 | A wrong extracted string can hide as a *similarity* problem rather than a visible failure | model/pdf_text_edit.py (`SequenceMatcher` block/page reconciliation) |
| 1319 | `TARGET_IN_FORM_XOBJECT` must be target-scoped — page-scoped labeling mislabels almost every miss on real corpora | model/text_commit/inspect.py (`bind_source_text`) |
| 1326 | Calling `bind_source_text` per target re-replays the whole page — prohibitively slow for multi-target sampling | model/text_commit (measurement/tooling) |
| 1333 | plan -> patch -> verify -> plan runtime import cycle | `model/text_commit` |
| 1343 | mypy loses None-narrowing for a dataclass field re-accessed in a different function | `model/text_commit/plan.py` |
| 1353 | Widening V0c's non-target-span-origin comparison to verify_bbox would false-reject every honest growth commit | `model/text_commit/verify.py` |
| 1363 | Preview verification must capture pre-patch state and reuse the session scratch | `model/text_commit/preview.py`, `model/text_commit/verify.py` |
| 1385 | High-fidelity stale undo must refuse, not snapshot-restore | `model/edit_commands.py` (`EditTextCommand.undo`) |
| 1395 | A reference sample taken inside the region it is proving is self-referential — the load-bearing rule is ink visibility | `model/text_commit/verify.py` (`prove_growth_region_blank`) |
| 1405 | `sh` inside a Form XObject is invisible to every page-level ink reader — a mechanism blocklist only refuses the mechanisms it enumerates | `model/text_commit/verify.py` (growth occupancy gates) |
| 1415 | `get_text("dict"/"rawdict")` geometry is UNROTATED page space — comparing it against a visual-space bbox passes on every unrotated page and is wrong on every `/Rotate` page | `model/text_commit/verify.py` (V0c/V0d), `model/pdf_text_edit.py` (target derivation) |
| 1425 | A certificate that reads its evidence from the post-patch document proves nothing | `model/text_commit/verify.py` (V0e), `model/text_commit/preview.py` |
| 1435 | `TJ` kern advances are materialized as synthesized spaces in dict extraction — verbatim dict text is not the source string | `model/pdf_text_edit.py` (`_dict_line_for_runs`) |
| 1445 | `lex_content_stream` materialized the full token list — a dense page stream is an in-app OOM | `model/text_commit` (pdf_lexer, replay) |
| 1453 | A GUI notice keyed only on outcome status fires under the shipped default too — gate on the fallback chain shape, not just the status enum | `controller/pdf_controller.py` (Task 12 P0-C degrade visibility) |
| 1461 | A per-command flag reset at only one entry point leaks into sibling commit paths | `controller/pdf_controller.py` (Task 12 P0-C degrade visibility) |
| 1469 | Redo re-running the full commit pipeline must NOT re-fire a one-shot GUI notice | `controller/pdf_controller.py` / `model/edit_commands.py` (Task 12 P0-C degrade visibility) |
| 1476 | A two-pass preflight-then-commit consent design can't see a commit-stage-only failure in time | `model/pdf_text_edit.py` (Task 12 P0-C phase 2 consent flow — design-time finding, not a shipped bug) |
| 1484 | A "was this command ever confirmed" flag must check what actually happened, not just that execute() succeeded | `model/edit_commands.py` (Task 12 P0-C phase 2 — adversarial verification finding, high severity) |
| 1492 | A "did the signal emit" outcome is not "did the edit commit" — the View's success toast must pull the real result | `view/pdf_view.py` / `controller/pdf_controller.py` (Task 12 P0-C phase 2 — post-review finding, promoted to a merge blocker) |
| 1500 | A "reset at entry" claim is only true if the reset actually runs before every early-return guard | `controller/pdf_controller.py` (Task 12 P0-C phase 2 toast fix — adversarial verification finding, high + medium) |
| 1508 | A "default text state" percentage is only as good as its condition list | Task 12 coverage evidence (`scripts/measure_type0_funnel.py` vs the 2026-08-12 campaign numbers) |
| 1516 | tracemalloc-wrapped timing windows and iterated-build peaks corrupt benchmark numbers two different ways | measurement harnesses (`scripts/benchmark_*`), tracemalloc + timing interaction |
| 1523 | sys.getsizeof on a slotless dataclass misses the per-instance __dict__ that dominates its memory | memory accounting (`_deep_size`-style recursive sizeof), dataclass instances |
| 1530 | Provenance fields on compared dataclasses silently break equality pins | `model/text_commit/replay.py` (`PageReplay`), frozen-dataclass contracts generally |
| 1537 | PyMuPDF get_pixmap/get_text each build a private DisplayList/TextPage per call | `model/text_commit/verify.py` / `preview.py` render pipeline, any PyMuPDF perf work |
| 1544 | Untyped ctypes windll call silently truncates GetCurrentProcess's pseudo-handle | Windows harness/instrumentation code using ctypes (`GetProcessMemoryInfo` etc.) |
| 1551 | PyMuPDF's DisplayList and TextPage convenience builders use different rotation conventions | PyMuPDF page interpretation, rotated pages |
| 1558 | Composing derotation onto a DisplayList is not raster-byte stable | PyMuPDF raster reuse, `/Rotate`, `/UserUnit`, and CropBox handling |
| 1565 | DisplayList.run is unusable through the PyMuPDF 1.27.1 Python wrapper for clipped stext reuse | PyMuPDF low-level devices |
| 1572 | MEDIABOX_CLIP is not invariant under a quarter-turn CTM | clipped stext extraction on rotated pages |
| 1579 | Rawdict Python object construction can dominate after interpretation reuse | dense-page text verification performance |
| 1586 | A PageInterpretation must not outlive the content-stream mutation window that created it | `PlanPreviewRenderer`, scratch apply/revert lifecycle |
| 1593 | Process-global PyMuPDF rendering switches belong in every reusable baseline key | renderer caches, `fitz.TOOLS` |
| 1600 | Building a TextPage can make inherited rotation explicit | PyMuPDF inherited page attributes, document serialization |
| 1607 | Diagnostic funnels must include page-level production refusals in eligibility | `scripts/measure_type0_funnel.py`, `model/text_commit/inspect.py` |
| 1614 | Same-face proofs must not succeed over an empty glyph witness set | `scripts/audit_same_face.py` |
| 1621 | CMap result caps do not bound repeated range-expansion work | `scripts/measure_type0_funnel.py` |
| 1628 | TTC face multiplicity does not imply distinct glyph programs | `scripts/audit_same_face.py` |
| 1635 | Composite closure includes empty embedded component glyphs | `scripts/audit_same_face.py` |
| 1642 | Shared glyph tables alone do not prove identical rendering programs | `scripts/audit_same_face.py` |
| 1649 | Shared-content diagnostics need a fail-closed inverse index | `scripts/measure_type0_funnel.py`, `model/text_commit/inspect.py` |
| 1656 | FontFile2 rewrites can remain invisible to the live MuPDF font cache | `scripts/probe_type0_mutation_premises.py`, future Type0 augmentation |
| 1663 | `xref_set_key` array paths are not descendant-dictionary mutation | `model/text_commit/cid_fonts.py`, future Type0 augmentation |
| 1670 | MuPDF readback normalization is wider than the PDF-value serializer contract | `model/text_commit/cid_fonts.py` |
| 1677 | Restore stream bytes before restoring the stream dictionary | `scripts/probe_type0_mutation_premises.py`; **now enforced in `model/`** — `model/text_commit/inspect.py` (`restore_stream_storage`) |
| 1684 | `fitz.Font(fontbuffer=...)` returns the head bbox for every glyph | PyMuPDF font wrappers, glyph geometry |
| 1691 | Trace items with `gid = -1` are ToUnicode continuation items | texttrace / `fz_text_span` items |
| 1698 | `get_bboxlog(layers=True)` and `span['font']` carry document identity | census privacy (§10 data policy) |
| 1705 | PyMuPDF's bbox device is a Python callback per drawing op | `scripts/painter_evidence.py:run_bboxlog` (P4-B2 spike), `fitz.JM_new_bbox_device` |
| 1712 | One font unit is not below the gate's 0.05 pt overlap epsilon | `model/text_commit/glyph_boxes.py`, `model/text_commit/plan.py` overlap epsilon |
| 1719 | A box re-derived in a different coordinate space cannot stand in for the original in an overlap test | `scripts/measure_p4b2_shadow_census.py` production-arm re-validation |
| 1726 | A cached per-page bundle fetched from two call sites double-counts its own page-level counters | `scripts/measure_p4b2_shadow_census.py::ShadowCensus._page_evidence` |
| 1733 | get_texttrace()'s linewidth is never the document pen | PyMuPDF `Page.get_texttrace()`; `model/text_commit/replay.py` (ShowOp recording) |
| 1747 | Synthetic bold is a second painter, and the span's bold flag is not set for it | `model/pdf_text_edit.py` legacy redact-and-reinsert; any bold detection over `get_text("dict")` |
| 1755 | A rotation exemption gated at one of two rule sites is no exemption at all | `model/text_block_parsing.py` — `_build_paragraphs` paragraph splitting |
| 1772 | The operator gate masks every gate behind it — a funnel that reports one code is not a funnel | `scripts/measure_tier_funnel.py` (measurement instrument) |
| 1782 | A literal-string bare EOL is one 0x0A, not the raw bytes | `model/text_commit/pdf_lexer.py::decode_literal_string` |
| 1792 | An audit that mirrors a gate goes stale the day the gate moves | `scripts/audit_tier_coverage.py::_classify_show` (measurement instrument) |
| 1803 | Content-stream graphics state scoping requires tracking q/Q pairs, not byte order | Plan design evidence collection (T16-4 E8 evidence re-run) |
| 1813 | Pixel-rendering probes have ±1 pixel quantization on stroke-join metrics | Geometry probes using zoom-level pixel rasterization (T16-4 E6 evidence re-run) |
| 1823 | Content-stream token scanning must skip whitespace between operands and operators | Hand-rolled PDF content-stream parsers using `lex_content_stream` |
| 1832 | Two stroke bounds at two sites — never unify them | `model/text_commit/plan.py` (`target_bbox_page`/V0d halo vs. `target_core`/duplicate-painter gate) |
| 1839 | A leading TJ kern displaces the ink from origin_user | `model/text_commit/plan.py::_tj_inner_item_span` (`tier0_show_gate`) |
| 1846 | A conservative stroke factor below 1.0 is geometrically impossible; an undefined join is a miter | `model/text_commit/plan.py::_stroke_outset_visual`, `_prove_stroke_pen` (T16-4X S1 review H2) |
| 1853 | page_fingerprint must cover every resource an admission reads | `model/text_commit/inspect.py::page_fingerprint` (T16-4X S1 review M1) |
| 1860 | A stroked TWIN needs its own core outset | `model/text_commit/plan.py::duplicate_source_painter_detail` (T16-4X S1 review M2) |
| 1867 | A Tier 1 whole-operator transplant of a TJ array silently deletes its trailing kern | `model/text_commit/plan.py` (Tier 1 render-mode/TJ fence inside `_build_tier1`) |
| 1875 | HVAC scalar extracted font sizes do not reconstruct its text transform | PDF appearance experiments; rotated Identity-H text with horizontal scaling. |
| 1882 | CAD outlined lettering has no reusable font and can vary lineJoin per stroke | Bounded PDF vector-glyph appearance experiments. |
| 1889 | A snapshot comparison that reads only decoded stream bytes cannot see a changed stream dictionary | `model/text_commit/inspect.py` (`read_page_streams`, `capture_stream_storage`), `model/tools/manager.py` (`_ProtectedPageGuard`) |
| 1896 | A Tier 1 splice is a whole operator, a token only names a candidate, and CID text needs a font registry to bind | `model/text_commit/patch.py`, `model/text_commit/plan.py` (`_build_tier1`), `model/text_commit/engine.py` (`cached_candidate_identity_failure`), `model/text_commit/inspect.py` (`bind_source_text`) |
| 1903 | Redo must dispatch on what the first execute committed, and the after-snapshot must be page-level and strict | `model/edit_commands.py` (`EditTextCommand.execute`, `_redo`, `_capture_after_snapshot`) |
| 1910 | Consent must be an explicit argument of this call; a missing callback or missing UI must mean "no" | `model/pdf_text_edit.py` (`edit_text`), `controller/pdf_controller.py` (`_confirm_legacy_fallback`, `_fallback_consent_callback`, cross-page move) |
| 1917 | Finalize must emit while the editor still exists, pull the controller's real result, and re-arm the preview after a refusal | `view/text_editing.py` (`finalize_text_edit_impl`, `_not_applied`, `_teardown_editor`), `controller/pdf_controller.py` (`edit_text`), `view/pdf_view.py` (`display_page`, `_detach_text_editor_before_scene_clear`) |
| 1924 | Switching the active document session before finalize commits the edit into the wrong document, and a plan token cannot tell byte-identical copies apart | `view/pdf_view.py` (`finalize_text_edit_before_session_change`), `controller/pdf_controller.py` (`_refuse_foreign_session`), `view/text_editing.py` (session stamp) |
| 1931 | An in-flight async result is fresh only if its generation matches, so every input that changes the preview must bump it at a chokepoint | `view/text_editing.py` (`PreviewBackedInlineTextEditor`: `configure_render_context`, `_schedule_preview`, `invalidate_plan_preview`, `apply_plan_preview`, `set_plan_preview_state`) |
| 1938 | A preview-side `no_change` gate hides style and position overrides, so the view must rewrite the reason the way the commit side does | `model/text_commit/plan.py` (gate order), `view/text_edit_reasons.py` (`effective_rejection_reason`), `view/text_editing.py` (`current_rejection_reason`) |
| 1945 | Whether a finalize clears the scene depends on the branch actually taken, not on the caller | `view/pdf_view.py` (`display_page`, `initialize_continuous_placeholders`, `reset_document_view`), finalize reasons in `view/text_editing.py` |
| 1952 | Shared panel state must be re-synced at teardown, not only while a live editor exists | `view/pdf_view.py` (`_sync_text_property_panel_state`, `_sync_text_apply_enabled`, `_sync_text_refusal_state`), `view/text_editing.py` (`_teardown_editor`) |
| 1959 | Hiding, disabling or clicking a disabled focused button hands focus to a ClickFocus ancestor and triggers a FOCUS_OUTSIDE finalize; an editor in a proxy needs the view focused first | `view/pdf_view.py` (`text_card`, `_on_text_rebuild_clicked`, focus guard), `view/text_editing.py` (`_not_applied`) |
| 1966 | Normalize an injected settings DTO at one chokepoint, and dataclasses.replace carries the already-resolved derived field | `model/pdf_model.py` (`text_commit_settings` property setter), `model/text_commit/dto.py` (`TextCommitSettings.__post_init__`) |
| 1973 | Flipping a default exposes every side effect that depended on the old default | `view/pdf_view.py` (`_draw_all_block_outlines`, `text_target_mode_combo`, `_on_current_page_switched`), shipped-default flip (critique step 12) |
| 1980 | Fullscreen reaches finalize through set_mode("browse"), a view action that borrows a mode switch and therefore discards | `controller/pdf_controller.py` (`enter_fullscreen`), `view/pdf_view.py` (`set_mode`, `release_text_editor_for_fullscreen`) |
| 1987 | Dead end: nulling the objects a command created at undo time is unsafe (PyMuPDF `InsertedImages` cache) | `model/page_snapshot.py` (`restore_page_graph`), `model/pdf_object_ops.py` (`insert_image` use), save-time pruning design |
| 1996 | A census shape or font bucket read as a case pool, because the two counters have no per-show join | `scripts/census_show_shapes.py::census` and the round-8 candidate selection (`plans/grok-briefs/brief-v12.md` section 3.9) |
| 2003 | Rederive re-quarantines two negative controls after G1′: a refusal reason changed, not an outcome | `scripts/evidence_rederive.py` (`reason` divergence → `remeasure`), slice I1 churn A |
| 2010 | A hint that passes `prepare_plan` can still be unlocatable by the Grok runner | `plans/grok-briefs/` (hints in §3.10-§3.13), `scripts/screen_round_candidates.py`, brief authoring |
| 2017 | A listed F30 file that MuPDF repairs on open ends as a runner error, not a case | `scripts/screen_round_candidates.py`, the brief hint re-check, the Grok runner's M2 save |
| 2024 | Idle compaction never fires below 200k context; the cold cache then costs a full re-read | Claude Code session hygiene (`scripts/hooks/cold_cache_gate.py`, 2026-11-04 retro) |
| 2032 | Windows 11 keeps the .pdf default in UserChoiceLatest | `scripts/windows_file_association.ps1` (`Get-PdfDefaultProgId`) |
| 2040 | Saving a dirty document costs seconds in native garbage collection | save/save-as latency (`PDFModel._atomic_full_save`, `_detach_live_doc_from_source_file`). |
| 2048 | Clip-limited rasters differ from full-page crops on dense vector pages | tile/clip rendering experiments (M5). |
| 2056 | Security parsing bounds do not transfer between adjacent PDF paths | ToUnicode, FreeText, references and content-stream numbers (F1/F24, F12, CF8/CF9). |
| 2064 | PDF optimization must preserve encryption before the final output exists | Optimizer image decode and encrypted output (F3, F8, F11). |
| 2072 | Qt and HTML presentation must not interpret PDF-controlled strings as markup | Font-family markup and Qt messages (F14, CF6). |
| 2080 | Shell lookup, password echo and thumbnail sizing need explicit defaults | File reveal, password entry and thumbnails (F2, F7, CF11). |
| 2088 | Deleted and replaced content needs save-policy state beyond the dirty flag | Signed detection, annotation identity and persistence (F16, CF5, CF17). |
| 2096 | A vector-scan child that outgrows its job memory cap answers resource_limited, which the coordinator shows as TOO_LARGE |  |
| 2103 | QTest.qWait holds the GIL, so a QThread worker in a driver or test runs about 300x slower |  |
| 2110 | A printed ExtGState /LC 1 can be a PDF real | Vector stroke selection and ExtGState resolution. |
| 2122 | `insert_pdf` mutates its SOURCE (strips widget `/P`, dirties it); a serialization without `no_new_id` rewrites the source's trailer `/ID` |  |
| 2129 | A decrypting read (`encryption=NONE`) of an authenticated encrypted live handle rewrites its `/ID` and breaks its next KEEP save (B7 drafts 1b) |  |
| 2136 | `xref_object` / `xref_get_key` raise on a slot a sparse xref table does not list; the serializer raises on an unloadable object (B7 drafts 2) |  |
| 2143 | A byte regex over a re-serialized snapshot is the wrong exclusivity test for an in-place stream write (B7 drafts 2, D16) |  |
| 2150 | `/Resources null` inherits in MuPDF: a page-tree walk that tests key presence stops too early (B7 drafts 2 review r2) |  |
| 2157 | A full `garbage=0` copy is not object-identical: indirect `/Length` becomes direct and unknown trailer keys vanish (B7 drafts 3) |  |
| 2164 | Snapshot dedup that shares equal bytes loses a boundary's bookkeeping once bytes are frozen (`no_new_id=1`) (B7 drafts 3) |  |
| 2171 | A render-process source keyed by the render revision serves a newer revision under the older key (B7 drafts 4a, D17) |  |
| 2178 | A reply dropped because only its source went stale stalls the render batch and the thumbnail pass (B7 drafts 4a, D29) |  |
| 2185 | A retry of the window release could not repair an earlier registry pop (B7 drafts 4b, D30) |  |
| 2192 | A scene rebuild drops the vector highlight while the model selection stays live (B7 drafts 5, D32) |  |
| 2199 | Undo of a vector delete published bytes nobody checked, and a raise mid-restore split document and history (B7 drafts 6a, D34) |  |
| 2206 | Undo/Redo keys deferred during a pumped step replay after it, and a 0 ms timer does not stop them (B7 drafts 6a, D34) |  |
| 2213 | Tests wrote the user's real QSettings store (recent files) on Windows | Test isolation, `utils/preferences.py` store factories, `test_scripts/conftest.py` |
| 2223 | Serializing the open document rewrites its object-stream xref entries, so a file proof read afterwards reads the wrong bytes (B7 drafts 6c, D40) |  |
| 2231 | A MuPDF write retypes integral reals, so an untouched /LC or /LJ renders differently after Save, delete or undo (B7 drafts 6c, D41) |  |
| 2238 | A background PyMuPDF loop freezes the GUI thread unless it pauses, and a growing `QListWidget` re-measures every row |  |
| 2245 | MuPDF writes an encrypted file with the wrong method when `/StmF` and `/StrF` differ, or a stream has `/Crypt` (2026-12-27) |  |
