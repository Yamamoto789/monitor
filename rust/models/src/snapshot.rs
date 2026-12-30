//! Assemble the monitor snapshot from an explicit clock and completed market observations.
//! Transport, last-good persistence and provider acquisition belong to the caller.
use super::*;

fn momentum(matrix: &V, spy: &V) -> Result<(V, V, V)> {
    let mut results = json!({});
    let mut errors = json!({});
    let mut combined = V::Null;
    let days: Vec<_> = array(spy)
        .iter()
        .rev()
        .take(parse::<usize>(&CONFIG["momentum"]["lookback"])? + 2)
        .map(|r| text(&r["date"]))
        .collect::<Result<_>>()?;
    for (key, definition) in UNIVERSES
        .as_object()
        .unwrap()
        .iter()
        .filter(|(_, u)| u.is_object())
    {
        let mut universe = definition.clone();
        universe["source"] = UNIVERSES["source"].clone();
        universe["effective_date"] = UNIVERSES["effective_date"].clone();
        let mut excluded = vec![];
        let mut selected = serde_json::Map::new();
        for ticker in parse::<Vec<&str>>(&definition["tickers"])? {
            if days.iter().all(|&d| matrix[ticker].get(d).is_some()) {
                selected.insert(ticker.into(), matrix[ticker].clone());
            } else {
                excluded.push(ticker)
            }
        }
        let used = selected.len();
        excluded.sort_unstable();
        let response = if used < 5 {
            Err(format!("only {used} members returned usable history"))
        } else {
            let mut request = json!({"universe":universe});
            request["series"] = V::Object(selected);
            price::momentum_request(&request)
        };
        match response {
            Ok(mut result) => {
                result["universe"]["used"] = json!(used);
                result["universe"]["configured"] = json!(array(&definition["tickers"]).len());
                result["universe"]["excluded"] = json!(excluded);
                if !excluded.is_empty() {
                    errors[key] = json!(format!(
                        "Incomplete benchmark history: {}",
                        excluded.join(", ")
                    ));
                }
                if result["score"].as_f64() > combined["score"].as_f64() {
                    combined = result.clone();
                }
                results[key] = result;
            }
            Err(e) => {
                results[key] = V::Null;
                errors[key] = json!(e);
            }
        }
    }
    Ok((results, combined, errors))
}

fn rotation(histories: &V) -> Result<V> {
    let mut req = json!({"histories":{},"universe":*ROTATION});
    for (ticker, bars) in histories.as_object().ok_or("Missing histories")? {
        if ticker == "SPX" {
            continue;
        }
        for row in array(bars) {
            req["histories"][ticker][text(&row["date"])?] =
                json!({"close":row["close"],"volume":row["volume"].as_f64().unwrap_or(0.)});
        }
    }
    rotation::rotation(&req)
}
fn daily_cta(spx: &V, prices: &V) -> Result<V> {
    let mut cta = price::cta_request(&json!({"op":"cta","prices":prices}))?;
    let history = bars::cta_series(&bars::bars(spx, Date::MAX)?, &CONFIG["cta"])?;
    let values: Vec<_> = history
        .as_object()
        .unwrap()
        .values()
        .rev()
        .take(2520)
        .map(number)
        .collect::<Result<_>>()?;
    let score = number(&cta["sell_pressure_score"])?;
    cta["historical_percentile"] = json!(stats::rank(score, &values));
    cta["history_sessions"] = json!(history.as_object().unwrap().len());
    cta["direction"] = json!(if score > 55. {
        "SELLING"
    } else if score < 45. {
        "BUYING"
    } else {
        "STABLE"
    });
    Ok(cta)
}

pub fn snapshot(mut req: V) -> Result<V> {
    let now = layers::now(&req)?;
    let cap = bars::cutoff(&req)?;
    let mut warnings: Vec<String> = parse(field(&req, "warnings", &json!([])))?;
    let histories = &mut req["histories"].take();
    for (key, series) in histories.as_object_mut().ok_or("Missing histories")? {
        let rows = series
            .as_array_mut()
            .ok_or("Expected array of daily bars")?;
        for row in rows.iter() {
            date(text(&row["date"])?)?;
        }
        if cap != Date::MAX {
            let cutoff = cap.to_string();
            rows.retain(|r| r["date"].as_str().unwrap() <= cutoff.as_str());
        }
        rows.sort_by(|a, b| a["date"].as_str().cmp(&b["date"].as_str()));
        if rows.windows(2).any(|p| p[0]["date"] == p[1]["date"])
            || rows
                .iter()
                .any(|r| r["close"].as_f64().is_none_or(|x| x <= 0.))
        {
            return Err(format!("{key}: expected unique dates and positive closes"));
        }
    }
    if array(&histories["SPX"]).is_empty() {
        return Err(warnings
            .iter()
            .find(|s| s.starts_with("SPX:"))
            .cloned()
            .unwrap_or_else(|| "Missing SPX".into()));
    }
    let missing: Vec<_> = ASSETS
        .into_iter()
        .filter(|s| array(&histories[s]).is_empty())
        .collect();
    if !missing.is_empty() {
        return Err(format!(
            "Required public market series unavailable: {}",
            missing.join(", ")
        ));
    }
    let mut sources = json!({});
    let mut assets = json!({});
    for symbol in ["SPX"].into_iter().chain(ASSETS) {
        let row = array(&histories[symbol]).last().unwrap();
        sources[symbol] = json!({"as_of":row["date"],"source":row["source"]});
        if symbol != "SPX" {
            assets[symbol] = histories[symbol].clone();
        }
    }
    let mut matrix = json!({});
    for ticker in stock_symbols() {
        for row in array(&histories[ticker]) {
            matrix[ticker][text(&row["date"])?] = row["close"].clone();
        }
    }
    let spx = &histories["SPX"];
    let spy = &histories["SPY"];
    let (momentum, combined, errors) = momentum(&matrix, spy)?;
    let mut rotation = rotation(histories).unwrap_or_else(|e| {
        warnings.push(format!("momentum rotation: {e}"));
        json!({"status":"UNAVAILABLE","reason":e})
    });
    let prices = V::Array(array(spx).iter().map(|b| b["close"].clone()).collect());
    let cta = daily_cta(spx, &prices)?;
    let mut stress_req = json!({"op":"price_deleveraging","spx":spx});
    stress_req["assets"] = assets;
    stress_req["stock_matrix"] = matrix;
    let price = bars::run(&stress_req)?;
    drop(stress_req);
    let liquidity = bars::run(&json!({"op":"liquidity","bars":spy}))?["current"].take();
    if liquidity["score"].is_null() {
        warnings.push(text(&liquidity["reason"])?.into());
    }
    let as_of = text(&sources["SPX"]["as_of"])?.min(text(&sources["SPY"]["as_of"])?);
    let fresh = layers::freshness(&json!(as_of), &CONFIG["freshness"]["daily_prices"], now)?;
    let latest = array(spx).last().unwrap().clone();
    let validation = backtest::validation(spx, spy, &req["leverage"], cap)?;
    let etf = field(&req, "etf", &V::Null);
    let default = json!({"status":"UNAVAILABLE","reason":"Missing leveraged ETF data"});
    let etf = if etf.is_null() { &default } else { etf };
    if let Some(error) = req["etf_error"].as_str() {
        warnings.push(format!("Leveraged ETF: {error}"));
    }
    let leverage = &req["leverage"];
    let layers = layers::run(
        &json!({"now":req["now"],"leverage":leverage,"etf":etf,"price_deleveraging":price}),
    )?;
    let mut state = scoring::run(
        &json!({"op":"current","cta":cta,"etf":etf,"liquidity":liquidity,"momentum":combined,"leverage_layers":layers,"rotation":rotation}),
    )?;
    let previous = &req["previous_snapshot"];
    if fresh["stale"] == true {
        rotation = json!({"status":"UNAVAILABLE","reason":"Stale price history"});
        warnings.push(
            "Daily prices stale or invalid. Current risk and transition alerts withheld.".into(),
        );
        state["score"] = V::Null;
        state["state"] = json!("UNAVAILABLE");
    } else if let Some(rows) = rotation.get_mut("securities").and_then(V::as_object_mut) {
        for (key, row) in rows {
            let prior = &previous["momentum_rotation"]["securities"][key];
            if prior.as_object().is_some_and(|r| !r.is_empty())
                && prior["as_of"].as_str() < row["as_of"].as_str()
                && let Some(event) = evidence::transition(row, prior)
            {
                row["agent_event"] = event
            }
        }
    }
    let providers = &layers["leverage_stock"]["freshness"];
    for (name, v) in providers.as_object().unwrap() {
        if v["stale"] == true {
            warnings.push(format!("{name}: {}", text(&v["status"])?));
        }
    }
    warnings.extend(
        array(&leverage["provider_errors"])
            .iter()
            .filter_map(V::as_str)
            .map(str::to_owned),
    );
    let scenarios = scoring::run(
        &json!({"op":"scenarios","prices":prices,"etf":etf,"leverage_layers":layers,"current_state":state}),
    )?;
    let conditional: Vec<_> = array(&scenarios)
        .iter()
        .filter(|s| s["scenario_pct"].as_f64() != Some(0.))
        .collect();
    let curves: Vec<_> = array(&scenarios).iter().map(|s| &s["cta"]).collect();
    let cross = if state["score"].is_null() {
        json!({})
    } else {
        evidence::cross(
            &json!({"momentum":combined,"cta":{"state":cta["direction"]},"breadth":rotation["rotation_summary"],
            "mechanical":state,"previous":previous["cross_strategy_evidence"],"raw_deleverage_progress":layers["leverage_stock"]["score"]}),
        )?
    };
    let status = if warnings.is_empty() && errors.as_object().unwrap().is_empty() {
        "AVAILABLE"
    } else {
        "DEGRADED"
    };
    let confidence = quality::confidence(&fresh, providers, &combined, etf)?;
    let quality = quality::quality(status, &latest, &fresh, &layers, etf, &rotation);
    let mut output = json!({"schema_version":"mechanical-flow/2.0","generated_at":now.to_rfc3339(),"as_of":as_of,"daily_price_sources":sources,
        "status":status,"cta":cta,"cta_scenarios":curves,"scenarios":scenarios,"current_mechanical_state":state,"conditional_amplification":conditional,
        "momentum":momentum,"momentum_combined":combined,"momentum_rotation":rotation,"momentum_errors":errors,
        "price_deleveraging":price,"leveraged_etf":etf,"leverage_layers":layers,"cross_strategy_evidence":cross,
        "weights":{"deleveraging":CONFIG["deleveraging_weights"],"composite":CONFIG["composite_weights"]},
        "confidence":confidence,"data_quality":quality,"warnings":warnings,"limitations":[
            "CTA output is a transparent price proxy, not proprietary CTA positions or dollar flow.",
            "Momentum universes are versioned static research cohorts, not reconstructed index membership.",
            "Liquidity uses SPY daily bars, not institutional order-book depth.",
            "FINRA and CFTC retain native as-of and conservative publication dates; stale inputs must be down-weighted by consumers.",
            "No arbitrary calibration factor is applied before a point-in-time backtest exists."]});
    output["historical_validation"] = validation;
    output["liquidity"] = liquidity;
    Ok(output)
}
