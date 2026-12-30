//! Native LETF model, point-in-time history loader and API projections.
//! A missing result signals that a live acquisition is needed or the route is unknown.
#![recursion_limit = "512"]
use serde_json::{Value as V, json};
use std::{
    collections::{BTreeMap, BTreeSet, HashMap},
    path::Path,
    sync::LazyLock,
};
type Query = HashMap<String, String>;
type Result<T> = std::result::Result<T, String>;
type Num = Option<f64>;
const VERSION: &str = "us-letf-leverage/3.0";
const BASE: &str = "/api/v1/leverage/";
const LIQ: [(&str, &str); 4] = [
    ("closing_auction_notional_usd", "closing_auction_volume"),
    ("last_30m_notional_usd", "last_30_minutes_turnover"),
    ("last_60m_notional_usd", "last_60_minutes_turnover"),
    ("adv20_notional_usd", "20_session_ADV_fallback"),
];
static AGENT: LazyLock<V> =
    LazyLock::new(|| serde_json::from_str(include_str!("../assets/agent.json")).unwrap());
static OPENAPI: LazyLock<V> =
    LazyLock::new(|| serde_json::from_str(include_str!("../assets/openapi.json")).unwrap());
static DEFAULTS: LazyLock<V> =
    LazyLock::new(|| serde_json::from_str(include_str!("../assets/defaults.json")).unwrap());
static REPORT: LazyLock<V> =
    LazyLock::new(|| serde_json::from_str(include_str!("../assets/report.json")).unwrap());
fn s(v: &V) -> &str {
    v.as_str().unwrap_or_default()
}

fn a(v: &V) -> &[V] {
    v.as_array().map(Vec::as_slice).unwrap_or_default()
}

fn n(v: &V) -> Num {
    v.as_f64()
        .or_else(|| v.as_str()?.replace(',', "").trim().parse().ok())
        .filter(|x| x.is_finite())
}

fn f(v: &V) -> f64 {
    v.as_f64().expect("validated numeric field")
}

fn truth(v: &V) -> bool {
    match v {
        V::Null => false,
        V::Bool(b) => *b,
        V::Array(x) => !x.is_empty(),
        V::Object(x) => !x.is_empty(),
        V::String(x) => !x.is_empty(),
        V::Number(_) => f(v) != 0.,
    }
}

fn pick<'a>(v: &'a V, keys: &str) -> &'a V {
    keys.split_whitespace()
        .map(|k| &v[k])
        .find(|x| truth(x))
        .unwrap_or(&V::Null)
}

fn fields(v: &V, keys: &str) -> V {
    keys.split_whitespace()
        .map(|k| (k.to_owned(), v[k].clone()))
        .collect()
}

fn put(v: &mut V, extra: V) {
    if let V::Object(m) = extra {
        v.as_object_mut().unwrap().extend(m)
    }
}

fn status(b: bool) -> &'static str {
    if b { "AVAILABLE" } else { "UNAVAILABLE" }
}

fn sum(xs: impl Iterator<Item = f64>) -> f64 {
    xs.fold(0., |x, y| x + y)
}

fn total(xs: impl Iterator<Item = Num>) -> Num {
    let mut xs = xs.flatten();
    let first = xs.next()?;
    Some(xs.fold(0. + first, |x, y| x + y))
}

/// Resolve a full v1 path. This does not access storage for the static documents.
/// The caller owns response caching and any fallback that requires network I/O.
pub fn handle(root: &Path, path: &str, query: &Query) -> Result<Option<V>> {
    let Some(route) = path.strip_prefix(BASE) else {
        return Ok(None);
    };
    if OPENAPI["paths"].get(path).is_none() {
        return Ok(None);
    }
    responses::validate(route, query)?;
    if route.starts_with("agent.") || route == "openapi.json" {
        return project(path, query, &V::Null);
    }
    let Some(dataset) = load_leverage_dataset(root, query.get("as_of").map(String::as_str))? else {
        return Ok(None);
    };
    project(path, query, &dataset)
}

mod responses;
pub use responses::{leveraged_etf_view, project};
mod history;
mod live;
pub use live::{collect_live, load_for_research, load_live};
mod records;
mod replay;
mod report;
mod session;
pub use history::{load_leverage_dataset, load_leverage_history};
pub use replay::{detect_episode, percentile};
pub use report::{calculate_dataset, dataset_from_history, dataset_from_rows};
pub mod market_context;
mod state;

/// Published formulae and their assumptions, independently owned by the caller.
pub fn methodology() -> V {
    AGENT["methodology"].clone()
}
