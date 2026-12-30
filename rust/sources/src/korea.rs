use super::*;
use Endpoint::{Etf, Health, Series, Summary, Thermo};
const JOBS: [(Endpoint, &str); 5] = [
    (Summary, "summary"),
    (Series, "margin_series"),
    (Etf, "etf_history"),
    (Health, "health"),
    (Thermo, "etf_current"),
];

fn fetch(get: &Fetch, job: Endpoint) -> Result<V> {
    let value: V = serde_json::from_slice(&get(job)?).map_err(|e| e.to_string())?;
    if !value.is_object() {
        return Err("KimPremium expected a JSON object".into());
    }
    if job == Series {
        let data = &value["data"];
        let dates = data["d"]
            .as_array()
            .ok_or("KimPremium series 缺少 columnar data.d")?;
        if dates.is_empty() {
            return Err("KimPremium series 沒有資料列".into());
        }
        for (key, col) in data.as_object().unwrap() {
            if a(col).len() != dates.len() {
                return Err(format!("KimPremium series 欄位長度不一致: {key}"));
            }
        }
    }
    Ok(value)
}
pub(super) fn observations(get: &Fetch) -> Result<Vec<V>> {
    sources::korea(&fetch(get, Summary)?, &fetch(get, Series)?)
}
fn date(value: &V) -> V {
    let text = if value.is_number() && value.as_f64() != Some(0.) {
        value.to_string()
    } else {
        s(value).to_owned()
    };
    if text.is_empty() {
        V::Null
    } else if text.len() == 8 && text.bytes().all(|c| c.is_ascii_digit()) {
        json!(format!("{}-{}-{}", &text[..4], &text[4..6], &text[6..]))
    } else {
        json!(text)
    }
}
fn etf_history(value: &V) -> V {
    let Some(object) = value.as_object() else {
        return json!({});
    };
    let mut result = json!({});
    for name in [
        "d", "r2", "thermo", "thermoW", "flow", "flowW", "cumFlow", "cumFlowW", "anchor", "asof",
        "kpi", "universe", "osHist",
    ] {
        result[name] = value[name].clone();
    }
    for name in ["kpi", "osHist"] {
        if !result[name].is_object() {
            result[name] = json!({})
        }
    }
    if !result["universe"].is_array() {
        result["universe"] = json!([])
    }
    let extra: V = object
        .iter()
        .filter(|(k, _)| result.get(*k).is_none())
        .map(|(k, v)| (k.clone(), v.clone()))
        .collect();
    result["extra"] = extra;
    result["metadata"] = json!({
        "external_methodology_unverified": true,
        "warning": "Undocumented upstream leverage/progress fields are preserved but not reinterpreted."
    });
    if let Some(count) = result["d"].as_array().map(Vec::len) {
        for name in [
            "r2", "thermo", "thermoW", "flow", "flowW", "cumFlow", "cumFlowW",
        ] {
            if result[name].as_array().map(Vec::len) != Some(count) {
                result[name] = json!([])
            }
        }
    }
    result
}
pub(super) fn dashboard(get: &Fetch, now: DateTime<Utc>) -> V {
    let mut statuses = json!({});
    let mut data = json!({});
    let mut live = 0;
    for ((job, result), (_, name)) in batch(&JOBS.map(|v| v.0), |job| fetch(get, job))
        .into_iter()
        .zip(JOBS)
    {
        let error = match result {
            Ok(v) => {
                data[name] = v;
                live += 1;
                None
            }
            Err(e) => Some(e),
        };
        statuses[name] = json!({
            "status": if error.is_some() { "error" } else { "live" },
            "error": error,
            "endpoint": job.url(),
            "fetched_at": now.to_rfc3339_opts(chrono::SecondsFormat::Micros, false)
        });
    }
    let mut etf = etf_history(&data["etf_history"]);
    let thermo = &data["etf_current"];
    if thermo["universe"].is_array() {
        etf["universe"] = thermo["universe"].clone()
    }
    if thermo["kpi"].is_object() {
        etf["kpi"] = thermo["kpi"].clone()
    }
    let asof = date(&thermo["asof"]);
    etf["asof"] = if asof.is_null() {
        etf["asof"].clone()
    } else {
        asof
    };
    let health = &data["health"];
    let state = if health["stale_days"].as_f64().is_some_and(|v| v > 10.) {
        "stale"
    } else {
        s(&statuses["health"]["status"])
    };
    let summary = data.get("summary").cloned().unwrap_or_else(|| json!({}));
    let series = data["margin_series"]
        .get("data")
        .cloned()
        .unwrap_or_else(|| json!({}));
    let mut provenance = json!({
        "publisher": "KimPremium public API",
        "publisher_url": "https://kimpremium.com",
        "claimed_original_sources": ["KOFIA FreeSIS", "KSD SEIBro", "Naver Finance"]
    });
    let mut scope = json!({
        "thresholds_are_market_specific": true,
        "warning": "40%／45% 溫度計與 10% 爆倉日門檻只用於韓國市場。"
    });
    if series["d"].is_array() {
        provenance["claimed_original_sources"]
            .as_array_mut()
            .unwrap()
            .push(json!("World Bank GDP"));
        provenance["access"] = json!("public_read_only_no_key");
        provenance["refresh"] = summary["freshness"]["updates"].clone();
        scope["primary_participant"] = json!("Korean retail margin accounts");
        scope["cross_market_rule"] = json!(
            "美國等機構主導市場應改用 dealer、CFTC、FINRA、基金流與波動率控制資金，不可把韓國散戶門檻直接移植。"
        )
    }
    json!({
        "schema_version": "leverage-dashboard/1.0",
        "market": KR,
        "status": match live { 5 => "AVAILABLE", 0 => "UNAVAILABLE", _ => "PARTIAL" },
        "as_of": a(&series["d"]).last().map(date),
        "summary": summary,
        "series": series,
        "etf": etf,
        "provenance": provenance,
        "market_scope": scope,
        "data_health": {
            "status": state,
            "as_of": date(&health["asof"]),
            "latest_successful_update": health["generated"],
            "stale_days": health["stale_days"],
            "refresh_frequency": "3x/day Beijing time; endpoint-level dates are retained when exposed",
            "missing_fields": [],
            "endpoints": ["/api/v1/summary", "/api/v1/health", "/api/v1/thermo", "/api/v1/series", "/data/etf.json"],
            "error": statuses["health"]["error"]
        },
        "component_status": statuses,
        "methodology": {
            "r2": "margin balance / investor deposits",
            "leverage_thermometer": "(margin balance + leveraged-ETF cumulative net creation @ historical cost) / investor deposits",
            "forced_liquidation_ratio": "daily forced liquidation / unpaid balance",
            "etf_capital_flow": "creation/redemption at historical NAV cost; not total AUM change"
        }
    })
}
