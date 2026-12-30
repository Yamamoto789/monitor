//! Yen carry model. FX volatility is diagnostic and never a fifth composite input.
use crate::{
    core::*,
    duration::{duration, portfolio_mode},
    history::session_reference,
};
use chrono::NaiveDate;
use serde_json::{Value as V, json};
use std::collections::BTreeSet;

fn persistence(history: &[f64], p: &V, rule: impl Fn(f64) -> bool) -> f64 {
    let a = tail(history, n(&p["persistence_window"]));
    100. * a.iter().filter(|&&v| rule(v)).count() as f64 / a.len() as f64
}
fn stat_score(history: &[f64], p: &V) -> V {
    let a = tail(history, n(&p["history_limit"]));
    let x = *a.last().unwrap();
    let persistence = persistence(history, p, |v| v > 0.);
    let (rank, z) = (rank(x, a), z(x, a));
    let points =
        (f(&p["z_score_midpoint"]) + z * f(&p["z_score_points_per_sigma"])).clamp(0., 100.);
    let w = pick(&p["appreciation_score_weights"], &p["score_weights"]);
    let raw =
        f(&w["percentile"]) * rank + f(&w["z_score"]) * points + f(&w["persistence"]) * persistence;
    let multiplier = if x > 0. {
        1.
    } else {
        f(pick(
            &p["non_stress_direction_multiplier"],
            &p["non_compression_multiplier"],
        ))
    };
    json!({
        "value": x,
        "historical_percentile": rank,
        "z_score": z,
        "direction": direction(Some(x)),
        "persistence": persistence,
        "score": (raw*multiplier).clamp(0.,100.),
        "direction_multiplier": multiplier,
        "history_observations": a.len()
    })
}
fn fx(r: &[V], c: &V) -> Result<V, String> {
    let p = &c["fx"];
    let a = values(r);
    let mut m = json!({"usd_jpy": a.last()});
    let mut scores = json!({});
    for h in list(&p["horizons"]).iter().map(n) {
        if pct(&a, h).is_none() {
            continue;
        }
        let history = a
            .iter()
            .skip(h)
            .zip(&a)
            .filter(|&(_, &base)| base != 0.)
            .map(|(v, base)| -(v / base - 1.))
            .collect::<Vec<_>>();
        let item = stat_score(&history, p);
        scores[h.to_string()] = item["score"].clone();
        m[format!("jpy_appreciation_{h}d")] = item;
    }
    let mut vol_score = None;
    let vols = rv(&a, n(&p["rv_window"]), f(&p["annualization_sessions"]))?;
    if let Some(&x) = vols.last() {
        let sample = tail(&vols, n(&p["history_limit"]));
        let mut sorted = sample.to_vec();
        sorted.sort_by(f64::total_cmp);
        let mid = sorted.len() / 2;
        let baseline = if sorted.len().is_multiple_of(2) {
            (sorted[mid - 1] + sorted[mid]) / 2.
        } else {
            sorted[mid]
        };
        let persist = persistence(&vols, p, |v| v >= baseline);
        let rank = rank(x, sample);
        let w = &p["rv_score_weights"];
        vol_score = Some(rank * f(&w["percentile"]) + persist * f(&w["persistence"]));
        m["usd_jpy_rv20"] = json!({
            "value": x,
            "historical_percentile": rank,
            "z_score": z(x,sample),
            "direction": direction(change(&vols,1).or(Some(0.))),
            "persistence": persist,
            "score": vol_score,
            "history_observations": sample.len()
        });
    }
    let (app, horizons) = weighted(&scores, &p["horizon_weights"]);
    let (score, weighting) = weighted(
        &json!({"appreciation": app, "volatility": vol_score}),
        &p["fx_score_weights"],
    );
    let complete = (fields(&scores).count() + usize::from(vol_score.is_some())) as f64
        / (list(&p["horizons"]).len() + 1) as f64;
    let q = quality(&[last(r)], &["DEXJPUS"], &c["quality"]);
    let body = json!({
        "id": "fx",
        "name": "JPY FX Carry Stress",
        "status": status(complete==1.,score.is_some()),
        "score": score,
        "level": level(score),
        "direction": m["jpy_appreciation_5d"]["direction"].as_str().unwrap_or(NA),
        "metrics": m,
        "component_completeness": complete,
        "data_freshness": f(&q["freshness"]["score"])/100.,
        "source_quality": f(&q["source_quality_score"])/100.,
        "weighting": weighting,
        "horizon_weighting": horizons,
        "observation": last(r),
        "methodology": extend(method("fx"),json!({"parameters":p})),
        "limitations": ["JPY appreciation alone is not classified as a full carry unwind."]
    });
    Ok(extend(q, body))
}
fn shock(id: &str, a: &[f64], p: &V, observations: V) -> V {
    let mut m = json!({});
    let mut scores = json!({});
    let spread = id == "differential";
    let prefix = if spread { "spread_change" } else { "delta" };
    for h in list(&p["horizons"]).iter().map(n) {
        let changes = differences(a, h, if spread { -1. } else { 1. });
        if changes.len() < n(&p["minimum_history_observations"]) || changes.is_empty() {
            continue;
        }
        let mut item = stat_score(&changes, p);
        if spread {
            let pressure = value(&item);
            item["value"] = json!(-pressure);
            item["pressure_value"] = json!(pressure);
            item["direction"] = json!(if pressure > 0. {
                "COMPRESSING"
            } else if pressure < 0. {
                "WIDENING"
            } else {
                "STABLE"
            });
        }
        scores[h.to_string()] = item["score"].clone();
        m[format!("{prefix}_{h}d_pct")] = item;
    }
    let (score, weights) = weighted(&scores, &p["horizon_weights"]);
    let d = &pick(
        &m[format!("{prefix}_5d_pct")],
        &m[format!("{prefix}_1d_pct")],
    )["direction"];
    let mut result = json!({
        "id": id,
        "score": score,
        "level": level(score),
        "direction": d.as_str().unwrap_or(NA),
        "metrics": m,
        "weighting": weights,
        "history_status": if score.is_some(){"SUFFICIENT"}else{"INSUFFICIENT_HISTORY"}
    });
    result[if spread {
        "observations"
    } else {
        "observation"
    }] = observations;
    result
}
fn funding(data: &Series, c: &V) -> V {
    let p = &c["funding"];
    let keys = ["DGS2", "JP2Y", "TONAR", "BOJ_POLICY"];
    let [us, jp, tonar, policy] = keys.map(|k| rows(data, k));
    let obs = [last(us), last(jp), last(tonar), last(policy)];
    let pairs = paired(us, jp);
    let spread = pairs
        .iter()
        .map(|(l, r)| value(l) - value(r))
        .collect::<Vec<_>>();
    let diff = shock("differential", &spread, p, json!(&obs[..2]));
    let rate = shock("tonar", &values(tonar), p, json!(last(tonar)));
    let short = shock("boj_policy", &values(policy), p, json!(last(policy)));
    let inputs = json!({
        "differential": diff["score"],
        "tonar": rate["score"],
        "jp_short_rate": short["score"]
    });
    let (score, weighting) = weighted(&inputs, &p["input_weights"]);
    let complete = fields(&inputs).filter(|(_, v)| v.is_number()).count() as f64 / 3.;
    let status = status(complete == 1., score.is_some());
    let d = average(
        [
            num(&diff["metrics"]["spread_change_5d_pct"]["pressure_value"]),
            num(&rate["metrics"]["delta_5d_pct"]["value"]),
            num(&short["metrics"]["delta_5d_pct"]["value"]),
        ]
        .into_iter()
        .flatten(),
    );
    let mut q = quality(&obs, &keys, &c["quality"]);
    let mut missing = list(&q["missing_inputs"])
        .iter()
        .map(|x| s(x).to_owned())
        .collect::<BTreeSet<_>>();
    for x in [&diff, &rate, &short] {
        if x["score"].is_null() {
            missing.insert(format!("{}:INSUFFICIENT_HISTORY", s(&x["id"])));
        }
    }
    q["missing_inputs"] = json!(missing);
    let m = extend(
        json!({
            "us_jp_2y_spread_pct": spread.last(),
            "spread_observation_date": pairs.last().map(|(r,_)|day(r)),
            "short_end_context": {
                "tonar": num(&last(tonar)["value"]),
                "boj_policy_context_proxy": num(&last(policy)["value"])
            }
        }),
        diff["metrics"].clone(),
    );
    let body = json!({
        "availability": status,
        "completeness": complete*100.,
        "id": "funding",
        "name": "JPY Funding Stress",
        "status": status,
        "score": score,
        "level": level(score),
        "direction": direction(d),
        "metrics": m,
        "subcomponents": {"differential": diff, "tonar": rate, "jp_short_rate": short},
        "component_completeness": complete,
        "data_freshness": f(&q["freshness"]["score"])/100.,
        "source_quality": f(&q["source_quality_score"])/100.,
        "weighting": weighting,
        "observations": obs,
        "methodology": extend(method("funding"),json!({"parameters":p})),
        "limitations": [
            "This is a carry-economics proxy, not a deterministic equity-selling signal.",
            "The BOJ Basic Discount and Basic Loan Rate is an official context proxy, not the operating target.",
            "JP10Y is never substituted for missing short-end funding data."
        ]
    });
    extend(q, body)
}
fn volatility(fx: &V) -> V {
    let m = fx["metrics"]
        .get("usd_jpy_rv20")
        .cloned()
        .unwrap_or(json!({}));
    let score = num(&m["score"]);
    let status = if score.is_some() { OK } else { NA };
    json!({
        "id": "volatility",
        "name": "JPY FX Volatility Stress",
        "status": status,
        "availability": status,
        "score": score,
        "level": level(score),
        "direction": m["direction"].as_str().unwrap_or(NA),
        "historical_percentile": m["historical_percentile"],
        "metrics": {"usd_jpy_rv20": m},
        "component_completeness": if score.is_some(){1.}else{0.},
        "data_freshness": fx["data_freshness"],
        "source_quality": fx["source_quality"],
        "freshness": fx["freshness"],
        "missing_inputs": if score.is_some(){json!([])}else{json!(["DEXJPUS:INSUFFICIENT_HISTORY"])},
        "stale_inputs": fx["stale_inputs"],
        "methodology": method("volatility"),
        "limitations": ["FX volatility is an amplification input, not proof of liquidation."]
    })
}
fn stale<'a>(items: impl Iterator<Item = &'a V>) -> BTreeSet<&'a str> {
    items
        .flat_map(|v| list(&v["stale_inputs"]))
        .map(s)
        .collect()
}
fn resonance(fx: &V, funding: &V, duration: &V, vol: &V, c: &V) -> V {
    let items = [fx, funding, duration, vol];
    let [x, y, z, v] = items.map(|i| num(&i["score"]));
    let pair = |b: Option<f64>| x.zip(b).map(|(l, r)| l * r / 100.);
    let full = match (x, y, z, v) {
        (Some(x), Some(y), Some(z), Some(v)) => Some((x * y * z * v).powf(0.25)),
        _ => None,
    };
    let terms = json!({
        "fx_duration": pair(z),
        "fx_funding": pair(y),
        "fx_volatility": pair(v),
        "full": full
    });
    let (score, weighting) = weighted(&terms, &c["resonance"]["weights"]);
    let inputs = json!({"S_FX": x, "S_Funding": y, "S_Duration": z, "S_Volatility": v});
    let missing = fields(&inputs)
        .filter(|(_, v)| v.is_null())
        .map(|(k, _)| k)
        .collect::<Vec<_>>();
    let avg = |key: &str| {
        average(
            items[..3]
                .iter()
                .filter(|i| i["score"].is_number())
                .map(|i| f(&i[key])),
        )
    };
    let (fresh, quality) = (avg("data_freshness"), avg("source_quality"));
    let score_fresh = fresh.map(|v| v * 100.);
    let stale = stale(items.into_iter());
    let status = status(missing.is_empty(), score.is_some());
    let complete = (4 - missing.len()) as f64 / 4.;
    json!({
        "availability": status,
        "completeness": complete*100.,
        "freshness": {
            "status": fresh_status(score_fresh),
            "score": score_fresh,
            "stale": fresh_status(score_fresh)=="STALE"
        },
        "source_quality_score": quality.map(|v|v*100.),
        "input_counts": {
            "expected": 4,
            "available": 4-missing.len(),
            "missing": missing.len(),
            "stale": stale.len()
        },
        "missing_inputs": missing,
        "stale_inputs": stale,
        "id": "resonance",
        "name": "Carry-Unwind Resonance",
        "status": status,
        "score": score,
        "level": level(score),
        "direction": NA,
        "normalized_inputs": inputs,
        "interactions": terms,
        "weighting": weighting,
        "component_completeness": complete,
        "data_freshness": fresh.unwrap_or_default(),
        "source_quality": quality.unwrap_or_default(),
        "methodology": extend(method("resonance"),json!({"parameters":c["resonance"]})),
        "limitations": [
            "Interaction scores are not probabilities and do not imply deterministic liquidation."
        ]
    })
}
fn ten_year(market: &V) -> Option<f64> {
    list(&market["instruments"])
        .iter()
        .find(|i| i["maturity"] == "10Y")
        .and_then(|i| num(&i["shocks"]["5d"]["yield_change_bp"]))
}
pub fn calculate(
    data: &Series,
    c: &V,
    day: NaiveDate,
    closed: &V,
    history: &[V],
    portfolio: &V,
) -> Result<V, String> {
    let r = rows(data, "DEXJPUS");
    let latest = last(r);
    let fx = fx(r, c)?;
    let funding = funding(data, c);
    let duration = duration(data, c);
    let vol = volatility(&fx);
    let res = resonance(&fx, &funding, &duration, &vol, c);
    let subs = json!({
        "fx": fx,
        "funding": funding,
        "duration": duration,
        "volatility": vol,
        "resonance": res
    });
    let w = &c["composite_weights"];
    let names = fields(w).map(|(k, _)| k).collect::<Vec<_>>();
    let mut factors = json!({});
    let mut scores = json!({});
    let mut missing = vec![];
    for (k, v) in fields(w) {
        let item = &subs[k];
        if item["score"].is_number() {
            scores[k] = item["score"].clone();
            factors[k] = json!(
                f(v) * f(&item["data_freshness"])
                    * f(&item["component_completeness"])
                    * f(&item["source_quality"])
            );
        } else {
            missing.push(k)
        }
    }
    let (score, weights) = weighted(&scores, &factors);
    let total = sum(fields(w).map(|(_, v)| f(v)));
    let available = sum(fields(&scores).map(|(k, _)| f(&w[k])));
    let coverage = available / total;
    let complete =
        sum(fields(w).map(|(k, v)| f(v) * f(&subs[k]["component_completeness"]))) / total;
    let avg = |field: &str| {
        if available == 0. {
            0.
        } else {
            sum(fields(&scores).map(|(k, _)| f(&w[k]) * f(&subs[k][field]))) / available
        }
    };
    let (fresh, quality) = (avg("data_freshness"), avg("source_quality"));
    let confidence = mean(&[coverage, fresh, complete, quality]).unwrap() * 100.;
    let jpy = &fx["metrics"]["jpy_appreciation_5d"];
    let rv = &fx["metrics"]["usd_jpy_rv20"];
    let p = &c["direction"];
    let reference = session_reference(history, day, n(&p["history_sessions"]), closed);
    let delta = score.zip(reference).map(|(x, y)| x - y);
    let dir = trend(delta, f(&p["rising_threshold"]), f(&p["falling_threshold"]));
    let status = status(
        names.iter().all(|k| subs[*k]["status"] == OK),
        score.is_some(),
    );
    let stale = stale(fields(&subs).map(|(_, v)| v));
    let has_data = missing.len() < names.len();
    let fresh_score = has_data.then_some(fresh * 100.);
    let (best, _) = extremes(fields(&subs).map(|(_, v)| v["freshness"]["freshest_input"].clone()));
    let (_, worst) = extremes(fields(&subs).map(|(_, v)| v["freshness"]["stalest_input"].clone()));
    let mut method = method("calculate_yen_carry");
    method["configured_weights"] = w.clone();
    let mut formulas = [&fx, &funding, &duration, &res]
        .iter()
        .flat_map(|v| list(&v["methodology"]["formulae"]))
        .cloned()
        .collect::<Vec<_>>();
    formulas.extend(list(&method["formulae"]).iter().cloned());
    method["formulae"] = V::Array(formulas);
    Ok(json!({
        "id": "yen_carry",
        "name": "Yen Carry Deleveraging Stress",
        "status": status,
        "availability": status,
        "completeness": complete*100.,
        "source_quality_score": has_data.then_some(quality*100.),
        "input_counts": {
            "expected": names.len(),
            "available": names.len()-missing.len(),
            "missing": missing.len(),
            "stale": stale.len()
        },
        "missing_inputs": missing,
        "stale_inputs": stale,
        "score": score,
        "level": level(score),
        "direction": dir,
        "score_change_5d": delta,
        "subcomponents": subs,
        "fx": fx,
        "funding": funding,
        "duration": duration,
        "volatility": vol,
        "resonance": res,
        "metrics": {
            "usd_jpy": fx["metrics"]["usd_jpy"],
            "jpy_appreciation_5d": jpy["value"],
            "jpy_appreciation_percentile": jpy["historical_percentile"],
            "usd_jpy_rv20": rv["value"],
            "rv20_percentile": rv["historical_percentile"],
            "us_jp_2y_differential_pct": funding["metrics"]["us_jp_2y_spread_pct"],
            "differential_change_5d_pct": funding["metrics"]["spread_change_5d_pct"]["value"],
            "jp10y_change_5d_bps": ten_year(&duration["jgb"])
        },
        "weights": {
            "configured_weights": w,
            "effective_weights": weights["effective_weights"],
            "effective_weight_factors": factors
        },
        "confidence": {
            "data_coverage": coverage*100.,
            "data_freshness": fresh*100.,
            "component_completeness": complete*100.,
            "source_quality": quality*100.,
            "model_validation": c["model_validation"],
            "overall_confidence": confidence,
            "economic_components": names,
            "diagnostic_inputs_excluded_from_component_count": ["volatility"]
        },
        "portfolio_mode": portfolio_mode(portfolio,ten_year(&duration["ust"]),num(&jpy["value"]).map(|v|-v)),
        "public_pnl_mode": "STANDARDIZED_PER_100M_NOTIONAL_ONLY",
        "cross_asset_resonance_threshold": c["cross_asset_resonance_threshold"],
        "actual_loss_claim": false,
        "methodology": method,
        "observation_date": latest["observation_date"],
        "published_at": latest["published_at"],
        "available_at": time(latest),
        "publication_quality": pick(quality_label(latest),&json!("UNKNOWN")),
        "freshness": {
            "status": fresh_status(fresh_score),
            "score": fresh_score,
            "stale": has_data&&fresh*100.<50.,
            "age_days": latest["age_days"],
            "freshest_input": best,
            "stalest_input": worst
        },
        "source": latest["source"],
        "source_url": latest["source_url"],
        "frequency": latest["frequency"],
        "units": ["0-100", "JPY per USD", "USD/bp"],
        "assumptions": [
            "Weights are design heuristics and have not been fully historically calibrated."
        ],
        "limitations": [
            "DV01 measures position sensitivity; it is not a causal flow estimate.",
            "JP10Y rising alone is not labelled a carry unwind or a funding-cost shock.",
            "No hedge-fund notional, AUM, NAV, leverage or liquidation amount is inferred.",
            "Japan rates remain unavailable unless a reliable timestamped provider supplies them.",
            "Current-vintage public history is excluded from strict PIT claims where original vintages are unavailable."
        ],
        "heuristic_status": if score.is_some(){HEURISTIC}else{"NOT_SCORED"},
        "unavailable_is_not_neutral": true
    }))
}
pub fn cross_asset_deleveraging_resonance(
    yen: Option<f64>,
    cta: Option<f64>,
    dealer: Option<f64>,
    letf: Option<f64>,
    liquidity: Option<f64>,
    threshold: f64,
) -> V {
    let values = [
        ("yen_carry", yen),
        ("cta", cta),
        ("dealer_short_gamma", dealer),
        ("letf", letf),
        ("liquidity_fragility", liquidity),
    ];
    let high = values
        .iter()
        .filter(|v| v.1.is_some_and(|x| x >= threshold))
        .map(|v| v.0)
        .collect::<Vec<_>>();
    let available = values
        .iter()
        .filter(|v| v.1.is_some())
        .map(|v| v.0)
        .collect::<BTreeSet<_>>();
    json!({
        "state": if high.len()>=4{"HIGH"}else if high.len()>=2{"MEDIUM"}else if !available.is_empty(){"LOW"}else{NA},
        "score": average(values.iter().filter_map(|v|v.1)),
        "high_channels": high,
        "available_channels": available,
        "semantics": "Conditional cross-asset amplification state, not a forecast that SPX must decline."
    })
}
