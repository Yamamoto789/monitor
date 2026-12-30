use super::{stats::*, *};
use std::collections::BTreeSet;

#[derive(Deserialize)]
pub struct Lifecycle {
    strong: f64,
    positive: f64,
    acceleration: f64,
    reversal: f64,
    relative_strength: f64,
    volume_confirmation: f64,
}
impl Lifecycle {
    pub fn classify(&self, a: f64, b: f64, rs: f64) -> &'static str {
        let delta = a - b;
        if a <= self.reversal && delta <= -self.acceleration {
            "Unwind"
        } else if b > self.strong && a <= 0. && delta <= -self.acceleration {
            "Exhaustion Candidate"
        } else if b > self.positive && a > 0. && delta <= -self.acceleration {
            "Decelerating"
        } else if b >= self.strong && delta.abs() < self.acceleration {
            "Mature"
        } else if b < 0. && a >= 0. && delta > self.acceleration {
            "Recovery"
        } else if a > self.positive && delta > self.acceleration && rs > self.relative_strength {
            if b > self.positive {
                "Accelerating"
            } else {
                "Early"
            }
        } else if b <= self.positive && a > self.positive {
            "Early"
        } else if b > 0. {
            "Mature"
        } else if a > 0. {
            "Recovery"
        } else {
            "Unwind"
        }
    }
    fn acceleration_state(&self, a: f64, b: f64) -> &'static str {
        let d = a - b;
        if b < 0. && a >= 0. && d > self.acceleration {
            "REACCELERATING"
        } else if b > 0. && a <= 0. && d < -self.acceleration {
            "REVERSING"
        } else if d > self.acceleration {
            "ACCELERATING"
        } else if d < -self.acceleration {
            "DECELERATING"
        } else {
            "STABLE"
        }
    }
}
pub fn stressed(s: &str) -> bool {
    matches!(s, "Decelerating" | "Exhaustion Candidate" | "Unwind")
}
pub fn emerging(s: &str) -> bool {
    matches!(s, "Early" | "Accelerating" | "Recovery")
}
#[derive(Clone, Copy)]
struct Observation {
    raw: f64,
    vol: f64,
    adjusted: f64,
}
struct Measure {
    point: Observation,
    z: f64,
    percentile: f64,
}
pub struct Trends {
    short: Vec<Option<Observation>>,
    long: Vec<Option<Observation>>,
}
impl Trends {
    // Build each rolling volatility once. A score at i reads no observations after i.
    pub fn new(closes: &[f64]) -> Self {
        let logs: Vec<_> = closes.windows(2).map(|p| (p[1] / p[0]).ln()).collect();
        let series = |n: usize| {
            let mut output = vec![None; closes.len()];
            for (i, slice) in logs.windows(n).enumerate() {
                let vol = stddev(slice) * 252f64.sqrt();
                if vol > 0. {
                    let raw = closes[i + n] / closes[i] - 1.;
                    output[i + n] = Some(Observation {
                        raw,
                        vol,
                        adjusted: raw / vol,
                    });
                }
            }
            output
        };
        Self {
            short: series(63),
            long: series(231),
        }
    }
    fn measure(slice: &[Option<Observation>], limit: usize) -> Option<Measure> {
        let point = (*slice.last()?)?;
        let values: Vec<_> = slice
            .iter()
            .rev()
            .flatten()
            .take(limit)
            .map(|p| p.adjusted)
            .collect();
        Some(Measure {
            point,
            z: z(point.adjusted, &values),
            percentile: rank(point.adjusted, &values),
        })
    }
    fn latest(&self, start: usize, end: usize) -> Option<(Measure, Measure)> {
        if end < start + 252 {
            return None;
        }
        Some((
            Self::measure(&self.short[start + 63..=end], 756)?,
            Self::measure(&self.long[start + 231..=end - 21], 2520)?,
        ))
    }
    pub fn public_risk(&self, i: usize, market: &[f64], rules: &Lifecycle) -> Result<bool> {
        let (a, b) = self
            .latest(i + 1 - 378, i)
            .ok_or("Incomplete sector breadth")?;
        let relative = a.point.raw - (market[i] / market[i - 63] - 1.);
        Ok(stressed(rules.classify(a.z, b.z, relative)))
    }
}
#[derive(Deserialize)]
struct Bar {
    close: f64,
    #[serde(default)]
    volume: f64,
}
type History = BTreeMap<Date, Bar>;
fn metrics(
    symbol: &str,
    history: &History,
    market: &History,
    sector: Option<&History>,
    cfg: &Lifecycle,
    latest: Date,
) -> Option<V> {
    let sector = sector.filter(|h| !h.is_empty());
    let days: Vec<_> = history
        .keys()
        .copied()
        .filter(|d| market.contains_key(d) && sector.is_none_or(|h| h.contains_key(d)))
        .collect();
    let n = days.len();
    if n < 253 || days[n - 1] != latest {
        return None;
    }
    let closes: Vec<_> = days.iter().map(|d| history[d].close).collect();
    if closes.iter().any(|v| *v <= 0.) {
        return None;
    }
    let (a, b) = Trends::new(&closes).latest(0, n - 1)?;
    let relative3 = |h: &History| a.point.raw - (h[&latest].close / h[&days[n - 64]].close - 1.);
    let relative12 =
        |h: &History| b.point.raw - (h[&days[n - 22]].close / h[&days[n - 253]].close - 1.);
    let volume: Vec<_> = days[n - 60..]
        .iter()
        .map(|d| history[d].close * history[d].volume)
        .collect();
    let avg = mean(&volume);
    let expansion = (avg != 0.).then(|| mean(&volume[40..]) / avg);
    let confirmation = match expansion {
        None => "UNAVAILABLE",
        Some(v) if v >= cfg.volume_confirmation => "CONFIRMED",
        _ => "WEAK_CONFIRMATION",
    };
    Some(json!({
        "symbol":symbol,"as_of":latest,"momentum_3m_raw_return":a.point.raw,"momentum_3m_volatility":a.point.vol,
        "momentum_3m_risk_adjusted":a.point.adjusted,"momentum_3m_z":a.z,"momentum_3m_percentile":a.percentile,
        "momentum_12m_raw_return":b.point.raw,"momentum_12m_volatility":b.point.vol,"momentum_12m_risk_adjusted":b.point.adjusted,
        "momentum_12m_z":b.z,"momentum_12m_percentile":b.percentile,"acceleration":a.z-b.z,"acceleration_state":cfg.acceleration_state(a.z,b.z),
        "absolute_momentum":{"three_month":a.point.raw,"twelve_minus_one_month":b.point.raw},
        "sector_relative_strength_3m":sector.map(relative3),"sector_relative_strength_12m":sector.map(relative12),
        "market_relative_strength_3m":relative3(market),"market_relative_strength_12m":relative12(market),
        "volume_expansion":expansion,"volume_confirmation":confirmation,"historical_window_sessions":n,
        "lifecycle":cfg.classify(a.z,b.z,relative3(market))
    }))
}
fn eligible(row: &V, session: Date, default: &V) -> bool {
    let start = row
        .get("effective_date")
        .unwrap_or(default)
        .as_str()
        .and_then(|s| date(s).ok());
    let end = row
        .get("end_date")
        .map_or(Some(Date::MAX), |d| d.as_str().and_then(|s| date(s).ok()));
    matches!((start,end),(Some(a),Some(b)) if a<=session && session<b)
}
fn effective<'a>(v: &'a V, key: &str, session: Date, default: &V) -> Result<Vec<&'a V>> {
    let mut rows: Vec<&V> = vec![];
    for entry in v.as_array().ok_or("Missing rotation membership")? {
        if !eligible(entry, session, default) {
            continue;
        }
        text(&entry[key])?;
        if let Some(old) = rows.iter_mut().find(|r| r[key] == entry[key]) {
            if entry.get("effective_date").unwrap_or(default).as_str()
                > old.get("effective_date").unwrap_or(default).as_str()
            {
                *old = entry;
            }
        } else {
            rows.push(entry);
        }
    }
    Ok(rows)
}
fn breadth(rows: &[&V]) -> Option<f64> {
    (!rows.is_empty()).then(|| {
        100. * (rows
            .iter()
            .filter(|m| {
                m["momentum_3m_raw_return"].as_f64() > Some(0.)
                    && m["market_relative_strength_3m"].as_f64() > Some(0.)
            })
            .count() as f64
            / rows.len() as f64)
    })
}
fn order(rows: &mut [V], relative: &str) {
    rows.sort_by(|a, b| {
        b["momentum_3m"]
            .as_f64()
            .partial_cmp(&a["momentum_3m"].as_f64())
            .unwrap()
            .then_with(|| {
                b[relative]
                    .as_f64()
                    .partial_cmp(&a[relative].as_f64())
                    .unwrap()
            })
    });
    for (i, row) in rows.iter_mut().enumerate() {
        row["ranking"] = json!(i + 1);
    }
}

pub fn rotation(req: &V) -> Result<V> {
    let u = &req["universe"];
    let benchmark = text(&u["market_benchmark"])?;
    let cutoff = req
        .get("as_of")
        .filter(|v| !v.is_null())
        .map(|v| date(text(v)?))
        .transpose()?
        .unwrap_or(Date::MAX);
    let mut histories: BTreeMap<&str, History> = parse(&req["histories"])?;
    for h in histories.values_mut() {
        h.retain(|d, _| *d <= cutoff);
    }
    let Some((market, latest)) = histories
        .get(benchmark)
        .and_then(|h| h.keys().next_back().map(|&d| (h, d)))
    else {
        return Ok(json!({"status":"UNAVAILABLE","reason":format!("{benchmark} history missing")}));
    };
    if !eligible(u, latest, &V::Null) {
        return Ok(
            json!({"status":"UNAVAILABLE","reason":"No research universe effective for the observed market session",
            "membership_scope":"NO_EFFECTIVE_SAMPLE","as_of":latest,"market_benchmark":benchmark,"securities":{},"sector_rotation":[],"semiconductor_rotation":[]}),
        );
    }
    let cfg = field(req, "config", &CONFIG["momentum"]["lifecycle"]);
    let rules: Lifecycle = parse(cfg)?;
    let sectors = effective(&u["sectors"], "benchmark", latest, &u["effective_date"])?;
    let classes = effective(
        &u["semiconductor_classifications"],
        "ticker",
        latest,
        &V::Null,
    )?;
    let mut tickers = BTreeMap::new();
    for s in &sectors {
        for ticker in parse::<Vec<&str>>(&s["tickers"])? {
            tickers.insert(ticker, *s);
        }
    }
    let mut securities = json!({});
    for (&symbol, h) in &histories {
        let sector = tickers.get(symbol);
        let semi = classes.iter().any(|r| r["ticker"] == symbol);
        if symbol == benchmark
            || (!semi && sector.is_none() && !sectors.iter().any(|s| s["benchmark"] == symbol))
        {
            continue;
        }
        let sector_history = if let Some(s) = sector {
            histories.get(text(&s["benchmark"])?)
        } else if semi {
            histories.get("SOXX")
        } else {
            None
        };
        if let Some(mut m) = metrics(symbol, h, market, sector_history, &rules, latest) {
            if semi && let Some(soxx) = histories.get("SOXX") {
                let dates: Vec<_> = h
                    .keys()
                    .rev()
                    .filter(|d| soxx.contains_key(d))
                    .take(64)
                    .collect();
                if dates.len() == 64 && *dates[0] == latest {
                    m["soxx_relative_strength_3m"] = json!(
                        (h[&latest].close / h[dates[63]].close - 1.)
                            - (soxx[&latest].close / soxx[dates[63]].close - 1.)
                    );
                }
            }
            m["sector"] = sector.map_or_else(
                || {
                    if semi {
                        json!("Semiconductors")
                    } else {
                        V::Null
                    }
                },
                |s| s["name"].clone(),
            );
            securities[symbol] = m;
        }
    }
    if securities.as_object().is_none_or(|m| m.is_empty()) {
        return Ok(
            json!({"status":"UNAVAILABLE","reason":"No aligned securities for the latest market session","securities":{},"as_of":null}),
        );
    }
    let mut rows = vec![];
    for s in sectors {
        let Some(m) = securities.get(text(&s["benchmark"])?) else {
            continue;
        };
        let names: Vec<&str> = parse(&s["tickers"])?;
        let members: Vec<_> = names.iter().filter_map(|&k| securities.get(k)).collect();
        rows.push(json!({"sector":s["name"],"benchmark":s["benchmark"],"momentum_3m":m["momentum_3m_z"],"momentum_12m":m["momentum_12m_z"],
            "acceleration":m["acceleration"],"market_relative_strength":m["market_relative_strength_3m"],"strength_source":"BENCHMARK",
            "breadth_scope":if members.is_empty(){"UNAVAILABLE"}else{"RESEARCH_SAMPLE"},"members_observed":members.len(),"members_expected":names.len(),
            "breadth":breadth(&members),"volume_confirmation":m["volume_confirmation"],"momentum_percentile":m["momentum_3m_percentile"],
            "lifecycle":m["lifecycle"],"ranking_change_1m":null}));
    }
    order(&mut rows, "market_relative_strength");
    let mut categories = vec![];
    let mut seen = BTreeSet::new();
    for class in &classes {
        let name = text(&class["category"])?;
        if !seen.insert(name) {
            continue;
        }
        let group: Vec<_> = classes.iter().filter(|r| r["category"] == name).collect();
        let members: Vec<_> = group
            .iter()
            .filter_map(|r| securities.get(r["ticker"].as_str()?))
            .collect();
        if members.is_empty() {
            continue;
        }
        let average = |key: &str| {
            let vals: Vec<_> = members.iter().filter_map(|m| m[key].as_f64()).collect();
            (!vals.is_empty()).then(|| mean(&vals))
        };
        let market_rs = average("market_relative_strength_3m");
        let order = [
            "Unwind",
            "Exhaustion Candidate",
            "Decelerating",
            "Mature",
            "Recovery",
            "Early",
            "Accelerating",
        ];
        let state = order
            .iter()
            .rev()
            .find(|&&k| members.iter().any(|m| m["lifecycle"] == k));
        let sources = group
            .iter()
            .filter_map(|row| row["source"].as_str())
            .collect::<BTreeSet<_>>();
        categories.push(json!({"category":name,"tickers":members.iter().map(|r|&r["symbol"]).collect::<Vec<_>>(),
            "momentum_3m":average("momentum_3m_z"),"momentum_12m":average("momentum_12m_z"),"acceleration":average("acceleration"),
            "rs_vs_soxx":average("soxx_relative_strength_3m"),"market_benchmark":benchmark,"rs_vs_market":market_rs,"rs_vs_spx":market_rs,
            "members_expected":group.len(),"breadth":breadth(&members),"volume_expansion":average("volume_expansion"),"lifecycle":state,
            "classification_effective_date":group.iter().filter_map(|row|row["effective_date"].as_str()).max(),"classification_source":sources}));
    }
    order(&mut categories, "rs_vs_market");
    let names = |predicate: fn(&str) -> bool| {
        rows.iter()
            .filter(|s| predicate(s["lifecycle"].as_str().unwrap_or("")))
            .map(|s| s["sector"].clone())
            .collect::<Vec<_>>()
    };
    let stress = names(stressed);
    let growth = names(emerging);
    let direction = match stress.len().cmp(&growth.len()) {
        std::cmp::Ordering::Greater => "DETERIORATING",
        std::cmp::Ordering::Less => "IMPROVING",
        _ => "MIXED",
    };
    let mut out = META["rotation"].clone();
    out["methodology"]["parameters"]["lifecycle_thresholds"] = cfg.clone();
    out.as_object_mut().unwrap().extend(json!({"status":"AVAILABLE","as_of":latest,"market_benchmark":benchmark,"membership_scope":"RESEARCH_SAMPLE",
        "label":"Leadership Rotation","not_capital_flow":true,"securities":securities,"sector_rotation":rows,"semiconductor_rotation":categories,
        "rotation_summary":{"risk_score":(!rows.is_empty()).then(||100.*stress.len() as f64/rows.len() as f64),"direction":direction,
            "stressed_sectors":stress,"emerging_leadership":growth,"historical_percentile":null,"percentile_reason":"Saved point-in-time rotation snapshots are required"},
        "classification_effective_date":u["effective_date"],"classification_source":u["source"]}).as_object().unwrap().clone());
    Ok(out)
}
