//! Descriptive outcome validation from caller-supplied point-in-time observations.
use monitor_analytics::{
    calendar::stamp,
    py::{mean, rows},
};
use monitor_leverage::{detect_episode, percentile};
use serde_json::{Value as V, json};
use std::{
    collections::{BTreeMap, BTreeSet},
    path::Path,
};

type Result<T> = std::result::Result<T, String>;
fn field<'a>(v: &'a V, k: &str) -> Result<&'a str> {
    v[k].as_str().ok_or_else(|| format!("Missing {k}"))
}
fn number(v: &V) -> Option<f64> {
    v.as_f64()
        .or_else(|| v.as_str()?.parse().ok())
        .filter(|v| v.is_finite())
}
fn value(v: &V, k: &str) -> Result<f64> {
    number(&v[k]).ok_or_else(|| format!("Invalid {k}"))
}
fn close(v: &V) -> Result<f64> {
    number(&v["close"])
        .filter(|x| *x > 0.)
        .ok_or_else(|| "Expected positive closing price".into())
}
fn ordered(v: &V) -> Result<Vec<&V>> {
    let mut indexed = Vec::new();
    for row in rows(v) {
        indexed.push((field(row, "date")?, row));
    }
    indexed.sort_by_key(|(day, _)| *day);
    Ok(indexed.into_iter().map(|(_, row)| row).collect())
}
fn average(xs: &[f64]) -> Option<f64> {
    (!xs.is_empty()).then(|| mean(xs))
}
fn stddev(xs: &[f64]) -> f64 {
    let avg = mean(xs);
    let squares = xs.iter().map(|x| (x - avg).powi(2)).collect::<Vec<_>>();
    mean(&squares).sqrt()
}
fn cutoff(raw: &str) -> Result<chrono::DateTime<chrono::Utc>> {
    let raw = raw.trim();
    let timestamp = if raw.len() == 10 {
        format!("{raw}T23:59:59.999999")
    } else {
        raw.to_owned()
    };
    Ok(stamp(&timestamp, Some("UTC"))?.to_utc())
}
fn snapshots(root: &Path, req: &V) -> Result<V> {
    let mut input = json!({"series":req["series"],"volatility":req["volatility"],"srf_rows":req["srf_rows"],"japan":req["japan"]});
    let mut output = Vec::new();
    for bar in ordered(&req["price_bars"])? {
        let day = field(bar, "date")?;
        input["as_of"] = json!(day);
        let snapshot = monitor_macro::build_macro_snapshot(root, &input)?;
        let c = &snapshot["components"];
        let yen = &c["yen_carry"];
        let parts = &yen["subcomponents"];
        output.push(json!({"schema_version":"macro-pit-snapshot/1.0","date":day,"published_at":day,"spot":bar["close"],"macro_stress":snapshot["score"],"funding_stress":c["funding_stress"]["score"],"reserve_scarcity":c["reserve_scarcity"]["score"],"fed_liquidity_trend":c["fed_liquidity_proxy"]["score"],"vol_term_stress":c["volatility_term"]["score"],"rate_stress":c["rates_stress"]["score"],"dollar_stress":c["dollar_stress"]["score"],"yen_carry_stress":yen["score"],"yen_fx_stress":parts["fx"]["score"],"yen_funding_stress":parts["funding"]["score"],"yen_duration_stress":parts["duration"]["score"],"yen_resonance_stress":parts["resonance"]["score"],"yen_volatility_stress":parts["resonance"]["normalized_inputs"]["S_Volatility"],"yen_confidence":yen["confidence"],"confidence":snapshot["confidence"],"status":snapshot["status"]}));
    }
    Ok(json!(output))
}

const STATES: [&str; 7] = [
    "HIGH_FX_ONLY",
    "HIGH_DURATION_ONLY",
    "HIGH_FUNDING_ONLY",
    "HIGH_FX_DURATION",
    "HIGH_FX_FUNDING",
    "HIGH_FX_DURATION_VOLATILITY",
    "OTHER",
];
fn state(row: &V, threshold: f64) -> &'static str {
    let high = |key: &str| row[key].as_f64().is_some_and(|v| v >= threshold);
    match (
        high("yen_fx_stress"),
        high("yen_funding_stress"),
        high("yen_duration_stress"),
        high("yen_volatility_stress"),
    ) {
        (true, _, true, true) => STATES[5],
        (true, true, _, _) => STATES[4],
        (true, _, true, _) => STATES[3],
        (true, _, _, _) => STATES[0],
        (_, _, true, _) => STATES[1],
        (_, true, _, _) => STATES[2],
        _ => STATES[6],
    }
}

struct MacroOutcome {
    score: f64,
    interaction: &'static str,
    metrics: [f64; 8],
}
const METRICS: [&str; 8] = [
    "return_1d",
    "return_5d",
    "return_20d",
    "rv_5d",
    "rv_20d",
    "max_drawdown_5d",
    "max_drawdown_20d",
    "tail_event_frequency",
];
fn macro_scores(req: &V) -> Result<V> {
    let bars = ordered(&req["price_bars"])?;
    let indices: BTreeMap<_, _> = bars
        .iter()
        .enumerate()
        .map(|(i, b)| (b["date"].as_str().unwrap(), i))
        .collect();
    let threshold = match req.get("high_threshold") {
        None => 50.,
        Some(v) => number(v).ok_or("Invalid high_threshold")?,
    };
    let mut observations = vec![];
    let mut rejected = 0;
    for row in rows(&req["snapshot_rows"]) {
        let Some(day) = row["date"].as_str() else {
            continue;
        };
        let Some(&i) = indices.get(day) else { continue };
        if i + 20 >= bars.len() || row["macro_stress"].is_null() {
            continue;
        }
        let publication = ["available_at", "published_at"]
            .iter()
            .find_map(|key| row[key].as_str().filter(|v| !v.is_empty()))
            .unwrap_or(day);
        if cutoff(publication)? > cutoff(day)? {
            rejected += 1;
            continue;
        }
        let start = close(bars[i])?;
        let mut previous = start;
        let mut log_returns = vec![];
        let mut drawdowns = vec![];
        for bar in &bars[i + 1..=i + 20] {
            let current = close(bar)?;
            log_returns.push((current / previous).ln());
            drawdowns.push((value(bar, "low")? / start - 1.) * 100.);
            previous = current;
        }
        let change = |h| -> Result<f64> { Ok((close(bars[i + h])? / start - 1.) * 100.) };
        let vol = |h| stddev(&log_returns[..h]) * 252f64.sqrt() * 100.;
        let low = |h| drawdowns[..h].iter().copied().fold(f64::INFINITY, f64::min);
        observations.push(MacroOutcome {
            score: value(row, "macro_stress")?,
            interaction: state(row, threshold),
            metrics: [
                change(1)?,
                change(5)?,
                change(20)?,
                vol(5),
                vol(20),
                low(5),
                low(20),
                u8::from(log_returns[..5].iter().any(|x| *x <= 0.98f64.ln())) as f64,
            ],
        });
    }
    let avg = |sample: &[&MacroOutcome], index: usize| {
        average(&sample.iter().map(|o| o.metrics[index]).collect::<Vec<_>>())
    };
    let mut buckets = vec![];
    for (low, high) in [(0, 25), (25, 50), (50, 75), (75, 100)] {
        let upper = if high == 100 { 100.000001 } else { high as f64 };
        let sample = observations
            .iter()
            .filter(|o| ((low as f64)..upper).contains(&o.score))
            .collect::<Vec<_>>();
        let mut result = json!({"bucket":format!("{low}–{high}"),"observations":sample.len()});
        for (i, key) in METRICS.iter().enumerate() {
            result[*key] = json!(avg(&sample, i));
        }
        buckets.push(result);
    }
    let interactions=STATES.iter().map(|state|{
        let sample=observations.iter().filter(|o|o.interaction==*state).collect::<Vec<_>>();
        json!({"state":state,"observations":sample.len(),"next_5d_return":avg(&sample,1),"next_20d_realized_volatility":avg(&sample,4),"tail_event_frequency":avg(&sample,7)})
    }).collect::<Vec<_>>();
    Ok(
        json!({"status":if observations.is_empty(){"UNAVAILABLE"}else{"AVAILABLE"},"observations":observations.len(),"rejected_lookahead_rows":rejected,"buckets":buckets,"yen_carry_interaction_states":interactions,"calibration_status":"DESCRIPTIVE_ONLY_NOT_PREDICTIVE_PROBABILITY","threshold_policy":{"high_threshold":threshold,"optimization":"FIXED_IN_ADVANCE_NOT_FULL_SAMPLE_OPTIMIZED"},"core_question":"Does Macro Stress add tail/vol information conditional on high Mechanical Risk?","conditional_test_status":"REQUIRES_MATCHED_PRODUCTION_MECHANICAL_PIT_HISTORY"}),
    )
}

fn forward_metrics(bars: &[&V], index: usize) -> Result<V> {
    let start = close(bars[index])?;
    let mut out = json!({});
    for horizon in [1, 5, 20] {
        let end = bars.get(index + horizon).map(|b| close(b)).transpose()?;
        out[format!("next_{horizon}d_return")] = json!(end.map(|v| v / start - 1.));
    }
    let future = &bars[index + 1..bars.len().min(index + 21)];
    let mut previous = start;
    let mut returns = vec![];
    let mut lows = vec![];
    let mut ranges = vec![];
    for b in future {
        let current = close(b)?;
        returns.push(current / previous - 1.);
        previous = current;
        let low = value(b, "low")?;
        lows.push(low / start - 1.);
        ranges.push((value(b, "high")? - low) / current);
    }
    out["realized_volatility_20d"] =
        json!((returns.len() > 1).then(|| stddev(&returns) * 252f64.sqrt()));
    out["max_drawdown_20d"] = json!(lows.into_iter().reduce(f64::min));
    out["max_intraday_range_20d"] = json!(ranges.into_iter().reduce(f64::max));
    out["tail_event_20d"] = json!(returns.iter().any(|v| v.abs() >= 0.05));
    for (key, source) in [
        ("mean_volume_20d", "volume"),
        (
            "mean_closing_auction_volume_20d",
            "closing_auction_notional_usd",
        ),
    ] {
        let values = future
            .iter()
            .filter(|row| !row[source].is_null())
            .map(|row| value(row, source))
            .collect::<Result<Vec<_>>>()?;
        out[key] = json!(average(&values));
    }
    Ok(out)
}

fn leverage(req: &V) -> Result<V> {
    let mut observations = vec![];
    let mut markets = BTreeSet::new();
    for underlying in rows(&req["dataset"]["single_stock_etf"]) {
        let key = field(underlying, "underlying_key")?;
        let bars = ordered(&req["bars_by_underlying"][key])?;
        let indices: BTreeMap<_, _> = bars
            .iter()
            .enumerate()
            .map(|(i, b)| (b["date"].as_str().unwrap(), i))
            .collect();
        let capital: Vec<_> = ordered(&underlying["series"])?
            .into_iter()
            .cloned()
            .collect();
        for (i, item) in capital.iter().enumerate() {
            let day = field(item, "date")?;
            let Some(index) = indices.get(day).copied() else {
                continue;
            };
            let history = &capital[..=i];
            let episode = detect_episode(history, key, &req["episode_config"])?;
            let mut states = vec![episode["episode_state"].clone()];
            let baseline = number(&episode["baseline_value"]);
            let overhang = number(&episode["remaining_overhang_usd"]);
            let overhang_rank = percentile(
                overhang,
                history.iter().map(|v| {
                    number(&v["capital_stock_usd"])
                        .zip(baseline)
                        .map(|(n, b)| (n - b).max(0.))
                }),
                1,
            );
            if overhang_rank.is_some_and(|x| x >= 80.) {
                states.push(json!("HIGH_REMAINING_OVERHANG"))
            }
            let pressure_rank = percentile(
                number(&item["minus_2pct_pressure_ratio"]),
                history
                    .iter()
                    .map(|v| number(&v["minus_2pct_pressure_ratio"])),
                1,
            );
            if pressure_rank.is_some_and(|x| x >= 80.) {
                states.push(json!("HIGH_MECHANICAL_PRESSURE"))
            }
            let mut row = forward_metrics(&bars, index)?;
            let state = json!({"underlying_key":key,"as_of":day,"states":states,"normalization_state":item["normalization_state"],"flow_state":item["flow_state"],"flow_regime":item["flow_regime"],"redemption_intensity_5d":item["redemption_intensity"]["5d"],"progress_velocity_5d_pp":item["progress_velocity"]["5d_pp"],"stress_distance_50pct_sigma":item["stress_distance_50pct_sigma"],"cross_strategy_state":item["normalization"]["market_outcome"]["state"],"deleveraging_progress_pct":episode["deleveraging_progress_pct"],"remaining_overhang_usd":overhang,"remaining_overhang_percentile":overhang_rank,"minus_2pct_pressure_percentile":pressure_rank});
            row.as_object_mut()
                .unwrap()
                .extend(state.as_object().unwrap().clone());
            observations.push(row);
            markets.insert(key);
        }
    }
    Ok(
        json!({"schema_version":"single-stock-leverage-backtest/1.0","status":if observations.is_empty(){"UNAVAILABLE"}else{"AVAILABLE"},"observation_count":observations.len(),"calibration_status":if observations.len()>=250 && markets.len()>=5{"SUFFICIENT_FOR_INITIAL_RESEARCH"}else{"RESEARCH_ONLY_UNCALIBRATED"},"observations":observations,"predictive_claim":false,"point_in_time":true,"comparison_dimensions":["high_progress_high_overhang_vs_high_progress_low_overhang","redemption_accelerating_vs_flow_cessation","stress_distance_below_1sigma_vs_above_2sigma","letf_only_vs_cross_strategy_confirmed"],"limitations":["No predictive calibration is claimed until enough point-in-time provider history exists.","Closing-auction validation remains unavailable when the underlying bar provider omits it."]}),
    )
}

pub fn run(root: &Path, req: &V) -> Result<V> {
    match field(req, "operation")? {
        "macro_snapshots" => snapshots(root, req),
        "macro" => macro_scores(req),
        "leverage" => leverage(req),
        _ => Err("Unknown backtest operation".into()),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn bar(day: usize, price: f64) -> V {
        json!({"date":format!("2026-01-{day:02}"),"close":price,"high":price*1.02,"low":price*0.99,"volume":100})
    }

    #[test]
    fn macro_rejects_future_publications_and_incomplete_horizons() {
        let bars = (1..=22).map(|d| bar(d, 100.)).collect::<Vec<_>>();
        let snapshot = json!({"date":"2026-01-01","published_at":"2026-01-02T08:00:00+09:00","macro_stress":100,"yen_fx_stress":50,"yen_duration_stress":50,"yen_volatility_stress":50,"yen_funding_stress":50});
        let req = json!({"operation":"macro","price_bars":bars,"snapshot_rows":[snapshot,{"date":"2026-01-02","available_at":"2026-01-03T00:00:00Z","macro_stress":50},{"date":"2026-01-03","macro_stress":75}]});
        let result = run(Path::new("."), &req).unwrap();
        assert_eq!(result["observations"], 1);
        assert_eq!(result["rejected_lookahead_rows"], 1);
        assert_eq!(result["buckets"][3]["observations"], 1);
        assert_eq!(result["buckets"][3]["rv_20d"], 0.);
        assert_eq!(result["yen_carry_interaction_states"][5]["observations"], 1);
        assert!((result["buckets"][3]["max_drawdown_5d"].as_f64().unwrap() + 1.).abs() < 1e-12);
    }

    #[test]
    fn leverage_joins_only_prior_capital_and_future_bars() {
        let req = json!({"operation":"leverage","dataset":{"single_stock_etf":[{"underlying_key":"TEST","series":[{"date":"2026-01-02","capital_stock_usd":200,"minus_2pct_pressure_ratio":0.5},{"date":"2026-01-01","capital_stock_usd":100,"minus_2pct_pressure_ratio":0.2}]}]},"bars_by_underlying":{"TEST":[bar(2,110.),bar(1,100.)]}});
        let v = run(Path::new("."), &req).unwrap();
        assert_eq!(v["observation_count"], 2);
        let early = &v["observations"][0];
        assert_eq!(early["as_of"], "2026-01-01");
        assert_eq!(early["minus_2pct_pressure_percentile"], 50.);
        assert!((early["next_1d_return"].as_f64().unwrap() - 0.1).abs() < 1e-12);
        assert_eq!(early["tail_event_20d"], true);
        assert!(early["next_5d_return"].is_null());
        assert!(early["realized_volatility_20d"].is_null());
        assert!(early["mean_closing_auction_volume_20d"].is_null());
        assert_eq!(v["observations"][1]["minus_2pct_pressure_percentile"], 75.);
        assert!(v["observations"][1]["max_drawdown_20d"].is_null());
    }

    #[test]
    fn daily_macro_snapshot_uses_supplied_prices_in_chronological_order() {
        let tmp = tempfile::tempdir().unwrap();
        let v=run(tmp.path(),&json!({"operation":"macro_snapshots","price_bars":[bar(2,120.),bar(1,100.)],"series":{}})).unwrap();
        assert_eq!(v[0]["spot"], 100.);
        assert_eq!(v[1]["published_at"], "2026-01-02");
        assert_eq!(v[0]["schema_version"], "macro-pit-snapshot/1.0");
        assert!(v[0]["macro_stress"].is_null());
    }
}
