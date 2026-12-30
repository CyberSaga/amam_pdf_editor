# Suite runtime step 6: concurrent Qt workers in run_suite

Status: implemented 2026-12-10 in ced9ba7a, review fixes in eba778f4 and the commit after it; the Windows rerun is
owed (TODOS). Base: branch `lane/suite-runtime` at 2f856039 (steps 2-5: harness
views destroyed, InteractionEpochFilter armed only while shown, report-only view leak guard, needs_fixtures tier).
Step 6 builds on them: before the leak fix the per-test cost grew along each file, and concurrent children would
only have hidden that growth.

## 1. Requirement

- The 12-09 audit: the Qt lane runs serially (225 files, one child pytest each) and sets the suite's wall clock.
  Last Windows whole run (12-06): Qt lane 5,596 s, pure lane 1,300 s running alongside it, about 93 min in total.
- After steps 2-5 (WSL, 12-10, `--full --lane qt`): 3,019 s wall, 2,926 s summed per-file time; 1,367 s without
  the needs_fixtures files. The pure lane (~1,300 s on Windows) runs alongside and becomes the floor.
- Goal: on a default local run the Qt lane finishes no later than the pure lane. No test is deleted, no test
  outcome changes, and every hang-proof guarantee of run_suite stays (supervisor, heartbeat, external kill, rerun
  without the culprit, merged junit, suite stamp).
- Estimated Qt-lane wall time (longest-first scheduling, WSL per-file times of 12-10, no serial list yet):

  | Workers | With needs_fixtures | Without |
  |---|---|---|
  | 1 | 2,926 s | 1,367 s |
  | 2 | 1,463 s | 683 s |
  | 3 | 976 s | 456 s |
  | 4 | 911 s (`test_text_commit_ui_real_corpus.py` alone) | 342 s |

  Two workers reach the pure-lane floor. More only help once the pure job is split (out of scope, section 5).

## 2. Spec

### 2.1 Command line
- `--qt-workers N`, an integer >= 1, default 2. `--qt-workers 1` is exactly today's behaviour: one Qt child at a
  time, same order, same output. Reject 0 and negatives with an argparse error.
- `--no-parallel-lanes` keeps its meaning (every job one after the other), so it forces one Qt worker. Print one
  line when it overrides an explicit `--qt-workers` above 1.
- At most N Qt children plus the pure job exist at once. One file never has two children at once (a job's rerun
  runs in the same worker after the first attempt has ended, as `run_job` already does).
- The start-up header prints the worker count.

### 2.2 Serial-only files
- A Qt file that must run with no other Qt child alive carries the module-level marker `pytest.mark.qt_serial`,
  with a one-line reason comment beside it. Register the marker in pyproject.toml (`--strict-markers`).
- run_suite detects it from the source text (like `QT_PATTERN`) and sets a new `JobSpec.serial`.
- Such a file gets today's conditions exactly: no other Qt child is alive, though the pure job may be (as now).
- Scheduling: phase 1 runs the parallel files in the N-worker pool. Phase 2 starts when the pool has drained and
  runs the serial files one at a time; by then the pure job has usually finished too, so there is less contention.
  An exclusive-lock design is acceptable if it measures better; the guarantee above is what counts.
- A file gets the marker when one of these holds:
  a. It asserts a wall-clock bound that CPU contention can break (latency, stall, budget, linear time,
     `elapsed <`). It stays parallel only if the bound has at least 10x headroom over its measured value, or if
     it is a generous wait-until deadline rather than a bound.
  b. It writes a shared resource with a fixed name: the real QSettings store (unless 2.4 isolates it), a path
     under `test_files/` or the repository, or a fixed-name pipe, server or port.
  c. It needs the OD-FS1-LOCK deny-write share lock of a shared fixture file to be free.
  d. Its outcome differs between the serial and parallel acceptance runs (2.6) and no isolation fix exists.
- Candidates from a regex survey of the 225 Qt files on 12-10. This is a starting list only: read each file
  before you mark it, and don't mark any file blindly.
  - Wall clock and an assert in the same file (15): object_probe_runner, pdf_optimize_workflow,
    print_controller_flow, print_speed, render_worker_child, scan_bounds_class, scan_verification,
    scan_verifier_shutdown, single_instance_forwarding, startup_timeline, text_commit_click_latency,
    text_commit_editor_mouse_gestures, text_commit_finalize_policy, thumbnail_layout_linear, worker_registry_gate.
  - Latency, budget or stall wording only: benchmark_stall_probe, cad_sample_click, cjk_ext_b_font, gui_stall, native_image_ops_stall, native_image_probe, object_probe_child_text, object_probe_stdout_flood, ocr_controller_flow, ocr_proof_and_fifo, optimizer_immutable_snapshot, pre_push_checks, print_coordinator_extraction, print_subprocess_runner, quit_gate_process, recent_file_probe, recent_files_unc_robustness, run_gesture, session_file_share_lock, stall_acceptance, table_answer_watch, text_answer_untrusted, text_commit_degrade_visibility, text_commit_real_ime_round4, text_commit_shipped_defaults, text_commit_ui_real_corpus, text_edit_refusal_messages, text_editor_theme_padding, text_index_gate, text_prewarm_drain, vector_delete_model, vector_movable_subset, vector_scan_child, win_print_fixes, worker_destruction_thread.
  - Share lock: native_handle_inheritance, session_file_share_lock, signed_save_consent, tab_detach.
  - Local servers: security_single_instance_isolation, single_instance_forwarding. The names seen are
    `uuid4`-based, so these are probably safe; confirm.
  - Clipboard: numeric_token_selection, text_hit_pending. The offscreen QPA clipboard is in-process, so these
    are probably safe; confirm.
  - Fixed temporary paths: pdf_merge_workflow and text_editing_gui_regressions use `C:/tmp/...` strings as fake
    dialog answers. They are probably never touched on disk; confirm.
- Cost: finalize_policy (225 s) and editor_mouse_gestures (342 s) are on the first list. Marking both serial gives
  back about 570 s of the gain, so check first whether their clock use is a wait-until deadline.

### 2.3 Class guard
- A test (in test_run_suite.py or a new file) fails when a Qt-lane file reads a wall clock (`time.perf_counter`,
  `time.monotonic`, `time.time`, `process_time`) and has an `assert` with an ordering comparison, unless the
  file is `qt_serial` or is listed with a reason in an allowlist kept in that test. That allowlist may only shrink.
- A run_suite test with fake children that record their start and end times shows that a serial job overlaps no
  other Qt job.

### 2.4 Shared state isolation (prerequisites, checked before the first real parallel run)
- QSettings: `utils/preferences._make_default_store` returns `QSettings(_ORG, _APP)`. On Windows that is the
  user's real HKCU store (NativeFormat; `setDefaultFormat` does not affect this constructor). Only 6 test files
  inject a store. First establish whether Qt tests reach the default store (a spy on the default store's
  `setValue` in one Qt file run). If they do:
  - route the default store, and the legacy-migration read, to a per-process store from conftest: an IniFormat
    file under a per-process temporary directory, or a memory store;
  - report this separately as a pre-existing defect: the suite writes the owner's real preferences.
- `conftest._ensure_test_file_1_pdf` writes `test_files/1.pdf` when it is absent, so two children starting
  together race. Make the write atomic (a temporary name in the same directory, then `os.replace`) or create the
  file once in run_suite before any child starts.
- pytest `tmp_path`: the numbered `pytest-of-<user>` directories are protected by lock files. Confirm in the
  real parallel runs that no test fails on a vanished temporary directory. If one does, give every child its own
  `--basetemp` and remove it after a passing job.
- Unchanged invariants (add a test where none exists):
  - each job has its own `.coverage.<name>` file;
  - each job has its own `<stem>.log`, `.xml` and `.heartbeat`, plus `evidence/<stem>.*` (checked 12-10);
  - single-instance tests use `uuid` pipe names, and `main.run(start_event_loop=False)` skips
    `try_become_server`.
- Share locks on fixtures: a session opens a fixture PDF with deny-write sharing, so two readers coexist. A test
  that rewrites a fixture in place must copy it to `tmp_path` first. The survey found no test that writes under
  `test_files/`; confirm.

### 2.5 Behaviour that must not change
- Output: one whole line per finished job under the print lock, `[qt i/N] <file> ... STATUS`. `_run_jobs` returns
  results in job order, so `aggregate` and the merged junit are unchanged.
- Cancellation: one shared cancel event. Any worker raising, or Ctrl+C on the main thread, sets it. Every
  supervisor then kills its child's tree, every thread is joined, and the first error is re-raised. This is the
  pure-thread contract of today, extended to N threads.
- Timeouts: stall and file-ceiling values per child are unchanged.
- `--cov`: per-job coverage files plus `coverage combine`, unchanged.
- Suite stamp: unchanged. A parallel whole run is still a whole run.
- Ordering, longest first:
  - Qt jobs start in order of their last known elapsed time, from a machine-local `.run_suite/qt_durations.json`
    (the directory is gitignored). It is written after every run and merged with the earlier values.
  - Files with no history go first.
  - Without a file, keep discovery order.
  - A corrupt file is ignored with one printed line.

### 2.6 Acceptance
- Unit tests with fake children (fast, in test_run_suite.py):
  - At most N Qt children are alive at once, and the observed maximum equals N when there is enough work.
  - A `qt_serial` job overlaps no other Qt job.
  - Results come back in job order.
  - When a job fails, the cancel reaches every running tree; add a real-tree variant like
    `test_charz_parallel_lanes_failure_ends_the_pure_jobs_real_tree`.
  - `--qt-workers 1` gives today's order and output.
  - `--no-parallel-lanes` forces one worker.
  - Longest-first order comes from the durations file, with unknown files first. The file is written and
    merged, and a corrupt one is ignored.
- Real runs, all on the same tree in a clean worktree:
  1. `run_suite.py --full --lane qt --qt-workers 1`, twice: the serial baseline. Rerun it on the step 6 tree;
     the 12-10 run was on 2f856039. The ids whose outcome differs between the two serial runs are the
     known-flaky set. Serial runs already differ on WSL: `test_text_commit_editor_mouse_gestures` failed 2
     tests in one 12-10 run and 6 in another, on the lane and on the baseline alike. That makes it a likely
     `qt_serial` candidate.
  2. `run_suite.py --full --lane qt --qt-workers 2`, three times.
  - Pass:
    - every parallel run has the same set of test ids as the serial runs;
    - every outcome that differs from serial falls inside the known-flaky set (environmental failures must
      match), and any other difference is a finding;
    - 0 hung and 0 crashed;
    - the median 2-worker Qt-lane wall time is at most 0.6x the serial one.
  - Record each run's wall time, the largest overlap observed and the known-flaky set.
  3. One default whole run (`run_suite.py`, both lanes). Report its wall time against the 93 min of 12-06.
- Windows: the same comparison is owed on Windows. If Smart App Control blocks `import fitz` there, report
  it as blocked and never bypass it. Use the WSL recipe that steps 2-5 used (offscreen), and
  add the step 6 runs to the TODOS "Windows rerun required" bullet.
- CI: `.github/workflows/ci.yml` passes `--qt-workers 1` explicitly in this step, with a comment, so CI behaviour
  does not change. Switching CI over is a follow-up after one CI parity run.

### 2.7 Documentation
- `scripts/run_suite.py`: the module docstring, the `--parallel-lanes` help text and the `_run_jobs` docstring.
  Each says "never two Qt children" today.
- AGENTS.md and CLAUDE.md: "one pytest at a time" still binds agents. Add only that run_suite's own workers are the
  exception; keep CLAUDE.md lean.
- `docs/ARCHITECTURE.md` §7.4: the runner paragraph.
- `docs/PITFALLS.md`: an entry, regenerated index included, for any real cross-child interference that is found.
- TODOS: close the step 6 bullet and add the Windows comparison.

## 3. Plan (in order, red first)
0. Start in the lane worktree on `lane/suite-runtime` (HEAD 2f856039). The expected status is two hand-off
   changes: this new plan file and the one-line TODOS step 6 bullet. They must be committed before any run that
   records a suite stamp (clean tree), and only once the owner asks for a commit. Read this plan,
   `run_suite.py` (`build_jobs`, `run_job`, `_run_jobs`, `main`) and the parallel-lane tests in
   test_run_suite.py (`test_parallel_lanes_*`, `test_charz_parallel_lanes_*`).
1. Write the unit tests of 2.6 and see them fail.
2. Implement in run_suite:
   - `JobSpec.serial` and its detection;
   - `--qt-workers`;
   - the worker pool and the serial phase;
   - the durations file;
   - the header line.
   Then test_run_suite.py and test_suite_stamp.py must pass.
3. Run the 2.4 audit and isolate what it finds: the QSettings probe first, then atomic fixture generation, then
   the temporary directories. Write a red test wherever one is feasible.
4. Build the serial list: read each 2.2 candidate, mark it with a reason, and add the 2.3 guard.
5. Run the real acceptance runs of 2.6 (WSL, and Windows if SAC allows it). An outcome that differs gets its root
   cause found, then an isolation fix or a serial marker with a reason. After any change, rerun the whole
   four-run comparison.
6. Update the docs and pin CI (2.6, 2.7). Then `ruff check .` (never `ruff format`) and `mypy model/ utils/`.
7. Review: plan-code-reviewer on the diff against this plan, then fix the must-fix findings. Write the hand-off
   report with plans/templates/handoff-report.md: reviewer, final-tree stamp, dropped content, checks not run.
8. No commit, push or merge without the owner's explicit ask.

## 4. Constraints carried over from steps 2-5
- Never disable Smart App Control, never use the system Python, and never copy or re-sign the pyd. If SAC blocks
  something, use the WSL recipe and report the Windows runs as owed.
- No taskkill or pkill. Launch one pytest or one run_suite at a time; whole-suite runs only via
  `scripts/run_suite.py`.
- Never touch the main checkout: other sessions keep uncommitted work there; work only in the lane worktree.
- Preserve CRLF (Edit tool or newline-preserving writes, never `sed -i`) and never run `ruff format`.
- No machine-specific data in tracked files. No `--no-verify`. `git stash` is blocked.

## 5. Out of scope
- Splitting the pure job (the new floor, about 1,300 s on Windows).
- Splitting ui_real_corpus internally (a single-file floor of 911-1,260 s for `--full` runs).
- Switching CI to more than one Qt worker (after one CI parity run).
- pytest-xdist (not installed; per-file children are the design).
- The controller delayed-timer class fix and the view-guard allowlist (TODOS items from steps 2-5).

Provisional, reversible choices made by this spec: default N = 2; CI pinned to 1; the serial phase runs after the
pool drains.
