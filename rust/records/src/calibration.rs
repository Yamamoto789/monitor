use crate::{Output, Query, V, array, items, json, number, scalar, truth};
use chrono::{SecondsFormat, Utc};
use std::{
    collections::BTreeMap,
    fs::File,
    io::{self, BufRead, BufReader},
    path::Path,
};

#[derive(Default)]
struct Mean {
    sum: f64,
    count: usize,
}

impl Mean {
    fn push(&mut self, v: f64) {
        self.sum += v;
        self.count += 1;
    }
    fn value(&self) -> Option<f64> {
        (self.count > 0).then(|| self.sum / self.count as f64)
    }
}

#[derive(Default)]
struct Metrics {
    observations: usize,
    cover90: usize,
    cover50: usize,
    stale: usize,
    missing: usize,
    brier: Mean,
    errors: Mean,
}

impl Metrics {
    fn add(&mut self, row: &V, close: f64) {
        let inside = |key: &str| match array(&row[key]) {
            [lo, hi] => {
                number(lo).is_some_and(|v| v <= close) && number(hi).is_some_and(|v| close <= v)
            }
            _ => false,
        };
        self.observations += 1;
        self.cover90 += usize::from(inside("range_90"));
        self.cover50 += usize::from(inside("range_50"));
        self.stale += usize::from(truth(&row["quote_stale"]));
        self.missing += usize::from(truth(&row["chain_missing"]));
        if let Some(likely) = number(&row["most_likely_close"]) {
            self.errors.push((likely - close).abs());
        }
        for (key, p) in items(&row["touch_probabilities"]) {
            if let (Some(p), Some(outcome)) = (number(p), row["touch_outcomes"].get(key)) {
                self.brier
                    .push((p - u8::from(truth(outcome)) as f64).powi(2));
            }
        }
    }
    fn result(&self) -> V {
        let ratio = |n: usize| (self.observations > 0).then(|| n as f64 / self.observations as f64);
        let mut value = json!({
            "observations": self.observations,
            "range_90_coverage": ratio(self.cover90),
            "range_50_coverage": ratio(self.cover50),
            "touch_brier_score": self.brier.value(),
            "most_likely_close_mae": self.errors.value(),
            "stale_quote_ratio": ratio(self.stale),
            "missing_chain_ratio": ratio(self.missing),
        });
        if self.observations > 0 {
            value["targets"] = json!({
                "range_90_coverage": 0.90,
                "range_50_coverage": 0.50,
                "touch_brier_score": "lower_is_better",
            });
        }
        value
    }
}

pub fn calibrate_file(path: &Path) -> Output {
    let mut total = Metrics::default();
    let mut groups = BTreeMap::<String, Metrics>::new();
    let mut add = |row: &V| -> Result<(), String> {
        if !row.is_object() {
            return Err("calibration observation must be a JSON object".into());
        }
        if let Some(close) = number(&row["actual_close"]) {
            total.add(row, close);
            let key = match row.get("regime") {
                None => "unknown".into(),
                Some(V::Null) => "null".into(),
                Some(r) => scalar(r),
            };
            groups.entry(key).or_default().add(row, close);
        }
        Ok(())
    };
    match File::open(path) {
        Ok(file)
            if !path
                .extension()
                .is_some_and(|x| x.eq_ignore_ascii_case("jsonl")) =>
        {
            let document: V =
                serde_json::from_reader(BufReader::new(file)).map_err(|e| e.to_string())?;
            if document["schema_version"]
                .as_str()
                .is_some_and(|v| v.starts_with("forecast-observation/"))
            {
                add(&document)?;
            } else {
                let rows = if document.is_array() {
                    array(&document)
                } else {
                    array(&document["observations"])
                };
                for row in rows {
                    add(row)?;
                }
            }
        }
        Ok(file) => {
            for line in BufReader::new(file).lines() {
                let line = line.map_err(|e| e.to_string())?;
                if line.trim().is_empty() {
                    continue;
                }
                let row: V = serde_json::from_str(&line).map_err(|e| e.to_string())?;
                add(&row)?;
            }
        }
        Err(e) if e.kind() == io::ErrorKind::NotFound => {}
        Err(e) => return Err(e.to_string()),
    }
    let mut output = total.result();
    output["source_file"] = json!(path);
    output["by_regime"] = V::Object(
        groups
            .into_iter()
            .map(|(key, m)| (key, m.result()))
            .collect(),
    );
    Ok(output)
}

fn requested_scope(q: &Query) -> Output {
    let values = |keys: &[&str]| {
        keys.iter()
            .filter_map(|k| q.get(*k))
            .filter(|s| !s.is_empty())
            .collect::<Vec<_>>()
    };
    let exact = values(&["expiration", "exact_expiry", "exact_expiration"]);
    let bucket = values(&["dte_bucket", "dte"]);
    let range = !values(&["min_dte", "max_dte"]).is_empty();
    if exact.len() + bucket.len() + usize::from(range) > 1 {
        return Err("DTE query cannot combine exact expiry, bucket, and range".into());
    }
    Ok(if let Some(s) = exact.first() {
        json!({"expiration": s})
    } else if let Some(s) = bucket.first() {
        json!({"bucket": s})
    } else if range {
        json!({"min_dte": q.get("min_dte"), "max_dte": q.get("max_dte")})
    } else {
        V::Null
    })
}

pub(super) fn forecast(report: &V, q: &Query) -> Output {
    let requested = requested_scope(q)?;
    let outlook = &report["intraday_outlook"];
    if outlook["status"] != "available" {
        return Err("intraday_outlook is unavailable; no forecast can be recorded".into());
    }
    let mut probabilities = json!({});
    let mut levels = json!({});
    for (i, row) in array(&outlook["level_probabilities"]).iter().enumerate() {
        if row["already_touched_in_session"] == true {
            continue;
        }
        let kind = row
            .get("type")
            .map(scalar)
            .unwrap_or_else(|| "level".into());
        let key = format!("{kind}:{}:{i}", scalar(&row["price"]));
        probabilities[&key] = row
            .get("future_touch_probability")
            .unwrap_or(&row["touch_probability"])
            .clone();
        levels[&key] = json!({"type": row["type"], "label": row["label"], "price": row["price"]});
    }
    let quality = &report["data_quality"];
    Ok(json!({
        "schema_version": "forecast-observation/1.0",
        "instrument_id": report["instrument_id"],
        "symbol": report["symbol"],
        "forecast_timestamp": report["timestamp"],
        "recorded_at": Utc::now().to_rfc3339_opts(SecondsFormat::Micros, true),
        "spot_at_forecast": report["underlying_price"],
        "range_90": outlook["range_90"],
        "range_50": outlook["range_50"],
        "most_likely_close": outlook["most_likely_close"],
        "touch_probabilities": probabilities,
        "touch_levels": levels,
        "regime": outlook["simulation"].get("dealer_gamma_regime").cloned().unwrap_or(json!("unknown")),
        "quote_stale": truth(&quality["stale"]),
        "chain_missing": !truth(&quality["contract_count"]),
        "actual_close": null,
        "actual_post_forecast_high": null,
        "actual_post_forecast_low": null,
        "touch_outcomes": {},
        "settled_at": null,
        "forecast_scope": {
            "mode": "full_active_chain",
            "requested_structural_scope": requested,
            "label": "Forecast uses full active chain and nearest active expiry semantics."
        },
    }))
}

pub fn observation_from_report(report: &V) -> Output {
    let mut row = forecast(report, &Query::new())?;
    row.as_object_mut().unwrap().remove("forecast_scope");
    Ok(row)
}
