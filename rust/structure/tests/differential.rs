use chrono::DateTime;
use monitor_structure::{
    build_market_structure, build_positioning_context, handle, handle_with_sources, project,
    sources,
};
use serde_json::{Value as V, json};
use std::{collections::HashMap, fs, path::Path, process::Command};

fn same(actual: &V, expected: &V, at: &str) {
    match (actual, expected) {
        (V::Object(a), V::Object(b)) => {
            for (k, v) in b {
                let x = a.get(k).unwrap_or_else(|| panic!("{at}: missing {k}"));
                if matches!(k.as_str(), "generated_at" | "fetched_at")
                    && v.as_str().is_some_and(|t| t.ends_with("+00:00"))
                {
                    DateTime::parse_from_rfc3339(x.as_str().unwrap()).unwrap();
                } else {
                    same(x, v, &format!("{at}.{k}"))
                }
            }
            assert_eq!(a.len(), b.len(), "extra fields at {at}");
        }
        (V::Array(a), V::Array(b)) => {
            assert_eq!(a.len(), b.len(), "{at}: array lengths");
            for (i, (x, y)) in a.iter().zip(b).enumerate() {
                same(x, y, &format!("{at}[{i}]"))
            }
        }
        (V::Number(x), V::Number(y)) => {
            let (x, y) = (x.as_f64().unwrap(), y.as_f64().unwrap());
            assert!(
                (x - y).abs() <= 1e-10 * y.abs().max(1.),
                "{at}: native {x} != python {y}"
            );
        }
        _ => assert_eq!(actual, expected, "{at}"),
    }
}
fn q(pairs: &[(&str, &str)]) -> HashMap<String, String> {
    pairs
        .iter()
        .map(|(k, v)| (k.to_string(), v.to_string()))
        .collect()
}
#[test]
fn route_boundaries() {
    let root = Path::new(".");
    let empty = q(&[]);
    assert!(
        handle(root, "/api/options/leverage-series", &empty)
            .unwrap()
            .is_none()
    );
    assert!(
        handle(root, "/api/market-structure/us/flows", &empty)
            .unwrap()
            .is_none()
    );
    assert!(
        handle(
            root,
            "/api/market-structure/summary",
            &q(&[("market", "other")])
        )
        .is_err()
    );
    assert_eq!(
        handle(root, "/api/market-structure/channel/", &empty).unwrap_err(),
        "missing channel_id"
    );
    assert_eq!(
        handle(root, "/api/options/positioning", &empty).unwrap_err(),
        "缺少必要參數 market"
    );
    assert_eq!(
        project(
            "/api/market-structure/channel/x",
            &empty,
            &json!({"data":{"channels":[]}})
        )
        .unwrap_err(),
        "unknown channel_id: x"
    );
}
#[test]
#[ignore = "Python reference comparison, run npm run test:parity"]
fn python_parity() {
    // Use only synthetic files, even when invoked in an environment with a licensed CSV configured.
    if std::env::var_os("MARKET_STRUCTURE_CSV").is_some() {
        let child = Command::new(std::env::current_exe().unwrap())
            .args(["--exact", "python_parity"])
            .env_remove("MARKET_STRUCTURE_CSV")
            .status()
            .unwrap();
        assert!(child.success());
        return;
    }
    let dir = tempfile::tempdir_in(env!("CARGO_MANIFEST_DIR")).unwrap();
    let root = dir.path();
    let output = Command::new("python3")
        .args([
            "-IB",
            concat!(env!("CARGO_MANIFEST_DIR"), "/tests/reference.py"),
        ])
        .current_dir(root)
        .env_clear()
        .env("PATH", std::env::var_os("PATH").unwrap())
        .output()
        .unwrap();
    assert!(
        output.status.success(),
        "{}",
        String::from_utf8_lossy(&output.stderr)
    );
    let reference: V = serde_json::from_slice(&output.stdout).unwrap();
    let r = &reference;
    let now = "2020-06-06T23:59:59.999999Z".parse().unwrap();
    let empty = q(&[]);
    let position = "/api/options/positioning";
    let us = "US_EQUITY";
    let kr = "KR_EQUITY";
    let make = |market: &str, providers: Option<&V>| {
        build_market_structure(root, market, "abc", providers, now).unwrap()
    };
    same(&make(us, Some(&r["us"])), &r["snapshot"], "snapshot");
    same(&make(kr, None), &r["empty_kr"], "empty_kr");
    same(
        &make(kr, Some(&r["missing_kr"])),
        &r["missing_kr_summary"],
        "missing Korean components",
    );
    same(
        &make(kr, Some(&json!({"errors":{"kimpremium":"no response"}}))),
        &r["failed_kr_summary"],
        "failed Korea",
    );
    let forced = handle_with_sources(
        root,
        "/api/market-structure/kr/leverage",
        &q(&[("market", us)]),
        &json!({"kimpremium":r["kr"]}),
    )
    .unwrap()
    .unwrap();
    assert_eq!(forced["data"][0]["market"], kr);
    assert_eq!(forced["data"][0]["symbol"], "KOSPI");
    assert!(
        handle_with_sources(
            root,
            "/api/market-structure/summary",
            &empty,
            &json!({"us_margin":[]})
        )
        .unwrap()
        .is_none()
    );
    fs::write(root.join("series.csv"), r["bad_csv"].as_str().unwrap()).unwrap();
    same(&make(us, Some(&r["partial"])), &r["bad"], "invalid inputs");
    fs::copy(root.join("full.csv"), root.join("series.csv")).unwrap();
    same(
        &handle(
            root,
            "/api/market-structure/summary",
            &q(&[("symbol", "abc"), ("fetch", "NO")]),
        )
        .unwrap()
        .unwrap(),
        &r["offline"],
        "offline",
    );
    for (market, prefix, inputs) in [
        (us, "us", r["us"].clone()),
        (kr, "kr", json!({"kimpremium":r["kr"]})),
    ] {
        let summary = make(market, Some(&inputs));
        same(&summary, &r[format!("{prefix}_full")], prefix);
        for (path, expected) in r["views"][prefix].as_object().unwrap() {
            same(
                &project(path, &empty, &summary).unwrap().unwrap(),
                expected,
                path,
            )
        }
    }
    for (key, file, historical) in [
        ("weekly_contracts", "weekly.csv", false),
        ("annual_contracts", "annual.csv", true),
    ] {
        let selected =
            sources::tff_contracts(fs::File::open(root.join(file)).unwrap(), historical).unwrap();
        same(&json!(selected), &r[key], key);
    }
    let contracts = r["contracts"].as_array().unwrap();
    for (key, historical) in [("historical", true), ("weekly", false)] {
        same(
            &json!(sources::cftc(contracts, "2026-12-14", historical).unwrap()),
            &r[key],
            key,
        )
    }
    let csv =
        sources::positioning_csv(fs::File::open(root.join("positions.csv")).unwrap()).unwrap();
    same(&json!(csv), &r["csv_obs"], "csv");
    same(
        &build_positioning_context(
            us,
            None,
            csv.clone(),
            r["statuses"].as_array().unwrap().clone(),
            &json!({}),
        )
        .unwrap(),
        &r["context"],
        "context",
    );
    for (key, query, inputs) in [
        ("pos_offline", q(&[("market", us), ("fetch", "0")]), V::Null),
        (
            "pos_csv",
            q(&[("market", "JP_EQUITY"), ("fetch", "false")]),
            json!({"csv_observations":csv}),
        ),
        (
            "pos_kr",
            q(&[("market", kr), ("symbol", "kospi")]),
            json!({"kimpremium":r["kr"]}),
        ),
        (
            "pos_us",
            q(&[("market", us), ("market_cap_usd", "500")]),
            json!({"finra_rows":r["finra_rows"],"errors":{"cftc_tff":"no report"}}),
        ),
    ] {
        same(
            &handle_with_sources(root, position, &query, &inputs)
                .unwrap()
                .unwrap(),
            &r[key],
            key,
        )
    }
    assert!(
        handle(root, position, &q(&[("market", us)]))
            .unwrap()
            .is_none()
    );
    assert!(
        handle(root, position, &q(&[("market", "JP_EQUITY")]))
            .unwrap()
            .is_some()
    );
}
