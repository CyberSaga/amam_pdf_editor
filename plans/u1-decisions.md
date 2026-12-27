# U1 decisions (read-only entry sweep, session and window lifetime)

Lane `lane/dec24-u1`, baseline `a040a3ad`. Class: I = internal, P = process, U/R/S = owner.
Evidence words: *reproduced*, *test*, *code* (read only), *judgement*.
Corpus files are named by the first 16 hex digits of their SHA-256 (the sweep's key).

## Found

| ID | What happens | Corpus | Evidence | State |
|---|---|---|---|---|
| F-A | A table above 200,000 slots is not walked at open. After an edit, a plain read of another page can make MuPDF rebuild the table from the file: the edit is gone and the file reads as unmodified | 1 of 4,419 has such a table: `3377f6eae9d1bc11` (334,093 slots, 1,310 pages). Its table is intact, so the loss itself was reproduced on synthetic files only. The largest table among the files the sweep finished has 156,342 slots | reproduced, test | fixed |
| F-B | Each inline-editor preview wrote a new `/ID` into the open document; with an indirect `/ID` an ordinary object changed too | the full sweeps before the fix did not call the preview. Called later on two corpus files (`3377f6eae9d1bc11`, `30c1fad08046fb07`): both. That it holds for every previewed file is code reading | reproduced, test | fixed |
| F-C | An empty PDF name before a number or reference is glued to it by MuPDF's tight writer. Save As without an edit loses the image or font | 3 (`1a797292e9192c0e`, `6245a949d6d74186`, `dd657f1723cf357b`) | reproduced, test | fixed |
| F-D | MuPDF gives an inline annotation without `/AP` an appearance and a new `/Rect` when the page is loaded; `is_dirty` stays False | 1 (`c327f921abfba23a`) | reproduced | recorded, not fixed |
| F-E | A whole-file write that keeps the encryption damages a stream in some encrypted files (PyMuPDF alone does it). `4c021f37d739c823`: Save As gives a file without a readable page, the open page is blank afterwards, and the render and print copies are blank before any save. The other four lose only their XMP metadata; three of those already refuse Save As (signature state unknown). Saving back onto the file appends and is intact | 5 of 74 encrypted | reproduced on the current tree | refused since 2026-12-27 (OA-20261225-01 = A), see 11; the write itself is scheduled in `TODOS.md` |
| F-F | Text, search and image hit-test reads turn a rotated page to 0 and back | 36 of 36 files with a page turned by 90, 180 or 270 degrees | reproduced | belongs to lane A3 |
| F-H | Adding a text box to a page whose image has the empty name drops the image: MuPDF's content cleaning (`clean_contents`) cannot resolve `/ Do`. Same with PyMuPDF alone | the 3 F-C files at most; synthetic file only | reproduced | recorded, not fixed |
| F-G | A closed detached window keeps its view, controller and model (about 200 Qt objects) until the application quits | any | reproduced | separate patch |

D61: a closed tab does not survive. Weak references to the session, document, command, history and capture all die on
the real path delete -> undo -> redo -> close (test). This agrees with D64.

## Decisions

1. **I. F-A: walk the rest of the table right before the first write, not at open.** An edit is the only thing a repair
   can drop, so a session that only reads pays nothing. Cost once per session, measured: 200,100 slots 0.9 s, 1,000,000
   slots 6.5 s, 8,000,000 declared slots with 1,000 objects 8 s. Raising the open-time cap would put that on every open.
1a. **I. F-A: a vector delete walks in steps.** Review e79d5a30 found that the walk and the write after it ran as one
   stretch (0.62 s became 0.97 to 1.00 s on `3377f6eae9d1bc11`; the approved limit is 1 s). The delete now takes the
   write lease without the walk (`begin(holder_prepares=True)`) and walks with its own pump before anything is copied.
   A pump handler that raises refuses the delete and leaves the walk to the next write. Every other first write still
   walks in one piece: about 0.8 to 1.2 s once on that file. No approved limit covers those entries.
1b. **I. F-A: a save to another path does not walk.** Without an earlier write there is no edit to lose, and the save
   loads every object itself. A save back onto the open file does walk: on a damaged table the append fails, and the full
   save after it ended in `PermissionError` (reproduced on the baseline too, test).
1c. **I. The outcome check of a delete does not make the same canonical text twice in a row.** Same answers: only the text
   of the previous object is remembered, and equal text gives equal canonical text. In the real window it helps the
   pumped part of the check (15 to 18 s, baseline 21 s, one to three runs), not the re-read of the pages after the last
   repaint: there the two texts differed in form and nothing was reused (0.50 to 0.57 s, baseline 0.53 s).
2. **I. F-A: keep the handle MuPDF repaired.** At that moment no edit exists. Swapping the handle inside a write entry
   would invalidate what the caller already holds.
3. **I. F-B: `no_new_id` defaults to 1 in every snapshot writer.** The injected serializer hid the write from the static
   guard; a safe default needs no guard. The user's own saves still write a new `/ID` (test).
4. **I. F-C: choose the options inside `Document.save`, not at each caller.** All writers end there or in
   `serialize_in_memory`. A file with an empty name is written spaced, without object streams and without `clean`,
   because both of those lose the name too. Every other file is written byte for byte as before.
5. **I. F-C: a table above 200,000 slots is written spaced without a search, unless the write packs it.** Object streams
   and `clean` lose the name whatever the spacing, so such a write searches the table whatever its size (1,000,000 slots
   3 to 5 s). The first version lost the image there (reproduced with a lowered cap, test).
5a. **I. F-C: a large table is searched once per content, not once per copy.** Review e79d5a30: a packed save of
   `3377f6eae9d1bc11` had grown by 0.65 s and an undo image from 48.3 to 55.3 MiB. Now (1) a copy opened from a whole write
   takes over what is known about its source; (2) when nothing is known, the packed save searches the bytes it has just
   written (0.05 s) instead of 334,093 objects (0.6 s); (3) a vector delete searches a large table with its pump running,
   so both undo images are written tight again. Large tables only: an undo image of another structural edit is still
   written spaced when nobody has searched the table (55.3 instead of 48.3 MiB on that file).
6. **I. F-C: the print helper writes spaced always.** It does not load `model.doc_bytes`; its bytes live for one job.
6a. **I. F-C: the search reads exact text in bulk** (`utils.pdf_object_source.printed_objects`), not `xref_object`. Same
   cost (60,000 objects 0.12 s; `xref_object_exact` 0.49 s). The reviewed list in `test_exact_object_text.py` is unchanged.
   Corpus, 4,412 files under 20 MB: byte-identical to `xref_object_exact` on 4,385; 10 differ because MuPDF rebuilt the
   table during that very read (the second read is identical, and the search now starts again after a rebuild); 17 were
   refused or locked. The same 3 files hold an empty name.
6b. **I. F-C: a rewrite during the open does not search; it writes spaced.** The compaction and the xref repair close the
   handle they read, so a search there was a second read of the whole table for nothing. Cost: spaces in the in-memory
   copy (32 to 42 MB on a file made of 199,000 small objects); the user's save is tight as before.
6c. **I. F-C: "no empty name" is not kept across a write into an old slot.** After a save and a snapshot, an undo put the
   name back at its old number and the next write lost the image (reproduced, test). Text is now checked
   where stored object text is written back (page undo, stream and annotation restore, `xref_set_key_exact`), a test lists
   every other `update_object` caller, and a write with `garbage` 2 or more starts the search again. Wrapping
   `Document.update_object` instead was tried and dropped: it hid the real caller from the write guard.
6d. **I. F-C: a slash inside a string is not a name.** 11 of the 14 corpus hits of the first pattern were strings. A bookmark
   titled `Income / Expenses` cost a file its object streams: 271 KB instead of 30 KB from the fast optimizer preset.
6e. **I. F-H is recorded only.** The loss is in the page rewrite of an edit, not in a read or a save, and needs a design for
   the content pipeline.
7. **I. F-D is recorded only.** Loading the page is enough to trigger it, so no reader of ours is at fault.
8. **P. F-G is delivered as a patch** (`plans/u1-window-destroy.patch`, checked on a scratch copy of this tree). The window registry in `main.py` is B7's wiring (D30, D31). The patch covers
   secondary windows only; an old primary window after a promotion stays as it is.
9. **P. The view-leak guard is not touched.** Lane U5 is changing it.
10. **P. `/LC 1.0 -> /LC 1`: no owner question.** MuPDF retypes whole-valued reals in what it writes, never in the handle
    it reads. 1,108 of 4,385 files held at least one retyped number. On the sampled pages (at most 6 per file, 5,096 of
    16,416) two files rendered differently after a write, and neither was caused by the retype: one is F-C, one is F-E.
    This says nothing about the pages that were not sampled, nor about other viewers. In 10 further files the write to
    compare with failed (MuPDF: syntax error in an object, or an invalid key), so nothing was compared:
    `12cc65e222f51d78`, `176ef523a383236a`, `221baba068523537`, `1202e4c94155a002`, `e27b6af9ecbce8cc`,
    `ede76ce3aaa8a5d9`, `13ba78671c0ceaaf`, `26fd407cdfe12ec6`, `4fef58de1f25259b`, `cb27ff919c525e06`.

11. **I. F-E: the damage is read from the file's structure (2026-12-27).** Two shapes lose content: `/StmF` and `/StrF` name different
    methods, or a stream has a `/Crypt` filter. Compared with a real write and re-read, stream by stream, on 76 encrypted
    corpus files: exactly the five files of F-E. `ichiji` and `secHandler` differ too, but only in a stream that was empty;
    nothing is lost, so they are not refused. A write-and-compare before every save was not taken: about 2 s on 144 MB.
    Files and hand-offs (save, print, optimize, detach) refuse both shapes. Snapshots inside the program refuse only the
    first shape and `/Crypt` on something other than metadata, because damaged metadata shows on no page.
    Correction after review, same day: an append is wrong on the first shape too (a text box saved back onto
    `bug1782186` blanked its page, reproduced). So a file whose page content is at risk is view only: `PDFModel._before_write`
    refuses every write before it starts. On the four metadata files an append is right and stays (three of them never get one: their signature state is unreadable, which forces a whole write); an edit that will need a
    whole write warns once (`UNSAVABLE_EDIT_MESSAGE`), and a change of existing OCR text is refused, as Undo cannot take it back.

## By-products, not in scope

- `4010d808557a7227`: rendering ends the process now and then (heap corruption, 0xC0000374). Reproduced with PyMuPDF
  alone, so it is not one of our readers.
- One inline annotation makes `get_all_annotations` raise; the controller then shows an empty annotation list
  (reproduced on `c327f921abfba23a`).
- `model/watermark_raster.py` draws in a child process that does not load `model.doc_bytes`, so an empty name has no
  protection there (code reading). It is reached only for a document that is already marked changed when it opens; none of
  the three F-C files is.
- Nine files read `is_dirty` as True directly after `fitz.open`. The application still shows them as unmodified.
