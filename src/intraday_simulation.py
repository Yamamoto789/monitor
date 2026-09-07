"""Dependency-free, reproducible GBM/OU intraday path simulation."""

from __future__ import annotations

import math
import random


def quantile(values: list[float], probability: float) -> float:
    if not values or not 0.0 <= probability <= 1.0:
        raise ValueError("quantile requires data and a probability in [0, 1]")
    ordered = sorted(values)
    pos = (len(ordered) - 1) * probability
    lo, hi = math.floor(pos), math.ceil(pos)
    if lo == hi:
        return ordered[lo]
    weight = pos - lo
    return ordered[lo] * (1.0 - weight) + ordered[hi] * weight


def terminal_histogram(values: list[float], bins: int | None = None) -> list[dict]:
    """Return a compact, deterministic histogram suitable for API/UI output."""
    if not values:
        raise ValueError("terminal_histogram requires data")
    low, high = min(values), max(values)
    if low == high:
        return [{
            "lower": round(low, 4), "upper": round(high, 4),
            "midpoint": round(low, 4), "count": len(values), "probability": 1.0,
        }]
    bin_count = bins or max(10, min(60, int(math.sqrt(len(values)))))
    if bin_count < 1:
        raise ValueError("bins must be positive")
    width = (high - low) / bin_count
    counts = [0] * bin_count
    for value in values:
        counts[min(bin_count - 1, int((value - low) / width))] += 1
    return [
        {
            "lower": round(low + index * width, 4),
            "upper": round(low + (index + 1) * width, 4),
            "midpoint": round(low + (index + 0.5) * width, 4),
            "count": count,
            "probability": round(count / len(values), 6),
        }
        for index, count in enumerate(counts)
    ]


def simulate_paths(
    spot: float,
    annual_vol: float,
    horizon_years: float,
    *,
    paths: int = 1200,
    steps: int = 24,
    seed: int = 104729,
    model: str = "gbm",
    annual_drift: float = 0.0,
    ou_strength: float = 6.0,
    target_price: float | None = None,
) -> list[list[float]]:
    if spot <= 0 or annual_vol <= 0 or horizon_years <= 0:
        raise ValueError("spot, annual_vol and horizon_years must be positive")
    if paths < 1 or steps < 1 or model not in {"gbm", "ou"}:
        raise ValueError("invalid simulation configuration")
    rng = random.Random(seed)
    dt = horizon_years / steps
    root_dt = math.sqrt(dt)
    target = target_price or spot
    output = []
    for _ in range(paths):
        value = spot
        row = [spot]
        for _step in range(steps):
            shock = rng.gauss(0.0, 1.0)
            if model == "gbm":
                value *= math.exp(
                    (annual_drift - 0.5 * annual_vol * annual_vol) * dt
                    + annual_vol * root_dt * shock
                )
            else:
                value += ou_strength * (target - value) * dt + spot * annual_vol * root_dt * shock
                value = max(0.01, value)
            row.append(value)
        output.append(row)
    return output


def summarize_paths(paths: list[list[float]]) -> dict:
    if not paths:
        raise ValueError("paths cannot be empty")
    terminals = [path[-1] for path in paths]
    cone = []
    for step in range(len(paths[0])):
        values = [path[step] for path in paths]
        cone.append({
            "step": step,
            "p05": round(quantile(values, 0.05), 4),
            "p25": round(quantile(values, 0.25), 4),
            "p50": round(quantile(values, 0.50), 4),
            "p75": round(quantile(values, 0.75), 4),
            "p95": round(quantile(values, 0.95), 4),
        })
    histogram = terminal_histogram(terminals)
    winner = max(histogram, key=lambda row: row["count"])
    return {
        "range_90": [round(quantile(terminals, 0.05), 4), round(quantile(terminals, 0.95), 4)],
        "range_50": [round(quantile(terminals, 0.25), 4), round(quantile(terminals, 0.75), 4)],
        "median_close": round(quantile(terminals, 0.50), 4),
        "most_likely_close": winner["midpoint"],
        "most_likely_method": "terminal-distribution histogram mode",
        "terminal_distribution": histogram,
        "cone": cone,
    }


def level_probabilities(spot: float, levels: list[dict], paths: list[list[float]]) -> list[dict]:
    """Close and first-passage touch probabilities from the same path sample."""
    rows = []
    for item in levels:
        price = item.get("price")
        if not isinstance(price, (int, float)) or price <= 0:
            continue
        terminals = [path[-1] for path in paths]
        close_above = sum(value >= price for value in terminals) / len(paths)
        if price >= spot:
            touched = sum(max(path) >= price for path in paths) / len(paths)
        else:
            touched = sum(min(path) <= price for path in paths) / len(paths)
        rows.append({
            "type": item.get("type", "level"),
            "label": item.get("label") or item.get("type", "level"),
            "price": price,
            "close_above_probability": round(close_above, 4),
            "close_below_probability": round(1.0 - close_above, 4),
            "touch_probability": round(touched, 4),
            "touch_scope": "future_from_snapshot",
        })
    return sorted(rows, key=lambda row: row["price"])


def touch_monotonicity_errors(spot: float, rows: list[dict]) -> list[str]:
    errors = []
    below = sorted((row for row in rows if row["price"] < spot), key=lambda row: row["price"], reverse=True)
    above = sorted((row for row in rows if row["price"] > spot), key=lambda row: row["price"])
    for side in (below, above):
        for nearer, farther in zip(side, side[1:]):
            if farther["touch_probability"] > nearer["touch_probability"] + 1e-12:
                errors.append(f"touch probability at {farther['price']} exceeds nearer level {nearer['price']}")
    return errors
