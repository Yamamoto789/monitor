//! Cboe manual export adapter. Validate all OCC pairs and duplicates before
//! admitting a filtered chain, including IDs of rows whose quotes are unusable.
use crate::{
    Calendar, Result,
    calendar::{elapsed, utc_string},
    config,
};
use chrono::{DateTime, Duration, FixedOffset, NaiveDate, Offset, TimeZone, Utc};
use chrono_tz::America::New_York;
use csv::{ReaderBuilder, StringRecord};
use serde::Deserialize;
use serde_json::{Value, json};
use std::{
    collections::{BTreeSet, HashMap, HashSet},
    path::Path,
};

const COLUMNS: &str = "expiration date,calls,last sale,net,bid,ask,volume,iv,delta,gamma,open interest,strike,puts,last sale,net,bid,ask,volume,iv,delta,gamma,open interest";
const INCOMPLETE: &str = "Incomplete Cboe quote table";
const BAD_DATE: &str = "Unrecognized Cboe date";
const BAD_STAMP: &str = "Expected a Cboe Date header with Eastern time";

#[derive(Deserialize)]
struct Sources {
    cboe: Cboe,
}
#[derive(Deserialize)]
struct Cboe {
    max_reasonable_iv: f64,
}

pub(crate) struct Snapshot {
    pub spot: f64,
    pub observed: DateTime<Utc>,
    pub metadata: Value,
    pub contracts: Vec<Contract>,
}

pub(crate) struct Contract {
    pub id: String,
    pub root: &'static str,
    pub bid: f64,
    pub ask: f64,
    pub volume: f64,
    pub expiry: NaiveDate,
    pub strike: f64,
    pub call: bool,
    pub iv: f64,
    pub oi: f64,
    pub years: f64,
}

fn date(text: &str) -> Result<NaiveDate> {
    let parts: Vec<_> = text
        .split(|c: char| c == ',' || c.is_whitespace())
        .filter(|s| !s.is_empty())
        .take(5)
        .collect();
    let (month, day, year) = match parts.as_slice() {
        [_, m, d, y] | [m, d, y] => (*m, *d, *y),
        _ => return Err(BAD_DATE.into()),
    };
    let month = month.get(..3).ok_or(BAD_DATE)?;
    let month = "jan feb mar apr may jun jul aug sep oct nov dec"
        .split_whitespace()
        .position(|m| month.eq_ignore_ascii_case(m))
        .ok_or(BAD_DATE)?
        + 1;
    checked_date(
        year.parse().map_err(|_| BAD_DATE)?,
        month as u32,
        day.parse().map_err(|_| BAD_DATE)?,
    )
}

fn checked_date(year: i32, month: u32, day: u32) -> Result<NaiveDate> {
    if !(1..=9999).contains(&year) {
        return Err(format!("year {year} is out of range"));
    }
    if !(1..=12).contains(&month) {
        return Err("month must be in 1..12".into());
    }
    NaiveDate::from_ymd_opt(year, month, day).ok_or_else(|| "day is out of range for month".into())
}

fn stamp(text: &str) -> Result<DateTime<FixedOffset>> {
    let text = text.trim().to_ascii_uppercase();
    let (rest, zone) = text
        .strip_prefix("DATE:")
        .and_then(|s| s.rsplit_once(char::is_whitespace))
        .ok_or(BAD_STAMP)?;
    if !matches!(zone, "EST" | "EDT" | "ET") {
        return Err(BAD_STAMP.into());
    }
    let rest = rest.trim();
    let meridiem = ["AM", "PM"].into_iter().find(|m| rest.ends_with(m));
    let (day, clock) = meridiem
        .map_or(rest, |suffix| &rest[..rest.len() - suffix.len()])
        .trim_end()
        .rsplit_once(char::is_whitespace)
        .ok_or(BAD_STAMP)?;
    let parts: Vec<_> = clock.split(':').take(4).collect();
    if !(2..=3).contains(&parts.len())
        || !(1..=2).contains(&parts[0].len())
        || parts[1..].iter().any(|s| s.len() != 2)
        || parts.iter().any(|s| !s.bytes().all(|b| b.is_ascii_digit()))
    {
        return Err(BAD_STAMP.into());
    }
    let mut hour: u32 = parts[0].parse().map_err(|_| BAD_STAMP)?;
    let minute: u32 = parts[1].parse().map_err(|_| BAD_STAMP)?;
    let second: u32 = parts
        .get(2)
        .unwrap_or(&"00")
        .parse()
        .map_err(|_| BAD_STAMP)?;
    if let Some(m) = meridiem {
        if !(1..=12).contains(&hour) {
            return Err("Invalid Cboe clock".into());
        }
        hour = hour % 12 + if m == "PM" { 12 } else { 0 };
    }
    let day = date(day)?;
    if hour > 23 {
        return Err("hour must be in 0..23".into());
    }
    if minute > 59 {
        return Err("minute must be in 0..59".into());
    }
    let naive = day
        .and_hms_opt(hour, minute, second)
        .ok_or("second must be in 0..59")?;
    // Python ZoneInfo uses fold=0, including the pre-transition offset in a spring gap.
    let offset = New_York
        .offset_from_local_datetime(&naive)
        .earliest()
        .or_else(|| {
            New_York
                .offset_from_local_datetime(&(naive - Duration::hours(1)))
                .earliest()
        })
        .ok_or(BAD_STAMP)?;
    if zone != "ET" && zone != offset.to_string() {
        return Err("Cboe timezone conflicts with export date".into());
    }
    offset
        .fix()
        .from_local_datetime(&naive)
        .single()
        .ok_or_else(|| BAD_STAMP.into())
}

fn valid_title(name: &str) -> bool {
    let name = name.to_ascii_lowercase();
    let word = |c: char| c.is_alphanumeric() || c == '_';
    [
        "spx",
        "s&p 500",
        "standard & poors 500",
        "standard & poor's 500",
    ]
    .iter()
    .any(|needle| {
        name.match_indices(needle).any(|(i, _)| {
            !name[..i].chars().next_back().is_some_and(word)
                && !name[i + needle.len()..].chars().next().is_some_and(word)
        })
    })
}

fn numeric(text: &str) -> Result<f64> {
    let text = text.trim();
    let invalid = || format!("could not convert string to float: '{text}'");
    if text.contains('_') {
        let bytes = text.as_bytes();
        if text.match_indices('_').any(|(i, _)| {
            i == 0
                || !bytes[i - 1].is_ascii_digit()
                || !bytes.get(i + 1).is_some_and(u8::is_ascii_digit)
        }) {
            return Err(invalid());
        }
        return text.replace('_', "").parse().map_err(|_| invalid());
    }
    text.parse().map_err(|_| invalid())
}

fn number(text: &str) -> Result<f64> {
    if matches!(text, "" | "-" | "--" | "N/A") {
        return Ok(f64::NAN);
    }
    if !text.contains(',') {
        return numeric(text);
    }
    let digits = |s: &str| !s.is_empty() && s.bytes().all(|b| b.is_ascii_digit());
    let (whole, frac) = text
        .split_once('.')
        .map_or((text, None), |(w, f)| (w, Some(f)));
    let mut chunks = whole.split(',');
    let first = chunks.next().unwrap_or_default();
    if !digits(first)
        || first.len() > 3
        || chunks.any(|s| s.len() != 3 || !digits(s))
        || frac.is_some_and(|s| !digits(s))
    {
        return Err("Invalid thousands separator".into());
    }
    numeric(&text.replace(',', ""))
}

fn parse_occ_symbol(id: &str) -> Result<(&str, NaiveDate, bool, f64)> {
    let invalid = || format!("無法解析的 OCC 期權代碼: {id}");
    if !id.is_ascii() || id.len() <= 15 {
        return Err(invalid());
    }
    let (root, fields) = id.split_at(id.len() - 15);
    if !root.bytes().all(|b| b.is_ascii_uppercase())
        || !matches!(&fields[6..7], "C" | "P")
        || !fields[..6]
            .bytes()
            .chain(fields[7..].bytes())
            .all(|b| b.is_ascii_digit())
    {
        return Err(invalid());
    }
    let expiry = checked_date(
        2000 + fields[..2].parse::<i32>().map_err(|_| invalid())?,
        fields[2..4].parse().map_err(|_| invalid())?,
        fields[4..6].parse().map_err(|_| invalid())?,
    )?;
    let strike = fields[7..].parse::<u32>().map_err(|_| invalid())? as f64 / 1000.0;
    if strike <= 0.0 {
        return Err("Invalid option strike".into());
    }
    Ok((root, expiry, &fields[6..7] == "C", strike))
}

// csv::Reader deliberately accepts junk after closing quotes. Python strict=True
// rejects it, as well as unterminated fields and records with bare CR separators.
fn strict_csv(text: &str) -> Result<()> {
    let mut quoted = false;
    let mut start = true;
    let mut bytes = text.bytes().peekable();
    let mut length = 0;
    while let Some(b) = bytes.next() {
        if quoted {
            if b == b'"' {
                match bytes.peek() {
                    Some(b'"') => {
                        bytes.next();
                    }
                    Some(b',' | b'\n' | b'\r') | None => {
                        quoted = false;
                        continue;
                    }
                    _ => return Err(INCOMPLETE.into()),
                }
            }
        } else {
            if b == b'\r' && bytes.peek().is_some_and(|v| *v != b'\n') {
                return Err(INCOMPLETE.into());
            }
            quoted = start && b == b'"';
            start = matches!(b, b',' | b'\n' | b'\r');
            if quoted {
                continue;
            }
            if start {
                length = 0;
                continue;
            }
        }
        if !b.is_ascii() && b & 0xc0 == 0x80 {
            continue;
        }
        length += 1;
        if length > 131_072 {
            return Err(INCOMPLETE.into());
        }
    }
    if quoted {
        return Err(INCOMPLETE.into());
    }
    Ok(())
}

fn next_row(rows: &mut csv::StringRecordsIter<'_, &[u8]>) -> Result<Option<StringRecord>> {
    for row in rows {
        let row = row.map_err(|_| INCOMPLETE)?;
        if row.iter().any(|s| !s.is_empty()) {
            return Ok(Some(row));
        }
    }
    Ok(None)
}

pub(crate) fn parse(
    root: &Path,
    body: &[u8],
    clock: &impl Fn() -> DateTime<Utc>,
) -> Result<Snapshot> {
    if body.is_empty() || body.len() > 12 * 1024 * 1024 {
        return Err("Expected a nonempty SPX CSV up to 12 MiB".into());
    }
    let text = std::str::from_utf8(body.strip_prefix(&[0xef, 0xbb, 0xbf]).unwrap_or(body))
        .map_err(|_| "Invalid UTF-8 in Cboe CSV")?;
    strict_csv(text)?;
    let mut reader = ReaderBuilder::new()
        .has_headers(false)
        .flexible(true)
        .from_reader(text.as_bytes());
    let mut rows = reader.records();
    let title = next_row(&mut rows)?.ok_or(INCOMPLETE)?;
    let timestamp = next_row(&mut rows)?.ok_or(INCOMPLETE)?;
    let columns = next_row(&mut rows)?.ok_or(INCOMPLETE)?;
    if !valid_title(&title[0]) {
        return Err("Expected SPX index export".into());
    }
    let last = title
        .iter()
        .find_map(|field| field.trim().strip_prefix("Last:"))
        .ok_or(INCOMPLETE)?;
    let spot = number(last.trim())?;
    let local = stamp(&timestamp[0])?;
    let observed = local.to_utc();
    if columns.len() != 22
        || !columns
            .iter()
            .zip(COLUMNS.split(','))
            .all(|(s, c)| s.trim().eq_ignore_ascii_case(c))
    {
        return Err("Expected Cboe Calls / Strike / Puts quotation columns".into());
    }
    let max_iv = config::<Sources>(root, "data_source_params.json")?
        .cboe
        .max_reasonable_iv;
    let calendar = Calendar::load(root)?;
    let mut ids = HashSet::new();
    let mut wrong_root = false;
    let mut duplicate = false;
    let mut contracts = Vec::new();
    let mut roots = BTreeSet::new();
    let mut expirations = HashSet::new();
    let mut tenors = HashMap::new();
    let mut sides = [false; 2];
    let mut line = 4;
    while let Some(mut row) = next_row(&mut rows)? {
        line += 1;
        if row.len() != 22 {
            return Err(format!("Malformed Cboe CSV row {line}"));
        }
        row.trim();
        let expiry = date(&row[0])?;
        let strike = number(&row[11])?;
        for start in [1, 12] {
            let id = &row[start];
            let (symbol, expiration, call, k) = parse_occ_symbol(id)?;
            if call != (start == 1) || k != strike || expiration != expiry {
                return Err(format!("Contract and quote row disagree at row {line}"));
            }
            let bid = number(&row[start + 3])?;
            let ask = number(&row[start + 4])?;
            let volume = number(&row[start + 5])?;
            let oi = number(&row[start + 9])?;
            let iv = match row[start + 6].strip_suffix('%') {
                Some(s) => numeric(s)? / 100.0,
                None => number(&row[start + 6])?,
            };
            duplicate |= !ids.insert(id.to_owned());
            let symbol = match symbol {
                "SPX" => "SPX",
                "SPXW" => "SPXW",
                _ => {
                    wrong_root = true;
                    continue;
                }
            };
            if ![bid, ask, volume, oi, iv]
                .iter()
                .all(|n| n.is_finite() && *n >= 0.0)
                || bid <= 0.0
                || ask < bid
                || volume.fract() != 0.0
                || oi.fract() != 0.0
                || iv <= 0.0
                || iv > max_iv
            {
                continue;
            }
            let years = match tenors.entry((symbol, expiry)) {
                std::collections::hash_map::Entry::Occupied(e) => *e.get(),
                std::collections::hash_map::Entry::Vacant(e) => {
                    *e.insert(calendar.tenor(symbol, expiry, observed)?)
                }
            };
            if years <= 0.0 {
                continue;
            }
            roots.insert(symbol);
            expirations.insert(expiry);
            sides[call as usize] = true;
            contracts.push(Contract {
                id: id.to_owned(),
                root: symbol,
                bid,
                ask,
                volume,
                expiry,
                strike,
                call,
                iv,
                oi,
                years,
            });
        }
    }
    if duplicate {
        return Err("Duplicate option contracts".into());
    }
    if wrong_root {
        return Err("Cboe contract root mismatch".into());
    }
    let received = clock();
    if !spot.is_finite() || spot <= 0.0 {
        return Err("Cboe current_price is unavailable; previous close/daily close will not be used as analysis price".into());
    }
    if observed > received
        || observed.with_timezone(&New_York).date_naive() < calendar.last_session(received)?
    {
        return Err("Cboe snapshot is stale or future dated".into());
    }
    if !sides.iter().all(|s| *s) {
        return Err("No usable two-sided option chain".into());
    }
    let timestamp = utc_string(observed);
    let metadata = json!({
        "provider":"Cboe delayed quotes", "quote_timestamp":timestamp,
        "source_timestamp_raw":local.to_rfc3339(), "source_timezone":format!("UTC{}",local.offset()),
        "source_timezone_status":"EXPLICIT_OFFSET", "source_timestamp_utc":timestamp,
        "received_at_utc":utc_string(received), "observed_latency_seconds":elapsed(received, observed),
        "session_ohlc_available":false,
        "analysis_price":{
            "value":spot, "source_field":"CSV.Last", "kind":"delayed_quote", "timestamp":timestamp,
            "is_fallback":false, "intraday_eligible":false, "label":"Cboe CSV 延遲快照",
            "range_check_status":"inside_or_regular_range_unavailable", "regular_session_range":null,
            "previous_close_scope_status":"reported",
        },
        "transport":"manual_csv", "contracts_received":ids.len(), "contracts_kept":contracts.len(),
        "roots":roots, "expiration_count":expirations.len(), "timestamp_kind":"export_header"
    });
    Ok(Snapshot {
        spot,
        observed,
        metadata,
        contracts,
    })
}
