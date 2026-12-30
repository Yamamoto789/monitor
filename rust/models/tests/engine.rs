//! Offline, deterministic safety checks for the library interface used by the collector.
use chrono::{Days, NaiveDate};
use monitor_models::{evaluate, momentum_event, momentum_view, symbols};
use serde_json::{Value as V, json};
fn bars(n: usize) -> Vec<V> {
    let first = NaiveDate::from_ymd_opt(2026, 1, 1).unwrap();
    (0..n)
        .map(|i| {
            let d = first + Days::new(i as u64);
            let p = 100. + i as f64 * 0.1;
            json!({"date":d,"close":p,"low":p-1.,"high":p+1.,"volume":1234})
        })
        .collect()
}

#[test]
fn backtests_only_score_complete_labels_available_at_anchor() {
    let p = bars(22);
    let rows = json!([
        {"date":"2026-01-01","score":0,"published_at":"2026-01-01T23:00:00-05:00"},
        {"date":"2026-01-02","score":100,"available_at":"2026-01-03T01:00:00+02:00"},
        {"date":"2026-01-03","score":70}
    ]);
    let result = evaluate(json!({"op":"backtest","model_rows":rows,"price_bars":p})).unwrap();
    assert_eq!(result["observations"], 1);
    assert_eq!(result["buckets"][3]["observations"], 1);
    assert_eq!(result["rejected_lookahead_rows"], 1);
    assert_eq!(result["buckets"][0]["tail_event_frequency"], V::Null);
    let short =
        evaluate(json!({"op":"backtest","model_rows":rows,"price_bars":p,"as_of":"2026-01-21"}))
            .unwrap();
    assert_eq!(short["status"], "UNAVAILABLE");
    assert_eq!(short["observations"], 0);
}

#[test]
fn a_date_only_release_is_unknown_until_utc_end_of_day() {
    let mut req = json!({"op":"point_in_time","model_date":"2026-12-24T09:00:00Z","value_key":"value",
        "observations":[{"publication_date":"2026-12-24","value":2},
        {"published_at":"2026-12-23T23:59:59Z","value":1},{"value":99}]});
    assert_eq!(evaluate(req.clone()).unwrap(), 1);
    req["model_date"] = json!("2026-12-24");
    assert_eq!(evaluate(req).unwrap(), 2);
}

#[test]
fn release_age_respects_early_closes_holidays_and_future_timestamps() {
    let report = |t: &str, stamp: &str| {
        evaluate(json!({"op":"freshness","now":t,"published_at":stamp,
        "policy":{"frequency":"daily","fresh_days":0,"warning_days":1,"stale_days":2}}))
        .unwrap()
    };
    assert_eq!(
        report("2026-12-24T17:59:59Z", "2026-12-23")["status"],
        "FRESH"
    );
    assert_eq!(
        report("2026-12-24T18:00:00Z", "2026-12-23")["status"],
        "WARNING"
    );
    assert_eq!(report("2026-12-28T20:59:00Z", "2026-12-23")["age_days"], 1);
    assert_eq!(report("2026-12-28T21:00:00Z", "2026-12-23")["age_days"], 2);
    assert_eq!(
        report("2026-12-28T20:59:00Z", "2026-12-28T21:00:00Z")["status"],
        "FUTURE"
    );
}

#[test]
fn historical_validation_uses_only_then_known_revisions_and_excludes_unaligned_prices() {
    let mut spy = bars(260);
    let spx = spy.clone();
    spy.remove(0);
    let dates = [
        spx[254]["date"].clone(),
        spx[255]["date"].clone(),
        spx[255]["date"].clone(),
    ];
    let req = json!({"op":"validation","spx":spx,"spy":spy,
        "leverage":{"finra":{"publicationDate":dates,"p10":[1,2,3]}}});
    let history = evaluate(req).unwrap();
    let rows = history["daily_snapshots"].as_array().unwrap();
    assert_eq!(rows.len(), 7);
    assert_eq!(rows[0]["date"], spx[253]["date"]);
    assert!(rows[0]["retail_leverage"].is_null());
    assert_eq!(rows[1]["retail_leverage"], 1.);
    assert_eq!(rows[2]["retail_leverage"], 3.);
    assert_eq!(history["observations"], 0);
}

#[test]
fn no_liquidity_imputation_or_future_borrowing() {
    let mut rows = bars(45);
    rows[30]["volume"] = V::Null;
    let mut req = json!({"op":"liquidity","bars":rows,"as_of":rows[30]["date"]});
    let result = evaluate(req.clone()).unwrap();
    assert!(result["current"]["score"].is_null());
    assert_eq!(result["history"].as_object().unwrap().len(), 9);
    req["bars"][35]["close"] = json!(10000);
    assert_eq!(evaluate(req).unwrap(), result);
    assert!(evaluate(json!({"op":"rotation","as_of":true,"universe":{"market_benchmark":"SPY"},"histories":{}})).is_err());
}

#[test]
fn stale_etf_is_absent_from_scores_but_retains_observed_inputs() {
    let e = json!({"status":"AVAILABLE","published_at":"2026-12-23","as_of":"2026-10-01",
        "leverage_stock":{"gross_exposure_percentile":80},
        "current_day_estimated_rebalance":{"status":"AVAILABLE","sell_pressure_percentile":99}});
    let l = evaluate(json!({"op":"leverage_layers","etf":e,"now":"2026-12-24T20:00:00Z"})).unwrap();
    assert_eq!(
        l["leverage_stock"]["components"]["leveraged_etf_gross_exposure"],
        80
    );
    assert!(l["leverage_stock"]["score"].is_null());
    assert!(l["forced_flow"]["score"].is_null());
    let state =
        evaluate(json!({"op":"current","etf":e,"leverage_layers":l,"liquidity":{"score":50}}))
            .unwrap();
    assert_eq!(state["score"], 50.);
    assert_eq!(state["missing_components"].as_array().unwrap().len(), 6);
}

#[test]
fn rejected_or_missing_inputs_never_produce_a_neutral_cta() {
    let prices = vec![100.; 253];
    let flat = evaluate(json!({"op":"cta","prices":prices})).unwrap();
    assert_eq!(flat["sell_pressure_score"], 50.);
    assert!(evaluate(json!({"op":"cta","prices":prices[..252]})).is_err());
    assert!(evaluate(json!({"op":"cta","prices":[1,-1]})).is_err());
    assert!(
        evaluate(json!({"op":"snapshot","now":"2026-12-24T20:00:00Z","histories":{}})).is_err()
    );
    assert!(evaluate(json!({"op":"study","history":[]})).is_err());
    assert!(evaluate(json!({"op":"seven","inputs":{},"cutoff":"2026-01-01"})).is_err());
    assert!(evaluate(json!({"op":"rotation","universe":{},"as_of":true})).is_err());
}

#[test]
fn events_deduplicate_and_forward_rows_never_cross_symbols() {
    let m = json!({"momentum_rotation":{"as_of":"2026-12-23","securities":{"ABC":{"lifecycle":"Accelerating"}}}});
    let opt = json!({"forward_options":{"regime":"POSITIONING_BUILDING"},"momentum_cross_strategy":{"agent_event":{"underlying":"XYZ"}}});
    let c = momentum_view("/api/v1/momentum", "abc", &m, &opt).unwrap();
    assert_eq!(c["agent_event"]["event"], "FORWARD_POSITIONING_BUILDING");
    let repeat = momentum_event(&c, &c);
    assert_eq!(repeat["deduplicated"], true);
    assert!(repeat["event"].is_null());
    let row = momentum_view("/api/v1/momentum/forward-options", "abc", &m, &opt).unwrap();
    assert!(row["agent_event"].is_null());
    assert!(symbols().windows(2).all(|w| w[0] < w[1]));
}

#[test]
fn gamma_is_two_sided_and_requires_same_session_archival() {
    let stamp = "2026-12-24T17:30:00Z";
    let metrics=json!({"eligible":true,"method":"forward-v2","curves":[{},{},{},{"shock":0,"call":100,"put":300}]}).to_string();
    let signals = |archived: &str| {
        evaluate(json!({"op":"native_signals","records":[[stamp,archived,metrics]]})).unwrap()
    };
    assert_eq!(signals("2026-12-24T18:00:00Z")["2026-12-24"], 75.);
    assert_eq!(signals("2026-12-25T12:00:00Z"), json!({}));
    assert_eq!(signals("2026-12-24T17:29:59Z"), json!({}));
    assert!(evaluate(json!({"op":"split_csv","text":"date,available_at,call_gex,put_gex\n2026-12-24,2026-12-25T19:00:00Z,100,300\n"})).is_err());
}
