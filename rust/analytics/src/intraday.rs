//! Reproducible intraday path model, pivots and post-close review.
use crate::Result;
use crate::calendar::{Calendar, session_horizon, stamp};
use crate::py::{
    Random, first, get_or, max_first, merge, min_first, num, percent, positive, round, round_opt,
    rows, string, text, truthy,
};
use indexmap::IndexMap;
use serde_json::{Value, json};

fn quantile(sorted: &[f64], probability: f64) -> f64 {
    let position = (sorted.len() - 1) as f64 * probability;
    let (low, high) = (position.floor() as usize, position.ceil() as usize);
    if low == high {
        return sorted[low];
    }
    let weight = position - low as f64;
    sorted[low] * (1.0 - weight) + sorted[high] * weight
}

/// Seeded GBM or OU price paths, identical in order to CPython's generator.
pub fn simulate(spot: f64, volatility: f64, years: f64, config: &Value) -> Result<Vec<Vec<f64>>> {
    if spot <= 0.0 || volatility <= 0.0 || years <= 0.0 {
        return Err("spot, annual_vol and horizon_years must be positive".into());
    }
    let whole = |k: &str| config[k].as_u64().filter(|n| *n > 0);
    let (Some(paths), Some(steps), Some(seed)) =
        (whole("paths"), whole("steps"), config["seed"].as_u64())
    else {
        return Err("invalid simulation configuration".into());
    };
    let ou = match config["model"].as_str() {
        Some("gbm") => false,
        Some("ou") => true,
        _ => return Err("invalid simulation configuration".into()),
    };
    let drift = num(&config["annual_drift"]).unwrap_or(0.0);
    let strength = num(&config["ou_strength"]).unwrap_or(6.0);
    let mut random = Random::new(seed);
    let dt = years / steps as f64;
    let root = dt.sqrt();
    Ok((0..paths)
        .map(|_| {
            let mut value = spot;
            let mut path = vec![spot];
            for _ in 0..steps {
                let shock = random.gauss();
                if ou {
                    value += strength * (spot - value) * dt + spot * volatility * root * shock;
                    value = value.max(0.01);
                } else {
                    value *= ((drift - 0.5 * volatility * volatility) * dt
                        + volatility * root * shock)
                        .exp();
                }
                path.push(value);
            }
            path
        })
        .collect())
}

fn histogram(sorted: &[f64]) -> Vec<Value> {
    let (count, low, high) = (sorted.len(), sorted[0], sorted[sorted.len() - 1]);
    if low == high {
        return vec![json!({"lower": round(low, 4), "upper": round(high, 4),
                           "midpoint": round(low, 4), "count": count, "probability": 1.0})];
    }
    let bins = ((count as f64).sqrt() as usize).clamp(10, 60);
    let width = (high - low) / bins as f64;
    let mut counts = vec![0usize; bins];
    for value in sorted {
        counts[(((value - low) / width) as usize).min(bins - 1)] += 1;
    }
    let edge = |i: f64| round(low + i * width, 4);
    counts
        .iter()
        .enumerate()
        .map(|(i, n)| {
            let i = i as f64;
            json!({"lower": edge(i), "upper": edge(i + 1.0), "midpoint": edge(i + 0.5),
                   "count": n, "probability": round(*n as f64 / count as f64, 6)})
        })
        .collect()
}

fn summarize(paths: &[Vec<f64>]) -> Value {
    let column = |step: usize| {
        let mut values: Vec<f64> = paths.iter().map(|p| p[step]).collect();
        values.sort_by(f64::total_cmp);
        values
    };
    let q = |values: &[f64], p: f64| round(quantile(values, p), 4);
    let last = paths[0].len() - 1;
    let cone: Vec<Value> = (0..=last)
        .map(|step| {
            let v = column(step);
            json!({"step": step, "p05": q(&v, 0.05), "p25": q(&v, 0.25), "p50": q(&v, 0.5),
                   "p75": q(&v, 0.75), "p95": q(&v, 0.95)})
        })
        .collect();
    let terminal = column(last);
    let bins = histogram(&terminal);
    let mode = max_first(&bins, |b| num(&b["count"]).unwrap_or(0.0));
    json!({
        "range_90": [q(&terminal, 0.05), q(&terminal, 0.95)],
        "range_50": [q(&terminal, 0.25), q(&terminal, 0.75)],
        "median_close": q(&terminal, 0.5),
        "most_likely_close": mode.map(|b| b["midpoint"].clone()),
        "most_likely_method": "terminal-distribution histogram mode",
        "terminal_distribution": bins,
        "cone": cone,
    })
}

fn level_probabilities(
    spot: f64,
    levels: &[Value],
    paths: &[Vec<f64>],
    session: &Value,
) -> Vec<Value> {
    let extremes: Vec<(f64, f64, f64)> = paths
        .iter()
        .map(|p| {
            let high = p.iter().copied().fold(f64::NEG_INFINITY, f64::max);
            let low = p.iter().copied().fold(f64::INFINITY, f64::min);
            (low, high, p[p.len() - 1])
        })
        .collect();
    let share = |f: &dyn Fn(&(f64, f64, f64)) -> bool| {
        extremes.iter().filter(|e| f(e)).count() as f64 / paths.len() as f64
    };
    let traded = num(&session["low"])
        .zip(num(&session["high"]))
        .filter(|(low, high)| high >= low);
    let mut output: Vec<Value> = levels
        .iter()
        .filter_map(|item| {
            let price = positive(&item["price"])?;
            let above = share(&|e| e.2 >= price);
            let touched = if price >= spot {
                share(&|e| e.1 >= price)
            } else {
                share(&|e| e.0 <= price)
            };
            let kind = get_or(item, "type", &Value::Null);
            let kind = if item.get("type").is_some() {
                kind.clone()
            } else {
                json!("level")
            };
            Some(json!({
                "type": kind,
                "label": first(&[&item["label"], &kind]),
                "price": item["price"],
                "close_above_probability": round(above, 4),
                "close_below_probability": round(1.0 - above, 4),
                "touch_probability": round(touched, 4),
                "touch_scope": "future_from_snapshot",
                "already_touched_in_session":
                    traded.map(|(low, high)| low <= price && price <= high),
                "future_touch_probability": round(touched, 4),
            }))
        })
        .collect();
    crate::py::sort_asc(&mut output, |r| num(&r["price"]).unwrap_or(0.0));
    output
}

fn validate(spot: f64, summary: &Value, levels: &[Value]) -> Value {
    let mut errors = Vec::new();
    let at = |k: &str, i: usize| num(&summary[k][i]).unwrap_or(f64::NAN);
    let (outer, inner) = ("range_90", "range_50");
    if !(at(outer, 0) <= at(inner, 0)
        && at(inner, 0) <= at(inner, 1)
        && at(inner, 1) <= at(outer, 1))
    {
        errors.push("50% range must be nested inside the 90% range".to_string());
    }
    let price = |r: &Value| num(&r["price"]).unwrap_or(0.0);
    let below: Vec<&Value> = levels.iter().rev().filter(|r| price(r) < spot).collect();
    let above: Vec<&Value> = levels.iter().filter(|r| price(r) > spot).collect();
    for side in [below, above] {
        for pair in side.windows(2) {
            let touch = |r: &Value| num(&r["touch_probability"]).unwrap_or(0.0);
            if touch(pair[1]) > touch(pair[0]) + 1e-12 {
                errors.push(format!(
                    "touch probability at {} exceeds nearer level {}",
                    string(&pair[1]["price"]),
                    string(&pair[0]["price"])
                ));
            }
        }
    }
    json!({
        "status": if errors.is_empty() { "passed" } else { "failed" },
        "valid": errors.is_empty(),
        "errors": errors,
        "checks": ["range nesting", "probability bounds", "touch-distance monotonicity"],
    })
}

fn pivot_rows(high: &Value, low: &Value, close: &Value, prefix: &str, kind: &str) -> Vec<Value> {
    let (Some(high), Some(low), Some(close)) = (positive(high), positive(low), positive(close))
    else {
        return Vec::new();
    };
    if high < low {
        return Vec::new();
    }
    let pivot = (high + low + close) / 3.0;
    [
        ("S2", pivot - (high - low)),
        ("S1", 2.0 * pivot - high),
        ("Pivot", pivot),
        ("R1", 2.0 * pivot - low),
        ("R2", pivot + (high - low)),
    ]
    .iter()
    .map(|(label, price)| {
        json!({"label": format!("{prefix} {label}"), "type": kind, "price": round(*price, 4)})
    })
    .collect()
}

fn session_context(context: &Value) -> Value {
    let session = &context["session"];
    json!({
        "high": get_or(session, "high", &context["session_high"]),
        "low": get_or(session, "low", &context["session_low"]),
        "close": session["close"],
        "previous_close": get_or(session, "previous_close", &context["previous_close"]),
    })
}

fn pivots(context: &Value, session: &Value, levels: &[Value]) -> Value {
    let prior = &context["prior_session"];
    let traditional = pivot_rows(
        &prior["high"],
        &prior["low"],
        &prior["close"],
        "Prior",
        "prior_session_pivot",
    );
    let dynamic = pivot_rows(
        &session["high"],
        &session["low"],
        &session["previous_close"],
        "Intraday",
        "intraday_dynamic_pivot",
    );
    let derived: Vec<Value> = levels
        .iter()
        .filter(|l| num(&l["price"]).is_some())
        .map(|l| {
            json!({"label": first(&[&l["label"], &l["type"]]), "type": l["type"],
                   "price": l["price"]})
        })
        .collect();
    json!({
        "prior_session_available": !traditional.is_empty(),
        "intraday_dynamic_available": !dynamic.is_empty(),
        "traditional": traditional,
        "intraday_dynamic": dynamic,
        "option_derived": derived,
    })
}

fn decimal_volatility(v: &Value) -> Option<f64> {
    positive(v).map(|v| if v > 3.0 { v / 100.0 } else { v })
}

/// Named hierarchy: chain ATM IV, then VIX1D, then VIX.
fn annual_volatility(
    normalized: &Value,
    expiration: &str,
    spot: f64,
) -> Option<(f64, &'static str, bool)> {
    let mut near: Vec<(f64, f64)> = rows(&normalized["options"])
        .iter()
        .filter(|o| o["expiration"] == expiration)
        .filter_map(|o| Some(((positive(&o["strike"])? - spot).abs(), positive(&o["iv"])?)))
        .collect();
    crate::py::sort_asc(&mut near, |p| p.0);
    near.truncate(6);
    if !near.is_empty() {
        let exact: Vec<f64> = near.iter().filter(|p| p.0 < 1e-12).map(|p| p.1).collect();
        let iv = if exact.is_empty() {
            let total: f64 = near.iter().map(|p| 1.0 / p.0).sum();
            near.iter().map(|p| 1.0 / p.0 * p.1).sum::<f64>() / total
        } else {
            exact.iter().sum::<f64>() / exact.len() as f64
        };
        return Some((iv, "nearest-expiry inverse-distance ATM IV", false));
    }
    let context = &normalized["context"];
    decimal_volatility(&context["vix1d"])
        .map(|v| (v, "VIX1D fallback", true))
        .or_else(|| decimal_volatility(&context["vix"]).map(|v| (v, "VIX fallback", true)))
}

fn realized_volatility(normalized: &Value) -> (Option<f64>, String) {
    let context = &normalized["context"];
    if let Some(v) = decimal_volatility(&context["realized_volatility"]) {
        return (Some(v), "provided annualized realized volatility".into());
    }
    let closes: Vec<f64> = rows(&context["realized_closes"])
        .iter()
        .filter_map(positive)
        .collect();
    if closes.len() < 3 {
        return (None, "unavailable".into());
    }
    let returns: Vec<f64> = closes.windows(2).map(|w| (w[1] / w[0]).ln()).collect();
    let average = returns.iter().sum::<f64>() / returns.len() as f64;
    let variance =
        returns.iter().map(|r| (r - average).powi(2)).sum::<f64>() / (returns.len() - 1) as f64;
    let periods = if normalized["market"] == "CRYPTO" {
        365.0
    } else {
        252.0
    };
    let history = &context["source_metadata"]["realized_close_history"];
    let source = match history["return_count"].as_i64() {
        Some(count) => {
            let label = first(&[&history["source_label"], &history["source"]]);
            let label = if label.is_null() {
                "realized_closes".into()
            } else {
                string(&label)
            };
            format!("{label} · {count} 期完整日線對數報酬")
        }
        None => "log returns from realized_closes".into(),
    };
    (Some((variance.max(0.0) * periods).sqrt()), source)
}

/// Executable ATM straddle scaled to the session, or why it is unavailable.
fn straddle(
    normalized: &Value,
    expiration: &str,
    spot: f64,
    horizon: f64,
    life: f64,
) -> std::result::Result<(f64, Value), Value> {
    let unavailable = |reason: &str| json!({"method": "volatility_sqrt_time", "reason": reason});
    let chain: Vec<&Value> = rows(&normalized["options"])
        .iter()
        .filter(|o| o["expiration"] == expiration)
        .collect();
    let mut strikes: Vec<(f64, &Value)> = chain
        .iter()
        .filter_map(|o| Some((num(&o["strike"])?, &o["strike"])))
        .collect();
    crate::py::sort_asc(&mut strikes, |s| s.0);
    let Some((strike, supplied)) = min_first(strikes, |s| (s.0 - spot).abs()) else {
        return Err(json!({"method": "unavailable", "reason": "no active expiry"}));
    };
    let mid = |side: &str| {
        let o = chain
            .iter()
            .find(|o| num(&o["strike"]) == Some(strike) && o["type"] == side)?;
        let (bid, ask) = (num(&o["bid"])?, num(&o["ask"])?);
        (bid >= 0.0 && ask >= bid).then(|| (bid + ask) / 2.0)
    };
    let Some((call, put)) = mid("call").zip(mid("put")) else {
        return Err(unavailable("ATM executable call/put mids unavailable"));
    };
    let (mut premium, mut unit) = (call + put, "underlying_currency");
    if normalized["market"] == "CRYPTO" && premium < 10.0 {
        premium *= spot;
        unit = "coin_premium_converted_by_spot";
    }
    if life <= 0.0 {
        return Err(unavailable("expiry has no remaining time"));
    }
    let scaled = premium * (horizon / life).min(1.0).sqrt();
    if !(0.0 < scaled && scaled < spot) {
        return Err(unavailable("ATM straddle scale is implausible"));
    }
    Ok((
        scaled,
        json!({"method": "atm_straddle_scaled_to_session", "atm_strike": supplied,
               "raw_straddle": round(premium, 6), "quote_unit": unit, "expiry_years": life}),
    ))
}

fn post_close_review(normalized: &Value, session: &Value, status: &Value) -> Value {
    let metadata = &normalized["context"]["source_metadata"];
    let reported = positive(&session["close"]);
    let (close, origin) = match reported {
        Some(c) => (Some(c), &metadata["session_close"]),
        None => (
            num(&normalized["underlying_price"]),
            &metadata["analysis_price"],
        ),
    };
    let previous = num(&session["previous_close"]);
    let change = close.zip(previous).map(|(c, p)| c - p);
    let percent = change
        .zip(previous.filter(|p| *p > 0.0))
        .map(|(c, p)| c / p);
    let named = |k: &str, default: &str| {
        if truthy(&origin[k]) {
            origin[k].clone()
        } else {
            json!(default)
        }
    };
    json!({
        "status": "close_only",
        "session_date": status["session_date"],
        "snapshot_timestamp": normalized["timestamp"],
        "actual": {
            "close": round_opt(close, 6),
            "high": session["high"],
            "low": session["low"],
            "previous_close": session["previous_close"],
            "change_points": round_opt(change, 6),
            "change_percent": round_opt(percent, 8),
            "source": named("kind", "post_close_underlying_snapshot"),
            "source_field": named("source_field", "underlying_price"),
            "label": named("label", "收盤快照價"),
        },
        "forecast": {
            "available": false,
            "status": "not_matched",
            "message": "今日沒有可結算的收盤前日內預測快照。",
        },
        "message": "今日交易已結束；收盤價僅用於結果標記與模型校準，不重新生成零時間跨度的日內概率。",
    })
}

pub fn outlook(
    normalized: &Value,
    levels: &[Value],
    params: &Value,
    exposure: &Value,
    calendar: &Calendar,
) -> Result<Value> {
    let as_of = stamp(text(&normalized["timestamp"], ""), Some("UTC"))?.to_utc();
    let spot = num(&normalized["underlying_price"]).ok_or("underlying_price must be numeric")?;
    let context = &normalized["context"];
    let status = calendar.session_status(as_of)?;
    let session = session_context(context);
    let horizon_metadata = session_horizon(&status);
    let horizon = num(&horizon_metadata["years"]).unwrap_or(0.0);
    let mut expiration: Option<(&str, f64)> = None;
    for option in rows(&normalized["options"]) {
        let Some(candidate) = option["expiration"].as_str() else {
            continue;
        };
        if expiration.is_none_or(|(e, _)| candidate < e) {
            let years = calendar.years(as_of, candidate, &Value::Null)?;
            if years > 0.0 {
                expiration = Some((candidate, years));
            }
        }
    }
    let pivots = pivots(context, &session, levels);
    let base = json!({
        "status": "available",
        "session": merge(&status, session.clone()),
        "nearest_expiration": expiration.map(|e| e.0),
        "time_horizon": horizon_metadata,
        "pivots": pivots,
        "assumptions": [
            "constant volatility over the remaining session",
            "zero drift baseline unless simulation config says otherwise",
            "future touch is first passage after snapshot and is separate from already-touched session status",
            "path time uses the same ACT/365 clock as option expiry; intraday variance seasonality is not calibrated",
            status["calendar_limit"],
        ],
        "warnings": [],
    });
    let unavailable = |reason: String| {
        merge(
            &base,
            json!({"status": "unavailable", "reason": reason,
                   "model_validation": {"status": "not_run", "valid": null, "errors": []}}),
        )
    };
    if horizon <= 0.0 {
        let mut result = unavailable("regular session has closed or market is not open".into());
        if status["state"] == "closed" {
            result["post_close_review"] = post_close_review(normalized, &session, &status);
        }
        return Ok(result);
    }
    let price = &context["source_metadata"]["analysis_price"];
    if price["intraday_eligible"] == false {
        return Ok(unavailable(format!(
            "analysis price is {}; an intraday/current quote is required",
            string(&first(&[&price["label"], &price["kind"]]))
        )));
    }
    let Some((expiration, life)) = expiration else {
        return Ok(unavailable("no active option expiration".into()));
    };
    let Some((annual, source, fallback)) = annual_volatility(normalized, expiration, spot) else {
        let mut result = unavailable("no ATM IV, VIX1D or VIX volatility input".into());
        result["volatility"] = json!({"implied_source": "unavailable"});
        return Ok(result);
    };
    let (movement, details) = match straddle(normalized, expiration, spot, horizon, life) {
        Ok(found) => found,
        Err(reason) => (
            spot * annual * horizon.sqrt(),
            merge(&reason, json!({"annualized_volatility": annual})),
        ),
    };
    let config = &params["simulation"];
    let regime = match num(&exposure["total_gex_usd_per_pct"]) {
        Some(gex) => crate::exposure::regime(gex, text(&exposure["dealer_position_model"], "")),
        None => "unavailable",
    };
    let default_scale = json!(1.0);
    let scale = get_or(&config["regime_vol_scale"], regime, &default_scale);
    let effective = annual * num(scale).unwrap_or(1.0);
    let paths = simulate(spot, effective, horizon, config)?;
    let summary = summarize(&paths);

    let mut candidates: Vec<Value> = levels.to_vec();
    candidates.extend(rows(&pivots["traditional"]).iter().cloned());
    candidates.extend(rows(&pivots["intraday_dynamic"]).iter().cloned());
    for (key, label, kind) in [
        ("high", "Session high", "session_high"),
        ("low", "Session low", "session_low"),
    ] {
        if num(&session[key]).is_some() {
            candidates.push(json!({"label": label, "type": kind, "price": session[key]}));
        }
    }
    let mut unique: IndexMap<(String, String, u64), Value> = IndexMap::new();
    for row in candidates {
        if let Some(price) = positive(&row["price"]) {
            unique.insert(
                (string(&row["type"]), string(&row["label"]), price.to_bits()),
                row,
            );
        }
    }
    let unique: Vec<Value> = unique.into_values().collect();
    let probabilities = level_probabilities(spot, &unique, &paths, &session);
    let (realized, realized_source) = realized_volatility(normalized);
    let premium = realized.map(|r| round(annual - r, 6));
    let validation = validate(spot, &summary, &probabilities);
    let mut observations = vec![
        format!("日內波動率採用 {source}。"),
        format!(
            "Dealer gamma regime 為 {regime}；模擬波動率倍率 {:.2}。",
            num(scale).unwrap_or(1.0)
        ),
    ];
    if let Some(premium) = premium {
        observations.push(format!(
            "IV {} RV {}，variance spread 已一併輸出供校準。",
            if premium >= 0.0 { "高於" } else { "低於" },
            percent(premium.abs(), 2)
        ));
    }
    let touched = probabilities
        .iter()
        .filter(|r| r["already_touched_in_session"] == true)
        .count();
    if touched > 0 {
        observations.push(format!(
            "目前已有 {touched} 個列示價位在本交易日高低區間內被觸及。"
        ));
    }
    let move_block = merge(
        &json!({"points": round(movement, 4), "percent": round(movement / spot, 6)}),
        merge(
            &details,
            json!({"hierarchy": [
                "ATM executable straddle scaled by time",
                "inverse-distance nearest-expiry ATM IV × sqrt(time)",
                "VIX1D × sqrt(time)",
                "VIX × sqrt(time)",
            ]}),
        ),
    );
    let mut result = merge(
        &base,
        json!({
            "warnings": validation["errors"],
            "annualized_atm_iv": round(annual, 6),
            "remaining_session_years": horizon,
            "implied_move": move_block,
            "volatility": {
                "implied_annualized": round(annual, 6),
                "implied_source": source,
                "fallback_used": fallback,
                "realized_annualized": round_opt(realized, 6),
                "realized_source": realized_source,
                "realized_metadata": context["source_metadata"]["realized_close_history"],
                "iv_minus_rv": premium,
                "variance_spread": round_opt(realized.map(|r| annual * annual - r * r), 6),
            },
        }),
    );
    result = merge(&result, summary);
    Ok(merge(
        &result,
        json!({
            "level_probabilities": probabilities,
            "simulation": {
                "model": config["model"], "paths": config["paths"], "steps": config["steps"],
                "seed": config["seed"], "annual_drift": config["annual_drift"],
                "annual_vol_input": round(annual, 6), "effective_annual_vol": round(effective, 6),
                "dealer_gamma_regime": regime, "regime_vol_scale": scale,
                "time_scale": horizon_metadata,
            },
            "model_validation": validation,
            "key_observations": observations,
        }),
    ))
}
