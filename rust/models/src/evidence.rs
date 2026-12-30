//! Cross-strategy confirmation and lifecycle transition deduplication.
use super::*;
use sha2::{Digest, Sha256};

pub fn state_hash(evidence: V) -> String {
    format!("{:x}", Sha256::digest(canonical(&evidence).as_bytes()))[..20].to_owned()
}
pub fn first<'a>(v: &'a V, keys: &[&str]) -> &'a str {
    keys.iter()
        .find_map(|&k| v[k].as_str().filter(|s| !s.is_empty()))
        .unwrap_or("UNAVAILABLE")
}
pub fn transition(row: &V, prior: &V) -> Option<V> {
    let (state, previous) = (first(row, &["lifecycle"]), first(prior, &["lifecycle"]));
    let event = match state {
        "Unwind" | "Exhaustion Candidate"
            if !matches!(previous, "Unwind" | "Exhaustion Candidate") =>
        {
            "MOMENTUM_EXHAUSTION_RISK"
        }
        "Accelerating" if previous != "Accelerating" => "PRICE_MOMENTUM_CONFIRMED",
        "Early" | "Recovery"
            if !matches!(previous, "Early" | "Recovery")
                && row["forward_options_regime"] == "CONFIRMED_ACCUMULATION" =>
        {
            "OPTIONS_LED_EARLY_MOMENTUM"
        }
        _ => return None,
    };
    let mut payload = json!({"underlying":row["symbol"],"sector":row["sector"],"current_state":state,
        "evidence":{"price_regime":state,"momentum_acceleration":row["acceleration"],"relative_strength":row["market_relative_strength_3m"],
            "forward_options_regime":row["forward_options_regime"]},"drivers":[format!("Price Momentum changed from {previous} to {state}")],
        "contrary_evidence":array(&row["contrary_evidence"]),"coverage":row["coverage"],
        "confidence":{"type":"EVIDENCE_QUALITY_NOT_DIRECTION_PROBABILITY","data_quality":row["coverage"],"regime_persistence":row["regime_persistence"],
            "independent_confirmation":row["forward_options_regime"].as_str().is_some_and(|s|!s.is_empty())}});
    let hash = state_hash(payload.clone());
    if prior["state_hash"] == hash {
        return None;
    }
    let other = json!({"schema_version":"1.0","event":event,"previous_state":previous,"as_of":row["as_of"],"state_hash":hash,
        "emitted":true,"deduplicated":false,"transition":true,"threshold_crossing":false,
        "confidence_meaning":"EVIDENCE_COMPLETENESS_QUALITY_PERSISTENCE_CONFIRMATION_NOT_DIRECTION_PROBABILITY","is_direction_probability":false,
        "state":state});
    payload.as_object_mut()?.extend(other.as_object()?.clone());
    Some(payload)
}

pub fn cross(req: &V) -> Result<V> {
    let contract = &req["momentum_contract"];
    let field_from = |key: &str, name: &str| field(contract, key, &req[name]);
    let momentum = first(
        field_from("price_momentum", "momentum"),
        &["lifecycle", "regime", "state"],
    )
    .to_uppercase();
    let forward = first(
        field_from("forward_options", "forward_options"),
        &["regime"],
    )
    .to_uppercase();
    let breadth = first(
        field_from("breadth", "breadth"),
        &["direction", "regime", "state"],
    )
    .to_uppercase();
    let dealer = first(&req["dealer"], &["dealer_gamma_regime", "state"]).to_uppercase();
    let cta = first(&req["cta"], &["state", "regime"]).to_uppercase();
    let flow = &req["incremental_flow"];
    let delta = field(&flow["classifier_side"], "session", flow)["signed_delta_notional_usd"]
        .as_f64()
        .unwrap_or(0.);
    let mut confirmations = vec![];
    let mut contrary = vec![];
    let mut record = |factor: &str, state: &str, confirm: bool, oppose: bool| {
        let item = json!({"factor":factor,"state":state});
        if confirm {
            confirmations.push(item)
        } else if oppose {
            contrary.push(item)
        }
    };
    record(
        "momentum",
        &momentum,
        matches!(
            momentum.as_str(),
            "UNWIND" | "REVERSING" | "EXHAUSTION CANDIDATE"
        ),
        matches!(momentum.as_str(), "ACCELERATING" | "STRONG"),
    );
    record(
        "forward_options",
        &forward,
        matches!(forward.as_str(), "UNWINDING" | "CONFIRMED_DISTRIBUTION"),
        matches!(
            forward.as_str(),
            "POSITIONING_BUILDING" | "CONFIRMED_ACCUMULATION"
        ),
    );
    record(
        "incremental_options_flow",
        if delta < 0. {
            "DEFENSIVE"
        } else {
            "RISK_SEEKING"
        },
        delta < 0.,
        delta > 0.,
    );
    record(
        "breadth",
        &breadth,
        matches!(breadth.as_str(), "DETERIORATING" | "NARROWING"),
        matches!(breadth.as_str(), "IMPROVING" | "BROADENING"),
    );
    record(
        "dealer_gamma_amplification",
        &dealer,
        matches!(
            dealer.as_str(),
            "NEGATIVE" | "SHORT_GAMMA" | "NEGATIVE_GAMMA"
        ),
        false,
    );
    record(
        "dealer_gamma_absorption",
        &dealer,
        false,
        matches!(
            dealer.as_str(),
            "POSITIVE" | "LONG_GAMMA" | "POSITIVE_GAMMA"
        ),
    );
    record(
        "cta",
        &cta,
        cta.contains("WEAKEN") || matches!(cta.as_str(), "SHORT" | "SELLING"),
        cta.contains("LONG"),
    );
    let minimum: usize = parse(req.get("minimum_confirmations").unwrap_or(&json!(2)))?;
    let confirmed = confirmations.len() >= minimum;
    let state = if confirmed {
        "CROSS_STRATEGY_UNWIND_CONFIRMED"
    } else {
        "WATCH"
    };
    let previous = &req["previous"];
    let event = (!previous.is_null() && confirmed && previous["state"] != state).then_some(state);
    let hash = state_hash(json!({"state":state,"confirmed":confirmations,"contrary":contrary}));
    Ok(
        json!({"state":state,"minimum_confirmations":minimum,"confirmation_count":confirmations.len(),"confirmed":confirmations,"contrary":contrary,
        "mechanical_context":field(req,"mechanical",&json!({})),"agent_event":event,"state_hash":hash,
        "deduplicated":event.is_none()&&previous["state"]==state,"raw_deleverage_progress":req["raw_deleverage_progress"],
        "momentum_contract_schema_version":contract["schema_version"],"options_recalculated":false,
        "interpretation_limit":"Gamma and mechanical state describe amplification/absorption; they are not direction by themselves."}),
    )
}
