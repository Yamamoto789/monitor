//! Replay each growing prefix without admitting later observations.
use super::*;
use crate::state::transition;
pub fn percentile(target: Num, values: impl IntoIterator<Item = Num>, min: usize) -> Num {
    let x = target.filter(|x| x.is_finite())?;
    let (mut less, mut equal, mut len) = (0, 0, 0);
    for v in values.into_iter().flatten().filter(|x| x.is_finite()) {
        less += usize::from(v < x);
        equal += usize::from(v == x);
        len += 1
    }
    (len >= min && len > 0).then(|| 100. * ((less as f64 + 0.5 * equal as f64) / len as f64))
}

pub fn rank(series: &[V], field: &str, min: usize) -> Num {
    percentile(
        n(&series.last()?[field]),
        series.iter().map(|r| n(&r[field])),
        min,
    )
}

pub fn change(rows: &[V], field: &str, days: usize, pct: bool) -> Num {
    let prior = n(&rows.get(rows.len().checked_sub(days + 1)?)?[field])?;
    let cur = n(&rows.last()?[field])?;
    if pct {
        (prior != 0.).then(|| (cur / prior - 1.) * 100.)
    } else {
        Some(cur - prior)
    }
}

pub fn direction(rows: &[V]) -> &'static str {
    match change(rows, "capital_stock_usd", 1, false) {
        None => "UNAVAILABLE",
        Some(x) if x > 0. => "RISING",
        Some(x) if x < 0. => "FALLING",
        _ => "STABLE",
    }
}

fn reduction(values: &[f64]) -> Num {
    let peak = values.iter().copied().reduce(f64::max)?;
    (peak > 0.).then(|| 100. * (peak - values.last().unwrap()) / peak)
}

pub fn count(params: &V, key: &str) -> usize {
    n(&params[key]).unwrap_or_default() as usize
}

fn tail<T>(v: &[T], length: usize) -> &[T] {
    &v[v.len().saturating_sub(length)..]
}

#[derive(Default)]
struct Episode {
    start: Option<(usize, f64)>,
    versions: Vec<V>,
}

impl Episode {
    fn step(&mut self, key: &str, rows: &[V], values: &[f64], p: &V) -> V {
        let lookback = count(p, "baseline_lookback_sessions");
        let min = count(p, "minimum_history_sessions");
        let i = rows.len() - 1;
        let current = values[i];
        if self.start.is_none() && i >= min {
            let mut prior = tail(&values[..i], lookback).to_vec();
            prior.sort_by(f64::total_cmp);
            if !prior.is_empty() {
                let half = prior.len() / 2;
                let base = if prior.len() % 2 == 1 {
                    prior[half]
                } else {
                    (prior[half - 1] + prior[half]) / 2.
                };
                if base > 0.
                    && (current / base - 1.) * 100. >= f(&p["minimum_drawup_from_baseline_pct"])
                    && percentile(Some(current), values.iter().copied().map(Some), 1)
                        >= n(&p["building_percentile"])
                {
                    self.start = Some((i, base))
                }
            }
        }
        let start = self.start.map_or(0, |x| x.0);
        let peak_index = (start..=i)
            .rev()
            .max_by(|a, b| values[*a].partial_cmp(&values[*b]).unwrap())
            .unwrap();
        let peak = values[peak_index];
        let mut output = episode_header(p, lookback);
        put(
            &mut output,
            json!({
                "underlying_key": key,
                "baseline_date": null,
                "peak_date": rows[peak_index]["date"],
                "peak_value": peak,
                "current_value": current,
                "peak_to_current_reduction_pct": reduction(&values[start..])
            }),
        );
        let Some((start, base)) = self.start else {
            put(
                &mut output,
                json!({
                    "episode_id": null,
                    "episode_state": if rows.len()>=min{"NORMAL"}else{"UNAVAILABLE"},
                    "remaining_overhang_usd": null,
                    "remaining_overhang_pct_of_peak_excess": null,
                    "baseline_status": "UNAVAILABLE_NOT_DEFENSIBLE"
                }),
            );
            return output;
        };
        if peak_index == i {
            self.versions.push(json!({"version":self.versions.len()+1,"peak_date":rows[i]["date"],"peak_value":peak}))
        }
        let over = (current - base).max(0.);
        let progress =
            (peak > base).then(|| (100. * (peak - current) / (peak - base)).clamp(0., 100.));
        let window = count(p, "releveraging_flow_sessions");
        let flow = sum(tail(rows, if window == 0 { rows.len() } else { window })
            .iter()
            .filter_map(|r| n(&r["capital_flow_usd"])));
        let floor = peak * (1. - f(&p["peak_tolerance_pct"]) / 100.);
        let state = if progress.is_some_and(|x| x >= f(&p["complete_progress_pct"])) && over == 0. {
            "COMPLETE"
        } else if peak_index < i && current > values[i - 1] && flow > 0. {
            "RELEVERAGING"
        } else if current < floor && flow < 0. {
            "DELEVERAGING"
        } else if current >= floor && peak_index == i {
            "BUILDING"
        } else {
            "PEAKED"
        };
        let mut params = p.clone();
        let obj = params.as_object_mut().unwrap();
        obj.shift_remove("methodology_version");
        obj.shift_remove("calibration_status");
        put(
            &mut output,
            json!({
                "episode_id": format!("{key}-{}",s(&rows[start]["date"])),
                "episode_start": rows[start]["date"],
                "episode_state": state,
                "baseline_window_start": rows[start.saturating_sub(lookback)]["date"],
                "baseline_window_end": rows[start-1]["date"],
                "baseline_value": base,
                "baseline_observation_count": lookback.min(start),
                "peak_versions": self.versions,
                "deleveraging_progress_pct": progress,
                "remaining_overhang_usd": over,
                "remaining_overhang_pct_of_peak_excess": (peak>base).then(||100.*over/(peak-base)),
                "baseline_status": "FIXED_FOR_EPISODE",
                "heuristic_parameters": params
            }),
        );
        output
    }
}

fn regime(long: Num, inverse: Num) -> &'static str {
    match long.zip(inverse) {
        None => "UNAVAILABLE",
        Some((x, y)) => {
            if x < 0. && y > 0. {
                "BEARISH_ROTATION"
            } else if x > 0. && y < 0. {
                "BULLISH_ROTATION"
            } else if x < 0. && y < 0. {
                "GROSS_DELEVERAGING"
            } else if x > 0. && y > 0. {
                "GROSS_RELEVERAGING"
            } else {
                "MIXED"
            }
        }
    }
}

fn flows(rows: &[V], p: &V, history: &mut Vec<Num>) -> V {
    let mut out = json!({});
    let mut intensity = json!({});
    for days in [1, 5, 20] {
        let rolling = |field: &str| -> Num {
            if rows.len() < days {
                return None;
            }
            tail(rows, days)
                .iter()
                .try_fold(0., |acc, r| Some(acc + n(&r[field])?))
        };
        let net = rolling("capital_flow_usd");
        let long = rolling("long_capital_flow_usd");
        let inverse = rolling("inverse_capital_flow_usd");
        for (name, x) in [
            ("capital_flow", net),
            ("long_flow", long),
            ("inverse_flow", inverse),
            (
                "gross_capital_flow",
                long.zip(inverse).map(|(x, y)| x.abs() + y.abs()),
            ),
            (
                "net_directional_capital_flow",
                long.zip(inverse).map(|(x, y)| x - y),
            ),
        ] {
            out[format!("{name}_{days}d_usd")] = json!(x)
        }
        let base = rows
            .len()
            .checked_sub(days + 1)
            .and_then(|i| n(&rows[i]["capital_stock_usd"]));
        // Preserve Python max(-flow, 0.0) on ties. The sign of zero affects state hashes.
        intensity[format!("{days}d")] = json!(
            net.zip(base.filter(|v| *v > 0.))
                .map(|(x, y)| (if x <= 0. { -x } else { 0. }) / y)
        );
    }
    let five = n(&out["capital_flow_5d_usd"]);
    let accel = five
        .zip(n(&out["capital_flow_20d_usd"]))
        .map(|(a, b)| a / 5. - b / 20.);
    let v = n(&intensity["5d"]);
    history.push(v);
    let min = count(p, "percentile_minimum_history");
    let persist = count(p, "flow_cessation_persistence_sessions");
    let rank = |x| percentile(x, history.iter().copied(), min);
    let pct = rank(v);
    let normal = f(&p["flow_normal_percentile"]);
    let heavy = f(&p["flow_heavy_percentile"]);
    let prior = rows
        .iter()
        .rev()
        .skip(1)
        .filter(|r| !r["redemption_intensity"]["5d"].is_null())
        .take(20)
        .any(|r| n(&r["redemption_intensity_5d_percentile"]).is_some_and(|x| x >= heavy));
    let ceased = prior
        && persist > 0
        && history.len() >= persist
        && tail(history, persist)
            .iter()
            .all(|x| rank(*x).is_some_and(|v| v <= normal));
    let state = match five {
        None => "UNAVAILABLE",
        Some(x) if x > 0. => "NET_INFLOW",
        _ if ceased => "FLOW_CESSATION",
        _ if pct.is_some_and(|x| x >= heavy) => {
            if accel.is_some_and(|x| x < 0.) {
                "REDEMPTION_ACCELERATING"
            } else {
                "HEAVY_REDEMPTION"
            }
        }
        Some(x) if prior || (x < 0. && accel.is_some_and(|a| a >= 0.)) => "REDEMPTION_DECELERATING",
        _ => "INSUFFICIENT_HISTORY",
    };
    let reg = regime(n(&out["long_flow_5d_usd"]), n(&out["inverse_flow_5d_usd"]));
    put(
        &mut out,
        json!({
            "redemption_intensity": intensity,
            "redemption_intensity_5d_percentile": pct,
            "redemption_intensity_reference": "BEGINNING_OF_WINDOW_CAPITAL_STOCK",
            "flow_acceleration_usd_per_session": accel,
            "flow_state": state,
            "flow_regime": reg
        }),
    );
    out
}

pub fn replay(key: &str, series: &mut [V], p: &V, cross: &V) {
    let mut scan = Episode::default();
    let mut stock = vec![];
    let mut progress = vec![];
    let mut overhang = vec![];
    let mut redemption = vec![];
    let mut velocities = vec![];
    let mut previous_evidence = V::Null;
    for i in 0..series.len() {
        let rows = &mut series[..=i];
        let r = &rows[i];
        stock.push(f(&r["capital_stock_usd"]));
        let episode = scan.step(key, rows, &stock, p);
        let prog = n(&episode["deleveraging_progress_pct"]);
        progress.push(prog);
        let over = n(&episode["remaining_overhang_usd"]);
        overhang.push(over);
        let mut reductions = json!({});
        for (label, len) in [("1m", 21), ("3m", 63), ("6m", 126), ("all", stock.len())] {
            reductions[label] = json!(reduction(tail(&stock, len)))
        }
        let mut velocity = json!({});
        for len in [1, 5, 20] {
            velocity[format!("{len}d_pp")] =
                json!(i.checked_sub(len).and_then(|j| Some(prog? - progress[j]?)))
        }
        let v = n(&velocity["5d_pp"]);
        velocities.push(v);
        let v_rank = percentile(
            v,
            velocities.iter().copied(),
            count(p, "velocity_minimum_history"),
        );
        let over_rank = percentile(
            over,
            overhang.iter().copied(),
            count(p, "percentile_minimum_history"),
        );
        let footprint = rank(
            rows,
            "exposure_footprint",
            count(p, "footprint_minimum_history"),
        );
        let beta = f(&r["mechanical_beta_usd"]);
        let sigma = n(&r["sigma_daily"]).filter(|x| *x != 0.);
        let cap = n(&r["liquidity_capacity_usd"]);
        let pressure = sigma.zip(cap).map(|(x, y)| (beta * x).abs() / y);
        let beta_chg = change(rows, "mechanical_beta_usd", 20, true);
        let flow = flows(rows, p, &mut redemption);
        put(
            &mut rows[i],
            json!({"episode":episode,"peak_reduction":reductions,"progress_velocity":velocity}),
        );
        put(&mut rows[i], flow);
        put(
            &mut rows[i],
            json!({
                "mechanical_beta_change_20d_pct": beta_chg,
                "pressure_1sigma_ratio": pressure,
                "pressure_2sigma_ratio": pressure.map(|x|x*2.),
                "stress_distance_50pct_sigma": session::stress(beta,cap,0.5,sigma)["stress_distance_sigma"]
            }),
        );
        let r = &rows[i];
        let evidence = json!({
            "structural_progress_pct": prog,
            "progress_velocity_5d_pp": v,
            "progress_velocity_5d_percentile": v_rank,
            "progress_velocity_regime": match v_rank{None=>"INSUFFICIENT_HISTORY",Some(x) if x>=f(&p["acceleration_percentile_threshold"])=>"ELEVATED",_=>"NORMAL"},
            "redemption_intensity_5d_pct": n(&r["redemption_intensity"]["5d"]).map(|x|x*100.),
            "remaining_overhang_percentile": over_rank,
            "exposure_footprint_percentile": footprint,
            "rebalance_pressure_1sigma_pct": pressure.map(|x|x*100.),
            "stress_distance_50pct_sigma": r["stress_distance_50pct_sigma"],
            "momentum_unwind": cross.get("momentum_unwind").unwrap_or(&json!("UNAVAILABLE")),
            "flow_state": r["flow_state"]
        });
        let extra = transition(key, rows, p, cross, &evidence, &previous_evidence);
        put(&mut rows[i], extra);
        previous_evidence = evidence;
    }
}

pub(super) fn parameters(config: &V) -> Result<V> {
    let mut p = DEFAULTS.clone();
    put(&mut p, config.clone());
    for (k, v) in DEFAULTS.as_object().unwrap() {
        if v.is_number() {
            let x = n(&p[k]).ok_or_else(|| format!("invalid episode parameter {k}"))?;
            if !p[k].is_number() {
                p[k] = json!(x)
            }
        }
    }
    Ok(p)
}
fn episode_header(p: &V, lookback: usize) -> V {
    json!({
        "baseline_method": format!("TRAILING_MEDIAN_{lookback}D"),
        "baseline_window_start": null,
        "baseline_window_end": null,
        "baseline_value": null,
        "baseline_observation_count": 0,
        "baseline_methodology_version": p["methodology_version"],
        "deleveraging_progress_pct": null,
        "methodology_version": p["methodology_version"],
        "calibration_status": p["calibration_status"]
    })
}

/// Standalone episode detection from ordered daily totals.
pub fn detect_episode(rows: &[V], key: &str, config: &V) -> Result<V> {
    let p = parameters(config)?;
    let mut result = episode_header(&p, count(&p, "baseline_lookback_sessions"));
    result["episode_state"] = json!("UNAVAILABLE");
    let mut scan = Episode::default();
    let mut values = Vec::with_capacity(rows.len());
    for (i, row) in rows.iter().enumerate() {
        values.push(n(&row["capital_stock_usd"]).ok_or("invalid capital_stock_usd")?);
        result = scan.step(key, &rows[..=i], &values, &p);
    }
    Ok(result)
}
