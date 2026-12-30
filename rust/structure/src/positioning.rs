use super::*;
use indexmap::IndexMap;

pub(super) fn handle(root: &Path, query: &Query, inputs: &V) -> Result<Option<V>> {
    let market = query
        .get("market")
        .filter(|t| !t.is_empty())
        .ok_or("缺少必要參數 market")?
        .to_uppercase();
    let symbol = query
        .get("symbol")
        .filter(|v| !v.is_empty())
        .map(|v| v.to_uppercase());
    let cap = query
        .get("market_cap_usd")
        .map(|v| {
            v.trim()
                .parse::<f64>()
                .map_err(|_| format!("could not convert string to float: '{v}'"))
        })
        .transpose()?;
    let catalog = read_config(root, "positioning_sources.json")?;
    let params = read_config(root, "positioning_params.json")?;
    let profiles = params["market_profiles"]
        .as_object()
        .ok_or("invalid positioning market profiles")?;
    let Some(profile) = profiles.get(&market).and_then(V::as_array) else {
        let mut markets = profiles.keys().map(String::as_str).collect::<Vec<_>>();
        markets.sort();
        return Err(format!(
            "未知 positioning market: {market}; 支援 {}",
            markets.join(", ")
        ));
    };
    let mut statuses = IndexMap::new();
    for key in profile {
        let id = s(key);
        let mut status = V::Object(
            catalog["sources"][id]
                .as_object()
                .cloned()
                .unwrap_or_default(),
        );
        status["source_id"] = json!(id);
        status["runtime_status"] = json!(if status["implementation_status"] == "implemented" {
            "not_fetched"
        } else {
            "awaiting_user_or_licensed_data"
        });
        statuses.insert(id.to_string(), status);
    }
    let mut observations = a(&inputs["csv_observations"]).to_vec();
    for obs in &observations {
        let id = default_str(&obs["source_id"], "user_supplied_csv");
        if let Some(status) = statuses.get_mut(id) {
            put(
                status,
                json!({"runtime_status":"available","runtime_note":"loaded_from_user_csv"}),
            )
        } else {
            statuses.insert(
                id.into(),
                json!({
                    "source_id": id,
                    "name": "User-supplied positioning CSV",
                    "access": "user_supplied",
                    "implementation_status": "csv_adapter_ready",
                    "runtime_status": "available",
                    "limitations": ["內容與授權由提供資料的使用者負責核對。"]
                }),
            );
        }
    }
    if fetch_public(query) {
        for id in ["cftc_tff", "finra_margin", "kimpremium_public_api"] {
            let Some(status) = statuses.get_mut(id) else {
                continue;
            };
            let result = if let Some(msg) = inputs["errors"][id].as_str() {
                Err(msg.into())
            } else if let Some(rows) = inputs[id].as_array() {
                Ok(rows.clone())
            } else if id == "finra_margin" && inputs["finra_rows"].is_array() {
                sources::finra(a(&inputs["finra_rows"]), cap)
            } else if id == "kimpremium_public_api" && inputs["kimpremium"].is_object() {
                sources::korea(
                    &inputs["kimpremium"]["summary"],
                    &inputs["kimpremium"]["series"],
                )
            } else {
                return Ok(None);
            };
            match result {
                Ok(rows) => {
                    observations.extend(rows);
                    status["runtime_status"] = json!("available");
                    if id == "cftc_tff" {
                        status["runtime_note"] =
                            json!("US equity-index basket context; not single-stock positioning")
                    }
                }
                Err(msg) => put(
                    status,
                    json!({"runtime_status":"unavailable","runtime_error":msg}),
                ),
            }
        }
    } else {
        for status in statuses.values_mut() {
            if status["implementation_status"] == "implemented"
                && status["runtime_status"] == "not_fetched"
            {
                put(
                    status,
                    json!({"runtime_status":"skipped","runtime_note":"fetch_public=false"}),
                )
            }
        }
    }
    let mut context = build_positioning_context(
        &market,
        symbol.as_deref(),
        observations,
        statuses.into_values().collect(),
        &params,
    )?;
    context["source_catalog_version"] = catalog["schema_version"].clone();
    context["source_catalog_reviewed_at"] = catalog["reviewed_at"].clone();
    Ok(Some(context))
}

fn unwind(peak: Num, current: Num, baseline: Num) -> V {
    let (Some(peak), Some(current), Some(base)) = (peak, current, baseline) else {
        return json!({"status":"unavailable","progress":null,"reason":"peak、current、baseline 必須都是有限數值"});
    };
    if peak <= base {
        return json!({"status":"unavailable","progress":null,"reason":"peak 必須高於正常化 baseline"});
    }
    let raw = (peak - current) / (peak - base);
    json!({
        "status": "available",
        "progress": raw.clamp(0.,1.),
        "raw_progress": raw,
        "peak": peak,
        "current": current,
        "baseline": base,
        "method": "(peak-current)/(peak-baseline)",
        "is_jpm_proprietary_estimate": false
    })
}

fn enrich(item: &mut V, minimum: usize) -> Result<()> {
    let missing: Vec<_> = ["metric_id", "participant", "channel", "as_of", "source_id"]
        .into_iter()
        .filter(|key| s(&item[key]).is_empty())
        .collect();
    if !missing.is_empty() {
        return Err(format!(
            "positioning observation 缺少欄位: {}",
            missing.join(", ")
        ));
    }
    let mut value = n(&item["value"]);
    if let (None, Some(num), Some(den)) = (
        value,
        n(&item["numerator"]),
        n(&item["denominator"]).filter(|d| *d != 0.),
    ) {
        value = Some(num / den);
        item["value_method"] = json!("numerator/denominator");
    }
    item["value"] = json!(value);
    let history = item
        .as_object_mut()
        .unwrap()
        .shift_remove("history")
        .unwrap_or(V::Null);
    let history = a(&history);
    let hist_number = |v: &V| if v.is_object() { n(&v["value"]) } else { n(v) };
    if let Some(last) = history.last() {
        let values = history.iter().filter_map(hist_number).collect::<Vec<_>>();
        let mut stats = json!({
            "sample_size": values.len(),
            "minimum_history": minimum,
            "status": "insufficient_history",
            "percentile": null,
            "zscore": null,
            "mean": null,
            "standard_deviation": null
        });
        if let Some(x) = value.filter(|_| !values.is_empty()) {
            stats["mean"] = json!(math::mean(&values));
            stats["standard_deviation"] = json!(math::stddev(&values));
            if values.len() >= minimum {
                let (p, z) = math::rank(x, &values);
                put(
                    &mut stats,
                    json!({"percentile":p,"zscore":z,"status":"available"}),
                )
            }
        }
        item["history_statistics"] = stats;
        item["change_from_prior"] = json!(value.zip(hist_number(last)).map(|(x, y)| x - y));
    } else if item.get("history_statistics").is_none() {
        item["history_statistics"] = json!({
            "status": "not_supplied",
            "sample_size": 0,
            "minimum_history": minimum,
            "percentile": null,
            "zscore": null
        });
    }
    if !item["peak"].is_null() || !item["baseline"].is_null() {
        item["unwind"] = unwind(n(&item["peak"]), value, n(&item["baseline"]))
    }
    for (key, default) in [
        ("unit", json!("ratio")),
        ("frequency", json!("unknown")),
        ("observed_or_proxy", json!("proxy")),
        ("risk_direction", json!("context_only")),
        ("limitations", json!([])),
    ] {
        if item.get(key).is_none() {
            item[key] = default
        }
    }
    Ok(())
}

fn korea_summary(rows: &[V]) -> Option<V> {
    let find = |id: &str| rows.iter().rev().find(|v| v["metric_id"] == id);
    let [margin, thermo, liquidation, mean] = [
        "kr.retail_margin_to_deposits",
        "kr.retail_leverage_thermometer",
        "kr.forced_liquidation_to_unsettled",
        "kr.forced_liquidation_5d_mean",
    ]
    .map(find);
    if [margin, thermo, liquidation, mean]
        .iter()
        .all(Option::is_none)
    {
        return None;
    }
    let val = |v: &V| n(&v["value"]);
    let temperature = thermo.and_then(val);
    let ratio = liquidation.and_then(val);
    let mut status = "normal";
    let mut reasons = vec![];
    if temperature.is_some_and(|v| v > 0.45) {
        status = "critical";
        reasons.push("韓國槓桿溫度計高於 45%")
    } else if temperature.is_some_and(|v| v > 0.40) {
        status = "warning";
        reasons.push("韓國槓桿溫度計高於 40%")
    }
    if ratio.is_some_and(|v| v >= 0.10) {
        status = "critical";
        reasons.push("強平／未收比率達到 10% 爆倉日門檻")
    }
    if reasons.is_empty() {
        reasons.push("未觸發 KimPremium 的韓國市場門檻")
    }
    Some(json!({
        "market_scope": "KR_EQUITY_only",
        "status": status,
        "reasons": reasons,
        "metrics": {
            "leverage_thermometer": temperature,
            "margin_to_deposits": margin.and_then(val),
            "margin_to_deposits_percentile_10y": margin.and_then(|v|n(&v["provider_percentile_10y"])),
            "forced_liquidation_to_unsettled": ratio,
            "forced_liquidation_5d_mean_bn_krw": mean.and_then(val)
        },
        "thresholds": {
            "thermometer_warning": 0.40,
            "thermometer_critical": 0.45,
            "liquidation_event": 0.10
        },
        "interpretation": "韓國散戶融資與槓桿 ETF 的市場結構背景；只作 positioning context，不直接改寫期權方向概率。",
        "cross_market_limit": "門檻依韓國散戶主導的制度與樣本建立；美國等市場應使用 FINRA、CFTC、期權客戶分類與 ETF flow 的本地分位，不可照搬。"
    }))
}
/// Enrich observations and compute market coverage with independent source statuses.
pub fn build_positioning_context(
    market: &str,
    symbol: Option<&str>,
    mut obs: Vec<V>,
    statuses: Vec<V>,
    params: &V,
) -> Result<V> {
    let minimum = params["minimum_history"].as_u64().unwrap_or(5) as usize;
    let mut participants = json!({});
    let mut channels = json!({});
    let mut progress = vec![];
    for item in &mut obs {
        enrich(item, minimum)?;
        for (index, key) in [
            (&mut participants, "participant"),
            (&mut channels, "channel"),
        ] {
            let bucket = &mut index[s(&item[key])];
            if bucket.is_null() {
                *bucket = json!([])
            }
            bucket
                .as_array_mut()
                .unwrap()
                .push(item["metric_id"].clone());
        }
        if item["unwind"]["status"] == "available"
            && let Some(v) = n(&item["unwind"]["progress"])
        {
            progress.push(v)
        }
    }
    let as_of = obs.iter().map(|v| s(&v["as_of"])).max();
    let implemented = statuses
        .iter()
        .filter(|v| v["implementation_status"] == "implemented")
        .count();
    let count = |name: &str| {
        statuses
            .iter()
            .filter(|v| v["runtime_status"] == name)
            .count()
    };
    let (total, available, stale, failed) = (
        statuses.len(),
        count("available"),
        count("stale"),
        count("unavailable"),
    );
    let ratio = available as f64 / total.max(1) as f64;
    let aggregate = ratio >= 0.70 && available >= 4 && stale == 0;
    let median = if !aggregate || progress.is_empty() {
        None
    } else {
        progress.sort_by(f64::total_cmp);
        let i = progress.len() / 2;
        Some((progress[i] + progress[(progress.len() - 1) / 2]) / 2.)
    };
    let thresholds = &params["unwind_state_thresholds"];
    let state = match median {
        None => "unknown",
        Some(v) if v >= 1. => "positioning_normalized",
        Some(v) if v >= n(&thresholds["late_deleveraging_min"]).unwrap_or(0.8) => {
            "late_deleveraging"
        }
        Some(v) if v > n(&thresholds["early_deleveraging_max"]).unwrap_or(0.5) => {
            "mid_deleveraging"
        }
        Some(v) if v > 0. => "early_deleveraging",
        _ => "leverage_peak_or_build_up",
    };
    let status = if obs.is_empty() || available == 0 {
        "UNAVAILABLE"
    } else if stale + failed > 0 {
        "DEGRADED"
    } else if available == total {
        "COMPLETE"
    } else {
        "PARTIAL"
    };
    let confidence = if status == "COMPLETE" {
        "high"
    } else if aggregate {
        "medium"
    } else if available > 0 {
        "low"
    } else {
        "none"
    };
    let mut v = json!({
        "schema_version": "positioning-context/1.0",
        "market": market,
        "symbol": symbol,
        "as_of": as_of,
        "status": status,
        "state_summary": {
            "deleveraging_state": state,
            "median_unwind_progress": median,
            "progress_metric_count": progress.len(),
            "aggregate_allowed": aggregate,
            "interpretation": "覆蓋未達 70%、少於 4 個 live 核心渠道或有 stale 時，不產生全市場去槓桿完成百分比；此層也不是價格方向或勝率預測。"
        },
        "participants": participants,
        "transmission_channels": channels,
        "observations": obs,
        "source_coverage": {
            "configured": total,
            "implemented": implemented,
            "available_now": available,
            "available_channels": available,
            "total_channels": total,
            "coverage_ratio": ratio,
            "confidence": confidence,
            "stale_channels": stale,
            "sources": statuses
        },
        "model_boundaries": ["不同頻率的資料保留各自 as_of，不做偽同步。","私有資料的公開代理必須標成 proxy，不能標成原始觀測。","positioning context 不直接改寫期權日內概率；需另行歷史校準。"]
    });
    if let Some(korea) = korea_summary(&obs) {
        v["korea_retail_leverage"] = korea
    }
    Ok(v)
}
