//! Hong Kong LV1 option quotes from the Futu OpenD quote socket.
//! Protocol reference: https://openapi.futunn.com/futu-api-doc/en/ftapi/protocol.html
use super::{Result, Value, config, hk_stock, json, number, rounded};
use chrono::{DateTime, Days, NaiveDate, NaiveDateTime, SecondsFormat, TimeZone, Utc};
use chrono_tz::Asia::Hong_Kong;
use std::{collections::HashSet, path::Path};
mod wire;

fn security(code: &str) -> Value {
    json!({"market":1,"code":code})
}
fn entries<'a>(v: &'a Value, key: &str) -> &'a [Value] {
    v[key].as_array().map(Vec::as_slice).unwrap_or_default()
}
fn timestamp(value: &Value, fallback: &str) -> String {
    if let Some(text) = value.as_str() {
        if let Ok(date) = DateTime::parse_from_rfc3339(text) {
            return date.to_rfc3339_opts(SecondsFormat::AutoSi, false);
        }
        if let Ok(date) =
            NaiveDateTime::parse_from_str(&text.replace('T', " "), "%Y-%m-%d %H:%M:%S%.f")
            && let Some(local) = Hong_Kong.from_local_datetime(&date).single()
        {
            return local.to_rfc3339_opts(SecondsFormat::AutoSi, false);
        }
    }
    fallback.into()
}

fn stock_code(symbol: &str) -> Result<u32> {
    if !hk_stock(symbol) {
        return Err("Invalid Futu HK symbol".into());
    }
    symbol
        .strip_prefix("HK.")
        .or_else(|| symbol.strip_suffix(".HK"))
        .unwrap_or(symbol)
        .parse()
        .map_err(|_| "Invalid Futu HK symbol".into())
}

pub(super) fn fetch(root: &Path, symbol: &str) -> Result<Value> {
    let mut client = wire::Client::connect()?;
    let now = Utc::now();
    acquire(
        root,
        symbol,
        now.with_timezone(&Hong_Kong).date_naive(),
        &now.to_rfc3339(),
        |p, v| client.call(p, v),
    )
}

pub(super) fn acquire(
    root: &Path,
    symbol: &str,
    start: NaiveDate,
    fetched: &str,
    mut request: impl FnMut(u32, Value) -> Result<Value>,
) -> Result<Value> {
    let code = stock_code(symbol)?;
    let provider_code = format!("{code:05}");
    let owner = security(&provider_code);
    let config = config(root, "data_source_params.json")?;
    let params = &config["futu"];
    let horizon = params["option_chain_horizon_days"]
        .as_u64()
        .ok_or("Invalid Futu option horizon")?;
    let window = params["option_chain_window_days"]
        .as_u64()
        .filter(|n| (1..=30).contains(n))
        .ok_or("Invalid Futu option window")?;
    let batch = params["snapshot_batch_size"]
        .as_u64()
        .filter(|n| (1..=400).contains(n))
        .ok_or("Invalid Futu snapshot batch")? as usize;
    let max_iv = number(&params["max_reasonable_iv"]).ok_or("Missing Futu IV limit")?;
    let end = start
        .checked_add_days(Days::new(horizon))
        .ok_or("Invalid Futu horizon")?;
    let mut seen = HashSet::new();
    let mut contracts = Vec::new();
    let mut cursor = start;
    loop {
        let last = cursor
            .checked_add_days(Days::new(window - 1))
            .unwrap_or(end)
            .min(end);
        let chain = request(
            wire::CHAIN,
            json!({"owner":owner,"beginTime":cursor.to_string(),"endTime":last.to_string()}),
        )?;
        for expiration in entries(&chain, "optionChain") {
            for pair in entries(expiration, "option") {
                for side in ["call", "put"] {
                    let security = &pair[side]["basic"]["security"];
                    if security["market"] == 1
                        && let Some(c) = security["code"].as_str().filter(|s| !s.is_empty())
                        && seen.insert(c.to_owned())
                    {
                        contracts.push(c.to_owned());
                    }
                }
            }
        }
        if last == end {
            break;
        }
        cursor = last.succ_opt().ok_or("Invalid Futu horizon")?;
    }
    if contracts.is_empty() {
        return Err("Futu has no available contracts for the requested HK symbol".into());
    }
    let underlying = request(wire::SNAPSHOT, json!({"securityList":[owner]}))?;
    let underlying = entries(&underlying, "snapshotList")
        .iter()
        .map(|r| &r["basic"])
        .find(|r| r["security"] == owner)
        .ok_or("Missing Futu underlying snapshot")?;
    let spot = number(&underlying["curPrice"])
        .filter(|x| *x > 0.0)
        .ok_or("Missing Futu underlying last price")?;
    let time = timestamp(&underlying["updateTime"], fetched);
    let quote_day = time.get(..10).ok_or("Invalid Futu fetch time")?;
    let mut options = Vec::new();
    let mut snapshot_count = 0;
    for codes in contracts.chunks(batch) {
        let securities: Vec<_> = codes.iter().map(|c| security(c)).collect();
        let snapshots = request(wire::SNAPSHOT, json!({"securityList":securities}))?;
        for row in entries(&snapshots, "snapshotList") {
            snapshot_count += 1;
            let basic = &row["basic"];
            let ex = &row["optionExData"];
            let Some(code) = basic["security"]["code"].as_str() else {
                continue;
            };
            if basic["security"]["market"] != 1 || ex["owner"] != owner || !seen.remove(code) {
                continue;
            }
            let side = match ex["type"].as_i64() {
                Some(1) => "call",
                Some(2) => "put",
                _ => continue,
            };
            let Some(exp) = ex["strikeTime"].as_str().and_then(|s| s.get(..10)) else {
                continue;
            };
            if NaiveDate::parse_from_str(exp, "%Y-%m-%d").is_err() || exp < quote_day {
                continue;
            }
            let (Some(strike), Some(bid), Some(ask), Some(percent)) = (
                number(&ex["strikePrice"]),
                number(&basic["bidPrice"]),
                number(&basic["askPrice"]),
                number(&ex["impliedVolatility"]),
            ) else {
                continue;
            };
            let iv = percent / 100.0;
            if strike <= 0.0 || bid <= 0.0 || ask < bid || iv <= 0.0 || iv > max_iv {
                continue;
            }
            let multiplier = [
                &ex["contractSizeFloat"],
                &ex["contractSize"],
                &ex["contractMultiplier"],
                &basic["lotSize"],
            ]
            .into_iter()
            .filter_map(number)
            .find(|x| *x > 0.0);
            let integer = |v: &Value| number(v).unwrap_or_default().max(0.0) as u64;
            options.push(json!({"provider_contract_code":format!("HK.{code}"),"expiration":exp,"strike":strike,"type":side,
                "bid":bid,"ask":ask,"mid":rounded((bid+ask)/2.0,6),"iv":iv,"iv_source":"futu_realtime_snapshot",
                "volume":integer(&basic["volume"]),"open_interest":integer(&ex["openInterest"]),"contract_multiplier":multiplier,
                "greeks":{"delta":number(&ex["delta"]),"gamma":number(&ex["gamma"]),"vega":number(&ex["vega"]),
                          "theta":number(&ex["theta"]),"rho":number(&ex["rho"])},
                "quote_timestamp":timestamp(&basic["updateTime"],&time)}));
        }
    }
    if options.is_empty() {
        return Err("Futu returned no analyzable HK option snapshots; check LV1 quote permissions, spread, expiry and IV".into());
    }
    Ok(
        json!({"symbol":format!("{code:04}.HK"),"market":"HK_EQUITY","underlying_price":spot,"timestamp":time,
        "session":{"open":number(&underlying["openPrice"]),"high":number(&underlying["highPrice"]),
                   "low":number(&underlying["lowPrice"]),"previous_close":number(&underlying["lastClosePrice"])},
        "options":options,"source_metadata":{"provider":"Futu OpenD Hong Kong LV1 snapshot","provider_symbol":format!("HK.{provider_code}"),
         "requested_symbol":symbol,"chain_contracts":contracts.len(),"snapshot_contracts":snapshot_count,"usable_contracts":options.len(),
         "quote_currency":"HKD","open_interest_freshness":"HK option OI is exchange-updated after regular trading hours",
         "analysis_price":{"value":spot,"source_field":"underlying_snapshot.last_price","kind":"live_quote","timestamp":time,
                           "is_fallback":false,"intraday_eligible":true,"label":"Futu 港股即時報價"}}}),
    )
}
