use super::*;
pub fn weighted(values: &V, weights: &V) -> Result<(Option<f64>, Vec<String>)> {
    weighted_from(values, weights, 0.)
}
pub fn weighted_from(values: &V, weights: &V, low: f64) -> Result<(Option<f64>, Vec<String>)> {
    let mut missing = vec![];
    let (mut numerator, mut denominator) = (0., 0.);
    for (key, weight) in weights.as_object().ok_or("Expected weight object")? {
        let w = number(weight)?;
        if let Some(value) = values[key].as_f64().filter(|_| w > 0.) {
            numerator += w * value;
            denominator += w;
        } else {
            missing.push(key.clone());
        }
    }
    Ok((
        (denominator > 0.).then(|| (numerator / denominator).clamp(low, 100.)),
        missing,
    ))
}
fn eligible(req: &V) -> &V {
    let etf = &req["etf"];
    let freshness = &req["leverage_layers"]["leverage_stock"]["freshness"]["leveraged_etf"];
    if etf["status"] == "AVAILABLE" && freshness["effective_weight_multiplier"].as_f64() != Some(0.)
    {
        etf
    } else {
        &V::Null
    }
}
fn current(req: &V) -> Result<V> {
    let mut rebalance = &eligible(req)["current_day_estimated_rebalance"];
    let empty = json!({});
    if rebalance["status"] != "AVAILABLE" {
        rebalance = &empty;
    }
    let layers = &req["leverage_layers"];
    let values = json!({"cta":req["cta"]["sell_pressure_score"],"leveraged_etf_current_day":rebalance["sell_pressure_percentile"],
        "liquidity":req["liquidity"]["score"],"momentum_unwind":req["momentum"]["score"],"leadership_rotation":req["rotation"]["rotation_summary"]["risk_score"],
        "leverage_stock":layers["leverage_stock"]["score"],"forced_flow_confirmation":layers["forced_flow"]["score"]});
    let (score, missing) = weighted(&values, field(req, "weights", &CONFIG["composite_weights"]))?;
    let state = risk_state(score);
    Ok(
        json!({"label":"Current Mechanical State","score":score,"state":state,"components":values,"missing_components":missing,
        "uses_conditional_scenario":false,"leveraged_etf_rebalance":rebalance}),
    )
}
fn quote(snapshot: &V) -> Result<V> {
    let state = &snapshot["current_mechanical_state"];
    let c = &state["components"];
    let weights = &CONFIG["composite_weights"];
    let key = "forced_flow_confirmation";
    if snapshot["stale_fallback"] == true
        || !c.is_object()
        || snapshot["weights"]["composite"] != *weights
        || c[key].is_null()
        || KEYS
            .iter()
            .any(|&k| !c[k].is_null() && !c[k].as_f64().is_some_and(|v| (0.0..=100.0).contains(&v)))
    {
        return Ok(V::Null);
    }
    let (score, missing) = weighted(c, weights)?;
    let (Some(score), Some(saved)) = (score, state["score"].as_f64()) else {
        return Ok(V::Null);
    };
    let listed: Vec<String> = parse(state.get("missing_components").unwrap_or(&json!([])))?;
    if (score - saved).abs() > 0.01
        || missing.len() != listed.len()
        || !missing.iter().all(|k| listed.contains(k))
    {
        return Ok(V::Null);
    }
    let total: f64 = KEYS
        .iter()
        .filter(|&&k| !c[k].is_null())
        .map(|&k| weights[k].as_f64().unwrap())
        .sum();
    Ok(
        json!({"date":snapshot["as_of"],"score":score,"forced":c[key],"weight":number(&weights[key])?/total,"missing":missing}),
    )
}
fn scenarios(req: &V) -> Result<V> {
    let state = &req["current_state"];
    let components = &state["components"];
    let trend = price::Trend::new(field(req, "params", &CONFIG["cta"]))?;
    let mut rows = vec![];
    for cta in trend.scenarios(parse(&req["prices"])?)? {
        let shock = number(&cta["scenario_pct"])?;
        let (etf, pressure, score, missing) = if shock == 0. {
            let current = &state["leveraged_etf_rebalance"];
            (
                if current.as_object().is_none_or(|v| v.is_empty()) {
                    &V::Null
                } else {
                    current
                },
                &components["leveraged_etf_current_day"],
                state["score"].clone(),
                state["missing_components"].clone(),
            )
        } else {
            let r = eligible(req)["scenarios"]
                .as_array()
                .and_then(|rows| {
                    rows.iter()
                        .rev()
                        .find(|r| r["scenario_pct"].as_f64() == Some(shock))
                })
                .unwrap_or(&V::Null);
            let known = json!({"cta":cta["sell_pressure_score"],"letf":r["historical_percentile"],"liquidity":components["liquidity"],
                "momentum":components["momentum_unwind"],"leverage_stock":components["leverage_stock"]});
            let (score, missing) = weighted(
                &known,
                &json!({"cta":0.30,"letf":0.25,"liquidity":0.20,"momentum":0.15,"leverage_stock":0.10}),
            )?;
            (
                r,
                &r["historical_percentile"],
                if state["score"].is_null() {
                    V::Null
                } else {
                    json!(score)
                },
                json!(missing),
            )
        };
        rows.push(json!({"scenario_pct":shock,"spot":cta["spot"],"cta":cta,"leveraged_etf":etf,"liquidity_pressure":pressure,
            "conditional_pre_dealer_risk":score,"missing_components":missing,"state_kind":if shock==0.{"CURRENT"}else{"CONDITIONAL"},
            "held_constant":["momentum","FINRA retail leverage","CFTC positioning","Macro Liquidity & Funding Stress"],
            "dealer_gamma":{"status":"REQUIRES_CURRENT_OPTION_CHAIN_REPRICING"}}));
    }
    Ok(V::Array(rows))
}
pub fn run(req: &V) -> Result<V> {
    match text(&req["op"])? {
        "current" => current(req),
        "scenarios" => scenarios(req),
        "quote_baseline" => quote(&req["snapshot"]),
        "rebalance" => {
            let a = number(&req["aum_usd"])?;
            let l = number(&req["leverage"])?;
            let flow = a * (l * l - l) * number(&req["underlying_return"])?;
            if !flow.is_finite() {
                return Err("Invalid rebalance amount".into());
            }
            Ok(json!(flow))
        }
        _ => Err("Unknown scoring operation".into()),
    }
}

pub fn risk_state(score: Option<f64>) -> &'static str {
    match score {
        None => "UNAVAILABLE",
        Some(v) if v < 25. => "LOW",
        Some(v) if v < 50. => "MEDIUM",
        Some(v) if v < 75. => "HIGH",
        _ => "EXTREME",
    }
}
