//! Fixed public HTTPS endpoints only. The transport is injectable for offline replay.
use crate::{calendar, core::*, providers};
use chrono::{DateTime, Datelike, Duration as Delta, NaiveDate as Day, NaiveDateTime};
use chrono_tz::{America::New_York, Asia::Tokyo};
use serde_json::{Value as V, json};
use std::{
    collections::BTreeMap,
    io::Read,
    process::{Command, Stdio},
    sync::{LazyLock, Mutex},
    thread,
    time::{Duration, Instant},
};
type Result<T> = std::result::Result<T, String>;
const SRF: &str = "https://markets.newyorkfed.org/api/rp/repo/all/results/last/250.json";
const MOF: &str =
    "https://www.mof.go.jp/english/policy/jgbs/reference/interest_rate/historical/jgbcme_all.csv";
const BOJ: &str = "https://www.stat-search.boj.or.jp/api/v1/getDataCode";
const PAGE: &str =
    "https://www.cboe.com/markets/us/futures/market-statistics/settlement/futures/daily";
const VX: &str = "https://www-api.cboe.com/us/futures/market_statistics/settlement/csv";
const MAX: u64 = 16 * 1024 * 1024;

fn https(url: &str, budget: Duration) -> Result<String> {
    if budget.is_zero() {
        return Err("Provider deadline exceeded".into());
    }
    let timeout = format!("{:.3}", budget.as_secs_f64().max(0.001));
    let mut child = Command::new("curl")
        .args([
            "-q",
            "--silent",
            "--fail",
            "--proto",
            "=https",
            "--max-time",
            &timeout,
            "--user-agent",
            "options-intelligence-macro/1.0",
            "--write-out",
            "%{http_code}",
            "--url",
            url,
        ])
        .stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::null())
        .spawn()
        .map_err(|_| "Cannot launch HTTPS client")?;
    let mut raw = vec![];
    let read = child
        .stdout
        .take()
        .unwrap()
        .take(MAX + 4)
        .read_to_end(&mut raw);
    if read.is_err() || raw.len() as u64 > MAX + 3 {
        let _ = child.kill();
    }
    let status = child.wait().map_err(|_| "Provider transfer failed")?;
    if !status.success() || read.is_err() || !raw.ends_with(b"200") || raw.len() as u64 > MAX + 3 {
        return Err("Incomplete or invalid provider response".into());
    }
    Ok(String::from_utf8_lossy(&raw[..raw.len() - 3])
        .trim_start_matches('\u{feff}')
        .into())
}
fn rows(text: &str, keys: &[&str], mut f: impl FnMut(&[&str]) -> Result<()>) -> Result<()> {
    let mut csv = csv::ReaderBuilder::new()
        .flexible(true)
        .from_reader(text.as_bytes());
    let header = csv.headers().map_err(|_| "Invalid provider headers")?;
    let cols = keys
        .iter()
        .map(|k| {
            header
                .iter()
                .position(|x| x == *k)
                .ok_or_else(|| format!("Missing column {k}"))
        })
        .collect::<Result<Vec<_>>>()?;
    for record in csv.records() {
        let r = record.map_err(|_| "Invalid provider row")?;
        let values: Vec<_> = cols
            .iter()
            .map(|&i| r.get(i).unwrap_or_default().trim())
            .collect();
        f(&values)?;
    }
    Ok(())
}
fn decimal(s: &str) -> Option<f64> {
    s.parse::<f64>().ok().filter(|v| v.is_finite())
}
fn daily(mut row: V) -> V {
    row["status"] = json!(OK);
    row["available_at"] = row["published_at"].clone();
    row["publication_quality"] = row["metadata"]
        .get("publication_quality")
        .cloned()
        .unwrap_or(json!("UNKNOWN"));
    row["publication_policy"] = row["metadata"]["publication_policy"].clone();
    row
}
fn date(raw: &str, fmt: &str) -> Option<Day> {
    Day::parse_from_str(raw, fmt)
        .ok()
        .filter(|d| (2000..=2099).contains(&d.year()))
}
fn fred(id: &str, text: &str, today: Day, start: Day) -> Result<V> {
    let (units, lag, fresh) = match id {
        "SOFR" | "EFFR" | "TGCRRATE" => ("percent", 1, 3),
        "IORB" => ("percent", 0, 3),
        "WALCL" | "WRESBAL" | "WDTGAL" => ("USD millions", 1, 10),
        "RRPONTSYD" => ("USD billions", 0, 3),
        "TLAACBW027SBOG" => ("USD billions", 2, 12),
        "DTWEXBGS" => ("index", 1, 4),
        "DEXJPUS" => ("JPY per USD", 1, 4),
        "DCOILWTICO" => ("USD per barrel", 1, 5),
        _ => ("percent", 1, 4),
    };
    let mut out = vec![];
    rows(text, &["observation_date", id], |r| {
        let (Some(d), Some(x)) = (date(r[0], "%Y-%m-%d"), decimal(r[1])) else {
            return Ok(());
        };
        if d < start || d > today {
            return Ok(());
        }
        let et = |d: Day| {
            d.and_hms_opt(16, 15, 0)
                .unwrap()
                .and_local_timezone(New_York)
                .unwrap()
                .fixed_offset()
        };
        let (release, quality, policy, cal) = match id {
            "TLAACBW027SBOG" => {
                let (date, q) = calendar::h8(d)?;
                (et(date),q,"verified Federal Reserve H.8 actual-release exceptions first; otherwise following week Friday 16:15 America/New_York rule with holiday adjustment".to_string(),
                    json!({"calendar_start":"2009-12-23","calendar_end":"2025-12-31","actual_entry_count":4,"coverage_type":"verified_exceptions_only","outside_coverage_quality":"OFFICIAL_RULE"}))
            }
            "DTWEXBGS" | "DEXJPUS" => {
                let sunday = d + Delta::days((6 - d.weekday().num_days_from_monday()).into());
                (
                    et(calendar::add(sunday, 1, false)?),
                    "OFFICIAL_RULE",
                    "Fed H.10, following Monday 16:15 ET or next business day".to_string(),
                    V::Null,
                )
            }
            _ => (
                calendar::add(d, lag, false)?
                    .and_hms_micro_opt(23, 59, 59, 999999)
                    .unwrap()
                    .and_utc()
                    .fixed_offset(),
                "CONSERVATIVE_ESTIMATE",
                format!(
                    "observation date + {lag} business-day documented lag; date-only fallback is explicit end-of-day UTC"
                ),
                V::Null,
            ),
        };
        let age = (today - release.date_naive()).num_days();
        let published = iso(release);
        out.push(daily(json!({"series_id":id,"source":"Federal Reserve Bank of St. Louis (FRED)","source_url":format!("https://fred.stlouisfed.org/series/{id}"),
            "value":x,"observation_date":d,"published_at":published,"release_date":release.date_naive(),
            "frequency":if fresh>=10{"weekly"}else{"daily"},"units":units,"stale":age>fresh,"age_days":age,
            "quality":"official_public_current_vintage_release_lag_approximation","metadata":{"fred_api_key_used":false,"fred_realtime_start":null,
            "release_date":release.date_naive(),"available_at":published,"publication_quality":quality,"publication_policy":policy,
            "publication_calendar":cal,"alfred_vintage":false,"historical_revision_risk":true,"fresh_days":fresh}})));
        Ok(())
    })?;
    out.sort_by(|a, b| day(a).cmp(day(b)));
    Ok(V::Array(out))
}

fn srf(text: &str) -> Result<V> {
    let data: V = serde_json::from_str(text).map_err(|_| "Invalid NY Fed response")?;
    let mut grouped: BTreeMap<&str, (f64, Time, Vec<&V>)> = BTreeMap::new();
    for r in data["repo"]["operations"]
        .as_array()
        .ok_or("Missing NY Fed operations")?
    {
        let Some(d) = s(pick(&r["operationDate"], &r["operation_date"])).get(..10) else {
            continue;
        };
        let Some(x) = num(&r["totalAmtAccepted"]).filter(|x| *x >= 0.) else {
            continue;
        };
        let parse = |s: &str| {
            DateTime::parse_from_rfc3339(s).ok().or_else(|| {
                s.replace(' ', "T")
                    .parse::<NaiveDateTime>()
                    .ok()?
                    .and_local_timezone(New_York)
                    .single()
                    .map(|v| v.fixed_offset())
            })
        };
        let stamp = s(pick(&r["lastUpdated"], &r["published_at"]));
        let release = s(&r["releaseTime"]);
        let Some(t) = parse(stamp)
            .or_else(|| parse(release))
            .or_else(|| parse(&format!("{d}T{}:00", release.get(..5)?)))
        else {
            continue;
        };
        if date(d, "%Y-%m-%d").is_none() {
            continue;
        }
        let e = grouped.entry(d).or_insert((0., t, vec![]));
        e.0 += x;
        e.1 = e.1.max(t);
        e.2.push(&r["operationId"]);
    }
    Ok(V::Array(grouped.into_iter().map(|(d,(total,t,ids))|daily(json!({"value":total/1e6,"observation_date":d,"published_at":iso(t),
        "frequency":"daily aggregate","units":"USD millions","source":"Federal Reserve Bank of New York","series_id":"SRF_TAKEUP","source_url":SRF,
        "stale":false,"age_days":null,"quality":"official_public","metadata":{"operation_count":ids.len(),"amount_input_units":"USD",
        "aggregation":"sum(totalAmtAccepted) across all repo operations by operationDate","operation_ids":ids,"fresh_days":4}}))).collect()))
}

fn index(id: &str, text: &str, today: Day, url: &str) -> Result<V> {
    let mut out = vec![];
    rows(text, &["DATE", "CLOSE"], |r| {
        if let (Some(d), Some(x)) = (
            Day::parse_from_str(r[0], "%m/%d/%Y")
                .ok()
                .filter(|d| *d <= today),
            decimal(r[1]).filter(|v| *v > 0.),
        ) {
            let age = (today - d).num_days();
            out.push(daily(json!({"value":x,"observation_date":d,"published_at":d,"frequency":"daily","units":"index points",
                "source":"Cboe Global Indices","series_id":id,"source_url":url,"age_days":age,"stale":age>4,
                "quality":"official_public_close","metadata":{"field":"CLOSE","publication_policy":"official daily close; date-granularity","fresh_days":4}})));
        }
        Ok(())
    })?;
    out.sort_by(|a, b| day(a).cmp(day(b)));
    if out.is_empty() {
        return Err(format!("{id}: no usable index history"));
    }
    Ok(V::Array(out))
}
fn contracts(raw: &str, d: Day, today: Day) -> Result<V> {
    let mut out = vec![];
    let age = (today - d).num_days();
    rows(
        raw,
        &["Product", "Symbol", "Expiration Date", "Price"],
        |r| {
            if !r[0].eq_ignore_ascii_case("VX") {
                return Ok(());
            }
            let symbol = r[1].to_ascii_uppercase();
            let monthly = symbol.strip_prefix("VX/").is_some_and(|v| {
                matches!(v.len(), 2 | 3)
                    && b"FGHJKMNQUVXZ".contains(&v.as_bytes()[0])
                    && v.as_bytes()[1..].iter().all(u8::is_ascii_digit)
            });
            if let (Some(exp), Some(x)) =
                (date(r[2], "%Y-%m-%d"), decimal(r[3]).filter(|v| *v > 0.))
            {
                out.push(json!({"symbol":symbol,"expiration":exp,"settlement":x,"is_weekly":!monthly,
                "contract_type":if monthly{"standard_monthly"}else{"weekly"},"observation_date":d,"published_at":d,"frequency":"daily settlement",
                "units":"index points","source":"Cboe Futures Exchange (CFE)","series_id":symbol,"source_url":VX,"stale":age>4,
                "age_days":age,"quality":"official_public_settlement","status":OK,"metadata":{"product":"VX",
                "publication_policy":"official daily settlement; date-granularity","fresh_days":4}}));
            }
            Ok(())
        },
    )?;
    Ok(V::Array(out))
}
fn pair<T: Send>(keys: [&str; 2], fetch: impl Fn(&str) -> T + Sync) -> [T; 2] {
    thread::scope(|scope| {
        let first = scope.spawn(|| fetch(keys[0]));
        let second = fetch(keys[1]);
        [first.join().expect("provider worker"), second]
    })
}

fn curve(as_of: Time, get: &(impl Fn(&str) -> Result<String> + Sync)) -> Result<V> {
    let page = get(PAGE)?;
    let target = page
        .split_once("Settlement Prices for")
        .and_then(|(_, s)| {
            s.as_bytes()
                .windows(10)
                .take(101)
                .find_map(|w| date(std::str::from_utf8(w).ok()?, "%Y-%m-%d"))
        })
        .ok_or("Missing Cboe settlement date")?;
    let today = as_of.date_naive();
    let first = today.min(target);
    for range in [0..3, 3..10] {
        // Preserve descending date order regardless of worker completion order.
        let candidates = thread::scope(|scope| {
            let requests: Vec<_> = range
                .map(|i| {
                    let d = first - Delta::days(i);
                    scope.spawn(move || {
                        let rows = contracts(&get(&format!("{VX}?dt={d}"))?, d, today)?;
                        let close = timestamp(&d.to_string())?;
                        Ok::<_, String>((close, rows))
                    })
                })
                .collect();
            requests
                .into_iter()
                .filter_map(|r| r.join().ok()?.ok())
                .collect::<Vec<_>>()
        });
        for (close, rows) in candidates {
            if crate::components::standard_vx(&rows, close).is_empty() {
                continue;
            }
            if crate::components::standard_vx(&rows, as_of).len() >= 3 {
                return Ok(
                    json!({"status":OK,"reason":null,"vx_contracts":rows,"historical_roll_rule":"ACTUAL_CFE_STANDARD_MONTH_CONTRACTS_ORDERED_BY_EXPIRY"}),
                );
            }
            return Err(
                "VX settlements: fewer than three standard-month contracts were available".into(),
            );
        }
    }
    Err("VX settlements: fewer than three standard-month contracts were available".into())
}
fn japan_row(mut row: V, d: Day, as_of: Time) -> Result<Option<V>> {
    let id = s(&row["series_id"]);
    let published = calendar::add(d, 1, true)?;
    let local = match id {
        "TONAR" => published.and_hms_opt(10, 0, 0),
        "BOJ_POLICY" => published.and_hms_micro_opt(23, 59, 59, 999999),
        _ => published.and_hms_opt(9, 30, 0),
    }
    .unwrap()
    .and_local_timezone(Tokyo)
    .unwrap()
    .fixed_offset();
    if local > as_of {
        return Ok(None);
    }
    let age = (as_of.with_timezone(&Tokyo).date_naive() - published).num_days();
    row["quality"] = json!(if id == "BOJ_POLICY" {
        "official_public_proxy"
    } else {
        "official_public"
    });
    row["observation_date"] = json!(d);
    row["published_at"] = json!(iso(local));
    row["frequency"] = json!("daily");
    row["units"] = json!("percent");
    row["age_days"] = json!(age);
    row["stale"] = json!(age > 4);
    Ok(Some(daily(row)))
}
fn japan_health(mut data: V, errors: V, source: &str) -> V {
    let total = fields(&data).count();
    let n = fields(&data).filter(|(_, a)| !list(a).is_empty()).count();
    data["status"] = json!(status(n == total, n > 0));
    data["provider_health"] = json!({"status":if n==0{"ERROR"}else{s(&data["status"])},"available_series":n,"configured_series":total,"errors":errors,"sources":[source]});
    data
}
fn mof(text: &str, as_of: Time, start: Day) -> Result<V> {
    let header = if text.starts_with("Date,") {
        0
    } else {
        text.find("\nDate,").ok_or("Missing MOF JGB header")? + 1
    };
    let keys = ["2Y", "5Y", "10Y", "30Y"];
    let mut out = json!({"jp2y":[],"jp5y":[],"jp10y":[],"jp30y":[]});
    rows(&text[header..], &["Date", "2Y", "5Y", "10Y", "30Y"], |r| {
        let Some(d) = date(r[0], "%Y/%m/%d")
            .filter(|d| *d >= start && *d <= as_of.with_timezone(&Tokyo).date_naive())
        else {
            return Ok(());
        };
        for (tenor, raw) in keys.iter().zip(&r[1..]) {
            let Some(x) = decimal(raw) else { continue };
            let row = json!({"value":x,"source":"Japan Ministry of Finance","series_id":format!("JP{tenor}"),"source_url":MOF,"metadata":{"tenor":tenor,
                "fresh_days":4,"publication_policy":"15:00 JST market close; 09:30 JST next business day release","publication_quality":"OFFICIAL_RULE",
                "holiday_calendar":"JapanBusinessCalendar 2000-2099; national/substitute/citizens holidays and Dec29-Jan3 closures"}});
            if let Some(v) = japan_row(row, d, as_of)? {
                out[format!("jp{}", tenor.to_lowercase())]
                    .as_array_mut()
                    .unwrap()
                    .push(v);
            }
        }
        Ok(())
    })?;
    Ok(japan_health(out, json!({}), MOF))
}
fn boj(id: &str, as_of: Time, start: Day, get: &impl Fn(&str) -> Result<String>) -> Result<V> {
    let overnight = id == "tonar";
    let (db, code, name) = if overnight {
        (
            "FM01",
            "STRDCLUCON",
            "Uncollateralized Overnight Call Rate (average)",
        )
    } else {
        ("IR01", "MADR1Z@D", "Basic Discount and Basic Loan Rate")
    };
    let url = format!("{BOJ}?lang=en&db={db}&code={}", code.replace('@', "%40"));
    let raw = get(&format!("{url}&startDate={}", start.format("%Y%m")))?;
    let data: V = serde_json::from_str(&raw).map_err(|_| "Invalid BOJ JSON")?;
    if num(&data["STATUS"]) != Some(200.) {
        return Err("BOJ API returned no result set".into());
    }
    let set = &data["RESULTSET"][0]["VALUES"];
    let mut out = vec![];
    for (day, x) in list(&set["SURVEY_DATES"]).iter().zip(list(&set["VALUES"])) {
        let (Some(d), Some(x)) = (
            date(
                &day.as_str()
                    .map(str::to_owned)
                    .unwrap_or_else(|| day.to_string()),
                "%Y%m%d",
            ),
            num(x),
        ) else {
            continue;
        };
        if d < start {
            continue;
        }
        let row = json!({"series_id":id.to_ascii_uppercase(),"value":x,"source":"Bank of Japan Time-Series Data Search","source_url":url,
            "metadata":{"name":name,"database":db,"code":code,"fresh_days":4,
            "publication_policy":if overnight{"final TONAR around 10:00 JST next Japan business day"}else{"conservative next Japan business-day end; exact historical intraday archive unavailable"},
            "publication_quality":if overnight{"OFFICIAL_RULE"}else{"CONSERVATIVE_ESTIMATE"},
            "policy_rate_semantics":if overnight{"market overnight rate"}else{"policy context proxy; not policy-balance rate and not the BOJ operating target"},
            "display_name_zh_hant":if overnight{"無擔保隔夜拆款利率（平均）"}else{"日本央行短端政策背景代理"}}});
        if let Some(v) = japan_row(row, d, as_of)? {
            out.push(v);
        }
    }
    Ok(V::Array(out))
}

fn fetch(
    id: &str,
    as_of: Time,
    timeout: Duration,
    transport: impl Fn(&str, Duration) -> Result<String> + Sync + Send + 'static,
) -> Result<V> {
    let clock = Instant::now();
    let get = move |url: &str| transport(url, timeout.saturating_sub(clock.elapsed()));
    let today = as_of.date_naive();
    let start = (as_of.with_timezone(&Tokyo).date_naive() - Delta::days(3650))
        .with_day(1)
        .unwrap();
    match id {
        "fred" => Ok(providers::fred_series(timeout, move |id, start, _| {
            let url =
                format!("https://fred.stlouisfed.org/graph/fredgraph.csv?id={id}&cosd={start}");
            fred(id, &get(&url)?, today, start)
        })),
        "cboe_indices" => {
            let [a, b] = pair(["VIX", "VIX3M"], |id| {
                let url = format!(
                    "https://cdn.cboe.com/api/global/us_indices/daily_prices/{id}_History.csv"
                );
                index(id, &get(&url)?, today, &url)
            });
            Ok(json!({"status":OK,"reason":null,"vix":a?,"vix3m":b?}))
        }
        "nyfed_srf" => srf(&get(SRF)?),
        "cboe_vx" => curve(as_of, &get),
        "japan_mof" => mof(&get(MOF)?, as_of, start),
        "japan_boj" => {
            let mut data = json!({});
            let mut errors = json!({});
            let keys = ["tonar", "boj_policy"];
            for (key, r) in keys
                .into_iter()
                .zip(pair(keys, |k| boj(k, as_of, start, &get)))
            {
                match r {
                    Ok(rows) => data[key] = rows,
                    Err(e) => {
                        data[key] = json!([]);
                        errors[key] = json!(e);
                    }
                }
            }
            Ok(japan_health(data, errors, BOJ))
        }
        _ => Err("Unknown macro provider".into()),
    }
}
pub(crate) fn collect() -> Result<V> {
    static POOL: LazyLock<Mutex<providers::ProviderPool>> = LazyLock::new(Default::default);
    let mut pool = POOL.lock().map_err(|e| e.to_string())?;
    let as_of = now();
    let budget = Duration::from_secs(5);
    Ok(
        pool.collect(&iso(as_of), budget, budget, move |id, deadline| {
            fetch(id, as_of, deadline, https)
        }),
    )
}

#[cfg(test)]
mod tests {
    use super::*;
    const BUDGET: Duration = Duration::from_secs(4);
    fn fake(url: &str, timeout: Duration) -> Result<String> {
        assert!(url.starts_with("https://") && timeout <= BUDGET);
        let text = match url {
            SRF => {
                r#"{"repo":{"operations":[{"operationDate":"2026-12-22","totalAmtAccepted":2000000,"operationId":"a","releaseTime":"09:30"},
                {"operationDate":"2026-12-22","totalAmtAccepted":"1000000","operationId":"b","lastUpdated":"2026-12-22T16:00:00-05:00"},
                {"operationDate":"2026-12-22","totalAmtAccepted":-2000000,"releaseTime":"16:30"}]}}"#
            }
            MOF => {
                "JGB\nDate,2Y,5Y,10Y,30Y\n1974/01/01,1,2,3,4\n2026/12/21,0.4,0.6,1.1,2.0\n2026/12/29,1,2,3,4\n"
            }
            PAGE => "Settlement Prices for <b>2026-12-24</b>",
            _ if url.starts_with(BOJ) => {
                r#"{"STATUS":200,"RESULTSET":[{"VALUES":{"SURVEY_DATES":[20261221,"20261229"],"VALUES":["0.35",1]}}]}"#
            }
            _ if url.starts_with("https://fred.stlouisfed.org/graph/fredgraph.csv?id=") => {
                let id = url
                    .split_once("id=")
                    .unwrap()
                    .1
                    .split_once("&cosd=")
                    .unwrap()
                    .0;
                assert!(providers::FRED_SERIES.contains(&id));
                return Ok(format!(
                    "observation_date,{id}\n2026-12-10,4\n2026-12-11,.\n2026-12-14,5\n"
                ));
            }
            _ if url.starts_with("https://cdn.cboe.com/") => {
                "DATE,CLOSE\n12/21/2026,15\n12/22/2026,16\n12/23/2026,NaN\n"
            }
            _ if url.ends_with("?dt=2026-12-23") => {
                "Product,Symbol,Expiration Date,Price\nVX,VX/F7,2027-01-19,16.5\nVX,VX/G7,2027-02-19,17\nVX,VX/H27,2027-03-19,17.5\nVX,VXW/H7,2027-03-15,20\n"
            }
            _ => return Err("No synthetic response".into()),
        };
        Ok(text.into())
    }
    #[test]
    fn six_raw_providers_normalize_and_feed_one_snapshot() {
        let at = timestamp("2026-12-24T18:00:00Z").unwrap();
        let mut pool = providers::ProviderPool::default();
        let params = pool.collect(&iso(at), BUDGET, BUDGET, move |id, b| {
            fetch(id, at, b, fake)
        });
        for key in [
            "fred",
            "nyfed_srf",
            "cboe_indices",
            "cboe_vx",
            "japan_mof",
            "japan_boj",
        ] {
            assert_eq!(
                params["provider_health"][key]["status"], "HEALTHY",
                "{key}: {}",
                params["provider_health"][key]
            );
        }
        assert_eq!(fields(&params["series"]).count(), 18);
        assert_eq!(params["srf_rows"][0]["value"], 3.);
        assert_eq!(params["srf_rows"][0]["metadata"]["operation_count"], 2);
        assert_eq!(
            params["srf_rows"][0]["published_at"],
            "2026-12-22T16:00:00-05:00"
        );
        assert_eq!(params["volatility"]["vx_contracts"][3]["is_weekly"], true);
        assert_eq!(list(&params["japan"]["jp2y"]).len(), 1);
        assert_eq!(
            params["japan"]["tonar"][0]["published_at"],
            "2026-12-22T10:00:00+09:00"
        );
        assert_eq!(
            params["japan"]["boj_policy"][0]["published_at"],
            "2026-12-22T23:59:59.999999+09:00"
        );
        let snapshot =
            crate::build_macro_snapshot(std::path::Path::new(env!("CARGO_MANIFEST_DIR")), &params)
                .unwrap();
        assert_eq!(
            snapshot["data_diagnostics"]["providers"]["nyfed_srf"]["observations"],
            1
        );
    }
    #[test]
    fn conservative_observations_wait_for_release() {
        let start = "2020-01-01".parse().unwrap();
        let today = "2026-12-30".parse().unwrap();
        let h8 = fred(
            "TLAACBW027SBOG",
            "observation_date,TLAACBW027SBOG\n2025-12-17,80\n2026-12-16,81",
            today,
            start,
        )
        .unwrap();
        assert_eq!(h8[0]["publication_quality"], "ACTUAL_CALENDAR");
        assert_eq!(h8[0]["available_at"], "2025-12-29T16:15:00-05:00");
        assert_eq!(h8[1]["available_at"], "2026-12-24T16:15:00-05:00");
        let fx = fred(
            "DEXJPUS",
            "observation_date,DEXJPUS\n2026-09-04,149",
            today,
            start,
        )
        .unwrap();
        assert_eq!(fx[0]["available_at"], "2026-09-08T16:15:00-04:00");
        let rates = fred("SOFR", "observation_date,SOFR\n2026-12-24,4", today, start).unwrap();
        assert_eq!(rates[0]["available_at"], "2026-12-28T23:59:59.999999+00:00");
        assert!(
            pit(&rates, timestamp("2026-12-28T21:00:00Z").unwrap())
                .unwrap()
                .is_empty()
        );
        let raw = "Date,2Y,5Y,10Y,30Y\n2026/12/28,1,2,3,4";
        for (hour, expected) in [("09:29", 0), ("09:30", 1)] {
            let as_of = timestamp(&format!("2027-01-04T{hour}:00+09:00")).unwrap();
            assert_eq!(
                list(&mof(raw, as_of, start).unwrap()["jp10y"]).len(),
                expected
            );
        }
    }
    #[test]
    fn invalid_payloads_cannot_create_observations() {
        let at = timestamp("2026-12-24T18:00:00Z").unwrap();
        assert!(fetch("unknown", at, BUDGET, fake).is_err());
        assert!(srf("{}").is_err());
        assert!(curve(at, &|_| Ok("no settlement dates".into())).is_err());
        assert!(index("VIX", "DATE,CLOSE\n12/24/2026,-1", at.date_naive(), "").is_err());
    }
}
