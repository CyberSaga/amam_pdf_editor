# Features

This document is the behavior-level source of truth for implemented features.

## 1. Document and Session Management

The editor uses a multi-tab session model. Each tab keeps independent page index, zoom, mode, search state, tool state, and dirty state so switching tabs does not leak workflow state between documents. This behavior is coordinated by session-aware model and controller flows. Key functions include `open_pdf(...)`, `list_sessions()`, `activate_session_by_index(...)`, and controller tab switch handlers.

Document intake now supports both explicit open and drag-and-drop:
- `Ctrl+O` and file-picker open still work as before.
- Users can drag one or more local PDF files onto the app window to open them as tabs in the same order they were dropped.
- Drag-and-drop never merges documents implicitly. Merge is always an explicit action (Merge PDFs dialog or CLI `--merge`).
- Non-PDF files, folders, and remote URLs are ignored silently.
- On empty startup, an early drop is not lost: the shell can queue dropped PDF paths until the deferred controller attach finishes, then open them normally.

## 1.1 App Identity and Windows Shell Integration

The app is branded **CyberSagaPDF**:
- Window/taskbar identity: `main.py` sets AppUserModelID `CyberSaga.CyberSagaPDF` and the application icon (`view/resources/app_icon.ico`), so the taskbar shows the app's own name/icon instead of a generic Python entry.
- Preferences live under the `CyberSaga/CyberSagaPDF` QSettings namespace. On first run after upgrading from the old `pdf_editor` namespace, each known preference key (theme, OCR device/languages) that is missing in the new namespace is migrated from the legacy store; keys the user has already set in the new namespace are never overwritten.
- Single-instance forwarding works across the rename: a second launch first tries the current per-user server name, then falls back to the legacy `pdf_editor` server name, so opening a file from the shell still lands in an already-running older instance instead of spawning a duplicate window.
- Optional `.pdf` file association on Windows: `scripts/windows_file_association.ps1` registers a current-user-only (HKCU, no admin) "CyberSagaPDF" handler with its own launcher copy and icon, validates required assets before touching anything, snapshots prior managed keys and restores them on any failure, and never modifies the OS-protected UserChoice default (the user confirms the default with one click). `-Unregister` removes everything the script created.

Key functions/files include `main.py` (AUMID + icon), `view/icons.py:load_app_icon`, `utils/preferences.py:_migrate_legacy_settings`, `utils/single_instance.py:_build_legacy_server_name`, and `scripts/windows_file_association.ps1`.

## 2. Modes and Interaction Rules

The supported modes are `browse`, `edit_text`, `add_text`, `rect`, `highlight`, and `add_annotation`. In `edit_text` mode, clicking existing text enters edit on that target while clicking blank area does not create a new textbox; all text block boundaries are shown as persistent outlines so editable zones are always visible, and the cursor shows IBeam over text blocks. Switching away from `edit_text` with an open editor auto-commits the pending edit (same as CLICK_AWAY) and briefly shows a toast notification — edits are never silently discarded on mode switch. In `add_text` mode, click behavior is dedicated to insertion: if an editor is already open, clicking blank space commits and closes it; if no editor is active, clicking creates a new textbox editor. `rect`, `highlight`, and `add_annotation` are sticky modes: after each operation they remain active for repeated actions. Empty add-new commit is a no-op and does not create history. Mode toolbar buttons are checkable and synchronized to the active mode. Key functions include `set_mode(...)`, `_mouse_press(...)`, `_mouse_release(...)`, `_create_add_text_editor_at_scene(...)`, `_draw_all_block_outlines(...)`, `_clear_all_block_outlines(...)`, and `_finalize_text_edit(...)`.

## 2.1 Objects Mode (操作物件)

Objects mode enables direct manipulation of non-text objects such as rectangles and images (including native images present in the original PDF and images inserted by the editor). Core behavior:
- Selection: click an object to select it and show an edit box with rotate and resize handles.
- Multi-select: `Shift+Click` toggles additional objects on the same page (same-page only).
- Move: drag moves the selected object(s); the selection overlay follows the object positions immediately after release (no extra click needed).
- Resize: corner handles resize by moving the corresponding edges (left-corner drags move the left edge; right-corner drags move the right edge), rather than always stretching from the bottom-right.
- Overlap: objects are allowed to overlap; moving/resizing does not auto-reflow or push other objects aside.
- Rotate/delete: rotate and delete are explicit actions through shortcut/context menu controls.

## 2.2 Vector Mode (編輯向量物件)

Vector mode deletes single drawn paths (lines, shapes) from the page content, for example in CAD drawings. It is on by default; set the environment variable `PDF_EDITOR_VECTOR_EDIT=0` (or `off`, `false`, `no`) before starting the program to turn it off.
- Selection: click a line to select it; `Shift+Click` adds a line to the selection or takes it out again. There is no box selection yet.
- Delete: `Delete` key or the context menu. Everything else on the page stays as it is. Undo and Redo are checked on a private copy before they are applied.
- Encrypted files are refused with a message and are never written to disk unencrypted.
- Very large files take long (about 44 s for one delete on a 1,310-page file with 334,000 objects). The window keeps repainting; keys and clicks made meanwhile queue and take effect afterwards.
- A line hidden by a soft mask or a special blend mode, covered by an image, form or text, or white on white paper can still be selected.

## 3. Text Target Granularity

Text targeting supports `run` and `paragraph` granularity. The UI control `文字選取粒度` defaults to `paragraph`, and startup sync aligns model state to that UI default. For compatibility and overlap safety, when an explicit `target_span_id` is present and mode is not explicitly provided, execution resolves to `run` precision. Key functions include `_on_text_target_mode_changed(...)`, `set_text_target_mode(...)`, `get_text_info_at_point(...)`, and `edit_text(...)` mode resolution.

Effective target-mode resolution in `edit_text(...)`:
- If `target_mode` is omitted and `target_span_id` is omitted, edits default to `paragraph` scope (legacy rect-based behavior).
- If `target_mode` is omitted but `target_span_id` is present, edits default to `run` scope (span-precise).
- If `target_mode="run"` is requested without an explicit `target_span_id`, the edit auto-promotes to `paragraph` to avoid partially clobbering multi-run blocks.
  - Exception: when `original_text` is clearly a sub-section of the block (normalized length < 60% of the resolved block text), the edit stays in `run` mode.

## 4. Transactional Text Editing

Existing-text editing is transactional: resolve target, build overlap cluster, redact the cluster's own glyphs (never the rest of its bounding box), replay protected content, insert replacement text, validate output, and rollback on failure. This protects non-target content and maintains deterministic undo/redo through command boundaries. Key functions include `edit_text(...)`, `_resolve_paragraph_candidate(...)`, `_restore_page_from_snapshot(...)`, and `EditTextCommand` execution paths.
Style-only edits are first-class: if only font and/or size changes (without text change), commit still records a history entry and persists to page content.
Clearing all text in an existing inline editor and committing is treated as an intentional delete operation for that target textbox content (not a revert/no-op), and remains fully undo/redo-compatible via `EditTextCommand`.
Edit commits are now typed at the view boundary. Same-page commits emit `EditTextRequest`; cross-page moves emit `MoveTextRequest` instead of the older long positional signal signature.
If the target block or target span can no longer be resolved at commit time, the controller shows targeted failure feedback and does not create an undo-history entry for that attempted edit.

Cross-page move behavior:
- Dragging an existing text edit to another page commits as a move, not as two separate user-visible history actions.
- The source text is removed first, the destination textbox is inserted second, and the operation records one `SnapshotCommand` only if the whole move succeeds.
- If any step fails, the document is restored from the pre-move snapshot so users do not end up with half-applied moves.

## 5. Add Textbox as True Page Text

Add-text insertion creates true page content, not temporary overlay objects, so inserted text is immediately detectable by the existing edit workflow. The insertion path uses CJK-capable font defaults and fallback resolution, with UI default family aligned to `Microsoft JhengHei` for better mixed CJK/Latin coverage. Key functions include `sig_add_textbox`, controller `add_textbox(...)`, model `add_textbox(...)`, `_resolve_add_text_font(...)`, and page index rebuild after insertion. `sig_add_textbox` carries seven arguments `(page, rect, text, font, size, color, session_id)`: `size` is a `float` (a fractional size such as 10.5 reaches the model unchanged) and `session_id` binds the new box to the document it was opened in, so an add arriving for another document is refused with zero mutation. An add box is never gated by the true-text plan preview, and adding or undoing an add never blocks a later true-text edit of existing text on the same page.

## 6. Inline Editor Focus Lifecycle and Apply/Cancel

Inline text editing uses context-aware focus guards. Opening font/font-size combo popups no longer closes the editor. Focus moves are finalized only when focus leaves the editing context (editor widget + right text panel + combo popup lineage), with deferred focus checks to avoid Qt popup handoff races.

`套用/取消` sit in a small action bar attached to the text editing box (below it, or above/beside it when there is no room), not in the right sidebar, so they stay visible even when the sidebar is collapsed. The bar follows the box when you scroll, zoom, resize the window or drag the box, and hides when the box scrolls out of view. Clicking the bar never takes the keyboard focus out of the box, so it does not end the edit and does not interrupt an input-method composition. The bar also shows the plain-language reason when an edit is refused, with the `改用重建文字…` button when a rebuild is possible. The right sidebar keeps only font, size and selection granularity.

The action bar has two rows. The top row is a live text strip: the text you type in a readable screen font (at least 14 px, up to six lines) with the caret, the selection and the underlined input-method composition drawn on it, because the box itself only shows the PDF-faithful preview and never draws a caret or selection. Long text no longer wraps invisibly inside the box. Click, drag or Shift-click in the strip to put the caret or select text; the input-method candidate window opens at the strip's caret. The box still shows only the preview; the strip is not a rendering of the PDF font.

Inside the open box, the mouse works like a text field: click to place the caret, drag to select, Shift-click to extend the selection, double-click to select a word (right click changes nothing), and the pointer is an I-beam. A click with a little hand jitter no longer moves the box or makes unchanged text unappliable. To move the box, drag the `⠿ 移動` grip on the action bar (available for existing text and for a new text box); moving an existing text box still needs `改用重建文字…` to be applied. Moving an existing text keeps its original spot blank while the box is away, so the text is never shown twice (only the original text's own area plus a thin margin is painted over with the page background: at least 1 pt and at least 1 screen pixel on each side, rounded out to whole pixels, so 1 to 2 pt at 100 % zoom and 2 to 4 pt at 50 %. It can briefly hide a table rule or underline touching it; a neighbouring word that close normally makes the cover be skipped (see the next sentence), but that is not guaranteed). On a hatched, ruled or picture background the cover is not drawn, because a flat patch would be a visible block: there the original text stays visible beside the moved box until you apply or cancel. Dragging the box back to exactly where it was counts as not moved, so the edit can still be applied in place. Saving or zooming in the middle of a drag finishes the move first. Moving works the same on rotated pages. If an input-method composition is in progress when you click in the box or in the strip, the composition is committed first and then the caret is placed (the same as a native text field).
- `套用`: commit and close editor. Disabled while the preview is unverified or an input-method composition is in progress.
- `取消`: close editor and discard current session edits.

Pressing `F2` (or `F1`, or clicking the ribbon button) while already in text-edit mode, or choosing `編輯文字` from the context menu on the run that is already being edited, keeps the open editing box and everything typed in it; it no longer discards the input. Switching to a different mode still ends the edit as before. If the box holds input that cannot be applied yet (refused, still previewing, or an input-method composition), pressing `F2` again (or the ribbon button, or `編輯文字` on the same run) now shows a short warning saying why the box is still there, once per unchanged input, instead of looking like nothing happened; with an applicable edit or unchanged text it stays silent.

When the preview of what you typed is refused (for example a typed character is not in the PDF's embedded font), the typed text stays visible in the live text strip above the box, the box shows a `無法套用` badge, the action bar says why, and nothing changes in the PDF until you either change the text to something that can be applied or choose `改用重建文字…`. Pressing `Esc` on changed text discards it and now says so in a notice; clicking elsewhere on the page while the edit cannot be applied keeps the edit and says why, once.

When an edit cannot be applied yet, the editor never loses what was typed. Actions that can keep the editor (Apply, click away, Ctrl+S, close-document, zoom, F5 fullscreen) commit a verified edit; otherwise they keep the editor and the input and show a warning that names the real state (preview still updating, refused with a plain-language reason, or an input-method composition in progress). Actions that cannot keep the editor (mode switch, tab switch, scene rebuild) commit a verified edit or discard it with a visible warning; Cancel and Escape always discard. While an input method is composing (preedit), the composition is shown in the live text strip (in a new text box or a legacy edit, inside the box at the cursor) and the box carries a `組字中` badge; it is treated as un-applied input: Apply is disabled and no action commits the text without it. Ctrl+S with a kept editor still saves the document as it is, and says that the saved file lacks the un-applied edit. A cross-page move of text always asks for the explicit rebuild consent, whichever commit engine is active.

Key functions include `_is_focus_within_edit_context(...)`, `_is_widget_from_text_combo_popup(...)`, `_finalize_if_focus_outside_edit_context(...)`, `_on_text_apply_clicked(...)`, and `_on_text_cancel_clicked(...)`.

## 7. Rotation-Safe Click Anchoring

Textbox placement is anchored to the user’s visual click even when page rotation is `0/90/180/270`. The view captures insertion geometry in visual page coordinates, then the model maps the visual rectangle to unrotated coordinates with derotation mapping, clamps against unrotated page bounds, and inserts using rotation-aware rendering. Key functions include `_build_add_text_visual_rect(...)`, `_visual_rect_to_unrotated_rect(...)`, `_unrotated_page_rect(...)`, and insertion in `add_textbox(...)`.

## 8. Undo/Redo and History Boundaries

Undo/redo uses command history. Add-text insertion is atomic per insertion event via dedicated `AddTextboxCommand`, with strict page snapshot requirements. Undo/redo for add-text restores only the target page snapshot for that event, preventing unrelated page/object mutation. Key functions include `_capture_page_snapshot_strict(...)`, `AddTextboxCommand.execute()`, `AddTextboxCommand.undo()`, and `CommandManager` stack operations.

Undoing or redoing a text rebuild or an added text box puts the page back in place: the page keeps its identity, its layer (optional-content) bindings, view ports, tag structure, bookmarks and popup annotations, and the file does not grow with duplicated layers or fonts. Consequently, after the page has been undone from a rebuild, a plain reorder of the characters already on the page can still be applied in place (it used to be refused with 「這段文字所在的圖層結構不支援原位修改」). Limit: after a secure save (garbage-collecting save, save-as or print that renumbers the document) the undo and redo of rebuild/textbox steps made before it is refused with the usual refusal notice and nothing is changed; the step stays on the stack.

Saving after a text rebuild or an undo no longer writes the leftovers: a normal save prunes objects that nothing references any more, so a 222 KB file that was rebuilt, undone and saved stays near 222 KB instead of growing to about 5.9 MB. If the session left 64 KiB or more of unreferenced data, a save that would have been incremental becomes a full (pruned) save; smaller leftovers keep the incremental save. The fonts a rebuild or a new text box embeds are compressed and identical copies are merged; a kept rebuild with a large CJK system font (for example `kaiu.ttf`) still adds roughly 2.9 MB compressed per surviving copy, because fonts are not subsetted. Objects that an earlier incremental save already wrote stay in the file until a full save.

## 9. Structural Page Operations

Page-level operations include delete, rotate, insert blank page, insert pages from another file, and export selected pages. These operations participate in command history and refresh flows.

Deskew/`拉正頁面` is image-based: it rasterizes the page into a full-page bitmap and can increase file size. When size matters, save an optimized copy afterward with the `極致壓縮` preset.

Export behavior is now driven by a unified dialog:
- Page scope supports `當前頁` and `指定頁面`.
- `指定頁面` accepts page expressions like `1,3-5`.
- Inline page counter is shown beside the page input (`/ N`) to indicate upper bound.
- DPI options are `72`, `96`, `144`, `300`, `400`, `600`, `1200`, and `2400`.
- Output target supports `PDF` or image export.
- Image save dialog supports `JPEG`, `PNG`, and `TIFF`.
- For image export, multi-page naming uses page-number suffix (`*_p{page_num}`).
- For TIFF, export uses Pillow-backed save path because `fitz.Pixmap.save(...)` does not support TIFF directly.

Key functions include `ExportPagesDialog`, `_export_pages(...)`, `_resolve_image_format(...)`, controller `export_pages(...)`, and model `export_pages(...)`.

## 10. Annotation, Watermark, Search, and OCR

Annotations support rectangle, highlight, free-text, and visibility toggle behavior. Watermark workflows support add/update/remove with persisted metadata behavior; each of the three is one undo step, in one history with the document edits. Search supports query and jump-to-result flow. OCR is optional and uses runtime dependency checks with actionable errors when required components are missing.

Refresh behavior:
- The annotation/watermark lists are controller-owned data refresh. Opening the sidebar tab does not force-refresh state.
- Lists refresh after document open (deferred scan) and after add/update/remove actions that mutate annotation/watermark state. The watermark list also refreshes after a page-list change (delete, move, insert, merge) or its undo/redo: a watermark belongs to its page, so it follows the page it was chosen for (a watermark whose pages are all deleted is hidden and returns with undo), and "all pages" does not cover pages added later (F17-COH-3).
- A PDF written from the session's pages (export pages as PDF, merge into a new file) carries the pending watermark like Save does, renumbered for the output (F17-COH-4); the merge into the current document keeps the document unbaked and moves the list instead.

Key functions include `model.tools.annotation.*`, `model.tools.watermark.*`, `model.tools.search.search_text(...)`, and `model.tools.ocr.ocr_pages(...)`.

## 11. Browse Selection and Copy

Browse mode supports drag text selection with text-bounds snapping. Copy is available through `Ctrl+C` and context menu only when selection exists. Selection is cleared by blank-click, mode switch, and scene/document rebuild paths. Key functions include `get_text_in_rect(...)`, `get_text_bounds(...)`, `_start_text_selection(...)`, `_update_text_selection(...)`, and `_copy_selected_text_to_clipboard()`.

## 12. Performance and Progressive Loading

Large PDF handling uses staged loading and batching to preserve interactivity while thumbnails and indices are built. Continuous mode is placeholder-first: the view builds full-document scroll geometry immediately from placeholders, then the controller progressively renders only the visible pages (plus a small prefetch margin) and upgrades visible pages to high quality in the background. Rendering and refresh scopes are coordinated to avoid blocking behavior and stale geometry.
In `edit_text` mode, persistent text-block outlines on visible pages are also viewport-friendly: scroll/zoom-driven outline redraws are debounced through an 80 ms single-shot timer so rapid scrollbar ticks collapse to one redraw instead of repeatedly rebuilding all visible outline items.

Key functions include controller visible render scheduling and view placeholder scene initialization.

Empty-launch startup uses a shell-first path. When the app starts without an input file, it shows a lightweight `PDFView` shell and does not create `PDFModel` / `PDFController` until the user requests a document (open file dialog or drag-and-drop). When a document request occurs, the view queues paths and emits a backend-bootstrap request; `main.py` then creates model/controller, attaches/activates them, and drains queued open paths. Direct file-open startup keeps the synchronous path so `open_pdf(...)` still runs against a fully wired controller/view pair. Key functions include `main.run(...)`, `PDFView._queue_or_open_paths(...)`, `PDFView.sig_backend_bootstrap_requested`, and `PDFController.activate()`.

Structural page operations (insert/delete) avoid full-document text reindex:
- Inserted/imported pages are immediately indexed so their text is editable right away (hit-testing works without manual refresh).
- Pages whose page numbers shifted are marked stale and rebuilt lazily in the background, keeping the UI responsive on large PDFs.
- Undo metadata for these operations uses the model-returned "actual affected pages" after validation, so undo/redo refresh targets stay synchronized with real document state.

Key functions include model `delete_pages(...)`, `insert_blank_page(...)`, `insert_pages_from_file(...)`, `ensure_page_index_built(...)`, `TextBlockManager.shift_after_insert/delete`, controller `_schedule_stale_index_drain(...)`, and snapshot restore via `SnapshotCommand`.

## 13. Text Editing Fidelity and No-Jump UX

The inline text editor is designed so that opening an editor is visually imperceptible — no glyph size jump, no bbox size jump, no wrap-point divergence.

### 13.1 What-You-See-Is-What-You-Edit (WYSIWYG preview)

The editor renders a bit-exact preview image using the same PyMuPDF `insert_htmlbox` engine that `edit_text(...)` uses to commit. The preview and the commit go through `_build_insert_css` and `_convert_text_to_html` with the same parameters, so what appears in the editor is what ends up in the PDF.

### 13.2 No-Jump Geometry Invariants

- **DPI-corrected widget font:** Qt widget fonts are specified in physical pixels matching the PyMuPDF raster, not in raw PDF points. `_display_font_pt = pdf_size × render_scale × 72 / screen_dpi` ensures editor glyphs match the surrounding rendered PDF at any zoom and DPI.
- **Frozen first frame:** The editor opens showing the same PyMuPDF preview image that would be generated for the unchanged text, so the glyph appears to not move on click.
- **Paragraph-mode height from wrapped content:** In paragraph mode, the editor height is measured from the actual text wrap (via `QTextDocument` probe) rather than the full paragraph block bbox, avoiding an oversized grey void below single-line edits.
- **Rotation-aware proxy:** Rotated editors (90°/270°) use swapped width/height in both the widget frame and the preview render context so the editor occupies the correct visual region without transposing dimensions.
- **Exact wrap width:** The editor wraps at `float(source_rect.width)` exactly, matching the PyMuPDF layout. No margin or padding is added.
- **Source line height threaded through:** The `line_height` used in both preview and commit is derived from the source span's median baseline-to-baseline advance, so committed text preserves original leading.

### 13.3 Style and Multi-Style Preservation

- **Float font sizes throughout:** `EditTextRequest.size`, `MoveTextRequest.size`, and all session fields are `float`. Fractional sizes (e.g. 9.5pt) survive the full edit–preview–commit cycle without truncation.
- **Multi-style paragraph preservation:** When editing a paragraph with ≥2 distinct span colors, `_build_multi_style_html(...)` uses difflib char-level mapping to rebuild per-run colored HTML. This path is gated on `preserve_multi_style` and skips the single-line fast path.
- **Tight leading honored:** `_build_insert_css` applies the `max(size, ...)` floor only when `line_height <= 0` (auto-calculate). Explicit tight values are honored as-is so committed boxes stay the same height as the original PDF text blocks.

## 14. Text Font Families and CJK Rendering

The text properties font menu supports PDF-safe Latin families and CJK families, including explicit Windows CJK selections:
- `Microsoft JhengHei`
- `PMingLiU`
- `DFKai-SB`

For htmlbox insertion, model CSS generation can inject `@font-face` rules when local Windows font files are present. This prevents different CJK selections from collapsing to the same fallback face in common environments.

Key functions include `_qt_font_to_pdf(...)`, `_pdf_font_to_qt(...)`, `_resolve_add_text_font(...)`, `_font_face_css_for_token(...)`, `_convert_text_to_html(...)`, and `_build_insert_css(...)`.

## 15. Keyboard Shortcuts and Save Prompt Keys

Core keyboard shortcuts include `Ctrl+Z` (undo), `Ctrl+Y` (redo), `Ctrl+S` (save), `Ctrl+Shift+S` (save as), and `F2` (enter edit-text mode). On macOS, `Cmd+Shift+Z` is also registered as a redo alias (`_redo_mac_shortcut`) to match macOS convention alongside `Cmd+Y`.  
`Esc` handling follows priority rules: close active editor/dialog first (and keep current mode), otherwise switch non-browse mode back to `browse`, otherwise run existing browse fallback (for example search sidebar close).  
When closing with unsaved changes, confirmation dialogs provide explicit key hints and single-key actions: `Y` to save and `N` to discard (with `Esc` as cancel).

Sidebar layout shortcuts:
- `Ctrl+Alt+L` toggles the left sidebar (thumbnails/search/annotations/watermarks).
  - When showing, if the remembered width is too small to be usable (`< 50px`), the sidebar snaps back to the default `260px` width.
  - When showing, focus lands on the left sidebar tab bar (or on the search box if the active left tab is Search).
  - When hiding, focus returns to the center PDF canvas so keyboard navigation does not get stuck.
- `Ctrl+Alt+R` toggles the right sidebar (property inspector).
  - When showing, if the remembered width is too small to be usable (`< 50px`), the sidebar snaps back to the default `280px` width.
  - When showing, focus lands on the first focusable control in the active property card (fallback: the right sidebar container).
  - When hiding, focus returns to the center PDF canvas.

Zoom UI contract:
- The zoom combo box is editable: users can type a custom percent, while the dropdown list remains the fixed preset set (`50%`, `75%`, `100%`, `125%`, `150%`, `200%`).
- `適應畫面` (fit-to-view) uses the same zoom pipeline as manual zoom: the recorded zoom state and the visible percent are synchronized to the actual fitted scale so subsequent zoom adjustments remain accurate.

## 16. Native Printer Properties Entry

In the unified print dialog, the printer selector row includes a `屬性` button beside the printer combo. On supported systems, this opens the OS-native printer properties/preferences dialog for the currently selected printer so users can adjust vendor-specific settings with system tools. Returned/default preferences are synchronized back into dialog controls (`paper_size`, `orientation`, `duplex`, `color_mode`, `dpi`, `copies`).
Paper tray is not exposed as an app-side field. Tray and vendor/private options are inherited from system/native properties and passed through by keeping tray source unmodified in app defaults.
On Windows, vendor/private properties set in `屬性` are applied **job-scoped**, not persisted: the captured DEVMODE is carried with the job (base64 in `extra_options`) and applied only for that print run by briefly writing the per-user default (level 9) and restoring the previous default afterwards. A single print no longer permanently mutates the printer's defaults for other jobs or applications. On the rarer pywin32-only fallback path the opaque DEVMODE cannot be serialized, so only the public fields (paper, orientation, duplex, colour, tray) are carried via the dialog controls.
On Windows the spooler renders each page to a raster bitmap; to keep the GDI/EMF spool small the effective raster resolution is capped (currently 150 DPI) for the real printer path, while PDF-output/virtual-printer targets keep full DPI. Because the GDI spooler ignores mid-job page-layout changes, a document whose pages have mixed sizes/orientations is split into one spooler job per contiguous uniform-layout group so each page prints on its correct media; multi-copy collated jobs loop the whole document in order across those groups (a single physically-collated set spanning paper sizes is not possible on GDI, so such a job is not perfectly atomic — a mid-job failure reports how many pages were already spooled).
Hardware-field precedence is touch-based. `paper_size`, `orientation`, `duplex`, and `color_mode` inherit printer defaults until the user explicitly changes them in the app dialog; once touched, the current job overrides the native value. If a printer default for one of those hardware fields is unavailable, the dialog keeps the current UI value and treats it as an explicit override for that job.
For some Windows vendor drivers, native properties update only private `DriverExtra` data and do not refresh public DEVMODE fields such as `dmColor` or `dmDefaultSource`. In that case, the app does not pretend it knows the exact native value: `color_mode` is shown as `依系統屬性`, while tray selection remains hidden from the app UI and continues to pass through from the system driver.
Preview rendering is guarded against temporary invalid input. If page-range input becomes invalid during live editing, preview errors are shown inside the dialog and the UI event path keeps running.
Print preview no longer requires building the full print snapshot before the dialog opens. Preview pages can be rendered directly from the live document, while the full print snapshot/temp PDF is generated only after the user confirms printing.
The preview header shows a readable page summary (for example `第 1 頁 / 共 12 頁（本次列印 12 頁）`) instead of mojibake.
Job-level settings remain app-owned regardless of native properties: `copies`, `dpi`, `collate`, page range, page subset, reverse order, and scaling are always taken from the unified print dialog.

## 17. Print Lifecycle Resilience (Windows)

Windows print submission can hang inside the GUI process due to OS/driver stack behavior. The app protects responsiveness and shutdown correctness with the following behavior:

- From the moment the user confirms printing, document capture (PDF bytes) runs in a background thread and does not block the UI thread.
- Windows raster submission is performed in a helper subprocess (child Python process) so driver/GDI stalls do not freeze the main UI process.
- The helper emits periodic heartbeat messages during long rendering/submission so legitimate long jobs are not misclassified as stalled.
- The main app monitors helper activity and surfaces a “not responding” print state after a stall threshold, offering a “terminate print job” action that kills only the helper subprocess and restores the app to normal state.
- If the user attempts to close the window while printing is active, close is deferred and the UI stays alive; the window auto-closes after printing finishes.

Key files/functions:
- Controller entry: `controller/pdf_controller.py` `print_document()` and print lifecycle helpers.
- Helper protocol and job payload: `src/printing/helper_protocol.py` (`PrintHelperJob`) and `src/printing/helper_main.py`.
- Subprocess runner: `src/printing/subprocess_runner.py`.

## 18. Fullscreen Viewing

Fullscreen is available from any mode via `F5` or the top-right `全螢幕` button. Entering fullscreen cancels any active inline editor or partial draw/drag state, clears transient selection/search UI state, and forces `browse` mode before showing the fullscreen window. The fullscreen view hides all chrome (toolbars, tab bar, sidebars, status bar) and fits the current page using a contain scale so the entire page is visible. A top-edge hover reveals a small `X` exit affordance; `Esc`, `F5`, and the `X` button all exit fullscreen. While fullscreen is active, tab switching is allowed and each visited tab restores its pre-fullscreen zoom and scroll anchor on exit.

Key functions include controller `enter_fullscreen()`, `exit_fullscreen()`, `toggle_fullscreen()`, view `enter_fullscreen_ui()`, `exit_fullscreen_ui()`, `cancel_interaction_for_fullscreen()`, and viewport anchor capture/restore helpers.

## 19. Merge PDFs (頁面 Tab)

This section follows `docs/Methodology_for_Writing_Docs.md` as behavior-level source of truth.

User flow:
- From the `頁面` tab, user opens a modal merge dialog with a reorderable list, `選擇檔案`, `刪除檔案`, and `確認合併`.
- The current document is always present in the list as a locked row:
  - It participates in ordering.
  - It cannot be removed.
- `選擇檔案` adds files only via the OS file picker; reopening the picker appends new picks to the end.
- Users can reorder items via drag-and-drop (including multi-select reorder); add/remove operations must preserve the user’s current custom order.
- `刪除檔案` removes only selected unlocked rows.
- `確認合併` is disabled if there are no valid merge inputs.

Input handling:
- Password-protected PDFs prompt for password; wrong password supports retry; cancel skips that file.
- Files that are not valid PDFs (including “.pdf but not a PDF”) are rejected with a clear message and skipped.
- Other unreadable PDFs are also rejected with a clear message and skipped.
- Large batch add shows a progress indicator while validating/adding.

Outputs:
- `建立新檔`: prompts output path, saves immediately, opens merged result as a new tab.
- `合併到目前檔案`: merges into the active document, remains on that tab, and marks the document as unsaved (dirty).
- Bookmarks, page labels (`i, ii, 1, 2`), named destinations and links (including `/Fit`-style and named ones) of every source, the current document included, are carried into the merged document; a name two sources share is kept for the first and renamed (`name.2`) for the later one. Export pages as PDF carries those of the exported pages. A bookmark with a non-page action (open file, JavaScript) keeps its title but not the action.

Regression guardrails:
- The list-order contract is covered by tests in `test_scripts/test_pdf_merge_workflow.py` (reorder then add/remove must not revert).

## 20. Optimize PDF Copy (檔案 Tab)

The `檔案` tab includes `另存為最佳化的副本`, which always writes a new optimized PDF copy and never overwrites the active document through the optimizer flow.

Behavior:
- The optimizer opens a modal dialog with presets `快速`, `平衡`, `極致壓縮`, and `自訂`; default is `平衡`.
- Manual edits to optimizer controls switch the preset label to `自訂`.
- Supported controls are limited to implemented behavior: image downsampling / recompression, font subsetting, metadata removal, and cleanup / compression flags.
- Unsupported Acrobat-style controls are hidden and tracked in `docs/unsupported-optimizer.md`.
- `審計空間使用報告` is on-demand only for the current source document; it does not auto-refresh while options change.
- The audit report UI uses a table and stacked proportion bar. Hovering a bar segment shows the object type, and the current hover label is displayed above the bar.
- In the audit table, `數量` means unique referenced object count for that category (for example unique xref count for images / fonts / content streams), not visual occurrence count on page.
- Saving an optimized copy opens the new file as a new tab and leaves the original tab/session untouched.
- The optimizer rejects output paths that would overwrite the current file or any already-open file.
- Completion message shows human-readable size units (`KB`/`MB`/`GB`) with raw byte values for original / optimized / saved sizes.
- Optimization runs off the GUI thread. While optimization is in progress, controller pauses background scene/index batch loading for the active tab so the optimizer is not competing with those background tasks.
- For image-heavy PDFs, image transcoding can use multiple processes to accelerate JPEG recompression and downsampling. Clean file-backed documents can be processed directly from the source path; dirty/in-memory documents preserve unsaved edits by extracting image bytes from the working snapshot and only parallelizing the CPU-heavy transcode stage.
- Architecture-level workflow graph is documented in `docs/ARCHITECTURE.md` section “Optimize PDF Copy (檔案 Tab)”.

Key functions include `OptimizePdfDialog`, `PDFController.start_optimize_pdf_copy()`, `build_pdf_audit_report()`, and `save_optimized_copy()`.

Implementation note: optimizer internals are implemented in `model/pdf_optimizer.py`, while `model/pdf_model.py` keeps the stable facade used by UI/tests.
