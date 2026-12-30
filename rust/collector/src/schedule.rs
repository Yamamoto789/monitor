use crate::{
    calendar::Stamp,
    files::{atomic, lock, read_json},
};
use anyhow::{Context, Result, ensure};
use chrono::{Datelike, NaiveTime};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use std::{fs, path::Path};

#[derive(Debug, Deserialize)]
pub struct Job {
    pub symbol: String,
    pub source: String,
    pub after_utc: String,
    pub weekdays: Vec<u8>,
}

impl Job {
    fn parse(raw: &Value) -> Result<Self> {
        let job: Self = serde_json::from_value(raw.clone())?;
        ensure!(
            !job.symbol.is_empty()
                && !matches!(job.symbol.as_str(), "." | "..")
                && job
                    .symbol
                    .bytes()
                    .all(|c| c.is_ascii_alphanumeric() || b"._-".contains(&c)),
            "invalid job symbol"
        );
        ensure!(!job.source.trim().is_empty(), "invalid job source");
        ensure!(job.weekdays.iter().all(|x| *x <= 6), "invalid weekdays");
        NaiveTime::parse_from_str(&job.after_utc, "%H:%M")?;
        Ok(job)
    }

    pub fn due(&self, at: Stamp, exists: bool) -> Result<bool> {
        Ok(!exists
            && self
                .weekdays
                .contains(&(at.weekday().num_days_from_monday() as u8))
            && at.time() >= NaiveTime::parse_from_str(&self.after_utc, "%H:%M")?)
    }
}

fn exists(directory: &Path, symbol: &str, at: Stamp) -> Result<bool> {
    if !directory.try_exists()? {
        return Ok(false);
    }
    let day = at.format("%Y%m%d").to_string();
    for entry in fs::read_dir(directory)? {
        let entry = entry?;
        if entry.file_name().to_string_lossy().starts_with(&day)
            && entry.file_type()?.is_dir()
            && entry.path().join(format!("{symbol}.json")).is_file()
        {
            return Ok(true);
        }
    }
    Ok(false)
}

#[derive(Default, Debug, Serialize)]
pub struct Report {
    pub ran: Vec<String>,
    pub skipped: Vec<String>,
    pub failed: Vec<Value>,
}

pub fn run<F>(root: &Path, at: Stamp, list: bool, mut fetch: F) -> Result<Report>
where
    F: FnMut(&Job) -> Result<Value>,
{
    let config = read_json(&root.join("config/snapshot_schedule.json"))?;
    let directory = root.join("snapshots");
    let mut report = Report::default();
    for (index, raw) in config["jobs"]
        .as_array()
        .context("No jobs array")?
        .iter()
        .enumerate()
    {
        let name = if raw.is_object() {
            format!(
                "{}@{}",
                raw["symbol"].as_str().unwrap_or("?"),
                raw["source"].as_str().unwrap_or("?")
            )
        } else {
            format!("jobs[{index}]")
        };
        let outcome = (|| -> Result<bool> {
            let job = Job::parse(raw)?;
            let saved = exists(&directory, &job.symbol, at)?;
            let due = job.due(at, saved)?;
            if list {
                let state = if saved {
                    "今日已抓"
                } else if due {
                    "到期,待執行"
                } else {
                    "未到期"
                };
                println!(
                    "{:>8} @{:<8} after {} UTC weekdays={:?} -> {}",
                    job.symbol, job.source, job.after_utc, job.weekdays, state
                );
                return Ok(false);
            }
            if !due {
                return Ok(false);
            }
            let lock_path = directory
                .join("_scheduler")
                .join(format!("{}.lock", job.symbol));
            let Some(_guard) = lock(&lock_path, false)? else {
                return Ok(false);
            };
            if exists(&directory, &job.symbol, at)? {
                return Ok(false);
            }
            let data = fetch(&job)?;
            ensure!(data["symbol"] == job.symbol, "Snapshot symbol mismatch");
            ensure!(
                data["market"] == "CRYPTO"
                    || data["intraday_outlook"]["session"]["state"] == "closed",
                "post-close snapshot requires session state=closed"
            );
            let run = directory.join(at.format("%Y%m%d_%H%M%S").to_string());
            ensure!(!run.is_symlink(), "Unexpected snapshot path");
            atomic(&run.join(format!("{}.json", job.symbol)), &data)?;
            Ok(true)
        })();
        match outcome {
            Ok(true) => report.ran.push(name),
            Ok(false) => report.skipped.push(name),
            Err(e) => {
                eprintln!("jobs[{index}]: {e}");
                report
                    .failed
                    .push(json!({"job":name,"error":e.to_string()}));
            }
        }
    }
    Ok(report)
}
