//! Authorized Cboe-format local JSON. Export-header timestamps from CSV cannot
//! establish a quote time and must never enter the validation archive.
use crate::{
    calendar::{Calendar, Day, Stamp, iso},
    files::read_json,
    validation::valid_chain,
};
use anyhow::{Context, Result, ensure};
use chrono::{DateTime, NaiveDateTime, NaiveTime, Utc};
use chrono_tz::America::New_York;
use serde_json::{Value, json};
use std::{
    collections::{BTreeSet, HashSet},
    path::Path,
};

fn ticker(symbol: &str) -> Result<String> {
    let key = symbol
        .trim()
        .trim_start_matches(['_', '^'])
        .to_ascii_uppercase();
    ensure!(
        (1..=14).contains(&key.len())
            && key.as_bytes()[0].is_ascii_uppercase()
            && key
                .bytes()
                .all(|b| b.is_ascii_uppercase() || b.is_ascii_digit() || b == b'.' || b == b'-'),
        "Invalid option ticker"
    );
    Ok(key)
}

fn utc(t: Stamp) -> String {
    iso(t).replace("+00:00", "Z")
}

fn source_time(s: &str) -> Result<(Stamp, String, &'static str)> {
    if let Ok(dt) = DateTime::parse_from_rfc3339(s) {
        let offset = if dt.offset().local_minus_utc() == 0 {
            "UTC".into()
        } else {
            format!("UTC{}", dt.offset())
        };
        Ok((dt.to_utc(), offset, "EXPLICIT_OFFSET"))
    } else {
        let dt = s.replace(' ', "T").parse::<NaiveDateTime>()?;
        Ok((dt.and_utc(), "UTC".into(), "KNOWN_ENDPOINT_CONVENTION"))
    }
}

pub(crate) struct Contract<'a> {
    pub root: &'a str,
    pub expiry: Day,
    pub kind: &'static str,
    pub strike: f64,
}

impl<'a> Contract<'a> {
    pub fn parse(code: &'a str, key: &str) -> Result<Self> {
        ensure!(code.len() > 15 && code.is_ascii(), "Invalid OCC symbol");
        let (root, tail) = code.split_at(code.len() - 15);
        ensure!(
            root.bytes().all(|b| b.is_ascii_uppercase())
                && (root == key || (key == "SPX" && root == "SPXW")),
            "Cboe contract root mismatch"
        );
        let date = &tail[..6];
        let units = &tail[7..];
        ensure!(
            date.bytes()
                .chain(units.bytes())
                .all(|b| b.is_ascii_digit()),
            "Invalid OCC symbol"
        );
        let expiry = Day::parse_from_str(&format!("20{date}"), "%Y%m%d")?;
        let kind = match &tail[6..7] {
            "C" => "call",
            "P" => "put",
            _ => anyhow::bail!("Invalid option right"),
        };
        let strike = units.parse::<u32>()? as f64 / 1000.;
        ensure!(strike > 0., "Invalid strike");
        Ok(Self {
            root,
            expiry,
            kind,
            strike,
        })
    }

    pub fn expired(&self, calendar: &Calendar, observed: Stamp) -> bool {
        let local = observed.with_timezone(&New_York);
        let close = if self.root == "SPX" {
            NaiveTime::from_hms_opt(9, 30, 0).unwrap()
        } else {
            calendar.close_clock(self.expiry)
        };
        self.expiry < local.date_naive()
            || self.expiry == local.date_naive() && local.time() >= close
    }
}

pub(crate) fn quantity(v: &Value) -> Option<u64> {
    v.as_f64()
        .filter(|n| n.fract() == 0. && (0.0..=9_007_199_254_740_991.).contains(n))
        .map(|x| x as u64)
}

pub fn parse(root: &Path, raw: &Value, symbol: &str, received: Stamp) -> Result<Value> {
    let key = ticker(symbol)?;
    let data = &raw["data"];
    ensure!(
        ticker(data["symbol"].as_str().context("Missing symbol")?)? == key,
        "Cboe snapshot underlying mismatch"
    );
    let source = raw["timestamp"]
        .as_str()
        .context("Missing timestamp")?
        .trim();
    let (observed, zone, status) = source_time(source)?;
    let stamp = utc(observed);
    let calendar = Calendar::load(root)?;
    ensure!(
        observed <= received
            && observed.with_timezone(&New_York).date_naive() >= calendar.completed(received)?,
        "Cboe snapshot is stale or future dated"
    );
    let max_iv =
        read_json(&root.join("config/data_source_params.json"))?["cboe"]["max_reasonable_iv"]
            .as_f64()
            .context("Missing IV limit")?;
    let spot = data["current_price"]
        .as_f64()
        .filter(|p| *p > 0.)
        .context("Missing Cboe current price")?;
    let range = data["low"]
        .as_f64()
        .zip(data["high"].as_f64())
        .filter(|(lo, hi)| *lo > 0. && hi >= lo);
    let outside = range.is_some_and(|(low, high)| !(low..=high).contains(&spot));
    let ambiguous = outside
        && data["close"]
            .as_f64()
            .zip(data["prev_day_close"].as_f64())
            .is_some_and(|(x, y)| (x - y).abs() <= 1e-9);
    let rows = data["options"].as_array().context("No options array")?;
    let mut ids = HashSet::new();
    let mut roots = BTreeSet::new();
    let mut expiries = HashSet::new();
    let mut options = Vec::new();
    for row in rows {
        let code = row["option"].as_str().context("Missing OCC symbol")?;
        ensure!(ids.insert(code), "Duplicate option contracts");
        let item = Contract::parse(code, &key)?;
        if item.expiry < observed.with_timezone(&New_York).date_naive()
            || (matches!(item.root, "SPX" | "SPXW") && item.expired(&calendar, observed))
        {
            continue;
        }
        let (Some(bid), Some(ask), Some(iv), Some(volume), Some(oi)) = (
            row["bid"].as_f64(),
            row["ask"].as_f64(),
            row["iv"].as_f64(),
            quantity(&row["volume"]),
            quantity(&row["open_interest"]),
        ) else {
            continue;
        };
        if bid <= 0. || ask < bid || iv <= 0. || iv > max_iv {
            continue;
        }
        let mid = format!("{:.6}", (bid + ask) * 0.5).parse::<f64>()?;
        ensure!(mid.is_finite(), "Invalid mid price");
        roots.insert(item.root);
        expiries.insert(item.expiry);
        options.push(json!({"root":item.root,"expiration":item.expiry,"type":item.kind,"strike":item.strike,
            "option_symbol":code,"bid":row["bid"],"ask":row["ask"],"mid":mid,"iv":row["iv"],"volume":volume,
            "open_interest":oi,"greeks":{"delta":row["delta"]}}));
    }
    let session = json!({"open":data["open"],"high":data["high"],"low":data["low"],"close":data["close"],
        "previous_close":if ambiguous{&Value::Null}else{&data["prev_day_close"]}});
    let ohlc = session
        .as_object()
        .unwrap()
        .values()
        .any(|v| v.as_f64().is_some_and(|p| p > 0.));
    let mut result = json!({"symbol":key,"market":"US_EQUITY","underlying_price":data["current_price"],"timestamp":stamp,
    "options":options,"source_metadata":{
        "provider":"Cboe delayed quotes","quote_timestamp":stamp,"source_timestamp_raw":source,
        "source_timezone":zone,"source_timezone_status":status,"source_timestamp_utc":stamp,"received_at_utc":utc(received),
        "observed_latency_seconds":(received-observed).num_microseconds().context("Invalid latency")? as f64/1e6,
        "session_ohlc_available":ohlc,"transport":"local_export","contracts_received":rows.len(),
        "contracts_kept":options.len(),"roots":roots,"expiration_count":expiries.len(),
        "analysis_price":{
            "value":data["current_price"],"source_field":"data.current_price",
            "kind":if outside{"extended_hours_or_mixed_session_quote"}else{"delayed_quote"},
            "timestamp":stamp,"is_fallback":false,"intraday_eligible":!outside,
            "label":if outside{"Cboe 延遲盤外價格"}else{"Cboe 延遲現價"},
            "range_check_status":if outside{"outside_regular_session_range"}else{"inside_or_regular_range_unavailable"},
            "regular_session_range":range.map(|_|json!([data["low"],data["high"]])),
            "previous_close_scope_status":if ambiguous{"ambiguous_after_session_roll"}else{"reported"}
        }
    }});
    ensure!(valid_chain(&result), "No usable two-sided option chain");
    if ohlc {
        result["session_high"] = session["high"].clone();
        result["session_low"] = session["low"].clone();
        result["previous_close"] = session["previous_close"].clone();
        result["session"] = session;
    }
    if data["close"].as_f64().is_some_and(|p| p > 0.) {
        result["source_metadata"]["session_close"] = json!({"value":data["close"],"source_field":"data.close",
            "kind":"regular_session_close","timestamp":stamp,"label":"Cboe 正規時段收盤"});
    }
    if ambiguous {
        result["source_metadata"]["reported_previous_close"] = json!({"value":data["prev_day_close"],
            "source_field":"data.prev_day_close","status":"ambiguous_after_session_roll","use":"provenance_only"});
    }
    Ok(result)
}

pub fn load(root: &Path, symbol: &str) -> Result<Value> {
    let key = ticker(symbol)?;
    let dir = std::env::var_os("MONITOR_CBOE_DIR")
        .filter(|s| !s.is_empty())
        .map_or_else(|| root.join("runtime/cboe"), Into::into);
    if key == "SPX" && dir.join("SPX.csv").is_file() {
        anyhow::bail!(
            "SPX CSV export headers cannot establish an observation time. Keep one authorized SPX JSON file for validation."
        );
    }
    let raw = read_json(&dir.join(format!("{key}.json")))?;
    parse(root, &raw, &key, Utc::now())
}
