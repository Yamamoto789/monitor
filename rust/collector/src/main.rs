use anyhow::{Context, Result, bail, ensure};
use chrono::Utc;
use monitor_collector::{
    archive,
    calendar::{Calendar, timestamp},
    files, provider, quotes, research, schedule, validation,
};
use serde_json::{Value, json};
use std::{
    env, fs,
    path::{Path, PathBuf},
    process::ExitCode,
    thread,
    time::{Duration, Instant},
};

const USAGE: &str = "monitor-collector [--root PROJECT] COMMAND
  sync inventory|dx-demo|dx-live|eod|snapshot [--verify] [--watch]
  letf [--if-stale]
  schedule [--list | --once | --loop [SECONDS]]
  journal slot|spx|daily|extended|evaluation|replay (JSON on stdin)
  research [--scheduled | --live | --watch | --status | --replay TIMESTAMP]
  status
  replay TIMESTAMP
  evaluate [--net-csv FILE] [--split-csv FILE]
  validation inspect [--as-of RFC3339]
  validation evaluate
  validation collect [--missing-only] [--chain cboe|marketdata]";

fn sync_quotes(root: &Path, mode: &str, args: &[&str]) -> Result<bool> {
    let watch = args.contains(&"--watch");
    let verify = args.contains(&"--verify");
    ensure!(
        matches!(
            mode,
            "inventory" | "dx-demo" | "dx-live" | "eod" | "snapshot"
        ) && (!verify || mode != "inventory")
            && args.len() == usize::from(watch) + usize::from(verify),
        "{USAGE}"
    );
    let mut feed = if mode == "dx-live" {
        Some(monitor_collector::licensed::Feed::from_env()?)
    } else {
        None
    };
    loop {
        match quotes::sync_with_feed(root, mode, verify, feed.as_mut()) {
            Ok(status) => println!("{status}"),
            Err(e) if !watch => return Err(e),
            Err(_) => eprintln!("SPX refresh failed, previous file preserved"),
        }
        if !watch {
            return Ok(true);
        }
        thread::sleep(Duration::from_secs(match mode {
            "dx-live" => 30,
            "inventory" | "eod" => 3600,
            _ => 900,
        }));
    }
}

fn snapshots(root: &Path, args: &[&str]) -> Result<bool> {
    let interval = match args {
        [] | ["--once"] | ["--list"] => None,
        ["--loop"] => Some(1800),
        ["--loop", seconds] => Some(seconds.parse::<u64>()?),
        _ => bail!("{USAGE}"),
    };
    ensure!(interval != Some(0), "--loop requires a positive interval");
    let list = args == ["--list"];
    loop {
        let result = schedule::run(root, Utc::now(), list, |job| {
            provider::snapshot(root, &job.symbol, &job.source)
        })?;
        if !list {
            println!("{}", serde_json::to_string(&result)?);
        }
        let Some(seconds) = interval else {
            return Ok(result.failed.is_empty());
        };
        thread::sleep(Duration::from_secs(seconds));
    }
}

fn collect(root: &Path, args: &[&str]) -> Result<bool> {
    ensure!(
        matches!(args, [] | ["--scheduled" | "--live" | "--watch"]),
        "Invalid research mode"
    );
    let scheduled = args == ["--scheduled"];
    let watch = args == ["--watch"];
    let calendar = Calendar::load(root)?;
    let data = archive::data_dir(root)?;
    let path = data.join("research-status.json");
    let mut due = Instant::now();
    loop {
        let start = Instant::now();
        {
            let Some(_guard) = files::lock(&path.with_extension("lock"), false)? else {
                eprintln!("已有收集工作執行中，略過本輪。");
                return Ok(scheduled);
            };
            if scheduled {
                return research::scheduled(
                    &path,
                    &calendar,
                    fs2::available_space(&data)?,
                    Utc::now,
                    |task| research::collect(root, &calendar, task),
                );
            }
            match research::run(root, &calendar, watch || args == ["--live"], start >= due) {
                Ok(true) => due = Instant::now() + Duration::from_secs(21600),
                Ok(false) => {}
                Err(_) if watch => eprintln!("Research update failed"),
                Err(error) => return Err(error),
            }
        }
        if !watch {
            return Ok(true);
        }
        thread::sleep(
            Duration::from_secs(900)
                .saturating_sub(start.elapsed())
                .max(Duration::from_secs(1)),
        );
    }
}

fn evaluate(root: &Path, data: &Path, db: &Path, mut args: &[&str]) -> Result<Value> {
    let mut net = None;
    let mut split = None;
    while let [flag, file, rest @ ..] = args {
        let slot = match *flag {
            "--net-csv" if net.is_none() => &mut net,
            "--split-csv" if split.is_none() => &mut split,
            _ => bail!("{USAGE}"),
        };
        *slot = Some(
            fs::read_to_string(file)?
                .trim_start_matches('\u{feff}')
                .to_owned(),
        );
        args = rest;
    }
    ensure!(args.is_empty(), "Missing CSV path");
    let result = archive::evaluate(db, net.as_deref(), split.as_deref())?;
    let file = if split.is_some() {
        root.join("runtime/split-study.json")
    } else if net.is_some() {
        root.join("runtime/net-study.json")
    } else {
        data.join("model-study.json")
    };
    files::atomic(&file, &result)?;
    Ok(result)
}

fn validate(root: &Path, args: &[&str]) -> Result<(Value, bool)> {
    match args {
        ["inspect"] | ["inspect", "--as-of", _] => {
            let now = Utc::now();
            let cutoff = args
                .get(2)
                .map(|s| timestamp(s))
                .transpose()?
                .unwrap_or(now);
            ensure!(cutoff <= now, "--as-of cannot be in the future");
            Ok((validation::inspect(root, cutoff, None)?, true))
        }
        ["evaluate"] => {
            let cutoff = Calendar::load(root)?.completed(Utc::now())?;
            let (prices, _) = monitor_collector::daily::histories(vec!["SPY".into()], cutoff);
            let report = validation::inspect(
                root,
                Utc::now(),
                Some(
                    prices["SPY"]
                        .as_array()
                        .context("SPY history unavailable")?,
                ),
            )?;
            let ok = report["evaluation"]["observations"]
                .as_u64()
                .is_some_and(|n| n > 0);
            Ok((report, ok))
        }
        ["collect", flags @ ..] => {
            let (missing, chain) = match flags {
                [] => (false, None),
                ["--missing-only"] => (true, None),
                ["--chain", kind] => (false, Some(*kind)),
                ["--missing-only", "--chain", kind] | ["--chain", kind, "--missing-only"] => {
                    (true, Some(*kind))
                }
                _ => bail!("{USAGE}"),
            };
            let result = validation::collect(root, missing, chain)?;
            let ok = result
                .as_object()
                .unwrap()
                .values()
                .all(|v| v.get("error").is_none());
            Ok((result, ok))
        }
        _ => bail!("{USAGE}"),
    }
}

fn journal(root: &Path, task: &str, request: &Value) -> Result<Value> {
    ensure!(
        matches!(
            task,
            "slot" | "spx" | "daily" | "extended" | "evaluation" | "replay"
        ),
        "Unknown journal task"
    );
    let db = Path::new(
        request["db"]
            .as_str()
            .context("Missing journal database path")?,
    );
    ensure!(
        db.is_absolute() && db.file_name().is_some(),
        "Journal database must be an absolute file path"
    );
    if task == "slot" {
        let now = request
            .get("now")
            .map(|t| timestamp(t.as_str().context("Expected RFC3339 now")?))
            .transpose()?
            .unwrap_or_else(Utc::now);
        return Ok(json!(Calendar::load(root)?.quote_slot(now)));
    }
    if task == "replay" {
        let stamp = request["stamp"]
            .as_str()
            .context("Missing journal replay stamp")?;
        timestamp(stamp)?;
        let (expected, actual) = archive::replay_metrics(root, db, stamp)?;
        return Ok(json!({"expected":expected,"actual":actual}));
    }
    research::collect_to(root, &Calendar::load(root)?, task, db)
}

fn run() -> Result<bool> {
    let argv: Vec<_> = env::args().skip(1).collect();
    let args: Vec<_> = argv.iter().map(String::as_str).collect();
    let (root, args) = match args.as_slice() {
        ["--root", path, rest @ ..] => (PathBuf::from(path).canonicalize()?, rest),
        other => (env::current_dir()?, other),
    };
    let root = root.as_path();
    let (result, ok) = match args {
        ["--help" | "-h"] => {
            println!("{USAGE}");
            return Ok(true);
        }
        ["journal", task] => {
            use std::io::Read;
            let mut payload = Vec::new();
            std::io::stdin()
                .lock()
                .take(65537)
                .read_to_end(&mut payload)?;
            ensure!(payload.len() <= 65536, "Journal request too large");
            let request: Value = serde_json::from_slice(&payload)?;
            (journal(root, task, &request)?, true)
        }
        ["sync", mode, flags @ ..] => return sync_quotes(root, mode, flags),
        ["letf", flags @ ..] => {
            ensure!(matches!(flags, [] | ["--if-stale"]), "{USAGE}");
            let value = monitor_leverage::collect_live(root, !flags.is_empty())
                .map_err(anyhow::Error::msg)?;
            let ok = value["status"] != "UNAVAILABLE";
            (value, ok)
        }
        ["schedule", rest @ ..] => return snapshots(root, rest),
        ["validation", rest @ ..] => validate(root, rest)?,
        _ => {
            let data = archive::data_dir(root)?;
            let db = data.join("research.sqlite3");
            match args {
                ["status"] | ["research", "--status"] => {
                    let state = files::read_optional(&data.join("research-status.json"))?;
                    (
                        json!({"database":db,"inventory":archive::inventory(&db)?,"state":state}),
                        true,
                    )
                }
                ["replay", stamp] | ["research", "--replay", stamp] => {
                    let result = archive::replay(root, &db, stamp)?;
                    let ok = result["identical"] == true;
                    (result, ok)
                }
                ["research", rest @ ..] => return collect(root, rest),
                ["evaluate", rest @ ..] => (evaluate(root, &data, &db, rest)?, true),
                _ => bail!("{USAGE}"),
            }
        }
    };
    println!("{result}");
    Ok(ok)
}

fn main() -> ExitCode {
    match run() {
        Ok(true) => ExitCode::SUCCESS,
        Ok(false) => ExitCode::FAILURE,
        Err(error) => {
            eprintln!("{error:#}");
            ExitCode::FAILURE
        }
    }
}

#[cfg(test)]
mod journal_tests {
    use super::*;

    fn engine(root: &Path) -> Result<()> {
        fs::create_dir(root.join("config"))?;
        fs::write(
            root.join("config/market_holidays.json"),
            serde_json::to_vec(
                &json!({"US_EQUITY":{"years_covered":[2026],"closed":["2026-12-25"],"early_close":{"2026-12-24":"13:00"}}}),
            )?,
        )?;
        Ok(())
    }

    #[test]
    fn date_slots_need_no_database_and_accept_early_closes() -> Result<()> {
        let tmp = tempfile::tempdir()?;
        engine(tmp.path())?;
        let db = tmp.path().join("unused.sqlite3");
        for (now, expected) in [
            ("2026-12-24T17:56:00Z", json!("2026-12-24/last")),
            ("2026-12-25T15:00:00Z", Value::Null),
        ] {
            assert_eq!(
                journal(tmp.path(), "slot", &json!({"db":db,"now":now}))?,
                expected
            );
        }
        assert!(!db.exists());
        assert!(journal(tmp.path(), "slot", &json!({"db":"relative.sqlite3"})).is_err());
        Ok(())
    }

    #[test]
    fn evaluation_writes_only_beside_supplied_database() -> Result<()> {
        let tmp = tempfile::tempdir()?;
        engine(tmp.path())?;
        let db = tmp.path().join("journal/research.sqlite3");
        let day = "2026-12-21";
        let row = json!({"day":day,"close":100.,"score":50.});
        archive::append(&db, [("seven", day, &row, None)])?;
        let out = journal(tmp.path(), "evaluation", &json!({"db":db}))?;
        assert_eq!(out, json!({"observed":day,"native_days":0,"forecasts":0}));
        let report = files::read_json(&db.with_file_name("model-study.json"))?;
        assert_eq!(report["baselineEnd"], day);
        assert!(!tmp.path().join("runtime").exists());
        Ok(())
    }

    #[test]
    fn replay_returns_full_recorded_and_recomputed_values() -> Result<()> {
        let tmp = tempfile::tempdir()?;
        fs::create_dir(tmp.path().join("scripts"))?;
        fs::write(
            tmp.path().join("scripts/price_chain.cjs"),
            "const {snapshot,rates}=JSON.parse(require('node:fs').readFileSync(0,'utf8'));process.stdout.write(JSON.stringify({stamp:snapshot.timestamp,rate:rates[0],total:snapshot.data.total}));",
        )?;
        let stamp = "2026-12-21T15:02:11+00:00";
        let db = tmp.path().join("archive/research.sqlite3");
        let expected = json!({"curve":["2026-12-18",4.25],"total":1});
        archive::append(
            &db,
            [(
                "spx",
                stamp,
                &expected,
                Some(&json!({"timestamp":stamp,"data":{"total":2}})),
            )],
        )?;
        let out = journal(tmp.path(), "replay", &json!({"db":db,"stamp":stamp}))?;
        assert_eq!(
            out,
            json!({"expected":expected,"actual":{"stamp":stamp,"rate":expected["curve"],"total":2}})
        );
        Ok(())
    }
}
