use super::*;

// A compensated sum keeps small trading returns when positive and negative terms cancel.
pub(super) fn sum(xs: impl IntoIterator<Item = f64>) -> f64 {
    let (mut total, mut err) = (0.0_f64, 0.);
    for x in xs {
        let t = total + x;
        err += if total.abs() >= x.abs() {
            (total - t) + x
        } else {
            (x - t) + total
        };
        total = t
    }
    total + err
}

pub(super) fn mean(x: &[f64]) -> f64 {
    sum(x.iter().copied()) / x.len() as f64
}

pub(super) fn stddev(x: &[f64]) -> f64 {
    let avg = mean(x);
    let delta = sum(x.iter().map(|v| v - avg)) / x.len() as f64;
    (sum(x.iter().map(|v| (v - avg - delta).powi(2))) / x.len() as f64).sqrt()
}

pub(super) fn rank(current: f64, hist: &[f64]) -> (Num, Num) {
    if hist.is_empty() {
        return (None, None);
    }
    let below = hist.iter().filter(|&&v| v < current).count();
    let equal = hist.iter().filter(|&&v| v == current).count();
    let dev = stddev(hist);
    (
        Some((below as f64 + 0.5 * equal as f64) / hist.len() as f64),
        (dev > 0.).then(|| (current - mean(hist)) / dev),
    )
}

pub(super) fn statistics(history: &[V], comparable: bool, keep: usize) -> V {
    let latest = &history[history.len() - 1];
    let current = n(&latest["value"]);
    let prev = if comparable {
        history.iter().rev().nth(1).and_then(|v| n(&v["value"]))
    } else {
        None
    };
    let (pct, z) = if let Some(x) = current.filter(|_| comparable) {
        rank(
            x,
            &history[..history.len() - 1]
                .iter()
                .filter_map(|v| n(&v["value"]))
                .collect::<Vec<_>>(),
        )
    } else {
        (None, None)
    };
    json!({
        "as_of": latest["as_of"],
        "current_value": current,
        "previous_value": prev,
        "change": current.zip(prev).map(|(c,p)|c-p),
        "percentile": pct,
        "zscore": z,
        "raw_series": history[history.len().saturating_sub(keep)..]
    })
}

pub(super) fn beta(y: &[f64], equity: &[f64], bond: &[f64]) -> Result<V> {
    let (my, m1, m2) = (mean(y), mean(equity), mean(bond));
    let (mut s11, mut s22, mut s12, mut sy1, mut sy2) = (0., 0., 0., 0., 0.);
    for ((v, x1), x2) in y.iter().zip(equity).zip(bond) {
        let (v, x1, x2) = (v - my, x1 - m1, x2 - m2);
        s11 += x1.powi(2);
        s22 += x2.powi(2);
        s12 += x1 * x2;
        sy1 += x1 * v;
        sy2 += x2 * v;
    }
    let det = s11 * s22 - s12 * s12;
    if det.abs() < 1e-18 {
        return Err("equity and bond regressors are collinear".into());
    }
    let b1 = (sy1 * s22 - sy2 * s12) / det;
    let b2 = (sy2 * s11 - sy1 * s12) / det;
    Ok(json!({
        "alpha": my-b1*m1-b2*m2,
        "beta_equity": b1,
        "beta_bond": b2,
        "sample_size": y.len(),
        "window": "42_trading_days_when_production"
    }))
}

pub(super) fn cta(prices: &[f64]) -> Option<[f64; 3]> {
    if prices.iter().any(|&p| p <= 0.) {
        return None;
    }
    let returns: Vec<_> = prices.windows(2).map(|w| (w[1] / w[0]).ln()).collect();
    let signal = |days: usize| {
        let xs = &returns[returns.len() - days..];
        let vol = stddev(xs);
        if vol == 0. {
            0.
        } else {
            xs.iter().sum::<f64>() / (vol * (days as f64).sqrt())
        }
    };
    let (short, long) = (signal(84), signal(315));
    let z = 0.5 * short + 0.5 * long;
    let filtered = if z.abs() > 3. {
        (3. + (z.abs() - 3.) * 0.25).copysign(z)
    } else {
        z
    };
    Some([filtered, short, long])
}
