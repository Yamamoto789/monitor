"""Native public-proxy engine for the unified mechanical-flow dashboard.

The output deliberately describes direction, pressure, triggers and resonance.
It never turns public proxies into proprietary CTA notional or Prime Book leverage.
"""

from __future__ import annotations

import json
import math
import os
import tempfile
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime, timezone
from pathlib import Path
from statistics import mean, pstdev

from data_sources.mechanical_flow_prices import fetch_daily
from data_sources.leveraged_etf import (calculate_leveraged_etf,
                                        enrich_underlying_market_context,
                                        leveraged_etf_methodology,
                                        load_leveraged_etf_provider)
from mechanical_flow_backtest import backtest_mechanical_scores
from momentum_rotation import build_rotation_engine, momentum_coverage


CONFIG_DIR = Path(__file__).resolve().parent.parent / "config"
SNAPSHOT_PATH = Path(__file__).resolve().parent.parent / "runtime" / "mechanical_flow_last_success.json"


def read_last_successful_snapshot(path: Path = SNAPSHOT_PATH) -> dict | None:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(payload, dict) or not payload.get("cta"):
        return None
    for row in (payload.get("data_quality") or {}).get("indicators") or []:
        if row.get("indicator") in {"Momentum 2.0", "Momentum 3.0"}:
            row["indicator"] = "Momentum"
    return payload


def persist_successful_snapshot(payload: dict, path: Path = SNAPSHOT_PATH) -> None:
    """Atomically retain the last real snapshot for provider-outage degradation."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=path.parent,
                                     prefix=path.name + ".", suffix=".tmp",
                                     delete=False) as handle:
        json.dump(payload, handle, ensure_ascii=False)
        handle.write("\n")
        temporary = Path(handle.name)
    temporary.replace(path)


def _clamp(value: float, low: float = 0.0, high: float = 100.0) -> float:
    return min(high, max(low, value))


def _percentile(value: float, sample: list[float]) -> float | None:
    clean = sorted(float(item) for item in sample if item is not None and math.isfinite(float(item)))
    if not clean:
        return None
    return 100 * (sum(item < value for item in clean) + .5 * sum(item == value for item in clean)) / len(clean)


def _zscore(value: float, sample: list[float]) -> float:
    clean = [float(item) for item in sample if item is not None and math.isfinite(float(item))]
    return (value - mean(clean)) / pstdev(clean) if len(clean) > 1 and pstdev(clean) else 0.0


def _weighted(values: dict[str, float | None], weights: dict[str, float]) -> tuple[float | None, list[str]]:
    available = {name: value for name, value in values.items() if value is not None and name in weights}
    denominator = sum(weights[name] for name in available)
    missing = [name for name in weights if values.get(name) is None]
    if not denominator:
        return None, missing
    return _clamp(sum(float(value) * weights[name] for name, value in available.items()) / denominator), missing


def _pressure_state(signal: float) -> str:
    if signal <= -.6:
        return "HIGH SELL"
    if signal <= -.2:
        return "MODERATE SELL"
    if signal < .2:
        return "NEUTRAL"
    if signal < .6:
        return "MODERATE BUY"
    return "HIGH BUY"


def _cta_horizon(prices: list[float], horizon: int, k: float, vol_floor: float) -> dict:
    if len(prices) <= horizon or any(value <= 0 for value in prices):
        raise ValueError(f"CTA {horizon}-day horizon requires {horizon + 1} positive closes")
    window = prices[-(horizon + 1):]
    returns = [math.log(window[index] / window[index - 1]) for index in range(1, len(window))]
    realized_vol = pstdev(returns) * math.sqrt(252) if len(returns) > 1 else 0.0
    trigger = window[0]
    trend = math.log(window[-1] / trigger) / max(realized_vol, vol_floor)
    signal = math.tanh(k * trend)
    return {
        "horizon": horizon,
        "signal": signal,
        "sign": "LONG" if signal > .05 else "SHORT" if signal < -.05 else "NEUTRAL",
        "trigger": trigger,
        "distance_to_trigger_pct": (trigger / window[-1] - 1) * 100,
        "annualized_realized_volatility": realized_vol,
    }


def calculate_cta(prices: list[float], params: dict) -> dict:
    horizons = {
        name: _cta_horizon(prices, int(days), float(params["k"]), float(params["vol_floor"]))
        for name, days in params["horizons"].items()
    }
    signal = sum(horizons[name]["signal"] * float(params["weights"][name]) for name in horizons)
    nearest_name, nearest = min(
        horizons.items(), key=lambda item: abs(item[1]["distance_to_trigger_pct"]))
    bearish = [name for name, item in horizons.items() if item["sign"] == "SHORT"]
    return {
        "spot": prices[-1], "aggregate_signal": signal,
        "sell_pressure_score": (1 - signal) * 50, "state": _pressure_state(signal),
        "horizons": horizons,
        "bearish_horizons": bearish,
        "bearish_horizon_count": len(bearish),
        "nearest_trigger": {
            "horizon": nearest_name,
            "level": nearest["trigger"],
            "distance_pct": nearest["distance_to_trigger_pct"],
            "side": "BELOW_SPOT" if nearest["trigger"] < prices[-1] else
                    "ABOVE_SPOT" if nearest["trigger"] > prices[-1] else "AT_SPOT",
        },
        "methodology": "Public CTA proxy: weighted 21/63/252-day volatility-normalized time-series momentum",
        "methodology_details": {
            "formulae": [
                {"id": "log_return", "expression": "r_t = ln(P_t / P_(t-1))", "units": "log return"},
                {"id": "realized_volatility", "expression": "RV_h = std(r_t over h sessions) * sqrt(252)", "units": "annualized volatility"},
                {"id": "trigger", "expression": "Trigger_h = P_(t-h)", "units": "index points"},
                {"id": "trend", "expression": "Trend_h = ln(P_t / Trigger_h) / max(RV_h, VolFloor)", "units": "normalized trend"},
                {"id": "horizon_signal", "expression": "Signal_h = tanh(k * Trend_h)", "units": "-1 to +1"},
                {"id": "aggregate_signal", "expression": "CTA Signal = sum(ConfigWeight_h * Signal_h)", "units": "-1 to +1"},
                {"id": "sell_pressure", "expression": "CTA Sell Pressure = (1 - CTA Signal) * 50", "units": "0-100"},
                {"id": "trigger_distance", "expression": "Distance to Trigger = (Trigger / Spot - 1) * 100", "units": "%"},
            ],
            "parameters": {
                "horizons": dict(params["horizons"]), "weights": dict(params["weights"]),
                "k": float(params["k"]), "vol_floor": float(params["vol_floor"]),
            },
            "calibration_status": "HEURISTIC_UNCALIBRATED",
        },
    }


def cta_scenarios(prices: list[float], params: dict) -> list[dict]:
    base = calculate_cta(prices, params)
    rows = []
    for shock in params["scenarios"]:
        scenario = calculate_cta(prices[:-1] + [prices[-1] * (1 + shock)], params)
        crossed = [name for name, item in base["horizons"].items()
                   if prices[-1] >= item["trigger"] > prices[-1] * (1 + shock)]
        rows.append({"scenario_pct": shock * 100, "spot": scenario["spot"],
                     "state": scenario["state"], "sell_pressure_score": scenario["sell_pressure_score"],
                     "aggregate_signal": scenario["aggregate_signal"], "triggers_crossed": crossed})
    return rows


def _common_dates(series: dict[str, dict[str, float]]) -> list[str]:
    return sorted(set.intersection(*(set(history) for history in series.values()))) if series else []


def _momentum_rank(series: dict[str, dict[str, float]], dates: list[str], index: int,
                   lookback: int, skip: int, quantile: float) -> tuple[list[str], list[str]]:
    scores = {ticker: history[dates[index - skip]] / history[dates[index - lookback]] - 1
              for ticker, history in series.items()}
    ordered = sorted(scores, key=scores.get)
    size = max(1, int(len(ordered) * quantile))
    return ordered[-size:], ordered[:size]


def calculate_momentum(series: dict[str, dict[str, float]], params: dict, universe: dict) -> dict:
    dates = _common_dates(series)
    lookback, skip, quantile = int(params["lookback"]), int(params["skip"]), float(params["quantile"])
    if len(dates) <= lookback:
        raise ValueError(f"12-1 momentum needs at least {lookback + 1} common dates")
    winners, losers = _momentum_rank(series, dates, len(dates) - 1, lookback, skip, quantile)

    def basket(tickers, days):
        return mean(series[ticker][dates[-1]] / series[ticker][dates[-days - 1]] - 1 for ticker in tickers)

    factor_returns = []
    for index in range(lookback + 1, len(dates)):
        prior_winners, prior_losers = _momentum_rank(series, dates, index - 1, lookback, skip, quantile)
        factor_returns.append(
            mean(series[t][dates[index]] / series[t][dates[index - 1]] - 1 for t in prior_winners)
            - mean(series[t][dates[index]] / series[t][dates[index - 1]] - 1 for t in prior_losers)
        )
    one_day, five_day = basket(winners, 1) - basket(losers, 1), basket(winners, 5) - basket(losers, 5)
    z20 = _zscore(factor_returns[-1], factor_returns[-20:])
    winner_paths = [mean(series[t][day] / series[t][dates[-21]] - 1 for t in winners) for day in dates[-21:]]
    winner_drawdown = winner_paths[-1] - max(winner_paths)
    below20 = mean(series[t][dates[-1]] < mean(series[t][day] for day in dates[-20:]) for t in winners) * 100
    below50 = mean(series[t][dates[-1]] < mean(series[t][day] for day in dates[-50:]) for t in winners) * 100
    current_cross = [series[t][dates[-1]] / series[t][dates[-2]] - 1 for t in series]
    dispersion_history = []
    for index in range(max(1, len(dates) - 252), len(dates)):
        cross = [series[t][dates[index]] / series[t][dates[index - 1]] - 1 for t in series]
        dispersion_history.append(pstdev(cross) if len(cross) > 1 else 0.0)
    dispersion = pstdev(current_cross) if len(current_cross) > 1 else 0.0
    components = {
        "negative_factor": _clamp(50 - max(-3, min(3, z20)) / 3 * 50),
        "winner_drawdown": _clamp(-winner_drawdown / .10 * 100),
        "loser_rebound": _clamp(max(0, basket(losers, 5)) / .10 * 100),
        "breadth_deterioration": _clamp((below20 + below50) / 2),
        "dispersion": _percentile(dispersion, dispersion_history),
    }
    score = sum(components[name] * float(params["score_weights"][name]) for name in components)
    state = "NORMAL" if score < 25 else "SOFTENING" if score < 50 else "UNWIND" if score < 75 else "SEVERE UNWIND"
    return {
        "score": score, "state": state, "one_day_factor_return": one_day,
        "five_day_factor_return": five_day, "factor_20d_zscore": z20,
        "winner_basket_drawdown": winner_drawdown, "former_winners_below_20dma_pct": below20,
        "former_winners_below_50dma_pct": below50, "cross_sectional_dispersion": dispersion,
        "winners": winners, "losers": losers, "as_of": dates[-1], "components": components,
        "universe": {"name": universe["name"], "effective_date": universe["effective_date"],
                     "source": universe["source"]},
        "methodology": "Cross-sectional 12-1 momentum; equal-weight winner-minus-loser quintiles",
        "methodology_details": {
            "formulae": [
                {"id": "momentum_rank", "expression": "Momentum_i = P_i(t-skip) / P_i(t-lookback) - 1", "units": "return"},
                {"id": "factor_return", "expression": "FactorReturn = Return(Winners) - Return(Losers)", "units": "return"},
                {"id": "unwind_score", "expression": "UnwindScore = sum(ConfigWeight_j * ComponentScore_j)", "units": "0-100"},
            ],
            "parameters": {"lookback": lookback, "skip": skip, "quantile": quantile,
                           "score_weights": dict(params["score_weights"])},
            "score_components": list(components),
            "calibration_status": "HEURISTIC_UNCALIBRATED",
        },
    }


def _liquidity_components(usable: list[dict]) -> dict:
    amihud, ranges, returns, dollar_volume = [], [], [], []
    for index in range(1, len(usable)):
        row, previous = usable[index], usable[index - 1]
        daily_return, traded = row["close"] / previous["close"] - 1, row["close"] * row["volume"]
        returns.append(daily_return); dollar_volume.append(traded)
        amihud.append(abs(daily_return) / traded)
        ranges.append((row["high"] - row["low"]) / row["close"] / traded)
    rv_history = [pstdev(returns[index - 19:index + 1]) * math.sqrt(252)
                  for index in range(19, len(returns))]
    return {
        "amihud_percentile": _percentile(mean(amihud[-5:]), amihud[-252:]),
        "range_per_dollar_volume_percentile": _percentile(mean(ranges[-5:]), ranges[-252:]),
        "inverse_dollar_volume_percentile": 100 - _percentile(mean(dollar_volume[-5:]), dollar_volume[-252:]),
        "realized_volatility_percentile": _percentile(rv_history[-1], rv_history[-252:]),
    }


def calculate_liquidity(bars: list[dict], *, include_history: bool = True) -> dict:
    usable = [row for row in bars if row.get("close") and row.get("volume", 0) > 0]
    if len(usable) < 22:
        return {"score": None, "state": "UNAVAILABLE", "reason": "Need 22 SPY bars with volume"}
    components = _liquidity_components(usable)
    score = mean(components.values())
    score_history = ([mean(_liquidity_components(usable[:end]).values())
                      for end in range(22, len(usable) + 1)] if include_history else [])
    state = "DEEP" if score < 25 else "NORMAL" if score < 50 else "THIN" if score < 75 else "FRAGILE"
    return {"score": score, "state": state, "components": components, "confidence": 70,
            "direction": _direction(score - score_history[-6] if len(score_history) >= 6 else None, 3),
            "historical_percentile": _percentile(score, score_history[-2520:]) if score_history else None,
            "history_sessions": len(score_history),
            "limitations": ["Free proxy; not NBBO or futures order-book depth."]}


def _relative(left: list[dict], right: list[dict], days: int = 5) -> float | None:
    left_map, right_map = ({row["date"]: row["close"] for row in rows} for rows in (left, right))
    dates = sorted(set(left_map) & set(right_map))
    if len(dates) <= days:
        return None
    return (left_map[dates[-1]] / left_map[dates[-days - 1]] - 1) - (right_map[dates[-1]] / right_map[dates[-days - 1]] - 1)


def calculate_price_deleveraging(spx: list[dict], assets: dict[str, list[dict]],
                                  stock_matrix: dict[str, dict[str, float]]) -> dict:
    closes, vix = [row["close"] for row in spx], [row["close"] for row in assets["VIX"]]
    log_returns = [math.log(closes[index] / closes[index - 1]) for index in range(1, len(closes))]
    rv5, rv20 = pstdev(log_returns[-5:]) * math.sqrt(252), pstdev(log_returns[-20:]) * math.sqrt(252)
    acceleration, latest_vix = rv5 / rv20 if rv20 else 1.0, vix[-1]
    vol_inputs = [_clamp((acceleration - .75) / 1.5 * 100), _clamp((latest_vix - 12) / 28 * 100)]
    if len(vix) >= 6:
        vol_inputs.append(_clamp((vix[-1] - vix[-6]) / 15 * 100))
    vol_score = mean(vol_inputs)
    metrics = {
        "high_beta_vs_low_vol_5d": _relative(assets["SPHB"], assets["SPLV"]),
        "soxx_vs_spy_5d": _relative(assets["SOXX"], assets["SPY"]),
        "qqq_vs_spy_5d": _relative(assets["QQQ"], assets["SPY"]),
        "small_vs_large_5d": _relative(assets["IWM"], assets["SPY"]),
    }
    common = _common_dates(stock_matrix)
    if len(common) >= 50:
        metrics["above_20dma_pct"] = mean(history[common[-1]] > mean(history[d] for d in common[-20:])
                                                 for history in stock_matrix.values()) * 100
        metrics["above_50dma_pct"] = mean(history[common[-1]] > mean(history[d] for d in common[-50:])
                                                 for history in stock_matrix.values()) * 100
    mappings = {
        "high_beta_vs_low_vol_5d": lambda value: _clamp(-value / .08 * 100 + 35),
        "soxx_vs_spy_5d": lambda value: _clamp(-value / .06 * 100 + 35),
        "qqq_vs_spy_5d": lambda value: _clamp(-value / .04 * 100 + 35),
        "small_vs_large_5d": lambda value: _clamp(-value / .06 * 100 + 35),
        "above_20dma_pct": lambda value: _clamp(100 - value),
        "above_50dma_pct": lambda value: _clamp(100 - value),
    }
    risk_values = [mappings[name](value) for name, value in metrics.items() if value is not None]
    return {
        "vol_var": {"score": vol_score, "state": _risk_state(vol_score),
                    "details": {"vix": latest_vix, "vix_5d_change": vix[-1] - vix[-6] if len(vix) >= 6 else None,
                                "rv_5d": rv5, "rv_20d": rv20, "rv_acceleration": acceleration}},
        "risk_appetite": {"score": mean(risk_values) if risk_values else None,
                          "state": _risk_state(mean(risk_values)) if risk_values else "UNAVAILABLE",
                          "details": metrics},
    }


def _risk_state(score: float | None) -> str:
    if score is None:
        return "UNAVAILABLE"
    return "LOW" if score < 25 else "MEDIUM" if score < 50 else "HIGH" if score < 75 else "EXTREME"


def _direction(change: float | None, band: float = .25) -> str:
    if change is None:
        return "UNAVAILABLE"
    return "RISING" if change > band else "FALLING" if change < -band else "STABLE"


def _metric(score: float | None, direction: str, percentile: float | None,
            *, as_of: str | None, history: int, source: str, stale: bool = False) -> dict:
    return {
        "score": score, "level": _risk_state(score), "direction": direction,
        "historical_percentile": percentile, "as_of": as_of,
        "history_observations": history, "source": source, "stale": stale,
    }


def _freshness(published_at: str | None, policy: dict) -> dict:
    fresh_days = int(policy["fresh_days"])
    warning_days = int(policy["warning_days"])
    stale_days = int(policy["stale_days"])
    if not published_at:
        return {"score": 0.0, "status": "UNAVAILABLE", "stale": True,
                "age_days": None, "frequency": policy["frequency"],
                "effective_weight_multiplier": 0.0, "policy": policy}
    try:
        age = max(0, (date.today() - date.fromisoformat(published_at[:10])).days)
    except ValueError:
        return {"score": 0.0, "status": "INVALID_DATE", "stale": True,
                "age_days": None, "frequency": policy["frequency"],
                "effective_weight_multiplier": 0.0, "policy": policy}
    status = ("FRESH" if age <= fresh_days else "WARNING" if age <= warning_days else
              "STALE" if age <= stale_days else "EXPIRED")
    multiplier = {"FRESH": 1.0, "WARNING": .75, "STALE": .25, "EXPIRED": 0.0}[status]
    score = {"FRESH": 100.0, "WARNING": 70.0, "STALE": 30.0, "EXPIRED": 0.0}[status]
    return {"score": score, "status": status, "stale": status in {"STALE", "EXPIRED"},
            "age_days": age, "frequency": policy["frequency"],
            "effective_weight_multiplier": multiplier, "policy": policy}


def _load_leveraged_etf(underlying_returns: dict[str, float]) -> dict:
    config_path = CONFIG_DIR / "leveraged_etf_inputs.json"
    config = json.loads(config_path.read_text(encoding="utf-8")) if config_path.exists() else {}
    csv_path = os.environ.get("LEVERAGED_ETF_CSV")
    if csv_path:
        provider = {"type": "local_csv", "csv_path": csv_path}
    else:
        provider = next((row for row in config.get("providers", []) if row.get("enabled")), None)
    if not provider:
        return {
            "status": "UNAVAILABLE",
            "reason": "LETF issuer/licensed shares, NAV and liquidity input is not configured",
            "providers": ["issuer_data", "licensed_api", "local_csv", "manual_upload"],
            "required_fields": sorted(["date", "published_at", "symbol", "underlying",
                                       "leverage", "nav", "shares_outstanding"]),
            "capital_flow_rule": "delta shares outstanding times NAV; delta AUM is prohibited",
            "methodology": leveraged_etf_methodology(),
        }
    loaded = load_leveraged_etf_provider(provider)
    if loaded.get("status") != "AVAILABLE":
        loaded["methodology"] = leveraged_etf_methodology()
        return loaded
    enriched_rows, live_returns, market_diagnostics = enrich_underlying_market_context(loaded["rows"])
    result = calculate_leveraged_etf(
        enriched_rows, target_underlying="SPX",
        underlying_returns={**live_returns, **underlying_returns})
    result["provider_type"] = loaded.get("provider_type")
    result["market_context_diagnostics"] = market_diagnostics
    return result


def calculate_leverage_layers(leverage: dict | None, etf: dict, price_deleveraging: dict,
                              freshness: dict | None = None) -> dict:
    leverage = leverage or {}
    finra = leverage.get("finra") or {}
    cftc = leverage.get("cftc") or {}
    retail = (leverage.get("summary") or {}).get("retail_leverage") or {}
    cftc_summary = (leverage.get("summary") or {}).get("cftc_leveraged_funds") or {}
    freshness = freshness or {
        "finra": {"frequency": "monthly", "fresh_days": 45, "warning_days": 70, "stale_days": 90},
        "cftc": {"frequency": "weekly", "fresh_days": 7, "warning_days": 14, "stale_days": 21},
        "leveraged_etf": {"frequency": "daily", "fresh_days": 2, "warning_days": 3, "stale_days": 5},
    }
    finra_freshness = _freshness(retail.get("published_at"), freshness["finra"])
    cftc_freshness = _freshness(cftc_summary.get("published_at"), freshness["cftc"])
    etf_freshness = _freshness(etf.get("published_at"), freshness["leveraged_etf"])
    stock_parts = {
        "retail_leverage_ratio": retail.get("percentile_10y"),
        "leveraged_funds_gross": (cftc.get("leveragedGrossP5y") or [None])[-1],
        "leveraged_etf_gross_exposure": None,
    }
    if etf.get("status") == "AVAILABLE":
        percentile_10y = (etf.get("leverage_stock") or {}).get("percentile_10y")
        percentile_5y = (etf.get("leverage_stock") or {}).get("percentile_5y")
        stock_parts["leveraged_etf_gross_exposure"] = (
            percentile_10y if percentile_10y is not None else percentile_5y)
    stock_weights = {
        "retail_leverage_ratio": .50 * finra_freshness["effective_weight_multiplier"],
        "leveraged_funds_gross": .30 * cftc_freshness["effective_weight_multiplier"],
        "leveraged_etf_gross_exposure": .20 * etf_freshness["effective_weight_multiplier"],
    }
    stock_score, stock_missing = _weighted(stock_parts, stock_weights)
    retail_change = retail.get("three_month_change_pct")
    gross_changes = cftc.get("leveragedGrossChange") or []
    gross_change = gross_changes[-1] if gross_changes else None
    gross_scale = [abs(value) for value in gross_changes[-260:] if value is not None]
    gross_flow = None if gross_change is None else (
        _percentile(abs(gross_change), gross_scale) * (1 if gross_change > 0 else -1))
    retail_flow = None if retail_change is None else max(-100, min(100, retail_change * 10))
    etf_flow = etf.get("capital_flow_signal") if etf.get("status") == "AVAILABLE" else None
    etf_confidence = etf.get("confidence") or {}
    if not etf_confidence and etf.get("underlyings"):
        target_key = etf.get("target_underlying_key")
        target_row = next((row for row in etf["underlyings"]
                           if row.get("underlying_key") == target_key), {})
        etf_confidence = target_row.get("confidence") or {}
    flow_parts = {
        "finra_margin_change": retail_flow,
        "cftc_gross_change": gross_flow,
        "letf_capital_flow": etf_flow,
    }
    flow_weights = {
        "finra_margin_change": .40 * finra_freshness["effective_weight_multiplier"],
        "cftc_gross_change": .35 * cftc_freshness["effective_weight_multiplier"],
        "letf_capital_flow": (
            .25 * etf_freshness["effective_weight_multiplier"]
            * float(etf_confidence.get("coverage", etf.get("capital_flow_coverage") or 0.0))
            * float(etf_confidence.get("source_quality", 1.0))
        ),
    }
    available_flow = {name: value for name, value in flow_parts.items()
                      if value is not None and flow_weights[name] > 0}
    flow_denominator = sum(flow_weights[name] for name in available_flow)
    leverage_flow_signal = (
        sum(float(value) * flow_weights[name] for name, value in available_flow.items()) / flow_denominator
        if flow_denominator else None)
    long_changes = cftc.get("leveragedLongChange") or []
    long_change = long_changes[-1] if long_changes else None
    long_reductions = [max(0, -value) for value in long_changes[-260:] if value is not None]
    long_reduction_score = (
        _percentile(max(0, -long_change), long_reductions) if long_change is not None and long_change < 0 else 0
    ) if long_changes else None
    etf_current = etf.get("current_day_estimated_rebalance")
    forced_parts = {
        "cftc_long_reduction": long_reduction_score,
        "volatility_stress_confirmation": (price_deleveraging.get("vol_var") or {}).get("score"),
        "risk_appetite_stress_confirmation": (price_deleveraging.get("risk_appetite") or {}).get("score"),
        "leveraged_etf_current_day_rebalance": (
            etf_current.get("historical_percentile")
            if etf_current and etf_current.get("status") == "AVAILABLE" else None),
    }
    forced_score, forced_missing = _weighted(forced_parts, {
        "cftc_long_reduction": .35, "volatility_stress_confirmation": .25,
        "risk_appetite_stress_confirmation": .25, "leveraged_etf_current_day_rebalance": .15})
    return {
        "leverage_stock": {**_metric(stock_score, retail.get("direction", "UNAVAILABLE"), stock_score,
                                      as_of=retail.get("as_of"), history=len(finra.get("d") or []),
                                      source="FINRA + CFTC + configured LETF",
                                      stale=finra_freshness["stale"] and cftc_freshness["stale"]),
                           "components": stock_parts, "missing": stock_missing,
                           "effective_weights": stock_weights,
                           "freshness": {"finra": finra_freshness, "cftc": cftc_freshness,
                                         "leveraged_etf": etf_freshness}},
        "leverage_flow": {
            "signal": leverage_flow_signal,
            "direction": "ADDING" if leverage_flow_signal is not None and leverage_flow_signal > 10 else
                         "WITHDRAWING" if leverage_flow_signal is not None and leverage_flow_signal < -10 else
                         "STABLE" if leverage_flow_signal is not None else "UNAVAILABLE",
            "retail_ratio_change_3m_pct": retail_change,
            "leveraged_funds_gross_change_pct_oi": gross_change,
            "estimated_letf_net_capital_flow_usd": etf.get("estimated_net_capital_flow_usd"),
            "letf_creation_redemption_coverage": etf.get("capital_flow_coverage"),
            "components": flow_parts,
            "effective_weights": flow_weights,
            "missing": [name for name, value in flow_parts.items() if value is None],
            "state_is_separate_from_confidence": True,
            "stale_reduces_weight_not_component_value": True,
        },
        "forced_flow": {**_metric(forced_score, "ACTIVE" if forced_score is not None and forced_score >= 50 else
                                   "LIMITED" if forced_score is not None else "UNAVAILABLE", forced_score,
                                   as_of=cftc_summary.get("as_of"), history=len(cftc.get("d") or []),
                                   source="CFTC long reduction + price stress confirmations"),
                        "components": forced_parts, "missing": forced_missing,
                        "observed_forced_liquidation": False,
                        "warning": "CFTC long reduction is deleveraging evidence, not proof of forced liquidation."},
        "cftc_positioning": cftc_summary,
        "retail_leverage": retail,
    }


def _cta_percentile(prices: list[float], params: dict) -> tuple[float | None, int]:
    minimum = max(int(value) for value in params["horizons"].values()) + 1
    scores = []
    # Daily rolling scores are a real historical distribution, not fixed 50/75 cutoffs.
    for end in range(minimum, len(prices) + 1):
        try:
            scores.append(calculate_cta(prices[:end], params)["sell_pressure_score"])
        except ValueError:
            continue
    return (_percentile(scores[-1], scores[-2520:]), len(scores)) if scores else (None, 0)


def build_scenarios(prices: list[float], params: dict, etf: dict, liquidity: dict,
                    momentum: dict | None, leverage_layers: dict) -> list[dict]:
    cta_rows = {row["scenario_pct"]: row for row in cta_scenarios(prices, params)}
    etf_rows = {row["scenario_pct"]: row for row in etf.get("scenarios", [])}
    output = []
    for shock in [value * 100 for value in params["scenarios"]]:
        cta = cta_rows[shock]
        letf = (etf.get("current_day_estimated_rebalance") if shock == 0 else etf_rows.get(shock))
        letf_pressure = None
        if letf:
            letf_pressure = letf.get("historical_percentile")
            if letf_pressure is None and shock != 0:
                letf_pressure = etf.get("rebalance_pressure_percentile")
        known = {"cta": cta["sell_pressure_score"], "letf": letf_pressure,
                 "liquidity": liquidity.get("score"), "momentum": momentum.get("score") if momentum else None,
                 "leverage_stock": (leverage_layers.get("leverage_stock") or {}).get("score")}
        score, missing = _weighted(known, {"cta": .30, "letf": .25, "liquidity": .20,
                                          "momentum": .15, "leverage_stock": .10})
        output.append({
            "scenario_pct": shock, "spot": cta["spot"], "cta": cta,
            "leveraged_etf": letf, "liquidity_pressure": letf_pressure,
            "conditional_pre_dealer_risk": score, "missing_components": missing,
            "state_kind": "CURRENT" if shock == 0 else "CONDITIONAL",
            "held_constant": ["momentum", "FINRA retail leverage", "CFTC weekly positioning",
                              "Macro Liquidity & Funding Stress"],
            "dealer_gamma": {"status": "REQUIRES_CURRENT_OPTION_CHAIN_REPRICING"},
        })
    return output


def build_current_mechanical_state(cta: dict, etf: dict, liquidity: dict,
                                   momentum: dict | None, leverage_layers: dict,
                                   rotation: dict | None = None) -> dict:
    current_letf = etf.get("current_day_estimated_rebalance") or {}
    values = {
        "cta": cta.get("sell_pressure_score"),
        "leveraged_etf_current_day": current_letf.get("historical_percentile"),
        "liquidity": liquidity.get("score"),
        "momentum_unwind": momentum.get("score") if momentum else None,
        "leadership_rotation": ((rotation or {}).get("rotation_summary") or {}).get("risk_score"),
        "leverage_stock": (leverage_layers.get("leverage_stock") or {}).get("score"),
        "forced_flow_confirmation": (leverage_layers.get("forced_flow") or {}).get("score"),
    }
    score, missing = _weighted(values, {
        "cta": .25, "leveraged_etf_current_day": .20, "liquidity": .20,
        "momentum_unwind": .10, "leadership_rotation": .05,
        "leverage_stock": .10, "forced_flow_confirmation": .10})
    return {
        "label": "Current Mechanical State", "score": score, "state": _risk_state(score),
        "components": values, "missing_components": missing,
        "uses_conditional_scenario": False,
        "leveraged_etf_rebalance": current_letf,
    }


def build_historical_validation(spx: list[dict], spy: list[dict], params: dict,
                                leverage: dict | None) -> dict:
    """Build an EOD point-in-time score history using only reproducible channels."""
    leverage = leverage or {}
    finra, cftc = leverage.get("finra") or {}, leverage.get("cftc") or {}
    finra_obs = [
        {"published_at": published, "score": score}
        for published, score in zip(finra.get("publicationDate") or [], finra.get("p10") or [])
        if score is not None
    ]
    cftc_obs = []
    def cftc_at(name, index):
        values = cftc.get(name) or []
        return values[index] if index < len(values) else None

    for index, published in enumerate(cftc.get("publicationDate") or []):
        gross_scores = cftc.get("leveragedGrossP5y") or []
        if index >= len(gross_scores) or gross_scores[index] is None:
            continue
        cftc_obs.append({
            "published_at": published, "score": gross_scores[index],
            "gross": cftc_at("leveragedGross", index),
            "long_change": cftc_at("leveragedLongChange", index),
            "short_change": cftc_at("leveragedShortChange", index),
        })
    spy_by_date = {row["date"]: row for row in spy}
    spx_rows = [row for row in spx if row["date"] in spy_by_date]
    prices = [row["close"] for row in spx_rows]
    minimum = max(int(value) for value in params["horizons"].values()) + 1
    model_rows, cta_history_scores = [], []
    for end in range(minimum, len(spx_rows) + 1):
        day = spx_rows[end - 1]["date"]
        cta_score = calculate_cta(prices[:end], params)["sell_pressure_score"]
        cta_history_scores.append(cta_score)
        spy_window = [spy_by_date[row["date"]] for row in spx_rows[:end]]
        liquidity_score = calculate_liquidity(spy_window, include_history=False).get("score")
        known = {"cta": cta_score, "liquidity": liquidity_score}
        from data_sources.publication import is_available_at
        eligible_finra = [row for row in finra_obs if is_available_at(row["published_at"], day)]
        eligible_cftc = [row for row in cftc_obs if is_available_at(row["published_at"], day)]
        known["retail_leverage"] = eligible_finra[-1]["score"] if eligible_finra else None
        known["futures_gross"] = eligible_cftc[-1]["score"] if eligible_cftc else None
        score, missing = _weighted(known, {
            "cta": .35, "liquidity": .30, "retail_leverage": .20, "futures_gross": .15})
        if score is not None:
            latest_finra = eligible_finra[-1] if eligible_finra else None
            latest_cftc = eligible_cftc[-1] if eligible_cftc else None
            coverage = 1 - len(missing) / 4
            model_rows.append({
                "schema_version": "mechanical-flow-pit-snapshot/1.0",
                "date": day, "published_at": day, "score": score,
                "spot": prices[end - 1], "coverage": coverage,
                "cta_score": cta_score,
                "cta_percentile": _percentile(cta_score, cta_history_scores[-2520:]),
                "momentum_unwind": None, "momentum_3m": None, "momentum_12m": None,
                "momentum_acceleration": None, "rotation_state": None,
                "retail_leverage": known["retail_leverage"],
                "cftc_gross": latest_cftc.get("gross") if latest_cftc else None,
                "cftc_long_reduction": (max(0.0, -latest_cftc["long_change"])
                                         if latest_cftc and latest_cftc.get("long_change") is not None else None),
                "cftc_short_build": (max(0.0, latest_cftc["short_change"])
                                      if latest_cftc and latest_cftc.get("short_change") is not None else None),
                "letf_stock": None, "letf_flow": None, "letf_rebalance": None,
                "dealer_gamma": None, "gamma_flip": None,
                "liquidity": liquidity_score, "current_mechanical_risk": score,
                "confidence": {"data_coverage": coverage,
                               "model_validation": "PARTIAL"},
                "components": {
                    "cta": known["cta"], "liquidity": known["liquidity"],
                    "retail_leverage": known["retail_leverage"],
                    "futures_gross": known["futures_gross"],
                    "dealer_gamma": None, "momentum": None, "leveraged_etf": None,
                },
                "source_publication_dates": {
                    "finra": latest_finra["published_at"] if latest_finra else None,
                    "cftc": latest_cftc["published_at"] if latest_cftc else None,
                },
                "missing_components": missing,
            })
    outcome_bars = [spy_by_date[row["date"]] for row in spx_rows]
    result = backtest_mechanical_scores(model_rows, outcome_bars)
    result.update({
        "validation_scope": "PARTIAL",
        "model_scope": "CTA + daily liquidity + point-in-time FINRA retail leverage + CFTC leveraged-fund gross",
        "excluded_without_history": ["dealer gamma", "momentum cohorts", "leveraged ETF"],
        "history_start": model_rows[0]["date"] if model_rows else None,
        "history_end": model_rows[-1]["date"] if model_rows else None,
        "publication_policy": (leverage.get("provenance") or {}).get("publication_date_policy"),
        "lookahead_prohibited": True,
        "daily_snapshots": model_rows[-2520:],
        "snapshot_schema_version": "mechanical-flow-pit-snapshot/1.0",
        "completion_gate": {
            "status": "INCOMPLETE_MISSING_PIT_HISTORIES",
            "required_before_full_calibration": [
                "historical option-chain/dealer-gamma snapshots",
                "historical leveraged-ETF shares/NAV/liquidity snapshots",
                "saved Momentum 2.0 lifecycle and rotation snapshots",
            ],
        },
    })
    return result


def _fetch_many(symbols: list[str]) -> tuple[dict[str, list[dict]], list[str]]:
    histories, warnings = {}, []
    with ThreadPoolExecutor(max_workers=6) as pool:
        futures = {pool.submit(fetch_daily, symbol): symbol for symbol in symbols}
        for future in as_completed(futures):
            symbol = futures[future]
            try:
                histories[symbol] = future.result()
            except Exception as exc:
                warnings.append(f"{symbol}: {exc}")
    return histories, warnings


def build_mechanical_flow_snapshot(leverage: dict | None = None,
                                   previous_snapshot: dict | None = None) -> dict:
    params = json.loads((CONFIG_DIR / "mechanical_flow_params.json").read_text(encoding="utf-8"))
    configured = json.loads((CONFIG_DIR / "mechanical_flow_universes.json").read_text(encoding="utf-8"))
    rotation_universe = json.loads((CONFIG_DIR / "momentum_rotation_universes.json").read_text(encoding="utf-8"))
    universes = {name: {**definition, "effective_date": configured["effective_date"],
                        "source": configured["source"]}
                 for name, definition in configured.items() if isinstance(definition, dict)}
    rotation_symbols = {
        rotation_universe["market_benchmark"],
        *(sector["benchmark"] for sector in rotation_universe["sectors"]),
        *(ticker for sector in rotation_universe["sectors"] for ticker in sector["tickers"]),
        *(row["ticker"] for row in rotation_universe["semiconductor_classifications"]),
        "SOXX",
    }
    rotation_eligible = {
        *(ticker for sector in rotation_universe["sectors"] for ticker in sector["tickers"]),
        *(row["ticker"] for row in rotation_universe["semiconductor_classifications"]),
    }
    stock_symbols = sorted(set(ticker for universe in universes.values() for ticker in universe["tickers"]) |
                           rotation_symbols)
    asset_symbols = ["SPY", "SPHB", "SPLV", "SOXX", "QQQ", "IWM", "VIX"]
    fetched, warnings = _fetch_many(sorted(set(stock_symbols) | set(asset_symbols)))
    stocks = {symbol: fetched[symbol] for symbol in stock_symbols if symbol in fetched}
    assets = {symbol: fetched[symbol] for symbol in asset_symbols if symbol in fetched}
    spx = fetch_daily("SPX")
    required = [name for name in ("SPY", "SPHB", "SPLV", "SOXX", "QQQ", "IWM", "VIX") if name not in assets]
    if required:
        raise RuntimeError("Required public market series unavailable: " + ", ".join(required))
    matrix = {symbol: {row["date"]: row["close"] for row in rows} for symbol, rows in stocks.items()}
    momentum, momentum_errors = {}, {}
    for name, universe in universes.items():
        selected = {ticker: matrix[ticker] for ticker in universe["tickers"] if ticker in matrix}
        try:
            if len(selected) < 5:
                raise ValueError(f"only {len(selected)} members returned usable history")
            momentum[name] = calculate_momentum(selected, params["momentum"], universe)
        except Exception as exc:
            momentum[name] = None; momentum_errors[name] = str(exc)
    combined = max((row for row in momentum.values() if row), key=lambda row: row["score"], default=None)
    rotation_histories = {
        symbol: {row["date"]: {"close": row["close"], "volume": row.get("volume", 0)} for row in rows}
        for symbol, rows in {**stocks, **assets}.items()
    }
    try:
        rotation = build_rotation_engine(rotation_histories, rotation_universe,
                                         params["momentum"]["lifecycle"])
    except Exception as exc:
        rotation = {"status": "UNAVAILABLE", "reason": str(exc)}
        warnings.append(f"momentum rotation: {exc}")
    prices = [row["close"] for row in spx]
    cta = calculate_cta(prices, params["cta"])
    cta_percentile, cta_history = _cta_percentile(prices, params["cta"])
    cta.update({"historical_percentile": cta_percentile, "history_sessions": cta_history,
                "direction": "SELLING" if cta["sell_pressure_score"] > 55 else
                             "BUYING" if cta["sell_pressure_score"] < 45 else "STABLE"})
    price_deleveraging = calculate_price_deleveraging(spx, assets, matrix)
    liquidity = calculate_liquidity(assets["SPY"])
    def latest_return(rows):
        return rows[-1]["close"] / rows[-2]["close"] - 1 if len(rows) > 1 else None

    etf = _load_leveraged_etf({
        "SPX-linked": latest_return(assets["SPY"]),
        "NDX-linked": latest_return(assets["QQQ"]),
        "SOX-linked": latest_return(assets["SOXX"]),
    })
    leverage_layers = calculate_leverage_layers(leverage, etf, price_deleveraging,
                                                params.get("freshness"))
    current_state = build_current_mechanical_state(
        cta, etf, liquidity, combined, leverage_layers, rotation)
    scenarios = build_scenarios(prices, params["cta"], etf, liquidity, combined, leverage_layers)
    backtest = build_historical_validation(spx, assets["SPY"], params["cta"], leverage)
    price_freshness = _freshness(min(spx[-1]["date"], assets["SPY"][-1]["date"]),
                                 params["freshness"]["daily_prices"])
    provider_freshness = leverage_layers["leverage_stock"]["freshness"]
    rotation_coverage = momentum_coverage(
        rotation_eligible, set(rotation.get("securities") or {}))
    data_quality = {
        "status": "DEGRADED" if warnings or momentum_errors else "AVAILABLE",
        "indicators": [
            {"indicator": "CTA", "source": "SPX daily prices", "as_of": spx[-1]["date"],
             "publication_date": spx[-1]["date"], **price_freshness, "coverage": 1.0},
            {"indicator": "Momentum", "source": "versioned price universe",
             "as_of": rotation.get("as_of"), "publication_date": rotation.get("as_of"),
             **price_freshness, **rotation_coverage},
            {"indicator": "FINRA Retail Leverage", "source": "FINRA monthly customer balances",
             "as_of": retail_as_of if (retail_as_of := (leverage_layers.get("retail_leverage") or {}).get("as_of")) else None,
             "publication_date": (leverage_layers.get("retail_leverage") or {}).get("published_at"),
             **provider_freshness["finra"], "coverage": 1.0 if leverage else 0.0},
            {"indicator": "CFTC Leveraged Funds", "source": "CFTC TFF weekly",
             "as_of": (leverage_layers.get("cftc_positioning") or {}).get("as_of"),
             "publication_date": (leverage_layers.get("cftc_positioning") or {}).get("published_at"),
             **provider_freshness["cftc"], "coverage": 1.0 if leverage else 0.0},
            {"indicator": "Leveraged ETF", "source": etf.get("provider_type") or "not configured",
             "as_of": etf.get("as_of"), "publication_date": etf.get("published_at"),
             **provider_freshness["leveraged_etf"],
             "coverage": ((etf.get("coverage") or {}).get("coverage_ratio", 0.0)
                          if etf.get("status") == "AVAILABLE" else 0.0),
             "capital_flow_coverage": (etf.get("capital_flow_coverage")
                                       if etf.get("status") == "AVAILABLE" else 0.0)},
            {"indicator": "Dealer Gamma", "source": "current option exposure payload",
             "as_of": None, "publication_date": None, "status": "JOINED_IN_DASHBOARD",
             "frequency": "intraday", "age_days": None, "stale": None,
             "score": None, "effective_weight_multiplier": None,
             "coverage": None, "policy": params["freshness"]["options"]},
        ],
        "unavailable_is_not_zero": True,
    }
    from cross_strategy import build_cross_strategy_evidence
    cross_strategy = build_cross_strategy_evidence(
        momentum=combined,
        cta={"state": cta.get("direction")},
        breadth=rotation.get("rotation_summary"),
        mechanical=current_state,
        previous=(previous_snapshot or {}).get("cross_strategy_evidence"),
        raw_deleverage_progress=(leverage_layers.get("leverage_stock") or {}).get("score"),
    )
    return {
        "schema_version": "mechanical-flow/2.0",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "as_of": min(spx[-1]["date"], assets["SPY"][-1]["date"]),
        "status": "DEGRADED" if warnings or momentum_errors else "AVAILABLE",
        "cta": cta,
        "cta_scenarios": [row["cta"] for row in scenarios],
        "scenarios": scenarios,
        "current_mechanical_state": current_state,
        "conditional_amplification": [row for row in scenarios if row["scenario_pct"] != 0],
        "historical_validation": backtest,
        "momentum": momentum,
        "momentum_combined": combined,
        "momentum_rotation": rotation,
        "momentum_errors": momentum_errors,
        "price_deleveraging": price_deleveraging,
        "liquidity": liquidity,
        "leveraged_etf": etf,
        "leverage_layers": leverage_layers,
        "cross_strategy_evidence": cross_strategy,
        "weights": {"deleveraging": params["deleveraging_weights"],
                    "composite": params["composite_weights"]},
        "confidence": {
            "data_coverage": 100 * mean([
                1.0, 1.0, 1.0 if combined else 0.0,
                1.0 if leverage else 0.0, 1.0 if etf.get("status") == "AVAILABLE" else 0.0]),
            "data_freshness": mean([
                item["score"] for name, item in leverage_layers["leverage_stock"]["freshness"].items()
                if name != "leveraged_etf" or etf.get("status") == "AVAILABLE"]),
            "source_quality": "mixed_official_public_and_free_price_proxies",
            "model_calibration": "UNAVAILABLE_NOT_BACKTESTED",
            "dealer_sign_confidence": "SUPPLIED_BY_OPTION_EXPOSURE_MODEL",
        },
        "data_quality": data_quality,
        "warnings": warnings,
        "limitations": [
            "CTA output is a transparent price proxy, not proprietary CTA positions or dollar flow.",
            "Momentum universes are versioned static research cohorts, not reconstructed index membership.",
            "Liquidity uses SPY daily bars, not institutional order-book depth.",
            "FINRA and CFTC retain native as-of and conservative publication dates; stale inputs must be down-weighted by consumers.",
            "No arbitrary calibration factor is applied before a point-in-time backtest exists.",
        ],
    }
