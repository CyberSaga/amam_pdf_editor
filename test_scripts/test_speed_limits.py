"""``speed_limits``: a speed test times the code, not the coverage tracer, and allows for the slower CI runner."""
from __future__ import annotations

import sys

import pytest

from test_scripts.speed_limits import CI_FACTOR, time_limit, untraced


def test_untraced_runs_the_body_without_the_tracer_and_restores_it() -> None:
    seen: list[str] = []

    def tracer(frame, event, arg):
        seen.append(frame.f_code.co_name)
        return tracer

    def timed_work() -> None:
        pass

    def later_work() -> None:
        pass

    before = sys.gettrace()
    sys.settrace(tracer)
    try:
        with untraced():
            assert sys.gettrace() is None
            timed_work()
        assert sys.gettrace() is tracer
        later_work()
        with pytest.raises(ValueError), untraced():
            raise ValueError
        assert sys.gettrace() is tracer
    finally:
        sys.settrace(before)
    assert "later_work" in seen and "timed_work" not in seen


def test_the_limit_is_strict_here_and_wider_only_on_ci() -> None:
    assert time_limit(0.1, {}) == 0.1
    assert time_limit(0.1, {"CI": ""}) == 0.1
    assert time_limit(0.1, {"CI": "true"}) == pytest.approx(0.1 * CI_FACTOR)
