use crate::core::*;
use chrono::{Datelike, NaiveDate};
use serde_json::{Value as V, json};
use std::collections::BTreeMap;

fn calendar(day: NaiveDate) -> V {
    let distance = |month: u32| {
        let mut d = day;
        let mut count = 0;
        while let Some(next) = d
            .succ_opt()
            .filter(|d| d.year() == day.year() && d.month() <= month)
        {
            if next.weekday().num_days_from_monday() < 5 {
                count += 1
            }
            d = next;
        }
        count
    };
    let m = distance(day.month());
    let q = distance(day.month().div_ceil(3) * 3);
    let y = distance(12);
    json!({
        "business_days_to_month_end": m,
        "business_days_to_quarter_end": q,
        "business_days_to_year_end": y,
        "near_month_end": m<=2,
        "near_quarter_end": q<=2,
        "near_year_end": y<=3,
        "calendar_noise_possible": m.min(q).min(y)<=2
    })
}

pub fn funding(data: &Series, srf: &[V], cutoff: Time) -> V {
    let (mut metrics, mut scores, mut obs, mut moves) = (json!({}), vec![], vec![], vec![]);
    for (id, l, r) in [
        ("sofr_iorb", "SOFR", "IORB"),
        ("effr_iorb", "EFFR", "IORB"),
        ("tgcr_iorb", "TGCRRATE", "IORB"),
        ("sofr_tgcr", "SOFR", "TGCRRATE"),
    ] {
        let pairs = paired(rows(data, l), rows(data, r));
        let Some(&(left, right)) = pairs.last() else {
            metrics[id] = json!({"status": NA});
            continue;
        };
        let a = pairs
            .iter()
            .map(|(x, y)| (value(x) - value(y)) * 100.)
            .collect::<Vec<_>>();
        let x = *a.last().unwrap();
        let p = rank(x, tail(&a, 2520));
        let sma = |k| (a.len() >= k).then(|| mean(tail(&a, k))).flatten();
        let positives = |k| tail(&a, k).iter().filter(|&&v| v > 0.).count();
        let delta = change(&a, 20);
        metrics[id] = json!({
            "status": OK,
            "current_bps": x,
            "sma_5_bps": sma(5),
            "sma_10_bps": sma(10),
            "sma_20_bps": sma(20),
            "change_20d_bps": delta,
            "z_60d": z(x,tail(&a,60)),
            "z_90d": z(x,tail(&a,90)),
            "historical_percentile": p,
            "positive_days_10": positives(10),
            "positive_days_20": positives(20),
            "consecutive_positive_days": a.iter().rev().take_while(|&&v|v>0.).count(),
            "units": "basis points",
            "formula": format!("({l} - {r}) * 100")
        });
        moves.extend(delta);
        scores.push((p * 0.7 + 5. * positives(20) as f64 * 0.3).clamp(0., 100.));
        obs.extend([left, right]);
    }
    let a = values(srf);
    let x = a.last().copied();
    let p = x.map(|x| rank(x, &a));
    let total = |k| x.map(|_| sum(tail(&a, k).iter().copied()));
    metrics["srf"] = json!({
        "status": if x.is_some(){OK}else{NA},
        "current_usd_mn": x,
        "sum_5": total(5),
        "sum_20": total(20),
        "max_20": tail(&a,20).iter().copied().reduce(f64::max),
        "nonzero_days_20": tail(&a,20).iter().filter(|&&v|v>0.).count(),
        "historical_percentile": p
    });
    if let Some(p) = p {
        obs.push(last(srf));
        scores.push(if x.unwrap() > 0. { p } else { 0. })
    }
    metrics["calendar_flags"] = calendar(cutoff.date_naive());
    component(
        "funding_stress",
        mean(&scores),
        direction(mean(&moves)),
        metrics,
        &obs,
        &["Spread stress uses persistence plus rolling percentile, not a single hard threshold."],
        &[
            "Reference lines such as +5bp are context only, not validated crisis triggers.",
            "Quarter/month/year-end flags identify possible calendar noise rather than remove observations.",
        ],
    )
}
fn weekly_changes(a: &[f64], divisor: f64) -> V {
    let mut result = json!({});
    for h in [1, 4, 13, 26] {
        result[format!("{h}w")] = json!(change(a, h).map(|v| v / divisor))
    }
    result
}
fn scarcity_metric(a: &[f64], units: &str) -> V {
    let a = tail(a, 520);
    let x = *a.last().unwrap();
    let p = rank(x, a);
    let label = [10, 5, 3, 1]
        .iter()
        .find(|&&years| a.len() >= years * 52)
        .map(|v| format!("{v}Y"))
        .unwrap_or_else(|| format!("{} observations", a.len()));
    json!({
        "value": x,
        "units": units,
        "direction": direction(change(a,4).map(|x|-x)),
        "historical_percentile": p,
        "stress_percentile": 100.-p,
        "z_score": z(x,a),
        "historical_window": label,
        "observations": a.len()
    })
}
pub fn reserves(data: &Series) -> V {
    let (r, a) = (rows(data, "WRESBAL"), rows(data, "TLAACBW027SBOG"));
    let levels = values(r);
    let ratios = paired(r, a)
        .iter()
        .filter(|(_, y)| value(y) != 0.)
        .map(|(x, y)| (value(x) / 1000.) / value(y))
        .collect::<Vec<_>>();
    if ratios.is_empty() {
        return component(
            "reserve_scarcity",
            None,
            NA,
            json!({}),
            &r.iter().chain(a).collect::<Vec<_>>(),
            &[],
            &["WRESBAL and bank-assets history must overlap after publication-date filtering."],
        );
    }
    let l = scarcity_metric(&levels, "USD millions");
    let ratio = scarcity_metric(&ratios, "ratio");
    let score =
        100. - (f(&l["historical_percentile"]) * 0.4 + f(&ratio["historical_percentile"]) * 0.6);
    let peak = tail(&levels, 52).iter().copied().reduce(f64::max).unwrap();
    let metrics = json!({
        "reserve_level": l,
        "reserve_changes_usd_bn": weekly_changes(&levels,1000.),
        "drawdown_from_52w_peak_pct": (peak!=0.).then(||(levels.last().unwrap()/peak-1.)*100.),
        "reserve_to_bank_assets": ratio,
        "formula": "(WRESBAL USD mn / 1000) / TLAACBW027SBOG USD bn"
    });
    component(
        "reserve_scarcity",
        Some(score),
        direction(change(&ratios, 4).map(|v| -v)),
        metrics,
        &[last(r), last(a)],
        &["Lower and falling reserve/assets is treated as higher scarcity stress."],
        &["Bank-assets and reserves are weekly and enter only after their publication dates."],
    )
}
pub fn fed(data: &Series) -> V {
    let (w, t, r) = (
        rows(data, "WALCL"),
        rows(data, "WDTGAL"),
        rows(data, "RRPONTSYD"),
    );
    let (treasury, repo) = (by_date(t), by_date(r));
    let mut a = vec![];
    let mut latest = None;
    for asset in w {
        let d = day(asset);
        if let (Some(&t), Some((&date, &r))) = (treasury.get(d), repo.range(..=d).next_back()) {
            a.push(value(asset) - value(t) - value(r) * 1000.);
            latest = Some((
                asset,
                t,
                r,
                if date == d {
                    "same_wednesday".to_owned()
                } else {
                    format!("previous_business_day:{date}")
                },
            ));
        }
    }
    let Some((asset, t, r, align)) = latest else {
        return component(
            "fed_liquidity_proxy",
            None,
            NA,
            json!({}),
            &w.iter().chain(t).chain(r).collect::<Vec<_>>(),
            &[
                "WALCL and WDTGAL must align on Wednesday; RRP may use disclosed previous-business-day fallback.",
            ],
            &["This is a balance-sheet proxy, not official or true net liquidity."],
        );
    };
    let x = *a.last().unwrap();
    let deltas = differences(&a, 13, 1.);
    let score = deltas.last().map(|&x| 100. - rank(x, &deltas));
    let dir = direction(change(&a, 4));
    let metrics = json!({
        "level_usd_mn": x,
        "changes_usd_mn": weekly_changes(&a,1.),
        "rate_of_change_13w_pct": change(&a,13).and_then(|v|{let base=a[a.len()-14];(base!=0.).then(||v/base*100.)}),
        "level_percentile": rank(x,tail(&a,520)),
        "trend": dir,
        "rrp_alignment": align,
        "formula": "WALCL_mn - WDTGAL_mn - RRPONTSYD_bn * 1000",
        "components": {
            "walcl_usd_mn": asset["value"],
            "tga_usd_mn": t["value"],
            "rrp_usd_bn": r["value"]
        }
    });
    component(
        "fed_liquidity_proxy",
        score,
        dir,
        metrics,
        &[asset, t, r],
        &["RRP is converted from USD billions to USD millions before subtraction."],
        &["This is a transparent proxy, not the Federal Reserve's official liquidity measure."],
    )
}
pub fn rates(data: &Series) -> V {
    let (mut m, mut scores, mut obs) = (json!({}), vec![], vec![]);
    for k in ["DGS10", "DFII10", "T10YIE", "DGS2"] {
        let r = rows(data, k);
        let a = values(r);
        if a.is_empty() {
            m[k] = json!({"status": NA});
            continue;
        }
        let changes = differences(&a, 5, 100.);
        let abs = tail(&changes, 2520)
            .iter()
            .map(|v| v.abs())
            .collect::<Vec<_>>();
        let p = abs.last().map(|&v| rank(v, &abs));
        let bp = |h| change(&a, h).map(|v| v * 100.);
        m[k] = json!({
            "level_pct": a.last(),
            "changes": {"1d_bps": bp(1), "5d_bps": bp(5), "20d_bps": bp(20)},
            "shock_z_5d": bp(5).map(|v|z(v,tail(&changes,252))),
            "absolute_shock_percentile": p,
            "historical_observations": a.len()
        });
        obs.push(last(r));
        if matches!(k, "DGS10" | "DFII10")
            && let Some(p) = p
        {
            scores.push(if bp(5).unwrap() > 0. { p } else { 0. })
        }
    }
    let bp = |k: &str| num(&m[k]["changes"]["5d_bps"]);
    let (real, nominal, be) = (bp("DFII10"), bp("DGS10"), bp("T10YIE"));
    let driver = match (real, be) {
        (Some(x), Some(y)) if x.abs() >= y.abs() => "REAL_YIELD",
        (_, Some(_)) => "INFLATION_BREAKEVEN",
        _ => NA,
    };
    m["decomposition"] = json!({
        "nominal_10y_change_5d_bps": nominal,
        "real_10y_change_5d_bps": real,
        "breakeven_change_5d_bps": be,
        "dominant_driver": driver,
        "identity_note": "DGS10 is approximately real yield + breakeven; series may not match exactly."
    });
    component(
        "rates_stress",
        mean(&scores),
        direction(real),
        m,
        &obs,
        &["Real-yield shock has priority in the configurable stress score."],
        &[
            "US10Y 5% is a reference line only, not a validated crash trigger.",
            "MOVE remains unavailable without a licensed provider.",
        ],
    )
}
pub fn dollar(data: &Series) -> Result<V, String> {
    let r = rows(data, "DTWEXBGS");
    let a = values(r);
    if a.len() < 21 {
        return Ok(component(
            "dollar_stress",
            None,
            NA,
            json!({}),
            &r.iter().collect::<Vec<_>>(),
            &[],
            &["At least 21 published daily observations are required."],
        ));
    }
    let vols = rv(&a, 20, 252.)?;
    let vol = *vols.last().unwrap();
    let vp = rank(vol, tail(&vols, 2520));
    let mut m = json!({
        "level": a.last(),
        "returns": {},
        "z_scores": {},
        "return_percentiles": {},
        "realized_volatility_20d": vol,
        "rv20_percentile": vp
    });
    for h in [1, 5, 20] {
        let k = format!("{h}d");
        let history = a
            .iter()
            .skip(h)
            .zip(&a)
            .map(|(x, y)| x / y - 1.)
            .collect::<Vec<_>>();
        let x = *history.last().unwrap();
        m["returns"][&k] = json!(x);
        m["z_scores"][&k] = json!(z(x, tail(&history, 252)));
        m["return_percentiles"][&k] = json!(rank(x, tail(&history, 2520)));
    }
    let score = f(&m["return_percentiles"]["5d"]) * 0.65 + vp * 0.35;
    Ok(component(
        "dollar_stress",
        Some(score),
        direction(pct(&a, 5)),
        m,
        &[last(r)],
        &["Rapid broad-dollar appreciation and high realized volatility raise stress."],
        &["DTWEXBGS is a price-derived funding-stress proxy, not direct dollar-funding flow."],
    ))
}
pub fn inflation(data: &Series) -> V {
    let oil = rows(data, "DCOILWTICO");
    let a = values(oil);
    let mut obs = oil.last().into_iter().collect::<Vec<_>>();
    let mut m = json!({
        "wti": {
            "level_usd_per_barrel": a.last(),
            "change_5d": pct(&a,5),
            "change_20d": pct(&a,20)
        }
    });
    for (k, id) in [
        ("breakeven_10y", "T10YIE"),
        ("nominal_10y", "DGS10"),
        ("real_10y", "DFII10"),
    ] {
        let r = rows(data, id);
        let a = values(r);
        m[k] = json!({
            "level_pct": a.last(),
            "change_5d_bps": change(&a,5).map(|x|x*100.),
            "change_20d_bps": change(&a,20).map(|x|x*100.)
        });
        obs.extend(r.last());
    }
    let mut result = component(
        "inflation_context",
        None,
        direction(pct(&a, 5)),
        m,
        &obs,
        &["Context panel is deliberately excluded from the Macro Stress composite score."],
        &["Co-movement does not establish that oil caused yield or equity moves."],
    );
    if !obs.is_empty() {
        result["status"] = json!(OK)
    }
    result
}

// Keep contracts from one settlement date only. Last duplicate expiration wins.
pub(crate) fn standard_vx(input: &V, t: Time) -> Vec<V> {
    let d = t.date_naive().to_string();
    let mut latest = "";
    let mut curve = BTreeMap::new();
    for r in list(input) {
        let prefix = |x: &str| x.get(..10).unwrap_or(x).to_owned();
        let expiry = prefix(s(pick(&r["expiration"], &r["expiry"])));
        let observed = day(r).get(..10).unwrap_or(day(r));
        let published = s(&r["published_at"]);
        let Some(settle) = num(pick(&r["settlement"], &r["price"])) else {
            continue;
        };
        if settle <= 0.
            || expiry.parse::<NaiveDate>().is_err()
            || expiry < d
            || observed > d.as_str()
            || observed < latest
            || prefix(published) > d
            || (!published.is_empty() && !timestamp(published).is_ok_and(|v| v <= t))
            || r["is_weekly"] == true
            || s(&r["symbol"]).to_uppercase().contains("VXW")
            || r["contract_type"] == "weekly"
        {
            continue;
        }
        if observed > latest {
            latest = observed;
            curve.clear()
        }
        curve.insert(
            expiry.clone(),
            extend(
                r.clone(),
                json!({"expiration": expiry, "settlement": settle, "standard_monthly": true}),
            ),
        );
    }
    curve.into_values().take(3).collect()
}
pub fn volatility(input: &V, t: Time) -> Result<V, String> {
    let (a, b) = (pit(&input["vix"], t)?, pit(&input["vix3m"], t)?);
    let ratios = paired(&a, &b)
        .into_iter()
        .filter(|(_, r)| value(r) != 0.)
        .map(|(l, r)| value(l) / value(r))
        .collect::<Vec<_>>();
    let contracts = standard_vx(&input["vx_contracts"], t);
    let mut m = json!({
        "vix_vix3m": {"status": NA},
        "vx_curve": {
            "status": NA,
            "reason": "Three actual standard-month VX contracts were not supplied"
        }
    });
    let (mut scores, mut obs) = (vec![], vec![]);
    if let Some(&x) = ratios.last() {
        let p = rank(x, tail(&ratios, 2520));
        m["vix_vix3m"] = json!({
            "value": x,
            "inverted": x>1.,
            "days_above_one_20": tail(&ratios,20).iter().filter(|&&v|v>1.).count(),
            "consecutive_days_above_one": ratios.iter().rev().take_while(|&&v|v>1.).count(),
            "historical_percentile": p,
            "formula": "VIX / VIX3M",
            "interpretation": "SPX implied-volatility term structure only"
        });
        scores.push(p);
        obs.extend([last(&a), last(&b)]);
    }
    let mut roles = vec![];
    if contracts.len() == 3 {
        let [x, y, z] = [0, 1, 2].map(|i| f(&contracts[i]["settlement"]));
        m["vx_curve"] = json!({
            "vx1": x,
            "vx2": y,
            "vx3": z,
            "vx1_vx2": x/y,
            "vx1_vx3": x/z,
            "slope_vx3_minus_vx1": z-x,
            "state": if x>y&&y>z{"BACKWARDATION"}else if x<y&&y<z{"CONTANGO"}else{"FLAT_OR_MIXED"},
            "contracts": contracts,
            "standard_monthly_only": true,
            "historical_roll_rule": pick(&input["historical_roll_rule"],&json!("UNAVAILABLE_NOT_INFERRED"))
        });
        scores.push((50. + (x / z - 1.) * 1000.).clamp(0., 100.));
        for (i, mut r) in contracts.into_iter().enumerate() {
            r["series_id"] = json!(format!("VX{}", i + 1));
            if !r["metadata"].is_object() {
                r["metadata"] = json!({})
            }
            r["metadata"]["actual_contract_symbol"] = r["symbol"].clone();
            roles.push(r);
        }
        obs.extend(roles.iter());
    }
    let mut result = component(
        "volatility_term",
        mean(&scores),
        direction(change(&ratios, 5)),
        m,
        &obs,
        &["VIX/VIX3M and VX futures term structure are separate signals."],
        &[
            "Inversion is a stress state, not a guaranteed market bottom.",
            "Historical VX uses actual requested-date CFE settlements; continuous-futures rolls are not inferred.",
        ],
    );
    if scores.len() == 1 {
        result["status"] = json!(PART)
    }
    Ok(result)
}
