//! Public input transport and the two integration boundaries (browser pricing, private providers).
use crate::{
    archive::model,
    calendar::{Calendar, Day},
};
use anyhow::{Context, Result, bail, ensure};
use serde_json::{Value, json};
use std::{
    collections::BTreeMap,
    io::{Read, Write},
    path::Path,
    process::{Command, Stdio},
    thread,
    time::{Duration, Instant},
};

/// Enforce a hard response limit even for chunked transfers and older curl.
/// Only a complete HTTP 200 response is data. In particular, a redirect or a
/// cache miss must never be interpreted as a cached option chain.
pub(crate) fn transfer(command: &mut Command, input: Option<&[u8]>, limit: u64) -> Result<Vec<u8>> {
    let mut child = command
        .env_remove("DXFEED_TOKEN")
        .env_remove("THETADATA_API_KEY")
        .args(["--write-out", "%{http_code}"])
        .stdin(if input.is_some() {
            Stdio::piped()
        } else {
            Stdio::null()
        })
        .stdout(Stdio::piped())
        .stderr(Stdio::null())
        .spawn()?;
    let mut data = Vec::new();
    let transfer = (|| -> Result<()> {
        if let Some(input) = input {
            child.stdin.take().unwrap().write_all(input)?;
        }
        child
            .stdout
            .take()
            .unwrap()
            .take(limit + 4)
            .read_to_end(&mut data)?;
        ensure!(
            data.len() as u64 <= limit + 3,
            "Response exceeded transfer limit"
        );
        Ok(())
    })();
    if transfer.is_err() {
        let _ = child.kill();
    }
    let status = child.wait()?;
    transfer?;
    ensure!(
        status.success() && data.ends_with(b"200"),
        "Provider unavailable"
    );
    data.truncate(data.len() - 3);
    Ok(data)
}

fn public_request(url: &str, body: Option<&str>, limit: u64) -> Result<Command> {
    ensure!(url.starts_with("https://"), "Expected HTTPS");
    let mut cmd = Command::new("curl");
    cmd.args([
        "-q",
        "-fsS",
        "--globoff",
        "--proto",
        "=https",
        "--proto-redir",
        "=https",
        "--max-time",
        "25",
        "--max-filesize",
        &limit.to_string(),
    ]);
    // FRED CSV requests use curl's default user agent, as in the original
    // website builder. The custom client string can cause a stream reset.
    if !url.starts_with("https://fred.stlouisfed.org/graph/fredgraph.csv?") {
        cmd.args(["-A", "Macro-Monitor/1.0"]);
    }
    if let Some(data) = body {
        cmd.args(["--data-raw", data]);
    } else {
        cmd.arg("--location");
    }
    cmd.args(["--url", url]);
    Ok(cmd)
}

#[test]
fn fred_csv_uses_curl_defaults_and_keeps_transport_guards() {
    let url = "https://fred.stlouisfed.org/graph/fredgraph.csv?id=SP500";
    let cmd = public_request(url, None, 2000000).unwrap();
    let args: Vec<_> = cmd.get_args().map(|s| s.to_str().unwrap()).collect();
    assert!(!args.contains(&"-A"));
    assert!(args.windows(2).any(|a| a == ["--proto-redir", "=https"]));
    assert!(args.windows(2).any(|a| a == ["--max-filesize", "2000000"]));
    assert!(public_request("http://fred.stlouisfed.org/", None, 100).is_err());
    assert!(
        public_request("https://www.cftc.gov/", None, 100)
            .unwrap()
            .get_args()
            .any(|a| a == "Macro-Monitor/1.0")
    );
}

/// Restrict requests to HTTPS. No curlrc, cookies, credentials or response text in errors.
pub(crate) fn request(url: &str, body: Option<&str>, limit: u64) -> Result<String> {
    let bytes = transfer(&mut public_request(url, body, limit)?, None, limit)?;
    let text = String::from_utf8(bytes).map_err(|_| anyhow::anyhow!("Invalid UTF-8 response"))?;
    Ok(text.trim_start_matches('\u{feff}').to_owned())
}

pub fn download(url: &str) -> Result<String> {
    request(url, None, 2_000_000)
}

pub(crate) type Csv = BTreeMap<String, String>;
pub(crate) fn csv_rows(text: &str) -> impl Iterator<Item = csv::Result<Csv>> + '_ {
    csv::Reader::from_reader(text.as_bytes()).into_deserialize::<Csv>()
}
pub(crate) fn cell<'a>(r: &'a Csv, key: &str) -> Result<&'a str> {
    r.get(key).map(String::as_str).context("Missing CSV column")
}

pub fn curves(text: &str, cutoff: &str) -> Result<Value> {
    const TENORS: [&str; 11] = [
        "1 Mo", "3 Mo", "6 Mo", "1 Yr", "2 Yr", "3 Yr", "5 Yr", "7 Yr", "10 Yr", "20 Yr", "30 Yr",
    ];
    let mut values = BTreeMap::new();
    let cutoff: Day = cutoff.parse()?;
    for record in csv_rows(text) {
        let row = record?;
        let day = Day::parse_from_str(cell(&row, "Date")?, "%m/%d/%Y")?;
        if day > cutoff
            || TENORS.iter().any(|k| {
                matches!(
                    row.get(*k).map(String::as_str),
                    None | Some("" | "N/A" | ".")
                )
            })
        {
            continue;
        }
        let mut rates = vec![json!(day)];
        for field in TENORS {
            let value: f64 = cell(&row, field)?.parse()?;
            ensure!(value > -10. && value < 50., "Invalid Treasury curve");
            rates.push(json!(value));
        }
        ensure!(
            values.insert(day, rates).is_none(),
            "Duplicate Treasury curve"
        );
    }
    Ok(json!(
        values
            .values()
            .skip(values.len().saturating_sub(30))
            .collect::<Vec<_>>()
    ))
}

const SOURCE: [(&str, &str); 6] = [
    (
        "market",
        "https://fred.stlouisfed.org/graph/fredgraph.csv?id=SP500,VIXCLS",
    ),
    (
        "sectors",
        "https://fred.stlouisfed.org/graph/fredgraph.csv?id=NASDAQBANK,NASDAQTRAN,NASDAQINSR,NASDAQINDS,NASDAQIXCO,NASDAQIXTC,NASDAQNBI",
    ),
    (
        "SOFR",
        "https://fred.stlouisfed.org/graph/fredgraph.csv?id=SOFR",
    ),
    (
        "IORB",
        "https://fred.stlouisfed.org/graph/fredgraph.csv?id=IORB",
    ),
    (
        "UPRO",
        "https://accounts.profunds.com/etfdata/ByFund/UPRO-historical_nav.csv",
    ),
    (
        "SPXU",
        "https://accounts.profunds.com/etfdata/ByFund/SPXU-historical_nav.csv",
    ),
];

fn positive(value: &str) -> Result<f64> {
    let v: f64 = value.parse()?;
    ensure!(v.is_finite() && v > 0., "Invalid close");
    Ok(v)
}

fn trailing_closes(
    text: &str,
    column: &str,
    prior: Day,
    expected: f64,
    cutoff: Day,
) -> Result<BTreeMap<Day, f64>> {
    let mut closes = BTreeMap::new();
    for record in csv_rows(text) {
        let row = record?;
        let day = Day::parse_from_str(cell(&row, "DATE")?, "%m/%d/%Y")?;
        if day < prior || day > cutoff {
            continue;
        }
        ensure!(
            closes.insert(day, positive(cell(&row, column)?)?).is_none(),
            "Duplicate close"
        );
    }
    ensure!(
        (closes.get(&prior).context("Missing overlap")? - expected).abs() <= 0.011,
        "Inconsistent overlap"
    );
    Ok(closes)
}

pub fn complete_closes(
    calendar: &Calendar,
    text: &mut String,
    cutoff: Day,
    fetch: impl Fn(&str) -> Result<String>,
) -> Result<BTreeMap<Day, Vec<String>>> {
    let mut filled: BTreeMap<Day, Vec<String>> = BTreeMap::new();
    if !calendar.session(cutoff) {
        return Ok(filled);
    }
    let mut market: BTreeMap<Day, [Option<f64>; 2]> = BTreeMap::new();
    for record in csv_rows(text) {
        let row = record?;
        let day: Day = cell(&row, "observation_date")?.parse()?;
        for (i, key) in ["SP500", "VIXCLS"].into_iter().enumerate() {
            let field = cell(&row, key)?;
            if matches!(field, "" | ".") {
                continue;
            }
            ensure!(
                market.entry(day).or_default()[i]
                    .replace(positive(field)?)
                    .is_none(),
                "Duplicate FRED close"
            );
        }
    }
    for (i, (symbol, column)) in [("SPX", "SPX"), ("VIX", "CLOSE")].into_iter().enumerate() {
        if market.get(&cutoff).is_some_and(|r| r[i].is_some()) {
            continue;
        }
        let Some((prior, expected)) = market
            .range(..cutoff)
            .rev()
            .find_map(|(d, r)| r[i].map(|v| (*d, v)))
        else {
            continue;
        };
        if (cutoff - prior).num_days() > 7 {
            continue;
        }
        let url =
            format!("https://cdn.cboe.com/api/global/us_indices/daily_prices/{symbol}_History.csv");
        let Ok(closes) =
            fetch(&url).and_then(|s| trailing_closes(&s, column, prior, expected, cutoff))
        else {
            continue;
        };
        let mut next = prior;
        while next < cutoff {
            next = calendar.next(next)?;
            let Some(value) = closes.get(&next) else {
                break;
            };
            market.entry(next).or_default()[i] = Some(*value);
            filled.entry(next).or_default().push(symbol.to_owned());
        }
    }
    if !filled.is_empty() {
        *text = "observation_date,SP500,VIXCLS\n".into();
        for (d, values) in market {
            let [a, b] = values.map(|x| x.map(|x| x.to_string()).unwrap_or_default());
            text.push_str(&format!("{d},{a},{b}\n"));
        }
    }
    Ok(filled)
}

pub fn baseline(root: &Path, cutoff: &str) -> Result<Value> {
    baseline_with(root, cutoff, download)
}

pub fn baseline_with(
    root: &Path,
    cutoff: &str,
    fetch: impl Fn(&str) -> Result<String> + Sync,
) -> Result<Value> {
    let calendar = Calendar::load(root)?;
    let mut inputs = BTreeMap::new();
    // Keep the original three-download bound. A partially fetched batch cannot
    // be published, and a worker failure never leaves detached network jobs.
    for batch in SOURCE.chunks(3) {
        thread::scope(|scope| -> Result<()> {
            let fetch = &fetch;
            let handles: Vec<_> = batch
                .iter()
                .map(|&(name, url)| (name, scope.spawn(move || fetch(url))))
                .collect();
            for (name, handle) in handles {
                inputs.insert(
                    name,
                    handle
                        .join()
                        .map_err(|_| anyhow::anyhow!("Market input worker interrupted"))??,
                );
            }
            Ok(())
        })?;
    }
    let filled = complete_closes(
        &calendar,
        inputs.get_mut("market").unwrap(),
        cutoff.parse()?,
        fetch,
    )?;
    let compute =
        |count: usize| model(json!({"op":"seven","cutoff":cutoff,"inputs":inputs,"count":count}));
    let mut result = compute(0).or_else(|_| compute(126))?;
    let mut history = result["history"].take();
    let mut study = model(json!({"op":"study","history":history}))?;
    for item in history.as_array_mut().context("Missing history")? {
        let day: Day = item["day"]
            .as_str()
            .context("Missing observation")?
            .parse()?;
        if let Some(list) = filled.get(&day) {
            item["cboeCloses"] = json!(list);
        }
    }
    let end: Day = study["end"].as_str().context("Missing end")?.parse()?;
    if let Some(list) = filled.get(&end) {
        study["cboeCloses"] = json!(list);
    }
    study["calibration"] = model(json!({"op":"calibration","history":history}))?;
    let rows = result["rows"].as_array().context("Missing rows")?;
    ensure!(rows.len() >= 126, "Insufficient daily series");
    Ok(
        json!({"rows":&rows[rows.len()-126..],"study":study,"intraday":result["intraday"],"history":history}),
    )
}

fn child_json(mut command: Command, input: &Value, timeout: u64) -> Result<Value> {
    let mut child = command
        .env_remove("DXFEED_TOKEN")
        .env_remove("THETADATA_API_KEY")
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::null())
        .spawn()?;
    let stdin = child.stdin.take().unwrap();
    let stdout = child.stdout.take().unwrap();
    let started = Instant::now();
    thread::scope(|scope| {
        let writer = scope.spawn(move || serde_json::to_writer(stdin, input));
        let reader = scope.spawn(move || {
            let mut output = Vec::new();
            stdout
                .take(128 * 1024 * 1024 + 1)
                .read_to_end(&mut output)?;
            Ok::<_, std::io::Error>(output)
        });
        let status = loop {
            if let Some(status) = child.try_wait()? {
                break status;
            }
            if started.elapsed() >= Duration::from_secs(timeout) {
                let _ = child.kill();
                let _ = child.wait();
                bail!("Provider timeout");
            }
            thread::sleep(Duration::from_millis(20));
        };
        ensure!(status.success(), "Provider failed");
        writer
            .join()
            .map_err(|_| anyhow::anyhow!("Provider input failed"))??;
        let output = reader
            .join()
            .map_err(|_| anyhow::anyhow!("Provider output failed"))??;
        ensure!(
            output.len() <= 128 * 1024 * 1024,
            "Provider response too large"
        );
        Ok(serde_json::from_slice(&output)?)
    })
}

pub fn price(root: &Path, snapshot: &Value, rates: &Value) -> Result<Value> {
    let mut cmd = Command::new("node");
    cmd.env_remove("MONITOR_MARKETDATA_TOKEN")
        .current_dir(root)
        .arg("scripts/price_chain.cjs");
    child_json(cmd, &json!({"snapshot":snapshot,"rates":rates}), 60)
}

/// Ask the native service for a single snapshot. Never substitute a different
/// data source or pass a missing snapshot to the archive.
pub fn snapshot(root: &Path, symbol: &str, source: &str) -> Result<Value> {
    let executable = match std::env::var_os("MONITOR_BIN").filter(|s| !s.is_empty()) {
        Some(path) => std::path::PathBuf::from(path).canonicalize()?,
        None => std::env::current_exe()?
            .with_file_name(format!("macro-monitor{}", std::env::consts::EXE_SUFFIX)),
    };
    ensure!(
        executable.is_file(),
        "Build macro-monitor alongside monitor-collector"
    );
    let mut cmd = Command::new(executable);
    cmd.arg("snapshot")
        .current_dir(root)
        .env("MONITOR_ROOT", root);
    let report = child_json(
        cmd,
        &json!({"query":{"symbol":symbol,"source":source}}),
        300,
    )?;
    ensure!(
        report.is_object(),
        "Native snapshot unavailable for requested provider"
    );
    Ok(report)
}
