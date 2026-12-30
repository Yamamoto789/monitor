//! Local CLI-only record operations. The HTTP host never accepts these file paths.
use crate::Query;
use serde_json::{Value, json};
use std::{
    fs::{self, File, OpenOptions},
    io::{self, Read, Seek, SeekFrom, Write},
    path::{Path, PathBuf},
};
use tempfile::NamedTempFile;

type Result<T> = std::result::Result<T, String>;

fn read(path: &Path) -> Result<Value> {
    let file = File::open(path).map_err(|e| e.to_string())?;
    serde_json::from_reader(file).map_err(|e| e.to_string())
}

fn required<'a>(query: &'a Query, name: &str) -> Result<&'a str> {
    query
        .get(name)
        .filter(|v| !v.is_empty())
        .map(String::as_str)
        .ok_or_else(|| format!("Missing {name}"))
}

fn save(path: &Path, row: &Value, append: bool) -> Result<()> {
    let parent = path
        .parent()
        .filter(|p| !p.as_os_str().is_empty())
        .unwrap_or(Path::new("."));
    fs::create_dir_all(parent).map_err(|e| e.to_string())?;
    let stem = path.file_stem().ok_or("Expected an output filename")?;
    // The scheduled collector uses this same per-symbol journal lock.
    let locks = parent.join(".locks");
    fs::create_dir_all(&locks).map_err(|e| e.to_string())?;
    let mut lock_name = stem.to_os_string();
    lock_name.push(".lock");
    let lock_path = locks.join(lock_name);
    if lock_path.is_symlink() {
        return Err("Unexpected observation lock symlink".into());
    }
    let lock = OpenOptions::new()
        .create(true)
        .append(true)
        .open(lock_path)
        .map_err(|e| e.to_string())?;
    lock.lock().map_err(|e| e.to_string())?;
    if path.is_symlink() {
        return Err("Unexpected observation output symlink".into());
    }
    let mut tmp = NamedTempFile::new_in(parent).map_err(|e| e.to_string())?;
    if append {
        match File::open(path) {
            Ok(mut previous) => {
                let copied = io::copy(&mut previous, &mut tmp).map_err(|e| e.to_string())?;
                if copied > 0 {
                    let mut last = [0u8; 1];
                    previous
                        .seek(SeekFrom::End(-1))
                        .and_then(|_| previous.read_exact(&mut last))
                        .map_err(|e| e.to_string())?;
                    if last != *b"\n" {
                        tmp.write_all(b"\n").map_err(|e| e.to_string())?;
                    }
                }
            }
            Err(e) if e.kind() == io::ErrorKind::NotFound => {}
            Err(e) => return Err(e.to_string()),
        }
    }
    serde_json::to_writer(&mut tmp, row).map_err(|e| e.to_string())?;
    tmp.write_all(b"\n")
        .and_then(|_| tmp.as_file().sync_all())
        .map_err(|e| e.to_string())?;
    tmp.persist(path).map_err(|e| e.to_string())?;
    Ok(())
}

fn positioning(root: &Path, mut query: Query) -> Result<Value> {
    required(&query, "market")?;
    if let Some(cap) = query.remove("market_cap") {
        if !cap.parse::<f64>().is_ok_and(f64::is_finite) {
            return Err("Invalid market capitalization".into());
        }
        query.insert("market_cap_usd".into(), cap);
    }
    let csv = match query.get("input") {
        Some(path) => monitor_structure::sources::positioning_csv(
            File::open(path).map_err(|e| e.to_string())?,
        )?,
        None => Vec::new(),
    };
    monitor_sources::positioning_cli(root, &query, csv)?
        .ok_or("Positioning inputs unavailable".into())
}

pub fn records(root: &Path, req: &Value) -> Result<Value> {
    let operation = req["operation"]
        .as_str()
        .ok_or("Missing records operation")?;
    let query: Query = serde_json::from_value(req["query"].clone())
        .map_err(|_| "Expected records query with string values")?;
    match operation {
        "diff" => monitor_records::handle(root, "/api/options/diff", &query, None)?
            .ok_or("No history response".into()),
        "similar" => monitor_records::similar_context(root, &query),
        "positioning" => positioning(root, query),
        "calibrate" => monitor_records::calibrate_file(Path::new(required(&query, "input")?)),
        "record-forecast" => {
            let input = Path::new(required(&query, "input")?);
            let row = monitor_records::observation_from_report(&read(input)?)?;
            let path = if let Some(out) = query.get("out") {
                PathBuf::from(out)
            } else {
                let mut name = input
                    .file_stem()
                    .ok_or("Missing report filename")?
                    .to_os_string();
                name.push("-forecast.json");
                input.with_file_name(name)
            };
            save(&path, &row, false)?;
            Ok(json!({"forecast":row,"written_to":path}))
        }
        "settle-forecast" => {
            let input = Path::new(required(&query, "input")?);
            let price = |k| -> Result<f64> {
                required(&query, k)?
                    .parse()
                    .map_err(|_| format!("Invalid {k}"))
            };
            let row = monitor_records::settle_prices(
                read(input)?,
                price("actual_close")?,
                price("post_high")?,
                price("post_low")?,
            )?;
            let path = if let Some(out) = query.get("out") {
                PathBuf::from(out)
            } else {
                let symbol = row["symbol"]
                    .as_str()
                    .unwrap_or("UNKNOWN")
                    .to_ascii_uppercase();
                if symbol.is_empty()
                    || symbol == "."
                    || symbol == ".."
                    || !symbol
                        .bytes()
                        .all(|b| b.is_ascii_alphanumeric() || b".-_".contains(&b))
                {
                    return Err("Invalid forecast symbol".into());
                }
                root.join("calibration").join(format!("{symbol}.jsonl"))
            };
            save(&path, &row, true)?;
            Ok(json!({"settled":row,"appended_to":path}))
        }
        _ => Err("Unknown records operation".into()),
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn record_settle_and_calibrate_json_and_jsonl() {
        let tmp = tempfile::tempdir().unwrap();
        let root = tmp.path();
        let input = root.join("report.json");
        let report = json!({"symbol":"TEST","underlying_price":100,"timestamp":"2026-01-05T16:00:00Z","data_quality":{"contract_count":3},"intraday_outlook":{"status":"available","range_90":[90,110],"range_50":[97,103],"most_likely_close":101,"level_probabilities":[{"type":"high","price":105,"touch_probability":0.5},{"type":"low","price":95,"touch_probability":0.4}]}});
        fs::write(&input, report.to_string()).unwrap();
        let run = |operation: &str, query: Value| {
            records(root, &json!({"operation":operation,"query":query})).unwrap()
        };
        let pending = run("record-forecast", json!({"input":input}));
        assert!(pending["forecast"].get("forecast_scope").is_none());
        let query = json!({"input":pending["written_to"],"actual_close":"103","post_high":"106","post_low":"98"});
        let settled = run("settle-forecast", query.clone());
        assert_eq!(settled["settled"]["touch_outcomes"]["high:105:0"], true);
        assert_eq!(settled["settled"]["touch_outcomes"]["low:95:1"], false);
        run("settle-forecast", query);
        let journal = Path::new(settled["appended_to"].as_str().unwrap());
        let report = run("calibrate", json!({"input":journal}));
        assert_eq!(report["observations"], 2);
        assert_eq!(report["most_likely_close_mae"], 2.);
        for input_json in [
            settled["settled"].clone(),
            json!([settled["settled"]]),
            json!({"observations":[settled["settled"]]}),
        ] {
            fs::write(&input, input_json.to_string()).unwrap();
            let result = run("calibrate", json!({"input":input}));
            assert_eq!(result["observations"], 1);
            assert_eq!(result["touch_brier_score"], report["touch_brier_score"]);
        }
    }
    #[test]
    fn similar_empty_includes_both_cli_results() {
        let tmp = tempfile::tempdir().unwrap();
        let result = records(
            tmp.path(),
            &json!({"operation":"similar","query":{"symbol":"TEST"}}),
        )
        .unwrap();
        assert_eq!(result["similar"]["n_snapshots"], 0);
        assert_eq!(
            result["historical_context"]["status"],
            "insufficient_history"
        );
    }
    #[test]
    fn positioning_csv_works_with_public_fetch_disabled() {
        let root = Path::new(env!("CARGO_MANIFEST_DIR"))
            .parent()
            .unwrap()
            .parent()
            .unwrap();
        let path = root.join("examples/positioning_import_template.csv");
        let result=records(root,&json!({"operation":"positioning","query":{"market":"KR_EQUITY","fetch":"false","input":path}})).unwrap();
        assert!(!result["observations"].as_array().unwrap().is_empty());
    }
}
