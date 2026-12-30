//! HSI daily reports use a front-month settlement proxy, never an intraday quote.
use super::*;
use chrono::{Datelike, Months, Utc};
use chrono_tz::Asia::Hong_Kong;

pub(crate) fn fetch(root: &Path, http: &impl transport::Transport) -> Result<Value> {
    fetch_at(
        root,
        Utc::now().with_timezone(&Hong_Kong).date_naive(),
        http,
    )
}

pub(crate) fn fetch_at(
    root: &Path,
    mut day: NaiveDate,
    http: &impl transport::Transport,
) -> Result<Value> {
    let base = "https://www.hkex.com.hk/eng/stat/dmstat/dayrpt";
    for _ in 0..8 {
        let date = day.format("%y%m%d");
        if let Ok(options) = http.text(&format!("{base}/hsio{date}.htm"))
            && options.contains("DAILY MARKET REPORT")
            && let Ok(futures) = http.text(&format!("{base}/hsif{date}.htm"))
        {
            return convert(root, day, &options, &futures);
        }
        day = day.pred_opt().ok_or("Invalid report date")?;
    }
    Err("往回 8 天都抓不到 HKEX 日報".into())
}

fn decimal(text: &str) -> Option<f64> {
    text.replace([',', '+'], "")
        .parse::<f64>()
        .ok()
        .filter(|v| v.is_finite())
}

// HSI report convention uses the second-last weekday, without holiday adjustments.
fn expiry(month: &str) -> Option<NaiveDate> {
    if month.len() != 6
        || !month.is_ascii()
        || !digits(&month[4..])
        || !month[..3].bytes().all(|b| b.is_ascii_uppercase())
        || month.as_bytes()[3] != b'-'
    {
        return None;
    }
    let start =
        NaiveDate::parse_from_str(&format!("01-{}-20{}", &month[..3], &month[4..]), "%d-%b-%Y")
            .ok()?;
    let mut day = start.checked_add_months(Months::new(1))?;
    let mut count = 0;
    while count < 2 {
        day = day.pred_opt()?;
        if day.weekday().number_from_monday() <= 5 {
            count += 1
        }
    }
    Some(day)
}

fn sections(line: &str) -> Option<[Vec<&str>; 3]> {
    if !line.starts_with(|c: char| c.is_ascii_uppercase()) {
        return None;
    }
    let mut parts = line.split('|');
    let fields =
        [parts.next()?, parts.next()?, parts.next()?].map(|s| s.split_whitespace().collect());
    if parts.next().is_some() {
        return None;
    }
    Some(fields)
}

fn series(line: &str, day: NaiveDate, max_iv: f64) -> Option<Value> {
    let [header, session, combined] = sections(line)?;
    if header.len() < 3 || session.len() != 7 || combined.len() != 5 {
        return None;
    }
    let expiry = expiry(header[0])?;
    let strike = decimal(header[1])?;
    let kind = match header[2] {
        "C" => "call",
        "P" => "put",
        _ => return None,
    };
    let price = decimal(session[3])?;
    let iv = decimal(session[5])? / 100.;
    let volume = decimal(session[6])? as i64;
    let oi = decimal(combined[3])? as i64;
    if expiry < day || strike <= 0. || iv <= 0. || iv > max_iv || (volume == 0 && oi == 0) {
        return None;
    }
    Some(
        json!({"expiration":expiry.to_string(),"strike":strike,"type":kind,"bid":price,"ask":price,
        "mid":price,"iv":iv,"iv_source":"exchange_daily_report","volume":volume,"open_interest":oi,"greeks":{"delta":null}}),
    )
}

pub(crate) fn convert(root: &Path, day: NaiveDate, options: &str, futures: &str) -> Result<Value> {
    let max_iv = limit(root, "hkex")?;
    let spot = futures
        .lines()
        .find_map(|line| {
            let [header, session, _] = sections(line)?;
            expiry(header.first()?)?;
            if session.len() != 6 {
                return None;
            }
            decimal(session[4]).filter(|p| *p > 0.)
        })
        .ok_or("HKEX 期貨日報裡找不到可用的近月結算價")?;
    let ts = stamp(instant(
        &format!("{day}T16:15:00"),
        Some("Asia/Hong_Kong"),
        "source",
    )?);
    let mut result = json!({"symbol":"HSI","market":"HK_EQUITY","underlying_price":spot,"timestamp":ts,
        "source_metadata":{"provider":"HKEX daily derivatives report","analysis_price":{"value":spot,
        "source_field":"front_month_futures.settlement","kind":"settlement_proxy","timestamp":ts,
        "is_fallback":false,"intraday_eligible":false,"label":"近月期貨結算價代理"}}});
    result["options"] = Value::Array(
        options
            .lines()
            .filter_map(|line| series(line, day, max_iv))
            .collect(),
    );
    Ok(result)
}
