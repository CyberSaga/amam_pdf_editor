"""Where the rules read their sources from: the working tree or a commit."""
from __future__ import annotations

import subprocess
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
PRODUCT = ("model/", "view/", "controller/", "utils/", "src/", "main.py")


def tree_sources(prefixes: tuple[str, ...] = PRODUCT, root: Path = REPO) -> dict[str, str]:
    """Tracked and new (not ignored) Python files below ``prefixes``, by repo-relative POSIX path."""
    listed = _git(root, "ls-files", "-z", "--cached", "--others", "--exclude-standard", "--", "*.py")
    return {
        name: (root / name).read_text(encoding="utf-8-sig")
        for name in sorted(set(listed.split("\0")))
        if name.startswith(prefixes) and (root / name).is_file()
    }


def commit_sources(commit: str, prefixes: tuple[str, ...] = PRODUCT, root: Path = REPO) -> dict[str, str]:
    """The same files as they were at ``commit``."""
    names = [n for n in _git(root, "ls-tree", "-r", "-z", "--name-only", commit).split("\0") if n.endswith(".py")]
    names = [n for n in names if n.startswith(prefixes)]
    request = "".join(f"{commit}:{name}\n" for name in names).encode()
    out = subprocess.run(["git", "cat-file", "--batch"], cwd=root, input=request, capture_output=True, check=True).stdout
    sources, at = {}, 0
    for name in names:
        end = out.index(b"\n", at)
        size = int(out[at:end].split()[-1])
        sources[name] = out[end + 1 : end + 1 + size].decode("utf-8-sig")
        at = end + 1 + size + 1
    return sources


def _git(root: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=root, capture_output=True, check=True).stdout.decode("utf-8")
