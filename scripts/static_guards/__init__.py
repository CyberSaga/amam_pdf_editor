"""Static guards distilled from docs/PITFALLS.md (lane U5): each turns one recurring defect class into an AST rule.

The rules take ``{path: source}`` so the same code judges today's tree, a planted example and an old commit
(``python -m scripts.static_guards --at <commit>``).
"""
