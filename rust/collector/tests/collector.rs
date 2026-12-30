use anyhow::{Result, bail};
use chrono::Duration;
use monitor_collector::{
    archive,
    calendar::{Calendar, iso, timestamp},
    cboe, files, provider, quotes, research, schedule, validation,
};
use serde_json::{Value, json};
use std::{
    fs,
    path::{Path, PathBuf},
    process::{Command, Stdio},
};
use tempfile::TempDir;

fn repo() -> PathBuf {
    Path::new(env!("CARGO_MANIFEST_DIR"))
        .join("../..")
        .canonicalize()
        .unwrap()
}

fn fixture() -> Result<TempDir> {
    let temp = tempfile::tempdir()?;
    let config = temp.path().join("config");
    fs::create_dir(&config)?;
    for file in [
        "market_holidays.json",
        "mechanical_flow_params.json",
        "data_source_params.json",
    ] {
        fs::copy(repo().join("config").join(file), config.join(file))?;
    }
    Ok(temp)
}

fn oracle(input: Value) -> Result<Value> {
    let mut child = Command::new("python3")
        .current_dir(repo())
        .args(["-I", "-B", "rust/collector/tests/oracle.py"])
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .spawn()?;
    serde_json::to_writer(child.stdin.take().unwrap(), &input)?;
    let output = child.wait_with_output()?;
    assert!(output.status.success());
    Ok(serde_json::from_slice(&output.stdout)?)
}

fn close(a: &Value, b: &Value) {
    match (a, b) {
        (Value::Object(left), Value::Object(right)) => {
            assert_eq!(
                left.len(),
                right.len(),
                "{:?} {:?}",
                left.keys(),
                right.keys()
            );
            for (k, v) in left {
                close(v, &right[k]);
            }
        }
        (Value::Array(left), Value::Array(right)) => {
            assert_eq!(left.len(), right.len());
            for (x, y) in left.iter().zip(right) {
                close(x, y);
            }
        }
        (Value::Number(x), Value::Number(y)) => {
            let (x, y) = (x.as_f64().unwrap(), y.as_f64().unwrap());
            assert!(
                (x - y).abs() <= 2e-10 * 1.0_f64.max(y.abs()),
                "{x} differs from {y}"
            );
        }
        _ => assert_eq!(a, b),
    }
}

#[test]
#[ignore = "Python reference comparison, run npm run test:parity"]
fn calendar_matches_python_across_dst_holidays_and_final_slot() -> Result<()> {
    let root = fixture()?;
    let calendar = Calendar::load(root.path())?;
    let times = [
        "2026-07-06T13:47:00Z",
        "2026-12-28T13:47:00Z",
        "2026-12-28T14:44:59Z",
        "2026-12-28T14:45:00Z",
        "2026-12-24T17:47:00Z",
        "2026-12-24T17:55:00Z",
        "2026-12-24T18:00:00Z",
        "2026-12-25T16:00:00Z",
        "2026-12-26T16:00:00Z",
        "2026-12-28T21:00:00Z",
        "2027-01-01T21:00:00Z",
    ];
    let mut results = Vec::new();
    for t in times {
        let now = timestamp(t)?;
        results.push(json!([calendar.quote_slot(now), calendar.completed(now)?]));
    }
    assert_eq!(
        json!(results),
        oracle(json!({"op":"sessions","times":times}))?
    );
    Ok(())
}

#[test]
fn scheduler_lock_utc_idempotence_and_failure_isolation() -> Result<()> {
    let root = fixture()?;
    let root = root.path();
    let job =
        |symbol: &str| json!({"symbol":symbol,"after_utc":"16:05","weekdays":[0],"source":"test"});
    files::atomic(
        &root.join("config/snapshot_schedule.json"),
        &json!({"jobs":[job("BAD"),job("../escape"),job("SPX"),job("BTC"),job("BTC"),job("ETH")]}),
    )?;
    let at = timestamp("2026-12-28T16:05:00Z")?;
    let guard = files::lock(&root.join("snapshots/_scheduler/ETH.lock"), false)?;
    let early = schedule::run(root, at - Duration::seconds(1), false, |_| panic!())?;
    assert_eq!(early.skipped.len(), 5);
    let run = schedule::run(root, at, false, |job| {
        Ok(match job.symbol.as_str() {
            "BAD" => json!({"symbol":"BAD","intraday_outlook":{"session":{"state":"open"}}}),
            "BTC" => json!({"symbol":"BTC","market":"CRYPTO"}),
            "SPX" => json!({"symbol":"SPX","intraday_outlook":{"session":{"state":"closed"}}}),
            _ => panic!("Locked or invalid job executed"),
        })
    })?;
    assert_eq!(run.ran, ["SPX@test", "BTC@test"]);
    assert_eq!(run.skipped, ["BTC@test", "ETH@test"]);
    assert_eq!(run.failed.len(), 2);
    drop(guard);
    assert!(root.join("snapshots/20261228_160500/SPX.json").is_file());
    assert!(!root.join("snapshots/20261228_160500/BAD.json").exists());
    Ok(())
}

#[test]
fn research_retries_keep_last_success_and_redact_errors() -> Result<()> {
    let temp = fixture()?;
    let path = temp.path().join("research-status.json");
    let cal = Calendar::load(temp.path())?;
    let now = timestamp("2026-12-28T15:47:00Z")?;
    let normal = research::MIN_FREE;
    assert!(!research::scheduled(
        &path,
        &cal,
        normal - 1,
        || now,
        |_| panic!()
    )?);
    assert_eq!(files::read_json(&path)?["paused"], "low_disk");
    let mut called = vec![];
    assert!(!research::scheduled(
        &path,
        &cal,
        normal,
        || now,
        |name| {
            called.push(name.to_owned());
            if name == "daily" {
                bail!("private response")
            };
            Ok(json!({"contracts":1234}))
        }
    )?);
    assert_eq!(called, research::TASKS);
    assert!(!fs::read_to_string(&path)?.contains("private response"));
    assert!(research::scheduled(
        &path,
        &cal,
        normal,
        || now + Duration::minutes(5),
        |_| panic!()
    )?);
    let later = now + Duration::minutes(30);
    assert!(!research::scheduled(
        &path,
        &cal,
        normal,
        || later,
        |name| match name {
            "daily" => Ok(json!({})),
            "spx" => bail!("bad"),
            _ => panic!(),
        }
    )?);
    let state = files::read_json(&path)?;
    assert_eq!(state["spx"]["result"]["contracts"], 1234);
    assert!(state["daily"].get("error").is_none());
    assert!(state["spx"].get("running").is_none());
    assert!(research::scheduled(
        &path,
        &cal,
        normal,
        || later,
        |name| {
            assert_eq!(name, "spx");
            Ok(json!({}))
        }
    )?);
    assert!(research::due(
        &cal,
        "daily",
        &json!({"attempt":iso(now),"running":true}),
        now
    )?);
    assert!(!research::due(
        &cal,
        "extended",
        &json!({"attempt":iso(now)}),
        now + Duration::hours(6)
    )?);
    assert!(research::due(
        &cal,
        "daily",
        &json!({"attempt":iso(now)}),
        now + Duration::hours(6)
    )?);
    assert!(research::check_chain(&json!({"timestamp":iso(now)}), later, None).is_ok());
    assert!(
        research::check_chain(
            &json!({"timestamp":iso(now)}),
            later + Duration::seconds(1),
            None
        )
        .is_err()
    );
    assert!(
        research::check_chain(
            &json!({"timestamp":iso(now)}),
            now,
            Some(&json!({"timestamp":iso(later)}))
        )
        .is_err()
    );
    Ok(())
}

#[test]
fn archive_revisions_are_atomic_and_idempotent() -> Result<()> {
    let tmp = fixture()?;
    let db = tmp.path().join("test.sqlite3");
    let a = json!({"net":1});
    let b = json!({"net":2});
    let chain = json!({"data":[5]});
    let updated = json!({"data":[5],"received_at":"changed"});
    let row = ("spx", "2026-12-24", &a, Some(&chain));
    assert_eq!(archive::append(&db, [row, row])?, 1);
    assert_eq!(
        archive::append(&db, [(row.0, row.1, &a, Some(&updated))])?,
        0
    );
    assert_eq!(archive::append(&db, [(row.0, row.1, &b, row.3), row])?, 2);
    assert!(archive::append(&db, [(row.0, row.1, &b, row.3), ("bad", "", &a, None)]).is_err());
    assert_eq!(
        archive::inventory(&db)?,
        vec![json!(["spx", 1, row.1, row.1, 3])]
    );
    Ok(())
}

#[test]
#[ignore = "Python reference comparison, run npm run test:parity"]
fn quote_retry_identical_browser_replay_and_python_readback() -> Result<()> {
    let tmp = fixture()?;
    let db = tmp.path().join("test.sqlite3");
    let at = timestamp("2026-12-28T15:15:00Z")?;
    let mut series = String::from(
        "Series Search Results for SPX\nProductSymbol year Month Day Integer Dec C/P Call Put\n",
    );
    let mut volume = String::from("underlying,actdate,symbol,actype,porc,exchange,quantity\n");
    for root in ["SPX", "SPXW"] {
        for strike in 96..=104 {
            series.push_str(&format!(
                "{root}\t2027\t1\t15\t{strike}\t000\tC P\t90\t42\tX\n"
            ));
        }
        for side in ["C", "P"] {
            volume.push_str(&format!("SPX,12/24/2026,{root},C,{side},X,42\n"));
        }
    }
    let day = "2026-12-24".parse()?;
    let report = quotes::parse_series(&series, day)?;
    let account = quotes::parse_volume(&volume, day)?;
    assert_eq!(
        json!([report, account]),
        oracle(json!({"op":"occ","series":series,"volume":volume,"day":day}))?
    );
    let mut calls = 0;
    let chain = quotes::price_chain(
        &report,
        |names| {
            let mut events = json!({});
            for name in names.iter().skip(usize::from(calls == 0)) {
                let (side, k) = name.split_once("0115").unwrap().1.split_at(1);
                let parity = 100. - k.parse::<f64>()?;
                let mid =
                    3. + (if side == "P" { -1. } else { 1. }) * parity / 2. + parity.powi(2) * 0.07;
                events[name] = json!({"eventSymbol":name,"bidPrice":mid-0.1,"askPrice":mid+0.1,"bidTime":at.timestamp_millis(),"askTime":at.timestamp_millis()});
            }
            calls += 1;
            Ok(json!({"status":"OK","Quote":events}))
        },
        || at,
    )?;
    assert_eq!(calls, 2);
    assert_eq!(chain["coverage"]["priced"], 36);
    let rates = json!([["2026-12-24", 4, 4, 4, 4, 4, 4, 4, 4, 4, 4, 4]]);
    assert_eq!(archive::archive_quotes(&repo(), &db, &chain, &rates)?, 1);
    let replay = archive::replay(&repo(), &db, chain["timestamp"].as_str().unwrap())?;
    assert_eq!(replay["identical"], true);
    assert!(replay["used"].as_u64().unwrap() > 0);
    let old = oracle(json!({"op":"replay","db":db,"chain":chain,"rates":rates}))?;
    assert_eq!(old[0], 0);
    assert_eq!(old[1], replay);
    assert_eq!(old[2], json!(archive::inventory(&db)?));
    assert!(
        quotes::price_chain(
            &report,
            |_| Ok(json!({"status":"OK","Quote":{"unknown":{}}})),
            || at
        )
        .is_err()
    );
    Ok(())
}

#[test]
#[ignore = "Python reference comparison, run npm run test:parity"]
fn baseline_and_evaluation_match_python_offline() -> Result<()> {
    let tmp = fixture()?;
    let db = tmp.path().join("test.sqlite3");
    let oracle_data = oracle(json!({"op":"baseline"}))?;
    let cutoff = "2026-12-24";
    let output = provider::baseline_with(tmp.path(), cutoff, |url| {
        let Some(text) = oracle_data[0][url].as_str() else {
            bail!("Unknown data source {url}");
        };
        Ok(text.to_owned())
    })?;
    close(&output, &oracle_data[1]);
    let date = cutoff.parse()?;
    let first = research::store_daily(tmp.path(), &db, &output, date)?;
    assert_eq!(first["observed"], cutoff);
    assert_eq!(
        research::store_daily(tmp.path(), &db, &output, date)?["added"],
        0
    );
    let mut bad = output.clone();
    bad["rows"][125][33] = json!(500);
    assert!(research::store_daily(tmp.path(), &db, &bad, date).is_err());
    let report = archive::evaluate(&db, None, None)?;
    close(&report, &oracle(json!({"op":"evaluate","db":db}))?);
    Ok(())
}

#[test]
fn no_overwriting_or_crossing_market_gaps() -> Result<()> {
    let tmp = fixture()?;
    let calendar = Calendar::load(tmp.path())?;
    let mut market =
        "observation_date,SP500,VIXCLS\n2026-12-24,100,12\n2026-12-28,.,15\n".to_owned();
    let fill = provider::complete_closes(&calendar, &mut market, "2026-12-29".parse()?, |url| {
        Ok(if url.contains("SPX") {
            "DATE,SPX\n12/24/2026,100\n12/28/2026,101\n12/29/2026,103\n"
        } else {
            "DATE,CLOSE\n12/28/2026,88\n12/29/2026,12\n"
        }
        .into())
    })?;
    assert_eq!(
        json!(fill),
        json!({"2026-12-28":["SPX"],"2026-12-29":["SPX"]})
    );
    assert!(market.contains("2026-12-28,101,15\n"));
    let prior = market.clone();
    let filled = provider::complete_closes(&calendar, &mut market, "2026-12-31".parse()?, |_| {
        Ok("DATE,SPX\n12/29/2026,103\n12/31/2026,105\n".into())
    })?;
    assert!(filled.is_empty());
    assert_eq!(market, prior);
    let text = "Date,1 Mo,3 Mo,6 Mo,1 Yr,2 Yr,3 Yr,5 Yr,7 Yr,10 Yr,20 Yr,30 Yr\n12/01/2026,1,1,1,1,1,1,1,1,1,1,N/A\n12/02/2026,2,2,2,2,2,2,2,2,2,2,2\n12/03/2026,3,3,3,3,3,3,3,3,3,3,3\n";
    assert_eq!(
        provider::curves(text, "2026-12-02")?,
        json!([["2026-12-02", 2., 2., 2., 2., 2., 2., 2., 2., 2., 2., 2.]])
    );
    Ok(())
}

fn flow(score: u8) -> Value {
    json!({"symbol":"SPX","status":"AVAILABLE","as_of":"2026-12-24","generated_at":"2026-12-24T18:20:00Z",
        "current_mechanical_state":{"score":score},"warnings":["說明","🌊",1.2e-7],
        "momentum_rotation":{"as_of":"2026-12-24","securities":{"AMD":{}}},
        "leveraged_etf":{"as_of":"2026-12-24","status":"AVAILABLE","funds":[{"observation_date":"2026-12-24","nav":1.0,"shares_outstanding":2000}]}})
}

#[test]
#[ignore = "Python reference comparison, run npm run test:parity"]
fn pit_reversions_coverage_and_mature_forward_outcomes_match_python() -> Result<()> {
    let tmp = fixture()?;
    let root = tmp.path();
    let calendar = Calendar::load(root)?;
    let now = timestamp("2026-12-24T18:20:00Z")?;
    let payload = flow(81);
    let one = validation::capture(root, "mechanical", &payload, now)?;
    assert_eq!(
        one,
        validation::capture(root, "mechanical", &payload, now + Duration::seconds(10))?
    );
    let two = validation::capture(root, "mechanical", &flow(5), now + Duration::minutes(1))?;
    let received = now + Duration::minutes(2);
    let three = validation::capture(root, "mechanical", &payload, received)?;
    assert_eq!(three["supersedes_record_id"], two["record_id"]);
    assert_eq!(three["revision"], 3);
    assert_eq!(one["payload_hash"], three["payload_hash"]);
    let day = calendar.completed(now)?;
    assert_eq!(
        validation::archived_row(root, "mechanical", day, now)?.unwrap(),
        one
    );
    let quote = |side: &str| json!({"type":side,"strike":100,"bid":1,"ask":2,"iv":0.25,"volume":5,"open_interest":50});
    let chain = json!({"symbol":"SPX","timestamp":"2026-12-24T18:00:00Z","underlying_price":100,
        "options":[quote("call"),quote("put")],"source_metadata":{"provider":"Cboe delayed quotes"}});
    validation::capture(root, "options", &chain, now)?;
    assert_eq!(
        validation::inspect(root, now - Duration::seconds(1), None)?["status"],
        "EMPTY"
    );
    assert_eq!(
        validation::inspect(root, now, None)?["coverage"]["complete"],
        1
    );
    let mut cursor = day;
    let mut bars = vec![];
    for i in 0..21 {
        cursor = calendar.next(cursor)?;
        bars.push(json!({"symbol":"SPY","date":cursor,"close":100+i,"low":98,"high":125}));
    }
    let cutoff = calendar.close(cursor)?;
    let report = validation::inspect(root, cutoff, Some(&bars))?;
    let expected = oracle(
        json!({"op":"archive","dir":root.join("runtime/validation"),"payload":payload,
        "received":iso(received),"cutoff":iso(cutoff),"bars":bars}),
    )?;
    assert_eq!(three, expected[0]);
    close(&report, &expected[1]);
    assert_eq!(report["evaluation"]["observations"], 1);
    bars.remove(8);
    assert_eq!(
        validation::inspect(root, cutoff, Some(&bars))?["evaluation"]["observations"],
        0
    );
    Ok(())
}

#[test]
fn pit_invalid_inputs_and_stale_fallback_scope() -> Result<()> {
    let tmp = fixture()?;
    let root = tmp.path();
    let now = timestamp("2026-12-24T18:20:00Z")?;
    for (key, value) in [
        ("generated_at", json!("2026-12-24T17:59:00Z")),
        ("generated_at", json!("2026-12-24T18:30:00Z")),
        ("leveraged_etf", json!({"published_at":"2026-12-25"})),
        ("stale_fallback", json!(true)),
        ("current_mechanical_state", json!({"score":true})),
    ] {
        let mut candidate = flow(5);
        candidate[key] = value;
        assert!(validation::capture(root, "mechanical", &candidate, now).is_err());
    }
    assert!(!root.join("runtime").exists());
    let report = json!({"symbol":"SPX","source":"OCC Series Search","excluded_expirations_through":"2026-12-24","series":[{"a":1}],"call_oi":9});
    validation::capture(root, "occ_oi", &report, now)?;
    let unavailable = json!({"status":"UNAVAILABLE","errors":{"oi":"missing","volume":"missing"}});
    let fallback = quotes::fallback(root, unavailable.clone(), now)?;
    assert_eq!(fallback["status"], "DEGRADED_STALE_FALLBACK");
    assert_eq!(fallback["oi"]["archived"], true);
    assert_eq!(fallback["oi"]["call_oi"], 9);
    assert!(fallback["oi"].get("series").is_none());
    assert_eq!(
        quotes::fallback(root, unavailable.clone(), now - Duration::seconds(1))?,
        unavailable
    );
    assert_eq!(
        quotes::fallback(
            root,
            unavailable.clone(),
            timestamp("2026-12-28T21:30:00Z")?
        )?,
        unavailable
    );
    Ok(())
}

#[test]
fn read_only_cli_skips_writes_and_rejects_unsafe_modes() -> Result<()> {
    let tmp = fixture()?;
    let root = tmp.path();
    files::atomic(
        &root.join("config/snapshot_schedule.json"),
        &json!({"jobs":[{"symbol":"SPX","source":"demo","after_utc":"00:00","weekdays":[0,1,2,3,4]}]}),
    )?;
    let run = |args: &[&str]| {
        Command::new(env!("CARGO_BIN_EXE_monitor-collector"))
            .arg("--root")
            .arg(root)
            .args(args)
            .output()
    };
    for args in [
        &["status"][..],
        &["research", "--status"],
        &["validation", "inspect"],
        &["schedule", "--list"],
    ] {
        assert!(run(args)?.status.success());
    }
    for args in [
        &["schedule", "--loop", "0"][..],
        &["research", "--live", "--watch"],
        &["replay", "absent"],
        &["validation", "inspect", "--as-of", "2999-01-01T00:00:00Z"],
    ] {
        assert!(!run(args)?.status.success());
    }
    assert!(!root.join("runtime").exists());
    assert!(!root.join("snapshots").exists());
    Ok(())
}

#[test]
#[ignore = "Python reference comparison, run npm run test:parity"]
fn cboe_local_json_validates_roots_clocks_duplicates_and_early_expiry() -> Result<()> {
    let tmp = fixture()?;
    let root = tmp.path();
    let now = timestamp("2026-12-24T18:20:00Z")?;
    let quote = |code: &str| json!({"option":code,"bid":10.05,"ask":11.1,"iv":0.2,"volume":5,"open_interest":42,"delta":0.5});
    let mut raw = json!({"timestamp":"2026-12-24 18:10:00","data":{"symbol":"_SPX","current_price":7000,
    "high":6990,"low":6980,"close":6988,"prev_day_close":6988,"options":[
        quote("SPXW261228C07000000"),quote("SPXW261228P07000000"),
        quote("SPX261224C07000000"),quote("SPXW261224P07000000")
    ]}});
    for clock in [
        "2026-12-24 18:10:00",
        "2026-12-24T13:10:00-05:00",
        "2026-12-24T18:10:00Z",
        "2026-12-24T17:59:00Z",
    ] {
        raw["timestamp"] = json!(clock);
        let result = cboe::parse(root, &raw, "^SPX", now)?;
        let expected = oracle(json!({"op":"cboe","raw":raw,"now":iso(now)}))?;
        assert_eq!(result, expected);
        assert_eq!(
            result["source_metadata"]["contracts_kept"],
            if clock.contains("17:59") { 3 } else { 2 }
        );
        assert!(result["previous_close"].is_null());
        if clock.contains("17:59") {
            assert!(validation::capture(root, "options", &result, now).is_err());
        } else {
            validation::capture(root, "options", &result, now)?;
        }
    }
    for clock in ["2026-12-23T21:05:00Z", "2026-12-24T18:22:00Z"] {
        raw["timestamp"] = json!(clock);
        assert!(cboe::parse(root, &raw, "SPX", now).is_err());
    }
    raw["timestamp"] = json!("2026-12-24T18:10:00Z");
    for code in [
        "SPXW261228C07000000",
        "SPY261228P07000000",
        "BAD",
        "SPXW261332P07000000",
    ] {
        raw["data"]["options"][1] = quote(code);
        assert!(cboe::parse(root, &raw, "SPX", now).is_err());
    }
    Ok(())
}

#[test]
#[ignore = "Python reference comparison, run npm run test:parity"]
fn marketdata_cached_columns_and_settlement_match_python() -> Result<()> {
    let tmp = fixture()?;
    let root = tmp.path();
    let now = timestamp("2026-12-24T18:20:00Z")?;
    let at = timestamp("2026-12-24T18:10:00Z")?.timestamp();
    let mut raw = json!({"s":"ok","optionSymbol":["SPXW261228C07000000","SPXW261228P07000000","SPXW261224P07000000"],
        "underlying":["SPX","SPX","SPXW"],"updated":[at,at,at],"underlyingPrice":[7000,7000,7000],
        "bid":[10.05,10,10],"ask":[11,11,11],"iv":[0.2,0.3,0.2],"volume":[5,5,5],"openInterest":[42,42,42]});
    let result = monitor_collector::marketdata::parse(root, &raw, now)?;
    assert_eq!(
        result,
        oracle(json!({"op":"marketdata","raw":raw,"now":iso(now)}))?
    );
    assert_eq!(result["source_metadata"]["contracts_kept"], 2);
    validation::capture(root, "options", &result, now)?;
    let mut stock = raw.clone();
    stock["underlying"] = json!(["ABC", "ABC", "ABC"]);
    stock["optionSymbol"] = json!([
        "ABC261228C07000000",
        "ABC261228P07000000",
        "ABC261224P07000000"
    ]);
    let stock_report = monitor_collector::marketdata::parse_symbol(root, &stock, now, "ABC")?;
    assert_eq!(stock_report["symbol"], "ABC");
    assert_eq!(stock_report["options"].as_array().unwrap().len(), 2);
    assert!(monitor_collector::marketdata::parse_symbol(root, &stock, now, "ABC/").is_err());
    assert!(monitor_collector::marketdata::parse_symbol(root, &stock, now, "XYZ").is_err());
    raw["updated"][0] = json!(at - 1);
    assert!(monitor_collector::marketdata::parse(root, &raw, now).is_err());
    raw["updated"][0] = json!(at);
    raw["openInterest"] = json!([1, 2]);
    assert!(monitor_collector::marketdata::parse(root, &raw, now).is_err());
    Ok(())
}

#[test]
#[ignore = "Python reference comparison, run npm run test:parity"]
fn mechanical_snapshot_then_outage_preserves_last_good_and_clears_scores() -> Result<()> {
    use monitor_collector::mechanical::{last_success, load_with};
    let tmp = fixture()?;
    let root = tmp.path();
    let now = timestamp("2026-12-24T19:00:00Z")?;
    let missing = load_with(root, Value::Null, Value::Null, json!({}), vec![], now)?;
    assert_eq!(missing["status"], "UNAVAILABLE");
    assert_eq!(
        missing,
        oracle(json!({"op":"fallback","previous":null,"now":iso(now),"reason":"Missing SPX"}))?
    );
    assert!(last_success(root).is_none());
    let mut inputs = oracle(
        json!({"op":"bars","symbols":["SPY","SPX","SOXX","VIX","QQQ","SPHB","SPLV","IWM"]}),
    )?;
    let data = json!({"status":"UNAVAILABLE"});
    let result = load_with(root, inputs[1].take(), data, inputs[0].take(), vec![], now)?;
    assert!(
        result["current_mechanical_state"]["score"].is_number(),
        "{}",
        result["reason"]
    );
    assert_eq!(result["symbol"], "SPX");
    assert!(result["leveraged_etf"]["methodology"].is_object());
    let good = last_success(root).unwrap();
    let db = root.join("runtime/research.sqlite3");
    let inventory = archive::inventory(&db)?;
    assert_eq!(inventory[0][0], "extended");
    let response = load_with(root, Value::Null, Value::Null, json!({}), vec![], now)?;
    assert_eq!(response["status"], "DEGRADED_STALE_FALLBACK");
    assert!(response["current_mechanical_state"]["score"].is_null());
    assert_eq!(response["scenarios"], json!([]));
    let expected =
        oracle(json!({"op":"fallback","previous":good,"now":iso(now),"reason":"Missing SPX"}))?;
    close(&response, &expected);
    assert_eq!(last_success(root).unwrap(), good);
    assert_eq!(archive::inventory(&db)?, inventory);
    Ok(())
}

#[test]
fn schedule_cli_runs_an_isolated_fixture_job_once() -> Result<()> {
    let tmp = fixture()?;
    let root = tmp.path();
    files::atomic(
        &root.join("config/snapshot_schedule.json"),
        &json!({"jobs":[{"symbol":"FIXTURE","source":"synthetic","after_utc":"00:00","weekdays":[0,1,2,3,4,5,6]}]}),
    )?;
    let host = root.join("fixture-host");
    fs::write(
        &host,
        r#"#!/usr/bin/env node
const assert = require('node:assert/strict');
assert.equal(process.argv[2], 'snapshot');
const req = JSON.parse(require('node:fs').readFileSync(0, 'utf8'));
assert.deepEqual(req.query, {source:'synthetic',symbol:'FIXTURE'});
console.log(JSON.stringify({symbol:req.query.symbol,market:'CRYPTO'}));
"#,
    )?;
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        fs::set_permissions(&host, fs::Permissions::from_mode(0o700))?;
    }
    let run = || -> Result<Value> {
        let output = Command::new(env!("CARGO_BIN_EXE_monitor-collector"))
            .env("MONITOR_BIN", &host)
            .arg("--root")
            .arg(root)
            .args(["schedule", "--once"])
            .output()?;
        assert!(
            output.status.success(),
            "{}",
            String::from_utf8_lossy(&output.stderr)
        );
        Ok(serde_json::from_slice(&output.stdout)?)
    };
    assert_eq!(run()?["ran"], json!(["FIXTURE@synthetic"]));
    assert_eq!(run()?["skipped"], json!(["FIXTURE@synthetic"]));
    Ok(())
}

#[test]
fn pit_concurrent_revisions_survive_and_invalid_existing_records_remain_untouched() -> Result<()> {
    let tmp = fixture()?;
    let root = tmp.path();
    let now = timestamp("2026-12-24T18:20:00Z")?;
    std::thread::scope(|scope| {
        let workers: Vec<_> = (0..8)
            .map(|i| scope.spawn(move || validation::capture(root, "mechanical", &flow(i), now)))
            .collect();
        for worker in workers {
            worker.join().unwrap().unwrap();
        }
    });
    let file = root.join("runtime/validation/mechanical/2026-12-24.json");
    let doc = files::read_json(&file)?;
    let rows = doc["records"].as_array().unwrap();
    assert_eq!(rows.len(), 8);
    for (i, pair) in rows.windows(2).enumerate() {
        assert_eq!(pair[0]["revision"], i + 1);
        assert_eq!(pair[0]["record_id"], pair[1]["supersedes_record_id"]);
    }
    fs::write(&file, "{\"records\":[{}]}")?;
    assert!(validation::capture(root, "mechanical", &flow(57), now).is_err());
    assert_eq!(fs::read_to_string(file)?, "{\"records\":[{}]}");
    Ok(())
}
