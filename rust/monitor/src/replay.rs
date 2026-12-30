//! Only explicitly selected synthetic fixtures may use the replay envelope.
//! The session on the exchange is independent of the fixture's historical date.
use crate::{IntoResponse, Json, Query, Response, binary, error, read_json};
use chrono::Utc;
use serde_json::{Value as V, json};
use std::path::Path;

fn session(root: &Path, now: chrono::DateTime<Utc>) -> Result<V, String> {
    crate::options::session(root, "US_EQUITY", now)
}
pub fn report(root: &Path, q: &Query) -> Result<V, String> {
    let symbol = q
        .get("symbol")
        .map(|v| v.trim().to_uppercase())
        .filter(|s| !s.is_empty())
        .ok_or("代碼不可為空")?;
    if [
        "expiration",
        "exact_expiry",
        "exact_expiration",
        "dte_bucket",
        "dte",
        "min_dte",
        "max_dte",
    ]
    .iter()
    .any(|k| q.contains_key(*k))
    {
        return Err(
            "DTE scope requires a raw contract chain; demo fixture has no contracts".into(),
        );
    }
    let mut base = read_json(&root.join("examples/unified_dashboard_demo.json"))
        .map_err(|_| "Demo fixture unavailable")?;
    if base["provenance"]["analysis_mode"] != "FIXTURE / REPLAY" {
        return Err("Expected synthetic replay".into());
    }
    let [common, closed]: [serde_json::Map<String, V>; 2] =
        serde_json::from_str(include_str!("demo.json")).expect("bundled synthetic replay");
    let fields = base.as_object_mut().ok_or("Invalid fixture")?;
    fields.extend(common);
    if symbol == "SPX-CLOSED-DEMO" {
        fields.extend(closed)
    }
    base["current_session"] = session(root, Utc::now())?;
    Ok(base)
}
pub fn projectable(path: &str) -> bool {
    path.starts_with("/api/v1/options")
        || matches!(
            path,
            "/api/options/levels" | "/api/options/export" | "/api/v1/momentum/forward-options"
        )
}
pub fn present(path: &str, q: &Query, r: V) -> Response {
    let info = &r["options_intelligence"];
    let v = match path {
        "/api/options/intelligence" => r,
        "/api/options/export" => return export(q, &r),
        "/api/options/levels" => {
            json!({"instrument_id":r["instrument_id"],"underlying_price":r["underlying_price"],"timestamp":r["timestamp"],"dte_scope":r["dte_scope"],"levels":r["levels"]})
        }
        _ => {
            let mut view = json!({"schema_version":"options-api/1.0","instrument_id":r["instrument_id"],"timestamp":r["timestamp"],"dte_scope":r["dte_scope"],"dte_buckets":r["dte_buckets"]});
            if path == "/api/v1/options" {
                view["underlying_price"] = r["underlying_price"].clone();
                view["options_intelligence"] =
                    r.get("options_intelligence").cloned().unwrap_or(json!({}));
            } else {
                let key = match path.rsplit('/').next().unwrap() {
                    "flow" => "premium_flow",
                    "forward-options" => "forward_options",
                    k => k,
                };
                for name in ["data_mode", "provider_roles", "methodology"] {
                    view[name] = info[name].clone()
                }
                view[key] = info.get(key).cloned().unwrap_or(json!({}));
            }
            view
        }
    };
    Json(v).into_response()
}
fn cell(v: &V) -> String {
    match v {
        V::String(s) => s.clone(),
        V::Null => String::new(),
        v => v.to_string(),
    }
}
pub fn levels(r: &V) -> csv::Result<Vec<u8>> {
    let mut out = csv::WriterBuilder::new()
        .terminator(csv::Terminator::CRLF)
        .from_writer(vec![]);
    let fields = [
        "instrument_id",
        "timestamp",
        "type",
        "label",
        "price",
        "strength",
        "expiration",
        "open_interest",
        "oi_scope",
        "gex_usd_per_pct",
        "dte_scope",
        "dte_scope_label",
    ];
    out.write_record(fields)?;
    for row in r["levels"].as_array().into_iter().flatten() {
        out.write_record(fields.map(|k| {
            match row.get(k) {
                Some(v) => cell(v),
                None => match k {
                    "instrument_id" | "timestamp" => cell(&r[k]),
                    "dte_scope" => r["dte_scope"]["mode"].as_str().unwrap_or("all").into(),
                    "dte_scope_label" => r["dte_scope"]["label"]
                        .as_str()
                        .unwrap_or("All active expiries")
                        .into(),
                    _ => String::new(),
                },
            }
        }))?;
    }
    out.into_inner().map_err(|e| e.into_error().into())
}
fn escape(s: &str) -> String {
    s.replace('&', "&amp;")
        .replace('<', "&lt;")
        .replace('>', "&gt;")
        .replace('"', "&quot;")
        .replace('\'', "&#x27;")
}
pub fn html(r: &V) -> String {
    let i = &r["intraday_outlook"];
    let text = |v: &V, default: &str| {
        if v.is_null() {
            default.into()
        } else {
            escape(&cell(v))
        }
    };
    let range = |key: &str| match (i[key][0].as_f64(), i[key][1].as_f64()) {
        (Some(x), Some(y)) => format!("{x:.2} – {y:.2}"),
        _ => "—".into(),
    };
    let symbol = text(&r["symbol"], "Options");
    let summary = text(&r["summary"]["description"], "");
    let scope = text(&r["dte_scope"]["label"], "All active expiries");
    let data = escape(&serde_json::to_string_pretty(r).unwrap());
    let cards = [
        ("90% 區間", range("range_90")),
        ("50% 區間", range("range_50")),
        ("最可能收盤", text(&i["most_likely_close"], "—")),
        (
            "IV / RV",
            format!(
                "{} / {}",
                text(&i["volatility"]["implied_annualized"], "—"),
                text(&i["volatility"]["realized_annualized"], "—")
            ),
        ),
        (
            "模型驗證",
            text(&i["model_validation"]["status"], "not_run"),
        ),
        ("資料品質", text(&r["data_quality"]["status"], "unknown")),
    ]
    .map(|(label, value)| format!("<div class=card><small>{label}</small><div>{value}</div></div>"))
    .join("");
    format!(
        r#"<!doctype html><html lang="zh-Hant"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>{symbol} options report</title>
<style>body{{font:15px/1.55 system-ui;background:#f5f6f8;color:#18202a}}main{{max-width:900px;margin:auto;padding:24px}}section{{display:grid;grid-template-columns:repeat(auto-fit,minmax(180px,1fr));gap:12px}}.card{{background:white;border:1px solid #dfe3e8;border-radius:12px;padding:16px;margin:12px 0}}.card div{{font-size:22px;font-weight:700}}small{{color:#657080}}pre{{white-space:pre-wrap;overflow-wrap:anywhere;font-size:11px}}</style></head><body><main><h1>{symbol} 期權日內展望</h1><p>{summary}</p><p><small>結構分析 DTE scope：{scope}；日內概率使用完整 active chain。</small></p><section>{cards}</section><details class="card"><summary>完整 JSON</summary><pre>{data}</pre></details></main></body></html>"#
    )
}
fn export(q: &Query, r: &V) -> Response {
    let fmt = q
        .get("format")
        .map(|s| s.to_ascii_lowercase())
        .unwrap_or_else(|| "json".into());
    let name = format!(
        "{}-options-report.{fmt}",
        r["symbol"].as_str().unwrap_or("options")
    );
    let (bytes, mime) = match fmt.as_str() {
        "json" => (serde_json::to_vec_pretty(r).unwrap(), "application/json"),
        "csv" => match levels(r) {
            Ok(data) => (data, "text/csv"),
            Err(_) => return error(500, "Invalid report"),
        },
        "html" => (html(r).into_bytes(), "text/html"),
        _ => return error(400, "format 必須是 json、csv 或 html"),
    };
    binary(bytes, &format!("{mime}; charset=utf-8"), Some(&name))
}
#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn synthetic_clocks() {
        let root = Path::new(env!("CARGO_MANIFEST_DIR")).join("../..");
        for (date, state, time) in [
            ("2026-11-27T14:00Z", "pre_market", 210.),
            ("2026-07-03T15:00Z", "holiday", 0.),
            ("2026-07-16T17:00Z", "open", 180.),
            ("2026-07-16T20:00Z", "closed", 0.),
        ] {
            let v = session(&root, date.replace("Z", ":00Z").parse().unwrap()).unwrap();
            assert_eq!(v["state"], state);
            assert_eq!(v["minutes_to_close"], time);
        }
        assert!(!html(&json!({"symbol":"<script>"})).contains("<script>"));
    }
}
