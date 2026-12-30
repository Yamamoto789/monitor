"""Retrospective expanding-window comparison, with a frozen final time split."""

from __future__ import annotations

import math
from random import Random
from statistics import mean, correlation, StatisticsError

from mechanical.forward_study import HORIZONS, outcome, summarize
from mechanical.pages_factors import KEYS, WEIGHTS

TARGET = 5
MIN_TRAIN = 504
STEP = 63
FREEZE = "2026-01-01"
PENALTY = 0.02


def simplex(values: list[float]) -> list[float]:
    """Euclidean projection onto the nonnegative, unit-sum weight simplex."""
    ordered = sorted(values, reverse=True)
    for n in range(len(values), 0, -1):
        shift = (sum(ordered[:n]) - 1) / n
        if ordered[n - 1] > shift:
            return [max(0, x - shift) for x in values]
    raise ValueError("Invalid weights")


def fit(features: list[list[float]], targets: list[float]) -> list[float]:
    """Fit centered annualized volatility. Ridge penalty shrinks toward production."""
    if len(targets) != len(features) or len(targets) < MIN_TRAIN:
        raise ValueError("Incomplete training data")
    n = len(features)
    columns = []
    for col in zip(*features):
        avg = mean(col)
        columns.append([(v - avg) / 100 for v in col])
    center = mean(targets)
    y = [(v - center) / 100 for v in targets]

    def cov(a: list[float], b: list[float]) -> float:
        return sum(x * z for x, z in zip(a, b)) / n

    gram = [[cov(a, b) for b in columns] for a in columns]
    rhs = [cov(a, y) + PENALTY * w for a, w in zip(columns, WEIGHTS)]
    step = 1 / (PENALTY + max(sum(map(abs, row)) for row in gram))
    weights = list(WEIGHTS)
    for _ in range(500):
        result = simplex(
            [
                w - step * (sum(x * v for x, v in zip(row, weights)) + PENALTY * w - t)
                for w, row, t in zip(weights, gram, rhs)
            ]
        )
        if max(abs(x - y) for x, y in zip(result, weights)) < 1e-10:
            return result
        weights = result
    raise ArithmeticError("Weight fit did not converge")


def interval(samples: list[tuple], block: int = 20) -> list[float] | None:
    """Paired moving-block bootstrap for volatility correlation differences."""
    n = len(samples)
    if n < 5 * block:
        return None
    rng = Random(117)
    diffs = []
    for _ in range(500):
        batch: list[tuple] = []
        while len(batch) < n:
            k = rng.randrange(n - block + 1)
            batch.extend(samples[k : k + block])
        a, b, _, _, vol = zip(*batch[:n])
        try:
            diffs.append(correlation(b, vol) - correlation(a, vol))
        except StatisticsError:
            pass
    if len(diffs) < 450:
        return None
    vals = sorted(diffs)
    return [round(vals[int(p * (len(vals) - 1))], 4) for p in (0.025, 0.975)]


def paired(samples: list[tuple], h: int) -> dict:
    def side(k: int, step: int) -> dict:
        return summarize([(r[k], *r[2:]) for r in samples[::step]])

    return dict(
        days=h,
        base=side(0, 1),
        trial=side(1, 1),
        baseSparse=side(0, h),
        trialSparse=side(1, h),
        volDelta95=interval(samples),
    )


def calibration(history: list[dict]) -> dict | None:
    # On day i, only yesterday's features are used. The last training target ends before i.
    start = MIN_TRAIN + TARGET + 1
    if len(history) < start + max(HORIZONS) + 1:
        return None
    days = [r["day"] for r in history]
    prices = [r["close"] for r in history]
    x = [[r["factors"][k] for k in KEYS] for r in history]
    if (
        days != sorted(set(days))
        or any(not math.isfinite(p) or p <= 0 for p in prices)
        or any(not 0 <= v <= 100 for row in x for v in row)
    ):
        raise ValueError("Invalid calibration input")
    targets = [outcome(prices[i : i + TARGET + 1])[2] for i in range(1, len(x) - TARGET)]
    frozen = next((i for i, d in enumerate(days) if d >= FREEZE), len(x))
    if frozen <= start:
        return None
    folds = []
    trial = {}
    for i in [*range(start, frozen, STEP), *([frozen] if frozen < len(days) else [])]:
        n = i - TARGET - 1
        weights = fit(x[:n], targets[:n])
        stop = min(i + STEP, frozen) if i < frozen else len(days)
        folds.append(
            dict(
                start=days[i],
                end=days[stop - 1],
                trainedThrough=days[i - 1],
                train=n,
                weights=[round(w * 100, 3) for w in weights],
            )
        )
        for j in range(i, stop):
            trial[j] = sum(w * v for w, v in zip(weights, x[j - 1]))

    def compare(begin: int, end: int) -> list[dict]:
        return [
            paired(
                [
                    (history[i - 1]["score"], trial[i], *outcome(prices[i : i + h + 1]))
                    for i in range(begin, end - h)
                ],
                h,
            )
            for h in HORIZONS
        ]

    candidate = round(sum(w * v for w, v in zip(weights, x[-1])), 2)
    return dict(
        candidate=candidate,
        folds=folds,
        rolling=compare(start, frozen),
        holdout=compare(frozen, len(days)),
        freeze=FREEZE,
        keys=KEYS,
        target=TARGET,
        penalty=PENALTY,
    )


def prospective(history: list[dict], records: list[tuple[str, str, float, float]]) -> dict:
    """First recorded pair for each signal day, scored only after actual availability."""
    from bisect import bisect_right
    from datetime import datetime, timezone

    days = [r["day"] for r in history]
    prices = [r["close"] for r in history]
    seen = set()
    anchors: dict[int, tuple[float, float]] = {}
    for day, archived, baseline, candidate in sorted(records, key=lambda item: item[1]):
        if day in seen:
            continue
        stamp = datetime.fromisoformat(archived)
        if not stamp.tzinfo or not (0 <= baseline <= 100 and 0 <= candidate <= 100):
            raise ValueError("Invalid archived score")
        seen.add(day)
        # Require a later UTC date, even for a forecast logged before the close.
        k = bisect_right(days, max(day, stamp.astimezone(timezone.utc).date().isoformat()))
        if k < len(days):
            anchors[k] = (baseline, candidate)
    results = []
    for h in HORIZONS:
        sample = [
            (*anchors[k], *outcome(prices[k : k + h + 1])) for k in sorted(anchors) if k + h < len(days)
        ]
        results.append(
            paired(sample, h) if len(sample) >= 20 else dict(days=h, n=len(sample), status="insufficient")
        )
    return dict(logged=len(seen), metrics=results)
