# A5: CLIPPED relaxation, design (12-24)

Governs: plans/b7-clipped-design-draft.md (owner 11-26 "CLIPPED 放寬", tmp A5 hand-off item 1). Status: see the end.

## Claim
A CLIPPED row may move when its whole ink, rounded outward, lies strictly inside the clip in force, both where it is
and where it goes. The clip then removes nothing before or after, so the picture is the picture without that clip.
Everything not proved stays CLIPPED and refused. Delete, selection and hit test do not change; the CLIPPED flag stays.

## Measurement (tmp/a5/clip_measure.py, clip_corpus.py; scanner G with a shadow clip state)
1,814 of the 4,422 files under test_files read (up to 4 s each, a time-limited part of the corpus): 235,726 editable
CLIPPED rows; 180,762 of them blocked by nothing else; the clip is an intersection of axis-parallel rectangles for
169,407 (94 %); the whole ink is strictly inside for 140,404 (78 %), in 61 files. CAD samples: airport and chb have no
CLIPPED row, hvac pages 1-18 have 55 (37 provable), ecc has no editable row.

## Data (both scanners, byte-identical; index schema 5)
One sparse table, one row per path painted under a clip, sorted by path: `clips = [(path i4, by i4, spike f8)]`.
- `by`: the path row whose `W`/`W*` most recently changed the clip in force (saved by q, restored by Q), or -2 when
  that change was not a recorded path (text clip at ET, `W n` without a path). A setter's own row carries the clip in
  force before it, so the rows form a chain: clip(row) = rect(by) intersected with clip(by).
- `spike`: how far ink may reach beyond the centre line, in half line widths. 0 for a row that does not stroke;
  for a stroke max(1, sqrt 2 when cap = 2, miter limit when join = 0); +inf when the width, cap, join, miter or an
  unresolved `gs` leaves the pen unknown.
G keeps the setter's row number where it keeps the boolean `clipped` today; F passes the row number instead of 1.0 to
the same `sticky` call. The pen table is not touched (clipped strokes keep pen id -1, so the click test is unchanged).

## Rectangle proof (index.py, from the float64 segment table, no tolerance)
A setter proves a rectangle only when its row has exactly one subpath, no cubic, no dot, 3 to 5 straight segments whose
vertices take exactly two x and two y values, each segment moves along one axis, and the chain closes. W and W* agree
there. Non-degenerate area. Any other setter, `by` = -2, an unknown ancestor or an empty intersection = unknown, and a
later rectangle never clears an unknown ancestor.

## Ink bound (page space, unrotated)
box = path bbox (control points, dots) grown by line_width / 2 * spike for strokes, plus 1 pt for a stroke (the
thinnest line a viewer draws is one device pixel) and an outward rounding margin of 1e-3 pt. `line_width` is already
the width times the larger singular value of the CTM. Non-finite = refused. Inside means strictly less / greater on
all four sides, at the source and at box + delta.

## Use
- `movable_rows(index)`: CLIPPED rows with a proof are movable (the other conditions are unchanged).
- `plan_move`: refuses the whole move (ValueError) when any selected movable row would leave its clip. It does not
  leave part of the selection behind.
- `_check_moved`: the rescan's clip table must equal the source's (same setters, same spikes), and every moved row
  must still be proved inside by the new index.
- A clip setter itself never moves (SETS_CLIP rows are not editable; W makes a block non-inert, so D8a never rewrites
  a `cm` that a clip also stands under).

## Oracles
G = F on generated streams; hand-written fixtures (clip kept, clip removed) whole-page pixel compare at 1x/2x/4x at the
source and the destination; negatives: destination outside, thick stroke, sharp miter, square cap, two subpaths, skewed
or slanted rectangle, nested narrow clip, clip lost on Q, text clip, W n with no path, zero-area clip.

## Status (12-25)
Built: `scan.py` / `scan_fast.py` (`clips`, `CLIP_UNKNOWN`), `transport.py` (schema 5, `_validate_clips`), `index.py`
(`_clip_rects`, `inside_clip`, `movable_rows`), `move.py`. Tests: test_vector_move_clipped.py, two cases in
test_vector_move_model.py. Differences from the text above: A5-D8 in a5-decisions.md.
