//! Earnings calendar and point-in-time event pricing on supplied observations.
use crate::Result;
use crate::calendar::{Stamp, stamp};
use crate::py::{first, num, rows, text, truthy};
use chrono::{NaiveDate, Timelike};
use serde_json::{Value, json};

fn timestamp(record: &Value, keys: &[&str], fallback: Option<Stamp>) -> Option<Stamp> {
    match keys.iter().map(|key| &record[*key]).find(|v| truthy(v)) {
        Some(value) => stamp(value.as_str()?, None).ok(),
        None => fallback,
    }
}

fn published(record: &Value, cutoff: Stamp, reason: &str) -> Value {
    if truthy(record)
        && timestamp(record, &["available_at", "fetched_at"], Some(cutoff))
            .is_some_and(|t| t <= cutoff)
    {
        json!({"status":"AVAILABLE", "data":record})
    } else {
        json!({"status":"UNAVAILABLE", "reason":reason})
    }
}

fn mid(contract: &Value) -> Option<f64> {
    if let (Some(bid), Some(ask)) = (contract["bid"].as_f64(), contract["ask"].as_f64())
        && bid >= 0.0
        && ask >= bid
    {
        return Some((bid + ask) / 2.0);
    }
    contract["mark"].as_f64().filter(|p| *p >= 0.0)
}

fn date(value: &Value) -> Result<NaiveDate> {
    let value = text(value, "");
    NaiveDate::parse_from_str(value.get(..10).unwrap_or(value), "%Y-%m-%d")
        .map_err(|_| format!("Invalid isoformat string: '{value}'"))
}

pub fn compute(snapshot: &Value) -> Result<Value> {
    let event = &snapshot["earnings_event"];
    if !truthy(event) {
        return Ok(
            json!({"engine_version":"EARNINGS_V0","implementation_status":"PROVIDER_REQUIRED",
            "status":"UNAVAILABLE","reason":"earnings event provider unavailable",
            "consensus":{"status":"UNAVAILABLE"},"historical_report":{"status":"UNAVAILABLE","events":[]}}),
        );
    }
    let cutoff = stamp(text(&snapshot["as_of"], ""), None)?;
    if timestamp(event, &["available_at", "fetched_at"], None).is_some_and(|t| t > cutoff) {
        return Ok(
            json!({"engine_version":"EARNINGS_V0","implementation_status":"PROVIDER_REQUIRED",
            "status":"UNAVAILABLE","reason":"event was not available at analysis cutoff"}),
        );
    }
    let when = first(&[&event["earnings_timestamp"], &event["timestamp"]]);
    let event_date = date(&first(&[&event["event_date"], &event["date"], &when]))?;
    let (target, inclusive) = if let Some(when) = when.as_str() {
        let local = stamp(when, None)?.with_timezone(&chrono_tz::America::New_York);
        (local.date_naive(), local.hour() < 16)
    } else {
        (event_date, true)
    };
    let contracts = rows(&snapshot["contracts"]);
    let mut expiry = None;
    for contract in contracts {
        let value = &contract["expiration"];
        let candidate = date(value)?;
        if candidate > target || (inclusive && candidate == target) {
            let label = text(value, "");
            if expiry.is_none_or(|prev| label < prev) {
                expiry = Some(label);
            }
        }
    }
    let event_contracts: Vec<_> = contracts
        .iter()
        .filter(|c| c["expiration"].as_str() == expiry)
        .collect();
    let spot = num(&snapshot["spot"]).ok_or("snapshot spot required")?;
    let strike = event_contracts
        .iter()
        .filter_map(|c| num(&c["strike"]))
        .min_by(|a, b| {
            (a - spot)
                .abs()
                .total_cmp(&(b - spot).abs())
                .then_with(|| a.total_cmp(b))
        });
    let leg = |kind: &str| {
        event_contracts
            .iter()
            .find(|c| c["type"] == kind && num(&c["strike"]) == strike)
            .and_then(|c| mid(c))
    };
    let straddle = leg("call").zip(leg("put")).map(|(c, p)| c + p);
    let implied = straddle.filter(|_| spot != 0.0).map(|p| p / spot * 100.0);
    let oi: f64 = event_contracts
        .iter()
        .filter_map(|c| num(&c["open_interest"]))
        .sum();
    let consensus = &snapshot["consensus"];
    let mut selected = consensus;
    if let Some(revisions) = consensus["revisions"].as_array() {
        selected = &Value::Null;
        let mut latest = None;
        for revision in revisions {
            if let Some(t) = timestamp(revision, &["available_at", "fetched_at"], None)
                && t <= cutoff
                && latest.is_none_or(|p| t > p)
            {
                latest = Some(t);
                selected = revision;
            }
        }
    }
    let consensus = published(selected, cutoff, "consensus provider unavailable");
    let guidance = published(
        &event["guidance"],
        cutoff,
        "guidance not yet available or not supplied",
    );
    let mut history: Vec<_> = rows(&snapshot["earnings_history"])
        .iter()
        .filter(|r| timestamp(r, &["available_at", "as_of"], None).is_some_and(|t| t <= cutoff))
        .collect();
    history.sort_by_key(|r| text(&r["event_date"], ""));
    let mut moves: Vec<_> = history
        .iter()
        .filter_map(|r| r["realized_move"].as_f64().map(f64::abs))
        .collect();
    moves.sort_by(f64::total_cmp);
    Ok(
        json!({"engine_version":"EARNINGS_V0","implementation_status":"PARTIAL","status":if expiry.is_some(){"AVAILABLE"}else{"PARTIAL"},
        "event":event,"event_expiry":expiry,"event_expiry_selection":"first listed expiration on or after event date","atm_strike":strike,
        "event_straddle":{"premium_usd":straddle,"unsigned_implied_move_pct":implied,"direction":null,"definition":"ATM call mid + ATM put mid divided by spot; magnitude only"},
        "event_open_interest":oi,"consensus":consensus,"guidance":guidance,"historical_report":{"status":if history.is_empty(){"INSUFFICIENT_HISTORY"}else{"AVAILABLE"},"event_count":history.len(),"events":history,"median_absolute_realized_move_pct":moves.get(moves.len()/2).map(|v|v*100.0),"probability_estimate":null},
        "models":{"direction_model":{"status":"UNAVAILABLE","probability":null},"magnitude_model":{"status":"DESCRIPTIVE_ONLY","event_implied_move_pct":implied},"strategy_ev_model":{"status":"UNAVAILABLE","expected_value":null}},
        "capabilities":{"event_rr25":"NOT_IMPLEMENTED","peer_confirmation":"PROVIDER_REQUIRED","historical_implied_vs_realized":if history.is_empty(){"PROVIDER_REQUIRED"}else{"PARTIAL"},"consensus_revisions":consensus["status"],"direction_probability":"NOT_IMPLEMENTED"},
        "interpretation_limit":"The straddle implies magnitude, not direction or probability; history is descriptive and point-in-time filtered."}),
    )
}
