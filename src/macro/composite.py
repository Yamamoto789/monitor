"""Independent Macro Liquidity & Funding Stress snapshot and cross-regime matrix."""

from __future__ import annotations

import json
import time
from concurrent.futures import ThreadPoolExecutor, wait
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from pathlib import Path
from statistics import mean
from threading import Lock

from data_sources.cboe_volatility import (
    fetch_cboe_indices,
    fetch_cboe_vx,
    merge_cboe_volatility,
    unavailable_vx,
)
from data_sources.fred import SERIES_REGISTRY, fetch_fred_series, unavailable_series
from data_sources.japan_rates_fx import (
    fetch_boj_rates,
    fetch_mof_jgb,
    merge_japan_market,
    unavailable_japan_boj,
    unavailable_japan_market,
    unavailable_japan_mof,
)
from data_sources.nyfed import fetch_srf_operations, unavailable_srf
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
_PROVIDER_STATE: dict[str, dict] = {}
_PROVIDER_LOCK = Lock()


def _load_public_series(timeout: int = 8) -> tuple[dict[str, list[dict]], list[str]]:
    start = (datetime.now(timezone.utc).date() - timedelta(days=3650)).isoformat()
    output, warnings = {}, []
    pool = ThreadPoolExecutor(max_workers=len(SERIES_REGISTRY))
    futures = {pool.submit(fetch_fred_series, name, timeout=timeout, observation_start=start): name
               for name in SERIES_REGISTRY}
    done, pending = wait(futures, timeout=timeout + .25)
    for future in done:
        name = futures[future]
        try:
            rows = future.result()
            output[name] = rows if rows else unavailable_series(name, "FRED returned no usable observations")
        except Exception as exc:
            output[name] = unavailable_series(name, str(exc))
            warnings.append(f"{name}: {exc}")
    for future in pending:
        name = futures[future]
        future.cancel()
        output[name] = unavailable_series(name, "FRED request exceeded provider deadline")
        warnings.append(f"{name}: provider deadline")
    pool.shutdown(wait=False, cancel_futures=True)
    return output, warnings


def _mark_last_known_good(value):
    copy = deepcopy(value)
    def mark(item):
        if isinstance(item, (list, tuple)):
            for child in item:
                mark(child)
        elif isinstance(item, dict):
            if item.get("status") == "AVAILABLE" and "series_id" in item:
                item["stale"] = True
                item["freshness_score"] = min(float(item.get("freshness_score", 25)), 25)
                item["provider_status"] = "LAST_KNOWN_GOOD"
                item["data_status"] = "STALE"
            for child in item.values():
                mark(child)
    mark(copy)
    return copy


def _provider_fallback(provider_id: str, fallback, error: str, now: datetime, *,
                       count_failure: bool = True):
    with _PROVIDER_LOCK:
        state = _PROVIDER_STATE.setdefault(provider_id, {})
        if count_failure:
            state["failures"] = int(state.get("failures", 0)) + 1
            state["last_failure"] = now.isoformat()
        state["last_error"] = error
        state["fetched_at"] = now.isoformat()
        if count_failure and (state["failures"] >= 2 or state.get("circuit_state") == "HALF_OPEN"):
            state["circuit_state"] = "OPEN"
            state["open_until"] = time.monotonic() + 60
            state["retry_at"] = (now + timedelta(seconds=60)).isoformat()
        else:
            state.setdefault("circuit_state", "CLOSED")
        state["probe_in_flight"] = False
        last_good = state.get("last_good")
        last_success = state.get("last_success")
        age_seconds = ((now - datetime.fromisoformat(last_success)).total_seconds()
                       if last_success else None)
        health = {
            "provider": provider_id,
            "status": "DEGRADED" if last_good is not None else "UNAVAILABLE",
            "provider_status": "LAST_KNOWN_GOOD" if last_good is not None else "UNAVAILABLE",
            "fetched_at": state["fetched_at"], "last_success": last_success,
            "last_failure": state.get("last_failure"),
            "last_fetch_error": error,
            "circuit_state": state["circuit_state"],
            "circuit_open": state["circuit_state"] == "OPEN",
            "retry_at": state.get("retry_at"),
            "last_known_good_age_seconds": age_seconds,
        }
    return (_mark_last_known_good(last_good) if last_good is not None else fallback(), health)


def _resilient_provider_call(provider_id: str, fetcher, fallback):
    now = datetime.now(timezone.utc)
    with _PROVIDER_LOCK:
        state = _PROVIDER_STATE.setdefault(provider_id, {"circuit_state": "CLOSED"})
        current = state.get("circuit_state", "CLOSED")
        blocked = False
        if current == "OPEN":
            if float(state.get("open_until", 0)) <= time.monotonic():
                state["circuit_state"] = "HALF_OPEN"
                state["probe_in_flight"] = True
            else:
                blocked = True
        elif current == "HALF_OPEN":
            if state.get("probe_in_flight"):
                blocked = True
            else:
                state["probe_in_flight"] = True
    if blocked:
        return _provider_fallback(
            provider_id, fallback, "provider circuit breaker open", now,
            count_failure=False)
    try:
        payload = fetcher()
    except Exception as exc:
        return _provider_fallback(provider_id, fallback, str(exc), now)
    with _PROVIDER_LOCK:
        state = _PROVIDER_STATE.setdefault(provider_id, {})
        state.update({"last_good": deepcopy(payload), "last_success": now.isoformat(),
                      "fetched_at": now.isoformat(), "last_error": None,
                      "failures": 0, "open_until": 0, "retry_at": None,
                      "circuit_state": "CLOSED", "probe_in_flight": False})
    warning = payload[1] if provider_id == "fred" and isinstance(payload, tuple) else []
    return payload, {
        "provider": provider_id,
        "status": "DEGRADED" if warning else "HEALTHY",
        "provider_status": "HEALTHY" if not warning else "DEGRADED",
        "fetched_at": now.isoformat(), "last_success": now.isoformat(),
        "last_failure": state.get("last_failure"),
        "last_fetch_error": None, "circuit_state": "CLOSED",
        "circuit_open": False, "retry_at": None,
        "last_known_good_age_seconds": 0.0,
    }


def _fetch_public_bundle(as_of: str, *, timeout: int, global_deadline: float,
                         need: set[str]) -> tuple[dict, dict, list[str]]:
    expanded_need = set(need)
    if "cboe_volatility" in expanded_need:
        expanded_need.remove("cboe_volatility")
        expanded_need.update({"cboe_indices", "cboe_vx"})
    if "japan_rates" in expanded_need:
        expanded_need.remove("japan_rates")
        expanded_need.update({"japan_mof", "japan_boj"})
    tasks = {
        "fred": (lambda: _load_public_series(timeout),
                 lambda: ({name: unavailable_series(name, "Macro global deadline")
                           for name in SERIES_REGISTRY}, ["FRED: global deadline"])),
        "cboe_indices": (lambda: fetch_cboe_indices(as_of=as_of, timeout=timeout),
                         lambda: {**unavailable_vx("Cboe indices: macro global deadline"),
                                  "status": "UNAVAILABLE"}),
        "cboe_vx": (lambda: fetch_cboe_vx(as_of=as_of, timeout=timeout),
                    lambda: {"status": "UNAVAILABLE",
                             "reason": "Cboe VX: macro global deadline",
                             "vx_contracts": [],
                             "historical_roll_rule": "UNAVAILABLE_NOT_INFERRED"}),
        "nyfed_srf": (lambda: fetch_srf_operations(timeout=timeout),
                      lambda: unavailable_srf("Macro global deadline")),
        "japan_mof": (lambda: fetch_mof_jgb(as_of=as_of, timeout=timeout),
                      lambda: unavailable_japan_mof("Macro global deadline")),
        "japan_boj": (lambda: fetch_boj_rates(as_of=as_of, timeout=timeout),
                      lambda: unavailable_japan_boj("Macro global deadline")),
    }
    pool = ThreadPoolExecutor(max_workers=len(expanded_need))
    futures = {
        pool.submit(_resilient_provider_call, provider_id, tasks[provider_id][0],
                    tasks[provider_id][1]): provider_id
        for provider_id in expanded_need
    }
    done, pending = wait(futures, timeout=global_deadline)
    values, health, warnings = {}, {}, []
    for future in done:
        provider_id = futures[future]
        payload, provider_health = future.result()
        values[provider_id] = payload
        health[provider_id] = provider_health
    now = datetime.now(timezone.utc)
    for future in pending:
        provider_id = futures[future]
        future.cancel()
        payload, provider_health = _provider_fallback(
            provider_id, tasks[provider_id][1], "macro global deadline exceeded", now)
        values[provider_id] = payload
        health[provider_id] = provider_health
        warnings.append(f"{provider_id}: macro global deadline exceeded")
    pool.shutdown(wait=False, cancel_futures=True)
    if "cboe_volatility" in need:
        indices = values.pop("cboe_indices")
        vx = values.pop("cboe_vx")
        values["cboe_volatility"] = merge_cboe_volatility(indices, vx)
        child_health = [health["cboe_indices"], health["cboe_vx"]]
        errors = [row.get("last_fetch_error") for row in child_health
                  if row.get("last_fetch_error")]
        successes = [row.get("last_success") for row in child_health if row.get("last_success")]
        states = {row.get("circuit_state") for row in child_health}
        health["cboe_volatility"] = {
            "provider": "cboe_volatility",
            "status": "HEALTHY" if all(row.get("status") == "HEALTHY" for row in child_health)
                      else "DEGRADED" if any(row.get("status") in {"HEALTHY", "DEGRADED"}
                                             for row in child_health) else "UNAVAILABLE",
            "provider_status": values["cboe_volatility"]["status"],
            "fetched_at": now.isoformat(),
            "last_success": max(successes) if successes else None,
            "last_failure": max((row.get("last_failure") for row in child_health
                                 if row.get("last_failure")), default=None),
            "last_fetch_error": "; ".join(errors) if errors else None,
            "circuit_state": "OPEN" if "OPEN" in states else
                             "HALF_OPEN" if "HALF_OPEN" in states else "CLOSED",
            "circuit_open": "OPEN" in states,
            "retry_at": max((row.get("retry_at") for row in child_health
                             if row.get("retry_at")), default=None),
            "subproviders": {key: health[key] for key in ("cboe_indices", "cboe_vx")},
        }
    if "japan_rates" in need:
        mof = values.pop("japan_mof")
        boj = values.pop("japan_boj")
        values["japan_rates"] = merge_japan_market(mof, boj)
        child_keys = ("japan_mof", "japan_boj")
        child_health = [health[key] for key in child_keys]
        upstream = values["japan_rates"]["provider_health"]
        outer_errors = [row.get("last_fetch_error") for row in child_health
                        if row.get("last_fetch_error")]
        upstream_errors = list((upstream.get("errors") or {}).values())
        successes = [row.get("last_success") for row in child_health if row.get("last_success")]
        states = {row.get("circuit_state") for row in child_health}
        aggregate_status = values["japan_rates"]["status"]
        health["japan_rates"] = {
            "provider": "japan_rates",
            "status": "HEALTHY" if aggregate_status == "AVAILABLE" else
                      "DEGRADED" if aggregate_status == "PARTIAL" else "UNAVAILABLE",
            "provider_status": aggregate_status,
            "fetched_at": now.isoformat(),
            "last_success": max(successes) if successes else None,
            "last_failure": max((row.get("last_failure") for row in child_health
                                 if row.get("last_failure")), default=None),
            "last_fetch_error": "; ".join(outer_errors + upstream_errors) or None,
            "circuit_state": "OPEN" if "OPEN" in states else
                             "HALF_OPEN" if "HALF_OPEN" in states else "CLOSED",
            "circuit_open": "OPEN" in states,
            "retry_at": max((row.get("retry_at") for row in child_health
                             if row.get("retry_at")), default=None),
            "subproviders": {key: health[key] for key in child_keys},
        }
    return values, health, warnings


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
        "yen_carry": calculate_yen_carry(series, as_of, composite_history=yen_history),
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
        * (_freshness_multiplier(components[name])
           if _freshness_multiplier(components[name]) is not None else 0.0)
        for name in components)
    freshness = freshness_numerator / freshness_denominator if freshness_denominator else None
    source_quality = mean(quality_values) if quality_values else None
    confidence_inputs = (
        [effective_coverage]
        + ([freshness] if freshness is not None else [])
        + ([source_quality] if source_quality is not None else [])
    )
    overall_confidence = 100 * mean(confidence_inputs) if confidence_inputs else 0.0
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
    history_scores = [float(row["score"]) for row in (macro_history or [])
                      if isinstance(row, dict) and row.get("score") is not None]
    reference_score = history_scores[-5] if len(history_scores) >= 5 else previous_score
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
        "name": "Macro Liquidity & Funding Stress", "score": score, "level": level(score),
        "direction": direction, "score_change": score_change, "score_change_5d": score_change,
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
                 "expression": "OverallConfidence = mean(DataCoverage, DataFreshness, SourceQuality) * 100",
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
            "raw_component_coverage": coverage * 100,
            "effective_weighted_coverage": effective_coverage * 100,
            "data_freshness": freshness * 100 if freshness is not None else None,
            "source_quality": source_quality * 100 if source_quality is not None else None,
            "model_validation": "UNAVAILABLE_PENDING_POINT_IN_TIME_BACKTEST",
            "dealer_sign_confidence": "NOT_APPLICABLE",
            "overall_confidence": overall_confidence,
            "method": "Mean of effective weighted coverage, continuous available-data freshness and source quality; no arbitrary calibration factor.",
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
