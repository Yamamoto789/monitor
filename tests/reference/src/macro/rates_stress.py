"""Nominal, real-yield and breakeven shock decomposition."""

from __future__ import annotations

from statistics import mean

from macro.core import change, component, direction, percentile, pit, zscore


def calculate_rates_stress(series: dict[str, list[dict]], as_of: str) -> dict:
    names = ("DGS10", "DFII10", "T10YIE", "DGS2")
    rows = {name: pit(series.get(name, []), as_of) for name in names}
    metrics: dict[str, dict] = {}
    scores, source_rows = [], []
    for name in names:
        sample = [float(row["value"]) for row in rows[name]]
        if not sample:
            metrics[name] = {"status": "UNAVAILABLE"}
            continue
        changes = {f"{days}d_bps": delta * 100 if (delta := change(sample, days)) is not None else None
                   for days in (1, 5, 20)}
        shock_history = [(sample[index] - sample[index - 5]) * 100 for index in range(5, len(sample))]
        rank = percentile(changes["5d_bps"], shock_history[-2520:], absolute=True)
        metrics[name] = {"level_pct": sample[-1], "changes": changes,
                         "shock_z_5d": zscore(changes["5d_bps"], shock_history[-252:]),
                         "absolute_shock_percentile": rank, "historical_observations": len(sample)}
        source_rows.append(rows[name][-1])
        if name in {"DGS10", "DFII10"} and changes["5d_bps"] is not None:
            # Upward yield shocks are the stress side; falling yields do not receive the same score.
            if rank is not None:
                scores.append(rank if changes["5d_bps"] > 0 else 0.0)
    real_change = metrics.get("DFII10", {}).get("changes", {}).get("5d_bps")
    nominal_change = metrics.get("DGS10", {}).get("changes", {}).get("5d_bps")
    breakeven_change = metrics.get("T10YIE", {}).get("changes", {}).get("5d_bps")
    driver = "REAL_YIELD" if real_change is not None and breakeven_change is not None and abs(real_change) >= abs(breakeven_change) else "INFLATION_BREAKEVEN" if breakeven_change is not None else "UNAVAILABLE"
    metrics["decomposition"] = {"nominal_10y_change_5d_bps": nominal_change,
                                 "real_10y_change_5d_bps": real_change,
                                 "breakeven_change_5d_bps": breakeven_change,
                                 "dominant_driver": driver,
                                 "identity_note": "DGS10 is approximately real yield + breakeven; series may not match exactly."}
    score = mean(scores) if scores else None
    return component("Rate / Real Yield Stress", score, direction_value=direction(real_change),
                     metrics=metrics, observations=source_rows,
                     assumptions=["Real-yield shock has priority in the configurable stress score."],
                     limitations=["US10Y 5% is a reference line only, not a validated crash trigger.",
                                  "MOVE remains unavailable without a licensed provider."])
