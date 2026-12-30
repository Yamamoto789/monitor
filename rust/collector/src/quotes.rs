//! OCC inventory, quote normalization and atomic personal exports.
use crate::{
    calendar::{Calendar, Day, Stamp, iso},
    provider::{cell, csv_rows, request},
};
use anyhow::{Context, Result, ensure};
use chrono::{Datelike, Utc};
use chrono_tz::America::New_York;
use serde_json::{Map, Value, json};
use std::{collections::HashSet, path::Path};

fn count(raw: &str) -> Result<u64> {
    ensure!(
        !raw.is_empty() && raw.bytes().all(|c| c.is_ascii_digit()),
        "Invalid contract count"
    );
    let n = raw.parse::<u64>()?;
    ensure!(n <= 9_007_199_254_740_991, "Unsafe contract count");
    Ok(n)
}

pub fn parse_series(text: &str, session: Day) -> Result<Value> {
    let mut lines = text.lines();
    ensure!(
        lines
            .next()
            .is_some_and(|v| v.trim() == "Series Search Results for SPX"),
        "Expected OCC SPX report"
    );
    let header = lines
        .find(|s| s.starts_with("ProductSymbol"))
        .context("Missing OCC header")?;
    ensure!(
        header
            .split_whitespace()
            .take(9)
            .eq("ProductSymbol year Month Day Integer Dec C/P Call Put".split_whitespace()),
        "Unexpected OCC header"
    );
    let mut seen = HashSet::new();
    let mut roots = HashSet::new();
    let mut rows = Vec::new();
    let mut totals = [0_u64; 2];
    let mut by_strike = std::collections::HashMap::new();
    let mut amounts: Vec<(u64, [u64; 2])> = Vec::new();
    for line in lines {
        let Some(root @ ("SPX" | "SPXW")) = line.split_whitespace().next() else {
            continue;
        };
        let cols: Vec<_> = line
            .split('\t')
            .map(str::trim)
            .filter(|c| !c.is_empty())
            .collect();
        ensure!(
            cols.len() == 10 && cols[0] == root && cols[5].len() == 3,
            "Malformed series"
        );
        let rights: Vec<_> = cols[6].split_whitespace().collect();
        ensure!(
            matches!(rights.as_slice(), ["C"] | ["P"] | ["C", "P"]),
            "Invalid option rights"
        );
        let expiry = Day::from_ymd_opt(cols[1].parse()?, cols[2].parse()?, cols[3].parse()?)
            .context("Invalid expiry")?;
        if expiry <= session {
            continue;
        }
        let units = count(cols[4])? * 1000 + count(cols[5])?;
        ensure!(
            units > 0 && units < 100_000_000 && seen.insert((root, expiry, units)),
            "Invalid or duplicate strike"
        );
        roots.insert(root);
        let oi = [count(cols[7])?, count(cols[8])?];
        let i = *by_strike.entry(units).or_insert_with(|| {
            amounts.push((units, [0, 0]));
            amounts.len() - 1
        });
        for side in 0..2 {
            totals[side] = totals[side].checked_add(oi[side]).context("Overflow")?;
            amounts[i].1[side] += oi[side];
        }
        rows.push(
            json!({"root":root,"expiration":expiry,"strike":units as f64/1000.,
            "rights":rights.concat(),"call_oi":oi[0],"put_oi":oi[1]}),
        );
    }
    ensure!(
        roots.len() == 2 && totals.iter().all(|n| *n > 0),
        "Incomplete OCC series"
    );
    let top = |side: usize| {
        let mut ranked = amounts.clone();
        ranked.sort_by_key(|r| std::cmp::Reverse(r.1[side]));
        ranked
            .into_iter()
            .take(3)
            .map(|(strike, qty)| json!([strike as f64 / 1000., qty[side]]))
            .collect::<Vec<_>>()
    };
    Ok(
        json!({"source":"OCC Series Search","symbol":"SPX","settlement_date":null,
        "excluded_expirations_through":session,"series_count":rows.len(),"call_oi":totals[0],"put_oi":totals[1],
        "top_calls":top(0),"top_puts":top(1),"series":rows}),
    )
}

pub fn parse_volume(text: &str, session: Day) -> Result<Value> {
    let mut accounts =
        json!({"C":{"call":0,"put":0},"F":{"call":0,"put":0},"M":{"call":0,"put":0}});
    let mut seen = HashSet::new();
    let mut sides = HashSet::new();
    let date = session.format("%m/%d/%Y").to_string();
    for record in csv_rows(text) {
        let row = record?;
        ensure!(
            cell(&row, "underlying")? == "SPX" && cell(&row, "actdate")? == date,
            "OCC underlying or trading date mismatch"
        );
        let root = cell(&row, "symbol")?;
        if !matches!(root, "SPX" | "SPXW") {
            continue;
        }
        let account = cell(&row, "actype")?;
        let right = cell(&row, "porc")?;
        let exchange = cell(&row, "exchange")?;
        ensure!(
            matches!(account, "C" | "F" | "M")
                && matches!(right, "C" | "P")
                && seen.insert([root, account, right, exchange].map(str::to_owned)),
            "Invalid or duplicate OCC volume"
        );
        sides.insert([root, right].map(str::to_owned));
        let key = if right == "C" { "call" } else { "put" };
        let qty = accounts[account][key]
            .as_u64()
            .unwrap()
            .checked_add(count(cell(&row, "quantity")?)?)
            .context("Volume overflow")?;
        accounts[account][key] = json!(qty);
    }
    ensure!(sides.len() == 4, "Incomplete OCC volume");
    Ok(
        json!({"source":"OCC Volume Query","symbol":"SPX","session":session,"account_quantities":accounts}),
    )
}

pub fn fetch_series(root: &Path) -> Result<Value> {
    let day = Calendar::load(root)?.completed(Utc::now())?;
    parse_series(
        &request(
            "https://marketdata.theocc.com/series-search?symbolType=U&symbol=SPX",
            None,
            12_000_000,
        )?,
        day,
    )
}

pub fn fetch_volume(root: &Path) -> Result<Value> {
    let day = Calendar::load(root)?.completed(Utc::now())?;
    let url = format!(
        "https://marketdata.theocc.com/volume-query?reportDate={}&format=csv&volumeQueryType=O&symbolType=U&symbol=SPX&reportType=D&accountType=ALL&productKind=OIND&porc=BOTH",
        day.format("%Y%m%d")
    );
    parse_volume(&request(&url, None, 2_000_000)?, day)
}

pub fn summary(root: &Path) -> Result<Value> {
    let mut report = json!({"symbol":"SPX","roots":["SPX","SPXW"],"errors":{}});
    let mut missing = 0;
    for (key, result) in [("oi", fetch_series(root)), ("volume", fetch_volume(root))] {
        match result {
            Ok(mut data) => {
                data.as_object_mut().unwrap().remove("series");
                data["received_at"] = json!(iso(Utc::now()));
                report[key] = data;
            }
            Err(_) => {
                missing += 1;
                report["errors"][key] = json!("OCC report unavailable");
            }
        }
    }
    report["status"] = json!(["AVAILABLE", "PARTIAL", "UNAVAILABLE"][missing]);
    fallback(root, report, Utc::now())
}

pub fn fallback(root: &Path, mut report: Value, now: Stamp) -> Result<Value> {
    let day = Calendar::load(root)?.completed(now)?;
    for key in ["oi", "volume"] {
        if report["errors"].get(key).is_none() {
            continue;
        }
        if let Ok(Some(mut row)) =
            crate::validation::archived_row(root, &format!("occ_{key}"), day, now)
            && let Some(data) = row["data"].as_object_mut()
        {
            data.remove("series");
            report[key] = row["data"].take();
            report[key]["received_at"] = row["fetched_at"].take();
            report[key]["archived"] = json!(true);
            report["status"] = json!("DEGRADED_STALE_FALLBACK");
        }
    }
    Ok(report)
}

fn fetch(names: &[String]) -> Result<Value> {
    // Every symbol is assembled below exclusively from root, expiry, right and strike.
    let body = format!("events=Quote&symbols={}&timeout=5", names.join("%2C"));
    let raw = request(
        "https://demo.dxfeed.com/webservice/rest/events.json",
        Some(&body),
        16_000_000,
    )?;
    Ok(serde_json::from_str(&raw)?)
}

fn checked(mut payload: Value, names: &[String]) -> Result<Map<String, Value>> {
    ensure!(
        matches!(payload["status"].as_str(), Some("OK" | "TIMED_OUT")),
        "dxFeed unavailable"
    );
    let events = payload["Quote"].as_object_mut().context("Missing Quote")?;
    let requested: HashSet<_> = names.iter().collect();
    ensure!(
        !events.is_empty() && events.keys().all(|name| requested.contains(name)),
        "Unexpected dxFeed symbols"
    );
    Ok(std::mem::take(events))
}

fn contracts(report: &Value, received: Stamp) -> Result<(Vec<String>, Vec<Value>)> {
    let mut rows = Vec::new();
    let mut names = Vec::new();
    let mut keys = HashSet::new();
    for row in report["series"].as_array().context("Missing OCC series")? {
        let root = row["root"].as_str().context("No root")?;
        let expiry: Day = row["expiration"]
            .as_str()
            .context("No expiration")?
            .parse()?;
        let strike = row["strike"].as_f64().context("No strike")? * 1000.;
        ensure!(
            matches!(root, "SPX" | "SPXW")
                && expiry >= received.with_timezone(&New_York).date_naive()
                && expiry.year() <= 2099
                && (strike.round() - strike).abs() < 1e-6
                && (1.0..100_000_000.).contains(&strike.round()),
            "Invalid OCC contract"
        );
        let units = strike.round() as u64;
        for right in row["rights"].as_str().context("No rights")?.chars() {
            ensure!(matches!(right, 'C' | 'P'), "Invalid right");
            let prefix = format!("{root}{}{right}", expiry.format("%y%m%d"));
            let option = format!("{prefix}{units:08}");
            ensure!(keys.insert(option.clone()), "Duplicate contract");
            names.push(format!(".{prefix}{}", units as f64 / 1000.));
            let oi = row[if right == 'C' { "call_oi" } else { "put_oi" }]
                .as_u64()
                .context("Missing OI")?;
            rows.push(json!({"option":option,"open_interest":oi}));
        }
    }
    ensure!(!rows.is_empty(), "Missing OCC contracts");
    Ok((names, rows))
}

pub fn inventory(report: &Value, received: Stamp) -> Result<Value> {
    let (_, rows) = contracts(report, received)?;
    Ok(json!({"source":"occ-series","timestamp":iso(received),
              "data":{"symbol":"SPX","options":rows}}))
}

pub fn price_chain(
    report: &Value,
    fetch: impl FnMut(&[String]) -> Result<Value>,
    clock: impl Fn() -> Stamp,
) -> Result<Value> {
    price_with_policy(report, fetch, clock, true)
}

fn side(event: &Value, price: &str, time: &str, deadline: i64) -> Result<Option<(f64, i64)>> {
    let stamp = event[time].as_i64().unwrap_or_default();
    ensure!(stamp <= deadline, "Invalid timestamp");
    Ok(event[price]
        .as_f64()
        .filter(|v| *v >= 0.0 && stamp > 0)
        .map(|v| (v, stamp)))
}

fn price_with_policy(
    report: &Value,
    mut fetch: impl FnMut(&[String]) -> Result<Value>,
    clock: impl Fn() -> Stamp,
    strict: bool,
) -> Result<Value> {
    let received = clock();
    let (names, mut rows) = contracts(report, received)?;
    let (mut latest, mut valid, mut priced, mut returned) = (0, 0, 0, 0);
    let mut sides = HashSet::new();
    for (batch, records) in names.chunks(4000).zip(rows.chunks_mut(4000)) {
        let mut events = checked(fetch(batch)?, batch)?;
        let missing: Vec<_> = batch
            .iter()
            .filter(|s| !events.contains_key(*s))
            .cloned()
            .collect();
        if !missing.is_empty() {
            events.extend(checked(fetch(&missing)?, &missing)?);
        }
        let deadline = clock().timestamp_millis() + 5000;
        for (name, row) in batch.iter().zip(records.iter_mut()) {
            let event = events.get(name).unwrap_or(&Value::Null);
            if !event.is_null() && event.as_object().is_none_or(|m| !m.is_empty()) {
                ensure!(event["eventSymbol"] == *name, "Symbol mismatch");
                returned += 1;
            }
            let mut bid = side(event, "bidPrice", "bidTime", deadline)?;
            let mut ask = side(event, "askPrice", "askTime", deadline)?;
            if let (Some((b, _)), Some((a, _))) = (bid, ask) {
                if b > a {
                    bid = None;
                    ask = None;
                } else if a > 0.0 {
                    priced += 1;
                    if b > 0.0 {
                        valid += 1;
                        let code = row["option"].as_str().unwrap();
                        sides.insert((code.starts_with("SPXW"), code.as_bytes()[code.len() - 9]));
                    }
                }
            }
            for (key, time, quote) in [("bid", "bid_time", bid), ("ask", "ask_time", ask)] {
                if let Some((value, ms)) = quote {
                    row[key] = json!(value);
                    row[time] = json!(ms);
                    latest = latest.max(ms);
                } else {
                    row[key] = Value::Null;
                    row[time] = Value::Null;
                }
            }
        }
    }
    ensure!(sides.len() == 4, "Incomplete SPX/SPXW quote coverage");
    ensure!(!strict || priced == rows.len(), "Incomplete quote chain");
    let timestamp = Stamp::from_timestamp_millis(latest).context("Invalid timestamp")?;
    Ok(
        json!({"source":"dxfeed-demo","timestamp":iso(timestamp),"occ_received_at":iso(received),"received_at":iso(clock()),
        "coverage":{"requested":rows.len(),"priced":priced,"received":returned,"valid":valid},
        "data":{"symbol":"SPX","options":rows}}),
    )
}

pub fn fetch_chain(root: &Path) -> Result<Value> {
    price_chain(&fetch_series(root)?, fetch, Utc::now)
}

/// Keep personal exports separate from verification archives. A partial
/// response can never replace a verified snapshot.
pub fn sync(root: &Path, mode: &str, verify: bool) -> Result<Value> {
    let mut feed = if mode == "dx-live" {
        Some(crate::licensed::Feed::from_env()?)
    } else {
        None
    };
    sync_with_feed(root, mode, verify, feed.as_mut())
}

pub fn sync_with_feed(
    root: &Path,
    mode: &str,
    verify: bool,
    feed: Option<&mut crate::licensed::Feed>,
) -> Result<Value> {
    let (snapshot, verification) = match mode {
        "inventory" if !verify => (inventory(&fetch_series(root)?, Utc::now())?, None),
        "dx-demo" => (
            price_with_policy(&fetch_series(root)?, fetch, Utc::now, verify)?,
            None,
        ),
        "eod" | "snapshot" => (
            crate::theta::snapshot(root, mode == "snapshot", verify)?,
            None,
        ),
        "dx-live" => feed
            .context("Missing dxFeed credentials")?
            .snapshot(root, verify)?,
        _ => anyhow::bail!("Unsupported sync mode or verification flag"),
    };
    let name = if verify {
        format!("{mode}-verified")
    } else {
        mode.to_string()
    };
    let path = root.join("runtime/spx").join(format!("{name}.json"));
    save(&path, &snapshot)?;
    let mut status = json!({"snapshot":name, "timestamp":snapshot["timestamp"],
        "contracts":snapshot["data"]["options"].as_array().unwrap().len(),
        "coverage":snapshot["coverage"]});
    if let Some(v) = verification {
        status["verification"] = v;
    }
    Ok(status)
}

fn save(path: &Path, snapshot: &Value) -> Result<()> {
    use crate::{calendar::timestamp, files};
    let time = |v: &Value| {
        timestamp(
            v["timestamp"]
                .as_str()
                .context("Missing snapshot timestamp")?,
        )
    };
    let _guard = files::lock(&path.with_extension("lock"), true)?;
    let current = time(snapshot)?;
    if let Some(previous) = files::read_optional(path)? {
        ensure!(current >= time(&previous)?, "Refusing older data");
    }
    files::atomic(path, snapshot)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn strict_and_partial_exports_preserve_inventory_and_previous_time() -> Result<()> {
        let now = crate::calendar::timestamp("2026-12-28T15:00:00Z")?;
        let rows: Vec<_> = ["SPX", "SPXW"]
            .into_iter()
            .flat_map(|root| {
                [100., 100.125].map(|strike| {
                    json!({"root":root,"expiration":"2027-01-15","rights":"CP","strike":strike,
                   "call_oi":7,"put_oi":2})
                })
            })
            .collect();
        let report = json!({"series":rows});
        let initial = inventory(&report, now)?;
        assert_eq!(
            initial["data"]["options"][2]["option"],
            "SPX270115C00100125"
        );
        let fetch = |names: &[String]| {
            let mut events = json!({});
            for name in names {
                let ask = if name.ends_with(".125") { 0.5 } else { 1.5 };
                events[name] = json!({"eventSymbol":name,"bidPrice":1.0,"askPrice":ask,
                    "bidTime":now.timestamp_millis(),"askTime":now.timestamp_millis()});
            }
            Ok(json!({"status":"OK","Quote":events}))
        };
        assert!(price_with_policy(&report, fetch, || now, true).is_err());
        let v = price_with_policy(&report, fetch, || now, false)?;
        assert_eq!(
            v["coverage"],
            json!({"requested":8,"received":8,"valid":4,"priced":4})
        );
        assert!(v["data"]["options"][2]["bid"].is_null());
        let tmp = tempfile::tempdir()?;
        let path = tmp.path().join("inventory.json");
        save(&path, &initial)?;
        assert!(save(&path, &json!({"timestamp":"2026-12-28T14:59:59Z"})).is_err());
        assert_eq!(crate::files::read_json(&path)?, initial);
        assert!(sync(tmp.path(), "inventory", true).is_err());
        Ok(())
    }
}
