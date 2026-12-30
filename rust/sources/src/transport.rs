use super::*;
use std::{
    io::Read,
    process::{Command, Stdio},
};

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub(super) enum Endpoint {
    FinraPage,
    Workbook,
    Current,
    Annual(i32),
    Summary,
    Series,
    Etf,
    Health,
    Thermo,
}
impl Endpoint {
    pub(super) fn url(self) -> String {
        use Endpoint::*;
        match self {
            FinraPage => "https://www.finra.org/rules-guidance/key-topics/margin-accounts/margin-statistics",
            Workbook => "https://www.finra.org/sites/default/files/2021-03/margin-statistics.xlsx",
            Current => "https://www.cftc.gov/dea/newcot/FinFutWk.txt",
            Annual(year) => return format!("https://www.cftc.gov/files/dea/history/fut_fin_txt_{year}.zip"),
            Summary => "https://kimpremium.com/api/v1/summary",
            Series => "https://kimpremium.com/api/v1/series?fields=d%2Cr2%2Cp10%2Ckospi%2Ckosdaq%2Cspx%2Cfin%2CfinKospi%2CfinKosdaq%2Cdep%2CderivDep%2Crp%2Ccol%2Cliq%2CliqR%2Cmisu%2Cr1%2Cr1p%2Cr1q%2Cmcap%2Cloan%2Cmg%2Cutil",
            Etf => "https://kimpremium.com/data/etf.json",
            Health => "https://kimpremium.com/api/v1/health",
            Thermo => "https://kimpremium.com/api/v1/thermo",
        }.into()
    }
}

pub(super) fn fetch(endpoint: Endpoint) -> Result<Vec<u8>> {
    use Endpoint::*;
    const LIMIT: u64 = 16 * 1024 * 1024;
    let timeout = match endpoint {
        Workbook | Annual(_) => "20",
        _ => "15",
    };
    let accept = match endpoint {
        Summary | Series | Etf | Health | Thermo => "Accept: application/json",
        _ => "Accept: */*",
    };
    // No redirects, config file, arbitrary URL, or provider stderr in API responses.
    let mut child = Command::new("curl")
        .args([
            "-q",
            "--proto",
            "=https",
            "--silent",
            "--fail",
            "--connect-timeout",
            "6",
            "--max-time",
            timeout,
            "--max-filesize",
            &LIMIT.to_string(),
            "--user-agent",
            "options-intelligence-positioning/1.0 research",
            "--header",
            accept,
            "--write-out",
            "%{http_code}",
            "--url",
            &endpoint.url(),
        ])
        .stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::null())
        .spawn()
        .map_err(|_| "Public provider transport unavailable")?;
    let mut data = Vec::new();
    // Older curl versions only enforce --max-filesize when Content-Length is known.
    let read = child
        .stdout
        .take()
        .unwrap()
        .take(LIMIT + 4)
        .read_to_end(&mut data);
    if read.is_err() || data.len() as u64 > LIMIT + 3 {
        let _ = child.kill();
        let _ = child.wait();
        return Err("Public provider transfer failed or exceeded size limit".into());
    }
    let status = child
        .wait()
        .map_err(|_| "Public provider transport interrupted")?;
    if !status.success() {
        return Err(format!(
            "Public provider request failed (curl {})",
            status.code().unwrap_or(-1)
        ));
    }
    if !data.ends_with(b"200") {
        return Err("Unexpected public provider HTTP status".into());
    }
    data.truncate(data.len() - 3);
    Ok(data)
}
