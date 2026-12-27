"""Speed limits that mean the same on a developer's machine and on the hosted CI runner.

Two things made limits fail on CI although the code was as fast as ever (2026-12-27): ``--cov`` measures the
line tracer along with the code (2 to 5 times slower), and the hosted runner is about twice as slow.
"""
from __future__ import annotations

import os
import sys
from collections.abc import Iterator, Mapping
from contextlib import contextmanager

CI_FACTOR = 3.0


@contextmanager
def untraced() -> Iterator[None]:
    """Run the body without this thread's trace function, so a coverage run times the code and not the tracer.

    The lines of the body are missing from the coverage data; the other tests of the same code count them.
    """
    tracer = sys.gettrace()
    sys.settrace(None)
    try:
        yield
    finally:
        sys.settrace(tracer)


def time_limit(seconds: float, env: Mapping[str, str] | None = None) -> float:
    """*seconds* here, CI_FACTOR times as much where ``CI`` is set (GitHub sets it on every runner)."""
    return seconds * CI_FACTOR if (os.environ if env is None else env).get("CI") else seconds
