//! Explicit acquisition path. Historical reads never invoke it, and scheduled
//! observations always go through a separate, revision-preserving store.
use super::*;
use chrono::{DateTime, NaiveDate, Utc};
use chrono_tz::America::New_York;
use history::{config, latest, stale};
use market_context::{REQUIRED, derive_market_context, join_market_context, market_symbol};
use records::{CONTEXT, Time, day, iso, normalize, revision, ticker, timestamp};
use sha2::{Digest, Sha256};
use std::{
    fs::{self, File, OpenOptions},
    io::Write,
    process::Command,
    sync::{
        Mutex,
        atomic::{AtomicUsize, Ordering},
    },
    thread,
    time::{Duration, Instant},
};

const SCHEDULED: &str = "runtime/leveraged_etf_observations_v1.json";
const CAPTURED: &str = "runtime/leveraged_etf_observations.json";
const HEALTH: &str = "runtime/leveraged_etf_provider_health.json";
// A 6-month chart still has the 21 bars preceding any session in this window.
const SUPPLEMENT_DAYS: i64 = 90;
const STORE_VERSION: &str = "leveraged-etf-observation-store/1.0";
const INPUTS: &str = "config/leveraged_etf_inputs.json";
const REGISTRY: &str = "config/leveraged_etf_universe.json";
const HOLIDAYS: &str = "config/market_holidays.json";
const TEMPLATE: &str = "https://www.direxion.com/holdings/{ticker}.csv";
type Fetch<'a> = dyn Fn(&str, f64) -> Result<Vec<u8>> + Sync + 'a;
fn now() -> Time {
    Utc::now().fixed_offset()
}

fn clean_symbol(k: &str) -> bool {
    !k.is_empty()
        && k.len() <= 32
        && k.bytes().any(|b| b.is_ascii_alphanumeric())
        && k.bytes()
            .all(|b| b.is_ascii_alphanumeric() || b".-".contains(&b))
}

fn public_path(url: &str) -> bool {
    let Some((domain, path)) = url.strip_prefix("https://").and_then(|u| u.split_once('/')) else {
        return false;
    };
    domain.contains('.')
        && domain.split('.').all(|label| {
            !label.is_empty()
                && label
                    .bytes()
                    .all(|b| b.is_ascii_alphanumeric() || b == b'-')
        })
        && !path.is_empty()
        && path
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || b"/.-_".contains(&b))
        && !path.split('/').any(|x| matches!(x, "." | ".."))
}

fn request(url: &str, timeout: f64) -> Result<Vec<u8>> {
    let chart = url.starts_with("https://query2.finance.yahoo.com/v8/finance/chart/");
    if !chart && !public_path(url) {
        return Err("Expected public HTTPS issuer path".into());
    }
    let mut cmd = Command::new("curl");
    cmd.args([
        "-q",
        "-fsS",
        "--proto",
        "=https",
        "--globoff",
        "--max-time",
        &format!("{:.3}", timeout.clamp(0.001, 30.)),
        "--max-filesize",
        "4000000",
    ]);
    if chart {
        cmd.args(["-A", "Mozilla/5.0", "-H", "Accept: application/json"]);
    } else {
        cmd.args([
            "-A",
            "options-intelligence-letf/1.0",
            "-H",
            "Accept: text/csv,application/csv",
        ]);
    }
    let output = cmd
        .args(["--url", url])
        .output()
        .map_err(|_| "Provider request failed")?;
    if !output.status.success() || output.stdout.len() > 4_000_000 {
        return Err("Provider request failed".into());
    }
    Ok(output.stdout)
}

// Use one absolute budget for the queue, including jobs waiting for a worker.
fn parallel<T: Send>(
    keys: &[String],
    seconds: f64,
    late: &str,
    job: impl Fn(&str, f64) -> Result<T> + Sync,
) -> (BTreeMap<String, T>, V) {
    let stop = Instant::now() + Duration::from_secs_f64(seconds.clamp(0., 30.));
    let next = AtomicUsize::new(0);
    let mut results = BTreeMap::new();
    let mut errors = json!({});
    thread::scope(|scope| {
        let handles: Vec<_> = (0..keys.len().min(8))
            .map(|_| {
                scope.spawn(|| {
                    let mut out = Vec::new();
                    while let Some(k) = keys.get(next.fetch_add(1, Ordering::Relaxed)) {
                        let left = stop.saturating_duration_since(Instant::now()).as_secs_f64();
                        let result = if left <= 0. {
                            Err(late.to_owned())
                        } else {
                            let r = job(k, left);
                            if Instant::now() > stop {
                                Err(late.to_owned())
                            } else {
                                r
                            }
                        };
                        out.push((k, result));
                    }
                    out
                })
            })
            .collect();
        for handle in handles {
            for (key, result) in handle.join().unwrap_or_default() {
                match result {
                    Ok(v) => {
                        results.insert(key.to_owned(), v);
                    }
                    Err(e) => errors[key] = json!(e),
                }
            }
        }
    });
    for k in keys {
        if !results.contains_key(k) && errors[k].is_null() {
            errors[k] = json!("Provider interrupted")
        }
    }
    (results, errors)
}

fn holdings(payload: &[u8], url: &str, expected: &str, fetched: Time) -> Result<V> {
    let text = String::from_utf8_lossy(payload);
    let lines: Vec<_> = text.trim_start_matches('\u{feff}').lines().collect();
    if lines.len() < 7 {
        return Err("Direxion holdings export is incomplete".into());
    }
    let symbol = lines[1].trim().to_ascii_uppercase();
    if symbol != expected {
        return Err("Unexpected Direxion ticker".into());
    }
    let shares = lines[2]
        .strip_prefix("Shares Outstanding:")
        .and_then(|v| n(&json!(v)))
        .filter(|x| *x > 0.)
        .ok_or("Invalid shares outstanding")?;
    let start = lines
        .iter()
        .position(|line| line.contains("TradeDate") && line.contains("HoldingsPercent"))
        .ok_or("Invalid Direxion header")?;
    let csv = lines[start..].join("\n");
    let mut reader = csv::ReaderBuilder::new()
        .flexible(true)
        .from_reader(csv.as_bytes());
    let header = reader.headers().map_err(|_| "Invalid holdings")?;
    let column = |k: &str| {
        header
            .iter()
            .position(|h| h == k)
            .ok_or("Missing holdings column")
    };
    let (trade, value, percent) = (
        column("TradeDate")?,
        column("MarketValue")?,
        column("HoldingsPercent")?,
    );
    let mut observed = None;
    let mut implied = Vec::new();
    for record in reader.records() {
        let row = record.map_err(|_| "Invalid holdings record")?;
        if observed.is_none() {
            let d = row
                .get(trade)
                .and_then(|d| d.split_whitespace().next())
                .unwrap_or_default();
            observed = Some(
                NaiveDate::parse_from_str(d, "%m/%d/%Y")
                    .map_err(|_| "Invalid holdings trade date")?,
            );
        }
        let number = |i| row.get(i).and_then(|v| n(&json!(v)));
        if let (Some(v), Some(p)) = (number(value), number(percent)) {
            let x = v / (p / 100.);
            if x.is_finite() && x > 0. {
                implied.push(x)
            }
        }
    }
    let d = observed.ok_or("Missing holdings")?;
    if d > fetched.date_naive() {
        return Err("Future holdings trade date".into());
    }
    if implied.is_empty() {
        return Err("Direxion holdings export cannot derive net assets".into());
    }
    implied.sort_by(f64::total_cmp);
    let middle = implied.len() / 2;
    let aum = if implied.len() % 2 == 1 {
        implied[middle]
    } else {
        (implied[middle - 1] + implied[middle]) / 2.
    };
    if !(aum / shares).is_finite() {
        return Err("Invalid holdings NAV".into());
    }
    let end = d
        .and_hms_micro_opt(23, 59, 59, 999999)
        .unwrap()
        .and_local_timezone(New_York)
        .single()
        .ok_or("Invalid holdings date")?;
    Ok(json!({
        "date":d.to_string(),"observation_date":d.to_string(),"symbol":symbol,"ticker":symbol,
        "fund_name":lines[0].trim(),"nav":aum/shares,"shares_outstanding":shares,"aum_usd":aum,
        "split_adjustment_factor":1.0,"split_factor":1.0,"published_at":iso(end.fixed_offset()),
        "available_at":iso(fetched),"first_observed_at":iso(fetched),"availability_quality":"OBSERVED_HTTP_RESPONSE",
        "source":url,"source_name":"Direxion official Daily Fund Holdings","source_quality":"issuer",
        "publication_quality":"CONSERVATIVE_ESTIMATE",
        "publication_policy":"official trade date; conservative end-of-day America/New_York availability",
        "provider_type":"direxion_holdings","frequency":"daily","revision_status":"issuer_as_reported_current_snapshot",
        "aum_derivation":"median(MarketValue / HoldingsPercent) across official holdings"
    }))
}

fn yahoo(payload: &[u8], symbol: &str) -> Result<V> {
    let doc: V = serde_json::from_slice(payload).map_err(|_| "Invalid chart JSON")?;
    let result = &doc["chart"]["result"][0];
    let meta = &result["meta"];
    if !doc["chart"]["error"].is_null()
        || (truth(&meta["symbol"]) && !s(&meta["symbol"]).eq_ignore_ascii_case(symbol))
    {
        return Err("No matching Yahoo chart".into());
    }
    let quotes = &result["indicators"]["quote"][0];
    let mut candles = vec![];
    for (i, stamp) in a(&result["timestamp"]).iter().enumerate() {
        let Some(t) = stamp.as_i64().and_then(|t| DateTime::from_timestamp(t, 0)) else {
            continue;
        };
        let [Some(o), Some(h), Some(l), Some(c)] =
            ["open", "high", "low", "close"].map(|k| quotes[k][i].as_f64().filter(|v| *v > 0.))
        else {
            continue;
        };
        if h < o.max(c) || l > o.min(c) {
            continue;
        }
        let volume = quotes["volume"][i]
            .as_f64()
            .filter(|v| *v >= 0.)
            .map(|v| v as u64);
        let close = format!("{c:.8}").parse::<f64>().unwrap_or(c);
        candles.push(json!({"timestamp":iso(t.fixed_offset()),"close":close,"volume":volume,"partial":false}));
    }
    let last = candles.last_mut().ok_or("No usable Yahoo candles")?;
    let period = &meta["currentTradingPeriod"]["regular"];
    if let (Some(t), Some(end)) = (n(&meta["regularMarketTime"]), n(&period["end"])) {
        // Before the open, Yahoo already reports the next session. The last bar then
        // belongs to an earlier, completed session.
        let current = n(&period["start"]).is_none_or(|start| t >= start);
        last["partial"] = json!(current && t < end);
    }
    candles.drain(..candles.len().saturating_sub(140));
    Ok(
        json!({"symbol":symbol,"timezone":meta["exchangeTimezoneName"],"source_label":"Yahoo Finance 公開圖表資料（非官方保證介面）","candles":candles}),
    )
}

fn charts(keys: BTreeSet<String>, fetch: &Fetch) -> (BTreeMap<String, V>, V) {
    parallel(
        &keys.into_iter().collect::<Vec<_>>(),
        3.,
        "market-context global deadline exceeded",
        |k, left| {
            let symbol = market_symbol(k);
            if !clean_symbol(symbol) {
                return Err("Invalid underlying symbol".into());
            }
            let url = format!(
                "https://query2.finance.yahoo.com/v8/finance/chart/{symbol}?range=6mo&interval=1d&includePrePost=false&events=div%2Csplits"
            );
            yahoo(&fetch(&url, left.min(2.))?, symbol)
        },
    )
}

/// Add completed-session context that was unavailable at capture. The issuer never
/// republishes a past snapshot, and percentiles only count sessions with a return and liquidity.
fn supplement(path: &Path, fetch: &Fetch) -> Result<usize> {
    let oldest = (now().date_naive() - chrono::Duration::days(SUPPLEMENT_DAYS)).to_string();
    let mut rows = history::merge(&read_store(path)?, now())?;
    rows.retain(|r| {
        r["source_quality"] == "issuer"
            && day(r) >= oldest.as_str()
            && REQUIRED.iter().any(|k| r[*k].is_null())
    });
    if rows.is_empty() {
        return Ok(0);
    }
    let keys = rows.iter().map(|r| s(&r["underlying_key"]).to_owned());
    let (charts, _) = charts(keys.collect(), fetch);
    let fetched = iso(now());
    rows.retain_mut(|row| {
        let key = s(&row["underlying_key"]);
        let Some(Ok(context)) = charts
            .get(key)
            .map(|chart| derive_market_context(chart, key, &fetched, day(row), true))
        else {
            return false;
        };
        let new = REQUIRED
            .iter()
            .any(|k| row[*k].is_null() && !context[*k].is_null());
        if new {
            *row = join_market_context(row, &context);
        }
        new
    });
    Ok(append(path, &rows, now())?.inserted)
}

fn enrich(rows: &mut [V], completed: bool, fetch: &Fetch) -> V {
    let mut latest = BTreeMap::new();
    for (i, row) in rows.iter().enumerate() {
        let date = day(row);
        if truth(&row["underlying_key"]) && !date.is_empty() {
            let entry = latest.entry(ticker(row)).or_insert((date.to_owned(), i));
            if date >= entry.0.as_str() {
                *entry = (date.to_owned(), i);
            }
        }
    }
    let mut sessions = BTreeMap::<String, BTreeSet<String>>::new();
    let mut missing = BTreeSet::new();
    for (d, i) in latest.values() {
        let key = s(&rows[*i]["underlying_key"]).to_uppercase();
        sessions.entry(key.clone()).or_default().insert(d.clone());
        if REQUIRED.iter().any(|k| rows[*i][*k].is_null()) {
            missing.insert(key);
        }
    }
    let (charts, mut errors) = charts(missing, fetch);
    let fetched = iso(now());
    let mut contexts = json!({});
    let mut joined = BTreeSet::new();
    let mut any = false;
    for (d, i) in latest.values() {
        let row = &mut rows[*i];
        let key = s(&row["underlying_key"]).to_uppercase();
        let newest = sessions[&key].last() == Some(d);
        if let Some(chart) = charts.get(&key) {
            match derive_market_context(chart, &key, &fetched, d, completed) {
                Ok(ctx) => {
                    *row = join_market_context(row, &ctx);
                    if newest {
                        contexts[&key] = ctx;
                    }
                    any = true;
                }
                Err(e) => errors[&key] = json!(e),
            }
        }
        if newest && !row["underlying_return_today"].is_null() {
            joined.insert(key);
        }
    }
    let available: BTreeSet<_> = contexts.as_object().unwrap().keys().collect();
    let status = if any {
        "AVAILABLE"
    } else if !truth(&errors) {
        "NOT_REQUIRED"
    } else {
        "UNAVAILABLE"
    };
    json!({"provider":"yahoo_chart","status":status,"available_underlyings":available,"joined_underlyings":joined,
        "contexts":contexts,"errors":errors,"same_day_join_required":true})
}

fn payload_hash(row: &V) -> String {
    let joined = truth(&row["market_context_fetched_at"]);
    let fields: V = row
        .as_object()
        .unwrap()
        .iter()
        .filter(|(key, value)| {
            let k = key.as_str();
            !value.is_null()
                && !matches!(
                    k,
                    "fetched_at"
                        | "revision_number"
                        | "revision_status"
                        | "supersedes_observation_id"
                        | "observation_id"
                        | "payload_hash"
                        | "schema_version"
                        | "methodology_version"
                        | "raw_provider_identifier"
                        | "available_at"
                        | "first_observed_at"
                        | "volatility_as_of"
                )
                && !(joined
                    && (CONTEXT.contains(&k)
                        || matches!(
                            k,
                            "latest_completed_session"
                                | "volatility_source"
                                | "liquidity_observation_date"
                                | "liquidity_available_at"
                                | "liquidity_source"
                                | "market_context_symbol"
                                | "market_context_fetched_at"
                        )))
        })
        .map(|(k, v)| (k.clone(), v.clone()))
        .collect();
    state::hash(&fields)
}

fn io_error(e: std::io::Error) -> String {
    e.to_string()
}

fn lock(path: &Path) -> Result<File> {
    let parent = path.parent().ok_or("Invalid store location")?;
    fs::create_dir_all(parent).map_err(io_error)?;
    let lock = path.with_extension("json.lock");
    if parent.is_symlink() || path.is_symlink() || lock.is_symlink() {
        return Err("Refusing symlinked store".into());
    }
    let file = OpenOptions::new()
        .create(true)
        .write(true)
        .truncate(false)
        .open(lock)
        .map_err(io_error)?;
    file.lock().map_err(io_error)?;
    Ok(file)
}

// Caller holds the Python-compatible .json.lock through the complete read-modify-write.
fn replace(path: &Path, data: &V) -> Result<()> {
    let temp = path.with_extension(format!(
        "json.{}.{}.tmp",
        std::process::id(),
        Utc::now().timestamp_micros()
    ));
    let mut file = File::create_new(&temp).map_err(io_error)?;
    let mut write = || -> Result<()> {
        serde_json::to_writer_pretty(&mut file, data).map_err(|e| e.to_string())?;
        file.write_all(b"\n").map_err(io_error)?;
        file.sync_all().map_err(io_error)?;
        fs::rename(&temp, path).map_err(io_error)
    };
    let result = write();
    if result.is_err() {
        let _ = fs::remove_file(temp);
    }
    result
}

#[derive(Default)]
struct Written {
    inserted: usize,
    duplicates: usize,
    rejected: Vec<V>,
}

fn read_store(path: &Path) -> Result<Vec<V>> {
    let bytes = match fs::read(path) {
        Ok(bytes) => bytes,
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => return Ok(vec![]),
        Err(e) => return Err(io_error(e)),
    };
    let invalid = "Unreadable observation store, refusing to overwrite";
    let mut doc: V = serde_json::from_slice(&bytes).map_err(|_| invalid)?;
    if doc.is_object() {
        doc = doc["observations"].take();
    }
    match doc {
        V::Array(rows) if rows.iter().all(V::is_object) => Ok(rows),
        _ => Err(invalid.into()),
    }
}

fn store_row(raw: &V, prior: Option<&V>, latest: Option<&str>, at: Time) -> Result<Option<V>> {
    let mut row = normalize(raw)?;
    let t = ticker(&row);
    let d = day(&row).to_owned();
    if timestamp(s(&row["available_at"]))? > at {
        return Err("available_at is later than fetched_at".into());
    }
    if d > at.date_naive().to_string() {
        return Err("observation_date is later than fetched_at".into());
    }
    for k in ["market_context_fetched_at", "liquidity_available_at"] {
        if truth(&row[k]) && timestamp(s(&row[k]))? > at {
            return Err("market context is later than fetched_at".into());
        }
    }
    if prior.is_none() && latest.is_some_and(|known| d.as_str() < known) {
        return Err("current snapshot cannot backfill an older PIT date".into());
    }
    let (status, rev) = if let Some(old) = prior {
        let comparable = normalize(old)?;
        let status = if payload_hash(&row) != payload_hash(&comparable) {
            "PROVIDER_REVISION"
        } else if CONTEXT
            .iter()
            .any(|k| !row[*k].is_null() && comparable[*k].is_null())
        {
            "CONTEXT_SUPPLEMENT"
        } else {
            return Ok(None);
        };
        if truth(&comparable["market_context_fetched_at"]) {
            history::keep_context(&mut row, &comparable)?;
        }
        (
            status,
            revision(old)?
                .checked_add(1)
                .ok_or("Invalid revision number")?,
        )
    } else {
        ("ORIGINAL", 1)
    };
    let hash = payload_hash(&row);
    let mut identity = format!("{t}|{}|{d}|{hash}", s(&row["source"]));
    if rev > 1 {
        identity.push_str(&format!("|{rev}"));
    }
    let id = format!("{:x}", Sha256::digest(identity.as_bytes()));
    put(
        &mut row,
        json!({
            "schema_version":STORE_VERSION,"methodology_version":VERSION,"payload_hash":hash,
            "revision_status":status,"revision_number":rev,"observation_id":id,
            "supersedes_observation_id":prior.map(|r|&r["observation_id"]),
            "raw_provider_identifier":pick(raw,"raw_provider_identifier").as_str().unwrap_or(&t),
            "fetched_at":iso(at)
        }),
    );
    if [
        "ticker",
        "underlying_key",
        "observation_date",
        "available_at",
        "published_at",
        "nav",
        "shares_outstanding",
        "aum_usd",
        "leverage",
        "split_adjustment_factor",
        "source",
        "source_quality",
    ]
    .iter()
    .any(|k| row[*k].is_null())
    {
        return Err("normalized observation is incomplete".into());
    }
    Ok(Some(row))
}

fn append(path: &Path, rows: &[V], at: Time) -> Result<Written> {
    let _guard = lock(path)?;
    let mut output = read_store(path)?;
    let mut written = Written::default();
    let mut ordered: Vec<_> = rows.iter().collect();
    ordered.sort_by_key(|r| (day(r), ticker(r)));
    for raw in ordered {
        let t = ticker(raw);
        let source = pick(raw, "source source_name")
            .as_str()
            .unwrap_or("User-supplied ETF dataset");
        let mut latest = None;
        let mut previous = None;
        for stored in output.iter().filter(|r| r["ticker"] == t) {
            latest = latest.max(Some(day(stored)));
            if day(stored) == day(raw) && stored["source"] == source {
                let rev = revision(stored)?;
                if previous.is_none_or(|(n, _)| rev > n) {
                    previous = Some((rev, stored));
                }
            }
        }
        match store_row(raw, previous.map(|(_, r)| r), latest, at) {
            Err(reason) => written.rejected.push(json!({"ticker":t,"reason":reason})),
            Ok(None) => written.duplicates += 1,
            Ok(Some(r)) => {
                output.push(r);
                written.inserted += 1;
            }
        }
    }
    if written.inserted > 0 {
        output.sort_by(|x, y| {
            let key = |v: &V| n(&v["revision_number"]).unwrap_or(0.) as i64;
            (day(x), s(&x["ticker"]), key(x)).cmp(&(day(y), s(&y["ticker"]), key(y)))
        });
        let mut store = json!({"schema_version":STORE_VERSION});
        store["observations"] = V::Array(output);
        replace(path, &store)?;
    }
    Ok(written)
}

#[derive(Clone)]
struct Load {
    rows: Vec<V>,
    diagnostic: V,
    context: V,
}

fn failure(reason: &str) -> Load {
    Load {
        rows: vec![],
        diagnostic: json!({"status":"UNAVAILABLE","reason":reason,"last_fetch_error":reason,
        "available_tickers":[],"partial_errors":{},"source_url":null}),
        context: V::Null,
    }
}

fn acquire(provider: &V, registry: &V, fetch: &Fetch) -> Result<Load> {
    let kind = s(&provider["type"]);
    let mut errors = json!({});
    let mut available = V::Null;
    let mut coverage = V::Null;
    let mut rows = match kind {
        "direxion_holdings" => {
            let tickers: BTreeSet<_> = a(&provider["tickers"])
                .iter()
                .map(|x| s(x).trim().to_uppercase())
                .filter(|x| !x.is_empty())
                .collect();
            if tickers.is_empty() {
                return Err("direxion_holdings requires at least one ticker".into());
            }
            let names: Vec<_> = tickers.into_iter().collect();
            let template = pick(provider, "url_template").as_str().unwrap_or(TEMPLATE);
            if !template.contains("{ticker}") || !public_path(&template.replace("{ticker}", "SPXL"))
            {
                return Err("Invalid issuer URL template".into());
            }
            let timeout = n(pick(provider, "read_timeout timeout")).unwrap_or(3.);
            let deadline = n(&provider["global_deadline"]).unwrap_or(4.);
            let (responses, mut failed) = parallel(
                &names,
                deadline,
                "provider global deadline exceeded",
                |ticker, left| {
                    if !clean_symbol(ticker) {
                        return Err("Invalid ticker".into());
                    }
                    fetch(&template.replace("{ticker}", ticker), left.min(timeout))
                },
            );
            let observed = now();
            let mut rows = vec![];
            for (ticker, bytes) in responses {
                match holdings(
                    &bytes,
                    &template.replace("{ticker}", &ticker),
                    &ticker,
                    observed,
                ) {
                    Ok(row) => rows.push(row),
                    Err(e) => failed[&ticker] = json!(e),
                }
            }
            let rows = history::universe(rows, registry)?;
            if rows.is_empty() {
                let mut load = failure("No issuer holdings snapshots were available");
                load.diagnostic["partial_errors"] = failed;
                load.diagnostic["source_url"] = json!(template);
                return Ok(load);
            }
            available = json!(rows.iter().map(ticker).collect::<BTreeSet<_>>());
            coverage = json!(rows.len() as f64 / names.len() as f64);
            errors = failed;
            rows
        }
        "issuer_http_csv" | "issuer_data" => {
            let url = s(&provider["url"]);
            if !public_path(url) {
                return Err("Expected public HTTPS issuer path".into());
            }
            let bytes = fetch(url, n(&provider["timeout"]).unwrap_or(5.).clamp(0.001, 30.))?;
            history::parse_csv(&bytes, kind, registry)?
        }
        _ => return Err("No supported leveraged-ETF provider is enabled".into()),
    };
    let partial = truth(&errors);
    let diagnostic = json!({"status":if partial{"DEGRADED"}else{"AVAILABLE"},
        "reason":partial.then_some("Some configured tickers failed"),
        "last_success":iso(now()),"latest_observation":latest(&rows),
        "available_at":rows.iter().map(|r|s(&r["available_at"])).max(),
        "last_fetch_error":null,"available_tickers":available,"coverage_ratio":coverage,"partial_errors":errors});
    let context = enrich(&mut rows, true, fetch);
    Ok(Load {
        rows,
        diagnostic,
        context,
    })
}

type Cache = Vec<(String, Instant, Load)>;
static CACHE: Mutex<Cache> = Mutex::new(Vec::new());

fn cached(root: &Path, provider: &V, registry: &V, fetch: &Fetch) -> Load {
    let key = state::hash(&json!([root.to_string_lossy(), provider, registry]));
    // Hold through acquisition to coalesce simultaneous endpoint refreshes, including failures.
    let mut entries = CACHE.lock().unwrap_or_else(|p| p.into_inner());
    entries.retain(|(_, when, _)| when.elapsed() < Duration::from_secs(300));
    if let Some((_, _, load)) = entries.iter().find(|(k, _, _)| *k == key) {
        return load.clone();
    }
    let load = acquire(provider, registry, fetch).unwrap_or_else(|e| failure(&e));
    if entries.len() >= 4 {
        entries.remove(0);
    }
    entries.push((key, Instant::now(), load.clone()));
    load
}

/// Acquire missing live inputs. Explicit exports take precedence, and a historical
/// cutoff is always delegated to the read-only loader even when the cache is hot.
pub fn load_live(root: &Path, as_of: Option<&str>) -> Result<Option<V>> {
    if let Some(result) = load_leverage_dataset(root, as_of)? {
        return Ok(Some(result));
    }
    let requested = as_of.map(timestamp).transpose()?;
    if requested.is_some_and(|t| t < now()) {
        return load_leverage_dataset(root, as_of);
    }
    let explicit = std::env::var("LEVERAGED_ETF_CSV")
        .ok()
        .filter(|v| !v.is_empty());
    let history = refresh(root, requested, as_of, explicit, &request)?;
    dataset_from_history(root, &history).map(Some)
}

/// On a new research runner, yesterday's complete store can still satisfy
/// the interactive freshness check. Check the issuer for a newer release.
pub fn load_for_research(root: &Path) -> Result<Option<V>> {
    if std::env::var_os("LEVERAGED_ETF_CSV").is_some_and(|v| !v.is_empty()) {
        return load_live(root, None);
    }
    let history = refresh_with_policy(root, None, None, None, &request, true)?;
    dataset_from_history(root, &history).map(Some)
}

fn refresh(
    root: &Path,
    requested: Option<Time>,
    as_of: Option<&str>,
    explicit: Option<String>,
    fetch: &Fetch,
) -> Result<V> {
    refresh_with_policy(root, requested, as_of, explicit, fetch, false)
}

fn refresh_with_policy(
    root: &Path,
    requested: Option<Time>,
    as_of: Option<&str>,
    explicit: Option<String>,
    fetch: &Fetch,
    research: bool,
) -> Result<V> {
    let cutoff = || {
        let time = now();
        requested.map_or(time, |r| r.min(time))
    };
    let inputs = config(root, INPUTS)?;
    let providers = a(&inputs["providers"]);
    let registry = config(root, REGISTRY)?;
    let holidays = config(root, HOLIDAYS)?;
    let custom = explicit.is_some();
    let own = json!({"type":"local_csv","csv_path":explicit});
    let p = if custom {
        &own
    } else {
        providers
            .iter()
            .find(|p| truth(&p["enabled"]))
            .unwrap_or(&V::Null)
    };
    let mut diagnostics = history::diagnostics(providers);
    let mut ingestion = json!({"api_created_observation":false,"live_refresh":"NOT_REQUIRED",
        "priority":["LEVERAGED_ETF_CSV","scheduled + captured stores","configured provider"],"mode":"USER_CSV"});
    let mut raw = Vec::new();
    let mut scheduled = false;
    if !custom {
        raw = history::read(root, SCHEDULED);
        scheduled = !raw.is_empty();
        if p["type"] == "direxion_holdings"
            && let Err(e) = supplement(&root.join(CAPTURED), fetch)
        {
            ingestion["capture_error"] = json!(e);
        }
        let captured = history::read(root, CAPTURED);
        let health = config(root, HEALTH)?;
        if truth(&health["providers"]) {
            diagnostics = a(&health["providers"]).to_vec();
        }
        put(
            &mut ingestion,
            json!({"mode":if scheduled{"SCHEDULED_IMMUTABLE_STORE"}else{"LEGACY_LIVE_FALLBACK"},
            "collector_run_at":health["collector_run_at"],"scheduled_latest_observation":latest(&raw),
            "captured_latest_observation":latest(&captured)}),
        );
        raw.extend(captured);
    }
    let mut rows = history::merge(&raw, cutoff())?;
    let mut provider = if rows.is_empty() {
        p["type"].clone()
    } else if scheduled {
        json!("scheduled_immutable_store")
    } else {
        json!("captured_observation_store")
    };
    let mut context = V::Null;
    let mut reason = V::Null;
    let path = s(pick(p, "csv_path export_path"));
    if !p.is_null()
        && ((research && p["type"] == "direxion_holdings")
            || !path.is_empty()
            || rows.is_empty()
            || !stale(&rows, p, &registry, &holidays, now()).is_empty())
    {
        let kind = s(&p["type"]);
        let loaded = if path.is_empty() {
            cached(root, p, &registry, fetch)
        } else {
            match history::load_csv(path, kind, &registry) {
                Err(e) => failure(&e),
                Ok(records) => {
                    let diagnostic = json!({"status":"AVAILABLE","reason":null,"last_success":iso(now()),
                        "latest_observation":latest(&records),"available_at":records.iter().map(|r|s(&r["available_at"])).max(),
                        "last_fetch_error":null,"available_tickers":null,"coverage_ratio":null,"partial_errors":{}});
                    Load {
                        rows: records,
                        diagnostic,
                        context: V::Null,
                    }
                }
            }
        };
        if !custom {
            ingestion["live_refresh"] = json!(status(!loaded.rows.is_empty()));
        }
        if custom {
            let mut item = json!({"provider_type":"local_csv","enabled":true,"configured":true,"source":"LEVERAGED_ETF_CSV"});
            put(&mut item, loaded.diagnostic.clone());
            diagnostics.push(item);
        } else {
            for item in &mut diagnostics {
                if item["provider_type"] == p["type"] {
                    put(item, loaded.diagnostic.clone());
                }
            }
        }
        if loaded.rows.is_empty() {
            reason = loaded.diagnostic["reason"].clone();
        } else {
            if path.is_empty() {
                let stamp = now();
                let known: Vec<_> = loaded
                    .rows
                    .iter()
                    .filter(|r| {
                        r["source_quality"] == "issuer"
                            && timestamp(s(&r["available_at"])).is_ok_and(|t| t <= stamp)
                    })
                    .cloned()
                    .collect();
                if !known.is_empty() {
                    match append(&root.join(CAPTURED), &known, stamp) {
                        Ok(written) => {
                            ingestion["api_created_observation"] = json!(
                                kind == "direxion_holdings"
                                    && (written.inserted > 0 || written.duplicates > 0)
                            )
                        }
                        Err(e) => ingestion["capture_error"] = json!(e),
                    }
                }
            }
            raw.extend(loaded.rows);
            rows = history::merge(&raw, cutoff())?;
            context = loaded.context;
            provider = json!(kind);
        }
    }
    if !custom {
        ingestion["stale_tickers"] = json!(stale(&rows, p, &registry, &holidays, now()));
        if !scheduled || truth(&ingestion["stale_tickers"]) {
            ingestion["warning"] = json!(
                "Run scripts/collect_single_stock_letf.py on a schedule for the production PIT path."
            );
        }
    }
    history::gaps(&mut rows, &registry)?;
    if context.is_null() && !rows.is_empty() {
        context = enrich(&mut rows, false, fetch);
    }
    let effective = cutoff();
    for row in &mut rows {
        records::mask_future_context(row, effective)?;
    }
    if rows.is_empty() && reason.is_null() {
        reason = json!("No point-in-time eligible leveraged-ETF observations");
    }
    let mut out = json!({"status":status(!rows.is_empty()),"reason":if rows.is_empty(){reason}else{V::Null},
        "underlying_returns":history::latest_returns(&rows),"as_of":iso(effective),"requested_as_of":as_of,
        "provider_type":provider,"provider_diagnostics":diagnostics,"market_context_diagnostics":context,"ingestion":ingestion});
    out["rows"] = V::Array(rows);
    Ok(out)
}

pub fn collect_live(root: &Path, if_stale: bool) -> Result<V> {
    collect(root, if_stale, &request)
}

fn collect(root: &Path, if_stale: bool, fetch: &Fetch) -> Result<V> {
    let started = now();
    let inputs = config(root, INPUTS)?;
    let registry = config(root, REGISTRY)?;
    let holidays = config(root, HOLIDAYS)?;
    let providers = a(&inputs["providers"]);
    let enabled: Vec<_> = providers
        .iter()
        .filter(|p| {
            truth(&p["enabled"])
                && !truth(pick(p, "csv_path export_path"))
                && p["type"] != "manual_upload"
        })
        .collect();
    let store = root.join(SCHEDULED);
    let stored = history::merge(&read_store(&store)?, started)?;
    if if_stale
        && !enabled.is_empty()
        && !stored.is_empty()
        && enabled
            .iter()
            .all(|p| stale(&stored, p, &registry, &holidays, started).is_empty())
    {
        let mut latest_rows = BTreeMap::new();
        for row in &stored {
            latest_rows.insert(ticker(row), row);
        }
        if latest_rows
            .values()
            .all(|r| REQUIRED.iter().all(|k| !r[*k].is_null()))
        {
            return Ok(
                json!({"status":"UP_TO_DATE","collector_run_at":iso(started),"latest_observation":latest(&stored)}),
            );
        }
    }
    let mut diagnostics = history::diagnostics(providers);
    let mut contexts = json!({});
    let mut totals = Written::default();
    let mut succeeded = false;
    let mut degraded = false;
    for provider in enabled {
        let kind = s(&provider["type"]);
        let mut load = acquire(provider, &registry, fetch).unwrap_or_else(|e| failure(&e));
        if !load.rows.is_empty() {
            contexts[kind] = load.context;
            match append(&store, &load.rows, now()) {
                Ok(written) => {
                    succeeded |= written.inserted + written.duplicates > 0;
                    totals.inserted += written.inserted;
                    totals.duplicates += written.duplicates;
                    totals.rejected.extend(written.rejected);
                }
                Err(e) => load.diagnostic = failure(&e).diagnostic,
            }
        }
        degraded |= load.diagnostic["status"] != "AVAILABLE";
        if let Some(item) = diagnostics
            .iter_mut()
            .find(|item| item["provider_type"] == kind)
        {
            put(item, load.diagnostic)
        }
    }
    let path = root.join(HEALTH);
    let _guard = lock(&path)?;
    let previous = config(root, HEALTH)?;
    for item in &mut diagnostics {
        if item["status"] == "UNAVAILABLE"
            && let Some(last) = a(&previous["providers"])
                .iter()
                .find(|r| r["provider_type"] == item["provider_type"])
        {
            put(
                item,
                fields(last, "last_success latest_observation available_at"),
            );
        }
    }
    let observations = read_store(&store)?;
    let report = json!({"schema_version":"leveraged-etf-provider-health/1.0","collector_run_at":iso(started),
        "status":if !succeeded{"UNAVAILABLE"}else if degraded{"DEGRADED"}else{"AVAILABLE"},
        "providers":diagnostics,"market_context":contexts,"inserted":totals.inserted,
        "duplicate_count":totals.duplicates,"rejected":totals.rejected,
        "observation_count":observations.len(),"latest_observation":latest(&observations)});
    replace(&path, &report)?;
    Ok(report)
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::path::PathBuf;

    struct Root(PathBuf);
    impl Drop for Root {
        fn drop(&mut self) {
            let _ = fs::remove_dir_all(&self.0);
        }
    }
    fn root() -> Root {
        static ID: AtomicUsize = AtomicUsize::new(0);
        let path = std::env::temp_dir().join(format!(
            "letf-live-{}-{}-{}",
            std::process::id(),
            Utc::now().timestamp_micros(),
            ID.fetch_add(1, Ordering::Relaxed)
        ));
        fs::create_dir(&path).unwrap();
        let root = Root(path);
        fs::create_dir(root.0.join("config")).unwrap();
        fs::write(
            root.0.join(INPUTS),
            json!({"providers":[{"type":"direxion_holdings","enabled":true,
            "url_template":"https://example.invalid/{ticker}.csv","tickers":["SPXL"]}]})
            .to_string(),
        )
        .unwrap();
        fs::write(
            root.0.join(REGISTRY),
            json!({"schema_version":"synthetic","products":[{
            "ticker":"SPXL","underlying_key":"SPX","underlying_class":"index","leverage":3.0,
            "inception_date":"2000-01-01","effective_from":"2000-01-01"}]})
            .to_string(),
        )
        .unwrap();
        root
    }
    fn sample() -> V {
        json!({"date":"2026-06-10","ticker":"SPXL","underlying_key":"SPX","underlying_class":"index",
            "leverage":3.0,"nav":10.0,"shares_outstanding":1000.0,"published_at":"2026-06-10T23:00:00Z",
            "available_at":"2026-06-10T23:30:00Z","source":"issuer-file","source_quality":"issuer"})
    }
    fn at() -> Time {
        timestamp("2026-06-11T01:00:00Z").unwrap()
    }
    fn csv(day: NaiveDate) -> Vec<u8> {
        let day = day.format("%m/%d/%Y");
        format!("Synthetic fund\nSPXL\nShares Outstanding: 1,000\n\nTradeDate,MarketValue,HoldingsPercent\n{day},2000,20\n{day},2300,23\n{day},12000,60\n").into_bytes()
    }
    fn bars(day: NaiveDate) -> Vec<u8> {
        let ticks: Vec<_> = (0..=24)
            .rev()
            .map(|i| {
                (day - chrono::Duration::days(i))
                    .and_hms_opt(16, 0, 0)
                    .unwrap()
                    .and_utc()
                    .timestamp()
            })
            .collect();
        let values: Vec<_> = (0..25).map(|i| 100. + i as f64).collect();
        json!({"chart":{"result":[{"meta":{"symbol":"SPY","exchangeTimezoneName":"America/New_York"},
            "timestamp":ticks,"indicators":{"quote":[{"open":values,"high":values,"low":values,"close":values,"volume":vec![100;25]}]}}]}})
            .to_string().into_bytes()
    }
    fn mock(url: &str, _timeout: f64) -> Result<Vec<u8>> {
        let day = now().date_naive().pred_opt().unwrap();
        if url == "https://example.invalid/SPXL.csv" {
            Ok(csv(day))
        } else if url.contains("/chart/SPY?range=6mo&interval=1d") {
            Ok(bars(day))
        } else {
            Err("offline".into())
        }
    }

    #[test]
    fn issuer_median_and_publication_clock() {
        let payload = csv(records::date("2026-06-10").unwrap());
        let row = holdings(&payload, "test", "SPXL", at()).unwrap();
        assert_eq!(row["nav"], 10.);
        assert_eq!(row["aum_usd"], 10000.);
        assert_eq!(row["available_at"], "2026-06-11T01:00:00+00:00");
        assert_eq!(row["published_at"], "2026-06-10T23:59:59.999999-04:00");
        assert!(holdings(&payload, "test", "SPXS", at()).is_err());
        assert!(holdings(b"invalid", "test", "SPXL", at()).is_err());
    }

    #[test]
    fn append_matches_python_and_keeps_revisions() {
        let root = root();
        let path = root.0.join(SCHEDULED);
        let mut r = sample();
        let write = |raw: &V| append(&path, std::slice::from_ref(raw), at()).unwrap();
        assert_eq!(write(&r).inserted, 1);
        r["available_at"] = json!("2026-06-11T00:45:00Z");
        assert_eq!(write(&r).duplicates, 1);
        r["shares_outstanding"] = json!(1200.);
        assert_eq!(write(&r).inserted, 1);
        r["shares_outstanding"] = json!(1000.);
        assert_eq!(write(&r).inserted, 1);
        r["market_context_fetched_at"] = json!("2026-06-11T00:55:00Z");
        r["daily_sigma20"] = json!(0.1);
        assert_eq!(write(&r).inserted, 1);
        assert_eq!(write(&sample()).duplicates, 1);
        let rows = read_store(&path).unwrap();
        assert_eq!(rows.len(), 4);
        assert_eq!(
            rows[0]["payload_hash"],
            "a3da5379234fd076ece9e0fe8fc69b873d8d59ca8ab971ae5b38f0046ab42af7"
        );
        assert_eq!(
            rows[0]["observation_id"],
            "8c5cb7a10c7e046e2a25eea1cdf315286150b9a1633a11edb3edce3d23e5b53f"
        );
        assert_eq!(rows[0]["available_at"], "2026-06-10T23:30:00+00:00");
        assert_eq!(
            rows[2]["supersedes_observation_id"],
            rows[1]["observation_id"]
        );
        assert_ne!(rows[2]["observation_id"], rows[0]["observation_id"]);
        assert_eq!(rows[2]["revision_status"], "PROVIDER_REVISION");
        assert_eq!(rows[3]["revision_status"], "CONTEXT_SUPPLEMENT");
    }

    #[test]
    fn rejects_backfill_future_and_corruption() {
        let root = root();
        let path = root.0.join(SCHEDULED);
        assert_eq!(append(&path, &[sample()], at()).unwrap().inserted, 1);
        for (field, value) in [
            ("date", "2026-06-09"),
            ("available_at", "2026-06-11T02:00Z"),
            ("market_context_fetched_at", "2026-06-11T02:00Z"),
            ("liquidity_available_at", "2026-06-11T02:00Z"),
        ] {
            let mut row = sample();
            row[field] = json!(value);
            assert_eq!(append(&path, &[row], at()).unwrap().rejected.len(), 1);
        }
        assert_eq!(read_store(&path).unwrap().len(), 1);
        fs::write(&path, "{").unwrap();
        assert!(append(&path, &[sample()], at()).is_err());
        assert_eq!(fs::read_to_string(&path).unwrap(), "{");
    }

    #[test]
    fn simultaneous_appends_never_lose_observations() {
        let root = root();
        let path = root.0.join(SCHEDULED);
        thread::scope(|scope| {
            for i in 0..8 {
                let dest = &path;
                scope.spawn(move || {
                    let mut r = sample();
                    r["ticker"] = json!(format!("S{i}"));
                    assert_eq!(append(dest, &[r], at()).unwrap().inserted, 1);
                });
            }
        });
        assert_eq!(read_store(&path).unwrap().len(), 8);
    }

    #[test]
    fn schedule_keeps_completed_context_skips_current_and_retains_health() {
        let root = root();
        let report = collect(&root.0, false, &mock).unwrap();
        assert_eq!(report["status"], "AVAILABLE", "{report}");
        assert_eq!(report["inserted"], 1);
        let stored = read_store(&root.0.join(SCHEDULED)).unwrap();
        assert!(n(&stored[0]["daily_sigma20"]).unwrap() > 0.);
        assert_eq!(stored[0]["adv20_notional_usd"], 11450.);
        assert_eq!(
            collect(&root.0, false, &mock).unwrap()["duplicate_count"],
            1
        );
        assert_eq!(
            collect(&root.0, true, &|_, _| panic!("unexpected request")).unwrap()["status"],
            "UP_TO_DATE"
        );
        let previous = config(&root.0, HEALTH).unwrap();
        let failed = collect(&root.0, false, &|_, _| Err("offline".into())).unwrap();
        assert_eq!(failed["status"], "UNAVAILABLE");
        assert_eq!(
            failed["providers"][0]["last_success"],
            previous["providers"][0]["last_success"]
        );
        assert_eq!(failed["observation_count"], 1);
    }

    #[test]
    fn api_uses_one_refresh_and_keeps_issuer_capture_separate() {
        let root = root();
        let count = AtomicUsize::new(0);
        let fetch = |url: &str, t: f64| {
            count.fetch_add(1, Ordering::Relaxed);
            mock(url, t)
        };
        let data = refresh(&root.0, None, None, None, &fetch).unwrap();
        assert_eq!(data["ingestion"]["api_created_observation"], true);
        assert!(!root.0.join(SCHEDULED).exists());
        assert_eq!(read_store(&root.0.join(CAPTURED)).unwrap().len(), 1);
        assert_eq!(
            dataset_from_history(&root.0, &data).unwrap()["status"],
            "AVAILABLE"
        );
        let provider = &config(&root.0, INPUTS).unwrap()["providers"][0];
        let registry = config(&root.0, REGISTRY).unwrap();
        let load = cached(&root.0, provider, &registry, &fetch);
        assert_eq!(load.rows.len(), 1);
        assert_eq!(count.load(Ordering::Relaxed), 2);
        let mut mixed = provider.clone();
        mixed["tickers"] = json!(["SPXL", "SPXS"]);
        let load = acquire(&mixed, &registry, &mock).unwrap();
        assert_eq!(load.diagnostic["status"], "DEGRADED");
        assert_eq!(load.diagnostic["coverage_ratio"], 0.5);
        assert_eq!(load.diagnostic["partial_errors"]["SPXS"], "offline");
    }

    #[test]
    fn preopen_metadata_keeps_the_previous_bar_complete() {
        let day = records::date("2026-06-10").unwrap();
        let close = day.and_hms_opt(20, 0, 0).unwrap().and_utc().timestamp();
        let next = 24 * 3600;
        for (time, start, end, partial) in [
            (close, close - 23400 + next, close + next, false),
            (close - 3600, close - 23400, close, true),
            (close, close - 23400, close, false),
        ] {
            let mut doc: V = serde_json::from_slice(&bars(day)).unwrap();
            let meta = &mut doc["chart"]["result"][0]["meta"];
            meta["regularMarketTime"] = json!(time);
            meta["currentTradingPeriod"] = json!({"regular":{"start":start,"end":end}});
            let chart = yahoo(doc.to_string().as_bytes(), "SPY").unwrap();
            assert_eq!(a(&chart["candles"]).last().unwrap()["partial"], partial);
        }
    }

    // Each root is a new runner. Only the captured store is carried over.
    fn runner(store: Option<&Root>) -> Root {
        let next = root();
        if let Some(old) = store {
            fs::create_dir(next.0.join("runtime")).unwrap();
            fs::copy(old.0.join(CAPTURED), next.0.join(CAPTURED)).unwrap();
        }
        next
    }

    #[test]
    fn next_run_persists_context_missing_at_capture() {
        let day = now().date_naive().pred_opt().unwrap();
        let early = root();
        // The issuer already has the new trade date, while the chart ends one day earlier.
        let data = refresh(&early.0, None, None, None, &|url, t| {
            if url.contains("/chart/") {
                Ok(bars(day.pred_opt().unwrap()))
            } else {
                mock(url, t)
            }
        })
        .unwrap();
        assert!(data["rows"][0]["underlying_return_today"].is_null());
        let late = runner(Some(&early));
        refresh(&late.0, None, None, None, &mock).unwrap();
        let rows = read_store(&late.0.join(CAPTURED)).unwrap();
        assert_eq!(rows.len(), 2);
        assert_eq!(rows[1]["revision_status"], "CONTEXT_SUPPLEMENT");
        assert_eq!(rows[1]["shares_outstanding"], rows[0]["shares_outstanding"]);
        assert_eq!(rows[1]["adv20_notional_usd"], 11450.);
        assert!(!rows[1]["underlying_return_today"].is_null());
        // A complete store needs no further request on another runner.
        let last = runner(Some(&late));
        let offline = |_: &str, _: f64| -> Result<Vec<u8>> { panic!("unexpected request") };
        assert_eq!(supplement(&last.0.join(CAPTURED), &offline).unwrap(), 0);
        let count = AtomicUsize::new(0);
        let fetch = |url: &str, t: f64| {
            if !url.contains("/chart/") {
                count.fetch_add(1, Ordering::Relaxed);
            }
            mock(url, t)
        };
        refresh_with_policy(&last.0, None, None, None, &fetch, true).unwrap();
        assert_eq!(count.load(Ordering::Relaxed), 1);
    }

    #[test]
    fn restored_store_reaches_twenty_sessions_and_a_missing_one_restarts() {
        let day = now().date_naive().pred_opt().unwrap();
        let current = |store: Option<&Root>| {
            let next = runner(store);
            let data = refresh(&next.0, None, None, None, &mock).unwrap();
            let mut data = dataset_from_history(&next.0, &data).unwrap();
            data["underlyings"][0]["current_day_estimated_rebalance"].take()
        };
        for (prior, expected) in [(18, 19), (19, 20)] {
            let old = root();
            let rows: Vec<_> = (1..=prior)
                .map(|i| {
                    let date = (day - chrono::Duration::days(i)).to_string();
                    let mut row = sample();
                    put(
                        &mut row,
                        json!({"date":date,"published_at":date,"available_at":format!("{date}T23:59:59Z"),
                        "source":"https://example.invalid/SPXL.csv","underlying_return_today":-0.01,
                        "daily_sigma20":0.01,"adv20_notional_usd":10000.}),
                    );
                    row
                })
                .collect();
            let written = append(&old.0.join(CAPTURED), &rows, now()).unwrap();
            assert_eq!(written.inserted, prior as usize);
            let reb = current(Some(&old));
            assert_eq!(reb["status"], "AVAILABLE");
            assert_eq!(reb["historical_percentile_observations"], expected);
            assert_eq!(reb["sell_pressure_percentile"].is_null(), expected < 20);
        }
        let fresh = current(None);
        assert_eq!(fresh["status"], "AVAILABLE");
        assert_eq!(fresh["historical_percentile_observations"], 1);
        assert!(fresh["sell_pressure_percentile"].is_null());
    }

    #[test]
    fn failed_refresh_retains_store_and_explicit_csv_is_isolated() {
        let root = root();
        append(&root.0.join(SCHEDULED), &[sample()], at()).unwrap();
        let data = refresh(&root.0, None, None, None, &|_, _| Err("offline".into())).unwrap();
        assert_eq!(data["ingestion"]["live_refresh"], "UNAVAILABLE");
        assert_eq!(data["status"], "AVAILABLE");
        assert_eq!(data["provider_type"], "scheduled_immutable_store");
        let path = root.0.join("input.csv");
        let text = "date,published_at,symbol,underlying,leverage,nav,shares_outstanding\n2025-03-21,2025-03-21,TEST,ABC,2,12,300\n";
        fs::write(&path, text).unwrap();
        let data = refresh(
            &root.0,
            None,
            None,
            Some(path.to_str().unwrap().to_owned()),
            &|url, _| {
                assert!(url.contains("/ABC?"));
                Err("offline".into())
            },
        )
        .unwrap();
        assert_eq!(data["ingestion"]["mode"], "USER_CSV");
        assert_eq!(data["rows"].as_array().unwrap().len(), 1);
        assert_eq!(data["rows"][0]["ticker"], "TEST");
        let http = json!({"type":"issuer_http_csv","url":"https://example.invalid/data.csv"});
        let data = acquire(&http, &json!({}), &|url, _| {
            if url.ends_with(".csv") {
                Ok(text.as_bytes().to_vec())
            } else {
                Err("offline".into())
            }
        })
        .unwrap();
        assert_eq!(data.rows[0]["symbol"], "TEST");
        assert_eq!(data.context["status"], "UNAVAILABLE");
    }

    #[test]
    fn provider_failures_are_coalesced_and_expire() {
        let root = root();
        let provider = &config(&root.0, INPUTS).unwrap()["providers"][0];
        let registry = config(&root.0, REGISTRY).unwrap();
        let attempts = AtomicUsize::new(0);
        let fetch = |_: &str, _: f64| {
            attempts.fetch_add(1, Ordering::Relaxed);
            Err("offline".into())
        };
        thread::scope(|scope| {
            for _ in 0..6 {
                scope.spawn(|| {
                    assert!(cached(&root.0, provider, &registry, &fetch).rows.is_empty())
                });
            }
        });
        assert_eq!(attempts.load(Ordering::Relaxed), 1);
        let key = state::hash(&json!([root.0.to_string_lossy(), provider, registry]));
        let mut entries = CACHE.lock().unwrap();
        let entry = entries.iter_mut().find(|(k, _, _)| k == &key).unwrap();
        entry.1 -= Duration::from_secs(301);
        drop(entries);
        assert!(cached(&root.0, provider, &registry, &fetch).rows.is_empty());
        assert_eq!(attempts.load(Ordering::Relaxed), 2);
    }
}
