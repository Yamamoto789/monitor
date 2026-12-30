use super::*;
use chrono::{Datelike, NaiveDate, NaiveTime, TimeZone, Weekday};
use chrono_tz::Asia::Taipei;

pub(crate) fn fetch(root: &Path, symbol: &str, http: &impl transport::Transport) -> Result<Value> {
    let body = json!({"MarketType":"0","SymbolType":"O","KindID":"1","CID":symbol,"ExpireMonth":"",
        "RowSize":"9999","PageNo":"1","SortColumn":"","AscDesc":"A"});
    let raw = http.json(
        "https://mis.taifex.com.tw/futures/api/getQuoteList",
        Some(&body),
    )?;
    if raw["RtCode"] != "0" {
        return Err("TAIFEX MIS 回傳異常".into());
    }
    convert(root, &raw)
}

fn contract(row: &Value, as_of: i32) -> Option<Quote<'static>> {
    let tail = row["SymbolID"].as_str()?.get(3..)?.strip_suffix("-O")?;
    if !tail.is_ascii() || tail.len() < 3 {
        return None;
    }
    let (strike, code) = tail.split_at(tail.len() - 2);
    let month = code.as_bytes()[0];
    if !digits(strike) || !(b'A'..=b'X').contains(&month) || !digits(&code[1..]) {
        return None;
    }
    let label = row["DispEName"].as_str()?;
    let expiry = if let Some((_, rest)) = label.split_once('(') {
        NaiveDate::parse_from_str(rest.split_once(')')?.0, "%Y/%m/%d").ok()?
    } else {
        if label.len() != 6
            || !label
                .bytes()
                .all(|b| b.is_ascii_uppercase() || b.is_ascii_digit())
            || !digits(&label[3..])
        {
            return None;
        }
        let mut year = as_of - as_of % 10 + i32::from(code.as_bytes()[1] - b'0');
        if year < as_of - 1 {
            year += 10
        }
        NaiveDate::from_weekday_of_month_opt(
            year,
            u32::from((month - b'A') % 12) + 1,
            Weekday::Wed,
            3,
        )?
    };
    let quote = |key: &str, alternate: &str| {
        number(&row[key])
            .filter(|v| *v != 0.)
            .or_else(|| number(&row[alternate]))
            .unwrap_or(0.)
    };
    Some(Quote {
        expiry,
        strike: strike.parse().ok()?,
        kind: if month <= b'L' { "call" } else { "put" },
        bid: quote("CBidPrice1", "CBestBidPrice"),
        ask: quote("CAskPrice1", "CBestAskPrice"),
        volume: number(&row["CTotalVolume"]).unwrap_or(0.) as i64,
        oi: number(&row["OpenInterest"]).unwrap_or(0.) as i64,
    })
}

pub(crate) fn convert(root: &Path, raw: &Value) -> Result<Value> {
    let rows = raw["RtData"]["QuoteList"]
        .as_array()
        .ok_or("Missing QuoteList")?;
    let contracts: Vec<_> = rows
        .iter()
        .filter(|v| v["SymbolID"].as_str().is_some_and(|s| s.ends_with("-O")))
        .collect();
    let first = contracts
        .first()
        .ok_or("TAIFEX MIS 回應中沒有任何期權合約列")?;
    let summary = rows
        .iter()
        .find(|v| v["SymbolID"].as_str().is_some_and(|s| s.ends_with("-Q")))
        .unwrap_or(&Value::Null);
    let date = summary["CDate"]
        .as_str()
        .filter(|s| !s.is_empty())
        .or_else(|| contracts.iter().filter_map(|v| v["CDate"].as_str()).max())
        .unwrap_or("");
    let day = NaiveDate::parse_from_str(date, "%Y%m%d")
        .map_err(|_| "TAIFEX MIS 回應缺少可用的日期欄位 CDate")?;
    let time = summary["CTime"]
        .as_str()
        .filter(|s| s.len() == 6)
        .unwrap_or("134500");
    let as_of = Taipei
        .from_local_datetime(
            &day.and_time(NaiveTime::parse_from_str(time, "%H%M%S").map_err(|_| "Invalid CTime")?),
        )
        .single()
        .ok_or("Invalid TAIFEX time")?
        .to_utc();
    let price = number(&summary["CLastPrice"])
        .filter(|v| *v > 0.)
        .ok_or("MIS CLastPrice 不可用；CRefPrice 是參考／前結算價，不會冒充當前分析價格")?;
    let symbol = summary["DispEName"]
        .as_str()
        .filter(|s| !s.is_empty())
        .or_else(|| first["SymbolID"].as_str()?.get(..3))
        .ok_or("Invalid TAIFEX symbol")?;
    let model = Inversion::new(root, price, "TW_EQUITY", "taifex")?;
    let mut options = Vec::new();
    for row in contracts {
        if let Some(q) = contract(row, day.year())
            && let Some(opt) = model.option(as_of, q)?
        {
            options.push(opt)
        }
    }
    let ts = stamp(as_of);
    let mut result = json!({"symbol":symbol,"market":"TW_EQUITY","underlying_price":price,"timestamp":ts,
        "source_metadata":{"provider":"TAIFEX MIS","analysis_price":{"value":price,"source_field":"summary.CLastPrice",
        "kind":"last_trade_or_close_snapshot","timestamp":ts,"is_fallback":false,"intraday_eligible":true,
        "label":"TAIFEX 最近成交／收盤快照"},"reference_price":number(&summary["CRefPrice"]).unwrap_or(0.),
        "reference_price_role":"context_only"}});
    result["options"] = Value::Array(options);
    Ok(result)
}
