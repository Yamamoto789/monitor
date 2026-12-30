"""Point-in-time validation helpers for single-stock leveraged-ETF states."""

from __future__ import annotations

import math
from statistics import mean, pstdev

from single_stock_leverage import detect_episode, percentile


def _forward_metrics(bars: list[dict], index: int) -> dict:
    current = bars[index]["close"]
    result = {}
    for horizon in (1, 5, 20):
        result[f"next_{horizon}d_return"] = (
            bars[index + horizon]["close"] / current - 1
            if index + horizon < len(bars) else None)
    future = bars[index + 1:min(len(bars), index + 21)]
    returns = [future[i]["close"] / (current if i == 0 else future[i - 1]["close"]) - 1
               for i in range(len(future))]
    result["realized_volatility_20d"] = pstdev(returns) * math.sqrt(252) if len(returns) > 1 else None
    result["max_drawdown_20d"] = min((bar["low"] / current - 1 for bar in future), default=None)
    result["max_intraday_range_20d"] = max(((bar["high"] - bar["low"]) / bar["close"] for bar in future), default=None)
    result["tail_event_20d"] = any(abs(value) >= .05 for value in returns)
    result["mean_volume_20d"] = mean([bar["volume"] for bar in future if bar.get("volume") is not None]) if any(
        bar.get("volume") is not None for bar in future) else None
    result["mean_closing_auction_volume_20d"] = mean([
        bar["closing_auction_notional_usd"] for bar in future
        if bar.get("closing_auction_notional_usd") is not None]) if any(
            bar.get("closing_auction_notional_usd") is not None for bar in future) else None
    return result


def backtest_single_stock_states(dataset: dict, bars_by_underlying: dict[str, list[dict]],
                                 *, episode_config: dict | None = None) -> dict:
    """Join state known on date t only to subsequent underlying outcomes."""
    observations = []
    for underlying in dataset.get("single_stock_etf") or []:
        key = underlying["underlying_key"]
        bars = sorted(bars_by_underlying.get(key, []), key=lambda row: row["date"])
        bar_index = {row["date"]: index for index, row in enumerate(bars)}
        capital_series = underlying.get("series") or []
        for index, item in enumerate(capital_series):
            if item["date"] not in bar_index:
                continue
            known_history = capital_series[:index + 1]
            episode = detect_episode(known_history, underlying_key=key, config=episode_config)
            states = [episode["episode_state"]]
            overhang = episode.get("remaining_overhang_usd")
            baseline = episode.get("baseline_value")
            overhang_history = ([max(row["capital_stock_usd"] - baseline, 0) for row in known_history]
                                if baseline is not None else [])
            overhang_rank = percentile(overhang, overhang_history)
            if overhang_rank is not None and overhang_rank >= 80:
                states.append("HIGH_REMAINING_OVERHANG")
            pressure = item.get("minus_2pct_pressure_ratio")
            pressure_history = [row.get("minus_2pct_pressure_ratio") for row in known_history]
            pressure_rank = percentile(pressure, pressure_history)
            if pressure_rank is not None and pressure_rank >= 80:
                states.append("HIGH_MECHANICAL_PRESSURE")
            observations.append({
                "underlying_key": key, "as_of": item["date"], "states": states,
                "normalization_state": item.get("normalization_state"),
                "flow_state": item.get("flow_state"),
                "flow_regime": item.get("flow_regime"),
                "redemption_intensity_5d": (item.get("redemption_intensity") or {}).get("5d"),
                "progress_velocity_5d_pp": (item.get("progress_velocity") or {}).get("5d_pp"),
                "stress_distance_50pct_sigma": item.get("stress_distance_50pct_sigma"),
                "cross_strategy_state": (item.get("normalization") or {}).get("market_outcome", {}).get("state"),
                "deleveraging_progress_pct": episode.get("deleveraging_progress_pct"),
                "remaining_overhang_usd": overhang,
                "remaining_overhang_percentile": overhang_rank,
                "minus_2pct_pressure_percentile": pressure_rank,
                **_forward_metrics(bars, bar_index[item["date"]]),
            })
    sufficient = len(observations) >= 250 and len({row["underlying_key"] for row in observations}) >= 5
    return {
        "schema_version": "single-stock-leverage-backtest/1.0",
        "status": "AVAILABLE" if observations else "UNAVAILABLE",
        "observations": observations,
        "observation_count": len(observations),
        "calibration_status": "RESEARCH_ONLY_UNCALIBRATED" if not sufficient else "SUFFICIENT_FOR_INITIAL_RESEARCH",
        "predictive_claim": False,
        "point_in_time": True,
        "comparison_dimensions": [
            "high_progress_high_overhang_vs_high_progress_low_overhang",
            "redemption_accelerating_vs_flow_cessation",
            "stress_distance_below_1sigma_vs_above_2sigma",
            "letf_only_vs_cross_strategy_confirmed",
        ],
        "limitations": [
            "No predictive calibration is claimed until enough point-in-time provider history exists.",
            "Closing-auction validation remains unavailable when the underlying bar provider omits it.",
        ],
    }
