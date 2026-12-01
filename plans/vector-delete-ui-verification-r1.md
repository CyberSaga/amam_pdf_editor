# Vector delete UI, verification review r1 (12-01)

Per plans/owner-load-reduction.md §3.4. Carbon (gemini-4-carbon-high, `agy -p`, read-only) proposed falsification scenarios and 8 production defects; the main session injected each defect alone into a clean detached worktree, ran the named test files one by one, and reverted (worktree clean after every run).

## Injected defects (production code only)
| # | Defect | Caught by (first run, 70b0ff1b) | After 929fc35d |
|---|---|---|---|
| D1 | second click pass via select(): fresh deadline, the no-pick stop swallowed | survived | test_vector_clipped_dot_oracle.py (second-pass case) |
| D2 | D11 raise replaced by continue | test_vector_clipped_dot_oracle.py | same |
| D3 | MAX_TOLERANCE 30 -> 10 | test_vector_real_ink.py | same |
| D4 | VISIBLE 8 -> 0 | test_vector_real_ink.py | same |
| D5 | no_pick_reason branch disabled | test_vector_no_pick_reason.py | same |
| D6 | token from the raw selection, not the live one | test_vector_no_pick_reason.py | same |
| D7 | blank click no longer clears the view | survived | test_vector_delete_wiring.py (unstubbed blank click) |
| D8 | every no-pick reason shows the timed-out text | test_vector_delete_wiring.py | same |

## "All green but still wrong" scenarios
| # | Scenario | Disposition |
|---|---|---|
| S1 | zoom clears the drawn box, Del deletes the invisible selection | B7 r5 "invisible Delete": plans/b7-drafts.md step 5, before the flag; contract row 縮放 (OA-20261201-01) |
| S2 | production scans pass no ExtGState: dash gaps and /LW edges | D4, TODOS B7 ExtGState; plans/b7-drafts.md step 6c, before the flag |
| S3 | 30 pt clicks render at 1.25 pt pixels with a 0.5 pt hairline reach | D12 trade-off; joins TODOS SF3 item (not reproduced) |
| S4 | menu Clear clears the view only; Shift-click revives the cleared path | B7 r5 (Clear then Shift-click): b7-drafts step 5 |
| S5 | (a) a /ca 0 fill over a visible line is picked; (b) zero-length clipped m l | (a) reproduced 12-01 (picked the invisible fill in G and F); TODOS ExtGState residual, b7-drafts step 6c. (b) TODOS "real subpath ids for zero-length l" |
| S6 | (a) one heavy row or the cold page preparation overruns 0.2 s; (b) an older scan replaces a newer click | (a) TODOS SF3, contract wording now excludes the first page preparation; (b) B7 r5, b7-drafts step 5 |

Residual: every scenario above that remains open is listed before the flag in plans/b7-drafts.md; the flag stays OFF.
