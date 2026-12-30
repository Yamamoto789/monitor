//! Lead time between observed options transitions and subsequent price transitions.
use crate::{
    Result,
    calendar::stamp,
    py::{first, rows, text},
};
use chrono::{Datelike, NaiveDate};
use serde_json::{Value, json};

fn transition(row: &Value, kind: &str) -> Option<String> {
    let explicit = first(&[
        &row[format!("{kind}_transition_date")],
        &row[format!("{kind}_signal_date")],
    ]);
    if let Some(day) = explicit.as_str() {
        return Some(day.chars().take(10).collect());
    }
    if row[format!("{kind}_transition")] != true {
        return None;
    }
    let at = first(&[&row["episode_as_of"], &row["as_of"]]);
    stamp(at.as_str()?, None)
        .ok()
        .map(|t| t.to_utc().date_naive().to_string())
}

pub fn lead_days(input: &Value, as_of: &Value) -> Result<Value> {
    let cutoff = stamp(text(as_of, ""), None)?;
    let mut records: Vec<_> = rows(input)
        .iter()
        .filter(|r| {
            let known = first(&[
                &r["available_at"],
                &r["fetched_at"],
                &r["episode_as_of"],
                &r["as_of"],
            ]);
            stamp(text(&known, ""), None).is_ok_and(|t| t <= cutoff)
        })
        .collect();
    records.sort_by_key(|r| text(&first(&[&r["episode_as_of"], &r["as_of"]]), "").to_owned());
    let prices: Vec<_> = records
        .iter()
        .filter_map(|r| transition(r, "price"))
        .collect();
    let mut matches = Vec::new();
    for option in records.iter().filter_map(|r| transition(r, "options")) {
        let Some(price) = prices.iter().filter(|p| **p >= option).min() else {
            continue;
        };
        let parse = |s: &str| NaiveDate::parse_from_str(s, "%Y-%m-%d").map_err(|e| e.to_string());
        let start = parse(&option)?;
        let end = parse(price)?;
        let span = (end - start).num_days();
        let extra = span % 7;
        let days = span / 7 * 5
            + (1..=extra)
                .filter(|n| (start.weekday().num_days_from_monday() as i64 + n) % 7 < 5)
                .count() as i64;
        matches
            .push(json!({"options_signal_date":option,"price_signal_date":price,"lead_days":days}));
    }
    Ok(
        json!({"value":matches.last().map(|r|&r["lead_days"]),"status":if matches.is_empty(){"INSUFFICIENT_HISTORY"}else{"AVAILABLE"},
        "reason":matches.is_empty().then_some("A persisted PIT options transition and later price transition are required."),
        "match_count":matches.len(),"observation_count":records.len(),"matches":matches,"cutoff":as_of,
        "method":"TRADING_DAYS_OPTIONS_TRANSITION_TO_LATER_PRICE_TRANSITION"}),
    )
}
