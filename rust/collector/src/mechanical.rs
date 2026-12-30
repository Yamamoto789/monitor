//! Orchestrate an SPX mechanical refresh with explicit degradation. Persist and
//! archive only freshly computed scores. Stale results never overwrite history.
use crate::{
    archive,
    calendar::{Calendar, Stamp, iso},
    daily, files,
};
use anyhow::Result;
use chrono::Utc;
use serde_json::{Value, json};
use std::path::Path;

const SNAPSHOT: &str = "runtime/mechanical_flow_last_success.json";

pub fn last_success(root: &Path) -> Option<Value> {
    let mut snapshot = files::read_json(&root.join(SNAPSHOT)).ok()?;
    if snapshot["cta"].as_object().is_none_or(|cta| cta.is_empty()) {
        return None;
    }
    if let Some(indicators) = snapshot
        .get_mut("data_quality")
        .and_then(|q| q.get_mut("indicators"))
        .and_then(Value::as_array_mut)
    {
        for item in indicators {
            if matches!(
                item["indicator"].as_str(),
                Some("Momentum 2.0" | "Momentum 3.0")
            ) {
                item["indicator"] = json!("Momentum");
            }
        }
    }
    Some(snapshot)
}

fn warn(report: &mut Value, message: &str) {
    if !report["warnings"].is_array() {
        report["warnings"] = json!([]);
    }
    report["warnings"]
        .as_array_mut()
        .unwrap()
        .push(json!(message));
}

fn unavailable(previous: Value, error: &str, now: Stamp) -> Value {
    if previous.is_null() {
        return json!({"schema_version":"mechanical-flow/1.0","status":"UNAVAILABLE","reason":error,
            "warnings":["Upstream public proxy is unavailable; no neutral value was substituted."]});
    }
    let mut result = previous;
    result["status"] = json!("DEGRADED_STALE_FALLBACK");
    result["live_refresh_failed_at"] = json!(iso(now));
    result["live_refresh_error"] = json!(error);
    result["stale_fallback"] = json!(true);
    result["current_mechanical_state"] = json!({"state":"UNAVAILABLE","score":null});
    result["cross_strategy_evidence"] = json!({});
    for key in ["scenarios", "conditional_amplification", "cta_scenarios"] {
        result[key] = json!([]);
    }
    result["momentum_rotation"] = json!({"status":"UNAVAILABLE","reason":"Stale fallback"});
    result["confidence"] = json!({});
    if !result["data_quality"].is_object() {
        result["data_quality"] = json!({});
    }
    let quality = &mut result["data_quality"];
    quality["status"] = json!("DEGRADED_STALE_FALLBACK");
    if let Some(indicators) = quality.get_mut("indicators").and_then(Value::as_array_mut) {
        indicators.retain(Value::is_object);
        for row in indicators {
            row["status"] = json!("STALE_FALLBACK");
            row["stale"] = json!(true);
            row["age_days"] = Value::Null;
            row["score"] = Value::Null;
            row["effective_weight_multiplier"] = json!(0);
        }
    }
    warn(
        &mut result,
        "Live refresh failed; the last successful real snapshot is shown and explicitly marked stale.",
    );
    result
}

fn persist(root: &Path, report: &mut Value, db: Option<&Path>) {
    let Some(score) = report["current_mechanical_state"]["score"].as_f64() else {
        return;
    };
    if !(0.0..=100.0).contains(&score) || report["stale_fallback"] == true {
        return;
    }
    if files::atomic(&root.join(SNAPSHOT), report).is_err() {
        report["status"] = json!("DEGRADED");
        report["data_quality"]["status"] = json!("DEGRADED");
        warn(report, "Snapshot not saved: local storage unavailable");
    }
    let archive_result = match db {
        Some(path) => archive::local(path, report),
        None => archive::data_dir(root)
            .and_then(|dir| archive::local(&dir.join("research.sqlite3"), report)),
    };
    if archive_result.is_err() {
        warn(report, "Local archive unavailable: storage error");
    }
}

fn etf_view(dataset: &Value) -> Value {
    if !dataset.is_object() {
        return json!({"status":"UNAVAILABLE","reason":"Missing leveraged ETF data"});
    }
    let mut view = monitor_leverage::leveraged_etf_view(dataset, "SPX");
    if view["methodology"].as_object().is_none_or(|v| v.is_empty())
        && let Ok(Some(mut agent)) = monitor_leverage::project(
            "/api/v1/leverage/agent.json",
            &Default::default(),
            &Value::Null,
        )
    {
        view["methodology"] = agent["methodology"].take();
    }
    view
}

pub fn load_with(
    root: &Path,
    leverage: Value,
    dataset: Value,
    histories: Value,
    warnings: Vec<String>,
    now: Stamp,
) -> Result<Value> {
    load_with_target(root, leverage, dataset, histories, warnings, now, None)
}

fn load_with_target(
    root: &Path,
    leverage: Value,
    dataset: Value,
    histories: Value,
    warnings: Vec<String>,
    now: Stamp,
    db: Option<&Path>,
) -> Result<Value> {
    let calendar = Calendar::load(root)?;
    let previous = last_success(root).unwrap_or_default();
    let mut request = json!({"op":"snapshot","now":iso(now),"as_of":calendar.completed(now)?,"warnings":warnings});
    request["histories"] = histories;
    request["leverage"] = leverage;
    request["etf"] = etf_view(&dataset);
    request["previous_snapshot"] = previous;
    let mut result = match monitor_models::evaluate(request) {
        Ok(mut report) => {
            persist(root, &mut report, db);
            report
        }
        Err(reason) => unavailable(last_success(root).unwrap_or_default(), &reason, now),
    };
    result["symbol"] = json!("SPX");
    Ok(result)
}

pub fn load(root: &Path, leverage: Value, dataset: Value) -> Result<Value> {
    load_to(root, leverage, dataset, None)
}

fn load_to(root: &Path, leverage: Value, dataset: Value, db: Option<&Path>) -> Result<Value> {
    let cutoff = Calendar::load(root)?.completed(Utc::now())?;
    let (histories, warnings) = daily::histories(monitor_models::symbols(), cutoff);
    load_with_target(root, leverage, dataset, histories, warnings, Utc::now(), db)
}

pub fn refresh(root: &Path) -> Result<Value> {
    refresh_to(root, None)
}

pub(crate) fn refresh_to(root: &Path, db: Option<&Path>) -> Result<Value> {
    let query = std::collections::HashMap::from([
        ("market".into(), "US_EQUITY".into()),
        ("symbol".into(), "SPX".into()),
    ]);
    let leverage = monitor_sources::handle(root, "/api/options/leverage-series", &query)
        .ok()
        .flatten()
        .unwrap_or_else(
            || json!({"status":"UNAVAILABLE","provider_errors":["Leverage series unavailable"]}),
        );
    let inputs = if db.is_some() {
        monitor_leverage::load_for_research(root)
    } else {
        monitor_leverage::load_live(root, None)
    };
    let dataset = match inputs {
        Ok(Some(data)) => data,
        Ok(None) | Err(_) => Value::Null,
    };
    load_to(root, leverage, dataset, db)
}
