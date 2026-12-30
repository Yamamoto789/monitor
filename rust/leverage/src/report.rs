//! Build each underlying from the same PIT history used by API projections.
use super::*;
use records::{date, iso, timestamp};
use replay::{change, count, percentile, rank};
use session::{Session, beta, observed};
const MOVES: [f64; 7] = [-0.03, -0.02, -0.01, 0., 0.01, 0.02, 0.03];
fn window(rows: &[V], field: &str, years: i64, min: usize) -> V {
    let end = date(s(&rows.last().unwrap()["date"])).unwrap();
    let start =
        |years| (end - chrono::Duration::days(if years == 5 { 1826 } else { 3652 })).to_string();
    let from = start(years);
    let first = s(&rows[0]["date"]);
    let reaches = years == 5 || first < start(5).as_str();
    let sample = &rows[rows.partition_point(|r| s(&r["date"]) < from.as_str())..];
    let value = if reaches {
        rank(sample, field, min)
    } else {
        None
    };
    json!({
        "value": value,
        "window_years": years,
        "sessions": sample.len(),
        "window_start": first.max(&from),
        "full_window": first<=from.as_str(),
        "reason": value.is_none().then(||if reaches{format!("Fewer than {min} sessions are available")}else{"History does not extend beyond 5 years".to_owned()})
    })
}

fn copy(r: &V, fields: &str) -> V {
    a(&REPORT[fields])
        .iter()
        .map(|k| (s(k).to_owned(), r[s(k)].clone()))
        .collect()
}

fn fund(row: &V, actual: Num, moves: &[f64]) -> V {
    let mut out = copy(row, "fund_fields");
    let b = beta(row);
    let trades: V = moves
        .iter()
        .map(|mv| (format!("{:+}%", mv * 100.), json!(b * mv)))
        .collect();
    put(
        &mut out,
        json!({"current_rebalance_usd":actual.map(|x|b*x),"scenario_rebalance":trades}),
    );
    out
}

fn confidence(last: &Session, current: &V) -> V {
    let rows = &last.rows;
    let ratio = f(&last.coverage["coverage_ratio"]);
    let flow = rows
        .iter()
        .filter(|r| !r["estimated_net_capital_flow_usd"].is_null())
        .count() as f64
        / rows.len() as f64;
    let fresh = rows.iter().filter(|r| !truth(&r["stale"])).count() as f64 / rows.len() as f64;
    let source = f(&current["source_quality_score"]);
    json!({
        "coverage": flow*ratio,
        "flow_coverage": flow,
        "product_coverage": ratio,
        "freshness": fresh,
        "source_quality": source,
        "confidence": flow*ratio*fresh*source,
        "model_calibration": "HEURISTIC_UNCALIBRATED"
    })
}

fn metric(v: &V, reason: &str) -> V {
    json!({"status":status(!v.is_null()),"reason":v.is_null().then_some(reason)})
}

fn availability(r: &V, last: &Session, reb: &V, stress: &V, anchored: bool) -> V {
    json!({
        "historical_cost_capital_stock": {
            "status": "AVAILABLE",
            "reason": if anchored{"provider capital-stock anchor plus split-adjusted capital flows"}else{"FIRST_OBSERVED_AUM_PROXY plus subsequent split-adjusted capital flows; first AUM includes price effects"}
        },
        "capital_flow_1d": metric(&r["capital_flow_1d_usd"],"No split-adjusted share-change or issuer creation/redemption observation"),
        "capital_flow_5d": metric(&r["capital_flow_5d_usd"],"Fewer than 5 sessions with capital-flow observations"),
        "capital_flow_20d": metric(&r["capital_flow_20d_usd"],"Fewer than 20 sessions with capital-flow observations"),
        "deleveraging_progress": metric(&r["episode"]["deleveraging_progress_pct"],s(&r["episode"]["baseline_status"])),
        "capital_footprint": fields(&last.capital,"status reason"),
        "exposure_footprint": fields(&last.exposure,"status reason"),
        "progress_velocity_5d": metric(&r["progress_velocity"]["5d_pp"],"Both PIT-valid progress endpoints are required"),
        "sigma_scenarios": metric(pick(&last.volatility,"sigma_daily"),"20-session daily volatility is unavailable"),
        "mechanical_stress_distance": fields(stress,"status reason"),
        "current_rebalance": metric(&reb["underlying_return"],"Current same-underlying return is unavailable"),
        "rebalance_pressure": metric(&reb["rebalance_pressure_ratio"],"Same-underlying liquidity capacity or current return is unavailable")
    })
}

fn current_pressure(series: &[V], reb: &mut V, min: usize) {
    let signed = |x: &V, k: &str| -> Num {
        let ratio = n(&x["rebalance_pressure_ratio"])?;
        Some(if n(&x[k])? < 0. { -ratio } else { ratio })
    };
    let cur = signed(reb, "expected_rebalance_usd");
    let sample: Vec<_> = series[..series.len() - 1]
        .iter()
        .filter_map(|x| signed(x, "rebalance_usd"))
        .chain(cur)
        .collect();
    let pct = percentile(cur.map(f64::abs), sample.iter().map(|x| Some(x.abs())), min);
    let sell = |x: f64| (-x).max(0.);
    let sell_pct = percentile(cur.map(sell), sample.iter().map(|x| Some(sell(*x))), min)
        .map(|x| if cur >= Some(0.) { 0. } else { x });
    put(
        reb,
        json!({
            "status": status(!reb["underlying_return"].is_null()),
            "historical_percentile": pct,
            "historical_percentile_basis": "ABS_PRESSURE_RATIO",
            "sell_pressure_percentile": sell_pct,
            "historical_percentile_observations": sample.len(),
            "historical_percentile_reason": pct.is_none().then(||if cur.is_none(){"Current return or same-underlying liquidity is unavailable".to_owned()}else{format!("Fewer than {min} sessions have an observed return and liquidity")})
        }),
    );
}

fn scenarios(sessions: &[Session], moves: &[f64], min: usize) -> V {
    let last = sessions.last().unwrap();
    moves.iter().map(|mv|{
        let mut out=last.rebalance(Some(*mv));let ratio=n(&out["rebalance_pressure_ratio"]);
        let history=sessions.iter().map(|session|n(&session.liquidity["selected_capacity_usd"]).map(|cap|session.trade(*mv).abs()/cap));
        put(&mut out,json!({"scenario_pct":mv*100.,"historical_percentile":percentile(ratio,history,min)}));out
    }).collect()
}

fn sigma_scenarios(last: &Session) -> V {
    [-2., -1.5, -1., -0.5, 0.5, 1., 1.5, 2.]
        .into_iter()
        .map(|multiple| {
            let mv = n(&last.volatility["sigma_daily"]).map(|v| v * multiple);
            let mut out = last.rebalance(mv);
            put(
                &mut out,
                json!({
                    "sigma_multiple": multiple,
                    "scenario_return": mv,
                    "scenario_pct": mv.map(|v|v*100.),
                    "status": status(mv.is_some()),
                    "volatility": last.volatility
                }),
            );
            out
        })
        .collect()
}

fn underlying(
    key: &str,
    sessions: Vec<Session>,
    mut rows: Vec<V>,
    actual: Num,
    p: &V,
    cross: &V,
    moves: &[f64],
) -> V {
    let min = count(p, "percentile_minimum_history");
    let footprint_min = count(p, "footprint_minimum_history");
    replay::replay(key, &mut rows, p, cross);
    let last = sessions.last().unwrap();
    let r = rows.last().unwrap();
    let actual = actual.or_else(|| observed(&last.rows));
    let mut reb = last.rebalance(actual);
    current_pressure(&rows, &mut reb, min);
    let b = f(&r["mechanical_beta_usd"]);
    let stress = [0.25, 0.5, 1.].map(|fraction| {
        let mut out = session::stress(
            b,
            n(&r["liquidity_capacity_usd"]),
            fraction,
            n(&r["sigma_daily"]),
        );
        put(
            &mut out,
            json!({
                "liquidity_denominator": last.liquidity["denominator_type"],
                "liquidity_as_of": last.liquidity["denominator_observation_date"],
                "volatility_as_of": last.volatility["as_of"]
            }),
        );
        out
    });
    let anchored = last
        .rows
        .iter()
        .all(|r| r["capital_stock_anchor_method"] == "PROVIDER_REPORTED_CAPITAL_STOCK");
    let over = n(&r["episode"]["baseline_value"]).and_then(|base| {
        percentile(
            n(&r["episode"]["remaining_overhang_usd"]),
            rows.iter()
                .map(|x| Some((f(&x["capital_stock_usd"]) - base).max(0.))),
            1,
        )
    });
    let aum = change(&rows, "aum_usd", 20, true);
    let exposure = change(&rows, "gross_target_exposure_usd", 20, true);
    let shrinking = [aum, exposure, n(&r["mechanical_beta_change_20d_pct"])]
        .into_iter()
        .all(|v| v.is_some_and(|x| x < 0.))
        && n(&r["redemption_intensity_5d_percentile"])
            .is_some_and(|v| v <= f(&p["flow_normal_percentile"]));
    let flow = n(&r["capital_flow_5d_usd"]);
    let signal = percentile(
        flow.map(f64::abs),
        rows.iter()
            .map(|x| n(&x["capital_flow_5d_usd"]).map(f64::abs)),
        min.saturating_sub(4).max(1),
    )
    .map(|x| match flow.unwrap() {
        v if v > 0. => x,
        v if v < 0. => -x,
        _ => 0.,
    });
    let mut out = copy(r, "session_fields");
    put(
        &mut out,
        json!({
            "underlying_key": key,
            "underlying_class": last.rows[0]["underlying_class"],
            "as_of": r["date"],
            "published_at": last.rows.iter().map(|x|s(&x["published_at"])).max(),
            "historical_cost_capital_stock_usd": r["capital_stock_usd"]
        }),
    );
    put(
        &mut out,
        REPORT[if anchored { "reported" } else { "proxy" }].clone(),
    );
    out["anchor_date"] = rows[0]["date"].clone();
    out["gross_capital_stock_usd"] =
        json!(f(&r["long_capital_stock_usd"]) + f(&r["inverse_capital_stock_usd"]));
    for (k, v) in [
        ("capital_footprint", &last.capital),
        ("exposure_footprint", &last.exposure),
    ] {
        let mut report = v.clone();
        put(
            &mut report,
            json!({
                "historical_percentile": rank(&rows,k,footprint_min),
                "change_1m": change(&rows,k,21,false),
                "change_3m": change(&rows,k,63,false)
            }),
        );
        out[k] = report;
    }
    let mut windows = json!({});
    for (name, field) in [
        ("aum", "aum_usd"),
        ("capital_stock", "capital_stock_usd"),
        ("gross_exposure", "gross_target_exposure_usd"),
    ] {
        out[format!("{name}_percentile")] = json!(rank(&rows, field, min));
        if name != "aum" {
            windows[name] = json!({"5y":window(&rows,field,5,min),"10y":window(&rows,field,10,min)})
        }
    }
    put(
        &mut out,
        json!({
            "percentile_windows": windows,
            "capital_stock_change_1m_pct": change(&rows,"capital_stock_usd",21,true),
            "capital_stock_change_3m_pct": change(&rows,"capital_stock_usd",63,true),
            "capital_stock_direction": replay::direction(&rows),
            "capital_flow_signal": signal,
            "rebalance_per_1pct_move_usd": b*0.01,
            "aum_change_20d_pct": aum,
            "gross_target_exposure_change_20d_pct": exposure,
            "balance_sheet_shrinkage_state": if shrinking{"SELF_CORRECTING_BALANCE_SHEET_SHRINKAGE"}else{"NOT_CONFIRMED"},
            "current_day_estimated_rebalance": reb,
            "scenarios": scenarios(&sessions,moves,min),
            "sigma_scenarios": sigma_scenarios(last),
            "volatility": last.volatility,
            "mechanical_stress_distances": stress,
            "liquidity": last.liquidity,
            "cross_strategy_transmission": if truth(cross){cross}else{&REPORT["unknown"]},
            "events": rows.iter().filter_map(|x|x["agent_event"].as_object()).collect::<Vec<_>>(),
            "coverage": last.coverage,
            "funds": last.rows.iter().map(|x|fund(x,actual,moves)).collect::<Vec<_>>(),
            "series": null,
            "history_sessions": rows.len(),
            "remaining_overhang_percentile": over,
            "confidence": confidence(last,r),
            "survivorship_bias_risk": last.rows.iter().any(|x|truth(&x["survivorship_bias_risk"])),
            "metric_availability": availability(r,last,&reb,&stress[1],anchored)
        }),
    );
    out["series"] = V::Array(rows);
    out
}

fn unavailable(reason: &str) -> V {
    json!({
        "schema_version": "leverage-api/1.0",
        "status": "UNAVAILABLE",
        "as_of": null,
        "underlyings": [],
        "methodology": AGENT["methodology"],
        "survivorship_bias_risk": true,
        "reason": reason
    })
}

/// Options use the same names as single_stock_leverage.calculate_dataset.
/// The root supplies the holiday calendar and default universe only.
pub fn calculate_dataset(root: &Path, rows: &[V], options: &V) -> Result<V> {
    if rows.is_empty() {
        return Ok(unavailable("No leveraged-ETF observations are configured"));
    }
    let cutoff = match options["as_of"].as_str() {
        Some(x) => timestamp(x)?,
        None => chrono::Utc::now().fixed_offset(),
    };
    let holidays = history::config(root, "config/market_holidays.json")?;
    let snapshots = records::snapshots(rows, cutoff, &holidays)?;
    if snapshots.is_empty() {
        return Ok(unavailable(
            "No point-in-time eligible leveraged-ETF observations",
        ));
    }
    let mut returns = HashMap::new();
    if let Some(obj) = options["underlying_returns"].as_object() {
        for (k, v) in obj {
            if let Some(x) = n(v) {
                returns.insert(records::canonical(k), x);
            }
        }
    }
    let registry = history::config(root, "config/leveraged_etf_universe.json").unwrap_or_default();
    let products = options["known_products"]
        .as_array()
        .map(Vec::as_slice)
        .unwrap_or_else(|| a(&registry["products"]));
    let p = replay::parameters(&options["episode_config"])?;
    let moves = if options["scenarios"].is_null() {
        MOVES.to_vec()
    } else {
        a(&options["scenarios"])
            .iter()
            .map(|x| n(x).ok_or("invalid scenario".to_owned()))
            .collect::<Result<Vec<_>>>()?
    };
    let mut all = vec![];
    for (key, daily) in snapshots {
        let (sessions, series) = daily
            .into_iter()
            .map(|(day, rows)| Session::build(&key, &day, rows, products))
            .unzip();
        let cross = &options["cross_strategy"][&key];
        let empty = json!({});
        all.push(underlying(
            &key,
            sessions,
            series,
            returns.get(&key).copied(),
            &p,
            if truth(cross) { cross } else { &empty },
            &moves,
        ))
    }
    let mut out = json!({
        "schema_version": "leverage-api/1.0",
        "status": "AVAILABLE",
        "as_of": all.iter().map(|r|s(&r["as_of"])).max(),
        "published_at": all.iter().map(|r|s(&r["published_at"])).max(),
        "underlyings": null,
        "single_stock_etf": null,
        "index_letf": null,
        "methodology": AGENT["methodology"],
        "survivorship_bias_risk": all.iter().any(|x|truth(&x["survivorship_bias_risk"])),
        "point_in_time": {
            "availability_cutoff": iso(cutoff),
            "requested_as_of": options["as_of"],
            "uses_available_at": true,
            "uses_versioned_universe": true,
            "future_funds_excluded": true,
            "historical_states_use_only_available_inputs": true,
            "methodology_version": VERSION
        }
    });
    for (k, class) in [
        ("single_stock_etf", "single-stock"),
        ("index_letf", "index"),
    ] {
        out[k] = all
            .iter()
            .filter(|r| r["underlying_class"] == class)
            .cloned()
            .collect()
    }
    out["underlyings"] = V::Array(all);
    Ok(out)
}

/// Run the native model on an acquired history, including a provider-supplied one.
pub fn dataset_from_history(root: &Path, h: &V) -> Result<V> {
    let params = history::config(root, "config/leverage_episode_params.json")?;
    let mut result = calculate_dataset(
        root,
        a(&h["rows"]),
        &json!({
            "as_of": h["as_of"],
            "underlying_returns": h["underlying_returns"],
            "episode_config": params
        }),
    )?;
    if result["status"] != "AVAILABLE" {
        if truth(&h["reason"]) {
            result["reason"] = h["reason"].clone()
        }
        result["providers"] = json!([
            "issuer_data",
            "licensed_api",
            "reliable_api",
            "local_csv",
            "manual_upload"
        ]);
    } else {
        result["point_in_time"]["requested_as_of"] = h["requested_as_of"].clone()
    }
    put(
        &mut result,
        fields(h, "provider_type provider_diagnostics ingestion"),
    );
    if !h["market_context_diagnostics"].is_null() {
        for k in [
            "underlying_return_diagnostics",
            "underlying_market_context_diagnostics",
        ] {
            result[k] = h["market_context_diagnostics"].clone()
        }
    }
    Ok(result)
}

/// Same provider envelope used when the caller passes rows directly.
pub fn dataset_from_rows(root: &Path, rows: &[V], as_of: Option<&str>, returns: &V) -> Result<V> {
    let params = history::config(root, "config/leverage_episode_params.json")?;
    let mut out = calculate_dataset(
        root,
        rows,
        &json!({
            "as_of":as_of, "underlying_returns":returns, "episode_config":params
        }),
    )?;
    put(
        &mut out,
        json!({
            "provider_type":"in_memory",
            "provider_diagnostics":[{
                "provider_type":"in_memory", "enabled":true, "configured":true,
                "status":"AVAILABLE", "reason":null
            }],
            "ingestion":{"mode":"IN_MEMORY","api_created_observation":false}
        }),
    );
    Ok(out)
}
