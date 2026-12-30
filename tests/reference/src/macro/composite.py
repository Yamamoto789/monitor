"""Independent Macro Liquidity & Funding Stress snapshot and cross-regime matrix."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from statistics import mean

from data_sources.cboe_volatility import unavailable_vx
from data_sources.fred import SERIES_REGISTRY, unavailable_series
from data_sources.japan_rates_fx import unavailable_japan_market
from data_sources.nyfed import unavailable_srf
from macro.providers import _fetch_public_bundle
from macro.history import session_reference
from data_sources.publication import UTC, parse_market_timestamp
from macro.core import level, weighted_score
from macro.dollar_stress import calculate_dollar_stress
from macro.funding_stress import calculate_funding_stress
from macro.inflation_context import calculate_inflation_context
from macro.methodology import enrich_methodology
from macro.rates_stress import calculate_rates_stress
from macro.reserve_liquidity import calculate_fed_liquidity_proxy, calculate_reserve_scarcity
from macro.volatility_term import calculate_volatility_term
from macro.yen_carry import calculate_yen_carry


CONFIG_PATH = Path(__file__).resolve().parent.parent.parent / "config" / "macro_liquidity_params.json"


def _freshness_multiplier(component: dict) -> float | None:
    if component.get("status") == "UNAVAILABLE":
        return 0.0
    score = component.get("freshness", {}).get("score")
    return float(score) / 100 if isinstance(score, (int, float)) else None


def _component_completeness(component: dict) -> float:
    if component.get("completeness") is not None:
        return float(component["completeness"]) / 100
    confidence = component.get("confidence", {})
    if confidence.get("component_completeness") is not None:
        return float(confidence["component_completeness"]) / 100
    return 0.0 if component.get("status") == "UNAVAILABLE" else 0.5 if component.get("status") == "PARTIAL" else 1.0


def _component_source_quality(component: dict) -> float:
    if isinstance(component.get("source_quality"), (int, float)):
        value = float(component["source_quality"])
        return value / 100 if value > 1 else value
    confidence = component.get("confidence", {})
    if confidence.get("source_quality") is not None:
        return float(confidence["source_quality"]) / 100
    source = str(component.get("source") or "")
    return 1.0 if any(label in source for label in ("Federal", "Cboe", "New York")) else 0.75 if source else 0.6


def cross_regime(mechanical_score: float | None, macro_score: float | None,
                 thresholds: dict | None = None) -> dict:
    thresholds = thresholds or {"mechanical_high": 50, "macro_high": 50}
    if mechanical_score is None or macro_score is None:
        return {"state": "UNAVAILABLE", "mechanical_score": mechanical_score,
                "macro_score": macro_score, "reason": "Both independent scores are required"}
    mechanical_high = mechanical_score >= thresholds["mechanical_high"]
    macro_high = macro_score >= thresholds["macro_high"]
    state = ("CASCADE RISK" if mechanical_high and macro_high else
             "FLOW FRAGILE" if mechanical_high else
             "MACRO STRESS" if macro_high else "NORMAL")
    return {"state": state, "mechanical_score": mechanical_score, "macro_score": macro_score,
            "thresholds": thresholds,
            "semantics": "Two-dimensional state matrix; not a probability or direction forecast."}


def build_macro_snapshot(*, series: dict[str, list[dict]] | None = None,
                         volatility: dict | None = None, srf_rows: list[dict] | None = None,
                         japan: dict | None = None, as_of: str | None = None,
                         fetch_public: bool = True, timeout: int = 5,
                         global_deadline: float = 5.0,
                         previous_score: float | None = None,
                         macro_history: list[dict] | None = None,
                         yen_history: list[dict] | None = None) -> dict:
    config = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    now = datetime.now(timezone.utc)
    as_of_timestamp = parse_market_timestamp(as_of or now, default_timezone=UTC)
    as_of = as_of_timestamp.isoformat()
    warnings = []
    provider_health = {}
    needed = set()
    if fetch_public:
        if series is None:
            needed.add("fred")
        if volatility is None:
            needed.add("cboe_volatility")
        if srf_rows is None:
            needed.add("nyfed_srf")
        if japan is None:
            needed.add("japan_rates")
    bundle, bundle_health, bundle_warnings = (
        _fetch_public_bundle(as_of, timeout=timeout, global_deadline=global_deadline, need=needed)
        if needed else ({}, {}, []))
    provider_health.update(bundle_health)
    warnings.extend(bundle_warnings)
    if series is None:
        if fetch_public:
            series, fred_warnings = bundle["fred"]
            warnings.extend(fred_warnings)
        else:
            series = {name: unavailable_series(name, "Public fetch disabled") for name in SERIES_REGISTRY}
    else:
        series = dict(series)
    if volatility is None:
        if fetch_public:
            volatility = bundle["cboe_volatility"]
            if volatility.get("reason"):
                warnings.append(volatility["reason"])
        else:
            volatility = unavailable_vx("Public fetch disabled")
    if srf_rows is None:
        if fetch_public:
            srf_rows = bundle["nyfed_srf"]
            provider_health["nyfed_srf"].update({
                "observations": len([row for row in srf_rows if row.get("status") == "AVAILABLE"]),
                "source": "Federal Reserve Bank of New York"})
        else:
            srf_rows = unavailable_srf("Public fetch disabled")
            provider_health["nyfed_srf"] = {"status": "UNAVAILABLE", "observations": 0,
                                              "reason": "Public fetch disabled"}
    else:
        provider_health["nyfed_srf"] = {"status": "SUPPLIED", "observations": len(srf_rows)}
    if japan is None:
        if fetch_public:
            japan = bundle["japan_rates"]
        else:
            japan = unavailable_japan_market("Public fetch disabled")
    japan_health = japan.get("provider_health", {})
    provider_health.setdefault("japan_rates", {})
    provider_health["japan_rates"].update({
        "upstream_status": japan_health.get("status", japan.get("status", "UNAVAILABLE")),
        "available_series": japan_health.get("available_series", 0),
        "configured_series": japan_health.get("configured_series", 6),
        "errors": japan_health.get("errors", {}),
    })
    # Licensed/reliable Japan yield observations are merged only when a provider supplied them.
    for key, target in (("boj_policy", "BOJ_POLICY"), ("tonar", "TONAR"),
                        ("jp2y", "JP2Y"), ("jp5y", "JP5Y"),
                        ("jp10y", "JP10Y"), ("jp30y", "JP30Y")):
        item = japan.get(key)
        if isinstance(item, list):
            series[target] = item
        elif isinstance(item, dict):
            series[target] = [item]

    components = {
        "funding_stress": calculate_funding_stress(series, as_of, srf_rows),
        "reserve_scarcity": calculate_reserve_scarcity(series, as_of),
        "fed_liquidity_proxy": calculate_fed_liquidity_proxy(series, as_of),
        "volatility_term": calculate_volatility_term(volatility, as_of),
        "rates_stress": calculate_rates_stress(series, as_of),
        "dollar_stress": calculate_dollar_stress(series, as_of),
        "yen_carry": calculate_yen_carry(series, as_of, composite_history=yen_history or []),
    }
    inflation = calculate_inflation_context(series, as_of)
    raw_scores = {name: component.get("score") for name, component in components.items()}
    # Freshness changes effective model weight and confidence, never the
    # component's economic state.  Missing values are excluded rather than
    # replaced with zero or neutral scores.
    effective_base_weights = {}
    for name, base_weight in config["composite_weights"].items():
        freshness_multiplier = _freshness_multiplier(components[name])
        availability_multiplier = 1.0 if components[name].get("score") is not None else 0.0
        effective_base_weights[name] = (
            float(base_weight) * availability_multiplier
            * _component_completeness(components[name])
            * (freshness_multiplier if freshness_multiplier is not None else 0.0)
            * _component_source_quality(components[name]))
    score, weighting = weighted_score(raw_scores, effective_base_weights)
    # Kept as a deprecated diagnostic field for existing API consumers; these
    # values do not enter the composite or replace displayed component state.
    weighting["configured_weights"] = config["composite_weights"]
    weighting["effective_base_weights"] = effective_base_weights
    available = [item for item in components.values() if item.get("status") != "UNAVAILABLE"]
    quality_values = [_component_source_quality(item) for item in available]
    coverage = len(available) / len(components) if components else 0.0
    configured_total = sum(float(value) for value in config["composite_weights"].values())
    effective_coverage = sum(
        float(config["composite_weights"][name])
        * (1.0 if components[name].get("score") is not None else 0.0)
        * _component_completeness(components[name])
        for name in components) / configured_total if configured_total else 0.0
    freshness_denominator = sum(
        float(config["composite_weights"][name])
        * (1.0 if components[name].get("score") is not None else 0.0)
        * _component_completeness(components[name])
        for name in components)
    freshness_numerator = sum(
        float(config["composite_weights"][name])
        * (1.0 if components[name].get("score") is not None else 0.0)
        * _component_completeness(components[name])
        * (_freshness_multiplier(components[name]) or 0.0)
        for name in components)
    freshness = freshness_numerator / freshness_denominator if freshness_denominator else None
    source_quality = mean(quality_values) if quality_values else None
    overall_confidence = 100 * effective_coverage * (freshness or 0) * (source_quality or 0)
    minimum = config["minimum_effective_coverage"]
    if effective_coverage < minimum:
        score = None
        warnings.append(f"Effective coverage below {minimum:.0%}, aggregate withheld.")
    configured_weights = config["composite_weights"]
    effective_weights = weighting["effective_weights"]
    component_weighting = {
        name: {
            "configured_weight": configured_weights[name],
            "base_weight": configured_weights[name],
            "effective_weight": effective_weights.get(name),
            "effective_weight_unnormalized": effective_base_weights[name],
            "availability_multiplier": 1.0 if components[name].get("score") is not None else 0.0,
            "raw_score": raw_scores[name],
            "freshness_multiplier": _freshness_multiplier(components[name]),
            "completeness_multiplier": _component_completeness(components[name]),
            "source_quality_multiplier": _component_source_quality(components[name]),
            "adjusted_score": raw_scores[name],
        }
        for name in configured_weights
    }
    reference_score = session_reference(macro_history or [], as_of, 5)
    score_change = score - reference_score if score is not None and reference_score is not None else None
    direction = ("RISING" if score_change is not None and score_change >= .5 else
                 "FALLING" if score_change is not None and score_change <= -.5 else
                 "STABLE" if score_change is not None else "UNAVAILABLE")
    component_diagnostics = {}
    component_providers = {
        "funding_stress": ("fred", "nyfed_srf"),
        "reserve_scarcity": ("fred",), "fed_liquidity_proxy": ("fred",),
        "volatility_term": ("cboe_volatility",), "rates_stress": ("fred",),
        "dollar_stress": ("fred",), "yen_carry": ("fred", "japan_rates"),
    }
    for name, item in components.items():
        dependency_health = [provider_health.get(key, {}) for key in component_providers.get(name, ())]
        successes = [row.get("last_success") for row in dependency_health if row.get("last_success")]
        errors = [row.get("last_fetch_error") for row in dependency_health if row.get("last_fetch_error")]
        component_diagnostics[name] = {
            "status": item.get("status"), "availability": item.get("availability", item.get("status")),
            "raw_score": item.get("score"), "direction": item.get("direction"),
            "completeness": item.get("completeness", item.get("confidence", {}).get("component_completeness")),
            "freshness": item.get("freshness"),
            "source_quality": item.get("source_quality_score", item.get("source_quality")),
            "input_counts": item.get("input_counts"), "missing_inputs": item.get("missing_inputs", []),
            "stale_inputs": item.get("stale_inputs", []), "calibration": item.get("heuristic_status"),
            "base_weight": configured_weights.get(name),
            "effective_weight": effective_weights.get(name),
            "provider": item.get("source"),
            "observation_date": item.get("observation_date"),
            "latest_observation": item.get("observation_date"),
            "published_at": item.get("published_at"),
            "available_at": item.get("available_at") or item.get("published_at"),
            "publication_quality": item.get("publication_quality", "UNKNOWN"),
            "last_success": max(successes) if successes else None,
            "last_fetch_error": "; ".join(errors) if errors else None,
            "last_error": "; ".join(errors) if errors else None,
        }
    return {
        "schema_version": "macro-liquidity/1.0", "generated_at": now.isoformat(),
        "as_of": as_of, "as_of_timestamp": as_of,
        "status": "AVAILABLE" if len(available) == len(components) else "PARTIAL" if available else "UNAVAILABLE",
        "cross_regime_thresholds": config["cross_regime_thresholds"],
        "name": "Macro Liquidity & Funding Stress", "score": score, "level": level(score),
        "direction": direction, "score_change": (score - previous_score if score is not None and previous_score is not None else score_change), "score_change_5d": score_change,
        "score_semantics": "HEURISTIC_UNCALIBRATED_NOT_A_PROBABILITY",
        "components": components, "inflation_context": inflation,
        "weights": weighting, "raw_component_scores": raw_scores,
        "component_weighting": component_weighting,
        "data_diagnostics": {"providers": provider_health, "components": component_diagnostics,
                             "warnings": warnings},
        "methodology": enrich_methodology({
            "formulae": [
                {"id": "freshness_adjustment",
                 "expression": "EffectiveWeight_i = BaseWeight_i * Availability_i * Completeness_i * Freshness_i * SourceQuality_i",
                 "units": "weight", "series": []},
                {"id": "macro_composite",
                 "expression": "MacroStress = sum(EffectiveWeight_i * RawScore_i) / sum(EffectiveWeight_i)",
                 "units": "0-100", "series": []},
                {"id": "overall_confidence",
                 "expression": "OverallConfidence = DataCoverage * DataFreshness * SourceQuality * 100",
                 "units": "%", "series": []},
                {"id": "macro_direction_5d",
                 "expression": "MacroDirection5D = MacroScore_t - MacroScore_t-5 from persisted live daily captures",
                 "units": "score points", "series": []},
            ],
            "score_expression": "MacroStress = sum(EffectiveWeight_i * RawScore_i) / sum(EffectiveWeight_i)",
            "freshness_multipliers": "Freshness_i = freshness_score_i / 100; unavailable score has zero effective weight",
            "configured_weights": config["composite_weights"],
            "historical_windows": "Inherited from each independently calculated component",
            "direction_history": "Persisted live captures only; current inputs are never retroactively rebuilt",
            "calibration_status": "HEURISTIC_UNCALIBRATED",
        }, version="macro-composite-methodology/2.0"),
        "confidence": {
            "data_coverage": effective_coverage * 100,
            "minimum_effective_coverage": minimum * 100,
            "raw_component_coverage": coverage * 100,
            "effective_weighted_coverage": effective_coverage * 100,
            "data_freshness": freshness * 100 if freshness is not None else None,
            "source_quality": source_quality * 100 if source_quality is not None else None,
            "model_validation": "UNAVAILABLE_PENDING_POINT_IN_TIME_BACKTEST",
            "dealer_sign_confidence": "NOT_APPLICABLE",
            "overall_confidence": overall_confidence,
            "method": "Effective weighted coverage times freshness times source quality.",
        },
        "reference_lines": config["reference_lines"],
        "reference_line_disclaimer": config["reference_line_disclaimer"],
        "point_in_time_policy": "Every component filters published_at <= as_of; unavailable publication timing excludes the observation.",
        "warnings": warnings,
        "limitations": [
            "Macro Stress is independent from Internal Mechanical Risk and is not folded into its headline score.",
            "FRED CSV fallback uses conservative release-lag metadata and is not claimed as an ALFRED vintage.",
            "MOVE and cross-currency basis remain unavailable unless a licensed provider supplies timestamped observations.",
            "All component and composite scores remain heuristic until production point-in-time histories are validated.",
        ],
    }
