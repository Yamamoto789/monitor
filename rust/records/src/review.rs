//! Match a closed session to the last settled forecast in append order.
//! A daily settlement file takes priority over the per-symbol JSONL journal.

use crate::{V, array, items, json, number, round, truth};
use chrono::NaiveDate;
use std::{
    fs::File,
    io::{BufRead, BufReader, ErrorKind},
    path::Path,
};

fn open(path: &Path) -> Result<Option<BufReader<File>>, String> {
    match File::open(path) {
        Ok(file) => Ok(Some(BufReader::new(file))),
        Err(e) if e.kind() == ErrorKind::NotFound => Ok(None),
        Err(e) => Err(e.to_string()),
    }
}

fn latest(root: &Path, symbol: &str, day: &str) -> Result<Option<V>, String> {
    if symbol.is_empty() || day.is_empty() {
        return Ok(None);
    }
    if matches!(symbol, "." | "..")
        || !symbol
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || b"_.-".contains(&b))
    {
        return Err("symbol 含不允許的字元".into());
    }
    if day.len() != 10 || day.parse::<NaiveDate>().is_err() {
        return Err("invalid calibration session date".into());
    }
    let symbol = symbol.to_ascii_uppercase();
    let dir = root.join("calibration");
    let settled = dir.join("settled").join(format!("{symbol}-{day}.json"));
    if let Some(file) = open(&settled)? {
        let mut document: V = serde_json::from_reader(file).map_err(|e| e.to_string())?;
        if document["schema_version"]
            .as_str()
            .is_some_and(|v| v.starts_with("forecast-observation/"))
        {
            return Ok(Some(document));
        }
        let rows = if document.is_array() {
            document.as_array_mut()
        } else {
            document.get_mut("observations").and_then(V::as_array_mut)
        };
        if let Some(row) = rows.and_then(Vec::pop) {
            if !row.is_object() {
                return Err("calibration observation must be a JSON object".into());
            }
            return Ok(Some(row));
        }
    }
    let Some(file) = open(&dir.join(format!("{symbol}.jsonl")))? else {
        return Ok(None);
    };
    let mut selected = None;
    for line in file.lines() {
        let line = line.map_err(|e| e.to_string())?;
        if line.trim().is_empty() {
            continue;
        }
        let row: V = serde_json::from_str(&line).map_err(|e| e.to_string())?;
        if !row.is_object() {
            return Err("calibration observation must be a JSON object".into());
        }
        if row["forecast_timestamp"]
            .as_str()
            .is_some_and(|s| s.starts_with(day))
            && number(&row["actual_close"]).is_some()
        {
            selected = Some(row);
        }
    }
    Ok(selected)
}

fn contains(interval: &V, close: f64) -> Option<bool> {
    let [low, high] = array(interval) else {
        return None;
    };
    Some(number(low)? <= close && close <= number(high)?)
}

fn settle(base: &mut V, row: &V) -> Result<(), String> {
    let Some(close) = number(&row["actual_close"]).filter(|v| *v > 0.) else {
        return Ok(());
    };
    if !base.is_object() || base.get("actual").is_some_and(|v| !v.is_object()) {
        return Err("invalid post-close review".into());
    }
    let error = number(&row["most_likely_close"]).map(|v| close - v);
    let mut count = 0usize;
    let mut hits = 0usize;
    let mut squared = 0.;
    for (key, p) in items(&row["touch_probabilities"]) {
        if let (Some(p), Some(outcome)) = (number(p), row["touch_outcomes"].get(key)) {
            let hit = usize::from(truth(outcome));
            hits += hit;
            count += 1;
            squared += (p - hit as f64).powi(2);
        }
    }
    base["status"] = json!("settled");
    base["actual"]["close"] = row["actual_close"].clone();
    base["forecast"] = json!({
        "available":true,
        "status":"settled",
        "timestamp":row["forecast_timestamp"],
        "spot_at_forecast":row["spot_at_forecast"],
        "range_90":row["range_90"],
        "range_50":row["range_50"],
        "most_likely_close":row["most_likely_close"],
        "inside_range_90":contains(&row["range_90"],close),
        "inside_range_50":contains(&row["range_50"],close),
        "error_points":error.map(|v|round(v,6)),
        "absolute_error_points":error.map(|v|round(v.abs(),6)),
        "error_percent":error.map(|v|round(v/close,8)),
        "post_forecast_high":row["actual_post_forecast_high"],
        "post_forecast_low":row["actual_post_forecast_low"],
        "touch_evaluated":count,
        "touch_hit_count":hits,
        "touch_brier_score":(count>0).then(||round(squared/count as f64,8)),
        "settled_at":row["settled_at"],
        "message":"已以實際收盤與收盤後高低價結算最後一次盤中預測。"
    });
    base["message"] = json!("今日交易已結束；以收盤前最後預測與實際收盤進行日終回顧。");
    Ok(())
}

/// `root` is the project directory. Open sessions and failed reads leave the
/// report unchanged. A missing forecast keeps the existing close-only review.
pub fn attach_post_close_review(root: &Path, report: &mut V) -> Result<(), String> {
    let outlook = &report["intraday_outlook"];
    let session = &outlook["session"];
    if session["state"] != "closed" {
        return Ok(());
    }
    let mut base = if truth(&outlook["post_close_review"]) {
        outlook["post_close_review"].clone()
    } else {
        let label = &report["provenance"]["analysis_price"]["label"];
        json!({
            "status":"close_only",
            "session_date":session["session_date"],
            "snapshot_timestamp":report["timestamp"],
            "actual":{
                "close":report["underlying_price"],
                "high":session["high"],
                "low":session["low"],
                "previous_close":session["previous_close"],
                "source":"post_close_underlying_snapshot",
                "label":if truth(label){label.clone()}else{json!("收盤快照價")}
            },
            "forecast":{"available":false,"status":"not_matched"}
        })
    };
    let symbol = report["symbol"].as_str().unwrap_or_default();
    let day = base["session_date"].as_str().unwrap_or_default();
    if let Some(row) = latest(root, symbol, day)? {
        settle(&mut base, &row)?;
    }
    report["intraday_outlook"]["post_close_review"] = base;
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::{
        fs,
        process::{Command, Stdio},
    };

    fn report() -> V {
        json!({"symbol":"spx","underlying_price":100,"timestamp":"2026-12-24T18:02:00Z",
            "provenance":{"analysis_price":{"label":"收盤價格"}},
            "intraday_outlook":{"session":{"state":"closed","session_date":"2026-12-24","high":104,"low":92,"previous_close":99}}})
    }

    fn compare(root: &Path, mut data: V) -> V {
        if std::env::var_os("MONITOR_COMPARE_REFERENCE").is_none() {
            attach_post_close_review(root, &mut data).unwrap();
            return data["intraday_outlook"]["post_close_review"].take();
        }
        // The Python reference reads only synthetic calibration files under the test root.
        let code = r#"import sys,json
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from calibration import attach_post_close_review
print(json.dumps(attach_post_close_review(json.load(sys.stdin),Path('calibration')),allow_nan=False))"#;
        let mut child = Command::new("python3")
            .current_dir(root)
            .args(["-I", "-B", "-c", code])
            .arg(Path::new(env!("CARGO_MANIFEST_DIR")).join("../../src"))
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .spawn()
            .unwrap();
        serde_json::to_writer(child.stdin.take().unwrap(), &data).unwrap();
        let out = child.wait_with_output().unwrap();
        assert!(out.status.success());
        let expected: V = serde_json::from_slice(&out.stdout).unwrap();
        attach_post_close_review(root, &mut data).unwrap();
        assert_eq!(data, expected);
        data["intraday_outlook"]["post_close_review"].take()
    }

    #[test]
    fn journal_uses_last_matching_settled_row_and_scores_paired_touches() {
        let dir = tempfile::tempdir().unwrap();
        let root = dir.path();
        let base = compare(root, report());
        assert_eq!(base["status"], "close_only");
        assert_eq!(base["actual"]["label"], "收盤價格");
        assert!(!root.join("calibration").exists());
        let scored = json!({"forecast_timestamp":"2026-12-24T17:00:00Z","actual_close":102,
            "spot_at_forecast":100,"range_90":[98,102],"range_50":[99,101],"most_likely_close":102.12345678,
            "actual_post_forecast_high":105,"actual_post_forecast_low":96,
            "touch_probabilities":{"hit":0.8,"miss":0.4,"unscored":0.1,"invalid":"?"},"touch_outcomes":{"hit":true,"miss":false,"invalid":false},
            "settled_at":"2026-12-24T18:03:00Z"});
        fs::create_dir(root.join("calibration")).unwrap();
        let journal = format!(
            "{}\n\n{scored}\n{}\n{}\n",
            json!({"forecast_timestamp":"2026-12-24T17:10:00Z","actual_close":110}),
            json!({"forecast_timestamp":"2026-12-24T17:45:00Z","actual_close":null}),
            json!({"forecast_timestamp":"2026-12-25T11:00:00Z","actual_close":210})
        );
        fs::write(root.join("calibration/SPX.jsonl"), journal).unwrap();
        let result = compare(root, report());
        assert_eq!(result["actual"]["close"], 102);
        assert_eq!(result["forecast"]["touch_evaluated"], 2);
        assert_eq!(result["forecast"]["touch_brier_score"], 0.1);
        assert_eq!(result["forecast"]["error_points"], -0.123457);
        assert_eq!(result["forecast"]["inside_range_90"], true);
        assert_eq!(result["forecast"]["inside_range_50"], false);
    }

    #[test]
    fn settlement_file_variants_override_journal_and_retain_prior_review_fields() {
        let dir = tempfile::tempdir().unwrap();
        let root = dir.path();
        fs::create_dir_all(root.join("calibration/settled")).unwrap();
        let path = root.join("calibration/settled/SPX-2026-12-24.json");
        fs::write(
            root.join("calibration/SPX.jsonl"),
            json!({"forecast_timestamp":"2026-12-24","actual_close":97}).to_string(),
        )
        .unwrap();
        let mut data = report();
        data["intraday_outlook"]["post_close_review"] = json!({"session_date":"2026-12-24",
            "status":"close_only","actual":{"close":98,"source_field":"data.close"},"kept":true});
        let row = json!({"schema_version":"forecast-observation/1.0","actual_close":106,"range_90":[null,108]});
        for shape in [json!([{}, row]), json!({"observations":[{},row]}), row] {
            fs::write(&path, shape.to_string()).unwrap();
            let result = compare(root, data.clone());
            assert_eq!(result["actual"]["source_field"], "data.close");
            assert_eq!(result["actual"]["close"], 106);
            assert_eq!(result["kept"], true);
            assert!(result["forecast"]["touch_brier_score"].is_null());
            assert!(result["forecast"]["inside_range_90"].is_null());
        }
        fs::write(&path, "[]").unwrap();
        assert_eq!(compare(root, data.clone())["actual"]["close"], 97);
        fs::write(&path, r#"[{"actual_close":0}]"#).unwrap();
        assert_eq!(
            compare(root, data.clone()),
            data["intraday_outlook"]["post_close_review"]
        );
    }

    #[test]
    fn no_open_session_io_or_partial_update_on_error() {
        let dir = tempfile::tempdir().unwrap();
        let root = dir.path();
        fs::create_dir(root.join("calibration")).unwrap();
        fs::write(root.join("calibration/SPX.jsonl"), "bad json").unwrap();
        let mut data = report();
        data["intraday_outlook"]["session"]["state"] = json!("open");
        assert!(compare(root, data).is_null());
        for (symbol, day) in [
            ("SPX", "2026-12-24"),
            ("../SPX", "2026-12-24"),
            ("SPX", "../invalid"),
        ] {
            let mut data = report();
            data["symbol"] = json!(symbol);
            data["intraday_outlook"]["session"]["session_date"] = json!(day);
            let prior = data.clone();
            assert!(attach_post_close_review(root, &mut data).is_err());
            assert_eq!(data, prior);
        }
    }
}
