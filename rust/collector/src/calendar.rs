use anyhow::{Context, Result, ensure};
use chrono::{DateTime, Datelike, NaiveDate, NaiveTime, TimeZone, Timelike, Utc};
use chrono_tz::America::New_York;
use serde::Deserialize;
use std::{
    collections::{BTreeMap, BTreeSet},
    path::Path,
};

pub type Stamp = DateTime<Utc>;
pub type Day = NaiveDate;

pub fn timestamp(text: &str) -> Result<Stamp> {
    Ok(DateTime::parse_from_rfc3339(text)?.with_timezone(&Utc))
}

// Keep microseconds and explicit UTC offsets compatible with Python datetime.isoformat.
pub fn iso(now: Stamp) -> String {
    let precision = if now.timestamp_subsec_micros() == 0 {
        chrono::SecondsFormat::Secs
    } else {
        chrono::SecondsFormat::Micros
    };
    now.to_rfc3339_opts(precision, false)
}

#[derive(Debug, Default, Deserialize)]
#[serde(default)]
pub struct Calendar {
    years_covered: BTreeSet<i32>,
    closed: BTreeSet<Day>,
    early_close: BTreeMap<Day, String>,
}

impl Calendar {
    pub fn load(root: &Path) -> Result<Self> {
        let raw = crate::files::read_json(&root.join("config/market_holidays.json"))?;
        let calendar: Self =
            serde_json::from_value(raw.get("US_EQUITY").context("Missing US calendar")?.clone())?;
        for value in calendar.early_close.values() {
            NaiveTime::parse_from_str(value, "%H:%M")?;
        }
        Ok(calendar)
    }

    pub fn session(&self, d: Day) -> bool {
        d.weekday().number_from_monday() <= 5 && !self.closed.contains(&d)
    }

    pub(crate) fn close_clock(&self, day: Day) -> NaiveTime {
        match self.early_close.get(&day) {
            Some(value) => NaiveTime::parse_from_str(value, "%H:%M").expect("validated on load"),
            None => NaiveTime::from_hms_opt(16, 0, 0).unwrap(),
        }
    }

    // As-of archives must have an explicit calendar. Scheduling keeps the original
    // weekday fallback outside configured holidays.
    pub fn close(&self, day: Day) -> Result<Stamp> {
        ensure!(
            self.years_covered.contains(&day.year()),
            "US session calendar does not cover {}",
            day.year()
        );
        Ok(New_York
            .from_local_datetime(&day.and_time(self.close_clock(day)))
            .single()
            .context("Ambiguous NY close")?
            .with_timezone(&Utc))
    }

    pub fn completed(&self, now: Stamp) -> Result<Day> {
        let local = now.with_timezone(&New_York);
        let mut day = local.date_naive();
        if local.time() < self.close_clock(day) {
            day = day.pred_opt().context("Date out of range")?;
        }
        while !self.session(day) {
            day = day.pred_opt().context("Date out of range")?;
        }
        Ok(day)
    }

    pub fn next(&self, mut day: Day) -> Result<Day> {
        loop {
            day = day.succ_opt().context("Date out of range")?;
            if self.session(day) {
                return Ok(day);
            }
        }
    }

    pub fn quote_slot(&self, now: Stamp) -> Option<String> {
        let local = now.with_timezone(&New_York);
        let day = local.date_naive();
        let minute = local.hour() * 60 + local.minute();
        let close = self.close_clock(day).num_seconds_from_midnight() / 60;
        if !self.session(day) || !(585..close).contains(&minute) {
            return None;
        }
        if minute >= close - 5 {
            Some(format!("{day}/last"))
        } else {
            Some(format!("{day}/{}", minute / 15))
        }
    }
}
