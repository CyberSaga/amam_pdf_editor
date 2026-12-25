"""Delta debugging of a failing sequence: remove steps (ddmin), then simplify the ones left."""
from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field

from scripts.seqfuzz.ops import Op, simpler


@dataclass
class ShrinkResult:
    ops: list[Op]
    runs: int
    exhausted: bool  # the run budget ended before 1-minimality was proved
    log: list[str] = field(default_factory=list)


class _Budget(Exception):
    pass


def shrink(ops: Sequence[Op], still_fails: Callable[[list[Op]], bool], *, max_runs: int = 200) -> ShrinkResult:
    """The smallest sequence found for which ``still_fails`` holds (the caller fixes the failure SIGNATURE in that
    predicate, so a different bug met on the way does not count).  ``ops`` itself must fail.  When ``exhausted`` is
    False the result is 1-minimal: removing any single step makes the failure go away."""
    seen: dict[tuple[Op, ...], bool] = {}
    result = ShrinkResult(list(ops), 0, False)

    def fails(candidate: Sequence[Op]) -> bool:
        key = tuple(candidate)
        if key not in seen:
            if result.runs >= max_runs:
                raise _Budget
            result.runs += 1
            seen[key] = bool(still_fails(list(key)))
            result.log.append(f"{len(key)} steps: {'fails' if seen[key] else 'passes'}")
        return seen[key]

    try:
        if not fails(result.ops):
            raise ValueError("the sequence to shrink does not fail")
        changed = True
        while changed:
            changed = False
            chunk = max(1, len(result.ops) // 2)
            while True:
                index = 0
                while index < len(result.ops):
                    candidate = result.ops[:index] + result.ops[index + chunk:]
                    if candidate and fails(candidate):
                        result.ops = candidate
                        changed = True
                    else:
                        index += chunk
                if chunk == 1:
                    break
                chunk = max(1, chunk // 2)
            for index in range(len(result.ops)):
                for option in simpler(result.ops[index]):
                    candidate = [*result.ops[:index], option, *result.ops[index + 1:]]
                    if fails(candidate):
                        result.ops = candidate
                        changed = True
                        break
    except _Budget:
        result.exhausted = True
    return result
