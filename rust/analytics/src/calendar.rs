//! Exchange sessions, option settlement instants and ACT/365 time.
use crate::Result;
use crate::py::{round, truthy};
use chrono::{
    DateTime, Datelike, Days, FixedOffset, NaiveDate, NaiveDateTime, NaiveTime, Offset, TimeZone,
    Utc,
};
use chrono_tz::Tz;
use serde_json::{Value, json};
use std::{cell::RefCell, collections::HashMap, path::Path};

pub const MINUTES_PER_YEAR: f64 = 365.0 * 24.0 * 60.0;
const SECONDS_PER_YEAR: f64 = MINUTES_PER_YEAR * 60.0;

/// An aware instant that remembers the offset it was written with.
pub type Stamp = DateTime<FixedOffset>;

struct Spec {
    zone: Tz,
    open: &'static str,
    close: &'static str,
    expiry: Option<&'static str>,
}

fn spec(market: &str) -> Spec {
    let (zone, open, close, expiry) = match market {
        "TW_EQUITY" => (Tz::Asia__Taipei, "08:45", "13:45", Some("13:30")),
        "HK_EQUITY" => (Tz::Asia__Hong_Kong, "09:30", "16:00", None),
        "CN_EQUITY" => (Tz::Asia__Shanghai, "09:30", "15:00", None),
        "JP_EQUITY" => (Tz::Asia__Tokyo, "09:00", "15:30", None),
        "KR_EQUITY" => (Tz::Asia__Seoul, "09:00", "15:30", None),
        "PRECIOUS_METAL_COMEX" => (Tz::America__Chicago, "08:20", "13:30", None),
        "CRYPTO" => (Tz::UTC, "00:00", "24:00", Some("08:00")),
        _ => (Tz::America__New_York, "09:30", "16:00", Some("16:00")),
    };
    Spec {
        zone,
        open,
        close,
        expiry,
    }
}

fn clock(value: &str) -> Result<NaiveTime> {
    if value == "24:00" {
        return Ok(NaiveTime::MIN);
    }
    NaiveTime::parse_from_str(value, "%H:%M").map_err(|e| format!("invalid session clock: {e}"))
}

fn iso_time(value: &str) -> Option<NaiveTime> {
    let (whole, fraction) = value
        .split_once('.')
        .map_or((value, None), |(a, b)| (a, Some(b)));
    let parts: Vec<u32> = whole
        .split(':')
        .map(|p| (p.len() == 2).then(|| p.parse().ok()).flatten())
        .collect::<Option<_>>()?;
    let micros = match fraction {
        None => 0,
        Some(f) if parts.len() == 3 && f.len() == 3 => f.parse::<u32>().ok()? * 1000,
        Some(f) if parts.len() == 3 && f.len() == 6 => f.parse().ok()?,
        _ => return None,
    };
    let part = |i| parts.get(i).copied().unwrap_or(0);
    (parts.len() <= 3)
        .then(|| NaiveTime::from_hms_micro_opt(part(0), part(1), part(2), micros))
        .flatten()
}

/// `datetime.fromisoformat(value.replace("Z", "+00:00"))`.
fn iso(value: &str) -> Result<(NaiveDateTime, Option<FixedOffset>)> {
    let invalid = || format!("Invalid isoformat string: '{value}'");
    let normalized = value.replace('Z', "+00:00");
    let parse = || -> Option<(NaiveDateTime, Option<FixedOffset>)> {
        let date = NaiveDate::parse_from_str(normalized.get(..10)?, "%Y-%m-%d").ok()?;
        if normalized.len() == 10 {
            return Some((date.and_time(NaiveTime::MIN), None));
        }
        let mut tail = normalized.get(10..)?.chars();
        tail.next()?;
        let tail = tail.as_str();
        let Some(at) = tail.find(['+', '-']) else {
            return Some((date.and_time(iso_time(tail)?), None));
        };
        let offset = iso_time(&tail[at + 1..])?;
        let seconds = offset.signed_duration_since(NaiveTime::MIN).num_seconds() as i32;
        let signed = if tail[at..].starts_with('-') {
            -seconds
        } else {
            seconds
        };
        Some((
            date.and_time(iso_time(&tail[..at])?),
            Some(FixedOffset::east_opt(signed)?),
        ))
    };
    parse().ok_or_else(invalid)
}

fn in_zone(local: NaiveDateTime, zone: Tz) -> Stamp {
    let resolved = zone
        .from_local_datetime(&local)
        .earliest()
        .unwrap_or_else(|| {
            // A spring-forward gap keeps the offset that applied before the change.
            let before = local - chrono::Duration::hours(3);
            let offset = zone.offset_from_utc_datetime(&before).fix();
            (local - offset).and_utc().with_timezone(&zone)
        });
    resolved.fixed_offset()
}

/// Parse an instant, using `zone` only for values without an offset.
pub fn stamp(value: &str, zone: Option<&str>) -> Result<Stamp> {
    match iso(value)? {
        (local, Some(offset)) => offset
            .from_local_datetime(&local)
            .single()
            .ok_or_else(|| "Invalid timestamp".into()),
        (local, None) => {
            let zone = zone
                .ok_or("timezone-naive source timestamp requires source_timezone")?
                .parse::<Tz>()
                .map_err(|e| e.to_string())?;
            Ok(in_zone(local, zone))
        }
    }
}

pub fn isoformat(value: Stamp) -> String {
    let format = if value.timestamp_subsec_micros() == 0 {
        "%Y-%m-%dT%H:%M:%S%:z"
    } else {
        "%Y-%m-%dT%H:%M:%S%.6f%:z"
    };
    value.format(format).to_string()
}

pub fn utc_offset(value: DateTime<Utc>) -> String {
    isoformat(value.fixed_offset())
}

pub fn utc_z(value: DateTime<Utc>) -> String {
    utc_offset(value).replace("+00:00", "Z")
}

/// `_aware_iso`: normalize text or an epoch to a UTC `Z` instant.
pub fn aware_iso(value: &Value, zone: Option<&str>) -> Result<Option<String>> {
    match value {
        Value::Null => Ok(None),
        Value::String(s) if s.is_empty() => Ok(None),
        Value::String(s) => Ok(Some(utc_z(stamp(s, zone)?.to_utc()))),
        Value::Number(n) => {
            let n = n.as_f64().unwrap_or(0.0);
            let seconds = if n > 10_000_000_000.0 { n / 1000.0 } else { n };
            DateTime::from_timestamp_micros((seconds * 1e6).round_ties_even() as i64)
                .map(|t| Some(utc_z(t)))
                .ok_or_else(|| "Invalid timestamp".into())
        }
        _ => Err("Invalid timestamp".into()),
    }
}

struct Override {
    closed: bool,
    close: Option<String>,
    source: Value,
    source_url: Value,
    covered: bool,
}

#[derive(Clone, Copy)]
struct Expiry {
    at: Stamp,
    listed: NaiveDate,
}

pub struct ExpiryInfo {
    pub at: Stamp,
    pub listed: NaiveDate,
    pub calendar_dte: i64,
    pub remaining_dte: f64,
    pub active: bool,
}

/// Session rules for one market.
pub struct Calendar {
    pub market: String,
    spec: Spec,
    holidays: Value,
    cache: RefCell<HashMap<String, Result<Expiry>>>,
}

impl Calendar {
    pub fn load(root: &Path, market: &str) -> Result<Self> {
        let path = root.join("config/market_holidays.json");
        let mut all = if path.exists() {
            crate::config(root, "market_holidays.json")?
        } else {
            Value::Null
        };
        Ok(Self {
            market: market.into(),
            spec: spec(market),
            holidays: all.get_mut(market).map(Value::take).unwrap_or_default(),
            cache: RefCell::default(),
        })
    }

    pub fn local(&self, at: DateTime<Utc>) -> NaiveDateTime {
        at.with_timezone(&self.spec.zone).naive_local()
    }

    fn overrides(&self, day: NaiveDate) -> Override {
        let (iso, calendar) = (day.to_string(), &self.holidays);
        let listed = |key: &str, item: Value| crate::py::rows(&calendar[key]).contains(&item);
        Override {
            closed: listed("closed", json!(iso)),
            close: calendar["early_close"][&iso].as_str().map(Into::into),
            covered: listed("years_covered", json!(day.year())),
            source: calendar["source"].clone(),
            source_url: calendar["source_url"].clone(),
        }
    }

    fn expiry(&self, expiration: &str) -> Result<Expiry> {
        if let Some(hit) = self.cache.borrow().get(expiration) {
            return hit.clone();
        }
        let result = self.resolve_expiry(expiration);
        self.cache
            .borrow_mut()
            .insert(expiration.into(), result.clone());
        result
    }

    fn resolve_expiry(&self, expiration: &str) -> Result<Expiry> {
        let zone = self.spec.zone;
        let at = if expiration.contains(['T', ' ']) {
            match iso(expiration)? {
                (local, Some(offset)) => offset
                    .from_local_datetime(&local)
                    .single()
                    .ok_or("Invalid expiration")?,
                (local, None) => in_zone(local, zone),
            }
        } else {
            let (local, _) = iso(expiration)?;
            if expiration.len() != 10 {
                return Err(format!("Invalid isoformat string: '{expiration}'"));
            }
            let mut day = local.date();
            let close = self
                .overrides(day)
                .close
                .filter(|c| !c.is_empty())
                .unwrap_or_else(|| self.spec.expiry.unwrap_or(self.spec.close).into());
            if close == "24:00" {
                day = day
                    .checked_add_days(Days::new(1))
                    .ok_or("Invalid expiration")?;
            }
            in_zone(day.and_time(clock(&close)?), zone)
        };
        Ok(Expiry {
            at,
            listed: at.with_timezone(&zone).date_naive(),
        })
    }

    pub fn expiration_utc(&self, expiration: &str) -> Result<DateTime<Utc>> {
        Ok(self.expiry(expiration)?.at.to_utc())
    }

    pub fn listed_date(&self, expiration: &str) -> Result<NaiveDate> {
        Ok(self.expiry(expiration)?.listed)
    }

    /// ACT/365 years to settlement. Date-only SPX contracts settle at 09:30.
    pub fn years(&self, now: DateTime<Utc>, expiration: &str, root: &Value) -> Result<f64> {
        let mut expiry = self.expiry(expiration)?;
        if root == "SPX" && self.market == "US_EQUITY" && expiration.len() == 10 {
            let morning = NaiveTime::from_hms_opt(9, 30, 0).unwrap_or_default();
            expiry.at = in_zone(expiry.listed.and_time(morning), self.spec.zone);
        }
        let micros = expiry.at.timestamp_micros() - now.timestamp_micros();
        Ok((micros as f64 / 1e6).max(0.0) / SECONDS_PER_YEAR)
    }

    pub fn info(&self, now: Stamp, expiration: &str) -> Result<ExpiryInfo> {
        let expiry = self.expiry(expiration)?;
        let years = self.years(now.to_utc(), expiration, &Value::Null)?;
        Ok(ExpiryInfo {
            at: expiry.at.with_timezone(now.offset()),
            listed: expiry.listed,
            calendar_dte: (expiry.listed - self.local(now.to_utc()).date()).num_days(),
            remaining_dte: years * 365.0,
            active: years > 0.0,
        })
    }

    pub fn session_status(&self, now: DateTime<Utc>) -> Result<Value> {
        let zone = self.spec.zone;
        let local = self.local(now);
        let day = local.date();
        let minutes_until = |end: NaiveDateTime| {
            let micros = (end - local).num_microseconds().unwrap_or(0);
            (micros as f64 / 1e6 / 60.0).max(0.0)
        };
        if self.market == "CRYPTO" {
            let next = day
                .checked_add_days(Days::new(1))
                .ok_or("Invalid session")?;
            let close = next.and_time(NaiveTime::MIN);
            let minutes = round(minutes_until(close), 2);
            return Ok(json!({
                "state": "open",
                "timezone": zone.name(),
                "session_date": day.to_string(),
                "minutes_to_close": minutes,
                "wall_clock_minutes_to_close": minutes,
                "scheduled_close_at": utc_z(in_zone(close, zone).to_utc()),
                "regular_session_minutes": 1440,
                "calendar_limit": "24/7 market; daily boundary uses 00:00 UTC",
            }));
        }
        let overrides = self.overrides(day);
        let close_clock = overrides
            .close
            .clone()
            .filter(|c| !c.is_empty())
            .unwrap_or_else(|| self.spec.close.into());
        let opened = day.and_time(clock(self.spec.open)?);
        let closed = day.and_time(clock(&close_clock)?);
        let regular = (day.and_time(clock(self.spec.close)?) - opened).num_minutes();
        let scheduled = (closed - opened).num_minutes();
        let (state, minutes, wall) = if overrides.closed {
            ("holiday", 0.0, 0.0)
        } else if day.weekday().number_from_monday() > 5 {
            ("weekend", 0.0, 0.0)
        } else if local < opened {
            ("pre_market", scheduled as f64, minutes_until(closed))
        } else if local >= closed {
            ("closed", 0.0, 0.0)
        } else {
            ("open", minutes_until(closed), minutes_until(closed))
        };
        let covered = |v: &Value| {
            if overrides.covered {
                v.clone()
            } else {
                Value::Null
            }
        };
        Ok(json!({
            "state": state,
            "timezone": zone.name(),
            "session_date": day.to_string(),
            "minutes_to_close": round(minutes, 2),
            "wall_clock_minutes_to_close": round(wall, 2),
            "scheduled_close_at": utc_z(in_zone(closed, zone).to_utc()),
            "regular_session_minutes": regular,
            "scheduled_session_minutes": scheduled,
            "scheduled_close": close_clock,
            "calendar_source": covered(&overrides.source),
            "calendar_source_url": covered(&overrides.source_url),
            "calendar_limit": if overrides.covered {
                format!("Official configured schedule for {}", day.year())
            } else {
                "Regular session model; this year is not covered by the configured official holiday schedule".into()
            },
        }))
    }
}

/// Remaining tradable time on the option-expiry clock.
pub fn session_horizon(status: &Value) -> Value {
    let (key, scope) = if status["state"] == "pre_market" {
        ("scheduled_session_minutes", "scheduled_open_to_close")
    } else {
        ("wall_clock_minutes_to_close", "snapshot_to_scheduled_close")
    };
    let minutes = status[key].as_f64().unwrap_or(0.0).max(0.0);
    json!({
        "years": minutes / MINUTES_PER_YEAR,
        "minutes": minutes,
        "day_count": "ACT/365",
        "scope": scope,
        "intraday_variance_curve": "not_calibrated",
        "note": "Uses the same ACT/365 time unit as option expiry; no empirical open/close or overnight variance seasonality is assumed.",
    })
}

pub fn source_zone(raw: &Value, metadata: &Value) -> Option<String> {
    [
        &raw["source_timezone"],
        &metadata["source_timezone"],
        &metadata["timezone"],
    ]
    .into_iter()
    .find(|v| truthy(v))
    .and_then(|v| v.as_str().map(Into::into))
}
