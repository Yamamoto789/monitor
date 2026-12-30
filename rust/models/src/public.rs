use super::{
    price::{Basket, Trend},
    rotation::{Lifecycle, Trends},
    stats::*,
    *,
};
use chrono::Datelike;
type Series = BTreeMap<Date, f64>;
const WINDOW: usize = 378;
const DAYS: usize = 126;
const SECTORS: [&str; 7] = [
    "NASDAQBANK",
    "NASDAQTRAN",
    "NASDAQINSR",
    "NASDAQINDS",
    "NASDAQIXCO",
    "NASDAQIXTC",
    "NASDAQNBI",
];
pub static CALENDAR: LazyLock<V> = LazyLock::new(|| {
    serde_json::from_str(include_str!("../../../config/market_holidays.json"))
        .expect("bundled holiday calendar")
});
pub fn is_session(d: Date) -> bool {
    d.weekday().num_days_from_monday() < 5
        && !CALENDAR["US_EQUITY"]["closed"]
            .as_array()
            .unwrap()
            .contains(&json!(d))
}
pub fn csv_rows(
    s: &str,
    keys: &[&str],
    limit: usize,
    mut process: impl FnMut(&[&str]) -> Result<()>,
) -> Result<()> {
    let mut reader = csv::Reader::from_reader(s.as_bytes());
    let headers = reader.headers().map_err(|e| e.to_string())?;
    let indexes = keys
        .iter()
        .map(|key| {
            headers
                .iter()
                .position(|h| h == *key)
                .ok_or_else(|| format!("Missing CSV column {key}"))
        })
        .collect::<Result<Vec<_>>>()?;
    for row in reader.records().take(limit) {
        let r = row.map_err(|e| e.to_string())?;
        let values: Vec<_> = indexes.iter().map(|&i| &r[i]).collect();
        process(&values)?;
    }
    Ok(())
}
pub fn decimal(s: &str) -> Result<f64> {
    s.trim()
        .parse::<f64>()
        .ok()
        .filter(|x| x.is_finite())
        .ok_or_else(|| "Invalid numeric observation".to_string())
}
fn fred(s: &str, keys: &[&str], positive: bool) -> Result<Vec<Series>> {
    let mut cols = vec![Series::new(); keys.len()];
    let mut headers = vec!["observation_date"];
    headers.extend(keys);
    csv_rows(s, &headers, usize::MAX, |row| {
        let day = date(row[0])?;
        for (j, &v) in row[1..].iter().enumerate() {
            if matches!(v, "" | ".") {
                continue;
            }
            let x = decimal(v)?;
            if (positive && x <= 0.) || cols[j].insert(day, x).is_some() {
                return Err("Invalid FRED observations".into());
            }
        }
        Ok(())
    })?;
    Ok(cols)
}
fn fund(input: &str, ticker: &str) -> Result<Series> {
    let mut result = Series::new();
    csv_rows(
        input,
        &["Date", "Ticker", "Assets Under Management"],
        3000,
        |r| {
            let d = Date::parse_from_str(r[0], "%m/%d/%Y").map_err(|e| e.to_string())?;
            let value = decimal(r[2])?;
            if r[1] != ticker || value <= 0. || result.insert(d, value).is_some() {
                return Err("Invalid issuer assets".into());
            }
            Ok(())
        },
    )?;
    Ok(result)
}
fn aligned(days: &[Date], series: &Series) -> Result<Vec<f64>> {
    days.iter()
        .map(|d| {
            series
                .get(d)
                .copied()
                .ok_or_else(|| "Missing session in market or issuer history".to_string())
        })
        .collect()
}
fn continuity(days: &[Date]) -> bool {
    days.windows(2)
        .all(|d| (1..=7).contains(&(d[1] - d[0]).num_days()))
}
fn features(p: &[f64]) -> [f64; 3] {
    let n = p.len();
    let logs: Vec<_> = p[n - 22..]
        .windows(2)
        .map(|pair| (pair[1] / pair[0]).ln())
        .collect();
    [
        1. - p[n - 1] / p[n - 2],
        stddev(&logs) * 252f64.sqrt(),
        1. - p[n - 1] / p[n - 63..].iter().copied().fold(0., f64::max),
    ]
}
pub fn pressure(s: &str, cutoff: Date) -> Result<V> {
    let mut rows = vec![];
    csv_rows(s, &["observation_date", "SP500"], usize::MAX, |r| {
        if !matches!(r[1], "" | ".") {
            rows.push((date(r[0])?, decimal(r[1])?));
        }
        Ok(())
    })?;
    let n = DAYS + 252 + 62;
    if rows.len() < n {
        return Err("Missing, future or unordered sessions".into());
    }
    let (days, p): (Vec<_>, Vec<_>) = rows[rows.len() - n..].iter().copied().unzip();
    if days[n - 1] > cutoff || !continuity(&days) || p.iter().any(|v| *v <= 0.) {
        return Err("Missing, future, unordered or invalid closes".into());
    }
    let trend = Trend::new(&CONFIG["cta"])?;
    let observed: Vec<_> = p.windows(63).map(features).collect();
    let mut output = vec![];
    for i in n - DAYS..n {
        let mut row = vec![json!(days[i])];
        let mut base = p[i - 252..=i].to_vec();
        let mut scenario = |shock: i32| -> Result<()> {
            base[252] = p[i] * (1. + shock as f64 / 100.);
            let mut scores = vec![trend.score(&base)?];
            for (k, x) in features(&base).into_iter().enumerate() {
                let reference: Vec<_> = observed[i - 62 - 252..i - 62]
                    .iter()
                    .map(|r| r[k])
                    .collect();
                scores.push(rank(x, &reference));
            }
            row.push(json!(rounded(scores.iter().sum::<f64>() / 4., 2)));
            row.extend(scores.iter().map(|&v| json!(rounded(v, 2))));
            Ok(())
        };
        scenario(0)?;
        if i == n - 1 {
            for shock in -3..=3 {
                scenario(shock)?;
            }
        }
        output.push(V::Array(row));
    }
    Ok(V::Array(output))
}
struct Spreads {
    days: Vec<Date>,
    values: Vec<f64>,
}
impl Spreads {
    fn new(inputs: &V) -> Result<Self> {
        let sofr = fred(text(&inputs["SOFR"])?, &["SOFR"], false)?.remove(0);
        let iorb = fred(text(&inputs["IORB"])?, &["IORB"], false)?.remove(0);
        let (days, values) = sofr
            .into_iter()
            .filter_map(|(day, a)| iorb.get(&day).map(|&b| (day, rounded((a - b) * 100., 4))))
            .unzip();
        Ok(Self { days, values })
    }
    fn prior(&self, d: Date) -> Option<(Date, f64)> {
        // SOFR for session d cannot contribute to that same session.
        let j = self.days.partition_point(|&x| x < d).checked_sub(1)?;
        if j < 252 || (d - self.days[j]).num_days() > 5 {
            return None;
        }
        Some((self.days[j], rank(self.values[j], &self.values[j - 252..j])))
    }
}
struct Intraday<'a> {
    trend: &'a Trend<'a>,
    base: &'a [f64],
    vix: &'a [f64],
    sales: &'a [f64],
    beta: f64,
    weak: f64,
}
impl Intraday<'_> {
    fn build(&self, anchor: Date, spreads: &Spreads) -> Result<V> {
        let mut d = anchor;
        loop {
            d = d.succ_opt().ok_or("Calendar overflow")?;
            if is_session(d) {
                break;
            }
        }
        let Some((funding_day, funding)) = spreads.prior(d) else {
            return Ok(json!({}));
        };
        if !CALENDAR["US_EQUITY"]["years_covered"]
            .as_array()
            .unwrap()
            .contains(&json!(d.year()))
        {
            return Ok(json!({}));
        }
        let mut windows = vec![];
        for &(_, n, weight) in &self.trend.windows {
            let past = &self.base[self
                .base
                .len()
                .checked_sub(n)
                .ok_or("Insufficient CTA history")?..];
            let logs: Vec<_> = past.windows(2).map(|p| (p[1] / p[0]).ln()).collect();
            windows.push(json!([
                n,
                logs.iter().sum::<f64>(),
                logs.iter().map(|v| v * v).sum::<f64>(),
                weight
            ]));
        }
        let mut sales: Vec<_> = self.sales.iter().map(|s| s / self.beta).collect();
        let mut vol: Vec<_> = self
            .vix
            .iter()
            .map(|v| rounded(v / self.vix[251], 8))
            .collect();
        sales.sort_by(f64::total_cmp);
        vol.sort_by(f64::total_cmp);
        Ok(
            json!({"anchor":anchor,"session":d,"windows":windows,"k":self.trend.k,"floor":self.trend.floor,
            "weights":weights(),"weak":self.weak,"fundingDay":funding_day,"funding":funding,"sales":sales,"volatility":vol}),
        )
    }
}
pub fn seven(input: &V, cutoff: Date, mut count: usize) -> Result<V> {
    let market = fred(text(&input["market"])?, &["SP500", "VIXCLS"], true)?;
    let sectors = fred(text(&input["sectors"])?, &SECTORS, true)?;
    let funds = [
        fund(text(&input["UPRO"])?, "UPRO")?,
        fund(text(&input["SPXU"])?, "SPXU")?,
    ];
    let mut end = cutoff;
    for col in market.iter().chain(&sectors).chain(&funds) {
        end = end.min(*col.keys().next_back().ok_or("Empty source observations")?);
    }
    if (cutoff - end).num_days() > 7 {
        return Err("Stale common date".into());
    }
    let spreads = Spreads::new(input)?;
    if count == 0 {
        let day = *spreads
            .days
            .get(252)
            .ok_or("Insufficient funding history")?;
        count = market[0]
            .keys()
            .filter(|&&d| day < d && d <= end)
            .count()
            .min(2500);
        if count < DAYS {
            return Err("Insufficient price history".into());
        }
    }
    let needed = (WINDOW - 1).checked_add(count).ok_or("Invalid count")?;
    let mut days: Vec<_> = market[0]
        .range(..=end)
        .rev()
        .take(needed)
        .map(|(&d, _)| d)
        .collect();
    days.reverse();
    if days.len() != needed || !continuity(&days) {
        return Err("Missing session in market or issuer history".into());
    }
    let p = aligned(&days, &market[0])?;
    let vix = aligned(&days, &market[1])?;
    let a = aligned(&days, &funds[0])?;
    let b = aligned(&days, &funds[1])?;
    let columns: Vec<_> = sectors
        .iter()
        .map(|s| aligned(&days, s))
        .collect::<Result<_>>()?;
    let trends: Vec<_> = columns.iter().map(|c| Trends::new(c)).collect();
    let gross: Vec<_> = (0..needed).map(|i| 3. * a[i] + 3. * b[i]).collect();
    let reset = |i: usize, r: f64| a[i - 1] * 6. * r + b[i - 1] * 12. * r;
    let mut sales = vec![0.];
    sales.extend((1..needed).map(|i| (-reset(i, p[i] / p[i - 1] - 1.)).max(0.)));
    let trend = Trend::new(&CONFIG["cta"])?;
    let rules: Lifecycle = parse(&CONFIG["momentum"]["lifecycle"])?;
    let mut rows = vec![];
    let mut history = vec![];
    let mut intraday = json!({});
    for i in WINDOW - 1..needed {
        let day = days[i];
        let (funding_day, liquidity) = spreads.prior(day).ok_or("Missing recent funding spread")?;
        let stock = rank(gross[i], &gross[i - 252..i]);
        let vol = rank(vix[i], &vix[i - 252..i]);
        let basket = Basket {
            names: SECTORS.to_vec(),
            columns: columns.iter().map(|c| &c[i + 1 - WINDOW..=i]).collect(),
        };
        let momentum = number(&basket.momentum(&CONFIG["momentum"], None)?)?;
        let weak = basket.breadth(&[0, 1, 2, 3, 4, 5, 6], 50);
        let mut stressed = 0;
        for t in &trends {
            stressed += usize::from(t.public_risk(i, &p, &rules)?);
        }
        let rotation = 100. * stressed as f64 / SECTORS.len() as f64;
        let mut base = p[i - 252..=i].to_vec();
        let mut scenario = |pct: i32| -> Result<Vec<f64>> {
            let spot = p[i] * (1. + pct as f64 / 100.);
            base[252] = spot;
            let cta = trend.score(&base)?;
            let sale = -reset(i, spot / p[i - 1] - 1.);
            let etf = if sale > 0. {
                rank(sale, &sales[i - 252..i])
            } else {
                0.
            };
            let parts = [
                cta,
                etf,
                liquidity,
                momentum,
                rotation,
                stock,
                mean(&[vol, weak, etf]),
            ];
            let score = parts.iter().zip(weights()).map(|(x, w)| x * w).sum();
            Ok(std::iter::once(score)
                .chain(parts)
                .map(|v| rounded(v, 2))
                .collect())
        };
        let scores = scenario(0)?;
        let mut row = vec![json!(day)];
        row.extend(scores.iter().map(|v| json!(v)));
        let factors: serde_json::Map<_, _> = KEYS
            .iter()
            .zip(&scores[1..])
            .map(|(k, v)| (k.to_string(), json!(v)))
            .collect();
        history.push(json!({"day":day,"close":p[i],"score":scores[0],"factors":factors,"assets":{"UPRO":a[i],"SPXU":b[i]},
            "funding_day":funding_day,"rebalance":reset(i,p[i]/p[i-1]-1.)}));
        if i == needed - 1 {
            if day == cutoff {
                intraday = Intraday {
                    trend: &trend,
                    base: &p[i - 252..=i],
                    vix: &vix[i - 251..=i],
                    sales: &sales[i - 251..=i],
                    beta: reset(i + 1, 1.),
                    weak,
                }
                .build(day, &spreads)?;
            }
            for shock in -3..=3 {
                row.extend(scenario(shock)?.into_iter().map(|v| json!(v)));
            }
        }
        rows.push(V::Array(row));
    }
    Ok(json!({"rows":rows,"history":history,"intraday":intraday}))
}
