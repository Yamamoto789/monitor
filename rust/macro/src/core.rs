//! Publication-time filtering and shared statistical contracts.
use chrono::{DateTime, FixedOffset, NaiveDate, NaiveDateTime, SecondsFormat};
use serde_json::{Map, Value as V, json};
use std::collections::{BTreeMap, BTreeSet, HashMap};
use std::sync::LazyLock;
pub type Time = DateTime<FixedOffset>;
pub type Series = HashMap<String, Vec<V>>;
pub const NA: &str = "UNAVAILABLE";
pub const OK: &str = "AVAILABLE";
pub const PART: &str = "PARTIAL";
pub const HEURISTIC: &str = "HEURISTIC_UNCALIBRATED";

pub fn list(x: &V) -> &[V] {
    x.as_array().map(Vec::as_slice).unwrap_or_default()
}
pub fn fields(x: &V) -> impl Iterator<Item = (&String, &V)> {
    x.as_object().into_iter().flatten()
}
pub fn extend(mut base: V, other: V) -> V {
    if let V::Object(m) = other {
        base.as_object_mut().unwrap().extend(m);
    }
    base
}
pub fn s(x: &V) -> &str {
    x.as_str().unwrap_or_default()
}
pub fn num(x: &V) -> Option<f64> {
    x.as_f64()
        .or_else(|| s(x).parse().ok())
        .filter(|x| x.is_finite())
}
pub fn f(x: &V) -> f64 {
    num(x).unwrap_or_default()
}
pub fn n(x: &V) -> usize {
    x.as_u64().unwrap_or_default() as usize
}
pub fn pick<'a>(x: &'a V, y: &'a V) -> &'a V {
    if x.is_null() || x == "" { y } else { x }
}
pub fn time(x: &V) -> &V {
    pick(&x["available_at"], &x["published_at"])
}
pub fn quality_label(x: &V) -> &V {
    pick(
        &x["publication_quality"],
        &x["metadata"]["publication_quality"],
    )
}
pub fn iso(t: Time) -> String {
    t.to_rfc3339_opts(
        if t.timestamp_subsec_micros() == 0 {
            SecondsFormat::Secs
        } else {
            SecondsFormat::Micros
        },
        false,
    )
}
pub fn now() -> Time {
    chrono::Utc::now().fixed_offset()
}
pub fn timestamp(input: &str) -> Result<Time, String> {
    let input = input.trim();
    let err = || format!("Invalid market timestamp: {input}");
    if input.len() == 10 {
        return Ok(input
            .parse::<NaiveDate>()
            .map_err(|_| err())?
            .and_hms_micro_opt(23, 59, 59, 999999)
            .unwrap()
            .and_utc()
            .fixed_offset());
    }
    let text = input.replace(' ', "T");
    if let Ok(t) = DateTime::parse_from_rfc3339(&text) {
        return Ok(t);
    }
    for fmt in ["%Y-%m-%dT%H:%M:%S%.f", "%Y-%m-%dT%H:%M"] {
        if let Ok(t) = DateTime::parse_from_str(&text, &format!("{fmt}%#z")) {
            return Ok(t);
        }
        if let Ok(t) = NaiveDateTime::parse_from_str(&text, fmt) {
            return Ok(t.and_utc().fixed_offset());
        }
    }
    Err(err())
}
pub fn pit(input: &V, cutoff: Time) -> Result<Vec<V>, String> {
    let mut out = Vec::new();
    for x in list(input) {
        let available = s(time(x));
        if x["status"] != OK || available.trim().is_empty() {
            continue;
        }
        let t = timestamp(available)?;
        if t > cutoff {
            continue;
        }
        if num(&x["value"]).is_none() {
            return Err(format!(
                "Missing or invalid value for {}",
                s(&x["series_id"])
            ));
        }
        let mut r = x.clone();
        if let Some(days) = num(&r["metadata"]["fresh_days"])
            && !s(&r["published_at"]).is_empty()
        {
            let age =
                (cutoff.date_naive() - timestamp(s(&r["published_at"]))?.date_naive()).num_days();
            let fallback = r["provider_status"] == "LAST_KNOWN_GOOD";
            r["age_days"] = json!(age);
            r["stale"] = json!(fallback || age > days as i64);
            r.as_object_mut().unwrap().remove("freshness_score");
            let score = fresh_score(&r);
            r["freshness_score"] = if fallback {
                json!(score.unwrap_or_default().min(25.))
            } else {
                json!(score)
            };
        }
        out.push((t, r))
    }
    out.sort_by(|(t, a), (u, b)| {
        s(&a["observation_date"])
            .cmp(s(&b["observation_date"]))
            .then(t.cmp(u))
    });
    Ok(out.into_iter().map(|(_, v)| v).collect())
}
pub fn rows<'a>(data: &'a Series, key: &str) -> &'a [V] {
    data.get(key).map(Vec::as_slice).unwrap_or_default()
}
pub fn last(r: &[V]) -> &V {
    r.last().unwrap_or(&V::Null)
}
pub fn day(r: &V) -> &str {
    s(&r["observation_date"])
}
pub fn by_date(rows: &[V]) -> BTreeMap<&str, &V> {
    rows.iter().map(|r| (day(r), r)).collect()
}
pub fn paired<'a>(a: &'a [V], b: &'a [V]) -> Vec<(&'a V, &'a V)> {
    let right = by_date(b);
    by_date(a)
        .into_iter()
        .filter_map(|(d, l)| right.get(d).map(|&r| (l, r)))
        .collect()
}
pub fn value(r: &V) -> f64 {
    f(&r["value"])
}
pub fn values(r: &[V]) -> Vec<f64> {
    r.iter().map(value).collect()
}
pub fn tail(a: &[f64], size: usize) -> &[f64] {
    &a[a.len().saturating_sub(size)..]
}
pub fn change(a: &[f64], h: usize) -> Option<f64> {
    (a.len() > h).then(|| a[a.len() - 1] - a[a.len() - 1 - h])
}
pub fn pct(a: &[f64], h: usize) -> Option<f64> {
    (a.len() > h && a[a.len() - 1 - h] != 0.).then(|| a[a.len() - 1] / a[a.len() - 1 - h] - 1.)
}
pub fn differences(a: &[f64], h: usize, scale: f64) -> Vec<f64> {
    a.iter()
        .skip(h)
        .zip(a)
        .map(|(x, y)| (x - y) * scale)
        .collect()
}
// Compensated summation prevents cancellation when the shocks straddle zero.
fn compensated(xs: impl IntoIterator<Item = f64>) -> (f64, f64) {
    let (mut acc, mut residual) = (0f64, 0.);
    for x in xs {
        let y = acc + x;
        residual += if acc.abs() >= x.abs() {
            (acc - y) + x
        } else {
            (x - y) + acc
        };
        acc = y
    }
    (acc, residual)
}
pub fn sum(xs: impl IntoIterator<Item = f64>) -> f64 {
    let (acc, residual) = compensated(xs);
    acc + residual
}
// Divide before dropping the compensation. Rounding the sum first can move
// the mean by a full ULP, enough to change a nearly constant spread's z-score.
fn divided_sum(xs: impl IntoIterator<Item = f64>, count: usize) -> f64 {
    let (high, low) = compensated(xs);
    let d = count as f64;
    let q = (high + low) / d;
    q + ((-q).mul_add(d, high) + low) / d
}
pub fn mean(a: &[f64]) -> Option<f64> {
    (!a.is_empty()).then(|| divided_sum(a.iter().copied(), a.len()))
}
pub fn average(xs: impl Iterator<Item = f64>) -> Option<f64> {
    mean(&xs.collect::<Vec<_>>())
}
fn stddev(a: &[f64]) -> f64 {
    if a.len() < 2 {
        return 0.;
    }
    let origin = a[0];
    let offset = divided_sum(a.iter().map(|v| v - origin), a.len());
    divided_sum(a.iter().map(|v| ((v - origin) - offset).powi(2)), a.len()).sqrt()
}
pub fn z(x: f64, a: &[f64]) -> f64 {
    let sd = stddev(a);
    if sd == 0. {
        0.
    } else {
        (x - mean(a).unwrap()) / sd
    }
}
pub fn rank(x: f64, a: &[f64]) -> f64 {
    let mut count = 0;
    for &v in a {
        count += if v < x {
            2
        } else if v == x {
            1
        } else {
            0
        }
    }
    100. * (count as f64 / (2 * a.len()) as f64)
}
pub fn rv(a: &[f64], window: usize, annual: f64) -> Result<Vec<f64>, String> {
    if a.len() <= window {
        return Ok(vec![]);
    }
    if window == 0 || a.iter().any(|v| *v <= 0.) {
        return Err("Log returns require positive observations and window".into());
    }
    let returns = a.windows(2).map(|p| (p[1] / p[0]).ln()).collect::<Vec<_>>();
    Ok(returns
        .windows(window)
        .map(|r| stddev(r) * annual.sqrt())
        .collect())
}
pub fn direction(x: Option<f64>) -> &'static str {
    match x {
        None => NA,
        Some(v) if v > 0. => "RISING",
        Some(v) if v < 0. => "FALLING",
        _ => "STABLE",
    }
}
pub fn trend(x: Option<f64>, up: f64, down: f64) -> &'static str {
    match x {
        None => NA,
        Some(v) if v >= up => "RISING",
        Some(v) if v <= down => "FALLING",
        _ => "STABLE",
    }
}
pub fn level(score: Option<f64>) -> &'static str {
    match score {
        None => NA,
        Some(v) if v < 25. => "LOW",
        Some(v) if v < 50. => "MEDIUM",
        Some(v) if v < 75. => "HIGH",
        _ => "EXTREME",
    }
}
pub fn status(full: bool, some: bool) -> &'static str {
    if full {
        OK
    } else if some {
        PART
    } else {
        NA
    }
}
pub fn weighted(scores: &V, w: &V) -> (Option<f64>, V) {
    let available = fields(scores)
        .filter_map(|(k, v)| Some((k, num(v)?, num(&w[k])?)))
        .collect::<Vec<_>>();
    let denom = sum(available.iter().map(|t| t.2));
    let score = (denom != 0.).then(|| sum(available.iter().map(|t| t.1 * t.2)) / denom);
    let mut effective = Map::new();
    if denom != 0. {
        for &(k, _, weight) in &available {
            effective.insert(k.clone(), json!(weight / denom));
        }
    }
    let names = available.iter().map(|t| t.0).collect::<BTreeSet<_>>();
    let missing = fields(w)
        .map(|(k, _)| k)
        .filter(|k| !names.contains(k))
        .collect::<Vec<_>>();
    (
        score,
        json!({
            "configured_weights": w,
            "effective_weights": effective,
            "available_components": names,
            "missing_components": missing
        }),
    )
}

fn fresh_score(x: &V) -> Option<f64> {
    if let Some(v) = pick(&x["freshness_score"], &x["metadata"]["freshness_score"]).as_f64() {
        return Some(v.clamp(0., 100.));
    }
    let age = x["age_days"].as_f64()?;
    if let Some(days) = x["metadata"]["fresh_days"].as_f64().filter(|d| *d > 0.) {
        return Some((100. - 50. * (age - days) / days).clamp(0., 100.));
    }
    (age == 0. && x["stale"] == false).then_some(100.)
}
pub fn fresh_status(x: Option<f64>) -> &'static str {
    match x {
        None => NA,
        Some(v) if v >= 80. => "FRESH",
        Some(v) if v >= 50. => "WARNING",
        _ => "STALE",
    }
}
pub fn extremes(items: impl Iterator<Item = V>) -> (V, V) {
    let (mut best, mut worst) = (V::Null, V::Null);
    for x in items {
        if let Some(v) = num(&x["score"]) {
            if best.is_null() || v > f(&best["score"]) {
                best = x.clone()
            }
            if worst.is_null() || v < f(&worst["score"]) {
                worst = x
            }
        }
    }
    (best, worst)
}
pub fn quality(obs: &[&V], expected: &[&str], weights: &V) -> V {
    let rows = obs
        .iter()
        .copied()
        .filter(|r| r["status"] == OK)
        .collect::<Vec<_>>();
    let ids = rows
        .iter()
        .map(|r| s(&r["series_id"]))
        .filter(|k| !k.is_empty())
        .collect::<BTreeSet<_>>();
    let missing = expected
        .iter()
        .filter(|k| !ids.contains(**k))
        .collect::<Vec<_>>();
    let scored = rows
        .iter()
        .filter_map(|&x| Some((x, fresh_score(x)?)))
        .collect::<Vec<_>>();
    let stale = scored
        .iter()
        .filter(|t| t.1 < 50.)
        .map(|(r, _)| s(&r["series_id"]))
        .filter(|k| !k.is_empty())
        .collect::<BTreeSet<_>>();
    let score = average(scored.iter().map(|t| t.1));
    let (best, worst) = extremes(scored.iter().map(|(x, v)| {
        json!({
            "series_id": x["series_id"],
            "score": v,
            "age_days": x["age_days"],
            "available_at": time(x)
        })
    }));
    let quality = average(
        rows.iter()
            .map(|r| num(&weights[s(&r["quality"])]).unwrap_or_else(|| f(&weights["unknown"]))),
    )
    .map(|v| v * 100.);
    let count = expected.len() - missing.len();
    let complete = if expected.is_empty() {
        0.
    } else {
        count as f64 / expected.len() as f64
    };
    json!({
        "availability": status(complete==1.,!rows.is_empty()),
        "completeness": complete*100.,
        "source_quality_score": quality,
        "freshness": {
            "status": fresh_status(score),
            "score": score,
            "stale": score.map(|v|v<50.),
            "freshest_input": best,
            "stalest_input": worst
        },
        "input_counts": {
            "expected": expected.len(),
            "available": count,
            "missing": missing.len(),
            "stale": stale.len()
        },
        "missing_inputs": missing,
        "stale_inputs": stale
    })
}
pub fn method(key: &str) -> V {
    static CATALOG: LazyLock<V> =
        LazyLock::new(|| serde_json::from_str(include_str!("methodology.json")).unwrap());
    let mut m = CATALOG[key].clone();
    let version = match key {
        "build_macro_snapshot" => "macro-composite-methodology/2.0",
        "fx" | "funding" | "duration" | "volatility" | "resonance" | "calculate_yen_carry" => {
            "yen-carry-methodology/3.0"
        }
        _ => "macro-methodology/2.0",
    };
    m["methodology_version"] = json!(version);
    for item in m["formulae"].as_array_mut().unwrap() {
        let id = s(&item["id"]).to_owned();
        item["explanation_zh"] = json!(format!("{id} 的後端實際計算式。"));
        item["explanation_en"] = json!(format!("Backend runtime calculation for {id}."));
        item["assumptions"] = json!([]);
        item["limitations"] = json!([]);
        item["source_fields"] = item["series"].clone();
        item["methodology_version"] = json!(version);
    }
    m
}
pub fn component(
    id: &str,
    score: Option<f64>,
    dir: &str,
    metrics: V,
    obs: &[&V],
    assumptions: &[&str],
    limitations: &[&str],
) -> V {
    let name = match id {
        "funding_stress" => "Funding Stress",
        "reserve_scarcity" => "Reserve Scarcity",
        "fed_liquidity_proxy" => "Fed Balance Sheet Liquidity Proxy",
        "volatility_term" => "Volatility Term Stress",
        "rates_stress" => "Rate / Real Yield Stress",
        "dollar_stress" => "Dollar Stress",
        "inflation_context" => "Oil / Inflation Context",
        _ => unreachable!(),
    };
    let m = method(id);
    let expected = list(&m["formulae"])
        .iter()
        .flat_map(|f| list(&f["series"]))
        .map(s)
        .collect::<BTreeSet<_>>()
        .into_iter()
        .collect::<Vec<_>>();
    let mut q = quality(
        obs,
        &expected,
        &json!({
            "official_public": 1.0,
            "official_public_close": 1.0,
            "official_public_settlement": 1.0,
            "official_public_proxy": 0.85,
            "official_public_current_vintage_release_lag_approximation": 0.8,
            "licensed": 0.9,
            "modeled": 0.6,
            "unknown": 0.5
        }),
    );
    let latest = obs
        .iter()
        .copied()
        .rev()
        .filter(|r| r["status"] == OK && !s(time(r)).is_empty())
        .max_by_key(|r| timestamp(s(time(r))).ok())
        .unwrap_or(&V::Null);
    let units = obs
        .iter()
        .map(|x| s(&x["units"]))
        .filter(|x| !x.is_empty())
        .collect::<BTreeSet<_>>();
    q["freshness"]["age_days"] = latest["age_days"].clone();
    q["source_quality"] = q
        .as_object_mut()
        .unwrap()
        .remove("source_quality_score")
        .unwrap();
    q["availability"] = json!(status(
        score.is_some() && q["completeness"] == 100.,
        score.is_some()
    ));
    extend(
        q,
        json!({
            "id": id,
            "name": name,
            "status": if score.is_some(){OK}else{NA},
            "score": score,
            "level": level(score),
            "direction": dir,
            "metrics": metrics,
            "observation_date": latest["observation_date"],
            "published_at": latest["published_at"],
            "available_at": time(latest),
            "publication_quality": if latest.is_null(){json!("UNKNOWN")}else{quality_label(latest).clone()},
            "publication_policy": latest["metadata"]["publication_policy"],
            "source": latest["source"],
            "source_url": latest["source_url"],
            "frequency": latest["frequency"],
            "units": units,
            "assumptions": assumptions,
            "limitations": limitations,
            "heuristic_status": if score.is_some(){HEURISTIC}else{"NOT_SCORED"},
            "methodology": m,
            "unavailable_is_not_neutral": true
        }),
    )
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn mean_preserves_residual_through_division() {
        // A rounded intermediate sum loses the information needed for this tie.
        let mut observations = [1.0_f64; 21];
        observations[11..].fill(1.0000000000000002);
        assert_eq!(sum(observations) / 21.0, 1.0000000000000002);
        assert_eq!(mean(&observations), Some(1.0));
        assert_eq!(average(observations.into_iter()), Some(1.0));
    }
}
