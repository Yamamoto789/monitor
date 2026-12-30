//! Public provider boundaries and the two full-path GET handlers.
//! Only the two explicit routes can trigger downloads. Query data never enters a URL.
use crate::{
    Calendar, Result,
    calendar::utc_string,
    estimate::{Report, Surface, estimate},
    occ,
};
use chrono::{DateTime, NaiveDate, NaiveDateTime, Utc};
use serde_json::{Value, json};
use std::{
    collections::HashMap,
    fs,
    path::{Path, PathBuf},
    process::Command,
    sync::Mutex,
    thread,
    time::{Duration, Instant},
};

const OCC: &str = "/api/options/occ";
const ESTIMATE: &str = "/api/options/spx-estimate";

#[derive(Clone, Copy)]
pub(crate) enum Feed {
    Series,
    Volume,
    Grid,
}

fn download(feed: Feed, day: NaiveDate) -> Result<String> {
    let url = match feed {
        Feed::Series => {
            "https://marketdata.theocc.com/series-search?symbolType=U&symbol=SPX".to_owned()
        }
        Feed::Volume => format!(
            "https://marketdata.theocc.com/volume-query?reportDate={}&format=csv&volumeQueryType=O&symbolType=U&symbol=SPX&reportType=D&accountType=ALL&productKind=OIND&porc=BOTH",
            day.format("%Y%m%d")
        ),
        Feed::Grid => "https://lab.flashalpha.com/v1/surface/SPX".to_owned(),
    };
    let (limit, timeout, agent, accept) = match feed {
        Feed::Grid => (
            1_048_576,
            "12",
            "Macro-Monitor/1.0",
            "Accept: application/json",
        ),
        _ => (
            16_777_216,
            "15",
            "Macro-Monitor/1.0 (OCC batch reports)",
            "Accept: */*",
        ),
    };
    let response = Command::new("curl")
        .args([
            "-q",
            "-fsS",
            "--globoff",
            "--location",
            "--proto",
            "=https",
            "--proto-redir",
            "=https",
            "--max-time",
            timeout,
            "--max-filesize",
            &limit.to_string(),
            "--user-agent",
            agent,
            "--header",
            accept,
            "--url",
            &url,
        ])
        .output()
        .map_err(|_| "Public download failed")?;
    if !response.status.success() || response.stdout.len() > limit {
        return Err("Public download failed".into());
    }
    let data = String::from_utf8(response.stdout).map_err(|_| "Invalid UTF-8 response")?;
    Ok(data.trim_start_matches('\u{feff}').to_owned())
}

fn publication(s: &str) -> Option<DateTime<Utc>> {
    let s = s.trim();
    if s.len() == 10 {
        return Some(
            s.parse::<NaiveDate>()
                .ok()?
                .and_hms_micro_opt(23, 59, 59, 999999)?
                .and_utc(),
        );
    }
    s.parse()
        .ok()
        .or_else(|| s.parse::<NaiveDateTime>().ok().map(|t| t.and_utc()))
}

// Restrict fallback to the requested dataset and completed session. A future
// revision must not displace a previously available record.
pub(crate) fn archived(
    root: &Path,
    kind: &str,
    day: NaiveDate,
    now: DateTime<Utc>,
) -> Option<(Value, String)> {
    let dataset = format!("occ_{kind}");
    let path = root
        .join("runtime/validation")
        .join(&dataset)
        .join(format!("{day}.json"));
    let data: Value = serde_json::from_slice(&fs::read(path).ok()?).ok()?;
    let rows = data.get("records").unwrap_or(&data).as_array()?;
    let session = day.to_string();
    let mut best = None;
    for row in rows {
        let received = row["fetched_at"].as_str()?;
        let instant = received.parse::<DateTime<Utc>>().ok()?;
        if instant > now
            || row["dataset"] != dataset
            || row["entity"] != "SPX"
            || row["observation_date"] != session
        {
            continue;
        }
        let mut eligible = true;
        for key in ["available_at", "published_at"] {
            if let Some(s) = row[key].as_str().filter(|s| !s.is_empty()) {
                eligible &= publication(s)? <= now;
            } else if !row[key].is_null() && row[key] != "" {
                return None;
            }
        }
        let rank = (instant, row["revision"].as_u64().unwrap_or(0));
        if eligible && best.is_none_or(|(prior, _, _)| rank > prior) {
            best = Some((rank, &row["data"], received));
        }
    }
    let (_, data, received) = best?;
    if !data.is_object() || data["symbol"] != "SPX" {
        return None;
    }
    Some((data.clone(), received.to_owned()))
}

fn received(now: DateTime<Utc>) -> String {
    utc_string(now).replace('Z', "+00:00")
}

pub(crate) fn load(
    root: &Path,
    path: &str,
    cal: &Calendar,
    day: NaiveDate,
    fetch: impl Fn(Feed, NaiveDate) -> Result<String> + Sync,
    clock: impl Fn() -> DateTime<Utc>,
) -> Result<Report> {
    let series = || fetch(Feed::Series, day).and_then(|text| occ::series(&text, day));
    let volume = || fetch(Feed::Volume, day).and_then(|text| occ::volume(&text, day));
    thread::scope(|scope| {
        if path == OCC {
            let worker = scope.spawn(volume);
            let oi = series();
            let oi_time = clock();
            let vol = worker.join().map_err(|_| "OCC volume worker failed")?;
            let mut result = json!({"symbol":"SPX","roots":["SPX","SPXW"],"errors":{}});
            let mut errors = 0;
            let mut fallback = false;
            for (key, response, at) in [("oi", oi, oi_time), ("volume", vol, clock())] {
                let (mut data, stamp) = match response {
                    Ok(data) => (data, received(at)),
                    Err(message) => {
                        result["errors"][key] = json!(message);
                        errors += 1;
                        let now = clock();
                        let Some((mut data, stamp)) =
                            archived(root, key, cal.last_session(now)?, now)
                        else {
                            continue;
                        };
                        fallback = true;
                        data["archived"] = json!(true);
                        (data, stamp)
                    }
                };
                if let Some(map) = data.as_object_mut() {
                    map.remove("series");
                }
                data["received_at"] = json!(stamp);
                result[key] = data;
            }
            result["status"] = json!(if fallback {
                "DEGRADED_STALE_FALLBACK"
            } else {
                ["AVAILABLE", "PARTIAL", "UNAVAILABLE"][errors]
            });
            Ok(Report {
                summary: result,
                by_expiry: Default::default(),
            })
        } else {
            let grid = scope.spawn(|| fetch(Feed::Grid, day));
            let (oi, stamp, from_archive) = match series() {
                Ok(data) => (data, received(clock()), false),
                Err(message) => {
                    let now = clock();
                    let (data, stamp) =
                        archived(root, "oi", cal.last_session(now)?, now).ok_or(message)?;
                    (data, stamp, true)
                }
            };
            let payload = grid.join().map_err(|_| "SPX surface worker failed")?;
            let now = clock();
            let surface = payload
                .and_then(|text| Surface::parse(&text, now, cal))
                .ok();
            let mut report = estimate(root, cal, now, surface.as_ref(), &oi)?;
            report.summary["oi_received_at"] = json!(stamp);
            report.summary["oi_archived"] = json!(from_archive);
            Ok(report)
        }
    })
}

struct Cached {
    root: PathBuf,
    session: NaiveDate,
    expires: Instant,
    report: Report,
}

// One independent producer per endpoint. Expiration selection shares the full
// surface result, never a separate download per expiration.
static OI_CACHE: Mutex<Option<Cached>> = Mutex::new(None);
static ESTIMATE_CACHE: Mutex<Option<Cached>> = Mutex::new(None);

/// Synchronous. Invoke on a blocking worker in an asynchronous HTTP host.
/// Returns Ok(None) for every route outside this crate.
pub fn handle(root: &Path, path: &str, query: &HashMap<String, String>) -> Result<Option<Value>> {
    let (cache, error) = match path {
        OCC => (&OI_CACHE, "OCC monitor supports SPX only"),
        ESTIMATE => (&ESTIMATE_CACHE, "Only SPX is supported"),
        _ => return Ok(None),
    };
    if query
        .get("symbol")
        .is_some_and(|v| !v.eq_ignore_ascii_case("SPX"))
    {
        return Err(error.into());
    }
    let cal = Calendar::load(root)?;
    let mut cached = cache.lock().map_err(|_| "SPX cache unavailable")?;
    let day = cal.last_session(Utc::now())?;
    cached_selection(&mut cached, root, day, query.get("expiration"), || {
        load(root, path, &cal, day, download, Utc::now)
    })
    .map(Some)
}

fn cached_selection(
    cached: &mut Option<Cached>,
    root: &Path,
    day: NaiveDate,
    expiry: Option<&String>,
    produce: impl FnOnce() -> Result<Report>,
) -> Result<Value> {
    if cached
        .as_ref()
        .is_none_or(|c| c.root != root || c.session != day || c.expires <= Instant::now())
    {
        let report = produce()?;
        let ttl = match report.summary["status"].as_str() {
            Some("UNAVAILABLE" | "DEGRADED_STALE_FALLBACK") => 30,
            _ => 900,
        };
        *cached = Some(Cached {
            root: root.to_owned(),
            session: day,
            expires: Instant::now() + Duration::from_secs(ttl),
            report,
        });
    }
    cached
        .as_ref()
        .ok_or("SPX cache unavailable")?
        .report
        .select(expiry)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn cache_reuses_full_report_but_never_crosses_sessions_or_roots() {
        let mut cache = None;
        let day = "2026-12-24".parse::<NaiveDate>().unwrap();
        let root = Path::new("test");
        let produce = || {
            Ok(Report {
                summary: json!({"status":"PARTIAL"}),
                by_expiry: [("2026-12-28".to_string(), vec![json!({"strike":7000})])].into(),
            })
        };
        let summary = cached_selection(&mut cache, root, day, None, produce).unwrap();
        assert!(summary.get("series").is_none());
        let selected = cached_selection(&mut cache, root, day, Some(&"2026-12-28".into()), || {
            panic!("duplicate load")
        })
        .unwrap();
        assert_eq!(selected["series"][0]["strike"], 7000);
        let miss = || Err("miss".to_string());
        assert!(cached_selection(&mut cache, root, day.succ_opt().unwrap(), None, miss).is_err());
        assert!(cached_selection(&mut cache, Path::new("other"), day, None, miss).is_err());
        cache.as_mut().unwrap().expires = Instant::now();
        assert!(cached_selection(&mut cache, root, day, None, miss).is_err());
        cached_selection(&mut cache, root, day, None, || {
            Ok(Report {
                summary: json!({"status":"DEGRADED_STALE_FALLBACK"}),
                by_expiry: Default::default(),
            })
        })
        .unwrap();
        assert!(cache.unwrap().expires <= Instant::now() + Duration::from_secs(30));
    }
}
