use super::*;

const RANKS: [&str; 11] = [
    "highest_footprint",
    "highest_remaining_overhang",
    "fastest_deleveraging",
    "strongest_releveraging",
    "largest_5d_redemption",
    "highest_gross_leverage",
    "highest_minus_1pct_pressure",
    "highest_minus_2pct_pressure",
    "highest_minus_3pct_pressure",
    "strongest_redemption_acceleration",
    "nearest_stress_distance",
];

fn scenario(row: &V, shock: f64) -> &V {
    a(&row["scenarios"])
        .iter()
        .find(|x| n(&x["scenario_pct"]) == Some(shock))
        .unwrap_or(&V::Null)
}

fn half(row: &V) -> &V {
    a(&row["mechanical_stress_distances"])
        .iter()
        .find(|x| n(&x["stress_fraction"]) == Some(0.5))
        .map(|x| &x["stress_distance_sigma"])
        .unwrap_or(&V::Null)
}

fn compact(r: &V) -> V {
    let mut out = fields(
        r,
        "underlying_key as_of historical_cost_capital_stock_usd gross_target_exposure_usd exposure_footprint capital_flow_1d_usd capital_flow_5d_usd capital_flow_20d_usd remaining_overhang_percentile flow_acceleration_usd_per_session flow_state flow_regime rebalance_per_1pct_move_usd normalization_state coverage agent_event confidence",
    );
    put(
        &mut out,
        fields(
            &r["episode"],
            "episode_state deleveraging_progress_pct remaining_overhang_usd",
        ),
    );
    let minus = scenario(r, -2.);
    put(
        &mut out,
        json!({
            "progress_velocity_5d_pp": r["progress_velocity"]["5d_pp"],
            "redemption_intensity_5d": r["redemption_intensity"]["5d"],
            "stress_distance_50pct_sigma": half(r),
            "minus_2pct_rebalance_usd": minus["expected_rebalance_usd"],
            "minus_2pct_pressure_ratio": minus["rebalance_pressure_ratio"],
            "minus_2pct_pressure_percentile": minus["historical_percentile"]
        }),
    );
    out
}

fn rank(rows: &[V], i: usize) -> V {
    let mut scored: Vec<_> = rows
        .iter()
        .filter_map(|r| {
            let value = match i {
                0 => &r["exposure_footprint"]["value"],
                1 => &r["episode"]["remaining_overhang_usd"],
                2 => &r["episode"]["deleveraging_progress_pct"],
                3 if r["episode"]["episode_state"] != "RELEVERAGING" => return None,
                3 | 4 => &r["capital_flow_5d_usd"],
                5 => &r["gross_target_exposure_usd"],
                6..=8 => &scenario(r, 5. - i as f64)["rebalance_pressure_ratio"],
                9 => &r["flow_acceleration_usd_per_session"],
                _ => half(r),
            };
            Some((
                n(value).or_else(|| (i == 3).then_some(f64::NEG_INFINITY))?,
                r,
            ))
        })
        .collect();
    scored.sort_by(|a, b| {
        let cmp = a.0.partial_cmp(&b.0).unwrap();
        if matches!(i, 4 | 9 | 10) {
            cmp
        } else {
            cmp.reverse()
        }
    });
    scored
        .into_iter()
        .take(5)
        .map(|(_, r)| compact(r))
        .collect()
}

fn summary(d: &V) -> V {
    let all = a(&d["underlyings"]);
    let single = a(&d["single_stock_etf"]);
    let current = all.iter().filter(|r| r["as_of"] == d["as_of"]);
    let drivers: Vec<_> = single
        .iter()
        .filter(|r| {
            matches!(
                s(&r["episode"]["episode_state"]),
                "DELEVERAGING" | "RELEVERAGING"
            )
        })
        .map(|r| {
            json!({
                "underlying_key": r["underlying_key"],
                "what_changed": r["episode"]["episode_state"],
                "when": r["as_of"],
                "why": "capital-stock direction and split-adjusted creation/redemption",
                "formula": "CapitalStock_anchor + sum(Flow_t)",
                "source": a(&r["funds"]).iter().map(|x|&x["source"]).collect::<Vec<_>>()
            })
        })
        .collect();
    let avg =
        |k: &str| sum(all.iter().filter_map(|r| n(&r["confidence"][k]))) / all.len().max(1) as f64;
    let ranks: V = RANKS
        .iter()
        .enumerate()
        .map(|(i, k)| (k.to_string(), rank(single, i)))
        .collect();
    json!({
        "schema_version": "leverage-summary/1.0",
        "as_of": d["as_of"],
        "status": d["status"],
        "leverage_stock": {
            "historical_cost_capital_stock_usd": total(all.iter().map(|r|n(&r["historical_cost_capital_stock_usd"]))),
            "gross_target_exposure_usd": total(all.iter().map(|r|n(&r["gross_target_exposure_usd"]))),
            "finra_margin_debt": "AVAILABLE_VIA_LEGACY_US_LEVERAGE_ENDPOINT",
            "cftc_gross_exposure": "AVAILABLE_VIA_LEGACY_US_LEVERAGE_ENDPOINT"
        },
        "leverage_flow": {
            "letf_capital_flow_1d_usd": total(current.clone().map(|r|n(&r["capital_flow_1d_usd"]))),
            "missing_is_neutral": false
        },
        "forced_mechanical_flow": {
            "letf_current_rebalance_usd": total(current.map(|r|n(&r["current_day_estimated_rebalance"]["expected_rebalance_usd"]))),
            "observed_forced_liquidation": null,
            "warning": "Mechanical rebalance is not investor redemption or forced liquidation."
        },
        "single_stock_etf": ranks,
        "alert": {
            "level": if !drivers.is_empty(){"warning"}else if single.is_empty(){"unavailable"}else{"normal"},
            "changed": !drivers.is_empty(),
            "drivers": drivers
        },
        "coverage": {
            "underlyings": all.len(),
            "single_stock_underlyings": single.len(),
            "capital_flow": avg("coverage")
        },
        "freshness": {"score":avg("freshness"),"published_at":d["published_at"]},
        "survivorship_bias_risk": d.get("survivorship_bias_risk").unwrap_or(&V::Bool(true))
    })
}

fn health(d: &V) -> V {
    let rows = a(&d["underlyings"]);
    let mut out = json!({"schema_version":"leverage-health/1.0"});
    put(
        &mut out,
        fields(
            d,
            "status as_of published_at provider_type point_in_time ingestion reason",
        ),
    );
    put(
        &mut out,
        json!({
            "provider_diagnostics": d.get("provider_diagnostics").unwrap_or(&json!([])),
            "underlying_count": rows.len(),
            "stale_underlyings": rows.iter().filter(|r|n(&r["confidence"]["freshness"]).is_some_and(|x|x<1.)||r["as_of"]!=d["as_of"]).map(|r|&r["underlying_key"]).collect::<Vec<_>>(),
            "survivorship_bias_risk": d.get("survivorship_bias_risk").unwrap_or(&V::Bool(true))
        }),
    );
    out
}

fn events(d: &V, key: &str) -> V {
    let mut unique = HashMap::new();
    let mut list = Vec::new();
    for e in a(&d["single_stock_etf"])
        .iter()
        .filter(|r| key.is_empty() || r["underlying_key"] == key)
        .flat_map(|r| a(&r["events"]))
    {
        let slot = *unique.entry(s(&e["state_hash"])).or_insert(list.len());
        if slot == list.len() {
            list.push(e)
        } else {
            list[slot] = e
        }
    }
    list.sort_by_key(|e| (s(&e["data_as_of"]), s(&e["underlying"])));
    json!({
        "schema_version": "leverage-events/1.0",
        "status": status(!list.is_empty()),
        "as_of": d["as_of"],
        "data": list,
        "deduplication": "state_hash",
        "no_notification": list.is_empty()
    })
}

pub(super) fn validate(route: &str, q: &Query) -> Result<()> {
    if matches!(route, "single-stock-etf/series" | "state" | "normalization")
        && q.get("underlying").is_none_or(String::is_empty)
    {
        return Err("missing required parameter underlying".into());
    }
    Ok(())
}

/// Project without loading files, replaying history or fetching market data.
pub fn project(path: &str, q: &Query, d: &V) -> Result<Option<V>> {
    let Some(route) = path.strip_prefix(BASE) else {
        return Ok(None);
    };
    validate(route, q)?;
    let key = q
        .get("underlying")
        .map(|x| x.to_uppercase())
        .unwrap_or_default();
    let lookup = || {
        a(&d["single_stock_etf"])
            .iter()
            .find(|r| r["underlying_key"] == key)
            .unwrap_or(&V::Null)
    };
    let info = |row: &V| {
        json!({
            "status": status(!row.is_null()),
            "reason": row.is_null().then(||format!("No point-in-time data for {key}"))
        })
    };
    Ok(Some(match route {
        "agent.json" => AGENT.clone(),
        "agent.md" => json!(include_str!("../assets/agent.md")),
        "openapi.json" => OPENAPI.clone(),
        "health" => health(d),
        "summary" => summary(d),
        "events" => events(d, &key),
        "single-stock-etf" => {
            let mut out = json!({
                "schema_version": "single-stock-etf/1.0",
                "as_of": d["as_of"],
                "methodology": d["methodology"]
            });
            if key.is_empty() {
                put(
                    &mut out,
                    json!({"status":d["status"],"data":a(&d["single_stock_etf"]),"sort_options":RANKS}),
                )
            } else {
                let row = lookup();
                put(&mut out, info(row));
                out["underlying"] = row.clone()
            }
            out
        }
        "single-stock-etf/series" | "normalization" | "state" => {
            let row = lookup();
            let schema = match route {
                "state" => "leverage-state/1.0",
                "normalization" => "leverage-normalization/1.0",
                _ => "single-stock-etf-series/1.0",
            };
            let mut out = json!({"schema_version":schema});
            put(&mut out, info(row));
            put(&mut out, json!({"underlying_key":key,"as_of":row["as_of"]}));
            let t = &row["normalization_transition"];
            put(
                &mut out,
                match route {
                    "state" => {
                        json!({
                            "state": t,
                            "state_timestamp": row["as_of"],
                            "input_snapshot_hash": t["input_snapshot_hash"],
                            "methodology_version": d["methodology"]["methodology_version"]
                        })
                    }
                    "normalization" => {
                        json!({
                            "normalization_state": row["normalization_state"],
                            "evidence_matrix": row["normalization"],
                            "transition": t
                        })
                    }
                    _ => {
                        let since = q.get("since").map(String::as_str).unwrap_or("");
                        if !since.is_empty() {
                            records::date(since)?;
                        }
                        json!({
                            "data": a(&row["series"]).iter().filter(|x|s(&x["date"])>=since).collect::<Vec<_>>(),
                            "point_in_time": d["point_in_time"]
                        })
                    }
                },
            );
            out
        }
        _ => return Ok(None),
    }))
}

/// Single-target projection also consumed by the non-v1 monitor.
pub fn leveraged_etf_view(d: &V, target: &str) -> V {
    if d["status"] != "AVAILABLE" {
        let mut out = d.clone();
        out["target_underlying_key"] = json!(target.to_uppercase());
        return out;
    }
    let key = records::canonical(if target.is_empty() { "SPX" } else { target });
    let rows = a(&d["underlyings"]);
    let Some(r) = rows.iter().find(|r| r["underlying_key"] == key) else {
        return json!({
            "schema_version": d["schema_version"],
            "status": "UNAVAILABLE",
            "reason": format!("No {key} leveraged ETFs are available"),
            "target_underlying_key": key,
            "available_underlyings": rows.iter().map(|x|&x["underlying_key"]).collect::<Vec<_>>(),
            "underlyings": rows,
            "methodology": d["methodology"]
        });
    };
    let mut stock = fields(
        r,
        "historical_cost_capital_stock_usd long_capital_stock_usd inverse_capital_stock_usd gross_capital_stock_usd gross_target_exposure_usd net_directional_exposure_usd capital_stock_percentile gross_exposure_percentile percentile_windows history_sessions",
    );
    put(
        &mut stock,
        json!({
            "total_aum_usd": r["aum_usd"],
            "gross_leveraged_exposure_usd": r["gross_target_exposure_usd"],
            "change_1m_pct": r["capital_stock_change_1m_pct"],
            "change_3m_pct": r["capital_stock_change_3m_pct"],
            "direction": r["capital_stock_direction"]
        }),
    );
    for name in ["capital_stock", "gross_exposure"] {
        for span in ["5y", "10y"] {
            let v = &r["percentile_windows"][name][span]["value"];
            stock[format!("{name}_percentile_{span}")] = v.clone();
            if name == "gross_exposure" {
                stock[format!("percentile_{span}")] = v.clone()
            }
        }
    }
    put(
        &mut stock,
        json!({"percentile_basis":"gross_target_exposure_usd","formula":"sum(AUM_i * abs(L_i))"}),
    );
    let mut out = d.clone();
    out["implementation"] = json!("versioned_per_underlying_core_v2");
    put(
        &mut out,
        fields(
            r,
            "as_of published_at aum_usd historical_cost_capital_stock_usd capital_flow_signal funds episode history_sessions",
        ),
    );
    let mut coverage = json!({});
    for index in ["SPX", "NDX", "SOX"] {
        coverage[format!("{index}-linked")] =
            json!(rows.iter().filter(|x| x["underlying_key"] == index).count())
    }
    for class in ["single-stock", "other"] {
        coverage[class] = json!(
            rows.iter()
                .filter(|x| x["underlying_class"] == class)
                .count()
        )
    }
    let mut current = r["current_day_estimated_rebalance"].clone();
    current["label"] = json!("Observed / Current-Day Estimated Rebalance");
    let mut scenarios = a(&r["scenarios"]).to_vec();
    for x in &mut scenarios {
        x["label"] = json!("Conditional Scenario Rebalance")
    }
    put(
        &mut out,
        json!({
            "target_underlying_key": key,
            "target_underlying_group": if r["underlying_class"]=="index"{format!("{key}-linked")}else{key},
            "group_coverage": coverage,
            "leverage_stock": stock,
            "gross_leveraged_exposure_usd": r["gross_target_exposure_usd"],
            "estimated_net_capital_flow_usd": r["capital_flow_1d_usd"],
            "capital_flow_coverage": r["confidence"]["coverage"],
            "current_day_estimated_rebalance": current,
            "scenarios": scenarios,
            "aum_percentile": r["aum_percentile"],
            "rebalance_pressure_percentile": scenario(r,-1.)["historical_percentile"],
            "liquidity_priority": LIQ.map(|(_,label)|label),
            "limitations": ["AUM change is never treated as investor capital flow.","Current-day rebalance uses the actual return of the same underlying.","Scenario rebalance and liquidity capacity are isolated by underlying_key.","Forced liquidation is unavailable unless a provider reports it explicitly."]
        }),
    );
    out
}
