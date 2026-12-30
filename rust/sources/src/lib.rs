//! Public acquisition for the dashboard and structure APIs. The host owns caching.
#![recursion_limit = "512"]
#![forbid(unsafe_code)]
use chrono::{DateTime, Datelike, Utc};
use monitor_structure::sources;
use serde_json::{Value as V, json};
use std::{collections::HashMap, path::Path};
type Result<T> = std::result::Result<T, String>;
type Query = HashMap<String, String>;
type Fetch<'a> = dyn Fn(Endpoint) -> Result<Vec<u8>> + Sync + 'a;
const SERIES: &str = "/api/options/leverage-series";
const STRUCTURE: &str = "/api/market-structure/summary";
const POSITION: &str = "/api/options/positioning";
const US: &str = "US_EQUITY";
const KR: &str = "KR_EQUITY";
fn s(v: &V) -> &str {
    v.as_str().unwrap_or_default()
}
fn a(v: &V) -> &[V] {
    v.as_array().map(Vec::as_slice).unwrap_or_default()
}
fn put(v: &mut V, extra: V) {
    if let V::Object(m) = extra {
        v.as_object_mut().unwrap().extend(m)
    }
}
mod archive;
mod calendar;
mod finra;
mod korea;
mod transport;
mod us;
use std::collections::BTreeMap;
use transport::Endpoint;

// Run a bounded batch and consume results in stable provider order.
fn batch<T: Send>(
    jobs: &[Endpoint],
    work: impl Fn(Endpoint) -> Result<T> + Sync,
) -> Vec<(Endpoint, Result<T>)> {
    let pending = std::sync::Mutex::new(jobs.iter().copied().enumerate());
    std::thread::scope(|scope| {
        let mut all = Vec::new();
        let workers: Vec<_> = (0..jobs.len().min(5))
            .map(|_| {
                scope.spawn(|| {
                    let mut results = vec![];
                    loop {
                        let Some((i, endpoint)) = pending.lock().unwrap().next() else {
                            break;
                        };
                        results.push((i, (endpoint, work(endpoint))));
                    }
                    results
                })
            })
            .collect();
        for worker in workers {
            all.extend(worker.join().unwrap())
        }
        all.sort_by_key(|x| x.0);
        all.into_iter().map(|(_, r)| r).collect()
    })
}

type Reports = Vec<(String, Vec<V>)>;
struct History {
    margin: Result<Vec<V>>,
    reports: Reports,
    errors: Vec<String>,
}
fn history(year: i32, dashboard: bool, get: &Fetch) -> History {
    let mut jobs: Vec<_> = (year - 5..=year).map(Endpoint::Annual).collect();
    jobs.push(if dashboard {
        Endpoint::Workbook
    } else {
        Endpoint::FinraPage
    });
    let mut out = History {
        margin: Err("FINRA provider unavailable".into()),
        reports: vec![],
        errors: vec![],
    };

    for (job, result) in batch(&jobs, |job| {
        let raw = get(job)?;
        match job {
            Endpoint::Workbook => finra::workbook(&archive::member(&raw, true)?),
            Endpoint::FinraPage => finra::html(&String::from_utf8_lossy(&raw)),
            _ => {
                let csv = archive::member(&raw, false)?;
                sources::tff_contracts(String::from_utf8_lossy(&csv).as_bytes(), true)
            }
        }
    }) {
        match (job, result) {
            (Endpoint::Annual(_), Ok(rows)) => {
                let mut annual: BTreeMap<String, Vec<V>> = BTreeMap::new();
                for row in rows {
                    annual
                        .entry(s(&row["as_of"]).to_owned())
                        .or_default()
                        .push(row)
                }
                out.reports.extend(annual)
            }
            (Endpoint::Annual(y), Err(e)) => out.errors.push(format!("{y}: {e}")),
            (_, result) => out.margin = result,
        }
    }
    out.reports.sort_by(|a, b| a.0.cmp(&b.0));
    out
}
fn record(input: &mut V, key: &str, result: Result<Vec<V>>) {
    match result {
        Ok(rows) => input[key] = V::Array(rows),
        Err(e) => input["errors"][key] = json!(e),
    }
}
fn structure(root: &Path, get: &Fetch) -> V {
    let history = history(Utc::now().year(), false, get);
    let mut input = json!({});
    let margin = history.margin.and_then(|rows| sources::finra(&rows, None));
    record(&mut input, "us_margin", margin);
    // Structure deduplicates overlapping annual observations by report date.
    // The dashboard preserves every annual aggregate in chronological order.
    let contracts: Vec<_> = history
        .reports
        .into_iter()
        .collect::<BTreeMap<_, _>>()
        .into_values()
        .flatten()
        .collect();
    let cftc = if contracts.is_empty() {
        Err("CFTC historical providers all failed".into())
    } else {
        calendar::load(root)
            .and_then(|cal| sources::cftc(&contracts, s(&cal["semiweekly_start"]), true))
    };
    record(&mut input, "us_cftc_equity_futures", cftc);
    if let Ok(raw) = std::fs::read(root.join("runtime/mechanical_flow_last_success.json"))
        && let Ok(snapshot) = serde_json::from_slice::<V>(&raw)
        && snapshot["cta"].as_object().is_some_and(|m| !m.is_empty())
    {
        input["mechanical_snapshot"] = snapshot
    }
    input
}
pub fn positioning_cli(root: &Path, query: &Query, csv: Vec<V>) -> Result<Option<V>> {
    positioning(root, query, &transport::fetch, csv)
}

fn positioning(root: &Path, query: &Query, get: &Fetch, csv: Vec<V>) -> Result<Option<V>> {
    let mut input = json!({"csv_observations": csv});
    if let Some(value) = monitor_structure::handle_with_sources(root, POSITION, query, &input)? {
        return Ok(Some(value));
    }
    let config: V = serde_json::from_slice(
        &std::fs::read(root.join("config/positioning_params.json")).map_err(|e| e.to_string())?,
    )
    .map_err(|e| e.to_string())?;
    let profile = a(&config["market_profiles"][query["market"].to_uppercase()]);
    let mut jobs = vec![];
    for (key, job) in [
        ("cftc_tff", Endpoint::Current),
        ("finra_margin", Endpoint::FinraPage),
        ("kimpremium_public_api", Endpoint::Summary),
    ] {
        if profile.iter().any(|v| v == key) {
            jobs.push(job)
        }
    }
    for (job, result) in batch(&jobs, |job| match job {
        Endpoint::Current => {
            let raw = get(job)?;
            let rows = sources::tff_contracts(&raw[..], false)?;
            let cal = calendar::load(root)?;
            sources::cftc(&rows, s(&cal["semiweekly_start"]), false)
        }
        Endpoint::FinraPage => finra::html(&String::from_utf8_lossy(&get(job)?)),
        _ => korea::observations(get),
    }) {
        match job {
            Endpoint::Current => record(&mut input, "cftc_tff", result),
            Endpoint::FinraPage if result.is_ok() => record(&mut input, "finra_rows", result),
            Endpoint::FinraPage => record(&mut input, "finra_margin", result),
            _ => record(&mut input, "kimpremium_public_api", result),
        }
    }
    monitor_structure::handle_with_sources(root, POSITION, query, &input)
}
/// Dispatch public requests. The host handles disabled fetches and cache policy.
pub fn handle(root: &Path, path: &str, query: &Query) -> Result<Option<V>> {
    dispatch(root, path, query, &transport::fetch)
}
fn dispatch(root: &Path, path: &str, query: &Query, get: &Fetch) -> Result<Option<V>> {
    if matches!(
        query.get("fetch").map(|v| v.to_lowercase()).as_deref(),
        Some("0" | "false" | "no")
    ) {
        return Ok(None);
    }
    let market = query
        .get("market")
        .map(String::as_str)
        .unwrap_or(if path == SERIES { KR } else { US })
        .to_uppercase();
    match (path, market.as_str()) {
        (SERIES, US) => {
            let symbol = query
                .get("symbol")
                .map(String::as_str)
                .unwrap_or("SPX")
                .to_uppercase();
            let data = history(Utc::now().year(), true, get);
            us::dashboard(root, &symbol, data, Utc::now()).map(Some)
        }
        (SERIES, KR) => Ok(Some(korea::dashboard(get, Utc::now()))),
        (SERIES, _) => Ok(Some(json!({
            "schema_version": "leverage-dashboard/1.0",
            "market": market,
            "status": "not_applicable",
            "reason": "此市場尚未建立可重現的槓桿歷史圖表資料。"
        }))),
        (STRUCTURE, _) => {
            let inputs = match market.as_str() {
                US => structure(root, get),
                KR => json!({"kimpremium":korea::dashboard(get,Utc::now())}),
                _ => return monitor_structure::handle(root, path, query),
            };
            monitor_structure::handle_with_sources(root, path, query, &inputs)
        }
        (POSITION, _) => positioning(root, query, get, Vec::new()),
        _ => Ok(None),
    }
}

#[cfg(test)]
mod tests;
