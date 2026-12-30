//! Daily bars for the mechanical-flow model. Each history uses one source and only completed sessions.
use chrono::{DateTime, Duration, NaiveDate, Utc};
use serde_json::{Value, json};
use std::process::Command;
use std::{
    collections::BTreeMap,
    sync::atomic::{AtomicUsize, Ordering},
    thread,
};

const MAX_WORKERS: usize = 6;
const ETFS: &[&str] = &[
    "SPY", "SPHB", "SPLV", "SOXX", "QQQ", "IWM", "XLK", "XLC", "XLY", "XLF", "XLV", "XLP", "XLE",
    "XLI", "XLU", "XLRE", "XLB",
];
type Rows = BTreeMap<NaiveDate, Value>;
type Download = Result<Vec<u8>, String>;
type History = Result<Rows, String>;

// Anonymous chart and daily-price requests. Fixed HTTPS endpoints, no curlrc, redirects or body in errors.
pub fn download_public(url: &str, timeout: u8) -> Result<Vec<u8>, String> {
    let unavailable = "行情走勢上游暫時不可用";
    let allowed = [
        "https://query2.finance.yahoo.com/v8/finance/chart/",
        "https://api.nasdaq.com/api/quote/",
        "https://fred.stlouisfed.org/graph/fredgraph.csv?",
        "https://www.okx.com/api/v5/market/history-candles?",
        "https://www.okx.com/api/v5/market/books-full?",
        "https://www.deribit.com/api/v2/public/get_order_book?",
        "https://www.okx.com/api/v5/market/history-index-candles?",
        "https://www.deribit.com/api/v2/public/get_tradingview_chart_data?",
    ];
    if !allowed.iter().any(|prefix| url.starts_with(prefix)) || !(1..=20).contains(&timeout) {
        return Err("Invalid market data request".into());
    }
    let mut cmd = Command::new("curl");
    cmd.args([
        "-q",
        "-fsS",
        "--globoff",
        "--proto",
        "=https",
        "--max-time",
        &timeout.to_string(),
        "--max-filesize",
        "2000000",
    ]);
    if url.starts_with("https://fred.stlouisfed.org/") {
        cmd.args(["-A", "options-intelligence-mechanical-flow/1.0"]);
    } else {
        cmd.args(["-A", "Mozilla/5.0", "-H", "Accept: application/json"]);
    }
    crate::provider::transfer(cmd.args(["--url", url]), None, 2_000_000)
        .map_err(|_| unavailable.to_string())
}

pub fn histories(symbols: Vec<String>, cutoff: NaiveDate) -> (Value, Vec<String>) {
    collect(symbols, cutoff, download_public)
}

fn collect(
    symbols: Vec<String>,
    cutoff: NaiveDate,
    fetch: impl Fn(&str, u8) -> Download + Sync,
) -> (Value, Vec<String>) {
    let mut histories = json!({});
    let mut warnings = Vec::new();
    let next = AtomicUsize::new(0);
    thread::scope(|scope| {
        let workers: Vec<_> = (0..symbols.len().min(MAX_WORKERS))
            .map(|_| {
                scope.spawn(|| {
                    let mut results = Vec::new();
                    while let Some(symbol) = symbols.get(next.fetch_add(1, Ordering::Relaxed)) {
                        results.push((symbol, load(symbol, cutoff, &fetch)));
                    }
                    results
                })
            })
            .collect();
        for worker in workers {
            let Ok(results) = worker.join() else {
                warnings.push("Daily history worker interrupted".to_owned());
                continue;
            };
            for (symbol, result) in results {
                match result {
                    Ok(bars) => histories[symbol] = Value::Array(bars.into_values().collect()),
                    Err(e) => warnings.push(format!("{symbol}: {e}")),
                }
            }
        }
    });
    warnings.sort();
    (histories, warnings)
}

fn load(symbol: &str, cutoff: NaiveDate, fetch: &impl Fn(&str, u8) -> Download) -> History {
    let key = symbol.to_ascii_uppercase();
    if key.len() > 32
        || !key.bytes().any(|b| b.is_ascii_alphanumeric())
        || !key
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || b".-^".contains(&b))
    {
        return Err("Invalid daily symbol".into());
    }
    let mut rows = match key.as_str() {
        "SPX" | "^SPX" => index("SPX", "SP500", "^GSPC", cutoff, fetch),
        "VIX" | "^VIX" => index("VIX", "VIXCLS", "^VIX", cutoff, fetch),
        ticker => security(ticker, fetch),
    }?;
    rows.retain(|d, _| *d <= cutoff);
    if rows.is_empty() {
        return Err(format!("{symbol} has no completed daily bars"));
    }
    Ok(rows)
}

fn index(
    symbol: &str,
    series: &str,
    ticker: &str,
    cutoff: NaiveDate,
    fetch: &impl Fn(&str, u8) -> Download,
) -> History {
    let url = format!("https://fred.stlouisfed.org/graph/fredgraph.csv?id={series}");
    let primary = fetch(&url, 20).and_then(|bytes| fred(&bytes, series, symbol));
    if primary
        .as_ref()
        .is_ok_and(|rows| rows.contains_key(&cutoff))
    {
        return primary;
    }
    let source = format!("Yahoo {ticker} (FRED {series} fallback)");
    match (primary, yahoo(ticker, symbol, &source, 8, fetch)) {
        (Err(f), Err(y)) => Err(format!("{symbol} unavailable: FRED={f}; Yahoo={y}")),
        (Ok(rows), Err(_)) | (Err(_), Ok(rows)) => Ok(rows),
        (Ok(primary), Ok(backup)) => {
            let latest = |rows: &Rows| rows.range(..=cutoff).next_back().map(|(d, _)| *d);
            if latest(&primary) >= latest(&backup) {
                Ok(primary)
            } else {
                Ok(backup)
            }
        }
    }
}

fn security(symbol: &str, fetch: &impl Fn(&str, u8) -> Download) -> History {
    let (ticker, source) = match symbol {
        "BRK.A" => ("BRK-A", "Yahoo BRK-A public daily chart"),
        "BRK.B" => ("BRK-B", "Yahoo BRK-B public daily chart"),
        _ => (symbol, "Yahoo public daily chart"),
    };
    yahoo(ticker,symbol,source,5,fetch).or_else(|yahoo_error|{
        let asset=if ETFS.contains(&symbol){"etf"}else{"stocks"};
        let start=Utc::now().date_naive()-Duration::days(800);
        let url=format!("https://api.nasdaq.com/api/quote/{}/historical?assetclass={asset}&fromdate={start}&limit=5000",symbol.replace('^',"%5E"));
        fetch(&url,5).and_then(|bytes|nasdaq(&bytes,symbol))
            .map_err(|e|format!("Both Yahoo and Nasdaq daily history failed for {symbol}: Yahoo={yahoo_error}; Nasdaq={e}"))
    })
}

fn decimal(text: &str) -> Option<f64> {
    text.replace(['$', ','], "")
        .trim()
        .parse::<f64>()
        .ok()
        .filter(|v| v.is_finite())
}

fn number(value: &Value) -> Option<f64> {
    value.as_f64().or_else(|| decimal(value.as_str()?))
}

fn bar(symbol: &str, source: &str, date: NaiveDate, close: f64, fields: [Option<f64>; 4]) -> Value {
    let [open, high, low, volume] = fields;
    let price = |field: Option<f64>| field.filter(|v| *v != 0.).unwrap_or(close);
    json!({"date":date.to_string(),"open":price(open),"high":price(high),"low":price(low),"close":close,
        "volume":volume.filter(|v|*v!=0.).map_or(json!(0),|v|json!(v)),"symbol":symbol,"source":source})
}

fn yahoo(
    ticker: &str,
    symbol: &str,
    source: &str,
    timeout: u8,
    fetch: &impl Fn(&str, u8) -> Download,
) -> History {
    let url = format!(
        "https://query2.finance.yahoo.com/v8/finance/chart/{}?range=3y&interval=1d&includePrePost=false&events=div%2Csplits",
        ticker.replace('^', "%5E")
    );
    let bytes = fetch(&url, timeout)?;
    let payload: Value = serde_json::from_slice(&bytes).map_err(|_| "Invalid Yahoo chart")?;
    let chart = &payload["chart"];
    if !chart["error"].is_null() {
        return Err("Yahoo chart error".into());
    }
    let result = &chart["result"][0];
    if let Some(returned) = result["meta"]["symbol"].as_str()
        && !returned.is_empty()
        && !returned.eq_ignore_ascii_case(ticker)
    {
        return Err(format!("Yahoo returned a different ticker for {ticker}"));
    }
    let quotes = &result["indicators"]["quote"][0];
    let mut rows = Rows::new();
    for (i, timestamp) in result["timestamp"]
        .as_array()
        .into_iter()
        .flatten()
        .enumerate()
    {
        let Some(instant) = timestamp
            .as_i64()
            .and_then(|ts| DateTime::from_timestamp(ts, 0))
        else {
            continue;
        };
        let Some(close) = number(&quotes["close"][i]).filter(|v| *v > 0.) else {
            continue;
        };
        let fields = ["open", "high", "low", "volume"].map(|name| quotes[name].get(i));
        if fields.iter().any(|v| v.is_none()) {
            continue;
        }
        let day = instant.date_naive();
        rows.insert(
            day,
            bar(
                symbol,
                source,
                day,
                close,
                fields.map(|v| v.and_then(number)),
            ),
        );
    }
    if rows.is_empty() {
        return Err(format!("Yahoo did not return usable history for {ticker}"));
    }
    Ok(rows)
}

fn nasdaq(bytes: &[u8], symbol: &str) -> History {
    let payload: Value = serde_json::from_slice(bytes).map_err(|_| "Invalid Nasdaq history")?;
    let mut rows = Vec::new();
    for item in payload["data"]["tradesTable"]["rows"]
        .as_array()
        .into_iter()
        .flatten()
    {
        let Some(close) = number(&item["close"]).filter(|v| *v > 0.) else {
            continue;
        };
        let date = NaiveDate::parse_from_str(item["date"].as_str().unwrap_or_default(), "%m/%d/%Y")
            .map_err(|_| "Invalid Nasdaq date")?;
        let fields = ["open", "high", "low", "volume"].map(|name| number(&item[name]));
        rows.push((
            date,
            bar(
                symbol,
                "Nasdaq public historical endpoint",
                date,
                close,
                fields,
            ),
        ));
    }
    if rows.is_empty() {
        return Err(format!("Nasdaq did not return usable history for {symbol}"));
    }
    rows.sort_by_key(|(date, _)| *date);
    Ok(rows.drain(rows.len().saturating_sub(800)..).collect())
}

fn fred(bytes: &[u8], series: &str, symbol: &str) -> History {
    let mut reader = csv::Reader::from_reader(bytes);
    let header = reader.headers().map_err(|_| "Invalid FRED series")?;
    let column = |name: &str| {
        header
            .iter()
            .position(|v| v == name)
            .ok_or("Missing FRED column")
    };
    let date = column("observation_date")?;
    let field = column(series)?;
    let source = format!("FRED {series} public daily series");
    let mut rows = Rows::new();
    for item in reader.records() {
        let row = item.map_err(|_| "Invalid FRED record")?;
        let Some(close) = row.get(field).and_then(decimal).filter(|v| *v > 0.) else {
            continue;
        };
        let day = row[date].parse().map_err(|_| "Invalid FRED date")?;
        rows.insert(day, bar(symbol, &source, day, close, [None; 4]));
    }
    if rows.is_empty() {
        return Err(format!("FRED did not return usable history for {series}"));
    }
    Ok(rows)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn day(n: u32) -> NaiveDate {
        NaiveDate::from_ymd_opt(1970, 1, n).unwrap()
    }
    fn chart(ticker: &str) -> Download {
        Ok(json!({"chart":{"result":[{"meta":{"symbol":ticker},
            "timestamp":[0,86400,86400,172800,259200],
            "indicators":{"quote":[{"close":[10,11,12,13,14],"low":[8,9,null,9],
                "open":[9,10,0,6],"high":[10,11,13,15],"volume":[1,2,3,4]}]}}]}})
        .to_string()
        .into_bytes())
    }

    #[test]
    fn index_prefers_latest_completed_provider_without_merging() {
        let latest=load("^VIX",day(2),&|url,timeout|{
            assert!(url.ends_with("id=VIXCLS"));
            assert_eq!(timeout,20);
            Ok(b"\xef\xbb\xbfobservation_date,VIXCLS\n1970-01-01,inf\n1970-01-02,20\n1970-01-03,22\n".to_vec())
        }).unwrap();
        assert_eq!(latest.len(), 1);
        assert_eq!(latest[&day(2)]["source"], "FRED VIXCLS public daily series");
        let stale = load("VIX", day(5), &|url, _| {
            if url.contains("fredgraph") {
                Ok(b"observation_date,VIXCLS\n1970-01-04,19\n".to_vec())
            } else {
                chart("^VIX")
            }
        })
        .unwrap();
        assert_eq!(stale.len(), 1);
        assert_eq!(stale[&day(4)]["close"], 19.);
        let newer = load("SPX", day(2), &|url, timeout| {
            if url.contains("fredgraph") {
                Ok(b"observation_date,SP500\n1970-01-01,999\n1970-01-03,123\n".to_vec())
            } else {
                assert!(url.contains("/%5EGSPC?range=3y&interval=1d"));
                assert_eq!(timeout, 8);
                chart("^GSPC")
            }
        })
        .unwrap();
        assert_eq!(newer.len(), 2);
        assert_eq!(newer[&day(1)]["close"], 10.);
        assert_eq!(
            newer[&day(2)],
            json!({"date":"1970-01-02","open":12.,"high":13.,"low":12.,
            "close":12.,"volume":3.,"symbol":"SPX","source":"Yahoo ^GSPC (FRED SP500 fallback)"})
        );
    }

    #[test]
    fn exchange_alias_and_yahoo_missing_columns() {
        let rows = load("brk.b", day(4), &|url, t| {
            assert_eq!(t, 5);
            assert!(url.contains("/BRK-B?"));
            chart("BRK-B")
        })
        .unwrap();
        assert_eq!(rows.len(), 3);
        assert_eq!(rows[&day(3)]["symbol"], "BRK.B");
        assert_eq!(rows[&day(3)]["source"], "Yahoo BRK-B public daily chart");
        assert!(load("SPY", NaiveDate::MIN, &|_, _| chart("SPY")).is_err());
    }

    #[test]
    fn mismatched_yahoo_ticker_falls_back_to_nasdaq() {
        let rows=load("SPY",day(2),&|url,t|{
            assert_eq!(t,5);
            if url.contains("yahoo") {return chart("QQQ")}
            assert!(url.contains("/SPY/historical?assetclass=etf&fromdate="));
            Ok(json!({"data":{"tradesTable":{"rows":[{"date":"01/02/1970","close":"$1,002.50",
                "volume":"1,234","open":"N/A","high":"$1,003.25"},{"date":"01/01/1970","close":"NaN"}]}}})
                .to_string().into_bytes())
        }).unwrap();
        assert_eq!(rows.len(), 1);
        assert_eq!(
            rows[&day(2)],
            json!({"date":"1970-01-02","open":1002.50,"high":1003.25,"low":1002.50,
            "close":1002.50,"volume":1234.,"symbol":"SPY","source":"Nasdaq public historical endpoint"})
        );
    }

    #[test]
    fn bounded_pool_isolates_failures() {
        let active = AtomicUsize::new(0);
        let peak = AtomicUsize::new(0);
        let mut tickers: Vec<_> = (0..25).map(|i| format!("S{i}")).collect();
        tickers.extend(["AAPL".into(), "../".into()]);
        let (histories, warnings) = collect(tickers, day(2), |url, _| {
            if url.contains("AAPL") {
                return Err("offline".into());
            }
            let symbol = url
                .split_once("/chart/")
                .unwrap()
                .1
                .split_once('?')
                .unwrap()
                .0;
            peak.fetch_max(
                active.fetch_add(1, Ordering::Relaxed) + 1,
                Ordering::Relaxed,
            );
            thread::sleep(std::time::Duration::from_millis(1));
            active.fetch_sub(1, Ordering::Relaxed);
            chart(symbol)
        });
        assert!((1..=6).contains(&peak.load(Ordering::Relaxed)));
        assert_eq!(histories.as_object().unwrap().len(), 25);
        assert_eq!(warnings.len(), 2);
        assert!(warnings[0].starts_with("../: Invalid"));
        assert!(warnings[1].starts_with("AAPL: Both Yahoo and Nasdaq"));
    }
}
