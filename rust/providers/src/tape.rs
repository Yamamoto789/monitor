//! Optional Theta Terminal v3 trade and prior-NBBO enrichment.
use super::{Result, Value, json};
use chrono::{NaiveDate, Utc};
use chrono_tz::America::New_York;
use sha2::{Digest, Sha256};
use std::{collections::BTreeMap, env, fs::File, io::Read, path::PathBuf, process::Command};
mod records;

const ENDPOINT: &str = "/v3/option/history/trade_quote";
const LIMIT: u64 = 64 * 1024 * 1024;

fn setting(name: &str, default: &str) -> String {
    env::var(format!("THETADATA_{name}")).unwrap_or_else(|_| default.into())
}

fn cache_key(params: &Value, endpoint: &str) -> String {
    let mut fields: BTreeMap<_, _> = params
        .as_object()
        .unwrap()
        .iter()
        .map(|(k, v)| (k.as_str(), v.clone()))
        .collect();
    fields.insert("provider", json!("thetadata"));
    fields.insert("endpoint", json!(endpoint));
    format!("{:x}", Sha256::digest(serde_json::to_vec(&fields).unwrap()))
}

fn fetch(symbol: &str, date: &str) -> Result<Vec<Value>> {
    let session: NaiveDate = date.parse().map_err(|_| "invalid ThetaData session date")?;
    let endpoint = setting("TRADE_QUOTE_PATH", ENDPOINT);
    let base = setting("BASE_URL", "http://127.0.0.1:25503");
    if !endpoint.starts_with('/')
        || endpoint.contains(['?', '#'])
        || base.contains(['@', '?', '#'])
        || !base.starts_with("http://") && !base.starts_with("https://")
    {
        return Err("invalid ThetaData endpoint configuration".into());
    }
    let timeout = setting("TIMEOUT_SECONDS", "30")
        .parse::<f64>()
        .ok()
        .filter(|v| v.is_finite() && *v > 0.)
        .ok_or("invalid ThetaData timeout")?;
    let exclusive = !matches!(
        setting("EXCLUSIVE_QUOTE_MATCH", "true")
            .to_ascii_lowercase()
            .as_str(),
        "false" | "no" | "0"
    );
    let mut params = json!({"symbol":symbol.to_ascii_uppercase(),"expiration":"*","strike":"*","right":"both",
        "exclusive":exclusive.to_string(),"format":"json","date":session.format("%Y%m%d").to_string()});
    for key in ["max_dte", "strike_range", "start_time", "end_time"] {
        if let Some(s) = env::var(format!("THETADATA_{}", key.to_ascii_uppercase()))
            .ok()
            .filter(|v| !v.is_empty())
        {
            let n = s
                .parse::<i64>()
                .map_err(|_| "invalid ThetaData query setting")?;
            if key == "strike_range" && n < 0 {
                return Err("invalid ThetaData strike range".into());
            }
            params[key] = json!(n);
        }
    }
    let cache = env::var_os("THETADATA_CACHE_DIRECTORY")
        .filter(|s| !s.is_empty() && session < Utc::now().with_timezone(&New_York).date_naive())
        .map(|p| PathBuf::from(p).join(format!("{}.json", cache_key(&params, &endpoint))));
    let refresh = matches!(
        setting("REFRESH_COMPLETED_SESSIONS", "false")
            .to_ascii_lowercase()
            .as_str(),
        "1" | "true" | "yes"
    );
    if let Some(path) = &cache
        && !refresh
        && path.is_file()
    {
        let mut bytes = Vec::new();
        File::open(path)
            .and_then(|f| f.take(LIMIT + 1).read_to_end(&mut bytes))
            .map_err(|_| "cannot read ThetaData cache")?;
        if bytes.len() as u64 > LIMIT {
            return Err("ThetaData cache too large".into());
        }
        let raw = serde_json::from_slice(&bytes).map_err(|_| "invalid ThetaData cache")?;
        return records::convert(&raw);
    }
    let mut cmd = Command::new("curl");
    cmd.args([
        "-q",
        "--proto",
        "=http,https",
        "--globoff",
        "--noproxy",
        "*",
        "--silent",
        "--fail",
        "--get",
        "--connect-timeout",
        "5",
        "--max-time",
        &timeout.to_string(),
        "-H",
        "Accept: application/json",
    ]);
    for (key, value) in params.as_object().unwrap() {
        let text = value
            .as_str()
            .map(str::to_owned)
            .unwrap_or_else(|| value.to_string());
        cmd.args(["--data-urlencode", &format!("{key}={text}")]);
    }
    cmd.args([
        "--url",
        &format!("{}{endpoint}", base.trim_end_matches('/')),
    ]);
    let bytes =
        super::transport::bounded(&mut cmd, LIMIT, "Theta Terminal trade quote request failed")?;
    let payload: Value =
        serde_json::from_slice(&bytes).map_err(|_| "invalid ThetaData JSON response")?;
    let mut request = params;
    request["root"] = json!(symbol.to_ascii_uppercase());
    request["endpoint"] = json!(endpoint);
    request["exclusive_quote_match"] = json!(exclusive);
    let raw = json!({"payload":payload,"request":request,"fetched_at":Utc::now().to_rfc3339_opts(chrono::SecondsFormat::Micros,true),
                   "provider":"thetadata","provider_api_version":"v3","cache_status":"MISS"});
    let trades = records::convert(&raw)?;
    if let Some(path) = cache {
        monitor_collector::files::atomic(&path, &raw)
            .map_err(|_| "cannot write ThetaData cache")?;
    }
    Ok(trades)
}

/// Attach an optional trade tape to a normalized chain. A failed tape request
/// leaves the chain available, with an explicit role status and warning.
pub fn attach_trades(chain: &mut Value, provider: &str) -> Result<()> {
    attach_with(chain, provider, fetch)
}

fn attach_with(
    chain: &mut Value,
    provider: &str,
    fetch: impl FnOnce(&str, &str) -> Result<Vec<Value>>,
) -> Result<()> {
    if provider.is_empty() {
        return Ok(());
    }
    if !provider.trim().eq_ignore_ascii_case("thetadata") {
        return Err(format!("未支援的 trade provider: {provider}"));
    }
    let mut status = "UNAVAILABLE";
    let (mode, warning) = if chain["market"] != "US_EQUITY" {
        (
            "MARKET_UNSUPPORTED",
            Some(
                "trade provider thetadata only supports US equity options in this integration"
                    .into(),
            ),
        )
    } else {
        let date = chain["context"]["source_metadata"]["source_timestamp_raw"]
            .as_str()
            .filter(|s| !s.is_empty())
            .or_else(|| chain["timestamp"].as_str())
            .and_then(|s| s.get(..10))
            .unwrap_or("");
        match fetch(chain["symbol"].as_str().unwrap_or(""), date) {
            Ok(trades) => {
                chain["trades"] = Value::Array(trades);
                status = "AVAILABLE";
                ("TRADE_PLUS_PRIOR_NBBO", None)
            }
            Err(err) => {
                chain["trades"] = json!([]);
                (
                    "PROVIDER_ERROR",
                    Some(format!("ThetaData trade tape unavailable: {err}")),
                )
            }
        }
    };
    chain["provider_roles"]["trades"] = json!({"provider":"thetadata","status":status,"mode":mode});
    if let Some(message) = warning {
        let warnings = &mut chain["context"]["source_metadata"]["enrichment_warnings"];
        if warnings.is_null() {
            *warnings = json!([]);
        }
        warnings
            .as_array_mut()
            .ok_or("Invalid enrichment warnings")?
            .push(json!(message));
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn grouped_trade_matches_legacy_classifier_contract() {
        let fixture: Value =
            serde_json::from_str(include_str!("../tests/fixtures/theta_trade.json")).unwrap();
        assert_eq!(
            json!(records::convert(&fixture["raw"]).unwrap()),
            fixture["expected"]
        );
    }

    #[test]
    fn handles_legacy_columns_epoch_and_exchange_clock() {
        let row = json!({"request":{"date":"20260105"},"payload":{
            "header":{"format":["symbol","expiration","strike","right","price","size","ms_of_day"]},
            "response":[["TEST","20260205",98.5,"P",1.12,2,34200000]]}});
        let data = records::convert(&row).unwrap();
        assert_eq!(data[0]["trade_timestamp_utc"], "2026-01-05T14:30:00Z");
        assert_eq!(data[0]["quote_age_ms"], 0);
        let flat = json!({"payload":[{"strike":100,"right":"call","trade_price":2,"trade_size":3,
             "trade_time":1782914400123_i64,"quote_time":"2026-07-01T13:59:59.123Z","condition":"ISO"}]});
        let trade = records::convert(&flat).unwrap();
        assert_eq!(trade[0]["timestamp"], 1782914400123_i64);
        assert_eq!(trade[0]["conditions"], json!(["ISO"]));
        assert_eq!(trade[0]["quote_age_ms"], 1000);
    }

    #[test]
    fn completed_session_cache_key_is_compatible() {
        let params = json!({"symbol":"TEST","expiration":"*","strike":"*","right":"both","exclusive":"true","format":"json","date":"20260701"});
        assert_eq!(
            cache_key(&params, ENDPOINT),
            "e9fae2d81b9166ae13ed7e6177560a137bd58592b85a7eff494e38d81601a185"
        );
    }

    #[test]
    fn enrichment_sets_role_and_keeps_chain_on_failure() {
        let mut chain = json!({"market":"US_EQUITY","symbol":"TEST","timestamp":"2026-07-02T00:40:00Z",
            "context":{"source_metadata":{"source_timestamp_raw":"2026-07-01 20:40:00"}}});
        attach_with(&mut chain, "THETADATA", |symbol, date| {
            assert_eq!((symbol, date), ("TEST", "2026-07-01"));
            Ok(vec![json!({"price":2})])
        })
        .unwrap();
        assert_eq!(chain["trades"], json!([{"price":2}]));
        assert_eq!(chain["provider_roles"]["trades"]["status"], "AVAILABLE");
        attach_with(&mut chain, "thetadata", |_, _| Err("unavailable".into())).unwrap();
        assert_eq!(chain["trades"], json!([]));
        assert_eq!(chain["provider_roles"]["trades"]["mode"], "PROVIDER_ERROR");
        chain["market"] = json!("HK_EQUITY");
        attach_with(&mut chain, "thetadata", |_, _| {
            panic!("unsupported market called upstream")
        })
        .unwrap();
        assert_eq!(
            chain["provider_roles"]["trades"]["mode"],
            "MARKET_UNSUPPORTED"
        );
        assert_eq!(
            chain["context"]["source_metadata"]["enrichment_warnings"]
                .as_array()
                .unwrap()
                .len(),
            2
        );
        assert!(attach_trades(&mut chain, "other").is_err());
    }
}
