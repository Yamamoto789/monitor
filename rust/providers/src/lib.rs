//! Option chain acquisition and normalization. No credentials, cache or archive writes.
//!
//! Both entry points take the monitor project root (the parent of `config`).
//! [normalize] consumes the standard option schema and performs no network I/O.
//! [load] selects a provider, converts its raw response, then normalizes once.
//! The host owns DTE scope, analytics, freshness scoring and optional enrichment.
//! A nonempty `trade_provider` request is handed back before any provider I/O.
use serde_json::{Value, json};
use std::{collections::HashMap, path::Path};

mod normalize;
pub use normalize::normalize;
mod asia;
mod crypto;
mod futu;
mod ibkr;
mod tape;
#[cfg(test)]
mod tests;
mod transport;
pub use tape::attach_trades;

type Result<T> = std::result::Result<T, String>;

fn config(root: &Path, name: &str) -> Result<Value> {
    monitor_collector::files::read_json(&root.join("config").join(name))
        .map_err(|_| format!("Cannot load {name}"))
}

fn limit(root: &Path, provider: &str) -> Result<f64> {
    config(root, "data_source_params.json")?[provider]["max_reasonable_iv"]
        .as_f64()
        .ok_or_else(|| format!("Missing {provider} IV limit"))
}

fn number(v: &Value) -> Option<f64> {
    v.as_f64()
        .or_else(|| v.as_str()?.trim().parse().ok())
        .filter(|x| x.is_finite())
}

fn rounded(x: f64, places: usize) -> f64 {
    format!("{x:.places$}").parse().expect("formatted float")
}

fn digits(s: &str) -> bool {
    !s.is_empty() && s.bytes().all(|c| c.is_ascii_digit())
}

fn hk_stock(s: &str) -> bool {
    let code = s
        .strip_prefix("HK.")
        .or_else(|| s.strip_suffix(".HK"))
        .unwrap_or(s);
    code.len() <= 5 && digits(code)
}

fn recommended(s: &str) -> &'static str {
    match s {
        _ if s.ends_with("-DEMO") => "demo",
        "BTC" | "ETH" => "deribit",
        _ if s.starts_with("TXO") => "taifex",
        _ if s.starts_with("HSI") => "hkex",
        _ if hk_stock(s) => "futu",
        _ if s.len() == 6 && digits(s) => "sina",
        _ => "cboe",
    }
}

pub fn source(query: &HashMap<String, String>) -> Result<(String, String)> {
    let symbol = query
        .get("symbol")
        .map_or("", String::as_str)
        .trim()
        .to_ascii_uppercase();
    if symbol.is_empty() {
        return Err("代碼不可為空".into());
    }
    let suggestion = recommended(&symbol);
    let source = query
        .get("source")
        .map(String::as_str)
        .filter(|s| !s.is_empty())
        .unwrap_or(suggestion)
        .trim()
        .to_ascii_lowercase();
    match source.as_str() {
        "deribit" | "okx" if !matches!(symbol.as_str(), "BTC" | "ETH") => {
            return Err(format!(
                "{} 只支援 BTC/ETH 期權，不能查詢 {symbol}；請改用 {}",
                source.to_uppercase(),
                suggestion.to_uppercase()
            ));
        }
        "hkex" if symbol != "HSI" => {
            return Err("HKEX adapter 目前只支援 HSI；其他代碼請選擇對應市場資料源".into());
        }
        "futu" if !hk_stock(&symbol) => {
            return Err("Futu adapter 目前支援港股個股期權，例如 9988.HK 或 HK.09988".into());
        }
        "cboe" | "marketdata" | "ibkr" if hk_stock(&symbol) => {
            return Err(format!(
                "{symbol} 是港股代碼；港股個股期權請改用 FUTU 資料源"
            ));
        }
        "sina" if symbol.len() != 6 || !digits(&symbol) => {
            return Err("Sina adapter 只支援六位數中國 ETF 代碼，例如 510300".into());
        }
        "taifex" if symbol.len() > 14 || !symbol.bytes().all(|b| b.is_ascii_alphanumeric()) => {
            return Err("Invalid TAIFEX product".into());
        }
        "cboe" | "deribit" | "okx" | "taifex" | "hkex" | "sina" | "marketdata" | "ibkr"
        | "futu" | "demo" => (),
        _ => return Err(format!("未支援的資料源: {source}")),
    }
    Ok((symbol, source))
}

/// Load a normalized chain for `symbol` and optional `source` query parameters.
///
/// Cboe uses authorized local JSON or a manual SPX CSV. Deribit, OKX, TAIFEX, HKEX and Sina use
/// bounded, anonymous HTTPS calls. Run this blocking function on a worker.
/// IBKR uses the local IB_BAO service and Futu uses the configured OpenD quote socket.
/// `Ok(None)` hands demo, MarketData and trade
/// enrichment back to the host. Errors never switch quote sources.
pub fn load(root: &Path, query: &HashMap<String, String>) -> Result<Option<Value>> {
    load_with(root, query, &transport::Public::new())
}

fn load_with(
    root: &Path,
    query: &HashMap<String, String>,
    http: &impl transport::Transport,
) -> Result<Option<Value>> {
    let (symbol, source) = source(query)?;
    if query.get("trade_provider").is_some_and(|s| !s.is_empty()) {
        return Ok(None);
    }
    let mut raw = match source.as_str() {
        "cboe" => cboe_chain(root, &symbol)?,
        "ibkr" => ibkr::fetch(&symbol)?,
        "futu" => futu::fetch(root, &symbol)?,
        "deribit" | "okx" => crypto::fetch(root, &symbol, &source, http)?,
        "taifex" | "hkex" | "sina" => asia::fetch(root, &symbol, &source, http)?,
        _ => return Ok(None),
    };
    raw["source"] = json!(source);
    normalize::owned(root, raw).map(Some)
}

// CSV and JSON share the UI, but only a properly timestamped JSON chain
// can go through the collector's validation archive.
fn cboe_chain(root: &Path, symbol: &str) -> Result<Value> {
    use std::{fs::File, io::Read};
    if symbol.trim_start_matches(['_', '^']) == "SPX" {
        let dir = std::env::var_os("MONITOR_CBOE_DIR")
            .filter(|s| !s.is_empty())
            .map_or_else(|| root.join("runtime/cboe"), Into::into);
        let csv = dir.join("SPX.csv");
        if csv.is_file() {
            if dir.join("SPX.json").is_file() {
                return Err("SPX.csv 和 SPX.json 同時存在，請只保留一份授權報價。".into());
            }
            let mut body = Vec::new();
            File::open(csv)
                .and_then(|f| f.take(12 * 1024 * 1024 + 1).read_to_end(&mut body))
                .map_err(|_| "Cannot read SPX CSV")?;
            return monitor_exposure::csv_chain(root, &body);
        }
    }
    monitor_collector::cboe::load(root, symbol).map_err(|e| e.to_string())
}
