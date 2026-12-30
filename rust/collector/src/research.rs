//! Independent research jobs, with crash-safe state, low-disk guard and slot deduplication.
use crate::{
    archive,
    calendar::{Calendar, Day, Stamp, iso, timestamp},
    files::{atomic, read_json, read_optional},
    provider, quotes,
};
use anyhow::{Context, Result, ensure};
use chrono::{Datelike, Duration, Timelike, Utc};
use chrono_tz::America::New_York;
use serde_json::{Value, json};
use std::path::Path;

pub const MIN_FREE: u64 = 4 * 1024 * 1024 * 1024;
pub const TASKS: [&str; 4] = ["spx", "daily", "extended", "evaluation"];

pub fn due(calendar: &Calendar, name: &str, entry: &Value, now: Stamp) -> Result<bool> {
    if name == "spx" {
        return Ok(calendar
            .quote_slot(now)
            .is_some_and(|slot| entry["slot"] != slot));
    }
    let Some(attempt) = entry["attempt"].as_str() else {
        return Ok(true);
    };
    let elapsed = now - timestamp(attempt)?;
    let period = if entry["error"].is_string() {
        Duration::minutes(30)
    } else if name == "extended" {
        Duration::hours(12)
    } else {
        Duration::hours(6)
    };
    Ok(entry["running"] == true || elapsed < Duration::zero() || elapsed >= period)
}

pub fn scheduled(
    path: &Path,
    calendar: &Calendar,
    free: u64,
    clock: impl Fn() -> Stamp,
    mut collect: impl FnMut(&str) -> Result<Value>,
) -> Result<bool> {
    let mut state = read_optional(path)?.unwrap_or_else(|| json!({}));
    ensure!(
        state.is_object()
            && TASKS
                .iter()
                .all(|&k| state.get(k).is_none_or(Value::is_object)),
        "Malformed research state"
    );
    state["checked"] = json!(iso(clock()));
    state["free_bytes"] = json!(free);
    if free < MIN_FREE {
        state["paused"] = json!("low_disk");
        atomic(path, &state)?;
        return Ok(false);
    }
    state.as_object_mut().unwrap().remove("paused");
    atomic(path, &state)?;
    let mut success = true;
    for name in TASKS {
        let now = clock();
        if state.get(name).is_none() {
            state[name] = json!({});
        }
        if !due(calendar, name, &state[name], now)? {
            continue;
        }
        state[name]["attempt"] = json!(iso(now));
        state[name]["running"] = json!(true);
        atomic(path, &state)?;
        let entry = state[name].as_object_mut().unwrap();
        match collect(name) {
            Ok(result) => {
                entry.remove("error");
                entry.insert("success".into(), json!(iso(clock())));
                entry.insert("result".into(), result);
                if name == "spx" {
                    entry.insert("slot".into(), json!(calendar.quote_slot(now)));
                }
            }
            Err(_) => {
                // Never put response bodies or credentials into public-facing status.
                entry.insert("error".into(), json!("CollectionError"));
                success = false;
            }
        }
        entry.remove("running");
        atomic(path, &state)?;
    }
    Ok(success)
}

pub fn validate_daily(root: &Path, rows: &[Value], cutoff: Day) -> Result<()> {
    let params = read_json(&root.join("config/mechanical_flow_params.json"))?;
    let keys = [
        "cta",
        "leveraged_etf_current_day",
        "liquidity",
        "momentum_unwind",
        "leadership_rotation",
        "leverage_stock",
        "forced_flow_confirmation",
    ];
    let weights: Vec<f64> = keys
        .iter()
        .map(|&k| {
            params["composite_weights"][k]
                .as_f64()
                .context("Missing weights")
        })
        .collect::<Result<_>>()?;
    ensure!(rows.len() == 126, "Incomplete daily series");
    let mut previous = Day::MIN;
    for (i, row) in rows.iter().enumerate() {
        let day: Day = row[0].as_str().context("Missing date")?.parse()?;
        ensure!(
            day > previous && day <= cutoff,
            "Daily observation out of order"
        );
        previous = day;
        let row = row.as_array().context("Invalid daily record")?;
        ensure!(
            row.len() == if i == 125 { 65 } else { 9 },
            "Incomplete scores"
        );
        if i == 125 {
            ensure!(row[1..9] == row[33..41], "Zero shock mismatch");
        }
        for chunk in row[1..].chunks_exact(8) {
            let values: Vec<_> = chunk
                .iter()
                .map(|x| {
                    x.as_f64()
                        .filter(|v| (0.0..=100.0).contains(v))
                        .context("Invalid factor")
                })
                .collect::<Result<_>>()?;
            let sum: f64 = weights.iter().zip(&values[1..]).map(|(w, x)| w * x).sum();
            ensure!((sum - values[0]).abs() <= 0.011, "Factor total mismatch");
        }
    }
    Ok(())
}

pub fn store_daily(root: &Path, path: &Path, baseline: &Value, cutoff: Day) -> Result<Value> {
    let rows = baseline["rows"].as_array().context("No daily scores")?;
    validate_daily(root, rows, cutoff)?;
    let study = &baseline["study"];
    let end = study["end"].as_str().context("Missing end")?;
    let last = rows.last().unwrap();
    let history = baseline["history"].as_array().context("Missing history")?;
    ensure!(
        last[0] == end && history.last().is_some_and(|row| row["day"] == end),
        "Observation date mismatch"
    );
    let mut batch = Vec::new();
    for day in history {
        batch.push((
            "seven",
            day["day"].as_str().context("No history date")?,
            day,
            None,
        ));
    }
    batch.push(("study", end, study, None));
    let model = &study["calibration"];
    let forecast;
    if let Some(fold) = model["folds"].as_array().and_then(|v| v.last())
        && fold["start"].as_str().context("Invalid fold")?
            >= model["freeze"].as_str().context("Invalid freeze")?
        && fold["end"] == end
    {
        forecast = json!({"base":last[1],"candidate":model["candidate"],"weights":fold["weights"],
                "trainedThrough":fold["trainedThrough"],"target":model["target"]});
        batch.push(("forecast", end, &forecast, None));
    }
    // Archive the dated sample and its forecast in one transaction.
    let counts = archive::append_counts(path, batch)?;
    let added: usize = ["seven", "study"]
        .iter()
        .filter_map(|name| counts.get(name))
        .sum();
    Ok(
        json!({"observed":end,"added":added,"forecast":model.as_object().is_some_and(|v|!v.is_empty())}),
    )
}

fn treasury(year: i32, cutoff: Day) -> Result<Vec<Value>> {
    let url = format!(
        "https://home.treasury.gov/resource-center/data-chart-center/interest-rates/daily-treasury-rates.csv/{year}/all?type=daily_treasury_yield_curve&field_tdr_date_value={year}&page&_format=csv"
    );
    let values = provider::curves(&provider::download(&url)?, &cutoff.to_string())?;
    Ok(serde_json::from_value(values)?)
}

fn rates(root: &Path) -> Value {
    let day = Utc::now().date_naive();
    if let Ok(mut current) = treasury(day.year(), day) {
        if current.len() < 30
            && let Ok(mut previous) = treasury(day.year() - 1, day)
        {
            previous.append(&mut current);
            current = previous.split_off(previous.len().saturating_sub(30));
        }
        if !current.is_empty() {
            return Value::Array(current);
        }
    }
    read_json(&root.join("docs/market.json"))
        .ok()
        .and_then(|v| v["rates"]["curves"].as_array().cloned())
        .map(Value::Array)
        .unwrap_or_else(|| json!([]))
}

pub fn check_chain(chain: &Value, now: Stamp, previous: Option<&Value>) -> Result<()> {
    let stamp = timestamp(chain["timestamp"].as_str().context("Missing timestamp")?)?;
    let local = stamp.with_timezone(&New_York);
    ensure!(
        (local.hour(), local.minute()) >= (9, 30),
        "Pre-market chain"
    );
    ensure!(
        (Duration::seconds(-5)..=Duration::minutes(30)).contains(&(now - stamp)),
        "Stale chain"
    );
    monotonic(stamp, previous)
}

fn monotonic(stamp: Stamp, previous: Option<&Value>) -> Result<()> {
    if let Some(prior) = previous {
        ensure!(
            stamp
                >= timestamp(
                    prior["timestamp"]
                        .as_str()
                        .context("Missing prior timestamp")?
                )?,
            "Older chain"
        );
    }
    Ok(())
}

pub fn collect(root: &Path, calendar: &Calendar, task: &str) -> Result<Value> {
    let db = archive::data_dir(root)?.join("research.sqlite3");
    collect_to(root, calendar, task, &db)
}

pub fn collect_to(root: &Path, calendar: &Calendar, task: &str, db: &Path) -> Result<Value> {
    match task {
        "daily" => {
            let cutoff = calendar.completed(Utc::now())?;
            let baseline = provider::baseline(root, &cutoff.to_string())?;
            store_daily(root, db, &baseline, cutoff)
        }
        "extended" => {
            let result = crate::mechanical::refresh_to(root, Some(db))?;
            ensure!(
                result["stale_fallback"] != true
                    && !result["current_mechanical_state"]["score"].is_null(),
                "No fresh score"
            );
            archive::local(db, &result)?;
            let state = &result["current_mechanical_state"];
            let rebalance = &state["leveraged_etf_rebalance"];
            Ok(
                json!({"observed":result["as_of"],"quality":result["status"],
                "rebalance_sessions":rebalance["historical_percentile_observations"],
                "rebalance_available":state["components"]["leveraged_etf_current_day"].is_number()}),
            )
        }
        "spx" => {
            let path = root.join("runtime/spx/dx-demo-verified.json");
            let chain = quotes::fetch_chain(root)?;
            let _guard = crate::files::lock(&path.with_extension("lock"), true)?;
            let previous = read_optional(&path)?;
            check_chain(&chain, Utc::now(), previous.as_ref())?;
            let added = archive::archive_quotes(root, db, &chain, &rates(root))?;
            check_chain(&chain, Utc::now(), read_optional(&path)?.as_ref())?;
            atomic(&path, &chain)?;
            Ok(
                json!({"observed":chain["timestamp"],"added":added,"contracts":chain["coverage"]["priced"]}),
            )
        }
        "evaluation" => {
            let report = archive::evaluate(db, None, None)?;
            atomic(&db.with_file_name("model-study.json"), &report)?;
            Ok(
                json!({"observed":report["baselineEnd"],"native_days":report["native"]["days"],"forecasts":report["prospective"]["logged"]}),
            )
        }
        _ => anyhow::bail!("Unknown research task"),
    }
}

pub fn run(root: &Path, calendar: &Calendar, live: bool, daily: bool) -> Result<bool> {
    let data = archive::data_dir(root)?;
    let db = data.join("research.sqlite3");
    if let Some(snapshot) = crate::mechanical::last_success(root) {
        archive::local(&db, &snapshot)?;
    }
    let refreshed = if daily {
        match collect(root, calendar, "daily") {
            Ok(_) => true,
            Err(_) if live => {
                eprintln!("Daily update unavailable");
                false
            }
            Err(e) => return Err(e),
        }
    } else {
        false
    };
    let path = root.join("runtime/spx/dx-demo-verified.json");
    let prior = read_optional(&path)?;
    if prior.is_some() || live {
        let curves = rates(root);
        if let Some(chain) = &prior {
            archive::archive_quotes(root, &db, chain, &curves)?;
        }
        if live {
            // A user-requested fetch may be after close. Scheduled sampling
            // separately requires an in-session quote no older than 30 minutes.
            let chain = quotes::fetch_chain(root)?;
            let stamp = timestamp(chain["timestamp"].as_str().context("Missing timestamp")?)?;
            monotonic(stamp, prior.as_ref())?;
            archive::archive_quotes(root, &db, &chain, &curves)?;
            monotonic(stamp, read_optional(&path)?.as_ref())?;
            atomic(&path, &chain)?;
        }
    }
    println!("{}", json!({"inventory":archive::inventory(&db)?}));
    Ok(refreshed)
}
