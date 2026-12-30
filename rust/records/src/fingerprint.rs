use crate::{V, array, items, json, number, round, scalar, snapshots, truth};
use std::path::Path;

fn features(r: &V) -> V {
    let metrics = &r["metrics"];
    let exposure = &r["exposure"];
    let signals = array(&r["signals"]);
    let term = &metrics["implied_volatility_term_structure"];
    let mut ivs = array(term).iter().filter_map(|row| number(&row["avg_iv"]));
    let slope = ivs
        .next()
        .zip(ivs.next_back())
        .map(|(a, b)| round(b - a, 6));
    let skew = &metrics["skew_by_expiration"][0];
    let mut tails = &metrics["tail_activity_by_expiration"];
    if !truth(tails) {
        tails = &metrics["kurtosis_by_expiration"]
    }
    let max_score = |k: &str| {
        array(tails)
            .iter()
            .filter_map(|row| number(&row[k]))
            .reduce(f64::max)
    };
    let sign = number(&exposure["total_gex_usd_per_pct"])
        .filter(|x| *x != 0.)
        .map(f64::signum);
    let flip = number(&exposure["gamma_flip_level"])
        .zip(number(&r["underlying_price"]))
        .filter(|(a, b)| *a != 0. && *b != 0.)
        .map(|(a, b)| round(a / b - 1., 6));
    let count = |side: &str| signals.iter().filter(|s| s["side"] == side).count() as f64;
    let risk = match r["summary"]["tail_risk"].as_str() {
        Some("normal") => Some(0.),
        Some("elevated") => Some(1.),
        Some("high") => Some(2.),
        _ => None,
    };
    let info = &r["options_intelligence"];
    let skew30 = &info["skew"]["constant_maturity"]["30"];
    let flow = &info["premium_flow"]["classifier_side"]["session"];
    // Preserve insertion order for stable tie-breaking in the top contributions.
    json!({
        "atm_iv_near": term[0]["atm_iv"],
        "term_slope": slope,
        "put_skew_near": skew["put_skew"],
        "call_skew_near": skew["call_skew"],
        "fat_tail_near": tails[0]["fat_tail_score"],
        "left_tail_score_max": max_score("left_tail_risk_score"),
        "right_tail_score_max": max_score("right_tail_risk_score"),
        "pcr_volume": metrics["put_call_volume_ratio"],
        "pcr_oi": metrics["put_call_open_interest_ratio"],
        "gex_sign": sign,
        "gamma_flip_distance": flip,
        "signals_total": signals.len() as f64,
        "signals_left_tail": count("left_tail"),
        "signals_right_tail": count("right_tail"),
        "tail_risk_level": risk,
        "rr25_30d": skew30["rr25"],
        "bf25_30d": skew30["bf25"],
        "ncp_session": flow["ncp_usd"],
        "npp_session": flow["npp_usd"],
        "forward_long_oi": info["forward_options"]["long_dated"]["total"]["open_interest"],
    })
}

pub(super) fn build(r: &V) -> V {
    let market = [&r["market"], &r["summary"]["market"]]
        .into_iter()
        .find(|v| truth(v))
        .map(scalar)
        .unwrap_or_else(|| "UNKNOWN".into());
    let id = if truth(&r["instrument_id"]) {
        r["instrument_id"].clone()
    } else {
        json!(format!("{market}:{}", scalar(&r["symbol"])))
    };
    json!({
        "schema_version": "options-fingerprint/2.0",
        "compatible_with": ["options-fingerprint/1.0"],
        "instrument_id": id,
        "as_of": r["timestamp"],
        "features": features(r),
    })
}

pub(super) fn history(root: &Path, symbol: &str) -> Result<Vec<V>, String> {
    let mut rows = Vec::new();
    snapshots(root, symbol, |name, report| {
        if let Ok(r) = report
            && r.is_object()
        {
            let mut fp = build(&r);
            fp["snapshot"] = json!(name);
            rows.push(fp);
        }
        Ok(())
    })?;
    Ok(rows)
}

fn values(rows: &[V], name: &str) -> Vec<f64> {
    rows.iter()
        .filter_map(|row| number(&row["features"][name]))
        .collect()
}

pub(super) fn context(rows: &[V]) -> V {
    let n = rows.len();
    if n < 5 {
        return json!({
            "status": "insufficient_history",
            "n_snapshots": n,
            "min_required": 5,
            "percentiles": {},
        });
    }
    let mut ranks = json!({});
    for (name, cur) in items(&rows[n - 1]["features"]) {
        let Some(current) = number(cur) else { continue };
        let data = values(rows, name);
        if data.len() >= 5 {
            let pct = data.iter().filter(|x| **x <= current).count() as f64 / data.len() as f64;
            ranks[name] = json!({"value": cur, "percentile": round(pct, 4), "n": data.len()});
        }
    }
    json!({"status": "ok", "n_snapshots": n, "percentiles": ranks})
}

pub(super) fn similar(rows: &[V], top: isize) -> V {
    let n = rows.len();
    if n < 10 {
        return json!({
            "status": "insufficient_history",
            "n_snapshots": n,
            "min_required": 10,
            "matches": [],
            "note": format!("快照僅 {n} 個(需 10+),請先以排程每日累積(scheduler.py)。"),
        });
    }
    let current = &rows[n - 1];
    let mut stats = vec![];
    for (name, cur) in items(&current["features"]) {
        let Some(value) = number(cur) else { continue };
        let data = values(rows, name);
        if data.len() < 2 {
            continue;
        }
        let mean = data.iter().sum::<f64>() / data.len() as f64;
        let std =
            (data.iter().map(|x| (x - mean).powi(2)).sum::<f64>() / (data.len() - 1) as f64).sqrt();
        if std > 0. {
            stats.push((name, mean, std, (value - mean) / std))
        }
    }
    let mut matches = vec![];
    for r in &rows[..n - 1] {
        let mut contributions = vec![];
        for &(name, mean, std, z) in &stats {
            if let Some(v) = number(&r["features"][name]) {
                contributions.push((name, (z - (v - mean) / std).powi(2)));
            }
        }
        if contributions.is_empty() {
            continue;
        }
        let distance = round(
            (contributions.iter().map(|(_, c)| c).sum::<f64>() / contributions.len() as f64).sqrt(),
            6,
        );
        contributions.sort_by(|a, b| b.1.total_cmp(&a.1));
        let names = contributions
            .iter()
            .take(3)
            .map(|(name, _)| name)
            .collect::<Vec<_>>();
        matches.push((
            distance,
            json!({
                "snapshot": r["snapshot"],
                "as_of": r["as_of"],
                "distance": distance,
                "most_divergent_features": names,
            }),
        ));
    }
    matches.sort_by(|a, b| a.0.total_cmp(&b.0));
    let limit = if top < 0 {
        matches.len().saturating_add_signed(top)
    } else {
        top as usize
    };
    let selected = matches
        .into_iter()
        .take(limit)
        .map(|(_, v)| v)
        .collect::<Vec<_>>();
    json!({
        "status": "ok",
        "n_snapshots": n,
        "current": current,
        "matches": selected,
        "note": "相似度只陳述結構接近的歷史時點,不構成後市推論;特徵以自身歷史 z-score 歸一。",
    })
}
