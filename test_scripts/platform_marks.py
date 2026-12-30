"""Marks for tests that need something only one platform has.

The contained object-probe child runs on Windows only (``utils/object_probe_platform.py``).  Two kinds of test meet
that limit:

* a test that stubs the child and checks our own bookkeeping around it: it runs everywhere, with the
  ``contained_probe_assumed`` fixture of ``conftest.py``;
* a test that launches the real child: it carries ``needs_contained_child`` and is skipped elsewhere.
"""
from __future__ import annotations

import pytest

from utils.object_probe_platform import contained_probe_supported

needs_contained_child = pytest.mark.skipif(
    not contained_probe_supported(), reason="launches the real memory-contained probe child, which exists on Windows only"
)
