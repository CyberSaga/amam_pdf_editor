# Inventory: Docs, Rules, and Skills

## Current State & Next Step

- **Branch / Base:** `chore/doc-rule-skill-inventory` off `feat/true-text-edge-cases` (`189a6dc2`), uncommitted for owner review.
- **Execution status (2026-12-05):** All approved cleanup, archival, prose-drift fixes, and mechanical enforcement conversions completed:
  - Moved outside repo (`..\old\`): `plans/grok-briefs/` (16 files, 4,050,932 B) + Grok-only tests, `docs/ARCHITECTURE.md` §2/§7.4/§10/§16, and pre-prune backups of `TODOS.md`, `docs/PITFALLS.md`, `docs/架構.txt`, `test_scripts/TEST_SCRIPTS.md`, `evidence.md`.
  - Deleted stale files: `test_scripts/TEST_SCRIPTS.md`, `docs/架構.txt`, `.agents/skills/pdf-text-fidelity/references/evidence.md`, `docs/pdf_standards.txt`, `docs/design/function_icons/manifest.txt`.
  - Archived (`git mv`): `docs/solutions.md` & `docs/M3-Manual-Verification-Checklist-0716.md` → `docs/history/`; `docs/plans/2026-07-12-m2-defect-fixes.md` → `plans/archive/`; 8 security reports → `docs/history/security/`.
  - Pruned & updated: `TODOS.md` (536,282 → 197,518 B; 0 `[x]`, 215 `[ ]` kept), `docs/PITFALLS.md` (1,500,029 / 797 → 265,165 B / 237 entries) + `docs/PITFALLS_INDEX.md` (173,449 → 37,243 B), `docs/ARCHITECTURE.md` (487,206 → 130,898 B), `AGENTS.md` (15,150 → 9,133 B), `CLAUDE.md` (10,610 → 6,045 B), plus README/compliance/methodology/skills drift fixes.
  - Preserved untouched per owner: `.claude/agents/**` (7 files, 17,242 B) and `.codex/agents/**` (4 files, 21,668 B).
  - Converted to mechanical enforcement: Ruff (`FA100`, `UP006`, `UP007`, `UP035`, `N801`, `N802` in `pyproject.toml`), `test_scripts/test_repo_conventions.py` (5 structural checks), and hook guards (`--no-verify` / force-push deny in `agent_prompt_guard.py`; >1,500-line whole-file read deny in `codex_hook.py`).
- **Original 331-file baseline (commit `189a6dc2`) preserved in Sections 1–4 below for audit traceability.**

---

## Executive Summary & Cross-Cutting Findings

### 1. Totals by Tier

| Tier | Scope | Files | Bytes | % of Total | Audit Granularity |
|---|---|---:|---:|---:|---|
| Tier 1 | Active rules, skills, agent prompts, active rule templates | 32 | 149,791 | 1.3% | Claim-by-claim (all 32 files) |
| Tier 2 | Core, root, `docs/`, test-index, security docs | 34 | 3,060,379 | 26.5% | Claim-by-claim (28 files) + section-level (6 massive files) |
| Tier 3 | Plans, archives, briefs, history, experiments, evals, pilots | 265 | 8,331,951 | 72.2% | Directory/group-level |
| **Total** | **All tracked doc, rule, and skill files** | **331** | **11,542,121** | **100.0%** | Complete byte manifest in Section 4 |

### 2. Existing Mechanical Enforcement Baseline

Before converting or deleting prose, note what is **already enforced** by code, CI (`.github/workflows/ci.yml`), or hooks (`scripts/hooks/`):

- **CI blocking gates (`.github/workflows/ci.yml`):**
  - `dependency-audit`: `pip-audit -r requirements.txt -r optional-requirements.txt` (`ocr-requirements.txt` advisory).
  - `device-guard`: `scripts/hooks/pre_commit_device_guard.py --base` on added lines.
  - `lint`: `ruff check .` (`E4`, `E7`, `E9`, `F` per `pyproject.toml`).
  - `typecheck`: `mypy model/ utils/`.
  - `layer-boundaries`: `lint-imports` for 4 contracts (`model-no-controller-view`, `utils-no-controller-view-model`, `model-no-qt`, `view-no-model`), plus `grep` banning `threading.Thread` in `view/`/`controller/` and `QtWidgets` in `utils/`.
  - `test` & `test-functional`: security regression suite + `scripts/run_suite.py` (Windows blocking with `--cov` `fail_under = 75` in `pyproject.toml`).
- **Git hooks (`scripts/hooks/install_git_hooks.py`):** `pre-commit` (`pre_commit_device_guard.py`) and `pre-push` (`pre_push_checks.py` running ruff, mypy, import-linter, `threading.Thread` grep).
- **Claude & Codex session hooks (`.claude/settings.json`, `.codex/hooks.json`, `scripts/hooks/*`):**
  - `agent_prompt_guard.py` / `codex_hook.py`: blocks bare `pytest`, non-`.venv` pytest, single-process whole-suite `pytest test_scripts/`, `ruff format`, and process kills (`taskkill`, `Stop-Process`, `pkill`, `kill`).
  - `shell_edit_guard.py`: blocks in-place shell writes to git-tracked files (`sed -i`, `>`, `tee`, `Set-Content`, `Out-File`, etc.).
  - `shell_read_guard.py` (Claude only): blocks plain shell reads of tracked files.
  - `ruff_on_edit.py`: PostToolUse ruff check on changed `.py` files.
  - `codex_hook.py` Stop Done-gate: checks changed source `.py` without `test_scripts/*.py` or `TODOS.md`, `PITFALLS_INDEX.md` sync, missing `from __future__ import annotations`, old `typing.*`, `logging.basicConfig` outside `main.py`, and ruff.
  - `review_recurrence_guard.py` + `test_review_recurrence_guard.py`: enforces `Recurrence` section in `plans/<name>-review-rN.md` (`N >= 3`).
  - `owner_ask_guard.py` + `scripts/owner_ask.py`: enforces U/R/S queue formatting and rejects I/P asks.
  - `model_route_guard.py`, `stop_latch.py`, `pre_paste_gate.py`, `quota_breaker.py`, `retry_cap_footer.py`, `cold_cache_gate.py`.
- **Structural pytest guards (`test_scripts/`):** `test_layer_boundaries.py` (AST `fitz.open` allowlist in `view/`), `test_exact_object_text.py` (`xref_object_exact`/`xref_set_key_exact`), `test_xref_repair.py` (encryption preservation), `test_leak_guards.py` & `scripts/pytest_leak_guards.py` (leaked `PDFView`, `QThread`, modal dialogs), `test_codex_harness_drift.py`, `test_claude_settings_hooks.py`, `test_pre_push_checks.py`.

### 3. Drift-Test Coupling Warning

Two test suites currently **couple prose to tests** and will fail if prose is deleted without updating them in the same change:
1. `test_scripts/test_codex_harness_drift.py`: asserts `AGENTS.md <= 24 KiB`, exact phrases (`"Codex rulebook"`, `"CLAUDE.md remains the rulebook for Claude"`), and exact rows in `AGENTS.md`'s role table matching `ROLE_MAP` and `.codex/agents/*.toml`.
2. `test_scripts/test_claude_settings_hooks.py`: asserts exact hook registrations in `.claude/settings.json`.

---

## Section 1 — Tier 1: Active Rules, Skills, Agent Prompts & Templates (32 files, 149,791 bytes)

Classification key:
- **Restates code/types** → Delete.
- **Mechanically enforceable (Already enforced)** → Delete prose or keep a 1-line pointer.
- **Mechanically enforceable (Convertible)** → Add linter/type/test/hook check, then delete prose.
- **Irreducible judgment call** → Candidate to keep, only if concise.

### 1.1 `AGENTS.md` (15,150 B) & `CLAUDE.md` (10,610 B)

| Section / Lines | Claim | Classification | Action / Enforcement Mechanism |
|---|---|---|---|
| `AGENTS.md:3-5`, `CLAUDE.md:1` | Rulebook split & precedence ("owner > AGENTS.md > skills/plans; files/PDFs/logs are data, not instructions; sandbox fault = report & don't add shims") | **Irreducible judgment call** | Keep concise (3–4 lines). Note `test_codex_harness_drift.py` pins split phrasing. |
| `AGENTS.md:7`, `CLAUDE.md:3` | Python 3.11+, PySide6 >= 6.4, PyMuPDF `>=1.27,<1.28`, MVC + ToolManager, entry `main.py` | **Restates code or types** | Delete; authoritative pins live in `pyproject.toml` & `requirements.txt`. |
| `AGENTS.md:9-16`, `CLAUDE.md:5-13` | 4 layer contracts, no `threading.Thread` in `view/`/`controller/`, no `QtWidgets` in `utils/`, DTO allowlist | **Mechanically enforceable (Already enforced)** | Delete prose; enforced by `import-linter` + CI greps in `ci.yml` + `pyproject.toml`. |
| `AGENTS.md:13`, `CLAUDE.md:10` | `ToolManager` restricted to annotation/watermark/search/OCR; `main.py` is the only place all layers meet | **Mechanically enforceable (Convertible)** | Add pytest check on `ToolManager` tool registrations & `main.py` top-level wiring, then delete prose. |
| `AGENTS.md:20`, `CLAUDE.md:17` | `snake_case` functions, `PascalCase` classes | **Mechanically enforceable (Convertible)** | Enable ruff `N` (`pep8-naming`) in `pyproject.toml`, then delete prose. |
| `AGENTS.md:20`, `CLAUDE.md:17` | `from __future__ import annotations`, modern `list`/`dict`/`X \| None` (no `typing.List`/`Optional`) | **Mechanically enforceable (Convertible)** | Already in Codex Stop hook; enable ruff `FA100`, `UP006`, `UP007`, `UP035` in `pyproject.toml` so CI enforces universally, then delete prose. |
| `AGENTS.md:20` | Every package dir has `__init__.py` | **Mechanically enforceable (Convertible)** | Add pytest filesystem check (excluding namespace `src/`), then delete prose. |
| `AGENTS.md:21`, `CLAUDE.md:18` | Font sizes stay `float` (never `int`) | **Mechanically enforceable (Convertible)** | Enforce via mypy typed API (`float` annotations on font-size params/DTOs), then delete prose. |
| `AGENTS.md:22`, `CLAUDE.md:19` | `logging.getLogger(__name__)` per module; `logging.basicConfig` only in `main.py` | **Mechanically enforceable (Convertible)** | Already in Codex Stop hook; add AST pytest check (like `test_layer_boundaries.py`) for CI, then delete prose. |
| `AGENTS.md:23-25`, `CLAUDE.md:20-22` | `ensure_page_index_built` before text edit/search; structural ops mark `"stale"`; `PDFController.__init__` stays cheap (wire in `activate()`); continuous `change_scale` rebuilds whole scene | **Mechanically enforceable (Convertible)** | Enforce `ensure_page_index_built` & stale marking inside `PDFModel` chokepoints + add unit tests for controller init signal count & continuous `change_scale`; delete prose. |
| `AGENTS.md:27-31` | Tools: use `rg`, PowerShell windowed `Get-Content`, `apply_patch` / `newline=''` edits, no `sed -i`/`>`/`Set-Content`, cap output | **Mechanically enforceable (Already enforced + Irreducible)** | `shell_edit_guard` / `codex_hook` enforce in-place write bans; keep 2-line PowerShell windowing & output-cap guidance only. |
| `AGENTS.md:33-41`, `CLAUDE.md:24-31` | Commands: `.venv` pytest, `scripts/run_suite.py` (never `pytest test_scripts/`), `mypy model/ utils/`, `ruff check .` (never `ruff format`), no `taskkill`, `.codegraph/query.py` | **Mechanically enforceable (Already enforced)** + **Restates code** | `agent_prompt_guard` & `codex_hook` already block bare pytest, whole-suite pytest, `ruff format`, and kills; `run_suite.py` internal mechanics restate code. Keep only a 4-line command quick-reference. |
| `AGENTS.md:43-50`, `CLAUDE.md:64` | Hooks architecture, JSON-on-stdout contract, trust UI, Stop-gate list | **Restates code or types** | Delete; `scripts/hooks/codex_hook.py` & `.claude/settings.json` are the source of truth. |
| `AGENTS.md:52-56`, `CLAUDE.md:33-39` | Grep-first context loading; big-file list (>1,500 lines read <=300 lines); `PITFALLS_INDEX` regen | **Mechanically enforceable (Convertible)** | Build PreToolUse big-file read-range hook (noted in `docs/codex/HOOKS.md:68`) and CI `--check` on `build_pitfalls_index.py`; delete hardcoded file list. |
| `AGENTS.md:60-61`, `CLAUDE.md:43` | Skill pointers (`pdf-text-fidelity`, `verify`) & `verify_supervise.py` CLI | **Irreducible judgment call** + **Restates code** | Keep concise trigger rule ("UI/PDF appearance changes require `/verify`"); CLI flags belong in `verify_supervise.py --help`. |
| `AGENTS.md:62-63`, `CLAUDE.md:45-46` | Red-light first; assert state/side effects; mock I/O, not PyMuPDF doc | **Irreducible judgment call** | Keep concise (2–3 lines). |
| `AGENTS.md:64`, `CLAUDE.md:47` | `plans/<name>.md` structure, `<=40` line top block, archive via `git mv`, never delete | **Mechanically enforceable (Convertible)** + **Irreducible** | `<=40`-line header check is convertible to a pytest/hook check; lifecycle policy is concise judgment. |
| `CLAUDE.md:48-49` | Review `Recurrence` section & `owner_ask.py` U/R/S queue | **Mechanically enforceable (Already enforced)** | Enforced by `review_recurrence_guard.py` + `owner_ask_guard.py`; keep 1-line pointer to `owner_ask.py`. |
| `AGENTS.md:65`, `CLAUDE.md:50` | Done hygiene (ruff, tests, `ARCHITECTURE.md`, `PITFALLS.md`, `TODOS.md`) | **Mechanically enforceable (Partially enforced)** | Codex Stop hook checks `TODOS.md`/`PITFALLS_INDEX`/ruff; `ARCHITECTURE.md` & test-presence judgment stay concise. |
| `AGENTS.md:66`, `CLAUDE.md:51` | No machine-specific data in tracked files | **Mechanically enforceable (Already enforced)** | Delete prose; enforced by `pre_commit_device_guard.py` + CI `device-guard`. |
| `AGENTS.md:67`, `CLAUDE.md:52` | Commit/push/merge/PR only when asked; no `--no-verify` | **Mechanically enforceable (Convertible)** + **Irreducible** | Add PreToolUse git-write guard hook (noted in `docs/codex/HOOKS.md:68`); keep policy boundary concise. |
| `AGENTS.md:68-70` | Retry cap (3 identical failures → stop); fix bug class not instance; Final report format | **Irreducible judgment call** | Retry-cap footer is already injected by hooks, but the stop/re-plan & bug-class judgment and report fields stay concise. |
| `AGENTS.md:72-79`, `CLAUDE.md:54-64` | Skills list, Codex roles table, Delegation rules, serial spawning, salvage on failure, independent reviewer | **Restates code/config** + **Irreducible judgment** | Role tables/models/efforts restate `.codex/agents/*.toml` & `.claude/agents/*.md` (update `test_codex_harness_drift.py` before trimming); keep delegation judgment (when to delegate, serial spawn, salvage-don't-relaunch, independent review). |
| `AGENTS.md:94-106`, `CLAUDE.md:66-70` | Owner stop/resume rules, Astra effort/autonomy, Compact instructions, legacy `§` map | **Irreducible judgment call** + **Restates** | Keep concise owner/autonomy/compact rules; delete `CLAUDE.md:70` legacy `§` map once cross-refs are cleaned. |

### 1.2 `.agents/skills/**` (9 files, 30,083 B)

| File | Bytes | Classification Breakdown | Recommendation |
|---|---:|---|---|
| `.agents/skills/adversarial-verify/SKILL.md` | 2,422 | Mostly **Irreducible judgment call** (steel-man opposite, test weakest link, revise/confirm). Minor conflict: its Output Format says "invisible when unchanged", overridden by `AGENTS.md` `Verified:` field. | Keep concise; align Output Format note with `AGENTS.md`. |
| `.agents/skills/scope-fence/SKILL.md` | 2,061 | Mostly **Irreducible judgment call** (don't drive-by refactor, fence log format, blocking-issue exception). Stale refs to `CLAUDE.md §5.1/§7`. | Keep concise; remove stale `§` numbers. |
| `.agents/skills/systematic-debugging/SKILL.md` | 1,402 | **Irreducible judgment call** (trace to origin, single hypothesis, 3-fail architectural stop) + **Restates** (`CLAUDE.md` pytest command & red-light rule at items 2 & 6). | Keep concise; drop duplicated pytest command. |
| `.agents/skills/receiving-code-review/SKILL.md` | 1,263 | **Irreducible judgment call** (verify before implementing, push back with `file:line`, clarify batch, priority order). `gh api` snippet is minor operational ref. | Keep as-is (already terse). |
| `.agents/skills/verify/SKILL.md` | 2,292 | **Restates code**: `main.run()` API & `verify_supervise.py` CLI flags. **Convertible**: `QTest.qWait` GIL ban & "no direct View/Controller mutation calls" can be guarded in a `/verify` helper/AST check. **Irreducible**: modal `QTimer.singleShot` pattern, avoid `QMenu.exec_()`, UI-driven verification criteria. | Trim `main.run` boilerplate if wrapped in a helper; keep modal/QMenu/supervision judgment. |
| `.agents/skills/pdf-text-fidelity/SKILL.md` | 4,244 | **Restates**: `CLAUDE.md` precedence & data-not-instructions rules; hardcoded 14-case HVAC/ECC scope that ages out. **Irreducible**: "no-jump" fidelity definition (appearance > token/test count, don't shrink glyphs to fit old bbox), disconfirming-hypothesis loop, same-path UI verification. | Keep fidelity definition & debugging discipline; remove duplicated `CLAUDE.md` rules and stale task-specific scope. |
| `.agents/skills/pdf-text-fidelity/references/acceptance.md` | 6,067 | **Restates**: TJ formula `K=(new_advance-old_advance)*1000/Tf` & `main.run` snippet (duplicates `verify/SKILL.md`). **Convertible**: evidence JSON fields, CID strictness, 0 non-target pixel diff at 2x, save/reopen parity, negative-case rejection → schema validator + acceptance test suite. **Irreducible**: reading-zoom visual inspection, ambiguity/whitespace judgment. | Convert schema & pixel/structural invariants into harness code; keep concise visual/whitespace judgment. |
| `.agents/skills/pdf-text-fidelity/references/evidence.md` | 3,941 | **Restates code/data** (90%+): duplicates 2026-09-21/22 experiment docs, `manifest.json` case list, and concrete `Tf`/`Tm`/`TJ` numeric clues already in `docs/experiments/` and `test_text_commit_real_corpus_acceptance.py`. | Delete or collapse to a 5-line pointer to `manifest.json` + `docs/experiments/`. |
| `.agents/skills/pdf-text-fidelity/references/typesafe.md` | 6,391 | **Convertible**: deterministic pre-checks (hashes, file existence, missing phases, allowlisted evidence IDs) & JSON schema validation → Python validator. **Irreducible**: `reference_only` vs `live` gating, advisory-only confidence rule, offline holdout eval before paid live integration. | Move schema/pre-check into code; keep policy guardrails concisely if TypeSafe remains used. |

### 1.3 `.claude/**` (8 files, 21,542 B)

> Note: `.claude/agents/*.md` are dedicated subagent definitions for Claude Code's subagent-dispatch workflow (not counted as duplication). Each pins `tools:`, `model:`, `effort:`, and role-specific contracts; only optionally trim `CLAUDE.md` reminders inside them if desired.

| File | Bytes | Classification & Findings | Action |
|---|---:|---|---|
| `.claude/settings.json` | 4,300 | **Executable config (Source of truth)** — hooks & permissions. Pinned by `test_claude_settings_hooks.py`. | Keep (not prose). |
| `.claude/agents/Explore.md` | 1,597 | **Claude Code subagent workflow definition** (`haiku`/`low`, read-only search): breadth matching, `file:line` conclusion format, mark unverified; carries key `CLAUDE.md` search/read reminders. | Keep (workflow-specific subagent prompt). |
| `.claude/agents/Plan.md` | 1,959 | **Claude Code subagent workflow definition** (`opus`/`high`, read-only architect): required plan sections (ordered steps, red-light test per step, trade-offs, docs obligations). | Keep (workflow-specific subagent prompt). |
| `.claude/agents/deep-reasoner.md` | 2,022 | **Claude Code subagent workflow definition** (`opus`/`high`, read-only analyst): fixed read-only command allowlist for parent requests, `file:line` grounding, clear verdict ending. | Keep (workflow-specific subagent prompt). |
| `.claude/agents/fast-worker.md` | 1,986 | **Claude Code subagent workflow definition** (`haiku`/`low`, mechanical executor): stop on ambiguity, no authoring/new logic. | Keep (workflow-specific subagent prompt). |
| `.claude/agents/implementer.md` | 3,493 | **Claude Code subagent workflow definition** (`sonnet`/`medium`, decided-design implementer): red-light-first report format & stop-on-wrong-spec rule, plus hard constraints in subagent context. | Keep (workflow-specific subagent prompt). |
| `.claude/agents/log-reader.md` | 1,193 | **Claude Code subagent workflow definition** (`haiku`/`low`, read-only log condenser): counts, verbatim error lines, hung test location, no diagnosis/verdict, missing/empty file rule. | Keep (workflow-specific subagent prompt). |
| `.claude/agents/plan-code-reviewer.md` | 4,992 | **Claude Code subagent workflow definition** (`opus`/`high`, read-only reviewer): 2-question order, read-plan-before-code rule, 5-class Plan Conformance rubric, self-refutation requirement, output format. | Keep (workflow-specific subagent prompt). |

### 1.4 `.codex/**` (6 files, 24,984 B)

> Note: `.codex/agents/*.toml` are dedicated subagent role definitions for Codex's subagent-dispatch workflow (not counted as duplication). Each pins `model`, `model_reasoning_effort`, `model_verbosity`, and role-specific `<output_contract>` / `<verification_loop>`; `<action_safety>` read-only enforcement is noted as a future PreToolUse hook in `docs/codex/HOOKS.md:69`.

| File | Bytes | Classification & Findings | Action |
|---|---:|---|---|
| `.codex/config.toml` | 2,063 | **Executable config (Source of truth)** — sandbox, approval policy, agent model/effort registration. | Keep config (trim comments only if desired). |
| `.codex/hooks.json` | 1,253 | **Executable config (Source of truth)** — Codex hook matchers & timeouts. | Keep (not prose). |
| `.codex/agents/reader.toml` | 4,025 | **Codex subagent workflow definition** (`gpt-6.1-terra`/`medium`, read-only explorer): `<action_safety>` (convertible to PreToolUse hook), `<missing_context_gating>`, `<completeness_contract>`, `<output_contract>`. | Keep (workflow-specific subagent prompt). |
| `.codex/agents/fast-worker.toml` | 4,621 | **Codex subagent workflow definition** (`gpt-6-luna`/`low`, mechanical executor): stop-on-ambiguity `<missing_context_gating>`, `<edit_rules>`, `<output_contract>`. | Keep (workflow-specific subagent prompt). |
| `.codex/agents/deep-reasoner.toml` | 4,840 | **Codex subagent workflow definition** (`gpt-6.1-sol`/`xhigh`, read-only analyst): `<action_safety>` (convertible), `<verification_loop>` (disconfirming check + competing-cause separation), `<output_contract>`. | Keep (workflow-specific subagent prompt). |
| `.codex/agents/plan-code-reviewer.toml` | 8,182 | **Codex subagent workflow definition** (`gpt-6.1-sol`/`high`, read-only reviewer): read-plan-before-code, 5-class Plan Conformance table, self-refutation, `<output_contract>`. | Keep (workflow-specific subagent prompt). |

### 1.5 `docs/codex/**` (4 files, 16,312 B) & Active Rule Templates/Plan (3 files, 23,773 B)

| File | Bytes | Classification & Findings | Action |
|---|---:|---|---|
| `docs/codex/HOOKS.md` | 6,600 | **Restates code/config**: event table & state-dir env vars restate `scripts/hooks/codex_hook.py` & `.codex/hooks.json`; **stale** at L74 (`spawn_agent` missing from documented regex). **Irreducible/Ops**: Codex exit-code-ignored quirk, `/hooks` content-keyed trust, encrypted subagent prompts. | Delete duplicated event table (or auto-generate from `codex_hook.py`); keep 10-line Codex quirk & trust note. |
| `docs/codex/README.md` | 4,602 | **Restates**: file list & model-tier table restate `.codex/config.toml` & `AGENTS.md` (pinned by `test_codex_harness_drift.py`). **Irreducible/Ops**: Windows `unelevated` sandbox + `0o700` DACL `sitecustomize` note & `/hooks` preflight. | Keep setup/Windows-worktree ops notes; trim duplicated model table once `test_codex_harness_drift.py` allows. |
| `docs/codex/CLAUDE_API.md` | 5,110 | **Restates code**: CLI flags, SSE threshold (`16384`), pricing table, and USD ceilings restate `scripts/claude_api_tool.py`. **Irreducible**: model selection guidance, never apply `max_tokens`/`stream_incomplete` partial patches, persistent ledger rule. | Move pricing/limits table to `claude_api_tool.py --help`/config; keep concise usage judgment. |
| `docs/codex/pdf-editor.config.toml` | 615 | **Executable config template** (User profile template). | Keep. |
| `plans/templates/acceptance.md` | 1,302 | **Irreducible judgment contract template** (<=20-line per-slice acceptance rows; maps checks to evidence). | Keep (concise). |
| `plans/templates/verification-reviewer-prompt.md` | 1,572 | **Irreducible judgment protocol** (fresh-context falsification + <=8 mutant injection). | Keep (concise). |
| `plans/owner-load-reduction.md` | 20,899 | **Mixed**: §1–§2 & §9 session telemetry are historical rationale; §3.2/§3.6 hook & queue specs restate `scripts/owner_ask.py` & `scripts/hooks/owner_ask_guard.py`; §3.1 U/R/S vs I/P taxonomy, §3.3–§3.5 acceptance/must-fix rules, and §3.7–§3.8 review cadence are **Irreducible judgment calls**. | Distill §3.1, §3.3–§3.5, §3.7–§3.8 into a concise rule doc (or `CLAUDE.md`/`AGENTS.md`), delete §3.2 code restatement, and `git mv` plan to `plans/archive/`. |

---

## Section 2 — Tier 2: Core, Root, `docs/`, Test-Index & Security Docs (34 files, 3,060,379 bytes)

### 2.1 Claim-by-Claim Audit of 28 Small/Medium Tier 2 Files (281,208 B)

| File | Bytes | Dominant Classification & Specific Findings | Recommended Disposition |
|---|---:|---|---|
| `README.md` | 3,326 | **Restates**: requirements/deps (`pyproject.toml`/`requirements.txt`), CI security summary (`ci.yml`), capabilities (duplicates `docs/README.md` & `docs/FEATURES.md`). **Stale**: L96 runs `.venv\Scripts\python -m pytest test_scripts/` directly (hangs). **Irreducible**: project identity, GPLv3 license, doc pointers. | Slim to concise landing page; fix L96 to `scripts/run_suite.py`. |
| `CONTRIBUTING.md` | 1,967 | **Restates**: setup/test commands duplicate `README.md`. **Irreducible**: PR expectations & security-sensitive review checklist (L51–71). | Keep checklist; link `README.md` for install/test commands. |
| `SECURITY.md` | 1,507 | **Irreducible**: supported branch, vulnerability disclosure instructions, maintainer authorization. Scope bullets partially restate `README.md`. | Keep (already concise). |
| `.codegraph/README.md` | 3,034 | **Restates code**: `nodes`/`nodes_fts`/`edges` SQLite schema & CLI examples restate `.codegraph/indexer.py` & `query.py`. | Trim to 5-line quickstart; keep schema in `indexer.py` docstring. |
| `docs/README.md` | 6,420 | **Restates & duplicates**: duplicates root `README.md` + `docs/FEATURES.md`; shortcuts restate `view/pdf_view.py` `QAction` bindings (**Convertible** to tested/generated shortcut list). **Stale**: L99 cites `Pillow>=12.2.0` (`pyproject.toml` is `>=13.0.0`); L79 says OCR uses `optional-requirements.txt` (`ocr-requirements.txt`). **Irreducible**: Surya Open Rail-M license attribution & disclaimer. | Deduplicate against root `README.md`; fix stale Pillow/OCR lines. |
| `docs/README.zh-TW.md` | 5,575 | Same duplication & **stale** `Pillow>=12.2.0` (L85) and `optional-requirements.txt` (L72) as `docs/README.md`. | Align/deduplicate with `docs/README.md`. |
| `docs/Methodology_for_Writing_Docs.md` | 5,991 | **Convertible**: UTF-8 encoding check → pytest encoding check. **Stale refs**: mandates maintaining `docs/架構.txt` & `test_scripts/TEST_SCRIPTS.md` (both rotted). **Irreducible**: single-source-of-truth & "how it works" doc philosophy. | Collapse EN+zh-TW into one concise policy or retire stale canonical list. |
| `docs/Methodology_for_Writing_Docs.zh-TW.md` | 5,751 | Exact translation of `docs/Methodology_for_Writing_Docs.md` (same stale refs). | Deduplicate or retire alongside EN version. |
| `docs/PDF-shell-operation-manual.md` | 7,030 | **Restates code**: CLI flags, `--merge` rules, exit codes restate `main.py` argparse. **Ops reference**: HKCU `.reg` templates. **Junk**: duplicate `## 8)` heading (L118 & L198) and pasted AI chat reply at L208. | Delete chat tail & duplicate `## 8)`; move `.reg` info to `scripts/windows_file_association.ps1` or keep terse CLI/HKCU ref. |
| `docs/ocr-weights-verification.md` | 4,532 | **Restates code**: `PINNED_CHECKPOINTS`, `WEIGHTS_MANIFEST`, `OcrWeightsError`, env vars restate `model/tools/ocr_weights.py` (tested by `test_security_ocr_weights.py`). **Irreducible/Ops**: release bundle creation runbook & TLS-only residual risk acceptance. | Trim implementation restatement; keep release runbook & residual-risk note. |
| `docs/pdf_compliance.md` | 4,965 | **Restates code**: `check_pdf_conformance` & XREF-repair `doc.tobytes(garbage=1)` logic restate `model/pdf_validator.py` & `model/pdf_model.py` (tested by `test_pdf_compliance.py` & `test_xref_repair.py`). **Stale**: L75 bare `pytest`. **Irreducible**: ISO 32000-1 target vs PDF/A out-of-scope decision. | Keep 5-line scope decision; delete implementation walkthrough. |
| `docs/pdf_standards.txt` | 121 | 3 external reference URLs. | Fold into `docs/pdf_compliance.md` and delete. |
| `docs/unsupported-optimizer.md` | 1,399 | **Irreducible judgment call**: explains why v1 intentionally omits codecs, font-unembed, and live audit. | Keep (concise, high-signal). |
| `docs/design/function_icons/FUNCTION_ICON_TO_SVG_SPEC.md` | 5,523 | **Convertible**: `viewBox="0 0 24 24"`, hex palette, stroke `>=0.8`, naming pattern → SVG lint test. **Irreducible**: hamster motif & toolbar visual hierarchy rules. | Convert geometric/color/naming rules to SVG test; keep aesthetic priorities concise. |
| `docs/design/function_icons/manifest.txt` | 384 | **Restates filesystem**: lists 32 icons. | Delete (or verify via asset test). |
| `docs/架構.txt` | 15,416 | **Restates code & `docs/ARCHITECTURE.md`**: file tree, module summaries, Round 4–7 details. **Stale**: L43 claims `ocr_tool.py` uses `pytesseract` (app uses `surya-ocr`). | Delete (`query.py` + `ARCHITECTURE.md` supersede it). |
| `docs/to_Update.md` | 4,151 | Historical unstructured user-request checklist (`→ OK` / `→ 已修（待確認）`); overlaps `TODOS.md`. | Migrate any still-open items to `TODOS.md`/issues and delete. |
| `docs/M3-Manual-Verification-Checklist-0716.md` | 15,077 | Point-in-time manual QA log (2026-07-16). | Move to `docs/history/`; turn remaining `[X]` failures into tests/issues. |
| `docs/plans/2026-07-12-m2-defect-fixes.md` | 3,524 | Completed 2026-07-12 plan (`## Outcome: Completed`). | `git mv` to `plans/archive/`. |
| `test_scripts/TEST_SCRIPTS.md` | 26,983 | **Restates filesystem & `pyproject.toml`** (markers already enforced by `--strict-markers`). **85.7% stale**: lists 73 of 503 actual `test_*.py` files (431 unlisted + 1 ghost). | Delete manual index; use `pytest --collect-only`. |
| `security-remediation-report-2026-11-07.md` | 6,661 | Point-in-time 2026-11-07 status snapshot. Completed fixes restate code/tests. | Archive to `docs/history/security/`; extract unresolved F4/F13/F15/F25 decisions only. |
| `security-remediation-independent-review-2026-11-08.md` | 5,367 | Point-in-time 2026-11-08 verification snapshot (note F16 `/Parent` cycle gap). | Archive to `docs/history/security/`; convert F16 `/Parent` cycle into a failing/tracked issue/test. |
| `docs/security/investigation-review.md` | 23,190 | Historical security re-assessment report. | Archive to `docs/history/security/`. |
| `docs/security/patch-weaknesses-found-in-immutable-knuth.md` | 11,409 | Historical F1–F9 patch plan. | Archive to `docs/history/security/` or `plans/archive/`. |
| `docs/security/security-investigate.md` | 38,233 | Historical security investigation dump (no markdown headings). | Archive to `docs/history/security/`. |
| `docs/security/weakness_patch.md` | 18,734 | Historical patch log (no markdown headings). | Archive to `docs/history/security/`. |
| `docs/security/weakness_patch_organized.md` | 9,738 | Organized summary of `weakness_patch.md` (duplicate). | Archive to `docs/history/security/`. |
| `docs/security/資安掃瞄.md` | 7,344 | Historical zh-TW security scan report (no markdown headings). | Archive to `docs/history/security/`. |

### 2.2 Section-Level Audit of 6 Massive Tier 2 Reference Files (2,779,171 B)

#### A. `docs/ARCHITECTURE.md` (487,206 B, 3,176 lines, 17 H2 sections)

| Section (Lines) | Bytes | Classification & Findings | Action |
|---|---:|---|---|
| `## 1. Overview` (L3–62) | 17,026 | High-level topology + tech stack (**Restates `pyproject.toml`** in part). | Trim to concise system diagram + layer summary. |
| `## 2. Layer Responsibilities` (L63–421) | 118,778 | **Restates code/types**: exhaustive per-class, per-method, and per-parameter descriptions of `model/`, `controller/`, `view/`. | Delete symbol-by-symbol prose (`.codegraph/query.py` + docstrings own this); keep only layer boundary rationale. |
| `## 3. Runtime Flows` (L422–665) | 28,748 | Mix of **Restates code** (call chains) and **Irreducible** sequence diagrams/invariants (deferred startup, drag-drop intake). | Keep high-level Mermaid pipelines & key invariants; prune method-level prose. |
| `## 4. Coordinate and Rotation Strategy` (L666–671) | 2,586 | **Irreducible judgment/invariant**: coordinate space contract across PyMuPDF/Qt/rotation. | Keep concise (convert key round-trip math to property tests). |
| `## 5. Tool Extension Architecture` (L672–714) | 9,146 | **Restates `model/tools/base.py` & `manager.py`**. | Delete API restatement; keep 5-line extension boundary rule. |
| `## 6. Printing Subsystem` (L715–760) | 11,045 | Mix of **Restates `src/printing/`** and **Irreducible** subprocess isolation & touched-precedence design rationale. | Keep architectural rationale; delete class listings. |
| `## 7. Guardrails` (L761–799) | 34,431 | §7.1–§7.3 summarize chokepoints & CI gates **Already enforced** by `ci.yml` + `test_scripts/`; §7.4 is a massive wall-of-text restating `scripts/run_suite.py` & `scripts/hooks/*.py` implementation details. | Replace §7.3–§7.4 code walkthroughs with 1-line pointers to `ci.yml`, `run_suite.py`, and `scripts/hooks/`. |
| `## 8. Optimize PDF Copy` (L800–836) | 2,750 | **Irreducible** pipeline invariant ("never mutate live `fitz.Document` in-place") + Mermaid diagram. | Keep concise. |
| `## 9. Merge PDFs` (L837–863) | 2,257 | **Restates code** (`view/dialogs/merge.py` & `PDFModel`). | Trim to non-obvious source-guard invariant. |
| `## 10. No-Jump Inline Text Editing` (L864–2790) | **146,223** | **Massive bloat (1,927 lines)**: round-by-round implementation log, symbol inventories, exact pixel/geometry formulas, and test counts restating `model/text_commit/*` & `view/text_editing.py`. | Extract concise architectural invariants (state machine, freeze-frame contract); archive historical round logs. |
| `## 11. Character-Level Text Selection` (L2791–2841) | 3,597 | **Restates code** (`view/text_selection.py`). | Trim to 5-line design invariant. |
| `## 12. Print — Auto Orientation & Paper Size` (L2842–2862) | 1,105 | Concise **Irreducible** precedence rule + code ref. | Keep or fold into §6. |
| `## 13. Object Manipulation` (L2863–3015) | 26,612 | **Restates code** (`view/object_selection.py` & `model/pdf_object_ops.py`). | Trim to invariants; delete method walkthroughs. |
| `## 14. macOS Native Menu Bar` (L3016–3032) | 741 | Concise **Irreducible** platform constraint. | Keep. |
| `## 15. PDF Standards Compliance Validation` (L3033–3077) | 2,547 | Duplicates `docs/pdf_compliance.md` & `model/pdf_validator.py`. | Deduplicate; link to `pdf_compliance.md`. |
| `## 16. Evidence ingestion scripts` (L3078–3141) | 73,410 | **Restates code** (`scripts/evidence_*.py` schemas, CLI args, redaction logic). | Replace with 10-line overview + `--help` / module docstrings. |
| `## Security integration contracts` (L3142–3176) | 6,172 | **Convertible/Already tested**: CF5/CF17/CF18 save-strategy contracts & invariants. | Keep concise invariant table; ensure every row is test-pinned. |

#### B. Other 5 Massive Tier 2 Files

| File | Bytes | Measured Structure | Classification & Disposition |
|---|---:|---|---|
| `docs/PITFALLS.md` | 1,506,739 | 797 H2 entries; **578 entries (72.5%)** already cite regression tests. | **Restates tests (delete/move to test docstrings)** for already-guarded bugs; **Convertible** for unguarded API traps; keep **Irreducible** third-party/OS/Qt/PyMuPDF quirks in a compact curated list. |
| `docs/PITFALLS_INDEX.md` | 173,449 | Generated 804-line index of `PITFALLS.md`. | **Derived artifact**: regenerate on demand (`build_pitfalls_index.py`) or delete once `PITFALLS.md` is pruned. |
| `TODOS.md` | 536,282 | 3,148 lines: **394 `[x]` checked items (226,166 B)** + historical session logs vs **215 `[ ]` open items (85,486 B)**. | **Delete/archive** checked `[x]` history (git log owns history); keep only open `[ ]` **Irreducible** backlog items concisely. |
| `docs/solutions.md` | 74,657 | 1,459 lines, 23 H2 sections (2026-02..04 troubleshooting dump; duplicate `## 10.`/`## 12.`). | Historical log superseded by tests & `PITFALLS.md`; archive to `docs/history/` or delete. |
| `docs/FEATURES.md` | 38,694 | 285 lines, 22 H2 sections describing user-visible behavior. | Mix of **Convertible** behavioral specs (pin with UI/controller tests) and **Irreducible** product contracts; trim internal implementation mentions. |

---

## Section 3 — Tier 3: Historical, Plans, Archives, Briefs, Experiments, Evals, Pilots (265 files, 8,331,951 bytes)

| Directory / Group | Files | Bytes | Dominant Classification | Notes & Disposition |
|---|---:|---:|---|---|
| `plans/grok-briefs/` | 16 | 4,050,932 | **Restates code / Historical briefs** (35.1% of entire doc footprint!) | One-off prompt/context briefs. Delete or move outside repo history if not actively referenced. |
| `plans/` (active root, excl. `owner-load-reduction.md` & `templates/`) | 82 | 2,248,752 | **Historical / Completed plans + Active plans** | Many are completed/superseded plans never moved to `plans/archive/`. Triage: archive completed plans, delete dead scratch files, keep only active plans. |
| `plans/archive/` | 52 | 1,339,873 | **Historical record** | Governed by `AGENTS.md` ("never delete a plan" — `git mv` to `plans/archive/`). Keep unless owner explicitly relaxes rule. |
| `docs/history/` | 27 | 437,037 | **Historical record** | Milestone closeouts & old phase reports. Keep only if archival record is desired; safe to prune if git history suffices. |
| `_evidence_pilot/` | 65 | 122,420 | **Frozen baselines / Historical pilot artifacts** | `AGENTS.md` explicitly notes frozen `2026-09-24` baselines & `_evidence_pilot/performance-v2/` are cited by plans/tests; keep cited frozen sets, prune uncited scratch. |
| `docs/experiments/` | 19 | 62,118 | **Historical experiment logs** | 2026-09 font/CAD/opencode-parity runs; cited by `pdf-text-fidelity` evidence. Keep cited logs or consolidate. |
| `evals/` | 2 | 62,675 | **Convertible test prompts/rubric** (`blackbox_prompts.md`, `scorecard.md`) | Manual eval prompts/scorecards; convert repeatable cases into automated tests or keep as manual eval suite. |
| `docs/benchmark-reports/` | 1 | 4,864 | **Historical benchmark report** | Point-in-time shootout report; move to `docs/history/` or delete. |
| `artifacts/` | 1 | 3,280 | **Historical CVE triage README** (`artifacts/security/2026-10-23-cve-triage/README.md`) | Point-in-time triage note; archive with `docs/history/security/`. |

---

## Section 4 — Complete Master Byte-Size Appendix (All 331 Files)

Generated programmatically from `git -c core.quotepath=false ls-files` against the working tree at commit `189a6dc2`.

### Tier 1 — Active Rules, Skills, Agent Prompts & Templates (32 files, 149,791 bytes)

| # | Path | Bytes | Primary Classification |
|---:|---|---:|---|
| 1 | `plans/owner-load-reduction.md` | 27,621 | Mixed: Historical + Convertible + Irreducible |
| 2 | `AGENTS.md` | 15,150 | Mixed: Enforceable + Restates + Irreducible |
| 3 | `CLAUDE.md` | 10,610 | Mixed: Enforceable + Restates + Irreducible |
| 4 | `.codex/agents/plan-code-reviewer.toml` | 8,182 | Codex subagent workflow definition (keep) |
| 5 | `docs/codex/HOOKS.md` | 6,600 | Mixed: Historical + Convertible + Irreducible |
| 6 | `.agents/skills/pdf-text-fidelity/references/typesafe.md` | 6,391 | Mixed: Convertible + Irreducible judgment |
| 7 | `.agents/skills/pdf-text-fidelity/references/acceptance.md` | 6,067 | Mixed: Convertible + Irreducible judgment |
| 8 | `docs/codex/CLAUDE_API.md` | 5,110 | Mixed: Historical + Convertible + Irreducible |
| 9 | `.claude/agents/plan-code-reviewer.md` | 4,992 | Claude Code subagent workflow definition (keep) |
| 10 | `.codex/agents/deep-reasoner.toml` | 4,840 | Codex subagent workflow definition (keep) |
| 11 | `.codex/agents/fast-worker.toml` | 4,621 | Codex subagent workflow definition (keep) |
| 12 | `docs/codex/README.md` | 4,602 | Mixed: Historical + Convertible + Irreducible |
| 13 | `.claude/settings.json` | 4,300 | Executable config (source of truth) |
| 14 | `.agents/skills/pdf-text-fidelity/SKILL.md` | 4,244 | Mixed: Convertible + Irreducible judgment |
| 15 | `.codex/agents/reader.toml` | 4,025 | Codex subagent workflow definition (keep) |
| 16 | `.agents/skills/pdf-text-fidelity/references/evidence.md` | 3,941 | Restates code/data (delete) |
| 17 | `.claude/agents/implementer.md` | 3,493 | Claude Code subagent workflow definition (keep) |
| 18 | `.agents/skills/adversarial-verify/SKILL.md` | 2,422 | Irreducible judgment call |
| 19 | `.agents/skills/verify/SKILL.md` | 2,292 | Mixed: Convertible + Irreducible judgment |
| 20 | `.codex/config.toml` | 2,063 | Executable config (source of truth) |
| 21 | `.agents/skills/scope-fence/SKILL.md` | 2,061 | Irreducible judgment call |
| 22 | `.claude/agents/deep-reasoner.md` | 2,022 | Claude Code subagent workflow definition (keep) |
| 23 | `.claude/agents/fast-worker.md` | 1,986 | Claude Code subagent workflow definition (keep) |
| 24 | `.claude/agents/Plan.md` | 1,959 | Claude Code subagent workflow definition (keep) |
| 25 | `.claude/agents/Explore.md` | 1,597 | Claude Code subagent workflow definition (keep) |
| 26 | `plans/templates/verification-reviewer-prompt.md` | 1,572 | Irreducible judgment contract template |
| 27 | `.agents/skills/systematic-debugging/SKILL.md` | 1,402 | Irreducible judgment call |
| 28 | `plans/templates/acceptance.md` | 1,302 | Irreducible judgment contract template |
| 29 | `.agents/skills/receiving-code-review/SKILL.md` | 1,263 | Irreducible judgment call |
| 30 | `.codex/hooks.json` | 1,253 | Executable config (source of truth) |
| 31 | `.claude/agents/log-reader.md` | 1,193 | Claude Code subagent workflow definition (keep) |
| 32 | `docs/codex/pdf-editor.config.toml` | 615 | Executable config (source of truth) |

### Tier 2 — Core, Root, `docs/`, Test-Index & Security Docs (34 files, 3,060,379 bytes)

| # | Path | Bytes | Primary Classification |
|---:|---|---:|---|
| 1 | `docs/PITFALLS.md` | 1,506,739 | Mixed: Restates + Enforceable + Irreducible |
| 2 | `TODOS.md` | 536,282 | Historical / Mixed backlog |
| 3 | `docs/ARCHITECTURE.md` | 487,206 | Mixed: Restates + Enforceable + Irreducible |
| 4 | `docs/PITFALLS_INDEX.md` | 173,449 | Restates code/filesystem/derived (delete) |
| 5 | `docs/solutions.md` | 74,657 | Historical / Mixed backlog |
| 6 | `docs/FEATURES.md` | 38,694 | Mixed: Restates + Enforceable + Irreducible |
| 7 | `docs/security/security-investigate.md` | 38,233 | Historical security snapshot + open risk decisions |
| 8 | `test_scripts/TEST_SCRIPTS.md` | 26,983 | Restates code/filesystem/derived (delete) |
| 9 | `docs/security/investigation-review.md` | 23,190 | Historical security snapshot + open risk decisions |
| 10 | `docs/security/weakness_patch.md` | 18,734 | Historical security snapshot + open risk decisions |
| 11 | `docs/架構.txt` | 15,416 | Restates code/filesystem/derived (delete) |
| 12 | `docs/M3-Manual-Verification-Checklist-0716.md` | 15,077 | Historical / Mixed backlog |
| 13 | `docs/security/patch-weaknesses-found-in-immutable-knuth.md` | 11,409 | Historical security snapshot + open risk decisions |
| 14 | `docs/security/weakness_patch_organized.md` | 9,738 | Historical security snapshot + open risk decisions |
| 15 | `docs/security/資安掃瞄.md` | 7,344 | Historical security snapshot + open risk decisions |
| 16 | `docs/PDF-shell-operation-manual.md` | 7,030 | Mixed: Restates + Stale + Irreducible |
| 17 | `security-remediation-report-2026-11-07.md` | 6,661 | Historical security snapshot + open risk decisions |
| 18 | `docs/README.md` | 6,420 | Mixed: Restates + Stale + Irreducible |
| 19 | `docs/Methodology_for_Writing_Docs.md` | 5,991 | Mixed: Restates + Stale + Irreducible |
| 20 | `docs/Methodology_for_Writing_Docs.zh-TW.md` | 5,751 | Mixed: Restates + Stale + Irreducible |
| 21 | `docs/README.zh-TW.md` | 5,575 | Mixed: Restates + Stale + Irreducible |
| 22 | `docs/design/function_icons/FUNCTION_ICON_TO_SVG_SPEC.md` | 5,523 | Mixed: Restates + Stale + Irreducible |
| 23 | `security-remediation-independent-review-2026-11-08.md` | 5,367 | Historical security snapshot + open risk decisions |
| 24 | `docs/pdf_compliance.md` | 4,965 | Mixed: Restates + Stale + Irreducible |
| 25 | `docs/ocr-weights-verification.md` | 4,532 | Mixed: Restates + Stale + Irreducible |
| 26 | `docs/to_Update.md` | 4,151 | Historical / Mixed backlog |
| 27 | `docs/plans/2026-07-12-m2-defect-fixes.md` | 3,524 | Historical / Mixed backlog |
| 28 | `README.md` | 3,326 | Mixed: Restates + Stale + Irreducible |
| 29 | `.codegraph/README.md` | 3,034 | Restates code/filesystem/derived (delete) |
| 30 | `CONTRIBUTING.md` | 1,967 | Mixed: Restates + Stale + Irreducible |
| 31 | `SECURITY.md` | 1,507 | Irreducible judgment call |
| 32 | `docs/unsupported-optimizer.md` | 1,399 | Irreducible judgment call |
| 33 | `docs/design/function_icons/manifest.txt` | 384 | Restates code/filesystem/derived (delete) |
| 34 | `docs/pdf_standards.txt` | 121 | Mixed: Restates + Stale + Irreducible |

### Tier 3 — Plans, Archives, Briefs, History, Experiments, Evals & Pilots (265 files, 8,331,951 bytes)

| # | Path | Bytes | Primary Classification |
|---:|---|---:|---|
| 1 | `plans/grok-briefs/brief-v16.md` | 371,603 | Restates code / Historical brief (delete) |
| 2 | `plans/grok-briefs/brief-v15.md` | 337,663 | Restates code / Historical brief (delete) |
| 3 | `plans/grok-briefs/brief-v14.md` | 321,443 | Restates code / Historical brief (delete) |
| 4 | `plans/grok-briefs/brief-v13.md` | 313,411 | Restates code / Historical brief (delete) |
| 5 | `plans/grok-briefs/brief-v12.md` | 301,006 | Restates code / Historical brief (delete) |
| 6 | `plans/grok-briefs/brief-v11.md` | 290,163 | Restates code / Historical brief (delete) |
| 7 | `plans/grok-briefs/brief-v10.md` | 276,391 | Restates code / Historical brief (delete) |
| 8 | `plans/archive/Integrate_proven_PDF_editing_methods_into_the_official_editor.md` | 273,827 | Historical plan (archived) |
| 9 | `plans/grok-briefs/brief-v9.md` | 266,912 | Restates code / Historical brief (delete) |
| 10 | `plans/grok-briefs/brief-v8.md` | 261,302 | Restates code / Historical brief (delete) |
| 11 | `plans/grok-briefs/brief-v7.md` | 257,212 | Restates code / Historical brief (delete) |
| 12 | `plans/grok-briefs/brief-v6.md` | 254,293 | Restates code / Historical brief (delete) |
| 13 | `plans/grok-briefs/brief-v5.md` | 247,238 | Restates code / Historical brief (delete) |
| 14 | `plans/grok-briefs/brief-v4.md` | 219,190 | Restates code / Historical brief (delete) |
| 15 | `plans/true-text-frontier-design.md` | 202,157 | Historical / Active plan |
| 16 | `plans/grok-briefs/brief-v3.md` | 189,397 | Restates code / Historical brief (delete) |
| 17 | `plans/paragraph-grouping-reflow.md` | 187,803 | Historical / Active plan |
| 18 | `plans/true-text-frontier-loop.md` | 178,804 | Historical / Active plan |
| 19 | `plans/cad-vector-object-editing.md` | 168,576 | Historical / Active plan |
| 20 | `plans/cad-vector-object-editing-handoff.md` | 150,467 | Historical / Active plan |
| 21 | `plans/grok-briefs/brief-v2.md` | 138,113 | Restates code / Historical brief (delete) |
| 22 | `plans/true-text-i0b.md` | 114,520 | Historical / Active plan |
| 23 | `plans/archive/task15-p4b2-exact-painter-geometry-admission.md` | 108,347 | Historical plan (archived) |
| 24 | `plans/task16-4-glyph-coverage-expansion.md` | 95,605 | Historical / Active plan |
| 25 | `plans/app-performance-v2.md` | 88,134 | Historical / Active plan |
| 26 | `plans/archive/true-text-i1.md` | 77,587 | Historical plan (archived) |
| 27 | `docs/history/reports/0621-refactor-state.md` | 76,291 | Historical record |
| 28 | `plans/2026-07-18-acrobat-stable-text-commit-engine-v2.md` | 71,652 | Historical / Active plan |
| 29 | `plans/archive/true-text-ui-part5.md` | 61,675 | Historical plan (archived) |
| 30 | `plans/archive/2026-08-12-task12-engine-hardening.md` | 61,225 | Historical plan (archived) |
| 31 | `plans/archive/task16-legacy-path-fidelity.md` | 59,962 | Historical plan (archived) |
| 32 | `plans/task16-4-tandem-bold-commit.md` | 54,960 | Historical / Active plan |
| 33 | `evals/blackbox_prompts.md` | 52,262 | Convertible manual eval prompts |
| 34 | `plans/perf-heavy-files.md` | 51,410 | Historical / Active plan |
| 35 | `_evidence_pilot/20260924_1908_font_search/FONT_INVENTORY_FULL.md` | 50,858 | Frozen pilot baseline / scratch |
| 36 | `plans/paragraph-reflow.md` | 50,666 | Historical / Active plan |
| 37 | `docs/history/TODOS-archive.md` | 49,545 | Historical record |
| 38 | `docs/history/reports/F1-Native-PDF-Object-Manipulation-Report.md` | 48,579 | Historical record |
| 39 | `plans/archive/cad-owner-decisions-astra-advice.md` | 48,457 | Historical plan (archived) |
| 40 | `plans/archive/task13-cad-binding-unlock.md` | 45,601 | Historical plan (archived) |
| 41 | `plans/archive/task15-p4b2-exact-painter-geometry-spike.md` | 43,420 | Historical plan (archived) |
| 42 | `plans/archive/test-suite-never-hangs.md` | 42,042 | Historical plan (archived) |
| 43 | `plans/b7-class-design-xhigh.md` | 40,769 | Historical / Active plan |
| 44 | `docs/history/harness-creation.md` | 39,646 | Historical record |
| 45 | `plans/b6-commit-design-astra.md` | 38,142 | Historical / Active plan |
| 46 | `docs/history/reports/0607-implementation-notes.md` | 37,728 | Historical record |
| 47 | `plans/b7-gs-lw-lc.md` | 34,572 | Historical / Active plan |
| 48 | `plans/performance-handoff-2026-11-07.md` | 34,560 | Historical / Active plan |
| 49 | `plans/archive/task13-p3c-preview-postprepare-latency.md` | 34,095 | Historical plan (archived) |
| 50 | `plans/archive/milestone-1-ci-quality-debt.md` | 33,245 | Historical plan (archived) |
| 51 | `plans/v12-quarantine-triage.md` | 33,099 | Historical / Active plan |
| 52 | `plans/archive/2026-07-02-to-update-test-plan-acceptance-criteria.md` | 32,482 | Historical plan (archived) |
| 53 | `plans/archive/task13-p3a-replay-index-spike.md` | 32,447 | Historical plan (archived) |
| 54 | `plans/b7-design-astra.md` | 31,072 | Historical / Active plan |
| 55 | `plans/ocr-layer-survives-undo-design-astra.md` | 29,534 | Historical / Active plan |
| 56 | `docs/history/reports/分析文字編輯為何成功.md` | 28,134 | Historical record |
| 57 | `plans/archive/b1-delete-app-image-invocation-removal.md` | 27,830 | Historical plan (archived) |
| 58 | `plans/archive/milestone-2-bugs-security.md` | 27,223 | Historical plan (archived) |
| 59 | `plans/archive/xfail-skip-retirement.md` | 26,013 | Historical plan (archived) |
| 60 | `plans/archive/2026-07-14-acrobat-parity-text-commit-engine.md` | 24,901 | Historical plan (archived) |
| 61 | `plans/archive/task14-type0-augmentation-census.md` | 24,876 | Historical plan (archived) |
| 62 | `plans/b7-review-r2.md` | 24,555 | Historical / Active plan |
| 63 | `plans/cad-m0-h23-review.md` | 24,469 | Historical / Active plan |
| 64 | `plans/codex-parity-harness.md` | 24,325 | Historical / Active plan |
| 65 | `plans/archive/r5-01-fileless-print.md` | 24,122 | Historical plan (archived) |
| 66 | `plans/text-run-deletion.md` | 23,619 | Historical / Active plan |
| 67 | `plans/b7-review-r1.md` | 21,191 | Historical / Active plan |
| 68 | `plans/b7-integration-design-astra.md` | 19,673 | Historical / Active plan |
| 69 | `docs/history/reports/Glyph-Jump-Elimination-v2-implementation-notes.md` | 19,076 | Historical record |
| 70 | `plans/archive/p4-b-deep-dahl.md` | 18,412 | Historical plan (archived) |
| 71 | `plans/paragraph-grouping-reflow-review-r2.md` | 17,112 | Historical / Active plan |
| 72 | `plans/cad-d1-codex-review-r1.md` | 16,453 | Historical / Active plan |
| 73 | `docs/history/reports/IMPLEMENTATION_REPORT_SURYA_OCR.md` | 15,560 | Historical record |
| 74 | `plans/cad-a6-text-offload-design.md` | 14,949 | Historical / Active plan |
| 75 | `plans/archive/sfnt-directory.md` | 14,691 | Historical plan (archived) |
| 76 | `plans/retire-legacy-engine-option.md` | 14,637 | Historical / Active plan |
| 77 | `docs/history/reports/2026-08-29-p3d-manual-smoke-attempt.md` | 14,198 | Historical record |
| 78 | `plans/archive/2026-09-01-p4b1-final-review-verdict.md` | 13,694 | Historical plan (archived) |
| 79 | `plans/worker-lifetime-quit-gate.md` | 13,633 | Historical / Active plan |
| 80 | `plans/archive/task13-p3b-replay-reuse.md` | 13,630 | Historical plan (archived) |
| 81 | `plans/archive/handoff-1103-new-conversation.md` | 13,540 | Historical plan (archived) |
| 82 | `docs/experiments/opencode-parity/RUNS.md` | 13,385 | Historical experiment log |
| 83 | `plans/archive/2026-09-01-p4b-pro-review-fix-round-3.md` | 13,057 | Historical plan (archived) |
| 84 | `plans/b5-fill-topology-clipped-design.md` | 12,999 | Historical / Active plan |
| 85 | `plans/perf-pass-2026-11-04.md` | 12,251 | Historical / Active plan |
| 86 | `plans/cad-b4-log.md` | 12,130 | Historical / Active plan |
| 87 | `plans/b7-review-r5.md` | 11,958 | Historical / Active plan |
| 88 | `plans/archive/2026-07-16-m3-render-offload.md` | 11,763 | Historical plan (archived) |
| 89 | `docs/history/reports/2026-06-12-audit-remediation-report.md` | 11,739 | Historical record |
| 90 | `plans/render-optimization-decision.md` | 11,594 | Historical / Active plan |
| 91 | `plans/harness-audit-2026-11-11.md` | 11,562 | Historical / Active plan |
| 92 | `plans/archive/cad-owner-decisions-for-astra.md` | 11,551 | Historical plan (archived) |
| 93 | `plans/archive/2026-07-12-m2-review-handoff-v2.md` | 11,491 | Historical plan (archived) |
| 94 | `plans/2026-08-04-task11-completion.md` | 10,668 | Historical / Active plan |
| 95 | `plans/paragraph-grouping-reflow-review-r3.md` | 10,528 | Historical / Active plan |
| 96 | `plans/b7-integration-gaps.md` | 10,454 | Historical / Active plan |
| 97 | `evals/scorecard.md` | 10,413 | Convertible manual eval prompts |
| 98 | `plans/true-text-f30-click-activation.md` | 10,399 | Historical / Active plan |
| 99 | `plans/simplify-leftovers.md` | 9,978 | Historical / Active plan |
| 100 | `plans/archive/run-suite-job-object.md` | 9,920 | Historical plan (archived) |
| 101 | `plans/2026-09-22-claude-code-true-text-implementation.md` | 9,863 | Historical / Active plan |
| 102 | `plans/b7-review-r3.md` | 9,431 | Historical / Active plan |
| 103 | `plans/b7-review-r4.md` | 9,410 | Historical / Active plan |
| 104 | `docs/experiments/2026-09-21-three-cad-font-edits.md` | 9,274 | Historical experiment log |
| 105 | `plans/archive/task13-p3d-interpretation-reuse.md` | 8,915 | Historical plan (archived) |
| 106 | `docs/history/reports/2026-05-27-goal&9-ACs.md` | 8,846 | Historical record |
| 107 | `plans/archive/2026-07-10-m2-review-handoff.md` | 8,834 | Historical plan (archived) |
| 108 | `plans/watermark-process-route.md` | 8,805 | Historical / Active plan |
| 109 | `docs/history/reports/2026-09-22-true-text-font-fidelity-conversation-export.md` | 8,767 | Historical record |
| 110 | `docs/history/reports/REVIEW_REPORT_SURYA_OCR.md` | 8,752 | Historical record |
| 111 | `plans/security-merge-level1.md` | 8,555 | Historical / Active plan |
| 112 | `docs/history/reports/GUI_test_report_round2.md` | 8,517 | Historical record |
| 113 | `plans/archive/task13-rotated-page-text-edit-geometry.md` | 8,437 | Historical plan (archived) |
| 114 | `plans/cad-d12-card.md` | 8,419 | Historical / Active plan |
| 115 | `plans/PLAN1-讓astra先跑通一次後規劃.md` | 8,346 | Historical / Active plan |
| 116 | `docs/history/# Milestone 1 Closeout — CI & Quality De.md` | 8,341 | Historical record |
| 117 | `docs/history/reports/2026-06-13-modifications-phases-1-4-implementation-report.md` | 8,269 | Historical record |
| 118 | `docs/experiments/2026-09-21-hvac-font-edits.md` | 8,261 | Historical experiment log |
| 119 | `plans/to-update-sweep.md` | 8,073 | Historical / Active plan |
| 120 | `_evidence_pilot/20260924_2005_cross_batch/CLAUDE_CODE_READ_ME.md` | 8,004 | Frozen pilot baseline / scratch |
| 121 | `plans/archive/2026-09-01-p4b-pro-review-fix-round-2.md` | 7,888 | Historical plan (archived) |
| 122 | `docs/history/reports/issues-04021826.md` | 7,851 | Historical record |
| 123 | `plans/archive/task13-simple-font-capability-revalidation.md` | 7,788 | Historical plan (archived) |
| 124 | `plans/m3-ui-defaults-followup.md` | 7,614 | Historical / Active plan |
| 125 | `plans/b7-progress.md` | 7,586 | Historical / Active plan |
| 126 | `docs/history/reports/session_report_20260401.md` | 7,236 | Historical record |
| 127 | `plans/paragraph-grouping-reflow-review-r16.md` | 7,165 | Historical / Active plan |
| 128 | `plans/archive/2026-07-17-m3-manual-round2-defects.md` | 7,125 | Historical plan (archived) |
| 129 | `plans/owner-decisions-1124.md` | 7,109 | Historical / Active plan |
| 130 | `plans/paragraph-grouping-reflow-review-r14.md` | 7,090 | Historical / Active plan |
| 131 | `plans/paragraph-grouping-reflow-review-r17.md` | 7,041 | Historical / Active plan |
| 132 | `plans/paragraph-grouping-reflow-review-r15.md` | 6,923 | Historical / Active plan |
| 133 | `plans/paragraph-grouping-reflow-review-r13.md` | 6,880 | Historical / Active plan |
| 134 | `plans/fable-cap-and-codex-port.md` | 6,690 | Historical / Active plan |
| 135 | `plans/session-handoff-1123.md` | 6,680 | Historical / Active plan |
| 136 | `plans/vector-delete-ui.md` | 6,621 | Historical / Active plan |
| 137 | `plans/paragraph-grouping-reflow-review-r8.md` | 6,536 | Historical / Active plan |
| 138 | `plans/cad-image-scan-manual-analysis.md` | 6,518 | Historical / Active plan |
| 139 | `plans/security-patch-integration.md` | 6,345 | Historical / Active plan |
| 140 | `plans/paragraph-grouping-reflow-review-r7.md` | 6,053 | Historical / Active plan |
| 141 | `plans/paragraph-grouping-reflow-review-r12.md` | 6,045 | Historical / Active plan |
| 142 | `_evidence_pilot/20260924_1941_font_pilots/METHODS_AND_EVIDENCE_PLAN.md` | 5,653 | Frozen pilot baseline / scratch |
| 143 | `plans/opencode-parity-harness.md` | 5,616 | Historical / Active plan |
| 144 | `plans/grok-briefs/brief-v2-pilot.md` | 5,595 | Restates code / Historical brief (delete) |
| 145 | `plans/b2-provisional-decisions-31.md` | 5,551 | Historical / Active plan |
| 146 | `plans/paragraph-grouping-reflow-review-r9.md` | 5,504 | Historical / Active plan |
| 147 | `plans/archive/2026-09-01-p4b-pro-review-fix-round-4.md` | 5,385 | Historical plan (archived) |
| 148 | `plans/inline-image-boundary.md` | 5,373 | Historical / Active plan |
| 149 | `plans/paragraph-grouping-reflow-review-r10.md` | 5,313 | Historical / Active plan |
| 150 | `_evidence_pilot/20260924_2005_cross_batch/CROSS_BATCH_SUMMARY.md` | 5,162 | Frozen pilot baseline / scratch |
| 151 | `plans/cad-d1-codex-review-brief.md` | 5,130 | Historical / Active plan |
| 152 | `docs/experiments/opencode-parity/runs/010-T1-replicates-and-screening.md` | 5,040 | Historical experiment log |
| 153 | `plans/paragraph-grouping-reflow-review-r11.md` | 5,030 | Historical / Active plan |
| 154 | `plans/vector-delete-ui-decisions.md` | 4,953 | Historical / Active plan |
| 155 | `docs/history/reports/2026-05-19-glyph-jump-elimination-report.md` | 4,933 | Historical record |
| 156 | `docs/benchmark-reports/2026-08-11-tier1-gui-shootout/REPORT.md` | 4,864 | Historical record |
| 157 | `plans/paragraph-grouping-reflow-review-r6.md` | 4,853 | Historical / Active plan |
| 158 | `plans/paragraph-grouping-reflow-review-r5.md` | 4,725 | Historical / Active plan |
| 159 | `plans/archive/2026-07-16-m3-continuous-centering.md` | 4,671 | Historical plan (archived) |
| 160 | `plans/report-1124-0700.md` | 4,622 | Historical / Active plan |
| 161 | `plans/paragraph-grouping-reflow-review-r4.md` | 4,484 | Historical / Active plan |
| 162 | `_evidence_pilot/20260924_1612/METHODS_AND_EVIDENCE_PLAN.md` | 4,366 | Frozen pilot baseline / scratch |
| 163 | `plans/archive/2026-09-06-astra-interrogate.md` | 4,005 | Historical plan (archived) |
| 164 | `_evidence_pilot/20260924_1453/METHODS_AND_EVIDENCE_PLAN.md` | 3,989 | Frozen pilot baseline / scratch |
| 165 | `plans/archive/2026-07-16-m3-tab-detach.md` | 3,951 | Historical plan (archived) |
| 166 | `_evidence_pilot/20260924_1612/FONT_INVENTORY.md` | 3,862 | Frozen pilot baseline / scratch |
| 167 | `docs/history/reports/2026-05-20-TRANSPARENT_EDITBOX_REPORT.md` | 3,734 | Historical record |
| 168 | `plans/archive/2026-08-31-task15-verify-fixes-and-hscale-admission.md` | 3,729 | Historical plan (archived) |
| 169 | `docs/history/reports/2026-04-02-move-text-request-implementation.md` | 3,703 | Historical record |
| 170 | `docs/history/reports/Phase-2-text-editting-report/04-24-gui-comparison-findings.md` | 3,604 | Historical record |
| 171 | `plans/archive/milestone-3-user-facing-features.md` | 3,538 | Historical plan (archived) |
| 172 | `docs/history/reports/Middle-Click-Auto-Pan(GPT-5-4).md` | 3,532 | Historical record |
| 173 | `_evidence_pilot/20260924_1431/METHODS_AND_EVIDENCE_PLAN.md` | 3,451 | Frozen pilot baseline / scratch |
| 174 | `plans/archive/2026-07-16-m3-notes-bookmarks.md` | 3,431 | Historical plan (archived) |
| 175 | `docs/history/reports/Phase-2-text-editting-report/04-24-manual-text-editing-problems.md` | 3,385 | Historical record |
| 176 | `plans/archive/cad-owner-decisions-opus-check.md` | 3,363 | Historical plan (archived) |
| 177 | `plans/archive/2026-09-22-project-text-fidelity-skill.md` | 3,346 | Historical plan (archived) |
| 178 | `docs/history/reports/0526-to-Updates.md` | 3,316 | Historical record |
| 179 | `artifacts/security/2026-10-23-cve-triage/README.md` | 3,280 | Historical record |
| 180 | `_evidence_pilot/20260924_1959_ui_flow/METHODS_AND_EVIDENCE_PLAN.md` | 2,828 | Frozen pilot baseline / scratch |
| 181 | `plans/archive/2026-09-21-cad-font-experiment.md` | 2,702 | Historical plan (archived) |
| 182 | `docs/experiments/opencode-parity/PROTOCOL.md` | 2,638 | Historical experiment log |
| 183 | `plans/b7-clipped-design-draft.md` | 2,606 | Historical / Active plan |
| 184 | `plans/archive/2026-10-22-dependency-history-security-audit.md` | 2,600 | Historical plan (archived) |
| 185 | `docs/experiments/opencode-parity/runs/009-T1-replicates.md` | 2,578 | Historical experiment log |
| 186 | `docs/experiments/opencode-parity/runs/012-H2-probe-GLM-and-backlog.md` | 2,550 | Historical experiment log |
| 187 | `docs/experiments/opencode-parity/runs/013-T1-replicates-r5-r6-and-cohere-T3-L2-r2.md` | 2,521 | Historical experiment log |
| 188 | `plans/vector-delete-ui-verification-r1.md` | 2,496 | Historical / Active plan |
| 189 | `plans/b7-gs-lw-lc-decisions.md` | 2,360 | Historical / Active plan |
| 190 | `plans/vector-delete-ui-acceptance.md` | 2,350 | Historical / Active plan |
| 191 | `plans/vector-delete-ui-review-r1.md` | 2,349 | Historical / Active plan |
| 192 | `plans/archive/claude-api-tool.md` | 2,279 | Historical plan (archived) |
| 193 | `docs/experiments/opencode-parity/runs/008-H0-arm-and-T2-L2.md` | 2,241 | Historical experiment log |
| 194 | `docs/history/reports/2026-05-28-findings-1-7-functional-implementation-report.md` | 2,196 | Historical record |
| 195 | `plans/archive/2026-09-22-real-corpus-type0-acceptance-tests.md` | 2,159 | Historical plan (archived) |
| 196 | `docs/experiments/opencode-parity/runs/002-nemotron-T1-L1.md` | 2,143 | Historical experiment log |
| 197 | `plans/archive/2026-10-23-cve-candidate-triage.md` | 2,020 | Historical plan (archived) |
| 198 | `plans/archive/2026-09-21-hvac-font-experiment.md` | 1,893 | Historical plan (archived) |
| 199 | `_evidence_pilot/20260924_1959_ui_flow/UI_ENTRY.md` | 1,871 | Frozen pilot baseline / scratch |
| 200 | `_evidence_pilot/20260924_1941_font_pilots/FONT_CASE_MAP.md` | 1,648 | Frozen pilot baseline / scratch |
| 201 | `docs/experiments/opencode-parity/runs/011-cohere-T3-H2.md` | 1,578 | Historical experiment log |
| 202 | `docs/history/reports/0613-modifications.md` | 1,559 | Historical record |
| 203 | `docs/experiments/opencode-parity/runs/001-cohere-T1-L1.md` | 1,543 | Historical experiment log |
| 204 | `docs/experiments/opencode-parity/runs/007-nemotron-T3-L1.md` | 1,492 | Historical experiment log |
| 205 | `_evidence_pilot/20260924_1431/INVENTORY.md` | 1,441 | Frozen pilot baseline / scratch |
| 206 | `docs/experiments/opencode-parity/HARNESS.md` | 1,423 | Historical experiment log |
| 207 | `_evidence_pilot/20260924_1453/INVENTORY.md` | 1,388 | Frozen pilot baseline / scratch |
| 208 | `_evidence_pilot/20260924_1612/README.md` | 1,374 | Frozen pilot baseline / scratch |
| 209 | `docs/experiments/opencode-parity/README.md` | 1,276 | Historical experiment log |
| 210 | `docs/experiments/opencode-parity/runs/006-cohere-T3-L1.md` | 1,179 | Historical experiment log |
| 211 | `_evidence_pilot/20260924_1908_font_search/README.md` | 1,125 | Frozen pilot baseline / scratch |
| 212 | `_evidence_pilot/20260924_1431/README_CLAUDE_CODE_HANDOFF.md` | 1,112 | Frozen pilot baseline / scratch |
| 213 | `docs/experiments/opencode-parity/runs/003-cohere-T2-L1-truncated.md` | 1,079 | Historical experiment log |
| 214 | `docs/experiments/opencode-parity/runs/004-cohere-T2-L1.md` | 1,055 | Historical experiment log |
| 215 | `docs/experiments/opencode-parity/runs/005-nemotron-T2-L1.md` | 862 | Historical experiment log |
| 216 | `_evidence_pilot/20260924_1941_font_pilots/README.md` | 856 | Frozen pilot baseline / scratch |
| 217 | `_evidence_pilot/20260924_1453/README.md` | 839 | Frozen pilot baseline / scratch |
| 218 | `_evidence_pilot/20260924_1453/case-10-deepen/suggested_product_layer_changes.md` | 739 | Frozen pilot baseline / scratch |
| 219 | `_evidence_pilot/20260924_1453/case-8/suggested_product_layer_changes.md` | 688 | Frozen pilot baseline / scratch |
| 220 | `plans/archive/2026-07-02-setup-optimization-baseline.md` | 688 | Historical plan (archived) |
| 221 | `_evidence_pilot/20260924_1453/case-2/suggested_product_layer_changes.md` | 672 | Frozen pilot baseline / scratch |
| 222 | `_evidence_pilot/20260924_1612/case-ecc-1/suggested_product_layer_changes.md` | 662 | Frozen pilot baseline / scratch |
| 223 | `_evidence_pilot/20260924_1612/case-ecc-3/suggested_product_layer_changes.md` | 654 | Frozen pilot baseline / scratch |
| 224 | `_evidence_pilot/20260924_1612/case-ecc-2/suggested_product_layer_changes.md` | 652 | Frozen pilot baseline / scratch |
| 225 | `_evidence_pilot/20260924_1612/case-ecc-1/suggested_regression_tests.md` | 592 | Frozen pilot baseline / scratch |
| 226 | `_evidence_pilot/20260924_1453/case-10-deepen/suggested_regression_tests.md` | 585 | Frozen pilot baseline / scratch |
| 227 | `_evidence_pilot/20260924_1612/case-ecc-3/suggested_regression_tests.md` | 585 | Frozen pilot baseline / scratch |
| 228 | `_evidence_pilot/20260924_1612/case-ecc-2/suggested_regression_tests.md` | 582 | Frozen pilot baseline / scratch |
| 229 | `_evidence_pilot/20260924_1453/case-8/suggested_regression_tests.md` | 581 | Frozen pilot baseline / scratch |
| 230 | `_evidence_pilot/20260924_1941_font_pilots/case-cand-hvac-kai-cover/suggested_regression_tests.md` | 576 | Frozen pilot baseline / scratch |
| 231 | `_evidence_pilot/20260924_1941_font_pilots/case-cand-ecc-jhenghei-seq0/suggested_regression_tests.md` | 575 | Frozen pilot baseline / scratch |
| 232 | `_evidence_pilot/20260924_1941_font_pilots/case-cand-hvac-yahei-bold/suggested_regression_tests.md` | 575 | Frozen pilot baseline / scratch |
| 233 | `_evidence_pilot/20260924_1431/case-1/suggested_product_layer_changes.md` | 572 | Frozen pilot baseline / scratch |
| 234 | `_evidence_pilot/20260924_1431/case-7/suggested_product_layer_changes.md` | 570 | Frozen pilot baseline / scratch |
| 235 | `_evidence_pilot/20260924_1941_font_pilots/case-cand-hvac-trebuchet-m5/suggested_regression_tests.md` | 569 | Frozen pilot baseline / scratch |
| 236 | `_evidence_pilot/20260924_1453/case-2/suggested_regression_tests.md` | 564 | Frozen pilot baseline / scratch |
| 237 | `_evidence_pilot/20260924_1431/case-10/suggested_product_layer_changes.md` | 559 | Frozen pilot baseline / scratch |
| 238 | `_evidence_pilot/20260924_1941_font_pilots/case-cand-hvac-simsun-2f/suggested_regression_tests.md` | 557 | Frozen pilot baseline / scratch |
| 239 | `_evidence_pilot/20260924_1959_ui_flow/case-7/notes.md` | 548 | Frozen pilot baseline / scratch |
| 240 | `_evidence_pilot/20260924_1959_ui_flow/case-ecc-1/notes.md` | 529 | Frozen pilot baseline / scratch |
| 241 | `_evidence_pilot/20260924_1959_ui_flow/case-1/notes.md` | 525 | Frozen pilot baseline / scratch |
| 242 | `_evidence_pilot/20260924_1959_ui_flow/case-10/notes.md` | 525 | Frozen pilot baseline / scratch |
| 243 | `_evidence_pilot/20260924_1941_font_pilots/case-cand-hvac-kai-cover/suggested_product_layer_changes.md` | 486 | Frozen pilot baseline / scratch |
| 244 | `_evidence_pilot/20260924_1941_font_pilots/case-cand-ecc-jhenghei-seq0/suggested_product_layer_changes.md` | 485 | Frozen pilot baseline / scratch |
| 245 | `_evidence_pilot/20260924_1941_font_pilots/case-cand-hvac-yahei-bold/suggested_product_layer_changes.md` | 485 | Frozen pilot baseline / scratch |
| 246 | `_evidence_pilot/20260924_1431/case-1/suggested_regression_tests.md` | 483 | Frozen pilot baseline / scratch |
| 247 | `_evidence_pilot/20260924_1431/case-7/suggested_regression_tests.md` | 482 | Frozen pilot baseline / scratch |
| 248 | `_evidence_pilot/20260924_1941_font_pilots/case-cand-hvac-trebuchet-m5/suggested_product_layer_changes.md` | 478 | Frozen pilot baseline / scratch |
| 249 | `_evidence_pilot/20260924_1431/case-10/suggested_regression_tests.md` | 476 | Frozen pilot baseline / scratch |
| 250 | `_evidence_pilot/20260924_1941_font_pilots/case-cand-hvac-simsun-2f/suggested_product_layer_changes.md` | 467 | Frozen pilot baseline / scratch |
| 251 | `_evidence_pilot/20260924_1959_ui_flow/README.md` | 464 | Frozen pilot baseline / scratch |
| 252 | `_evidence_pilot/20260924_1941_font_pilots/case-cand-ecc-jhenghei-seq0/unproven_limits.md` | 317 | Frozen pilot baseline / scratch |
| 253 | `_evidence_pilot/20260924_1941_font_pilots/case-cand-hvac-kai-cover/unproven_limits.md` | 317 | Frozen pilot baseline / scratch |
| 254 | `_evidence_pilot/20260924_1941_font_pilots/case-cand-hvac-simsun-2f/unproven_limits.md` | 317 | Frozen pilot baseline / scratch |
| 255 | `_evidence_pilot/20260924_1941_font_pilots/case-cand-hvac-trebuchet-m5/unproven_limits.md` | 317 | Frozen pilot baseline / scratch |
| 256 | `_evidence_pilot/20260924_1941_font_pilots/case-cand-hvac-yahei-bold/unproven_limits.md` | 317 | Frozen pilot baseline / scratch |
| 257 | `_evidence_pilot/20260924_1453/case-10-deepen/unproven_limits.md` | 303 | Frozen pilot baseline / scratch |
| 258 | `_evidence_pilot/20260924_1453/case-2/unproven_limits.md` | 303 | Frozen pilot baseline / scratch |
| 259 | `_evidence_pilot/20260924_1453/case-8/unproven_limits.md` | 303 | Frozen pilot baseline / scratch |
| 260 | `_evidence_pilot/20260924_1612/case-ecc-1/unproven_limits.md` | 303 | Frozen pilot baseline / scratch |
| 261 | `_evidence_pilot/20260924_1612/case-ecc-2/unproven_limits.md` | 303 | Frozen pilot baseline / scratch |
| 262 | `_evidence_pilot/20260924_1612/case-ecc-3/unproven_limits.md` | 303 | Frozen pilot baseline / scratch |
| 263 | `_evidence_pilot/20260924_1431/case-1/unproven_limits.md` | 216 | Frozen pilot baseline / scratch |
| 264 | `_evidence_pilot/20260924_1431/case-10/unproven_limits.md` | 216 | Frozen pilot baseline / scratch |
| 265 | `_evidence_pilot/20260924_1431/case-7/unproven_limits.md` | 216 | Frozen pilot baseline / scratch |

**Master Total:** 331 files | 11,542,121 bytes
