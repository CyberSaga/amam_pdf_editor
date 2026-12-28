# U4 report: copy-on-write of shared Form XObjects, and connected selection (PROTOTYPE)

State 2026-12-25, base `a040a3ad`, nothing committed. No product module imports `model/form_proto/`, no flag was turned
on: this shows a mechanism and measures it, it is not a shipped feature. Decisions: `plans/u4-decisions.md`.

## What was built

| Module | Does |
|---|---|
| `topology.py` | every painted form occurrence of a page: chain of `Do`, matrices, inherited state, marks around it |
| `fork.py` | copy-on-write of one occurrence; proof over every object that nothing else changed |
| `edits.py`, `ink.py` | delete and move paths inside a form; Tier 0 text through the shipped engine, unmodified |
| `glyph_text.py` | characters exchanged glyph by glyph in kerned arrays and private encodings, at equal advance |
| `connect.py`, `style.py` | "select connected" and "same style" over the existing `VectorIndex` |

## Census (`scripts/census_form_topology.py`, 4,419 distinct files under `test_files/`)

4,399 read, 2 over budget, 14 locked, 4 not openable. 1,334 files paint forms, 59 nest them, 53 paint one form more than
once; deepest chain 9, most uses of one form 804. The chain alone lets 16,601 of 17,135 occurrences be forked (refused:
471 `form_kind`, 55 `structure_parent`, 4 `form_geometry`, 3 `container_without_resources`, 1 `malformed_content`).
Encryption, signatures, cycles and stale walks are checked at the edit and are not in these counts.

## Edits on real files (`scripts/probe_form_edits.py`)

238 files, the sample of the first round. One file cannot be saved by MuPDF (`invalid key in dict`), so 237 ran. An edit is
`ok` only if every proof in the script's header holds in MuPDF and Poppler, with 0 of 255 difference outside its place.

| Edit | Attempted | `ok` | Files with an `ok` | Failed a proof |
|---|---|---|---|---|
| Text, shipped Tier 0 | 575 | 82 | 24 | 0 |
| Text, glyph exchange | 575 | 219 | 34 | 0 |
| Delete a path | 393 | 323 | 158 | 0 |
| Move a path | 393 | 81 | 77 | 0 |

The rest refused or is counted apart as not proved: invisible 1 / 12 / 44 / 6, visible in one engine 26 deletes, returned
ink differs from the ink taken away 9 moves. For those 9 the bounds were read, not the pictures: nothing was lost to compare
with, the path was partly covered, or it touched the page edge. The commonest refusals are `no_source_match` (421) for
Tier 0, `target_not_bound` (249) for the exchange and `anchored_paint` (255) for moves.

**`xobject-1p` (80/90).** The file is SHA-256 `2cdee708...`: the funnel script as of `487c119d` reports 80 of its 90 samples
as `target_in_form_xobject`; the present script binds first and reports 4. Lifting the form gate alone commits 0 of 90
(78 `no_source_match`, 2 `font_custom_differences`, 2 `tj_multi_item_array`, 8 without two characters to swap). The glyph
exchange commits 66 of 90, all `ok`; 14 titles are really painted twice, 2 do not bind, 8 have nothing to swap.
"Commits" means a swap of two neighbouring characters at equal advance, not free text.

## Connected selection (four drawings)

| File | Paths | Ends only | With T-junctions |
|---|---|---|---|
| `0f75dd10` | 4,063 | 0.01 s | 0.7 s |
| `1580cbc9` | 13,228 | 0.16 s | 2.2 s |
| `c994e9f8` | 19,530 | 0.10 s | 1.6 s |
| `d2796443` | 414,510 | 1.7 s | refused, over 300 million pairs (31 s) |

With T-junctions half of the smallest drawing is one component (52 %; 13 % with same style): useful only with the style
filter. Correctness is shown against a brute-force reference on random lines, not against what a draughtsman would select.

## The counterexample review

19 tests failed on the first version. All pass now, and the same class was looked for elsewhere:

| Defect | Now |
|---|---|
| `/Contents` lost a stream's generation: blank page in Poppler | references kept as written |
| Dropping the old name made another occurrence vanish | dropped only when no stream reachable from the copy invokes it; every stream but an image is searched, whatever its `/Type` or stray keys say (also Poppler's lookup, patterns, glyph procedures, appearances); unreadable content keeps the name |
| Self-painting form, equal-length change, page over budget | `cycle`, `stale`, `budget` |
| Move under inherited soft mask, pattern or pen; text clip before the `Do` | `inherited_state`, `clipped` (also a render mode inherited by a nested form) |
| Miter tips and dots beyond the /BBox | exact tips between lines; an upper bound at curves, for dashes on curves and at legs an engine may drop (next section) |
| Word spacing for code 32; `"`; also `TD` leading | counted in the advance; inherited |
| Nested leaf without `/Resources`; marks around the `Do`; a copy painted by another occurrence | `leaf_without_resources`, `marked_content`, `painted_twice` |
| Squeezed pens, unread `gs`, inherited names in style keys | not equal unless proved |
| Text on turned pages with `/UserUnit` (found while fixing) | extraction mapped with `PageVisualFrame.quarter_turn` |

## The second review (two leftovers)

- **A move could still be cut by the /BBox.** The tip at a curve was taken from its end tangents, but engines join the
  pieces of the flattened curve; a square-capped dash on a curve was missed too. Now each piece is bounded by the fan of
  directions the control points allow. A third case of the class was found while fixing: MuPDF drops a line shorter than
  about 0.0003, so its two neighbours meet in one sharp corner that nobody counted. Against both renderers the old bound
  was too small on 6 (MuPDF) and 24 (Poppler) of 800 random paths, and on 25 of 800 with tiny legs (MuPDF); the new one on
  0 of 6,400 (2,400 at 144 dpi, 4,000 at 72 dpi). This is measured, not a proof for every engine. The price: a smooth
  circle with miter joins is refused within 0.41 of its half width of the box, and a curve that turns by half a circle or
  more within the full miter limit.
- **A fork could still make another form vanish** when that form had no `/Resources` and a wrong `/Type` or a stray key
  such as `/N`: it was not searched for the name. Nothing but an image is skipped now.
- The same 238 real files give the same summary as before, 16 `leaves_bbox` refusals of 393 moves included.

## Limits

- Forking never proves "used once": the source form stays in the file until a save with `garbage` >= 1, and as long as
  anything still refers to it. Deleting content this way is not redaction.
- Refused, not supported: encrypted or signed files, layers, structure-tree content, clipped paths, moves of paths under a
  pattern or a `gs` inside the form.
- A cycle that runs through a pattern, a glyph procedure or a soft mask is not detected.
- The style reading ignores overprint and rendering intent in a resolved `gs`.
- No UI, no undo, no preview, no save path of the product. The text results are engine results and say nothing yet about the
  "text does not jump" acceptance in the UI.

## Reproduce

    .venv\Scripts\python.exe scripts/census_form_topology.py test_files --out tmp/u4_census
    .venv\Scripts\python.exe scripts/probe_form_edits.py test_files --only 2cdee708 --lines 30 --runs 60 --forms 1 --out tmp/x1p
    .venv\Scripts\python.exe scripts/probe_form_edits.py test_files --census tmp/u4_census/rows.jsonl --every 18 --out tmp/u4_edits
