//! Routing and failure contract on a small synthetic chain. No Python needed.
use monitor_analytics::{analyze, analyze_at, dte_scenarios};
use serde_json::{Value, json};
use std::{collections::HashMap, path::PathBuf};

fn root() -> PathBuf {
    PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../..")
}

fn query(pairs: &[(&str, &str)]) -> HashMap<String, String> {
    pairs
        .iter()
        .map(|(k, v)| (k.to_string(), v.to_string()))
        .collect()
}

fn chain() -> Value {
    let mut options = Vec::new();
    for expiration in ["2026-06-26", "2026-07-17"] {
        for strike in [96, 98, 100, 102, 104] {
            for (kind, sign) in [("call", 1.0), ("put", -1.0)] {
                let money = strike as f64 / 100.0;
                let zone = if (money - 1.0).abs() <= 0.02 {
                    "ATM"
                } else if (money > 1.0) == (kind == "call") {
                    "OTM"
                } else {
                    "ITM"
                };
                let delta = sign * (0.5 - sign * (money - 1.0) * 6.0);
                options.push(json!({
                    "expiration": expiration, "strike": strike, "type": kind, "iv": 0.2,
                    "bid": 1.0, "ask": 1.1, "mid": 1.05, "volume": 30, "open_interest": 200,
                    "multiplier": 100, "dividend_yield": 0.0, "risk_free_rate": 0.045,
                    "greeks": {"delta": delta}, "delta_source": "provided",
                    "moneyness": money, "moneyness_zone": zone,
                }));
            }
        }
    }
    json!({
        "symbol": "TEST", "market": "US_EQUITY", "underlying_price": 100.0,
        "timestamp": "2026-06-22T15:30:00Z", "market_liquidity": {}, "options": options,
        "market_params_used": {"pricing_model": "black_scholes_merton", "risk_free_rate": 0.045,
                               "typical_iv_range": [0.15, 0.6]},
        "context": {"source": "cboe", "source_metadata": {"analysis_price": {"value": 100.0}}},
        "pit_exclusions": {"revision_after_cutoff": 0, "oi_not_yet_available": 0},
    })
}

fn with(field: &str, value: Value) -> Value {
    let mut chain = chain();
    chain[field] = value;
    chain
}

#[test]
fn returns_a_live_report() {
    let report = analyze(&root(), &chain(), &query(&[("source", "auto")]))
        .unwrap()
        .unwrap();
    assert_eq!(report["instrument_id"], "US_EQUITY:TEST");
    assert_eq!(report["provenance"]["source"], "cboe");
    assert_eq!(report["provenance"]["analysis_mode"], "live");
    assert!(report["exposure"]["total_gex_usd_per_pct"].is_number());
    let flow = &report["options_intelligence"]["capabilities"]["premium_flow"];
    assert_eq!(flow["status"], "PROVIDER_REQUIRED");
}

#[test]
fn query_source_names_an_unlabelled_chain() {
    let chain = with("context", json!({}));
    let report = analyze_at(&root(), &chain, &query(&[("source", "okx")]), None)
        .unwrap()
        .unwrap();
    assert_eq!(report["provenance"]["source"], "okx");
    let report = analyze_at(&root(), &chain, &query(&[]), None)
        .unwrap()
        .unwrap();
    assert_eq!(report["provenance"]["source"], "snapshot");
}

#[test]
fn provider_dependent_inputs_fall_back() {
    let store = with("pit_episode_store_path", json!("unopened.sqlite"));
    assert!(analyze(&root(), &store, &query(&[])).unwrap().is_none());
    let strict = with("pit_mode", json!("STRICT_RESEARCH_PIT"));
    let strict_report = analyze(&root(), &strict, &query(&[])).unwrap().unwrap();
    let contract = &strict_report["options_intelligence"]["shared_snapshot"]["contracts"][0];
    assert!(contract["open_interest"].is_null());
    assert_eq!(
        contract["oi_pit_exclusion_reason"],
        "PIT_AVAILABILITY_UNVERIFIED"
    );
    for pair in [
        ("trade_provider", "thetadata"),
        ("source", "demo"),
        ("playbook", "x"),
    ] {
        assert_eq!(
            analyze(&root(), &chain(), &query(&[pair])).unwrap(),
            None,
            "{pair:?}"
        );
    }
}

#[test]
fn malformed_input_is_an_error() {
    for (field, value) in [
        ("symbol", Value::Null),
        ("market", json!("")),
        ("timestamp", json!("soon")),
        ("underlying_price", json!(0)),
        ("underlying_price", json!("100")),
        ("options", Value::Null),
    ] {
        assert!(
            analyze(&root(), &with(field, value), &query(&[])).is_err(),
            "{field}"
        );
    }
    assert!(analyze(&root(), &chain(), &query(&[("dealer_model", "unknown")])).is_err());
    assert!(analyze(&root(), &chain(), &query(&[("dte_bucket", "nope")])).is_err());
}

#[test]
fn scenario_hours_are_bounded() {
    let report = analyze_at(&root(), &chain(), &query(&[]), None)
        .unwrap()
        .unwrap();
    for hours in [&[][..], &[0.0], &[169.0], &[f64::NAN], &[1.0; 7]] {
        assert!(dte_scenarios(&root(), &report, hours, None).is_err());
    }
    let result = dte_scenarios(&root(), &report, &[24.0, 1.0, 24.0], None).unwrap();
    assert_eq!(result["scenarios"].as_array().unwrap().len(), 2);
    assert_eq!(result["scenarios"][0]["elapsed_hours"], 1.0);
}

#[test]
fn incomplete_wing_preserves_other_metrics_and_selected_band() {
    use monitor_analytics::{calendar::Calendar, config, levels, metrics};
    let mut data = chain();
    data["options"][1]["iv"] = Value::Null;
    let cal = Calendar::load(&root(), "US_EQUITY").unwrap();
    let res = metrics::compute(
        &data,
        &config(&root(), "metrics_params.json").unwrap(),
        &cal,
    )
    .unwrap();
    let skew = &res["skew_by_expiration"][0];
    assert!(skew["put_skew"].is_null());
    assert!(skew["call_skew"].is_number());
    assert_eq!(skew["skew_direction"], "unknown");
    data["dte_scope"] = json!({"mode":"range","minimum_dte":0,"maximum_dte":30});
    let mut params = config(&root(), "levels_params.json").unwrap();
    params["oi_horizons"]["STRUCTURAL"]["fallback_spot_range_pct"] = json!(0.17);
    let report = levels::oi_profile(&data, &params, &Value::Null, &cal).unwrap();
    assert_eq!(
        report["horizons"]["SELECTED"]["reachability"]["move_pct"],
        0.17
    );
}

#[test]
fn tape_reports_quote_premium_and_signed_greeks_separately() {
    let mut data = chain();
    let quote = json!({"expiration":"2026-06-26","strike":100,"type":"call","price":1.1,"size":5,
        "ask":1.1,"bid":1.0,"timestamp":"2026-06-22T15:29:58Z","delta":0.5,"gamma":0.02,"underlying_price":100,
        "trade_id":"verified","conditions":["ISO"]});
    let mut stale = quote.clone();
    stale["timestamp"] = json!("2026-06-22T15:29:59Z");
    stale["quote_age_ms"] = json!(5000);
    stale["price"] = json!(1.0);
    let mut future = quote.clone();
    future["available_at"] = json!("2026-06-22T15:31:00Z");
    data["trades"] = json!([quote, stale, future]);
    let report = analyze_at(&root(), &data, &query(&[]), None)
        .unwrap()
        .unwrap();
    let analytic = &report["options_intelligence"];
    let flow = &analytic["premium_flow"];
    assert_eq!(analytic["contract_coverage"]["trade_count"], 2);
    assert_eq!(flow["classifier_side"]["session"]["classified_trades"], 2);
    assert_eq!(flow["quote_side"]["session"]["classified_trades"], 1);
    assert_eq!(flow["quote_side"]["session"]["ncp_usd"], 550.0);
    assert_eq!(
        flow["classifier_side"]["session"]["signed_delta_notional_usd"],
        0.0
    );
    assert_eq!(flow["diagnostics"]["severely_stale_quote_share"], 0.5);
    assert_eq!(
        analytic["positioning"]["dealer_directionalized_gex"]["eligible_trade_count"],
        2
    );
}

#[test]
fn earnings_after_expiry_close_selects_next_expiry_and_known_revision() {
    let mut data = chain();
    data["earnings_event"] =
        json!({"earnings_timestamp":"2026-06-26T20:00:00Z","published_at":"2026-06-21T10:00:00Z"});
    data["consensus"] = json!({"revisions":[{"available_at":"2026-06-21T15:30:00Z","eps":1.0},
        {"available_at":"2026-06-23T15:30:00Z","eps":9.0}]});
    data["options_lead_days_history"] = json!([]);
    let report = analyze_at(&root(), &data, &query(&[]), None)
        .unwrap()
        .unwrap();
    let analytic = &report["options_intelligence"];
    assert_eq!(analytic["earnings"]["event_expiry"], "2026-07-17");
    assert_eq!(analytic["earnings"]["event_straddle"]["premium_usd"], 2.1);
    assert_eq!(analytic["earnings"]["consensus"]["data"]["eps"], 1.0);
    assert_eq!(
        analytic["forward_options"]["lead_days"]["status"],
        "INSUFFICIENT_HISTORY"
    );
}

#[test]
fn open_close_partial_coverage_reports_the_excluded_size() {
    let mut data = chain();
    let good = json!({"timestamp":"2026-06-22T15:30:00Z","expiration":"2026-06-26","open_close":"OPEN","side":"buy","amount":2,"delta":0.5,"vega":30,"vega_unit":"PER_1_IV_UNIT"});
    let mut bad = good.clone();
    bad["amount"] = json!(0);
    data["open_close"] = json!([good, bad]);
    let report = analyze_at(&root(), &data, &query(&[]), None)
        .unwrap()
        .unwrap();
    let forward = &report["options_intelligence"]["forward_options"];
    assert_eq!(
        forward["opening_directional_delta"]["status"],
        "PARTIAL_COVERAGE"
    );
    assert_eq!(
        forward["opening_directional_delta"]["excluded_invalid_size"],
        1
    );
    assert!(forward["opening_directional_delta"]["value"].is_null());
    assert_eq!(forward["opening_directional_delta"]["partial_value"], 100.0);
    assert_eq!(forward["opening_directional_vega"]["partial_value"], 60.0);
}
