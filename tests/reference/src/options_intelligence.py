"""One-pass orchestration for the shared Options Analytics Snapshot."""

import json
from pathlib import Path

from earnings_intelligence import compute_earnings_intelligence
from forward_options import compute_forward_options
from options_positioning import compute_options_positioning
from options_research import (build_feature_record, same_time_anomaly,
                              same_time_history_anomaly)
from options_snapshot import build_options_analytics_snapshot
from premium_flow import compute_premium_flow
from skew import compute_skew
from trade_intent import infer_trade_intent
from cross_strategy import (build_cross_strategy_evidence,
                            build_momentum_cross_strategy_contract,
                            momentum_event_from_contract)
from options_methodology import DEFINITIONS
from options_positioning import gex_model_confidence
from exposure import compute_exposure, load_exposure_params


CONFIG_PATH = Path(__file__).resolve().parent.parent / "config" / "options_intelligence_params.json"


def _capability(snapshot: dict, status: str, *, role: str | None = None,
                reason: str | None = None, coverage: float | None = None,
                provider: str | None = None) -> dict:
    """Build the common component capability envelope."""
    roles = snapshot.get("provider_roles") or {}
    freshness = snapshot.get("component_freshness") or {}
    role_details = roles.get(role, {}) if role else {}
    timing = freshness.get(role, {}) if role else {}
    return {
        "status": status,
        "reason": reason,
        "provider": provider if provider is not None else role_details.get("provider"),
        "coverage": coverage,
        "as_of": (timing.get("as_of") or timing.get("observation_date")
                  or snapshot.get("as_of")),
        "available_at": (timing.get("available_at") or timing.get("received_at_utc")
                         or timing.get("fetched_at")),
    }


def _component_capabilities(snapshot: dict, analytics: dict) -> dict:
    contracts = snapshot.get("contracts") or []
    trades = snapshot.get("trades") or []
    open_close = snapshot.get("open_close") or []
    total = len(contracts)
    valid_iv = [row for row in contracts
                if isinstance(row.get("iv"), (int, float)) and row["iv"] > 0]
    valid_oi = [row for row in contracts
                if isinstance(row.get("open_interest"), (int, float))]
    valid_gamma_oi = [row for row in valid_oi
                      if isinstance((row.get("greeks") or {}).get("gamma", row.get("gamma")),
                                    (int, float))]
    iv_coverage = len(valid_iv) / total if total else 0.0
    oi_coverage = len(valid_oi) / total if total else 0.0
    gamma_coverage = len(valid_gamma_oi) / total if total else 0.0
    skew = analytics["skew"]
    expiry_nodes = skew.get("expiry_nodes") or []
    constant_nodes = skew.get("constant_maturity") or {}
    skew_ready = any(isinstance(row.get("rr25"), (int, float)) for row in expiry_nodes)
    constant_ready = any(row.get("status") == "AVAILABLE" for row in constant_nodes.values())
    rr_history_ready = any(
        (row.get("percentile") or {}).get("status") == "AVAILABLE"
        for row in (skew.get("rr25_history") or {}).values())
    forward = analytics["forward_options"]
    forward_diag = forward.get("diagnostics") or {}
    positioning = analytics["positioning"]
    flow = analytics["premium_flow"]
    flow_session = (flow.get("classifier_side") or {}).get("session") or {}
    quote_session = (flow.get("quote_side") or {}).get("session") or {}
    earnings = analytics["earnings"]

    iv_status = "AVAILABLE" if valid_iv else "UNAVAILABLE"
    oi_status = "AVAILABLE" if valid_oi else (
        "PIT_AVAILABILITY_UNVERIFIED"
        if snapshot.get("pit_mode") == "STRICT_RESEARCH_PIT" and
        (snapshot.get("provider_roles", {}).get("open_interest") or {}).get("status") ==
        "PIT_AVAILABILITY_UNVERIFIED" else "UNAVAILABLE")
    no_oi_reason = ("OI availability is not PIT-verified at this cutoff."
                    if oi_status == "PIT_AVAILABILITY_UNVERIFIED"
                    else "No usable open interest is present in the normalized chain.")
    no_trade_status = "PROVIDER_REQUIRED" if not trades else "UNAVAILABLE"
    no_trade_reason = "Requires Trade + prior NBBO feed." if not trades else "No eligible classified trades."

    capabilities = {
        "volatility_surface": _capability(
            snapshot, iv_status, role="chain",
            reason=None if valid_iv else "No valid implied volatility observations.",
            coverage=iv_coverage),
        "listed_term_structure": _capability(
            snapshot, "AVAILABLE" if valid_iv else "UNAVAILABLE", role="chain",
            reason=None if valid_iv else "No valid listed-expiry IV observations.",
            coverage=iv_coverage),
        "constant_maturity_volatility": _capability(
            snapshot, "AVAILABLE" if constant_ready else "PARTIAL" if valid_iv else "UNAVAILABLE",
            role="chain",
            reason=None if constant_ready else
            "Listed-expiry IV exists but strict tenor bracketing is unavailable."
            if valid_iv else "No valid IV observations.", coverage=iv_coverage),
        "skew_surface": _capability(
            snapshot, "AVAILABLE" if skew_ready else "PARTIAL" if valid_iv else "UNAVAILABLE",
            role="chain", reason=None if skew_ready else
            "Delta wings are not fully bracketed." if valid_iv else "No valid IV surface.",
            coverage=len(expiry_nodes) / len({row.get("expiration") for row in valid_iv})
            if valid_iv else 0.0),
        "rr25_history": _capability(
            snapshot, "AVAILABLE" if rr_history_ready else
            "INSUFFICIENT_HISTORY" if skew_ready else "UNAVAILABLE", role="chain",
            reason=None if rr_history_ready else "Insufficient PIT skew history."
            if skew_ready else "Current RR25 is unavailable.",
            coverage=(skew.get("coverage") or {}).get("history_count", 0)),
        "oi_profile": _capability(snapshot, oi_status, role="open_interest",
                                  reason=None if valid_oi else no_oi_reason,
                                  coverage=oi_coverage),
        "oi_wall": _capability(snapshot, oi_status, role="open_interest",
                               reason=None if valid_oi else no_oi_reason,
                               coverage=oi_coverage),
        "oi_history": _capability(
            snapshot, "AVAILABLE" if forward_diag.get("history_status") == "SUFFICIENT"
            else "INSUFFICIENT_HISTORY" if valid_oi else oi_status,
            role="open_interest", reason=None if forward_diag.get("history_status") == "SUFFICIENT"
            else "Verified distinct OI sessions are below the configured minimum.",
            coverage=forward_diag.get("verified_oi_session_count", 0)),
        "oi_gex": _capability(
            snapshot, "AVAILABLE" if valid_gamma_oi and
            (positioning.get("oi_gex") or {}).get("by_strike") else oi_status,
            role="open_interest", reason=None if valid_gamma_oi else no_oi_reason,
            coverage=gamma_coverage),
        "volume_gex": _capability(
            snapshot, "AVAILABLE" if trades and (positioning.get("volume_gex") or {}).get("by_strike")
            else no_trade_status, role="trades", reason=None if trades else no_trade_reason,
            coverage=(positioning.get("volume_gex") or {}).get("coverage")),
        "dealer_directionalized_gex": _capability(
            snapshot, (positioning.get("dealer_directionalized_gex") or {}).get("status", no_trade_status)
            if trades else no_trade_status, role="trades", reason=None if trades else no_trade_reason,
            coverage=(positioning.get("dealer_directionalized_gex") or {}).get("coverage")),
        "premium_flow": _capability(
            snapshot, flow.get("status", "UNAVAILABLE") if trades else "PROVIDER_REQUIRED", role="trades",
            reason=flow.get("reason") or (no_trade_reason if not trades else None),
            coverage=quote_session.get("quote_side_premium_coverage")),
        "classified_aggressor_flow": _capability(
            snapshot, "AVAILABLE" if flow_session.get("side_classification_coverage") == 1
            else "PARTIAL" if flow_session.get("classified_trades") else no_trade_status,
            role="trades", reason=None if flow_session.get("classified_trades") else no_trade_reason,
            coverage=flow_session.get("side_classification_coverage")),
        "trade_intent": _capability(
            snapshot, "AVAILABLE" if trades else "PROVIDER_REQUIRED", role="trades",
            reason=None if trades else "Requires an eligible options trade tape.",
            coverage=(analytics.get("trade_intent", {}).get("coverage") or {}).get("trade_count")),
        "open_close": _capability(
            snapshot, "AVAILABLE" if open_close else "PROVIDER_REQUIRED", role="open_close",
            reason=None if open_close else "Requires Buy/Sell + Open/Close feed.",
            coverage=1.0 if open_close else 0.0),
        "earnings_calendar": _capability(
            snapshot, "AVAILABLE" if snapshot.get("earnings_event") else "PROVIDER_REQUIRED",
            role="earnings_calendar", reason=None if snapshot.get("earnings_event")
            else "Scheduled earnings provider unavailable.", coverage=1.0 if snapshot.get("earnings_event") else 0.0),
        "earnings_event_pricing": _capability(
            snapshot, earnings.get("status", "UNAVAILABLE") if snapshot.get("earnings_event")
            else "PROVIDER_REQUIRED", role="earnings_calendar", reason=earnings.get("reason"),
            coverage=1.0 if (earnings.get("event_straddle") or {}).get("premium_usd") is not None else 0.0),
        "historical_earnings": _capability(
            snapshot, (earnings.get("historical_report") or {}).get("status", "UNAVAILABLE"),
            role="earnings_calendar", reason="Historical earnings events are not available."
            if (earnings.get("historical_report") or {}).get("status") != "AVAILABLE" else None,
            coverage=(earnings.get("historical_report") or {}).get("event_count", 0)),
        "consensus": _capability(
            snapshot, (earnings.get("consensus") or {}).get("status", "PROVIDER_REQUIRED")
            if snapshot.get("consensus") else "PROVIDER_REQUIRED", role="consensus",
            reason=(earnings.get("consensus") or {}).get("reason") or "Consensus provider unavailable.",
            coverage=1.0 if (earnings.get("consensus") or {}).get("status") == "AVAILABLE" else 0.0),
        "guidance": _capability(
            snapshot, (earnings.get("guidance") or {}).get("status", "UNAVAILABLE"),
            role="earnings_calendar", reason=(earnings.get("guidance") or {}).get("reason"),
            coverage=1.0 if (earnings.get("guidance") or {}).get("status") == "AVAILABLE" else 0.0),
        "peer_confirmation": _capability(
            snapshot, "PROVIDER_REQUIRED", role="peer",
            reason="A configured PIT-aligned peer provider is required.", coverage=0.0),
        "forward_options_iv": _capability(
            snapshot, "AVAILABLE" if forward_diag.get("iv_eligible_contracts") else "UNAVAILABLE",
            role="chain", reason=None if forward_diag.get("iv_eligible_contracts") else
            "No long-dated contracts satisfy IV eligibility.",
            coverage=(forward.get("long_dated", {}).get("eligibility", {}).get("metric_coverage", {})
                      .get("iv", {}).get("coverage_ratio", 0.0))),
        "forward_options_oi": _capability(
            snapshot, "AVAILABLE" if forward_diag.get("oi_eligible_contracts") else oi_status,
            role="open_interest", reason=None if forward_diag.get("oi_eligible_contracts") else no_oi_reason,
            coverage=(forward.get("long_dated", {}).get("eligibility", {}).get("metric_coverage", {})
                      .get("oi", {}).get("coverage_ratio", 0.0))),
        "forward_options_directional": _capability(
            snapshot, "AVAILABLE" if open_close else "PROVIDER_REQUIRED", role="open_close",
            reason=None if open_close else "Requires Buy/Sell + Open/Close feed.",
            coverage=(forward.get("opening_directional_delta") or {}).get("coverage")),
        "options_breadth": _capability(
            snapshot, (forward.get("breadth") or {}).get("status", "PROVIDER_REQUIRED"),
            reason=(forward.get("breadth") or {}).get("reason"),
            coverage=(forward.get("breadth") or {}).get("coverage")),
        "options_lead_days": _capability(
            snapshot, (forward.get("lead_days") or {}).get("status", "NOT_IMPLEMENTED"),
            reason=(forward.get("lead_days") or {}).get("reason"), coverage=None),
    }
    # Backward-compatible aggregate aliases retain their old names while using
    # component statuses instead of the presence of any chain rows.
    capabilities["chain_structure"] = _capability(
        snapshot, "AVAILABLE" if valid_iv and valid_oi else "PARTIAL" if valid_iv or valid_oi else "UNAVAILABLE",
        role="chain", reason="Aggregate compatibility alias; inspect component capabilities.",
        coverage=max(iv_coverage, oi_coverage))
    capabilities["incremental_flow"] = capabilities["premium_flow"]
    capabilities["directional_open_close"] = capabilities["open_close"]
    capabilities["scheduled_event"] = capabilities["earnings_calendar"]
    return capabilities


def _provider_health(snapshot: dict) -> dict:
    health = {}
    role_aliases = {
        "chain": "chain", "trade": "trades", "underlying": "underlying",
        "daily_oi": "open_interest", "open_close": "open_close",
        "event": "earnings_calendar", "consensus": "consensus", "peer": "peer",
    }
    roles = snapshot.get("provider_roles") or {}
    freshness = snapshot.get("component_freshness") or {}
    for public_role, role in role_aliases.items():
        details = roles.get(role) or {}
        timing = freshness.get(role) or {}
        status = details.get("status", "UNAVAILABLE")
        health[public_role] = {
            "configured": details.get("provider") is not None,
            "connected": status in {"AVAILABLE", "PARTIAL"},
            "licensed": None if status not in {"LICENSE_REQUIRED"} else False,
            "last_successful_fetch": timing.get("fetched_at") or timing.get("received_at_utc"),
            "last_error": details.get("last_error") or details.get("reason"),
            "latest_data_as_of": timing.get("as_of") or timing.get("observation_date"),
            "received_at": timing.get("received_at_utc") or timing.get("available_at"),
            "latency": timing.get("observed_latency_seconds"),
            "coverage": details.get("coverage"),
            "provider": details.get("provider"),
            "status": status,
        }
    return health


def load_options_intelligence_params() -> dict:
    with open(CONFIG_PATH, "r", encoding="utf-8") as handle:
        return json.load(handle)


def build_options_intelligence(normalized: dict, raw: dict, exposure: dict) -> dict:
    intelligence_params = load_options_intelligence_params()
    snapshot = build_options_analytics_snapshot(
        normalized, raw,
        maximum_trade_greek_age_seconds=float(
            intelligence_params.get("trade_enrichment", {}).get(
                "maximum_trade_greek_age_seconds", 300)),
        pit_mode=raw.get("pit_mode", "LIVE_DESCRIPTIVE"))
    exposure_input = exposure
    exposure_normalized = normalized
    if snapshot["pit_mode"] == "STRICT_RESEARCH_PIT":
        exposure_normalized = {**normalized, "options": snapshot["contracts"]}
        strict_exposure_params = load_exposure_params()
        strict_exposure_params["dealer_position_model"] = exposure.get(
            "dealer_position_model", strict_exposure_params.get("dealer_position_model"))
        exposure_input = compute_exposure(exposure_normalized, strict_exposure_params)
    positioning = compute_options_positioning(snapshot, exposure_input)
    model_outputs = {exposure_input.get("dealer_position_model", "configured"): exposure_input}
    candidate_models = ["heuristic_dealer_long_call_short_put", "unsigned_absolute_gamma"]
    if exposure_normalized.get("options") and all(option.get("dealer_sign") in (-1, 1) for option in exposure_normalized["options"]):
        candidate_models.append("user_supplied_sign")
    for model in candidate_models:
        if model in model_outputs:
            continue
        params = load_exposure_params()
        params["dealer_position_model"] = model
        try:
            model_outputs[model] = compute_exposure(exposure_normalized, params)
        except ValueError:
            continue
    flips = {model: output.get("gamma_flip_level") for model, output in model_outputs.items()}
    positioning["sensitivity"]["models"] = {
        model: {"gamma_flip_level": output.get("gamma_flip_level"),
                "dealer_gamma_regime": output.get("dealer_gamma_regime"),
                "total_gex_usd_per_pct": output.get("total_gex_usd_per_pct")}
        for model, output in model_outputs.items()
    }
    positioning["sensitivity"]["model_confidence"] = gex_model_confidence(flips, snapshot["spot"])
    lead_days_history = raw.get("options_lead_days_history")
    store = raw.get("pit_episode_store")
    store_path = raw.get("pit_episode_store_path")
    if lead_days_history is None and store_path:
        from options_research import OptionsPITEpisodeStore
        store = OptionsPITEpisodeStore(store_path)
    if lead_days_history is None and store is not None and hasattr(store, "query_episodes_as_of"):
        lead_days_history = store.query_episodes_as_of(
            snapshot["as_of"], instrument_id=f"{snapshot['market']}:{snapshot['symbol']}")
    analytics = {
        "schema_version": "options-intelligence/3.0",
        "as_of": snapshot["as_of"],
        "fetched_at": snapshot["fetched_at"],
        "data_mode": snapshot["data_mode"],
        "dte_scope": normalized.get("dte_scope"),
        "provider_roles": snapshot["provider_roles"],
        "component_freshness": snapshot["component_freshness"],
        "timestamp_provenance": snapshot["timestamp_provenance"],
        "contract_coverage": snapshot["coverage"],
        "skew": compute_skew(
            snapshot,
            minimum_history=int(intelligence_params["skew"]["minimum_history"]),
            allow_delta_extrapolation=bool(intelligence_params["skew"]["allow_delta_extrapolation"]),
            delta_target_tolerance=float(intelligence_params["skew"]["delta_target_tolerance"]),
            market_holidays=intelligence_params["skew"].get("market_holidays", [])),
        "premium_flow": compute_premium_flow(snapshot),
        "trade_intent": infer_trade_intent(snapshot),
        "positioning": positioning,
        "forward_options": compute_forward_options(
            snapshot, minimum_history=int(intelligence_params["forward_positioning"]["minimum_history"]),
            regime_params=intelligence_params["forward_positioning"],
            lead_days_history=lead_days_history),
        "earnings": compute_earnings_intelligence(snapshot),
    }
    analytics["capabilities"] = _component_capabilities(snapshot, analytics)
    analytics["provider_health"] = _provider_health(snapshot)
    analytics["premium_flow"]["components"]["dealer_directionalized_gex"] = {
        "status": analytics["positioning"]["dealer_directionalized_gex"]["status"],
        "coverage": analytics["positioning"]["dealer_directionalized_gex"]["coverage"],
        "perspective": "DEALER",
        "confidence_type": "MODEL_INFERENCE",
    }
    feature = build_feature_record(snapshot, analytics)
    analytics["research"] = {
        "feature_record": feature,
        "same_time_anomaly": same_time_anomaly(feature, snapshot.get("research_peers", [])),
        "same_time_history_anomaly": same_time_history_anomaly(
            feature, snapshot.get("research_history", [])),
        "outcome_leakage_guard": "Outcomes attach only when outcome_available_at <= analysis cutoff.",
    }
    session_flow = analytics["premium_flow"].get("classifier_side", {}).get("session", {})
    delta_flow = session_flow.get("signed_delta_notional_usd")
    rr25 = analytics["skew"].get("constant_maturity", {}).get("30", {}).get("rr25")
    opening_delta = analytics["forward_options"].get("opening_directional_delta_shares")
    evidence: list[dict] = []
    if isinstance(delta_flow, (int, float)) and delta_flow != 0:
        evidence.append({"source": "TRADE_DELTA_FLOW", "sign": 1 if delta_flow > 0 else -1})
    if isinstance(opening_delta, (int, float)) and opening_delta != 0:
        evidence.append({"source": "PROVIDER_OPEN_CLOSE", "sign": 1 if opening_delta > 0 else -1})
    positive = sum(item["sign"] > 0 for item in evidence)
    negative = sum(item["sign"] < 0 for item in evidence)
    agreed = max(positive, negative)
    direction_state = ("POSITIVE_DIRECTION_EVIDENCE" if positive >= 2 and negative == 0 else
                       "NEGATIVE_DIRECTION_EVIDENCE" if negative >= 2 and positive == 0 else
                       "MIXED_EVIDENCE" if positive and negative else "INSUFFICIENT_EVIDENCE")
    analytics["summary"] = {
        "direction_evidence": {
            "state": direction_state,
            "confidence_type": "EVIDENCE_AGREEMENT",
            "confidence": {
                "data_quality_confidence": snapshot["coverage"],
                "classification_confidence": analytics["premium_flow"].get("diagnostics", {}).get("classification_quality"),
                "evidence_agreement": agreed / len(evidence) if evidence else 0,
                "historical_calibration_confidence": "UNCALIBRATED",
            },
            "evidence": evidence,
            "is_probability": False,
        },
        "volatility_pricing": {
            "status": analytics["capabilities"]["volatility_surface"]["status"],
            "state": "UPSIDE_WING_RICH" if isinstance(rr25, (int, float)) and rr25 > 0 else
                     "DOWNSIDE_WING_RICH" if isinstance(rr25, (int, float)) and rr25 < 0 else
                     "AVAILABLE_NO_STRICT_RR25" if analytics["capabilities"]["volatility_surface"]["status"] == "AVAILABLE"
                     else "UNAVAILABLE"},
        "positioning_regime": {"status": analytics["capabilities"]["oi_gex"]["status"],
                               "state": exposure_input.get("dealer_gamma_regime"),
                               "model_confidence": analytics["positioning"]["sensitivity"]["model_confidence"]["confidence"]},
        "incremental_flow": {"status": analytics["capabilities"]["premium_flow"]["status"],
                             "state": analytics["premium_flow"]["status"],
                             "coverage": analytics["capabilities"]["premium_flow"]["coverage"]},
        "mechanical_amplification": {"state": (raw.get("mechanical_state") or {}).get("state", "UNAVAILABLE")},
        "event_context": {"status": analytics["capabilities"]["earnings_calendar"]["status"],
                          "state": "EARNINGS_IMMINENT" if analytics["earnings"].get("status") in {"AVAILABLE", "PARTIAL"} else "UNAVAILABLE"},
    }
    analytics["momentum_cross_strategy"] = build_momentum_cross_strategy_contract(
        underlying=snapshot["symbol"], sector=raw.get("sector"), as_of=snapshot["as_of"],
        price_momentum=raw.get("price_momentum"),
        forward_options=analytics["forward_options"],
        leadership=analytics["forward_options"].get("price_options_matrix"),
        breadth=raw.get("breadth"),
    )
    analytics["momentum_cross_strategy"]["agent_event"] = momentum_event_from_contract(
        analytics["momentum_cross_strategy"], raw.get("previous_momentum_cross_strategy"))
    analytics["cross_strategy_evidence"] = build_cross_strategy_evidence(
        momentum_contract=analytics["momentum_cross_strategy"],
        incremental_flow=analytics["premium_flow"],
        dealer=exposure_input,
        cta=raw.get("cta"),
        breadth=raw.get("breadth"),
        mechanical=raw.get("mechanical_state"),
        previous=raw.get("previous_cross_strategy_evidence"),
        raw_deleverage_progress=raw.get("raw_deleverage_progress"),
    )
    analytics["methodology"] = DEFINITIONS
    analytics["shared_snapshot"] = {
        "schema_version": snapshot["schema_version"],
        "symbol": snapshot["symbol"],
        "market": snapshot["market"],
        "as_of": snapshot["as_of"],
        "fetched_at": snapshot["fetched_at"],
        "price_momentum_regime": raw.get("price_momentum_regime") or (raw.get("price_momentum") or {}).get("regime"),
        "contract_count": len(snapshot["contracts"]),
        # The elapsed-time DTE scenario endpoint reuses this exact normalized
        # chain so it does not fetch or normalize a second time.  Keep the
        # market parameters alongside it because repricing must use the same
        # risk-free/dividend conventions as the base analytics pass.
        "contracts": snapshot["contracts"],
        "market_params_used": snapshot.get("market_params_used", {}),
        "chain_normalization_passes": 1,
        "chain_fetches_inside_analytics": 0,
    }
    return analytics
