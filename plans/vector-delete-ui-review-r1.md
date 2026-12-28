# Vector delete UI, slice review r1 (Carbon, 12-01)

Slice: 9f870888..843fab33 (steps 1-6a, guard-fp merge). Reviewer: Carbon (gemini-4-carbon-high via `agy -p`), replacing Astra (owner 12-01). Raw report kept outside the repo; findings and dispositions below. One fix round allowed (§3.8).

| # | Finding | Disposition |
|---|---|---|
| MF1 | A clipped round dot over bare paper is skipped by the blank shortcut: (a) a visible 12 pt clipped dot covers an unclipped dot below, the click picks the covered row; (b) a visible clipped dot on paper reads as a blank click | Refuted by measurement. The full-page paint-removal oracle (test_vector_clipped_dot_oracle helpers) on both inputs: the clipped dot is not drawn (visible rows (a) [0], (b) []), and the click picks [0] / nothing, matching the page in G and F. The reviewer reasoned from the 11-30 PITFALLS sentence without rendering. |
| SF2 | A non-editable (IN_OC) clipped dot above an editable fill: the production click is "unresolved", select() picks the fill; the docstring claims the masks are equal | Confirmed. Kept (D11: an unresolved row above may cover what is below; nothing wrong is picked, the selection is kept with its message). Docstring of select_counting_skipped corrected; pin test test_a_non_editable_clipped_dot_stops_the_production_click_but_not_select. |
| SF3 | Deadline checked per candidate row only: one huge row can overrun 0.2 s; a slow region render times out with one candidate | Known shape of D9/D12 (both record the check position). TODOS. |
| SF4 | No-pick wiring tests stub model.vector_select | TODOS (end-to-end case). Model-level behaviour is covered by test_vector_no_pick_reason.py on the real model. |
| N5 | No-pick info pairs page_num with another page's token; blank replace leaves an all-False live selection | Controller ignores both; TODOS. |

## Recurrence
- Class: click-outcome versus the rendered page (D8-D14). This round's only must-fix candidate was refuted by the outcome check that closes the class (full-page paint-removal oracle), not by argument; the confirmed item is a documented parity difference, not a wrong pick.
- Check that closes it: every click-geometry finding is replayed through the oracle before it is accepted or patched; the oracle runs in test_vector_clipped_dot_oracle.py and test_vector_real_ink.py.
