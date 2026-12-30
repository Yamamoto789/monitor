//! Authorized Market Data chain adapter. A cache miss is terminal. Never
//! downgrade to per-contract pricing, follow redirects, or forward credentials.
use crate::{
    calendar::{Calendar, Stamp, iso},
    cboe::{Contract, quantity},
    validation::valid_chain,
};
use anyhow::{Context, Result, ensure};
use chrono::Utc;
use chrono_tz::America::New_York;
use serde_json::{Value, json};
use std::{
    collections::{BTreeSet, HashSet},
    path::Path,
    process::Command,
};

const COLUMNS: [&str; 9] = [
    "optionSymbol",
    "underlying",
    "updated",
    "underlyingPrice",
    "bid",
    "ask",
    "volume",
    "openInterest",
    "iv",
];

pub fn parse(root: &Path, raw: &Value, received: Stamp) -> Result<Value> {
    parse_symbol(root, raw, received, "SPX")
}

fn valid_symbol(symbol: &str) -> bool {
    (1..=6).contains(&symbol.len()) && symbol.bytes().all(|b| b.is_ascii_uppercase())
}

pub fn parse_symbol(root: &Path, raw: &Value, received: Stamp, symbol: &str) -> Result<Value> {
    ensure!(valid_symbol(symbol), "Unsupported Market Data ticker");
    let ids = raw["optionSymbol"]
        .as_array()
        .context("Missing option symbols")?;
    ensure!(
        raw["s"] == "ok" && !ids.is_empty(),
        "No Market Data option chain"
    );
    ensure!(
        COLUMNS
            .iter()
            .all(|&field| raw[field].as_array().is_some_and(|v| v.len() == ids.len())),
        "Incomplete Market Data columns"
    );
    let updated = raw["updated"][0]
        .as_i64()
        .context("Invalid Market Data time")?;
    let observed = Stamp::from_timestamp(updated, 0).context("Invalid Market Data time")?;
    let calendar = Calendar::load(root)?;
    ensure!(
        observed <= received
            && observed.with_timezone(&New_York).date_naive() >= calendar.completed(received)?,
        "Market Data quote is stale or future dated"
    );
    let spot = raw["underlyingPrice"][0]
        .as_f64()
        .filter(|v| *v > 0.)
        .context("Missing underlying price")?;
    let mut seen = HashSet::new();
    let mut rows = vec![];
    let mut roots = BTreeSet::new();
    for (i, value) in ids.iter().enumerate() {
        let code = value.as_str().context("Missing OCC symbol")?;
        ensure!(seen.insert(code), "Duplicate option contracts");
        let item = Contract::parse(code, symbol)?;
        ensure!(
            raw["underlying"][i] == symbol || (symbol == "SPX" && raw["underlying"][i] == "SPXW"),
            "Underlying mismatch"
        );
        ensure!(
            raw["updated"][i].as_i64() == Some(updated),
            "Inconsistent timestamps"
        );
        ensure!(
            raw["underlyingPrice"][i].as_f64() == Some(spot),
            "Inconsistent underlying prices"
        );
        if item.expired(&calendar, observed) {
            continue;
        }
        let (Some(bid), Some(ask), Some(iv), Some(volume), Some(oi)) = (
            raw["bid"][i].as_f64(),
            raw["ask"][i].as_f64(),
            raw["iv"][i].as_f64(),
            quantity(&raw["volume"][i]),
            quantity(&raw["openInterest"][i]),
        ) else {
            continue;
        };
        let mid = (bid + ask) / 2.;
        if bid <= 0. || ask < bid || iv <= 0. || !mid.is_finite() {
            continue;
        }
        roots.insert(item.root);
        rows.push(json!({"root":item.root,"expiration":item.expiry,"type":item.kind,"strike":item.strike,
            "option_symbol":code,"bid":raw["bid"][i],"ask":raw["ask"][i],"mid":mid,"iv":raw["iv"][i],
            "volume":volume,"open_interest":oi}));
    }
    let stamp = iso(observed);
    let result = json!({"symbol":symbol,"market":"US_EQUITY","underlying_price":raw["underlyingPrice"][0],"timestamp":stamp,
        "options":rows,"source_metadata":{"provider":"Market Data","quote_timestamp":stamp,"received_at_utc":iso(received),
        "contracts_received":ids.len(),"contracts_kept":rows.len(),"roots":roots,
        "analysis_price":{"value":raw["underlyingPrice"][0],"source_field":"underlyingPrice","kind":"cached_quote",
            "timestamp":stamp,"is_fallback":false,"intraday_eligible":false,"label":"Market Data 快取報價"}}});
    ensure!(valid_chain(&result), "No usable two-sided option chain");
    Ok(result)
}

pub fn load(root: &Path) -> Result<Value> {
    load_symbol(root, "SPX")
}
pub fn load_symbol(root: &Path, symbol: &str) -> Result<Value> {
    ensure!(valid_symbol(symbol), "Unsupported Market Data ticker");
    const KEY: &str = "MONITOR_MARKETDATA_TOKEN";
    let token = std::env::var(KEY).unwrap_or_default();
    let token = token.trim();
    ensure!(
        !token.is_empty() && token.bytes().all(|b| b.is_ascii_graphic()),
        "Missing or invalid Market Data authorization"
    );
    // Pass only through the private pipe, never the process argument list.
    let mut cmd = Command::new("curl");
    cmd.env_remove(KEY).args([
        "-q",
        "-fsS",
        "--proto",
        "=https",
        "--max-time",
        "20",
        "--max-filesize",
        "32000000",
        "--header",
        "@-",
        "--url",
        &format!(
            "https://api.marketdata.app/v1/options/chain/{symbol}/?mode=cached&expiration=all"
        ),
    ]);
    let header = format!("Authorization: Bearer {token}\n");
    let bytes = crate::provider::transfer(&mut cmd, Some(header.as_bytes()), 32_000_000)
        .context("Market Data cache unavailable")?;
    let data =
        serde_json::from_slice(&bytes).map_err(|_| anyhow::anyhow!("Invalid cached response"))?;
    parse_symbol(root, &data, Utc::now(), symbol)
}
