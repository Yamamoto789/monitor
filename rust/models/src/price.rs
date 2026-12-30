use super::{stats::*, *};
#[derive(Deserialize)]
pub struct Cta<'a> {
    #[serde(borrow)]
    horizons: BTreeMap<&'a str, usize>,
    weights: BTreeMap<&'a str, f64>,
    k: f64,
    vol_floor: f64,
    #[serde(default)]
    scenarios: Vec<f64>,
}

pub struct Trend<'a> {
    pub windows: Vec<(&'a str, usize, f64)>,
    pub k: f64,
    pub floor: f64,
    pub scenarios: Vec<f64>,
}
impl<'a> Trend<'a> {
    pub fn new(raw: &'a V) -> Result<Self> {
        let p: Cta = parse(raw)?;
        let mut windows = vec![];
        for key in raw["horizons"]
            .as_object()
            .ok_or("Invalid horizons")?
            .keys()
        {
            let n = p.horizons[key.as_str()];
            if n == 0 {
                return Err("Invalid horizon".into());
            }
            windows.push((
                key.as_str(),
                n,
                *p.weights
                    .get(key.as_str())
                    .ok_or("Missing horizon weight")?,
            ));
        }
        if windows.is_empty() || p.vol_floor <= 0.0 {
            return Err("Invalid CTA parameters".into());
        }
        Ok(Self {
            windows,
            k: p.k,
            floor: p.vol_floor,
            scenarios: p.scenarios,
        })
    }
    fn calc(&self, prices: &[f64], mut output: Option<&mut V>) -> Result<f64> {
        if prices.iter().any(|p| *p <= 0. || !p.is_finite()) {
            return Err("Expected positive closes".into());
        }
        let mut aggregate = 0.;
        for &(key, n, w) in &self.windows {
            if prices.len() <= n {
                return Err(format!(
                    "CTA {n}-day horizon requires {} positive closes",
                    n.saturating_add(1)
                ));
            }
            let slice = &prices[prices.len() - n - 1..];
            let logs: Vec<_> = slice.windows(2).map(|a| (a[1] / a[0]).ln()).collect();
            let realized = stddev(&logs) * 252f64.sqrt();
            let trend = (slice[n] / slice[0]).ln() / realized.max(self.floor);
            let signal = (self.k * trend).tanh();
            aggregate += signal * w;
            if let Some(r) = output.as_deref_mut() {
                r[key] = json!({"horizon":n,"signal":signal,"sign":if signal>0.05{"LONG"}else if signal< -0.05{"SHORT"}else{"NEUTRAL"},
                    "trigger":slice[0],"distance_to_trigger_pct":(slice[0]/slice[n]-1.)*100.,
                    "annualized_realized_volatility":realized});
            }
        }
        if !aggregate.is_finite() {
            return Err("Invalid CTA signal".into());
        }
        Ok(aggregate)
    }
    pub fn score(&self, prices: &[f64]) -> Result<f64> {
        Ok((1. - self.calc(prices, None)?) * 50.)
    }
    fn classify(signal: f64) -> &'static str {
        if signal <= -0.6 {
            "HIGH SELL"
        } else if signal <= -0.2 {
            "MODERATE SELL"
        } else if signal < 0.2 {
            "NEUTRAL"
        } else if signal < 0.6 {
            "MODERATE BUY"
        } else {
            "HIGH BUY"
        }
    }
    fn report(&self, prices: &[f64], raw: &V) -> Result<V> {
        let mut horizons = json!({});
        let signal = self.calc(prices, Some(&mut horizons))?;
        let spot = prices[prices.len() - 1];
        let mut bearish = vec![];
        let mut nearest = ("", f64::INFINITY, 0.);
        for &(name, _, _) in &self.windows {
            let row = &horizons[name];
            if row["sign"] == "SHORT" {
                bearish.push(name);
            }
            let distance = number(&row["distance_to_trigger_pct"])?;
            if distance.abs() < nearest.1.abs() {
                nearest = (name, distance, number(&row["trigger"])?);
            }
        }
        let mut result = META["cta"].clone();
        result["methodology_details"]["parameters"] = json!({"horizons":raw["horizons"],"weights":raw["weights"],"k":self.k,"vol_floor":self.floor});
        result.as_object_mut().unwrap().extend(json!({"spot":spot,"aggregate_signal":signal,"sell_pressure_score":(1.-signal)*50.,"state":Self::classify(signal),
            "horizons":horizons,"bearish_horizons":bearish,"bearish_horizon_count":bearish.len(),
            "nearest_trigger":{"horizon":nearest.0,"level":nearest.2,"distance_pct":nearest.1,
            "side":if nearest.2<spot{"BELOW_SPOT"}else if nearest.2>spot{"ABOVE_SPOT"}else{"AT_SPOT"}}}).as_object().unwrap().clone());
        Ok(result)
    }
    pub fn scenarios(&self, mut prices: Vec<f64>) -> Result<Vec<V>> {
        let spot = *prices.last().ok_or("Empty series")?;
        self.calc(&prices, None)?;
        let last = prices.len() - 1;
        self.scenarios.iter().map(|&shock|{
            prices[last]=spot*(1.+shock);
            let signal=self.calc(&prices,None)?;
            let crossed:Vec<_>=self.windows.iter().filter(|(_,n,_)|spot>=prices[last-n] && prices[last-n]>prices[last]).map(|v|v.0).collect();
            Ok(json!({"scenario_pct":shock*100.,"spot":prices[last],"state":Self::classify(signal),"sell_pressure_score":(1.-signal)*50.,"aggregate_signal":signal,"triggers_crossed":crossed}))
        }).collect()
    }
}
pub fn cta_request(req: &V) -> Result<V> {
    let raw = field(req, "params", &CONFIG["cta"]);
    let prices: Vec<f64> = parse(&req["prices"])?;
    let p = Trend::new(raw)?;
    if req["op"] == "cta" {
        p.report(&prices, raw)
    } else {
        Ok(V::Array(p.scenarios(prices)?))
    }
}

#[derive(Deserialize)]
struct Momentum {
    lookback: usize,
    skip: usize,
    quantile: f64,
    score_weights: BTreeMap<String, f64>,
}
pub struct Basket<'a> {
    pub names: Vec<&'a str>,
    pub columns: Vec<&'a [f64]>,
}
impl Basket<'_> {
    fn groups(&self, p: &Momentum, i: usize) -> (Vec<usize>, Vec<usize>) {
        let mut order: Vec<_> = (0..self.columns.len()).collect();
        let ret = |k: usize| self.columns[k][i - p.skip] / self.columns[k][i - p.lookback] - 1.;
        order.sort_by(|&a, &b| ret(a).total_cmp(&ret(b)));
        let size = ((order.len() as f64 * p.quantile) as usize).max(1);
        (order[order.len() - size..].to_vec(), order[..size].to_vec())
    }
    fn change(&self, group: &[usize], i: usize, start: usize) -> f64 {
        sum(group
            .iter()
            .map(|&k| self.columns[k][i] / self.columns[k][start] - 1.))
            / group.len() as f64
    }
    pub fn breadth(&self, group: &[usize], n: usize) -> f64 {
        let below = group
            .iter()
            .filter(|&&k| {
                let c = self.columns[k];
                c[c.len() - 1] < mean(&c[c.len() - n..])
            })
            .count();
        below as f64 / group.len() as f64 * 100.
    }
    pub fn momentum(&self, params: &V, meta: Option<(&str, &V)>) -> Result<V> {
        let p: Momentum = parse(params)?;
        let len = self
            .columns
            .first()
            .ok_or("No common momentum dates")?
            .len();
        if len < 50
            || p.lookback >= len - 1
            || p.skip > p.lookback
            || !(0.0..=1.).contains(&p.quantile)
            || self
                .columns
                .iter()
                .any(|c| c.len() != len || c.iter().any(|x| *x <= 0.0))
        {
            return Err("Invalid momentum inputs or insufficient common history".into());
        }
        let end = len - 1;
        let (w, l) = self.groups(&p, end);
        let delta = |n| self.change(&w, end, end - n) - self.change(&l, end, end - n);
        let returns: Vec<_> = ((p.lookback + 1).max(len.saturating_sub(20))..len)
            .map(|i| {
                let (w, l) = self.groups(&p, i - 1);
                self.change(&w, i, i - 1) - self.change(&l, i, i - 1)
            })
            .collect();
        let z20 = z(returns[returns.len() - 1], &returns);
        let peak = (end - 20..=end)
            .map(|i| self.change(&w, i, end - 20))
            .fold(f64::NEG_INFINITY, f64::max);
        let drawdown = self.change(&w, end, end - 20) - peak;
        let b20 = self.breadth(&w, 20);
        let b50 = self.breadth(&w, 50);
        let disp: Vec<_> = (len.saturating_sub(252).max(1)..len)
            .map(|i| {
                let cross: Vec<_> = self.columns.iter().map(|c| c[i] / c[i - 1] - 1.).collect();
                stddev(&cross)
            })
            .collect();
        let current = disp[disp.len() - 1];
        let parts = [
            ("negative_factor", 50. - z20.clamp(-3., 3.) / 3. * 50.),
            ("winner_drawdown", (-drawdown / 0.10 * 100.).clamp(0., 100.)),
            (
                "loser_rebound",
                (self.change(&l, end, end - 5) / 0.10 * 100.).clamp(0., 100.),
            ),
            ("breadth_deterioration", (b20 + b50) / 2.),
            ("dispersion", rank(current, &disp)),
        ];
        let mut score = 0.;
        for (k, v) in parts {
            score += v * p
                .score_weights
                .get(k)
                .ok_or("Incomplete momentum weights")?;
        }
        let Some((day, u)) = meta else {
            return Ok(json!(score));
        };
        let mut out = META["momentum"].clone();
        out["methodology_details"]["parameters"] = json!({"lookback":p.lookback,"skip":p.skip,"quantile":p.quantile,"score_weights":p.score_weights});
        let names = |g: &[usize]| g.iter().map(|&i| self.names[i]).collect::<Vec<_>>();
        let components: serde_json::Map<_, _> = parts
            .iter()
            .map(|(k, v)| (k.to_string(), json!(v)))
            .collect();
        out.as_object_mut().unwrap().extend(json!({"score":score,"state":if score<25.{"NORMAL"}else if score<50.{"SOFTENING"}else if score<75.{"UNWIND"}else{"SEVERE UNWIND"},
            "one_day_factor_return":delta(1),"five_day_factor_return":delta(5),"factor_20d_zscore":z20,"winner_basket_drawdown":drawdown,
            "former_winners_below_20dma_pct":b20,"former_winners_below_50dma_pct":b50,"cross_sectional_dispersion":current,
            "winners":names(&w),"losers":names(&l),"as_of":day,"components":components,
            "universe":{"name":u["name"],"effective_date":u["effective_date"],"source":u["source"]}}).as_object().unwrap().clone());
        Ok(out)
    }
}
pub fn momentum_request(req: &V) -> Result<V> {
    let inputs = req["series"].as_object().ok_or("Missing momentum series")?;
    let columns: Vec<BTreeMap<&str, f64>> = inputs.values().map(parse).collect::<Result<_>>()?;
    let dates: Vec<_> = columns
        .first()
        .ok_or("No observations")?
        .keys()
        .copied()
        .filter(|day| columns.iter().all(|col| col.contains_key(day)))
        .collect();
    let series: Vec<Vec<f64>> = columns
        .iter()
        .map(|col| dates.iter().map(|&d| col[d]).collect())
        .collect();
    let b = Basket {
        names: inputs.keys().map(String::as_str).collect(),
        columns: series.iter().map(Vec::as_slice).collect(),
    };
    b.momentum(
        field(req, "params", &CONFIG["momentum"]),
        Some((dates.last().ok_or("No common dates")?, &req["universe"])),
    )
}
