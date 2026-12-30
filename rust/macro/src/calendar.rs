//! Publication calendars from the provider policies. Equity trading holidays differ
//! from both Federal Reserve statistical releases and Japan banking holidays.
use chrono::{Datelike, Duration, NaiveDate as Day};
use std::{collections::BTreeSet, sync::LazyLock};

fn day(year: i32, month: u32, d: u32) -> Day {
    Day::from_ymd_opt(year, month, d).unwrap()
}
fn weekday(d: Day) -> u32 {
    d.weekday().num_days_from_monday()
}
fn nth(y: i32, m: u32, d: u32, n: u32) -> Day {
    let first = day(y, m, 1);
    first + Duration::days(((d + 7 - weekday(first)) % 7 + (n - 1) * 7).into())
}
fn federal(y: i32) -> BTreeSet<Day> {
    let mut dates = BTreeSet::new();
    for d in [
        day(y, 1, 1),
        day(y + 1, 1, 1),
        day(y, 7, 4),
        day(y, 11, 11),
        day(y, 12, 25),
        day(y, 6, 19),
    ] {
        if d.month() == 6 && y < 2021 {
            continue;
        }
        dates.insert(match weekday(d) {
            5 => d - Duration::days(1),
            6 => d + Duration::days(1),
            _ => d,
        });
    }
    dates.extend([
        nth(y, 1, 0, 3),
        nth(y, 2, 0, 3),
        nth(y, 9, 0, 1),
        nth(y, 10, 0, 2),
        nth(y, 11, 3, 4),
    ]);
    let end = day(y, 5, 31);
    dates.insert(end - Duration::days(weekday(end).into()));
    dates
}
fn japan(y: i32) -> BTreeSet<Day> {
    let offset = y - 1980;
    let equinox = |x: f64| (x + 0.242194 * f64::from(offset) - f64::from(offset / 4)) as u32;
    let mut dates = BTreeSet::from([
        day(y, 1, 1),
        nth(y, 1, 0, 2),
        day(y, 2, 11),
        day(y, 3, equinox(20.8431)),
        day(y, 4, 29),
        day(y, 5, 3),
        day(y, 5, 4),
        day(y, 5, 5),
        day(y, 9, equinox(23.2488)),
        day(y, 11, 3),
        day(y, 11, 23),
        if y >= 2003 {
            nth(y, 9, 0, 3)
        } else {
            day(y, 9, 15)
        },
    ]);
    if y >= 2020 {
        dates.insert(day(y, 2, 23));
    } else if y < 2019 {
        dates.insert(day(y, 12, 23));
    }
    match y {
        2020 => dates.extend([day(y, 7, 23), day(y, 7, 24), day(y, 8, 10)]),
        2021 => dates.extend([day(y, 7, 22), day(y, 7, 23), day(y, 8, 8)]),
        _ => {
            dates.insert(if y >= 2003 {
                nth(y, 7, 0, 3)
            } else {
                day(y, 7, 20)
            });
            dates.insert(nth(y, 10, 0, 2));
            if y >= 2016 {
                dates.insert(day(y, 8, 11));
            }
            if y == 2019 {
                dates.extend([day(y, 4, 30), day(y, 5, 1), day(y, 5, 2), day(y, 10, 22)]);
            }
        }
    }
    let one = Duration::days(1);
    for d in dates.clone().into_iter().filter(|d| weekday(*d) == 6) {
        let mut next = d + one;
        while dates.contains(&next) {
            next += one;
        }
        dates.insert(next);
    }
    for d in dates.clone() {
        if weekday(d + one) < 5 && dates.contains(&(d + one + one)) {
            dates.insert(d + one);
        }
    }
    dates.extend([
        day(y, 1, 2),
        day(y, 1, 3),
        day(y, 12, 29),
        day(y, 12, 30),
        day(y, 12, 31),
    ]);
    dates
}
static US: LazyLock<Vec<BTreeSet<Day>>> = LazyLock::new(|| (2000..=2099).map(federal).collect());
static JP: LazyLock<Vec<BTreeSet<Day>>> = LazyLock::new(|| (2000..=2099).map(japan).collect());

pub fn add(mut d: Day, mut n: i32, jp: bool) -> Result<Day, String> {
    while n != 0 {
        d += Duration::days(n.signum().into());
        let dates = if jp { &JP } else { &US };
        let holidays = dates
            .get((d.year() - 2000) as usize)
            .ok_or("Outside supported publication years")?;
        if weekday(d) < 5 && !holidays.contains(&d) {
            n -= n.signum();
        }
    }
    Ok(d)
}
pub fn h8(d: Day) -> Result<(Day, &'static str), String> {
    let actual = match d.to_string().as_str() {
        "2009-12-23" => day(2009, 12, 31),
        "2025-12-17" => day(2025, 12, 29),
        "2025-12-24" => day(2026, 1, 2),
        "2025-12-31" => day(2026, 1, 9),
        _ => {
            let friday = d + Duration::days((7 + (11 - weekday(d)) % 7).into());
            return Ok((add(friday + Duration::days(1), -1, false)?, "OFFICIAL_RULE"));
        }
    };
    Ok((actual, "ACTUAL_CALENDAR"))
}
