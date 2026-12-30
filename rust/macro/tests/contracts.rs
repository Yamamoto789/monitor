use monitor_macro::{
    build_macro_snapshot, cross_asset_deleveraging_resonance, cross_regime, handle, history,
    portfolio_mode, standardized_dv01,
};
use serde_json::json;
use std::{collections::HashMap, path::Path};

const ROUTE: &str = "/api/options/macro-liquidity";

#[test]
fn offline_route_and_validation_skip_network() {
    let root = Path::new(env!("CARGO_MANIFEST_DIR"));
    let offline = HashMap::from([("fetch".to_string(), "false".to_string())]);
    let response = handle(root, ROUTE, &offline).unwrap().unwrap();
    assert_eq!(response["score_history"]["captured"], false);
    assert_eq!(response["status"], "UNAVAILABLE");
    assert_eq!(handle(root, "/other", &HashMap::new()).unwrap(), None);
    for bad in ["-1", "101", "NaN", "inf", "broken"] {
        assert!(
            handle(
                root,
                ROUTE,
                &HashMap::from([("mechanical_score".into(), bad.into())])
            )
            .is_err()
        );
    }
}
#[test]
fn custom_thresholds_and_resonance() {
    let t = json!({"macro_high":60,"mechanical_high":30});
    assert_eq!(
        cross_regime(Some(30.), Some(59.), &t)["state"],
        "FLOW FRAGILE"
    );
    assert_eq!(
        cross_regime(Some(30.), Some(60.), &t)["state"],
        "CASCADE RISK"
    );
    let state =
        cross_asset_deleveraging_resonance(Some(60.), None, Some(70.), Some(50.), Some(80.), 50.);
    assert_eq!(state["state"], "HIGH");
    assert_eq!(state["score"], 65.);
    assert_eq!(
        state["high_channels"],
        json!([
            "yen_carry",
            "dealer_short_gamma",
            "letf",
            "liquidity_fragility"
        ])
    );
}
#[test]
fn exact_session_only_and_latest_duplicate() {
    let rows = json!([{"date":"2026-12-23","score":9},{"date":"2026-12-22","score":6},{"date":"2026-12-22","score":5}]);
    let daily = history::daily_history(rows.as_array().unwrap());
    let day = "2026-12-30".parse().unwrap();
    let closed = json!(["2026-12-25"]);
    assert_eq!(
        history::session_reference(&daily, day, 5, &closed),
        Some(5.)
    );
    assert_eq!(
        history::session_reference(&daily[1..], day, 5, &closed),
        None
    );
}
#[test]
fn funded_rows_must_be_available_at_the_exact_cutoff() {
    let mut input = json!({"as_of":"2026-12-30T08:00:00-05:00","series":{
       "SOFR":[{"series_id":"SOFR","status":"AVAILABLE","observation_date":"2026-12-29","published_at":"2026-12-30T13:00:00Z","value":4}],
       "IORB":[{"series_id":"IORB","status":"AVAILABLE","observation_date":"2026-12-29","published_at":"2026-12-30","value":3}]}});
    let root = Path::new(env!("CARGO_MANIFEST_DIR"));
    let first = build_macro_snapshot(root, &input).unwrap();
    assert!(first["components"]["funding_stress"]["score"].is_null());
    input["series"]["IORB"][0]["available_at"] = json!("2026-12-30T13:00:00Z");
    let x = build_macro_snapshot(root, &input).unwrap();
    assert_eq!(
        x["components"]["funding_stress"]["metrics"]["sofr_iorb"]["current_bps"],
        100.
    );
    assert_eq!(
        x["components"]["funding_stress"]["freshness"]["status"],
        "UNAVAILABLE"
    );
    assert!(x["score"].is_null());
}
#[test]
fn duration_requires_explicit_portfolio() {
    assert_eq!(standardized_dv01(100_000_000., 8.), 80_000.);
    assert_eq!(
        portfolio_mode(&json!({"nav":1}), Some(1.), Some(1.))["status"],
        "INVALID_MISSING_EXPLICIT_INPUT"
    );
    let p = json!({"dv01":45,"currency":"USD","market_value":1000,"nav":0,"hedge_ratio":0.25,"leverage":2});
    let x = portfolio_mode(&p, Some(2.), Some(0.01));
    assert_eq!(x["estimated_duration_pnl"], -90.);
    assert_eq!(x["fx_pnl_proxy"], 15.);
    assert!(x["duration_loss_to_nav"].is_null());
}
