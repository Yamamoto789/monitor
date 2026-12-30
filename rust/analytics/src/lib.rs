//! Option analytics for one normalized chain snapshot.
//!
//! The input is the object produced by the reference `normalize_options_chain`.
//! Provider observations are optional root fields. The host resolves provider requests
//! and loads persisted episode records before calling the calculation.

mod benchmarks;
pub mod calendar;
mod directional;
pub mod dte;
pub mod earnings;
mod episodes;
pub mod exposure;
mod history;
pub mod intelligence;
pub mod intraday;
pub mod levels;
pub mod metrics;
pub mod py;
pub mod signals;
pub mod snapshot;
pub mod surface;
mod tape;

use calendar::{Calendar, aware_iso, isoformat, stamp, utc_offset, utc_z};
use chrono::{DateTime, Utc};
use dte::Scope;
use py::{first, merge, num, rows, string, text, truthy};
use serde_json::{Value, json};
use std::{collections::HashMap, path::Path};

pub type Result<T> = std::result::Result<T, String>;

pub fn config(root: &Path, name: &str) -> Result<Value> {
    let path = root.join("config").join(name);
    let body = std::fs::read_to_string(&path).map_err(|e| format!("config/{name}: {e}"))?;
    serde_json::from_str(&body).map_err(|e| format!("config/{name}: {e}"))
}

/// Provider records whose analytics stay on the original path when supplied.
const PROVIDER_FIELDS: [&str; 2] = ["pit_episode_store", "pit_episode_store_path"];

fn supported(normalized: &Value, query: &HashMap<String, String>, params: &Value) -> bool {
    let asked = |k: &str| query.get(k).is_some_and(|v| !v.is_empty());
    let source = query.get("source").map(String::as_str);
    let pit_mode = text(&normalized["pit_mode"], "LIVE_DESCRIPTIVE").to_uppercase();
    !asked("trade_provider")
        && !asked("playbook")
        && source != Some("demo")
        && normalized["context"]["source"] != "demo"
        && matches!(
            pit_mode.as_str(),
            "" | "LIVE_DESCRIPTIVE" | "STRICT_RESEARCH_PIT"
        )
        && !PROVIDER_FIELDS.iter().any(|k| truthy(&normalized[*k]))
        && surface::single_snapshot_rules(params)
}

/// Live analysis evaluated now. `Ok(None)` requests the original provider path.
///
/// Recognized query keys are `source`, `dealer_model`, `trade_provider` and the
/// DTE aliases (`expiration`, `dte_bucket`, `dte`, `min_dte`, `max_dte`).
pub fn analyze(
    root: &Path,
    normalized: &Value,
    query: &HashMap<String, String>,
) -> Result<Option<Value>> {
    analyze_at(root, normalized, query, Some(Utc::now()))
}

/// Analysis at a fixed instant; `None` evaluates at the snapshot's own timestamp.
pub fn analyze_at(
    root: &Path,
    normalized: &Value,
    query: &HashMap<String, String>,
    evaluated: Option<DateTime<Utc>>,
) -> Result<Option<Value>> {
    // A normalized chain names its resolved provider; the query is only a fallback.
    let asked = query.get("source").filter(|s| !s.is_empty());
    if let Some(source) = asked.filter(|_| !truthy(&normalized["context"]["source"])) {
        let mut named = normalized.clone();
        named["context"] = merge(&normalized["context"], json!({"source": source}));
        return analyze_at(root, &named, query, evaluated);
    }
    let intelligence_params = config(root, "options_intelligence_params.json")?;
    if !supported(normalized, query, &intelligence_params) {
        return Ok(None);
    }
    for field in ["symbol", "market", "timestamp"] {
        if normalized[field].as_str().is_none_or(str::is_empty) {
            return Err(format!("normalized {field} is required"));
        }
    }
    let spot = num(&normalized["underlying_price"]).filter(|p| *p > 0.0);
    let spot = spot.ok_or("underlying_price must be a positive numeric analysis price")?;
    if !normalized["options"].is_array() {
        return Err("normalized options must be a list".into());
    }
    let calendar = Calendar::load(root, text(&normalized["market"], "US_EQUITY"))?;
    let buckets = dte::buckets(root);
    let requested = query
        .get("dealer_model")
        .map(String::as_str)
        .filter(|m| !m.is_empty());
    let scope = dte::query_scope(query)?;
    let selected = dte::scope_chain(normalized, &scope, &calendar, &buckets)?;
    let exposure_params = config(root, "exposure_params.json")?;
    let level_params = config(root, "levels_params.json")?;
    let expose = |chain: &Value| exposure::compute(chain, &exposure_params, requested, &calendar);
    let whole = selected["dte_scope"]["mode"] == "all";

    let metrics = metrics::compute(&selected, &config(root, "metrics_params.json")?, &calendar)?;
    let scoring = config(root, "scoring_weights.json")?;
    let options = rows(&selected["options"]);
    let scored = signals::score_contracts(options, &scoring)?;
    let signals = signals::generate(&scored, &scoring);
    let matrix = signals::matrix(options, &metrics["tail_activity_by_expiration"], &scored);
    let summary = metrics::summary(
        &selected,
        &metrics,
        &signals,
        &config(root, "summary_params.json")?,
    );
    let exposure = expose(&selected)?;
    let levels = levels::build(&selected, &exposure, &level_params, &calendar)?;
    // Session probabilities and bucket context always use the full active chain.
    let full = if whole {
        None
    } else {
        let chain = dte::scope_chain(normalized, &Scope::All, &calendar, &buckets)?;
        let exposure = expose(&chain)?;
        let levels = levels::build(&chain, &exposure, &level_params, &calendar)?;
        Some((chain, exposure, levels))
    };
    let (chain, chain_exposure, chain_levels) = full
        .as_ref()
        .map_or((&selected, &exposure, &levels), |(c, e, l)| (c, e, l));
    let dte_buckets = if normalized["pit_mode"] == "STRICT_RESEARCH_PIT" {
        let snapshot = snapshot::build(chain, 300.0)?;
        let sanitized = dte::with_options(chain, rows(&snapshot["contracts"]).to_vec(), None);
        dte::summarize(&sanitized, &expose(&sanitized)?, &calendar, &buckets)?
    } else {
        dte::summarize(chain, chain_exposure, &calendar, &buckets)?
    };
    let mut intelligence = intelligence::build_with_classifier(
        &selected,
        &exposure,
        &exposure_params,
        &intelligence_params,
        &config(root, "classify_params.json")?,
        &calendar,
    )?;

    let timestamp = text(&normalized["timestamp"], "");
    let context = &normalized["context"];
    let source = match first(&[&context["source"]]) {
        Value::Null => "snapshot".into(),
        source => string(&source),
    };
    let observed = stamp(timestamp, Some("UTC"))?.to_utc();
    let intraday_params = config(root, "intraday_params.json")?;
    let quality = metrics::data_quality(
        &selected,
        &source,
        &intraday_params["data_quality"],
        evaluated.unwrap_or(observed),
    )?;
    let intraday = intraday::outlook(
        chain,
        chain_levels,
        &intraday_params,
        chain_exposure,
        &calendar,
    )?;
    let profile_context = json!({"intraday_outlook": {"range_90": intraday["range_90"]},
                                 "earnings": intelligence["earnings"]});
    let profile = levels::oi_profile(&selected, &level_params, &profile_context, &calendar)?;
    intelligence["oi_structure"] = profile.clone();
    let metadata = merge(&context["source_metadata"], json!({}));
    Ok(Some(json!({
        "schema_version": "2.0",
        "symbol": normalized["symbol"],
        "instrument_id": intelligence::instrument(normalized),
        "market": normalized["market"],
        "dte_scope": selected["dte_scope"],
        "dte_buckets": dte_buckets,
        "underlying_price": spot,
        "timestamp": timestamp,
        "provenance": {
            "source": source,
            "source_timestamp": timestamp,
            "computed_at": evaluated.map_or(timestamp.into(), utc_z),
            "analysis_mode": if evaluated.is_some() { "live" } else { "snapshot" },
            "engine": "options-intelligence",
            "analysis_price": metadata["analysis_price"],
            "source_metadata": metadata,
        },
        "data_quality": quality,
        "summary": summary,
        "assumptions_and_limits": [
            exposure["assumptions"],
            format!("結構分析 DTE scope：{}；日內概率模型使用完整 active chain。",
                string(&selected["dte_scope"]["label"])),
            "日內概率來自可重現的模型路徑，不代表保證或交易建議",
            "免費/延遲資料源的時間戳與缺漏會明確反映在 data_quality",
            intraday["session"]["calendar_limit"],
        ],
        "intraday_outlook": intraday,
        "metrics": metrics,
        "exposure": exposure,
        "options_intelligence": intelligence,
        "levels": levels,
        "oi_profile": profile,
        "matrix": matrix,
        "signals": signals,
    })))
}

/// Reprice one analyzed report after 1–6 elapsed intervals of up to 168 hours.
pub fn dte_scenarios(
    root: &Path,
    report: &Value,
    hours: &[f64],
    dealer_model: Option<&str>,
) -> Result<Value> {
    let valid = |h: &f64| h.is_finite() && *h > 0.0 && *h <= 168.0;
    if hours.is_empty() || hours.len() > 6 || !hours.iter().all(valid) {
        return Err("hours must contain 1–6 finite values in (0, 168]".into());
    }
    let shared = &report["options_intelligence"]["shared_snapshot"];
    if rows(&shared["contracts"]).is_empty() {
        return Ok(json!({"status": "UNAVAILABLE",
            "reason": "No eligible raw contracts for repricing", "scenarios": []}));
    }
    let calendar = Calendar::load(root, text(&report["market"], "US_EQUITY"))?;
    let params = config(root, "exposure_params.json")?;
    let model = dealer_model
        .filter(|m| !m.is_empty())
        .or_else(|| report["exposure"]["dealer_position_model"].as_str());
    let base = json!({"market": report["market"], "underlying_price": report["underlying_price"],
                      "market_params_used": shared["market_params_used"], "options": []});
    let price = |at: DateTime<Utc>, options: &[Value]| -> Result<(usize, Value)> {
        let mut active = Vec::new();
        for row in options {
            if calendar
                .info(at.fixed_offset(), &string(&row["expiration"]))?
                .active
            {
                active.push(row.clone());
            }
        }
        let count = active.len();
        let mut chain = dte::with_options(&base, active, None);
        chain["timestamp"] = json!(utc_offset(at));
        Ok((count, exposure::compute(&chain, &params, model, &calendar)?))
    };
    let start = stamp(text(&report["timestamp"], ""), Some("UTC"))?.to_utc();
    let options = rows(&shared["contracts"]);
    let (initial, baseline) = price(start, options)?;
    let net = num(&baseline["total_gex_usd_per_pct"]);
    let mut scenarios = Vec::new();
    let mut ordered = hours.to_vec();
    ordered.sort_by(f64::total_cmp);
    ordered.dedup();
    for hour in ordered.into_iter().filter(|_| net.is_some()) {
        let at = start + chrono::Duration::microseconds((hour * 3.6e9).round_ties_even() as i64);
        let (count, repriced) = price(at, options)?;
        let after = if count == 0 {
            Some(0.0)
        } else {
            num(&repriced["total_gex_usd_per_pct"])
        };
        scenarios.push(json!({
            "elapsed_hours": hour, "at": utc_offset(at),
            "status": if count == 0 {
                "ALL_EXPIRED"
            } else if after.is_some() {
                "AVAILABLE"
            } else {
                "UNAVAILABLE"
            },
            "remaining_contract_count": count, "expired_contract_count": initial - count,
            "net_gex_usd_per_pct": after,
            "change_from_baseline_usd_per_pct": after.zip(net).map(|(a, n)| a - n),
            "gamma_flip_level": repriced["gamma_flip_level"],
            "per_expiration": rows(&repriced["per_expiration"]),
        }));
    }
    Ok(json!({
        "status": if net.is_some() { "AVAILABLE" } else { "UNAVAILABLE" },
        "as_of": isoformat(start.fixed_offset()),
        "structural_scope": report["dte_scope"],
        "dealer_position_model": baseline["dealer_position_model"],
        "baseline_net_gex_usd_per_pct": net,
        "static_nearest_expiry_removal": baseline["opex_rolloff"],
        "clock": "ELAPSED_UTC_HOURS",
        "assumptions": [
            "Spot, per-contract IV, OI, interest rates, dividends and dealer sign are held fixed.",
            "Greeks are repriced at each future instant; contracts at/past expiry are removed.",
            "Calendar hours include closed sessions. This is not a forecast of IV, positions or price.",
        ],
        "scenarios": scenarios,
    }))
}

/// Normalize any supported timestamp value to a UTC instant string.
pub fn utc_timestamp(value: &Value, zone: Option<&str>) -> Result<Option<String>> {
    aware_iso(value, zone)
}
