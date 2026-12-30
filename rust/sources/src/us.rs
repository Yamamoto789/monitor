use super::*;
use chrono::NaiveDate;
use chrono_tz::America::New_York;

type Num = Option<f64>;
fn last<'a>(columns: &'a V, key: &str) -> &'a V {
    a(&columns[key]).last().unwrap_or(&V::Null)
}
fn latest(columns: &V, key: &str) -> Num {
    last(columns, key).as_f64()
}
fn change(current: Num, prior: Num) -> Num {
    Some((current? / prior.filter(|&x| x != 0.)? - 1.) * 100.)
}
fn direction(change: Num) -> &'static str {
    match change {
        None => "UNAVAILABLE",
        Some(v) if v > 0.25 => "RISING",
        Some(v) if v < -0.25 => "FALLING",
        _ => "STABLE",
    }
}
fn median(xs: &mut [f64]) -> f64 {
    xs.sort_by(f64::total_cmp);
    (xs[xs.len() / 2] + xs[(xs.len() - 1) / 2]) / 2.
}
fn progress(peak: f64, current: f64, base: f64) -> f64 {
    if peak > base {
        ((peak - current) / (peak - base) * 100.).clamp(0., 100.)
    } else {
        0.
    }
}
fn percentile(xs: &[f64], current: f64) -> f64 {
    let mut count = 0.;
    for &x in xs {
        if x < current {
            count += 1.
        } else if x == current {
            count += 0.5
        }
    }
    count / xs.len() as f64 * 100.
}
fn zscore(xs: &[f64], current: f64) -> f64 {
    // Center before accumulation to preserve precision on nearly constant series.
    let count = xs.len() as f64;
    let origin = xs[0];
    let delta = xs.iter().map(|x| x - origin).sum::<f64>() / count;
    let sigma = (xs.iter().map(|x| (x - origin - delta).powi(2)).sum::<f64>() / count).sqrt();
    if sigma == 0. {
        0.
    } else {
        (current - (origin + delta)) / sigma
    }
}
fn unwind(out: &mut V, keys: [&str; 3], mut sample: Vec<f64>, current: Num) {
    let stats = if let Some(x) = current {
        let base = median(&mut sample);
        let peak = *sample.last().unwrap();
        [Some(peak), Some(base), Some(progress(peak, x, base))]
    } else {
        [None; 3]
    };
    for (key, value) in keys.into_iter().zip(stats) {
        push(out, key, json!(value))
    }
}
fn fixed(finra: &V, key: &str) -> V {
    let days = a(&finra["d"]);
    let pairs: Vec<_> = days
        .iter()
        .zip(a(&finra[key]))
        .skip(days.len().saturating_sub(120))
        .filter_map(|(day, value)| Some((day, value.as_f64()?)))
        .collect();
    let mut result = json!({
        "progress": null,
        "baseline": null,
        "baseline_date": null,
        "peak": null,
        "peak_date": null,
        "current": pairs.last().map(|p| p.1),
        "status": "UNAVAILABLE"
    });
    if pairs.len() < 3 {
        return result;
    }
    let mut peak = 0;
    for i in 1..pairs.len() {
        if pairs[i].1 > pairs[peak].1 {
            peak = i
        }
    }
    let (day, high) = pairs[peak];
    result["peak"] = json!(high);
    result["peak_date"] = day.clone();
    if peak == 0 {
        result["status"] = json!("UNAVAILABLE_INVALID_BASELINE");
        return result;
    }
    let base = median(&mut pairs[..peak].iter().map(|p| p.1).collect::<Vec<_>>());
    let pct = (high > base).then(|| progress(high, pairs.last().unwrap().1, base));
    put(
        &mut result,
        json!({
            "progress": pct,
            "baseline": base,
            "baseline_date": pairs[peak-1].0,
            "status": if pct.is_some() { "AVAILABLE" } else { "UNAVAILABLE_INVALID_BASELINE" },
            "methodology_version": "finra-fixed-normalization/1.0"
        }),
    );
    result
}
fn push(out: &mut V, key: &str, value: V) {
    if out.get(key).is_none() {
        out[key] = json!([])
    }
    out[key].as_array_mut().unwrap().push(value)
}
fn finra(rows: Vec<V>, now: DateTime<Utc>) -> Result<V> {
    let mut out = V::Null;
    let month = now.with_timezone(&New_York).format("%Y-%m").to_string();
    let mut ratios: Vec<Num> = vec![];
    let mut debits: Vec<f64> = vec![];
    for row in rows {
        let day = s(&row["as_of"]);
        if day >= month.as_str() {
            continue;
        }
        let (published, quality) = calendar::finra(day, now)?;
        let [debt, cash, margin] = [
            "debit_balance_usd",
            "cash_free_credit_usd",
            "margin_free_credit_usd",
        ]
        .map(|k| row[k].as_f64().unwrap() / 1e9);
        let credit = cash + margin;
        let ratio = (credit != 0.).then(|| debt / credit);
        let i = ratios.len();
        let debt_change = change(Some(debt), debits.last().copied());
        let credit_change = change(Some(credit), latest(&out, "freeTotal"));
        debits.push(debt);
        ratios.push(ratio);
        let peak = debits[i.saturating_sub(11)..]
            .iter()
            .copied()
            .fold(f64::NEG_INFINITY, f64::max);
        let values = |months| {
            ratios[i.saturating_sub(months)..]
                .iter()
                .copied()
                .flatten()
                .collect::<Vec<_>>()
        };
        let sample = values(119);
        let lag = |n| change(ratio, i.checked_sub(n).and_then(|j| ratios[j]));
        for (key, value) in [
            ("d", json!(day)),
            ("debit", json!(debt)),
            ("freeCash", json!(cash)),
            ("freeMargin", json!(margin)),
            ("freeTotal", json!(credit)),
            ("publicationDate", json!(published)),
            ("publicationDateQuality", json!(quality)),
            ("netDebit", json!(debt - credit)),
            ("r2", json!(ratio)),
            ("p5", json!(ratio.map(|x| percentile(&values(59), x)))),
            ("p10", json!(ratio.map(|x| percentile(&sample, x)))),
            ("r2ChangeMoM", json!(lag(1))),
            ("r2Change3M", json!(lag(3))),
            ("r2ChangeYoY", json!(lag(12))),
            ("debtChange", json!(debt_change)),
            ("creditChange", json!(credit_change)),
            ("drawdown12m", json!(change(Some(debt), Some(peak)))),
        ] {
            push(&mut out, key, value)
        }
        unwind(
            &mut out,
            ["r2Peak10y", "r2Baseline10y", "r2UnwindProgress10y"],
            sample,
            ratio,
        )
    }
    Ok(out)
}
fn cftc(root: &Path, reports: Reports, errors: &mut Vec<String>) -> V {
    if reports.is_empty() {
        return V::Null;
    }
    let cal = calendar::load(root);
    let mut out = V::Null;
    let mut days: Vec<String> = vec![];
    let (mut crowd, mut gross, mut combined) = (vec![], vec![], vec![]);
    for (day, contracts) in reports {
        let mut totals = [0.0; 7];
        for row in contracts {
            for (sum, key) in totals.iter_mut().zip([
                "open_interest",
                "asset_long",
                "asset_short",
                "asset_spread",
                "leveraged_long",
                "leveraged_short",
                "leveraged_spread",
            ]) {
                *sum += row[key].as_f64().unwrap()
            }
        }
        let [oi, al, ash, _, ll, ls, lsp] = totals;
        let (publication, available, quality) = match cal
            .as_ref()
            .map_err(Clone::clone)
            .and_then(|c| calendar::cftc(&day, c))
        {
            Ok(value) => value,
            Err(e) => {
                errors.push(e);
                continue;
            }
        };
        if oi == 0. {
            errors.push(format!("Invalid CFTC open interest: {day}"));
            continue;
        }
        let asset_net = (al - ash) / oi * 100.;
        let net = (ll - ls) / oi * 100.;
        let exposure = (ll + ls) / oi * 100.;
        // Use a five-calendar-year window, independent of the reporting cadence.
        let cutoff = format!("{:04}{}", day[..4].parse::<i32>().unwrap() - 5, &day[4..]);
        let start = days.partition_point(|v| v <= &cutoff);
        days.push(day.clone());
        crowd.push(net.abs());
        gross.push(exposure);
        combined.push(asset_net + net);
        let z = zscore(&combined[start..], asset_net + net);
        for (source, x) in [
            ("leveragedLong", ll),
            ("leveragedShort", ls),
            ("leveragedGross", exposure),
            ("leveragedNet", net),
        ] {
            let diff = latest(&out, source).map(|prev| x - prev);
            push(&mut out, &format!("{source}Change"), json!(diff));
            push(&mut out, source, json!(x));
        }
        for (key, value) in [
            ("d", json!(day)),
            ("publicationDate", json!(publication)),
            ("availableAt", json!(available)),
            ("publicationDateQuality", json!(quality)),
            ("assetNet", json!(asset_net)),
            ("combinedNet", json!(asset_net + net)),
            ("leveragedSpread", json!(lsp)),
            ("leveragedLongToOi", json!(ll / oi * 100.)),
            ("leveragedShortToOi", json!(ls / oi * 100.)),
            ("assetGross", json!((al + ash) / oi * 100.)),
            ("leveragedSpreadToOi", json!(lsp / oi * 100.)),
            (
                "leveragedGrossP5y",
                json!(percentile(&gross[start..], exposure)),
            ),
            (
                "leveragedCrowdingP5y",
                json!(percentile(&crowd[start..], net.abs())),
            ),
            ("combinedZ5y", json!(z)),
            ("equityLsBetaProxy", json!((0.5 + z / 6.).clamp(0., 1.))),
        ] {
            push(&mut out, key, value)
        }
        unwind(
            &mut out,
            [
                "leveragedAbsPeak5y",
                "leveragedAbsBaseline5y",
                "leveragedUnwindProgress5y",
            ],
            crowd[start..].to_vec(),
            Some(net.abs()),
        )
    }
    out
}
fn retail(columns: &V, now: DateTime<Utc>) -> V {
    let [mom, quarter, yoy] =
        ["r2ChangeMoM", "r2Change3M", "r2ChangeYoY"].map(|key| latest(columns, key));
    let published = last(columns, "publicationDate");
    let age = s(published)
        .get(..10)
        .and_then(|v| v.parse::<NaiveDate>().ok())
        .map(|d| (now.date_naive() - d).num_days());
    json!({
        "value": latest(columns, "r2"),
        "mom_change_pct": mom,
        "three_month_change_pct": quarter,
        "yoy_change_pct": yoy,
        "percentile_5y": latest(columns, "p5"),
        "percentile_10y": latest(columns, "p10"),
        "direction": direction(quarter.or(mom)),
        "direction_1m": direction(mom),
        "direction_3m": direction(quarter),
        "direction_yoy": direction(yoy),
        "margin_debt_usd": latest(columns, "debit").map(|x| x * 1e9),
        "free_credit_usd": latest(columns, "freeTotal").map(|x| x * 1e9),
        "as_of": last(columns, "d"),
        "published_at": published,
        "publication_quality": last(columns, "publicationDateQuality"),
        "age_days": age,
        "freshness": match age { Some(x) if x<=45 => "FRESH", Some(x) if x<=70 => "WARNING", _ => "STALE" },
        "frequency": "monthly",
        "formula": "margin_debt / (cash_free_credit + margin_free_credit)",
        "history_months": a(&columns["d"]).len()
    })
}
fn funds(columns: &V) -> V {
    let [long, short, gross, net] = [
        "leveragedLongChange",
        "leveragedShortChange",
        "leveragedGrossChange",
        "leveragedNetChange",
    ]
    .map(|k| latest(columns, k));
    json!({
        "gross_exposure_change_pct_oi": gross,
        "long_reduction_contracts": long.map(|x|(-x).max(0.)),
        "short_increase_contracts": short.map(|x|x.max(0.)),
        "short_reduction_contracts": short.map(|x|(-x).max(0.)),
        "net_position_change_pct_oi": net,
        "deleveraging": long.is_some_and(|x|x<0.),
        "gross_deleveraging": gross.is_some_and(|x|x<0.),
        "bearish_short_build": short.is_some_and(|x|x>0.),
        "net_change_semantics": "positioning_shift_only",
        "participant_label": "CFTC Leveraged Funds",
        "not_cta": true,
        "as_of": last(columns, "d"),
        "published_at": last(columns, "availableAt")
    })
}
pub(super) fn dashboard(root: &Path, symbol: &str, data: History, now: DateTime<Utc>) -> Result<V> {
    let mut provider_errors = data.errors;
    let margin = match data.margin {
        Ok(rows) => rows,
        Err(e) => {
            provider_errors.push(format!("FINRA: {e}"));
            vec![]
        }
    };
    if margin.is_empty() && data.reports.is_empty() {
        return Ok(json!({
            "schema_version": "leverage-dashboard/1.0",
            "status": "UNAVAILABLE",
            "market": US,
            "symbol": symbol,
            "summary": {
                "assessment_status": "UNAVAILABLE",
                "available_channels": 0,
                "total_channels": 10,
                "coverage_ratio": 0.,
                "confidence": "none",
                "experimental_public_proxy": {
                    "value": null,
                    "label": "experimental_public_proxy",
                    "enabled": false
                }
            },
            "finra": null,
            "cftc": null,
            "provider_errors": provider_errors,
            "warning": "Providers failed independently; no unavailable value was replaced with zero."
        }));
    }
    let fin = finra(margin, now)?;
    if fin.is_null() && data.reports.is_empty() {
        return Err("US leverage dashboard 沒有可用歷史".into());
    }
    let mut errors = vec![];
    let cot = cftc(root, data.reports, &mut errors);
    errors.extend(provider_errors);
    let count = usize::from(!fin.is_null()) + usize::from(!cot.is_null());
    let status = match count {
        2 => "PARTIAL",
        1 => "DEGRADED",
        _ => "UNAVAILABLE",
    };
    let dates = [last(&fin, "d"), last(&cot, "d")];
    let day = dates.iter().filter_map(|v| v.as_str()).max();
    let score = latest(&fin, "p10")
        .zip(latest(&cot, "leveragedCrowdingP5y"))
        .map(|(x, y)| 0.6 * x + 0.4 * y);
    let diverge = latest(&fin, "r2UnwindProgress10y")
        .zip(latest(&cot, "leveragedUnwindProgress5y"))
        .is_some_and(|(x, y)| (x - y).abs() >= 50.);
    let mut debt = fixed(&fin, "debit");
    let mut ratio = fixed(&fin, "r2");
    put(
        &mut debt,
        json!({
            "label_zh_hant": "融資餘額去槓桿進度",
            "formula": "(PeakDebt - CurrentDebt) / (PeakDebt - BaselineDebt) * 100",
            "uses_margin_debt_directly": true
        }),
    );
    put(
        &mut ratio,
        json!({
            "label_zh_hant": "散戶槓桿率正常化進度",
            "formula": "(PeakR2 - CurrentR2) / (PeakR2 - BaselineR2) * 100",
            "is_margin_debt_deleveraging": false,
            "warning": "R2 可因自由貸方餘額上升而下降，即使融資餘額未下降。"
        }),
    );
    let mut payload = json!({
        "schema_version": "leverage-dashboard/1.0",
        "status": status,
        "market": US,
        "symbol": symbol,
        "as_of": day,
        "provider_errors": errors,
        "summary": {
            "assessment_status": status,
            "available_channels": count,
            "total_channels": 10,
            "coverage_ratio": count as f64 / 10.,
            "confidence": "low",
            "finra_as_of": dates[0],
            "cftc_as_of": dates[1],
            "retail_leverage": retail(&fin, now),
            "margin_debt_deleveraging": debt,
            "retail_leverage_ratio_normalization": ratio,
            "cftc_leveraged_funds": funds(&cot),
            "experimental_public_proxy": {
                "value": score,
                "enabled": count == 2,
                "label": "experimental_public_proxy",
                "components": {
                    "FINRA_10y_percentile": 0.6,
                    "CFTC_5y_percentile": 0.4
                },
                "historically_calibrated": false,
                "whole_market_measure": false,
                "warning": "只是兩個公開渠道的未校準實驗代理，不是美國整體槓桿壓力或 JPM 分數。"
            },
            "deleveraging": {
                "composite_progress": null,
                "stage": "not_assessed_insufficient_coverage",
                "margin_r2_progress": ratio["progress"],
                "margin_debt_progress": debt["progress"],
                "leveraged_futures_progress": null,
                "components_diverge": diverge,
                "method": "FINRA debt deleveraging uses margin debt directly; R2 is separately labelled normalization. Only CFTC long reduction is deleveraging evidence; short build is bearish positioning.",
                "windows": {
                    "finra_months": 120,
                    "cftc_years": 5
                },
                "is_jpm_proprietary_estimate": false,
                "warning": "CFTC Leveraged Funds 不是 CTA；淨倉下降不再自動視為去槓桿。"
            },
            "equity_ls_beta_proxy": last(&cot, "equityLsBetaProxy")
        },
        "finra": fin,
        "cftc": cot
    });
    put(
        &mut payload,
        serde_json::from_str(include_str!("us_metadata.json")).expect("US dashboard metadata"),
    );
    Ok(payload)
}
