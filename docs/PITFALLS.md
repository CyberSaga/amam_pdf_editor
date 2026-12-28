# PITFALLS.md — Known Failure Modes

> Add entries here whenever a non-obvious bug is fixed. Format:
> `## <short title>` / Area / Symptom / Cause / Fix / File

> Note: Entries already guarded by named regression tests were pruned on 2026-12-05 (preserved in git history); only untested/irreducible pitfalls remain here.

## A finished QThread deleted before its owner heard `finished`

- Symptom: closing a window raised `Internal C++ object (PySide6.QtCore.QThread) already deleted` in `PageRenderCoordinator._cancel_active`, once in a full suite run and never alone.
- Cause: `WorkerRegistry` sweeps on any start and on every quit poll. A sweep could see the exited thread while its `finished` calls were still queued and queued the deletion at once. `QTest.qWait` delivers `DeferredDelete` ahead of queued calls, so the thread died first: `sender()` was gone, lambdas connected to it were dropped, and the owner kept a dead wrapper with its slot taken. A plain event loop keeps the order (0 of 100 tries).
- Fix: the registry requests the deletion through its own queued call, posted after `wait(0)` succeeded and therefore behind every `finished` call. Do not guard the owners with `isValid`: that hides the error and leaves the slot taken. Test: `test_worker_finish_before_delete.py`.

## A dialog that is already hidden may still be inside its `exec()`
- Area: work that waits for "no modal is up" (`PDFController._run_when_session_activation_allowed`)
- Symptom: Save As wrote the forwarded file's pages into the name the user chose for the open file; only on a loaded machine (Ubuntu CI, WSL; found 2026-12-28).
- Cause: `accept()` hides the dialog, then the nested loop still runs the timers due in the same pass. "No visible modal" is true there, but the caller of `exec()` has not resumed.
- Fix: remember that a modal was seen (on arrival or in a drain) and wait one more timer turn after it is gone.
- File: `controller/pdf_controller.py`, `test_scripts/test_m3_forwarded_cli_focus.py`

## Deduplicating history boundaries: RAM compares bytes, FILE compares hash, a mixed pair never dedups
- Area: B7 drafts 6b storage ladder (D45); `CommandManager._dedup_top_snapshot_pair`
- Symptom: dedup re-pointed a command's before-image at a FILE revision held by its neighbour, and the plain (non-vector) command's undo then raised `TypeError` (reviewer reproduced, D45); the other direction would point a spilled boundary back at a RAM one and undo the spill (design 2.7).
- Cause: dedup makes `curr._before_bytes` the same object as `prev._after_bytes` when they are equal. A non-vector `SnapshotCommand` restores through `fitz.open("pdf", bytes)` and cannot open a FILE revision; a FILE boundary aliased to a RAM neighbour keeps that RAM alive.
- Fix: the direction rule. Two RAM sides compare the bytes directly (a memcmp: 1.8 ms vs 46.5 ms for two BLAKE2b passes at 25 MiB, measured 12-19, D45); two non-RAM sides compare `(revision_size, revision_hash)`; a RAM/FILE pair is never deduplicated. In every case `_snapshot_metadata` must be equal too. Pinned by `test_stored_revision.py::test_dedup_direction_rule_ram_bytes_file_hash_mixed_never`.
- File: `model/edit_commands.py`

## MuPDF disk errors are `FzErrorSystem`, not `OSError`, and a failed remove replaces the fwrite text
- Area: writes of private files (`doc_bytes.save_private`, the FILE rung, design 2.8, probe P-2)
- Symptom: `except OSError` around `Document.save` does not catch a failed write; matching "No space left on device" or "cannot fwrite" in the message misses it too.
- Cause: MuPDF raises `fitz.mupdf.FzErrorSystem` (neither `OSError` nor `RuntimeError`). After a failed write it removes the partial file, and when that remove fails its message ("code=2: cannot remove file '<path>': Invalid argument", P-2 12-09) REPLACES the original "cannot fwrite: ..." / "cannot fclose: ..." text. `FzErrorSystem` is also MuPDF's native allocation failure ("realloc (N bytes) failed", P-1), so the class alone decides nothing.
- Fix: ask `doc_bytes.is_out_of_memory` first, then `doc_bytes.is_storage_failure` (`OSError` except ENOMEM, or `FzErrorSystem` whose text names a file operation, including "cannot remove file"), and only around a write of the caller's own private path (`commit._writing`). A read of our own file is `doc_bytes.PrivateSourceReadError` (not an `OSError`), never the disk refusal. Open: the real full-disk text is not measured (P-2 owed), and `f?seek` also matches MuPDF's input-side "cannot seek" (D46 d). Pinned in `test_vector_storage_primitives.py`.
- File: `model/doc_bytes.py`, `model/vector_paths/commit.py`

## Wrapping `fitz.Document.save` breaks the /PageMode prelude install
- Area: test harnesses and guards that replace PyMuPDF methods (`scripts/pytest_write_guard.py`)
- Symptom: wrapping `Document.save` broke `doc_bytes.install_page_mode_preserving_prelude` (doc-mutation-gate plan, item 3; the failure text was not kept).
- Cause: the install (and `test_catalog_page_mode.py`) reach the prelude through `fitz.Document.save.__globals__` (`save` looks `JM_embedded_clean` up as a module global at call time). A wrapper's `__globals__` is the wrapper module's namespace, not PyMuPDF's: the install finds no `JM_embedded_clean` there, logs "not found", returns `False` and leaves the stock prelude (and its `/PageMode /UseAttachments` write) live; `test_catalog_page_mode.py` indexes the same namespace.
- Fix: never wrap `Document.save`. `save` / `saveIncr` / `ez_save` are deliberately not in the write guard's `MUTATORS` (a serialization is a read; the purity matrix in `test_live_handle_isolation.py` owns it); a test double of the FILE rung's write replaces `doc_bytes._save_to_path`.
- File: `model/doc_bytes.py`, `scripts/pytest_write_guard.py`

## Under the write guard, a PyMuPDF method's `__code__` is the guard's: use `inspect.unwrap`
- Area: tests that read PyMuPDF's own source through a method (`test_exact_object_text.py::test_the_guarded_methods_are_every_pymupdf_caller_of_xref_set_key`)
- Symptom: `fitz.Document.xref_set_key.__code__.co_filename` names `scripts/pytest_write_guard.py`, not PyMuPDF's module, so a test that parses that file parses the guard.
- Cause: the guard replaces every listed mutator for the whole test process with a `functools.wraps` wrapper (installed at `pytest_configure`).
- Fix: `inspect.unwrap(fitz.Document.xref_set_key)` first (`functools.wraps` sets `__wrapped__`), as the test does since 8d5750f4.
- File: `test_scripts/test_exact_object_text.py`, `scripts/pytest_write_guard.py`

## `content_textpage` dirties the live handle on a rotated page
- Area: text reads (`model/page_content_text.py` `content_textpage`, reached by `ensure_page_index_built`, `get_text_selection_lines`, `get_char_context_at_point` and the view's prewarm; `text_commit/interpretation.py` `interpret_page` has the same pattern)
- Symptom: after a pure read of a page whose `/Rotate` is not 0, `doc.is_dirty` flips False -> True; the page object's text is identical (doc-mutation-gate plan 9.1, reproduced).
- Cause: it calls `page.set_rotation(0)` and back on the LIVE page to run the contents unrotated. PyMuPDF's own readers do the same inside the library (`Page.get_textpage`, so `get_text` / `search_for`, and `get_texttrace`, `get_cdrawings`, `get_bboxlog`, `find_tables`).
- Worse than dirty (D62, measured 1.27.1): the page object comes back CHANGED when `/Rotate` was inherited (an own entry appears), indirect, or not one of 0/90/180/270 (-90, 450). Between two pumps of a vector delete that is a write to the published handle under the comparison: the delete was refused as `VECTOR_COMMIT_REJECTED`. `PDFModel.ensure_page_index_built` therefore puts off a rotated page while `write_gate.drafting`, and the write guard reports any such read made by production code inside an unpublished vector transaction.
- Fix: the text read itself is not fixed (text-fidelity scope; TODOS). The write guard lists both sites in `_KNOWN_UNGATED_SITES`; pinned by `test_write_guard.py::test_a_read_that_writes_the_live_handle_is_a_finding_and_flips_is_dirty`. Do not read `doc.is_dirty` as "unsaved changes"; the purity matrix's fixtures have no rotated page, so it does not see this.
- File: `model/page_content_text.py`, `scripts/pytest_write_guard.py`

## A spilled redo replaces the stack command with a clone
- Area: B7 drafts 6b spill before eviction (D50); `CommandManager.prepare_step(spill=)`, `_spill_top_if_over_budget(clone=True)`
- Symptom: after a redo that spilled (its history went over the byte budget and the FILE write succeeded), `manager._undo_stack[-1] is cmd` is False: the stack holds a `copy.copy` clone with FILE revisions (and the saved marker moved to the clone when it was that command), while `on_published(cmd)` and `PreparedHistoryStep.command` carry the live (original) command.
- Cause: `prepare_step` may never change a command a live stack holds (B-2): writing FILE revisions into the popped command in place would change the live `_redo_stack[-1]`, and a refused step's `finally` would then retire the files that live command names.
- Fix: by design. Code after a redo must not assume the command passed to `on_published` is the object on the undo stack (D50 (7): no identity reader in `model/` or `controller/` today). Pinned by `test_vector_spill_before_eviction.py::test_a_spilled_redo_refused_at_admission_leaves_the_live_command_and_then_works` and `test_a_spilled_redo_back_to_the_saved_state_reads_clean`.
- File: `model/edit_commands.py`, `model/vector_paths/history.py`

## close() only hides a PDFView; an application event filter makes every hidden one cost per event
- Area: test harnesses that launch `main.run` / build a `PDFView`; A6.5 interaction epoch
- Symptom: each test of a Qt file slower than the one before (12-09: `test_text_commit_finalize_policy.py` 2 s -> 50 s per test, 282 s -> 2,170 s per file) with no failure anywhere.
- Cause: views are not WA_DeleteOnClose and something keeps every closed one alive; A6.5 installed an application-level event filter per view in `__init__` and never removed it, so every later event of the process ran through every leaked view's filter (WSL: 3.7 k -> 318 k filter calls per launch over ten launches).
- Fix: the view arms the filter only while shown (`_arm_interaction_epoch_filter`: showEvent / accepted close); harnesses destroy their view (`qt_teardown.destroy_closed_view`, never `close()` twice, never under a running QThread); the report-only `view` leak guard names the next leaker.  An A6.5 test that drives input must show its view.
- File: `view/pdf_view.py`, `test_scripts/qt_teardown.py`, `scripts/pytest_leak_guards.py`

## Cancelling a page render restarted its worker and selected in-App fallback
- Area: process raster lifecycle and performance measurement
- Symptom: rapid navigation reloads a healthy document; requests arriving during startup rasterize in an App thread; GUI cancellation waits for the old child.
- Cause: logical supersession killed the child, synchronously emitted completion before restart, and readiness controlled backend selection. A fixed wait did not prove process exit before replacement.
- Fix: queue during startup, report logical cancellation once while consuming the obsolete reply, recall blocked foreground work with a separate precise timer, and retain the retiring QProcess/PID until finished. Process-mode last-window close keeps the event loop alive until actual reaping. A consecutive-failure bound supplements the time window because startup deadlines are as long as that window. Explicit document release retires an in-progress load. Save-reader transaction waits remain a separate unresolved integration task.
- File: `src/render_worker/process_client.py`, `controller/page_render_coordinator.py`, `main.py`

## A failed API response does not establish that a generation was unbilled
- Area: development API tooling
- Symptom: retrying after a timeout can spend twice while local accounting records only one result.
- Cause: a server may finish generation even when the client cannot receive its response.
- Fix: reserve counted-input plus maximum-output cost before dispatch, retain reservations on failure, disable automatic retries, and reuse one persistent ledger. Local accounting cannot observe other clients' spending; provider billing remains authoritative.
- File: `scripts/claude_api_tool.py`, `docs/codex/CLAUDE_API.md`

---

## `ruff --fix` (F401) silently strips an intentional re-export

**Area:** `model/pdf_model.py` (R1.1)
**Symptom:** After a blanket `ruff check --fix .`, `test_security_pdf_resource_guards` failed with `AttributeError: module 'model.pdf_model' has no attribute '_MAX_PIXMAP_PX'`.
**Cause:** `pdf_model.py` imported `_MAX_PIXMAP_PX` from `utils/render_limits` purely to **re-export** it (external callers/tests read `pdf_model._MAX_PIXMAP_PX`). It is unused *within* the module, so ruff flagged F401 and `--fix` removed it — exactly the dynamic/re-export footgun blanket autofix is prone to.
**Fix:** Restore the import and annotate the intent: `from utils.render_limits import _MAX_PIXMAP_PX, ...  # noqa: E402, F401` with a comment. Before running `ruff --fix` on a module, scan for symbols other modules access via `<module>.<name>` (re-exports) and `# noqa: F401` them first.
**File:** `model/pdf_model.py`

---

## Module docstring after `from __future__` makes every import E402

**Area:** `model/pdf_optimizer.py` (R1.1)
**Symptom:** Every import in the file is flagged E402 ("module level import not at top of file") even though they sit directly below the docstring.
**Cause:** The file opened with `from __future__ import annotations` and *then* the module docstring. A docstring placed after a statement is a plain string-expression statement, so ruff treats it as code and every subsequent import is "not at top". (It is also a dead expression, not the module `__doc__`.)
**Fix:** Order is docstring → `from __future__ import annotations` → imports. The `__future__` import is permitted to follow the docstring; the docstring must be the file's first statement to remain `__doc__`.
**File:** `model/pdf_optimizer.py`

---

## PDF cm tokens must not use scientific notation

**Area:** `model/pdf_content_ops.py`  
**Symptom:** Some rewritten content streams fail to parse in downstream PDF processors after object move/resize, especially when near-zero transform terms are present.  
**Cause:** Serializing cm operands with `f"{value:g}"` can emit scientific notation (for example `1.2e-14`), which is not accepted consistently by PDF tokenizers.  
**Fix:** Route cm serialization through `format_cm_value(...)` for all cm writers, clamp tiny values to `0`, and emit fixed-point ASCII tokens.  
**File:** `model/pdf_content_ops.py`

---

## Probe-growth logs must not reference undefined or misleading variables

**Area:** `model/pdf_model.py`  
**Symptom:** Pre-push probe logging can either crash with `NameError` (undefined variable) or silently mislead debugging output with duplicated values under different labels.  
**Cause:** The log path referenced `raw_growth` after refactors removed that variable, and a quick fix reused `height_growth` for both placeholders while keeping the `raw=` label.  
**Fix:** Keep log arguments aligned with real computed values; if raw growth is not computed, remove the `raw=` placeholder and log only `height_growth`.  
**File:** `model/pdf_model.py`

---

## Rotated text editors need proxy geometry, not just a stored rotation flag

**Area:** `view/text_editing.py`  
**Symptom:** Editing rotated text opens an upright editor, so the content orientation does not match the underlying PDF text.  
**Cause:** The edit flow carried `rotation` through hit-testing and width estimation, but never applied rotation-aware geometry or proxy rotation when creating the inline editor.  
**Fix:** Compute rotation-aware editor width/height/position before adding the widget to the scene, then rotate the proxy itself for `90/180/270` targets.  
**File:** `view/text_editing.py`

---

## Single-line htmlbox edits can drift the text anchor

**Area:** `model/pdf_model.py`  
**Symptom:** Editing a one-line text run that still fits on one line nudges the text right/down after commit, even though the user did not drag it.  
**Cause:** The generic htmlbox edit path re-laid out simple one-line edits with different text metrics than the original `insert_text(...)` origin.  
**Fix:** In `_apply_redact_insert(...)`, use an origin-preserving `insert_text(...)` fast path for horizontal single-line edits that still fit without wrapping; keep htmlbox for wrapped, dragged, and vertical edits.  
**File:** `model/pdf_model.py`

---

## Edit-mode outlines must follow selectable targets, not coarse blocks

**Area:** `view/pdf_view.py`  
**Symptom:** The dim edit outlines cover blank space around text, making empty areas look selectable.  
**Cause:** `_draw_all_block_outlines()` used block rectangles from the text index instead of the actual run/paragraph target boxes used by hit-testing.  
**Fix:** Build outlines from run boxes in `run` mode and paragraph boxes in `paragraph` mode, with block rectangles only as a fallback.  
**File:** `view/pdf_view.py`

---

## Transparent inline editors still need a separate scene mask

**Area:** `view/pdf_view.py`, `view/text_editing.py`  
**Symptom:** If the editor widget is transparent without any backing mask, the live edit text overlaps the already-rendered PDF text and becomes hard to read.  
**Cause:** The sampled page color was only being fed into the editor stylesheet; there was no separate scene-layer mask item covering the display-layer text under the editor.  
**Fix:** Keep the editor widget transparent, but create/update a sampled-color scene rect behind the editor proxy and remove it on finalize.  
**File:** `view/pdf_view.py`, `view/text_editing.py`

---

## Raw clip extraction returns chopped words for drag selection

**Area:** `model/pdf_model.py`, `model/tools/annotation_tool.py`
**Symptom:** Drag-selecting across the middle of a line copies clipped fragments like `a Beta Gamm` and draws a too-narrow highlight box instead of selecting the whole line.
**Cause:** Browse-mode selection previously delegated directly to `page.get_text(..., clip=...)` / clipped-word bounds, which obey the drag rectangle literally and do not snap to visual line units.
**Fix:** Resolve intersected line keys from the text index, then rebuild copied text and highlight bounds from the full visual lines in the model. Keep the view on the same typed controller/model boundary.
**File:** `model/pdf_model.py`, `model/tools/annotation_tool.py`

---

## Run-anchored browse selection cannot rely on cached `(block_idx, line_idx)` alone

**Area:** `model/pdf_model.py`
**Symptom:** When visually aligned words were inserted or extracted as separate runs, browse selection treated each word as its own line, producing output like `Beta\nGamma` instead of `Beta Gamma`.
**Cause:** The text index can contain separate runs on the same visual row with different cached block/line ids, so grouping by `(block_idx, line_idx)` alone is not enough for line snapping.
**Fix:** Build visual line groups from run reading order plus geometry overlap, then apply the start-run / end-run slicing rules against those visual groups.
**File:** `model/pdf_model.py`

---

## Browse selection must not use block fallback for run anchoring

**Area:** `model/pdf_model.py`, `controller/pdf_controller.py`, `view/pdf_view.py`
**Symptom:** A real mouse drag that starts or ends slightly inside row whitespace can appear to expand the boundary line to the whole row instead of staying anchored to the intended word/run.
**Cause:** `get_text_info_at_point(...)` has a backward-compatible block fallback for coarse text hits. Browse-mode selection was reusing that fallback for its run-anchored start/end resolution, so near-misses inside a text block silently degraded to the block's fallback span.
**Fix:** Add a strict hit-testing path (`allow_fallback=False`) and require browse-mode start/end resolution to use it. If exact run hit misses on mouse-up, the model then resolves the nearest run explicitly instead of accepting a coarse block fallback.
**File:** `model/pdf_model.py`, `controller/pdf_controller.py`, `view/pdf_view.py`

---

## Printer preferences must not overwrite source-following auto layout

**Area:** `src/printing/print_dialog.py`, `src/printing/qt_bridge.py`, `src/printing/platforms/linux_driver.py`  
**Symptom:** Opening native printer properties or switching printers can replace the dialog's `auto` paper/orientation with printer defaults, and mixed-size/mixed-orientation jobs can print with one stale layout for the whole job.  
**Cause:** The dialog used to merge printer-default `paper_size` and `orientation` back into the UI, and the Qt raster bridge only set page layout once before printing. Linux/mac direct-PDF routing also did not distinguish between source-following auto layout and explicit fixed-layout overrides.  
**Fix:** Keep paper/orientation app-owned and defaulting to `auto`, sync only duplex/color/DPI/copies from native properties, update raster layout from each rendered page's source rect, and force Linux/mac fixed-layout overrides onto raster instead of direct PDF submission.  
**File:** `src/printing/print_dialog.py`, `src/printing/qt_bridge.py`, `src/printing/platforms/linux_driver.py`

---

## Qt custom landscape page sizes must use portrait-ordered base dimensions

**Area:** `src/printing/qt_bridge.py`  
**Symptom:** Source pages that are truly landscape, such as A3 landscape sheets in a mixed job, can come out as portrait pages in generated PDF output even though the layout orientation is set to landscape.  
**Cause:** `QPageSize` for custom sizes expects the base dimensions in portrait order, then applies `QPageLayout.Landscape` separately. Passing already-landscape dimensions into `QPageSize` makes Qt flip the final PDF page back to portrait.  
**Fix:** Normalize custom point sizes to portrait order before creating `QPageSize`, and let orientation carry the landscape intent.  
**File:** `src/printing/qt_bridge.py`

---

## CMYK pixmaps must be converted before constructing `QImage`

**Area:** `src/printing/pdf_renderer.py`  
**Symptom:** Selecting a CMYK preview render path can crash or display corrupted output during printing because Qt `QImage` constructors assume RGB(A) channel layouts.  
**Cause:** PyMuPDF can render pixmaps in CMYK (4-channel) when `colorspace=fitz.csCMYK` is requested. Passing CMYK `pix.samples` into `QImage(..., Format_RGB888)` misinterprets the stride/pixel layout.  
**Fix:** When rendering in CMYK for preview/print, bridge-convert the pixmap to RGB before creating a `QImage` (e.g. `fitz.Pixmap(fitz.csRGB, cmyk_pix)`), while keeping the CMYK sampling intent as the upstream selection.  
**File:** `src/printing/pdf_renderer.py`

---

## Open-time background work can steal responsiveness from the first visible page

**Area:** `controller/pdf_controller.py`  
**Symptom:** Large PDFs technically open quickly, but the UI still feels late to become usable because thumbnail rasterization and sidebar scans compete with the first visible page render. Repeated page jumps can also keep restarting visible-render generations and make navigation feel noisier than it needs to.  
**Cause:** The placeholder-first pipeline already existed, but open-time scheduling still kicked off thumbnail batches and deferred sidebar scans immediately, and `_schedule_visible_render(...)` created a fresh render generation for every repeated request even when one batch was already pending.  
**Fix:** Prioritize the initial visible page first. Start thumbnails/sidebar scans only after that page reaches high quality or a short fallback timer expires, and coalesce visible-render scheduling so repeated viewport/page-change requests reuse the queued batch instead of thrashing the render loop.  
**File:** `controller/pdf_controller.py`

---

## Save As default path can drift from the active tab

**Area:** `controller/pdf_controller.py`, `view/pdf_view.py`  
**Symptom:** `Ctrl+Shift+S` opens with a blank filename or the previously active tab's path after switching tabs or saving to a new file.  
**Cause:** The Save As dialog is view-owned, but its default path was never refreshed when the active session changed or when `save_as()` updated `saved_path`.  
**Fix:** Refresh the view's Save As default path from active-session metadata during `_refresh_document_tabs()`, and have `_save_as()` pass that value into `QFileDialog.getSaveFileName(...)`.  
**File:** `controller/pdf_controller.py`, `view/pdf_view.py`

---

## Wide thumbnail sidebars should center, not endlessly stretch

**Area:** `view/pdf_view.py`  
**Symptom:** Expanding the left sidebar makes thumbnails grow too wide and visually awkward instead of keeping a readable centered column.  
**Cause:** Thumbnail layout metrics previously used the full sidebar width for every resize, with no width cap or centering behavior.  
**Fix:** Cap thumbnail cell width and apply symmetric viewport margins when the sidebar exceeds that cap so the column remains centered.  
**File:** `view/pdf_view.py`

---

## PyMuPDF font sizes are floats, not ints

**Area:** `model/pdf_model.py`, `view/text_editing.py`  
**Symptom:** Fractional font sizes (e.g. 9.5pt) silently become 9pt after editing.  
**Cause:** `span["size"]` returns `float`; coercing to `int` truncates.  
**Fix:** Use `float` for all size fields in `EditTextRequest` and `MoveTextRequest`.  
**File:** `view/text_editing.py`

---

## Cross-page move controller signature drift breaks legacy callers

**Area:** `controller/pdf_controller.py` ??`move_text_across_pages`  
**Symptom:** Tests or integrations fail with `TypeError` (unexpected keyword args or missing positional args) when calling `move_text_across_pages(...)`.  
**Cause:** Controller entrypoint was narrowed to a typed `MoveTextRequest` only, while some call sites still pass legacy keyword arguments.  
**Fix:** Accept both `MoveTextRequest` and legacy kwargs, normalize into a request, and keep the typed pipeline underneath.  
**File:** `controller/pdf_controller.py`

---

## TEXT_PRESERVE_LIGATURES breaks push-down re-insert

**Area:** `model/pdf_model.py` — `_push_down_overlapping_text`  
**Symptom:** Text containing ligatures (ﬁ, ﬀ) disappears after push-down; e.g. "misfits" → "mits".  
**Cause:** `get_text("dict", flags=TEXT_PRESERVE_LIGATURES)` returns ligature characters; `insert_text(fontname="helv")` silently drops glyphs it cannot encode.  
**Fix:** Use only `TEXT_PRESERVE_WHITESPACE` when fetching text for re-insertion; PyMuPDF expands ligatures to plain ASCII.  
**File:** `model/pdf_model.py`

---

## push-down insert_text(helv) drops non-Latin Unicode (€, emoji)

**Area:** `model/pdf_model.py` — `_push_down_overlapping_text`  
**Symptom:** Pushed-down spans containing `€` or emoji are silently replaced (e.g. `€` → `·`).  
**Cause:** PyMuPDF's simple-font encoder (`getTJstr`) writes only code points < 256 and turns every other character into 0xB7, whatever glyphs the font has (Helvetica does have `€`). Same root cause as the rebuild-path entry below.  
**Fix:** Use `page.insert_htmlbox(rect, html, css=css)` for re-insertion; fall back to `insert_text(helv)` only on failure.  
**File:** `model/pdf_model.py`

---

## Vertical text double-redact erases adjacent horizontal text

**Area:** `model/pdf_model.py` — `edit_text` vertical branch  
**Symptom:** After editing a vertical text block, the first character of a nearby horizontal line disappears.  
**Cause:** The original flow ran Strategy A (`insert_htmlbox`) on the main page to measure height, then cleared the full `insert_rect` with `apply_redactions()`. If `insert_rect` spanned x≈0 it overlapped horizontal content.  
**Fix:** Measure `shrunk_rect` on a temp page; apply only one `insert_htmlbox(shrunk_rect)` to the main page. No second redact on the main page.  
**File:** `model/pdf_model.py`

---

## Multi-style paragraph edit collapses all runs to one color

**Area:** `model/pdf_model.py` — `_apply_redact_insert`
**Symptom:** Editing a paragraph that contains runs with different colors (e.g. one red word, rest black) makes the entire replacement text appear in a single color.
**Cause:** `_convert_text_to_html(new_text, color=color)` uses the dominant color for the whole string. Additionally, the single-line fast path (`page.insert_text(...)`) bypassed multi-style detection entirely.
**Fix:** Detect `preserve_multi_style` when in paragraph mode with ≥2 distinct span colors and the request color matches one of them. When active, use `_build_multi_style_html(...)` (difflib char-level mapping) to rebuild per-run colored HTML, and skip the single-line fast path.
**File:** `model/pdf_model.py`

---

## Inline editor opens with oversized grey void below single-line text

**Area:** `view/text_editing.py` — `_compute_editor_proxy_layout`, `create_text_editor`
**Symptom:** Clicking a single-line run inside a paragraph block opens an inline editor ~6× taller than the text, with a solid grey rectangle filling the gap below the text.
**Cause:** `_compute_editor_proxy_layout` used `scaled_rect.height` directly. In paragraph mode the resolver returns the full paragraph bounding box, so the editor proxy is sized to the paragraph height even when only one line is being edited.
**Fix:** `create_text_editor` now measures actual content height via `_measure_text_content_height_px` — a `QTextDocument` laid out with the target font and wrap width, returning `doc.size().height()`. This height (plus an 8px padding constant) flows into `_compute_editor_proxy_layout` through a new optional `content_height_px` param, replacing the rect-height basis for non-rotated editors. A newline-counting heuristic (`text.count("\\n") + 1`) was considered and rejected: `EditableParagraph` assembly joins wrapped lines with spaces (not `\\n`), so the heuristic would undersize genuine multi-line wrapped paragraphs. Rotated editors (90°/270°) still use the swapped `scaled_rect.width` path unchanged.
**File:** `view/text_editing.py`

---

## Inline editor mask samples text into a grey rectangle

**Area:** `view/text_editing.py` - `refresh_text_editor_mask_color`
**Symptom:** While editing text, a sampled page-color mask can appear as a grey block behind the editor, while a fully transparent mask lets the original PDF glyphs overlap the editable text.
**Cause:** Sampling the rendered page under the editor includes text pixels, so the averaged color becomes grey. Making the mask transparent removes the grey block but stops hiding the original PDF text.
**Fix:** Use a stable white scene-mask brush during inline editing and keep the `QTextEdit` stylesheet background transparent. The mask item lifecycle remains in place for positioning and cleanup, and the underlay hides the original glyphs without text-pixel sampling.
**File:** `view/text_editing.py`

---

## Inline editor glyphs look smaller than the underlying PDF text

**Area:** `view/text_editing.py` — `create_text_editor`, `on_edit_font_size_changed`
**Symptom:** With the editor open, the text inside the editor looks perceptibly smaller than the rendered PDF text around it. Wrap boundaries in the editor don't match the committed PDF — "what you edit" ≠ "what you get". Most visible at `render_scale` > 1 (zoomed in) on 96-DPI Windows; invisible at `render_scale=1` on 72-DPI macOS.
**Cause:** PyMuPDF rasterizes PDF at `72 × render_scale` DPI, so a 10pt glyph becomes `10 × render_scale` physical pixels tall in the scene. Qt's `QFont.setPointSizeF(P)` renders glyphs at `P × logicalDotsPerInch / 72` widget-px. Scene = widget-px at devicePixelRatio=1. Passing `font_size` raw into `setPointSizeF` gives a widget glyph height of `font_size × 96/72 = font_size × 1.33` widget-px, while the PDF rendering is `font_size × rs` — only equal when `rs = 1.33` (never, in practice). At `rs=2`, widget text is 33% smaller; wrap widths diverge proportionally.
**Fix:** Compute widget point size via `_display_font_pt(pdf_font_size, render_scale) = pdf_font_size × render_scale × 72 / _widget_logical_dpi()` and use it for both the editor font (`qt_font_obj.setPointSizeF(...)`) and the `_measure_text_content_height_px` layout probe. Stored sizes (session.current_size, EditTextRequest.size) remain in PDF points — only the display/measurement path is DPI-corrected.
**File:** `view/text_editing.py`

---

## Continuous mode `change_scale` only redraws one page

**Area:** `controller/pdf_controller.py` — `change_scale`  
**Symptom:** After zooming in continuous mode, only the current page re-renders; others stay at old scale.  
**Cause:** `change_scale` called `display_page(page_idx, qpix)` instead of rebuilding the full scene.  
**Fix:** Set `self.view.scale = scale` first; then call `_rebuild_continuous_scene(page_idx)` in continuous mode.  
**File:** `controller/pdf_controller.py`

---

## Centering a page requires updating every scene/document x conversion

**Area:** continuous rendering and interaction geometry (`view/pdf_view.py`, `view/text_selection.py`, `view/object_selection.py`, `view/text_editing.py`)
**Symptom:** Mixed portrait/landscape pages looked centered, but clicks, selection highlights, object handles, annotation rectangles, or inline editors were horizontally displaced on narrower pages.
**Cause:** Moving only the page `QGraphicsPixmapItem` introduces a per-page scene x origin. Older code assumed every page began at scene x=0 and converted with `scene_x / render_scale` or `doc_x * render_scale` at many independent sites.
**Fix:** Store `page_x_positions` parallel to y positions and route all page geometry through `_page_scene_x/_page_scene_y`, `_scene_pos_to_page_and_doc_point`, `_doc_rect_to_scene_rect`, and `_get_page_scene_rect`. Pixmap quality replacement must preserve the placeholder item position. Regression-test text, objects, annotations, and editor placement—not only the visible page image.
**File:** `view/pdf_view.py`, `view/text_selection.py`, `view/object_selection.py`, `view/text_editing.py`

---

## Tab detachment must be prepare-first and must not share a live document

**Area:** `controller/session_transfer.py`, `controller/pdf_controller.py`, `main.py`
**Symptom:** A failed detached-window creation loses the source tab, or edits/close/undo in one window corrupt the other window.
**Cause:** Closing the source before destination readiness is non-atomic; sharing a `fitz.Document`, command manager, or worker across windows violates both PyMuPDF thread safety and MVC lifecycle ownership.
**Fix:** Transfer immutable snapshot bytes and metadata in a repr-safe DTO, build and activate a fully independent MVC triple in `main.py`, restore UI state, then acknowledge readiness. Only after a true acknowledgment may the source controller close its session. Pre-detach undo history is deliberately not transferred.
**File:** `controller/session_transfer.py`, `view/detachable_tab_bar.py`, `controller/pdf_controller.py`, `model/pdf_model.py`, `main.py`

---

## Zoom combo always shows 100%

**Area:** `controller/pdf_controller.py`, `view/pdf_view.py`  
**Symptom:** Scale selector and status bar always read 100% regardless of actual zoom.  
**Cause:** `view.scale` was never updated, so `_update_page_counter()` read the stale default.  
**Fix:** Set `view.scale = scale` before calling `_update_page_counter()` and `_update_status_bar()`.  
**File:** `controller/pdf_controller.py`

---

## QToolBar overflow hides Undo/Redo buttons

**Area:** `view/pdf_view.py` — right toolbar  
**Symptom:** Redo button hidden behind `»` overflow; increasing right margin does not help.  
**Cause:** a fixed `setMaximumWidth` on the right block (320, then 420, then 520) is smaller than its size hint for some font or theme, and the layout then shrinks the toolbar to its explicit minimum (100).  
**Fix:** no width cap and no explicit minimum: `toolbar_right` has a `Fixed` horizontal size policy, so it is always as wide as its size hint and the ribbon gives way. No stretch widget in `right_layout`.  
**File:** `view/pdf_view.py`

---

## PDFModel has no `.open()` method — it is `.open_pdf()`

**Area:** test scripts  
**Symptom:** `AttributeError: 'PDFModel' object has no attribute 'open'`  
**Cause:** Incorrect method name used in tests.  
**Fix:** Call `model.open_pdf(filepath)`.  
**File:** Any test importing `PDFModel`

---

## focusOutEvent recursive call in text editor finalization

**Area:** `view/pdf_view.py` — `_finalize_text_edit`  
**Symptom:** `_finalize_text_edit` re-enters itself; unexpected double-finalize behavior.  
**Cause:** `self.text_editor` was set to `None` after `removeItem()`, so `focusOutEvent` triggered during removal could re-enter.  
**Fix:** Set `self.text_editor = None` before calling `removeItem(proxy_to_remove)`.  
**File:** `view/pdf_view.py`

---

## Drag clamp produces invalid rect when target is fully off-page

**Area:** `model/pdf_model.py` / `view/pdf_view.py` — clamp helpers  
**Symptom:** `insert_htmlbox` fails after clamping because `y0 > y1` or `x0 > x1`.  
**Cause:** Clamp logic did not guard against producing an inverted or zero-area rectangle.  
**Fix:** After clamping, check `x0 < x1` and `y0 < y1`; skip or reject if the rect is degenerate.  
**File:** `view/pdf_view.py`, `model/pdf_model.py`

---

## Merge list reorder lost on next add/remove

**Area:** `view/pdf_view.py`, `model/merge_session.py`  
**Symptom:** After drag-reordering in the Merge PDF dialog, adding or removing a file resets the order.  
**Cause:** `_refresh_file_list()` rebuilt from `MergeSessionModel.entries` which was never updated after drag.  
**Fix:** On Qt `rowsMoved`, sync QListWidget order back to `MergeSessionModel.entries` using stable `entry_id` keys.  
**File:** `view/pdf_view.py`, `model/merge_session.py`

---

## Controller activation must be deferred to `activate()`

**Area:** `controller/pdf_controller.py`  
**Symptom:** Signal wiring or print subsystem setup runs before the view is ready, causing startup errors.  
**Cause:** Init code that belongs in `activate()` was placed in `__init__()`.  
**Fix:** Keep `__init__()` cheap (store refs only); put all view-signal wiring and startup sync in `PDFController.activate()`.  
**File:** `controller/pdf_controller.py`

---

## Text index must be rebuilt on-demand after structural ops

**Area:** `model/pdf_model.py`, `model/text_block.py`  
**Symptom:** Search or edit on a page after insert/delete returns stale or missing results.  
**Cause:** Structural ops mark cached pages `"stale"` rather than eagerly rebuilding, so callers that skip `ensure_page_index_built()` read stale data.  
**Fix:** Always call `model.ensure_page_index_built(page_num)` before any edit or search path.  
**File:** `model/pdf_model.py`, `model/text_block.py`

---

## Edit request dataclasses must stay Qt-free

**Area:** `model/edit_requests.py`, `controller/pdf_controller.py`, `view/text_editing.py`  
**Symptom:** Importing `EditTextCommand` or other model-layer helpers pulls in Qt/view dependencies and risks circular imports.  
**Cause:** If `EditTextRequest` or `MoveTextRequest` are defined under `view/`, the command layer must import upward across the architecture boundary to use the typed payloads.  
**Fix:** Keep shared request dataclasses in `model/edit_requests.py`, re-export them from `view/text_editing.py`, and avoid adding any Qt imports to the request module.  
**File:** `model/edit_requests.py`

---

## App-owned object identity must not rely on text-span discovery

**Area:** `model/pdf_model.py`, `view/pdf_view.py`, `controller/pdf_controller.py`  
**Symptom:** New textboxes look editable, but later object-level actions like move/rotate/delete need a stable identity that survives save/reopen and is independent of the current text index.  
**Cause:** Text spans and rebuilt text indices are not a stable object-identity layer. If object manipulation is wired to ephemeral span hits, later page rebuilds or text edits can orphan the object action path.  
**Fix:** Persist textbox identity with a hidden companion annotation marker and keep rectangle annotations stamped with app-owned metadata. Treat object hit detection as a dedicated model path, parallel to text hit detection, not as a thin wrapper over current text-run discovery.  
**File:** `model/pdf_model.py`, `view/pdf_view.py`

---

## Low-level Windows GUI injection can diverge from physical browse hits

**Area:** temporary verification harnesses under `tmp/`, browse/object selection in `view/pdf_view.py`  
**Symptom:** A low-level Windows harness can create the mixed sample reliably, but injected object-selection clicks may fail to activate the browse object-selection path even when direct model hit tests say the object is hittable.  
**Cause:** Qt/Windows coordinate conversion and event routing can diverge between control-message injection, `SendInput`, and real user mouse input, especially around `QGraphicsView` and viewport geometry.  
**Fix:** Do not treat a failing low-level injected selection gesture as proof that the model/controller object path is broken. Keep the focused automated object tests green, keep the manual harness evidence, and resolve the injection mismatch separately instead of silently declaring the broader manual verification complete.  
**File:** `tmp/manual_verify_f1_low_level.py`, `view/pdf_view.py`

---

## Browse object drag/selection on `QGraphicsView` must normalize through the viewport

**Area:** `view/pdf_view.py`  
**Symptom:** Live object-selection or drag gestures can miss the intended object or fail to start reliably, even though direct model hit tests at the same logical point succeed.  
**Cause:** The object/text interaction handlers were attached to `QGraphicsView.mousePressEvent` / `mouseMoveEvent` / `mouseReleaseEvent`, but they converted the incoming event position as if it were already in viewport coordinates. In practice, the position can arrive in the graphics-view coordinate space and needs viewport normalization before `mapToScene(...)`.  
**Fix:** Normalize event coordinates through `graphics_view.viewport().mapFrom(graphics_view, raw_pos)` before converting to scene coordinates, and keep a focused regression around the object-drag threshold path.  
**File:** `view/pdf_view.py`

---

## Object rotate handles must be hittable outside the bbox

**Area:** `view/pdf_view.py`  
**Symptom:** A selected textbox shows a rotate handle, but clicking the handle in the live GUI does not rotate the object.  
**Cause:** Browse-mode object manipulation only entered the object path after a bbox hit from `get_object_info_at_point(...)`. The rotate handle is drawn above/outside the bbox, so real handle clicks never armed rotation.  
**Fix:** When an object is already selected, check the rotate handle hit before the bbox hit path and arm `_object_rotate_pending` directly from that selected object.  
**File:** `view/pdf_view.py`

---

## Textbox move/rotate/delete must purge leftover same-id markers

**Area:** `model/pdf_model.py`  
**Symptom:** After moving or rotating a textbox, deleting it can remove the visible content but leave behind a hidden same-id textbox marker annotation. That stale marker can keep the object logically present for later hit detection or verification scripts.  
**Cause:** The textbox lifecycle relied on redact/restore plus marker recreation, but did not proactively purge all app-owned annotations with the same textbox `object_id` before recreating or finalizing deletion.  
**Fix:** Add a helper that deletes every app-owned annotation matching the textbox `object_id` on the page, and call it during textbox move, rotate, and delete flows.  
**File:** `model/pdf_model.py`

---

## App-owned image object removal cannot rely on `page.delete_image(xref)`

**Area:** `model/pdf_model.py`  
**Symptom:** Deleting or moving an app-owned image object appears to succeed (marker removed / new marker created), but the old image still remains visible on the page or remains discoverable via image-rect inspection.  
**Cause:** In this PyMuPDF build, `fitz.Page.delete_image(xref)` does not remove the placed image from the page content stream for images inserted via `insert_image(...)`.  
**Fix:** For app-owned image objects, remove the previous placement by redacting the old image rect and applying redactions with `images=fitz.PDF_REDACT_IMAGE_REMOVE`, then reinsert the image at the new rect / rotation.  
**File:** `model/pdf_model.py`

---

## Native PDF image manipulation must rewrite image invocation operators, not redact page content

**Area:** `model/pdf_model.py`, `model/pdf_content_ops.py`  
**Symptom:** Moving or deleting an existing PDF image by redacting its bbox can also erase unrelated text or graphics that overlap the image placement, especially on scanned or mixed-content pages.  
**Cause:** Native PDF images are painted from page content stream operators (`q`, `cm`, `/<name> Do`, `Q`), so bbox redaction removes everything in that painted region instead of just the target image invocation.  
**Fix:** Discover native image invocations from parsed page content streams, derive bbox/rotation from the invocation `cm` when available, then move/resize/rotate by rewriting the target `cm` operands and delete by removing the target image invocation block. Only prune the page `/Resources /XObject` entry when that image name is no longer referenced after the rewrite.  
**File:** `model/pdf_model.py`, `model/pdf_content_ops.py`

---

## Windows `QLocalServer.listen(name)` is not a reliable single-instance guard by itself

**Area:** `utils/single_instance.py`  
**Symptom:** On Windows, a second process can still call `QLocalServer.listen(name)` successfully even when another process is already listening on the same local-server name, which breaks naive single-instance detection.  
**Cause:** The local-server endpoint alone is not a strong ownership primitive on this platform, so name reuse can succeed without proving that no primary instance exists.  
**Fix:** Pair the `QLocalServer` transport with a per-user `QLockFile` ownership guard, and only use `QLocalServer.removeServer(...)` when the lock looks stale and no live server answers a probe connect.  
**File:** `utils/single_instance.py`

---

## Surya's `DetectionPredictor` / `RecognitionPredictor` constructor signature changed

**Area:** `model/tools/ocr_tool.py`  
**Symptom:** After installing `surya-ocr`, OCR initialization raises `TypeError: __init__() got an unexpected keyword argument 'device'` on older releases or `TypeError: __init__() missing 1 required positional argument` on newer releases.  
**Cause:** Surya's public API reshaped its predictor constructors between minor versions. Older versions accept a positional `device` string; newer versions accept no arguments and resolve device internally via torch.  
**Fix:** `_SuryaAdapter._ensure_loaded` tries the new no-arg signature first and falls back via `except TypeError` to the older positional-device signature. A single `_create_surya_adapter(device)` factory is the only direct caller, so tests can monkeypatch it without depending on surya's real API.  
**File:** `model/tools/ocr_tool.py`

---

## Fitz `Pixmap` to PIL image must strip alpha before Surya

**Area:** `model/tools/ocr_tool.py`  
**Symptom:** Running Surya on a rendered PDF page raises `ValueError: too many values to unpack` or yields garbage bounding boxes.  
**Cause:** `fitz.Pixmap.samples` can include an alpha channel (RGBA) when the page has transparency. Surya's detection pipeline assumes RGB input and mis-strides the buffer when alpha is present.  
**Fix:** In `_pixmap_to_image`, always convert to mode `RGB` after constructing the PIL image (drop alpha via `image.convert("RGB")`) before handing off to Surya.  
**File:** `model/tools/ocr_tool.py`

---

## PySide6 scene.clear() leaves dangling Python wrappers to deleted C++ items

**Area:** `view/pdf_view.py` — object selection overlay  
**Symptom:** Selecting an object after a scene rebuild crashes with `RuntimeError: Internal C++ object (QGraphicsRectItem) already deleted` when trying to update the selection rect.  
**Cause:** When `self.scene.clear()` runs (during continuous-mode rebuilds, page re-render, profile switch re-renders), all QGraphicsItems are deleted at the C++ level. But Python instance variables like `self._object_selection_rect_item`, `self._object_rotate_handle_item`, `self._object_resize_handle_items` still hold references to the freed wrappers.  
**Fix:** At the start of `_update_object_selection_visuals(...)`, use `shiboken6.isValid(item)` to detect dead C++ wrappers and reset them to `None` so they are re-created on demand. The same guard applies to all three overlay item collections.  
**File:** `view/pdf_view.py`

---

## Auto-pan right-click exit can double-open the context menu

**Area:** `view/pdf_view.py`  
**Symptom:** Right-clicking to exit middle-click auto-pan opens the context menu twice.  
**Cause:** The auto-pan exit path intentionally shows the regular context menu immediately, but `QGraphicsView.customContextMenuRequested` can still fire afterward for the same gesture and trigger a second menu.  
**Fix:** Gate `_show_context_menu(...)` with a one-shot `_autopan_suppress_next_context_menu` flag, and route the intentional exit-path menu through `_show_context_menu_manual(...)` so the manual call bypasses suppression while the next signal-driven call is swallowed.  
**File:** `view/pdf_view.py`

## PyMuPDF rawdict drops span['text'] once Qt is live
**Area:** `model/pdf_model.py` (text extraction), no-jump E2E gate
**Symptom:** With a QApplication running (e.g. offscreen test env), `page.get_text("rawdict")` returns spans whose `text` key is absent/None even though `get_text("text")` works; every real-PDF gate test fails at span lookup.
**Cause:** Some PyMuPDF builds only populate per-`chars` data in rawdict spans under that condition.
**Fix:** `_install_rawdict_text_compat()` wraps `fitz.Page.get_text` once at import to backfill `span['text']` from `chars`.
**File:** `model/pdf_model.py`

## Inline editor glyphs differ in size from the rendered PDF
**Area:** `view/text_editing.py` (inline text editor)
**Symptom:** Opening the editor makes text visibly larger/smaller than the PDF; reopen cumulatively shrinks the box.
**Cause:** (1) Qt renders `setPointSizeF(P)` at `P×logical_dpi/72` px while MuPDF rasterizes at `72×render_scale` DPI — using the raw pdf pt desyncs them. (2) `editor.font = qfont` shadows `QTextEdit.font()`. (3) Per-commit shrink had no cross-edit anchor.
**Fix:** `_display_font_pt(pdf_pt, rs)=pdf_pt×rs×72/logical_dpi` for the widget font; never assign `editor.font`; `run_reopen_anchors` pin original bbox+size across reopen cycles.
**File:** `view/text_editing.py`, `model/pdf_model.py`

## Single-line edits dramatically push surrounding text away

**Area:** `model/pdf_model.py` — `_apply_redact_insert` pre-push probe  
**Symptom:** Editing a single character on one line can shift every line below by 20pt+, making the page look like the edited text "got much larger" or "much smaller".  
**Cause:** Two compounding bugs: (a) `_probe_y1` was clamped to `max(probe_actual, base_y1)` where `base_y1 = y0 + max(layout_h, line_count × size × 2 + size × 2)` — the heuristic floor was ~4× the realistic single-line height, forcing the probe artificially high; (b) MuPDF's `insert_htmlbox` adds a fixed 2.0pt of leading to every render regardless of CSS line-height, which alone exceeds the `size × 0.2` push-down threshold for small fonts.  
**Fix:** Trust the probe's raw `_probe_used_h` measurement (drop the `max(probe, base_y1)` clamping) and subtract the constant 2.0pt MuPDF overhead from `raw_growth` before comparing to the threshold.  
**File:** `model/pdf_model.py`

---

## Committed text line height diverges from original PDF

**Area:** `model/pdf_model.py` — `_apply_redact_insert` (call to `_build_insert_css`)  
**Symptom:** After editing text, the committed text block can take more or less vertical space than the original because line spacing changed.  
**Cause:** `_build_insert_css` defaults to `line_height = max(size × 1.1, font_metrics × size)` when no explicit value is given. This auto-calculated value differs from the original PDF's actual per-line height.  
**Fix:** Compute original line height from `member_spans` — median baseline-to-baseline advance for multi-line targets, max `bbox.height` for single-line — and pass it as `line_height` to `_build_insert_css`.  
**File:** `model/pdf_model.py`

---

## Editor wrap width wider than source rect causes wrapping divergence

**Area:** `model/pdf_model.py` — `get_render_width_for_edit`  
**Symptom:** Inline editor shows text wrapping on different lines than the rendered PDF beneath it (the "break lines once edit box opened" symptom).  
**Cause:** `get_render_width_for_edit` returned `max(rect.width, page-margin-safe-width)`, potentially wider than the source rect. Qt's font renderer (with slightly different horizontal glyph metrics than PyMuPDF) then re-laid the text at different break points.  
**Fix:** Return `float(rect.width)` directly so the editor wraps at exactly the same character positions as the source PDF.  
**File:** `model/pdf_model.py`

---

## `_build_insert_css` unconditional clamp defeats explicit tight line heights

**Area:** `model/pdf_model.py` — `_build_insert_css`  
**Symptom:** Edited text remains visibly taller than original even after `_apply_redact_insert` correctly computes `_line_ht` from source spans. Surrounding unedited content still gets pushed when the source PDF has tight leading (baseline advance below font size).  
**Cause:** `line_height = round(max(size, line_height), 2)` ran unconditionally for both auto-calculated and caller-supplied values. An explicit tight value (e.g. 8pt advance for a 10pt font) was silently raised to font size, so committed boxes stayed taller than original.  
**Fix:** Apply the `max(size, ...)` floor only when `line_height <= 0` (auto-calculate path). Explicit positive values are honored as-is with only a tiny minimum safety bound (`max(0.1, ...)`) and a final rounding step.  
**File:** `model/pdf_model.py` — `_build_insert_css`

---

## Preview-backed inline editor must keep Qt text painting suppressed

**Area:** `view/text_editing.py`  
**Symptom:** During inline edit, glyphs appear doubled or mismatched against committed PDF output.  
**Cause:** Qt text glyph painting and MuPDF preview painting were both visible in the editor viewport.  
**Fix:** Add `PreviewBackedInlineTextEditor.paintEvent(...)` that draws the MuPDF preview image and custom caret/selection, and does not call QTextEdit default text painting.  
**File:** `view/text_editing.py`

---

## Shared insert-path classification prevents preview/commit drift

**Area:** `model/pdf_model.py`, `view/text_editing.py`  
**Symptom:** Preview can choose a different rendering path than commit (fast insert vs htmlbox), causing during-edit and post-commit mismatch.  
**Cause:** Path selection logic lived only inside `_apply_redact_insert(...)` and was not reusable by preview flows.  
**Fix:** Extract `_classify_insert_path(...)` as shared classification logic and route `_apply_redact_insert(...)` through it; preview paths can now reuse the same decision contract.  
**File:** `model/pdf_model.py`, `view/text_editing.py`

---

## `editor.font` method shadowed by attribute assignment

**Area:** `view/text_editing.py` — `TextEditManager.create_text_editor`  
**Symptom:** `TypeError: 'QFont' object is not callable` raised inside `on_edit_font_size_changed` or `on_edit_font_family_changed` whenever the user changes font/size during an active edit session.  
**Cause:** A "test harness compatibility" workaround assigned `editor.font = qt_font_obj` on top of the correct `setFont(qt_font_obj)` call, overwriting the `QTextEdit` instance's `font()` method with a `QFont` instance. Real-editor flows that call `editor.font()` raised `TypeError`.  
**Fix:** Removed the assignment entirely. Real editors expose `.font()` as a Qt method; test fakes set their own `.font` attribute on their own fake instances and don't need production code to mirror it.  
**File:** `view/text_editing.py` (removed `try: editor.font = qt_font_obj` block).

---

## `PreviewRenderer.render` returned blank QImage with no rasterization

**Area:** `view/text_editing.py` — `PreviewRenderer.render`  
**Symptom:** Inline editor visually shows no glyphs (or only caret). User reports "glyphs unexpectedly larger or smaller when I click a line" because the editor box is effectively empty — Qt's default text painting was suppressed by `paintEvent`.  
**Cause:** `PreviewRenderer.render` only allocated a transparent `QImage` sized to `rect × render_scale`; it never called `insert_htmlbox` or rasterized the proposed text. The Phase 2 stretch goal was scaffolded but not implemented.  
**Fix:** Open a temp document, create a temp page sized rotation-aware to `rect_pt`, build CSS+HTML via `model._build_insert_css` and `model._convert_text_to_html` (same helpers `_apply_redact_insert` calls), call `insert_htmlbox` into the temp rect, rasterize via `temp_page.get_pixmap(matrix=fitz.Matrix(render_scale, render_scale), alpha=True)`, convert to `QImage` and detach via `.copy()` before closing `temp_doc`. Falls back to minimal Helvetica CSS when model is `None` or lacks `_build_insert_css` (e.g. `SimpleNamespace` test fakes).  
**File:** `view/text_editing.py` — `PreviewRenderer.render` (full implementation).

---

## `_classify_insert_path` returned `"fast"` on empty `member_spans`, caller crashed

**Area:** `model/pdf_model.py` — `_classify_insert_path` / `_apply_redact_insert`  
**Symptom:** Edit operation aborts with `ValueError: min() arg is an empty sequence` when `member_spans` resolution yields an empty list.  
**Cause:** `_classify_insert_path` treated empty `member_spans` as a single-line case and returned `"fast"`; the caller then ran `origin_span = min(member_spans, key=...)` unguarded.  
**Fix:** Empty `member_spans` → `"htmlbox"`. The fast path requires an anchor span for `insert_text` origin; without one there is no valid fast path.  
**File:** `model/pdf_model.py:100–101`.

---

## Click-to-edit causes visible glyph-size jump (no-jump UX)

**Area:** `view/text_editing.py` — `PreviewBackedInlineTextEditor`, `TextEditManager.create_text_editor`  
**Symptom:** The moment the user clicks a text span to edit it, glyphs appear to jump — they look visibly larger or smaller in the editor than in the underlying PDF, and the editor box does not match the PDF bbox.  
**Cause:** Multiple compounding geometry errors:
1. Qt's `QFont.setPointSizeF(pdf_size)` renders at `pdf_size × screen_dpi/72` widget-px, while PyMuPDF renders at `pdf_size × render_scale` scene-px; these diverge at any `render_scale ≠ screen_dpi/72` (always wrong on 96-DPI Windows at any scale other than ~1.33).
2. The editor widget had Qt-default frame borders and viewport margins, adding several extra pixels to the visual size.
3. `configure_render_context` re-called `setFixedSize` from the rect dimensions, overwriting the carefully-sized initial frame.
4. Rotated targets (90°/270°) did not swap width/height in the preview context, so the editor appeared with transposed dimensions.
5. Paragraph-mode editors used the full block-bbox height rather than the wrapped-content height, producing an oversized grey void below the text.  
**Fix:**
- `_display_font_pt(pdf_font_size, render_scale)` computes DPI-corrected widget point size: `pdf_font_size × render_scale × 72 / logical_screen_dpi`.
- `PreviewBackedInlineTextEditor.__init__` zeroes all Qt frame/viewport/margin extras (`setFrameStyle(0)`, `setViewportMargins(0,0,0,0)`, `document().setDocumentMargin(0.0)`, `setContentsMargins(0,0,0,0)`) and hides the cursor until first keypress.
- A `freeze_first_frame(image)` method stamps the very first preview frame; `paintEvent` draws the frozen frame (and the MuPDF live preview) instead of any Qt text painting, so the initial visual exactly matches the surrounding PDF.
- `configure_render_context` only calls `setFixedSize` when the editor has no explicit frame yet (`width <= 1`), so the create-time geometry is not overwritten on subsequent render-context updates.
- For rotated targets (90°/270°), `create_text_editor` computes swapped `editor_width_px` / `editor_height_px` from the rect before calling `_compute_editor_proxy_layout`.
- Paragraph-mode `create_text_editor` measures actual wrapped-content height via `_measure_text_content_height_px` (a `QTextDocument` probe) and uses that instead of the block-bbox height.  
**File:** `view/text_editing.py`

---

## `insert_htmlbox` with default `scale_low` can produce inconsistent vertical metrics across preview and commit

**Area:** `view/text_editing.py` — `PreviewRenderer.render`  
**Symptom:** Preview image glyph height appears slightly different from committed glyph height when the same CSS is applied via `insert_htmlbox` in both paths, producing a subtle shift on first keystroke.  
**Cause:** `insert_htmlbox` has a `scale_low` parameter that controls minimum font scaling; the default allows MuPDF to scale down small glyphs, which can change layout metrics compared to the commit path.  
**Fix:** Pass `scale_low=1` to `insert_htmlbox` in `PreviewRenderer.render` so preview metrics match commit-path metrics exactly.  
**File:** `view/text_editing.py` — `PreviewRenderer.render`

---

## Block outlines in edit-text mode overlap with inline editor affordance

**Area:** `view/pdf_view.py` — `_draw_all_block_outlines`, `create_text_editor` / `_finalize_text_edit`  
**Symptom:** When a text block is being actively edited, its outline rect remains visible behind the editor, producing a confusing double-border or a block outline peeking around the editor widget.  
**Cause:** `_draw_all_block_outlines` was called for all visible blocks, including the block currently being edited.  
**Fix:** Suppress block outline drawing for the actively-edited target while an inline editor is open; restore the outline on finalization.  
**File:** `view/pdf_view.py`

---

## Editor font-size combo and Qt widget font can drift after user changes size mid-edit

**Area:** `view/text_editing.py` — `TextEditManager.on_edit_font_size_changed`  
**Symptom:** User picks a different font size in the size combo during an edit; the editor glyphs do not visually update, or they update to the wrong size.  
**Cause:** The size-change handler recomputed widget point size through `_display_font_pt` (DPI-corrected), but the size combo represents on-screen point size directly (not PDF points). Applying DPI correction again double-scaled the size.  
**Fix:** In `on_edit_font_size_changed`, apply the combo's size value directly via `font.setPointSizeF(size)` without DPI correction, since the combo already holds the screen-space size.  
**File:** `view/text_editing.py`

---

## Paper size matching tie-break selects wrong size on precision edge

**Area:** `src/printing/layout.py` — `match_standard_paper_size`  
**Symptom:** A 841.9 × 595.3 pt source (A3) matches both A3 and A4 within ±3pt tolerance. The function returned the wrong one.  
**Cause:** The matching loop used `<=` on distance comparison, allowing ties to survive, and continued iterating without an explicit tie-break strategy.  
**Fix:** Use strict `<` instead of `<=`, so the first matching size is returned and later equally-close candidates are rejected.  
**File:** `src/printing/layout.py` — `match_standard_paper_size`

---

## Form XObject images not discovered by `page.get_images(full=True)`

**Area:** `model/pdf_content_ops.py` — `discover_native_image_invocations`  
**Symptom:** Some PDFs (e.g., Awareness.pdf) contain images embedded inside Form XObjects. These images do not appear in objects mode and cannot be selected/rotated.  
**Cause:** `page.get_images(full=True)` only scans the main page content stream. Images inside Form XObjects (referenced via indirect `/XObject /Form` entries) are not included.  
**Fix:** Add a secondary pass iterating `page.get_xobjects()` to enumerate all XObject dict entries, identify image-type XObjects, and parse their content streams for embedded images. Use a third pass to discover Form-nested images by walking form `/Resources /XObject` entries.  
**File:** `model/pdf_content_ops.py` — `discover_native_image_invocations`

---

## Form-space to page-space coordinate transform analytical solution is brittle

**Area:** `model/pdf_content_ops.py` — `form_rect_to_stream_cm`  
**Symptom:** A form XObject's `cm` matrix (coordinate transformation matrix) relates form-user-space (y-up, bottom-left origin) to page-fitz-space (y-down, top-left origin). Deriving the affine transformation analytically fails when the form's bbox contains negative coordinates or the transformation includes rotation/shearing.  
**Cause:** Analytical approaches (matrix inversion, corner-to-corner mapping) assume rectilinear transforms; rotated or sheared forms produce indeterminate systems.  
**Fix:** Use empirical component-wise recovery: apply the transform to the form's four corners, measure the resulting page-space bbox, and solve for individual affine components (sx, sy, a, b, c, d, e, f) from the correspondence between form corners and page-space results. Return `None` for non-rectilinear cases (rotated/sheared forms cannot be safely edited).  
**File:** `model/pdf_content_ops.py` — `form_rect_to_stream_cm`

---

## Float rotation angle truncated to int on object hit-test retrieval

**Area:** `view/pdf_view.py` — `_hit_test_objects`, `ObjectHitInfo`  
**Symptom:** A user rotates an object to 25°. On the next mouse move, the object's rotation jumps to 24° or reverts partway.  
**Cause:** `ObjectHitInfo.rotation` was stored as `int(native_hit.rotation)`, truncating fractional angles. Each subsequent drag-move re-fetched the object and re-truncated, losing precision with every interaction.  
**Fix:** Store rotation as `float(native_hit.rotation)` in `ObjectHitInfo` and throughout the drag pipeline; only round to cardinal angles (0°/90°/180°/270°) when explicitly snapping to grid.  
**File:** `view/pdf_view.py` — `ObjectHitInfo` class, hit-test retrieval path

---

## Character-level run assignment fails for overlapping text lines

**Area:** `model/pdf_model.py` — `get_chars_in_run`  
**Symptom:** In dense PDFs with overlapping lines, a character's hit-test centre falls within the y-span of the wrong line's glyphs, and the character is assigned to the wrong run.  
**Cause:** The centre-in-bbox proximity test applied ±0.5pt tolerance on both x and y axes uniformly. Overlapping lines have glyphs whose y-centres fall within both lines' y-ranges, so they falsely passed the y-tolerance check for the wrong line.  
**Fix:** Apply asymmetric tolerance: tight on the cross-axis (perpendicular to reading direction; ±0.1pt for y in horizontal text) to reject glyphs from other lines, and loose on the reading axis (±0.5pt for x in horizontal) to accommodate natural inter-character spacing.  
**File:** `model/pdf_model.py` — `get_chars_in_run`

---

## Context menus and dialogs stay light when QSS is window-scoped
**Area:** `view/theme.py`, `view/pdf_view.py`, `controller/pdf_controller.py`
**Symptom:** After applying a theme via `QMainWindow.setStyleSheet(...)`, modal dialogs and right-click context menus kept the native light palette (white-on-white / dark-on-dark, unreadable under the dark theme).
**Cause:** Top-level `QMenu`s and `QDialog`s are not children of the main window in the widget tree, so a window-level stylesheet never reaches them.
**Fix:** Apply the themed QSS once at the `QApplication` level (`QApplication.instance().setStyleSheet(build_qss(name))`) on startup and on theme switch. Keep an explicit `QDialog`/`QMenu` rule in `build_qss`. Remove all per-widget color `setStyleSheet` calls so nothing overrides the global sheet.
**File:** `view/pdf_view.py` (`__init__`), `controller/pdf_controller.py` (`set_theme`)

## Ribbon tab QSS leaks onto the sidebar tab widget
**Area:** `view/theme.py`
**Symptom:** Styling the ribbon tabs also restyled the left sidebar tabs (縮圖/搜尋/註解列表/浮水印列表).
**Cause:** Bare `QTabBar::tab` / `QTabWidget::pane` selectors match every tab widget in the app.
**Fix:** Scope every tab rule by object name (`QTabWidget#ribbonTabs`, `QTabWidget#sidebarTabs`, `QTabBar#documentTabBar`) and assign those object names in the view. A test asserts no bare `QTabBar::tab` / `QTabWidget::pane` rule appears in the built QSS.
**File:** `view/theme.py` (`build_qss`)

## Printing once permanently mutated the printer's per-user defaults
**Area:** `src/printing/platforms/win_driver.py`, `src/printing/print_dialog.py`
**Symptom:** Adjusting anything in the native `屬性` dialog (or just printing once) changed the printer's defaults for every later job and every other app.
**Cause:** `open_printer_properties` wrote the chosen DEVMODE as the per-user default via `SetPrinter`/`SetPrinterW` level 9. Level 9 = `PRINTER_INFO_9` = the persistent per-user default — that *is* the global mutation.
**Fix:** Make settings job-scoped. The dialog hands the captured DEVMODE back as a base64 string (JSON-safe across the helper-subprocess `job.json` boundary), the dialog injects it only at submission, and `print_pdf` applies it for that job by writing level 9 then restoring the previous default in a `finally`. Treat the apply as "applied" only on a confirmed write, only after the original was captured (so a successful apply can always be undone), and log a failed restore loudly instead of swallowing it.
**File:** `win_driver.py` (`_print_with_scoped_devmode`, `_persist_devmode_buffer_user_defaults`), `print_dialog.py` (`_build_submission_options`, `accept`)

## extra_options must be JSON-serializable (no raw bytes)
**Area:** `src/printing/helper_protocol.py`, `src/printing/platforms/win_driver.py`
**Symptom:** Putting a raw DEVMODE `bytes` object into `PrintJobOptions.extra_options` crashes every Windows print job with `TypeError: bytes is not JSON serializable`.
**Cause:** The real job is dispatched to an out-of-process helper; `PrintHelperJob.to_json_dict()` → `json.dumps(...)` serializes every option, including `extra_options`. Raw bytes have no JSON representation.
**Fix:** Carry binary as a base64 ASCII string under `extra_options["devmode_buffer"]`; decode back to bytes only inside the helper process where the `QPrinter` is created. Keep `extra_options` typed `dict[str, str]`. Centralized in `_encode_devmode_b64` / `_decode_devmode_b64`.
**File:** `win_driver.py` (`_encode_devmode_b64`, `_decode_devmode_b64`, `print_pdf`)

## GDI ignores mid-job page-layout changes; mixed-media must be split
**Area:** `src/printing/qt_bridge.py`, `src/printing/platforms/win_driver.py`
**Symptom:** A PDF with mixed page sizes/orientations printed every page on the first page's media on a real Windows printer, even though per-page `setPageLayout` worked for PDF export.
**Cause:** `QPainter.begin()` fixes the device media; subsequent `printer.setPageLayout(...)` + `newPage()` are honored by Qt's PDF writer but ignored by the Windows GDI printer DC.
**Fix:** `qt_bridge.raster_print_pdf` keeps per-page layout (correct for PDF export and within one uniform group). For the GDI spooler, `win_driver._raster_split_or_direct` pre-splits the job into one spooler job per contiguous uniform-layout group. Multi-copy collated jobs loop the whole document in order across groups; uncollated jobs use one pass with `copies=N` per group. These jobs are not atomic (a separate spool job per group cannot be recalled) — a mid-job failure reports how many pages were already spooled.
**File:** `win_driver.py` (`_split_by_layout`, `_print_layout_groups`)

## Windows full-DPI raster spools are huge and slow
**Area:** `src/printing/platforms/win_driver.py`, `src/printing/qt_bridge.py`
**Symptom:** Jobs sat in the spooler far longer than Acrobat; a 10-page A4 doc produced an enormous EMF spool.
**Cause:** Windows has no vector/direct-PDF path; every page is a full-resolution `QImage` blitted at `dpi` (default 300) onto a `QPrinter(HighResolution)` DC. An A4 page at 300 DPI is ~26 MB raw.
**Fix:** Cap the effective raster DPI for the real spooler path (`_WIN_MAX_RASTER_DPI = 150`); PDF-output/virtual targets keep full DPI. The cap composes with the `normalized()` floor (72), so the Windows spooler range is [72, 150]. (A true vector path remains future work.)
**File:** `win_driver.py` (`_raster_split_or_direct`, `_WIN_MAX_RASTER_DPI`)

## QPrinter.setPageLayout() silently drops the page SIZE on the Windows GDI spooler
**Area:** `src/printing/qt_bridge.py`
**Symptom:** Per-page size still failed after the layout-split fix: a mixed A3/A4 job printed every page on the printer's default media (e.g. 2× A3), even though orientation switched per page and PDF export was correct. The split classified pages correctly (`a3`/`a4`) and Qt's PDF writer honoured it — only the real GDI device ignored the size.
**Cause:** `_set_page_layout` did `layout = printer.pageLayout(); layout.setPageSize(...); printer.setPageLayout(layout)`. On Windows, `QPrinter.setPageLayout()` applies the orientation but **silently fails to apply the page size** to the device — `printer.pageLayout().pageSize()` stays at the printer default. (Confirmed live: after `setPageLayout` an A4 request read back as A3; `printer.setPageSize(QPageSize(A4))` read back as A4.) That is exactly why orientation looked fixed while size never changed.
**Fix:** Use the dedicated setters: `printer.setPageSize(page_size)` + `printer.setPageOrientation(orientation)`. Both reach the GDI device (verified on a real A3/A4 printer) and work for PDF output too. Regression-guarded by `test_set_page_layout_actually_applies_page_size` (models the Windows quirk) and `test_set_page_layout_applies_size_on_real_printer` (live printer, skipped if none).
**File:** `qt_bridge.py` (`_set_page_layout`)

## Auto XREF repair on open makes the document memory-backed
**Area:** `model/pdf_model.py` (`open_pdf`, `_repair_doc_xref_in_memory`)
**Symptom:** After opening a PDF whose xref MuPDF had to rebuild, the active `doc.name` is `""` and save-to-original takes the full-rewrite path instead of an incremental update.
**Cause:** When PyMuPDF flags `doc.is_repaired`, `open_pdf` round-trips the document through `tobytes(...)` and reopens it from bytes, so the doc is no longer file-backed (`doc.name` is empty). `save_as`/`_full_save_to_path` key "save back to original" off `doc.name == original_path`, which no longer holds.
**Fix:** Intended, not a bug — a repaired document **cannot** be saved incrementally (`can_save_incrementally()` is False on it), so a full rewrite to the original path is the correct, safe outcome. Guard auto-repair so it runs only when `is_repaired` is set, keeping healthy files file-backed (and incremental-save-capable). Reading `is_repaired` is free; the round-trip is paid once, only for damaged files.
**File:** `model/pdf_model.py` (`open_pdf`, `_doc_needs_xref_repair`, `_repair_doc_xref_in_memory`)

## On-open XREF repair must not use `deflate=True` (20× cost on large files)
**Area:** `model/pdf_model.py` (`_repair_doc_xref_in_memory`)
**Symptom:** Auto-repairing a large damaged PDF on open froze the UI for seconds — a 235 MB image-heavy file took ~4.9 s; extrapolated to the 512 MB open cap that is ~10 s.
**Cause:** The in-memory round-trip used `doc.tobytes(garbage=1, deflate=True)`. `deflate=True` re-compresses **every** stream (~20 ms/MB), which is wasted work on the already-compressed/incompressible image data that dominates large PDFs — it shrank nothing (117.6 MB → 117.6 MB) yet cost ~9× the time. The round-trip's only job is to bake in MuPDF's rebuilt xref, which `tobytes` does regardless of compression.
**Fix:** Drop `deflate=True` (use `tobytes(garbage=1)`); a fresh, internally-consistent xref still results and `is_repaired` still clears on reopen. Cost falls to ≈2.5 ms/MB (pure incompressible image) – ≈5 ms/MB (mixed content), i.e. ~1.3–2.6 s worst case at the 512 MB cap. Validated on a real damaged copy of `test_files/test-large-file.pdf` (47 MB, 402 pages): repaired on open in **240 ms** (5.1 ms/MB), `is_repaired` cleared, page count and mid-page text byte-identical to the healthy file. `deflate=False` copies existing streams as-is — it does **not** decompress them, so output size and memory are unchanged. Stream compression belongs on an explicit full save, not on every open. Text-heavy PDFs are object-count-bound rather than stream-bound, so deflate is ~neutral there; real 200 MB+ files are image-heavy, which is exactly where the win lands.
**File:** `model/pdf_model.py` (`_repair_doc_xref_in_memory`)

## On-open XREF repair must NOT round-trip an encrypted document (silent password/permission loss)
**Area:** `model/pdf_model.py` (`open_pdf`, `_repair_doc_xref_in_memory`)
**Symptom:** Opening a PDF that is **both encrypted and damaged**, then saving it back, silently dropped the password / owner restrictions — the saved file opened with no password.
**Cause:** `doc.tobytes()` on an authenticated encrypted document emits a **decrypted** PDF. The auto-repair round-trip therefore reopened a `needs_pass=0` doc, and a later full save (`encryption=KEEP`) had nothing to keep. Round-tripping a damaged encrypted doc can also emit broken streams (observed `MuPDF error: aes padding out of range` during `tobytes`). Detection is subtle: after `authenticate()` `is_encrypted` flips to False while `needs_pass` STAYS 1 (and reading it on the authenticated handle clobbers the crypt key, R9 M9-1), and an owner-password-only PDF (empty user password) opens with both already False — so neither flag is a safe or sufficient signal in the repair branch.
**Fix (two parts):** (1) Gate the round-trip on `not _doc_is_encrypted(doc)`, where `_doc_is_encrypted` reads the trailer's encryption string `(doc.metadata or {}).get("encryption")` — it stays populated after authentication and is set even for owner-only encryption, making it the reliable "was encrypted on disk" signal. `metadata` is only read on the damaged path (gated behind `is_repaired`), so healthy files pay nothing. (2) **The full-save path must explicitly pass `encryption=fitz.PDF_ENCRYPT_KEEP`** — skipping the in-memory round-trip alone is not enough, because the repaired doc still full-rewrites on save (it can't save incrementally) and `save()`'s default decrypts (see the next entry). An encrypted+damaged doc keeps MuPDF's in-memory-repaired (still encrypted, file-backed) document; save-back then does a full rewrite with KEEP, which yields a clean xref (`is_repaired` clears on reopen) **and** preserves the password — verified end-to-end through the real `save_as` (`needs_pass=1`, `authenticate→2`).
**File:** `model/pdf_model.py` (`open_pdf`, `_doc_is_encrypted`, `_full_save_to_path`, `save_as`)

## PyMuPDF `doc.save()` defaults `encryption=PDF_ENCRYPT_NONE` — a plain full save *decrypts*
**Area:** `model/pdf_model.py` (`_full_save_to_path`, `save_as`)
**Symptom:** Saving (full-rewrite, not incremental) an encrypted-and-authenticated document produced an **unencrypted** file — the password/permissions were silently dropped. Affected "Save As" of any encrypted PDF and save-back of any repaired (incremental-incapable) encrypted PDF.
**Cause:** `Document.save(...)` and `tobytes(...)` take `encryption=` defaulting to **`PDF_ENCRYPT_NONE` (1)**, *not* `PDF_ENCRYPT_KEEP` (0). `inspect.signature(fitz.Document.save).parameters["encryption"].default == 1`. So `self.doc.save(path, garbage=0)` with no explicit `encryption=` actively re-writes the doc with no encryption. (Incremental save — `save(..., incremental=True)` — is **not** exempt either, contrary to an earlier assumption: the default `encryption=NONE` conflicts with incremental and *raises* — see the dedicated incremental entry below.)
**Also hits live editing, not just save:** the same default bit every *live-doc round-trip* (`self.doc = fitz.open(self.doc.tobytes(...))`). Found one at a time across reviews — `_maybe_garbage_collect()` (every 20 edits) and `_repair_active_doc_in_memory()` (error-recovery fallback for damaged docs) — each silently decrypting the live doc in memory (`(doc.metadata or {}).get("encryption")` going `'Standard V5 R6 256-bit AES'` → `None`), so the next save dropped the password even with the save paths fixed.
**Fix (structural, not per-call):** There are now **two serialization chokepoints**, each of which always injects `encryption=fitz.PDF_ENCRYPT_KEEP`, so no call site spells the kwarg itself. (1) Disk/stream writes go through `_save_doc(doc, target, *, garbage=, incremental=)` — covers `_full_save_to_path` both branches, the `save_as` full-save / temp-overwrite / **incremental** branches, and the doc-level snapshot capture. (2) In-memory round-trips go through `_roundtrip_live_doc(garbage=, deflate=)`, which serializes with `encryption=KEEP`, re-authenticates the reopened handle (`_reauthenticate_if_needed`, using the in-memory `DocumentSession.password`), and opens the new handle before closing the old so a failed round-trip leaves the live doc intact. A regression test (`test_live_doc_roundtrips_preserve_encryption`) AST-scans the module and fails on any **direct** `self.doc.tobytes(...)` / `self.doc.save(...)` lacking `encryption=` — a backstop for code that bypasses the two funnels. KEEP preserves whatever the source had (including "no encryption"), so it is always safe here. Export paths (`new_doc.save`, `pix.save`) are deliberately new documents and out of scope.
**Known residual (now closed for password loss):** the doc-level snapshot path was the last instance of this invariant and is fixed in the entry below; page-level snapshots never lost the password (in-place restore). What remains is only in-memory plaintext snapshot bytes — a defense-in-depth note, not a save-back hole.
**File:** `model/pdf_model.py` (`_save_doc`, `_roundtrip_live_doc`, `_full_save_to_path`, `save_as`, `_maybe_garbage_collect`, `_repair_active_doc_in_memory`)

## Reopen-after-save must re-authenticate or the live session is bricked (once encryption is preserved)
**Area:** `model/pdf_model.py` (`_full_save_to_path`, `save_as`, `_reopen_doc_after_save`)
**Symptom:** After saving back an encrypted+damaged PDF (now that `encryption=KEEP` keeps the password), the in-editor document went dead — `model.doc[0].get_text()` raised `ValueError: document closed or encrypted`, nothing rendered, no further edits — until the file was closed and reopened with the password.
**Cause:** The save-over-open-file paths write to a temp file, **close** the live (authenticated) doc to release the Windows file lock, copy the temp over the original, then `self.doc = fitz.open(path)`. Once the saved file is encrypted again, that reopened handle is locked (`needs_pass`), and nothing re-authenticated it — `DocumentSession` did not persist the password (`open_pdf` authenticated and discarded it). Before encryption was preserved, the reopened file was decrypted, so the bug was masked.
**Fix:** Persist the open-time password on `DocumentSession.password` (in-memory only; the decrypted content already lives in RAM, so exposure is marginal — never logged or written to disk). Route both reopen-after-save points through `_reopen_doc_after_save`, which re-authenticates with `self.password` when the reopened doc `needs_pass`. Verified: 170/170 encrypted save-backs preserve content (live + on-disk) and leave the live doc usable.
**Gotcha:** Do **not** assert `needs_pass == 0` to test "usable". `needs_pass` stays **1** on an encrypted file *even after a successful* `authenticate()` — it reports "this file has a password", not "currently locked". The live-authenticated signal is `is_encrypted` flipping to **False**; the real guarantee is that content reads again (`get_text()` works). **But never READ `needs_pass` on a live authenticated handle either** - the read itself poisons the handle (see "Reading `needs_pass` on an authenticated handle blanks it", R9 M9-1).
**Benign noise:** Saving a *repaired* encrypted doc emits intermittent `MuPDF error: aes padding out of range` / `syntax error in content stream` on stderr (MuPDF re-serializing recovered encrypted streams). Verified harmless — content is byte-correct across 170 runs — but it is alarming uncaught noise; not suppressed globally (that would hide real errors).
**File:** `model/pdf_model.py` (`DocumentSession.password`, `_reopen_doc_after_save`)

## Undo/redo snapshots: only the *doc-level* path decrypts — page-level restores in place
**Area:** `model/pdf_model.py` (`_capture_doc_snapshot`, `_restore_doc_from_snapshot`, `_restore_page_from_snapshot`)
**Symptom:** Undo/redo of a *structural* edit on an encrypted doc left the live document decrypted, so the next save silently dropped the password — even after every save path and live-doc round-trip was already encryption-safe.
**Cause:** There are two distinct snapshot mechanisms, and only one was affected. **Doc-level** snapshots (`SnapshotCommand` for structural ops) *replace the live handle*: `_restore_doc_from_snapshot` does `self.doc = fitz.open("pdf", snapshot_bytes)`, and `_capture_doc_snapshot` serialized with `save()`'s decrypting default — so restoring an undo swapped in a `needs_pass=0` doc. **Page-level** snapshots (`_restore_page_from_snapshot`) *mutate the still-encrypted live doc in place* via `insert_pdf`/`delete_page` — they never replace the handle, so the live doc keeps its encryption and a save-back keeps the password (verified `needs_pass=1`); the implementer's earlier "page-level needs full re-encryption logic to keep the password" framing was inaccurate for the save-back guarantee.
**Fix:** Capture the doc-level snapshot with `encryption=fitz.PDF_ENCRYPT_KEEP`, and re-authenticate the reopened handle in `_restore_doc_from_snapshot` via `_reauthenticate_if_needed` (reusing the in-memory `DocumentSession.password`). No-op for unencrypted docs. Verified end-to-end: capture→restore→save_as on an encrypted doc keeps `metadata.encryption`, leaves the live doc usable, and reopens at `needs_pass=1` / `authenticate→2`. Page-level capture is left untouched (it saves a fresh `insert_pdf` tmp doc, structurally unencrypted — KEEP would be a no-op there).
**Residual (tracked, not a password bug):** page-level snapshot *bytes* held in the undo history are plaintext in memory. This is the same exposure class as the already-decrypted live document, never reaches disk, and does not affect the saved file's encryption. Encrypting them at rest would need real re-encryption (method + permissions + both keys, of which the session holds only the one password the user typed) — deferred to a separate task.
**File:** `model/pdf_model.py` (`_capture_doc_snapshot`, `_restore_doc_from_snapshot`)

## On-open XREF repair peak memory is ~1.15× file size (one serialization buffer), not 2×
**Area:** `model/pdf_model.py` (`_repair_doc_xref_in_memory`)
**Symptom:** Concern that the in-memory round-trip (`tobytes` → reopen) holds two full copies of a large PDF at once (~2× file size resident).
**Cause:** Measured on the real 47 MB damaged file (psutil RSS): the **original** file-backed doc adds only ~4.7 MB after open (MuPDF streams object data lazily from disk even after repairing the xref), the `tobytes(garbage=1)` buffer is ~1× file size (47.6 MB), and `fitz.open("pdf", buf)` reads lazily from that **same** buffer — reopening adds nothing measurable. Peak ≈ **+54 MB ≈ 1.15× file size**, dominated by the single unavoidable serialization buffer.
**Fix:** No code change needed. The ~1× buffer is inherent to any in-memory round-trip; closing the original doc before reopen saves only ~4.7 MB (not worth giving up the "open never fails" fallback ordering), and a temp-file round-trip would cut the buffer but break the documented/tested memory-backed contract and add temp-file lifecycle risk. At the 512 MB open cap the transient is ~590 MB above baseline — bounded and acceptable for a one-time, damaged-file-only op.
**File:** `model/pdf_model.py` (`_repair_doc_xref_in_memory`)

---

## Search tab restore must persist completed results, not just the query

**Area:** `controller/pdf_controller.py`, `view/pdf_view.py`
**Symptom:** Switching away from a tab after a completed search could restore the query text but leave the result list empty when the tab was revisited.
**Cause:** The controller treated a finished-but-not-yet-cleaned-up worker like an in-flight search and cleared the active session state during tab changes.
**Fix:** Track whether the current search has actually finished. Only an active partial search gets cleared on cancel; a completed search keeps its accumulated hits and is restored from the per-session `search_state`.
**File:** `controller/pdf_controller.py`, `view/pdf_view.py`

## Print path must not double-stamp watermark overlays

**Area:** `model/tools/watermark_tool.py`, `controller/pdf_controller.py`, `src/printing/subprocess_runner.py`
**Symptom:** Watermark pages were eligible for both the controller-side print snapshot overlay path and the helper subprocess watermark stamping path, causing print output to be stamped twice.
**Cause:** `WatermarkTool.needs_page_overlay(...)` ignored the render purpose and treated print the same as on-screen/view rendering.
**Fix:** Return `False` for `purpose == "print"` so the helper subprocess remains the single stamping path for printed output. The subprocess runner heartbeat now also refreshes activity on every stdout chunk so heartbeat lines do not trip the stall watchdog.
**File:** `model/tools/watermark_tool.py`, `src/printing/subprocess_runner.py`

## OCR workers must read from a snapshot, not the live doc

**Area:** `controller/pdf_controller.py`, `model/tools/ocr_tool.py`
**Symptom:** OCR can race live document mutations or apply page_done spans to the wrong tab if the active session changes mid-run.
**Cause:** A background OCR worker that reads `model.doc` directly can outlive a session switch, and queued cross-thread signals posted before a cancel are still delivered afterward (same gotcha as the search worker).
**Fix:** Capture snapshot bytes on the GUI thread, pass them into `_OcrWorker`, let `OcrTool.ocr_pages(..., doc=...)` render from that override. Every worker signal carries a generation token — `cancel_ocr()` bumps `_ocr_gen` *before* `request_cancel()` so already-queued emissions are dropped by the handlers; `page_done` is additionally dropped unless the active session still matches `_ocr_session_id`.
**File:** `controller/pdf_controller.py`, `model/tools/ocr_tool.py`

## Cooperative OCR cancellation: per-page only
**Area:** controller/pdf_controller.py _OcrWorker
**Symptom:** Cancel appears to hang during a long page
**Cause:** request_cancel() is checked between pages, not inside a single fitz call
**Fix:** Accepted design. A slow page completes before cancel takes effect.
**File:** controller/pdf_controller.py:217-266 (`_OcrWorker`; `request_cancel` at 240, per-page check at 251-253)

## Adaptive toolbar preset must use measured width, not window state
**Area:** `view/pdf_view.py` — `_update_toolbar_style`
**Symptom:** Toolbar shows icon-only on a wide restored window, or icon+text on a narrow maximized window (e.g. snapped to half-screen).
**Cause:** An earlier implementation keyed the ribbon preset off `isMaximized()` / `isFullScreen()` instead of actual available width. Window state does not correlate with space.
**Fix:** Measure the widest ribbon toolbar's `sizeHint().width()` once (cached in `_ribbon_text_min_width`), compare against `toolbar_tabs.width()` on every resize. Listen via `eventFilter` on `toolbar_tabs` (not `resizeEvent` on the main window) so child-only width changes are caught.
**File:** `view/pdf_view.py`

## Toolbar preset stale after fullscreen or theme change
**Area:** `view/pdf_view.py` — `_update_toolbar_style`, `exit_fullscreen_ui`, `apply_theme`
**Symptom:** After exiting fullscreen, the toolbar stays in icon-only mode even though the window is wide. Or after switching theme, buttons overflow because the cached width threshold no longer matches themed padding.
**Cause:** `_update_toolbar_style` skips work when `_toolbar_container` is hidden (correct), but the cached `_toolbar_last_preset` then blocks recomputation after the toolbar is re-shown. Theme QSS changes `QToolButton` padding, invalidating the pre-theme `sizeHint` measurement.
**Fix:** `exit_fullscreen_ui` clears `_toolbar_last_preset` and schedules a deferred `_update_toolbar_style` via `QTimer.singleShot(0, ...)`. `apply_theme` calls `_recompute_ribbon_text_min_width()` after setting the stylesheet.
**File:** `view/pdf_view.py`

## Qt QSS has no box-shadow or CSS transitions
**Area:** `view/theme.py`, `view/pdf_view.py`
**Symptom:** Attempting `box-shadow:` / `transition:` in `build_qss` does nothing (silently ignored), so "elevation" and "smooth state changes" never appear.
**Cause:** Qt Style Sheets implement a CSS *subset* — neither `box-shadow` nor `transition`/animation properties exist.
**Fix:** For real shadows use a `QGraphicsDropShadowEffect` in code (`PDFView._apply_chrome_shadow`), applied to a container that does **not** hold the heavy `QGraphicsView` (avoids render-path interaction). Re-apply only its `setColor(...)` on theme switch (the hue is theme-dependent); guard with `isinstance(..., QGraphicsDropShadowEffect)` so the effect is created once, not leaked per switch. For "smooth feedback", differentiate `:hover` / `:pressed` / `:focus` as distinct *static* states instead.
**File:** `view/pdf_view.py` (`_apply_chrome_shadow`), `view/theme.py` (`build_qss`)

## QColor() cannot parse `rgba(r,g,b,a)` float-alpha strings
**Area:** `view/theme.py` — `_parse_qcolor`
**Symptom:** Feeding an interaction/shadow token like `rgba(40,28,72,0.18)` straight into `QColor(str)` yields an **invalid** colour (`isValid() == False`), so the drop shadow renders as nothing.
**Cause:** `QColor`'s string constructor accepts `#rrggbb`, `#aarrggbb`, and named colours, but not the CSS `rgba(...)` functional form with a 0–1 float alpha (those tokens were authored for CSS in `colors.css`).
**Fix:** `_parse_qcolor` detects the `rgba(...)` form, splits the four components, and scales the float alpha to 0–255 (`int(round(a*255))`); hex/named values fall through to `QColor(str)`, with a final opaque-ish black fallback for unparseable input.
**File:** `view/theme.py`

## Focus rings must be colour-only to avoid layout shift
**Area:** `view/theme.py` — `build_qss`
**Symptom:** Adding a border on `:focus` to a control that has no base border makes the content jump by the border width each time it gains/loses focus.
**Cause:** A QSS border participates in box metrics; introducing it on `:focus` changes the widget's content rect.
**Fix:** Give the control a base `1px` border at rest and only **recolour** it to `accent` on `:focus` (inputs/combos/buttons already carry a 1px line border). Skipped focus rings on `QToolButton` (no base border) to avoid perturbing the measured ribbon width used by the adaptive toolbar.
**File:** `view/theme.py`

## Free-function extraction silently bypasses method monkeypatching
**Area:** model/pdf_text_edit.py, model/pdf_object_ops.py (god-module decomposition seams)
**Symptom:** After extracting a method `_foo` into a free function `_foo(model, ...)`, a test that does `monkeypatch.setattr(model, "_foo", ...)` and asserts the patch fired starts failing — the patch never intercepts.
**Cause:** The original inter-method call was `self._foo(...)` (a bound-method lookup that honours instance/class monkeypatching). A naive transform rewrites sibling calls to the *local* free function `_foo(model, ...)`, which resolves at module scope and never consults `model._foo` — so the monkeypatch is invisible. `test_edit_text_helpers.test_prepush_growth_branch_does_not_raise_name_error` patches `_push_down_overlapping_text` exactly this way.
**Fix:** Use a UNIFORM `self.` → `model.` transform (every inter-method call dispatches through the PDFModel delegating wrapper), and keep a wrapper on PDFModel for *every* moved method the test net pokes — not only the public verbs. Calls that were already bare module-level (e.g. `_classify_insert_path`, `_EditTextResolveResult(...)`) stay bare. Verify by grepping the test suite for `monkeypatch.setattr(... , "_<moved>"` and for `model._<moved>(` / direct `from model.pdf_model import _<moved>` before deciding move-vs-wrapper.
**File:** `model/pdf_text_edit.py` (wrappers in `model/pdf_model.py`)

## Helper-class extraction: getattr(self,…) and staticmethods escape the self.→self._view transform
**Area:** view/object_selection.py (R3.6 view seam); applies to any PDFView→manager extraction
**Symptom:** After moving methods into a `Manager(self._view)` helper, methods return wrong results (e.g. `_delete_selected_object` returns False) or `AttributeError: 'int' object has no attribute '_ensure_…'`.
**Cause:** A regex that rewrites `self.X → self._view.X` only matches *attribute* syntax. It misses (a) `getattr(self, "X")` / `setattr` / `hasattr` — the receiver `self` stays the manager but `X` lives on the view; and (b) a moved `@staticmethod` whose PDFView delegating wrapper, if generated as a normal `def f(self, …)`, breaks unbound `PDFView._f(arg)` calls (first positional arg binds to `self`).
**Fix:** (1) also rewrite `(get|set|has)attr(self,` → `…(self._view,` (verify none name a moved method first). (2) Make the wrapper for a moved staticmethod a `@staticmethod` delegating to `Manager._f(...)`. (3) Use a UNIFORM `self.→self._view.` transform (route inter-method calls through the PDFView wrappers too) so view-level `monkeypatch.setattr(PDFView, "_method"/instance, …)` in tests is honored — a direct `self._method` manager call silently bypasses it (same lesson as the R3.5 `_push_down_overlapping_text` monkeypatch).
**File:** `view/object_selection.py` (wrappers in `view/pdf_view.py`)

## Undo byte-budget must dedup by content, not id()
**Area:** model/edit_commands.py — `CommandManager._unique_byte_total` / `_dedup_top_snapshot_pair` / `_trim_undo_stack_if_needed`
**Symptom:** Undo history is evicted earlier than the 512 MiB budget should allow, even though the *distinct* snapshot bytes are well under budget — a correctness-looking "memory pressure" that silently shortens undo depth.
**Cause:** `_dedup_top_snapshot_pair` only aliases the **top two** commands' boundary bytes at push time. Byte-identical snapshots that are *non-adjacent* (e.g. a fresh `_capture_doc_snapshot()` that matches an earlier document state) remain distinct `bytes` objects. The budget accountant `_unique_byte_total` deduped by `id()`, so those distinct-but-identical objects were summed twice, inflating the figure past the cap and triggering eviction.
**Fix:** Dedup `_unique_byte_total` by **content** (`seen: set[bytes]`, membership-test the chunk itself). `bytes` are hashable and CPython caches the hash on the object, so it stays amortized-cheap even though `_trim_undo_stack_if_needed` recomputes the total inside its eviction `while` loop. Exact and leak-free — deliberately NOT a persistent `digest→bytes` intern map (that would keep evicted snapshots alive, since `bytes` aren't weak-referenceable). The hot-path adjacent aliasing in `_dedup_top_snapshot_pair` (real RAM sharing) is left intact.
**File:** `model/edit_commands.py`

## OCR invisible text changes doc.tobytes() without bumping render_revision
**Area:** controller/pdf_controller.py (`capture_worker_snapshot_bytes` cache) + controller/ocr_coordinator.py (`_on_ocr_page_done`)
**Symptom:** After the R4.2 worker snapshot-bytes cache landed, an OCR pass followed by a text search could miss the just-recognized text — the search worker received a snapshot serialized *before* OCR injected its text.
**Cause:** The snapshot cache keys on `(active_session_id, render_revision)`, reusing the page-render cache's invalidation token. That token is bumped (`_bump_render_revision` via `_invalidate_active_render_state`) only for mutations that change a *rendered page*. OCR's `apply_ocr_spans` inserts text with `render_mode=3` (invisible) — it changes `doc.tobytes()` (and therefore text extraction / searchability) but the rendered pixels are identical, so no render-revision bump occurs. The cache key never changes, so a stale pre-OCR snapshot is served on the next capture. `render_mode=3` appears ONLY in `apply_ocr_spans` (grep-verified), so OCR is the unique invisible-content mutation that affects a worker (search text-extraction).
**Fix:** `_on_ocr_page_done` calls `self._c._invalidate_worker_snapshot_cache()` immediately after `apply_ocr_spans`, dropping the cached bytes so the next capture re-serializes the post-OCR document. The render-visible mutation paths are already covered because `_bump_render_revision` also drops the cache. When adding any new doc mutation that is *render-invisible but worker-visible* (e.g. a future hidden-layer or metadata-driven search field), it must likewise invalidate the worker snapshot cache — keying on `render_revision` alone is not sufficient for such paths.
**File:** `controller/pdf_controller.py`, `controller/ocr_coordinator.py`

## Thumbnail threading: render off snapshot bytes, never the live doc — and watermarks vanish
**Area:** controller/thumbnail_coordinator.py (R4.3 hybrid async thumbnails)
**Symptom:** Two distinct hazards when moving thumbnail rasterization to a QThread: (1) a worker that renders `model.doc` directly races the GUI thread's mutations and hard-crashes (PyMuPDF documents are not thread-safe); (2) a worker that renders off `capture_worker_snapshot_bytes` produces thumbnails with NO watermarks on watermarked docs.
**Cause:** (1) `render_page_pixmap` reads the live `fitz.Document`. (2) Watermarks are *overlays* composed at render time via `apply_page_overlay` for `purpose in {"view","snapshot"}` — they are NOT baked into `doc.tobytes()`, so the snapshot bytes the worker opens have no watermark content. Annotations, by contrast, ARE in the bytes (rendered via `annots=True`), so they survive.
**Fix:** The worker opens its OWN `fitz` handle over the snapshot bytes (thread-safe, no live-doc access) AND the async path is taken only when the session has no view overlays — `_should_async` returns False when `controller.get_watermarks()` is non-empty, so watermarked sessions stay on the synchronous overlay-applying path. Keep the central `_safe_render_scale` clamp and `annots=True`/colorspace identical to the sync path so output is byte-identical.
**File:** `controller/thumbnail_coordinator.py`

## Overlay raster caching: only watermarks are overlays, and the cache key must capture base content (R4.1 design-note)
**Area:** model/tools/manager.py (`render_page_pixmap` overlay branch), model/tools/watermark_tool.py, controller `_render_revision`/`_render_cache`
**Symptom:** A planned per-tool-revision overlay raster cache, keyed on `(session,page,scale,dpr,wm_revision,annot_revision)`, would (a) do nothing for annotations and (b) render stale text under a watermark after an edit.
**Cause:** Two wrong premises. (1) Only `WatermarkTool` overrides `needs_page_overlay` (true for `purpose="view"`); `AnnotationTool` uses the base default `False` — annotations are *baked* into the doc and rendered by `get_pixmap(annots=True)`, NOT composited as overlays, so an `annot_revision` counter is meaningless for the overlay path. (2) The overlay branch composites `insert_pdf(base page) → draw watermark → get_pixmap`, so the raster includes the page's text/objects; a key that tracks only watermark state is incomplete and serves stale composites when base content changes. The only *complete* "render changed" signal is the controller's whole-session `_render_revision` (bumped at the ~25 `_invalidate_active_render_state` sites); model-side counters (`edit_count`, `rebuild_page`) are incomplete (miss rotation/annotations/watermarks).
**Fix:** Deferred (R4.1). Any future overlay cache must key on a *complete* invalidation signal. Keying on `_render_revision` is correct but redundant with the existing `_render_cache` (no within-revision win). A real cross-edit win needs *per-page* content-revision tracking wired across all ~25 invalidation sites (high stale-render risk) or a separate-canvas composite (must replicate page rotation + MediaBox origin + session colorspace sRGB/gray/CMYK, with no watermark pixel-parity gate). Treat overlay-vs-baked and key-completeness as the first questions for any render-cache work.
**File:** `plans/refactor-R4-performance-deferrals.md` (R4.1 STATUS block)

## Optimize-copy of an encrypted PDF must re-apply the password, or it ships unprotected
**Area:** model/pdf_optimizer.py (`save_optimized_copy` / `reapply_source_encryption`, R5.5)
**Symptom:** 另存為最佳化的副本 of a password-protected PDF produced an output that opened with NO password — a silent loss of confidentiality on a persistent, user-kept file (not a temp).
**Cause:** For an encrypted (`needs_pass`) live doc, `_resolve_file_backed_optimize_source` returns None (the `needs_pass` gate), so the working doc is built from `model.doc.tobytes(...)`, which defaults to `encryption=NONE` (decrypted). The optimized working doc was then saved with no encryption.
**Fix:** After the optimized file is written (and after any pikepdf post-packaging, which would itself strip encryption), `reapply_source_encryption` reopens the output and re-saves with the session password captured at open (`model.password`; `owner_pw == user_pw` because only one password is retained), the live doc's permission bits (`int(doc.permissions)` — the signed value round-trips exactly through fitz `save(permissions=...)`), and a method parsed from `metadata['encryption']` (AES-128/AES-256 sources keep theirs; RC4-40/RC4-128 sources and unrecognised strings get AES-256, so the copy is never RC4 and never weaker). Revision 2 (RC4-40) ignores /P bits 9-12 while the revision-6 copy obeys them, so for an R2 source each extended bit is set to match its governing bit (ISO 32000-1 Table 22: 12<-3 print, 10<-5 copy, 11<-4 modify, 9<-6 annotate) and the copy's effective permissions equal the source's; R3+ masks are kept as-is. Detection signal is `doc.needs_pass`: in PyMuPDF 1.27 it STAYS truthy after a successful `authenticate()` (it is `is_encrypted` that flips to False), so `needs_pass` is a reliable "file required a password" flag post-auth - but reading it on an authenticated handle blanks that handle (R9 M9-1); the live-doc gates therefore use `DocumentSession.auth_level` / `metadata['encryption']` instead, and `needs_pass` is read only on a fresh, not-yet-authenticated handle. Owner-password-only PDFs open with `needs_pass` False and are intentionally left as-is. The re-save is on a reopened handle of the *output file*, never `model.doc`, so the encryption AST guard does not flag it.
**File:** `model/pdf_optimizer.py`

## Print path wrote a fully decrypted PDF to disk; keep the temp encrypted + pass the password out-of-band
**Area:** controller/print_coordinator.py + src/printing/subprocess_runner.py + src/printing/helper_main.py (R5.1)
**Symptom:** Printing a password-protected PDF wrote a *fully decrypted* copy to `work_dir/input.pdf` (a real file in the temp dir) for the duration of the print job — an at-rest exposure of protected content.
**Cause:** `capture_worker_snapshot_bytes()` serializes with `PDF_ENCRYPT_NONE` (decrypted, by design — search/OCR consume the in-memory bytes), and the print worker wrote those bytes verbatim to disk.
**Fix (Option A):** The worker (`_encode_input_bytes`) re-encrypts the captured bytes with the session password (AES-256, `owner_pw==user_pw`) before the disk write, so the temp is never plaintext. The helper must then re-authenticate to rasterize, so the password is handed to it **out-of-band via the QProcess environment** (`PrintSubprocessRunner(helper_password=…)` → `PDF_EDITOR_PRINT_PASSWORD`), NOT via `job.json` — `job.json` lives in the same `work_dir`, so putting the password there would defeat the point (PDF + its password side-by-side at rest). `helper_main._build_snapshot_bytes(..., password=…)` authenticates the encrypted input in-memory; the decrypted print bytes never touch disk. Gotchas: (1) capture the password only when `model.doc.needs_pass` (owner-only/unencrypted docs have None); (2) keep the unencrypted no-watermark fast path returning the captured bytes verbatim (byte-identical) — only encrypted inputs change behavior; (3) all re-encrypt/auth `save`s are in `controller/`+`src/printing/`, outside `model/`, so the encryption AST guard is not involved; (4) a test that connects a Qt slot to capture the `prepared` job must hold a reference to the slot's owner or GC drops the signal silently.
**File:** `controller/print_coordinator.py`

## `Path.write_text` on Windows rewrites LF→CRLF — don't use it to "revert" a tracked file
**Area:** tooling / any transient edit-then-restore of a source file on Windows
**Symptom:** After editing a file in Python and writing the original string back, an in-memory `read_text() == original` check passes, yet `git status` still shows the file modified.
**Cause:** `Path.write_text`/`open(mode="w")` use `newline=None`, which translates `\n` → `os.linesep` (`\r\n`) on write; `read_text` translates `\r\n` → `\n` on read. So a round-trip through write_text converts an LF-committed file to CRLF on disk while the normalized string compare hides it.
**Fix:** To restore a tracked file exactly, use `git checkout -- <file>` (or write bytes with `newline=""`). Never rely on a Python write_text round-trip to leave a file byte-identical for git.
**File:** (general — observed during the R5.4 teeth experiment)

## `verify_no_jump.py` full-suite `--ignore` lines go stale — re-audit on every gate change
**Area:** tooling / no-jump completion gate (R6.2)
**Symptom:** The gate's full-suite step (`_run_full_suite`) hard-`--ignore`s test files with a comment like "missing test fixtures / pre-existing failures", but the cited failures were fixed long ago — so the gate silently stops covering tests that now pass cleanly. A regression in an ignored file would never trip the gate.
**Cause:** An `--ignore` added to route around a *transient* breakage (a missing fixture, a since-fixed flake) is inert documentation once the breakage is resolved. Nothing forces a re-audit, so the ignore outlives its reason. R6.2 found three (`test_multi_tab_plan`, `test_ocr_e2e`, `test_render_colorspace`) that had passed/skipped cleanly under `.venv` (72 passed / 9 skipped) since well before the audit.
**Fix:** Before removing any gate ignore, run the named files directly under `.venv` and confirm they pass/skip. Only then delete the `--ignore` line(s) and leave a dated comment recording the re-audit result. Keep ignores that are *structurally* justified (the no-jump artifacts validated by a dedicated earlier step; genuinely timing-sensitive print runner/helper tests) — those are not stale. Re-audit the whole ignore list whenever the gate script itself changes.
**File:** `scripts/verify_no_jump.py` (`_run_full_suite`)

---

## Object-ops (move/rotate/delete) bypassed GC → unbounded growth + deleted-data recovery
**Area:** `model/pdf_object_ops.py` (R6-01; reopened R3.4)
**Symptom:** Repeated textbox move/rotate grew `doc.xref_length()` ~57× over 25 ops (super-linear, unbounded); a deleted textbox/image was recoverable byte-for-byte from the *saved* PDF.
**Cause:** The textbox move/rotate and textbox/app-image/native-image delete branches rewrite page content via redact-and-reinsert but never bumped `model.edit_count` / `model.pending_edits`, so `_maybe_garbage_collect`'s every-20-edits `garbage=4` orphan-xref round-trip never fired for object ops. Orphaned content streams accumulated, and because the normal save path uses `garbage=0` (`_save_doc` default), they persisted in saved files. (The earlier R3.4 closure looked only at `clean_contents()` compaction and wrongly concluded "slightly larger but byte-correct.")
**Fix:** `_register_mutation(model, page_idx, rect)` (mirrors the text-edit bookkeeping: append `pending_edits`, bump `edit_count`, call `_maybe_garbage_collect`) on textbox move/rotate; `_purge_deleted_content(...)` (immediate `garbage=4` round-trip) on every delete branch — deletes are destructive/security-sensitive so they don't wait for the batch threshold.
**File:** `model/pdf_object_ops.py`

---

## Delete confidentiality must fail closed, not swallow the GC error
**Area:** `model/pdf_object_ops.py` `_purge_deleted_content` (Codex F4)
**Symptom:** A first cut caught the round-trip exception and logged a warning (mirroring `_maybe_garbage_collect`), so `delete_object` returned `True` even when the orphan purge failed — claiming success while deleted content stayed recoverable.
**Cause:** The immediate purge *is* the confidentiality guarantee of a delete; swallowing its failure is unlike the batched GC (where a failure only defers compaction).
**Fix:** Let the round-trip exception propagate from `_purge_deleted_content` so the delete surfaces as a failed operation. The batched `_maybe_garbage_collect` may still swallow (non-destructive), but destructive deletes must not.
**File:** `model/pdf_object_ops.py`

---

## Optimize-copy must bind to its source session, not live `model.doc`
**Area:** `model/pdf_optimizer.py`, `controller/pdf_controller.py` (R5-03; Codex F1/F2)
**Symptom:** A background optimize could read whichever tab was active when the worker ran, mixing document A's optimize request with document B's bytes/encryption if the user (or a single-instance `open_pdf` via `QTimer`) switched tabs mid-run.
**Cause:** `save_optimized_copy` captured `active_sid` on the *worker* thread, and `build_working_doc_for_optimized_copy` / size / source-resolve helpers read the active `model.doc` property rather than the requested session's document.
**Fix:** Capture the session id at *dispatch* (`OptimizePdfCopyRequest.session_id`), thread it through the worker to `save_optimized_copy(session_id=...)`, and resolve every document read via `_session_doc(model, session_id)` (`model._sessions_by_id[sid].doc`). Capture the `EncryptionDescriptor` up front, before any background work.
**File:** `model/pdf_optimizer.py`, `controller/pdf_controller.py`

---

## Re-encryption must preserve the auth role and never publish plaintext at the output
**Area:** `model/pdf_optimizer.py` `reapply_source_encryption` / `save_optimized_copy` (R5-02, R5-04)
**Symptom:** (R5-02) A source opened with a restricted *user* password produced an optimized copy where that same password authenticated as *owner* (`owner_pw == user_pw`), silently dropping the permission mask; an owner-only/blank-user encrypted source became fully unprotected. (R5-04) On a re-encryption/`os.replace` failure, the plaintext optimized file was left at the requested output path (it had already been `shutil.move`d there before encryption).
**Cause:** One captured credential was reused as both owner and user password; the pipeline moved plaintext to `new_path` and *then* encrypted in place, with cleanup that only checked the already-moved temp.
**Fix:** Track `DocumentSession.auth_level` (2/4/6/None). In `reapply_source_encryption`: user-auth keeps the credential as `user_pw` + a random `owner_pw` (no promotion); owner/both retain the credential; owner-only blank-user sources (detected via encryption metadata, not just `needs_pass`) re-lock with a random `owner_pw` + blank `user_pw` + the restricted permissions. In `save_optimized_copy`: write plaintext to a temp, encrypt into a *destination-sibling* staging file, then atomic `os.replace` only on success; clean every staging path in `finally`. `new_path` never holds transient plaintext for an encrypted source.
**File:** `model/pdf_optimizer.py`, `model/pdf_model.py`

---

## Async thumbnail identity must include a global token, session, and generation
**Area:** `controller/thumbnail_coordinator.py`, `controller/pdf_controller.py` (R4-01…R4-04; M3.6 foreground priority)
**Symptom:** An earlier async thumbnail worker could paint a cancelled tab's queued batch into the newly active tab, retain decrypted snapshot bytes after close, or leave the old worker running when a live fallback was selected. On complex-vector documents, a full-document thumbnail worker could also starve the foreground page render for tens of seconds.
**Cause:** Per-session generations can collide across tabs; mutable coordinator session state is not immutable job identity; and background raster work needs an explicit foreground-priority contract rather than merely living on another thread.
**Fix:** Every request/result carries a globally unique token plus session and generation. Clean documents use a verified file-backed worker; dirty/watermarked documents use a one-page-per-event-turn live fallback. Cancellation happens before replacement strategy selection, tab close clears matching decrypted cache bytes, and visible-page rendering cancels/restarts thumbnail work only after foreground visible/prefetch candidates drain.
**File:** `controller/thumbnail_coordinator.py`, `controller/pdf_controller.py`

---

## Completed print runner retained its password until the view was destroyed (R5-05)
**Area:** `src/printing/subprocess_runner.py`
**Symptom:** Each `PrintSubprocessRunner` stored `_helper_password` and was parented to the long-lived view; completion dropped the coordinator's refs but Qt parent ownership kept the runner (and its credential) alive — `view.children()` accumulated `['secret-0', 'secret-1', ...]`.
**Cause:** `_cleanup()` neither cleared the password nor scheduled the runner for deletion.
**Fix:** Clear `self._helper_password = None` immediately after `self._process.start()` (QProcess already inherited the env) and again in `_cleanup()`, then `self.deleteLater()`. Test note: `deleteLater` posts a `DeferredDelete` event that a plain `processEvents()` does not deliver — drain it with `app.sendPostedEvents(None, QEvent.Type.DeferredDelete)`.
**File:** `src/printing/subprocess_runner.py`

---

## A "fail safe" that refuses to act can strand the object it was protecting

**Area:** `model/pdf_object_ops.py` (`_delete_object_impl` image branch), and any resolve-then-act path
**Symptom:** Converting delete from geometric redaction to identity-based invocation removal introduced a fail-safe: if the marker cannot be resolved to a content-stream invocation, return `False` and change nothing. That is correct when the resolution is *ambiguous*. It is wrong when there is **no candidate at all** — the image was already removed by an external editor and only our hidden marker annot survived. The marker then stays hit-detectable (hit-testing reads the annot payload and never checks for an invocation), still reports `supports_delete=True`, and no verb touches it: move and rotate already failed on that population, so delete was the last one that worked. The user gets selection handles on an object that silently refuses to die.
**Cause:** `_find_app_image_invocation` returns `None` for both "zero candidates" and "more than one candidate", so a single `is None` check collapses two failures that want opposite handling.
**Fix:** Distinguish them. `_app_image_invocation_candidates()` computes a deliberate *superset* of what the resolver will accept; `≥1` → ambiguous, fail safe (deleting the marker alone would orphan visible pixels); `0` → orphaned, delete the marker and register the mutation. The general lesson: before shipping a fail-safe, ask what the object looks like *after* the safe path runs, and whether any verb can still reach it.

Two adjacent fixes from the same review: `int(payload.get("xref", 0) or 0)` raised `ValueError` on a corrupt or third-party payload (`"xref": "abc"`) straight through `delete_objects_atomic`'s re-raise into an uncaught Qt slot — all four parse sites now go through `_marker_xref()`, which degrades to `0`, exactly the value the geometric+digest fallback wants. And the `if not xref: return False` guard was strictly *stronger* than the resolver it gated (`_find_app_image_invocation` handles `xref == 0` fine and `_resolve_marker_image_invocation` backfills the payload), so it foreclosed deletes that would have succeeded.
**File:** `model/pdf_object_ops.py`; tests `test_delete_orphaned_app_image_marker_cleans_up_the_marker`, `test_delete_app_image_with_corrupt_xref_payload_does_not_raise`, `test_delete_app_image_without_xref_in_payload_still_resolves`

---

## Rolling back a transaction that changed nothing closes the live `fitz.Document`

**Area:** `model/pdf_object_ops.py` (`delete_objects_atomic`), `model/pdf_model.py` (`_restore_doc_from_snapshot`)
**Symptom:** A delete that failed *before touching the document* (resolution returned `None`) still ran the snapshot rollback. `_restore_doc_from_snapshot` closes `model.doc` and reopens it from bytes, so a pure no-op swapped the live handle: `model.doc` became a nameless `Document('pdf', <memory>)` and the previous handle was closed. Any cached `fitz.Page` now raises (the stale-handle class documented above), and the reopened document's empty `doc.name` silently degrades the next save from incremental to full.
**Cause:** `delete_objects_atomic` treated "returned `False`" as "may have mutated". Before the B1 conversion this was practically unreachable for app-images — a marker just found by hit-detection was always found again inside delete — so the cost never showed up.
**Fix:** Make the rollback conditional on an actual mutation. Every mutating path bumps `model.edit_count`, so comparing it against the transaction's opening value witnesses a mutation by the failing request *or* by any earlier one in the batch. Guard the optimisation with a test that drives a batch whose first delete mutates and whose second fails, and asserts the render digest is restored — otherwise a "skip the rollback" optimisation will eventually skip one that was needed. Controllers should still invalidate render state on the failure path, because a *genuine* partial rollback does reopen the document.
**File:** `model/pdf_object_ops.py`, `controller/pdf_controller.py`; tests `test_failed_delete_without_mutation_keeps_the_live_document_handle`, `test_failed_batch_delete_after_a_successful_one_still_rolls_back`

---

## The print path wrote two plaintext temps, and `capture_print_snapshot_bytes` is always decrypted

**Area:** `controller/print_coordinator.py`, `src/printing/*` (R5-01)
**Symptom:** Every print job left a fully decrypted copy of the document on disk — twice. `work_dir/input.pdf` (written by the submission worker) and a `NamedTemporaryFile` (written by `PrintDispatcher.print_pdf_bytes` for the driver call). Both were deleted afterwards, but the content was recoverable from the filesystem and, on Windows, from the NTFS journal.
**Cause:** `PDFModel.capture_print_snapshot_bytes` returns `doc.tobytes(..., encryption=fitz.PDF_ENCRYPT_NONE)` on **both** branches, so the print pipeline is holding plaintext from the moment the user clicks Print — including for password-protected sources. R5.1 had patched only the *encrypted-source* case by re-encrypting `input.pdf`, which then forced the session password into the helper subprocess's environment so it could authenticate. Unprotected sources still wrote plaintext, and the dispatcher's temp was plaintext in every case.
**Fix:** Never materialise the document. Stream it to the helper's **stdin** (chunked, with `bytesWritten` flow control so peak buffer is one chunk, not one document — `QProcess.write()` never blocks, so the classic pipe-buffer deadlock does not apply; the cost is memory). Widen `PDFRenderer` / `raster_print_pdf` to accept `str | bytes` and add `PrinterDriver.print_pdf_from_bytes` (default: scoped temp + `print_pdf`, so unmodified drivers still work; `WindowsPrinterDriver` overrides it and never touches disk). Deleting the file also deletes the reason the password had to travel: the piped bytes are already plaintext, so drop the re-encryption *and* the `PDF_EDITOR_PRINT_PASSWORD` env var from the production path.

**Residual (accepted, Linux/macOS only):** the CUPS/lp *direct-PDF* route needs a real file — `conn.printFile` and `lp` pass the path to a filter chain that must parse and rasterise it. That temp **cannot** be re-encrypted, as the original design proposed: the consumer requires plaintext, so encrypting it would break printing rather than harden it. It is instead created inside `LinuxPrinterDriver` (not the dispatcher), so it lives only across the submission call, is `0600` via `NamedTemporaryFile`, and is unlinked in a `finally`.
**File:** `src/printing/dispatcher.py`, `src/printing/base_driver.py`, `src/printing/pdf_renderer.py`, `src/printing/qt_bridge.py`, `src/printing/platforms/*.py`, `src/printing/helper_main.py`, `src/printing/helper_protocol.py`, `src/printing/subprocess_runner.py`, `controller/print_coordinator.py`; design `plans/archive/r5-01-fileless-print.md` §11

---

## XObject identity requires both the resource binding and the placement

**Area:** `model/pdf_object_ops.py` app-image resolution and resource pruning
**Symptom:** A stale marker for one of two identical, shared-xref images deleted the surviving placement. Separately, a page with its own unrelated `/fzImg0` prevented an inherited `/fzImg0` from being pruned, so deleted pixels survived `garbage=4`.
**Cause:** Xref/digest identifies image bytes, not a particular placement, while an XObject name identifies a binding only inside its effective resource dictionary. Treating either value as globally unique conflates independent placements or pages.
**Fix:** Require marker geometry and rotation even on the xref/digest fast path. For pruning, resolve each page's effective `(resource owner, name -> image xref)` binding and scan only pages bound to the target; stop at the first `/Resources` dictionary because that key is inherited as a whole.
**File:** `model/pdf_object_ops.py`; tests `test_delete_stale_shared_xref_marker_preserves_surviving_placement`, `test_delete_inherited_image_ignores_same_name_in_unrelated_page_resources`

---

## `QProcess.FailedToStart` has no matching `finished` signal

**Area:** `src/printing/subprocess_runner.py`
**Symptom:** If the print helper executable could not start, the runner emitted a failure but remained active forever, retained the fileless plaintext payload and work directory, and caused normal application close to be rejected.
**Cause:** Qt emits `errorOccurred(FailedToStart)` and transitions to `NotRunning`, but does not subsequently emit `finished`; cleanup existed only in the latter handler.
**Fix:** Route `FailedToStart` through the same idempotent terminal lifecycle as `_on_finished`, clearing the payload/process/work directory and emitting the runner's `finished` signal exactly once.
**File:** `src/printing/subprocess_runner.py`; test `test_runner_failed_to_start_releases_fileless_payload_and_finishes`

---

## PDF font identity must be keyed per-xref, never per-basefont

**Area:** font handling for the text-commit engine design (`plans/archive/2026-07-14-acrobat-parity-text-commit-engine.md`); any code matching spans to fonts
**Symptom:** A glyph-coverage audit reported the document's *own* characters as missing from the document's *own* subset font — false "missing glyph" results.
**Cause:** One document can carry multiple distinct subset instances sharing a single basefont name (observed: four different `LAAAAA+Consolas` xrefs with disjoint glyph sets). Matching spans to fonts by (subset-stripped) basefont name conflates the instances, so coverage/metric checks run against the wrong font object.
**Fix:** Track font identity by xref end-to-end (`page.get_fonts(full=True)` xref → `doc.extract_font(xref)` → `fitz.Font(fontbuffer=...)`); use span→xref mapping (texttrace/text-state replay), never name equality.
**File:** design record in `plans/archive/2026-07-14-acrobat-parity-text-commit-engine.md` §3; audit script (scratchpad `font_roundtrip_audit.py`, to be productized as `scripts/audit_tier_coverage.py`)

---

## A quality flag is not observable until the render callback yields

**Area:** `controller/pdf_controller.py`, `controller/page_render_coordinator.py`, complex-vector continuous rendering
**Symptom:** The requested page's high-quality raster completed in about 0.4 seconds, yet the UI benchmark reported 9–80 seconds before that quality became ready and close/tab-switch input stalled.
**Cause:** `_process_visible_render_batch()` marked the requested page high, then synchronously rendered another low-quality prefetch page in the same GUI callback. One neighboring complex page took 8.3 seconds. Concurrent full-document thumbnail work amplified the delay to 78–80 seconds. Qt could not process the benchmark/input event that observed the already-written quality map until the callback returned.
**Fix:** Keep only the explicitly requested low first paint synchronous. Dispatch high-quality and non-immediate low/prefetch rasters through a one-worker `PageRenderCoordinator`, process one fallback render per event-loop turn, and pause/resume thumbnail work around foreground candidates. Measure stage timings separately from event-loop-observed readiness; a fast `get_pixmap()` does not prove responsive scheduling.
**File:** `controller/page_render_coordinator.py`, `controller/pdf_controller.py`, `plans/archive/2026-07-16-m3-render-offload.md`

---

## A growing thumbnail icon box does not upscale its source pixmap

**Area:** thumbnail rendering and layout (`controller/thumbnail_coordinator.py`, `model/pdf_model.py`, `view/pdf_view.py`)
**Symptom:** The sidebar's icon/grid dimensions grew as the splitter widened, but each rendered page image stayed about 120 px wide and appeared surrounded by excessive blank space.
**Cause:** Both thumbnail render paths used a fixed MuPDF scale of `0.2`. `QIcon.actualSize()` can downscale a larger source, but it does not invent higher-resolution pixels to fill a larger icon box; the item also lacked a full-grid size hint.
**Fix:** Render both clean-file and live-session thumbnails near the UI's maximum icon width, let QIcon downscale for narrow sidebars, and set each item's size hint/alignment to the computed grid cell.
**File:** `utils/render_limits.py::thumbnail_render_scale`, `controller/thumbnail_coordinator.py`, `model/pdf_model.py::get_thumbnail`, `view/pdf_view.py::_update_thumbnail_layout_metrics`

---

## Editable combo validation must distinguish draft text from committed values

**Area:** `view/pdf_view.py`, `view/text_editing.py` — font-size control
**Symptom:** Typing a font size could resize the inline editor on every partial keystroke; standard `QDoubleValidator` behavior also blocked `-2`, `1000`, or the second decimal digit before commit, so an attempted invalid value could silently become a different valid value instead of restoring the last valid size.
**Cause:** Editable `QComboBox.currentTextChanged` fires while the user is still composing text. A normal validator rejects some invalid keystrokes and does not emit `editingFinished` for intermediate input, which makes commit-time restoration unreliable.
**Fix:** Treat numeric-shaped text as a draft, gate live preview while the line edit is dirty, catch Return/focus-out in the line edit's event filter, and apply a strict one-decimal/range validator only at commit. Invalid commits restore the remembered display text; preset/programmatic changes continue through the existing immediate-preview path.
**File:** `view/pdf_view.py` (`_FontSizeInputValidator`, `_commit_text_size_input`), `view/text_editing.py` (`_validated_font_size_input`)

---

## Document snapshots must restore blank-placeholder state too

**Area:** `model/pdf_model.py`, `model/edit_commands.py`
**Symptom:** Undo restored the original page bytes after delete-all, but the active session still treated a subsequently restored real document as a blank placeholder; redo after importing a real page could invert the same state.
**Cause:** `blank_placeholder_active` is intentionally model/session state rather than serialized PDF metadata, while `SnapshotCommand` previously restored only document bytes.
**Fix:** Store optional before/after placeholder flags on `SnapshotCommand` and apply the matching flag immediately after its byte snapshot is restored. Controllers capture the flags around delete-all and imported-page replacement commands.
**File:** `model/pdf_model.py`, `model/edit_commands.py`, `controller/pdf_controller.py`

---

## A local pre-commit hook is not durable across clones/worktrees -- pair it with a CI gate
**Area:** `scripts/hooks/` (device-identity guard)
**Symptom:** A rule the maintainer has learned the hard way (e.g. "never commit this machine's username/hardware fingerprint" -- see the 2026-07-15 incident that required a git history rewrite) gets re-violated later because a fresh clone or worktree never had the local git hook installed.
**Cause:** `.git/hooks/` is not version-controlled; git never installs hooks from a repo checkout automatically, and hooks live in the *common* git dir (`git rev-parse --git-common-dir`), not per-worktree, which trips up naive `.git/hooks`-path assumptions in linked worktrees.
**Fix:** Ship the guard logic as an importable, unit-testable module (`scan_diff()` in `scripts/hooks/pre_commit_device_guard.py`) with a separate installer (`scripts/hooks/install_git_hooks.py`) for the opt-in local hook, AND run the same script in CI with `--base <ref>` diffing the PR/push range -- the CI leg is the one that can't be skipped by an uninstalled hook.
**File:** `scripts/hooks/pre_commit_device_guard.py`, `scripts/hooks/install_git_hooks.py`, `.github/workflows/ci.yml` (`device-guard` job)

---

## Normalized PDF token serialization cannot prove lossless text patching
**Area:** text-commit design; `model/pdf_content_ops.py`
**Symptom:** A content-stream edit appears semantically correct, but comments, whitespace, token formatting, or unrelated bytes change across the stream, invalidating a byte-identity fidelity guarantee.
**Cause:** `tokenize_content_stream()` intentionally skips whitespace/comments, and `serialize_tokens()` rejoins every token with newlines. This is acceptable for existing native-image operator rewrites, but it cannot preserve untouched source bytes for a high-fidelity text tier.
**Fix:** Use a separate lossless lexer that records raw byte ranges/trivia and a splice-only writer whose replacements carry expected source bytes and stream digests. Keep `pdf_content_ops` on its existing normalized contract; do not retrofit Tier 0 text patching onto it.
**File:** design in `plans/2026-07-18-acrobat-stable-text-commit-engine-v2.md`; future `model/text_commit/pdf_lexer.py`

---

## `Tj`/`TJ` edits must preserve consumed text advance, not just surrounding operators
**Area:** text-commit design; future `model/text_commit/replay.py` and `patch.py`
**Symptom:** Editing or removing a target string leaves every non-target operator byte intact, yet suffix glyphs or later text in the same `BT`/`ET` move.
**Cause:** PDF text-show operators advance the text matrix. Replacing a substring with different metrics shifts suffix glyphs; removing a show operator removes its entire advance. Preserving nearby kerning numbers or positioning operators alone does not preserve later text position.
**Fix:** Initial Tier 0 accepts only whole supported show operations with verified equal advance. Any later substring or Tier 1 erase support must emit an exact text-space compensation and verify downstream matrices/origins before commit. Ambiguous or unsupported cases reject rather than guess.
**File:** design in `plans/2026-07-18-acrobat-stable-text-commit-engine-v2.md`; future `model/text_commit/replay.py`, `model/text_commit/patch.py`, `model/text_commit/verify.py`

---

## PyMuPDF PDF generation is not byte-deterministic
**Area:** `scripts/build_fidelity_corpus.py` (fidelity corpus generator)
**Symptom:** Calling `doc.tobytes()` multiple times on identically-constructed PyMuPDF documents produces different byte content (different SHA-256 hashes each run), even after stripping metadata with `doc.set_metadata({})`.
**Cause:** Internal MuPDF allocation or serialisation uses non-deterministic state (object numbering, compression, internal IDs). There is no public API to seed or stabilise this.
**Fix:** Do not check generated PDFs into git and rely on byte identity. Instead, treat the generator script as the canonical corpus definition: generate PDFs on-the-fly (in `tmp_path` / at test time), and verify *structural* properties (font types, encodings, text content, stream operators) rather than byte hashes.
**File:** `scripts/build_fidelity_corpus.py`

## PyMuPDF `insert_text` vs TextWriter produce fundamentally different font structures
**Area:** `scripts/build_fidelity_corpus.py`, `model/text_commit/font_registry.py` (future)
**Symptom:** `page.insert_text(fontname="helv")` creates an unembedded Type1 base-14 reference (buffer length 0), while `TextWriter` with `fitz.Font("helv")` embeds the font as a Type0/CIDFont with Identity-H encoding (buffer ~33KB). Both use "Helvetica" but produce completely different PDF structures.
**Cause:** `insert_text` uses the PDF spec's base-14 font reference (no embedding required). TextWriter always embeds the font program as a CIDFont for full Unicode coverage.
**Fix:** Choose the API based on which PDF structure the test case needs. For base-14 unembedded: `page.insert_text(fontname="helv")`. For embedded/extractable fonts: use TextWriter with `fitz.Font(...)`. The `DocumentFontRegistry` (Phase A) must handle both structures.
**File:** `scripts/build_fidelity_corpus.py`

## PyMuPDF merges close `insert_text` calls into a single text block
**Area:** `scripts/build_fidelity_corpus.py`, test fixtures
**Symptom:** Two separate `page.insert_text()` calls placed vertically close together (e.g. 15pt gap with fontsize=12) appear as a single block in `page.get_text("dict")["blocks"]` — tests expecting separate blocks fail.
**Cause:** MuPDF's text extraction groups lines into blocks using a proximity heuristic (~1.5x font size). Lines closer than this threshold are merged into one block regardless of how they were inserted.
**Fix:** Space separate text blocks at least 2x the font size apart (e.g. >=35pt gap for fontsize=12) to ensure they report as distinct blocks in `get_text("dict")`.
**File:** `scripts/build_fidelity_corpus.py`

## PyMuPDF `Document.get_new_xref()` not `new_xref()`
**Area:** `scripts/build_fidelity_corpus.py` (direct PDF object construction)
**Symptom:** `AttributeError: 'Document' object has no attribute 'new_xref'` when trying to create new indirect objects for Type3 fonts, Form XObjects, or custom encoding dictionaries.
**Cause:** PyMuPDF 1.27 renamed the method to `get_new_xref()`. Older documentation and examples may reference `new_xref()`.
**Fix:** Use `doc.get_new_xref()` to allocate new indirect object numbers.
**File:** `scripts/build_fidelity_corpus.py`

---

## `fitz.Font(<unknown name>)` raises `FzErrorArgument`, not RuntimeError — and known names may silently alias
**Area:** `model/text_commit/fonts.py`
**Symptom:** Catching `(RuntimeError, ValueError)` around `fitz.Font(name)` lets `pymupdf.mupdf.FzErrorArgument` escape (its MRO is `FzErrorBase -> Exception`, not RuntimeError). Separately, some name lookups can succeed with an unrelated face.
**Cause:** PyMuPDF 1.27 raises its own `FzError*` hierarchy from `fz_new_base14_font`; name resolution is permissive.
**Fix:** Catch `fitz.mupdf.FzErrorBase` alongside RuntimeError/ValueError, and after a successful named load verify `face.name` corroborates the requested family before trusting it (`resolve_system_face` returns None otherwise — no silent Helvetica).
**File:** `model/text_commit/fonts.py`

---

## Block-manager runs are word-level: one show op maps to several member spans
**Area:** `model/pdf_text_edit.py` (V2 engine target derivation); `model/text_block_parsing.py`
**Symptom:** A single-line `(Price 2024) Tj` resolves to TWO member spans ('Price', '2024'), so a "single member span" gate rejects every normal edit with `multi_span_target`, and Tier 0 never fires.
**Cause:** `TextBlockManager` deliberately splits rawdict spans into word-level runs (`EditableSpan`) for run-mode editing granularity. Span-count is therefore a property of the editing UI model, not of the content stream: N member runs can still be one whole show operator.
**Fix:** Derive the Tier 0 target as either exactly one member run (whole-word Tj) or a member set that covers one full line of one block (verified against `block_manager.get_runs`), space-joining the run texts in x-order to reconstruct the show-op string. Partial-line and multi-line selections reject honestly.
**File:** `model/pdf_text_edit.py:_tier0_target_from_resolve`

---

## Dropping the last Python reference to an unparented cross-thread QObject is an access violation
**Area:** PySide6 threading; `controller/text_commit_coordinator.py`
**Symptom:** `Windows fatal exception: access violation` with `<no Python frame>` in the worker thread during session teardown; the main thread sits innocently in `QThread.wait()`.
**Cause:** An unparented `QObject` worker moved to a `QThread` is owned by its Python wrapper. Setting `self._worker = None` on the main thread while the worker thread is still delivering a queued call destroys the C++ object immediately — from the wrong thread, under a live event delivery.
**Fix:** Retain retired `(thread, worker)` pairs in a list until `thread.isFinished()`; only then let the wrappers go. Prefer a dedicated queued Signal for cross-thread shutdown over `QMetaObject.invokeMethod`, and quit the thread from inside the worker's shutdown slot. `PageRenderCoordinator._threads` follows the same rule.
**File:** `controller/text_commit_coordinator.py:TextCommitPreviewCoordinator.end_session`

---

## `insert_pdf` strips the SOURCE page's annotation `/P` key — even on whole-document copies
**Area:** PyMuPDF; `model/pdf_model.py` undo snapshots
**Symptom:** After any `edit_text()` call (Tier 0 or legacy), an annotation on the edited page loses its `/P` (parent-page) key in the LIVE document; xref, rect, and `/AP` appearance stream all survive. Dictionary-identity assertions fail.
**Cause:** `PDFModel._capture_page_snapshot` builds the undo snapshot via `tmp_doc.insert_pdf(self.doc, ...)`. PyMuPDF's `insert_pdf` mutates the *source* document as a side effect: it deletes each source annotation's `/P` key. Confirmed independent of the `annots=` flag and reproduced even with a full `from_page=0, to_page=-1` copy — pure fitz, no model code.
**Fix:** Snapshot every annotation's FULL `xref_object()` string before the `insert_pdf` call and restore it verbatim afterwards with `doc.update_object(xref, captured)`. A `xref_get_key`/`xref_set_key` round-trip of just `/P` is NOT enough — the restored key is re-appended at the end of the dict, so string-identity checks still fail; only the full-object restore round-trips byte-for-byte including key order.
**File:** `model/text_commit/inspect.py:capture_annotation_parent_refs` / `restore_annotation_parent_refs`; caller `model/pdf_model.py:_capture_page_snapshot`

---

## `insert_pdf` renumbers xrefs — unusable for xref-identical scratch copies
**Area:** PyMuPDF; `model/text_commit` scratch-first verification
**Symptom:** A scratch copy built with `insert_pdf` yields different `page.xref` / content-stream xrefs than the source, so fingerprint- and xref-keyed plans (PatchSet.page_xref, stream xrefs) never match.
**Cause:** `insert_pdf` rebuilds the object graph and renumbers destination xrefs relative to the source — even for a full `from_page=0, to_page=-1` copy.
**Fix:** Only a same-document `tobytes()`+reopen round-trip preserves xref numbering (with `encryption=PDF_ENCRYPT_KEEP` on live encrypted docs — see previous entry). Use that for any scratch copy that must be xref-identical.
**File:** `model/text_commit/engine.py:_build_scratch_copy`

## Pixel-uniformity occlusion checks need edge erosion
**Area:** model/text_commit/verify.py (Tier-1 spike: verify_tier1_strategy / _region_is_uniform)
**Symptom:** A z-order/occlusion check that samples "is this whole region one flat color" reported non-uniform even when a fully-opaque covering rectangle painted over the target with nothing else in the region — because PyMuPDF anti-aliases the rectangle's own edge against the page background, producing a thin ring of blended colors right at the declared bbox boundary.
**Cause:** The declared target bbox coincided exactly with the covering rect's own fill coordinates; sampling all the way to that boundary picks up the rect's edge anti-aliasing, not any change in the underlying (occluded) content.
**Fix:** Erode the sampled pixel region inward by a small fixed margin (`_UNIFORM_ERODE_PX = 2`) before checking uniformity, so only the flat interior — away from any shape's own rendered edge — is compared.
**File:** model/text_commit/verify.py (`_region_is_uniform`, `_UNIFORM_ERODE_PX`)

## A "graphics-state bleed" ink-tint check must not sample a covering shape's own fill color
**Area:** model/text_commit/verify.py (Tier-1 spike: verify_tier1_strategy)
**Symptom:** A check for "is the darkest pixel in the target region tinted (non-gray), meaning a dangling `rg` bled into the replacement's glyph ink" produced a false positive when the target was correctly still hidden under an opaque red rectangle (the z-order-preserving, PASSING outcome) — the only/darkest pixel found was the rectangle's own red fill, not glyph ink at all, since there was no visible ink to sample.
**Cause:** When z-order is correctly preserved, the target text stays fully occluded post-edit; naively sampling "whichever color is darkest in the declared region" instead samples whatever opaque content is on top, which is unrelated to the replacement's own fill color.
**Fix:** Gate the ink-tint check on the target region NOT being fully occluded post-edit, reusing the same flat-color occlusion test already computed for the z-order check; skip the ink check entirely (record `glyph_ink_not_visible_ignored`) when the region is still uniform/occluded.
**File:** model/text_commit/verify.py (`verify_tier1_strategy`)

## OCG visibility only takes effect after a tobytes()+reopen round trip — and only on a *second* round trip after set_layer
**Area:** model/text_commit/verify.py (`_ocg_membership_status`)
**Symptom:** Calling `doc.set_layer(-1, off=[...])` on a live document and then immediately calling `get_text()`/rendering the same live page shows no change at all — the OCG toggle appears to be a no-op. Separately: a locked/encrypted KEEP probe (or any exception) used to return bool `False`, which `verify_tier1_strategy` recorded as `ocg_membership_preserved`.
**Cause:** OCG on/off state is only consulted by MuPDF's content interpreter when a document is (re)opened from bytes; a live, already-parsed page/pixmap does not re-evaluate it. Bool "not lost" conflated "preserved" with "could not evaluate".
**Fix:** Probe via KEEP `tobytes()`+reopen → `set_layer` → second `tobytes()`+reopen before `get_text()`, never mutating the live doc. Return tri-state `preserved`/`lost`/`unknown`; unknown must never be recorded as preserved.
**File:** model/text_commit/verify.py (`_ocg_membership_status`)

## A wrong extracted string can hide as a *similarity* problem rather than a visible failure
**Area:** model/pdf_text_edit.py (`SequenceMatcher` block/page reconciliation)
**Symptom:** No user-visible error — just occasional unnecessary page-index rebuilds, and edit targeting that is subtly worse than it should be.
**Cause:** `pdf_text_edit.py:456-459` reconciles the indexed `target.text` against `page.get_text("text", clip=target.rect)` with `difflib.SequenceMatcher`, rebuilding the page index when the ratio drops below 0.5. `get_text` separates lines; the fused `TextBlock.text` did not, so every line break cost real similarity. The check absorbed the corruption instead of surfacing it — a threshold comparison degrades gracefully where an equality check would have failed loudly on day one.
**Fix:** Fixed at the source (see previous entry). The general lesson: a fuzzy comparator between two representations of the same text is a place where one side can be quietly wrong for a long time. When adding one, assert the *exact* agreement somewhere too, or the ratio silently becomes the spec.
**File:** `model/pdf_text_edit.py:456-459`

## `TARGET_IN_FORM_XOBJECT` must be target-scoped — page-scoped labeling mislabels almost every miss on real corpora
**Area:** model/text_commit/inspect.py (`bind_source_text`)
**Symptom:** In the 2026-08-01 funnel measurement, 34,552 bind failures carried `TARGET_IN_FORM_XOBJECT`, but a byte-scan of every invoked Form XObject confirmed only 1,827 (5.3%) of those targets actually live in one. 409/415 corpus pages (98.6%) invoke *some* Form XObject (a logo, a bullet glyph), so the label was eligible to fire on virtually any miss.
**Cause:** The reclassification asked a *page* question — "does this page invoke any XObject?" — where a *target* question was needed — "is this target's text inside an invoked XObject?".
**Fix (WS-D 2026-08-03):** `_target_in_invoked_form_xobjects` replays each Form XObject from `page.get_xobjects()` (one level) and byte-checks the target; only a confirmed hit keeps the label, otherwise `NO_MATCH`.
**File:** model/text_commit/inspect.py (`bind_source_text`)

## Calling `bind_source_text` per target re-replays the whole page — prohibitively slow for multi-target sampling
**Area:** model/text_commit (measurement/tooling)
**Symptom:** 50 per-target calls against one 2-page fixture (`test-complexed-layout.pdf`) exceeded a 60-second timeout — not "slow", unusable. Measured, not theoretical.
**Cause:** Every call runs `read_page_streams` + `replay_page_streams` from scratch; replay cost scales with page operator count, so sampling N targets on a page pays the full page parse N times.
**Fix:** Replay once per page and hand that replay to the production function: `bind_source_text(..., resolved=, frame=)` with an `evidence.resolve_replay` bundle computed once per page, plus a per-document `ReplayEvidenceCache` so the plan stage's `prepare_plan(max_tier=0, evidence_cache=...)` reuses it too (T16-4 S0; the earlier private `_bind_against_replay` mirror was retired because a mirror goes stale the day the gate moves). The same cost structure is why `preview.py` re-running `prepare_tier0_plan` per keystroke is the known perf risk.
**File:** `scripts/measure_tier_funnel.py`

## plan -> patch -> verify -> plan runtime import cycle

**Area:** `model/text_commit`
**Symptom:** Importing `model.text_commit.plan` would raise ImportError as soon as plan.py needs patch.py's Tier 1 composite builder.
**Cause:** `patch.py` imports `verify.py` (for `prove_source_resource_reuse`); `verify.py` previously imported `PreparedEdit` from `plan.py` at runtime; `plan.py` now imports `patch.py` — closing the cycle.
**Fix:** `verify.py`'s `from model.text_commit.plan import PreparedEdit` moved under `if TYPE_CHECKING:` (safe because verify.py already has `from __future__ import annotations` and only uses `PreparedEdit` in annotations).
**File:** `model/text_commit/verify.py`

---

## mypy loses None-narrowing for a dataclass field re-accessed in a different function

**Area:** `model/text_commit/plan.py`
**Symptom:** mypy arg-type error passing `show.font_resource` (str | None) to `PreparedEdit(font_resource=...)` (str) inside the newly extracted _build_tier0/_build_tier1, even though the None case was already refused earlier.
**Cause:** The `if show.font_resource is None: return ...` guard runs inside `_classify_common`; `_build_tier0`/`_build_tier1` receive the same ShowOp via a stored `_ClassifiedTarget.show` field in a different function scope, and mypy does not carry narrowing across that boundary.
**Fix:** Added `assert show.font_resource is not None` at the top of both `_build_tier0` and `_build_tier1` — a type-narrowing restatement of an already-enforced invariant, not a new runtime check.
**File:** `model/text_commit/plan.py`

---

## Widening V0c's non-target-span-origin comparison to verify_bbox would false-reject every honest growth commit

**Area:** `model/text_commit/verify.py`
**Symptom:** The design's literal wording ('every use of prepared.target_bbox_page replaced by the verify_bbox parameter') would, if applied to the `_span_origins(...) != pre_state.nontarget_origins` comparison, spuriously report 'non-target span geometry changed' on every accepted Tier 1 growth commit.
**Cause:** `capture_page_state` always computes `pre_state.nontarget_origins` by excluding `target_bbox_page` (the narrow box), never `verify_bbox_page`; comparing that pre-set against a post-set excluded by the wider `verify_bbox` would silently drop any real neighbour span sitting between the two boxes from the post-set while it is still present in the pre-set.
**Fix:** `_verify_patch_postconditions` widens only the V0c extraction clip (halo_rect) and the V0d raster-diff halo to `verify_bbox`; the V0c span-origin comparison stays pinned to `prepared.target_bbox_page` on both sides, matching what `capture_page_state` actually computed.
**File:** `model/text_commit/verify.py`

---

## Preview verification must capture pre-patch state and reuse the session scratch

**Area:** `model/text_commit/preview.py`, `model/text_commit/verify.py`

**Symptom:** A preview either falsely rejects a valid growth candidate as
occupied or adds one full-document serialization/open per keystroke.

**Cause:** Growth occupancy is a PRE-EDIT proof, so calling
`capture_page_state(...)` after `apply_patchset(...)` counts the replacement
glyphs as pre-existing. Conversely, invoking live V0e's KEEP-encrypted
serialization probe for every preview generation defeats the one
session-scratch performance contract.

**Fix:** Capture `PageState` before applying the patch, run the same V0a–V0d
checks on the already-open session scratch, and use that scratch's
reopenability certificate for preview V0e. Live commit continues to perform
the real KEEP-encrypted serialize/reopen probe.

**File:** `model/text_commit/preview.py`, `model/text_commit/verify.py`

---

## High-fidelity stale undo must refuse, not snapshot-restore

**Area:** `model/edit_commands.py` (`EditTextCommand.undo`)
**Symptom:** After a Tier 0/1 commit, an out-of-band stream drift made the inverse PatchSet stale; undo silently fell through to `page-snapshot` restore, rewriting annotation xrefs and discarding the drifted page state while still popping the command off the undo stack.
**Cause:** Undo treated `StalePlanError` as "use the snapshot fallback", while redo already refused with `STALE_PLAN` and zero mutation. Asymmetric policy.
**Fix:** When a high-fidelity inverse is stale → `EditTextResult.STALE_UNDO`, set `CommitStatus.STALE_PLAN`, mutate nothing, return `False` so `CommandManager.undo` retains the command. Snapshot restore remains only for non-high-fidelity commands.
**File:** `model/edit_commands.py`; test `test_undo_after_external_change_fails_stale_without_mutation`

---

## A reference sample taken inside the region it is proving is self-referential — the load-bearing rule is ink visibility

**Area:** `model/text_commit/verify.py` (`prove_growth_region_blank`)
**Symptom:** A growth zone filled solid black was accepted as blank, so a Tier 1 commit grew the target into ink the verifier had just certified as empty. The "background reference" gate added to stop exactly this was **inert**: monkeypatching every occupancy gate to a no-op left all five growth tests green.
**Cause:** Two compounding errors. (i) The reference colour was sampled from the target's own tail — inside the band being widened — so on a black background the reference *was* the ink, and "growth matches reference" was a tautology. (ii) The gate was fail-open on ambiguity (no reference resolvable ⇒ accept). Correcting (i) alone is not enough: a large black fill also covers every candidate reference point outside the target, so reference-comparison still accepts.
**Fix:** Rebuild as a background-*surface* proof with three independent parts. `background_reference_points` samples left/above/below the target, provably disjoint from the widened halo. `_target_background_rgb` takes the strict-majority colour inside the target's own bbox and returns whether the target's ink is *visible* against it — a 100% majority means the glyphs are indistinguishable from their background, i.e. ink-on-same-ink, which is refused outright. That ink-visibility rule, not the reference comparison, is what kills black-on-black. Ambiguity refuses everywhere; a pass requires an affirmative match. Occupancy gates (`get_drawings`/`get_images`/`sh` scan) are kept only as cheap early-outs and the raster proof is pinned standing alone with them neutered.
**File:** `model/text_commit/verify.py`; tests `test_growth_into_a_black_shading_xobject_region_is_rejected`, `test_growth_into_a_uniform_band_that_mismatches_the_page_background_is_rejected`

---

## `sh` inside a Form XObject is invisible to every page-level ink reader — a mechanism blocklist only refuses the mechanisms it enumerates

**Area:** `model/text_commit/verify.py` (growth occupancy gates)
**Symptom:** A shading operator painting the growth zone solid black was reported as "no drawings, no images, no shading" by all three occupancy probes.
**Cause:** `page.get_drawings()`, `page.get_images()`, and the `sh` scan over `read_page_streams` all see only the page's *own* content stream. Ink painted inside an invoked Form XObject is reachable by none of them. Enumerating ink mechanisms is a blocklist, and a blocklist cannot be complete over a format that lets any operator nest one level down.
**Fix:** Do not prove absence-of-known-ink-sources; prove the rendered surface. The raster background proof reads what MuPDF actually painted, so nesting is irrelevant. Occupancy checks remain as cheap early-outs and must never be the sole gate.
**File:** `model/text_commit/verify.py`

---

## `get_text("dict"/"rawdict")` geometry is UNROTATED page space — comparing it against a visual-space bbox passes on every unrotated page and is wrong on every `/Rotate` page

**Area:** `model/text_commit/verify.py` (V0c/V0d), `model/pdf_text_edit.py` (target derivation)
**Symptom:** No tiered commit had **ever** succeeded on a `/Rotate 90/270` page — a pre-existing defect (Defect C) found only when a rotation-parity pass went looking. Every such commit failed verification, and the same mismatch in the other direction is a false-accept risk.
**Cause:** Dict/rawdict extraction reports coordinates in unrotated page space, while `page.get_pixmap()` and `page.rect` are visual space (the same PyMuPDF quirk already documented for annotation geometry). V0c/V0d compared rawdict span origins and bboxes against a visual-space `target_bbox_page`; the caller-supplied `target_bbox` from `pdf_text_edit.py` was itself unconverted. On an unrotated page the two spaces coincide, so every test and every real edit agreed — the bug is invisible until `/Rotate` is non-zero.
**Fix:** Convert at the boundary, once: `_dict_space_to_visual` (`pdf_text_edit.py`) maps dict-space origin/bbox through `page.rotation_matrix` alone (dict coordinates already carry the CropBox/UserUnit part of `transformation_matrix`; only `/Rotate` is missing — see its docstring) before anything visual-space consumes it, and `verify.py` does the same on the read side. `inspect._origin_in_page_space` composes `rotation_matrix` too. Treat rawdict origin as *not* a visual-space oracle. When adding a geometry comparison, name the space of both operands in the assertion.
**File:** `model/pdf_text_edit.py` (`_dict_space_to_visual`), `model/text_commit/verify.py`, `model/text_commit/inspect.py`; tests `test_full_tiered_commit_succeeds_on_rotated_page[90/270]`, `test_bind_origin_page_follows_page_rotate`

---

## A certificate that reads its evidence from the post-patch document proves nothing

**Area:** `model/text_commit/verify.py` (V0e), `model/text_commit/preview.py`
**Symptom:** Preview's V0e "reopen probe" passed unconditionally — it compared a page count read on the patched document against a page count read on that *same* patched document.
**Cause:** The pre-patch value was never captured, so the comparison was `x == x`. A tautological assertion is worse than a missing one: it reports a green certificate.
**Fix:** `PageState` captures `page_count` **pre**-patch. Preview gets a real per-session KEEP round-trip (`_live_keep_round_trip`) whose single `tobytes(KEEP)` + reopen feeds both the probe verdict and the session snapshot, preserving the one-scratch-per-session keystroke budget; `PreviewSessionInput.reopen_probe_ok` defaults to `False` (fail-closed). When writing a verification step, state which side of the mutation each operand is read from.
**File:** `model/text_commit/verify.py`, `model/text_commit/preview.py`

---

## `TJ` kern advances are materialized as synthesized spaces in dict extraction — verbatim dict text is not the source string

**Area:** `model/pdf_text_edit.py` (`_dict_line_for_runs`)
**Symptom:** Recovering whitespace-collapsed edits from the dict parse (which preserves `"Price is  100"` where joined word runs cannot) *raised* the `TARGET_RECONSTRUCTION_UNVERIFIED` rate on the dominant corpus document rather than converting it.
**Cause:** MuPDF materializes a wide `TJ` kern as a space character in the extracted text. That space exists in the extraction and not in the content stream, so the dict line is a reconstruction too — a different one, failing byte-binding for a different reason.
**Fix:** The dict line is used only when a runtime content-**and**-geometry alignment proof holds; otherwise the target stays run-joined. The rate rise is an honesty effect, not a regression: previously these were mislabeled `NO_MATCH`, and preview now relabels bare `NO_MATCH` to `TARGET_RECONSTRUCTION_UNVERIFIED` symmetrically with commit. Do not read either extraction as the source string without proving it against the stream.
**File:** `model/pdf_text_edit.py` (`_dict_line_for_runs`, `_Tier0Target.source_kind`), `model/text_commit/preview.py`

---

## `lex_content_stream` materialized the full token list — a dense page stream is an in-app OOM

**Area:** `model/text_commit` (pdf_lexer, replay)
**Symptom:** prepare/preview on a vector-heavy page allocated GBs and stalled for minutes: a measured 8 MiB synthetic stream peaked at 1.16 GB RSS; a real ~72 MB decoded stream became ~54.7M `StreamToken`s ≈ 10 GB and ~115 s before the first show op was even bound. The GUI render pipeline was innocent (same document opens at ~470 MB).
**Cause:** the lexer returned `list[StreamToken]` (~0.77 tokens/byte at ~174–202 B/token incl. list+GC overhead), fully materialized before replay read token one; about half are WHITESPACE trivia that replay discards on sight.
**Fix:** Task 12 P0-B converted the lexer to a generator (callers needing random access wrap in `list()`), and P0-A added a summed-size budget `max_decoded_bytes` (default 4 MiB, `None` disables) at the single production chokepoint `replay_page_streams`, refusing BEFORE tokenization with the stable reason `content_stream_too_large_for_safe_replay`. Post-fix the same 8 MiB walk peaks at ~26 MB, but latency still scales ~1 s/MiB — the guard survives as a latency ceiling, not just OOM defense.
**File:** `model/text_commit/pdf_lexer.py`, `model/text_commit/replay.py`

## A GUI notice keyed only on outcome status fires under the shipped default too — gate on the fallback chain shape, not just the status enum

**Area:** `controller/pdf_controller.py` (Task 12 P0-C degrade visibility)
**Symptom:** a naive `if outcome.status is DEGRADED_COMMITTED: notify()` hookup would warn on literally every successful edit under the SHIPPED DEFAULT (`TextCommitSettings(engine="legacy")`), because the legacy engine's own success path (`legacy_commit_outcome()`, `dto.py`) honestly records `DEGRADED_COMMITTED` with chain `("legacy",)` — that status means "this is a legacy commit" for the default engine, not "a higher tier was attempted and failed." All 8 first-draft GUI tests constructed `TextCommitSettings(engine="tiered")` only, so this gap was invisible until an adversarial review asked "what does the default configuration do."
**Cause:** `CommitStatus.DEGRADED_COMMITTED` is overloaded — it means both "the baseline legacy engine, as configured" and "a real fidelity loss from an attempted fallback," and only `fallback_chain`'s *shape* distinguishes them.
**Fix:** gate the notice on `fallback_chain != ("legacy",)` (i.e. a chain with more than one element, meaning something higher was tried first), not on `status` alone. Any new DEGRADED_COMMITTED consumer must make the same distinction — write a test against `TextCommitSettings()` (bare defaults), not only `engine="tiered"`.
**File:** `controller/pdf_controller.py` (`_is_notifiable_degrade`)

## A per-command flag reset at only one entry point leaks into sibling commit paths

**Area:** `controller/pdf_controller.py` (Task 12 P0-C degrade visibility)
**Symptom:** `_last_edit_degraded` was reset only at `edit_text()` entry. A degraded edit finalized via a path that never consumes the flag (e.g. `FOCUS_OUTSIDE`/`APPLY` finalize reasons) left it `True`; a LATER, unrelated commit through a sibling method (`add_textbox`, `move_text_across_pages`) that never touches the flag would still trigger the View's mode-switch consumer, silently eating that later commit's success toast.
**Cause:** treating "reset the flag where I added the notify hookup" as sufficient, instead of auditing every method that can produce a `COMMITTED` result the View's shared finalize path (`text_editing.py` `_finalize_text_edit`) will consume.
**Fix:** every commit-producing controller entry point resets the flag at ITS OWN entry (`edit_text`, `add_textbox`, `move_text_across_pages`), even the ones that can never themselves degrade — the reset is about not inheriting stale state from a DIFFERENT interaction, not about that method's own outcome.
**File:** `controller/pdf_controller.py`

## Redo re-running the full commit pipeline must NOT re-fire a one-shot GUI notice

**Area:** `controller/pdf_controller.py` / `model/edit_commands.py` (Task 12 P0-C degrade visibility)
**Symptom:** an adversarial reviewer flagged that `EditTextCommand.redo()` for a legacy-tier command falls through to a full `model.edit_text()` re-run (no retained forward patchset for Tier 2), re-recording a fresh `DEGRADED_COMMITTED` outcome — and asked whether that should re-notify.
**Cause / resolution:** it correctly should NOT. "Exactly one notice per degraded edit" was already satisfied when the edit first committed; redo reproduces the SAME already-disclosed degrade against the undo-restored snapshot, so firing a second notice would violate the invariant it looks like it's protecting, not satisfy it. `controller.redo()` never calls the notify hookup (it lives only in `edit_text()`), which is correct by construction, not by accident.
**File:** `controller/pdf_controller.py` (documents intended behavior; no code change)

## A two-pass preflight-then-commit consent design can't see a commit-stage-only failure in time

**Area:** `model/pdf_text_edit.py` (Task 12 P0-C phase 2 consent flow — design-time finding, not a shipped bug)
**Symptom:** the first design considered for pre-commit fallback consent was a Controller-side preflight — classify the fallback need read-only, show the confirm dialog, THEN call the existing unchanged `model.edit_text()`. It cannot detect the case where `engine.prepare()` succeeds on the scratch copy but live verification then fails inside `engine.commit()` — the exact case the user's own suggested test name (`test_commit_stage_fallback_confirmation_uses_coded_chain_only`) targets.
**Cause:** that information does not exist until `engine.commit()` actually runs, and running `commit()` during a "just checking" preflight is unsafe on the SUCCESS branch — a tier0/1 win there is a real, irreversible mutation, so the "real" `edit_text()` call afterward would re-resolve text the preflight had already replaced (double-edit corruption).
**Fix:** pivot to a Qt-free callback (`confirm_fallback: Callable[[tuple[str, ...]], bool] | None`) injected into `model.edit_text()` itself, invoked synchronously at the exact point the existing code already falls through to the legacy engine — reachable regardless of which stage (prepare or commit) produced the fallback reason, because both are proven zero-mutation-on-failure by construction (`engine.commit()` reverts internally before returning). No staleness/consent-token binding needed either: the callback fires with zero time gap between "ask" and "act".
**File:** `model/pdf_text_edit.py`, `model/edit_commands.py`, `controller/pdf_controller.py`

## A "was this command ever confirmed" flag must check what actually happened, not just that execute() succeeded

**Area:** `model/edit_commands.py` (Task 12 P0-C phase 2 — adversarial verification finding, high severity)
**Symptom:** `EditTextCommand._fallback_ever_confirmed` was set `True` after ANY successful `execute()`, including a clean Tier 0/1 win where `confirm_fallback` was never invoked at all (nothing needed consent). A legacy-tier command with no retained forward patchset re-runs the FULL `model.edit_text()` pipeline on every `execute()` call (including redo) — if a LATER `execute()` of that same command genuinely needed a fallback (e.g. the page's Tier 0 eligibility changed since the first call, via an out-of-band mutation like OCR that bypasses `command_manager` entirely and so never clears a stale redo entry), the flag would already be `True` and the confirm callback would be silently skipped — a legacy-fidelity mutation committed with zero prompt, on a command the user only ever consented to as a high-fidelity edit.
**Cause:** the flag conflated "this command has run to completion once" with "the user was actually asked about a fallback and agreed" — those coincide for the common case (fallback needed and confirmed) but not for a genuine Tier 0/1 success, which never calls the callback at all.
**Fix:** extracted the existing chain-shape check (`PDFController._is_notifiable_degrade`) into a shared, Qt-free Model-layer helper (`model.text_commit.dto.is_real_fallback_commit`) and gated `_fallback_ever_confirmed = True` on it instead of on bare `EditTextResult.SUCCESS`; the Controller's own check now delegates to the same helper so the two decisions about the same outcome shape can never drift apart again.
**File:** `model/edit_commands.py`, `model/text_commit/dto.py`, `controller/pdf_controller.py`

## A "did the signal emit" outcome is not "did the edit commit" — the View's success toast must pull the real result

**Area:** `view/pdf_view.py` / `controller/pdf_controller.py` (Task 12 P0-C phase 2 — post-review finding, promoted to a merge blocker)
**Symptom:** `set_mode()`'s mode-switch success toast gated only on `TextEditFinalizeResult.outcome == TextEditOutcome.COMMITTED`. That value is set by the View's finalize path whenever `sig_edit_text.emit(...)`/`sig_move_text_across_pages.emit(...)` itself doesn't raise — it never inspected what the Controller's slot actually did with the request. Once `EditTextResult.FALLBACK_DECLINED` existed (P0-C phase 2), a user who explicitly declined a legacy-fidelity fallback — zero mutation, no undo entry — could still see "文字已儲存" on the very next mode switch, directly contradicting the consent flow's own promise. The same gap pre-dated Phase 2 for `REJECTED_STRICT` and `TARGET_BLOCK_NOT_FOUND`, just with lower stakes (no explicit "I said no" UI action to contradict).
**Cause:** treating "the signal was emitted and the slot didn't throw" as a proxy for "the operation succeeded", when the Controller's slot has several legitimate early-return non-SUCCESS paths that never raise.
**Fix:** added `PDFController.consume_last_edit_result()` — a pull-and-clear API mirroring `consume_last_edit_degraded()` — returning the actual `EditTextResult` of the last commit-producing operation (`edit_text`, `move_text_across_pages`, `add_textbox`; the last one has no `EditTextResult` of its own, so it reports `SUCCESS` unconditionally on reaching its post-command code with no exception). `set_mode()` now pulls this FIRST and only evaluates the degrade-suppression flag when it is exactly `EditTextResult.SUCCESS`; `None` (no commit-producing operation happened, or a controller/mock without the new API) is treated the same as "not SUCCESS" — never as "assume success". (The reset-placement half of this fix had its own bug — see the next entry.)
**File:** `view/pdf_view.py`, `controller/pdf_controller.py`, `view/text_editing.py` (re-exports `EditTextResult` through the existing `view.text_editing -> model.edit_commands` allowlist entry, `pyproject.toml`)

## A "reset at entry" claim is only true if the reset actually runs before every early-return guard

**Area:** `controller/pdf_controller.py` (Task 12 P0-C phase 2 toast fix — adversarial verification finding, high + medium)
**Symptom:** the toast-correctness fix above added `self._last_edit_result = None` to `move_text_across_pages()` and `add_textbox()`, but placed it at the SAME point Phase 1's `self._last_edit_degraded = False` already lived — which, on inspection, sat AFTER both methods' own early-return validation guards (empty text, doc not open, page out of range), not before. A stale `EditTextResult.SUCCESS` left over from an earlier, unconsumed commit-producing interaction (any finalize reason other than `MODE_SWITCH` — e.g. `APPLY`/`FOCUS_OUTSIDE` — never calls `consume_last_edit_result()`, only `set_mode()`'s `MODE_SWITCH` branch does) survived straight through a guard return and was read as THIS interaction's outcome: an empty-text cross-page move could show a `跨頁移動失敗` error toast and a `文字已儲存` success toast simultaneously, for an interaction that mutated nothing.
**Cause:** copying an existing reset's location on the assumption it was already correct, instead of re-deriving "true entry" from scratch for the new field. `edit_text()`'s own reset genuinely does sit before its guard (checked and confirmed during the fix), which made the same placement in the other two methods look consistent — but consistency with a wrong precedent is still wrong. The author flagged this exact risk during design ("this reset placement was a case I explicitly considered and decided not to fix, reasoning it was lower-risk") and the adversarial round proved the reasoning wrong on reachability.
**Fix:** moved both `self._last_edit_degraded = False` and `self._last_edit_result = None` to the literal first lines of `move_text_across_pages()` (before even its request-object normalization) and `add_textbox()` (before either guard) — genuinely before any code path that can return. Two regression tests pin it (`test_stale_last_edit_result_does_not_survive_move_validation_guard`, `test_stale_last_edit_result_does_not_survive_add_textbox_validation_guard`): commit a real edit, leave it unconsumed, then trigger a DIFFERENT interaction's validation-guard failure, and assert the stale value never survives.
**File:** `controller/pdf_controller.py`

## A "default text state" percentage is only as good as its condition list

**Area:** Task 12 coverage evidence (`scripts/measure_type0_funnel.py` vs the 2026-08-12 campaign numbers)
**Symptom:** the campaign's "default-text-state subset: 82.7% ops" (plan §2) and the post-P0-D funnel's honest result — **0 source-bindable shows** on the same document — are both true. The single-hex-`Tj` layer matches exactly (97.2% in both), but the campaign's "default state" did not deduct the conditions the implemented gates actually check: on the reference document every budget-eligible show sits inside an AutoCAD BDC/EMC layer wrapper (`mc_depth != 0` → 100% fail) and 95% use a rotated text matrix compensating `/Rotate 270` in content space (`trm_uniform_scaled` → fail). Publishing the 82.7% as expected product coverage would have overstated reality by the whole number.
**Cause:** "default text state" is not a standard term — any coverage claim quoting it must enumerate the exact conditions (render_mode/rise/hscale/mc_depth/in_bt/trm/origin_reliable) or the number silently measures a different gate set than the code enforces.
**Fix:** the funnel script measures THROUGH the real gate implementations (capability build, decode, reproduction, glyph/width gates) and reports per-condition loss tallies; plan §8 records the two-layer coverage rule (structural family vs actually-processable) and the three follow-ups (budget relaxation, mc_depth tolerance, rotated-Tm) that own the corpus unlock.
**File:** `scripts/measure_type0_funnel.py`, plan §8 2026-08-13 funnel entry

## tracemalloc-wrapped timing windows and iterated-build peaks corrupt benchmark numbers two different ways
**Area:** measurement harnesses (`scripts/benchmark_*`), tracemalloc + timing interaction
**Symptom:** A benchmark comparing an index build against plain replay reported a build premium that was instrumentation, not work; separately, the reported "single build peak" was roughly one whole retained index too high (P3-A review findings F1/F2, both confirmed).
**Cause:** Two distinct mechanisms. (1) Timing samples taken while `tracemalloc` is tracing carry per-allocation overhead (2-4x on allocation-heavy code) that competing stages timed without tracing do not — a systematic cross-stage bias, not noise. (2) A timing loop that keeps `result = fn()` bound across iterations holds iteration N-1's fully-built object alive while iteration N allocates inside the same tracing window, so the peak read once after N builds ≈ true single-build peak + one retained result.
**Fix:** Never report timings from inside a tracemalloc window; time clean first, then trace exactly ONE extra throwaway build in its own `gc.collect()` → `start()` → build → `get_traced_memory()` → `stop()` window for the peak.
**File:** `scripts/benchmark_replay_index_spike.py` (`_single_build_peak`; stage timings taken outside tracing)

## sys.getsizeof on a slotless dataclass misses the per-instance __dict__ that dominates its memory
**Area:** memory accounting (`_deep_size`-style recursive sizeof), dataclass instances
**Symptom:** A "deep" recursive `sys.getsizeof` walker that recursed into dataclass FIELDS reported bytes/ShowOp far below reality — the walker skipped the ~1 KB per-instance `__dict__` container that IS the dominant cost of a 24-field slotless dataclass.
**Cause:** `sys.getsizeof(instance)` returns only the object header; the instance `__dict__` is a separate object, and iterating `dataclasses.fields` sizes the VALUES while never sizing the dict container holding them.
**Fix:** For slotless dataclasses, recurse into `vars(obj)` (the `__dict__` itself) so the container, its keys, and its values are all counted; fall back to per-field walking only for `__slots__` classes (no `__dict__` to size).
**File:** `scripts/replay_index_spike.py` (`_deep_size`)

## Provenance fields on compared dataclasses silently break equality pins
**Area:** `model/text_commit/replay.py` (`PageReplay`), frozen-dataclass contracts generally
**Symptom:** Adding the P3-B budget-attestation field `max_decoded_bytes` to `PageReplay` broke `test_streams_within_budget_replay_identically`, which asserts a smaller-budget replay of in-budget streams equals the default-budget replay — dataclass `__eq__` folds every field, so recording HOW a result was produced changed WHAT it compares as.
**Cause:** Dataclass equality is field-wise by default; provenance/attestation metadata is not part of a result's semantic identity, but a plain field makes it so.
**Fix:** Declare provenance metadata with `field(compare=False)` (repr keeps it visible, consumers still read the value, equality stays semantic). `ReplayEvidence.__post_init__` still refuses `max_decoded_bytes is None` — the attestation's purpose — without perturbing any equality pin.
**File:** `model/text_commit/replay.py` (`PageReplay.max_decoded_bytes`)

## PyMuPDF get_pixmap/get_text each build a private DisplayList/TextPage per call
**Area:** `model/text_commit/verify.py` / `preview.py` render pipeline, any PyMuPDF perf work
**Symptom:** Source-level grep shows zero `get_displaylist`/`get_textpage` calls in `model/text_commit`, yet the P3-C bridge census's class-level probes count THREE DisplayList builds and THREE TextPage builds per warm preview keystroke (~99 ms each on the dense synthetic page) — six independent full content-stream interpretations, none reused, ≈93% of post-P3-C warm render time.
**Cause:** `Page.get_pixmap` internally constructs its own DisplayList before rasterizing, and `Page.get_text` constructs its own TextPage — every call re-parses the page's content stream from scratch. The interpretation cost hides inside convenience utils, so call-site inspection undercounts it structurally; also note the nesting when timing (a wrapped `get_pixmap`'s elapsed INCLUDES its nested `get_displaylist`'s — never sum nested primitive timings).
**Fix:** Attribute interpretation cost by wrapping the `fitz.Page` class methods, not by grepping call sites (`scripts/benchmark_p3c_stage_census.py`'s `StageProbe`). The reuse lever (one post-patch DisplayList + one TextPage shared across verify extraction/raster and the final preview raster) is the registered P3-D candidate — see the plan's §6c/§8.
**File:** `scripts/benchmark_p3c_stage_census.py`; `plans/archive/task13-p3c-preview-postprepare-latency.md` §6c

## Untyped ctypes windll call silently truncates GetCurrentProcess's pseudo-handle
**Area:** Windows harness/instrumentation code using ctypes (`GetProcessMemoryInfo` etc.)
**Symptom:** `ctypes.windll.psapi.GetProcessMemoryInfo(ctypes.windll.kernel32.GetCurrentProcess(), ...)` fails with return 0 — and `GetLastError()` reads 0, so there is no diagnostic at all; a broad `except`/fallback then hides the failure as a silent `None` (the P3-C bridge census's memory snapshots came back null until probed directly).
**Cause:** Without an explicit `restype`, `GetCurrentProcess()`'s HANDLE comes back through the default c_int conversion, and without `argtypes` the 64-bit pseudo-handle is truncated on the way into the next call; `use_last_error=True` is also required for `ctypes.get_last_error()` to capture anything.
**Fix:** Use `ctypes.WinDLL(..., use_last_error=True)`, set `GetCurrentProcess.restype = wintypes.HANDLE`, and give the consuming function full `argtypes`/`restype` (`[wintypes.HANDLE, POINTER(struct), wintypes.DWORD]` → `BOOL`). Typed, the same call succeeds.
**File:** `scripts/benchmark_p3c_stage_census.py` (`_working_set_snapshot`)

## PyMuPDF's DisplayList and TextPage convenience builders use different rotation conventions
**Area:** PyMuPDF page interpretation, rotated pages
**Symptom:** One shared interpretation appears correct on unrotated pages but shifts text or changes raster bytes at 90/270 degrees.
**Cause:** `Page.get_textpage()` temporarily derotates the page, while `Page.get_displaylist()` bakes page rotation into the display-list transform. They are not interchangeable views of one coordinate system.
**Fix:** Keep two explicit products in `PageInterpretation`: a rotation-faithful DisplayList for raster output and a derotated TextPage for full rawdict identity. Treat their coordinate contracts as part of the type's invariant.
**File:** `model/text_commit/interpretation.py` (`PageInterpretation`)

## Composing derotation onto a DisplayList is not raster-byte stable
**Area:** PyMuPDF raster reuse, `/Rotate`, `/UserUnit`, and CropBox handling
**Symptom:** A DisplayList built under a derotated page and then rasterized with a composed rotation matrix produces a visually plausible image whose dimensions or PNG bytes differ from `Page.get_pixmap()`.
**Cause:** The legacy raster path's page rotation, crop translation, and user-unit transforms are baked in a specific order. Reconstructing that order outside the utility is not byte-stable, especially for rotated CropBoxes and non-default `/UserUnit`.
**Fix:** Build and retain a separate rotation-faithful DisplayList for all raster calls. The premise probe includes negative fixtures proving the composed-derotation alternative diverges.
**File:** `scripts/probe_p3d_interpretation_equivalence.py`; `model/text_commit/interpretation.py`

## DisplayList.run is unusable through the PyMuPDF 1.27.1 Python wrapper for clipped stext reuse
**Area:** PyMuPDF low-level devices
**Symptom:** Calling the public-looking `DisplayList.run()` with a clipped stext device raises or cannot express the exact legacy clipping operation.
**Cause:** The 1.27.1 wrapper does not expose the needed device/matrix/scissor combination compatibly, although MuPDF's underlying display-list runner does.
**Fix:** Keep the compatibility shim isolated in `PageInterpretation`: invoke the low-level run with the exact matrix and scissor, and pin it against independent legacy `get_text` results.
**File:** `model/text_commit/interpretation.py` (`clipped_rawdict` path)

## MEDIABOX_CLIP is not invariant under a quarter-turn CTM
**Area:** clipped stext extraction on rotated pages
**Symptom:** A reused clipped TextPage matches at rotation 0 but drops or admits boundary glyphs at 90/270 degrees when `TEXT_MEDIABOX_CLIP` is enabled.
**Cause:** The media-box clipping flag is applied in the stext device's coordinate space; feeding a non-identity quarter-turn CTM changes which boundary is clipped.
**Fix:** Run clipped stext in the derotated text convention with the legacy clip expressed in that convention. Preserve dedicated 0.1-point boundary and negative-control fixtures.
**File:** `scripts/probe_p3d_interpretation_equivalence.py`; `model/text_commit/interpretation.py`

## Rawdict Python object construction can dominate after interpretation reuse
**Area:** dense-page text verification performance
**Symptom:** Removing redundant DisplayList/TextPage builds does not make warm dense-page verification proportional to the remaining MuPDF interpretation count.
**Cause:** `extractRAWDICT()` still materializes a large nested Python dict/list tree. That allocation and conversion cost survives even when the underlying TextPage is reused.
**Fix:** Treat extraction shape reduction as a separate measured follow-up; do not attribute all residual time to content-stream interpretation or add an unproven private-structure shortcut.
**File:** `model/text_commit/verify.py`; follow-up registered in `TODOS.md`

## A PageInterpretation must not outlive the content-stream mutation window that created it
**Area:** `PlanPreviewRenderer`, scratch apply/revert lifecycle
**Symptom:** Reusing an interpretation after scratch streams have been reverted yields stale pixels/text, retains MuPDF objects, or makes later cleanup order-dependent.
**Cause:** A DisplayList/TextPage is a snapshot of the page at construction time; reverting the document does not mutate that snapshot into the old page.
**Fix:** Construct the post-patch interpretation after apply, use it for verification and final raster, release it idempotently in a nested `finally`, and only then revert streams. Never place it in the engine or session cache.
**File:** `model/text_commit/preview.py`; `model/text_commit/interpretation.py`

## Process-global PyMuPDF rendering switches belong in every reusable baseline key
**Area:** renderer caches, `fitz.TOOLS`
**Symptom:** A baseline built under one small-glyph, quad-correction, or anti-alias configuration is reused after another subsystem changes that global, producing inconsistent text geometry or pixels.
**Cause:** These settings live outside the document and page object, so page xref and content fingerprints cannot detect them.
**Fix:** Snapshot all three settings into `PreStateBaselineKey` on every lookup. Any future global that influences extraction or raster output must be added to the key and to the separate governance/reset follow-up.
**File:** `model/text_commit/verify.py` (`PreStateBaselineKey`)

## Building a TextPage can make inherited rotation explicit
**Area:** PyMuPDF inherited page attributes, document serialization
**Symptom:** A read-only-looking text interpretation changes whether `/Rotate` is inherited or explicitly present on the page object.
**Cause:** PyMuPDF's existing get-textpage derotation dance may write an explicit rotation value while restoring effective rotation. This is pre-existing library behavior, not introduced by interpretation reuse.
**Fix:** Compare effective page behavior and the established fingerprint contract, not raw inheritance spelling, unless a task explicitly requires object-graph preservation. Do not widen P3-D into a PyMuPDF serialization rewrite.
**File:** `model/text_commit/interpretation.py`; characterized by `scripts/probe_p3d_interpretation_equivalence.py`

## Diagnostic funnels must include page-level production refusals in eligibility
**Area:** `scripts/measure_type0_funnel.py`, `model/text_commit/inspect.py`
**Symptom:** A partial show from a malformed replay, or a show whose content stream is shared by another page, can be counted as source-bindable even though production rejects it.
**Cause:** Recording a page diagnostic does not make it a gate, and show-local gate vectors can omit production checks performed before or after binding.
**Fix:** Compute malformed-replay and shared-content-stream eligibility once per page/stream, include both in the main fold and independent sole-loss vector, and emit affected page/show incidence.
**File:** `scripts/measure_type0_funnel.py`

## Same-face proofs must not succeed over an empty glyph witness set
**Area:** `scripts/audit_same_face.py`
**Symptom:** An all-empty embedded `glyf` table can classify an unrelated candidate as `A_same_gid_exact` without comparing any glyph or metric.
**Cause:** `max(active, default=-1)` passes the bounds check and an empty comparison loop leaves the exact flag true.
**Fix:** Return unproven immediately when `_active_gids` is empty, before computing any same-GID, outline, or renumbered proof.
**File:** `scripts/audit_same_face.py`

## CMap result caps do not bound repeated range-expansion work
**Area:** `scripts/measure_type0_funnel.py`
**Symptom:** Many overlapping full-span `bfrange` records repeatedly enumerate the same characters even after the corpus union stops growing.
**Cause:** The per-font cap bounds stored distinct output, not the work spent revisiting duplicate destination ranges.
**Fix:** Track covered scalar intervals, materialize only uncovered portions, and retain the distinct-character cap and exact truncation semantics.
**File:** `scripts/measure_type0_funnel.py`

## TTC face multiplicity does not imply distinct glyph programs
**Area:** `scripts/audit_same_face.py`
**Symptom:** Every subset matching a multi-face TTC was classified `face_ambiguous`, even when all faces referenced byte-identical `glyf`, `loca`, and `hmtx` tables.
**Cause:** The proof counted matching face names instead of distinct glyph programs. TTC faces can share one program while exposing different cmaps.
**Fix:** Classify multiple allowed exact matches as `A_same_gid_exact_shared_program` only when their raw program tables, UPEM, and glyph count agree; require every matched face to map each supplied character to the same non-empty GID.
**File:** `scripts/audit_same_face.py`

## Composite closure includes empty embedded component glyphs
**Area:** `scripts/audit_same_face.py`
**Symptom:** A candidate with a real component glyph could pass an outline proof when the embedded composite referenced the same GID but its component entry was empty.
**Cause:** The active-GID scan excludes empty glyphs, so component equality was never checked even though an active composite referenced the GID.
**Fix:** Extend the same-GID comparison transitively through every component of every active composite and compare bytes and metrics at those GIDs too.
**File:** `scripts/audit_same_face.py`

## Shared glyph tables alone do not prove identical rendering programs
**Area:** `scripts/audit_same_face.py`
**Symptom:** TTC faces with identical raw `glyf`/`loca`/`hmtx` bytes can be admitted as one shared program even when they interpret or render those bytes differently.
**Cause:** Glyph interpretation depends on fields such as `head.indexToLocFormat` and `hhea.numberOfHMetrics`, while global hinting and other unrecognized tables can change rendering despite identical glyph-table bytes.
**Fix:** Pin the interpretation fields explicitly and fail closed on table presence and byte identity for every table not proven irrelevant to the PDF consumption model.
**File:** `scripts/audit_same_face.py`

## Shared-content diagnostics need a fail-closed inverse index
**Area:** `scripts/measure_type0_funnel.py`, `model/text_commit/inspect.py`
**Symptom:** Scanning every page for every content stream was quadratic, while an unreadable `/Contents` on any page could abort the entire document report.
**Cause:** The diagnostic reused the production single-stream query inside a page/stream loop and read each page before isolating malformed content references.
**Fix:** Build `stream_xref -> owner pages` once, retain an `unknown_pages` set that makes every other page fail closed, and count unreadable pages instead of aborting the document.
**File:** `scripts/measure_type0_funnel.py`

## FontFile2 rewrites can remain invisible to the live MuPDF font cache
**Area:** `scripts/probe_type0_mutation_premises.py`, future Type0 augmentation
**Symptom:** Replacing FontFile2 in place or repointing the descriptor to a fresh stream does not make a previously missing glyph render on the same document handle; save/reopen does.
**Cause:** MuPDF retains font state beyond the rewritten PDF objects. `fitz.TOOLS.store_shrink(100)` refreshes the same handle, but it is process-global and the single-threaded probe cannot prove concurrent worker safety.
**Fix:** Keep live Tier 1b augmentation disabled until coordinator-level exclusion makes the global flush safe or a non-global same-handle refresh is proven. Reopen is evidence, not authorization to swap a live session handle.
**File:** `scripts/probe_type0_mutation_premises.py`

## `xref_set_key` array paths are not descendant-dictionary mutation
**Area:** `model/text_commit/cid_fonts.py`, future Type0 augmentation
**Symptom:** Writing `DescendantFonts/0/DW` through `xref_set_key` destroys the descendant array instead of updating its first dictionary.
**Cause:** PyMuPDF key paths traverse dictionaries, not PDF array indices; `0` is planted as dictionary syntax rather than interpreted as an array element.
**Fix:** Parse the descendant value, modify the dictionary object, serialize it with `serialize_pdf_value`, and rewrite the actual descendant xref or complete inline array.
**File:** `scripts/probe_type0_mutation_premises.py`

## MuPDF readback normalization is wider than the PDF-value serializer contract
**Area:** `model/text_commit/cid_fonts.py`
**Symptom:** A value serialized with hex bytes and an integral float can read back from `xref_object()` as an escaped literal string and an int.
**Cause:** MuPDF is free to reserialize equivalent PDF object syntax, while the bounded parser deliberately does not unescape literal strings and distinguishes ints from floats.
**Fix:** Define the writer contract as type-sensitive `parse_pdf_value(serialize_pdf_value(v))`; use MuPDF readback only for the proven name/ref/int/array/dict leaves and keep byte serialization hex-only.
**File:** `model/text_commit/cid_fonts.py`

## Restore stream bytes before restoring the stream dictionary
**Area:** `scripts/probe_type0_mutation_premises.py`; **now enforced in `model/`** — `model/text_commit/inspect.py` (`restore_stream_storage`)
**Symptom:** Restoring a FontFile2 dictionary and then calling `update_stream` changes `/Length` and can add `/Filter`, so object identity is lost even when decoded bytes match.
**Cause:** `update_stream` owns stream compression metadata and rewrites the dictionary after the caller restored it.
**Fix:** Restore decoded bytes with the intended compression first, then restore the saved stream dictionary body; verify decoded bytes, object body, and page fingerprint independently. Task 15 P4-B2 slice 1 turned this from a probe-only finding into a chokepoint: `restore_stream_storage` writes `update_stream(xref, raw, compress=False)` **before** `update_object(xref, obj)`, always in that order, with a three-way self-check (raw bytes, object text, re-decoded content) and a non-raising fallback to a decoded-bytes-only restore on any mismatch.
**File:** `scripts/probe_type0_mutation_premises.py`; `model/text_commit/inspect.py` (`restore_stream_storage`)

## `fitz.Font(fontbuffer=...)` returns the head bbox for every glyph
**Area:** PyMuPDF font wrappers, glyph geometry
**Symptom:** `fz_bound_glyph` on a `fitz.Font` built from a font buffer returns the same font-wide box for every gid.
**Cause:** `Font.__init__` passes `use_glyph_bbox=0` to `fz_new_font_from_buffer`, so MuPDF answers with the `head` table bbox.
**Fix:** Use the PDF-loaded font from inside a device hook (`span.font()`), or `mupdf.fz_new_font_from_buffer(None, buf, 0, 1)`. MuPDF's per-glyph bound is a FreeType CONTROL box: on curved glyphs it equals fontTools' `ControlBoundsPen`, not `BoundsPen` (a superset of ink by at most one control-point overshoot).
**File:** `scripts/painter_geometry.py`; `scripts/painter_evidence.py`

## Trace items with `gid = -1` are ToUnicode continuation items
**Area:** texttrace / `fz_text_span` items
**Symptom:** A CID whose ToUnicode maps to two codepoints produces an extra span item with `gid = -1` and `ucs` set; counting items per show over-counts glyphs.
**Cause:** MuPDF appends one item per Unicode codepoint; only the first carries the glyph.
**Fix:** Drop items with `gid < 0` before any per-glyph geometry or join.
**File:** `scripts/painter_evidence.py:_GlyphBoundsDevice`

## `get_bboxlog(layers=True)` and `span['font']` carry document identity
**Area:** census privacy (§10 data policy)
**Symptom:** The bboxlog layer name is the OCG label; the trace span's `font` is the basefont name; fontTools exception messages contain glyph names (`uni518D`).
**Cause:** Convenience fields the wrappers add for debugging.
**Fix:** Run the bbox device with `inc_layers=False`, never read `span['font']`, and map every fontTools failure to a closed slug at the oracle chokepoint (`GeometryUnavailable(slug)` whose `str()` is the slug alone).
**File:** `scripts/painter_geometry.py`; `scripts/painter_evidence.py`; `scripts/measure_p4b2_shadow_census.py`

## PyMuPDF's bbox device is a Python callback per drawing op
**Area:** `scripts/painter_evidence.py:run_bboxlog` (P4-B2 spike), `fitz.JM_new_bbox_device`
**Symptom:** The O1-only evidence build took 32 s on the densest sealed CAD page; 14.7 s of it was `get_bboxlog`-style collection — 1,103,625 entries, one Python-level hook call per `fill_path`/`stroke_path`, while the page's text is 19,776 glyphs.
**Cause:** PyMuPDF 1.27 implements the bbox device in Python (`jm_bbox_*` hooks on an `FzDevice2`), so its cost scales with EVERY drawing operation on the page, not with text.
**Fix:** A production slice must not run the bbox device over whole pages: the glyph device (C-side `fz_bound_glyph` per glyph, 3.7 s on the same page) carries the fill-mode geometry, and the stroke-mode expansion can be computed from the glyph union plus `linewidth × miterlimit` (or the show treated as ambiguous) without O3. Keep the bboxlog as a census-time cross-check only. Cache evidence per page; the typical page costs 0.3 s cold / 0.02 s warm.
**File:** `scripts/painter_evidence.py`; `scripts/benchmark_p4b2_painter_evidence.py`

## One font unit is not below the gate's 0.05 pt overlap epsilon
**Area:** `model/text_commit/glyph_boxes.py`, `model/text_commit/plan.py` overlap epsilon
**Symptom:** It is tempting to treat the one-font-unit pad on a glyph box as noise that the planner's `0.05` pt overlap epsilon already absorbs, and to drop it.
**Cause:** The pad is in FONT units and the epsilon is in POINTS; the conversion is the font size over the units-per-em. One unit exceeds 0.05 pt as soon as `font_size > 0.05 * upem`, which on the fixture face (upem 256) is only 12.8 pt — inside ordinary body-text range, and far inside heading range. Low-upem faces make it worse, not better.
**Fix:** Always apply the pad to the unit box before scaling into text space; never assume it is sub-epsilon at the point where the two are compared. The pad is also what makes the box safe under either reading of whether FreeType translates a COMPOSITE outline by `lsb - xMin` (unmeasured: 0 of 50,483 fixture gids are composites with `lsb != xMin`), which is why a composite whose shift exceeds one unit is refused outright rather than guessed at. **Scope correction (2026-09-04):** the exact arm no longer HAS an overlap epsilon — see "A tolerance in an exact ink test must run in the conservative direction" below; the 0.05 pt this entry compares against now lives only on the advance/reach path, where the arithmetic above is still exactly why a pad may not be assumed away.
**File:** `model/text_commit/glyph_boxes.py::glyph_unit_box`

## A box re-derived in a different coordinate space cannot stand in for the original in an overlap test
**Area:** `scripts/measure_p4b2_shadow_census.py` production-arm re-validation
**Symptom:** The obvious way to validate a glyph box against the O1 device (which lives in the spike evidence bundle's DEROTATED page space) was to reuse it for the row's admit/refuse decision too, and skip a second frame-space computation as redundant work.
**Cause:** `AABB(rotate(rect)) != rotate(AABB(rect))` in general — an axis-aligned bounding box is not rotation-invariant, so a box built in derotated space and a box built in visual-frame space can disagree about whether two shapes overlap even though both bound the SAME ink. Reusing the derotated box for the decision would make the census's "production" verdict a different function from the one `prepare_plan` actually runs, silently, on every rotated page.
**Fix:** Keep two computations with one job each: the REAL `plan._painter_glyph_ink`/`plan._glyph_ink_overlap` (frame space) decide the row, unchanged; a same-preconditions mirror (`_derotated_glyph_ink`, base-matrix space) exists only to compare against the O1 device box and to name why a row fell to reach. A `production_mirror_disagrees` counter (must stay 0) certifies the two preconditions chains have not drifted apart — the safety obligation (`glyf_box_violation == 0`) is only a statement about production once that counter is verified zero.
**File:** `scripts/measure_p4b2_shadow_census.py::_derotated_glyph_ink`, `ShadowCensus._shadow_ink`

## A cached per-page bundle fetched from two call sites double-counts its own page-level counters
**Area:** `scripts/measure_p4b2_shadow_census.py::ShadowCensus._page_evidence`
**Symptom:** Wiring a second consumer (the production arm's O1 cross-check) onto the same per-page `PagePainterEvidence` the exact arm already builds was written as a second `self._page_evidence(page.number)` call inside its own try block, mirroring the existing call's shape.
**Cause:** `_page_evidence` IS safe to call twice — `shadow.evidence` caches the bundle by page number — but its counter bookkeeping (`evidence_pages`, `evidence_builds`, every `bundle.counters` key) is gated on a SEPARATE `self._evidence_pages_seen` set keyed the same way, so a second call is silently free of counting, not silently wrong; the risk is a future caller assuming each call counts and being surprised the totals do not move. The one genuinely wrong shape would be fetching evidence independently in `_record_production` after the exact arm's own fetch failed inside its `try:` and left the local `evidence` name unbound outside it (a real `UnboundLocalError` in the reference shape this pitfall started from).
**Fix:** Fetch `evidence` ONCE per row, outside and before both the exact arm's `try:` block and the production arm's call, and pass the SAME value into both. Never fetch a cached-by-key bundle a second time inside a nested `try:` whose failure path would leave the name unbound for a sibling block to read.
**File:** `scripts/measure_p4b2_shadow_census.py::ShadowCensus._record`

## get_texttrace()'s linewidth is never the document pen

**Area:** PyMuPDF `Page.get_texttrace()`; `model/text_commit/replay.py` (ShowOp recording)

**Symptom:** Using the `linewidth` field from `get_texttrace()` as the stroke pen width for a render-mode-2 show produces wrong geometry. On one page of a fixture, `type=1` spans report `linewidth` 0.702 against a real pen 0.40114 (1.75× discrepancy). On another page, type-1 spans report 1.5 against a real pen 0.51429 (2.9× discrepancy) — 1.5 is a stale graphics-state `w` from elsewhere on the page, not a size-proportional fallback.

**Cause:** `get_texttrace()` builds character boxes from FreeType metrics using a fallback when MuPDF's text-trace span lacks the pen width in the graphics state it captured. On one page, the fallback is `0.05 × glyph_size`. On another, a previously-set `w` operand is stale in the replay scope. Either way, the tracer's value never equals the document's `w` operand that actually strokes the glyphs.

**Fix:** Never read the pen from texttrace; read it from the `w` operator and any `gs`-invoked `/LW` in the graphics state where the show executes. `replay.py`'s `ShowOp` records the STREAM-level pen evidence during page stream replay; every caller (the stroke ink bound in `model/text_commit/plan.py::_prove_stroke_pen`/`_resolve_stroke_pen`) must consult that recorded evidence, not the tracer's `linewidth`.

**Amended 2026-09-08 (T16-4X S1) — what "recorded" actually means changed.** `ShowOp` does NOT resolve `/LW` itself, and never has by design (tandem plan D8: replay has no document handle, so ExtGState resolution is the PLANNER's job, against the page's `/Resources /ExtGState`). What replay records is the ORDERED `pen_events` log — `("w"|"j"|"M", value)` and `("gs", name)` entries in stream order, plus a `(op, None)` entry for a malformed operand — and `plan._resolve_stroke_pen` replays that log from the initial graphics state to produce the actual pen. The first production spelling of that replay had its own version of this pitfall: it read `ShowOp`'s convenience scalar fields (`line_width`, an unordered ExtGState lookup) instead of the ordered log, and applied a present `/LW` over the recorded `w` regardless of which ran LAST in the stream — see the "ExtGState /LW applied over w regardless of order is a false safe" entry. The lesson generalizes: recording a scalar "the effective pen" is itself a texttrace-shaped mistake one level down — only the ORDERED EVENT LOG is safe to build a proof on.

**File:** `model/text_commit/replay.py` (ShowOp and get_texttrace callers); evidence and implications in `plans/task16-4-tandem-bold-commit.md` E2

## Synthetic bold is a second painter, and the span's bold flag is not set for it
**Area:** `model/pdf_text_edit.py` legacy redact-and-reinsert; any bold detection over `get_text("dict")`
**Symptom:** Editing a visibly bold CJK heading returned text at the right position, in the right font, at the right size — and the result was no longer bold. Nothing raised, nothing warned, and the font name in the properties panel was unchanged, so the loss reads as a rendering or font-substitution bug and sends you hunting through the font-resolution helpers, which turn out to be innocent on this path.
**Cause:** The face has no bold cut (標楷體 / `DFKaiShu-SB-Estd-BF` ships none), so Word fakes the weight by painting the same glyphs **twice**: a fill pass and then a stroke pass. `page.get_texttrace()` shows the pair plainly — `type=0` at seqno N and `type=1` with `linewidth=0.702` at seqno N+1, same font, same size, same string. `get_text("dict")` reports only ONE span for the pair and its `flags` is `8`, i.e. **bit 4 (bold, 16) is clear** — the weight exists nowhere in the font name, nowhere in the flags, and only in the co-presence of a second painter. Any edit path that rebuilds a run from (text, font, size, color, flags) therefore reconstructs it faithfully by every property it can see, emits one fill-only painter, and silently discards the half of the appearance it never modelled.
**Fix:** Treat "is this run bold" as a question about the page's painter sequence, not about the span record: look for a `type != 0` twin over the same glyphs before deciding a run is safe to rebuild. Any engine that cannot patch both painters together must refuse the target rather than rewrite one of them — patching the fill alone leaves a stale stroke ghost, which is worse than refusing. This is exactly what the duplicate-painter admission gate is for, and why `model/text_commit/plan.py` rejects `render_mode != 0` as `UNSUPPORTED_TEXT_STATE`. When verifying which engine actually ran, note that non-strict `tiered` falls back to `legacy` on refusal and reproduces the identical damage: set `TEXT_COMMIT_STRICT=1` or you cannot distinguish "the tiered engine committed and got it wrong" from "the tiered engine refused and legacy did the damage".
**File:** `model/text_commit/plan.py` (`render_mode != 0` refusal); reproduced against `test_files/[HVAC_DWG_PDF]` page 1; registered as `TODOS.md` Task 16 (T16-4)
**Correction (2026-09-05, T16-4 design panel):** the "second painter" is a `get_texttrace()` artefact. The raw content stream has **zero `1 Tr`**; each bold run is ONE show op in render mode 2 (`2 Tr`, `w = size/35`, `[<hex>] TJ`), which MuPDF reports as two device spans (type 0 then type 1). The trace's `linewidth` is not the document pen either (0.702 vs a real 0.40114). So there is no pair to commit in tandem: a string-operand splice leaves `2 Tr`/`w` untouched by construction, and the real blockers are `NOT_SINGLE_LITERAL_TJ` (fires before the render-mode gate) and the missing stroke ink bound in `_painter_glyph_ink`. Plan: `plans/task16-4-tandem-bold-commit.md`. **Correction (2026-09-06, S0 fold 2):** the premise was refuted by S1's render-mode ladder — one logical bold run is one mode-2 ShowOp, so no pairing/tandem patch is needed. **Correction (2026-09-08, T16-4X S1 landed):** the Fix paragraph's "any engine that cannot patch both painters together must refuse the target" and its `render_mode != 0 → UNSUPPORTED_TEXT_STATE` example are now the PRE-S1 behaviour, not the current one. `plan.tier0_show_gate`'s render-mode ladder admits `render_mode == 2` behind a PROVEN stroke pen (`_prove_stroke_pen`/`_resolve_stroke_pen`) — the "patch both painters together" framing was always slightly off for this fixture (there is one show op, not two painters to patch in tandem — see the correction above), and is now also off as a description of what the engine refuses: modes 1 and 4-7 still refuse structurally, mode 3 is refused only until S7, and mode 2 refuses only when its pen cannot be proven. See ARCHITECTURE §10.1.8 for the current ladder.

## A rotation exemption gated at one of two rule sites is no exemption at all
**Area:** `model/text_block_parsing.py` — `_build_paragraphs` paragraph splitting
**Symptom:** Vertical (rotation 90/270) blocks were still torn apart after a guard was
added that was believed to exempt them. A wrapped vertical project title split in two;
worse, `_merge_vertical_paragraphs` then unioned the orphan fragments into *neighbouring
blocks* (`pg17_vmerge_12 'D17\nD17\nD7 AHU'` on the HVAC fixture, with '303' stranded), so
a paragraph-mode edit clicked on one label redacted a run belonging to another.
**Cause:** The three cell-splitting rules run at two call sites — (a)/(a2) inside
`_block_paragraph_units`, (b) inside `_build_paragraphs`. The `split_cells` guard was a
local of the first function, so the second one never saw it. A vertical MuPDF "line" is a
*column*, so adjacent lines of one block have disjoint x-ranges and rule (b)'s
overlap test rejects every pair.
**Fix:** Extract the predicate (`_block_splits_cells(block_runs)`) and call it at *both*
sites, so they cannot disagree. Generally: when a guard governs a multi-stage pipeline,
make it a named function the whole pipeline consults, not a local of stage one.
**File:** `model/text_block_parsing.py` — `_block_splits_cells`, `_build_paragraphs`

## The operator gate masks every gate behind it — a funnel that reports one code is not a funnel

**Area:** `scripts/measure_tier_funnel.py` (measurement instrument)
**Symptom:** An instrument that mirrors gates reports every sample as failing the *first* gate (e.g. `not_single_literal_tj` for all 292 edit-level samples), obscuring the fact that 100 % of the same samples would fail the *second* gate (`mc_wrapper_not_pure_layer`) if the first were lifted. The funnel's output looks like a breakdown but is in fact a projection — a point measure masking all variation behind the gate.
**Cause:** The instrument mirrors the gates' order and short-circuits at the first refusal, never reaching the deeper gates. When two gates fire in sequence and the first one catches everything, the mirror's count looks like evidence of a gate being "the problem" when in fact both gates are failures and lifting the first merely exposes the second.
**Fix:** Any instrument that mirrors gates must call the *production* entry points instead, step through every gate on every sample in the production order, and record which gate (if any) fires first for each sample. The funnel's `bind_source_text` and `prepare_tier0_plan` calls now go through production, not mirrors, so the reported codes are what the engine actually refuses and the gate ordering is the real one. Cross-reference `scripts/audit_tier_coverage.py` and `scripts/census_show_shapes.py` for correct pattern: call production functions, read only their `reason` codes, never hand-mirror.
**File:** `scripts/measure_tier_funnel.py`; `scripts/audit_tier_coverage.py` and `scripts/census_show_shapes.py` as reference implementations.

---

## A literal-string bare EOL is one 0x0A, not the raw bytes

**Area:** `model/text_commit/pdf_lexer.py::decode_literal_string`
**Symptom:** A PDF document's literal string `(a<CR>b)` or `(a<CRLF>b)` gets decoded and stored as the raw 0x0D or 0x0D 0x0A bytes, where PDF 32000-1 §7.3.4.2 specifies that a bare EOL (not a backslash-escape, not line continuation) must be treated as one 0x0A. Downstream code like `replay.py:368`, `verify.py:449`, and `glyph_boxes.py:225` that call the decoder then build offsets or perform byte comparisons against MuPDF's own extraction (which correctly decodes to one 0x0A), causing subtle mismatches on every such literal.
**Cause:** The `decode_literal_string` loop only special-cased backslash-escaped EOL (line continuation, correctly swallowed to zero bytes) but copied a bare 0x0D or 0x0D 0x0A pair through unchanged.
**Fix:** Before the existing backslash branch, add a check for bare 0x0D: append one 0x0A and consume a following 0x0A if present (collapsing CRLF to LF), then continue. Bare LF alone already falls through to the byte-copy branch and was already correct. This is a chokepoint fix: `replay.py`, `verify.py`, and `glyph_boxes.py` all import and call the same function and automatically inherit the corrected behavior.
**File:** `model/text_commit/pdf_lexer.py` (`decode_literal_string`, line ~214); indirectly tested by `scripts/measure_tier_funnel.py`, `scripts/audit_tier_coverage.py` and any fragment-splice proof in `S5`.

---

## An audit that mirrors a gate goes stale the day the gate moves

**Area:** `scripts/audit_tier_coverage.py::_classify_show` (measurement instrument)
**Symptom:** The audit reported 100 % `unsupported_text_state` on every marked-content-wrapped show (CAD-drawing 28043/28043, office-report 2237/2237) and every quarter-turn rotated-TM show (vertical-1p, CAD), long after Task 13 P1 and P2 shipped real admission for `/OC` default-visible layers and quarter-turn TRMs. The audit appeared to prove those shapes were unmeasurable when in fact the audit's own gates were stale.
**Cause:** The instrument's `_classify_show` hand-mirrored the production gates, checking `mc_depth != 0` and `not show.trm_uniform_scaled` as simple folds into a single `UNSUPPORTED_TEXT_STATE` predicate. When production's real gates (`marked_content.admit_show_wrappers` and `transforms.admission_verdict`) moved, the mirror was not updated and went stale.
**Fix:** Call the production admission functions directly instead of mirroring them — `admit_show_wrappers(doc, page, show, wrappers=..., emc_underflows=...)` and `admission_verdict(page, show.tm, show.ctm, frame=frame)` — and keep each gate's own refusal code. These two checks now use production admission; the audit as a whole remains a structural upper bound, not a production verdict. Any instrument that mirrors a gate must be treated as carrying a stale implementation debt and updated every time the gate moves.
**File:** `scripts/audit_tier_coverage.py` (`_classify_show`, `audit_page`); `marked_content.py` and `transforms.py` for the production gates that must be called instead.
**Amended 2026-09-08 (T16-4X S1):** the whole show-level ladder now lives in ONE place, `plan.tier0_show_gate` (plus `inspect.trm_bind_rejection` for the TRM rung), and `_classify_show` calls it directly rather than hand-mirroring any part of it — the class of staleness this entry describes cannot recur for the gates `tier0_show_gate` owns, because the audit is no longer a second implementation to fall behind.

---

## Content-stream graphics state scoping requires tracking q/Q pairs, not byte order

**Area:** Plan design evidence collection (T16-4 E8 evidence re-run)
**Symptom:** A claim that `/GS7 gs` is "in scope at a show" reads as true from stream-offset order alone (gs at offset 150, shows at offset 703+) but is false once `q`/`Q` scoping is honored. The two `/GS7 gs` calls sit inside one `q...Q` pair (a placeholder header run) that closes before any mode-2 show is reached, so every mode-2 show actually sees an empty graphics-state stack.
**Cause:** PDF graphics state set by the `gs` operator is part of the graphics state and is popped by the next enclosing `Q` (restore graphics state), so "occurs earlier in byte order" does **not** mean "is in force at". A naive byte-order scan of the content stream will miss the q/Q nesting and report false positives.
**Fix:** Any code that reasons about graphics-state operators (`gs`, font, color, pen width, text state, etc.) that are "in scope at a show" must track a graphics-state stack through every `q` (push) and `Q` (pop) across the full ordered stream sequence, mirroring the state-stack semantics in `replay.py`. This is the load-bearing design of `replay_page_streams` and its `GraphicsState` tracking; never infer state scope from byte adjacency.
**File:** `model/text_commit/replay.py` (state-stack precedent); `plans/task16-4-tandem-bold-commit.md` (Step 0 re-run, E8).

---

## Pixel-rendering probes have ±1 pixel quantization on stroke-join metrics

**Area:** Geometry probes using zoom-level pixel rasterization (T16-4 E6 evidence re-run)
**Symptom:** A round-join stroke's measured max outset over its twin came out as 1.01x half-pen in one probe, but at a different zoom it read as exactly half-pen for one glyph and 1x + 1px for another, with the excess glyph swapping between the two zooms. A rendering-based bbox measurement cannot distinguish "true 1.00x half-pen" from "true 1.01x" at the pixel-count level.
**Cause:** A round join's outer boundary is a true half-pen-radius arc, so its bbox-aligned overshoot should be extremely close to exactly half-pen. Any measured excess at the pixel-count level is dominated by which side of a pixel boundary the arc's silhouette falls on at the rendering resolution, which flips with sub-pixel origin/grid alignment and different zoom levels, not with real geometry.
**Fix:** Treat any round/bevel-join overshoot measured by pixel rendering as accurate only to ±1 rendering pixel (1/zoom pt). Verify candidate values by checking whether they are exact multiples of 1/zoom before treating a 1-pixel gap as a real disagreement. If a gate or pin needs stroke-join metrics to higher precision than pixel rendering provides, derive them analytically from join geometry (arc radius vs the corner's tangent lines) rather than from a bbox and cross-check against rendering as a sanity bound.
**File:** `plans/task16-4-tandem-bold-commit.md` (Step 0 re-run, E6).

---

## Content-stream token scanning must skip whitespace between operands and operators

**Area:** Hand-rolled PDF content-stream parsers using `lex_content_stream`
**Symptom:** A hand-rolled "find the NUMBER operand immediately preceding an OPERATOR" scanner returned zero hits for operators (like `Tr` or `w`) that are demonstrably present and adjacent to a preceding number in the raw bytes (e.g. `2\r\nTr`).
**Cause:** `lex_content_stream` yields `TokenKind.WHITESPACE` (and `TokenKind.COMMENT`) as first-class tokens between meaningful tokens, and a naive "reset the pending-operand buffer on any non-NUMBER/non-OPERATOR" loop treats whitespace as a grammar boundary and clears the buffer before the operator is reached.
**Fix:** Any consumer tracking "operand(s) immediately preceding an operator" via `lex_content_stream` must explicitly skip `TokenKind.WHITESPACE` and `TokenKind.COMMENT` (continue without touching state) rather than folding them into a catch-all reset branch. The grammar is operand* whitespace* operator, not operand* {whitespace|operator}; whitespace is transparent to grammar sequencing.
**File:** `model/text_commit/pdf_lexer.py` (`TokenKind` enum, `lex_content_stream`); any probe iterating `lex_content_stream` token-by-token to correlate operators with their operands.


## Two stroke bounds at two sites — never unify them
**Area:** `model/text_commit/plan.py` (`target_bbox_page`/V0d halo vs. `target_core`/duplicate-painter gate)
**Symptom:** It is tempting to compute one stroke outset and reuse it at both the V0d halo and the duplicate-painter gate — "the pen has one true bound, why compute it twice?" On the plan's own fixture pen (`0.40114 w`, miter limit 10), the miter-factored bound is `2.0057 pt` — already LARGER than `verify._HALO_MARGIN_PT` (`2.0 pt`) — so adopting it at the halo would roughly double the region every V0d proof leaves unverified.
**Cause:** The two sites need error in OPPOSITE directions. An under-bound at the halo is a false-REJECT (V0d fires, the commit reverts, zero mutation — cheap). An under-bound at the duplicate gate is a false-SAFE (an overlapping twin is admitted and silently damaged — the exact failure the gate exists to prevent). One formula cannot be simultaneously honest enough not to erode the halo and conservative enough not to under-bound the gate.
**Fix:** `_stroke_outset_visual(..., conservative: bool)` — `conservative=False` (factor always `1.0`) feeds the HONEST `target_bbox_page` bound; `conservative=True` (factor `max(M, 1.0)` for any join not in `{1, 2}`) feeds the CONSERVATIVE `target_core`/duplicate-gate bound. Document the reason the two differ in the docstring itself, the same discipline `_glyph_ink_overlap`'s docstring already uses to keep its own two tolerances apart — a later reader must not "simplify" them into one.
**File:** `model/text_commit/plan.py::_stroke_outset_visual`

## A leading TJ kern displaces the ink from origin_user
**Area:** `model/text_commit/plan.py::_tj_inner_item_span` (`tier0_show_gate`)
**Symptom:** `[-3000 (Hello)] TJ`'s one string item does not paint at the show's recorded `origin_user` — the leading kern shifts it — but `_painter_core_quad` and the `target_bbox` fallback quad both take `origin_user` as the ink origin unconditionally.
**Cause:** `ShowOp` records the show's ORIGIN, not a per-item cursor; nothing carried a `TJ` array's own kern numbers into that origin before S1's single-item admission made a leading kern reachable at all (a multi-item array was always refused before reaching this code).
**Fix:** `tier0_show_gate` refuses a single-item `TJ` whose one string item is preceded by ANY kern, with its own code `TJ_LEADING_KERN_UNPROVEN` — folding the cumulative pre-item kern into the core, placement and fallback-quad math is registered as S4's cursor-replay work, not attempted here. Kerns AFTER the item are unaffected: their bytes lie outside the spliced range.
**File:** `model/text_commit/plan.py::_tj_inner_item_span`; `model/text_commit/dto.py::TJ_LEADING_KERN_UNPROVEN`

## A conservative stroke factor below 1.0 is geometrically impossible; an undefined join is a miter
**Area:** `model/text_commit/plan.py::_stroke_outset_visual`, `_prove_stroke_pen` (T16-4X S1 review H2)
**Symptom:** The first spelling floored the conservative miter factor at `0.5` and treated any `line_join != 0` as non-miter. Measured: `1 w 0 M` then computed an outset of **0.25 pt** against **0.5 pt** of real ink (a stroke reaches `w/2` per side no matter what the join is) — a false-safe by half the true bound. Separately, `-1 j` (which MuPDF renders as **MITER**) fell into the "not 0, so not a miter" branch and collapsed the bound **10x** on a stream that paints a real miter vertex.
**Cause:** `0.5` was chosen to match round/bevel joins' MEASURED collapse to half-pen, without checking it against the geometric floor every stroke reaches regardless of join. `line_join == 0` was used as a proxy for "is this a miter join," without checking what an out-of-range or negative join operand actually renders as in MuPDF.
**Fix:** The conservative floor is `max(M, 1.0)`, never lower — a stroke always reaches at least `w/2`. The miter test is `line_join not in {1, 2}` (only round and bevel measurably collapse to half-pen; everything else, including a negative or out-of-range operand, is treated as a miter, fail-closed). `_prove_stroke_pen` separately REFUSES an undefined join (`∉ {0,1,2}`) or `M < 1` outright, before the ceiling — admission needs a pen it can PROVE, which is a stricter test than the bound merely being wide enough.
**File:** `model/text_commit/plan.py::_stroke_outset_visual`, `_prove_stroke_pen`

## page_fingerprint must cover every resource an admission reads
**Area:** `model/text_commit/inspect.py::page_fingerprint` (T16-4X S1 review M1)
**Symptom:** Rewriting an ExtGState's `/LW` between prepare and commit — from a value the pen proof COULD prove to one it could not — left `page_fingerprint` byte-identical, so the staleness gate never fired. Measured: the stale cached `PreparedEdit` COMMITTED against a stroke bound the page no longer justified.
**Cause:** `page_fingerprint` covered the content streams and the font resource table, but the mode-2 stroke-pen proof was added to read `/Resources /ExtGState` without the fingerprint growing to cover that new dependency. A fingerprint that does not cover everything an admission reads is not a staleness gate for that admission.
**Fix:** `_update_extgstate_dependencies` folds the page's EFFECTIVE `/Resources /ExtGState` table into the digest — each name with its canonically-serialized value plus, one level down, the canonical digest of every indirect object that value reaches (the same auditable bound the font-resource fold already uses). Folded LAST, and emitting nothing when the page declares no ExtGState names, so a page without one fingerprints byte-identically to what it did before this component existed and every pin taken on one stays valid.
**File:** `model/text_commit/inspect.py::page_fingerprint`, `_update_extgstate_dependencies`

## A stroked TWIN needs its own core outset
**Area:** `model/text_commit/plan.py::duplicate_source_painter_detail` (T16-4X S1 review M2)
**Symptom:** A fill-mode target sitting `0.1 pt` clear of a same-bytes twin painting `2 Tr 5 w 10 M` was called "provably disjoint" and admitted — while the twin's REAL rendered stroke ink reached `0.208 pt` INTO the target's core (measured; the gate's tolerance is `0.05 pt`).
**Cause:** Step 9 grew only the TARGET's core, by the pen `tier0_show_gate` proved FOR the target. Every CANDIDATE/twin stayed on its bare advance core, so the ink that actually lands ON the edit — the twin's — was never bounded by its own pen at all. Nothing about the target's own math was wrong; the twin's pen was simply never read.
**Fix:** `_twin_stroke_outset` grows every candidate whose `render_mode != 0` by its OWN conservative bound, resolved through the SAME ordered pen replay the target's pen uses. A twin in a mode the ladder never admits, or whose pen cannot be replayed, has NO bound at all and is refused outright rather than compared against a core known to be too small.
**File:** `model/text_commit/plan.py::duplicate_source_painter_detail`, `_twin_stroke_outset`

## A Tier 1 whole-operator transplant of a TJ array silently deletes its trailing kern
**Area:** `model/text_commit/plan.py` (Tier 1 render-mode/TJ fence inside `_build_tier1`)
**Symptom:** A page whose only show was a kerned single-item-target `TJ` COMMITTED at Tier 1 with the array's own kern number silently gone — measured before this fence existed. No neighbour show existed on the page to reveal the loss by visibly moving, so nothing downstream caught it.
**Cause:** Tier 0 splices only the single admitted `TJ`'s INNER string item, leaving the array's own kerns byte-identical by construction. Tier 1's whole-operator transplant replaces the ENTIRE `[...]  TJ` operator with `[(new) K] TJ`, where `K` compensates only the STRING advance — any kern number that was already inside the original array is simply not carried into the replacement.
**Fix:** `_build_tier1` re-lexes the target's `TJ` operand (`tj_item_spans`) and refuses `TJ_KERN_IN_TIER1_RANGE` whenever any kern span is present in that range, before building the transplant — checked at the tier that needs the fact, not inherited from classification. Retired by S4's `"tj_run"` grammar, which re-emits the kern sum explicitly; the code then stays declared with a retirement note, never renamed.
**Consequence (2026-11-04, owner hand check):** the Tier 1 transplant itself writes `[(new) K] TJ`, so the SECOND edit of the same show trips this fence and the UI can only offer the rebuild (Helvetica on an unembedded face). Open TODO "A second edit of the same show refuses with `tj_kern_in_tier1_range`".
**File:** `model/text_commit/plan.py` (Tier 1 fence, `_build_tier1`); `model/text_commit/dto.py::TJ_KERN_IN_TIER1_RANGE`

## HVAC scalar extracted font sizes do not reconstruct its text transform
**Area:** PDF appearance experiments; rotated Identity-H text with horizontal scaling.
**Symptom:** The same PMingLiU run reports dict size 7.54683 and trace size 6.74927 although its original Tf × Tm vertical scale is 8.43864 pt.
**Cause:** The source also applies Tz 79.9805 and a rotated Tm. A scalar extracted size and font family omit part of that transform; re-inserting them is not an identity operation.
**Fix:** In the bounded 10-case experiment, preserve the source font resource and complete text state, encode proven CIDs, splice only the hex operand, and compensate changed advance with a trailing TJ adjustment. Reopen and verify both target appearance and non-target pixel identity. This is experimental evidence, not a production gate change or proof of every UI failure's cause.
**File:** `scripts/experiment_hvac_font_edits.py`; `docs/experiments/2026-09-21-hvac-font-edits.md`.

## CAD outlined lettering has no reusable font and can vary lineJoin per stroke
**Area:** Bounded PDF vector-glyph appearance experiments.
**Symptom:** CHB and Taoyuan CAD fixtures visibly contain lettering but return no fonts or text traces. Copying a donor S path without its graphics state changed the interpreted lineJoin of several strokes.
**Cause:** The lettering is ordinary vector geometry, not Type0 text. Content streams split mid-path, relative cm state spans streams, and individual strokes use different j values inside q/Q scopes. A font-name/size fallback cannot recover this information.
**Fix:** Classify outlined pages separately. In the bounded experiment, parse continuous content across streams; manually identify same-style donors; preserve raw path bytes, per-stroke lineJoin and native paint styles; convert visual displacement through the page transform and rotation. Verify translated geometry and styles independently through MuPDF and check non-target pixels with both MuPDF and Poppler. Unknown glyphs and unsupported path grammar remain outside the experiment.
**File:** `scripts/experiment_cad_font_edits.py`; `docs/experiments/2026-09-21-three-cad-font-edits.md`.

## A snapshot comparison that reads only decoded stream bytes cannot see a changed stream dictionary
**Area:** `model/text_commit/inspect.py` (`read_page_streams`, `capture_stream_storage`), `model/tools/manager.py` (`_ProtectedPageGuard`)
**Symptom:** Two pages whose content streams decode to identical bytes compare equal even when one stream's `/Filter`, `/DecodeParms` or `/Length` entries differ, so a hook or replay that re-encodes a stream (deflate -> raw, or the reverse) is invisible to the byte-identity checks.
**Cause:** `read_page_streams` returns `[(xref, doc.xref_stream(xref))]` (`inspect.py:111`): `xref_stream` is the DECODED payload, and `_ProtectedPageGuard` compares exactly that list (`manager.py:55-61`). The stream dictionary is a separate object that only `capture_stream_storage` (`inspect.py:683`) records, and only for the single stream a Tier 0/1 commit patched (`edit_commands.py:268-275`).
**Fix:** Not fixed (out of scope, recorded as a known gap). Where dictionary fidelity matters, capture and restore storage explicitly (`capture_stream_storage` / `restore_stream_storage`, restoring bytes before the dictionary); do not assume decoded-bytes equality implies identical storage. A new proof that claims "stream unchanged" must say whether it covers the dictionary.
**File:** `model/text_commit/inspect.py:111`, `:683`; `model/tools/manager.py:55`; `model/edit_commands.py:268`

## A Tier 1 splice is a whole operator, a token only names a candidate, and CID text needs a font registry to bind
**Area:** `model/text_commit/patch.py`, `model/text_commit/plan.py` (`_build_tier1`), `model/text_commit/engine.py` (`cached_candidate_identity_failure`), `model/text_commit/inspect.py` (`bind_source_text`)
**Symptom:** Three related misreadings that each produced a wrong or refused edit: (1) a Tier 1 transplant deleted bytes beyond the string (a trailing TJ kern); (2) an Apply with a preview token committed a different show when a "twin" (same text, same replacement) existed; (3) every CJK / Identity-H target bound as `undecodable_target`.
**Cause:** (1) `build_transplant_replacement` splices `stream_bytes[show.op_start:show.op_end]`, the whole operator, not the string range (`patch.py:335-365`). (2) A plan token is content-derived and only names a cached `PreparedEdit`; the show may have moved or a twin may bind first. (3) `bind_source_text` matches latin-1 bytes; a target outside latin-1 returns `UNDECODABLE_TARGET` unless a font registry is passed (`inspect.py:1215-1220`).
**Fix:** (1) Treat every Tier 1 replacement as an operator replacement and fence TJ kerns before building it (`plan.py:2428-2449`). (2) A cache hit must re-bind on the LIVE page before committing: page xref, page fingerprint, then a fresh `bind_source_text` whose stream xref and `op_start/op_end/string_start/string_end` equal the cached binding's (`seq` is only an ordinal) (`engine.py:126-170`, called from `pdf_text_edit.py:1920-1943`). (3) Always pass `registry=engine.registry` when the target may be non-latin-1.
**File:** `model/text_commit/patch.py:335`, `model/text_commit/plan.py:2428`, `model/text_commit/engine.py:126`, `model/text_commit/inspect.py:1215`

## Redo must dispatch on what the first execute committed, and the after-snapshot must be page-level and strict
**Area:** `model/edit_commands.py` (`EditTextCommand.execute`, `_redo`, `_capture_after_snapshot`)
**Symptom:** A redo re-ran `model.edit_text` against today's page: it could land another tier or silently use the legacy engine, and a consented rebuild's redo either asked again or reproduced different bytes. A page-level restore of a whole-document snapshot mis-applied the document.
**Cause:** "No forward patch recorded" was read as "safe to re-run". But a Tier 0/1 commit whose reversal was not recorded, and a consented rebuild, both have a first outcome that a re-run cannot reproduce. Separately, the non-strict snapshot helper can fall back to a WHOLE-document snapshot, which `_restore_page_from_snapshot` cannot take.
**Fix:** `_redo()` (`edit_commands.py:487`) dispatches by the first outcome: forward PatchSet present -> `_redo_tier0`; tier in HIGH_FIDELITY_TIERS without a reversal -> `_refuse_redo` (zero mutation, `STALE_PLAN`, stays on the redo stack); a real (consented) fallback -> restore its after-snapshot, refusing if none; only the `engine="legacy"` baseline and mocked models (returns `None`) re-run. `_capture_after_snapshot` (`:456`) uses `_capture_page_snapshot_strict` only and backs up/restores annotation parent refs around it (`insert_pdf` rewrites the live annotation dicts). Only a real fallback records an after-snapshot (`:440-449`).
**File:** `model/edit_commands.py:310-337`, `:440-470`, `:487-527`

## Consent must be an explicit argument of this call; a missing callback or missing UI must mean "no"
**Area:** `model/pdf_text_edit.py` (`edit_text`), `controller/pdf_controller.py` (`_confirm_legacy_fallback`, `_fallback_consent_callback`, cross-page move)
**Symptom:** A tiered refusal fell through to the legacy redact-and-reinsert engine with no prompt when `confirm_fallback` was `None`, and a headless confirm answered Yes; consent stored on a manager attribute leaked as "sticky consent" after an exception or re-entry; a replay of an already-granted consent that still passed `None` would now be refused instead of honoured.
**Cause:** The old API read `confirm_fallback=None` as "do not ask, just go legacy". Consent semantics lived in missing-ness and in object state instead of in the request.
**Fix:** `None` is a refusal: `if confirm_fallback is None or not confirm_fallback(chain): return FALLBACK_DECLINED` (`pdf_text_edit.py:2218-2226`). The prompt is reachable only through the per-request `allow_rebuild` flag ("改用重建文字…"), which makes the controller pass the callback (`pdf_controller.py:2742-2757`); no view means False (`:2733-2738`). Replays of an already-decided consent pass a pre-approved callable, never `None` (`_move_consent_already_given`, `:230`, used at `:3074`). Consent must be decided BEFORE the `try`/snapshot of the operation: refusing inside the `try` raised into `replace_active_document_from_snapshot`, which replaces the document handle (itself a mutation) and then a modal.
**File:** `model/pdf_text_edit.py:2218`, `controller/pdf_controller.py:230`, `:2726-2757`, `:3074`

## Finalize must emit while the editor still exists, pull the controller's real result, and re-arm the preview after a refusal
**Area:** `view/text_editing.py` (`finalize_text_edit_impl`, `_not_applied`, `_teardown_editor`), `controller/pdf_controller.py` (`edit_text`), `view/pdf_view.py` (`display_page`, `_detach_text_editor_before_scene_clear`)
**Symptom:** (a) A refused edit lost the typed text because the editor was torn down before the outcome was known. (b) After a refusal the kept editor's Apply stayed disabled forever. (c) After a successful commit the synchronous `show_page` re-entered `display_page` and deleted the editor proxy that finalize still referenced.
**Cause:** (a) The first version emitted after teardown, so the only knowable result was "signal sent". (b) `controller.edit_text` ends the preview session on EVERY attempt (`pdf_controller.py:2817`), so the in-flight preview result is dropped. (c) The success path's synchronous `show_page` re-enters `display_page` -> `scene.clear()`, which deletes the proxy.
**Fix:** (a) Build the request, emit it with the editor alive, pull the real result (`consume_last_edit_result`, `_pull_edit_result` `text_editing.py:2593`) and tear down only on SUCCESS (`:2568-2582`). (b) `_not_applied` calls `invalidate_plan_preview(regenerate=True)` when `emitted` (`:2615-2630`). (c) `_detach_text_editor_before_scene_clear` removes the proxy and its mask/border items from the scene first (`pdf_view.py:4995`), and `_teardown_editor` is deleted-proxy-proof (`text_editing.py:2733-2746`, `_qt_object_alive`). The `_finalizing_text_edit` re-entry guard (`:2173`) must stay set through the whole pull.
**File:** `view/text_editing.py:2166-2200`, `:2568-2635`, `:2733`; `controller/pdf_controller.py:2817`; `view/pdf_view.py:3414-3452`, `:4995`

## Switching the active document session before finalize commits the edit into the wrong document, and a plan token cannot tell byte-identical copies apart
**Area:** `view/pdf_view.py` (`finalize_text_edit_before_session_change`), `controller/pdf_controller.py` (`_refuse_foreign_session`), `view/text_editing.py` (session stamp)
**Symptom:** Opening another document with an inline editor open applied the un-committed edit to the NEW active document (the active session changed before finalize ran); with a byte-identical copy open the token still "verified".
**Cause:** The session-changing code switched the active session before finalize ran; the token is derived from content, so a copy with identical bytes accepts it; reading the session id at finalize time reads the new session.
**Fix:** Finalize against the still-active session first (`SESSION_SWITCH`, `pdf_view.py:5037-5044`, called before the switch at `pdf_controller.py:1366`); stamp `editing_session_id` when the editor OPENS (`text_editing.py:1958-1964`); every request carries it and the controller refuses a mismatch with zero mutation and a notice, never a modal (`pdf_controller.py:2905-2921`); add-textbox carries it as a positional argument (Task B).
**File:** `view/pdf_view.py:5037`, `controller/pdf_controller.py:1366`, `:2905`, `view/text_editing.py:1958`

## An in-flight async result is fresh only if its generation matches, so every input that changes the preview must bump it at a chokepoint
**Area:** `view/text_editing.py` (`PreviewBackedInlineTextEditor`: `configure_render_context`, `_schedule_preview`, `invalidate_plan_preview`, `apply_plan_preview`, `set_plan_preview_state`)
**Symptom:** Changing font or size while a plan preview was in flight let the OLD result arrive with the same generation and set a token for a preview the user no longer saw; a refusal recorded right after a re-arm vanished immediately.
**Cause:** The generation was bumped only in the `textChanged` handler; font/size went through `configure_render_context` -> `_regenerate_preview` and requested a new raster under the SAME generation. Generation-keyed state (`set_plan_preview_state`) is ignored for any generation but the current one, so writing it BEFORE the bump that re-arming performs wipes it.
**Fix:** Bump at the chokepoint, not per handler: `configure_render_context` bumps when any render input actually changed (`text_editing.py:1002-1013`), `_schedule_preview` bumps synchronously per keystroke (`:1062`), `invalidate_plan_preview` covers drags and document mutations (`:1030-1043`); `apply_plan_preview` rejects `generation != self._plan_generation` (`:1371-1376`). Write generation-keyed state AFTER the re-arm (`_not_applied`, `:2625-2640`). Any new preview input (a new style control) must go through `configure_render_context` or call `invalidate_plan_preview`.
**File:** `view/text_editing.py:1002`, `:1030`, `:1062`, `:1371-1397`, `:2615-2640`

## A preview-side `no_change` gate hides style and position overrides, so the view must rewrite the reason the way the commit side does
**Area:** `model/text_commit/plan.py` (gate order), `view/text_edit_reasons.py` (`effective_rejection_reason`), `view/text_editing.py` (`current_rejection_reason`)
**Symptom:** Changing only the font, size or position (text unchanged) showed no refusal reason, or "nothing changed", while the commit side said "style/geometry override needs a rebuild"; paragraph mode showed "text not found" for a multi-line target the commit would call `multi_span_target`.
**Cause:** The plan checks `NO_CHANGE` BEFORE the style/geometry overrides (`plan.py:1874` vs `:1886-1891`; order pinned by structural-gate tests), so a preview of a restyled or dragged editor reports `no_change`. The preview also cannot resolve a multi-line target at all (`target_unresolved`).
**Fix:** One shared view-side rewrite (`text_edit_reasons.py:183-218`): cross-page move -> `cross_page_move_requires_rebuild`; paragraph + `target_unresolved` -> `multi_span_target`; `no_change` + position -> `geometry_override_present`, + style -> `style_override_present`, otherwise None (a true no-op). The editor and the controller toast both go through it (`text_editing.py:2279-2300`). Never reorder the plan gates to "fix" a message.
**File:** `model/text_commit/plan.py:1874-1891`, `view/text_edit_reasons.py:183`, `view/text_editing.py:2279`

## Whether a finalize clears the scene depends on the branch actually taken, not on the caller
**Area:** `view/pdf_view.py` (`display_page`, `initialize_continuous_placeholders`, `reset_document_view`), finalize reasons in `view/text_editing.py`
**Symptom:** A search jump or page change in continuous mode finalized (committed or discarded) the open inline editor although the scene was never rebuilt, so the user's input was lost for no reason.
**Cause:** The same `display_page` call clears the scene only in single-page mode; in continuous mode it only calls `update_page_in_scene` + `scroll_to_page`. `change_scale` -> `initialize_continuous_placeholders` always clears. Callers finalized by call site, not by branch.
**Fix:** Finalize with `SCENE_REBUILD` (a close-always reason that commits a verified edit or discards visibly) only where `scene.clear()` really follows: `display_page` computes `keeps_scene = not pix.isNull() and continuous_pages and page_items` and skips the finalize when True (`pdf_view.py:3414-3423`); `initialize_continuous_placeholders` and `reset_document_view` always finalize (`:3346-3362`, `:3087-3095`). A zoom uses the keep policy (`VIEW_RESCALE`, see the release helpers at `pdf_view.py:3565-3600`). An action aimed only at ANOTHER document must not rebuild the active scene; a cancellable action confirms first and finalizes second.
**File:** `view/pdf_view.py:3414`, `:3346`, `:3087`, `:3565`; `view/text_editing.py:236-262` (reason sets)

## Shared panel state must be re-synced at teardown, not only while a live editor exists
**Area:** `view/pdf_view.py` (`_sync_text_property_panel_state`, `_sync_text_apply_enabled`, `_sync_text_refusal_state`), `view/text_editing.py` (`_teardown_editor`)
**Symptom:** After an editor closed, the previous refusal reason and the "改用重建文字…" button stayed visible and Apply could remain enabled in the shared text card.
**Cause:** The panel sync early-returned or skipped the refusal/Apply refresh when there was no live editor, so the last editor's state outlived it.
**Fix:** `_teardown_editor` ends with `_sync_text_property_panel_state()` (`text_editing.py:2799-2801`), which ALWAYS calls `_sync_text_apply_enabled()` (`pdf_view.py:2394-2398`); with no live editor `_sync_text_refusal_state` hides the label and button and Apply is disabled (`:2314-2345`). Any new shared widget fed by an editor property must be reset on that path.
**File:** `view/pdf_view.py:2314`, `:2385`; `view/text_editing.py:2733`

## Hiding, disabling or clicking a disabled focused button hands focus to a ClickFocus ancestor and triggers a FOCUS_OUTSIDE finalize; an editor in a proxy needs the view focused first
**Area:** `view/pdf_view.py` (`text_card`, `_on_text_rebuild_clicked`, focus guard), `view/text_editing.py` (`_not_applied`)
**Symptom:** Pressing Apply while the preview was pending (or after a refusal re-armed the preview and momentarily disabled/hid the focused button) finalized FOCUS_OUTSIDE and committed or discarded the unverified text. Calling `editor.setFocus()` alone did not restore typing.
**Cause:** A press on a disabled child, or hiding a focused child, gives focus to the first ClickFocus ancestor; that was `rightPanel`, outside the edit context, so the app-level focus net finalized (`pdf_view.py:2745-2760`). An editor inside a `QGraphicsProxyWidget` only moves the scene's focus item with `setFocus()`; the keyboard focus stays elsewhere.
**Fix:** `text_card.setFocusPolicy(Qt.ClickFocus)` makes the card itself the edit-context focus target (`pdf_view.py:2117-2126`). After a declined or refused rebuild, hand focus back to the editor (`:2299-2312`). After a refused Apply, call `graphics_view.setFocus()` BEFORE `editor.setFocus()` (`text_editing.py:2655-2670`), before the delayed 40 ms FOCUS_OUTSIDE check (`pdf_view.py:2739-2741`) can overwrite the result.
**File:** `view/pdf_view.py:2117`, `:2299`, `:2706-2760`; `view/text_editing.py:2655-2670`

## Normalize an injected settings DTO at one chokepoint, and dataclasses.replace carries the already-resolved derived field
**Area:** `model/pdf_model.py` (`text_commit_settings` property setter), `model/text_commit/dto.py` (`TextCommitSettings.__post_init__`)
**Symptom:** A model built with `text_commit_settings=None` read as "no engine" and fell through to the legacy path in some readers; `dataclasses.replace(TextCommitSettings(engine="legacy"), ...)` kept `preview="plan"` under the legacy engine (incoherent pair: Apply would commit something other than what was previewed).
**Cause:** (a) Each reader guessed what `None` meant. (b) `preview` defaults to an `"auto"` sentinel resolved in `__post_init__`; `replace()` copies the RESOLVED value, so changing `engine` does not re-derive `preview`.
**Fix:** (a) The property setter is the chokepoint: `None` becomes the shipped tiered defaults (`pdf_model.py:264-270`), fail-closed like the consent gate, never a silent legacy path. (b) Pass `preview=` explicitly in any `replace(settings, engine=...)` (documented at `dto.py:321-322`). Related entries: "The engine default lives in two literals in dto.py", "A consent gate sized for an opt-in becomes a modal ... when the flag ships on".
**File:** `model/pdf_model.py:261-280`, `model/text_commit/dto.py:295-335`

## Flipping a default exposes every side effect that depended on the old default
**Area:** `view/pdf_view.py` (`_draw_all_block_outlines`, `text_target_mode_combo`, `_on_current_page_switched`), shipped-default flip (critique step 12)
**Symptom:** After making `run` the shipped target mode and `plan` the shipped preview: (a) the visible pages' text index was no longer built before the first hover, so the first click in run mode paid index build + grouping in one GUI event (HVAC p6 cold click 222/294 ms vs 150 ms target); (b) the mode-dependent controller state was never initialised because the combo already held the target value; (c) page jumps no longer triggered the viewport-debounced work.
**Cause:** (a) Index pre-build was a side effect of the paragraph-outline pass, which returns early in run mode. (b) `setCurrentIndex(findData("run"))` before `connect` emits no `currentIndexChanged`. (c) `show_page` calls `scroll_to_page(emit_viewport_changed=False)`, so a page jump never reaches the debounce.
**Fix:** (a) A `prewarm_only` branch of the outline pass builds the visible pages' index in its own event for run mode (`pdf_view.py:4877-4897`). (b) Call the handler once explicitly after panels are built (`:808-811`; combo created `:2166-2170`). (c) Hook `_on_current_page_switched` to `_schedule_outline_redraw` (`:5015-5027`). Procedure for any default flip: list every behavior that only happened because of the old default (index builds, signals not firing when the value is already the target, debounce triggers) and add a test per item.
**File:** `view/pdf_view.py:808`, `:2166`, `:4877`, `:5015`

## Fullscreen reaches finalize through set_mode("browse"), a view action that borrows a mode switch and therefore discards
**Area:** `controller/pdf_controller.py` (`enter_fullscreen`), `view/pdf_view.py` (`set_mode`, `release_text_editor_for_fullscreen`)
**Symptom:** Pressing F5 with an unverified or refused inline edit discarded the input with a "mode switch" warning (finalize reason `mode_switch`, not `fullscreen`) and cleared search state and the mode before the user could decide; with a verified token it committed.
**Cause:** `enter_fullscreen` normalized the view by calling `set_mode("browse")`, and `set_mode` finalizes with `MODE_SWITCH` (a close-always reason: commit-if-verified, else discard). A view action that only borrows a mode switch inherited the discard policy, and the search/snapshot clearing ran before the finalize.
**Fix:** Owner decision (2026-10-05): fullscreen mirrors zoom. `enter_fullscreen` settles the editor FIRST via `release_text_editor_for_fullscreen()` (`FULLSCREEN`, a keep reason): a verified edit commits, un-applied input keeps the editor with a warning and F5 enters nothing and clears nothing (`pdf_controller.py:1251-1259`); only then search, snapshot and `set_mode("browse")` run. Any new action that goes through `set_mode` must be assigned a finalize policy explicitly.
**File:** `controller/pdf_controller.py:1251-1272`, `view/pdf_view.py:2506`, `:3565-3600`

## Dead end: nulling the objects a command created at undo time is unsafe (PyMuPDF `InsertedImages` cache)
**Area:** `model/page_snapshot.py` (`restore_page_graph`), `model/pdf_object_ops.py` (`insert_image` use), save-time pruning design
**Symptom:** (Considered, never shipped.) After Ctrl+Z of a rebuild the live document keeps 13 unreachable objects (xref 108..120, 5.68 MB). Nulling them at undo (`update_object(x, "null")` for `xref >= the command's pre-operation xref_length`) is attractive: a garbage=0 save of the nulled clone was 221,600 bytes, redo restored every record byte-equal, and `can_save_incrementally` stayed 1.
**Cause:** PyMuPDF keeps `doc.InsertedImages`, a digest-to-xref cache consulted by `insert_image` (used by `model/pdf_object_ops.py`). Insert an image, undo it with its slot nulled, insert the same image again: PyMuPDF returns the nulled xref and the page references null. Other MuPDF-side caches carry the same risk, and the PGSNAP header would need a watermark.
**Fix:** Do not null live objects at undo. Prune at save time (`garbage=1` full saves plus the incremental fallback, see the entries above), which touches only the serialized copy. The same reasoning is why a modified base-file object that became unreachable is still written by a true incremental save (rare, deliberately not nulled).
**File:** `model/save_compaction.py`, `model/page_snapshot.py`, `model/pdf_model.py`

---

## A census shape or font bucket read as a case pool, because the two counters have no per-show join
**Area:** `scripts/census_show_shapes.py::census` and the round-8 candidate selection (`plans/grok-briefs/brief-v12.md` section 3.9)
**Symptom:** The first corrected pools (round 8 recommendation) listed 141 F30B files and called F2K a page-range gap; a second pass with marked content subtracted left 6 F30B files, and the F2K "gap" turned out to be a per-show question (leading versus trailing kern, that show's font, the wrapper), not page coverage. A filter such as "has `Tj|literal|kern=n` and has `TrueType|enc=-|emb=y|reject=ok`" is true of files whose two kinds of show never meet.
**Cause:** `shape` and `fonts_by_capability` are separate per-file `Counter`s (no cross-tab), the producer hash is a lump bucket when `<none>`, and `mc_depth>0` is a flag, not an MCID.
**Fix (2026-10-30):** Admit a file to a class only when the counting proof `a + b - S - mc > 0` holds, then LOCATE with the production replay (`replay_page_streams`, `tj_items` for the kern position, `DocumentFontRegistry.capability` for the tier-0 verdict) before shortlisting; list a file by its located show, not by its bucket. The round-8 locate found nine real F2K files this way and three more with the kern before the string that a census count alone would have mixed in.
**File:** `plans/grok-briefs/brief-v12.md` section 3.9, `scripts/census_show_shapes.py`

## Rederive re-quarantines two negative controls after G1′: a refusal reason changed, not an outcome
**Area:** `scripts/evidence_rederive.py` (`reason` divergence → `remeasure`), slice I1 churn A
**Symptom:** reportlab-overlay p0 s0 (Roboto) and isartor-6-3-7-t03-fail-a p0 s0 (Wingdings) rederive `quarantined ['remeasure']` in every batch that holds them after I1 (11 batches each, 22 changes): the batch recorded `encoding_failed`, the product now says `font_builtin_encoding_unproven`.
**Cause:** `missing_glyphs` on a built-in-encoding font asks the program (every table reaches a real glyph) instead of `face.has_glyph`; Roboto's (1,0)-only nameless program and Wingdings' non-AGL names are present but unprovable, so the refusal moves from the encode check to G1′. Both stay refusals.
**Fix:** Expected, recorded and owner-gated (`plans/true-text-i1.md` §7.1, §8 Churn A): a fresh Grok batch at the I1 head records the new reason. Vetoing the presence admission would restore `encoding_failed` by keeping `has_glyph` presence (and would revert the symbolic_ascii commit and the provable-subset commits with it).
**File:** `plans/true-text-i1.md` (A log), `_evidence_pilot/INGEST` records after the next round

## A hint that passes `prepare_plan` can still be unlocatable by the Grok runner
**Area:** `plans/grok-briefs/` (hints in §3.10-§3.13), `scripts/screen_round_candidates.py`, brief authoring
**Symptom:** a "next" hint (page, show) that prepares cleanly in a local script comes back from Grok as a failed locate (no target, `insufficient_evidence`), e.g. the issue1878 Cambria F30B sibling in round 11.
**Cause:** `prepare_plan` with a supplied origin never runs the runner's locate. The runner decodes the show's bytes as latin-1 and compares them with the texttrace plus a readable-first-glyph rule; for a font whose ToUnicode differs from latin-1 the survey fails before any plan exists.
**Fix:** vet every hint that v16+ adds or keeps with the runner's rule first (latin-1 decode vs texttrace, readable first glyph), then `prepare_plan` t0/t1, the independent glyph leg and glyph-box overlap. Brief v16 §3.0 tells Grok to apply the same rule to shows it finds itself. v16's vetting: 59 hints, 52 locate-ok.
**File:** `plans/grok-briefs/brief-v16.md`, `scripts/screen_round_candidates.py`

## A listed F30 file that MuPDF repairs on open ends as a runner error, not a case
**Area:** `scripts/screen_round_candidates.py`, the brief hint re-check, the Grok runner's M2 save
**Symptom:** Round 12 `runner_errors.json`: issue9552 p5 s59 `FzErrorArgument` "code=4: Can't do incremental writes on a repaired file"; the file has no case. Every other hint on the file fails the same way.
**Cause:** issue9552.pdf has a bad previous-xref offset; MuPDF repairs it at open (`is_repaired` True, `can_save_incrementally()` 0). Product prepare and commit succeed and the product save falls back to a full save (`model/pdf_model.py:6326-6335`), but the runner's M2 phase calls `saveIncr()` (`run_pilot.py:1438`) and its repaired-file skip covers only F2K (`helpers/survey.py:539`). The screen and the hint re-check test locate, prepare, the glyph leg and overlap, never save feasibility.
**Fix:** Before listing a file as an M2 positive, open it and require `not doc.is_repaired and doc.can_save_incrementally()`. A repaired file goes on the brief's do-not-try list with reason `copy_repaired_on_open_saveIncr_impossible` (issue5909_original, issue9552).
**File:** `scripts/screen_round_candidates.py`, `plans/grok-briefs/brief-v16.md` (section 3.13 row 31), `_evidence_pilot/20261102_0952_r2/runner_errors.json` (untracked)

## Idle compaction never fires below 200k context; the cold cache then costs a full re-read

**Area:** Claude Code session hygiene (`scripts/hooks/cold_cache_gate.py`, 2026-11-04 retro)
**Symptom:** After an hour or more away the session had not auto-compacted, and the first prompt re-read the whole context at full price on Fable/Opus; the owner's manual workaround was `/model sonnet` -> `/compact` -> `/model fable`.
**Cause:** Auto-compact is size-triggered. Idle compaction (on by default) also needs the 1 h cache TTL, an interactive terminal, an awake machine and a context at or above `CLAUDE_CODE_IDLE_COMPACT_MIN_TOKENS` (default 200,000, minimum 100,000); the usual 100-150k context never qualified. Every main-thread request in the 2026-10/11 transcripts wrote the cache with the 1 h TTL, so the TTL was never the missing condition.
**Fix:** `CLAUDE_CODE_IDLE_COMPACT_MIN_TOKENS=100000` in the user settings `env`; the UserPromptSubmit hook `cold_cache_gate.py` blocks the first cold prompt above 60k tokens on Fable/Opus and prints the cheap sequence (`!!` prefix to override, `CLAUDE_COLD_GATE_MODE=context|off` to soften). Never switch models on a warm cache: each model has its own cache and the switch rewrites it.
**File:** `scripts/hooks/cold_cache_gate.py`, `scripts/hooks/_hookkit.py`

## Windows 11 keeps the .pdf default in UserChoiceLatest

**Area:** `scripts/windows_file_association.ps1` (`Get-PdfDefaultProgId`)
**Symptom:** After the owner picked CyberSagaPDF in Settings, re-running the script still said the legacy ProgID was the default, kept the stale `PDFEditor.Document` registration (pointing at a deleted `pdf_editor.exe`) and printed "ONE STEP LEFT".
**Cause:** Windows 11 24H2+ writes the effective choice to `FileExts\.pdf\UserChoiceLatest\ProgId` and leaves the old `UserChoice\ProgId` stale; the script read only `UserChoice`. Settings > Default apps also showed the launcher exe's (Python) icon because `Capabilities` had no `ApplicationIcon`.
**Fix:** Read `UserChoiceLatest\ProgId` first, `UserChoice` as fallback; write `Capabilities\ApplicationIcon`; print the "make it the default" steps only when it is not already the default. A re-run cannot replace `cybersaga_pdf.exe` while the editor runs (Windows locks a running exe): close it first.
**File:** `scripts/windows_file_association.ps1`

## Saving a dirty document costs seconds in native garbage collection

**Area:** save/save-as latency (`PDFModel._atomic_full_save`, `_detach_live_doc_from_source_file`).
**Symptom:** After a few edits, Save As blocks the GUI thread for about 8 s on the HVAC file and 12 s on the heavy file; a clean document saves in 0.17 s.
**Cause:** The full save uses `garbage=4` (duplicate-object merge and stream de-duplication) and then writes a second private copy to detach the live handle (not level 0: in a secure-latched session the detach copy used the same `garbage=4` as the save, so a latched Save As ran two level-4 passes; a non-latched session detaches at `garbage=0`). Native `tobytes` timings: garbage 2 = 0.22 s, 3 = 4.0 s, 4 = 6.0 s on HVAC; 0.5/23/26 s on heavy. garbage 4 is a deliberate output policy (the heavy file shrinks from 8.8 to 4.1 MiB, secure save needs the pruning), so it is not a free speed-up.
**Fix:** the latched case is fixed by `SECURE_SAVE_GARBAGE_LEVEL = 1` (see "A secure-latched save runs at garbage 1" below); an ordinary full save already used `garbage=1`. Moving the rest off the GUI thread is still an owner/operation-host decision. Measured with `_evidence_pilot/performance-v2/prof_save.py` and `measure_ops.py`.
**File:** `model/pdf_model.py`.

## Clip-limited rasters differ from full-page crops on dense vector pages

**Area:** tile/clip rendering experiments (M5).
**Symptom:** On HVAC p25/p26 a clip render with a 32 px halo still differs from the crop of the full-page render outside image regions (max 2-14 of 255, thousands of channels); heavy p45/46 and office pages (rotated, annotated) are identical.
**Cause:** Not isolated; MuPDF output for thin vector strokes depends on the clip box.
**Fix:** tiles stay rejected. `tile_spike.py` holds the 126-case classification.
**File:** `_evidence_pilot/performance-v2/tile_spike.py` (not tracked).

## Security parsing bounds do not transfer between adjacent PDF paths

**Area:** ToUnicode, FreeText, references and content-stream numbers (F1/F24, F12, CF8/CF9).
**Symptom:** Crafted CMaps, `/DA` strings or long numeric runs monopolize the GUI thread despite byte-count limits.
**Cause:** Repeated regex suffix scans and per-glyph linear map lookup multiply work; fixing one parser does not bound neighboring repair or raster paths.
**Fix:** Use linear block scanning, cached precedence-preserving CMap indexes, non-overlapping number patterns and guarded reference starts. Retain those controls at new call sites. U+FFFD repair (F4) and true-text raster allocation (F25) remain unresolved; successful parsing is no protection against them.
**File:** `model/text_commit/cid_fonts.py`, `model/tools/annotation_tool.py`, `model/page_snapshot.py`, `model/save_compaction.py`, `model/text_commit/inspect.py`, `model/text_commit/verify.py`, `model/text_commit/pdf_lexer.py`, `model/text_commit/transforms.py`.

## PDF optimization must preserve encryption before the final output exists

**Area:** Optimizer image decode and encrypted output (F3, F8, F11).
**Symptom:** A content-sniffed image can enter EPS/Ghostscript handling; an encrypted source can leave a decrypted disk intermediate or produce weak RC4 output.
**Cause:** Decoder selection trusts bytes beyond the intended formats, and encrypting only the final copy leaves earlier serialization exposed.
**Fix:** Disable Pillow Ghostscript handling, keep encrypted-source plaintext intermediates in memory, and use the AES encryption floor with revision-2 permission translation. This does not resolve the pre-existing output owner-password/permission policy; see TODOS.
**File:** `model/pdf_optimizer.py`, `model/pdf_model.py`.

## Qt and HTML presentation must not interpret PDF-controlled strings as markup

**Area:** Font-family markup and Qt messages (F14, CF6).
**Symptom:** PDF font names alter generated HTML/CSS, or a filename/exception containing markup renders as formatted text, links or images.
**Cause:** Escaping document text alone does not escape CSS font-family values; Qt AutoText guesses rich text from message contents.
**Fix:** Serialize font families through the CSS/HTML escaping helper and apply `view.message_boxes.plain_text` once to untrusted message text. The latter returns safe AutoText markup when needed, rather than setting `Qt.PlainText`; do not double-wrap it. Neither control authenticates textbox markers (F15).
**File:** `utils/text_chars.py`, `utils/cjk_ext_b_font.py`, `model/pdf_model.py`, `model/pdf_object_ops.py`, `view/text_editing.py`, `view/message_boxes.py`, and message callers in controller/view/printing.

## Shell lookup, password echo and thumbnail sizing need explicit defaults

**Area:** File reveal, password entry and thumbnails (F2, F7, CF11).
**Symptom:** Current-directory executable planting, visible typed passwords, or extreme-aspect pages causing oversized thumbnails.
**Cause:** Unqualified shell executable lookup, normal echo mode and width-only thumbnail scaling.
**Fix:** Resolve the system shell executable explicitly, default to masked password input, and cap thumbnail height at 2700 px (10:1) alongside the area bound. The thumbnail cap does not cover verifier/preview rasters (F25).
**File:** `utils/file_reveal.py`, `view/dialogs/password.py`, `utils/render_limits.py`.

## Deleted and replaced content needs save-policy state beyond the dirty flag

**Area:** Signed detection, annotation identity and persistence (F16, CF5, CF17).
**Symptom:** Incremental save retains deleted notes or replaced text; renumbering sends a later note edit to the wrong xref.
**Cause:** An append preserves earlier revisions, xref-keyed UI references outlive renumbering, and indirect/inherited signature fields can be missed.
**Fix:** Resolve signature fields conservatively; use `opened_xref_length` for signed same-session note cleanup, and `saved_content_replaced` / `note_saved_content_replaced` plus `CommandManager.rewound_since_saved` for unsigned full-save selection. Refresh note references after renumbering. CF18's prune/pack mechanism is documented in the existing object-stream save entry above; do not combine garbage collection and packing in one write. Signed old revisions, reachable cross-page replies and detached-transfer limitations remain accepted residuals. Save flags do not fix F13 rollback or F15 provenance.
**File:** `model/text_commit/inspect.py`, `model/pdf_model.py`, `model/edit_commands.py`, `model/tools/annotation_tool.py`, `model/pdf_object_ops.py`, `model/tools/watermark_tool.py`, `controller/pdf_controller.py`, `view/pdf_view.py`, `view/floating_note.py`.

## A vector-scan child that outgrows its job memory cap answers resource_limited, which the coordinator shows as TOO_LARGE
- Area: `controller/vector_edit_coordinator.py::_finish_child`, `src/object_probe/helper_main.py`, `model/vector_paths/scan_fast.py` (card B4, 2026-11-24)
- Symptom: the first product-path gate run with the accelerated scanner ended `refused:TOO_LARGE` on a page that G indexes; the page was not too large.
- Cause: the child runs under a Job Object commit cap (`object_probe_memory_limit`, 1,728 MiB on a 32 GiB machine); a MemoryError makes `resource_limited`, mapped to `TOO_LARGE`. F's first version peaked at 2,604 MiB commit (1,864 MiB working set) from whole-page int64 temporaries.
- Fix: measure the child's peak commit as well as the working set before wiring a scanner into the child (the gate prints both); keep per-operator arrays int32/float32, free per-stage temporaries, build primitives in batches of whole groups. The wired F peaks at 595 MiB working set / 1,332 MiB commit in process (742 MiB working-set sum in the gate), under the cap but over the card's 400 MiB.
- File: model/vector_paths/scan_fast.py, plans/cad-b4-log.md

## QTest.qWait holds the GIL, so a QThread worker in a driver or test runs about 300x slower
- Area: Qt test drivers (/verify scripts, Qt tests that wait on a QThread worker)
- Symptom: the first vector selection took 11-17 s in the /verify driver, of which the index load itself was 0.2 s; the same flow under app.exec() took 0.2 s from click to index.
- Cause: PySide6 6.10 does not release the GIL inside QTest.qWait. A driver loop of processEvents + qWait(20) keeps the GIL almost all the time, so the _LoadWorker thread (import of model.vector_paths.transport and the file read) ran 15.4 s instead of 0.05 s. Measured in one driver by swapping qWait(20) for time.sleep(0.02): 0.05 s.
- Fix: in drivers and tests that wait for a worker thread, poll with processEvents + time.sleep (which releases the GIL), or run app.exec() with QTimer-driven steps. A slow worker in a qWait loop is not evidence of a slow product path.
- File: controller/vector_edit_coordinator.py (_LoadWorker), .claude/skills/verify/SKILL.md

## A printed ExtGState /LC 1 can be a PDF real

**Area:** Vector stroke selection and ExtGState resolution.

**Symptom:** A mixed path appears to have a selectable round dot where MuPDF renders a blank pixel.

**Cause:** In MuPDF 1.27.1, the exact object printer emits `/LC 1.0` as `/LC 1`. MuPDF's ExtGState interpreter skips the original real-valued cap.

**Fix:** Use the typed MuPDF dictionary and admit only PDF integer values 0, 1, or 2 for `/LC`. Treat the real-valued entry as an unknown graphics state.

**File:** model/vector_paths/extgstate.py, utils/pdf_object_source.py.

## `insert_pdf` mutates its SOURCE (strips widget `/P`, dirties it); a serialization without `no_new_id` rewrites the source's trailer `/ID`
- Area: Model, `model/tools/manager.py` (`render_page_pixmap`, `build_print_snapshot`), `model/pdf_model.py` (`export_pages`, `write_pruned_live_copy`), any graft or save that reads a session's live handle
- Symptom: viewing a watermarked page with a form field, printing with an overlay, or exporting pages left the open document dirty and its widget without `/P`; the plain print route rewrote the live trailer's second `/ID` string. Nothing was saved, yet the live handle differed from what was opened (plain and repaired AES-256 handles alike).
- Cause: a full `Document.insert_pdf` (annotations, links or widgets on) deletes `/P` from the SOURCE's annotation dictionaries before grafting and marks the source dirty (plans/b7-drafts.md P3). `save`/`tobytes` with `no_new_id` off run `JM_ensure_identity` and write a new `/ID` into the SOURCE's trailer (P5). The graft's destination never gets `/P` either, from any source (measured 1.27.1).
- Fix: `doc_bytes.isolated_copy(doc, password)` (in-memory `garbage=0`, `no_new_id=1`, `encryption=KEEP` copy, authenticated with the owning session's password from `PDFModel.password_for_handle`) is the source of every full graft from a live handle; the plain print route saves with `no_new_id=1`. Content-only grafts (`annots=links=widgets=False`) stay on the live handle. `test_live_handle_isolation.py` checks the outcome (trailer, every object, `is_dirty` before/after) and an AST guard fails any new full `insert_pdf`/`copy_pages` outside `with isolated_copy(...)` or a reviewed exemption, and any serializer in `model/tools/`/`controller/` without a truthy `no_new_id`. It protects only the source: the exported / overlay-printed copy still has no widget `/P` (TODOS).
- File: model/doc_bytes.py (`isolated_copy`), model/tools/manager.py, model/pdf_model.py (`export_pages`, `password_for_handle`, `write_pruned_live_copy`), test_scripts/test_live_handle_isolation.py

## A decrypting read (`encryption=NONE`) of an authenticated encrypted live handle rewrites its `/ID` and breaks its next KEEP save (B7 drafts 1b)
- Area: Model, `model/pdf_optimizer.py` (`current_document_size_bytes`, `build_working_doc_for_optimized_copy`, `build_pdf_audit_report`, `capture_optimize_source`), `model/pdf_model.py` (merge with the "current" source), the overlay render / print copy
- Symptom: opening the optimize dialog or the PDF audit report on an AES file, or merging the current document, changed the live handle's trailer `/ID` although nothing was written; on an encrypted handle the next save with `encryption=KEEP` could write streams that no longer decrypt (blank pages).
- Cause: `tobytes`/`save` with `encryption=NONE` on the live handle runs the same identity/crypt setup as a write (P5): the trailer `/ID` the KEEP crypt key derives from changes in the SOURCE. `no_new_id=1` alone is not enough for a decrypting read of an encrypted handle.
- Fix: every reader serializes a private copy: `doc_bytes.isolated_copy` (KEEP, `no_new_id=1`, authenticated with the session password), then decrypts that copy (`pdf_optimizer._isolated_plain_bytes`). Per-page readers borrow one copy via `PDFModel.cached_isolated_copy`, keyed on (handle id, handle generation, `write_gate.write_epoch`): `content_revision` misses annotation-tool writes that bump no revision, so the gate's own counter is the key. `write_epoch` moves on every admission (entry and exit), lease begin and release, every `CommandManager` step, an `edit_count` write and a handle swap (doc-mutation-gate proposal 4.1), not on a direct write to the handle: such a write would be served a stale copy, and `scripts/pytest_write_guard.py` fails the test that makes one. `test_live_handle_isolation.py` READERS matrix checks trailer, every object and `is_dirty` before/after (READERS + EXEMPT_READERS must equal the reader inventory); an AST guard fails any decrypting serializer whose source is not a `with isolated_copy(...)` handle. The worker / print snapshot bytes decrypt an `isolated_copy` on every branch (1b review r1: the plain branch serialized the live handle with `encryption=NONE`, the secure print with `garbage=1`); an unencrypted document with nothing to prune returns the copy's own bytes, one KEEP serialization (D62).
- File: model/doc_bytes.py (`open_isolated_copy`, `IsolatedCopyCache`), model/pdf_optimizer.py, model/pdf_model.py (`cached_isolated_copy`, `_decrypted_snapshot_bytes`), model/write_gate.py (`write_epoch`), test_scripts/test_live_handle_isolation.py

## `xref_object` / `xref_get_key` raise on a slot a sparse xref table does not list; the serializer raises on an unloadable object (B7 drafts 2)
- Area: Model, `model/vector_paths/commit_state.py` (`digest_table`), any loop over `range(1, doc.xref_length())`
- Symptom: a vector delete on a file whose classic xref has subsections (`0 1`, `3 4`: slots 1 and 2 never listed) refused with `OPERATION_FAILED`; the log showed `code=7: cannot find object in xref (1 0 R)` from the T0 digest pass. A file with one object that does not parse (`array not closed before end of file`) refused the same way.
- Cause: PyMuPDF 1.27.1 returns `null` for a FREE slot but raises `FzErrorFormat` for a slot the table does not list at all (`ll_pdf_get_xref_entry_no_change(...).type == '\x00'`); a listed object with a syntax error raises `FzErrorSyntax` without a repair, while an entry pointing at garbage makes MuPDF REBUILD the whole table during the read (`is_repaired` flips mid-loop). `tobytes`/`save` raise on the unloadable object too, so no whole-document snapshot of such a file exists.
- Fix: classify each slot by its xref entry type first: not `n`/`o` -> a null slot; a listed object that fails to load -> a load-error digest in `DigestTable.load_errors` (in-place writes refused, D16); `is_repaired` flipping during the pass -> stop and report `repaired` (the commit refuses at T0, rejects at T1). The snapshot failure stays a refusal before any write.
- File: model/vector_paths/commit_state.py (`_Native.slot_kind`, `digest_table`), test_scripts/test_vector_stream_exclusivity.py

## A byte regex over a re-serialized snapshot is the wrong exclusivity test for an in-place stream write (B7 drafts 2, D16)
- Area: Model, `model/vector_paths/commit.py` (declare), any in-place `update_stream` that must not change another page
- Symptom: a vector delete copied a stream that only its own page uses whenever `N 0 R` appeared in a string or in an uncompressed stream's data (file growth for nothing); the `b"/ObjStm" in snapshot` guard never fired.
- Cause: `reference_counts` scanned the whole `garbage=0` snapshot bytes, so strings and stream payloads counted as references (measured 12-02). MuPDF's `garbage=0` serialization writes compressed objects as plain objects and drops object streams, so the snapshot never contains `/ObjStm` (also not for a `/Obj#53tm` alias); the sharing cases were caught only because of that expansion.
- Fix: admit an in-place write only on the parsed object graph: `digest_table(doc, graph=True)` walks every live xref and the trailer with `pdf_load_object` (indirect references unresolved, compressed objects included); `sole_page_streams` requires exactly one edge stream <- page (or stream <- own indirect /Contents array <- page) and no load error or repair. After the write `other_pages_reach` checks that no other page reaches a written xref and that what it reaches is unchanged. A static test fails if `reference_counts`/`_COUNT_REF` come back.
- File: model/vector_paths/commit_state.py (`referrers`, `sole_page_streams`, `other_pages_reach`), model/vector_paths/commit.py, test_scripts/test_vector_stream_exclusivity.py

## `/Resources null` inherits in MuPDF: a page-tree walk that tests key presence stops too early (B7 drafts 2 review r2)
- Area: Model, `model/vector_paths/commit_state.py` (`_page_roots`, `other_pages_reach`), any walk of inheritable page attributes (`/Resources`, `/MediaBox`, `/CropBox`, `/Rotate`)
- Symptom: with the exclusivity answer forced to admit everything, a vector delete on page 1 was ACCEPTED and page 2's pixels changed, when page 2 carried `/Resources null` and drew a Form XObject inherited from `/Pages`. The same file with the key absent was rejected.
- Cause: the reach walk climbed to the `/Pages` holder only when the page had no `/Resources` KEY. In MuPDF `PDF_NULL` is the null pointer, so `pdf_dict_get` of a direct `null` value is "absent" and `pdf_dict_get_inheritable` goes on to the parent (measured 1.27.1: the inherited Form paints). A reference to a null object does NOT inherit there (the page paints nothing, "cannot find XObject resource"). Also: PyMuPDF 1.27 `xref_set_key(x, "Resources", "null")` writes a literal `/Resources null`; it does not delete the key.
- Fix: decide inheritance from the value, not the key: `not mu.pdf_is_null(value)` (it resolves a reference, so a reference to null also climbs: a larger reach only makes the outcome check stricter). Class check: the admit-everything outcome test parametrized over every sharing builder (direct, arrays, Form XObject, inherited absent/null/ref-null) x plain/objstm asserts a rejection with rollback or pixel-identical other pages.
- File: model/vector_paths/commit_state.py (`_page_roots`), test_scripts/test_vector_stream_exclusivity.py (`_inherited`, `test_a_wrong_exclusivity_answer_is_caught_by_the_other_pages_prestate`)

## A full `garbage=0` copy is not object-identical: indirect `/Length` becomes direct and unknown trailer keys vanish (B7 drafts 3)
- Area: model / private drafts, snapshot bytes (PyMuPDF 1.27.1)
- Symptom: a draft opened from `serialize_in_memory(garbage=0, no_new_id=1, encryption=KEEP)` differs from the live handle in every stream whose `/Length` was `N 0 R` (now a direct number) and loses trailer keys MuPDF does not know (`/CustomKey`); `/ID` survives. It also re-prints dictionaries (/Type, /Subtype first, nested ones too): an exact-text outcome check rejected every delete on hvac-dwg (1,438 of 10,679 objects), while fixtures built in MuPDF key order passed. Undo to such bytes drops the trailer key. `digest_table` does not see either (it strips `/Length`, ignores `/ID`).
- Cause: MuPDF's full writer recomputes stream lengths and writes only the trailer keys it manages. The alternative, `pdf_write_snapshot` on the live handle, is not pure: on a dirty handle it changed live objects, on a repaired one it raises "Can't do incremental writes on a repaired file".
- Fix: write on the copy, then `_match_source` restores `/Length N 0 R` where the named object still holds the raw length and the trailer keys via `xref_set_key(-1, ...)`; `_with_trailer` patches the snapshot bytes' classic trailer and verifies by reopening; `_source_mismatches` compares every untouched object's canonical text (`commit_state._canon`: sorted keys, collapsed container spacing; values exact) and raw stream with the published handle before the swap. Test fixtures for a copy-vs-live check need dictionaries in a non-MuPDF key order (`test_vector_owner_draft.py` `reordered`).
- File: model/vector_paths/commit.py (`_match_source`, `_with_trailer`, `_source_mismatches`), model/doc_bytes.py (`open_isolated_copy_with_bytes`), test_scripts/test_vector_owner_draft.py

## Snapshot dedup that shares equal bytes loses a boundary's bookkeeping once bytes are frozen (`no_new_id=1`) (B7 drafts 3)
- Area: model / CommandManager history
- Symptom: two vector deletes then two undos: the second undo restored the right bytes but the wrong page-state / xref epoch, because the shared boundary snapshot belonged to the other command.
- Cause: `_dedup_top_snapshot_pair` shared a snapshot whenever the bytes matched. With a fresh `/ID` per capture equal bytes were rare; with `no_new_id=1` they are the normal case, and `DocSnapshot` also carries book, `xref_epoch` and `page_state`.
- Fix: share only when bytes AND `_snapshot_metadata` (book key, epoch, page_state) are equal.
- File: model/edit_commands.py (`_dedup_top_snapshot_pair`, `_snapshot_metadata`), test_scripts/test_vector_owner_draft.py

## A render-process source keyed by the render revision serves a newer revision under the older key (B7 drafts 4a, D17)
- Area: controller / render process, worker snapshot cache
- Symptom: a `DocSource` made at revision A whose `snapshot_provider()` runs after a write that bumps no render revision (OCR invisible text, a history-free `commit_vector_plan`) hands over revision B's bytes under the key `sid@rev` of A, and the child, which caches a loaded document by `doc_key`, keeps serving whichever one it loaded first; the worker snapshot cache (keyed by the render revision) also kept serving A after B was published unless the writer remembered to drop it.
- Cause: the key and currency check came from the controller's render revision, the bytes from a later lazy read of the model; the render revision moves only when the controller is told (`notify_published`, `_invalidate_active_render_state`).
- Fix: one model read gives both: `PDFModel.published_revision()` (session id, handle generation, content revision) and `capture_published_snapshot()` -> `PublishedSnapshot(revision, data)`. The cache is keyed by the stamp; `_render_document_source` takes the stamp at construction, puts it in `doc_key`, compares it in `is_current()`, and serves bytes only when the read's stamp equals it (else `None` -> `stale`). Static checks that parse source files must read them with `utf-8-sig`: some files (model/pdf_model.py) start with a BOM and `ast.parse` refuses U+FEFF.
- File: model/pdf_model.py (`published_revision`, `capture_published_snapshot`), controller/pdf_controller.py (`capture_worker_snapshot`, `_render_document_source`), test_scripts/test_published_reads.py

## A reply dropped because only its source went stale stalls the render batch and the thumbnail pass (B7 drafts 4a, D29)
- Area: controller/page_render_coordinator.py, controller/thumbnail_coordinator.py, render-process `DocSource.is_current()`
- Symptom: with the published stamp in `is_current()`, a write the render identity does not track (OCR invisible text, a save resetting `edit_count`) made an in-flight page render answer `stale`; the coordinator dropped it without calling any consumer, so `_render_batch_pending_by_session` stayed True and every later `_schedule_visible_render` returned early (pages stopped sharpening, thumbnails stayed paused); the PROCESS thumbnail pass cancelled itself and nothing restarted it.
- Cause: before 4a only a render-revision move made a source stale, and that move always came with `_invalidate_active_render_state`, which resets the batch; a reply that ends without a result/failure/refusal was assumed to be superseded.
- Fix: tell "still wanted" from "source current": `PageRenderCoordinator._is_wanted` (identity, token, controller match) vs `_is_current` (also the source); the single ending chokepoint `_thread_finished` sends a wanted request that reached no consumer and whose source alone is stale to `stale_consumer` (`PDFController._on_page_render_source_stale`: continuous mode continues the batch, single page re-dispatches its target); per-site checks missed the capacity retry and the thread result path (process fallbacks). `ThumbnailCoordinator._source_went_stale` re-resolves the source and resumes at the first unpainted page under the same request; a queued call holding the old source is ignored (`document is not self._process_document`). General rule: every request that can end without a result must end in a consumer of its owner.
- File: controller/page_render_coordinator.py, controller/thumbnail_coordinator.py, controller/pdf_controller.py, test_scripts/test_published_reads.py

## A retry of the window release could not repair an earlier registry pop (B7 drafts 4b, D30)
- Area: main.py `run` window registry (`release_context`, `release_primary`, `_try_promote_secondary`, `hand_off_session`, `_close_if_emptied_secondary`, `handle_forwarded_paths`)
- Symptom: while a draft held a window, `release_context` removed the secondary from `secondary_windows` although `_release_window` had refused (its 100 ms retry released it later, outside the registry); promotion popped `secondaries[0]` and rebound `startup_ctx` while the closing primary or the candidate held a draft; a candidate closed during its draft could be promoted and torn down a tick later; a hand-off from a source holding a draft opened a new window; independent retry timers kept running after shutdown began.
- Cause: the release and the registry membership change were separate steps; only `_release_window` asked the write gate and each caller moved membership regardless of its answer, each through its own timer.
- Fix: one registry sequence in `run` (`_schedule_registry_drain`, one timer token, re-checked at each run: releases -> emptied closes -> promotion; promotion waits while any release is pending). A release and its membership removal complete together, once, keyed by the controller; `_try_promote_secondary` returns False with `startup_ctx` untouched while the old primary or the candidate holds a draft; `hand_off_session` refuses before the new-window path; a forwarded open during a waiting promotion is held and delivered to the promoted window (else it opened into the hidden, retired primary); `_begin_shutdown`, `QCoreApplication.closingDown()` or a replaced run drops pending transitions.
- File: main.py, test_scripts/test_window_registry_drafts.py, test_scripts/test_vector_reentrancy_sites.py

## A scene rebuild drops the vector highlight while the model selection stays live (B7 drafts 5, D32)
- Area: view/vector_selection.py, controller/pdf_controller.py (`change_scale`, `_on_request_rerender`, `_render_active_session`, `change_page` in single-page mode), `PDFModel.vector_select`
- Symptom: after a zoom (continuous `scene.clear()`, the Ctrl+wheel debounced `_on_request_rerender`), a single-page page round trip (`display_page` clears the scene) or a tab round trip, the red box was gone but the model selection was still live; Del still sent the old token, and a Shift-click toggled into the hidden mask (`[True, True]`), so the next Del deleted a path the user never saw selected. A pending scan of a click made before a tab open/close round trip was applied afterwards (and a late refusal toasted in the other tab).
- Cause: the view's token and the model's selection outlived the scene item that showed them; each rebuild path would have needed its own clear, and the scan answer was matched only on session and handle.
- Fix: the view acts only on `_displayed_token()` (item valid per shiboken6 and in the current scene) for Del, the menu and Clear, and every click carries it (`sig_vector_select(..., drawn_token)`, `VectorSelectionQuery.base_token`): add/toggle extend only a live selection with that token, else start empty. A zoom (`change_scale`, `_on_request_rerender`) keeps the selection and redraws it at the new scale (`_redraw_vector_selection`; OA-20261201-01 = A, owner 12-08) and keeps a pending scan; in single-page mode the scene holds only the shown page (page offsets 0), so the view never draws another page's selection and a scan answer for a page no longer shown drops its click (else page 1's box landed on page 2 and Del deleted on page 1); the session render and switches invalidate actively and advance the intent sequence (cancelling the pending scan); a scan answer counts only for the latest intent and its published revision. General rule: a selection the user cannot see must not be extendable or deletable; gate on what is drawn, not on what is stored.
- File: view/vector_selection.py, view/pdf_view.py, controller/pdf_controller.py, model/pdf_model.py, model/object_requests.py, test_scripts/test_vector_selection_model_owned.py

## Undo of a vector delete published bytes nobody checked, and a raise mid-restore split document and history (B7 drafts 6a, D34)
- Area: model/edit_commands.py (`CommandManager.undo/redo`, `SnapshotCommand`), model/pdf_model.py (`_restore_doc_from_snapshot`, `doc` setter), model/vector_paths/history.py
- Symptom: Undo/Redo of a vector delete reopened the stored snapshot and assigned it with no check (direct `/Length`, sometimes the writer's trailer); a raise after the old handle closed left the session on a new handle while the stack still said the step was applied, and the modal said the step was retryable
- Cause: the restore closed the published handle before the setter, and the setter's retire calls ran before the assignment; the digest tables stored at delete time were never read in production
- Fix: `VectorDeleteCommand.undo()/execute()` raise; the manager routes the command to `history_executor`, which verifies a private candidate (exactness sidecar put back first, packed digest compare), prepares the stack move privately (`prepare_step`, never calling the command) and publishes through `_publish_candidate` (admission, plain assignments, guarded after-swap duties). A failure before the swap is a typed refusal (toast, step kept, OA-20261208-01 = A), never the generic "document may be damaged" modal
- File: model/vector_paths/history.py, model/edit_commands.py, model/pdf_model.py, controller/pdf_controller.py, test_scripts/test_vector_history_candidate.py

## Undo/Redo keys deferred during a pumped step replay after it, and a 0 ms timer does not stop them (B7 drafts 6a, D34)
- Area: controller/pdf_controller.py (`undo`/`redo`, `_end_history_step`), controller/history_key_filter.py
- Symptom: Ctrl+Z held through a multi-second verification queued many key events under `ExcludeUserInputEvents`; after the step they would start one step each, long after the user let go
- Cause: the pump DEFERS user input; Qt 6 on Windows delivers the 0 ms settle timer BEFORE the deferred keys (review probe 12-08), so a same-turn guard never sees them, and a deferred key can carry the very tick the step ended in
- Fix: an application event filter (installed only from a step's start to 1 s after its end) drops Undo/Redo KeyPress/ShortcutOverride whose window-system timestamp is AT OR BEFORE the step's end (`_at_or_before`, 32-bit wrap-safe; GetTickCount equals Qt's key timestamp on Windows). Auto-repeat stays on, so a held key keeps undoing one step per completed verification (owner 12-08). QTest/synthesised key events have timestamp 0 and pass the filter: a test of the ordering needs a stamped QKeyEvent, and only a real keyboard proves it (acceptance row)
- File: controller/history_key_filter.py, controller/pdf_controller.py, test_scripts/test_vector_history_controller.py

## Tests wrote the user's real QSettings store (recent files) on Windows

**Area:** Test isolation, `utils/preferences.py` store factories, `test_scripts/conftest.py`

**Symptom:** Every suite run added repository test files to the user's real recent-files list: `test_no_jump_editor_geometry` alone wrote `files/recent` 12 times per run (QSettings spy, suite-runtime step 6 audit). With `run_suite --qt-workers` two Qt children could also read-modify-write the same store at once.

**Cause:** `utils.preferences._make_default_store` is `QSettings(_ORG, _APP)`, and the legacy migration opened `QSettings(_LEGACY_ORG, _LEGACY_APP)` inline. On Windows that constructor is always the native registry store under HKCU; `QSettings.setDefaultFormat` does not affect the `(organization, application)` constructor, so a test-side default format never isolated it.

**Fix:** `test_scripts/conftest.py::_isolate_preferences_store` replaces both factories (`_make_default_store` and the new `_make_legacy_store`) with per-process `IniFormat` files in a temp directory, and raises if a factory is renamed; pinned by `test_scripts/test_preferences_store_isolation.py`. Rule: a pytest process must never reach the user's real settings store; any new QSettings store must be built through a factory in `utils.preferences` and added to the conftest isolation, never constructed inline. Not covered: a subprocess child that calls `main.run` (`test_launch_fault_traps.py`, `test_quit_gate_process.py`) loads no conftest, so it still reads the real store, and the legacy-settings migration may write it once.

## Serializing the open document rewrites its object-stream xref entries, so a file proof read afterwards reads the wrong bytes (B7 drafts 6c, D40)
- Area: model/doc_bytes.py (`serialize_in_memory`, `open_isolated_copy`), model/vector_paths/extgstate.py (the duplicate-key file proof)
- Symptom: after any snapshot of the open document (commit draft, `cached_isolated_copy`, text-commit snapshot, Save), a fresh ExtGState capture of a page in an object-stream PDF was bytes-only ("expected integer in ExtGState source"); `before.pdf` and `hvac-dwg.pdf` lost their tables and the S5a pens with them
- Cause: MuPDF's write on the LIVE handle turns the xref entries of compressed objects from `o` (container, ordinal) into `n` with the container number as the offset, so a proof that lexes "the holder at its offset" reads the wrong place; and an object stream already held in memory (`stm_buf`) is not the file's bytes either
- Fix: a holder the file cannot prove is decided by the attestation map (name plus print digest, recorded while the entries were the file's), or the page is bytes-only; never lex a holder at an offset the entry no longer proves. A page first captured after a serialization cannot be proved, so `open_pdf` captures every page at open (D42 (c), flag on, bounded by a 2 s budget and the attestation map's room)
- Second effect (D60): the same o -> n move breaks every STORED capture's identity, because the dependency records include the xref entry type, and nothing bumps `(handle_generation, content_revision)`: any MuPDF write of the live handle that publishes nothing (worker/search/OCR/print snapshot, `_capture_doc_snapshot`, `cached_isolated_copy`, `save_private`, the delete's before-image, also a refused delete) left a selection made before it stale ("selection out of date" on Del). In `thread` render mode the first paint already serializes the live handle, so the exposure closes before any click; the shipping `process` mode renders an unedited file from the file and leaves it open. Fix: `PDFModel.vector_page_capture` re-captures once per stored capture when an `o` record now reads `n` (`extgstate.layout_moved`) and keeps the result only if it verifies, its digest is the stored one and `extgstate.layout_only_drift` holds (strict o -> n, same offset, reals and print; the emptied object stream may drop out); anything else stays stale and is not retried (a weak per-session mark). Never drop the entry type from `_fingerprint` instead
- File: model/vector_paths/extgstate.py, model/pdf_model.py, test_scripts/test_vector_extgstate_capture.py, test_scripts/test_vector_extgstate_wiring.py, test_scripts/test_vector_refusal_controller.py

## A MuPDF write retypes integral reals, so an untouched /LC or /LJ renders differently after Save, delete or undo (B7 drafts 6c, D41)
- Area: every MuPDF write path (Save As, `serialize_in_memory`, the commit draft), model/vector_paths/extgstate.py
- Symptom: after any write, a source `/LC 1.0` state prints as `/LC 1`; MuPDF renders `1.0` as a butt cap and `1` as a round cap, so an untouched line's end caps change; the 6c resolver refuses `/LC 1.0` at the source but admits `/LC 1` on the draft, the attestation map misses and the page table is empty
- Cause: the writer prints integral reals as integers; D23's canonical-text exactness compares printed text, which is `/LC 1` on both sides, so it cannot see it
- Fix: not fixed (TODOS, owner). Never normalise 1.0 to 1 in the resolver (it would be wrong for the source). A page that hits it is bytes-only until a rescan, logged
- File: model/vector_paths/extgstate.py, test_scripts/test_vector_extgstate_wiring.py

## A background PyMuPDF loop freezes the GUI thread unless it pauses, and a growing `QListWidget` re-measures every row
- Area: Controller + View, search (`_SearchWorker`, `search_results_list`), any worker thread that loops over PyMuPDF calls
- Symptom: searching a 402-page file (6486 hits) froze the window for up to 5 s offscreen, 1.7 to 2.5 s in the real window, although the search ran on a worker thread. Timing each part alone showed no stall.
- Cause: (1) a `QListWidget` lays out all its rows after every batch added: 402 batches cost 6.2 s, 0.5 s with uniform sizes. (2) PyMuPDF holds the GIL through every call; the GUI thread needs the GIL many times per event-loop turn (event filters, slots) and each time waits out one whole call of the worker.
- Fix: `setUniformItemSizes(True)` (rows are then as wide as the first one, so give a row that may be cut off a tooltip) and a real pause of 2 ms after each page; `time.sleep(0)` is not enough. Measure with a GUI-thread timer while the real worker runs.
- File: controller/search_coordinator.py (`PAGE_YIELD_SECONDS`), view/pdf_view.py, test_scripts/test_search_enter_navigation.py, test_scripts/test_search_worker_flow.py

## MuPDF writes an encrypted file with the wrong method when `/StmF` and `/StrF` differ, or a stream has `/Crypt` (2026-12-27)
- Symptom: after Save, Save As or print of `bug1782186.pdf` the pages are blank; four other files lose their XMP metadata. No error is raised. An incremental save has the first fault too, for every stream it writes.
- Cause (1.27.1): the writer encrypts streams with the string method (`/StrF`), readers decrypt them with `/StmF`; and it encrypts a stream that has a `/Crypt` filter, which readers take as it is. An empty stream gets `/Length 32` with no bytes.
- Fix: `doc_bytes.encrypted_rewrite_loss` detects both shapes; content shape = view only, metadata shape = appends only. Prove a save of an encrypted file by pixels or decoded streams, never by page text alone: an annotation's blank appearance does not show in the text.
- File: model/doc_bytes.py, model/pdf_model.py (`_before_write`, `refuse_unsavable_rewrite`), test_scripts/test_encrypted_rewrite_refusal.py
