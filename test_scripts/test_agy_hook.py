"""Tests for scripts/hooks/agy_hook.py (Antigravity lifecycle hook dispatcher)."""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "scripts" / "hooks"))

import agy_hook  # noqa: E402


def _payload(tmp_path: Path, **extra) -> dict:
    base = {
        "conversationId": "conv-test-1",
        "workspacePaths": [str(REPO)],
        "artifactDirectoryPath": str(tmp_path),
        "cwd": str(REPO),
        "modelName": "gemini-4-helium",
        "lastUserInput": "",
    }
    base.update(extra)
    return base


def test_session_start_injects_rules_and_initializes_state(tmp_path: Path):
    out = agy_hook.dispatch("SessionStart", _payload(tmp_path))
    steps = out["injectSteps"]
    assert len(steps) == 1
    assert "GEMINI.md" in steps[0]["systemMessage"]["systemMessage"]
    state = agy_hook._load_state(_payload(tmp_path))
    assert isinstance(state["started"], float)
    assert state["prompts"] == 0


def test_pre_invocation_ignores_non_zero_invocation_num(tmp_path: Path):
    p = _payload(tmp_path, invocationNum=1, lastUserInput="停下來")
    assert agy_hook.dispatch("PreInvocation", p) == {}
    assert agy_hook._load_state(p) == {}


def test_stop_latch_skips_first_prompt_arms_on_stop_denies_dispatch_and_lifts_on_slash(tmp_path: Path):
    # First prompt (brief) never arms latch even if it mentions stopping.
    p1 = _payload(tmp_path, invocationNum=0, lastUserInput="做完這一步就停")
    assert agy_hook.dispatch("PreInvocation", p1) == {}
    assert "latch" not in agy_hook._load_state(p1)

    # Separated negation on a later prompt must NOT arm latch.
    p2 = _payload(tmp_path, invocationNum=0, lastUserInput="到晨報之前不要在中途停下來")
    assert agy_hook.dispatch("PreInvocation", p2) == {}
    assert "latch" not in agy_hook._load_state(p2)

    # Explicit stop order arms latch and blocks dispatch tools.
    p3 = _payload(tmp_path, invocationNum=0, lastUserInput="先停下來")
    out3 = agy_hook.dispatch("PreInvocation", p3)
    assert "STOP LATCH" in out3["injectSteps"][0]["systemMessage"]["systemMessage"]
    deny = agy_hook.dispatch(
        "PreToolUse",
        _payload(tmp_path, toolCall={"name": "invoke_subagent", "args": {"Role": "Test"}}),
    )
    assert deny["decision"] == "deny"

    # A slash command lifts the latch.
    p4 = _payload(tmp_path, invocationNum=0, lastUserInput="/explainer 報告目前進度")
    assert agy_hook.dispatch("PreInvocation", p4) == {}
    allow = agy_hook.dispatch(
        "PreToolUse",
        _payload(tmp_path, toolCall={"name": "invoke_subagent", "args": {"Role": "Test"}}),
    )
    assert allow == {}


def test_pre_tool_use_denies_bad_commands_and_allows_venv_pytest(tmp_path: Path):
    for bad in (
        "pytest test_scripts/test_agy_hook.py",
        ".venv\\Scripts\\python.exe -m pytest test_scripts/",
        ".venv\\Scripts\\python.exe -m ruff format .",
        "taskkill /F /IM python.exe",
    ):
        res = agy_hook.dispatch(
            "PreToolUse",
            _payload(tmp_path, toolCall={"name": "run_command", "args": {"CommandLine": bad}}),
        )
        assert res.get("decision") == "deny", f"expected deny for: {bad}"

    good = ".venv\\Scripts\\python.exe -m pytest test_scripts/test_agy_hook.py -q --tb=short"
    assert (
        agy_hook.dispatch(
            "PreToolUse",
            _payload(tmp_path, toolCall={"name": "run_command", "args": {"CommandLine": good}}),
        )
        == {}
    )


def test_stop_skips_when_continuation_active(tmp_path: Path):
    state = {"started": time.time() - 10}
    agy_hook._save_state(_payload(tmp_path), state)
    assert agy_hook.dispatch("Stop", _payload(tmp_path, continuationActive=True)) == {}


def test_mixed_eol_detection(tmp_path: Path):
    mixed = tmp_path / "mixed.py"
    mixed.write_bytes(b"a = 1\r\nb = 2\n")
    pure_crlf = tmp_path / "pure.py"
    pure_crlf.write_bytes(b"a = 1\r\nb = 2\r\n")
    hits = agy_hook._mixed_eol_files(tmp_path, ["mixed.py", "pure.py"])
    assert len(hits) == 1
    assert hits[0].startswith("mixed.py")


def test_hooks_json_is_valid_and_has_no_machine_paths():
    hooks_path = REPO / ".agents" / "hooks.json"
    data = json.loads(hooks_path.read_text(encoding="utf-8"))
    cfg = data["pdf-editor-rules"]
    assert set(cfg.keys()) == {"SessionStart", "PreInvocation", "PreToolUse", "Stop"}
    raw = hooks_path.read_text(encoding="utf-8")
    assert "Users\\" not in raw and "/home/" not in raw
