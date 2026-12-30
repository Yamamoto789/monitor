//! Read-only, revision-aware history. No access to the network or store writes.
use super::*;
use records::{CONTEXT, Time, day, iso, normalize, revision, ticker, timestamp, valid};
use std::fs;

pub fn config(root: &Path, path: &str) -> Result<V> {
    let file = root.join(path);
    if !file.exists() {
        return Ok(json!({}));
    }
    serde_json::from_slice(&fs::read(file).map_err(|e| e.to_string())?).map_err(|e| e.to_string())
}

pub(super) fn read(root: &Path, path: &str) -> Vec<V> {
    let mut payload = config(root, path).unwrap_or_default();
    if payload.is_object() {
        payload = payload["observations"].take()
    }
    if let V::Array(rows) = payload {
        rows
    } else {
        vec![]
    }
}

pub(super) fn keep_context(r: &mut V, other: &V) -> Result<()> {
    if !CONTEXT
        .iter()
        .any(|k| r[*k].is_null() && !other[*k].is_null())
    {
        return Ok(());
    }
    if r["daily_sigma20"].is_null() {
        r["volatility_as_of"] = other["volatility_as_of"].clone()
    }
    for k in CONTEXT.into_iter().chain([
        "latest_completed_session",
        "volatility_source",
        "liquidity_observation_date",
        "liquidity_source",
        "market_context_symbol",
    ]) {
        if r[k].is_null() && !other[k].is_null() {
            r[k] = other[k].clone()
        }
    }
    for k in ["market_context_fetched_at", "liquidity_available_at"] {
        if truth(&other[k]) && (!truth(&r[k]) || timestamp(s(&other[k]))? > timestamp(s(&r[k]))?) {
            r[k] = other[k].clone()
        }
    }
    Ok(())
}

pub(super) fn merge(rows: &[V], cutoff: Time) -> Result<Vec<V>> {
    // Keep the first appearance of a source as the tie-breaker between sources.
    let mut groups = BTreeMap::<(String, String), Vec<(Time, i64, V)>>::new();
    for raw in rows {
        let r = normalize(raw)?;
        let known = timestamp(s(pick(&r, "fetched_at available_at")))?;
        if known > cutoff {
            continue;
        }
        groups
            .entry((day(&r).to_owned(), ticker(&r)))
            .or_default()
            .push((known, revision(&r)?, r))
    }
    let mut out = vec![];
    for mut group in groups.into_values() {
        let mut sources: Vec<usize> = vec![];
        for (i, (known, rev, r)) in group.iter().enumerate() {
            if timestamp(s(&r["available_at"]))? > cutoff {
                continue;
            }
            if let Some(idx) = sources
                .iter_mut()
                .find(|idx| group[**idx].2["source"] == r["source"])
            {
                if (*known, *rev) > (group[*idx].0, group[*idx].1) {
                    *idx = i
                }
            } else {
                sources.push(i)
            }
        }
        let Some(best) = sources.into_iter().rev().max_by_key(|i| {
            let (t, _, r) = &group[*i];
            let rank = match s(&r["source_quality"]) {
                "official" | "issuer" => 5,
                "licensed" => 4,
                "reliable_api" => 3,
                "local_csv" => 2,
                "user_supplied" | "manual" => 1,
                _ => 0,
            };
            (rank, *t)
        }) else {
            continue;
        };
        let mut row = group[best].2.clone();
        group.sort_by_key(|x| std::cmp::Reverse(x.0));
        for (_, _, r) in group {
            if truth(&r["market_context_fetched_at"])
                && timestamp(s(&r["market_context_fetched_at"]))? <= cutoff
            {
                keep_context(&mut row, &r)?
            }
        }
        out.push(row)
    }
    Ok(out)
}

fn split(row: &mut V, events: &[&V], gap: bool) -> Result<()> {
    let Some(event) = events.last() else {
        return Ok(());
    };
    let mut factor = 1.;
    for e in events {
        factor *= n(&e["split_adjustment_factor"])
            .filter(|x| *x > 0.)
            .ok_or_else(|| {
                format!(
                    "invalid verified split factor for {} on {}",
                    ticker(event),
                    s(&event["first_adjusted_trading_date"])
                )
            })?
    }
    put(
        row,
        json!({
            "split_adjustment_factor": factor,
            "split_factor": factor,
            "split_adjustment": if gap{"verified_issuer_corporate_action_across_gap"}else{"verified_issuer_corporate_action"},
            "split_event_effective_date": event["effective_date"],
            "split_event_first_adjusted_trading_date": event["first_adjusted_trading_date"],
            "split_event_source": event["source"]
        }),
    );
    if !gap {
        row["split_event_source_quality"] = event
            .get("source_quality")
            .cloned()
            .unwrap_or(json!("issuer"))
    }
    Ok(())
}

pub(super) fn gaps(rows: &mut [V], registry: &V) -> Result<()> {
    let mut prev = HashMap::new();
    for r in rows {
        let sym = ticker(r);
        let d = day(r).to_owned();
        if let Some(since) = prev.insert(sym.clone(), d.clone())
            && n(&r["split_adjustment_factor"]).unwrap_or(1.) == 1.
        {
            let events: Vec<_> = a(&registry["split_events"])
                .iter()
                .filter(|e| {
                    let first = s(&e["first_adjusted_trading_date"]);
                    ticker(e) == sym && since.as_str() < first && first < d.as_str()
                })
                .collect();
            split(r, &events, true)?
        }
    }
    Ok(())
}

pub(super) fn universe(mut rows: Vec<V>, registry: &V) -> Result<Vec<V>> {
    let mut out = vec![];
    rows.sort_by(|a, b| (day(a), s(&a["symbol"])).cmp(&(day(b), s(&b["symbol"]))));
    for mut r in rows {
        let sym = ticker(&r);
        let d = day(&r).to_owned();
        let versions: Vec<_> = a(&registry["products"])
            .iter()
            .filter(|p| p["ticker"] == sym)
            .collect();
        if !versions.is_empty() {
            let Some(product) = versions
                .into_iter()
                .rev()
                .filter(|p| valid(p, &d) && p["effective_to"] != d)
                .max_by_key(|p| s(&p["effective_from"]))
            else {
                continue;
            };
            r["universe_version"] = registry["schema_version"].clone();
            r["universe_source"] = product["source"].clone();
            for k in "fund_name issuer underlying_key underlying_class leverage direction inception_date termination_date effective_from effective_to".split_whitespace(){if let Some(v)=product.get(k){r[k]=v.clone()}}
            if let Some(event) = a(&registry["split_events"])
                .iter()
                .rev()
                .find(|e| ticker(e) == sym && e["first_adjusted_trading_date"] == d)
            {
                split(&mut r, &[event], false)?
            }
        }
        out.push(r)
    }
    Ok(out)
}

fn csv_row(raw: &V, kind: &str) -> Result<V> {
    let d = s(&raw["date"]);
    records::date(d)?;
    let published = s(&raw["published_at"]);
    if published.is_empty() {
        return Err("published_at is required for point-in-time use".into());
    }
    records::date(published.get(..10).unwrap_or(published))?;
    let sym = ticker(raw);
    let underlying = s(pick(raw, "underlying_key underlying")).to_uppercase();
    let err = "symbol/underlying/leverage/nav/shares_outstanding must be valid";
    let lev = n(&raw["leverage"]).filter(|x| *x != 0.).ok_or(err)?;
    let nav = n(&raw["nav"]).filter(|x| *x > 0.).ok_or(err)?;
    let shares = n(&raw["shares_outstanding"])
        .filter(|x| *x >= 0.)
        .ok_or(err)?;
    if sym.is_empty() || underlying.is_empty() {
        return Err(err.into());
    }
    let yes = |k: &str| matches!(s(&raw[k]).to_lowercase().as_str(), "true" | "yes" | "1");
    let mut row = json!({
        "date": d,
        "published_at": published,
        "symbol": sym,
        "underlying": underlying,
        "underlying_key": underlying,
        "leverage": lev,
        "nav": nav,
        "shares_outstanding": shares,
        "aum_usd": n(&raw["aum_usd"]).unwrap_or(nav*shares),
        "provider_type": kind,
        "available_at": pick(raw,"available_at published_at"),
        "stale": yes("stale"),
        "survivorship_bias_risk": truth(&raw["survivorship_bias_risk"]).then(||yes("survivorship_bias_risk"))
    });
    for (k, default) in [
        ("source_name", "User-supplied ETF dataset"),
        ("source_quality", "user_supplied"),
        ("revision_status", "as_reported"),
        ("frequency", "daily"),
    ] {
        row[k] = json!(pick(raw, k).as_str().unwrap_or(default))
    }
    for k in "underlying_class fund_name issuer inception_date termination_date effective_from effective_to split_adjustment".split_whitespace(){row[k]=pick(raw,k).clone()}
    for k in [
        "underlying_return_today",
        "net_creation_redemption_usd",
        "split_adjustment_factor",
        "capital_stock_anchor_usd",
    ]
    .into_iter()
    .chain(LIQ.map(|x| x.0))
    {
        row[k] = json!(n(&raw[k]))
    }
    Ok(row)
}

pub(super) fn load_csv(path: &str, kind: &str, registry: &V) -> Result<Vec<V>> {
    let bytes = fs::read(path).map_err(|e| {
        format!(
            "[Errno {}] {}: '{path}'",
            e.raw_os_error().unwrap_or(0),
            e.to_string().split(" (os error").next().unwrap_or("")
        )
    })?;
    parse_csv(&bytes, kind, registry)
}
pub(super) fn parse_csv(bytes: &[u8], kind: &str, registry: &V) -> Result<Vec<V>> {
    let text = String::from_utf8_lossy(bytes);
    let mut reader = csv::ReaderBuilder::new()
        .flexible(true)
        .from_reader(text.as_bytes());
    let headers = reader.headers().map_err(|e| e.to_string())?.clone();
    let has = |key: &str| headers.iter().any(|k| k == key);
    let mut missing: Vec<_> = ["date", "symbol", "leverage", "nav", "shares_outstanding"]
        .into_iter()
        .filter(|k| !has(k))
        .collect();
    if !has("underlying") && !has("underlying_key") {
        missing.push("underlying_key")
    }
    if !missing.is_empty() {
        missing.sort();
        return Err(format!(
            "leveraged ETF CSV missing columns: {}",
            missing.join(", ")
        ));
    }
    let mut rows = vec![];
    for (i, record) in reader.records().enumerate() {
        let rec = record.map_err(|e| e.to_string())?;
        let raw: V = headers
            .iter()
            .zip(rec.iter())
            .map(|(k, v)| (k.to_owned(), json!(v.trim())))
            .collect();
        rows.push(
            csv_row(&raw, kind).map_err(|e| format!("leveraged ETF CSV line {}: {e}", i + 2))?,
        );
    }
    if rows.is_empty() {
        return Err("leveraged ETF CSV has no rows".into());
    }
    universe(rows, registry)
}

pub(super) fn diagnostics(providers: &[V]) -> Vec<V> {
    providers.iter().map(|r|{
        let enabled=truth(&r["enabled"]);let path=truth(pick(r,"csv_path export_path url url_template"));let kind=s(&r["type"]);
        json!({
            "provider_type": r["type"],
            "enabled": enabled,
            "configured": path||kind=="manual_upload",
            "status": if !enabled{"DISABLED"}else if path{"CONFIGURED"}else{"MISCONFIGURED"},
            "reason": if !enabled{Some("provider disabled in leveraged_etf_inputs.json".to_string())}else if path{None}else{Some(format!("{kind} enabled without a point-in-time export path"))},
            "last_success": null,
            "latest_observation": null,
            "available_at": null,
            "last_fetch_error": null
        })
    }).collect()
}

pub(super) fn latest(rows: &[V]) -> Option<&str> {
    rows.iter().map(day).max()
}

fn now() -> Time {
    chrono::Utc::now().fixed_offset()
}

pub(super) fn stale(rows: &[V], p: &V, registry: &V, holidays: &V, time: Time) -> Vec<String> {
    let mut date = time
        .with_timezone(&chrono_tz::America::New_York)
        .date_naive()
        .pred_opt()
        .unwrap();
    while !records::is_session(date, holidays) {
        date = date.pred_opt().unwrap()
    }
    let expected = date.to_string();
    let mut wanted: BTreeSet<_> = if truth(&p["tickers"]) {
        a(&p["tickers"])
            .iter()
            .map(|x| s(x).to_uppercase())
            .collect()
    } else {
        rows.iter().map(ticker).collect()
    };
    for item in a(&registry["products"]) {
        if truth(&item["termination_date"]) && s(&item["termination_date"]) < expected.as_str() {
            wanted.remove(s(&item["ticker"]));
        }
    }
    for r in rows {
        if day(r) >= expected.as_str() {
            wanted.remove(&ticker(r));
        }
    }
    wanted.into_iter().collect()
}

fn local_context(rows: &[V]) -> Option<V> {
    let mut latest = BTreeMap::new();
    for r in rows {
        latest.insert(ticker(r), r);
    }
    let mut joined = BTreeSet::new();
    for r in latest.values() {
        if market_context::REQUIRED.iter().any(|k| r[*k].is_null()) {
            return None;
        }
        joined.insert(s(&r["underlying_key"]));
    }
    Some(json!({
        "provider": "yahoo_chart",
        "status": "NOT_REQUIRED",
        "available_underlyings": [],
        "joined_underlyings": joined,
        "contexts": {},
        "errors": {},
        "same_day_join_required": true
    }))
}

pub(super) fn latest_returns(rows: &[V]) -> V {
    let mut latest = BTreeMap::new();
    for r in rows {
        let k = s(&r["underlying_key"]);
        let v = latest.entry(k).or_insert(("", &V::Null));
        if day(r) > v.0 || (day(r) == v.0 && v.1.is_null()) {
            *v = (day(r), &r["underlying_return_today"])
        }
    }
    latest
        .into_iter()
        .filter(|(_, (_, v))| !v.is_null())
        .map(|(k, (_, v))| (k.to_owned(), v.clone()))
        .collect()
}

pub fn load_leverage_history(root: &Path, as_of: Option<&str>) -> Result<Option<V>> {
    let requested = as_of.map(timestamp).transpose()?;
    let cutoff = || {
        let clock = now();
        requested.map_or(clock, |x| x.min(clock))
    };
    let live = requested.is_none_or(|t| t >= now());
    let inputs = config(root, "config/leveraged_etf_inputs.json")?;
    let providers = a(&inputs["providers"]);
    let registry = config(root, "config/leveraged_etf_universe.json")?;
    let holidays = config(root, "config/market_holidays.json")?;
    let explicit = std::env::var("LEVERAGED_ETF_CSV")
        .ok()
        .filter(|s| !s.is_empty());
    let user = explicit.is_some();
    let own = json!({"type":"local_csv","csv_path":explicit});
    let p = if user {
        &own
    } else {
        providers
            .iter()
            .find(|p| truth(&p["enabled"]))
            .unwrap_or(&V::Null)
    };
    let mut diagnostics = diagnostics(providers);
    let mut ingestion = json!({
        "api_created_observation": false,
        "live_refresh": "NOT_REQUIRED",
        "priority": ["LEVERAGED_ETF_CSV","scheduled + captured stores","configured provider"]
    });
    let mut raw = vec![];
    let mut scheduled = false;
    if user {
        ingestion["mode"] = json!("USER_CSV")
    } else {
        raw = read(root, "runtime/leveraged_etf_observations_v1.json");
        scheduled = !raw.is_empty();
        let captured = read(root, "runtime/leveraged_etf_observations.json");
        let health = config(root, "runtime/leveraged_etf_provider_health.json")?;
        if truth(&health["providers"]) {
            diagnostics = a(&health["providers"]).to_vec()
        }
        put(
            &mut ingestion,
            json!({
                "mode": if scheduled{"SCHEDULED_IMMUTABLE_STORE"}else{"LEGACY_LIVE_FALLBACK"},
                "collector_run_at": health["collector_run_at"],
                "scheduled_latest_observation": latest(&raw),
                "captured_latest_observation": latest(&captured)
            }),
        );
        raw.extend(captured)
    }
    let mut rows = merge(&raw, cutoff())?;
    let mut provider = if rows.is_empty() {
        p["type"].clone()
    } else if scheduled {
        json!("scheduled_immutable_store")
    } else {
        json!("captured_observation_store")
    };
    let mut reason = None;
    let path = s(pick(p, "csv_path export_path"));
    let kind = s(&p["type"]).to_lowercase();
    if p.is_null() {
        reason=Some("No leveraged-ETF provider is enabled; issuer/licensed/reliable/local/manual inputs are all unavailable".to_owned())
    } else if !path.is_empty()
        || (live && (rows.is_empty() || !stale(&rows, p, &registry, &holidays, now()).is_empty()))
    {
        let loaded = match kind.as_str() {
            "direxion_holdings" if !a(&p["tickers"]).iter().any(|x| !s(x).trim().is_empty()) => {
                Err("direxion_holdings requires at least one ticker".into())
            }
            "direxion_holdings" => return Ok(None),
            "issuer_http_csv" | "issuer_data" if truth(&p["url"]) => return Ok(None),
            "manual_upload" => Err("manual upload has no rows".into()),
            "local_csv" | "issuer_data" | "licensed_api" | "official_api" | "reliable_api" => {
                if path.is_empty() {
                    Err(format!(
                        "{kind} is configured without a point-in-time export path"
                    ))
                } else {
                    load_csv(path, &kind, &registry)
                }
            }
            _ => Err("No supported leveraged-ETF provider is enabled".into()),
        };
        if !user {
            ingestion["live_refresh"] = json!(status(loaded.is_ok()))
        }
        let result = match loaded {
            Ok(new_rows) => {
                let result = json!({
                    "status": "AVAILABLE",
                    "reason": null,
                    "last_success": iso(now()),
                    "latest_observation": latest(&new_rows),
                    "available_at": new_rows.iter().map(|r|s(&r["available_at"])).max(),
                    "last_fetch_error": null,
                    "available_tickers": null,
                    "coverage_ratio": null,
                    "partial_errors": {}
                });
                raw.extend(new_rows);
                rows = merge(&raw, cutoff())?;
                provider = json!(kind);
                result
            }
            Err(err) => {
                reason = Some(err);
                json!({
                    "status": "UNAVAILABLE",
                    "reason": reason,
                    "last_fetch_error": reason,
                    "available_tickers": [],
                    "partial_errors": {},
                    "source_url": pick(p,"url url_template")
                })
            }
        };
        if user {
            let mut item = json!({
                "provider_type": "local_csv",
                "enabled": true,
                "configured": true,
                "source": "LEVERAGED_ETF_CSV"
            });
            put(&mut item, result);
            diagnostics.push(item)
        } else {
            for item in &mut diagnostics {
                if item["provider_type"] == p["type"] {
                    put(item, result.clone())
                }
            }
        }
    }
    if !user {
        if live {
            ingestion["stale_tickers"] = json!(stale(&rows, p, &registry, &holidays, now()))
        }
        if !scheduled || truth(&ingestion["stale_tickers"]) {
            ingestion["warning"] = json!(
                "Run scripts/collect_single_stock_letf.py on a schedule for the production PIT path."
            )
        }
    }
    gaps(&mut rows, &registry)?;
    let context = if live && !rows.is_empty() {
        let Some(c) = local_context(&rows) else {
            return Ok(None);
        };
        c
    } else {
        V::Null
    };
    let effective_cutoff = cutoff();
    for row in &mut rows {
        records::mask_future_context(row, effective_cutoff)?;
    }
    let mut history = json!({
        "status": status(!rows.is_empty()),
        "reason": rows.is_empty().then(||reason.unwrap_or("No point-in-time eligible leveraged-ETF observations".to_owned())),
        "rows": null,
        "underlying_returns": latest_returns(&rows),
        "as_of": iso(effective_cutoff),
        "requested_as_of": as_of,
        "provider_type": provider,
        "provider_diagnostics": diagnostics,
        "market_context_diagnostics": context,
        "ingestion": ingestion
    });
    history["rows"] = V::Array(rows);
    Ok(Some(history))
}

pub fn load_leverage_dataset(root: &Path, as_of: Option<&str>) -> Result<Option<V>> {
    load_leverage_history(root, as_of)?
        .map(|h| dataset_from_history(root, &h))
        .transpose()
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn exclude_late_returns_before_deriving_rebalance() {
        for (cutoff, expected) in [("2025-01-07", V::Null), ("2025-01-10", json!(-0.2))] {
            let mut row = json!({"underlying_key":"SPX","observation_date":"2025-01-06",
                "underlying_return_today":-0.2,"market_context_fetched_at":"2025-01-10T00:00:00Z"});
            records::mask_future_context(
                &mut row,
                timestamp(&format!("{cutoff}T00:00:00Z")).unwrap(),
            )
            .unwrap();
            assert_eq!(latest_returns(&[row])["SPX"], expected);
        }
    }
}
