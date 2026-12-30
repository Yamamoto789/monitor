//! Native Monitor analytics. No live I/O; callers provide observations with explicit cutoffs.
mod backtest;
mod bars;
mod momentum_api;
pub use momentum_api::{momentum_contract, momentum_event, momentum_view};
mod canonical;
pub use canonical::canonical;
mod evidence;
mod gamma;
mod layers;
mod price;
mod public;
mod quality;
mod rotation;
mod scoring;
mod snapshot;
mod stats;
mod study;

use chrono::NaiveDate as Date;
use serde::Deserialize;
use serde_json::{Value as V, json};
use std::collections::BTreeMap;
use std::sync::LazyLock;

type Result<T> = std::result::Result<T, String>;
const KEYS: [&str; 7] = [
    "cta",
    "leveraged_etf_current_day",
    "liquidity",
    "momentum_unwind",
    "leadership_rotation",
    "leverage_stock",
    "forced_flow_confirmation",
];
static CONFIG: LazyLock<V> = LazyLock::new(|| {
    serde_json::from_str(include_str!("../../../config/mechanical_flow_params.json"))
        .expect("bundled model configuration")
});
static META: LazyLock<V> = LazyLock::new(|| {
    serde_json::from_str(include_str!("methodology.json")).expect("bundled methodology")
});
fn parse<'a, T: Deserialize<'a>>(v: &'a V) -> Result<T> {
    T::deserialize(v).map_err(|e| e.to_string())
}
fn number(v: &V) -> Result<f64> {
    v.as_f64()
        .filter(|v| v.is_finite())
        .ok_or_else(|| "Expected finite number".to_string())
}
fn text(v: &V) -> Result<&str> {
    v.as_str().ok_or_else(|| "Expected string".to_string())
}
fn weights() -> [f64; 7] {
    KEYS.map(|key| {
        CONFIG["composite_weights"][key]
            .as_f64()
            .expect("configured weights")
    })
}
fn date(day: &str) -> Result<Date> {
    if day.len() != 10 {
        return Err("Invalid ISO date".into());
    }
    day.parse::<Date>().map_err(|_| "Invalid ISO date".into())
}
fn field<'a>(req: &'a V, k: &str, default: &'a V) -> &'a V {
    req.get(k).filter(|v| !v.is_null()).unwrap_or(default)
}

/// One request in, one result out. Errors never return partial histories.
pub fn evaluate(req: V) -> Result<V> {
    match text(&req["op"])? {
        "cta_series" | "liquidity" | "price_deleveraging" => bars::run(&req),
        "point_in_time" | "backtest" | "leadership_backtest" | "validation" => backtest::run(&req),
        "freshness" | "leverage_layers" => layers::run(&req),
        "snapshot" => snapshot::snapshot(req),
        "symbols" => Ok(json!(symbols())),
        "cross_strategy" => evidence::cross(&req),
        "momentum_view" => momentum_view(
            text(&req["path"])?,
            req["symbol"].as_str().unwrap_or_default(),
            &req["mechanical"],
            &req["options_intelligence"],
        ),
        "momentum_event" => Ok(momentum_event(&req["contract"], &req["previous"])),
        "pressure" => public::pressure(text(&req["text"])?, date(text(&req["cutoff"])?)?),
        "seven" => public::seven(
            &req["inputs"],
            date(text(&req["cutoff"])?)?,
            parse(req.get("count").unwrap_or(&json!(126)))?,
        ),
        "cta" | "cta_scenarios" => price::cta_request(&req),
        "momentum" => price::momentum_request(&req),
        "rotation" => rotation::rotation(&req),
        "study" | "calibration" | "prospective" | "comparison" => study::run(&req),
        "native_signals" | "split_csv" | "net_study" => gamma::run(&req),
        "current" | "scenarios" | "quote_baseline" | "rebalance" => scoring::run(&req),
        _ => Err("Unknown model operation".into()),
    }
}

static UNIVERSES: LazyLock<V> = LazyLock::new(|| {
    serde_json::from_str(include_str!(
        "../../../config/mechanical_flow_universes.json"
    ))
    .expect("bundled momentum universe")
});
static ROTATION: LazyLock<V> = LazyLock::new(|| {
    serde_json::from_str(include_str!(
        "../../../config/momentum_rotation_universes.json"
    ))
    .expect("bundled rotation universe")
});
const ASSETS: [&str; 7] = ["SPY", "SPHB", "SPLV", "SOXX", "QQQ", "IWM", "VIX"];
fn array(v: &V) -> &[V] {
    v.as_array().map(Vec::as_slice).unwrap_or_default()
}
fn eligible_symbols() -> std::collections::BTreeSet<&'static str> {
    array(&ROTATION["sectors"])
        .iter()
        .flat_map(|sector| array(&sector["tickers"]))
        .chain(
            array(&ROTATION["semiconductor_classifications"])
                .iter()
                .map(|r| &r["ticker"]),
        )
        .filter_map(V::as_str)
        .collect()
}
fn stock_symbols() -> std::collections::BTreeSet<&'static str> {
    let mut tickers = eligible_symbols();
    tickers.insert(ROTATION["market_benchmark"].as_str().unwrap());
    tickers.insert("SOXX");
    tickers.extend(
        array(&ROTATION["sectors"])
            .iter()
            .filter_map(|r| r["benchmark"].as_str()),
    );
    tickers.extend(
        UNIVERSES
            .as_object()
            .unwrap()
            .values()
            .flat_map(|u| array(&u["tickers"]))
            .filter_map(V::as_str),
    );
    tickers
}
/// All mandatory prices, static research cohorts and rotation benchmarks.
pub fn symbols() -> Vec<String> {
    let mut tickers = stock_symbols();
    tickers.extend(ASSETS);
    tickers.insert("SPX");
    tickers.into_iter().map(str::to_owned).collect()
}
