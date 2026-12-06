"""On CI pikepdf must import.

The pikepdf tests skip on ImportError (local hosts may block its unsigned DLLs) and
test_pdf_optimize_workflow._preset_options_for_env turns linearize off without it, so a
broken CI install would otherwise pass while skipping that coverage.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from model import pdf_optimizer  # noqa: E402


@pytest.mark.skipif(
    os.environ.get("GITHUB_ACTIONS") != "true",
    reason="CI-only: local hosts may block the unsigned pikepdf DLLs",
)
def test_pikepdf_imports_on_ci() -> None:
    assert pdf_optimizer._pikepdf() is not None
