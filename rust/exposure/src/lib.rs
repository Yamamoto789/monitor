//! In-memory SPX snapshot analytics. The quote upload never touches a data store.
mod calendar;
mod estimate;
mod export;
mod gamma;
mod occ;
mod public;
pub use public::handle;

use calendar::{Calendar, utc_string};
use chrono::{DateTime, Utc};
use serde::{Deserialize, de::DeserializeOwned};
use serde_json::{Value, json};
use std::{collections::HashMap, fs, path::Path};

type Result<T> = std::result::Result<T, String>;

fn config<T: DeserializeOwned>(root: &Path, file: &str) -> Result<T> {
    let bytes =
        fs::read(root.join("config").join(file)).map_err(|e| format!("Cannot load {file}: {e}"))?;
    serde_json::from_slice(&bytes).map_err(|e| format!("Invalid {file}: {e}"))
}

#[derive(Deserialize)]
struct Exposure {
    contract_multiplier: HashMap<String, f64>,
    dealer_position_models: Vec<String>,
    dealer_position_model: String,
    flip_scan_range: f64,
    flip_scan_step: f64,
}

impl Exposure {
    fn multiplier(&self) -> Result<f64> {
        self.contract_multiplier
            .get("US_EQUITY")
            .or_else(|| self.contract_multiplier.get("default"))
            .copied()
            .ok_or_else(|| "Missing contract multiplier".into())
    }
}

#[derive(Deserialize)]
struct Market {
    risk_free_rate: f64,
    pricing_model: String,
}

fn us_market(root: &Path) -> Result<Market> {
    config::<HashMap<String, Value>>(root, "market_params.json")?
        .remove("US_EQUITY")
        .ok_or_else(|| "Missing US_EQUITY configuration".to_string())
        .and_then(|v| serde_json::from_value(v).map_err(|e| e.to_string()))
}

#[derive(Deserialize)]
struct Intraday {
    data_quality: Quality,
}

#[derive(Deserialize)]
struct Quality {
    stale_after_seconds: HashMap<String, u64>,
    minimum_contracts: usize,
}

/// Like Python round(value, digits), round the original binary float to decimal
/// places without a second rounding introduced by multiplying by 10^digits.
fn rounded(value: f64, digits: usize) -> f64 {
    format!("{value:.digits$}")
        .parse()
        .expect("formatted float")
}

fn quality(
    snapshot: &export::Snapshot,
    params: Quality,
    evaluated: DateTime<Utc>,
) -> Result<Value> {
    let count = snapshot.contracts.len();
    let threshold = *params
        .stale_after_seconds
        .get("cboe")
        .or_else(|| params.stale_after_seconds.get("default"))
        .ok_or_else(|| "Missing stale quote threshold".to_string())?;
    let delay = calendar::elapsed(evaluated, snapshot.observed);
    let stale = delay > threshold as f64;
    let mut warnings = Vec::new();
    if stale {
        warnings.push(format!(
            "quote timestamp is stale by {delay:.0}s (threshold {threshold}s)"
        ));
    }
    if count < params.minimum_contracts {
        warnings.push(format!(
            "only {count} contracts; minimum quality target is {}",
            params.minimum_contracts
        ));
    }
    // Cboe already removed invalid quotes, IVs and counts and rejected future timestamps.
    Ok(json!({
        "status": if warnings.is_empty() {"good"} else {"degraded"},
        "source": "cboe", "source_timestamp": utc_string(snapshot.observed),
        "evaluated_at": utc_string(evaluated), "delay_seconds": rounded(delay, 2),
        "future_timestamp_seconds": 0.0, "stale": stale, "stale_after_seconds": threshold,
        "contract_count": count, "valid_iv_count": count, "missing_iv_ratio": 0.0,
        "missing_oi_ratio": 0.0, "missing_bid_ask_ratio": 0.0, "invalid_bid_ask_ratio": 0.0,
        "crossed_bid_ask_ratio": 0.0, "analysis_price": snapshot.metadata["analysis_price"],
        "warnings": warnings,
    }))
}

/// Project the same validated export into the standard chain format. The
/// export header is not a quote clock and cannot authorize intraday signals.
pub fn csv_chain(root: &Path, body: &[u8]) -> Result<Value> {
    let snapshot = export::parse(root, body, &Utc::now)?;
    let mut rows = Vec::with_capacity(snapshot.contracts.len());
    for row in snapshot.contracts {
        let mid: f64 = format!("{:.6}", (row.bid + row.ask) / 2.0)
            .parse()
            .map_err(|_| "Invalid midpoint")?;
        rows.push(json!({
            "root":row.root, "option_symbol":row.id, "expiration":row.expiry,
            "type":if row.call {"call"} else {"put"}, "strike":row.strike,
            "bid":row.bid, "ask":row.ask, "mid":mid, "iv":row.iv,
            "volume":row.volume, "open_interest":row.oi, "greeks":{"delta":null}
        }));
    }
    Ok(
        json!({"symbol":"SPX", "market":"US_EQUITY", "timestamp":utc_string(snapshot.observed),
              "underlying_price":snapshot.spot, "source_metadata":snapshot.metadata, "options":rows}),
    )
}

/// Analyze one manually exported Cboe CSV. `root` is the monitor project root.
pub fn analyze_csv(root: &Path, body: &[u8], dealer: Option<&str>) -> Result<Value> {
    analyze_with_clock(root, body, dealer, Utc::now)
}

fn analyze_with_clock(
    root: &Path,
    body: &[u8],
    dealer: Option<&str>,
    clock: impl Fn() -> DateTime<Utc>,
) -> Result<Value> {
    let params: Exposure = config(root, "exposure_params.json")?;
    let model = gamma::Model::select(&params, dealer)?;
    let snapshot = export::parse(root, body, &clock)?;
    let market = us_market(root)?;
    let quality = quality(
        &snapshot,
        config::<Intraday>(root, "intraday_params.json")?.data_quality,
        clock(),
    )?;
    let exposure = gamma::compute(&snapshot, model, &params, &market)?;
    Ok(json!({
        "symbol":"SPX", "underlying_price":snapshot.spot, "timestamp":utc_string(snapshot.observed),
        "provenance":{"source":"cboe","source_metadata":snapshot.metadata,"analysis_mode":"snapshot"},
        "data_quality":quality, "exposure":exposure,
    }))
}

#[cfg(test)]
mod tests;
