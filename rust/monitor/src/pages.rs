//! Public Pages artifacts. No access to private broker, snapshot or archive inputs.
mod series;
use crate::read_json;
use anyhow::{Context, Result, bail, ensure};
use chrono::{DateTime, Datelike, NaiveDate as Day, SecondsFormat, Utc};
use monitor_collector::{
    calendar::Calendar,
    provider::{baseline, curves, download},
};
use serde_json::{Value as V, json};
use std::{collections::HashMap, io::Write, path::Path};
const GROUPS: [&str; 6] = [
    "rates",
    "liquidity",
    "positions",
    "combined",
    "pressure",
    "seven",
];
fn date(v: &V) -> Result<Day> {
    let raw = v.as_str().context("Expected ISO date")?;
    let day: Day = raw.parse()?;
    ensure!(day.to_string() == raw && day.year() > 0, "Invalid date");
    Ok(day)
}
fn validate(group: &str, rows: &V, cutoff: Day) -> Result<V> {
    let count = match group {
        "liquidity" => 52,
        "combined" | "positions" => 1,
        "rates" | "pressure" | "seven" => 126,
        _ => bail!("Invalid group"),
    };
    let rows = rows
        .as_array()
        .filter(|a| a.len() >= count)
        .context("Incomplete series")?;
    let rows = &rows[rows.len() - count..];
    let mut previous = Day::MIN;
    let config: V =
        serde_json::from_str(include_str!("../../../config/mechanical_flow_params.json"))?;
    let weights = [
        "cta",
        "leveraged_etf_current_day",
        "liquidity",
        "momentum_unwind",
        "leadership_rotation",
        "leverage_stock",
        "forced_flow_confirmation",
    ]
    .map(|k| {
        config["composite_weights"][k]
            .as_f64()
            .expect("configured model weights")
    });
    for (i, r) in rows.iter().enumerate() {
        let day = date(&r[0])?;
        ensure!(
            previous < day && day <= cutoff,
            "Future, duplicate or unordered date"
        );
        previous = day;
        let values = r.as_array().context("Expected series row")?[1..]
            .iter()
            .map(V::as_f64)
            .collect::<Option<Vec<_>>>()
            .context("Invalid numeric fields")?;
        let v = &values[..];
        match group {
            "rates" => ensure!(
                v.len() == 3 && v.iter().all(|x| *x > -10. && *x < 50.),
                "Invalid yield"
            ),
            "liquidity" => ensure!(
                v.len() == 3
                    && day.weekday() == chrono::Weekday::Wed
                    && v.iter().all(|x| *x >= 0.)
                    && v[0] > v[1] + v[2],
                "Invalid Fed balance sheet"
            ),
            "combined" | "positions" => ensure!(
                v.len() == 12
                    && v.chunks_exact(3)
                        .all(|c| c[0] > 0. && c[1].abs().max(c[2].abs()) <= c[0]),
                "Invalid positions"
            ),
            _ => {
                let stride = if group == "seven" { 8 } else { 5 };
                let last = i == count - 1;
                ensure!(
                    v.len() == stride * if last { 8 } else { 1 }
                        && v.iter().all(|x| (0.0..=100.0).contains(x)),
                    "Invalid factors"
                );
                ensure!(
                    !last || v[..stride] == v[4 * stride..5 * stride],
                    "Zero shock mismatch"
                );
                if group == "seven" {
                    for block in v.chunks_exact(stride) {
                        let total: f64 = weights.iter().zip(&block[1..]).map(|(w, x)| w * x).sum();
                        ensure!((total - block[0]).abs() <= 0.011, "Inconsistent score");
                    }
                }
            }
        }
    }
    Ok(json!(rows))
}
fn observations(text: &str, rates: bool) -> Result<Vec<V>> {
    let names = if rates {
        ["2 Yr", "10 Yr", "30 Yr"]
    } else {
        ["WALCL", "WDTGAL", "WLRRAOL"]
    };
    let mut out = Vec::new();
    for row in csv::Reader::from_reader(text.as_bytes()).deserialize::<HashMap<String, String>>() {
        let row = row?;
        let get = |name: &str| {
            row.get(name)
                .map(String::as_str)
                .context("Missing CSV field")
        };
        let fields = names.map(get).into_iter().collect::<Result<Vec<_>>>()?;
        if fields.iter().any(|s| matches!(*s, "" | "." | "N/A")) {
            continue;
        }
        let date = if rates {
            Day::parse_from_str(get("Date")?, "%m/%d/%Y")?
        } else {
            get("observation_date")?.parse()?
        };
        ensure!(
            rates || date.weekday() == chrono::Weekday::Wed,
            "Unexpected observation day"
        );
        let mut row = vec![json!(date)];
        for s in fields {
            let n = s.parse::<f64>()?;
            ensure!(n.is_finite(), "Non-finite observation");
            row.push(json!(n))
        }
        out.push(V::Array(row));
    }
    out.sort_by(|a, b| a[0].as_str().cmp(&b[0].as_str()));
    Ok(out)
}
fn positions(text: &str) -> Result<V> {
    let names = [
        "S&P 500 CONSOLIDATED",
        "NASDAQ-100 CONSOLIDATED",
        "DJIA CONSOLIDATED",
        "VIX FUTURES",
    ];
    let mut selected: [Option<(String, [i64; 3])>; 4] = Default::default();
    for record in csv::ReaderBuilder::new()
        .has_headers(false)
        .flexible(true)
        .from_reader(text.as_bytes())
        .records()
    {
        let r = record?;
        if r.len() < 87 {
            continue;
        }
        let Some(i) = names.iter().position(|n| r[0].to_uppercase().contains(n)) else {
            continue;
        };
        if matches!(r[7].trim(), "" | ".") {
            continue;
        }
        let number = |i: usize| r[i].trim().parse::<i64>();
        let oi = number(7)?;
        if oi == 0 || selected[i].as_ref().is_some_and(|x| x.1[0] >= oi) {
            continue;
        }
        let net = |i: usize| -> Result<i64> {
            number(i)?
                .checked_sub(number(i + 1)?)
                .context("Invalid CFTC position")
        };
        selected[i] = Some((r[2].trim().to_owned(), [oi, net(11)?, net(14)?]));
    }
    let mut row = vec![];
    for item in selected {
        let (day, values) = item.context("Missing CFTC series")?;
        if row.is_empty() {
            row.push(json!(day))
        }
        ensure!(row[0] == day, "Mixed report dates");
        row.extend(values.map(V::from))
    }
    Ok(json!([row]))
}
fn collect(root: &Path, group: &str, day: Day, completed: Day) -> Result<V> {
    let mut result = json!({});
    let rows=match group{
        "rates"=>{
            let source=|year:i32|download(&format!("https://home.treasury.gov/resource-center/data-chart-center/interest-rates/daily-treasury-rates.csv/{year}/all?type=daily_treasury_yield_curve&field_tdr_date_value={year}&page&_format=csv"));
            let mut texts=vec![source(day.year())?];
            let mut rows=observations(&texts[0],true)?;
            if rows.len()<126{
                texts.insert(0,source(day.year()-1)?);
                let mut prior=observations(&texts[0],true)?;prior.append(&mut rows);rows=prior;
            }
            if let Ok(groups)=texts.iter().map(|t|curves(t,&day.to_string())).collect::<Result<Vec<_>>>(){
                let all=groups.iter().filter_map(V::as_array).flatten().collect::<Vec<_>>();
                result["curves"]=json!(&all[all.len().saturating_sub(30)..]);
            }
            V::Array(rows)
        },
        "liquidity"=>V::Array(observations(&download("https://fred.stlouisfed.org/graph/fredgraph.csv?id=WALCL,WDTGAL,WLRRAOL")?,false)?),
        "positions"=>positions(&download("https://www.cftc.gov/dea/newcot/FinFutWk.txt")?)?,
        "combined"=>positions(&download("https://www.cftc.gov/dea/newcot/FinComWk.txt")?)?,
        "pressure"=>monitor_models::evaluate(json!({"op":"pressure","text":download("https://fred.stlouisfed.org/graph/fredgraph.csv?id=SP500")?,"cutoff":day})).map_err(anyhow::Error::msg)?,
        "seven"=>{
            let mut b=baseline(root,&completed.to_string())?;
            result["study"]=b["study"].take();
            if b["intraday"].as_object().is_some_and(|o|!o.is_empty()){result["intraday"]=b["intraday"].take()}
            b["rows"].take()
        }
        _=>bail!("Unknown series")
    };
    result["rows"] = rows;
    Ok(result)
}
fn backup(group: &str, prior: &V, now: DateTime<Utc>) -> Result<V> {
    let stamp = DateTime::parse_from_rfc3339(prior["fetched"].as_str().context("Missing stamp")?)?;
    ensure!(stamp <= now, "Future backup");
    Ok(
        json!({"rows":validate(group,&prior["rows"],stamp.date_naive())?,"fetched":prior["fetched"],"fallback":true}),
    )
}
fn market(
    now: DateTime<Utc>,
    completed: Day,
    previous: &V,
    mut fetch: impl FnMut(&str) -> Result<V>,
) -> Result<V> {
    let mut out = json!({"checked":now.to_rfc3339_opts(SecondsFormat::Secs,false),"version":1,"completedSession":completed});
    let mut fresh = false;
    for group in GROUPS {
        let prior = backup(group, &previous[group], now).unwrap_or_default();
        let mut attempt = || -> Result<V> {
            let mut data = fetch(group)?;
            let rows = validate(group, &data["rows"], now.date_naive())?;
            let last = |v: &V| {
                v.as_array()
                    .and_then(|a| a.last())
                    .and_then(|r| date(&r[0]).ok())
            };
            ensure!(last(&rows) >= last(&prior["rows"]), "Source regressed");
            data["rows"] = rows;
            data["fallback"] = json!(false);
            data["fetched"] = out["checked"].clone();
            Ok(data)
        };
        out[group] = match attempt().or_else(|_| attempt()) {
            Ok(v) => {
                fresh = true;
                v
            }
            Err(e) => {
                eprintln!("{group} unavailable ({e}), backup {}", !prior.is_null());
                prior
            }
        }
    }
    ensure!(fresh, "No fresh downloads. Keep the previous deployment.");
    Ok(out)
}
fn write(path: &Path, v: &V) -> Result<()> {
    let mut tmp = tempfile::NamedTempFile::new_in(path.parent().unwrap())?;
    serde_json::to_writer(tmp.as_file_mut(), v)?;
    tmp.write_all(b"\n")?;
    tmp.as_file().sync_all()?;
    tmp.persist(path)?;
    Ok(())
}
pub fn run(root: &Path, args: Vec<String>) -> Result<()> {
    let now = Utc::now();
    let day = now.date_naive();
    let today = now
        .with_timezone(&chrono_tz::America::New_York)
        .date_naive();
    let command = args.first().map(String::as_str).unwrap_or("--help");
    if command == "--help" {
        println!(
            "macro-monitor pages market|series [OUTPUT_DIR]\nmacro-monitor pages validate-market|validate-series FILE"
        );
        return Ok(());
    }
    ensure!(args.len() <= 2, "Unexpected arguments");
    if command.starts_with("validate-") {
        let data = read_json(Path::new(args.get(1).context("Missing file")?))?;
        match command {
            "validate-series" => {
                series::validate(&data, today)?;
            }
            "validate-market" => {
                let mut count = 0;
                for g in GROUPS {
                    if !data[g].is_null() {
                        backup(g, &data[g], now)?;
                        count += 1
                    }
                }
                ensure!(count > 0, "No groups present");
            }
            _ => bail!("Unknown validator"),
        }
        return Ok(());
    }
    ensure!(
        matches!(command, "market" | "series"),
        "Unknown Pages command"
    );
    let dir = args
        .get(1)
        .map(std::path::PathBuf::from)
        .unwrap_or_else(|| root.join("docs"));
    std::fs::create_dir_all(&dir)?;
    let file = dir.join(format!("{command}.json"));
    let backup = || {
        download(&format!(
            "https://yamamoto789.github.io/monitor/{command}.json"
        ))
        .ok()
        .and_then(|s| serde_json::from_str(&s).ok())
        .or_else(|| read_json(&file).ok())
        .unwrap_or_default()
    };
    let v = if command == "market" {
        let completed = Calendar::load(root)?.completed(now)?;
        market(now, completed, &backup(), |g| {
            collect(root, g, day, completed)
        })?
    } else {
        let mut c1 = series::download(now)
            .and_then(|v| series::validate(&v, today))
            .or_else(|_| series::validate(&backup(), today))?;
        if let Err(error) = series::add_scope(&mut c1, root, today) {
            eprintln!("OCC directory cross-check unavailable: {error}");
        }
        c1
    };
    write(&file, &v)
}
pub fn check_market(root: &Path) -> Result<()> {
    let day = Calendar::load(root)?.completed(Utc::now())?;
    let symbols = ["SPX", "SPY", "VIX"];
    let (bars, errors) =
        monitor_collector::daily::histories(symbols.map(String::from).to_vec(), day);
    let mut prices = json!({});
    let mut current = true;
    for symbol in symbols {
        let rows = monitor_analytics::py::rows(&bars[symbol]);
        if let Some(last) = rows.last() {
            let complete = last["date"] == day.to_string()
                && (symbol != "SPY" || last["volume"].as_f64().is_some_and(|v| v > 0.));
            current &= complete;
            prices[symbol] = json!({"source":last["source"],"as_of":last["date"],"rows":rows.len(),"status":if complete{"CURRENT"}else{"INCOMPLETE"}});
        } else {
            current = false;
            prices[symbol] = json!({"status":"UNAVAILABLE"});
        }
    }
    let mut validation = V::Null;
    if !bars["SPX"].is_null() && !bars["SPY"].is_null() {
        let v = monitor_models::evaluate(
            json!({"op":"validation","spx":bars["SPX"],"spy":bars["SPY"],"as_of":day.to_string()}),
        )
        .map_err(anyhow::Error::msg)?;
        validation = json!({"scope":"SPX CTA and SPY liquidity only"});
        for key in [
            "observations",
            "history_start",
            "history_end",
            "rejected_lookahead_rows",
            "calibration_status",
        ] {
            validation[key] = v[key].clone();
        }
    }
    println!(
        "{}",
        serde_json::to_string_pretty(
            &json!({"expected_session":day.to_string(),"prices":prices,"errors":errors,"validation":validation})
        )?
    );
    ensure!(
        current && validation["observations"].as_u64().is_some_and(|v| v > 0),
        "Incomplete public prices or validation"
    );
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn no_regression_or_invalid_fallback() {
        let now = "2026-11-19T23:00:00Z".parse::<DateTime<Utc>>().unwrap();
        let rows = |day: &str| json!([[day, 10, 2, 3, 10, 2, 3, 10, 2, 3, 10, 2, 3]]);
        let mut old = json!({"positions":{"rows":rows("2026-11-17"),"fetched":"2026-11-18T19:00:00Z","study":"drop"}});
        let current = || {
            market(now, now.date_naive(), &old, |g| match g {
                "positions" => Ok(json!({"rows":rows("2026-11-10")})),
                "combined" => Ok(json!({"rows":rows("2026-11-17")})),
                _ => bail!("missing"),
            })
        };
        let result = current().unwrap();
        assert_eq!(result["positions"]["fallback"], true);
        assert!(result["positions"].get("study").is_none());
        assert_eq!(result["combined"]["fallback"], false);
        assert!(market(now, now.date_naive(), &old, |_| bail!("down")).is_err());
        old["positions"]["fetched"] = json!("2027-11-19T23:00:00Z");
        assert!(backup("positions", &old["positions"], now).is_err());
    }
    #[test]
    fn factors_checked() {
        let day: Day = "2026-12-28".parse().unwrap();
        let mut rows = V::Array(
            (0..126)
                .map(|i| {
                    let mut row = vec![json!(day - chrono::Duration::days(125 - i))];
                    row.extend(vec![json!(50); if i == 125 { 64 } else { 8 }]);
                    V::Array(row)
                })
                .collect(),
        );
        assert!(validate("seven", &rows, day).is_ok());
        rows[125][33] = json!(51);
        assert!(validate("seven", &rows, day).is_err());
        rows[125][33] = json!(50);
        rows[35][1] = json!(95);
        assert!(validate("seven", &rows, day).is_err());
    }
}
