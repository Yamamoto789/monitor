use super::*;
use chrono::{Days, Months, NaiveDate, NaiveTime, SecondsFormat, Weekday};
use chrono_tz::{America::New_York, Tz};

pub(super) fn load(root: &Path) -> Result<V> {
    let raw = std::fs::read(root.join("config/cftc_release_calendar.json"))
        .map_err(|_| "CFTC release calendar unavailable")?;
    let cal: V = serde_json::from_slice(&raw).map_err(|_| "Invalid CFTC release calendar")?;
    if cal["schema_version"] != "cftc-release-calendar/1.0" {
        return Err("unsupported CFTC release calendar schema".into());
    }
    date(s(&cal["semiweekly_start"]))?;
    Ok(cal)
}
fn date(raw: &str) -> Result<NaiveDate> {
    raw.parse::<NaiveDate>()
        .ok()
        .filter(|day| day.year() > 0 && raw.len() == 10 && day.to_string() == raw)
        .ok_or_else(|| format!("Invalid isoformat string: '{raw}'"))
}
pub(super) fn cftc(day: &str, cal: &V) -> Result<(String, String, &'static str)> {
    let observed = date(day)?;
    let (release, quality) = if let Some(value) = cal["exceptions"][day].as_str() {
        (date(value)?, "ACTUAL_CALENDAR")
    } else {
        for window in a(&cal["protected_exception_windows"]) {
            if observed >= date(s(&window["start"]))? && observed <= date(s(&window["end"]))? {
                return Err(format!("CFTC protected exception date is unmapped: {day}"));
            }
        }
        let days = match (day >= s(&cal["semiweekly_start"]), observed.weekday()) {
            (true, Weekday::Mon | Weekday::Wed) => 2,
            (false, Weekday::Tue) => 3,
            _ => {
                return Err(format!(
                    "CFTC observation requires an explicit release mapping: {day}"
                ));
            }
        };
        (
            observed
                .checked_add_days(Days::new(days))
                .ok_or("Invalid release date")?,
            "OFFICIAL_RULE",
        )
    };
    let time = cal["normal_release_time"]
        .as_str()
        .unwrap_or("15:30:00")
        .parse::<NaiveTime>()
        .map_err(|_| "Invalid release time")?;
    let tz = cal["timezone"]
        .as_str()
        .unwrap_or("America/New_York")
        .parse::<Tz>()
        .map_err(|_| "Invalid release timezone")?;
    let dt = release
        .and_time(time)
        .and_local_timezone(tz)
        .single()
        .ok_or("Invalid release time")?;
    Ok((release.to_string(), dt.to_rfc3339(), quality))
}
pub(super) fn finra(month: &str, received: DateTime<Utc>) -> Result<(String, &'static str)> {
    // Month end + 30 days, capped at the actual workbook receipt.
    let dt = date(&format!("{month}-01"))?
        .checked_add_months(Months::new(1))
        .and_then(|d| d.checked_add_days(Days::new(29)))
        .and_then(|d| d.and_hms_micro_opt(23, 59, 59, 999999))
        .and_then(|d| d.and_local_timezone(New_York).single())
        .ok_or("Invalid FINRA publication date")?;
    Ok(if received < dt {
        (
            received.to_rfc3339_opts(SecondsFormat::Micros, false),
            "OBSERVED_AT_FETCH",
        )
    } else {
        (dt.to_rfc3339(), "CONSERVATIVE_ESTIMATE")
    })
}
