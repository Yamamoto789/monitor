//! Public crypto index quotes and coin-denominated option books.
use super::{Result, Value, digits, json, limit, normalize::years, number, rounded, transport};
use chrono::{DateTime, NaiveDate, SecondsFormat};
use std::{collections::HashMap, path::Path};

pub(super) fn fetch(
    root: &Path,
    symbol: &str,
    source: &str,
    http: &impl transport::Transport,
) -> Result<Value> {
    let raw = if source == "deribit" {
        let api = "https://www.deribit.com/api/v2/public";
        let mut book = http.json(
            &format!("{api}/get_book_summary_by_currency?currency={symbol}&kind=option"),
            None,
        )?;
        let index = http.json(
            &format!(
                "{api}/get_index_price?index_name={}_usd",
                symbol.to_ascii_lowercase()
            ),
            None,
        )?;
        let mut raw = json!({"currency":symbol,"index_price":index["result"]["index_price"]});
        raw["summaries"] = book.get_mut("result").ok_or("Missing Deribit book")?.take();
        raw
    } else {
        let get = |path: &str| -> Result<Value> {
            let mut response = http.json(
                &format!("https://www.okx.com/api/v5/{path}{symbol}-USD"),
                None,
            )?;
            if !response["code"].is_null() && response["code"] != "0" {
                return Err("OKX API error".into());
            }
            response
                .get_mut("data")
                .filter(|v| v.is_array())
                .map(Value::take)
                .ok_or_else(|| "Missing OKX data".into())
        };
        let mut raw = json!({"currency":symbol});
        raw["opt_summary"] = get("public/opt-summary?instFamily=")?;
        raw["tickers"] = get("market/tickers?instType=OPTION&instFamily=")?;
        raw["open_interest"] = get("public/open-interest?instType=OPTION&instFamily=")?;
        raw["index_price"] = json!(number(&get("market/index-tickers?instId=")?[0]["idxPx"]));
        raw
    };
    convert(root, source, &raw)
}

fn contract(name: &str, currency: &str, deribit: bool) -> Option<(NaiveDate, f64, &'static str)> {
    let mut parts = name.split('-');
    if parts.next()? != currency || (!deribit && parts.next()? != "USD") {
        return None;
    }
    let date = parts.next()?;
    let expiry = if deribit {
        if !(6..=7).contains(&date.len()) || !date.is_ascii() {
            return None;
        }
        let (day, rest) = date.split_at(date.len() - 5);
        let (mon, yy) = rest.split_at(3);
        if !digits(day) || !digits(yy) || !mon.bytes().all(|b| b.is_ascii_uppercase()) {
            return None;
        }
        NaiveDate::parse_from_str(&format!("20{yy}-{mon}-{day}"), "%Y-%b-%d").ok()?
    } else {
        if date.len() != 6 || !digits(date) {
            return None;
        }
        NaiveDate::parse_from_str(&format!("20{date}"), "%Y%m%d").ok()?
    };
    let text = parts.next()?;
    let separator = if deribit { 'd' } else { '.' };
    if !digits(text)
        && !text
            .split_once(separator)
            .is_some_and(|(a, b)| digits(a) && digits(b))
    {
        return None;
    }
    let strike = text.replace(separator, ".").parse::<f64>().ok()?;
    let kind = match parts.next()? {
        "C" => "call",
        "P" => "put",
        _ => return None,
    };
    if !strike.is_finite() || strike <= 0. || parts.next().is_some() {
        return None;
    }
    Some((expiry, strike, kind))
}

fn by_id(rows: &Value) -> HashMap<&str, &Value> {
    rows.as_array()
        .into_iter()
        .flatten()
        .filter_map(|v| Some((v["instId"].as_str()?, v)))
        .collect()
}

fn quantity(v: &Value) -> Option<f64> {
    if v.is_null() || v == "" {
        Some(0.)
    } else {
        number(v)
    }
}

pub(super) fn convert(root: &Path, source: &str, raw: &Value) -> Result<Value> {
    let deribit = source == "deribit";
    let symbol = raw["currency"].as_str().ok_or("Missing currency")?;
    let spot = raw["index_price"]
        .as_f64()
        .filter(|p| *p > 0.)
        .ok_or_else(|| {
            format!(
                "{} index price is unavailable; no close-price fallback is allowed",
                if deribit { "Deribit" } else { "OKX" }
            )
        })?;
    let max_iv = limit(root, source)?;
    let (rows, ts_key, id_key, provider, field, label) = if deribit {
        (
            "summaries",
            "creation_timestamp",
            "instrument_name",
            "Deribit public index",
            "get_index_price.index_price",
            "Deribit 現貨指數價",
        )
    } else {
        (
            "opt_summary",
            "ts",
            "instId",
            "OKX public index ticker",
            "index_ticker.idxPx",
            "OKX 現貨指數價",
        )
    };
    let rows = raw[rows].as_array().ok_or("Missing option summaries")?;
    let latest = rows
        .iter()
        .filter_map(|row| {
            row[ts_key]
                .as_i64()
                .or_else(|| row[ts_key].as_str()?.parse().ok())
        })
        .max()
        .filter(|v| *v > 0)
        .ok_or("Missing exchange quote timestamp")?;
    // Do not silently replace an unknown exchange observation with request
    // time. Quote age drives downstream intraday eligibility.
    let timestamp = DateTime::from_timestamp(latest / 1000, 0).ok_or("Invalid quote timestamp")?;
    let stamp = timestamp.to_rfc3339_opts(SecondsFormat::Secs, true);
    let tickers = by_id(&raw["tickers"]);
    let interests = by_id(&raw["open_interest"]);
    let mut options = Vec::new();
    for row in rows {
        let Some(name) = row[id_key].as_str() else {
            continue;
        };
        let Some((expiration, strike, kind)) = contract(name, symbol, deribit) else {
            continue;
        };
        let (bid, ask, iv, volume, oi, delta) = if deribit {
            (
                number(&row["bid_price"]),
                number(&row["ask_price"]),
                number(&row["mark_iv"]).map(|v| v / 100.),
                quantity(&row["volume"]),
                quantity(&row["open_interest"]),
                None,
            )
        } else {
            let Some(t) = tickers.get(name) else { continue };
            let delta = if row["deltaBS"].is_null() || row["deltaBS"] == "" {
                None
            } else {
                let Some(d) = number(&row["deltaBS"]) else {
                    continue;
                };
                Some(d)
            };
            (
                number(&t["bidPx"]),
                number(&t["askPx"]),
                number(&row["markVol"]),
                quantity(&t["vol24h"]),
                interests.get(name).map_or(Some(0.), |o| quantity(&o["oi"])),
                delta,
            )
        };
        let (Some(bid), Some(ask), Some(iv), Some(volume), Some(oi)) = (bid, ask, iv, volume, oi)
        else {
            continue;
        };
        if bid <= 0. || ask < bid || iv <= 0. || iv > max_iv {
            continue;
        }
        let expiry = expiration.to_string();
        let mut opt = json!({"expiration":expiry,"strike":strike,"type":kind,"bid":bid,"ask":ask,
            "mid":rounded((bid+ask)/2.,8),"iv":iv,"volume":volume,"open_interest":oi,"greeks":{"delta":delta}});
        if deribit {
            let forward = row["underlying_price"].as_f64().filter(|f| *f > 0.);
            opt["synthetic_forward_price"] = json!(forward);
            if let Some(f) = forward {
                let t = years(timestamp, &expiry, "CRYPTO", false, &Value::Null)?;
                if t > 0. {
                    opt["risk_free_rate"] = json!((f / spot).ln() / t);
                    opt["carry_source"] = json!("deribit_synthetic_forward");
                }
            }
        }
        options.push(opt);
    }
    let mut raw = json!({"symbol":symbol,"market":"CRYPTO","underlying_price":spot,"timestamp":stamp,
       "source_metadata":{"provider":provider,"analysis_price":{"value":spot,"source_field":field,
       "kind":"index_quote","timestamp":stamp,"is_fallback":false,"intraday_eligible":true,"label":label}}});
    raw["options"] = Value::Array(options);
    Ok(raw)
}
