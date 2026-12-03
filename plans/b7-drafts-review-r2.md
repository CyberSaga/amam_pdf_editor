# B7 drafts 2, review r2 (fix round, 2026-12-03)

Reviewed: b9394026 (commit 2, D16: in-place stream writes admitted on the parsed object graph only). Reviewer:
plan-code-reviewer, no must-fix. Fixes landed in one commit on lane/b7-drafts, flag off. Tests ran under WSL Ubuntu
with PyMuPDF 1.27.1 (Windows Smart App Control blocks the venv's `_mupdf.pyd`).

## Findings and fixes

| ID | Finding | Fix | Red evidence | Green |
|----|---------|-----|--------------|-------|
| S1 | `commit_state._page_roots` decided inheritance by key presence: a page with `/Resources null` was not walked up to its `/Pages` holder, but MuPDF reads a direct null as absent and inherits. | `has_resources` only for a value with `not mu.pdf_is_null(value)` (resolves references). The walk reads one inheritable key (`/Resources`); the holder loop already tested the value with `pdf_is_null`. `/Parent` null stops the walk (not indirect). | Class test on HEAD: `[plain-inherited-null]` and `[objstm-inherited-null]` failed at the pixel assertion (commit accepted, page 2 changed); `test_an_inherited_null_resources_page_reaches_the_holder`: `assert 6 in frozenset({9})`. 3 failed, 39 passed. Absent key: rejected (passed). | 48 passed (file). |
| S2 | Four branches survived deletion with all tests green: (a) commit.py T0 `repaired` -> `VECTOR_PAGE_UNSUPPORTED`; (b) T1 `repaired` or a new load error -> rejection; (c) a copy with a second referrer -> rejection; (d) the `_page_roots` walk up the tree. | Pins with a faked graph pass (`cs.digest_table` wrapped; pass 1 = T0, pass 2 = T1, the rollback's own pass real): `test_t0_repaired_refuses_before_any_write`, `test_t1_repaired_or_a_new_load_error_rejects_and_rolls_back[repaired/new-load-error]`, `test_a_copy_with_a_second_referrer_rejects_and_rolls_back` (+ unfaked control). Each asserts the exact reason, contents/decoded bytes and `cs.equivalent` digest equal to before, `vector_editing_blocked is None`, `edit_count == 0`. (d) is covered by the class test's inherited-absent rows and the unit reach test. | Mutation run in a throwaway copy of the tree (each branch replaced by `False`/`True`, restored): a -> 1 failed (its pin), b -> 2, c -> 1, d -> 5 (inherited-absent/null x 2 + unit), U1 -> 1, S1 (null counted as present) -> 3. Every mutant killed only by its own pins. | 48 passed. |
| U1 | `doc.is_repaired` could flip between the undo snapshot and T0 (the snapshot itself may trigger a repair), which the per-pass `repaired` flag does not see. | `commit._repaired(doc)` read once before `_capture_doc_snapshot()`; at the end of T1 a different value raises `VECTOR_COMMIT_REJECTED` inside the write window, so the rollback runs. One check, no per-step reads. | Behavioural red: mutant `e-u1-repaired-flip` (the `_repaired(doc) != repaired_at_start` leg removed) -> `test_a_repair_between_capture_and_t1_rejects_and_rolls_back` failed, 1 failed / 47 passed. (On HEAD the test failed earlier with `AttributeError: ... has no attribute '_repaired'`: the hook did not exist.) | 48 passed. |
| U2 | Reviewer item, unreachable under the PyMuPDF `>=1.27,<1.28` pin. | Not fixed, per the owner (12-03). Revisit when the pin moves. | n/a | n/a |

## Measured

- MuPDF 1.27.1 rendering of page 2 drawing `/Fm0` from `/Pages` resources: key absent -> paints; direct
  `/Resources null` -> paints (inherits); `/Resources N 0 R` with object N = `null` -> paints nothing ("cannot find
  XObject resource 'Fm0'"). The fix also climbs for the reference case (`pdf_is_null` resolves it; pinned in
  `test_an_inherited_null_resources_page_reaches_the_holder`): a larger reach than MuPDF's can only cause a false
  refusal, never an unsafe accept. MuPDF's own behaviour is pinned in `test_mupdf_inherits_through_a_null_resources_value`.
- PyMuPDF 1.27 `xref_set_key(x, "Resources", "null")` writes a literal `/Resources null`, not a deletion.
- No annotation-AP sharing builder exists in the file, so the class test has 7 builders, not 8.

## Green (each file alone, WSL)

test_vector_stream_exclusivity 48 passed; test_vector_commit_state 6; test_vector_delete_model 15;
test_vector_commit_fault_matrix 2; test_commit_state_dangling 8; test_vector_delete_oracles 60. ruff + mypy (Windows)
clean.

## Recurrence
- This round: S1 is the class "a check fed by a hand-written rule instead of the authority": the reach walk encoded
  its own inheritance rule (key presence) instead of what MuPDF resolves and renders. S2 and U1 are untested or missing
  verify legs around the same commit.
- Previous round: r1 (1b, D15): a hand-written list of readers and guard roots left live-handle reads outside the check.
- Same mechanism: no. r1 was the D15 reader inventory; this is the D16 reach walk. Same broad family (a hand-made input
  to a check), different mechanism, so this round fixes and does not escalate.
- Class fix: check the outcome against the authority, not a longer list of inheritance cases:
  `test_a_wrong_exclusivity_answer_is_caught_by_the_other_pages_prestate` forces `sole_page_streams` to admit
  everything and, over every sharing builder (direct, indirect array, same array, Form XObject, inherited absent,
  inherited null, inherited ref-null) x plain/objstm, asserts a `VECTOR_COMMIT_REJECTED` with a verified rollback OR
  every other page's MuPDF pixels identical. It was red on HEAD for the null rows and is green after the fix. A new way
  to share a stream needs only a builder in that list.
- Audit of the same rule elsewhere: the only other `/Resources` null reader in `model/vector_paths` is
  `extgstate.py:90`; it treats an indirect value as present and a direct null as absent, which matches the 1.27.1
  measurement above. No change.
