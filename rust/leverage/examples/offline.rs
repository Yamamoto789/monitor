//! JSON via stdin. The caller must explicitly supply an isolated fixture root.
use monitor_leverage::*;
use serde_json::{Value, json};
use std::{env, io, path::Path};
fn main() {
    let dir = env::args().nth(1).expect("supply a fixture root");
    let root = Path::new(&dir);
    let req: Value = serde_json::from_reader(io::stdin().lock()).unwrap();
    let path = req["path"].as_str().unwrap_or_default();
    let query =
        serde_json::from_value(req.get("query").cloned().unwrap_or_else(|| json!({}))).unwrap();
    let result = match req["op"].as_str() {
        Some("episode") => detect_episode(
            req["rows"].as_array().unwrap(),
            req["key"].as_str().unwrap(),
            &req["config"],
        )
        .map(Some),
        Some("memory") => dataset_from_rows(
            root,
            req["rows"].as_array().unwrap(),
            req["as_of"].as_str(),
            &req["returns"],
        )
        .map(Some),
        Some("context") => market_context::derive_market_context(
            &req["history"],
            req["key"].as_str().unwrap(),
            req["fetched_at"].as_str().unwrap(),
            req["day"].as_str().unwrap(),
            req["completed_only"] == true,
        )
        .map(Some),
        Some("join") => Ok(Some(market_context::join_market_context(
            &req["row"],
            &req["context"],
        ))),
        Some("project") => project(path, &query, &req["dataset"]),
        Some("calculate") => {
            calculate_dataset(root, req["rows"].as_array().unwrap(), &req["options"]).map(Some)
        }
        Some("view") => Ok(Some(leveraged_etf_view(
            &req["dataset"],
            req["target"].as_str().unwrap_or("SPX"),
        ))),
        Some("history") => load_leverage_history(root, req["as_of"].as_str()),
        Some("dataset") => load_leverage_dataset(root, req["as_of"].as_str()),
        _ => handle(root, path, &query),
    };
    let response = match result {
        Ok(Some(x)) => x,
        Ok(None) => json!({"fallback":true}),
        Err(e) => json!({"error":e}),
    };
    serde_json::to_writer(io::stdout().lock(), &response).unwrap()
}
