//! Live score storage is opt-in. Historical evaluation never calls capture_live.
use crate::core::*;
use chrono::{Datelike, NaiveDate, Utc};
use serde_json::{Value as V, json};
use sha2::{Digest, Sha256};
use std::{
    collections::BTreeMap,
    fs,
    io::{ErrorKind, Write},
    path::Path,
    sync::Mutex,
};

const MACRO: &str = "macro_score_history";
const YEN: &str = "yen_carry_score_history";
static LOCK: Mutex<()> = Mutex::new(());

pub fn load(path: &Path) -> Result<V, String> {
    let content = match fs::read(path) {
        Ok(data) => data,
        Err(e) if e.kind() == ErrorKind::NotFound => return Ok(json!({MACRO: [], YEN: []})),
        Err(e) => return Err(e.to_string()),
    };
    let v: V = serde_json::from_slice(&content).map_err(|e| e.to_string())?;
    if ![MACRO, YEN]
        .iter()
        .all(|&k| v[k].is_array() && list(&v[k]).iter().all(|r| !s(&r["date"]).is_empty()))
    {
        return Err("Invalid score history, file preserved".into());
    }
    Ok(v)
}
pub fn daily_history(rows: &[V]) -> Vec<V> {
    rows.iter()
        .filter(|r| !s(&r["date"]).is_empty() && !r["score"].is_null())
        .map(|r| (s(&r["date"]), r))
        .collect::<BTreeMap<_, _>>()
        .into_values()
        .cloned()
        .collect()
}
pub fn session_reference(
    rows: &[V],
    mut day: NaiveDate,
    mut sessions: usize,
    closed: &V,
) -> Option<f64> {
    while sessions > 0 {
        day = day.pred_opt()?;
        if day.weekday().num_days_from_monday() < 5
            && !list(closed).iter().any(|x| x == &day.to_string())
        {
            sessions -= 1
        }
    }
    let key = day.to_string();
    rows.iter()
        .rev()
        .find(|r| r["date"] == key && !r["score"].is_null())
        .and_then(|r| num(&r["score"]))
}

// Match Python compact, sorted, ensure_ascii=False JSON, including signed two-digit exponents.
fn canonical(v: &V, out: &mut String) {
    match v {
        V::Object(obj) => {
            out.push('{');
            for (i, (k, x)) in obj
                .iter()
                .collect::<BTreeMap<_, _>>()
                .into_iter()
                .enumerate()
            {
                if i > 0 {
                    out.push(',')
                }
                out.push_str(&serde_json::to_string(k).unwrap());
                out.push(':');
                canonical(x, out);
            }
            out.push('}');
        }
        V::Array(items) => {
            out.push('[');
            for (i, x) in items.iter().enumerate() {
                if i > 0 {
                    out.push(',')
                }
                canonical(x, out)
            }
            out.push(']');
        }
        V::Number(x) if x.is_f64() => {
            let repr = format!("{:?}", x.as_f64().unwrap());
            if let Some((mantissa, exponent)) = repr.split_once('e') {
                out.push_str(&format!(
                    "{mantissa}e{:+03}",
                    exponent.parse::<i32>().unwrap()
                ));
            } else {
                out.push_str(&repr)
            }
        }
        _ => out.push_str(&v.to_string()),
    }
}
pub fn input_snapshot_hash(snapshot: &V) -> String {
    let mut obj = json!({});
    for (name, x) in fields(&snapshot["components"]) {
        obj[name] = json!({
            "score": x["score"],
            "observation_date": x["observation_date"],
            "available_at": time(x),
            "publication_quality": x["publication_quality"],
            "metrics": x["metrics"]
        });
    }
    let mut text = String::new();
    canonical(&obj, &mut text);
    format!("{:x}", Sha256::digest(text.as_bytes()))
}
fn record(snapshot: &V, is_yen: bool, date: &str) -> Option<V> {
    let x = if is_yen {
        &snapshot["components"]["yen_carry"]
    } else {
        snapshot
    };
    let score = num(&x["score"])?;
    let c = pick(&x["confidence"], &snapshot["confidence"]);
    let coverage = pick(
        &c[if is_yen {
            "component_completeness"
        } else {
            "effective_weighted_coverage"
        }],
        &c["data_coverage"],
    );
    let hash = if is_yen {
        input_snapshot_hash(&json!({"components": x["subcomponents"]}))
    } else {
        input_snapshot_hash(snapshot)
    };
    Some(json!({
        "timestamp": pick(&snapshot["generated_at"],&snapshot["as_of_timestamp"]),
        "date": date,
        "score": score,
        "level": x["level"],
        "effective_coverage": coverage,
        "confidence": c["overall_confidence"],
        "methodology_version": x["methodology"]["methodology_version"],
        "input_snapshot_hash": hash
    }))
}
pub fn capture_live(path: &Path, snapshot: &V) -> Result<bool, String> {
    capture_on(path, snapshot, Utc::now().date_naive())
}
fn capture_on(path: &Path, snapshot: &V, today: NaiveDate) -> Result<bool, String> {
    let date = s(pick(&snapshot["as_of_timestamp"], &snapshot["as_of"]))
        .get(..10)
        .unwrap_or("");
    if date != today.to_string() {
        return Ok(false);
    }
    let records = [
        (MACRO, record(snapshot, false, date)),
        (YEN, record(snapshot, true, date)),
    ];
    if records.iter().all(|(_, r)| r.is_none()) {
        return Ok(false);
    }
    let _guard = LOCK.lock().map_err(|e| e.to_string())?;
    let mut data = load(path)?;
    let mut changed = false;
    for (key, item) in records {
        let Some(item) = item else { continue };
        let rows = data[key].as_array_mut().unwrap();
        if let Some(prev) = rows.last_mut().filter(|v| v["date"] == date) {
            if prev["input_snapshot_hash"] == item["input_snapshot_hash"]
                || f(&prev["effective_coverage"]) > f(&item["effective_coverage"])
            {
                continue;
            }
            *prev = item;
        } else {
            rows.push(item)
        }
        rows.drain(..rows.len().saturating_sub(2520));
        changed = true;
    }
    if changed {
        let dir = path
            .parent()
            .filter(|x| !x.as_os_str().is_empty())
            .unwrap_or(Path::new("."));
        fs::create_dir_all(dir).map_err(|e| e.to_string())?;
        let mut tmp = tempfile::NamedTempFile::new_in(dir).map_err(|e| e.to_string())?;
        serde_json::to_writer_pretty(&mut tmp, &data).map_err(|e| e.to_string())?;
        tmp.write_all(b"\n").map_err(|e| e.to_string())?;
        tmp.persist(path).map_err(|e| e.to_string())?;
    }
    Ok(changed)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn captures_only_today_without_downgrading_coverage() {
        let tmp = tempfile::tempdir_in(env!("CARGO_MANIFEST_DIR")).unwrap();
        let path = tmp.path().join("history.json");
        let day: NaiveDate = "2026-12-29".parse().unwrap();
        let mut x = json!({
            "score": 70,
            "as_of": "2026-12-29",
            "confidence": {"data_coverage": 95},
            "components": {"yen_carry": {"score": 51, "subcomponents": {}}}
        });
        assert!(!capture_on(&path, &x, day.succ_opt().unwrap()).unwrap());
        assert!(!path.exists());
        assert!(capture_on(&path, &x, day).unwrap());
        assert!(!capture_on(&path, &x, day).unwrap());
        x["components"]["yen_carry"]["score"] = json!(60);
        x["confidence"]["data_coverage"] = json!(80);
        assert!(!capture_on(&path, &x, day).unwrap());
        x["confidence"]["data_coverage"] = json!(99);
        assert!(capture_on(&path, &x, day).unwrap());
        assert_eq!(list(&load(&path).unwrap()[MACRO]).len(), 1);
        fs::write(&path, b"invalid").unwrap();
        assert!(capture_on(&path, &x, day).is_err());
        assert_eq!(fs::read(&path).unwrap(), b"invalid");
    }
}
