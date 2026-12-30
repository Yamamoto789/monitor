//! Exchange-local forecast collection. One immutable pending file per session,
//! with a per-symbol lock across scheduling, quote acquisition and journal writes.

use crate::{V, calibration, json, number, read_json, truth};
use chrono::{DateTime, Datelike, NaiveTime, SecondsFormat, Timelike, Utc};
use chrono_tz::Tz;
use std::{
    fs::{self, File, OpenOptions},
    io::{BufRead, BufReader, Write},
    path::{Path, PathBuf},
};
use tempfile::NamedTempFile;

type Result<T> = std::result::Result<T, String>;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Mode<'a> {
    List,
    Once,
    Record(Option<&'a str>),
    Settle(Option<&'a str>),
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum State {
    Record,
    Settle,
    Skip,
}
impl State {
    fn label(self) -> &'static str {
        match self {
            Self::Record => "record",
            Self::Settle => "settle",
            Self::Skip => "skip",
        }
    }
}

struct Job {
    symbol: String,
    day: String,
    record: bool,
    settle: bool,
    pending: PathBuf,
    settled: PathBuf,
    series: PathBuf,
}

fn text<'a>(row: &'a V, key: &str) -> Result<&'a str> {
    row[key]
        .as_str()
        .filter(|s| !s.trim().is_empty())
        .ok_or_else(|| format!("Missing {key}"))
}
fn io(e: std::io::Error) -> String {
    e.to_string()
}

impl Job {
    fn new(dir: &Path, raw: &V, now: DateTime<Utc>) -> Result<Self> {
        let symbol = text(raw, "symbol")?.to_ascii_uppercase();
        if matches!(symbol.as_str(), "." | "..")
            || !symbol
                .bytes()
                .all(|b| b.is_ascii_alphanumeric() || b"_.-".contains(&b))
        {
            return Err("Invalid calibration symbol".into());
        }
        text(raw, "source")?;
        let zone = text(raw, "timezone")?
            .parse::<Tz>()
            .map_err(|_| "Invalid timezone")?;
        let local = now.with_timezone(&zone);
        let day = local.date_naive().to_string();
        let weekdays = raw["weekdays"].as_array().ok_or("Missing weekdays")?;
        if weekdays.iter().any(|v| v.as_u64().is_none_or(|d| d > 6)) {
            return Err("Invalid calibration weekdays".into());
        }
        let active = weekdays
            .iter()
            .any(|v| v == local.weekday().num_days_from_monday());
        let minute = |name: &str| -> Result<u32> {
            let t = NaiveTime::parse_from_str(text(raw, name)?, "%H:%M")
                .map_err(|_| format!("Invalid {name}"))?;
            Ok(t.num_seconds_from_midnight() / 60)
        };
        let record = minute("record_after_local")?;
        let settle = minute("settle_after_local")?;
        if record >= settle {
            return Err("Record time must precede settlement".into());
        }
        let current = local.num_seconds_from_midnight() / 60;
        let filename = format!("{symbol}-{day}.json");
        Ok(Self {
            pending: dir.join("pending").join(&filename),
            settled: dir.join("settled").join(filename),
            series: dir.join(format!("{symbol}.jsonl")),
            symbol,
            day,
            record: active && (record..settle).contains(&current),
            settle: active && current >= settle,
        })
    }
    fn status(&self) -> Result<(State, bool, bool)> {
        let pending = self.pending.try_exists().map_err(io)?;
        let settled = self.settled.try_exists().map_err(io)?;
        let state = if settled {
            State::Skip
        } else if pending && self.settle {
            State::Settle
        } else if !pending && self.record {
            State::Record
        } else {
            State::Skip
        };
        Ok((state, pending, settled))
    }
    fn allows(&self, mode: Mode, state: State) -> bool {
        let wanted = match (mode, state) {
            (_, State::Skip) | (Mode::List, _) => return false,
            (Mode::Once, _) => return true,
            (Mode::Record(k), State::Record) | (Mode::Settle(k), State::Settle) => k,
            _ => return false,
        };
        wanted.is_none_or(|k| self.symbol.eq_ignore_ascii_case(k))
    }
    fn lock(&self, base: &Path) -> Result<File> {
        let dir = base.join(".locks");
        fs::create_dir_all(&dir).map_err(io)?;
        let path = dir.join(format!("{}.lock", self.symbol));
        if path.is_symlink() {
            return Err("Unexpected calibration lock symlink".into());
        }
        let lock = OpenOptions::new()
            .create(true)
            .append(true)
            .open(path)
            .map_err(io)?;
        lock.lock().map_err(io)?;
        Ok(lock)
    }
}

fn freeze(report: &V) -> Result<V> {
    if report["intraday_outlook"]["status"] != "available" {
        return Err("intraday outlook unavailable; forecast was not recorded".into());
    }
    if truth(&report["data_quality"]["stale"]) {
        return Err("source quote is stale; forecast was not recorded".into());
    }
    calibration::observation_from_report(report)
}

fn settlement(observation: V, raw: &V) -> Result<V> {
    let date = |row: &V, key: &str| {
        row[key]
            .as_str()
            .and_then(|s| s.get(..10))
            .unwrap_or("missing")
            .to_owned()
    };
    let forecast = date(&observation, "forecast_timestamp");
    let source = date(raw, "timestamp");
    if forecast == "missing" || source != forecast {
        return Err(format!(
            "settlement source date {source} does not match forecast {forecast}"
        ));
    }
    let session = raw
        .get("session")
        .unwrap_or(&raw["intraday_outlook"]["session"]);
    let close = &raw["underlying_price"];
    let high = &session["high"];
    let low = &session["low"];
    let (Some(c), Some(h), Some(l)) = (close.as_f64(), high.as_f64(), low.as_f64()) else {
        return Err("Missing settlement close or post-forecast range".into());
    };
    let mut row = settle_prices(observation, c, h, l)?;
    row["actual_close"] = close.clone();
    row["actual_post_forecast_high"] = high.clone();
    row["actual_post_forecast_low"] = low.clone();
    Ok(row)
}

pub fn settle_prices(mut observation: V, c: f64, h: f64, l: f64) -> Result<V> {
    if ![c, h, l].iter().all(|x| x.is_finite()) {
        return Err("Invalid settlement price".into());
    }
    if c <= 0. || l <= 0. || l > h {
        return Err("actual close/post-forecast high/low must be positive and low <= high".into());
    }
    let spot = observation["spot_at_forecast"]
        .as_f64()
        .filter(|s| *s > 0.)
        .ok_or("forecast observation is missing spot_at_forecast")?;
    let mut outcomes = json!({});
    for (key, level) in crate::items(&observation["touch_levels"]) {
        if let Some(price) = number(&level["price"]) {
            outcomes[key] = json!(if price >= spot {
                h >= price
            } else {
                l <= price
            });
        }
    }
    observation["actual_close"] = json!(c);
    observation["actual_post_forecast_high"] = json!(h);
    observation["actual_post_forecast_low"] = json!(l);
    observation["touch_outcomes"] = outcomes;
    observation["settled_at"] = json!(Utc::now().to_rfc3339_opts(SecondsFormat::Micros, true));
    Ok(observation)
}

fn write_row(out: &mut NamedTempFile, value: &V) -> Result<()> {
    serde_json::to_writer(&mut *out, value).map_err(|e| e.to_string())?;
    out.write_all(b"\n").map_err(io)?;
    out.as_file().sync_all().map_err(io)
}

fn save_new(path: &Path, row: &V) -> Result<()> {
    let parent = path.parent().ok_or("Missing observation directory")?;
    fs::create_dir_all(parent).map_err(io)?;
    let mut temp = NamedTempFile::new_in(parent).map_err(io)?;
    write_row(&mut temp, row)?;
    temp.persist_noclobber(path)
        .map_err(|e| e.error.to_string())?;
    Ok(())
}

// The journal is committed first. If the process is interrupted before the
// second file is published, complete it from the exact same frozen observation
// on retry, without another quote request or a duplicate calibration record.
fn commit(job: &Job, pending: V, fetch: impl FnOnce() -> Result<V>) -> Result<V> {
    if job.series.is_symlink() {
        return Err("Unexpected calibration journal symlink".into());
    }
    let mut temp = NamedTempFile::new_in(job.series.parent().unwrap()).map_err(io)?;
    if job.series.try_exists().map_err(io)? {
        let mut file = BufReader::new(File::open(&job.series).map_err(io)?);
        let mut line = String::new();
        let mut previous = None;
        while file.read_line(&mut line).map_err(io)? > 0 {
            if !line.trim().is_empty() {
                let row: V = serde_json::from_str(&line).map_err(|e| e.to_string())?;
                if !row.is_object() {
                    return Err("Invalid calibration observation".into());
                }
                if row["recorded_at"] == pending["recorded_at"]
                    && row["forecast_timestamp"] == pending["forecast_timestamp"]
                    && row["symbol"] == pending["symbol"]
                    && row["actual_close"].as_f64().is_some_and(|v| v > 0.)
                {
                    previous = Some(row);
                }
            }
            temp.write_all(line.as_bytes()).map_err(io)?;
            if !line.ends_with('\n') {
                temp.write_all(b"\n").map_err(io)?;
            }
            line.clear();
        }
        if let Some(row) = previous {
            return Ok(row);
        }
    }
    let row = settlement(pending, &fetch()?)?;
    write_row(&mut temp, &row)?;
    temp.persist(&job.series).map_err(|e| e.error.to_string())?;
    Ok(row)
}

fn check_symbol(job: &Job, report: &V) -> Result<()> {
    if !text(report, "symbol")?.eq_ignore_ascii_case(&job.symbol) {
        return Err("Calibration symbol mismatch".into());
    }
    Ok(())
}

/// Load the project schedule, select each local trading date, and isolate
/// individual job failures. The callback receives the host's snapshot request.
pub fn run(
    root: &Path,
    now: DateTime<Utc>,
    mode: Mode,
    mut fetch: impl FnMut(&V) -> Result<V>,
) -> Result<V> {
    let config = read_json(&root.join("config/calibration_schedule.json"))?;
    let dir = root.join("calibration");
    let mut stats = json!({"recorded":[],"settled":[],"skipped":[],"failed":[]});
    let mut listing = vec![];
    for (index, raw) in config["jobs"]
        .as_array()
        .ok_or("Missing calibration jobs")?
        .iter()
        .enumerate()
    {
        let name = format!(
            "{}@{}",
            raw["symbol"].as_str().unwrap_or("?"),
            raw["source"].as_str().unwrap_or("?")
        );
        let mut action = State::Skip;
        let operation = (|| -> Result<&'static str> {
            let job = Job::new(&dir, raw, now)?;
            let (state, pending, settled) = job.status()?;
            action = state;
            if mode == Mode::List {
                listing.push(json!({"job":name,"session_date":job.day,"state":state.label(),"pending":pending,"settled":settled}));
                return Ok("skipped");
            }
            if !job.allows(mode, state) {
                return Ok("skipped");
            }
            let _lock = job.lock(&dir)?;
            if job.status()?.0 != state {
                return Ok("skipped");
            }
            let mut req = json!({"query":{"symbol":raw["symbol"],"source":raw["source"]}});
            if state == State::Record
                && let Some(model) = raw["dealer_model"].as_str()
            {
                req["query"]["dealer_model"] = json!(model);
            }
            let mut fetch_report = || -> Result<V> {
                let report = fetch(&req)?;
                check_symbol(&job, &report)?;
                Ok(report)
            };
            match state {
                State::Record => {
                    let report = fetch_report()?;
                    let value = freeze(&report)?;
                    save_new(&job.pending, &value)?;
                    Ok("recorded")
                }
                State::Settle => {
                    if job.pending.is_symlink() {
                        return Err("Unexpected pending observation symlink".into());
                    }
                    let pending = read_json(&job.pending)?;
                    check_symbol(&job, &pending)?;
                    let settled = commit(&job, pending, fetch_report)?;
                    save_new(&job.settled, &settled)?;
                    fs::remove_file(&job.pending).map_err(io)?;
                    Ok("settled")
                }
                State::Skip => Ok("skipped"),
            }
        })();
        match operation {
            Ok(key) => stats[key].as_array_mut().unwrap().push(json!(name)),
            Err(e) if mode == Mode::List => return Err(format!("jobs[{index}]: {e}")),
            Err(e) => stats["failed"]
                .as_array_mut()
                .unwrap()
                .push(json!({"job":name,"action":action.label(),"error":e})),
        }
    }
    Ok(if mode == Mode::List {
        V::Array(listing)
    } else {
        stats
    })
}
