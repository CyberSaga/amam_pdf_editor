# U1 report: read-only entries that write, and what stays alive after a close

Baseline `a040a3ad`, nothing committed. Finding IDs and decisions: `plans/u1-decisions.md`.

## Delivered

| Class | Fix | Guard |
|---|---|---|
| F-A: a read after an edit drops the edit (table above 200,000 slots) | the first write loads the rest of the table | `test_unread_table_before_first_write.py` |
| F-B: a snapshot gives the open document a new `/ID` | `no_new_id=1` by default in every snapshot writer | `test_readonly_entries.py` |
| F-C: an empty PDF name is glued to the next token on a write | `Document.save` and the in-memory writer pick options that keep it | `test_empty_name_survives_save.py` |
| D61: closed sessions | no leak found | `test_closed_objects_are_released.py` |
| F-G: closed detached windows stay in memory | separate patch `plans/u1-window-destroy.patch`, not applied | in the patch |

The corpus tool is `scripts/readonly_entry_sweep.py`.

## F-C, second round (2026-12-25)

The first full suite failed two tests, and the review probes found three more faults in the same code:

- the search read objects with `xref_object`, which `test_exact_object_text.py` does not allow;
- an open that compacts the table read all of it a second time (the xref repair did too);
- after a save and a snapshot, an undo brought the name back and the next write lost the image;
- a table above the size limit lost the image when the save packs object streams;
- a bookmark titled `Income / Expenses` counted as an empty name and made an optimized copy 271 KB instead of 30 KB.

All five are fixed, each red first (16 failed / 15 passed before the fix). Neither guard was changed.

## Review e79d5a30, third round (2026-12-25)

All on `3377f6eae9d1bc11` (334,093 slots, 1,310 pages). Other lanes were testing at the same time, so times compare
baseline and current tree in alternating runs; they are higher than on an idle machine.

- **Freeze before a vector delete, fixed.** From the start of the delete to the comparison of its draft, longest stretch
  without a repaint, 8 runs each: directly after the open 0.81 to 1.05 s on the baseline, 0.37 to 0.43 s now; after a
  snapshot 0.35 to 0.41 s and 0.35 to 0.39 s. The delete works 1.2 to 1.9 s longer in total, with the window repainting.
- **Real window, Delete key to finished page.** First delete after the open, longest stretch without an event-loop
  turn: images in memory 0.68 and 0.76 s (baseline 0.76, 0.79, 0.80 s), images on disk 0.80 s (baseline 0.65 s). With
  several of our own jobs running next to it, single runs went up to 1.13 s, and to 1.07 s on the baseline. The longest
  stretch is now, as on the baseline, the one at the end (see Open).
- **After an undo the window stands still for more than 1 s at times, on the baseline too.** This is not from this lane and is
  not fixed here. About a second after the undo has returned, event-loop work (thumbnails are taken in again) blocks for
  0.88 to 1.30 s in one piece, on the baseline for 0.61 to 1.53 s; the blocked time after an undo adds up to 2.6 to 2.7 s
  on both. The approved limit for undo is 1 s; the earlier acceptance measured the step itself. Redo at most 0.72 s,
  baseline 0.90 s; a delete after an undo 0.52 s.
- **Save As**, unedited, 3 runs each: baseline 3.26 / 3.87 / 4.09 s, now 3.27 / 3.99 / 3.95 s. In the real window, right after a
  delete: 1.67 s (memory) and 2.01 s (disk), baseline 2.03 s; the known limit is 1.4 to 2.1 s.
- **Undo images:** 48.3 MiB before and after each delete, as on the baseline (55.3 in the reviewed version), so the count of
  7 deletes in 512 MiB rests on the same sizes. The count itself was not run again.
- The byte search agreed with the object search on 2,126 of 2,127 corpus files; on the other it said "maybe", which only
  leads to the object search. Both found the same three files.

## What the corpus runs do and do not show

- Before the fixes, both sweeps (unedited, edited) started on all 4,419 distinct files and finished 4,385. 25 did not
  open: 19 are refused by PyMuPDF, 5 need a password, 1 has 10,000 pages and is refused by the application. 9 did not
  finish within 420 s or failed; they were run again with a limit of 2,400 s:

| File | Result of the second run (code before the fixes, unedited and edited) |
|---|---|
| `30c1fad08046fb07` | finished in 129 and 115 s; the only change is the trailer `/ID` from the preview (F-B) |
| `3377f6eae9d1bc11` | one reader does not end: `write_pruned_live_copy` with `garbage=3`, inside MuPDF's `pdf_save_document`. The other 61 were run one by one, see below |
| `2da2307afefe14c1` | time limit again, inside PyMuPDF's annotation list (`JM_get_annot_xref_list`) |
| `a33bc9ff49df1164` | time limit again, interpreting one page's content (a deliberate "bomb" file) |
| `cfd66f5577c92742`, `d004bae146c16d25` | time limit again, drawing a page (tiling pattern with tiny steps). The second one got only 50 s this time, after 420 s before |
| `4010d808557a7227` | the process crashes while drawing (0xC0000374), also with PyMuPDF alone |
| `f513f3b4b4a1cb22`, `77c8817ea016296e` | broken page tree (invalid page count; a cycle): there is no page to read |

So 6 files are still not fully covered: the four with the time limit, the crash, and `3377f6eae9d1bc11` for one reader.

`3377f6eae9d1bc11`, each reader in its own part, before and after the fixes, unedited and edited: no reader made MuPDF
rebuild the table and none moved `is_dirty`. Before the fixes the preview gave the open document a new `/ID`; after them
no trailer changes. What remains is the entry type of slots that a full write reads (`layout`, as in 526 other files).
Not covered there: the two optimized-copy entries (the tool skips them on large files) and the reader that does not end.

- After the fixes: 165 files in both modes, not the whole corpus. They are the 10 files whose content a reader changed
  before, the F-C, F-D and F-E files, and 150 random ones. The 10 content changes by `get_tiered_commit_engine` are gone.
  The content changes that remain are in five files and all come from turning a rotated page (lane A3). An earlier sweep
  after the first fixes stopped halfway and is not used.
- The empty-name search ran over 4,412 files (under 20 MB): the same 3 files hold one.

## Cost

- The search is about 2 us per object: 60,000 objects 0.12 s, against 0.06 s for the write itself. A copy opened from a
  whole write of a searched document is not searched again.
- The first edit other than a vector delete still reads a table above 200,000 slots in one piece (0.8 to 1.2 s once).
- An open that compacts or repairs keeps a spaced copy in memory, up to about 28 % larger on a file of small objects.

## Open

- For the vector-delete lane (B7): the stretch after an undo on `3377f6eae9d1bc11`, see above.
- F-E waits for OA-20261225-01. F-D and F-H are recorded, not fixed. F-F belongs to lane A3.
- F-A: the loss was reproduced on synthetic files only. The one corpus file with such a large table has an intact one.
- The preview entry (F-B) was not part of the full sweeps before the fix; it was called later on two corpus files.
- Freeze limit: the longest stretch of a delete on `3377f6eae9d1bc11` is the re-read of all 1,310 pages after the last
  repaint, the publication and the refresh (B7 design D62). On a busy machine it passed 1 s, on the baseline too.
- The explainer page for the F-E question is owed: this round could neither publish nor use another agent.
- A suite stamp needs `scripts/readonly_entry_sweep.py` staged or moved; staging was not allowed here.
