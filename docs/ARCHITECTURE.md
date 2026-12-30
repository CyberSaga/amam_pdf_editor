# PDF Editor Architecture

## 1. Overview

Development tooling: `scripts/claude_api_tool.py` makes bounded, fixed-destination Claude Opus review calls using standard-library HTTPS. It has no App runtime dependency or execution tools. A persistent conservative reservation ledger limits this workflow to USD 200; uncertain calls retain their reservation. See `docs/codex/CLAUDE_API.md`.

The project uses MVC with built-in tool extensions.

Watermarked continuous-page, single-page and thumbnail process jobs freeze an unbaked live snapshot and bounded JSON recipe under one render revision. `model/watermark_raster.py` reuses Model stamping semantics on an isolated copy-source document, avoiding source annotation mutation during page grafting. Covered pages bypass retained DisplayLists; uncovered pages retain ordinary rendering. The worker acknowledges the exact recipe hash; client reuse also compares recipe bytes. Thread fallback uses the same immutable pair. Save attempts invalidate source currency even when writing fails; buffered thumbnail delivery rechecks currency and returns discarded image credits. Search uses the normal page scheduler with scene-safe highlight lifetime. Single-page navigation prepares the scene before capturing the render generation; same-page updates replace pixels without destroying an editor, and zoom keeps a scaled preview until high-quality delivery. Overall performance qualification remains open.

Printing package exports lazily resolve and cache their original classes. `PrintCoordinator` initializes its bridge on first print rather than controller activation; its lazy class resolution preserves injected module globals and dispatcher instances. Optimizer process-executor imports are local to parallel branches. These reduce eager initialization, but measured App startup/background nonregression and complete resource admission remain separate release gates.

All three owned QProcess launch boundaries (metadata, raster, printing) call the Qt-free `utils/native_handle_inheritance.py` guard. On Windows it clears inheritance permanently for observed UCRT disk handles, excluding standard descriptors and non-disk channels; it performs no path lookup, file read or reader close. A guard failure prevents launching that helper and follows owner cleanup/unavailable handling. Its bounded lowio-table scan is a mitigation for confirmed inherited native readers, not atomic exclusion of concurrent native opens or coverage of other runtime/OS handle tables.

Open-time xref validation still eagerly loads every bounded slot before edits. On qualified PyMuPDF 1.27.1, `xref_compaction._object_null_reader` uses class-owned native load/resolve/null operations to avoid formatting unused object strings. Unsupported bindings/builds select the public API; native slot failures retry the public API unless repair has already changed the table. Repair invalidates the old census and stops the scan before compaction. Authentication, file backing, caps and edit/save semantics are unchanged.

`src/render_worker/memory.py` exposes immutable `ProcessMemory` samples (current working set, private commit and separate lifetime peak) and `MemoryCohort` bounded sampling passes over caller-supplied PIDs. The Windows reader uses PROCESS_MEMORY_COUNTERS_EX and closes each handle; private commit is not private resident RAM. Cohorts deduplicate PIDs and invalidate totals when any member is unreadable/mismatched. Sum current working sets, never independent lifetime peaks; shared pages may be counted in multiple processes. The sampling interval is recorded using a high-resolution monotonic clock and is not an atomic OS snapshot, process-tree discovery, PID-generation proof or native admission bound. Existing single-PID peak telemetry remains available under its historical name.

`RenderProcessClient` optionally accepts a shared `ResourceLedger` and an explicit `process_reservation_bytes`. The adapter reserves before constructing a QProcess, retains the lease through logical cancellation and asynchronous retirement, and releases only on confirmed physical exit or setup failure with no surviving process. Disposal checks the QProcess identity so an old generation cannot release its replacement's lease. Factory/setup exceptions fail pending jobs without leaking the reservation. Unknown byte size refuses startup when a ledger is supplied. In process mode the App composition root now builds one App-wide ledger (`src.render_worker.admission.app_ledger`, reused by every `run()` on the same QApplication) and the pool charges every child to it: the first renderer is `required` (only the slot limit can refuse it, a byte overshoot is counted as an overcommit, because refusing would only move the same native work into the App), later children are `optional` (a refusal parks the child, reports its queued jobs as `admission_deferred`, and the pool serves them from the primary; a parked child retries only when expansion is eligible). A retiring child's lease is reactivated for its own restart, so no rival can take the slot in the exit/restart gap. Charges are pinned constants from controlled runs (`admission.py`), the byte limit comes from one OS memory reading (unknown reading means limit 0, so nothing optional ever fits), and a live OS-headroom re-check gates each expansion. A second renderer needs `PDF_EDITOR_RENDER_WORKERS=2`. Slice 2 also charges the recent-file probe (`PROBE_CHARGE`, optional: a refusal leaves history unverified, never missing) and the print helper (`PRINT_HELPER_CHARGE` 1344 MiB from the measured 300 dpi render-loop peak working set, required: a user print is never refused, the overcommit is counted and a running print keeps a second renderer from fitting). The pool keeps documents over `OPTIONAL_MAX_DOC_BYTES` (96 MiB, or of unknown size such as an unsaved snapshot) on the primary child. `JobOutcome.reason` and `count_fallback` record in-App fallbacks per reason (`metrics['fallback_reasons']`). Not charged: parent image buffers (bounded by pool credits and `MAX_IMAGE_BYTES`; the external RSS gate measures them), caches. Pool expansion eligibility is a repeatable query, never a reservation side effect.

The unintegrated `src/render_worker/resource_ledger.py` prototype is a Qt-free, single-owner-thread ledger of explicitly qualified bytes and compute slots. Opaque lease identities transfer buffer ownership without dropping or doubling their charge; buffer release is idempotent. Process leases, including zero-compute-slot metadata helpers, release bytes only on the caller's actual-exit notification, never logical cancellation or a retirement request. Unknown byte requirements refuse admission. This is reservation accounting, not a memory sampler, OS cap, estimator for native objects or completed App admission policy; the render pool uses it in process mode (see above); other runtime services do not yet.

`model.page_raster.HotPageRaster` is a Qt-free opt-in cache owned by one immutable worker document. A bounded eight-page intent history promotes repeated foreground misses; initial low/high phases share `RenderJob.foreground_intent` and do not promote each other. The coordinator additionally sets `RenderJob.promotion_allowed` only for visible high-quality work: low-resolution/prefetch and thumbnail work can reuse but never establish demand or promote. The cache retains at most one native DisplayList per worker, not a qualified byte budget. Pixel conversion and scale clamps match the Page path. Worker drop/reload clears all retained references before document close, even when a caller reuses a document key. `retain_display_lists` and `promotion_allowed` are validated optional wire booleans; retention is false by default. Actual worker `raster_path` replies provide build/hit counters; they do not count temporary lists created inside PyMuPDF's Page wrapper.

Retained-list counters include completed native image replies even when their GUI result is cancelled. Killed or failed work without a corresponding image header is unreported, not zero cost. These counters do not prove an App speedup or a native allocation bound; retained list references may also keep fonts/images alive despite native-store trimming.

The optional thumbnail native-store policy supports a validated `trim_store_interval` integer in 1..16. Default 1 preserves the existing per-thumbnail cleanup. Larger values are explicit diagnostic candidates: successful eligible thumbnails increment a document-local counter, cleanup runs at the interval, failures force cleanup, and document drop/reload resets the counter. This amortizes native cache rebuilding but bounds only the number of requests between cleanups, never native bytes or total process memory. `thumbnail_trim_interval` is a client constructor option; App defaults do not select a larger batch. Retained DisplayLists remain an independent, default-disabled policy.

Process mode creates one App-wide `src/render_worker/process_pool.py` façade shared across controllers. Unknown resource qualification retains one child; optional expansion follows `CanvasView.painted` and Controller validation of current visible high-quality pixels. This is a foundation, not completed global resource/helper admission. Central pending work and per-child unconsumed-image credits are bounded. Physical capacity remains occupied after logical cancellation; replacements use the client's 150 ms recall and asynchronous reaping. A buffered thumbnail may receive `image_revoked` and retry so another window's foreground is not stranded. Page consumers return credits after apply/discard; thumbnail consumers retain them until contiguous application/discard. Deferred replies remain addressable during reentrant delivery.

The thumbnail coordinator bounds submitted plus completed-but-unapplied images to one or two, applies only contiguous page prefixes, and clears every token/buffer on cancellation. A validated optional render policy releases the native store after thumbnails while retaining the immutable document; it is off for the single-worker control. Child document reuse requires both owner and document key. Old-generation timer callbacks never clear current pending state. Main shutdown is generation-scoped and idempotent even when `app.quit()` synchronously emits `aboutToQuit`.

Recent history normalization is lexical and never resolves filesystem targets. `PDFController.activate()` only defers its probe request to the next event-loop turn (`_refresh_recent_files(defer_probe=True)`); an open's own refresh after `add_recent_file` supersedes it, so a cold open starts one child. `controller/recent_file_probe.py` owns one App-wide, deadline-bounded QProcess running the Qt-free standard-library `utils/recent_file_worker.py` for existence checks. Controllers consume immutable path/availability results; the View distinguishes unknown from confirmed missing. Superseded batches discard results, including remaining frames buffered when a callback replaces the batch. `main.py` keeps the event loop alive on last-window close until both metadata and raster children are reaped. This metadata child is an owned helper and must be included in future App-wide process/resource admission; it is not an extra uncounted raster slot.

```text
+-------------------+         signals          +---------------------+
|       View        | -----------------------> |     Controller      |
| (Qt widgets/UI)   | <----------------------- | (flow coordination) |
+-------------------+        updates           +----------+----------+
                                                       calls |
                                                             v
                                                +------------+------------+
                                                |          Model          |
                                                | (docs, sessions, edits) |
                                                +------------+------------+
                                                             |
                                               delegates     |
                                                             v
                                                +------------+------------+
                                                |       ToolManager       |
                                                | annotation/watermark/   |
                                                | search/ocr extensions   |
                                                +-------------------------+
```

Entry wiring happens in `main.py`. CLI-open startup instantiates `PDFModel`, `PDFView`, and `PDFController` immediately; empty startup instantiates only `PDFView` until a document is requested.
Application-level logging configuration is also owned by `main.py`; importable modules only acquire named loggers and do not call `logging.basicConfig(...)` at import time. Some modules may still apply narrow logger-level adjustments for extremely noisy third-party debug channels (for example PIL PNG chunk parsing).
For empty startup (no CLI PDF paths), `main.py` shows `PDFView` first and defers backend creation. When the user requests a document (open or drop), the view queues paths and emits `sig_backend_bootstrap_requested`; `main.py` then creates model/controller, attaches/activates them, and drains queued open paths. Direct CLI-open startup keeps the synchronous attach/activate/open path.
The CLI entry point in `main.py` now has an `argparse` surface: positional PDF paths open as tabs, `--merge OUTPUT <inputs...>` runs a headless `fitz`-only merge and exits before Qt widget bootstrap, and real app launches use a per-user single-instance bridge (`QLocalServer` / `QLocalSocket`) so later invocations forward file paths into the already-running window instead of spawning duplicate editor windows. The decision is made before the window is built: `main.run` first asks `utils.single_instance.running_instance_alive()` (QtNetwork only, no Qt application object) and, with a live primary, hands off without importing QtWidgets or `view.*`; a launch that finds none creates the `QApplication`, calls `try_become_server` BEFORE importing and constructing `PDFView`, and a `main._ForwardedPaths` buffer holds hand-offs that arrive during the build and replays them in order on the first event-loop turn after the controller bootstrap is wired (`test_second_launch_hands_off_without_importing_or_building_the_view`). `_show_rejected_cli_files_dialog` creates its own `QApplication` when the hand-off runs app-less. A forwarded open never activates a tab while a modal dialog or popup is up: `PDFController.handle_forwarded_cli` (and the optimize worker's success handler, the other tab activation from outside the user's flow) queue through `_run_when_session_activation_allowed`, which runs them in arrival order once no modal is open, so a dialog started for one tab (Save As, merge, optimize, metadata, export) never resumes against a tab opened behind it (F11-1). The hand-off sender splits its budgets: `CONNECT_TIMEOUT_MS` (2 s) only decides whether a primary is alive, while `RESPONSE_TIMEOUT_MS` (60 s) is one deadline for the payload write wait plus the ack, because a live primary whose GUI thread is blocked (save, startup open loop) answers only once its event loop runs again and an aborted hand-off is never delivered (F11-2). A `False` from `waitForBytesWritten` is not by itself a failed write: on Windows it is also returned once the primary has already consumed the payload, so `_write_wait_false_is_benign` (connected with no socket error, or an ack already buffered after disconnect) lets the ack wait decide within the same 60 s budget instead of reporting a lost hand-off (D).

App identity is **CyberSagaPDF** (org `CyberSaga`): `main.py` sets the Windows AppUserModelID (`CyberSaga.CyberSagaPDF`) and the application icon (`view/icons.py:load_app_icon` → `view/resources/app_icon.ico`); `utils/preferences.py` stores QSettings under `CyberSaga/CyberSagaPDF` and migrates each known key from the legacy `pdf_editor` namespace when it is missing in the new store; `utils/single_instance.py` probes the legacy `pdf_editor_singleinstance_*` server name as a fallback so a new build still forwards into an older running instance. Optional Windows `.pdf` association is handled by `scripts/windows_file_association.ps1` (HKCU-only, snapshot/rollback, never touches the protected UserChoice). The identity strings are consolidated in the dependency-free leaf `utils/app_identity.py` (R1.2; mirrors `utils/theme_ids.py`), which `main.py`, `utils/preferences.py`, and `utils/single_instance.py` import; the `.ps1` cannot import Python, so it mirrors the leaf with a header sync-note. The IPC prefixes and the legacy QSettings org/app are compatibility values kept byte-identical — a drift silently breaks open-file forwarding to a running instance or the one-time settings migration.

## 2. Layer Responsibilities

View ->(signals)-> Controller -> Model -> ToolManager (enforced by `import-linter` in `pyproject.toml` and `test_scripts/test_layer_boundaries.py`). Detailed per-class/per-method prose was moved out of the repo (`../old/architecture_sections/ARCHITECTURE_sec02_layer_responsibilities.md`).

## 3. Runtime Flows

### 3.1 Open / Activate / Close

View emits open/switch/close intent. Controller calls model session operations. Model opens/activates/cleans session and tool hooks. Controller restores session UI state and schedules rendering/index batches.

Open intake now has three entry shapes that still converge on the same controller/model path:
- File picker: `PDFView` emits `sig_open_pdf(path)` after user selection.
- CLI startup: `main.py` attaches/activates the controller immediately, then calls `controller.open_pdf(path)` for each argv path.
- Window drag-and-drop: `PDFView` accepts local `.pdf` URLs, ignores folders/non-PDF/remote URLs, and emits `sig_open_pdf(path)` in dropped order when the controller is already active.

For empty startup, drag-and-drop must respect the backend-on-demand lifecycle. `PDFView` can receive drops before any model/controller exist, so it queues pending paths and requests backend bootstrap. `main.py` creates/attaches/activates the controller, drains that queue, and replays each path through `controller.open_pdf(path)`. This preserves one open pipeline and avoids losing early drops.

```mermaid
flowchart TD
  A["User opens via picker / CLI / drag-drop"] --> B{"Entry type"}
  B -->|Picker| C["PDFView.emit sig_open_pdf(path)"]
  B -->|CLI| D["main.py attach+activate controller"]
  B -->|Drag-drop, controller active| E["PDFView emits sig_open_pdf(path) in drop order"]
  B -->|Drag-drop, backend not ready| F["PDFView queues dropped local PDF paths"]
  F --> G["PDFView emits sig_backend_bootstrap_requested"]
  G --> H["main.py create+attach+activate controller"]
  H --> I["Drain queued paths"]
  D --> J["controller.open_pdf(path)"]
  I --> J
  C --> J
  E --> J
  J --> K["PDFModel.open_pdf(..., append=True)"]
```

Key invariants:
- Drag hover validation stays cheap on the UI thread: only local-URL and `.pdf` checks run during drag-enter / drag-move.
- File existence checks for dropped paths happen only on drop, not on hover.
- All successful opens still flow through `PDFController.open_pdf(...)`; drag-and-drop does not introduce a second open contract.

### 3.2 Edit Existing Text

View hit-tests text and opens editor with target metadata. On commit, view emits `sig_edit_text(EditTextRequest)`. Controller creates `EditTextCommand` with page snapshot. Model runs transactional edit pipeline and page index rebuild. Controller refreshes affected view scope. Commit criteria include text, position, font, and size deltas so style-only edits are persisted. Empty text commits from existing-text edit are valid delete intents: the target textbox content is redacted and not reinserted, and history remains undo/redo-safe.

Edit command failure handling is explicit:
- If model edit execution returns `TARGET_BLOCK_NOT_FOUND` or `TARGET_SPAN_NOT_FOUND`, controller surfaces targeted user feedback and does not record a history entry.
- No-op / failed edit executions must not create undoable commands.

Degrade visibility (Task 12 P0-C phase 1): after a successful command, the
controller reads the per-command `EditTextCommand.outcome`; a
`DEGRADED_COMMITTED` status with a `fallback_chain` other than the bare
legacy-engine `("legacy",)` — i.e. a real fallback FROM an attempted
higher tier, not the legacy engine's own baseline (the retired legacy engine
option produced that bare chain; since 2026-11 the consented rebuild always
records the chain its consent prompt showed, `("tier0:<reason>", "legacy")`) — surfaces one user-visible
notice (`_notify_degraded_commit` → `view.notify_degraded_commit`, warning
toast) whose body is the `fallback_chain` reason codes only — never
document text, filenames, or paths. `_is_notifiable_degrade` is the single
gate for this distinction; any new consumer of `DEGRADED_COMMITTED` must
make the same check rather than keying on status alone. The view's
mode-switch success toast is suppressed for that edit via the
controller-owned pull-and-clear flag `consume_last_edit_degraded()`, reset
at the entry of every commit-producing controller method — `edit_text`,
`add_textbox`, `move_text_across_pages` — so a stale flag from one
interaction can never mute a later, unrelated commit's success toast; the
cross-page move's source-text deletion (a real tiered-commit attempt that
can itself degrade) gets the same one-notice treatment by reading
`model.last_commit_outcome` after the deletion. Redo intentionally does
NOT re-fire the notice (the edit was already disclosed once at first
commit). Strict-mode rejections and lossless tier commits emit no degrade
notice. The semantic fidelity gate (`test_scripts/semantic_fidelity_gate.py`)
is an acceptance-only harness — production layers must not import it; its
`style_override_requested` flag silences only font-identity/size checks,
never color or baseline (the app's sole override producer never requests
either).

Pre-commit consent (Task 12 P0-C phase 2; **opt-in since Task 16 T16-3** —
`TextCommitSettings.confirm_degrade`, default off, see § text_commit below
for why): when enabled, before the notice above can ever fire, the user gets
a chance to decline the mutation that would produce it.
`model.edit_text()` accepts a Qt-free `confirm_fallback:
Callable[[tuple[str, ...]], bool] | None` parameter; when a tiered,
non-strict attempt genuinely falls back (the same chain-shape check as the
degrade notice, `is_real_fallback_commit` in `model.text_commit.dto`,
shared by both so the two decisions can never drift apart), it is invoked
synchronously with the pending `fallback_chain`, at the exact point the
code already falls through to the legacy engine — before any mutation, since
both a prepare-stage rejection and a commit-stage failure are zero-mutation
on the live document by construction. A decline returns
`EditTextResult.FALLBACK_DECLINED` with zero mutation and no undo entry; a
confirm proceeds exactly as Phase 1 already did. `confirm_fallback=None`
means "proceed without asking" — every existing caller of `model.edit_text()`
is unaffected unless the Controller explicitly opts in.
`PDFController._confirm_legacy_fallback` supplies the real callback
(`view.message_boxes.confirm_degraded_fallback`, a blocking
`QMessageBox.question`, default No) — reached through
`PDFController._fallback_consent_callback()`, which returns `None` unless
`confirm_degrade` is set — wired into both `controller.edit_text()`
(via `EditTextCommand`) and `move_text_across_pages()`'s direct source-deletion
call — the destination `add_textbox` never itself needs consent, so a
decline during the source deletion naturally happens before the destination
insert is ever reached; this is the entire cross-page-move atomicity
mechanism, not a separate compound preflight. `EditTextCommand` tracks
`_fallback_ever_confirmed`, set only when the just-completed `execute()`'s
outcome was a REAL fallback (via the same shared `is_real_fallback_commit`
check, not bare `EditTextResult.SUCCESS` — a clean Tier 0/1 win must not
silently arm a bypass for some later re-execution of the same command that
genuinely needs one); every `execute()` call after that passes
`confirm_fallback=None`, so redo never re-prompts. A Controller-side
preflight-then-commit design was considered and rejected before any code was
written (see `plans/archive/2026-08-12-task12-engine-hardening.md` §8): it cannot
detect a commit-stage-only failure in time to pause before it, since that
information does not exist until `engine.commit()` actually runs, and
running it during a preflight is unsafe on the success branch.

Glyph-loss acknowledgement (F11-UNI-1, owner decision C): the consent
callback's return value may be a `model.edit_requests.RebuildConsent`
(truthy) carrying `acknowledged_glyph_loss`. While it asks, `edit_text`
exposes the untouched glyphs the rebuild cannot keep as
`PDFModel.pending_rebuild_glyph_loss` (a tuple of `UnkeepableGlyph`, `()`
at every other time). `PDFController._confirm_legacy_fallback` reads it,
adds one Traditional Chinese line to the dialog (`_glyph_loss_line`: how many
symbols in this line cannot be kept and will change or disappear; counts
only, never code points or text) and, on Yes, returns
`RebuildConsent(acknowledged_glyph_loss=<that report>)` -- the only producer.
The model passes the acknowledgement to `_verify_rebuild_edit` only when it
equals the report exactly (tuple equality); a bare `True` (every older
callback, test stubs, the cross-page move's pre-given consent) acknowledges
nothing, so such a rebuild keeps rolling back.

Toast correctness (Task 12 P0-C phase 2, post-review): the View's
mode-switch success toast ("文字已儲存") previously gated only on
`TextEditFinalizeResult.outcome == TextEditOutcome.COMMITTED`, which the
finalize path sets whenever the commit signal emits without raising —
never a read of what the Controller's slot actually did. A
`FALLBACK_DECLINED` decline is zero-mutation by design, so showing success
for it would directly contradict the consent flow (the same gap
pre-existed, lower-stakes, for `REJECTED_STRICT`/`TARGET_BLOCK_NOT_FOUND`).
`PDFController.consume_last_edit_result()` — a pull-and-clear API mirroring
`consume_last_edit_degraded()` — reports the actual `EditTextResult` of the
last commit-producing operation (`edit_text`, `move_text_across_pages`,
`add_textbox`, each resetting it at their own true entry); `set_mode()`
pulls this first and only evaluates the degrade-suppression flag when it is
exactly `EditTextResult.SUCCESS` — `None` (nothing happened, or an
API-less mock/controller) is treated as "not SUCCESS", never as "assume
success". `EditTextResult` is re-exported View-side through
`view.text_editing` (a pure-Enum DTO import from `model.edit_commands`,
allowlisted in `pyproject.toml`'s `view-no-model` contract alongside the
existing `EditTextRequest`/`MoveTextRequest` DTOs).

Cross-page moves use a separate typed flow. When an inline edit changes page, the view emits `sig_move_text_across_pages(MoveTextRequest)`. Controller resolves the source span, captures a document snapshot, deletes the source text, inserts the destination textbox, and records a single `SnapshotCommand` only if the full move succeeds. Failure restores the document from the pre-move snapshot and refreshes both affected pages.

### 3.3 Add New Textbox

View computes visual insertion rect and opens add editor. On commit, view emits `sig_add_textbox(int page, object rect, str text, str font, float size, tuple color, object session_id)` (seven arguments; `size` is a `float` since part 5 — `Signal(int)` truncated 10.5 to 10 — and `session_id` binds the box to the document session it was opened in, so the Controller refuses it for any other session). Controller captures strict page snapshot and executes `AddTextboxCommand`. Model maps visual-to-unrotated geometry, clamps bounds, inserts page text, and rebuilds page index. Controller refreshes page render so new text is immediately editable through existing edit flow.

### 3.4 App-Owned Object Manipulation (F1 v1)

Object manipulation is intentionally narrower than generic page-content editing. V1 only supports app-owned objects:

- new textboxes created after the F1 work landed
- rectangle annotations created by this app

The boundary stays MVC-clean:

- view owns selection visuals, drag gestures, and rotate-handle affordances
- controller owns typed object requests and snapshot command recording
- model owns object discovery and object mutation

Textbox identity is persisted through a hidden companion annotation marker rather than unstable text span identity. Rectangle annotations carry app-owned metadata directly on the annotation. Undo/redo is snapshot-backed in v1 to keep the object path safe while the supported object set is still small.

### 3.4 Undo / Redo

Controller invokes command manager undo/redo with `on_published` (its one success routine) and `on_yield` (the pump). Commands restore page/doc snapshots according to command type; the manager calls `on_published` once after a successful step, and the controller keeps no success branch of its own (one refresh, one intent advance per step). A `VectorDeleteCommand` (B7 drafts 6a, D34) is never restored by its own `undo()`/`execute()` (they raise): the manager hands it to `history_executor` (`PDFModel._step_verified_history`, model/vector_paths/history.py), which opens the stored boundary as a private candidate, puts back its exactness sidecar (indirect `/Length`, trailer, xref length), verifies it against the packed digest table taken at delete time, prepares the history move privately (`CommandManager.prepare_step`, a hand-written stack move that never calls the command), and publishes through the same swap as delete (`_publish_candidate`: admission, plain assignments, guarded after-swap duties). A failure before the swap is a typed `HistoryStepRefused` (toast; the step stays, nothing changed, OA-20261208-01 = A). Undo/Redo keys deferred during a pumped step are dropped by `controller/history_key_filter.py` (window-system timestamp at or before the step's end); a held key keeps undoing. Controller then refreshes the minimal required UI scope and tooltip descriptions. `SnapshotCommand.is_structural` means page count or order changed; `SnapshotCommand.changes_page_geometry` (a superset: the structural types plus `rotate_pages` and `straighten_pages`) means undo/redo can change a page's size. `PDFController._command_changes_page_layout` reads both: when either holds, undo/redo drop the per-session page-size cache and rebuild the continuous scene from the live sizes, as the forward op does; otherwise only the affected page is re-rendered (`show_page`). The cache (`_session_page_sizes`) is validated by page count only, so every op that changes a page's size must drop it at the mutation (F17-COH-1; AST guard `test_04j_every_page_size_changing_op_is_a_page_geometry_command`).

Undo/redo enablement is split between document history and the active inline editor:
- Global document actions reflect `CommandManager.can_undo()` / `can_redo()`.
- While an inline text editor is active, toolbar actions temporarily reflect the editor document's own undo/redo availability.

### 3.5 Export Pages

View opens `ExportPagesDialog` and collects all export arguments in one pass:
- pages (`當前頁` or parsed `指定頁面`)
- output type (`PDF` or image)
- dpi (`72`..`2400`)
- image format (`jpg` / `png` / `tiff`)

View emits `sig_export_pages(pages, path, as_image, dpi, image_format)`. Controller passes through to model `export_pages(...)`.

Model behavior:
- Image export renders by `scale = dpi / 72.0`.
- `jpg/png` use `fitz.Pixmap.save(...)`.
- `tiff` uses Pillow-backed `fitz.Pixmap.pil_save(..., format="TIFF")` because TIFF is not supported by plain `Pixmap.save`.
- Multi-page image export uses page-number suffix naming (`*_p{page_num}`).

### 3.6 Fullscreen Viewing

Entry can be triggered from any mode (`F5` or the top-right `全螢幕` button). The controller cancels active edits/partial gestures, clears transient selection/search UI state, forces `browse`, and captures a per-tab pre-fullscreen snapshot (page, scale, scroll anchor). The view enters native fullscreen and hides chrome; it computes a contain-fit scale for the active page and re-centers on resize. Exit restores the normal window chrome and per-tab pre-fullscreen layout, keeping the current tab active.

### 3.7 Optimize PDF Copy

Optimize-copy is an explicit new-file workflow from the `檔案` tab. It must not mutate the active live document while preparing the optimized output.

```text
[active session doc]
      |
      v
[in-memory snapshot bytes]
      |
      v
[disposable working doc]
      |
      +--> [audit xref/resource usage] -> [report dialog]
      |
      `--> [tool save prep]
              |
              v
      [image/font/metadata/cleanup passes]
              |
              v
      [full save to output path]
              |
              v
      [open optimized copy as new tab]
```

Contracts:
- Controller owns the dialog / save-path flow and opens the output as a new tab.
- Model owns the disposable working-document boundary, audit report generation, and optimization save pipeline.
- Optimizer internals are implemented in `model/pdf_optimizer.py`; `PDFModel` exposes a stable facade and delegates.
- Optimize honours the user's garbage level (2026-11-11 owner decision): `PdfOptimizeOptions.garbage_level` 1..4 reaches `fast_save_kwargs` as `garbage` (`clamp_garbage_level`; 0 is never offered and is clamped to 1 because it leaves deleted content in the file). A latched snapshot saves at `max(chosen, SECURE_SAVE_GARBAGE_LEVEL)`. Presets: 快速 1, 平衡 3, 極致壓縮 4. `OptimizePdfDialog.garbage_slider` (1-4, captions with measured costs) carries the level to the controller inside the `PdfOptimizeOptions` DTO. `PDFModel.save_garbage_level` (plain int) feeds the Ctrl+S confirmation hint; the view never imports the constant.
- Object-ops internals (app-object/native-image manipulation) live in `model/pdf_object_ops.py` (R3.4) as free functions `def fn(model: PDFModel, ...)`, same pattern as the optimizer. `PDFModel` keeps 1-line delegating wrappers for the public verbs (`add_image_object`, `add_textbox`, `get_object_info_at_point`, `move_object`, `rotate_object`, `delete_object`, `resize_object`); the private helpers (native-image invocation find/rewrite/remove, app-object payload/annot helpers, object markers, `_insert_textbox_visual_content`, `_redact_and_restore_textbox_region`) moved fully (no external callers). Every redaction that rewrites page content under annotations (`_redact_and_restore_textbox_region`, the legacy rebuild `_apply_redact_insert_body`, `_push_down_overlapping_text`) brackets `apply_redactions` with `AnnotationTool._save_overlapping_annots` / `_restore_annots`: the restore re-creates only annotations the redaction removed (by xref; PyMuPDF 1.27 removes only FreeText) and moves survivors in place by the entry's `offset` (F11-ANN-1). Annotation geometry read or written by that bracket (a link's raw `/Rect`, each snapshot entry's rect, the `_translate_annot` move vector) goes through `pdf_content_ops.page_user_space_matrix` (`AnnotationTool._user_to_page_matrix`), never `page.transformation_matrix` or `Annot.rect`, which drop the CropBox origin / `/UserUnit` on a `/Rotate` page (F15-G2-ANNOT). An app textbox's move/rotate/delete goes through `_erase_textbox_drawing` (F13-VF-2b): it empties the box's own htmlbox Form XObject (`_empty_textbox_form`, accepted only when the page content loses exactly the stored text's characters and no other page or form invokes it), and only when no form qualifies falls back to `_redact_and_restore_textbox_region`, which refuses when the rect holds page text the box does not own; that fallback receives the marker's visual rect and derotates it once (`_visual_rect_to_unrotated_rect`, as the insert does) before the snapshot and `add_redact_annot`, both of which are unrotated-space (F14-MM-1). `_remove_native_image_invocation` drops an image's `q..Q` block only when it paints nothing else, otherwise the `Do` alone. An app object's hit `bbox` is its payload rect (`_app_object_true_rect`), never the marker's `annot.rect`, which PyMuPDF inflates by the `/RD` inset (F14-MM-2). Image geometry has two spaces and `pdf_object_ops` is the boundary between them (F14-MM-1b): `discover_native_image_invocations`, the `cm` writers, `insert_image`, an image marker's payload `rect` and its `/Rect` are UNROTATED page space; the hit point, `ObjectHitInfo.bbox` (native and app images alike), `visual_rect` and every move/resize destination are VISUAL. `ObjectHitInfo.rotation` for images is the stored raw-cm angle (an upright image on a `/Rotate 90` page reports 90, as a textbox does). The free functions reach controller-undo-free: they never call `_capture_*`/`_restore_*` (undo is the controller's snapshot boundary), mutate `pending_edits`/`edit_count` in the original order after `doc.update_stream`, and do no `.save`/`.tobytes` on the live doc (the encryption AST guard scans `model/`). The OCR methods (`apply_ocr_spans`/`_pick_ocr_font`) and the HTML converters (`_convert_text_to_html`/`_build_multi_style_html`) stay on `PDFModel`.
- Edit-text / redaction engine lives in `model/pdf_text_edit.py` (R3.5, the LAST and highest-risk model seam) as free functions `def fn(model: PDFModel, ...)`, same pattern as the optimizer and object-ops. Nine methods moved as a contiguous run: `_has_complex_script`, `_push_down_overlapping_text`, `_replay_protected_spans`, `_validate_protected_spans`, `_resolve_edit_target`, `_apply_redact_insert` (moved whole), `_verify_rebuild_edit`, `_resolve_effective_target_mode`, and `edit_text`. The module-level `_EditTextResolveResult` dataclass and `_classify_insert_path` (the view/model shared insert-path classifier) moved with the cluster and are **re-exported from `pdf_model`** so existing `from model.pdf_model import ...` imports keep working. `PDFModel` keeps 1-line delegating wrappers for **all nine** (not just `edit_text`) because the test net pokes the privates directly; the inter-method calls inside the module go through `model.` (i.e. through those wrappers) rather than as local free-calls, preserving exact bound-method / monkeypatch dispatch (e.g. `_push_down_overlapping_text` is monkeypatched in tests). **STAY on `PDFModel`** (cross-cutting consumers reach them, moved code calls via `model.`): `_resolve_font_for_push` (called by the staying `_resolve_add_text_font`), `_needs_cjk_font` (also `pdf_object_ops` + monkeypatched), `_convert_text_to_html`/`_build_insert_css`/`_build_multi_style_html` (controller + view preview), `_maybe_garbage_collect` (encryption-preserving `_roundtrip_live_doc`), `_reauthenticate_if_needed`. The no-jump pixel-parity gate is required green before and after this seam.
- Object-selection interaction lives in `view/object_selection.py` (R3.6, the first view seam) as `ObjectSelectionManager`, a plain helper holding `self._view` (a back-reference to the PDFView), mirroring `TextEditManager` in `view/text_editing.py`. The 20 object selection / drag / resize / free-rotation verbs (+3 since D-OBJ-FRAME: `_emit_object_op`, `_emit_object_op_and_rebase`, `note_object_op_refused`) (`_clear_object_selection`, `_select_object`, `_rebase_object_selection_to_bboxes`, `_apply_object_selection_rotation`, `_update_object_selection_visuals`, the handle hit-tests, `_delete_selected_object`, `_commit_free_rotation`, the rotation verbs, `_add_object_rotation_actions`, `_show_object_rotation_menu`, `_resolve_object_info_for_context_menu_pos`) plus the pure `absolute_rotation_from_drag` helper moved here; every move / resize / rotate request is emitted through `_emit_object_op`, and `PDFController` reports a refused object back with `PDFView.note_object_op_refused(ids)` (valid only during that synchronous emit), so the selection frame follows only the accepted ids (D-OBJ-FRAME); `absolute_rotation_from_drag` is re-exported from `pdf_view` for back-compat. The manager reads/writes view state and emits Qt Signals through `self._view` (Signals stay class attributes on PDFView). `PDFView` keeps 1-line delegating wrappers for all 23 verbs (`_next_right_angle_rotation`'s wrapper is a `@staticmethod`) plus an `_ensure_object_selection_manager()` lazy accessor. Scope note: this seam moved the methods only — the ~26 interaction-state attrs (`_selected_object_*`, `_object_drag_*`, `_object_rotate_*`, `_object_resize_*`) and the three mouse handlers (`_mouse_press/move/release`) remain on PDFView for now; migrating that state and introducing a `handle_press/move/release` facade is coupled to the mouse-handler refactor and lands with R3.8.
- Browse-mode text selection lives in `view/text_selection.py` (R3.7, the second view seam) as `TextSelectionManager`, the same `self._view`-holding helper pattern. The 12 text-selection / highlight / copy verbs moved here: `_selected_text_has_context`, `_start_text_selection`, `_update_text_selection`, `_finalize_text_selection`, `_selection_doc_rect_to_scene`, `_clear_text_selection_extra_rects`, `_render_text_selection_line_rects`, `_clear_text_selection`, `_resolve_text_info_for_doc_rect`, `_resolve_text_info_for_context_menu_pos`, `_select_all_text_on_current_page`, `_copy_selected_text_to_clipboard`. There are no Qt signals (selection is local; copy uses `QApplication.clipboard()`). PDFView keeps 1-line delegating wrappers for all 12 plus an `_ensure_text_selection_manager()` lazy accessor — wrappers are mandatory because external callers exist (the controller calls `view._clear_text_selection()`; Ctrl+A/Ctrl+C `QAction.triggered` bind `_select_all_text_on_current_page`/`_copy_selected_text_to_clipboard`; the context menu calls the resolver/predicate). `_sync_text_property_panel_state` STAYS on PDFView (cross-cutting — called by both text methods and non-text code), reached via `self._view`. Scope note: as in R3.6, only the methods moved — the ~17 selection-state attrs (`_text_selection_*`, `_selected_text_*`) and the three mouse handlers stay on PDFView for now and migrate with R3.8. Known follow-up: the rect/extra-rect cleanup uses `if item.scene():` rather than `shiboken6.isValid()` (as ObjectSelectionManager does); hardening is deferred to keep this a verbatim no-op move.
- R3.8a (state migration) completed the manager ownership: the 43 object/text interaction-state attrs now live in `ObjectSelectionManager`/`TextSelectionManager` `__init__` (real storage), and `PDFView` exposes get/set `@property` forwarders for all 43 that proxy to the managers via the `_ensure_*_manager()` lazy accessors (so the mouse handlers, context menu, property panel, and `PDFView.__new__()` test doubles keep working unchanged). The managers are now the single source of truth for their interaction state. R3.8b — refactoring the three mouse handlers (`_mouse_press/move/release`) into a per-mode dispatcher that delegates branch bodies to `manager.handle_press/move/release` and drops the forwarders — is **deferred**: the pixel-parity/model gate structurally cannot validate Qt event-routing (accept/ignore propagation, autopan timers, drag thresholds, mode-priority on overlapping hits), so it requires dedicated `pytest-qt` interaction tests and/or manual QA. Full context, branch boundaries, the Strangler-Fig procedure, and Codex's 10 landmines are recorded in `plans/refactor-R3-god-module-decomposition.md` (R3.8b section).
- Save-option normalization runs at model boundary before `fitz.Document.save(...)` so invalid flag combinations (for example `linearize + use_object_streams`) are resolved before persistence.
- Post-save packaging (linearize / object streams) is pikepdf-only: PyMuPDF 1.24+ removed `linear=1`. `PDFModel.optimize_capabilities()` (static, delegates to `pdf_optimizer.optimize_capabilities()`) probes the runtime; the controller passes the dict to `OptimizePdfDialog(capabilities=...)`, which disables + unchecks the gated checkboxes before applying any preset. If packaging is still requested without pikepdf, the model fails fast with `PdfOptimizeError` (a `RuntimeError` subclass carrying the complete user-facing message — callers must not re-wrap it).
- The active session document remains the source of truth and is not rewritten by the optimizer path.
- **Encryption preservation (R5.5; hardened R5-02/03/04 + Codex 2026-06-21).** The optimize-copy working doc is rebuilt from the *decrypted* live-doc bytes (`build_working_doc_for_optimized_copy` → `tobytes` for the encrypted/`needs_pass` source), so the optimized output would otherwise ship unprotected. The job is **bound to its source session at dispatch**: `OptimizePdfCopyRequest.session_id` is captured on the GUI thread and threaded to `save_optimized_copy(session_id=...)`; every document read resolves `_session_doc(model, session_id)` (the session's own handle), never the active `model.doc`, so a tab switch during the background job cannot mix documents (R5-03). Encryption is decided from an immutable `EncryptionDescriptor` (`_capture_encryption_descriptor`) snapshotted up front: session id, password, method, permissions, and `DocumentSession.auth_level` (2=user/4=owner/6=both/None). `reapply_source_encryption(enc, src, dst)` **preserves the auth role** (R5-02) — a user credential stays `user_pw` with a random `owner_pw` (no promotion to owner); owner/both retain the credential; owner-only blank-user sources (detected via encryption metadata, not just `needs_pass`) re-lock with a random `owner_pw` + blank `user_pw` + the restricted permissions, never shipping unprotected. The install is **fail-closed** (R5-04): plaintext is written to a temp, encrypted into a destination-*sibling* staging file, then atomic `os.replace` only on success — `new_path` never holds the transient plaintext for an encrypted source — and every staging path is cleaned in `finally`. All saves target reopened output handles, never `model.doc`, so the R2.2 encryption AST guard does not flag them.

Audit report semantics:
- `build_pdf_audit_report(...)` derives category usage by collecting unique referenced xrefs from each page:
  - `圖片`: unique xrefs from `page.get_images(full=True)`
  - `字體`: unique xrefs from `page.get_fonts(full=True)`
  - `內容串流`: unique xrefs from `page.get_contents()`
- `數量` is unique-object count per category (not draw-call or visual-occurrence count).
- `文件開銷` and `其他/未分類` are byte-bucket rows; their `數量` is a presence marker (`1` or `0`) instead of a true xref count.

## 4. Coordinate and Rotation Strategy

Add-text insertion uses visual coordinates from the current view. Model converts visual rectangle corners through derotation mapping into unrotated page space, clamps against unrotated page bounds (`cropbox`/`mediabox` fallback), and inserts with rotation-aware parameters. This keeps placement stable at the visual click location for page rotation `0/90/180/270`.

**Two spaces, one boundary (2026-08-29).** PyMuPDF reports `page.rect` / `get_pixmap()` in *displayed* space but `get_text("dict"/"rawdict")`, `get_drawings`, annotation `/Rect` and the `insert_*` APIs in *unrotated* page space; they coincide only at `/Rotate 0`. The rule: the View and the controller facade speak displayed space exclusively; the model's text index (`TextBlockManager`, `EditableSpan`/`TextBlock`/`EditableParagraph`), reopen anchors, resolve pipeline, legacy insert and text-commit engine stay unrotated; conversion happens once, at the model's public surface, through `model/geometry.py` (`visual_to_unrotated_point/rect`, `unrotated_to_visual_point/rect`, `visual_text_rotation`). Concretely: `PDFModel.get_text_info_at_point`, `get_char_context_at_point`, `get_chars_in_run`, `get_text_selection_snapshot` (+`_bounds`, `get_text_in_rect`), `get_text_selection_snapshot_from_run`, `get_text_selection_lines` convert points in and rects out (index-internal callers use the `_..._unrotated` bodies); `get_text_targets` / `get_text_blocks` return displayed-space *copies* for the outline drawer; `TextHit.rotation` is the on-screen glyph rotation `(text_direction + page.rotation) % 360`; `pdf_text_edit.edit_text` and `derive_tier0_preview_target` derotate incoming `rect`/`new_rect` at entry, and the legacy insert/verify/re-insert helpers take `unrotated_page_rect(page)` as their bounds (a clamp's bounds must live in the space of the rects it clamps — `page.rect` is displayed space). The inline editor's `rotation` therefore always means on-screen rotation, so rotated text on an unrotated page and unrotated text on a rotated page share one proxy/preview path (plan-preview rasters and the frozen first frame are displayed-space grabs counter-rotated into the proxy frame through the single `PROXY_COUNTER_ROTATION` table in `view/text_editing.py`). Session style comparisons (`build_style_overrides(font_key=)`) normalise both the raw source font and the combo's UI alias through `_font_alias` before comparing. Pinned by `test_text_geometry_page_rotation.py` (model, pixmap-ink oracle) and `test_text_edit_rotated_page_gui.py` (offscreen MVC).

## 5. Tool Extension Architecture

Built-in tools are statically registered in `ToolManager` and accessed via `model.tools.<tool>.*`.

Current registration order:
1. Annotation
2. Watermark
3. Search
4. OCR

Tool lifecycle hooks cover session open/close/saved behavior, unsaved-change checks, overlay rendering, and save-time transformations. The watermark tool's `prepare_doc_for_save` bakes its list into a save clone AND stores it in the `__pdf_editor_watermarks` attachment; its `on_session_open` restores the list and removes the marked baked copy from the live document, so the live document never holds the tool's own ink (same state as after an in-session save, M9-2; F17-COH-2).

Watermark changes are history steps of their own (`model/watermark_history.py`). A document snapshot holds no watermark, only the page ids the list is keyed by, so `record_change` runs the tool's mutator and records a `WatermarkCommand` with the list alone (`WatermarkTool.capture_list_state` / `restore_list_state`), all or nothing. Undo and redo swap the live list with the stored one, so page ids a merge added to an entry in between are not lost. For a recorded change the history, not the tool's modified flag, says whether the session is unsaved. The controller goes through `_change_watermarks`; a direct call of a mutator stays outside the history and sets the flag.

Page-structure hooks (F17-COH-3 / F17-COH-4). A tool's per-page state names pages by number, which a delete, move, insert or merge renumbers, so `ToolExtension` has three more hooks and `ToolManager` fans them out: `on_pages_restructured(session_id, origins, old_count)` (`origins[j]` = the 1-based previous page that new page `j + 1` is, `None` for a new page; a page may repeat or be missing), `capture_page_state` / `restore_page_state` (immutable page-bound state that rides in `DocSnapshot.page_state`, so undo, redo and a failed op's rollback bring it back with the bytes) and `prepare_derived_document(session_id, doc, origins)` (the persisted effect for a PDF built from the session's pages). `PDFModel._pages_restructured` is the single chokepoint every page-list change calls (`delete_pages`, `move_page`, `insert_blank_page`, `insert_pages_from_file`, and the merge into the current document through `replace_active_document_from_snapshot(page_origins=...)`); it also moves the page-indexed bookkeeping (`pending_edits`, `fidelity_protected_pages`). The watermark tool keeps an id per live page and the ids each watermark covers, and derives the stored `pages` list from them; a watermark whose pages are all gone is hidden and returns with undo. `PDFModel._prepare_derived_document` is the single call of every writer of a PDF built from the session's pages (`export_pages`, `compose_merged_document`; not the merge into the current document, whose result stays unbaked). Both are guarded by source scans (`test_multi_tab_plan.py::test_04l` / `test_04m`, `test_merge_composition.py::test_every_caller_of_save_external_document_runs_the_session_bake`).

### 5.1 OCR Tool (Surya)

The OCR tool (`model/tools/ocr_tool.py`) uses Surya (`surya-ocr`) as its recognition backend. Pipeline:

1. `OcrTool.availability()` returns an `OcrAvailability` record, gating the view's toolbar action before any Surya import; install hint `pip install surya-ocr` is surfaced in the tooltip when missing.
2. `OcrTool.ocr_pages(pages, languages, *, device, on_progress, doc)` renders the PDF page in RGB with annotations hidden. Recognition and source proofs share the raster helper, which clamps `OCR_RENDER_SCALE = 2.0` for large pages. The worker converts the raster to PIL, runs Surya's lazy predictors, and maps each bounding box back to visual page coordinates using the actual raster scale and origin.
3. Device resolution is explicit and user-controllable: `OcrRequest.device` is `auto | cuda | cpu | mps`. `_resolve_torch_device("auto")` probes `torch.cuda.is_available()` then MPS and falls back to CPU when torch is missing; explicit `cuda`/`mps` selections are validated via `_is_device_available(...)` and raise a clear error when unavailable. The default is persisted in `utils.preferences.UserPreferences` under `ocr/device`, seeded into the `OcrDialog` device combo ("自動 (優先使用 GPU)"), and the dialog disables/clamps unavailable choices back to `auto`.
4. Results are committed per page into the PDF via `PDFModel.apply_ocr_spans(page_num, spans)`, which picks a built-in CJK-aware font ("japan"/"korea"/"china-t"/"helv") and calls `insert_text_page_space(page, ..., render_mode=3, rotate=page_rotation)` so the text is invisible but searchable/selectable. After all spans are placed, `block_manager.rebuild_page(page_idx)` rebuilds the page text index once and the edit is appended to `pending_edits`.
5. To avoid VRAM accumulation across runs on small GPUs, `ocr_pages` drops the Surya adapter reference and calls `torch.cuda.empty_cache()` (or `torch.mps.empty_cache()` when available) after completion.

Threading: OCR runs on a `QThread` driven by `_OcrWorker` (`controller/pdf_controller.py`). The worker emits `progress`, `page_done`, `failed`, `finished` via a `_OcrBridge` parented on the GUI thread. Writes (`apply_ocr_spans`) always happen on the GUI thread via `page_done`, so Surya I/O never touches Qt objects directly. Per-page commit makes cancel safe — cancellation before a page finishes just drops that page's not-yet-returned spans. Phase 3 now snapshots the source PDF on the GUI thread before OCR starts. `_OcrWorker` receives the snapshot bytes, `OcrTool.ocr_pages(..., doc=...)` can render from that override without touching the live document, and the controller drops stale signals two ways: every worker signal carries a generation token (`cancel_ocr` bumps `_ocr_gen`, handlers ignore mismatches — mirroring the search worker), and `page_done` is additionally dropped when the active session id no longer matches the `_ocr_session_id` captured at start.

View entry: `PDFView.ocr_action` (menu/toolbar under 轉換) launches `view/dialogs/ocr.py::OcrDialog` (page scope + languages + device) and emits `sig_start_ocr(OcrRequest)`. Controller `activate()` calls `_refresh_ocr_availability()` to reflect Surya install state in the action tooltip and enabled flag. Device availability is injected, not imported: `PDFView._ocr_pages()` constructs `OcrDialog(..., device_available=self._ocr_device_available)`, and `_ocr_device_available` forwards to `self.controller.is_device_available(device)` (falling back to `True` if no controller is wired) — this keeps `view/dialogs/ocr.py` free of a direct `model.tools.ocr_tool` import (PR-9).

The model derives OCR source proofs from the worker snapshot. Each proof includes page identity and geometry and hashes the RGB samples, raster dimensions, and pixel-to-page mapping. Direct and deferred submissions both re-render to validate the proof. An edit to another page can therefore leave a result usable. The OCR coordinator requires a source proof. Model callers supplying spans without a recognition proof retain the arrival-time geometry check.

`PDFModel` owns the FIFO for incoming results. The controller supplies a publication callback to `write_transaction` to refresh the vector edit after history and index publication. The lease then releases and the model drains OCR in order. It acknowledges a head after the write or a definitive stale decision, before invoking the OCR hook. A failed proof or write leaves that entry and its successors queued. The write copies an indirect `/Contents` array locally before appending OCR. A failed write restores the original contents and invalidates the page's text index for lazy rebuilding.

### 5.2 Search Tool (async worker, Phase 4.2)

`SearchTool` (`model/tools/search_tool.py`) exposes `search_page(page_num, query) -> list[tuple[int, str, rect]]` — a bounds-checked single-page search (out-of-range pages and missing documents return `[]` instead of raising) sharing the exact hit-tuple shape `(page_num, context, rect)` with the legacy full-document `search_text` (which now simply iterates `search_page`). `context` is a one-line snippet of whole words from the hit's own text line, at most 80 characters around the match with `…` where it is cut, read from the text page the search itself built (`visible_search_contexts`); the view shows it as it is.

Threading mirrors the OCR pattern: `PDFController.search_text(query)` cancels any previous search, then runs `_SearchWorker` (`controller/search_coordinator.py`) on a `QThread`, calling `search_page` per page, pausing `PAGE_YIELD_SECONDS` after each (PyMuPDF holds the GIL for a whole call; see PITFALLS), and emitting `hits_found`/`failed`/`finished` through `_SearchBridge` (parented on the GUI thread, wired in `activate()`). Two deliberate deviations from the OCR lifecycle:

- **Generation token in every worker signal** (`_search_gen`): searches are cancel-and-restart (typing a new query), and queued cross-thread emissions already posted to the GUI event queue are still delivered after a disconnect — the gen guard in the controller handlers drops them.
- **Controller refs are released on `thread.finished`** (`_release_search_thread`, identity-checked), never on `worker.finished` — dropping the Python `QThread` wrapper while the thread still runs lets GC destroy the C++ object and hard-crash the process.

Hits accumulate incrementally in `_search_accumulated_hits` and each per-page batch is added with `view.append_search_results(hits)`; on finish the view gets the full list once (`display_search_results`) and the controller persists `search_state = {"query", "results", "index": -1}` into the session UI state, preserving per-tab restore and next/prev navigation. `_cancel_search()` (cancel flag + `thread.quit()` + bounded `wait(2000)`) runs at the top of every document-mutating controller method (delete/rotate/straighten/insert ×2/merge/undo/redo) and at session-lifecycle boundaries (tab switch, tab close, new open), because a live fitz document is not safe for concurrent read-during-mutation.

## 6. Printing Subsystem

Printing is implemented under `src/printing/*` (dialog, dispatcher, layout, selection, renderer, platform drivers). Controller entry is `PDFController.print_document()`.
View-only color profile switching is session-scoped: `SessionUIState.color_profile` (`"srgb" | "gray" | "cmyk"`) is read by the controller and threaded into the on-screen render stack (page pixmaps, thumbnails, snapshots) via the PyMuPDF `colorspace` argument. The print raster path also carries the same intent through `PrintJobOptions.extra_options["render_colorspace"]`, so the Windows helper subprocess renders/prints using the selected colorspace without mutating the source PDF or loading ICC profiles.
The unified print dialog also exposes native printer properties through driver-dispatched calls (`PrintDispatcher.open_printer_properties(...)`), enabling OS/vendor preference dialogs from the same workflow. The dialog caches the latest returned printer preferences and tracks only user-touched hardware fields in-app. Effective print options are built with two ownership rules: `paper_size` and `orientation` are app-owned and default to `auto`, so native printer preferences must not overwrite them; `duplex` and `color_mode` still inherit native defaults until the user changes them in-app. On Windows, preference collection merges printer DEVMODE data from `GetPrinter(..., 2/8/9)` so per-user defaults from native `屬性` can sync back into the app UI even when a driver exposes some values only through user-specific defaults. When the native properties dialog is canceled, the driver returns `None` and the unified dialog preserves both current UI values and touched-state instead of resyncing from printer defaults.
Tray and other non-UI driver preferences remain pass-through system defaults because dialog output keeps `paper_tray="auto"`. The app no longer renders a tray/system-properties section in the dialog UI. On Windows, properties chosen in `屬性` are applied **job-scoped, not persisted**: the captured DEVMODE is carried with the job (base64 under `extra_options["devmode_buffer"]`, which keeps it JSON-safe across the helper-subprocess `job.json` boundary) and applied for that print only by briefly writing the per-user default (`SetPrinter` level 9) and restoring the previous default in a `finally`, so a single print never permanently mutates the printer's defaults for other jobs or apps. When a driver changes only private `DriverExtra` data and leaves public DEVMODE fields stale, the driver marks those fields opaque; the dialog then shows `color_mode="system"` (`依系統屬性`) instead of incorrectly echoing stale public values.
`PrintJobOptions.override_fields` is the shared contract between the dialog and print backends. Explicit fixed paper/orientation choices are marked overridden; `auto` paper/orientation remain unmarked and mean "follow the source page." Duplex/color mode are still applied only when those fields are marked overridden. This keeps app-owned job settings (`copies`, `dpi`, `collate`, page range, scaling) unconditional while preventing silent overrides of native hardware defaults.
The Qt bridge resolves page layout from each rendered page's source rect and applies it via the dedicated `QPrinter.setPageSize()` / `setPageOrientation()` setters — the `setPageLayout(pageLayout()-copy)` idiom silently drops the page **size** on the Windows GDI device (orientation still applies), which made mixed jobs print every page on the default media. Per-page layout changes mid-job are honoured by Qt's PDF writer but ignored by the Windows GDI spooler, so for the real spooler `WindowsPrinterDriver` pre-splits a mixed-size/orientation job into one spooler job per contiguous uniform-layout group, with multi-copy ordering coordinated in `_print_layout_groups` (collated → loop the document; uncollated → copies per group). The effective raster DPI is capped at `_WIN_MAX_RASTER_DPI = 150` for the spooler path while PDF output keeps full DPI. Linux/macOS direct-PDF submission remains valid only for source-following auto layout; explicit fixed paper/orientation choices force raster so the app, not the spooler default, owns the final page layout. `_draw_page_image()` calculates centering from the physical `QPrinter.paperRect(DevicePixel)`, not `pageRect()`: hardware margins may be asymmetric, so printable-area centering can be visibly off-centre on the sheet; the device clips naturally where a printer cannot reach the paper edge.
Preview rendering and final submission are intentionally split. `UnifiedPrintDialog` can render preview pages from a live-document provider callback, so opening the dialog does not require prebuilding a full print snapshot. `PDFController.print_document()` builds the full print snapshot only after the dialog returns `Accepted`, avoiding wasted serialization on cancel.

### 6.0 Fileless submission (R5-01)

The print pipeline never writes the document to disk. `PDFModel.capture_print_snapshot_bytes` returns `PDF_ENCRYPT_NONE` bytes on both of its branches — the pipeline is holding plaintext from the moment the user confirms, whatever the source's encryption — so any temp it produced was a recoverable decrypted copy.

- **Source type.** `PDFRenderer` (`get_page_count`, `iter_page_images`, `render_all_to_images`) and `qt_bridge.raster_print_pdf` take `PdfSource = str | bytes`, resolved through `pdf_renderer.open_pdf_source`. `QPrinter` only ever sees rendered `QImage`s, so the source format is invisible to the spooler.
- **Driver contract.** `PrinterDriver.print_pdf_from_bytes(pdf_bytes, page_indices, options)` sits beside the path-based `print_pdf`. Its default implementation writes a scoped temp and delegates, so a driver that understands only paths keeps working. `WindowsPrinterDriver` overrides it and threads bytes through the geometry-classification pass and the rasteriser, so **on Windows no document bytes touch disk at any point**. `PrintDispatcher.print_pdf_bytes` calls it directly; `print_pdf_file` remains for the path callers.
- **Coordinator → helper.** `_PrintSubmissionWorker` writes nothing; the document rides the helper subprocess's **stdin**, streamed by `PrintSubprocessRunner` in `_STDIN_CHUNK_BYTES` (1 MiB) chunks gated on `bytesWritten`, so peak buffering is one chunk rather than one document. `PrintHelperJob.pdf_bytes` carries it in memory (`repr=False`, never serialized); `job.json` holds options and watermarks only.
- **Protocol version.** `PrintHelperJob.input_pdf_path` is now `str | None` and omitted from `job.json` when unset. Helper rule: **present → read that file (v1); absent → read stdin.** This keeps the change coordinator-side revertable.
- **Credential consequence.** Because the piped bytes are already plaintext, the helper has nothing to authenticate. R5.1's temp re-encryption and the `PDF_EDITOR_PRINT_PASSWORD` environment variable are gone from the production path (`PrintSubprocessRunner.helper_password` survives for the v1 file branch). A process environment block is readable by same-user processes; an anonymous pipe is not.
- **Residual.** The Linux/macOS CUPS/lp *direct-PDF* route materialises one temp inside `LinuxPrinterDriver` (not the dispatcher), because `conn.printFile` / `lp` hand the path to a filter chain that must parse it. It cannot be encrypted — the consumer requires plaintext — so it is scoped, `0600`, and unlinked in a `finally`. See `docs/PITFALLS.md`.
Preview refresh is also guarded at the dialog boundary: resize / wheel / row-change paths flow through a safe preview wrapper that converts temporary option-building errors (for example invalid custom page range while typing) into inline preview messages rather than unhandled UI-event exceptions.

### 6.1 Windows Spooler Isolation (Helper Subprocess)

On Windows, the Qt/GDI print submission path can stall the entire GUI process even when invoked from a `QThread` because the OS print stack can block inside the process. To protect application responsiveness and lifecycle stability, Windows raster submission is isolated into a helper subprocess:

- Main app prepares a job (immutable inputs): serialize a `PrintHelperJob` into `job.json` in a temp work dir. **The document itself is not written there** — since R5-01 it is streamed to the child's stdin (see §6.0); the work dir holds `job.json` only.
- Main app launches a child Python process via `QProcess` using `sys.executable` and runs `python -m src.printing.helper_main <job.json>`, then writes the snapshot bytes to its stdin in chunks and closes the write channel so the child's `read()` sees EOF.
- The subprocess is started with `cwd=project_root`, and `PYTHONPATH` is extended to include the project root so `src.*` imports resolve regardless of launch directory or frozen packaging mode.
- Child process performs end-to-end submission: apply watermarks (if any), render/rasterize, and submit to either `output_pdf_path` (PDF output) or the OS spooler.
- Progress and terminal status are emitted as line-delimited JSON on stdout (see `src/printing/helper_protocol.py`). The main app parses these events in `src/printing/subprocess_runner.py`.
- During long-running rendering/submission, the helper emits heartbeat messages every few seconds so the parent can differentiate active work from a true stall.

The helper uses shared user-facing message constants from `src/printing/messages.py` so controller UI and helper progress stay consistent.

Print diagnostics (`src/printing/print_diagnostics.py`, to_Update line 4): the dialog's submission (`dialog`: resolved options, touched fields, driver preferences, combo values) and `raster_print_pdf` (`qprinter_applied` before `QPainter.begin`, `qprinter_begun` after it, when the Windows driver applies its DEVMODE) each append one JSON line with the system uptime to `PDF_EDITOR_PRINT_LOG` or `%LOCALAPPDATA%/pdf_editor/print_diagnostics.log` (rotated past 512 KiB, never raises, no document content). `test_scripts/conftest.py` points the log at `os.devnull` so test prints never reach the user's file.

### 6.2 Lifecycle Guardrails (Close, Stall, Terminate)

Controller print submission is explicitly lifecycle-aware:

- Snapshot/input capture runs off the GUI thread from the moment the user confirms printing.
- Worker-thread callbacks are marshaled back to the GUI thread before touching UI objects (see `_PrintWorkerBridge` in `controller/pdf_controller.py`).
- If the user closes the app while printing is active, the close request is deferred and the UI remains alive; the window auto-closes after the submission finishes.
- The subprocess runner monitors activity and emits a stalled state after a no-progress threshold. Any valid helper message (heartbeat/progress/data) resets the stall timer, so long jobs remain healthy as long as the helper stays responsive. The UI surfaces a terminate option that kills only the helper subprocess and returns the app to normal without requiring a restart.

## 7. Guardrails

View must not directly mutate model. Controller owns mutation orchestration. Model owns document correctness and persistence. Behavior-level feature truth is in `docs/FEATURES.md`; root-cause/fix history is in `docs/history/solutions.md`.

### 7.1 Resource-guard chokepoints (Phase 2, 2026-06-10)

- **Foreign-document opens — `_guard_foreign_doc(path)` (`model/pdf_model.py`).** Contract: applies the size limit (`_MAX_PDF_BYTES`), opens, rejects encrypted documents, rejects documents over `_MAX_PAGES`, and returns the opened `fitz.Document`; the **caller closes it**. Every `fitz.open` on a user-supplied path *other than the primary `open_pdf` path* must route through it (currently: `insert_pages_from_file`, `headless_merge`, and the merge-dialog sources `open_insert_source`/`open_merge_source`/`compose_merged_document` — R2.7). `insert_pages_from_file` additionally enforces the post-merge invariant (current pages + inserted pages ≤ `_MAX_PAGES`) before mutating the live document, and batches contiguous source-page runs into single `insert_pdf` calls.
- **Startup timeline (opt-in).** `utils/timeline.py` (standard library only) writes one JSON line per event to the file named by `PDF_EDITOR_TIMELINE`: `process_start` (also `wall` epoch seconds and `pid`), `view_built`, `shown` (`main.run`), `open_pdf_begin` and `first_low_paint`/`first_sharp_paint` (`PDFController.open_pdf` / `_apply_page_render_pixmap`, the moment the pixmap is handed to the view, not the screen repaint); `t_ms` is `perf_counter` milliseconds since `timeline.start()` (called once in `main.py` after the child dispatch and skipped when `__name__ == "__mp_main__"`, so neither the dispatched children nor spawned `ProcessPoolExecutor` workers write). Unset or empty it is one environment lookup plus a `None` check per hook; each event is written once per `start()`; a write failure disables it silently. Test: `test_scripts/test_startup_timeline.py`.
- **Central render clamp.** `ToolManager.render_page_pixmap` clamps the requested scale via `safe_render_scale` from `utils/render_limits.py` (shared between model and view layers — view→utils is legal, view→model is not), so every raster path — including interactive zoom and the inline-editor preview renderer — is bounded by construction; leaf-site clamps remain as harmless idempotent double-clamps. `pdf_model.py` re-exports `_safe_render_scale` for backward compatibility.
- **Owner-scoped deferred callbacks (F16-VIEW-TIMER).** `utils/qt_deferred.py:call_later(owner, delay_ms, callback)` is the only way `view/` defers a callback: a one-shot `QTimer` parented to `owner` (the view; the toast for its own dismissal) that deletes itself after firing, so destroying the owner drops the pending call. `QTimer.singleShot(ms, callable)` has no receiver context in PySide and ran bound methods against deleted C++ children; `test_view_modules_have_no_context_free_single_shot` scans `view/` for it. `controller/` keeps `QTimer.singleShot` (plain-Python controller state). See PITFALLS (F16-VIEW-TIMER).
- **Exact object source — `utils/pdf_object_source.py`: `xref_object_exact(doc, xref, *, compressed=False)`, `xref_set_key_exact(doc, xref, key, value)`, `xref_key_holder(doc, xref, key)`, `exact_set_key(doc)`.** The object text to write back with `update_object` or to compare as proof that two objects are identical. `fitz.Document.xref_object` decodes the printed object with `raw_unicode_escape`, so its text renames a name that holds a literal backslash-u escape (`/F\u0031` -> `/F1`) or carries a lone surrogate `update_object` cannot encode; this reader keeps MuPDF's printed bytes (ASCII), is otherwise the same text and raises what `xref_object` raises. `model/` and `utils/` read objects with it; `xref_object` is left only in reviewed whole-document walks that use a slot's references, size or null-ness, and in the signed append save's comparisons (its replay reads exact text); `test_exact_object_text.py` holds that list and fails on any other call (W1B-DICT-RT). `xref_set_key` has the same decode inside (it puts a placeholder at the key, prints the whole object it edits, decodes it, swaps the value in as text and parses it again; where the swap misses, the placeholder `(fitz: replace me!)` stays): `xref_set_key_exact` never prints the object. It parses the value alone (exactly one PDF object, else it raises before any write), walks the key path as MuPDF's `pdf_dict_putp` does, following a level that is an indirect dictionary, and puts the value at the last key, so the key is set where `xref_get_key` reads it; `xref_key_holder` names the object that holds it (the last indirect dictionary followed, at the end of any chain of references, else `xref`), which is how the image prune tells a `/Resources` shared with other pages, forms and patterns (W1B-SETKEY-PH). Otherwise it keeps PyMuPDF's checks and exceptions, `model/` sets keys only with it, and PyMuPDF's own methods that set keys (`Annot.set_colors`, `Document.set_metadata`, `subset_fonts`, `Page.replace_image`, `embfile_add`) run inside `with exact_set_key(doc):`, which shadows `doc.xref_set_key` on that instance for the block; two guards in the same test module enforce both, against a pinned list of PyMuPDF's callers.
- **Staging files beside a save target.** `utils/path_staging.py` (`staging_sibling`, `extended_length_path`) names every hidden same-directory staging file (`_atomic_full_save`'s stage, `_install_stage_over_open_file`'s sibling, the optimizer's `_opt` stage) `.<12 hex>.<tag>.pdf`, independent of the target's stem, and switches to the `\\?\` extended-length form when the path would pass Windows MAX_PATH, so a target that opens fine can always be saved back. `write_via_staging(target, write)` is the same module's one helper for a write whose destination is a path the user chose (round 8 LS-2): serialise into a sibling stage, then `os.replace`, so a writer that dies half way never truncates an existing file; `PDFModel._save_doc_to_user_path` wraps it for every non-secure full save that is not the open-file install (`_full_save_to_path`'s else branch, `save_as`'s prepared-doc else branch, `save_external_document`) and `headless_merge` uses it directly; the page-image export (`export_pages(as_image=True)`) stages its pixmap write the same way with an explicit format (the stage name ends in `.pdf`). This holds whatever backs the live doc, including the in-memory doc a snapshot undo/redo leaves. `replace_file(src, dst)` is the one `os.replace` for these installs (also `_atomic_full_save`, `_install_stage_over_open_file`, the signed-append install and the optimizer destination): a `PermissionError` triggers one `gc.collect()` and one retry, because PyMuPDF Page<->Annot cycle garbage (`first_annot`/`Annot.next` walks) keeps a closed document's file open until the cyclic GC runs; `utils/pymupdf_refs.forget_walked_annot` cuts that cycle at the two walks in `model/` (R10 MBT-1). `resolve_as_requested(path)` is the resolve every install target uses (`write_via_staging`, `_atomic_full_save`, `_install_stage_over_open_file`, the signed-append install): `Path.resolve()` returns the on-disk case of an existing file, so a Save As that only changes the name's case (`a.pdf` -> `A.pdf`) used to install under the old spelling while the session said `A.pdf`; it now restores the typed final name when it differs only by case (symlinks, 8.3 and stripped trailing dots keep the resolved name), and `save_as` takes the full-save path instead of the incremental append for such a rename (R10 F10-FS-3). `on_disk_spelling(path)` is its counterpart for a replayed stored path: `save_as` (`_without_stale_stored_spelling`) swaps a name that is exactly the session's stored `saved_path`/`original_path` for the file's on-disk spelling, so Ctrl+S never renames a file back after another program changed its case (R11 F11-FS-3). The model's private temp dir is the other staging place: every `save_` / `recover_` / `live_` / `optimized_` copy a user-initiated save or optimize writes there is named by the one chokepoint `PDFModel.private_temp_file(stem)`, which recreates the dir if a temp cleaner removed it and returns the extended-length form when the path would pass MAX_PATH (`strip_extended_prefix` lets `_model_temp_file_of` still recognise it), so a lost or deep temp dir never blocks a save whose target folder is fine (R13 F13-ENV-1). See PITFALLS (FS-3, PERS-2, MBT-1, F13-ENV-1).
- **View zoom limits.** `view/pdf_view.py` module constants `_MIN_VIEW_ZOOM`/`_MAX_VIEW_ZOOM` are the single source of truth for all three zoom entry points (Ctrl+wheel, pinch `_zoom_relative`, zoom combo).
- **Watermark sanitization.** `_coerce_wm` (`model/tools/watermark_tool.py`) is the single sanitization chokepoint for watermark dicts; embedded-JSON load, `add_watermark`, and `update_watermark` all funnel through it (NaN/inf-safe via `_finite`).
- **Single-instance IPC filter rule.** `_forwarded_argv_is_acceptable` (`utils/single_instance.py`) resolves EVERY non-flag forwarded token and requires it to be an existing `.pdf`; relative tokens are resolved and validated, never skipped — the untrusted peer is not bound by sender-side normalization. The per-token rule is the single function `forwarded_token_is_acceptable`; the receiver applies it to every token (one failure rejects the whole message), and the launcher (`main._hand_off_to_running_instance`) applies the same function through `partition_forwardable_argv` so a second launch forwards only the valid tokens and names the rejected ones in a Traditional Chinese dialog (F11-3).

### 7.2 MVC import-boundary + read-only query API (R2, 2026-06-15)

- **Layer-boundary AST guard — `test_scripts/test_layer_boundaries.py` (R2.1).** CI contract: every `.py` under `model/` imports no Qt (PySide6/PyQt) and no `view`/`controller`; every `.py` under `view/` has **zero** `fitz.open(...)` outside an exact-count allowlist (only `view/text_editing.py`'s no-jump scratch doc). Geometry value-types (`fitz.Rect/Point/Quad/Matrix`) and the typed request channels (`model/edit_requests.py`, `model/object_requests.py`) are data, not document handles, and remain allowed. This guard is the structural net that keeps the R3 decomposition from regressing the boundary silently.
- **Generalized encryption guard (R2.2).** `test_xref_repair.py::test_live_doc_roundtrips_preserve_encryption` now walks **all of `model/`** (not just `pdf_model.py`) across the live-doc receivers `self.doc`/`model.doc`/`self._model.doc`, attributes each `save`/`tobytes` to its enclosing function, checks a function-scoped decrypt-sink allowlist, and rejects an explicit `encryption=PDF_ENCRYPT_NONE` outside that allowlist.
- **Controller read-only query API (R2.3–R2.6).** The view no longer reaches through `controller.model.<…>`; it calls thin read-only forwards on `PDFController` (which own no state): `get_page_rect`/`get_page_rotation` (page geometry), `has_unsaved_changes`, `get_watermarks`, `get_render_width_for_edit`, `ensure_page_index_built`, `iter_text_targets`/`get_text_blocks` (text-target candidates — displayed-space copies from `PDFModel.get_text_targets`/`get_text_blocks`, §4), `resolve_insert_source_file` (the merge-dialog page-count probe, replacing a view `fitz.open`), and `build_insert_preview_html` (the inline-editor preview's css/html — `PreviewRenderer` depends on this callable, not the model's private `_build_insert_css`/`_convert_text_to_html`; the no-jump gate enforces the pixel-identity contract).
- **Print renderer clamp (R2.7).** `src/printing/pdf_renderer.py` clamps the render zoom per page via `safe_render_scale` — the last raster path that had bypassed the decompression-bomb guard.
- **Utils layer purity (PR-8, 2026-07-04).** Two `utils/` violations from the `utils-no-controller-view-model` contract were fixed: (1) the OCR DTOs/enums (`OcrSpan`, `OcrLanguage`, `OcrDevice`, `OcrAvailability`, `OcrRequest`, `parse_page_range`) moved from `model/tools/ocr_types.py` to `utils/ocr_types.py` (a legal model→utils direction), with `model/tools/ocr_types.py` left as a one-line re-export shim so existing importers (`model/tools/ocr_tool.py`, `view/dialogs/ocr.py`) are unaffected; (2) `show_error` moved out of `utils/helpers.py` (it pulled in `PySide6.QtWidgets.QMessageBox`, a View-layer concern) into a new `view/message_boxes.py`. `utils/helpers.py` keeps `parse_pages`/`pixmap_to_qimage`/`pixmap_to_qpixmap`. Controllers import `show_error` from `view.message_boxes` (Controller→View is a legal coordination direction). `utils-no-controller-view-model` is now a **blocking** `lint-imports` contract.
- **View-no-model behavior routing (PR-9, 2026-07-04).** The two real boundary crossings under `view-no-model` were routed through controller injection instead of a direct model import: `view/dialogs/ocr.py::OcrDialog` now takes a required `device_available: Callable[[str], bool]` constructor kwarg (view wiring: `PDFView._ocr_device_available` forwards to `self.controller.is_device_available`, a thin facade added on `PDFController` that calls `model.tools.ocr_tool.is_device_available`); `view/dialogs/optimize.py::OptimizePdfDialog` now takes a required `preset_options: Callable[[str], PdfOptimizeOptions]` constructor kwarg, and `PDFController.start_optimize_pdf_copy()` passes `PDFModel.preset_optimize_options` directly (it already constructs the dialog). The remaining `view→model` imports are pure DTO/type imports (request payloads, options/report dataclasses) with no mutation surface, and are permitted via `ignore_imports` on the `view-no-model` contract in `pyproject.toml` rather than routed. `view-no-model` is now **blocking**; `lint-imports` (all four contracts) is fully blocking in CI.

### 7.3 CI quality gates (Milestone 1, 2026-07-05)

`.github/workflows/ci.yml` (source of truth; see its header comment for the full per-job breakdown) gates on evidence, not aspiration: every gate was flipped from advisory to blocking only after the number it enforces was observed stable on real CI runs. End state: `dependency-audit`, `lint` (ruff, full rule set), `typecheck` (mypy `model/ utils/`), `layer-boundaries` (all 4 import-linter contracts + the `threading.Thread` grep over `view/`+`controller/`), the import-light `test` security suite, and the windows-latest leg of `test-functional` (tests + coverage) are all blocking. The ubuntu-latest `test-functional` leg stays advisory pending the Qt offscreen-teardown SIGBUS (issue #19). The key architectural decision is **single-source coverage threshold**: `pyproject.toml`'s `[tool.coverage.report] fail_under = 75` is the only coverage number in the repo — CI no longer carries its own override (the windows leg previously ran with `--cov-fail-under=0` while its TOTAL was still unproven). It was left at 75 rather than raised once proven, since 3 consecutive windows-latest runs measured a stable 78% TOTAL (local `.venv`, with fixtures present, measures 79%) — 75 already carries real headroom against CI-measured signal, and tightening it further wasn't the evidence-based ask. Toolchain versions for every CI job route through `constraints-ci.txt` (one file, including the packaging toolchain `build`/`setuptools`/`wheel` trio needed by `test_security_packaging.py`'s real-artifact test), pinned to the maintainer's `.venv`, so CI failures reflect code changes rather than dependency drift. See `plans/archive/milestone-1-ci-quality-debt.md` for the full 12-PR history and end-of-milestone smoke-test evidence (a scratch branch with an E402, a `threading.Thread` in `view/`, and a deleted covered function each tripped their respective gate red, then was discarded).

### 7.4 Test-suite supervisor and agent hooks (scripts/run_suite.py, scripts/hooks/)

Whole-suite runs go through scripts/run_suite.py (separate pure/Qt lanes, heartbeat plugin scripts/pytest_heartbeat.py, external tree kill on stall/ceiling, leak-guard fixtures in scripts/pytest_leak_guards.py, and the write guard scripts/pytest_write_guard.py, which fails a test whose production code writes the open document's handle outside the write gate unless the (write site, entry) pair is in its shrink-only allowlist, and always inside an unpublished vector transaction; `PDF_EDITOR_WRITE_GUARD_REPORT=<file>` records instead of failing). Each Qt file runs in its own child pytest; up to `--qt-workers` Qt children run at once (default 2, longest first by the machine-local `.run_suite/qt_durations.json`; 1 is the old one-at-a-time loop, which CI pins), each on a worker thread with its own supervisor, and files whose module `pytestmark` carries `qt_serial` (timing-sensitive; `test_qt_serial_guard.py` keeps the list honest and rejects a fixed `qWait` directly followed by an assert) run after the pool drains with no other Qt child alive. Any worker error or Ctrl+C sets one shared cancel that kills every child tree; each run writes `schedule.json` to its output directory. A pytest process never reaches the user's real QSettings store: `test_scripts/conftest.py` routes every `utils.preferences` store factory to a per-process INI file. A subprocess child that calls `main.run` (the launch-fault and quit-gate process tests) loads no conftest, so it still reads the real store, and the legacy-settings migration may write it once. A default local run deselects `needs_fixtures` unless `--full`, a fixture test or a module one imports changed, or the last whole run with them is a day old (`fixture_tier`); only a run that includes them records the suite stamp a push to main needs. The report-only `view` leak guard names a test that left a top-level PDFView alive: `close()` only hides a view, `qt_teardown.destroy_closed_view` destroys it. Git hooks (scripts/hooks/install_git_hooks.py), Claude Code hooks (.claude/settings.json), and Codex CLI hooks (.codex/hooks.json, docs/codex/HOOKS.md) enforce the same test-command, edit-safety, lint, and review rules mechanically. OpenCode does not load those hooks: opencode.json denies the forbidden shell commands, OPENCODE.md is the rulebook it loads, and scripts/opencode/accept.py checks the working tree afterwards.

## 8. Optimize PDF Copy (檔案 Tab)

The optimize-copy flow is a "write a new file" pipeline. It must never mutate the live active `fitz.Document` in-place. It is designed to keep the GUI responsive on large PDFs by moving the heavy work off the main thread and preventing competing background loaders from consuming CPU during optimization.

```mermaid
flowchart TD
  A["User: 檔案 > 另存為最佳化的副本"] --> B["Controller: start_optimize_pdf_copy()"]
  B --> C["OptimizePdfDialog(preset_options=PDFModel.preset_optimize_options)\n- preset=平衡(default)\n- 審計空間使用報告(on-demand)"]
  C -->|OK| D["Pick output path"]
  D --> E["Controller: _start_optimize_submission()\n- pause active tab background loading\n- show progress dialog\n- QThread worker"]
  E --> F["Worker: PDFModel.save_optimized_copy(output, options)"]

  subgraph Model["Model: save_optimized_copy()"]
    F --> G["Resolve options\n- normalize conflicts (linear vs objstms)\n- original_bytes from file stat when possible"]
    G --> H["Build disposable working_doc\n- clean file-backed: reopen from path\n- dirty/in-memory: snapshot bytes -> open\n- ToolManager.prepare_doc_for_save(session_id, working_doc)"]
    H --> I["Apply options\n- cleanup / metadata / fonts\n- optimize_images (dominant cost)"]
    I --> J["Optimize images\n- scan pages -> image_usage{xref -> (page_index, max_dpi)}"]
    J --> K{"Parallelize?"}
    K -->|clean file-backed| L["Parallel A\nworkers reopen source PDF\nextract_image + transcode\nparent replace_image"]
    K -->|dirty/in-memory| M["Parallel B\nparent extract_image once\nworkers transcode bytes\nparent replace_image"]
    K -->|fallback| N["Serial\nextract + transcode + replace"]
    L --> O["Fast save to temp\n- fitz.save fast flags\n- optional pikepdf packaging for linearize/object streams"]
    M --> O
    N --> O
  end

  O --> P["Atomic move temp -> output\nreturn PdfOptimizationResult"]
  P --> Q["Controller: open_pdf(output) as new tab\nthen show completion message (KB/MB/GB + bytes)"]
```

`OptimizePdfDialog` does not import `PDFModel` (PR-9): the controller injects `preset_options=PDFModel.preset_optimize_options` at construction time, and the dialog calls `self._preset_options(preset)` internally.

Performance guardrails:
- `PDFModel.save_optimized_copy(...)` runs in a worker thread (`QThread`) so the main thread remains interactive.
- Before dispatching the worker, the controller invalidates the active tab's background scene/index batch loops so they do not compete with the optimizer for CPU.
- Image transcode can use multiple processes for large PDFs; the model falls back to serial mode when multiprocessing is not safe in the current runtime.

## 9. Merge PDFs (Merge Dialog)

This section follows `docs/Methodology_for_Writing_Docs.md` and documents the stable contract for the merge-dialog design.

### 9.1 Components

- View: `MergePdfDialog` in `view/pdf_view.py`
  - Owns the modal UI and displays the ordered merge list.
  - Stores `entry_id` on each list item (Qt UserRole) and retains the `MergeEntry` object for confirm-time readout.
- Model (dialog-scoped): `MergeSessionModel` / `MergeEntry` in `model/merge_session.py`
  - Holds merge entries including a locked `current` entry.
  - Provides add/remove and ordering helpers.
- Controller: `PDFController.start_merge_pdfs()` and merge helpers in `controller/pdf_controller.py`
  - Supplies the file resolver (password loop, rejection handling) and dispatches the merge into either save-as-new or merge-into-current flows.
  - The password loops (`open_pdf`'s, and `_open_source_with_password_prompt`, which this resolver shares with `resolve_insert_source_file`) catch the base `PdfPasswordError` and retry on the exception TYPE only: `PDFModel.open_pdf` and `_guard_foreign_doc` raise `PdfPasswordRequiredError` (locked, no password given) or `PdfPasswordRejectedError` (`authenticate()` returned 0), both subclasses of `PdfPasswordError(RuntimeError)`, and `open_pdf`'s re-wrap keeps the type. The controller never inspects message text, because model messages embed the user's file path (F11-OPEN-3).

### 9.2 Ordering Contract (Change-Control)

Problem class: the merge list has two representations (Qt list widget order vs. `MergeSessionModel.entries` order). If these drift, add/remove can “snap back” to stale model order.

Contract:
- The session model must be synchronized from the UI order whenever the user reorders rows, and also before any add/remove mutation.
- The UI rebuild path (`_refresh_file_list()`) must always reflect `MergeSessionModel.entries` and must not be able to revert user order.

Guardrails (do not change casually):
- If you modify list ordering, add/remove, or refresh behavior, update `docs/FEATURES.md` section “Merge PDFs (頁面 Tab)” and re-run the regression tests in `test_scripts/test_pdf_merge_workflow.py` that assert reorder-then-add/remove preserves order.

## 10. No-Jump Inline Text Editing

Frozen PyMuPDF preview frame prevents glyph jump on click; edits commit through `model/text_commit/` (tiered engine) with `view/text_editing.py`. Detailed round-by-round implementation logs and symbol inventories were moved out of the repo (`../old/architecture_sections/ARCHITECTURE_sec10_no_jump_inline_text_editing.md`).

## 11. Character-Level Text Selection (Browse Mode)

**Module:** `model/pdf_model.py:get_chars_in_run()`, `get_text_selection_lines()`

Text selection in browse mode now operates at character granularity instead of
run/line granularity. The model provides per-character bounding boxes extracted
from `page.get_text("rawdict")` and clips boundary runs (start and end) to the
actual character range between cursor start and cursor end points.

- `get_chars_in_run(page_num, span_id) -> list[tuple[str, fitz.Rect]]` returns
  per-character data for a single run, cached per page session.
- `get_text_selection_lines(page_num, start_span_id, end_point, start_point)`
  returns `(text: str, rects: list[Rect])` with one highlight rect per visual
  line; boundary runs are clipped to character boundaries, intermediate runs are
  fully included.
- Character-bleed filtering uses asymmetric tolerance: loose along the reading
  axis (x for horizontal, y for vertical) to accommodate natural inter-character
  spacing; tight cross-axis to prevent glyphs from overlapping lines from
  entering the wrong run's list.
- `get_char_context_at_point(page_num, point)` performs a strict run hit and
  returns `(run_text, hit_index, glyph_rects)` without Qt dependencies.
- Browse operations resolve a point to the WORD under it, not to the edit
  target (F16-COPY-1). In run mode a click on any word of a proven single
  show returns the whole show, with `TextHit.target_span_id` = the show's
  first word; `TextHit.hit_span_id` carries the run geometrically under the
  point, even when a reopen anchor (which for a show names its first member)
  won the edit target (None on the block fallback). The drag start (`_start_text_selection`
  stores `hit_span_id`), the drag end (`get_text_selection_lines`,
  `get_text_selection_snapshot_from_run`) and `get_char_context_at_point`
  read the hit through `PDFModel._browse_span_id` /
  `_browse_run_at_point_unrotated`; `get_text_selection_lines` also re-maps a
  start id that is the press point's edit target to the word under
  `start_point`. Edit paths keep `target_span_id`.
- Copied text equals the page's text for the line (F16-COPY-2): the index's runs own no whitespace glyph, so
  `get_text_selection_lines` takes the gap glyphs between consecutive selected runs from the same `rawdict`
  (`model/selection_text.py`: `whitespace_chars`, `whitespace_between_runs`) and clips the first / last run with
  `clip_directions`, which follows each run's reading direction (`reading_sign`: the rotation's sign, +1 at 0/90 and
  -1 at 180/270, mirrored for right-to-left text). Hebrew/Arabic selections therefore copy in logical order.
  F17-COPY-180: `order_run_glyphs` is the glyph-order twin, so `_get_chars_in_run_unrotated` lists a run's glyphs in
  the order of `run.text` at every rotation (reading order; traversal = logical order for right-to-left letters), and
  upright text on a /Rotate 180 page copies and double-clicks like a /Rotate 0 page.

View-side: `_update_text_selection()` receives `(text, [rects])` from the model
and renders one highlight item per rect, so multi-line selections show proper
line-by-line coverage. Browse-mode double-click uses the controller's thin
character-context façade plus pure `numeric_token_bounds()` expansion. Digits,
decimal points, commas, `/`, and one leading minus form a run-local token;
letters remain boundaries. The resulting text and PDF rectangle are stored in
the existing selection manager, so Ctrl+C and context actions need no separate
copy path.

## 12. Print — Auto Orientation & Paper Size

**Modules:** `src/printing/layout.py`, `src/printing/qt_bridge.py`

Print now auto-detects source PDF page dimensions and applies matching:
- **Orientation:** If `width > height` (landscape), emit landscape orientation;
  if `height > width`, emit portrait. Mixed-orientation PDFs handle each page
  independently.
- **Paper size:** Match source dimensions (±3pt tolerance) against an expanded
  `PAPER_SIZE_POINTS` table (A0–A6, B4, B5, Letter, Legal, Tabloid). When a
  match is found, return the named `QPageSize` constant (driver-recognized);
  non-standard sizes fall back to a custom `QPageSize` with source dimensions.

`match_standard_paper_size(width_pt, height_pt, tolerance_pt=3.0)` performs
the matching with a tie-break fix: when two sizes are equally close, the first
match is returned (no truncation of equally-close candidates).

Windows printer drivers recognize named `QPageSize` objects but silently ignore
custom ones, snapping to their default (usually A4 portrait). Named sizes
guarantee driver-side behavior.

## 13. Object Manipulation — Free Drag Rotation & Aspect Ratio Resize

**Modules:** `view/pdf_view.py`, `model/pdf_content_ops.py`, `model/pdf_model.py`

### 13.1 Free Drag Rotation

Object rotate handles now support continuous real-time rotation on drag, not
just 90° increments:
- On press over rotate handle: capture starting angle (atan2 from object centre
  to cursor).
- On move: compute live angle, emit `RotateObjectRequest(absolute_rotation=...)`
  each frame (throttled to 8ms).
- On release: finalize; a single undo entry covers the entire drag sequence.

Selection box outline and resize handles rotate with the object via
`setTransformOriginPoint(center)` and `setRotation(angle)` applied to the
selection rect item and each handle item.

Moving a previously-rotated object preserves rotation by threading
`current_rotation` through `MoveObjectRequest` into the model's cm-matrix
rewrite path.

### 13.2 Corner and Edge Resize Handles

Single-object selection exposes eight handles in a stable anchor order: corners
TL/TR/BL/BR (`0..3`), then edge midpoints top/right/bottom/left (`4..7`). Corner
handles resize two dimensions and Shift locks the start aspect ratio around the
opposite corner. Edge handles own exactly one edge, ignore Shift locking, preserve
the opposite edge and orthogonal dimension, and enforce the same 8 pt minimum.
The handle index flows unchanged from `ObjectSelectionManager` hit-testing into
`compute_object_resize_rect()` and the final `ResizeObjectRequest`.

### 13.3 Native Image Selectability

Native PDF images (Form XObjects and image XObjects) are discovered via a
multi-pass scan in `discover_native_image_invocations()`:
1. `page.get_images(full=True)` for directly embedded images.
2. `page.get_xobjects()` enumeration for image-type XObjects (including nested
   Form images).
3. Secondary pass for Form XObjects not caught by the above (empirically
   recovers placement affine from form-space to page-space via `form_rect_to_stream_cm()`).

Object rotation, move, and resize rewrite the PDF content stream operators
(`cm`, `Do`) in place, preserving overlapping text and graphics.

Image geometry crosses between PDF user space and unrotated page space (the
space of `page.get_image_rects` and of every image bbox) through one chokepoint,
`pdf_content_ops.page_user_space_matrix(page)`: `PageVisualFrame.base` (the
`/UserUnit` scale, the y flip and the clipped CropBox origin) as a float tuple,
composed with `affine_concat` / `affine_invert` / `affine_point` in Python floats
(`fitz.Matrix` arithmetic rounds through float32). Discovery maps each cm through
it, `fitz_rect_to_stream_cm` maps a page-space placement back through its inverse,
and `rotated_image_stream_cm` takes a user-space centre and size. When the frame
cannot be proven, discovery reports MuPDF's own placement and the cm writers
return None, so the edit refuses (F15-G2).

PyMuPDF page writers (`insert_htmlbox`, `Shape` drawing, `insert_image`) convert page
space to user space with `page.transformation_matrix`, which drops the CropBox/MediaBox
origin (and the `/UserUnit` scale) once `/Rotate != 0`. `model/text_commit/transforms.py` owns the
correction: `pymupdf_writer_matrix(page)` is `~PageVisualFrame.base x transformation_matrix`
(a translation at `/UserUnit 1`, plus the scale `1 / UserUnit` otherwise; `None` at `/Rotate 0` and
for an unprovable frame), `shift_rect_for_pymupdf_writers` applies it and `pymupdf_writer_shift` is
its translation-only view. `font_stream_compaction.insert_htmlbox_tracked`, the model's one
`insert_htmlbox` chokepoint, places every rect through it, so callers keep passing TRUE unrotated
page-space rects (F15-G4); on a scaled placement it lays the text out in the unscaled rect and
redirects the single `show_pdf_page` call to the placed one, so glyphs keep their size (F15-G1-UU-ROT). `add_image_object` derotates its visual rect and then
applies `shift_rect_for_pymupdf_writers` before `insert_image` (F14-MM-1b / F15-G4-IMG).

`Page.insert_text` is the opposite case: it takes UNSCALED user units while model
coordinates are `/UserUnit`-scaled page units. `transforms.insert_text_page_space` is the
model's only `insert_text` call (multiplies point, font size and morph pivot by
`shape_writer_scale(page)` = `1 / UserUnit`; an AST test forbids any other); the watermark
renderer, `apply_ocr_spans`, the tiny-canvas fallback and the `pdf_text_edit.py` fallbacks
go through it (F15-G6). The watermark renderer (`watermark_rendering.apply_watermarks_to_page`, one function behind the live overlay, the save clone and the print helper) lays each line out UNROTATED around the displayed-page centre (block centred with `(i + 0.5) * line_height`) and lets the `insert_text` morph (`-(angle + page.rotation)`) turn origin and glyphs once, so the ink centre is the displayed page centre plus the offsets at every angle; files saved by older builds show a second, old-geometry copy on reopen (owner-accepted, no migration, F15-G5-GEOM). Every stream it writes for a watermark with an `id` is marked `q /Artifact <<... /PdfEditorWatermark <hex id>>> BDC ... EMC Q` (inside its own `q`/`Q`: MuPDF's balance count treats top-level marked content as unbalanced and `insert_text` would wrap the page again), and `WatermarkTool.on_session_open` takes the marked copy of each restored watermark back out of the live document (`watermark_rendering.strip_marked_watermarks`, lossless `pdf_lexer` scan, only mark id X on a page X's `pages` name), so the stored list stays the one source of truth after a reopen: overlay, print stamp and the next save draw it once (F17-COH-2). Unmarked ink of builds before that is page content. `model/geometry.py` takes its quarter turn from
`page_visual_frame(page).quarter_turn` on a rotated page (PyMuPDF's `rotation_matrix` /
`derotation_matrix` drop `/UserUnit`), falling back to those matrices only for an unprovable frame
(F15-G1-UU-ROT).

Annotation rects live in TWO spaces on a `/Rotate`d page and are never mixed (F15-G1-UU-ANNOT).
`page.add_*_annot(rect / point / quad)` takes TRUE unrotated page space (the `/UserUnit`-scaled space of
`model.geometry`), so `AnnotationTool._derotate_rect` / `_derotate_point` / `_displayed_rect_to_quad` go
through `visual_to_unrotated_*`, never `page.derotation_matrix`. `Annot.rect` / `Annot.set_rect` live in
PyMuPDF's own `/UserUnit`-less derotated space (paired with `page.rotation_matrix` / `derotation_matrix`);
only the Text/Note read and move (`get_all_annotations`, `move_annotation`) use that pair, because a
NoRotate icon's raw `/Rect` is not the drawn rect. Every other consumer (the redaction snapshot/restore,
`_pin_outer_rect`, the app rect object's pick, move, delete and the image marker) reads and writes the
raw `/Rect` through the page frame: `model/annot_geometry.py` (`annot_page_rect`, `set_annot_page_rect`,
`user_to_page_matrix`, `raw_rect_to_page`, `read_raw_rect`), a Qt-free module over
`pdf_content_ops.page_user_space_matrix`.

A selection (`ObjectHitInfo` held by `ObjectSelectionManager`) names its object by
page number and, for a native image, by the positional id
`native_image:<page>:<occurrence>`, so it is only valid for the document state it was
read from. Both View scene-clear sites (`initialize_continuous_placeholders`,
`reset_document_view`) drop it together with the text selection, which covers page
delete/insert/reorder/rotate, structural undo/redo, tab open/switch/close and zoom;
`PDFController.undo`/`redo` drop it after a successful same-page restore through
`_drop_object_selection()` (F15-1).

Table objects (`model/table_objects.py`, to_Update line 34): when no app object or native image is hit, `get_object_info_at_point` falls back to the smallest `Page.find_tables` grid (≥ 2×2, ≤ 60 % of the page: CAD sheet frames are excluded) containing the point and returns kind `table` with id `table:<page>:<x0>,<y0>,<x1>,<y1>` (VISUAL frame, as `find_tables` reports), `supports_move=False` (no move/resize handles), `supports_delete=True`. Detection is cached per page and document revision (`id(doc)`, `edit_count`). Delete re-detects the table at that rect (else `OBJECT_NOT_FOUND`) and erases it with two redactions in the unrotated frame: text overlapping the table, then line art fully covered by the table grown 2 pt; images are kept. Cell text remains ordinary text for the edit-text tool.

### 13.4 Rectangle and Text-Markup Appearance

Rectangle mode owns its appearance state in the right inspector: independent
stroke/fill colors, an explicit no-fill checkbox, 0.1–20 pt border width, and a
shared annotation opacity. Preview uses those exact values. The View emits the
appearance tuple; `PDFController.add_rect()` records one snapshot; and
`AnnotationTool.add_rect()` validates channels/width, writes PyMuPDF stroke/fill/
border properties, and extends the version-1 app-object payload with appearance
fields so later move/resize operations preserve them.

Underline and strikeout are full interaction modes alongside highlight. They use
the same drag rectangle/color path, emit dedicated View signals, and terminate in
`AnnotationTool.add_underline()` / `add_strikeout()` through snapshot-backed
controller handlers. The Tool layer remains the only owner of PyMuPDF annotation
creation.

### 13.5 Existing-Document Metadata

`PDFModel.get_editable_metadata()` / `set_editable_metadata()` expose only title,
author, subject, and keywords while preserving creator, producer, dates, and other
standard metadata. `MetadataDialog` is View-owned and emits a dictionary;
`PDFController` validates through the model, records an `update_metadata`
`SnapshotCommand`, invalidates the worker-snapshot cache (metadata is render-
invisible but worker-visible), and refreshes dirty tab state. Undo/redo restores
metadata bytes exactly.

### 13.6 Compact Notes and Document TOC

New comments are standard PDF Text annotations, not 200×50 FreeText bodies. `AnnotationTool` returns normalized note/legacy-FreeText DTOs and owns note create/content-update/marker-move/delete; legacy FreeText remains listable and jumpable but read-only. `PDFController` records each note mutation as one page-scoped `SnapshotCommand`. `FloatingNote` is a frameless child of the main window, so popup dragging is UI-only and creates no taskbar/Alt-Tab surface; marker dragging emits a separate controller request. Because note mutations act on the *active* session, the single-instance popup is session-scoped: the view records the owning session (`_floating_note_sid`, from the tab bar's `tabData`) when it opens and `_dismiss_floating_note_if_orphaned()` — invoked from `set_document_tabs`, the funnel for every tab switch/close/reset — closes it the moment its origin session is no longer current, closing the cross-document write path without any View→Model call.

`PDFModel.get_toc()` returns simple `[level, title, page]` rows; `get_toc_rows()` adds an opaque outline-item key and `set_toc()` validates rows and edits the outline in place through `model/outline_ops.py`, the only outline writer (F16-NAV-1): a keyed row changes only that item's title or destination, add/delete/reorder relinks the existing item objects, and URI/action bookmarks (page -1) keep their action. The outline is never regenerated with `Document.set_toc`, so targets, colours, bold/italic and collapse state survive. Insert/move/import need no outline write (items reference page objects); delete captures the items first and `_follow_outline` retargets only those whose page was removed to the nearest survivor (delete-all: the blank placeholder); `straighten_page` moves bookmarks to its replacement page. `model/page_refs.py` (`repoint_page_references`, Qt-free) is the one place that removes or repoints the references to a page that stops existing (F16-NAV-1a): `delete_pages` drops the entries of `/Names /Dests` and the legacy `/Dests` that name a deleted page, the links that use them (PyMuPDF only removes explicit ones) and a matching `/OpenAction`, and `outline_ops.follow_dropped_names` retargets a bookmark that used such a name; `straighten_page` swaps the page reference instead, so names, links and `/OpenAction` follow the replacement page and keep their view. `model/navigation_graft.py` (`NavigationGraft`, Qt-free) is the one place that copies pages between documents and carries their navigation (F16-NAV-3): `compose_merged_document`, `export_pages`, `headless_merge` and `insert_pages_from_file` call `copy_pages()` then `finish()` instead of `insert_pdf` alone, because `insert_pdf` copies no outline, page labels or name trees and drops every `LINK_NAMED` link (named destinations and explicit `/Fit`-style ones) and a GoTo into another insert run. The graft reads the source from raw objects, writes the bookmarks through `outline_ops.append_items`, re-creates the dropped links, writes one sorted `/Names /Dests` leaf (a clash between sources is renamed `name.2`) and re-expresses the per-page labels as `/PageLabels` rules; pages that are not copied lose their bookmarks, names and links. Import into an existing document (`insert_pages_from_file`, S17-INSERT-NAV) uses `NavigationGraft(doc, into_existing=True)`: before the first `insert_pdf` the graft reads the document's own name entries (verbatim) and per-page label rows; `finish()` appends the source bookmarks after the document's own, merges the source names into one flat `/Names /Dests` leaf beside the document's (the document's name wins a clash, the source's is renamed `name.2`) and rebuilds `/PageLabels` for every page of the final document so each label stays on its page. The View's nested `QTreeWidget` emits page navigation and whole-TOC edit DTOs; controller updates are snapshot-backed and undo/redo/tree refresh stay within MVC ownership. Merging while the active document is encrypted (S17-ENC-MERGE): `compose_merged_document(..., keep_encryption=)` reads the current document through an authenticated numbering clone; the controller asks (`PDFView.ask_merge_encryption_choice`, `PDFController._choose_merge_encryption`) whether the result keeps the document's encryption (the container is an emptied authenticated clone of the live document, pruned at `garbage=4`) or is unencrypted; `PDFModel._open_authenticated` is the one place a KEEP serialization is reopened and unlocked.

### 13.7 Detached Document Windows

`DetachableTabBar` emits a stable session id only after a thresholded release outside the bar. `PDFController` captures a repr-safe `SessionTransferPayload` containing immutable snapshot bytes and session/UI metadata, invokes an injected composition callback, and removes the source only after destination readiness. `main.py` remains the composition root: it creates and retains each secondary PDFModel/PDFView/PDFController triple and keeps single-instance forwarding aimed at the primary window. Each controller's callback is `functools.partial(hand_off_session, its_view)`: a release over another editor window (`PDFView.window_under_dragged_tab()`, topmost), or, where the source window itself is topmost, over the `PDFView.document_tab_drop_zone()` of a window behind it, calls that window's `PDFController.adopt_transferred_session(payload)` (same teardown as a tab switch; refused when the file is already open there), anywhere else opens a new window; a window whose last tab was dragged away closes; for the primary this promotes a secondary (Ctrl+W on the last tab still keeps its empty shell). While a tab is held outside its bar, `PDFView.sig_document_tab_drag_moved` drives `preview_tab_drop` in `main.py`, which resolves the target with the drop's own side-effect-free `_drop_target_view` and has the source view show its `TabDropHint` (a top-level strip, since the target bar may be covered; `topLevelAt` can return it, so `window_under_dragged_tab()` looks through a pointer-tip hole in it (moving it aside flickers) and the preview matches the drop). `PDFModel.import_session_transfer()` opens an independent `fitz.Document`; live docs, workers, and command managers are never shared. The snapshot bytes come from `PDFModel.capture_session_transfer_bytes()` (`encryption=KEEP`, never the decrypted worker snapshot), so an encrypted source stays encrypted in the new window; `import_session_transfer()` authenticates it with the payload password and refuses a locked snapshot it cannot unlock (F11-OPEN-1). `SessionTransferPayload` also carries the sender's `disk_fingerprint` / `disk_fingerprint_path` and `import_session_transfer()` installs them as they are, never re-measuring the file, so a foreign rewrite made before the detach is still refused by the new window's Ctrl+S (F11-OPEN-2); a payload without one gets no baseline. Dirty state transfers through a session-local flag, while pre-detach undo history is intentionally unavailable.


Window registry transitions are deferred whole while a draft is active (B7 drafts 4b, D30). `main.run` keeps one registry sequence (`registry` dict: pending releases, emptied-secondary auto-closes, a promotion request, one timer token): a secondary's `closed`/`destroyed` (`release_context`) and the primary's (`release_primary`) call `_request_release`, which releases at once when the window holds no draft (`controller._transaction_holds_document()`), else queues the release AND its `secondary_windows` removal once (repeated signals add nothing). `hand_off_session` refuses (`False`, nothing created or moved) when the source or the target holds a draft, checked before the `create_detached_window` path; its emptied-secondary auto-close and the close watcher's promotion request go through the same sequence. `_schedule_registry_drain` is the only timer site: a newer, earlier schedule takes the token and an older timer returns; each run re-checks every transition in the order releases -> emptied closes -> promotion (promotion waits while any release is pending, so a candidate closed during its draft is released, not promoted). `_try_promote_secondary` returns `False` without touching `startup_ctx` while the closing primary or `secondary_windows[0]` holds a draft, else releases the old primary first, then removes the candidate and reassigns `view`/`model`/`controller`. `_release_window` no longer retries on its own. `handle_forwarded_paths` (also `startup_ctx["handle_forwarded_paths"]`, additive) holds a single-instance hand-off while a promotion waits and the primary is hidden; the sequence delivers it once the promotion ran. The first shutdown request (`_begin_shutdown`), `QCoreApplication.closingDown()` or a replaced run's generation drops every pending transition (the retry becomes a no-op). A raising release is logged and isolated per entry (the other transitions go on) and given up after `REGISTRY_MAX_FAILURES` attempts; any other raising step is retried at most that many runs, then the drain stops with the work queued until a new registry request (D31); a draft that only defers is not a failure and is retried for as long as it lasts.
### 13.8 Native image scan cache, sets and failure scope (CAD cards A5, D12)

`model/content_scan.py` (standard library only) holds the single-pass `StreamScan` of a decoded content stream, keyed by the BLAKE2b of the decoded bytes (`content_key`), so `add_image_object`, undo, redo and saves need no invalidation. A long stream (over `INLINE_SCAN_LIMIT_BYTES`) of an image page is scanned in the object-probe child; `helper_main` and the coordinator exchange `to_json` / `from_json` rows.

- **Set.** The scans a page needs are one set: `pdf_content_ops.page_scan_set(doc, page)` returns `(set_key, missing_long)`, where `set_key` is the ordered tuple of distinct content keys of every stream discovery reads (page contents and image-bearing Forms, short ones included). `PDFModel.image_scan_set_key / image_scan_lookup / image_scan_jobs` wrap it. The walk decodes and hashes every stream of the page (~20 ms for a 4.3 MB one), so one `pdf_content_ops.PageScanSet` (lazy `set_key`, `jobs`, `short_streams`; `PDFModel.image_scan_input(page)`) is built per click and passed through `get_object_info_at_point(scan_input=)`, the controller's pending test, `request_image_scan(page, scan_input)` and its frame, like `table_objects.PageInput`; `object_op_ready` builds one per page and `ObjectProbeCoordinator._on_scan_answer` one for the frame check plus the admission. It is a snapshot: a new one after anything that changes the page's streams or the cache.
- **Size and cap.** A scan costs `max(1, len(dos))` rows; the cache holds at most `SCAN_CACHE_MAX_RECORDS` (200 000) rows, least recently used first.
- **Admission.** `content_scan.admit_set(members)` is the chokepoint of every multi-stream store (coordinator answer through `PDFModel.admit_image_scan_set`, and discovery, which collects its scans and admits once). The answer's set is the answered long scans, the cached ones AND the page's uncached short streams (`PageScanSet.short_streams`, scanned in-process as discovery would), so a short stream counts against the bound: a pair that does not fit ends `resource_limited` with no `image_scan_ready`, instead of admitting the long scan alone and leaving discovery's later refusal unheard. A set over the cap stores nothing and evicts nothing (`False`); otherwise cached members become most recently used and eviction never reaches a member. `store_scan(key, scan, keep=...)` serves a derived single store after an edit (`pdf_object_ops`): it never evicts `keep` (the page's other set keys), and returns `False` with nothing changed when the scan cannot fit. A scan alone over the cap is refused, never kept alone.
- **resource_limited.** A job whose set does not fit ends `resource_limited` (as does a child `MemoryError`): the frame is marked failed, nothing is cached, nothing is retried, and `probe_failed("scan", page, "resource_limited")` shows the scan wording (images, not tables). `no_headroom` is transient and marks nothing.
- **Unsupported platform (owner, 2026-11-20).** The contained child exists only on Windows (`utils/object_probe_platform.contained_probe_supported()`, the one patch point). Elsewhere the runner answers `unsupported_platform` BEFORE admission reads memory and never launches a child (distinct from the transient `no_headroom`); `PDFModel.image_scan_lookup` lists no scan job, so image discovery scans in-process as at HEAD and a click is never PENDING for it; tables show the non-retry text, start no job, cache nothing, and `lookup_object_at_point` answers `None` (no pending click).
- **Failure scope.** `content_scan._failed_sets` is an LRU of `MAX_FAILED_SETS` (256) keys `(handle generation, page number, set key)` whose value is the recorded status (owner's literal D12): a failure may be transient, so it dies with its handle, and the same bytes in another document, or after Save As, are retried. `PDFModel` calls `retire_failed_sets(live_handle_generations())` whenever a handle is replaced or closed (`_retire_dead_handle_results`). A failed page lists no job, discovery skips its long streams, and `object_op_ready` refuses image edits on it (naming a cause only for a recorded `resource_limited` or `INLINE_REFUSED`). `ObjectProbeCoordinator.request_image_scan` dedupes per (handle generation, page, set key, missing keys), so pages sharing a stream each get their own answer and another handle's job never counts as this one's. A scan set the in-process discovery cannot admit (`discover_native_image_invocations(on_set_refused=...)`) is recorded once by the click lookup as `content_scan.INLINE_REFUSED` (not the child's `resource_limited`) and not rescanned while the record lives (the failure LRU can evict it, then the next click records it again); that page then returns no image hit and the click says why (`_SCAN_LIMITED_TEXT`), while a child failure hides only the long streams it could not scan (on a page with a skip every hit that needs MuPDF's placement list (a record without its own `cm`, a Form-nested draw) is dropped, because the list counts draws of the skipped streams (decided before the walk, since a skipped Form is walked after the page streams)). `mark_set_failed` never replaces `INLINE_REFUSED` with a later child status. The click clears the previous limit text and shows it again for a none/pending answer or an image hit on a refused page. Without the contained child (off Windows) nothing is recorded or refused and the set is not walked for it. `_alias` stays unbounded (TODOS).
- **Job frame and late answers.** A scan `Job.frame = (page, set_key)` and `Job.generation = model.handle_generation`; an answer is current only while the page's set key and the handle generation are unchanged. A late failure or crash for a changed frame is dropped without mark, retry or message; a late complete answer is admitted as its own set if it fits. Every dropped answer (tables or scan) emits `ObjectProbeCoordinator.probe_dropped(kind, page)`; the controller then clears that kind's pending status text, and the pending click, when no job of the kind is left (`has_pending`). Failure and ready texts are never cleared that way. The pending click is dropped for a failure or a drop only when it waits on that job's page (`drop_pending_object_click(page)`): the late end of page 1's job must not cancel the click now waiting on page 2 (a success is matched the same way by `resolve_pending_object_click(page)`). The failure TEXT of the old page still replaces the status line.

- **Owner rulings D2, D3, D4, D6 (2026-11-20).** D4: `delete_objects_atomic` resolves EVERY member against the one pre-mutation frame (`_freeze_delete_plan`: ordered plan of `(request, frozen bbox or None)`; a table by its frozen bbox, a native image by `(page, occurrence index)` against one discovery of the original page, a marker by `(kind, page, id)`). A member repeated for the same object is dropped, so it deletes ONCE (a second delete would relocate by the page's current order and remove whatever took the object's place); two different overlapping tables are two members and both original areas go. An id that resolves to nothing refuses the whole batch before the snapshot is taken or anything is written, and the plan then runs without table detection. D3: a zoom rebuild (`change_scale` in continuous mode, `initialize_continuous_placeholders(keep_pending_object_click=True)`) clears the selection overlay but keeps the stored click and the click generation, and a waiting Shift-click captures the live selection set at that moment (`_remember_selection_for_pending_click` into `PendingObjectClick.base_infos`; the first capture stays through further rebuilds), which the resolved click restores before it toggles (captured at the zoom, not at the press, so a rotate or resize in between is not reverted); every other rebuild, mode/tab/document change and newer press still cancels it. D6: a pending context-menu lookup offers no Delete/Rotate Object, even for an older selection (which stays selected). D2: the child answers `resource_limited` only for a Python `MemoryError` (now also while reading the payloads, N3); `find_tables() is None` and any other failure are `analysis_failed`, and the generic status text says only that the page's analysis did not complete.

- **Owner rulings D9, D10 (2026-11-20).** D9: both content-stream splices (`_splice_cm_operands`, `_remove_native_image_invocation`) write through `pdf_object_ops._write_flate_stream`, which encodes the decoded splice at zlib level 1 (`_SPLICE_ZLIB_LEVEL`), stores the bytes with `update_stream(compress=0)` (MuPDF then sets `/Length` to the encoded byte count and drops the old `/Filter` and `/DecodeParms`) and names the encoding with `xref_set_key_exact(..., "Filter", "/FlateDecode")`. PyMuPDF's `compress=1` is a truthy switch to `FZ_DEFLATE_BEST` (~0.6 s of a 4.3 MB stream); level 1 costs ~64 ms and stores ~29 % more bytes. Every failure from the first write on restores the previous bytes, `/Filter` and `/DecodeParms` before it propagates, so a stream never holds compressed bytes without a Filter; a move, resize or rotate has no outer snapshot rollback, so this restore is theirs, and a delete additionally rolls back through `delete_objects_atomic`. A restore that fails too (a double fault) leaves encoded bytes with no `/Filter`: with `model` passed down, `_restore_stream_storage` calls `PDFModel.mark_session_damaged`, so no in-place save can overwrite the original (a delete's batch rollback then restores the document, but the session stays latched). No other stream gets this writer. D10: `discover_native_image_invocations` and `_discover_form_nested_invocations` share `_LazyPlacements`, which calls `page.get_image_rects(xref, transform=True)` (PyMuPDF hashes every image's pixmap there) only when a record consumes MuPDF's placement: no `cm`, an unprovable page frame, or a Form record. A direct `cm` record in a proven frame builds its bbox from the `cm` and only counts toward the xref's occurrence offset; the first load starts the offset at `min(count, len(placements))`, then the capped increment goes on. An xref outside the page-wide name table's values has no placements (the eager loop never loaded it), and each xref loads at most once per discovery. Form/no-`cm` fallback latency is unmeasured.

### 13.9 Vector selection (card B7, on by default, `PDF_EDITOR_VECTOR_EDIT=0` turns it off; B7 drafts 5, D32)

The selection is model-owned per session: one frozen `VectorSelectionState` (`model/pdf_model.py`: session id, handle generation, content revision, page, token from one process-wide counter, index object, read-only mask, skipped) on `DocumentSession.vector_selection` (a model slot without a session). It is live only while `published_revision()` equals its stamp and `vector_index(page)` is still its index; a publication clears it. `clear_vector_selection(token=None) -> bool` (None = unconditional, a token = only the live one); `install_vector_index(page, index, *, expected_revision=None) -> bool` refuses an index scanned under another published revision. `plan_delete` validates and freezes the mask before its first `cancel()` callback. View -> controller: `sig_vector_select(page, x, y, tol, combine, drawn_token)`, `sig_vector_delete(token)`, `sig_vector_clear(token)` (0 = unconditional); every token is `VectorSelectionManager._displayed_token()` (highlight item valid and in the current scene), and a combining click extends the live selection only when its token is the drawn one (`VectorSelectionQuery.base_token`), so a selection whose highlight a scene rebuild removed is never revived. The controller keeps one intent sequence (`_advance_vector_intent`: click, effective Clear, mode leave, and `_invalidate_vector_selection`, which `_render_active_session` and `_switch_to_session_id` call); a scan answer is used only for the latest intent and the revision it was requested under. A zoom is not an intent (OA-20261201-01 = A, owner 12-08): `change_scale` and the debounced wheel `_on_request_rerender` keep the model selection and any pending scan, then `_redraw_vector_selection` draws the live `vector_selection_presentation()` again at the new scale. A selection follows its page: in single-page mode `VectorSelectionManager.redraw` draws only a selection of `view.current_page`, and a scan answer for a page no longer shown installs the index but drops the click (`PDFController._vector_page_on_screen`); a zoom on the selection's page draws it again. A refused delete toasts the reason sentence from `controller/object_op_refusals.REASON_SENTENCES` (an encrypted PDF: `VECTOR_PAGE_UNSUPPORTED`). The ExtGState table (B7 drafts 6c, design 9): `PDFModel.vector_page_source(page) -> (streams, frame, capture)` returns an `ExtGStateCapture` (table, digest, dependency record) that lives on `DocumentSession.vector_captures` for the published revision; `vector_index_current(page)` is the click-time identity check (`extgstate.identity_holds`, no resolve; a miss evicts the page's index, ink and selection and the click rescans once), `vector_page_capture(page)` is the same check for `vector_plan_inputs` and the commit (a miss is STALE, logged), and a publish (delete, Undo, Redo) recaptures on the new handle and keeps an index only when the table digest is unchanged. The scan job is schema 2 (table rows and digest, head limit 4 MiB). The captures are one resource cache: pages that share an indirect `/Resources` object share one table and one record set through `ResourcesMemo` (`model/vector_paths/extgstate.py`, per live handle and revision, 16 MiB cap, every hit checked by the page's own identity check and retried without the memo on a miss; the rebind on a candidate handle never uses it); `PDFModel.vector_capture_bytes()` estimates them (a shared table counted once) and `_trim_vector_cache` counts them with the indexes in D26's budget, dropping captures before any index (a dropped capture keeps its duplicate-key verdicts in the attestation map; design 9.9).

Pacing (D62): a delete, undo or redo works on a private draft, and one Qt-free clock per attempt (`commit_state.Pacer`, 50 ms) hands every whole-document pass to the controller's pump, which serves the event loop without user input (input queues and is delivered afterwards). Every pass yields, the outcome check included; after its last yield the edited page's content and all page objects are read once more, then one swap publishes. While a draft is unpublished `WriteGate.drafting` is true and `PDFModel.ensure_page_index_built` returns **False without building** for a rotated page (that read writes `/Rotate`): a caller must check the result and ask again later, as the controller's index batch, stale drain and prewarm do. Opening a document captures every page's ExtGState table (`_capture_vector_pages_at_open`, at most 2 s).

### 13.10 Vector history storage ladder (B7 drafts 6b, D45-D50)

Design: `plans/b7-drafts-6b-design.md` rev 3; decisions D45-D52 in `plans/b7-drafts-decisions.md`.

- **One boundary type.** A history boundary is a `StoredRevision` (`model/edit_commands.py`). RAM form: `DocSnapshot(bytes, StoredRevision)`, the bytes plus `book` / `xref_epoch` / `page_state`, BLAKE2b-256 cached lazily. FILE form: `FileRevision`, a private `hist_*.pdf` in the model temp dir with its `size`, its hash and the same metadata, never read as bytes (`ram_snapshot()` raises `TypeError`). Every site that sizes, compares, budgets or restores a boundary goes through `revision_size` / `revision_hash` / `ram_bytes_of` / `_ram_chunks`, never `len()` / `==` / `bytes(...)`; a FILE revision is no chunk of the RAM budget (`_unique_byte_total`). A reader pin lists every reader of `_before_bytes`, `_after_bytes` and `.before_bytes` (test_stored_revision.py).
- **FILE writers.** `write_file_revision(path, data)` (a RAM boundary's bytes, the spill) and `write_document_revision(path, write)` (the delete's `doc_bytes.save_private` plus the trailer tail patch) share `_sealed_file_revision`: write `<stem>.part`, close, re-read to hash (the FILE's hash, not the input's; a failed re-read is `doc_bytes.PrivateSourceReadError`), check the size when known, rename (`doc_bytes.rename_private_file`), never modify afterwards; a failed `.part` is removed when it can be, else left to the sweep. The byte primitives live in `model/doc_bytes.py` (`save_private`, `write_private_bytes`, `copy_private_file`, `hash_private_file`, `rename_private_file`, `read_private_tail`, `write_private_tail`); nothing under `model/vector_paths` writes a document otherwise (test_vector_paths_raw_save_guard.py). The delete's tail patch (`commit._with_trailer_file`) reads the tail with `read_private_tail` (the last 4 KiB for `startxref`, then from the xref offset), writes the replacement with `write_private_tail` (overwrite from an offset, then truncate: a shorter trailer leaves nothing after `%%EOF`), checks by reopening by path, and restores the kept bytes when the trailer does not read back, so both rungs hold the same bytes.
- **Dedup direction rule (D45).** `CommandManager._dedup_top_snapshot_pair`: two RAM sides compare bytes directly, two non-RAM sides compare `(size, hash)`, a mixed pair never deduplicates; in every case `_snapshot_metadata` must be equal. A FILE boundary is never re-pointed at a RAM one, and a non-vector command never receives a FILE revision.
- **The ladder.** A delete (`commit._run`) and a history step (`history._verify_and_publish`) capture their baseline once, try RAM, and on an allocation failure anywhere in the attempt (`doc_bytes.is_out_of_memory`) restart ONCE on FILE from the published handle after the baseline (and, for a delete, the live selection) is checked again (`STALE` on any change). The FILE attempt starts after the RAM attempt's `except` clause ended (the RAM rung returns `history._RESTART`), so nothing of the RAM attempt is alive. There is no third rung: an allocation failure on FILE is `VECTOR_MEMORY` (delete) / `VECTOR_HISTORY_MEMORY` (history). A FILE boundary of a history step has the FILE rung only. On FILE every file is reserved before anything is written (`PDFModel.reserve_attempt_file`) and released in the attempt's `finally` (`release_attempt_file(retire=not published)`); the draft or candidate opens from its own `live_` copy, never from a `hist_` file.
- **Sticky latch.** `DocumentSession.file_rung_latched` (`PDFModel.file_rung_latched` / `set_file_rung_latch`; one flag per session, shared by delete and Undo/Redo): set when the RAM rung ran out of memory and `file_rung_allowed` holds (set before the baseline re-check), so later steps skip RAM; cleared only by a disk refusal of the attempt's own writes (`VECTOR_DISK_FULL` / `VECTOR_HISTORY_DISK`). It is not part of `SessionTransferPayload`, so a moved tab starts unlatched.
- **Taint and permission (D47).** `DocumentSession.holds_encrypted_content` is set at `open_pdf` and `import_session_transfer` (from `source_is_encrypted`), by `insert_pages_from_file`, and by the controller for a merge into the current document (`PDFController.merge_ordered_sources_into_current` calls `PDFModel.note_encrypted_content`); it is never cleared. `PDFModel.file_rung_allowed(session_id)` is false when the session is tainted, its source is encrypted, the temp dir is the `cwd/pdf_temp` fallback (`_temp_dir_is_fallback`) or there is none (`temp_dir is None`; a folder removed on disk is not refused, `private_temp_file` recreates it), the session is gone or lost, or there is no document. Then RAM failure is the MEMORY refusal with no latch. Opening an existing FILE boundary is not gated by it (D48 (2)).
- **Spill before eviction (D50).** `CommandManager.prepare_record(cmd, lease, *, spill=)` and `prepare_step(direction, *, spill=)` hand the attempt's writer (`history._spill_writer`, `None` when `file_rung_allowed` is false) to the scratch manager only. `record()` and the redo branch of `prepare_step` run dedup, then `_spill_top_if_over_budget` (the budget decision on the deduped RAM total of the commands the count trim keeps: `_unique_byte_total(skip=)`), which, when that total exceeds the budget and the top command is a `VectorDeleteCommand` holding a RAM boundary, writes its RAM boundaries (the before-image un-aliased) to FILE and runs dedup again; then the trim. A redo whose spill was written puts a `copy.copy` CLONE with the FILE revisions on the draft's undo stack (and moves the saved marker to it when the marker was that command); the live command is never changed, and `on_published` / `PreparedHistoryStep.command` carry the live one. A spill that cannot be written (a storage failure or an unreadable re-hash) leaves the command in RAM, today's eviction applies, no refusal and no latch change; an allocation failure propagates to the attempt (the RAM attempt restarts on FILE; on FILE it is MEMORY). Real managers have no writer, so a legacy `record` / `execute` / `redo` never spills. `history._release_spilled` keeps what the published history reaches and retires the rest.
- **Sweep chokepoint (D47).** `PDFModel._sweep_history_files(collect=False)` is the one place a `hist_*` / `live_*` file (`.pdf` or `.part`) is deleted: it lists the temp dir once and queues to the retire queue (`_retired_live_copies`) every such file that `_reachable_temp_file_names` does not keep (the FILE boundaries the undo/redo stacks and saved marker of every session's manager and of the session-less legacy manager reach, an attempt's reserved files, the live lease's `pending_restore` while its `undo_record` is set, and the file every open handle reads, by `doc.name`), then sweeps the queue on every path (`_sweep_retired_live_copies`: a file that cannot be removed gets one `gc.collect()` and one retry when `collect` was asked or a file was newly queued, else it stays queued for the next sweep; on Windows a handle a reference cycle still holds keeps its file). Callers: `_publish_candidate`'s after-swap duties, `CommandManager.on_mutated` (set by the `command_manager` setter on real managers only, called by `record` outside a lease, `execute`, a legacy undo/redo and `clear`; the scratch managers of `prepare_record` / `prepare_step` never sweep), the `command_manager` setter, `close_session` (after the session is popped) and `close`. The outermost entries (`commit.commit_delete`, `history.step_verified_history`) sweep the retire queue with `collect=True` after the attempt's frame has returned (`history._sweep_refused_copies`). No refcounts, no deletion in eviction or dedup: a refused publication leaves every live file intact.
- **Classifiers.** `doc_bytes.is_out_of_memory` (`MemoryError`, `OSError(ENOMEM)`, MuPDF's allocation texts) is asked first; `doc_bytes.is_storage_failure` (`OSError` except ENOMEM, or `FzErrorSystem` naming a file operation) only around a write of the caller's own private path (`commit._writing`); a read of our own file raises `PrivateSourceReadError` (`commit._reading`, `copy_private_file`), never the disk refusal.

## 14. macOS Native Menu Bar

**Module:** `view/pdf_view.py:_build_macos_menu_bar()`, `_macos_menu_spec()`

On macOS, a native menu bar is built from a spec that reuses ribbon QActions:
- **App menu:** About, Preferences, Quit (role-tagged for OS relocation).
- **File menu:** Open, Save, Save As, Print, Close Tab.
- **Edit menu:** Undo, Redo, Copy, Paste (Copy/Paste use clipboard callbacks).
- **View menu:** Fullscreen.
- **Window, Help:** Standard macOS menu skeletons.

All keyboard shortcuts use `QKeySequence.StandardKey` constants (Cmd-mapped on
macOS: Cmd+Q, Cmd+W, Cmd+S, etc.).

On Windows/Linux, `_build_macos_menu_bar()` returns `False` as a no-op, leaving
existing platform-specific menu handling untouched.

## 15. PDF Standards Compliance Validation

**Module:** `model/pdf_validator.py`

`check_pdf_conformance(path) -> list[str]` validates ISO 32000-1 (PDF 1.7)
structural well-formedness:
1. Recognizable PDF version header.
2. Intact cross-reference table (PyMuPDF `is_repaired == False`).
3. Parseable, non-empty page tree; every page object and its content
   (streams, fonts, XObjects) resolve.
4. All in-use xref entries resolve to object definitions.

Returns an empty list if no issues detected; otherwise returns human-readable
warnings.

Encrypted/un-authenticated PDFs are reported as unable to validate rather than
silently passing.

XREF repair is automatic on open: `PDFModel.open_pdf()` checks `doc.is_repaired`
(the flag PyMuPDF sets when it rebuilds a damaged cross-reference table) and, if
set, round-trips the document in memory (`_repair_doc_xref_in_memory`,
`tobytes(garbage=1)` → reopen) so the active document carries a clean, consistent
xref. It deliberately skips `deflate=True`: re-compressing streams is the dominant
cost on large/image-heavy files (≈20 ms/MB) and adds nothing to a clean-xref repair,
so the round-trip stays at ≈2.5–5 ms/MB (~1.3–2.6 s worst case at the 512 MB open
cap; a real damaged 47 MB / 402-page file repaired on open in ~240 ms with content
byte-identical to the healthy file). Peak memory is ~1.15× file size (one
serialization buffer; the source streams lazily). Healthy files pay only a single
flag read; the round-trip runs only for damaged files. `check_pdf_conformance()`
then confirms restoration (the issue clears).
**Encrypted documents are exempt:** `tobytes()` emits a decrypted PDF, so a
round-trip would silently strip the password/permissions on the next save.
`open_pdf` skips the round-trip when `_doc_is_encrypted(doc)` (trailer encryption
string in `doc.metadata`, which survives auth and covers owner-only files);
MuPDF's repaired-but-encrypted doc is kept and a later full save with
`encryption=KEEP` writes a clean xref while preserving the encryption. Because the
save-over-open-file path closes and reopens the doc (to release the Windows lock),
the session keeps the open-time password (`DocumentSession.password`, in-memory)
and re-authenticates the reopened handle via `_reopen_doc_after_save` — otherwise
the live editing session would be left locked after an encrypted save-back.
There is no longer a manual "repair xref" toolbar action.

See `docs/pdf_compliance.md` for scope, limitations, and test coverage.


## 16. Evidence ingestion scripts (scripts/evidence_*)

Ingest and validation pipeline for external true-text evidence bundles (scripts/evidence_bundle.py, scripts/evidence_rederive.py, scripts/evidence_schemas/). Bundles are treated as untrusted data, never code; see module docstrings and --help for CLI flags and schema rules.

## Security integration contracts (2026-11-07)

This appendix describes the sixteen security patches and the CF18 integration in the current worktree; it does not certify final tests or app verification.

| Patches | Responsibility and contract |
| --- | --- |
| F1, F24 | `model/text_commit/cid_fonts.py`: bounded ToUnicode block scanning and lazy lookup indexes preserving record precedence. These do not fix the separate U+FFFD repair path (F4). |
| F2 | `utils/file_reveal.py`: resolve the Windows shell executable through the system location rather than current-directory executable lookup. |
| F3 | `model/pdf_optimizer.py`: disable Pillow's Ghostscript rasterizer at each image-transcode entry, including nested EPS payloads. |
| F7 | `view/dialogs/password.py`: mask password input by default. |
| F8, F11 | Optimizer encrypted-source intermediates stay in memory; re-encryption retains AES sources and upgrades RC4 to AES-256, translating revision-2 effective permissions. Output credential/permission policy is a separate residual. |
| F12, F14 | Linear FreeText `/DA` matching and escaped PDF-derived font-family values in HTML/CSS; these are parsing/rendering controls, not marker provenance. |
| F16 | `document_has_a_signed_signature` in `model/text_commit/inspect.py` resolves indirect/inherited `/FT` and fails closed for unreadable signature structures. |
| CF8, CF9 | Reference scanning and PDF number lexing avoid repeated suffix scans on long digit strings. New scan sites must retain the same bounded behavior. |
| CF11 | `thumbnail_render_scale` caps thumbnail height at ten times the 270 px width target, with the existing area bound. This is not the missing true-text raster cap (F25). |
| CF6 | Qt presentation uses `view.message_boxes.plain_text` at message boundaries. |
| CF5, CF17 | Annotation deletion, replaced content and undo/redo participate in save policy; xref-renumbering saves refresh annotation DTOs and open floating-note references. |

### Session state and public APIs

- `DocumentSession.opened_xref_length: int | None` and the read-only `PDFModel.opened_xref_length` expose the file's xref-table length at session open. It does not advance on save. Signed-note cleanup can empty only session-created objects above this floor that are no longer reachable; reachable cross-page replies and object/xref-stream containers remain protected. An unknown floor uses conservative fallbacks, with the detached-transfer residual recorded in TODOS.
- `DocumentSession.saved_content_replaced` and the `PDFModel.saved_content_replaced` property track replacement/removal of potentially persisted content. `PDFModel.note_saved_content_replaced(xrefs: Iterable[int] | None = None)` records it unless a nonempty supplied list is entirely above the known persisted watermark. Missing xrefs or an unknown watermark conservatively set the flag. Unsigned note deletion calls it without xrefs so newly created, deleted notes are pruned too.
- `CommandManager.rewound_since_saved` becomes true after a successful undo or redo and resets in `mark_saved()`. Either this flag or `saved_content_replaced` blocks unsigned incremental save in favor of a numbering-preserving `garbage=1` full save. Successful save clears the replacement flag; signed documents retain append behavior. These flags select serialization, not mutation rollback or marker authentication.
- `view.message_boxes.plain_text(text: str) -> str` leaves ordinary strings unchanged and HTML-escapes markup-looking strings inside a pre-wrap span for Qt AutoText. Apply once at the presentation boundary to untrusted names, paths and exception text; it does not set `Qt.PlainText` and must not be applied twice.

### CF18 serialization and suite-runner integration

CF18 routes full save and Save As through prune-then-pack serialization: first write with the branch's garbage policy, reopen and authenticate the pruned file, then pack with `garbage=0`, `use_objstms=1` and encryption KEEP. Deflate policy is unchanged. The unsigned note-delete path uses the replacement flag instead of the renumbering secure-save latch; other renumbering paths retain controller refresh. Snapshot restoration rejects conflicting live object/xref-stream containers. See the existing PITFALLS entry titled "`garbage>=1` + `use_objstms=1` in one save packs the unreachable objects into the object stream" for the failure mechanism.

`scripts/run_suite.py::pytest_command` emits repository-relative file arguments for repository-contained files because children run from `REPO_ROOT`; outside paths keep their original spelling. This avoids repeating a long checkout prefix for every pure-lane file and addresses Windows command-line overflow without changing lane supervision. Final combined checks and real app edit/save/reopen verification remain integration gates.


### Signature classification API: explicit unknown-state refusal

`model.text_commit.inspect.document_has_a_signed_signature(doc, *, require_known: bool = False) -> bool` preserves the default fail-closed boolean contract: ambiguous structures return `True`. With `require_known=True`, ambiguity instead raises `SignatureStateUnknown`, a `ValueError` subclass; unknown is neither proof of a signature nor permission to append. The way out (2026-11-14): `save_as(..., allow_signature_loss=True)` on an unknown state forces ONE full revision (`force_full_rewrite`: no in-place append, no signed append), and the Controller asks first (`_confirm_unknown_signature_state`, default cancel); note deletion no longer raises on unknown, it runs both the signed and the unsigned clean-up and leaves the decision to the save. `PDFModel.save_as` requests known state before save side effects, and `AnnotationTool.delete_annotation` does so before deleting the note. Legitimate malformed files whose signature state cannot be classified are explicitly refused rather than silently saved; known signed documents keep their existing append policy. This closes the cross-patch case where malformed or dangling `/FT` caused old note content to survive an append. Final combined/UI verification remains a separate gate.
