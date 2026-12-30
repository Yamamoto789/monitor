"""Point-in-time macro snapshots and descriptive outcome validation."""

from __future__ import annotations

import math
from statistics import mean, pstdev

from data_sources.publication import is_available_at
from macro.composite import build_macro_snapshot


BUCKETS = ((0, 25), (25, 50), (50, 75), (75, 100.000001))


def build_daily_macro_snapshots(series: dict[str, list[dict]], price_bars: list[dict],
                                *, volatility: dict | None = None,
                                srf_rows: list[dict] | None = None,
                                japan: dict | None = None) -> list[dict]:
    snapshots = []
    for bar in sorted(price_bars, key=lambda row: row["date"]):
        day = bar["date"]
        snapshot = build_macro_snapshot(series=series, volatility=volatility, srf_rows=srf_rows,
                                        japan=japan, as_of=day, fetch_public=False)
        components = snapshot["components"]
        yen = components["yen_carry"]
        yen_parts = yen.get("subcomponents", {})
        snapshots.append({
            "schema_version": "macro-pit-snapshot/1.0", "date": day, "published_at": day,
            "spot": bar.get("close"), "macro_stress": snapshot.get("score"),
            "funding_stress": components["funding_stress"].get("score"),
            "reserve_scarcity": components["reserve_scarcity"].get("score"),
            "fed_liquidity_trend": components["fed_liquidity_proxy"].get("score"),
            "vol_term_stress": components["volatility_term"].get("score"),
            "rate_stress": components["rates_stress"].get("score"),
            "dollar_stress": components["dollar_stress"].get("score"),
            "yen_carry_stress": components["yen_carry"].get("score"),
            "yen_fx_stress": yen_parts.get("fx", {}).get("score"),
            "yen_funding_stress": yen_parts.get("funding", {}).get("score"),
            "yen_duration_stress": yen_parts.get("duration", {}).get("score"),
            "yen_resonance_stress": yen_parts.get("resonance", {}).get("score"),
            "yen_volatility_stress": yen_parts.get("resonance", {}).get("normalized_inputs", {}).get("S_Volatility"),
            "yen_confidence": yen.get("confidence"),
            "confidence": snapshot["confidence"], "status": snapshot["status"],
        })
    return snapshots


def backtest_macro_scores(snapshot_rows: list[dict], price_bars: list[dict], *,
                          usdjpy_bars: list[dict] | None = None,
                          ust_yield_bars: list[dict] | None = None,
                          high_threshold: float = 50) -> dict:
    bars = sorted(price_bars, key=lambda row: row["date"])
    positions = {row["date"]: index for index, row in enumerate(bars)}
    fx_by_date = {row["date"]: row for row in (usdjpy_bars or [])}
    ust_by_date = {row["date"]: row for row in (ust_yield_bars or [])}
    outcomes: list[dict] = []
    rejected = 0
    for row in snapshot_rows:
        day, score = row.get("date"), row.get("macro_stress")
        index = positions.get(day)
        if not day or score is None or index is None or index + 20 >= len(bars):
            continue
        if not is_available_at(row.get("available_at") or row.get("published_at") or day, day):
            rejected += 1
            continue
        start = float(bars[index]["close"])
        future = bars[index + 1:index + 21]
        returns = [math.log(float(bars[position]["close"]) / float(bars[position - 1]["close"]))
                   for position in range(index + 1, index + 21)]
        outcome = {
            "score": float(score), "return_1d": (float(future[0]["close"]) / start - 1) * 100,
            "return_5d": (float(future[4]["close"]) / start - 1) * 100,
            "return_20d": (float(future[-1]["close"]) / start - 1) * 100,
            "rv_5d": pstdev(returns[:5]) * math.sqrt(252) * 100,
            "max_drawdown_5d": min(float(item["low"]) / start - 1 for item in future[:5]) * 100,
            "rv_20d": pstdev(returns) * math.sqrt(252) * 100,
            "max_drawdown_20d": min(float(item["low"]) / start - 1 for item in future) * 100,
            "tail_event": min(returns[:5]) <= math.log(.98),
            "yen_carry_stress": row.get("yen_carry_stress"),
            "yen_fx_stress": row.get("yen_fx_stress"),
            "yen_funding_stress": row.get("yen_funding_stress"),
            "yen_duration_stress": row.get("yen_duration_stress"),
            "yen_volatility_stress": row.get("yen_volatility_stress"),
        }
        if day in fx_by_date:
            fx_dates = sorted(fx_by_date)
            fx_index = fx_dates.index(day)
            fx_start = float(fx_by_date[day]["close"])
            for horizon in (1, 5, 20):
                outcome[f"usdjpy_return_{horizon}d"] = ((float(fx_by_date[fx_dates[fx_index + horizon]]["close"]) / fx_start - 1) * 100
                                                         if fx_index + horizon < len(fx_dates) else None)
        if day in ust_by_date:
            ust_dates = sorted(ust_by_date)
            ust_index = ust_dates.index(day)
            if ust_index + 5 < len(ust_dates):
                start_row, end_row = ust_by_date[day], ust_by_date[ust_dates[ust_index + 5]]
                start_yield = start_row.get("yield", start_row.get("close"))
                end_yield = end_row.get("yield", end_row.get("close"))
                if start_yield is not None and end_yield is not None:
                    outcome["ust_duration_pnl_proxy_5d_pct"] = -8.0 * (float(end_yield) - float(start_yield))
        outcomes.append(outcome)
    summaries = []
    for low, high in BUCKETS:
        sample = [row for row in outcomes if low <= row["score"] < high]
        summaries.append({"bucket": f"{low}–{int(min(high, 100))}", "observations": len(sample),
                          **{field: mean(row[field] for row in sample) if sample else None
                             for field in ("return_1d", "return_5d", "return_20d", "rv_5d", "rv_20d", "max_drawdown_5d", "max_drawdown_20d")},
                          "tail_event_frequency": mean(row["tail_event"] for row in sample) if sample else None})
    def interaction_state(row: dict) -> str:
        fx = row.get("yen_fx_stress") is not None and row["yen_fx_stress"] >= high_threshold
        funding = row.get("yen_funding_stress") is not None and row["yen_funding_stress"] >= high_threshold
        duration = row.get("yen_duration_stress") is not None and row["yen_duration_stress"] >= high_threshold
        volatility = row.get("yen_volatility_stress") is not None and row["yen_volatility_stress"] >= high_threshold
        if fx and duration and volatility:
            return "HIGH_FX_DURATION_VOLATILITY"
        if fx and funding:
            return "HIGH_FX_FUNDING"
        if fx and duration:
            return "HIGH_FX_DURATION"
        if fx:
            return "HIGH_FX_ONLY"
        if duration:
            return "HIGH_DURATION_ONLY"
        if funding:
            return "HIGH_FUNDING_ONLY"
        return "OTHER"

    interactions = []
    for state in ("HIGH_FX_ONLY", "HIGH_DURATION_ONLY", "HIGH_FUNDING_ONLY", "HIGH_FX_DURATION",
                  "HIGH_FX_FUNDING", "HIGH_FX_DURATION_VOLATILITY", "OTHER"):
        sample = [row for row in outcomes if interaction_state(row) == state]
        interactions.append({"state": state, "observations": len(sample),
                             "next_5d_return": mean(row["return_5d"] for row in sample) if sample else None,
                             "next_20d_realized_volatility": mean(row["rv_20d"] for row in sample) if sample else None,
                             "tail_event_frequency": mean(row["tail_event"] for row in sample) if sample else None})
    return {"status": "AVAILABLE" if outcomes else "UNAVAILABLE", "observations": len(outcomes),
            "rejected_lookahead_rows": rejected, "buckets": summaries,
            "yen_carry_interaction_states": interactions,
            "calibration_status": "DESCRIPTIVE_ONLY_NOT_PREDICTIVE_PROBABILITY",
            "threshold_policy": {"high_threshold": high_threshold,
                                 "optimization": "FIXED_IN_ADVANCE_NOT_FULL_SAMPLE_OPTIMIZED"},
            "core_question": "Does Macro Stress add tail/vol information conditional on high Mechanical Risk?",
            "conditional_test_status": "REQUIRES_MATCHED_PRODUCTION_MECHANICAL_PIT_HISTORY"}
