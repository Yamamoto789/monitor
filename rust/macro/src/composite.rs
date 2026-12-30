//! Independent aggregate, cross-regime matrix and API adapter.
use crate::{components, core::*, history, yen};
use serde_json::{Value as V, json};
use std::{
    collections::HashMap,
    fs,
    path::{Path, PathBuf},
    sync::Mutex,
    time::{Duration, Instant},
};

pub fn cross_regime(mechanical: Option<f64>, score: Option<f64>, thresholds: &V) -> V {
    let (Some(a), Some(b)) = (mechanical, score) else {
        return json!({
            "state": NA,
            "mechanical_score": mechanical,
            "macro_score": score,
            "reason": "Both independent scores are required"
        });
    };
    let defaults = json!({"mechanical_high": 50, "macro_high": 50});
    let t = if fields(thresholds).next().is_some() {
        thresholds
    } else {
        &defaults
    };
    let state = match (
        a >= num(&t["mechanical_high"]).unwrap_or(50.),
        b >= num(&t["macro_high"]).unwrap_or(50.),
    ) {
        (true, true) => "CASCADE RISK",
        (true, false) => "FLOW FRAGILE",
        (false, true) => "MACRO STRESS",
        _ => "NORMAL",
    };
    json!({
        "state": state,
        "mechanical_score": a,
        "macro_score": b,
        "thresholds": t,
        "semantics": "Two-dimensional state matrix; not a probability or direction forecast."
    })
}
fn config(root: &Path, name: &str, embedded: &str) -> Result<V, String> {
    let path = root.join("config").join(name);
    let raw = match fs::read_to_string(path) {
        Ok(s) => s,
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => embedded.to_owned(),
        Err(e) => return Err(e.to_string()),
    };
    serde_json::from_str(&raw).map_err(|e| format!("{name}: {e}"))
}
fn diagnostics(name: &str, x: &V, providers: &V, base: &V, effective: &V) -> V {
    let deps: &[&str] = match name {
        "funding_stress" => &["fred", "nyfed_srf"],
        "volatility_term" => &["cboe_volatility"],
        "yen_carry" => &["fred", "japan_rates"],
        _ => &["fred"],
    };
    let success = deps
        .iter()
        .filter_map(|k| providers[*k]["last_success"].as_str())
        .filter(|x| !x.is_empty())
        .max();
    let errors = deps
        .iter()
        .filter_map(|k| providers[*k]["last_fetch_error"].as_str())
        .filter(|x| !x.is_empty())
        .collect::<Vec<_>>();
    let error = (!errors.is_empty()).then(|| errors.join("; "));
    json!({
        "status": x["status"],
        "availability": x["availability"],
        "raw_score": x["score"],
        "direction": x["direction"],
        "completeness": x["completeness"],
        "freshness": x["freshness"],
        "source_quality": x.get("source_quality_score").unwrap_or(&x["source_quality"]),
        "input_counts": x["input_counts"],
        "missing_inputs": x["missing_inputs"],
        "stale_inputs": x["stale_inputs"],
        "calibration": x["heuristic_status"],
        "base_weight": base,
        "effective_weight": effective,
        "provider": x["source"],
        "observation_date": x["observation_date"],
        "latest_observation": x["observation_date"],
        "published_at": x["published_at"],
        "available_at": time(x),
        "publication_quality": x["publication_quality"],
        "last_success": success,
        "last_fetch_error": error,
        "last_error": error
    })
}
fn quality_factor(x: &V) -> f64 {
    if let Some(v) = num(&x["source_quality"]) {
        return if v > 1. { v / 100. } else { v };
    }
    if let Some(v) = num(&x["confidence"]["source_quality"]) {
        return v / 100.;
    }
    let src = s(&x["source"]);
    if ["Federal", "Cboe", "New York"]
        .iter()
        .any(|k| src.contains(k))
    {
        1.
    } else if !src.is_empty() {
        0.75
    } else {
        0.6
    }
}
fn aggregate(items: &V, config: &V, providers: &V, warnings: &mut Vec<V>) -> Result<V, String> {
    let base = &config["composite_weights"];
    let (mut raw, mut factors, mut details, mut diagnostics_map) =
        (json!({}), json!({}), json!({}), json!({}));
    let (mut qualities, mut eligible, mut freshness_terms) = (vec![], vec![], vec![]);
    if fields(base).count() != fields(items).count() {
        return Err("Invalid macro composite weights".into());
    }
    for (k, x) in fields(items) {
        let w = num(&base[k]).ok_or_else(|| format!("Missing weight for {k}"))?;
        let avail = if x["score"].is_number() { 1. } else { 0. };
        let complete = f(&x["completeness"]) / 100.;
        let quality = quality_factor(x);
        let fresh = if x["status"] == NA {
            Some(0.)
        } else {
            qualities.push(quality);
            num(&x["freshness"]["score"]).map(|v| v / 100.)
        };
        let coverage = w * avail * complete;
        eligible.push(coverage);
        freshness_terms.push(coverage * fresh.unwrap_or_default());
        let effective = coverage * fresh.unwrap_or_default() * quality;
        raw[k] = x["score"].clone();
        factors[k] = json!(effective);
        details[k] = json!({
            "configured_weight": base[k],
            "base_weight": base[k],
            "effective_weight_unnormalized": effective,
            "availability_multiplier": avail,
            "raw_score": x["score"],
            "freshness_multiplier": fresh,
            "completeness_multiplier": complete,
            "source_quality_multiplier": quality,
            "adjusted_score": x["score"]
        });
    }
    let (mut score, mut weights) = weighted(&raw, &factors);
    weights["configured_weights"] = base.clone();
    weights["effective_base_weights"] = factors;
    let total = sum(fields(base).map(|(_, v)| f(v)));
    let denominator = sum(eligible);
    let coverage = if total != 0. { denominator / total } else { 0. };
    let fresh = (denominator != 0.).then(|| sum(freshness_terms) / denominator);
    let quality = mean(&qualities);
    let min =
        num(&config["minimum_effective_coverage"]).ok_or("Missing minimum_effective_coverage")?;
    if coverage < min {
        score = None;
        warnings.push(json!(format!(
            "Effective coverage below {:.0}%, aggregate withheld.",
            min * 100.
        )));
    }
    for (k, x) in fields(items) {
        let effective = &weights["effective_weights"][k];
        details[k]["effective_weight"] = effective.clone();
        diagnostics_map[k] = diagnostics(k, x, providers, &base[k], effective);
    }
    let count = fields(items).count();
    Ok(json!({
        "status": status(qualities.len()==count,!qualities.is_empty()),
        "score": score,
        "level": level(score),
        "weights": weights,
        "raw_component_scores": raw,
        "component_weighting": details,
        "data_diagnostics": {"providers": providers, "components": diagnostics_map, "warnings": warnings},
        "confidence": {
            "data_coverage": coverage*100.,
            "minimum_effective_coverage": min*100.,
            "raw_component_coverage": qualities.len() as f64/count as f64*100.,
            "effective_weighted_coverage": coverage*100.,
            "data_freshness": fresh.map(|x|x*100.),
            "source_quality": quality.map(|x|x*100.),
            "model_validation": "UNAVAILABLE_PENDING_POINT_IN_TIME_BACKTEST",
            "dealer_sign_confidence": "NOT_APPLICABLE",
            "overall_confidence": 100.*coverage*fresh.unwrap_or_default()*quality.unwrap_or_default(),
            "method": "Effective weighted coverage times freshness times source quality."
        }
    }))
}

/// Evaluate supplied normalized observations, without fetching or capturing.
pub fn build_macro_snapshot(root: &Path, input: &V) -> Result<V, String> {
    let cfg = config(
        root,
        "macro_liquidity_params.json",
        include_str!("../../../config/macro_liquidity_params.json"),
    )?;
    let yen_cfg = config(
        root,
        "yen_carry_params.json",
        include_str!("../../../config/yen_carry_params.json"),
    )?;
    let holidays = config(
        root,
        "market_holidays.json",
        include_str!("../../../config/market_holidays.json"),
    )?;
    let closed = &holidays["US_EQUITY"]["closed"];
    let generated = now();
    let t = if s(&input["as_of"]).is_empty() {
        generated
    } else {
        timestamp(s(&input["as_of"]))?
    };
    let mut warnings = list(&input["warnings"]).to_vec();
    let mut providers = input["provider_health"]
        .as_object()
        .cloned()
        .map(V::Object)
        .unwrap_or(json!({}));
    let srf = &input["srf_rows"];
    if providers["nyfed_srf"].is_null() {
        providers["nyfed_srf"] = if srf.is_null() {
            json!({"status": NA, "observations": 0, "reason": "Public fetch disabled"})
        } else {
            json!({"status": "SUPPLIED", "observations": list(srf).len()})
        };
    } else {
        providers["nyfed_srf"]["source"] = json!("Federal Reserve Bank of New York");
        providers["nyfed_srf"]["observations"] =
            json!(list(srf).iter().filter(|r| r["status"] == OK).count());
    }
    let japan = &input["japan"];
    let health = &japan["provider_health"];
    let errors = if japan.is_null() {
        json!({"provider": "Public fetch disabled"})
    } else {
        health.get("errors").cloned().unwrap_or(json!({}))
    };
    let jp = json!({
        "upstream_status": health["status"].as_str().or_else(||japan["status"].as_str()).unwrap_or(NA),
        "available_series": health["available_series"].as_u64().unwrap_or(0),
        "configured_series": health["configured_series"].as_u64().unwrap_or(6),
        "errors": errors
    });
    providers["japan_rates"] = if providers["japan_rates"].is_object() {
        extend(providers["japan_rates"].clone(), jp)
    } else {
        jp
    };
    let mut data = Series::new();
    for (key, r) in fields(&input["series"]) {
        data.insert(key.clone(), pit(r, t)?);
    }
    for key in ["boj_policy", "tonar", "jp2y", "jp5y", "jp10y", "jp30y"] {
        let id = key.to_uppercase();
        let r = &japan[key];
        if japan.is_null() {
            data.remove(&id);
        } else if r.is_array() {
            data.insert(id, pit(r, t)?);
        } else if r.is_object() {
            data.insert(id, pit(&json!([r]), t)?);
        }
    }
    let items = json!({
        "funding_stress": components::funding(&data,&pit(srf,t)?,t),
        "reserve_scarcity": components::reserves(&data),
        "fed_liquidity_proxy": components::fed(&data),
        "volatility_term": components::volatility(&input["volatility"],t)?,
        "rates_stress": components::rates(&data),
        "dollar_stress": components::dollar(&data)?,
        "yen_carry": yen::calculate(&data,&yen_cfg,t.date_naive(),closed,list(&input["yen_history"]),&input["portfolio"])?
    });
    let result = aggregate(&items, &cfg, &providers, &mut warnings)?;
    let score = num(&result["score"]);
    let reference =
        history::session_reference(list(&input["macro_history"]), t.date_naive(), 5, closed);
    let delta = score.zip(reference).map(|(a, b)| a - b);
    let change = score
        .zip(num(&input["previous_score"]))
        .map(|(a, b)| a - b)
        .or(delta);
    let mut method = method("build_macro_snapshot");
    method["configured_weights"] = cfg["composite_weights"].clone();
    Ok(extend(
        result,
        json!({
            "schema_version": "macro-liquidity/1.0",
            "generated_at": iso(generated),
            "as_of": iso(t),
            "as_of_timestamp": iso(t),
            "cross_regime_thresholds": cfg["cross_regime_thresholds"],
            "name": "Macro Liquidity & Funding Stress",
            "direction": trend(delta,0.5,-0.5),
            "score_change": change,
            "score_change_5d": delta,
            "score_semantics": "HEURISTIC_UNCALIBRATED_NOT_A_PROBABILITY",
            "components": items,
            "inflation_context": components::inflation(&data),
            "methodology": method,
            "reference_lines": cfg["reference_lines"],
            "reference_line_disclaimer": cfg["reference_line_disclaimer"],
            "point_in_time_policy": "Every component filters published_at <= as_of; unavailable publication timing excludes the observation.",
            "warnings": warnings,
            "limitations": [
                "Macro Stress is independent from Internal Mechanical Risk and is not folded into its headline score.",
                "FRED CSV fallback uses conservative release-lag metadata and is not claimed as an ALFRED vintage.",
                "MOVE and cross-currency basis remain unavailable unless a licensed provider supplies timestamped observations.",
                "All component and composite scores remain heuristic until production point-in-time histories are validated."
            ]
        }),
    ))
}

fn load_snapshot(root: &Path, file: &Path, mut params: V, live: bool) -> Result<V, String> {
    let mut history = history::load(file);
    if let Ok(h) = &history {
        params["macro_history"] = json!(history::daily_history(list(&h["macro_score_history"])));
        params["yen_history"] = json!(history::daily_history(list(&h["yen_carry_score_history"])));
    }
    let mut snapshot = build_macro_snapshot(root, &params)?;
    let mut captured = false;
    if live && history.is_ok() {
        match history::capture_live(file, &snapshot) {
            Ok(true) => {
                captured = true;
                history = history::load(file);
                if let Ok(h) = &history {
                    params["macro_history"] =
                        json!(history::daily_history(list(&h["macro_score_history"])));
                    params["yen_history"] =
                        json!(history::daily_history(list(&h["yen_carry_score_history"])));
                }
            }
            Ok(false) => {}
            Err(e) => history = Err(e),
        }
    }
    if let Err(e) = history {
        snapshot["warnings"]
            .as_array_mut()
            .unwrap()
            .push(json!(format!("History preserved: {e}")));
        snapshot["data_diagnostics"]["warnings"] = snapshot["warnings"].clone();
    }
    snapshot["score_history"] = json!({
        "storage": "persistent_live_daily_capture",
        "macro_observations": list(&params["macro_history"]).len(),
        "yen_carry_observations": list(&params["yen_history"]).len(),
        "captured": captured,
        "retroactive_rebuild": false
    });
    Ok(snapshot)
}
struct Cache {
    root: PathBuf,
    file: PathBuf,
    at: Instant,
    value: V,
}
static OFFLINE: Mutex<Option<Cache>> = Mutex::new(None);
static LIVE: Mutex<Option<Cache>> = Mutex::new(None);

pub fn handle(
    root: &Path,
    path: &str,
    query: &HashMap<String, String>,
) -> Result<Option<V>, String> {
    if path != "/api/options/macro-liquidity" {
        return Ok(None);
    }
    let error = "mechanical_score must be finite and between 0 and 100";
    let score = query
        .get("mechanical_score")
        .map(|x| x.trim().parse::<f64>().map_err(|_| error.to_string()))
        .transpose()?;
    if score.is_some_and(|v| !(0.0..=100.).contains(&v)) {
        return Err(error.into());
    }
    let live = !query
        .get("fetch")
        .is_some_and(|x| matches!(x.to_ascii_lowercase().as_str(), "0" | "false" | "no"));
    let file = std::env::var_os("MACRO_SCORE_HISTORY_PATH")
        .filter(|x| !x.is_empty())
        .map(PathBuf::from)
        .unwrap_or_else(|| root.join("runtime/macro_score_history.json"));
    // SnapshotCache caps UNAVAILABLE responses at 30s, including fetch=false.
    let mut guard = (if live { &LIVE } else { &OFFLINE })
        .lock()
        .map_err(|e| e.to_string())?;
    if guard.as_ref().is_none_or(|c| {
        c.root != root
            || c.file != file
            || c.at.elapsed()
                >= Duration::from_secs(if c.value["status"] == NA { 30 } else { 1800 })
    }) {
        let params = if live {
            crate::live::collect()?
        } else {
            json!({})
        };
        let value = load_snapshot(root, &file, params, live)?;
        *guard = Some(Cache {
            root: root.to_owned(),
            file,
            at: Instant::now(),
            value,
        });
    }
    let mut result = guard.as_ref().unwrap().value.clone();
    drop(guard);
    result["cross_regime"] = cross_regime(
        score,
        num(&result["score"]),
        &result["cross_regime_thresholds"],
    );
    Ok(Some(result))
}
