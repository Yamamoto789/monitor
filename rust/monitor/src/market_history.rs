//! OHLC series for the dashboard. Never overwrite the independent option-chain anchor.
use crate::Query;
use chrono::{DateTime, Duration, SecondsFormat, Utc};
use chrono_tz::Tz;
use monitor_collector::daily::download_public;
use serde_json::{Value, json};
use std::collections::BTreeMap;

type Data = Result<Value, String>;

#[derive(Clone, Copy)]
struct Frame {
    name: &'static str,
    seconds: i64,
    limit: usize,
    lookback: &'static str,
    crypto_lookback: &'static str,
    yahoo_range: &'static str,
    yahoo_interval: &'static str,
    okx_bar: &'static str,
}

impl Frame {
    fn parse(value: &str) -> Result<Self, String> {
        let (name, seconds, limit, lookback, crypto_lookback, yahoo_range, yahoo_interval, okx_bar) =
            match value.to_ascii_lowercase().as_str() {
                "4h" => ("4h", 14400, 140, "約 3 個月", "約 23 日", "3mo", "1h", "4H"),
                "" | "1d" => (
                    "1d",
                    86400,
                    140,
                    "約 6 個月",
                    "約 4.5 個月",
                    "6mo",
                    "1d",
                    "1Dutc",
                ),
                "1w" => (
                    "1w",
                    604800,
                    120,
                    "約 2 年",
                    "約 2.3 年",
                    "2y",
                    "1wk",
                    "1Wutc",
                ),
                _ => return Err("timeframe 必須是 4h、1d 或 1w".into()),
            };
        Ok(Self {
            name,
            seconds,
            limit,
            lookback,
            crypto_lookback,
            yahoo_range,
            yahoo_interval,
            okx_bar,
        })
    }
}

fn hk_code(symbol: &str) -> Option<u32> {
    let digits = symbol
        .strip_prefix("HK.")
        .or_else(|| symbol.strip_suffix(".HK"))
        .unwrap_or(symbol);
    (digits.len() <= 5 && digits.bytes().all(|b| b.is_ascii_digit()))
        .then(|| digits.parse().ok())
        .flatten()
}

fn recommended(symbol: &str) -> &'static str {
    match symbol {
        s if s.ends_with("-DEMO") => "demo",
        "BTC" | "ETH" => "deribit",
        s if s.starts_with("TXO") => "taifex",
        s if s.starts_with("HSI") => "hkex",
        s if hk_code(s).is_some() => "futu",
        s if s.len() == 6 && s.bytes().all(|b| b.is_ascii_digit()) => "sina",
        _ => "cboe",
    }
}

pub fn handle(q: &Query, demo: Option<&Value>) -> Data {
    with_fetch(q, demo, download)
}

fn with_fetch(q: &Query, demo: Option<&Value>, mut fetch: impl FnMut(&str) -> Data) -> Data {
    let arg = |key| q.get(key).map(String::as_str).unwrap_or_default();
    let mut symbol = q
        .get("symbol")
        .map_or("SPX", String::as_str)
        .trim()
        .to_ascii_uppercase();
    if symbol.is_empty() {
        return Err("代碼不可為空".into());
    }
    let suggested = recommended(&symbol);
    let source = arg("source").trim().to_ascii_lowercase();
    let source = if source.is_empty() {
        suggested
    } else {
        &source
    };
    match source {
        "okx" | "deribit" if !matches!(symbol.as_str(), "BTC" | "ETH") => {
            return Err(format!(
                "{} 只支援 BTC/ETH 期權，不能查詢 {symbol}；請改用 {}",
                source.to_ascii_uppercase(),
                suggested.to_ascii_uppercase()
            ));
        }
        "futu" => {
            let code = hk_code(&symbol)
                .ok_or("Futu adapter 目前支援港股個股期權，例如 9988.HK 或 HK.09988")?;
            symbol = format!("{code:04}.HK");
        }
        "cboe" | "marketdata" | "ibkr" if hk_code(&symbol).is_some() => {
            return Err(format!(
                "{symbol} 是港股代碼；港股個股期權請改用 FUTU 資料源"
            ));
        }
        "taifex" | "hkex" | "sina" => {
            monitor_providers::source(q)?;
            return Err(format!(
                "{source} 尚未接入行情 K 線；目前支援 IBKR、Cboe、OKX、Deribit 與 Demo"
            ));
        }
        "demo" | "okx" | "deribit" | "cboe" | "marketdata" | "ibkr" => (),
        _ => return Err(format!("未支援的資料源: {source}")),
    }
    let frame = Frame::parse(arg("timeframe"))?;
    match source {
        "demo" => synthetic(&symbol, frame, demo.ok_or("缺少示範行情")?),
        "okx" => okx(&symbol, frame, fetch),
        "deribit" => {
            let end = Utc::now().timestamp_millis();
            let start = end - (frame.limit as i64 + 2) * frame.seconds * 1000;
            let resolution = if frame.name == "4h" { "60" } else { "1D" };
            let payload = fetch(&format!(
                "https://www.deribit.com/api/v2/public/get_tradingview_chart_data?instrument_name={symbol}-PERPETUAL&start_timestamp={start}&end_timestamp={end}&resolution={resolution}"
            ))?;
            deribit(&symbol, frame, resolution, &payload)
        }
        _ => {
            let root = symbol.trim_start_matches(['_', '^']);
            if root.len() > 64
                || !root.bytes().any(|b| b.is_ascii_alphanumeric())
                || !root
                    .bytes()
                    .all(|b| b.is_ascii_alphanumeric() || b".-_=".contains(&b))
            {
                return Err("無效的行情代碼".into());
            }
            let ticker = match root {
                "SPXW" => "%5ESPX".to_owned(),
                "SPX" | "NDX" | "RUT" | "VIX" | "OEX" => format!("%5E{root}"),
                _ => root.replace('=', "%3D"),
            };
            let payload = fetch(&format!(
                "https://query2.finance.yahoo.com/v8/finance/chart/{ticker}?range={}&interval={}&includePrePost=false&events=div%2Csplits",
                frame.yahoo_range, frame.yahoo_interval
            ))?;
            yahoo(&symbol, frame, &payload)
        }
    }
}

fn download(url: &str) -> Data {
    let bytes = download_public(url, 10)?;
    serde_json::from_slice(&bytes).map_err(|_| "行情走勢上游暫時不可用".into())
}

fn iso(t: DateTime<Utc>) -> String {
    let precision = if t.timestamp_subsec_micros() == 0 {
        SecondsFormat::Secs
    } else {
        SecondsFormat::Micros
    };
    t.to_rfc3339_opts(precision, true)
}

// Formatting rounds the original binary float to the nearest decimal, including halfway cases.
fn rounded(value: f64, digits: usize) -> f64 {
    format!("{value:.digits$}").parse().unwrap_or(value)
}

fn finish(symbol: &str, frame: Frame, mut meta: Value, mut candles: Vec<Value>) -> Data {
    let last = candles
        .last()
        .ok_or("行情走勢資料不可用：沒有完整 OHLC K 線")?;
    meta["updated_at"] = last["timestamp"].clone();
    meta["symbol"] = json!(symbol);
    meta["status"] = json!("available");
    meta["timeframe"] = json!(frame.name);
    meta["interval"] = json!(frame.name);
    candles.drain(..candles.len().saturating_sub(frame.limit));
    meta["candles"] = Value::Array(candles);
    Ok(meta)
}

fn synthetic(symbol: &str, frame: Frame, demo: &Value) -> Data {
    let mut price = demo["underlying_price"]
        .as_f64()
        .filter(|p| *p > 0.)
        .ok_or("無效示範價格")?
        * 0.992;
    let end = demo["timestamp"]
        .as_str()
        .and_then(|s| DateTime::parse_from_rfc3339(s).ok())
        .ok_or("無效示範時間")?
        .with_timezone(&Utc);
    let mut candles = Vec::with_capacity(96);
    for index in 0..96 {
        let instant = end
            .checked_sub_signed(Duration::seconds((95 - index) * frame.seconds))
            .ok_or("無效示範時間")?;
        let i = index as f64;
        let drift = (i * 0.63).sin() * 0.0012 + (i * 0.21).cos() * 0.00055;
        let close = (price * (1. + drift)).max(0.01);
        let spread = price * (0.0007 + (i * 0.37).sin().abs() * 0.0005);
        candles.push(json!({
            "timestamp": iso(instant), "open": rounded(price,4), "high": rounded(price.max(close)+spread,4),
            "low": rounded((price.min(close)-spread).max(0.01),4), "close": rounded(close,4),
            "volume": 1000 + index % 11 * 137,
        }));
        price = close;
    }
    finish(
        symbol,
        frame,
        json!({
            "provider_interval":"synthetic","lookback_label":frame.lookback,
            "timezone":"UTC","currency":"USD","source":"synthetic_demo","source_label":"合成示範 K 線",
            "price_scope":"僅供介面測試，不是市場行情"
        }),
        candles,
    )
}

struct Candle {
    at: DateTime<Utc>,
    open: f64,
    high: f64,
    low: f64,
    close: f64,
    volume: Option<f64>,
    partial: bool,
}

fn number(v: &Value) -> Option<f64> {
    v.as_f64().or_else(|| v.as_str()?.parse().ok())
}

fn millis(v: &Value) -> Option<i64> {
    v.as_i64().or_else(|| v.as_str()?.parse().ok())
}

impl Candle {
    fn new(at: DateTime<Utc>, prices: [&Value; 4], numeric_strings: bool) -> Option<Self> {
        let [open, high, low, close] = prices.map(|v| {
            if numeric_strings {
                number(v)
            } else {
                v.as_f64()
            }
        });
        let (open, high, low, close) = (open?, high?, low?, close?);
        if ![open, high, low, close]
            .iter()
            .all(|v| v.is_finite() && *v > 0.)
            || high < open.max(close)
            || low > open.min(close)
        {
            return None;
        }
        Some(Self {
            at,
            open: rounded(open, 8),
            high: rounded(high, 8),
            low: rounded(low, 8),
            close: rounded(close, 8),
            volume: None,
            partial: false,
        })
    }

    fn value(&self, whole_volume: bool) -> Value {
        let volume = self.volume.map(|v| {
            if whole_volume {
                json!(v as u64)
            } else {
                json!(rounded(v, 8))
            }
        });
        json!({"timestamp":iso(self.at),"open":self.open,"high":self.high,"low":self.low,
            "close":self.close,"volume":volume,"partial":self.partial})
    }

    fn aggregate(group: &[Self], expected: usize) -> Self {
        let first = &group[0];
        let mut row = Self {
            at: first.at,
            open: first.open,
            high: first.high,
            low: first.low,
            close: first.close,
            volume: None,
            partial: group.len() < expected,
        };
        for item in group {
            row.close = item.close;
            row.high = row.high.max(item.high);
            row.low = row.low.min(item.low);
            row.partial |= item.partial;
            if let Some(v) = item.volume {
                *row.volume.get_or_insert(0.) += v;
            }
        }
        row
    }
}

fn series(ticks: &Value, prices: &Value, crypto: bool) -> Vec<Candle> {
    let mut rows: Vec<_> = ticks
        .as_array()
        .into_iter()
        .flatten()
        .enumerate()
        .filter_map(|(i, t)| {
            let at = if crypto {
                DateTime::from_timestamp_millis(millis(t)?)?
            } else {
                DateTime::from_timestamp(t.as_i64()?, 0)?
            };
            let mut row = Candle::new(
                at,
                ["open", "high", "low", "close"].map(|k| &prices[k][i]),
                crypto,
            )?;
            row.volume = prices["volume"][i].as_f64().and_then(|v| {
                if crypto {
                    Some(rounded(v, 8))
                } else {
                    (v >= 0.).then(|| v.trunc())
                }
            });
            Some(row)
        })
        .collect();
    rows.sort_by_key(|row| row.at);
    rows
}

fn yahoo(symbol: &str, frame: Frame, payload: &Value) -> Data {
    let chart = &payload["chart"];
    if !chart["error"].is_null() {
        return Err(format!(
            "行情走勢資料不可用：{}",
            chart["error"]["description"]
                .as_str()
                .unwrap_or("unknown chart error")
        ));
    }
    let result = &chart["result"][0];
    if result.is_null() {
        return Err("行情走勢資料不可用：上游沒有回傳 K 線".into());
    }
    let meta = &result["meta"];
    let timezone = meta["exchangeTimezoneName"]
        .as_str()
        .filter(|s| !s.is_empty())
        .unwrap_or("UTC");
    let mut rows = series(
        &result["timestamp"],
        &result["indicators"]["quote"][0],
        false,
    );
    if frame.name == "1d"
        && let (Some(last), Some(current), Some(end)) = (
            rows.last_mut(),
            meta["regularMarketTime"].as_f64(),
            meta["currentTradingPeriod"]["regular"]["end"].as_f64(),
        )
    {
        let start = meta["currentTradingPeriod"]["regular"]["start"].as_f64();
        last.partial = start.is_none_or(|open| current >= open) && current < end;
    }
    let candles = if frame.name == "4h" {
        let tz = timezone.parse::<Tz>().unwrap_or(chrono_tz::UTC);
        let date = |row: &Candle| row.at.with_timezone(&tz).date_naive();
        rows.chunk_by(|a, b| date(a) == date(b))
            .flat_map(|session| session.chunks(4))
            .map(|group| Candle::aggregate(group, 4).value(true))
            .collect()
    } else {
        rows.iter().map(|row| row.value(true)).collect()
    };
    finish(
        symbol,
        frame,
        json!({
            "provider_interval":frame.yahoo_interval,"lookback_label":frame.lookback,
            "timezone":timezone,"currency":meta["currency"],"source":"yahoo_chart",
            "source_label":"Yahoo Finance 公開圖表資料（非官方保證介面）","price_scope":"正常交易時段；與期權分析價格分開"
        }),
        candles,
    )
}

fn okx(symbol: &str, frame: Frame, mut fetch: impl FnMut(&str) -> Data) -> Data {
    let mut by_time = BTreeMap::new();
    let mut after = None;
    let mut remaining = frame.limit;
    while remaining > 0 {
        let limit = remaining.min(100);
        let mut url = format!(
            "https://www.okx.com/api/v5/market/history-index-candles?instId={symbol}-USD&bar={}&limit={limit}",
            frame.okx_bar
        );
        if let Some(cursor) = after {
            url.push_str(&format!("&after={cursor}"));
        }
        let payload = fetch(&url)?;
        if let Some(code) = payload.get("code")
            && code != "0"
            && code != 0
        {
            let message = payload["msg"]
                .as_str()
                .filter(|s| !s.is_empty())
                .unwrap_or_else(|| code.as_str().unwrap_or("上游錯誤"));
            return Err(format!("OKX 行情走勢資料不可用：{message}"));
        }
        let Some(page) = payload["data"].as_array() else {
            break;
        };
        for item in page {
            let Some(items) = item.as_array().filter(|a| a.len() >= 6) else {
                continue;
            };
            let Some(at) = millis(&items[0]).and_then(DateTime::from_timestamp_millis) else {
                continue;
            };
            if let Some(mut row) =
                Candle::new(at, [&items[1], &items[2], &items[3], &items[4]], true)
            {
                row.partial = items[5] == "0" || items[5] == 0;
                by_time.insert(at, row.value(false));
            }
        }
        let Some(cursor) = page.last().and_then(|last| millis(&last[0])) else {
            break;
        };
        if page.len() < limit || after == Some(cursor) {
            break;
        }
        after = Some(cursor);
        remaining = remaining.saturating_sub(page.len());
    }
    if by_time.is_empty() {
        return Err("OKX 行情走勢資料不可用：沒有完整指數 OHLC K 線".into());
    }
    finish(
        symbol,
        frame,
        json!({
            "provider_interval":frame.okx_bar,"lookback_label":frame.crypto_lookback,
            "timezone":"UTC","currency":"USD","source":"okx_index_candles",
            "source_label":format!("OKX {symbol}-USD 官方指數 K 線"),"price_scope":"OKX 指數價；與期權分析價格同源但獨立載入"
        }),
        by_time.into_values().collect(),
    )
}

fn deribit(symbol: &str, frame: Frame, resolution: &str, payload: &Value) -> Data {
    if !payload["error"].is_null() {
        let error = &payload["error"];
        let message = error["message"]
            .as_str()
            .map(str::to_owned)
            .unwrap_or_else(|| error["code"].to_string());
        return Err(format!("Deribit 行情走勢資料不可用：{message}"));
    }
    let result = &payload["result"];
    if !result["status"].is_null() && result["status"] != "ok" {
        return Err("Deribit 行情走勢資料不可用：上游沒有回傳 K 線".into());
    }
    let rows = series(&result["ticks"], result, true);
    if rows.is_empty() {
        return Err("Deribit 行情走勢資料不可用：沒有完整 OHLC K 線".into());
    }
    let candles = if frame.name == "1d" {
        rows.iter().map(|row| row.value(false)).collect()
    } else {
        // Unix epoch is Thursday. Shift the week boundary to Monday at 00:00 UTC.
        let (shift, expected) = if frame.name == "1w" {
            (3 * 86400, 7)
        } else {
            (0, 4)
        };
        let bucket = |row: &Candle| (row.at.timestamp() + shift).div_euclid(frame.seconds);
        rows.chunk_by(|a, b| bucket(a) == bucket(b))
            .map(|group| Candle::aggregate(group, expected).value(false))
            .collect()
    };
    finish(
        symbol,
        frame,
        json!({
            "provider_interval":resolution,"lookback_label":frame.crypto_lookback,
            "timezone":"UTC","currency":"USD","source":"deribit_tradingview",
            "source_label":format!("Deribit {symbol}-PERPETUAL 官方成交 K 線"),"price_scope":"永續合約成交價；可能與 Deribit 指數存在小幅基差"
        }),
        candles,
    )
}

#[cfg(test)]
mod tests {
    use super::*;

    fn query(symbol: &str, source: &str, frame: &str) -> Query {
        Query::from([
            ("symbol".into(), symbol.into()),
            ("source".into(), source.into()),
            ("timeframe".into(), frame.into()),
        ])
    }

    #[test]
    fn rejects_bad_inputs_before_download() {
        for q in [
            query("SPX", "okx", "1d"),
            query("ETH", "okx", "1mo"),
            query("SPX", "futu", "1d"),
            query("HK.09988", "ibkr", "1d"),
            query("../BTC?query", "cboe", "1d"),
            query("A", "unknown", "1d"),
        ] {
            assert!(with_fetch(&q, None, |_| panic!("unexpected download")).is_err());
        }
        assert!(
            handle(&query("HSI", "", "1d"), None)
                .unwrap_err()
                .contains("尚未接入")
        );
    }

    #[test]
    fn demo_matches_fixture_and_preserves_anchor() {
        let anchor = json!({"underlying_price":6000.,"timestamp":"2026-02-25T21:00:00.123Z"});
        let v = handle(&query("spx-demo", "", "4H"), Some(&anchor)).unwrap();
        assert_eq!(v["source"], "synthetic_demo");
        assert_eq!(v["updated_at"], "2026-02-25T21:00:00.123000Z");
        assert_eq!(v["candles"].as_array().unwrap().len(), 96);
        assert_eq!(
            v["candles"][0],
            json!({"timestamp":"2026-02-10T01:00:00.123000Z","open":5952.0,
            "high":5959.44,"low":5947.8336,"close":5955.2736,"volume":1000})
        );
        assert_eq!(v["candles"][95]["close"], 5989.2941);
    }

    #[test]
    fn yahoo_uses_exchange_dates_and_marks_incomplete_days() {
        let payload = json!({"chart":{"result":[{
            "meta":{"exchangeTimezoneName":"America/New_York","regularMarketTime":15000,
                "currentTradingPeriod":{"regular":{"end":20000}}},
            "timestamp":[0,3600,7200,10800,14400,18000,21600],
            "indicators":{"quote":[{"open":[2,2,2,2,2,2,2],"high":[3,3,3,3,4,4,1],
                "low":[1,1,1,1,1,1,1],"close":[2,2,2,3,2,2,2],"volume":[1,2,null,4,5]}]}
        }]}});
        let v = with_fetch(&query("spxw", "ibkr", "4h"), None, |url| {
            assert!(url.contains("/%5ESPX?range=3mo&interval=1h&includePrePost=false"));
            Ok(payload.clone())
        })
        .unwrap();
        let bars = &v["candles"];
        assert_eq!(bars.as_array().unwrap().len(), 3);
        assert_eq!(bars[0]["volume"], 7);
        assert_eq!(bars[0]["partial"], false);
        assert_eq!(bars[1]["partial"], true);
        assert_eq!(bars[2]["timestamp"], "1970-01-01T05:00:00Z");
        let v = with_fetch(&query("HK.09988", "", "1d"), None, |url| {
            assert!(url.contains("/9988.HK?range=6mo&interval=1d"));
            Ok(payload.clone())
        })
        .unwrap();
        assert_eq!(v["symbol"], "9988.HK");
        assert_eq!(v["candles"][5]["partial"], true);
        let mut preopen = payload;
        preopen["chart"]["result"][0]["meta"]["currentTradingPeriod"]["regular"] =
            json!({"start":90000,"end":110000});
        let v = yahoo("TEST", Frame::parse("1d").unwrap(), &preopen).unwrap();
        assert_eq!(v["candles"][5]["partial"], false);
    }

    #[test]
    fn okx_cursor_deduplicates_and_discards_invalid_candles() {
        let mut requests = 0;
        let v = with_fetch(&query("BTC", "okx", "1w"), None, |url| {
            requests += 1;
            if requests == 1 {
                assert!(url.ends_with("instId=BTC-USD&bar=1Wutc&limit=100"));
                let page: Vec<_> = (1..=100)
                    .rev()
                    .map(|i| json!([(i * 1000).to_string(), "2", "3", "1", "2", "1"]))
                    .collect();
                Ok(json!({"code":"0","data":page}))
            } else {
                assert!(url.ends_with("limit=20&after=1000"));
                Ok(json!({"data":[["1000",2,3,1,3,"0"],["bad",2,3,1,3,"0"],["0",0,0,0,0,"1"]]}))
            }
        })
        .unwrap();
        assert_eq!(requests, 2);
        assert_eq!(v["candles"].as_array().unwrap().len(), 100);
        assert_eq!(v["candles"][0]["partial"], true);
        assert_eq!(v["candles"][0]["close"], 3.);
    }

    #[test]
    fn deribit_uses_monday_in_utc_and_keeps_partial_weeks() {
        let v=with_fetch(&query("eth","","1w"),None,|url|{
            assert!(url.contains("instrument_name=ETH-PERPETUAL&start_timestamp="));
            assert!(url.ends_with("resolution=1D"));
            Ok(json!({"result":{"status":"ok","ticks":(3..=10).map(|i|i*86400000).collect::<Vec<_>>(),
                "open":vec![2;8],"high":vec![3;8],"low":vec![1;8],"close":vec![2;8],"volume":vec![0.1;8]}}))
        }).unwrap();
        let bars = &v["candles"];
        assert_eq!(bars.as_array().unwrap().len(), 2);
        assert_eq!(bars[0]["partial"], true);
        assert_eq!(bars[1]["timestamp"], "1970-01-05T00:00:00Z");
        assert_eq!(bars[1]["partial"], false);
        assert_eq!(bars[1]["volume"], 0.7);
    }
}
