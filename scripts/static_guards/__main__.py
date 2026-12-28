"""``python -m scripts.static_guards [--at <commit>]``: print every finding, allowlisted or not."""
from __future__ import annotations

import argparse

from scripts.static_guards import foreign_calls, mupdf_errors
from scripts.static_guards.sources import PRODUCT, commit_sources, tree_sources


def main() -> int:
    parser = argparse.ArgumentParser(prog="python -m scripts.static_guards")
    parser.add_argument("--at", metavar="COMMIT", help="judge the product code of this commit, not the working tree")
    args = parser.parse_args()
    prefixes = (*PRODUCT, "scripts/")
    sources = commit_sources(args.at, prefixes) if args.at else tree_sources(prefixes)
    product = {path: text for path, text in sources.items() if path.startswith(PRODUCT)}
    errors = mupdf_errors.find(product)
    foreign = foreign_calls.find(sources)
    for f in errors:
        print(f"mupdf-errors   {f.path}:{f.line} {f.where}: {', '.join(f.calls)} under except {f.caught}")
    for g in foreign:
        print(f"foreign-calls  {g.path}:{g.line} {g.function}: no {' / '.join(g.missing)}")
    print(f"{len(errors)} mupdf-errors, {len(foreign)} foreign-calls in {len(sources)} files")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
