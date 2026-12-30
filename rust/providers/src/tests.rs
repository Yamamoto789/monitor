use super::*;
use std::process::Command;

fn root() -> &'static Path {
    Path::new(env!("CARGO_MANIFEST_DIR"))
        .parent()
        .unwrap()
        .parent()
        .unwrap()
}

fn compare(expected: &Value, actual: &Value, path: &str) {
    match (expected, actual) {
        (Value::Array(a), Value::Array(b)) => {
            assert_eq!(a.len(), b.len(), "{path}");
            for (i, (left, right)) in a.iter().zip(b).enumerate() {
                compare(left, right, &format!("{path}[{i}]"))
            }
        }
        (Value::Object(a), Value::Object(b)) => {
            assert_eq!(
                a.len(),
                b.len(),
                "different keys at {path}: {:?} vs {:?}",
                a.keys(),
                b.keys()
            );
            for (key, value) in a {
                assert!(b.contains_key(key), "{path}.{key} missing");
                compare(value, &b[key], &format!("{path}.{key}"))
            }
        }
        (Value::Number(a), Value::Number(b)) => {
            let (x, y) = (a.as_f64().unwrap(), b.as_f64().unwrap());
            assert!(
                (x - y).abs() <= 1e-12 * x.abs().max(1.),
                "{path}: expected {x}, got {y}"
            );
        }
        _ => assert_eq!(expected, actual, "{path}"),
    }
}

/// Replay synthetic exchange envelopes through the actual request builders.
/// Unknown URLs panic here so that tests cannot fall through to curl.
struct Replay<'a>(&'a Value);
impl transport::Transport for Replay<'_> {
    fn request(&self, url: &str, body: Option<&Value>) -> Result<Vec<u8>> {
        let raw = self.0;
        let response = match url {
            "https://www.deribit.com/api/v2/public/get_book_summary_by_currency?currency=BTC&kind=option" =>
            {
                json!({"result":raw["summaries"]})
            }
            "https://www.deribit.com/api/v2/public/get_index_price?index_name=btc_usd" => {
                json!({"result":{"index_price":raw["index_price"]}})
            }
            "https://www.okx.com/api/v5/public/opt-summary?instFamily=ETH-USD" => {
                json!({"code":"0","data":raw["opt_summary"]})
            }
            "https://www.okx.com/api/v5/market/tickers?instType=OPTION&instFamily=ETH-USD" => {
                json!({"code":"0","data":raw["tickers"]})
            }
            "https://www.okx.com/api/v5/public/open-interest?instType=OPTION&instFamily=ETH-USD" => {
                json!({"code":"0","data":raw["open_interest"]})
            }
            "https://www.okx.com/api/v5/market/index-tickers?instId=ETH-USD" => {
                json!({"code":"0","data":[{"idxPx":raw["index_price"].to_string()}]})
            }
            "https://www.hkex.com.hk/eng/stat/dmstat/dayrpt/hsio260703.htm" => {
                return Err("Missing report".into());
            }
            "https://www.hkex.com.hk/eng/stat/dmstat/dayrpt/hsio260702.htm" => {
                return Ok(raw["options_report"].as_str().unwrap().as_bytes().to_vec());
            }
            "https://www.hkex.com.hk/eng/stat/dmstat/dayrpt/hsif260702.htm" => {
                return Ok(raw["futures_report"].as_str().unwrap().as_bytes().to_vec());
            }
            "https://mis.taifex.com.tw/futures/api/getQuoteList" => {
                let body = body.expect("MIS JSON request");
                assert_eq!(body["CID"], "TXO");
                assert_eq!(body["SymbolType"], "O");
                json!({"RtCode":"0","RtData":raw["RtData"]})
            }
            _ if url.starts_with("https://hq.sinajs.cn/list=OP_UP_510300") => {
                assert!(url.contains(",OP_DOWN_510300"));
                return Ok(
                    br#"var hq_str_OP_UP="CON_OP_1,CON_OP_2,CON_OP_3,CON_OP_4,CON_OP_?,CON_OP_1";"#
                        .to_vec(),
                );
            }
            "https://hq.sinajs.cn/list=CON_OP_1,CON_OP_2,CON_OP_3,CON_OP_4" => {
                let mut response = String::new();
                for (i, row) in raw["quotes"].as_object().unwrap().values().enumerate() {
                    let csv = row
                        .as_array()
                        .unwrap()
                        .iter()
                        .map(|v| v.as_str().unwrap())
                        .collect::<Vec<_>>()
                        .join(",");
                    response.push_str(&format!("var hq_str_CON_OP_{}=\"{}\";\n", i + 1, csv));
                }
                return Ok(response.into_bytes());
            }
            "https://hq.sinajs.cn/list=s_sh510300" => {
                return Ok(br#"var hq_str_s_sh510300="test,3.26";"#.to_vec());
            }
            _ => panic!("Unexpected request {url}"),
        };
        Ok(serde_json::to_vec(&response).unwrap())
    }
}

#[test]
#[ignore = "Python reference comparison, run npm run test:parity"]
fn python_snapshot_parity() {
    let out = Command::new("python3")
        .args(["-I", "-B", "tests/oracle.py"])
        .output()
        .expect("Python 3 reference");
    assert!(
        out.status.success(),
        "{}",
        String::from_utf8_lossy(&out.stderr)
    );
    let mut cases = 0;
    for line in std::str::from_utf8(&out.stdout).unwrap().lines() {
        let (source, raw, expected): (Option<String>, Value, Value) =
            serde_json::from_str(line).unwrap();
        let source = source.as_deref();
        if matches!(source, Some("okx" | "deribit" | "taifex" | "sina_cn")) {
            let query = HashMap::from([
                ("symbol".into(), expected["symbol"].as_str().unwrap().into()),
                (
                    "source".into(),
                    expected["context"]["source"].as_str().unwrap().into(),
                ),
            ]);
            let actual = load_with(root(), &query, &Replay(&raw)).unwrap().unwrap();
            compare(&expected, &actual, &format!("replay {source:?}"));
            cases += 1;
            continue;
        }
        let mut standard = match source {
            None => raw,
            Some("cboe") => monitor_collector::cboe::parse(
                root(),
                &raw,
                "SPX",
                "2026-11-27T17:45:00Z".parse().unwrap(),
            )
            .unwrap(),
            Some("hkex") => {
                asia::hkex::fetch_at(root(), "2026-07-03".parse().unwrap(), &Replay(&raw)).unwrap()
            }
            other => panic!("Unknown case {other:?}"),
        };
        if let Some(s) = source {
            standard["source"] = json!(s)
        }
        let normalized = normalize(root(), &standard).unwrap();
        compare(&expected, &normalized, &format!("case {cases} {source:?}"));
        cases += 1;
    }
    assert_eq!(cases, 15);
}

#[test]
fn invalid_inputs_fail_closed() {
    let base = json!({"underlying_price":100,"symbol":"TEST","timestamp":"2026-09-04T01:00:00Z","options":[]});
    for metadata in [
        json!({"source_field":" SUMMARY.CRefPrice "}),
        json!({"kind":"previous_close"}),
        json!({"value":101}),
        json!({"is_fallback":true}),
        json!({"source_field":"data.prev_day_close"}),
    ] {
        let mut raw = base.clone();
        raw["source_metadata"] = json!({"analysis_price":metadata});
        assert!(normalize(root(), &raw).is_err());
    }
    for value in [json!(false), json!(0), json!("101"), Value::Null] {
        let mut raw = base.clone();
        raw["underlying_price"] = value;
        assert!(normalize(root(), &raw).is_err());
    }
    let mut raw = base.clone();
    raw["timestamp"] = json!("2026-09-04T01:00:00");
    assert!(
        normalize(root(), &raw)
            .unwrap_err()
            .contains("source_timezone")
    );
    for row in [
        json!({"fetched_at":"2026-09-04T00:00:00"}),
        json!({"risk_free_rate":true}),
        json!({"dividend_yield":null}),
        json!({"type":"wrong"}),
    ] {
        let mut raw = base.clone();
        let mut opt = json!({"type":"put","strike":99,"greeks":{"delta":-0.2}});
        opt.as_object_mut()
            .unwrap()
            .extend(row.as_object().unwrap().clone());
        raw["options"] = json!([opt]);
        assert!(normalize(root(), &raw).is_err());
    }
}

#[test]
fn routing_and_legacy_handoff_before_io() {
    for (symbol, expected) in [
        ("btc", "deribit"),
        (" TXO ", "taifex"),
        ("HSI", "hkex"),
        ("510300", "sina"),
        ("SPX", "cboe"),
        ("HK.09988", "futu"),
        ("9988.HK", "futu"),
        ("test-demo", "demo"),
    ] {
        let query = HashMap::from([("symbol".into(), symbol.into())]);
        assert_eq!(source(&query).unwrap().1, expected);
    }
    for (s, p) in [
        ("SPX", "okx"),
        ("ETH?", "deribit"),
        ("HSI", "sina"),
        ("9988.HK", "cboe"),
        ("SPX", "futu"),
        ("TXO&", "taifex"),
        ("BTC", "unknown"),
        ("SPX", "hkex"),
    ] {
        assert!(
            load(
                root(),
                &HashMap::from([("symbol".into(), s.into()), ("source".into(), p.into())])
            )
            .is_err()
        )
    }
    for (s, p) in [("SPX", "marketdata"), ("SPX", "demo")] {
        assert!(
            load(
                root(),
                &HashMap::from([("symbol".into(), s.into()), ("source".into(), p.into())])
            )
            .unwrap()
            .is_none()
        )
    }
    assert!(
        load(
            root(),
            &HashMap::from([
                ("symbol".into(), "BTC".into()),
                ("trade_provider".into(), "optional".into())
            ])
        )
        .unwrap()
        .is_none()
    );
}

#[test]
fn no_reference_price_or_missing_index_fallback() {
    let raw = json!({"RtData":{"QuoteList":[{"SymbolID":"TXO-Q","CDate":"20260630","CRefPrice":100},
        {"SymbolID":"TXO100G6-O"}]}});
    assert!(
        asia::taifex::convert(root(), &raw)
            .unwrap_err()
            .contains("CLastPrice")
    );
    for src in ["deribit", "okx"] {
        assert!(
            crypto::convert(root(), src, &json!({"currency":"BTC","previous_close":123}))
                .unwrap_err()
                .contains("index price")
        );
    }
}

#[test]
fn unobserved_books_do_not_acquire_request_timestamps() {
    for src in ["deribit", "okx"] {
        let raw = json!({"index_price":100,"currency":"BTC","summaries":[{}],"opt_summary":[{}]});
        assert!(
            crypto::convert(root(), src, &raw)
                .unwrap_err()
                .contains("timestamp")
        );
    }
}

#[test]
fn source_clock_and_settlement_boundaries() {
    use normalize::{instant, years};
    let zone = Some("America/New_York");
    let local = instant("2026-11-01 01:30:00", zone, "source").unwrap();
    assert_eq!(
        local,
        instant("2026-11-01T05:30:00Z", None, "source").unwrap()
    );
    let as_of = instant("2026-03-06T16:00:00", zone, "source").unwrap();
    let fraction = years(as_of, "2026-03-09", "US_EQUITY", false, &Value::Null).unwrap();
    assert_eq!(fraction, 71. / (365. * 24.));
    let as_of = instant("2026-11-27T13:00:00", zone, "source").unwrap();
    let cal = config(root(), "market_holidays.json").unwrap();
    assert_eq!(
        years(as_of, "2026-11-27", "US_EQUITY", false, &cal).unwrap(),
        0.
    );
    assert!(years(as_of, "2026-11-27T14:00:00", "US_EQUITY", true, &cal).unwrap() > 0.);
}

#[test]
fn malformed_upstream_is_an_error_not_a_source_switch() {
    struct BadFeed;
    impl transport::Transport for BadFeed {
        fn request(&self, url: &str, _body: Option<&Value>) -> Result<Vec<u8>> {
            assert!(url.starts_with("https://www.okx.com/api/v5/"));
            Ok(br#"{"code":"500","msg":"untrusted content","data":[]}"#.to_vec())
        }
    }
    let query = HashMap::from([
        ("symbol".into(), "BTC".into()),
        ("source".into(), "okx".into()),
    ]);
    assert_eq!(
        load_with(root(), &query, &BadFeed).unwrap_err(),
        "OKX API error"
    );
}

#[test]
fn ibkr_filters_stale_quotes_and_preserves_observed_delta() {
    let valid = json!({"symbol":"TEST","right":"P","strike":95,"expiry":"2026-07-31","bid":1.0,"ask":1.4,
        "underlying_price":100.0,"timestamp":"2026-07-01T12:00:00Z","delta":-0.3,"iv":null,"is_stale":false});
    let mut stale = valid.clone();
    stale["is_stale"] = json!(true);
    stale["underlying_price"] = json!(80);
    let mut crossed = valid.clone();
    crossed["ask"] = json!(0.9);
    crossed["underlying_price"] = json!(0);
    let mut missing = valid.clone();
    missing["delta"] = Value::Null;
    let mut different = valid.clone();
    different["symbol"] = json!("OTHER");
    assert!(ibkr::convert("TEST", &[different]).is_err());
    let old = ibkr::convert("TEST", &[stale.clone()]).unwrap();
    assert_eq!(
        old["source_metadata"]["analysis_price"]["intraday_eligible"],
        false
    );
    let mut unknown = valid.clone();
    unknown.as_object_mut().unwrap().remove("is_stale");
    unknown["underlying_price"] = json!(90);
    let fallback = ibkr::convert("TEST", std::slice::from_ref(&unknown)).unwrap();
    assert_eq!(
        fallback["source_metadata"]["analysis_price"]["intraday_eligible"],
        false
    );
    assert_eq!(fallback["options"], json!([]));
    let chain = ibkr::convert("TEST", &[stale, crossed, unknown, valid, missing]).unwrap();
    assert_eq!(chain["underlying_price"], 100.0);
    assert_eq!(chain["options"].as_array().unwrap().len(), 1);
    assert_eq!(chain["options"][0]["mid"], 1.2);
    assert_eq!(chain["options"][0]["type"], "put");
    assert_eq!(
        normalize(root(), &chain).unwrap()["options"][0]["greeks"]["delta"],
        -0.3
    );
}

#[test]
fn futu_replays_windowed_chain_and_hk_snapshots() {
    use chrono::{Days, NaiveDate};
    let start = NaiveDate::from_ymd_opt(2026, 7, 1).unwrap();
    let owner = json!({"market":1,"code":"09988"});
    let contract = json!({"market":1,"code":"TESTCALL"});
    let replay = |underlying_time: Value| {
        let mut next = start;
        let mut snapshots = 0;
        let result = futu::acquire(
            root(),
            "9988.HK",
            start,
            |protocol, params| match protocol {
                3209 => {
                    assert_eq!(params["owner"], owner);
                    assert_eq!(params["beginTime"], next.to_string());
                    next = next.checked_add_days(Days::new(30)).unwrap();
                    assert_eq!(params["endTime"], next.pred_opt().unwrap().to_string());
                    Ok(
                        json!({"optionChain":[{"option":[{"call":{"basic":{"security":contract}}}]}]}),
                    )
                }
                3203 => {
                    snapshots += 1;
                    let quote = if snapshots == 1 {
                        assert_eq!(params["securityList"], json!([owner]));
                        json!({"basic":{"security":owner,"curPrice":101.0,"lastClosePrice":94,"updateTime":underlying_time}})
                    } else {
                        assert_eq!(params["securityList"], json!([contract]));
                        json!({"basic":{"security":contract,"bidPrice":2.0,"askPrice":4.0,"volume":"12"},
                        "optionExData":{"owner":owner,"type":1,"strikeTime":"2026-07-31","strikePrice":100.0,"contractSize":500,
                                        "openInterest":18,"impliedVolatility":42.0,"delta":0.55,"gamma":0.06}})
                    };
                    Ok(json!({"snapshotList":[quote]}))
                }
                _ => panic!("unexpected protocol"),
            },
        );
        assert_eq!(next, start.checked_add_days(Days::new(270)).unwrap());
        (result, snapshots)
    };
    let (chain, snapshots) = replay(json!("2026-07-01 10:00:00"));
    assert_eq!(snapshots, 2);
    let chain = chain.unwrap();
    assert_eq!(chain["timestamp"], "2026-07-01T10:00:00+08:00");
    assert_eq!(chain["source_metadata"]["chain_contracts"], 1);
    let option = &chain["options"][0];
    assert_eq!(option["contract_multiplier"], 500.0);
    assert_eq!(option["volume"], 12);
    assert_eq!(option["iv"], 0.42);
    assert!(option["quote_timestamp"].is_null());
    assert_eq!(normalize(root(), &chain).unwrap()["symbol"], "9988.HK");
    for value in [Value::Null, json!("invalid")] {
        let (result, snapshots) = replay(value);
        assert_eq!(snapshots, 1);
        assert_eq!(
            result.unwrap_err(),
            "Missing or invalid Futu underlying quote time"
        );
    }
}
