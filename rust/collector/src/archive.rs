//! Compatible with mechanical.research_store. The history is append-only, including
//! reversions. Re-fetching a chain whose only change is a receipt time is a no-op.
use crate::{calendar::iso, files::private_file};
use anyhow::{Context, Result, ensure};
use chrono::Utc;
use flate2::{Compression, read::GzDecoder, write::GzEncoder};
use rusqlite::{Connection, OpenFlags, OptionalExtension, TransactionBehavior, params};
use serde_json::{Value, json};
use std::{
    io::Read,
    path::{Path, PathBuf},
    time::Duration,
};

pub type Row<'a> = (&'a str, &'a str, &'a Value, Option<&'a Value>);

pub use monitor_models::canonical;

fn decode(bytes: &[u8]) -> Result<Value> {
    const LIMIT: u64 = 128 * 1024 * 1024;
    let mut raw = Vec::new();
    GzDecoder::new(bytes)
        .take(LIMIT + 1)
        .read_to_end(&mut raw)?;
    ensure!(
        raw.len() as u64 <= LIMIT,
        "Archived snapshot exceeds size limit"
    );
    Ok(serde_json::from_slice(&raw)?)
}

pub fn data_dir(root: &Path) -> Result<PathBuf> {
    let directory = root.join("runtime");
    let agent = directory.join("research-agent");
    if agent.is_symlink() {
        let target = agent.canonicalize()?;
        ensure!(target.is_dir(), "Invalid research archive path");
        Ok(target)
    } else {
        Ok(directory)
    }
}

fn open_read(path: &Path) -> Result<Connection> {
    ensure!(!path.is_symlink(), "Unexpected archive symlink");
    Ok(Connection::open_with_flags(
        path,
        OpenFlags::SQLITE_OPEN_READ_ONLY,
    )?)
}

pub fn append<'a>(path: &Path, records: impl IntoIterator<Item = Row<'a>>) -> Result<usize> {
    Ok(append_counts(path, records)?.values().sum())
}

pub(crate) fn append_counts<'a>(
    path: &Path,
    records: impl IntoIterator<Item = Row<'a>>,
) -> Result<std::collections::BTreeMap<&'a str, usize>> {
    private_file(path)?;
    let mut conn = Connection::open_with_flags(path, OpenFlags::SQLITE_OPEN_READ_WRITE)?;
    conn.busy_timeout(Duration::from_secs(10))?;
    let tx = conn.transaction_with_behavior(TransactionBehavior::Immediate)?;
    tx.execute_batch(
        "CREATE TABLE IF NOT EXISTS observations (
        id INTEGER PRIMARY KEY, series TEXT NOT NULL, observed TEXT NOT NULL,
        archived TEXT NOT NULL, metrics TEXT NOT NULL, chain_gzip BLOB);
        CREATE INDEX IF NOT EXISTS series_time ON observations(series, observed, id);",
    )?;
    let archived = iso(Utc::now());
    let mut added = std::collections::BTreeMap::new();
    for (series, observed, metrics, chain) in records {
        ensure!(
            !series.is_empty() && !observed.is_empty() && metrics.is_object(),
            "Invalid archive row"
        );
        let last: Option<(String,Option<Vec<u8>>)> = tx.query_row(
            "SELECT metrics, chain_gzip FROM observations WHERE series=? AND observed=? ORDER BY id DESC LIMIT 1",
            [series,observed], |row| Ok((row.get(0)?,row.get(1)?))).optional()?;
        let encoded = canonical(metrics);
        if let Some((previous, blob)) = last
            && (previous == encoded || serde_json::from_str::<Value>(&previous)? == *metrics)
        {
            match (chain, blob) {
                (None, None) => continue,
                (Some(snapshot), Some(raw)) if decode(&raw)?["data"] == snapshot["data"] => {
                    continue;
                }
                _ => {}
            }
        }
        let blob = if let Some(snapshot) = chain {
            ensure!(snapshot.get("data").is_some(), "Missing chain data");
            let mut compressor = GzEncoder::new(Vec::new(), Compression::new(3));
            serde_json::to_writer(&mut compressor, snapshot)?;
            Some(compressor.finish()?)
        } else {
            None
        };
        *added.entry(series).or_default() += tx.execute("INSERT INTO observations(series, observed, archived, metrics, chain_gzip) VALUES(?,?,?,?,?)",
            params![series,observed,archived,encoded,blob])?;
    }
    tx.commit()?;
    Ok(added)
}

pub fn inventory(path: &Path) -> Result<Vec<Value>> {
    if !path.try_exists()? {
        return Ok(vec![]);
    }
    let conn = open_read(path)?;
    let mut stmt = conn.prepare("SELECT series,COUNT(DISTINCT observed),MIN(observed),MAX(observed),COUNT(*) FROM observations GROUP BY series ORDER BY series")?;
    let rows = stmt.query_map([], |r| {
        Ok(json!([
            r.get::<_, String>(0)?,
            r.get::<_, i64>(1)?,
            r.get::<_, String>(2)?,
            r.get::<_, String>(3)?,
            r.get::<_, i64>(4)?
        ]))
    })?;
    Ok(rows.collect::<rusqlite::Result<_>>()?)
}

pub fn local(path: &Path, snapshot: &Value) -> Result<usize> {
    let state = &snapshot["current_mechanical_state"];
    let Some(day) = snapshot["as_of"].as_str().filter(|s| !s.is_empty()) else {
        return Ok(0);
    };
    if snapshot["stale_fallback"] == true || state["score"].is_null() {
        return Ok(0);
    }
    ensure!(
        state["score"]
            .as_f64()
            .is_some_and(|v| (0.0..=100.0).contains(&v)),
        "Invalid mechanical score"
    );
    let row = json!({"score":state["score"],"factors":state["components"],"rebalance":state["leveraged_etf_rebalance"],
        "sources":snapshot["daily_price_sources"],"weights":snapshot["weights"]});
    append(path, [("extended", day, &row, None)])
}

pub fn archive_quotes(root: &Path, path: &Path, snapshot: &Value, rates: &Value) -> Result<usize> {
    let stamp = snapshot["timestamp"]
        .as_str()
        .context("Missing observation timestamp")?;
    let summary = crate::provider::price(root, snapshot, rates)?;
    append(path, [("spx", stamp, &summary, Some(snapshot))])
}

pub fn replay_metrics(root: &Path, path: &Path, stamp: &str) -> Result<(Value, Value)> {
    let (text, blob):(String,Vec<u8>) = open_read(path)?.query_row("SELECT metrics,chain_gzip FROM observations WHERE series='spx' AND observed=? ORDER BY id DESC LIMIT 1",
        [stamp], |row| Ok((row.get(0)?,row.get(1)?))).optional()?.context("Unknown SPX observation")?;
    let expected: Value = serde_json::from_str(&text)?;
    let curve = &expected["curve"];
    let rates = if curve.is_null() {
        json!([])
    } else {
        json!([curve])
    };
    let snapshot = decode(&blob)?;
    let mut result = crate::provider::price(root, &snapshot, &rates)?;
    replay_schema(&expected, &mut result, &snapshot);
    Ok((expected, result))
}

// The original forward-v2 demo records predate the licensed-feed flag.
// Project only that explicit false default back to the archived schema.
fn replay_schema(expected: &Value, actual: &mut Value, snapshot: &Value) {
    if snapshot["source"] == "dxfeed-demo"
        && expected["method"] == "forward-v2"
        && actual["method"] == "forward-v2"
        && expected.get("synchronized").is_none()
        && actual["synchronized"] == false
        && let Some(fields) = actual.as_object_mut()
    {
        fields.remove("synchronized");
    }
}

#[test]
fn legacy_replay_only_omits_the_new_false_demo_flag() {
    let old = json!({"method":"forward-v2","net":1.0});
    let demo = json!({"source":"dxfeed-demo"});
    let mut current = old.clone();
    current["synchronized"] = json!(false);
    let mut restored = current.clone();
    replay_schema(&old, &mut restored, &demo);
    assert_eq!(restored, old);
    for (record, source, flag) in [
        (&current, demo.clone(), false),
        (&old, demo.clone(), true),
        (&old, json!({"source":"licensed"}), false),
        (&old, demo.clone(), false),
    ] {
        let mut replay = current.clone();
        replay["synchronized"] = json!(flag);
        replay["net"] = json!(2.0);
        replay_schema(record, &mut replay, &source);
        assert_ne!(replay, *record);
        assert_eq!(replay["net"], 2.0);
        if flag || source != demo || record == &current {
            assert_eq!(replay["synchronized"], flag);
        }
    }
}

pub fn replay(root: &Path, path: &Path, stamp: &str) -> Result<Value> {
    let (expected, result) = replay_metrics(root, path, stamp)?;
    Ok(
        json!({"stamp":stamp,"identical":result==expected,"net":result["net"],"used":result["used"],
        "coverage":result["coverage"],"rateDate":result["rateDate"]}),
    )
}

pub fn model(request: Value) -> Result<Value> {
    monitor_models::evaluate(request).map_err(anyhow::Error::msg)
}

pub fn evaluate(path: &Path, net: Option<&str>, split: Option<&str>) -> Result<Value> {
    let mut conn = open_read(path)?;
    let tx = conn.transaction()?;
    let history:Vec<Value> = tx.prepare("SELECT metrics FROM observations WHERE id IN
        (SELECT MAX(id) FROM observations WHERE series='seven' GROUP BY observed) ORDER BY observed")?
        .query_map([],|row| row.get::<_,String>(0))?
        .map(|s| Ok(serde_json::from_str(&s?)?)).collect::<Result<_>>()?;
    let last = history.last().context("Daily history unavailable")?;
    let records = |series: &str| -> Result<Vec<Value>> {
        let mut stmt = tx.prepare(
            "SELECT observed,archived,metrics FROM observations WHERE series=? ORDER BY id",
        )?;
        let rows = stmt.query_map([series], |row| {
            Ok((
                row.get::<_, String>(0)?,
                row.get::<_, String>(1)?,
                row.get::<_, String>(2)?,
            ))
        })?;
        rows.map(|record| {
            let (observed, archived, metrics) = record?;
            if series == "forecast" {
                let m: Value = serde_json::from_str(&metrics)?;
                Ok(json!([observed, archived, m["base"], m["candidate"]]))
            } else {
                Ok(json!([observed, archived, metrics]))
            }
        })
        .collect()
    };
    let chain = records("spx")?;
    let forecasts = records("forecast")?;
    tx.commit()?;
    let signals = model(json!({"op":"native_signals","records":chain}))?;
    let paired =
        |signals: &Value| model(json!({"op":"comparison","history":history,"signals":signals}));
    let mut report = json!({
        "baselineEnd":last["day"],
        "calibration":model(json!({"op":"calibration","history":history}))?,
        "native":{"days":signals.as_object().context("Invalid signals")?.len(),"paired":paired(&signals)?},
        "prospective":model(json!({"op":"prospective","history":history,"records":forecasts}))?,
    });
    if let Some(text) = net {
        report["externalNet"] = model(json!({"op":"net_study","text":text,"history":history}))?;
    }
    if let Some(text) = split {
        let signals = model(json!({"op":"split_csv","text":text}))?;
        report["externalSplit"] = json!({"days":signals.as_object().context("Invalid split")?.len(),"paired":paired(&signals)?});
    }
    Ok(report)
}
