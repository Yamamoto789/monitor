//! Projections from a single captured mechanical snapshot and options intelligence.
//! Only the caller performs option acquisition, batching and caching.
use super::{
    evidence::{first, state_hash},
    *,
};

fn pick<'a>(v: &'a V, keys: &[&str]) -> &'a V {
    keys.iter()
        .map(|&k| &v[k])
        .find(|x| !x.is_null())
        .unwrap_or(&V::Null)
}
fn default(v: &V, key: &str) -> V {
    v.get(key).cloned().unwrap_or_else(|| json!("UNAVAILABLE"))
}

/// Map price and option fields independently. No directional score is constructed.
pub fn momentum_contract(
    symbol: &str,
    sector: &V,
    as_of: &V,
    price: &V,
    forward: &V,
    breadth: &V,
) -> V {
    let leadership = &forward["price_options_matrix"];
    let exp = &forward["expansion"]["20d"];
    let diagnostics = &forward["diagnostics"];
    json!({"schema_version":"1.0","underlying":symbol,"sector":sector,"as_of":as_of,
        "price_momentum":{"regime":first(price,&["lifecycle","regime","state"]),
            "m3m":pick(price,&["momentum_3m_z","m3m"]),"m12m":pick(price,&["momentum_12m_z","m12m"]),
            "acceleration":price["acceleration"],"relative_strength":pick(price,&["market_relative_strength_3m","relative_strength"]),
            "volume_expansion":pick(price,&["volume_expansion","volume_confirmation"])},
        "forward_options":{"regime":default(forward,"regime"),"data_mode":default(forward,"data_mode"),
            "oi_expansion_20d":exp["oi"],"delta_oi_expansion_20d":exp["delta_equivalent_notional_usd"],"vega_expansion_20d":exp["vega_oi_per_vol_point"],
            "iv_momentum_20d":forward["iv_momentum"]["20d"],"relative_iv_momentum_20d":forward["relative_iv_momentum_20d"],
            "opening_directional_delta":forward["opening_directional_delta"]["value"],"opening_directional_vega":forward["opening_directional_vega"]["value"]},
        "leadership":{"regime":first(leadership,&["state","regime","direction"]),"options_lead_days":forward["lead_days"]["value"]},
        "breadth":{"price_momentum_breadth":pick(breadth,&["value","breadth"]),"forward_options_breadth":forward["breadth"]["value"],
            "regime":pick(breadth,&["regime","direction","state"])},
        "quality":{"coverage":diagnostics["coverage"],"history_status":diagnostics["history_status"],"options_data_mode":default(forward,"data_mode"),
            "forward_options_quality":forward["quality"],"calibration_status":forward["calibration_status"]}})
}

pub fn momentum_event(contract: &V, previous: &V) -> V {
    let price = &contract["price_momentum"];
    let forward = &contract["forward_options"];
    let regime = |v: &V| first(v, &["regime"]).to_uppercase();
    let lead = first(&contract["leadership"], &["regime"]);
    let prior = first(&previous["leadership"], &["regime"]);
    let pf = regime(forward);
    let pp = regime(price);
    let pb = regime(&contract["breadth"]);
    let event = if pf == "UNWINDING" {
        Some("OPTIONS_POSITIONING_UNWIND")
    } else if lead == "OPTIONS_LED_EARLY_MOMENTUM" {
        Some("OPTIONS_LED_EARLY_MOMENTUM")
    } else if pf == "POSITIONING_BUILDING" {
        Some("FORWARD_POSITIONING_BUILDING")
    } else if matches!(pp.as_str(), "ACCELERATING" | "STRONG") {
        Some("PRICE_MOMENTUM_CONFIRMED")
    } else if matches!(pb.as_str(), "BROADENING" | "IMPROVING") {
        Some("LEADERSHIP_BROADENING")
    } else if matches!(pb.as_str(), "NARROWING" | "DETERIORATING") {
        Some("LEADERSHIP_NARROWING")
    } else if matches!(
        pp.as_str(),
        "UNWIND" | "EXHAUSTION CANDIDATE" | "DECELERATING"
    ) {
        Some("MOMENTUM_EXHAUSTION_RISK")
    } else {
        None
    };
    let mut drivers = vec![];
    let mut contrary = vec![];
    if matches!(
        pf.as_str(),
        "POSITIONING_BUILDING" | "CONFIRMED_ACCUMULATION"
    ) {
        drivers.push(format!("Forward Options is {pf}"));
    }
    if matches!(pp.as_str(), "EARLY" | "ACCELERATING" | "STRONG") {
        drivers.push(format!("Price Momentum is {pp}"));
    }
    if pf == "HEDGING_DOMINATED" {
        contrary.push(
            "Volatility demand is hedging-dominated, not clean directional accumulation"
                .to_string(),
        );
    }
    if matches!(pp.as_str(), "DECELERATING" | "UNWIND" | "UNAVAILABLE") {
        contrary.push(format!("Price Momentum is {pp}"));
    }
    let q = &contract["quality"];
    let crossing = regime(&previous["forward_options"]) != pf
        || regime(&previous["price_momentum"]) != pp
        || regime(&previous["breadth"]) != pb;
    let evidence = json!({"price_regime":price["regime"],"momentum_acceleration":price["acceleration"],"relative_strength":price["relative_strength"],
        "forward_options_regime":forward["regime"],"delta_oi_expansion_20d_percentile":forward["delta_oi_expansion_20d_percentile"],
        "vega_expansion_20d_percentile":forward["vega_expansion_20d_percentile"],"relative_iv_momentum_percentile":forward["relative_iv_momentum_percentile"],
        "opening_directional_delta_percentile":forward["opening_directional_delta_percentile"],"opening_directional_vega_percentile":forward["opening_directional_vega_percentile"],
        "observed_values":{"delta_oi_expansion_20d":forward["delta_oi_expansion_20d"],"vega_expansion_20d":forward["vega_expansion_20d"],
            "relative_iv_momentum_20d":forward["relative_iv_momentum_20d"],"opening_directional_delta":forward["opening_directional_delta"],
            "opening_directional_vega":forward["opening_directional_vega"]}});
    let confidence = json!({"type":"EVIDENCE_QUALITY_NOT_DIRECTION_PROBABILITY","evidence_completeness":q["coverage"],"data_quality":q["forward_options_quality"],
        "history_status":q["history_status"],"independent_confirmation":!matches!(lead,"UNAVAILABLE"|"MIXED_WATCH")});
    let mut payload = json!({"underlying":contract["underlying"],"sector":contract["sector"],"current_state":lead,"evidence":evidence,
        "drivers":drivers,"contrary_evidence":contrary,"coverage":q["coverage"],"confidence":confidence});
    let hash = state_hash(payload.clone());
    let emit = event.is_some()
        && (lead != prior || crossing)
        && previous["agent_event"]["state_hash"] != hash
        && ["underlying", "as_of"]
            .iter()
            .all(|&k| contract[k].as_str().is_some_and(|s| !s.is_empty()));
    let meta = json!({"schema_version":"1.0","event":event.filter(|_|emit),"previous_state":prior,"as_of":contract["as_of"],"state_hash":hash,
        "emitted":emit,"deduplicated":!emit,"transition":lead!=prior,"threshold_crossing":crossing,
        "confidence_meaning":"EVIDENCE_COMPLETENESS_QUALITY_PERSISTENCE_CONFIRMATION_NOT_DIRECTION_PROBABILITY","is_direction_probability":false});
    payload
        .as_object_mut()
        .unwrap()
        .extend(meta.as_object().unwrap().clone());
    payload
}

fn forward_row(symbol: &str, options: &V) -> V {
    let empty = json!({});
    let forward = field(options, "forward_options", &empty);
    let event = &options["momentum_cross_strategy"]["agent_event"];
    let matrix = &forward["price_options_matrix"];
    let diag = &forward["diagnostics"];
    json!({"symbol":symbol,"price_regime":matrix["price_regime"],"forward_options_regime":default(forward,"regime"),
        "leadership_regime":default(matrix,"state"),"coverage":diag["coverage"],"status":default(forward,"status"),"provider":diag["provider"],
        "data_mode":forward["data_mode"],"forward_options":forward,"agent_event":(event["underlying"]==symbol).then_some(event)})
}

pub fn momentum_view(
    path: &str,
    symbol: &str,
    mechanical: &V,
    options_intelligence: &V,
) -> Result<V> {
    let symbol = symbol.to_uppercase();
    let rotation = &mechanical["momentum_rotation"];
    let options = options_intelligence;
    let schema = rotation
        .get("schema_version")
        .cloned()
        .unwrap_or_else(|| json!("momentum/3.0"));
    let day = &rotation["as_of"];
    let price = &rotation["securities"][&symbol];
    let forward = &options["forward_options"];
    let contract = || {
        momentum_contract(
            &symbol,
            &price["sector"],
            day,
            price,
            forward,
            &rotation["rotation_summary"],
        )
    };
    Ok(match path {
        "/api/v1/momentum" if symbol.is_empty() => {
            let mut payload = json!({"schema_version":schema});
            if let Some(map) = rotation.as_object() {
                payload.as_object_mut().unwrap().extend(map.clone());
            }
            payload
        }
        "/api/v1/momentum" => {
            let mut payload = contract();
            payload["agent_event"] = momentum_event(&payload, &V::Null);
            payload
        }
        "/api/v1/momentum/leadership" => {
            json!({"schema_version":schema,"as_of":day,"leadership":rotation["rotation_summary"],
            "semiconductors":array(&rotation["semiconductor_rotation"])})
        }
        "/api/v1/momentum/sectors" => {
            json!({"schema_version":schema,"as_of":day,"sectors":array(&rotation["sector_rotation"])})
        }
        "/api/v1/momentum/events" => {
            let mut events = vec![];
            if let Some(rows) = rotation["securities"].as_object() {
                for (name, row) in rows {
                    if row["agent_event"]
                        .as_object()
                        .is_some_and(|m| !m.is_empty())
                    {
                        events.push(json!({"symbol":name,"event":row["agent_event"],"lifecycle":row["lifecycle"]}));
                    }
                }
            }
            json!({"schema_version":schema,"as_of":day,"events":events})
        }
        "/api/v1/momentum/forward-options" => forward_row(&symbol, options),
        "/api/v1/market-structure/evidence" => {
            let m = contract();
            let evidence = evidence::cross(
                &json!({"momentum":m["price_momentum"],"forward_options":forward,
                "incremental_flow":options["premium_flow"],"dealer":options["positioning"]["oi_gex"],"breadth":m["leadership"]}),
            )?;
            json!({"schema_version":"market-structure-evidence/1.0","symbol":symbol,"evidence":evidence})
        }
        _ => return Err("Unknown momentum projection".into()),
    })
}
