//! The host owns acquisition, point-in-time identity and request-time exchange state.
use crate::{Query, Shared};
use chrono::Utc;
use monitor_analytics::{
    calendar::{Calendar, utc_z},
    dte,
};
use serde_json::{Value as V, json};
use std::{collections::BTreeMap, path::Path};

pub fn session(root: &Path, market: &str, now: chrono::DateTime<Utc>) -> Result<V, String> {
    let mut v = Calendar::load(root, market)?.session_status(now)?;
    v["observed_at"] = json!(utc_z(now));
    Ok(v)
}

fn canonical(root: &Path, q: &Query) -> Result<Query, String> {
    let (symbol, source) = monitor_providers::source(q)?;
    let mut args = Query::from([("symbol".into(), symbol), ("source".into(), source)]);
    for name in [
        "dealer_model",
        "trade_provider",
        "expiration",
        "exact_expiry",
        "exact_expiration",
        "dte_bucket",
        "dte",
        "min_dte",
        "max_dte",
        "playbook",
        "capital",
        "quantity",
        "underlying_units",
        "target_dte",
        "cross_check",
    ] {
        if let Some(v) = q.get(name) {
            args.insert(name.into(), v.clone());
        }
    }
    if args["source"] == "cboe"
        && q.get("fetch")
            .is_some_and(|v| matches!(v.to_lowercase().as_str(), "0" | "false" | "no"))
    {
        args.insert("fetch".into(), "false".into());
    }
    if let Some(provider) = args.get_mut("trade_provider") {
        *provider = provider.trim().to_ascii_lowercase();
        if provider != "thetadata" || args.contains_key("fetch") {
            return Err("trade_provider requires thetadata and live access".into());
        }
    }
    if args
        .get("cross_check")
        .is_some_and(|v| matches!(v.as_str(), "1" | "true" | "yes"))
    {
        crate::cross_check::peer(&args["source"])?;
    } else {
        args.remove("cross_check");
    }
    if args.contains_key("playbook") {
        crate::strategy::validate(&args)?;
    }
    let scope = dte::query_scope(&args)?;
    dte::resolve(
        &scope,
        Utc::now().fixed_offset(),
        &Calendar::load(root, "US_EQUITY")?,
        &dte::buckets(root),
    )?;
    Ok(args)
}

fn generation(root: &Path, q: &Query) -> V {
    let source = &q["source"];
    if source != "cboe" {
        return V::Null;
    }
    let symbol = q["symbol"].trim_start_matches(['_', '^']);
    if !symbol
        .bytes()
        .all(|b| b.is_ascii_alphanumeric() || b".-".contains(&b))
    {
        return V::Null;
    }
    let dir = std::env::var_os("MONITOR_CBOE_DIR")
        .filter(|s| !s.is_empty())
        .map(std::path::PathBuf::from)
        .unwrap_or_else(|| root.join("runtime/cboe"));
    let mut versions = Vec::new();
    for ext in ["json", "csv"] {
        if let Ok(m) = dir.join(format!("{symbol}.{ext}")).metadata() {
            #[cfg(unix)]
            let inode = std::os::unix::fs::MetadataExt::ino(&m);
            #[cfg(not(unix))]
            let inode = 0usize;
            let stamp = m
                .modified()
                .ok()
                .and_then(|v| v.duration_since(std::time::UNIX_EPOCH).ok())
                .map(|d| d.as_nanos().to_string());
            versions.push(json!([ext, inode, m.len(), stamp]));
        }
    }
    json!(versions)
}

fn base_query(args: &Query) -> Query {
    let mut q = args.clone();
    for k in [
        "trade_provider",
        "playbook",
        "cross_check",
        "capital",
        "quantity",
        "underlying_units",
        "target_dte",
    ] {
        q.remove(k);
    }
    q
}

fn evaluate(root: &Path, chain: &V, args: &Query, live: bool) -> Result<Option<V>, String> {
    let q = base_query(args);
    let Some(mut report) = monitor_analytics::analyze_at(root, chain, &q, live.then(Utc::now))?
    else {
        return Ok(None);
    };
    if args.contains_key("playbook") {
        let calendar = Calendar::load(root, chain["market"].as_str().ok_or("Missing market")?)?;
        let scoped = dte::scope_chain(
            chain,
            &dte::query_scope(args)?,
            &calendar,
            &dte::buckets(root),
        )?;
        report["strategy_plan"] = crate::strategy::plan(root, &scoped, &report, args)?;
    }
    Ok(Some(report))
}

fn live(root: &Path, args: &Query, store: Option<&str>) -> Result<Option<V>, String> {
    let mut chain = if args.get("source").is_some_and(|s| s == "marketdata") {
        let symbol = args.get("symbol").ok_or("missing symbol")?;
        let mut raw =
            monitor_collector::marketdata::load_symbol(root, symbol).map_err(|e| e.to_string())?;
        raw["source"] = json!("marketdata");
        monitor_providers::normalize(root, &raw)?
    } else {
        let Some(chain) = monitor_providers::load(root, &base_query(args))? else {
            return Ok(None);
        };
        chain
    };
    if let Some(provider) = args.get("trade_provider") {
        monitor_providers::attach_trades(&mut chain, provider)?;
    }
    crate::enrichment::enrich(root, &mut chain, args);
    let mut archive = store
        .map(|p| crate::episodes::prepare(p, &mut chain))
        .transpose()
        .map_err(|e| e.to_string())?;
    let Some(mut report) = evaluate(root, &chain, args, true)? else {
        return Ok(None);
    };
    if args.contains_key("cross_check") {
        let other = crate::cross_check::peer(&args["source"])?;
        let query = Query::from([
            ("source".into(), other.into()),
            ("symbol".into(), args["symbol"].clone()),
        ]);
        let peer = monitor_providers::load(root, &query)?.ok_or("Missing peer data")?;
        report["cross_check"] = crate::cross_check::compare(root, &chain, &peer)?;
    }
    monitor_records::attach_post_close_review(root, &mut report)?;
    if let Some(a) = archive.as_mut() {
        a.capture(&mut report).map_err(|e| e.to_string())?;
    }
    Ok(Some(report))
}
pub async fn cached(app: &Shared, q: &Query) -> Result<Option<V>, String> {
    let args = canonical(&app.root, q)?;
    let source = &args["source"];
    let persistent = !matches!(source.as_str(), "ibkr" | "futu")
        && !["trade_provider", "playbook", "cross_check"]
            .iter()
            .any(|k| args.contains_key(*k));
    let ttl = app.ttls[source]
        .as_u64()
        .or_else(|| app.ttls["default"].as_u64())
        .unwrap_or(600);
    let session_day = if matches!(source.as_str(), "cboe" | "marketdata") {
        monitor_collector::calendar::Calendar::load(&app.root)
            .and_then(|c| c.completed(Utc::now()))
            .ok()
    } else {
        None
    };
    let key = json!([
        "options",
        args.iter().collect::<BTreeMap<_, _>>(),
        generation(&app.root, &args),
        session_day
    ])
    .to_string();
    let mut v = app
        .cache
        .get(key, ttl, false, || {
            crate::api::run(app, move |root| {
                if persistent && let Some(hit) = crate::disk::load(root, &args, ttl) {
                    return Ok(hit);
                }
                let Some(mut v) = live(root, &args, None)? else {
                    return Ok(V::Null);
                };
                if persistent && !args.contains_key("fetch") {
                    crate::disk::store(root, &args, ttl, &mut v);
                }
                Ok(v)
            })
        })
        .await?;
    if v.is_null() {
        return Ok(None);
    }
    v["current_session"] = session(
        &app.root,
        v["market"].as_str().unwrap_or("US_EQUITY"),
        Utc::now(),
    )?;
    Ok(Some(v))
}
pub fn hours(q: &Query) -> Result<Vec<f64>, String> {
    let hours = q
        .get("hours")
        .map(String::as_str)
        .unwrap_or("1,6,24")
        .split(',')
        .map(|h| h.trim().parse::<f64>())
        .collect::<Result<Vec<_>, _>>()
        .map_err(|_| "hours must be comma-separated numbers")?;
    if hours.len() > 6
        || hours
            .iter()
            .any(|h| !h.is_finite() || *h <= 0.0 || *h > 168.0)
    {
        return Err("hours must contain 1–6 finite values in (0, 168]".into());
    }
    Ok(hours)
}
// CLI stdin is deliberately separate from the HTTP endpoints. It can evaluate a
// supplied snapshot offline, or explicitly acquire a scheduled symbol.
pub fn cli(root: &Path, mode: &str) -> anyhow::Result<()> {
    use anyhow::{Context, bail};
    let req: V = serde_json::from_reader(std::io::stdin().lock())?;
    let q: Query = serde_json::from_value(req.get("query").cloned().unwrap_or(json!({})))?;
    let result = match mode {
        "backtest" => Some(crate::backtests::run(root, &req).map_err(anyhow::Error::msg)?),
        "combine" => Some(crate::daily::combined(&req)?),
        "pit" => Some(crate::episodes::cli(&req)?),
        "records" => Some(crate::commands::records(root, &req).map_err(anyhow::Error::msg)?),
        "export" => {
            use std::io::Write;
            let r = req
                .get("report")
                .filter(|r| r.is_object())
                .context("Provide report")?;
            let bytes = match req["format"].as_str() {
                Some("html") => crate::replay::html(r).into_bytes(),
                Some("csv") => crate::replay::levels(r)?,
                _ => bail!("Expected csv or html"),
            };
            std::io::stdout().lock().write_all(&bytes)?;
            return Ok(());
        }
        "snapshot" => live(
            root,
            &canonical(root, &q).map_err(anyhow::Error::msg)?,
            req.get("episode_store")
                .map(|v| v.as_str().context("Expected episode_store path"))
                .transpose()?,
        )
        .map_err(anyhow::Error::msg)?,
        "analyze" => {
            let mut normalized = if let Some(raw) = req.get("raw") {
                let mut chain =
                    monitor_providers::normalize(root, raw).map_err(anyhow::Error::msg)?;
                for k in [
                    "trades",
                    "enriched_trades",
                    "provider_roles",
                    "open_close",
                    "open_close_metadata",
                    "oi_history",
                    "historical_options",
                    "historical_directional",
                    "earnings_event",
                    "earnings_history",
                    "consensus",
                    "benchmark_snapshots",
                    "underlying_history",
                    "research_history",
                    "research_peers",
                    "options_lead_days_history",
                    "directional_scope",
                    "pit_mode",
                    "price_momentum_regime",
                    "instrument_id",
                    "fetched_at",
                    "available_at",
                    "price_momentum",
                    "sector",
                    "source_timezone",
                    "breadth",
                    "cta",
                    "mechanical_state",
                    "raw_deleverage_progress",
                    "previous_momentum_cross_strategy",
                    "previous_cross_strategy_evidence",
                    "industry",
                    "benchmarks",
                    "historical_skew",
                    "corporate_actions",
                ] {
                    if let Some(value) = raw.get(k) {
                        chain[k] = value.clone()
                    }
                }
                chain
            } else {
                req.get("normalized")
                    .context("Provide raw or normalized chain")?
                    .clone()
            };
            if q.contains_key("trade_provider")
                && normalized.get("trades").is_none()
                && normalized.get("enriched_trades").is_none()
            {
                bail!("Offline analysis requires supplied trades")
            }
            let mut archive = req
                .get("episode_store")
                .map(|p| {
                    crate::episodes::prepare(
                        p.as_str().context("Expected episode_store path")?,
                        &mut normalized,
                    )
                })
                .transpose()?;
            let mut report = evaluate(root, &normalized, &q, false)
                .map_err(anyhow::Error::msg)?
                .context("Unsupported analysis inputs")?;
            if let Some(peer) = req.get("peer") {
                let other = monitor_providers::normalize(root, peer).map_err(anyhow::Error::msg)?;
                report["cross_check"] = crate::cross_check::compare(root, &normalized, &other)
                    .map_err(anyhow::Error::msg)?;
            } else if q
                .get("cross_check")
                .is_some_and(|v| matches!(v.as_str(), "1" | "true" | "yes"))
            {
                bail!("Offline cross-check requires peer")
            }
            if let Some(a) = archive.as_mut() {
                a.capture(&mut report)?;
            }
            Some(report)
        }
        "decay" => Some(
            monitor_analytics::dte_scenarios(
                root,
                req.get("report").context("Provide report")?,
                &hours(&q).map_err(anyhow::Error::msg)?,
                q.get("dealer_model").map(String::as_str),
            )
            .map_err(anyhow::Error::msg)?,
        ),
        _ => bail!("Unknown option operation"),
    };
    if result.is_none() && mode != "snapshot" {
        bail!("Provider-specific analytics required")
    }
    serde_json::to_writer(std::io::stdout().lock(), &result)?;
    Ok(())
}
