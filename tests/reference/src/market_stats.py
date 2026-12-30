"""Shared midrank convention for historical distributions."""

import math
from collections.abc import Iterable, Sequence


def midrank_ratio(value: float, sample: Sequence[float]) -> float:
    """Rank a finite value in a nonempty, finite sample, assigning half weight to ties."""
    below = sum(item < value for item in sample)
    equal = sum(item == value for item in sample)
    return (below + 0.5 * equal) / len(sample)


def percentile(
    value: float | None,
    sample: Iterable[float | None],
    minimum_history: int = 1,
    *,
    absolute: bool = False,
) -> float | None:
    """Return a 0–100 percentile, or no estimate when the target or history is unavailable."""
    if value is None or not math.isfinite(value):
        return None
    numbers = (float(item) for item in sample if item is not None)
    clean = [abs(item) if absolute else item for item in numbers if math.isfinite(item)]
    if not clean or len(clean) < minimum_history:
        return None
    return 100 * midrank_ratio(abs(value) if absolute else value, clean)
