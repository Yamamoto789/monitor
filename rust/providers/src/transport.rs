//! Bounded, anonymous requests to the same public endpoints as the Python adapters.
//! Never follow redirects or read curl configuration or expose response bodies on failure.
use super::{Result, Value};
use std::{
    cell::Cell,
    io::Read,
    process::{Command, Stdio},
    time::Instant,
};

const LIMIT: u64 = 12 * 1024 * 1024;
const UNAVAILABLE: &str = "Option data provider unavailable";
const PREFIXES: [&str; 5] = [
    "https://www.deribit.com/api/v2/public/",
    "https://www.okx.com/api/v5/",
    "https://mis.taifex.com.tw/futures/api/getQuoteList",
    "https://www.hkex.com.hk/eng/stat/dmstat/dayrpt/",
    "https://hq.sinajs.cn/list=",
];

pub(crate) trait Transport {
    fn request(&self, url: &str, body: Option<&Value>) -> Result<Vec<u8>>;

    fn json(&self, url: &str, body: Option<&Value>) -> Result<Value> {
        serde_json::from_slice(&self.request(url, body)?)
            .map_err(|_| "Invalid option data response".into())
    }

    fn text(&self, url: &str) -> Result<String> {
        // HKEX and Sina numeric columns are ASCII. Preserve the unused non-ASCII bytes.
        Ok(self
            .request(url, None)?
            .into_iter()
            .map(char::from)
            .collect())
    }
}

// Limit a complete chain acquisition, including chained requests, report
// lookbacks and Sina batches. A single slow upstream cannot restart the clock.
pub(crate) struct Public {
    start: Instant,
    remaining: Cell<u64>,
}

impl Public {
    pub(crate) fn new() -> Self {
        Self {
            start: Instant::now(),
            remaining: Cell::new(3 * LIMIT),
        }
    }
}

impl Transport for Public {
    fn request(&self, url: &str, body: Option<&Value>) -> Result<Vec<u8>> {
        if !PREFIXES.iter().any(|p| url.starts_with(p)) || body.is_some() != (url == PREFIXES[2]) {
            return Err("Invalid option data request".into());
        }
        let seconds = 45u64.saturating_sub(self.start.elapsed().as_secs()).min(15);
        let limit = self.remaining.get().min(LIMIT);
        if seconds == 0 || limit == 0 {
            return Err(UNAVAILABLE.into());
        }
        let mut cmd = Command::new("curl");
        cmd.args([
            "-q",
            "--proto",
            "=https",
            "--globoff",
            "--fail",
            "--silent",
            "--connect-timeout",
            "5",
            "--max-time",
            &seconds.to_string(),
            "--max-filesize",
            &limit.to_string(),
            "-A",
            "Mozilla/5.0",
        ]);
        if let Some(body) = body {
            cmd.args([
                "-H",
                "Content-Type: application/json",
                "--data-raw",
                &body.to_string(),
            ]);
        }
        if url.starts_with(PREFIXES[4]) {
            cmd.args(["-e", "https://finance.sina.com.cn"]);
        }
        let mut child = cmd
            .args(["--url", url])
            .stdin(Stdio::null())
            .stdout(Stdio::piped())
            .stderr(Stdio::null())
            .spawn()
            .map_err(|_| UNAVAILABLE)?;
        // Bound chunked responses too, even with older system curl.
        let mut bytes = Vec::new();
        let read = child
            .stdout
            .take()
            .expect("piped stdout")
            .take(limit + 1)
            .read_to_end(&mut bytes);
        self.remaining
            .set(self.remaining.get().saturating_sub(bytes.len() as u64));
        if read.is_err() || bytes.len() as u64 > limit {
            let _ = child.kill();
            let _ = child.wait();
            return Err(UNAVAILABLE.into());
        }
        let status = child.wait().map_err(|_| UNAVAILABLE)?;
        if !status.success() {
            return Err(UNAVAILABLE.into());
        }
        Ok(bytes)
    }
}

/// Run a fixed provider request with a hard cap, including chunked HTTP bodies.
pub(super) fn bounded(cmd: &mut Command, limit: u64, error: &str) -> Result<Vec<u8>> {
    let mut child = cmd
        .stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::null())
        .spawn()
        .map_err(|_| error)?;
    let mut bytes = Vec::new();
    let read = child
        .stdout
        .take()
        .expect("piped stdout")
        .take(limit + 1)
        .read_to_end(&mut bytes);
    if read.is_err() || bytes.len() as u64 > limit {
        let _ = child.kill();
        let _ = child.wait();
        return Err(error.into());
    }
    if !child.wait().is_ok_and(|s| s.success()) {
        return Err(error.into());
    }
    Ok(bytes)
}
