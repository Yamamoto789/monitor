//! Calculations on completed bars. Apply the as-of cutoff before all trailing windows.
use super::{price::Trend, scoring::risk_state, stats::*, *};

#[derive(Deserialize)]
pub struct Bar {
    pub date: Date,
    pub close: f64,
    pub high: Option<f64>,
    pub low: Option<f64>,
    pub volume: Option<f64>,
}

pub fn bars(values: &V, cutoff: Date) -> Result<Vec<Bar>> {
    let mut rows: Vec<Bar> = parse(values)?;
    rows.retain(|row| row.date <= cutoff);
    rows.sort_by_key(|row| row.date);
    if rows.windows(2).any(|p| p[0].date == p[1].date) || rows.iter().any(|row| row.close <= 0.) {
        return Err("Expected unique dates and positive closes".into());
    }
    Ok(rows)
}

impl Bar {
    pub fn range(&self) -> Result<(f64, f64)> {
        let high = self.high.ok_or("Missing high")?;
        let low = self.low.ok_or("Missing low")?;
        if low <= 0. || low > high {
            return Err("Invalid OHLC range".into());
        }
        Ok((high, low))
    }
}

pub fn cutoff(req: &V) -> Result<Date> {
    req.get("as_of")
        .filter(|v| !v.is_null())
        .map(|v| date(text(v)?))
        .transpose()
        .map(|v| v.unwrap_or(Date::MAX))
}
fn tail<T>(rows: &[T], n: usize) -> &[T] {
    &rows[rows.len().saturating_sub(n)..]
}

pub fn liquidity(bars: &[Bar], as_of: Date) -> Result<V> {
    let mut history = json!({});
    let (mut returns, mut amihud, mut ranges, mut dollars, mut vol, mut scores) =
        (vec![], vec![], vec![], vec![], vec![], vec![]);
    let good: Vec<_> = bars
        .iter()
        .filter(|b| b.volume.is_some_and(|v| v > 0.))
        .collect();
    for pair in good.windows(2) {
        let b = pair[1];
        let (hi, lo) = b.range()?;
        let traded = b.close * b.volume.unwrap();
        let r = b.close / pair[0].close - 1.;
        returns.push(r);
        amihud.push(r.abs() / traded);
        ranges.push((hi - lo) / b.close / traded);
        dollars.push(traded);
        if returns.len() >= 20 {
            vol.push(stddev(tail(&returns, 20)) * 252_f64.sqrt())
        }
        if returns.len() < 21 {
            continue;
        }
        let recent = |a: &[f64]| rank(mean(tail(a, 5)), tail(a, 252));
        let parts = [
            recent(&amihud),
            recent(&ranges),
            100. - recent(&dollars),
            rank(*vol.last().unwrap(), tail(&vol, 252)),
        ];
        let score = mean(&parts);
        scores.push(score);
        history[b.date.to_string()] = json!({"score":score,"components":{"amihud_percentile":parts[0],
            "range_per_dollar_volume_percentile":parts[1],"inverse_dollar_volume_percentile":parts[2],
            "realized_volatility_percentile":parts[3]}});
    }
    let latest = &history[as_of.to_string()];
    let current = if let Some(score) = latest["score"].as_f64() {
        let change = scores.len().checked_sub(6).map(|i| score - scores[i]);
        let direction = match change {
            None => "UNAVAILABLE",
            Some(c) if c > 3. => "RISING",
            Some(c) if c < -3. => "FALLING",
            _ => "STABLE",
        };
        json!({"score":score,"state":if score<25.{"DEEP"}else if score<50.{"NORMAL"}else if score<75.{"THIN"}else{"FRAGILE"},
           "components":latest["components"],"confidence":70,"direction":direction,"historical_percentile":rank(score,tail(&scores,2520)),
           "history_sessions":scores.len(),"limitations":["Free proxy; not NBBO or futures order-book depth."]})
    } else {
        json!({"score":null,"state":"UNAVAILABLE","reason":if scores.is_empty(){"Need 22 SPY bars with volume"}else{"No usable SPY volume on the latest date"}})
    };
    Ok(json!({"history":history,"current":current}))
}

fn relative(a: &[Bar], b: &[Bar]) -> Option<f64> {
    let pairs: Vec<_> = a
        .iter()
        .rev()
        .filter_map(|r| {
            b.binary_search_by_key(&r.date, |v| v.date)
                .ok()
                .map(|i| (r.close, b[i].close))
        })
        .take(6)
        .collect();
    (pairs.len() == 6).then(|| (pairs[0].0 / pairs[5].0 - 1.) - (pairs[0].1 / pairs[5].1 - 1.))
}

fn stress(req: &V, as_of: Date) -> Result<V> {
    let spx = bars(&req["spx"], as_of)?;
    let asset = |k: &str| bars(&req["assets"][k], as_of);
    let vix = asset("VIX")?;
    let spy = asset("SPY")?;
    if spx.len() < 2 || vix.is_empty() {
        return Err("Too few SPX/VIX observations".into());
    }
    let returns: Vec<_> = tail(&spx, 21)
        .windows(2)
        .map(|a| (a[1].close / a[0].close).ln())
        .collect();
    let rv5 = stddev(tail(&returns, 5)) * 252f64.sqrt();
    let rv20 = stddev(&returns) * 252f64.sqrt();
    let ratio = if rv20 > 0. { rv5 / rv20 } else { 1. };
    let last = vix[vix.len() - 1].close;
    let change = vix.len().checked_sub(6).map(|i| last - vix[i].close);
    let clamp = |v: f64| v.clamp(0., 100.);
    let mut vol = vec![
        clamp((ratio - 0.75) / 1.5 * 100.),
        clamp((last - 12.) / 28. * 100.),
    ];
    if let Some(d) = change {
        vol.push(clamp(d / 15. * 100.))
    }
    let score = mean(&vol);
    let mut details = json!({});
    let mut values = vec![];
    for (key, val, scale) in [
        (
            "high_beta_vs_low_vol_5d",
            relative(&asset("SPHB")?, &asset("SPLV")?),
            0.08,
        ),
        ("soxx_vs_spy_5d", relative(&asset("SOXX")?, &spy), 0.06),
        ("qqq_vs_spy_5d", relative(&asset("QQQ")?, &spy), 0.04),
        ("small_vs_large_5d", relative(&asset("IWM")?, &spy), 0.06),
    ] {
        details[key] = json!(val);
        if let Some(x) = val {
            values.push(clamp(-x / scale * 100. + 35.))
        }
    }
    if spy.len() >= 50 {
        let dates: Vec<_> = tail(&spy, 50).iter().map(|b| b.date.to_string()).collect();
        let matrix = req["stock_matrix"]
            .as_object()
            .ok_or("Missing stock matrix")?;
        let mut count = 0;
        let mut above = [0., 0.];
        for h in matrix.values() {
            let Some(prices) = dates
                .iter()
                .map(|d| h[d].as_f64())
                .collect::<Option<Vec<_>>>()
            else {
                continue;
            };
            count += 1;
            for (i, n) in [20, 50].into_iter().enumerate() {
                if prices[49] > mean(tail(&prices, n)) {
                    above[i] += 1.;
                }
            }
        }
        if count > 0 {
            for (key, n) in ["above_20dma_pct", "above_50dma_pct"]
                .into_iter()
                .zip(above)
            {
                let p = n / f64::from(count) * 100.;
                details[key] = json!(p);
                values.push(clamp(100. - p));
            }
        }
    }
    let risk = (!values.is_empty()).then(|| mean(&values));
    Ok(
        json!({"vol_var":{"score":score,"state":risk_state(Some(score)),"details":{"vix":last,"vix_5d_change":change,
        "rv_5d":rv5,"rv_20d":rv20,"rv_acceleration":ratio}},
        "risk_appetite":{"score":risk,"state":risk_state(risk),"details":details}}),
    )
}

pub fn run(req: &V) -> Result<V> {
    let limit = cutoff(req)?;
    if req["op"] == "price_deleveraging" {
        return stress(req, limit);
    }
    let rows = bars(&req["bars"], limit)?;
    if req["op"] == "liquidity" {
        return liquidity(
            &rows,
            if limit == Date::MAX {
                rows.last().map_or(limit, |b| b.date)
            } else {
                limit
            },
        );
    }
    cta_series(&rows, field(req, "params", &CONFIG["cta"]))
}
pub fn cta_series(rows: &[Bar], params: &V) -> Result<V> {
    let trend = Trend::new(params)?;
    let window = trend
        .windows
        .iter()
        .map(|v| v.1)
        .max()
        .unwrap()
        .checked_add(1)
        .ok_or("Invalid CTA window")?;
    let prices: Vec<_> = rows.iter().map(|b| b.close).collect();
    let mut out = json!({});
    for (i, p) in prices.windows(window).enumerate() {
        out[rows[i + window - 1].date.to_string()] = json!(trend.score(p)?);
    }
    Ok(out)
}
