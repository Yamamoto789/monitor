//! Directional opening shares and vega from provider-marked inventory changes.
use crate::calendar::{stamp, utc_offset};
use crate::py::{first, get_or, greek, num, positive, rows, text, truthy};
use serde_json::{Value, json};
use std::collections::{BTreeMap, BTreeSet};

fn participant(value: &Value) -> Option<&'static str> {
    match text(value, "")
        .trim()
        .to_uppercase()
        .replace(' ', "_")
        .as_str()
    {
        "CUSTOMER" | "CUSTOMER_ACCOUNT" => Some("CUSTOMER"),
        "PROFESSIONAL_CUSTOMER" | "PRO_CUSTOMER" => Some("PROFESSIONAL_CUSTOMER"),
        "BROKER_DEALER" | "BROKER-DEALER" => Some("BROKER_DEALER"),
        "MARKET_MAKER" | "MARKET-MAKER" => Some("MARKET_MAKER"),
        _ => None,
    }
}

pub fn details(records: &[Value], metric: &str) -> Value {
    let mut out = crate::surface::no_directional(metric);
    let mut counts = BTreeMap::from([
        ("excluded_missing_side", 0),
        ("excluded_missing_open_close", 0),
        ("excluded_invalid_size", 0),
        ("excluded_missing_delta", 0),
        ("excluded_missing_multiplier", 0),
        ("excluded_missing_vega", 0),
        ("excluded_missing_vega_unit", 0),
        ("excluded_stale_quote", 0),
        ("excluded_other", 0),
    ]);
    let mut by_type = BTreeMap::<String, f64>::new();
    let mut by_participant = BTreeMap::<&str, f64>::new();
    let (mut opened, mut eligible, mut missing, mut known_side, mut valid_size, mut identified) =
        (0, 0, 0, 0, 0, 0);
    let mut total = 0.0;
    for row in records {
        let intent = first(&[&row["open_close"], &row["intent"]]);
        if !text(&intent, "").eq_ignore_ascii_case("open") {
            *counts
                .get_mut(if !truthy(&intent) {
                    "excluded_missing_open_close"
                } else {
                    "excluded_other"
                })
                .unwrap() += 1;
            continue;
        }
        opened += 1;
        let size = positive(get_or(
            row,
            "contracts",
            get_or(row, "amount", &row["size"]),
        ));
        valid_size += usize::from(size.is_some());
        let sign = match text(&row["side"], "").to_lowercase().as_str() {
            "buy" => 1.0,
            "sell" => -1.0,
            _ => {
                *counts.get_mut("excluded_missing_side").unwrap() += 1;
                continue;
            }
        };
        known_side += 1;
        let Some(mut value) = num(greek(row, metric)) else {
            missing += 1;
            *counts
                .get_mut(if metric == "delta" {
                    "excluded_missing_delta"
                } else {
                    "excluded_missing_vega"
                })
                .unwrap() += 1;
            continue;
        };
        if metric == "vega" {
            match text(&row["vega_unit"], "").to_uppercase().as_str() {
                "PER_1_IV_UNIT" => value /= 100.0,
                "PER_1_VOL_POINT" => {}
                _ => {
                    missing += 1;
                    *counts.get_mut("excluded_missing_vega_unit").unwrap() += 1;
                    continue;
                }
            }
        }
        let Some(size) = size else {
            *counts.get_mut("excluded_invalid_size").unwrap() += 1;
            continue;
        };
        let multiplier = get_or(row, "multiplier", &row["contract_multiplier"]);
        let multiplier =
            if multiplier.is_null() && !(truthy(&row["adjusted"]) || truthy(&row["is_adjusted"])) {
                Some(100.0)
            } else {
                positive(multiplier)
            };
        let Some(multiplier) = multiplier else {
            *counts.get_mut("excluded_missing_multiplier").unwrap() += 1;
            continue;
        };
        if num(&row["quote_age_ms"])
            .is_some_and(|a| a > num(&row["maximum_quote_age_ms"]).unwrap_or(2000.0))
        {
            *counts.get_mut("excluded_stale_quote").unwrap() += 1;
            continue;
        }
        eligible += 1;
        let contribution = sign * value * size * multiplier;
        total += contribution;
        let kind = first(&[&row["type"], &row["option_type"]]);
        *by_type
            .entry(text(&kind, "UNKNOWN").to_uppercase())
            .or_default() += contribution;
        if let Some(class) = participant(&first(&[&row["participant_class"], &row["participant"]]))
        {
            identified += 1;
            *by_participant.entry(class).or_default() += contribution;
        }
    }
    out["total_relevant_records"] = json!(records.len());
    for (key, value) in &counts {
        out[*key] = json!(value);
    }
    if opened == 0 {
        out["reason"] = json!("NO_OPENING_TRADES");
        return out;
    }
    let denominator = opened + counts["excluded_missing_open_close"];
    let ratio = |n: usize| n as f64 / denominator as f64;
    let complete = eligible > 0 && eligible == denominator;
    let value = complete.then_some(total);
    out["value"] = json!(value);
    out["partial_value"] = json!((eligible > 0).then_some(total));
    out["total"] = json!((eligible > 0 && missing == 0).then_some(total));
    out["status"] = json!(if complete {
        "AVAILABLE"
    } else if missing > 0 {
        "INSUFFICIENT_GREEK_COVERAGE"
    } else if eligible > 0 {
        "PARTIAL_COVERAGE"
    } else {
        "UNAVAILABLE"
    });
    out["reason"] = json!(if complete {
        None
    } else if missing > 0 {
        Some("MISSING_GREEK_OR_UNIT")
    } else {
        Some("EXCLUDED_DIRECTIONAL_RECORDS")
    });
    out["eligible_records"] = json!(eligible);
    out["coverage"] = json!(ratio(eligible));
    out["by_participant"] = json!(by_participant);
    out["by_option_type"] = json!(by_type);
    out["participant_classified_records"] = json!(identified);
    out["participant_unclassified_records"] = json!(eligible - identified);
    out["participant_coverage"] =
        json!((eligible > 0).then(|| identified as f64 / eligible as f64));
    out["coverage_components"] = json!({"open_close_coverage":(records.len()-counts["excluded_missing_open_close"]) as f64/records.len() as f64,
        "side_classification_coverage":ratio(known_side),"size_coverage":ratio(valid_size),"directional_notional_coverage":ratio(eligible),
        "multiplier_coverage":ratio(denominator-counts["excluded_missing_multiplier"]),"denominator":"OPENING_RECORDS_PLUS_RECORDS_MISSING_OPEN_CLOSE"});
    out["coverage_components"][format!("{metric}_coverage")] = json!(ratio(eligible));
    out[format!("missing_{metric}_records")] = json!(missing);
    out[format!("{metric}_directional_trade_count")] = json!(eligible + missing);
    out[format!("{metric}_directional_eligible_count")] = json!(eligible);
    out[format!("{metric}_directional_coverage")] = json!(ratio(eligible));
    out[format!("opening_directional_{metric}")] = json!(value);
    out
}

pub fn apply(out: &mut Value, snapshot: &Value, rules: &Value) {
    let records = rows(&snapshot["open_close"]);
    let scope = &snapshot["directional_scope"];
    out["diagnostics"]["venue_coverage"] = scope["venue_coverage"].clone();
    out["diagnostics"]["provider_scope"] = scope["provider_scope"].clone();
    let current = stamp(text(&snapshot["as_of"], ""), None)
        .expect("validated snapshot time")
        .to_utc();
    let mut windows = BTreeMap::new();
    for row in rows(&snapshot["historical_directional"]) {
        let known = first(&[&row["available_at"], &row["fetched_at"], &row["as_of"]]);
        let (Ok(at), Ok(available)) = (
            stamp(text(&row["as_of"], ""), None),
            stamp(text(&known, ""), None),
        ) else {
            continue;
        };
        let (at, available) = (at.to_utc(), available.to_utc());
        if at > current || available > current {
            continue;
        }
        let list = first(&[&row["open_close"], &row["records"]]);
        if let Some(value) = num(&details(rows(&list), "delta")["value"])
            && windows
                .get(&at.date_naive())
                .is_none_or(|&(a, b, _)| (at, available) >= (a, b))
        {
            windows.insert(at.date_naive(), (at, available, value));
        }
    }
    if !records.is_empty() {
        let delta = details(records, "delta");
        let vega = details(records, "vega");
        let venues: BTreeSet<_> = records
            .iter()
            .filter_map(|r| {
                first(&[&r["venue"], &r["exchange"]])
                    .as_str()
                    .map(str::to_owned)
            })
            .collect();
        out["diagnostics"]["venues_observed"] = json!(venues);
        out["diagnostics"]["participant_coverage"] = delta["participant_coverage"].clone();
        out["coverage"]["directional_persistence_observations"] = delta["eligible_records"].clone();
        out["opening_directional_delta_shares"] = delta["value"].clone();
        out["opening_directional_vega_usd_per_vol_point"] = vega["value"].clone();
        out["hedging_evidence"]["volatility_demand_signal_count"] =
            json!(usize::from(num(&vega["value"]).is_some_and(|v| v > 0.0)));
        if let Some(value) = num(&delta["value"]) {
            windows.insert(current.date_naive(), (current, current, value));
            let adequate = num(&delta["coverage"]).unwrap_or(0.0)
                >= num(&rules["minimum_directional_coverage"]).unwrap_or(1.0)
                && delta["eligible_records"].as_u64().unwrap_or(0)
                    >= rules["minimum_directional_records"].as_u64().unwrap_or(2);
            if adequate && out["regime"] != "UNAVAILABLE" {
                out["regime"] = json!("DIRECTIONAL_OPENING_ACTIVITY");
                out["price_options_matrix"]["options_regime"] = out["regime"].clone();
            }
        }
        out["opening_directional_delta"] = delta;
        out["opening_directional_vega"] = vega;
    }
    let n = rules["minimum_directional_persistence_sessions"]
        .as_u64()
        .unwrap_or(2) as usize;
    let positive = windows.len() >= n && windows.values().rev().take(n).all(|(_, _, v)| *v > 0.0);
    let negative = windows.len() >= n && windows.values().rev().take(n).all(|(_, _, v)| *v < 0.0);
    out["coverage"]["directional_window_count"] = json!(windows.len());
    out["coverage"]["verified_directional_session_count"] = json!(windows.len());
    out["coverage"]["positive_directional_persistence"] = json!(positive);
    out["coverage"]["negative_directional_persistence"] = json!(negative);
    out["coverage"]["directional_windows"]=json!(windows.values().map(|(at,available,value)|json!({"as_of":utc_offset(*at),"available_at":utc_offset(*available),"sign":if *value>0.0{1}else if *value<0.0{-1}else{0}})).collect::<Vec<_>>());
    let delta = &out["opening_directional_delta"];
    let adequate = delta["status"] == "AVAILABLE"
        && num(&delta["coverage"]).unwrap_or(0.0)
            >= num(&rules["minimum_directional_coverage"]).unwrap_or(1.0)
        && delta["eligible_records"].as_u64().unwrap_or(0)
            >= rules["minimum_directional_records"].as_u64().unwrap_or(2);
    let price = text(&snapshot["price_momentum_regime"], "").to_uppercase();
    out["hedging_evidence"]["clean_directional_accumulation"] = json!(
        adequate
            && positive
            && matches!(price.as_str(), "EARLY" | "ACCELERATING" | "STRONG")
            && num(&delta["value"]).is_some_and(|v| v > 0.0)
    );
}
