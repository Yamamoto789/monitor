use chrono::DateTime;
use monitor_records::handle;
use serde_json::{Value as V, json};
use std::{collections::HashMap, fs, path::Path, process::Command};

fn same(a: &V, b: &V, path: &str) {
    match (a, b) {
        (V::Object(a), V::Object(b)) => {
            for (key, y) in b {
                let x = a
                    .get(key)
                    .unwrap_or_else(|| panic!("{path}: missing {key}"));
                if key == "recorded_at" {
                    assert!(x.as_str().unwrap().ends_with('Z'));
                    DateTime::parse_from_rfc3339(x.as_str().unwrap()).unwrap();
                } else {
                    same(x, y, &format!("{path}.{key}"))
                }
            }
            assert_eq!(a.len(), b.len(), "{path}: extra fields")
        }
        (V::Array(a), V::Array(b)) => {
            assert_eq!(a.len(), b.len(), "{path}: different array lengths");
            for (i, (x, y)) in a.iter().zip(b).enumerate() {
                same(x, y, &format!("{path}[{i}]"))
            }
        }
        (V::Number(a), V::Number(b)) => {
            let (x, y) = (a.as_f64().unwrap(), b.as_f64().unwrap());
            assert!(
                (x - y).abs() <= 1e-12 * y.abs().max(1.),
                "{path}: Rust {x} vs Python {y}"
            );
        }
        _ => assert_eq!(a, b, "{path}"),
    }
}

#[test]
#[ignore = "Python reference comparison, run npm run test:parity"]
fn original_route_parity() {
    let dir = tempfile::tempdir_in(env!("CARGO_MANIFEST_DIR")).unwrap();
    let out = Command::new("python3")
        .args(["-I", "-B", "tests/reference.py"])
        .arg(dir.path())
        .output()
        .unwrap();
    assert!(
        out.status.success(),
        "{}",
        String::from_utf8_lossy(&out.stderr)
    );
    let cases: Vec<V> = serde_json::from_slice(&out.stdout).unwrap();
    eprintln!("{} original-handler comparisons", cases.len());
    assert_eq!(cases.len(), 39);
    for case in cases {
        let route = case["route"].as_str().unwrap();
        let q = serde_json::from_value(case["query"].clone()).unwrap();
        let at = format!("{route} {q:?}");
        let value = handle(dir.path(), route, &q, case.get("report"));
        if let Some(message) = case.get("error") {
            assert_eq!(value.unwrap_err(), message.as_str().unwrap(), "{at}");
        } else {
            same(&value.unwrap().unwrap(), &case["expected"], &at);
        }
    }
}
#[test]
fn boundaries() {
    let root = Path::new("no-records-available");
    let mut q = HashMap::new();
    assert_eq!(
        handle(root, "/api/options/another", &q, None).unwrap(),
        None
    );
    for route in ["similar", "diff", "forecast", "fingerprint", "calibration"] {
        let path = format!("/api/options/{route}");
        q.clear();
        assert_eq!(
            handle(root, &path, &q, None).unwrap_err(),
            "缺少必要參數 symbol"
        );
        for invalid in [
            "",
            "../outside",
            "a/b",
            "..",
            ".",
            "a\\b",
            "*",
            "$HOME",
            "x\n",
            "臺",
            "\0",
        ] {
            q.insert("symbol".into(), invalid.into());
            assert!(
                handle(root, &path, &q, Some(&json!({})))
                    .unwrap_err()
                    .starts_with("symbol")
            );
        }
    }
    q.insert("symbol".into(), "demo.X_1-z".into());
    for route in ["forecast", "fingerprint"] {
        assert_eq!(
            handle(root, &format!("/api/options/{route}"), &q, None).unwrap(),
            None
        );
    }
}
#[test]
fn corrupt_data_must_not_look_like_an_empty_diff_or_calibration() {
    let dir = tempfile::tempdir_in(env!("CARGO_MANIFEST_DIR")).unwrap();
    let q = HashMap::from([("symbol".to_string(), "demo".to_string())]);
    for (route, file) in [
        ("diff", "snapshots/run/DEMO.json"),
        ("calibration", "calibration/DEMO.jsonl"),
    ] {
        let p = dir.path().join(file);
        fs::create_dir_all(p.parent().unwrap()).unwrap();
        fs::write(p, b"{").unwrap();
        assert!(handle(dir.path(), &format!("/api/options/{route}"), &q, None).is_err());
    }
}

#[test]
fn forecast_is_unsaved_and_preserves_the_original_level_index() {
    let dir = tempfile::tempdir_in(env!("CARGO_MANIFEST_DIR")).unwrap();
    let q = HashMap::from([
        ("symbol".into(), "syn".into()),
        ("min_dte".into(), "7".into()),
    ]);
    let report = json!({
        "symbol":"SYN",
        "intraday_outlook": {
            "status":"available",
            "level_probabilities":[
                {"price":105,"already_touched_in_session":true},
                {"price":110.0,"type":"test","future_touch_probability":0.3,"touch_probability":0.5}
            ]
        }
    });
    let value = handle(dir.path(), "/api/options/forecast", &q, Some(&report))
        .unwrap()
        .unwrap();
    assert_eq!(value["touch_probabilities"], json!({"test:110.0:1":0.3}));
    assert_eq!(value["forecast_scope"]["mode"], "full_active_chain");
    assert_eq!(
        value["forecast_scope"]["requested_structural_scope"],
        json!({"min_dte":"7","max_dte":null})
    );
    assert!(value["actual_close"].is_null());
    assert_eq!(fs::read_dir(dir.path()).unwrap().count(), 0);
}

#[test]
fn missing_and_observed_zero_have_distinct_outcomes() {
    let dir = tempfile::tempdir_in(env!("CARGO_MANIFEST_DIR")).unwrap();
    let q = HashMap::from([("symbol".into(), "syn".into())]);
    for (run, cell) in [
        ("first", json!({"put":10,"call":50})),
        ("second", json!({"put":0})),
    ] {
        let path = dir.path().join("snapshots").join(run);
        fs::create_dir_all(&path).unwrap();
        let capture = json!({"underlying_price":100,"matrix":{"values":{"open_interest":{"2030-01-25":{"75":cell}}}}});
        fs::write(path.join("SYN.json"), capture.to_string()).unwrap();
    }
    let value = handle(dir.path(), "/api/options/diff", &q, None)
        .unwrap()
        .unwrap();
    let changes = &value["oi_top_changes"];
    assert_eq!(changes[0]["observation_status"], "observed_zero");
    assert_eq!(changes[0]["change"], -10.0);
    assert_eq!(changes[1]["observation_status"], "missing_from_snapshot");
    assert!(changes[1]["change"].is_null());
    assert_eq!(value["opex_migration"]["status"], "unavailable");
}
