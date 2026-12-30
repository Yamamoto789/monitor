use super::*;
use std::process::Command;

const HEADER: &str = r#"Standard & Poors 500 Index,Last: 7000.0,Change: 1.2
"Date: December 24, 2026, 1:15 PM EST",Bid: 6998,Ask: 7001,Size: 1*1,Volume: 0
Expiration Date,Calls,Last Sale,Net,Bid,Ask,Volume,IV,Delta,Gamma,Open Interest,Strike,Puts,Last Sale,Net,Bid,Ask,Volume,IV,Delta,Gamma,Open Interest
"#;
const PAIR: &str = "Mon Dec 28 2026,SPXW261228C07000000,8,0,10,12,12,20%,0.5,0.1,15,7000,SPXW261228P07000000,6,0,9,11,15,0.22,-0.5,0.1,7\n";
const NOW: &str = "2026-12-24T18:20:00.123456Z";

fn root() -> &'static Path {
    Path::new(env!("CARGO_MANIFEST_DIR"))
        .parent()
        .unwrap()
        .parent()
        .unwrap()
}
fn analyze(body: &str, dealer: Option<&str>, now: &str) -> Result<Value> {
    let as_of = now.parse().unwrap();
    analyze_with_clock(root(), body.as_bytes(), dealer, || as_of)
}

#[test]
fn snapshot_and_model_semantics() {
    let body = format!("{HEADER}{PAIR}");
    let report = analyze(&body, None, NOW).unwrap();
    assert_eq!(report["timestamp"], "2026-12-24T18:15:00Z");
    assert_eq!(report["data_quality"]["delay_seconds"], 300.12);
    assert_eq!(
        report["data_quality"]["analysis_price"]["intraday_eligible"],
        false
    );
    assert_eq!(report["exposure"]["coverage"]["open_interest"], 22);
    assert_eq!(
        report["exposure"]["gex_scenario_curve"]
            .as_array()
            .unwrap()
            .len(),
        7
    );
    assert!(report.get("options").is_none());
    assert_eq!(
        report,
        analyze(&body, Some("heuristic_dealer_short_options"), NOW).unwrap()
    );
    let unsigned = analyze(&body, Some("unsigned_absolute_gamma"), NOW).unwrap();
    let risk = &unsigned["exposure"]["dealer_gamma_risk"];
    assert_eq!(risk["sign"], "unavailable");
    assert!(risk["dealer_sign_confidence"].is_null());
    assert!(risk["amplification_risk_score"].is_null());
    assert!(analyze(&body, Some("user_supplied_sign"), NOW).is_err());
    assert!(analyze(&body, Some("bad"), NOW).is_err());
}

#[test]
fn reject_invalid_inputs() {
    let body = format!("{HEADER}{PAIR}");
    for invalid in [
        "".to_owned(),
        format!("{body}{PAIR}"),
        body.replace("SPXW", "SPY"),
        body.replacen("2026,", "2025,", 1),
        body.replace("1:15 PM", "1:25 PM"),
        body.replace("EST", "EDT"),
        body.replace(",7000,", ",7001,"),
        body.replace(",10,12,", ",13,12,"),
        body.replace("20%", ""),
        body.replace("Open Interest", "Other"),
        body.replace("261228C", "261228P"),
        body.replace("0.22", "NaN"),
        body.replace("EST\"", "EST\"junk"),
        body.replace("7000.0", "\"70,00.0\""),
        body.replace(",15,7000,", ",0,7000,")
            .replace(",7\n", ",0\n"),
    ] {
        assert!(analyze(&invalid, None, NOW).is_err(), "{invalid}");
    }
    assert!(analyze_csv(root(), &[0xff], None).is_err());
    assert!(analyze_csv(root(), &vec![b'a'; 12 * 1024 * 1024 + 1], None).is_err());
}

#[test]
fn settlement_and_holiday() {
    let body = format!("{HEADER}{PAIR}")
        .replace("Dec 28", "Dec 24")
        .replace("261228", "261224");
    assert!(analyze(&body, None, NOW).is_err());
    let before = body.replace("1:15 PM", "12:59 PM");
    assert!(analyze(&before, None, NOW).is_ok());
    assert!(analyze(&before.replace("SPXW", "SPX"), None, NOW).is_err());
    assert!(
        analyze(
            &before.replace("SPXW", "SPX").replace("12:59 PM", "9:29 AM"),
            None,
            NOW
        )
        .is_ok()
    );
    assert!(analyze(&before, None, "2026-12-28T20:59:59Z").is_ok());
    assert!(analyze(&before, None, "2026-12-28T21:00:00Z").is_err());
}

fn compare(actual: &Value, expected: &Value, location: &str) {
    match (actual, expected) {
        (Value::Object(a), Value::Object(e)) => {
            assert_eq!(a.len(), e.len(), "{location}");
            for (name, value) in e {
                compare(
                    a.get(name)
                        .unwrap_or_else(|| panic!("{location}.{name} missing")),
                    value,
                    &format!("{location}.{name}"),
                );
            }
        }
        (Value::Array(a), Value::Array(e)) => {
            assert_eq!(a.len(), e.len(), "{location}");
            for (i, (x, y)) in a.iter().zip(e).enumerate() {
                compare(x, y, &format!("{location}[{i}]"));
            }
        }
        (Value::Number(a), Value::Number(e)) => {
            let (x, y) = (a.as_f64().unwrap(), e.as_f64().unwrap());
            assert!(
                (x - y).abs() <= 1e-12 * y.abs().max(1.0),
                "{location}: {x} != {y}"
            );
        }
        _ => assert_eq!(actual, expected, "{location}"),
    }
}

// Intentionally opt-in. A normal cargo test does not require the old Python tree.
#[test]
#[ignore = "requires the original monitor Python sources"]
fn python_snapshot_parity() {
    let result = Command::new("python3")
        .args([
            "-B",
            "-I",
            "-c",
            &std::fs::read_to_string("parity.py").unwrap(),
        ])
        .current_dir(root())
        .output()
        .unwrap();
    assert!(
        result.status.success(),
        "{}",
        String::from_utf8_lossy(&result.stderr)
    );
    let fixtures: Value = serde_json::from_slice(&result.stdout).unwrap();
    for case in fixtures.as_array().unwrap() {
        let actual = analyze(
            case["body"].as_str().unwrap(),
            case["dealer"].as_str(),
            case["now"].as_str().unwrap(),
        );
        let name = case["name"].as_str().unwrap();
        if let Some(expected) = case["error"].as_str() {
            assert_eq!(actual.unwrap_err(), expected, "{name}");
        } else {
            compare(
                &actual.unwrap_or_else(|e| panic!("{name}: {e}")),
                &case["output"],
                name,
            );
        }
    }
    println!(
        "{} synthetic Python cases matched",
        fixtures.as_array().unwrap().len()
    );
}

const SERIES: &str = "Series Search Results for SPX
ProductSymbol year Month Day Integer Dec C/P Call Put Position Limit
SPXW\t\t2026\t12\t24\t7000\t000\tC P\t77\t12\t0
SPXW\t\t2026\t12\t28\t7000\t125\tC P\t60\t20\t0
SPX\t\t2026\t12\t28\t7000\t125\tC P\t9\t13\t0
SPX\t\t2027\t01\t15\t10000\t000\tC P\t10\t10\t0
2SPX\t\t2027\t01\t15\t7000\t125\tC P\t55\t12\t0
";
const VOLUME: &str = "quantity,underlying,symbol,actype,porc,exchange,actdate
12,SPX,SPX,C,C,CBOE,12/24/2026,
17,SPX,SPX,F,P,CBOE,12/24/2026,
23,SPX,SPXW,M,C,CBOE,12/24/2026,
24,SPX,SPXW,C,P,CBOE,12/24/2026,
36,SPX,SPXO,C,P,CBOE,12/24/2026,
";
const GRID: &str = r#"{"symbol":"SPX","spot":7000,"as_of":"2026-12-24T18:15:00Z","grid_size":2,
"tenors":[0.001,1.0],"moneyness":[-0.25,0.25],"iv":[[0.2,0.1],[0.4,0.3]]}"#;

fn public_report(path: &str, grid: Option<&str>) -> estimate::Report {
    let now = NOW.parse::<DateTime<Utc>>().unwrap();
    let calendar = Calendar::load(root()).unwrap();
    public::load(
        root(),
        path,
        &calendar,
        now.date_naive(),
        |feed, _| match feed {
            public::Feed::Series => Ok(SERIES.into()),
            public::Feed::Volume => Ok(VOLUME.into()),
            public::Feed::Grid => grid.map(str::to_owned).ok_or_else(|| "offline".into()),
        },
        || now,
    )
    .unwrap()
}

#[test]
fn public_routes_and_model_boundaries() {
    let q = HashMap::from([("symbol".to_owned(), "NDX".to_owned())]);
    assert!(handle(root(), "/api/options/occ", &q).is_err());
    assert!(handle(root(), "/api/options/spx-estimate", &q).is_err());
    assert!(
        handle(root(), "/api/options/intelligence", &q)
            .unwrap()
            .is_none()
    );
    let occ = public_report("/api/options/occ", None).summary;
    assert_eq!(occ["status"], "AVAILABLE");
    assert_eq!(occ["oi"]["top_calls"][0], json!([7000.125, 69]));
    assert!(occ["oi"].get("series").is_none());
    assert_eq!(
        occ["volume"]["account_quantities"]["C"],
        json!({"call":12,"put":24})
    );
    let report = public_report("/api/options/spx-estimate", Some(GRID));
    let summary = report.select(None).unwrap();
    assert_eq!(summary["series_used"], 2);
    assert_eq!(summary["quote_chain"], false);
    assert_eq!(summary["kind"], "MODEL_ESTIMATE");
    assert!(summary.get("by_expiry").is_none());
    let near = report.select(Some(&"2026-12-28".to_owned())).unwrap();
    assert_eq!(near["series"][0]["root"], "SPX");
    assert!(near["series"][0]["estimated_iv"].is_number());
    let far = report.select(Some(&"2027-01-15".to_owned())).unwrap();
    assert!(far["series"][0]["estimated_iv"].is_null());
    assert!(report.select(Some(&"2000-01-01".to_owned())).is_err());
    for grid in [
        None,
        Some("{}"),
        Some(&GRID.replace("18:15", "18:30")),
        Some(&GRID.replace("0.001", "1.0")),
    ] {
        let oi = public_report("/api/options/spx-estimate", grid).summary;
        assert_eq!(oi["kind"], "OI_ONLY");
        assert_eq!(oi["quote_chain"], false);
        assert!(oi["estimated_gex_usd_per_pct"].is_null());
        assert!(oi["spot"].is_null());
    }
}

#[test]
fn reject_incomplete_duplicated_and_cross_session_reports() {
    let day = "2026-12-24".parse().unwrap();
    for invalid in [
        SERIES.replace("SPXW", "SPXO"),
        format!("{SERIES}{}", SERIES.lines().nth(3).unwrap()),
        SERIES.replace("60\t20", "-1\t20"),
        "<html>".to_owned(),
    ] {
        assert!(occ::series(&invalid, day).is_err());
    }
    for invalid in [
        VOLUME.replace("12/24/2026", "12/23/2026"),
        format!("{VOLUME}{}", VOLUME.lines().nth(1).unwrap()),
        VOLUME.replace("17,", "-1,"),
        VOLUME.replace("SPXW", "SPXQ"),
    ] {
        assert!(occ::volume(&invalid, day).is_err());
    }
}

#[test]
fn fallback_uses_only_available_session_revisions() {
    let temp = tempfile::tempdir_in(env!("CARGO_MANIFEST_DIR")).unwrap();
    let dir = temp.path().join("runtime/validation/occ_oi");
    fs::create_dir_all(&dir).unwrap();
    let now = NOW.parse::<DateTime<Utc>>().unwrap();
    let day = now.date_naive();
    let oi = occ::series(SERIES, day).unwrap();
    let mut records = Vec::new();
    for (revision, available, fetched) in [
        (1, "2026-12-24T18:00:00Z", "2026-12-24T18:10:00Z"),
        (2, "2026-12-24T18:15:00Z", "2026-12-24T18:10:00Z"),
        (3, "2026-12-24T18:30:00Z", "2026-12-24T18:15:00Z"),
        (4, "2026-12-24T18:15:00Z", "2026-12-24T18:30:00Z"),
    ] {
        let mut data = oi.clone();
        data["marker"] = json!(revision);
        records.push(
            json!({"dataset":"occ_oi","entity":"SPX","observation_date":day.to_string(),
            "revision":revision,"data":data,"available_at":available,"fetched_at":fetched}),
        );
    }
    fs::write(
        dir.join(format!("{day}.json")),
        json!({"records":records}).to_string(),
    )
    .unwrap();
    let cal = Calendar::load(root()).unwrap();
    let report = public::load(
        temp.path(),
        "/api/options/occ",
        &cal,
        day,
        |_, _| Err("offline".into()),
        || now,
    )
    .unwrap();
    assert_eq!(report.summary["oi"]["marker"], 2);
    assert_eq!(report.summary["oi"]["archived"], true);
    assert_eq!(report.summary["status"], "DEGRADED_STALE_FALLBACK");
    assert!(report.summary.get("volume").is_none());
    assert!(report.summary["oi"].get("series").is_none());
    let config = temp.path().join("config");
    fs::create_dir(&config).unwrap();
    for file in ["market_params.json", "exposure_params.json"] {
        fs::copy(root().join("config").join(file), config.join(file)).unwrap();
    }
    let report = public::load(
        temp.path(),
        "/api/options/spx-estimate",
        &cal,
        day,
        |_, _| Err("offline".into()),
        || now,
    )
    .unwrap();
    assert_eq!(report.summary["oi_archived"], true);
    assert_eq!(report.summary["kind"], "OI_ONLY");
    assert_eq!(report.summary["oi_received_at"], "2026-12-24T18:10:00Z");
}

#[test]
#[ignore = "requires the original monitor Python sources"]
fn python_public_parity() {
    use std::{io::Write, process::Stdio};
    let mut child = Command::new("python3")
        .args([
            "-B",
            "-I",
            "-c",
            &std::fs::read_to_string("public_parity.py").unwrap(),
        ])
        .current_dir(root())
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .spawn()
        .unwrap();
    let inputs = json!({"now":NOW,"series":SERIES,"volume":VOLUME,"grid":serde_json::from_str::<Value>(GRID).unwrap()});
    child
        .stdin
        .take()
        .unwrap()
        .write_all(inputs.to_string().as_bytes())
        .unwrap();
    let result = child.wait_with_output().unwrap();
    assert!(result.status.success());
    let expected: Value = serde_json::from_slice(&result.stdout).unwrap();
    let day = "2026-12-24".parse().unwrap();
    let model = public_report("/api/options/spx-estimate", Some(GRID));
    let near = "2026-12-28".to_owned();
    let far = "2027-01-15".to_owned();
    let actual = json!({
        "oi":occ::series(SERIES,day).unwrap(),"volume":occ::volume(VOLUME,day).unwrap(),
        "occ":public_report("/api/options/occ",None).summary,
        "model":model.select(None).unwrap(),"near":model.select(Some(&near)).unwrap(),
        "far":model.select(Some(&far)).unwrap(),
        "no_grid":public_report("/api/options/spx-estimate",None).select(Some(&near)).unwrap(),
    });
    compare(&actual, &expected, "public");
}
