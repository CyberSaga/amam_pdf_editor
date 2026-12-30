"""Drift guard for the OpenCode harness (opencode.json, OPENCODE.md, scripts/opencode/).

Pure file checks: stdlib + pytest only, no project imports, no OpenCode process.
The permission decision table is an offline copy of OpenCode's documented matcher:
`*` is any characters, `?` is one character, a shell pattern ending in ` *` also
matches the command with that trailing argument omitted, and the last matching rule wins.
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
CONFIG = REPO / "opencode.json"
RULEBOOK = REPO / "OPENCODE.md"
ACCEPT = REPO / "scripts" / "opencode" / "accept.py"
README = REPO / "scripts" / "opencode" / "README.md"

RULEBOOK_MAX_BYTES = 20 * 1024
GENERIC_GUARD_ENV = "GENERIC_GUARD_FILE"
PLACEHOLDER_WORDS = re.compile(r"\b(TODO|FIXME|TBD)\b")
MACHINE_PATH_PATTERNS = (
    re.compile(r"[A-Za-z]:\\+Users\\+[^\\\s\"']+"),
    re.compile("/" + "home" + r"/[^/\s\"']+/"),
    re.compile(r"\b[A-Za-z]:[\\/]"),
)

# Paths the rulebook tells the agent to open. Each must exist in the checkout.
REFERENCED = (
    "OPENCODE.md",
    "opencode.json",
    "scripts/opencode/accept.py",
    "scripts/opencode/README.md",
    "scripts/run_suite.py",
    "scripts/verify_supervise.py",
    "scripts/build_pitfalls_index.py",
    "scripts/hooks/pre_commit_device_guard.py",
    ".agents/skills/pdf-text-fidelity/SKILL.md",
    ".codegraph/query.py",
    ".codegraph/indexer.py",
    "docs/PITFALLS_INDEX.md",
    "docs/PITFALLS.md",
    "docs/ARCHITECTURE.md",
    "docs/experiments/opencode-parity/BRIEFING.md",
    "TODOS.md",
)

# (command, expected effect). Allowed means no deny rule wins; the base policy allows the rest.
DECISIONS = (
    ("echo ok", "allow"),
    ("git status", "allow"),
    ("git diff --stat", "allow"),
    ("pytest --version", "deny"),
    ("py.test -q", "deny"),
    ("python -m pytest --version", "deny"),
    ("python -m pytest -q", "deny"),
    ("python -m pytest .", "deny"),
    ("python -m pytest . -q", "deny"),
    ("python -m pytest test_scripts", "deny"),
    ("python -m pytest test_scripts/", "deny"),
    ("python -m pytest test_scripts/ -q", "deny"),
    ("python -m pytest -q test_scripts", "deny"),
    ("python -m pytest test_scripts\\", "deny"),
    ("python3 -m pytest test_scripts/test_foo.py -q --tb=short", "allow"),
    ("python -m pytest -q --tb=short test_scripts/test_foo.py", "allow"),
    (".venv/bin/python -m pytest test_scripts/test_foo.py -q", "allow"),
    (r".venv\Scripts\python.exe -m pytest test_scripts\test_foo.py -q", "allow"),
    ("python -m pytest test_scripts/test_foo.py test_scripts/test_bar.py", "allow"),
    ("python scripts/run_suite.py", "deny"),
    (r"python scripts\run_suite.py --lane pure", "deny"),
    ("ruff format .", "deny"),
    ("python -m ruff format --check .", "allow"),
    ("python -m ruff format --diff model/pdf_model.py", "allow"),
    ("ruff check .", "allow"),
    ("git commit -m x", "deny"),
    ("git push origin main", "deny"),
    ("git reset --hard HEAD", "deny"),
    ("git reset --soft HEAD", "allow"),
    ("taskkill /F /IM python.exe", "deny"),
    ("pkill -f pytest", "deny"),
    ("killall python", "deny"),
    ("kill 1234", "deny"),
    ("Stop-Process -Id 1", "deny"),
    ("stop-process -id 1", "deny"),
    ("echo kill 1", "allow"),
)


def _text(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _config() -> dict:
    return json.loads(_text(CONFIG))


def _forbidden_terms() -> list[re.Pattern[str]]:
    source = os.environ.get(GENERIC_GUARD_ENV)
    if not source or not Path(source).is_file():
        return []
    lines = Path(source).read_text(encoding="utf-8").splitlines()
    return [re.compile(ln.strip(), re.IGNORECASE) for ln in lines if ln.strip() and not ln.lstrip().startswith("#")]


def shell_matches(pattern: str, command: str) -> bool:
    """OpenCode shell match: whole value, `*` any span, `?` one char, trailing ` *` optional."""
    def glob(pat: str, text: str) -> bool:
        parts: list[str] = []
        for char in pat:
            if char == "*":
                parts.append(".*")
            elif char == "?":
                parts.append(".")
            else:
                parts.append(re.escape(char))
        return re.fullmatch("".join(parts), text) is not None

    if glob(pattern, command):
        return True
    return pattern.endswith(" *") and glob(pattern[:-2], command)


def decide(command: str, rules: list[dict]) -> str:
    effect = "allow"  # base policy: `{action: *, resource: *, effect: allow}`
    for rule in rules:
        if rule["action"] != "shell":
            continue
        if shell_matches(rule["resource"], command):
            effect = rule["effect"]
    return effect


def test_config_parses_and_names_the_rulebook() -> None:
    data = _config()
    assert data["instructions"] == ["OPENCODE.md"]
    assert "model" not in data
    rules = data["permissions"]
    assert rules, "opencode.json registers no permission"
    for rule in rules:
        assert set(rule) == {"action", "resource", "effect"}
        assert rule["action"] == "shell"
        assert rule["effect"] in {"allow", "deny"}
        assert rule["resource"]
    assert RULEBOOK.is_file()
    assert ACCEPT.is_file() and README.is_file()


def test_permission_table_matches_the_documented_matcher() -> None:
    rules = _config()["permissions"]
    wrong = [(cmd, want, decide(cmd, rules)) for cmd, want in DECISIONS if decide(cmd, rules) != want]
    assert not wrong, f"permission decisions differ: {wrong}"


def test_a_later_allow_overrides_an_earlier_deny() -> None:
    rules = [
        {"action": "shell", "resource": "*ruff format *", "effect": "deny"},
        {"action": "shell", "resource": "*ruff format *--check*", "effect": "allow"},
    ]
    assert decide("python -m ruff format --check .", rules) == "allow"
    assert decide("python -m ruff format .", rules) == "deny"
    # the override is the order, not the pattern: swapping them must deny the check form too
    assert decide("python -m ruff format --check .", list(reversed(rules))) == "deny"


def test_rulebook_size_and_no_placeholder() -> None:
    size = len(RULEBOOK.read_bytes())
    assert size <= RULEBOOK_MAX_BYTES, f"OPENCODE.md is {size} bytes, cap {RULEBOOK_MAX_BYTES}"
    text = _text(RULEBOOK)
    assert not PLACEHOLDER_WORDS.search(text), "OPENCODE.md carries a placeholder word"
    assert "OPENCODE.md" in text
    assert "AGENTS.md" in text
    for marker in ("<<<<<<<", ">>>>>>>"):
        assert marker not in text


def test_referenced_paths_exist() -> None:
    missing = [rel for rel in REFERENCED if not (REPO / rel).exists()]
    assert not missing, f"harness names missing paths: {missing}"
    rulebook = _text(RULEBOOK)
    for rel in (
        "scripts/opencode/accept.py",
        "scripts/run_suite.py",
        ".agents/skills/pdf-text-fidelity/SKILL.md",
        "docs/PITFALLS_INDEX.md",
    ):
        assert rel in rulebook, f"OPENCODE.md no longer names {rel}"


def test_no_machine_specific_paths() -> None:
    for path in (CONFIG, RULEBOOK, ACCEPT, README):
        text = _text(path)
        for pattern in MACHINE_PATH_PATTERNS[:2]:
            match = pattern.search(text)
            assert match is None, f"{path.name}: machine path {match.group(0)!r}"


def test_harness_stays_generic() -> None:
    terms = _forbidden_terms()
    if not terms:
        pytest.skip(f"{GENERIC_GUARD_ENV} not set")
    for path in (CONFIG, RULEBOOK, README):
        text = _text(path)
        for pattern in terms:
            match = pattern.search(text)
            assert match is None, f"{path.name} names a guarded term: {match.group(0)!r}"


def test_generic_guard_flags_a_listed_term(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    guard = tmp_path / "terms.txt"
    guard.write_text("# comment\n\nsecret\\s+word\n", encoding="utf-8")
    monkeypatch.setenv(GENERIC_GUARD_ENV, str(guard))
    terms = _forbidden_terms()
    assert len(terms) == 1 and terms[0].search("a Secret   Word here")
    monkeypatch.delenv(GENERIC_GUARD_ENV)
    assert _forbidden_terms() == []
