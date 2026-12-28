# <feature> slice <n>: acceptance contract

<!-- At most 20 lines, in the user's words; the owner approves it once (plans/owner-load-reduction.md §3.3).
     Keep only the rows this slice can break; delete the rest.  Each kept row names its evidence. -->

Approved by the owner: <date or "not yet">

- **Do:** <file and page> → <gesture> → the user sees <result>. Evidence: /verify screenshot.
- **Visual:** the edited object is gone / at <position>; pixels outside <region> identical (or: anti-aliasing only, max diff <n>). Evidence: pixel diff.
- **Reopen:** no repair prompt; structure check passes. Evidence: command + output.
- **Text:** text outside the edit (OCR layer, searchable text) unchanged. Evidence: extraction diff.
- **Annotations, links, form fields (incl. /P):** kept. Evidence: before/after listing.
- **Encryption:** method and permissions unchanged; no unencrypted copy of an encrypted source on disk (temp dirs scanned). Evidence: scan output.
- **Undo / Redo:** Undo equals before; Redo equals after. Evidence: digest comparison.
- **Failure:** refused or failing mid-way leaves the file unchanged and shows a readable message. Evidence: fault-injection test.

Verification review (writing slices, §3.4): <date, reviewer, mutants caught n/8, gaps closed>
