//! Optional context for a normalized options chain. No history or hedge quote
//! may replace the independently validated underlying price.
use crate::{Query, market_history};
use chrono::{DateTime, Utc};
use chrono_tz::Tz;
use monitor_analytics::{
    calendar::{Calendar, Stamp, isoformat, source_zone, stamp, utc_z},
    py::{first, mean, positive, round, rows, text, truthy},
};
use monitor_collector::daily::download_public;
use serde_json::{Value as V, json};
use std::{collections::BTreeMap, fs, path::Path};
type Data = Result<V, String>;

fn iso(t: Stamp) -> String {
    isoformat(t).replace("+00:00", "Z")
}
fn numeric(x: &V) -> Option<f64> {
    x.as_f64()
        .or_else(|| x.as_str()?.parse().ok())
        .filter(|x| x.is_finite())
}
fn millis(t: &V) -> Option<String> {
    Some(utc_z(DateTime::from_timestamp_millis(numeric(t)? as i64)?))
}

struct Session {
    at: Stamp,
    calendar: Calendar,
    closed: bool,
    crypto: bool,
    window: usize,
}
impl Session {
    fn new(root: &Path, chain: &V) -> Result<Self, String> {
        let market = text(&chain["market"], "US_EQUITY");
        let crypto = market == "CRYPTO";
        let zone = source_zone(chain, &chain["context"]["source_metadata"]);
        let at = stamp(
            text(&chain["timestamp"], ""),
            Some(zone.as_deref().unwrap_or("UTC")),
        )?;
        let calendar = Calendar::load(root, market)?;
        let closed = !crypto && calendar.session_status(at.to_utc())?["state"] == "closed";
        Ok(Self {
            at,
            calendar,
            closed,
            crypto,
            window: if crypto { 30 } else { 20 },
        })
    }
    fn metadata(&self, len: usize) -> V {
        json!({"status":if len>=3{"available"}else{"insufficient_history"},"observations":len,"return_count":len.saturating_sub(1),
            "target_return_window":self.window,"periods_per_year":if self.crypto{365}else{252},"analysis_price_isolated":true})
    }
}

// One pass over a shared daily history computes the two distinct windows.
// A bar may have a usable close but no traded volume, or vice versa.
struct Daily {
    closes: Vec<f64>,
    rv: V,
    adv: V,
}
fn daily(history: &V, session: &Session) -> Result<Daily, String> {
    if history["interval"] != "1d" {
        return Err("Expected daily market history".into());
    }
    let zone = text(&history["timezone"], "UTC");
    let tz = zone.parse::<Tz>().unwrap_or(chrono_tz::UTC);
    let today = session.at.with_timezone(&tz).date_naive();
    let mut closes = vec![];
    let mut volume = vec![];
    let (mut partial, mut partial_price, mut current) = (0, 0, 0);
    for row in rows(&history["candles"]) {
        let close = positive(&row["close"]);
        if row["partial"] == true {
            partial += 1;
            partial_price += usize::from(close.is_some());
            continue;
        }
        let Ok(t) = stamp(text(&row["timestamp"], ""), Some("UTC")) else {
            continue;
        };
        let date = t.with_timezone(&tz).date_naive();
        if t > session.at || date > today || date == today && !session.closed {
            current += usize::from(close.is_some());
            continue;
        }
        if let Some(p) = close {
            closes.push((t, p));
        }
        if let Some(x) = positive(&row["quote_volume"]) {
            volume.push((t, x, "reported_quote_volume"));
        } else if let (Some(p), Some(q)) = (close, positive(&row["volume"]))
            && (p * q).is_finite()
        {
            volume.push((t, p * q, "close_times_volume_proxy"));
        }
    }
    closes.sort_by_key(|v| v.0);
    volume.sort_by_key(|v| v.0);
    let closes = &closes[closes.len().saturating_sub(session.window + 1)..];
    let volume = &volume[volume.len().saturating_sub(20)..];
    let label = first(&[&history["source_label"], &history["source"]]);
    let mut rv = session.metadata(closes.len());
    let info = json!({"source":history["source"],"source_label":label,"interval":"1d","timezone":zone,
        "annualization":if session.crypto{"sqrt(365)"}else{"sqrt(252)"},"as_of":closes.last().map(|v|iso(v.0)),
        "analysis_timestamp":iso(session.at),"excluded_partial_bars":partial_price,"excluded_current_date_bars":current});
    rv.as_object_mut()
        .unwrap()
        .extend(info.as_object().unwrap().clone());
    let mut adv = json!({"status":"insufficient_history","average_daily_dollar_volume_20d":null,"window_sessions":20,
        "observations":volume.len(),"excluded_partial_bars":partial,"source":history["source"],"source_label":label});
    if volume.len() == 20 {
        let uniform = volume.iter().all(|v| v.2 == volume[0].2);
        adv["status"] = json!("available");
        adv["method"] = json!(if uniform {
            volume[0].2
        } else {
            "mixed_quote_volume_and_proxy"
        });
        adv["as_of"] = json!(iso(volume[19].0));
        adv["average_daily_dollar_volume_20d"] = json!(round(
            mean(&volume.iter().map(|v| v.1).collect::<Vec<_>>()),
            2
        ));
    }
    Ok(Daily {
        closes: closes.iter().map(|v| v.1).collect(),
        rv,
        adv,
    })
}

fn hedge(symbol: &str, source: &str) -> V {
    let root = symbol.trim_start_matches(['_', '^']);
    let (instrument, kind, proxy) = match source {
        "okx" => (format!("{root}-USDT"), "spot_hedge", true),
        "deribit" => (format!("{root}-PERPETUAL"), "perpetual_hedge", true),
        "cboe" | "marketdata" => {
            let hedge = match root {
                "SPX" | "SPXW" | "XSP" | "OEX" => "SPY",
                "NDX" => "QQQ",
                "RUT" => "IWM",
                _ => root,
            };
            (
                hedge.to_owned(),
                if hedge == root {
                    "underlying_equity"
                } else {
                    "etf_proxy"
                },
                hedge != root,
            )
        }
        _ => (root.to_owned(), "underlying", false),
    };
    json!({"hedge_instrument":instrument,"hedge_instrument_kind":kind,"hedge_instrument_is_proxy":proxy})
}

fn depth(book: &V, base_units: bool) -> V {
    let levels = |side: &str| {
        rows(&book[side])
            .iter()
            .filter_map(|v| {
                let p = numeric(&v[0])?;
                let q = numeric(&v[1])?;
                (p > 0. && q > 0.).then_some((p, q))
            })
            .collect::<Vec<_>>()
    };
    let bids = levels("bids");
    let asks = levels("asks");
    let bid = bids.iter().map(|r| r.0).reduce(f64::max);
    let ask = asks.iter().map(|r| r.0).reduce(f64::min);
    let Some(mid) = bid
        .zip(ask)
        .map(|(b, a)| (a + b) / 2.)
        .filter(|m| m.is_finite() && *m > 0.)
    else {
        return json!({"order_book_status":"unavailable","reason":"order book has no valid reference price"});
    };
    let (lower, upper) = (mid * 0.99, mid * 1.01);
    let notional = |side: &[(f64, f64)], lo: f64, hi: f64| {
        side.iter()
            .filter(|&&(p, _)| lo <= p && p <= hi)
            .map(|&(p, q)| if base_units { p * q } else { q })
            .sum::<f64>()
    };
    let buy = notional(&bids, lower, mid);
    let sell = notional(&asks, mid, upper);
    let bid_complete = bids.iter().any(|v| v.0 <= lower);
    let ask_complete = asks.iter().any(|v| v.0 >= upper);
    let complete = bid_complete && ask_complete;
    let combined = (complete && buy > 0. && sell > 0.).then(|| round(buy.min(sell), 2));
    json!({"order_book_status":if complete{"available"}else{"partial_lower_bound"},"reference_price":round(mid,8),"band_percent":1.,
        "bid_depth_usd_down_1pct":round(buy,2),"ask_depth_usd_up_1pct":round(sell,2),"order_book_depth_usd_1pct":combined,
        "combined_depth_method":combined.map(|_|"minimum_of_directional_sides"),"ask_to_bid_depth_ratio":(buy>0.).then(||round(sell/buy,6)),
        "bid_band_coverage_complete":bid_complete,"ask_band_coverage_complete":ask_complete,
        "quantity_unit":if base_units{"base"}else{"quote"},"bid_levels_received":bids.len(),"ask_levels_received":asks.len()})
}

fn crypto_liquidity(
    source: &str,
    symbol: &str,
    session: &Session,
    get: &impl Fn(&str) -> Data,
) -> Data {
    if !matches!(symbol, "BTC" | "ETH") || !session.crypto {
        return Err("Unsupported crypto hedge".into());
    }
    let okx = source == "okx";
    let (chart_url, book_url) = if okx {
        (
            format!(
                "https://www.okx.com/api/v5/market/history-candles?instId={symbol}-USDT&bar=1Dutc&limit=40"
            ),
            format!("https://www.okx.com/api/v5/market/books-full?instId={symbol}-USDT&sz=5000"),
        )
    } else {
        let end = Utc::now().timestamp_millis();
        let start = end - 40 * 86_400_000;
        (
            format!(
                "https://www.deribit.com/api/v2/public/get_tradingview_chart_data?instrument_name={symbol}-PERPETUAL&start_timestamp={start}&end_timestamp={end}&resolution=1D"
            ),
            format!(
                "https://www.deribit.com/api/v2/public/get_order_book?instrument_name={symbol}-PERPETUAL&depth=10000"
            ),
        )
    };
    let chart = get(&chart_url)?;
    let order = get(&book_url)?;
    let mut candles = vec![];
    let (book, captured, source_id, label) = if okx {
        if [&chart, &order]
            .iter()
            .any(|v| v.get("code").is_some_and(|c| c != "0" && c != 0))
        {
            return Err("OKX liquidity endpoint returned an error".into());
        }
        for r in rows(&chart["data"]) {
            if rows(r).len() < 9 || ![1, 2, 3, 4, 5, 7].iter().all(|&i| numeric(&r[i]).is_some()) {
                continue;
            }
            candles.push(json!({"timestamp":millis(&r[0]),"close":numeric(&r[4]),"volume":numeric(&r[5]),"quote_volume":numeric(&r[7]),
                "partial":r[8]!="1"&&r[8]!=1}));
        }
        let book = rows(&order["data"])
            .first()
            .ok_or("OKX order book is empty")?;
        (
            book,
            millis(&book["ts"]),
            "okx_spot_candles",
            format!("OKX {symbol}-USDT 官方現貨成交 K 線"),
        )
    } else {
        if truthy(&chart["error"]) || truthy(&order["error"]) {
            return Err("Deribit liquidity endpoint returned an error".into());
        }
        let bars = &chart["result"];
        for (i, t) in rows(&bars["ticks"]).iter().enumerate() {
            if !["open", "high", "low", "close", "volume", "cost"]
                .iter()
                .all(|&k| numeric(&bars[k][i]).is_some())
            {
                continue;
            }
            candles.push(json!({"timestamp":millis(t),"close":numeric(&bars["close"][i]),"volume":numeric(&bars["volume"][i]),
                             "quote_volume":numeric(&bars["cost"][i]),"partial":false}));
        }
        let book = &order["result"];
        (
            book,
            millis(&book["timestamp"]),
            "deribit_perpetual_candles",
            format!("Deribit {symbol}-PERPETUAL 官方永續合約成交 K 線"),
        )
    };
    let adv=daily(&json!({"interval":"1d","timezone":"UTC","source":source_id,"source_label":label,"candles":candles}),session)?.adv;
    let mut result = depth(book, okx);
    result["status"] = json!(if adv["status"] == "available"
        || result["order_book_status"] == "available"
    {
        "available"
    } else {
        "partial"
    });
    result["average_daily_dollar_volume_20d"] = adv["average_daily_dollar_volume_20d"].clone();
    result["adv_metadata"] = adv;
    result["quote_currency"] = json!(if okx { "USDT" } else { "USD" });
    result["usd_notional_basis"] = json!(if okx {
        "USDT quote notional treated as USD-equivalent"
    } else {
        "exchange-reported USD cost and contract amount"
    });
    result["order_book_source"] = json!(if okx {
        "OKX public full order book"
    } else {
        "Deribit public perpetual order book"
    });
    result["order_book_captured_at"] = json!(captured);
    Ok(result)
}

// Read a bounded tail of saved reports in run order. Keep the last mark for
// each completed session. Replaying an older chain cannot consume later files.
fn local_closes(root: &Path, symbol: &str, session: &Session) -> Vec<f64> {
    let path = root.join("snapshots");
    if path.is_symlink()
        || symbol.is_empty()
        || symbol.len() > 64
        || !symbol
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || b"._-".contains(&b))
    {
        return vec![];
    }
    let Ok(files) = fs::read_dir(path) else {
        return vec![];
    };
    let name = format!("{symbol}.json");
    let mut files: Vec<_> = files
        .flatten()
        .filter(|e| e.file_type().is_ok_and(|t| t.is_dir()))
        .map(|e| e.path().join(&name))
        .filter(|p| {
            p.symlink_metadata()
                .is_ok_and(|m| m.is_file() && m.len() <= 128 * 1024 * 1024)
        })
        .collect();
    files.sort_unstable();
    let today = session.calendar.local(session.at.to_utc()).date();
    let mut days = BTreeMap::new();
    let mut eligible = 0;
    for path in files.iter().rev() {
        let Ok(data) = monitor_collector::files::read_json(path) else {
            continue;
        };
        let Some(close) = positive(&data["underlying_price"]) else {
            continue;
        };
        let Ok(t) = stamp(text(&data["timestamp"], ""), Some("UTC")) else {
            continue;
        };
        let day = session.calendar.local(t.to_utc()).date();
        if t > session.at || day == today && !session.closed {
            continue;
        }
        days.entry(day).or_insert(close);
        eligible += 1;
        if eligible >= (session.window + 1) * 3 {
            break;
        }
    }
    days.into_values()
        .rev()
        .take(session.window + 1)
        .collect::<Vec<_>>()
        .into_iter()
        .rev()
        .collect()
}

fn fallback(root: &Path, chain: &mut V, symbol: &str, session: &Session) {
    if truthy(&chain["context"]["realized_closes"]) {
        return;
    }
    let mut closes = local_closes(root, symbol, session);
    if !session.crypto
        && let Some(prior) = positive(&chain["context"]["session"]["previous_close"])
        && closes.last().is_none_or(|x| (x - prior).abs() > 1e-12)
    {
        closes.push(prior);
    }
    if closes.is_empty() {
        return;
    }
    closes.drain(..closes.len().saturating_sub(session.window + 1));
    let mut meta = session.metadata(closes.len());
    meta["source"] = json!("local_snapshots");
    meta["source_label"] = json!("本地日終快照與前收");
    meta["minimum_for_rv"] = json!(3);
    chain["context"]["realized_closes"] = json!(closes);
    chain["context"]["source_metadata"]["realized_close_history"] = meta;
}
fn warn(chain: &mut V, message: String) {
    let warnings = &mut chain["context"]["source_metadata"]["enrichment_warnings"];
    if !warnings.is_array() {
        *warnings = json!([])
    }
    warnings.as_array_mut().unwrap().push(json!(message));
}

fn attach(
    root: &Path,
    chain: &mut V,
    query: &Query,
    history: impl Fn(&Query) -> Data,
    get: impl Fn(&str) -> Data,
) {
    let symbol = text(&chain["symbol"], "").trim().to_ascii_uppercase();
    if symbol.is_empty() || !chain["context"].is_object() {
        return;
    }
    let source = text(
        &chain["context"]["source"],
        query.get("source").map_or("", String::as_str),
    )
    .to_ascii_lowercase();
    let session = match Session::new(root, chain) {
        Ok(session) => session,
        Err(e) => {
            warn(chain, format!("realized volatility history: {e}"));
            return;
        }
    };
    let offline = query
        .get("fetch")
        .is_some_and(|v| matches!(v.to_ascii_lowercase().as_str(), "false" | "no" | "0"));
    if !offline
        && matches!(
            source.as_str(),
            "cboe" | "marketdata" | "futu" | "okx" | "deribit"
        )
    {
        let load = |ticker: &str| -> Result<Daily, String> {
            let q = Query::from([
                ("symbol".into(), ticker.into()),
                ("source".into(), source.clone()),
                ("timeframe".into(), "1d".into()),
            ]);
            daily(&history(&q)?, &session)
        };
        let mut hedge = hedge(&symbol, &source);
        let instrument = text(&hedge["hedge_instrument"], "");
        let mut shared = None;
        match load(&symbol) {
            Ok(data) => {
                chain["context"]["source_metadata"]["realized_close_history"] = data.rv;
                if data.closes.len() >= 3 {
                    chain["context"]["realized_closes"] = json!(data.closes)
                }
                shared = Some(data.adv);
            }
            Err(e) => {
                chain["context"]["source_metadata"]["realized_close_history"] = json!({"status":"unavailable","source":source,"reason":e,"analysis_price_isolated":true});
                warn(chain, format!("realized volatility history: {e}"));
            }
        }
        let output = if matches!(source.as_str(), "okx" | "deribit") {
            crypto_liquidity(&source, &symbol, &session, &get)
        } else {
            let adv = shared
                .filter(|_| instrument == symbol)
                .map_or_else(|| load(instrument).map(|data| data.adv), Ok);
            adv.map(|adv|json!({"status":if adv["status"]=="available"{"adv_only"}else{"partial"},
                "average_daily_dollar_volume_20d":adv["average_daily_dollar_volume_20d"],"adv_metadata":adv,
                "order_book_status":"data_required","order_book_reason":"目前使用 Yahoo 日線補充 ADV；未將 Futu/Cboe Level 2 簿深納入此分析。"}))
        };
        match output {
            Ok(V::Object(data)) => hedge.as_object_mut().unwrap().extend(data),
            Err(e) => {
                hedge["status"] = json!("unavailable");
                hedge["reason"] = json!(e);
                warn(chain, format!("market liquidity: {e}"));
            }
            Ok(_) => unreachable!(),
        }
        chain["context"]["source_metadata"]["market_liquidity"] = hedge.clone();
        chain["market_liquidity"] = hedge;
    }
    fallback(root, chain, &symbol, &session);
}

/// Run on the same blocking worker as provider loading. All failures are
/// optional and recorded in source_metadata, without changing the analysis price.
pub fn enrich(root: &Path, chain: &mut V, query: &Query) {
    attach(
        root,
        chain,
        query,
        |q| market_history::handle(q, None),
        |url| {
            serde_json::from_slice(&download_public(url, 10)?)
                .map_err(|_| "Invalid liquidity response".to_string())
        },
    )
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::cell::RefCell;

    fn chain(symbol: &str, source: &str) -> V {
        json!({"symbol":symbol,"timestamp":"2026-12-24T17:59:59Z",
            "market":if matches!(source,"okx"|"deribit"){"CRYPTO"}else{"US_EQUITY"},
            "underlying_price":4123.25,"context":{"source":source,"source_metadata":{"price":{"reference_price":4123.25}}}})
    }
    fn history() -> V {
        let mut candles: Vec<_> = (1..=25)
            .rev()
            .map(
                |i| json!({"timestamp":format!("2026-12-{i:02}T14:30:00Z"),"close":i,"volume":100}),
            )
            .collect();
        candles.push(
            json!({"timestamp":"2026-12-22T15:00:00Z","partial":true,"close":800,"volume":999}),
        );
        json!({"interval":"1d","source":"fixture","timezone":"America/New_York","candles":candles})
    }
    fn no_book(_: &str) -> Data {
        panic!("unexpected order-book request")
    }
    fn no_history(_: &Query) -> Data {
        panic!("unexpected chart request")
    }

    #[test]
    fn early_close_calendar_controls_rv_and_adv_independently_of_spot() {
        let tmp = tempfile::tempdir().unwrap();
        fs::create_dir(tmp.path().join("config")).unwrap();
        fs::write(
            tmp.path().join("config/market_holidays.json"),
            r#"{"US_EQUITY":{"early_close":{"2026-12-24":"13:00"}}}"#,
        )
        .unwrap();
        for (at, end, adv) in [
            ("2026-12-24T17:59:59Z", 23, 1350.),
            ("2026-12-24T18:00:00Z", 24, 1450.),
        ] {
            let mut c = chain("SPX", "cboe");
            c["timestamp"] = json!(at);
            let calls = RefCell::new(vec![]);
            attach(
                tmp.path(),
                &mut c,
                &Query::new(),
                |q| {
                    assert_eq!(q["timeframe"], "1d");
                    calls.borrow_mut().push(q["symbol"].clone());
                    Ok(history())
                },
                no_book,
            );
            assert_eq!(calls.into_inner(), ["SPX", "SPY"]);
            assert_eq!(c["underlying_price"], 4123.25);
            assert_eq!(
                c["context"]["source_metadata"]["price"]["reference_price"],
                4123.25
            );
            let rv = &c["context"]["source_metadata"]["realized_close_history"];
            assert_eq!(rv["observations"], 21);
            assert_eq!(rv["excluded_partial_bars"], 1);
            assert_eq!(rv["excluded_current_date_bars"], 25 - end);
            assert_eq!(c["context"]["realized_closes"][20], f64::from(end));
            let liq = &c["market_liquidity"];
            assert_eq!(liq["average_daily_dollar_volume_20d"], adv);
            assert_eq!(liq["hedge_instrument"], "SPY");
            assert_eq!(liq["order_book_status"], "data_required");
            assert_eq!(liq, &c["context"]["source_metadata"]["market_liquidity"]);
        }
    }

    #[test]
    fn same_underlying_reuses_chart_and_reports_mixed_volumes() {
        let tmp = tempfile::tempdir().unwrap();
        let mut c = chain("AAPL", "marketdata");
        let calls = std::cell::Cell::new(0);
        attach(
            tmp.path(),
            &mut c,
            &Query::new(),
            |_| {
                calls.set(calls.get() + 1);
                let mut h = history();
                h["candles"][2]["quote_volume"] = json!(4300);
                Ok(h)
            },
            no_book,
        );
        assert_eq!(calls.get(), 1);
        let adv = &c["market_liquidity"]["adv_metadata"];
        assert_eq!(adv["method"], "mixed_quote_volume_and_proxy");
        assert_eq!(adv["average_daily_dollar_volume_20d"], 1450.);
    }

    #[test]
    fn local_fallback_rejects_future_reports_deduplicates_dates_and_keeps_the_previous_close() {
        let tmp = tempfile::tempdir().unwrap();
        for (run, stamp, price) in [
            ("01", "2026-12-21T21:01:00Z", 10),
            ("02", "2026-12-21T21:03:00Z", 11),
            ("03", "2026-12-22T21:01:00Z", 12),
            ("04", "2026-12-24T16:01:00Z", 400),
            ("05", "2026-12-25T21:01:00Z", 500),
        ] {
            let path = tmp.path().join("snapshots").join(run);
            fs::create_dir_all(&path).unwrap();
            fs::write(
                path.join("SPX.json"),
                json!({"timestamp":stamp,"underlying_price":price}).to_string(),
            )
            .unwrap();
        }
        let mut c = chain("SPX", "cboe");
        c["context"]["session"] = json!({"previous_close":13});
        attach(
            tmp.path(),
            &mut c,
            &Query::new(),
            |_| Err("offline".into()),
            no_book,
        );
        assert_eq!(c["context"]["realized_closes"], json!([11., 12., 13.]));
        let meta = &c["context"]["source_metadata"];
        assert_eq!(meta["realized_close_history"]["source"], "local_snapshots");
        assert_eq!(meta["realized_close_history"]["status"], "available");
        assert_eq!(meta["market_liquidity"]["status"], "unavailable");
        assert_eq!(rows(&meta["enrichment_warnings"]).len(), 2);
        assert_eq!(c["underlying_price"], 4123.25);
        let mut offline = chain("SPX", "cboe");
        attach(
            tmp.path(),
            &mut offline,
            &Query::from([("fetch".into(), "no".into())]),
            no_history,
            no_book,
        );
        assert_eq!(offline["context"]["realized_closes"], json!([11., 12.]));
        assert_eq!(
            offline["context"]["source_metadata"]["realized_close_history"]["status"],
            "insufficient_history"
        );
    }

    #[test]
    fn okx_uses_spot_turnover_and_base_quantities_without_exposing_levels() {
        let tmp = tempfile::tempdir().unwrap();
        let mut c = chain("BTC", "okx");
        let start = stamp("2026-12-01T00:00:00Z", None)
            .unwrap()
            .timestamp_millis();
        attach(
            tmp.path(),
            &mut c,
            &Query::new(),
            |_| Ok(history()),
            |url| {
                if url
                    == "https://www.okx.com/api/v5/market/history-candles?instId=BTC-USDT&bar=1Dutc&limit=40"
                {
                    let candles: Vec<_> = (0_i64..25)
                        .map(|i| {
                            json!([
                                (start + i * 86400000).to_string(),
                                "99",
                                "101",
                                "90",
                                "100",
                                "1000",
                                "",
                                2000 + i,
                                if i == 22 { "0" } else { "1" }
                            ])
                        })
                        .collect();
                    return Ok(json!({"code":"0","data":candles}));
                }
                assert_eq!(
                    url,
                    "https://www.okx.com/api/v5/market/books-full?instId=BTC-USDT&sz=5000"
                );
                Ok(
                    json!({"code":"0","data":[{"ts":start,"bids":[["99","2"],["98","1"]],"asks":[["101","3"],["102","1"]]}]}),
                )
            },
        );
        let l = &c["market_liquidity"];
        assert_eq!(l["average_daily_dollar_volume_20d"], 2011.5);
        assert_eq!(l["order_book_depth_usd_1pct"], 198.);
        assert_eq!(l["ask_depth_usd_up_1pct"], 303.);
        assert_eq!(l["adv_metadata"]["excluded_partial_bars"], 1);
        assert_eq!(
            c["context"]["source_metadata"]["realized_close_history"]["periods_per_year"],
            365
        );
        assert!(l.get("bids").is_none());
        assert_eq!(c["underlying_price"], 4123.25);
    }

    #[test]
    fn deribit_preserves_quote_sizes_and_reports_truncated_books_as_lower_bounds() {
        let tmp = tempfile::tempdir().unwrap();
        let mut c = chain("ETH", "deribit");
        attach(
            tmp.path(),
            &mut c,
            &Query::new(),
            |_| Ok(history()),
            |url| {
                if url.starts_with("https://www.deribit.com/api/v2/public/get_tradingview_chart_data?instrument_name=ETH-PERPETUAL&"){
                return Ok(json!({"result":{"ticks":[0],"open":[11],"close":[10],"high":[11],"low":[9],"volume":[2],"cost":[19]}}))
            }
                assert_eq!(
                    url,
                    "https://www.deribit.com/api/v2/public/get_order_book?instrument_name=ETH-PERPETUAL&depth=10000"
                );
                Ok(json!({"result":{"bids":[[99.5,11]],"asks":[[100.5,12],[101,13]]}}))
            },
        );
        let l = &c["market_liquidity"];
        assert_eq!(l["quantity_unit"], "quote");
        assert_eq!(l["bid_depth_usd_down_1pct"], 11.);
        assert_eq!(l["ask_depth_usd_up_1pct"], 25.);
        assert_eq!(l["order_book_status"], "partial_lower_bound");
        assert!(l["order_book_depth_usd_1pct"].is_null());
        assert!(l["average_daily_dollar_volume_20d"].is_null());
    }

    #[test]
    fn unsupported_or_invalid_sources_never_fetch() {
        let tmp = tempfile::tempdir().unwrap();
        let mut c = chain("SPX", "demo");
        attach(tmp.path(), &mut c, &Query::new(), no_history, no_book);
        assert_eq!(c, chain("SPX", "demo"));
        let mut c = chain("BTC&instId=x", "okx");
        attach(
            tmp.path(),
            &mut c,
            &Query::new(),
            |_| Err("invalid symbol".into()),
            no_book,
        );
        assert_eq!(c["market_liquidity"]["status"], "unavailable");
    }
}
