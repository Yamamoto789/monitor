//! Canonical contracts and provenance shared by the options engines.
//!
//! Provider timestamps determine which trade, event and historical observations
//! were known when the chain was observed.
use crate::Result;
use crate::calendar::{aware_iso, source_zone, stamp, utc_z};
use crate::py::{dumps, first, get_or, merge, num, rows, sha256_hex, string, text, truthy};
use indexmap::IndexMap;
use serde_json::{Map, Value, json};

const ROLES: [&str; 12] = [
    "chain",
    "quotes",
    "trades",
    "underlying",
    "open_interest",
    "daily_oi",
    "open_close",
    "corporate_actions",
    "earnings_calendar",
    "event",
    "consensus",
    "peer",
];

fn flag(option: &Value, keys: &[&str]) -> bool {
    keys.iter().any(|k| truthy(&option[*k]))
}

fn canonical(
    option: &Value,
    symbol: &str,
    market: &str,
) -> std::result::Result<Value, &'static str> {
    let strike = num(&option["strike"])
        .filter(|k| *k > 0.0)
        .ok_or("invalid_identity")?;
    let side = string(&option["type"]).to_lowercase();
    if option["expiration"].is_null() || !["call", "put"].contains(&side.as_str()) {
        return Err("invalid_identity");
    }
    let expiration = string(&option["expiration"]);
    let adjusted = flag(
        option,
        &["adjusted", "is_adjusted", "adjustment_id", "deliverable_id"],
    );
    let supplied = get_or(option, "multiplier", &option["contract_multiplier"]);
    if adjusted && supplied.is_null() {
        return Err("adjusted_contract_missing_multiplier");
    }
    if adjusted
        && (option["multiplier_reliable"] == false || option["adjusted_contract_reliable"] == false)
    {
        return Err("adjusted_contract_unreliable_multiplier");
    }
    let (multiplier, source) = if supplied.is_null() {
        if market != "US_EQUITY" {
            return Err("missing_multiplier");
        }
        (100.0, json!("US_STANDARD_CONTRACT_CONVENTION"))
    } else {
        let value = num(supplied)
            .or_else(|| supplied.as_str()?.trim().parse().ok())
            .ok_or("invalid_multiplier")?;
        let default = json!(if adjusted {
            "PROVIDER_NORMALIZED"
        } else {
            "PROVIDER_OR_CHAIN"
        });
        (value, first(&[&option["multiplier_source"], &default]))
    };
    if multiplier <= 0.0 {
        return Err("invalid_multiplier");
    }
    // Python keeps the last falsy operand, so an empty identifier stays empty.
    let adjustment = if truthy(&option["adjustment_id"]) {
        &option["adjustment_id"]
    } else {
        &option["deliverable_id"]
    };
    if adjusted && !truthy(adjustment) {
        return Err("adjusted_contract_missing_deliverable");
    }
    let mut identity = json!([symbol, expiration, strike, side, multiplier, adjustment]);
    if symbol == "SPX"
        && (option["root"] == "SPX" || option["root"] == "SPXW")
        && let Some(items) = identity.as_array_mut()
    {
        items.push(option["root"].clone());
    }
    Ok(merge(
        option,
        json!({
            "underlying": symbol,
            "market": market,
            "expiration": expiration,
            "strike": strike,
            "type": side,
            "multiplier": multiplier,
            "multiplier_source": source,
            "multiplier_verified": true,
            "adjusted": adjusted,
            "adjusted_contract_reliable": adjusted.then_some(true),
            "adjustment_id": adjustment,
            "contract_id": sha256_hex(&dumps(&identity, false), 24),
        }),
    ))
}

/// Latest non-empty text among aliases of one field.
pub fn latest(contracts: &[Value], keys: [&str; 2]) -> Option<String> {
    contracts
        .iter()
        .map(|c| first(&[&c[keys[0]], &c[keys[1]]]))
        .filter(|v| !v.is_null())
        .map(|v| string(&v))
        .max()
}

pub fn build(normalized: &Value, greek_age: f64) -> Result<Value> {
    let strict = text(&normalized["pit_mode"], "").eq_ignore_ascii_case("STRICT_RESEARCH_PIT");
    let symbol = text(&normalized["symbol"], "");
    let market = text(&normalized["market"], "US_EQUITY");
    let metadata = &normalized["context"]["source_metadata"];
    let zone = source_zone(normalized, metadata);
    let zone = zone.as_deref();
    let as_of =
        aware_iso(&normalized["timestamp"], zone)?.ok_or("Snapshot timestamp is required")?;
    let cutoff = stamp(&as_of, None)?;
    let fetched = aware_iso(
        &first(&[
            &normalized["fetched_at"],
            &metadata["fetched_at"],
            &json!(as_of),
        ]),
        zone,
    )?;
    let known_after = |v: &Value| -> Result<bool> {
        Ok(match aware_iso(v, zone)? {
            Some(at) => stamp(&at, None)? > cutoff,
            None => false,
        })
    };
    let known = |value: &Value| !truthy(value) || matches!(known_after(value), Ok(false));
    let eligible = |row: &Value| {
        row.is_object()
            && ["published_at", "available_at", "fetched_at"]
                .iter()
                .all(|key| known(&row[*key]))
            && known(&first(&[&row["as_of"], &row["timestamp"]]))
    };
    let filtered = |key: &str| {
        rows(&normalized[key])
            .iter()
            .filter(|r| eligible(r))
            .collect::<Vec<_>>()
    };
    let open_close: Vec<_> = rows(&normalized["open_close"])
        .iter()
        .filter(|row| {
            let economic = first(&[
                &row["economic_timestamp"],
                &row["observation_timestamp"],
                &row["as_of"],
                &row["timestamp"],
            ]);
            truthy(&economic)
                && known(&economic)
                && ["published_at", "available_at", "fetched_at"]
                    .iter()
                    .all(|k| known(&row[*k]))
        })
        .cloned()
        .collect();
    let options = rows(&normalized["options"]);
    let mut contracts = Vec::with_capacity(options.len());
    let mut exclusions: IndexMap<&str, i64> = IndexMap::new();
    for option in options {
        let mut exclude = |reason: &'static str| *exclusions.entry(reason).or_default() += 1;
        match known_after(&option["fetched_at"]) {
            Ok(true) => {
                exclude("revision_after_cutoff");
                continue;
            }
            Err(_) => {
                exclude("invalid_contract_timestamp");
                continue;
            }
            Ok(false) => {}
        }
        let known = first(&[
            &option["open_interest_available_at"],
            &option["oi_available_at"],
        ]);
        let Ok(late) = known_after(&known) else {
            exclude("invalid_contract_timestamp");
            continue;
        };
        match canonical(option, symbol, market) {
            Err(reason) => exclude(reason),
            Ok(mut contract) => {
                if late {
                    contract["open_interest"] = Value::Null;
                    contract["oi_pit_status"] = json!("NOT_YET_AVAILABLE");
                } else if !option["open_interest"].is_null() {
                    if strict && known.is_null() {
                        contract["open_interest"] = Value::Null;
                        contract["oi_pit_exclusion_reason"] = json!("PIT_AVAILABILITY_UNVERIFIED");
                    }
                    contract["oi_pit_status"] = json!(if known.is_null() {
                        "PIT_AVAILABILITY_UNVERIFIED"
                    } else {
                        "PIT_VERIFIED"
                    });
                }
                contracts.push(contract);
            }
        }
    }

    let trade_input = if truthy(&normalized["trades"]) {
        &normalized["trades"]
    } else {
        &normalized["enriched_trades"]
    };
    let (trades, enrichment) = crate::tape::enrich(
        rows(trade_input),
        &contracts,
        symbol,
        cutoff,
        zone,
        greek_age,
    );
    let mut roles = Map::new();
    for role in ROLES {
        let supplied = match &normalized["provider_roles"][role] {
            Value::String(name) => json!({"provider": name, "status": "AVAILABLE"}),
            other => other.clone(),
        };
        let status = json!("UNAVAILABLE");
        let normalized_role = json!({"provider": supplied["provider"],
            "status": get_or(&supplied, "status", &status), "mode": supplied["mode"]});
        roles.insert(role.into(), merge(&supplied, normalized_role));
    }
    let provider = first(&[&normalized["context"]["source"], &metadata["provider"]]);
    let mut infer = |role: &str, status: &str, mode: &str| {
        if roles[role]["status"] == "UNAVAILABLE" {
            roles[role] = json!({"provider": provider, "status": status, "mode": mode});
        }
    };
    if !options.is_empty() {
        infer("chain", "AVAILABLE", "SNAPSHOT");
    }
    if !normalized["underlying_price"].is_null() {
        infer("underlying", "AVAILABLE", "SNAPSHOT");
    }
    if options
        .iter()
        .any(|o| !o["bid"].is_null() && !o["ask"].is_null())
    {
        infer("quotes", "AVAILABLE", "CHAIN_NBBO");
    }
    let oi_status = |status: &str| contracts.iter().any(|c| c["oi_pit_status"] == status);
    if contracts
        .iter()
        .any(|c| c["oi_pit_status"] == "PIT_VERIFIED" && !c["open_interest"].is_null())
    {
        infer("open_interest", "AVAILABLE", "PROVIDER_OBSERVATION");
    } else if oi_status("PIT_AVAILABILITY_UNVERIFIED") {
        if strict {
            roles["open_interest"] = json!({"provider":provider, "status":"PIT_AVAILABILITY_UNVERIFIED", "mode":"STRICT_RESEARCH_EXCLUDED"});
        } else {
            infer("open_interest", "PARTIAL", "LIVE_UNVERIFIED_OBSERVATION");
        }
    }
    if !trades.is_empty() && roles["trades"]["status"] == "UNAVAILABLE" {
        roles["trades"] = json!({"provider":first(&[&trades[0]["provider"],&provider]),"status":"AVAILABLE","mode":"TRADE_TAPE"});
    }
    if !open_close.is_empty() && roles["open_close"]["status"] == "UNAVAILABLE" {
        roles["open_close"] = json!({"provider":first(&[&open_close[0]["provider"], &provider]),"status":"AVAILABLE","mode":"DIRECTIONAL"});
    }
    for (key, role, mode) in [
        ("earnings_event", "earnings_calendar", "SCHEDULED_EVENT"),
        ("consensus", "consensus", "CONSENSUS"),
    ] {
        if truthy(&normalized[key]) && roles[role]["status"] == "UNAVAILABLE" {
            roles[role] =
                json!({"provider":normalized[key]["provider"], "status":"AVAILABLE", "mode":mode});
        }
    }
    for (role, origin) in [
        ("daily_oi", "open_interest"),
        ("event", "earnings_calendar"),
    ] {
        if roles[role]["status"] == "UNAVAILABLE" {
            roles[role] = roles[origin].clone();
        }
    }

    let received = first(&[
        &metadata["received_at_utc"],
        &metadata["fetched_at"],
        &json!(fetched),
    ]);
    let chain_timing = json!({
        "as_of": first(&[&metadata["source_timestamp_utc"], &json!(as_of)]),
        "received_at_utc": received, "fetched_at": received,
        "observed_latency_seconds": metadata["observed_latency_seconds"],
    });
    let timing = |role: &str| match role {
        "chain" | "quotes" => chain_timing.clone(),
        "trades" => {
            json!({"as_of":trades.iter().filter_map(|r|r["trade_timestamp_utc"].as_str().map(str::to_owned).or_else(||crate::tape::time(r,zone).map(utc_z))).max(),
            "received_at_utc":latest(&trades,["received_at_utc","received_at_utc"]),"fetched_at":latest(&trades,["received_at_utc","received_at_utc"]),
            "observed_latency_seconds":trades.iter().filter_map(|r|num(&r["observed_latency_seconds"])).max_by(f64::total_cmp)})
        }
        "open_interest" => json!({
            "observation_date":
                latest(&contracts, ["oi_observation_date", "open_interest_observation_date"]),
            "available_at": latest(&contracts, ["oi_available_at", "open_interest_available_at"]),
            "fetched_at": latest(&contracts, ["fetched_at", "fetched_at"]),
        }),
        "open_close" => {
            json!({"as_of":open_close.iter().filter_map(|r|aware_iso(&first(&[&r["timestamp"],&r["as_of"]]),zone).ok().flatten()).max(),"available_at":latest(&open_close,["available_at","available_at"]),"fetched_at":latest(&open_close,["fetched_at","fetched_at"])})
        }
        _ => json!({}),
    };
    let mut freshness = Map::new();
    for (role, details) in &roles {
        let base = json!({"status": details["status"], "provider": details["provider"]});
        let supplied: Map<String, Value> = details
            .as_object()
            .into_iter()
            .flatten()
            .filter(|(k, v)| !["provider", "status", "mode"].contains(&k.as_str()) && !v.is_null())
            .map(|(k, v)| (k.clone(), v.clone()))
            .collect();
        freshness.insert(
            role.clone(),
            merge(&merge(&base, timing(role)), supplied.into()),
        );
    }
    let coverage = json!({
        "input_contract_count": options.len(),
        "eligible_contract_count": contracts.len(),
        "excluded_contract_count": exclusions.values().sum::<i64>(),
        "exclusions": exclusions.iter().map(|(k, v)| (k.to_string(), json!(v))).collect::<Map<_, _>>(),
        "trade_count": trades.len(),
        "trade_enrichment":enrichment,
    });
    let mut event = normalized["earnings_event"].clone();
    if event.is_object() && truthy(&event) {
        let published = first(&[
            &event["published_at"],
            &event["available_at"],
            &event["fetched_at"],
        ]);
        if known(&published) {
            event["pit_status"] = json!(if published.is_null() {
                "PIT_AVAILABILITY_UNVERIFIED"
            } else {
                "PIT_VERIFIED"
            });
        } else {
            event = Value::Null;
        }
    } else {
        event = Value::Null;
    }
    let full_scope = normalized["dte_scope"]["mode"]
        .as_str()
        .is_none_or(|m| m == "all");
    let sanitize = |mut row: Value| -> Option<Value> {
        let oi_at = first(&[&row["open_interest_available_at"], &row["oi_available_at"]]);
        if known_after(&oi_at).ok()? {
            row["open_interest"] = Value::Null;
            row["oi_pit_status"] = json!("NOT_YET_AVAILABLE");
        } else if !row["open_interest"].is_null() {
            row["oi_pit_status"] = json!(if oi_at.is_null() {
                "PIT_AVAILABILITY_UNVERIFIED"
            } else {
                "PIT_VERIFIED"
            });
            if strict && oi_at.is_null() {
                row["open_interest"] = Value::Null;
                row["oi_pit_exclusion_reason"] = json!("PIT_AVAILABILITY_UNVERIFIED");
            }
        }
        Some(row)
    };
    let oi_history = |key: &str| -> Vec<Value> {
        if !full_scope {
            return vec![];
        }
        filtered(key)
            .into_iter()
            .filter_map(|r| {
                let mut row = r.clone();
                if let Some(field) = ["contracts", "options"]
                    .into_iter()
                    .find(|f| r[*f].is_array())
                {
                    let parent = first(&[&r["open_interest_available_at"], &r["oi_available_at"]]);
                    let nested: Vec<_> = rows(&r[field])
                        .iter()
                        .filter(|c| c.is_object())
                        .filter_map(|c| {
                            let mut c = c.clone();
                            if !parent.is_null()
                                && !truthy(&c["open_interest_available_at"])
                                && !truthy(&c["oi_available_at"])
                            {
                                c["oi_available_at"] = parent.clone();
                            }
                            sanitize(c)
                        })
                        .collect();
                    if strict && nested.iter().all(|c| c["open_interest"].is_null()) {
                        row["oi_pit_status"] = json!("PIT_AVAILABILITY_UNVERIFIED")
                    }
                    row[field] = json!(nested);
                } else {
                    row = sanitize(row)?;
                    if strict && row["open_interest"].is_null() {
                        return None;
                    }
                }
                Some(row)
            })
            .collect()
    };
    let as_of = utc_z(cutoff.to_utc());
    Ok(json!({
        "schema_version": "options-analytics-snapshot/1.0",
        "symbol": symbol,
        "market": market,
        "market_params_used": merge(&normalized["market_params_used"], json!({})),
        "spot": normalized["underlying_price"],
        "as_of": as_of,
        "fetched_at": fetched,
        "source_timezone": zone.unwrap_or("UTC"),
        "timestamp_provenance": {
            "market_data_as_of": as_of,
            "fetched_at": fetched,
            "chain_timestamp_source": "normalized.timestamp",
            "timezone_normalized_to": "UTC",
        },
        "provider_roles": roles,
        "component_freshness": freshness,
        "data_mode": if !open_close.is_empty() {"DIRECTIONAL_OPEN_CLOSE_MODE"}else if !trades.is_empty() {"TRADE_LEVEL_INFERRED_MODE"}else if contracts.is_empty() { "UNAVAILABLE" } else { "PUBLIC_ACTIVITY_MODE" },
        "pit_mode": if strict {"STRICT_RESEARCH_PIT"} else {"LIVE_DESCRIPTIVE"},
        "contracts": contracts,
        "price_momentum_regime": normalized["price_momentum_regime"],
        "open_close":open_close,
        "trades":trades, "oi_history":oi_history("oi_history"), "historical_options":oi_history("historical_options"),
        "benchmark_snapshots": rows(&normalized["benchmark_snapshots"]).iter().filter(|row|{
            let at=first(&[&row["benchmark_as_of"],&row["as_of"],&row["timestamp"]]);
            truthy(&at) && known(&at) && ["published_at","available_at","fetched_at"].iter().all(|k|known(&row[*k]))
        }).collect::<Vec<_>>(),
        "options_lead_days_history":normalized["options_lead_days_history"],
        "historical_directional":if full_scope {filtered("historical_directional")}else{vec![]},
        "directional_scope":first(&[&normalized["directional_scope"],&normalized["open_close_metadata"]]),
        "underlying_history":filtered("underlying_history"),
        "earnings_event": event,
        "earnings_history": filtered("earnings_history"),
        "consensus": eligible(&normalized["consensus"]).then_some(&normalized["consensus"]),
        "research_history": if full_scope { filtered("research_history") } else { vec![] },
        "research_peers": if full_scope { rows(&normalized["research_peers"]) } else { &[] },
        "coverage": coverage,
    }))
}
