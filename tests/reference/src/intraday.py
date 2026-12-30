"""Cross-market intraday outlook built from the normalized option chain.

Every fallback, dealer-position assumption and probability scope is named in
the output.  Missing market context stays unavailable rather than being filled
with invented values.
"""

from __future__ import annotations

import math

from intraday_simulation import (
    level_probabilities,
    simulate_paths,
    summarize_paths,
    touch_monotonicity_errors,
)
from market_calendar import remaining_session_horizon, session_status, year_fraction_to_expiry
from volatility import (
    realized_volatility_from_context,
    select_annual_volatility,
    volatility_risk_premium,
)


def _mid(option: dict) -> float | None:
    bid, ask = option.get("bid"), option.get("ask")
    if isinstance(bid, (int, float)) and isinstance(ask, (int, float)) and bid >= 0 and ask >= bid:
        return (bid + ask) / 2.0
    return None


def _nearest_expiration(options: list[dict], timestamp: str, market: str) -> str | None:
    active = {
        option["expiration"] for option in options
        if option.get("expiration")
        and year_fraction_to_expiry(timestamp, option["expiration"], market) > 0
    }
    return min(active) if active else None


def _straddle_move(normalized: dict, expiration: str, horizon_years: float) -> tuple[float | None, dict]:
    spot = normalized["underlying_price"]
    rows = [option for option in normalized["options"] if option.get("expiration") == expiration]
    strikes = sorted({option["strike"] for option in rows})
    if not strikes:
        return None, {"method": "unavailable", "reason": "no active expiry"}
    strike = min(strikes, key=lambda value: abs(value - spot))
    call = next((option for option in rows if option["strike"] == strike and option["type"] == "call"), None)
    put = next((option for option in rows if option["strike"] == strike and option["type"] == "put"), None)
    call_mid, put_mid = _mid(call or {}), _mid(put or {})
    if call_mid is None or put_mid is None:
        return None, {"method": "volatility_sqrt_time", "reason": "ATM executable call/put mids unavailable"}
    raw_move = call_mid + put_mid
    quote_unit = "underlying_currency"
    if normalized["market"] == "CRYPTO" and raw_move < 10:
        raw_move *= spot
        quote_unit = "coin_premium_converted_by_spot"
    expiry_years = year_fraction_to_expiry(normalized["timestamp"], expiration, normalized["market"])
    if expiry_years <= 0:
        return None, {"method": "volatility_sqrt_time", "reason": "expiry has no remaining time"}
    scaled = raw_move * math.sqrt(min(horizon_years / expiry_years, 1.0))
    if not 0 < scaled < spot:
        return None, {"method": "volatility_sqrt_time", "reason": "ATM straddle scale is implausible"}
    return scaled, {
        "method": "atm_straddle_scaled_to_session",
        "atm_strike": strike,
        "raw_straddle": round(raw_move, 6),
        "quote_unit": quote_unit,
        "expiry_years": expiry_years,
    }


def _session_context(normalized: dict) -> dict:
    context = normalized.get("context", {})
    session = context.get("session") if isinstance(context.get("session"), dict) else {}
    return {
        "high": session.get("high", context.get("session_high")),
        "low": session.get("low", context.get("session_low")),
        "close": session.get("close"),
        "previous_close": session.get("previous_close", context.get("previous_close")),
    }


def _pivot_rows(
    high: float | None, low: float | None, close: float | None, *, prefix: str, level_type: str
) -> list[dict]:
    if high is None or low is None or close is None:
        return []
    if not all(isinstance(value, (int, float)) and value > 0 for value in (high, low, close)) or high < low:
        return []
    pivot = (high + low + close) / 3.0
    rows = [
        ("S2", pivot - (high - low)),
        ("S1", 2 * pivot - high),
        ("Pivot", pivot),
        ("R1", 2 * pivot - low),
        ("R2", pivot + (high - low)),
    ]
    return [
        {"label": f"{prefix} {label}", "type": level_type, "price": round(price, 4)}
        for label, price in rows
    ]


def build_pivots(normalized: dict, levels: list[dict]) -> dict:
    prior = normalized.get("context", {}).get("prior_session") or {}
    traditional = _pivot_rows(
        prior.get("high"), prior.get("low"), prior.get("close"),
        prefix="Prior", level_type="prior_session_pivot",
    )
    session = _session_context(normalized)
    dynamic = _pivot_rows(
        session["high"], session["low"], session["previous_close"],
        prefix="Intraday", level_type="intraday_dynamic_pivot",
    )
    option_levels = [
        {"label": level.get("label") or level.get("type"), "type": level.get("type"), "price": level.get("price")}
        for level in levels if isinstance(level.get("price"), (int, float))
    ]
    return {
        "traditional": traditional,
        "intraday_dynamic": dynamic,
        "option_derived": option_levels,
        "prior_session_available": bool(traditional),
        "intraday_dynamic_available": bool(dynamic),
    }


def _probability_levels(levels: list[dict], pivots: dict, session: dict) -> list[dict]:
    rows = list(levels) + pivots["traditional"] + pivots["intraday_dynamic"]
    if isinstance(session["high"], (int, float)):
        rows.append({"label": "Session high", "type": "session_high", "price": session["high"]})
    if isinstance(session["low"], (int, float)):
        rows.append({"label": "Session low", "type": "session_low", "price": session["low"]})
    unique = {}
    for row in rows:
        price = row.get("price")
        if isinstance(price, (int, float)) and price > 0:
            unique[(row.get("type"), row.get("label"), float(price))] = row
    return list(unique.values())


def _dealer_regime(exposure: dict | None) -> str:
    if not exposure or exposure.get("dealer_position_model") == "unsigned_absolute_gamma":
        return "unavailable"
    total = exposure.get("total_gex_usd_per_pct")
    if not isinstance(total, (int, float)):
        return "unavailable"
    if total > 0:
        return "long"
    if total < 0:
        return "short"
    return "neutral"


def _already_touched(price: float, session: dict) -> bool | None:
    high, low = session["high"], session["low"]
    if not isinstance(high, (int, float)) or not isinstance(low, (int, float)) or high < low:
        return None
    return low <= price <= high


def _validate_outlook(outlook: dict, spot: float) -> dict:
    errors = []
    range_90, range_50 = outlook.get("range_90"), outlook.get("range_50")
    if not (isinstance(range_90, (tuple, list)) and isinstance(range_50, (tuple, list))
            and len(range_90) == len(range_50) == 2 and range_90[0] <= range_50[0] <= range_50[1] <= range_90[1]):
        errors.append("50% range must be nested inside the 90% range")
    for row in outlook.get("level_probabilities", []):
        for key in ("close_above_probability", "close_below_probability", "touch_probability"):
            if not 0.0 <= row[key] <= 1.0:
                errors.append(f"{row['label']} {key} is outside [0, 1]")
    errors.extend(touch_monotonicity_errors(spot, outlook.get("level_probabilities", [])))
    return {
        "status": "passed" if not errors else "failed",
        "valid": not errors,
        "errors": errors,
        "checks": ["range nesting", "probability bounds", "touch-distance monotonicity"],
    }


def _key_observations(outlook: dict, regime: str) -> list[str]:
    observations = [
        f"日內波動率採用 {outlook['volatility']['implied_source']}。",
        f"Dealer gamma regime 為 {regime}；模擬波動率倍率 {outlook['simulation']['regime_vol_scale']:.2f}。",
    ]
    premium = outlook["volatility"].get("iv_minus_rv")
    if premium is not None:
        relation = "高於" if premium >= 0 else "低於"
        observations.append(f"IV {relation} RV {abs(premium):.2%}，variance spread 已一併輸出供校準。")
    touched = [row for row in outlook["level_probabilities"] if row["already_touched_in_session"] is True]
    if touched:
        observations.append(f"目前已有 {len(touched)} 個列示價位在本交易日高低區間內被觸及。")
    return observations


def _post_close_review(normalized: dict, session: dict, session_status_row: dict) -> dict:
    """Build an honest close-only result without rerunning a zero-horizon model."""
    source_metadata = normalized.get("context", {}).get("source_metadata", {})
    analysis_price = source_metadata.get("analysis_price") or {}
    session_close = source_metadata.get("session_close") or {}
    reported_close = session.get("close")
    uses_regular_close = (
        isinstance(reported_close, (int, float))
        and not isinstance(reported_close, bool)
        and reported_close > 0
    )
    close = reported_close if uses_regular_close else normalized.get("underlying_price")
    close_source = session_close if uses_regular_close else analysis_price
    previous_close = session.get("previous_close")
    change_points = (
        close - previous_close
        if isinstance(close, (int, float)) and isinstance(previous_close, (int, float))
        else None
    )
    change_percent = (
        change_points / previous_close
        if change_points is not None and previous_close is not None and previous_close > 0
        else None
    )
    return {
        "status": "close_only",
        "session_date": session_status_row.get("session_date"),
        "snapshot_timestamp": normalized.get("timestamp"),
        "actual": {
            "close": round(close, 6) if isinstance(close, (int, float)) else None,
            "high": session.get("high"),
            "low": session.get("low"),
            "previous_close": previous_close,
            "change_points": round(change_points, 6) if change_points is not None else None,
            "change_percent": round(change_percent, 8) if change_percent is not None else None,
            "source": close_source.get("kind") or "post_close_underlying_snapshot",
            "source_field": close_source.get("source_field") or "underlying_price",
            "label": close_source.get("label") or "收盤快照價",
        },
        "forecast": {
            "available": False,
            "status": "not_matched",
            "message": "今日沒有可結算的收盤前日內預測快照。",
        },
        "message": "今日交易已結束；收盤價僅用於結果標記與模型校準，不重新生成零時間跨度的日內概率。",
    }


def build_intraday_outlook(
    normalized: dict, levels: list[dict], params: dict, exposure: dict | None = None
) -> dict:
    market = normalized["market"]
    timestamp = normalized["timestamp"]
    session_status_row = session_status(timestamp, market)
    session_market = _session_context(normalized)
    horizon_metadata = remaining_session_horizon(timestamp, market)
    horizon = horizon_metadata["years"]
    expiration = _nearest_expiration(normalized["options"], timestamp, market)
    warnings: list[str] = []
    pivots = build_pivots(normalized, levels)
    base = {
        "status": "available",
        "session": {**session_status_row, "high": session_market["high"], "low": session_market["low"],
                    "close": session_market["close"],
                    "previous_close": session_market["previous_close"]},
        "nearest_expiration": expiration,
        "time_horizon": horizon_metadata,
        "pivots": pivots,
        "assumptions": [
            "constant volatility over the remaining session",
            "zero drift baseline unless simulation config says otherwise",
            "future touch is first passage after snapshot and is separate from already-touched session status",
            "path time uses the same ACT/365 clock as option expiry; intraday variance seasonality is not calibrated",
            session_status_row.get("calendar_limit"),
        ],
        "warnings": warnings,
    }
    if horizon <= 0:
        result: dict = {
            **base,
            "status": "unavailable",
            "reason": "regular session has closed or market is not open",
            "model_validation": {"status": "not_run", "valid": None, "errors": []},
        }
        if session_status_row.get("state") == "closed":
            result["post_close_review"] = _post_close_review(
                normalized, session_market, session_status_row)
        return result
    analysis_price = (
        normalized.get("context", {}).get("source_metadata", {}).get("analysis_price") or {}
    )
    if analysis_price.get("intraday_eligible") is False:
        return {
            **base,
            "status": "unavailable",
            "reason": (
                f"analysis price is {analysis_price.get('label') or analysis_price.get('kind')}; "
                "an intraday/current quote is required"
            ),
            "model_validation": {"status": "not_run", "valid": None, "errors": []},
        }
    if expiration is None:
        return {**base, "status": "unavailable", "reason": "no active option expiration",
                "model_validation": {"status": "not_run", "valid": None, "errors": []}}

    vol_input = select_annual_volatility(normalized, expiration)
    annual_vol = vol_input["annualized_iv"]
    if annual_vol is None:
        return {**base, "status": "unavailable", "reason": "no ATM IV, VIX1D or VIX volatility input",
                "volatility": {"implied_source": "unavailable"},
                "model_validation": {"status": "not_run", "valid": None, "errors": []}}

    implied_move, move_meta = _straddle_move(normalized, expiration, horizon)
    if implied_move is None:
        implied_move = normalized["underlying_price"] * annual_vol * math.sqrt(horizon)
        move_meta = {**move_meta, "annualized_volatility": annual_vol}

    config = params["simulation"]
    regime = _dealer_regime(exposure)
    scale = config.get("regime_vol_scale", {}).get(regime, 1.0)
    effective_vol = annual_vol * scale
    paths = simulate_paths(
        normalized["underlying_price"], effective_vol, horizon,
        paths=config["paths"], steps=config["steps"], seed=config["seed"],
        model=config["model"], annual_drift=config["annual_drift"],
        ou_strength=config.get("ou_strength", 6.0),
    )
    summary = summarize_paths(paths)
    probability_levels = _probability_levels(levels, pivots, session_market)
    probabilities = level_probabilities(normalized["underlying_price"], probability_levels, paths)
    for row in probabilities:
        row["already_touched_in_session"] = _already_touched(row["price"], session_market)
        row["future_touch_probability"] = row["touch_probability"]
    rv, rv_source = realized_volatility_from_context(normalized)
    rv_metadata = ((normalized.get("context") or {}).get("source_metadata") or {}).get(
        "realized_close_history")
    premium = volatility_risk_premium(annual_vol, rv)

    outlook = {
        **base,
        "annualized_atm_iv": round(annual_vol, 6),
        "remaining_session_years": horizon,
        "implied_move": {
            "points": round(implied_move, 4),
            "percent": round(implied_move / normalized["underlying_price"], 6),
            **move_meta,
            "hierarchy": [
                "ATM executable straddle scaled by time",
                "inverse-distance nearest-expiry ATM IV × sqrt(time)",
                "VIX1D × sqrt(time)",
                "VIX × sqrt(time)",
            ],
        },
        "volatility": {
            "implied_annualized": round(annual_vol, 6),
            "implied_source": vol_input["source"],
            "fallback_used": vol_input["fallback"],
            "realized_annualized": round(rv, 6) if rv is not None else None,
            "realized_source": rv_source,
            "realized_metadata": rv_metadata,
            "iv_minus_rv": round(premium["iv_minus_rv"], 6) if premium["iv_minus_rv"] is not None else None,
            "variance_spread": round(premium["variance_spread"], 6) if premium["variance_spread"] is not None else None,
        },
        "range_90": summary["range_90"],
        "range_50": summary["range_50"],
        "median_close": summary["median_close"],
        "most_likely_close": summary["most_likely_close"],
        "most_likely_method": summary["most_likely_method"],
        "terminal_distribution": summary["terminal_distribution"],
        "cone": summary["cone"],
        "level_probabilities": probabilities,
        "simulation": {
            "model": config["model"], "paths": config["paths"], "steps": config["steps"],
            "seed": config["seed"], "annual_drift": config["annual_drift"],
            "annual_vol_input": round(annual_vol, 6), "effective_annual_vol": round(effective_vol, 6),
            "dealer_gamma_regime": regime, "regime_vol_scale": scale,
            "time_scale": horizon_metadata,
        },
    }
    outlook["model_validation"] = _validate_outlook(outlook, normalized["underlying_price"])
    if not outlook["model_validation"]["valid"]:
        warnings.extend(outlook["model_validation"]["errors"])
    outlook["key_observations"] = _key_observations(outlook, regime)
    return outlook
