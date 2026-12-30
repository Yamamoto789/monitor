//! Require 21 consecutive SPY closes. The first close is the session after
//! capture. The models crate computes all outcomes and checks receipt times.
use crate::{archive::model, calendar::Day};
use anyhow::Result;
use serde_json::{Value, json};
use std::collections::{BTreeMap, BTreeSet};

pub fn evaluate(
    sessions: &[Day],
    signals: &[(Day, f64, Value)],
    prices: &[Value],
) -> Result<Value> {
    let bars: BTreeMap<_, _> = prices
        .iter()
        .filter(|r| r["symbol"] == "SPY")
        .filter_map(|r| Some((r["date"].as_str()?.parse::<Day>().ok()?, r)))
        .filter(|(day, _)| sessions.binary_search(day).is_ok())
        .collect();
    let eligible: BTreeSet<_> = sessions
        .windows(21)
        .filter(|w| w.iter().all(|d| bars.contains_key(d)))
        .map(|w| w[0])
        .collect();
    let rows: Vec<_> = signals
        .iter()
        .filter(|(day, _, _)| eligible.contains(day))
        .map(|(day, score, receipt)| json!({"date":day,"score":score,"available_at":receipt}))
        .collect();
    let mut report = model(
        json!({"op":"backtest","model_rows":rows,"price_bars":bars.values().collect::<Vec<_>>()}),
    )?;
    report["scope"] = json!("Captured scores vs SPY from next close, excluding dealer gamma");
    Ok(report)
}
