//! Options-intelligence report for a normalized chain and its supplied provider observations.
use crate::Result;
use crate::calendar::{Calendar, stamp};
use crate::exposure;
use crate::py::{
    dumps, first, greek, merge, num, positive, rows, sha256_hex, string, text, truthy,
};
use crate::{snapshot, surface};
use chrono::Timelike;
use indexmap::IndexMap;
use serde_json::{Map, Value, json};
use std::collections::HashSet;

fn premium_flow(snapshot: &Value) -> Value {
    let mut bucket = Map::new();
    for key in [
        "ncp_usd",
        "npp_usd",
        "call_ask_premium_usd",
        "call_bid_premium_usd",
        "put_ask_premium_usd",
        "put_bid_premium_usd",
        "gross_taker_net_premium_usd",
        "directional_net_premium_usd",
        "net_premium_usd",
        "signed_delta_shares",
        "signed_gamma",
        "signed_vega",
        "classified_premium_usd",
        "unknown_premium_usd",
        "total_gross_premium_usd",
        "call_net_premium_usd",
        "put_net_premium_usd",
    ] {
        bucket.insert(key.into(), json!(0.0));
    }
    for key in [
        "classified_trades",
        "unknown_trades",
        "total_trades",
        "delta_eligible_trades",
        "delta_notional_eligible_trades",
        "delta_missing_spot_trades",
        "delta_missing_trades",
        "vega_eligible_trades",
        "vega_missing_or_unknown_unit_trades",
        "gamma_eligible_trades",
        "gamma_missing_trades",
        "premium_eligible_trades",
        "missing_multiplier_trades",
        "trade_count_total",
        "quote_side_eligible_count",
        "classified_side_count",
        "multiplier_eligible_count",
        "delta_eligible_count",
        "delta_notional_eligible_count",
        "gamma_eligible_count",
        "vega_eligible_count",
    ] {
        bucket.insert(key.into(), json!(0));
    }
    for key in [
        "signed_delta_notional_usd",
        "classification_coverage",
        "multiplier_coverage",
        "classified_premium_coverage",
        "side_classification_coverage",
        "premium_notional_coverage",
        "delta_greek_coverage",
        "delta_notional_coverage",
        "gamma_notional_coverage",
        "vega_notional_coverage",
        "aggressor_classification_coverage",
        "quote_side_premium_coverage",
        "directional_delta_notional_coverage",
        "directional_gamma_notional_coverage",
        "directional_vega_notional_coverage",
        "delta_coverage",
        "vega_unit_coverage",
        "gamma_coverage",
    ] {
        bucket.insert(key.into(), Value::Null);
    }
    let sides = json!({"1m": bucket, "5m": bucket, "session": bucket});
    let greek = json!({"status": "UNAVAILABLE", "coverage": null,
                       "source_quality": "TRADE_OR_PIT_CHAIN_SNAPSHOT"});
    json!({
        "status": "UNAVAILABLE",
        "state": "UNAVAILABLE",
        "quality": {
            "trade_coverage": null, "delta_coverage": null, "vega_unit_coverage": null,
            "quote_freshness": "UNAVAILABLE", "history_status": "NOT_APPLICABLE",
            "multiplier_coverage": null,
        },
        "data_mode": snapshot["data_mode"],
        "classifier_side": sides,
        "quote_side": sides,
        "time_series": {"1m": [], "5m": []},
        "session_cumulative": [],
        "sweeps": [],
        "components": {
            "premium_flow": {"status": "UNAVAILABLE", "coverage": null},
            "delta_flow": greek, "gamma_flow": greek, "vega_flow": greek,
            "open_close": {"status": if truthy(&snapshot["open_close"]) {"AVAILABLE"}else{"PROVIDER_REQUIRED"}},
            "dealer_directionalized_gex": {
                "status": "UNAVAILABLE", "coverage": null, "perspective": "DEALER",
                "confidence_type": "MODEL_INFERENCE",
            },
        },
        "diagnostics": {
            "side_classification_coverage": null, "premium_notional_coverage": null,
            "delta_greek_coverage": null, "delta_notional_coverage": null,
            "gamma_notional_coverage": null, "vega_notional_coverage": null,
            "method_counts": {}, "unknown_trade_count": 0, "stale_quote_share": null,
            "stale_quote_trade_count": 0, "stale_quote_premium_usd": 0,
            "severely_stale_quote_share": null, "classification_quality": null,
            "stale_quote_threshold_ms": 2000, "max_high_confidence_quote_age_ms": 500,
            "max_usable_quote_age_ms": 2000, "delta_coverage": null, "vega_unit_coverage": null,
            "gamma_coverage": null, "multiplier_coverage": null, "missing_multiplier_count": 0,
            "missing_underlying_price_for_delta_count": 0, "missing_delta_behavior": "EXCLUDED",
            "missing_vega_unit_behavior": "MISSING_VEGA_UNIT_EXCLUDED",
        },
        "definitions": {
            "ncp_quote": "call premium executed at ask minus call premium executed at bid; midpoint/unknown excluded",
            "npp_quote": "put premium executed at ask minus put premium executed at bid; midpoint/unknown excluded",
            "classified_call_net_premium": "classifier buy-initiated call premium minus classifier sell-initiated call premium",
            "classified_put_net_premium": "classifier buy-initiated put premium minus classifier sell-initiated put premium",
            "gross_taker_net_premium": "call net premium plus put net premium",
            "directional_net_premium": "call net premium minus put net premium",
            "net_premium_usd": "DEPRECATED alias of gross_taker_net_premium_usd",
            "greek_sign": "option taker buy positive; option taker sell negative; delta retains option delta sign",
            "contract_multiplier": "verified provider/chain multiplier; 100 fallback only for non-adjusted standard US contracts",
        },
    })
}

fn capabilities(snapshot: &Value, analytics: &Value) -> Value {
    let contracts = rows(&snapshot["contracts"]);
    let share = |n: usize| {
        if contracts.is_empty() {
            0.0
        } else {
            n as f64 / contracts.len() as f64
        }
    };
    let iv_expirations: Vec<String> = contracts
        .iter()
        .filter(|c| positive(&c["iv"]).is_some())
        .map(|c| string(&c["expiration"]))
        .collect();
    let has_oi = |c: &&Value| num(&c["open_interest"]).is_some();
    let oi_count = contracts.iter().filter(has_oi).count();
    let gamma_count = contracts
        .iter()
        .filter(has_oi)
        .filter(|c| num(greek(c, "gamma")).is_some())
        .count();
    let (iv, oi) = (!iv_expirations.is_empty(), oi_count > 0);
    let (iv_share, oi_share) = (share(iv_expirations.len()), share(oi_count));
    let tenors: HashSet<String> = iv_expirations.into_iter().collect();
    let skew = &analytics["skew"];
    let nodes = rows(&skew["expiry_nodes"]);
    let wings = nodes.iter().any(|n| !n["rr25"].is_null());
    let constant = skew["constant_maturity"]
        .as_object()
        .is_some_and(|m| m.values().any(|n| n["status"] == "AVAILABLE"));
    let forward = &analytics["forward_options"];
    let metric = &forward["long_dated"]["eligibility"]["metric_coverage"];
    let strikes = &analytics["positioning"]["oi_gex"]["by_strike"];
    let state = |ok: bool| if ok { "AVAILABLE" } else { "UNAVAILABLE" };
    let either = |ready: bool, partial: bool| match (ready, partial) {
        (true, _) => "AVAILABLE",
        (_, true) => "PARTIAL",
        _ => "UNAVAILABLE",
    };
    let build = |status: &str, role: &str, reason: Option<&str>, coverage: Value| {
        let timing = &snapshot["component_freshness"][role];
        json!({
            "status": status,
            "reason": reason,
            "provider": snapshot["provider_roles"][role]["provider"],
            "coverage": coverage,
            "as_of": first(&[&timing["as_of"], &timing["observation_date"], &snapshot["as_of"]]),
            "available_at": first(&[
                &timing["available_at"], &timing["received_at_utc"], &timing["fetched_at"]]),
        })
    };
    let unless = |ok: bool, reason: &'static str| (!ok).then_some(reason);
    let unverified = !oi
        && snapshot["pit_mode"] == "STRICT_RESEARCH_PIT"
        && snapshot["provider_roles"]["open_interest"]["status"] == "PIT_AVAILABILITY_UNVERIFIED";
    let oi_status = if unverified {
        "PIT_AVAILABILITY_UNVERIFIED"
    } else {
        state(oi)
    };
    let no_oi = if unverified {
        "OI availability is not PIT-verified at this cutoff."
    } else {
        "No usable open interest is present in the normalized chain."
    };
    let needs = "PROVIDER_REQUIRED";
    let oi_block = || {
        build(
            oi_status,
            "open_interest",
            unless(oi, no_oi),
            json!(oi_share),
        )
    };
    let long_iv = forward["diagnostics"]["iv_eligible_contracts"] != 0;
    let long_oi = forward["diagnostics"]["oi_eligible_contracts"] != 0;
    let mut out = Map::new();
    let mut add = |name: &str, value: Value| out.insert(name.into(), value);
    add(
        "volatility_surface",
        build(
            state(iv),
            "chain",
            unless(iv, "No valid implied volatility observations."),
            json!(iv_share),
        ),
    );
    add(
        "listed_term_structure",
        build(
            state(iv),
            "chain",
            unless(iv, "No valid listed-expiry IV observations."),
            json!(iv_share),
        ),
    );
    let reason = if iv {
        "Listed-expiry IV exists but strict tenor bracketing is unavailable."
    } else {
        "No valid IV observations."
    };
    add(
        "constant_maturity_volatility",
        build(
            either(constant, iv),
            "chain",
            unless(constant, reason),
            json!(iv_share),
        ),
    );
    let reason = if iv {
        "Delta wings are not fully bracketed."
    } else {
        "No valid IV surface."
    };
    let tenor_share = if iv {
        nodes.len() as f64 / tenors.len() as f64
    } else {
        0.0
    };
    add(
        "skew_surface",
        build(
            either(wings, iv),
            "chain",
            unless(wings, reason),
            json!(tenor_share),
        ),
    );
    let rr_ready = skew["rr25_history"]
        .as_object()
        .is_some_and(|h| h.values().any(|r| r["percentile"]["status"] == "AVAILABLE"));
    add(
        "rr25_history",
        build(
            if rr_ready {
                "AVAILABLE"
            } else if wings {
                "INSUFFICIENT_HISTORY"
            } else {
                "UNAVAILABLE"
            },
            "chain",
            if rr_ready {
                None
            } else if wings {
                Some("Insufficient PIT skew history.")
            } else {
                Some("Current RR25 is unavailable.")
            },
            skew["coverage"]["history_count"].clone(),
        ),
    );
    add("oi_profile", oi_block());
    add("oi_wall", oi_block());
    let enough = forward["diagnostics"]["history_status"] == "SUFFICIENT";
    add(
        "oi_history",
        build(
            if enough {
                "AVAILABLE"
            } else if oi {
                "INSUFFICIENT_HISTORY"
            } else {
                oi_status
            },
            "open_interest",
            (!enough).then_some("Verified distinct OI sessions are below the configured minimum."),
            forward["diagnostics"]["verified_oi_session_count"].clone(),
        ),
    );
    let gex = (gamma_count > 0 && truthy(strikes)) || oi;
    add(
        "oi_gex",
        build(
            if gex { "AVAILABLE" } else { oi_status },
            "open_interest",
            unless(gamma_count > 0, no_oi),
            json!(share(gamma_count)),
        ),
    );
    let trades = truthy(&snapshot["trades"]);
    let flow = &analytics["premium_flow"];
    let positions = &analytics["positioning"];
    let session = &flow["classifier_side"]["session"];
    let quote = &flow["quote_side"]["session"];
    let empty = if trades { "UNAVAILABLE" } else { needs };
    let missing_reason = if trades {
        "No eligible classified trades."
    } else {
        "Requires Trade + prior NBBO feed."
    };
    add(
        "volume_gex",
        build(
            if trades && truthy(&positions["volume_gex"]["by_strike"]) {
                "AVAILABLE"
            } else {
                empty
            },
            "trades",
            (!trades).then_some(missing_reason),
            positions["volume_gex"]["coverage"].clone(),
        ),
    );
    add(
        "dealer_directionalized_gex",
        build(
            if trades {
                text(&positions["dealer_directionalized_gex"]["status"], empty)
            } else {
                empty
            },
            "trades",
            (!trades).then_some(missing_reason),
            positions["dealer_directionalized_gex"]["coverage"].clone(),
        ),
    );
    add(
        "premium_flow",
        build(
            if trades {
                text(&flow["status"], "UNAVAILABLE")
            } else {
                needs
            },
            "trades",
            (!trades).then_some(missing_reason),
            quote["quote_side_premium_coverage"].clone(),
        ),
    );
    let classified = truthy(&session["classified_trades"]);
    add(
        "classified_aggressor_flow",
        build(
            if num(&session["side_classification_coverage"]) == Some(1.0) {
                "AVAILABLE"
            } else if classified {
                "PARTIAL"
            } else {
                empty
            },
            "trades",
            (!classified).then_some(missing_reason),
            session["side_classification_coverage"].clone(),
        ),
    );
    add(
        "trade_intent",
        build(
            if trades { "AVAILABLE" } else { needs },
            "trades",
            (!trades).then_some("Requires an eligible options trade tape."),
            analytics["trade_intent"]["coverage"]["trade_count"].clone(),
        ),
    );
    let has_oc = truthy(&snapshot["open_close"]);
    let oc_status = if has_oc { "AVAILABLE" } else { needs };
    let open_close = (!has_oc).then_some("Requires Buy/Sell + Open/Close feed.");
    add(
        "open_close",
        build(
            oc_status,
            "open_close",
            open_close,
            json!(if has_oc { 1.0 } else { 0.0 }),
        ),
    );
    let earnings = &analytics["earnings"];
    let event = truthy(&snapshot["earnings_event"]);
    let share = |ok: bool| json!(if ok { 1.0 } else { 0.0 });
    add(
        "earnings_calendar",
        build(
            if event { "AVAILABLE" } else { needs },
            "earnings_calendar",
            (!event).then_some("Scheduled earnings provider unavailable."),
            share(event),
        ),
    );
    add(
        "earnings_event_pricing",
        build(
            if event {
                text(&earnings["status"], "UNAVAILABLE")
            } else {
                needs
            },
            "earnings_calendar",
            earnings["reason"].as_str(),
            share(!earnings["event_straddle"]["premium_usd"].is_null()),
        ),
    );
    let history = &earnings["historical_report"];
    add(
        "historical_earnings",
        build(
            text(&history["status"], "UNAVAILABLE"),
            "earnings_calendar",
            (history["status"] != "AVAILABLE")
                .then_some("Historical earnings events are not available."),
            json!(history["event_count"].as_u64().unwrap_or(0)),
        ),
    );
    let consensus = &earnings["consensus"];
    add(
        "consensus",
        build(
            if truthy(&snapshot["consensus"]) {
                text(&consensus["status"], needs)
            } else {
                needs
            },
            "consensus",
            Some(text(
                &consensus["reason"],
                "Consensus provider unavailable.",
            )),
            share(consensus["status"] == "AVAILABLE"),
        ),
    );
    let guidance = &earnings["guidance"];
    add(
        "guidance",
        build(
            text(&guidance["status"], "UNAVAILABLE"),
            "earnings_calendar",
            guidance["reason"].as_str(),
            share(guidance["status"] == "AVAILABLE"),
        ),
    );
    add(
        "peer_confirmation",
        build(
            needs,
            "peer",
            Some("A configured PIT-aligned peer provider is required."),
            json!(0.0),
        ),
    );
    add(
        "forward_options_iv",
        build(
            state(long_iv),
            "chain",
            unless(long_iv, "No long-dated contracts satisfy IV eligibility."),
            metric["iv"]["coverage_ratio"].clone(),
        ),
    );
    add(
        "forward_options_oi",
        build(
            if long_oi { "AVAILABLE" } else { oi_status },
            "open_interest",
            unless(long_oi, no_oi),
            metric["oi"]["coverage_ratio"].clone(),
        ),
    );
    add(
        "forward_options_directional",
        build(
            oc_status,
            "open_close",
            open_close,
            forward["opening_directional_delta"]["coverage"].clone(),
        ),
    );
    let detached = |status: &Value, reason: &Value| {
        json!({"status": status, "reason": reason, "provider": null, "coverage": null,
               "as_of": snapshot["as_of"], "available_at": null})
    };
    for (name, key) in [
        ("options_breadth", "breadth"),
        ("options_lead_days", "lead_days"),
    ] {
        add(name, {
            let mut entry = detached(&forward[key]["status"], &forward[key]["reason"]);
            entry["coverage"] = forward[key]["coverage"].clone();
            entry
        });
    }
    add(
        "chain_structure",
        build(
            either(iv && oi, iv || oi),
            "chain",
            Some("Aggregate compatibility alias; inspect component capabilities."),
            json!(iv_share.max(oi_share)),
        ),
    );
    for (alias, name) in [
        ("incremental_flow", "premium_flow"),
        ("directional_open_close", "open_close"),
        ("scheduled_event", "earnings_calendar"),
    ] {
        let value = out[name].clone();
        out.insert(alias.into(), value);
    }
    Value::Object(out)
}

fn provider_health(snapshot: &Value) -> Value {
    let mut health = Map::new();
    for (public, role) in [
        ("chain", "chain"),
        ("trade", "trades"),
        ("underlying", "underlying"),
        ("daily_oi", "open_interest"),
        ("open_close", "open_close"),
        ("event", "earnings_calendar"),
        ("consensus", "consensus"),
        ("peer", "peer"),
    ] {
        let details = &snapshot["provider_roles"][role];
        let timing = &snapshot["component_freshness"][role];
        let status = text(&details["status"], "UNAVAILABLE");
        health.insert(public.into(), json!({
            "configured": !details["provider"].is_null(),
            "connected": status == "AVAILABLE" || status == "PARTIAL",
            "licensed": (status == "LICENSE_REQUIRED").then_some(false),
            "last_successful_fetch": first(&[&timing["fetched_at"], &timing["received_at_utc"]]),
            "last_error": first(&[&details["last_error"], &details["reason"]]),
            "latest_data_as_of": first(&[&timing["as_of"], &timing["observation_date"]]),
            "received_at": first(&[&timing["received_at_utc"], &timing["available_at"]]),
            "latency": timing["observed_latency_seconds"],
            "coverage": details["coverage"],
            "provider": details["provider"],
            "status": status,
        }));
    }
    Value::Object(health)
}

fn research(snapshot: &Value, analytics: &Value) -> Result<Value> {
    let skew = &analytics["skew"]["constant_maturity"]["30"];
    let mut observed = rows(&snapshot["contracts"])
        .iter()
        .filter(|c| !c["open_interest"].is_null())
        .peekable();
    let verified = observed.peek().is_some()
        && observed.all(|c| {
            c["oi_pit_status"] == "PIT_VERIFIED"
                || truthy(&c["oi_available_at"])
                || truthy(&c["open_interest_available_at"])
        });
    let mut components = Vec::new();
    if !skew["rr25"].is_null() || !skew["bf25"].is_null() {
        components.push("skew");
    }
    components.extend(["trade_premium", "price"]);
    if truthy(&snapshot["earnings_event"]) {
        components.push("event_calendar");
    }
    if verified {
        components.push("oi");
    }
    let gate = |v: &Value| if verified { v.clone() } else { Value::Null };
    let features = json!({
        "rr25_30d": skew["rr25"],
        "bf25_30d": skew["bf25"],
        "ncp_session": analytics["premium_flow"]["classifier_side"]["session"]["ncp_usd"],
        "npp_session": analytics["premium_flow"]["classifier_side"]["session"]["npp_usd"],
        "forward_long_oi":
            gate(&analytics["forward_options"]["long_dated"]["total"]["open_interest"]),
        "oi_gex": gate(&analytics["positioning"]["oi_gex"]["total_usd_per_pct"]),
    });
    let cutoff = stamp(text(&snapshot["as_of"], ""), None)?;
    let bucket_of = |at: crate::calendar::Stamp| {
        let local = at.with_timezone(&chrono_tz::America::New_York);
        (local.hour() * 60 + local.minute()) / 30
    };
    let bucket = bucket_of(cutoff);
    let peers: Vec<_> = rows(&snapshot["research_peers"])
        .iter()
        .filter(|r| r["feature_as_of"] == snapshot["as_of"])
        .collect();
    let history: Vec<_> = rows(&snapshot["research_history"])
        .iter()
        .filter(|r| {
            let observed = stamp(text(&r["feature_as_of"], ""), None);
            let known = first(&[&r["available_at"], &r["fetched_at"], &r["feature_as_of"]]);
            observed.is_ok_and(|at| at < cutoff && bucket_of(at) == bucket)
                && stamp(text(&known, ""), None).is_ok_and(|at| at <= cutoff)
        })
        .collect();
    let scores = |sample: &[&Value], minimum: usize| -> Map<String, Value> {
        features
            .as_object()
            .into_iter()
            .flatten()
            .map(|(key, current)| {
                let values: Vec<_> = sample
                    .iter()
                    .filter_map(|r| r["features"][key].as_f64())
                    .collect();
                let score = current
                    .as_f64()
                    .filter(|_| values.len() >= minimum)
                    .map(|v| {
                        let mean = values.iter().sum::<f64>() / values.len() as f64;
                        let variance = values.iter().map(|x| (x - mean).powi(2)).sum::<f64>()
                            / (values.len() - 1) as f64;
                        if variance > 0.0 {
                            (v - mean) / variance.sqrt()
                        } else {
                            0.0
                        }
                    });
                (key.clone(), json!(score))
            })
            .collect()
    };
    Ok(json!({
        "feature_record": {
            "schema_version": "options-feature/2.0",
            "instrument_id": instrument(snapshot),
            "feature_as_of": snapshot["as_of"],
            "features": features,
            "pit_mode": "STRICT_RESEARCH_PIT",
            "pit_verified": verified,
            "verified_components": components,
            "unverified_components": if verified { json!([]) } else { json!(["oi"]) },
            "excluded_components": if verified {
                json!([])
            } else {
                json!(["forward_long_oi", "oi_gex", "oi_expansion"])
            },
            "outcome": null,
            "outcome_available_at": null,
        },
        "same_time_anomaly": {
            "status": if peers.len()>=5 {"AVAILABLE"} else {"INSUFFICIENT_CROSS_SECTION"}, "comparison_as_of": snapshot["as_of"],
            "peer_count": peers.len(), "z_scores": scores(&peers,5), "same_timestamp_enforced": true,
        },
        "same_time_history_anomaly": {
            "status": if history.len()>=20 {"AVAILABLE"}else{"INSUFFICIENT_HISTORY"}, "bucket_minutes": 30,
            "timezone": "America/New_York",
            "bucket": bucket,
            "history_count": history.len(), "z_scores": scores(&history,20), "same_time_of_day_enforced": true,
        },
        "outcome_leakage_guard": "Outcomes attach only when outcome_available_at <= analysis cutoff.",
    }))
}

pub fn instrument(value: &Value) -> String {
    format!("{}:{}", string(&value["market"]), string(&value["symbol"]))
}

fn present(row: &Value, names: &[&str]) -> Value {
    names
        .iter()
        .map(|n| &row[*n])
        .find(|v| !v.is_null())
        .cloned()
        .unwrap_or_default()
}

/// A named state in upper case, or UNAVAILABLE.
fn state(row: &Value, names: &[&str]) -> String {
    let values: Vec<&Value> = names.iter().map(|n| &row[*n]).collect();
    match first(&values) {
        Value::Null => "UNAVAILABLE".into(),
        v => string(&v).to_uppercase(),
    }
}

fn momentum_contract(snapshot: &Value, raw: &Value, forward: &Value) -> Value {
    let (price, breadth) = (&raw["price_momentum"], &raw["breadth"]);
    let regime = first(&[
        &present(price, &["lifecycle", "regime", "state"]),
        &json!("UNAVAILABLE"),
    ]);
    json!({
        "schema_version": "1.0",
        "underlying": snapshot["symbol"],
        "sector": raw["sector"],
        "as_of": snapshot["as_of"],
        "price_momentum": {
            "regime": regime,
            "m3m": present(price, &["momentum_3m_z", "m3m"]),
            "m12m": present(price, &["momentum_12m_z", "m12m"]),
            "acceleration": price["acceleration"],
            "relative_strength": present(price, &["market_relative_strength_3m", "relative_strength"]),
            "volume_expansion": present(price, &["volume_expansion", "volume_confirmation"]),
        },
        "forward_options": {
            "regime": forward["regime"],
            "data_mode": forward["data_mode"],
            "oi_expansion_20d":forward["expansion"]["20d"]["oi"], "delta_oi_expansion_20d":forward["expansion"]["20d"]["delta_equivalent_notional_usd"],
            "vega_expansion_20d":forward["expansion"]["20d"]["vega_oi_per_vol_point"], "iv_momentum_20d":forward["iv_momentum"]["20d"],
            "relative_iv_momentum_20d": forward["relative_iv_momentum_20d"], "opening_directional_delta": forward["opening_directional_delta"]["value"],
            "opening_directional_vega": forward["opening_directional_vega"]["value"],
        },
        "leadership": {
            "regime": forward["price_options_matrix"]["state"],
            "options_lead_days":forward["lead_days"]["value"],
        },
        "breadth": {
            "price_momentum_breadth": present(breadth, &["value", "breadth"]),
            "forward_options_breadth":forward["breadth"]["value"],
            "regime": present(breadth, &["regime", "direction", "state"]),
        },
        "quality": {
            "coverage": forward["diagnostics"]["coverage"],
            "history_status": forward["diagnostics"]["history_status"],
            "options_data_mode": forward["data_mode"],
            "forward_options_quality": forward["quality"],
            "calibration_status": forward["calibration_status"],
        },
    })
}

fn momentum_event(contract: &Value, previous: &Value) -> Value {
    let (price, forward) = (&contract["price_momentum"], &contract["forward_options"]);
    let regime_of = |v: &Value, k: &str| state(&v[k], &["regime"]);
    let price_regime = regime_of(contract, "price_momentum");
    let forward_regime = regime_of(contract, "forward_options");
    let breadth_regime = regime_of(contract, "breadth");
    let unavailable = json!("UNAVAILABLE");
    let prior = first(&[&previous["leadership"]["regime"], &unavailable]);
    let current = first(&[&contract["leadership"]["regime"], &unavailable]);
    let event = match (price_regime.as_str(), breadth_regime.as_str()) {
        _ if forward_regime == "UNWINDING" => Some("OPTIONS_POSITIONING_UNWIND"),
        _ if current == "OPTIONS_LED_EARLY_MOMENTUM" => Some("OPTIONS_LED_EARLY_MOMENTUM"),
        _ if forward_regime == "POSITIONING_BUILDING" => Some("FORWARD_POSITIONING_BUILDING"),
        ("ACCELERATING" | "STRONG", _) => Some("PRICE_MOMENTUM_CONFIRMED"),
        (_, "BROADENING" | "IMPROVING") => Some("LEADERSHIP_BROADENING"),
        (_, "NARROWING" | "DETERIORATING") => Some("LEADERSHIP_NARROWING"),
        ("UNWIND" | "EXHAUSTION CANDIDATE" | "DECELERATING", _) => Some("MOMENTUM_EXHAUSTION_RISK"),
        _ => None,
    };
    let evidence = json!({
        "price_regime": price["regime"],
        "momentum_acceleration": price["acceleration"],
        "relative_strength": price["relative_strength"],
        "forward_options_regime": forward["regime"],
        "delta_oi_expansion_20d_percentile": null, "vega_expansion_20d_percentile": null,
        "relative_iv_momentum_percentile": null, "opening_directional_delta_percentile": null,
        "opening_directional_vega_percentile": null,
        "observed_values": {
            "delta_oi_expansion_20d":forward["delta_oi_expansion_20d"], "vega_expansion_20d":forward["vega_expansion_20d"],
            "relative_iv_momentum_20d": forward["relative_iv_momentum_20d"], "opening_directional_delta": forward["opening_directional_delta"],
            "opening_directional_vega": forward["opening_directional_vega"],
        },
    });
    let named = |states: &[&str]| -> Vec<String> {
        states
            .contains(&price_regime.as_str())
            .then(|| format!("Price Momentum is {price_regime}"))
            .into_iter()
            .collect()
    };
    let mut drivers = named(&["EARLY", "ACCELERATING", "STRONG"]);
    if matches!(
        forward_regime.as_str(),
        "POSITIONING_BUILDING" | "CONFIRMED_ACCUMULATION"
    ) {
        drivers.insert(0, format!("Forward Options is {forward_regime}"));
    }
    let mut contrary = named(&["DECELERATING", "UNWIND", "UNAVAILABLE"]);
    if forward_regime == "HEDGING_DOMINATED" {
        contrary.insert(
            0,
            "Volatility demand is hedging-dominated, not clean directional accumulation".into(),
        );
    }
    let quality = &contract["quality"];
    let independent = current != "UNAVAILABLE" && current != "MIXED_WATCH";
    let hashed = json!({
        "underlying": contract["underlying"],
        "sector": contract["sector"],
        "current_state": current,
        "evidence": evidence,
        "drivers":drivers,
        "contrary_evidence":contrary,
        "coverage": quality["coverage"],
        "confidence": {
            "type": "EVIDENCE_QUALITY_NOT_DIRECTION_PROBABILITY",
            "evidence_completeness": quality["coverage"],
            "data_quality": quality["forward_options_quality"],
            "history_status": quality["history_status"],
            "independent_confirmation": independent,
        },
    });
    let hash = sha256_hex(&dumps(&hashed, true), 20);
    let crossing = regime_of(previous, "forward_options") != forward_regime
        || regime_of(previous, "price_momentum") != price_regime
        || regime_of(previous, "breadth") != breadth_regime;
    let changed = prior != current;
    let valid = truthy(&contract["underlying"]) && event.is_some() && (changed || crossing);
    let emitted = valid && previous["agent_event"]["state_hash"] != hash;
    merge(
        &hashed,
        json!({
            "schema_version": "1.0",
            "previous_state": prior,
            "as_of": contract["as_of"],
            "event": event.filter(|_| emitted),
            "state_hash": hash,
            "emitted": emitted,
            "deduplicated": !emitted,
            "transition": changed,
            "threshold_crossing": crossing,
            "confidence_meaning": "EVIDENCE_COMPLETENESS_QUALITY_PERSISTENCE_CONFIRMATION_NOT_DIRECTION_PROBABILITY",
            "is_direction_probability": false,
        }),
    )
}

fn cross_strategy(
    contract: &Value,
    exposure: &Value,
    raw: &Value,
    flow_delta: Option<f64>,
) -> Value {
    let (mut confirmed, mut contrary) = (Vec::new(), Vec::new());
    let item = |factor: &str, state: &str| json!({"factor": factor, "state": state});
    let lifecycle = state(
        &contract["price_momentum"],
        &["lifecycle", "regime", "state"],
    );
    match lifecycle.as_str() {
        "UNWIND" | "REVERSING" | "EXHAUSTION CANDIDATE" => {
            confirmed.push(item("momentum", &lifecycle));
        }
        "ACCELERATING" | "STRONG" => contrary.push(item("momentum", &lifecycle)),
        _ => {}
    }
    let forward_regime = state(&contract["forward_options"], &["regime"]);
    match forward_regime.as_str() {
        "UNWINDING" | "CONFIRMED_DISTRIBUTION" => {
            confirmed.push(item("forward_options", &forward_regime))
        }
        "POSITIONING_BUILDING" | "CONFIRMED_ACCUMULATION" => {
            contrary.push(item("forward_options", &forward_regime))
        }
        _ => {}
    }
    if flow_delta.is_some_and(|v| v < 0.0) {
        confirmed.push(item("incremental_options_flow", "DEFENSIVE"));
    } else if flow_delta.is_some_and(|v| v > 0.0) {
        contrary.push(item("incremental_options_flow", "RISK_SEEKING"));
    }
    let breadth = state(&contract["breadth"], &["direction", "regime", "state"]);
    match breadth.as_str() {
        "DETERIORATING" | "NARROWING" => confirmed.push(item("breadth", &breadth)),
        "IMPROVING" | "BROADENING" => contrary.push(item("breadth", &breadth)),
        _ => {}
    }
    let cta = state(&raw["cta"], &["state", "regime"]);
    if cta.contains("WEAKEN") || cta == "SHORT" || cta == "SELLING" {
        confirmed.push(item("cta", &cta));
    } else if cta.contains("LONG") {
        contrary.push(item("cta", &cta));
    }
    // Exposure regimes are long/short/neutral, which the evidence matrix does not count.
    debug_assert!(!text(&exposure["dealer_gamma_regime"], "").contains("gamma"));
    let previous = &raw["previous_cross_strategy_evidence"];
    let unwound = confirmed.len() >= 2;
    let current = if unwound {
        "CROSS_STRATEGY_UNWIND_CONFIRMED"
    } else {
        "WATCH"
    };
    let event = !previous.is_null() && unwound && previous["state"] != current;
    let hashed = json!({"state": current, "confirmed": confirmed, "contrary": contrary});
    json!({
        "state": current,
        "minimum_confirmations": 2,
        "confirmation_count": confirmed.len(),
        "mechanical_context": merge(&raw["mechanical_state"], json!({})),
        "agent_event": event.then_some(current),
        "state_hash": sha256_hex(&dumps(&hashed, true), 20),
        "deduplicated": !event && previous["state"] == current,
        "raw_deleverage_progress": raw["raw_deleverage_progress"],
        "momentum_contract_schema_version": contract["schema_version"],
        "options_recalculated": false,
        "interpretation_limit": "Gamma and mechanical state describe amplification/absorption; they are not direction by themselves.",
        "confirmed": confirmed,
        "contrary": contrary,
    })
}

/// Build the intelligence envelope with the bundled classifier defaults.
pub fn build(
    normalized: &Value,
    exposure: &Value,
    exposure_params: &Value,
    params: &Value,
    calendar: &Calendar,
) -> Result<Value> {
    let classifier = serde_json::from_str(include_str!("../../../config/classify_params.json"))
        .map_err(|e| e.to_string())?;
    build_with_classifier(
        normalized,
        exposure,
        exposure_params,
        params,
        &classifier,
        calendar,
    )
}

pub(crate) fn build_with_classifier(
    normalized: &Value,
    exposure: &Value,
    exposure_params: &Value,
    params: &Value,
    classify_params: &Value,
    calendar: &Calendar,
) -> Result<Value> {
    let raw = normalized;
    let greek_age =
        num(&params["trade_enrichment"]["maximum_trade_greek_age_seconds"]).unwrap_or(300.0);
    let snapshot = snapshot::build(normalized, greek_age)?;
    let strict_chain;
    let strict_exposure;
    let (pricing_chain, exposure) = if snapshot["pit_mode"] == "STRICT_RESEARCH_PIT" {
        strict_chain =
            crate::dte::with_options(normalized, rows(&snapshot["contracts"]).to_vec(), None);
        strict_exposure = exposure::compute(
            &strict_chain,
            exposure_params,
            exposure["dealer_position_model"].as_str(),
            calendar,
        )?;
        (&strict_chain, &strict_exposure)
    } else {
        (normalized, exposure)
    };
    let mut models: IndexMap<String, Value> = IndexMap::new();
    let configured = text(&exposure["dealer_position_model"], "configured");
    models.insert(configured.into(), exposure.clone());
    let options = rows(&pricing_chain["options"]);
    let signed = !options.is_empty()
        && options
            .iter()
            .all(|o| num(&o["dealer_sign"]).is_some_and(|s| s.abs() == 1.0));
    for model in [exposure::HEURISTIC, exposure::UNSIGNED]
        .into_iter()
        .chain(signed.then_some(exposure::SUPPLIED))
    {
        if !models.contains_key(model) {
            let output = exposure::compute(pricing_chain, exposure_params, Some(model), calendar)?;
            models.insert(model.into(), output);
        }
    }
    let mut positioning = exposure::positioning(&snapshot, exposure, &models, calendar)?;
    let tape = crate::tape::classify(rows(&snapshot["trades"]), classify_params)?;
    crate::tape::flow::positioning(
        &mut positioning,
        &tape.legs,
        num(&snapshot["spot"]).unwrap_or(0.0),
    );
    let cutoff = stamp(text(&snapshot["as_of"], ""), None)?.to_utc();
    let mut flow = crate::tape::flow::compute(premium_flow(&snapshot), &tape, cutoff);
    for key in ["status", "coverage"] {
        flow["components"]["dealer_directionalized_gex"][key] =
            positioning["dealer_directionalized_gex"][key].clone();
    }
    let mut analytics = json!({
        "schema_version": "options-intelligence/3.0",
        "as_of": snapshot["as_of"],
        "fetched_at": snapshot["fetched_at"],
        "data_mode": snapshot["data_mode"],
        "dte_scope": normalized["dte_scope"],
        "provider_roles": snapshot["provider_roles"],
        "component_freshness": snapshot["component_freshness"],
        "timestamp_provenance": snapshot["timestamp_provenance"],
        "contract_coverage": snapshot["coverage"],
        "skew": surface::skew(&snapshot, &params["skew"], calendar)?,
        "premium_flow":flow,
        "trade_intent":crate::tape::intent::infer(&tape,&snapshot,cutoff),
        "positioning": positioning,
        "forward_options": surface::forward(&snapshot, &params["forward_positioning"])?,
        "earnings":crate::earnings::compute(&snapshot)?,
    });
    let capabilities = capabilities(&snapshot, &analytics);
    analytics["provider_health"] = provider_health(&snapshot);
    analytics["research"] = research(&snapshot, &analytics)?;
    let rr25 = num(&analytics["skew"]["constant_maturity"]["30"]["rr25"]);
    let surface_status = &capabilities["volatility_surface"]["status"];
    let flow_delta =
        num(&analytics["premium_flow"]["classifier_side"]["session"]["signed_delta_notional_usd"]);
    let evidence: Vec<_> = [
        ("TRADE_DELTA_FLOW", flow_delta),
        (
            "PROVIDER_OPEN_CLOSE",
            num(&analytics["forward_options"]["opening_directional_delta_shares"]),
        ),
    ]
    .into_iter()
    .filter_map(|(k, v)| Some((k, v?)))
    .filter(|(_, v)| *v != 0.0)
    .map(|(k, v)| json!({"source":k,"sign":if v>0.0{1}else{-1}}))
    .collect();
    let positive = evidence.iter().filter(|r| r["sign"] == 1).count();
    let negative = evidence.len() - positive;
    analytics["summary"] = json!({
        "direction_evidence": {
            "state": if positive>=2 {"POSITIVE_DIRECTION_EVIDENCE"} else if negative>=2{"NEGATIVE_DIRECTION_EVIDENCE"}else if positive>0 && negative>0{"MIXED_EVIDENCE"}else{"INSUFFICIENT_EVIDENCE"},
            "confidence_type": "EVIDENCE_AGREEMENT",
            "confidence": {
                "data_quality_confidence": snapshot["coverage"],
                "classification_confidence": analytics["premium_flow"]["diagnostics"]["classification_quality"],
                "evidence_agreement": if evidence.is_empty(){json!(0)}else{json!(positive.max(negative) as f64/evidence.len() as f64)},
                "historical_calibration_confidence": "UNCALIBRATED",
            },
            "evidence": evidence,
            "is_probability": false,
        },
        "volatility_pricing": {
            "status": surface_status,
            "state": match rr25 {
                Some(x) if x > 0.0 => "UPSIDE_WING_RICH",
                Some(x) if x < 0.0 => "DOWNSIDE_WING_RICH",
                _ if surface_status == "AVAILABLE" => "AVAILABLE_NO_STRICT_RR25",
                _ => "UNAVAILABLE",
            },
        },
        "positioning_regime": {
            "status": capabilities["oi_gex"]["status"],
            "state": exposure["dealer_gamma_regime"],
            "model_confidence":
                analytics["positioning"]["sensitivity"]["model_confidence"]["confidence"],
        },
        "incremental_flow": {
            "status":capabilities["premium_flow"]["status"],"state":analytics["premium_flow"]["status"],"coverage":capabilities["premium_flow"]["coverage"],
        },
        "mechanical_amplification": {
            "state": first(&[&raw["mechanical_state"]["state"], &json!("UNAVAILABLE")]),
        },
        "event_context": {"status":capabilities["earnings_calendar"]["status"], "state": if matches!(analytics["earnings"]["status"].as_str(),Some("AVAILABLE"|"PARTIAL")) {"EARNINGS_IMMINENT"} else {"UNAVAILABLE"}},
    });
    analytics["capabilities"] = capabilities;
    let mut contract = momentum_contract(&snapshot, raw, &analytics["forward_options"]);
    analytics["cross_strategy_evidence"] = cross_strategy(&contract, exposure, raw, flow_delta);
    contract["agent_event"] = momentum_event(&contract, &raw["previous_momentum_cross_strategy"]);
    analytics["momentum_cross_strategy"] = contract;
    analytics["methodology"] = serde_json::from_str(include_str!("../assets/methodology.json"))
        .map_err(|e| e.to_string())?;
    analytics["shared_snapshot"] = json!({
        "schema_version": snapshot["schema_version"],
        "symbol": snapshot["symbol"],
        "market": snapshot["market"],
        "as_of": snapshot["as_of"],
        "fetched_at": snapshot["fetched_at"],
        "price_momentum_regime":
            first(&[&raw["price_momentum_regime"], &raw["price_momentum"]["regime"]]),
        "contract_count": rows(&snapshot["contracts"]).len(),
        "contracts": snapshot["contracts"],
        "market_params_used": snapshot["market_params_used"],
        "chain_normalization_passes": 1,
        "chain_fetches_inside_analytics": 0,
    });
    Ok(analytics)
}
