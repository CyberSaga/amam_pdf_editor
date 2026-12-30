# U4 decisions (Form XObject and connected-selection prototype)

I/P decisions made by the lane on 2026-12-24; D18 to D24 on 2026-12-25 after the counterexample review. No owner question (U/R/S) is open. Evidence: `plans/u4-form-cow-report.md`.

| # | Decision | Why | What would change it |
|---|---|---|---|
| D1 | The code lives in `model/form_proto/`; no product module imports it | The hand-off asks for isolation; in `model/` it stays under the repo's own guards (exact object text, no Qt, mypy) | A product slice for F4 or M3 |
| D2 | Always fork the whole chain: leaf, every enclosing form, the page's content stream | "Used once" needs a proof over appearances, soft masks, patterns, Type 3 fonts; a copy needs none | File growth measured as a problem |
| D3 | The only existing entries written are the edited page's `/Contents` and `/Resources`; the draft is thrown away on a refusal | That makes the whole-document structural proof one comparison | - |
| D4 | The old form stays in the file until a save with `garbage>=1`; a resource dictionary shared with another page can keep it for longer, and so does any other content that still needs its name (D18) | Deleting it would write to objects others may use | The product's save already collects; privacy redaction needs its own rule |
| D5 | Edits are planned in page space behind a generated prefix (numeric state, `cm`, `/Matrix`); the prefix never reaches the document | The shipped scanner and text engine then work unmodified | - |
| D6 | State set through a NAMED resource cannot be repeated in the prefix; text refuses unless the named state cannot affect glyph shape, place or visibility; a move refuses under an inherited pattern, soft mask or pen (`/LW /LC /LJ /ML /D`) (2026-12-25) | The name means another resource inside the form | Copying the resource into the scratch page |
| D7 | The vector prefix leaves the /BBox clip out; a move checks every level's /BBox itself | With the clip in, every pen is unknown to the scanner | - |
| D8 | A move wraps each path in `q 1 0 0 1 tx ty cm ... Q`; clipped, pattern- or gs-anchored paths and moves that leave a /BBox refuse | Width, dash and direction stay the path's own (D21 of the CAD plan) | A measured clip |
| D9 | Text path 1 is the shipped engine at Tier 0, its refusals passed on unchanged | It shows what lifting only the form gate gives | - |
| D10 | Text path 2 (`glyph_text.py`) exchanges characters one for one at equal show width, with codes the same form already paints in the same font | The first path commits nothing on the F4 target file: its lines are kerned arrays in private encodings | The kerned-array and custom-encoding slices of T16-4X, which should replace it |
| D11 | Text drawn twice, or under `/ActualText`, `/Alt`, `/E`, a layer or an MCID, refuses; marks around the `Do` and copies painted by other occurrences or the page count, for both text paths (2026-12-25) | A second copy of the text would keep the old words | Structure-tree support |
| D12 | Connected: an END of one path meets another path within 0.05 pt. Ends always, T-junctions as an option, crossings never | On a drawing two crossing lines are two wires; D3 of the CAD plan forbids automatic grouping, so this is an explicit command | The owner's taste once it is in the UI (U) |
| D13 | Locked rows conduct but are never selected, and the caller gets their number | Silently cutting the walk at a layer would look like a missing connection | - |
| D14 | Same style is proved from the content bytes; it proves equality, not the value; an unreadable operand equals nothing | The index holds no colour and gives its pen up behind a clip or `gs` | Colour in the index |
| D15 | Over budget the selection raises; it never returns a part | Fail closed | - |
| D16 | The second engine is Poppler (`pdftoppm`) | Independent of MuPDF, already a repo dependency | - |
| D17 | The pixel limit is 0 outside the edited place on real files, and 6 of 255 against the handwritten expected twin | Untouched objects must rasterise identically; two spellings of one position differ by at most 4 in Poppler | - |
| D18 | The forked container's copy drops the old resource name only when nothing reachable from it (forms, tiling patterns, glyph procedures, soft masks, the page's appearances) invokes that name | Content without its own `/Resources` resolves it in the container, and Poppler looks there even when it has its own; dropping it made another occurrence vanish. Only an image (`/Subtype /Image` with both sizes) is skipped: a wrong `/Type` or a stray `/N` does not stop a form from painting; malformed content keeps the name | - |
| D19 | `/Contents` is rewritten from the file's own references, generation included | `76 1 R` written as `76 0 R` gave a blank page in Poppler while MuPDF still painted | - |
| D20 | A chain with a form that paints itself refuses (`cycle`) | An engine cuts the recursion at the source object; the copy is another object and would paint one round more | - |
| D21 | An occurrence is stale when the bytes or the dictionary of any form of its chain changed (SHA-256) | The byte count alone let an equal-length change through | - |
| D22 | The /BBox check of a move reads the path's own operators: exact miter tips and square-cap corners between lines, zero-length dots; at curves and at legs under 0.001 an upper bound over every direction a flattened piece can take (`ink.py`) | Half a width was too little for a sharp join; the miter limit for every corner would refuse ordinary rectangles; end tangents are not what engines join | - |
| D23 | A pen's style includes the ellipse the matrix makes of it, and an unresolved `gs` stays part of the style for good | One scale number called a squeezed and a round pen equal; a later resolved `gs` hid an unread blend mode | - |
| D24 | Without Poppler the pixel tests still run in MuPDF | They used to be skipped as a whole | - |
