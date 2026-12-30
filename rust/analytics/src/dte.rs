//! Expiry eligibility, scope selection and maturity buckets.
use crate::Result;
use crate::calendar::{Calendar, Stamp, isoformat, stamp, utc_offset};
use crate::py::{num, round, rows, string, text, truthy};
use serde_json::{Value, json};
use std::collections::{BTreeSet, HashMap};
use std::path::Path;

#[derive(Clone)]
pub struct Bucket {
    pub id: String,
    pub label: String,
    pub minimum: i64,
    pub maximum: Option<i64>,
}

impl Bucket {
    fn contains(&self, days: i64) -> bool {
        days >= self.minimum && self.maximum.is_none_or(|m| days <= m)
    }
}

fn whole(v: &Value) -> Option<i64> {
    v.as_i64()
        .or_else(|| v.as_f64().map(|x| x.trunc() as i64))
        .or_else(|| v.as_str()?.trim().parse().ok())
}

pub fn buckets(root: &Path) -> Vec<Bucket> {
    let params = crate::config(root, "dte_params.json").unwrap_or_default();
    let configured: Vec<Bucket> = rows(&params["default_buckets"])
        .iter()
        .filter(|row| truthy(&row["id"]))
        .filter_map(|row| {
            let minimum = whole(&row["minimum_dte"])?;
            let maximum = match &row["maximum_dte"] {
                Value::Null => None,
                v => Some(whole(v)?),
            };
            let label = if truthy(&row["label"]) {
                &row["label"]
            } else {
                &row["id"]
            };
            (minimum >= 0 && maximum.is_none_or(|m| m >= minimum)).then(|| Bucket {
                id: string(&row["id"]),
                label: string(label),
                minimum,
                maximum,
            })
        })
        .collect();
    if !configured.is_empty() {
        return configured;
    }
    [
        ("0", "0DTE", 0, Some(0)),
        ("1-7", "1–7 DTE", 1, Some(7)),
        ("8-30", "8–30 DTE", 8, Some(30)),
        ("31-90", "31–90 DTE", 31, Some(90)),
        ("91+", "91+ DTE", 91, None),
    ]
    .map(|(id, label, minimum, maximum)| Bucket {
        id: id.into(),
        label: label.into(),
        minimum,
        maximum,
    })
    .to_vec()
}

/// A requested maturity selection before it is resolved against a chain.
#[derive(Clone, Debug, PartialEq)]
pub enum Scope {
    All,
    Exact(String),
    Bucket(String),
    Range(Option<String>, Option<String>),
}

/// Read the stable query aliases accepted by the options endpoints.
pub fn query_scope(query: &HashMap<String, String>) -> Result<Scope> {
    let supplied = |keys: &[&str]| -> Vec<String> {
        keys.iter()
            .filter_map(|k| query.get(*k).filter(|v| !v.is_empty()).cloned())
            .collect()
    };
    let exact = supplied(&["expiration", "exact_expiry", "exact_expiration"]);
    let bucket = supplied(&["dte_bucket", "dte"]);
    let range = supplied(&["min_dte", "max_dte"]);
    let forms = [&exact, &bucket, &range]
        .iter()
        .filter(|v| !v.is_empty())
        .count();
    if forms > 1 || exact.len() > 1 || bucket.len() > 1 {
        return Err("DTE query cannot combine exact expiry, bucket, and range".into());
    }
    Ok(if let Some(value) = exact.into_iter().next() {
        Scope::Exact(value)
    } else if let Some(value) = bucket.into_iter().next() {
        Scope::Bucket(value)
    } else if !range.is_empty() {
        Scope::Range(query.get("min_dte").cloned(), query.get("max_dte").cloned())
    } else {
        Scope::All
    })
}

pub fn resolve(
    scope: &Scope,
    as_of: Stamp,
    calendar: &Calendar,
    buckets: &[Bucket],
) -> Result<Value> {
    let listed: Vec<Value> = buckets
        .iter()
        .map(|b| {
            json!({"id": b.id, "label": b.label,
                   "minimum_dte": b.minimum, "maximum_dte": b.maximum})
        })
        .collect();
    let base = |mode: &str, label: &str, minimum: i64, maximum: Option<i64>, bucket: Value| {
        json!({"mode": mode, "label": label, "minimum_dte": minimum, "maximum_dte": maximum,
               "expiration": null, "bucket": bucket, "market": calendar.market,
               "as_of": isoformat(as_of), "buckets": listed})
    };
    let all = || base("all", "All active expiries", 0, None, Value::Null);
    match scope {
        Scope::All => Ok(all()),
        Scope::Exact(exact) => {
            let at = calendar.expiration_utc(exact)?;
            let is_date = !exact.contains(['T', ' ']);
            Ok(
                json!({"mode": "exact_expiration", "label": format!("Expiry {exact}"),
                "minimum_dte": null, "maximum_dte": null, "expiration": exact,
                "exact_date": is_date.then_some(exact),
                "exact_at_utc": (!is_date).then(|| utc_offset(at)),
                "bucket": null, "market": calendar.market, "as_of": isoformat(as_of),
                "buckets": listed}),
            )
        }
        Scope::Bucket(id) if id.to_lowercase() == "all" => Ok(all()),
        Scope::Bucket(id) => {
            let row = buckets
                .iter()
                .find(|b| &b.id == id)
                .ok_or_else(|| format!("unknown dte bucket: {id}"))?;
            Ok(base(
                "bucket",
                &row.label,
                row.minimum,
                row.maximum,
                json!(row.id),
            ))
        }
        Scope::Range(minimum, maximum) => {
            let integer =
                |v: &Option<String>| match v.as_deref() {
                    None | Some("") => Ok(None),
                    Some(v) => v.trim().parse::<i64>().map(Some).map_err(|_| {
                        "custom DTE range must use integer min_dte/max_dte".to_string()
                    }),
                };
            let (minimum, maximum) = (integer(minimum)?.unwrap_or(0), integer(maximum)?);
            if minimum < 0 || maximum.is_some_and(|m| m < minimum) {
                return Err("custom DTE range is invalid".into());
            }
            let end = maximum.map_or("+".into(), |m| m.to_string());
            Ok(base(
                "range",
                &format!("{minimum}–{end} DTE"),
                minimum,
                maximum,
                Value::Null,
            ))
        }
    }
}

/// Filter to active contracts in one scope and return the audited metadata.
pub fn scope_chain(
    normalized: &Value,
    scope: &Scope,
    calendar: &Calendar,
    buckets: &[Bucket],
) -> Result<Value> {
    let timestamp = normalized["timestamp"]
        .as_str()
        .ok_or("normalized timestamp is required")?;
    let as_of =
        stamp(timestamp, None).map_err(|_| "DTE as_of timestamp must include a timezone")?;
    let resolved = resolve(scope, as_of, calendar, buckets)?;
    let options = rows(&normalized["options"]);
    let (minimum, maximum) = (
        resolved["minimum_dte"].as_i64().unwrap_or(0),
        resolved["maximum_dte"].as_i64(),
    );
    let (mut selected, mut active) = (Vec::new(), BTreeSet::new());
    let (mut expired, mut outside, mut malformed) = (0, 0, 0);
    for option in options {
        let expiration = string(&option["expiration"]);
        let Ok(info) = calendar.info(as_of, &expiration) else {
            malformed += 1;
            continue;
        };
        if !info.active {
            expired += 1;
            continue;
        }
        let in_scope = if resolved["mode"] == "exact_expiration" {
            if truthy(&resolved["exact_date"]) {
                resolved["exact_date"] == info.listed.to_string()
            } else {
                resolved["exact_at_utc"] == utc_offset(info.at.to_utc())
            }
        } else {
            info.calendar_dte >= minimum && maximum.is_none_or(|m| info.calendar_dte <= m)
        };
        if !in_scope {
            outside += 1;
            continue;
        }
        let bucket = buckets.iter().find(|b| b.contains(info.calendar_dte));
        let mut row = option.clone();
        row["calendar_dte"] = json!(info.calendar_dte);
        row["dte"] = json!(round(info.remaining_dte, 8));
        row["is_expired"] = json!(false);
        row["listed_expiry_date"] = json!(info.listed.to_string());
        row["expiry_at"] = json!(isoformat(info.at));
        row["dte_bucket"] = json!(bucket.map(|b| &b.id));
        selected.push(row);
        active.insert(expiration);
    }
    let mut metadata = resolved;
    metadata["status"] = json!(if selected.is_empty() {
        "UNAVAILABLE"
    } else {
        "AVAILABLE"
    });
    metadata["input_contract_count"] = json!(options.len());
    metadata["eligible_contract_count"] = json!(selected.len());
    metadata["active_expiration_count"] = json!(active.len());
    metadata["active_expirations"] = json!(active);
    metadata["excluded_expired_count"] = json!(expired);
    metadata["excluded_out_of_scope_count"] = json!(outside);
    metadata["malformed_expiration_count"] = json!(malformed);
    metadata["scope_applies_to"] = json!([
        "metrics",
        "exposure",
        "matrix",
        "signals",
        "summary",
        "options_intelligence",
        "levels",
        "export"
    ]);
    metadata["intraday_scope"] = json!("full_active_chain");
    metadata["historical_comparisons"] = json!({
        "status": "UNAVAILABLE_SCOPE_NOT_REPLAYED",
        "reason": "Historical snapshots are retained only for PIT eligibility; they are not retroactively re-bucketed by current DTE scope.",
    });
    let mut result = with_options(normalized, selected, Some(metadata));
    if !matches!(scope, Scope::All) {
        for key in ["trades", "enriched_trades", "open_close"] {
            if let Some(records) = normalized[key].as_array() {
                let filtered: Vec<_> = records
                    .iter()
                    .filter(|r| {
                        let Ok(info) = calendar.info(as_of, text(&r["expiration"], "")) else {
                            return false;
                        };
                        let meta = &result["dte_scope"];
                        info.active
                            && if meta["mode"] == "exact_expiration" {
                                if truthy(&meta["exact_date"]) {
                                    meta["exact_date"] == info.listed.to_string()
                                } else {
                                    meta["exact_at_utc"] == utc_offset(info.at.to_utc())
                                }
                            } else {
                                info.calendar_dte >= minimum
                                    && maximum.is_none_or(|m| info.calendar_dte <= m)
                            }
                    })
                    .collect();
                result[key] = json!(filtered);
            }
        }
    }
    Ok(result)
}

/// Copy a chain with replacement contracts without cloning the original ones.
pub fn with_options(normalized: &Value, options: Vec<Value>, scope: Option<Value>) -> Value {
    let mut out = serde_json::Map::new();
    let mut options = Some(options);
    for (key, value) in normalized.as_object().into_iter().flatten() {
        let value = if key == "options" {
            Value::Array(options.take().unwrap_or_default())
        } else {
            value.clone()
        };
        out.insert(key.clone(), value);
    }
    if let Some(options) = options {
        out.insert("options".into(), Value::Array(options));
    }
    if let Some(scope) = scope {
        out.insert("dte_scope".into(), scope);
    }
    Value::Object(out)
}

/// Observed totals per maturity bucket with field-level coverage.
pub fn summarize(
    normalized: &Value,
    exposure: &Value,
    calendar: &Calendar,
    buckets: &[Bucket],
) -> Result<Value> {
    let as_of = stamp(crate::py::text(&normalized["timestamp"], ""), None)?;
    let mut grouped: Vec<Vec<&Value>> = vec![Vec::new(); buckets.len()];
    for option in rows(&normalized["options"]) {
        let Ok(info) = calendar.info(as_of, &string(&option["expiration"])) else {
            continue;
        };
        if let Some(i) = buckets
            .iter()
            .position(|b| info.active && b.contains(info.calendar_dte))
        {
            grouped[i].push(option);
        }
    }
    let mut output = Vec::new();
    for (bucket, contracts) in buckets.iter().zip(grouped) {
        let expirations: BTreeSet<String> =
            contracts.iter().map(|c| string(&c["expiration"])).collect();
        let mut result = json!({
            "bucket": bucket.id, "label": bucket.label,
            "minimum_dte": bucket.minimum, "maximum_dte": bucket.maximum,
            "contract_count": contracts.len(), "expiration_count": expirations.len(),
            "expirations": expirations, "scope": "FULL_ACTIVE_CHAIN_CONTEXT",
            "status": if contracts.is_empty() { "EMPTY" } else { "AVAILABLE" }, "coverage": {},
            "iv_skew_aggregation": "PER_EXPIRY_ONLY_NO_CROSS_MATURITY_AVERAGE",
        });
        let mut partial = false;
        let mut coverage = |result: &mut Value, field: &str, eligible: i64, total: usize| {
            let status = if eligible == 0 {
                "UNAVAILABLE"
            } else if eligible == total as i64 {
                "AVAILABLE"
            } else {
                "PARTIAL"
            };
            partial |= status != "AVAILABLE"
                && ["open_interest", "volume", "net_gex_usd_per_pct"].contains(&field);
            result["coverage"][field] = json!({
                "eligible": eligible, "total": total,
                "ratio": (total > 0).then(|| eligible as f64 / total as f64), "status": status});
        };
        for side in [None, Some("call"), Some("put")] {
            let selected: Vec<_> = contracts
                .iter()
                .filter(|c| side.is_none_or(|s| c["type"] == s))
                .collect();
            for field in ["open_interest", "volume"] {
                let key = side.map_or(field.to_string(), |s| format!("{s}_{field}"));
                let values: Vec<f64> = selected
                    .iter()
                    .filter_map(|c| num(&c[field]).filter(|x| *x >= 0.0))
                    .collect();
                result[&key] = json!((!values.is_empty()).then(|| round(values.iter().sum(), 6)));
                coverage(&mut result, &key, values.len() as i64, selected.len());
            }
        }
        for field in ["net_gex_usd_per_pct", "absolute_gex_usd_per_pct"] {
            let observed: Vec<_> = rows(&exposure["per_expiration"])
                .iter()
                .filter(|r| {
                    r["expiration"]
                        .as_str()
                        .is_some_and(|e| expirations.contains(e))
                })
                .filter(|r| num(&r[field]).is_some())
                .collect();
            let eligible = observed
                .iter()
                .map(|r| {
                    r["contract_count"]
                        .as_i64()
                        .filter(|n| *n != 0)
                        .unwrap_or(1)
                        .max(0)
                })
                .sum();
            let total: f64 = observed.iter().filter_map(|r| num(&r[field])).sum();
            result[field] = json!((eligible != 0).then(|| round(total, 6)));
            coverage(&mut result, field, eligible, contracts.len());
        }
        if !contracts.is_empty() && partial {
            result["status"] = json!("PARTIAL");
        }
        output.push(result);
    }
    Ok(json!(output))
}
