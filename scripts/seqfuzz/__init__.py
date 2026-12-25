"""Stateful, model-based sequence fuzzer (U2): random interleavings of the app's document operations through the real
``main.run`` window, a reference model that says what each step may change, and delta-debugging of a failing sequence.

``ops`` and ``shrink`` and ``refmodel`` are pure (no Qt, no PyMuPDF); ``corpus``, ``observe`` and ``driver`` touch the
app.  Entry point: ``scripts/run_sequence_fuzz.py``."""
