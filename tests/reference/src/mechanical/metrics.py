"""Shared ranking, weighting and direction conventions."""

import math
from statistics import mean, pstdev

from market_stats import percentile as percentile


def clamp(value: float, low: float = 0.0, high: float = 100.0) -> float:
    return min(high, max(low, value))


def sample_rank(value: float, sample: list[float]) -> float:
    """For a derived observation that must have a finite reference distribution."""
    rank = percentile(value, sample)
    if rank is None:
        raise ValueError("No finite reference observations for percentile")
    return rank


def zscore(value: float, sample: list[float]) -> float:
    clean = [float(item) for item in sample if item is not None and math.isfinite(float(item))]
    deviation = pstdev(clean) if len(clean) > 1 else 0.0
    return (value - mean(clean)) / deviation if deviation else 0.0


def weighted(
    values: dict[str, float | None], weights: dict[str, float], *, low: float = 0.0
) -> tuple[float | None, list[str]]:
    available = {
        name: value for name, value in values.items() if value is not None and math.isfinite(value) and weights.get(name, 0) > 0
    }
    denominator = sum(weights[name] for name in available)
    missing = [name for name in weights if name not in available]
    if not denominator:
        return None, missing
    return clamp(
        sum(float(value) * weights[name] for name, value in available.items()) / denominator, low=low
    ), missing


def risk_state(score: float | None) -> str:
    if score is None:
        return "UNAVAILABLE"
    return "LOW" if score < 25 else "MEDIUM" if score < 50 else "HIGH" if score < 75 else "EXTREME"


def direction(change: float | None, band: float = 0.25) -> str:
    if change is None:
        return "UNAVAILABLE"
    return "RISING" if change > band else "FALLING" if change < -band else "STABLE"


def metric(
    score: float | None,
    direction: str,
    percentile: float | None,
    *,
    as_of: str | None,
    history: int,
    source: str,
    stale: bool = False,
) -> dict:
    return {
        "score": score,
        "level": risk_state(score),
        "direction": direction,
        "historical_percentile": percentile,
        "as_of": as_of,
        "history_observations": history,
        "source": source,
        "stale": stale,
    }
