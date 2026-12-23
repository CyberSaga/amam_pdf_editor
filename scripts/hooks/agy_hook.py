#!/usr/bin/env python3
"""Antigravity (AGY) lifecycle hook dispatcher: repo hook rules in AGY's contract.

Registered in `.agents/hooks.json` as `python ../scripts/hooks/agy_hook.py <Event>`.
AGY runs hooks with cwd set to `.agents/` (the directory containing `hooks.json`),
so the repo root is resolved from this script's path rather than cwd.

Contract notes (protojson, strict camelCase):
  - All stdin/stdout JSON keys are camelCase.
  - Unknown top-level keys invalidate the response (fail-open).
  - Always exit 0 on internal errors with nothing on stdout so a broken hook
    never locks a session.
  - `PreInvocation` fires before EVERY model call in a turn; turn-level logic
    is gated on `invocationNum == 0`.
  - `Stop` checks `continuationActive` so it cannot loop indefinitely.
"""
from __future__ import annotations

import hashlib
import importlib.util
import json
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

HOOK_DIR = Path(__file__).resolve().parent
REPO_ROOT = HOOK_DIR.parents[1]
if str(HOOK_DIR) not in sys.path:
    sys.path.insert(0, str(HOOK_DIR))

import _hookkit as claude_kit  # noqa: E402
import agent_prompt_guard as guard  # noqa: E402
import codex_hook as codex  # noqa: E402
import shell_edit_guard as edit_guard  # noqa: E402
import stop_latch as latch  # noqa: E402

HOOK = "agy_hook"
DISPATCH_TOOLS = {"invoke_subagent", "schedule", "run_workflow"}
SHELL_TOOL = "run_command"
DONE_PATHSPEC = ("*.py", "TODOS.md", "docs/PITFALLS.md", "docs/PITFALLS_INDEX.md")

SESSION_POINTER = (
    "pdf_editor AGY rules active: GEMINI.md + AGENTS.md are loaded. "
    "Repo hooks (.agents/hooks.json -> scripts/hooks/agy_hook.py) enforce .venv pytest, "
    "scripts/run_suite.py for the full suite, no `ruff format`, no process kills, "
    "no in-place shell edits of git-tracked files, stop_latch on dispatch tools, "
    "and a once-per-problem Stop check for ruff and mixed line endings."
)


# --------------------------------------------------------------------------- I/O & state


def _read_payload() -> dict[str, Any] | None:
    try:
        raw = sys.stdin.buffer.read().decode("utf-8-sig")
        data = json.loads(raw) if raw.strip() else {}
    except (json.JSONDecodeError, UnicodeDecodeError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _state_path(payload: dict[str, Any]) -> Path:
    conv = str(payload.get("conversationId") or "default")
    safe = "".join(c for c in conv if c.isalnum() or c in "-_")[:64] or "default"
    artifact_dir = payload.get("artifactDirectoryPath")
    if isinstance(artifact_dir, str) and artifact_dir.strip():
        base = Path(artifact_dir) / "scratch"
    else:
        base = Path(tempfile.gettempdir()) / "pdf_editor_agy_hooks"
    return base / f".agy_hook_state_{safe}.json"


def _load_state(payload: dict[str, Any]) -> dict[str, Any]:
    path = _state_path(payload)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError, ValueError):
        return {}


def _save_state(payload: dict[str, Any], state: dict[str, Any]) -> None:
    path = _state_path(payload)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
    except OSError:
        pass


def _system_step(text: str, user_markdown: str | None = None) -> dict[str, Any]:
    body: dict[str, Any] = {"systemMessage": text}
    if user_markdown is not None:
        body["metadata"] = {"user_markdown": user_markdown}
    return {"systemMessage": body}


def _cwd(payload: dict[str, Any]) -> str:
    raw = payload.get("cwd")
    if isinstance(raw, str) and raw.strip():
        return raw
    workspaces = payload.get("workspacePaths")
    if isinstance(workspaces, list) and workspaces and isinstance(workspaces[0], str):
        return workspaces[0]
    return str(REPO_ROOT)


def _git_root(cwd: str) -> Path:
    try:
        res = subprocess.run(
            ["git", "-C", cwd, "rev-parse", "--show-toplevel"],
            capture_output=True,
            timeout=10,
        )
        if res.returncode == 0:
            top = res.stdout.decode("utf-8", "replace").strip()
            if top:
                return Path(top).resolve()
    except (OSError, subprocess.TimeoutExpired):
        pass
    return REPO_ROOT


def _mixed_eol_files(root: Path, paths: list[str]) -> list[str]:
    mixed: list[str] = []
    for rel in paths:
        p = root / rel
        if not p.is_file():
            continue
        try:
            data = p.read_bytes()
        except OSError:
            continue
        crlf = data.count(b"\r\n")
        lf_only = data.count(b"\n") - crlf
        if crlf > 0 and lf_only > 0:
            mixed.append(f"{rel} (CRLF={crlf}, LF={lf_only})")
    return mixed


def _ruff_cmd(root: Path) -> list[str] | None:
    for rel in (".venv/Scripts/ruff.exe", ".venv/bin/ruff"):
        candidate = root / rel
        if candidate.is_file():
            return [str(candidate)]
    if importlib.util.find_spec("ruff") is not None:
        return [sys.executable, "-m", "ruff"]
    return None


def _ruff_check(root: Path, py_files: list[Path]) -> str | None:
    if not py_files:
        return None
    cmd = _ruff_cmd(root)
    if cmd is None:
        return None
    try:
        res = subprocess.run(
            [*cmd, "check", "--quiet", "--force-exclude", *map(str, py_files)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
            cwd=str(root),
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if res.returncode == 1 and res.stdout.strip():
        return res.stdout.strip()[:1200]
    return None


def _session_changed_files(root: Path, since: float) -> list[str]:
    try:
        res = subprocess.run(
            ["git", "-C", str(root), "status", "--porcelain=v1", "-z", "--untracked-files=all", "--", *DONE_PATHSPEC],
            capture_output=True,
            timeout=15,
        )
    except (OSError, subprocess.TimeoutExpired):
        return []
    if res.returncode != 0:
        return []
    out = res.stdout.decode("utf-8", "replace")
    changed: list[str] = []
    skip_next = False
    for entry in out.split("\0"):
        if skip_next:
            skip_next = False
            continue
        if len(entry) < 4:
            continue
        code, rel = entry[:2], entry[3:]
        if code[0] in "RC":
            skip_next = True
        p = root / rel
        try:
            if p.is_file() and p.stat().st_mtime >= since - 1.0:
                changed.append(rel)
        except OSError:
            continue
    return sorted(changed)


# --------------------------------------------------------------------------- handlers


def handle_session_start(payload: dict[str, Any]) -> dict[str, Any]:
    state = _load_state(payload)
    state.setdefault("started", time.time())
    state.setdefault("prompts", 0)
    _save_state(payload, state)
    return {"injectSteps": [_system_step(SESSION_POINTER)]}


def handle_pre_invocation(payload: dict[str, Any]) -> dict[str, Any]:
    # AGY invokes PreInvocation before EVERY model call in a turn.
    if payload.get("invocationNum", 0) != 0:
        return {}
    prompt = str(payload.get("lastUserInput") or "").strip()
    if not prompt or claude_kit.is_harness_text(prompt):
        return {}
    state = _load_state(payload)
    state.setdefault("started", time.time())
    earlier = state.get("prompts") if isinstance(state.get("prompts"), int) else 0
    state["prompts"] = earlier + 1

    # Skill/custom slash commands lift an armed latch (same contract as Claude stop_latch).
    if claude_kit.is_slash(prompt):
        if state.pop("latch", None) is not None:
            _save_state(payload, state)
            return {}
        _save_state(payload, state)
        return {}

    matched = latch.stop_match(prompt) if earlier else None
    if matched is not None:
        state["latch"] = {
            "text": latch.instruction_text(prompt)[:400],
            "matched": matched,
            "ts": time.time(),
        }
        _save_state(payload, state)
        notice = (
            f"stop_latch：依「{matched}」判為停止指令，暫停 invoke_subagent／schedule／run_workflow。"
            "判錯時下一則非停止訊息或任何 /技能 指令即解除。"
        )
        return {
            "injectSteps": [
                _system_step(
                    f"STOP LATCH armed (matched 「{matched}」): finish the running gate in the foreground, "
                    "report, and idle. invoke_subagent, schedule, and run_workflow are denied until the "
                    "owner's next non-stop message or slash command. If the message actually asks to keep "
                    "working (a complaint or negation), say so on your first line and continue in the foreground.",
                    user_markdown=notice,
                )
            ]
        }

    state.pop("latch", None)
    _save_state(payload, state)
    return {}


def _shell_violations(command: str, cwd: str) -> list[str]:
    blocks: list[str] = []
    found = guard.violations("Bash", {"command": command}, in_subagent=True)
    if found:
        lines = [f"{guard.HOOK}: this run_command breaks repository rules (GEMINI.md / AGENTS.md):"]
        lines += [f"- {v.rule()}\n    offending: {v.snippet}" for v in found]
        blocks.append("\n".join(lines))
    fmt = codex._ruff_format_snippets(command)
    if fmt:
        blocks.append(
            "ruff format: this repo is not `ruff format`-clean and must not be reformatted; "
            "use `ruff check` (`ruff format --check` / `--diff` are fine).\n    offending: " + fmt[0]
        )
    edits = edit_guard.violations("Bash", command, cwd)
    if edits:
        lines = [f"{edit_guard.HOOK}: this command edits a git-tracked file in place:"]
        lines += [f"- {v.snippet}" for v in edits]
        lines.append(
            "Use `edit_file` (targeted edits) instead of sed/PowerShell in-place writes to preserve CRLF."
        )
        blocks.append("\n".join(lines))
    return blocks


def handle_pre_tool_use(payload: dict[str, Any]) -> dict[str, Any]:
    tool_call = payload.get("toolCall")
    if not isinstance(tool_call, dict):
        return {}
    name = str(tool_call.get("name") or "")
    args = tool_call.get("args") if isinstance(tool_call.get("args"), dict) else {}

    if name == SHELL_TOOL:
        cmd = str(args.get("CommandLine") or "")
        if not cmd:
            return {}
        blocks = _shell_violations(cmd, _cwd(payload))
        if blocks:
            return {"decision": "deny", "reason": "\n\n".join(blocks)}
        return {}

    if name in DISPATCH_TOOLS:
        state = _load_state(payload)
        armed = state.get("latch")
        if isinstance(armed, dict):
            when = armed.get("ts")
            stamp = time.strftime("%Y-%m-%d %H:%M", time.localtime(when)) if isinstance(when, (int, float)) else "earlier"
            matched = str(armed.get("matched") or "")
            return {
                "decision": "deny",
                "reason": (
                    f"STOP LATCH ({HOOK}): owner's message ({stamp}) matched 「{matched}」. "
                    f"No new {name} calls until the owner sends a non-stop message or slash command."
                ),
            }
    return {}


def handle_stop(payload: dict[str, Any]) -> dict[str, Any]:
    # Never loop on a continuation triggered by this Stop hook.
    if payload.get("continuationActive"):
        return {}
    state = _load_state(payload)
    if isinstance(state.get("latch"), dict):
        return {}
    started = state.get("started")
    if not isinstance(started, (int, float)):
        return {}
    root = _git_root(_cwd(payload))
    changed = _session_changed_files(root, float(started))
    if not changed:
        return {}

    problems: list[str] = []
    mixed = _mixed_eol_files(root, changed)
    if mixed:
        problems.append("- Mixed line endings detected (keep CRLF): " + ", ".join(mixed[:6]))
    py_files = [root / p for p in changed if p.endswith(".py") and (root / p).is_file()]
    ruff_out = _ruff_check(root, py_files)
    if ruff_out:
        problems.append(f"- ruff findings in changed .py files:\n{ruff_out}")
    if not problems:
        return {}

    digest = hashlib.sha256("\n".join(problems).encode("utf-8")).hexdigest()
    if digest == state.get("stop_gate_hash"):
        return {}
    state["stop_gate_hash"] = digest
    _save_state(payload, state)
    return {
        "decision": "continue",
        "reason": (
            f"AGY STOP CHECK ({HOOK}): issues in files changed during this session:\n"
            + "\n".join(problems)
            + "\nFix them or explain in your final reply why they do not apply."
        ),
    }


HANDLERS = {
    "SessionStart": handle_session_start,
    "PreInvocation": handle_pre_invocation,
    "PreToolUse": handle_pre_tool_use,
    "Stop": handle_stop,
}


def dispatch(event: str, payload: dict[str, Any]) -> dict[str, Any]:
    handler = HANDLERS.get(event)
    if handler is None:
        return {}
    return handler(payload)


def main(argv: list[str]) -> int:
    if not argv:
        return 0
    try:
        payload = _read_payload()
        if payload is None:
            return 0
        out = dispatch(argv[0], payload)
        if out:
            sys.stdout.write(json.dumps(out, ensure_ascii=False))
            sys.stdout.flush()
    except Exception:
        # Fail open: never lock an AGY session on an internal hook error.
        return 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
