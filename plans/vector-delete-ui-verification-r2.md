# Vector delete UI, verification review r2 (B7 step 7, 12-23)

Per plans/owner-load-reduction.md §3.4. An independent read-only agent (deep-reasoner, Claude Sonnet, effort high, fresh context) read the contract, the tests and the recorded outputs, listed how all could pass while the contract is false, and named 8 production defects. The main session injected each one alone into an isolated copy of the working tree, ran the named test files, and restored the file. Two more defects (9, 10) come from the end-of-lane review's fixes. The owner approved the contract on 12-23 (OA-20261223-01, -02, -03 = A) and the default was then switched on (D66).

Environment: Windows 11, PyMuPDF 1.27.1, real window. The table was measured before the default changed, with the variable set to 1; the default change touches only `utils/feature_flags.py`. The last section was measured after it.

## Injected defects (production code only)
| # | Defect | First run | After the added test |
|---|---|---|---|
| 1 | the pump of a transaction also delivers user input | **survived** | test_vector_delete_wiring.py (every pump of a delete keeps user input out) |
| 2 | the outcome check skips the page objects | test_vector_delete_pacing.py | same |
| 3 | an undo/redo mismatch is ignored | test_vector_history_candidate.py | same |
| 4 | the encrypted-source refusal is gone | test_vector_commit_file_rung.py | same |
| 5 | every refusal clears the selection | test_vector_commit_file_rung.py | same |
| 6 | a `q..Q` block with one unselected path is deleted whole | test_vector_delete_plan.py (the reviewer expected a survivor; this file was not on its list) | same |
| 7 | click limit 0.2 s -> 0.5 s | **survived** | test_vector_click_deadline.py (the limit is the contract's) |
| 8 | a rotated page's index is built inside a transaction | test_vector_reentrancy_batches.py | same |
| 9 | the outcome check no longer yields | test_vector_delete_pacing.py | same |
| 10 | the edited page's own content is not re-read after the last yield | test_vector_delete_pacing.py | same |

## Evidence per contract row
| Row | Result | Evidence |
|---|---|---|
| 操作 | pass | before.pdf in the real window, mouse click, Delete key; exactly 1 path less. No marquee: the UI only sends click queries |
| 畫面 | pass | the window's own pixels before and after, at 100 % and 200 %: 16 and 60 pixels changed on the marked line, 0 elsewhere; after Ctrl+Z 0 pixels differ from before. Page rasters agree. The page is drawn at low resolution for up to about 1 s first, then sharp |
| 重開 | pass | save, reopen: not repaired, structure check clean, the line still gone |
| 文字、註解、連結、表單欄位 | pass | extraction and lists equal before and after |
| 加密檔 | pass | refused with the sentence for a user password and for an owner-only password; the session's own temp directory held no file, and a scan of the system temp directory found no plaintext copy |
| 大檔不凍結 | pass | Delete key to finished page, longest freeze: hvac 0.173 s, 334k 0.628 s (work 2.5 s and 44.4 s; the page repainted 40 and 782 times). Four combinations of file and rung, first and later deletes: at most 0.672 s; history data spilled to disk: 0.775 s. Input sent during the work arrives after it: a click on another line plus Delete then deletes that line too. The contract row said input is not accepted; corrected to say it queues |
| 復原／重做 | pass; the save pause is a known limit | Undo, redo, hashes, two rounds per file and rung (30/30 each), held Ctrl+Z with real window messages (real time stamps, Ctrl down), released in the middle of the second step: only that step finished, 334k 4 -> 2 and hvac 6 -> 4, 434 and 26 late key events dropped; negative control: with the filter switched off hvac undid one step more, so this check can fail. Ordinary history repeats while held, 6 -> 0; delete, Ctrl+Z and Ctrl+Y with a selection on another page, corrupted-data refusal: pass. Undo and redo at most 0.31 s without a repaint, opening 0.56 s. Peak private memory of delete, delete, undo, redo against the committed version c91f5a63: hvac 1,262 against 1,267 MB, 334k 2,524 against 2,365 MB (+7 %). Saving the 334k file freezes 1.4 to 2.1 s (hvac 0.20 s), the same without any delete: three native MuPDF writes in the existing save flow, about 0.67 s each. Outside the limit and a separate task, OA-20261223-03 = A |
| 復原／重做的拒絕訊息 | pass | test_vector_refusal_controller.py now compares every sentence word for word, undo and redo |
| 記憶體或磁碟空間不足 | pass; Windows text not run | fault injection; a really full 20 MB and 200 MB volume under Linux (WSL): refused, unchanged, selection kept. A full volume on Windows was not tested |
| 縮放 | pass | test_vector_selection_model_owned.py (real window: selection redrawn at the new scale, Delete deletes what is drawn); Delete at 200 % above |
| 點選 | pass | the 40 densest 5 pt cells of page 1, render included: hvac 0.001 s, before.pdf 0.037 s (up to 21,389 segments in a cell). "Too dense" was shown with the limit set to 0, no real page reached it. Clipped dot and its sentence in the real window. No ink, no pick: test_vector_real_ink.py, test_vector_ink_probe.py |
| 失敗 | pass | fault matrix, plus: a write made while the window is served is caught by a re-read after the last yield |
| 已知限制 | recorded | 84 of 2,500 grid clicks on the affected pages (3.4 %), CAD samples 0 (plans/b7-drafts-decisions.md, 6c); the antivirus-lock case was not reproduced |

## After the default changed (12-23)
- Variable not set, real window: the tool bar offers 編輯向量物件; mouse click and Delete key delete one line; Ctrl+Z and Ctrl+Y give the exact earlier and later document; saved and reopened, no repair, every object and pixel equal.
- `PDF_EDITOR_VECTOR_EDIT=0`: no tool bar entry, the mode cannot be entered, opening captures nothing, a stray delete signal changes nothing.
- Opening with the feature on: 574 samples of 200 KB and more, longest open 0.66 s (the 334k file).

## Residuals
- The last part of a delete that cannot yield grows with the page count: 0.265 s at 6,000 blank pages; extrapolated, not measured, about 1 s near 22,000 pages.
- Of the reviewer's other weaknesses, these were answered by new real-window runs: keys instead of controller calls, input during the work, window pixels, real repaints. These were not: the densest-cell clicks still call the model directly; the save and reopen rounds call the controller; ordinary-history repeats use synthesised keys; no person's hand was on the keyboard.
- The 0.2 s click limit is checked between candidate rows, so one extremely heavy row could overrun it (TODOS SF3). Not seen: the densest real cell takes 0.037 s.
- Clicked where nothing shows (12-23 probe): zero-length butt line, empty rectangle, zero-area fill and a clipped-away line are not picked; a white line on white paper is (paint counts as ink, D8), now written in the contract's known limits.
