//! Delta skew, constant maturities and long-dated positioning.
use crate::Result;
use crate::calendar::{Calendar, stamp};
use crate::py::{
    F, first, get_or, greek, merge, min_first, num, or_num, rows, string, text, truthy,
};
use chrono::{DateTime, NaiveDate, Utc};
use serde_json::{Map, Value, json};
use std::collections::{BTreeMap, BTreeSet, HashSet};

const MATURITIES: [i64; 3] = [7, 30, 90];

fn iv_at_delta(
    options: &[&Value],
    side: &str,
    target: f64,
    extrapolate: bool,
    tolerance: f64,
) -> Value {
    let answer = |value: Option<f64>, status: &str, bracket: Option<[f64; 2]>, confidence: &str| json!({"value": value, "status": status, "bracket": bracket, "confidence": confidence});
    let mut points: Vec<(f64, f64)> = options
        .iter()
        .filter(|o| o["type"] == side)
        .filter_map(|o| {
            let iv = num(&o["iv"]).filter(|x| *x > 0.0)?;
            Some((num(&o["greeks"]["delta"])?.abs(), iv))
        })
        .collect();
    points.sort_by(|a, b| a.0.total_cmp(&b.0).then(a.1.total_cmp(&b.1)));
    let Some(nearest) = min_first(points.iter().copied(), |p| (p.0 - target).abs()) else {
        return answer(None, "UNAVAILABLE", None, "NONE");
    };
    let distance = (nearest.0 - target).abs();
    let own = Some([nearest.0, nearest.0]);
    if distance <= 1e-12 {
        return answer(Some(nearest.1), "EXACT", own, "HIGH");
    }
    if distance <= tolerance {
        return answer(Some(nearest.1), "NEAR_EXACT", own, "MEDIUM");
    }
    if target < points[0].0 || target > points[points.len() - 1].0 {
        return if extrapolate {
            answer(Some(nearest.1), "EXTRAPOLATED", None, "LOW")
        } else {
            answer(None, "UNAVAILABLE", None, "NONE")
        };
    }
    for pair in points.windows(2) {
        let (left, right) = (pair[0], pair[1]);
        if left.0 <= target && target <= right.0 {
            let (width, bracket) = (right.0 - left.0, Some([left.0, right.0]));
            if width == 0.0 {
                return answer(
                    Some((left.1 + right.1) / 2.0),
                    "NEAR_EXACT",
                    bracket,
                    "MEDIUM",
                );
            }
            let weight = (target - left.0) / width;
            let value = left.1 + weight * (right.1 - left.1);
            return answer(Some(value), "INTERPOLATED", bracket, "MEDIUM");
        }
    }
    answer(None, "UNAVAILABLE", None, "NONE")
}

fn spreads(node: &Value) -> Value {
    let v = |k: &str| num(&node[k]);
    let less = |a: Option<f64>, b: Option<f64>| a.zip(b).map(|(a, b)| a - b);
    let wings = v("call_25d_iv")
        .zip(v("put_25d_iv"))
        .map(|(c, p)| (c + p) / 2.0);
    json!({
        "rr10": less(v("call_10d_iv"), v("put_10d_iv")),
        "rr25": less(v("call_25d_iv"), v("put_25d_iv")),
        "bf25": less(wings, v("atm_iv")),
    })
}

fn expiry_node(
    expiration: &str,
    options: &[&Value],
    as_of: DateTime<Utc>,
    calendar: &Calendar,
    extrapolate: bool,
    tolerance: f64,
) -> Result<Option<Value>> {
    let remaining = calendar.years(as_of, expiration, &Value::Null)? * 365.0;
    if remaining <= 0.0 {
        return Ok(None);
    }
    let listed = match options[0]["listed_expiry_date"]
        .as_str()
        .filter(|s| !s.is_empty())
    {
        Some(day) => day.parse::<NaiveDate>().map_err(|e| e.to_string())?,
        None => calendar.listed_date(expiration)?,
    };
    let days = (listed - calendar.local(as_of).date()).num_days();
    let mut samples = Map::new();
    for (name, side, target) in [
        ("call_10d", "call", 0.10),
        ("put_10d", "put", 0.10),
        ("call_25d", "call", 0.25),
        ("put_25d", "put", 0.25),
        ("call_atm", "call", 0.50),
        ("put_atm", "put", 0.50),
    ] {
        let sample = iv_at_delta(options, side, target, extrapolate, tolerance);
        samples.insert(name.into(), sample);
    }
    let atm: Vec<f64> = ["call_atm", "put_atm"]
        .iter()
        .filter_map(|k| num(&samples[*k]["value"]))
        .collect();
    let node = json!({
        "expiration": expiration,
        "dte": if days == 0 { json!(remaining) } else { json!(days) },
        "calendar_dte": days,
        "call_10d_iv": samples["call_10d"]["value"],
        "put_10d_iv": samples["put_10d"]["value"],
        "call_25d_iv": samples["call_25d"]["value"],
        "put_25d_iv": samples["put_25d"]["value"],
        "atm_iv": (!atm.is_empty()).then(|| atm.iter().sum::<f64>() / atm.len() as f64),
    });
    let mut node = merge(&node, spreads(&node));
    let statuses: BTreeSet<&str> = ["call_25d", "put_25d"]
        .iter()
        .map(|k| text(&samples[*k]["status"], ""))
        .collect();
    node["rr25_interpolation_status"] = if node["rr25"].is_null() {
        json!("UNAVAILABLE")
    } else {
        json!(statuses.into_iter().collect::<Vec<_>>().join("+"))
    };
    node["delta_interpolation"] = samples.into();
    Ok(Some(node))
}

/// Total variance between two tenors, before any division by the target.
fn blend(left: (f64, f64), right: (f64, f64), target: f64) -> f64 {
    let (t0, t1, t) = (left.0 / 365.0, right.0 / 365.0, target / 365.0);
    let (w0, w1) = (left.1.powi(2) * t0, right.1.powi(2) * t1);
    w0 + (t - t0) / (t1 - t0) * (w1 - w0)
}

fn constant_iv(nodes: &[Value], field: &str, target: f64) -> (Option<f64>, &'static str) {
    let mut valid: Vec<(f64, f64)> = nodes
        .iter()
        .filter_map(|n| Some((num(&n["dte"])?, num(&n[field])?)))
        .collect();
    crate::py::sort_asc(&mut valid, |n| n.0);
    if valid.is_empty() {
        return (None, "UNAVAILABLE");
    }
    let before = valid.iter().rfind(|n| n.0 <= target);
    let after = valid.iter().find(|n| n.0 >= target);
    let Some((left, right)) = before.zip(after) else {
        return (None, "UNAVAILABLE_NOT_BRACKETED");
    };
    if left.0 == right.0 {
        return (Some(left.1), "EXACT_TENOR");
    }
    let variance = blend(*left, *right, target) / (target / 365.0);
    (
        Some(variance.max(0.0).sqrt()),
        "TOTAL_VARIANCE_INTERPOLATED",
    )
}

fn constant_node(nodes: &[Value], dte: i64) -> Value {
    let (mut values, mut methods) = (Map::new(), BTreeSet::new());
    for field in [
        "call_10d_iv",
        "put_10d_iv",
        "call_25d_iv",
        "put_25d_iv",
        "atm_iv",
    ] {
        let (value, method) = constant_iv(nodes, field, dte as f64);
        values.insert(field.into(), json!(value));
        methods.insert(method);
    }
    let unavailable = values.values().all(Value::is_null);
    let distance = |n: &Value| (num(&n["dte"]).unwrap_or(0.0) - dte as f64).abs();
    let nearest = min_first(nodes.iter().filter(|n| !n["atm_iv"].is_null()), |n| {
        distance(n)
    });
    let days = nearest.map(|n| match n["dte"].as_i64() {
        Some(d) => json!((d - dte).abs()),
        None => json!(distance(n)),
    });
    let (status, reason) = match (unavailable, nearest) {
        (false, _) => ("AVAILABLE", None),
        (true, Some(_)) => ("UNAVAILABLE_NOT_BRACKETED", Some("TENOR_NOT_BRACKETED")),
        (true, None) => ("UNAVAILABLE", Some("NO_ELIGIBLE_EXPIRIES")),
    };
    let values = Value::Object(values);
    let details = json!({
        "dte": dte,
        "interpolation_method": methods.into_iter().collect::<Vec<_>>().join("+"),
        "status": status,
        "reason": reason,
        "nearest_expiry_iv": nearest.map(|n| &n["atm_iv"]),
        "nearest_expiry_dte": nearest.map(|n| &n["dte"]),
        "nearest_expiry_distance_days": days,
        "nearest_expiry_status": if nearest.is_some() {
            "APPROXIMATION_ONLY_NOT_CONSTANT_MATURITY"
        } else {
            "UNAVAILABLE"
        },
    });
    merge(&merge(&values, spreads(&values)), details)
}

/// Configurations under which one snapshot alone settles every history rule.
pub fn single_snapshot_rules(params: &Value) -> bool {
    let rules = &params["forward_positioning"];
    let at_least = |v: &Value, default: i64, floor: i64| v.as_i64().unwrap_or(default) >= floor;
    at_least(&params["skew"]["minimum_history"], 0, 1)
        && at_least(&rules["minimum_history"], 0, 2)
        && [
            "minimum_independent_expansion_signals",
            "minimum_persistent_observations",
            "minimum_directional_persistence_sessions",
            "hedging_minimum_volatility_signals",
        ]
        .iter()
        .all(|k| at_least(&rules[*k], 2, 1))
}

/// Current skew surface with time-aligned historical and benchmark comparisons.
pub fn skew(snapshot: &Value, params: &Value, calendar: &Calendar) -> Result<Value> {
    let extrapolate = truthy(&params["allow_delta_extrapolation"]);
    let tolerance =
        num(&params["delta_target_tolerance"]).ok_or("skew.delta_target_tolerance is required")?;
    let as_of = stamp(text(&snapshot["as_of"], ""), None)?.to_utc();
    let mut grouped: BTreeMap<&str, Vec<&Value>> = BTreeMap::new();
    for contract in rows(&snapshot["contracts"]) {
        grouped
            .entry(text(&contract["expiration"], ""))
            .or_default()
            .push(contract);
    }
    let mut nodes = Vec::new();
    for (expiration, options) in grouped {
        nodes.extend(expiry_node(
            expiration,
            &options,
            as_of,
            calendar,
            extrapolate,
            tolerance,
        )?);
    }
    let (mut constant, mut percentiles, mut history) = (Map::new(), Map::new(), Map::new());
    let empty = json!({"value": null, "status": "INSUFFICIENT_HISTORY", "observations": 0});
    for dte in MATURITIES {
        constant.insert(dte.to_string(), constant_node(&nodes, dte));
        percentiles.insert(
            dte.to_string(),
            json!({"rr10": empty, "rr25": empty, "bf25": empty, "atm_iv": empty}),
        );
        history.insert(
            dte.to_string(),
            json!({"delta_1d": null, "rr25_delta_1d": null, "delta_5d": null,
                   "rr25_delta_5d": null, "delta_20d": null, "rr25_delta_20d": null,
                   "z_score": empty, "percentile": empty}),
        );
    }
    let context = |kind: &str| {
        json!({"status": "UNAVAILABLE", "symbol": null, "type": kind, "as_of": null,
               "coverage": 0, "constant_maturity": {}})
    };
    let mut report = json!({
        "definition": {
            "rr10": "10-delta Call IV - 10-delta Put IV",
            "rr25": "25-delta Call IV - 25-delta Put IV",
            "bf25": "(25-delta Call IV + 25-delta Put IV) / 2 - ATM IV",
            "constant_maturity": "total-variance interpolation",
            "delta_surface": "bracketed interpolation only by default; extrapolation must be explicitly enabled",
        },
        "coverage": {"expiry_count": nodes.len(), "history_count": 0},
        "expiry_nodes": nodes,
        "constant_maturity": constant,
        "historical_percentiles": percentiles,
        "rr25_history": history,
        "relative_skew": {"status": "UNAVAILABLE", "benchmark": null, "constant_maturity": {}},
        "relative_contexts": {
            "rr25_vs_index": context("INDEX"),
            "rr25_vs_sector": context("SECTOR"),
            "rr25_vs_peer": context("PEER"),
            "rr25_vs_peer_basket": {
                "status": "UNAVAILABLE", "type": "PEER_BASKET", "constituents": [],
                "eligible_constituents": [], "aggregation_method": null,
                "coverage": 0, "as_of": null, "constant_maturity": {},
            },
        },
        "allow_delta_extrapolation": extrapolate,
        "delta_target_tolerance": tolerance,
        "history_horizon_unit": "COMPLETED_TRADING_SESSIONS",
    });
    crate::history::skew(&mut report, snapshot, params)?;
    crate::benchmarks::skew(&mut report, snapshot);
    Ok(report)
}

const REASONS: [&str; 12] = [
    "missing_oi",
    "low_oi",
    "missing_multiplier",
    "low_volume",
    "invalid_iv",
    "missing_delta",
    "missing_vega",
    "missing_vega_unit",
    "wide_spread",
    "zero_quote",
    "stale_quote",
    "adjusted_contract_unreliable",
];

fn eligibility_config(supplied: &Value) -> Value {
    let defaults = json!({
        "minimum_dte": 270, "minimum_oi": 1, "minimum_volume": 1,
        "maximum_bid_ask_width_pct": 0.5, "maximum_bid_ask_width_abs": 5.0,
        "maximum_quote_age_seconds": 900, "exclude_adjusted_contracts_if_unreliable": true,
    });
    let metrics = json!({
        "oi": {"require_oi": true, "require_multiplier": true},
        "delta": {"require_oi": true, "require_multiplier": true, "require_delta": true},
        "vega": {"require_oi": true, "require_multiplier": true, "require_vega": true,
                 "require_vega_unit": true},
        "iv": {"require_valid_iv": true, "require_delta": true, "require_nonzero_quote": true,
               "enforce_quote_quality": true},
    });
    let mut requirements = Map::new();
    for (name, base) in metrics.as_object().into_iter().flatten() {
        let extra = supplied["metric_requirements"][name].clone();
        requirements.insert(name.clone(), merge(base, extra));
    }
    merge(
        &merge(&defaults, supplied.clone()),
        json!({"metric_requirements": requirements}),
    )
}

fn multiplier(row: &Value) -> Option<f64> {
    num(get_or(row, "multiplier", &row["contract_multiplier"])).filter(|x| *x > 0.0)
}

fn vega_per_point(row: &Value) -> Option<f64> {
    let vega = num(greek(row, "vega"))?;
    match text(&row["vega_unit"], "").to_uppercase().as_str() {
        "PER_1_IV_UNIT" => Some(vega / 100.0),
        "PER_1_VOL_POINT" => Some(vega),
        _ => None,
    }
}

fn quote_age(row: &Value, as_of: DateTime<Utc>) -> Option<f64> {
    if let Some(ms) = num(&row["quote_age_ms"]) {
        return Some(ms / 1000.0);
    }
    if let Some(seconds) = num(&row["quote_age_seconds"]) {
        return Some(seconds);
    }
    let at = first(&[&row["quote_as_of"], &row["quote_timestamp"]]);
    let at = stamp(at.as_str()?, None).ok()?.to_utc();
    Some(((as_of - at).num_microseconds()? as f64 / 1e6).max(0.0))
}

fn exclusions(
    row: &Value,
    rules: &Value,
    config: &Value,
    as_of: DateTime<Utc>,
) -> Vec<&'static str> {
    let on = |k: &str| truthy(&rules[k]);
    let limit = |k: &str| num(&config[k]);
    let mut reasons = Vec::new();
    if on("require_oi") {
        match num(&row["open_interest"]) {
            None => reasons.push("missing_oi"),
            Some(oi) if oi < limit("minimum_oi").unwrap_or(0.0) => reasons.push("low_oi"),
            Some(_) => {}
        }
    }
    if on("require_multiplier") && multiplier(row).is_none() {
        reasons.push("missing_multiplier");
    }
    let minimum_volume = limit("minimum_volume").unwrap_or(0.0);
    if on("require_volume") && num(&row["volume"]).is_none_or(|v| v < minimum_volume) {
        reasons.push("low_volume");
    }
    if on("require_valid_iv") && num(&row["iv"]).is_none_or(|v| v <= 0.0) {
        reasons.push("invalid_iv");
    }
    if on("require_delta") && num(greek(row, "delta")).is_none() {
        reasons.push("missing_delta");
    }
    let vega = num(greek(row, "vega"));
    if on("require_vega") && vega.is_none() {
        reasons.push("missing_vega");
    }
    if on("require_vega_unit") && vega.is_some() && vega_per_point(row).is_none() {
        reasons.push("missing_vega_unit");
    }
    if truthy(&config["exclude_adjusted_contracts_if_unreliable"])
        && row["adjusted"] == true
        && (row["adjusted_contract_reliable"] != true || multiplier(row).is_none())
    {
        reasons.push("adjusted_contract_unreliable");
    }
    let quality = on("enforce_quote_quality");
    if quality || on("require_nonzero_quote") {
        let quote = num(&row["bid"])
            .zip(num(&row["ask"]))
            .filter(|(b, a)| *b >= 0.0 && a >= b);
        if on("require_nonzero_quote") && quote.is_none_or(|q| q == (0.0, 0.0)) {
            reasons.push("zero_quote");
        }
        if let Some((bid, ask)) = quote.filter(|_| quality) {
            let (width, middle) = (ask - bid, (ask + bid) / 2.0);
            if limit("maximum_bid_ask_width_abs").is_some_and(|m| width > m)
                || limit("maximum_bid_ask_width_pct")
                    .is_some_and(|m| middle > 0.0 && width / middle > m)
            {
                reasons.push("wide_spread");
            }
            if let Some((age, most)) = quote_age(row, as_of).zip(limit("maximum_quote_age_seconds"))
                && age > most
            {
                reasons.push("stale_quote");
            }
        }
    }
    reasons
}

fn listed_days(row: &Value, as_of: DateTime<Utc>) -> Option<i64> {
    let day: NaiveDate = text(&row["expiration"], "").get(..10)?.parse().ok()?;
    Some((day - as_of.date_naive()).num_days())
}

fn aggregate(oi: &[&Value], delta: &[&Value], vega: &[&Value], spot: f64) -> Value {
    let held = |r: &Value| or_num(&r["open_interest"], 0.0);
    let total: f64 = oi.iter().map(|r| held(r)).sum();
    let calls: f64 = oi
        .iter()
        .filter(|r| r["type"] == "call")
        .map(|r| held(r))
        .sum();
    let size = |r: &Value| multiplier(r).unwrap_or(100.0);
    let notional: f64 = delta
        .iter()
        .map(|r| num(greek(r, "delta")).unwrap_or(0.0).abs() * held(r) * size(r) * spot)
        .sum();
    let vegas: Vec<f64> = vega
        .iter()
        .filter_map(|r| Some(vega_per_point(r)? * held(r) * size(r)))
        .collect();
    let ratio = |n: usize| (!oi.is_empty()).then(|| n as f64 / oi.len() as f64);
    json!({
        "open_interest": total,
        "call_open_interest": calls,
        "put_open_interest": total - calls,
        "delta_equivalent_notional_usd": (!delta.is_empty() && spot > 0.0).then_some(notional),
        "vega_oi_per_vol_point": (!vegas.is_empty()).then(|| vegas.iter().sum::<f64>()),
        "contract_count": oi.len(),
        "delta_eligible_contract_count": delta.len(),
        "delta_missing_contract_count": oi.len().saturating_sub(delta.len()),
        "delta_coverage": ratio(delta.len()),
        "vega_coverage": ratio(vegas.len()),
        "vega_eligible_contract_count": vegas.len(),
        "vega_missing_unit_or_value_count": oi.len() as i64 - vegas.len() as i64,
    })
}

pub(crate) fn footprint(
    contracts: &[Value],
    spot: f64,
    as_of: DateTime<Utc>,
    supplied: &Value,
) -> Value {
    let config = eligibility_config(supplied);
    let minimum = config["minimum_dte"].as_i64().unwrap_or(270);
    let candidates: Vec<&Value> = contracts
        .iter()
        .filter(|c| listed_days(c, as_of).is_some_and(|d| d >= minimum))
        .collect();
    let total = candidates.len();
    let ratio = |n: usize| {
        if total > 0 {
            n as f64 / total as f64
        } else {
            0.0
        }
    };
    let mut eligible: BTreeMap<&str, Vec<&Value>> = BTreeMap::new();
    let mut reported: Map<String, Value> =
        REASONS.iter().map(|r| (r.to_string(), json!(0))).collect();
    let mut coverage = Map::new();
    for metric in ["oi", "delta", "vega", "iv"] {
        let rules = &config["metric_requirements"][metric];
        let mut counts: Map<String, Value> =
            REASONS.iter().map(|r| (r.to_string(), json!(0))).collect();
        let mut kept = Vec::new();
        for row in &candidates {
            let reasons = exclusions(row, rules, &config, as_of);
            for reason in &reasons {
                counts[*reason] = json!(counts[*reason].as_i64().unwrap_or(0) + 1);
            }
            if reasons.is_empty() {
                kept.push(*row);
            }
        }
        for (reason, count) in &counts {
            if count.as_i64() > reported[reason].as_i64() {
                reported[reason] = count.clone();
            }
        }
        coverage.insert(
            metric.into(),
            json!({"contracts_total": total, "contracts_eligible": kept.len(),
                   "contracts_filtered": total - kept.len(),
                   "coverage_ratio": ratio(kept.len()), "filtered_reasons": counts}),
        );
        eligible.insert(metric, kept);
    }
    let (oi, delta, vega) = (&eligible["oi"], &eligible["delta"], &eligible["vega"]);
    let bucket = |far: bool| {
        let keep: Vec<&Value> = oi
            .iter()
            .copied()
            .filter(|r| listed_days(r, as_of).is_some_and(|d| (d >= 365) == far))
            .collect();
        let key = |r: &Value| {
            (
                string(&r["expiration"]),
                F(num(&r["strike"]).unwrap_or(0.0)),
                string(&r["type"]),
            )
        };
        let keys: HashSet<_> = keep.iter().map(|r| key(r)).collect();
        let within = |items: &[&'_ Value]| -> Vec<Value> {
            items
                .iter()
                .filter(|r| keys.contains(&key(r)))
                .map(|r| (*r).clone())
                .collect()
        };
        let (delta, vega) = (within(delta), within(vega));
        aggregate(
            &keep,
            &delta.iter().collect::<Vec<_>>(),
            &vega.iter().collect::<Vec<_>>(),
            spot,
        )
    };
    json!({
        "minimum_dte": minimum,
        "total": aggregate(oi, delta, vega, spot),
        "buckets": {"270_364d": bucket(false), "365d_plus": bucket(true)},
        "eligibility": {
            "input_contracts_total": contracts.len(),
            "short_dated_or_invalid_expiry_excluded": contracts.len() - total,
            "contracts_total": total,
            "contracts_eligible": oi.len(),
            "contracts_filtered": total - oi.len(),
            "coverage_ratio": ratio(oi.len()),
            "filtered_reasons": reported,
            "metric_coverage": coverage,
            "iv_eligible_contracts": eligible["iv"].len(),
            "oi_eligible_contracts": oi.len(),
            "delta_oi_eligible_contracts": delta.len(),
            "vega_oi_eligible_contracts": vega.len(),
        },
        "iv_eligible_contracts": eligible["iv"],
        "vega_unit": "PER_1_VOL_POINT after explicit provider-unit normalization; missing unit is excluded",
        "delta_definition": "OI × multiplier × spot × abs(delta); exposure footprint, not directional delta",
    })
}

fn atm_at_expiry(options: &[&Value], target: f64, tolerance: f64) -> Option<(f64, &'static str)> {
    let mut points: Vec<(f64, f64)> = options
        .iter()
        .filter_map(|o| Some((num(&o["greeks"]["delta"])?.abs(), num(&o["iv"])?)))
        .collect();
    points.sort_by(|a, b| a.0.total_cmp(&b.0).then(a.1.total_cmp(&b.1)));
    let nearest = min_first(points.iter().copied(), |p| (p.0 - target).abs())?;
    if (nearest.0 - target).abs() <= tolerance {
        let method = if nearest.0 == target {
            "EXACT"
        } else {
            "NEAR_EXACT"
        };
        return Some((nearest.1, method));
    }
    let left = points.iter().rfind(|p| p.0 < target)?;
    let right = points.iter().find(|p| p.0 > target)?;
    let weight = (target - left.0) / (right.0 - left.0);
    Some((left.1 + weight * (right.1 - left.1), "INTERPOLATED"))
}

pub(crate) fn one_year_atm(contracts: &[Value], as_of: DateTime<Utc>, rules: &Value) -> Value {
    let target = rules["atm_1y_target_dte"].as_i64().unwrap_or(365);
    let delta = num(&rules["atm_delta_target"]).unwrap_or(0.5);
    let tolerance = num(&rules["atm_delta_tolerance"]).unwrap_or(0.01);
    let mut grouped: BTreeMap<&str, Vec<&Value>> = BTreeMap::new();
    for row in contracts {
        grouped
            .entry(text(&row["expiration"], ""))
            .or_default()
            .push(row);
    }
    let mut nodes: Vec<(i64, f64, &str)> = grouped
        .values()
        .filter_map(|group| {
            let days = listed_days(group[0], as_of).filter(|d| *d > 0)?;
            let (iv, method) = atm_at_expiry(group, delta, tolerance)?;
            Some((days, iv, method))
        })
        .collect();
    nodes.sort_by(|a, b| a.0.cmp(&b.0).then(a.1.total_cmp(&b.1)));
    let nearest = min_first(&nodes, |n| (n.0 - target).abs() as f64);
    let diagnostic = json!({
        "nearest_atm_iv": nearest.map(|n| n.1),
        "nearest_expiry_dte": nearest.map(|n| n.0),
        "distance_from_1y_days": nearest.map(|n| (n.0 - target).abs()),
    });
    let result = if nodes.is_empty() {
        json!({"value": null, "method": "UNAVAILABLE_ATM_NOT_BRACKETED"})
    } else {
        let before = nodes.iter().rfind(|n| n.0 <= target);
        let after = nodes.iter().find(|n| n.0 >= target);
        match before.zip(after) {
            None => json!({"value": null, "method": "UNAVAILABLE_TENOR_NOT_BRACKETED"}),
            Some((l, r)) if l.0 == r.0 => {
                json!({"value": l.1, "method": "EXACT_TENOR", "atm_method": l.2})
            }
            Some((l, r)) => {
                let variance = blend((l.0 as f64, l.1), (r.0 as f64, r.1), target as f64);
                json!({"value": variance.max(0.0).sqrt(), "method": "TOTAL_VARIANCE_INTERPOLATED",
                       "lower_dte": l.0, "upper_dte": r.0})
            }
        }
    };
    merge(&result, diagnostic)
}

pub(crate) fn no_directional(metric: &str) -> Value {
    let unit = if metric == "delta" {
        "SHARES"
    } else {
        "USD_PER_1_VOL_POINT"
    };
    let mut out = json!({
        "value": null, "partial_value": null, "total": null,
        "status": "UNAVAILABLE", "reason": "DIRECTIONAL_OPEN_CLOSE_MODE_REQUIRED",
        "eligible_records": 0, "coverage": null, "by_participant": {},
        "participant_coverage": null, "unit": unit,
    });
    out[format!("missing_{metric}_records")] = json!(0);
    out[format!("{metric}_directional_trade_count")] = json!(0);
    out[format!("{metric}_directional_eligible_count")] = json!(0);
    out[format!("{metric}_directional_coverage")] = Value::Null;
    out[format!("opening_directional_{metric}")] = Value::Null;
    out[format!("{metric}_unit")] = json!(unit);
    out
}

/// Long-dated footprint, expansion, directional persistence and relative IV.
pub fn forward(snapshot: &Value, rules: &Value) -> Result<Value> {
    let as_of = stamp(text(&snapshot["as_of"], ""), None)?.to_utc();
    let whole = |k: &str, default: i64| rules[k].as_i64().unwrap_or(default);
    let minimum_history = whole("minimum_history", 5);
    let minimum_support = whole("minimum_independent_expansion_signals", 2);
    let persistence = whole("minimum_persistent_observations", 2);
    let sessions = whole("minimum_directional_persistence_sessions", 2);
    let hedging_signals = whole("hedging_minimum_volatility_signals", 2);
    let contracts = rows(&snapshot["contracts"]);
    let spot = num(&snapshot["spot"]).ok_or("snapshot spot must be numeric")?;
    let long_dated = footprint(contracts, spot, as_of, &rules["eligibility"]);
    let atm = one_year_atm(rows(&long_dated["iv_eligible_contracts"]), as_of, rules);
    let eligibility = &long_dated["eligibility"];
    let count = |k: &str| eligibility[k].as_i64().unwrap_or(0);
    let has_oi = count("oi_eligible_contracts") > 0;
    let observed = latest_day(contracts);
    let oi_coverage = num(&eligibility["metric_coverage"]["oi"]["coverage_ratio"]).unwrap_or(0.0);
    let minimum_coverage = num(&rules["minimum_metric_coverage"]).unwrap_or(0.5);
    let status = if has_oi && oi_coverage >= minimum_coverage {
        "AVAILABLE"
    } else if count("iv_eligible_contracts") > 0 {
        "PARTIAL"
    } else {
        "UNAVAILABLE"
    };
    // One current observation can never reach the validated history minimum.
    let regime = if has_oi {
        "INSUFFICIENT_HISTORY"
    } else {
        "UNAVAILABLE"
    };
    let price = first(&[&snapshot["price_momentum_regime"]]);
    let price = if price.is_null() {
        "UNAVAILABLE".into()
    } else {
        string(&price)
    };
    let distinct = |keys: [&str; 2]| -> BTreeSet<String> {
        contracts
            .iter()
            .map(|c| first(&[&c[keys[0]], &c[keys[1]]]))
            .filter(|v| !v.is_null())
            .map(|v| string(&v))
            .collect()
    };
    let oi_dates = distinct(["oi_observation_date", "open_interest_observation_date"]);
    let oi_known = distinct(["oi_available_at", "open_interest_available_at"]);
    let greeks = distinct(["greeks_source", "greeks_source"]);
    let revisions = distinct(["revision_status", "revision_status"]);
    let missing: Vec<&str> = [
        ("oi_observation_date", &oi_dates),
        ("oi_available_at", &oi_known),
        ("greeks_source", &greeks),
    ]
    .iter()
    .filter(|(_, v)| v.is_empty())
    .map(|(k, _)| *k)
    .collect();
    let roles = &snapshot["provider_roles"];
    let mode = &snapshot["data_mode"];
    let change = json!({
        "oi": null, "oi_change_abs": null, "oi_growth_pct": null,
        "oi_growth_status": "UNAVAILABLE", "delta_equivalent_notional_usd": null,
        "delta_oi_change_abs": null, "delta_oi_growth_pct": null,
        "delta_oi_growth_status": "UNAVAILABLE", "vega_oi_per_vol_point": null,
        "vega_change_abs": null, "vega_growth_pct": null, "vega_growth_status": "UNAVAILABLE",
        "horizon_unit": "TRADING_SESSIONS",
    });
    let diagnostics = json!({
        "provider": first(&[&roles["open_close"]["provider"], &roles["chain"]["provider"]]),
        "data_mode": mode,
        "underlying": snapshot["symbol"],
        "spot_as_of": snapshot["as_of"],
        "chain_as_of": snapshot["as_of"],
        "oi_observation_date": oi_dates.last(),
        "oi_available_at": oi_known.last(),
        "iv_as_of": if atm["value"].is_null() { &Value::Null } else { &snapshot["as_of"] },
        "greeks_source": (!greeks.is_empty()).then_some(&greeks),
        "contracts_total": count("contracts_total"),
        "contracts_eligible": count("contracts_eligible"),
        "contracts_filtered": count("contracts_filtered"),
        "long_dated_eligible_contracts": count("contracts_eligible"),
        "iv_eligible_contracts": count("iv_eligible_contracts"),
        "oi_eligible_contracts": count("oi_eligible_contracts"),
        "delta_oi_eligible_contracts": count("delta_oi_eligible_contracts"),
        "vega_oi_eligible_contracts": count("vega_oi_eligible_contracts"),
        "coverage": oi_coverage,
        "metric_coverage": eligibility["metric_coverage"],
        "filtered_reasons": eligibility["filtered_reasons"],
        "stale_fields": if truthy(&eligibility["filtered_reasons"]["stale_quote"]) { json!(["quotes"]) } else { json!([]) },
        "missing_fields": missing,
        "revision_status": revisions.last().map_or("NOT_REPORTED", String::as_str),
        "history_status": "INSUFFICIENT_HISTORY",
        "historical_snapshot_count": 0,
        "distinct_oi_session_count": i64::from(has_oi && observed.is_some()),
        "verified_iv_session_count": 0,
        "verified_oi_session_count": 0,
        "current_oi_session_identity": observed,
        "venue_coverage": null, "participant_coverage": null, "provider_scope": null,
        "venues_observed": [],
    });
    let coverage = merge(
        &json!({
            "history_count": 0, "minimum_history": minimum_history,
            "history_status": "INSUFFICIENT_HISTORY",
            "verified_iv_session_count": 0, "verified_oi_session_count": 0,
            "historical_rows_excluded_missing_spot": 0, "expansion_support_count": 0,
            "minimum_independent_expansion_signals": minimum_support,
            "minimum_persistent_observations": persistence,
            "minimum_directional_coverage": num(&rules["minimum_directional_coverage"]).unwrap_or(1.0),
            "minimum_directional_records": whole("minimum_directional_records", 2),
            "minimum_directional_persistence_sessions": sessions,
            "directional_persistence_observations": 0,
            "directional_window_count": 0, "verified_directional_session_count": 0,
            "positive_directional_persistence": false,
            "negative_directional_persistence": false,
            "directional_windows": [], "positive_persistence": false,
        }),
        long_dated["total"].clone(),
    );
    let calibration = json!("HEURISTIC_UNCALIBRATED");
    let mut report = json!({
        "status": status,
        "reason": match status {
            "PARTIAL" => Some("INSUFFICIENT_OI_COVERAGE"),
            "UNAVAILABLE" => Some("INSUFFICIENT_COVERAGE"),
            _ => None,
        },
        "data_mode": mode,
        "expansion": {"5d": change, "20d": change, "60d": change},
        "atm_1y_iv": atm["value"],
        "nearest_atm_iv": atm["nearest_atm_iv"],
        "nearest_expiry_dte": atm["nearest_expiry_dte"],
        "distance_from_1y_days": atm["distance_from_1y_days"],
        "atm_1y_iv_details": atm,
        "iv_momentum": {"5d": null, "20d": null, "60d": null},
        "relative_iv_momentum_20d": null,
        "relative_iv_benchmark": null,
        "relative_iv_benchmark_type": null,
        "relative_iv_benchmark_as_of": null,
        "relative_iv_benchmark_coverage": null,
        "opening_directional_delta_shares": null,
        "opening_directional_delta": no_directional("delta"),
        "opening_directional_vega": no_directional("vega"),
        "opening_directional_vega_usd_per_vol_point": null,
        "regime": regime,
        "quality": if status == "UNAVAILABLE" {
            "INSUFFICIENT_COVERAGE"
        } else if oi_coverage < 1.0 {
            "PARTIAL_COVERAGE"
        } else {
            "FULL_COVERAGE"
        },
        "directional_interpretation": null,
        "hedging_evidence": {
            "volatility_demand_signal_count": 0,
            "minimum_required": hedging_signals,
            "clean_directional_accumulation": false,
            "is_bearish_forecast": false,
        },
        "price_options_matrix": {
            "price_regime": price, "options_regime": regime,
            // Only observed accumulation, unwind or quiet states map elsewhere.
            "state": "MIXED_WATCH",
        },
        "breadth": {
            "value": null, "numerator": 0, "denominator": 0, "excluded_missing_coverage": 0,
            "input_record_count": 0, "eligible_universe_record_count": 0, "universe_type": null,
            "status": "PROVIDER_REQUIRED",
            "reason": "real eligible sector options universe was not supplied",
            "eligible_count": 0, "qualifying_count": 0, "coverage": null,
            "excluded_missing_data": 0,
        },
        "lead_days": {
            "value": null, "status": "NOT_IMPLEMENTED",
            "reason": "No persisted PIT episode store was supplied.",
            "match_count": 0, "observation_count": 0, "matches": [], "cutoff": snapshot["as_of"],
            "method": "TRADING_DAYS_OPTIONS_TRANSITION_TO_LATER_PRICE_TRANSITION",
        },
        "coverage": coverage,
        "diagnostics": diagnostics,
        "calibration_status": get_or(rules, "calibration_status", &calibration),
        "interpretation_limit": "Public OI can emit POSITIONING_BUILDING, never confirmed accumulation/distribution; HEDGING_DOMINATED means risk transfer/protection rather than a bearish forecast; directional claims require provider Open-Close data.",
        "long_dated": long_dated,
    });
    crate::directional::apply(&mut report, snapshot, rules);
    crate::history::forward(&mut report, snapshot, rules)?;
    crate::benchmarks::forward(&mut report, snapshot);
    if !snapshot["options_lead_days_history"].is_null() {
        report["lead_days"] =
            crate::episodes::lead_days(&snapshot["options_lead_days_history"], &snapshot["as_of"])?;
    }
    Ok(report)
}

pub(crate) fn latest_day(contracts: &[Value]) -> Option<String> {
    let days = contracts.iter().filter_map(|c| {
        let day = first(&[
            &c["oi_observation_date"],
            &c["open_interest_observation_date"],
        ]);
        (!day.is_null()).then(|| string(&day).chars().take(10).collect::<String>())
    });
    days.max()
}
