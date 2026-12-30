//! Offline option records. The host supplies full-chain reports and owns HTTP and downloads.
mod calibration;
pub mod collection;
mod contracts;
mod fingerprint;
mod migration;
mod review;
pub use review::attach_post_close_review;
mod series;

use serde_json::{Value as V, json};
use std::{collections::HashMap, fs, io, path::Path};

type Query = HashMap<String, String>;
type Output = Result<V, String>;

/// Dispatch full paths. Unknown routes and requests awaiting a report fall through.
pub fn handle(
    root: &Path,
    path: &str,
    query: &Query,
    report: Option<&V>,
) -> Result<Option<V>, String> {
    let Some(route @ ("calibration" | "forecast" | "fingerprint" | "similar" | "diff")) =
        path.strip_prefix("/api/options/")
    else {
        return Ok(None);
    };
    let symbol = valid_symbol(query, route)?;
    let result = match route {
        "calibration" => {
            calibration::calibrate_file(&root.join("calibration").join(format!("{symbol}.jsonl")))?
        }
        "forecast" => {
            let Some(report) = report else {
                return Ok(None);
            };
            calibration::forecast(report, query)?
        }
        "fingerprint" => {
            let Some(report) = report else {
                return Ok(None);
            };
            let history = fingerprint::history(root, &symbol)?;
            json!({
                "fingerprint": fingerprint::build(report),
                "historical_context": fingerprint::context(&history),
            })
        }
        "similar" => {
            let top = query.get("top").map_or(Ok(5), |s| {
                s.trim()
                    .parse::<isize>()
                    .map_err(|_| format!("invalid literal for int() with base 10: '{s}'"))
            })?;
            fingerprint::similar(&fingerprint::history(root, &symbol)?, top)
        }
        "diff" => series::analyze(root, &symbol)?,
        _ => unreachable!(),
    };
    Ok(Some(result))
}

fn read_json(path: &Path) -> Output {
    let bytes = fs::read(path).map_err(|e| e.to_string())?;
    serde_json::from_slice(&bytes).map_err(|e| e.to_string())
}

fn config(root: &Path, file: &str) -> Output {
    let path = root.join("config").join(file);
    if !path.try_exists().map_err(|e| e.to_string())? {
        return Ok(json!({}));
    }
    read_json(&path)
}

// Keep the two reader policies separate: fingerprint history tolerates malformed
// captures, while diff must never silently compare across a corrupt snapshot.
fn snapshots(
    root: &Path,
    symbol: &str,
    mut visit: impl FnMut(String, Output) -> Result<(), String>,
) -> Result<(), String> {
    let dir = match fs::read_dir(root.join("snapshots")) {
        Ok(dir) => dir,
        Err(e) if e.kind() == io::ErrorKind::NotFound => return Ok(()),
        Err(e) => return Err(e.to_string()),
    };
    let mut runs = dir
        .collect::<io::Result<Vec<_>>>()
        .map_err(|e| e.to_string())?;
    runs.sort_by_key(|entry| entry.file_name());
    let file = format!("{symbol}.json");
    for entry in runs {
        if !entry.file_type().map_err(|e| e.to_string())?.is_dir() {
            continue;
        }
        let path = entry.path().join(&file);
        if path.symlink_metadata().is_ok_and(|m| m.is_file()) {
            visit(
                entry.file_name().to_string_lossy().into_owned(),
                read_json(&path),
            )?;
        }
    }
    Ok(())
}

fn array(v: &V) -> &[V] {
    v.as_array().map_or(&[], Vec::as_slice)
}

fn items(v: &V) -> impl Iterator<Item = (&String, &V)> {
    v.as_object().into_iter().flatten()
}

fn truth(v: &V) -> bool {
    match v {
        V::Null => false,
        V::Bool(b) => *b,
        V::Number(n) => n.as_f64() != Some(0.0),
        V::String(s) => !s.is_empty(),
        V::Array(a) => !a.is_empty(),
        V::Object(o) => !o.is_empty(),
    }
}

fn number(v: &V) -> Option<f64> {
    v.as_f64()
        .or_else(|| v.as_bool().map(|b| u8::from(b) as f64))
}

// Decimal formatting rounds the actual binary value, including ties, as Python round does.
fn round(value: f64, places: usize) -> f64 {
    if places == 0 {
        return value.round_ties_even();
    }
    format!("{value:.places$}").parse().unwrap_or(value)
}

fn scalar(v: &V) -> String {
    match v {
        V::String(s) => s.clone(),
        V::Null => "None".into(),
        V::Bool(true) => "True".into(),
        V::Bool(false) => "False".into(),
        V::Number(n) if n.is_f64() => {
            let s = format!("{:?}", n.as_f64().unwrap());
            match s.split_once('e') {
                Some((m, e)) => format!("{m}e{:+03}", e.parse::<i32>().unwrap()),
                None => s,
            }
        }
        _ => v.to_string(),
    }
}

fn valid_symbol(query: &Query, route: &str) -> Result<String, String> {
    let symbol = query
        .get("symbol")
        .ok_or("缺少必要參數 symbol")?
        .to_ascii_uppercase();
    if symbol.is_empty()
        || matches!(symbol.as_str(), "." | "..")
        || !symbol
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'_' | b'.' | b'-'))
    {
        return Err(if route == "calibration" {
            "symbol 含不允許的字元".into()
        } else {
            format!("symbol 含有不允許的字元: {symbol}")
        });
    }
    Ok(symbol)
}

/// CLI historical similarity and context share one consistent inventory read.
pub fn similar_context(root: &Path, query: &Query) -> Output {
    let symbol = valid_symbol(query, "similar")?;
    let top = query.get("top").map_or(Ok(5), |s| {
        s.trim().parse::<isize>().map_err(|_| "Invalid top")
    })?;
    let rows = fingerprint::history(root, &symbol)?;
    Ok(
        json!({"similar":fingerprint::similar(&rows,top),"historical_context":fingerprint::context(&rows)}),
    )
}

pub use calibration::{calibrate_file, observation_from_report};
pub use collection::settle_prices;
