//! Common quote inversion for exchanges without published IV.
use super::normalize::{Stamp, cdf, instant, years};
use super::{Result, Value, config, digits, json, limit, number, rounded, transport};
use chrono::{NaiveDate, SecondsFormat};
use std::path::Path;

pub(super) mod hkex;
pub(super) mod sina;
pub(super) mod taifex;

pub(super) fn fetch(
    root: &Path,
    symbol: &str,
    source: &str,
    http: &impl transport::Transport,
) -> Result<Value> {
    match source {
        "taifex" => taifex::fetch(root, symbol, http),
        "hkex" => hkex::fetch(root, http),
        "sina" => sina::fetch(root, symbol, http),
        _ => Err("Unsupported source".into()),
    }
}

struct Inversion {
    spot: f64,
    market: &'static str,
    rate: f64,
    max_iv: f64,
    calendar: Value,
}

struct Quote<'a> {
    expiry: NaiveDate,
    strike: f64,
    kind: &'a str,
    bid: f64,
    ask: f64,
    volume: i64,
    oi: i64,
}

impl Inversion {
    fn new(root: &Path, spot: f64, market: &'static str, source: &str) -> Result<Self> {
        Ok(Self {
            spot,
            market,
            rate: config(root, "market_params.json")?[market]["risk_free_rate"]
                .as_f64()
                .ok_or("Missing rate")?,
            max_iv: limit(root, source)?,
            calendar: monitor_collector::files::read_optional(
                &root.join("config/market_holidays.json"),
            )
            .map_err(|_| "Invalid market calendar")?
            .unwrap_or_default(),
        })
    }

    fn option(&self, stamp: Stamp, quote: Quote<'_>) -> Result<Option<Value>> {
        let Quote {
            expiry,
            strike,
            kind,
            bid,
            ask,
            volume,
            oi,
        } = quote;
        if bid <= 0. || ask < bid || strike <= 0. {
            return Ok(None);
        }
        let expiry = expiry.to_string();
        let t = years(stamp, &expiry, self.market, false, &self.calendar)?;
        if t <= 0. {
            return Ok(None);
        }
        let mid = (bid + ask) / 2.;
        let discounted = strike * (-self.rate * t).exp();
        let price = |iv: f64| {
            let vol = iv * t.sqrt();
            let d1 = ((self.spot / strike).ln() + (self.rate + 0.5 * iv.powi(2)) * t) / vol;
            let d2 = d1 - vol;
            if kind == "call" {
                self.spot * cdf(d1) - discounted * cdf(d2)
            } else {
                discounted * cdf(-d2) - self.spot * cdf(-d1)
            }
        };
        let (mut low, mut high) = (1e-4, 5.);
        if mid <= price(low) || mid >= price(high) {
            return Ok(None);
        }
        for _ in 0..80 {
            let sigma = (low + high) / 2.;
            if price(sigma) < mid {
                low = sigma
            } else {
                high = sigma
            }
        }
        let iv = rounded((low + high) / 2., 6);
        if iv <= 0. || iv > self.max_iv {
            return Ok(None);
        }
        Ok(Some(
            json!({"expiration":expiry,"strike":strike,"type":kind,"bid":bid,"ask":ask,"mid":rounded(mid,6),
            "iv":iv,"iv_source":"adapter_bsm_inverted","volume":volume,"open_interest":oi,"greeks":{"delta":null}}),
        ))
    }
}

fn stamp(dt: Stamp) -> String {
    let format = if dt.timestamp_subsec_micros() > 0 {
        SecondsFormat::Micros
    } else {
        SecondsFormat::Secs
    };
    dt.to_rfc3339_opts(format, true)
}
