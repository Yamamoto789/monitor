//! Transport-independent public provider orchestration. Callers supply normalized rows.
//! Only the coordinator may update state, so late worker results cannot poison the cache.
use crate::core::*;
use chrono::TimeDelta;
use serde_json::{Value as V, json};
use std::{
    collections::HashMap,
    sync::{Arc, mpsc},
    thread,
    time::{Duration, Instant},
};

pub const FRED_SERIES: [&str; 18] = [
    "SOFR",
    "IORB",
    "EFFR",
    "TGCRRATE",
    "WALCL",
    "WRESBAL",
    "WDTGAL",
    "RRPONTSYD",
    "TLAACBW027SBOG",
    "DGS10",
    "DGS5",
    "DGS30",
    "DFII10",
    "T10YIE",
    "DGS2",
    "DTWEXBGS",
    "DCOILWTICO",
    "DEXJPUS",
];
const SOURCES: [&str; 6] = [
    "fred",
    "cboe_indices",
    "cboe_vx",
    "nyfed_srf",
    "japan_mof",
    "japan_boj",
];
const DEADLINE: &str = "macro global deadline exceeded";

fn has_data(rows: &V) -> bool {
    list(rows)
        .iter()
        .any(|r| r["status"] != NA && !r["value"].is_null())
}
pub fn mark_last_known_good(v: &mut V) {
    if v["status"] == OK && (v.get("series_id").is_some() || v.get("settlement").is_some()) {
        v["stale"] = json!(true);
        v["freshness_score"] = json!(
            num(&v["freshness_score"])
                .filter(|v| *v != 0.)
                .unwrap_or(25.)
                .min(25.)
        );
        v["provider_status"] = json!("LAST_KNOWN_GOOD");
        v["data_status"] = json!("STALE");
    }
    match v {
        V::Object(m) => m.values_mut().for_each(mark_last_known_good),
        V::Array(a) => a.iter_mut().for_each(mark_last_known_good),
        _ => {}
    }
}

fn fallback(id: &str) -> V {
    match id {
        "fred" => json!([{}, ["FRED: global deadline"]]),
        "nyfed_srf" => json!([]),
        "cboe_indices" => json!({"status": NA, "reason": "Cboe indices: macro global deadline"}),
        "cboe_vx" => json!({"status": NA, "reason": "Cboe VX: macro global deadline"}),
        "japan_mof" => {
            json!({"status": NA, "provider_health": {"errors": {"mof": "Macro global deadline"}}})
        }
        _ => json!({"status": NA, "provider_health": {"errors": {"boj": "Macro global deadline"}}}),
    }
}
#[derive(Default)]
struct State {
    last_good: Option<V>,
    success: Option<Time>,
    failure: Option<Time>,
    retry: Option<(Instant, Time)>,
    failures: u32,
}
impl State {
    fn blocked(&self) -> bool {
        self.retry.is_some_and(|(when, _)| Instant::now() < when)
    }
    fn failed(&mut self, id: &str, message: &str, blocked: bool) -> (V, V) {
        let t = now();
        if !blocked {
            self.failures = self.failures.saturating_add(1);
            self.failure = Some(t);
            if self.failures >= 2 {
                self.retry = Some((
                    Instant::now() + Duration::from_secs(60),
                    t + TimeDelta::seconds(60),
                ));
            }
        }
        let mut payload = self.last_good.clone().unwrap_or_else(|| fallback(id));
        let stale = self.last_good.is_some();
        if stale {
            mark_last_known_good(&mut payload)
        }
        let age = self
            .success
            .map(|old| (t - old).num_microseconds().unwrap_or_default() as f64 / 1e6);
        let health = json!({
            "provider": id,
            "status": if stale{"DEGRADED"}else{NA},
            "provider_status": if stale{"LAST_KNOWN_GOOD"}else{NA},
            "fetched_at": iso(t),
            "last_success": self.success.map(iso),
            "last_failure": self.failure.map(iso),
            "last_fetch_error": message,
            "circuit_state": if self.retry.is_some(){"OPEN"}else{"CLOSED"},
            "circuit_open": self.retry.is_some(),
            "retry_at": self.retry.map(|(_,t)|iso(t)),
            "last_known_good_age_seconds": age
        });
        (payload, health)
    }
    fn validate(&self, id: &str, payload: &mut V) -> Result<Vec<String>, String> {
        let mut warnings = vec![];
        if id == "fred" {
            warnings.extend(list(&payload[1]).iter().map(|x| s(x).to_owned()));
            if !fields(&payload[0]).any(|(_, r)| has_data(r)) {
                return Err(if warnings.is_empty() {
                    "No usable FRED observations".into()
                } else {
                    warnings.join("; ")
                });
            }
            if let Some(prior) = &self.last_good {
                for (key, rows) in fields(&prior[0]) {
                    if has_data(rows) && !has_data(&payload[0][key]) {
                        let mut stale = rows.clone();
                        mark_last_known_good(&mut stale);
                        payload[0][key] = stale;
                        warnings.push(format!("{key}: last known good"));
                    }
                }
            }
            payload[1] = json!(warnings);
        } else if id == "nyfed_srf" {
            if !has_data(payload) {
                return Err(format!("{id} has no observations"));
            }
        } else if fields(payload).next().is_none() || payload["status"] == NA {
            return Err(payload["reason"]
                .as_str()
                .filter(|x| !x.is_empty())
                .map(str::to_owned)
                .unwrap_or_else(|| format!("{id} unavailable")));
        } else if matches!(s(&payload["status"]), PART | "DEGRADED") {
            warnings.push(
                payload["reason"]
                    .as_str()
                    .filter(|x| !x.is_empty())
                    .unwrap_or("partial data")
                    .into(),
            )
        }
        Ok(warnings)
    }
    fn finish(&mut self, id: &str, mut payload: V) -> (V, V) {
        let warnings = match self.validate(id, &mut payload) {
            Ok(v) => v,
            Err(e) => return self.failed(id, &e, false),
        };
        let t = now();
        self.success = Some(t);
        self.failures = 0;
        self.retry = None;
        self.last_good = Some(payload.clone());
        let status = if warnings.is_empty() {
            "HEALTHY"
        } else {
            "DEGRADED"
        };
        let health = json!({
            "provider": id,
            "status": status,
            "provider_status": status,
            "fetched_at": iso(t),
            "last_success": iso(t),
            "last_failure": self.failure.map(iso),
            "last_fetch_error": (!warnings.is_empty()).then(||warnings.join("; ")),
            "circuit_state": "CLOSED",
            "circuit_open": false,
            "retry_at": null,
            "last_known_good_age_seconds": 0.0
        });
        (payload, health)
    }
}
fn cboe(indices: &V, vx: &V) -> V {
    let reasons = [indices, vx]
        .iter()
        .filter_map(|v| v["reason"].as_str())
        .filter(|s| !s.is_empty())
        .collect::<Vec<_>>();
    let (a, b) = (indices["status"] == OK, vx["status"] == OK);
    json!({
        "status": status(a&&b,a||b),
        "reason": (!reasons.is_empty()).then(||reasons.join("; ")),
        "vix": list(&indices["vix"]),
        "vix3m": list(&indices["vix3m"]),
        "vx_contracts": list(&vx["vx_contracts"]),
        "historical_roll_rule": pick(&vx["historical_roll_rule"],&json!("UNAVAILABLE_NOT_INFERRED")),
        "move": {"status": NA, "reason": "Licensed MOVE provider not configured"}
    })
}
fn japan(mof: &V, boj: &V) -> V {
    let mut result = json!({});
    let mut count = 0;
    for key in ["boj_policy", "tonar", "jp2y", "jp5y", "jp10y", "jp30y"] {
        let x = if key.starts_with("jp") {
            &mof[key]
        } else {
            &boj[key]
        };
        if list(x).iter().any(|v| v["status"] == OK) {
            count += 1
        }
        result[key] = if x.is_null() { json!([]) } else { x.clone() };
    }
    let mut errors = json!({});
    for (provider, data) in [("mof", mof), ("boj", boj)] {
        for (key, msg) in fields(&data["provider_health"]["errors"]) {
            errors[format!("{provider}.{key}")] = msg.clone()
        }
    }
    let health = if count == 6 && fields(&errors).next().is_none() {
        OK
    } else if count > 0 {
        PART
    } else {
        "ERROR"
    };
    result["status"] = json!(status(count == 6, count > 0));
    result["provider_health"] = json!({
        "status": health,
        "available_series": count,
        "configured_series": 6,
        "errors": errors
    });
    result
}
fn aggregate_health(name: &str, keys: [&str; 2], health: &V, payload: &V) -> V {
    let pair = keys.map(|id| &health[id]);
    let newest = |key: &str| pair.iter().filter_map(|v| v[key].as_str()).max();
    let mut errors = pair
        .iter()
        .filter_map(|v| v["last_fetch_error"].as_str())
        .filter(|x| !x.is_empty())
        .collect::<Vec<_>>();
    let state = if name == "japan_rates" {
        if payload["status"] == OK && errors.is_empty() {
            "HEALTHY"
        } else if payload["status"] == NA {
            NA
        } else {
            "DEGRADED"
        }
    } else if pair.iter().all(|v| v["status"] == "HEALTHY") {
        "HEALTHY"
    } else if pair
        .iter()
        .any(|v| matches!(s(&v["status"]), "HEALTHY" | "DEGRADED"))
    {
        "DEGRADED"
    } else {
        NA
    };
    errors.extend(fields(&payload["provider_health"]["errors"]).filter_map(|(_, v)| v.as_str()));
    let open = pair.iter().any(|v| v["circuit_open"] == true);
    json!({
        "provider": name,
        "status": state,
        "provider_status": payload["status"],
        "fetched_at": iso(now()),
        "last_success": newest("last_success"),
        "last_failure": newest("last_failure"),
        "last_fetch_error": (!errors.is_empty()).then(||errors.join("; ")),
        "circuit_state": if open{"OPEN"}else{"CLOSED"},
        "circuit_open": open,
        "retry_at": newest("retry_at"),
        "subproviders": {(keys[0]): pair[0], (keys[1]): pair[1]}
    })
}

/// Fetch FRED series in parallel through an injected transport. Each callback receives
/// the observation start date and budget. Failures are carried as explicit warnings.
pub fn fred_series<F>(budget: Duration, fetch: F) -> V
where
    F: Fn(&'static str, chrono::NaiveDate, Duration) -> Result<V, String> + Send + Sync + 'static,
{
    let start = now().date_naive() - TimeDelta::days(3650);
    let mut rows = json!({});
    let mut errors = vec![];
    let mut outcomes = parallel(&FRED_SERIES, budget, move |id| fetch(id, start, budget));
    for key in FRED_SERIES {
        match outcomes.remove(key) {
            Some(Ok(v)) if has_data(&v) => {
                rows[key] = v;
                continue;
            }
            Some(Ok(_)) => errors.push(format!("{key}: FRED returned no usable observations")),
            Some(Err(e)) => errors.push(format!("{key}: {e}")),
            None => errors.push(format!("{key}: provider deadline")),
        }
        rows[key] = json!([]);
    }
    json!([rows, errors])
}
fn parallel<F>(
    ids: &[&'static str],
    budget: Duration,
    fetch: F,
) -> HashMap<&'static str, Result<V, String>>
where
    F: Fn(&'static str) -> Result<V, String> + Send + Sync + 'static,
{
    let start = Instant::now();
    let (tx, rx) = mpsc::channel();
    let fetch = Arc::new(fetch);
    for &id in ids {
        let (tx, f) = (tx.clone(), Arc::clone(&fetch));
        thread::spawn(move || {
            if start.elapsed() >= budget {
                return;
            }
            let payload = f(id);
            if start.elapsed() < budget {
                let _ = tx.send((id, payload));
            }
        });
    }
    drop(tx);
    let mut results = HashMap::new();
    while let Ok((id, payload)) = rx.recv_timeout(budget.saturating_sub(start.elapsed())) {
        results.insert(id, payload);
    }
    results
}

/// Reuse between calls to retain last successful rows and the per-source 60s circuit.
/// Exclusive borrowing permits one half-open probe. Dropped responses cannot update it.
#[derive(Default)]
pub struct ProviderPool {
    states: HashMap<&'static str, State>,
}
impl ProviderPool {
    /// Returns the normalized input for build_macro_snapshot. FRED supplies
    /// [series, warnings], NY Fed supplies rows, the other four providers supply objects.
    pub fn collect<F>(&mut self, as_of: &str, timeout: Duration, budget: Duration, fetch: F) -> V
    where
        F: Fn(&'static str, Duration) -> Result<V, String> + Send + Sync + 'static,
    {
        let ids = SOURCES
            .into_iter()
            .filter(|id| !self.states.get(id).is_some_and(State::blocked))
            .collect::<Vec<_>>();
        let mut results = parallel(&ids, budget, move |id| {
            fetch(
                id,
                if id == "fred" {
                    timeout.min(budget.mul_f64(0.8))
                } else {
                    timeout
                },
            )
        });
        let mut payloads = json!({});
        let mut health = json!({});
        let mut warnings = vec![];
        for id in SOURCES {
            let state = self.states.entry(id).or_default();
            let (value, diag) = if !ids.contains(&id) {
                state.failed(id, "provider circuit breaker open", true)
            } else {
                match results.remove(id) {
                    Some(Ok(v)) => state.finish(id, v),
                    Some(Err(e)) => state.failed(id, &e, false),
                    None => {
                        warnings.push(json!(format!("{id}: {DEADLINE}")));
                        state.failed(id, DEADLINE, false)
                    }
                }
            };
            payloads[id] = value;
            health[id] = diag;
        }
        let vol = cboe(&payloads["cboe_indices"], &payloads["cboe_vx"]);
        let jp = japan(&payloads["japan_mof"], &payloads["japan_boj"]);
        health["cboe_volatility"] = aggregate_health(
            "cboe_volatility",
            ["cboe_indices", "cboe_vx"],
            &health,
            &vol,
        );
        health["japan_rates"] =
            aggregate_health("japan_rates", ["japan_mof", "japan_boj"], &health, &jp);
        warnings.extend(list(&payloads["fred"][1]).iter().cloned());
        if vol["reason"].is_string() {
            warnings.push(vol["reason"].clone())
        }
        json!({
            "as_of": as_of,
            "series": payloads["fred"][0],
            "srf_rows": payloads["nyfed_srf"],
            "volatility": vol,
            "japan": jp,
            "provider_health": health,
            "warnings": warnings
        })
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    fn fred(value: f64) -> V {
        json!([{"SOFR":[{"status":OK,"series_id":"SOFR","value":value,"freshness_score":95}],"IORB":[{"status":OK,"series_id":"IORB","value":1}]},[]])
    }
    #[test]
    fn stale_fallback_circuit_and_recovery() {
        let mut state = State::default();
        let (_, diag) = state.finish("fred", fred(5.));
        assert_eq!(diag["status"], "HEALTHY");
        let mut partial = fred(7.);
        partial[0]["IORB"] = json!([]);
        let (rows, diag) = state.finish("fred", partial);
        assert_eq!(diag["last_fetch_error"], "IORB: last known good");
        assert_eq!(rows[0]["IORB"][0]["provider_status"], "LAST_KNOWN_GOOD");
        assert_eq!(rows[0]["SOFR"][0]["value"], 7.);
        let (stale, diag) = state.failed("fred", "timeout", false);
        assert_eq!(diag["circuit_open"], false);
        assert_eq!(stale[0]["SOFR"][0]["freshness_score"], 25.);
        assert_eq!(
            state.last_good.as_ref().unwrap()[0]["SOFR"][0]["freshness_score"],
            95
        );
        let (_, diag) = state.failed("fred", "timeout", false);
        assert_eq!(diag["circuit_open"], true);
        assert!(state.blocked());
        let (_, blocked) = state.failed("fred", "provider circuit breaker open", true);
        assert_eq!(diag["retry_at"], blocked["retry_at"]);
        state.retry = Some((Instant::now(), now()));
        assert!(!state.blocked());
        let (_, healthy) = state.finish("fred", fred(6.));
        assert_eq!(healthy["circuit_state"], "CLOSED");
        assert!(healthy["last_failure"].is_string());
        assert_eq!(state.failures, 0);
    }
    #[test]
    fn zero_budget_cannot_install_late_data() {
        let mut pool = ProviderPool::default();
        let out = pool.collect(
            "2026-12-30",
            Duration::from_secs(5),
            Duration::ZERO,
            |_, _| Ok(fred(5.)),
        );
        assert_eq!(out["provider_health"]["fred"]["last_fetch_error"], DEADLINE);
        assert!(pool.states.values().all(|v| v.last_good.is_none()));
        assert_eq!(out["provider_health"]["japan_rates"]["status"], NA);
        assert_eq!(out["provider_health"]["cboe_volatility"]["status"], NA);
        assert_eq!(list(&out["warnings"]).len(), 8);
    }
    #[test]
    fn per_series_fred_partial_failures() {
        let result = fred_series(Duration::from_secs(5), |key, _, _| match key {
            "SOFR" => Err("offline".into()),
            "DGS10" => Ok(json!([])),
            _ => Ok(json!([{"status":OK,"value":1}])),
        });
        assert_eq!(list(&result[1]).len(), 2);
        assert_eq!(list(&result[0]["SOFR"]).len(), 0);
        assert_eq!(list(&result[0]["IORB"]).len(), 1);
    }
}
