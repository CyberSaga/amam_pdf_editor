# U2 sequence fuzzer: report (2026-12-25)

Baseline a040a3ad.  Tool: `scripts/run_sequence_fuzz.py`, `scripts/seqfuzz/`.  Tests: `test_scripts/test_u2_seqfuzz_core.py`
(pure rules), `test_scripts/test_u2_seqfuzz_regressions.py` (shortest sequences against the real app).
Decisions: `plans/u2-decisions.md`.  Proposed product changes: `plans/u2-product-fixes.diff`, superseded, see next.

**State after the integration with A4 (12-25).** U2-1, U2-2, U2-6 and U2-7 are fixed: the first three by A4, U2-7 in
`_apply_redact_insert_body` (A4 had fixed it under recognised text only). Their entries are gone from `known.py` and their sequences
hold with nothing masked. U2-3 (its form without OCR) and U2-4 are open and pinned. Sections 1 to 6 describe the baseline
a040a3ad. Where they say that an undo brings recognised text back, or that a rebuild writes it again, D48 to D52 hold now: a redaction takes the
recognised text it covers for good (A4-D6), and nothing else may.

**Follow-up on 12-25.** U2-8 and U2-9 remain open and unmasked. Both reproduce on 00026de5 and a040a3ad
using the 00026de5 tool. U2-10 came with A4 and was fixed in the watermark renderer. See [U2-10](u2-10.md).

U2-10 (fixed) **A watermark on a page with recognised text lost its font** on the screen and in the saved file (`MARK_MISDRAWN`; `vertical`, seeds 710 and
714: `ocr_apply watermark:add`, either order). `Page.insert_font` looks a font up in `Page.get_fonts()`, which also lists the fonts of Forms. The Form
of the OCR layer has a font named `helv`, so the watermark's `helv` counts as there and is not put on the page. Every page without a `helv` of
its own was affected. Installing the missing page font fixed both operation orders and the replays of seeds 710 and 714.

U2-9: a rebuild after the undo of the same rebuild moves 34 to 205 words outside the edit (`cad`: `text_edit:rebuild@0/0.7 undo text_edit:rebuild@0/0.7`,
`OUTSIDE_TEXT`). The first one does not, and two in a row do not. The cause was not looked into.

U2-8 (seed 703): after a real rebuild, an edit in place, its undo and a save, the redo of
that edit is refused (`HISTORY_REFUSED/redo`, "the page is no longer as it was"; `streams`, `cad`, `layout`). Shortest form:
`text_edit:rebuild@0/0.344 text_edit:strict@0/0.739 undo save_reopen:save_as redo` (`streams`). Without the save, or without the
rebuild, the redo goes through. No recognised text is involved, and a040a3ad does the same. The cause was not looked into.

## 1. The six stops of run3 (330 sequences x 25 steps): all six were tool errors

| Stop | Shortest form | Cause | Correction |
|---|---|---|---|
| layout, seeds 104 119 121 126 127: `ValueError: cannot convert float NaN to integer` | one step: `vector_delete:click@0/0.901` | The index says NaN for the width of a pen it does not know; the app's own reader guards for it (`model/vector_paths/index.py`, `_click_arrays`). The driver widened the edit region by that number, although the picked path is a FILL, which draws no pen. 8 of the 430 paths of that page are like this. | `driver.pen_width`: only strokes have a pen. A stroke of unknown width is skipped before the delete, with its reason, because nobody could state its region. |
| cad, seed 126: `LEAK_PROCESSES/close`, `copilotapp.exe` | none, it did not repeat | Windows keeps a process's parent id after the parent ended and gives that id to a new process. `winproc.children` compared ids only. | A process older than its recorded parent is not its child. Parent and age come from one kernel list that has both for every process; an unreadable list is an error. |

The second cause was reproduced, not only read: 16 parents each left an orphan and ended, and the 360th new process got
one of those ids. It had started nothing; the old code credited it with `python.exe`, the new code with nothing. The ids of
run3 itself were not recorded, so that this happened there is an inference (the program is not started anywhere in this
repository). The detail now holds the process id.

**The first correction was half a one.** It read the age by opening the process and reported a process whose age it could not
read. Windows refuses that for services and elevated programs: 127 of 285 processes on the machine used. A replay on
2026-12-25 therefore reported `MicrosoftEdgeUpdate.exe (7104)` as a leak; that process had been started two days before the run, by a parent
that had ended. The old code still named this very process as a child of a program starting now under that parent id, the new code
does not. The kernel's list (`NtQuerySystemInformation`) agreed with the old source in all 157 ages and 285 parent ids that could be compared.

The six original sequences, same seeds and same steps, now end `ok`.

## 2. Four more tool errors found on the way

* **The pump was not an event loop.** `processEvents()` without a running loop never carries out `deleteLater()`, so objects
  the app had let go of stayed alive in every run. Sending those events by themselves is wrong as well: it overtakes
  others, and a thread deleted before its own `finished` arrives never ends for its owner (seen as an OCR run that does not
  end; that was the tool, not the app). The pump now runs a real `QEventLoop`. Pinned by
  `test_the_pump_runs_deferred_deletes_and_keeps_the_order_of_events`.
* **The encryption check needed pikepdf**, whose DLL Windows application control blocks since 2026-12-25 on the machine used. The
  dictionary is now read as written from the trailer with PyMuPDF. It is a check of the file, but no longer by a second library.
* **One defect came back under a second name.** The flag of U2-3 stays set until a save, so an edit and its undo after the move
  were reported as a new `DIRTY_SPURIOUS/undo` (4 of 44 sequences of run4). The same steps end `ok` with the U2-3 fix, so
  it is one cause. A stuck flag is now one finding until the app clears it or a save leaves it; a flag that is lost
  after it is still named.

* **A rebuild was allowed to lose recognised text.** The tool took a consented rebuild for a step that clears its line. It is
  not: see "Recognised text under a rebuild" in 3.
* **An undo was allowed to lose the recognised text that a table delete had taken.** See "Recognised text after an undo" in 3.
* **A screen that was not drawn again passed.** Until the sixth review of 2026-12-25 the check let 1/2000 of the page differ, and only
  counted differences above 64. One word or one path is less. A made-up defect in the running app, a screen that keeps the first image of
  every page, ended `ok` after 9 of 15 edits (a cell in `synthetic`, a word in `cad` (2), `streams` and `layout`, a path in `cad_rotated` (2), two of eight words in
  `office`). Now no pixel may be off by more than 8, on every page in the viewport, and the sharp image must have arrived: `STALE_SCREEN` after all 15.
  Not named is the delete of a `layout` path that nobody can see (no pixel changes by more than 6). The app's own image is equal to the last bit in 1,194 of 1,199 checks, off by at most 5 otherwise.
* **An old screen passed on a page with a watermark.** The bullet above did not hold there until the seventh review of 2026-12-25. The app draws such a page
  from a copy of the document that it keeps (`PDFModel.cached_isolated_copy`), and the tool asked the app for the image to compare with: out of date, both showed the
  same old page. The tool now draws its own image from a copy made for each observation. Made-up defect in the running app, a kept copy that is not renewed: 11 of 11 sequences
  (text edit in place, rebuild, rotation, table delete, undo; `synthetic`, `encrypted`, `cad`, `cad_rotated`, `office`, `layout`) ended `ok` before and are `STALE_IMAGE` and `STALE_SCREEN` now.
* **A workers' copy without the recognised text passed.** Only its pixels were compared, and that text has none; a search reads this copy. Made-up defect, the copy made before the
  recognition stays in use: 5 of 5 sequences (`synthetic` (2), `encrypted`, `cad`, `office`) ended `ok` before and are `STALE_WORKER/ocr_apply` now. Text, place, visibility and number of the lines are compared.
* **Two more checks that a watermark switched off,** found by looking for the same kind of gap: the text of a saved page was not compared when the page had a watermark, and of several watermarks on a page
  a missing one was not seen. Both are now read from the text of the marked page (`SAVED_TEXT`, `MARK_NOT_DRAWN`).
* **A watermark that changes its look passed.** Until the eighth review of 2026-12-25 only the texts and page numbers of the list were compared. The tool draws its image from that list, so
  a wrong list made list, screen, basis and file agree. Made-up defects in the running app (`synthetic` and `encrypted`): the look changes at a save, a reopen, a moved tab or the turn of another page;
  an add or an update ignores the style; every drawing is moved, too faint or askew; the file stores another style than it shows. All 20 runs ended `ok` before; now they are
  `MARKS`, `MARK_MISDRAWN` and `SAVED_MARKS`, and the same sequences without a defect are `ok` (D44).
* **Damage of up to 48 levels passed in a saved page with a watermark.** The wider limit was meant for the ink of the watermark and held for the whole page. Made-up defect: a save with a watermark darkens the
  light fills of both pages by 38 levels; page 2 was reported, page 1, with the watermark, was not. Now both are `SAVED_PIXELS`: the wider limit is gone (D45).
* **A correct edit in place was reported** (`streams`, seed 952 of run19; two steps: `rotate:90@0/0 text_edit:rebuild@0/0.411`). "filler" (22 pt) became "Fz001" (33 pt) with the same font, size, start and
  baseline. The tool gave a new text room to grow only when it had more letters, so the last digit counted as text outside the edit. Room now follows the width (D43).
* **A save that removed or changed a password passed.** Neither the entries that hold the passwords nor the question whether the file asks for one were
  compared. Made-up defects: the user's password removed, the user's changed, the owner's changed, in `encrypted` and `encrypted_user`. With the old
  rules three of the six ended `ok`, two as a tool error (the check read on in a file it could not open) and one was named. All six are named now.
* **A step that did nothing passed.** A vector delete that leaves its path, a table delete that leaves the rules and a watermark that is listed but not drawn
  ended `ok` in the running app; they are `VECTOR_PATHS`, `TABLE_RULES_KEPT` and `MARK_NOT_DRAWN` now. What the app raises while a step asks it for
  its targets was a tool error and is `STEP_RAISED`.

* **A rotation that destroys the page passed.** The turned page was compared by its angle and the number of its characters, and every later step, a save too, took the damaged page as its basis. Made-up
  defects in the running app: the content of the page is emptied, its drawings go, everything moves by 2 pt. All 15 sequences in nine cases ended `ok` with the old rules, a blank `cad_rotated` that was saved among them;
  all 15 are `ROTATE_PIXELS` (with `ROTATE_TEXT`, `ROTATE_PATHS` and `ROTATE_PICTURES` where these are harmed) now (D46).
* **A save-as that destroys the file it leaves passed**, and so did a file that is emptied when the app closes: only the target of a save was read. Three sequences, `ok` before, `FILE_TOUCHED` now (D47).

None of these defects was seen in the app itself: see the last runs in 6.

## 3. Product defects (each pinned by a green test that names it; `scripts/seqfuzz/known.py`)

| Id | Shortest sequence | What happens | Root cause | State |
|---|---|---|---|---|
| U2-1 | `ocr_apply` | Recognised text is not an unsaved change: the tab closes without a question and the text is not in the file (measured: no tab left, no dialog, no token in the file). | `PDFModel.session_has_unsaved_changes` asks the command history and the tools; OCR is neither (plan A), and only raises `edit_count`. | Fixed by A4 |
| U2-2 | `text_edit, ocr_apply, undo` | The undo of the earlier edit on that page is refused for good, with every older step behind it. | The undo wants the page it left; OCR text changed it. Known: `plans/ocr-layer-survives-undo-design-astra.md`. | Fixed by A4 |
| U2-3 | `text_edit, undo, tab_detach` | A tab without unsaved changes arrives in the new window as unsaved. | `SessionTransferPayload.from_model` has its own definition of unsaved: it adds `edit_count` (an undo never lowers it) and `pending_edits` (maintenance work). | Needs a design, see 4 |
| U2-4 | `tab_detach`, then close the window | View, model and controller of the closed window are never freed: 8 of 8 alive after 8 moves, 109 MiB more from the first to the eighth. | `main.py` releases the window but nothing deletes the view (`close()` only hides it). Noted before in `docs/PITFALLS.md` ("close() only hides a PDFView"), as a cost for tests. | Needs a design, see below |
| U2-6 | page at 90, 180 or 270 degrees, `ocr_apply` | Recognised text is written at the wrong size and place: at 90 and 270 degrees an 80 x 10 pt line is drawn 72 pt high and 420 pt long, at 180 degrees it starts at its end. Searching and selecting hit the wrong spot, and deleting a table beside it takes letters of it. | `PDFModel.apply_ocr_spans` gets boxes in displayed space, turns them into page space and takes size and baseline from there, where a sideways line's height is its width. No OCR test had a turned page. | Fixed by A4 (A4-D11) |
| U2-7 | page at 90 degrees, `ocr_apply`, `text_edit:rebuild` (`shared`); upright by the model alone | A consented rebuild silently erases drawings (table rules, boxes) that lie outside the edited text, under a neighbour that overlaps it. The neighbour may be recognised text or ordinary visible text. Undo brings the drawing back; nothing tells the user that it is gone. | `_apply_redact_insert_body` erases the line art under EVERY run of the overlap cluster, but writes only the text of the untouched ones again. | Fixed (A4-D24) |

U2-6 was found on 2026-12-25 by seed 402 (`OCR_LOST/table_delete`, 24 steps, three cases); two steps are enough:
`ocr_apply:now@1/0.912 table_delete:one@1/0.904`. The tool had not looked at the place of recognised text before; it does now.

**What is let through under U2-6 and U2-2.** The first form of both rules was wider than the defect (review of 2026-12-25): any
loss of a line once misplaced, on any page and by any step, and any refused undo while OCR text had changed on any page. Now:

* U2-6 is a line written astray on a page at 90, 180 or 270 degrees (`OCR_MISPLACED_TURNED`), and the loss of that line to a table
  delete on the same page no more than one letter height away (`OCR_LOST_MISPLACED`). At 0 degrees the code is
  `OCR_MISPLACED`, every other loss is `OCR_LOST`; neither is on record.
* Only a table delete may take recognised text, and only what touches the table's own frame. MuPDF's letter box is taller than the
  drawn one by 0.155 of the letter height on one side (4, 10 and 24 pt letters, four directions), so the rule allows 0.16.
* A vector delete and a text edit, in place or rebuilt, lose no text, so ANY recognised line lost there is `OCR_LOST`, inside the region too.
  Until the second review of 2026-12-25 such a loss inside the region was not reported at all, and one beside it was put down
  to U2-6. A made-up defect that takes the OCR text in the selection box of a vector delete ended `ok` with the old rules and
  is `OCR_LOST/vector_delete` now. The app does not have this defect: see 6.
* U2-2 is the refused undo or redo of a text edit whose own page has other OCR text than the edit left there. Measured in the app: the undo of
  a vector delete, table delete or rotation goes through across OCR text, and so does that of a text edit when the OCR is on
  another page. A refusal there is `HISTORY_REFUSED`, not on record.
* U2-7 is ink that a rebuild took (nothing got darker) outside its region and only under recognised lines that lie on the replaced text
  (`REBUILD_ERASED_UNDER_OCR`). Any other ink is `OUTSIDE_PIXELS`, not on record; so is the same defect under a visible neighbour, which the
  tool does not tell apart.
* Results count the defects on record by code, not only by name.

* The undo or redo of a text edit restores its own page only: OCR text lost on another page is `OCR_LOST`.

**Recognised text under a rebuild.** Until the third review of 2026-12-25 the tool let a real rebuild lose any recognised text on its
line without a word, or put the loss down to U2-6. What the app does, measured: a recognised line that overlaps the edited run is erased
with it and written again at the same place, in the same size and still invisible (it moves to the end of the drawing order; undo and redo
keep it too). If erasing would take a glyph that is not written again, the edit is refused and rolled back. The app loses nothing here:

* 36 aimed probes (6 cases, 2 places, the line over, beside and far along the edited text): 26 edits applied (24 real rebuilds), 5 of them with the line on
  the edited text (`shared` twice, `office`, `layout`, `vertical`), no line lost or moved. In the other 10 nothing was applied.
* The 26 sequences of the earlier runs that asked for a rebuild on a page with recognised text (29 requests) were run again: 21 were real
  rebuilds, no loss. The results now say `rebuilt` for each applied text edit.

Two made-up defects in the running app, a rebuild that forgets to write the line again and one that writes it visibly, ended `ok` with
the old rules. They are `OCR_LOST/text_edit` and `OCR_SHOWN/text_edit` now (the second is a new rule, for every step).

**Recognised text after an undo.** Until the fourth review of 2026-12-25 the tool asked an undo only for the lines that were on the
page before it. Lines that a table delete takes are not, so their loss was not reported, or was put down to U2-1 when they were in the
file. Now every line that the recorded state holds must be back, in its place, once. A text edit restores its own page only; there the
lines of the other pages must stay as they are. The app does not have this defect:

* 60 aimed sequences `ocr_apply, table_delete, undo, redo, undo` (5 pages of 4 documents, the lines at 10 to 20 heights): in 19 of them the
  table took one or both lines; each undo brought them back and each redo took them again.
* Pinned for lines planted since the file was opened and for lines in the file. A made-up defect, an undo that restores the table but not the
  lines, ended `ok` with the old rules and is `OCR_LOST/undo` now.

The same change covers all steps: a line that moves, changes its size or is written twice ON ITS PAGE is reported wherever it
happens, in the saved file too. This report first said "written twice" without that limit, which was wrong: see the next paragraph.

**Recognised text on a page where it was not recognised.** Until the fifth review of 2026-12-25 the tool asked what a step had lost, not
what it had added. A second copy of a line on another page was reported after an undo, a redo or a refused step only; after every
other step, and in the saved file, it was not, and on a clean document it was put down to U2-1. Now a line that a step adds is
`OCR_STRAY`, in the file `SAVED_OCR_STRAY`, unless that step recognised it on that page. The pages that no operation aims at (21 of the
23 of `office`, none in the other cases) are read for such lines too, about 10 ms a step.

* Made-up defect in the running app, a recognition that also writes its lines on the next page: `ok` with the old rules in `synthetic`, `shared` and
  `office` (there the next page is one that is not observed), `OCR_STRAY/ocr_apply` with the new ones.
* The app was not seen to do this: no such finding in the runs of 6.
* A recognised line that lies wholly inside a deleted table and is still there afterwards is `OCR_KEPT/table_delete`. The 60 aimed sequences above
  were run again: 60 `ok`, same results.

A table of all operations times all harms (lost, moved, larger, twice, visible, on another page, on a page that is not observed) is tested, so
that a new operation cannot be left out.

Not told apart: another fault that also misplaces lines on a turned page only. The pinned sequences turn red when U2-6 is fixed.

U2-4, evidence against another cause: the same script without the fuzzer, plus `view.deleteLater()` after the close, leaves
0 of 8 alive (27 MiB). That is not yet a fix: a view must not be deleted under a thread it is the parent of, and a promoted
secondary window is still referenced as the primary one. Owner: `main.py` window registry with `controller/worker_registry.py`.

**Open, cause not known (U2-5):** closing and reopening the same small file costs about 2.5 MiB of private memory each time
(plain app, no fuzzer, 40 cycles, second half). The same work with PyMuPDF alone and with `PDFModel` alone costs 0 to 1 KiB,
and the number of Python objects does not grow. It is therefore native memory of the view or controller layer. The soak
reports it; no rule fails on it.

## 4. The proposed product diff: U2-1, U2-6 and U2-7

`git apply --ignore-whitespace plans/u2-product-fixes.diff`.  Tried in a scratch copy of HEAD:

* The four sequences that U2-1 alone stops end `ok` with it; without it all four stop.
* 11 affected test files are green there: OCR model, proof and controller, the vector/OCR and hand-off reentrancy files, tab
  detach (2), drag back, session taint, multi tab, and one that proves the patched tree was the one imported.
* `vector_reentrancy_harness.py` changes by one line. It clears the unsaved state by hand before it closes its window; without
  the line all 16 tests of `test_vector_reentrancy_ocr.py` meet the new "unsaved" question, which is what the fix is for.

* U2-6: size and baseline are read from the box as displayed. The new test in `test_ocr_model_insert.py` fails at 90, 180 and 270
  degrees and passes at 0 without the fix; all four pass with it. The three pinned sequences and the seed 402 one end `ok` there,
  so the lost letters were a consequence. Eight OCR and write-gate test files and `test_vector_reentrancy_ocr.py` are green.
* Six of the 11 files above (tab detach (2), drag back, hand-off reentrancy, multi tab, session taint) had run with U2-1 alone. They were run
  again with both changes: green (151 passed, 1 skipped).

* U2-7: only the boxes of the edited runs lose their line art. The new test in `test_ocr_model_insert.py` fails without the fix for a
  recognised and for a visible neighbour, at its last line, and passes with it; the pinned sequence ends `ok` there. Nine test files of the text
  edit and OCR paths are green in the scratch copy with all three changes (725 passed, 5 skipped).

Done on 12-25: the rows of U2-1, U2-6 and U2-7 are in `RECOGNISED` and their entries of `known.py` are gone.
Conservative on purpose: an undo that drops the OCR text leaves the document marked unsaved.

**U2-3 has no diff.** The obvious one (use `session_has_unsaved_changes` alone) was tried and withdrawn: `edit_count` is also
the only sign of a write that is not in the history, and two tests pin that such a tab arrives as unsaved
(`test_tab_detach.py::test_model_import_transfer_uses_independent_document_and_empty_history`,
`test_tab_drag_back.py::test_adopted_tab_joins_the_window_as_the_active_tab`). The fix must tell an undone edit from a write
outside the history. Until then the error is on the safe side: a question too many, no lost work.

## 5. Text fidelity of an edit in place

Until the review of 2026-12-25 the tool asked only whether the new characters were there. It now compares how the replaced text
was drawn with how the new text is drawn (`scripts/seqfuzz/fidelity.py`): font, size, direction, paint, baseline, start, letter gaps.
Made-up defects in the running app, same edit, without and with these rules:

| Defect | Without | With |
|---|---|---|
| 10 % smaller | passes | `EDIT_SIZE` |
| baseline 0.5 pt higher | passes | `EDIT_BASELINE` |
| Helvetica -> Times | passes | `EDIT_FONT` |
| letter gaps 0.2 pt wider | `EDIT_TEXT_MISSING` (by luck: the last letter left the box) | also `EDIT_SPACING` |

The cases in which an edit in place can succeed were run again with text edits only: 24 sequences, 112 edits in place applied, no finding.
Not seen: a horizontal and a vertical scale that change against each other, and the outlines of the glyphs.

**Four cases never accept an edit in place.** This is the product's refusal, not the tool's path:

| Case | run3 | run5 | Planned without writing (reversed text) | Refusals |
|---|---|---|---|---|
| `office` | 0/42 | 0/8 | 0 of 735 targets, all 23 pages | `no_source_match` 392, `mc_wrapper_not_pure_layer` 275, `tj_multi_item_array` 60, `evidence_mismatch` 8 (in the runs also `target_reconstruction_unverified`) |
| `office_encrypted` | 0/42 | 0/8 | not planned separately (same document) | same reasons in the runs |
| `layout` | 0/38 | 0/8 | 0 of 125 targets, a random sample of both pages | `no_source_match` 82, `mc_wrapper_not_pure_layer` 40, `evidence_mismatch` 3 |
| `vertical` | 0/42 | 0/8 | 0 of 11 targets, the whole page | `no_source_match` 11 |

Three other replacements per target (last letter doubled, last letter dropped, first letter exchanged) were refused as well.
Control through the real inline editor (mouse click, typing, wait for the preview): 5 targets in each of the four cases and in
`synthetic`. The target, its source reference and the answer were the same as the tool's 25 times out of 25; for the four cases Apply
was disabled every time. Until this review the tool sent the request without the preview's token, which the editor never does; it
now asks for the preview and commits with its token. The tool does not open the editor widget itself.
So in these four cases the consented rebuild is the only text edit that was exercised, and it is exempt from the fidelity rules.

**A request that allows a rebuild is not a rebuild.** The app tries the edit in place first. In `synthetic` three requests of three
landed in place, in `shared` two of three; the tool had exempted all of them. It now reads what happened from the app's commit
outcome. An edit that landed in place is held to the rules above and to its own box, plus room for longer text along its line.
45 sequences of two such requests each (9 cases, 5 places): all `ok`, refusals included. An edit that ends as a rebuild without consent is
`REBUILD_WITHOUT_CONSENT`.

## 6. Runs on the final version, and what a clean run does not say

66 sequences (11 cases, seeds 400-403 and 500-501, 25 steps): 66 `ok`; U2-1, U2-2, U2-3, U2-4 and U2-6 were met and counted. 37 edits
in place were applied and held the fidelity rules (`synthetic`, `shared`, both encrypted synthetic cases, `streams`, `cad`). The six
stops of run3 and the four of run4 were replayed on this version, same seeds and steps: all `ok`.

After the two rules above were narrowed, the 28 of these sequences that had met U2-6 (24) or U2-2 (4) and the two-step form of seed 402
were run again: 29 `ok`, for the 28 with the same step results and the same counts per defect. Under U2-6 there were 32
`OCR_MISPLACED_TURNED/ocr_apply` and 4 `OCR_LOST_MISPLACED/table_delete` (seed 402 and its short form), no other loss; under U2-2 19 refused undos.
22 new sequences (11 cases, seeds 600 and 601, 25 steps): all `ok`. The other 38 were not run again: the narrowing changes only what
is counted under these two names.

After the rules for lost OCR text and for edits in place were tightened, all 88 sequences above (66 and 22) were run again: 88 `ok`,
every step with the same result as before, no `OCR_LOST` (rebuilds were still exempt then, see 3). 50 of them hold a vector delete (42 in all) or a text edit (57) on a page
that had got OCR text earlier. 33 new sequences (11 cases, seeds 700-702, 12 steps, only OCR, vector
delete, text edit, undo and redo): all `ok`, 50 vector deletes and 14 edits in place applied, no rebuild among them. Pinned besides: a vector delete whose selection box holds two recognised lines, and an edit
in place under two of them, asked for both ways.

After the third review all 121 sequences of these runs (66, 22 and 33) were run again: 120 `ok`, one stopped by the
process check described in 1, a tool error that is corrected; that one was run again and is `ok`. 58 new sequences: 36 (6 cases, seeds 800-805, 10 steps, only OCR, text edit,
table delete, undo, redo) and 22 (11 cases, seeds 810-811, 25 steps, all operations): all `ok`, 61 real rebuilds, 29 of them on a page with
recognised text. None of the random sequences met U2-7; it was found by a hand-written one.

After the fourth review all 179 sequences of these runs (121 and 58) were run again: 179 `ok`, every step with the same result as
before. 11 of them hold the 12 undos of a table delete on a page that had got recognised text before; in 3 of these undos the table had taken
lines, and all came back. 43 new sequences: 32 (4 cases, seeds 900-907, 10 steps, only OCR, table delete, undo, redo) with 15 such undos, 6 of
which brought lines back, and 11 (all 11 cases, seed 910, 25 steps, all operations): all `ok`. The results now give the number of recognised
lines after each step (`ocr`), so that such a loss can be read from them. While this was built the tool itself made
one false `STALE_WORKER/open` in `cad`: it hashed the pictures of a page (D34). No earlier version did so.

After the fifth review the 74 of the 222 sequences of runs 8 to 14 that the new rules can touch (a table delete on a page with recognised
text, or `office` with recognised text) were run again: 74 `ok`, every step with the same result as before. The other 148 were not run
again: in all 222 a recognition added exactly its two lines and nothing but an undo or redo raised the number (counted by the review from the stored
results). 23 new sequences: 11 (all 11 cases, seed 920, 25 steps, all operations) and 12 (`synthetic`,
`shared`, `office`, seeds 930-933, 10 steps, only OCR, table delete, save, detach, undo, redo): all `ok`.

After the sixth review all 245 sequences of runs 8 to 17 were run again on the final version: 245 `ok`, every step with the same result
as before (1,659 applied edits, turns, undos, redos and watermark steps; the three encrypted cases 53 sequences). New: 22 sequences (all 11 cases, seeds 940 and
941, 25 steps, all operations): all `ok`. While the rule for table rules was built it reported one sequence falsely
(`cad_rotated`, seed 403): 64 paths there draw nothing, and their empty box lay "inside" the table. They are left out now.

After the seventh review all 267 sequences of runs 8 to 18 were run again: 267 `ok`, every step with the same result and every defect on record met as often as before (run8 had stored these counts by name only). In them 359 edits, turns, undos and redos were applied
after a watermark had been added earlier in the sequence, and recognised lines were in the document at 3,256 steps. 33 new sequences (run19: 11 cases, seeds 950-952, 10 steps, no moved tabs): 32 `ok`, one the tool error of seed 952. After its correction the 101 sequences
with an edit asked for as a rebuild in the six cases where it can land in place were run again (104 such edits): 101 `ok`. 22 new sequences (run20: all 11 cases, seeds 960 and 961, 25 steps, all operations) on the version of that review: 22 `ok`.

After the eighth review the 99 of the 322 sequences of runs 8 to 20 that add a watermark were run again: 99 `ok`, every step with the same result and every defect on record met as often as before
(after a watermark had been added: 22 save-as, 11 saves, 11 saves with reopen, 55 moved tabs). The other 223 were not run again: without a watermark the list is empty and none of the new rules has anything to compare.
33 new sequences (run21: all 11 cases, seeds 970-972, a watermark and 10 steps, no recognition and no vector delete): 33 `ok`, with 44 added and 11 updated watermarks, 55 saves and 22 moved tabs.

After the ninth review all 322 sequences of runs 8 to 20 were run again: 198 of them hold the 440 applied rotations. 319 of them gave the same step results and the same defects on record as before; seed 952 of run19 ended `ok` where the
old version had stopped by a tool error. In this run strokes, fills and pictures were compared at every step: 320 `ok`, and two `layout` sequences (run12 seed 811, run20 seed 960) stopped at a correct save, which had dropped a fill that draws nothing (D46).
The comparison was then limited to rotations, nothing else was changed, and both ended `ok` with the same step results as before. The six stops of run3 were run again on the final version: 6 `ok`.
33 new sequences (run22: all 11 cases, seeds 980-982, two rotations and 10 steps): 32 `ok`, one stopped by the same save and `ok` on the final version.

* The page thumbnails at the side are not looked at: an old one is not seen. Neither is what the app prints or exports.
* A watermark is drawn by the app's own function (`apply_page_overlay`), on the tool's copy, and its look and place are then read from the page. Along its line the place is known to half a letter only: a
  smaller shift that is the same everywhere is not seen. The fuzzer asks for one line of Latin text and for two styles; watermarks of several lines or in CJK text are not exercised.
* Links, bookmarks, form fields, annotations and the document's information (title, author) are not compared: a step or a save that loses them is not seen.
* The copy that the app keeps for pages with a watermark is judged by its image only. It is used for nothing but images, so recognised text missing from it harms nobody.
* The workers' copy is compared; the search itself, its list of hits and its marks on the page are not run.
* The room that an edit in place may use is checked for text that moved, not for a drawing that is lost there.
* A step takes its candidates from the app's own lists of tables and paths. A list that is out of date and too short shows as `skipped` only.
* A picture on the screen that differs by 8 levels or less from the right one is not seen; so is a change of the page that small.
* The screen is compared at the step's end, up to 10 s later: how long an old image stayed is not measured. Pages out of the viewport are looked at when they come into it.
* The passwords are compared as written in the file. A save that wrote the same passwords with new random values would be reported; the app does not do that.
* The pages that no operation aims at are read for recognised text only. Other damage there (21 pages of `office`) is not seen.
* The child process of the vector scan is replaced by a scan in the tool's own process (`Driver._adopt`), so a leak of that process is not seen.
* Vector delete is refused on encrypted files and finds no editable path in `cad` (ecc-dwg); it is exercised by `cad_rotated`,
  `synthetic`, `shared`, `office` and `layout`. `cad_large` had one directed sequence only.
* A vector delete is checked for pixels and text outside its region and for the number of strokes and fills that are gone. Another path deleted INSTEAD of
  the selected one, inside its region and with as many strokes and fills, is not seen.
* A rebuild may move its neighbours, so the pixels of its whole line are not compared: a drawing lost on that line (U2-7) is not seen there.
* An edit in place must leave the characters beside it where they are, also in the room that a longer text may use (`EDIT_NEIGHBOUR_MOVED`).
* The place and size of a recognised line are those of its letters' outer box; letters that change places inside it are not seen.
* A picture that is drawn in another order, inside the region of an edit, is not seen.
* A rotated page is compared after it was turned back on a copy, with the limit of 8 levels: pixels, places of the text, boxes of strokes and fills, pictures. The image of the turned page itself is compared
  with the document only (`STALE_SCREEN`).
* A drawing that goes without changing a pixel, because something covers it or an empty clip hides it, is reported after a rotation only. A save does drop such drawings: the app cleans the pages it edited (`clean_contents`), and
  MuPDF leaves out what draws nothing (`layout` page 1: one fill, no difference at 288 dpi; `ocr_apply:now@0/0.559 save_reopen:save_as`).
* Only the files that the app opened or saved in the run are watched for changes (`FILE_TOUCHED`), at the end of each step. Other files that it might write are not, except readable copies of an encrypted document.
* The recognition engine is a stand-in; coordinator, thread and document write are the app's. That the real engine returns displayed
  coordinates is read from `OcrTool.ocr_pages`, not measured with it.
* Threads and direct child processes are checked at the end, windows of moved tabs too. Memory and handles are measured by
  `soak`, not judged. A grandchild process whose parent ended is not seen.
* The screen is offscreen Qt with in-process rendering.
