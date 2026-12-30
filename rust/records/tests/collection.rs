//! Synthetic inputs only. No server, credentials, provider or actual journal.
use chrono::{DateTime, Timelike, Utc};
use monitor_records::{
    attach_post_close_review,
    collection::{Mode, run},
};
use serde_json::{Value as V, json};
use std::{
    fs,
    path::Path,
    process::{Command, Stdio},
};

fn job() -> V {
    json!({"symbol":"SPX","source":"fixture","timezone":"America/New_York",
        "record_after_local":"10:00","settle_after_local":"16:20","weekdays":[0,1,2,3,4],"dealer_model":"sample"})
}
fn input() -> V {
    json!({"symbol":"SPX","timestamp":"2026-12-28T15:00:00Z","instrument_id":"SPX","underlying_price":100,
        "data_quality":{"contract_count":3,"stale":false},
        "intraday_outlook":{"status":"available","range_90":[92,110],"range_50":[98,101],"most_likely_close":101,
            "level_probabilities":[{"price":98,"already_touched_in_session":true},{"price":96,"type":"pivot","future_touch_probability":0.3},
            {"price":105,"touch_probability":0.6}],"simulation":{"dealer_gamma_regime":"positive"}}})
}
fn close() -> V {
    json!({"symbol":"SPX","timestamp":"2026-12-28T21:21:00Z","underlying_price":102,
        "intraday_outlook":{"session":{"state":"closed","session_date":"2026-12-28","high":106,"low":97}}})
}
fn at(time: &str) -> DateTime<Utc> {
    time.parse().unwrap()
}
fn fixture(jobs: V) -> tempfile::TempDir {
    let dir = tempfile::tempdir().unwrap();
    fs::create_dir(dir.path().join("config")).unwrap();
    fs::write(
        dir.path().join("config/calibration_schedule.json"),
        json!({"jobs":jobs}).to_string(),
    )
    .unwrap();
    dir
}
fn read(path: &Path) -> V {
    serde_json::from_slice(&fs::read(path).unwrap()).unwrap()
}
fn reference(root: &Path, times: &[&str]) -> V {
    let script = r#"import sys,json
from datetime import datetime
sys.path.insert(0,sys.argv[1])
from calibration_collector import job_state, session_date
from calibration import observation_from_report,settle_observation
args=json.load(sys.stdin)
job=args['job']
times=[datetime.fromisoformat(t.replace('Z','+00:00')) for t in args['times']]
pending=observation_from_report(args['input'])
settled=settle_observation(pending,actual_close=102,post_forecast_high=106,post_forecast_low=97)
print(json.dumps(dict(states=[[session_date(job,t),job_state(job,t,False,False),job_state(job,t,True,False)] for t in times],pending=pending,settled=settled)))"#;
    let mut child = Command::new("python3")
        .current_dir(root)
        .args(["-I", "-B", "-c", script])
        .arg(Path::new(env!("CARGO_MANIFEST_DIR")).join("../.."))
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .spawn()
        .unwrap();
    serde_json::to_writer(
        child.stdin.take().unwrap(),
        &json!({"times":times,"job":job(),"input":input()}),
    )
    .unwrap();
    let out = child.wait_with_output().unwrap();
    assert!(out.status.success());
    serde_json::from_slice(&out.stdout).unwrap()
}

#[test]
#[ignore = "Python reference comparison, run npm run test:parity"]
fn schedule_and_records_match_original_python() {
    let dir = fixture(json!([job()]));
    let root = dir.path();
    let times = [
        "2026-07-06T13:59:59Z",
        "2026-07-06T14:00:00Z",
        "2026-07-06T20:20:00Z",
        "2026-12-26T15:30:00Z",
        "2026-12-28T14:59:59Z",
        "2026-12-28T15:00:00Z",
        "2026-12-28T21:19:59Z",
        "2026-12-28T21:20:00Z",
        "2026-12-29T01:00:00Z",
    ];
    let reference = reference(root, &times);
    let listing = |stamp| run(root, at(stamp), Mode::List, |_| panic!()).unwrap();
    for (time, expected) in times.iter().zip(reference["states"].as_array().unwrap()) {
        let status = listing(time);
        assert_eq!(status[0]["session_date"], expected[0]);
        assert_eq!(status[0]["state"], expected[1]);
        let pending = root.join(format!(
            "calibration/pending/SPX-{}.json",
            expected[0].as_str().unwrap()
        ));
        fs::create_dir_all(pending.parent().unwrap()).unwrap();
        fs::write(&pending, "{}").unwrap();
        assert_eq!(listing(time)[0]["state"], expected[2]);
        fs::remove_file(pending).unwrap();
    }
    let morning = at(times[5]);
    let evening = at(times[7]);
    let pending = root.join("calibration/pending/SPX-2026-12-28.json");
    let settled = root.join("calibration/settled/SPX-2026-12-28.json");
    let journal = root.join("calibration/SPX.jsonl");
    run(root, morning, Mode::Settle(None), |_| panic!()).unwrap();
    run(root, morning, Mode::Record(Some("OTHER")), |_| panic!()).unwrap();
    let record = run(root, morning, Mode::Record(Some("spx")), |req| {
        assert_eq!(req["query"]["dealer_model"], "sample");
        Ok(input())
    })
    .unwrap();
    assert_eq!(record["recorded"], json!(["SPX@fixture"]));
    let mut observed = read(&pending);
    observed["recorded_at"] = reference["pending"]["recorded_at"].clone();
    assert_eq!(observed, reference["pending"]);
    run(root, morning, Mode::Once, |_| panic!()).unwrap();
    let result = run(root, evening, Mode::Settle(None), |_| Ok(close())).unwrap();
    assert_eq!(result["settled"], json!(["SPX@fixture"]));
    let mut actual = read(&settled);
    assert_eq!(actual, read(&journal));
    actual["recorded_at"] = reference["settled"]["recorded_at"].clone();
    actual["settled_at"] = reference["settled"]["settled_at"].clone();
    assert_eq!(actual, reference["settled"]);
    assert!(!pending.exists());
    run(root, evening, Mode::Once, |_| panic!()).unwrap();
    let mut review = close();
    attach_post_close_review(root, &mut review).unwrap();
    let forecast = &review["intraday_outlook"]["post_close_review"]["forecast"];
    assert_eq!(forecast["touch_evaluated"], 2);
    assert_eq!(forecast["touch_hit_count"], 1);
}

#[test]
fn rejects_stale_date_mismatch_and_bad_ranges_without_mutating_pending() {
    let tmp = fixture(json!([job()]));
    let root = tmp.path();
    let morning = at("2026-12-28T15:00:00Z");
    let evening = at("2026-12-28T21:20:00Z");
    let path = root.join("calibration/pending/SPX-2026-12-28.json");
    let mut stale = input();
    stale["data_quality"]["stale"] = json!(true);
    for bad in [stale, close()] {
        assert_eq!(
            run(root, morning, Mode::Once, |_| Ok(bad.clone())).unwrap()["failed"][0]["action"],
            "record"
        );
        assert!(!path.exists());
    }
    run(root, morning, Mode::Once, |_| Ok(input())).unwrap();
    let frozen = fs::read(&path).unwrap();
    let mut wrong = close();
    wrong["timestamp"] = json!("2026-12-27T21:20:00Z");
    let mut reversed = close();
    reversed["intraday_outlook"]["session"]["high"] = json!(80);
    let mut incomplete = close();
    incomplete["intraday_outlook"]["session"]["low"] = V::Null;
    for bad in [wrong, reversed, incomplete] {
        assert_eq!(
            run(root, evening, Mode::Once, |_| Ok(bad.clone())).unwrap()["failed"][0]["action"],
            "settle"
        );
        assert_eq!(fs::read(&path).unwrap(), frozen);
        assert!(!root.join("calibration/SPX.jsonl").exists());
    }
}

#[test]
fn concurrent_jobs_freeze_once_and_recover_after_journal_only_commit() {
    let tmp = fixture(json!([job()]));
    let root = tmp.path();
    let morning = at("2026-12-28T15:00:00Z");
    let evening = at("2026-12-28T21:20:00Z");
    let pending = root.join("calibration/pending/SPX-2026-12-28.json");
    let settled = root.join("calibration/settled/SPX-2026-12-28.json");
    let journal = root.join("calibration/SPX.jsonl");
    let count = std::thread::scope(|scope| {
        let threads: Vec<_> = (0..4)
            .map(|_| scope.spawn(|| run(root, morning, Mode::Once, |_| Ok(input())).unwrap()))
            .collect();
        threads
            .into_iter()
            .map(|t| t.join().unwrap()["recorded"].as_array().unwrap().len())
            .sum::<usize>()
    });
    assert_eq!(count, 1);
    let original = fs::read(&pending).unwrap();
    fs::write(&journal, "{bad").unwrap();
    let failed = run(root, evening, Mode::Once, |_| panic!()).unwrap();
    assert_eq!(failed["failed"][0]["action"], "settle");
    assert_eq!(fs::read_to_string(&journal).unwrap(), "{bad");
    fs::write(&journal, "{\"actual_close\":91}").unwrap();
    run(root, evening, Mode::Once, |_| Ok(close())).unwrap();
    let saved = fs::read(&settled).unwrap();
    let lines = fs::read_to_string(&journal).unwrap();
    assert_eq!(lines.lines().count(), 2);
    fs::write(&pending, original).unwrap();
    fs::remove_file(&settled).unwrap();
    let retried = run(root, evening, Mode::Once, |_| {
        panic!("must reuse existing settlement")
    })
    .unwrap();
    assert_eq!(retried["settled"], json!(["SPX@fixture"]));
    assert_eq!(fs::read(&settled).unwrap(), saved);
    assert_eq!(fs::read_to_string(&journal).unwrap(), lines);
    assert!(!pending.exists());
}

#[test]
fn cli_only_reads_fixtures_and_uses_host_json_protocol() {
    let mut cfg = job();
    cfg["weekdays"] = json!([0, 1, 2, 3, 4, 5, 6]);
    cfg["timezone"] = json!(if (6..18).contains(&Utc::now().hour()) {
        "UTC"
    } else {
        "Etc/GMT+12"
    });
    cfg["record_after_local"] = json!("00:01");
    cfg["settle_after_local"] = json!("23:59");
    let tmp = fixture(json!([cfg]));
    let root = tmp.path();
    let host = root.join("fixture-host");
    fs::write(&host,r#"#!/usr/bin/env node
const assert = require('node:assert/strict');
assert.equal(process.argv[2],'snapshot');
assert.deepEqual(JSON.parse(require('node:fs').readFileSync(0,'utf8')).query,
  {symbol:'SPX',source:'fixture',dealer_model:'sample'});
console.log(JSON.stringify({symbol:'SPX',underlying_price:100,timestamp:'2026-12-28T15:00:00Z',intraday_outlook:{status:'available'}}));
"#).unwrap();
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        fs::set_permissions(&host, fs::Permissions::from_mode(0o700)).unwrap();
    }
    let call = |args: &[&str]| {
        Command::new(env!("CARGO_BIN_EXE_monitor-calibration"))
            .env("MONITOR_BIN", &host)
            .arg("--root")
            .arg(root)
            .args(args)
            .output()
            .unwrap()
    };
    assert!(call(&["--list"]).status.success());
    assert!(!call(&["--loop", "0"]).status.success());
    assert!(!root.join("calibration").exists());
    let result = call(&["record", "SPX"]);
    assert!(result.status.success());
    let report: V = serde_json::from_slice(&result.stdout).unwrap();
    assert_eq!(report["recorded"], json!(["SPX@fixture"]));
    assert!(call(&["--once"]).status.success());
}
