# U3 design: paint the visible part of a dense page first (off by default)

Status: built 2026-12-25, off by default (`PDF_EDITOR_REGION_FIRST=1` turns it on). Sections 1-4 are the design as it was
decided; section 5 says what was built differently and what was measured. The probes now test the product's own code.

## 1. What is proven

- **The raster.** A canvas of the full page's size, replaying the page's recording with the view as the replay area,
  gives the same bytes as the full raster inside the view. A canvas of the view's size does not (MuPDF cuts slanted
  edges at the canvas border with truncated steps); that stays refused.
- **The rule** (`image_uses.py`, from MuPDF 1.27.1 `source/fitz/image.c`). MuPDF keeps one decoded copy per (image,
  subsampling, part). Skipping an object can only change another one through that copy. A view is admitted when
  every image it draws either was not used earlier outside the view, or is asked for as one and the same whole copy by
  every use on the page. Refused as a whole: pages that draw Type 3 glyphs, documents that are not PDF.
- **Evidence** (`probe_culled_corpus.py`, no tolerance, half of the pages with a store already holding copies made at
  twice the scale): 5,507 admitted views of 1,895 pages, 0 differ; 5 refused views do differ, so the rule is not idle;
  1,201 of 5,685 views differ under the refused direct clip. 97 % of the views are admitted (first rule: 83 %, and 0 of
  300 on HVAC p25 / p26, now 300 of 300). sRGB, gray and CMYK profiles: 84 views, 0 differ.
- **Cost** (`probe_region_cost.py`, standalone, HVAC, DPR 1.5, view 1800 x 1350, 5 rounds, ms, median / max):

| Page, zoom | Full page | First region (record + rule + raster) | Next region |
|---|---|---|---|
| p25, 150 % | 147 / 161 | 119 / 134 | 95 / 109 |
| p25, 225 % | 290 / 302 | 185 / 196 | 153 / 162 |
| p26, 150 % | 237 / 252 | 197 / 210 | 127 / 141 |
| p26, 225 % | 337 / 355 | 197 / 222 | 127 / 153 |
| p25, 300 % | 475 / 524 | 291 / 330 | 256 / 298 |

- **Not proven:** the App target (p95 <= 250 ms with queueing, transport and paint). At 300 % the raster alone misses it.
- **Known limit:** the comparison assumes the store does not evict in between; page run and recording differ from each
  other in a warm store on some pages (96 of 1,895), whole page against whole page. So the full raster that follows a region
  must come from the same recording.

## 2. What to build

1. **Model** `model/page_region_raster.py`: port `image_uses` + `culled` (Qt-free). One entry:
   `rasterize_region(page, listing, scale, view_px, color_profile) -> RegionRaster | None`; `None` = refused. The canvas is
   made with `fz_new_pixmap_with_bbox(colorspace, bbox, FzSeparations(), 0)`: `fitz.Pixmap(cs, irect)` converts colours differently.
2. **Worker** (`worker_main.py`, `protocol.py`): optional header field `view` = `[x0, y0, x1, y1]` in device px, `page` jobs
   only, validated as integers inside the page. Admitted: reply `image` with `region` = that box. Refused, overlay page or
   any error: the ordinary full image, without `region` (no second round trip). `HotPageRaster` keeps the one recording
   from a region job to the full job of the same page, then drops it unless retention is on.
3. **Client / coordinator**: `RenderJob.view`, `JobOutcome.region`, `PageRenderIdentity.view` (default `None`). The thread
   fallback never asks for a region.
4. **Controller**: in `_process_visible_render_batch`, before the `high` job of a visible page, one region job when: flag
   on, process backend, `high`, no watermark, and the view covers less than half of the page's pixels. The box is the
   visible part plus 64 px, clipped to the page. The region does NOT set the page quality: the `high` full page is still
   dispatched next, so panning, caching, `_on_canvas_painted` and thumbnails keep their present meaning.
5. **View**: a region is its own pixmap item directly above the page item (below selection, highlight and preview items),
   at page position + box origin / DPR. Never a child of the page item (that one carries the low-resolution scale). It
   goes when the full page arrives, on a scale, DPR, revision or session change, and with the scene.
6. **Flag** `PDF_EDITOR_REGION_FIRST=1`, read as in `utils/feature_flags.py`; default off. Turning it on is the owner's call.

## 3. What must be shown before review

- Red first: byte equality of region and full page through the worker; the refusal counterexamples (same image large
  outside and small inside the view; Type 3 glyph in the page, in a pattern, in an annotation); a slanted edge crossing the box.
- View: `viewport().grab()` with the region shown equals the grab with the full page shown, at DPR 1, 1.25 and 1.5.
- Off: no header field, no extra job. Stale: a region of an old scale or revision is dropped.
- App measurement, flag off against on, alternating order, HVAC p25 / p26 at 150-225 %: time until the visible part is
  sharp, time until the full page is done, peak memory. The full page arrives later than today (about 100-150 ms of extra
  raster): report both; do not call the first number a speedup of the second.
- `mypy model/`, `test_page_render_coordinator`, `test_page_render_process`, `test_single_page_process_route`, protocol tests.

## 4. Stop rule

If the App p95 of "visible part sharp" is not below the flag-off value by at least 20 % on both pages, keep the module
out of the product and record the numbers.

## 5. As built, and measured in the App

Changed against section 2, each because a check failed:

- **Rule.** An image that is not order-free may be drawn at its first use only (before: also at later uses with no skipped
  one between). Such a view starts from and leaves an empty MuPDF store: `bug1749563.pdf` p1 draws differently the second
  time even as a full page, so the full page after a region differed from a cold one. The store reset costs nothing on
  HVAC p25 / p26 (all their images are order-free).
- **Order of jobs (flag on only).** The page with the most on screen leads: its preview, its part, then the other visible
  pages' previews and parts, then the full pages; prefetch last. HVAC p24 takes about 4 s and held back p25 whenever a
  strip of it was on screen. Because of that a worker keeps up to two recordings, not one.
- **Preview size.** While a region is shown the preview is scaled to the exact size of the full page. Its rounded size
  reached one pixel past the page's edge (found by comparing the real screen, 2 of 20 grabs at 150 %).

Pixels, no tolerance: 5,601 admitted views of 1,929 pages, 0 differ (5 refused ones do; 1,231 of 5,787 views differ under a
view-sized canvas). Preview -> region -> full page in one store: before the store reset 1 of 1,547 regions
differed (that file is now a test), with it 0 of 1,641. Screen with the region against screen with the full page, HVAC p25 / p26, DPR 1 / 1.25 / 1.5:
60 of 60 equal.

`probe_region_app.py`, HVAC, DPR 1.5, viewport 849 x 858, 4 runs per arm in alternating order, n = 20 per cell, CPU 1.5-4 %
before each run; ms, median / p95. "Sharp" = the visible part of the page being read, "all" = every page on screen.

| Page, zoom | Sharp, off | Sharp, on | Full page, off | Full page, on | All sharp, off | All sharp, on |
|---|---|---|---|---|---|---|
| p25, 150 % | 327 / 4131 | 229 / 261 | 327 / 4131 | 693 / 3276 | 731 / 4131 | 489 / 3093 |
| p25, 225 % | 453 / 489 | 282 / 300 | 453 / 489 | 638 / 927 | 467 / 973 | 284 / 583 |
| p26, 150 % | 430 / 732 | 302 / 345 | 430 / 732 | 648 / 703 | 722 / 745 | 452 / 497 |
| p26, 225 % | 546 / 568 | 360 / 389 | 546 / 568 | 713 / 923 | 552 / 997 | 378 / 576 |

- The stop rule is passed: the p95 of "sharp" is 32-94 % lower on both pages.
- **The 250 ms target is NOT met** (p95 261-389 ms). The preview pass comes first and is part of every figure.
- The price: the full page is done 165-370 ms later (median). Until then a pan shows the preview outside the region.
- Peak memory of the worker 395 -> 398 MB, of the GUI unchanged.
- Offscreen Qt platform, one machine, one dense document; not measured on a real screen, and single-page mode is not covered.
