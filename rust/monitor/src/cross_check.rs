//! Compare independently acquired option chains before applying any DTE filter.
use monitor_analytics::py::{round, rows};
use serde_json::{Value as V, json};
use std::{collections::BTreeMap, path::Path};

pub fn peer(provider: &str) -> Result<&'static str, String> {
    match provider {
        "deribit" => Ok("okx"),
        "okx" => Ok("deribit"),
        _ => Err("cross_check requires Deribit or OKX".into()),
    }
}
fn contracts(chain: &V) -> BTreeMap<(&str, u64, &str), f64> {
    rows(&chain["options"])
        .iter()
        .filter_map(|o| {
            Some((
                (
                    o["expiration"].as_str()?,
                    o["strike"].as_f64()?.to_bits(),
                    o["type"].as_str()?,
                ),
                o["iv"].as_f64()?,
            ))
        })
        .collect()
}
pub fn compare(root: &Path, primary: &V, secondary: &V) -> Result<V, String> {
    let name = primary["context"]["source"]
        .as_str()
        .ok_or("Missing source")?;
    let other = peer(name)?;
    if secondary["context"]["source"] != other
        || primary["symbol"] != secondary["symbol"]
        || primary["market"] != secondary["market"]
    {
        return Err("Expected the same instrument on the other exchange".into());
    }
    let config = &monitor_analytics::config(root, "data_source_params.json")?["cross_check"];
    let threshold = config["max_abs_iv_diff"]
        .as_f64()
        .ok_or("Missing contract threshold")?;
    let avg_limit = config["max_avg_abs_iv_diff"]
        .as_f64()
        .ok_or("Missing average threshold")?;
    let a = contracts(primary);
    let b = contracts(secondary);
    let mut diffs = Vec::new();
    let mut outliers = Vec::new();
    for (&key, x) in &a {
        let Some(y) = b.get(&key) else { continue };
        let d = (x - y).abs();
        diffs.push(d);
        if d > threshold {
            outliers.push(json!({"expiration":key.0,"type":key.2,"strike":f64::from_bits(key.1),
                format!("{name}_iv"):round(*x,6),format!("{other}_iv"):round(*y,6),"abs_iv_diff":round(d,6)}));
        }
    }
    outliers.sort_by(|a, b| {
        b["abs_iv_diff"]
            .as_f64()
            .partial_cmp(&a["abs_iv_diff"].as_f64())
            .unwrap_or(std::cmp::Ordering::Equal)
    });
    diffs.sort_by(f64::total_cmp);
    let n = diffs.len();
    let mut result = json!({"primary_source":name,"secondary_source":other,"matched_contracts":n,"primary_only":a.len()-n,"secondary_only":b.len()-n,
        "outlier_threshold":threshold,"outliers":outliers,"avg_abs_iv_diff":null,"median_abs_iv_diff":null,"max_observed_abs_iv_diff":null,
        "consistency":"no_overlap","description":format!("{name} 與 {other} 沒有可比對的重疊合約，無法交叉驗證，請確認兩邊抓的是同一標的。")});
    if n > 0 {
        let avg = diffs.iter().sum::<f64>() / (n as f64);
        let degraded = avg > avg_limit;
        result["avg_abs_iv_diff"] = json!(round(avg, 6));
        result["median_abs_iv_diff"] = json!(round((diffs[n / 2] + diffs[(n - 1) / 2]) / 2., 6));
        result["max_observed_abs_iv_diff"] = json!(round(diffs[n - 1], 6));
        result["consistency"] = json!(if degraded { "degraded" } else { "ok" });
        let status = if degraded {
            "兩源整體背離，分析結果應降低信心"
        } else {
            "兩源整體一致"
        };
        result["description"] = json!(format!(
            "{name} 與 {other} 共有 {n} 張重疊合約，IV 平均絕對差 {:.2}%，門檻 {:.0}%。{status}。有 {} 張合約差異超過 {:.0}%，建議人工複核。",
            avg * 100.,
            avg_limit * 100.,
            outliers.len(),
            threshold * 100.
        ));
    }
    Ok(result)
}
#[test]
fn overlapping_only() {
    let root = Path::new(env!("CARGO_MANIFEST_DIR")).join("../..");
    let chain = |s: &str, x: f64| {
        json!({"symbol":"BTC","market":"CRYPTO","context":{"source":s},"options":[
        {"expiration":"2026-01-01","strike":1,"type":"call","iv":x},
        {"expiration":"2026-01-01","strike":1.0,"type":"put","iv":0.3}]})
    };
    let a = chain("deribit", 0.3);
    let mut b = chain("okx", 0.4);
    let x = compare(&root, &a, &b).unwrap();
    assert_eq!(x["consistency"], "degraded");
    assert_eq!(x["median_abs_iv_diff"], 0.05);
    assert_eq!(x["outliers"][0]["deribit_iv"], 0.3);
    b["options"] = json!([]);
    assert_eq!(compare(&root, &a, &b).unwrap()["consistency"], "no_overlap");
    b["symbol"] = json!("ETH");
    assert!(compare(&root, &a, &b).is_err());
}
