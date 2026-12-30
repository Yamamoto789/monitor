//! Offline JSON-in / JSON-out evaluator. No implicit history, cache or live fetch.
use serde_json::{Value, json};
use std::{io, path::Path};
fn main() -> Result<(), String> {
    let root = std::env::args_os().nth(1).unwrap_or_else(|| ".".into());
    let input: Value = serde_json::from_reader(io::stdin().lock()).map_err(|e| e.to_string())?;
    let out = match input["operation"].as_str().unwrap_or("snapshot") {
        "snapshot" => monitor_macro::build_macro_snapshot(Path::new(&root), &input)?,
        "provider_snapshot" => {
            let mut pool = monitor_macro::providers::ProviderPool::default();
            let as_of = input["as_of"].as_str().ok_or("Missing as_of")?;
            let sources = input["providers"].clone();
            let budget = std::time::Duration::from_secs(5);
            let supplied =
                pool.collect(as_of, budget, budget, move |id, _| match sources.get(id) {
                    Some(value) if value.is_string() => Err(value.as_str().unwrap().to_owned()),
                    Some(value) => Ok(value.clone()),
                    None => Err(format!("{id} unavailable")),
                });
            monitor_macro::build_macro_snapshot(Path::new(&root), &supplied)?
        }
        "hash" => json!(monitor_macro::history::input_snapshot_hash(&input)),
        "cross_regime" => monitor_macro::cross_regime(
            input["mechanical_score"].as_f64(),
            input["macro_score"].as_f64(),
            &input["thresholds"],
        ),
        "api" => {
            let query: std::collections::HashMap<String, String> =
                serde_json::from_value(input["query"].clone()).map_err(|e| e.to_string())?;
            if query
                .get("fetch")
                .is_some_and(|v| matches!(v.to_ascii_lowercase().as_str(), "no" | "0" | "false"))
            {
                monitor_macro::handle(Path::new(&root), "/api/options/macro-liquidity", &query)?
                    .unwrap_or(Value::Null)
            } else {
                Value::Null
            }
        }
        _ => return Err("Unknown operation".into()),
    };
    serde_json::to_writer(io::stdout().lock(), &out).map_err(|e| e.to_string())
}
