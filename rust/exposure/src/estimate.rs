//! Partial SPX estimate from an IV surface and independent OCC series.
use crate::{Calendar, Exposure, Result, calendar::utc_string, config, gamma::gamma, us_market};
use chrono::{DateTime, NaiveDate, Utc};
use chrono_tz::America::New_York;
use serde::Deserialize;
use serde_json::{Value, json};
use std::{
    collections::{BTreeMap, HashMap},
    path::Path,
};

#[derive(Deserialize)]
pub(crate) struct Surface {
    symbol: String,
    spot: f64,
    as_of: DateTime<Utc>,
    grid_size: usize,
    tenors: Vec<f64>,
    moneyness: Vec<f64>,
    iv: Vec<Vec<f64>>,
}

impl Surface {
    pub fn parse(text: &str, now: DateTime<Utc>, cal: &Calendar) -> Result<Self> {
        let s: Self = serde_json::from_str(text).map_err(|_| "Invalid SPX surface response")?;
        if s.symbol != "SPX" || s.spot <= 0.0 {
            return Err("Expected SPX surface with positive spot".into());
        }
        let session = s.as_of.with_timezone(&New_York).date_naive();
        if s.as_of > now || !cal.is_session(session) || session < cal.last_session(now)? {
            return Err("SPX surface is stale or outside a trading day".into());
        }
        let n = s.grid_size;
        if !(2..=512).contains(&n) {
            return Err("Invalid surface grid size".into());
        }
        for axis in [&s.tenors, &s.moneyness] {
            if axis.len() != n || axis.windows(2).any(|pair| pair[0] >= pair[1]) {
                return Err("Invalid surface axis".into());
            }
        }
        if s.tenors[0] <= 0.0
            || s.iv.len() != n
            || s.iv
                .iter()
                .any(|r| r.len() != n || r.iter().any(|v| *v <= 0.0 || *v > 5.0))
        {
            return Err("Invalid surface IV data".into());
        }
        Ok(s)
    }

    fn interpolate(&self, years: f64, log_strike: f64) -> Option<f64> {
        fn bracket(axis: &[f64], x: f64) -> Option<(usize, f64)> {
            if !(axis[0]..=axis[axis.len() - 1]).contains(&x) {
                return None;
            }
            let i = (axis.partition_point(|v| *v <= x) - 1).min(axis.len() - 2);
            Some((i, (x - axis[i]) / (axis[i + 1] - axis[i])))
        }
        let (i, t) = bracket(&self.tenors, years)?;
        let (j, k) = bracket(&self.moneyness, log_strike)?;
        let row = |r: &[f64]| (1.0 - k) * r[j] + k * r[j + 1];
        Some((1.0 - t) * row(&self.iv[i]) + t * row(&self.iv[i + 1]))
    }
}

pub(crate) struct Report {
    pub summary: Value,
    pub by_expiry: BTreeMap<String, Vec<Value>>,
}

impl Report {
    pub fn select(&self, expiry: Option<&String>) -> Result<Value> {
        let mut result = self.summary.clone();
        if !self.by_expiry.is_empty() {
            result["expirations"] = json!(self.by_expiry.keys().collect::<Vec<_>>());
            if let Some(key) = expiry {
                let rows = self
                    .by_expiry
                    .get(key)
                    .ok_or("Expiration not present in the OCC report")?;
                result["expiration"] = json!(key);
                result["series"] = Value::Array(rows.clone());
            }
        }
        Ok(result)
    }
}

pub(crate) fn estimate(
    root: &Path,
    cal: &Calendar,
    now: DateTime<Utc>,
    surface: Option<&Surface>,
    oi: &Value,
) -> Result<Report> {
    let day = cal.last_session(now)?;
    if oi["symbol"] != "SPX"
        || oi["source"] != "OCC Series Search"
        || oi["excluded_expirations_through"] != day.to_string()
    {
        return Err("OCC report does not match the latest completed session".into());
    }
    let rate = us_market(root)?.risk_free_rate;
    let multiplier = config::<Exposure>(root, "exposure_params.json")?.multiplier()?;
    let mut tenors = HashMap::new();
    let mut total = 0u64;
    let mut used = 0u64;
    let mut count = 0usize;
    let mut call_gex = 0.0;
    let mut put_gex = 0.0;
    let mut nearest: Option<NaiveDate> = None;
    let mut by_expiry: BTreeMap<String, Vec<Value>> = BTreeMap::new();
    const BAD: &str = "Invalid OCC contract series";
    let series = oi["series"].as_array().ok_or(BAD)?;
    for row in series {
        let symbol = row["root"].as_str().ok_or(BAD)?;
        let strike = row["strike"].as_f64().ok_or(BAD)?;
        let expiry: NaiveDate = row["expiration"]
            .as_str()
            .ok_or(BAD)?
            .parse()
            .map_err(|_| BAD)?;
        let calls = row["call_oi"].as_u64().ok_or(BAD)?;
        let puts = row["put_oi"].as_u64().ok_or(BAD)?;
        if !matches!(symbol, "SPX" | "SPXW") || expiry <= day || strike <= 0.0 {
            return Err(BAD.into());
        }
        let open = calls.checked_add(puts).ok_or(BAD)?;
        total = total.checked_add(open).ok_or(BAD)?;
        let mut iv = None;
        let mut g = None;
        let mut net = None;
        if let Some(s) = surface {
            let t = match tenors.entry((symbol, expiry)) {
                std::collections::hash_map::Entry::Occupied(e) => *e.get(),
                std::collections::hash_map::Entry::Vacant(e) => {
                    *e.insert(cal.tenor(symbol, expiry, s.as_of)?)
                }
            };
            iv = s.interpolate(t, (strike / s.spot).ln());
            if let Some(vol) = iv {
                let gamma = gamma(s.spot, strike, t, vol, rate, false);
                g = Some(gamma);
                let unit = gamma * multiplier * s.spot.powi(2) * 0.01;
                net = Some((unit * (calls as f64 - puts as f64)).round_ties_even() as i64);
                if open > 0 {
                    call_gex += unit * calls as f64;
                    put_gex += unit * puts as f64;
                    count += 1;
                    used += open;
                    nearest = Some(nearest.unwrap_or(expiry).min(expiry));
                }
            }
        }
        by_expiry
            .entry(expiry.to_string())
            .or_default()
            .push(json!({
                "root":symbol,"strike":strike,"call_oi":calls,"put_oi":puts,
                "estimated_iv":iv,"estimated_gamma":g,"estimated_gex_usd_per_pct":net,
            }));
    }
    if total == 0 || (surface.is_some() && !(call_gex > 0.0 && put_gex > 0.0)) {
        return Err("No two-sided GEX coverage inside the SPX surface".into());
    }
    for rows in by_expiry.values_mut() {
        rows.sort_by(|a, b| {
            a["strike"]
                .as_f64()
                .partial_cmp(&b["strike"].as_f64())
                .unwrap()
                .then(a["root"].as_str().cmp(&b["root"].as_str()))
        });
    }
    let summary = json!({
        "symbol":"SPX","status":"PARTIAL","kind":if surface.is_some() {"MODEL_ESTIMATE"} else {"OI_ONLY"},
        "quote_chain":false,"model":"heuristic_dealer_long_call_short_put","rate":rate,"dividend_yield":0.0,
        "spot":surface.map(|s|s.spot),"surface_source":"FlashAlpha",
        "surface_as_of":surface.map(|s|utc_string(s.as_of).replace('Z',"+00:00")),
        "grid_size":surface.map(|s|s.grid_size),"oi_source":oi["source"],"oi_settlement_date":oi["settlement_date"],
        "excluded_expirations_through":day.to_string(),"nearest_included_expiry":nearest.map(|x|x.to_string()),
        "series_used":count,"series_total":series.len(),"oi_used":used,"oi_total":total,
        "oi_coverage":used as f64/total as f64,
        "estimated_gex_usd_per_pct":surface.map(|_|(call_gex-put_gex).round_ties_even() as i64)
    });
    Ok(Report { summary, by_expiry })
}
