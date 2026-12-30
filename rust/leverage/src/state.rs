//! Normalization state machine and byte-compatible event identifiers.
use super::*;
use sha2::{Digest, Sha256};

// Python json.dumps(sort_keys=True) uses spaces, UTF-16 escapes, and a
// minimum of two digits for an exponent. These bytes are part of the API.
fn canonical_json(x: &V) -> String {
    match x {
        V::Object(m) => {
            let mut keys = m.keys().collect::<Vec<_>>();
            keys.sort();
            format!(
                "{{{}}}",
                keys.into_iter()
                    .map(|k| format!("{}: {}", canonical_json(&json!(k)), canonical_json(&m[k])))
                    .collect::<Vec<_>>()
                    .join(", ")
            )
        }
        V::Array(v) => format!(
            "[{}]",
            v.iter().map(canonical_json).collect::<Vec<_>>().join(", ")
        ),
        V::String(_) => {
            let mut out = String::new();
            for c in x.to_string().encode_utf16() {
                if c >= 127 {
                    out.push_str(&format!("\\u{c:04x}"))
                } else {
                    out.push(c as u8 as char)
                }
            }
            out
        }
        V::Number(v) if v.is_f64() => {
            let raw = v.to_string();
            if let Some((mant, exp)) = raw.split_once('e') {
                format!("{mant}e{:+03}", exp.parse::<i32>().unwrap())
            } else if f(x) != 0. && f(x).abs() < 1e-4 {
                let (sign, frac) = if let Some(rest) = raw.strip_prefix('-') {
                    ("-", rest)
                } else {
                    ("", raw.as_str())
                };
                let frac = &frac[2..];
                let sig = frac.trim_start_matches('0');
                let exp = frac.len() - sig.len() + 1;
                let rest = if sig.len() > 1 {
                    format!(".{}", &sig[1..])
                } else {
                    String::new()
                };
                format!("{sign}{}{rest}e-{exp:02}", &sig[..1])
            } else {
                raw
            }
        }
        _ => x.to_string(),
    }
}

pub(super) fn hash(x: &V) -> String {
    format!("{:x}", Sha256::digest(canonical_json(x).as_bytes()))
}

fn market(cross: &V) -> &'static str {
    let Some(m) = cross.as_object() else {
        return "UNAVAILABLE";
    };
    if m.values().all(|v| v.is_null() || v == "UNAVAILABLE") {
        return "UNAVAILABLE";
    }
    let confirmed = [
        "momentum_unwind",
        "high_beta_unwind",
        "breadth",
        "dealer_gamma",
        "cta",
    ]
    .iter()
    .filter(|k| {
        matches!(
            s(&cross[**k]).to_uppercase().as_str(),
            "CONFIRMED" | "ELEVATED" | "DETERIORATING" | "SHORT_GAMMA" | "LONG_BUT_WEAKENING"
        )
    })
    .count();
    let stabilizing = m
        .values()
        .filter(|v| {
            matches!(
                s(v).to_uppercase().as_str(),
                "STABILIZING" | "IMPROVING" | "NORMALIZED"
            )
        })
        .count();
    if confirmed >= 2 {
        "CONTAGION"
    } else if stabilizing >= 2 {
        "STABILIZING"
    } else if confirmed == 0 && stabilizing > 0 {
        "NORMALIZED"
    } else {
        "MIXED"
    }
}

fn matrix(r: &V, p: &V, cross: &V, e: &V) -> V {
    let prog = n(&e["structural_progress_pct"]);
    let over = n(&r["episode"]["remaining_overhang_usd"]);
    let footprint = n(&e["exposure_footprint_percentile"]);
    let cutoff = f(&p["normalization_percentile"]);
    let complete = prog.is_some_and(|v| v >= f(&p["complete_progress_pct"])) && over == Some(0.);
    let small = over.unwrap_or(0.) == 0.
        || n(&e["remaining_overhang_percentile"]).is_some_and(|x| x <= cutoff);
    let stock = if prog.is_none() && footprint.is_none() {
        "UNAVAILABLE"
    } else if complete || (small && footprint.is_some_and(|x| x <= cutoff)) {
        "NORMALIZED"
    } else if prog.is_some_and(|x| x > 0.) {
        "NORMALIZING"
    } else if footprint.is_some_and(|x| x >= f(&p["crowding_percentile"])) {
        "ELEVATED"
    } else {
        "MIDRANGE"
    };
    let stress = n(&r["stress_distance_50pct_sigma"]);
    let mechanical = if r["pressure_1sigma_ratio"].is_null() && stress.is_none() {
        "UNAVAILABLE"
    } else if stress.is_some_and(|x| x <= f(&p["stress_approaching_sigma"]))
        || n(&r["pressure_2sigma_ratio"]).is_some_and(|x| x >= 0.5)
    {
        "HIGH"
    } else if n(&r["mechanical_beta_change_20d_pct"]).is_some_and(|x| x < 0.) {
        "FALLING"
    } else {
        "NORMALIZED"
    };
    let flow = match s(&r["flow_state"]) {
        "REDEMPTION_ACCELERATING" => "ACCELERATING",
        "HEAVY_REDEMPTION" => "HEAVY",
        "REDEMPTION_DECELERATING" => "DECELERATING",
        "FLOW_CESSATION" => "CESSATION",
        "NET_INFLOW" => "INFLOW_RETURNED",
        _ => "UNAVAILABLE",
    };
    json!({
        "leverage_stock": {
            "state": stock,
            "evidence": {
                "structural_progress_pct": prog,
                "remaining_overhang_usd": over,
                "remaining_overhang_percentile": e["remaining_overhang_percentile"],
                "exposure_footprint_percentile": footprint
            }
        },
        "capital_flow": {"state":flow,"evidence":{"flow_state":r["flow_state"]}},
        "mechanical_channel": {
            "state": mechanical,
            "evidence": fields(r,"mechanical_beta_change_20d_pct pressure_1sigma_ratio pressure_2sigma_ratio stress_distance_50pct_sigma")
        },
        "market_outcome": {"state":market(cross),"evidence":cross},
        "calibration_status": p["calibration_status"]
    })
}

fn decide(m: &V, rising: bool, regime: &str) -> (&'static str, V, V) {
    let [stock, flow, mechanical, market] = [
        "leverage_stock",
        "capital_flow",
        "mechanical_channel",
        "market_outcome",
    ]
    .map(|k| s(&m[k]["state"]));
    let redeeming = matches!(flow, "ACCELERATING" | "HEAVY");
    let fading = matches!(flow, "CESSATION" | "INFLOW_RETURNED");
    let (state, drivers) = if flow == "INFLOW_RETURNED" && rising {
        (
            "RELEVERAGING",
            json!(["net inflow returned", "capital stock is rising"]),
        )
    } else if market == "CONTAGION" && redeeming {
        (
            "CROSS_STRATEGY_UNWIND",
            json!([
                "cross-strategy contagion confirmed",
                format!("capital flow is {}", flow.to_lowercase())
            ]),
        )
    } else if mechanical == "HIGH" && redeeming {
        (
            "MECHANICAL_DELEVERAGING",
            json!([
                "mechanical channel is high",
                format!("capital flow is {}", flow.to_lowercase())
            ]),
        )
    } else if mechanical == "HIGH" {
        ("TRIGGERED", json!(["mechanical channel is high"]))
    } else if flow == "DECELERATING" {
        (
            "FLOW_DECELERATING",
            json!(["redemption rate is decelerating"]),
        )
    } else if stock == "NORMALIZED" && fading && matches!(mechanical, "FALLING" | "NORMALIZED") {
        (
            "NORMALIZED",
            json!([
                "leverage stock normalized",
                "flow pressure faded",
                "mechanical channel is not high"
            ]),
        )
    } else if matches!(stock, "NORMALIZING" | "NORMALIZED") && fading {
        (
            "NORMALIZING",
            json!([
                "leverage stock is normalizing",
                "capital-flow pressure is fading"
            ]),
        )
    } else if stock == "ELEVATED" && rising {
        (
            "LEVERAGE_BUILDING",
            json!(["leverage stock is elevated and rising"]),
        )
    } else if stock == "ELEVATED" {
        ("CROWDED", json!(["leverage stock remains elevated"]))
    } else if stock == "UNAVAILABLE" && stock == flow && stock == mechanical {
        (
            "UNAVAILABLE",
            json!(["required leverage, flow and mechanical evidence are unavailable"]),
        )
    } else if matches!(regime, "BEARISH_ROTATION" | "BULLISH_ROTATION" | "MIXED") {
        ("MIXED", json!([format!("capital flow regime is {regime}")]))
    } else {
        (
            "NORMAL",
            json!(["no deterministic stress transition is active"]),
        )
    };
    let mut contrary = Vec::<String>::new();
    if market == "UNAVAILABLE" {
        contrary.push("cross-strategy confirmation unavailable".into())
    } else if !matches!(market, "CONTAGION" | "MIXED") && state == "MECHANICAL_DELEVERAGING" {
        contrary.push(format!("market outcome is {market}"))
    }
    if flow == "INFLOW_RETURNED" && !matches!(state, "RELEVERAGING" | "NORMALIZED" | "NORMALIZING")
    {
        contrary.push("net inflow has returned".into())
    }
    (state, drivers, json!(contrary))
}

fn event(prev: &V, state: &str, e: &V, old: &V, coverage: f64) -> Option<&'static str> {
    let last = n(&prev["product_coverage_ratio"]);
    Some(if last.is_some_and(|x| coverage < x) && coverage < 1. {
        "DATA_COVERAGE_DEGRADED"
    } else if last.is_some_and(|x| coverage > x) && coverage >= 1. {
        "DATA_RECOVERED"
    } else if e["flow_state"] == "FLOW_CESSATION" && prev["flow_state"] != "FLOW_CESSATION" {
        "FLOW_CESSATION_DETECTED"
    } else if e["progress_velocity_regime"] == "ELEVATED"
        && old["progress_velocity_regime"] != "ELEVATED"
    {
        "DELEVERAGING_ACCELERATING"
    } else if prev["normalization_state"] == state {
        return None;
    } else {
        match state {
            "LEVERAGE_BUILDING" | "CROWDED" => "LEVERAGE_CROWDING_BUILDING",
            "MECHANICAL_DELEVERAGING" => "MECHANICAL_DELEVERAGING_STARTED",
            "CROSS_STRATEGY_UNWIND" => "CROSS_STRATEGY_UNWIND_CONFIRMED",
            "NORMALIZED" => "DELEVERAGING_NORMALIZATION_CONFIRMED",
            "RELEVERAGING" => "RELEVERAGING_DETECTED",
            _ => return None,
        }
    })
}

pub fn transition(key: &str, rows: &[V], p: &V, cross: &V, e: &V, old: &V) -> V {
    let r = rows.last().unwrap();
    let prev = rows.iter().rev().nth(1).unwrap_or(&V::Null);
    let m = matrix(r, p, cross, e);
    let (state, drivers, contrary) = decide(
        &m,
        replay::direction(rows) == "RISING",
        s(&r["flow_regime"]),
    );
    let previous = &prev["normalization_state"];
    let d = s(&r["date"]);
    let coverage = f(&r["product_coverage_ratio"]);
    let confidence = coverage * f(&r["source_quality_score"]);
    let snapshot = hash(
        &json!({"underlying":key,"as_of":d,"state":state,"evidence":e,"methodology_version":VERSION}),
    );
    let agent_event=event(prev,state,e,old,coverage).map(|name|{
        let id=hash(&json!({
            "underlying": key,
            "previous_state": previous,
            "current_state": state,
            "as_of": d,
            "methodology_version": VERSION,
            "evidence": e
        }));
        json!({
            "schema_version": "1.0",
            "event_id": format!("{key}-{d}-{}",&id[..12]),
            "event": name,
            "underlying": key,
            "severity": if matches!(name,"DELEVERAGING_ACCELERATING"|"CROSS_STRATEGY_UNWIND_CONFIRMED"|"DATA_COVERAGE_DEGRADED"){"HIGH"}else{"MEDIUM"},
            "changed": true,
            "previous_state": previous,
            "current_state": state,
            "evidence": e,
            "drivers": drivers,
            "contrary_evidence": contrary,
            "data_as_of": d,
            "confidence": confidence,
            "coverage": coverage,
            "state_hash": id
        })
    });
    json!({
        "normalization": m,
        "normalization_state": state,
        "normalization_transition": {
            "previous_state": previous,
            "current_state": state,
            "changed": previous!=state,
            "drivers": drivers,
            "contrary_evidence": contrary,
            "confidence": confidence,
            "as_of": d,
            "state_timestamp": d,
            "methodology_version": VERSION,
            "input_snapshot_hash": snapshot
        },
        "agent_event": agent_event
    })
}
