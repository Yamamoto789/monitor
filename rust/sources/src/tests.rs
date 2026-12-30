use super::*;
use Endpoint::*;
use std::{fs, process::Command};

fn compare(path: &str, actual: &V, expected: &V) {
    match (actual, expected) {
        (V::Object(x), V::Object(y)) => {
            assert_eq!(x.len(), y.len(), "{path}: {:?} vs {:?}", x.keys(), y.keys());
            for (k, v) in y {
                assert!(x.contains_key(k), "{path} missing {k}");
                compare(&format!("{path}.{k}"), &x[k], v)
            }
        }
        (V::Array(x), V::Array(y)) => {
            assert_eq!(x.len(), y.len(), "{path}");
            for (i, (a, b)) in x.iter().zip(y).enumerate() {
                compare(&format!("{path}[{i}]"), a, b)
            }
        }
        (V::Number(x), V::Number(y)) => {
            let (x, y) = (x.as_f64().unwrap(), y.as_f64().unwrap());
            assert!((x - y).abs() < 1e-10 * y.abs().max(1.), "{path} {x} != {y}");
        }
        _ => assert_eq!(actual, expected, "{path}"),
    }
}
#[test]
#[ignore = "Python reference comparison, run npm run test:parity"]
fn synthetic_differential() {
    let base = Path::new(env!("CARGO_MANIFEST_DIR"));
    let tmp = tempfile::tempdir_in(base).unwrap();
    let root = tmp.path();
    assert!(
        Command::new("python3")
            .args(["-I", "-B"])
            .arg(base.join("tests/reference.py"))
            .current_dir(root)
            .status()
            .unwrap()
            .success()
    );
    let read = |name: &str| fs::read(root.join(name)).unwrap();
    let expected = |name: &str| serde_json::from_slice::<V>(&read(name)).unwrap();
    let now = "2026-12-16T14:03:22.123456Z".parse().unwrap();
    let get = |job| match job {
        Workbook => Ok(read("finra.xlsx")),
        FinraPage => Ok(read("finra.html")),
        Current => Ok(read("current.txt")),
        Annual(_) => Ok(read("annual.zip")),
        _ => Err("offline".into()),
    };
    let data = history(2026, true, &|job| match job {
        Workbook | Annual(2026) => get(job),
        _ => Err("offline".into()),
    });
    assert_eq!(data.errors.len(), 5);
    let duplicated = history(2026, true, &get);
    assert!(duplicated.errors.is_empty());
    assert_eq!(duplicated.reports.len(), data.reports.len() * 6);
    // Isolate the individual failed years. A valid year remains usable even if
    // every other annual file and the separate FINRA workbook fail.
    let one_year = history(2026, true, &|job| match job {
        Annual(2024) => get(job),
        _ => Err("offline".into()),
    });
    assert_eq!(one_year.reports, data.reports);
    assert_eq!(one_year.errors.len(), 5);
    let retained = us::dashboard(root, "SPY", one_year, now).unwrap();
    compare(
        "retained",
        &retained["cftc"],
        &expected("both.json")["cftc"],
    );
    assert!(retained["finra"].is_null());
    assert_eq!(retained["status"], "DEGRADED");
    assert!(a(&retained["provider_errors"]).contains(&json!("FINRA: offline")));
    check_corruption(&read("finra.xlsx"));
    assert_eq!(data.margin.as_ref().unwrap().len(), 144);
    compare(
        "history",
        &structure(root, &get)["us_cftc_equity_futures"],
        &expected("hist.json"),
    );
    for kind in ["both", "finra", "cftc", "short", "invalid"] {
        let mut input = History {
            margin: data.margin.clone(),
            reports: data.reports.clone(),
            errors: vec![],
        };
        match kind {
            "finra" => input.reports.clear(),
            "cftc" => input.margin.as_mut().unwrap().clear(),
            "short" => {
                input.margin.as_mut().unwrap().truncate(2);
                input.reports.truncate(1)
            }
            "invalid" => {
                input.margin.as_mut().unwrap().clear();
                input.reports.retain(|(day, _)| day == "2026-12-23")
            }
            _ => (),
        }
        compare(
            kind,
            &us::dashboard(root, "SPY", input, now).unwrap(),
            &expected(&format!("{kind}.json")),
        );
    }
    compare(
        "html",
        &json!(finra::html(&String::from_utf8(read("finra.html")).unwrap()).unwrap()),
        &expected("html.json"),
    );
    let current = sources::tff_contracts(&read("current.txt")[..], false).unwrap();
    compare(
        "current",
        &json!(sources::cftc(&current, "2026-12-14", false).unwrap()),
        &expected("current.json"),
    );
    let kr = expected("kr.json");
    for case in ["good", "degraded", "bad", "offline"] {
        let getter = |job: Endpoint| {
            let url = job.url();
            let key = url.split('?').next().unwrap().rsplit('/').next().unwrap();
            match (case, job) {
                ("offline", _) | ("degraded", Summary | Thermo) | ("bad", Health) => {
                    Err("offline".into())
                }
                ("bad", Series) => Ok(br#"{"data":{"d":[1,2],"r2":[3]}}"#.to_vec()),
                _ => Ok(serde_json::to_vec(&kr[key]).unwrap()),
            }
        };
        compare(
            case,
            &korea::dashboard(&getter, now),
            &expected(&format!("kr-{case}.json")),
        );
        if case == "good" {
            compare(
                "korea observations",
                &json!(korea::observations(&getter).unwrap()),
                &expected("observations.json"),
            );
            let pos = dispatch(
                root,
                POSITION,
                &Query::from([("market".into(), KR.into())]),
                &getter,
            )
            .unwrap()
            .unwrap();
            assert_eq!(pos["source_coverage"]["available_now"], 1);
        }
    }
    let jp = dispatch(
        root,
        POSITION,
        &Query::from([("market".into(), "JP_EQUITY".into())]),
        &|_| panic!(),
    )
    .unwrap()
    .unwrap();
    assert_eq!(jp["source_coverage"]["available_now"], 0);
    let fx = dispatch(
        root,
        POSITION,
        &Query::from([("market".into(), "FX".into())]),
        &|job| {
            assert_eq!(job, Current);
            get(job)
        },
    )
    .unwrap()
    .unwrap();
    assert_eq!(fx["source_coverage"]["available_now"], 1);
    let mut query = Query::from([
        ("market".into(), US.into()),
        ("market_cap_usd".into(), "10000000000".into()),
    ]);
    let pos = dispatch(root, POSITION, &query, &get).unwrap().unwrap();
    assert_eq!(pos["source_coverage"]["available_now"], 2);
    assert_eq!(a(&pos["observations"]).len(), 5);
    query.insert("market_cap_usd".into(), "0".into());
    let partial = dispatch(root, POSITION, &query, &get).unwrap().unwrap();
    assert_eq!(partial["status"], "DEGRADED");
    let input = structure(root, &|job| match job {
        FinraPage => get(job),
        _ => Err("offline".into()),
    });
    assert!(input["us_margin"].is_array());
    assert_eq!(
        input["errors"]["us_cftc_equity_futures"],
        "CFTC historical providers all failed"
    );
    let failed = dispatch(root, SERIES, &query, &|_| Err("offline".into()))
        .unwrap()
        .unwrap();
    assert_eq!(failed["status"], "UNAVAILABLE");
    assert_eq!(a(&failed["provider_errors"]).len(), 7);
    // Never consult a caller's configured CSV while testing.
    if std::env::var_os("MARKET_STRUCTURE_CSV").is_none() {
        let result = dispatch(root, STRUCTURE, &query, &get).unwrap().unwrap();
        let channels = a(&result["data"]["channels"]);
        assert!(
            channels
                .iter()
                .any(|c| c["channel_id"] == "us_margin" && c["as_of"] == "2020-06")
        );
        assert!(
            a(&result["errors"])
                .iter()
                .all(|e| e["channel_id"] != "us_cftc_equity_futures"
                    || e["message"] == "Observation after requested date")
        );
        let kr_query = Query::from([("market".into(), KR.into())]);
        let result = dispatch(root, STRUCTURE, &kr_query, &|_| Err("offline".into()))
            .unwrap()
            .unwrap();
        assert_eq!(result["metadata"]["available_channels"], 0);
        assert_eq!(result["market"], KR);
    }
}
#[test]
fn disabled_and_unknown_never_fetch() {
    for path in [STRUCTURE, POSITION, SERIES, "/unknown"] {
        assert!(
            dispatch(
                Path::new("."),
                path,
                &Query::from([("fetch".into(), "NO".into())]),
                &|_| panic!()
            )
            .unwrap()
            .is_none()
        );
    }
    assert!(
        dispatch(Path::new("."), "/unknown", &Query::new(), &|_| panic!())
            .unwrap()
            .is_none()
    );
}

fn check_corruption(input: &[u8]) {
    let mut corrupted = input.to_vec();
    let data = corrupted
        .windows(10)
        .position(|w| w == b"<worksheet")
        .unwrap();
    corrupted[data] ^= 1;
    assert!(archive::member(&corrupted, true).is_err());
    assert!(archive::member(&input[..input.len() - 1], true).is_err());
    let mut too_large = input.to_vec();
    let header = too_large
        .windows(4)
        .rposition(|w| w == b"PK\x01\x02")
        .unwrap();
    too_large[header + 24..header + 28].copy_from_slice(&u32::MAX.to_le_bytes());
    assert!(archive::member(&too_large, true).is_err());
    assert!(archive::member(input, false).is_err());
}

#[test]
fn invalid_or_ambiguous_input_stays_unavailable() {
    for bytes in [b"".as_slice(), b"PK", b"PK\x05\x06", &[0u8; 120]] {
        assert!(archive::member(bytes, true).is_err());
    }
    assert!(finra::workbook(b"<worksheet><row/></worksheet>").is_err());
    assert!(finra::html("<tr><td>Jan-20</td><td>---</td><td>42</td><td>18</td></tr>").is_err());
    let calendar = json!({"semiweekly_start":"2026-12-14"});
    for invalid in ["1-1-2", "2022-13-01", "2026-12-15", "2026-12-17"] {
        assert!(calendar::cftc(invalid, &calendar).is_err());
    }
}

#[test]
fn public_routes_validate_before_fetch() {
    let query = Query::from([("market".into(), "other".into())]);
    let no_get = |_| panic!("invalid route should never fetch");
    let root = Path::new(".");
    assert_eq!(
        dispatch(root, SERIES, &query, &no_get).unwrap().unwrap()["status"],
        "not_applicable"
    );
    assert!(dispatch(root, STRUCTURE, &query, &no_get).is_err());
    assert!(dispatch(root, POSITION, &Query::new(), &no_get).is_err());
    let invalid = Query::from([
        ("market".into(), US.into()),
        ("market_cap_usd".into(), "none".into()),
    ]);
    assert!(dispatch(root, POSITION, &invalid, &no_get).is_err());
}
