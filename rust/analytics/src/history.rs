//! Trading-session horizons for long-dated positioning and skew observations.
use crate::{
    Result,
    calendar::stamp,
    py::{first, get_or, num, round, rows, text, truthy},
};
use chrono::{DateTime, Datelike, NaiveDate, Utc};
use serde_json::{Value, json};
use std::collections::{BTreeMap, BTreeSet};

fn as_of(row: &Value) -> Option<DateTime<Utc>> {
    stamp(row["as_of"].as_str()?, None).ok().map(|t| t.to_utc())
}
fn holidays(params: &Value) -> Result<BTreeSet<NaiveDate>> {
    rows(&params["market_holidays"])
        .iter()
        .map(|v| {
            NaiveDate::parse_from_str(text(v, "").get(..10).unwrap_or(""), "%Y-%m-%d")
                .map_err(|e| e.to_string())
        })
        .collect()
}
fn session_cutoff(
    mut day: NaiveDate,
    days: usize,
    holidays: &BTreeSet<NaiveDate>,
) -> Result<NaiveDate> {
    let mut remaining = days;
    while remaining > 0 {
        day = day
            .pred_opt()
            .ok_or("session cutoff exceeds calendar limits")?;
        if day.weekday().num_days_from_monday() < 5 && !holidays.contains(&day) {
            remaining -= 1
        }
    }
    Ok(day)
}
pub fn skew(out: &mut Value, snapshot: &Value, params: &Value) -> Result<()> {
    let current = as_of(snapshot).ok_or("invalid skew as_of")?;
    let mut history: Vec<_> = rows(&snapshot["historical_options"])
        .iter()
        .filter_map(|r| {
            let at = as_of(r)?;
            let available = first(&[&r["available_at"], &r["fetched_at"], &r["as_of"]]);
            let known = stamp(available.as_str()?, None).ok()?;
            (at <= current && known <= current).then_some((at, r))
        })
        .collect();
    let minimum = params["minimum_history"].as_u64().unwrap_or(20) as usize;
    out["coverage"]["history_count"] = json!(history.len());
    let holidays = holidays(params)?;
    for key in ["7", "30", "90"] {
        for metric in ["rr10", "rr25", "bf25", "atm_iv"] {
            let samples: Vec<_> = history
                .iter()
                .filter_map(|(_, r)| num(&r["constant_maturity"][key][metric]))
                .collect();
            let x = num(&out["constant_maturity"][key][metric]);
            let available = x.filter(|_| samples.len() >= minimum && !samples.is_empty());
            let percentile = available.map(|v| {
                round(
                    samples.iter().filter(|p| **p <= v).count() as f64 / samples.len() as f64
                        * 100.0,
                    2,
                )
            });
            let result = |value: Option<f64>| json!({"value":value,"status":if value.is_some(){"AVAILABLE"}else{"INSUFFICIENT_HISTORY"},"observations":samples.len()});
            out["historical_percentiles"][key][metric] = result(percentile);
            if metric == "rr25" {
                let z = available.map(|x| {
                    let mean = samples.iter().sum::<f64>() / samples.len() as f64;
                    let variance = samples.iter().map(|v| (v - mean).powi(2)).sum::<f64>()
                        / samples.len().saturating_sub(1).max(1) as f64;
                    if variance > 0.0 {
                        (x - mean) / variance.sqrt()
                    } else {
                        0.0
                    }
                });
                out["rr25_history"][key]["z_score"] = result(z);
                out["rr25_history"][key]["percentile"] = result(percentile);
            }
        }
    }
    history.sort_by_key(|v| v.0);
    for n in [1, 5, 20] {
        let cutoff = session_cutoff(current.date_naive(), n, &holidays)?;
        for key in ["7", "30", "90"] {
            let prior = history
                .iter()
                .rev()
                .filter(|(t, _)| t.date_naive() <= cutoff)
                .find_map(|(_, r)| num(&r["constant_maturity"][key]["rr25"]));
            let delta = num(&out["constant_maturity"][key]["rr25"])
                .zip(prior)
                .map(|(x, p)| x - p);
            for prefix in ["delta", "rr25_delta"] {
                out["rr25_history"][key][format!("{prefix}_{n}d")] = json!(delta);
            }
        }
    }
    Ok(())
}
struct Observation {
    at: DateTime<Utc>,
    oi: bool,
    total: Value,
    iv: Option<f64>,
}
pub fn forward(out: &mut Value, snapshot: &Value, rules: &Value) -> Result<()> {
    let current = as_of(snapshot).ok_or("invalid forward snapshot time")?;
    let mut count = 0;
    let mut missing_spot = 0;
    let mut sessions = BTreeMap::new();
    for row in rows(&snapshot["historical_options"]) {
        let Some(at) = as_of(row) else { continue };
        let Some(spot) = num(get_or(row, "spot", &row["underlying_price"])).filter(|n| *n > 0.0)
        else {
            missing_spot += 1;
            continue;
        };
        let Some(contracts) = row["contracts"].as_array() else {
            continue;
        };
        if at > current {
            continue;
        }
        let footprint = crate::surface::footprint(contracts, spot, at, &rules["eligibility"]);
        let iv = crate::surface::one_year_atm(
            rows(&footprint["iv_eligible_contracts"]),
            at,
            &Value::Null,
        );
        let direct = first(&[
            &row["oi_observation_date"],
            &row["open_interest_observation_date"],
        ]);
        let key = direct
            .as_str()
            .map(|s| s.chars().take(10).collect())
            .or_else(|| crate::surface::latest_day(contracts))
            .unwrap_or_else(|| at.date_naive().to_string());
        let observation = Observation {
            at,
            oi: truthy(&footprint["eligibility"]["oi_eligible_contracts"]),
            total: footprint["total"].clone(),
            iv: num(&iv["value"]),
        };
        count += 1;
        if sessions.get(&key).is_none_or(|o: &Observation| at >= o.at) {
            sessions.insert(key, observation);
        }
    }
    let current_session = out["diagnostics"]["current_oi_session_identity"].as_str();
    let mut oi: Vec<_> = sessions
        .iter()
        .filter(|(k, v)| v.oi && Some(k.as_str()) != current_session)
        .map(|(_, v)| v)
        .collect();
    let mut iv: Vec<_> = sessions.values().filter(|r| r.iv.is_some()).collect();
    oi.sort_by_key(|r| r.at);
    iv.sort_by_key(|r| r.at);
    let has_oi = truthy(&out["diagnostics"]["oi_eligible_contracts"]);
    let distinct = oi.len() + usize::from(has_oi && current_session.is_some());
    let minimum = rules["minimum_history"].as_u64().unwrap_or(5) as usize;
    let enough = distinct >= minimum;
    out["diagnostics"]["historical_snapshot_count"] = json!(count);
    out["diagnostics"]["distinct_oi_session_count"] = json!(distinct);
    out["coverage"]["historical_rows_excluded_missing_spot"] = json!(missing_spot);
    out["coverage"]["history_count"] = json!(oi.len());
    for key in ["diagnostics", "coverage"] {
        out[key]["history_status"] = json!(if enough {
            "SUFFICIENT"
        } else {
            "INSUFFICIENT_HISTORY"
        });
        out[key]["verified_iv_session_count"] = json!(iv.len());
        out[key]["verified_oi_session_count"] = json!(oi.len());
    }
    let holidays = holidays(rules)?;
    for n in [5, 20, 60] {
        let cutoff = session_cutoff(current.date_naive(), n, &holidays)?;
        let prior = oi.iter().rfind(|r| r.at.date_naive() <= cutoff);
        let prior_iv = iv
            .iter()
            .rfind(|r| r.at.date_naive() <= cutoff)
            .and_then(|r| r.iv);
        let key = format!("{n}d");
        out["iv_momentum"][&key] = json!(num(&out["atm_1y_iv"]).zip(prior_iv).map(|(x, p)| x - p));
        for (measure, name, delta, growth, status) in [
            (
                "open_interest",
                "oi",
                "oi_change_abs",
                "oi_growth_pct",
                "oi_growth_status",
            ),
            (
                "delta_equivalent_notional_usd",
                "delta_equivalent_notional_usd",
                "delta_oi_change_abs",
                "delta_oi_growth_pct",
                "delta_oi_growth_status",
            ),
            (
                "vega_oi_per_vol_point",
                "vega_oi_per_vol_point",
                "vega_change_abs",
                "vega_growth_pct",
                "vega_growth_status",
            ),
        ] {
            let pair = num(&out["long_dated"]["total"][measure])
                .zip(prior.and_then(|p| num(&p.total[measure])));
            let diff = pair.map(|(x, p)| x - p);
            let row = &mut out["expansion"][&key];
            row[name] = json!(diff);
            row[delta] = json!(diff);
            row[growth] = json!(pair.filter(|(_, p)| *p != 0.0).map(|(x, p)| x / p - 1.0));
            row[status] = json!(match pair {
                None => Some("UNAVAILABLE"),
                Some((_, 0.0)) => Some("UNDEFINED_BASE"),
                _ => None,
            });
        }
    }
    let recent = &out["expansion"]["5d"];
    let growth: Vec<_> = ["oi_growth_pct", "delta_oi_growth_pct", "vega_growth_pct"]
        .into_iter()
        .filter_map(|k| num(&recent[k]))
        .collect();
    let support = growth.iter().filter(|x| **x > 0.0).count();
    let unwind = growth.iter().filter(|x| **x < 0.0).count();
    let required = rules["minimum_independent_expansion_signals"]
        .as_u64()
        .unwrap_or(2) as usize;
    let persistence = rules["minimum_persistent_observations"]
        .as_u64()
        .unwrap_or(2) as usize;
    let mut seq: Vec<_> = oi
        .iter()
        .skip(oi.len().saturating_sub(minimum))
        .filter_map(|o| num(&o.total["open_interest"]))
        .collect();
    if has_oi && let Some(n) = num(&out["long_dated"]["total"]["open_interest"]) {
        seq.push(n)
    }
    let changes: Vec<_> = seq.windows(2).rev().take(3).map(|p| p[1] - p[0]).collect();
    let positive = changes.iter().filter(|d| **d > 0.0).count() >= persistence;
    let negative = changes.iter().filter(|d| **d < 0.0).count() >= persistence;
    let building = enough && support >= required && positive;
    let unwinding = enough && unwind >= required && negative;
    let delta = &out["opening_directional_delta"];
    let adequate = delta["status"] == "AVAILABLE"
        && num(&delta["coverage"]).unwrap_or(0.0)
            >= num(&rules["minimum_directional_coverage"]).unwrap_or(1.0)
        && delta["eligible_records"].as_u64().unwrap_or(0)
            >= rules["minimum_directional_records"].as_u64().unwrap_or(2);
    let d = num(&delta["value"]).unwrap_or(0.0);
    let volatility = [
        &recent["vega_oi_per_vol_point"],
        &out["iv_momentum"]["5d"],
        &out["opening_directional_vega"]["value"],
    ]
    .iter()
    .filter(|v| num(v).is_some_and(|x| x > 0.0))
    .count();
    let hedging = enough
        && volatility
            >= rules["hedging_minimum_volatility_signals"]
                .as_u64()
                .unwrap_or(2) as usize
        && !truthy(&out["hedging_evidence"]["clean_directional_accumulation"]);
    let regime = if !has_oi {
        "UNAVAILABLE"
    } else if adequate
        && truthy(&out["coverage"]["positive_directional_persistence"])
        && d > 0.0
        && building
    {
        "CONFIRMED_ACCUMULATION"
    } else if adequate
        && truthy(&out["coverage"]["negative_directional_persistence"])
        && d < 0.0
        && building
    {
        "CONFIRMED_DISTRIBUTION"
    } else if unwinding {
        "UNWINDING"
    } else if hedging {
        "HEDGING_DOMINATED"
    } else if adequate {
        "DIRECTIONAL_OPENING_ACTIVITY"
    } else if building {
        "POSITIONING_BUILDING"
    } else if !enough {
        "INSUFFICIENT_HISTORY"
    } else {
        "QUIET"
    };
    out["coverage"]["expansion_support_count"] = json!(support);
    out["coverage"]["positive_persistence"] = json!(positive);
    out["hedging_evidence"]["volatility_demand_signal_count"] = json!(volatility);
    out["regime"] = json!(regime);
    out["directional_interpretation"] = json!(match regime {
        "HEDGING_DOMINATED" => Some("RISK_TRANSFER_OR_PROTECTION_NOT_DIRECTIONAL_FORECAST"),
        "POSITIONING_BUILDING" => Some("NON_DIRECTIONAL"),
        _ => None,
    });
    let matrix = &mut out["price_options_matrix"];
    matrix["options_regime"] = json!(regime);
    matrix["state"] = json!(match (
        text(&matrix["price_regime"], "").to_uppercase().as_str(),
        regime
    ) {
        ("EARLY", "POSITIONING_BUILDING") => "PRE_MOMENTUM_WATCH",
        ("EARLY", "CONFIRMED_ACCUMULATION") => "OPTIONS_LED_EARLY_MOMENTUM",
        ("ACCELERATING", "CONFIRMED_ACCUMULATION") => "ACCELERATING_CONFIRMED",
        ("MATURE", "CONFIRMED_ACCUMULATION") => "CROWDED_CONTINUATION",
        ("DECELERATING", "UNWINDING") => "EXHAUSTION_RISK",
        ("STRONG", "QUIET") => "PRICE_ONLY_MOMENTUM",
        ("EARLY" | "WEAK", "HEDGING_DOMINATED") => "DEFENSIVE_OPTIONS_ACTIVITY",
        _ => "MIXED_WATCH",
    });
    Ok(())
}
