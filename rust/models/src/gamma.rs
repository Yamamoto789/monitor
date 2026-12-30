use super::{
    public::{CALENDAR, csv_rows, decimal, is_session},
    stats::rank,
    study::{Day, HORIZONS, history, outcome, paired, summary},
    *,
};
use chrono::{DateTime, Datelike, NaiveTime, Timelike};
use chrono_tz::America::New_York;
fn ny(stamp: &str) -> Result<DateTime<chrono_tz::Tz>> {
    DateTime::parse_from_rfc3339(stamp)
        .map(|d| d.with_timezone(&New_York))
        .map_err(|_| "Expected timezone-aware timestamp".into())
}
fn native(v: &V) -> Result<V> {
    let mut records: Vec<(&str, &str, &str)> = parse(v)?;
    records.sort();
    let mut signals = BTreeMap::new();
    for (stamp, archived, metrics) in records {
        let dt = ny(stamp)?;
        let received = ny(archived)?;
        let day = dt.date_naive();
        if received < dt || received.date_naive() != day || !is_session(day) {
            continue;
        }
        let close = CALENDAR["US_EQUITY"]["early_close"][day.to_string()]
            .as_str()
            .unwrap_or("16:00");
        let time = NaiveTime::parse_from_str(close, "%H:%M").map_err(|e| e.to_string())?;
        if dt.time() > time
            || dt.time()
                < time
                    .with_hour(time.hour() - 1)
                    .ok_or("Invalid market close")?
        {
            continue;
        }
        let data: V = serde_json::from_str(metrics).map_err(|e| e.to_string())?;
        if data["eligible"] != true || data["method"] != "forward-v2" {
            continue;
        }
        let pair = &data["curves"][3];
        let c = number(&pair["call"])?;
        let p = number(&pair["put"])?;
        if pair["shock"].as_f64() == Some(0.) && c.min(p) > 0. && (c + p).is_finite() {
            signals.insert(day, 100. * p / (p + c));
        }
    }
    Ok(json!(signals))
}
fn split(text: &str) -> Result<V> {
    let mut out = BTreeMap::new();
    csv_rows(
        text,
        &["date", "available_at", "call_gex", "put_gex"],
        usize::MAX,
        |r| {
            let d = date(r[0])?;
            let c = decimal(r[2])?;
            let p = decimal(r[3])?.abs();
            if ny(r[1])?.date_naive() != d
                || !is_session(d)
                || c.min(p) <= 0.
                || !(c + p).is_finite()
                || out.insert(d, 100. * p / (c + p)).is_some()
            {
                return Err("Invalid or late split GEX observation".into());
            }
            Ok(())
        },
    )?;
    if out.is_empty() {
        return Err("Empty split GEX series".into());
    }
    Ok(json!(out))
}
pub fn comparison(h: &[Day], signals: &BTreeMap<Date, f64>) -> Result<V> {
    let p: Vec<_> = h.iter().map(|r| r.close).collect();
    let mut rows = vec![];
    for n in HORIZONS {
        let mut pairs = vec![];
        for i in 1..h.len().saturating_sub(n) {
            let prior = &h[i - 1];
            if let Some(&s) = signals.get(&prior.day) {
                if !(0.0..=100.).contains(&s) {
                    return Err("Bad gamma component".into());
                }
                // Keep pre-calendar historical imports available, but do not bridge
                // missing sessions in the supported prospective archive.
                if CALENDAR["US_EQUITY"]["years_covered"]
                    .as_array()
                    .unwrap()
                    .contains(&json!(prior.day.year()))
                    && !h[i - 1..=i + n]
                        .windows(2)
                        .all(|w| study::next_session(w[0].day) == Some(w[1].day))
                {
                    continue;
                }
                let forced = prior
                    .factors
                    .get("forced_flow_confirmation")
                    .ok_or("Missing forced flow factor")?;
                pairs.push((
                    prior.score,
                    prior.score + 0.025 * (s - forced),
                    outcome(&p[i..=i + n]),
                ));
            }
        }
        rows.push(paired(&pairs, n, 20));
    }
    Ok(json!(rows))
}
fn net_study(text: &str, h: &[Day]) -> Result<V> {
    let mut days = Vec::<Date>::new();
    let mut prices = vec![];
    let mut net = vec![];
    csv_rows(text, &["date", "price", "gex"], usize::MAX, |r| {
        let d = date(r[0])?;
        let p = decimal(r[1])?;
        if p <= 0.
            || d.weekday().num_days_from_monday() >= 5
            || days
                .last()
                .is_some_and(|&prev| !(1..=7).contains(&(d - prev).num_days()))
        {
            return Err("Invalid or discontinuous net GEX series".into());
        }
        days.push(d);
        prices.push(p);
        net.push(decimal(r[2])?);
        Ok(())
    })?;
    if days.len() < 274 {
        return Err("Insufficient GEX history".into());
    }
    for r in h {
        if let Ok(i) = days.binary_search(&r.day)
            && (prices[i] / r.close - 1.).abs() > 0.001
        {
            return Err("SPX reference prices disagree".into());
        }
    }
    let signals: BTreeMap<_, _> = (252..days.len())
        .map(|i| (days[i], 100. * (1. - rank(net[i], &net[i - 252..i]) / 100.)))
        .collect();
    let standalone=HORIZONS.map(|n|{
        let rows:Vec<_>=(253..days.len()-n).map(|i|(signals[&days[i-1]],outcome(&prices[i..=i+n]))).collect();
        json!({"days":n,"total":summary(rows.iter().copied()),"nonoverlap":summary(rows.iter().copied().step_by(n))})
    });
    Ok(
        json!({"method":"inverse net GEX rank vs prior 252 sessions","lag":1,"observations":days.len(),"start":days[0],"end":days[days.len()-1],
        "standalone":standalone,"paired":comparison(h,&signals)?}),
    )
}
pub fn run(req: &V) -> Result<V> {
    match text(&req["op"])? {
        "native_signals" => native(&req["records"]),
        "net_study" => net_study(text(&req["text"])?, &history(&req["history"])?),
        "split_csv" => split(text(&req["text"])?),
        _ => Err("Unknown gamma operation".into()),
    }
}
