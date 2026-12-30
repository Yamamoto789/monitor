//! Immutable, point-in-time session archives, compatible with pit_store.py.
//! Only observation time and the actual receipt time determine eligibility.
use crate::{
    archive::canonical,
    calendar::{Calendar, Day, Stamp, iso, timestamp},
    files::{atomic, lock, read_optional},
    quotes,
};
use anyhow::{Context, Result, bail, ensure};
use chrono::{NaiveDateTime, Utc};
use chrono_tz::America::New_York;
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use std::{
    fs,
    path::{Path, PathBuf},
};

const KINDS: [&str; 4] = ["mechanical", "options", "occ_oi", "occ_volume"];
const FLOW: [&str; 14] = [
    "schema_version",
    "daily_price_sources",
    "current_mechanical_state",
    "cta",
    "momentum_rotation",
    "momentum",
    "momentum_errors",
    "warnings",
    "momentum_combined",
    "liquidity",
    "leverage_layers",
    "weights",
    "confidence",
    "status",
];
const ETF: [&str; 9] = [
    "status",
    "as_of",
    "published_at",
    "target_underlying_key",
    "provider_type",
    "funds",
    "aum_usd",
    "current_day_estimated_rebalance",
    "rebalance_pressure_percentile",
];

fn pick(data: &Value, keys: &[&str]) -> Value {
    Value::Object(
        keys.iter()
            .map(|&k| (k.to_owned(), data[k].clone()))
            .collect(),
    )
}

fn available(row: &Value, at: Stamp) -> Result<bool> {
    for key in ["available_at", "published_at"] {
        if row[key].is_null() || row[key] == "" {
            continue;
        }
        let s = row[key]
            .as_str()
            .context("Invalid publication time")?
            .trim();
        let release = if let Ok(day) = s.parse::<Day>() {
            day.and_hms_micro_opt(23, 59, 59, 999999).unwrap().and_utc()
        } else if let Ok(dt) = s.replace(' ', "T").parse::<NaiveDateTime>() {
            dt.and_utc()
        } else {
            timestamp(s)?
        };
        if release > at {
            return Ok(false);
        }
    }
    Ok(true)
}

fn positive(x: &Value) -> bool {
    x.as_f64().is_some_and(|v| v > 0.)
}

pub(crate) fn valid_chain(payload: &Value) -> bool {
    let Some(rows) = payload["options"].as_array() else {
        return false;
    };
    let mut sides = 0;
    for row in rows {
        sides |= match row["type"].as_str() {
            Some("call") => 1,
            Some("put") => 2,
            _ => return false,
        };
        if !["bid", "ask", "strike", "iv"]
            .into_iter()
            .all(|k| positive(&row[k]))
            || row["bid"].as_f64() > row["ask"].as_f64()
            || !["volume", "open_interest"]
                .into_iter()
                .all(|k| row[k].as_f64().is_some_and(|v| v >= 0. && v.fract() == 0.))
        {
            return false;
        }
    }
    sides == 3 && positive(&payload["underlying_price"])
}

fn score(flow: &Value) -> Result<f64> {
    flow["current_mechanical_state"]["score"]
        .as_f64()
        .filter(|v| (0.0..=100.0).contains(v))
        .context("No valid current mechanical score")
}

fn nonempty(value: &Value) -> bool {
    value.as_object().is_some_and(|v| !v.is_empty())
        || value.as_array().is_some_and(|v| !v.is_empty())
}

fn dataset_path(root: &Path, kind: &str, day: Day) -> Result<PathBuf> {
    ensure!(KINDS.contains(&kind), "Unsupported validation dataset");
    Ok(root
        .join("runtime/validation")
        .join(kind)
        .join(format!("{day}.json")))
}

fn records(path: &Path, kind: &str, day: Day) -> Result<Vec<Value>> {
    let Some(mut doc) = read_optional(path)? else {
        return Ok(vec![]);
    };
    if doc.is_object() {
        doc = doc["records"].take();
    }
    let rows = doc
        .as_array_mut()
        .context("Malformed observation archive")?;
    for row in rows.iter() {
        ensure!(
            row["dataset"] == kind
                && row["entity"] == "SPX"
                && row["observation_date"] == day.to_string()
                && (row["revision"].is_null() || row["revision"].is_u64()),
            "Invalid archive identity"
        );
        timestamp(row["fetched_at"].as_str().context("Missing receipt time")?)?;
    }
    Ok(std::mem::take(rows))
}

pub fn archived_row(root: &Path, kind: &str, day: Day, cutoff: Stamp) -> Result<Option<Value>> {
    let path = dataset_path(root, kind, day)?;
    let mut latest = None;
    let mut rank = None;
    for row in records(&path, kind, day)? {
        let receipt = timestamp(row["fetched_at"].as_str().unwrap())?;
        let candidate = (receipt, row["revision"].as_u64().unwrap_or(0));
        if receipt <= cutoff
            && available(&row, cutoff)?
            && rank.is_none_or(|prior| candidate > prior)
        {
            rank = Some(candidate);
            latest = Some(row);
        }
    }
    Ok(latest)
}

pub fn capture(root: &Path, kind: &str, payload: &Value, received: Stamp) -> Result<Value> {
    let calendar = Calendar::load(root)?;
    let day = calendar.completed(received)?;
    let path = dataset_path(root, kind, day)?;
    ensure!(payload["symbol"] == "SPX", "Expected SPX observation");
    let (observed, data) = match kind {
        "mechanical" => {
            ensure!(
                payload["as_of"] == day.to_string()
                    && payload["stale_fallback"] != true
                    && matches!(payload["status"].as_str(), Some("AVAILABLE" | "DEGRADED")),
                "Expected a fresh SPX mechanical snapshot"
            );
            score(payload)?;
            let etf = &payload["leveraged_etf"];
            let funds = etf["funds"].as_array().into_iter().flatten();
            for row in std::iter::once(etf).chain(funds) {
                ensure!(available(row, received)?, "ETF data unavailable at receipt");
            }
            let mut data = pick(payload, &FLOW);
            data["leveraged_etf"] = pick(etf, &ETF);
            (
                timestamp(
                    payload["generated_at"]
                        .as_str()
                        .context("Missing generation timestamp")?,
                )?,
                data,
            )
        }
        "options" => {
            let observed = timestamp(payload["timestamp"].as_str().context("Missing timestamp")?)?;
            ensure!(
                observed.with_timezone(&New_York).date_naive() == day
                    && valid_chain(payload)
                    && payload["source_metadata"]["timestamp_kind"] != "export_header"
                    && matches!(
                        payload["source_metadata"]["provider"].as_str(),
                        Some("Cboe delayed quotes" | "Market Data")
                    ),
                "Expected a completed SPX quote chain"
            );
            (observed, payload.clone())
        }
        "occ_oi" | "occ_volume" => {
            let (date, source, key) = if kind == "occ_oi" {
                (
                    "excluded_expirations_through",
                    "OCC Series Search",
                    "series",
                )
            } else {
                ("session", "OCC Volume Query", "account_quantities")
            };
            ensure!(
                payload[date] == day.to_string()
                    && payload["source"] == source
                    && nonempty(&payload[key]),
                "Invalid OCC report or session changed during download"
            );
            (received, payload.clone())
        }
        _ => bail!("Unknown dataset"),
    };
    ensure!(
        (calendar.close(day)?..=received).contains(&observed),
        "Pre-close or future observation"
    );
    let mut row = json!({"dataset":kind,"entity":"SPX","observation_date":day,"data":data});
    let digest = format!("{:x}", Sha256::digest(canonical(&row)));
    let _guard = lock(&path.with_extension("json.lock"), true)?;
    let mut all = records(&path, kind, day)?;
    let last = all
        .iter()
        .max_by_key(|r| r["revision"].as_u64().unwrap_or(0));
    if let Some(prior) = last
        && prior["payload_hash"] == digest
    {
        return Ok(prior.clone());
    }
    let revision = last
        .and_then(|r| r["revision"].as_u64())
        .unwrap_or(0)
        .checked_add(1)
        .context("Revision overflow")?;
    let id = Sha256::digest(format!("{kind}|SPX|{day}|{revision}|{digest}"));
    row["fetched_at"] = json!(iso(received));
    row["revision"] = json!(revision);
    row["record_id"] = json!(format!("{id:x}"));
    row["payload_hash"] = json!(digest);
    row["supersedes_record_id"] = last.map_or(Value::Null, |r| r["record_id"].clone());
    all.push(row.clone());
    atomic(
        &path,
        &json!({"schema_version":"pit-versioned-observation-store/1.0","records":all}),
    )?;
    Ok(row)
}

pub fn collect(root: &Path, missing_only: bool, chain: Option<&str>) -> Result<Value> {
    ensure!(
        matches!(chain, None | Some("cboe" | "marketdata")),
        "Unsupported chain source"
    );
    let calendar = Calendar::load(root)?;
    let mut report = json!({});
    for kind in ["occ_oi", "occ_volume", "mechanical", "options"] {
        if chain.is_none() && kind == "options" {
            continue;
        }
        let load = || -> Result<Value> {
            let now = Utc::now();
            if missing_only
                && let Some(row) = archived_row(root, kind, calendar.completed(now)?, now)?
            {
                return Ok(row);
            }
            let value = match kind {
                "occ_oi" => quotes::fetch_series(root)?,
                "occ_volume" => quotes::fetch_volume(root)?,
                "mechanical" => crate::mechanical::refresh(root)?,
                "options" if chain == Some("cboe") => crate::cboe::load(root, "SPX")?,
                "options" if chain == Some("marketdata") => crate::marketdata::load(root)?,
                _ => bail!("Unknown dataset"),
            };
            capture(root, kind, &value, Utc::now())
        };
        report[kind] = match load() {
            Ok(row) => pick(&row, &["observation_date", "revision", "fetched_at"]),
            Err(error) => json!({"error":error.to_string()}),
        };
    }
    Ok(report)
}

fn first_session(root: &Path, last: Day) -> Result<Option<Day>> {
    let mut first = None;
    for kind in KINDS {
        let dir = root.join("runtime/validation").join(kind);
        if !dir.try_exists()? {
            continue;
        }
        for entry in fs::read_dir(dir)? {
            let path = entry?.path();
            if path.extension().is_some_and(|s| s == "json")
                && let Some(Ok(day)) = path
                    .file_stem()
                    .and_then(|s| s.to_str())
                    .map(str::parse::<Day>)
                && day <= last
            {
                first = Some(first.map_or(day, |prior: Day| prior.min(day)));
            }
        }
    }
    Ok(first)
}

pub fn inspect(root: &Path, cutoff: Stamp, prices: Option<&[Value]>) -> Result<Value> {
    let calendar = Calendar::load(root)?;
    let last = calendar.completed(cutoff)?;
    let mut counts = json!({"mechanical":0,"options":0,"occ_oi":0,"occ_volume":0,"momentum":0,"etf":0,"complete":0});
    let mut missing = Vec::new();
    let mut signals = Vec::new();
    let mut sessions = Vec::new();
    let mut found = false;
    if let Some(mut day) = first_session(root, last)? {
        while day <= last {
            let baseline = calendar.next(day)?;
            if calendar.session(day) {
                sessions.push(day);
                let deadline = calendar.close(baseline)?;
                let mut inputs = json!({});
                for kind in KINDS {
                    if let Some(row) = archived_row(root, kind, day, deadline.min(cutoff))? {
                        found = true;
                        counts[kind] = json!(counts[kind].as_u64().unwrap() + 1);
                        inputs[kind] = row;
                    }
                }
                if found {
                    let flow = &inputs["mechanical"]["data"];
                    let rotation = &flow["momentum_rotation"];
                    let etf = &flow["leveraged_etf"];
                    let date = day.to_string();
                    let momentum = rotation["as_of"] == date && nonempty(&rotation["securities"]);
                    let funds = etf["status"] == "AVAILABLE"
                        && etf["as_of"] == date
                        && etf["funds"].as_array().is_some_and(|rows| {
                            !rows.is_empty()
                                && rows.iter().all(|row| {
                                    row["observation_date"] == date
                                        && row["carried_forward"] != true
                                        && row["stale"] != true
                                        && positive(&row["nav"])
                                        && positive(&row["shares_outstanding"])
                                })
                        });
                    let complete = momentum && funds && inputs.get("options").is_some();
                    for (key, is_present) in [
                        ("momentum", momentum),
                        ("etf", funds),
                        ("complete", complete),
                    ] {
                        if is_present {
                            counts[key] = json!(counts[key].as_u64().unwrap() + 1);
                        }
                    }
                    if !complete {
                        missing.push(day);
                    }
                    if !flow.is_null() && deadline <= cutoff {
                        signals.push((
                            baseline,
                            score(flow)?,
                            inputs["mechanical"]["fetched_at"].clone(),
                        ));
                    }
                }
            }
            day = baseline;
        }
    }
    let status = if !found {
        "EMPTY"
    } else if missing.is_empty() {
        "CAPTURED"
    } else {
        "PARTIAL"
    };
    let mut report = json!({"as_of":iso(cutoff),"through_session":last,"coverage":counts,"incomplete_sessions":missing,"status":status});
    if let Some(prices) = prices {
        report["evaluation"] = crate::outcomes::evaluate(&sessions, &signals, prices)?;
    }
    Ok(report)
}
