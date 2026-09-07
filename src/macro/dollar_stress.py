"""Broad-dollar return, shock and realized-volatility stress proxy."""

from __future__ import annotations

import math
from statistics import pstdev

from macro.core import component, direction, pct_change, percentile, pit, zscore


def calculate_dollar_stress(series: dict[str, list[dict]], as_of: str) -> dict:
    rows = pit(series.get("DTWEXBGS", []), as_of)
    sample = [float(row["value"]) for row in rows]
    if len(sample) < 21:
        return component("Dollar Stress", None, direction_value="UNAVAILABLE", metrics={},
                         observations=rows, assumptions=[], limitations=["At least 21 published daily observations are required."])
    returns = [math.log(sample[index] / sample[index - 1]) for index in range(1, len(sample))]
    changes = {f"{days}d": pct_change(sample, days) for days in (1, 5, 20)}
    histories = {days: [sample[index] / sample[index - days] - 1 for index in range(days, len(sample))]
                 for days in (1, 5, 20)}
    rv20 = pstdev(returns[-20:]) * math.sqrt(252)
    rv_history = [pstdev(returns[index - 20:index]) * math.sqrt(252)
                  for index in range(20, len(returns) + 1)]
    shock_rank = percentile(changes["5d"], histories[5][-2520:])
    vol_rank = percentile(rv20, rv_history[-2520:])
    score = ((shock_rank if shock_rank is not None else 0) * .65
             + (vol_rank if vol_rank is not None else 0) * .35)
    metrics = {"level": sample[-1], "returns": changes,
               "z_scores": {f"{days}d": zscore(changes[f"{days}d"], histories[days][-252:]) for days in (1, 5, 20)},
               "return_percentiles": {f"{days}d": percentile(changes[f"{days}d"], histories[days][-2520:]) for days in (1, 5, 20)},
               "realized_volatility_20d": rv20, "rv20_percentile": vol_rank}
    return component("Dollar Stress", score, direction_value=direction(changes["5d"]), metrics=metrics,
                     observations=[rows[-1]], assumptions=["Rapid broad-dollar appreciation and high realized volatility raise stress."],
                     limitations=["DTWEXBGS is a price-derived funding-stress proxy, not direct dollar-funding flow."])
