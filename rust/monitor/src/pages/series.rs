use super::*;
use chrono::{Duration, NaiveDate};
use std::{
    collections::{BTreeMap, BTreeSet},
    io::Read,
    process::Command,
};
fn expiry(digits: &str) -> Result<Day> {
    ensure!(
        digits.len() == 6 && digits.bytes().all(|b| b.is_ascii_digit()),
        "Invalid OSI expiry"
    );
    Ok(NaiveDate::parse_from_str(&format!("20{digits}"), "%Y%m%d")?)
}
fn parse(input: impl Read, day: Day) -> Result<V> {
    let mut rows = csv::ReaderBuilder::new().flexible(true).from_reader(input);
    ensure!(
        rows.headers()?
            .iter()
            .take(3)
            .eq(["Cboe Symbol", "OSI Symbol", "Underlying"]),
        "Unexpected C1 header"
    );
    let mut groups: BTreeMap<String, BTreeMap<u32, u8>> = BTreeMap::new();
    for row in rows.records() {
        let row = row?;
        if row.get(2) != Some("SPX") {
            continue;
        }
        let osi = &row[1];
        if !matches!(osi.get(..6), Some("SPX   " | "SPXW  ")) {
            ensure!(
                !matches!(
                    osi.chars().take(6).collect::<String>().trim(),
                    "SPX" | "SPXW"
                ),
                "Malformed root"
            );
            continue;
        }
        ensure!(
            osi.len() == 21 && osi.is_ascii() && osi[13..].bytes().all(|b| b.is_ascii_digit()),
            "Bad OSI symbol"
        );
        let side = match osi.as_bytes()[12] {
            b'C' => 1,
            b'P' => 2,
            _ => bail!("Invalid right"),
        };
        if expiry(&osi[6..12])? < day {
            continue;
        }
        let k = osi[13..].parse::<u32>()?;
        let group = format!("{}{}", osi[..6].trim(), &osi[6..12]);
        let rights = groups.entry(group).or_default().entry(k).or_default();
        ensure!(
            k > 0 && *rights & side == 0,
            "Invalid or duplicate contract"
        );
        *rights |= side;
    }
    ensure!(
        !groups.is_empty() && groups.values().all(|m| m.values().all(|v| *v == 3)),
        "Missing call or put"
    );
    let count = groups.values().map(BTreeMap::len).sum::<usize>() * 2;
    let series: V = groups
        .into_iter()
        .map(|(k, m)| (k, json!(m.into_keys().collect::<Vec<_>>())))
        .collect();
    Ok(json!({"date":day,"count":count,"series":series}))
}
fn directory(v: &V, today: Day) -> Result<V> {
    let day = date(&v["date"])?;
    let groups = v["series"].as_object().context("Missing series")?;
    ensure!(
        (0..=6).contains(&(today - day).num_days()) && (30..=300).contains(&groups.len()),
        "Stale or incomplete directory"
    );
    let mut roots = BTreeSet::new();
    let mut count = 0;
    for (key, values) in groups {
        let root = if key.starts_with("SPXW") {
            "SPXW"
        } else {
            "SPX"
        };
        ensure!(
            expiry(key.strip_prefix(root).context("Invalid root")?)? >= day,
            "Expired series"
        );
        roots.insert(root);
        let mut prior = 0;
        for item in values
            .as_array()
            .filter(|a| !a.is_empty())
            .context("Missing strikes")?
        {
            prior = item
                .as_u64()
                .filter(|k| *k > prior && *k < 100_000_000)
                .context("Invalid strike or order")?;
            count += 2;
        }
    }
    ensure!(
        roots.len() == 2 && (10000..=60000).contains(&count) && v["count"] == count,
        "Unexpected C1 coverage"
    );
    Ok(json!({"date":day,"count":count,"series":groups}))
}

// An independent universe, never a subset chosen by quote availability.
// Expose C1 identifiers only. OCC open interest stays out of Pages artifacts.
fn check_scope(c1: &V, occ: &V) -> Result<()> {
    ensure!(occ["date"] == c1["date"], "Directory dates differ");
    let count = occ["count"].as_u64().context("Missing OCC count")?;
    let listed = c1["count"].as_u64().context("Missing C1 count")?;
    ensure!(
        count < listed && count * 10 >= listed * 9,
        "Unexpected OCC coverage"
    );
    for (key, strikes) in occ["series"].as_object().context("Missing OCC series")? {
        let values = c1["series"][key].as_array().context("Unknown OCC expiry")?;
        for strike in strikes.as_array().context("Missing OCC strikes")? {
            ensure!(
                values
                    .binary_search_by_key(&strike.as_u64(), V::as_u64)
                    .is_ok(),
                "Unknown OCC strike"
            );
        }
    }
    Ok(())
}

pub(super) fn validate(v: &V, today: Day) -> Result<V> {
    let mut c1 = directory(v, today)?;
    if let Some(scope) = v.get("occ") {
        let occ = directory(scope, today)?;
        check_scope(&c1, &occ)?;
        if date(&occ["date"])? == today {
            c1["occ"] = occ;
        }
    }
    Ok(c1)
}

fn occ_directory(report: &V, today: Day) -> Result<V> {
    let mut groups: BTreeMap<String, BTreeSet<u32>> = BTreeMap::new();
    let rows = report["series"].as_array().context("Missing OCC rows")?;
    for row in rows {
        ensure!(row["rights"] == "CP", "Unpaired OCC strike");
        let day = date(&row["expiration"])?;
        let root = row["root"].as_str().context("Missing OCC root")?;
        let strike = (row["strike"].as_f64().context("Missing strike")? * 1000.).round() as u32;
        ensure!(
            groups
                .entry(format!("{root}{}", day.format("%y%m%d")))
                .or_default()
                .insert(strike),
            "Duplicate OCC strike"
        );
    }
    directory(
        &json!({"date":today,"count":rows.len()*2,"series":groups}),
        today,
    )
}

pub(super) fn add_scope(c1: &mut V, root: &Path, today: Day) -> Result<()> {
    if date(&c1["date"])? != today {
        return Ok(());
    }
    let occ = occ_directory(&monitor_collector::quotes::fetch_series(root)?, today)?;
    if occ == *c1 {
        return Ok(());
    }
    check_scope(c1, &occ)?;
    c1["occ"] = occ;
    Ok(())
}
pub(super) fn download(now: DateTime<Utc>) -> Result<V> {
    let tmp = tempfile::tempdir()?;
    let body = tmp.path().join("series.csv");
    let headers = tmp.path().join("headers");
    let status=Command::new("curl").args(["-q","-fsSL","--proto","=https","--proto-redir","=https","--max-time","100","--retry","1","--max-filesize","200000000","-D"]).arg(&headers).arg("-o").arg(&body)
        .arg("https://cdn.cboe.com/data/us/options/market_statistics/symbol_reference/cone-all-series.csv").status()?;
    ensure!(
        status.success() && body.metadata()?.len() <= 200_000_000,
        "C1 download failed"
    );
    let text = std::fs::read_to_string(headers)?;
    let stamp = text
        .lines()
        .rev()
        .filter_map(|s| s.split_once(':'))
        .find(|(k, _)| k.eq_ignore_ascii_case("last-modified"))
        .context("Missing C1 date")?
        .1;
    let stamp = DateTime::parse_from_rfc2822(stamp.trim())?;
    ensure!(
        stamp <= now + Duration::minutes(5) && stamp >= now - Duration::days(6),
        "Invalid C1 date"
    );
    parse(
        std::fs::File::open(body)?,
        stamp
            .with_timezone(&chrono_tz::America::New_York)
            .date_naive(),
    )
}
#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn occ_scope_is_a_same_day_subset_without_positions() {
        let today: Day = "2026-12-30".parse().unwrap();
        let mut rows = vec![];
        for day in 1..=30 {
            for strike in 7000..7170 {
                rows.push(json!({"root":if day==15 {"SPX"} else {"SPXW"},
                    "expiration":format!("2027-01-{day:02}"),"strike":strike,"rights":"CP",
                    "call_oi":123,"put_oi":456}));
            }
        }
        let mut report = json!({"series":rows});
        let occ = occ_directory(&report, today).unwrap();
        assert_eq!(occ.as_object().unwrap().len(), 3);
        assert_eq!(occ["count"], 10200);
        let mut c1 = occ.clone();
        c1["series"]["SPXW270101"]
            .as_array_mut()
            .unwrap()
            .push(json!(8000000));
        c1["count"] = json!(10202);
        c1["occ"] = occ;
        assert_eq!(validate(&c1, today).unwrap(), c1);
        assert!(
            validate(&c1, today.succ_opt().unwrap())
                .unwrap()
                .get("occ")
                .is_none()
        );
        c1["occ"]["series"]["SPXW270101"][0] = json!(6999000);
        assert!(validate(&c1, today).is_err());
        report["series"][0]["rights"] = json!("C");
        assert!(occ_directory(&report, today).is_err());
    }

    #[test]
    fn verify_rights() {
        let day = "2026-11-17".parse().unwrap();
        let a = "Cboe Symbol,OSI Symbol,Underlying\nX,SPXW  261117C05600000,SPX\n";
        let b = "Y,SPXW  261117P05600000,SPX\n";
        assert!(parse(a.as_bytes(), day).is_err());
        assert_eq!(
            parse(format!("{a}{b}").as_bytes(), day).unwrap()["series"]["SPXW261117"],
            json!([5600000])
        );
        assert!(parse(format!("{a}{b}{b}").as_bytes(), day).is_err());
    }
}
