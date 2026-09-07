"""Yen Carry / Global Duration Deleveraging Stress, with state separate from confidence."""

from __future__ import annotations

import json
import math
from pathlib import Path
from statistics import mean, median, pstdev

from macro.core import (
    clamp,
    direction,
    freshness_contract,
    level,
    observation_freshness_score,
    percentile,
    pit,
    zscore,
)
from macro.duration import (
    aggregate_duration_market,
    calculate_duration_instrument,
    calculate_portfolio_mode,
    cross_market_duration_dislocation,
)
from macro.methodology import enrich_methodology


CONFIG_PATH = Path(__file__).resolve().parent.parent.parent / "config" / "yen_carry_params.json"


def _config() -> dict:
    return json.loads(CONFIG_PATH.read_text(encoding="utf-8"))


def _latest(rows: list[dict]) -> dict | None:
    return rows[-1] if rows else None


def _freshness(observations: list[dict], config: dict) -> float:
    available = [row for row in observations if row and row.get("status") == "AVAILABLE"]
    if not available:
        return 0.0
    scores = [observation_freshness_score(row) for row in available]
    scores = [score for score in scores if score is not None]
    return mean(scores) / 100 if scores else 0.0


def _source_quality(observations: list[dict], config: dict) -> float:
    available = [row for row in observations if row and row.get("status") == "AVAILABLE"]
    if not available:
        return 0.0
    quality = config["quality"]
    return mean(float(quality.get(str(row.get("quality") or "unknown"), quality["unknown"]))
                for row in available)


def _quality_contract(observations: list[dict | None], expected: list[str], config: dict) -> dict:
    available_rows = [row for row in observations if row and row.get("status") == "AVAILABLE"]
    observed = {str(row.get("series_id")) for row in available_rows if row.get("series_id")}
    missing = [series_id for series_id in expected if series_id not in observed]
    freshness_detail = freshness_contract(available_rows)
    stale = sorted({str(row.get("series_id")) for row in available_rows
                    if observation_freshness_score(row) is not None
                    and observation_freshness_score(row) < 50 and row.get("series_id")})
    completeness = (len(expected) - len(missing)) / len(expected) if expected else 0.0
    freshness = freshness_detail["score"]
    source_quality = _source_quality(available_rows, config) * 100 if available_rows else None
    result = {
        "availability": "AVAILABLE" if completeness == 1 else "PARTIAL" if available_rows else "UNAVAILABLE",
        "completeness": completeness * 100,
        "freshness": freshness_detail,
        "source_quality_score": source_quality,
        "input_counts": {"expected": len(expected), "available": len(expected) - len(missing),
                         "missing": len(missing), "stale": len(stale)},
        "missing_inputs": missing, "stale_inputs": stale,
    }
    return result


def _weighted(values: dict[str, float | None], weights: dict[str, float]) -> tuple[float | None, dict]:
    available = {key: float(value) for key, value in values.items()
                 if value is not None and key in weights}
    denominator = sum(float(weights[key]) for key in available)
    score = (sum(available[key] * float(weights[key]) for key in available) / denominator
             if denominator else None)
    return score, {
        "configured_weights": weights,
        "effective_weights": {key: float(weights[key]) / denominator for key in available} if denominator else {},
        "available_components": sorted(available),
        "missing_components": [key for key in weights if key not in available],
    }


def resonance_score(left: float, right: float) -> float:
    """Normalized two-factor interaction; a score, never a probability."""
    return float(left) * float(right) / 100


def _stat_score(value: float, history: list[float], persistence: float, params: dict,
                *, adverse_when_positive: bool = True) -> dict:
    history = history[-int(params["history_limit"]):]
    rank = percentile(value, history)
    z = zscore(value, history)
    z_points = clamp(float(params["z_score_midpoint"]) + float(z if z is not None else 0) * float(params["z_score_points_per_sigma"]))
    weights = params["appreciation_score_weights"] if "appreciation_score_weights" in params else params["score_weights"]
    raw = (float(weights["percentile"]) * float(rank if rank is not None else 0)
           + float(weights["z_score"]) * z_points
           + float(weights["persistence"]) * persistence)
    multiplier_key = "non_stress_direction_multiplier" if "non_stress_direction_multiplier" in params else "non_compression_multiplier"
    multiplier = 1.0 if (value > 0 if adverse_when_positive else value < 0) else float(params[multiplier_key])
    return {"value": value, "historical_percentile": rank, "z_score": z,
            "direction": direction(value), "persistence": persistence,
            "score": clamp(raw * multiplier), "direction_multiplier": multiplier,
            "history_observations": len(history)}


def _jpy_appreciation(values: list[float], horizon: int) -> float | None:
    return -(values[-1] / values[-1 - horizon] - 1) if len(values) > horizon and values[-1 - horizon] else None


def _appreciation_history(values: list[float], horizon: int) -> list[float]:
    return [-(values[index] / values[index - horizon] - 1)
            for index in range(horizon, len(values)) if values[index - horizon]]


def _fx_component(fx_rows: list[dict], config: dict) -> dict:
    params = config["fx"]
    values = [float(row["value"]) for row in fx_rows if row.get("value") is not None]
    metrics, horizon_scores = {}, {}
    for horizon in params["horizons"]:
        value = _jpy_appreciation(values, horizon)
        history = _appreciation_history(values, horizon)
        if value is None or not history:
            continue
        persistence_sample = history[-int(params["persistence_window"]):]
        persistence = 100 * sum(item > 0 for item in persistence_sample) / len(persistence_sample)
        result = _stat_score(value, history, persistence, params)
        metrics[f"jpy_appreciation_{horizon}d"] = result
        horizon_scores[str(horizon)] = result["score"]
    rv_score = None
    if len(values) > int(params["rv_window"]):
        returns = [math.log(values[index] / values[index - 1]) for index in range(1, len(values))]
        window = int(params["rv_window"])
        scale = math.sqrt(float(params["annualization_sessions"]))
        rv_history = [pstdev(returns[index - window:index]) * scale
                      for index in range(window, len(returns) + 1)]
        rv20 = rv_history[-1]
        sample = rv_history[-int(params["persistence_window"]):]
        baseline = median(rv_history[-int(params["history_limit"]):])
        persistence = 100 * sum(item >= baseline for item in sample) / len(sample)
        rank = percentile(rv20, rv_history[-int(params["history_limit"]):])
        z = zscore(rv20, rv_history[-int(params["history_limit"]):])
        rv_weights = params["rv_score_weights"]
        rv_score = (float(rank if rank is not None else 0) * float(rv_weights["percentile"])
                    + persistence * float(rv_weights["persistence"]))
        metrics["usd_jpy_rv20"] = {"value": rv20, "historical_percentile": rank, "z_score": z,
                                    "direction": direction(rv_history[-1] - rv_history[-2] if len(rv_history) > 1 else 0),
                                    "persistence": persistence, "score": rv_score,
                                    "history_observations": len(rv_history[-int(params["history_limit"]):])}
    appreciation_score, horizon_weighting = _weighted(horizon_scores, params["horizon_weights"])
    score, weighting = _weighted({"appreciation": appreciation_score, "volatility": rv_score},
                                 params["fx_score_weights"])
    required = len(params["horizons"]) + 1
    completeness = (len(horizon_scores) + (1 if rv_score is not None else 0)) / required
    latest = _latest(fx_rows)
    return {
        **_quality_contract([latest], ["DEXJPUS"], config),
        "id": "fx", "name": "JPY FX Carry Stress", "status": "AVAILABLE" if completeness == 1 else "PARTIAL" if score is not None else "UNAVAILABLE",
        "score": score, "level": level(score), "direction": metrics.get("jpy_appreciation_5d", {}).get("direction", "UNAVAILABLE"),
        "metrics": {"usd_jpy": values[-1] if values else None, **metrics},
        "component_completeness": completeness, "data_freshness": _freshness([latest], config),
        "source_quality": _source_quality([latest], config), "weighting": weighting,
        "horizon_weighting": horizon_weighting, "observation": latest,
        "methodology": {
            "formulae": [
                {"id": "jpy_appreciation", "expression": "JPYAppreciation_h = -(USDJPY_t / USDJPY_(t-h) - 1)", "units": "return", "series": ["DEXJPUS"]},
                {"id": "usdjpy_rv20", "expression": "RV20 = std(ln(FX_t / FX_(t-1)), 20D) * sqrt(252)", "units": "annualized volatility", "series": ["DEXJPUS"]},
            ],
            "score_expression": "S_FX = weighted_mean(1D/5D/20D appreciation magnitude, speed, persistence and extremeness; RV20)",
            "parameters": params, "calibration_status": "HEURISTIC_UNCALIBRATED",
        },
        "limitations": ["JPY appreciation alone is not classified as a full carry unwind."],
    }


def _aligned_spreads(us_rows: list[dict], jp_rows: list[dict]) -> tuple[list[str], list[float]]:
    us = {row["observation_date"]: float(row["value"]) for row in us_rows if row.get("value") is not None}
    jp = {row["observation_date"]: float(row["value"]) for row in jp_rows if row.get("value") is not None}
    dates = sorted(set(us) & set(jp))
    return dates, [us[day] - jp[day] for day in dates]


def _rate_shock_component(rows: list[dict], params: dict, series_id: str) -> dict:
    values = [float(row["value"]) for row in rows if row.get("value") is not None]
    metrics, scores = {}, {}
    minimum = int(params["minimum_history_observations"])
    for horizon in params["horizons"]:
        if len(values) <= horizon:
            continue
        changes = [values[index] - values[index - horizon]
                   for index in range(horizon, len(values))]
        if len(changes) < minimum:
            continue
        sample = changes[-int(params["persistence_window"]):]
        persistence = 100 * sum(item > 0 for item in sample) / len(sample)
        scored = _stat_score(changes[-1], changes, persistence, params)
        scored["direction"] = direction(changes[-1])
        metrics[f"delta_{horizon}d_pct"] = scored
        scores[str(horizon)] = scored["score"]
    score, weighting = _weighted(scores, params["horizon_weights"])
    direction_metric = metrics.get("delta_5d_pct") or metrics.get("delta_1d_pct") or {}
    return {
        "id": series_id.lower(), "score": score, "level": level(score),
        "direction": direction_metric.get("direction", "UNAVAILABLE"),
        "metrics": metrics, "weighting": weighting,
        "observation": _latest(rows),
        "history_status": "SUFFICIENT" if score is not None else "INSUFFICIENT_HISTORY",
    }


def _funding_component(series: dict[str, list[dict]], as_of: str, config: dict) -> dict:
    params = config["funding"]
    us_rows, jp_rows = pit(series.get("DGS2", []), as_of), pit(series.get("JP2Y", []), as_of)
    dates, spreads = _aligned_spreads(us_rows, jp_rows)
    metrics, scores = {}, {}
    for horizon in params["horizons"]:
        if len(spreads) <= horizon:
            continue
        changes = [spreads[index] - spreads[index - horizon] for index in range(horizon, len(spreads))]
        if len(changes) < int(params["minimum_history_observations"]):
            continue
        change_value = changes[-1]
        pressure_history = [-item for item in changes]
        pressure_value = -change_value
        sample = changes[-int(params["persistence_window"]):]
        persistence = 100 * sum(item < 0 for item in sample) / len(sample)
        scored = _stat_score(pressure_value, pressure_history, persistence, params)
        scored.update({"value": change_value, "pressure_value": pressure_value,
                       "direction": "COMPRESSING" if change_value < 0 else "WIDENING" if change_value > 0 else "STABLE"})
        metrics[f"spread_change_{horizon}d_pct"] = scored
        scores[str(horizon)] = scored["score"]
    differential_score, differential_weighting = _weighted(scores, params["horizon_weights"])
    differential_direction = (metrics.get("spread_change_5d_pct")
                              or metrics.get("spread_change_1d_pct") or {}).get("direction", "UNAVAILABLE")
    differential = {
        "id": "differential", "score": differential_score, "level": level(differential_score),
        "direction": differential_direction, "metrics": metrics,
        "weighting": differential_weighting,
        "observations": [_latest(us_rows), _latest(jp_rows)],
        "history_status": "SUFFICIENT" if differential_score is not None else "INSUFFICIENT_HISTORY",
    }
    tonar_rows = pit(series.get("TONAR", []), as_of)
    policy_rows = pit(series.get("BOJ_POLICY", []), as_of)
    tonar = _rate_shock_component(tonar_rows, params, "TONAR")
    jp_short_rate = _rate_shock_component(policy_rows, params, "BOJ_POLICY")
    score, weighting = _weighted(
        {"differential": differential_score, "tonar": tonar["score"],
         "jp_short_rate": jp_short_rate["score"]}, params["input_weights"])
    latest_observations = [_latest(us_rows), _latest(jp_rows),
                           _latest(tonar_rows), _latest(policy_rows)]
    completeness = sum(value is not None for value in (
        differential_score, tonar["score"], jp_short_rate["score"])) / 3
    status = "AVAILABLE" if completeness == 1 else "PARTIAL" if score is not None else "UNAVAILABLE"
    direction_inputs = []
    for value, adverse_inverse in (
            ((metrics.get("spread_change_5d_pct") or {}).get("value"), True),
            ((tonar["metrics"].get("delta_5d_pct") or {}).get("value"), False),
            ((jp_short_rate["metrics"].get("delta_5d_pct") or {}).get("value"), False)):
        if value is not None:
            direction_inputs.append(-value if adverse_inverse else value)
    funding_direction = direction(mean(direction_inputs) if direction_inputs else None)
    quality = _quality_contract(latest_observations, ["DGS2", "JP2Y", "TONAR", "BOJ_POLICY"], config)
    insufficient = [item["id"] for item in (differential, tonar, jp_short_rate)
                    if item["history_status"] == "INSUFFICIENT_HISTORY"]
    quality["missing_inputs"] = sorted(set(quality["missing_inputs"] + [
        f"{item}:INSUFFICIENT_HISTORY" for item in insufficient]))
    return {
        **quality,
        "availability": status, "completeness": completeness * 100,
        "id": "funding", "name": "JPY Funding Stress", "status": status,
        "score": score, "level": level(score),
        "direction": funding_direction,
        "metrics": {"us_jp_2y_spread_pct": spreads[-1] if spreads else None,
                    "spread_observation_date": dates[-1] if dates else None,
                    "short_end_context": {
                        "tonar": float(tonar_rows[-1]["value"]) if tonar_rows else None,
                        "boj_policy_context_proxy": float(policy_rows[-1]["value"]) if policy_rows else None,
                    }, **metrics},
        "subcomponents": {"differential": differential, "tonar": tonar,
                          "jp_short_rate": jp_short_rate},
        "component_completeness": completeness, "data_freshness": _freshness(latest_observations, config),
        "source_quality": _source_quality(latest_observations, config), "weighting": weighting,
        "observations": latest_observations,
        "methodology": {
            "formulae": [
                {"id": "us_jp_2y", "expression": "USJP2YSpread = US2Y - JP2Y", "units": "%", "series": ["DGS2", "JP2Y"]},
                {"id": "spread_compression", "expression": "SpreadCompression_h = Spread_t - Spread_(t-h)", "units": "%", "series": ["DGS2", "JP2Y"]},
                {"id": "tonar_shock", "expression": "DeltaTONAR_h = TONAR_t - TONAR_(t-h)", "units": "%", "series": ["TONAR"]},
                {"id": "jp_short_rate_shock", "expression": "DeltaJPShortRate_h = BOJPolicyContext_t - BOJPolicyContext_(t-h)", "units": "%", "series": ["BOJ_POLICY"]},
            ],
            "score_expression": "S_Funding = weighted_available_mean(0.50*S_Differential, 0.35*S_TONAR, 0.15*S_JPShortRate)",
            "parameters": params, "calibration_status": "HEURISTIC_UNCALIBRATED",
        },
        "limitations": ["This is a carry-economics proxy, not a deterministic equity-selling signal.",
                        "The BOJ Basic Discount and Basic Loan Rate is an official context proxy, not the operating target.",
                        "JP10Y is never substituted for missing short-end funding data."],
    }


def _volatility_component(fx: dict) -> dict:
    metric = fx.get("metrics", {}).get("usd_jpy_rv20", {})
    score = metric.get("score")
    return {
        "id": "volatility", "name": "JPY FX Volatility Stress",
        "status": "AVAILABLE" if score is not None else "UNAVAILABLE",
        "availability": "AVAILABLE" if score is not None else "UNAVAILABLE",
        "score": score, "level": level(score),
        "direction": metric.get("direction", "UNAVAILABLE"),
        "historical_percentile": metric.get("historical_percentile"),
        "metrics": {"usd_jpy_rv20": metric},
        "component_completeness": 1.0 if score is not None else 0.0,
        "data_freshness": fx.get("data_freshness", 0.0),
        "source_quality": fx.get("source_quality", 0.0),
        "freshness": fx.get("freshness"),
        "missing_inputs": [] if score is not None else ["DEXJPUS:INSUFFICIENT_HISTORY"],
        "stale_inputs": fx.get("stale_inputs", []),
        "methodology": {
            "formulae": [formula for formula in fx["methodology"]["formulae"]
                         if formula["id"] == "usdjpy_rv20"],
            "score_expression": "S_Volatility = 0.75*Pctl(RV20) + 0.25*Persistence20",
            "calibration_status": "HEURISTIC_UNCALIBRATED",
        },
        "limitations": ["FX volatility is an amplification input, not proof of liquidation."],
    }


def _duration_component(series: dict[str, list[dict]], as_of: str, config: dict) -> dict:
    params = config["duration"]
    markets = {}
    for market, mapping in params["series"].items():
        instruments = []
        for maturity, series_id in mapping.items():
            instrument_id = f"{market.upper()}{maturity}"
            instruments.append(calculate_duration_instrument(
                series.get(series_id, []), as_of, instrument_id=instrument_id,
                market=market.upper(), maturity=maturity,
                modified_duration=params["modified_duration_proxies"][instrument_id],
                benchmark_notional=config["benchmark_notional_usd"], horizons=params["horizons"],
                horizon_weights=params["horizon_weights"], history_limit=params["history_limit"],
                loss_direction_multiplier=params["loss_direction_multiplier"],
                gain_direction_multiplier=params["gain_direction_multiplier"],
            ))
        markets[market] = aggregate_duration_market(instruments, params["maturity_weights"], market=market)
        observations = [item.get("observation") for item in instruments if item.get("observation")]
        markets[market]["data_freshness"] = _freshness(observations, config)
        markets[market]["source_quality"] = _source_quality(observations, config)
    state_weights = {}
    for market, base_weight in params["market_weights"].items():
        item = markets[market]
        if item.get("score") is not None:
            state_weights[market] = float(base_weight)
    denominator = sum(state_weights.values())
    score = (sum(float(markets[key]["score"]) * weight for key, weight in state_weights.items()) / denominator
             if denominator else None)
    configured_total = sum(float(value) for value in params["market_weights"].values())
    completeness = sum(float(params["market_weights"][key]) * float(markets[key]["completeness"])
                       for key in params["market_weights"]) / configured_total
    freshness_values = [item["data_freshness"] for item in markets.values() if item.get("score") is not None]
    quality_values = [item["source_quality"] for item in markets.values() if item.get("score") is not None]
    status = "AVAILABLE" if all(item["status"] == "AVAILABLE" for item in markets.values()) else "PARTIAL" if score is not None else "UNAVAILABLE"
    duration_observations = [instrument.get("observation") for market in markets.values()
                             for instrument in market.get("instruments", [])]
    expected_series = [series_id for mapping in params["series"].values() for series_id in mapping.values()]
    return {
        **_quality_contract(duration_observations, expected_series, config),
        "id": "duration", "name": "Global Duration Stress", "status": status,
        "score": score, "level": level(score), "direction": direction(mean([
            item.get("duration_shock_5d_pct") for item in markets.values()
            if item.get("duration_shock_5d_pct") is not None
        ]) if any(item.get("duration_shock_5d_pct") is not None for item in markets.values()) else None,
        inverse=True),
        "markets": markets, "ust": markets["ust"], "jgb": markets["jgb"],
        "cross_market": cross_market_duration_dislocation(markets["ust"], markets["jgb"]),
        "component_completeness": completeness,
        "data_freshness": mean(freshness_values) if freshness_values else 0.0,
        "source_quality": mean(quality_values) if quality_values else 0.0,
        "configured_market_weights": params["market_weights"],
        "effective_market_weights": {key: value / denominator for key, value in state_weights.items()} if denominator else {},
        "benchmark_notional_usd": config["benchmark_notional_usd"], "standardized_only": True,
        "methodology": {
            "formulae": [
                {"id": "standardized_dv01", "expression": "DV01_standardized ≈ ModifiedDuration * MarketValue * 0.0001", "units": "USD/bp", "series": []},
                {"id": "duration_pnl", "expression": "StandardizedDurationPnL ≈ -DV01_standardized * YieldChange_bp", "units": "USD", "series": []},
                {"id": "duration_percentage_shock", "expression": "DeltaP/P ≈ -ModifiedDuration * DeltaYield", "units": "return", "series": []},
                {"id": "global_duration", "expression": "GlobalDurationStress = sum(EffectiveMarketWeight_m * S_m) / sum(EffectiveMarketWeight_m)", "units": "0-100", "series": []},
            ],
            "score_expression": "RawDurationStress = available-market weighted mean; freshness, completeness and source quality affect the parent composite weight, not this raw economic score",
            "parameters": params, "calibration_status": "HEURISTIC_UNCALIBRATED",
        },
        "limitations": ["Duration proxies are configurable approximations, not a historical instrument-duration series.",
                        "Missing JGB data reduce completeness; they are not replaced with zero or neutral stress."],
    }


def _resonance_component(fx: dict, funding: dict, duration: dict,
                         volatility_component: dict, config: dict) -> dict:
    s_fx, s_funding, s_duration = fx.get("score"), funding.get("score"), duration.get("score")
    volatility = volatility_component.get("score")
    terms = {
        "fx_duration": resonance_score(s_fx, s_duration) if s_fx is not None and s_duration is not None else None,
        "fx_funding": resonance_score(s_fx, s_funding) if s_fx is not None and s_funding is not None else None,
        "fx_volatility": resonance_score(s_fx, volatility) if s_fx is not None and volatility is not None else None,
        "full": (s_fx * s_funding * s_duration * volatility) ** (1 / 4)
        if all(value is not None for value in (s_fx, s_funding, s_duration, volatility)) else None,
    }
    score, weighting = _weighted(terms, config["resonance"]["weights"])
    available_inputs = sum(value is not None for value in (s_fx, s_funding, s_duration, volatility))
    missing_inputs = [key for key, value in {"S_FX": s_fx, "S_Funding": s_funding,
                                              "S_Duration": s_duration, "S_Volatility": volatility}.items()
                      if value is None]
    freshness_values = [item["data_freshness"] for item in (fx, funding, duration)
                        if item.get("score") is not None]
    quality_values = [item["source_quality"] for item in (fx, funding, duration)
                      if item.get("score") is not None]
    resonance_freshness = mean(freshness_values) * 100 if freshness_values else None
    resonance_freshness_status = (
        "UNAVAILABLE" if resonance_freshness is None else
        "FRESH" if resonance_freshness >= 80 else
        "WARNING" if resonance_freshness >= 50 else "STALE")
    resonance_stale_inputs = sorted({series_id for item in (
        fx, funding, duration, volatility_component)
        for series_id in item.get("stale_inputs", [])})
    return {
        "availability": "AVAILABLE" if not missing_inputs else "PARTIAL" if score is not None else "UNAVAILABLE",
        "completeness": (4 - len(missing_inputs)) / 4 * 100,
        "freshness": {"status": resonance_freshness_status,
                      "score": resonance_freshness,
                      "stale": resonance_freshness_status == "STALE"},
        "source_quality_score": mean(quality_values) * 100 if quality_values else None,
        "input_counts": {"expected": 4, "available": 4 - len(missing_inputs),
                         "missing": len(missing_inputs), "stale": len(resonance_stale_inputs)},
        "missing_inputs": missing_inputs, "stale_inputs": resonance_stale_inputs,
        "id": "resonance", "name": "Carry-Unwind Resonance",
        "status": "AVAILABLE" if available_inputs == 4 else "PARTIAL" if score is not None else "UNAVAILABLE",
        "score": score, "level": level(score), "direction": "UNAVAILABLE",
        "normalized_inputs": {"S_FX": s_fx, "S_Funding": s_funding, "S_Duration": s_duration, "S_Volatility": volatility},
        "interactions": terms, "weighting": weighting,
        "component_completeness": available_inputs / 4,
        "data_freshness": mean(freshness_values) if freshness_values else 0.0,
        "source_quality": mean(quality_values) if quality_values else 0.0,
        "methodology": {
            "formulae": [
                {"id": "fx_duration_resonance", "expression": "FXDurationResonance = S_FX * S_Duration / 100", "units": "0-100", "series": []},
                {"id": "fx_funding_resonance", "expression": "FXFundingResonance = S_FX * S_Funding / 100", "units": "0-100", "series": []},
                {"id": "fx_volatility_resonance", "expression": "FXVolatilityResonance = S_FX * S_Volatility / 100", "units": "0-100", "series": []},
                {"id": "full_resonance", "expression": "FullResonance = (S_FX * S_Funding * S_Duration * S_Volatility)^(1/4)", "units": "0-100", "series": []},
            ],
            "score_expression": "S_Resonance = weighted_mean(available interaction terms)",
            "parameters": config["resonance"], "calibration_status": "HEURISTIC_UNCALIBRATED",
        },
        "limitations": ["Interaction scores are not probabilities and do not imply deterministic liquidation."],
    }


def calculate_yen_carry(series: dict[str, list[dict]], as_of: str,
                        portfolio: dict | None = None,
                        composite_history: list[float | dict] | None = None) -> dict:
    config = _config()
    fx_rows = pit(series.get("DEXJPUS", []), as_of)
    fx = _fx_component(fx_rows, config)
    funding = _funding_component(series, as_of, config)
    duration = _duration_component(series, as_of, config)
    volatility_component = _volatility_component(fx)
    resonance = _resonance_component(fx, funding, duration, volatility_component, config)
    subcomponents = {"fx": fx, "funding": funding, "duration": duration,
                     "volatility": volatility_component, "resonance": resonance}
    effective_weights = {}
    for key, base_weight in config["composite_weights"].items():
        item = subcomponents[key]
        if item.get("score") is not None:
            effective_weights[key] = (float(base_weight) * float(item["data_freshness"])
                                      * float(item["component_completeness"]) * float(item["source_quality"]))
    denominator = sum(effective_weights.values())
    score = (sum(float(subcomponents[key]["score"]) * weight for key, weight in effective_weights.items()) / denominator
             if denominator else None)
    normalized_weights = {key: value / denominator for key, value in effective_weights.items()} if denominator else {}
    # Confidence follows the same four final economic components and configured
    # weights as the score. Volatility remains a diagnostic input inside FX and
    # Resonance, so it is not counted a fifth time here.
    economic = {key: subcomponents[key] for key in config["composite_weights"]}
    configured_total = sum(float(weight) for weight in config["composite_weights"].values())
    coverage = sum(float(config["composite_weights"][key])
                   for key, item in economic.items() if item.get("score") is not None) / configured_total
    completeness = sum(float(config["composite_weights"][key])
                       * float(item["component_completeness"])
                       for key, item in economic.items()) / configured_total
    available = [item for item in economic.values() if item.get("score") is not None]
    available_weight = sum(float(config["composite_weights"][key])
                           for key, item in economic.items() if item.get("score") is not None)
    freshness = (sum(float(config["composite_weights"][key]) * float(item["data_freshness"])
                     for key, item in economic.items() if item.get("score") is not None)
                 / available_weight if available_weight else 0.0)
    source_quality = (sum(float(config["composite_weights"][key]) * float(item["source_quality"])
                          for key, item in economic.items() if item.get("score") is not None)
                      / available_weight if available_weight else 0.0)
    overall_confidence = mean([coverage, freshness, completeness, source_quality]) * 100
    jpy_5d = fx.get("metrics", {}).get("jpy_appreciation_5d", {})
    funding_5d = funding.get("metrics", {}).get("spread_change_5d_pct", {})
    jgb10 = next((item for item in duration["jgb"]["instruments"] if item["maturity"] == "10Y"), {})
    jgb10_5d = jgb10.get("shocks", {}).get("5d", {})
    portfolio_yield_change = next((item.get("shocks", {}).get("5d", {}).get("yield_change_bp")
                                   for item in duration["ust"]["instruments"] if item["maturity"] == "10Y"), None)
    fx_return = -(jpy_5d.get("value")) if jpy_5d.get("value") is not None else None
    history_values = [float(item.get("score")) if isinstance(item, dict) else float(item)
                      for item in (composite_history or [])
                      if (item.get("score") if isinstance(item, dict) else item) is not None]
    history_sessions = int(config["direction"]["history_sessions"])
    score_change = score - history_values[-history_sessions] if score is not None and len(history_values) >= history_sessions else None
    direction_value = ("RISING" if score_change is not None and score_change >= config["direction"]["rising_threshold"] else
                       "FALLING" if score_change is not None and score_change <= config["direction"]["falling_threshold"] else
                       "STABLE" if score_change is not None else "UNAVAILABLE")
    status = "AVAILABLE" if all(item["status"] == "AVAILABLE" for item in economic.values()) else "PARTIAL" if score is not None else "UNAVAILABLE"
    missing_subcomponents = [key for key, item in economic.items() if item.get("score") is None]
    stale_inputs = sorted({series_id for item in subcomponents.values()
                           for series_id in item.get("stale_inputs", [])})
    result = {
        "id": "yen_carry", "name": "Yen Carry Deleveraging Stress", "status": status,
        "availability": status, "completeness": completeness * 100,
        "source_quality_score": source_quality * 100 if available else None,
        "input_counts": {"expected": len(economic), "available": len(economic) - len(missing_subcomponents),
                         "missing": len(missing_subcomponents), "stale": len(stale_inputs)},
        "missing_inputs": missing_subcomponents, "stale_inputs": stale_inputs,
        "score": score, "level": level(score), "direction": direction_value,
        "score_change_5d": score_change,
        "subcomponents": subcomponents, "fx": fx, "funding": funding,
        "duration": duration, "volatility": volatility_component, "resonance": resonance,
        "metrics": {
            "usd_jpy": fx.get("metrics", {}).get("usd_jpy"),
            "jpy_appreciation_5d": jpy_5d.get("value"),
            "jpy_appreciation_percentile": jpy_5d.get("historical_percentile"),
            "usd_jpy_rv20": fx.get("metrics", {}).get("usd_jpy_rv20", {}).get("value"),
            "rv20_percentile": fx.get("metrics", {}).get("usd_jpy_rv20", {}).get("historical_percentile"),
            "us_jp_2y_differential_pct": funding.get("metrics", {}).get("us_jp_2y_spread_pct"),
            "differential_change_5d_pct": funding_5d.get("value"),
            "jp10y_change_5d_bps": jgb10_5d.get("yield_change_bp"),
        },
        "weights": {"configured_weights": config["composite_weights"],
                    "effective_weights": normalized_weights,
                    "effective_weight_factors": effective_weights},
        "confidence": {"data_coverage": coverage * 100, "data_freshness": freshness * 100,
                       "component_completeness": completeness * 100, "source_quality": source_quality * 100,
                       "model_validation": config["model_validation"], "overall_confidence": overall_confidence,
                       "economic_components": list(economic),
                       "diagnostic_inputs_excluded_from_component_count": ["volatility"]},
        "portfolio_mode": calculate_portfolio_mode(portfolio, portfolio_yield_change, fx_return),
        "public_pnl_mode": "STANDARDIZED_PER_100M_NOTIONAL_ONLY",
        "cross_asset_resonance_threshold": config["cross_asset_resonance_threshold"],
        "actual_loss_claim": False,
        "methodology": {
            "formulae": [
                *fx["methodology"]["formulae"], *funding["methodology"]["formulae"],
                *duration["methodology"]["formulae"], *resonance["methodology"]["formulae"],
                {"id": "yen_carry_design_weights", "expression": "BaseWeight = {S_FX: 0.40, S_Funding: 0.25, S_Duration: 0.25, S_Resonance: 0.10}", "units": "weight", "series": []},
                {"id": "yen_carry_composite", "expression": "YenCarryStress = sum(w_i * availability_i * freshness_i * completeness_i * source_quality_i * S_i) / sum(w_i * availability_i * freshness_i * completeness_i * source_quality_i)", "units": "0-100", "series": []},
                {"id": "yen_confidence", "expression": "Confidence uses configured FX, Funding, Duration and Resonance weights; Volatility affects FX/Resonance completeness but is not a fifth component", "units": "%", "series": []},
            ],
            "score_expression": "YenCarryStress = effective-weighted mean of S_FX, S_Funding, S_Duration and S_Resonance",
            "configured_weights": config["composite_weights"],
            "calibration_status": "HEURISTIC_UNCALIBRATED",
            "historical_windows": {"percentile": "up to 2520 PIT observations", "horizons": ["1D", "5D", "20D"], "rv": "20D"},
        },
        "observation_date": (_latest(fx_rows) or {}).get("observation_date"),
        "published_at": (_latest(fx_rows) or {}).get("published_at"),
        "available_at": (_latest(fx_rows) or {}).get("available_at") or (_latest(fx_rows) or {}).get("published_at"),
        "publication_quality": ((_latest(fx_rows) or {}).get("publication_quality")
                                or ((_latest(fx_rows) or {}).get("metadata") or {}).get("publication_quality")
                                or "UNKNOWN"),
        "freshness": {
            "status": ("UNAVAILABLE" if not available else "FRESH" if freshness * 100 >= 80
                       else "WARNING" if freshness * 100 >= 50 else "STALE"),
            "score": freshness * 100 if available else None,
            "stale": bool(available and freshness * 100 < 50),
            "age_days": (_latest(fx_rows) or {}).get("age_days"),
            "freshest_input": max(
                (item.get("freshness", {}).get("freshest_input") for item in subcomponents.values()
                 if item.get("freshness", {}).get("freshest_input")),
                key=lambda item: item["score"], default=None),
            "stalest_input": min(
                (item.get("freshness", {}).get("stalest_input") for item in subcomponents.values()
                 if item.get("freshness", {}).get("stalest_input")),
                key=lambda item: item["score"], default=None),
        },
        "source": (_latest(fx_rows) or {}).get("source"), "source_url": (_latest(fx_rows) or {}).get("source_url"),
        "frequency": (_latest(fx_rows) or {}).get("frequency"), "units": ["0-100", "JPY per USD", "USD/bp"],
        "assumptions": ["Weights are design heuristics and have not been fully historically calibrated."],
        "limitations": [
            "DV01 measures position sensitivity; it is not a causal flow estimate.",
            "JP10Y rising alone is not labelled a carry unwind or a funding-cost shock.",
            "No hedge-fund notional, AUM, NAV, leverage or liquidation amount is inferred.",
            "Japan rates remain unavailable unless a reliable timestamped provider supplies them.",
            "Current-vintage public history is excluded from strict PIT claims where original vintages are unavailable.",
        ],
        "heuristic_status": "HEURISTIC_UNCALIBRATED" if score is not None else "NOT_SCORED",
        "unavailable_is_not_neutral": True,
    }
    for item in subcomponents.values():
        item["methodology"] = enrich_methodology(
            item.get("methodology", {}), version="yen-carry-methodology/3.0")
    result["methodology"] = enrich_methodology(
        result["methodology"], version="yen-carry-methodology/3.0")
    return result


def calculate_cross_asset_deleveraging_resonance(yen_score: float | None, *, cta: float | None,
                                                  dealer: float | None, letf: float | None,
                                                  liquidity: float | None, threshold: float = 50) -> dict:
    values = {"yen_carry": yen_score, "cta": cta, "dealer_short_gamma": dealer,
              "letf": letf, "liquidity_fragility": liquidity}
    available = {key: float(value) for key, value in values.items() if value is not None}
    high = [key for key, value in available.items() if value >= threshold]
    score = mean(available.values()) if available else None
    return {"state": "HIGH" if len(high) >= 4 else "MEDIUM" if len(high) >= 2 else "LOW" if available else "UNAVAILABLE",
            "score": score, "high_channels": high, "available_channels": sorted(available),
            "semantics": "Conditional cross-asset amplification state, not a forecast that SPX must decline."}
