# A4 hand-off report: the OCR text layer outside Undo / Redo

State: uncommitted in lane/dec24-a4, base a040a3ad. Decisions: `plans/a4-decisions.md`.

## What holds now (each pinned by a test)

- Undo and redo move ordinary edits only; every page shows the OCR text accepted last, once. Routes: `SnapshotCommand`, `AddTextboxCommand`, `EditTextCommand` (Tier 0, Tier 1, consented rebuild) and the verified vector step.
- The four gaps the design left unproven: shared / inherited resources, CJK, a renumbering save, the full Tier 1 replay.
- Pages that share /Contents arrays or resource tables stay apart: an added text box or image shows on its own page only.
- Every layer write needs the write gate; while another transaction holds the document it refuses before the first byte.
- OCR text lands where the reader sees it on pages turned 90 / 180 / 270 degrees, with a crop box or a user unit (a defect of the base commit).
- Redacted OCR text does not come back through undo or redo, and is not in the saved file.
- OCR alone makes a session dirty; dirty compares with the text in the file on disk. U2-1 and U2-2 pass; for U2-3 A4 gives the right session answer.
- A fault while a layer goes back on leaves document, stacks and counters as they were, also on the second page of a document step.
- A page somebody else changed (font or stream) still refuses the undo.
- What a vector delete removed is in no object of the saved file: RAM and FILE storage rung, after delete / undo and redo / two deletes, saved to the same path and to another, also for a layer that came with the file (`test_ocr_history_faults.py`).
- Add image, add text box, delete, delete on two pages, move (image, text box), rotate, resize and the clean-up at save: when the OCR layer cannot go back on, everything is as before (pages, annotations, pixels, counters, dirty state) and the operation works on the next try; when the take-back fails too, the session is marked damaged.
- A rollback keeps the OCR accepted after the redaction it takes back.
- A page another program cropped, turned, scaled or gave a /CropBox equal to its /MediaBox: add text box, Tier 0, Tier 1, delete image, undo, redo, save and the optimizer's clean-up work, the OCR is there once and in its place, and a redaction takes the right line (`test_ocr_foreign_files.py`).
- A layer another program rewrote (text, visible ink in the Form or in the call, /Matrix, content in front) is never taken off: text and pixels are the same after each edit, undo, redo and save. What a vector delete or a redaction removes is not kept by it, also when a table is deleted and the file is saved in place (one revision).

## Review
- Independent review of 12-24 (`tmp/pairs24/review-7450aec4.md`): verdict FIX, three required points and one remark.

| Point | Checked how | Result |
|---|---|---|
| 1. deleted vectors stay in the file behind CALL | reproduced: 14 red tests (`tmp/r2-faults-red.log`) | fixed, A4-D13 |
| 2. half-done page when the layer cannot go back on | reproduced: 20 red tests, also the clean-up at save, which the review did not name | fixed, A4-D14 |
| 3. A4-D5 filed as an internal decision | read: the design names it as open for the owner | queued: OA-20261224-01, OA-20261224-02 |
| Remark: a rollback loses newer OCR | reproduced: 3 red tests | fixed, A4-D15 |

- Second review of 12-24 (`tmp/pairs24/review-2a870028.md`): the fixes above confirmed; verdict FIX, two required points.

| Point | Checked how | Result |
|---|---|---|
| 1. a page cropped elsewhere: the first edit loses the OCR and damages the session | reproduced: red tests, five kinds of boxes (`tmp/r3-red.log`, 67 failed in all) | fixed, A4-D17 |
| 2. a layer rewritten elsewhere is deleted without a word | reproduced, also for ink in the call, a /Matrix and content in front, which the review did not name | fixed, A4-D18, A4-D19 |
| Found while fixing: the recognised strings of a rewritten layer stay in the saved file after a redaction | `tmp/probe20.py` | fixed, A4-D20 |

- Third review of 12-24 (`tmp/pairs24/review-728f3cd6.md`): the earlier fixes confirmed; verdict FIX, one required point.

| Point | Checked how | Result |
|---|---|---|
| Base /Contents and /Resources went through text: native text gone for other readers after a save, a picture gone on the screen | reproduced: 51 red of 138 tests (`tmp/r4-red-final.log`), both corpus files among them | fixed, A4-D21; read back with pypdf and pikepdf (`test_ocr_object_values.py`) |

- Fourth review of 12-24 (`tmp/pairs24/review-f2a18b4e.md`): the earlier fixes confirmed; verdict FIX, one required point and one remark.

| Point | Checked how | Result |
|---|---|---|
| Undo after a save puts objects back with generation 0, the page names `4 1 R`: text gone for other readers | reproduced: 36 red of 59 tests with the fix switched off (`tmp/r5-red-final.log`), both corpus files, with and without OCR; also after a text box and an incremental save alone, which the review did not name | fixed, A4-D22 |
| Remark: the page that shares tables with a page with OCR writes into the shared one | reproduced: 6 red tests (`tmp/r5-iso-red.log`) | fixed, A4-D23 |
| Found while fixing: the append onto a signed file loses the generation the same way | red with the fix switched off | fixed, A4-D22 |

- The fixes of the fourth review have not been reviewed yet. This window may not start another agent.

## Suite on the FINAL tree
- After the fourth review's fix, one file at a time: 77 files that use page snapshots, undo, the OCR layer or the signed append: 3247 passed, 0 failed, 1 skipped, 6 of them hold no tests (`tmp/r5-list.txt`, `tmp/r5-result.txt`). Not run here: `test_text_commit_ui_real_corpus.py` (16 minutes; the external suite runs it).
- Random steps with saves in between on files whose objects have generations (`tmp/probe50.py`): 261 sequences, 3,383 steps, 896 saves, no wrong reference and no lost text. With / without OCR (`tmp/probe15.py`): 200 sequences, no difference.
- Corpus (`tmp/probe46.py`, `tmp/probe48.py`): every file up to 3 MB with a generation other than 0 in plain sight. Recognise twice, text box, save, undo, redo, undo, each with a save: 11 files right; 4 have no /Contents on page 1; `issue15577` and `issue7496` cannot be read by qpdf after a plain MuPDF save either, without any edit (`tmp/probe47.py`). The same with a consented rebuild and no OCR: 8 files right, 4 could not be edited (refused or no text), the same 5 others left out.
- After the third review's fix, one file at a time: 145 files, 9228 passed, 0 failed, 14 skipped, 3 of them hold no tests (`tmp/r4-result.txt`); random comparison with / without OCR: 200 sequences, 2,400 steps, 213 vector deletes, no difference (`tmp/r4-probe15.txt`); attach and detach on the first page of 4,220 corpus files up to 1.5 MB (`tmp/probe33.py`, `tmp/r4-corpus.txt`): the exact page object comes back and the native content is the same for qpdf, except that one page with `/Contents null` comes back without that key, which means the same.
- That external run on the tree before the third review's fix: 19,409 passed, 0 failed (as the review reports).
- Not run here: the external controller runs the whole suite and lint after this window. Its run on the tree BEFORE the second review's fixes: 19329 passed, 0 failed (`tmp/pairs24/full-af88dd262ff1.log`).
- After the second review's fixes, one file at a time: 144 files, 9087 passed, 0 failed, 14 skipped, 3 of them hold no tests (`tmp/r3-result.txt`); random comparison with / without OCR (`tmp/probe15.py`): 400 sequences, 4,800 steps, 412 vector deletes, no difference.
- After the first review's fixes, one file at a time: 110 affected files, 8213 passed, 0 failed (two hold no tests, `test_ocr_e2e` is skipped: it needs the recognition engine); lists and results `tmp/r2-fast-result.txt`, `tmp/r2-slow-result.txt`. Not run in this round: `test_text_commit_ui_real_corpus.py` (16 minutes) and the unaffected files
- Two copies of one file, with and without OCR, random vector deletes / undo / redo / highlights / text boxes / new and cleared OCR: 120 sequences, 1,440 steps, 131 vector deletes, no difference in pixels or outcome, no layer over replaced content, no deleted stream in the secure-saved files (`tmp/probe15.py`).
- One flaky test, not from this change: `test_vector_spill_before_eviction.py::test_the_budget_decision_counts_the_deduped_total` uses the byte total of one run as the exact budget of the next, and a snapshot of the same document is now and then a few bytes shorter. Measured without OCR: 2 of 400 on the base commit, 4 of 400 here (`tmp/probe14.py`).

## Content dropped in a merge or rewrite
| Dropped (file, section) | Where it lives now (file:section, or "discarded: <why>") |
|---|---|
| `model/pdf_model.py` `_apply_ocr_now`, private /Contents array and manual rollback | `model/ocr_layer.py` `attach`, `model/ocr_history.py` `accept` (all or nothing) |
| `test_vector_write_gate.py` "undo drops OCR", "both results on the page" | same tests, now "undo keeps OCR once" and "written in order, the last one stays" |
| `test_ocr_proof_and_fifo.py` two results on one page | same test, replaced per A4-D4 |
| `test_frame_key_revision.py` half-written page after a failed OCR | same tests: a failed OCR changes nothing, a written one refuses the old table answer |
| `test_text_index_gate.py` "a failed OCR drops the answer" | same test: failed changes nothing, written drops the answer |
| `test_text_commit_persistence.py` `ocr_stream` with the app's OCR | the case writes unmarked invisible text (still refused); a new test pins undo / redo over the managed layer, also after a renumbering save |
| `vector_reentrancy_harness.py`, `test_vector_reentrancy_history_step.py` teardown | also marks the OCR saved, because OCR alone now raises the close question |
| `test_ocr_layer.py` "a moved page refuses the layer" (other /MediaBox raises) | discarded: that refusal WAS review finding 1; the test now pins the place on the paper, the redaction mapping and /UserUnit |
| `test_ocr_layer.py` settle, case `digest-broken` | same test: such a call now keeps its number and loses its base values; detach leaves it |
| `test_ocr_layer.py` helper `marker` used `ocr_layer._print` | the helper prints the value itself, with the real generation; expected values unchanged |
| `test_ocr_model_insert.py` fixture built with the app's OCR | the fixture writes unmarked invisible text, what the test is about; managed text is covered in `test_ocr_history_edges.py` |

## Checks not run
| Check | Why not | Blocks merge? (yes / no, with reason) |
|---|---|---|
| Whole suite, repo-wide ruff | runs outside this window | yes, the push gate needs the stamp |
| Review of the review fixes | no second reviewer allowed here | yes, project rule for a diff over 3 files |
| Answers to OA-20261224-01 and -02 | the owner's | yes: the first changes what the user can do, and there is no switch |
| Real recognition (Surya) and a hand run in the window | tests supply the recognised spans | no: the recognition code is not changed |
| Peak memory and time of undo on a very large scan | not measured | no: to be measured with a real file |

## Known limits
- Undo of a whole-document step checks and writes every page's layer: 300 pages with 60 OCR lines each take about 0.3 s, without OCR 0.005 s (`tmp/probe21.py`).
- Files other programs changed were made with PyMuPDF, not with Acrobat or another product.
- On a rewritten layer a new recognition is a second copy of the text for the search (A4-D19).
- There is no "clear this page's OCR" command in the window; `PDFModel.clear_ocr_layer` is ready for it.
- Adding an image whose OCR layer cannot go back on changes nothing, but the window shows no message: that slot has none for any failed insertion (as on the base commit).
- U2-3's `SessionTransferPayload.from_model` still counts `edit_count` / `pending_edits`; that patch belongs to U2.
- Found, not fixed (same without OCR): MuPDF's compact writer loses an empty resource name, so the picture of `issue13610.pdf` is gone after a save or a whole-document undo; `pretty=True` keeps it (`tmp/probe30.py`, `tmp/probe32.py`).
- Found, not fixed (same without OCR): a vector delete refuses, and changes nothing, when a stream's indirect /Length has a generation that is not 0 (`tmp/probe32.py`).
- Read in the code, not reproduced, the same without OCR and not on an undo path: other writers name an existing object with generation 0 or use `update_object` on one (`text_paint_state.py:1129`, `watermark_rendering.py:215`, `annotation_tool.py:747-755`, `page_refs.py`, `inspect.py:1090`). A file with other generations could lose a reference there for other readers. A slice of its own.
- OCR text without the marker is not managed: a new recognition adds to it.
- Found, not fixed (older than A4, same with and without OCR): deleting an image on a page whose content STREAM another page shares removes it from both pages (`tmp/probe13.py`).
- Current text of deleted pages stays in memory until the session closes.
