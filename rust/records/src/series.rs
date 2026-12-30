use crate::{
    Output, V, array, config, contracts, items, json, migration, number, round, scalar, snapshots,
};
use std::path::Path;

fn zone(v: &V) -> Option<(f64, f64)> {
    let s = scalar(v);
    let mut pieces = s.split('-');
    let first = pieces.next()?.trim().parse::<f64>().ok()?;
    let last = match pieces.next_back() {
        Some(s) => s.trim().parse().ok()?,
        None => first,
    };
    Some((first.min(last), first.max(last)))
}

fn same_signal(a: &V, b: &V) -> bool {
    if ["expiration", "type", "side"]
        .iter()
        .any(|k| a[*k] != b[*k])
    {
        return false;
    }
    let (x, y) = (&a["strike_zone"], &b["strike_zone"]);
    match (zone(x), zone(y)) {
        (Some((lo, hi)), Some((from, to))) => lo <= to && from <= hi,
        _ => x == y,
    }
}

fn unmatched<'a>(a: &'a V, b: &V) -> Vec<&'a V> {
    array(&a["signals"])
        .iter()
        .filter(|v| !array(&b["signals"]).iter().any(|u| same_signal(u, v)))
        .collect()
}

fn median(mut values: Vec<f64>) -> Option<f64> {
    if values.is_empty() {
        return None;
    }
    values.sort_by(f64::total_cmp);
    let middle = values.len() / 2;
    Some(if values.len().is_multiple_of(2) {
        (values[middle - 1] + values[middle]) / 2.
    } else {
        values[middle]
    })
}

fn spread(r: &V) -> Option<f64> {
    let mut all = vec![];
    for (_, row) in items(&r["matrix"]["values"]["relative_spread_width"]) {
        for (_, cell) in items(row) {
            all.extend(
                items(cell)
                    .filter_map(|(_, v)| number(v))
                    .filter(|v| *v >= 0.),
            )
        }
    }
    median(all)
}

fn mean(values: &[f64]) -> f64 {
    let origin = values[0];
    origin + values.iter().map(|v| v - origin).sum::<f64>() / values.len() as f64
}

fn stdev(values: &[f64]) -> Option<f64> {
    if values.len() < 2 {
        return None;
    }
    let avg = mean(values);
    Some((values.iter().map(|v| (v - avg).powi(2)).sum::<f64>() / (values.len() - 1) as f64).sqrt())
}

fn liquidity(values: &[f64], minimum: usize, threshold: f64) -> V {
    if values.len() <= minimum.max(1) {
        return json!({
            "status": "insufficient_history",
            "history_points": values.len().saturating_sub(1),
            "current_median_relative_spread": values.last(),
            "robust_z_score": null,
            "deteriorating": null,
        });
    }
    let (&current, history) = values.split_last().unwrap();
    let baseline = median(history.to_vec()).unwrap();
    let mad = median(history.iter().map(|v| (v - baseline).abs()).collect()).unwrap();
    let z = if mad > 0. {
        Some(0.67448975 * (current - baseline) / mad)
    } else {
        stdev(history)
            .filter(|s| *s > 0.)
            .map(|s| (current - mean(history)) / s)
    };
    json!({
        "status": if z.is_some(){"available"}else{"flat_baseline"},
        "history_points": history.len(),
        "current_median_relative_spread": current,
        "baseline_median_relative_spread": round(baseline, 6),
        "absolute_change": round(current-baseline, 6),
        "robust_z_score": z.map(|v| round(v, 6)),
        "z_threshold": threshold,
        "deteriorating": z.map_or(current>baseline,|v|v>=threshold),
    })
}

fn streak(values: &[f64]) -> (&'static str, usize) {
    let changes = values.windows(2).rev().map(|w| w[1] - w[0]);
    let Some(last) = changes.clone().next().filter(|v| *v != 0.) else {
        return ("flat", 0);
    };
    let length = changes
        .take_while(|v| *v != 0. && (*v > 0.) == (last > 0.))
        .count();
    (if last > 0. { "up" } else { "down" }, length)
}

fn grouped(value: f64, precision: usize) -> String {
    let s = format!("{value:.precision$}");
    let (whole, fraction) = s.split_at(s.find('.').unwrap_or(s.len()));
    let mut result = String::new();
    for (i, ch) in whole.chars().enumerate() {
        if i > 0 && (whole.len() - i).is_multiple_of(3) && !result.ends_with('-') {
            result.push(',')
        }
        result.push(ch)
    }
    result.push_str(fraction);
    result
}

struct Entry {
    run: String,
    result: V,
    points: [Option<f64>; 4],
}

const TRENDS: [(&str, &str); 4] = [
    ("front_atm_iv", "近月 ATM IV"),
    ("far_put_skew", "遠月 put skew"),
    ("deep_otm_put_oi", "遠虛值 Put 總持倉"),
    ("median_relative_spread", "期權鏈中位相對價差"),
];

fn collect(root: &Path, symbol: &str, max: usize, deep: f64) -> Result<Vec<Entry>, String> {
    let mut entries = std::collections::VecDeque::<Entry>::new();
    snapshots(root, symbol, |run, report| {
        let result = report?;
        if !result.is_object() {
            return Err("snapshot must be a JSON object".into());
        }
        let metrics = &result["metrics"];
        let points = [
            number(&metrics["implied_volatility_term_structure"][0]["atm_iv"]),
            array(&metrics["skew_by_expiration"])
                .last()
                .and_then(|r| number(&r["put_skew"])),
            contracts::deep_puts(&result, deep),
            spread(&result),
        ]
        .map(|v| v.map(|x| round(x, 6)));
        // Only the last two full matrices participate in the contract diff.
        if entries.len() >= 2 {
            let index = entries.len() - 2;
            let older = &mut entries[index].result;
            if let Some(map) = older.as_object_mut() {
                map.retain(|k, _| matches!(k.as_str(), "exposure" | "timestamp"))
            }
        }
        entries.push_back(Entry {
            run,
            result,
            points,
        });
        if max > 0 && entries.len() > max {
            entries.pop_front();
        }
        Ok(())
    })?;
    Ok(entries.into())
}

pub(super) fn analyze(root: &Path, symbol: &str) -> Output {
    let params = config(root, "timeseries_params.json")?;
    let count = |key: &str, default: usize| params[key].as_u64().map_or(default, |x| x as usize);
    let deep = number(&params["deep_otm_moneyness"]).unwrap_or(0.20);
    let entries = collect(root, symbol, count("max_snapshots", 30), deep)?;
    let n = entries.len();
    if n < 2 {
        return Ok(json!({
            "symbol": symbol,
            "snapshots_used": n,
            "opex_migration": {
                "status": "insufficient_history",
                "reason": "OPEX／期限遷移至少需要 2 份使用相同 Dealer model 的快照。"
            },
            "opex_migration_history": [],
            "description": format!("目前只有 {n} 份快照，時間序列比對至少需要 2 份。用 --live {symbol} --snapshot（或 --scan）定期累積後再跑 --diff。"),
        }));
    }
    let first = &entries[0].run;
    let last = &entries[n - 1].run;
    let (old, new) = (&entries[n - 2].result, &entries[n - 1].result);
    let added = unmatched(new, old);
    let resolved = unmatched(old, new);
    let cal = config(root, "market_holidays.json")?;
    let oi = contracts::changes(old, new, count("top_oi_changes", 10), deep, &cal);
    let mut parts = vec![format!("共比對 {n} 份快照（{first} ~ {last}）")];
    if added.is_empty() {
        parts.push("沒有新出現的訊號".into())
    } else {
        let heads = added
            .iter()
            .take(3)
            .map(|s| {
                format!(
                    "{} {} {}",
                    scalar(&s["expiration"]),
                    scalar(&s["strike_zone"]),
                    scalar(&s["type"])
                )
            })
            .collect::<Vec<_>>()
            .join("、");
        parts.push(format!(
            "新出現 {} 個訊號（{heads}）——這是上一份快照沒有的異動",
            added.len()
        ));
    }
    if !resolved.is_empty() {
        parts.push(format!("{} 個舊訊號已消失", resolved.len()))
    }
    let mut trends = json!({});
    let mut streaks = json!({});
    let mut series: [Vec<f64>; 4] = Default::default();
    for (i, (key, label)) in TRENDS.into_iter().enumerate() {
        let mut points = vec![];
        for entry in &entries {
            if let Some(v) = entry.points[i] {
                points.push(json!({"run": entry.run, "value": v}));
                series[i].push(v);
            }
        }
        trends[key] = V::Array(points);
        let (direction, length) = streak(&series[i]);
        streaks[key] = json!({"direction": direction, "length": length});
        if length >= count("streak_alert", 3) {
            let word = if direction == "up" {
                "連續上升"
            } else {
                "連續下降"
            };
            parts.push(format!(
                "{label}已{word} {length} 次——趨勢性變化，非單日雜訊"
            ));
        }
    }
    if let Some(top) = oi.first()
        && let Some(change) = number(&top["change"])
    {
        let word = if change > 0. { "增" } else { "減" };
        let zone = if top["zone"] == "DEEP_OTM" {
            "（遠虛值）"
        } else {
            ""
        };
        parts.push(format!(
            "OI 變化最大：{} {} {} {word} {} 張{zone}",
            scalar(&top["expiration"]),
            grouped(number(&top["strike"]).unwrap(), 0),
            scalar(&top["type"]),
            grouped(change.abs(), 1)
        ));
    }
    let missing = oi.iter().filter(|r| r["change"].is_null()).count();
    if missing > 0 {
        parts.push(format!(
            "{missing} 個合約只在單一快照出現或已到期／被過濾，未把缺失資料當成 OI 歸零"
        ))
    }
    let spread_state = liquidity(
        &series[3],
        count("min_spread_history_points", 5),
        number(&params["spread_z_threshold"]).unwrap_or(2.5),
    );
    if spread_state["status"] == "available"
        && spread_state["deteriorating"] == true
        && let Some(z) = number(&spread_state["robust_z_score"])
    {
        parts.push(format!(
            "流動性惡化：當前中位相對價差高於歷史基線 {z:.2} 個 robust Z"
        ));
    }
    let min_points = count("min_vol_of_vol_points", 5);
    let vov = if series[0].len() >= min_points {
        let diffs = series[0]
            .windows(2)
            .map(|w| w[1] - w[0])
            .collect::<Vec<_>>();
        stdev(&diffs).map(|v| round(v, 6))
    } else {
        None
    };
    parts.push(match vov {
        Some(v) => format!("Vol of Vol（近月 ATM IV 逐次變化的標準差）= {v:.4}"),
        None => format!("Vol of Vol 需至少 {min_points} 份快照，目前不足，不輸出估值"),
    });
    let min_change = number(&params["opex_migration_min_change_ratio"]).unwrap_or(0.02);
    let migration_history = entries
        .windows(2)
        .map(|w| migration::compare(&w[0].result, &w[1].result, min_change))
        .collect::<Vec<_>>();
    let migration = migration_history.last().unwrap();
    parts.push(if migration["status"] == "available" {
        format!("OPEX／期限遷移：{}", scalar(&migration["interpretation"]))
    } else {
        format!("OPEX／期限遷移不可比較：{}", scalar(&migration["reason"]))
    });
    Ok(json!({
        "symbol": symbol,
        "snapshots_used": n,
        "window": {"from": first, "to": last},
        "new_signals": added,
        "resolved_signals": resolved,
        "oi_top_changes": oi,
        "trends": trends,
        "streaks": streaks,
        "vol_of_vol": vov,
        "liquidity_deterioration": spread_state,
        "opex_migration": migration,
        "opex_migration_history": migration_history,
        "description": format!("{}。", parts.join("；")),
    }))
}
