//! Trade-time contract matching, NBBO/tick classification and sweep attribution.
use crate::{
    Result,
    calendar::{Stamp, aware_iso, stamp, utc_z},
    py::{F, first, get_or, greek, num, round, rows, string, text, truthy},
};
use chrono::{DateTime, Utc};
use serde_json::{Value, json};
use std::collections::{BTreeMap, BTreeSet};
pub mod flow;
pub mod intent;

pub fn raw_time(row: &Value) -> &Value {
    ["trade_timestamp_utc", "trade_timestamp", "timestamp"]
        .iter()
        .map(|k| &row[*k])
        .find(|v| !v.is_null() && *v != "")
        .unwrap_or(&Value::Null)
}
pub fn time(row: &Value, zone: Option<&str>) -> Option<DateTime<Utc>> {
    let t = raw_time(row);
    if let Some(n) = num(t) {
        return DateTime::from_timestamp_micros((n * 1000.0).round_ties_even() as i64);
    }
    stamp(t.as_str()?, zone).ok().map(|at| at.to_utc())
}
fn key(row: &Value, symbol: &str) -> Option<(String, String, F, String, String)> {
    let underlying = first(&[&row["underlying"], &row["symbol"]]);
    let right = first(&[&row["type"], &row["option_type"], &row["right"]]);
    let kind = text(&right, "").to_lowercase();
    Some((
        text(&underlying, symbol).to_uppercase(),
        row["expiration"].as_str()?.chars().take(10).collect(),
        F(num(&row["strike"])?),
        match kind.as_str() {
            "c" => "call",
            "p" => "put",
            s => s,
        }
        .to_owned(),
        string(&first(&[&row["adjustment_id"], &row["deliverable_id"]])),
    ))
}
pub fn enrich(
    source: &[Value],
    contracts: &[Value],
    symbol: &str,
    cutoff: Stamp,
    zone: Option<&str>,
    max_age: f64,
) -> (Vec<Value>, Value) {
    let mut observed = BTreeMap::<_, Vec<_>>::new();
    let chain_at = json!(utc_z(cutoff.to_utc()));
    for c in contracts {
        let at = first(&[
            &c["greeks_as_of"],
            &c["greeks_timestamp"],
            &c["quote_as_of"],
            &c["timestamp"],
            &chain_at,
        ]);
        if let (Some(key), Some(at)) = (
            key(c, symbol),
            aware_iso(&at, zone)
                .ok()
                .flatten()
                .and_then(|t| stamp(&t, None).ok()),
        ) {
            observed.entry(key).or_default().push((at.to_utc(), c));
        }
    }
    for v in observed.values_mut() {
        v.sort_by_key(|x| x.0);
    }
    let (mut matched, mut future, mut stale, mut enriched, mut adjusted_count, mut missing) =
        (0, 0, 0, 0, 0, 0);
    let mut output = Vec::new();
    for raw in source {
        let Some(at) = time(raw, zone) else { continue };
        let known = |v: &Value| {
            !truthy(v)
                || aware_iso(v, zone)
                    .ok()
                    .flatten()
                    .and_then(|s| stamp(&s, None).ok())
                    .is_some_and(|t| t <= cutoff)
        };
        if !known(raw_time(raw))
            || !["published_at", "available_at", "fetched_at"]
                .iter()
                .all(|k| known(&raw[*k]))
        {
            continue;
        }
        let mut row = raw.clone();
        let candidates = key(raw, symbol).and_then(|k| observed.get(&k));
        let chosen = candidates.and_then(|v| v.iter().rev().find(|(t, _)| *t <= at));
        let contract = chosen.map_or(&Value::Null, |(_, c)| *c);
        matched += usize::from(chosen.is_some());
        future += usize::from(chosen.is_none() && candidates.is_some());
        let adjusted = truthy(&raw["adjusted"])
            || truthy(&raw["is_adjusted"])
            || truthy(&contract["adjusted"]);
        adjusted_count += usize::from(adjusted);
        let mut mult = get_or(raw, "multiplier", &raw["contract_multiplier"]).clone();
        let mut mult_source = raw["multiplier_source"].clone();
        if mult.is_null() && chosen.is_some() {
            mult = contract["multiplier"].clone();
            mult_source = first(&[&contract["multiplier_source"], &json!("CHAIN_SNAPSHOT")]);
        }
        if mult.is_null() && !adjusted {
            mult = json!(100);
            mult_source = json!("US_STANDARD_CONTRACT_CONVENTION")
        }
        let multiplier = num(&mult)
            .or_else(|| mult.as_str()?.parse().ok())
            .filter(|n| *n > 0.0);
        row["multiplier"] = json!(multiplier);
        row["multiplier_verified"] = json!(multiplier.is_some());
        if multiplier.is_none() {
            missing += 1;
            row["notional_status"] = json!("UNAVAILABLE");
            row["notional_reason"] = json!("UNKNOWN_CONTRACT_MULTIPLIER");
        } else {
            row["multiplier_source"] = mult_source;
            row["notional_status"] = json!("AVAILABLE");
        }
        let age = chosen
            .and_then(|(t, _)| (at - *t).num_microseconds())
            .map(|n| n as f64 / 1e6);
        let old = age.is_some_and(|a| a > max_age);
        stale += usize::from(old);
        let mut used = false;
        for name in ["delta", "gamma", "vega", "iv"] {
            if greek(raw, name).is_number() {
                row[format!("{name}_source")] =
                    first(&[&raw[format!("{name}_source")], &json!("TRADE_PROVIDER")]);
                row[format!("{name}_as_of")] = json!(utc_z(at));
                row[format!("{name}_age_seconds")] = json!(0.0);
                row[format!("{name}_quality")] = json!("EXACT_TRADE_TIME");
            } else if old {
                row[format!("{name}_quality")] = json!("STALE_SNAPSHOT_EXCLUDED");
                row[format!("{name}_age_seconds")] = json!(age);
            } else if let Some((t, _)) = chosen {
                let mut value = greek(contract, name);
                if name == "iv" && !value.is_number() {
                    value = greek(contract, "implied_vol")
                }
                if value.is_number() {
                    row[name] = value.clone();
                    row[format!("{name}_source")] = json!("CHAIN_SNAPSHOT");
                    row[format!("{name}_as_of")] = json!(utc_z(*t));
                    row[format!("{name}_age_seconds")] = json!(age);
                    row[format!("{name}_quality")] = json!("SNAPSHOT_APPROXIMATION");
                    used = true;
                }
            }
        }
        if chosen.is_some() {
            if raw["underlying_price"].is_null() {
                row["underlying_price"] = first(&[&contract["underlying_price"], &contract["spot"]])
            }
            if raw["vega_unit"].is_null() {
                row["vega_unit"] = contract["vega_unit"].clone()
            }
        }
        enriched += usize::from(used);
        output.push(row);
    }
    let n = output.len();
    (
        output,
        json!({"trade_count":n,"matched_contract_count":matched,"greek_enriched_trade_count":enriched,"future_greek_rejected_count":future,
        "stale_greek_rejected_count":stale,"standard_contract_count":n-adjusted_count,"adjusted_contract_count":adjusted_count,
        "missing_multiplier_count":missing,"maximum_trade_greek_age_seconds":max_age,"multiplier_coverage":(n>0).then(||(n-missing) as f64/n as f64)}),
    )
}

fn classify_side(
    row: &Value,
    price: f64,
    prev: Option<f64>,
    params: &Value,
) -> (Option<&'static str>, &'static str, f64, &'static str) {
    let age = num(&row["quote_age_ms"]).unwrap_or(0.0);
    let moderate = age > num(&params["max_high_confidence_quote_age_ms"]).unwrap_or(500.0);
    let severe = age > num(&params["max_usable_quote_age_ms"]).unwrap_or(2000.0);
    if let Some((bid, ask)) = num(&row["bid"])
        .zip(num(&row["ask"]))
        .filter(|(b, a)| !severe && *a > 0.0 && *b >= 0.0 && a >= b)
    {
        let quote = if price >= ask {
            Some(("buy", "AT_ASK", 1.0))
        } else if price <= bid {
            Some(("sell", "AT_BID", 1.0))
        } else if price > (bid + ask) / 2.0 {
            Some(("buy", "ABOVE_MID", 0.7))
        } else if price < (bid + ask) / 2.0 {
            Some(("sell", "BELOW_MID", 0.7))
        } else {
            None
        };
        if let Some((side, how, c)) = quote {
            return (
                Some(side),
                how,
                if moderate { c * 0.6 } else { c },
                if moderate {
                    "MODERATELY_STALE"
                } else {
                    "FRESH"
                },
            );
        }
    }
    let quality = if severe { "SEVERELY_STALE" } else { "UNUSABLE" };
    if prev.is_some_and(|p| price > p) {
        (Some("buy"), "TICK_UP", 0.4, quality)
    } else if prev.is_some_and(|p| price < p) {
        (Some("sell"), "TICK_DOWN", 0.4, quality)
    } else {
        (None, "UNKNOWN", 0.0, quality)
    }
}
fn identity(row: &Value) -> (&str, F, &str) {
    (
        text(&row["expiration"], ""),
        F(num(&row["strike"]).unwrap_or(0.0)),
        text(&row["type"], ""),
    )
}
fn condition(row: &Value, codes: &Value) -> bool {
    rows(&row["conditions"])
        .iter()
        .any(|c| rows(codes).contains(c))
}
pub struct Classified<'a> {
    pub source: Vec<&'a Value>,
    pub legs: Vec<Value>,
    pub sweeps: Vec<Value>,
}
pub fn classify<'a>(input: &'a [Value], params: &Value) -> Result<Classified<'a>> {
    let mut source: Vec<_> = input.iter().collect();
    source.sort_by(|a, b| {
        identity(a).cmp(&identity(b)).then_with(|| {
            time(a, None)
                .map(|t| t.timestamp_millis())
                .cmp(&time(b, None).map(|t| t.timestamp_millis()))
        })
    });
    let mut prev = None;
    let mut legs = Vec::new();
    for (i, r) in source.iter().enumerate() {
        let required = |k: &str| num(&r[k]).ok_or_else(|| format!("trade {k} must be numeric"));
        let (price, size) = (required("price")?, required("size")?);
        required("strike")?;
        if r["expiration"].as_str().is_none() || r["type"].as_str().is_none() {
            return Err("trade requires expiration and type".into());
        }
        if i == 0 || identity(source[i - 1]) != identity(r) {
            prev = None;
        }
        let (side, method, confidence, quality) = classify_side(r, price, prev, params);
        prev = Some(price);
        let adjusted = truthy(&r["adjusted"]) || truthy(&r["is_adjusted"]);
        let fallback = r["multiplier"].is_null() && !adjusted;
        let mult = if fallback {
            num(&params["contract_multiplier"]).or(Some(100.0))
        } else {
            num(&r["multiplier"])
        };
        let mut out = json!({"expiration":r["expiration"],"strike":r["strike"],"type":r["type"],"side":side,"classification_method":method,"classification_confidence":confidence,"quote_quality":quality,
            "amount":size,"price":price,"iv":r["iv"],"index_price":r["underlying_price"],"delta":greek(r,"delta"),"gamma":greek(r,"gamma"),"vega":greek(r,"vega"),"vega_unit":r["vega_unit"],
            "multiplier":mult,"multiplier_source":if fallback {json!("US_STANDARD_CONTRACT_CONVENTION")}else{r["multiplier_source"].clone()},"multiplier_verified":mult.is_some(),
            "notional_status":if mult.is_some(){"AVAILABLE"}else{"UNAVAILABLE"},"notional_reason":mult.is_none().then_some("UNKNOWN_CONTRACT_MULTIPLIER"),"adjusted":adjusted,
            "quote_age_ms":r["quote_age_ms"],"block":size>=num(&params["block_min_size"]).unwrap_or(100.0) || mult.is_some_and(|m|m*size*price>=num(&params["block_min_premium_usd"]).unwrap_or(100000.0)) || condition(r,&params["block_condition_codes"]),
            "sweep":false,"sweep_id":null,"liquidation":false,"timestamp":raw_time(r),"trade_timestamp_utc":r["trade_timestamp_utc"],"trade_timestamp":r["trade_timestamp"],"conditions":rows(&r["conditions"])});
        for g in ["delta", "gamma", "vega", "iv"] {
            for s in ["source", "as_of", "age_seconds", "quality"] {
                let k = format!("{g}_{s}");
                if !r[&k].is_null() {
                    out[&k] = r[&k].clone();
                }
            }
        }
        legs.push(out);
    }
    let mut order: Vec<_> = (0..legs.len())
        .filter(|i| truthy(&legs[*i]["side"]))
        .collect();
    order.sort_by(|a, b| {
        identity(&legs[*a])
            .cmp(&identity(&legs[*b]))
            .then_with(|| text(&legs[*a]["side"], "").cmp(text(&legs[*b]["side"], "")))
            .then_with(|| time(&legs[*a], None).cmp(&time(&legs[*b], None)))
    });
    let mut sweeps = Vec::new();
    let mut start = 0;
    while start < order.len() {
        let h = order[start];
        let mut end = start + 1;
        while end < order.len() {
            let (p, n) = (&legs[order[end - 1]], &legs[order[end]]);
            if identity(p) != identity(n)
                || p["side"] != n["side"]
                || time(n, None).zip(time(p, None)).is_none_or(|(b, a)| {
                    b.timestamp_millis() - a.timestamp_millis()
                        > params["sweep_window_ms"].as_i64().unwrap_or(1000)
                })
            {
                break;
            }
            end += 1;
        }
        let cluster = &order[start..end];
        start = end;
        let exchanges: BTreeSet<_> = cluster
            .iter()
            .filter_map(|i| source[*i]["exchange"].as_str())
            .filter(|s| !s.is_empty())
            .collect();
        let is_sweep = cluster
            .iter()
            .any(|i| condition(source[*i], &params["iso_condition_codes"]))
            || (cluster.len() >= params["sweep_min_legs"].as_u64().unwrap_or(2) as usize
                && exchanges.len() >= params["sweep_min_exchanges"].as_u64().unwrap_or(2) as usize);
        if !is_sweep {
            continue;
        }
        let (exp, strike, kind) = identity(&legs[h]);
        let id = format!("swp-{exp}-{}-{kind}-{}", strike.0, sweeps.len() + 1);
        let span = time(&legs[*cluster.last().unwrap()], None)
            .zip(time(&legs[h], None))
            .map_or(0, |(b, a)| b.timestamp_millis() - a.timestamp_millis());
        sweeps.push(json!({"sweep_id":id,"expiration":exp,"strike":legs[h]["strike"],"type":kind,"side":legs[h]["side"],"legs":cluster.len(),
            "total_size":round(cluster.iter().filter_map(|i|num(&legs[*i]["amount"])).sum(),2),"exchanges":exchanges,"span_ms":span}));
        for i in cluster {
            legs[*i]["sweep"] = json!(true);
            legs[*i]["sweep_id"] = json!(id);
        }
    }
    Ok(Classified {
        source,
        legs,
        sweeps,
    })
}
