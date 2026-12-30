"""U4 PROTOTYPE: shared Form XObjects as edit targets, and connected selection.

Nothing in the product imports this package.  It shows that one mechanism, a copy-on-write fork of one form
*occurrence*, can carry both a true-text edit (F4) and a CAD vector edit (M3 / R1) without touching any other place that
paints the same form.  Decisions: ``plans/u4-decisions.md``; evidence and limits: ``plans/u4-form-cow-report.md``.

``topology``  which forms a page paints, through which chain, under which matrix and inherited state (read only)
``fork``      copy-on-write of one occurrence on a DRAFT document the caller owns
``edits``     the vector (delete, move) and text edits that produce a leaf form's new bytes
``connect``   connected / same-style selection over a ``VectorIndex`` (pure)
"""
