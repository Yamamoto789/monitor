//! Structural price levels and per-strike open-interest profiles.
use crate::Result;
use crate::calendar::{Calendar, Stamp, stamp};
use crate::metrics::supplied_gamma;
use crate::py::{
    F, commas, first, max_first, num, or_num, percent, round, rows, sort_desc, string, sum_values,
    text, truthy,
};
use indexmap::IndexMap;
use serde_json::{Map, Value, json};
use std::collections::{BTreeMap, BTreeSet, HashMap};

/// Contracts with positive OI, a known side and an active expiry.
struct Held<'a> {
    row: &'a Value,
    expiration: String,
    strike: f64,
    call: bool,
    oi: f64,
    dte: i64,
}

fn held<'a>(normalized: &'a Value, calendar: &Calendar) -> Result<(Stamp, Vec<Held<'a>>)> {
    let as_of = stamp(text(&normalized["timestamp"], ""), None)?;
    let contracts = rows(&normalized["options"])
        .iter()
        .filter_map(|row| {
            let oi = num(&row["open_interest"]).filter(|x| *x > 0.0)?;
            let expiration = string(&row["expiration"]);
            let info = calendar
                .info(as_of, &expiration)
                .ok()
                .filter(|i| i.active)?;
            Some(Held {
                row,
                expiration,
                strike: num(&row["strike"])?,
                call: row["type"] == "call",
                oi,
                dte: info.calendar_dte,
            })
        })
        .collect();
    Ok((as_of, contracts))
}

/// The DTE window implied by the selected scope, else the near-expiry default.
fn window(normalized: &Value, near: Option<i64>) -> (bool, i64, Option<i64>) {
    let scope = &normalized["dte_scope"];
    if text(&scope["mode"], "all") == "all" {
        (false, 0, near)
    } else {
        let minimum = scope["minimum_dte"].as_i64().unwrap_or(0);
        (true, minimum, scope["maximum_dte"].as_i64())
    }
}

fn reachability(normalized: &Value, horizon: &str, scope: &Value, context: &Value) -> Value {
    let spot = num(&normalized["underlying_price"]).unwrap_or(0.0);
    let band = |method: &str, movement: f64| {
        json!({"method": method, "low": spot * (1.0 - movement), "high": spot * (1.0 + movement),
               "move_pct": movement, "is_predictive_probability": false})
    };
    if horizon == "TACTICAL" {
        let event = &context["earnings"]["event_straddle"]["unsigned_implied_move_pct"];
        if let Some(event) = num(event).filter(|x| *x > 0.0) {
            return band("EVENT_IMPLIED_MOVE", event / 100.0);
        }
        if let [low, high] = rows(&context["intraday_outlook"]["range_90"])
            && let (Some(low), Some(high)) = (num(low), num(high))
        {
            return json!({"method": "INTRADAY_PROBABILITY_CONE", "low": low, "high": high,
                          "move_pct": null, "is_predictive_probability": false});
        }
    } else if horizon != "SELECTED" {
        let mut ivs: Vec<f64> = rows(&normalized["options"])
            .iter()
            .filter_map(|o| num(&o["iv"]).filter(|x| *x > 0.0))
            .collect();
        if !ivs.is_empty() {
            ivs.sort_by(f64::total_cmp);
            let iv = ivs[ivs.len() / 2];
            let days = scope["maximum_dte"]
                .as_i64()
                .unwrap_or_else(|| scope["minimum_dte"].as_i64().unwrap_or(1))
                .max(1);
            let movement = iv * (days as f64 / 365.0).sqrt();
            return json!({"method": "HORIZON_MATCHED_IV_DISTRIBUTION",
                "low": spot * (1.0 - movement), "high": spot * (1.0 + movement),
                "move_pct": movement, "representative_iv": iv,
                "is_predictive_probability": false});
        }
    }
    let fallback = num(&scope["fallback_spot_range_pct"]).unwrap_or(0.05);
    band("CONFIGURED_SPOT_PERCENT_FALLBACK", fallback)
}

struct Strike {
    strike: f64,
    oi: [f64; 2],
    dte: Value,
}

fn zones(
    strikes: &[Strike],
    side: usize,
    spot: f64,
    reach: (f64, f64),
    params: &Value,
) -> Vec<Value> {
    let candidates: Vec<&Strike> = strikes
        .iter()
        .filter(|s| {
            s.oi[side] > 0.0
                && if side == 1 {
                    s.strike < spot
                } else {
                    s.strike > spot
                }
        })
        .collect();
    let Some(peak) = candidates.iter().map(|s| s.oi[side]).reduce(f64::max) else {
        return Vec::new();
    };
    let threshold = peak * num(&params["oi_zone_minimum_peak_share"]).unwrap_or(0.35);
    let mut gaps: Vec<f64> = strikes
        .windows(2)
        .map(|w| w[1].strike - w[0].strike)
        .collect();
    gaps.sort_by(f64::total_cmp);
    let typical = gaps.get(gaps.len() / 2).copied().unwrap_or(0.0);
    let adjacency = typical * num(&params["oi_zone_adjacency_multiple"]).unwrap_or(1.5);
    let mut clusters: Vec<Vec<&Strike>> = Vec::new();
    for row in candidates.into_iter().filter(|s| s.oi[side] >= threshold) {
        match clusters.last_mut() {
            Some(c) if row.strike - c[c.len() - 1].strike <= adjacency => c.push(row),
            _ => clusters.push(vec![row]),
        }
    }
    let side_total: f64 = strikes.iter().map(|s| s.oi[side]).sum();
    let mut output: Vec<(f64, Value)> = clusters
        .iter()
        .filter_map(|cluster| {
            let top = max_first(cluster.iter(), |s| s.oi[side])?;
            let total: f64 = cluster.iter().map(|s| s.oi[side]).sum();
            let zone = json!({
                "type": if side == 0 { "CALL_OI_ZONE" } else { "PUT_OI_ZONE" },
                "low": cluster[0].strike, "peak": top.strike,
                "high": cluster[cluster.len() - 1].strike, "total_oi": total,
                "peak_oi": top.oi[side],
                "same_side_share": (side_total != 0.0).then(|| total / side_total),
                "distance_from_spot": top.strike / spot - 1.0,
                "reachable": reach.0 <= top.strike && top.strike <= reach.1,
                "touch_probability": null,
                "dte_composition": top.dte,
            });
            Some((top.oi[side], zone))
        })
        .collect();
    sort_desc(&mut output, |z| z.0);
    output.into_iter().map(|z| z.1).collect()
}

fn horizon_profile(
    normalized: &Value,
    contracts: &[Held],
    name: &str,
    scope: &Value,
    params: &Value,
    context: &Value,
) -> Value {
    let spot = num(&normalized["underlying_price"]).unwrap_or(0.0);
    let minimum = scope["minimum_dte"].as_i64().unwrap_or(0);
    let maximum = scope["maximum_dte"].as_i64();
    let mut grouped: BTreeMap<F, ([f64; 2], IndexMap<i64, f64>)> = BTreeMap::new();
    let (mut expirations, mut available) = (BTreeSet::new(), Vec::new());
    for c in contracts {
        if c.dte < minimum || maximum.is_some_and(|m| c.dte > m) {
            continue;
        }
        let entry = grouped.entry(F(c.strike)).or_default();
        entry.0[usize::from(!c.call)] += c.oi;
        *entry.1.entry(c.dte).or_default() += c.oi;
        expirations.insert(&c.expiration);
        let known = first(&[
            &c.row["oi_available_at"],
            &c.row["open_interest_available_at"],
        ]);
        if !known.is_null() {
            available.push(string(&known));
        }
    }
    let strikes: Vec<Strike> = grouped
        .into_iter()
        .map(|(strike, (oi, dte))| Strike {
            strike: strike.0,
            oi: oi.map(|x| round(x, 4)),
            dte: dte
                .into_iter()
                .map(|(k, v)| (k.to_string(), json!(v)))
                .collect::<Map<_, _>>()
                .into(),
        })
        .collect();
    let strike_rows: Vec<Value> = strikes
        .iter()
        .map(|s| {
            json!({"strike": s.strike, "call_open_interest": s.oi[0],
                   "put_open_interest": s.oi[1],
                   "open_interest": round(s.oi[0] + s.oi[1], 4), "dte_composition": s.dte})
        })
        .collect();
    let totals = [0, 1].map(|i| strikes.iter().map(|s| s.oi[i]).sum::<f64>());
    let band = reachability(normalized, name, scope, context);
    let reach = (
        num(&band["low"]).unwrap_or(0.0),
        num(&band["high"]).unwrap_or(0.0),
    );
    let mut gamma: HashMap<F, f64> = HashMap::new();
    for option in rows(&normalized["options"]) {
        if let (Some(g), Some(k)) = (supplied_gamma(option), num(&option["strike"])) {
            *gamma.entry(F(k)).or_default() += g.abs();
        }
    }
    let gamma_peak = gamma.values().copied().fold(0.0, f64::max);
    let weights = &params["wall_relevance_weights"];
    let wall = |side: usize| -> Option<Value> {
        let inside = strikes.iter().filter(|s| match side {
            0 => spot < s.strike && s.strike <= reach.1,
            _ => reach.0 <= s.strike && s.strike < spot,
        });
        let row = max_first(inside, |s| s.oi[side]).filter(|s| s.oi[side] > 0.0)?;
        let peak = strikes.iter().map(|s| s.oi[side]).fold(0.0, f64::max);
        let half = ((reach.1 - reach.0) / 2.0).max(1e-12);
        let center = (reach.1 + reach.0) / 2.0;
        let near = (1.0 - (row.strike - center).abs() / half).max(0.0);
        let held = gamma.get(&F(row.strike)).copied().unwrap_or(0.0);
        let components = [
            (
                "oi_concentration",
                (peak != 0.0).then(|| row.oi[side] / peak),
            ),
            ("reachability", Some(near)),
            (
                "gamma_relevance",
                (gamma_peak != 0.0).then(|| held / gamma_peak),
            ),
            ("persistence", None),
        ];
        let weight = |k: &str| num(&weights[k]).unwrap_or(0.0);
        let known: Vec<(f64, f64)> = components
            .iter()
            .filter_map(|(k, v)| Some((weight(k), (*v)?)))
            .collect();
        let total: f64 = known.iter().map(|k| k.0).sum();
        let score =
            (total != 0.0).then(|| round(known.iter().map(|k| k.0 * k.1).sum::<f64>() / total, 6));
        let missing: Vec<&str> = components
            .iter()
            .filter(|c| c.1.is_none())
            .map(|c| c.0)
            .collect();
        let listed: Map<String, Value> = components
            .iter()
            .map(|(k, v)| (k.to_string(), json!(v)))
            .collect();
        Some(json!({
            "strike": row.strike, "open_interest": row.oi[side],
            "share_of_side_open_interest":
                (totals[side] != 0.0).then(|| row.oi[side] / totals[side]),
            "distance_from_spot": row.strike / spot - 1.0,
            "expiry_scope": {"minimum_dte": minimum, "maximum_dte": maximum},
            "dte_composition": row.dte,
            "relevance": {
                "value": score,
                "status": if missing.is_empty() { "AVAILABLE" } else { "PARTIAL" },
                "components": listed, "weights": weights,
                "missing_components": missing, "is_predictive_probability": false,
            },
        }))
    };
    let (call_zones, put_zones) = (
        zones(&strikes, 0, spot, reach, params),
        zones(&strikes, 1, spot, reach, params),
    );
    let observed = rows(&normalized["options"])
        .iter()
        .map(|o| &o["oi_observation_date"])
        .filter(|v| truthy(v))
        .map(string)
        .max();
    json!({
        "horizon": name,
        "status": if strikes.is_empty() { "UNAVAILABLE" } else { "AVAILABLE" },
        "minimum_dte": minimum, "maximum_dte": maximum,
        "expiry_scope": "CONFIG_DRIVEN_DTE_SCOPE",
        "reachability": band, "strikes": strike_rows,
        "expirations": expirations, "expiration_count": expirations.len(),
        "total_call_open_interest": totals[0], "total_put_open_interest": totals[1],
        "primary_call_wall": wall(0), "primary_put_wall": wall(1),
        "secondary_call_zones": call_zones.get(1..).unwrap_or_default(),
        "secondary_put_zones": put_zones.get(1..).unwrap_or_default(),
        "call_zones": call_zones, "put_zones": put_zones,
        "oi_observation_date": observed,
        "pit_status": if available.is_empty() { "PIT_AVAILABILITY_UNVERIFIED" } else { "PIT_VERIFIED" },
        "oi_available_at": available.into_iter().max(),
        "limitation": "OI is inventory, not current flow; wall relevance is not a predictive probability.",
    })
}

pub fn oi_profile(
    normalized: &Value,
    params: &Value,
    context: &Value,
    calendar: &Calendar,
) -> Result<Value> {
    let near = &params["oi_wall_near_days"];
    let (selected, minimum, maximum) = window(normalized, near.as_i64());
    let near_pct = num(&params["oi_wall_near_spot_pct"]).unwrap_or(0.05);
    let spot = num(&normalized["underlying_price"]).ok_or("underlying_price must be numeric")?;
    let (_, contracts) = held(normalized, calendar)?;
    let mut grouped: BTreeMap<F, (&Value, [f64; 2])> = BTreeMap::new();
    let mut expirations = BTreeSet::new();
    for c in &contracts {
        if c.dte >= minimum && maximum.is_none_or(|m| c.dte <= m) {
            let row = grouped
                .entry(F(c.strike))
                .or_insert((&c.row["strike"], [0.0; 2]));
            row.1[usize::from(!c.call)] += c.oi;
            expirations.insert(&c.expiration);
        }
    }
    let strikes: Vec<(f64, &Value, [f64; 2])> = grouped
        .iter()
        .map(|(k, (v, oi))| (k.0, *v, oi.map(|x| round(x, 0))))
        .collect();
    let strike_rows: Vec<Value> = grouped
        .values()
        .map(|(strike, oi)| {
            json!({"strike": strike, "call_open_interest": round(oi[0], 0),
                   "put_open_interest": round(oi[1], 0),
                   "open_interest": round(oi[0] + oi[1], 0)})
        })
        .collect();
    let totals = [0, 1].map(|i| round(strikes.iter().map(|s| s.2[i]).sum(), 0));
    let wall = |side: usize, reach: f64| {
        let candidates = strikes.iter().filter(|s| {
            s.2[side] > 0.0
                && match side {
                    0 => s.0 > spot && s.0 <= spot * (1.0 + reach),
                    _ => s.0 < spot && s.0 >= spot * (1.0 - reach),
                }
        });
        max_first(candidates, |s| s.2[side]).map(|s| {
            json!({"strike": s.1, "open_interest": s.2[side],
                   "share_of_side_open_interest":
                       (totals[side] != 0.0).then(|| round(s.2[side] / totals[side], 4)),
                   "distance_from_spot": round(s.0 / spot - 1.0, 6)})
        })
    };
    let (structural_put, structural_call) = (wall(1, f64::INFINITY), wall(0, f64::INFINITY));
    let mut horizons = Map::new();
    for (name, scope) in params["oi_horizons"].as_object().into_iter().flatten() {
        let profile = horizon_profile(normalized, &contracts, name, scope, params, context);
        horizons.insert(name.clone(), profile);
    }
    if selected {
        let fallback =
            num(&params["oi_horizons"]["STRUCTURAL"]["fallback_spot_range_pct"]).unwrap_or(0.25);
        let scope = json!({"minimum_dte": minimum, "maximum_dte": maximum, "fallback_spot_range_pct":fallback});
        let profile = horizon_profile(normalized, &contracts, "SELECTED", &scope, params, context);
        horizons.insert("SELECTED".into(), profile);
    }
    Ok(json!({
        "scope": if selected { "selected_expiry_strike_side" } else { "near_expiry_strike_side" },
        "near_days": near,
        "selected_scope": first(&[&normalized["dte_scope"]]),
        "selected_scope_profile": selected,
        "selected_minimum_dte": minimum,
        "selected_maximum_dte": maximum,
        "near_spot_pct": near_pct,
        "as_of_date": text(&normalized["timestamp"], "").get(..10),
        "expirations": expirations,
        "expiration_count": expirations.len(),
        "total_call_open_interest": totals[0],
        "total_put_open_interest": totals[1],
        "actionable_put_wall": wall(1, near_pct),
        "actionable_call_wall": wall(0, near_pct),
        "structural_put_wall": structural_put,
        "structural_call_wall": structural_call,
        "primary_put_wall": structural_put,
        "primary_call_wall": structural_call,
        "strikes": strike_rows,
        "horizons": horizons,
        "default_horizon": "TACTICAL",
        "freshness_limit": "OI 是持倉存量；更新頻率取決於資料源，不應視為逐筆即時資金流。",
    }))
}

/// Unified price levels in ascending order.
pub fn build(
    normalized: &Value,
    exposure: &Value,
    params: &Value,
    calendar: &Calendar,
) -> Result<Vec<Value>> {
    let mut levels = Vec::new();
    let flip = &exposure["gamma_flip_level"];
    if !flip.is_null() {
        levels.push(json!({
            "price": flip, "type": "gamma_flip", "strength": 1.0, "expiration": null,
            "open_interest": null, "oi_scope": "not_applicable",
            "label": "gamma flip:越過此價位做市商對沖方向反轉（壓抑波動 ↔ 放大波動）",
        }));
    }
    let limit = |k: &str| params[k].as_u64().unwrap_or(0) as usize;
    for row in rows(&exposure["per_expiration"])
        .iter()
        .take(limit("max_pain_expirations"))
    {
        if !row["max_pain"].is_null() {
            levels.push(json!({
                "price": row["max_pain"], "type": "max_pain", "strength": 1.0,
                "expiration": row["expiration"], "open_interest": row["open_interest"],
                "oi_scope": "expiration_total",
                "label": format!("{} 到期的 Max Pain（賣方痛點最小的收斂價位）", string(&row["expiration"])),
            }));
        }
    }
    let gex = |r: &&Value| num(&r["gex_usd_per_pct"]).unwrap_or(0.0);
    let mut top: Vec<&Value> = rows(&exposure["gex_top_strikes"]).iter().collect();
    sort_desc(&mut top, |r| gex(r).abs());
    top.truncate(limit("top_gex_strikes"));
    let peak = top
        .first()
        .map(|r| gex(r).abs())
        .filter(|x| *x != 0.0)
        .unwrap_or(1.0);
    for row in top {
        let value = gex(&row);
        levels.push(json!({
            "price": row["strike"], "type": "gex_concentration",
            "strength": round(value.abs() / peak, 4), "expiration": null,
            "open_interest": row["open_interest"], "oi_scope": "strike_total",
            "gex_usd_per_pct": row["gex_usd_per_pct"],
            "label": format!(
                "dealer gamma 集中履約價（{} GEX {} USD/1%）,價格接近時易被釘住/彈開",
                if value >= 0.0 { "正" } else { "負" }, commas(value)),
        }));
    }
    let (_, minimum, maximum) = window(normalized, params["oi_wall_near_days"].as_i64());
    let near = num(&params["oi_wall_near_spot_pct"]).unwrap_or(0.05);
    let spot = num(&normalized["underlying_price"]).ok_or("underlying_price must be numeric")?;
    let (_, contracts) = held(normalized, calendar)?;
    for call in [false, true] {
        let mut walls: IndexMap<F, (&Value, Vec<&Value>)> = IndexMap::new();
        for c in &contracts {
            let side = if call {
                spot < c.strike && c.strike <= spot * (1.0 + near)
            } else {
                spot * (1.0 - near) <= c.strike && c.strike < spot
            };
            if side && c.call == call && c.dte >= minimum && maximum.is_none_or(|m| c.dte <= m) {
                walls
                    .entry(F(c.strike))
                    .or_insert((&c.row["strike"], Vec::new()))
                    .1
                    .push(&c.row["open_interest"]);
            }
        }
        let mut ranked: Vec<(f64, &Value, Value)> = walls
            .into_iter()
            .map(|(k, (strike, held))| (k.0, strike, sum_values(held)))
            .collect();
        sort_desc(&mut ranked, |w| or_num(&w.2, 0.0));
        ranked.truncate(limit("top_oi_walls"));
        let peak = ranked.first().map_or(1.0, |w| or_num(&w.2, 1.0));
        for (strike, supplied, held) in ranked {
            let oi = or_num(&held, 0.0);
            let rounded = if held.is_i64() {
                held
            } else {
                json!(round(oi, 0))
            };
            levels.push(json!({
                "price": supplied,
                "type": if call { "oi_wall_call" } else { "oi_wall_put" },
                "strength": round(oi / peak, 4), "expiration": null,
                "open_interest": rounded, "oi_scope": "near_expiry_strike_side",
                "distance_from_spot": round(strike / spot - 1.0, 6),
                "label": format!(
                    "{}：DTE {minimum}–{}、現價 ±{}，該側 OI 合計 {}",
                    if call { "近價 Call OI 集中牆（現價上方）" } else { "近價 Put OI 集中牆（現價下方）" },
                    maximum.map_or("不限".into(), |m| m.to_string()),
                    percent(near, 0), commas(oi)),
            }));
        }
    }
    crate::py::sort_asc(&mut levels, |l| num(&l["price"]).unwrap_or(0.0));
    Ok(levels)
}
