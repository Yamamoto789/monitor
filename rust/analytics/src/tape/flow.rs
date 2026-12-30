//! Quote-rule premium and broader aggressor Greek flow use separate denominators.
use super::{Classified, time};
use crate::{
    calendar::utc_z,
    py::{F, num, round, text, truthy},
};
use chrono::{DateTime, Utc};
use indexmap::IndexMap;
use serde_json::{Value, json};
use std::collections::BTreeMap;
fn inc(row: &mut Value, key: &str, v: f64) {
    row[key] = json!(num(&row[key]).unwrap_or(0.0) + v);
}
fn count(row: &mut Value, key: &str) {
    row[key] = json!(row[key].as_u64().unwrap_or(0) + 1);
}
fn n(row: &Value, k: &str) -> f64 {
    num(&row[k]).unwrap_or(0.0)
}
fn ratio(a: f64, b: f64) -> Value {
    json!((b != 0.0).then(|| a / b))
}
fn finalize(mut out: Value) -> Value {
    let (c, p) = (n(&out, "ncp_usd"), n(&out, "npp_usd"));
    for (k, v) in [
        ("call_net_premium_usd", c),
        ("put_net_premium_usd", p),
        ("gross_taker_net_premium_usd", c + p),
        ("net_premium_usd", c + p),
        ("directional_net_premium_usd", c - p),
    ] {
        out[k] = json!(v);
    }
    let total = n(&out, "total_trades");
    for (count_key, counts, ratios) in [
        (
            "total_trades",
            &["trade_count_total", "quote_side_eligible_count"][..],
            &[][..],
        ),
        (
            "classified_trades",
            &["classified_side_count"],
            &[
                "classification_coverage",
                "side_classification_coverage",
                "aggressor_classification_coverage",
            ],
        ),
        (
            "premium_eligible_trades",
            &["multiplier_eligible_count"],
            &["multiplier_coverage", "premium_notional_coverage"],
        ),
        (
            "delta_eligible_trades",
            &["delta_eligible_count"],
            &["delta_greek_coverage"],
        ),
        (
            "delta_notional_eligible_trades",
            &["delta_notional_eligible_count"],
            &[
                "delta_notional_coverage",
                "directional_delta_notional_coverage",
                "delta_coverage",
            ],
        ),
        (
            "gamma_eligible_trades",
            &["gamma_eligible_count"],
            &[
                "gamma_notional_coverage",
                "directional_gamma_notional_coverage",
                "gamma_coverage",
            ],
        ),
        (
            "vega_eligible_trades",
            &["vega_eligible_count"],
            &[
                "vega_notional_coverage",
                "directional_vega_notional_coverage",
                "vega_unit_coverage",
            ],
        ),
    ] {
        for k in counts {
            out[*k] = out[count_key].clone();
        }
        for k in ratios {
            out[*k] = ratio(n(&out, count_key), total);
        }
    }
    out["classified_premium_coverage"] = ratio(
        n(&out, "classified_premium_usd"),
        n(&out, "total_gross_premium_usd"),
    );
    out["quote_side_premium_coverage"] = out["classified_premium_coverage"].clone();
    if n(&out, "delta_notional_eligible_trades") == 0.0 {
        out["signed_delta_notional_usd"] = Value::Null;
    }
    for value in out.as_object_mut().into_iter().flatten().map(|(_, v)| v) {
        if value.is_f64() {
            *value = json!(round(value.as_f64().unwrap(), 4));
        }
    }
    out
}
fn bucket(template: &Value, trades: &[&Value], quote: bool) -> Value {
    let mut out = template.clone();
    for t in trades {
        count(&mut out, "total_trades");
        let mult = num(&t["multiplier"]);
        let amount = n(t, "amount");
        let gross = n(t, "price") * amount * mult.unwrap_or(0.0);
        if mult.is_some() {
            count(&mut out, "premium_eligible_trades");
            inc(&mut out, "total_gross_premium_usd", gross);
        } else {
            count(&mut out, "missing_multiplier_trades");
        }
        let side = t["side"].as_str();
        let quote_side = matches!(
            t["classification_method"].as_str(),
            Some("AT_ASK" | "AT_BID")
        );
        if side.is_none() || quote && !quote_side {
            count(&mut out, "unknown_trades");
            inc(&mut out, "unknown_premium_usd", gross);
            if quote && t["quote_quality"] == "SEVERELY_STALE" {
                count(&mut out, "stale_quote_trade_count");
                inc(&mut out, "stale_quote_premium_usd", gross);
            }
            continue;
        }
        count(&mut out, "classified_trades");
        inc(&mut out, "classified_premium_usd", gross);
        let buy = side == Some("buy");
        let sign = if buy { 1.0 } else { -1.0 };
        if let Some(kind @ ("call" | "put")) = t["type"].as_str() {
            inc(
                &mut out,
                if kind == "call" { "ncp_usd" } else { "npp_usd" },
                sign * gross,
            );
            inc(
                &mut out,
                &format!("{kind}_{}_premium_usd", if buy { "ask" } else { "bid" }),
                gross,
            );
        }
        if let Some(delta) = num(&t["delta"]) {
            count(&mut out, "delta_eligible_trades");
            if let Some(m) = mult {
                let shares = sign * delta * amount * m;
                inc(&mut out, "signed_delta_shares", shares);
                if let Some(spot) = num(&t["index_price"]) {
                    count(&mut out, "delta_notional_eligible_trades");
                    inc(&mut out, "signed_delta_notional_usd", shares * spot);
                } else {
                    count(&mut out, "delta_missing_spot_trades");
                }
            }
        } else {
            count(&mut out, "delta_missing_trades");
        }
        if let Some((g, m)) = num(&t["gamma"]).zip(mult) {
            count(&mut out, "gamma_eligible_trades");
            inc(&mut out, "signed_gamma", sign * g * amount * m);
        } else {
            count(&mut out, "gamma_missing_trades");
        }
        let vega = num(&t["vega"]).zip(mult).and_then(|(v, m)| {
            match text(&t["vega_unit"], "").to_uppercase().as_str() {
                "PER_1_VOL_POINT" => Some((v, m)),
                "PER_1_IV_UNIT" => Some((v / 100.0, m)),
                _ => None,
            }
        });
        if let Some((v, m)) = vega {
            count(&mut out, "vega_eligible_trades");
            inc(&mut out, "signed_vega", sign * v * amount * m);
        } else {
            count(&mut out, "vega_missing_or_unknown_unit_trades");
        }
    }
    finalize(out)
}
fn series(template: &Value, legs: &[Value], width: i64) -> Vec<Value> {
    let mut grouped = BTreeMap::<i64, Vec<_>>::new();
    for t in legs {
        if let Some(at) = time(t, None) {
            grouped
                .entry(at.timestamp_millis().div_euclid(width) * width)
                .or_default()
                .push(t);
        }
    }
    let mut cum = BTreeMap::from([
        ("ncp_usd", 0.0),
        ("npp_usd", 0.0),
        ("directional_net_premium_usd", 0.0),
        ("signed_delta_notional_usd", 0.0),
        ("net_volume", 0.0),
    ]);
    grouped
        .into_iter()
        .map(|(at, trades)| {
            let mut row = bucket(template, &trades, false);
            let quote = bucket(template, &trades, true);
            for k in [
                "ncp_usd",
                "npp_usd",
                "gross_taker_net_premium_usd",
                "directional_net_premium_usd",
                "unknown_premium_usd",
            ] {
                row[k] = quote[k].clone();
            }
            row["timestamp"] = json!(utc_z(DateTime::from_timestamp_millis(at).unwrap()));
            row["underlying_price"] =
                json!(trades.iter().rev().find_map(|r| num(&r["index_price"])));
            row["net_volume"] = json!(
                trades
                    .iter()
                    .map(|r| match r["side"].as_str() {
                        Some("buy") => n(r, "amount"),
                        Some("sell") => -n(r, "amount"),
                        _ => 0.0,
                    })
                    .sum::<f64>()
            );
            for (k, v) in &mut cum {
                *v += n(&row, k);
                row[format!("cumulative_{k}")] = json!(round(*v, 4));
            }
            row
        })
        .collect()
}
pub fn compute(mut out: Value, tape: &Classified, at: DateTime<Utc>) -> Value {
    if tape.legs.is_empty() {
        return out;
    }
    let template = out["classifier_side"]["session"].clone();
    for (window, width) in [("1m", Some(60000)), ("5m", Some(300000)), ("session", None)] {
        let trades: Vec<_> = tape
            .legs
            .iter()
            .filter(|t| {
                width.is_none_or(|w| {
                    time(t, None).is_some_and(|t| {
                        (0..=w).contains(&(at.timestamp_millis() - t.timestamp_millis()))
                    })
                })
            })
            .collect();
        let quote = bucket(&template, &trades, true);
        let mut classified = bucket(&template, &trades, false);
        for k in [
            "ncp_usd",
            "npp_usd",
            "call_ask_premium_usd",
            "call_bid_premium_usd",
            "put_ask_premium_usd",
            "put_bid_premium_usd",
            "gross_taker_net_premium_usd",
            "directional_net_premium_usd",
            "call_net_premium_usd",
            "put_net_premium_usd",
            "net_premium_usd",
        ] {
            classified[k] = quote[k].clone();
        }
        out["classifier_side"][window] = classified;
        out["quote_side"][window] = quote;
    }
    for (k, w) in [("1m", 60000), ("5m", 300000)] {
        out["time_series"][k] = json!(series(&template, &tape.legs, w));
    }
    out["session_cumulative"] = out["time_series"]["1m"].clone();
    out["sweeps"] = json!(tape.sweeps);
    let (session, quote) = (
        &out["classifier_side"]["session"].clone(),
        &out["quote_side"]["session"].clone(),
    );
    let premium = n(quote, "premium_notional_coverage");
    let status = if n(quote, "side_classification_coverage") == 1.0 && premium == 1.0 {
        "AVAILABLE"
    } else if n(quote, "classified_trades") > 0.0 && premium > 0.0 {
        "PARTIAL"
    } else {
        "UNAVAILABLE"
    };
    out["status"] = json!(status);
    out["state"] = json!(match num(&session["signed_delta_notional_usd"])
        .filter(|_| n(session, "delta_coverage") > 0.0)
    {
        Some(x) if x > 0.0 => "POSITIVE_DELTA_FLOW",
        Some(x) if x < 0.0 => "NEGATIVE_DELTA_FLOW",
        Some(_) => "MIXED_DELTA_FLOW",
        None => "UNAVAILABLE",
    });
    let mut method = BTreeMap::new();
    let mut unknown = 0;
    let mut stale = 0;
    let mut severe = 0;
    let mut stale_premium = 0.0;
    for r in &tape.legs {
        *method
            .entry(text(&r["classification_method"], "UNKNOWN"))
            .or_insert(0usize) += 1;
        unknown += usize::from(r["side"].is_null());
        if matches!(
            r["quote_quality"].as_str(),
            Some("MODERATELY_STALE" | "SEVERELY_STALE")
        ) {
            stale += 1;
        }
        if r["quote_quality"] == "SEVERELY_STALE" {
            severe += 1;
            stale_premium += n(r, "price") * n(r, "amount") * n(r, "multiplier");
        }
    }
    let count = tape.legs.len();
    let coverage = (count - unknown) as f64 / count as f64;
    out["quality"]["trade_coverage"] = json!(coverage);
    out["quality"]["quote_freshness"] = json!(if stale > 0 { "DEGRADED" } else { "GOOD" });
    for k in [
        "delta_coverage",
        "vega_unit_coverage",
        "multiplier_coverage",
    ] {
        out["quality"][k] = session[k].clone();
    }
    out["components"]["premium_flow"] = json!({"status":status,"coverage":premium});
    for (k, m) in [
        ("delta_flow", "delta_coverage"),
        ("gamma_flow", "gamma_coverage"),
        ("vega_flow", "vega_unit_coverage"),
    ] {
        let v = n(session, m);
        out["components"][k]["coverage"] = session[m].clone();
        out["components"][k]["status"] = json!(if v == 1.0 {
            "AVAILABLE"
        } else if v > 0.0 {
            "PARTIAL"
        } else {
            "UNAVAILABLE"
        });
    }
    let diag = &mut out["diagnostics"];
    for k in [
        "side_classification_coverage",
        "premium_notional_coverage",
        "delta_greek_coverage",
        "delta_notional_coverage",
        "gamma_notional_coverage",
        "vega_notional_coverage",
        "delta_coverage",
        "vega_unit_coverage",
        "gamma_coverage",
        "multiplier_coverage",
    ] {
        diag[k] = session[k].clone();
    }
    diag["method_counts"] = json!(method);
    diag["unknown_trade_count"] = json!(unknown);
    diag["stale_quote_share"] = json!(stale as f64 / count as f64);
    diag["stale_quote_trade_count"] = json!(stale);
    diag["stale_quote_premium_usd"] = json!(stale_premium);
    diag["severely_stale_quote_share"] = json!(severe as f64 / count as f64);
    diag["classification_quality"] = json!(coverage * (1.0 - stale as f64 / count as f64));
    diag["missing_multiplier_count"] = session["missing_multiplier_trades"].clone();
    diag["missing_underlying_price_for_delta_count"] = session["delta_missing_spot_trades"].clone();
    out
}
pub fn positioning(out: &mut Value, legs: &[Value], spot: f64) {
    if legs.is_empty() {
        return;
    }
    let mut gamma = IndexMap::<F, f64>::new();
    let mut activity = IndexMap::<F, f64>::new();
    let mut classified = 0;
    let mut eligible = 0;
    for t in legs {
        if !truthy(&t["side"]) {
            continue;
        }
        classified += 1;
        let Some((g, m)) = num(&t["gamma"]).zip(num(&t["multiplier"])) else {
            continue;
        };
        eligible += 1;
        let strike = F(n(t, "strike"));
        let sign = if t["side"] == "buy" { 1.0 } else { -1.0 };
        *gamma.entry(strike).or_default() += sign * g * n(t, "amount") * m * spot * spot * 0.01;
        *activity.entry(strike).or_default() += g.abs() * n(t, "amount") * m * spot * spot * 0.01;
    }
    let coverage = ratio(eligible as f64, classified as f64);
    let vcoverage = activity.len() as f64 / legs.len() as f64;
    let render = |map: &IndexMap<F, f64>, sign: f64| {
        let mut rows: Vec<_> = map.iter().map(|(k, v)| (k.0, v * sign)).collect();
        let mut ranked = rows.clone();
        ranked.sort_by(|a, b| b.1.abs().total_cmp(&a.1.abs()));
        ranked.truncate(15);
        rows.sort_by(|a, b| a.0.total_cmp(&b.0));
        let list = |items: Vec<(f64, f64)>| {
            json!(
                items
                    .into_iter()
                    .map(|(k, v)| json!({"strike":k,"value":round(v,2)}))
                    .collect::<Vec<_>>()
            )
        };
        (list(rows), list(ranked))
    };
    for (k, map, sign) in [
        ("volume_gex", &activity, 1.0),
        ("taker_gamma_flow", &gamma, 1.0),
        ("dealer_directionalized_gex", &gamma, -1.0),
        ("directionalized_volume_gex", &gamma, -1.0),
    ] {
        let (rows, top) = render(map, sign);
        out[k]["by_strike"] = rows;
        out[k]["top_display"] = top;
        if k == "directionalized_volume_gex" {
            continue;
        }
        let cov = if k == "volume_gex" {
            json!(vcoverage)
        } else {
            coverage.clone()
        };
        let v = num(&cov).unwrap_or(0.0);
        out[k]["coverage"] = cov;
        out[k]["status"] = json!(if v == 1.0 {
            "AVAILABLE"
        } else if v > 0.0 {
            "PARTIAL"
        } else {
            "UNAVAILABLE"
        });
    }
    out["volume_gex"]["source"] = json!("TRADE_TAPE");
    out["dealer_directionalized_gex"]["eligible_trade_count"] = json!(eligible);
    out["dealer_directionalized_gex"]["classified_directional_trade_count"] = json!(classified);
}
