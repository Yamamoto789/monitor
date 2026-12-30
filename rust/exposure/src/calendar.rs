use crate::{Result, config};
use chrono::{DateTime, Datelike, NaiveDate, NaiveTime, SecondsFormat, Utc};
use chrono_tz::America::New_York;
use serde::Deserialize;
use std::{
    collections::{HashMap, HashSet},
    path::Path,
};

pub(crate) fn utc_string(value: DateTime<Utc>) -> String {
    value.to_rfc3339_opts(
        if value.timestamp_subsec_micros() == 0 {
            SecondsFormat::Secs
        } else {
            SecondsFormat::Micros
        },
        true,
    )
}

pub(crate) fn elapsed(to: DateTime<Utc>, from: DateTime<Utc>) -> f64 {
    (to.timestamp_micros() - from.timestamp_micros()).max(0) as f64 / 1e6
}

#[derive(Default, Deserialize)]
#[serde(default)]
pub(crate) struct Calendar {
    closed: HashSet<String>,
    early_close: HashMap<String, String>,
}

impl Calendar {
    pub fn load(root: &Path) -> Result<Self> {
        if !root.join("config/market_holidays.json").exists() {
            return Ok(Self::default());
        }
        Ok(
            config::<HashMap<String, Self>>(root, "market_holidays.json")?
                .remove("US_EQUITY")
                .unwrap_or_default(),
        )
    }

    fn close(&self, day: NaiveDate) -> Result<NaiveTime> {
        let time = self
            .early_close
            .get(&day.to_string())
            .map_or("16:00", String::as_str);
        NaiveTime::parse_from_str(time, "%H:%M").map_err(|e| e.to_string())
    }

    pub fn is_session(&self, day: NaiveDate) -> bool {
        day.weekday().number_from_monday() <= 5 && !self.closed.contains(&day.to_string())
    }

    pub fn last_session(&self, now: DateTime<Utc>) -> Result<NaiveDate> {
        let local = now.with_timezone(&New_York);
        let mut day = local.date_naive();
        if local.time() < self.close(day)? {
            day = day.pred_opt().ok_or("Invalid session date")?;
        }
        while !self.is_session(day) {
            day = day.pred_opt().ok_or("Invalid session date")?;
        }
        Ok(day)
    }

    pub fn tenor(&self, root: &str, expiry: NaiveDate, observed: DateTime<Utc>) -> Result<f64> {
        let time = if root == "SPX" {
            NaiveTime::from_hms_opt(9, 30, 0).unwrap()
        } else {
            self.close(expiry)?
        };
        let end = expiry
            .and_time(time)
            .and_local_timezone(New_York)
            .earliest()
            .ok_or("Invalid SPX settlement time")?
            .to_utc();
        Ok(elapsed(end, observed) / 31_536_000.0)
    }
}
