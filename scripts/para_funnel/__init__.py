"""U5 v2: the real A2 engine on real files - grouping differential and preview-to-reopen funnel.

``scripts/layout_census`` measured the rules of revision 17a with its own prototype.  This package calls the product:
the flag-on page index, the preview renderer, ``EditTextCommand``, undo, redo and ``save_as``.  Its verdicts come from
its own checks (``checks.py``), never from the engine's ``verify``.
"""
