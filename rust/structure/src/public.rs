use super::*;
use summary::Assembly;
pub(super) fn add(out: &mut Assembly, inputs: &V) {
    if out.market == US {
        for (id, finra) in [("us_margin", true), ("us_cftc_equity_futures", false)] {
            let result = match inputs["errors"][id].as_str() {
                Some(err) => Err(err.into()),
                None => us(a(&inputs[id]), finra),
            };
            match result {
                Ok(c) => out.set(id, c),
                Err(msg) => {
                    out.error(id, &msg);
                    out.fail(id, "provider_error", json!([msg]), None)
                }
            }
        }
        if let Err(msg) = mechanical(out, &inputs["mechanical_snapshot"]) {
            out.error("mechanical_snapshot", &msg)
        }
    } else if let Some(err) = inputs["errors"]["kimpremium"].as_str() {
        out.error("kimpremium", err);
        for id in [
            "kr_margin",
            "kr_leveraged_etfs",
            "kr_stress_events",
            "kr_capacity",
        ] {
            out.fail(id, "provider_error", json!([err]), None)
        }
    } else {
        korea(out, &inputs["kimpremium"])
    }
}

fn us(rows: &[V], finra: bool) -> Result<V> {
    let find = |id: &str| rows.iter().rev().find(|v| v["metric_id"] == id);
    let (id, missing, invalid) = if finra {
        (
            "finra.customer_net_debit_usd",
            "FINRA net debit observation missing",
            "FINRA net debit has no current value",
        )
    } else {
        (
            "cftc.asset_manager_plus_leveraged_net_to_oi",
            "CFTC aggregate observation missing",
            "CFTC aggregate has no current value",
        )
    };
    let obs = find(id).ok_or(missing)?;
    let current = n(&obs["value"]).ok_or(invalid)?;
    let mut history = a(&obs["history"]);
    if finra {
        history = &history[history.len().saturating_sub(120)..]
    }
    let mut values: Vec<_> = history.iter().filter_map(n).collect();
    let prev = history.last().and_then(n);
    let (mut pct, mut z) = math::rank(current, &values);
    if !finra {
        pct = n(&obs["historical_percentile"]).or(pct);
        z = n(&obs["zscore"]).or(z)
    }
    let comp = &obs["components"];
    let mut limits = a(&obs["limitations"]).to_vec();
    let mut c = json!({
        "as_of": obs["as_of"],
        "current_value": current,
        "previous_value": prev,
        "change": prev.map(|p|current-p),
        "percentile": pct,
        "zscore": z,
        "confidence": "medium"
    });
    if finra {
        values.sort_by(f64::total_cmp);
        if let Some(&max) = values.last() {
            let peak = max.max(current);
            let base = values[values.len() / 2];
            if peak > base {
                put(
                    &mut c,
                    json!({
                        "peak": peak,
                        "baseline": base,
                        "deleveraging_progress": ((peak-current)/(peak-base)).clamp(0.,1.)
                    }),
                )
            }
        }
        let credits: Vec<_> = ["cash_free_credit_usd", "margin_free_credit_usd"]
            .iter()
            .filter_map(|k| n(&comp[k]))
            .collect();
        let cap = find("finra.customer_net_debit_to_market_cap");
        put(
            &mut c,
            json!({
                "status": "delayed",
                "methodology_type": "observed_public",
                "frequency": "monthly",
                "unit": "USD",
                "derived_metrics": {
                    "margin_debit": comp["debit_balance_usd"],
                    "cash_account_credit": comp["cash_free_credit_usd"],
                    "margin_account_credit": comp["margin_free_credit_usd"],
                    "total_free_credit": (!credits.is_empty()).then(||credits.iter().sum::<f64>()),
                    "total_free_credit_component_count": credits.len(),
                    "net_debit": current,
                    "net_debit_to_sp500_market_cap": cap.map(|v|&v["value"]),
                    "net_debit_to_market_cap_status": if cap.is_some(){"live"}else{"public_unavailable"},
                    "formula": "margin debit - cash account credit - margin account credit"
                }
            }),
        );
        limits.push(json!("Net debit / S&P 500 market cap remains unavailable unless a date-aligned, consistent market-cap series is supplied."));
    } else {
        put(
            &mut c,
            json!({
                "status": "proxy",
                "methodology_type": "public_futures_positioning_proxy",
                "frequency": default_str(&obs["frequency"],"weekly"),
                "unit": "ratio_of_open_interest",
                "derived_metrics": {
                    "asset_manager_net_to_oi": find("cftc.asset_manager_net_to_oi").map(|v|&v["value"]),
                    "leveraged_funds_net_to_oi": find("cftc.leveraged_funds_net_to_oi").map(|v|&v["value"]),
                    "combined_net_to_oi": current,
                    "contracts": a(&obs["contracts"]),
                    "aggregate_zscore": z,
                    "historical_percentile": pct,
                    "equity_ls_beta_proxy": obs["equity_ls_beta_proxy"],
                    "gross_long_to_oi": comp["gross_long_to_oi"],
                    "gross_short_to_oi": comp["gross_short_to_oi"],
                    "spread_to_oi": comp["spread_to_oi"],
                    "open_interest": comp["open_interest"],
                    "history_observations": history.len()
                },
                "coverage_notes": ["Market-level context; never interpreted as single-stock CFTC positioning."]
            }),
        );
        limits.push(json!("This is not JPM Prime Book leverage."));
    }
    c["limitations"] = json!(limits);
    Ok(c)
}

fn mechanical(out: &mut Assembly, snapshot: &V) -> Result<()> {
    let cta = &snapshot["cta"];
    let etf = &snapshot["leveraged_etf"];
    for item in [snapshot, cta, etf] {
        if !item.is_null() && !item.is_object() {
            let ty = if item.is_string() {
                "str"
            } else if item.is_array() {
                "list"
            } else if item.is_boolean() {
                "bool"
            } else if item.is_f64() {
                "float"
            } else {
                "int"
            };
            return Err(format!("'{ty}' object has no attribute 'get'"));
        }
    }
    let mut shared = json!({"status":"proxy","frequency":"daily","confidence":"medium"});
    if !snapshot["generated_at"].is_null() {
        shared["fetched_at"] = snapshot["generated_at"].clone()
    }
    if !cta["aggregate_signal"].is_null() {
        let pressure = n(&cta["historical_percentile"]).map(|p| p / 100.);
        let mut v = shared.clone();
        put(
            &mut v,
            json!({
                "methodology_type": "public_price_cta_proxy",
                "as_of": snapshot["as_of"],
                "current_value": n(&cta["aggregate_signal"]),
                "percentile": pressure.map(|p|1.-p),
                "unit": "normalized_signal",
                "derived_metrics": {
                    "sell_pressure_score": cta["sell_pressure_score"],
                    "sell_pressure_percentile_ratio": pressure,
                    "direction": cta["direction"],
                    "state": cta["state"],
                    "horizons": cta["horizons"],
                    "history_sessions": cta["history_sessions"],
                    "formula": "weighted 21/63/252-day volatility-normalized time-series momentum"
                },
                "coverage_notes": ["Reused from the validated mechanical-flow last-success snapshot."],
                "limitations": ["Public price proxy; not observed CTA holdings or prime-book notional."]
            }),
        );
        out.set("us_cta", v)
    }
    if etf["status"] == "AVAILABLE" && !etf["aum_usd"].is_null() {
        let provider = default_str(&etf["provider_type"], "unknown");
        let access = match provider {
            "local_csv" | "manual_upload" => "user_supplied",
            "direxion_holdings" | "issuer_http_csv" => "public",
            "licensed_api" => "proprietary",
            _ => "proxy",
        };
        let mut limits = a(&etf["limitations"]).to_vec();
        limits.push(json!(
            "Investor capital flow remains unavailable until a prior observation exists."
        ));
        put(
            &mut shared,
            json!({
                "methodology_type": "leveraged_etf_snapshot_and_estimated_rebalance",
                "as_of": etf["as_of"],
                "current_value": n(&etf["aum_usd"]),
                "percentile": n(&etf["aum_percentile"]).map(|p|p/100.),
                "unit": "USD_AUM",
                "source_name": provider,
                "source_type": access,
                "derived_metrics": {
                    "minus_1pct_rebalance_pressure_percentile": etf["rebalance_pressure_percentile"],
                    "gross_target_exposure_usd": etf["gross_leveraged_exposure_usd"],
                    "capital_flow_1d_usd": etf["estimated_net_capital_flow_usd"],
                    "capital_flow_status": if etf["estimated_net_capital_flow_usd"].is_null(){"UNAVAILABLE_NO_PRIOR_OBSERVATION"}else{"AVAILABLE"},
                    "current_day_estimated_rebalance": etf["current_day_estimated_rebalance"].as_object().cloned().unwrap_or_default(),
                    "funds": a(&etf["funds"]),
                    "history_sessions": etf["history_sessions"],
                    "formula": "reported AUM and leverage; rebalance = L*AUM*(L-1)*underlying return"
                },
                "coverage_notes": [format!("Snapshot source: {provider}. Rebalancing is modelled.")],
                "limitations": limits
            }),
        );
        out.set("us_leveraged_etfs", shared)
    }
    Ok(())
}

fn categories(universe: &[V]) -> V {
    let mut groups = V::Object(Default::default());
    for item in universe {
        let name = s(&item["name"]);
        let group = if name.contains("单一种目") || name.contains("단일종목") {
            "single_stock"
        } else if name.contains("半导体") || name.contains("반도체") {
            "semiconductor"
        } else {
            "broad_or_sector"
        };
        let bucket = &mut groups[group];
        bucket["funds"] = json!(bucket["funds"].as_u64().unwrap_or(0) + 1);
        for (field, key) in [("aum", "aum"), ("flow_5d", "f5"), ("flow_20d", "f20")] {
            let val = n(&item[key]);
            if let Some(x) = val {
                bucket[field] = json!(n(&bucket[field]).unwrap_or(0.) + x)
            } else if bucket.get(field).is_none() {
                bucket[field] = V::Null
            }
            for (prefix, increment) in [("observed", val.is_some()), ("missing", val.is_none())] {
                let key = format!("{prefix}_{field}_funds");
                bucket[&key] = json!(bucket[&key].as_u64().unwrap_or(0) + u64::from(increment));
            }
        }
    }
    groups
}

fn liquidation(series: &V) -> V {
    let dates = a(&series["d"]);
    let liq = a(&series["liq"]);
    let (mut events, mut anomalies) = (vec![], vec![]);
    for (i, (day, amount)) in dates.iter().zip(liq).enumerate() {
        let date = sources::clean_date(day);
        let amount = n(amount);
        if let Some(ratio) = n(&series["liqR"][i]).filter(|&x| x >= 10.) {
            events.push(json!({"as_of":date,"forced_liquidation":amount,"ratio_percent":ratio}))
        }
        let prior: Vec<_> = liq[i.saturating_sub(5)..i].iter().filter_map(n).collect();
        if prior.len() >= 3 {
            let avg = math::mean(&prior);
            if let Some(amt) = amount.filter(|&v| avg != 0. && v >= 2. * avg) {
                anomalies.push(json!({"as_of":date,"forced_liquidation":amt,"prior_5d_mean":avg,"multiple":amt/avg}));
            }
        }
    }
    let recent: Vec<_> = liq.iter().rev().filter_map(n).take(5).collect();
    let last = |key: &str| a(&series[key]).last().and_then(n);
    json!({
        "daily_forced_liquidation": last("liq"),
        "five_day_average": (!recent.is_empty()).then(||math::mean(&recent)),
        "unpaid_balance_trillion_krw": last("misu"),
        "forced_liquidation_to_unpaid": last("liqR").map(|v|v/100.),
        "historical_events": events,
        "large_daily_anomalies": anomalies
    })
}

fn korea(out: &mut Assembly, p: &V) {
    let raw = &p["series"];
    let etf = &p["etf"];
    let dates = a(&raw["d"]);
    let universe = a(&etf["universe"]);
    let etf_days = a(&etf["d"]);
    let health = s(&p["data_health"]["status"]);
    let notes = match health {
        "stale" => vec!["Publisher health endpoint reports stale data."],
        "error" => vec!["Publisher health endpoint unavailable; values are retained as delayed."],
        _ => vec![],
    };
    let component = |key: &str, data: bool| {
        let c = &p["component_status"][key];
        let status = if c.is_object() {
            s(&c["status"])
        } else if data {
            "live"
        } else {
            "error"
        };
        match status {
            "stale" => "stale",
            "delayed" => "delayed",
            "live" => match health {
                "stale" => "stale",
                "error" => "delayed",
                _ => "live",
            },
            _ => "error",
        }
    };
    let last = |key: &str| a(&raw[key]).last().and_then(n);
    let ratio = |key: &str| last(key).map(|x| x / 100.);
    for (id, field, unit) in [
        ("kr_margin", "r2", "ratio"),
        ("kr_leveraged_etfs", "aum", "trillion_KRW"),
        ("kr_stress_events", "liq", "hundred_million_KRW"),
        ("kr_capacity", "dep", "trillion_KRW"),
    ] {
        let is_etf = field == "aum";
        let mut status = if is_etf {
            let first = component("etf_current", !universe.is_empty());
            if first == "error" {
                component("etf_history", !etf_days.is_empty())
            } else {
                first
            }
        } else {
            component("margin_series", !dates.is_empty())
        };
        let names: &[&str] = if is_etf {
            &["etf_current", "etf_history"]
        } else {
            &["margin_series"]
        };
        let mut limits: Vec<_> = names
            .iter()
            .map(|key| s(&p["component_status"][key]["error"]))
            .filter(|v| !v.is_empty())
            .take(1)
            .collect();
        let current = if is_etf {
            n(&etf["kpi"]["aum"])
        } else {
            last(field)
        };
        if current.is_none() && status != "error" {
            status = "error";
            limits.push("Publisher returned no current value for the latest date.")
        }
        let current = current.filter(|_| status != "error");
        let prior = if is_etf || current.is_none() {
            None
        } else {
            a(&raw[field]).iter().rev().nth(1).and_then(n)
        };
        let scale = if field == "r2" { 100. } else { 1. };
        let date = if is_etf {
            sources::clean_date(&etf["asof"])
                .or_else(|| etf_days.last().and_then(sources::clean_date))
        } else {
            dates.last().and_then(sources::clean_date)
        };
        let metrics = match field {
            "r2" => {
                limits.push("KimPremium is a secondary publisher; field-level native dates are not exposed by the publisher.");
                json!({
                    "margin_balance_trillion_krw": last("fin"),
                    "investor_deposits_trillion_krw": last("dep"),
                    "r2": ratio("r2"),
                    "margin_to_market_cap": ratio("r1"),
                    "kospi_margin": last("finKospi"),
                    "kosdaq_margin": last("finKosdaq"),
                    "formula": "margin balance / investor deposits"
                })
            }
            "aum" => {
                limits.extend(["Current-universe survivorship bias makes the flow adjustment a lower-bound estimate.","Full-universe historical AUM is not exposed; peak/baseline/progress remain unavailable."]);
                json!({
                    "universe": universe,
                    "categories": categories(universe),
                    "daily_flow_series": etf["flow"],
                    "cumulative_flow_series": etf["cumFlow"],
                    "aum": n(&etf["kpi"]["aum"]),
                    "overseas_aum_history": etf["osHist"].as_object().cloned().unwrap_or_default(),
                    "historical_peak": null,
                    "baseline": null,
                    "deleveraging_progress": null,
                    "historical_aum_status": "unavailable_for_full_universe"
                })
            }
            "liq" => {
                limits.push("10% event threshold is Korea-specific.");
                liquidation(raw)
            }
            _ => {
                limits.push("Market-cap/GDP is a separate valuation/capacity confirmation, not a leverage score.");
                json!({
                    "investor_deposits": last("dep"),
                    "broker_credit_supply": last("loan"),
                    "credit_supply_to_broker_equity": ratio("util"),
                    "market_cap_to_nominal_gdp": ratio("mg"),
                    "leverage_to_market_cap": ratio("r1")
                })
            }
        };
        out.set(id,json!({
            "status": status,
            "methodology_type": if is_etf{"secondary_publisher_observed_and_estimated"}else{"secondary_publisher_observed"},
            "frequency": "daily",
            "as_of": date,
            "current_value": current.map(|v|v/scale),
            "previous_value": prior.map(|v|v/scale),
            "change": current.zip(prior).map(|(c,p)|(c-p)/scale),
            "percentile": if field=="r2"&&current.is_some(){ratio("p10")}else{None},
            "unit": unit,
            "confidence": "medium",
            "coverage_notes": notes,
            "limitations": limits,
            "derived_metrics": metrics
        }))
    }
}
