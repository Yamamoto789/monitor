//! Combine two independently timed snapshots. A missing score stays null.
use anyhow::{Context, Result, ensure};
use chrono::{DateTime, NaiveDate, Utc};
use serde_json::{Value, json};

fn instant(s: &str) -> Result<DateTime<Utc>> {
    if let Ok(day) = s.parse::<NaiveDate>() {
        return Ok(day.and_hms_micro_opt(23, 59, 59, 999999).unwrap().and_utc());
    }
    Ok(monitor_analytics::calendar::stamp(s, Some("UTC"))
        .map_err(anyhow::Error::msg)?
        .to_utc())
}
pub fn combined(req: &Value) -> Result<Value> {
    let time = req["timestamp"].as_str().context("Missing timestamp")?;
    let cutoff = instant(time)?;
    let mut row = json!({"date":time.get(..10).context("Invalid timestamp")?,"published_at":time,
        "schema_version":"combined-pit-snapshot/1.0","lookahead_prohibited":true,"unavailable_is_not_neutral":true});
    for name in ["mechanical", "macro"] {
        let source = &req[name];
        ensure!(
            source.is_null() || source.is_object(),
            "Invalid {name} data"
        );
        for k in ["published_at", "available_at", "fetched_at"] {
            if !source[k].is_null() {
                let known = source[k]
                    .as_str()
                    .context("Invalid availability timestamp")?;
                ensure!(
                    instant(known)? <= cutoff,
                    "{name} {k} {known} is after snapshot {time}"
                );
            }
        }
    }
    for field in [
        "spot",
        "cta_score",
        "cta_percentile",
        "momentum_unwind",
        "momentum_3m",
        "momentum_12m",
        "momentum_acceleration",
        "rotation_state",
        "retail_leverage",
        "cftc_gross",
        "cftc_long_reduction",
        "cftc_short_build",
        "letf_stock",
        "letf_flow",
        "letf_rebalance",
        "dealer_gamma",
        "gamma_flip",
        "liquidity",
        "funding_stress",
        "reserve_scarcity",
        "fed_liquidity_trend",
        "vol_term_stress",
        "rate_stress",
        "dollar_stress",
        "yen_carry_stress",
        "macro_stress",
        "current_mechanical_risk",
        "confidence",
    ] {
        row[field] = req["macro"]
            .get(field)
            .unwrap_or(&req["mechanical"][field])
            .clone();
    }
    Ok(row)
}

#[test]
fn observes_release_cutoffs_and_retains_missing_values() {
    let mut req = json!({"timestamp":"2026-08-12T20:00:00Z","mechanical":{"cta_score":72,"confidence":1},"macro":{"published_at":"2026-08-12T16:00:00-04:00","confidence":null}});
    let result = combined(&req).unwrap();
    assert_eq!(result["cta_score"], 72);
    assert!(result["confidence"].is_null() && result["spot"].is_null());
    req["macro"]["fetched_at"] = json!("2026-08-12");
    assert!(combined(&req).is_err());
}
