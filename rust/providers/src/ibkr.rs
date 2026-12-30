//! Quote-only adapter for the IB_BAO daemon. Its watch list is shared across requests.
use super::{Result, Value, json, number, rounded};
use std::{process::Command, sync::Mutex};

static WATCH: Mutex<()> = Mutex::new(());
const BASE: &str = "http://127.0.0.1:8000";

fn request(url: &str, watch: bool) -> Result<Vec<u8>> {
    let mut cmd = Command::new("curl");
    cmd.args([
        "-q",
        "--noproxy",
        "*",
        "--proto",
        "=http",
        "--globoff",
        "--fail",
        "--silent",
        "--connect-timeout",
        "3",
        "--max-time",
        if watch { "30" } else { "10" },
        "--request",
        if watch { "POST" } else { "GET" },
        "--url",
        url,
    ]);
    super::transport::bounded(
        &mut cmd,
        12 * 1024 * 1024,
        "IB_BAO quote service unavailable",
    )
}

pub(super) fn fetch(symbol: &str) -> Result<Value> {
    if symbol.len() > 32
        || !symbol.bytes().any(|c| c.is_ascii_alphanumeric())
        || !symbol
            .bytes()
            .all(|c| c.is_ascii_alphanumeric() || b".-_ ^".contains(&c))
    {
        return Err("Invalid IB_BAO symbol".into());
    }
    let escaped = symbol.replace('^', "%5E").replace(' ', "%20");
    let _guard = WATCH.lock().map_err(|_| "IB_BAO watch unavailable")?;
    request(&format!("{BASE}/api/watch/{escaped}"), true)?;
    let body = request(&format!("{BASE}/api/metrics?symbol={escaped}"), false)?;
    let rows: Vec<Value> = serde_json::from_slice(&body).map_err(|_| "Invalid IB_BAO metrics")?;
    convert(symbol, &rows)
}

pub(super) fn convert(symbol: &str, rows: &[Value]) -> Result<Value> {
    if rows.is_empty() {
        return Err("IB_BAO has no option metrics".into());
    }
    if rows.iter().any(|r| {
        !r["symbol"]
            .as_str()
            .is_some_and(|s| s.eq_ignore_ascii_case(symbol))
    }) {
        return Err("IB_BAO metrics belong to a different symbol".into());
    }
    let fresh = |row: &Value| row["is_stale"].as_bool() == Some(false);
    let has_price = |row: &Value| {
        row["underlying_price"]
            .as_f64()
            .is_some_and(|price| price > 0.)
    };
    let current = rows.iter().find(|r| fresh(r) && has_price(r));
    let reference = current
        .or_else(|| rows.iter().find(|r| has_price(r)))
        .ok_or("IB_BAO has no positive underlying price")?;
    let mut price = json!({"value":reference["underlying_price"],"source_field":"underlying_price","kind":"live_quote",
        "timestamp":reference["timestamp"],"is_fallback":current.is_none(),"intraday_eligible":current.is_some(),
        "label":if current.is_some() {"IB_BAO 即時報價"} else {"IB_BAO 過期報價（無新鮮資料可用）"}});
    if current.is_none() {
        price["fallback_reason"] =
            json!("no valid underlying price with confirmed freshness for this symbol");
    }
    let mut options = Vec::new();
    for row in rows.iter().filter(|r| fresh(r)) {
        let (Some(bid), Some(ask)) = (number(&row["bid"]), number(&row["ask"])) else {
            continue;
        };
        if bid <= 0.0
            || ask < bid
            || (number(&row["delta"]).is_none() && !number(&row["iv"]).is_some_and(|x| x > 0.0))
        {
            continue;
        }
        let side = match row["right"].as_str() {
            Some("C") => "call",
            Some("P") => "put",
            _ => continue,
        };
        options.push(
            json!({"expiration":row["expiry"], "strike":row["strike"], "type":side,
            "bid":bid,"ask":ask,"mid":rounded(number(&row["mid_price"]).unwrap_or((bid+ask)/2.0),6),
            "iv":row["iv"],"volume":number(&row["volume"]).unwrap_or_default() as i64,
            "open_interest":number(&row["open_interest"]).unwrap_or_default() as i64,
            "greeks":{"delta":row["delta"]}}),
        );
    }
    Ok(
        json!({"symbol":symbol,"market":"US_EQUITY","underlying_price":reference["underlying_price"],
       "timestamp":reference["timestamp"],"options":options,"source_metadata":{
       "provider":"IB_BAO (Interactive Brokers, live)","analysis_price":price}}),
    )
}
