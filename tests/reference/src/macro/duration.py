"""Reusable, position-honest DV01 and standardized duration-shock engine."""

from __future__ import annotations

from macro.core import clamp, direction, level, percentile, pit, zscore


def standardized_dv01(market_value: float, modified_duration: float) -> float:
    """Dollar value change for a one-basis-point yield move."""
    return float(modified_duration) * float(market_value) * 0.0001


def duration_pnl(dv01: float, yield_change_bp: float) -> float:
    """First-order duration P&L; positive yield changes hurt long duration."""
    return -float(dv01) * float(yield_change_bp)


def duration_percentage_shock(modified_duration: float, yield_change_decimal: float) -> float:
    """Notional-independent first-order price return approximation."""
    return -float(modified_duration) * float(yield_change_decimal)


def _history_changes(values: list[float], sessions: int) -> list[float]:
    return [(values[index] - values[index - sessions]) * 100
            for index in range(sessions, len(values))]


def calculate_duration_instrument(
    rows: list[dict], as_of: str, *, instrument_id: str, market: str, maturity: str,
    modified_duration: float, benchmark_notional: float, horizons: list[int],
    horizon_weights: dict[str, float], history_limit: int,
    loss_direction_multiplier: float = 1.0, gain_direction_multiplier: float = 0.2,
) -> dict:
    """Calculate yield shocks, standardized DV01/P&L and a duration-loss stress score."""
    eligible = pit(rows, as_of)
    values = [float(row["value"]) for row in eligible if row.get("value") is not None]
    latest = eligible[-1] if eligible else None
    base: dict = {
        "id": instrument_id, "market": market, "maturity": maturity,
        "status": "UNAVAILABLE", "score": None, "level": "UNAVAILABLE",
        "current_yield_pct": values[-1] if values else None,
        "modified_duration": float(modified_duration),
        "duration_method": "CONFIGURED_POINT_IN_TIME_PROXY_NOT_HISTORICAL_INSTRUMENT_DURATION",
        "benchmark_notional_usd": float(benchmark_notional),
        "standardized_dv01_usd_per_bp": standardized_dv01(benchmark_notional, modified_duration),
        "shocks": {}, "observation": latest,
        "limitations": [
            "Modified duration is a documented configurable proxy, not a point-in-time instrument duration history.",
            "Standardized P&L is per benchmark notional and is not an estimate of any fund's actual loss or selling."
        ],
    }
    if not values:
        return base
    scores = {}
    for horizon in horizons:
        if len(values) <= horizon:
            continue
        changes = _history_changes(values, horizon)
        change_bp = changes[-1]
        price_shock = duration_percentage_shock(modified_duration, change_bp / 10000)
        loss_magnitude = max(0.0, -price_shock)
        loss_history = [max(0.0, -duration_percentage_shock(modified_duration, item / 10000))
                        for item in changes[-history_limit:]]
        rank = percentile(loss_magnitude, loss_history)
        raw_score = rank if rank is not None else None
        multiplier = loss_direction_multiplier if price_shock < 0 else gain_direction_multiplier
        stress_score = clamp(raw_score * multiplier) if raw_score is not None else None
        scores[str(horizon)] = stress_score
        base["shocks"][f"{horizon}d"] = {
            "yield_change_bp": change_bp,
            "standardized_pnl_usd": duration_pnl(base["standardized_dv01_usd_per_bp"], change_bp),
            "percentage_duration_shock": price_shock,
            "percentage_duration_shock_pct": price_shock * 100,
            "loss_percentile": rank,
            "z_score": zscore(change_bp, changes[-history_limit:]),
            "direction": direction(change_bp),
            "stress_score": stress_score,
            "history_observations": len(changes[-history_limit:]),
        }
    available = {key: value for key, value in scores.items() if value is not None}
    denominator = sum(float(horizon_weights.get(key, 0)) for key in available)
    score = (sum(value * float(horizon_weights[key]) for key, value in available.items()) / denominator
             if denominator else None)
    base.update({"status": "AVAILABLE" if score is not None else "PARTIAL", "score": score,
                 "level": level(score), "direction": direction(
                     base["shocks"].get("5d", base["shocks"].get("1d", {})).get("yield_change_bp")),
                 "completeness": len(available) / len(horizons)})
    return base


def aggregate_duration_market(instruments: list[dict], maturity_weights: dict[str, float],
                              *, market: str) -> dict:
    available = [item for item in instruments if item.get("score") is not None]
    configured = sum(float(maturity_weights.get(item["maturity"], 0)) for item in instruments)
    denominator = sum(float(maturity_weights.get(item["maturity"], 0)) for item in available)
    score = (sum(float(item["score"]) * float(maturity_weights[item["maturity"]])
                 for item in available) / denominator if denominator else None)
    shock_rows = [item for item in available if item.get("shocks", {}).get("5d")]
    shock_denominator = sum(float(maturity_weights.get(item["maturity"], 0)) for item in shock_rows)
    duration_shock_5d_pct = (sum(float(item["shocks"]["5d"]["percentage_duration_shock_pct"])
                                 * float(maturity_weights[item["maturity"]]) for item in shock_rows)
                             / shock_denominator if shock_denominator else None)
    return {
        "id": f"{market}_duration", "market": market.upper(),
        "status": "AVAILABLE" if len(available) == len(instruments) else "PARTIAL" if available else "UNAVAILABLE",
        "score": score, "level": level(score), "instruments": instruments,
        "duration_shock_5d_pct": duration_shock_5d_pct,
        "completeness": denominator / configured if configured else 0.0,
        "configured_maturity_weights": maturity_weights,
        "available_maturities": [item["maturity"] for item in available],
        "missing_maturities": [item["maturity"] for item in instruments if item not in available],
        "standardized_only": True,
    }


def cross_market_duration_dislocation(ust: dict, jgb: dict) -> dict:
    us = ust.get("score")
    jp = jgb.get("score")
    us_shock = ust.get("duration_shock_5d_pct")
    jp_shock = jgb.get("duration_shock_5d_pct")
    return {
        "name": "Cross-Market Duration Dislocation", "position_direction": None,
        "ust_duration_stress": us, "jgb_duration_stress": jp,
        "ust_duration_shock_5d_pct": us_shock, "jgb_duration_shock_5d_pct": jp_shock,
        "relative_duration_shock": (float(us_shock) - float(jp_shock)
                                    if us_shock is not None and jp_shock is not None else None),
        "status": "AVAILABLE" if us is not None and jp is not None else "PARTIAL" if us is not None or jp is not None else "UNAVAILABLE",
        "semantics": "DV01-normalized stress comparison; not portfolio P&L and no trade direction is assumed.",
    }


def calculate_portfolio_mode(portfolio: dict | None, yield_change_bp: float | None = None,
                             fx_return: float | None = None) -> dict:
    required = {"market_value", "dv01", "nav", "leverage", "currency", "hedge_ratio"}
    if not portfolio:
        return {"active": False, "status": "INACTIVE_REQUIRES_EXPLICIT_INPUT",
                "required_fields": sorted(required), "actual_loss_claim": False}
    missing = sorted(required - set(portfolio))
    if missing:
        return {"active": False, "status": "INVALID_MISSING_EXPLICIT_INPUT", "missing_fields": missing,
                "required_fields": sorted(required), "actual_loss_claim": False}
    pnl = duration_pnl(float(portfolio["dv01"]), yield_change_bp) if yield_change_bp is not None else None
    nav = float(portfolio["nav"])
    exposure = float(portfolio["market_value"]) * float(portfolio["leverage"])
    fx_pnl = exposure * float(fx_return) * (1 - float(portfolio["hedge_ratio"])) if fx_return is not None else None
    return {"active": True, "status": "AVAILABLE", "input_source": "USER_SUPPLIED_EXPLICIT",
            "estimated_duration_pnl": pnl, "duration_loss_to_nav": pnl / nav if pnl is not None and nav else None,
            "fx_pnl_proxy": fx_pnl, "actual_loss_claim": False,
            "semantics": "Estimate for the explicit user-supplied portfolio only; not an industry or hedge-fund flow estimate."}
