use super::*;
use chrono::{Datelike, Utc};
use chrono_tz::Asia::Shanghai;
use std::collections::BTreeSet;

fn fields(text: &str) -> impl Iterator<Item = (&str, Vec<&str>)> {
    text.lines().filter_map(|line| {
        let (name, quoted) = line.trim().strip_prefix("var hq_str_")?.split_once('=')?;
        let body = quoted.trim().trim_end_matches(';').trim_matches('"');
        Some((name, body.split(',').collect()))
    })
}

pub(crate) fn fetch(root: &Path, symbol: &str, http: &impl transport::Transport) -> Result<Value> {
    let get = |codes: &str| http.text(&format!("https://hq.sinajs.cn/list={codes}"));
    let now = Utc::now().with_timezone(&Shanghai);
    let mut contracts = BTreeSet::new();
    for offset in 0..12 {
        let month = now.year() * 12 + now.month0() as i32 + offset;
        let key = format!("{symbol}{:02}{:02}", month / 12 % 100, month % 12 + 1);
        let listing = get(&format!("OP_UP_{key},OP_DOWN_{key}"))?;
        for (_, codes) in fields(&listing) {
            for code in codes {
                if code.len() <= 24 && code.strip_prefix("CON_OP_").is_some_and(digits) {
                    contracts.insert(code.to_owned());
                    if contracts.len() > 4000 {
                        return Err("Sina contract limit exceeded".into());
                    }
                }
            }
        }
    }
    if contracts.is_empty() {
        return Err(format!(
            "新浪接口查不到 {symbol} 的任何期權合約（代碼錯誤或接口變動）"
        ));
    }
    let mut quotes = json!({});
    for chunk in contracts.into_iter().collect::<Vec<_>>().chunks(80) {
        let text = get(&chunk.join(","))?;
        for (name, row) in fields(&text) {
            if chunk.iter().any(|code| code == name) {
                quotes[name] = json!(row)
            }
        }
    }
    let prefix = if symbol.starts_with('1') { "sz" } else { "sh" };
    let code = format!("s_{prefix}{symbol}");
    let text = get(&code)?;
    let spot = fields(&text)
        .find(|(name, _)| *name == code)
        .map(|(_, row)| json!(row))
        .unwrap_or_default();
    convert(root, symbol, &quotes, &spot)
}

pub(crate) fn convert(
    root: &Path,
    symbol: &str,
    quotes: &Value,
    underlying: &Value,
) -> Result<Value> {
    let price = number(&underlying[1])
        .filter(|v| *v > 0.)
        .ok_or("新浪接口取不到標的 ETF 現價")?;
    let model = Inversion::new(root, price, "CN_EQUITY", "sina_cn")?;
    let mut as_of = None;
    let mut options = Vec::new();
    for row in quotes.as_object().ok_or("Missing Sina quotes")?.values() {
        if row.as_array().is_none_or(|a| a.len() < 47) {
            continue;
        }
        let (Some(bid), Some(ask), Some(strike), Some(volume), Some(oi)) = (
            number(&row[1]),
            number(&row[3]),
            number(&row[7]),
            number(&row[41]),
            number(&row[5]),
        ) else {
            continue;
        };
        let kind = match row[45].as_str() {
            Some("C") => "call",
            Some("P") => "put",
            _ => continue,
        };
        if as_of.is_none()
            && let Some(ts) = row[32].as_str().filter(|s| s.len() >= 10)
        {
            as_of = Some(instant(ts, Some("Asia/Shanghai"), "source")?);
        }
        let Some(dt) = as_of else { continue };
        let Some(expiry) = row[46]
            .as_str()
            .filter(|s| s.len() == 10)
            .and_then(|s| s.parse().ok())
        else {
            continue;
        };
        let quote = Quote {
            expiry,
            strike,
            kind,
            bid,
            ask,
            volume: volume as i64,
            oi: oi as i64,
        };
        if let Some(opt) = model.option(dt, quote)? {
            options.push(opt)
        }
    }
    if options.is_empty() {
        return Err("轉換後沒有任何可用合約（接口格式可能已變動，請檢查欄位索引）".into());
    }
    let ts = stamp(as_of.ok_or("Missing Sina timestamp")?);
    let mut result = json!({"symbol":symbol,"market":"CN_EQUITY","underlying_price":price,"timestamp":ts,
        "source_metadata":{"provider":"Sina simplified quote","analysis_price":{"value":price,
        "source_field":"underlying_fields[1]","kind":"near_real_time_quote","timestamp":ts,
        "is_fallback":false,"intraday_eligible":true,"label":"新浪 ETF 近即時價"}}});
    result["options"] = Value::Array(options);
    Ok(result)
}
