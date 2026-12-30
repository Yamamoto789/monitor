"""USD overnight funding spreads, persistence and calendar context."""

from __future__ import annotations

from datetime import date, timedelta
from statistics import mean

from macro.core import clamp, component, direction, percentile, pit, rolling_mean, zscore


def _business_days_to_end(day: date, mode: str) -> int:
    if mode == "month":
        candidate = (day.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1)
    elif mode == "quarter":
        month = ((day.month - 1) // 3 + 1) * 3
        candidate = (day.replace(month=month, day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1)
    else:
        candidate = day.replace(month=12, day=31)
    while candidate.weekday() >= 5:
        candidate -= timedelta(days=1)
    cursor, count = day, 0
    while cursor < candidate:
        cursor += timedelta(days=1)
        if cursor.weekday() < 5:
            count += 1
    return max(0, count)


def calendar_flags(as_of: str) -> dict:
    day = date.fromisoformat(as_of[:10])
    distances = {name: _business_days_to_end(day, name) for name in ("month", "quarter", "year")}
    return {**{f"business_days_to_{name}_end": value for name, value in distances.items()},
            "near_month_end": distances["month"] <= 2,
            "near_quarter_end": distances["quarter"] <= 2,
            "near_year_end": distances["year"] <= 3,
            "calendar_noise_possible": min(distances.values()) <= 2}


def _aligned_spread(left: list[dict], right: list[dict], as_of: str) -> list[dict]:
    left_rows = {row["observation_date"]: row for row in pit(left, as_of)}
    right_rows = {row["observation_date"]: row for row in pit(right, as_of)}
    return [{"date": day, "value": (float(left_rows[day]["value"]) - float(right_rows[day]["value"])) * 100,
             "left": left_rows[day], "right": right_rows[day]}
            for day in sorted(set(left_rows) & set(right_rows))]


def calculate_funding_stress(series: dict[str, list[dict]], as_of: str,
                             srf_rows: list[dict] | None = None) -> dict:
    pairs = {"sofr_iorb": ("SOFR", "IORB"), "effr_iorb": ("EFFR", "IORB"),
             "tgcr_iorb": ("TGCRRATE", "IORB"), "sofr_tgcr": ("SOFR", "TGCRRATE")}
    metrics: dict[str, dict] = {}
    spread_scores, source_rows = [], []
    for name, (left, right) in pairs.items():
        aligned = _aligned_spread(series.get(left, []), series.get(right, []), as_of)
        sample = [row["value"] for row in aligned]
        if not sample:
            metrics[name] = {"status": "UNAVAILABLE"}
            continue
        latest = sample[-1]
        metrics[name] = {
            "status": "AVAILABLE", "current_bps": latest,
            "sma_5_bps": rolling_mean(sample, 5), "sma_10_bps": rolling_mean(sample, 10),
            "sma_20_bps": rolling_mean(sample, 20),
            "change_20d_bps": latest - sample[-21] if len(sample) > 20 else None,
            "z_60d": zscore(latest, sample[-60:]), "z_90d": zscore(latest, sample[-90:]),
            "historical_percentile": percentile(latest, sample[-2520:]),
            "positive_days_10": sum(value > 0 for value in sample[-10:]),
            "positive_days_20": sum(value > 0 for value in sample[-20:]),
            "consecutive_positive_days": next((index for index, value in enumerate(reversed(sample), 1)
                                                if value <= 0), len(sample) + 1) - 1,
            "units": "basis points", "formula": f"({left} - {right}) * 100",
        }
        rank = metrics[name]["historical_percentile"]
        persistence = 5 * metrics[name]["positive_days_20"]
        if rank is not None:
            spread_scores.append(clamp(rank * .7 + persistence * .3))
        source_rows.extend([aligned[-1]["left"], aligned[-1]["right"]])
    srf = pit(srf_rows or [], as_of)
    srf_values = [float(row["value"]) for row in srf]
    metrics["srf"] = {
        "status": "AVAILABLE" if srf_values else "UNAVAILABLE",
        "current_usd_mn": srf_values[-1] if srf_values else None,
        "sum_5": sum(srf_values[-5:]) if srf_values else None,
        "sum_20": sum(srf_values[-20:]) if srf_values else None,
        "max_20": max(srf_values[-20:]) if srf_values else None,
        "nonzero_days_20": sum(value > 0 for value in srf_values[-20:]),
        "historical_percentile": percentile(srf_values[-1], srf_values) if srf_values else None,
    }
    if srf:
        source_rows.append(srf[-1])
        spread_scores.append(metrics["srf"]["historical_percentile"] if srf_values[-1] > 0 else 0.0)
    score = mean(spread_scores) if spread_scores else None
    flags = calendar_flags(as_of)
    twenty_day_changes = [item["change_20d_bps"] for item in metrics.values()
                          if item.get("change_20d_bps") is not None]
    return component(
        "Funding Stress", score, direction_value=direction(
            mean(twenty_day_changes) if twenty_day_changes else None),
        metrics={**metrics, "calendar_flags": flags}, observations=source_rows,
        assumptions=["Spread stress uses persistence plus rolling percentile, not a single hard threshold."],
        limitations=["Reference lines such as +5bp are context only, not validated crisis triggers.",
                     "Quarter/month/year-end flags identify possible calendar noise rather than remove observations."],
    )
