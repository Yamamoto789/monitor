//! Standardized duration sensitivity and optional explicitly supplied portfolio.
use crate::core::*;
use serde_json::{Value as V, json};

pub fn standardized_dv01(market_value: f64, modified_duration: f64) -> f64 {
    modified_duration * market_value * 0.0001
}
pub fn duration_pnl(dv01: f64, yield_change_bp: f64) -> f64 {
    -dv01 * yield_change_bp
}
pub fn duration_percentage_shock(modified_duration: f64, yield_change_decimal: f64) -> f64 {
    -modified_duration * yield_change_decimal
}

pub fn portfolio_mode(p: &V, delta: Option<f64>, fx: Option<f64>) -> V {
    let required = [
        "currency",
        "dv01",
        "hedge_ratio",
        "leverage",
        "market_value",
        "nav",
    ];
    let missing = required
        .iter()
        .filter(|&&k| p.get(k).is_none())
        .collect::<Vec<_>>();
    if !missing.is_empty() {
        let mut v = json!({
            "active": false,
            "status": "INACTIVE_REQUIRES_EXPLICIT_INPUT",
            "required_fields": required,
            "actual_loss_claim": false
        });
        if fields(p).next().is_some() {
            v["status"] = json!("INVALID_MISSING_EXPLICIT_INPUT");
            v["missing_fields"] = json!(missing)
        }
        return v;
    }
    let pnl = delta.map(|d| duration_pnl(f(&p["dv01"]), d));
    let nav = f(&p["nav"]);
    let exposure = f(&p["market_value"]) * f(&p["leverage"]);
    json!({
        "active": true,
        "status": OK,
        "input_source": "USER_SUPPLIED_EXPLICIT",
        "estimated_duration_pnl": pnl,
        "duration_loss_to_nav": pnl.filter(|_|nav!=0.).map(|x|x/nav),
        "fx_pnl_proxy": fx.map(|x|exposure*x*(1.-f(&p["hedge_ratio"]))),
        "actual_loss_claim": false,
        "semantics": "Estimate for the explicit user-supplied portfolio only; not an industry or hedge-fund flow estimate."
    })
}
fn instrument(r: &[V], market: &str, maturity: &str, c: &V) -> V {
    let p = &c["duration"];
    let id = format!("{market}{maturity}");
    let md = f(&p["modified_duration_proxies"][&id]);
    let notional = f(&c["benchmark_notional_usd"]);
    let dv01 = standardized_dv01(notional, md);
    let a = values(r);
    let mut base = json!({
        "id": id,
        "market": market,
        "maturity": maturity,
        "status": NA,
        "score": null,
        "level": NA,
        "current_yield_pct": a.last(),
        "modified_duration": md,
        "duration_method": "CONFIGURED_POINT_IN_TIME_PROXY_NOT_HISTORICAL_INSTRUMENT_DURATION",
        "benchmark_notional_usd": notional,
        "standardized_dv01_usd_per_bp": dv01,
        "shocks": {},
        "observation": last(r),
        "limitations": [
            "Modified duration is a documented configurable proxy, not a point-in-time instrument duration history.",
            "Standardized P&L is per benchmark notional and is not an estimate of any fund's actual loss or selling."
        ]
    });
    if a.is_empty() {
        return base;
    }
    let mut scores = json!({});
    let horizons = list(&p["horizons"]);
    for h in horizons.iter().map(n).filter(|&h| a.len() > h) {
        let changes = differences(&a, h, 100.);
        let sample = tail(&changes, n(&p["history_limit"]));
        let delta = *changes.last().unwrap();
        let shock = duration_percentage_shock(md, delta / 10000.);
        let losses = sample
            .iter()
            .map(|x| (-duration_percentage_shock(md, x / 10000.)).max(0.))
            .collect::<Vec<_>>();
        let percentile = rank((-shock).max(0.), &losses);
        let multiplier = f(&p[if shock < 0. {
            "loss_direction_multiplier"
        } else {
            "gain_direction_multiplier"
        }]);
        let stress = (percentile * multiplier).clamp(0., 100.);
        scores[h.to_string()] = json!(stress);
        base["shocks"][format!("{h}d")] = json!({
            "yield_change_bp": delta,
            "standardized_pnl_usd": duration_pnl(dv01,delta),
            "percentage_duration_shock": shock,
            "percentage_duration_shock_pct": shock*100.,
            "loss_percentile": percentile,
            "z_score": z(delta,sample),
            "direction": direction(Some(delta)),
            "stress_score": stress,
            "history_observations": sample.len()
        });
    }
    let score = weighted(&scores, &p["horizon_weights"]).0;
    let dir = direction(num(
        &pick(&base["shocks"]["5d"], &base["shocks"]["1d"])["yield_change_bp"],
    ));
    extend(
        base,
        json!({
            "status": if score.is_some(){OK}else{PART},
            "score": score,
            "level": level(score),
            "direction": dir,
            "completeness": fields(&scores).count() as f64/horizons.len() as f64
        }),
    )
}
fn market(data: &Series, k: &str, map: &V, c: &V) -> V {
    let w = &c["duration"]["maturity_weights"];
    let mut inst = vec![];
    let (mut total, mut available, mut shock_weight) = (vec![], vec![], vec![]);
    let (mut scores, mut moves, mut have, mut missing) = (vec![], vec![], vec![], vec![]);
    for (maturity, series) in fields(map) {
        let item = instrument(rows(data, s(series)), &k.to_uppercase(), maturity, c);
        let weight = f(&w[maturity]);
        total.push(weight);
        if let Some(score) = num(&item["score"]) {
            available.push(weight);
            scores.push(score * weight);
            have.push(maturity);
            if let Some(delta) = num(&item["shocks"]["5d"]["percentage_duration_shock_pct"]) {
                moves.push(delta * weight);
                shock_weight.push(weight)
            }
        } else {
            missing.push(maturity)
        }
        inst.push(item);
    }
    let (total, denom, sd) = (sum(total), sum(available), sum(shock_weight));
    let score = (denom != 0.).then(|| sum(scores) / denom);
    let shock = (sd != 0.).then(|| sum(moves) / sd);
    let obs = inst.iter().map(|v| &v["observation"]).collect::<Vec<_>>();
    let q = quality(&obs, &[], &c["quality"]);
    json!({
        "id": format!("{k}_duration"),
        "market": k.to_uppercase(),
        "status": status(missing.is_empty(),!have.is_empty()),
        "score": score,
        "level": level(score),
        "instruments": inst,
        "duration_shock_5d_pct": shock,
        "completeness": if total!=0.{denom/total}else{0.},
        "configured_maturity_weights": w,
        "available_maturities": have,
        "missing_maturities": missing,
        "standardized_only": true,
        "data_freshness": f(&q["freshness"]["score"])/100.,
        "source_quality": f(&q["source_quality_score"])/100.
    })
}
fn cross(us: &V, jp: &V) -> V {
    let (x, y) = (&us["duration_shock_5d_pct"], &jp["duration_shock_5d_pct"]);
    let (a, b) = (us["score"].is_number(), jp["score"].is_number());
    json!({
        "name": "Cross-Market Duration Dislocation",
        "position_direction": null,
        "ust_duration_stress": us["score"],
        "jgb_duration_stress": jp["score"],
        "ust_duration_shock_5d_pct": x,
        "jgb_duration_shock_5d_pct": y,
        "relative_duration_shock": num(x).zip(num(y)).map(|(x,y)|x-y),
        "status": status(a&&b,a||b),
        "semantics": "DV01-normalized stress comparison; not portfolio P&L and no trade direction is assumed."
    })
}
pub fn duration(data: &Series, c: &V) -> V {
    let p = &c["duration"];
    let w = &p["market_weights"];
    let mut markets = json!({});
    let mut expected = vec![];
    let mut scores = json!({});
    for (k, map) in fields(&p["series"]) {
        markets[k] = market(data, k, map, c);
        expected.extend(fields(map).map(|(_, id)| s(id)));
    }
    for (k, _) in fields(w) {
        scores[k] = markets[k]["score"].clone()
    }
    let (score, weights) = weighted(&scores, w);
    let complete = sum(fields(w).map(|(k, v)| f(v) * f(&markets[k]["completeness"])))
        / sum(fields(w).map(|(_, v)| f(v)));
    let avg = |key: &str| {
        average(
            fields(&markets)
                .filter(|(_, m)| m["score"].is_number())
                .map(|(_, m)| f(&m[key])),
        )
        .unwrap_or_default()
    };
    let dir = direction(
        average(fields(&markets).filter_map(|(_, m)| num(&m["duration_shock_5d_pct"]))).map(|x| -x),
    );
    let obs = fields(&markets)
        .flat_map(|(_, m)| list(&m["instruments"]))
        .map(|x| &x["observation"])
        .collect::<Vec<_>>();
    let q = quality(&obs, &expected, &c["quality"]);
    let full = fields(&markets).all(|(_, v)| v["status"] == OK);
    extend(
        q,
        json!({
            "id": "duration",
            "name": "Global Duration Stress",
            "status": status(full,score.is_some()),
            "score": score,
            "level": level(score),
            "direction": dir,
            "markets": markets,
            "ust": markets["ust"],
            "jgb": markets["jgb"],
            "cross_market": cross(&markets["ust"],&markets["jgb"]),
            "component_completeness": complete,
            "data_freshness": avg("data_freshness"),
            "source_quality": avg("source_quality"),
            "configured_market_weights": w,
            "effective_market_weights": weights["effective_weights"],
            "benchmark_notional_usd": c["benchmark_notional_usd"],
            "standardized_only": true,
            "methodology": extend(method("duration"),json!({"parameters":p})),
            "limitations": [
                "Duration proxies are configurable approximations, not a historical instrument-duration series.",
                "Missing JGB data reduce completeness; they are not replaced with zero or neutral stress."
            ]
        }),
    )
}
