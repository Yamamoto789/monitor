//! Native market structure and positioning. The host owns public acquisition and caching.
#![recursion_limit = "512"]
use chrono::{DateTime, NaiveDate, Utc};
use serde_json::{Value as V, json};
use std::{collections::HashMap, path::Path};

mod configured;
mod math;
mod positioning;
mod public;
pub mod sources;
mod summary;
pub use positioning::build_positioning_context;
pub use summary::build_market_structure;

type Query = HashMap<String, String>;
type Result<T> = std::result::Result<T, String>;
type Num = Option<f64>;
const PREFIX: &str = "/api/market-structure/";
const POSITIONING: &str = "/api/options/positioning";
const US: &str = "US_EQUITY";
const KR: &str = "KR_EQUITY";
fn s(v: &V) -> &str {
    v.as_str().unwrap_or_default()
}

fn a(v: &V) -> &[V] {
    v.as_array().map(Vec::as_slice).unwrap_or_default()
}

fn default_str<'a>(v: &'a V, default: &'a str) -> &'a str {
    v.as_str().filter(|t| !t.is_empty()).unwrap_or(default)
}

fn n(v: &V) -> Num {
    v.as_f64()
        .or_else(|| v.as_str()?.trim().parse().ok())
        .filter(|x| x.is_finite())
}

fn put(v: &mut V, extra: V) {
    if let V::Object(m) = extra {
        v.as_object_mut().expect("internal object").extend(m)
    }
}

fn read_config(root: &Path, name: &str) -> Result<V> {
    let path = root.join("config").join(name);
    let data = std::fs::read(&path).map_err(|e| io_error(&path, e))?;
    serde_json::from_slice(&data).map_err(|e| e.to_string())
}

fn io_error(path: &Path, e: std::io::Error) -> String {
    match e.raw_os_error() {
        Some(code) => format!(
            "[Errno {code}] {}: '{}'",
            e.to_string().split(" (os error").next().unwrap_or_default(),
            path.display()
        ),
        None => e.to_string(),
    }
}

fn available(c: &V) -> bool {
    matches!(s(&c["status"]), "live" | "delayed" | "proxy" | "stale")
}

fn parse_day(text: &str) -> Option<NaiveDate> {
    let t = text.trim();
    if !t.is_ascii() || (t.split('-').next()?.len() != 4 && t.len() != 8) {
        return None;
    }
    match t.matches('-').count() {
        1 => NaiveDate::parse_from_str(&format!("{t}-01"), "%Y-%m-%d")
            .ok()?
            .checked_add_months(chrono::Months::new(1))?
            .pred_opt(),
        2 => NaiveDate::parse_from_str(t, "%Y-%m-%d").ok(),
        0 => NaiveDate::parse_from_str(t, "%Y%m%d").ok(),
        _ => None,
    }
    .filter(|d| d.to_string().starts_with(&t[..4]) && !t.starts_with("0000"))
}

fn threshold(freq: &str) -> Option<i64> {
    Some(match freq.to_ascii_lowercase().as_str() {
        "daily" => 5,
        "weekly" | "semiweekly" => 14,
        "monthly" => 75,
        "quarterly" => 140,
        "annual" => 550,
        _ => return None,
    })
}

fn fetch_public(query: &Query) -> bool {
    !matches!(
        query.get("fetch").map(|x| x.to_lowercase()).as_deref(),
        Some("0" | "false" | "no")
    )
}
enum Route<'a> {
    Summary,
    Channels,
    Channel(&'a str),
    Narrative,
    Health,
    Group(&'static str, &'static [&'static str]),
}

fn resolve(path: &str) -> Option<Route<'_>> {
    use Route::*;
    let route = path.strip_prefix(PREFIX)?;
    Some(match route {
        "summary" => Summary,
        "channels" => Channels,
        "narrative" => Narrative,
        "data-health" => Health,
        _ if route.starts_with("channel/") => Channel(route.rsplit('/').next()?),
        "us/leverage" => Group(
            US,
            &[
                "us_margin",
                "us_cftc_equity_futures",
                "us_leveraged_etfs",
                "us_occ_retail_options",
                "us_cta",
                "us_risk_parity",
                "us_balanced_funds",
                "us_fund_flows",
                "us_short_interest",
                "us_long_term_ledger",
            ],
        ),
        "us/cftc" => Group(US, &["us_cftc_equity_futures"]),
        "us/margin" => Group(US, &["us_margin"]),
        "us/leveraged-etfs" => Group(US, &["us_leveraged_etfs"]),
        "us/cta" => Group(US, &["us_cta"]),
        "us/risk-parity" => Group(US, &["us_risk_parity"]),
        "us/balanced-funds" => Group(US, &["us_balanced_funds"]),
        "us/flows" => Group(US, &["us_fund_flows", "us_long_term_ledger"]),
        "kr/leverage" => Group(KR, &["kr_margin", "kr_capacity"]),
        "kr/leveraged-etfs" => Group(KR, &["kr_leveraged_etfs"]),
        "kr/stress-events" => Group(KR, &["kr_stress_events"]),
        "kr/foreign-flows" => Group(KR, &["kr_foreign_flows"]),
        "kr/cross-checks" => Group(
            KR,
            &[
                "kr_single_stock_futures",
                "kr_vkospi_vix",
                "kr_hf_public_proxy",
                "kr_breadth",
                "kr_fundamentals",
            ],
        ),
        _ => return None,
    })
}

/// Dispatch an API path. None means the route or its public acquisition belongs to the host.
pub fn handle(root: &Path, path: &str, query: &Query) -> Result<Option<V>> {
    handle_with_sources(root, path, query, &V::Null)
}

/// Dispatch with trusted provider results. Never populate inputs from HTTP query parameters.
pub fn handle_with_sources(
    root: &Path,
    path: &str,
    query: &Query,
    inputs: &V,
) -> Result<Option<V>> {
    if path == POSITIONING {
        return positioning::handle(root, query, inputs);
    }
    let Some(route) = resolve(path) else {
        return Ok(None);
    };
    if matches!(route, Route::Channel("")) {
        return Err("missing channel_id".into());
    }
    let market = match route {
        Route::Group(m, _) => m.into(),
        _ => query
            .get("market")
            .map(|x| x.to_uppercase())
            .unwrap_or_else(|| US.into()),
    };
    let symbol = query.get("symbol").map(String::as_str).unwrap_or_default();
    let keys: &[&str] = match market.as_str() {
        US => &["us_margin", "us_cftc_equity_futures"],
        KR => &["kimpremium"],
        _ => return Err("market-structure currently supports US_EQUITY and KR_EQUITY".into()),
    };
    let providers = if fetch_public(query) {
        if keys.iter().any(|&k| {
            let provided = if k == "kimpremium" {
                inputs[k].is_object()
            } else {
                inputs[k].is_array()
            };
            !provided && !inputs["errors"][k].is_string()
        }) {
            return Ok(None);
        }
        Some(inputs)
    } else {
        None
    };
    let payload = build_market_structure(root, &market, symbol, providers, Utc::now())?;
    if matches!(route, Route::Summary) {
        Ok(Some(payload))
    } else {
        project(path, query, &payload)
    }
}

/// Project an existing canonical summary. A market-specific view requires that market's snapshot.
pub fn project(path: &str, _query: &Query, payload: &V) -> Result<Option<V>> {
    use Route::*;
    let Some(route) = resolve(path) else {
        return Ok(None);
    };
    if matches!(route, Channel("")) {
        return Err("missing channel_id".into());
    }
    let channels = payload["data"]["channels"]
        .as_array()
        .ok_or("invalid market-structure summary")?;
    let scope = json!({"market":payload["market"],"symbol":payload["symbol"]});
    let mut view = json!({
        "status": payload["status"],
        "source": payload["source"],
        "as_of": payload["as_of"],
        "warnings": payload["warnings"],
        "limitations": payload["limitations"],
        "errors": payload.get("errors").cloned().unwrap_or_else(||json!([])),
        "metadata": payload["metadata"]
    });
    match route {
        Summary => return Ok(Some(payload.clone())),
        Channels => view["data"] = json!(channels),
        Narrative => view["data"] = payload["narrative"].clone(),
        Health => {
            view["data"] = view["metadata"].take();
            view["metadata"] = scope;
        }
        Channel(id) => {
            let c = channels
                .iter()
                .find(|c| c["channel_id"] == id)
                .ok_or_else(|| format!("unknown channel_id: {id}"))?;
            put(
                &mut view,
                json!({
                    "data": c,
                    "status": c["status"],
                    "metadata": scope,
                    "source": c["source_name"],
                    "as_of": c["as_of"],
                    "warnings": c["coverage_notes"],
                    "limitations": c["limitations"]
                }),
            );
        }
        Group(market, ids) => {
            if payload["market"] != market {
                return Ok(None);
            }
            let selected: Vec<_> = channels
                .iter()
                .filter(|c| ids.contains(&s(&c["channel_id"])))
                .collect();
            let mut names = vec![];
            for c in &selected {
                if available(c) && !names.contains(&&c["source_name"]) {
                    names.push(&c["source_name"]);
                }
            }
            let limits: Vec<_> = selected.iter().flat_map(|c| a(&c["limitations"])).collect();
            put(
                &mut view,
                json!({"data":selected,"source":names,"limitations":limits}),
            );
        }
    }
    Ok(Some(view))
}
