use monitor_leverage::{calculate_dataset, handle, market_context, project};
use serde_json::{Value, json};
use std::{collections::HashMap, path::Path};
const BASE: &str = "/api/v1/leverage/";

fn fund(d: &str, sym: &str, shares: f64) -> Value {
    json!({"date":d,"published_at":d,"ticker":sym,"underlying_key":"AAA","leverage":2.0,
        "nav":10.0,"shares_outstanding":shares,"source_quality":"issuer"})
}
fn calc(rows: &[Value]) -> Value {
    calculate_dataset(
        Path::new(env!("CARGO_MANIFEST_DIR")),
        rows,
        &json!({"as_of":"2025-09-01"}),
    )
    .unwrap()
}
#[test]
fn projections_validate_required_parameters_and_unknowns() {
    let d = calc(&[]);
    for endpoint in ["state", "normalization", "single-stock-etf/series"] {
        assert_eq!(
            project(&format!("{BASE}{endpoint}"), &HashMap::new(), &d).unwrap_err(),
            "missing required parameter underlying"
        );
    }
    let q = HashMap::from([
        ("underlying".into(), "aaa".into()),
        ("since".into(), "2025-02-29".into()),
    ]);
    assert_eq!(
        project(&format!("{BASE}single-stock-etf/series"), &q, &d).unwrap_err(),
        "day is out of range for month"
    );
    assert!(
        project(&format!("{BASE}missing"), &q, &d)
            .unwrap()
            .is_none()
    );
    let state = project(&format!("{BASE}state"), &q, &d).unwrap().unwrap();
    assert_eq!(state["status"], "UNAVAILABLE");
    assert_eq!(state["reason"], "No point-in-time data for AAA");
    assert!(state["state"].is_null());
}
#[test]
fn manifest_and_routes_agree() {
    let root = Path::new(env!("CARGO_MANIFEST_DIR"));
    let q = HashMap::new();
    let get = |leaf: &str| handle(root, &format!("{BASE}{leaf}"), &q).unwrap().unwrap();
    let spec = get("openapi.json");
    let manifest = get("agent.json");
    assert_eq!(
        manifest["endpoints"],
        json!(
            spec["paths"]
                .as_object()
                .unwrap()
                .keys()
                .collect::<Vec<_>>()
        )
    );
    assert_eq!(manifest["endpoints"].as_array().unwrap().len(), 10);
    assert!(
        get("agent.md")
            .as_str()
            .unwrap()
            .starts_with("# 美國槓桿監控")
    );
}
#[test]
fn gap_and_reverse_split_keep_real_balances() {
    let a = fund("2025-01-06", "AL", 1000.);
    let mut b = fund("2025-01-07", "AL", 100.);
    b["split_adjustment_factor"] = json!(0.1);
    b["nav"] = json!(100.);
    let c = fund("2025-01-09", "AL", 110.);
    let data = calc(&[a, b, c]);
    let r = &data["underlyings"][0];
    assert_eq!(r["series"][1]["capital_flow_usd"], 0.);
    assert!(r["capital_flow_1d_usd"].is_null());
    assert_eq!(r["funds"][0]["gap_flow_usd"], 100.);
    assert_eq!(r["historical_cost_capital_stock_usd"], 10100.);
}
#[test]
fn future_join_and_revision_are_hidden() {
    let mut original = fund("2025-01-06", "AL", 1000.);
    original["underlying_return_today"] = json!(-0.2);
    original["adv20_notional_usd"] = json!(100.);
    original["market_context_fetched_at"] = json!("2025-09-02T00:00:00Z");
    let mut future = fund("2025-01-06", "AL", 9000.);
    future["available_at"] = json!("2025-09-02T00:00:00Z");
    let data = calc(&[original, future]);
    let r = &data["underlyings"][0];
    assert_eq!(r["history_sessions"], 1);
    assert_eq!(r["aum_usd"], 10000.);
    assert!(r["liquidity"]["selected_capacity_usd"].is_null());
    assert_eq!(
        r["current_day_estimated_rebalance"]["status"],
        "UNAVAILABLE"
    );
}
#[test]
fn sell_pressure_needs_twenty_sessions_with_return_and_liquidity() {
    let rows = |count: usize| {
        (1..=count)
            .map(|i| {
                let mut row = fund(&format!("2025-01-{i:02}"), "AL", 1000.);
                row["underlying_return_today"] = json!(-0.001 * i as f64);
                row["adv20_notional_usd"] = json!(100000.);
                row
            })
            .collect::<Vec<_>>()
    };
    let current =
        |rows: &[Value]| calc(rows)["underlyings"][0]["current_day_estimated_rebalance"].clone();
    let short = current(&rows(19));
    assert_eq!(short["status"], "AVAILABLE");
    assert_eq!(short["historical_percentile_observations"], 19);
    assert!(short["sell_pressure_percentile"].is_null());
    assert_eq!(
        short["historical_percentile_reason"],
        "Fewer than 20 sessions have an observed return and liquidity"
    );
    let full = current(&rows(20));
    assert_eq!(full["historical_percentile_observations"], 20);
    assert_eq!(full["sell_pressure_percentile"], 97.5);
    // A captured session without market context does not count.
    let mut gap = rows(20);
    gap[4]["underlying_return_today"] = Value::Null;
    let gap = current(&gap);
    assert_eq!(gap["historical_percentile_observations"], 19);
    assert!(gap["sell_pressure_percentile"].is_null());
}
#[test]
fn silent_fund_has_no_daily_flow_and_coverage_events_are_deduplicated() {
    let rows = vec![
        fund("2025-01-06", "AL", 500.),
        fund("2025-01-06", "AS", 100.),
        fund("2025-01-07", "AL", 501.),
        fund("2025-01-08", "AL", 502.),
        fund("2025-01-08", "AS", 101.),
    ];
    let mut d=calculate_dataset(Path::new(env!("CARGO_MANIFEST_DIR")),&rows,&json!({
        "as_of":"2025-01-10","known_products":[{"ticker":"AL","underlying_key":"AAA"},{"ticker":"AS","underlying_key":"AAA"}]
    })).unwrap();
    let series = &d["single_stock_etf"][0]["series"];
    assert_eq!(series[1]["carried_forward_products"], json!(["AS"]));
    assert_eq!(series[1]["capital_flow_usd"], 10.);
    assert_eq!(series[1]["capital_stock_usd"], 6010.);
    assert_eq!(series[1]["agent_event"]["event"], "DATA_COVERAGE_DEGRADED");
    assert_eq!(series[2]["agent_event"]["event"], "DATA_RECOVERED");
    let events = d["single_stock_etf"][0]["events"].as_array_mut().unwrap();
    events.push(events[0].clone());
    let projected = project(&format!("{BASE}events"), &HashMap::new(), &d)
        .unwrap()
        .unwrap();
    assert_eq!(projected["data"].as_array().unwrap().len(), 2);
}
#[test]
fn zero_flow_has_python_snapshot_identity() {
    let rows=(0..6).map(|i|{
        let d=format!("2025-01-{:02}",i+2);
        json!({"date":d,"symbol":"IX","underlying":"SPY","leverage":3,"shares_outstanding":1000,
        "nav":10.35+i as f64/13.,"published_at":format!("{d}T17:00:00-04:00"),"source_quality":"issuer",
        "free_float_market_cap_usd":1000000,"adv20_notional_usd":5000+i,"daily_sigma20":0.03456})
    }).collect::<Vec<_>>();
    let data = calc(&rows);
    let r = &data["index_letf"][0];
    assert_eq!(
        r["normalization_transition"]["input_snapshot_hash"],
        "4cece5e0c12e3c87418633942257fe7d919547e993cc3ebe342ab85476c08889"
    );
}
#[test]
fn partial_market_bar_affects_return_only() {
    let bars=(1..=23).map(|i|json!({"timestamp":format!("2025-01-{i:02}T14:30:00Z"),"close":100+i,"volume":10,"partial":i==22})).collect::<Vec<_>>();
    let history = json!({"timezone":"America/New_York","candles":bars});
    let context = market_context::derive_market_context(
        &history,
        "SPX",
        "2025-01-22T16:00:00-05:00",
        "2025-01-22",
        false,
    )
    .unwrap();
    assert_eq!(context["market_symbol"], "SPY");
    assert_eq!(context["history_observations"], 22);
    assert_eq!(context["latest_completed_session"], "2025-01-21");
    assert_eq!(context["adv20_notional_usd"], 1115.);
    assert_eq!(context["underlying_return_today"], 122. / 121. - 1.);
    assert_eq!(
        market_context::derive_market_context(&history, "SPX", "2025-01-22", "2025-01-22", true)
            .unwrap_err(),
        "no market bar for observation date 2025-01-22"
    );
    let row = json!({"underlying_return_today":0.25,"liquidity_available_at":"2025-01-01"});
    let joined = market_context::join_market_context(&row, &context);
    assert_eq!(joined["underlying_return_today"], 0.25);
    assert_eq!(
        joined["liquidity_available_at"],
        "2025-01-22T21:00:00+00:00"
    );
}
