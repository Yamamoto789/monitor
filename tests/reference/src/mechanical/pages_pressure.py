"""Public price-based dashboard. Publish scores, not licensed price history."""

from __future__ import annotations

import csv
import io
import math
from datetime import date
from statistics import pstdev

from mechanical import load_parameters
from mechanical.price import calculate_cta

PARAMS = load_parameters()["cta"]
DAYS = 126
LOOKBACK = 252
SHOCKS = (-3, -2, -1, 0, 1, 2, 3)


def features(prices: list[float]) -> tuple[float, float, float]:
    logs = [math.log(b / a) for a, b in zip(prices[-22:-1], prices[-21:])]
    return (
        1 - prices[-1] / prices[-2],
        pstdev(logs) * math.sqrt(252),
        1 - prices[-1] / max(prices[-63:]),
    )


def rank(value: float, past: tuple[float, ...]) -> float:
    return (
        100
        * (sum(x < value for x in past) + sum(x == value for x in past) / 2)
        / len(past)
    )


def scores(prices: list[float], reference: list[tuple[float, ...]]) -> list[float]:
    cta = calculate_cta(prices, PARAMS)["sell_pressure_score"]
    factors = [cta, *(rank(x, past) for x, past in zip(features(prices), reference))]
    return [round(v, 2) for v in [sum(factors) / len(factors), *factors]]


def pressure(text: str, today: date) -> list[list]:
    rows = [
        (date.fromisoformat(r["observation_date"]), float(r["SP500"]))
        for r in csv.DictReader(io.StringIO(text))
        if r["SP500"] not in ("", ".")
    ]
    size = DAYS + LOOKBACK + 62
    rows = rows[-size:]
    if (
        len(rows) != size
        or rows[-1][0] > today
        or any(not 1 <= (b[0] - a[0]).days <= 7 for a, b in zip(rows, rows[1:]))
    ):
        raise ValueError("Missing, future or unordered sessions")
    prices = [p for _, p in rows]
    if any(not math.isfinite(x) or x <= 0 for x in prices):
        raise ValueError("Bad close")
    observations = [features(prices[i - 62 : i + 1]) for i in range(62, size)]
    result = []
    for i in range(size - DAYS, size):
        base = prices[i - LOOKBACK : i + 1]
        past = list(zip(*observations[i - 62 - LOOKBACK : i - 62]))
        row = [rows[i][0].isoformat(), *scores(base, past)]
        if i == size - 1:
            for pct in SHOCKS:
                row.extend(scores(base[:-1] + [base[-1] * (1 + pct / 100)], past))
        result.append(row)
    return result
