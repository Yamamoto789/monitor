//! Public OCC batch report parsers. OI, account volume and quotes remain separate.
use crate::Result;
use chrono::NaiveDate;
use serde_json::{Value, json};
use std::{
    cmp::Reverse,
    collections::{HashMap, HashSet},
};

const BAD_COUNT: &str = "Invalid OCC contract count";
const BAD_SERIES: &str = "Malformed OCC SPX series";

fn count(s: &str) -> Result<u64> {
    if !s.bytes().all(|b| b.is_ascii_digit()) {
        return Err(BAD_COUNT.into());
    }
    s.parse().map_err(|_| BAD_COUNT.into())
}

fn top(totals: &[(f64, [u64; 2])], side: usize) -> Vec<(f64, u64)> {
    let mut rows: Vec<_> = totals.iter().map(|(k, n)| (*k, n[side])).collect();
    // Stable ties retain the first appearance of a strike in the export.
    rows.sort_by_key(|r| Reverse(r.1));
    rows.truncate(3);
    rows
}

pub(crate) fn series(text: &str, session: NaiveDate) -> Result<Value> {
    let mut lines = text.lines();
    if lines.next().map(str::trim) != Some("Series Search Results for SPX") {
        return Err("Expected OCC SPX series report".into());
    }
    let header = lines
        .find(|l| l.starts_with("ProductSymbol"))
        .unwrap_or_default();
    if !header
        .split_whitespace()
        .take(9)
        .eq("ProductSymbol year Month Day Integer Dec C/P Call Put".split_whitespace())
    {
        return Err("Unrecognized OCC series header".into());
    }
    let mut seen = HashSet::new();
    let mut roots = HashSet::new();
    let mut index = HashMap::new();
    let mut totals = Vec::new();
    let mut aggregate = [0u64; 2];
    let mut rows = Vec::new();
    for line in lines {
        let Some(root @ ("SPX" | "SPXW")) = line.split_whitespace().next() else {
            continue;
        };
        let parts: Vec<_> = line
            .split('\t')
            .map(str::trim)
            .filter(|s| !s.is_empty())
            .take(11)
            .collect();
        if parts.len() != 10 || parts[5].len() != 3 {
            return Err(BAD_SERIES.into());
        }
        let rights = match parts[6]
            .split_whitespace()
            .take(3)
            .collect::<Vec<_>>()
            .as_slice()
        {
            ["C"] => "C",
            ["P"] => "P",
            ["C", "P"] => "CP",
            _ => return Err(BAD_SERIES.into()),
        };
        let expiry = NaiveDate::from_ymd_opt(
            parts[1].parse().map_err(|_| BAD_SERIES)?,
            parts[2].parse().map_err(|_| BAD_SERIES)?,
            parts[3].parse().map_err(|_| BAD_SERIES)?,
        )
        .ok_or(BAD_SERIES)?;
        if expiry <= session {
            continue;
        }
        let strike = count(parts[4])? as f64 + count(parts[5])? as f64 / 1000.0;
        if strike <= 0.0 || !seen.insert((root, expiry, strike.to_bits())) {
            return Err("Invalid or duplicate OCC SPX series".into());
        }
        roots.insert(root);
        let calls = count(parts[7])?;
        let puts = count(parts[8])?;
        let idx = *index.entry(strike.to_bits()).or_insert_with(|| {
            totals.push((strike, [0u64; 2]));
            totals.len() - 1
        });
        for (i, n) in [calls, puts].into_iter().enumerate() {
            aggregate[i] = aggregate[i].checked_add(n).ok_or(BAD_COUNT)?;
            totals[idx].1[i] += n;
        }
        rows.push(
            json!({"root":root,"expiration":expiry.to_string(),"strike":strike,
            "rights":rights,"call_oi":calls,"put_oi":puts}),
        );
    }
    if roots.len() != 2 || aggregate.contains(&0) {
        return Err("Incomplete OCC SPX/SPXW series report".into());
    }
    let mut report = json!({
        "source":"OCC Series Search","symbol":"SPX","settlement_date":null,
        "excluded_expirations_through":session.to_string(),"series_count":rows.len(),
        "call_oi":aggregate[0],"put_oi":aggregate[1],"top_calls":top(&totals,0),"top_puts":top(&totals,1),
    });
    report["series"] = Value::Array(rows);
    Ok(report)
}

pub(crate) fn volume(text: &str, session: NaiveDate) -> Result<Value> {
    let mut reader = csv::ReaderBuilder::new()
        .flexible(true)
        .from_reader(text.as_bytes());
    let date = session.format("%m/%d/%Y").to_string();
    let mut accounts =
        json!({"C":{"call":0,"put":0},"F":{"call":0,"put":0},"M":{"call":0,"put":0}});
    let mut seen = HashSet::new();
    let mut sides = HashSet::new();
    let headers = reader
        .headers()
        .map_err(|_| "Invalid OCC volume header")?
        .clone();
    let indices: HashMap<_, _> = headers.iter().enumerate().map(|(i, h)| (h, i)).collect();
    for row in reader.records() {
        let row = row.map_err(|_| "Invalid OCC volume row")?;
        let get = |key: &str| {
            indices
                .get(key)
                .and_then(|&i| row.get(i))
                .unwrap_or_default()
        };
        if get("underlying") != "SPX" || get("actdate") != date {
            return Err("OCC underlying or trading date mismatch".into());
        }
        let symbol = get("symbol");
        if !matches!(symbol, "SPX" | "SPXW") {
            continue;
        }
        let account = get("actype");
        let side = get("porc");
        if !matches!(account, "C" | "F" | "M")
            || !matches!(side, "C" | "P")
            || !seen.insert([symbol, account, side, get("exchange")].map(str::to_owned))
        {
            return Err("Invalid or duplicate OCC volume row".into());
        }
        sides.insert((symbol == "SPX", side == "C"));
        let dest = &mut accounts[account][if side == "C" { "call" } else { "put" }];
        *dest = json!(
            dest.as_u64()
                .unwrap()
                .checked_add(count(get("quantity"))?)
                .ok_or(BAD_COUNT)?
        );
    }
    if sides.len() != 4 {
        return Err("Incomplete OCC SPX/SPXW volume report".into());
    }
    Ok(
        json!({"source":"OCC Volume Query","symbol":"SPX","session":session.to_string(),"account_quantities":accounts}),
    )
}
