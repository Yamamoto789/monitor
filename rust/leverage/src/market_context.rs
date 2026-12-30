//! Join only same-session bars provided by the caller. No I/O.
use super::*;
use chrono::Utc;
use records::{iso, timestamp};

pub const REQUIRED: [&str; 3] = [
    "underlying_return_today",
    "daily_sigma20",
    "adv20_notional_usd",
];

pub fn market_symbol(key: &str) -> &str {
    match key {
        "SPX" => "SPY",
        "NDX" => "QQQ",
        "SOX" => "SOXX",
        _ => key,
    }
}

struct Bar {
    day: String,
    close: f64,
    volume: Num,
    partial: bool,
}

// Preserve the low-order error through division and squaring. Python's
// statistics module computes the variance using exact rational sums.
fn two_sum(x: f64, y: f64) -> (f64, f64) {
    let z = x + y;
    let split = z - x;
    (z, (x - (z - split)) + (y - split))
}

fn mean(xs: &[f64], center: Option<f64>) -> f64 {
    let (mut total, mut lost) = (0., 0.);
    for &x in xs {
        let (term, tail) = if let Some(mu) = center {
            let (d, error) = two_sum(x, -mu);
            let square = d * d;
            (square, d.mul_add(d, -square) + 2. * d * error)
        } else {
            (x, 0.)
        };
        let (next, error) = two_sum(total, term);
        total = next;
        lost += error + tail;
    }
    let count = xs.len() as f64;
    let q = total / count;
    q + (q.mul_add(-count, total) + lost) / count
}

pub fn derive_market_context(
    history: &V,
    key: &str,
    fetched_at: &str,
    day: &str,
    completed_only: bool,
) -> Result<V> {
    let zone = s(&history["timezone"])
        .parse::<chrono_tz::Tz>()
        .unwrap_or(chrono_tz::UTC);
    let mut candles = a(&history["candles"]).iter().collect::<Vec<_>>();
    candles.sort_by_key(|r| s(&r["timestamp"]));
    let bars = candles
        .into_iter()
        .filter_map(|r| {
            let close = n(&r["close"]).filter(|x| *x > 0.)?;
            let raw = s(&r["timestamp"]);
            // Price bars use midnight for a date-only timestamp, unlike publication cutoffs.
            let instant = if raw.len() == 10 {
                timestamp(&format!("{raw}T00:00:00Z"))
            } else {
                timestamp(raw)
            }
            .ok()?;
            let date = instant.with_timezone(&zone).date_naive().to_string();
            let partial = r["partial"] == true;
            if date.as_str() > day || (completed_only && partial) {
                return None;
            }
            Some(Bar {
                day: date,
                close,
                volume: n(&r["volume"]),
                partial,
            })
        })
        .collect::<Vec<_>>();
    if bars.len() < 2 {
        return Err("fewer than two usable daily bars".into());
    }
    let last = bars.last().unwrap();
    if last.day != day {
        return Err(format!("no market bar for observation date {day}"));
    }
    let completed = bars.iter().filter(|b| !b.partial).collect::<Vec<_>>();
    let count = completed.len();
    let sigma = (count >= 21).then(|| {
        let returns = completed[count - 21..]
            .windows(2)
            .map(|pair| (pair[1].close / pair[0].close).ln())
            .collect::<Vec<_>>();
        let mu = mean(&returns, None);
        mean(&returns, Some(mu)).sqrt()
    });
    let dollars = completed[count.saturating_sub(20)..]
        .iter()
        .filter_map(|bar| bar.volume.filter(|v| *v > 0.).map(|v| v * bar.close))
        .collect::<Vec<_>>();
    let fetched = iso(timestamp(fetched_at)?.with_timezone(&Utc).fixed_offset());
    Ok(json!({
        "underlying_key": key,
        "market_symbol": pick(history,"symbol").as_str().unwrap_or(market_symbol(key)),
        "as_of": day,
        "latest_completed_session": completed.last().map(|x|&x.day),
        "underlying_return_today": last.close/bars[bars.len()-2].close-1.,
        "daily_sigma20": sigma,
        "adv20_notional_usd": (dollars.len()==20).then(||mean(&dollars,None)),
        "source": pick(history,"source_label source").as_str().unwrap_or("Yahoo chart"),
        "fetched_at": fetched,
        "history_observations": bars.len(),
        "completed_history_observations": completed.len()
    }))
}

pub fn join_market_context(row: &V, context: &V) -> V {
    let mut out = row.clone();
    if REQUIRED
        .iter()
        .any(|k| row[*k].is_null() && !context[*k].is_null())
    {
        out["market_context_fetched_at"] = V::Null;
        if row["adv20_notional_usd"].is_null() {
            out["liquidity_available_at"] = V::Null
        }
    }
    for (key, source) in [
        ("underlying_return_today", "underlying_return_today"),
        ("daily_sigma20", "daily_sigma20"),
        ("volatility_as_of", "latest_completed_session"),
        ("latest_completed_session", "latest_completed_session"),
        ("volatility_source", "source"),
        ("adv20_notional_usd", "adv20_notional_usd"),
        ("liquidity_observation_date", "latest_completed_session"),
        ("liquidity_available_at", "fetched_at"),
        ("liquidity_source", "source"),
        ("market_context_symbol", "market_symbol"),
        ("market_context_fetched_at", "fetched_at"),
    ] {
        if out[key].is_null() && !context[source].is_null() {
            out[key] = context[source].clone()
        }
    }
    out
}
