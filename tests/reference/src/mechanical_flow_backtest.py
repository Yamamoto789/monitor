"""Point-in-time validation for Mechanical Flow Monitor scores."""

from __future__ import annotations

from typing import Any
import math
from statistics import mean, pstdev

from data_sources.publication import is_available_at, normalize_utc
from market_types import DailyBar


BUCKETS = ((0, 25), (25, 50), (50, 75), (75, 100.000001))


def point_in_time_value(observations: list[dict], model_date: str, value_key: str) -> Any:
    """Return only information whose publication date was known by model_date."""
    cutoff = normalize_utc(model_date)
    latest = None
    value = None
    for row in observations:
        published = row.get("available_at") or row.get("published_at") or row.get("publication_date")
        if not published or not str(published).strip():
            continue
        released = normalize_utc(published)
        if released <= cutoff and (latest is None or released > latest):
            latest, value = released, row.get(value_key)
    return value


def _max_drawdown(start: float, future: list[DailyBar]) -> float:
    peak, drawdown = start, 0.0
    for row in future:
        peak = max(peak, float(row["high"]), float(row["close"]))
        drawdown = min(drawdown, float(row["low"]) / peak - 1)
    return drawdown * 100


def backtest_mechanical_scores(model_rows: list[dict], price_bars: list[DailyBar]) -> dict:
    bars = sorted(price_bars, key=lambda row: row["date"])
    index = {row["date"]: position for position, row in enumerate(bars)}
    outcomes: list[dict] = []
    rejected_lookahead = 0
    for model in model_rows:
        day = model.get("date")
        if not day:
            continue
        position = index.get(day)
        if position is None or position + 20 >= len(bars):
            continue
        if not is_available_at(model.get("available_at") or model.get("published_at") or day, day):
            rejected_lookahead += 1
            continue
        start = float(bars[position]["close"])
        future_20 = bars[position + 1:position + 21]
        future_5 = future_20[:5]
        daily_returns_20 = [
            math.log(float(bars[item]["close"]) / float(bars[item - 1]["close"]))
            for item in range(position + 1, position + 21)
        ]
        next_day = future_20[0]
        next_day_return = float(next_day["close"]) / start - 1
        outcomes.append({
            "date": day, "score": float(model["score"]),
            "next_day_return_pct": next_day_return * 100,
            "next_5d_return_pct": (float(future_5[-1]["close"]) / start - 1) * 100,
            "next_20d_return_pct": (float(future_20[-1]["close"]) / start - 1) * 100,
            "next_day_realized_volatility": abs(daily_returns_20[0]) * math.sqrt(252) * 100,
            "next_5d_realized_volatility": pstdev(daily_returns_20[:5]) * math.sqrt(252) * 100,
            "next_20d_realized_volatility": pstdev(daily_returns_20) * math.sqrt(252) * 100,
            "next_day_downside_pct": min(0.0, next_day_return * 100),
            "next_5d_max_drawdown_pct": _max_drawdown(start, future_5),
            "next_20d_max_drawdown_pct": _max_drawdown(start, future_20),
            "next_day_intraday_range_pct": (float(next_day["high"]) - float(next_day["low"])) / start * 100,
            "tail_event": any(value <= math.log(.98) for value in daily_returns_20[:5]),
            "coverage": model.get("coverage"),
        })
    summaries = []
    for low, high in BUCKETS:
        sample = [row for row in outcomes if low <= row["score"] < high]
        summary = {
            "bucket": f"{low}–{int(min(high, 100))}", "observations": len(sample),
        }
        for field in ("next_day_return_pct", "next_5d_return_pct", "next_20d_return_pct",
                      "next_day_realized_volatility", "next_5d_realized_volatility",
                      "next_20d_realized_volatility", "next_day_downside_pct",
                      "next_5d_max_drawdown_pct", "next_20d_max_drawdown_pct",
                      "next_day_intraday_range_pct"):
            summary[field] = mean(row[field] for row in sample) if sample else None
        summary["tail_event_frequency"] = mean(row["tail_event"] for row in sample) if sample else None
        summaries.append(summary)
    return {
        "status": "AVAILABLE" if outcomes else "UNAVAILABLE",
        "observations": len(outcomes), "rejected_lookahead_rows": rejected_lookahead,
        "buckets": summaries,
        "outcome_definitions": {
            "next_1d_5d_20d_return_pct": "close-to-close forward total return from the model-date close",
            "next_day_realized_volatility": "absolute close-to-close log return, annualized",
            "next_5d_realized_volatility": "stdev of next five close-to-close log returns, annualized",
            "next_20d_realized_volatility": "stdev of next 20 close-to-close log returns, annualized",
            "next_day_downside_pct": "negative part of next close-to-close return",
            "next_5d_max_drawdown_pct": "worst future low from running high including model-date close",
            "next_20d_max_drawdown_pct": "worst future low over 20 sessions from running high including model-date close",
            "next_day_intraday_range_pct": "next high-low divided by model-date close",
            "tail_event_frequency": "share with any next-5d close return <= -2%",
        },
        "calibration_status": "DESCRIPTIVE_ONLY_NOT_ENOUGH_TO_CLAIM_PREDICTIVE_CALIBRATION",
    }


def backtest_leadership_snapshots(snapshot_rows: list[dict], price_histories: dict[str, dict],
                                  benchmark_history: dict, horizon: int = 20) -> dict:
    """Validate saved lifecycle/rotation labels without reconstructing future membership.

    Each input row must be a genuinely saved PIT record containing ``date``,
    ``symbol``, ``lifecycle`` and optionally ``ranking``. Classification changes
    therefore enter only through the effective universe used when the snapshot
    was originally created.
    """
    outcomes, rejected = [], 0
    for row in snapshot_rows:
        day, symbol = row.get("date"), row.get("symbol")
        if not day or not symbol:
            continue
        history = price_histories.get(symbol) or {}
        dates = sorted(set(history) & set(benchmark_history))
        try:
            position = dates.index(day)
        except (ValueError, TypeError):
            continue
        if not is_available_at(row.get("available_at") or row.get("published_at") or day, day):
            rejected += 1
            continue
        if position + horizon >= len(dates):
            continue
        end = dates[position + horizon]
        relative = ((history[end]["close"] / history[day]["close"] - 1) -
                    (benchmark_history[end]["close"] / benchmark_history[day]["close"] - 1)) * 100
        outcomes.append({"date": day, "symbol": symbol, "lifecycle": row.get("lifecycle"),
                         "ranking": row.get("ranking"), "forward_relative_return_pct": relative})
    lifecycle = {}
    for state in sorted({row["lifecycle"] for row in outcomes if row.get("lifecycle")}):
        sample = [row for row in outcomes if row.get("lifecycle") == state]
        lifecycle[state] = {"observations": len(sample),
                            "mean_forward_relative_return_pct": mean(
                                row["forward_relative_return_pct"] for row in sample)}
    return {"status": "AVAILABLE" if outcomes else "UNAVAILABLE", "observations": len(outcomes),
            "rejected_lookahead_rows": rejected, "horizon_sessions": horizon,
            "lifecycle_outcomes": lifecycle,
            "rotation_label": "Leadership Rotation — not capital flow",
            "calibration_status": "DESCRIPTIVE_ONLY"}
