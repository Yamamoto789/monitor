//! Provider-authenticated Theta Terminal v3 on this machine.
use crate::{
    calendar::{Calendar, Day, Stamp, iso},
    provider::{Csv, cell, csv_rows, transfer},
};
use anyhow::{Context, Result, bail, ensure};
use chrono::{Datelike, Duration, NaiveDateTime, NaiveTime, TimeZone, Utc};
use chrono_tz::America::New_York;
use serde_json::{Value, json};
use std::{collections::HashSet, path::Path, process::Command};

fn read_csv(path: &str) -> Result<String> {
    let url = format!("http://127.0.0.1:25503/v3/option/{path}&format=csv");
    let mut cmd = Command::new("curl");
    cmd.env_clear().args([
        "-q",
        "-fsS",
        "--globoff",
        "--proto",
        "=http",
        "--noproxy",
        "*",
        "--max-time",
        "60",
        "--url",
        &url,
    ]);
    let bytes = transfer(&mut cmd, None, 64 * 1024 * 1024)
        .context("Theta Terminal at 127.0.0.1:25503 unavailable")?;
    Ok(String::from_utf8(bytes)
        .context("Invalid Theta CSV")?
        .trim_start_matches('\u{feff}')
        .to_owned())
}

fn contract(row: &Csv, root: &str, session: Day) -> Result<(String, char)> {
    ensure!(cell(row, "symbol")? == root, "Unexpected contract root");
    let expiry: Day = cell(row, "expiration")?.parse()?;
    let side = match cell(row, "right")?.to_ascii_lowercase().as_str() {
        "c" | "call" => 'C',
        "p" | "put" => 'P',
        _ => bail!("Invalid contract side"),
    };
    let strike: f64 = cell(row, "strike")?.parse().context("Invalid strike")?;
    let units = strike * 1000.;
    ensure!(
        expiry >= session
            && expiry.year() <= 2099
            && (1.0..100_000_000.).contains(&units.round())
            && (units.round() - units).abs() <= 1e-6,
        "Invalid contract"
    );
    Ok((
        format!(
            "{root}{}{side}{:08}",
            expiry.format("%y%m%d"),
            units.round() as u64
        ),
        side,
    ))
}

fn observed(raw: &str) -> Result<Stamp> {
    if let Ok(t) = chrono::DateTime::parse_from_rfc3339(raw) {
        return Ok(t.with_timezone(&Utc));
    }
    let t: NaiveDateTime = raw.replace(' ', "T").parse()?;
    Ok(New_York
        .from_local_datetime(&t)
        .single()
        .context("Ambiguous Theta time")?
        .with_timezone(&Utc))
}

fn session(calendar: &Calendar, live: bool, now: Stamp) -> Result<Day> {
    let local = now.with_timezone(&New_York);
    let mut day = local.date_naive();
    if !live {
        day = day.pred_opt().context("Invalid day")?;
        if local.time() < NaiveTime::from_hms_opt(17, 15, 0).unwrap() {
            day = day.pred_opt().context("Invalid day")?;
        }
        while !calendar.session(day) {
            day = day.pred_opt().context("Invalid day")?;
        }
    }
    ensure!(calendar.session(day), "Today is not a trading session");
    Ok(day)
}

fn assemble(
    day: Day,
    live: bool,
    verify: bool,
    mut fetch: impl FnMut(&str) -> Result<String>,
    clock: impl Fn() -> Stamp,
) -> Result<Value> {
    let date = day.format("%Y%m%d");
    let mut rows = Vec::new();
    let mut seen = HashSet::new();
    let mut latest = None;
    for root in ["SPX", "SPXW"] {
        let query = if live {
            format!("snapshot/quote?symbol={root}&expiration=*&current_day_only=true")
        } else {
            format!("history/eod?symbol={root}&expiration=*&start_date={date}&end_date={date}")
        };
        let csv = fetch(&query)?;
        let deadline = clock() + Duration::seconds(5);
        let mut sides = HashSet::new();
        let mut keys = HashSet::new();
        for row in csv_rows(&csv) {
            let row = row.context("Malformed Theta CSV")?;
            let (code, side) = contract(&row, root, day)?;
            ensure!(seen.insert(code.clone()), "Duplicate Theta contract");
            keys.insert(code.clone());
            let stamp = observed(cell(&row, if live { "timestamp" } else { "created" })?)?;
            ensure!(
                stamp.with_timezone(&New_York).date_naive() == day && stamp <= deadline,
                "Inconsistent Theta session"
            );
            latest = Some(latest.map_or(stamp, |t: Stamp| t.max(stamp)));
            let price = |key| -> Result<Option<f64>> {
                Ok(cell(&row, key)?
                    .parse::<f64>()
                    .ok()
                    .filter(|v| v.is_finite()))
            };
            let market = price("bid")?
                .zip(price("ask")?)
                .filter(|(b, a)| *b >= 0. && *b <= *a && *a > 0.);
            if market.is_some_and(|(b, _)| b > 0.) {
                sides.insert(side);
            }
            let mut record =
                json!({"option":code,"bid":market.map(|v|v.0),"ask":market.map(|v|v.1)});
            if live {
                record["quoted_at"] = json!(stamp.with_timezone(&New_York).to_rfc3339());
            }
            rows.push(record);
        }
        ensure!(
            sides.len() == 2,
            "Missing two-sided Theta quotes for {root}"
        );
        if verify {
            let csv = fetch(&format!("list/contracts/quote?symbol={root}&date={date}"))?;
            let mut expected = HashSet::new();
            for row in csv_rows(&csv) {
                ensure!(
                    expected.insert(contract(&row?, root, day)?.0),
                    "Duplicate Theta reference contract"
                );
            }
            ensure!(
                expected == keys,
                "Theta quote contract list mismatch for {root}"
            );
        }
    }
    Ok(
        json!({"source":if live{"theta-snapshot"}else{"theta-eod"},"timestamp":iso(latest.context("No Theta quotes")?), "session":day,"verified":verify,"data":{"symbol":"SPX","options":rows}}),
    )
}

pub(crate) fn snapshot(root: &Path, live: bool, verify: bool) -> Result<Value> {
    let day = session(&Calendar::load(root)?, live, Utc::now())?;
    assemble(day, live, verify, read_csv, Utc::now)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn theta_reports_preserve_zero_bids_and_reject_partial_reference() -> Result<()> {
        let now = crate::calendar::timestamp("2026-12-28T16:00:00Z")?;
        let day = now.date_naive();
        for live in [false, true] {
            for reference_defect in [None, Some("missing"), Some("duplicate")] {
                let fetch = |path: &str| -> Result<String> {
                    let root = if path.contains("symbol=SPXW") {
                        "SPXW"
                    } else {
                        "SPX"
                    };
                    let list = path.starts_with("list/contracts/quote");
                    if !list {
                        assert!(path.starts_with(if live {
                            "snapshot/quote?"
                        } else {
                            "history/eod?"
                        }));
                        assert!(path.contains(if live {
                            "current_day_only=true"
                        } else {
                            "start_date=20261228&end_date=20261228"
                        }));
                    }
                    let mut out =
                        String::from("symbol,expiration,right,strike,bid,ask,timestamp,created\n");
                    for (side, strike, bid, ask) in [
                        ("C", 100, 1, 2),
                        ("P", 100, 1, 2),
                        ("P", 110, 0, 1),
                        ("C", 120, 4, 2),
                    ] {
                        if list
                            && reference_defect == Some("missing")
                            && root == "SPXW"
                            && strike == 110
                        {
                            continue;
                        }
                        let row = format!(
                            "{root},2027-01-15,{side},{strike},{bid},{ask},2026-12-28T10:01:02.345,2026-12-28T10:03:04.001\n"
                        );
                        out.push_str(&row);
                        if list && reference_defect == Some("duplicate") && strike == 110 {
                            out.push_str(&row);
                        }
                    }
                    Ok(out)
                };
                let result = assemble(day, live, true, fetch, || now);
                if let Some(defect) = reference_defect {
                    let expected = if defect == "duplicate" {
                        "Duplicate Theta reference contract"
                    } else {
                        "Theta quote contract list mismatch for SPXW"
                    };
                    assert_eq!(result.unwrap_err().to_string(), expected);
                    continue;
                }
                let s = result?;
                let rows = s["data"]["options"].as_array().unwrap();
                assert_eq!(rows.len(), 8);
                assert_eq!(rows[2]["bid"], 0.);
                assert!(rows[3]["bid"].is_null());
                assert_eq!(rows[0].get("quoted_at").is_some(), live);
                assert_eq!(
                    s["timestamp"],
                    if live {
                        "2026-12-28T15:01:02.345000+00:00"
                    } else {
                        "2026-12-28T15:03:04.001000+00:00"
                    }
                );
            }
        }
        Ok(())
    }

    #[test]
    fn delayed_date_uses_prior_calendar_day_at_1715_new_york() -> Result<()> {
        let cal = Calendar::default();
        for (raw, expected) in [
            ("2026-12-29T22:14:59Z", "2026-12-25"),
            ("2026-12-29T22:15:00Z", "2026-12-28"),
        ] {
            assert_eq!(
                session(&cal, false, crate::calendar::timestamp(raw)?)?.to_string(),
                expected
            );
        }
        Ok(())
    }
}
