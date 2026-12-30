use crate::{V, items, json, number, round, truth};
use chrono::{DateTime, NaiveDate, NaiveDateTime, NaiveTime, TimeZone, Utc};
use chrono_tz::{America, Asia, Tz};
use std::collections::HashMap;

// Use the actual market close (including early closes), not midnight UTC.
fn instant(s: &str, tz: Tz, close: &str) -> Option<DateTime<Utc>> {
    if let Ok(stamp) = DateTime::parse_from_rfc3339(s) {
        return Some(stamp.with_timezone(&Utc));
    }
    let local = if let Ok(day) = NaiveDate::parse_from_str(s, "%Y-%m-%d") {
        if close == "24:00" {
            day.succ_opt()?.and_time(NaiveTime::MIN)
        } else {
            day.and_time(NaiveTime::parse_from_str(close, "%H:%M").ok()?)
        }
    } else {
        let s = s.replace(' ', "T");
        NaiveDateTime::parse_from_str(&s, "%Y-%m-%dT%H:%M:%S%.f")
            .or_else(|_| NaiveDateTime::parse_from_str(&s, "%Y-%m-%dT%H:%M"))
            .ok()?
    };
    Some(
        tz.from_local_datetime(&local)
            .earliest()?
            .with_timezone(&Utc),
    )
}

fn expired(latest: &V, expiry: &str, calendar: &V) -> Option<bool> {
    let market = latest["market"].as_str().filter(|v| !v.is_empty())?;
    let (tz, usual) = match market {
        "TW_EQUITY" => (Asia::Taipei, "13:30"),
        "HK_EQUITY" => (Asia::Hong_Kong, "16:00"),
        "CN_EQUITY" => (Asia::Shanghai, "15:00"),
        "JP_EQUITY" => (Asia::Tokyo, "15:30"),
        "KR_EQUITY" => (Asia::Seoul, "15:30"),
        "PRECIOUS_METAL_COMEX" => (America::Chicago, "13:30"),
        "CRYPTO" => (chrono_tz::UTC, "08:00"),
        _ => (America::New_York, "16:00"),
    };
    let close = calendar[market]["early_close"][expiry]
        .as_str()
        .unwrap_or(usual);
    let at = instant(latest["timestamp"].as_str()?, chrono_tz::UTC, "00:00")?;
    Some(at >= instant(expiry, tz, close)?)
}

// Contract observation metadata uses Python's six-significant-digit :g.
fn strike_key(value: f64) -> String {
    if value == 0. {
        return "0".into();
    }
    let scientific = format!("{value:.5e}");
    let (mantissa, exp) = scientific.split_once('e').unwrap();
    let exponent = exp.parse::<i32>().unwrap();
    if !(-4..6).contains(&exponent) {
        return format!(
            "{}e{exponent:+03}",
            mantissa.trim_end_matches('0').trim_end_matches('.')
        );
    }
    let s = format!("{:.*}", (5 - exponent) as usize, value);
    if s.contains('.') {
        s.trim_end_matches('0').trim_end_matches('.').into()
    } else {
        s
    }
}

fn missing<'a>(r: &'a V, expiry: &str, strike: f64, side: &str, cal: &V) -> &'a str {
    let mut meta = &r["provenance"]["source_metadata"];
    if !truth(meta) {
        meta = &r["context"]["source_metadata"]
    }
    let key = format!("{expiry}|{}|{side}", strike_key(strike));
    match meta["contract_observation_status"][key].as_str() {
        Some(s @ ("filtered" | "not_listed" | "missing_from_snapshot" | "expired")) => s,
        _ if expired(r, expiry, cal) == Some(true) => "expired",
        _ => "missing_from_snapshot",
    }
}

fn zone(side: &str, strike: f64, spot: f64, deep: f64) -> &'static str {
    if spot == 0. {
        return "";
    }
    if spot < 0. {
        return "UNKNOWN";
    }
    let m = strike / spot;
    let distance = if side == "call" { m - 1. } else { 1. - m };
    if (0.98..=1.02).contains(&m) {
        "ATM"
    } else if distance < 0. {
        "ITM"
    } else if distance >= deep {
        "DEEP_OTM"
    } else {
        "OTM"
    }
}

type Key<'a> = (&'a str, u64, &'static str);
fn open_interest(r: &V) -> HashMap<Key<'_>, f64> {
    let mut out = HashMap::new();
    for (expiry, row) in items(&r["matrix"]["values"]["open_interest"]) {
        for (strike, cell) in items(row) {
            let Some(k) = strike.parse::<f64>().ok().filter(|x| x.is_finite()) else {
                continue;
            };
            let bits = if k == 0. { 0 } else { k.to_bits() };
            for side in ["call", "put"] {
                if let Some(v) = number(&cell[side]) {
                    out.insert((expiry.as_str(), bits, side), v);
                }
            }
        }
    }
    out
}

pub(super) fn deep_puts(r: &V, threshold: f64) -> Option<f64> {
    let spot = number(&r["underlying_price"]).filter(|s| *s != 0.)?;
    // A provider may use both "100" and "100.0" for the same contract.
    // Collapse identical strike keys before counting the latest observed OI.
    let mut total = 0.;
    let mut strikes = HashMap::new();
    for (_, row) in items(&r["matrix"]["values"]["open_interest"]) {
        strikes.clear();
        for (strike, cell) in items(row) {
            if let Ok(k) = strike.parse::<f64>()
                && k.is_finite()
                && k / spot <= 1. - threshold
                && let Some(oi) = number(&cell["put"])
            {
                let key = if k == 0. { 0 } else { k.to_bits() };
                total += oi - strikes.insert(key, oi).unwrap_or(0.);
            }
        }
    }
    Some(total)
}

struct Change<'a> {
    expiry: &'a str,
    strike: f64,
    side: &'static str,
    before: Option<f64>,
    after: Option<f64>,
    delta: Option<f64>,
}

impl Change<'_> {
    fn rank(&self) -> f64 {
        self.delta.map(f64::abs).unwrap_or(-1.)
    }

    fn to_json(&self, latest: &V, deep: f64, cal: &V) -> V {
        let status = match (self.before, self.after) {
            (None, Some(_)) => "newly_observed",
            (_, None) => missing(latest, self.expiry, self.strike, self.side, cal),
            (_, Some(0.)) => "observed_zero",
            _ => "observed",
        };
        let spot = number(&latest["underlying_price"]).unwrap_or(0.);
        json!({
            "expiration": self.expiry,
            "strike": self.strike,
            "type": self.side,
            "zone": zone(self.side,self.strike,spot,deep),
            "oi_before": self.before.map(|v| round(v,2)),
            "oi_after": self.after.map(|v| round(v,2)),
            "change": self.delta,
            "observation_status": status,
        })
    }
}

pub(super) fn changes(old: &V, new: &V, limit: usize, deep: f64, cal: &V) -> Vec<V> {
    let a = open_interest(old);
    let b = open_interest(new);
    let mut rows = vec![];
    for key @ &(expiry, bits, side) in a.keys().chain(b.keys().filter(|k| !a.contains_key(*k))) {
        let before = a.get(key).copied();
        let after = b.get(key).copied();
        if before == after {
            continue;
        }
        rows.push(Change {
            expiry,
            strike: f64::from_bits(bits),
            side,
            before,
            after,
            delta: before.zip(after).map(|(x, y)| round(y - x, 2)),
        });
    }
    // Only the selected rows need expiry conversion, status lookup or JSON allocation.
    let order = |x: &Change, y: &Change| {
        y.rank()
            .total_cmp(&x.rank())
            .then_with(|| x.expiry.cmp(y.expiry))
            .then_with(|| x.strike.total_cmp(&y.strike))
            .then_with(|| x.side.cmp(y.side))
    };
    if rows.len() > limit {
        rows.select_nth_unstable_by(limit, order);
        rows.truncate(limit);
    }
    rows.sort_unstable_by(order);
    rows.iter().map(|row| row.to_json(new, deep, cal)).collect()
}
