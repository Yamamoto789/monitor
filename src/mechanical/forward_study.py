"""Fixed-score forward study. No calibration or fitting on future outcomes."""

from __future__ import annotations

import math
from statistics import mean, correlation, StatisticsError

HORIZONS = (1, 5, 10, 20)


def outcome(path: list[float]) -> tuple[float, float, float]:
    """Percentage return, peak-to-trough loss and annualized realized RMS volatility."""
    peak = path[0]
    loss = variance = 0.0
    for a, b in zip(path, path[1:]):
        peak = max(peak, b)
        loss = max(loss, 1 - b / peak)
        variance += math.log(b / a) ** 2
    return (100 * (path[-1] / path[0] - 1), 100 * loss, 100 * math.sqrt(252 * variance / (len(path) - 1)))


def summarize(sample: list[tuple]) -> dict:
    if not sample:
        return {"n": 0}
    scores, returns, losses, vols = zip(*sample)

    def corr(target: tuple) -> float | None:
        try:
            return round(correlation(scores, target), 4)
        except StatisticsError:
            return None

    return dict(
        n=len(sample),
        ret=round(mean(returns), 3),
        drawdown=round(mean(losses), 3),
        vol=round(mean(vols), 3),
        lossCorr=corr(losses),
        volCorr=corr(vols),
    )


def study(history: list[dict]) -> dict:
    dates = [r["day"] for r in history]
    prices = [r["close"] for r in history]
    if (
        len(dates) < 2
        or dates != sorted(set(dates))
        or any(not math.isfinite(p) or p <= 0 for p in prices)
        or any(not 0 <= r["score"] <= 100 for r in history)
    ):
        raise ValueError("Invalid study series")
    results = []
    for h in HORIZONS:
        # Index i is the observation close. Exclude all unfinished forward windows.
        sample = [(history[i]["score"], *outcome(prices[i : i + h + 1])) for i in range(len(prices) - h)]
        bands = [summarize([s for s in sample if min(3, int(s[0] // 25)) == b]) for b in range(4)]
        results.append(
            dict(days=h, total=summarize(sample), bands=bands, nonoverlap=summarize(sample[::h]))
        )
    return dict(start=dates[0], end=dates[-1], observations=len(dates), horizons=results)
