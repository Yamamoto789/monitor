//! Source timestamps, settlement clocks and per-contract point-in-time normalization.
use super::{Result, config};
use chrono::{DateTime, NaiveDate, NaiveDateTime, TimeZone, Utc};
use chrono_tz::Tz;
use serde_json::{Value, json};
use std::{collections::HashMap, path::Path};

pub(crate) type Stamp = DateTime<Utc>;

// Same system math function as Python's math.erf, including tail rounding.
#[cfg_attr(unix, link(name = "m"))]
unsafe extern "C" {
    safe fn erf(x: f64) -> f64;
}

pub(crate) fn cdf(x: f64) -> f64 {
    0.5 * (1.0 + erf(x / std::f64::consts::SQRT_2))
}

pub(crate) fn instant(text: &str, zone: Option<&str>, subject: &str) -> Result<Stamp> {
    if let Ok(dt) = DateTime::parse_from_rfc3339(text) {
        return Ok(dt.to_utc());
    }
    let text = text.replace(' ', "T");
    if let Ok(dt) = DateTime::parse_from_str(&text, "%Y-%m-%dT%H:%M:%S%.f%#z")
        .or_else(|_| DateTime::parse_from_str(&text, "%Y-%m-%dT%H:%M%#z"))
    {
        return Ok(dt.to_utc());
    }
    let naive = text
        .parse::<NaiveDateTime>()
        .or_else(|_| NaiveDateTime::parse_from_str(&text, "%Y-%m-%dT%H:%M"))
        .or_else(|_| {
            text.parse::<NaiveDate>()
                .map(|day| day.and_time(chrono::NaiveTime::MIN))
        })
        .map_err(|_| format!("Invalid {subject} timestamp"))?;
    let zone = zone
        .filter(|s| !s.is_empty())
        .ok_or_else(|| format!("timezone-naive {subject} timestamp requires source_timezone"))?
        .parse::<Tz>()
        .map_err(|_| "Unknown source timezone")?;
    zone.from_local_datetime(&naive)
        .earliest()
        .map(|x| x.to_utc())
        .ok_or_else(|| format!("Invalid local {subject} timestamp"))
}

pub(crate) fn years(
    stamp: Stamp,
    expiration: &str,
    market: &str,
    am: bool,
    calendar: &Value,
) -> Result<f64> {
    let (zone, clock) = match market {
        "TW_EQUITY" => ("Asia/Taipei", "13:30"),
        "HK_EQUITY" => ("Asia/Hong_Kong", "16:00"),
        "CN_EQUITY" => ("Asia/Shanghai", "15:00"),
        "JP_EQUITY" => ("Asia/Tokyo", "15:30"),
        "KR_EQUITY" => ("Asia/Seoul", "15:30"),
        "PRECIOUS_METAL_COMEX" => ("America/Chicago", "13:30"),
        "CRYPTO" => ("UTC", "08:00"),
        _ => ("America/New_York", "16:00"),
    };
    let expiry = if expiration.contains(['T', ' ']) {
        instant(expiration, Some(zone), "expiry")?
    } else {
        let close = if market == "US_EQUITY" && am && expiration.len() == 10 {
            "09:30"
        } else {
            calendar[market]["early_close"][expiration]
                .as_str()
                .unwrap_or(clock)
        };
        instant(&format!("{expiration}T{close}:00"), Some(zone), "expiry")?
    };
    Ok((expiry - stamp)
        .num_microseconds()
        .ok_or("Expiry out of range")?
        .max(0) as f64
        / 1e6
        / 31_536_000.)
}

fn truth(v: &Value) -> bool {
    match v {
        Value::Null => false,
        Value::Bool(b) => *b,
        Value::Number(n) => n.as_f64() != Some(0.),
        Value::String(s) => !s.is_empty(),
        Value::Array(a) => !a.is_empty(),
        Value::Object(o) => !o.is_empty(),
    }
}

fn object(v: &Value) -> Result<Value> {
    if !truth(v) {
        Ok(json!({}))
    } else if v.is_object() {
        Ok(v.clone())
    } else {
        Err("Expected object".into())
    }
}

fn price(raw: &Value, meta: &mut Value) -> Result<f64> {
    let spot = raw["underlying_price"]
        .as_f64()
        .filter(|v| *v > 0.)
        .ok_or("underlying_price must be a positive numeric analysis price")?;
    let mut price = object(&meta["analysis_price"])?;
    if !truth(&price) {
        price = json!({"value":spot,"source_field":"underlying_price","kind":"user_supplied",
            "timestamp":raw["timestamp"],"is_fallback":false,"intraday_eligible":true,"label":"分析基準價"});
    }
    let field = price["source_field"]
        .as_str()
        .unwrap_or("")
        .trim()
        .to_ascii_lowercase();
    let kind = price["kind"]
        .as_str()
        .unwrap_or("")
        .trim()
        .to_ascii_lowercase();
    if matches!(kind.as_str(), "previous_close" | "reference_price")
        || matches!(
            field.rsplit('.').next().unwrap_or(""),
            "previous_close"
                | "prev_close"
                | "prev_day_close"
                | "daily_close"
                | "reference_price"
                | "ref_price"
                | "crefprice"
        )
    {
        let label = if field.is_empty() { kind } else { field };
        return Err(format!(
            "analysis price cannot use {label}; previous/reference close is context only"
        ));
    }
    if truth(&price["is_fallback"]) && !truth(&price["fallback_reason"]) {
        return Err("analysis price fallback must declare fallback_reason".into());
    }
    if !price["value"].is_null()
        && price["value"]
            .as_f64()
            .is_none_or(|v| (v - spot).abs() > (spot * 1e-9).max(1e-9))
    {
        return Err("analysis price metadata value does not match underlying_price".into());
    }
    price["value"] = json!(spot);
    if !truth(&price["timestamp"]) {
        price["timestamp"] = raw["timestamp"].clone()
    }
    meta["analysis_price"] = price;
    Ok(spot)
}

fn zone(call: bool, ratio: f64, delta: f64) -> &'static str {
    if (0.98..=1.02).contains(&ratio) {
        return "ATM";
    }
    let distance = if call { ratio - 1. } else { 1. - ratio };
    if distance < 0. {
        "ITM"
    } else if distance >= 0.2 || delta.abs() < 0.1 {
        "DEEP_OTM"
    } else {
        "OTM"
    }
}

struct Pricing {
    spot: f64,
    black76: bool,
}

impl Pricing {
    fn delta(&self, call: bool, k: f64, t: f64, iv: f64, r: f64, q: f64) -> Result<f64> {
        if t <= 0. || iv <= 0. {
            return Ok(if call && self.spot > k {
                1.
            } else if !call && self.spot < k {
                -1.
            } else {
                0.
            });
        }
        let (carry, discount) = if self.black76 { (0., r) } else { (r - q, q) };
        let d1 = ((self.spot / k).ln() + (carry + 0.5 * iv.powi(2)) * t) / (iv * t.sqrt());
        let delta = (-discount * t).exp() * (cdf(d1) - if call { 0. } else { 1. });
        if !delta.is_finite() {
            return Err("Invalid fallback delta".into());
        }
        Ok(delta)
    }
}

/// Normalize a standard provider snapshot without changing the caller's input.
///
/// Requires `symbol`, `timestamp`, a positive `underlying_price` and `options`.
/// An offset-free timestamp requires an explicit source time zone. Source
/// greeks take precedence over model deltas. Excluded revisions and hidden
/// open interest are counted separately in `pit_exclusions`.
pub fn normalize(root: &Path, raw: &Value) -> Result<Value> {
    owned(root, raw.clone())
}

pub(super) fn owned(root: &Path, mut raw: Value) -> Result<Value> {
    let market = raw
        .get("market")
        .map_or(Some("US_EQUITY"), Value::as_str)
        .ok_or("Invalid market")?;
    let markets = config(root, "market_params.json")?;
    let params = &markets[market];
    let model = params["pricing_model"].as_str().ok_or_else(|| {
        format!("未知市場類型: {market}，請確認 config/market_params.json 是否已定義")
    })?;
    let calendar =
        monitor_collector::files::read_optional(&root.join("config/market_holidays.json"))
            .map_err(|_| "Invalid market calendar")?
            .unwrap_or_default();
    let mut meta = object(&raw["source_metadata"])?;
    let spot = price(&raw, &mut meta)?;
    let pricing = Pricing {
        spot,
        black76: model == "black_76",
    };
    let market = market.to_owned();
    let rows = raw
        .get_mut("options")
        .and_then(Value::as_array_mut)
        .map(std::mem::take)
        .ok_or("Missing options array")?;
    let source_zone = raw["source_timezone"]
        .as_str()
        .filter(|s| !s.is_empty())
        .or_else(|| meta["timezone"].as_str());
    let stamp = instant(
        raw["timestamp"].as_str().ok_or("Missing timestamp")?,
        source_zone,
        "source",
    )?;
    let after = |v: &Value| -> Result<bool> {
        Ok(truth(v)
            && instant(
                v.as_str().ok_or("Invalid option timestamp")?,
                source_zone,
                "option",
            )? > stamp)
    };
    let mut exclusions = 0;
    let mut hidden = 0;
    // Cache settlement clocks by root convention and listed expiry. SPX and
    // SPXW can share the same listed date but settle hours apart.
    let mut times: [HashMap<String, f64>; 2] = Default::default();
    let mut options = Vec::with_capacity(rows.len());
    for mut row in rows {
        if !row.is_object() {
            return Err("Invalid option".into());
        }
        if after(&row["fetched_at"])? {
            exclusions += 1;
            continue;
        }
        let oi = &row["open_interest_available_at"];
        if after(if truth(oi) {
            oi
        } else {
            &row["oi_available_at"]
        })? {
            row["open_interest"] = Value::Null;
            row["oi_pit_status"] = json!("NOT_YET_AVAILABLE");
            hidden += 1;
        }
        let rate = |key: &str, default: Option<f64>| -> Result<f64> {
            row.get(key)
                .or_else(|| raw.get(key))
                .map_or(default, Value::as_f64)
                .ok_or_else(|| format!("{key} must be a finite numeric value"))
        };
        let q = rate("dividend_yield", Some(0.))?;
        let r = rate("risk_free_rate", params["risk_free_rate"].as_f64())?;
        row["dividend_yield"] = json!(q);
        row["risk_free_rate"] = json!(r);
        let strike = row["strike"]
            .as_f64()
            .filter(|v| *v > 0.)
            .ok_or("Invalid strike")?;
        let call = match row["type"].as_str().unwrap_or("") {
            "call" => true,
            "put" => false,
            kind => return Err(format!("unknown option type: {kind}")),
        };
        if !truth(&row["greeks"]) {
            row["greeks"] = json!({})
        }
        if !row["greeks"].is_object() {
            return Err("Invalid greeks".into());
        }
        let delta = if row["greeks"]["delta"].is_null() {
            let expiration = row["expiration"].as_str().ok_or("Missing expiration")?;
            let am = row["root"] == "SPX";
            let cache = &mut times[usize::from(am)];
            let t = match cache.get(expiration) {
                Some(&t) => t,
                None => {
                    let t = years(stamp, expiration, &market, am, &calendar)?;
                    cache.insert(expiration.to_owned(), t);
                    t
                }
            };
            let delta = pricing.delta(
                call,
                strike,
                t,
                row["iv"].as_f64().ok_or("Missing iv")?,
                r,
                q,
            )?;
            row["greeks"]["delta"] = json!(delta);
            row["delta_source"] = json!(format!("fallback_{model}"));
            delta
        } else {
            row["delta_source"] = json!("provided");
            row["greeks"]["delta"].as_f64().ok_or("Invalid delta")?
        };
        let ratio = strike / spot;
        row["moneyness"] = json!(ratio);
        row["moneyness_zone"] = json!(zone(call, ratio, delta));
        options.push(row);
    }
    let mut context = json!({});
    for key in [
        "prior_session",
        "session",
        "realized_volatility",
        "realized_closes",
        "vix",
        "vix1d",
        "session_high",
        "session_low",
        "previous_close",
        "source",
    ] {
        if let Some(v) = raw.get(key) {
            context[key] = v.clone()
        }
    }
    context["source_metadata"] = meta;
    let mut result = json!({"symbol":raw.get("symbol").ok_or("Missing symbol")?,"market":market,"underlying_price":spot,
        "timestamp":raw["timestamp"],"market_params_used":params,"market_liquidity":object(&raw["market_liquidity"])?,
        "pit_exclusions":{"revision_after_cutoff":exclusions,"oi_not_yet_available":hidden}});
    result["context"] = context;
    result["options"] = Value::Array(options);
    Ok(result)
}
