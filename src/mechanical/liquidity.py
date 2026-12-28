"""Daily liquidity proxies from completed SPY bars."""

import math
from statistics import mean, pstdev

from market_types import DailyBar
from mechanical.metrics import direction, percentile, sample_rank


def liquidity_series(bars: list[DailyBar]) -> dict[str, dict]:
    """Calculate each session once, using only observations available through that day."""
    usable = [row for row in bars if row.get("close") and (row.get("volume") or 0) > 0]
    amihud, ranges, returns, dollar_volume, volatility = [], [], [], [], []
    results = {}
    for index, (previous, row) in enumerate(zip(usable, usable[1:]), start=1):
        daily_return = row["close"] / previous["close"] - 1
        traded = row["close"] * row["volume"]
        returns.append(daily_return)
        dollar_volume.append(traded)
        amihud.append(abs(daily_return) / traded)
        ranges.append((row["high"] - row["low"]) / row["close"] / traded)
        if index >= 20:
            volatility.append(pstdev(returns[-20:]) * math.sqrt(252))
        if index < 21:
            continue
        components = {
            "amihud_percentile": sample_rank(mean(amihud[-5:]), amihud[-252:]),
            "range_per_dollar_volume_percentile": sample_rank(mean(ranges[-5:]), ranges[-252:]),
            "inverse_dollar_volume_percentile": 100
            - sample_rank(mean(dollar_volume[-5:]), dollar_volume[-252:]),
            "realized_volatility_percentile": sample_rank(volatility[-1], volatility[-252:]),
        }
        results[row["date"]] = {"score": mean(components.values()), "components": components}
    return results


def current_liquidity(history: dict[str, dict], as_of: str) -> dict:
    if not history:
        return {"score": None, "state": "UNAVAILABLE", "reason": "Need 22 SPY bars with volume"}
    if as_of not in history:
        return {"score": None, "state": "UNAVAILABLE", "reason": "No usable SPY volume on the latest date"}
    latest = history[as_of]
    components, score = latest["components"], latest["score"]
    score_history = [row["score"] for row in history.values()]
    state = "DEEP" if score < 25 else "NORMAL" if score < 50 else "THIN" if score < 75 else "FRAGILE"
    return {
        "score": score,
        "state": state,
        "components": components,
        "confidence": 70,
        "direction": direction(score - score_history[-6] if len(score_history) >= 6 else None, 3),
        "historical_percentile": percentile(score, score_history[-2520:]) if score_history else None,
        "history_sessions": len(score_history),
        "limitations": ["Free proxy; not NBBO or futures order-book depth."],
    }
