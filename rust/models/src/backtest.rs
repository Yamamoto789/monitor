//! Point-in-time validation. Release timestamps and model dates use UTC. Date-only
//! publications are first available at the end of the named day.
use super::{bars::*, stats::*, *};
use chrono::{DateTime, NaiveDateTime, Utc};

fn timestamp(s: &str) -> Result<DateTime<Utc>> {
    let s = s.trim();
    if s.len() == 10 {
        return Ok(date(s)?
            .and_hms_micro_opt(23, 59, 59, 999999)
            .unwrap()
            .and_utc());
    }
    if let Ok(t) = DateTime::parse_from_rfc3339(s) {
        return Ok(t.to_utc());
    }
    s.replace(' ', "T")
        .parse::<NaiveDateTime>()
        .map(|t| t.and_utc())
        .map_err(|_| "Invalid publication timestamp".into())
}
fn published<'a>(row: &'a V, default: &'a str) -> &'a str {
    ["available_at", "published_at"]
        .iter()
        .find_map(|&k| row[k].as_str().filter(|s| !s.is_empty()))
        .unwrap_or(default)
}
fn point(req: &V) -> Result<V> {
    let mut latest = None;
    let key = text(&req["value_key"])?;
    let cutoff = timestamp(text(&req["model_date"])?)?;
    let mut value = &V::Null;
    for row in req["observations"]
        .as_array()
        .ok_or("Expected observations")?
    {
        let stamp = published(row, row["publication_date"].as_str().unwrap_or(""));
        if stamp.trim().is_empty() {
            continue;
        }
        let t = timestamp(stamp)?;
        if t <= cutoff && latest.is_none_or(|p| p < t) {
            latest = Some(t);
            value = &row[key];
        }
    }
    Ok(value.clone())
}
fn status(n: usize) -> &'static str {
    if n > 0 { "AVAILABLE" } else { "UNAVAILABLE" }
}
fn leadership(req: &V) -> Result<V> {
    let horizon: usize = parse(req.get("horizon").unwrap_or(&json!(20)))?;
    let cap = cutoff(req)?;
    let mut outcomes: BTreeMap<&str, Vec<f64>> = BTreeMap::new();
    let mut aligned = BTreeMap::new();
    let benchmark = &req["benchmark_history"];
    let (mut rejected, mut n) = (0, 0);
    for row in req["snapshot_rows"]
        .as_array()
        .ok_or("Expected snapshot_rows")?
    {
        let (Some(day), Some(symbol)) = (row["date"].as_str(), row["symbol"].as_str()) else {
            continue;
        };
        let history = &req["price_histories"][symbol];
        let Some(h) = history.as_object() else {
            continue;
        };
        if !aligned.contains_key(symbol) {
            let mut days = vec![];
            for d in h.keys() {
                if date(d)? <= cap && benchmark.get(d).is_some() {
                    days.push(d.as_str())
                }
            }
            days.sort_unstable();
            aligned.insert(symbol, days);
        }
        let dates = &aligned[symbol];
        let Ok(i) = dates.binary_search(&day) else {
            continue;
        };
        if timestamp(published(row, day))? > timestamp(day)? {
            rejected += 1;
            continue;
        }
        let Some(&end) = dates.get(i.saturating_add(horizon)) else {
            continue;
        };
        let returns = |h: &V| -> Result<f64> {
            let start = number(&h[day]["close"])?;
            let finish = number(&h[end]["close"])?;
            if start <= 0. || finish <= 0. {
                return Err("Expected positive closes".into());
            }
            Ok(finish / start - 1.)
        };
        let diff = (returns(history)? - returns(benchmark)?) * 100.;
        n += 1;
        if let Some(state) = row["lifecycle"].as_str().filter(|s| !s.is_empty()) {
            outcomes.entry(state).or_default().push(diff);
        }
    }
    let mut lifecycle = json!({});
    for (name, sample) in outcomes {
        lifecycle[name] =
            json!({"observations":sample.len(),"mean_forward_relative_return_pct":mean(&sample)})
    }
    Ok(
        json!({"status":status(n), "observations":n,"rejected_lookahead_rows":rejected,"horizon_sessions":horizon,
        "lifecycle_outcomes":lifecycle,"rotation_label":"Leadership Rotation — not capital flow","calibration_status":"DESCRIPTIVE_ONLY"}),
    )
}

const NAMES: [&str; 11] = [
    "next_day_return_pct",
    "next_5d_return_pct",
    "next_20d_return_pct",
    "next_day_realized_volatility",
    "next_5d_realized_volatility",
    "next_20d_realized_volatility",
    "next_day_downside_pct",
    "next_5d_max_drawdown_pct",
    "next_20d_max_drawdown_pct",
    "next_day_intraday_range_pct",
    "tail_event_frequency",
];
fn forward(p: &[Bar]) -> Result<[f64; 11]> {
    let start = p[0].close;
    let ret = |i: usize| (p[i].close / start - 1.) * 100.;
    let (mut peak, mut dd, mut dd5) = (start, 0_f64, 0.);
    let mut logs = [0.; 20];
    for (i, pair) in p.windows(2).enumerate() {
        let (hi, lo) = pair[1].range()?;
        peak = peak.max(hi).max(pair[1].close);
        dd = dd.min(lo / peak - 1.);
        if i == 4 {
            dd5 = dd;
        }
        logs[i] = (pair[1].close / pair[0].close).ln();
    }
    let annual = |x: f64| x * 252f64.sqrt() * 100.;
    let (hi, lo) = p[1].range()?;
    Ok([
        ret(1),
        ret(5),
        ret(20),
        annual(logs[0].abs()),
        annual(stddev(&logs[..5])),
        annual(stddev(&logs)),
        ret(1).min(0.),
        dd5 * 100.,
        dd * 100.,
        (hi - lo) / start * 100.,
        f64::from(logs[..5].iter().any(|x| *x <= 0.98_f64.ln())),
    ])
}
fn scores(models: &[V], bars: &[Bar]) -> Result<V> {
    let mut samples: [Vec<[f64; 11]>; 4] = Default::default();
    let (mut rejected, mut n) = (0, 0);
    for model in models {
        let Some(d) = model["date"].as_str().filter(|s| !s.is_empty()) else {
            continue;
        };
        let Ok(i) = bars.binary_search_by_key(&date(d)?, |b| b.date) else {
            continue;
        };
        let Some(p) = bars.get(i..i + 21) else {
            continue;
        };
        let pub_at = published(model, d);
        if pub_at.trim().is_empty() || timestamp(pub_at)? > timestamp(d)? {
            rejected += 1;
            continue;
        }
        n += 1;
        let score = number(&model["score"])?;
        if (0.0..100.000001).contains(&score) {
            samples[((score / 25.) as usize).min(3)].push(forward(p)?);
        }
    }
    let mut buckets = vec![];
    for (i, sample) in samples.iter().enumerate() {
        let mut bucket =
            json!({"bucket":format!("{}–{}",i*25,i*25+25),"observations":sample.len()});
        for (j, key) in NAMES.iter().enumerate() {
            bucket[key] = json!(
                (!sample.is_empty())
                    .then(|| sum(sample.iter().map(|r| r[j])) / sample.len() as f64)
            );
        }
        buckets.push(bucket)
    }
    Ok(
        json!({"status":status(n),"observations":n,"rejected_lookahead_rows":rejected,"buckets":buckets,
        "outcome_definitions":META["backtest"],"calibration_status":"DESCRIPTIVE_ONLY_NOT_ENOUGH_TO_CLAIM_PREDICTIVE_CALIBRATION"}),
    )
}

// A later provider revision wins when two historical inputs share a timestamp.
fn releases(v: &V, key: &str, cftc: bool) -> Result<BTreeMap<DateTime<Utc>, V>> {
    let mut history = BTreeMap::new();
    let dates = if cftc && !array(&v["availableAt"]).is_empty() {
        &v["availableAt"]
    } else {
        &v["publicationDate"]
    };
    for (i, d) in array(dates).iter().enumerate() {
        let Some(stamp) = d.as_str().filter(|s| !s.trim().is_empty()) else {
            continue;
        };
        if let Some(score) = v[key][i].as_f64() {
            history.insert(
                timestamp(stamp)?,
                json!({"published_at":stamp,"score":score,"gross":v["leveragedGross"][i],
                "long":v["leveragedLongChange"][i],"short":v["leveragedShortChange"][i]}),
            );
        }
    }
    Ok(history)
}

pub fn validation(spx: &V, spy: &V, leverage: &V, limit: Date) -> Result<V> {
    let mut x = bars(spx, limit)?;
    let mut y = bars(spy, limit)?;
    x.retain(|r| y.binary_search_by_key(&r.date, |s| s.date).is_ok());
    y.retain(|r| x.binary_search_by_key(&r.date, |s| s.date).is_ok());
    let cta = bars::cta_series(&x, &CONFIG["cta"])?;
    let liquidity = bars::liquidity(&y, limit)?;
    let finra = releases(&leverage["finra"], "p10", false)?;
    let cftc = releases(&leverage["cftc"], "leveragedGrossP5y", true)?;
    let mut models = vec![];
    let mut trailing = vec![];
    let weights = json!({"cta":0.35,"liquidity":0.30,"retail_leverage":0.20,"futures_gross":0.15});
    for bar in &x {
        let day = bar.date.to_string();
        let Some(trend) = cta[&day].as_f64() else {
            continue;
        };
        trailing.push(trend);
        let pct = rank(trend, &trailing[trailing.len().saturating_sub(2520)..]);
        let end = timestamp(&day)?;
        let f = finra.range(..=end).next_back().map_or(&V::Null, |(_, r)| r);
        let c = cftc.range(..=end).next_back().map_or(&V::Null, |(_, r)| r);
        let liq = &liquidity["history"][&day]["score"];
        let known = json!({"cta":trend,"liquidity":liq,"retail_leverage":f["score"],"futures_gross":c["score"],
            "dealer_gamma":null,"momentum":null,"leveraged_etf":null});
        let (score, missing) = scoring::weighted(&known, &weights)?;
        let coverage = 1. - missing.len() as f64 / 4.;
        models.push(json!({"schema_version":"mechanical-flow-pit-snapshot/1.0","date":day,"published_at":day,"score":score,
            "spot":bar.close,"coverage":coverage,"cta_score":trend,"cta_percentile":pct,"momentum_unwind":null,"momentum_3m":null,
            "momentum_12m":null,"momentum_acceleration":null,"rotation_state":null,"retail_leverage":f["score"],"cftc_gross":c["gross"],
            "cftc_long_reduction":c["long"].as_f64().map(|v|(-v).max(0.)),"cftc_short_build":c["short"].as_f64().map(|v|v.max(0.)),
            "letf_stock":null,"letf_flow":null,"letf_rebalance":null,"dealer_gamma":null,"gamma_flip":null,"liquidity":liq,
            "current_mechanical_risk":score,"confidence":{"data_coverage":coverage,"model_validation":"PARTIAL"},"components":known,
            "source_publication_dates":{"finra":f["published_at"],"cftc":c["published_at"]},"missing_components":missing}));
    }
    let mut result = scores(&models, &y)?;
    let first = models.first().map(|row| &row["date"]);
    let last = models.last().map(|row| &row["date"]);
    let extra = json!({"validation_scope":"PARTIAL","model_scope":"CTA + daily liquidity + point-in-time FINRA retail leverage + CFTC leveraged-fund gross",
        "excluded_without_history":["dealer gamma","momentum cohorts","leveraged ETF"],"history_start":first,"history_end":last,
        "publication_policy":leverage["provenance"]["publication_date_policy"],"lookahead_prohibited":true,
        "snapshot_schema_version":"mechanical-flow-pit-snapshot/1.0","completion_gate":{"status":"INCOMPLETE_MISSING_PIT_HISTORIES","required_before_full_calibration":[
        "historical option-chain/dealer-gamma snapshots","historical leveraged-ETF shares/NAV/liquidity snapshots","saved Momentum 2.0 lifecycle and rotation snapshots"]}});
    result
        .as_object_mut()
        .unwrap()
        .extend(extra.as_object().unwrap().clone());
    result["daily_snapshots"] = V::Array(models.split_off(models.len().saturating_sub(2520)));
    Ok(result)
}

pub fn run(req: &V) -> Result<V> {
    match text(&req["op"])? {
        "point_in_time" => point(req),
        "leadership_backtest" => leadership(req),
        "validation" => validation(&req["spx"], &req["spy"], &req["leverage"], cutoff(req)?),
        _ => scores(
            req["model_rows"].as_array().ok_or("Expected model_rows")?,
            &bars(&req["price_bars"], cutoff(req)?)?,
        ),
    }
}
