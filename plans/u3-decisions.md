# U3 decisions (I/P, decided by the lane; no owner ask was needed)

- **D-U3-1 Thumbnails over a save.** The finished thumbnails carry over a successful save; a refused or failed save, a
  watermark, or anything unknown renders every row again. Evidence: 562 pages of 9 files, pixels before and after
  `save_as` identical (`probe_save_pixels.py`). Not covered: a file with maintenance pages queued (none in that sample).
- **D-U3-2 Search snippets.** One interpretation per page, recorded inside a neutral tile, replayed per hit without a
  scissor. A plain display list is NOT equal: it drops a space that sits in a clip of its own (all 23 pages of the office
  report lose spaces). A page that cannot be recorded falls back to the per-hit read.
- **D-U3-3 Direct clip stays refused; culled full-canvas replay is admitted by rule, built, off by default.** A
  view-sized canvas moves slanted edges (MuPDF cuts them with truncated steps at the canvas border). A full-size canvas
  that skips the off-view objects is bit-identical unless a skipped image use would have left a decoded copy that a drawn
  use of the same image takes. The first rule (no image outside the view) refused every view of HVAC p25 / p26; the rule
  now follows MuPDF's own cache key: 5,601 admitted views, 0 differ. Design, App figures: `u3-region-first-design.md`.
- **D-U3-4 F5.** Two rebuilds per F5, at two different scales (the hidden chrome, then the full screen), nesting depth 3,
  no loop. Left as it is: neither rebuild is redundant. The one CI hang is not explained.
- **D-U3-5 Native crash 0xC0000409: found and fixed.** It is Qt's fatal "QThread: Destroyed while thread '' is still
  running", not MuPDF: the worker thread was a child of its coordinator, which forgot it when the worker reported
  finished, a moment before the OS thread had left. All five sites (thumbnail, page render, plan preview, print,
  optimize) now build threads without a parent, as search, OCR and Ext-B already did; the worker registry owns them.
  Qt writes that message to the debugger on Windows, so no log ever showed it (`QT_FORCE_STDERR_LOGGING=1` does).
- **D-U3-6 The plan-preview thread ends with its coordinator.** Its event loop runs for a whole edit session, so without
  a parent it would idle until the quit gate; the coordinator's `destroyed` signal quits it.
- **D-U3-7 Region first ships switched off.** It passes its stop rule (visible part sharp 32-94 % earlier at p95) but the
  full page is later and the 250 ms target is still missed; turning it on by default is the owner's call.
- **D-U3-8 A text edit still renders every thumbnail again (left alone).** 402 of 402 on `test-large-file.pdf`, 12.4 s: the
  edit path bumps the render revision without naming its page. Naming it needs proof that an edit cannot change another
  page through a shared object. The save after such an edit is fixed: 11.0 s and 402 thumbnails -> 0.31 s and 0.
