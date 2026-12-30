use crate::{
    IntoResponse, Json, Query, Response, Shared, binary, error, market_history, read_json, replay,
    tagged,
};
use monitor_collector::{calendar::Calendar, quotes as occ};
use serde_json::{Value as V, json};
use std::path::Path;

type Data = Result<V, String>;
pub(crate) async fn run<T: Send + 'static>(
    app: &Shared,
    job: impl FnOnce(&Path) -> Result<T, String> + Send + 'static,
) -> Result<T, String> {
    let root = app.root.clone();
    let permit = app
        .tasks
        .clone()
        .acquire_owned()
        .await
        .map_err(|_| "Server shutting down")?;
    tokio::task::spawn_blocking(move || {
        let _permit = permit;
        job(&root)
    })
    .await
    .map_err(|_| "Provider interrupted")?
}
fn reply(result: Data, status: u16) -> Response {
    match result {
        Ok(v) => Json(v).into_response(),
        Err(msg) => error(status, &msg),
    }
}
fn get<'a>(q: &'a Query, k: &str, default: &'a str) -> &'a str {
    q.get(k).map(String::as_str).unwrap_or(default)
}
fn public(q: &Query) -> bool {
    !matches!(
        get(q, "fetch", "").to_lowercase().as_str(),
        "0" | "false" | "no"
    )
}

pub async fn csv(app: Shared, bytes: Vec<u8>, dealer: Option<String>) -> Response {
    reply(
        run(&app, move |root| {
            monitor_exposure::analyze_csv(root, &bytes, dealer.as_deref())
        })
        .await,
        400,
    )
}
pub async fn quotes(app: Shared) -> Response {
    let fetched = app
        .cache
        .get("spx-dx-test".into(), 840, false, || {
            run(&app, |root| {
                occ::fetch_chain(root).map_err(|_| "Quote provider unavailable".into())
            })
        })
        .await;
    let mut chain = match fetched {
        Ok(v) => v,
        Err(e) => return error(502, &e),
    };
    chain["local_baseline"] = run(&app, |root| {
        let snapshot =
            read_json(&root.join("runtime/mechanical_flow_last_success.json")).unwrap_or_default();
        if snapshot["cta"].as_object().is_none_or(|o| o.is_empty()) {
            return Ok(V::Null);
        }
        monitor_models::evaluate(json!({"op":"quote_baseline","snapshot":snapshot}))
    })
    .await
    .unwrap_or_default();
    Json(chain).into_response()
}

async fn leverage(app: &Shared, path: &str, q: &Query) -> Response {
    let suffix = path.rsplit('/').next().unwrap();
    if matches!(suffix, "series" | "state" | "normalization") && !q.contains_key("underlying") {
        return error(400, "missing required parameter underlying");
    }
    let data = if suffix.contains('.') {
        V::Null
    } else {
        let day = q.get("as_of").cloned();
        match app
            .cache
            .get(format!("letf:{day:?}"), 300, false, || {
                run(app, move |root| {
                    Ok(monitor_leverage::load_live(root, day.as_deref())?.unwrap_or_default())
                })
            })
            .await
        {
            Ok(V::Null) => return error(502, "Leverage data unavailable"),
            Ok(data) => data,
            Err(msg) => return error(400, &msg),
        }
    };
    match monitor_leverage::project(path, q, &data) {
        Ok(Some(V::String(s))) if suffix == "agent.md" => {
            binary(s.into_bytes(), "text/markdown; charset=utf-8", None)
        }
        Ok(Some(v)) => Json(v).into_response(),
        Ok(None) => error(404, "Unknown leverage route"),
        Err(msg) => error(400, &msg),
    }
}

async fn structure(app: &Shared, path: &str, mut q: Query) -> Response {
    let market = if path.contains("/kr/") {
        "KR_EQUITY".to_string()
    } else if path.contains("/us/") {
        "US_EQUITY".to_string()
    } else {
        get(&q, "market", "US_EQUITY").to_uppercase()
    };
    let kr = market == "KR_EQUITY";
    q.insert("market".into(), market.clone());
    let symbol = get(&q, "symbol", if kr { "KOSPI" } else { "SPX" }).to_uppercase();
    q.insert("symbol".into(), symbol.clone());
    let key = json!(["structure", market, symbol, public(&q)]).to_string();
    let args = q.clone();
    let value = app
        .cache
        .get(key, if kr { 600 } else { 1800 }, false, || {
            run(app, move |root| {
                let handler = if public(&args) {
                    monitor_sources::handle
                } else {
                    monitor_structure::handle
                };
                Ok(handler(root, "/api/market-structure/summary", &args)?.unwrap_or_default())
            })
        })
        .await;
    match value {
        Ok(V::Null) => error(400, "Unsupported market"),
        Ok(v) => reply(
            monitor_structure::project(path, &q, &v)
                .and_then(|r| r.ok_or("Unsupported market".into())),
            400,
        ),
        Err(msg) => error(400, &msg),
    }
}
async fn macro_liquidity(app: &Shared, mut q: Query) -> Response {
    let mechanical = match q.remove("mechanical_score") {
        None => None,
        Some(v) => match v.trim().parse::<f64>() {
            Ok(x) if (0.0..=100.0).contains(&x) => Some(x),
            _ => return error(400, "mechanical_score must be finite and between 0 and 100"),
        },
    };
    let args = q.clone();
    let value = app
        .cache
        .get(format!("macro:{}", public(&q)), 1800, false, || {
            run(app, move |root| {
                Ok(
                    monitor_macro::handle(root, "/api/options/macro-liquidity", &args)?
                        .unwrap_or_default(),
                )
            })
        })
        .await;
    let mut v = match value {
        Ok(V::Null) => return error(502, "Macro data unavailable"),
        Ok(v) => v,
        Err(e) => return error(400, &e),
    };
    v["cross_regime"] = monitor_macro::cross_regime(
        mechanical,
        v["score"].as_f64(),
        &v["cross_regime_thresholds"],
    );
    Json(v).into_response()
}
fn is_demo(q: &Query) -> bool {
    get(
        q,
        "source",
        if get(q, "symbol", "")
            .trim()
            .to_uppercase()
            .ends_with("-DEMO")
        {
            "demo"
        } else {
            ""
        },
    )
    .trim()
    .eq_ignore_ascii_case("demo")
}
fn refresh(q: &Query) -> bool {
    matches!(
        get(q, "refresh", "").to_lowercase().as_str(),
        "1" | "true" | "sync"
    )
}

async fn series(app: &Shared, market: String, symbol: String, force: bool) -> Data {
    let us = market == "US_EQUITY";
    let key = json!(["leverage-series", market, us.then_some(&symbol)]).to_string();
    app.cache
        .get(key, if us { 3600 } else { 600 }, us && force, || {
            run(app, move |root| {
                monitor_sources::handle(
                    root,
                    "/api/options/leverage-series",
                    &Query::from([("market".into(), market), ("symbol".into(), symbol)]),
                )?
                .ok_or("Unsupported market".into())
            })
        })
        .await
}

async fn mechanical(app: &Shared, force: bool) -> Data {
    app.cache.get("mechanical-flow:SPX".into(),1800,force,||async{
        let (leverage,dataset)=tokio::join!(
            series(app,"US_EQUITY".into(),"SPX".into(),force),
            app.cache.get("letf:None".into(),300,false,||run(app,|root|Ok(monitor_leverage::load_live(root,None)?.unwrap_or_default())))
        );
        let leverage=leverage.unwrap_or_else(|_|json!({"status":"UNAVAILABLE","provider_errors":["Leverage series unavailable"]}));
        let dataset=dataset.unwrap_or_default();
        run(app,move |root|monitor_collector::mechanical::load(root,leverage,dataset).map_err(|e|e.to_string())).await
    }).await
}

async fn intelligence(app: &Shared, q: &Query) -> Result<V, Response> {
    if is_demo(q) {
        let args = q.clone();
        return run(app, move |root| replay::report(root, &args))
            .await
            .map_err(|e| error(400, &e));
    }
    match crate::options::cached(app, q).await {
        Ok(Some(v)) => Ok(v),
        Err(e) => Err(error(400, &e)),
        Ok(None) => Err(tagged(
            error(501, "Unsupported option provider or analysis"),
            "unsupported",
        )),
    }
}

async fn records(app: &Shared, path: &str, q: Query) -> Response {
    let report = if matches!(path, "/api/options/forecast" | "/api/options/fingerprint") {
        let mut args = q.clone();
        for k in [
            "trade_provider",
            "expiration",
            "exact_expiry",
            "exact_expiration",
            "dte_bucket",
            "dte",
            "min_dte",
            "max_dte",
        ] {
            args.remove(k);
        }
        match intelligence(app, &args).await {
            Ok(r) => Some(r),
            Err(e) => return e,
        }
    } else {
        None
    };
    let filename = report
        .as_ref()
        .and_then(|v| v["symbol"].as_str())
        .map(|s| format!("{s}-forecast.json"));
    let p = path.to_owned();
    let answer = run(app, move |root| {
        monitor_records::handle(root, &p, &q, report.as_ref())?
            .ok_or("Missing option report".into())
    })
    .await;
    match answer {
        Ok(v) if path == "/api/options/forecast" => binary(
            serde_json::to_vec_pretty(&v).unwrap(),
            "application/json; charset=utf-8",
            filename.as_deref(),
        ),
        other => reply(other, 400),
    }
}

async fn forward_batch(app: &Shared, report: &V, q: &Query) -> Response {
    let rotation = &report["momentum_rotation"];
    let securities = &rotation["securities"];
    let source = get(q, "source", "cboe");
    let mut symbols: Vec<_> = securities
        .as_object()
        .into_iter()
        .flat_map(|m| m.keys())
        .map(|k| k.to_uppercase())
        .collect();
    symbols.sort();
    let workers = symbols.len().clamp(1, 4);
    let key = json!(["forward", rotation["as_of"], symbols, source]).to_string();
    let answer = app.cache.get(key, 300, false, || async {
        let mut active = tokio::task::JoinSet::new();
        let mut output = std::collections::BTreeMap::new();
        let mut queue = symbols.into_iter();
        loop {
            while active.len() < workers {
                let Some(symbol) = queue.next() else {break};
                let app = app.clone();
                let args = Query::from([("symbol".into(),symbol.clone()),("source".into(),source.into())]);
                active.spawn(async move {
                    let report = intelligence(&app, &args).await.ok();
                    let row = report.and_then(|v| monitor_models::momentum_view(
                        "/api/v1/momentum/forward-options", &symbol, &V::Null, &v["options_intelligence"]
                    ).ok());
                    (symbol, row)
                });
            }
            let Some(next) = active.join_next().await else {break};
            let (symbol,row) = next.map_err(|_|"Forward option task interrupted")?;
            let v = row.unwrap_or_else(||json!({
                "symbol":symbol,"price_regime":securities[&symbol]["lifecycle"],
                "forward_options_regime":"UNAVAILABLE","leadership_regime":"UNAVAILABLE","coverage":0.0,
                "status":"PROVIDER_REQUIRED","provider":source,"data_mode":"UNAVAILABLE","reason":"Provider unavailable",
                "forward_options":{"status":"UNAVAILABLE","regime":"UNAVAILABLE"}
            }));
            output.insert(symbol,v);
        }
        Ok(json!({"schema_version":"momentum-forward-options/1.0","as_of":rotation["as_of"],"source":source,
            "cache_ttl_seconds":300,"bounded_concurrency":workers,"symbols":output}))
    }).await;
    reply(answer, 502)
}
async fn momentum(app: &Shared, path: &str, q: &Query) -> Response {
    let mut symbol = get(q, "symbol", "").to_uppercase();
    if !matches!(
        path,
        "/api/v1/momentum" | "/api/v1/market-structure/evidence"
    ) {
        symbol.clear()
    }
    let options = if !symbol.is_empty() {
        match intelligence(app, q).await {
            Ok(mut v) => v["options_intelligence"].take(),
            Err(e) => return e,
        }
    } else {
        V::Null
    };
    let snapshot = match mechanical(app, path == "/api/v1/momentum" && refresh(q)).await {
        Ok(v) => v,
        Err(e) => return error(502, &e),
    };
    if path == "/api/v1/momentum/forward-options" {
        return forward_batch(app, &snapshot, q).await;
    }
    reply(
        monitor_models::momentum_view(path, &symbol, &snapshot, &options),
        400,
    )
}

pub async fn dispatch(app: Shared, path: &str, q: Query) -> Response {
    let symbol = get(&q, "symbol", "SPX").trim().to_uppercase();
    match path {
        p if p.starts_with("/api/v1/leverage/") => return leverage(&app, path, &q).await,
        p if p.starts_with("/api/market-structure/") => return structure(&app, path, q).await,
        "/api/options/macro-liquidity" => return macro_liquidity(&app, q).await,
        "/api/options/occ" => {
            if symbol != "SPX" {
                return error(400, "OCC monitor supports SPX only");
            }
            let day = match run(&app, |root| {
                Calendar::load(root)
                    .and_then(|c| c.completed(chrono::Utc::now()))
                    .map_err(|e| e.to_string())
            })
            .await
            {
                Ok(v) => v,
                Err(e) => return error(502, &e),
            };
            return reply(
                app.cache
                    .get(format!("occ:{day}"), 900, false, || {
                        run(&app, |root| {
                            occ::summary(root).map_err(|_| "OCC provider unavailable".into())
                        })
                    })
                    .await,
                502,
            );
        }
        "/api/options/spx-estimate" if symbol != "SPX" => {
            return error(400, "Only SPX is supported");
        }
        "/api/options/mechanical-flow" if !matches!(symbol.as_str(), "SPX" | "SPY" | "ES") => {
            return Json(json!({
            "schema_version":"mechanical-flow/1.0","status":"not_applicable","symbol":symbol,
            "reason":"機械性資金流模型目前以 SPX / 美國股票市場為範圍。"}))
            .into_response();
        }
        "/api/options/mechanical-flow" => return reply(mechanical(&app, refresh(&q)).await, 502),
        "/api/options/forecast"
        | "/api/options/similar"
        | "/api/options/calibration"
        | "/api/options/diff"
        | "/api/options/fingerprint" => return records(&app, path, q).await,
        p if (p.starts_with("/api/v1/momentum") || p == "/api/v1/market-structure/evidence")
            && !(p == "/api/v1/momentum/forward-options" && q.contains_key("symbol")) =>
        {
            return momentum(&app, path, &q).await;
        }
        "/api/options/leverage-series" => {
            let market = get(&q, "market", "KR_EQUITY").to_uppercase();
            return reply(series(&app, market, symbol, refresh(&q)).await, 502);
        }
        _ => {}
    }
    let demo = is_demo(&q);
    if path == "/api/options/market-history" {
        let key = json!(["ohlc", symbol, q.get("source"), get(&q, "timeframe", "1d")]).to_string();
        let args = q.clone();
        let res = app
            .cache
            .get(key, 300, false, || {
                run(&app, move |root| {
                    let fixture = demo.then(|| replay::report(root, &args)).transpose()?;
                    market_history::handle(&args, fixture.as_ref())
                })
            })
            .await;
        return reply(res, 400);
    }
    if path == "/api/options/dte-scenarios" {
        let hours = match crate::options::hours(&q) {
            Ok(h) => h,
            Err(e) => return error(400, &e),
        };
        let report = match intelligence(&app, &q).await {
            Ok(data) => data,
            Err(r) => return r,
        };
        let scenarios = run(&app, move |root| {
            monitor_analytics::dte_scenarios(
                root,
                &report,
                &hours,
                q.get("dealer_model").map(String::as_str),
            )
        })
        .await;
        return reply(scenarios, 400);
    }
    if replay::projectable(path) || path == "/api/options/intelligence" {
        let mut args = q.clone();
        if matches!(path, "/api/options/export" | "/api/options/levels") {
            args.remove("trade_provider");
        }
        return match intelligence(&app, &args).await {
            Ok(v) => replay::present(path, &q, v),
            Err(e) => e,
        };
    }
    let args = q.clone();
    let p = path.to_owned();
    let result = run(&app, move |root| {
        if p == "/api/options/positioning" {
            return if public(&args) {
                monitor_sources::handle(root, &p, &args)
            } else {
                monitor_structure::handle(root, &p, &args)
            };
        }
        monitor_exposure::handle(root, &p, &args)
    })
    .await;
    match result {
        Err(e) => error(400, &e),
        Ok(Some(v)) => Json(v).into_response(),
        Ok(None) => error(400, "Unsupported market or provider"),
    }
}
