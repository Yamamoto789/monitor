"""Independent evidence matrix for cross-strategy deleveraging confirmation."""

from __future__ import annotations

from hashlib import sha256
import json


MOMENTUM_EVENT_TAXONOMY = {
    "FORWARD_POSITIONING_BUILDING", "OPTIONS_LED_EARLY_MOMENTUM",
    "PRICE_MOMENTUM_CONFIRMED", "LEADERSHIP_BROADENING", "LEADERSHIP_NARROWING",
    "OPTIONS_POSITIONING_UNWIND", "MOMENTUM_EXHAUSTION_RISK",
    "FORWARD_LEADERSHIP_EXPANSION",
}


def _field(row: dict, *names):
    for name in names:
        if row.get(name) is not None:
            return row[name]
    return None


def build_momentum_cross_strategy_contract(*, underlying: str, sector: str | None,
                                            as_of: str, price_momentum: dict | None,
                                            forward_options: dict | None,
                                            leadership: dict | None = None,
                                            breadth: dict | None = None) -> dict:
    """Stable state/evidence contract; deliberately contains no combined score."""
    price, forward = price_momentum or {}, forward_options or {}
    leadership = leadership or forward.get("price_options_matrix") or {}
    options_breadth = forward.get("breadth") or {}
    price_breadth = breadth or {}
    expansion_20d = (forward.get("expansion") or {}).get("20d") or {}
    iv_momentum = forward.get("iv_momentum") or {}
    opening_delta = forward.get("opening_directional_delta") or {}
    opening_vega = forward.get("opening_directional_vega") or {}
    diagnostics = forward.get("diagnostics") or {}
    return {
        "schema_version": "1.0",
        "underlying": underlying,
        "sector": sector,
        "as_of": as_of,
        "price_momentum": {
            "regime": _field(price, "lifecycle", "regime", "state") or "UNAVAILABLE",
            "m3m": _field(price, "momentum_3m_z", "m3m"),
            "m12m": _field(price, "momentum_12m_z", "m12m"),
            "acceleration": price.get("acceleration"),
            "relative_strength": _field(price, "market_relative_strength_3m", "relative_strength"),
            "volume_expansion": _field(price, "volume_expansion", "volume_confirmation"),
        },
        "forward_options": {
            "regime": forward.get("regime", "UNAVAILABLE"),
            "data_mode": forward.get("data_mode", "UNAVAILABLE"),
            "oi_expansion_20d": expansion_20d.get("oi"),
            "delta_oi_expansion_20d": expansion_20d.get("delta_equivalent_notional_usd"),
            "vega_expansion_20d": expansion_20d.get("vega_oi_per_vol_point"),
            "iv_momentum_20d": iv_momentum.get("20d"),
            "relative_iv_momentum_20d": forward.get("relative_iv_momentum_20d"),
            "opening_directional_delta": opening_delta.get("value"),
            "opening_directional_vega": opening_vega.get("value"),
        },
        "leadership": {
            "regime": _field(leadership, "state", "regime", "direction") or "UNAVAILABLE",
            "options_lead_days": (forward.get("lead_days") or {}).get("value"),
        },
        "breadth": {
            "price_momentum_breadth": _field(price_breadth, "value", "breadth"),
            "forward_options_breadth": options_breadth.get("value"),
            "regime": _field(price_breadth, "regime", "direction", "state"),
        },
        "quality": {
            "coverage": diagnostics.get("coverage"),
            "history_status": diagnostics.get("history_status"),
            "options_data_mode": forward.get("data_mode", "UNAVAILABLE"),
            "forward_options_quality": forward.get("quality"),
            "calibration_status": forward.get("calibration_status"),
        },
    }


def build_momentum_agent_event(*, event: str | None, underlying: str, sector: str | None,
                               previous_state: str | None, current_state: str,
                               evidence: dict, drivers: list, contrary_evidence: list,
                               coverage: float | None, confidence: dict | float | None,
                               as_of: str, previous_state_hash: str | None = None,
                               threshold_crossing: bool = False,
                               persistence_satisfied: bool = True) -> dict:
    payload = {
        "event": event, "underlying": underlying, "sector": sector,
        "previous_state": previous_state, "current_state": current_state,
        "evidence": evidence, "drivers": drivers,
        "contrary_evidence": contrary_evidence, "coverage": coverage,
        "confidence": confidence, "as_of": as_of,
    }
    hash_payload = {key: payload[key] for key in (
        "underlying", "sector", "current_state", "evidence", "drivers",
        "contrary_evidence", "coverage", "confidence")}
    state_hash = sha256(json.dumps(hash_payload, sort_keys=True, default=str,
                                   separators=(",", ":")).encode()).hexdigest()[:20]
    changed = previous_state != current_state
    valid_event = (event in MOMENTUM_EVENT_TAXONOMY and persistence_satisfied
                   and (changed or threshold_crossing))
    deduplicated = previous_state_hash == state_hash or not valid_event
    return {
        "schema_version": "1.0", **payload, "event": event if valid_event and not deduplicated else None,
        "state_hash": state_hash, "emitted": valid_event and not deduplicated,
        "deduplicated": deduplicated,
        "transition": changed, "threshold_crossing": threshold_crossing,
        "confidence_meaning": "EVIDENCE_COMPLETENESS_QUALITY_PERSISTENCE_CONFIRMATION_NOT_DIRECTION_PROBABILITY",
        "is_direction_probability": False,
    }


def momentum_event_from_contract(contract: dict, previous: dict | None = None) -> dict:
    price = contract.get("price_momentum") or {}
    forward = contract.get("forward_options") or {}
    leadership = contract.get("leadership") or {}
    breadth = contract.get("breadth") or {}
    previous = previous or {}
    prior_state = (previous.get("leadership") or {}).get("regime") or "UNAVAILABLE"
    current_state = leadership.get("regime") or "UNAVAILABLE"
    forward_regime = str(forward.get("regime") or "UNAVAILABLE").upper()
    price_regime = str(price.get("regime") or "UNAVAILABLE").upper()
    breadth_regime = str(breadth.get("regime") or "UNAVAILABLE").upper()
    event = None
    if forward_regime == "UNWINDING":
        event = "OPTIONS_POSITIONING_UNWIND"
    elif current_state == "OPTIONS_LED_EARLY_MOMENTUM":
        event = "OPTIONS_LED_EARLY_MOMENTUM"
    elif forward_regime == "POSITIONING_BUILDING":
        event = "FORWARD_POSITIONING_BUILDING"
    elif price_regime in {"ACCELERATING", "STRONG"}:
        event = "PRICE_MOMENTUM_CONFIRMED"
    elif breadth_regime in {"BROADENING", "IMPROVING"}:
        event = "LEADERSHIP_BROADENING"
    elif breadth_regime in {"NARROWING", "DETERIORATING"}:
        event = "LEADERSHIP_NARROWING"
    elif price_regime in {"UNWIND", "EXHAUSTION CANDIDATE", "DECELERATING"}:
        event = "MOMENTUM_EXHAUSTION_RISK"
    evidence = {
        "price_regime": price.get("regime"),
        "momentum_acceleration": price.get("acceleration"),
        "relative_strength": price.get("relative_strength"),
        "forward_options_regime": forward.get("regime"),
        "delta_oi_expansion_20d_percentile": forward.get("delta_oi_expansion_20d_percentile"),
        "vega_expansion_20d_percentile": forward.get("vega_expansion_20d_percentile"),
        "relative_iv_momentum_percentile": forward.get("relative_iv_momentum_percentile"),
        "opening_directional_delta_percentile": forward.get("opening_directional_delta_percentile"),
        "opening_directional_vega_percentile": forward.get("opening_directional_vega_percentile"),
        "observed_values": {
            "delta_oi_expansion_20d": forward.get("delta_oi_expansion_20d"),
            "vega_expansion_20d": forward.get("vega_expansion_20d"),
            "relative_iv_momentum_20d": forward.get("relative_iv_momentum_20d"),
            "opening_directional_delta": forward.get("opening_directional_delta"),
            "opening_directional_vega": forward.get("opening_directional_vega"),
        },
    }
    drivers = []
    contrary = []
    if forward_regime in {"POSITIONING_BUILDING", "CONFIRMED_ACCUMULATION"}:
        drivers.append(f"Forward Options is {forward_regime}")
    if price_regime in {"EARLY", "ACCELERATING", "STRONG"}:
        drivers.append(f"Price Momentum is {price_regime}")
    if forward_regime == "HEDGING_DOMINATED":
        contrary.append("Volatility demand is hedging-dominated, not clean directional accumulation")
    if price_regime in {"DECELERATING", "UNWIND", "UNAVAILABLE"}:
        contrary.append(f"Price Momentum is {price_regime}")
    quality = contract.get("quality") or {}
    prior_forward = str(((previous.get("forward_options") or {}).get("regime") or "UNAVAILABLE")).upper()
    prior_price = str(((previous.get("price_momentum") or {}).get("regime") or "UNAVAILABLE")).upper()
    prior_breadth = str(((previous.get("breadth") or {}).get("regime") or "UNAVAILABLE")).upper()
    component_crossing = any((prior_forward != forward_regime,
                              prior_price != price_regime,
                              prior_breadth != breadth_regime))
    confidence = {
        "type": "EVIDENCE_QUALITY_NOT_DIRECTION_PROBABILITY",
        "evidence_completeness": quality.get("coverage"),
        "data_quality": quality.get("forward_options_quality"),
        "history_status": quality.get("history_status"),
        "independent_confirmation": current_state not in {"UNAVAILABLE", "MIXED_WATCH"},
    }
    return build_momentum_agent_event(
        event=event, underlying=contract.get("underlying"), sector=contract.get("sector"),
        previous_state=prior_state, current_state=current_state, evidence=evidence,
        drivers=drivers, contrary_evidence=contrary, coverage=quality.get("coverage"),
        confidence=confidence, as_of=contract.get("as_of"),
        previous_state_hash=(previous.get("agent_event") or {}).get("state_hash"),
        threshold_crossing=component_crossing,
    )


def build_cross_strategy_evidence(*, momentum: dict | None = None,
                                  forward_options: dict | None = None,
                                  momentum_contract: dict | None = None,
                                  incremental_flow: dict | None = None,
                                  dealer: dict | None = None,
                                  cta: dict | None = None,
                                  breadth: dict | None = None,
                                  mechanical: dict | None = None,
                                  previous: dict | None = None,
                                  minimum_confirmations: int = 2,
                                  raw_deleverage_progress=None) -> dict:
    if momentum_contract:
        momentum = momentum_contract.get("price_momentum") or {}
        forward_options = momentum_contract.get("forward_options") or {}
        breadth = momentum_contract.get("breadth") or breadth
    momentum = momentum or {}
    forward_options = forward_options or {}
    incremental_flow = incremental_flow or {}
    dealer, cta, breadth, mechanical = dealer or {}, cta or {}, breadth or {}, mechanical or {}
    confirmations, contrary = [], []

    lifecycle = str(momentum.get("lifecycle") or momentum.get("regime") or momentum.get("state") or "UNAVAILABLE").upper()
    if lifecycle in {"UNWIND", "REVERSING", "EXHAUSTION CANDIDATE"}:
        confirmations.append({"factor": "momentum", "state": lifecycle})
    elif lifecycle in {"ACCELERATING", "STRONG"}:
        contrary.append({"factor": "momentum", "state": lifecycle})

    forward_state = str(forward_options.get("regime") or "UNAVAILABLE").upper()
    if forward_state in {"UNWINDING", "CONFIRMED_DISTRIBUTION"}:
        confirmations.append({"factor": "forward_options", "state": forward_state})
    elif forward_state in {"POSITIONING_BUILDING", "CONFIRMED_ACCUMULATION"}:
        contrary.append({"factor": "forward_options", "state": forward_state})

    session = incremental_flow.get("classifier_side", {}).get("session", incremental_flow)
    directional_flow = session.get("signed_delta_notional_usd")
    if isinstance(directional_flow, (int, float)) and directional_flow < 0:
        confirmations.append({"factor": "incremental_options_flow", "state": "DEFENSIVE"})
    elif isinstance(directional_flow, (int, float)) and directional_flow > 0:
        contrary.append({"factor": "incremental_options_flow", "state": "RISK_SEEKING"})

    breadth_state = str(breadth.get("direction") or breadth.get("regime") or
                        breadth.get("state") or "UNAVAILABLE").upper()
    if breadth_state in {"DETERIORATING", "NARROWING"}:
        confirmations.append({"factor": "breadth", "state": breadth_state})
    elif breadth_state in {"IMPROVING", "BROADENING"}:
        contrary.append({"factor": "breadth", "state": breadth_state})

    dealer_state = str(dealer.get("dealer_gamma_regime") or dealer.get("state") or "UNAVAILABLE").upper()
    if dealer_state in {"NEGATIVE", "SHORT_GAMMA", "NEGATIVE_GAMMA"}:
        confirmations.append({"factor": "dealer_gamma_amplification", "state": dealer_state})
    elif dealer_state in {"POSITIVE", "LONG_GAMMA", "POSITIVE_GAMMA"}:
        contrary.append({"factor": "dealer_gamma_absorption", "state": dealer_state})

    cta_state = str(cta.get("state") or cta.get("regime") or "UNAVAILABLE").upper()
    if "WEAKEN" in cta_state or cta_state in {"SHORT", "SELLING"}:
        confirmations.append({"factor": "cta", "state": cta_state})
    elif "LONG" in cta_state:
        contrary.append({"factor": "cta", "state": cta_state})

    confirmed = len({item["factor"] for item in confirmations}) >= minimum_confirmations
    state = "CROSS_STRATEGY_UNWIND_CONFIRMED" if confirmed else "WATCH"
    prior_state = (previous or {}).get("state")
    event = ("CROSS_STRATEGY_UNWIND_CONFIRMED"
             if previous is not None and confirmed and prior_state != state else None)
    state_hash = sha256(json.dumps({"state": state, "confirmed": confirmations, "contrary": contrary},
                                   sort_keys=True, separators=(",", ":")).encode()).hexdigest()[:20]
    return {
        "state": state,
        "minimum_confirmations": minimum_confirmations,
        "confirmation_count": len({item["factor"] for item in confirmations}),
        "confirmed": confirmations,
        "contrary": contrary,
        "mechanical_context": mechanical,
        "agent_event": event,
        "state_hash": state_hash,
        "deduplicated": event is None and prior_state == state,
        "raw_deleverage_progress": raw_deleverage_progress,
        "momentum_contract_schema_version": (momentum_contract or {}).get("schema_version"),
        "options_recalculated": False,
        "interpretation_limit": "Gamma and mechanical state describe amplification/absorption; they are not direction by themselves.",
    }
